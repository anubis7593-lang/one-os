'use strict';
const $=id=>document.getElementById(id), make=(tag,txt,cls)=>{const e=document.createElement(tag);if(txt!==undefined)e.textContent=String(txt);if(cls)e.className=cls;return e};
const add=(parent,...nodes)=>{for(const n of nodes)parent.append(n);return parent};
const button=(txt,fn,cls)=>{const b=make('button',txt,cls);b.type='button';b.addEventListener('click',fn);return b};
const panel=(title)=>add(make('section'),make('h3',title));
const status={pending:'待命',ready:'待领取',running:'工作中',review:'待审核',done:'已验收',escalated:'待上级处理',blocked:'待人工',archived:'已归档'};
const taskStatusLabel=state=>Object.hasOwn(status,state)?status[state]:'其他状态（'+state+'）';
const taskStateKeys=states=>[...new Set([...Object.keys(status),...states])];
const dispatchStatus={running:'运行中',done:'已完成',done_partial:'已交付（部分待人工）',failed:'失败',stopped_budget:'预算停止',waiting_user:'等用户确认',cancelled:'已取消',interrupted:'已中断',stopped:'已紧急停止'};
const resumableDispatchStatuses=['failed','stopped_budget','interrupted'];
let overview=null, detail=null, selected=null, view='总览', costsData=null, modelsList=null, n8nStatus=null, codexStatus=null, codexLastRun=null, mafStatus=null, n8nData=null, n8nTemplates=null, n8nEvents=null, perfData=null, swData=null, deploysData=null, recruitData=null, hierData=null, dispatchData=null, occupancyData=null, projectBudgetData=null, evoData=null, evoLastResult=null, pendingData=null, autoRunsData=null, estopData=null, iterData=null, iterCategory=null, iterRecords=null, token=sessionStorage.getItem('one-token')||'', sequence=0;const apiBase=new URL('api/',location.href).href.replace(/\/$/,'');
let estopSaving=false, estopRevision=0;
let n8nTemplateRevision=0, n8nTemplateBusy=false, n8nTemplateControl=null;
const pageLinks=[
  ['总览','智能驾驶舱','dashboard'],['协作','智能协作台','workspace'],
  ['项目中心','项目枢纽','projects'],['任务调度','任务中台','tasks'],
  ['组织管理','组织中枢','organization'],['知识经验','知识中枢','knowledge'],
  ['资源中心','资源中台','resources'],['系统设置','系统控制台','console'],
  ['系统迭代','系统运维 · 迭代','ops'],['商品影像','商品影像','rocket']
];
let workspaceMode=false,menuOpen=false;
let accessLocked=false;
const tabLogoutKey='one-tab-signed-out', attachmentUrls=new Set();
function tabSignedOut(){try{return sessionStorage.getItem(tabLogoutKey)==='1';}catch{return false;}}
function signOutTab(){
  if(accessLocked)return;
  try{sessionStorage.setItem(tabLogoutKey,'1');}
  catch{
    lockAccess(true,'local');
    return;
  }
  lockAccess(true,'manual');
}
function ensureAccess(){if(accessLocked)throw Error('访问已锁定，请重新设置令牌。')}
function lockAccess(forget=true,reason='invalid'){
  if(accessLocked)return;
  accessLocked=true;
  if(forget){try{sessionStorage.removeItem('one-token')}catch{}}
  token='';
  ++sequence;++estopRevision;
  stopDashboardRefresh();stopProjectRefresh();setTaskSync('locked');
  dashboard?.trend?.observer?.disconnect();
  dashboard=overview=detail=selected=estopData=activeChat=null;
  costsData=modelsList=n8nStatus=codexStatus=codexLastRun=mafStatus=n8nData=n8nTemplates=n8nEvents=null;
  n8nTemplateControl=perfData=swData=deploysData=recruitData=hierData=dispatchData=null;
  occupancyData=projectBudgetData=evoData=evoLastResult=pendingData=autoRunsData=iterData=iterCategory=iterRecords=null;
  for(const url of attachmentUrls)URL.revokeObjectURL(url);
  attachmentUrls.clear();
  chatDrafts.clear();
  projectFilters.phase='全部';projectFilters.query='';taskFilters=null;
  resetShell();
  closeProductClip?.();closeProductClip=null;
  for(const id of ['projects','right','nav','fields','formerror','count','toast']){$(id).replaceChildren();$(id).textContent='';}
  for(const id of ['new','upload','newknowledge','refresh'])$(id).disabled=true;
  if($('dialog').open)$('dialog').close();
  $('dialogtitle').textContent='';$('form').onsubmit=null;
  $('integration').textContent='访问已锁定';
  const message=reason==='manual'?'已退出此窗口，项目和未发送内容已清除。此操作不会退出其它窗口或撤销服务器令牌。':
    reason==='local'?'此页面已锁定。浏览器不允许保存退出状态，请关闭此窗口，不要刷新。':
    '访问令牌无效或已过期。原项目和待发内容已从此页面清除。';
  $('main').replaceChildren(add(panel('访问已锁定'),
    make('p',message),
    button('重新设置令牌',()=>$('token').click())));
}
async function sessionFetch(url,options){
  ensureAccess();
  const response=await fetch(url,options);
  ensureAccess();
  if(response.status===401){lockAccess();ensureAccess();}
  return response;
}
async function api(path,body,method,signal){
  const opts={headers:{'X-One-Token':token,'Content-Type':'application/json'},cache:'no-store',signal};
  if(body!==undefined){opts.method=method||'POST';opts.body=JSON.stringify(body)}else if(method){opts.method=method}
  if(method==='POST'&&/\/social\/drafts\/\d+\/manual-post$/.test(path))opts.redirect='error';
  const r=await sessionFetch(apiBase+path,opts);
  let d;
  try{d=await r.json()}catch{throw Error('服务返回非JSON：'+r.status)}
  ensureAccess();
  if(!r.ok)throw Error(typeof d.detail==='string'?d.detail:JSON.stringify(d.detail||r.status));
  return d;
}
async function readDraftMedia(path,version,signal){
  const r=await sessionFetch(apiBase+path,{headers:{'X-One-Token':token,'X-One-Draft-Version':version},cache:'no-store',signal,redirect:'error'});
  if(!r.ok){
    const error=await r.json().catch(()=>null);
    throw Error(typeof error?.detail==='string'?error.detail:'素材下载失败');
  }
  const n=Number(r.headers.get('Content-Length'));
  const header=/^attachment; filename\*=UTF-8''([^;]+)$/.exec(r.headers.get('Content-Disposition')||'');
  const name=header?decodeURIComponent(header[1]):'';
  if(r.headers.get('Content-Type')!=='application/octet-stream'||!Number.isSafeInteger(n)||n<=0||n>20*1024*1024||
    !name||name.length>255||/[\x00-\x1f\x7f/\\]/.test(name)||name==='.'||name==='..')throw Error('素材下载响应无效');
  const blob=await r.blob();ensureAccess();
  if(blob.size!==n)throw Error('素材下载不完整');
  return {name,blob};
}
function toast(t){if(accessLocked)return;$('toast').textContent=t;$('toast').style.display='block';setTimeout(()=>$('toast').style.display='none',4000)}
function progress(n,total){const x=make('div',undefined,'bar'),i=make('i');i.style.width=(total?Math.round(n/total*100):0)+'%';return add(x,i)}
function modal(title,fields,submit){if(accessLocked&&title!=='访问设置')return;$('dialogtitle').textContent=title;$('fields').replaceChildren();$('formerror').textContent='';for(const f of fields){const l=make('label'),el=make(f.options?'select':f.long?'textarea':'input');el.name=f.name;el.required=f.required!==false;if(f.options){for(const [v,t] of f.options){const o=make('option',t);o.value=v;el.append(o)}}else{if(el.tagName==='INPUT')el.type=f.type||'text';el.value=f.value||'';el.maxLength=f.max||12000}add(l,make('span',f.label),el);$('fields').append(l)}$('form').onsubmit=async e=>{e.preventDefault();const b=$('form').querySelector('button[type=submit]');b.disabled=true;try{await submit(Object.fromEntries(new FormData(e.currentTarget)));$('dialog').close();await load()}catch(err){$('formerror').textContent=err.message}finally{b.disabled=false}};$('dialog').showModal()}
async function loadOtherViews(){
  const ticket=++sequence;
  if(view==='系统迭代')resetIterationSelection();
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
    n8nEvents=null;
    if(n8nStatus?.status==='connected'&&p){
      n8nData=await read(`/n8n/workflows?project_id=${p}`);
      const templateRevision=n8nTemplateRevision;
      if(!n8nTemplateBusy){
        const snapshot=await read('/n8n/templates');
        if(!n8nTemplateBusy&&templateRevision===n8nTemplateRevision)n8nTemplates=validN8nTemplates(snapshot);
      }
      n8nEvents=await read(`/n8n/events?project_id=${p}`);
    }else if(!n8nTemplateBusy)n8nTemplates=null;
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
    if(isTaskView()){setTaskSync('synced');scheduleProjectRefresh();}
  }catch(e){
    if(ticket!==sequence||accessLocked)return;
    if(!overview&&isBrowsePage()){
      $('main').replaceChildren(add(panel('项目数据读取失败'),button('重新读取',load)));
    }
    if(isTaskView()){setTaskSync('stale');scheduleProjectRefresh();}
    toast(e.message);
  }
}

function load(){
  if(accessLocked)return;
  if(view==='商品影像')return render();
  if(view!=='总览'){stopProjectRefresh();return loadOtherViews();}
  if(!dashboard)render();
  scheduleDashboardRefresh();
  refreshDashboard(true);
}

function choose(id){
  if(accessLocked)return;
  if(view!=='总览')stopProjectRefresh();
  selectProject(id);
  view='总览';
  return load();
}
function newProject(){modal('新建独立项目',[{name:'template',label:'任务模板',options:(dashboard?.panels.projects.data?.templates||overview?.templates||['建站']).map(t=>[t,t])},{name:'name',label:'项目名称',max:100},{name:'goal',label:'目标 / 交付要求',long:true,max:5000}],async d=>{const p=await api('/projects',d);selectProject(p.id);view='总览'})}
function newKnowledge(){
  if(!selected)return toast('先创建或选择项目');
  const pid=selected;
  modal('录入经验',[
    {name:'title',label:'经验名称',max:150},
    {name:'body',label:'经验内容（不要包含密钥或客户隐私）',long:true,max:20000},
    {name:'scope',label:'可见范围（共享即授权其他项目查看）',options:[['private','仅当前项目'],['shared','公司共享']]}
  ],async data=>{
    if(selected!==pid)throw Error('项目已切换，请核对后重新录入');
    const result=await api(`/projects/${pid}/knowledge`,data);
    if(result?.deduped)throw Error('已有同名经验，未覆盖原文。请更改经验名称后再提交。');
    if(!isCount(result?.id))throw Error('未确认保存结果，请刷新核对');
  });
}
function action(t,a){const p=selected;if(a==='start'){api(`/projects/${p}/tasks/${t.id}`,{action:a}).then(()=>{notifyTaskChange();return load();}).catch(e=>toast(e.message));return}const fields=[{name:'evidence',label:a==='submit'?'成果与自测证据（提交时程序将自动检查）':'成果、验收依据、驳回理由或交接说明',long:true}];if(a==='submit'){const deps=overview.departments[t.dept]||[],opts=[['','— 未参与 —'],...deps[1].map(x=>[x,x]),[deps[0],deps[0]]];fields.push({name:'requirement_by',label:'需求制定者（可选）',options:opts,required:false},{name:'designed_by',label:'方案设计者（可选）',options:opts,required:false},{name:'test_standard_by',label:'测试标准制定者（可选）',options:opts,required:false},{name:'code_modified_by',label:'代码修改者（可选）',options:opts,required:false},{name:'supervisor_by',label:'主管实质参与（可选）',options:opts,required:false},{name:'director_by',label:'总监实质参与（可选）',options:opts,required:false})}modal(({submit:'提交成果',replace:'人工安排替补'})[a],fields,async d=>{await api(`/projects/${p}/tasks/${t.id}`,{action:a,...d});notifyTaskChange();})}
function executeTask(t){modal('执行任务 · Codex',[{name:'prompt',label:'执行指令（留空用任务默认指令）',long:true,required:false},{name:'sandbox',label:'沙箱',options:[['workspace-write','workspace-write（可在工作区内改文件）'],['read-only','read-only（只读）']]}],async d=>{const r=await api(`/projects/${selected}/tasks/${t.id}/execute`,{prompt:d.prompt||'',sandbox:d.sandbox});toast('Codex 执行完成：改动 '+(r.changed_files||[]).length+' 个文件 · Token '+(r.total_tokens==null?'未知':r.total_tokens));await load()})}
function reviewStageName(s){const stages={dept:'部门审核',quality:'独立质量验收',final:'最终授权',escalated:'已升级总监',switchboard:'转中央总机',final_user:'待用户确认'};return Object.hasOwn(stages,s)?stages[s]:s}
function allowedReviewers(t,stage){const deps=overview.departments,dept=t.dept,assignee=t.assignee||deps[dept][1][0];if(stage==='dept')return deps[dept][1].filter(x=>x!==assignee);if(stage==='quality'){const o=dept!=='quality'?'quality':'tech';return [...deps[o][1],deps[o][0]].filter(x=>x!==assignee)}if(stage==='final')return [deps[dept][0]];return []}
async function reviewerSuggestion(t,stage){try{const a=await api(`/projects/${selected}/tasks/${t.id}/assign-reviewer`,{stage,important:false});return a.ok?('总机推荐审核人：'+a.reviewer+'（'+a.reviewer_model_id+'）'):('暂无合格审核人：'+a.reason)}catch(e){return '总机选人失败：'+e.message}}
function reviewPass(t){const stage=t.review_stage||'dept';reviewerSuggestion(t,stage).then(sug=>{const fields=[{name:'reviewer',label:'审核人（'+reviewStageName(stage)+'）',options:allowedReviewers(t,stage).map(x=>[x,x])}];if(stage==='final')fields.push({name:'category',label:'授权类别（仅五类需用户确认）',options:[['normal','常规'],['money','资金增加'],['permission','权限扩大'],['data_delete','重要数据删除'],['safety_rule','核心安全制度修改'],['major_production','未经预授权的重大生产操作']]});fields.push({name:'cross_dept',label:'是否跨部门问题',options:[['no','否'],['yes','是，提交中央总机']]});modal(reviewStageName(stage)+' · 通过 · '+sug,fields,async d=>{await api(`/projects/${selected}/tasks/${t.id}/review`,{stage,reviewer:d.reviewer,verdict:'pass',category:stage==='final'?d.category:undefined,cross_dept:d.cross_dept==='yes'});await load()})})}
function reviewFail(t){const stage=t.review_stage||'dept';const needGuide=(t.stage_fails||0)>=1;reviewerSuggestion(t,stage).then(sug=>{modal(reviewStageName(stage)+' · 驳回 · '+sug,[{name:'reviewer',label:'审核人',options:allowedReviewers(t,stage).map(x=>[x,x])},{name:'problems',label:'具体问题',long:true},{name:'evidence',label:'驳回证据',long:true},{name:'reasons',label:'驳回理由',long:true},{name:'changes',label:'修改要求',long:true},needGuide?{name:'guidance',label:'技术指导（连续失败，主管必须提供）',long:true}:{name:'guidance',label:'技术指导（可选）',long:true,required:false},{name:'cross_dept',label:'是否跨部门问题',options:[['no','否'],['yes','是，提交中央总机']]}],async d=>{await api(`/projects/${selected}/tasks/${t.id}/review`,{stage,reviewer:d.reviewer,verdict:'fail',problems:d.problems,evidence:d.evidence,reasons:d.reasons,changes:d.changes,guidance:d.guidance||'',cross_dept:d.cross_dept==='yes'});await load()})})}
function escalateTask(t,decision){const dir=overview.departments[t.dept][0];const labels={confirm_reject:'总监确认驳回',overturn:'总监推翻错误驳回',guide:'总监亲自指导',reassign:'总监安排其他员工接手',taskforce:'总监组织专项攻坚'};const fields=[];fields.push({name:'cause',label:'总监判因（必填，六选一）',options:[['employee','员工不行'],['supervisor','主管指导不到位'],['tech_plan','技术方案错'],['rules','规则错'],['tools','工具缺'],['resources','资源不够']]});if(decision==='reassign'){const emps=[...overview.departments[t.dept][1],dir,...overview.employees.filter(e=>e.dept===t.dept).map(e=>e.position)];fields.push({name:'new_assignee',label:'接手员工',options:[...new Set(emps)].map(x=>[x,x])});fields.push({name:'note',label:'交接说明',long:true,required:false})}else if(decision==='taskforce'){const b=overview.stats&&overview.stats.budget||{},rem=(b.total||0)-(b.used||0);fields.push({name:'taskforce_budget',label:'攻坚预算（token，剩余 '+rem+'）',type:'number'},{name:'taskforce_members',label:'攻坚成员（岗位名，逗号分隔）',long:true},{name:'note',label:'攻坚说明',long:true})}else{fields.push({name:'note',label:decision==='guide'?'指导内容':'处理说明',long:true})}modal(labels[decision]+' · '+dir,fields,async d=>{const body={decision,note:d.note||'',new_assignee:d.new_assignee,cause:d.cause};if(decision==='taskforce'){body.taskforce_budget=parseInt(d.taskforce_budget||'0',10);body.taskforce_members=(d.taskforce_members||'').split(/[,，、\n]+/).map(x=>x.trim()).filter(Boolean)}await api(`/projects/${selected}/tasks/${t.id}/escalate`,body);await load()})}
function reviewHistoryBox(t){const d=make('details');d.append(make('summary','查看审核记录、程序检查与升级详情'));const box=make('div');d.append(box);d.addEventListener('toggle',async()=>{if(!d.open||box.dataset.done)return;box.dataset.done='1';try{const r=await api(`/projects/${selected}/tasks/${t.id}/reviews`);if(r.checks&&r.checks.length){box.append(make('p','程序检查（提交时自动运行）：','muted'));for(const ch of r.checks)box.append(make('p',(ch.pass?'✓ ':'✗ ')+ch.name+' — '+ch.detail,'pre'))}if(!r.reviews.length)box.append(make('p','暂无审核记录','muted'));for(const v of r.reviews)box.append(make('p',`${v.stage} · ${v.verdict} · ${v.reviewer||v.actor_name} · ${v.created}${v.problems?'\n问题：'+v.problems:''}${v.reasons?'\n理由：'+v.reasons:''}${v.guidance?'\n指导：'+v.guidance:''}`,'pre'));try{const cf=await api(`/projects/${selected}/tasks/${t.id}/conflicts`);if(cf.participants&&cf.participants.length){box.append(make('p','成果参与记录（'+cf.version+' · 按模型身份判定独立性）：','muted'));for(const p of cf.participants)box.append(make('p',`${p.label||p.role} · ${p.model_id||'（仅岗位，未绑定模型）'} · ${p.position||''}`,'pre'))}else box.append(make('p','本成果尚无参与记录','muted'));if(cf.review_test)box.append(make('p','自动化测试：'+cf.review_test.status+(cf.review_test.verdict?' · 结论 '+cf.review_test.verdict:'')+' · '+(cf.review_test.last_error||''),'muted'));if(cf.reviewer_capability&&cf.reviewer_capability.length){box.append(make('p','本阶段审核人资格：','muted'));for(const rc of cf.reviewer_capability)box.append(make('p',(rc.capable?'✓ ':'✗ ')+rc.position+'（'+rc.model_id+'）— '+rc.reason,'pre'))}}catch(e2){box.append(make('p','冲突记录读取失败：'+e2.message,'muted'))}for(const e of r.escalations){box.append(make('p',`升级：${e.reason} · ${e.status}${e.director_decision?' · 总监：'+e.director_decision:''}${e.cause?' · 判因：'+({employee:'员工不行',supervisor:'主管指导不到位',tech_plan:'技术方案错',rules:'规则错',tools:'工具缺',resources:'资源不够'}[e.cause]||e.cause):''}`,'pre'));if(e.bundle_json){try{const b=JSON.parse(e.bundle_json);box.append(make('p','升级包（总监可见完整上下文）：','muted'));box.append(make('p','原始需求：'+(b.goal||''),'pre'));if(b.result)box.append(make('p','当前成果：'+b.result,'pre'));if(b.fails&&b.fails.length){box.append(make('p','历次驳回（'+b.fails.length+' 次）：','muted'));for(const f of b.fails)box.append(make('p',`${f.stage||''} · ${f.reviewer||''} · ${f.created||''}\n问题：${f.problems||''}\n证据：${f.evidence||''}\n理由：${f.reasons||''}\n要求：${f.changes||''}${f.guidance?'\n指导：'+f.guidance:''}`,'pre'))}if(b.history&&b.history.length){box.append(make('p','修改记录：','muted'));for(const h of b.history)box.append(make('p',h.action+' · '+h.evidence,'pre'))}}catch(err){box.append(make('p','升级包解析失败','muted'))}}}if(r.taskforces&&r.taskforces.length){box.append(make('p','专项攻坚：','muted'));for(const tf of r.taskforces){let members=[];try{members=JSON.parse(tf.members_json||'[]')}catch(e){}box.append(make('p',`攻坚组 #${tf.id} · ${tf.name} · 预算 ${tf.budget_tokens} token · 成员 ${members.join('、')} · ${tf.status}`,'pre'))}}}catch(err){box.append(make('p','读取失败：'+err.message,'muted'))}});return d}
function switchboardPanel(){
  const items=swData?.items;
  if(!Array.isArray(items))return add(panel('中央总机处理'),make('p','总机事项暂不可用，请刷新重试','muted'));
  const open=items.filter(x=>x.status==='open').length;
  const s=panel('中央总机处理 · '+(items.length===100?'当前 100 条中':'')+'待办 '+open+' 项');
  if(!items.length)return add(s,make('p','暂无待总机处理的事项','muted'));for(const it of items){const d=make('div',undefined,'task');add(d,make('b',`#${it.id} · ${it.kind} · ${it.task_title||''}（${it.project_name||''}）· ${it.status==='open'?'待处理':'已处理'}`),make('p',it.detail,'pre'));if(it.status==='handled'&&it.resolution)add(d,make('p','处理：'+it.resolution+(it.handled_by?'（'+it.handled_by+'）':''),'muted'));if(it.status==='open'){const row=make('div',undefined,'row');if(it.kind==='missing_reviewer'){row.append(button('重新选人',async()=>{try{const r=await api(`/switchboard/items/${it.id}/retry`,{});toast(r.ok?'重新选人成功：'+r.reviewer:'仍缺少合格审核人：'+r.reason)}catch(e){toast(e.message)}await load()}));row.append(button('指派审核人',()=>assignReviewer(it)))}row.append(button('处理',()=>resolveItem(it)));d.append(row)}s.append(d)}return s}
const pendingCat={in_progress:'进行中/排队中',awaiting_decision:'等待决策',dependency:'存在依赖',paused:'明确暂停',unfinished:'未完成技术缺口'};
const pendingSt={open:'待处理',in_progress:'进行中',done:'已完成',cancelled:'已取消',paused:'已暂停'};
function pendingPanel(){const s=panel('待办任务账本 · 总机跟踪');
  const loaded=Array.isArray(pendingData?.tasks);
  const items=loaded?pendingData.tasks:[];
  const open=items.filter(x=>x.status==='open'||x.status==='in_progress').length;
  add(s,make('p',loaded?`共 ${items.length} 项 · 待处理 ${open} 项（完成/取消/暂停后移出待处理）`:'待办账本暂不可用，请刷新重试','muted'));
  s.append(button('＋ 登记待办',()=>modal('登记待办任务',[{name:'title',label:'事项',max:200},{name:'detail',label:'卡点 / 备注',long:true,max:5000},{name:'category',label:'分类',options:Object.entries(pendingCat)}],async d=>{await api('/pending-tasks',{...d});await load()})));for(const it of items){const x=make('div',undefined,'task');add(x,make('b',`#${it.id} · ${it.title}`),make('p',`${pendingCat[it.category]||it.category} · ${pendingSt[it.status]||it.status}`+(it.ref?` · ${it.ref}`:'')+(it.detail?` · ${it.detail}`:''),'muted'));const a=make('div',undefined,'row');if(it.status!=='done')a.append(button('完成',async()=>{await api(`/pending-tasks/${it.id}/status`,{status:'done'});await load()}));if(it.status!=='cancelled')a.append(button('取消',async()=>{await api(`/pending-tasks/${it.id}/status`,{status:'cancelled'});await load()}));if(it.status!=='paused')a.append(button('暂停',async()=>{await api(`/pending-tasks/${it.id}/status`,{status:'paused'});await load()}));if(it.status==='paused'||it.status==='done'||it.status==='cancelled')a.append(button('继续跟踪',async()=>{await api(`/pending-tasks/${it.id}/status`,{status:'in_progress'});await load()}));add(x,a);s.append(x)}return s}
function assignReviewer(it){const t=(detail&&detail.tasks||[]).find(x=>x.id===it.task_id);if(!t)return toast('该事项的任务不在当前项目，无法指派');const stage=it.stage||t.review_stage||'dept';const reviewers=allowedReviewers(t,stage);if(!reviewers.length)return toast('本阶段无可选审核人');modal('指派审核人 · '+t.title,[{name:'reviewer',label:'审核人（'+reviewStageName(stage)+'）',options:reviewers.map(x=>[x,x])},{name:'note',label:'指派说明（可选）',long:true,required:false}],async d=>{await api(`/switchboard/items/${it.id}/assign`,{reviewer:d.reviewer,note:d.note||''});await load()})}
function resolveItem(it){modal('处理待办 · #'+it.id,[{name:'resolution',label:'处理说明',long:true}],async d=>{await api(`/switchboard/items/${it.id}/resolve`,{resolution:d.resolution});await load()})}
function perfPanel(){const s=panel('绩效考核 · 错误与指导记录');if(!Array.isArray(perfData?.performance))return add(s,make('p','绩效数据暂不可用，请刷新重试','muted'));const list=perfData.performance;if(!list.length)return add(s,make('p','暂无绩效记录','muted'));for(const p of list)add(s,make('div',`${p.name} · ${p.role}（${overview.departments[p.dept]?overview.departments[p.dept][0]:p.dept}）`,'task'),make('p',`员工错误 ${p.employee_error} · 主管错误 ${p.supervisor_error} · 指导 ${p.guidance_given} · 接手 ${p.reassign} · 攻坚 ${p.taskforce}`,'muted'));return s}
function taskDetails(t){
  const x=make('div',undefined,'task'),r=make('div',undefined,'row');add(r,make('b',t.title),make('span','● '+taskStatusLabel(t.status),safeState(t.status)));add(x,r,make('small',`#${t.id} · ${departmentName(t.dept)} · 执行人 ${t.assignee||'—'} · 驳回 ${t.attempts} 次`));
  if(t.review_stage)add(x,make('p','审核阶段：'+reviewStageName(t.review_stage)+(t.stage_fails?` · 本阶段驳回 ${t.stage_fails} 次（3 次升级）`:'')+(t.escalation_rounds?` · 已升级 ${t.escalation_rounds} 轮（2 轮转总机）`:''),'muted'));
  if(t.result)add(x,make('p',t.result,'pre'));
  const history=(detail.history||[]).filter(h=>h.task_id===t.id);
  if(history.length){const h=make('details');h.append(make('summary','查看提交与审核历史 ('+history.length+')'));for(const z of history){if(z.action==='handover'){try{const hv=JSON.parse(z.evidence);h.append(make('p','结构化交接：','muted'));h.append(make('p','任务：'+(hv.task||'')+'\n项目目标：'+(hv.project_goal||'')+'\n成果：'+((hv.source&&hv.source.result)||'')+'\n经验（已给指导）：'+((hv.experience||[]).join('；')||'无')+'\n测试证据：'+(hv.test_evidence||'')+'\n未解决问题：'+((hv.unsolved||[]).map(u=>u.problem).join('；')||'无'),'pre'))}catch(err){h.append(make('p',z.action+' · '+z.evidence,'pre'))}}else h.append(make('p',z.action+' · '+z.evidence,'pre'))}x.append(h)}
  x.append(reviewHistoryBox(t));
  const a=make('div',undefined,'row');
  if(t.status==='ready')a.append(button('领取',()=>action(t,'start')));
  if(t.status==='running')a.append(button('提交成果',()=>action(t,'submit')),button('执行（Codex）',()=>executeTask(t)));
  if(t.status==='review'&&t.review_stage!=='escalated'&&t.review_stage!=='final_user'&&t.review_stage!=='switchboard')add(a,button('审核通过',()=>reviewPass(t)),button('驳回',()=>reviewFail(t)));
  if(t.status==='review')a.append(button('自动化测试（n8n）',async()=>{try{const r=await api(`/projects/${selected}/tasks/${t.id}/review-tests`,{});toast('自动化测试：'+r.status+' · '+(r.detail||''))}catch(e){toast(e.message)}await load()}));
  if(t.status==='review'&&t.review_stage==='final_user')a.append(button('用户确认最终授权',()=>modal('用户确认最终授权',[{name:'confirm',label:'是否确认',options:[['yes','确认通过'],['no','拒绝，退回最终授权']]}],async d=>{await api(`/projects/${selected}/tasks/${t.id}/user-confirm`,{confirm:d.confirm==='yes'});await load()})));
  if(t.status==='review'&&t.review_stage==='escalated')add(a,button('总监确认驳回',()=>escalateTask(t,'confirm_reject')),button('总监推翻驳回',()=>escalateTask(t,'overturn')),button('总监亲自指导',()=>escalateTask(t,'guide')),button('安排其他员工接手',()=>escalateTask(t,'reassign')),button('组织专项攻坚',()=>escalateTask(t,'taskforce')));
  if(t.status==='escalated')a.append(button('人工安排替补',()=>action(t,'replace')));
  if(t.status==='blocked')a.append(button('人工接手',()=>action(t,'replace')));
  add(x,a);return x}
const ITER_SECTIONS=['问题','解决','测试方法','测试遇到的问题','解决方案','最后结果','上线后问题','解决方法','上线后最后结果'];
let iterationRequest=0;
function resetIterationSelection(){
  ++iterationRequest;
  iterCategory=iterRecords=null;
}
async function refreshIterations(){
  resetIterationSelection();
  const ticket=iterationRequest;
  iterData=null;
  $('main').replaceChildren(make('p','正在读取运维记录…','muted'));
  let data=null;
  try{data=await api('/iterations')}catch(e){if(ticket===iterationRequest)toast(e.message)}
  if(ticket!==iterationRequest||view!=='系统迭代'||accessLocked)return;
  iterData=data;
  render();
}
async function openIterCategory(name){
  const ticket=++iterationRequest;
  iterCategory=name;
  iterRecords=null;
  render();
  const current=()=>!accessLocked&&ticket===iterationRequest&&view==='系统迭代'&&iterCategory===name;
  try{
    const records=await api('/iterations/records?category='+encodeURIComponent(name));
    if(!current())return;
    if(records?.category!==name||!Array.isArray(records.groups))throw Error('迭代分类不匹配');
    iterRecords=records;
  }catch(e){
    if(!current())return;
    iterRecords={error:e.message};
  }
  render();
}
function iterationRecords(){
  const box=opsPanel('类别：'+iterCategory,'按版本展开');
  box.append(button('← 返回类别列表',()=>{resetIterationSelection();render()},'btn-secondary'));
  if(!iterRecords)return add(box,make('p','加载中…','muted'));
  if(iterRecords.error)return add(box,make('p','读取失败：'+iterRecords.error,'muted'),
    button('重试读取',()=>openIterCategory(iterCategory)));
  if(!iterRecords.groups.length)return add(box,make('p','当前分类没有记录','muted'));
  for(const g of iterRecords.groups){
    const fold=add(make('details'),make('summary',g.version+' · '+g.records.length+' 条'));
    for(const r of g.records){
      const state=r.status==='open'?'未解决':r.status==='resolved'?'已解决':r.status||'状态未知';
      const record=add(make('div',undefined,'task'),make('b',r.title),make('p',r.kind+' · '+state,'muted'));
      for(const key of ITER_SECTIONS)record.append(make('p',key+'：'+(r.sections?.[key]||'无详细记录'),'pre'));
      fold.append(add(record,make('p','来源：'+(r.source||'未记录'),'muted')));
    }
    box.append(fold);
  }
  return box;
}
function iterationIndex(){
  const box=opsPanel('迭代分类','根据记录统计');
  const table=browseTable(['类别','条目','未解决','操作'],'迭代分类');
  for(const c of iterData.categories){
    const check=button('查看',()=>openIterCategory(c.name),'btn-ghost-xs');
    check.setAttribute('aria-label','查看'+c.name+'迭代记录');
    table.body.append(add(make('tr'),make('td',c.name),make('td',c.total),make('td',c.unresolved),add(make('td'),check)));
  }
  if(table.body.children.length)box.append(table.node);
  else box.append(make('p','暂无迭代分类','muted'));
  if(iterData.unclassified?.length){
    box.append(make('h3','待分类'));
    for(const item of iterData.unclassified)box.append(make('p','知识 #'+item.knowledge_id+' · '+item.title,'pre'));
  }
  return box;
}
function deploymentHistory(){
  const pipeline=opsPanel('项目部署记录',selected?'项目 #'+selected+' · 最多 50 条':'未选择项目');
  if(!selected||!Array.isArray(deploysData?.runs))return add(pipeline,
    make('p',selected?'当前项目的部署记录暂不可用':'请先选择项目','muted'));
  const table=browseTable(['记录','版本','已记录状态','创建时间 · UTC'],'项目部署记录');
  for(const run of deploysData.runs){
    if(run.project_id!==selected)continue;
    table.body.append(add(make('tr'),make('td','#'+run.id),make('td',run.version||'—'),
      make('td',run.status||'状态未知'),make('td',run.created||'—')));
  }
  pipeline.append(table.body.children.length?table.node:make('p','未读到部署记录','muted'));
  return add(pipeline,button('前往部署中心核对',()=>openModule('项目中心'),'btn-secondary'));
}
function iterations(){
  const box=make('div',undefined,'browse-sections');
  box.append(opsHeader('系统运维与迭代','迭代记录与部署跟踪','页面版本来自资源标记，不代表生产版本。部署记录不代表服务在线。'));
  const st=iterData?.status,ct=st?.counts;
  if(!ct||!Array.isArray(iterData.categories))return add(box,make('p','迭代数据读取失败','muted'),
    button('重读迭代记录',refreshIterations,'btn-secondary'),deploymentHistory());
  const cards=make('div',undefined,'grid grid-5');
  const value=key=>isCount(ct[key])?ct[key]:'—';
  const budget=cockpitBudget(st.budget);
  add(cards,browseKpi('前端资源',isCount(st.version)?'?v='+st.version:'—','缓存版本','code'),
    browseKpi('迭代记录',value('iteration_records'),'全部分类','layers'),
    browseKpi('待处理',value('pending_open'),'已暂停 '+value('pending_paused'),'tasks'),
    browseKpi('共享知识归档',value('knowledge_shared'),'归档状态 · '+(st.archive_status||'未知'),'knowledge'),
    browseKpi('全局预算',budget?budget.percent+'%':'—',budget?budget.used+' / '+budget.total+' Token':'未读取到预算','target'));
  const summary=opsPanel('全局记录统计','当前快照');
  add(summary,statusLine('项目',value('projects')),statusLine('任务',value('tasks')),
    statusLine('登记员工',value('employees')),statusLine('事件',value('events')));
  return add(box,cards,add(make('div',undefined,'ops-overview'),
    iterCategory?iterationRecords():iterationIndex(),summary),deploymentHistory());
}

// Scope is rechecked before rendering even though the server already filters
// private and retired items. Never carry a selected document between projects.
function knowledgeList(){
  const pid=selected;
  const container=make('div',undefined,'browse-sections');
  const project=overview.projects.find(p=>p.id===pid);
  const header=make('section',undefined,'page-hero hero-centered flow-hero');
  const actions=make('div',undefined,'hero-actions');
  if(project)add(actions,projectPicker(),button('＋ 录入经验',newKnowledge,'btn-primary'));
  else actions.append(button('＋ 新建项目',newProject,'btn-primary'));
  add(header,make('div','ONE OS 壹号 · 知识中枢','hero-kicker'),
    make('h1','项目经验与共享知识','hero-title'),
    make('p',project?'当前项目 · #'+pid+' '+project.name:'请先创建项目','hero-sub'),actions);
  container.append(header);
  if(!project)return container;
  if(detail?.project?.id!==pid||!Array.isArray(detail.knowledge)){
    return add(container,make('p','当前项目的知识记录暂不可用，请刷新重试','muted'));
  }
  const records=detail.knowledge.filter(k=>
    (k.status==null||k.status==='active')&&(k.scope==='shared'||k.scope==='private'&&k.project_id===pid));
  const linked=k=>k.linked===1||k.linked===true;
  const source=k=>'来源项目 #'+k.project_id;
  const groups=[
    ['全部知识','当前项目可见',()=>true],
    ['本项目创建','含已共享',k=>k.project_id===pid],
    ['项目私有','仅本项目',k=>k.scope==='private'],
    ['公司共享','所有共享经验',k=>k.scope==='shared'],
    ['外部共享','来自其他项目',k=>k.project_id!==pid],
    ['已引用','当前项目引用',linked]
  ];
  const actionsPane=add(make('aside',undefined,'glass-panel panel'),make('h2','知识体系','panel-title'));
  const tabs=make('div',undefined,'chat-list');
  actionsPane.append(tabs);
  const cards=make('div',undefined,'grid grid-6');
  const search=make('input',undefined,'os-input');
  search.type='search';
  search.id='kb-search-input';
  search.placeholder='搜索标题、内容或项目编号';
  search.setAttribute('aria-label',search.placeholder);
  const list=make('div',undefined,'kb-records');
  const count=make('span',undefined,'panel-sub');
  const results=add(make('section',undefined,'glass-panel panel'),search,count,list);
  const article=make('article',undefined,'glass-panel panel kb-detail');
  let active=0,selectedId=null;
  const citing=new Set();
  const isCurrent=()=>!accessLocked&&view==='知识经验'&&selected===pid;
  function readRecord(row){
    article.replaceChildren();
    if(!row)return article.append(make('p','没有符合条件的经验','muted'));
    add(article,make('h2',row.title,'panel-title'),
      make('div',source(row)+' · '+(row.scope==='shared'?'公司共享':'项目私有'),'panel-sub'),
      make('small','录入：'+(row.created?row.created+' UTC':'时间未知'),'muted'));
    if(row.updated)article.append(make('small','最近更新：'+row.updated+' UTC','muted'));
    article.append(make('p',row.body,'pre kb-text'));
    if(linked(row))return article.append(make('span','当前项目已引用','badge badge-ok'));
    const cite=button('引用到当前项目',async()=>{
      if(!isCurrent()||cite.disabled||cite.isConnected===false||citing.has(row.id))return;
      citing.add(row.id);
      cite.disabled=true;
      try{
        const result=await api(`/projects/${pid}/refs`,{knowledge_id:row.id});
        if(!result?.ok)throw Error('未确认引用结果，请刷新核对');
        if(isCurrent())await load();
      }catch(e){
        citing.delete(row.id);
        if(isCurrent()){
          if(selectedId===row.id)readRecord(row);
          toast(e.message);
        }
      }
    },'btn-primary');
    cite.disabled=citing.has(row.id);
    article.append(cite);
  }
  function apply(){
    const query=(search.value||'').trim().toLocaleLowerCase();
    const rows=records.filter(k=>groups[active][2](k)&&
      (k.title+' '+k.body+' '+source(k)).toLocaleLowerCase().includes(query));
    for(const tab of tabs.children)tab.setAttribute('aria-pressed',String(tab===tabs.children[active]));
    count.textContent='匹配 '+rows.length+' 条';
    const current=rows.find(k=>k.id===selectedId)||rows[0];
    selectedId=current?.id;
    list.replaceChildren();
    for(const row of rows){
      const btn=button('',()=>{
        selectedId=row.id;
        for(const item of list.children)item.setAttribute('aria-pressed',String(item===btn));
        readRecord(row);
      },'kb-item card-interactive');
      btn.setAttribute('aria-pressed',String(row===current));
      add(btn,make('strong',row.title),make('span',(row.body||'').slice(0,56),'kb-excerpt'),
        make('small',source(row)+' · '+(row.scope==='shared'?'公司共享':'项目私有')+(linked(row)?' · 已引用':''),'muted'));
      list.append(btn);
    }
    readRecord(current);
  }
  groups.forEach(([label,caption,predicate],index)=>{
    const amount=records.filter(predicate).length;
    cards.append(browseKpi(label,amount,caption));
    const tab=button('',()=>{active=index;apply()},'chat-item');
    tabs.append(add(tab,make('span',label),make('span',amount,'mono')));
  });
  search.addEventListener('input',apply);
  apply();
  return add(container,cards,add(make('div',undefined,'knowledge-grid'),actionsPane,results,article));
}

const chatDrafts=new Map();
let activeChat=null;
function refreshChatDraft(draft){if(activeChat?.draft===draft)activeChat.refresh();}
function projectChatDraft(pid){
  if(!chatDrafts.has(pid))chatDrafts.set(pid,{body:'',images:[],video:null,uploading:false,sending:false});
  return chatDrafts.get(pid);
}
function fileToB64(f){return f.arrayBuffer().then(ab=>{const b=new Uint8Array(ab);let s='';for(let i=0;i<b.length;i+=16384)s+=String.fromCharCode(...b.subarray(i,i+16384));return btoa(s)})}
function downscaleImage(f,maxW){return new Promise((res,rej)=>{const img=new Image();img.onload=()=>{const w=Math.min(img.width,maxW),h=Math.max(1,Math.round(img.height*w/img.width)),cv=document.createElement('canvas');cv.width=w;cv.height=h;cv.getContext('2d').drawImage(img,0,0,w,h);URL.revokeObjectURL(img.src);cv.toBlob(bl=>{if(!bl)return rej(Error('图片压缩失败'));bl.arrayBuffer().then(ab=>{const b=new Uint8Array(ab);let s='';for(let i=0;i<b.length;i+=16384)s+=String.fromCharCode(...b.subarray(i,i+16384));res(btoa(s))})},'image/jpeg',0.8)};img.onerror=()=>rej(Error('图片读不出来'));img.src=URL.createObjectURL(f)})}
function attachThumb(pid,aid){const img=make('img',undefined,'attachthumb');img.alt='图片 #'+aid;sessionFetch(apiBase+'/projects/'+pid+'/assets/'+aid,{headers:{'X-One-Token':token}}).then(r=>{if(!r.ok)throw Error(''+r.status);return r.blob()}).then(bl=>{ensureAccess();const url=URL.createObjectURL(bl);attachmentUrls.add(url);img.src=url}).catch(()=>{img.alt='图片加载失败'});return img}
function renderAttach(b,json){try{const at=JSON.parse(json||'');if(!at||typeof at!=='object')return;if(at.images)for(const aid of at.images)b.append(attachThumb(selected,aid));if(at.video)b.append(make('div','🎬 视频（'+at.video.frames+' 帧画面，已看完画面，未听声音）','attachvideo'));if(at.links)for(const l of at.links)b.append(make('div','🔗 '+(l.title||'需 JS 渲染，只认出平台/编号')+' · '+l.final_url,'attachlink'))}catch{}}
function renderChatLog(log,messages){
const scrollTop=log.scrollTop;
log.replaceChildren();
for(const m of messages){const b=make('div',undefined,'msg bubble '+(m.role==='user'?'user':m.role==='assistant'?'assistant':'system'));b.dataset.mid=m.id;if(m.role==='assistant'){b.append(make('small',m.sender||'AI 文本助手','sender'),make('div',m.body,'bubblebody'))}else{b.append(make('div',m.body,'bubblebody'))}if(m.attachment_json)renderAttach(b,m.attachment_json);log.append(b)}
log.append(make('p','发一句话，总机按内容处理：提问直接回答；工作指令先报预算、直接派单，完成后把交付发回这里；查预算、账本直接读库，不花 Token。发送即可能调用模型、花费 Token。','muted'));
log.scrollTop=scrollTop;
}
function chat(messages=detail?.messages||[]){
  const pid=selected,draft=projectChatDraft(pid);
  const s=panel('与 ONE OS 对话'+(pid==null?'':' · #'+pid)),log=make('div',undefined,'chatlog chatbubbles');
  renderChatLog(log,messages);
  s.append(log);
  const f=make('form',undefined,'chatbar'),t=make('textarea'),chips=make('div',undefined,'attachbar');
  const current=()=>pid!=null&&selected===pid&&chatDrafts.get(pid)===draft&&f.isConnected;
  const resize=()=>{t.style.height='auto';t.style.height=Math.min(t.scrollHeight,160)+'px'};
  t.placeholder='跟 ONE OS 说句话…';t.maxLength=12000;t.value=draft.body;
  t.addEventListener('input',()=>{draft.body=t.value;resize()});
  t.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();f.requestSubmit()}});
  const attached=()=>draft.images.length>0||draft.video!==null;
  const attach=button('📷',()=>{
    if(!current()||draft.uploading||draft.sending)return;
    const inp=document.createElement('input');
    inp.type='file';inp.accept='image/jpeg,image/png,image/gif,image/webp,video/mp4,video/quicktime,video/webm,video/x-matroska,video/avi';
    inp.onchange=async()=>{
      const file=inp.files[0];if(!file||!current()||draft.uploading||draft.sending)return;
      const video=/^video\//.test(file.type)||/\.(mp4|mov|mkv|webm|avi|m4v)$/i.test(file.name);
      if(video&&file.size>20*1024*1024)return toast('视频超过 20 MiB 上限，请剪短或压小再发');
      if(!video&&draft.images.length>=4)return toast('一次最多贴 4 张图');
      if(!video&&file.size>2*1024*1024)return toast('单张图片最多 2 MiB');
      draft.uploading=true;refreshChatDraft(draft);
      try{
        const content=await(video?fileToB64(file):downscaleImage(file,512));
        if(chatDrafts.get(pid)!==draft)return;
        const r=await api(`/projects/${pid}/${video?'media':'assets'}`,
          video?{name:file.name,content,kind:'video'}:{name:file.name,content});
        if(chatDrafts.get(pid)!==draft)return;
        if(video)draft.video=r.id;else draft.images.push(r.id);
      }catch(err){if(chatDrafts.get(pid)===draft)toast(err.message)}
      finally{draft.uploading=false;refreshChatDraft(draft)}
    };
    inp.click();
  },'attachbtn');attach.title='图片 / 视频';attach.id='chat-attach';
  const send=make('button','➤','sendbtn primary');send.type='submit';send.setAttribute('aria-label','发送');
  const refresh=()=>{
    chips.replaceChildren();
    if(draft.images.length)chips.append(make('span','已贴 '+draft.images.length+' 张图（随下一条消息发）','chip'),button('×',()=>{if(current()&&!draft.sending){draft.images=[];refreshChatDraft(draft)}},'chipx'));
    if(draft.video!==null)chips.append(make('span','已选视频（随下一条消息发，只看画面、不听声音）','chip'),button('×',()=>{if(current()&&!draft.sending){draft.video=null;refreshChatDraft(draft)}},'chipx'));
    if(draft.uploading)chips.append(make('span','附件上传中…','chip'));
    attach.disabled=send.disabled=pid==null||draft.uploading||draft.sending;
    t.readOnly=draft.sending;
    if(t.value!==draft.body){t.value=draft.body;resize();}
  };
  f.onsubmit=async e=>{
    e.preventDefault();
    if(!current()||draft.uploading||draft.sending)return;
    const body=t.value.trim();
    if(!body)return toast('先输入内容');
    if(attached()&&Array.from(body).length>8000)return toast('带图片或视频的消息最多 8000 字，请精简后再发。');
    draft.sending=true;refreshChatDraft(draft);
    try{
      if(attached())await api(`/projects/${pid}/ask`,{body,image_asset_ids:[...draft.images],video_asset_id:draft.video,confirm_paid:true});
      else await api(`/projects/${pid}/chat`,{body});
      draft.body='';draft.images=[];draft.video=null;
      if(selected===pid&&chatDrafts.get(pid)===draft)await load();
    }catch(err){if(chatDrafts.get(pid)===draft)toast(err.message)}
    finally{draft.sending=false;refreshChatDraft(draft)}
  };
  add(f,attach,t,send);s.append(chips);s.append(f);activeChat={draft,refresh};refresh();return s;
}
function deptLight(d){
  if(!d||typeof d.working!=='boolean')return '状态未知';
  return d.working?'工作中':d.blocked?'待人工':'待命';
}
const hubLabels={
    strategy:['战略中枢','compass'],tech:['技术中枢','code'],creative:['创制中枢','layers'],
    quality:['质控中枢','shield'],risk:['风控中枢','target'],ops:['运营中枢','network']
  };
function hubLabel(dept,name){
  return Object.hasOwn(hubLabels,dept)?hubLabels[dept]:[name,'organization'];
}
function hero(data){
  const hubs=make('div',undefined,'grid grid-6 cockpit-hubs');
  for(const [key,[name,subs]] of Object.entries(data.departments)){
    const state=data.dept_status?.[key];
    const [title,icon]=hubLabel(key,name);
    const director=data.directors?.find(x=>x.dept===key);
    const holder=director?.holders?.[0];
    const count=k=>isCount(state?.[k])?state[k]:'—';
    const box=make('details',undefined,'glass-panel card-interactive hub-card');
    box.dataset.dept=key;
    const summary=make('summary');
    add(summary,add(make('span',undefined,'hub-icon-wrap'),osIcon(icon)),
      make('span',title,'hub-name'),
      make('span',name,'hub-desc'),
      add(make('span',undefined,'hub-foot'),
        make('span','● '+deptLight(state),state?.working?'delta-up':state?.blocked?'delta-warn':''),
        make('span','待审 '+count('review')+'  ›','mono')));
    box.append(summary);
    add(box,make('p','执行 '+count('running')+' · 升级 '+count('escalated')+' · 待人工 '+count('blocked')),
      make('p','已验收 '+count('done')+' · 待领取 '+count('ready')));
    if(holder)box.append(make('p',holder.model_id||holder.model,'muted'));
    if(director){
      for(const sv of director.supervisors||[]){
        const h=sv.holders?.[0];
        box.append(make('p','└ '+sv.position+(h?' — '+(h.model_id||h.model)+'（'+h.state+'）':' — 未填人'),'pre'));
        for(const p of sv.pool||[]){
          box.append(make('p',(p.kind==='backup'?'替补':'候选')+' · '+p.model_id+' · '+p.basis,'muted'));
          for(const l of capLines(p)||[])box.append(make('p',l,'muted'));
        }
      }
      for(const p of director.pool||[]){
        box.append(make('p','总监人才池 · '+(p.kind==='backup'?'替补':'候选')+' · '+p.model_id+' · '+p.basis,'muted'));
        for(const l of capLines(p)||[])box.append(make('p',l,'muted'));
      }
      for(const pp of director.planned||[])box.append(make('p','待招规划岗 · '+pp.position+'（未填人）','muted'));
    }else for(const x of subs)box.append(make('div','└ '+x));
    box.append(button('组织管理',()=>openModule('组织管理'),'btn-ghost-xs'));
    hubs.append(box);
  }
  if(!hubs.children.length)hubs.append(make('p','未返回部门数据','muted'));
  const pending=data.switchboard_open;
  const pendingText='中央总机待办 '+(isCount(pending)?pending:'—')+' 项';
  $('pending-count').textContent=isCount(pending)?String(pending):'';
  $('pending-count').hidden=!isCount(pending)||!pending;
  $('open-notif-btn').title=pendingText;
  if(dashboard?.pending)dashboard.pending.textContent=pendingText;
  return hubs;
}
function homeProjects(data){
  const s=make('article',undefined,'glass-panel panel cockpit-projects');
  s.append(add(make('div',undefined,'panel-header'),make('h2','项目切换','panel-title'),
    button('＋ 新建项目',newProject,'btn-ghost-xs')));
  if(data.projects.length)s.append(add(make('div',undefined,'project-choices'),...projectButtons(data.projects)));
  else s.append(make('p','暂无项目','muted'));
  return s;
}
function poolLines(list){const out=[];for(const p of list||[]){out.push((p.kind==='backup'?'替补':'候选')+' · '+p.model_id+'（'+p.status+'） — '+p.basis);for(const l of capLines(p)||[])out.push('　'+l)}return out}
function capLines(o){ // 能力三分类（路线 04 阶段四）：已验证 / 供应商声明 / 待考核，分开三行，绝不并成一个分数；无数据时回退 basis
  try{const cc=o&&o.capability_json?JSON.parse(o.capability_json):(o&&o.capability_classes||null);
  if(!cc)return null;const out=[];
  if(cc.verified&&cc.verified.length)out.push('已验证能力：'+cc.verified.join('；'));
  if(cc.vendor_declared&&cc.vendor_declared.length)out.push('供应商声明能力：'+cc.vendor_declared.join('；'));
  if(cc.pending&&cc.pending.length)out.push('待考核能力：'+cc.pending.join('；'));
  return out.length?out:null}catch(e){return null}}
function busyMark(mid){const a=(occupancyData&&occupancyData.assignments||[]).find(z=>z.model_id===mid);return a?(' · ● 正忙：项目 #'+a.project_id+' '+a.project_name+'（轮次 #'+a.run_id+'）'):''}
function employeeRegistrationButton(){
  return button('＋ 登记候选员工',()=>modal('员工登记',[{name:'dept',label:'部门',options:Object.entries(overview.departments).map(([k,v])=>[k,v[0]])},{name:'position',label:'岗位名称',max:100},{name:'model',label:'实际模型ID（即模型身份）',max:150},{name:'alias',label:'模型别名（可空）',max:150,required:false},{name:'qualifications',label:'岗位资格（逗号分隔，可空）',max:500,required:false},{name:'state',label:'人工记录状态（不代表自动取得权限）',options:[['candidate','候选'],['trial','试用'],['primary','主力'],['backup','替补'],['suspended','暂停']]}],d=>api('/employees',d)));
}
// Hierarchy rows are posts, not employees. A post can have multiple holders;
// planned posts and candidate pools are not counted as appointments.
function directoryRows(){
  const posts=[];
  const staff=Array.isArray(overview.employees)?overview.employees:[];
  const directors=Array.isArray(hierData?.directors)?hierData.directors:null;
  if(directors){
    for(const d of directors){
      posts.push({...d,level:'总监'});
      for(const role of d.supervisors||[])posts.push({...role,dept:d.dept,level:'主管'});
      for(const role of d.planned||[])posts.push({...role,dept:d.dept,level:'待招规划',holders:[]});
    }
    for(const vacancy of hierData.vacant||[]){
      if(!posts.some(p=>p.post_no===vacancy.post_no))posts.push({...vacancy,level:'登记岗位',holders:[]});
    }
  }
  // Preserve employee rows for additional roles not present in the main tree.
  for(const person of staff){
    const post=posts.find(p=>p.dept===person.dept&&p.position===person.position&&p.level!=='待招规划');
    if(!post)posts.push({dept:person.dept,position:person.position,post_no:person.post_no,
      level:'人员登记',holders:[person]});
    else if(post.level==='人员登记')post.holders.push(person);
  }
  return {posts,directors,staff};
}
function org(){
  const {posts,directors,staff}=directoryRows();
  const container=make('div',undefined,'browse-sections');
  const heading=make('section',undefined,'page-hero flow-hero org-heading');
  const title=add(make('div'),make('div','ONE OS 壹号 · 组织中枢','hero-kicker'),
    make('h1','组织架构与人才库','hero-title'),
    make('p',directors?'选择中枢查看岗位、汇报关系与候选人':'组织架构暂不可用，仅显示员工登记记录','hero-sub'));
  const metrics=make('div',undefined,'grid grid-3');
  add(metrics,browseKpi('登记员工',Array.isArray(overview.employees)?staff.length:'—','含候选及暂停'),
    browseKpi('岗位空缺',Array.isArray(hierData?.vacant)?hierData.vacant.length:'—','已登记、无人持有'),
    browseKpi('待招规划',directors?posts.filter(p=>p.level==='待招规划').length:'—','不计入人员'));
  add(heading,title,metrics);
  const hubs=make('div',undefined,'grid grid-6 org-hubs');
  const tree=add(make('aside',undefined,'glass-panel panel'),make('h2','组织架构','panel-title'));
  if(hierData?.boss)add(tree,make('strong',hierData.boss.name),make('small',hierData.boss.note,'muted'));
  if(hierData?.switchboard)add(tree,make('strong','中央总机'),make('small',hierData.switchboard.note,'muted'));
  const filters=make('div',undefined,'chat-list');
  tree.append(filters);
  const board=make('article',undefined,'glass-panel panel');
  const visibleCount=make('span',undefined,'panel-sub');
  board.append(add(make('div',undefined,'panel-header'),make('h2','岗位矩阵','panel-title'),visibleCount));
  const matrix=browseTable(['岗位单元','汇报关系','持有人 / 模型','能力'],'组织岗位');
  const empty=make('p','当前筛选下暂无岗位记录','muted');
  add(board,matrix.node,empty,employeeRegistrationButton());
  const profile=make('aside',undefined,'glass-panel panel role-profile');
  const entries=make('div',undefined,'role-details');
  const actions=add(make('div',undefined,'hero-actions'),
    button('资源中台',()=>openModule('资源中心'),'btn-secondary'),
    button('系统控制台',()=>openModule('系统设置'),'btn-primary'));
  add(profile,make('h2','角色分工与能力画像','panel-title'),entries,actions);
  const manager=post=>post.reports_to==='switchboard'?'中央总机':post.reports_to||'—';
  const personName=person=>[person.employee_no,person.model_id||person.model].filter(Boolean).join(' · ')||'未登记模型';
  function inspect(post,selectedRow){
    for(const row of matrix.body.children)row.className=row===selectedRow?'current-record':'';
    entries.replaceChildren();
    if(!post)return entries.append(make('p','未选择岗位','muted'));
    add(entries,make('strong',post.position),make('p',departmentName(post.dept)+' · 汇报给 '+manager(post),'muted'));
    if(post.required_capability)entries.append(make('p','所需能力：'+post.required_capability,'pre'));
    if(!post.holders.length)entries.append(make('p','未登记持有人','muted'));
    for(const h of post.holders){
      entries.append(make('p',personName(h)+'（'+(h.state||'状态未知')+'）'+busyMark(h.model_id||h.model)));
      const model=[h.vendor,h.family,h.version,h.alias].filter(Boolean).join(' · ');
      if(model)entries.append(make('p',model,'muted'));
      if(h.qualifications_json){
        try{
          const skills=JSON.parse(h.qualifications_json);
          if(Array.isArray(skills)&&skills.length)entries.append(make('p','岗位资格：'+skills.join('、'),'pre'));
        }catch{entries.append(make('p','岗位资格记录格式异常','muted'));}
      }
    }
    for(const line of poolLines(post.pool))entries.append(make('p','人才池 · '+line,'muted'));
  }
  const targets=[];
  function select(dept){
    for(const [key,btn] of targets)btn.setAttribute('aria-pressed',String(dept===key));
    const rows=posts.filter(p=>!dept||p.dept===dept);
    matrix.body.replaceChildren();
    visibleCount.textContent='共 '+rows.length+' 个岗位';
    empty.hidden=rows.length>0;
    for(const post of rows){
      const row=make('tr');
      const name=add(make('td'),make('strong',post.position),make('small',[post.post_no,post.level].filter(Boolean).join(' · '),'mono'));
      const holders=make('td');
      if(!post.holders.length)holders.append(make('span',post.level==='待招规划'?'待招规划':'未填人','badge badge-warn'));
      for(const h of post.holders)add(holders,make('div',personName(h)),make('small',h.state||'状态未知','muted'));
      const inspectRole=button('查看',()=>inspect(post,row),'btn-ghost-xs');
      inspectRole.setAttribute('aria-label','查看'+post.position+'岗位信息');
      matrix.body.append(add(row,name,make('td',manager(post)),holders,add(make('td'),inspectRole)));
    }
    inspect(rows[0],matrix.body.children[0]);
  }
  function filter(dept,name,amount){
    const tab=button('',()=>select(dept),'chat-item');
    targets.push([dept,tab]);
    filters.append(add(tab,make('span',name),make('span',amount,'mono')));
  }
  filter(null,'全部岗位',posts.length);
  for(const [dept,[name]] of Object.entries(overview.departments)){
    const [hubName,icon]=hubLabel(dept,name);
    const state=overview.dept_status?.[dept];
    const count=Array.isArray(overview.employees)?staff.filter(p=>p.dept===dept).length:'—';
    const card=button('',()=>select(dept),'glass-panel hub-card card-interactive');
    add(card,add(make('span',undefined,'hub-icon-wrap'),osIcon(icon)),make('span',hubName,'hub-name'),
      make('span',name,'hub-desc'),add(make('span',undefined,'hub-foot'),
        make('span',deptLight(state),state?.working?'delta-up':state?.blocked?'delta-warn':''),
        make('span','登记 '+count+' 人','mono')));
    targets.push([dept,card]);hubs.append(card);
    filter(dept,hubName,posts.filter(p=>p.dept===dept).length);
  }
  select(null);
  return add(container,heading,hubs,add(make('div',undefined,'org-grid'),tree,board,profile));
}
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
  if (typeof estopData?.emergency_stop!=='boolean') {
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
function deploymentSummary(){
  const gate=opsPanel('发布门禁','项目 #'+(selected??'—'));
  const policy=deploysData?.policy;
  if(!selected||!policy){
    gate.append(make('p',selected?'未读取到项目授权策略':'请选择项目查看授权策略','muted'));
  }else{
    const flag=value=>value===1||value===true;
    const state=flag(policy.revoked)?'已撤销':flag(policy.auto_deploy)?'已设置':'未设置';
    add(gate,statusLine('预授权记录',state),
      statusLine('登记范围',policy.scope||'未说明'),
      statusLine('登记到期时间',policy.expires_at||'未登记'),
      make('small','实际授权由后端在部署时核验。','muted'));
  }
  return add(gate,button('查看部署与授权',()=>openModule('项目中心'),'btn-secondary'));
}
function ruleRegistry(){
  const box=opsPanel('规则执行点','按需读取');
  const entries=make('div');
  const read=button('核对执行点',async()=>{
    if(accessLocked||read.disabled||view!=='系统设置')return;
    read.disabled=true;
    entries.replaceChildren(make('p','正在读取…','muted'));
    try{
      const data=await api('/rules/enforcement');
      if(view!=='系统设置'||box.isConnected===false)return;
      if(!Array.isArray(data?.entries))throw Error('执行点数据格式异常');
      const table=browseTable(['规则','登记状态','函数定位','关联测试文件'],'规则执行点登记');
      for(const e of data.entries){
        const state=e.kind==='pending'?'待生效':e.kind==='enforced'?'强制类':'其他';
        const location=e.verified===true?e.module+'.'+e.function+(isCount(e.line)?':'+e.line:''):'未核实';
        table.body.append(add(make('tr'),make('td',e.name),make('td',state),make('td',location,'mono'),make('td',e.test||'—')));
      }
      entries.replaceChildren(table.body.children.length?table.node:make('p','当前没有登记项','muted'));
    }catch(e){entries.replaceChildren(make('p','核对失败：'+e.message,'muted'))}
    finally{read.disabled=false;}
  },'btn-secondary');
  return add(box,make('p','只核对登记函数位置。列出测试文件不代表测试已通过。','muted'),read,entries);
}
function settings(){
  const container=make('div',undefined,'browse-sections');
  const stop=add(opsPanel('自动化策略','全局'),emergencyStopControl());
  const registry=ruleRegistry();
  const rules=opsPanel('工作规则','人工记录');
  const gate=deploymentSummary();
  const budget=budgetSummary();
  const engines=evolutionPanel();
  const secret=opsPanel('n8n API Key','仅在服务器保存');
  add(rules,make('p','文字记录不会自动创建权限或运行限制，请核对执行点。','muted'),
    button('＋ 记录工作规则',()=>modal('记录规则',[{name:'body',label:'规则内容',long:true,max:5000}],d=>api('/rules',d))));
  if(!Array.isArray(overview.rules))rules.append(make('p','工作规则暂不可用','muted'));
  else{
    const records=make('div',undefined,'rule-list');
    for(const r of overview.rules)records.append(make('p','#'+r.id+' · '+r.body,'pre'));
    rules.append(records);
  }
  add(secret,make('p',n8nLabel(),'muted'),make('p','在 n8n 的设置 → n8n API 创建密钥。已保存的值不会在此回显。','muted'),
    button('保存 n8n API Key',()=>modal('保存 n8n API Key',
      [{name:'key',label:'n8n API Key',type:'password',max:500}],async d=>{
        const r=await api('/n8n/key',{key:d.key});
        toast(r.saved===true?'已保存，n8n 状态：'+r.status:'未确认密钥已保存，请刷新核对');
      })));
  const tabs=make('div',undefined,'console-tabs');
  for(const [title,label,destination] of [
    ['运行控制','紧急停止',stop],['发布门禁','项目预授权',gate],['资源预算','全局与项目',budget],
    ['规则管理','人工记录',rules],['执行点','函数核对',registry],['接口配置','n8n 密钥',secret],
    ['进化引擎','审计与运行',engines],['资源中台','模型与接口','资源中心'],['系统运维','版本与记录','系统迭代']
  ]){
    const tab=button('',()=>{
      if(typeof destination==='string')return openModule(destination);
      for(const other of tabs.children)other.setAttribute('aria-pressed',String(tab===other));
      destination.tabIndex=-1;
      destination.focus?.({preventScroll:true});
      destination.scrollIntoView?.({block:'start'});
    },'console-tab');
    tabs.append(add(tab,make('span',title,'console-tab-title'),make('span',label,'console-tab-sub')));
  }
  return add(container,opsHeader('系统控制台','全局控制与项目策略','查看当前配置，分别管理全局急停与项目授权。'),
    tabs,add(make('div',undefined,'console-grid'),stop,gate,budget),rules,registry,secret,engines);
}
function upload(){if(!selected)return toast('先创建项目');const p=selected,el=make('input');el.type='file';el.onchange=async()=>{const f=el.files[0];if(!f)return;if(f.size>2097152)return toast('单文件最多2 MiB');try{const b=new Uint8Array(await f.arrayBuffer());let binary='';for(let i=0;i<b.length;i+=16384)binary+=String.fromCharCode(...b.subarray(i,i+16384));await api(`/projects/${p}/assets`,{name:f.name,content:btoa(binary)});await load();toast('资料已保存至项目 #'+p)}catch(e){toast(e.message)}};el.click()}
async function downloadAsset(a){try{const p=selected,r=await sessionFetch(`${apiBase}/projects/${p}/assets/${a.id}`,{headers:{'X-One-Token':token}});if(!r.ok)throw Error('下载失败：'+r.status);const blob=await r.blob();ensureAccess();const u=URL.createObjectURL(blob),l=make('a');l.href=u;l.download=a.name;document.body.append(l);l.click();l.remove();setTimeout(()=>URL.revokeObjectURL(u),1000)}catch(e){toast(e.message)}}
function assetList(){const s=panel('项目资料 · 私有存储');s.append(button('上传资料',upload));for(const a of detail?.assets||[]){const x=make('div',undefined,'row');add(x,make('span',a.name+' · '+a.size+' B'),button('下载',()=>downloadAsset(a)));s.append(x)}return s}
function n8nLabel(){if(!n8nStatus)return '状态未知';if(n8nStatus.status==='connected')return '已连接';if(n8nStatus.status==='not_configured')return '未接入 · 未配置 API Key（待验证）';return '未连接 · '+(n8nStatus.detail||'')}
function codexLabel(){if(!codexStatus)return '状态未知';if(codexStatus.status==='configured')return '已配置 · '+(codexStatus.model||'中转执行环境');if(codexStatus.status==='not_configured')return '未接入 · '+(codexStatus.detail||'未配置');return '未连接 · '+(codexStatus.detail||'')}
function codexPanel(){const s=panel('Codex · 执行环境（中转）');if(!codexStatus){s.append(make('p','Codex 状态读取失败','muted'));return s}add(s,make('p',codexLabel(),'muted'));if(codexStatus.status!=='configured'){s.append(make('p','Codex 走中转执行环境，密钥只在服务器后端。模型 openai/gpt-5.3-codex，沙箱只允许 read-only / workspace-write。','muted'));return s}if(!selected){s.append(make('p','先创建或选择项目','muted'));return s}add(s,make('p','工作目录限定在部署根目录内的项目工作区，禁止 /root/one-os、3 号、4 号等受保护路径。执行结果需走审核流程验收，不直接算作任务完成。','muted'));s.append(button('运行 Codex',()=>modal('运行 Codex',[{name:'prompt',label:'执行指令',long:true,max:8000},{name:'sandbox',label:'沙箱',options:[['workspace-write','workspace-write（可在工作区内改文件）'],['read-only','read-only（只读）']]},{name:'workdir',label:'工作目录（留空用项目默认工作区）',required:false,max:500}],async d=>{const r=await api('/codex/run',{project_id:selected,prompt:d.prompt,sandbox:d.sandbox,workdir:d.workdir||''});codexLastRun=r;toast('Codex 执行完成：exit '+r.exit_code)})));if(codexLastRun){const r=codexLastRun;add(s,make('p','最近执行：exit '+r.exit_code+' · 用时 '+((r.elapsed_s==null)?'?':r.elapsed_s)+' 秒 · 改动 '+(r.changed_files||[]).length+' 个文件','muted'),make('p',(r.text||'(无文本输出)')+'\n\n改动：'+(r.changed_files||[]).join(', ')+'\nToken：'+JSON.stringify(r.usage||{}),'pre'))}return s}
function mafLabel(){if(!mafStatus)return '状态未知';if(mafStatus.status==='configured')return '已配置 · agent-framework '+(mafStatus.package||'');return '未接入 · '+(mafStatus.detail||'')}
function n8nDetailBox(w){const d=make('details');d.append(make('summary','查看节点与触发器'));const pre=make('p','加载中…','pre');d.append(pre);d.addEventListener('toggle',async()=>{if(!d.open||pre.dataset.done)return;pre.dataset.done='1';try{const r=await api(`/n8n/workflows/${w.id}?project_id=${selected}`);const wf=r.workflow;pre.textContent=(wf.nodes||[]).map(n=>`${n.name} · ${n.type}`).join('\n')+'\nWebhook：'+(r.webhook?('/webhook/'+r.webhook.path+' · '+r.webhook.method):'无（直接执行未接入）')}catch(e){pre.textContent='读取失败：'+e.message}});return d}
function n8nExecBox(w){const d=make('details');d.append(make('summary','查看执行记录'));const box=make('div');d.append(box);d.addEventListener('toggle',async()=>{if(!d.open||box.dataset.done)return;box.dataset.done='1';try{const r=await api(`/n8n/workflows/${w.id}/executions?project_id=${selected}&limit=10`);if(!r.executions.length){box.append(make('p','暂无执行记录','muted'));return}for(const e of r.executions){const x=make('div',undefined,'row');add(x,make('span',`#${e.id} · ${e.status} · ${e.startedAt||''} → ${e.stoppedAt||''}`));if(e.status==='error')x.append(button('重试',async()=>{try{await api(`/n8n/executions/${e.id}/retry`,{project_id:selected});toast('已重试');await load()}catch(err){toast(err.message)}}));box.append(x)}}catch(err){box.append(make('p','读取失败：'+err.message,'muted'))}});return d}
function n8nTrigger(w){const tasks=(detail&&detail.tasks)||[];modal('触发工作流 · '+w.name,[{name:'task_id',label:'关联任务（可选，触发记录进任务历史）',required:false,options:[['','不关联任务'],...tasks.map(t=>[String(t.id),'#'+t.id+' '+t.title])]},{name:'payload',label:'Webhook 数据（JSON，可留空）',long:true,required:false},{name:'risk',label:'风险等级（高风险需用户确认后才执行）',options:[['normal','普通'],['low','低'],['high','高风险']]}],async d=>{let payload=null;if(d.payload&&d.payload.trim()){try{payload=JSON.parse(d.payload)}catch{throw Error('Payload 不是有效 JSON')}}const key='manual-'+(crypto.randomUUID?crypto.randomUUID():'m'+Date.now()+Math.random().toString(36).slice(2,8));const body={project_id:selected,payload,idempotency_key:key,risk:d.risk};if(d.task_id)body.task_id=parseInt(d.task_id,10);const r=await api(`/n8n/workflows/${w.id}/trigger`,body);if(r.needs_confirm){toast('高风险操作已登记，待用户确认：'+r.run_no);return}if(r.duplicate){toast('已在执行：'+r.run_no+'（'+(r.status||'')+'），不重复触发');return}if(r.accepted){toast('已触发，执行中：'+r.run_no+'，请在执行区查看');return}toast('触发完成 · 执行 '+r.run_no+' · 状态 '+r.status)})}
function validN8nTemplates(snapshot){
  const valid=Array.isArray(snapshot?.templates)&&snapshot.templates.every(t=>
    Number.isSafeInteger(t?.id)&&t.id>0&&typeof t.name==='string'&&[0,1,false,true].includes(t.verified));
  return valid?snapshot:null;
}
function n8nTemplateBox(){
  const box=make('div'), notice=make('p','','muted'), rows=make('div'), pid=selected;
  notice.setAttribute('role','status');
  box.append(make('p','工作流模板（已验证才可复用）','muted'),notice,rows);
  const current=()=>!accessLocked&&view==='资源中心'&&selected===pid&&box.isConnected;
  const available=t=>current()&&!n8nTemplateBusy&&n8nTemplates?.templates.includes(t);
  const control={current,draw};
  n8nTemplateControl=control;
  function draw(message=''){
    rows.replaceChildren();
    notice.textContent=n8nTemplateBusy?'正在核对模板状态…':message;
    notice.hidden=!notice.textContent;
    if(n8nTemplateBusy)return;
    if(!n8nTemplates){
      rows.append(make('p','模板状态待核对，未读取到服务器最新状态。','muted'),
        button('刷新模板状态',()=>check()));
      return;
    }
    if(!n8nTemplates.templates.length)rows.append(make('p','暂无模板','muted'));
    for(const t of n8nTemplates.templates){
      const verified=t.verified===1||t.verified===true, hasSource=typeof t.source_workflow_id==='string'&&!!t.source_workflow_id.trim();
      const badge=verified?(hasSource?'已验证':'待核对'):'待验证';
      const actions=make('div',undefined,'row');
      const row=add(make('div',undefined,'task'),make('b',t.name+' · '+badge),
        make('p',t.description||'','muted'),actions);
      if(hasSource){
        actions.append(button(verified?'重新验证':'标记已验证',()=>check(t),'btn-ghost-xs'));
        if(verified)actions.append(button('从模板创建',()=>{
          if(!available(t))return;
          modal('从模板创建工作流',[{name:'name',label:'新工作流名称',max:180}],async d=>{
            if(!available(t))throw Error('模板状态已变化，请重新核对。');
            await api(`/n8n/templates/${t.id}/use`,{project_id:pid,...d});
          });
        }));
      }else actions.append(make('small','没有来源工作流，不能验证或复用。','muted'));
      rows.append(row);
    }
  }
  async function check(template){
    if(!current()||n8nTemplateBusy||(template&&!available(template)))return;
    // A rejected E02 verification may first clear an old verified flag.
    // Invalidate cached claims until the server's independent read confirms them.
    n8nTemplateBusy=true;++n8nTemplateRevision;n8nTemplates=null;
    draw();
    let message='';
    try{
      if(template){
        try{await api(`/n8n/templates/${template.id}/verify`,{});}
        catch(error){message='验证未完成：'+error.message;}
      }
      if(!current())return;
      const snapshot=await api('/n8n/templates');
      if(current())n8nTemplates=validN8nTemplates(snapshot);
    }catch{/* Keep state unknown when readback is unavailable. */}
    finally{
      n8nTemplateBusy=false;++n8nTemplateRevision;
      const mounted=n8nTemplateControl;
      if(mounted?.current())mounted.draw(mounted===control?message:'');
    }
  }
  draw();
  return box;
}
function n8nPanel(){const s=panel('n8n · 自动化执行中心');if(selected)s.append(emergencyStopControl(selected));if(!n8nStatus){s.append(make('p','n8n 状态读取失败','muted'));return s}add(s,make('p',n8nLabel(),'muted'));if(!selected){s.append(make('p','先创建或选择项目','muted'));return s}
const runs=Array.isArray(autoRunsData?.runs)?autoRunsData.runs:[];add(s,make('p',Array.isArray(autoRunsData?.runs)?'自动化执行（门禁在前） · 当前项目 '+runs.length+' 条':'自动化记录读取失败','muted'));s.append(button('＋ 新建门禁工作流',()=>modal('新建门禁优先工作流',[{name:'name',label:'工作流名称',max:180},{name:'trigger',label:'触发方式',options:[['webhook','Webhook 触发（可从 ONE-OS 按需触发）'],['schedule','定时触发（每小时）']]}],async d=>{await api('/automation/gated-workflows',{project_id:selected,...d});await load()})));s.append(button('凭证审计',async()=>{const r=await api('/automation/credentials-audit').catch(e=>{toast(e.message);return null});if(!r)return;const bad=r.suspicious||[];toast('n8n 凭证 '+r.credentials.length+' 个 · 疑似模型密钥 '+bad.length+' 个'+(bad.length?('：'+bad.map(x=>x.name).join('、')):''))}));for(const r of runs.slice(0,8)){const x=make('div',undefined,'task');add(x,make('b',r.run_no+' · '+r.workflow_id),make('p',r.status+' · 幂等键 '+r.idempotency_key+(r.evidence?' · '+r.evidence:''),'muted'));const a=make('div',undefined,'row');if(r.status==='pending'||r.status==='running')a.append(button('取消',async()=>{await api('/automation/runs/'+r.run_no+'/cancel',{});await load()}));if(r.status==='failed'||r.status==='error')a.append(button('重试',async()=>{try{await api('/automation/runs/'+r.run_no+'/retry',{});toast('已重试')}catch(e){toast(e.message)}await load()}));if(r.status==='awaiting_confirm')a.append(button('确认执行',async()=>{try{await api('/automation/runs/'+r.run_no+'/confirm',{});toast('已确认放行')}catch(e){toast(e.message)}await load()}));add(x,a);s.append(x)}
if(n8nStatus.status!=='connected'){s.append(make('p','API Key 仅保存在服务器后端。创建位置：n8n 界面 → 设置 → n8n API → 创建密钥。','muted'));return s}
const list=Array.isArray(n8nData?.workflows)?n8nData.workflows:[];add(s,make('p',Array.isArray(n8nData?.workflows)?'当前项目工作流 '+list.length+' 个 · 一个工作流只属于一个项目':'当前项目工作流读取失败','muted'));s.append(button('＋ 新建工作流',()=>modal('新建 n8n 工作流',[{name:'name',label:'工作流名称',max:180},{name:'starter',label:'触发方式',options:[['webhook','Webhook 触发（可从 ONE-OS 直接执行）'],['schedule','定时触发（每小时，n8n 内自动运行）'],['manual','手动触发（仅 n8n 内运行）']]}],async d=>{await api('/n8n/workflows',{project_id:selected,...d});await load()})));s.append(button('关联已有工作流',async()=>{const all=await api('/n8n/workflows/all').catch(e=>{toast(e.message);return null});if(!all)return;const free=all.workflows.filter(w=>!w.linked_project_id);if(!free.length)return toast('没有可关联的工作流（全部已关联到项目）');modal('关联已有工作流',[{name:'wid',label:'工作流',options:free.map(w=>[String(w.id),w.name+' · '+(w.active?'已启用':'未启用')])}],async d=>{await api(`/n8n/workflows/${d.wid}/link`,{project_id:selected});await load()})}));for(const w of list){const x=make('div',undefined,'task');add(x,make('b',w.name),make('p',`#${w.id} · ${w.active?'已启用':'未启用'} · 节点 ${w.nodes} 个`+(w.webhook?` · Webhook：/webhook/${w.webhook.path}`:' · 无 Webhook 触发器（直接执行未接入）')+(w.error?` · 读取失败：${w.error}`:''),'muted'));const a=make('div',undefined,'row');if(w.active)a.append(button('停用',async()=>{await api(`/n8n/workflows/${w.id}/deactivate`,{project_id:selected});await load()}));else a.append(button('启用',async()=>{await api(`/n8n/workflows/${w.id}/activate`,{project_id:selected});await load()}));if(w.webhook)a.append(button('触发执行',()=>n8nTrigger(w)));else a.append(button('触发执行',()=>toast('该工作流没有 Webhook 触发器，无法从 ONE-OS 直接执行（n8n 公共 API 2.8.4 没有直接运行接口）')));a.append(button('保存为模板',()=>modal('保存为工作流模板',[{name:'name',label:'模板名称',max:180},{name:'description',label:'模板说明',long:true,max:2000}],async d=>{await api('/n8n/templates',{...d,source_workflow_id:String(w.id),project_id:selected});await load()})));a.append(button('删除',()=>modal('删除工作流',[{name:'confirm',label:'输入 DELETE 确认删除（n8n 中的工作流将被删除）'}],async d=>{if(d.confirm!=='DELETE')throw Error('请输入 DELETE 确认');await api(`/n8n/workflows/${w.id}?project_id=${selected}`,undefined,'DELETE');await load()})));a.append(button('取消关联',async()=>{await api(`/n8n/workflows/${w.id}/unlink`,{project_id:selected});await load()}));add(x,a,n8nDetailBox(w),n8nExecBox(w));s.append(x)}s.append(n8nTemplateBox());const evs=(n8nEvents&&n8nEvents.events)||[];const fails=evs.filter(e=>e.kind==='trigger_failed');if(fails.length){add(s,make('p','失败通知','muted'));for(const f of fails)s.append(make('p',`${f.created} · ${f.detail}`,'pre'))}return s}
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
function opsPanel(title,caption){
  const header=add(make('div',undefined,'panel-header'),make('h2',title,'panel-title'));
  if(caption)header.append(make('span',caption,'panel-sub'));
  return add(make('article',undefined,'glass-panel panel operations-panel'),header);
}
function opsHeader(name,title,subtitle){
  const header=make('section',undefined,'page-hero flow-hero ops-heading');
  const text=add(make('div'),make('div','ONE OS 壹号 · '+name,'hero-kicker'),
    make('h1',title,'hero-title'),make('p',subtitle,'hero-sub'));
  const actions=make('div',undefined,'hero-actions');
  if(selected)actions.append(projectPicker());
  else actions.append(button('＋ 新建项目',newProject,'btn-primary'));
  actions.append(button('刷新数据',load,'btn-secondary'));
  return add(header,text,actions);
}
function statusLine(name,value,caption){
  const line=make('div',undefined,'service-row');
  add(line,make('span',name),make('strong',value,'mono'));
  if(caption)line.append(make('small',caption,'muted'));
  return line;
}
function budgetSummary(){
  const panel=opsPanel('Token 预算','按预算计数器');
  function meter(label,budget){
    panel.append(statusLine(label,budget?budget.used+' / '+budget.total:'未读取到预算'));
    if(budget)panel.append(progress(Math.min(budget.used,budget.total),budget.total));
  }
  meter('全局',cockpitBudget(overview.stats?.budget));
  if(selected){
    const raw=projectBudgetData?.project_id===selected?projectBudgetData:
      overview.budgets?.find(b=>b.project_id===selected);
    meter('项目 #'+selected,cockpitBudget({used:raw?.used,total:raw?.budget_total}));
  }
  return add(panel,make('small','用量账本与预算计数器独立统计。','muted'));
}
function serviceSummary(){
  const checks=opsPanel('接口与接入状态','配置不等于运行可用');
  const i=overview.integration||{};
  const describe=(key,expected)=>key===expected?'已配置':key==='not_connected'?'未接入':'状态未知';
  return add(checks,statusLine('AI 模型网关',describe(i.ai,'enabled')),
    statusLine('融合总机',describe(i.switchboard,'fused')),
    statusLine('Microsoft Agent Framework',mafLabel()),
    statusLine('Codex',codexLabel()),statusLine('n8n',n8nLabel()));
}
function resourceLedger(){
  const t=costsData?.total;
  if(!isCount(t?.calls)||!t.calls||!isCount(t.prompt_tokens)||!isCount(t.completion_tokens))return null;
  const total=t.prompt_tokens+t.completion_tokens;
  return isCount(total)?{...t,total}:null;
}
function resources(){
  const box=make('div',undefined,'browse-sections');
  const ledger=resourceLedger();
  const budget=cockpitBudget(overview.stats?.budget);
  const cards=make('div',undefined,'grid grid-6');
  const entries=list=>Array.isArray(list)?list.length:'—';
  add(cards,browseKpi('模型目录',entries(modelsList?.models),'服务返回的条目','layers'),
    browseKpi('调用次数',ledger?.calls??'—','账本记录','network'),
    browseKpi('Token 用量',ledger?.total??'—','输入 + 输出','resources'),
    browseKpi('全局预算',budget?budget.percent+'%':'—','已用占比','target'),
    browseKpi('项目资料',entries(detail?.assets),'当前项目','projects'),
    browseKpi('部署目标',entries(deploysData?.targets),'当前项目','rocket'));
  const split=opsPanel('Token 分类统计','全部账本记录');
  if(ledger)split.append(browseRing([['输入',ledger.prompt_tokens],['输出',ledger.completion_tokens]],ledger.total,'Token'));
  else split.append(make('p','暂无可核实的用量记录','muted'));
  const trend=buildTrend(null);
  const grid=add(make('div',undefined,'resource-grid'),trend,split,serviceSummary());
  const environment=opsPanel('当前项目部署记录','不是生产探活');
  if(selected&&Array.isArray(deploysData?.targets)){
    const targets=deploysData.targets;
    for(const target of targets)environment.append(statusLine(target.name,target.status||'状态未知',target.kind));
    if(!targets.length)environment.append(make('p','当前项目未登记部署目标','muted'));
  }else environment.append(make('p',selected?'部署信息暂不可用':'请先选择项目','muted'));
  environment.append(button('前往项目部署中心',()=>openModule('项目中心'),'btn-secondary'));
  return add(box,opsHeader('资源中台','模型、接口与资源用量','按项目管理资料与部署，核对全局用量和预算。'),
    cards,grid,add(make('div',undefined,'grid grid-2'),budgetSummary(),environment));
}
function costs(){
  const panel=opsPanel('用量账本','统计 Token，不换算金额');
  if(!resourceLedger())return add(panel,make('p',costsData?'未读到可统计的调用记录':'读取账本失败，请刷新重试','muted'));
  const tabs=make('div',undefined,'pill-tabs');
  const block=make('div');
  const renderGroup=(name,obj,active)=>{
    for(const button of tabs.children)button.setAttribute('aria-pressed',String(button===active));
    if(!isRecord(obj))return block.replaceChildren(make('p','此项明细暂不可用','muted'));
    const table=browseTable([name,'调用次数','输入 Token','输出 Token','合计 Token'],'账本分布');
    for(const [key,item] of Object.entries(obj)){
      const {calls,prompt_tokens:input,completion_tokens:output}=item||{};
      const amount=n=>make('td',isCount(n)?n:'—','mono');
      table.body.append(add(make('tr'),make('td',key),amount(calls),amount(input),amount(output),
        amount(isCount(input)&&isCount(output)?input+output:null)));
    }
    block.replaceChildren(table.body.children.length?table.node:make('p','没有明细记录','muted'));
  };
  for(const [name,key] of [['按模型','by_model'],['按天','by_day'],['按项目','by_project']]){
    const tab=button(name,()=>renderGroup(name,costsData[key],tab),'pill-tab');
    tabs.append(tab);
    if(key==='by_model')renderGroup(name,costsData[key],tab);
  }
  return add(panel,tabs,block);
}
function cockpitMetric(title,value,caption,icon,target,percent){
  const card=button('',()=>openModule(target),'glass-panel kpi-card card-interactive');
  add(card,add(make('span',undefined,'kpi-head'),make('span',title),add(make('span',undefined,'kpi-icon'),osIcon(icon))),
    make('strong',value,'kpi-value tabular'),make('span',caption,'kpi-meta'));
  if(percent!=null){
    const fill=make('span',undefined,'progress-fill');
    fill.style.width=Math.min(100,percent)+'%';
    card.append(add(make('span',undefined,'progress-track'),fill));
  }
  return card;
}

function charts(st){
  const {counts,total}=cockpitDistribution(st.tasks_by_status);
  const budget=cockpitBudget(st.budget);
  const count=key=>counts.get(key)||0;
  const projects=isCount(st.projects)?st.projects:'—';
  const completed=count('done'),rate=total?Math.round(completed/total*1000)/10:null;
  const cards=make('div',undefined,'grid grid-6 cockpit-metrics');
  cards.setAttribute('aria-label','全局任务与预算');
  add(cards,
    cockpitMetric('Token 预算已用',budget?budget.used.toLocaleString('zh-CN'):'—',
      budget?'配额 '+budget.total.toLocaleString('zh-CN')+' · '+budget.percent+'%':'预算未配置或不可用',
      'layers','资源中心',budget?.percent),
    cockpitMetric('执行中',count('running'),'待领取 '+count('ready')+' 项','target','任务调度'),
    cockpitMetric('已验收占比',rate==null?'—':rate+'%',completed+' / '+total+' 项任务','tasks','项目中心',rate),
    cockpitMetric('项目总数',projects,'全部项目 · 含空项目','projects','项目中心'),
    cockpitMetric('待审核',count('review'),'已升级 '+count('escalated')+' 项','shield','任务调度'),
    cockpitMetric('待人工处理',count('blocked'),'仅统计受阻任务','alert','任务调度'));
  const s=make('article',undefined,'glass-panel panel cockpit-distribution');
  s.dataset.total=String(total);
  s.append(add(make('div',undefined,'panel-header'),make('h2','任务状态分布','panel-title'),
    make('span','项目 '+projects+' 个 · 任务 '+total+' 个','panel-sub')));
  const colors={pending:'#687ea3',ready:'#60a5fa',running:'#22d3ee',review:'#fbbf24',
    done:'#22c58e',escalated:'#fb7185',blocked:'#fb923c',archived:'#a78bfa'};
  const ring=add(make('div',undefined,'count-ring'),add(make('div'),make('b',total),make('small','总任务数')));
  ring.setAttribute('aria-hidden','true');
  const legend=make('div',undefined,'donut-legend');
  let from=0;
  const slices=[];
  for(const key of taskStateKeys(counts.keys())){
    const value=count(key),color=Object.hasOwn(colors,key)?colors[key]:'#b8c9e0';
    if(value){
      const to=from+value/total*100;
      slices.push(color+' '+from+'% '+to+'%');
      from=to;
    }
    const item=make('div',undefined,'legend-row');
    item.style.borderLeft='3px solid '+color;
    add(item,make('span',taskStatusLabel(key)),
      make('small',total?Math.round(value/total*100)+'%':'—'),make('b',value,'mono'));
    legend.append(item);
  }
  if(slices.length)ring.style.background='conic-gradient('+slices.join(',')+')';
  s.append(add(make('div',undefined,'donut-wrap'),ring,legend));
  return add(make('div',undefined,'cockpit-pair'),cards,s);
}

function deployKindName(k){return {static:'静态网站',python:'Python 服务',n8n_workflow:'n8n 工作流',self:'ONE-OS 自身'}[k]||k}
function deployStatusName(s){return {created:'已创建',running:'部署中',awaiting_authorization:'等待授权',awaiting_verification:'等待重启验证',success:'成功',failed:'失败',rolled_back:'已回滚'}[s]||s}
function deployPublicUrl(port){const base=deploysData&&deploysData.public_base;return base?base+'/deploy/'+port+'/':null}
function deployPublicUrlFromLocal(url){if(!url)return url;const m=/^http:\/\/127\.0\.0\.1:(\d+)\//.exec(url);if(!m)return url;return deployPublicUrl(m[1])||url}
async function pollRun(rid){for(let i=0;i<90;i++){await new Promise(r=>setTimeout(r,2000));try{const r=await api(`/projects/${selected}/deploys/runs/${rid}`);if(['success','failed','rolled_back'].includes(r.status))break;if(['awaiting_authorization','awaiting_verification'].includes(r.status))break}catch(e){/* 重启期间短暂断开，重试 */}}await load()}
function runStepsBox(run){const d=make('details');d.append(make('summary','查看 9 步记录与证据'));const box=make('div');d.append(box);d.addEventListener('toggle',async()=>{if(!d.open||box.dataset.done)return;box.dataset.done='1';try{const r=await api(`/projects/${selected}/deploys/runs/${run.id}`);const steps=JSON.parse(r.steps_json||'[]');if(!steps.length)box.append(make('p','暂无步骤记录','muted'));for(const s of steps)box.append(make('p',(s.status==='pass'?'✓ ':s.status==='fail'?'✗ ':'… ')+s.name+' — '+s.detail,'pre'));const ev=JSON.parse(r.evidence_json||'{}');if(ev.prod_url)box.append(make('p','生产地址：'+(deployPublicUrl(run.port)||ev.prod_url)+(deployPublicUrl(run.port)?'（本地：'+ev.prod_url+'）':''),'pre'));if(ev.backup_path)box.append(make('p','备份点：'+ev.backup_path,'pre'));if(ev.files&&ev.files.length)box.append(make('p','文件：'+ev.files.join(', '),'pre'))}catch(err){box.append(make('p','读取失败：'+err.message,'muted'))}});return d}
function dispatchPanel(){const s=panel('自动派单 · 一句话组织相关部门');add(s,make('p','输入一句话指令，自动执行完整流程：规划 → Codex 动手 → 程序跑测试验收 → 另一个模型独立复核 → 交付。失败的任务可以续跑。','muted'));if(projectBudgetData){const b=projectBudgetData;add(s,make('p',`当前项目预算：已用 ${b.used} / 总额 ${b.budget_total} token（剩余 ${b.remaining}）· 成本账本已记 ${b.ledger_used}（无项目归属 ${b.ledger_unknown}）`,'muted'));s.append(button('调整项目预算',()=>modal('调整项目预算 · 当前项目',[{name:'budget_total',label:'预算总额 token（1000~500000，不可低于已用）',type:'number',value:String(b.budget_total)}],async d=>{await api('/projects/'+selected+'/budget',{budget_total:parseInt(d.budget_total,10)});toast('项目预算已更新');await load()})))}const row=make('div',undefined,'row'),ins=make('input');ins.placeholder='一句话指令，例如：做一个团队值班表静态页';ins.maxLength=500;const bud=make('input');bud.type='number';bud.value='150000';bud.title='初始预算 token（默认 150000；可能按引擎预算规则追加）';const chk=make('input');chk.type='checkbox';chk.title='勾选后仅在本次授权有效时自动上线；不勾选须手动授权';const b=make('button','开始自动派单','primary');add(row,ins,bud,chk,make('span','网站自动部署'),b);s.append(row);b.onclick=async()=>{if(!ins.value.trim())return toast('先输入一句话指令');b.disabled=true;try{const r=await api('/dispatch',{instruction:ins.value,budget_tokens:parseInt(bud.value||'150000',10),auto_deploy:chk.checked});toast('派单已启动：项目 #'+r.project_id+'（模板 '+r.template+'）');ins.value='';await load()}catch(e){toast(e.message);b.disabled=false}};const runs=(dispatchData&&dispatchData.runs)||[];if(!runs.length)s.append(make('p',dispatchData?'暂无派单记录':'派单记录读取失败，可刷新重试','muted'));for(const r of runs.slice(0,8)){const x=make('div',undefined,'task');add(x,make('b','#'+r.id+' · '+r.instruction),make('p',dispatchStatus[r.status]+' · 模板 '+r.template+' · 已用 '+r.used_tokens+' / 上限 '+r.budget_tokens+' token'+(r.error?' · '+r.error:''),'muted'));if(r.deliver_url){const pub=deployPublicUrlFromLocal(r.deliver_url);const a=make('a',pub);a.href=pub;a.target='_blank';x.append(make('p','交付地址：'),a)}if(resumableDispatchStatuses.includes(r.status))x.append(button('续跑',async()=>{
  if(r.status==='stopped_budget'||Number(r.used_tokens)>=Number(r.budget_tokens)){
    const used=Number(r.used_tokens||0);
    return modal('续跑派单 #'+r.id,[{name:'budget_tokens',type:'number',label:'新累计上限（不是追加量）。已用 '+used+' token；提交后可能同步提高项目预算，引擎仍按原规则追加。'}],async d=>{
      const raw=String(d.budget_tokens??'').trim(),n=Number(raw);
      if(!/^\d+$/.test(raw)||!Number.isSafeInteger(n)||n<1000||n<=used)throw Error('请输入不少于 1000 且大于已用 '+used+' 的整数');
      await api('/dispatch/runs/'+r.id+'/resume',{budget_tokens:n});
    });
  }
  try{await api('/dispatch/runs/'+r.id+'/resume',{});await load()}catch(e){toast(e.message)}
}));if(r.status==='running')x.append(button('取消',async()=>{await api('/dispatch/runs/'+r.id+'/cancel',{});await load()}));const d=make('details');d.append(make('summary','查看派单步骤'));const box=make('div');d.append(box);d.addEventListener('toggle',async()=>{if(!d.open||box.dataset.done)return;box.dataset.done='1';try{const rr=await api('/dispatch/runs/'+r.id);if(!rr.steps.length)box.append(make('p','暂无步骤记录','muted'));for(const st of rr.steps)box.append(make('p',(st.status==='ok'?'✓ ':st.status==='error'?'✗ ':'… ')+st.step+' — '+st.detail+(st.tokens?'（'+st.tokens+' token）':''),'pre'))}catch(err){box.append(make('p','读取失败：'+err.message,'muted'))}});x.append(d);s.append(x)}return s}
function deployPanel(){const s=panel('部署中心 · 统一部署');if(!deploysData)return add(s,make('p','部署数据读取失败','muted'));if(!selected)return add(s,make('p','先创建或选择项目','muted'));const lim=deploysData.limits;add(s,make('p',`部署根目录 ${deploysData.deploy_root} · 每服务 CPU ${lim.cpu_quota} / 内存 ${lim.memory_max} · 端口 ${lim.port_range[0]}-${lim.port_range[1]} · 运行器 ${lim.runner==='systemd'?'systemd（服务隔离）':'本地测试进程'} · n8n ${deploysData.n8n_configured?'已连接':'未接入（工作流部署不可用）'}`,'muted'));add(s,make('p','受保护路径禁止覆盖：Room 3 / Room 4 / live store / ONE-OS 代码。普通部署不能覆盖这些路径；ONE-OS 自身部署是例外，只更新 ONE-OS 自己的代码。','muted'));const pol=deploysData.policy||{auto_deploy:false};const polActive=!!(pol.auto_deploy&&!pol.revoked);const polScope=pol.scope&&pol.scope!=='project'?('仅 '+pol.scope):'项目级';const polExp=pol.expires_at?(' · 有效期至 '+pol.expires_at):' · 无过期';add(s,make('p','预授权：'+(polActive?('已开启（'+polScope+polExp+'；新部署自动通过第 7 步，ONE-OS 自身部署也一样；出问题可回滚到上一个版本）'):'未开启（每次部署到第 7 步需手动授权）')+(pol.revoked?' · 已撤销':''),'muted'));s.append(button(polActive?'关闭预授权':'开启预授权',()=>modal(polActive?'关闭部署预授权':'开启部署预授权',[{name:'confirm',label:'输入 YES 确认'}],async d=>{if(d.confirm!=='YES')throw Error('请输入 YES 确认');await api(`/projects/${selected}/deploys/policy`,{auto_deploy:!polActive});await load()})));if(polActive)s.append(button('撤销预授权',()=>modal('撤销部署预授权',[{name:'confirm',label:'输入 YES 确认撤销（撤销后每次部署需手动授权）'}],async d=>{if(d.confirm!=='YES')throw Error('请输入 YES 确认');await api(`/projects/${selected}/deploys/policy/revoke`,{});await load()})));s.append(button('＋ 新建部署目标',()=>{const assets=(detail&&detail.assets)||[];if(!assets.length)return toast('先在资源中心上传资料文件作为部署源（zip 或单个文件）');modal('新建部署目标',[{name:'name',label:'目标名称',max:100},{name:'kind',label:'类型',options:[['static','静态网站（zip 或 .html）'],['python','Python 服务（app.py / main.py，监听 $PORT）'],['n8n_workflow','n8n 工作流（工作流 JSON）'],['self','ONE-OS 自身（zip 内含 src/ 目录，遵循预授权）']]},{name:'source_asset_id',label:'部署源文件',options:assets.map(a=>[String(a.id),a.name])}],async d=>{await api(`/projects/${selected}/deploys`,{kind:d.kind,name:d.name,source_asset_id:Number(d.source_asset_id)});await load()})}));const targets=deploysData.targets||[];if(!targets.length)s.append(make('p','暂无部署目标','muted'));for(const t of targets){const x=make('div',undefined,'task');const runs=(deploysData.runs||[]).filter(r=>r.target_id===t.id);const last=runs[0];add(x,make('b',t.name+' · '+deployKindName(t.kind)),make('p',`端口 ${t.port} · ${t.target_path} · ${deployStatusName(t.status)}`+(last?` · 最近：${last.version} ${deployStatusName(last.status)}`:''),'muted'));if(last&&last.evidence_json){try{const ev=JSON.parse(last.evidence_json);if(ev.prod_url){const pub=deployPublicUrl(t.port);const a=make('a',pub||ev.prod_url);a.href=pub||ev.prod_url;a.target='_blank';x.append(make('p','交付地址：'),a)}}catch(e){}}const a=make('div',undefined,'row');a.append(button('部署',async()=>{const r=await api(`/projects/${selected}/deploys/${t.id}/run`,{});toast('部署已开始：'+r.version);pollRun(r.run_id)}));if(last)a.append(button('查看记录',()=>{const d=make('details');d.open=true;d.append(runStepsBox(last));x.append(d)}));add(x,a);s.append(x)}const runs=(deploysData.runs||[]).slice(0,8);if(runs.length){add(s,make('p','最近部署记录','muted'));for(const r of runs){const x=make('div',undefined,'task');const t=targets.find(z=>z.id===r.target_id);add(x,make('b',(t?t.name:'目标 '+r.target_id)+' · '+r.version),make('p',deployStatusName(r.status)+' · '+r.created+(r.finished?' → '+r.finished:''),'muted'));const a=make('div',undefined,'row');if(r.status==='awaiting_authorization')a.append(button('手动授权并继续部署',async()=>{await api(`/projects/${selected}/deploys/runs/${r.id}/authorize`,{});pollRun(r.id)}));if(['success','failed'].includes(r.status)){try{const ev=JSON.parse(r.evidence_json||'{}');if(ev.backup_path)a.append(button('回滚到备份点',()=>{const bp=ev.backup_path;modal('回滚到备份点 · '+r.version+'（备份点 '+bp+'）',[{name:'confirm',label:'输入 YES 确认回滚（当前线上代码将被备份点覆盖并重启服务）'}],async d=>{if(d.confirm!=='YES')throw Error('请输入 YES 确认');const n=await api(`/projects/${selected}/deploys/runs/${r.id}/rollback`,{});toast(n.note)})}))}catch(e){}}add(x,a,runStepsBox(r));s.append(x)}}return s}
function renderIntegration(integration){
  const ai=integration.ai==='enabled'?'已配置（单次调用）':integration.ai==='not_connected'?'未连接':'未知';
  const n8n=new Map([['connected','已连接'],['not_configured','未接入'],['error','未连接']]).get(integration.n8n)||'未知';
  $('integration').textContent=`AI：${ai} / n8n：${n8n}`;
}

function projectButtons(projects){
  return projects.map(p=>{
    const b=button('',()=>choose(p.id),'proj '+(p.id===selected?'selected':''));
    b.setAttribute('aria-pressed',String(p.id===selected));
    if(!isCount(p.done)||!isCount(p.total)||p.done>p.total)
      return add(b,make('b',p.name),make('small','进度未知'));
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
    const by=new Map();
    for(const task of projectDetail?.tasks||[])by.set(task.status,(by.get(task.status)||0)+1);
    for(const st of taskStateKeys(by.keys())){
      add(q,add(make('div',undefined,'row'),make('span',taskStatusLabel(st)),make('b',by.get(st)||0,st)));
    }
  }
  const ev=panel('执行时间线');
  for(const e of projectDetail?.events||[]){
    const row=make('div',undefined,'event');
    add(ev,add(row,make('small',e.created+' UTC'),make('div',e.body)));
  }
  $('right').replaceChildren(k,q,ev);
}

const TASK_POLL_MS=10000;
let projectTimer=null, projectRevision=0, projectRefresh=null, taskChannel=null;
const isTaskView=()=>view==='项目中心'||view==='任务调度';
const isBrowsePage=()=>isTaskView()||['组织管理','知识经验','资源中心','系统设置','系统迭代'].includes(view);
const trackTaskView=()=>view==='总览'||isTaskView();
function setTaskSync(state){
  const badge=$('task-sync');if(!badge)return;
  const labels={loading:'正在同步任务…',synced:'任务已同步',pending:'有更新待显示（请收起历史或移开焦点）',stale:'任务未同步（保留上次数据）',locked:''};
  badge.textContent=labels[state]||'';
  badge.hidden=!badge.textContent;
  badge.dataset.state=state;
  const banner=$('flow-sync');
  if(banner){banner.textContent=badge.textContent;banner.dataset.state=state;}
}
function notifyTaskChange(){try{taskChannel?.postMessage('task-changed')}catch{}}
function refreshVisibleTasks(){
  if(accessLocked||document.hidden||!trackTaskView())return;
  if(view==='总览'){if(dashboard)refreshDashboard();else load();return;}
  if(overview)refreshProjectViews();else load();
}
function scheduleProjectRefresh(){
  if(accessLocked||!isTaskView()||projectTimer!=null)return;
  projectTimer=setTimeout(()=>{
    projectTimer=null;scheduleProjectRefresh();
    if(!document.hidden)refreshVisibleTasks();
  },TASK_POLL_MS);
}
function stopProjectRefresh(){
  if(projectTimer!=null)clearTimeout(projectTimer);
  projectTimer=null;invalidateProjectRefresh();
}
function invalidateProjectRefresh(){
  projectRevision++;projectRefresh?.controller.abort();projectRefresh=null;
}
// Project summaries report accepted and total task counts only. Do not
// infer delivery, priority, due dates, risk or financial amounts from them.
const projectFilters={phase:'全部',query:''};
let taskFilters=null;
function projectPhase(project){
  const {done,total}=project;
  if(!isCount(done)||!isCount(total)||done>total)return '统计未知';
  if(!total)return '暂无任务';
  return done===total?'全部验收':done?'部分验收':'尚未验收';
}
function safeState(key){
  return Object.hasOwn(status,key)?key:'muted';
}
function departmentName(key){
  const names=overview?.departments;
  return names&&Object.hasOwn(names,key)?names[key][0]:key||'未分配';
}
function browseKpi(title,value,caption,icon){
  const main=make('article',undefined,'glass-panel kpi-card');
  const label=add(make('div',undefined,'kpi-head'),make('span',title));
  if(icon)label.append(add(make('span',undefined,'kpi-icon'),osIcon(icon)));
  return add(main,label,make('strong',value,'kpi-value tabular'),make('span',caption,'kpi-meta'));
}
function browseTable(headers,label){
  const table=make('table',undefined,'data-table');
  table.setAttribute('aria-label',label);
  const body=make('tbody');
  const row=make('tr');
  for(const title of headers){
    const head=make('th',title);
    head.scope='col';
    row.append(head);
  }
  add(table,add(make('thead'),row),body);
  return {body,node:add(make('div',undefined,'table-wrap'),table)};
}
function browseRing(segments,total,unit){
  const legend=make('div',undefined,'donut-legend');
  const ring=add(make('div',undefined,'count-ring'),add(make('div'),make('b',total),make('small',unit)));
  const colors=['#22d3ee','#3b82f6','#4ade80','#818cf8','#fbbf24','#fb7185','#f97316','#64748b'];
  const slices=[];
  let from=0;
  segments.forEach(([label,n],idx)=>{
    const color=colors[idx%colors.length];
    if(n&&total){
      const to=from+100*n/total;
      slices.push(color+' '+from+'% '+to+'%');
      from=to;
    }
    const line=make('div',undefined,'legend-row');
    line.style.borderLeft='3px solid '+color;
    legend.append(add(line,make('span',label),make('b',n,'mono')));
  });
  if(slices.length)ring.style.background='conic-gradient('+slices.join(',')+')';
  return add(make('div',undefined,'donut-wrap'),ring,legend);
}
function projectPicker(){
  const picker=make('select',undefined,'os-select');
  picker.setAttribute('aria-label','切换当前项目');
  for(const project of overview.projects){
    const option=make('option','#'+project.id+' · '+project.name);
    option.value=String(project.id);
    option.selected=project.id===selected;
    picker.append(option);
  }
  picker.addEventListener('change',()=>openProjectInView(Number(picker.value)));
  return picker;
}
function browseHeader(){
  const projects=view==='项目中心';
  const hero=make('section',undefined,'page-hero flow-hero');
  hero.id='flow-hero';
  hero.dataset.liveSnapshot=JSON.stringify(overview.projects.map(p=>[p.id,p.name]));
  const current=overview.projects.find(p=>p.id===selected);
  const actions=make('div',undefined,'hero-actions');
  if(current)actions.append(projectPicker());
  add(actions,button('＋ 新建项目',newProject,'btn-primary'),
    button(projects?'进入任务中台':'项目枢纽',()=>openModule(projects?'任务调度':'项目中心'),'btn-secondary'));
  if(current)add(actions,button('上传资料',upload,'btn-ghost-xs'),button('录入经验',newKnowledge,'btn-ghost-xs'));
  const title=make('div');
  add(title,make('div',projects?'ONE OS 壹号 · 项目枢纽':'ONE OS 壹号 · 任务中台','hero-kicker'),
    make('h1',projects?'项目进度与验收':'任务调度与审核','hero-title'),
    make('p',current?'当前项目 · #'+current.id+' '+current.name:'请先新建项目','hero-sub'));
  const sync=make('span',$('task-sync').textContent,'flow-sync');
  sync.id='flow-sync';
  title.append(sync);
  return add(hero,title,actions);
}
function openProjectInView(id){
  if(accessLocked||!overview||!isBrowsePage()||!isCount(id)||id===selected)return;
  if(!overview.projects.some(p=>p.id===id))return toast('该项目已不在列表，请刷新');
  stopProjectRefresh();
  selectProject(id);
  overview=null;
  $('main').replaceChildren(make('p','正在读取当前项目…','muted'));
  renderRight(null,make('p','正在读取…','muted'));
  if(isTaskView())setTaskSync('loading');
  return load();
}
function projectStatusPanel(){
  const s=make('article',undefined,'glass-panel panel project-current');
  s.id='project-live-tasks';
  s.dataset.liveSnapshot=JSON.stringify(detail?.tasks||[]);
  const tasks=detail?.tasks||[];
  add(s,add(make('div',undefined,'panel-header'),make('h2','当前项目任务','panel-title'),
    make('span','合计 '+tasks.length+' 项','panel-sub')));
  if(!tasks.length)return add(s,make('p','当前没有任务','muted'));
  const list=make('div',undefined,'current-task-links');
  for(const task of tasks){
    const entry=button('',()=>revealTask(task.id),'chat-item');
    add(entry,make('span','#'+task.id+' · '+task.title),make('span',taskStatusLabel(task.status),safeState(task.status)));
    list.append(entry);
  }
  return add(s,list);
}
function projectListPanel(){
  const container=make('div',undefined,'browse-sections');
  container.id='project-live-list';
  container.dataset.liveSnapshot=JSON.stringify(overview.projects);
  const projects=overview.projects;
  const totals=new Map([['尚未验收',0],['部分验收',0],['全部验收',0],['暂无任务',0]]);
  let accepted=0,tasks=0;
  const rows=projects.map(p=>{
    const phase=projectPhase(p);
    totals.set(phase,(totals.get(phase)||0)+1);
    if(phase!=='统计未知'){accepted+=p.done;tasks+=p.total;}
    return {p,phase};
  });
  const cards=make('div',undefined,'grid grid-5');
  const known=!totals.has('统计未知');
  const percent=tasks&&known?Math.round(accepted/tasks*1000)/10:null;
  add(cards,browseKpi('全部项目',projects.length,'含空项目','projects'),
    browseKpi('任务总数',known?tasks:'—','全部项目','tasks'),
    browseKpi('已验收',known?accepted:'—','按任务计','shield'),
    browseKpi('验收占比',percent==null?'—':percent+'%','已验收 / 全部任务','target'),
    browseKpi('全部验收',totals.get('全部验收'),'不含空项目','layers'));
  const primary=make('article',undefined,'glass-panel panel');
  const controls=make('div',undefined,'panel-header');
  const tabs=make('div',undefined,'pill-tabs');
  const search=make('input',undefined,'os-input');
  search.type='search';
  search.placeholder='项目名称或编号';
  search.value=projectFilters.query;
  search.setAttribute('aria-label','搜索项目名称或编号');
  const result=make('span',undefined,'panel-sub');
  const table=browseTable(['项目名称','验收状态','任务进度','创建时间 · UTC','操作'],'项目进度');
  const empty=make('p','没有符合条件的项目','muted');
  for(const {p,phase} of rows){
    const tr=make('tr');
    const name=add(make('td'),make('strong',p.name),make('small','#'+p.id,'mono'));
    const color=phase==='全部验收'?'ok':phase==='部分验收'?'info':'muted';
    const metric=make('td');
    if(phase==='统计未知')metric.textContent='—';
    else add(metric,make('span',p.done+' / '+p.total,'mono'),progress(p.done,p.total));
    const choose=button(p.id===selected?'当前项目':'切换',()=>openProjectInView(p.id),'btn-ghost-xs');
    choose.disabled=p.id===selected;
    if(choose.disabled)tr.className='current-record';
    add(tr,name,add(make('td'),make('span',phase,'badge badge-'+color)),metric,
      make('td',p.created?.slice(0,16)||'—','mono'),add(make('td'),choose));
    table.body.append(tr);
  }
  if(!totals.has(projectFilters.phase))projectFilters.phase='全部';
  function apply(){
    const query=projectFilters.query.trim().toLocaleLowerCase();
    let count=0;
    rows.forEach(({p,phase},i)=>{
      const show=(projectFilters.phase==='全部'||projectFilters.phase===phase)&&
        ('#'+p.id+' '+p.name).toLocaleLowerCase().includes(query);
      table.body.children[i].hidden=!show;
      if(show)count++;
    });
    for(const tab of tabs.children)tab.setAttribute('aria-pressed',String(tab.textContent===projectFilters.phase));
    empty.hidden=count>0;
    result.textContent='显示 '+count+' / '+rows.length+' 个项目';
  }
  for(const phase of ['全部',...totals.keys()])tabs.append(button(phase,()=>{projectFilters.phase=phase;apply()},'pill-tab'));
  search.addEventListener('input',()=>{projectFilters.query=search.value;apply()});
  add(primary,add(controls,tabs,search),table.node,empty,result);
  apply();
  const sidebar=make('article',undefined,'glass-panel panel acceptance-breakdown');
  add(sidebar,make('h2','项目验收分布','panel-title'),browseRing([...totals],projects.length,'项目总数'),
    make('p','按任务验收记录统计，不代表已部署或交付。','panel-sub'));
  return add(container,cards,add(make('div',undefined,'project-browser'),primary,sidebar));
}
function taskQuery(){
  if(!taskFilters||taskFilters.pid!==selected)taskFilters={pid:selected,department:null,status:null,query:'',expanded:null};
  return taskFilters;
}
async function revealTask(id){
  if(accessLocked||!selected||!isCount(id))return;
  const pid=selected;
  const alreadyHere=view==='任务调度';
  taskFilters={pid,department:null,status:null,query:'',expanded:id};
  await openModule('任务调度');
  if(view!=='任务调度'||pid!==selected||accessLocked)return;
  if(alreadyHere)$('task-live-list')?.replaceWith(taskList());
  const link=$('show-task-'+id);
  if(!link)return toast('该任务未出现在当前项目，请刷新');
  link.scrollIntoView?.({block:'center'});
  link.focus?.({preventScroll:true});
}
function taskList(){
  const container=make('div',undefined,'browse-sections');
  container.id='task-live-list';
  const tasks=detail?.tasks||[],history=detail?.history||[];
  container.dataset.liveSnapshot=JSON.stringify([tasks,history]);
  if(!detail)return add(container,make('p','请先创建项目','muted'));
  const filters=taskQuery();
  const states=new Map(),departments=new Map();
  for(const task of tasks){
    states.set(task.status,(states.get(task.status)||0)+1);
    departments.set(task.dept,(departments.get(task.dept)||0)+1);
  }
  const count=key=>states.get(key)||0;
  const pipeline=make('div',undefined,'glass-panel pipeline-bar');
  pipeline.setAttribute('aria-label','各阶段当前任务数量');
  for(const key of ['pending','ready','running','review','done']){
    if(pipeline.children.length)pipeline.append(make('span','→','pipe-arrow'));
    pipeline.append(add(make('div',undefined,'pipe-step'),make('span',taskStatusLabel(key)),make('b',count(key),'mono')));
  }
  const cards=make('div',undefined,'grid grid-7');
  const ratio=tasks.length?Math.round(count('done')/tasks.length*1000)/10+'%':'—';
  add(cards,browseKpi('任务总览',tasks.length,'当前项目'),
    browseKpi('执行中',count('running'),'正在工作'),
    browseKpi('待审核',count('review'),'含各审核阶段'),
    browseKpi('待人工',count('blocked'),'受阻任务'),
    browseKpi('待上级处理',count('escalated'),'已升级'),
    browseKpi('已验收',count('done'),'任务数'),
    browseKpi('验收占比',ratio,'已验收 / 全部'));
  const queue=make('article',undefined,'glass-panel panel queue-pane');
  const owners=make('div',undefined,'chat-list');
  add(queue,make('h2','部门队列','panel-title'),owners);
  const board=make('article',undefined,'glass-panel panel task-browser');
  const tabs=make('div',undefined,'pill-tabs');
  const search=make('input',undefined,'os-input');
  search.type='search';
  search.value=filters.query;
  search.placeholder='任务名称、编号或执行人';
  search.setAttribute('aria-label',search.placeholder);
  const table=browseTable(['任务名称','所属部门','执行人','审核阶段','状态','详情'],'项目任务列表');
  const empty=make('p','没有符合条件的任务','muted');
  const result=make('span',undefined,'panel-sub');
  const rows=[];
  for(const t of tasks){
    const title=add(make('td'),make('strong',t.title),make('small','#'+t.id,'mono'));
    const color=({done:'ok',running:'info',review:'warn',blocked:'danger',escalated:'danger'})[t.status];
    const badge=make('span',taskStatusLabel(t.status),'badge badge-'+(typeof color==='string'?color:'muted'));
    const extra=make('td');
    extra.colSpan=6;
    const drawer=add(make('tr',undefined,'task-drawer'),extra);
    const toggle=button('查看',()=>{
      filters.expanded=filters.expanded===t.id?null:t.id;
      apply();
    },'btn-ghost-xs');
    toggle.id='show-task-'+t.id;
    drawer.id='task-drawer-'+t.id;
    toggle.setAttribute('aria-controls',drawer.id);
    const row=add(make('tr'),title,make('td',departmentName(t.dept)),make('td',t.assignee||'—'),
      make('td',t.review_stage?reviewStageName(t.review_stage):'—'),add(make('td'),badge),add(make('td'),toggle));
    add(table.body,row,drawer);
    rows.push({t,row,drawer,extra,toggle});
  }
  const deptButtons=new Map(),stateButtons=new Map();
  function apply(){
    const query=filters.query.trim().toLocaleLowerCase();
    let shown=0;
    for(const {t,row,drawer,extra,toggle} of rows){
      const show=(!filters.department||filters.department===t.dept)&&(!filters.status||filters.status===t.status)&&
        ('#'+t.id+' '+t.title+' '+(t.assignee||'')).toLocaleLowerCase().includes(query);
      const expanded=show&&filters.expanded===t.id;
      row.hidden=!show;
      drawer.hidden=!expanded;
      toggle.textContent=expanded?'收起':'查看';
      toggle.setAttribute('aria-expanded',String(expanded));
      if(expanded&&!extra.children.length)extra.append(taskDetails(t));
      if(!expanded&&extra.children.length)extra.replaceChildren();
      if(show)shown++;
    }
    for(const [dept,btn] of deptButtons)btn.setAttribute('aria-pressed',String(dept===filters.department));
    for(const [state,btn] of stateButtons)btn.setAttribute('aria-pressed',String(state===filters.status));
    empty.hidden=shown>0;
    result.textContent='显示 '+shown+' / '+tasks.length+' 项';
  }
  if(!departments.has(filters.department))filters.department=null;
  for(const dept of [null,...departments.keys()]){
    const btn=button('',()=>{filters.department=dept;apply()},'chat-item');
    add(btn,make('span',dept===null?'全部部门':departmentName(dept)),
      make('span',dept===null?tasks.length:departments.get(dept),'mono'));
    deptButtons.set(dept,btn);
    owners.append(btn);
  }
  if(!states.has(filters.status))filters.status=null;
  for(const key of [null,...taskStateKeys(states.keys()).filter(k=>states.has(k))]){
    const btn=button(key===null?'全部':taskStatusLabel(key),()=>{filters.status=key;apply()},'pill-tab');
    stateButtons.set(key,btn);
    tabs.append(btn);
  }
  search.addEventListener('input',()=>{filters.query=search.value;apply()});
  add(board,add(make('div',undefined,'panel-header'),make('h2','任务列表','panel-title'),search),tabs,table.node,empty,result);
  apply();
  const breakdown=make('article',undefined,'glass-panel panel acceptance-breakdown');
  add(breakdown,make('h2','任务状态分布','panel-title'),
    browseRing([...states].map(([key,n])=>[taskStatusLabel(key),n]),tasks.length,'任务总数'));
  const timeline=make('article',undefined,'glass-panel panel history-stream');
  timeline.append(make('h2','任务变更时间线 · UTC','panel-title'));
  const titles=new Map(tasks.map(t=>[t.id,t.title]));
  if(!history.length)timeline.append(make('p','当前项目暂无任务历史','muted'));
  for(const item of history.slice(0,8)){
    timeline.append(add(make('div',undefined,'event-entry'),make('span',undefined,'status-dot info'),
      make('span','#'+item.task_id+' · '+(titles.get(item.task_id)||'任务')+' · '+item.action),
      make('time',item.created||'时间未知')));
  }
  return add(container,pipeline,cards,add(make('div',undefined,'task-grid'),queue,board,breakdown),timeline);
}

function replaceLivePanel(id,draw,signature){
  const old=$(id);
  if(!old||old.dataset.liveSnapshot===signature)return true;
  // Don't remove the user's keyboard focus or their open review history.
  if(old.contains?.(document.activeElement)||[...(old.querySelectorAll?.('details')||[])].some(x=>x.open))return false;
  const node=draw();node.dataset.liveSnapshot=signature;old.replaceWith(node);return true;
}
async function refreshProjectViews(){
  if(accessLocked||!isTaskView()||!overview)return;
  if(projectRefresh?.current()){projectRefresh.followUp=true;return;}
  const pid=selected, page=view, rev=projectRevision, seq=sequence;
  const current=()=>!accessLocked&&projectRevision===rev&&sequence===seq&&view===page&&selected===pid;
  const controller=new AbortController();
  // One read per view context; bound a hung read without superseding healthy slow replies.
  projectRefresh?.controller.abort();
  const run={current,controller,followUp:false};
  projectRefresh=run;
  const deadline=setTimeout(()=>controller.abort(),30000);
  const get=path=>api(path,undefined,undefined,controller.signal);
  try{
    const [projects,next]=await Promise.all([get('/dashboard/projects'),pid==null?Promise.resolve(null):get('/projects/'+pid)]);
    if(!current())return;
    if(!projects||!Array.isArray(projects.projects)||(pid!=null&&(!next?.project||next.project.id!==pid)))throw Error('项目数据暂未就绪');
    const totalsChanged=JSON.stringify(overview.projects)!==JSON.stringify(projects.projects);
    overview={...overview,projects:projects.projects,templates:projects.templates||overview.templates};
    detail=next;
    // Replace task-only regions; never redraw chat, forms or the dispatch composer.
    if(totalsChanged)renderProjectSidebar(overview.projects);
    const rowsApplied=[
      replaceLivePanel('flow-hero',browseHeader,JSON.stringify(overview.projects.map(p=>[p.id,p.name]))),
      replaceLivePanel('project-live-list',projectListPanel,JSON.stringify(overview.projects)),
      replaceLivePanel('project-live-tasks',projectStatusPanel,JSON.stringify(next?.tasks||[])),
      replaceLivePanel('task-live-list',taskList,JSON.stringify([next?.tasks||[],next?.history||[]])),
    ];
    renderRight(detail);
    setTaskSync(rowsApplied.every(Boolean)?'synced':'pending');
  }catch{if(current())setTaskSync('stale')}
  finally{
    clearTimeout(deadline);
    controller.abort();
    if(projectRefresh===run){
      projectRefresh=null;
      if(run.followUp&&current()&&!document.hidden)refreshProjectViews();
    }
  }
}
try{
  if(typeof window.BroadcastChannel==='function'){
    taskChannel=new window.BroadcastChannel('one-os-task-update:'+apiBase);
    taskChannel.onmessage=e=>{if(e.data==='task-changed')refreshVisibleTasks()};
  }
}catch{}
window.addEventListener?.('online',refreshVisibleTasks);
window.addEventListener?.('offline',()=>{
  if(!trackTaskView()||accessLocked)return;
  invalidateProjectRefresh();if(dashboard)dashboard.revision++;
  setTaskSync('stale');
});
document.addEventListener?.('visibilitychange',()=>{if(!document.hidden)refreshVisibleTasks()});

// The six dashboard reads have independent lifetimes. Keep global counts
// separate from a selected project's feed (the feed can be truncated).
const isCount=n=>Number.isSafeInteger(n)&&n>=0;
const isRecord=value=>value!==null&&typeof value==='object'&&!Array.isArray(value);

function cockpitDistribution(byStatus){
  if(!isRecord(byStatus))throw Error('缺少任务统计');
  const counts=new Map(Object.entries(byStatus));
  let total=0;
  for(const [key,value] of counts){
    if(!key||!isCount(value)||!isCount(total+value))throw Error('任务统计格式错误');
    total+=value;
  }
  return {counts,total};
}

function cockpitBudget(raw){
  // The server uses {used:0,total:0} when there is no readable budget file.
  if(!isCount(raw?.used)||!isCount(raw?.total)||!raw.total)return null;
  return {used:raw.used,total:raw.total,percent:Math.round(raw.used/raw.total*100)};
}

// Costs are a separate ledger, not the budget counter. Missing days have no
// point; drawing them as zero or interpolating across gaps would invent data.
function ledgerWindow(byDay,days,now=Date.now()){
  const result=[];
  for(let i=days-1;i>=0;i--){
    const date=new Date(now-i*86400000).toISOString().slice(0,10);
    const entry=byDay[date];
    const value=isCount(entry?.prompt_tokens)&&isCount(entry.completion_tokens)
      &&isCount(entry.prompt_tokens+entry.completion_tokens)?entry.prompt_tokens+entry.completion_tokens:null;
    result.push({date,value});
  }
  return result;
}

function renderTrend(trend){
  if(!trend.byDay)return;
  const values=ledgerWindow(trend.byDay,trend.days);
  const observed=values.filter(p=>p.value!==null);
  if(!observed.length){
    trend.plot.replaceChildren(make('p','此时段未读到用量记录','muted'));
    return;
  }
  const peak=observed.reduce((best,p)=>p.value>best.value?p:best);
  const caption=make('p','峰值 '+peak.date.slice(5)+' · '+peak.value.toLocaleString('zh-CN')+
    ' Token · '+observed.length+' 天有记录','panel-sub');
  if(!document.createElementNS){trend.plot.replaceChildren(caption);return;}
  const graph=shape('svg',{class:'chart-svg',viewBox:'0 0 440 164',role:'img','aria-label':caption.textContent});
  const fill=shape('linearGradient',{id:'cost-fill',x1:0,y1:0,x2:0,y2:1});
  add(fill,shape('stop',{offset:'0%','stop-color':'#00d4ff','stop-opacity':.42}),
    shape('stop',{offset:'100%','stop-color':'#00d4ff','stop-opacity':.02}));
  graph.append(add(shape('defs',{}),fill));
  for(const y of [12,42,72,102,132])graph.append(shape('line',{x1:20,y1:y,x2:420,y2:y,
    stroke:'rgba(56,189,248,0.22)','stroke-dasharray':'3 4'}));
  let run=[];
  function finishLine(){
    if(run.length>1){
      const d='M'+run.map(p=>p.x+','+p.y).join(' L');
      graph.append(shape('path',{d:d+' L'+run.at(-1).x+',132 L'+run[0].x+',132 Z',fill:'url(#cost-fill)'}));
      graph.append(shape('path',{d,fill:'none',stroke:'#22d3ee','stroke-width':2.6,'stroke-linejoin':'round'}));
    }
    for(const {x,y,p} of run){
      const dot=shape('circle',{cx:x,cy:y,r:p===peak?4:2.7,fill:p===peak?'white':'#041024',stroke:'#22d3ee','stroke-width':1.5});
      const title=shape('title',{});
      title.textContent=p.date+' · '+p.value.toLocaleString('zh-CN')+' Token';
      graph.append(add(dot,title));
    }
    run=[];
  }
  values.forEach((p,i)=>{
    if(p.value==null){finishLine();return;}
    run.push({x:20+i*400/(values.length-1),y:132-120*p.value/Math.max(1,peak.value),p});
  });
  finishLine();
  for(const i of [0,Math.floor(values.length/2),values.length-1]){
    const label=shape('text',{x:20+i*400/(values.length-1),y:156,'text-anchor':'middle',fill:'#b8c9e0','font-size':12});
    label.textContent=values[i].date.slice(5);
    graph.append(label);
  }
  trend.plot.replaceChildren(graph,caption);
}

async function refreshTrend(home,force=false){
  const t=home.trend;
  if(!t||accessLocked||document.hidden||workspaceMode||dashboard!==home||t.busy||
    (!force&&(!t.visible||Date.now()-t.updated<60000)))return;
  const revision=home.revision;
  t.busy=true;
  try{
    const data=await api('/stats/costs');
    if(dashboard!==home||home.revision!==revision)return;
    if(!isRecord(data?.by_day))throw Error('用量明细不可用');
    t.byDay=data.by_day;
    renderTrend(t);
    t.updated=Date.now();
    t.hint.textContent='输入 + 输出 · UTC · 无记录的日期留空';
  }catch{
    if(dashboard===home&&home.revision===revision){
      if(!t.byDay)t.plot.replaceChildren();
      t.hint.textContent=t.byDay?'用量未同步 · 保留上次记录':'用量加载失败，点击时段重试';
    }
  }finally{t.busy=false;}
}

function buildTrend(home){
  const root=make('article',undefined,'glass-panel panel cockpit-trend');
  const tabs=make('div',undefined,'pill-tabs');
  const t={days:7,updated:0,visible:false,plot:make('div',undefined,'ledger-plot'),
    hint:make('p','按日统计 · UTC','panel-sub')};
  if(home)home.trend=t;
  for(const days of [7,30,90]){
    const btn=button('近'+days+'天',()=>{
      t.days=days;
      for(const other of tabs.children)other.setAttribute('aria-pressed',String(other===btn));
      renderTrend(t);
      if(home)refreshTrend(home,!t.byDay);
    },'pill-tab');
    btn.setAttribute('aria-pressed',String(days===t.days));
    tabs.append(btn);
  }
  add(root,add(make('div',undefined,'panel-header'),make('h2','Token 消耗趋势','panel-title'),tabs),t.plot,t.hint);
  if(!home){
    if(isRecord(costsData?.by_day)){
      t.byDay=costsData.by_day;
      renderTrend(t);
    }else t.plot.append(make('p','按日用量暂不可用','muted'));
  }else if(window.IntersectionObserver){
    t.plot.append(make('p','正在读取用量…','muted'));
    t.observer=new window.IntersectionObserver(entries=>{
      t.visible=entries.some(entry=>entry.isIntersecting);
      if(t.visible)refreshTrend(home);
    });
    t.observer.observe(root);
  }else t.plot.append(button('读取用量记录',()=>{t.visible=true;refreshTrend(home,true)},'btn-ghost-xs'));
  return root;
}

function cockpitProject(data){
  const byStatus=Object.create(null);
  for(const task of data.tasks){
    const key=task?.status;
    if(typeof key!=='string'||!key)throw Error('任务状态格式错误');
    byStatus[key]=(byStatus[key]||0)+1;
  }
  // Older servers expose status counts but not names or assignees. Never
  // zip a limited recent-task list with the full task list by position.
  const rows=Array.isArray(data.task_rows)?data.task_rows:null;
  return {id:data.project_id,...cockpitDistribution(byStatus),rows,events:data.events};
}

function cockpitTaskFlow(data){
  const {id,counts,total,rows,events}=cockpitProject(data);
  const section=make('article',undefined,'glass-panel panel project-flow');
  const heading=add(make('div',undefined,'panel-header'),
    make('h2',id==null?'项目任务':'项目任务 · #'+id,'panel-title'),
    button('任务调度 →',()=>openModule('任务调度'),'btn-ghost-xs'));
  const stream=make('article',undefined,'glass-panel panel project-events');
  const feed=make('div',undefined,'event-feed');
  add(stream,add(make('div',undefined,'panel-header'),make('h2','近期动态','panel-title'),
    make('span',id==null?'暂无项目':'项目 #'+id+' · UTC','panel-sub')),feed);
  if(!events.length)feed.append(make('p','暂无项目事件','muted'));
  for(const event of events){
    const stamp=event.created?.replace(/^\d{4}-/,'').slice(0,11)||'时间未知';
    const time=make('time',stamp);
    if(event.created)time.title=event.created+' UTC';
    add(feed,add(make('div',undefined,'event-entry'),make('span',undefined,'status-dot info'),
      make('span',event.body||'无事件内容'),time));
  }
  const flow=make('div',undefined,'task-flow');
  flow.dataset.total=String(total);
  for(const key of ['ready','running','review','done']){
    add(flow,add(make('div'),make('span',taskStatusLabel(key)),make('b',counts.get(key)||0)));
  }
  add(section,heading,flow);
  if(rows?.length){
    const list=make('div',undefined,'task-rows');
    section.append(make('small','最近 '+rows.length+' 项 / 全部 '+total+' 项'));
    for(const task of rows){
      const row=make('div',undefined,'task-entry');
      row.dataset.taskId=String(task.id);
      const subtitle=[task.assignee||'未指派'];
      if(task.status==='review'&&task.review_stage)subtitle.push(reviewStageName(task.review_stage));
      add(row,add(make('div'),make('span',task.title||'未命名任务'),make('small',subtitle.join(' · '))),
        make('span',taskStatusLabel(task.status),Object.hasOwn(status,task.status)?task.status:'muted'));
      list.append(row);
    }
    section.append(list);
  }else section.append(make('p',id==null?'请先创建项目':total?'当前接口未提供任务明细':'此项目暂无任务','muted'));
  return add(make('div',undefined,'cockpit-pair'),stream,section);
}

function checkDashboardResponse(name,data){
  if(!isRecord(data))throw Error('服务未返回数据');
  if(name==='chat'||name==='detail'){
    if(data.project_id!==null&&(!isCount(data.project_id)||!data.project_id))throw Error('项目编号无效');
    if(name==='chat'&&!Array.isArray(data.messages))throw Error('对话记录格式错误');
    if(name==='detail'&&(!Array.isArray(data.tasks)||!Array.isArray(data.events)))throw Error('项目详情格式错误');
    if(data.project_id===null&&(data.messages?.length||data.events?.length||data.tasks?.length||data.task_rows?.length))
      throw Error('项目数据缺少所属项目');
  }
  if(name==='projects'&&(!Array.isArray(data.projects)||data.projects.some(p=>!isCount(p?.id)||!p.id)))
    throw Error('项目列表格式错误');
}

const dashboardBlocks={
  hero: {title:'中央总机 · 部门状态', draw:hero},
  projects: {title:'项目状态 · 点击切换项目', draw:homeProjects},
  stats: {title:'数据总览 · 实时统计', draw:charts},
  detail: {title:'项目任务与执行时间线', draw:cockpitTaskFlow},
  chat: {title:'与 ONE OS 对话'},
};
let dashboard=null, dashboardTimer=null;

function dashboardBlock(status,node){
  return {node,status,data:null,snapshot:null,latest:0};
}

function mountDashboard(){
  ++sequence;
  stopProjectRefresh();
  const panels={};
  const banner=make('section',undefined,'page-hero hero-centered');
  const pending=button('中央总机待办读取中',()=>openModule('任务调度'),'btn-ghost-xs');
  add(banner,make('div','ONE OS 壹号 · 智能驾驶舱','hero-kicker'),
    make('h1','中枢核心总览','hero-title'),
    add(make('div',undefined,'hero-sub'),make('span','全部项目 · 汇总统计'),pending));
  for(const [name,{title}] of Object.entries(dashboardBlocks)){
    const status=make('p','正在读取…','muted');
    const node=add(panel(title),status);
    node.dataset.block=name;
    panels[name]=dashboardBlock(status,node);
  }
  dashboard={panels,pending,request:0,revision:0,selection:0,projectRequest:0};
  $('main').replaceChildren(banner,...Object.values(panels).map(block=>block.node),buildTrend(dashboard));
  $('projects').replaceChildren(make('p','正在读取…','muted'));
  $('count').textContent='';
  $('integration').textContent='正在读取接入状态';
  panels.integration=dashboardBlock($('integration'));
  renderRight(null,make('p','正在读取…','muted'));
}

function replaceDashboardPanel(block,node){
  node.dataset.block=block.node.dataset.block;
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
  if(conversation.data||conversation.node.querySelector('.chatbar')){
    replaceDashboardPanel(conversation,chat([]));
    conversation.data=null;
    conversation.snapshot=null;
  }
  projectDetail.data=null;
  projectDetail.snapshot=null;
  projectDetail.status=make('p','正在读取…','muted');
  replaceDashboardPanel(projectDetail,add(panel(dashboardBlocks.detail.title),projectDetail.status));
  renderRight(null,make('p','正在读取…','muted'));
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
    replaceDashboardPanel(block,cockpitTaskFlow(data));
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
  if(accessLocked||!dashboard)return;
  const home=dashboard, revision=home.revision, selection=home.selection;
  const ticket=++home.request;
  refreshTrend(home);
  const projectQuery=selected==null?'':'?project_id='+selected;
  let warned=false;
  const observed=new Map();
  function markForSync(name,success){
    if(!['projects','stats','detail'].includes(name))return;
    observed.set(name,success);
    if(home.request!==ticket)return;
    if(!success)setTaskSync('stale');
    else if(observed.size===3&&[...observed.values()].every(Boolean))setTaskSync('synced');
  }
  refreshEmergencyStop();
  Object.entries(home.panels).forEach(async ([name,block])=>{
    const projectScoped=name==='chat'||name==='detail';
    // A slow response may finish after another poll or a project switch.
    const current=()=>dashboard===home && home.revision===revision &&
      ticket>block.latest && (!projectScoped||home.selection===selection);
    try{
      const data=await api('/dashboard/'+name+(projectScoped?projectQuery:''));
      if(!current())return;
      checkDashboardResponse(name,data);
      if(projectScoped){
        // Chat and detail can both resolve the default project. A late response
        // for a different project must not undo a more recent resolution.
        if(data.project_id!==selected && ticket<=home.projectRequest)return;
        selectProject(data.project_id,false);
        home.projectRequest=Math.max(ticket,home.projectRequest);
      }
      updateDashboardPanel(home,name,data);
      if(block.node)block.node.dataset.stale='false';
      if(name==='hero')home.pending.dataset.stale='false';
      if($('search-modal').open)searchCurrent();
      block.latest=ticket;
      markForSync(name,true);
    }catch(error){
      if(!current())return;
      block.latest=ticket;
      if(block.node)block.node.dataset.stale=String(!!block.data);
      if(name==='hero'){
        if(!block.data)home.pending.textContent='中央总机待办未知';
        home.pending.dataset.stale=String(!!block.data);
      }
      markForSync(name,false);
      if(block.status)block.status.textContent='读取失败，稍后重试';
      if(notify&&!warned){
        warned=true;
        toast(error.message);
      }
    }
  });
}

function scheduleDashboardRefresh(){
  if(accessLocked||dashboardTimer!=null)return;
  dashboardTimer=setTimeout(()=>{
    dashboardTimer=null;
    scheduleDashboardRefresh();
    if(!document.hidden)refreshDashboard();
  },TASK_POLL_MS);
}

function stopDashboardRefresh(){
  if(dashboardTimer!=null)clearTimeout(dashboardTimer);
  dashboardTimer=null;
  if(dashboard)dashboard.revision++;
}

function navigate(name){
  if(accessLocked)return;
  if(view===name)return;
  stopProjectRefresh();
  if(view==='系统迭代')resetIterationSelection();
  const leavingDashboard=view==='总览';
  view=name;
  window.scrollTo(0,0);
  if(leavingDashboard){
    stopDashboardRefresh();
    dashboard?.trend?.observer?.disconnect();
    dashboard=null;
    overview=null;
    detail=null;
    $('main').replaceChildren(make('p','正在读取…','muted'));
    setTaskSync(trackTaskView()?'loading':'locked');
    render();
    return name==='商品影像'?undefined:load();
  }
  if(name==='总览')return load();
  // The media view mounts without /overview. Its first exit must reload the
  // selected project instead of leaving its controls visible on another page.
  if(!overview&&name!=='商品影像'){
    $('main').replaceChildren(make('p','正在读取…','muted'));
    render();
    return load();
  }
  if(name==='系统迭代'){setTaskSync('locked');return refreshIterations();}
  if(isTaskView()){setTaskSync('loading');render();if(overview){scheduleProjectRefresh();return refreshProjectViews();}return load();}
  setTaskSync('locked');render();
}

window.onpagehide=event=>{
  stopDashboardRefresh();stopProjectRefresh();
  if(event?.persisted&&document.body.style)document.body.style.visibility='hidden';
};
window.onpageshow=event=>{
  if(tabSignedOut()&&!accessLocked)lockAccess(true,'manual');
  if(document.body.style)document.body.style.visibility='';
  if(accessLocked)return;
  if(event.persisted&&view==='总览'&&dashboardTimer==null)load();
  else if(event.persisted&&isTaskView()){scheduleProjectRefresh();refreshVisibleTasks();}
};

let closeProductClip=null;
// ZIP32 (stored) is enough for up to ten PNGs. Only tiny headers and one
// chunk at a time need JS buffers; the archive reuses the immutable PNG blobs.
const productZipLimit=48*1024*1024;
async function productPngZip(results,current){
  const entries=results.map(({sequence,image})=>({
    name:Uint8Array.from('product-'+String(sequence).padStart(2,'0')+'.png',c=>c.charCodeAt(0)),image,
  }));
  const size=entries.reduce((total,{name,image})=>total+76+2*name.length+image.size,22);
  if(size>productZipLimit)return null;
  const table=Uint32Array.from({length:256},(_,i)=>{
    let value=i;
    for(let bit=0;bit<8;bit++)value=(value&1?0xedb88320:0)^(value>>>1);
    return value;
  });
  const files=[],directory=[];
  let offset=0,directorySize=0;
  for(const {name,image} of entries){
    let crc=0xffffffff;
    for(let from=0;from<image.size;from+=1024*1024){
      if(!current())return;
      const bytes=new Uint8Array(await image.slice(from,from+1024*1024).arrayBuffer());
      if(!current())return;
      for(let i=0;i<bytes.length;i++)crc=table[(crc^bytes[i])&255]^(crc>>>8);
    }
    crc^=0xffffffff;
    const local=new DataView(new ArrayBuffer(30)), central=new DataView(new ArrayBuffer(46));
    local.setUint32(0,0x04034b50,true);
    local.setUint16(4,20,true);
    local.setUint16(12,0x21,true); // ZIP DOS date: 1980-01-01
    local.setUint32(14,crc,true);
    local.setUint32(18,image.size,true);
    local.setUint32(22,image.size,true);
    local.setUint16(26,name.length,true);
    central.setUint32(0,0x02014b50,true);
    central.setUint16(4,20,true);
    central.setUint16(6,20,true);
    central.setUint16(14,0x21,true);
    central.setUint32(16,crc,true);
    central.setUint32(20,image.size,true);
    central.setUint32(24,image.size,true);
    central.setUint16(28,name.length,true);
    central.setUint32(42,offset,true);
    files.push(local.buffer,name,image);
    directory.push(central.buffer,name);
    offset+=30+name.length+image.size;
    directorySize+=46+name.length;
  }
  const end=new DataView(new ArrayBuffer(22));
  end.setUint32(0,0x06054b50,true);
  end.setUint16(8,entries.length,true);
  end.setUint16(10,entries.length,true);
  end.setUint32(12,directorySize,true);
  end.setUint32(16,offset,true);
  return new Blob([...files,...directory,end.buffer],{type:'application/zip'});
}

function productImagePanel(){
  const box=panel('商品换背景'), outputs=make('div'), msg=make('p','','muted'), urls=[];
  const batchActions=make('div'), zipStatus=make('p','','muted');
  let busy=false,closed=false,subjectEdit=null,drawnMask=null,sceneEdit=null,drawnSceneMask=null;
  let outputRevision=0;
  const editing=()=>!!(subjectEdit||sceneEdit);
  outputs.style.display='grid';outputs.style.gap='12px';
  msg.setAttribute('role','status');
  zipStatus.setAttribute('role','status');
  zipStatus.hidden=true;
  const input=label=>{
    const wrapper=make('label'), field=make('input');field.type='file';
    field.accept='image/png,image/jpeg,image/webp';add(wrapper,make('span',label),field);box.append(wrapper);return field;
  };
  const shoe=input('上传商品图（最多 10 张）'), scene=input('上传背景图');
  shoe.multiple=true;
  const limits=make('p','PNG、JPEG 或 WebP。每张最多 8 MiB、600 万像素，长边不超过 4096。背景原图过大时，可另存一份等比例缩小的 JPEG（例如 4:3 背景用 2800×2100）；不会自动缩放商品。','muted');
  limits.id='product-background-upload-limits';
  for(const field of [shoe,scene])field.setAttribute('aria-describedby',limits.id);
  box.append(limits);
  const repair=make('details'), mask=make('input'), direction=make('select'), subject=make('input'), sceneHost=make('div');
  const plate=make('input');
  plate.type='file';plate.accept=shoe.accept;
  const plateLabel=add(make('label'),make('span','上传同机位空景图'),plate);
  const plateHelp=make('p','空景图最多 8 MiB，须与背景同机位、同像素尺寸、同光线。请用黑白蒙版确认范围：只取空景中对应的白色区域，黑色区域保留原背景。不做 AI 补绘、对齐或缩放。生成后放大检查修补接缝、旧鞋和旧影。','muted');
  plateHelp.id='product-repair-plate-help';
  plate.setAttribute('aria-describedby',plateHelp.id);
  let plateSource=null;
  function forgetPlate(){plate.value='';plateSource=null;}
  const sceneMask=()=>mask.files[0]||drawnSceneMask;
  subject.type='file';subject.accept='image/png';
  mask.type='file';mask.accept='image/png';
  for(const [value,text] of [['horizontal','横向修补（需选区）'],['vertical','纵向修补（需选区）'],['plate','同机位空景取样（需选区）']]){
    const option=make('option',text);option.value=value;direction.append(option);
  }
  const automatic=make('option','自动清景（仅简洁背景）');automatic.value='auto';direction.append(automatic);
  const openSceneOutline=button('直接在背景上圈旧鞋和阴影',()=>{
    const file=scene.files[0],pid=selected,editor=window.OneProductMaskEditor;
    if(closed||accessLocked||!file||pid==null||busy||editing()||direction.value==='auto'||!editor)return;
    const edit={};sceneEdit=edit;
    edit.dispose=editor.mount(sceneHost,file,{
      mode:'background',
      onConfirm(blob){
        if(sceneEdit!==edit)return;
        sceneEdit=null;
        if(closed||accessLocked||!box.isConnected||selected!==pid||scene.files[0]!==file||direction.value==='auto'){ready();return;}
        mask.value='';drawnSceneMask=blob;clear();ready();
        msg.textContent='已确认背景修补选区，还没生成成品。';
      },
      onCancel(){
        if(sceneEdit!==edit)return;
        sceneEdit=null;ready();
      },
    });
    ready();
  });
  function closeSceneOutline(){
    const edit=sceneEdit;sceneEdit=null;edit?.dispose?.();
  }
  const removeSubject=button('移除商品蒙版',()=>{subject.value='';drawnMask=null;closeOutline();clear();ready();});
  const removeScene=button('移除清景蒙版',()=>{
    if(busy||closed)return;
    closeSceneOutline();mask.value='';drawnSceneMask=null;msg.textContent='';clear();ready();
  });
  add(repair,make('summary','背景有旧物？清景选项'),
      make('p','手工修补可直接圈选或用同尺寸黑白 PNG；白色修补，黑色保留。复杂背景可能拉花，建议换空景。自动清景只适合平整、单主体背景，不识别鞋型；使用前请先移除人工选区。','muted'),
      add(make('label'),make('span','清景方式'),direction),openSceneOutline,sceneHost,
      add(make('label'),make('span','黑白修补蒙版'),mask),removeScene,plateLabel,plateHelp);
  repair.addEventListener('toggle',()=>{
    if(!repair.open){
      if(sceneEdit)closeSceneOutline();
      if(plateSource||plate.files[0]){forgetPlate();clear();msg.textContent='已清除空景图；如需空景取样，请展开清景选项重新上传。';}
    }
    ready();
  });
  const subjectOptions=make('details'), outlineHost=make('div'), shadow=make('input');
  const position=make('fieldset'), offsetX=make('input'), offsetY=make('input');
  const positionInputs=[offsetX,offsetY], offsetLimit=4095;
  const positionReady=()=>!closed&&!accessLocked&&!busy&&!editing()&&selected!=null&&shoe.files.length===1&&!!scene.files[0];
  for(const axis of positionInputs){
    axis.type='number';axis.min=String(-offsetLimit);axis.max=String(offsetLimit);
    axis.step='1';axis.value='0';
  }
  function readOffset(axis){
    if(axis.validity?.badInput||axis.value&&!/^-?\d+$/.test(axis.value))return NaN;
    const value=Number(axis.value);
    return Number.isInteger(value)&&Math.abs(value)<=offsetLimit?value:NaN;
  }
  const offsetField=(name,axis)=>{
    const field=add(make('label'),make('span',name),axis);
    field.style.flex='1 1 155px';
    field.style.margin='4px 0';
    return field;
  };
  position.style.minWidth='0';
  position.style.margin='12px 0 0';
  position.style.border='1px solid var(--border)';
  position.style.borderRadius='8px';
  add(position,make('legend','位置微调（可选）'),
      make('p','仅单张。按成品像素移动：正数向右或下，负数向左或上，留空按 0。需用透明商品图或已确认的主体蒙版；移出画布会报错，不会裁掉商品。','muted'),
      add(make('div',undefined,'row'),offsetField('左右偏移（像素）',offsetX),offsetField('上下偏移（像素）',offsetY)));
  shadow.type='checkbox';shadow.checked=false;shadow.style.width='auto';shadow.style.order=-1;
  const shadowOption=add(make('label',undefined,'row'),make('span','添加轻微接触阴影'),shadow);
  shadowOption.style.justifyContent='flex-start';
  const openOutline=button('在图上圈选商品',()=>{
    const file=shoe.files[0], pid=selected, editor=window.OneProductMaskEditor;
    if(!file||pid==null||accessLocked||shoe.files.length!==1||subject.files[0]||busy||closed||editing()||!editor)return;
    const edit={};subjectEdit=edit;
    try{
      edit.dispose=editor.mount(outlineHost,file,{
        onConfirm(blob){
          if(subjectEdit!==edit)return;
          subjectEdit=null;
          if(closed||accessLocked||!box.isConnected||selected!==pid||shoe.files[0]!==file){ready();return;}
          drawnMask=blob;clear();ready();
          msg.textContent='已确认商品选区，还没生成成品。';
        },
        onCancel(){
          if(subjectEdit!==edit)return;
          subjectEdit=null;ready();
        },
      });
    }catch{
      if(subjectEdit===edit){subjectEdit=null;msg.textContent='无法打开商品描边，请重新选择图片。';}
    }
    ready();
  });
  function closeOutline(){
    const edit=subjectEdit;subjectEdit=null;edit?.dispose?.();
  }
  subjectOptions.addEventListener('toggle',()=>{
    if(!subjectOptions.open&&subjectEdit){closeOutline();ready();}
  });
  add(subjectOptions,make('summary','商品主体与阴影（可选）'),
      make('p','商品主体蒙版只适用于单张商品图。同尺寸灰度 PNG：白色保留商品、黑色移除原背景、灰色用于半透明边缘。不自动识别鞋型。','muted'),
      add(make('label'),make('span','商品主体蒙版'),subject),openOutline,removeSubject,outlineHost,
      shadowOption,make('p','需有透明商品图或已确认的主体蒙版。只在背景上加阴影，不会移除旧鞋或旧影。','muted'),position);
  box.append(repair,subjectOptions);
  const zipNote=text=>{zipStatus.hidden=!text;zipStatus.textContent=text;};
  const clear=()=>{
    ++outputRevision;
    for(const url of urls.splice(0))URL.revokeObjectURL(url);
    outputs.replaceChildren();
    batchActions.replaceChildren();
    msg.textContent='';
    zipNote('');
  };
  async function addBatchDownload(results,current){
    zipNote('正在准备本批 ZIP，可先逐张下载。');
    try{
      const archive=await productPngZip(results,current);
      if(!current())return;
      if(!archive){zipNote('本批 ZIP 超过 48 MiB，请逐张下载。');return;}
      const link=make('a','下载本批成功图片 ZIP（'+results.length+' 张）');
      link.download='ONE-OS-商品换背景-'+results.length+'张.zip';
      const url=URL.createObjectURL(archive);
      urls.push(url);
      link.href=url;
      let lastClick=-Infinity;
      link.addEventListener('click',event=>{
        const now=Date.now();
        if(!current()||!link.isConnected||now-lastClick<750){event.preventDefault();return;}
        lastClick=now;
      });
      batchActions.append(link);
      zipNote('');
    }catch{
      if(current())zipNote('无法打包本批图片，请逐张下载。');
    }
  }
  const run=button('生成',async()=>{
    const pid=selected, files=Array.from(shoe.files), backdrop=scene.files[0], repairMask=sceneMask(), subjectMask=subject.files[0]||drawnMask;
    if(pid==null||!files.length||!backdrop||busy||closed||accessLocked||!box.isConnected||editing())return;
    if(files.length>10){msg.textContent='每次最多选 10 张商品图。';return;}
    if(subjectMask&&files.length!==1){msg.textContent='商品主体蒙版只能配一张商品图，批量时请移除蒙版。';return;}
    const mode=direction.value;
    const repairPlate=mode==='plate'&&repair.open&&plateSource?.pid===pid&&plateSource?.scene===backdrop&&
      plateSource.file===plate.files[0]?plateSource.file:null;
    const [dx,dy]=files.length===1?positionInputs.map(readOffset):[0,0];
    if(!Number.isInteger(dx)||!Number.isInteger(dy)){
      clear();msg.textContent='左右和上下偏移须为 -4095 到 4095 的整数像素。';return;
    }
    // The API checks real transparency, confirmed masks and transformed bounds.
    // Capture only non-zero values before any async file reads.
    const offsetFields={};
    if(dx)offsetFields.offset_x=dx;
    if(dy)offsetFields.offset_y=dy;
    const shadowFields=shadow.checked?{shadow_mode:'contact'}:{};
    busy=true;clear();ready();
    const revision=outputRevision, current=()=>!closed&&!accessLocked&&box.isConnected&&selected===pid&&revision===outputRevision&&
      (!repairPlate||(repair.open&&direction.value==='plate'&&scene.files[0]===backdrop&&plate.files[0]===repairPlate));
    const results=[], errors=[];
    try{
      if(!backdrop.size||backdrop.size>8*1024*1024)throw Error('背景图不能超过 8 MiB。');
      if(repairMask&&(!repairMask.size||repairMask.size>8*1024*1024))throw Error('修补蒙版不能超过 8 MiB。');
      if(mode==='plate'){
        if(!repairMask)throw Error('请先确认背景修补选区或上传黑白修补蒙版。');
        if(!repairPlate)throw Error('请在清景选项中上传与当前背景匹配的同机位空景图。');
        if(!repairPlate.size||repairPlate.size>8*1024*1024)throw Error('空景图不能超过 8 MiB，且不能为空。');
      }
      if(mode==='auto'&&repairMask)throw Error('自动清景不使用蒙版，请清除已选蒙版或改用手工修补。');
      if(subjectMask&&(!subjectMask.size||subjectMask.size>8*1024*1024))throw Error('商品主体蒙版不能超过 8 MiB。');
      const background=await fileToB64(backdrop);
      const subjectFields=subjectMask?{product_mask:await fileToB64(subjectMask)}:{};
      const repairFields=mode==='auto'?{cleanup_direction:'auto'}:repairMask?{cleanup_mask:await fileToB64(repairMask),cleanup_direction:mode}:{};
      if(!current())return;
      if(repairPlate)repairFields.repair_plate=await fileToB64(repairPlate);
      for(const [index,file] of files.entries()){
        if(!current())return;
        msg.textContent='正在生成 '+(index+1)+' / '+files.length+'…';
        try{
          if(!file.size||file.size>8*1024*1024)throw Error('商品图不能超过 8 MiB。');
          const product=await fileToB64(file);
          if(!current())return;
          const r=await sessionFetch(`${apiBase}/projects/${pid}/product-background`,{
            method:'POST',headers:{'X-One-Token':token,'Content-Type':'application/json'},body:JSON.stringify({product,background,...repairFields,...subjectFields,...shadowFields,...offsetFields}),
          });
          if(!r.ok){const e=await r.json().catch(()=>({}));throw Error(typeof e.detail==='string'?e.detail:'无法生成（'+r.status+'）');}
          const image=await r.blob();ensureAccess();
          if(!current())return;
          if(!image.size||image.type.split(';')[0]!=='image/png')throw Error('服务器未返回 PNG 图片。');
          const pic=make('img'), save=make('a','下载图片'), outputURL=URL.createObjectURL(image);
          urls.push(outputURL);pic.alt='换背景成品 '+file.name;
          pic.style.maxWidth='100%';pic.style.maxHeight='55vh';pic.style.display='block';
          save.download='ONE-OS-商品换背景-'+(index+1)+'.png';
          pic.src=save.href=outputURL;outputs.append(add(make('div'),make('p',file.name),pic,save));
          results.push({sequence:index+1,image});
        }catch(e){errors.push(file.name+'：'+e.message)}
      }
      if(!current())return;
      const count=results.length;
      msg.textContent=count===0&&errors.length?'生成失败。 '+errors[0]:
        '已生成 '+count+' / '+files.length+' 张。'+(errors.length?' 失败 '+errors.length+' 张；'+errors[0]:mode!=='auto'&&!repairMask?' 未清理背景原有物体；请核对商品边缘与阴影。':mode==='plate'?' 请放大核对取样接缝、旧鞋旧影及商品边缘。':' 请核对商品边缘与阴影。');
    }catch(e){if(current())msg.textContent=e.message}
    finally{busy=false;ready();}
    if(files.length>1&&results.length&&current())await addBatchDownload(results,current);
  },'primary');
  function ready(){
    for(const field of [shoe,scene,direction,subject])field.disabled=busy||closed;
    for(const axis of positionInputs){
      axis.disabled=!positionReady();
      axis.setAttribute('aria-invalid',String(!axis.disabled&&!Number.isInteger(readOffset(axis))));
    }
    const plateActive=direction.value==='plate'&&repair.open;
    plateLabel.hidden=plateHelp.hidden=!plateActive;
    plateLabel.style.display=plateHelp.style.display=plateActive?'':'none';
    plate.disabled=!plateActive||busy||closed||editing()||selected==null||!scene.files[0];
    if(plateSource&&(plateSource.pid!==selected||plateSource.scene!==scene.files[0]))forgetPlate();
    mask.disabled=busy||closed||!!sceneEdit||direction.value==='auto';
    automatic.disabled=!!sceneMask()||!!sceneEdit;
    shadow.disabled=busy||closed||editing()||!shoe.files[0]||!scene.files[0];
    removeScene.disabled=busy||closed||(!sceneMask()&&!sceneEdit);
    openSceneOutline.hidden=!window.OneProductMaskEditor;
    openSceneOutline.disabled=busy||closed||editing()||direction.value==='auto'||selected==null||!scene.files[0];
    openOutline.hidden=!window.OneProductMaskEditor;
    openOutline.disabled=busy||closed||editing()||selected==null||shoe.files.length!==1||!!subject.files[0];
    removeSubject.disabled=busy||closed||(!subject.files[0]&&!drawnMask&&!subjectEdit);
    run.disabled=busy||closed||editing()||selected==null||!shoe.files[0]||!scene.files[0];
  }
  for(const field of [shoe,scene,mask,direction,subject,shadow,plate])field.addEventListener('change',()=>{
    if(field===shoe||field===scene){
      shadow.checked=false;
      for(const axis of positionInputs)axis.value='0';
    }
    if(field===shoe||field===subject){
      closeOutline();drawnMask=null;
      if(field===shoe)subject.value='';
      msg.textContent='';
    }
    if(field===scene||field===mask){
      closeSceneOutline();drawnSceneMask=null;
      if(field===scene){mask.value='';forgetPlate();}
      msg.textContent='';
    }
    if(field===direction){
      forgetPlate();
      if(direction.value==='auto')closeSceneOutline();
      msg.textContent='';
    }
    if(field===plate){
      const file=plate.files[0], backdrop=scene.files[0];
      if(file&&backdrop&&selected!=null&&direction.value==='plate'&&repair.open&&!busy&&!closed){
        plateSource={file,scene:backdrop,pid:selected};
      }else forgetPlate();
    }
    if(field===shadow)msg.textContent='';
    clear();ready();
  });
  for(const axis of positionInputs){
    const change=()=>{if(positionReady()){clear();ready();}};
    axis.addEventListener('input',change);axis.addEventListener('change',change);
  }
  ready();
  box.append(run,msg,zipStatus,batchActions,outputs,make('p','透明 PNG 或四边纯色商品图可直接生成。复杂商品照使用主体蒙版；复杂场景仍优先用空景或清景蒙版。','muted'));
  return {box,close(){closed=true;closeOutline();closeSceneOutline();forgetPlate();drawnMask=drawnSceneMask=null;clear();ready();}};
}
function productMedia(){
  const root=$('main'), image=productImagePanel();
  const clip=make('div'), social=make('div');
  root.replaceChildren(image.box,clip,social);
  const closeClip=window.OneProductClip?.mount(clip);
  if(!window.OneProductClip)clip.append(make('p','短片组件未加载。','muted'));
  const closeDrafts=window.OneSocialDrafts?.mount(social,{
    projectId:selected,api,readDraftMedia,isCurrent:pid=>!accessLocked&&pid===selected&&view==='商品影像'
  });
  if(!window.OneSocialDrafts)social.append(make('p','本地草稿组件未加载。','muted'));
  closeProductClip=()=>{image.close();closeClip?.();closeDrafts?.()};
}

// The supplied shell is a visual source only. Its login, role, sample
// counters and "save" event handlers are intentionally not loaded.
function shape(tag,attrs){
  const element=document.createElementNS('http://www.w3.org/2000/svg',tag);
  for(const [name,value] of Object.entries(attrs))element.setAttribute(name,String(value));
  return element;
}
function osIcon(name){
  if(!document.createElementNS)return make('span');
  return add(shape('svg',{class:'icon','aria-hidden':'true',viewBox:'0 0 24 24'}),
    shape('use',{href:'#one-icon-'+name}));
}
function menu(open){
  menuOpen=open;
  $('os-sidebar').classList.toggle('open',open);
  $('mobile-menu-btn').setAttribute('aria-expanded',String(open));
}
function openModule(name){
  if(accessLocked)return;
  menu(false);
  workspaceMode=name==='协作';
  const target=workspaceMode?'总览':name;
  if(view===target){
    renderShell();
    window.scrollTo(0,0);
  }else return navigate(target);
}
function renderShell(){
  if(view!=='总览')workspaceMode=false;
  document.body.classList.toggle('workspace-mode',workspaceMode);
  const active=workspaceMode?'协作':view;
  document.title='ONE OS 壹号 · '+(pageLinks.find(([name])=>name===active)?.[1]||active);
  $('nav').replaceChildren(...pageLinks.map(([name,title,icon])=>{
    const link=button(name,()=>openModule(name),'nav-item'+(active===name?' active':''));
    if(document.createElementNS)link.replaceChildren(osIcon(icon),make('span',title));
    link.title=title===name?name:title+' · '+name;
    if(active===name)link.setAttribute('aria-current','page');
    return link;
  }));
}
function closeSearch(){
  if($('search-modal').open)$('search-modal').close();
  $('global-search-input').value='';
  $('global-search-results').replaceChildren();
}
function resetShell(){
  closeSearch();
  menu(false);
  $('pending-count').textContent='';
  $('pending-count').hidden=true;
  $('open-notif-btn').title='';
  $('open-search-btn').disabled=$('open-notif-btn').disabled=true;
  document.body.classList.toggle('workspace-mode',false);
}
function searchCurrent(){
  if(accessLocked)return;
  const query=$('global-search-input').value.trim().toLocaleLowerCase();
  const results=$('global-search-results');
  const links=[];
  function match(title,fn){
    if(links.length<40&&title.toLocaleLowerCase().includes(query))
      links.push(button(title,()=>{closeSearch();fn()},'nav-item'));
  }
  for(const [name,title] of pageLinks)match(title===name?name:title+' · '+name,()=>openModule(name));
  for(const p of dashboard?.panels.projects.data?.projects||overview?.projects||[])
    match('项目 #'+p.id+' · '+p.name,()=>choose(p.id));
  const pid=selected;
  const tasks=dashboard?.panels.detail.data?.task_rows||detail?.tasks||[];
  for(const task of tasks)match('任务 #'+task.id+' · '+task.title,()=>{
    if(pid===selected)return revealTask(task.id);
    else toast('项目已切换，请重新检索');
  });
  results.replaceChildren(...(links.length?links:[make('p','当前已加载的数据中没有匹配项','muted')]));
}
function openSearch(){
  if(accessLocked||$('dialog').open)return;
  searchCurrent();
  $('search-modal').showModal();
  $('global-search-input').focus();
}

function initBackground(){
  const canvas=$('bg-canvas');
  const ctx=canvas?.getContext?.('2d');
  if(!ctx)return;
  const reduce=window.matchMedia('(prefers-reduced-motion: reduce)');
  let frame,previous=-Infinity;
  function draw(time){
    if(document.hidden)return;
    if(time-previous>=50){
      previous=time;
      const t=reduce.matches?0:time*.00045;
      ctx.clearRect(0,0,canvas.width,canvas.height);
      for(let i=0;i<3;i++){
        ctx.beginPath();
        for(let x=0;x<=canvas.width+24;x+=24){
          const y=canvas.height*.28*(i+1)+Math.sin(x*.004+t+i*1.4)*28+Math.cos(x*.002-t*.6)*16;
          if(x===0)ctx.moveTo(x,y);else ctx.lineTo(x,y);
        }
        ctx.strokeStyle='rgba(34,211,238,'+(.07-i*.015)+')';
        ctx.lineWidth=1.2;
        ctx.stroke();
      }
    }
    if(!reduce.matches)frame=window.requestAnimationFrame(draw);
  }
  function reset(){
    window.cancelAnimationFrame(frame);
    previous=-Infinity;
    canvas.width=window.innerWidth;
    canvas.height=window.innerHeight;
    draw(0);
  }
  window.addEventListener('resize',reset);
  document.addEventListener('visibilitychange',reset);
  reduce.addEventListener?.('change',reset);
  reset();
}
$('open-search-btn').onclick=openSearch;
$('global-search-input').oninput=searchCurrent;
$('close-search-btn').onclick=closeSearch;
$('search-modal').oncancel=closeSearch;
$('brand-home-btn').onclick=()=>openModule('总览');
$('open-notif-btn').onclick=()=>openModule('任务调度');
$('mobile-menu-btn').onclick=()=>menu(!menuOpen);
document.addEventListener?.('keydown',event=>{
  if(event.key==='Escape')menu(false);
  if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='k'){
    event.preventDefault();
    if(!$('search-modal').open)openSearch();
  }
});
document.addEventListener?.('click',event=>{
  if(menuOpen&&!$('os-sidebar').contains(event.target)&&!$('mobile-menu-btn').contains(event.target))menu(false);
});

function render(){
  if(accessLocked)return;
  closeProductClip?.();closeProductClip=null;
  document.body.classList.toggle('home-b8',view==='总览');
  document.body.classList.toggle('flow-page',isBrowsePage());
  renderShell();
  if(view==='总览'){
    if(!dashboard){setTaskSync('loading');mountDashboard();}
    return;
  }
  if(view==='商品影像'){productMedia();return;}
  if(!overview)return;
  renderIntegration(overview.integration);
  renderProjectSidebar(overview.projects);
  const m=$('main');m.replaceChildren();if(view==='项目中心'){add(m,browseHeader(),projectListPanel(),projectStatusPanel(),dispatchPanel(),deployPanel(),chat())}else if(view==='任务调度')m.append(browseHeader(),taskList(),switchboardPanel(),pendingPanel());else if(view==='组织管理')m.append(org(),recruitPanel(),perfPanel());else if(view==='知识经验')m.append(knowledgeList());else if(view==='资源中心')add(m,resources(),n8nPanel(),codexPanel(),assetList(),costs());else if(view==='系统迭代')m.append(iterations());else m.append(settings());
  renderRight(detail);
}
$('new').onclick=newProject;$('upload').onclick=upload;$('newknowledge').onclick=newKnowledge;$('refresh').onclick=load;$('cancel').onclick=()=>$('dialog').close();
$('token').onclick=()=>{
  modal('访问设置',[{name:'token',label:'访问令牌（仅无令牌本地开发可留空）',type:'password',required:false}],async d=>{
    if(!accessLocked&&token===d.token)return;
    sessionStorage.setItem('one-token',d.token);
    sessionStorage.removeItem(tabLogoutKey);
    lockAccess(false);location.reload();
  });
  if(!accessLocked)$('fields').append(
    button('退出此窗口',signOutTab),
    make('p','仅清除本窗口的访问与未发送内容，不影响其它窗口。','muted')
  );
};
if(tabSignedOut())lockAccess(true,'manual');else load();
// Decoration must never prevent core handlers or the first data request.
try { initBackground(); } catch (error) {
  console.warn('ONE OS background unavailable', error);
}
