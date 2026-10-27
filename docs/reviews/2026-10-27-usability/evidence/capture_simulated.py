"""用浏览器拦截接口响应观察当前前端。所有资料、账号、回答均为合成。

不创建真实笔记，不接触真实账号，不调用模型。未定义的写请求直接中止。
这只能证明界面行为，不能证明后台、官方授权或模型可用。
"""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from playwright.sync_api import expect, sync_playwright

out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
today = datetime.now(ZoneInfo('Asia/Shanghai')).date()
stamp = today.isoformat() + 'T00:00:00Z'
sections = [{'id': 's-'+s, 'code': s, 'root_folder_id': 'r-'+s} for s in ['work','study','life','inbox']]
folders = [dict(id='f1',parent_id='r-work',section_id='s-work',name='项目资料',revision='1'),
           dict(id='f2',parent_id='f1',section_id='s-work',name='交付记录',revision='1'),
           dict(id='f3',parent_id='f2',section_id='s-work',name='验收说明',revision='1'),
           dict(id='f4',parent_id='r-study',section_id='s-study',name='研究资料',revision='1')]
notes = [dict(id='n1',folder_id='f2',title='审查样例：会议记录',markdown='# 会议记录\n\n这些是合成资料，不是用户笔记。\n\n## 下一步\n\n核对界面和使用流程。\n\n- 先确认目录\n- 再查看计划\n',revision='1',is_pinned=False,is_favorite=False,tags=['样例'],created_at=stamp,updated_at=stamp),
         dict(id='n2',folder_id='r-study',title='审查样例：学习记录',markdown='# 学习记录\n\n用于确认列表切换。',revision='1',is_pinned=False,is_favorite=False,tags=[],created_at=stamp,updated_at=stamp)]
def task(id,title,kind,start,due=''):
    return dict(id=id,title=title,description='合成事项',plan_kind=kind,plan_start=start,due_date=due,note_ids=[],completed_at=None,revision='1')
tasks = [task('t1','今天要做的事','day',today.isoformat()),
         task('t2','昨天没做完的事','day',(today-timedelta(days=1)).isoformat(),(today-timedelta(days=1)).isoformat()),
         task('t3','本周目标，今天到期','week',(today-timedelta(days=today.weekday())).isoformat(),today.isoformat()),
         task('t4','未安排但已到期','none','',(today-timedelta(days=1)).isoformat())]
providers = [dict(id='p-codex',display_name='审查样例 Codex',kind='codex',endpoint='',model='sample-model',key_configured=False,verified=False,revision='1',parameters_json={'agent_mode':True}),
             dict(id='p-api',display_name='审查样例 API',kind='openai_compatible_chat_completions',endpoint='https://example.invalid/v1',model='sample-model',key_configured=True,verified=True,revision='1',parameters_json={'agent_mode':True})]
report={'kind':'simulated-browser-responses','date':today.isoformat(),'pages':[], 'checks':{},'blocked_writes':[], 'unhandled_gets':[], 'mocked_ai_calls':0, 'real_ai_calls':0}

with sync_playwright() as p:
    browser=p.chromium.launch(headless=True,args=['--no-sandbox'])
    context=browser.new_context(viewport={'width':1366,'height':768},timezone_id='Asia/Shanghai',service_workers='block')
    page=context.new_page(); page_errors=[]
    page.on('pageerror',lambda e:page_errors.append(str(e)))
    def reply(route,data,status=200):
        route.fulfill(status=status,content_type='application/json',body=json.dumps({'data':data}))
    def route_api(route):
        path=urlparse(route.request.url).path.removeprefix('/api/v1')
        if route.request.method not in ['GET','HEAD','OPTIONS']:
            if path=='/ai/questions':
                report['mocked_ai_calls']+=1
                reply(route,{'request_id':'answer-'+str(report['mocked_ai_calls']),'session_id':'sample-session'})
            else:
                report['blocked_writes'].append({'method':route.request.method,'path':path});route.abort()
            return
        if path=='/bootstrap':
            reply(route,{'csrf_token':'synthetic-not-a-real-token','library_epoch':'synthetic-epoch','sections':sections,'capabilities':{'management':True}})
        elif path=='/settings':
            reply(route,{'version_limit':{'value':20},'attachment_max_bytes':{'value':5242880},'timezone':{'value':'Asia/Shanghai'},'video_extensions':{'value':['.mp4','.webm']}})
        elif path.startswith('/folders/') and path.endswith('/children'):
            reply(route,{'items':[f for f in folders if f['parent_id']==path.split('/')[2]],'next_cursor':None})
        elif path=='/tags': reply(route,{'items':[]})
        elif path=='/sync/changes': reply(route,{'items':[],'next_cursor':'synthetic-cursor','window_token':'synthetic-window','has_more':False})
        elif path=='/notes': reply(route,{'items':notes,'next_cursor':None})
        elif path=='/sync/note-bundles':
            ids=parse_qs(urlparse(route.request.url).query).get('note_ids',[''])[0].split(',')
            reply(route,{'notes':[n for n in notes if n['id'] in ids],'assets':[],'versions':[]})
        elif path=='/tasks': reply(route,{'items':tasks,'next_cursor':None})
        elif path=='/search': reply(route,{'items':[{'note_id':'n1'}],'next_cursor':None})
        elif path=='/providers': reply(route,{'items':providers})
        elif path.endswith('/codex/status'): reply(route,{'authenticated':False,'account':None,'login':None})
        elif path=='/ai/requests/answer-1':
            reply(route,{'state':'completed','result_json':{'answer':'第一问的答案：资料在交付记录目录。\n\n## 后续建议\n- 先读说明\n- 再做检查','mock':True,'citations':[],'agent_steps':[{},{}]},'evidence':[]})
        elif path.startswith('/ai/requests/'):
            reply(route,{'state':'failed','error':'审查模拟：第二问网络失败'})
        else:
            report['unhandled_gets'].append(path); reply(route,{'items':[],'next_cursor':None})
    context.route('**/api/**',route_api)

    def visit(path):
        page.goto('http://127.0.0.1:8000'+path,wait_until='domcontentloaded')
        expect(page.locator('.sidebar-foot')).to_contain_text('本地服务已连接')
        page.evaluate('document.fonts.ready')
        page.wait_for_function('Array.from(document.images).every(i=>i.complete)')
        page.evaluate('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
    def capture(name):
        page.evaluate("""()=>{if(document.querySelector('#audit-label'))return;let e=document.createElement('div');e.id='audit-label';e.textContent='界面审查：合成资料 / 未登录账号 / 未调用模型';e.style='position:fixed;bottom:2px;right:2px;z-index:2147483647;background:#fff6bc;color:#222;padding:3px 8px;font:12px sans-serif;pointer-events:none';document.body.append(e);} """)
        report['pages'].append({'name':name,'path':page.url.split(':8000')[-1],**page.evaluate("""()=>({viewport:[innerWidth,innerHeight],document:[document.documentElement.scrollWidth,document.documentElement.scrollHeight],elements:[...document.querySelectorAll('.writing-grid,.source-block,.reading-block,dialog,.detail-body')].map(e=>({class:e.className,display:getComputedStyle(e).display,rect:e.getBoundingClientRect().toJSON(),scrollHeight:e.scrollHeight,clientHeight:e.clientHeight})),active:document.activeElement?.getAttribute('aria-label')})""")})
        page.screenshot(path=str(out/(name+'.png')),full_page=False)

    visit('/sections/work/folders/root');capture('sim-library-tree')
    page.get_by_role('button',name='› 项目资料',exact=True).click()
    report['checks']['parent_folder_list_empty']=page.locator('.note-list').inner_text()
    report['checks']['folder_tree_expand_controls']=page.locator('.folder-tree [aria-expanded]').count()
    capture('sim-parent-folder')
    visit('/notes/n1');capture('sim-editor-1366x768')
    report['checks']['editor_folder_tree_count']=page.locator('.folder-tree').count()
    page.get_by_role('tab',name='分栏',exact=True).click();capture('sim-editor-split-wide')
    page.set_viewport_size({'width':1024,'height':640});capture('sim-editor-split-after-resize')
    report['checks']['split_after_resize']=page.evaluate("""()=>({selected:[...document.querySelectorAll('[role=tab][aria-selected=true]')].map(e=>e.textContent),mode:document.querySelector('.writing-grid').dataset.mode,sourceDisplay:getComputedStyle(document.querySelector('.source-block')).display,previewDisplay:getComputedStyle(document.querySelector('.reading-block')).display})""")
    page.get_by_role('tab',name='编辑',exact=True).click();page.get_by_role('tab',name='分栏',exact=True).click()
    report['checks']['split_clicked_narrow']=page.locator('.writing-grid').get_attribute('data-mode')
    page.set_viewport_size({'width':1366,'height':768})
    visit('/home');page.get_by_role('button',name='查看全部 →',exact=True).click()
    report['checks']['home_view_all_destination']=page.url.split(':8000')[-1]
    visit('/planner?view=day');capture('sim-planner-today')
    report['checks']['today_main_items']=page.locator('.planner-item strong').all_text_contents()
    report['checks']['today_side_items']=page.locator('.quiet-card > div > p').all_text_contents()
    page.get_by_label('搜索事项',exact=True).fill('没有匹配的内容');capture('sim-planner-search')
    report['checks']['search_main_count']=page.locator('.planner-item').count()
    report['checks']['search_side_items']=page.locator('.quiet-card > div > p').all_text_contents()
    page.get_by_role('button',name='长期',exact=True).click();page.get_by_label('搜索事项',exact=True).fill('')
    report['checks']['long_main_items']=page.locator('.planner-item strong').all_text_contents()
    report['checks']['long_side_items']=page.locator('.quiet-card > div > p').all_text_contents()
    capture('sim-planner-long')
    page.get_by_role('button',name='添加事项',exact=True).click()
    page.get_by_label('标题',exact=True).fill('仅检查键盘操作')
    page.get_by_label('标题',exact=True).press('Enter')
    report['checks']['task_enter_keeps_dialog_open']=page.get_by_role('dialog').is_visible()
    page.keyboard.press('Escape')
    visit('/search?q=下一步')
    page.get_by_label('搜索范围',exact=True).select_option('work')
    page.get_by_label('排序',exact=True).select_option('time')
    expect(page.locator('.result-row')).to_have_count(1)
    report['checks']['search_snippet']=page.locator('.result-row p').inner_text()
    report['checks']['search_url_with_filters']=page.url.split(':8000')[-1]
    capture('sim-search-match-missing-from-snippet')
    page.locator('.result-row').click();expect(page.get_by_label('笔记标题',exact=True)).to_be_visible()
    page.go_back(wait_until='domcontentloaded');expect(page.get_by_label('搜索范围',exact=True)).to_be_visible()
    report['checks']['search_scope_after_back']=page.get_by_label('搜索范围',exact=True).input_value()
    report['checks']['search_sort_after_back']=page.get_by_label('排序',exact=True).input_value()
    capture('sim-search-filters-after-back')
    visit('/settings/ai');expect(page.get_by_role('dialog')).to_be_visible();capture('sim-ai-configured-services')
    visit('/assistant');page.get_by_label('服务商与模型',exact=True).select_option('p-api')
    page.get_by_label('问题',exact=True).fill('第一问：资料在哪里？');page.get_by_role('button',name='发送问题',exact=True).click()
    expect(page.get_by_text('第一问的答案：资料在交付记录目录。',exact=False)).to_be_visible();capture('sim-ai-first-answer')
    page.get_by_label('问题',exact=True).fill('第二问：明天要做什么？');page.get_by_role('button',name='发送问题',exact=True).click()
    expect(page.get_by_role('alert')).to_contain_text('第二问网络失败')
    report['checks']['ai_question_after_second_failure']=page.locator('.question-bubble').inner_text()
    report['checks']['ai_old_answer_still_visible']=page.get_by_text('第一问的答案：资料在交付记录目录。',exact=False).is_visible()
    capture('sim-ai-old-answer-with-new-question')
    page.get_by_label('服务商与模型',exact=True).select_option('p-codex')
    report['checks']['answer_remains_after_provider_change']=page.get_by_text('第一问的答案：资料在交付记录目录。',exact=False).is_visible()
    page.get_by_role('button',name='设置与数据',exact=True).click()
    page.get_by_role('button',name='AI 助手',exact=True).click()
    report['checks']['answer_visible_after_page_return']=page.get_by_text('第一问的答案：资料在交付记录目录。',exact=False).count()>0
    report['checks']['question_after_page_return']=page.get_by_label('问题',exact=True).input_value()
    capture('sim-ai-after-leaving-and-returning')
    page.get_by_role('button',name='调整范围',exact=True).click()
    page.locator('select[aria-label="问答范围"]').select_option('f4')
    page.get_by_role('button',name='确认范围',exact=True).click()
    report['checks']['study_folder_shown_scope']=page.locator('.scope-bar .tag').inner_text()
    capture('sim-ai-study-folder-shown-as-work')
    report['page_errors']=page_errors
    (out/'simulated-results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
    print(json.dumps({'pages':len(report['pages']),'checks':report['checks'],'blocked_writes':report['blocked_writes'],'unhandled_gets':report['unhandled_gets'],'page_errors':page_errors,'mocked_ai_calls':report['mocked_ai_calls'],'real_ai_calls':0},ensure_ascii=False))
    browser.close()
