// Local, manual product coverage and background selection editor. Only a mask leaves this
// component, after review. The original File is still the server's source.
(function (root) {
  'use strict';
  const mounts = new WeakMap();
  const byteLimit = 8 * 1024 * 1024, vertexLimit = 1024;
  class SourceError extends Error {}
  function checkSize(w, h) {
    if (!Number.isInteger(w) || !Number.isInteger(h) || w < 1 || h < 1 ||
        w > 4096 || h > 4096 || w*h > 6000000)
      throw new SourceError('图片须在 600 万像素以内，长边不超过 4096。');
    return [w, h];
  }

  // Check the dimensions before asking the browser to allocate decoded pixels.
  // This is a resource guard; the browser and API still validate the file.
  async function sizeOf(file, kind) {
    const invalidFile = '请选择单张 JPG、PNG 或 WebP '+kind+'。';
    if (!file || !file.size || file.size > byteLimit) throw new SourceError(kind+'须为非空文件，且不超过 8 MiB。');
    const d = new DataView(await file.arrayBuffer());
    const n = d.byteLength;
    if (n < 24) throw new SourceError(invalidFile);
    if (d.getUint32(0) === 0x89504e47 && d.getUint32(4) === 0x0d0a1a0a &&
        d.getUint32(8) === 13 && d.getUint32(12) === 0x49484452) {
      for (let i=8; i+12<=n; i+=12+d.getUint32(i)) {
        if (d.getUint32(i+4) === 0x6163544c) throw new SourceError('不支持多帧图片。'); // acTL
        if (d.getUint32(i+4) === 0x49444154) break; // IDAT
      }
      return checkSize(d.getUint32(16), d.getUint32(20));
    }
    if (d.getUint16(0) === 0xffd8) {
      let i=2;
      while (i+4<=n && d.getUint8(i) === 255) {
        while (i<n && d.getUint8(i) === 255) i++;
        if (i+3>n) break;
        const marker = d.getUint8(i++), len = d.getUint16(i);
        if (len < 2 || i+len>n || marker === 0xda || marker === 0xd9) break;
        if ([0xc0,0xc1,0xc2].includes(marker) && len >= 8)
          return checkSize(d.getUint16(i+5), d.getUint16(i+3));
        i+=len;
      }
    }
    if (n>=30 && d.getUint32(0) === 0x52494646 && d.getUint32(8) === 0x57454250) {
      const type = d.getUint32(12);
      if (type === 0x56503858) { // VP8X
        if (d.getUint8(20) & 2) throw new SourceError('不支持多帧图片。');
        const u24 = i => d.getUint16(i,true)+d.getUint8(i+2)*65536;
        return checkSize(1+u24(24), 1+u24(27));
      }
      if (type === 0x5650384c && d.getUint8(20) === 47) { // VP8L
        const packed = d.getUint32(21,true);
        return checkSize(1+(packed&16383), 1+((packed>>>14)&16383));
      }
      if (type === 0x56503820) // VP8
        return checkSize(d.getUint16(26,true)&16383, d.getUint16(28,true)&16383);
    }
    throw new SourceError(invalidFile);
  }

  function validate(points) {
    if (points.length < 3) throw Error('每个轮廓至少需要三个点。');
    const cross = (a,b,c) => (b.x-a.x)*(c.y-a.y)-(b.y-a.y)*(c.x-a.x);
    const span = (a,b,c,d) => Math.max(a,b) >= Math.min(c,d) && Math.max(c,d) >= Math.min(a,b);
    const n=points.length;
    let area=0;
    for (let i=0; i<n; i++) {
      const a=points[i], b=points[(i+1)%n], next=points[(i+2)%n];
      area += a.x*b.y-b.x*a.y;
      if (!cross(a,b,next) && (b.x-a.x)*(next.x-b.x)+(b.y-a.y)*(next.y-b.y)<=0)
        throw Error('轮廓重叠或折返，请撤销后重画。');
      for (let j=i+2; j<n; j++) {
        if (i === 0 && j === n-1) continue; // adjacent across the closing edge
        const c=points[j], d=points[(j+1)%n];
        if (span(a.x,b.x,c.x,d.x) && span(a.y,b.y,c.y,d.y) &&
            cross(a,b,c)*cross(a,b,d)<=0 && cross(c,d,a)*cross(c,d,b)<=0)
          throw Error('轮廓交叉，请撤销后沿边缘依次描点。');
      }
    }
    if (!area) throw Error('轮廓没有面积。');
  }

  function trace(g, points) {
    g.beginPath();
    g.moveTo(points[0].x,points[0].y);
    for (let i=1; i<points.length; i++) g.lineTo(points[i].x,points[i].y);
    if (points.length>=3) g.closePath();
  }

  // Read in strips to avoid full-frame ImageData copies on small devices.
  function review(bitmap, display, mask, contours, background) {
    const {width:w,height:h}=bitmap;
    mask.width=w; mask.height=h;
    const m=mask.getContext('2d',{willReadFrequently:true});
    if (!m) throw Error('无法创建蒙版画布。');
    m.fillStyle='#000'; m.fillRect(0,0,w,h);
    m.fillStyle='#fff';
    for (const ring of contours) { trace(m,ring); m.fill(); }
    if (background) {
      let black=false, white=false;
      for (let y=0; y<h; y+=64) {
        const strip=m.getImageData(0,y,w,Math.min(64,h-y)), pixels=strip.data;
        for (let i=0; i<pixels.length; i+=4) {
          const level=pixels[i]>=128 ? 255 : 0;
          pixels[i]=pixels[i+1]=pixels[i+2]=level;
          pixels[i+3]=255;
          if (level) white=true;else black=true;
        }
        // Export and visible review use the same thresholded pixels.
        m.putImageData(strip,0,y);
        display.putImageData(strip,0,y);
      }
      if (!black || !white) throw Error('请同时留出黑色保留区和白色修补区，不能全选或全空。');
      return;
    }
    // Preview the same alpha upper bound as product_images._reviewed_matte.
    display.clearRect(0,0,w,h);
    display.drawImage(bitmap,0,0);
    let keep=false, remove=false;
    for (let y=0; y<h; y+=64) {
      const rows=Math.min(64,h-y);
      const pixels=display.getImageData(0,y,w,rows), matte=m.getImageData(0,y,w,rows).data;
      for (let i=0; i<matte.length; i+=4) {
        if (matte[i]<pixels.data[i+3]) pixels.data[i+3]=matte[i];
        if (pixels.data[i+3]===255) keep=true;
        if (matte[i]===0) remove=true;
      }
      display.putImageData(pixels,0,y);
    }
    if (!keep || !remove) throw Error('请同时留出不透明商品和要去除的背景，不能全选或全空。');
  }

  async function encode(mask) {
    const blob=await new Promise(resolve=>mask.toBlob(resolve,'image/png'));
    if (!blob || blob.type!=='image/png' || blob.size<57 || blob.size>byteLimit) throw Error();
    const d=new DataView(await blob.slice(0,26).arrayBuffer());
    const end=new DataView(await blob.slice(-12).arrayBuffer());
    if (end.getUint32(0)!==0 || end.getUint32(4)!==0x49454e44 || end.getUint32(8)!==0xae426082 ||
        d.getUint32(0)!==0x89504e47 || d.getUint32(4)!==0x0d0a1a0a || d.getUint32(8)!==13 ||
        d.getUint32(12)!==0x49484452 || d.getUint32(16)!==mask.width ||
        d.getUint32(20)!==mask.height || d.getUint8(24)!==8) throw Error();
    return blob;
  }

  // mount(host, file, {mode, onConfirm(pngBlob), onCancel()}) -> dispose()
  // External disposal is silent; explicit cancel closes and notifies the caller.
  function mount(host, file, {mode='product',onConfirm,onCancel}={}) {
    mounts.get(host)?.();
    const background=mode==='background', kind=background?'背景图':'商品图';
    const fallback=background?'请取消描边，改用同尺寸的黑白修补蒙版 PNG。':'请取消描边，改用同尺寸的商品主体蒙版 PNG。';
    const el=(tag,text='')=>{const node=document.createElement(tag);node.textContent=text;return node;};
    const guide=el('p',(background
      ? '沿旧鞋和旧阴影的外围依次点按，可分开圈选。白色修补，黑色保留；修补方向的两侧需留干净背景。'
      : '沿商品边缘依次点按，自动连回起点。两只鞋可分开描，轮廓内全部保留。')
      +'方向键微调，Shift 加速，回车落点。');
    guide.className='muted';
    const status=el('p','正在本地读取'+kind+'…'), bar=el('div'), frame=el('div');
    status.setAttribute('role','status');
    bar.className='row';
    frame.style.cssText='overflow:auto;max-height:55vh;max-width:100%;border-radius:8px';
    const canvas=el('canvas'), mask=el('canvas');
    canvas.tabIndex=0;
    canvas.setAttribute('aria-label',(background?'背景修补选区':'商品轮廓')+'，点按或方向键移动后按回车加点');
    canvas.style.cssText='display:block;cursor:crosshair;touch-action:manipulation;height:auto;border:0;padding:0;background:repeating-conic-gradient(#182a40 0 25%,#30445b 0 50%) 0/24px 24px';
    frame.append(canvas);
    host.replaceChildren(guide,frame,bar,status);
    let disposed=false, saving=false, reviewing=false, bitmap, display, cursor, zoom=0;
    let rings=[], draft=[];
    const button=(text,fn)=>{
      const b=el('button',text);
      b.type='button';
      b.onclick=()=>{
        if (!disposed && !b.disabled) return fn();
      };
      bar.append(b);
      return b;
    };
    function dispose() {
      if (disposed) return;
      disposed=true;
      bitmap?.close();
      canvas.width=canvas.height=mask.width=mask.height=1;
      mounts.delete(host);
      host.replaceChildren();
    }
    mounts.set(host,dispose);
    const magnify=button('原始大小',()=>{
      zoom=(zoom+1)%3;
      canvas.style.width=zoom ? canvas.width*(zoom===1?1:3)+'px' : '100%';
      magnify.textContent=['原始大小','放大至 3 倍','适应宽度'][zoom];
      if (!reviewing) draw();
      revealCursor();
    });
    const undo=button('撤销',()=>{
      if (draft.length) draft.pop(); else draft=rings.pop()||[];
      draw();
    });
    const reset=button('重画',()=>{rings=[];draft=[];draw();});
    const next=button('再描一处',()=>{
      try {validate(draft);rings.push(draft);draft=[];draw();}
      catch (e) {status.textContent=e.message;}
    });
    const inspect=button(background?'核对修补选区':'核对保留效果',()=>{
      try {
        if (draft.length) validate(draft);
        review(bitmap,display,mask,draft.length ? [...rings,draft] : rings,background);
        reviewing=true;
        state();
        status.textContent=background?'白色修补，黑色保留。这只是选区预览，确认后仍需点击生成。'
          :'请检查边缘和朝向。棋盘格是去除区，确认后仍需点击生成。';
      } catch (e) {
        draw();
        status.textContent=e.message;
      }
    });
    const back=button('返回描边',()=>{reviewing=false;draw();});
    const confirm=button(background?'确认修补选区':'确认主体蒙版',async()=>{
      saving=true; state(); status.textContent='正在生成无损蒙版…';
      let blob;
      try {
        blob=await encode(mask);
      } catch {
        if (!disposed) {
          saving=false;state();
          status.textContent='生成蒙版失败。'+fallback;
        }
        return;
      }
      if (disposed) return;
      dispose();
      onConfirm(blob);
    });
    confirm.className=inspect.className='primary';
    button('取消描边',()=>{dispose();onCancel?.();});
    function state() {
      const edit=!!bitmap && !reviewing;
      for (const b of [undo,reset,next,inspect]) b.hidden=b.disabled=!edit;
      undo.disabled=reset.disabled=!edit || (!draft.length && !rings.length);
      next.disabled=!edit || draft.length<3;
      inspect.disabled=!edit || (draft.length ? draft.length<3 : !rings.length);
      back.hidden=confirm.hidden=!reviewing;
      back.disabled=confirm.disabled=!reviewing || saving;
      magnify.disabled=!bitmap || saving;
      frame.hidden=!bitmap;
      canvas.style.cursor=reviewing?'default':'crosshair';
    }
    function draw() {
      const g=display, w=canvas.width, h=canvas.height;
      state();
      const scale=w/(canvas.getBoundingClientRect().width || w);
      g.clearRect(0,0,w,h); g.drawImage(bitmap,0,0);
      for (const ring of [...rings,draft]) {
        if (!ring.length) continue;
        trace(g,ring);
        g.fillStyle='rgba(0,220,220,.12)';g.fill();
        g.strokeStyle='#061933';g.lineWidth=3*scale;g.stroke();
        g.strokeStyle='#47ffdf';g.lineWidth=1.5*scale;g.stroke();
        for (const p of ring) {
          g.beginPath();g.arc(p.x,p.y,2.5*scale,0,2*Math.PI);
          g.fillStyle='#fff';g.fill();
        }
      }
      g.beginPath();g.arc(cursor.x,cursor.y,6*scale,0,2*Math.PI);
      g.lineWidth=2*scale;g.strokeStyle='#ffbd42';g.stroke();
      status.textContent=w+' × '+h+' · 已闭合 '+rings.length+' 处 · 当前 '+draft.length+' 点 · 光标 '+cursor.x+', '+cursor.y;
    }
    function revealCursor() {
      const r=canvas.getBoundingClientRect(), f=frame.getBoundingClientRect();
      const x=r.left+cursor.x*r.width/canvas.width-f.left, y=r.top+cursor.y*r.height/canvas.height-f.top;
      if (x<0 || x>f.width) frame.scrollLeft+=x-f.width/2;
      if (y<0 || y>f.height) frame.scrollTop+=y-f.height/2;
    }
    function place() {
      if (rings.reduce((n,r)=>n+r.length,draft.length)>=vertexLimit) {
        status.textContent='每张图最多描 '+vertexLimit+' 个点。请撤销或使用外部精细蒙版。';
        return;
      }
      if (draft.some(p=>p.x===cursor.x && p.y===cursor.y)) {
        status.textContent='这个点已标记，无需重复点击起点。';
        return;
      }
      draft.push({...cursor});
      draw();
    }
    // One click event per tap; keep native panning and pinch zoom available.
    canvas.onclick=e=>{
      if (disposed || reviewing || !bitmap) return;
      const r=canvas.getBoundingClientRect();
      const x=(e.clientX-r.left)/r.width, y=(e.clientY-r.top)/r.height;
      if (!(x>=0 && x<=1 && y>=0 && y<=1)) return;
      cursor={x:Math.round(x*canvas.width), y:Math.round(y*canvas.height)};
      place();
    };
    canvas.onkeydown=e=>{
      if (disposed || reviewing || !bitmap) return;
      if (e.key==='Enter' || e.key===' ') {e.preventDefault(); if (!e.repeat) place();return;}
      if (e.key==='Backspace') {e.preventDefault();undo.onclick();return;}
      const step=e.shiftKey?10:1;
      const delta={ArrowUp:[0,-step],ArrowDown:[0,step],ArrowLeft:[-step,0],ArrowRight:[step,0]}[e.key];
      if (!Array.isArray(delta)) return;
      e.preventDefault();
      cursor.x=Math.max(0,Math.min(canvas.width,cursor.x+delta[0]));
      cursor.y=Math.max(0,Math.min(canvas.height,cursor.y+delta[1]));
      revealCursor();draw();
    };
    state();
    (async()=>{
      try {
        if (!root.createImageBitmap || !canvas.toBlob || !file?.arrayBuffer || typeof onConfirm!=='function')
          throw Error('当前设备不支持本地描边。');
        const [w,h]=await sizeOf(file,kind);
        if (background && (w<3 || h<3)) throw new SourceError('背景图的宽高都至少需要 3 像素。');
        if (disposed) return;
        // Explicitly request EXIF orientation. Never request browser resizing.
        const image=await root.createImageBitmap(file,{imageOrientation:'from-image'});
        if (disposed) {image.close();return;}
        bitmap=image;
        if (!((image.width===w && image.height===h) || (image.width===h && image.height===w)))
          throw Error(kind+'尺寸异常。');
        canvas.width=image.width;canvas.height=image.height;canvas.style.width='100%';
        cursor={x:Math.floor(image.width/2),y:Math.floor(image.height/2)};
        display=canvas.getContext('2d',{willReadFrequently:true});
        if (!display) throw Error('无法创建描边画布。');
        draw();
      } catch (err) {
        if (disposed) return;
        bitmap?.close();bitmap=null;state();
        status.textContent=err instanceof SourceError
          ? err.message+'请取消描边，重新选择符合要求的'+kind+'。'
          : (err.name==='Error'?err.message:'无法解码'+kind+'。')+fallback;
      }
    })();
    return dispose;
  }

  root.OneProductMaskEditor=Object.freeze({mount});
})(window);
