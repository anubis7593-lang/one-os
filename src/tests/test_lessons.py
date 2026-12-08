"""Lessons: signatures, feed-forward advice, change-of-method on repeats (offline)."""
import json
from pathlib import Path

from src import db, lessons, engine
from src.tests.test_engine import env, fake_codex, impl, add_test, run_status  # noqa: F401


def test_signature_program_and_review():
    assert lessons.signature("verify", "改了代码（src/a.py）但没有新增或修改任何 src/tests/ 下的测试。") == "no-tests"
    assert lessons.signature("verify", "没有修改 src/ 下的任何文件（改动只有：x）") == "no-src-change"
    a = lessons.signature("review", "src/a.py:12 没处理空输入")
    b = lessons.signature("review", "src/b.py:99 没处理空输入")
    assert a == b and a.startswith("review:")


def test_advice_block_from_history(env):
    assert lessons.advice_block() == ""
    lessons.record(101, "verify", ["改了代码（src/a.py）但没有新增或修改任何 src/tests/ 下的测试。"])
    lessons.record(102, "verify", ["改了代码（src/b.py）但没有新增或修改任何 src/tests/ 下的测试。"])
    lessons.record(103, "verify", ["没有修改 src/ 下的任何文件（改动只有：notes.md）"])
    adv = lessons.advice_block()
    assert "补测试" in adv and "2 个任务" in adv
    assert adv.index("补测试") < adv.index("不要另建副本")


def test_engine_feeds_lessons_into_prompt(env):
    lessons.record(900, "verify", ["没有修改 src/ 下的任何文件（改动只有：notes.md）"])
    fake_codex(env, [lambda ws: (impl(ws), add_test(ws))])
    engine.run(env["rid"])
    assert "以往任务的经验" in env["calls"]["codex"][0]["prompt"]
    assert "不要另建副本" in env["calls"]["codex"][0]["prompt"]


def test_same_problem_twice_changes_method(env):
    efforts, models = [], []
    seq = [impl, impl, lambda ws: add_test(ws)]
    from src import codex_client
    def rwb(project_id, prompt, workdir, **kw):
        efforts.append(kw.get("reasoning_effort"))
        models.append(kw.get("model"))
        env["calls"]["codex"].append({"prompt": prompt})
        seq.pop(0)(Path(workdir))
        return {"text": "", "tool_calls": [], "changed_files": [], "elapsed_s": 1, "thread_id": None}, 10
    env["mp"].setattr(codex_client, "run_with_budget", rwb)
    engine.run(env["rid"])
    r, steps = run_status(env["rid"])
    assert r["status"] == "done", steps
    # medium now starts on luna; the repeated problem moves the next round to sol (stronger model first, then higher effort)
    assert efforts[0] == engine.CODER_EFFORT and efforts[2] == "medium"
    assert models[0] == "openai/gpt-5.6-luna" and models[2] == "openai/gpt-6.2-sol"
    assert "第二次出现" in env["calls"]["codex"][2]["prompt"]
    assert any(s["step"] == "换方法" for s in steps)
