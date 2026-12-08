"""Model-based intent with keyword fallback (gateway faked)."""
import pytest
from src import chat_router, gateway

@pytest.fixture
def ai(monkeypatch):
    monkeypatch.setattr(gateway, "enabled", lambda: True)
    replies = {}
    def ask(prompt, **kw):
        for k, v in replies.items():
            if k in prompt:
                return v, 30
        raise gateway.GatewayError("no reply")
    monkeypatch.setattr(gateway, "ask", ask)
    return replies


def test_model_overrides_keyword_misfire(ai):
    q = "预算统计这块，想让你重做一遍"
    assert chat_router.classify(q)["kind"] == "status"
    ai[q] = '{"kind": "work"}'
    r = chat_router.classify_smart(q)
    assert r["kind"] == "work" and "模型判断" in r["reason"]


def test_agreeing_model_keeps_keyword_routing(ai):
    ai["数据库主管"] = '{"kind":"qa"}'
    q = "数据库主管，索引怎么设计比较好？"
    assert chat_router.classify_smart(q) == chat_router.classify(q)


def test_fallback_when_model_fails_or_garbles(ai, monkeypatch):
    q = "帮我查一下待办账本"
    assert chat_router.classify_smart(q)["kind"] == "status"      # ask raises -> keywords
    ai[q] = "我觉得是工作"
    assert chat_router.classify_smart(q)["kind"] == "status"      # unparseable -> keywords
    monkeypatch.setattr(gateway, "enabled", lambda: False)
    assert chat_router.classify_smart("请修复预算显示，见？v47")["kind"] == "work"  # AI off -> keywords


def test_model_status_routes_to_switchboard(ai):
    q = "帮我看看现在派单都跑到哪一步了"
    ai[q] = '```json\n{"kind": "status"}\n```'
    r = chat_router.classify_smart(q)
    assert r["kind"] == "status" and r["position"] == "中央总机"
