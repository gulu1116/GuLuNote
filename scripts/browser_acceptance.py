"""Synthetic desktop/mobile viewport checks against real API/MySQL. Not a real phone."""
import os,subprocess,sys,time,json
from pathlib import Path
import httpx
from playwright.sync_api import sync_playwright
assert os.environ.get('GULUNOTE_MODE')=='test'
env={**os.environ,'GULUNOTE_ORIGINS':'http://127.0.0.1:8000'}
log=open('data/test/logs/browser-server.log','w')
server=subprocess.Popen([sys.executable,'-m','uvicorn','app.main:admin','--factory','--port','8000'],env=env,stdout=log,stderr=log)
try:
    with httpx.Client(trust_env=False,base_url='http://127.0.0.1:8000') as c:
        for _ in range(100):
            try:
                b=c.get('/api/v1/bootstrap').json()['data'];break
            except Exception:time.sleep(.1)
        from uuid import uuid4
        c.headers['X-CSRF-Token']=b['csrf_token']
        r=c.post('/api/v1/notes',json=dict(operation_id=str(uuid4()),library_epoch=b['library_epoch'],title='浏览器验收',markdown='初始内容'));r.raise_for_status();nid=r.json()['data']['id']
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True,args=['--no-sandbox'])
        context=browser.new_context();page=context.new_page();errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto('http://127.0.0.1:8000/notes/'+nid)
        page.locator('.cm-content').wait_for(timeout=30000)
        page.locator('.cm-content').fill('真实前后端保存测试')
        page.wait_for_timeout(4200)
        with httpx.Client(trust_env=False,base_url='http://127.0.0.1:8000') as c:assert c.get('/api/v1/notes/'+nid).json()['data']['markdown']=='真实前后端保存测试'
        page.evaluate('navigator.serviceWorker.ready');page.reload();page.locator('.cm-content').wait_for()
        context.set_offline(True)
        page.locator('.cm-content').fill('离线草稿必须保留');page.wait_for_timeout(600)
        page.reload();page.locator('.cm-content').wait_for(timeout=30000)
        assert '离线草稿必须保留' in page.locator('.cm-content').inner_text()
        context.set_offline(False);page.wait_for_timeout(7000)
        with httpx.Client(trust_env=False,base_url='http://127.0.0.1:8000') as c:assert c.get('/api/v1/notes/'+nid).json()['data']['markdown']=='离线草稿必须保留'
        page.set_viewport_size({'width':390,'height':844});page.reload();page.locator('.cm-content').wait_for()
        assert not errors,errors
        result={'desktop_real_save':'passed','offline_reload_reconnect':'passed','mobile_viewport':'passed','real_phone':'not_verified','browser':browser.version,'console_errors':errors}
        Path('docs/stages/P5/browser.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
        print(json.dumps(result,ensure_ascii=False));browser.close()
finally:
    server.terminate();server.wait(timeout=10);log.close()
