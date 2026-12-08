"""Regression tests for status replies saved by the chat endpoint."""
import pytest

from src import db, dispatch, gateway
from src.main import ChatSend, chat_send


@pytest.fixture(autouse=True)
def chat_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB", tmp_path / "one.db")
    monkeypatch.setattr(gateway, "enabled", lambda: False)
    monkeypatch.setattr(dispatch, "run_dispatch", lambda run_id: None)
    db.init()


def _answer(project_id, question):
    out = chat_send(project_id, ChatSend(body=question))
    assert out["kind"] == "status"
    with db.db() as c:
        return c.execute(
            "SELECT body FROM messages WHERE project_id=? AND role='assistant' ORDER BY id DESC LIMIT 1",
            (project_id,),
        ).fetchone()["body"]


def test_chat_lists_running_tasks_across_projects():
    chat_project = _project_id()
    first_project = _project_id("报表项目")
    second_project = _project_id("库存项目")
    with db.db() as c:
        first = c.execute(
            "INSERT INTO dispatch_runs(project_id,instruction,used_tokens) VALUES (?,?,?)",
            (first_project, "生成销售周报。\n附上各渠道的明细。", 1234),
        ).lastrowid
        dispatch.log_step(c, first, "规划", "target=new；销售周报；规模 small → openai/gpt-5.6-luna；验收 3 条")
        dispatch.log_step(c, first, "程序验收 第 1 轮", "通过")
        second = c.execute(
            "INSERT INTO dispatch_runs(project_id,instruction,used_tokens) VALUES (?,?,?)",
            (second_project, "修复库存同步", 5678),
        ).lastrowid
        dispatch.log_step(c, second, "独立复核 第 1 轮", "pass（anthropic/claude-opus-5-5）；")

    answer = _answer(chat_project, "现在在做什么任务")
    first_line = next(line for line in answer.splitlines() if f"run #{first}：" in line)
    second_line = next(line for line in answer.splitlines() if f"run #{second}：" in line)
    for value in ("生成销售周报", "1234 Token", "openai/gpt-5.6-luna", "程序验收 第 1 轮"):
        assert value in first_line
    assert "附上各渠道的明细" not in answer
    for value in ("修复库存同步", "5678 Token", "anthropic/claude-opus-5-5", "独立复核 第 1 轮"):
        assert value in second_line


def _project_id(name="聊天项目"):
    with db.db() as c:
        return c.execute("INSERT INTO projects(name,goal) VALUES (?,?)", (name, name)).lastrowid


@pytest.mark.parametrize("count", [0, 2, 4])
def test_chat_lists_up_to_three_recent_finished_tasks(count):
    chat_project = _project_id()
    execution_project = _project_id("执行项目")
    with db.db() as c:
        records = [
            ("done", "完成", 110, "2026-12-08 09:00:00"),
            ("failed", "失败", 220, "2026-12-08 08:00:00"),
            ("cancelled", "取消", 330, "2026-12-08 10:00:00"),
            ("stopped_budget", "预算用尽", 440, "2026-12-08 11:00:00"),
        ][:count]
        runs = [
            (c.execute(
                "INSERT INTO dispatch_runs(project_id,instruction,status,used_tokens,finished) VALUES (?,?,?,?,?)",
                (execution_project, "执行任务", status, tokens, finished),
            ).lastrowid, result, tokens, finished)
            for status, result, tokens, finished in records
        ]

    answer = _answer(chat_project, "现在在做什么任务")
    assert "没有在运行的任务" in answer
    lines = [line for line in answer.splitlines() if line.startswith("run #")]
    recent = sorted(runs, key=lambda run: run[3], reverse=True)[:3]
    assert len(lines) == len(recent)
    for line, (run_id, result, tokens, _) in zip(lines, recent):
        assert f"run #{run_id}：" in line
        assert result in line
        assert f"{tokens} Token" in line


@pytest.mark.parametrize("ai_enabled", [False, True])
def test_chat_reports_only_global_budget(monkeypatch, ai_enabled):
    monkeypatch.setattr(gateway, "enabled", lambda: ai_enabled)
    monkeypatch.setattr(db, "read_global_budget", lambda: {"total": 50_000_000, "used": 12_345})

    def unexpected_call(*args, **kwargs):
        pytest.fail("明确的预算查询不应调用模型")

    monkeypatch.setattr(gateway, "ask", unexpected_call)
    answer = _answer(_project_id(), "预算还剩多少")
    assert answer == "ONE-OS 全局预算已用 12345 Token，总额 50000000 Token，剩余 49987655 Token。"
    assert "150000" not in answer
    assert "本项目上限" not in answer
