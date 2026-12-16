// DOM/state tests run with plain node. For a real raster, EXIF, PNG and API-
// module round-trip, run with ONE_NATIVE_MASK_QA=1 plus @napi-rs/canvas and
// Python/Pillow available. Neither path contacts a service or reads user files.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const {readFileSync}=require('node:fs');
const {resolve}=require('node:path');
const source=readFileSync(resolve(__dirname,'../static/product_mask_editor.js'),'utf8');
const tick=()=>new Promise(done=>setImmediate(done));

// Headers and context readback are explicit doubles, not decodable image fixtures.
function header(w=90,h=64,animated=false) {
  const b=Buffer.alloc(64);
  Buffer.from('89504e470d0a1a0a0000000d49484452','hex').copy(b);
  b.writeUInt32BE(w,16);b.writeUInt32BE(h,20);b[24]=8;
  b.write(animated?'acTL':'IDAT',37);
  Buffer.from('0000000049454e44ae426082','hex').copy(b,52);
  return new Blob([b],{type:'image/png'});
}
function stubCanvas(h, index) {
  const canvas={width:1,height:1}, isMask=index%2===1;
  let path=[];
  const g={
    clearRect(){},fillRect(){},stroke(){},arc(){},closePath(){},putImageData(){},
    beginPath(){path=[];},moveTo(x,y){path.push([x,y]);},lineTo(x,y){path.push([x,y]);},
    fill(){if(isMask)h.paths.push(path);},
    drawImage(...params){h.draws.push(params);},
    getImageData(x,y,w,rows) {
      const data=new Uint8ClampedArray(4*w*rows).fill(255);
      if (isMask && !h.all) data[0]=0;
      if (h.empty) data.fill(0);
      return {data};
    },
  };
  canvas.getContext=()=>g;
  canvas.toBlob=cb=>h.encode ? h.encode(cb) : cb(header(canvas.width,canvas.height));
  return canvas;
}
function dom({decode,native}={}) {
  const h={calls:[],closed:0,confirmed:[],cancelled:0,paths:[],draws:[],canvases:[]};
  const createElement=tag=>{
    const node=(tag==='canvas')?(native?native.createCanvas(1,1):stubCanvas(h,h.canvases.length)):{};
    Object.assign(node,{
      tag,style:{},children:[],scrollLeft:0,scrollTop:0,
      append(...children){this.children.push(...children);},
      replaceChildren(...children){this.children=children;},
      setAttribute(k,v){this[k]=v;},
      getBoundingClientRect(){
        if (tag==='canvas') return {left:19,top:31,width:node.width*0.5,height:node.height*0.5};
        return {left:19,top:31,width:40,height:28};
      },
    });
    if(tag==='canvas')h.canvases.push(node);
    return node;
  };
  const window={
    createImageBitmap:async(file,opts)=>{
      h.calls.push([file,opts.imageOrientation]);
      if (decode) return decode(file,opts);
      return {width:90,height:64,close(){h.closed++;}};
    },
  };
  const scope=vm.createContext({window,document:{createElement},Blob});
  vm.runInContext(source,scope);
  const host=createElement('div');
  h.host=host;
  h.open=(file,mode)=>{
    const dispose=window.OneProductMaskEditor.mount(host,file,{
      mode,onConfirm:blob=>h.confirmed.push(blob),onCancel:()=>{h.cancelled++;},
    });
    h.canvas=h.canvases.at(-2);
    h.status=host.children[3];
    h.control=name=>host.children[2].children.find(b=>b.textContent===name);
    h.press=name=>h.control(name).onclick();
    h.tap=(x,y)=>h.canvas.onclick({clientX:19+x/2,clientY:31+y/2});
    h.ring=points=>points.forEach(([x,y])=>h.tap(x,y));
    h.key=(key,shiftKey=false)=>h.canvas.onkeydown({key,shiftKey,preventDefault(){}});
    return dispose;
  };
  return h;
}
const triangle=[[10,8],[30,10],[22,26]];

test('bounded input: reject excessive dimensions, bytes, animation, bad signatures before decoding',async()=>{
  const h=dom();
  for (const file of [header(4097,1),header(4096,1500),header(0,100),header(10,10,true),
      new Blob(['short']),new Blob([Buffer.alloc(40)]),new Blob(),{size:8388609,arrayBuffer(){throw Error('no read');}}]) {
    h.open(file);await tick();
    assert.match(h.status.textContent,/重新选择符合要求的商品图/);
    assert.doesNotMatch(h.status.textContent,/改用同尺寸/);
    assert.equal(h.control('核对保留效果').disabled,true);
    h.press('取消描边');
  }
  assert.equal(h.calls.length,0);
  assert.equal(h.cancelled,8);
});

test('CSS scale and offsets, orientation option, keyboard microadjust, undo, reset and bounds',async()=>{
  const h=dom(), file=header(64,90);
  const dispose=h.open(file);await tick();
  assert.deepEqual(h.calls,[[file,'from-image']]);
  assert.deepEqual([h.canvas.width,h.canvas.height],[90,64]);
  h.tap(-1,5);h.tap(19,Infinity);h.tap(NaN,10);
  assert.match(h.status.textContent,/当前 0 点/);
  h.tap(13,17);h.tap(13,17);
  assert.match(h.status.textContent,/无需重复/);
  h.key('ArrowRight');h.key('ArrowUp',true);h.key('Enter');
  assert.match(h.status.textContent,/当前 2 点 · 光标 14, 7/);
  h.key('Backspace');assert.match(h.status.textContent,/当前 1 点/);
  h.key('ArrowUp',true);h.key(' ');h.tap(25,19);
  h.press('核对保留效果');
  assert.deepEqual(h.paths,[[[13,17],[14,0],[25,19]]]);
  h.press('返回描边');h.press('重画');
  assert.match(h.status.textContent,/当前 0 点/);
  assert.ok(h.control('确认主体蒙版').disabled);
  h.press('原始大小');assert.equal(h.canvas.style.width,'90px');
  h.press('放大至 3 倍');assert.equal(h.canvas.style.width,'270px');
  assert.ok(h.draws.every(args=>args.length===3&&args[1]===0&&args[2]===0));
  dispose();dispose();assert.equal(h.closed,1);assert.equal(h.host.children.length,0);
});

test('fewer than three vertices, self-crossing, folding and incomplete next contour stay editable',async()=>{
  const h=dom();h.open(header());await tick();
  h.tap(2,2);h.tap(7,7);assert.ok(h.control('核对保留效果').disabled);
  h.tap(12,12);h.press('再描一处');assert.match(h.status.textContent,/折返/);
  h.press('重画');h.ring([[2,2],[20,20],[20,2],[2,20]]);
  h.press('核对保留效果');assert.match(h.status.textContent,/交叉/);
  h.press('重画');h.ring(triangle);h.press('再描一处');h.tap(40,5);
  assert.ok(h.control('核对保留效果').disabled);
  h.press('撤销');h.press('撤销');
  assert.match(h.status.textContent,/已闭合 0 处 · 当前 3 点/);
  h.press('确认主体蒙版');assert.equal(h.confirmed.length,0);
});

test('one PNG only after reviewing two disjoint outlines; no edits or duplicate confirm while encoding',async()=>{
  const h=dom();h.open(header());await tick();
  const other=[[60,40],[71,31],[81,56]];
  h.ring(triangle);h.press('再描一处');h.ring(other);
  h.press('确认主体蒙版');assert.equal(h.confirmed.length,0);
  h.press('核对保留效果');
  assert.deepEqual(h.paths,[triangle,other]);
  h.tap(50,51);h.key('Enter');h.press('重画');
  assert.match(h.status.textContent,/棋盘格/);
  const save=h.press('确认主体蒙版');
  h.press('确认主体蒙版');h.press('返回描边');
  await save;
  assert.equal(h.closed,1);assert.equal(h.confirmed.length,1);
  assert.equal(h.confirmed[0].type,'image/png');
  assert.equal(h.host.children.length,0);
});

test('empty or full coverage and failed, corrupted or wrong-size PNG exports do not emit a mask',async()=>{
  const h=dom();h.open(header());await tick();
  h.ring(triangle);
  for(const key of ['all','empty']) {
    h[key]=true;h.press('核对保留效果');
    assert.match(h.status.textContent,/不能全选或全空/);
    assert.ok(h.control('确认主体蒙版').disabled);h[key]=false;
  }
  h.press('核对保留效果');
  for (const blob of [null,new Blob([Buffer.alloc(90)],{type:'image/png'}),header(64,90),
      header().slice(0,63,'image/png'),
      new Blob([Buffer.alloc(8)],{type:'image/jpeg'}),{type:'image/png',size:8388609}]) {
    h.encode=cb=>cb(blob);
    await h.press('确认主体蒙版');
    assert.match(h.status.textContent,/生成蒙版失败/);
    assert.equal(h.confirmed.length,0);
  }
});

test('remount or cancel while decoding or encoding discards stale callbacks and closes bitmaps',async()=>{
  let resolveDecode,resolveBlob;
  const h=dom({decode:()=>new Promise(r=>{resolveDecode=r;})});
  const first=h.open(header());await tick();
  const pending=resolveDecode;
  h.open(header());await tick();
  pending({width:90,height:64,close(){h.closed++;}});await tick();
  first();assert.equal(h.closed,1);assert.equal(h.host.children.length,4);
  resolveDecode({width:90,height:64,close(){h.closed++;}});await tick();
  h.ring(triangle);h.press('核对保留效果');
  h.encode=cb=>{resolveBlob=cb;};
  const save=h.press('确认主体蒙版');
  h.press('取消描边');
  resolveBlob(header());await save;
  assert.deepEqual([h.closed,h.confirmed.length,h.cancelled,h.host.children.length],[2,0,1,0]);
});

test('decode rejection and dimension drift expose a manual-upload fallback',async()=>{
  for (const decode of [async()=>{throw Error('decode');},async()=>({width:88,height:64,close(){}})]) {
    const h=dom({decode});h.open(header());await tick();
    assert.match(h.status.textContent,/取消描边/);
    assert.ok(h.control('核对保留效果').disabled);
    h.press('取消描边');assert.equal(h.confirmed.length,0);
  }
});

test('background mode rejects unsuitable dimensions, full coverage and empty coverage',async()=>{
  const h=dom();
  for(const image of [header(2,90),header(90,2),header(4097,3)]){
    h.open(image,'background');await tick();
    assert.match(h.status.textContent,/重新选择符合要求的背景图/);
    assert.equal(h.control('核对修补选区').disabled,true);
    h.press('取消描边');
  }
  assert.deepEqual(h.calls,[]);
  h.open(header(),'background');await tick();
  h.ring(triangle);
  for(const key of ['all','empty']){
    h[key]=true;h.press('核对修补选区');
    assert.match(h.status.textContent,/黑色保留区和白色修补区，不能全选或全空/);
    assert.equal(h.control('确认修补选区').disabled,true);h[key]=false;
  }
  assert.deepEqual(h.confirmed,[]);
});

if (process.env.ONE_NATIVE_MASK_QA==='1') {
  const {execFileSync}=require('node:child_process');
  const native=require('@napi-rs/canvas');
  const python=(src,data)=>execFileSync('python3',['-B','-c',src],{cwd:resolve(__dirname,'../..'),input:data});
  const realFixture=async(format,w=80,hgt=120,alpha=255,mode)=>{
    const bytes=python(`from PIL import Image
import sys
im=Image.new('RGBA',(${w},${hgt}),(21,94,138,${alpha}))
if '${format}'!='PNG':
    im=im.convert('RGB')
if '${format}'=='JPEG':
    im.paste((230,30,20),(0,80,40,120))
    tag=Image.Exif()
    tag[274]=6
    im.save(sys.stdout.buffer,format='JPEG',exif=tag)
else:
    im.save(sys.stdout.buffer,format='${format}')`);
    const h=dom({native,decode:async file=>{
      const image=await native.loadImage(Buffer.from(await file.arrayBuffer()));
      image.close=()=>{h.closed++;};
      return image;
    }});
    h.open(new Blob([bytes],{type:'image/'+format.toLowerCase()}),mode);
    for(let i=0;i<600 && h.control('原始大小').disabled;i++)await new Promise(done=>setTimeout(done,5));
    assert.equal(h.control('原始大小').disabled,false,h.status.textContent);
    h.source=bytes;return h;
  };
  test('native Canvas: EXIF-6 JPG, PNG and WebP masks decode at exact dimensions and composite via actual product_images.py',async()=>{
    for(const format of ['JPEG','PNG','WEBP']) {
      const h=await realFixture(format);
      assert.deepEqual([h.canvas.width,h.canvas.height],format==='JPEG'?[120,80]:[80,120]);
      h.ring([[5,5],[31,5],[31,29],[5,29]]);h.press('再描一处');
      h.ring([[42,48],[70,46],[67,72],[58,59],[43,71]]);
      h.press('核对保留效果');
      assert.equal(h.control('确认主体蒙版').disabled,false,h.status.textContent);
      const preview=h.canvas.getContext('2d');
      assert.equal(preview.getImageData(0,0,1,1).data[3],0);
      if (format==='JPEG') {
        // Original bottom-left red marker is top-left after EXIF 6.
        const [r,g,b,a]=preview.getImageData(13,14,1,1).data;
        assert.ok(r>200 && g<60 && b<60 && a===255);
      }
      await h.press('确认主体蒙版');
      const raw=Buffer.from(await h.confirmed[0].arrayBuffer());
      const result=python(`from src.product_images import _decode, _reviewed_matte, replace_background
from PIL import Image
import sys, io
source, mask = sys.stdin.buffer.read().split(b'--MASK-PAYLOAD--',1)
product=_decode(source)
alpha=_reviewed_matte(product,mask)
assert alpha.size == product.size
assert alpha.getpixel((0,0))==0 and alpha.getpixel((5,5))==255
assert alpha.getpixel((30,28))==255 and alpha.getpixel((31,29))==0
assert alpha.getpixel((53,52))==255 and alpha.getpixel((58,69))==0
assert any(alpha.histogram()[1:255]), 'expected antialiased diagonal edge'
bg=io.BytesIO()
Image.new('RGB',(5,8),(100,120,140)).save(bg,'PNG')
out=Image.open(io.BytesIO(replace_background(source,bg.getvalue(),product_mask=mask)))
assert out.size==product.size and out.getpixel((0,0))==(100,120,140)
for y in range(out.height):
    for x in range(out.width):
        if alpha.getpixel((x,y))==255:
            assert out.getpixel((x,y))==product.getpixel((x,y))[:3]
print(alpha.histogram()[255])`,Buffer.concat([h.source,Buffer.from('--MASK-PAYLOAD--'),raw]));
      assert.ok(Number(result)>624);
    }
  });
  test('native Canvas: full-size 6 MP export and source with no opaque pixels',async()=>{
    const large=await realFixture('PNG',3000,2000);
    large.ring([[5,5],[2990,8],[2992,1990],[20,1980]]);
    large.press('核对保留效果');await large.press('确认主体蒙版');
    const png=await native.loadImage(Buffer.from(await large.confirmed[0].arrayBuffer()));
    assert.deepEqual([png.width,png.height],[3000,2000]);
    for (const opacity of [0,127]) {
      const h=await realFixture('PNG',80,120,opacity);
      h.ring(triangle);h.press('核对保留效果');
      assert.match(h.status.textContent,/不能全选或全空/);
      assert.equal(h.confirmed.length,0);
      h.press('取消描边');
    }
  });
  test('native Canvas: all-white selection is refused by actual pixel scan',async()=>{
    const h=await realFixture('PNG');
    h.ring([[0,0],[80,0],[80,120],[0,120]]);h.press('核对保留效果');
    assert.match(h.status.textContent,/不能全选或全空/);
    assert.equal(h.confirmed.length,0);
  });
  test('native Canvas: binary background preview and strict PNG match, including antialiased EXIF-6 edges',async()=>{
    const h=await realFixture('JPEG',80,120,255,'background');
    const w=120, ht=80, outline=[[11,13],[91,16],[64,63]];
    assert.deepEqual([h.canvas.width,h.canvas.height],[w,ht]);
    h.ring(outline);h.press('确认修补选区');
    assert.equal(h.confirmed.length,0);
    h.press('核对修补选区');
    assert.equal(h.control('确认修补选区').disabled,false,h.status.textContent);
    assert.match(h.status.textContent,/白色修补，黑色保留。这只是选区预览/);
    const drawn=native.createCanvas(w,ht).getContext('2d');
    drawn.fillStyle='#000';drawn.fillRect(0,0,w,ht);
    drawn.fillStyle='#fff';drawn.beginPath();drawn.moveTo(...outline[0]);
    for(const point of outline.slice(1))drawn.lineTo(...point);
    drawn.closePath();drawn.fill();
    const antialiased=drawn.getImageData(0,0,w,ht).data;
    const preview=h.canvas.getContext('2d').getImageData(0,0,w,ht).data;
    const binary=Buffer.alloc(w*ht);
    let graysBelow=0,graysAbove=0;
    for(let i=0;i<preview.length;i+=4){
      const v=antialiased[i];
      if(v>0 && v<128)graysBelow++;
      if(v>=128 && v<255)graysAbove++;
      const expected=v>=128?255:0;
      assert.equal(preview[i],expected);assert.equal(preview[i+1],expected);
      assert.equal(preview[i+2],expected);assert.equal(preview[i+3],255);
      binary[i/4]=expected;
    }
    assert.ok(graysBelow>0&&graysAbove>0);
    await h.press('确认修补选区');
    assert.equal(h.confirmed.length,1);
    const raw=Buffer.from(await h.confirmed[0].arrayBuffer());
    assert.equal(raw[24],8);
    const decoded=python(`from src.product_images import _decode
from src.scene_cleanup import _selection
import sys
source, mask = sys.stdin.buffer.read().split(b'--MASK-PAYLOAD--',1)
scene = _decode(source)
assert scene.size == (120,80)
out = _selection(mask,scene.size)
sys.stdout.buffer.write(out.tobytes())`,Buffer.concat([h.source,Buffer.from('--MASK-PAYLOAD--'),raw]));
    assert.deepEqual(decoded,binary);
  });
}
