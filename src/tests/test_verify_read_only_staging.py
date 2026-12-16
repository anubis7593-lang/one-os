"""Exercise the public CLI over real loopback HTTP, including failure paths."""
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[2] / "tools" / "verify_read_only_staging.py"
TOKEN = "fixture-token-private"
PRIVATE = "fixture-project-private"
PREFIX = "/private-mount"
PATH = PREFIX + "/api/dashboard/projects"


@pytest.fixture
def staging():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            token = self.headers.get("X-One-Token")
            kind = "none" if token is None else "correct" if token == TOKEN else "invalid"
            seen.append((self.command, self.path, kind, self.headers.get("Cookie")))
            status = 200 if kind == "correct" else 401
            data = ({"projects": [{"id": 911, "name": PRIVATE}]} if status == 200
                    else {"detail": "访问令牌错误"})
            if len(seen) in self.server.overrides:
                status, data = self.server.overrides[len(seen)]
            raw = json.dumps(data).encode()
            self.send_response(status)
            if 300 <= status < 400:
                self.send_header("Location", self.server.url + "/redirected?" + TOKEN)
            self.send_header("Set-Cookie", "session=" + TOKEN)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_POST = do_PUT = do_PATCH = do_DELETE = do_GET

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.url = f"http://127.0.0.1:{server.server_port}{PREFIX}"
        server.overrides = {}
        worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        try:
            yield server, seen
        finally:
            server.shutdown()
            worker.join(2)


def run_cli(url, *, token=TOKEN, expected=1):
    env = {"ONE_TOKEN": TOKEN, "LC_ALL": "C.UTF-8"}
    if token is not None:
        env["ONE_STAGING_TOKEN"] = token
    result = subprocess.run(
        [sys.executable, "-B", str(TOOL), "--staging-url", url, "--synthetic-project-id", "911"],
        env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == expected
    assert result.stderr == ""
    for private in (TOKEN, PRIVATE, PREFIX, "127.0.0.1", "one-staging-invalid", "访问令牌错误"):
        assert private not in result.stdout
    report = json.loads(result.stdout)
    assert report["ok"] is (expected == 0)
    return report


def test_cli_only_five_gets_no_cookies_or_private_output(staging):
    server, seen = staging
    report = run_cli(server.url + "/", expected=0)
    assert seen == [("GET", PATH, kind, None)
                    for kind in ("none", "invalid", "correct", "correct", "none")]
    assert [r["status"] for r in report["checks"]] == [401, 401, 200, 200, 401]
    assert [r["matched_project_id"] for r in report["checks"][2:4]] == [911, 911]
    assert {"browser_login", "browser_logout"} <= set(report["not_verified"])


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_authenticated_redirect_is_never_followed(staging, code):
    server, seen = staging
    server.overrides[3] = code, {"private": PRIVATE}
    assert run_cli(server.url)["error"] == "redirect_refused"
    assert seen == [("GET", PATH, kind, None) for kind in ("none", "invalid", "correct")]


@pytest.mark.parametrize("step,status,payload,error", [
    (1, 401, {"detail": "访问令牌错误", "projects": [PRIVATE]}, "unexpected_denial_body"),
    (4, 200, {"projects": [{"id": 912, "name": PRIVATE}]}, "synthetic_project_missing_or_ambiguous"),
    (4, 200, {"projects": [{"id": 911, "name": "other"}]}, "synthetic_project_changed"),
    (5, 200, {"projects": [{"id": 911, "name": PRIVATE}]}, "unexpected_status"),
])
def test_wrong_project_or_access_state_fails_closed(staging, step, status, payload, error):
    server, seen = staging
    server.overrides[step] = status, payload
    assert run_cli(server.url)["error"] == error
    assert len(seen) == step


def test_no_fallback_to_one_token_or_url_credentials(staging):
    server, seen = staging
    assert run_cli(server.url, token=None)["error"] == "missing_or_invalid_staging_token"
    assert run_cli(server.url + "?token=" + TOKEN)["error"] == "invalid_staging_url"
    assert run_cli(server.url.replace("://", "://" + TOKEN + "@"))["error"] == "invalid_staging_url"
    assert seen == []


def test_cleartext_is_restricted_to_loopback_with_explicit_port():
    # Parse only. Never resolve or connect to a remote hostname.
    from tools.verify_read_only_staging import Failure, target

    for address in ("http://staging.example.test:8000", "http://127.0.0.1", "http://[::1]"):
        with pytest.raises(Failure, match="https_required"):
            target(address)


def test_invalid_arguments_do_not_echo_values():
    result = subprocess.run(
        [sys.executable, "-B", str(TOOL), "--staging-url", PREFIX, "--synthetic-project-id", TOKEN],
        env={"LC_ALL": "C.UTF-8"}, capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 2
    assert result.stdout == ""
    assert TOKEN not in result.stderr and PREFIX not in result.stderr
