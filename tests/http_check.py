"""Start real HTTP server, verify persistence across restart, no external APIs."""
import tempfile,subprocess,sys,os,time,socket,json
from pathlib import Path
from urllib.request import urlopen,Request
with tempfile.TemporaryDirectory() as d:
    env={**os.environ,'ONE_DB':str(Path(d)/'one.db'),'ONE_TOKEN':'test-local-only','ONE_ENABLE_AI':'no'}
    with socket.socket() as s: s.bind(('127.0.0.1',0)); port=s.getsockname()[1]
    url=f'http://127.0.0.1:{port}'
    def start():
        p=subprocess.Popen([sys.executable,'-m','uvicorn','src.main:app','--host','127.0.0.1','--port',str(port)],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(100):
            try: urlopen(url,timeout=1).close(); return p
            except OSError: time.sleep(.1)
        p.terminate();p.wait();raise RuntimeError('startup failure')
    def call(path,data=None):
        req=Request(url+path,data=json.dumps(data).encode() if data is not None else None,headers={'Content-Type':'application/json','X-One-Token':'test-local-only'})
        with urlopen(req,timeout=5) as r:return json.load(r)
    p=start()
    try:
        assert b'ONE OS' in urlopen(url).read(); assert b'async function' in urlopen(url+'/static/app.js').read()
        i=call('/api/projects',{'name':'HTTP test','goal':'restart check'})['id'];call(f'/api/projects/{i}/messages',{'body':'persistent'})
    finally:p.terminate();p.wait(timeout=10)
    p=start()
    try:assert call(f'/api/projects/{i}')['messages'][0]['body']=='persistent'
    finally:p.terminate();p.wait(timeout=10)
    print('Real HTTP + restart persistence: PASS')
