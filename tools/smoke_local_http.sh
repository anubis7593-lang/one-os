#!/usr/bin/env bash
# Real HTTP, synthetic data, localhost only. Never connects to production.
set -euo pipefail
if [[ $# -gt 1 || ( $# -eq 1 && $1 != --read-only ) ]]; then
  echo 'Usage: bash tools/smoke_local_http.sh [--read-only]' >&2
  exit 2
fi
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
PY="$(command -v "${PYTHON_BIN:-python3}")"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/oneos-http.XXXXXX")"
trap 'rm -rf -- "$TMP"' EXIT
mkdir -p "$TMP/home" "$TMP/data"
cd "$ROOT"
env -i PATH="$PATH" HOME="$TMP/home" LC_ALL=C.UTF-8 PYTHONPATH="$ROOT" \
  ONE_OS_ROOT="$ROOT" ONE_DB="$TMP/data/one.db" ONE_DATA_DIR="$TMP/data" \
  ONE_FUSED_DIR="$ROOT/fused" ONE_DEPLOY_ROOT="$TMP/deploys" ONE_DEPLOY_RUNNER=subprocess \
  ONE_ENABLE_AI=no ONE_AUTONOMY=0 ONE_AUTO_RELEASE=0 ONE_TOKEN=synthetic-local-http-smoke \
  ONE_N8N_ENV_FILE="$TMP/home/n8n.env" ONE_CODEX_ENV_FILE="$TMP/home/codex.env" \
  "$PY" -B - "$@" <<'PY'
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import socket
import subprocess
import sys
import threading
import time

import uvicorn
from src import db, main

read_only = sys.argv[1:] == ["--read-only"]
seen = []
db.init()
with db.db() as c:
    c.execute("INSERT INTO projects(id,name,goal) VALUES(911,'synthetic-http-911','Offline smoke')")
listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
with listener:
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=port,
                                           lifespan="off", log_level="warning", root_path="/one",
                                           proxy_headers=True, forwarded_allow_ips="127.0.0.1"))
    worker = threading.Thread(target=server.run, kwargs={"sockets":[listener]}, daemon=True)
    worker.start()
    try:
        end = time.monotonic() + 5
        while not server.started:
            if not worker.is_alive() or time.monotonic() >= end:
                raise RuntimeError("localhost server did not start")
            time.sleep(.025)

        class LocalProxy(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                self.relay()

            def do_POST(self):
                self.relay()

            def relay(self):
                if read_only:
                    seen.append((self.command, self.path))
                    if self.command != "GET" or self.path != "/one/api/dashboard/projects":
                        self.send_error(405)
                        return
                if not self.path.startswith("/one/"):
                    self.send_error(404)
                    return
                allowed = {"Host", "Origin", "Content-Type", "Content-Length", "X-One-Token"}
                forwarded = {name: self.headers[name] for name in allowed if name in self.headers}
                forwarded["X-Forwarded-Proto"] = "https"
                size = int(self.headers.get("Content-Length", 0))
                data = self.rfile.read(size) if size else None
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    conn.request(self.command, self.path.removeprefix("/one"), body=data, headers=forwarded)
                    response = conn.getresponse()
                    result = response.read()
                    self.send_response(response.status)
                    self.send_header("Content-Type", response.getheader("Content-Type", "application/octet-stream"))
                    self.send_header("Content-Length", str(len(result)))
                    self.end_headers()
                    self.wfile.write(result)
                finally:
                    conn.close()

        with ThreadingHTTPServer(("127.0.0.1", 0), LocalProxy) as proxy:
            proxy_port = proxy.server_address[1]
            relay = threading.Thread(target=proxy.serve_forever, daemon=True)
            relay.start()
            host = "oneos.local.test"
            origin = f"https://{host}"

            def send(path, token="", request_origin=None, body=None):
                conn = http.client.HTTPConnection("127.0.0.1", proxy_port, timeout=4)
                try:
                    headers = {"Host": host}
                    if token:
                        headers["X-One-Token"] = token
                    if request_origin:
                        headers["Origin"] = request_origin
                    if body is not None:
                        headers["Content-Type"] = "application/json"
                    conn.request("GET" if body is None else "POST", "/one" + path,
                                 headers=headers, body=None if body is None else json.dumps(body))
                    response = conn.getresponse()
                    return response.status, response.read()
                finally:
                    conn.close()

            try:
                if read_only:
                    # Keep one SQLite observer open to detect commits on other connections.
                    with db.db() as observer:
                        version = observer.execute("PRAGMA data_version").fetchone()[0]
                        result = subprocess.run(
                            [sys.executable, "-B", "tools/verify_read_only_staging.py",
                             "--staging-url", f"http://127.0.0.1:{proxy_port}/one/",
                             "--synthetic-project-id", "911"],
                            env={"ONE_STAGING_TOKEN": os.environ["ONE_TOKEN"], "LC_ALL": "C.UTF-8"},
                            timeout=30,
                        )
                        if result.returncode:
                            raise SystemExit(result.returncode)
                        assert seen == [("GET", "/one/api/dashboard/projects")] * 5
                        assert observer.execute("PRAGMA data_version").fetchone()[0] == version
                    print("PASS loopback reverse proxy: 5 GETs, no SQLite commits during probes")
                    raise SystemExit(0)
                code, page = send("/")
                assert code == 200 and b"static/app.js?" in page
                assert send("/static/app.js")[0] == 200
                assert send("/static/product_clip.js")[0] == 200
                private = "/api/dashboard/projects"
                token = os.environ["ONE_TOKEN"]
                for missing_or_wrong in ("", "wrong-test-token"):
                    code, response = send(private, missing_or_wrong)
                    assert code == 401 and b"synthetic-http-911" not in response
                code, response = send(private, token)
                assert code == 200
                assert [(r["id"], r["name"]) for r in json.loads(response)["projects"]] == [(911,"synthetic-http-911")]

                create = "/api/projects"
                fixture = {"name":"synthetic-proxy-write", "goal":"Local reverse proxy acceptance"}
                code, result = send(create, token, origin, fixture)
                assert code == 201, (code, result)
                for rejected in ("https://other.test", origin+"/one", "http://"+host, "null"):
                    code, result = send(create, token, rejected, fixture)
                    assert code == 403, (rejected,code,result)
                code, result = send(private, token)
                assert code == 200
                assert [r["name"] for r in json.loads(result)["projects"]].count(fixture["name"]) == 1
                print("PASS loopback reverse proxy: prefixed HTML/assets, missing/wrong token 401, correct token 200, other origins 403, same-origin synthetic write 201")
            finally:
                proxy.shutdown()
                relay.join(5)
    finally:
        server.should_exit = True
        worker.join(5)
        if worker.is_alive():
            raise RuntimeError("localhost test server did not stop")
PY
