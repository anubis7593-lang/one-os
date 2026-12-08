import json
import socket
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPResponse
from http.server import SimpleHTTPRequestHandler
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from src import db, deploy, evolution


class SystemdServices:
    """Restarting a unit replaces its listener, just as in systemd."""

    def __init__(self):
        self.units = {}
        self.listeners = {}

    def start(self, name, workdir, command, port, log_path):
        self.stop(name)
        assert port not in self.listeners
        self.units[name] = (str(workdir), port)
        self.listeners[port] = name

    def stop(self, name):
        if name in self.units:
            _, port = self.units[name]
            if self.listeners.get(port) == name:
                del self.listeners[port]

    def remove(self, name):
        self.units.pop(name, None)

    def active(self, name):
        return name in self.listeners.values()

    def owns(self, name, workdir, port):
        return self.units.get(name) == (str(workdir), port)

    def listening(self, port):
        return port in self.listeners

    def free_port(self, exclude=()):
        return next(port for port in range(deploy.PORT_MIN, deploy.PORT_MAX + 1)
                    if port not in self.listeners and port not in exclude)

    def http_get(self, url, timeout=10):
        parsed = urlsplit(url)
        name = self.listeners.get(parsed.port)
        if name is None:
            return None, "connection refused"
        directory, _ = self.units[name]
        request = BytesIO(("GET %s HTTP/1.0\r\n\r\n" % parsed.path).encode())
        response = BytesIO()
        transport = SimpleNamespace(makefile=lambda *args: request, sendall=response.write)
        SimpleHTTPRequestHandler(transport, ("local", 0), None, directory=directory)
        response.seek(0)
        with HTTPResponse(SimpleNamespace(makefile=lambda *args: response)) as http:
            http.begin()
            return http.status, http.read().decode()


@pytest.fixture(params=["systemd", "subprocess"])
def services(monkeypatch, tmp_path, request):
    root = tmp_path / "deploys"
    monkeypatch.setattr(db, "DB", tmp_path / "one.db")
    monkeypatch.setattr(deploy, "DEPLOY_ROOT", root)
    monkeypatch.setattr(deploy, "RUNNER", request.param)
    monkeypatch.setattr(evolution, "auto_post_deploy", lambda *args: None)
    if request.param == "systemd":
        runner = SystemdServices()
        monkeypatch.setattr(deploy, "get_runner", lambda: runner)
        monkeypatch.setattr(deploy, "free_port", runner.free_port)
        monkeypatch.setattr(deploy, "wait_port", lambda port, timeout=20: runner.listening(port))
        monkeypatch.setattr(deploy, "port_listening", runner.listening, raising=False)
        monkeypatch.setattr(deploy, "http_get", runner.http_get)
    else:
        try:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
        except PermissionError:
            pytest.skip("environment does not allow loopback TCP listeners")
        runner = deploy.SubprocessRunner()
    db.init()
    yield runner
    if request.param == "subprocess":
        for name in runner._load_registry():
            runner.stop(name)


def site(project_id, slug="app"):
    html = ("<html><body>Project %d</body></html>" % project_id).encode()
    with db.db() as conn:
        conn.execute("INSERT INTO projects(id,name,goal) VALUES (?,?,?)",
                     (project_id, str(project_id), "website"))
        asset = conn.execute(
            "INSERT INTO assets(project_id,name,content,size) VALUES (?,?,?,?)",
            (project_id, "index.html", html, len(html))).lastrowid
        target_id, _, _, _ = deploy.create_target(conn, project_id, "static", slug, asset)
        return dict(conn.execute("SELECT * FROM deploy_targets WHERE id=?", (target_id,)).fetchone())


def start_run(target, authorized_by=""):
    with db.db() as conn:
        run_id, _ = deploy.insert_run(conn, target["id"], authorized_by)
    return run_id


def run_record(run_id):
    with db.db() as conn:
        row = dict(deploy._run_row(conn, run_id))
    return row, json.loads(row["evidence_json"])


def assert_served(url, project_id):
    status, body = deploy.http_get(url)
    assert status == 200
    assert "Project %d" % project_id in body


def install_legacy(target, *, start=True, authorized_by="user"):
    workdir = Path(target["target_path"])
    prod = workdir / "prod"
    prod.mkdir(parents=True)
    (prod / "index.html").write_text("<html>Project %d</html>" % target["project_id"])
    run_id = start_run(target, authorized_by)
    url = "http://127.0.0.1:%d/" % target["port"]
    with db.db() as conn:
        deploy._save_run(conn, run_id, status="success", step_index=len(deploy.STEPS),
                         evidence={"prod_url": url}, finished=True)
    if start:
        runner = deploy.get_runner()
        cmd = deploy.service_command(target, prod, target["port"])
        runner.start("prod-" + target["slug"], str(prod), cmd, target["port"], workdir / "prod.log")
        assert deploy.wait_port(target["port"])
    return run_id, url


def test_same_slug_deployments_serve_both_environments(services):
    targets = [site(21), site(22)]
    runs = [start_run(target) for target in targets]
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(deploy.execute_run, runs))

    for run, target in zip(runs, targets):
        row, evidence = run_record(run)
        project = target["project_id"]
        assert row["status"] == "awaiting_authorization", row["steps_json"]
        assert_served(evidence["staging_url"], project)
    for run, target in zip(runs, targets):
        assert run_record(run)[1]["staging_service_name"] == "pre-%d.app" % target["project_id"]

    with db.db() as conn:
        for run in runs:
            conn.execute("UPDATE deploy_runs SET authorized_by='user',status='running' WHERE id=?", (run,))
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda run: deploy.execute_run(run, deploy.STEPS.index("deploy"), "user"), runs))

    assert deploy.reap_orphaned_runners() == []
    for run, target in zip(runs, targets):
        row, evidence = run_record(run)
        project = target["project_id"]
        assert row["status"] == "success", row["steps_json"]
        assert evidence["prod_service_name"] == "prod-%d.app" % project
        assert_served(evidence["prod_url"], project)
        assert not services.active(evidence["staging_service_name"])

    deploy.rollback_run(runs[0])
    assert not deploy.port_listening(targets[0]["port"])
    assert_served(run_record(runs[1])[1]["prod_url"], targets[1]["project_id"])


def test_boot_restores_displaced_site_and_preserves_working_legacy_site(services):
    displaced = site(31)
    working = site(32)
    unauthorized = site(33)
    displaced_run, displaced_url = install_legacy(displaced, start=False)
    working_run, working_url = install_legacy(working)
    _, unauthorized_url = install_legacy(unauthorized, start=False, authorized_by="")
    start_run(displaced)
    if isinstance(services, SystemdServices):
        staging = Path(working["target_path"]) / "staging"
        services.start("staging-app", staging, None, displaced["port"], None)
    with db.db() as conn:
        conn.execute("UPDATE deploy_runs SET status='awaiting_authorization' WHERE target_id=? AND id>?",
                     (displaced["id"], displaced_run))
        if isinstance(services, SystemdServices):
            deploy._save_run(conn, working_run,
                             evidence={"prod_url": working_url, "staging_url": displaced_url})

    working_dir = Path(working["target_path"]) / "prod"
    assert deploy.reap_orphaned_runners() == []
    assert deploy.recover_legacy_production() == ["prod-31.app"]
    assert deploy.recover_legacy_production() == []
    assert_served(displaced_url, 31)
    assert_served(working_url, 32)
    assert deploy.http_get(unauthorized_url)[0] is None
    assert services.owns("prod-app", working_dir, working["port"])
    assert run_record(displaced_run)[1]["prod_service_name"] == "prod-31.app"
    assert "prod_service_name" not in run_record(working_run)[1]

    # Updating the owner of the legacy unit migrates its service on the same port.
    replacement = start_run(working, "user")
    deploy.execute_run(replacement, authorized_by="user")
    row, evidence = run_record(replacement)
    assert row["status"] == "success", row["steps_json"]
    assert evidence["prod_service_name"] == "prod-32.app"
    assert not services.active("prod-app")
    assert_served(working_url, 32)
    assert_served(displaced_url, 31)


def test_systemd_name_cannot_collide_with_a_legacy_slug():
    runner = deploy.SystemdRunner()
    name = deploy.service_name("prod", {"project_id": 21, "slug": "app"})
    assert runner.unit_name(name) == "oneos-deploy-prod-21.app.service"
    assert runner.unit_name(name) != runner.unit_name("prod-21-app")


def test_reaper_preserves_production_registry_without_active_runs(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB", tmp_path / "one.db")
    monkeypatch.setattr(deploy, "DEPLOY_ROOT", tmp_path)
    db.init()
    runner = deploy.SubprocessRunner()
    runner._save_registry({
        "prod-app": {"pid": 1001},
        "prod-21.app": {"pid": 1002},
        "pre-21.app": {"pid": 1003},
    })
    terminated = []
    monkeypatch.setattr(deploy.SubprocessRunner, "_terminate_pid",
                        lambda self, pid, workdir, port: terminated.append(pid) or True)
    assert deploy.reap_orphaned_runners() == ["pre-21.app"]
    assert terminated == [1003]
    assert set(runner._load_registry()) == {"prod-app", "prod-21.app"}
