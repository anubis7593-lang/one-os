const {test}=require('node:test');
const assert=require('node:assert/strict');
const {spawnSync}=require('node:child_process');
const {readFileSync}=require('node:fs');
const {resolve}=require('node:path');
const vm=require('node:vm');

const png=[
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC',
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgUPgPAAFDASDGsDyZAAAAAElFTkSuQmCC',
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNg2O0CAAG+AQBJZMIKAAAAAElFTkSuQmCC',
].map(b64=>new Blob([Buffer.from(b64,'base64')],{type:'image/png'}));
const ok=(image=png[0])=>({ok:true,blob:async()=>image});
const invalid=(detail='处理失败')=>({ok:false,status:422,json:async()=>({detail})});

function harness(editor,{fileToB64=async file=>file.data,respond=()=>ok()}={}){
  const app=readFileSync(resolve(__dirname,'../static/app.js'),'utf8');
  const between=app.slice(app.indexOf('let closeProductClip=null;'),app.indexOf('function shape(tag,attrs)'));
  class Element{
    constructor(tag,text=''){this.tag=tag;this.textContent=text;this.children=[];this.style={};this.files=[];this._value='';}
    set value(value){this._value=value;if(this.type==='file'&&!value)this.files=[];}
    get value(){return this._value;}
    get isConnected(){return this.tag==='main'||!!this.parent?.isConnected;}
    append(...nodes){for(const node of nodes)node.parent=this;this.children.push(...nodes);}
    replaceChildren(...nodes){for(const node of this.children)node.parent=null;this.children=[];this.append(...nodes);}
    setAttribute(){}
    addEventListener(type, cb){this[type]=cb;}
    *walk(){yield this;for(const child of this.children)yield*child.walk();}
  }
  const make=(tag,value)=>new Element(tag,value);
  const add=(root,...nodes)=>{root.append(...nodes);return root;};
  const button=(label,onclick)=>Object.assign(make('button',label),{onclick});
  const sent=[], root=make('main'), blobs=new Map(), revoked=[];
  let nextUrl=0, time=Date.now();
  const context=vm.createContext({
    $:id=>{assert.equal(id,'main');return root;},
    window:{OneProductMaskEditor:editor},make,add,button,panel:name=>add(make('section'),make('h3',name)),selected:42,accessLocked:false,token:'synthetic',
    apiBase:'http://local.test/api',fileToB64,
    sessionFetch:async(url,opts)=>{const body=JSON.parse(opts.body);sent.push([url,body]);return respond(body);},
    ensureAccess(){},Blob,Date:{now:()=>time},
    URL:{createObjectURL(blob){const url='blob:test/'+(++nextUrl);blobs.set(url,blob);return url;},
      revokeObjectURL(url){revoked.push(url);blobs.delete(url);}},
  });
  const leave=vm.runInContext(between+'\nproductMedia();()=>closeProductClip?.()',context);
  const selectProject=pid=>{context.selected=pid;};
  const clickLink=link=>{
    let prevented=false;
    link.click?.({preventDefault(){prevented=true;}});
    return !prevented;
  };
  const image=root.children[0];
  const named=text=>[...image.walk()].find(n=>n.textContent===text);
  const field=text=>[...image.walk()].find(n=>n.tag==='label'&&n.children[0]?.textContent===text).children[1];
  const detail=text=>[...image.walk()].find(n=>n.tag==='details'&&n.children[0]?.textContent===text);
  return {named,field,sent,image,leave,detail,blobs,revoked,selectProject,clickLink,elapse:ms=>{time+=ms;}};
}
const file=(name,data)=>({name,data,size:data.length});
test('optional subject and scene masks have different request fields and can be removed',async()=>{
  const h=harness();
  h.field('上传商品图（最多 10 张）').files=[file('one.png','subject')];
  h.field('上传背景图').files=[file('background.png','scene')];
  h.field('商品主体蒙版').files=[file('piece.png','matte')];
  h.field('黑白修补蒙版').files=[file('retouch.png','repair')];
  h.field('清景方式').value='horizontal';
  h.field('商品主体蒙版').change();
  await h.named('生成').onclick();
  assert.deepEqual(h.sent[0],['http://local.test/api/projects/42/product-background',
    {product:'subject',background:'scene',cleanup_mask:'repair',cleanup_direction:'horizontal',product_mask:'matte'}]);
  h.named('移除商品蒙版').onclick();
  await h.named('生成').onclick();
  assert.ok(!('product_mask' in h.sent[1][1]));
  assert.equal(h.sent[1][1].cleanup_mask,'repair');
});
test('one subject mask cannot silently apply to more than one item',async()=>{
  const h=harness();
  h.field('上传商品图（最多 10 张）').files=[file('one.png','subject'),file('two.png','other')];
  h.field('上传背景图').files=[file('background.png','scene')];
  h.field('商品主体蒙版').files=[file('piece.png','matte')];
  h.field('商品主体蒙版').change();
  await h.named('生成').onclick();
  assert.equal(h.sent.length,0);
  assert.ok(h.named('商品主体蒙版只能配一张商品图，批量时请移除蒙版。'));
  h.named('移除商品蒙版').onclick();
  await h.named('生成').onclick();
  assert.equal(h.sent.length,2);
  assert.ok(h.sent.every(([,body])=>!('product_mask' in body)));
});

test('local outline never sends before confirmation and is discarded on image change',async()=>{
  let current,disposeCalls=0;
  const h=harness({mount(_host,_file,cb){current=cb;return ()=>{disposeCalls++};}});
  const picker=h.field('上传商品图（最多 10 张）');
  const original=file('subject.jpg','initial');
  picker.files=[original];
  h.field('上传背景图').files=[file('background.png','scene')];
  picker.change();
  h.named('在图上圈选商品').onclick();
  assert.equal(h.named('生成').disabled,true);
  await h.named('生成').onclick();
  assert.deepEqual(h.sent,[]);
  current.onConfirm(file('mask.png','drawn'));
  await h.named('生成').onclick();
  assert.equal(h.sent[0][1].product_mask,'drawn');
  h.named('在图上圈选商品').onclick();
  picker.files=[file('subject2.jpg','different')];
  picker.change();
  assert.equal(disposeCalls,1);
  await h.named('生成').onclick();
  assert.equal(h.sent[1][1].product,'different');
  assert.ok(!('product_mask' in h.sent[1][1]));
});

test('replacement images cannot inherit masks from previous files',async()=>{
  const h=harness();
  const item=h.field('上传商品图（最多 10 张）'), scene=h.field('上传背景图');
  item.files=[file('first.jpg','aaaa')];
  scene.files=[file('first-scene.png','bbbb')];
  h.field('商品主体蒙版').files=[file('mask.png','matte')];
  h.field('黑白修补蒙版').files=[file('old.png','repair')];
  h.field('清景方式').value='horizontal';
  item.files=[file('replacement.jpg','cccc')];item.change();
  await h.named('生成').onclick();
  assert.ok(!('product_mask' in h.sent[0][1]));
  assert.equal(h.sent[0][1].cleanup_mask,'repair');
  scene.files=[file('replacement-scene.png','dddd')];scene.change();
  await h.named('生成').onclick();
  assert.ok(!('cleanup_mask' in h.sent[1][1]));
  assert.ok(h.named('已生成 1 / 1 张。 未清理背景原有物体；请核对商品边缘与阴影。'));
});

const shadowLabel='添加轻微接触阴影';
function fillImages(h,items=[file('shoe.png','product')]){
  const shoe=h.field('上传商品图（最多 10 张）'), scene=h.field('上传背景图');
  shoe.files=items;shoe.change();
  scene.files=[file('scene.png','background')];scene.change();
  return {shoe,scene,shadow:h.field(shadowLabel),generate:h.named('生成')};
}

test('contact shadow is sent only after deliberate opt-in and resets for another product or scene',async()=>{
  const h=harness();
  const {shoe,scene,shadow,generate}=fillImages(h);
  assert.equal(shadow.type,'checkbox');
  assert.equal(shadow.checked,false);
  await generate.onclick();
  assert.ok(!Object.hasOwn(h.sent[0][1],'shadow_mode'));

  shadow.checked=true;shadow.change();
  await generate.onclick();
  assert.equal(h.sent[1][1].shadow_mode,'contact');
  assert.ok(!Object.hasOwn(h.sent[1][1],'cleanup_direction'));
  assert.ok(h.named('已生成 1 / 1 张。 未清理背景原有物体；请核对商品边缘与阴影。'));

  shoe.files=[file('other.png','productB')];shoe.change();
  assert.equal(shadow.checked,false);
  await generate.onclick();
  assert.ok(!Object.hasOwn(h.sent[2][1],'shadow_mode'));

  shadow.checked=true;shadow.change();
  scene.files=[file('other-scene.png','sceneB')];scene.change();
  assert.equal(shadow.checked,false);
  await generate.onclick();
  assert.ok(!Object.hasOwn(h.sent[3][1],'shadow_mode'));
});

test('batch holds the shadow option during asynchronous generation',async()=>{
  let resume;
  const pending=new Promise(resolve=>{resume=resolve});
  const h=harness(undefined,{fileToB64:async file=>{await pending;return file.data;}});
  const {shoe,scene,shadow,generate}=fillImages(h,[file('a.png','one'),file('b.png','two')]);
  shadow.checked=true;shadow.change();
  const running=generate.onclick();
  assert.ok([shoe,scene,shadow,generate].every(control=>control.disabled));
  await generate.onclick();
  assert.deepEqual(h.sent,[]);
  resume();
  await running;
  assert.deepEqual(h.sent.map(([,body])=>body.shadow_mode),['contact','contact']);
  assert.ok([shoe,scene,shadow,generate].every(control=>!control.disabled));
});

test('backend contact-shadow rejection reports its reason without claiming a generated file',async()=>{
  const reason='接触阴影需要透明主体或商品主体蒙版。';
  const h=harness(undefined,{respond:()=>({ok:false,status:422,json:async()=>({detail:reason})})});
  const {shadow,generate}=fillImages(h);
  shadow.checked=true;shadow.change();
  await generate.onclick();
  assert.equal(h.sent[0][1].shadow_mode,'contact');
  assert.ok(h.named('生成失败。 shoe.png：'+reason));
  assert.equal(h.named('下载图片'),undefined);
  assert.equal(generate.disabled,false);
});

const sceneOutlineLabel='直接在背景上圈旧鞋和阴影';
const cleanupDetailLabel='背景有旧物？清景选项';
function withOutline(){
  const opened=[];
  const h=harness({mount(host,file,callbacks){
    const edit={host,file,callbacks,disposed:0};opened.push(edit);
    return ()=>{edit.disposed++;};
  }});
  return {...h,opened};
}

test('background drawing stays in advanced options and the confirmed mask is separate from the product',async()=>{
  const h=withOutline(), {scene,generate}=fillImages(h);
  const direction=h.field('清景方式');
  direction.value='vertical';direction.change();
  const button=h.named(sceneOutlineLabel), options=h.detail(cleanupDetailLabel);
  assert.ok(options.children.includes(button));
  assert.equal(Boolean(options.open),false);
  assert.equal(h.image.children.filter(n=>n.tag==='label'&&n.children[1]?.type==='file').length,2);
  options.open=true;options.toggle();
  button.onclick();
  const edit=h.opened[0];
  assert.equal(edit.callbacks.mode,'background');
  assert.equal(edit.file,scene.files[0]);
  assert.equal(generate.disabled,true);
  assert.equal(h.named('在图上圈选商品').disabled,true);
  await generate.onclick();assert.deepEqual(h.sent,[]);
  edit.callbacks.onConfirm(file('drawn-background.png','scene-mask'));
  assert.ok(h.named('已确认背景修补选区，还没生成成品。'));
  assert.equal(h.named('下载图片'),undefined);
  assert.equal(generate.disabled,false);
  assert.equal(direction.children.find(n=>n.value==='auto').disabled,true);

  h.named('在图上圈选商品').onclick();
  const subject=h.opened[1];
  assert.notEqual(subject.host,edit.host);
  assert.notEqual(subject.callbacks.mode,'background');
  subject.callbacks.onConfirm(file('drawn-product.png','product-mask'));
  await generate.onclick();
  assert.deepEqual(h.sent[0][1],{product:'product',background:'background',cleanup_mask:'scene-mask',
    cleanup_direction:'vertical',product_mask:'product-mask'});

  const item=h.field('上传商品图（最多 10 张）');
  item.files=[file('next-shoe.png','next')];item.change();
  await generate.onclick();
  assert.equal(h.sent[1][1].cleanup_mask,'scene-mask');
  assert.ok(!('product_mask' in h.sent[1][1]));
});

test('automatic cleanup excludes drawing and existing masks, but works after removing the manual selection',async()=>{
  const h=withOutline(), {generate}=fillImages(h);
  const direction=h.field('清景方式'), input=h.field('黑白修补蒙版'), draw=h.named(sceneOutlineLabel);
  direction.value='auto';direction.change();
  assert.equal(draw.disabled,true);
  assert.equal(input.disabled,true);
  draw.onclick();assert.deepEqual(h.opened,[]);
  await generate.onclick();
  assert.deepEqual(h.sent[0][1],{product:'product',background:'background',cleanup_direction:'auto'});
  direction.value='horizontal';direction.change();
  draw.onclick();h.opened[0].callbacks.onConfirm(file('mask.png','confirmed'));
  // Even if a caller bypasses the disabled option, no ambiguous request is sent.
  direction.value='auto';direction.change();
  await generate.onclick();
  assert.equal(h.sent.length,1);
  assert.ok(h.named('自动清景不使用蒙版，请清除已选蒙版或改用手工修补。'));
  h.named('移除清景蒙版').onclick();
  await generate.onclick();
  assert.deepEqual(h.sent[1][1],{product:'product',background:'background',cleanup_direction:'auto'});
});

test('scene replacement, closing the advanced section and leaving the panel invalidate old drawings',async()=>{
  const h=withOutline(), {scene,generate}=fillImages(h), draw=h.named(sceneOutlineLabel);
  const direction=h.field('清景方式'), options=h.detail(cleanupDetailLabel);
  direction.value='horizontal';direction.change();
  options.open=true;options.toggle();
  draw.onclick();h.opened[0].callbacks.onConfirm(file('original.png','confirmed'));
  draw.onclick();const previous=h.opened[1];
  scene.files=[file('another-scene.jpg','new-background')];scene.change();
  assert.equal(previous.disposed,1);
  previous.callbacks.onConfirm(file('late.png','stale'));
  await generate.onclick();
  assert.deepEqual(h.sent[0][1],{product:'product',background:'new-background'});

  draw.onclick();const hidden=h.opened[2];
  options.open=false;options.toggle();
  assert.equal(hidden.disposed,1);
  assert.equal(generate.disabled,false);
  options.open=true;options.toggle();
  draw.onclick();const leaving=h.opened[3];
  h.leave();assert.equal(leaving.disposed,1);
  leaving.callbacks.onConfirm(file('later.png','wrong-project'));
  assert.equal(generate.disabled,true);
  await generate.onclick();
  assert.equal(h.sent.length,1);
});

const archiveLinks=h=>[...h.image.walk()].filter(n=>n.download?.endsWith('.zip'));
const photoLinks=h=>[...h.image.walk()].filter(n=>n.download?.endsWith('.png'));

test('batch ZIP includes only intact successful PNG responses with stable, safe input sequence numbers',async()=>{
  const h=harness(undefined,{respond:({product})=>
    product==='bad'?invalid('无法分离商品'):ok(png[Number(product)])});
  const batch=[file('../a.png','0'),file('failed.png','bad'),file('../a.png','1')];
  const {generate}=fillImages(h,batch);
  assert.equal(h.image.children.filter(n=>n.tag==='label'&&n.children[1]?.type==='file').length,2);
  assert.deepEqual(archiveLinks(h),[]);
  await generate.onclick();
  assert.ok(h.named('已生成 2 / 3 张。 失败 1 张；failed.png：无法分离商品'));
  assert.deepEqual(photoLinks(h).map(link=>link.download),['ONE-OS-商品换背景-1.png','ONE-OS-商品换背景-3.png']);
  const [link]=archiveLinks(h);
  assert.equal(link.textContent,'下载本批成功图片 ZIP（2 张）');
  assert.equal(h.blobs.get(link.href).type,'application/zip');

  const buffer=Buffer.from(await h.blobs.get(link.href).arrayBuffer());
  const expected=await Promise.all([png[0],png[1]].map(async image=>Buffer.from(await image.arrayBuffer()).toString('hex')));
  const checked=spawnSync('python3',['-c',`
from binascii import crc32
from io import BytesIO
import sys
from zipfile import ZipFile, ZIP_STORED
with ZipFile(BytesIO(sys.stdin.buffer.read())) as z:
    assert z.namelist() == ['product-01.png', 'product-03.png'], z.namelist()
    assert z.testzip() is None
    for entry, content in zip(z.infolist(), sys.argv[1:]):
        raw = bytes.fromhex(content)
        assert entry.compress_type == ZIP_STORED
        assert entry.CRC == crc32(raw) and entry.file_size == entry.compress_size == len(raw)
        assert z.read(entry) == raw
`,...expected],{input:buffer});
  assert.equal(checked.status,0,(checked.error?.message||checked.stderr?.toString()));
  assert.equal(h.sent.length,3);
  assert.equal(h.clickLink(link),true);
  assert.equal(h.clickLink(link),false);
  h.elapse(750);
  assert.equal(h.clickLink(link),true);
  assert.equal(h.blobs.size,3);
  assert.equal(h.sent.length,3);
  h.leave();
  assert.equal(h.blobs.size,0);
  assert.equal(h.clickLink(link),false);
});

test('single outputs, failed responses and over-limit archives never masquerade as a ZIP',async()=>{
  const one=harness(), {generate}=fillImages(one);
  await generate.onclick();assert.equal(photoLinks(one).length,1);assert.deepEqual(archiveLinks(one),[]);
  const malformed=harness(undefined,{respond:()=>ok(new Blob(['not a PNG'],{type:'text/plain'}))});
  await fillImages(malformed,[file('a','a'),file('b','b')]).generate.onclick();
  assert.deepEqual(archiveLinks(malformed),[]);
  assert.deepEqual(photoLinks(malformed),[]);
  assert.ok(malformed.named('生成失败。 a：服务器未返回 PNG 图片。'));
  let reads=0;
  const large={type:'image/png',size:48*1024*1024,slice(){reads++;throw Error('must not read');}};
  const over=harness(undefined,{respond:()=>ok(large)});
  await fillImages(over,[file('a','a'),file('b','b')]).generate.onclick();
  assert.equal(reads,0);assert.equal(photoLinks(over).length,2);
  assert.ok(over.named('本批 ZIP 超过 48 MiB，请逐张下载。'));assert.deepEqual(archiveLinks(over),[]);

  const partial=harness(undefined,{respond:({product})=>product==='bad'?invalid():ok()});
  await fillImages(partial,[file('a','bad'),file('b','good')]).generate.onclick();
  assert.equal(photoLinks(partial).length,1);
  assert.equal(archiveLinks(partial)[0].textContent,'下载本批成功图片 ZIP（1 张）');

  const tooMany=harness();
  await fillImages(tooMany,Array.from({length:11},(_,i)=>file('item'+i,'png'))).generate.onclick();
  assert.ok(tooMany.named('每次最多选 10 张商品图。'));
  assert.deepEqual(tooMany.sent,[]);
  assert.deepEqual(archiveLinks(tooMany),[]);
});

test('restarting invalidates old requests, old ZIP links and all object URLs, even without changing inputs',async()=>{
  let pass=0;
  const h=harness(undefined,{respond:()=>ok(png[pass])});
  const {generate,scene}=fillImages(h,[file('one','1'),file('two','2')]);
  await generate.onclick();
  const [previous]=archiveLinks(h), oldUrls=[...h.blobs.keys()];
  pass=1;
  const newRun=generate.onclick();
  assert.ok(h.revoked.length===3 && oldUrls.every(url=>h.revoked.includes(url)));
  assert.deepEqual(archiveLinks(h),[]);
  assert.equal(h.clickLink(previous),false);
  await newRun;
  const [next]=archiveLinks(h);
  assert.notEqual(previous.href,next.href);
  assert.ok(photoLinks(h).every(link=>h.blobs.get(link.href)===png[1]));
  assert.equal(h.blobs.size,3);
  // A context transition before the render callback still cannot use the old ZIP.
  h.selectProject(77);
  assert.equal(h.clickLink(next),false);
  scene.files=[file('another.jpg','new-bg')];scene.change();
  assert.equal(h.blobs.size,0);
  assert.deepEqual(archiveLinks(h),[]);
});

test('late or failed ZIP preparation cannot recreate cleared links and single downloads still work',async()=>{
  let started, release;
  const packing=new Promise(resolve=>{started=resolve;});
  const slow=Object.assign(new Blob([await png[0].arrayBuffer()],{type:'image/png'}),{
    slice:()=>({arrayBuffer:()=>new Promise(resolve=>{release=resolve;started();})}),
  });
  const h=harness(undefined,{respond:({product})=>ok(product==='slow'?slow:png[1])});
  const {generate,scene}=fillImages(h,[file('first','slow'),file('second','normal')]);
  const earlier=generate.onclick();
  await packing;
  assert.equal(photoLinks(h).length,2);assert.deepEqual(archiveLinks(h),[]);
  assert.equal(generate.disabled,false);
  assert.ok(h.named('正在准备本批 ZIP，可先逐张下载。'));
  scene.files=[file('other-scene','different')];scene.change();
  const item=h.field('上传商品图（最多 10 张）');
  item.files=[file('new first','fast'),file('new next','normal')];item.change();
  await generate.onclick();
  const [current]=archiveLinks(h), newest=[...h.blobs.keys()];
  release(await png[0].arrayBuffer());await earlier;
  assert.deepEqual([...h.blobs.keys()],newest);
  assert.equal(archiveLinks(h)[0],current);
  assert.equal(h.sent.length,4);
  h.leave();assert.equal(h.blobs.size,0);

  const broken=Object.assign(new Blob([await png[0].arrayBuffer()],{type:'image/png'}),{
    slice:()=>({arrayBuffer:async()=>{throw Error('private browser error');}}),
  });
  const b=harness(undefined,{respond:()=>ok(broken)});
  await fillImages(b,[file('one','1'),file('two','2')]).generate.onclick();
  assert.equal(photoLinks(b).length,2);
  assert.deepEqual(archiveLinks(b),[]);
  assert.ok(b.named('无法打包本批图片，请逐张下载。'));
});

const subjectDetailLabel='商品主体与阴影（可选）';
const positionX='左右偏移（像素）', positionY='上下偏移（像素）';
function setPosition(h,x,y){
  h.field(positionX).value=x;
  h.field(positionY).value=y;
  h.field(positionX).input();
  h.field(positionY).input();
}

test('position lives in the collapsed subject options and posts only nonzero integer axes',async()=>{
  const h=harness(), x=h.field(positionX), y=h.field(positionY);
  const advanced=h.detail(subjectDetailLabel);
  assert.ok(!advanced.open);
  assert.ok([...advanced.walk()].includes(x)&&[...advanced.walk()].includes(y));
  assert.ok([...advanced.walk()].some(node=>node.tag==='legend'&&node.textContent==='位置微调（可选）'));
  assert.equal(h.image.children.filter(n=>n.tag==='label'&&n.children[1]?.type==='file').length,2);
  for(const axis of [x,y]){
    assert.deepEqual([axis.type,axis.value,axis.min,axis.max,axis.step],['number','0','-4095','4095','1']);
    assert.equal(axis.disabled,true);
  }
  const {generate,shadow}=fillImages(h);
  for(const axis of [x,y])assert.equal(axis.disabled,false);
  await generate.onclick();
  assert.deepEqual(h.sent[0][1],{product:'product',background:'background'});
  const [original]=photoLinks(h);
  setPosition(h,'6','-4');
  assert.deepEqual(photoLinks(h),[]);
  assert.equal(h.blobs.has(original.href),false);
  await generate.onclick();
  assert.deepEqual(h.sent[1][1],{product:'product',background:'background',offset_x:6,offset_y:-4});
  const mask=h.field('商品主体蒙版');
  mask.files=[file('subject.png','matte')];mask.change();
  shadow.checked=true;shadow.change();
  setPosition(h,'','8');
  await generate.onclick();
  assert.deepEqual(h.sent[2][1],{product:'product',background:'background',product_mask:'matte',shadow_mode:'contact',offset_y:8});
});

test('invalid offsets are refused before a request; numeric boundaries are inclusive',async()=>{
  const h=harness(), {generate}=fillImages(h);
  for(const v of ['4096','-4096','1.5','1.0','1e2','-']){
    setPosition(h,v,'1');
    await generate.onclick();
    assert.ok(h.named('左右和上下偏移须为 -4095 到 4095 的整数像素。'));
  }
  const x=h.field(positionX);
  x.value='';x.validity={badInput:true};x.input();
  await generate.onclick();
  assert.deepEqual(h.sent,[]);
  x.validity={badInput:false};
  setPosition(h,'4095','-4095');
  await generate.onclick();
  assert.equal(h.sent[0][1].offset_x,4095);
  assert.equal(h.sent[0][1].offset_y,-4095);
  setPosition(h,'-0','0');
  await generate.onclick();
  assert.deepEqual(h.sent[1][1],{product:'product',background:'background'});
});

test('changing either input file resets offsets; multi-image mode has no offsets and keeps batch ZIP',async()=>{
  const h=harness(), {shoe,scene,shadow,generate}=fillImages(h);
  const x=h.field(positionX), y=h.field(positionY);
  setPosition(h,'30','-6');
  shadow.checked=true;shadow.change();
  scene.files=[file('replacement.png','new backdrop')];scene.change();
  assert.deepEqual([x.value,y.value,shadow.checked],['0','0',false]);
  await generate.onclick();
  assert.deepEqual(h.sent[0][1],{product:'product',background:'new backdrop'});
  setPosition(h,'-15','50');
  shoe.files=[file('a.png','one'),file('b.png','two')];shoe.change();
  assert.deepEqual([x.value,y.value,x.disabled,y.disabled],['0','0',true,true]);
  setPosition(h,'123','-456'); // Even direct mutations do not enable offsets on a batch.
  await generate.onclick();
  assert.deepEqual(h.sent.slice(1).map(([,body])=>body),[
    {product:'one',background:'new backdrop'},{product:'two',background:'new backdrop'},
  ]);
  assert.equal(photoLinks(h).length,2);
  assert.equal(archiveLinks(h).length,1);
  shoe.files=[file('one new.png','one')];shoe.change();
  assert.deepEqual([x.value,y.value,x.disabled,y.disabled],['0','0',false,false]);
  assert.deepEqual(photoLinks(h),[]);
  assert.deepEqual(archiveLinks(h),[]);
});

test('offset controls lock during either editor, and stale subject callbacks cannot unlock them',async()=>{
  const h=withOutline(), {shoe,generate}=fillImages(h);
  const x=h.field(positionX), y=h.field(positionY);
  const advanced=h.detail(subjectDetailLabel);advanced.open=true;
  const subject=h.named('在图上圈选商品'), scene=h.named(sceneOutlineLabel);
  subject.onclick();
  const old=h.opened[0];
  assert.ok(x.disabled&&y.disabled&&generate.disabled);
  await generate.onclick();
  assert.deepEqual(h.sent,[]);
  shoe.files=[file('fresh.png','fresh')];shoe.change();
  subject.onclick();
  const active=h.opened[1];
  old.callbacks.onCancel();
  old.callbacks.onConfirm(file('wrong.png','stale'));
  assert.ok(x.disabled&&y.disabled&&generate.disabled);
  active.callbacks.onConfirm(file('mask.png','confirmed'));
  assert.ok(!x.disabled&&!y.disabled&&!generate.disabled);
  setPosition(h,'-3','2');
  scene.onclick();
  assert.ok(x.disabled&&y.disabled&&generate.disabled);
  h.opened[2].callbacks.onCancel();
  assert.ok(!x.disabled&&!y.disabled&&!generate.disabled);
  await generate.onclick();
  assert.deepEqual(h.sent[0][1],{product:'fresh',background:'background',product_mask:'confirmed',offset_x:-3,offset_y:2});
  subject.onclick();const hidden=h.opened[3];
  advanced.open=false;advanced.toggle();
  assert.equal(hidden.disposed,1);
  assert.ok(!x.disabled&&!y.disabled&&!generate.disabled);

  const broken=harness({mount(){throw Error('private decoder state');}});
  const retry=fillImages(broken).generate;
  broken.named('在图上圈选商品').onclick();
  assert.ok(broken.named('无法打开商品描边，请重新选择图片。'));
  assert.ok(!broken.field(positionX).disabled&&!broken.field(positionY).disabled&&!retry.disabled);
});

test('generation snapshots offsets before asynchronous reads and shows backend rejection without a result',async()=>{
  let release;
  const pending=new Promise(resolve=>{release=resolve;});
  const h=harness(undefined,{fileToB64:async item=>{await pending;return item.data;}});
  const {generate}=fillImages(h);
  setPosition(h,'-9','22');
  const x=h.field(positionX), y=h.field(positionY), running=generate.onclick();
  assert.ok(x.disabled&&y.disabled&&generate.disabled);
  setPosition(h,'1','2');
  await generate.onclick();assert.deepEqual(h.sent,[]);
  release();
  await running;
  assert.deepEqual(h.sent[0][1],{product:'product',background:'background',offset_x:-9,offset_y:22});
  assert.ok(!x.disabled&&!y.disabled&&!generate.disabled);

  for(const detail of ['移动商品需要已抠好的透明商品图，或已确认的手工商品蒙版。',
    '移动后会裁到商品像素（含半透明边缘），请缩小偏移量。']){
    const blocked=harness(undefined,{respond:()=>invalid(detail)}), {generate}=fillImages(blocked);
    setPosition(blocked,'2','-3');
    await generate.onclick();
    assert.equal(blocked.sent.length,1);
    assert.ok(blocked.named('生成失败。 shoe.png：'+detail));
    assert.deepEqual(photoLinks(blocked),[]);
    assert.deepEqual(archiveLinks(blocked),[]);
  }
});

const plateLabel='上传同机位空景图';
function setupPlate(h){
  const options=h.detail(cleanupDetailLabel), mode=h.field('清景方式');
  const product=h.field('上传商品图（最多 10 张）'), scene=h.field('上传背景图');
  const mask=h.field('黑白修补蒙版'), plate=h.field(plateLabel);
  const run=h.named('生成');
  product.files=[file('product.png','product')];product.change();
  scene.files=[file('scene.png','scene')];scene.change();
  assert.ok(!options.open);
  assert.equal(plate.parent.hidden,true);
  options.open=true;options.toggle();
  assert.equal(plate.parent.hidden,true);
  mode.value='plate';mode.change();
  assert.equal(plate.parent.hidden,false);
  return {options,mode,product,scene,mask,plate,run};
}

test('empty-scene plate stays optional and sends only explicitly supplied plate and reviewed mask',async()=>{
  const h=harness(), {product,mask,plate,run}=setupPlate(h);
  plate.files=[file('empty.png','plate')];plate.change();
  await run.onclick();
  assert.equal(h.sent.length,0);
  assert.ok(h.named('请先确认背景修补选区或上传黑白修补蒙版。'));
  mask.files=[file('mask.png','paint')];mask.change();
  plate.files=[{name:'big.png',data:'no',size:8*1024*1024+1}];plate.change();
  await run.onclick();
  assert.equal(h.sent.length,0);
  assert.ok(h.named('空景图不能超过 8 MiB，且不能为空。'));
  plate.files=[file('empty.png','plate')];plate.change();
  product.files.push(file('product2.png','two'));product.change();
  await run.onclick();
  assert.deepEqual(h.sent.map(([,body])=>body),['product','two'].map(product=>({
    product,background:'scene',cleanup_direction:'plate',cleanup_mask:'paint',repair_plate:'plate'
  })));
  assert.ok(h.named('已生成 2 / 2 张。 请放大核对取样接缝、旧鞋旧影及商品边缘。'));
  assert.ok(h.named('下载本批成功图片 ZIP（2 张）'));
});

test('background, cleanup method, collapse and panel teardown invalidate the plate file',async()=>{
  const h=harness(), {options,mode,scene,mask,plate,run}=setupPlate(h);
  const pick=()=>{plate.files=[file('empty.png','plate')];plate.change();};
  const selectMask=()=>{mask.files=[file('mask.png','paint')];mask.change();};
  pick();selectMask();
  mode.value='vertical';mode.change();
  assert.equal(plate.files.length,0);
  await run.onclick();
  assert.deepEqual(h.sent[0][1],{product:'product',background:'scene',cleanup_direction:'vertical',cleanup_mask:'paint'});
  mode.value='plate';mode.change();pick();
  scene.files=[file('new.png','new')];scene.change();selectMask();
  assert.equal(plate.files.length,0);
  await run.onclick();
  assert.ok(h.named('请在清景选项中上传与当前背景匹配的同机位空景图。'));
  pick();
  options.open=false;options.toggle();
  assert.equal(plate.files.length,0);
  await run.onclick();
  options.open=true;options.toggle();pick();
  h.leave();
  assert.equal(plate.files.length,0);
  await run.onclick();
  assert.equal(h.sent.length,1);
});

test('closing plate options or leaving the project during reads never sends a stale plate',async()=>{
  for(const action of ['collapse','project']){
    let allowRead;
    const h=harness(undefined,{fileToB64:file=>file.data==='plate'?new Promise(resolve=>{allowRead=resolve;}):file.data});
    const {options,mask,plate,run}=setupPlate(h);
    mask.files=[file('mask.png','paint')];mask.change();
    plate.files=[file('empty.png','plate')];plate.change();
    const pending=run.onclick();
    while(!allowRead)await new Promise(resolve=>setImmediate(resolve));
    if(action==='collapse'){options.open=false;options.toggle();}
    else h.selectProject(99);
    allowRead('plate');await pending;
    assert.deepEqual(h.sent,[]);
    assert.equal(plate.files.length,0);
  }
});
