const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const read = name => readFileSync(join(__dirname, '..', 'static', name), 'utf8');
const html = read('index.html');
const app = read('app.js');

test('missing app script leaves a branded guide and native reload link in main', () => {
  const guide = html.match(/<main\b[^>]*>([\s\S]*?)<\/main>/u)?.[1];
  assert.ok(guide);
  assert.match(guide, /正在启动 ONE OS 壹号/u);
  assert.match(guide, /<a href="">重新加载页面<\/a>/u);
  assert.match(guide, /<noscript>/u);
});

test('core handlers and initial load precede optional canvas and survive its failure', () => {
  const start = app.indexOf("$('new').onclick=newProject;");
  assert.notEqual(start, -1);
  assert.ok(app.lastIndexOf('initBackground();') > start);
  const controls = new Map(), calls = [];
  const context = {
    $: id => {
      if (!controls.has(id)) controls.set(id, {});
      return controls.get(id);
    },
    newProject() {}, upload() {}, newKnowledge() {},
    tabSignedOut() { return false; },
    load() {
      assert.equal(typeof controls.get('refresh')?.onclick, 'function');
      calls.push('load');
    },
    initBackground() {
      calls.push('canvas');
      throw new Error('no canvas context');
    },
    console: { warn() { calls.push('warning'); } }
  };
  assert.doesNotThrow(() => vm.runInNewContext(app.slice(start), context, {timeout: 500}));
  assert.deepEqual(calls, ['load', 'canvas', 'warning']);
});

test('explicit window exit clears the token and rejects in-flight data', async () => {
  const state=new Map([['one-token','synthetic']]);
  const elements=new Map();
  const node=()=>({replaceChildren(...items){this.items=items;},append(){},addEventListener(){},close(){this.open=false;}});
  let resolveResponse;
  const stopped=[];
  const context=vm.createContext({
    document:{getElementById:id=>{if(!elements.has(id))elements.set(id,node());return elements.get(id);},createElement:node},
    location:{href:'https://local.test/'},
    URL,
    sessionStorage:{getItem:k=>state.get(k),setItem:(k,v)=>state.set(k,v),removeItem:k=>state.delete(k)},
    fetch:()=>new Promise(resolve=>{resolveResponse=resolve;}),
    dashboard:null, activeChat:null, closeProductClip:null,
    projectFilters:{},taskFilters:{},chatDrafts:new Map([[1,'private note']]),
    stopDashboardRefresh:()=>stopped.push('dashboard'),stopProjectRefresh:()=>stopped.push('project'),
    setTaskSync(){},resetShell(){},
  });
  vm.runInContext(app.slice(0,app.indexOf('function toast(')),context);
  const delayed=vm.runInContext("api('/dashboard/projects')",context);
  vm.runInContext('signOutTab()',context);
  assert.equal(state.get('one-tab-signed-out'),'1');
  assert.equal(state.has('one-token'),false);
  assert.equal(context.chatDrafts.size,0);
  assert.deepEqual(stopped,['dashboard','project']);
  resolveResponse({status:200,ok:true,json:async()=>({secret:'private fixture'})});
  await assert.rejects(delayed,/访问已锁定/u);
});

test('reload, cached back navigation and manual reentry respect the local exit flag', async () => {
  const elements=new Map(), state=new Map([['one-tab-signed-out','1']]), events=[];
  const window={}, document={body:{style:{}}};
  const context=vm.createContext({
    window,document,view:'总览',dashboardTimer:null,accessLocked:false,token:'',
    $:id=>{if(!elements.has(id))elements.set(id,{append(){},click(){}});return elements.get(id);},
    newProject(){}, upload(){}, newKnowledge(){}, initBackground(){}, signOutTab(){},
    make(){}, button(){}, stopDashboardRefresh(){}, stopProjectRefresh(){},
    tabLogoutKey:'one-tab-signed-out',tabSignedOut:()=>state.has('one-tab-signed-out'),
    load:()=>events.push('load'),lockAccess:()=>{events.push('lock');context.accessLocked=true;},
    location:{reload:()=>events.push('reload')},
    sessionStorage:{setItem:(k,v)=>state.set(k,v),removeItem:k=>state.delete(k)},
    modal(_name,_fields,submit){context.reenter=submit;},
  });
  vm.runInContext(app.slice(app.indexOf('window.onpagehide='),app.indexOf('let closeProductClip=')),context);
  const start=app.indexOf("$('new').onclick=newProject;");
  vm.runInContext(app.slice(start),context);
  assert.deepEqual(events,['lock']); // startup doesn't load private data when signed out
  context.accessLocked=false; // simulate an unlocked document restored from cache
  window.onpagehide({persisted:true});
  assert.equal(document.body.style.visibility,'hidden');
  window.onpageshow({persisted:true});
  assert.deepEqual(events,['lock','lock']);
  assert.equal(document.body.style.visibility,'');
  elements.get('token').onclick();
  await context.reenter({token:'new-synthetic'});
  assert.equal(state.has('one-tab-signed-out'),false);
  assert.equal(state.get('one-token'),'new-synthetic');
  assert.equal(events.at(-1),'reload');
});
