"""Exercise the shipped dashboard against isolated ONE OS SQLite/ASGI reads.

The DOM/fetch clock is simulated; no model, workflow or deployment is invoked.
"""
import asyncio
import json
from pathlib import Path
import subprocess

import anyio
import httpx

from src.tests.test_dashboard_refresh import FRONTEND, Page

STATIC = Path(__file__).resolve().parents[1] / "static"


def _page():
    page = Page()
    page.feed((STATIC / "index.html").read_text(encoding="utf-8"))
    return page


def _run(scenario, data=None):
    harness = FRONTEND.split("async function test() {")[0] + r"""
const data=JSON.parse(fs.readFileSync(0,'utf8'));
context.document.createElementNS=(_,tag)=>new Element(tag);
Object.defineProperty(Element.prototype, 'innerHTML', {
    set(){ throw Error('Do not render the dashboard from HTML strings'); }
});
Element.prototype.setAttribute=function(k,v){(this.attrs??={})[k]=String(v)};
const run=source=>vm.runInContext(source,context);
const panel=name=>[...root.walk()].find(n=>n.dataset.block===name);
const visible=(node,text)=>[...node.walk()].some(n=>n.textContent?.includes(text));
const respond=async snapshot=>{
    for(const name of ['hero','projects','stats','detail','chat','integration','emergency']){
        reply(request(name),snapshot[name]);
    }
    await flush();
};
async function scenario(){
    run(fs.readFileSync(script,'utf8'));
""" + scenario + r"""
}
scenario().catch(error=>{ console.error(error); process.exitCode=1; });
"""
    result = subprocess.run(
        ["node", "-e", harness, str(STATIC / "app.js"), *_page().ids],
        input=json.dumps(data, ensure_ascii=False), capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr


def test_shell_uses_only_runtime_scripts_not_demo_or_login_handlers():
    page = _page()
    assert len(page.ids) == len(set(page.ids))
    assert {script.split("?")[0] for script in page.scripts} == {
        "static/app.js", "static/product_clip.js", "static/social_drafts_ui.js",
        "static/product_mask_editor.js",
    }
    for name in ("index.html", "app.js"):
        source = (STATIC / name).read_text(encoding="utf-8")
        for demo in ("ONE_OS_DATA", "UI 重构原型", "体验完整开机", "1.26 亿", "98.2%", "¥124,320", "6/6 正常"):
            assert demo not in source


def test_real_dashboard_data_replaces_demo_and_follows_project(monkeypatch, tmp_path):
    from src import db, main

    database = tmp_path / "cockpit.db"
    monkeypatch.setattr(main, "DB", database)
    monkeypatch.setattr(db, "DB", database)
    monkeypatch.setattr(main, "n8n_probe", lambda: "not_configured")
    monkeypatch.setattr(main.gateway, "enabled", lambda: False)
    monkeypatch.setenv("ONE_TOKEN", "cockpit-fixture")
    monkeypatch.setenv("ONE_CALLS_FILE", str(tmp_path / "calls.jsonl"))
    db.init()

    async def inline(func, *args, **kwargs):
        return func(*args)

    monkeypatch.setattr(anyio.to_thread, "run_sync", inline)

    async def snapshots():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://testserver"
        ) as client:
            assert (await client.get("/api/dashboard/detail")).status_code == 401
            client.headers["X-One-Token"] = "cockpit-fixture"

            async def read(path, **params):
                response = await client.get("/api/" + path, params=params)
                assert response.status_code == 200, response.text
                return response.json()

            async def dashboard(**params):
                return {
                    "hero": await read("dashboard/hero"),
                    "stats": await read("dashboard/stats"),
                    "projects": await read("dashboard/projects"),
                    "chat": await read("dashboard/chat", **params),
                    "detail": await read("dashboard/detail", **params),
                    "integration": await read("dashboard/integration"),
                    "emergency": await read("automation/emergency-stop"),
                }

            empty = await dashboard()
            with db.db() as c:
                c.executemany("INSERT INTO projects(id,name,goal) VALUES(?,?,'')",
                              [(911, "海蓝样片"), (912, "星河站点")])
                c.executemany(
                    "INSERT INTO tasks(project_id,title,dept,status,result) VALUES(?,?,?,?,'不要展示任务私有成果')",
                    [(911, "海蓝审片", "quality", "review")] +
                    [(912, f"站点步骤{i}", "tech", "done") for i in range(51)] +
                    [(912, "<b>未转义的标题</b>", "tech", "running")],
                )
                c.executemany("INSERT INTO events(project_id,body) VALUES(?,?)",
                              [(911, "海蓝待审"), (912, "站点已启动")])
                c.executemany("INSERT INTO messages(project_id,role,body) VALUES(?,'user',?)",
                              [(911, "海蓝消息"), (912, "星河消息")])
            (tmp_path / "one-budget.json").write_text('{"budget":200,"used":222}')
            latest = await dashboard()
            with db.db() as c:
                c.execute("UPDATE tasks SET status='done' WHERE project_id=912 AND status='running'")
                c.execute("INSERT INTO events(project_id,body) VALUES(912,'站点已验收')")
            changed = await dashboard()
            previous = await dashboard(project_id=911)
            return {"empty": empty, "initial": latest, "changed": changed, "previous": previous}

    _run(r"""
    await respond(data.empty);
    assert.equal(root.querySelector('.cockpit-distribution').dataset.total,'0');
    assert.ok(has('预算未配置或不可用'));
    assert.ok(has('＋ 新建项目'));
    tick();
    await respond(data.initial);
    assert.ok(has('项目 2 个 · 任务 53 个'));
    assert.equal(root.querySelector('.task-flow').dataset.total,'52');
    assert.ok(has('111%'),'unclamped budget overrun must remain visible');
    assert.ok(has('星河消息') && has('站点已启动') && !has('海蓝待审'));
    const rows=root.querySelectorAll('.task-entry');
    if(data.initial.detail.task_rows){
        assert.equal(rows.length,50);
        assert.ok(has('<b>未转义的标题</b>'));
    }else{
        assert.equal(rows.length,0);
        assert.ok(has('未提供任务明细'));
    }
    assert.ok(!has('不要展示任务私有成果'));
    assert.equal(root.querySelectorAll('.hub-card').length,6);
    const editor=root.querySelector('textarea');
    editor.value='未发送的草稿';
    editor.input();
    tick();
    await respond(data.changed);
    assert.ok(has('站点已验收'));
    assert.strictEqual(root.querySelector('textarea'),editor);
    assert.equal(editor.value,'未发送的草稿');
    const list=root.querySelector('.cockpit-distribution');
    assert.equal(find('main','已验收').parent.children[2].textContent,'52');
    find('main','海蓝样片').parent.click();
    assert.ok(!has('星河消息')&&!has('站点已启动')&&!has('站点已验收'),'old project flashed after switch');
    await respond(data.previous);
    assert.equal(root.querySelector('textarea').value,'');
    assert.equal(root.querySelector('.task-flow').dataset.total,'1');
    assert.ok(has('海蓝消息')&&has('海蓝待审'));
    assert.strictEqual(root.querySelector('.cockpit-distribution'),list,'global count is not the selected count');
    tick();
    await respond({...data.previous,stats:{...data.previous.stats,tasks_by_status:null}});
    assert.equal(panel('stats').dataset.stale,'true');
    assert.equal(root.querySelector('.cockpit-distribution').dataset.total,'53');
    tick();
    await respond(data.previous);
    assert.equal(panel('stats').dataset.stale,'false');
    const search=elements.get('global-search-input');
    search.value='海蓝';
    search.oninput();
    assert.ok(visible(elements.get('global-search-results'),'海蓝样片'));
    tick();
    request('projects').resolve({status:401,ok:false});
    await flush();
    assert.ok(has('访问已锁定'));
    assert.ok(!has('海蓝') && !has('星河'));
    assert.equal(search.value,'');
    assert.equal(elements.get('global-search-results').children.length,0);
    assert.equal(elements.get('pending-count').textContent,'');
    assert.equal(pollTimers().length,0);
    """, asyncio.run(snapshots()))


def test_ledger_has_real_gaps_and_handles_old_servers_without_task_rows():
    _run(r"""
    const points=run(`ledgerWindow({
      '2026-11-30':{prompt_tokens:10,completion_tokens:20},
      '2026-12-02':{prompt_tokens:0,completion_tokens:0},
      '2026-12-03':{prompt_tokens:NaN,completion_tokens:1}
    },4,Date.UTC(2026,11,3))`);
    assert.deepEqual(Array.from(points,p=>p.value),[30,null,0,null]);
    assert.equal(run("cockpitBudget({used:0,total:0})"),null);
    assert.throws(()=>run("cockpitDistribution({done:-1})"));
    assert.throws(()=>run("cockpitDistribution({done:'1'})"));
    const legacy={hero,projects:projects(project(1,'旧接口')),stats:stats(1),
      chat:chat(1,'内容'),detail:detail(1,'更新','done'),integration:{},emergency:{}};
    await respond(legacy);
    assert.ok(has('未提供任务明细'));
    const btn=find('main','读取用量记录');
    btn.click();
    const ledger=requests.shift();
    assert.equal(ledger.path,'/api/stats/costs');
    const now=new Date().toISOString().slice(0,10);
    reply(ledger,{by_day:{[now]:{prompt_tokens:43,completion_tokens:64}}});
    await flush();
    assert.ok(has('107 Token'));
    assert.equal(root.querySelector('.ledger-plot').querySelectorAll('circle').length,1);
    tick();
    await respond(legacy);
    assert.equal(requests.length,0,'re-reading a full cost ledger on every 10s tick');
    """)


def test_project_filter_task_actions_and_isolated_claim(monkeypatch, tmp_path):
    """Use real temp DB reads and an actual start transition, never Codex or n8n."""
    from src import db, main

    database = tmp_path / "modules.db"
    monkeypatch.setattr(main, "DB", database)
    monkeypatch.setattr(db, "DB", database)
    monkeypatch.setenv("ONE_TOKEN", "isolated-projects")
    db.init()
    with db.db() as c:
        c.executemany("INSERT INTO projects(id,name,goal) VALUES(?,?,'')",
                      [(911, "旧版项目"), (912, "站点验收"), (913, "空项目")])
        c.executemany(
            "INSERT INTO tasks(id,project_id,title,dept,status,review_stage) VALUES(?,?,?,?,?,?)",
            [(9111, 911, "旧版验收", "quality", "done", ""),
             (9121, 912, "领取站点制作", "tech", "ready", ""),
             (9122, 912, "站点最终确认", "quality", "review", "final_user"),
             (9123, 912, "交付受阻", "ops", "blocked", "")],
        )

    async def inline(func, *args, **kwargs):
        return func(*args)
    monkeypatch.setattr(anyio.to_thread, "run_sync", inline)

    async def snapshots():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://testserver",
            headers={"X-One-Token": "isolated-projects"},
        ) as client:
            async def read(path):
                response = await client.get("/api/" + path)
                assert response.status_code == 200, response.text
                return response.json()

            projects = await read("dashboard/projects")
            old = await read("projects/911")
            initial = await read("projects/912")
            result = await client.post("/api/projects/912/tasks/9121", json={"action": "start"})
            assert result.status_code == 200, result.text
            changed = await read("projects/912")
            assert changed["tasks"][0]["status"] == "running"
            assert changed["history"][0]["action"] == "start"
            assert (await read("projects/911")) == old
            return {"projects": projects, "departments": main.DEPTS, "old": old, "initial": initial,
                    "changed": changed, "start": result.json()}

    _run(r"""
    context.AbortController=AbortController;
    requests.length=0;
    const writes=[];
    let current=data.initial;
    const overview={...data.projects,departments:data.departments,integration:{}};
    context.fetch=async(url,options)=>{
        const path=new URL(url).pathname;
        let value=null;
        if(options.method==='POST'){
            writes.push([path,JSON.parse(options.body)]);
            value=data.start;
            current=data.changed;
        }else if(path==='/api/overview')value=overview;
        else if(path==='/api/dashboard/projects')value=data.projects;
        else if(path==='/api/projects/912')value=current;
        else if(path==='/api/projects/911')value=data.old;
        else if(path==='/api/automation/emergency-stop')value={emergency_stop:false};
        return {ok:true,json:async()=>value};
    };
    run("selected=912");
    await run("openModule('项目中心')");
    assert.ok(has('项目进度与验收')&&has('当前项目 · #912 站点验收'));
    const projectRows=root.querySelector('tbody').children;
    assert.equal(projectRows.length,3);
    assert.ok(visible(projectRows[0],'暂无任务'));
    assert.ok(visible(projectRows[1],'尚未验收'));
    assert.ok(visible(projectRows[2],'全部验收'));
    const search=root.querySelector('.os-input');
    search.value='旧版';search.input();
    assert.deepEqual(projectRows.map(row=>row.hidden),[true,true,false]);
    search.value='';search.input();
    const pill=(label)=>root.querySelectorAll('.pill-tab').find(n=>n.textContent===label);
    pill('全部验收').click();
    assert.deepEqual(projectRows.map(row=>row.hidden),[true,true,false]);
    await run("openModule('任务调度')");
    assert.ok(has('任务调度与审核'));
    assert.ok(has('总机事项暂不可用')&&has('待办账本暂不可用'));
    assert.ok(!has('共 0 项')&&!has('待办 0 项'));
    assert.ok(has('＋ 登记待办'));
    const taskRows=root.querySelector('tbody').children;
    pill('待审核').click();
    assert.equal(taskRows.filter(row=>!row.hidden).length,1);
    assert.ok(visible(taskRows.find(row=>!row.hidden),'站点最终确认'));
    pill('全部').click();
    const byId=id=>context.document.getElementById(id);
    byId('show-task-9122').click();
    assert.ok(has('用户确认最终授权'));
    assert.ok(!find('main','审核通过'));
    byId('show-task-9123').click();
    assert.ok(has('人工接手'));
    assert.ok(!has('用户确认最终授权'));
    assert.equal(writes.length,0);
    byId('show-task-9121').click();
    find('main','领取').click();
    await flush();
    assert.deepEqual(writes,[['/api/projects/912/tasks/9121',{action:'start'}]]);
    assert.ok(has('提交成果')&&has('执行（Codex）'));
    assert.ok(has('领取站点制作 · start'));
    assert.equal(writes.length,1,'opening a task must not execute it');
    const picker=root.querySelector('.os-select');
    picker.value='911';
    await picker.change();
    assert.ok(has('旧版验收'));
    assert.ok(!has('领取站点制作')&&!has('站点最终确认'));
    assert.equal(writes.length,1);
    """, asyncio.run(snapshots()))


def test_organization_holders_and_knowledge_isolation(monkeypatch, tmp_path):
    from src import db, main

    database = tmp_path / "knowledge.db"
    monkeypatch.setattr(main, "DB", database)
    monkeypatch.setattr(db, "DB", database)
    monkeypatch.setenv("ONE_TOKEN", "isolated-library")
    monkeypatch.setattr(main, "n8n_probe", lambda: "not_configured")
    monkeypatch.setattr(main, "codex_probe", lambda: "not_configured")
    monkeypatch.setattr(main.gateway, "enabled", lambda: False)
    monkeypatch.setattr(main.gateway, "fused_available", lambda: False)
    monkeypatch.setattr(main.conflict, "catalog", lambda: [])
    db.init()
    with db.db() as c:
        c.executemany("INSERT INTO projects(id,name,goal) VALUES(?,?,'')",
                      [(911, "样片"), (912, "验收")])
        c.executemany("INSERT INTO employees(dept,position,model,state) VALUES(?,?,?,?)", [
            ("tech", "技术总监", "test-engine-A", "primary"),
            ("tech", "技术总监", "test-engine-B", "backup"),
            ("ops", "运营总监", "test-engine-C", "candidate"),
        ])
        c.execute("UPDATE employees SET qualifications_json=? WHERE model=?",
                  (json.dumps(["页面联调", "组件开发"]), "test-engine-A"))
        c.executemany(
            "INSERT INTO knowledge(id,project_id,title,body,scope,status) VALUES(?,?,?,?,?,?)",
            [(1, 911, "源项目私有", "只属于样片的经验", "private", "active"),
             (2, 911, "共享细节表", "灯光 <b>照度</b>", "shared", "active"),
             (3, 912, "验收规则", "不更改纹理", "private", "active"),
             (4, 912, "退役结论", "不再使用", "shared", "retired")],
        )

    async def inline(func, *args, **kwargs):
        return func(*args)
    monkeypatch.setattr(anyio.to_thread, "run_sync", inline)

    async def snapshots():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://testserver",
            headers={"X-One-Token": "isolated-library"},
        ) as client:
            async def read(path):
                response = await client.get("/api/" + path)
                assert response.status_code == 200, response.text
                return response.json()

            overview = await read("overview")
            hierarchy = await read("org/hierarchy")
            initial = await read("projects/912")
            assert [k["id"] for k in initial["knowledge"]] == [3, 2]
            path = "/api/projects/912/refs"
            rejected = await client.post(path, json={"knowledge_id": 1})
            assert rejected.status_code == 404
            result = await client.post(path, json={"knowledge_id": 2})
            assert result.status_code == 200
            updated = await read("projects/912")
            assert [k["id"] for k in updated["knowledge"] if k["linked"]] == [2]
            return {"overview": overview, "hierarchy": hierarchy,
                    "initial": initial, "updated": updated, "original": await read("projects/911"),
                    "linked": result.json()}

    _run(r"""
    requests.length=0;
    const writes=[];
    let loaded=data.initial;
    let outage=false;
    context.fetch=async(url,opts)=>{
        const path=new URL(url).pathname;
        let value=null;
        if(opts.method==='POST'){
            writes.push([path,JSON.parse(opts.body)]);
            loaded=data.updated;
            value=data.linked;
        }else if(path==='/api/overview')value=data.overview;
        else if(path==='/api/org/hierarchy')value=data.hierarchy;
        else if(path==='/api/projects/912')value=loaded;
        else if(path==='/api/projects/911'){
            if(outage)return {ok:false,status:503,json:async()=>({detail:'临时离线'})};
            value=data.original;
        }else if(path==='/api/automation/emergency-stop')value={emergency_stop:false};
        return {ok:true,json:async()=>value};
    };
    run("selected=912");
    await run("openModule('组织管理')");
    assert.ok(has('岗位矩阵')&&has('＋ 登记候选员工'));
    const hubs=root.querySelector('.org-hubs').children;
    assert.equal(hubs.length,6);
    hubs.find(x=>visible(x,'技术中枢')).click();
    assert.ok(has('test-engine-A')&&has('test-engine-B')&&!has('test-engine-C'));
    assert.ok(has('岗位资格：页面联调、组件开发'));
    const matrix=root.querySelector('tbody');
    assert.ok(visible(matrix,'前端主管')&&!visible(matrix,'电商主管'));
    hubs.find(x=>visible(x,'运营中枢')).click();
    assert.ok(has('test-engine-C')&&!has('test-engine-B'));
    assert.ok(visible(matrix,'广告投放主管'));
    run("hierData=null; render()");
    assert.ok(has('组织架构暂不可用')&&has('test-engine-A'));
    await run("openModule('知识经验')");
    assert.ok(has('验收规则')&&has('共享细节表'));
    assert.ok(!has('只属于样片')&&!has('退役结论'));
    const search=context.document.getElementById('kb-search-input');
    search.value='照度';search.input();
    assert.ok(!has('验收规则')&&has('灯光 <b>照度</b>'));
    assert.equal(writes.length,0);
    const cite=find('main','引用到当前项目');
    const first=cite.click();
    search.input();
    await find('main','引用到当前项目').click();
    await first;
    assert.deepEqual(writes,[['/api/projects/912/refs',{knowledge_id:2}]]);
    root.querySelectorAll('.chat-item').find(btn=>visible(btn,'外部共享')).click();
    assert.ok(has('当前项目已引用')&&!has('引用到当前项目'));
    const picker=root.querySelector('.os-select');
    picker.value='911';
    outage=true;
    await picker.change();
    assert.ok(has('项目数据读取失败')&&!has('灯光'));
    outage=false;
    await find('main','重新读取').click();
    assert.ok(has('源项目私有')&&!has('不更改纹理')&&!has('当前项目已引用'));
    assert.equal(writes.length,1);
    """, asyncio.run(snapshots()))


def test_resource_ledger_controls_and_iteration_drilldown_use_confirmed_records(monkeypatch, tmp_path):
    from datetime import datetime, timezone
    from src import db, main

    database = tmp_path / "operations.db"
    monkeypatch.setattr(main, "DB", database)
    monkeypatch.setattr(db, "DB", database)
    monkeypatch.setenv("ONE_TOKEN", "isolated-operations")
    monkeypatch.setattr(main, "n8n_probe", lambda: "not_configured")
    monkeypatch.setattr(main, "codex_probe", lambda: "not_configured")
    monkeypatch.setattr(main.n8n_client, "config", lambda: ("", ""))
    monkeypatch.setattr(main.gateway, "enabled", lambda: False)
    monkeypatch.setattr(main.gateway, "fused_available", lambda: False)
    monkeypatch.setattr(main.conflict, "catalog", lambda: [])
    monkeypatch.setattr(main, "read_budget", lambda: {"used": 152, "total": 1000})
    ledger = tmp_path / "calls.jsonl"
    monkeypatch.setenv("ONE_CALLS_FILE", str(ledger))
    ledger.write_text(json.dumps({"ts": datetime.now(timezone.utc).isoformat(),
                                  "model": "fixture-model-Z", "project_id": 914,
                                  "prompt_tokens": 77, "completion_tokens": 31}) + "\n")
    db.init()
    with db.db() as c:
        c.execute("INSERT INTO projects(id,name,goal) VALUES(914,'运维验证','')")
        c.execute("INSERT INTO deploy_targets(id,project_id,kind,name,slug,port,target_path) "
                  "VALUES(31,914,'static','测试目标','test',9321,'isolated')")
        c.execute("INSERT INTO deploy_runs(target_id,project_id,version,status) "
                  "VALUES(31,914,'sample-301','failed')")
        c.execute("INSERT INTO iteration_records(version,version_no,category,title,status,sections_json) "
                  "VALUES('fixture-v1',1,'案例 & 分析','失败记录回溯','open',?)",
                  (json.dumps({"问题": "故障记录一"}),))

    async def inline(func, *args, **kwargs):
        return func(*args)
    monkeypatch.setattr(anyio.to_thread, "run_sync", inline)

    async def snapshot():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://testserver",
            headers={"X-One-Token": "isolated-operations"},
        ) as client:
            paths = ["overview", "stats/costs", "projects/914", "projects/914/deploys",
                     "automation/emergency-stop", "rules/enforcement", "iterations", "iterations/records"]
            result = {}
            for path in paths:
                query = {"category": "案例 & 分析"} if path == "iterations/records" else {}
                response = await client.get("/api/" + path, params=query)
                assert response.status_code == 200, response.text
                result["/api/" + path] = response.json()
            return result

    _run(r"""
    requests.length=0;
    const writes=[];
    const reads=[];
    let bad=false;
    context.fetch=async(url,opts)=>{
        const {pathname,searchParams}=new URL(url);
        if(opts.method==='POST')writes.push(pathname);
        const value=data[pathname];
        reads.push([pathname,searchParams.get('category')]);
        if(pathname==='/api/iterations/records'&&bad){
            return {ok:true,json:async()=>({...value,category:'另一类别'})};
        }
        return {ok:true,json:async()=>value||null};
    };
    run("selected=914");
    await run("openModule('资源中心')");
    assert.ok(has('fixture-model-Z')&&has('测试目标')&&has('152 / 1000'));
    assert.ok(has('峰值')&&has('108 Token'));
    assert.ok(!has('已上线')&&!has('已连接')&&!has('99.6%'));
    assert.ok(has('启用紧急停止'),'n8n lookup failure must not hide the global stop');
    find('main','按项目').click();
    assert.ok(visible(root.querySelector('.table-wrap'),'运维验证'));
    run("costsData=null; render()");
    assert.ok(has('读取账本失败')&&!has('fixture-model-Z')&&!has('108 Token'));
    await run("openModule('系统设置')");
    assert.ok(has('保存 n8n API Key')&&has('＋ 记录工作规则')&&has('启用紧急停止'));
    assert.ok(!has('已授权')&&has('未设置'));
    assert.equal(reads.some(([p])=>p==='/api/rules/enforcement'),false);
    await find('main','核对执行点').click();
    assert.ok(has('待生效')&&has('gate_check')&&has('不代表测试已通过'));
    await run("openModule('系统迭代')");
    assert.ok(has('sample-301')&&has('failed')&&has('案例 & 分析'));
    assert.ok(!has('失败记录回溯'),'must not preload group detail');
    const row=()=>root.querySelectorAll('tr').find(n=>visible(n,'案例 & 分析'));
    bad=true;
    await row().querySelector('button').click();
    assert.ok(has('迭代分类不匹配')&&!has('失败记录回溯'));
    bad=false;
    await find('main','重试读取').click();
    assert.ok(has('失败记录回溯')&&has('未解决')&&has('故障记录一'));
    assert.deepEqual(reads.at(-1),['/api/iterations/records','案例 & 分析']);
    find('main','← 返回类别列表').click();
    assert.ok(!has('故障记录一')&&has('案例 & 分析'));
    assert.deepEqual(writes,[],'resource/control reads and navigation must never execute actions');
    """, asyncio.run(snapshot()))
