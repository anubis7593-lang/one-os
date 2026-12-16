"""Plan contextual chat work and execute revisions of standalone deliverables."""
import io
import json
import shutil
import traceback
import zipfile

from . import autonomy, deploy, engine, lessons
from .chat_router import TERMINAL_RUN, _one_sentence
from .db import db


def recent_tasks(run_id):
    statuses = ",".join("?" for _ in TERMINAL_RUN)
    with db() as c:
        rows = c.execute(
            "SELECT r.id AS run_id, r.status, t.id AS task_id, prior.revision_deploy_run_id, "
            "COALESCE(NULLIF(r.instruction, ''), prior.user_body) AS goal, "
            "COALESCE(NULLIF(t.result, ''), r.error) AS result, r.deliver_url AS url, "
            "d.evidence_json AS deployment_evidence "
            "FROM chat_jobs current JOIN chat_jobs prior "
            "ON prior.project_id=current.project_id AND prior.id<current.id "
            "LEFT JOIN dispatch_runs r ON r.id=prior.run_id "
            "LEFT JOIN tasks t ON t.id=(SELECT MIN(id) FROM tasks WHERE project_id=r.project_id) "
            "LEFT JOIN deploy_runs d ON d.id=prior.revision_deploy_run_id AND d.status='success' "
            f"WHERE current.run_id=? AND (r.status IN ({statuses}) "
            "OR (r.id IS NULL AND prior.status='delivered')) "
            "ORDER BY COALESCE(NULLIF(r.finished, ''), prior.created) DESC, prior.id DESC LIMIT 30",
            (run_id, *TERMINAL_RUN),
        ).fetchall()
    rows = [dict(row) for row in rows]
    for task in rows:
        if not task["url"] and task["deployment_evidence"]:
            url = deploy.deployed_url(task["deployment_evidence"])
            if url:
                task.update(url=url, result="成品已完成并上线：%s" % url)
    # The 3 most recent finished tasks, plus the 3 most recent live deliverables even if
    # older: a follow-up like "change that website" must still find the site when other
    # tasks were finished in between.
    history = rows[:3]
    seen = {r["run_id"] for r in history}
    for task in rows[3:]:
        if task["url"] and task["run_id"] not in seen and len(history) < 6:
            history.append(task)
            seen.add(task["run_id"])
    return history


def _plan(job, history):
    if "plan" in job.state:
        return job.state["plan"]
    summaries = [{"run_id": row["run_id"], "goal": _one_sentence(row["goal"]),
                  "result": _one_sentence(row["result"]), "url": row["url"] or ""} for row in history]
    instruction = job.instruction
    job.instruction += (
        "\n\n同一对话最近已结束的任务（从最近到最早，仅供理解指代）：\n"
        + json.dumps(summaries, ensure_ascii=False)
        + "\n结合这些记录理解当前需求。若用户要求修改其中一个已完成的独立项目成品，"
        'target 用 "new"，并在工作单 JSON 中加 "revision_of"，值为该成品的整数 run_id。'
        "把所需修改及应保留的功能写入工作单。验收点只写工作区副本里的文件内容（上线由系统在复核后检查授权并执行，不要写线上地址、生产路径或部署结果的要求）。若是全新任务、修改 ONE-OS 本身或无法确定成品，"
        "revision_of 用 null。"
    )
    try:
        return engine.plan(job)
    finally:
        job.instruction = instruction


def _original_target(source, row):
    with db() as c:
        if row["revision_deploy_run_id"]:
            linked = c.execute(
                "SELECT target_id FROM deploy_runs WHERE id=? AND status='success'",
                (row["revision_deploy_run_id"],),
            ).fetchone()
            if linked:
                return linked["target_id"]
        if not row["url"]:
            return None
        targets = c.execute(
            "SELECT t.id, t.port FROM deploy_targets t WHERE t.project_id=? "
            "AND t.kind IN ('static','python') AND EXISTS (SELECT 1 FROM deploy_runs d "
            "WHERE d.target_id=t.id AND d.status='success')",
            (source.pid,),
        ).fetchall()
    for target in targets:
        local = "http://127.0.0.1:%d/" % target["port"]
        if row["url"] in (local, deploy.public_url_from_local(local)):
            return target["id"]
    return None


def _select_revision(plan, history):
    source_id = plan.get("revision_of")
    if plan["target"] != "new" or type(source_id) is not int:
        return None
    for row in history:
        if row["run_id"] == source_id and row["task_id"] and row["status"] in ("done", "done_partial"):
            source = engine.Job(source_id)
            if (source.state.get("plan") or {}).get("target") == "new":
                return {"run_id": source_id, "target_id": _original_target(source, row)}
    return None


def _prepare_revision(job, source):
    if job.state.get("ws_ready"):
        return
    job.check_stop()
    if not source.ws.is_dir():
        raise engine.EngineError("找不到 run #%d 的成品工作区" % source.run_id)
    if job.ws.exists():
        shutil.rmtree(job.ws)
    shutil.copytree(source.ws, job.ws, symlinks=True,
                    ignore=shutil.ignore_patterns(*engine.DEPLOY_EXCLUDE))
    for args in (("init", "-q"), ("add", "-A"), ("commit", "-q", "--allow-empty", "-m", "baseline"),
                 ("rev-parse", "HEAD")):
        rc, output = engine._git(job.ws, *args)
        if rc:
            raise engine.EngineError("工作区初始化失败：%s" % output[-300:])
    job.state.update(ws_ready=True, baseline_commit=output.strip(), baseline_failed=[])
    job.save()
    job.step("准备工作区", "run #%d 的成品工作区副本" % source.run_id)


def _check_revision_handoff(job, target_id, deploy_id, approval):
    """Retire only our newly created, unstarted row if stopped at commit."""
    stopped = None
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            engine._require_active_delivery(c, job)
        except engine.Stop as exc:
            stopped = exc
            c.execute("UPDATE deploy_runs SET status='cancelled', authorized_by='', "
                      "finished=CURRENT_TIMESTAMP WHERE id=? AND target_id=? AND step_index=0 "
                      "AND status=? AND authorized_by=?",
                      (deploy_id, target_id, "running" if approval else "awaiting_authorization", approval))
    if stopped is not None:
        # Raising inside the transaction would roll back the cancellation.
        raise stopped


def _deploy_revision(job, revision):
    target_id = revision["target_id"]
    if not target_id:
        return "", "未找到原成品的上线目标"
    kind, reason = engine._deployable(job.ws)
    if not kind:
        return "", reason
    bundle = io.BytesIO()
    root = job.ws.resolve()
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(job.ws.rglob("*")):
            rel = path.relative_to(job.ws)
            if set(rel.parts).intersection(engine.DEPLOY_EXCLUDE) or rel.name in (".gitignore", ".ignore"):
                continue
            if path.is_file():
                if not path.resolve().is_relative_to(root):
                    return "", "交付文件指向工作区外：%s" % rel
                archive.write(path, rel)
    package = bundle.getvalue()
    if len(package) > 2 * 1024 * 1024:
        return "", "交付包 %d 字节超过 2 MiB 上限" % len(package)

    job.check_stop()
    try:
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            # A stop can commit while this revision waits for the write lock.
            engine._require_active_delivery(c, job)
            if engine.is_test_project(c, job.pid):
                asset = c.execute("INSERT INTO assets(project_id,name,content,size) VALUES (?,?,?,?)",
                                  (job.pid, "engine-%d.zip" % job.run_id, package, len(package))).lastrowid
                return "", "测试项目只交付资料 #%d，不更新原站" % asset
            target = c.execute("SELECT kind, project_id FROM deploy_targets WHERE id=?", (target_id,)).fetchone()
            if not target or target["kind"] != kind:
                return "", "原部署目标不存在或与成品的部署类型不匹配"
            existing = c.execute("SELECT revision_deploy_run_id FROM chat_jobs WHERE run_id=?",
                                 (job.run_id,)).fetchone()["revision_deploy_run_id"]
            if existing:
                deploy_id = existing
            else:
                busy = c.execute("SELECT 1 FROM deploy_runs WHERE target_id=? "
                                 "AND status IN ('running','awaiting_authorization','awaiting_verification')",
                                 (target_id,)).fetchone()
                if busy:
                    return "", "原部署目标已有进行中的部署"
                pid = target["project_id"]
                asset = c.execute("INSERT INTO assets(project_id,name,content,size) VALUES (?,?,?,?)",
                                  (pid, "engine-%d.zip" % job.run_id, package, len(package))).lastrowid
                approval = deploy.dispatch_authorization(c, job.run_id, pid)
                deploy_id, _ = deploy.insert_run(c, target_id, approval, source_asset_id=asset, hold=not approval)
                c.execute("UPDATE chat_jobs SET revision_deploy_run_id=? WHERE run_id=?", (deploy_id, job.run_id))
                c.execute("UPDATE dispatch_runs SET site_deploy_run_id=? WHERE id=?", (deploy_id, job.run_id))
        if not existing:
            _check_revision_handoff(job, target_id, deploy_id, approval)
            if not approval:
                return "", "部署记录 #%d 等待手动授权，尚未启动预发布" % deploy_id
            deploy.execute_run(deploy_id, 0, approval)
        status, url, detail = job.d.poll_deploy(deploy_id, timeout_s=300)
    except engine.Stop:
        raise
    except Exception as exc:
        return "", "部署失败：%s" % exc
    job.step("部署", "%s %s %s" % (status, url, detail))
    if status == "success" and url:
        return url, ""
    if status == "awaiting_authorization":
        return "", "部署记录 #%d 等待手动授权" % deploy_id
    return "", "部署未成功（%s）：%s" % (status, detail)


def _deliver_revision(job, plan, revision, evidence):
    stat, patch = engine._diff(job.ws, job.state["baseline_commit"])
    job.write("candidate.patch", patch)
    job.write("report.md", "# %s\n\n目标：%s\n\n实现：%s\n\n测试：%s\n\n```\n%s\n```\n"
              % (plan.get("title", ""), plan["goal"], job.state["last_summary"],
                 evidence.get("tests") or "（无）", stat))
    url, detail = _deploy_revision(job, revision)
    result = ("成品已完成并上线：%s" % url if url else
              "成品已完成（%s），未上线：%s" % (job.ws, detail))
    engine._set_task(job, "done", result)
    job.step("交付", result, 0, "ok" if url or "等待手动授权" in detail or detail.startswith("测试项目") else "error")
    engine._finish(job, "done", detail, url)


def _retry(job, stage, problems):
    job.state.update(verified_round=None, last_problems=problems, pending_feedback=problems)
    try:
        signatures = lessons.record(job.run_id, stage, problems)
        repeated = lessons.repeated(job.state.get("sigs"), signatures)
        if job.state.get("last_fail_stage") == stage and not repeated:
            repeated = [stage + "-twice"]
        job.state["last_fail_stage"] = stage
        job.state["sigs"] = sorted(set(job.state.get("sigs") or []) | set(signatures))
        if repeated:
            if job.state["tier"] < len(engine.CODER_TIERS) - 1:
                job.state["tier"] += 1
            else:
                job.state["effort"] = "high"
            job.state["pending_feedback"] = problems + [
                "同一类问题（%s）再次出现。请重新分析原因，换一种实现方法。" % "、".join(repeated)]
            job.step("换方法", "重复的问题：%s" % "、".join(repeated))
    except Exception as exc:
        job.step("经验记录失败", str(exc), 0, "error")
    job.save()


def _revision_prompt(job, plan):
    prompt = engine._work_prompt(plan).replace(
        "你在一个新项目的空工作区里工作", "你在原成品工作区的副本中修改现有成品", 1)
    try:
        advice = lessons.advice_block(exclude_run=job.run_id)
        if advice:
            prompt += "\n" + advice + "\n"
    except Exception:
        pass
    if job.state.get("pending_feedback"):
        stat, _ = engine._diff(job.ws, job.state["baseline_commit"])
        prompt += "\n\n第 %d 轮。当前改动：\n%s\n请修复：\n%s" % (
            job.state["round"], stat[-3000:], "\n".join(job.state["pending_feedback"]))
    return prompt


def _run_revision(job, plan, revision):
    _prepare_revision(job, engine.Job(revision["run_id"]))

    def publish(job, plan, summary, evidence):
        _deliver_revision(job, plan, revision, evidence)

    def retry(job, stage, problems, cut_note):
        _retry(job, stage, problems)

    engine._run_rounds(job, plan, revision=True, build_prompt=_revision_prompt,
                       retry=retry, publish=publish)


def run(run_id):
    history = recent_tasks(run_id)
    if not history:
        engine.run(run_id)
        return
    job = engine.Job(run_id)
    try:
        engine._set_task(job, "running", "")
        plan = _plan(job, history)
        if "revision_of" in plan and not job.state.get("ws_ready"):
            revision = _select_revision(plan, history)
            plan.pop("revision_of")
            job.state["revision"] = revision
            job.save()
        if job.state.get("revision"):
            _run_revision(job, plan, job.state["revision"])
        else:
            engine.run(run_id)
    except engine.Stop as stop:
        job.step("停止", stop.msg, 0, "error")
        engine._set_task(job, "ready" if stop.status == "interrupted" else "blocked", stop.msg)
        engine._finish(job, stop.status, stop.msg)
    except Exception as exc:
        trace = traceback.format_exc()
        message = "%s: %s" % (type(exc).__name__, exc)
        job.step("失败", message + "\n" + trace[-1500:], 0, "error")
        engine._set_task(job, "blocked", message)
        engine._finish(job, "failed", message)
        try:
            retry = autonomy.on_engine_failure(run_id, job.instruction, exc, trace)
            if retry:
                job.step("自修复", "已发起自修复任务 run #%d" % retry)
        except Exception:
            pass
