"""Model-based intent with keyword fallback (gateway faked)."""
import pytest
from src import chat_router, gateway

VERSION_MARKER_ORDER = "给1号加一个功能：预算显示改进。背景：上次版本？v47 有问题"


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
    assert chat_router.classify(VERSION_MARKER_ORDER)["kind"] == "status"   # the old bug
    ai[VERSION_MARKER_ORDER] = '{"kind": "work"}'
    r = chat_router.classify_smart(VERSION_MARKER_ORDER)
    assert r["kind"] == "work" and "模型判断" in r["reason"]


def test_agreeing_model_keeps_keyword_routing(ai):
    ai["数据库主管"] = '{"kind":"qa"}'
    q = "数据库主管，索引怎么设计比较好？"
    assert chat_router.classify_smart(q) == chat_router.classify(q)


def test_fallback_when_model_fails_or_garbles(ai, monkeypatch):
    q = "预算还剩多少？"
    assert chat_router.classify_smart(q)["kind"] == "status"      # ask raises -> keywords
    ai[q] = "我觉得是工作"
    assert chat_router.classify_smart(q)["kind"] == "status"      # unparseable -> keywords
    monkeypatch.setattr(gateway, "enabled", lambda: False)
    assert chat_router.classify_smart(VERSION_MARKER_ORDER)["kind"] == "status"  # AI off -> keywords


def test_model_status_routes_to_switchboard(ai):
    q = "帮我看看现在派单都跑到哪一步了"
    ai[q] = '```json\n{"kind": "status"}\n```'
    r = chat_router.classify_smart(q)
    assert r["kind"] == "status" and r["position"] == "中央总机"
