// Uses the real chat UI functions with simulated DOM and API; no paid calls.
const {test}=require('node:test'), assert=require('node:assert/strict'), vm=require('node:vm');
const js=require('node:fs').readFileSync(require('node:path').join(__dirname,'../static/app.js'),'utf8');
function fixture(){
  const calls=[],toasts=[];
  let picker, nextAsset=40, imageResolve, sendResolve, failOnce=false;
  class Node {
    constructor(tag,text,cls){Object.assign(this,{tag,text,cls,children:[],handlers:{},style:{},dataset:{},isConnected:true,value:'',scrollTop:0});}
    append(...nodes){this.children.push(...nodes);}
    replaceChildren(){this.children=[];}
    addEventListener(type,fn){this.handlers[type]=fn;}
    setAttribute(){}
    click(){picker=this;}
  }
  const context=vm.createContext({
    document:{createElement:tag=>new Node(tag)},
    make:(...args)=>new Node(...args),
    add:(p,...kids)=>{p.append(...kids);return p},
    panel:t=>new Node('section',t),
    button:(text,fn,cls)=>{const n=new Node('button',text,cls);n.run=fn;return n;},
    downMock:()=>new Promise(r=>{imageResolve=r;}),
    toast:text=>toasts.push(text), load:async()=>{},
    api:async(path,body)=>{
      calls.push({path,body});
      if(path.endsWith('/assets')||path.endsWith('/media'))return {id:++nextAsset};
      if(failOnce){failOnce=false;throw Error('测试失败')}
      if(sendResolve!==false)return new Promise(r=>{sendResolve=r});
      return {};
    }
  });
  vm.runInContext('let selected,detail;'+js.slice(js.indexOf('const chatDrafts='),js.indexOf('function deptLight'))+';downscaleImage=downMock;this.choose=id=>{selected=id;return chat([])};',context);
  const choose=id=>{
    const panel=context.choose(id),[log,chips,form]=panel.children;
    const [attach,text,button]=form.children;
    return {form,chips,text,button,submit:()=>form.onsubmit({preventDefault(){}}),type:value=>{text.value=value;text.handlers.input()},pick:()=>{
      attach.run();picker.files=[{name:'product.png',type:'image/png',size:10}];return picker.onchange();
    }};
  };
  return {choose,calls,toasts,resolveImage:()=>imageResolve('mock-image'),autoSend:()=>{sendResolve=false},resolveSend:()=>sendResolve({}),fail:()=>{failOnce=true}};
}
test('pending upload stays on original project; new project stays plain text',async()=>{
  const h=fixture();h.autoSend();const a=h.choose(7);a.type('项目 A 草稿');const wait=a.pick();
  assert.equal(a.button.disabled,true);await a.submit();assert.equal(h.calls.length,0);
  const b=h.choose(9);b.type('项目 B 草稿');h.resolveImage();await wait;
  await b.submit();
  assert.deepEqual(h.calls.map(x=>x.path),['/projects/7/assets','/projects/9/chat']);
  const back=h.choose(7);assert.equal(back.text.value,'项目 A 草稿');
  await back.submit();assert.equal(h.calls[2].path,'/projects/7/ask');assert.equal(h.calls[2].body.image_asset_ids[0],41);
});
test('attached 8001 characters do not reach API; keep draft; 8000 still works',async()=>{
  const h=fixture();h.autoSend();const a=h.choose(7),pending=a.pick();h.resolveImage();await pending;
  a.type('鞋'.repeat(8001));await a.submit();assert.equal(h.calls.length,1);assert.match(h.toasts[0],/8000/);assert.equal(a.text.value.length,8001);
  a.type('鞋'.repeat(8000));await a.submit();assert.equal(h.calls[1].path,'/projects/7/ask');
  a.type('鞋'.repeat(8001));await a.submit();assert.equal(h.calls[2].path,'/projects/7/chat');
});
test('duplicate submit and stale form stay blocked; late completion preserves other draft',async()=>{
  const h=fixture(),a=h.choose(7);
  a.type('A');const pending=a.submit();await a.submit();
  const b=h.choose(9);
  b.type('B');await a.submit();assert.equal(h.calls.length,1);
  h.resolveSend();await pending;
  assert.equal(b.text.value,'B');assert.equal(h.choose(7).text.value,'');
});
test('failed send keeps the project draft and unlocks retry',async()=>{
  const h=fixture();h.autoSend();const a=h.choose(7);a.type('要保留');h.fail();
  await a.submit();assert.equal(a.text.value,'要保留');assert.equal(a.button.disabled,false);
  await a.submit();assert.equal(a.text.value,'');assert.equal(h.calls.length,2);
});
