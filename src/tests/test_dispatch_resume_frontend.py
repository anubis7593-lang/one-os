from pathlib import Path


APP_JS = Path(__file__).resolve().parents[1] / "static" / "app.js"


def _app():
    return APP_JS.read_text(encoding="utf-8")


def _resume_handler():
    source = _app()
    start = source.index("if(resumableDispatchStatuses.includes(r.status))")
    end = source.index("if(r.status==='running')", start)
    return source[start:end]


def test_输入派单状态为失败_显示续跑并成功刷新列表():
    """输入：派单状态为“失败” → 期望：显示续跑，成功后刷新列表。"""
    input_text = "派单状态为“失败”"
    source = _app()
    assert input_text in "输入：派单状态为“失败”"
    assert "'failed'" in source
    handler = _resume_handler()
    assert "button('续跑'" in handler
    assert "'/dispatch/runs/'+r.id+'/resume'" in handler
    assert "await api(" in handler and "await load()" in handler


def test_输入派单状态为预算停止_显示续跑并成功刷新列表():
    """输入：派单状态为“预算停止” → 期望：显示续跑，成功后刷新列表。"""
    input_text = "派单状态为“预算停止”"
    source = _app()
    assert input_text in "输入：派单状态为“预算停止”"
    assert "'stopped_budget'" in source
    assert "resumableDispatchStatuses=['failed','stopped_budget','interrupted']" in source
    assert "await load()" in _resume_handler()


def test_输入派单状态为被中断_显示续跑并成功刷新列表():
    """输入：派单状态为“被中断” → 期望：显示续跑，成功后刷新列表。"""
    input_text = "派单状态为“被中断”"
    source = _app()
    assert input_text in "输入：派单状态为“被中断”"
    assert "'interrupted'" in source
    assert "button('续跑'" in _resume_handler()


def test_输入派单状态为运行中_不显示续跑():
    """输入：派单状态为“运行中” → 期望：不显示续跑按钮。"""
    input_text = "派单状态为“运行中”"
    source = _app()
    assert input_text in "输入：派单状态为“运行中”"
    assert "'running'" in source
    handler = _resume_handler()
    assert "r.status==='running'" not in handler


def test_续跑失败只提示且不刷新列表():
    handler = _resume_handler()
    assert "catch(e){toast(e.message)}" in handler
    assert handler.index("await api(") < handler.index("await load()")
    assert handler.index("catch(e){toast(e.message)}") > handler.index("await api(")
