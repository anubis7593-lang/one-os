"""Release gate (src/release.py): real git/pytest/tar/bash, fake service."""
import http.server
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from src import db, release, engine


def _git_patch(root, edit):
    """Make a patch against root by editing a git copy."""
    work = root.parent / "patchwork"
    subprocess.run(["cp", "-a", str(root), str(work)], check=True)
    g = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a],
                                  cwd=work, check=True, capture_output=True)
    g("init", "-q"); g("add", "-A"); g("commit", "-qm", "b")
    edit(work)
    g("add", "-A")
    # Preserve binary and CRLF fixture data in the real git patch.
    patch = g("diff", "--cached", "--binary").stdout
    p = root.parent / "c.patch"
    p.write_bytes(patch)
    return p


@pytest.fixture
def live(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB", tmp_path / "one.db")
    db.init()
    root = tmp_path / "live"
    (root / "src" / "tests").mkdir(parents=True)
    (root / "data").mkdir()
    (root / "src" / "__init__.py").write_text("")
    (root / "src" / "tests" / "__init__.py").write_text("")
    (root / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    (root / "src" / "tests" / "test_calc.py").write_text(
        "from src.calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    (root / "fused").mkdir()
    (root / "fused" / "room4_enforce.py").write_text("X = 1\n")
    monkeypatch.setenv("ONE_OS_ROOT", str(root))
    monkeypatch.setattr(engine, "PYTHON", sys.executable)
    return root


def test_patched_files_parses_add_modify_delete(live):
    def edit(w):
        (w / "src" / "calc.py").write_text("def add(a, b):\n    return b + a\n")
        (w / "src" / "new.py").write_text("X = 1\n")
        (w / "src" / "tests" / "test_calc.py").unlink()
    p = _git_patch(live, edit)
    assert sorted(release._patched_files(p.read_text())) == [
        ("A", "src/new.py"), ("D", "src/tests/test_calc.py"), ("M", "src/calc.py")]


def test_stage_accepts_good_patch(live, tmp_path):
    def edit(w):
        (w / "src" / "calc.py").write_text("def add(a, b):\n    return b + a\n\ndef sub(a, b):\n    return a - b\n")
    st = release.stage(_git_patch(live, edit), tmp_path / "rel")
    assert st["ok"], st
    assert st["files"] == [("M", "src/calc.py")]


def test_stage_refuses_patch_that_breaks_tests(live, tmp_path):
    def edit(w):
        (w / "src" / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    st = release.stage(_git_patch(live, edit), tmp_path / "rel")
    assert not st["ok"]
    assert any("test_calc.py::test_add" in p for p in st["problems"])


def test_stage_refuses_locked_file(live, tmp_path):
    def edit(w):
        (w / "fused" / "room4_enforce.py").write_text("X = 2\n")
    with pytest.raises(release.ReleaseError, match="受保护"):
        release.stage(_git_patch(live, edit), tmp_path / "rel")


def test_instance_without_restart_cmd_refuses(live, tmp_path, monkeypatch):
    monkeypatch.delenv("ONE_OS_RESTART_CMD", raising=False)
    def edit(w):
        (w / "src" / "calc.py").write_text("def add(a, b):\n    return b + a\n")
    with pytest.raises(release.ReleaseError, match="重启生产服务"):
        release.release(_git_patch(live, edit), tmp_path / "rel", launch=False)


def test_refuses_while_a_run_is_in_progress(live, tmp_path, monkeypatch):
    monkeypatch.setenv("ONE_OS_RESTART_CMD", "true")
    with db.db() as c:
        c.execute("INSERT INTO projects(name,goal) VALUES ('p','g')")
        c.execute("INSERT INTO dispatch_runs(project_id,instruction,template,status,budget_tokens) "
                  "VALUES (1,'x','自主执行','running',1000)")
    def edit(w):
        (w / "src" / "calc.py").write_text("def add(a, b):\n    return b + a\n")
    with pytest.raises(release.ReleaseError, match="进行中的派单"):
        release.release(_git_patch(live, edit), tmp_path / "rel", launch=False)


class _Health:
    def __init__(self, code):
        code_ = code
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(code_() if callable(code_) else code_); self.end_headers()
            def log_message(self, *a):
                pass
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d/" % self.srv.server_port
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


def _run_helper(live, tmp_path, monkeypatch, health_code, edit):
    h = _Health(health_code)
    try:
        monkeypatch.setenv("ONE_OS_RESTART_CMD", "true")
        monkeypatch.setenv("ONE_OS_HEALTH_URL", h.url)
        rec = release.release(_git_patch(live, edit), tmp_path / "rel", launch=False)
        assert rec["status"] == "staged"
        # run the helper directly instead of via systemd-run
        if health_code != 200:
            # shorten the 30 s health wait for the test
            s = (tmp_path / "rel" / "release.sh").read_text().replace("seq 1 30", "seq 1 2")
            (tmp_path / "rel" / "release.sh").write_text(s)
        subprocess.run(["/bin/bash", str(tmp_path / "rel" / "release.sh")], timeout=60)
    finally:
        h.srv.shutdown()
        h.srv.server_close()
    return json.loads((tmp_path / "rel" / "result.json").read_text())


def test_helper_applies_when_healthy(live, tmp_path, monkeypatch):
    def edit(w):
        (w / "src" / "calc.py").write_text("def add(a, b):\n    return b + a\n")
        (w / "src" / "extra.py").write_text("Y = 2\n")
    res = _run_helper(live, tmp_path, monkeypatch, 200, edit)
    assert res["status"] == "released"
    assert "b + a" in (live / "src" / "calc.py").read_text()
    assert (live / "src" / "extra.py").exists()
    assert list((live / "backups").glob("*.tar.gz"))


def test_helper_rolls_back_when_unhealthy(live, tmp_path, monkeypatch):
    before = (live / "src" / "calc.py").read_text()
    def edit(w):
        (w / "src" / "calc.py").write_text("def add(a, b):\n    return b + a\n")
        (w / "src" / "extra.py").write_text("Y = 2\n")
    res = _run_helper(live, tmp_path, monkeypatch, 500, edit)
    assert res == {"status": "rollback_unhealthy"}
    assert (live / "src" / "calc.py").read_text() == before
    assert not (live / "src" / "extra.py").exists()


def test_unhealthy_candidate_recovers_exact_version_before_reporting_healthy(live, tmp_path, monkeypatch):
    """Use the installed bytes to answer health probes, not an always-200 stub."""
    version = live / "src" / "version.txt"
    obsolete = live / "src" / "legacy.dat"
    addition = live / "src" / "new.dat"
    version.write_bytes(b"v1\r\n")
    obsolete.write_bytes(b"old\x00bytes\xff")
    original = (version.read_bytes(), obsolete.read_bytes(), None)
    candidate = (b"v2\n", None, b"new component")
    probes = []

    def edit(work):
        (work / "src" / version.name).write_bytes(candidate[0])
        (work / "src" / obsolete.name).unlink()
        (work / "src" / addition.name).write_bytes(candidate[2])

    def snapshot():
        return tuple(p.read_bytes() if p.is_file() else None for p in (version, obsolete, addition))

    def health():
        observed = snapshot()
        status = 200 if observed == original else 503
        probes.append((observed, status))
        return status

    result = _run_helper(live, tmp_path, monkeypatch, health, edit)
    assert probes == [(candidate, 503), (candidate, 503), (original, 200)]
    assert result == {"status": "rolled_back", "health_after_rollback": 200}
    assert snapshot() == original


def test_operator_override_allows_protected_file_and_is_recorded(live, tmp_path, monkeypatch):
    monkeypatch.setenv("ONE_OS_RESTART_CMD", "true")
    def edit(w):
        (w / "fused" / "room4_enforce.py").write_text("X = 1\n# path derivation change\n")
    p = _git_patch(live, edit)
    with pytest.raises(release.ReleaseError, match="受保护"):
        release.release(p, tmp_path / "r1", launch=False)
    rec = release.release(p, tmp_path / "r2", launch=False, operator_reason="bootstrap v102")
    assert rec["status"] == "staged" and rec["operator_override"] == "bootstrap v102"


def test_autonomy_queue_never_uses_override(live, monkeypatch):
    import inspect
    from src import autonomy
    assert "operator_reason" not in inspect.getsource(autonomy)


def test_lock_check_ignores_test_files_but_not_runtime_code(tmp_path):
    from src import evolution
    base = tmp_path / "base"; build = tmp_path / "build"
    for d in (base, build):
        (d / "src" / "tests").mkdir(parents=True)
        (d / "src" / "a.py").write_text("X = 1\n")
    (build / "src" / "tests" / "test_x.py").write_text('budget_file = tmp_path / "one-budget.json"\n')
    assert evolution.check_repair_locks(base, build)["pass"] is True
    (build / "src" / "a.py").write_text('X = 1\nF = "/root/one-os/data/one-budget.json"\n')
    res = evolution.check_repair_locks(base, build)
    assert res["pass"] is False and res["violations"][0]["file"] == "src/a.py"


def test_engine_py_is_editable_but_guard_files_are_not(live, tmp_path):
    from src import guard
    assert not guard.is_locked("src/engine.py")
    for f in ("src/guard.py", "src/release.py", "src/autonomy.py", "src/gateway.py", "src/evolution.py",
              "fused/room4_enforce.py", "fused/fused_gates.py", ".env"):
        assert guard.is_locked(f), f
    (live / "src" / "engine.py").write_text("X = 1\n")
    (live / "src" / "guard.py").write_text("LOCKED_PATHS = ()\n")
    def edit_engine(w):
        (w / "src" / "engine.py").write_text("X = 2\n")
    def edit_guard(w):
        (w / "src" / "guard.py").write_text("LOCKED_PATHS = ('x',)\n")
    st = release.stage(_git_patch(live, edit_engine), tmp_path / "a")
    assert st["ok"], st
    with pytest.raises(release.ReleaseError, match="受保护"):
        release.stage(_git_patch(live, edit_guard), tmp_path / "b")
