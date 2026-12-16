import sqlite3, os, json
from contextlib import contextmanager
from pathlib import Path
DB=Path(os.getenv('ONE_DB', str(Path(__file__).resolve().parent.parent/'data'/'one.db')))
@contextmanager
def db():
    DB.parent.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(DB,timeout=15); c.row_factory=sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON'); c.execute('PRAGMA busy_timeout=15000')
    try:
        yield c
        c.commit()
    except BaseException:
        c.rollback(); raise
    finally: c.close()
def init():
    with db() as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript('''
CREATE TABLE IF NOT EXISTS projects(id INTEGER PRIMARY KEY,name TEXT NOT NULL,goal TEXT NOT NULL,created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY,project_id INTEGER NOT NULL REFERENCES projects(id),dept TEXT NOT NULL,title TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending',result TEXT DEFAULT '',attempts INTEGER DEFAULT 0,created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS task_history(id INTEGER PRIMARY KEY,task_id INTEGER NOT NULL REFERENCES tasks(id),action TEXT NOT NULL,evidence TEXT NOT NULL,created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,project_id INTEGER NOT NULL REFERENCES projects(id),role TEXT,body TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS knowledge(id INTEGER PRIMARY KEY,project_id INTEGER REFERENCES projects(id),title TEXT,body TEXT,scope TEXT CHECK(scope IN ('private','shared')),created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS refs(project_id INTEGER REFERENCES projects(id),knowledge_id INTEGER REFERENCES knowledge(id),PRIMARY KEY(project_id,knowledge_id));
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,project_id INTEGER REFERENCES projects(id),body TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS employees(id INTEGER PRIMARY KEY,dept TEXT,position TEXT,model TEXT,state TEXT, UNIQUE(dept,position,model));
CREATE TABLE IF NOT EXISTS assets(id INTEGER PRIMARY KEY,project_id INTEGER NOT NULL REFERENCES projects(id),name TEXT NOT NULL,content BLOB NOT NULL,size INTEGER NOT NULL,created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS rules(id INTEGER PRIMARY KEY,body TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS n8n_links(id INTEGER PRIMARY KEY,project_id INTEGER NOT NULL REFERENCES projects(id),workflow_id TEXT NOT NULL UNIQUE,name TEXT NOT NULL DEFAULT '',webhook_path TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS n8n_templates(id INTEGER PRIMARY KEY,name TEXT NOT NULL,description TEXT DEFAULT '',source_workflow_id TEXT,definition_json TEXT NOT NULL,verified INTEGER DEFAULT 0,project_id INTEGER REFERENCES projects(id),created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS n8n_runs(id INTEGER PRIMARY KEY,project_id INTEGER NOT NULL REFERENCES projects(id),workflow_id TEXT NOT NULL,execution_id TEXT,trigger TEXT DEFAULT '',status TEXT DEFAULT '',attempts INTEGER DEFAULT 0,last_error TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP,updated TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS n8n_events(id INTEGER PRIMARY KEY,project_id INTEGER NOT NULL REFERENCES projects(id),kind TEXT NOT NULL,workflow_id TEXT DEFAULT '',detail TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS review_records(id INTEGER PRIMARY KEY,task_id INTEGER NOT NULL REFERENCES tasks(id),stage TEXT NOT NULL,actor_role TEXT NOT NULL DEFAULT '',actor_name TEXT NOT NULL DEFAULT '',verdict TEXT NOT NULL,problems TEXT DEFAULT '',evidence TEXT DEFAULT '',reasons TEXT DEFAULT '',changes TEXT DEFAULT '',guidance TEXT DEFAULT '',reviewer TEXT DEFAULT '',checks_json TEXT DEFAULT '',cross_dept INTEGER DEFAULT 0,created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS performance_records(id INTEGER PRIMARY KEY,person_role TEXT NOT NULL,person_name TEXT NOT NULL,dept TEXT NOT NULL DEFAULT '',kind TEXT NOT NULL,detail TEXT DEFAULT '',task_id INTEGER REFERENCES tasks(id),created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS escalations(id INTEGER PRIMARY KEY,task_id INTEGER NOT NULL REFERENCES tasks(id),stage TEXT NOT NULL,reason TEXT DEFAULT '',bundle_json TEXT DEFAULT '',status TEXT DEFAULT 'open',director_decision TEXT DEFAULT '',director_note TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP,resolved TEXT);
CREATE TABLE IF NOT EXISTS switchboard_items(id INTEGER PRIMARY KEY,task_id INTEGER REFERENCES tasks(id),kind TEXT NOT NULL,detail TEXT DEFAULT '',status TEXT DEFAULT 'open',handled_by TEXT DEFAULT '',handled_at TEXT DEFAULT '',resolution TEXT DEFAULT '',stage TEXT DEFAULT '',dept TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS taskforces(id INTEGER PRIMARY KEY,escalation_id INTEGER REFERENCES escalations(id),task_id INTEGER NOT NULL REFERENCES tasks(id),project_id INTEGER NOT NULL REFERENCES projects(id),name TEXT NOT NULL,budget_tokens INTEGER NOT NULL DEFAULT 0,members_json TEXT NOT NULL DEFAULT '[]',status TEXT DEFAULT 'active',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS deploy_targets(id INTEGER PRIMARY KEY,project_id INTEGER NOT NULL REFERENCES projects(id),kind TEXT NOT NULL,name TEXT NOT NULL,slug TEXT NOT NULL,source_asset_id INTEGER REFERENCES assets(id),source_ref TEXT DEFAULT '',port INTEGER NOT NULL,target_path TEXT NOT NULL,status TEXT DEFAULT 'created',prev_workflow_id TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(project_id,slug));
CREATE TABLE IF NOT EXISTS deploy_runs(id INTEGER PRIMARY KEY,target_id INTEGER NOT NULL REFERENCES deploy_targets(id),project_id INTEGER NOT NULL REFERENCES projects(id),version TEXT NOT NULL DEFAULT '',status TEXT NOT NULL DEFAULT 'running',step_index INTEGER DEFAULT 0,steps_json TEXT DEFAULT '[]',evidence_json TEXT DEFAULT '{}',authorized_by TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP,finished TEXT);
CREATE TABLE IF NOT EXISTS deploy_ports(port INTEGER PRIMARY KEY,project_id INTEGER NOT NULL,target_id INTEGER REFERENCES deploy_targets(id));
CREATE TABLE IF NOT EXISTS deploy_policies(project_id INTEGER PRIMARY KEY,auto_deploy INTEGER DEFAULT 0,authorized_by TEXT DEFAULT '',updated TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS model_identities(model_id TEXT PRIMARY KEY,vendor TEXT DEFAULT '',family TEXT DEFAULT '',version TEXT DEFAULT '',alias_json TEXT DEFAULT '[]',qualifications_json TEXT DEFAULT '[]',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS participation(id INTEGER PRIMARY KEY,task_id INTEGER NOT NULL REFERENCES tasks(id),version TEXT NOT NULL DEFAULT '',role TEXT NOT NULL,model_id TEXT NOT NULL DEFAULT '',employee_id INTEGER REFERENCES employees(id),position TEXT DEFAULT '',evidence TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS conflict_checks(id INTEGER PRIMARY KEY,task_id INTEGER NOT NULL REFERENCES tasks(id),version TEXT NOT NULL DEFAULT '',candidate_model_id TEXT NOT NULL DEFAULT '',eligible INTEGER DEFAULT 0,reason TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS review_tests(id INTEGER PRIMARY KEY,project_id INTEGER NOT NULL REFERENCES projects(id),task_id INTEGER NOT NULL REFERENCES tasks(id),version TEXT NOT NULL DEFAULT '',workflow_id TEXT NOT NULL DEFAULT '',status TEXT NOT NULL DEFAULT '',verdict TEXT DEFAULT '',attempts INTEGER DEFAULT 0,last_error TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS recruit_settings(key TEXT PRIMARY KEY,value TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS recruit_needs(id INTEGER PRIMARY KEY,dept TEXT NOT NULL,position TEXT NOT NULL,reason TEXT NOT NULL,required_capability TEXT NOT NULL,tool_capability TEXT DEFAULT '',filed_by_role TEXT DEFAULT '',filed_by_model_id TEXT DEFAULT '',status TEXT NOT NULL DEFAULT 'open',created TEXT DEFAULT CURRENT_TIMESTAMP,updated TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS recruit_pool(id INTEGER PRIMARY KEY,dept TEXT NOT NULL,position TEXT NOT NULL,model_id TEXT NOT NULL,vendor TEXT DEFAULT '',family TEXT DEFAULT '',kind TEXT NOT NULL,basis TEXT NOT NULL,source TEXT DEFAULT '',status TEXT NOT NULL DEFAULT 'screened',reports_to TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(dept,position,model_id));
CREATE TABLE IF NOT EXISTS recruit_screenings(id INTEGER PRIMARY KEY,need_id INTEGER NOT NULL REFERENCES recruit_needs(id),model_id TEXT NOT NULL,vendor TEXT DEFAULT '',family TEXT DEFAULT '',rank INTEGER DEFAULT 0,score INTEGER DEFAULT 0,basis TEXT NOT NULL,price_note TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS recruit_exams(id INTEGER PRIMARY KEY,need_id INTEGER NOT NULL REFERENCES recruit_needs(id),candidate_model_id TEXT NOT NULL,task_desc TEXT NOT NULL,pass_criteria TEXT NOT NULL,result TEXT NOT NULL DEFAULT 'pending',evidence TEXT DEFAULT '',assessor_model_id TEXT DEFAULT '',producer_model_id TEXT DEFAULT '',tokens_used INTEGER DEFAULT 0,simulated INTEGER DEFAULT 1,created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS recruit_trials(id INTEGER PRIMARY KEY,need_id INTEGER NOT NULL REFERENCES recruit_needs(id),candidate_model_id TEXT NOT NULL,task_id INTEGER REFERENCES tasks(id),result TEXT NOT NULL DEFAULT 'pending',evidence TEXT DEFAULT '',assessor_model_id TEXT DEFAULT '',producer_model_id TEXT DEFAULT '',tokens_used INTEGER DEFAULT 0,created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS recruit_assignments(id INTEGER PRIMARY KEY,need_id INTEGER REFERENCES recruit_needs(id),model_id TEXT NOT NULL,dept TEXT NOT NULL,position TEXT NOT NULL,new_state TEXT NOT NULL,basis TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS recruit_assessments(id INTEGER PRIMARY KEY,employee_id INTEGER REFERENCES employees(id),model_id TEXT NOT NULL,dept TEXT NOT NULL,position TEXT NOT NULL,kind TEXT NOT NULL,guidance TEXT DEFAULT '',problem_solving TEXT DEFAULT '',error_finding TEXT DEFAULT '',error_correction TEXT DEFAULT '',verdict TEXT NOT NULL,detail TEXT DEFAULT '',handover_json TEXT DEFAULT '',assessor_model_id TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS recruit_checks(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,ref_id INTEGER NOT NULL DEFAULT 0,candidate_model_id TEXT NOT NULL DEFAULT '',assessor_model_id TEXT NOT NULL DEFAULT '',eligible INTEGER DEFAULT 0,reason TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS planned_posts(id INTEGER PRIMARY KEY,dept TEXT NOT NULL,position TEXT NOT NULL,required_capability TEXT NOT NULL,tool_capability TEXT DEFAULT '',status TEXT NOT NULL DEFAULT 'planned',created TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(dept,position));
CREATE TABLE IF NOT EXISTS dispatch_runs(id INTEGER PRIMARY KEY,project_id INTEGER NOT NULL REFERENCES projects(id),instruction TEXT NOT NULL,template TEXT NOT NULL DEFAULT '建站',status TEXT NOT NULL DEFAULT 'running',budget_tokens INTEGER NOT NULL DEFAULT 150000,used_tokens INTEGER NOT NULL DEFAULT 0,auto_deploy INTEGER NOT NULL DEFAULT 0,deliver_url TEXT DEFAULT '',error TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP,finished TEXT);
CREATE TABLE IF NOT EXISTS dispatch_steps(id INTEGER PRIMARY KEY,run_id INTEGER NOT NULL REFERENCES dispatch_runs(id),step TEXT NOT NULL,detail TEXT DEFAULT '',tokens INTEGER NOT NULL DEFAULT 0,status TEXT NOT NULL DEFAULT 'ok',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS project_budgets(project_id INTEGER PRIMARY KEY REFERENCES projects(id),budget_total INTEGER NOT NULL DEFAULT 150000,note TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP,updated TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS project_assignments(id INTEGER PRIMARY KEY,run_id INTEGER NOT NULL REFERENCES dispatch_runs(id),project_id INTEGER NOT NULL REFERENCES projects(id),model_id TEXT NOT NULL,position TEXT NOT NULL DEFAULT '',dept TEXT NOT NULL DEFAULT '',status TEXT NOT NULL DEFAULT 'active',created TEXT DEFAULT CURRENT_TIMESTAMP,finished TEXT);
CREATE INDEX IF NOT EXISTS idx_pa_active ON project_assignments(model_id,status);
CREATE TABLE IF NOT EXISTS evolution_settings(engine TEXT PRIMARY KEY,enabled INTEGER DEFAULT 0,updated TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS evolution_audits(id INTEGER PRIMARY KEY,engine TEXT NOT NULL,summary_json TEXT DEFAULT '{}',findings_json TEXT DEFAULT '[]',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS evolution_scores(model_id TEXT NOT NULL,position TEXT NOT NULL,dept TEXT NOT NULL DEFAULT '',score REAL,basis TEXT DEFAULT '',evidence_json TEXT DEFAULT '{}',updated TEXT DEFAULT CURRENT_TIMESTAMP,UNIQUE(model_id,position));
CREATE TABLE IF NOT EXISTS evolution_sandbox_runs(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,workdir TEXT NOT NULL,status TEXT NOT NULL,summary_json TEXT DEFAULT '{}',evidence_json TEXT DEFAULT '{}',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS evolution_versions(id INTEGER PRIMARY KEY,project_id INTEGER NOT NULL REFERENCES projects(id),version TEXT NOT NULL,target_id INTEGER REFERENCES deploy_targets(id),deploy_run_id INTEGER REFERENCES deploy_runs(id),note TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS evolution_fixes(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,target_type TEXT NOT NULL,target_id INTEGER NOT NULL DEFAULT 0,diagnosis TEXT DEFAULT '',action TEXT DEFAULT '',risk TEXT DEFAULT '',status TEXT NOT NULL DEFAULT 'applied',evidence_json TEXT DEFAULT '{}',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS pending_tasks(id INTEGER PRIMARY KEY,title TEXT NOT NULL,detail TEXT DEFAULT '',category TEXT NOT NULL DEFAULT 'unfinished',status TEXT NOT NULL DEFAULT 'open',source TEXT NOT NULL DEFAULT 'seed',ref TEXT DEFAULT '',project_id INTEGER REFERENCES projects(id),created TEXT DEFAULT CURRENT_TIMESTAMP,updated TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS iteration_records(id INTEGER PRIMARY KEY,version TEXT NOT NULL,version_no INTEGER NOT NULL DEFAULT 0,category TEXT NOT NULL,title TEXT NOT NULL,kind TEXT NOT NULL DEFAULT '问题',status TEXT NOT NULL DEFAULT 'open',sections_json TEXT NOT NULL DEFAULT '{}',source TEXT NOT NULL DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP,UNIQUE(version,category,title));
CREATE INDEX IF NOT EXISTS idx_iteration_category ON iteration_records(category);
CREATE INDEX IF NOT EXISTS idx_iteration_version ON iteration_records(version_no);
CREATE TABLE IF NOT EXISTS automation_gate_log(id INTEGER PRIMARY KEY,run_no TEXT NOT NULL DEFAULT '',project_id INTEGER NOT NULL REFERENCES projects(id),workflow_id TEXT NOT NULL DEFAULT '',idempotency_key TEXT NOT NULL DEFAULT '',decision TEXT NOT NULL DEFAULT '',reason TEXT DEFAULT '',budget_used INTEGER DEFAULT 0,budget_total INTEGER DEFAULT 0,project_remaining INTEGER DEFAULT 0,created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS system_flags(key TEXT PRIMARY KEY,value TEXT NOT NULL DEFAULT '0',updated TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_agl_key ON automation_gate_log(idempotency_key);
CREATE INDEX IF NOT EXISTS idx_agl_run ON automation_gate_log(run_no);
CREATE TABLE IF NOT EXISTS posts(post_no TEXT PRIMARY KEY,dept TEXT NOT NULL,position TEXT NOT NULL,reports_to_post TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP,UNIQUE(dept,position));
CREATE TABLE IF NOT EXISTS post_profiles(post_no TEXT PRIMARY KEY REFERENCES posts(post_no),required_labels TEXT NOT NULL DEFAULT '[]',responsibilities TEXT NOT NULL DEFAULT '',review_scope TEXT NOT NULL DEFAULT '无',created TEXT DEFAULT CURRENT_TIMESTAMP,updated TEXT DEFAULT CURRENT_TIMESTAMP);
''')
        if "source_asset_id" not in [r[1] for r in c.execute("PRAGMA table_info(deploy_runs)")]:
            c.execute("ALTER TABLE deploy_runs ADD COLUMN source_asset_id INTEGER REFERENCES assets(id)")
        if not c.execute('SELECT 1 FROM rules').fetchone():
            # 注意：这里只插 body，不插 kind——kind 列由下面“路线 03”迁移幂等加上
            # （DEFAULT 'enforced'）。旧写法 INSERT (body,kind) 在全新空库上会失败，
            # 因为建表语句里没有 kind 列，迁移又在后头；生产库已有 kind 列时此分支
            # 根本不走，故生产不受影响。
            c.execute('INSERT INTO rules(body) VALUES (?)',('项目隔离；共享经验需人工确认；任务完成需真实证据；生产部署须经预授权或手动授权；自动部署仅限已写入策略的有效预授权。',))
        # task columns added by feature 7 (approval flow); idempotent.
        _cols=[r[1] for r in c.execute('PRAGMA table_info(tasks)')]
        # v95 item 2: fail_baseline -- the fail count at the last
        # director decision / resume (the escalation epoch baseline).
        for _col,_ddl in [('review_stage',"TEXT DEFAULT ''"),('assignee',"TEXT DEFAULT ''"),('user_confirm',"TEXT DEFAULT ''"),('escalation_rounds','INTEGER DEFAULT 0'),('stage_fails','INTEGER DEFAULT 0'),('fail_stage',"TEXT DEFAULT ''"),('fail_baseline','INTEGER DEFAULT 0')]:
            if _col not in _cols:
                c.execute('ALTER TABLE tasks ADD COLUMN %s %s' % (_col,_ddl))
        # Area 2 (2026-12-05): projects.kind — 'formal' (正式研发项目) vs
        # 'test' (协调员/测试用的独立验证实例). Idempotent; existing rows
        # take the DEFAULT 'formal'. Test instances are marked at creation
        # time via create_dispatch(kind='test').
        _pjcols=[r[1] for r in c.execute('PRAGMA table_info(projects)')]
        if 'kind' not in _pjcols:
            c.execute("ALTER TABLE projects ADD COLUMN kind TEXT DEFAULT 'formal'")
        if "site_deploy_run_id" not in [r[1] for r in c.execute("PRAGMA table_info(dispatch_runs)")]:
            c.execute("ALTER TABLE dispatch_runs ADD COLUMN site_deploy_run_id INTEGER REFERENCES deploy_runs(id)")

        # employee identity columns (conflict detection): idempotent.
        # appointment_status（2026-12-02 seed 修复）：暂定任命 / 正式考核合格。
        # ALTER TABLE ADD COLUMN 的 DEFAULT 会自动填给已有行——现有 30 人从未
        # 参加过考试（线上 recruit_exams 0 行），默认全部是 'interim'（暂定任命）；
        # 'qualified'（正式考核合格）只由 recruit.assign_from_need 在考试+试用
        # 通过后任命主力时写入，种子、人工登记、其他任何路径都不写 'qualified'。
        _ecols=[r[1] for r in c.execute('PRAGMA table_info(employees)')]
        for _col,_ddl in [('model_id',"TEXT DEFAULT ''"),('vendor',"TEXT DEFAULT ''"),('family',"TEXT DEFAULT ''"),('version',"TEXT DEFAULT ''"),('alias',"TEXT DEFAULT ''"),('qualifications_json',"TEXT DEFAULT '[]'"),('appointment_json',"TEXT DEFAULT '{}'"),('employee_no',"TEXT DEFAULT ''"),('reports_to',"TEXT DEFAULT ''"),('appointment_status',"TEXT DEFAULT 'interim'")]:
            if _col not in _ecols:
                c.execute('ALTER TABLE employees ADD COLUMN %s %s' % (_col,_ddl))
        # review_records: test_failed (director may not overturn a real test failure).
        _rcols=[r[1] for r in c.execute('PRAGMA table_info(review_records)')]
        if 'test_failed' not in _rcols:
            c.execute("ALTER TABLE review_records ADD COLUMN test_failed INTEGER DEFAULT 0")
        # escalations: director cause (structured, six options; loop gap 3).
        _ecols=[r[1] for r in c.execute('PRAGMA table_info(escalations)')]
        if 'cause' not in _ecols:
            c.execute("ALTER TABLE escalations ADD COLUMN cause TEXT DEFAULT ''")
        # switchboard_items: consumer fields (gap 15) + stage/dept context.
        _scols=[r[1] for r in c.execute('PRAGMA table_info(switchboard_items)')]
        for _col,_ddl in [('handled_by',"TEXT DEFAULT ''"),('handled_at',"TEXT DEFAULT ''"),('resolution',"TEXT DEFAULT ''"),('stage',"TEXT DEFAULT ''"),('dept',"TEXT DEFAULT ''")]:
            if _col not in _scols:
                c.execute('ALTER TABLE switchboard_items ADD COLUMN %s %s' % (_col,_ddl))
        # review_tests: workflow verdict (gap 19).
        _tcols=[r[1] for r in c.execute('PRAGMA table_info(review_tests)')]
        if 'verdict' not in _tcols:
            c.execute("ALTER TABLE review_tests ADD COLUMN verdict TEXT DEFAULT ''")
        # n8n_runs: automation gate columns (n8n 接入); idempotent.
        _ncols=[r[1] for r in c.execute('PRAGMA table_info(n8n_runs)')]
        for _col,_ddl in [('run_no',"TEXT DEFAULT ''"),('idempotency_key',"TEXT DEFAULT ''"),('gate_json',"TEXT DEFAULT '{}'"),('evidence',"TEXT DEFAULT ''"),('max_retries','INTEGER DEFAULT 3'),('finished',"TEXT DEFAULT ''")]:
            if _col not in _ncols:
                c.execute('ALTER TABLE n8n_runs ADD COLUMN %s %s' % (_col,_ddl))
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_n8n_runs_key ON n8n_runs(idempotency_key) WHERE idempotency_key<>''")
        # 路线 03（审计 §6）：rules 分级字段 + 预授权有效期/范围/撤销；全部幂等。
        _rucols=[r[1] for r in c.execute('PRAGMA table_info(rules)')]
        if 'kind' not in _rucols:
            c.execute("ALTER TABLE rules ADD COLUMN kind TEXT DEFAULT 'enforced'")
        # 规则 1 文本改写（C3）：生产第 1 行仍是旧文本时改写；已改写后是空操作。
        c.execute("UPDATE rules SET body='项目隔离；共享经验需人工确认；任务完成需真实证据；生产部署须经预授权或手动授权；自动部署仅限已写入策略的有效预授权。',kind='enforced' WHERE id=1 AND body LIKE '%禁止自动生产部署%'")
        # 描述文字隔离（C9）：正文已带【描述文字·非执行规则】前缀的行标为 descriptive；其余保持 enforced。
        c.execute("UPDATE rules SET kind='descriptive' WHERE body LIKE '【描述文字%'")
        _pcols=[r[1] for r in c.execute('PRAGMA table_info(deploy_policies)')]
        for _col,_ddl in [('expires_at',"TEXT DEFAULT ''"),('scope',"TEXT DEFAULT 'project'"),('revoked','INTEGER DEFAULT 0')]:
            if _col not in _pcols:
                c.execute('ALTER TABLE deploy_policies ADD COLUMN %s %s' % (_col,_ddl))
        # 孤儿事件清理（C7）：只删 project_id 指向不存在项目的行；合法行不动。
        prune_orphan_events(c)
        # E030 迁移（C6①）：员工号不变，运营部→技术部，岗位改名，汇报线改技术总监；人才池随岗位走。
        migrate_e030(c)
        # 岗位编号登记（§7.2）：31 岗，岗位编号与员工编号独立管理；空岗（OPS-SUP-05）只登记，不填人。
        seed_posts(c)
        # 路线 04 阶段四：岗位档案建表+种子、planned_posts 按用户决定落地、
        # 招聘筛选/人才池存能力三分类（capability_json 列）。
        seed_post_profiles(c)
        # 系统迭代：版本史记录播种；幂等（INSERT OR IGNORE + 唯一约束），
        # 新版种子加记录后下次启动自动补插，旧行不动。
        try:
            from . import iteration_seed as _itseed
            _itseed.seed_iteration_records(c)
        except Exception:
            pass
        migrate_planned_posts_route04(c)
        for _tbl in ("recruit_screenings", "recruit_pool"):
            _ccols = [r[1] for r in c.execute("PRAGMA table_info(%s)" % _tbl)]
            if "capability_json" not in _ccols:
                c.execute("ALTER TABLE %s ADD COLUMN capability_json TEXT DEFAULT ''" % _tbl)
        # 路线 06：知识去重/修正/退役 + refs 时间戳 + 模板验证留痕；全部幂等。
        _kcols = [r[1] for r in c.execute("PRAGMA table_info(knowledge)")]
        for _col, _ddl in [("updated", "TEXT DEFAULT ''"), ("status", "TEXT DEFAULT 'active'")]:
            if _col not in _kcols:
                c.execute("ALTER TABLE knowledge ADD COLUMN %s %s" % (_col, _ddl))
        _rfcols = [r[1] for r in c.execute("PRAGMA table_info(refs)")]
        if "created" not in _rfcols:
            c.execute("ALTER TABLE refs ADD COLUMN created TEXT DEFAULT CURRENT_TIMESTAMP")
        _ntcols = [r[1] for r in c.execute("PRAGMA table_info(n8n_templates)")]
        if "verified_at" not in _ntcols:
            c.execute("ALTER TABLE n8n_templates ADD COLUMN verified_at TEXT DEFAULT ''")
        _nlcols = [r[1] for r in c.execute("PRAGMA table_info(n8n_links)")]
        if "source_template_id" not in _nlcols:
            c.execute("ALTER TABLE n8n_links ADD COLUMN source_template_id INTEGER DEFAULT NULL")
        # 聊天多媒体（2026-12-02）：messages 附件 JSON（图片/链接/视频，
        # 见 gateway.ask_vision 与 main.ask 的 attachment 约定）+ assets 种类
        # （'file' 旧资料 / 'image' 图片 / 'video' 视频）；全部幂等。
        _mcols = [r[1] for r in c.execute("PRAGMA table_info(messages)")]
        if "attachment_json" not in _mcols:
            c.execute("ALTER TABLE messages ADD COLUMN attachment_json TEXT DEFAULT ''")
        _acols = [r[1] for r in c.execute("PRAGMA table_info(assets)")]
        if "kind" not in _acols:
            c.execute("ALTER TABLE assets ADD COLUMN kind TEXT DEFAULT 'file'")

        # C4+X1（?v=32 候选）：review_tests 证据绑定列；final_gate_exceptions
        # 表；review_records.exception_id（门禁放行时写明用了哪个例外）。
        _rtcols = [r[1] for r in c.execute("PRAGMA table_info(review_tests)")]
        if "evidence_sha" not in _rtcols:
            c.execute("ALTER TABLE review_tests ADD COLUMN evidence_sha TEXT")
        if "run_no" not in _rtcols:
            c.execute("ALTER TABLE review_tests ADD COLUMN run_no TEXT")
        c.execute("""CREATE TABLE IF NOT EXISTS final_gate_exceptions(
            id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER,
            task_id INTEGER, version TEXT, category TEXT, reason TEXT,
            approver TEXT, approved_at TEXT, expires_at TEXT, used INTEGER DEFAULT 0,
            retest_due TEXT, status TEXT DEFAULT 'active')""")
        c.execute("CREATE INDEX IF NOT EXISTS idx_fge_task_ver ON final_gate_exceptions(task_id, version, category)")
        _rrcols = [r[1] for r in c.execute("PRAGMA table_info(review_records)")]
        if "exception_id" not in _rrcols:
            c.execute("ALTER TABLE review_records ADD COLUMN exception_id INTEGER DEFAULT NULL")
        # 聊天改版（?v=34 候选）：messages 发言人标签（气泡里写明谁回的）；
        # chat_jobs 聊天发起的派单（工作指令先报预算、直接派单，完结后
        # 交付回帖写回同一对话；run_id 指 dispatch_runs）。
        _mcols = [r[1] for r in c.execute("PRAGMA table_info(messages)")]
        if "sender" not in _mcols:
            c.execute("ALTER TABLE messages ADD COLUMN sender TEXT DEFAULT ''")
        c.execute("""CREATE TABLE IF NOT EXISTS chat_jobs(
            id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL REFERENCES projects(id),
            user_body TEXT NOT NULL, template TEXT NOT NULL DEFAULT '',
            plan_text TEXT NOT NULL DEFAULT '', est_lo INTEGER NOT NULL DEFAULT 0,
            est_hi INTEGER NOT NULL DEFAULT 0, message_id INTEGER DEFAULT NULL,
            run_id INTEGER DEFAULT NULL,
            status TEXT NOT NULL DEFAULT 'dispatched',
            created TEXT DEFAULT CURRENT_TIMESTAMP)""")
        if "revision_deploy_run_id" not in [r[1] for r in c.execute("PRAGMA table_info(chat_jobs)")]:
            c.execute("ALTER TABLE chat_jobs ADD COLUMN revision_deploy_run_id INTEGER REFERENCES deploy_runs(id)")
        # 路线 08（自主进化基础）：evolution_versions 文件清单 + 已验证标记；
        # rule_versions 规则版本库（enforced 规则进版本、可回滚）。全部幂等。
        _evcols = [r[1] for r in c.execute("PRAGMA table_info(evolution_versions)")]
        for _col, _ddl in [("manifest_json", "TEXT DEFAULT '{}'"),
                           ("verified", "INTEGER DEFAULT 0")]:
            if _col not in _evcols:
                c.execute("ALTER TABLE evolution_versions ADD COLUMN %s %s" % (_col, _ddl))
        c.execute("""CREATE TABLE IF NOT EXISTS rule_versions(
            id INTEGER PRIMARY KEY AUTOINCREMENT, rule_id INTEGER NOT NULL REFERENCES rules(id),
            version_no INTEGER NOT NULL DEFAULT 1, body TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL DEFAULT 'enforced', changed_by TEXT DEFAULT '',
            supersedes_rule_id INTEGER DEFAULT NULL,
            created TEXT DEFAULT CURRENT_TIMESTAMP)""")
        c.execute("CREATE INDEX IF NOT EXISTS idx_rv_rule ON rule_versions(rule_id, version_no)")
        # Seed model identities + initial staffing from the real fused catalog.
        try:
            from . import conflict as _conflict
            _conflict.seed_all(c)
        except Exception:
            pass
        # Recruitment data: reporting lines, planned posts, talent pools.
        # Best-effort, never breaks boot (catalog may be absent in tests).
        try:
            from . import recruit as _recruit
            _recruit.seed_recruit_data(c)
        except Exception:
            pass
def prune_orphan_events(c):
    """C7：删除 project_id 指向不存在项目的 events 行。返回删除行数。
    幂等；合法行（项目存在，或 project_id 为空）一律不动。"""
    cur = c.execute("DELETE FROM events WHERE project_id IS NOT NULL "
                    "AND project_id NOT IN (SELECT id FROM projects)")
    return cur.rowcount


def migrate_e030(c):
    """C6①：E030 自动化主管由运营部迁入技术部，改名自动化开发主管。
    员工号 E030 不变；汇报线由运营总监改技术总监；人才池随岗位走。
    幂等：WHERE 限定 dept='ops'，迁过后是空操作。返回迁移行数。"""
    import json as _json
    row = c.execute("SELECT appointment_json FROM employees WHERE employee_no='E030' AND dept='ops'").fetchone()
    if not row:
        return 0
    try:
        appt = _json.loads(row["appointment_json"] or "{}")
    except Exception:
        appt = {}
    appt["dept"] = "tech"
    appt["position"] = "自动化开发主管"
    cur = c.execute("UPDATE employees SET dept='tech',position='自动化开发主管',"
                    "reports_to='技术总监',appointment_json=? "
                    "WHERE employee_no='E030' AND dept='ops'",
                    (_json.dumps(appt, ensure_ascii=False),))
    n = cur.rowcount
    if n:
        c.execute("UPDATE recruit_pool SET dept='tech',position='自动化开发主管' "
                  "WHERE dept='ops' AND position='自动化主管'")
    return n


# 岗位编号登记（审计 §7.2）：岗位编号 POST-XXX 与员工编号 EXXX 独立管理。
# (post_no, dept, position, reports_to_post)；总监的 reports_to_post 为空 = 向中央总机汇报。
POSTS = [
    ("POST-STR-DIR-01", "strategy", "战略总监", ""),
    ("POST-STR-SUP-01", "strategy", "产品主管", "POST-STR-DIR-01"),
    ("POST-STR-SUP-02", "strategy", "市场研究主管", "POST-STR-DIR-01"),
    ("POST-STR-SUP-03", "strategy", "商业分析主管", "POST-STR-DIR-01"),
    ("POST-TEC-DIR-01", "tech", "技术总监", ""),
    ("POST-TEC-SUP-01", "tech", "架构主管", "POST-TEC-DIR-01"),
    ("POST-TEC-SUP-02", "tech", "前端主管", "POST-TEC-DIR-01"),
    ("POST-TEC-SUP-03", "tech", "后端主管", "POST-TEC-DIR-01"),
    ("POST-TEC-SUP-04", "tech", "数据库主管", "POST-TEC-DIR-01"),
    ("POST-TEC-SUP-05", "tech", "运维主管", "POST-TEC-DIR-01"),
    ("POST-TEC-SUP-06", "tech", "自动化开发主管", "POST-TEC-DIR-01"),
    ("POST-CRT-DIR-01", "creative", "制作总监", ""),
    ("POST-CRT-SUP-01", "creative", "UI设计主管", "POST-CRT-DIR-01"),
    ("POST-CRT-SUP-02", "creative", "图片主管", "POST-CRT-DIR-01"),
    ("POST-CRT-SUP-03", "creative", "视频主管", "POST-CRT-DIR-01"),
    ("POST-CRT-SUP-04", "creative", "文案主管", "POST-CRT-DIR-01"),
    ("POST-QA-DIR-01", "quality", "质量总监", ""),
    ("POST-QA-SUP-01", "quality", "代码审核主管", "POST-QA-DIR-01"),
    ("POST-QA-SUP-02", "quality", "功能测试主管", "POST-QA-DIR-01"),
    ("POST-QA-SUP-03", "quality", "性能测试主管", "POST-QA-DIR-01"),
    ("POST-QA-SUP-04", "quality", "视觉验收主管", "POST-QA-DIR-01"),
    ("POST-RISK-DIR-01", "risk", "风控总监", ""),
    ("POST-RISK-SUP-01", "risk", "安全主管", "POST-RISK-DIR-01"),
    ("POST-RISK-SUP-02", "risk", "隐私主管", "POST-RISK-DIR-01"),
    ("POST-RISK-SUP-03", "risk", "业务风险主管", "POST-RISK-DIR-01"),
    ("POST-OPS-DIR-01", "ops", "运营总监", ""),
    ("POST-OPS-SUP-01", "ops", "电商主管", "POST-OPS-DIR-01"),
    ("POST-OPS-SUP-02", "ops", "短视频主管", "POST-OPS-DIR-01"),
    ("POST-OPS-SUP-03", "ops", "数据主管", "POST-OPS-DIR-01"),
    ("POST-OPS-SUP-04", "ops", "客服主管", "POST-OPS-DIR-01"),
    ("POST-OPS-SUP-05", "ops", "广告投放主管", "POST-OPS-DIR-01"),
]


def seed_posts(c):
    """登记 31 个岗位编号；幂等（INSERT OR IGNORE）。只登记岗位本身：
    持有人从 employees 表实时查，不存在这里，避免登记与实际任职漂移。
    广告投放主管（POST-OPS-SUP-05）登记后无持有人，即待招状态。"""
    n = 0
    for post_no, dept, position, reports_to_post in POSTS:
        cur = c.execute("INSERT OR IGNORE INTO posts(post_no,dept,position,reports_to_post) "
                        "VALUES (?,?,?,?)", (post_no, dept, position, reports_to_post))
        n += cur.rowcount
    return n


# 岗位职责（一句话/岗，人工写）。带【决定】标记的行按用户 2026-12-02
# “ONE OS V24 岗位调整及后续建设确认”写定；其余按岗位名与审计 §7 写。
POST_RESPONSIBILITIES = {
    "战略总监": "战略方向与跨部门目标制定",
    "产品主管": "产品规划；需求分析（需求理解、验收标准制定）【决定：planned_posts id=1 已并入】",
    "市场研究主管": "市场与竞品研究",
    "商业分析主管": "商业可行性、成本、利润、投资回报（不含项目计划与资源协调）【决定】",
    "技术总监": "技术方向与架构决策",
    "架构主管": "系统架构设计与技术选型",
    "前端主管": "前端页面开发",
    "后端主管": "后端服务开发",
    "数据库主管": "数据库设计与维护",
    "运维主管": "服务运维与部署保障",
    "自动化开发主管": "自动化开发（n8n 工作流与程序自动化）",
    "制作总监": "制作方向与出品决策",
    "UI设计主管": "界面视觉设计",
    "图片主管": "产品图片处理与出图",
    "视频主管": "视频拍摄与剪辑（仅制作；发布与账号管理归运营部短视频主管）",
    "文案主管": "文案撰写",
    "质量总监": "质量终审；交付验收兼任（无审核冲突时）：核对原始用户需求、功能完整性、实际成果及交付资料【决定】",
    "代码审核主管": "代码审核",
    "功能测试主管": "功能测试",
    "性能测试主管": "性能测试",
    "视觉验收主管": "视觉验收",
    "风控总监": "风控终审；权限审计兼任（无审核冲突时）；权限门禁由独立程序强制执行，非兼任保证【决定】",
    "安全主管": "安全检查",
    "隐私主管": "隐私合规检查",
    "业务风险主管": "业务风险；合规审核（合规判断、规则审查）【决定：planned_posts id=4 已并入】",
    "运营总监": "运营方向与账号策略",
    "电商主管": "电商平台运营",
    "短视频主管": "短视频发布与账号管理",
    "数据主管": "数据统计与分析",
    "客服主管": "客服与售后",
    "广告投放主管": "广告投放（独立岗位；初期具备资格的员工可兼任，实际业务需求产生后再招聘）【决定】",
}


def seed_post_profiles(c):
    """岗位档案（路线 04 阶段四，B6 设计）：把各岗位“要什么能力、管什么事”
    从代码硬编码（recruit.POST_CAPABILITY）搬进数据库，招聘筛选与资格
    检查读表不读代码。幂等：只补缺行，已有行不动（人工改过的职责不被
    种子覆盖）。required_labels 种子即 POST_CAPABILITY；review_scope 按
    岗位名 + 要求标签派生（总监 final / 含审核关键词或要求标签含审核类
    资格 quality / 其余无），与 conflict.check_capability 的判定口径
    一致（先查资格是否含审核类，再查岗位名关键词）。"""
    from . import recruit as _recruit
    _REVIEW_LABELS = {"审核", "独立审核", "测试", "最终裁决", "技术指挥", "战略指挥"}
    _REVIEW_WORDS = ("审核", "测试", "验收", "评审", "质检", "风控", "审计", "合规")
    n = 0
    for post_no, dept, position, _rt in POSTS:
        if c.execute("SELECT 1 FROM post_profiles WHERE post_no=?", (post_no,)).fetchone():
            continue
        labels = _recruit.POST_CAPABILITY.get(position, [])
        scope = ("final" if position.endswith("总监") else
                 "quality" if (any(k in position for k in _REVIEW_WORDS)
                               or any(l in _REVIEW_LABELS for l in labels))
                 else "无")
        cur = c.execute("INSERT INTO post_profiles(post_no,required_labels,responsibilities,review_scope) "
                        "VALUES (?,?,?,?)",
                        (post_no, json.dumps(labels, ensure_ascii=False),
                         POST_RESPONSIBILITIES.get(position, ""), scope))
        n += cur.rowcount
    return n


def migrate_planned_posts_route04(c):
    """planned_posts 落地（路线 04 阶段四，按用户 2026-12-02 决定）。
    只改 planned_posts 行与一条描述性规则，不改 employees、不改 DEPTS、
    不改任职。幂等：已写过的 note 不再覆盖。"""
    _cols = [r[1] for r in c.execute("PRAGMA table_info(planned_posts)")]
    if "note" not in _cols:
        c.execute("ALTER TABLE planned_posts ADD COLUMN note TEXT DEFAULT ''")
    c.execute("UPDATE planned_posts SET status='merged',"
              " note='已并入产品主管（POST-STR-SUP-01）：需求理解、验收标准制定'"
              " WHERE id=1 AND status='planned'")
    c.execute("UPDATE planned_posts SET status='merged',"
              " note='已并入业务风险主管（POST-RISK-SUP-03）：合规判断、规则审查'"
              " WHERE id=4 AND status='planned'")
    c.execute("UPDATE planned_posts SET note='不并入商业分析主管；项目计划由战略部门协助制定，"
              "任务依赖/跨部门协调/员工安排/资源调度归中央总机（程序）管理'"
              " WHERE id IN (2,3) AND (note='' OR note IS NULL)")
    c.execute("UPDATE planned_posts SET note='独立职责；风控总监无审核冲突时可兼任；"
              "权限门禁由独立程序强制执行' WHERE id=5 AND (note='' OR note IS NULL)")
    c.execute("UPDATE planned_posts SET note='独立规划岗，按需招聘'"
              " WHERE id IN (6,7) AND (note='' OR note IS NULL)")
    c.execute("UPDATE planned_posts SET note='独立职责；质量总监无审核冲突时可兼任；"
              "职责：核对原始用户需求、功能完整性、实际成果及交付资料'"
              " WHERE id=8 AND (note='' OR note IS NULL)")
    # 中央总机职责：描述性规则（职责归属说明，无代码执行点）。
    c.execute("INSERT INTO rules(body,kind) SELECT "
              "'任务依赖、跨部门协调、员工安排及资源调度归中央总机（程序）管理，不设岗位、不配模型。',"
              "'descriptive' WHERE NOT EXISTS "
              "(SELECT 1 FROM rules WHERE body LIKE '任务依赖、跨部门协调%')")


def post_no_for(c, dept, position):
    """岗位编号查询：(dept, position) -> POST-XXX，无登记时返回 ''。"""
    try:
        r = c.execute("SELECT post_no FROM posts WHERE dept=? AND position=?",
                      (dept, position)).fetchone()
    except Exception:
        return ""
    return r["post_no"] if r else ""


# 规则分级 + 执行点登记（审计 §6.5 / C9）：强制规则必须有代码执行点。
# kind='enforced' 的条目须在代码里真实执行，test 字段是证明它的程序测试文件；
# kind='pending' 的条目尚未生效（原因见 note），不得冒充已执行。
RULE_ENFORCEMENT = [
    {"id": "gate", "name": "所有任务先过统一门禁", "kind": "enforced",
     "module": "automation", "function": "gate_check",
     "test": "test_regression_gate_api.py"},
    {"id": "budget", "name": "全局预算与项目预算硬停", "kind": "enforced",
     "module": "gateway", "function": "_precheck",
     "test": "test_switchboard_unify_api.py"},
    {"id": "estop", "name": "紧急停止拦住新调用", "kind": "enforced",
     "module": "gateway", "function": "_precheck",
     "test": "test_switchboard_unify_api.py"},
    {"id": "recusal", "name": "制作与审核身份分离（模型身份回避）", "kind": "enforced",
     "module": "conflict", "function": "check_eligibility",
     "test": "test_conflict.py"},
    {"id": "final-director", "name": "质量审核人不得与终审总监同模型", "kind": "enforced",
     "module": "conflict", "function": "check_eligibility",
     "test": "test_org_audit_fix_unit.py"},
    {"id": "deploy-auth", "name": "生产部署须经预授权或手动授权", "kind": "enforced",
     "module": "deploy", "function": "execute_run",
     "test": "test_regression_api.py"},
    {"id": "isolation", "name": "项目隔离（外键约束）", "kind": "enforced",
     "module": "db", "function": "db",
     "test": "test_org_audit_fix_unit.py"},
    {"id": "test-gate", "name": "终审须有自动化测试通过记录", "kind": "pending",
     "module": "review", "function": "apply_review",
     "test": "test_c4_final_gate.py",
     "note": "待他定例外规则（哪些任务可免测试放行、由谁批）；补丁已备好，未上线"},
]


def rule_enforcement():
    """登记表 + 每个执行点的实时行号（inspect 实测，行号漂移也不怕错）。
    verified：模块可导入且函数存在。"""
    import importlib
    import inspect
    out = []
    for e in RULE_ENFORCEMENT:
        line = None
        verified = False
        try:
            mod = importlib.import_module("src." + e["module"])
            fn = getattr(mod, e["function"], None)
            if fn is not None:
                verified = True
                try:
                    line = inspect.getsourcelines(fn)[1]
                except Exception:
                    line = None
        except Exception:
            pass
        out.append(dict(e, line=line, verified=verified))
    return out


def rows(c,sql,args=()): return [dict(r) for r in c.execute(sql,args)]
def get_flag(c,key):
    """系统级开关读值；无行视为 '0'（关）。表不存在时同样视为关。"""
    try:
        r=c.execute('SELECT value FROM system_flags WHERE key=?',(key,)).fetchone()
    except Exception:
        return '0'
    return r[0] if r else '0'
def set_flag(c,key,value):
    c.execute("INSERT INTO system_flags(key,value,updated) VALUES (?,?,datetime('now')) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated=datetime('now')",(key,str(value)))
# 统一门禁：全局预算文件（与 dispatch 的 one-budget.json 同一事实来源）。
# dispatch.read_budget() 委托到这里，避免两处读法漂移。
# V39: 文件缺失 / 损坏 / 字段不合法时返回 error（不回落默认值）；
# 门禁（gateway._precheck）见 error 即拒绝付费调用。展示类调用方
# 忽略 error 键（此时 used/total 为 0，仅作展示）。
import json as _json
def budget_file_path():
    # One source of truth: the same file the fused reservation layer
    # writes (room4_enforce.BUDGET_FILE honours ONE_BUDGET_FILE). Before,
    # the gate read DB.parent/one-budget.json while reservations went to
    # ONE_BUDGET_FILE, so an instance could check one file and spend another.
    env=os.getenv('ONE_BUDGET_FILE')
    return Path(env) if env else DB.parent/'one-budget.json'
def read_global_budget():
    bf=budget_file_path()
    try:
        data=_json.loads(bf.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {'used':0,'total':0,'error':'budget_config_error: 预算文件缺失：%s' % bf}
    except Exception as e:
        return {'used':0,'total':0,'error':'budget_config_error: 预算文件损坏无法解析：%s' % e}
    if not isinstance(data, dict):
        return {'used':0,'total':0,'error':'budget_config_error: 预算文件顶层不是 JSON 对象'}
    try:
        used=int(data.get('used',0)); total=int(data.get('budget',0))
    except (TypeError, ValueError):
        return {'used':0,'total':0,'error':'budget_config_error: 预算文件 used/budget 字段不合法'}
    if total <= 0 or used < 0:
        return {'used':0,'total':0,'error':'budget_config_error: 预算文件 used/budget 字段不合法'}
    return {'used':used,'total':total}
