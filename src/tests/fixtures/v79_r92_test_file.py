from pathlib import Path


APP_JS = Path(__file__).resolve().parents[1] / 'static' / 'app.js'


def _src() -> str:
    return APP_JS.read_text(encoding='utf-8')


def test_tc1_progressive_render_after_detail_before_remaining_awaits():
    src = _src()
    detail_fetch = "const p=selected,d=p?await api('/projects/'+p):null;"
    detail_assign = "detail=d;if(ticket!==sequence)return;render();"
    after_last = "estopData=await api('/automation/emergency-stop').catch(()=>null);"
    assert detail_fetch in src
    assert detail_assign in src
    assert after_last in src
    assert src.index(detail_fetch) < src.index(detail_assign) < src.index(after_last)


def test_tc2_interval_load_30000_exists_once():
    src = _src()
    needle = 'setInterval(load,30000);'
    assert needle in src
    assert src.count(needle) == 1


def test_tc3_render_keeps_eight_pages_and_panel_calls_defined():
    src = _src()
    pages = "const pages=['总览','项目中心','任务调度','组织管理','知识经验','资源中心','系统设置','系统迭代'];"
    assert pages in src
    render_refs = [
        'hero()', 'homeProjects()', 'charts()', 'chat()',
        'dispatchPanel()', 'deployPanel()', 'taskList()', 'switchboardPanel()',
        'pendingPanel()', 'org()', 'recruitPanel()', 'perfPanel()',
        'knowledgeList()', 'resources()', 'n8nPanel()', 'codexPanel()',
        'assetList()', 'costs()', 'iterations()', 'settings()'
    ]
    for ref in render_refs:
        assert ref in src
    func_defs = [
        'function hero(', 'function homeProjects(', 'function charts(', 'function chat(',
        'function dispatchPanel(', 'function deployPanel(', 'function taskList(', 'function switchboardPanel(',
        'function pendingPanel(', 'function org(', 'function recruitPanel(', 'function perfPanel(',
        'function knowledgeList(', 'function resources(', 'function n8nPanel(', 'function codexPanel(',
        'function assetList(', 'function costs(', 'function iterations(', 'function settings('
    ]
    for fn in func_defs:
        assert fn in src


def test_tc4_final_ticket_guard_before_final_render_and_interval_uses_load():
    src = _src()
    tail = "if(ticket!==sequence)return;render()}catch(e){if(ticket===sequence)toast(e.message)}}"
    assert tail in src
    assert 'setInterval(load,30000);' in src


def test_tc5_noncritical_calls_keep_catch_null_except_overview_and_project_detail():
    src = _src()
    assert "const o=await api('/overview');" in src
    assert "await api('/overview').catch(()=>null)" not in src
    assert "d=p?await api('/projects/'+p):null" in src
    assert "await api('/projects/'+p).catch(()=>null)" not in src

    required_catches = [
        "await api('/stats/costs').catch(()=>null)",
        "await api('/models').catch(()=>null)",
        "await api('/n8n/status').catch(()=>null)",
        "await api('/codex/status').catch(()=>null)",
        "await api('/maf/status').catch(()=>null)",
        "await api('/org/performance').catch(()=>null)",
        "await api('/switchboard/items').catch(()=>null)",
        "await api('/recruit/overview').catch(()=>null)",
        "await api('/org/hierarchy').catch(()=>null)",
        "await api('/dispatch/runs').catch(()=>null)",
        "await api('/occupancy').catch(()=>null)",
        "await api('/evolution/overview').catch(()=>null)",
        "await api('/pending-tasks').catch(()=>null)",
        "await api('/iterations').catch(()=>null)",
        "await api('/automation/emergency-stop').catch(()=>null)",
        "await api(`/n8n/workflows?project_id=${p}`).catch(()=>null)",
        "await api('/n8n/templates').catch(()=>null)",
        "await api(`/n8n/events?project_id=${p}`).catch(()=>null)",
    ]
    for call in required_catches:
        assert call in src

    guarded_nullable = [
        "deploysData=p?await api(`/projects/${p}/deploys`).catch(()=>null):null",
        "projectBudgetData=p?await api('/projects/'+p+'/budget').catch(()=>null):null",
        "autoRunsData=p?await api('/automation/runs?project_id='+p).catch(()=>null):null",
    ]
    for call in guarded_nullable:
        assert call in src
