// Run the unmodified browser component against a deterministic DOM/API fixture.
// No token, fetch, platform call, app startup or remote service is required.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = require('node:fs').readFileSync(
  require('node:path').join(__dirname, '../static/social_drafts_ui.js'), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));
const base = '/projects/52', draftPath = base + '/social/drafts';
const rows = [
  {id: 101, name: 'view.png', kind: 'file'},
  {id: 102, name: 'clip.mp4', kind: 'video'},
  {id: 103, name: 'not-an-image.pdf', kind: 'file'},
  {id: 104, name: 'private.png', kind: 'file', project_id: 55},
  {id: 105, name: 'other-view.png', kind: 'file'},
];
const project = {project: {id: 52, name: 'Test'}, assets: rows};

class Node {
  constructor(tag) {
    this.tag = tag; this.children = []; this.value = ''; this.text = '';
  }
  get isConnected() { return this.tag === 'host' || !!this.parent?.isConnected; }
  get textContent() { return this.text + this.children.map(x => x.textContent).join(' '); }
  set textContent(value) { this.text = value; this.replaceChildren(); }
  append(...children) {
    for (const node of children) {
      if (this.tag === 'select' && !this.children.length) this.value = node.value;
      this.children.push(node); node.parent = this;
    }
  }
  replaceChildren(...nodes) {
    for (const child of this.children) child.parent = null;
    this.children = []; this.append(...nodes);
  }
  remove() { if (this.parent) this.parent.children.splice(this.parent.children.indexOf(this), 1); this.parent = null; }
  focus() { this.focused = true; }
  setAttribute(name, value) { this[name] = value; }
  *walk() { yield this; for (const c of this.children) yield* c.walk(); }
}

function fixture(pid = 52, readDraftMedia) {
  const host = new Node('host'), calls = [], timers = new Map();
  let active = pid, nonce = 0, serial = 0;
  const window = {AbortController, crypto: {getRandomValues(bytes) {return bytes.fill(++nonce);}}};
  const downloads = [], revoked = [];
  const document = {body: new Node('host'), createElement: tag => {
    const n = new Node(tag); n.click = () => downloads.push([n.href, n.download]); return n;
  }};
  window.URL = {createObjectURL: blob => 'blob:' + blob, revokeObjectURL: url => revoked.push(url)};
  vm.runInNewContext(source, {window, document,
    setTimeout(fn, ms) {timers.set(++serial, {fn, ms}); return serial;},
    clearTimeout(id) {timers.delete(id);},
  });
  function api(url, body, method, signal) {
    return new Promise((resolve, reject) => calls.push({url, body, method, signal, resolve, reject}));
  }
  const mount = projectId => window.OneSocialDrafts.mount(host,
    {projectId, api, readDraftMedia, isCurrent: id => id === active});
  const close = mount(pid);
  const all = tag => [...host.walk()].filter(x => x.tag === tag);
  const status = () => [...host.walk()].find(x => x.role === 'status')?.textContent;
  const [asset, platform, style, color] = all('select');
  const [account] = all('input'), [caption] = all('textarea');
  const button = label => all('button').find(b => b.textContent === label);
  const refresh = button('刷新素材'), save = button('保存本地草稿');
  const titles = () => all('p').filter(p => p.lang === 'en').map(p => p.textContent);
  async function start() {
    assert.equal(calls[0].url, base);
    assert.equal(calls[0].method, 'GET');
    calls[0].resolve(project);
    await flush();
    asset.value = '101'; platform.value = 'facebook';
    account.value = 'shop.us'; caption.value = '  Test shoes  '; caption.oninput();
  }
  function switchTo(id) {active = id;}
  return {host, calls, mount, close, timers, all, status, switchTo, start, downloads, revoked,
          save, refresh, asset, platform, account, caption, window, style, color, button, titles};
}

const receipt = (fields = {}) => ({id: 5, project_id: 52, account_ref: 'shop.us',
  platform: 'facebook', asset_id: 101, caption: 'Test shoes',
  status: 'local_draft', submitted: false, published: false, ...fields});

test('only current-project media is selectable, controls lock and readback precedes success', async () => {
  const f = fixture();
  await f.start();
  assert.deepEqual(f.asset.children.map(opt=>opt.value), ['', '101', '102', '105']);
  assert.deepEqual(f.platform.children.map(opt=>opt.value), ['tiktok','facebook','instagram','youtube']);
  const privateText = '<img src=x onerror=alert(0)> & Cafe\u0301';
  f.caption.value = privateText;
  const action = f.save.onclick();
  f.save.onclick(); f.refresh.onclick();
  assert.equal(f.calls.length, 2);
  const outbound = f.calls[1];
  assert.equal(outbound.method, 'POST');
  assert.equal(outbound.url, draftPath);
  const normalized = privateText.normalize('NFC');
  assert.deepEqual(JSON.parse(JSON.stringify(outbound.body)), {
    account_ref: 'shop.us', caption: normalized, platform: 'facebook',
    asset_id: 101, idempotency_key: 'draft-' + '01'.repeat(16),
  });
  assert.ok(f.save.disabled && f.refresh.disabled && f.account.disabled && f.caption.disabled);
  outbound.resolve(receipt({caption:normalized, duplicate:false}));
  await flush();
  assert.equal(f.calls[2].method, 'GET');
  assert.equal(f.calls[2].url, draftPath + '/5');
  assert.equal(f.calls[2].body, undefined);
  assert.doesNotMatch(f.status(), /已保存/);
  f.calls[2].resolve(receipt({caption:normalized}));
  await action;
  assert.match(f.status(), /已保存并读回本地草稿 #5。未提交平台、未发布/);
  assert.ok(f.host.textContent.includes(normalized));
  assert.equal(f.all('img').length, 0);
  assert.ok(!f.save.disabled && !f.caption.disabled);
  assert.equal(f.timers.size, 0);
});

test('ambiguous POST retries with the same key; failed readback retries GET only', async () => {
  const f = fixture();
  await f.start();
  let action = f.save.onclick();
  const originalKey = f.calls[1].body.idempotency_key;
  f.calls[1].reject(Error('private transport details')); await action;
  assert.doesNotMatch(f.host.textContent, /private transport details/);
  assert.match(f.save.textContent, /原请求重试/);
  action = f.save.onclick();
  assert.equal(f.calls[2].body.idempotency_key, originalKey);
  f.calls[2].resolve(receipt({duplicate:true})); await flush();
  f.calls[3].reject(Error('temporary outage')); await action;
  assert.match(f.status(), /读回未核实/);
  action = f.save.onclick();
  assert.equal(f.calls[4].method, 'GET');
  f.calls[4].resolve(receipt()); await action;
  assert.match(f.status(), /已复用并读回/);
  assert.equal(f.calls.filter(r=>r.method==='POST').length, 2);
  f.caption.value = 'New text'; f.caption.oninput();
  assert.doesNotMatch(f.host.textContent, /已复用并读回|Test shoes/);
  action = f.save.onclick();
  assert.notEqual(f.calls[5].body.idempotency_key, originalKey);
  f.calls[5].reject(Error('紧急停止中，不创建草稿')); await action;
  assert.match(f.status(), /紧急停止/);
});

test('auth/project and media boundaries fail closed before save', async () => {
  const none = fixture(null);
  assert.equal(none.calls.length, 0);
  assert.match(none.host.textContent, /先在项目中心/);
  const f = fixture();
  f.calls[0].resolve({...project, project:{id:9, name:'wrong project'}});
  await flush();
  assert.ok(f.save.disabled);
  assert.doesNotMatch(f.host.textContent, /wrong project|view.png/);
  let call = f.refresh.onclick();
  f.calls[1].reject(Error('private reason')); await call;
  assert.doesNotMatch(f.host.textContent, /private reason/);
  call = f.refresh.onclick();
  f.calls[2].resolve({...project, assets:[]}); await call;
  assert.match(f.status(), /暂无可用素材/);
  const g = fixture(); await g.start();
  g.asset.value = '104'; await g.save.onclick();
  g.asset.value = '101'; g.account.value = 'not an alias'; await g.save.onclick();
  g.account.value = 'ok'; g.caption.value = ' '; await g.save.onclick();
  assert.equal(g.calls.length, 1);
  g.caption.value = 'ok'; g.switchTo(93); await g.save.onclick();
  assert.equal(g.calls.length, 1);
  assert.equal(g.host.children.length, 0);
});

test('discard mismatched or remote POST receipts; never read an untrusted draft ID', async () => {
  for (const changes of [{published:true}, {submitted:true}, {status:'posted'}, {id:'../other'},
    {project_id:59}, {asset_id:102}, {caption:'wrong'}, {account_ref:'other'}, {platform:'instagram'}]) {
    const f = fixture(); await f.start();
    const action = f.save.onclick();
    f.calls[1].resolve(receipt({duplicate:false,...changes})); await action;
    assert.equal(f.calls.length, 2);
    assert.doesNotMatch(f.status(), /已保存|已复用/);
  }
});

test('GET receipts must match draft and content; reuploaded equal bytes may reuse older media', async () => {
  for (const changes of [{id:77}, {asset_id:102}, {project_id:5}, {submitted:true}, {caption:'wrong'}]) {
    const f = fixture(); await f.start();
    const action = f.save.onclick();
    f.calls[1].resolve(receipt({duplicate:false})); await flush();
    f.calls[2].resolve(receipt(changes)); await action;
    assert.match(f.status(), /读回未核实/);
    assert.equal(f.all('strong').length, 0);
  }
  const f = fixture(); await f.start();
  const action = f.save.onclick();
  f.calls[1].resolve(receipt({duplicate:true, asset_id:105})); await flush();
  f.calls[2].resolve(receipt({asset_id:105})); await action;
  assert.match(f.host.textContent, /#105 · other-view.png（已复用旧稿素材，请核对）/);
});

test('switch or teardown during POST/GET blocks stale UI and cross-project follow-up', async () => {
  const f = fixture(); await f.start();
  const save = f.save.onclick();
  f.switchTo(99); f.calls[1].resolve(receipt({duplicate:false})); await save;
  assert.equal(f.calls.length, 2);
  assert.equal(f.host.children.length, 0);
  const g = fixture(); await g.start();
  const action = g.save.onclick();
  g.calls[1].resolve(receipt({duplicate:false})); await flush();
  g.switchTo(9);
  const newClose = g.mount(9);
  assert.equal(g.calls[2].signal.aborted, true);
  assert.equal(g.calls[3].url, '/projects/9');
  g.calls[3].resolve({project:{id:9,name:'fresh'},assets:[]});
  g.calls[2].resolve(receipt()); await action; await flush();
  g.close();
  assert.match(g.host.textContent, /fresh/);
  assert.doesNotMatch(g.host.textContent, /Test shoes|view.png|shop.us/);
  assert.equal(g.caption.value, '');
  newClose();
  assert.equal(g.host.children.length, 0);
});

test('timeout aborts old request, keeps draft and never retries automatically', async () => {
  const f = fixture(); await f.start();
  const action = f.save.onclick();
  const [timer] = f.timers.values();
  assert.equal(timer.ms, 30000);
  timer.fn();
  assert.equal(f.calls[1].signal.aborted, true);
  await action;
  f.calls[1].resolve(receipt({duplicate:true})); await flush();
  assert.equal(f.calls.length, 2);
  assert.match(f.status(), /未确认/);
  assert.equal(f.caption.value, '  Test shoes  ');
  assert.equal(f.timers.size, 0);
});

test('a purported duplicate with a different media type cannot be confirmed', async () => {
  const f = fixture(); await f.start();
  const action = f.save.onclick();
  f.calls[1].resolve(receipt({duplicate:true, asset_id:102})); await flush();
  if (f.calls[2]) f.calls[2].resolve(receipt({asset_id:102}));
  await action;
  assert.equal(f.calls.length, 2);
  assert.doesNotMatch(f.status(), /已复用|已保存/);
});

test('English hooks use only confirmed choices and the active platform, with no requests', async () => {
  const f = fixture();
  f.calls[0].resolve({...project, assets:[{id:101, kind:'image', name:'authentic-red-loafers-sale.png'}]});
  await flush();
  assert.ok(!f.all('details')[0].open);
  assert.match(f.host.textContent, /不识别图片/);
  f.asset.value = '101'; f.asset.onchange();
  f.button('生成 TikTok 英文标题').onclick();
  assert.ok(f.titles().every(t => t.includes('shoes') && !/red|loafers|sale|authentic/i.test(t)));
  f.style.value = 'sneakers'; f.style.onchange();
  assert.equal(f.titles().length, 0);
  f.color.value = 'black'; f.color.onchange();
  const unique = new Set();
  for (const [platform, label] of [['tiktok','TikTok'],['facebook','Facebook'],
    ['instagram','Instagram'],['youtube','YouTube']]) {
    f.platform.value = platform; f.platform.onchange();
    assert.equal(f.titles().length, 0);
    f.button('生成 ' + label + ' 英文标题').onclick();
    assert.equal(f.titles().length, 3);
    for (const t of f.titles()) {
      assert.match(t, /black sneakers/i);
      assert.doesNotMatch(t, /authentic|sale|stock|best.?seller|genuine|\$|red|loafers|\.png|[\u4e00-\u9fff]/i);
      unique.add(t);
    }
  }
  assert.equal(unique.size, 12);
  f.color.value = 'authentic'; f.color.oninput();
  f.button('生成 YouTube 英文标题').onclick();
  assert.equal(f.titles().length, 0);
  assert.equal(f.caption.value, '');
  assert.equal(f.calls.length, 1);
});

test('hooks never overwrite copy; explicit adoption still needs the existing save and readback', async () => {
  const f = fixture(); await f.start();
  f.button('生成 Facebook 英文标题').onclick();
  const title = f.titles()[0], use = f.button('采用'), copy = f.button('复制');
  assert.ok(use.disabled);
  use.onclick();
  assert.equal(f.caption.value, '  Test shoes  ');
  await copy.onclick();
  assert.match(f.host.textContent, /长按或选中/);
  const clipboard = [];
  f.window.navigator = {clipboard: {writeText: async t => clipboard.push(t)}};
  await copy.onclick();
  assert.deepEqual(clipboard, [title]);
  assert.equal(f.caption.value, '  Test shoes  ');
  f.caption.value = ''; f.caption.oninput();
  assert.ok(!use.disabled);
  use.onclick();
  assert.equal(f.caption.value, title);
  assert.ok(f.caption.focused && use.disabled);
  assert.equal(f.calls.length, 1);
  const action = f.save.onclick();
  assert.ok(use.disabled && copy.disabled && f.style.disabled && f.color.disabled);
  assert.deepEqual(JSON.parse(JSON.stringify(f.calls[1].body)), {
    platform:'facebook', account_ref:'shop.us', asset_id:101,
    caption:title, idempotency_key:'draft-' + '01'.repeat(16),
  });
  f.calls[1].resolve(receipt({caption:title, duplicate:false})); await flush();
  f.calls[2].resolve(receipt({caption:title})); await action;
  assert.match(f.status(), /已保存并读回本地草稿 #5。未提交平台、未发布/);
  assert.equal(f.calls.length, 3);
});

test('asset, platform and project changes invalidate previous suggestions and clipboard actions', async () => {
  const f = fixture(); await f.start();
  f.caption.value = ''; f.caption.oninput();
  f.style.value = 'boots'; f.color.value = 'brown';
  const clipboard = [];
  f.window.navigator = {clipboard:{writeText:async t => clipboard.push(t)}};
  for (const change of ['platform','asset','project']) {
    const target = change === 'platform' ? 'Facebook' : 'YouTube';
    f.button('生成 ' + target + ' 英文标题').onclick();
    const use = f.button('采用'), copy = f.button('复制');
    if (change === 'platform') {
      f.platform.value = 'youtube'; f.platform.oninput();
      assert.equal(f.color.value, 'brown');
    } else if (change === 'asset') {
      f.asset.value = '102'; f.asset.onchange();
      assert.equal(f.color.value, '');
      assert.equal(f.style.value, '');
    } else f.switchTo(53);
    use.onclick(); await copy.onclick();
    assert.equal(f.caption.value, '');
    assert.deepEqual(clipboard, []);
    assert.equal(f.calls.length, 1);
  }
});

const created='2026-12-15 10:15:42';
const entry=(props={})=>({id:5,project_id:52,platform:'facebook',account_ref:'shop.us',created,...props});
const draftDetail=(props={})=>receipt({created,...props});
function openHistory(f){
  const box=f.all('details').find(node=>node.children[0]?.textContent==='最近保存的草稿');
  assert.ok(box && !box.open);
  box.open=true;box.ontoggle();
  return {box,refresh:f.button('读取最近草稿')};
}

test('an explicit recent list and detail read restore only a preview, with manual clipboard copy',async()=>{
  const f=fixture();await f.start();
  const {box,refresh}=openHistory(f);
  assert.equal(f.calls.length,1);
  const reading=refresh.onclick();
  await refresh.onclick();
  assert.deepEqual(f.calls.map(({method,url})=>[method,url]),[['GET',base],['GET',draftPath]]);
  assert.equal(f.calls[1].body,undefined);
  assert.ok(refresh.disabled && !f.save.disabled && !f.caption.disabled);
  f.calls[1].resolve({project_id:52,drafts:[
    entry({caption:'should never use list caption'}),entry({id:4,platform:'youtube',account_ref:'video.us'}),
  ]});await reading;
  assert.match(box.textContent,/#5 · Facebook · shop.us/);
  assert.match(box.textContent,/#4 · YouTube · video.us/);
  assert.match(box.textContent,/2026-12-15 10:15:42 UTC/);
  assert.doesNotMatch(box.textContent,/should never use list caption/);
  assert.equal(f.calls.length,2);
  const action=f.button('查看草稿').onclick();
  assert.equal(f.calls[2].url,draftPath+'/5');
  assert.equal(f.calls[2].method,'GET');
  assert.ok(f.button('查看草稿').disabled);
  const saved='Old caption <img src=x onerror=alert(1)>\nsecond line';
  f.calls[2].resolve(draftDetail({caption:saved,asset_id:987}));
  await action;
  assert.ok(box.textContent.includes(saved));
  assert.match(box.textContent,/未提交、未发布/);
  assert.deepEqual(f.all('img'),[]);
  assert.equal(f.caption.value,'  Test shoes  ');
  assert.equal(f.account.value,'shop.us');
  const copy=f.button('复制草稿文案'), clipboard=[];
  await copy.onclick();
  assert.match(box.textContent,/无法自动复制/);
  f.window.navigator={clipboard:{writeText:async text=>clipboard.push(text)}};
  await copy.onclick();
  assert.deepEqual(clipboard,[saved]);
  assert.match(box.textContent,/已复制草稿文案/);
  assert.equal(f.caption.value,'  Test shoes  ');
  assert.equal(f.calls.length,3);
  assert.equal(f.timers.size,0);
});

test('reject malformed or cross-project history lists, without claiming an empty project',async()=>{
  const f=fixture();await f.start();
  const {box,refresh}=openHistory(f);
  for(const response of [
    {project_id:999,drafts:[entry()]},
    {project_id:52,drafts:[entry(),entry({id:6,project_id:4})]},
    {project_id:52,drafts:[entry(),entry()]},
    {project_id:52,drafts:[entry({id:'../other'})]},
    {project_id:52,drafts:[entry({platform:'unexpected'})]},
    {project_id:52,drafts:[entry({created:'invalid time'})]},
    {project_id:52,drafts:Array.from({length:21},(_,i)=>entry({id:i+1}))},
  ]){
    const reading=refresh.onclick();
    f.calls.at(-1).resolve(response);await reading;
    assert.match(box.textContent,/未能读取本项目/);
    assert.doesNotMatch(box.textContent,/本项目还没有|Facebook · shop.us/);
    assert.equal(f.button('查看草稿'),undefined);
    assert.equal(refresh.disabled,false);
  }
  const reading=refresh.onclick();
  f.calls.at(-1).resolve({project_id:52,drafts:[]});await reading;
  assert.match(box.textContent,/本项目还没有已保存的草稿/);
  assert.ok(f.calls.every(({method})=>method==='GET'));
});

test('detail must match listed metadata and local-only flags; unavailable or changed originals never render',async()=>{
  const f=fixture();await f.start();
  const {box,refresh}=openHistory(f);
  const reading=refresh.onclick();f.calls.at(-1).resolve({project_id:52,drafts:[entry()]});await reading;
  const view=f.button('查看草稿');
  for(const changed of [{id:9},{project_id:1},{platform:'tiktok'},{account_ref:'external'},
    {status:'submitted'},{submitted:true},{published:true},{published:0},{created:'2026-01-01 00:00:00'},
    {asset_id:'4'},{caption:'\u0000 invalid caption'}]){
    const action=view.onclick();
    f.calls.at(-1).resolve(draftDetail({caption:'must not display',...changed}));await action;
    assert.match(box.textContent,/未能核实这份本地草稿/);
    assert.doesNotMatch(box.textContent,/must not display|invalid caption/);
    assert.equal(f.button('复制草稿文案'),undefined);
    assert.equal(view.disabled,false);
  }
  for(const reason of ['草稿素材已变化，不能按原稿重放','草稿不存在或不可访问']){
    const action=view.onclick();
    f.calls.at(-1).reject(Error(reason));await action;
    assert.ok(box.textContent.includes(reason));
    assert.equal(f.button('复制草稿文案'),undefined);
  }
  assert.equal(f.caption.value,'  Test shoes  ');
});

test('history timeouts and collapse free controls; late results cannot cross projects or replace a fresh list',async()=>{
  const f=fixture();await f.start();
  const {box,refresh}=openHistory(f);
  let reading=refresh.onclick(), abandoned=f.calls.at(-1);
  const [timer]=f.timers.values();
  assert.equal(timer.ms,30000);
  timer.fn();await reading;
  assert.ok(abandoned.signal.aborted && !refresh.disabled);
  assert.match(box.textContent,/未能读取本项目/);

  reading=refresh.onclick();const folded=f.calls.at(-1);
  box.open=false;box.ontoggle();
  assert.ok(folded.signal.aborted && !refresh.disabled);
  box.open=true;box.ontoggle();
  const fresh=refresh.onclick();
  f.calls.at(-1).resolve({project_id:52,drafts:[entry({id:4,account_ref:'fresh'})]});
  abandoned.resolve({project_id:52,drafts:[entry({account_ref:'timeout'})]});
  folded.resolve({project_id:52,drafts:[entry({account_ref:'folded'})]});
  await Promise.all([fresh,reading]);
  assert.match(box.textContent,/#4 · Facebook · fresh/);
  assert.doesNotMatch(box.textContent,/timeout|folded/);
  const staleView=f.button('查看草稿'), view=staleView.onclick(), former=f.calls.at(-1);
  f.switchTo(9);const stop=f.mount(9);
  assert.equal(former.signal.aborted,true);
  f.calls.at(-1).resolve({project:{id:9,name:'Project Nine'},assets:[]});
  former.resolve(draftDetail({id:4,account_ref:'fresh',caption:'Secret old copy'}));
  await view;await flush();
  await staleView.onclick();
  assert.match(f.host.textContent,/Project Nine/);
  assert.doesNotMatch(f.host.textContent,/Secret old copy|Facebook · fresh/);
  assert.equal(f.timers.size,0);
  stop();
});

test('the recent browser and composer keep their requests independent',async()=>{
  const f=fixture();await f.start();
  const {box,refresh}=openHistory(f);
  const reading=refresh.onclick(), list=f.calls[1];
  const saving=f.save.onclick(), write=f.calls[2];
  assert.deepEqual([list.method,write.method],['GET','POST']);
  box.open=false;box.ontoggle();
  assert.equal(list.signal.aborted,true);
  assert.equal(write.signal.aborted,false);
  write.resolve(receipt({duplicate:false}));await flush();
  f.calls[3].resolve(receipt());
  await Promise.all([saving,reading]);
  assert.match(f.status(),/已保存并读回本地草稿/);
  assert.equal(f.caption.value,'  Test shoes  ');
  assert.equal(f.timers.size,0);
});

test('original draft download requires the viewed version; closing suppresses a late response', async () => {
  const attempts = [];
  const f = fixture(52, (url, version, signal) => new Promise((resolve, reject) =>
    attempts.push({url, version, signal, resolve, reject})));
  await f.start();
  const history = f.all('details').find(n => n.textContent.includes('最近保存的草稿'));
  history.open = true;
  const first = f.button('读取最近草稿').onclick();
  const date = '2026-11-21 12:00:00', version = 'a'.repeat(64);
  f.calls.at(-1).resolve({project_id: 52, drafts: [{
    id: 5, project_id: 52, platform: 'facebook', account_ref: 'shop.us', created: date
  }]});
  await first;
  const next = f.button('查看草稿').onclick();
  f.calls.at(-1).resolve(receipt({created: date, media_version: version}));
  await next;
  const button = f.button('下载这份草稿的素材');
  const download = button.onclick();
  button.onclick();
  assert.equal(attempts.length, 1);
  assert.equal(attempts[0].url, draftPath + '/5/media');
  assert.equal(attempts[0].version, version);
  attempts[0].resolve({name: 'original.png', blob: 'exact'});
  await download;
  assert.deepEqual(f.downloads, [['blob:exact', 'original.png']]);
  for (const timer of f.timers.values()) if (timer.ms === 1000) timer.fn();
  assert.deepEqual(f.revoked, ['blob:exact']);
  const failure = button.onclick();
  attempts[1].reject(Error('草稿素材已变化，不能按原稿重放'));
  await failure;
  assert.match(history.textContent, /草稿素材已变化/);
  const abandoned = button.onclick();
  history.open = false;
  history.ontoggle();
  assert.equal(attempts[2].signal.aborted, true);
  attempts[2].resolve({name: 'different.png', blob: 'not-shown'});
  await abandoned;
  assert.equal(f.downloads.length, 1);
});

const postedTime = '2026-12-16 01:02:03', hash = 'a'.repeat(64);
const markReceipt = (fields = {}) => ({id: 5, project_id: 52, status: 'user_reported',
  platform_verified: false, manual_posted_at: postedTime, ...fields});
async function loadMarkHistory(f, listFields = {}, detailFields = {}) {
  await f.start();
  const {box, refresh} = openHistory(f);
  const list = refresh.onclick();
  f.calls.at(-1).resolve({project_id: 52, drafts: [entry(listFields)]});
  await list;
  const detail = f.button('查看草稿').onclick();
  f.calls.at(-1).resolve(draftDetail({media_version: hash, ...detailFields}));
  await detail;
  return box;
}
const confirmLabel = '确认：我已在平台手动发布';

test('manual mark needs two explicit clicks, supports cancel, and records only a matching local receipt', async () => {
  const f = fixture(52, () => {});
  const box = await loadMarkHistory(f);
  f.button('登记手动发布').onclick();
  assert.equal(f.calls.length, 3);
  assert.match(box.textContent, /不会发送到平台/);
  const abandoned = f.button(confirmLabel);
  f.button('取消登记').onclick();
  abandoned.onclick();
  assert.equal(f.calls.length, 3);
  f.button('登记手动发布').onclick();
  const confirm = f.button(confirmLabel), action = confirm.onclick();
  confirm.onclick();
  assert.equal(f.calls.length, 4);
  const post = f.calls.at(-1);
  assert.equal(post.url, draftPath + '/5/manual-post');
  assert.equal(post.method, 'POST');
  assert.deepEqual(JSON.parse(JSON.stringify(post.body)), {media_version: hash});
  assert.doesNotMatch(box.textContent, /你已登记手动发布/);
  post.resolve(markReceipt());
  await action;
  assert.match(box.textContent, /你已登记手动发布 · 平台未核验/);
  assert.match(box.textContent, /避免重复发布/);
  assert.ok(f.button('复制草稿文案') && f.button('下载这份草稿的素材'));
  assert.equal(f.button('登记手动发布'), undefined);
});

test('ambiguous manual mark requires a new detail read and never retries POST automatically', async () => {
  for (const result of [
    markReceipt({project_id: 53}), markReceipt({id: 6}), markReceipt({platform_verified:true}),
    markReceipt({status:'published'}), markReceipt({manual_posted_at:'2026-02-30 01:02:03'}), null,
  ]) {
    const f = fixture(), box = await loadMarkHistory(f);
    f.button('登记手动发布').onclick();
    const action = f.button(confirmLabel).onclick(), call = f.calls.at(-1);
    if (result) call.resolve(result); else call.reject(Error('transport error'));
    await action;
    assert.match(box.textContent, /登记结果未确认/);
    assert.doesNotMatch(box.textContent, /你已登记手动发布/);
    assert.equal(f.calls.length, 4);
    assert.equal(f.button('登记手动发布'), undefined);
    const detail = f.button('查看草稿').onclick();
    assert.equal(f.calls.at(-1).method, 'GET');
    f.calls.at(-1).resolve(draftDetail({media_version: hash, manual_posted_at: postedTime}));
    await detail;
    assert.match(box.textContent, /你已登记手动发布 · 平台未核验/);
    assert.equal(f.calls.filter(c => c.method === 'POST').length, 1);
  }
});

test('recorded details load read-only; conflicting or invalid timestamp does not offer marking', async () => {
  const listFields = {manual_posted_at: postedTime};
  for (const detailFields of [listFields, {}, {manual_posted_at: 'not-a-timestamp'}]) {
    const f = fixture();
    const box = await loadMarkHistory(f, listFields, detailFields);
    assert.match(box.textContent, /你已登记手动发布 · 平台未核验/);
    if (!detailFields.manual_posted_at || detailFields.manual_posted_at !== postedTime) {
      assert.match(box.textContent, /未能核实这份本地草稿/);
    } else {
      assert.match(box.textContent, /避免重复发布/);
    }
    assert.equal(f.calls.every(c => c.method === 'GET'), true);
    assert.equal(f.button('登记手动发布'), undefined);
  }
});

test('closing or switching projects during a manual mark suppresses its late receipt', async () => {
  for (const close of [true, false]) {
    const f = fixture(), box = await loadMarkHistory(f);
    f.button('登记手动发布').onclick();
    const action = f.button(confirmLabel).onclick(), post = f.calls.at(-1);
    if (close) {
      box.open = false; box.ontoggle();
      assert.equal(post.signal.aborted, true);
    } else f.switchTo(99);
    post.resolve(markReceipt());
    await action;
    assert.doesNotMatch(box.textContent, /你已登记手动发布/);
    assert.equal(f.calls.length, 4);
  }
});
