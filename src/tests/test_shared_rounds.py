"""Resume both entry points without spending a second coding round."""
from types import SimpleNamespace

import pytest

from src import chat_work, engine, lessons


@pytest.mark.parametrize("revision", [False, True])
@pytest.mark.parametrize("first_result", ["pass", "verify", "review"])
def test_resume_round_and_delivery_route(monkeypatch, revision, first_result):
    actions = []
    saved = []
    state = {"round": 2, "verified_round": 2, "last_summary": "saved",
             "baseline_commit": "base", "tier": 0}
    job = SimpleNamespace(run_id=42, state=state, ws="offline",
                          save=lambda: saved.append(dict(state)), step=lambda *a: None)
    plan = {"target": "new"}
    origin = {"run_id": 40, "target_id": 77}
    monkeypatch.setattr(engine, "MAX_ROUNDS", 2 if first_result == "pass" else 3)
    monkeypatch.setattr(engine, "Job", lambda rid: job if rid == 42 else SimpleNamespace(run_id=rid))
    monkeypatch.setattr(engine, "_set_task", lambda *a: None)
    monkeypatch.setattr(engine, "plan", lambda _: plan)
    monkeypatch.setattr(engine, "prepare_workspace", lambda *a: None)
    monkeypatch.setattr(chat_work, "_prepare_revision", lambda j, src: actions.append(("copy", src.run_id)))
    monkeypatch.setattr(engine, "_work_prompt", lambda p: "你在一个新项目的空工作区里工作")
    monkeypatch.setattr(engine, "_diff", lambda *a: ("sample", ""))
    monkeypatch.setattr(lessons, "advice_block", lambda **kw: "")
    monkeypatch.setattr(lessons, "record", lambda rid, stage, problems: actions.append(("retry", stage)) or [])

    def code(j, prompt):
        assert j.state["round"] == 3
        assert ("原成品工作区" in prompt) == revision
        assert "repair" in prompt
        actions.append(("code", j.state["round"]))
        return {"text": "fixed"}

    def verify(j, p):
        rnd = j.state["round"]
        actions.append(("verify", rnd))
        return not (rnd == 2 and first_result == "verify"), ["repair"], {"round": rnd}

    def review(j, p, summary, evidence):
        rnd = evidence["round"]
        assert j.state["verified_round"] == rnd
        actions.append(("review", summary))
        return not (rnd == 2 and first_result == "review"), ["repair"]

    monkeypatch.setattr(engine, "codex_round", code)
    monkeypatch.setattr(engine, "verify", verify)
    monkeypatch.setattr(engine, "review", review)
    monkeypatch.setattr(engine, "deliver", lambda j, p, s, ev: actions.append(("new", s)))
    monkeypatch.setattr(chat_work, "_deliver_revision",
                        lambda j, p, r, ev: actions.append(("revision", r["target_id"])))
    if revision:
        chat_work._run_revision(job, plan, origin)
    else:
        engine.run(job.run_id)

    expected = [("copy", 40)] if revision else []
    expected.append(("verify", 2))
    if first_result != "verify":
        expected.append(("review", "saved"))
    if first_result != "pass":
        if revision:
            expected.append(("retry", first_result))
        expected.extend([("code", 3), ("verify", 3), ("review", "fixed")])
        if revision and first_result == "review":
            assert saved[0]["verified_round"] == 2
        else:
            assert saved[0]["verified_round"] is None
        assert any(s.get("pending_feedback") == ["repair"] and s["verified_round"] is None
                   for s in saved)
    expected.append(("revision", 77) if revision else ("new", "saved" if first_result == "pass" else "fixed"))
    assert actions == expected
