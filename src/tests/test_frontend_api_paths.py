import asyncio
import re
from pathlib import Path
from urllib.parse import urljoin

import anyio.to_thread
import httpx

STATIC = Path(__file__).resolve().parents[1] / "static"


def test_frontend_api_paths_use_one_prefix():
    for path in STATIC.rglob("*"):
        if path.is_file():
            assert b"/api/api" not in path.read_bytes(), path
    for script in STATIC.rglob("*.js"):
        source = script.read_text(encoding="utf-8")
        paths = re.findall(r"""\bapi\(\s*['"`]([^'"`]+)['"`]""", source)
        prefixed = [path for path in paths if path == "/api" or path.startswith("/api/")]
        assert not prefixed, (script, prefixed)


def test_settings_save_request_reaches_n8n_key_route(monkeypatch, tmp_path):
    from src.main import app, n8n_client

    script = (STATIC / "app.js").read_text(encoding="utf-8")
    base = re.search(r"\bapiBase=new URL\('([^']+)',location.href\)", script)
    save = re.search(r"""\bapi\(['"]([^'"]+)['"],\s*\{key:\s*d\.key\}\)""", script)
    assert base and save

    config_file = tmp_path / "n8n-test-config"
    monkeypatch.setenv("ONE_N8N_ENV_FILE", str(config_file))
    monkeypatch.delenv("N8N_API_KEY", raising=False)
    monkeypatch.setenv("ONE_TOKEN", "frontend-test-token")
    monkeypatch.setattr(n8n_client.Client, "probe", lambda self, timeout: None)

    key = "test-n8n-key"

    async def save_key():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            url = urljoin(str(client.base_url), base[1]).rstrip("/") + save[1]
            return await client.post(
                url, json={"key": key}, headers={"X-One-Token": "frontend-test-token"}
            )

    # Dispatch sync handlers inline so this request works in the network sandbox.
    async def run_sync_inline(func, *args, **kwargs):
        return func(*args)

    with monkeypatch.context() as request_patch:
        request_patch.setattr(anyio.to_thread, "run_sync", run_sync_inline)
        response = asyncio.run(save_key())

    assert 200 <= response.status_code < 300, response.text
    assert response.request.url.path == "/api/n8n/key"
    assert response.json()["saved"] is True
    assert config_file.read_text(encoding="utf-8") == f"N8N_API_KEY={key}\n"
