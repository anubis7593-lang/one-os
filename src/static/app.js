'use strict';
const $=id=>document.getElementById(id), make=(tag,txt,cls)=>{const e=document.createElement(tag);if(txt!==undefined)e.textContent=String(txt);if(cls)e.className=cls;return e};
const add=(parent,...nodes)=>{for(const n of nodes)parent.append(n);return parent};
const button=(txt,fn,cls)=>{const b=make('button',txt,cls);b.type='button';b.addEventListener('click',fn);return b};
const panel=(title)=>add(make('section'),make('h3',title));
const status={pending:'待命',ready:'待领取',running:'工作中',review:'待审核',done:'已验收',escalated:'待上级处理',blocked:'待人工'};
const dispatchStatus={running:'运行中',done:'已完成',done_partial:'已交付（部分待人工）',failed:'失败',stopped_budget:'预算停止',waiting_user:'等用户确认',cancelled:'已取消',interrupted:'已中断',stopped:'已紧急停止'};
const resumableDispatchStatuses=['failed','stopped_budget','interrupted'];
let overview=null, detail=null, selected=null, view='总览', costsData=null, modelsList=null, n8nStatus=null, codexStatus=null, codexLastRun=null, mafStatus=null, n8nData=null, n8nTemplates=null, n8nEvents=null, perfData=null, swData=null, deploysData=null, recruitData=null, hierData=null, dispatchData=null, occupancyData=null, projectBudgetData=null, evoData=null, evoLastResult=null, pendingData=null, autoRunsData=null, estopData=null, iterData=null, iterCategory=null, iterRecords=null, token=sessionStorage.getItem('one-token')||'', sequence=0;const apiBase=new URL('api/',location.href).href.replace(/\/$/,'');
let estopSaving=false, estopRevision=0;
const pages=['总览','项目中心','任务调度','组织管理','知识经验','资源中心','系统设置','系统迭代'];
async function api(path,body,method){const opts={headers:{'X-One-Token':token,'Content-Type':'application/json'}};if(body!==undefined){opts.method=method||'POST';opts.body=JSON.stringify(body)}else if(method){opts.method=method}const r=await fetch(apiBase+path,opts);let d;try{d=await r.json()}catch{throw Error('服务返回非JSON：'+r.status)}if(!r.ok)throw Error(typeof d.detail==='string'?d.detail:JSON.stringify(d.detail||r.status));return d}
function toast(t){$('toast').textContent=t;$('toast').style.display='block';setTimeout(()=>$('toast').style.display='none',4000)}
function progress(n,total){const x=make('div',undefined,'bar'),i=make('i');i.style.width=(total?Math.round(n/total*100):0)+'%';return add(x,i)}
function modal(title,fields,submit){$('dialogtitle').textContent=title;$('fields').replaceChildren();$('formerror').textContent='';for(const f of fields){const l=make('label'),el=make(f.options?'select':f.long?'textarea':'input');el.name=f.name;el.required=f.required!==false;if(f.options){for(const [v,t] of f.options){const o=make('option',t);o.value=v;el.append(o)}}else{if(el.tagName==='INPUT')el.type=f.type||'text';el.value=f.value||'';el.maxLength=f.max||12000}add(l,make('span',f.label),el);$('fields').append(l)}$('form').onsubmit=async e=>{e.preventDefault();const b=$('form').querySelector('button[type=submit]');b.disabled=true;try{await submit(Object.fromEntries(new FormData(e.currentTarget)));$('dialog').close();await load()}catch(err){$('formerror').textContent=err.message}finally{b.disabled=false}};$('dialog').showModal()}
async function loadOtherViews(){
  const ticket=++sequence;
  const read=async(path,required=false)=>{
    const data=await (required?api(path):api(path).catch(()=>null));
    if(ticket!==sequence)throw Error('数据已过期');
    return data;
  };
  try{
    const [o]=await Promise.all([read('/overview',true),refreshEmergencyStop()]);
    if(ticket!==sequence)return;
    costsData=await read('/stats/costs');
    modelsList=await read('/models');
    if(!o.projects.some(p=>p.id===selected))selected=o.projects[0]?.id??null;
    const p=selected;
    detail=p?await read('/projects/'+p,true):null;
    n8nStatus=await read('/n8n/status');
    codexStatus=await read('/codex/status');
    mafStatus=await read('/maf/status');
    n8nData=null;
    n8nTemplates=null;
    n8nEvents=null;
    if(n8nStatus?.status==='connected'&&p){
      n8nData=await read(`/n8n/workflows?project_id=${p}`);
      n8nTemplates=await read('/n8n/templates');
      n8nEvents=await read(`/n8n/events?project_id=${p}`);
    }
    perfData=await read('/org/performance');
    swData=await read('/switchboard/items');
    recruitData=await read('/recruit/overview');
    hierData=await read('/org/hierarchy');
    deploysData=p?await read(`/projects/${p}/deploys`):null;
    dispatchData=await read('/dispatch/runs');
    occupancyData=await read('/occupancy');
    projectBudgetData=p?await read('/projects/'+p+'/budget'):null;
    evoData=await read('/evolution/overview');
    pendingData=await read('/pending-tasks');
    iterData=await read('/iterations');
    autoRunsData=p?await read('/automation/runs?project_id='+p):null;
    overview=o;
    render();
  }catch(e){if(ticket===sequence)toast(e.message)}
}

function load(){
  if(view!=='总览')return loadOtherViews();
  if(!dashboard)render();
  scheduleDashboardRefresh();
  refreshDashboard(true);
}

function choose(id){
  selectProject(id);
  view='总览';
  return load();
}
function newProject(){modal('新建独立项目',[{name:'template',label:'任务模板',options:(dashboard?.panels.projects.data?.templates||overview?.templates||['建站']).map(t=>[t,t])},{name:'name',label:'项目名称',max:100},{name:'goal',label:'目标 / 交付要求',long:true,max:5000}],async d=>{const p=await api('/projects',d);selectProject(p.id);view='总览'})}
function newKnowledge(){if(!selected)return toast('先创建或选择项目');const p=selected;modal('录入经验',[{name:'title',label:'经验名称',max:150},{name:'body',label:'经验内容（不要包含密钥或客户隐私）',long:true,max:20000},{name:'scope',label:'可见范围（共享即授权其他项目查看）',options:[['private','仅当前项目'],['shared','公司共享']]}],d=>api(`/projects/${p}/knowledge`,d))}
function action(t,a){const p=selected;if(a==='start'){api(`/projects/${p}/tasks/${t.id}`,{action:a}).then(load).catch(e=>toast(e.message));return}const fields=[{name:'evidence',label:a==='submit'?'成果与自测证据（提交时程序将自动检查）':'成果、验收依据、驳回理由或交接说明',long:true}];if(a==='submit'){const deps=overview.departments[t.dept]||[],opts=[['','— 未参与 —'],...deps[1].map(x=>[x,x]),[deps[0],deps[0]]];fields.push({name:'requirement_by',label:'需求制定者（可选）',options:opts,required:false},{name:'designed_by',label:'方案设计者（可选）',options:opts,required:false},{name:'test_standard_by',label:'测试标准制定者（可选）',options:opts,required:false},{name:'code_modified_by',label:'代码修改者（可选）',options:opts,required:false},{name:'supervisor_by',label:'主管实质参与（可选）',options:opts,required:false},{name:'director_by',label:'总监实质参与（可选）',options:opts,required:false})}modal(({submit:'提交成果',replace:'人工安排替补'})[a],fields,d=>api(`/projects/${p}/tasks/${t.id}`,{action:a,...d}))}
function executeTask(t){modal('执行任务 · Codex',[{name:'prompt',label:'执行指令（留空用任务默认指令）',long:true,required:false},{name:'sandbox',label:'沙箱',options:[['workspace-write','workspace-write（可在工作区内改文件）'],['read-only','read-only（只读）']]}],async d=>{const r=await api(`/projects/${selected}/tasks/${t.id}/execute`,{prompt:d.prompt||'',sandbox:d.sandbox});toast('Codex 执行完成：改动 '+(r.changed_files||[]).length+' 个文件 · Token '+(r.total_tokens==null?'未知':r.total_tokens));await load()})}
function reviewStageName(s){return {dept:'部门审核',quality:'独立质量验收',final:'最终授权',escalated:'已升级总监',switchboard:'转中央总机',final_user:'待用户确认'}[s]||s}
function allowedReviewers(t,stage){const deps=overview.departments,dept=t.dept,assignee=t.assignee||deps[dept][1][0];if(stage==='dept')return deps[dept][1].filter(x=>x!==assignee);if(stage==='quality'){const o=dept!=='quality'?'quality':'tech';return [...deps[o][1],deps[o][0]].filter(x=>x!==assignee)}if(stage==='final')return [deps[dept][0]];return []}
async function reviewerSuggestion(t,stage){try{const a=await api(`/projects/${selected}/tasks/${t.id}/assign-reviewer`,{stage,important:false});return a.ok?('总机推荐审核人：'+a.reviewer+'（'+a.reviewer_model_id+'）'):('暂无合格审核人：'+a.reason)}catch(e){return '总机选人失败：'+e.message}}
function reviewPass(t){const stage=t.review_stage||'dept';reviewerSuggestion(t,stage).then(sug=>{const fields=[{name:'reviewer',label:'审核人（'+reviewStageName(stage)+'）',options:allowedReviewers(t,stage).map(x=>[x,x])}];if(stage==='final')fields.push({name:'category',label:'授权类别（仅五类需用户确认）',options:[['normal','常规'],['money','资金增加'],['permission','权限扩大'],['data_delete','重要数据删除'],['safety_rule','核心安全制度修改'],['major_production','未经预授权的重大生产操作']]});fields.push({name:'cross_dept',label:'是否跨部门问题',options:[['no','否'],['yes','是，提交中央总机']]});modal(reviewStageName(stage)+' · 通过 · '+sug,fields,async d=>{await api(`/projects/${selected}/tasks/${t.id}/review`,{stage,reviewer:d.reviewer,verdict:'pass',category:stage==='final'?d.category:undefined,cross_dept:d.cross_dept==='yes'});await load()})})}
function reviewFail(t){const stage=t.review_stage||'dept';const needGuide=(t.stage_fails||0)>=1;reviewerSuggestion(t,stage).then(sug=>{modal(reviewStageName(stage)+' · 驳回 · '+sug,[{name:'reviewer',label:'审核人',options:allowedReviewers(t,stage).map(x=>[x,x])},{name:'problems',label:'具体问题',long:true},{name:'evidence',label:'驳回证据',long:true},{name:'reasons',label:'驳回理由',long:true},{name:'changes',label:'修改要求',long:true},needGuide?{name:'guidance',label:'技术指导（连续失败，主管必须提供）',long:true}:{name:'guidance',label:'技术指导（可选）',long:true,required:false},{name:'cross_dept',label:'是否跨部门问题',options:[['no','否'],['yes','是，提交中央总机']]}],async d=>{await api(`/projects/${selected}/tasks/${t.id}/review`,{stage,reviewer:d.reviewer,verdict:'fail',problems:d.problems,evidence:d.evidence,reasons:d.reasons,changes:d.changes,guidance:d.guidance||'',cross_dept:d.cross_dept==='yes'});await load()})})}
function escalateTask(t,decision){const dir=overview.departments[t.dept][0];const labels={confirm_reject:'总监确认驳回',overturn:'总监推翻错误驳回',guide:'总监亲自指导',reassign:'总监安排其他员工接手',taskforce:'总监组织专项攻坚'};const fields=[];fields.push({name:'cause',label:'总监判因（必填，六选一）',options:[['employee','员工不行'],['supervisor','主管指导不到位'],['tech_plan','技术方案错'],['rules','规则错'],['tools','工具缺'],['resources','资源不够']]});if(decision==='reassign'){const emps=[...overview.departments[t.dept][1],dir,...overview.employees.filter(e=>e.dept===t.dept).map(e=>e.position)];fields.push({name:'new_assignee',label:'接手员工',options:[...new Set(emps)].map(x=>[x,x])});fields.push({name:'note',label:'交接说明',long:true,required:false})}else if(decision==='taskforce'){const b=overview.stats&&overview.stats.budget||{},rem=(b.total||0)-(b.used||0);fields.push({name:'taskforce_budget',label:'攻坚预算（token，剩余 '+rem+'）',type:'number'},{name:'taskforce_members',label:'攻坚成员（岗位名，逗号分隔）',long:true},{name:'note',label:'攻坚说明',long:true})}else{fields.push({name:'note',label:decision==='guide'?'指导内容':'处理说明',long:true})}modal(labels[decision]+' · '+dir,fields,async d=>{const body={decision,note:d.note||'',new_assignee:d.new_assignee,cause:d.cause};if(decision==='taskforce'){body.taskforce_budget=parseInt(d.taskforce_budget||'0',10);body.taskforce_members=(d.taskforce_members||'').split(/[,，、\n]+/).map(x=>x.trim()).filter(Boolean)}await api(`/projects/${selected}/tasks/${t.id}/escalate`,body);await load()})}
function reviewHistoryBox(t){const d=make('details');d.append(make('summary','查看审核记录、程序检查与升级详情'));const box=make('div');d.append(box);d.addEventListener('toggle',async()=>{if(!d.open||box.dataset.done)return;box.dataset.done='1';try{const r=await api(`/projects/${selected}/tasks/${t.id}/reviews`);if(r.checks&&r.checks.length){box.append(make('p','程序检查（提交时自动运行）：','muted'));for(const ch of r.checks)box.append(make('p',(ch.pass?'✓ ':'✗ ')+ch.name+' — '+ch.detail,'pre'))}if(!r.reviews.length)box.append(make('p','暂无审核记录','muted'));for(const v of r.reviews)box.append(make('p',`${v.stage} · ${v.verdict} · ${v.reviewer||v.actor_name} · ${v.created}${v.problems?'\n问题：'+v.problems:''}${v.reasons?'\n理由：'+v.reasons:''}${v.guidance?'\n指导：'+v.guidance:''}`,'pre'));try{const cf=await api(`/projects/${selected}/tasks/${t.id}/conflicts`);if(cf.participants&&cf.participants.length){box.append(make('p','成果参与记录（'+cf.version+' · 按模型身份判定独立性）：','muted'));for(const p of cf.participants)box.append(make('p',`${p.label||p.role} · ${p.model_id||'（仅岗位，未绑定模型）'} · ${p.position||''}`,'pre'))}else box.append(make('p','本成果尚无参与记录','muted'));if(cf.review_test)box.append(make('p','自动化测试：'+cf.review_test.status+(cf.review_test.verdict?' · 结论 '+cf.review_test.verdict:'')+' · '+(cf.review_test.last_error||''),'muted'));if(cf.reviewer_capability&&cf.reviewer_capability.length){box.append(make('p','本阶段审核人资格：','muted'));for(const rc of cf.reviewer_capability)box.append(make('p',(rc.capable?'✓ ':'✗ ')+rc.position+'（'+rc.model_id+'）— '+rc.reason,'pre'))}}catch(e2){box.append(make('p','冲突记录读取失败：'+e2.message,'muted'))}for(const e of r.escalations){box.append(make('p',`升级：${e.reason} · ${e.status}${e.director_decision?' · 总监：'+e.director_decision:''}${e.cause?' · 判因：'+({employee:'员工不行',supervisor:'主管指导不到位',tech_plan:'技术方案错',rules:'规则错',tools:'工具缺',resources:'资源不够'}[e.cause]||e.cause):''}`,'pre'));if(e.bundle_json){try{const b=JSON.parse(e.bundle_json);box.append(make('p','升级包（总监可见完整上下文）：','muted'));box.append(make('p','原始需求：'+(b.goal||''),'pre'));if(b.result)box.append(make('p','当前成果：'+b.result,'pre'));if(b.fails&&b.fails.length){box.append(make('p','历次驳回（'+b.fails.length+' 次）：','muted'));for(const f of b.fails)box.append(make('p',`${f.stage||''} · ${f.reviewer||''} · ${f.created||''}\n问题：${f.problems||''}\n证据：${f.evidence||''}\n理由：${f.reasons||''}\n要求：${f.changes||''}${f.guidance?'\n指导：'+f.guidance:''}`,'pre'))}if(b.history&&b.history.length){box.append(make('p','修改记录：','muted'));for(const h of b.history)box.append(make('p',h.action+' · '+h.evidence,'pre'))}}catch(err){box.append(make('p','升级包解析失败','muted'))}}}if(r.taskforces&&r.taskforces.length){box.append(make('p','专项攻坚：','muted'));for(const tf of r.taskforces){let members=[];try{members=JSON.parse(tf.members_json||'[]')}catch(e){}box.append(make('p',`攻坚组 #${tf.id} · ${tf.name} · 预算 ${tf.budget_tokens} token · 成员 ${members.join('、')} · ${tf.status}`,'pre'))}}}catch(err){box.append(make('p','读取失败：'+err.message,'muted'))}});return d}
function switchboardPanel(){const open=(swData&&swData.items||[]).filter(x=>x.status==='open').length;const s=panel('中央总机处理 · 待办 '+open+' 项');const items=(swData&&swData.items)||[];if(!items.length)return add(s,make('p','暂无待总机处理的事项','muted'));for(const it of items){const d=make('div',undefined,'task');add(d,make('b',`#${it.id} · ${it.kind} · ${it.task_title||''}（${it.project_name||''}）· ${it.status==='open'?'待处理':'已处理'}`),make('p',it.detail,'pre'));if(it.status==='handled'&&it.resolution)add(d,make('p','处理：'+it.resolution+(it.handled_by?'（'+it.handled_by+'）':''),'muted'));if(it.status==='open'){const row=make('div',undefined,'row');if(it.kind==='missing_reviewer'){row.append(button('重新选人',async()=>{try{const r=await api(`/switchboard/items/${it.id}/retry`,{});toast(r.ok?'重新选人成功：'+r.reviewer:'仍缺少合格审核人：'+r.reason)}catch(e){toast(e.message)}await load()}));row.append(button('指派审核人',()=>assignReviewer(it)))}row.append(button('处理',()=>resolveItem(it)));d.append(row)}s.append(d)}return s}
const pendingCat={in_progress:'进行中/排队中',awaiting_decision:'等待决策',dependency:'存在依赖',paused:'明确暂停',unfinished:'未完成技术缺口'};
const pendingSt={open:'待处理',in_progress:'进行中',done:'已完成',cancelled:'已取消',paused:'已暂停'};
function pendingPanel(){const s=panel('待办任务账本 · 总机跟踪');const items=(pendingData&&pendingData.tasks)||[];const open=items.filter(x=>x.status==='open'||x.status==='in_progress').length;add(s,make('p',`共 ${items.length} 项 · 待处理 ${open} 项（完成/取消/暂停后移出待处理）`,'muted'));s.append(button('＋ 登记待办',()=>modal('登记待办任务',[{name:'title',label:'事项',max:200},{name:'detail',label:'卡点 / 备注',long:true,max:5000},{name:'category',label:'分类',options:Object.entries(pendingCat)}],async d=>{await api('/pending-tasks',{...d});await load()})));for(const it of items){const x=make('div',undefined,'task');add(x,make('b',`#${it.id} · ${it.title}`),make('p',`${pendingCat[it.category]||it.category} · ${pendingSt[it.status]||it.status}`+(it.ref?` · ${it.ref}`:'')+(it.detail?` · ${it.detail}`:''),'muted'));const a=make('div',undefined,'row');if(it.status!=='done')a.append(button('完成',async()=>{await api(`/pending-tasks/${it.id}/status`,{status:'done'});await load()}));if(it.status!=='cancelled')a.append(button('取消',async()=>{await api(`/pending-tasks/${it.id}/status`,{status:'cancelled'});await load()}));if(it.status!=='paused')a.append(button('暂停',async()=>{await api(`/pending-tasks/${it.id}/status`,{status:'paused'});await load()}));if(it.status==='paused'||it.status==='done'||it.status==='cancelled')a.append(button('继续跟踪',async()=>{await api(`/pending-tasks/${it.id}/status`,{status:'in_progress'});await load()}));add(x,a);s.append(x)}return s}
function assignReviewer(it){const t=(detail&&detail.tasks||[]).find(x=>x.id===it.task_id);if(!t)return toast('该事项的任务不在当前项目，无法指派');const stage=it.stage||t.review_stage||'dept';const reviewers=allowedReviewers(t,stage);if(!reviewers.length)return toast('本阶段无可选审核人');modal('指派审核人 · '+t.title,[{name:'reviewer',label:'审核人（'+reviewStageName(stage)+'）',options:reviewers.map(x=>[x,x])},{name:'note',label:'指派说明（可选）',long:true,required:false}],async d=>{await api(`/switchboard/items/${it.id}/assign`,{reviewer:d.reviewer,note:d.note||''});await load()})}
function resolveItem(it){modal('处理待办 · #'+it.id,[{name:'resolution',label:'处理说明',long:true}],async d=>{await api(`/switchboard/items/${it.id}/resolve`,{resolution:d.resolution});await load()})}
function perfPanel(){const s=panel('绩效考核 · 错误与指导记录');const list=(perfData&&perfData.performance)||[];if(!list.length)return add(s,make('p','暂无绩效记录','muted'));for(const p of list)add(s,make('div',`${p.name} · ${p.role}（${overview.departments[p.dept]?overview.departments[p.dept][0]:p.dept}）`,'task'),make('p',`员工错误 ${p.employee_error} · 主管错误 ${p.supervisor_error} · 指导 ${p.guidance_given} · 接手 ${p.reassign} · 攻坚 ${p.taskforce}`,'muted'));return s}
function taskList(){const s=panel('任务执行中心 · 当前项目');if(!detail)return add(s,make('p','请先创建项目','muted'));for(const t of detail.tasks){const x=make('div',undefined,'task'),r=make('div',undefined,'row');add(r,make('b',t.title),make('span','● '+status[t.status],t.status));add(x,r,make('small',`#${t.id} · ${overview.departments[t.dept][0]} · 执行人 ${t.assignee||'—'} · 驳回 ${t.attempts} 次`));if(t.review_stage)add(x,make('p','审核阶段：'+reviewStageName(t.review_stage)+(t.stage_fails?` · 本阶段驳回 ${t.stage_fails} 次（3 次升级）`:'')+(t.escalation_rounds?` · 已升级 ${t.escalation_rounds} 轮（2 轮转总机）`:''),'muted'));if(t.result)add(x,make('p',t.result,'pre'));const history=(detail.history||[]).filter(h=>h.task_id===t.id);if(history.length){const h=make('details');h.append(make('summary','查看提交与审核历史 ('+history.length+')'));for(const z of history){if(z.action==='handover'){try{const hv=JSON.parse(z.evidence);h.append(make('p','结构化交接：','muted'));h.append(make('p','任务：'+(hv.task||'')+'\n项目目标：'+(hv.project_goal||'')+'\n成果：'+((hv.source&&hv.source.result)||'')+'\n经验（已给指导）：'+((hv.experience||[]).join('；')||'无')+'\n测试证据：'+(hv.test_evidence||'')+'\n未解决问题：'+((hv.unsolved||[]).map(u=>u.problem).join('；')||'无'),'pre'))}catch(err){h.append(make('p',z.action+' · '+z.evidence,'pre'))}}else h.append(make('p',z.action+' · '+z.evidence,'pre'))}x.append(h)}x.append(reviewHistoryBox(t));const a=make('div',undefined,'row');if(t.status==='ready')a.append(button('领取',()=>action(t,'start')));if(t.status==='running')a.append(button('提交成果',()=>action(t,'submit')),button('执行（Codex）',()=>executeTask(t)));if(t.status==='review'&&t.review_stage!=='escalated'&&t.review_stage!=='final_user'&&t.review_stage!=='switchboard')add(a,button('审核通过',()=>reviewPass(t)),button('驳回',()=>reviewFail(t)));if(t.status==='review')a.append(button('自动化测试（n8n）',async()=>{try{const r=await api(`/projects/${selected}/tasks/${t.id}/review-tests`,{});toast('自动化测试：'+r.status+' · '+(r.detail||''))}catch(e){toast(e.message)}await load()}));if(t.status==='review'&&t.review_stage==='final_user')a.append(button('用户确认最终授权',()=>modal('用户确认最终授权',[{name:'confirm',label:'是否确认',options:[['yes','确认通过'],['no','拒绝，退回最终授权']]}],async d=>{await api(`/projects/${selected}/tasks/${t.id}/user-confirm`,{confirm:d.confirm==='yes'});await load()})));if(t.status==='review'&&t.review_stage==='escalated')add(a,button('总监确认驳回',()=>escalateTask(t,'confirm_reject')),button('总监推翻驳回',()=>escalateTask(t,'overturn')),button('总监亲自指导',()=>escalateTask(t,'guide')),button('安排其他员工接手',()=>escalateTask(t,'reassign')),button('组织专项攻坚',()=>escalateTask(t,'taskforce')));if(t.status==='escalated')a.append(button('人工安排替补',()=>action(t,'replace')));if(t.status==='blocked')a.append(button('人工接手',()=>action(t,'replace')));add(x,a);s.append(x)}return s}
const ITER_SECTIONS=['问题','解决','测试方法','测试遇到的问题','解决方案','最后结果','上线后问题','解决方法','上线后最后结果'];
async function refreshIterations(){try{iterData=await api('/iterations')}catch(e){toast(e.message)}if(view==='系统迭代')render()}
async function openIterCategory(name){iterCategory=name;iterRecords=null;render();try{const r=await api('/iterations/records?category='+encodeURIComponent(name));if(view==='系统迭代'&&iterCategory===name){iterRecords=r;render()}}catch(e){toast(e.message)}}
function iterations(){const s=panel('系统迭代 · 从建设开始到现在的完整迭代史');if(!iterData){s.append(make('p','迭代数据读取失败','muted'));return s}const st=iterData.status,ct=st.counts;add(s,make('p',`当前版本：${st.version==null?'未知':'?v='+st.version} · 全局预算已用 ${st.budget.used} / ${st.budget.total} token · 迭代记录 ${ct.iteration_records} 条 · 知识 ${ct.knowledge_shared} 条（公司共享）· 员工 ${ct.employees} 人 · 项目 ${ct.projects} 个 · 任务 ${ct.tasks} 个 · 待办待处理 ${ct.pending_open} 项 · 已暂停 ${ct.pending_paused} 项（每次打开现查）`,'muted'));if(iterCategory){s.append(button('← 返回类别列表',()=>{iterCategory=null;iterRecords=null;render()}));add(s,make('h3','类别：'+iterCategory));if(!iterRecords){s.append(make('p','加载中…','muted'));return s}for(const g of iterRecords.groups){const d=make('details');d.append(make('summary',`${g.version} · ${g.records.length} 条`));for(const r of g.records){const x=make('div',undefined,'task');add(x,make('b',r.title),make('p',`${r.kind} · ${r.status==='open'?'未解决':'已解决'}`,'muted'));for(const k of ITER_SECTIONS)add(x,make('p',k+'：'+(r.sections[k]||'无详细记录'),'pre'));add(x,make('p','来源：'+r.source,'muted'));d.append(x)}s.append(d)}return s}add(s,make('p','默认只显示类别列表，点进一个类别才看它的条目；类别内按版本折叠，默认收起，点开才展开详情。类别计数每次打开现查。','muted'));for(const c of iterData.categories){const x=make('div',undefined,'task');add(x,make('b',c.name),make('p',`共 ${c.total} 条 · 未解决 ${c.unresolved} 条`,'muted'));x.append(button('查看',()=>openIterCategory(c.name)));s.append(x)}if(iterData.unclassified&&iterData.unclassified.length){add(s,make('h3','待分类（新版本部署后自动出现）'));for(const u of iterData.unclassified)add(s,make('p',`知识 #${u.knowledge_id} · ${u.title}`,'pre'))}return s}
function knowledgeList(){const s=panel('知识经验 · 项目隔离 / 公司共享');s.append(button('＋ 录入经验',newKnowledge));if(!detail)return s;for(const k of detail.knowledge){const d=make('div',undefined,'task');add(d,make('b',k.title),make('p',`${k.scope==='shared'?'公司共享':'项目私有'} · 来源项目 #${k.project_id}${k.linked?' · 已引用':''}`,'muted'),make('p',k.body,'pre'));if(!k.linked)d.append(button('引用到当前项目',async()=>{try{await api(`/projects/${selected}/refs`,{knowledge_id:k.id});await load()}catch(e){toast(e.message)}}));s.append(d)}return s}

let pendingAttach={images:[],video:null};
function fileToB64(f){return f.arrayBuffer().then(ab=>{const b=new Uint8Array(ab);let s='';for(let i=0;i<b.length;i+=16384)s+=String.fromCharCode(...b.subarray(i,i+16384));return btoa(s)})}
function downscaleImage(f,maxW){return new Promise((res,rej)=>{const img=new Image();img.onload=()=>{const w=Math.min(img.width,maxW),h=Math.max(1,Math.round(img.height*w/img.width)),cv=document.createElement('canvas');cv.width=w;cv.height=h;cv.getContext('2d').drawImage(img,0,0,w,h);URL.revokeObjectURL(img.src);cv.toBlob(bl=>{if(!bl)return rej(Error('图片压缩失败'));bl.arrayBuffer().then(ab=>{const b=new Uint8Array(ab);let s='';for(let i=0;i<b.length;i+=16384)s+=String.fromCharCode(...b.subarray(i,i+16384));res(btoa(s))})},'image/jpeg',0.8)};img.onerror=()=>rej(Error('图片读不出来'));img.src=URL.createObjectURL(f)})}
function attachThumb(pid,aid){const img=make('img',undefined,'attachthumb');img.alt='图片 #'+aid;fetch(apiBase+'/projects/'+pid+'/assets/'+aid,{headers:{'X-One-Token':token}}).then(r=>{if(!r.ok)throw Error(''+r.status);return r.blob()}).then(bl=>{img.src=URL.createObjectURL(bl)}).catch(()=>{img.alt='图片加载失败'});return img}
function renderAttach(b,json){try{const at=JSON.parse(json||'');if(!at||typeof at!=='object')return;if(at.images)for(const aid of at.images)b.append(attachThumb(selected,aid));if(at.video)b.append(make('div','🎬 视频（'+at.video.frames+' 帧画面，已看完画面，未听声音）','attachvideo'));if(at.links)for(const l of at.links)b.append(make('div','🔗 '+(l.title||'需 JS 渲染，只认出平台/编号')+' · '+l.final_url,'attachlink'))}catch{}}
function renderChatLog(log,messages){
const scrollTop=log.scrollTop;
log.replaceChildren();
for(const m of messages){const b=make('div',undefined,'msg bubble '+(m.role==='user'?'user':m.role==='assistant'?'assistant':'system'));b.dataset.mid=m.id;if(m.role==='assistant'){b.append(make('small',m.sender||'AI 文本助手','sender'),make('div',m.body,'bubblebody'))}else{b.append(make('div',m.body,'bubblebody'))}if(m.attachment_json)renderAttach(b,m.attachment_json);log.append(b)}
log.append(make('p','发一句话，总机按内容处理：提问直接回答；工作指令先报预算、直接派单，完成后把交付发回这里；查预算、账本直接读库，不花 Token。发送即可能调用模型、花费 Token。','muted'));
log.scrollTop=scrollTop;
}
function chat(messages=detail?.messages||[]){
const s=panel('与 ONE OS 对话'),log=make('div',undefined,'chatlog chatbubbles');
renderChatLog(log,messages);
s.append(log);
const f=make('form',undefined,'chatbar'),t=make('textarea');t.placeholder='跟 ONE OS 说句话…';t.maxLength=12000;
t.addEventListener('input',()=>{t.style.height='auto';t.style.height=Math.min(t.scrollHeight,160)+'px'});
t.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();f.requestSubmit()}});
const chips=make('div',undefined,'attachbar');
const showAttach=()=>{chips.replaceChildren();
if(pendingAttach.images.length)chips.append(make('span','已贴 '+pendingAttach.images.length+' 张图（随下一条消息发）','chip'),button('×',()=>{pendingAttach.images=[];showAttach()},'chipx'));
if(pendingAttach.video!==null)chips.append(make('span','已选视频（随下一条消息发，只看画面、不听声音）','chip'),button('×',()=>{pendingAttach.video=null;showAttach()},'chipx'))};
const attach=button('📷',()=>{const inp=document.createElement('input');inp.type='file';inp.accept='image/jpeg,image/png,image/gif,image/webp,video/mp4,video/quicktime,video/webm,video/x-matroska,video/avi';inp.onchange=async()=>{const f=inp.files[0];if(!f)return;try{
if(/^video\//.test(f.type)||/\.(mp4|mov|mkv|webm|avi|m4v)$/i.test(f.name)){
if(f.size>20*1024*1024)return toast('视频超过 20 MiB 上限，请剪短或压小再发');
const b64=await fileToB64(f);const r=await api(`/projects/${selected}/media`,{name:f.name,content:b64,kind:'video'});
pendingAttach.video=r.id;toast('视频已就绪：'+f.name+'（发送后只看画面、不听声音）');
}else{
if(pendingAttach.images.length>=4)return toast('一次最多贴 4 张图');
if(f.size>2*1024*1024)return toast('单张图片最多 2 MiB');
const small=await downscaleImage(f,512);const r=await api(`/projects/${selected}/assets`,{name:f.name,content:small});
pendingAttach.images.push(r.id);toast('图片已就绪（'+pendingAttach.images.length+'/4）');
}
showAttach()}catch(err){toast(err.message)}};inp.click()},'attachbtn');attach.title='图片 / 视频';attach.id='chat-attach';
const send=make('button','➤','sendbtn primary');send.type='submit';send.setAttribute('aria-label','发送');send.disabled=!selected;
f.onsubmit=async e=>{e.preventDefault();const body=t.value.trim();if(!body)return toast('先输入内容');send.disabled=true;try{if(pendingAttach.images.length||pendingAttach.video!==null){await api(`/projects/${selected}/ask`,{body,image_asset_ids:pendingAttach.images,video_asset_id:pendingAttach.video,confirm_paid:true});pendingAttach={images:[],video:null};}else{await api(`/projects/${selected}/chat`,{body});}t.value='';t.style.height='auto';await load()}catch(err){toast(err.message);await load()}finally{send.disabled=!selected}};
add(f,attach,t,send);s.append(chips);s.append(f);showAttach();return s}
function deptLight(d){return d.working?('● 工作中（运行 '+d.running+' · 待审 '+d.review+' · 升级 '+d.escalated+'）'):'● 待命'}
function hero(data){const s=make('section',undefined,'hero');add(s,make('h1','ONE OS 壹号'),make('p','一句指令 · 多项目并行管理 · 真实状态驱动','muted'));const orb=make('div',undefined,'orb');add(orb,make('span','⬡'),make('b','中央总机'));s.append(orb);add(s,make('p',data.ai==='enabled'?'总机已配置（单次调用）':'总机未连接','muted'));const _sw=data.switchboard_open;if(_sw)add(s,make('p','中央总机待办 '+_sw+' 项（见任务调度）','muted'));add(s,make('p','老板：Watanabe（最终决策 · 最终授权确认人）→ 中央总机（程序化管理中枢）→ 6 位总监 → 主管 → 员工。状态灯来自全部项目的真实任务记录。','muted'));const g=make('div',undefined,'depts'),icons=['◎','⌘','▧','✓','◇','▥'];Object.entries(data.departments).forEach(([key,[name,subs]],i)=>{const st=data.dept_status[key]||{working:false};const d=make('div',undefined,'dept '+(st.working?'live':''));const dir=data.directors.find(x=>x.dept===key),holder=dir?.holders[0];add(d,make('div',icons[i],'symbol'),make('h3',name),make('div',deptLight(st),'state '+(st.working?'running':'pending')));if(holder)d.append(make('p',holder.model_id||holder.model,'muted'));const det=make('details');det.append(make('summary','展开下属与人才池'));det.dataset.dept=key;if(dir){for(const sv of dir.supervisors){const h=sv.holders[0];det.append(make('p','└ '+sv.position+(h?' — '+(h.model_id||h.model)+'（'+h.state+'）':' — 未填人'),'pre'));for(const p of sv.pool){det.append(make('p','　'+(p.kind==='backup'?'替补':'候选')+' · '+p.model_id+' · '+p.basis,'muted'));for(const l of capLines(p)||[])det.append(make('p','　　'+l,'muted'))}}for(const p of dir.pool){det.append(make('p','总监人才池 · '+(p.kind==='backup'?'替补':'候选')+' · '+p.model_id+' · '+p.basis,'muted'));for(const l of capLines(p)||[])det.append(make('p','　　'+l,'muted'))}for(const pp of dir.planned)det.append(make('p','待招规划岗 · '+pp.position+'（未填人）','muted'))}else{for(const x of subs)det.append(make('div','└ '+x))}d.append(det);g.append(d)});s.append(g);return s}
function homeProjects(data){const s=panel('项目状态 · 点击切换项目');if(!data.projects.length)return add(s,make('p','暂无项目','muted'));s.append(...projectButtons(data.projects));s.append(button('＋ 新建项目',newProject,'primary'));return s}
function poolLines(list){const out=[];for(const p of list||[]){out.push((p.kind==='backup'?'替补':'候选')+' · '+p.model_id+'（'+p.status+'） — '+p.basis);for(const l of capLines(p)||[])out.push('　'+l)}return out}
function capLines(o){ // 能力三分类（路线 04 阶段四）：已验证 / 供应商声明 / 待考核，分开三行，绝不并成一个分数；无数据时回退 basis
  try{const cc=o&&o.capability_json?JSON.parse(o.capability_json):(o&&o.capability_classes||null);
  if(!cc)return null;const out=[];
  if(cc.verified&&cc.verified.length)out.push('已验证能力：'+cc.verified.join('；'));
  if(cc.vendor_declared&&cc.vendor_declared.length)out.push('供应商声明能力：'+cc.vendor_declared.join('；'));
  if(cc.pending&&cc.pending.length)out.push('待考核能力：'+cc.pending.join('；'));
  return out.length?out:null}catch(e){return null}}
function busyMark(mid){const a=(occupancyData&&occupancyData.assignments||[]).find(z=>z.model_id===mid);return a?(' · ● 正忙：项目 #'+a.project_id+' '+a.project_name+'（轮次 #'+a.run_id+'）'):''}
function org(){const s=panel('组织管理 · 汇报关系与人才库');s.append(button('＋ 登记候选员工',()=>modal('员工登记',[{name:'dept',label:'部门',options:Object.entries(overview.departments).map(([k,v])=>[k,v[0]])},{name:'position',label:'岗位名称',max:100},{name:'model',label:'实际模型ID（即模型身份）',max:150},{name:'alias',label:'模型别名（可空）',max:150,required:false},{name:'qualifications',label:'岗位资格（逗号分隔，可空）',max:500,required:false},{name:'state',label:'人工记录状态（不代表自动取得权限）',options:[['candidate','候选'],['trial','试用'],['primary','主力'],['backup','替补'],['suspended','暂停']]}],d=>api('/employees',d))));if(hierData){add(s,make('p','老板：'+hierData.boss.name+'（'+hierData.boss.note+'）→ 中央总机（'+hierData.switchboard.note+'）','muted'));for(const d of hierData.directors){const x=make('div',undefined,'task');const h=d.holders[0];add(x,make('b',(d.post_no?d.post_no+' · ':'')+d.position+'（'+overview.departments[d.dept][0]+'）'),make('p',(h?h.employee_no+' · '+(h.model_id||h.model)+'（'+h.state+'） · 汇报给中央总机':'未填人')+(h?busyMark(h.model_id||h.model):''),'muted'));for(const l of poolLines(d.pool))x.append(make('p','总监人才池 · '+l,'muted'));for(const sv of d.supervisors){const sh=sv.holders[0];x.append(make('p','└ '+(sv.post_no?sv.post_no+' · ':'')+sv.position+(sh?' — '+(sh.model_id||sh.model)+'（'+sh.state+'） · 汇报给'+sv.reports_to:' — 未填人')+(sh?busyMark(sh.model_id||sh.model):''),'pre'));for(const l of poolLines(sv.pool))x.append(make('p','　'+l,'muted'))}for(const pp of d.planned)x.append(make('p','待招规划岗 · '+pp.position+' — 所需能力：'+pp.required_capability+'（未填人，由招聘系统填补）','muted'));s.append(x)}if(hierData.vacant&&hierData.vacant.length)for(const v of hierData.vacant)s.append(make('p','待招岗位 · '+v.post_no+' '+v.position+'（'+overview.departments[v.dept][0]+'）— 已登记，无持有人，由招聘系统填补','muted'))}else{for(const [k,[n,subs]] of Object.entries(overview.departments)){const d=make('div',undefined,'task');add(d,make('b',n),make('p',subs.join(' · '),'muted'));for(const e of overview.employees.filter(x=>x.dept===k)){d.append(make('p',`${e.post_no?e.post_no+' · ':''}${e.employee_no?e.employee_no+' · ':''}${e.position} — ${e.model_id||e.model} (${e.state})${busyMark(e.model_id||e.model)}`));if(e.family||e.vendor)d.append(make('p',`${e.vendor||''} / ${e.family||''} ${e.version||''}${e.alias?' · 别名 '+e.alias:''}`,'muted'))}s.append(d)}}return s}
function allPostOptions(){const opts=[];for(const [k,[n,subs]] of Object.entries(overview.departments)){opts.push([n,n]);for(const x of subs)opts.push([x,n+' · '+x])}if(recruitData)for(const pp of recruitData.planned_posts)opts.push([pp.position,overview.departments[pp.dept][0]+' · '+pp.position+'（待招规划岗）']);return opts}
function recruitPanel(){const s=panel('AI 招聘 · 需求 → 筛选 → 考试 → 试用 → 任命');const r=recruitData;if(!r)return add(s,make('p','招聘数据读取失败','muted'));const b=r.budget;add(s,make('p',b.detail,'muted'));add(s,make('p','价格说明：'+r.catalog_price_note,'muted'));s.append(button('设置招聘预算上限',()=>modal('招聘预算上限',[{name:'cap_tokens',label:'上限（Token，默认 100000，占 ONE-OS 总预算 10%）'}],async d=>{await api('/recruit/budget',{cap_tokens:Number(d.cap_tokens)});await load()})));s.append(button('＋ 提交招聘需求',()=>modal('提交招聘需求',[{name:'dept',label:'部门',options:Object.entries(overview.departments).map(([k,v])=>[k,v[0]])},{name:'position',label:'岗位（现有岗位或待招规划岗）',options:allPostOptions()},{name:'reason',label:'原因',options:[['new_post','新增岗位'],['capability_shortfall','能力不足'],['replacement','替换']]},{name:'required_capability',label:'所需能力',long:true},{name:'tool_capability',label:'工具能力（可空）',long:true,required:false},{name:'filed_by_role',label:'提需求人岗位（可空）',required:false},{name:'filed_by_model_id',label:'提需求人模型ID（可空）',required:false}],async d=>{await api('/recruit/needs',d);await load()})));const needs=r.needs||[];if(!needs.length)s.append(make('p','暂无招聘需求','muted'));for(const n of needs){const x=make('div',undefined,'task');add(x,make('b','#'+n.id+' · '+n.position+'（'+overview.departments[n.dept][0]+'）· '+({new_post:'新增岗位',capability_shortfall:'能力不足',replacement:'替换'})[n.reason]+' · '+n.status),make('p','所需能力：'+n.required_capability+(n.tool_capability?' · 工具：'+n.tool_capability:''),'muted'));const a=make('div',undefined,'row');if(!['assigned','closed','cancelled'].includes(n.status))a.append(button('程序筛选',async()=>{const sc=await api(`/recruit/needs/${n.id}/screen`,{});toast('筛选完成：'+sc.shortlist.length+' 名候选，'+sc.detail);await load()}));if(!['assigned','closed','cancelled'].includes(n.status))a.append(button('＋ 考试',()=>modal('针对性考试（只建记录，不自动调用模型）',[{name:'candidate_model_id',label:'应聘模型ID（须已筛选/在人才池）',max:150},{name:'task_desc',label:'考试任务描述',long:true},{name:'pass_criteria',label:'程序可判的通过标准',long:true},{name:'assessor_model_id',label:'考核人模型ID（可空）',required:false},{name:'simulated',label:'考试类型',options:[['1','模拟/程序考试（0 token）'],['0','实付考试（计入招聘预算）']]}],async d=>{await api(`/recruit/needs/${n.id}/exams`,{...d,simulated:d.simulated==='1'});await load()})));if(!['assigned','closed','cancelled'].includes(n.status))a.append(button('＋ 试用',()=>modal('低风险试用（须先通过考试）',[{name:'candidate_model_id',label:'应聘模型ID',max:150},{name:'task_id',label:'关联任务ID（可空）',required:false}],async d=>{await api(`/recruit/needs/${n.id}/trials`,{candidate_model_id:d.candidate_model_id,task_id:d.task_id?Number(d.task_id):null});await load()})));if(!['assigned','closed','cancelled'].includes(n.status))a.append(button('任命',()=>modal('任命（须考试/试用通过）',[{name:'model_id',label:'任命模型ID',max:150},{name:'new_state',label:'任命为',options:[['candidate','候选'],['trial','试用'],['backup','替补'],['primary','主力（须考试+试用通过）']]}],async d=>{await api(`/recruit/needs/${n.id}/assign`,d);await load()})));add(x,a);for(const c of n.screenings||[]){x.append(make('p','筛选 #'+c.rank+' · '+c.model_id+' — '+c.basis,'muted'));for(const l of capLines(c)||[])x.append(make('p','　'+l,'muted'))}for(const e of n.exams||[]){x.append(make('p','考试 #'+e.id+' · '+e.candidate_model_id+' · '+(e.simulated?'模拟':'实付')+' · '+(e.result==='pending'?'待出结果':e.result),'pre'));if(e.result==='pending')x.append(button('记录考试结果',()=>modal('记录考试结果',[{name:'result',label:'结果',options:[['pass','通过'],['fail','未通过']]},{name:'evidence',label:'考试证据',long:true},{name:'assessor_model_id',label:'考核人模型ID（不得是应聘者本人）',max:150},{name:'producer_model_id',label:'证据制作人模型ID（可空）',required:false},{name:'tokens_used',label:'花费 Token（模拟考试填 0）'}],async d=>{await api(`/recruit/exams/${e.id}/result`,{...d,tokens_used:Number(d.tokens_used||0)});await load()})))}for(const t of n.trials||[]){x.append(make('p','试用 #'+t.id+' · '+t.candidate_model_id+(t.task_id?' · 任务 #'+t.task_id:'')+' · '+(t.result==='pending'?'待出结果':t.result),'pre'));if(t.result==='pending')x.append(button('记录试用结果',()=>modal('记录试用结果',[{name:'result',label:'结果',options:[['pass','通过'],['fail','未通过']]},{name:'evidence',label:'试用证据',long:true},{name:'assessor_model_id',label:'考核人模型ID（不得是应聘者本人）',max:150},{name:'producer_model_id',label:'证据制作人模型ID（可空）',required:false},{name:'tokens_used',label:'花费 Token（0 表示无模型调用）'}],async d=>{await api(`/recruit/trials/${t.id}/result`,{...d,tokens_used:Number(d.tokens_used||0)});await load()})))}s.append(x)}const as=(r.assessments||[]);add(s,make('p','考核记录（管理者/员工/晋升，替换须附结构化交接）','muted'));if(!as.length)s.append(make('p','暂无考核记录','muted'));for(const a of as.slice(0,10))s.append(make('p','#'+a.id+' · '+a.position+' · '+a.kind+' · '+a.verdict+(a.handover_json?' · 已交接':''),'pre'));s.append(button('＋ 考核（管理者/晋升/替换）',()=>modal('考核',[{name:'dept',label:'部门',options:Object.entries(overview.departments).map(([k,v])=>[k,v[0]])},{name:'position',label:'岗位',options:allPostOptions()},{name:'model_id',label:'被考核模型ID',max:150},{name:'kind',label:'考核类型',options:[['manager','管理者考核'],['employee','员工考核'],['promotion','晋升考核']]},{name:'guidance',label:'指导（管理者考核必填）',long:true,required:false},{name:'problem_solving',label:'解疑难（管理者考核必填）',long:true,required:false},{name:'error_finding',label:'发现错误（管理者考核必填）',long:true,required:false},{name:'error_correction',label:'纠正错误（管理者考核必填）',long:true,required:false},{name:'verdict',label:'结论',options:[['good','优秀'],['improve','待改进'],['replace','替换（须交接）']]},{name:'detail',label:'说明',long:true,required:false},{name:'h_tasks',label:'交接：任务（替换必填）',long:true,required:false},{name:'h_source',label:'交接：源码（替换必填）',long:true,required:false},{name:'h_experience',label:'交接：经验（替换必填）',long:true,required:false},{name:'h_test',label:'交接：测试证据（替换必填）',long:true,required:false},{name:'h_unsolved',label:'交接：未解决问题（替换必填）',long:true,required:false},{name:'assessor_model_id',label:'考核人模型ID（可空）',required:false}],async d=>{const h=d.verdict==='replace'?{tasks:d.h_tasks,source:d.h_source,experience:d.h_experience,test_evidence:d.h_test,unsolved:d.h_unsolved}:null;await api('/recruit/assessments',{...d,handover:h});await load()})));return s}
async function refreshEmergencyStop() {
  if (estopSaving) return;
  const revision=++estopRevision;
  const data=await api('/automation/emergency-stop').catch(()=>null);
  if (revision===estopRevision) estopData=data;
}
async function toggleEmergencyStop(projectId) {
  if (estopSaving) return;
  if (!estopData) {
    await refreshEmergencyStop();
    render();
    return;
  }
  const body={on:!estopData.emergency_stop};
  if (projectId!=null) body.project_id=projectId;
  estopSaving=true;
  // An earlier status read must not overwrite the result of this write.
  ++estopRevision;
  render();
  try {
    estopData=await api('/automation/emergency-stop',body);
  } catch (error) {
    estopData=null;
    toast(error.message);
  } finally {
    estopSaving=false;
    render();
  }
  if (estopData && projectId!=null) await load();
}
function emergencyStopControl(projectId) {
  const stopped=estopData?.emergency_stop;
  let status='状态读取失败';
  let label='重试读取急停状态';
  if (stopped===true) {
    status='已停止（新的模型调用与自动化执行全部暂停，在途执行跑完当前一步后停下）';
    label='解除紧急停止';
  } else if (stopped===false) {
    status='运行中';
    label='启用紧急停止';
  }
  const control=button(estopSaving?'正在更新急停状态…':label,()=>toggleEmergencyStop(projectId));
  control.disabled=estopSaving;
  return add(make('div'),make('h3','全局紧急停止'),make('p',status,'muted'),control);
}
function settings(){const s=panel('规则与系统设置');s.append(emergencyStopControl());add(s,make('p','规则为人工记录，不是可执行权限策略。核心运行限制由代码决定。','muted'),button('＋ 记录工作规则',()=>modal('记录规则',[{name:'body',label:'规则内容',long:true,max:5000}],d=>api('/rules',d))));for(const r of overview.rules)add(s,make('p',`#${r.id} · ${r.body}`,'pre'));add(s,make('h3','n8n API Key'),make('p','状态：'+(n8nStatus?n8nStatus.status+' · '+n8nStatus.detail:'读取失败'),'muted'),make('p','密钥只保存在服务器后端 /root/one-os/.env（0600），永不显示、不进前端代码。创建位置：n8n 界面 → 设置 → n8n API。','muted'),button('保存 n8n API Key',()=>modal('保存 n8n API Key',[{name:'key',label:'n8n API Key',type:'password',max:500}],async d=>{const r=await api('/n8n/key',{key:d.key});toast(r.status==='connected'?'已保存，n8n 已连接':'已保存，n8n 状态：'+r.status+' · '+(r.detail||''))})));s.append(evolutionPanel());return s}
function upload(){if(!selected)return toast('先创建项目');const p=selected,el=make('input');el.type='file';el.onchange=async()=>{const f=el.files[0];if(!f)return;if(f.size>2097152)return toast('单文件最多2 MiB');try{const b=new Uint8Array(await f.arrayBuffer());let binary='';for(let i=0;i<b.length;i+=16384)binary+=String.fromCharCode(...b.subarray(i,i+16384));await api(`/projects/${p}/assets`,{name:f.name,content:btoa(binary)});await load();toast('资料已保存至项目 #'+p)}catch(e){toast(e.message)}};el.click()}
async function downloadAsset(a){try{const p=selected,r=await fetch(`${apiBase}/projects/${p}/assets/${a.id}`,{headers:{'X-One-Token':token}});if(!r.ok)throw Error('下载失败：'+r.status);const u=URL.createObjectURL(await r.blob()),l=make('a');l.href=u;l.download=a.name;document.body.append(l);l.click();l.remove();setTimeout(()=>URL.revokeObjectURL(u),1000)}catch(e){toast(e.message)}}
function assetList(){const s=panel('项目资料 · 私有存储');s.append(button('上传资料',upload));for(const a of detail?.assets||[]){const x=make('div',undefined,'row');add(x,make('span',a.name+' · '+a.size+' B'),button('下载',()=>downloadAsset(a)));s.append(x)}return s}
function n8nLabel(){if(!n8nStatus)return '未接入 · 状态未知';if(n8nStatus.status==='connected')return '已连接 · '+n8nStatus.base_url;if(n8nStatus.status==='not_configured')return '未接入 · 未配置 API Key（待验证）';return '未连接 · '+(n8nStatus.detail||'')}
function codexLabel(){if(!codexStatus)return '未接入 · 状态未知';if(codexStatus.status==='configured')return '已连接 · 中转执行环境 · '+(codexStatus.model||'');if(codexStatus.status==='not_configured')return '未接入 · '+(codexStatus.detail||'未配置');return '未连接 · '+(codexStatus.detail||'')}
function codexPanel(){const s=panel('Codex · 执行环境（中转）');if(!codexStatus){s.append(make('p','Codex 状态读取失败','muted'));return s}add(s,make('p',codexLabel(),'muted'));if(codexStatus.status!=='configured'){s.append(make('p','Codex 走中转执行环境，密钥只在服务器后端。模型 openai/gpt-5.3-codex，沙箱只允许 read-only / workspace-write。','muted'));return s}if(!selected){s.append(make('p','先创建或选择项目','muted'));return s}add(s,make('p','工作目录限定在部署根目录内的项目工作区，禁止 /root/one-os、3 号、4 号等受保护路径。执行结果需走审核流程验收，不直接算作任务完成。','muted'));s.append(button('运行 Codex',()=>modal('运行 Codex',[{name:'prompt',label:'执行指令',long:true,max:8000},{name:'sandbox',label:'沙箱',options:[['workspace-write','workspace-write（可在工作区内改文件）'],['read-only','read-only（只读）']]},{name:'workdir',label:'工作目录（留空用项目默认工作区）',required:false,max:500}],async d=>{const r=await api('/codex/run',{project_id:selected,prompt:d.prompt,sandbox:d.sandbox,workdir:d.workdir||''});codexLastRun=r;toast('Codex 执行完成：exit '+r.exit_code)})));if(codexLastRun){const r=codexLastRun;add(s,make('p','最近执行：exit '+r.exit_code+' · 用时 '+((r.elapsed_s==null)?'?':r.elapsed_s)+' 秒 · 改动 '+(r.changed_files||[]).length+' 个文件','muted'),make('p',(r.text||'(无文本输出)')+'\n\n改动：'+(r.changed_files||[]).join(', ')+'\nToken：'+JSON.stringify(r.usage||{}),'pre'))}return s}
function mafLabel(){if(!mafStatus)return '未接入 · 状态未知';if(mafStatus.status==='configured')return '已接入 · agent-framework '+(mafStatus.package||'')+' · Chat Completions';return '未接入 · '+(mafStatus.detail||'')}
function n8nDetailBox(w){const d=make('details');d.append(make('summary','查看节点与触发器'));const pre=make('p','加载中…','pre');d.append(pre);d.addEventListener('toggle',async()=>{if(!d.open||pre.dataset.done)return;pre.dataset.done='1';try{const r=await api(`/n8n/workflows/${w.id}?project_id=${selected}`);const wf=r.workflow;pre.textContent=(wf.nodes||[]).map(n=>`${n.name} · ${n.type}`).join('\n')+'\nWebhook：'+(r.webhook?('/webhook/'+r.webhook.path+' · '+r.webhook.method):'无（直接执行未接入）')}catch(e){pre.textContent='读取失败：'+e.message}});return d}
function n8nExecBox(w){const d=make('details');d.append(make('summary','查看执行记录'));const box=make('div');d.append(box);d.addEventListener('toggle',async()=>{if(!d.open||box.dataset.done)return;box.dataset.done='1';try{const r=await api(`/n8n/workflows/${w.id}/executions?project_id=${selected}&limit=10`);if(!r.executions.length){box.append(make('p','暂无执行记录','muted'));return}for(const e of r.executions){const x=make('div',undefined,'row');add(x,make('span',`#${e.id} · ${e.status} · ${e.startedAt||''} → ${e.stoppedAt||''}`));if(e.status==='error')x.append(button('重试',async()=>{try{await api(`/n8n/executions/${e.id}/retry`,{project_id:selected});toast('已重试');await load()}catch(err){toast(err.message)}}));box.append(x)}}catch(err){box.append(make('p','读取失败：'+err.message,'muted'))}});return d}
function n8nTrigger(w){const tasks=(detail&&detail.tasks)||[];modal('触发工作流 · '+w.name,[{name:'task_id',label:'关联任务（可选，触发记录进任务历史）',required:false,options:[['','不关联任务'],...tasks.map(t=>[String(t.id),'#'+t.id+' '+t.title])]},{name:'payload',label:'Webhook 数据（JSON，可留空）',long:true,required:false},{name:'risk',label:'风险等级（高风险需用户确认后才执行）',options:[['normal','普通'],['low','低'],['high','高风险']]}],async d=>{let payload=null;if(d.payload&&d.payload.trim()){try{payload=JSON.parse(d.payload)}catch{throw Error('Payload 不是有效 JSON')}}const key='manual-'+(crypto.randomUUID?crypto.randomUUID():'m'+Date.now()+Math.random().toString(36).slice(2,8));const body={project_id:selected,payload,idempotency_key:key,risk:d.risk};if(d.task_id)body.task_id=parseInt(d.task_id,10);const r=await api(`/n8n/workflows/${w.id}/trigger`,body);if(r.needs_confirm){toast('高风险操作已登记，待用户确认：'+r.run_no);return}if(r.duplicate){toast('已在执行：'+r.run_no+'（'+(r.status||'')+'），不重复触发');return}if(r.accepted){toast('已触发，执行中：'+r.run_no+'，请在执行区查看');return}toast('触发完成 · 执行 '+r.run_no+' · 状态 '+r.status)})}
function n8nPanel(){const s=panel('n8n · 自动化执行中心');if(!n8nStatus){s.append(make('p','n8n 状态读取失败','muted'));return s}add(s,make('p',n8nLabel(),'muted'));if(!selected){s.append(make('p','先创建或选择项目','muted'));return s}
s.append(emergencyStopControl(selected));
const runs=(autoRunsData&&autoRunsData.runs)||[];add(s,make('p','自动化执行（门禁在前） · 当前项目 '+runs.length+' 条','muted'));s.append(button('＋ 新建门禁工作流',()=>modal('新建门禁优先工作流',[{name:'name',label:'工作流名称',max:180},{name:'trigger',label:'触发方式',options:[['webhook','Webhook 触发（可从 ONE-OS 按需触发）'],['schedule','定时触发（每小时）']]}],async d=>{await api('/automation/gated-workflows',{project_id:selected,...d});await load()})));s.append(button('凭证审计',async()=>{const r=await api('/automation/credentials-audit').catch(e=>{toast(e.message);return null});if(!r)return;const bad=r.suspicious||[];toast('n8n 凭证 '+r.credentials.length+' 个 · 疑似模型密钥 '+bad.length+' 个'+(bad.length?('：'+bad.map(x=>x.name).join('、')):''))}));for(const r of runs.slice(0,8)){const x=make('div',undefined,'task');add(x,make('b',r.run_no+' · '+r.workflow_id),make('p',r.status+' · 幂等键 '+r.idempotency_key+(r.evidence?' · '+r.evidence:''),'muted'));const a=make('div',undefined,'row');if(r.status==='pending'||r.status==='running')a.append(button('取消',async()=>{await api('/automation/runs/'+r.run_no+'/cancel',{});await load()}));if(r.status==='failed'||r.status==='error')a.append(button('重试',async()=>{try{await api('/automation/runs/'+r.run_no+'/retry',{});toast('已重试')}catch(e){toast(e.message)}await load()}));if(r.status==='awaiting_confirm')a.append(button('确认执行',async()=>{try{await api('/automation/runs/'+r.run_no+'/confirm',{});toast('已确认放行')}catch(e){toast(e.message)}await load()}));add(x,a);s.append(x)}
if(n8nStatus.status!=='connected'){s.append(make('p','API Key 仅保存在服务器后端。创建位置：n8n 界面 → 设置 → n8n API → 创建密钥。','muted'));return s}
const list=(n8nData&&n8nData.workflows)||[];add(s,make('p','当前项目工作流 '+list.length+' 个 · 一个工作流只属于一个项目','muted'));s.append(button('＋ 新建工作流',()=>modal('新建 n8n 工作流',[{name:'name',label:'工作流名称',max:180},{name:'starter',label:'触发方式',options:[['webhook','Webhook 触发（可从 ONE-OS 直接执行）'],['schedule','定时触发（每小时，n8n 内自动运行）'],['manual','手动触发（仅 n8n 内运行）']]}],async d=>{await api('/n8n/workflows',{project_id:selected,...d});await load()})));s.append(button('关联已有工作流',async()=>{const all=await api('/n8n/workflows/all').catch(e=>{toast(e.message);return null});if(!all)return;const free=all.workflows.filter(w=>!w.linked_project_id);if(!free.length)return toast('没有可关联的工作流（全部已关联到项目）');modal('关联已有工作流',[{name:'wid',label:'工作流',options:free.map(w=>[String(w.id),w.name+' · '+(w.active?'已启用':'未启用')])}],async d=>{await api(`/n8n/workflows/${d.wid}/link`,{project_id:selected});await load()})}));for(const w of list){const x=make('div',undefined,'task');add(x,make('b',w.name),make('p',`#${w.id} · ${w.active?'已启用':'未启用'} · 节点 ${w.nodes} 个`+(w.webhook?` · Webhook：/webhook/${w.webhook.path}`:' · 无 Webhook 触发器（直接执行未接入）')+(w.error?` · 读取失败：${w.error}`:''),'muted'));const a=make('div',undefined,'row');if(w.active)a.append(button('停用',async()=>{await api(`/n8n/workflows/${w.id}/deactivate`,{project_id:selected});await load()}));else a.append(button('启用',async()=>{await api(`/n8n/workflows/${w.id}/activate`,{project_id:selected});await load()}));if(w.webhook)a.append(button('触发执行',()=>n8nTrigger(w)));else a.append(button('触发执行',()=>toast('该工作流没有 Webhook 触发器，无法从 ONE-OS 直接执行（n8n 公共 API 2.8.4 没有直接运行接口）')));a.append(button('保存为模板',()=>modal('保存为工作流模板',[{name:'name',label:'模板名称',max:180},{name:'description',label:'模板说明',long:true,max:2000}],async d=>{await api('/n8n/templates',{...d,source_workflow_id:String(w.id),project_id:selected});await load()})));a.append(button('删除',()=>modal('删除工作流',[{name:'confirm',label:'输入 DELETE 确认删除（n8n 中的工作流将被删除）'}],async d=>{if(d.confirm!=='DELETE')throw Error('请输入 DELETE 确认');await api(`/n8n/workflows/${w.id}?project_id=${selected}`,undefined,'DELETE');await load()})));a.append(button('取消关联',async()=>{await api(`/n8n/workflows/${w.id}/unlink`,{project_id:selected});await load()}));add(x,a,n8nDetailBox(w),n8nExecBox(w));s.append(x)}const tpls=(n8nTemplates&&n8nTemplates.templates)||[];add(s,make('p','已验证工作流模板（可跨项目复用）','muted'));if(!tpls.length)s.append(make('p','暂无模板','muted'));for(const t of tpls){const x=make('div',undefined,'task');add(x,make('b',t.name+(t.verified?' · 已验证':' · 待验证')),make('p',t.description||'','muted'));const a=make('div',undefined,'row');if(!t.verified)a.append(button('标记已验证',async()=>{try{await api(`/n8n/templates/${t.id}/verify`,{});await load()}catch(e){toast(e.message)}}));else a.append(button('从模板创建',()=>modal('从模板创建工作流',[{name:'name',label:'新工作流名称',max:180}],async d=>{await api(`/n8n/templates/${t.id}/use`,{project_id:selected,...d});await load()})));add(x,a);s.append(x)}const evs=(n8nEvents&&n8nEvents.events)||[];const fails=evs.filter(e=>e.kind==='trigger_failed');if(fails.length){add(s,make('p','失败通知','muted'));for(const f of fails)s.append(make('p',`${f.created} · ${f.detail}`,'pre'))}return s}
function evolutionPanel(){
  const s=panel('进化引擎 E01–E08 · 只读分析默认可用；修复 / 沙箱 / 版本记录需启用开关');
  const list=(evoData&&evoData.engines)||[];
  if(!list.length)return add(s,make('p','进化引擎状态读取失败','muted'));
  for(const e of list){
    const row=make('div',undefined,'row');
    add(row,make('b',e.id+' · '+e.name),make('span',e.enabled?'已启用':'未启用 · 只读',e.enabled?'':'muted'));
    row.append(button(e.enabled?'停用':'启用',async()=>{try{await api('/evolution/engines/'+e.id+'/toggle',{enabled:!e.enabled})}catch(err){toast(err.message)}await load()}));
    row.append(button('运行 / 查看',async()=>{evoLastResult='运行中…';render();try{evoLastResult=await evoRun(e.id)}catch(err){evoLastResult='失败：'+err.message}await load()}));
    if(e.latest)add(row,make('small',e.latest,'muted'));
    s.append(row,make('p',e.desc,'muted'));
  }
  if(evoLastResult!==null&&evoLastResult!==undefined){const _p=make('pre',typeof evoLastResult==='string'?evoLastResult:JSON.stringify(evoLastResult,null,2));_p.style.whiteSpace='pre-wrap';_p.style.wordBreak='break-word';s.append(_p);}
  return s;
}
async function evoRun(id){
  if(id==='E01')return api('/evolution/e01/run',{});
  if(id==='E02')return api('/evolution/e02/failures');
  if(id==='E03')return api('/evolution/e03/run',{});
  if(id==='E04')return api('/evolution/e04/run',{});
  if(id==='E05')return new Promise(res=>{modal('沙箱运行 · pytest',[{name:'code',label:'测试代码（pytest；禁用网络/子进程模块，60 秒超时）',long:true,max:20000}],async d=>{try{res(await api('/evolution/e05/sandbox',{kind:'pytest',code:d.code}))}catch(err){res('失败：'+err.message)}})});
  if(id==='E06')return api('/evolution/e06/run',{});
  if(id==='E07')return new Promise(res=>{modal('独立验收',[{name:'task_id',label:'任务 ID',type:'number'}],async d=>{try{res(await api('/evolution/e07/accept',{project_id:selected,task_id:parseInt(d.task_id,10)}))}catch(err){res('失败：'+err.message)}})});
  if(id==='E08')return new Promise(res=>{modal('记录版本（只记成功的部署运行）',[{name:'version',label:'版本号（如 v20）'},{name:'target_id',label:'部署目标 ID',type:'number'},{name:'deploy_run_id',label:'部署运行 ID（须成功）',type:'number'},{name:'note',label:'说明',long:true,required:false}],async d=>{try{res(await api('/evolution/e08/record',{project_id:selected,version:d.version,target_id:parseInt(d.target_id,10),deploy_run_id:parseInt(d.deploy_run_id,10),note:d.note||''}))}catch(err){res('失败：'+err.message)}})});
  return '未知引擎';
}
function resources(){const s=panel('资源中心 · 接入状态');for(const [n,d] of [['AI 模型网关',overview.integration.ai==='enabled'?'已配置 · 经融合总机单次调用':'未连接 · 不产生模型费用'],['融合总机',overview.integration.switchboard==='fused'?'已接入 · switchboard_fused.call_model（单次调用，独立预算）':'未接入'],['Microsoft Agent Framework',mafLabel()],['Codex 执行环境',codexLabel()],['n8n',n8nLabel()],['SQLite 数据库','已连接'],['文件上传','已支持项目私有文件 · 单文件2 MiB'],['自动部署','已上线 · 部署中心']])add(s,make('div',n+' — '+d,'task'));return s}
function charts(st){const s=panel('数据总览 · 实时统计');const by=st.tasks_by_status||{};const tot=Object.values(by).reduce((a,b)=>a+b,0);add(s,make('p',`项目 ${st.projects} 个 · 任务 ${tot} 个`,'muted'));for(const k of ['pending','ready','running','review','done','escalated']){const n=by[k]||0,r=make('div',undefined,'row'),pr=progress(n,tot);pr.style.flex='1';add(r,make('span',status[k]),pr,make('b',String(n)));s.append(r)}const b=st.budget||{};if(b.total){add(s,make('p',`预算已用 ${b.used} / ${b.total} Token`,'muted'));const pr=progress(b.used,b.total);pr.style.flex='1';const r=make('div',undefined,'row');add(r,make('span','预算'),pr,make('b',Math.round(b.used/b.total*100)+'%'));s.append(r)}return s}
function costs(){const s=panel('成本统计 · Token 用量（仅 Token，不含金额）');const c=costsData;if(!c)return add(s,make('p','暂无调用记录','muted'));const t=c.total;add(s,make('p',`调用 ${t.calls} 次 · Prompt ${t.prompt_tokens} · Completion ${t.completion_tokens} · 合计 ${t.prompt_tokens+t.completion_tokens} Token`,'muted'));const sec=(title,obj)=>{add(s,make('p',title,'muted'));const ks=Object.keys(obj);if(!ks.length){s.append(make('p','暂无数据','muted'));return}for(const k of ks){const v=obj[k],r=make('div',undefined,'row');add(r,make('span',k),make('b',`${v.calls} 次 · ${v.prompt_tokens+v.completion_tokens} Token`));s.append(r)}};sec('按模型',c.by_model);sec('按天',c.by_day);sec('按项目',c.by_project);return s}
function deployKindName(k){return {static:'静态网站',python:'Python 服务',n8n_workflow:'n8n 工作流',self:'ONE-OS 自身'}[k]||k}
function deployStatusName(s){return {created:'已创建',running:'部署中',awaiting_authorization:'等待授权',awaiting_verification:'等待重启验证',success:'成功',failed:'失败',rolled_back:'已回滚'}[s]||s}
function deployPublicUrl(port){const base=deploysData&&deploysData.public_base;return base?base+'/deploy/'+port+'/':null}
function deployPublicUrlFromLocal(url){if(!url)return url;const m=/^http:\/\/127\.0\.0\.1:(\d+)\//.exec(url);if(!m)return url;return deployPublicUrl(m[1])||url}
async function pollRun(rid){for(let i=0;i<90;i++){await new Promise(r=>setTimeout(r,2000));try{const r=await api(`/projects/${selected}/deploys/runs/${rid}`);if(['success','failed','rolled_back'].includes(r.status))break;if(['awaiting_authorization','awaiting_verification'].includes(r.status))break}catch(e){/* 重启期间短暂断开，重试 */}}await load()}
function runStepsBox(run){const d=make('details');d.append(make('summary','查看 9 步记录与证据'));const box=make('div');d.append(box);d.addEventListener('toggle',async()=>{if(!d.open||box.dataset.done)return;box.dataset.done='1';try{const r=await api(`/projects/${selected}/deploys/runs/${run.id}`);const steps=JSON.parse(r.steps_json||'[]');if(!steps.length)box.append(make('p','暂无步骤记录','muted'));for(const s of steps)box.append(make('p',(s.status==='pass'?'✓ ':s.status==='fail'?'✗ ':'… ')+s.name+' — '+s.detail,'pre'));const ev=JSON.parse(r.evidence_json||'{}');if(ev.prod_url)box.append(make('p','生产地址：'+(deployPublicUrl(run.port)||ev.prod_url)+(deployPublicUrl(run.port)?'（本地：'+ev.prod_url+'）':''),'pre'));if(ev.backup_path)box.append(make('p','备份点：'+ev.backup_path,'pre'));if(ev.files&&ev.files.length)box.append(make('p','文件：'+ev.files.join(', '),'pre'))}catch(err){box.append(make('p','读取失败：'+err.message,'muted'))}});return d}
function dispatchPanel(){const s=panel('自动派单 · 一句话组织相关部门');add(s,make('p','输入一句话指令，总机自动建项目、分部门、排员工、执行、三段审核、独立测试、按授权部署并交付。只有技术部有真实执行器（Codex）；没有执行器的部门任务会诚实标“待人工”，不伪造交付物。','muted'));if(projectBudgetData){const b=projectBudgetData;add(s,make('p',`当前项目预算：已用 ${b.used} / 总额 ${b.budget_total} token（剩余 ${b.remaining}）· 成本账本已记 ${b.ledger_used}（无项目归属 ${b.ledger_unknown}）`,'muted'));s.append(button('调整项目预算',()=>modal('调整项目预算 · 当前项目',[{name:'budget_total',label:'预算总额 token（1000~500000，不可低于已用）',type:'number',value:String(b.budget_total)}],async d=>{await api('/projects/'+selected+'/budget',{budget_total:parseInt(d.budget_total,10)});toast('项目预算已更新');await load()})))}const row=make('div',undefined,'row'),ins=make('input');ins.placeholder='一句话指令，例如：做一个团队值班表静态页';ins.maxLength=500;const bud=make('input');bud.type='number';bud.value='150000';bud.title='预算上限 token（默认 150000，超了停下）';const chk=make('input');chk.type='checkbox';chk.title='部署自动通过第 7 步';const b=make('button','开始自动派单','primary');add(row,ins,bud,chk,make('span','自动部署'),b);s.append(row);b.onclick=async()=>{if(!ins.value.trim())return toast('先输入一句话指令');b.disabled=true;try{const r=await api('/dispatch',{instruction:ins.value,budget_tokens:parseInt(bud.value||'150000',10),auto_deploy:chk.checked});toast('派单已启动：项目 #'+r.project_id+'（模板 '+r.template+'）');ins.value='';await load()}catch(e){toast(e.message);b.disabled=false}};const runs=(dispatchData&&dispatchData.runs)||[];if(!runs.length)s.append(make('p','暂无派单记录','muted'));for(const r of runs.slice(0,8)){const x=make('div',undefined,'task');add(x,make('b','#'+r.id+' · '+r.instruction),make('p',dispatchStatus[r.status]+' · 模板 '+r.template+' · 已用 '+r.used_tokens+' / 上限 '+r.budget_tokens+' token'+(r.error?' · '+r.error:''),'muted'));if(r.deliver_url){const pub=deployPublicUrlFromLocal(r.deliver_url);const a=make('a',pub);a.href=pub;a.target='_blank';x.append(make('p','交付地址：'),a)}if(resumableDispatchStatuses.includes(r.status))x.append(button('续跑',async()=>{try{await api('/dispatch/runs/'+r.id+'/resume',{});await load()}catch(e){toast(e.message)}}));if(r.status==='running')x.append(button('取消',async()=>{await api('/dispatch/runs/'+r.id+'/cancel',{});await load()}));const d=make('details');d.append(make('summary','查看派单步骤'));const box=make('div');d.append(box);d.addEventListener('toggle',async()=>{if(!d.open||box.dataset.done)return;box.dataset.done='1';try{const rr=await api('/dispatch/runs/'+r.id);if(!rr.steps.length)box.append(make('p','暂无步骤记录','muted'));for(const st of rr.steps)box.append(make('p',(st.status==='ok'?'✓ ':st.status==='error'?'✗ ':'… ')+st.step+' — '+st.detail+(st.tokens?'（'+st.tokens+' token）':''),'pre'))}catch(err){box.append(make('p','读取失败：'+err.message,'muted'))}});x.append(d);s.append(x)}return s}
function deployPanel(){const s=panel('部署中心 · 统一部署');if(!deploysData)return add(s,make('p','部署数据读取失败','muted'));if(!selected)return add(s,make('p','先创建或选择项目','muted'));const lim=deploysData.limits;add(s,make('p',`部署根目录 ${deploysData.deploy_root} · 每服务 CPU ${lim.cpu_quota} / 内存 ${lim.memory_max} · 端口 ${lim.port_range[0]}-${lim.port_range[1]} · 运行器 ${lim.runner==='systemd'?'systemd（服务隔离）':'本地测试进程'} · n8n ${deploysData.n8n_configured?'已连接':'未接入（工作流部署不可用）'}`,'muted'));add(s,make('p','受保护路径禁止覆盖：Room 3 / Room 4 / live store / ONE-OS 代码。普通部署不能覆盖这些路径；ONE-OS 自身部署是例外，只更新 ONE-OS 自己的代码。','muted'));const pol=deploysData.policy||{auto_deploy:false};const polActive=!!(pol.auto_deploy&&!pol.revoked);const polScope=pol.scope&&pol.scope!=='project'?('仅 '+pol.scope):'项目级';const polExp=pol.expires_at?(' · 有效期至 '+pol.expires_at):' · 无过期';add(s,make('p','预授权：'+(polActive?('已开启（'+polScope+polExp+'；新部署自动通过第 7 步，ONE-OS 自身部署也一样；出问题可回滚到上一个版本）'):'未开启（每次部署到第 7 步需手动授权）')+(pol.revoked?' · 已撤销':''),'muted'));s.append(button(polActive?'关闭预授权':'开启预授权',()=>modal(polActive?'关闭部署预授权':'开启部署预授权',[{name:'confirm',label:'输入 YES 确认'}],async d=>{if(d.confirm!=='YES')throw Error('请输入 YES 确认');await api(`/projects/${selected}/deploys/policy`,{auto_deploy:!polActive});await load()})));if(polActive)s.append(button('撤销预授权',()=>modal('撤销部署预授权',[{name:'confirm',label:'输入 YES 确认撤销（撤销后每次部署需手动授权）'}],async d=>{if(d.confirm!=='YES')throw Error('请输入 YES 确认');await api(`/projects/${selected}/deploys/policy/revoke`,{});await load()})));s.append(button('＋ 新建部署目标',()=>{const assets=(detail&&detail.assets)||[];if(!assets.length)return toast('先在资源中心上传资料文件作为部署源（zip 或单个文件）');modal('新建部署目标',[{name:'name',label:'目标名称',max:100},{name:'kind',label:'类型',options:[['static','静态网站（zip 或 .html）'],['python','Python 服务（app.py / main.py，监听 $PORT）'],['n8n_workflow','n8n 工作流（工作流 JSON）'],['self','ONE-OS 自身（zip 内含 src/ 目录，遵循预授权）']]},{name:'source_asset_id',label:'部署源文件',options:assets.map(a=>[String(a.id),a.name])}],async d=>{await api(`/projects/${selected}/deploys`,{kind:d.kind,name:d.name,source_asset_id:Number(d.source_asset_id)});await load()})}));const targets=deploysData.targets||[];if(!targets.length)s.append(make('p','暂无部署目标','muted'));for(const t of targets){const x=make('div',undefined,'task');const runs=(deploysData.runs||[]).filter(r=>r.target_id===t.id);const last=runs[0];add(x,make('b',t.name+' · '+deployKindName(t.kind)),make('p',`端口 ${t.port} · ${t.target_path} · ${deployStatusName(t.status)}`+(last?` · 最近：${last.version} ${deployStatusName(last.status)}`:''),'muted'));if(last&&last.evidence_json){try{const ev=JSON.parse(last.evidence_json);if(ev.prod_url){const pub=deployPublicUrl(t.port);const a=make('a',pub||ev.prod_url);a.href=pub||ev.prod_url;a.target='_blank';x.append(make('p','交付地址：'),a)}}catch(e){}}const a=make('div',undefined,'row');a.append(button('部署',async()=>{const r=await api(`/projects/${selected}/deploys/${t.id}/run`,{});toast('部署已开始：'+r.version);pollRun(r.run_id)}));if(last)a.append(button('查看记录',()=>{const d=make('details');d.open=true;d.append(runStepsBox(last));x.append(d)}));add(x,a);s.append(x)}const runs=(deploysData.runs||[]).slice(0,8);if(runs.length){add(s,make('p','最近部署记录','muted'));for(const r of runs){const x=make('div',undefined,'task');const t=targets.find(z=>z.id===r.target_id);add(x,make('b',(t?t.name:'目标 '+r.target_id)+' · '+r.version),make('p',deployStatusName(r.status)+' · '+r.created+(r.finished?' → '+r.finished:''),'muted'));const a=make('div',undefined,'row');if(r.status==='awaiting_authorization')a.append(button('手动授权并继续部署',async()=>{await api(`/projects/${selected}/deploys/runs/${r.id}/authorize`,{});pollRun(r.id)}));if(['success','failed'].includes(r.status)){try{const ev=JSON.parse(r.evidence_json||'{}');if(ev.backup_path)a.append(button('回滚到备份点',()=>{const bp=ev.backup_path;modal('回滚到备份点 · '+r.version+'（备份点 '+bp+'）',[{name:'confirm',label:'输入 YES 确认回滚（当前线上代码将被备份点覆盖并重启服务）'}],async d=>{if(d.confirm!=='YES')throw Error('请输入 YES 确认');const n=await api(`/projects/${selected}/deploys/runs/${r.id}/rollback`,{});toast(n.note)})}))}catch(e){}}add(x,a,runStepsBox(r));s.append(x)}}return s}
function renderIntegration(integration){
  const ai=integration.ai==='enabled'?'已配置（单次调用）':'未连接';
  const n8n={connected:'已连接',not_configured:'未接入',error:'未连接'}[integration.n8n]||'未接入';
  $('integration').textContent=`AI：${ai} / n8n：${n8n}`;
}

function projectButtons(projects){
  return projects.map(p=>{
    const b=button('',()=>choose(p.id),'proj '+(p.id===selected?'selected':''));
    return add(b,make('b',p.name),progress(p.done,p.total),make('small',`${p.done}/${p.total} 已验收`));
  });
}

function renderProjectSidebar(projects){
  $('count').textContent=`(${projects.length})`;
  $('projects').replaceChildren(...projectButtons(projects));
}

function renderRight(projectDetail,loading){
  const k=panel('项目协同与经验机制');
  add(k,make('p','项目任务、对话与私有经验隔离。'),make('p','共享经验须由用户明确录入，再按项目引用。','muted'));
  const q=panel('当前任务概况');
  if(loading){
    q.append(loading);
  }else{
    for(const st of ['running','review','done','escalated','blocked']){
      const count=projectDetail?.tasks.filter(task=>task.status===st).length||0;
      add(q,add(make('div',undefined,'row'),make('span',status[st]),make('b',count,st)));
    }
  }
  const ev=panel('执行时间线');
  for(const e of projectDetail?.events||[]){
    const row=make('div',undefined,'event');
    add(ev,add(row,make('small',e.created+' UTC'),make('div',e.body)));
  }
  $('right').replaceChildren(k,q,ev);
}

const dashboardBlocks={
  hero: {title:'中央总机 · 部门状态', draw:hero},
  projects: {title:'项目状态 · 点击切换项目', draw:homeProjects},
  stats: {title:'数据总览 · 实时统计', draw:charts},
  chat: {title:'与 ONE OS 对话'},
};
let dashboard=null, dashboardTimer=null;

function dashboardBlock(status,node){
  return {node,status,data:null,snapshot:null,latest:0};
}

function mountDashboard(){
  ++sequence;
  const panels={};
  for(const [name,{title}] of Object.entries(dashboardBlocks)){
    const status=make('p','正在读取…','muted');
    panels[name]=dashboardBlock(status,add(panel(title),status));
  }
  $('main').replaceChildren(...Object.values(panels).map(block=>block.node));
  $('projects').replaceChildren(make('p','正在读取…','muted'));
  $('count').textContent='';
  $('integration').textContent='正在读取接入状态';
  panels.integration=dashboardBlock($('integration'));
  panels.detail=dashboardBlock(make('p','正在读取…','muted'));
  renderRight(null,panels.detail.status);
  dashboard={panels, request:0, revision:0, selection:0, projectRequest:0};
}

function replaceDashboardPanel(block,node){
  block.node.replaceWith(node);
  block.node=node;
}

function selectProject(id, explicit=true){
  if(selected===id)return;
  selected=id;
  detail=null;
  if(!dashboard)return;
  if(explicit)dashboard.selection++;
  const {chat:conversation,projects,detail:projectDetail}=dashboard.panels;
  if(conversation.data){
    replaceDashboardPanel(conversation,chat([]));
    conversation.data=null;
    conversation.snapshot=null;
  }
  if(projectDetail.data){
    projectDetail.data=null;
    projectDetail.snapshot=null;
    projectDetail.status=make('p','正在读取…','muted');
    renderRight(null,projectDetail.status);
  }
  if(projects.data){
    replaceDashboardPanel(projects,homeProjects(projects.data));
    renderProjectSidebar(projects.data.projects);
  }
}

function updateDashboardPanel(home,name,data){
  const block=home.panels[name], snapshot=JSON.stringify(data);
  if(snapshot===block.snapshot)return;
  if(name==='chat'){
    if(block.status){
      replaceDashboardPanel(block,chat(data.messages));
    }else{
      renderChatLog(block.node.querySelector('.chatlog'),data.messages);
    }
  }else if(name==='integration'){
    renderIntegration(data);
  }else if(name==='detail'){
    renderRight(data);
  }else{
    const node=dashboardBlocks[name].draw(data);
    if(name==='hero'){
      const expanded=new Set([...block.node.querySelectorAll('details')].filter(d=>d.open).map(d=>d.dataset.dept));
      for(const det of node.querySelectorAll('details'))det.open=expanded.has(det.dataset.dept);
    }
    replaceDashboardPanel(block,node);
    if(name==='projects')renderProjectSidebar(data.projects);
  }
  block.status=null;
  block.snapshot=snapshot;
  block.data=data;
}

function refreshDashboard(notify=false){
  const home=dashboard, revision=home.revision, selection=home.selection;
  const ticket=++home.request;
  const projectQuery=selected==null?'':'?project_id='+selected;
  let warned=false;
  refreshEmergencyStop();
  Object.entries(home.panels).forEach(async ([name,block])=>{
    const projectScoped=name==='chat'||name==='detail';
    // A slow response may finish after another poll or a project switch.
    const current=()=>dashboard===home && home.revision===revision &&
      ticket>block.latest && (!projectScoped||home.selection===selection);
    try{
      const data=await api('/dashboard/'+name+(projectScoped?projectQuery:''));
      if(!current())return;
      if(!data)throw Error('服务未返回数据');
      if(projectScoped){
        // Chat and detail can both resolve the default project. A late response
        // for a different project must not undo a more recent resolution.
        if(data.project_id!==selected && ticket<=home.projectRequest)return;
        selectProject(data.project_id,false);
        home.projectRequest=Math.max(ticket,home.projectRequest);
      }
      updateDashboardPanel(home,name,data);
      block.latest=ticket;
    }catch(error){
      if(!current())return;
      if(block.status)block.status.textContent='读取失败，稍后重试';
      if(notify&&!warned){
        warned=true;
        toast(error.message);
      }
    }
  });
}

function scheduleDashboardRefresh(){
  if(dashboardTimer!=null)return;
  dashboardTimer=setTimeout(()=>{
    dashboardTimer=null;
    scheduleDashboardRefresh();
    refreshDashboard();
  },30000);
}

function stopDashboardRefresh(){
  if(dashboardTimer!=null)clearTimeout(dashboardTimer);
  dashboardTimer=null;
  if(dashboard)dashboard.revision++;
}

function navigate(name){
  if(view===name)return;
  const leavingDashboard=view==='总览';
  view=name;
  window.scrollTo(0,0);
  if(leavingDashboard){
    stopDashboardRefresh();
    dashboard=null;
    overview=null;
    detail=null;
    $('main').replaceChildren(make('p','正在读取…','muted'));
    render();
    return load();
  }
  if(name==='总览')return load();
  if(name==='系统迭代')return refreshIterations();
  render();
}

window.onpagehide=stopDashboardRefresh;
window.onpageshow=event=>{
  if(event.persisted&&view==='总览'&&dashboardTimer==null)load();
};

function render(){
  document.body.classList.toggle('home-b8',view==='总览');
  $('nav').replaceChildren(...pages.map(name=>button(name,()=>navigate(name),view===name?'active':'')));
  if(view==='总览'){
    if(!dashboard)mountDashboard();
    return;
  }
  if(!overview)return;
  renderIntegration(overview.integration);
  renderProjectSidebar(overview.projects);
  const m=$('main');m.replaceChildren();if(view==='项目中心'){const p=panel('全部项目');p.append(button('＋ 新建项目',newProject,'primary'));for(const x of overview.projects)p.append(button(`${x.name} · ${x.done}/${x.total}`,()=>choose(x.id)));add(m,p,dispatchPanel(),deployPanel(),chat())}else if(view==='任务调度')m.append(taskList(),switchboardPanel(),pendingPanel());else if(view==='组织管理')m.append(org(),recruitPanel(),perfPanel());else if(view==='知识经验')m.append(knowledgeList());else if(view==='资源中心')add(m,resources(),n8nPanel(),codexPanel(),assetList(),costs());else if(view==='系统迭代')m.append(iterations());else m.append(settings());
  renderRight(detail);
}
$('new').onclick=newProject;$('upload').onclick=upload;$('newknowledge').onclick=newKnowledge;$('refresh').onclick=load;$('cancel').onclick=()=>$('dialog').close();$('token').onclick=()=>modal('访问设置',[{name:'token',label:'访问令牌（本地未设置可留空）',type:'password',required:false}],async d=>{token=d.token;sessionStorage.setItem('one-token',token)});load();
