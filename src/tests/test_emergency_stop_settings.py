import asyncio
import json
from pathlib import Path

import anyio.to_thread
import httpx
import pytest


APP_JS = Path(__file__).resolve().parents[1] / "static" / "app.js"

# Run the real frontend and route its emergency-stop requests to the ASGI app.
# The small DOM and unrelated API responses keep the scenarios independent of n8n.
FRONTEND = r"""
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const readline = require('node:readline');
const vm = require('node:vm');

class Element {
    children = [];
    style = {};
    dataset = {};
    classList = {toggle() {}};
    listeners = {};
    append(...nodes) {
        for (const node of nodes) node.parentElement = this;
        this.children.push(...nodes);
    }
    replaceChildren(...nodes) {
        this.children = [];
        this.append(...nodes);
    }
    addEventListener(name, fn) { this.listeners[name] = fn; }
    setAttribute() {}
    *walk() {
        yield this;
        for (const child of this.children) yield* child.walk();
    }
}

const [script, scenario] = process.argv.slice(1);
const projects = scenario === 'with-project' ? [{id: 1, name: '测试项目'}] : [];
const responses = readline.createInterface({input: process.stdin})[Symbol.asyncIterator]();
const writes = [];

async function fetch(url, {method = 'GET', body} = {}) {
    const path = new URL(url).pathname;
    if (path === '/api/automation/emergency-stop') {
        const payload = body && JSON.parse(body);
        if (method === 'POST') writes.push(payload);
        process.stdout.write(JSON.stringify({path, method, payload}) + '\n');
        const response = JSON.parse((await responses.next()).value);
        return {ok: response.status < 400, status: response.status, json: async () => response.data};
    }
    const fixtures = {
        '/api/overview': {projects, integration: {}, departments: {}, rules: []},
        '/api/projects/1': {tasks: [], events: [], messages: []},
        '/api/n8n/status': {status: 'not_configured'},
    };
    return {ok: true, json: async () => fixtures[path] ?? null};
}

async function openPage() {
    const nodes = new Map();
    const element = id => {
        if (!nodes.has(id)) nodes.set(id, new Element());
        return nodes.get(id);
    };
    const context = vm.createContext({
        document: {body: new Element(), createElement: () => new Element(), getElementById: element},
        sessionStorage: {getItem: () => ''},
        location: {href: 'http://testserver/'}, window: {scrollTo() {}},
        URL, fetch, setTimeout: () => {},
    });
    await vm.runInContext(readFileSync(script, 'utf8'), context);
    const find = (root, label) => {
        const result = [...element(root).walk()].find(node => node.textContent?.includes(label));
        assert.ok(result, `Missing "${label}" in #${root}`);
        return result;
    };
    const click = (root, label) => {
        let node = find(root, label);
        while (node && !node.listeners.click) node = node.parentElement;
        assert.ok(node, `Missing click handler for "${label}"`);
        assert.ok(!node.disabled, `"${label}" is disabled`);
        return node.listeners.click();
    };
    return {find, click, context, refresh: () => element('refresh').onclick()};
}

async function test() {
    const page = await openPage();
    if (scenario === 'without-project') {
        assert.equal(vm.runInContext('selected', page.context), null);
        await page.click('nav', '系统设置');
        page.find('main', '运行中');
        await page.click('main', '启用紧急停止');
        page.find('main', '已停止');
        assert.deepEqual(writes, [{on: true}]);
        const reloaded = await openPage();
        await reloaded.click('nav', '系统设置');
        reloaded.find('main', '已停止');
        await reloaded.click('main', '解除紧急停止');
        reloaded.find('main', '运行中');
        assert.deepEqual(writes, [{on: true}, {on: false}]);
    } else {
        await page.click('nav', '资源中心');
        await page.click('projects', '测试项目');
        assert.equal(vm.runInContext('selected', page.context), 1);
        await page.refresh();
        await page.click('nav', '资源中心');
        await page.click('main', '启用紧急停止');
        await page.click('nav', '系统设置');
        page.find('main', '已停止');
        await page.click('main', '解除紧急停止');
        await page.click('nav', '资源中心');
        page.find('main', '运行中');
        page.find('main', '启用紧急停止');
        assert.deepEqual(writes, [{on: true, project_id: 1}, {on: false}]);
    }
}

test().then(() => process.exit(0)).catch(error => {
    console.error(error);
    process.exit(1);
});
"""


@pytest.fixture
def run_frontend(monkeypatch, tmp_path):
    from src import db, main

    monkeypatch.setattr(db, "DB", tmp_path / "one.db")
    monkeypatch.setenv("ONE_TOKEN", "frontend-test-token")
    db.init()

    async def run_sync_inline(func, *args, **kwargs):
        return func(*args)

    monkeypatch.setattr(anyio.to_thread, "run_sync", run_sync_inline)

    async def run(scenario):
        process = await asyncio.create_subprocess_exec(
            "node", "-e", FRONTEND, str(APP_JS), scenario,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        transport = httpx.ASGITransport(app=main.app)
        try:
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver",
                headers={"X-One-Token": "frontend-test-token"},
            ) as client:
                while line := await process.stdout.readline():
                    request = json.loads(line)
                    response = await client.request(
                        request["method"], request["path"], json=request.get("payload")
                    )
                    process.stdin.write((json.dumps({
                        "status": response.status_code, "data": response.json(),
                    }) + "\n").encode())
                    await process.stdin.drain()
                stderr = (await process.stderr.read()).decode()
                assert await process.wait() == 0, stderr
                state = await client.get("/api/automation/emergency-stop")
                assert state.json() == {"emergency_stop": False}
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()

    return lambda scenario: asyncio.run(asyncio.wait_for(run(scenario), timeout=10))


def test_settings_emergency_stop_without_project(run_frontend):
    """对话里提示“在系统设置里点紧急停止”，用户在未选中任何项目时打开系统设置页"""
    from src.chat_router import dispatch_notice

    assert "在系统设置里点紧急停止" in dispatch_notice("建一个静态页", "建站", 10, 15, 150000, 1)
    run_frontend("without-project")


def test_settings_and_resources_share_emergency_stop_after_selecting_project(run_frontend):
    """用户在资源中心选中某个项目后，又切换到系统设置页"""
    from src.db import db

    with db() as connection:
        connection.execute("INSERT INTO projects (id, name, goal) VALUES (1, '测试项目', '测试')")
    run_frontend("with-project")
