"""Local real-browser smoke test, does not use paid models."""
import os, subprocess, tempfile, time, socket
from urllib.request import urlopen
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
with tempfile.TemporaryDirectory() as tmp:
    with socket.socket() as s: s.bind(('127.0.0.1',0)); port=s.getsockname()[1]
    env={**os.environ,'ONE_DB':str(Path(tmp)/'browser.db'),'ONE_TOKEN':'','ONE_ENABLE_AI':'no'}
    server=subprocess.Popen([os.sys.executable,'-m','uvicorn','src.main:app','--host','127.0.0.1','--port',str(port)],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        url=f'http://127.0.0.1:{port}'
        for _ in range(100):
            try: urlopen(url,timeout=1).close(); break
            except OSError: time.sleep(.1)
        else: raise RuntimeError('Server failed to start')
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=os.getenv('CHROMIUM','/usr/bin/chromium'),args=['--no-sandbox']); page=browser.new_page(viewport={'width':1600,'height':1000}); errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto(url); expect(page.get_by_role('heading',name='ONE OS 壹号')).to_be_visible()
            def new(name):
                page.locator('#new').click(); page.locator('[name=name]').fill(name);page.locator('[name=goal]').fill('制作测试网站');page.get_by_role('button',name='确认',exact=True).click();expect(page.locator('#dialog')).not_to_be_visible();expect(page.get_by_role('heading',name=name,exact=True)).to_be_visible()
            new('项目 A'); page.locator('main textarea').fill('任务一');page.get_by_role('button',name='发送指令').click();expect(page.get_by_text('你：任务一')).to_be_visible()
            page.get_by_role('button',name='领取',exact=True).click();expect(page.get_by_role('button',name='提交成果',exact=True)).to_be_visible();page.get_by_role('button',name='提交成果',exact=True).click();page.locator('[name=evidence]').fill('本地测试成果');page.get_by_role('button',name='确认',exact=True).click();expect(page.get_by_role('button',name='确认通过',exact=True)).to_be_visible();page.get_by_role('button',name='确认通过',exact=True).click();page.locator('[name=evidence]').fill('测试确认');page.get_by_role('button',name='确认',exact=True).click();expect(page.locator('#projects').get_by_text('1/6 已验收')).to_be_visible()
            page.locator('#newknowledge').click();page.locator('[name=title]').fill('通用经验');page.locator('[name=body]').fill('项目可复用模板');page.locator('[name=scope]').select_option('shared');page.get_by_role('button',name='确认',exact=True).click();expect(page.locator('#dialog')).not_to_be_visible();new('项目 B');expect(page.get_by_text('你：任务一')).to_have_count(0)
            page.get_by_role('button',name='知识经验',exact=True).click();expect(page.get_by_text('通用经验',exact=True)).to_be_visible();page.get_by_role('button',name='引用到当前项目').click();expect(page.get_by_text('公司共享 · 来源项目 #1 · 已引用')).to_be_visible()
            page.get_by_role('button',name='总览',exact=True).click(); page.screenshot(path=os.environ.get('ONE_SCREENSHOT','/tmp/one-os-preview.png'),full_page=True)
            page.reload();expect(page.get_by_role('heading',name='项目 B',exact=True)).to_be_visible();page.set_viewport_size({'width':390,'height':844});assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'); assert not errors,errors
            browser.close(); print('Browser smoke: project creation, chat persistence, task transition, shared knowledge, reload, mobile width, zero JS exceptions — PASS')
    finally:
        server.terminate();server.wait(timeout=10)
