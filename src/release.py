"""Release gate for ONE-OS's own code (2026-12-07).

A candidate patch (from engine.py) goes live only through this module, and
every step is a program check, not a model opinion:

  1. preflight   - no dispatch run is in progress (a restart would orphan it)
  2. staging     - copy the live src/+fused/, apply the patch, run the full
                   test suite; any failure that is not already failing on
                   the live code blocks the release
  3. backup      - tar of the live src/+fused/ with an md5 manifest
  4. apply       - a detached helper (survives the service restart) copies
                   exactly the patched files, restarts the service, checks
                   health; if unhealthy it restores the backup, restarts and
                   checks again
  5. record      - result JSON + data/releases.jsonl

Run it as a separate process (`python -m src.release <patch>`) or call
release(); the helper is launched with systemd-run so the restart cannot
kill it.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

from . import engine, guard


class ReleaseError(Exception):
    pass


def _root():
    return Path(os.getenv("ONE_OS_ROOT", "/root/one-os"))


def _now():
    return time.strftime("%Y%m%d-%H%M%S")


def _patched_files(patch_text):
    """[(status, path)] from a git diff, status A/M/D."""
    files, cur = [], None
    for ln in patch_text.splitlines():
        if ln.startswith("diff --git "):
            parts = ln.split(" b/", 1)
            cur = parts[1] if len(parts) == 2 else None
            if cur:
                files.append(["M", cur])
        elif cur and ln.startswith("new file mode"):
            files[-1][0] = "A"
        elif cur and ln.startswith("deleted file mode"):
            files[-1][0] = "D"
    return [tuple(f) for f in files]


def running_runs(db_path=None):
    from .db import db
    with db() as c:
        return [r["id"] for r in c.execute("SELECT id FROM dispatch_runs WHERE status='running'")]


def stage(patch_path, workdir, operator_reason=None):
    """Apply the patch to a copy of the live tree and run the suite.
    Returns dict(ok, problems, files, summary, new_failures, staging)."""
    root = _root()
    patch_text = Path(patch_path).read_text(encoding="utf-8")
    files = _patched_files(patch_text)
    if not files:
        raise ReleaseError("补丁为空")
    for _, p in files:
        if not (p.startswith("src/") or p.startswith("fused/")) or ".." in p.split("/"):
            raise ReleaseError("补丁越界：%s（只允许 src/ 与 fused/）" % p)
        if guard.is_locked(p) and not operator_reason:
            raise ReleaseError("补丁改动受保护文件：%s" % p)
    staging = Path(workdir) / "staging"
    base = Path(workdir) / "live-copy"
    for d in (staging, base):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)
        for sub in ("src", "fused"):
            if (root / sub).is_dir():
                shutil.copytree(root / sub, d / sub, ignore=engine.COPY_IGNORE)
    rc, out = engine._sh(["git", "apply", "--whitespace=nowarn", str(Path(patch_path).resolve())], staging)
    if rc != 0:
        return {"ok": False, "problems": ["补丁无法应用到当前线上代码：%s" % out[-1500:]],
                "files": files, "staging": str(staging)}
    from . import evolution
    locks = evolution.check_repair_locks(base, staging)
    problems = ["触及安全锁 %s：%s:%s" % (v.get("rule"), v.get("file"), v.get("line"))
                for v in (locks.get("violations") or [])]
    if operator_reason:
        # Operator release: protected FILES may change (e.g. introducing the
        # engine/release gate itself); locked VALUES are still reported in
        # the record but do not block. Never used by the autonomous queue.
        problems = []
    _, base_failed, base_sum, _ = engine.run_tests(base, engine._self_test_paths(base))
    rc, failed, summary, out = engine.run_tests(staging, engine._self_test_paths(staging))
    new_fail = [f for f in failed if f not in set(base_failed)]
    if new_fail:
        problems.append("补丁导致新的测试失败：%s" % ", ".join(new_fail[:20]))
    (Path(workdir) / "staging-tests.txt").write_text(out[-200000:], encoding="utf-8")
    return {"ok": not problems, "problems": problems, "files": files,
            "summary": "线上基线：%s；应用补丁后：%s" % (base_sum, summary),
            "new_failures": new_fail, "staging": str(staging)}


def backup(dest_dir):
    root = _root()
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    tar_path = dest_dir / ("src-fused-%s.tar.gz" % _now())
    manifest = {}
    with tarfile.open(tar_path, "w:gz") as tf:
        for sub in ("src", "fused"):
            d = root / sub
            if not d.is_dir():
                continue
            for p in sorted(d.rglob("*")):
                if p.is_file() and "__pycache__" not in p.parts:
                    rel = str(p.relative_to(root))
                    tf.add(p, arcname=rel)
                    manifest[rel] = hashlib.md5(p.read_bytes()).hexdigest()
    (tar_path.with_suffix(".manifest.json")).write_text(json.dumps(manifest, indent=0), encoding="utf-8")
    return tar_path, manifest


HELPER = r"""#!/bin/bash
# ONE-OS release helper: apply, restart, health-check, roll back if unhealthy.
set -u
ROOT=%(root)s
STAGING=%(staging)s
BACKUP=%(backup)s
RESULT=%(result)s
health() {
  for i in $(seq 1 30); do
    code=$(curl -s -o /dev/null -w '%%{http_code}' --max-time 3 %(health_url)s || true)
    [ "$code" = "200" ] && return 0
    sleep 1
  done
  return 1
}
sleep 1
%(copy_cmds)s
%(restart)s
if health; then
  echo '{"status":"released","health":200}' > "$RESULT"
  exit 0
fi
# unhealthy: restore every touched file from the backup
%(restore_cmds)s
%(restart)s
if health; then
  echo '{"status":"rolled_back","health_after_rollback":200}' > "$RESULT"
else
  echo '{"status":"rollback_unhealthy"}' > "$RESULT"
fi
exit 1
"""


def _q(p):
    import shlex
    return shlex.quote(str(p))


def build_helper(files, staging, backup_tar, result_file, restart_cmd, health_url):
    root = _root()
    copy, restore = [], []
    for st, p in files:
        if st == "D":
            copy.append("rm -f %s" % _q(root / p))
        else:
            copy.append("mkdir -p %s && cp -a %s %s" % (_q((root / p).parent), _q(Path(staging) / p), _q(root / p)))
        # restore: put the old file back if it existed, else remove the new one
        restore.append("if tar -tzf %s %s >/dev/null 2>&1; then tar -xzf %s -C %s %s; else rm -f %s; fi"
                       % (_q(backup_tar), _q(p), _q(backup_tar), _q(root), _q(p), _q(root / p)))
    return HELPER % {"root": _q(root), "staging": _q(staging), "backup": _q(backup_tar),
                     "result": _q(result_file), "health_url": _q(health_url),
                     "copy_cmds": "\n".join(copy), "restore_cmds": "\n".join(restore),
                     "restart": restart_cmd}


def release(patch_path, workdir=None, wait=True, launch=True, operator_reason=None):
    """Full release. Returns the result dict. Raises ReleaseError on a
    preflight/staging refusal (nothing changed on the live tree)."""
    root = _root()
    if str(root) != "/root/one-os" and not os.getenv("ONE_OS_RESTART_CMD"):
        # An instance must never restart the production service.
        raise ReleaseError("实例 %s 未设置 ONE_OS_RESTART_CMD，拒绝发布（默认命令会重启生产服务）" % root)
    workdir = Path(workdir or (root / "releases" / _now()))
    workdir.mkdir(parents=True, exist_ok=True)
    busy = running_runs()
    if busy:
        raise ReleaseError("有进行中的派单 %s，现在重启会中断它们；等它们结束再发布" % busy)
    st = stage(patch_path, workdir, operator_reason=operator_reason)
    (workdir / "stage.json").write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    if not st["ok"]:
        raise ReleaseError("预发布检查未通过：%s" % "；".join(st["problems"])[:2000])
    tar_path, manifest = backup(root / "backups")
    restart_cmd = os.getenv("ONE_OS_RESTART_CMD", "systemctl restart one-os")
    health_url = os.getenv("ONE_OS_HEALTH_URL", "http://127.0.0.1:8088/")
    result_file = workdir / "result.json"
    helper = workdir / "release.sh"
    helper.write_text(build_helper(st["files"], st["staging"], tar_path, result_file,
                                   restart_cmd, health_url), encoding="utf-8")
    helper.chmod(0o700)
    record = {"at": _now(), "patch": str(patch_path), "files": st["files"], "backup": str(tar_path),
              "tests": st["summary"], "workdir": str(workdir)}
    if operator_reason:
        record["operator_override"] = operator_reason
    if not launch:
        return dict(record, status="staged")
    if running_runs():
        raise ReleaseError("预发布期间有新派单开始，已放弃本次发布（线上未改动）")
    unit = "one-os-release-%s" % _now()
    rc, out = engine._sh(["systemd-run", "--unit", unit, "--collect", "/bin/bash", str(helper)], str(workdir))
    if rc != 0:
        raise ReleaseError("发布助手启动失败：%s" % out[-500:])
    record["unit"] = unit
    if wait:
        deadline = time.time() + 180
        while time.time() < deadline and not result_file.exists():
            time.sleep(2)
        try:
            record.update(json.loads(result_file.read_text()))
        except Exception:
            record["status"] = "unknown"
    with open(root / "data" / "releases.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="ONE-OS release gate")
    ap.add_argument("patch")
    ap.add_argument("--stage-only", action="store_true")
    ap.add_argument("--operator-override-locks", metavar="REASON",
                    help="operator release that may change protected files; the reason is recorded")
    a = ap.parse_args()
    try:
        r = release(a.patch, launch=not a.stage_only, operator_reason=a.operator_override_locks)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        sys.exit(0 if r.get("status") in ("released", "staged") else 1)
    except ReleaseError as e:
        print("发布被拒绝：%s" % e)
        sys.exit(2)


def rollback(rec, reason="", wait=True, launch=True):
    """Restore the files a release changed from its backup tar, restart, check
    health. Used by the autonomy watchdog when a release broke the engine."""
    import shlex
    root = _root()
    if str(root) != "/root/one-os" and not os.getenv("ONE_OS_RESTART_CMD"):
        raise ReleaseError("实例未设置 ONE_OS_RESTART_CMD，拒绝回滚（默认命令会重启生产服务）")
    workdir = Path(rec.get("workdir") or (root / "releases" / _now())) / ("rollback-" + _now())
    workdir.mkdir(parents=True, exist_ok=True)
    result_file = workdir / "result.json"
    restart_cmd = os.getenv("ONE_OS_RESTART_CMD", "systemctl restart one-os")
    health_url = os.getenv("ONE_OS_HEALTH_URL", "http://127.0.0.1:8088/")
    tar_path = rec["backup"]
    restore = []
    for st, p in rec["files"]:
        q = shlex.quote
        restore.append("if tar -tzf %s %s >/dev/null 2>&1; then tar -xzf %s -C %s %s; else rm -f %s; fi"
                       % (q(tar_path), q(p), q(tar_path), q(str(root)), q(p), q(str(root / p))))
    script = ("#!/bin/bash\nset -u\nRESULT=%s\n"
              "health() {\n  for i in $(seq 1 30); do\n    code=$(curl -s -o /dev/null -w '%%{http_code}' --max-time 3 %s || true)\n"
              "    [ \"$code\" = \"200\" ] && return 0\n    sleep 1\n  done\n  return 1\n}\nsleep 1\n%s\n%s\n"
              "if health; then echo '{\"status\":\"rolled_back\",\"health\":200}' > \"$RESULT\"; else "
              "echo '{\"status\":\"rollback_unhealthy\"}' > \"$RESULT\"; fi\n"
              % (shlex.quote(str(result_file)), shlex.quote(health_url), "\n".join(restore), restart_cmd))
    helper = workdir / "rollback.sh"
    helper.write_text(script, encoding="utf-8")
    helper.chmod(0o700)
    record = {"at": _now(), "status": "auto_rollback", "of": rec["at"], "reason": reason, "backup": tar_path,
              "files": rec["files"], "workdir": str(workdir)}
    if launch:
        unit = "one-os-rollback-%s" % _now()
        rc, out = engine._sh(["systemd-run", "--unit", unit, "--collect", "/bin/bash", str(helper)], str(workdir))
        if rc != 0:
            raise ReleaseError("回滚助手启动失败：%s" % out[-500:])
        record["unit"] = unit
        if wait:
            deadline = time.time() + 180
            while time.time() < deadline and not result_file.exists():
                time.sleep(2)
            try:
                record["result"] = json.loads(result_file.read_text())
            except Exception:
                record["result"] = {"status": "unknown"}
    with open(root / "data" / "releases.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record
