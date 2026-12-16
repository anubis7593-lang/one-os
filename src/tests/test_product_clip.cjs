// Real UI + rendering code, synthetic browser facilities; no network or model calls.
const {test}=require('node:test');
const assert=require('node:assert/strict'), vm=require('node:vm');
const js=require('node:fs').readFileSync(require('node:path').join(__dirname,'../static/product_clip.js'),'utf8');

function fixture({available=true, allowMp4=true, empty=false, fails=false, hide=false, invalid=false,
                  decode='ok', onProbe, padding=0, frameTimes=[]}={}) {
  const events={}, draw=[], revoked=[], files=[], streams=[], encodings=[],liveURLs=new Set();
  const probes=[], painted=[];
  let serial=0, now=0, nextFrame=0;
  const URL={
    createObjectURL(){const s='blob:photo-'+(++serial);liveURLs.add(s);return s;},
    revokeObjectURL(s){liveURLs.delete(s);revoked.push(s);}
  };
  class Image {
    set src(value){this.naturalWidth=1200;this.naturalHeight=800;this.id=value;this.onload();}
  }
  class Node {
    constructor(tag){this.tag=tag;this.children=[];this.style={};this.files=[];this.value='';this.hidden=false;}
    append(...els){this.children.push(...els);if(this.tag==='select')this.value=this.children[0].value;}
    setAttribute(k,v){this[k]=v;}
    removeAttribute(k){delete this[k];}
    remove(){this.removed=true;}
    pause(){}
    load(){
      if(this.tag!=='video'||!this.src)return;
      probes.push(this);
      queueMicrotask(()=>{
        onProbe?.();
        if(decode==='error')return this.onerror?.();
        if(decode==='timeout'||decode==='abort')return;
        if(decode==='hidden'){document.hidden=true;events.visibilitychange?.();return;}
        this.videoWidth=decode==='size'?1280:720;
        this.videoHeight=1280;
        this.readyState=decode==='metadata'?1:2;
        this.onloadeddata?.();
      });
    }
    getContext(){
      return {
        fillRect(){},drawImage:(source,x,y,w,h)=>{
          if(source.tag==='video'){
            if(decode==='draw-failure')throw Error('no decoded data');
            painted.push(source.src);
          }
          else if(source instanceof Image){files.push(source.id);this.photo=source.id;}
          else draw.push({x,y,w,h,photo:source.photo,at:now});
        }
      };
    }
    captureStream(fps){
      const t={stopped:false,stop(){this.stopped=true;}};
      streams.push({fps,t,width:this.width,height:this.height});
      return {getTracks(){return [t];}};
    }
  }
  const document={
    hidden:false,createElement:t=>{
      const node=new Node(t);
      if(t==='video'&&decode==='unsupported')node.load=undefined;
      return node;
    },
    addEventListener:(name,cb)=>{events[name]=cb;},
    removeEventListener:(name,cb)=>{if(events[name]===cb)delete events[name];}
  };
  class Recorder {
    static isTypeSupported(t){return allowMp4||t==='video/webm';}
    constructor(stream,opts){this.state='inactive';this.mimeType=opts.mimeType;encodings.push(opts);}
    start(){this.state='recording';if(fails)this.onerror();}
    stop(){
      this.state='inactive';
      const header=this.mimeType.startsWith('video/mp4')
        ? Uint8Array.from([0,0,0,12,102,116,121,112,105,115,111,109])
        : Uint8Array.from([0x1a,0x45,0xdf,0xa3,0,0,0,0,0,0,0,0]);
      // Decoder events are synthetic. Valid-looking headers alone are not a real movie.
      if(!empty)this.ondataavailable({data:new Blob([invalid?'fixture':header,new Uint8Array(padding)],{type:this.mimeType})});
      this.onstop();
    }
  }
  const window={
    MediaRecorder:available?Recorder:null,AbortController,
    requestAnimationFrame(fn){
      now=frameTimes[nextFrame++]??now+1000;
      if (hide && now===1000) {document.hidden=true;events.visibilitychange();}
      else queueMicrotask(()=>fn(now));
      return now;
    },cancelAnimationFrame(){}
  };
  const scope=vm.createContext({window,document,URL,Image,Blob,performance:{now:()=>now},
    setTimeout:(cb,delay)=>setTimeout(cb,decode==='timeout'&&delay<=10000?1:delay),clearTimeout});
  vm.runInContext(js,scope);
  return {api:window.OneProductClip,document,events,draw,files,streams,revoked,liveURLs,encodings,probes,painted};
}
const file={name:'本地商品.jpg',type:'image/jpeg',size:1024};
test('10s reel selects MP4, fits all photos inside 720×1280, closes resources',async()=>{
  const h=fixture();
  const blob=await h.api.generate([file,file]);
  assert.match(blob.type,/^video\/mp4/);assert.equal(await blob.slice(4,8).text(),'ftyp');
  assert.equal(h.files.length,2);assert.equal(h.draw.length,11);
  assert.equal(h.probes.length,1);assert.equal(h.painted.length,1);
  assert.ok(h.revoked.includes(h.painted[0]));
  assert.ok(h.draw.every(f=>f.x>=0 && f.y>=0 && f.x+f.w<=720 && f.y+f.h<=1280));
  const [{t,fps,width,height}]=h.streams;
  assert.deepEqual([t.stopped,fps,width,height],[true,25,720,1280]);
  assert.equal(h.liveURLs.size,0);assert.equal(Object.keys(h.events).length,0);
});
test('15s WebM fallback; reject unsupported browser, invalid duration, file count, MIME and size',async()=>{
  const h=fixture({allowMp4:false});
  assert.equal((await h.api.generate([file],{seconds:15})).type,'video/webm');
  assert.equal(h.draw.length,16);
  assert.equal(h.painted.length,1);
  await assert.rejects(fixture({available:false}).api.generate([file]),/不支持/);
  await assert.rejects(h.api.generate([file],{seconds:30}),/10 或 15/);
  for(const bad of [[],Array(9).fill(file)])await assert.rejects(h.api.generate(bad),/1 至 8/);
  for(const bad of [{...file,type:'image/svg+xml'},{...file,size:21*1024*1024}])
    await assert.rejects(h.api.generate([bad]),/JPG/);
});
test('a signature alone or padded damaged recording never unlocks preview/download',async()=>{
  for(const allowMp4 of [true,false])for(const padding of [0,100000]){
    const h=fixture({allowMp4,padding,decode:'error'}),container=h.document.createElement('div');
    const dispose=h.api.mount(container);
    const [,,label,,button,status,preview,link]=container.children[0].children;
    const input=label.children[0];input.files=[file];input.onchange();
    await button.onclick();
    assert.equal(link.hidden,true);assert.equal(link.href,undefined);
    assert.equal(preview.hidden,true);assert.equal(preview.src,undefined);
    assert.match(status.textContent,/解码/);
    assert.equal(button.disabled,false);
    assert.equal(h.probes.length,1);
    assert.equal(h.liveURLs.size,0);assert.equal(Object.keys(h.events).length,0);
    dispose();
  }
});
test('verification fails closed on unsupported devices, unusable frames, timeout and interruption',async()=>{
  for(const decode of ['unsupported','size','metadata','draw-failure','timeout','hidden','abort']){
    const controller=new AbortController();
    const h=fixture({decode,onProbe:()=>{if(decode==='abort')controller.abort();}});
    await assert.rejects(h.api.generate([file],{signal:controller.signal}),/不支持|尺寸|解码|超时|中断/);
    assert.equal(h.streams[0].t.stopped,true);assert.equal(h.liveURLs.size,0);
    assert.equal(Object.keys(h.events).length,0);
    for(const v of h.probes){
      assert.equal(v.src,undefined);assert.equal(v.onloadeddata,null);assert.equal(v.onerror,null);
    }
  }
});
test('failures, empty bytes and off-screen interruptions never yield a fake result',async()=>{
  for(const opts of [{fails:true},{empty:true},{hide:true},{invalid:true}]) {
    const h=fixture(opts);
    await assert.rejects(h.api.generate([file]),/录制|未录到|中断/);
    assert.equal(h.streams[0].t.stopped,true);assert.equal(h.liveURLs.size,0);
    assert.equal(Object.keys(h.events).length,0);
  }
  const c=new AbortController();c.abort();
  await assert.rejects(fixture().api.generate([file],{signal:c.signal}),/中断/);
});
test('mount, select, generate, preview then download; selecting again invalidates stale output',async()=>{
  const h=fixture(),container=h.document.createElement('div');
  const dispose=h.api.mount(container);
  const [,,label,,btn,status,preview,link]=container.children[0].children;
  const input=label.children[0];
  assert.equal(btn.disabled,true);assert.equal(link.hidden,true);
  input.files=[file];input.onchange();
  const generation=btn.onclick();await btn.onclick();await generation;
  assert.match(status.textContent,/已生成/);
  assert.equal(preview.hidden,false);assert.equal(preview.src,link.href);assert.match(link.download,/\.mp4$/);
  assert.equal(h.streams.length,1);
  input.onchange();assert.equal(link.hidden,true);assert.equal(preview.hidden,true);
  assert.equal(h.liveURLs.size,0);dispose();
  assert.equal(container.children[0].removed,true);
});
test('foreground stalls cannot export a partial 8-photo reel; a normally timed retry succeeds',async()=>{
  const h=fixture({frameTimes:[250,3000,10000]});
  const container=h.document.createElement('div'),dispose=h.api.mount(container);
  const [,,label,,button,status,preview,link]=container.children[0].children;
  const input=label.children[0];
  input.files=Array(8).fill(file);input.onchange();
  await button.onclick();
  assert.equal(h.document.hidden,false);
  assert.equal(h.files.length,8);
  const shown=[...new Set(h.draw.map(d=>h.files.indexOf(d.photo)+1))];
  assert.equal(link.hidden,true,'download enabled despite only drawing photos '+shown);
  assert.match(status.textContent,/漏图|未展示/);
  assert.equal(link.href,undefined);assert.equal(preview.hidden,true);
  assert.equal(button.disabled,false);assert.equal(h.probes.length,0);
  assert.equal(h.streams[0].t.stopped,true);assert.equal(h.liveURLs.size,0);
  assert.equal(Object.keys(h.events).length,0);
  await button.onclick();
  assert.equal(link.hidden,false);assert.match(status.textContent,/已生成/);
  assert.deepEqual([...new Set(h.draw.filter(d=>d.at>10000&&d.at<20000).map(d=>d.photo))],h.files.slice(8));
  dispose();
});
test('a pre-record paint or a first appearance on the stop tick is not coverage',async()=>{
  for(const frameTimes of [[5100,9000,10000],[250,4900,10000]]) {
    const h=fixture({frameTimes});
    await assert.rejects(h.api.generate([file,file]),/漏图|未展示/);
    assert.equal(h.probes.length,0);
    assert.equal(h.streams[0].t.stopped,true);assert.equal(h.liveURLs.size,0);
  }
});
test('uneven samples covering all 8 selected slots keep the original timeline and encoding',async()=>{
  for(const seconds of [10,15]) {
    const frameTimes=[250,1500,3000,4000,5500,6900,8000,9250,10000].map(t=>t*seconds/10);
    const h=fixture({frameTimes,allowMp4:seconds===10});
    const blob=await h.api.generate(Array(8).fill(file),{seconds});
    assert.match(blob.type,seconds===10?/^video\/mp4/:/^video\/webm/);
    assert.deepEqual(h.draw.map(d=>d.at),[0,...frameTimes]);
    assert.deepEqual(h.draw.slice(1,-1).map(d=>d.photo),h.files);
    assert.equal(h.painted.length,1);
  }
});
