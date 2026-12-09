"""Run with Playwright and Flask, using a disposable, offline Chromium page."""
import os
from pathlib import Path

from flask import Flask, render_template_string
from playwright.sync_api import sync_playwright

app = Flask(__name__)
app.add_url_rule('/', 'index', lambda: '')
template = Path(__file__).resolve().parents[1] / 'templates/index.html'
with app.test_request_context('/'):
    html = render_template_string(template.read_text(), native_fnos=True, gateway_mode=True,
                                  app_version='test', default_mount_path='/vol1/' + 'folder' * 25,
                                  default_extract_path='/vol1/output')


def relay(route):
    url = route.request.url
    if url == 'http://layout.test/':
        route.fulfill(content_type='text/html', body=html)
    elif 'fnos-extractor.png' in url:
        icon = template.parents[1] / 'packaging/fnos/app/ui/images/icon_64.png'
        route.fulfill(content_type='image/png', body=icon.read_bytes())
    elif url.endswith('trim-web-app.js'):
        route.fulfill(content_type='text/javascript', body='export class TrimApp {parseAppAuthCallback(){}}')
    else:
        route.fulfill(json={'paths': [], 'logs': ('record' * 80 + '\n') * 120, 'count': 1})


with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=os.getenv('CHROME_BIN'))
    page = browser.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.route('**/*', relay)
    page.goto('http://layout.test/')
    page.add_style_tag(content='* {transition:none !important}')
    page.evaluate("""() => {
        const name = 'long'.repeat(40);
        archives = [{path:'/' + name, name, size:12345, is_archive:true, encrypted:true, cached:true}];
        renderArchiveList();
        renderSubdirectories([{path:'/'+name,name,count:14323,size:222222222}], '/vol1', false);
        updateWorkflowSection();
        for(const id of ['progressSection','statusGrid','listSection','directoryTreePanel'])
            document.getElementById(id).style.display = id === 'statusGrid' ? 'grid' : 'block';
        document.getElementById('taskLog').textContent = name.repeat(12);
        document.getElementById('currentProgressText').textContent = name;
        document.getElementById('directoryTree').appendChild(createDirectoryNode({
            path:'/'+name, name, readable:true, has_children:false
        }, 0));
    }""")
    sizes = [(1440,900), (1024,640), (822,596), (800,480), (640,400),
             (600,360), (480,320), (390,640), (320,300)]
    for width, height in sizes:
        page.set_viewport_size(dict(width=width, height=height))

        def check(label):
            failures = page.evaluate("""() => {
                const modal = document.querySelector('.modal.active');
                const root = modal || document;
                const issues = [];
                for(const el of root.querySelectorAll(
                    '.modal-content,.modal-body,.tabs,.tab-btn,.modal-footer,.container,.content,' +
                    '.workflow-card,.rename-field,.archive-list,.subdir-list,.directory-tree,' +
                    '.progress-container,.task-log,.debug-panel,.controls,.input-group,.directory-selector-toolbar')) {
                    if(el.clientWidth && el.scrollWidth > el.clientWidth + 2)
                        issues.push([el.id || el.className, el.scrollWidth, el.clientWidth]);
                }
                for(const el of root.querySelectorAll(
                    '#deleteQuestion,.modal-header,.modal-footer button,.tab-btn,.modal-close,.debug-panel-close')) {
                    const r = el.getBoundingClientRect();
                    if(!r.width) continue;
                    const hit = document.elementFromPoint(r.x+r.width/2, r.y+r.height/2);
                    if(r.top < 0 || r.bottom > innerHeight || r.left < 0 || r.right > innerWidth ||
                       !el.contains(hit)) issues.push(['clipped',el.className,r.top,r.bottom]);
                }
                return issues;
            }""")
            if failures:
                errors.append((width, height, label, failures))

        for panel in ('extract', 'rename'):
            page.evaluate('panel => switchWorkflowPanel(panel)', panel)
            check(panel)
        page.evaluate('openSettingsModal()')
        for idx in range(5):
            page.locator('.tab-btn').nth(idx).click()
            check('tab ' + str(idx))
            if idx == 1:
                page.locator('#passwordsTextarea').fill('sample\n' * 500)
                check('long dictionary')
                assert page.locator('#passwordsTextarea').evaluate(
                    'el => el.clientHeight >= 60 && el.scrollHeight > el.clientHeight')
                if width == 822:
                    print('822x596 password panel', page.locator('#pwd-tab .modal-body').evaluate(
                        'el => [el.clientHeight, el.scrollHeight, el.querySelector("textarea").clientHeight]'))
                    if os.getenv('LAYOUT_SCREENSHOT'):
                        page.screenshot(path=os.environ['LAYOUT_SCREENSHOT'])
        page.evaluate('closeSettingsModal()')
        page.evaluate("""showCompletionModal({successFiles:['x'],successList:['abc'.repeat(80)].concat(
                      Array(100).fill('sample')), failList:['failed'], autoDeleteSuccess:false})""")
        check('completion')
        page.evaluate('resetCompletionState()')
        page.evaluate('showLogs()')
        check('log snapshot')
        page.evaluate('closeLogs()')
        page.evaluate('document.getElementById("debugMode").checked = true; toggleDebugMode()')
        check('debug')
        page.evaluate('closeDebugPanel()')

    deletion_results = {
        '1': ('deleted.zip', {'status': 'deleted'}),
        '2': ('kept.zip', {'status': 'skipped', 'message': '校验未通过'}),
        '3': ('denied.zip', {'status': 'failed', 'message': '权限不足'}),
        '4': ('unknown.zip', None),
    }
    statuses = {}
    for task_id, (name, deletion) in deletion_results.items():
        statuses[task_id] = {'status': 'success', 'file': f'/vol1/{name}', 'extract_dir': '/vol1/output'}
        if deletion is not None:
            statuses[task_id]['auto_delete'] = deletion
    page.route('**/api/status', lambda route: route.fulfill(json=statuses))
    page.evaluate("""async statuses => {
        currentTask = {
            task_count: Object.keys(statuses).length,
            tasks: statuses,
            options: {auto_delete_success: true}
        };
        await monitorProgress();
    }""", statuses)
    summary = page.locator('#completionModal.active #completionSummary')
    summary.wait_for()
    for message in ('deleted.zip：已自动删除', 'kept.zip：已跳过自动删除（校验未通过）',
                    'denied.zip：自动删除失败（权限不足）', 'unknown.zip：无法确认删除结果'):
        assert message in summary.inner_text(), summary.inner_text()
    assert page.locator('#deleteQuestion').is_hidden()
    browser.close()
    assert not errors, errors
    print('PASS', len(sizes), 'viewport sizes')
