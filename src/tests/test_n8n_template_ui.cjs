// Drive the shipped resource page with a DOM/fetch fixture. No n8n calls.
const assert=require('node:assert/strict');
const {test}=require('node:test');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const vm=require('node:vm');
const staticRoot=join(__dirname,'../static');
const html=readFileSync(join(staticRoot,'index.html'),'utf8');
const entry=html.match(/<script src="static\/(app\.js)\?v=\d+" defer><\/script>/);
assert.ok(entry,'missing the versioned resource page script');
const script=readFileSync(join(staticRoot,entry[1]),'utf8');
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const path='/api/n8n/templates';
const source=(verified,name='E02 故障同步',id=3)=>({id,name,verified,source_workflow_id:'synthetic'});
const json=(body={},status=200)=>({ok:status<300,status,json:async()=>body});
const later=()=>{
  let resolve;
  const pending=new Promise(done=>{resolve=done;});
  return {pending,resolve};
};

class Element{
  constructor(tag='root'){this.tag=tag;this.children=[];this.dataset={};this.style={};this.classList={toggle(){}};this.textContent='';}
  get isConnected(){return this.tag==='root'||!!this.parent?.isConnected;}
  append(...nodes){nodes.forEach(n=>n.parent=this);this.children.push(...nodes);}
  replaceChildren(...nodes){this.children.forEach(n=>n.parent=null);this.children=[];this.append(...nodes);}
  replaceWith(node){const parent=this.parent;parent.children[parent.children.indexOf(this)]=node;node.parent=parent;this.parent=null;}
  addEventListener(type,fn){this[type]=fn;}
  setAttribute(key,value){this[key]=value;}
  showModal(){this.open=true;}
  querySelector(selector){return [...this.walk()].find(n=>n.className?.split(' ').includes(selector.slice(1)))||null;}
  *walk(){yield this;for(const child of this.children)yield*child.walk();}
}

async function fixture(){
  const ids=new Map([...html.matchAll(/\bid="([^"]+)"/g)].map(([,id])=>[id,new Element()]));
  const p1={id:41,name:'项目 A',done:0,total:1}, p2={id:42,name:'项目 B',done:0,total:1};
  const calls=[], main=ids.get('main');
  const server={templates:[source(1)],read:null,verify:null};
  const text=(label,id='main')=>[...ids.get(id).walk()].find(node=>node.textContent===label);
  const window={scrollTo(){},addEventListener(){}};
  vm.runInNewContext(script,{
    window,URL,location:{href:'https://oneos.test/'},
    sessionStorage:{getItem:()=>'',removeItem(){}},
    document:{body:new Element(),createElement:tag=>new Element(tag),getElementById:id=>ids.get(id)},
    setTimeout:()=>1,clearTimeout(){},
    fetch(url,options){
      const target=new URL(url), method=options.method||'GET';
      assert.equal(target.origin,'https://oneos.test');
      const route=target.pathname;
      calls.push([method,route,options.body]);
      if(route===path) return server.read?server.read():json({templates:server.templates});
      if(route===path+'/3/verify') return server.verify();
      assert.equal(method,'GET','unexpected side effect at '+route);
      const pid=Number(target.searchParams.get('project_id'))||41;
      const projects=[p1,p2], integration={ai:'disabled',n8n:'connected'};
      return json({
        '/api/dashboard/projects':{projects},
        '/api/dashboard/integration':integration,
        '/api/dashboard/chat':{project_id:pid,messages:[]},
        '/api/dashboard/detail':{project_id:pid,tasks:[],events:[]},
        '/api/dashboard/stats':{projects:2,tasks_by_status:{}},
        '/api/dashboard/hero':{switchboard_open:0,departments:{},dept_status:{},employees:[],directors:[]},
        '/api/overview':{projects,integration,stats:{}},
        '/api/projects/41':{project:p1,tasks:[],assets:[],events:[]},
        '/api/projects/42':{project:p2,tasks:[],assets:[],events:[]},
        '/api/n8n/status':{status:'connected'},
        '/api/n8n/workflows':{workflows:[]},
        '/api/automation/emergency-stop':{emergency_stop:false},
      }[route]||{});
    },
  });
  await flush();
  async function resources(){
    text('资源中心','nav').click();
    await flush();
    assert.ok(text('n8n · 自动化执行中心'));
  }
  await resources();
  return {text,resources,server,calls,main,ids};
}

test('explicit E02 recheck uses one readback and replaces the old badge with the server pending state',async()=>{
  const f=await fixture();
  const verify=f.text('重新验证'), use=f.text('从模板创建');
  assert.ok(verify&&use&&f.text('E02 故障同步 · 已验证'));
  const before=f.calls.length, post=later(), read=later();
  f.server.verify=()=>post.pending;
  f.server.read=()=>read.pending;
  const action=verify.click();
  await verify.click(); // no double submit from detached controls
  use.click(); // old reuse action cannot open the modal
  assert.ok(!f.ids.get('dialog').open);
  assert.ok(f.text('正在核对模板状态…'));
  assert.equal(f.text('E02 故障同步 · 已验证'),undefined);
  assert.equal(f.text('从模板创建'),undefined);
  assert.deepEqual(f.calls.slice(before),[['POST',path+'/3/verify','{}']]);
  const reason='E02 待验证：最新执行没有匹配的业务回执。';
  post.resolve(json({detail:reason},422));await flush();
  assert.deepEqual(f.calls.slice(before),[['POST',path+'/3/verify','{}'],['GET',path,undefined]]);
  assert.ok(f.text('正在核对模板状态…'));
  read.resolve(json({templates:[source(0)]}));await action;
  assert.ok(f.text('E02 故障同步 · 待验证'));
  assert.ok(f.text('标记已验证')&&f.text('验证未完成：'+reason));
  assert.equal(f.text('从模板创建'),undefined);
});

test('missing or malformed readback is unknown; explicit refresh reads only, without claiming success',async()=>{
  const f=await fixture(), before=f.calls.length;
  f.server.verify=()=>json({detail:'E02 待验证：无法读取来源工作流的最新执行。'},502);
  f.server.read=()=>json({detail:'暂不可读'},503);
  await f.text('重新验证').click();
  assert.ok(f.text('模板状态待核对，未读取到服务器最新状态。'));
  assert.equal(f.text('E02 故障同步 · 已验证'),undefined);
  assert.equal(f.text('E02 故障同步 · 待验证'),undefined);
  assert.equal(f.text('暂无模板'),undefined);
  f.server.read=()=>json({templates:[source('0')]});
  await f.text('刷新模板状态').click();
  assert.ok(f.text('模板状态待核对，未读取到服务器最新状态。'));
  f.server.read=()=>json({templates:[source(0)]});
  await f.text('刷新模板状态').click();
  assert.ok(f.text('E02 故障同步 · 待验证'));
  assert.deepEqual(f.calls.slice(before).map(([method,route])=>[method,route]),
    [['POST',path+'/3/verify'],['GET',path],['GET',path],['GET',path]]);
  f.server.verify=()=>json({ok:true,verified:1});
  f.server.read=()=>json({templates:[source(0)]});
  await f.text('标记已验证').click();
  assert.ok(f.text('E02 故障同步 · 待验证'),'POST success alone must not promote the badge');
  f.server.read=()=>json({templates:[source(1)]});
  await f.text('标记已验证').click();
  assert.ok(f.text('E02 故障同步 · 已验证')&&f.text('从模板创建'));
});

test('late readback cannot publish a stale status after switching projects',async()=>{
  const f=await fixture(), old=f.text('重新验证'), stale=later();
  f.server.verify=()=>json({detail:'旧页面失败'},422);
  f.server.read=()=>stale.pending;
  const action=old.click();
  await flush();
  assert.equal(f.calls.at(-1)[1],path);
  f.text('项目 B','projects').parent.click();
  await flush();
  await f.resources();
  f.server.read=()=>json({templates:[source(0,'新模板',9)]});
  stale.resolve(json({templates:[source(1,'不应显示的旧模板')]}));await action;
  assert.ok(f.text('模板状态待核对，未读取到服务器最新状态。'));
  assert.equal(f.text('不应显示的旧模板 · 已验证'),undefined);
  assert.equal(f.text('验证未完成：旧页面失败'),undefined);
  await old.click();
  assert.equal(f.calls.filter(([m])=>m==='POST').length,1);
  await f.text('刷新模板状态').click();
  assert.ok(f.text('新模板 · 待验证'));
  assert.equal(f.text('从模板创建'),undefined);
  assert.ok(f.calls.some(([,route])=>route==='/api/projects/42'));
});
