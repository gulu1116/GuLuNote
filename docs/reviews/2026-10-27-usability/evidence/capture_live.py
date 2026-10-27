"""只读检查正在运行的界面；拒绝所有 API 写请求，不保存用户正文或密钥。

在 app 容器中运行，截图和结果写入参数指定的临时目录。
只在知识库、任务和服务配置均为空时截图，避免将个人资料收入审查文档。
"""
import json
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
report = {"kind": "live-read-only", "blocked_writes": [], "pages": [], "checks": {}}
metrics = """() => {
 const rect = e => {const b=e.getBoundingClientRect();const s=getComputedStyle(e);
 return {x:Math.round(b.x),y:Math.round(b.y),width:Math.round(b.width),height:Math.round(b.height),
 bottom:Math.round(b.bottom),display:s.display,scrollHeight:e.scrollHeight,clientHeight:e.clientHeight};};
 const selectors=['.shell','.sidebar','.content-panel','.hero','.home-grid','.library-layout',
 '.folder-tree','.library-content','.planner-grid','.filter-row','.scope-bar','.question-input',
 '.detail-dialog','.detail-body','.dialog-foot','.writing-grid','.source-block','.reading-block'];
 return {viewport:[innerWidth,innerHeight],document:[document.documentElement.scrollWidth,document.documentElement.scrollHeight],
 elements:Object.fromEntries(selectors.map(s=>[s,[...document.querySelectorAll(s)].map(rect)])),
 active:{tag:document.activeElement?.tagName,label:document.activeElement?.getAttribute('aria-label')},
 overflow:[...document.querySelectorAll('main button,main input,main select,main textarea')]
 .filter(e=>{const b=e.getBoundingClientRect();return b.width && (b.right>innerWidth+1||b.left< -1);})
 .map(e=>({tag:e.tagName,class:e.className,label:e.getAttribute('aria-label'),...rect(e)}))};
}"""

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, args=['--no-sandbox'])
    context = browser.new_context(viewport={"width": 1366, "height": 768}, timezone_id="Asia/Shanghai", service_workers="block")
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))

    def guard(route):
        if route.request.method not in ['GET', 'HEAD', 'OPTIONS']:
            report['blocked_writes'].append({"method": route.request.method, "url": route.request.url.split('?')[0]})
            route.abort()
        else:
            route.continue_()

    context.route('**/api/**', guard)

    def visit(path):
        page.goto('http://127.0.0.1:8000' + path, wait_until='domcontentloaded')
        expect(page.locator('.sidebar-foot')).to_contain_text('本地服务已连接')
        expect(page.locator('.hero,.content-panel').first).to_be_visible()
        page.evaluate('document.fonts.ready')
        page.wait_for_function('Array.from(document.images).every(i=>i.complete)')
        page.evaluate('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')

    visit('/home')
    report['counts'] = page.evaluate("""async()=>{const out={};for(const k of ['notes','tasks','providers']){
      const j=await(await fetch('/api/v1/'+k+'?limit=1')).json();
      if(!j.data||!Array.isArray(j.data.items))throw Error('无法确认资料为空');
      out[k]=j.data.items.length;}return out;}""")
    if any(report['counts'].values()):
        raise RuntimeError('已有个人资料：停止自动截图，改用隔离的合成资料。')

    def capture(name, screenshot=True):
        item = {'name': name, 'path': page.url.split(':8000')[-1], **page.evaluate(metrics)}
        if screenshot:
            page.screenshot(path=str(out / (name + '.png')), full_page=False)
            item['screenshot'] = name + '.png'
        report['pages'].append(item)

    routes = [('home','/home'),('library','/sections/work/folders/root'),
              ('planner','/planner?view=day'),('assistant','/assistant'),('settings','/settings')]
    for width,height in [(1024,640),(1280,720),(1366,768),(1440,900),(1920,1080),(2560,1440)]:
        page.set_viewport_size({'width':width,'height':height})
        for name,path in routes:
            visit(path)
            capture(f'live-{name}-{width}x{height}', screenshot=(width==1366 or (name in ['home','planner'] and width in [1024,1920,2560])))

    page.set_viewport_size({'width':1366,'height':768})
    visit('/sections/work/folders/root')
    page.get_by_role('button',name='+ 新建目录',exact=True).click()
    capture('live-new-folder-1366x768')
    report['checks']['folder_initial_focus'] = page.evaluate("document.activeElement.getAttribute('aria-label')")
    page.get_by_label('目录名称',exact=True).fill('仅检查表单，未保存')
    page.keyboard.press('Escape')
    page.get_by_role('button',name='+ 新建目录',exact=True).click()
    report['checks']['folder_draft_after_escape'] = page.get_by_label('目录名称',exact=True).input_value()
    page.keyboard.press('Escape')

    visit('/planner?view=day')
    page.get_by_role('button',name='添加事项',exact=True).click()
    capture('live-new-task-1366x768')
    report['checks']['task_initial_focus'] = page.evaluate("document.activeElement.getAttribute('aria-label')")
    page.keyboard.press('Escape')
    page.get_by_label('查看计划日期',exact=True).fill('2026-10-30')
    report['checks']['planner_different_date_heading'] = page.locator('.section-heading').inner_text()
    capture('live-planner-selected-future-date')

    visit('/settings/ai')
    expect(page.get_by_role('dialog')).to_be_visible()
    capture('live-ai-api-1366x768')
    page.get_by_label('接入方式').select_option('codex')
    capture('live-ai-codex-1366x768')
    visit('/settings/appearance')
    expect(page.get_by_role('dialog')).to_be_visible()
    capture('live-appearance-1366x768')
    visit('/settings/data')
    expect(page.get_by_role('dialog')).to_be_visible()
    page.get_by_text('完整知识库备份',exact=True).first.scroll_into_view_if_needed()
    capture('live-backup-1366x768')
    visit('/assistant')
    page.get_by_label('问题',exact=True).fill('怎样开始使用 AI？')
    report['checks']['send_enabled_without_provider'] = page.get_by_role('button',name='发送问题',exact=True).is_enabled()
    page.get_by_role('button',name='调整范围',exact=True).click()
    capture('live-ai-scope-1366x768')
    report['page_errors'] = errors
    (out/'live-results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
    print(json.dumps({'pages':len(report['pages']),'checks':report['checks'],'blocked_writes':report['blocked_writes'],'page_errors':errors},ensure_ascii=False))
    browser.close()
