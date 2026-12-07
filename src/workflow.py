DEPTS={'strategy':('战略总监',['产品主管','市场研究主管','商业分析主管']), 'tech':('技术总监',['架构主管','前端主管','后端主管','数据库主管','运维主管','自动化开发主管']), 'creative':('制作总监',['UI设计主管','图片主管','视频主管','文案主管']), 'quality':('质量总监',['代码审核主管','功能测试主管','性能测试主管','视觉验收主管']), 'risk':('风控总监',['安全主管','隐私主管','业务风险主管']), 'ops':('运营总监',['电商主管','短视频主管','数据主管','客服主管','广告投放主管'])}
PLAN=[('strategy','明确需求与验收标准'),('tech','技术方案与实现'),('creative','设计及内容制作'),('quality','独立测试与验收'),('risk','风险检查与发布授权核对'),('ops','交付与运营准备')]
TEMPLATES={
    '建站': PLAN,
    # 路线 03（审计 §6.4 C6）：短视频末步“数据复盘” quality→ops（复盘不是验收）；
    # 发布推广前加 risk“发布合规核对”（与建站模板同一标准）；选品末步“销售复盘” quality→ops。
    '短视频': [('strategy','选题策划'),('creative','脚本撰写'),('creative','拍摄执行'),('creative','剪辑制作'),('risk','发布合规核对'),('ops','发布推广'),('ops','数据复盘')],
    '选品': [('strategy','选品初筛'),('strategy','比价核价'),('quality','样品验收'),('ops','上架发布'),('ops','推广引流'),('ops','销售复盘')],
    # 路线 07（2026-12-02）：功能上线——一次跑通六个部门。quality/risk/ops
    # 各拆成“写计划（模型）+ 跑程序（执行器）”两个任务；顺序是依赖顺序
    # （T1 定标准 → T2 实现 → T3/T4 → T5 → T6/T7 → T8 → T9），驱动顺序
    # 走任务，不改驱动循环。
    # F-RUN-8（2026-12-02）：T5 续跑前须先有 T4 的计划文件（已完成、含
    # QC-N 用例编号），否则 pytest_execute 直接拦下、不空跑（确定性证据
    # 去重会拦下第二次执行）。T4 的用例必须编号 QC-1、QC-2、……。
    '功能上线': [('strategy','需求与验收标准'),('tech','技术方案与实现'),('creative','变更说明与面板文案'),('quality','测试计划与验收清单'),('quality','执行测试并出验收报告'),('risk','风险检查与发布授权核对'),('risk','合规程序检查并出报告'),('ops','交付与运营准备'),('ops','上线冒烟验证并出报告')],
    # v95 item 8 (run 100 resume-7): run 101 auto-diagnosis used the
    # "功能上线" template for a document-only diagnosis job -- its
    # deliver step then demanded a finished tech task that can never
    # exist, so the diagnosis failed itself ("没有已完成的技术任务，
    # 无法交付"). A diagnosis is a single strategy doc task; its
    # delivery is the report file, not a code deploy (see
    # dispatch.run_dispatch's 独立诊断 branch).
    '独立诊断': [('strategy','失败根因诊断报告')],
    # 2026-12-07: execution engine (src/engine.py). One task; the engine
    # plans, has Codex do the work, verifies by program, reviews, delivers.
    '自主执行': [('tech','自主执行')],
}
def event(c,p,body): c.execute('INSERT INTO events(project_id,body) VALUES (?,?)',(p,body))
def director_of(dept):
    return DEPTS[dept][0]
def supervisors_of(dept):
    return list(DEPTS[dept][1])
# v92 item 6: workflow templates are no longer hardcode-only. A template
# can be added at runtime (register_template, e.g. by a director decision
# or a coordinator script) or from the environment variable
# ONE_WORKFLOW_TEMPLATES_JSON (a JSON object mapping a template name to
# a list of [dept, title] pairs). Registered templates are validated
# (dept must exist, title non-empty) and behave exactly like the
# built-ins in plan(). Nothing here changes the four built-in templates.
def register_template(name, steps):
    """Add (or replace) a workflow template at runtime. steps is a list
    of (dept, title) pairs. Raises ValueError on an unknown dept or an
    empty title. Returns the template name."""
    if not (name or "").strip():
        raise ValueError("模板名不能为空")
    if not steps:
        raise ValueError("模板步骤不能为空")
    norm = []
    for s in steps:
        d, t = (s[0], s[1]) if len(s) >= 2 else (None, None)
        if d not in DEPTS:
            raise ValueError("模板步骤部门不存在：%s" % d)
        if not (t or "").strip():
            raise ValueError("模板步骤标题不能为空")
        norm.append((d, t))
    TEMPLATES[name] = norm
    return name
def _load_env_templates():
    import os, json
    raw = os.environ.get("ONE_WORKFLOW_TEMPLATES_JSON", "")
    if not raw.strip():
        return
    try:
        data = json.loads(raw)
    except Exception:
        return
    if not isinstance(data, dict):
        return
    for name, steps in data.items():
        try:
            register_template(name, steps)
        except Exception:
            continue
_load_env_templates()
def plan(c,p,goal,template='建站'):
    tasks=TEMPLATES.get(template)
    if tasks is None: raise ValueError('模板不存在：'+str(template))
    for i,(d,t) in enumerate(tasks): c.execute('INSERT INTO tasks(project_id,dept,title,status) VALUES (?,?,?,?)',(p,d,t,'ready' if i==0 else 'pending'))
    event(c,p,'已创建参考任务清单；等待人工领取或后续执行器接入。')
def advance(c,p):
    if c.execute("SELECT 1 FROM tasks WHERE project_id=? AND status IN ('ready','running','review','escalated')",(p,)).fetchone(): return
    r=c.execute("SELECT id FROM tasks WHERE project_id=? AND status='pending' ORDER BY id LIMIT 1",(p,)).fetchone()
    if r: c.execute("UPDATE tasks SET status='ready' WHERE id=?",(r['id'],))
