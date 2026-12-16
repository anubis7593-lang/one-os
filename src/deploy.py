"""Unified deploy center (feature 8).
Deploys websites, software, backend services, databases, tools and n8n
workflows built in ONE-OS. Each project gets an independent workspace
(directory), code version, config, environment, port and run records.
Multiple projects may run concurrently, but each service is resource
limited (systemd CPUQuota/MemoryMax on the server; prlimit in the local
subprocess runner used by tests).

9-step pipeline, every step recorded with evidence:
  1 build, 2 automated tests, 3 isolated staging env, 4 real run check,
  5 quality + security checks, 6 backup + rollback point,
  7 production deploy (pre-authorization or manual authorization only),
  8 post-launch real run check, 9 delivery (URL + source + docs + evidence).
Failure is recorded honestly and supports rollback to the backup point.

NEVER overwrite Room 3, Room 4 or any other existing project without
authorization: target paths must live under DEPLOY_ROOT; the only
exception is a 'self' deploy of ONE-OS itself, which additionally
requires explicit user authorization at step 7.
"""
import json, os, re, shutil, signal, socket, sqlite3, subprocess, sys, threading, time, zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import mkdtemp

DEPLOY_ROOT = Path(os.getenv("ONE_DEPLOY_ROOT", "/root/one-os/deploys"))
PORT_MIN, PORT_MAX = 18100, 18999


def public_url_for_port(port):
    """公共交付地址：ONE_PUBLIC_BASE + /deploy/<port>/；未配置时返回 ''。
    与 nginx /deploy/<port>/ 反代对应。"""
    base = os.environ.get("ONE_PUBLIC_BASE", "").rstrip("/")
    return "%s/deploy/%s/" % (base, port) if base else ""


def public_url_from_local(local_url):
    """把 127.0.0.1:<port> 的本地交付地址换成公共地址；换不出时原样返回。"""
    if not local_url:
        return local_url
    m = re.match(r"^http://127\.0\.0\.1:(\d+)/", local_url)
    if not m:
        return local_url
    pub = public_url_for_port(m.group(1))
    return pub if pub else local_url


def deployed_url(evidence_json):
    try:
        evidence = json.loads(evidence_json or "{}")
    except ValueError:
        return ""
    local_url = evidence.get("prod_url") if isinstance(evidence, dict) else None
    return public_url_from_local(local_url) if isinstance(local_url, str) else ""


def policy_allows(c, project_id, run_id=None):
    """预授权是否有效（审计 §6.5 A6/A7）：须同时满足——
    存在 auto_deploy=1 的策略行；未被撤销；未过期；
    scope='project' 覆盖本项目全部 run，scope='run:N' 只覆盖 run N。
    只有已写入策略的有效预授权能自动部署；无策略时一律返回 False。"""
    try:
        rows = c.execute("SELECT auto_deploy,expires_at,scope,revoked "
                         "FROM deploy_policies WHERE project_id=?", (project_id,)).fetchall()
    except Exception:
        return False
    now = datetime.now(timezone.utc).isoformat()
    for r in rows:
        if not r["auto_deploy"] or r["revoked"]:
            continue
        exp = r["expires_at"] or ""
        if exp and exp < now:
            continue
        scope = r["scope"] or "project"
        if scope == "project":
            return True
        if scope == "run:%s" % run_id and run_id is not None:
            return True
    return False
def dispatch_authorization(c, run_id, target_project_id=None):
    """No implicit standing permission for generated sites."""
    row = c.execute(
        "SELECT d.project_id,d.auto_deploy,p.kind FROM dispatch_runs d "
        "JOIN projects p ON p.id=d.project_id WHERE d.id=?", (run_id,),
    ).fetchone()
    if not row or row["kind"] != "formal" or row["auto_deploy"] != 1:
        return ""
    if not policy_allows(c, row["project_id"], run_id):
        return ""
    if target_project_id is not None and target_project_id != row["project_id"]:
        # Updating another project's live site also requires that original
        # project's configuration to explicitly allow automatic deployment.
        if not policy_allows(c, target_project_id):
            return ""
    return "dispatch:%d" % run_id


MAX_CONCURRENT_DEPLOYS = 2
CPU_QUOTA = "50%"
MEMORY_MAX = "512M"
RUNNER = os.getenv("ONE_DEPLOY_RUNNER", "systemd")  # systemd | subprocess

PROTECTED = [
    "/var/www/ai-room-2-2/room3",
    "/var/www/ai-room-2-2/room4",
    "/root/vega-store",
    "/root/pipeline",
    "/root/one-os",
    "/var/www/vega",
    "/etc",
    "/usr",
    "/root/.n8n",
    "/root",
    "/",
]

class DeployError(Exception):
    pass


def slugify(name):
    s = re.sub(r"[^a-zA-Z0-9_-]+", "-", (name or "").strip()).strip("-") or "app"
    return s[:40]


def service_name(environment, target):
    # A dot cannot occur in a legacy slug, so the two namespaces cannot overlap.
    return "%s-%d.%s" % (environment, target["project_id"], target["slug"])


def check_target_path(path, kind):
    """Refuse any deploy target outside DEPLOY_ROOT (except an explicitly
    authorized 'self' deploy of ONE-OS itself, which must target exactly
    ONE_OS_ROOT). The default deploy root lives under /root/one-os, so
    that path is the sanctioned exception to the /root/one-os protection;
    every other protected path still blocks, including a deploy root
    configured inside one."""
    p = str(Path(path))
    if kind == "self":
        root = os.getenv("ONE_OS_ROOT", "/root/one-os")
        if p != root:
            raise DeployError("ONE-OS 自部署目标只能是 %s" % root)
        return p
    root = str(DEPLOY_ROOT)
    if p != root and not p.startswith(root + "/"):
        raise DeployError("部署目标必须在 %s 之内，拒绝覆盖现有项目：%s" % (root, p))
    # The default deploy root (/root/one-os/deploys) sits under /, /root
    # and /root/one-os, so those three are skipped here: the deploy root
    # is the sanctioned area. Every other protected path still blocks.
    for prot in PROTECTED:
        if prot in ("/", "/root", "/root/one-os"):
            continue
        if p == prot or p.startswith(prot + "/"):
            raise DeployError("受保护路径，禁止部署覆盖：%s" % prot)
    return p


def free_port(exclude=()):
    used = set(exclude)
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    for port in range(PORT_MIN, PORT_MAX + 1):
        if port in used:
            continue
        try:
            s.bind(("127.0.0.1", port))
            s.close()
            return port
        except OSError:
            continue
    s.close()
    raise DeployError("没有可用端口（%d-%d 已占满）" % (PORT_MIN, PORT_MAX))


def run_cmd(argv, cwd=None, timeout=60, env_extra=None):
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    try:
        r = subprocess.run(argv, cwd=cwd, timeout=timeout, capture_output=True,
                           text=True, env=env)
    except subprocess.TimeoutExpired:
        raise DeployError("命令超时（%ds）：%s" % (timeout, " ".join(argv)))
    except OSError as e:
        raise DeployError("命令执行失败：%s" % e)
    out = (r.stdout or "") + (r.stderr or "")
    return r.returncode, out[:8000]


def http_get(url, timeout=10):
    import urllib.request, urllib.error
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, r.read()[:2000].decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception as e:
        return None, str(e)[:300]


def wait_port(port, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if port_listening(port):
            return True
        time.sleep(0.5)
    return False


def port_listening(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


# 已知占位值：整值精确匹配（不区分大小写）时不是真密钥，放行。
# 只放行这组明显占位字符串；"test1234" 这类不在表里，仍会被检出。
_DUMMY_SECRET_VALUES = frozenset({
    "placeholder", "xxx", "dummy", "your-api-key", "your_api_key",
    "your-key-here", "insert-api-key-here", "test", "changeme",
    "change-me", "example", "sample",
})


def secret_scan(directory):
    """Quality/security check: look for hardcoded secrets in code.

    值部分不许跨行（真硬编码密钥一定在同一行；跨行命中基本是
    'KEY=' 这类字面量被正则越过右引号误匹配）。值后必须有收尾引号
    ——真硬编码密钥在合法代码里一定是完整引号字面量；这正是
    'KEY=' + key 这类写法的区分点：它引号后面跟的是代码，不是值。
    已知占位值放行；其余命中照旧；每个文件内所有匹配都要看完，
    dummy 后面的真密钥照样检出。
    """
    pats = [re.compile(p, re.I) for p in
            (r"api[_-]?key\s*=\s*['\"]([^\'\"\n]{8,})['\"]",
             r"password\s*=\s*['\"]([^\'\"\n]{4,})['\"]",
             r"secret\s*=\s*['\"]([^\'\"\n]{8,})['\"]",
             r"token\s*=\s*['\"]([^\'\"\n]{8,})['\"]")]
    hits = []
    base = Path(directory)
    for f in base.rglob("*"):
        if not f.is_file() or f.suffix.lower() not in (".py", ".js", ".html", ".json", ".env", ".txt", ".md"):
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        hit = False
        for pat in pats:
            for m in pat.finditer(text):
                if m.group(1).strip().lower() not in _DUMMY_SECRET_VALUES:
                    hit = True
                    break
            if hit:
                break
        if hit:
            hits.append(str(f.relative_to(base)) + ": 疑似硬编码密钥")
    return hits


# ---- service runners: systemd on the server, plain subprocess for tests ----
class SystemdRunner:
    def unit_name(self, name):
        return "oneos-deploy-%s.service" % re.sub(r"[^a-zA-Z0-9_.-]", "-", name)

    def owns(self, name, workdir, port):
        try:
            lines = Path("/etc/systemd/system", self.unit_name(name)).read_text(
                encoding="utf-8").splitlines()
        except FileNotFoundError:
            return False
        return "WorkingDirectory=%s" % workdir in lines and "Environment=PORT=%d" % port in lines

    def start(self, name, workdir, command, port, log_path, env=None):
        unit = self.unit_name(name)
        env_lines = ""
        if env:
            for k, v in env.items():
                env_lines += "Environment=%s=%s\n" % (k, v)
        content = ("[Unit]\nDescription=ONE-OS deploy %s\nAfter=network.target\n"
                   "[Service]\nType=simple\nUser=root\nWorkingDirectory=%s\n"
                   "Environment=PORT=%d\n%sExecStart=%s\nRestart=on-failure\n"
                   "RestartSec=3\nCPUQuota=%s\nMemoryMax=%s\n"
                   "StandardOutput=append:%s\nStandardError=append:%s\n"
                   "[Install]\nWantedBy=multi-user.target\n"
                   % (name, workdir, port, env_lines, command, CPU_QUOTA, MEMORY_MAX, log_path, log_path))
        Path("/etc/systemd/system", unit).write_text(content, encoding="utf-8")
        run_cmd(["systemctl", "daemon-reload"], timeout=30)
        run_cmd(["systemctl", "enable", unit], timeout=30)
        rc, out = run_cmd(["systemctl", "restart", unit], timeout=30)
        if rc != 0:
            raise DeployError("启动服务失败：%s" % out)
        return unit

    def stop(self, name):
        unit = self.unit_name(name)
        run_cmd(["systemctl", "stop", unit], timeout=30)

    def remove(self, name):
        unit = self.unit_name(name)
        run_cmd(["systemctl", "disable", unit], timeout=30)
        try:
            Path("/etc/systemd/system", unit).unlink()
        except OSError:
            pass
        run_cmd(["systemctl", "daemon-reload"], timeout=30)

    def active(self, name):
        rc, out = run_cmd(["systemctl", "is-active", self.unit_name(name)], timeout=10)
        return out.strip() == "active"


class SubprocessRunner:
    """Local-test runner: plain processes with prlimit resource caps.
    Route 09: the process registry is persisted to disk
    (DEPLOY_ROOT/subprocess-runner.json, atomic write), so a service
    restart can still find and stop the processes it started -- the
    in-memory dict alone made stop() a no-op after restart (8138
    18118/18119 and 8139 run 3/run 4 leftovers). Identity is checked
    before any kill: /proc/<pid>/cmdline must contain the workdir, or
    /proc/<pid>/environ must contain PORT=<port>. Never kills a pid
    that fails the check."""

    _REGISTRY_NAME = "subprocess-runner.json"
    _registry_lock = threading.RLock()

    def __init__(self):
        self.procs = {}

    def _registry_path(self):
        return Path(DEPLOY_ROOT) / self._REGISTRY_NAME

    def _load_registry(self):
        try:
            data = json.loads(self._registry_path().read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_registry(self, reg):
        p = self._registry_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(reg, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)

    def _forget(self, name):
        with self._registry_lock:
            reg = self._load_registry()
            if name in reg:
                del reg[name]
                self._save_registry(reg)

    def owns(self, name, workdir, port):
        entry = self._load_registry().get(name, {})
        return entry.get("workdir") == str(workdir) and entry.get("port") == port

    @staticmethod
    def _pid_alive(pid):
        # A zombie still answers kill(pid, 0) but holds nothing (its
        # listening socket is already closed). Treat state Z as dead,
        # or a SIGTERM'd process would look immortal forever: the
        # parent never reaps it (its Popen object was discarded) and
        # the 5s wait loop would burn the full timeout, then SIGKILL
        # a corpse and still report failure.
        try:
            stat = Path("/proc/%d/stat" % pid).read_text().rsplit(") ", 1)[1].split()[0]
            if stat == "Z":
                return False
        except Exception:
            pass
        try:
            os.kill(pid, 0)
            return True
        except Exception:
            return False

    @staticmethod
    def _pid_matches(pid, workdir, port):
        """Identity check before killing: the process must belong to
        this runner (its cmdline names the workdir, or its environment
        carries PORT=<port>). A pid that matches neither is never
        touched (it may have been recycled by the OS)."""
        try:
            cmd = Path("/proc/%d/cmdline" % pid).read_bytes().decode("utf-8", "replace")
            if workdir and workdir in cmd:
                return True
        except Exception:
            pass
        try:
            env = Path("/proc/%d/environ" % pid).read_bytes().decode("utf-8", "replace")
            if port and ("PORT=%s" % port) in env.split("\x00"):
                return True
        except Exception:
            pass
        return False

    def _terminate_pid(self, pid, workdir, port):
        if not self._pid_alive(pid):
            return False
        if not self._pid_matches(pid, workdir, port):
            return False
        try:
            os.kill(pid, signal.SIGTERM)
        except Exception:
            return False
        for _ in range(50):
            time.sleep(0.1)
            if not self._pid_alive(pid):
                return True
        try:
            os.kill(pid, signal.SIGKILL)
        except Exception:
            pass
        return not self._pid_alive(pid)

    def start(self, name, workdir, command, port, log_path, env=None):
        previous = self._load_registry().get(name)
        if previous and previous.get("workdir") == workdir:
            self.stop(name)
        argv = command if isinstance(command, list) else ["bash", "-c", command]
        run_env = dict(os.environ, PORT=str(port))
        if env:
            run_env.update(env)
        logf = open(log_path, "ab")
        try:
            proc = subprocess.Popen(
                ["prlimit", "--cpu=30", "--as=536870912"] + argv,
                cwd=workdir, env=run_env, stdout=logf, stderr=subprocess.STDOUT)
        finally:
            logf.close()
        self.procs[name] = proc
        with self._registry_lock:
            reg = self._load_registry()
            reg[name] = {"pid": proc.pid, "port": port, "workdir": str(workdir),
                         "command": command if isinstance(command, str) else " ".join(command),
                         "started": time.strftime("%Y-%m-%d %H:%M:%S")}
            self._save_registry(reg)
        return proc

    def stop(self, name):
        proc = self.procs.pop(name, None)
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            self._forget(name)
            return
        reg = self._load_registry()
        entry = reg.get(name)
        if not entry:
            return
        self._terminate_pid(int(entry.get("pid") or 0),
                            entry.get("workdir") or "", entry.get("port") or 0)
        self._forget(name)

    def remove(self, name):
        self.stop(name)

    def active(self, name):
        proc = self.procs.get(name)
        if proc is not None:
            return proc.poll() is None
        entry = self._load_registry().get(name)
        if not entry:
            return False
        pid = int(entry.get("pid") or 0)
        return self._pid_alive(pid) and self._pid_matches(
            pid, entry.get("workdir") or "", entry.get("port") or 0)


def reap_orphaned_runners():
    """Route 09: stop registry processes left behind by a restart,
    but only for staging services with no live deploy run.
    Returns the list of reaped names. Best-effort: never raises."""
    from . import db as dbmod
    reaped = []
    try:
        runner = SubprocessRunner()
        with dbmod.db() as db:
            live = {(name, str(Path(t["target_path"]) / "staging"))
                    for t in db.execute(
                        "SELECT t.* FROM deploy_targets t WHERE EXISTS ("
                        "SELECT 1 FROM deploy_runs r WHERE r.target_id=t.id AND r.status IN "
                        "('running','awaiting_verification','awaiting_authorization'))")
                    for name in (service_name("pre", t), "staging-%s" % t["slug"],
                                 "pre-%s" % t["slug"])}
        with runner._registry_lock:
            for name, entry in runner._load_registry().items():
                if not name.startswith(("pre-", "staging-")) or (name, entry.get("workdir")) in live:
                    continue
                pid = int(entry.get("pid") or 0)
                if pid and runner._terminate_pid(pid, entry.get("workdir") or "",
                                                 entry.get("port") or 0):
                    reaped.append(name)
                elif not pid or not runner._pid_alive(pid):
                    reaped.append(name + " (already dead)")
                runner._forget(name)
    except Exception:
        pass
    return reaped


def get_runner():
    return SystemdRunner() if RUNNER == "systemd" else SubprocessRunner()


# ---- pipeline ----
STEPS = ["build", "tests", "staging", "verify_staging", "checks", "backup",
         "deploy", "verify_prod", "deliver"]
STEP_NAMES = {"build": "1 完成代码制作", "tests": "2 运行自动化测试",
              "staging": "3 部署到隔离测试环境", "verify_staging": "4 执行真实运行验证",
              "checks": "5 质量与安全检查", "backup": "6 创建备份及回滚点",
              "deploy": "7 正式部署", "verify_prod": "8 检查上线后的真实运行状态",
              "deliver": "9 交付运行地址、源码、说明文档及测试证据"}


def prepare_source(target, workdir):
    """Unpack the source asset into workdir/build. Returns file list."""
    build = Path(workdir) / "build"
    if build.exists():
        shutil.rmtree(build)
    build.mkdir(parents=True)
    asset_path = Path(target["source_path"])
    if not asset_path.exists():
        raise DeployError("部署源文件不存在：%s" % asset_path)
    if asset_path.suffix.lower() == ".zip":
        with zipfile.ZipFile(asset_path) as z:
            bad = [n for n in z.namelist() if n.startswith("/") or ".." in n]
            if bad:
                raise DeployError("zip 包含非法路径：%s" % bad[:3])
            z.extractall(build)
    else:
        shutil.copy2(asset_path, build / asset_path.name)
    return sorted(str(p.relative_to(build)) for p in build.rglob("*") if p.is_file())


def build_step(target, workdir, files):
    kind = target["kind"]
    build = Path(workdir) / "build"
    if kind == "python":
        py = [f for f in files if f.endswith(".py")]
        if not py:
            raise DeployError("python 项目没有 .py 文件")
        for f in py:
            rc, out = run_cmd([sys.executable, "-m", "py_compile", str(build / f)], timeout=30)
            if rc != 0:
                raise DeployError("编译失败 %s：%s" % (f, out))
        return "编译 %d 个 .py 文件通过" % len(py)
    if kind == "static":
        html = [f for f in files if f.endswith((".html", ".htm"))]
        if not html:
            raise DeployError("静态网站没有 .html 文件")
        return "发现 %d 个页面文件" % len(html)
    if kind == "n8n_workflow":
        data = json.loads((build / files[0]).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not data.get("nodes"):
            raise DeployError("n8n 工作流定义无效：缺少 nodes")
        return "工作流定义有效：%d 个节点" % len(data["nodes"])
    if kind == "self":
        src_dir = build / "src"
        if not src_dir.is_dir():
            raise DeployError("自部署源码包必须包含 src/ 目录")
        pys = [f for f in src_dir.rglob("*.py")]
        if not pys:
            raise DeployError("自部署源码包 src/ 中没有 .py 文件")
        for f in pys:
            rc, out = run_cmd([sys.executable, "-m", "py_compile", str(f)], timeout=30)
            if rc != 0:
                raise DeployError("编译失败 %s：%s" % (f.name, out))
        return "自部署源码有效：src/ 内 %d 个 .py 文件编译通过" % len(pys)
    raise DeployError("未知部署类型：%s" % kind)


def tests_step(target, workdir, files):
    kind = target["kind"]
    build = Path(workdir) / "build"
    if kind == "python":
        if (build / "tests").is_dir() or list(build.glob("test_*.py")):
            # cwd=build: tests that read files by relative path resolve
            # against the build dir, not the server's working directory.
            rc, out = run_cmd([sys.executable, "-m", "pytest", "-q", str(build)], timeout=120, cwd=str(build))
            if rc != 0:
                raise DeployError("pytest 未通过：%s" % out)
            return "pytest 通过：%s" % out.strip().splitlines()[-1][:200]
        rc, out = run_cmd([sys.executable, "-c", "import ast,sys;[ast.parse(open(f).read()) for f in sys.argv[1:]]"] + [str(build / f) for f in files if f.endswith(".py")], timeout=30)
        if rc != 0:
            raise DeployError("语法检查失败：%s" % out)
        return "无测试文件：语法检查通过（%d 个 .py）" % len([f for f in files if f.endswith(".py")])
    if kind == "static":
        # A test file turns the static tests step into a real pytest run
        # (loop gap 6: the deliverable must ship a test file; without it
        # the step is only a markup check and the loop's "real pytest"
        # acceptance cannot be met).
        _has_tests = bool([f for f in files if f.startswith("test_") and f.endswith(".py")]) or (build / "tests").is_dir() or bool(list(build.glob("test_*.py")))
        if _has_tests:
            # cwd=build (same reason as the python kind above).
            rc, out = run_cmd([sys.executable, "-m", "pytest", "-q", str(build)], timeout=120, cwd=str(build))
            if rc != 0:
                raise DeployError("pytest 未通过：%s" % out)
            return "pytest 通过：%s" % out.strip().splitlines()[-1][:200]
        for f in files:
            if f.endswith((".html", ".htm")):
                text = (build / f).read_text(encoding="utf-8", errors="ignore")
                if "<html" not in text.lower():
                    raise DeployError("页面 %s 缺少 <html> 标记" % f)
        return "页面标记检查通过（%d 个页面）" % len([f for f in files if f.endswith((".html", ".htm"))])
    if kind == "n8n_workflow":
        return "工作流结构检查通过（真实执行由 n8n 记录）"
    if kind == "self":
        src_dir = build / "src"
        pys = sorted(str(p.relative_to(build)) for p in src_dir.rglob("*.py"))
        return "源码检查通过：src/ 内 %d 个 .py 文件（第 3 步将在隔离测试环境真实启动）" % len(pys)
    raise DeployError("未知部署类型：%s" % kind)

def entry_file(run_dir, kind):
    if kind != "python":
        return None
    run_dir = Path(run_dir)
    for name in ("app.py", "main.py", "server.py"):
        if (run_dir / name).exists():
            return name
    pys = sorted(p.name for p in run_dir.glob("*.py"))
    return pys[0] if pys else None


def service_command(target, run_dir, port):
    """Command to serve run_dir (staging dir or prod dir)."""
    kind = target["kind"]
    if kind == "static":
        return [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"]
    if kind == "python":
        entry = entry_file(run_dir, kind)
        if not entry:
            raise DeployError("找不到 python 入口文件（app.py / main.py / *.py）")
        return [sys.executable, entry]
    raise DeployError("该类型没有服务命令：%s" % kind)


def self_stage(ctx, target, workdir):
    """Step 3 for 'self': start the new ONE-OS build in an isolated
    staging env — its own directory, own port, and a COPY of the live DB
    (the staging server never touches the production database)."""
    staging = Path(workdir) / "staging"
    shutil.copytree(Path(workdir) / "build", staging)
    if not (staging / "src").is_dir():
        raise DeployError("自部署源码包必须包含 src/ 目录")
    from .db import DB as _LIVE_DB  # absolute path; a relative default
    # would resolve against the process CWD and copy the wrong DB.
    live_db = _LIVE_DB
    staging_db = Path(workdir) / "staging.db"
    if live_db.exists():
        shutil.copy2(live_db, staging_db)
    port = ctx["staging_port"]
    env = {"ONE_DB": str(staging_db), "ONE_TOKEN": "",
           "ONE_ENABLE_AI": "yes",
           "ONE_FUSED_DIR": os.getenv("ONE_FUSED_DIR", ""),
           "ONE_DEPLOY_ROOT": str(Path(workdir) / "staging-deploys"),
           "ONE_DEPLOY_RUNNER": RUNNER}
    cmd = [sys.executable, "-m", "uvicorn", "src.main:app",
           "--host", "127.0.0.1", "--port", str(port)]
    log_path = str(Path(workdir) / "staging.log")
    ctx["runner"].start(service_name("pre", target), str(staging),
                        " ".join(cmd) if RUNNER == "systemd" else cmd, port, log_path, env=env)
    if not wait_port(port, timeout=30):
        raise DeployError("ONE-OS 测试环境启动失败（端口 %d 未监听），见 staging.log" % port)
    return "ONE-OS 测试环境已启动：127.0.0.1:%d（隔离数据库副本）" % port


def staging_step(ctx, target, workdir, files):
    """Step 3: isolated staging env (own dir + own port)."""
    kind = target["kind"]
    staging = Path(workdir) / "staging"
    if staging.exists():
        shutil.rmtree(staging)
    if kind == "n8n_workflow":
        return n8n_stage(ctx, target, workdir)
    if kind == "self":
        return self_stage(ctx, target, workdir)
    shutil.copytree(Path(workdir) / "build", staging)
    port = ctx["staging_port"]
    cmd = service_command(target, str(staging), port)
    log_path = str(Path(workdir) / "staging.log")
    ctx["runner"].start(service_name("pre", target), str(staging),
                        " ".join(cmd) if RUNNER == "systemd" else cmd, port, log_path)
    if not wait_port(port, timeout=20):
        raise DeployError("测试环境启动失败（端口 %d 未监听），见 staging.log" % port)
    return "测试环境已启动：127.0.0.1:%d" % port


def verify_step(ctx, target, workdir, base_url):
    """Steps 4/8: real run verification — HTTP GET / must return 200."""
    kind = target["kind"]
    if kind == "n8n_workflow":
        client = ctx.get("n8n")
        if client is None:
            client, _ = _n8n_client()
            ctx["n8n"] = client
        wf = client.get_workflow(ctx["n8n_workflow_id"])
        if not wf.get("id"):
            raise DeployError("n8n 中找不到工作流")
        return "n8n 工作流存在：%s（active=%s）" % (wf.get("name"), wf.get("active"))
    status, body = http_get(base_url + "/", timeout=10)
    if status != 200:
        raise DeployError("真实运行验证失败：GET / 返回 HTTP %s（要求 200）" % status)
    return "GET / 返回 200，内容 %d 字节" % len(body)


def _evo_record(db, fn, *args, **kwargs):
    """Route 08: best-effort evolution bookkeeping (version record /
    failure record). Any error is swallowed: bookkeeping must never
    break the deploy pipeline."""
    try:
        from . import evolution as evo
        getattr(evo, fn)(db, *args, **kwargs)
    except Exception:
        pass


def _regression_gate_detail(target, workdir):
    """Route 08: deploy-time regression gate (step 5, after secret_scan).
    Runs only when the build touches a gate-covered module (review /
    deploy / maf / dispatch); otherwise the skip is stated honestly.
    Gate failure blocks the deploy (DeployError); the gate itself
    erroring fails closed (also blocks). The shipped suite is read from
    the service's src/tests/; a build without it is skipped honestly.
    The gate is a pipeline safety check like secret_scan: it does not
    depend on the E05 toggle (enforce_toggle=False)."""
    from . import db as dbmod
    from . import evolution as evo
    build = Path(workdir) / "build"
    tests_dir = Path(__file__).resolve().parent / "tests"
    if not (tests_dir / "test_regression_gate.py").is_file():
        return "；回归门禁跳过：门禁套件未随代码发布（src/tests/ 缺失）"
    covered = {m + ".py" for e in evo.REGRESSION_SUITE for m in e["covers"]}
    files = _list_build(workdir)
    if not any(Path(f).name in covered for f in files):
        return "；回归门禁跳过：本次改动不涉及门禁覆盖的模块（review/deploy/maf/dispatch）"
    try:
        with dbmod.db() as db:
            res = evo.run_regression_gate(db, build, enforce_toggle=False)
    except Exception as e:
        raise DeployError("回归门禁运行失败（fail-closed，部署已拦下）：%s" % e)
    if not res["pass"]:
        raise DeployError("回归门禁未通过（%d 项通过 / %d 项失败），部署已拦下；"
                          "见 evolution_sandbox_runs kind=regression_gate" % (res["passed"], res["failed"]))
    return "；回归门禁通过（%d 项）" % res["passed"]


def checks_step(target, workdir):
    """Step 5: quality + security checks (program only)."""
    hits = secret_scan(Path(workdir) / "build")
    if hits:
        raise DeployError("安全检查未通过：发现硬编码密钥：%s" % "；".join(hits[:5]))
    detail = "无硬编码密钥；目标路径在部署根目录内；端口 %d 已分配" % target["port"]
    if target.get("kind") in ("self", "python"):
        detail += _regression_gate_detail(target, workdir)
    return detail


def backup_step(target, workdir):
    """Step 6: backup + rollback point."""
    kind = target["kind"]
    backups = Path(workdir) / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    dest = backups / ts
    if kind == "n8n_workflow":
        prev = target.get("prev_workflow_id")
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "prev_workflow.json").write_text(
            json.dumps({"prev_workflow_id": prev}, ensure_ascii=False), encoding="utf-8")
        return str(dest), ("无上一版本（首次部署）" if not prev else "已记录上一版本工作流 %s" % prev)
    if kind == "self":
        src = Path(os.getenv("ONE_OS_ROOT", "/root/one-os")) / "src"
        if src.exists():
            shutil.copytree(src, dest / "src")
            return str(dest), "已备份 ONE-OS 代码：%s" % dest
        return str(dest), "无现有代码可备份"
    prod = Path(target["target_path"]) / "prod"
    if dest.exists():
        dest = Path(mkdtemp(prefix=ts + "-", dir=backups))
    if prod.exists() and any(prod.iterdir()):
        shutil.copytree(prod, dest / "prod")
        return str(dest), "已备份上一版本：%s" % dest
    dest.mkdir(parents=True, exist_ok=True)
    return str(dest), "首次部署，无上一版本"


def _start_production(runner, target, prod, log_path):
    port = target["port"]
    cmd = service_command(target, prod, port)
    if port_listening(port):
        raise DeployError("生产端口 %d 已被占用" % port)
    runner.start(service_name("prod", target), str(prod),
                 " ".join(cmd) if RUNNER == "systemd" else cmd, port, str(log_path))
    if not wait_port(port, timeout=20):
        raise DeployError("生产服务启动失败（端口 %d 未监听），见 %s" % (port, log_path))


def _stop_previous_production(runner, target, prod):
    legacy = "prod-%s" % target["slug"]
    name = service_name("prod", target)
    port = target["port"]
    owns_legacy = runner.owns(legacy, prod, port)
    if owns_legacy:
        runner.stop(legacy)
    if runner.owns(name, prod, port):
        runner.stop(name)
    if port_listening(port):
        raise DeployError("生产端口 %d 已被占用" % port)
    return legacy if owns_legacy else None


def deploy_step(ctx, target, workdir):
    """Step 7: production deploy. Caller must have checked authorization."""
    kind = target["kind"]
    if kind == "n8n_workflow":
        return n8n_deploy(ctx, target, workdir)
    if kind == "self":
        return self_deploy(ctx, target, workdir)
    prod = Path(target["target_path"]) / "prod"
    runner = ctx["runner"]
    legacy = _stop_previous_production(runner, target, prod)
    if prod.exists():
        shutil.rmtree(prod)
    shutil.copytree(Path(workdir) / "build", prod)
    _start_production(runner, target, prod, Path(workdir) / "prod.log")
    if legacy:
        runner.remove(legacy)
    return "生产服务已启动：127.0.0.1:%d" % target["port"]


def recover_legacy_production():
    """Restore missing listeners from previously delivered production artifacts."""
    from . import db as dbmod

    with dbmod.db() as db:
        targets = db.execute(
            "SELECT t.* FROM deploy_targets t WHERE t.kind IN ('static','python') AND EXISTS "
            "(SELECT 1 FROM deploy_runs r WHERE r.target_id=t.id AND r.status='success')"
        ).fetchall()
    runner = get_runner()
    if RUNNER == "systemd":
        _remove_completed_staging(runner)
    recovered = []
    for target in targets:
        with _target_lock(target["id"]):
            try:
                with dbmod.db() as db:
                    row = db.execute(
                        "SELECT r.* FROM deploy_runs r JOIN deploy_targets t ON t.id=r.target_id "
                        "WHERE t.id=? AND t.status<>'rolled_back' AND (r.status IN "
                        "('running','success','rolled_back','awaiting_verification') OR "
                        "(r.status='failed' AND r.step_index>=?)) ORDER BY r.id DESC LIMIT 1",
                        (target["id"], STEPS.index("deploy"))).fetchone()
                if not row or row["status"] != "success" or not row["authorized_by"]:
                    continue
                evidence = json.loads(row["evidence_json"] or "{}")
                port = target["port"]
                url = "http://127.0.0.1:%d/" % port
                if (evidence.get("prod_url") != url or evidence.get("prod_service_name")
                        or port_listening(port)):
                    continue
                workdir = Path(target["target_path"])
                if workdir.resolve() != DEPLOY_ROOT.resolve() / str(target["project_id"]) / target["slug"]:
                    continue
                prod = workdir / "prod"
                if not prod.is_dir() or prod.is_symlink():
                    continue
                name = service_name("prod", target)
                if runner.active(name) or runner.owns("prod-%s" % target["slug"], prod, port):
                    continue
                try:
                    _start_production(runner, target, prod, workdir / "prod-recovery.log")
                    verify_step({}, target, workdir, url.rstrip("/"))
                except Exception:
                    runner.stop(name)
                    runner.remove(name)
                    raise
                evidence["prod_service_name"] = name
                with dbmod.db() as db:
                    _save_run(db, row["id"], evidence=evidence)
                recovered.append(name)
            except Exception as e:
                print("生产服务恢复失败（项目 %d，站点 %s）：%s" %
                      (target["project_id"], target["slug"], e), flush=True)
    return recovered


def _launch_detached_helper(helper, tag):
    """Launch a helper that must survive `systemctl restart one-os`.

    Plain Popen(start_new_session=True) still dies: systemd's default
    KillMode=control-group kills the whole service cgroup on stop,
    including the helper. systemd-run --scope puts the helper in its
    own transient scope, outside the service cgroup, so the restart
    cannot kill it (proven on the server: a scope process survived a
    real restart and wrote its result file). Popen returns at once, so
    the caller can save the run row (awaiting_verification) BEFORE the
    helper restarts the service. Falls back to plain Popen when systemd
    is not PID 1. Returns the launcher used ('systemd-run'/'popen')."""
    try:
        with open("/proc/1/comm", encoding="utf-8") as f:
            under_systemd = f.read().strip() == "systemd"
    except Exception:
        under_systemd = False
    if under_systemd and shutil.which("systemd-run"):
        try:
            subprocess.Popen(["systemd-run", "--scope", "--no-block",
                              "--unit=oneos-helper-%s.scope" % tag,
                              "bash", str(helper)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            return "systemd-run"
        except Exception:
            pass
    subprocess.Popen(["bash", str(helper)], start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return "popen"


def _health_check_snippet(url, result_file):
    """Route 09 (defect 1, writer side): the shell lines a detached
    helper uses to write its health-check result as JSON. The curl
    exit code is normalized to a plain integer FIRST: curl's -w
    already prints 000 on failure, and `|| echo 000` appends a second
    000, so the raw value can be '000000' (or empty) -- writing it
    with %s produced illegal JSON ({"status": 000000}) and the boot
    reconcile silently skipped the run. With %d after 10# stripping,
    the file is valid JSON in every case (200 on success, 0 on any
    failure). Both helpers (self_deploy, rollback_run) share this
    snippet so the two writers cannot drift apart again."""
    return ("code=$(curl --noproxy '*' -s -o /dev/null -w '%%{http_code}' %s || echo 000)\n"
            "code=$(printf '%%s' \"$code\" | tr -dc '0-9')\n"
            "[ -z \"$code\" ] && code=0\n"
            "code=$((10#$code))\n"
            "printf '{\"status\": %%d}' \"$code\" > %s\n"
            % (url, result_file))


def _parse_helper_result(path):
    """Route 09 (defect 1, reconcile side): (ok, res_or_reason) for a
    helper's result file. ok=False + 'missing' means the helper has
    not finished yet (wait); ok=False + anything else means the file
    exists but is unusable -- the caller must fail the run, never
    silently skip it."""
    p = Path(path)
    if not p.exists():
        return False, "missing"
    try:
        res = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        return False, "结果文件无法解析（内容非法）：%s" % e
    if not isinstance(res, dict) or "status" not in res:
        return False, "结果文件格式不对（无 status 字段）"
    return True, res


def self_deploy(ctx, target, workdir):
    """Deploy ONE-OS itself: copy staging build into the live tree and
    restart the service via a detached helper. The restart kills this
    process, so the helper writes its result to a file; the run is
    finalized by reconcile_self_deploys() at the next service boot.
    The helper sleeps 2s before restarting so the run row can be saved."""
    root = Path(os.getenv("ONE_OS_ROOT", "/root/one-os"))
    check_target_path(str(root), "self")  # production target must be exactly ONE_OS_ROOT
    build = Path(workdir) / "build"
    src_dir = build / "src"
    if not src_dir.is_dir():
        raise DeployError("自部署源码包必须包含 src/ 目录")
    result_file = Path(workdir) / "self-deploy-result.json"
    restart_cmd = os.getenv("ONE_OS_RESTART_CMD", "systemctl restart one-os")
    health_url = os.getenv("ONE_OS_HEALTH_URL", "http://127.0.0.1:8088/")
    script = ("#!/bin/bash\nsleep 2\n"
              "cp -a %s/. %s/src/\n"
              "%s\nsleep 3\n"
              % (src_dir, root, restart_cmd)
              + _health_check_snippet(health_url, result_file))
    helper = Path(workdir) / "self-deploy.sh"
    helper.write_text(script, encoding="utf-8")
    helper.chmod(0o700)
    if result_file.exists():
        result_file.unlink()
    launcher = _launch_detached_helper(helper, "%s-%s" % (target["slug"], time.strftime("%H%M%S")))
    ctx["self_result_file"] = str(result_file)
    return "自部署助手已启动（%s）：2 秒后替换代码并重启 ONE-OS，重启后由启动检查完成验证" % launcher


def _stop_staging(runner, target, evidence):
    if target["kind"] == "n8n_workflow":
        return False
    match = re.fullmatch(r"http://127\.0\.0\.1:(\d+)/", evidence.get("staging_url") or "")
    if not match:
        return False
    port = int(match[1])
    directory = Path(target["target_path"]) / "staging"
    name = evidence.get("staging_service_name")
    if name == service_name("pre", target):
        names = (name,)
    elif not name:
        names = ("staging-%s" % target["slug"], "pre-%s" % target["slug"])
    else:
        return False
    stopped = False
    for name in names:
        if runner.owns(name, directory, port):
            runner.stop(name)
            runner.remove(name)
            stopped = True
    return stopped


def _remove_completed_staging(runner):
    """Discard finished systemd staging units that could restart on reboot."""
    from . import db as dbmod

    with dbmod.db() as db:
        targets = db.execute("SELECT * FROM deploy_targets WHERE kind<>'n8n_workflow'").fetchall()
    for target in targets:
        with _target_lock(target["id"]):
            try:
                with dbmod.db() as db:
                    row = db.execute("SELECT status,evidence_json FROM deploy_runs "
                                     "WHERE target_id=? ORDER BY id DESC LIMIT 1",
                                     (target["id"],)).fetchone()
                if row and row["status"] in ("success", "failed", "rolled_back"):
                    _stop_staging(runner, target, json.loads(row["evidence_json"] or "{}"))
            except Exception as e:
                print("测试服务清理失败（目标 %d）：%s" % (target["id"], e), flush=True)


def _stop_staging_for_run(db, target_id, evidence):
    """Clean up after self-deploy, whose worker exits at the deploy step."""
    try:
        t = db.execute("SELECT * FROM deploy_targets WHERE id=?", (target_id,)).fetchone()
        if t:
            return _stop_staging(get_runner(), t, evidence)
    except Exception:
        pass
    return False


def reconcile_self_deploys():
    """Boot-time finalization for self-deploys whose restart killed the
    worker thread. Reads the helper's result file and completes steps 8-9
    (or marks the run failed). Also settles pending self-rollbacks.
    Stops the staging unit for every pending run (defect 2) — staging
    already served its purpose by the deploy step. Returns the number of
    runs still waiting for a helper result file, so the boot check can
    retry instead of running once and missing a late result file."""
    from . import db as dbmod
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    # Route 09: self-deploys finalized here get their post-deploy
    # auto-check AFTER this block closes (fresh connection per run --
    # auto_post_deploy may itself roll back, which writes from another
    # connection; running it inside this open transaction would
    # deadlock on the SQLite write lock).
    to_check = []
    with dbmod.db() as db:
        rows = db.execute("SELECT * FROM deploy_runs WHERE status IN "
                  "('awaiting_verification','rolled_back')").fetchall()
        for row in rows:
            row = dict(row)
            evidence = json.loads(row["evidence_json"] or "{}")
            steps = json.loads(row["steps_json"] or "[]")
            result_file = evidence.get("self_result_file") or evidence.get("self_rollback_result_file")
            if not result_file:
                continue
            staging_stopped = _stop_staging_for_run(db, row["target_id"], evidence)
            # Route 09 defect 1 (reconcile side): distinguish "helper
            # not finished yet" (missing file -- keep waiting) from
            # "helper wrote an unusable file" (fail the run loudly).
            # The old `except: continue` left such runs stuck in
            # awaiting_verification forever.
            ok_file, res_or_reason = _parse_helper_result(result_file)
            if not ok_file:
                if res_or_reason == "missing":
                    continue
                if row["status"] == "awaiting_verification":
                    steps.append({"step": "verify_prod", "name": STEP_NAMES["verify_prod"],
                                  "status": "fail",
                                  "detail": "重启后健康检查结果无法判定：%s" % res_or_reason,
                                  "at": now})
                    _save_run(db, row["id"], status="failed", step_index=7,
                              steps=steps, evidence=evidence, finished=True)
                    _evo_record(db, "record_failure", "部署/上线",
                                "自部署运行 #%d 助手结果无法解析" % row["id"],
                                res_or_reason,
                                evidence=json.dumps(evidence, ensure_ascii=False)[:1000])
                else:  # rolled_back self-rollback confirmation
                    evidence["self_rollback_result"] = "结果文件无法解析（内容非法），回滚结果未证实：%s" % res_or_reason
                    _save_run(db, row["id"], evidence=evidence)
                    _evo_record(db, "record_failure", "部署/上线",
                                "自部署回滚 #%d 结果无法解析" % row["id"],
                                res_or_reason,
                                evidence=json.dumps(evidence, ensure_ascii=False)[:1000])
                continue
            res = res_or_reason
            ok = str(res.get("status")) == "200"
            if row["status"] == "awaiting_verification":
                if ok:
                    steps.append({"step": "verify_prod", "name": STEP_NAMES["verify_prod"],
                                  "status": "pass", "detail": "重启后健康检查 200", "at": now})
                    steps.append({"step": "deliver", "name": STEP_NAMES["deliver"],
                                  "status": "pass",
                                  "detail": "交付：ONE-OS 已更新，见运行地址" + ("；测试环境已停止" if staging_stopped else ""),
                                  "at": now})
                    # 自部署 finalize 时补齐 evidence（deliver 步未走 _execute，
                    # 否则 evidence 里没有 target_path/files，后续的部署后判定
                    # 与版本 manifest 找不到构建目录）。
                    if not evidence.get("target_path"):
                        _t = db.execute("SELECT target_path FROM deploy_targets WHERE id=?",
                                        (row["target_id"],)).fetchone()
                        if _t:
                            evidence["target_path"] = _t["target_path"]
                    _save_run(db, row["id"], status="success", step_index=len(STEPS),
                              steps=steps, evidence=evidence, finished=True)
                    _evo_record(db, "record_deploy_version", row["id"])
                    # Route 09: queue this run's post-deploy auto-check
                    # (gate + probes, then act on the branch). It runs
                    # AFTER this block closes, on a fresh connection --
                    # see the note at the top of this function.
                    to_check.append((row["project_id"], row["id"]))
                else:
                    steps.append({"step": "verify_prod", "name": STEP_NAMES["verify_prod"],
                                  "status": "fail",
                                  "detail": "重启后健康检查失败：HTTP %s（请用备份点回滚）" % res.get("status"),
                                  "at": now})
                    _save_run(db, row["id"], status="failed", step_index=7,
                              steps=steps, evidence=evidence, finished=True)
                    _evo_record(db, "record_failure", "部署/上线",
                                "自部署运行 #%d 重启后健康检查失败" % row["id"],
                                "重启后健康检查失败：HTTP %s（请用备份点回滚）" % res.get("status"),
                                evidence=json.dumps(evidence, ensure_ascii=False)[:1000])
            else:  # rolled_back self-rollback confirmation
                evidence["self_rollback_result"] = "健康检查 %s" % res.get("status")
                _save_run(db, row["id"], evidence=evidence)
                # Route 09: a rolled-back self-deploy gets its manifest
                # check now (same connection). No E07 target audit means
                # a manual rollback -- verify_rollback reports "no
                # target record" and records nothing.
                try:
                    from . import evolution as evo
                    evo.verify_rollback(db, row["project_id"], row["id"])
                except Exception:
                    pass
    # Route 09: post-deploy auto-checks for the runs finalized above,
    # each on a fresh connection (never inside the open transaction).
    for _pid, _rid in to_check:
        try:
            from . import evolution as evo
            with dbmod.db() as _db:
                evo.auto_post_deploy(_db, _pid, _rid)
        except Exception:
            pass
    # Runs still waiting for a helper result file (helper not finished yet).
    with dbmod.db() as db:
        return db.execute("SELECT COUNT(*) FROM deploy_runs WHERE status IN "
                          "('awaiting_verification','rolled_back')").fetchone()[0]

# ---- n8n workflow deploys (via the feature-6 client) ----
def _n8n_client():
    from .n8n_client import Client, N8nError
    return Client(), N8nError


def n8n_configured():
    from .n8n_client import config
    return bool(config()[1])


def n8n_stage(ctx, target, workdir):
    try:
        client, N8nError = _n8n_client()
    except N8nError as e:
        raise DeployError("n8n 未接入（缺少 API Key）—— 工作流部署不可用：%s" % e)
    build = Path(workdir) / "build"
    files = sorted(str(p.relative_to(build)) for p in build.rglob("*") if p.is_file())
    data = json.loads((build / files[0]).read_text(encoding="utf-8"))
    data["active"] = False
    try:
        wf = client.create_workflow(data)
    except N8nError as e:
        raise DeployError("在 n8n 创建测试工作流失败：%s" % e)
    ctx["n8n"] = client
    ctx["n8n_workflow_id"] = wf["id"]
    # The deployed workflow belongs to this project: record the link so
    # it shows in the project's n8n panel and stays isolated per project.
    from . import db as dbmod
    from .n8n_client import Client as _Client
    info = _Client.webhook_info(wf) or {}
    with dbmod.db() as db:
        db.execute("INSERT OR IGNORE INTO n8n_links(project_id,workflow_id,name,webhook_path) VALUES (?,?,?,?)",
                   (target["project_id"], wf["id"], wf.get("name", ""),
                    info.get("path", "")))
    return "已在 n8n 创建测试工作流 %s（未激活，隔离测试）" % wf["id"]


def n8n_deploy(ctx, target, workdir):
    client = ctx.get("n8n")
    if client is None:
        client, _ = _n8n_client()
        ctx["n8n"] = client
    wf_id = ctx.get("n8n_workflow_id")
    if not wf_id:
        raise DeployError("没有测试工作流可部署（先完成第 3 步）")
    from .n8n_client import N8nError
    try:
        client.activate(wf_id)
    except N8nError as e:
        raise DeployError("激活 n8n 工作流失败：%s" % e)
    return "n8n 工作流 %s 已激活" % wf_id


# ---- driver ----
_sem = threading.Semaphore(MAX_CONCURRENT_DEPLOYS)
_locks = {}
_staging_start_lock = threading.Lock()


def _target_lock(target_id):
    # The post-deploy check can roll back within the same worker.
    return _locks.setdefault(target_id, threading.RLock())


def create_target(c, project_id, kind, name, source_asset_id):
    """Create a deploy target (shared by the /deploys endpoint and the
    auto-dispatch driver: one implementation, no drift). Raises
    DeployError. Returns (target_id, slug, port, target_path). The
    caller owns the transaction and any event logging.
    Port race: two concurrent delivers can both find the same port free
    (free_port only bind-tests, then closes) and both INSERT it into
    deploy_ports; the second INSERT fails on the PRIMARY KEY. Retry
    inside a SAVEPOINT (up to 10 times) instead of failing the deploy:
    the failed attempt's rows are rolled back, the next attempt re-reads
    the used set and picks another port."""
    slug = slugify(name)
    if not c.execute("SELECT 1 FROM assets WHERE project_id=? AND id=?",
                     (project_id, source_asset_id)).fetchone():
        raise DeployError("部署源文件不存在")
    if c.execute("SELECT 1 FROM deploy_targets WHERE project_id=? AND slug=?",
                 (project_id, slug)).fetchone():
        raise DeployError("同名部署目标已存在")
    target_path = str(DEPLOY_ROOT / str(project_id) / slug)
    check_target_path(target_path, "static")
    for _attempt in range(10):
        # The port pick (SELECTs) runs OUTSIDE any transaction: inside a
        # SAVEPOINT the SELECTs would hold a SHARED lock, and two
        # concurrent creators would then deadlock upgrading to a write
        # lock (both wait out busy_timeout and one fails "database is
        # locked"). Only the two INSERTs run inside the savepoint.
        used = {r[0] for r in c.execute("SELECT port FROM deploy_ports").fetchall()}
        port = free_port(exclude=used)
        c.execute("SAVEPOINT mp_create_target")
        try:
            tid = c.execute("INSERT INTO deploy_targets(project_id,kind,name,slug,source_asset_id,port,target_path) VALUES (?,?,?,?,?,?,?)",
                            (project_id, kind, name, slug, source_asset_id, port, target_path)).lastrowid
            c.execute("INSERT INTO deploy_ports(port,project_id,target_id) VALUES (?,?,?)",
                      (port, project_id, tid))
            c.execute("RELEASE SAVEPOINT mp_create_target")
            return tid, slug, port, target_path
        except sqlite3.IntegrityError:
            c.execute("ROLLBACK TO SAVEPOINT mp_create_target")
            c.execute("RELEASE SAVEPOINT mp_create_target")
            if c.execute("SELECT 1 FROM deploy_targets WHERE project_id=? AND slug=?",
                         (project_id, slug)).fetchone():
                raise DeployError("同名部署目标已存在")
            continue
    raise DeployError("端口分配冲突重试 10 次仍失败，请稍后重试")


def insert_run(c, target_id, authorized_by="", *, source_asset_id=None, hold=False):
    """Insert a deploy_runs row. Returns (run_id, version). The caller
    must start the worker thread AFTER its transaction commits, or the
    thread may read the row before it is visible. With hold=True,
    leave the record at step zero for explicit operator approval."""
    row = c.execute("SELECT * FROM deploy_targets WHERE id=?", (target_id,)).fetchone()
    if not row:
        raise DeployError("部署目标不存在")
    if source_asset_id is not None and not c.execute(
        "SELECT 1 FROM assets WHERE id=? AND project_id=?", (source_asset_id, row["project_id"])
    ).fetchone():
        raise DeployError("部署源文件不存在")
    if hold and authorized_by:
        raise DeployError("待手动授权的部署不能同时带自动授权")
    version = time.strftime("%Y%m%d-%H%M%S")
    status = "awaiting_authorization" if hold else "running"
    rid = c.execute("INSERT INTO deploy_runs(target_id,project_id,version,status,authorized_by,source_asset_id) "
                    "VALUES (?,?,?,?,?,?)",
                    (target_id, row["project_id"], version, status, authorized_by, source_asset_id)).lastrowid
    return rid, version


def start_run(c, target_id, authorized_by=""):
    """Insert a deploy_runs row and start the worker thread. Only safe
    when the caller's transaction is already committed (or when the
    caller passes an already-committed connection); otherwise use
    insert_run + start the thread after commit."""
    rid, version = insert_run(c, target_id, authorized_by)
    threading.Thread(target=execute_run, args=(rid, 0, authorized_by), daemon=True).start()
    return rid, version


def _run_row(db, run_id):
    return db.execute("SELECT * FROM deploy_runs WHERE id=?", (run_id,)).fetchone()


def _save_run(db, run_id, status=None, step_index=None, steps=None,
              evidence=None, finished=False):
    sets, args = [], []
    if status is not None:
        sets.append("status=?"); args.append(status)
    if step_index is not None:
        sets.append("step_index=?"); args.append(step_index)
    if steps is not None:
        sets.append("steps_json=?"); args.append(json.dumps(steps, ensure_ascii=False))
    if evidence is not None:
        sets.append("evidence_json=?"); args.append(json.dumps(evidence, ensure_ascii=False))
    if finished:
        sets.append("finished=CURRENT_TIMESTAMP")
    if sets:
        db.execute("UPDATE deploy_runs SET %s WHERE id=?" % ",".join(sets), (*args, run_id))


def execute_run(run_id, resume_from=0, authorized_by=""):
    """Run pipeline steps from resume_from. Called in a worker thread."""
    from . import db as dbmod
    steps, evidence = [], {}
    try:
        with dbmod.db() as db:
            row = _run_row(db, run_id)
            target = db.execute("SELECT * FROM deploy_targets WHERE id=?", (row["target_id"],)).fetchone()
            steps = json.loads(row["steps_json"] or "[]")
            evidence = json.loads(row["evidence_json"] or "{}")
        target = dict(target)
        source_asset_id = row["source_asset_id"]
        workdir = Path(target["target_path"])
        workdir.mkdir(parents=True, exist_ok=True)
        if source_asset_id or target.get("source_asset_id"):
            with dbmod.db() as db:
                asset = db.execute("SELECT name,content FROM assets WHERE id=?",
                           (source_asset_id or target["source_asset_id"],)).fetchone()
            if not asset:
                raise DeployError("部署源文件不存在")
            src_dir = workdir / "source"
            src_dir.mkdir(parents=True, exist_ok=True)
            source_file = src_dir / asset["name"]
            source_file.write_bytes(asset["content"])
            target["source_path"] = str(source_file)
        else:
            target["source_path"] = target.get("source_ref", "")
            if not target["source_path"]:
                raise DeployError("部署目标没有源码（请上传资料文件作为部署源）")
    except DeployError as e:
        with dbmod.db() as db:
            steps.append({"step": "build", "name": STEP_NAMES["build"],
                          "status": "fail", "detail": str(e),
                          "at": time.strftime("%Y-%m-%d %H:%M:%S")})
            _save_run(db, run_id, status="failed", steps=steps,
                      evidence=evidence, finished=True)
            _evo_record(db, "record_failure", "部署/上线",
                        "部署运行 #%d 构建失败" % run_id, str(e),
                        evidence=json.dumps(evidence, ensure_ascii=False)[:1000])
        return
    runner = get_runner()
    ctx = {"runner": runner, "staging_port": 0, "n8n": None,
           "n8n_workflow_id": evidence.get("n8n_workflow_id"), "source_asset_id": source_asset_id}
    with _target_lock(target["id"]):
        with _sem:
            _execute(run_id, target, workdir, ctx, steps, evidence,
                     resume_from, authorized_by)


def _execute(run_id, target, workdir, ctx, steps, evidence,
             resume_from, authorized_by):
    from . import db as dbmod
    kind = target["kind"]
    files = []
    for i in range(resume_from, len(STEPS)):
        step = STEPS[i]
        detail = ""
        try:
            if step == "build":
                files = prepare_source(target, workdir)
                detail = build_step(target, workdir, files)
            elif step == "tests":
                detail = tests_step(target, workdir, files or _list_build(workdir))
            elif step == "staging":
                if kind != "n8n_workflow":
                    with _staging_start_lock:
                        with dbmod.db() as db:
                            reserved = [r["port"] for r in db.execute("SELECT port FROM deploy_ports")]
                        ctx["staging_port"] = free_port(exclude=[target["port"], *reserved])
                        detail = staging_step(ctx, target, workdir, files)
                    evidence["staging_service_name"] = service_name("pre", target)
                else:
                    detail = staging_step(ctx, target, workdir, files)
                evidence["staging_url"] = ("http://127.0.0.1:%d/" % ctx["staging_port"]
                                           if ctx["staging_port"] else "")
                if ctx.get("n8n_workflow_id"):
                    evidence["n8n_workflow_id"] = ctx["n8n_workflow_id"]
            elif step == "verify_staging":
                base = "http://127.0.0.1:%d" % ctx["staging_port"] if ctx["staging_port"] else ""
                detail = verify_step(ctx, target, workdir, base)
            elif step == "checks":
                detail = checks_step(target, workdir)
            elif step == "backup":
                path, detail = backup_step(target, workdir)
                evidence["backup_path"] = path
            elif step == "deploy":
                # Staging may take long enough for permission to expire or
                # be revoked. Re-check the dispatch immediately before publish.
                with dbmod.db() as db:
                    allowed = bool(authorized_by)
                    if authorized_by.startswith("dispatch:"):
                        raw_id = authorized_by.partition(":")[2]
                        allowed = raw_id.isdecimal() and dispatch_authorization(db, int(raw_id), target["project_id"]) == authorized_by
                    if not allowed:
                        db.execute("UPDATE deploy_runs SET authorized_by='' WHERE id=?", (run_id,))
                        _save_run(db, run_id, status="awaiting_authorization",
                                  step_index=i, steps=steps, evidence=evidence)
                if not allowed:
                    return
                detail = deploy_step(ctx, target, workdir)
                evidence["prod_url"] = ("http://127.0.0.1:%d/" % target["port"]
                                        if kind in ("static", "python") else "")
                if kind in ("static", "python"):
                    evidence["prod_service_name"] = service_name("prod", target)
                if kind == "self":
                    # The restart kills this process; the boot check
                    # finalizes steps 8-9 from the helper's result file.
                    evidence["self_result_file"] = ctx.get("self_result_file", "")
                    steps.append({"step": step, "name": STEP_NAMES[step],
                                  "status": "pass", "detail": detail,
                                  "at": time.strftime("%Y-%m-%d %H:%M:%S")})
                    with dbmod.db() as db:
                        _save_run(db, run_id, status="awaiting_verification",
                                  step_index=i + 1, steps=steps, evidence=evidence)
                    return
            elif step == "verify_prod":
                base = ("http://127.0.0.1:%d" % target["port"]
                        if kind in ("static", "python") else "")
                detail = verify_step(ctx, target, workdir, base)
            elif step == "deliver":
                evidence.update({"files": files or _list_build(workdir),
                                 "version": _run_version(run_id),
                                 "target_path": target["target_path"]})
                detail = ("交付：%s" % (evidence.get("prod_url") or
                                        "n8n 工作流 %s" % evidence.get("n8n_workflow_id", "")))
            steps.append({"step": step, "name": STEP_NAMES[step],
                          "status": "pass", "detail": detail,
                          "at": time.strftime("%Y-%m-%d %H:%M:%S")})
            with dbmod.db() as db:
                _save_run(db, run_id, status="running", step_index=i + 1,
                          steps=steps, evidence=evidence)
        except DeployError as e:
            steps.append({"step": step, "name": STEP_NAMES[step],
                          "status": "fail", "detail": str(e),
                          "at": time.strftime("%Y-%m-%d %H:%M:%S")})
            with dbmod.db() as db:
                _save_run(db, run_id, status="failed", step_index=i,
                          steps=steps, evidence=evidence, finished=True)
                _evo_record(db, "record_failure", "部署/上线",
                            "部署运行 #%d %s 失败" % (run_id, STEP_NAMES.get(step, step)),
                            str(e), evidence=json.dumps(evidence, ensure_ascii=False)[:1000])
            return
        except Exception as e:
            steps.append({"step": step, "name": STEP_NAMES[step],
                          "status": "fail", "detail": "未预期错误：%s" % e,
                          "at": time.strftime("%Y-%m-%d %H:%M:%S")})
            with dbmod.db() as db:
                _save_run(db, run_id, status="failed", step_index=i,
                          steps=steps, evidence=evidence, finished=True)
                _evo_record(db, "record_failure", "部署/上线",
                            "部署运行 #%d %s 失败" % (run_id, STEP_NAMES.get(step, step)),
                            "未预期错误：%s" % e,
                            evidence=json.dumps(evidence, ensure_ascii=False)[:1000])
            return
    with dbmod.db() as db:
        if ctx.get("source_asset_id"):
            db.execute("UPDATE deploy_targets SET source_asset_id=? WHERE id=?",
                       (ctx["source_asset_id"], target["id"]))
        if kind == "n8n_workflow" and evidence.get("n8n_workflow_id"):
            db.execute("UPDATE deploy_targets SET prev_workflow_id=? WHERE id=?",
               (evidence["n8n_workflow_id"], target["id"]))
        _save_run(db, run_id, status="success", step_index=len(STEPS),
                  steps=steps, evidence=evidence, finished=True)
        _evo_record(db, "record_deploy_version", run_id)
    # Route 09: post-deploy auto-check (gate + probes, then act on the
    # branch) for kinds with a live service. Best-effort: bookkeeping
    # never breaks the deploy. Self-deploys never reach here (the
    # worker returns early at the deploy step); their auto-check runs
    # from reconcile_self_deploys after finalize.
    if kind in ("python", "static"):
        try:
            from . import evolution as evo
            with dbmod.db() as db:
                evo.auto_post_deploy(db, target["project_id"], run_id)
        except Exception:
            pass
    # stop the staging service once the run is done
    try:
        _stop_staging(ctx["runner"], target, evidence)
    except Exception:
        pass


def _list_build(workdir):
    build = Path(workdir) / "build"
    return sorted(str(p.relative_to(build)) for p in build.rglob("*") if p.is_file()) if build.exists() else []


def _run_version(run_id):
    from . import db as dbmod
    with dbmod.db() as db:
        row = _run_row(db, run_id)
        return row["version"]


def rollback_run(run_id):
    """Restore the backup point recorded by the run."""
    from . import db as dbmod
    with dbmod.db() as db:
        target_id = _run_row(db, run_id)["target_id"]
    with _target_lock(target_id):
        return _rollback_run(run_id)


def _rollback_run(run_id):
    from . import db as dbmod
    with dbmod.db() as db:
        row = _run_row(db, run_id)
        target = db.execute("SELECT * FROM deploy_targets WHERE id=?", (row["target_id"],)).fetchone()
    target = dict(target)
    evidence = json.loads(row["evidence_json"] or "{}")
    backup = evidence.get("backup_path")
    if not backup:
        raise DeployError("本次部署没有备份点，无法回滚")
    kind = target["kind"]
    runner = get_runner()
    if kind == "n8n_workflow":
        client, N8nError = _n8n_client()
        wf_id = evidence.get("n8n_workflow_id")
        if wf_id:
            try:
                client.deactivate(wf_id)
            except N8nError:
                pass
        prev = None
        prev_file = Path(backup) / "prev_workflow.json"
        if prev_file.exists():
            prev = json.loads(prev_file.read_text(encoding="utf-8")).get("prev_workflow_id")
        if prev:
            try:
                client.activate(prev)
            except N8nError:
                pass
        note = "已停用新工作流 %s" % wf_id + ("，已恢复上一版本 %s" % prev if prev else "")
    elif kind == "self":
        src_backup = Path(backup) / "src"
        if not src_backup.exists():
            raise DeployError("备份点中没有代码，无法回滚")
        root = Path(os.getenv("ONE_OS_ROOT", "/root/one-os"))
        result_file = Path(backup) / "self-rollback-result.json"
        restart_cmd = os.getenv("ONE_OS_RESTART_CMD", "systemctl restart one-os")
        health_url = os.getenv("ONE_OS_HEALTH_URL", "http://127.0.0.1:8088/")
        script = ("#!/bin/bash\nsleep 2\ncp -a %s/. %s/src/\n%s\nsleep 3\n"
                  % (src_backup, root, restart_cmd)
                  + _health_check_snippet(health_url, result_file))
        helper = Path(backup) / "self-rollback.sh"
        helper.write_text(script, encoding="utf-8")
        helper.chmod(0o700)
        launcher = _launch_detached_helper(helper, "rollback-%s-%s" % (target["slug"], time.strftime("%H%M%S")))
        # The restart kills this process; the boot check settles the result.
        evidence["self_rollback_result_file"] = str(result_file)
        note = "回滚助手已启动（%s）：2 秒后恢复备份代码并重启，重启后由启动检查确认结果" % launcher
    else:
        prod_backup = Path(backup) / "prod"
        prod = Path(target["target_path"]) / "prod"
        legacy = _stop_previous_production(runner, target, prod)
        if prod.exists():
            shutil.rmtree(prod)
        if prod_backup.exists():
            shutil.copytree(prod_backup, prod)
            _start_production(runner, target, prod, Path(target["target_path"]) / "prod.log")
            evidence["prod_service_name"] = service_name("prod", target)
            note = "已恢复上一版本并重启"
        else:
            name = service_name("prod", target)
            if runner.owns(name, prod, target["port"]):
                runner.remove(name)
            note = "上一版本不存在，已停止并清空生产目录"
        if legacy:
            runner.remove(legacy)
    with dbmod.db() as db:
        _save_run(db, run_id, status="rolled_back", evidence=evidence, finished=True)
        db.execute("UPDATE deploy_targets SET status='rolled_back' WHERE id=?", (target["id"],))
    return note
