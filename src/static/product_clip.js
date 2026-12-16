// Browser-only product reel. No network, no audio capture, no generated products.
(function (root) {
  'use strict';
  const W = 720, H = 1280;
  const unsupported = '此浏览器不支持录制竖屏视频。请在支持画布录制的新版 Safari 或 Chrome 中打开。';
  const interrupted = '生成已中断。请保持页面在前台并重新生成。';
  function format(c) {
    const R = root.MediaRecorder;
    if (!c.captureStream || !R || !R.isTypeSupported || !root.requestAnimationFrame) return '';
    return ['video/mp4;codecs=avc1.42E01F', 'video/mp4', 'video/webm;codecs=vp8', 'video/webm']
      .find(type => R.isTypeSupported(type)) || '';
  }
  // Decode one source at a time; retain only fitted frames, not all full-size photos.
  async function frame(file) {
    if (!file || !/^image\/(jpeg|png|webp)$/i.test(file.type) || file.size > 20*1024*1024)
      throw Error('请选择单张不超过 20 MiB 的 JPG、PNG 或 WebP 图片。');
    const img = new Image(), url = URL.createObjectURL(file);
    try {
      await new Promise((ok, fail) => {
        img.onload = ok;
        img.onerror = () => fail(Error('无法读取图片，请换 JPG 或 PNG 重试。'));
        img.src = url;
      });
      const w = img.naturalWidth, h = img.naturalHeight;
      if (!(w > 0 && h > 0) || w*h > 50000000) throw Error('图片过大或无效，请选择较小的副本。');
      const f = document.createElement('canvas'), s = Math.min(W/w, H/h);
      f.width = Math.max(1, Math.round(w*s)); f.height = Math.max(1, Math.round(h*s));
      const ctx = f.getContext('2d');
      if (!ctx) throw Error('设备内存不足，请减少图片数量。');
      ctx.drawImage(img, 0, 0, f.width, f.height);
      return f;
    } finally {
      URL.revokeObjectURL(url);
    }
  }
  // Container signatures alone do not prove playback. Require a decodable first
  // frame without autoplay, remote uploads, or claiming full-file validation.
  async function verifyRecording(blob, signal) {
    const head=new Uint8Array(await blob.slice(0,12).arrayBuffer());
    const mp4=blob.type.startsWith('video/mp4')&&head[4]===102&&head[5]===116&&head[6]===121&&head[7]===112;
    const webm=blob.type.startsWith('video/webm')&&head[0]===0x1a&&head[1]===0x45&&head[2]===0xdf&&head[3]===0xa3;
    if(head.length!==12||(!mp4&&!webm))throw Error('录制文件格式异常，未生成可下载短片。');
    if(signal?.aborted||document.hidden)throw Error(interrupted);
    const video=document.createElement('video');
    if(typeof video.load!=='function')throw Error('此浏览器不支持视频回读，请更换浏览器。');
    video.muted=true;video.playsInline=true;video.preload='auto';
    const url=URL.createObjectURL(blob);
    let timer,cancel,hide;
    try {
      await new Promise((resolve,reject)=>{
        const fail=()=>reject(Error('录制文件无法解码，请重新生成或更换浏览器。'));
        cancel=()=>reject(Error(interrupted));
        hide=()=>{if(document.hidden)cancel();};
        signal?.addEventListener('abort',cancel);
        document.addEventListener('visibilitychange',hide);
        video.onerror=fail;
        video.onloadeddata=()=>{
          if(!(video.readyState>=2))return fail();
          if(video.videoWidth!==W||video.videoHeight!==H)
            return reject(Error('录制的视频尺寸异常，请重新生成。'));
          try {
            const sample=document.createElement('canvas');
            sample.width=sample.height=1;
            sample.getContext('2d').drawImage(video,0,0,1,1);
            resolve();
          } catch { fail(); }
        };
        timer=setTimeout(()=>reject(Error('录制文件解码超时，请重新生成或更换浏览器。')),6000);
        try {video.src=url;video.load();} catch {fail();}
      });
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener('abort',cancel);
      document.removeEventListener('visibilitychange',hide);
      video.onloadeddata=video.onerror=null;
      try{video.removeAttribute('src');video.load();}catch{}
      URL.revokeObjectURL(url);
    }
    if(signal?.aborted||document.hidden)throw Error(interrupted);
    return blob;
  }
  async function generate(files, {seconds=10, signal}={}) {
    const list = Array.from(files || []);
    if (!list.length || list.length > 8) throw Error('请选择 1 至 8 张商品图。');
    if (![10,15].includes(seconds)) throw Error('请选择 10 或 15 秒。');
    const c = document.createElement('canvas');
    c.width=W; c.height=H;
    const type=format(c), g=c.getContext('2d');
    if (!type || !g) throw Error(unsupported);
    const frames=[];
    let stream, recorder, animation, timer, cancel, onHide, recording;
    function paint(t) {
      const offset = Math.min(.999999, t)*frames.length;
      const f = frames[Math.floor(offset)];
      // Gentle push-in and hard cuts. Entire original stays inside the frame.
      const s = .92 + .08*(offset % 1);
      const w=f.width*s, h=f.height*s;
      g.fillStyle='#0a101a'; g.fillRect(0,0,W,H);
      g.drawImage(f,(W-w)/2,(H-h)/2,w,h);
      return f;
    }
    try {
      for (const file of list) {
        if (signal?.aborted) throw Error(interrupted);
        frames.push(await frame(file));
      }
      if (signal?.aborted || document.hidden) throw Error(interrupted);
      paint(0);
      try {
        stream=c.captureStream(25);
        recorder=new root.MediaRecorder(stream,{mimeType:type,videoBitsPerSecond:4500000});
      } catch { throw Error(unsupported); }
      recording=await new Promise((resolve, reject)=>{
        const chunks=[];
        let finishing=false;
        cancel=()=>reject(Error(interrupted));
        onHide=()=>{ if(document.hidden) cancel(); };
        signal?.addEventListener('abort',cancel);
        document.addEventListener('visibilitychange',onHide);
        recorder.ondataavailable=e=>{ if(e.data?.size)chunks.push(e.data); };
        recorder.onerror=()=>reject(Error('录制出错，请减少图片数量或更换浏览器。'));
        recorder.onstop=()=>{
          if(!finishing || !chunks.length) return reject(Error('未录到完整视频，请重新生成。'));
          try{resolve(new Blob(chunks,{type:recorder.mimeType||chunks[0].type||type}));}
          catch{reject(Error('录制文件合并失败，请重新生成。'));}
        };
        recorder.start();
        timer=setTimeout(()=>reject(Error('视频生成超时，请在前台重试。')),seconds*1000+7000);
        const start=performance.now();
        // Count successful recording-time canvas draws, not the setup paint
        // or the final stop tick. Never squeeze missed photos into one frame.
        const shown=new Set();
        function tick(now) {
          try {
            const t=Math.max(0, (now-start)/(1000*seconds));
            if(t>=1) {
              if(shown.size!==frames.length)
                return reject(Error('录制卡顿，部分图片未展示。请减少图片数量或关闭其他应用后重试。'));
              paint(t);finishing=true;recorder.stop();
            } else {
              shown.add(paint(t));
              animation=root.requestAnimationFrame(tick);
            }
          } catch { reject(Error('录制中断，请重试。')); }
        }
        animation=root.requestAnimationFrame(tick);
      });
    } finally {
      if (cancel) signal?.removeEventListener('abort',cancel);
      if (onHide) document.removeEventListener('visibilitychange',onHide);
      if (animation!=null) root.cancelAnimationFrame(animation);
      clearTimeout(timer);
      if (recorder && recorder.state!=='inactive') { try{ recorder.stop(); } catch{} }
      stream?.getTracks().forEach(track=>track.stop());
      for (const f of [...frames,c]) f.width=f.height=1;
    }
    return verifyRecording(recording,signal);
  }

  const mounts = new WeakMap();
  function mount(container) {
    mounts.get(container)?.();
    const el=(tag,txt='')=>{ const n=document.createElement(tag);n.textContent=txt;return n; };
    const section=el('section'), label=el('label','上传商品图片（1 至 8 张）');
    const files=el('input'), duration=el('select'), button=el('button','生成短片');
    files.type='file'; files.accept='image/jpeg,image/png,image/webp'; files.multiple=true;
    label.append(files);
    duration.setAttribute('aria-label','短片时长');
    for (const n of [10,15]) { const o=el('option',n+' 秒');o.value=String(n);duration.append(o); }
    button.type='button';button.className='primary';button.disabled=true;
    const note=el('p','9:16 无声原图展示，不生成模特试穿。缩放、编码会影响画质。');
    note.className='muted';
    const status=el('p'), preview=el('video'), link=el('a','下载视频');
    status.setAttribute('role','status');
    preview.controls=preview.playsInline=true;preview.hidden=link.hidden=true;
    preview.style.cssText='width:min(100%,320px);max-height:60vh;vertical-align:middle;margin:10px 12px 0 0';
    link.style.color='var(--cyan,#37e1dc)';
    section.append(el('h3','商品短片'),note,label,duration,button,status,preview,link);
    container.append(section);
    let url, task, disposed=false;
    const enabled=!!format(document.createElement('canvas')) && !!root.AbortController;
    function reset() {
      if(url) {
        preview.pause();preview.removeAttribute('src');preview.load();
        link.removeAttribute('href');URL.revokeObjectURL(url);url=null;
      }
      link.hidden=preview.hidden=true;
      status.textContent=enabled?'':unsupported;
      button.disabled=!enabled || !files.files.length || !!task;
    }
    files.onchange=duration.onchange=reset;
    reset();
    button.onclick=async()=>{
      if(button.disabled||disposed)return;
      reset();task=new root.AbortController();
      button.disabled=files.disabled=duration.disabled=true;
      status.textContent='正在生成，请保持页面在前台…';
      try {
        const blob=await generate(files.files,{seconds:Number(duration.value),signal:task.signal});
        if(disposed)return;
        url=URL.createObjectURL(blob);
        const ext=blob.type.includes('mp4')?'mp4':'webm';
        link.download='ONE-OS-商品短片.'+ext;link.href=preview.src=url;
        preview.hidden=link.hidden=false;
        status.textContent='已生成 '+ext.toUpperCase()+'，可先播放再下载。';
      } catch(e) { if(!disposed)status.textContent=e.message; }
      finally {task=null;button.disabled=files.disabled=duration.disabled=false;}
    };
    function dispose() {
      if(disposed)return;
      disposed=true;task?.abort();reset();section.remove();mounts.delete(container);
      observer?.disconnect();
    }
    const observer=root.MutationObserver && new root.MutationObserver(()=>{
      if(!section.isConnected) dispose();
    });
    observer?.observe(document.body,{childList:true,subtree:true});
    mounts.set(container,dispose);
    return dispose;
  }
  root.OneProductClip={generate,mount};
})(window);
