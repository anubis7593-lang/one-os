import asyncio
import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import anyio
import httpx


STATIC = Path(__file__).resolve().parents[1] / "static"


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.scripts = []
        self.body_classes = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids.append(attrs["id"])
        if tag == "script" and "src" in attrs:
            self.scripts.append(attrs["src"])
        if tag == "body":
            self.body_classes = attrs.get("class", "").split()


def test_dashboard_starts_with_the_single_column_home_layout():
    page = Page()
    page.feed((STATIC / "index.html").read_text())
    css = (STATIC / "style.css").read_text()
    rules = {}
    for match in re.finditer(r"(body\.home-b8[^{}]*)\{([^{}]*)\}", css):
        selectors, declarations = match.groups()
        properties = dict(
            tuple(part.strip() for part in declaration.split(":", 1))
            for declaration in declarations.split(";") if declaration.strip()
        )
        for selector in selectors.split(","):
            rules[re.sub(r"\s*>\s*", ">", selector.strip())] = properties

    assert rules.get("body.home-b8 .layout>aside", {}).get("display") == "none"
    assert rules.get("body.home-b8 #right", {}).get("display") == "none"
    assert rules.get("body.home-b8 .layout", {}).get("grid-template-columns") == "1fr"
    assert "home-b8" in page.body_classes


def test_dashboard_requests_render_and_refresh_independently():
    page = Page()
    page.feed((STATIC / "index.html").read_text())
    script = STATIC.parent / next(s.split("?")[0] for s in page.scripts if s.split("?")[0].endswith("/app.js"))
    result = subprocess.run(
        ["node", "-e", FRONTEND, str(script), *page.ids],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_dashboard_routes_return_their_data(monkeypatch, tmp_path):
    from src import db, main

    monkeypatch.setattr(db, "DB", tmp_path / "dashboard.db")
    monkeypatch.setenv("ONE_TOKEN", "dashboard-test-token")
    db.init()

    async def run_sync_inline(func, *args, **kwargs):
        return func(*args)

    monkeypatch.setattr(anyio.to_thread, "run_sync", run_sync_inline)
    monkeypatch.setattr(main, "n8n_probe", lambda: "connected")
    monkeypatch.setattr(main.gateway, "enabled", lambda: True)
    department = next(iter(main.DEPTS))

    async def check():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            assert (await client.get("/api/dashboard/chat")).status_code == 401
            client.headers["X-One-Token"] = "dashboard-test-token"

            async def get(block, **params):
                response = await client.get("/api/dashboard/" + block, params=params)
                assert response.status_code == 200, response.text
                return response.json()

            assert await get("chat") == {"project_id": None, "messages": []}
            assert await get("detail") == {"project_id": None, "tasks": [], "task_rows": [], "events": []}
            assert await get("integration") == {"ai": "enabled", "n8n": "connected"}
            with db.db() as connection:
                connection.executemany(
                    "INSERT INTO projects(id, name, goal) VALUES (?, ?, '')",
                    [(1, "第一个项目"), (2, "最新项目")],
                )
                connection.executemany(
                    "INSERT INTO tasks(project_id, dept, title, status) VALUES (1, ?, ?, ?)",
                    [(department, "已完成任务", "done"), (department, "执行中任务", "running")],
                )
                connection.execute("INSERT INTO switchboard_items(kind) VALUES ('review')")
                connection.executemany(
                    "INSERT INTO messages(project_id, role, body) VALUES (?, 'user', ?)",
                    [(1, "第一条"), (2, "另一项目"), (1, "第二条")],
                )
                connection.executemany(
                    "INSERT INTO events(project_id, body) VALUES (?, ?)",
                    [(1, "启动"), (2, "另一项目的事件"), (1, "执行中")],
                )

            projects = await get("projects")
            assert projects["templates"] == list(main.TEMPLATES)
            assert [(p["id"], p["done"], p["total"]) for p in projects["projects"]] == [
                (2, 0, 0), (1, 1, 2),
            ]
            stats = await get("stats")
            assert stats["projects"] == 2
            assert stats["tasks_by_status"] == {"done": 1, "running": 1}
            assert stats["budget"] == main.read_budget()
            hero = await get("hero")
            assert hero["switchboard_open"] == 1
            assert hero["dept_status"][department]["working"]
            assert any(d["dept"] == department for d in hero["directors"])
            current = await get("chat", project_id=1)
            assert current["project_id"] == 1
            assert [m["body"] for m in current["messages"]] == ["第一条", "第二条"]
            default = await get("chat")
            assert default["project_id"] == 2
            assert [m["body"] for m in default["messages"]] == ["另一项目"]
            assert await get("chat", project_id=999) == default
            detail = await get("detail", project_id=1)
            assert detail["project_id"] == 1
            assert [task["status"] for task in detail["tasks"]] == ["done", "running"]
            assert [event["body"] for event in detail["events"]] == ["执行中", "启动"]
            default_detail = await get("detail")
            assert default_detail["project_id"] == 2
            assert [event["body"] for event in default_detail["events"]] == ["另一项目的事件"]
            assert await get("detail", project_id=999) == default_detail
            assert default_detail["task_rows"] == []
            assert [r["title"] for r in detail["task_rows"]] == ["执行中任务", "已完成任务"]
            assert all(set(r) == {"id","title","dept","status","assignee","review_stage"}
                       for r in detail["task_rows"])
            with db.db() as connection:
                connection.executemany(
                    "INSERT INTO tasks(project_id,dept,title,result,status) VALUES(1,?,?,?,'pending')",
                    [(department, f"task-{i}", "private task result") for i in range(53)],
                )
                connection.execute("INSERT INTO tasks(project_id,dept,title) VALUES (2,?,'other row')",(department,))
            updated = await get("detail", project_id=1)
            assert len(updated["tasks"]) == 55
            assert len(updated["task_rows"]) == 50
            assert updated["task_rows"][0]["title"] == "task-52"
            assert all(row["title"] != "other row" for row in updated["task_rows"])
            assert all("result" not in row for row in updated["task_rows"])
            assert [row["title"] for row in (await get("detail",project_id=2))["task_rows"]] == ["other row"]

    asyncio.run(check())


FRONTEND = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
    constructor(tag = '') { this.tag = tag; }
    children = [];
    dataset = {};
    style = {};
    classList = {toggle() {}};
    append(...nodes) {
        for (const node of nodes) node.parent = this;
        this.children.push(...nodes);
    }
    replaceChildren(...nodes) {
        this.children = [];
        this.append(...nodes);
    }
    replaceWith(node) {
        node.parent = this.parent;
        this.parent.children[this.parent.children.indexOf(this)] = node;
    }
    addEventListener(event, listener) { this[event] = listener; }
    setAttribute() {}
    *walk() {
        yield this;
        for (const child of this.children) yield* child.walk();
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    querySelectorAll(selector) {
        return [...this.walk()].filter(node => selector.startsWith('.')
            ? node.className?.split(' ').includes(selector.slice(1))
            : node.tag === selector);
    }
}

const [script, ...ids] = process.argv.slice(1);
const elements = new Map(ids.map(id => [id, new Element()]));
const requests = [];
const timers = new Map();
let timerId = 0;
const listeners={};
const window = {scrollTo() {},addEventListener(name,fn){listeners[name]=fn;}};
const bodyClasses = new Set();
const context = vm.createContext({
    window, URL,
    location: {href: 'https://example.test/'},
    sessionStorage: {getItem: () => '', removeItem: () => {}},
    document: {
        body: {classList: {toggle(name, enabled) {
            if (enabled) bodyClasses.add(name);
            else bodyClasses.delete(name);
        }}},
        createElement: tag => new Element(tag),
        getElementById: id => elements.get(id)||[...elements.get('main').walk()].find(e=>e.id===id),
    },
    setTimeout(callback, delay) {
        timers.set(++timerId, {callback, delay});
        return timerId;
    },
    clearTimeout(id) { timers.delete(id); },
    fetch(url) {
        const {pathname: path, searchParams} = new URL(url);
        return new Promise((resolve, reject) => requests.push({path, searchParams, resolve, reject}));
    },
});

const flush = () => new Promise(resolve => setImmediate(resolve));
const root = elements.get('main');
const emergencyPath = '/api/automation/emergency-stop';
const paths = [...['hero', 'projects', 'stats', 'chat', 'integration', 'detail']
    .map(name => '/api/dashboard/' + name), emergencyPath];
const has = text => [...root.walk()].some(node => node.textContent?.includes(text));
const project = (id, name, done = 0) => ({id, name, done, total: 1});
const projects = (...rows) => ({projects: rows, templates: ['建站']});
const stats = count => ({projects: count, tasks_by_status: {done: count}, budget: {}});
const chat = (project_id, body) => ({project_id, messages: [{id: 1, role: 'user', body}]});
const detail = (project_id, body, ...statuses) => ({
    project_id, events: [{body, created: '2026-12-07 12:00:00'}],
    tasks: statuses.map(status => ({status})),
});
const hero = {ai: 'enabled', switchboard_open: 0, departments: {dev: ['研发总监', []]},
    dept_status: {}, employees: [], directors: []};
function request(block) {
    const path = block === 'emergency' ? emergencyPath : '/api/dashboard/' + block;
    const index = requests.findIndex(item => item.path === path);
    assert.ok(index >= 0, 'Missing request: ' + path);
    return requests.splice(index, 1)[0];
}
function reply(item, data) { item.resolve({ok: true, json: async () => data}); }
const pollTimers = () => [...timers].filter(([, timer]) => timer.delay === 10000);
function tick() {
    const entries = pollTimers();
    assert.equal(entries.length, 1);
    const [[id, {callback}]] = entries;
    timers.delete(id);
    callback();
}
function find(id, text) {
    return [...elements.get(id).walk()].find(node => node.textContent === text);
}

async function test() {
    vm.runInContext(fs.readFileSync(script, 'utf8'), context);
    assert.ok(bodyClasses.has('home-b8'));
    assert.deepEqual(requests.map(item => item.path).sort(), [...paths].sort());
    assert.equal(pollTimers().length, 1);

    request('hero').reject(Error('组织状态暂不可用'));
    reply(request('projects'), projects(project(1, '站点项目'), project(2, '其他项目')));
    await flush();
    assert.ok(has('站点项目'));
    assert.ok(find('projects', '站点项目'));
    assert.equal(elements.get('count').textContent, '(2)');
    assert.ok(!has('研发总监'));
    assert.ok(!has('项目 1 个'));

    reply(request('stats'), stats(1));
    reply(request('detail'), detail(1, '项目启动', 'running'));
    reply(request('integration'), {ai: 'enabled', n8n: 'connected'});
    reply(request('emergency'), {emergency_stop: false});
    await flush();
    assert.ok(find('right', '项目协同与经验机制'));
    assert.ok(find('right', '当前任务概况'));
    assert.ok(find('right', '执行时间线'));
    assert.ok(find('right', '项目启动'));
    assert.equal(find('right', '工作中').parent.children[1].textContent, '1');
    assert.equal(elements.get('integration').textContent, 'AI：已配置（单次调用） / n8n：已连接');
    assert.ok(!has('首条消息'));
    reply(request('chat'), chat(1, '首条消息'));
    await flush();
    assert.ok(has('项目 1 个'));
    assert.ok(has('首条消息'));
    const composer = root.querySelector('textarea');
    const projectList = find('main', '站点项目');
    composer.value = '正在编辑';

    tick();
    assert.deepEqual(requests.map(item => item.path).sort(), [...paths].sort());
    const lateStats = request('stats');
    const lateIntegration = request('integration');
    request('detail').reject(Error('项目详情暂不可用'));
    reply(request('emergency'), {emergency_stop: true});
    reply(request('projects'), projects(project(1, '站点项目'), project(2, '其他项目')));
    reply(request('hero'), hero);
    reply(request('chat'), chat(1, '有新回复'));
    await flush();
    assert.ok(has('研发总监'));
    assert.ok(has('项目 1 个'));
    assert.ok(has('有新回复'));
    assert.strictEqual(root.querySelector('textarea'), composer);
    assert.strictEqual(find('main', '站点项目'), projectList);
    assert.equal(composer.value, '正在编辑');
    assert.ok(find('right', '项目启动'));
    assert.equal(elements.get('integration').textContent, 'AI：已配置（单次调用） / n8n：已连接');
    assert.equal(vm.runInContext('estopData.emergency_stop', context), true);
    const details = root.querySelector('details');
    details.open = true;

    tick();
    reply(request('stats'), stats(2));
    reply(request('hero'), {...hero, switchboard_open: 2});
    request('projects').reject(Error('项目暂不可用'));
    reply(request('integration'), {ai: 'not_connected', n8n: 'error'});
    reply(request('detail'), detail(1, '项目有新进展', 'done', 'done'));
    reply(request('emergency'), {emergency_stop: false});
    const oldChat = request('chat');
    await flush();
    reply(lateStats, stats(0));
    reply(lateIntegration, {ai: 'enabled', n8n: 'connected'});
    await flush();
    assert.ok(has('项目 2 个'));
    assert.ok(has('站点项目'));
    assert.ok(find('projects', '站点项目'));
    assert.equal(elements.get('count').textContent, '(2)');
    assert.equal(elements.get('integration').textContent, 'AI：未连接 / n8n：未连接');
    assert.ok(find('right', '项目有新进展'));
    assert.equal(find('right', '已验收').parent.children[1].textContent, '2');
    assert.ok(has('中央总机待办 2 项'));
    assert.equal(root.querySelector('details').open, true);

    tick();
    reply(request('projects'), projects(project(1, '站点项目', 1), project(2, '其他项目'), project(3, '新项目')));
    const oldDetail = request('detail');
    await flush();
    assert.ok(find('projects', '新项目'));
    assert.equal(elements.get('count').textContent, '(3)');
    assert.equal(find('projects', '站点项目').parent.children[2].textContent, '1/1 已验收');

    // Remove the other in-flight chat read and switch projects in the home project panel.
    request('chat');
    find('main', '其他项目').parent.click();
    const selectedChat = request('chat');
    const selectedDetail = request('detail');
    assert.equal(selectedChat.searchParams.get('project_id'), '2');
    assert.equal(selectedDetail.searchParams.get('project_id'), '2');
    assert.ok(!find('right', '项目有新进展'));
    reply(selectedChat, chat(2, '其他项目的消息'));
    reply(selectedDetail, detail(2, '其他项目的进展', 'review'));
    reply(oldChat, chat(1, '过期消息'));
    reply(oldDetail, detail(1, '过期进展', 'blocked'));
    await flush();
    assert.ok(has('其他项目的消息'));
    assert.ok(!has('过期消息'));
    assert.ok(find('right', '其他项目的进展'));
    assert.ok(!find('right', '过期进展'));

    find('nav', '系统设置').click();
    assert.ok(!bodyClasses.has('home-b8'));
    assert.equal(pollTimers().length, 0);
    elements.get('projects').append(Object.assign(new Element(), {textContent: '旧页面项目'}));
    elements.get('right').append(Object.assign(new Element(), {textContent: '旧页面进展'}));
    elements.get('integration').textContent = '旧页面接入状态';
    elements.get('count').textContent = '(99)';
    find('nav', '总览').click();
    assert.ok(bodyClasses.has('home-b8'));
    assert.equal(pollTimers().length, 1);
    assert.ok(!find('projects', '旧页面项目'));
    assert.ok(!find('right', '旧页面进展'));
    assert.equal(elements.get('integration').textContent, '正在读取接入状态');
    assert.equal(elements.get('count').textContent, '');
    const pendingStats = requests.filter(item => item.path === '/api/dashboard/stats').at(-1);
    window.onpagehide();
    assert.equal(pollTimers().length, 0);
    reply(pendingStats, stats(3));
    await flush();
    assert.ok(!has('项目 3 个'));
    window.onpageshow({persisted: true});
    assert.equal(pollTimers().length, 1);
    window.onpageshow({persisted: true});
    assert.equal(pollTimers().length, 1);
    // Only use the newest batch; previous pending replies simulate slow requests.
    requests.splice(0, requests.length - paths.length);
    reply(request('stats'), {projects: 2, tasks_by_status:{blocked:1, archived:1, unfamiliar:1}, budget:{}});
    reply(request('projects'), projects(project(2, '不再显示的项目')));
    reply(request('chat'), chat(2, '不再显示的对话'));
    reply(request('detail'), detail(2, '不再显示的时间线', 'blocked','archived','unfamiliar'));
    reply(request('hero'), hero);
    reply(request('integration'), {ai:'enabled', n8n:'connected'});
    reply(request('emergency'), {emergency_stop:false});
    await flush();
    assert.ok(has('任务 3 个'));
    for(const label of ['待人工','已归档','其他状态（unfamiliar）']){
        assert.equal(find('right',label).parent.children[1].textContent,'1');
        assert.equal(find('main',label).parent.children[2].textContent,'1');
    }
    assert.ok(has('不再显示的对话'));
    assert.equal(elements.get('task-sync').dataset.state,'synced');
    listeners.offline();
    assert.equal(elements.get('task-sync').dataset.state,'stale');
    listeners.online();
    const reconnect=request('stats');
    reply(reconnect,stats(2));
    reply(request('projects'),projects(project(2,'不再显示的项目')));
    reply(request('detail'),detail(2,'重连后的更新','running'));
    await flush();
    assert.equal(elements.get('task-sync').dataset.state,'synced');
    assert.ok(find('right','重连后的更新'));
    request('chat');request('hero');request('integration');request('emergency');
    vm.runInContext("projectChatDraft(2).body='待发私有文字';projectChatDraft(1).body='另一个项目的草稿'", context);

    tick();
    const slowChat=request('chat');
    let delayedJson;
    request('detail').resolve({ok:true,status:200,json:()=>new Promise(resolve=>{delayedJson=resolve})});
    request('stats').resolve({ok:false,status:503,json:async()=>({detail:'暂不可用'})});
    await flush();
    assert.ok(has('不再显示的对话'));
    assert.equal(pollTimers().length,1);
    request('projects').resolve({ok:false,status:401,json(){throw Error('401 response is not JSON')}});
    await flush();
    assert.ok(has('访问已锁定'));
    assert.ok(!has('不再显示的对话'));
    assert.ok(!find('right','不再显示的时间线'));
    assert.ok(!find('projects','不再显示的项目'));
    assert.equal(vm.runInContext('chatDrafts.size',context),0);
    assert.equal(pollTimers().length,0);
    reply(slowChat,chat(2,'迟到的对话'));
    delayedJson(detail(2,'迟到的时间线','done'));
    await flush();
    assert.ok(!has('迟到的对话'));
    assert.ok(!find('right','迟到的时间线'));
    requests.length=0;
    window.onpageshow({persisted:true});
    assert.equal(requests.length,0);
    assert.equal(pollTimers().length,0);
}
test().catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_project_refresh_preserves_history_and_applies_slow_responses():
    page = Page()
    page.feed((STATIC / "index.html").read_text())
    harness = FRONTEND[:FRONTEND.rindex("test().catch")] + PROJECT_REFRESH
    result = subprocess.run(
        ["node", "-e", harness, str(STATIC / "app.js"), *page.ids],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr


PROJECT_REFRESH = r"""
async function checkProject() {
    context.AbortController = AbortController;
    vm.runInContext(fs.readFileSync(script, 'utf8'), context);
    requests.length = 0;
    const node = new Element('section');
    node.id = 'task-live-list';
    const history = new Element('details');
    history.open = true;
    node.append(history);
    node.dataset.liveSnapshot = JSON.stringify([[{id: 41, status:'ready'}], []]);
    node.textContent = 'ready';
    root.replaceChildren(node);
    vm.runInContext(`
      stopDashboardRefresh();
      view='任务调度'; selected=1; overview={projects:[{id:1}],templates:[]};
      renderRight=()=>{}; renderProjectSidebar=()=>{};
      taskList=()=>{const node=make('section',detail.tasks[0].status);node.id='task-live-list';return node};
      scheduleProjectRefresh(); refreshProjectViews();
    `, context);
    const projectReply = status => ({project:{id:1},tasks:[{id:41,status}],history:[]});
    const finish = (status) => {
        const list = requests.findIndex(x=>x.path==='/api/dashboard/projects');
        assert.notEqual(list,-1);
        reply(requests.splice(list,1)[0], {projects:[{id:1}]});
        const tasks = requests.findIndex(x=>x.path==='/api/projects/1');
        assert.notEqual(tasks,-1);
        reply(requests.splice(tasks,1)[0], projectReply(status));
    };
    // A slow reply stays authoritative even across multiple poll ticks.
    tick(); tick();
    assert.equal(requests.length,2,'overlapping polling requests');
    finish('running');
    await flush();
    assert.equal(vm.runInContext('detail.tasks[0].status',context),'running');
    assert.equal(history.open,true);
    assert.equal(root.children[0],node);
    assert.equal(elements.get('task-sync').dataset.state,'pending');
    assert.equal(requests.length,2,'multiple ticks should queue one follow-up');
    history.open = false;
    finish('running');
    await flush();
    assert.equal(root.children[0].textContent,'running');
    assert.equal(elements.get('task-sync').dataset.state,'synced');
    assert.equal(requests.length,0);
    // History-only changes must still repaint the task panel.
    tick();
    reply(requests.shift(),{projects:[{id:1}]});
    reply(requests.shift(),{...projectReply('running'),history:[{task_id:41,action:'submit'}]});
    const last = root.children[0];
    await flush();
    assert.notEqual(root.children[0],last);
}
checkProject().catch(error=>{console.error(error);process.exitCode=1});
"""


def test_project_budget_read_does_not_create_a_budget_row(tmp_path, monkeypatch):
    from src import db, dispatch, main
    monkeypatch.setattr(db, "DB", tmp_path / "budget-read.sqlite")
    monkeypatch.setenv("ONE_TOKEN", "synthetic-budget-test")
    db.init()
    with db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES('synthetic budget','read-only')").lastrowid

    async def check():
        async def read(client):
            path = f"/api/projects/{pid}/budget"
            response = await client.get(path,headers={"X-One-Token":"synthetic-budget-test"})
            assert response.status_code == 200
            result=response.json()
            assert result["project_id"] == pid and result["used"] == 0
            return result

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://testserver") as client:
            assert (await read(client))["budget_total"] == dispatch.DEFAULT_PROJECT_BUDGET
            assert (await read(client))["remaining"] == dispatch.DEFAULT_PROJECT_BUDGET
            with db.db() as c:
                assert not c.execute("SELECT 1 FROM project_budgets WHERE project_id=?",(pid,)).fetchone()
                c.execute("INSERT INTO project_budgets(project_id,budget_total) VALUES(?,?)",(pid,12345))
            assert (await read(client))["remaining"] == 12345
            with db.db() as c:
                assert c.execute("SELECT budget_total FROM project_budgets WHERE project_id=?",(pid,)).fetchone()[0] == 12345

    asyncio.run(check())
