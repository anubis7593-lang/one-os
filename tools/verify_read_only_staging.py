"""Verify ONE OS's project-list contract with five GETs, never a real login.

Use only an explicitly authorized, isolated instance with a known synthetic
project. Supply ONE_STAGING_TOKEN privately in the environment (never in the
URL or arguments); ONE_TOKEN, .env files and HTTP proxy variables are ignored.
Existing fixture (requires HTTPS except on explicit loopback ports):
  python3 tools/verify_read_only_staging.py --staging-url https://staging.example.test/one/ --synthetic-project-id 911
For a disposable local fixture instead: bash tools/smoke_local_http.sh --read-only
"""
import argparse
import http.client
import json
import os
import re
import sys
from urllib.parse import urlsplit


class Failure(Exception):
    """Only constant, non-sensitive diagnostics may enter the report."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes malformed input, which may contain a secret.
        self.exit(2, "Invalid arguments. Use --help; never pass credentials as arguments.\n")


def target(url):
    if not url or not url.isascii() or any(not 33 <= ord(c) <= 126 for c in url):
        raise Failure("invalid_staging_url")
    parts = urlsplit(url)
    if (not parts.hostname or "?" in url or "#" in url or parts.port == 0
            or not re.fullmatch(r"(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]+)?", parts.netloc)
            or not re.fullmatch(r"(?:/[A-Za-z0-9._~-]+)*/?", parts.path)
            or any(p in (".", "..") for p in parts.path.split("/"))):
        raise Failure("invalid_staging_url")
    if parts.scheme == "https":
        connection = http.client.HTTPSConnection  # Default TLS certificate/host validation.
    elif parts.scheme == "http" and parts.hostname in ("127.0.0.1", "::1") and parts.port:
        connection = http.client.HTTPConnection
    else:
        raise Failure("https_required_except_explicit_loopback_port")
    return connection, parts.hostname, parts.port, parts.path.rstrip("/") + "/api/dashboard/projects"


def read_once(endpoint, token, check, expected):
    factory, host, port, path = endpoint
    # A fresh connection with neither a cookie jar nor a redirect handler.
    conn = factory(host, port, timeout=5)
    try:
        headers = {"Accept": "application/json", "Cache-Control": "no-cache, no-store"}
        if token is not None:
            headers["X-One-Token"] = token
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        check["status"] = response.status
        if 300 <= response.status < 400:
            raise Failure("redirect_refused")
        if response.status != expected:
            raise Failure("unexpected_status")
        if response.headers.get_content_type() != "application/json":
            raise Failure("unexpected_content_type")
        limit = 4096 if expected == 401 else 2 * 1024 * 1024
        raw = response.read(limit + 1)
        if len(raw) > limit:
            raise Failure("response_too_large")
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):
            raise Failure("invalid_json") from None
    finally:
        conn.close()


def verify(url, project_id, token):
    checks = []
    report = {"ok": False, "method": "GET", "checks": checks,
              "not_verified": ["browser_login", "browser_logout", "browser_cache_or_storage"]}
    try:
        endpoint = target(url)
        if type(project_id) is not int or not 0 < project_id < 2**63:
            raise Failure("invalid_synthetic_project_id")
        if not token or not re.fullmatch(r"[!-~]{1,4096}", token):
            raise Failure("missing_or_invalid_staging_token")
        wrong = "one-staging-invalid" if token != "one-staging-invalid" else "one-staging-wrong"
        first_name = None
        for stage, credential, expected in (
            ("anonymous_before", None, 401), ("invalid", wrong, 401),
            ("first_read", token, 200), ("second_read", token, 200),
            ("anonymous_after", None, 401),
        ):
            check = {"step": stage}
            checks.append(check)
            data = read_once(endpoint, credential, check, expected)
            if expected == 401:
                # Reject a denial response carrying any records or extra data.
                if data != {"detail": "访问令牌错误"}:
                    raise Failure("unexpected_denial_body")
                continue
            rows = data.get("projects") if isinstance(data, dict) else None
            if not isinstance(rows, list):
                raise Failure("missing_project_list")
            found = [r for r in rows if isinstance(r, dict) and
                     type(r.get("id")) is int and r["id"] == project_id]
            if len(found) != 1 or not isinstance(found[0].get("name"), str) or not found[0]["name"]:
                raise Failure("synthetic_project_missing_or_ambiguous")
            if first_name is not None and first_name != found[0]["name"]:
                raise Failure("synthetic_project_changed")
            first_name = found[0]["name"]
            check["matched_project_id"] = project_id
        report["ok"] = True
    except Failure as exc:
        report["error"] = str(exc)
    except ValueError:
        report["error"] = "invalid_staging_url"
    except (OSError, http.client.HTTPException):
        # No exception text: it may include hostnames, headers or response bytes.
        report["error"] = "connection_or_protocol_error"
    return report


def main():
    parser = Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                    allow_abbrev=False)
    parser.add_argument("--staging-url", required=True)
    parser.add_argument("--synthetic-project-id", type=int, required=True)
    args = parser.parse_args()
    report = verify(args.staging_url, args.synthetic_project_id, os.environ.get("ONE_STAGING_TOKEN"))
    print(json.dumps(report, separators=(",", ":")))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
