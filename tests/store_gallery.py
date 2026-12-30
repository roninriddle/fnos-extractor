"""Build the fnOS store gallery offline with Flask, Playwright, Chromium and 7z.

Run after building both signed FPKs. CHROME_BIN can point to a system browser.
Only generated fixtures are used. Review the four PNGs before submission.
"""
import io
import json
import lzma
import os
import random
import re
import struct
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SHARE = '/vol1/共享资料'
SCENES = [
    ('01-选择飞牛目录与扫描', 1888, 1062, '.version-badge'),
    ('02-批量解压设置', 1600, 900, 'button[onclick="startExtraction()"]'),
    ('03-解压与自动删除结果', 1280, 720, '#completionModal .modal-content'),
    ('04-文件夹与文件重命名预览', 1920, 1080, '#renameApply'),
]


def check_packages(version):
    icon = (ROOT / 'packaging/fnos/app/ui/images/icon_256.png').read_bytes()
    for arch in ('x86', 'arm'):
        with tarfile.open(ROOT / f'dist/fnos-extractor_{version}_{arch}.fpk') as fpk:
            assert fpk.getmember('META-INF/signature.json').size
            manifest = fpk.extractfile('manifest').read().decode()
            with tarfile.open(fileobj=io.BytesIO(fpk.extractfile('app.tgz').read())) as app:
                for text in (manifest, app.extractfile('packaging/fnos/manifest').read().decode()):
                    fields = dict(line.replace(' ', '').split('=', 1) for line in text.splitlines() if '=' in line)
                    assert (fields['version'], fields['platform']) == (version, arch)
                for name in ('app.py', 'extraction_guard.py', 'fnos_access.py', 'templates/index.html'):
                    assert app.extractfile(name).read() == (ROOT / name).read_bytes(), (arch, name)
                assert app.extractfile('static/images/fnos-extractor.png').read() == icon
    return icon


def samples(root):
    trip = root / '旅行归档'
    photos = trip / '海边相册'
    photos.mkdir(parents=True)
    rng = random.Random(2026)
    with zipfile.ZipFile(photos / '日落精选.zip', 'w') as archive:
        archive.writestr('photos.bin', rng.randbytes(4840502))
    (root.parent / 'maps.bin').write_bytes(rng.randbytes(1750113))
    subprocess.run(['7z', 'a', trip / '离线地图.7z', 'maps.bin'], cwd=root.parent,
                   check=True, stdout=subprocess.DEVNULL)
    (trip / '骑行轨迹.xz').write_bytes(lzma.compress(rng.randbytes(152470)))
    other = root / '摄影作品'
    (other / '雪山日出').mkdir(parents=True)
    (other / '拍摄清单.txt').write_text('拍摄时间、场地、镜头、曝光参数、备注。\n' * 120)
    (other / '选片记录.csv').write_text('编号,文件名,星级,备注\n' + '001,DSC_3651,5,保留\n' * 500)


def capture(browser, scene, output, relay, version):
    name, width, height, focus = scene
    page = browser.new_page(viewport=dict(width=width, height=height),
                            device_scale_factor=1920 / width, locale='zh-CN', service_workers='block')
    page.set_default_timeout(10000)
    errors = []
    page.on('pageerror', lambda exc: errors.append(str(exc)))
    page.route('**/*', relay)
    page.goto('http://gallery.test/')
    rename = name.startswith('04')
    if rename:
        page.check('input[name="scanMode"][value="all"]')
        page.uncheck('#includeSubdirs')
    page.select_option('#authorizedNasFolders', SHARE + ('/摄影作品' if rename else '/旅行归档'))
    page.click('button[onclick="scanDirectory()"]')
    page.locator('.archive-item').first.wait_for()
    page.click('button[onclick="selectAll()"]')
    if rename:
        page.check('#allFolders')
        page.select_option('#renamePosition', 'prefix')
        page.fill('#renameAddText', '2026_')
        page.wait_for_selector('#renameApply:enabled')
        assert '1 个文件夹、2 个文件 · 将修改 3 项' in page.inner_text('#renamePreviewHint')
        assert page.locator('#renameRows strong').count() == 3
    else:
        assert page.locator('.archive-item').count() == 3
        if not name.startswith('01'):
            page.check('#modeSameName')
            page.check('#autoDeleteSuccess')
        if name.startswith('03'):
            page.click('button[onclick="startExtraction()"]')
            page.wait_for_selector('#completionModal.active')
            summary = page.inner_text('#completionSummary')
            assert summary.count('已自动删除') == 2 and '已跳过自动删除' in summary, summary
    page.mouse.move(8, 8)
    page.evaluate("""async offset => {
        document.activeElement.blur();
        await document.fonts.ready;
        const top = document.querySelector('#subdirSection').getBoundingClientRect().top;
        window.scrollTo(0, offset ? top + scrollY - offset : 0);
        await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
    }""", 0 if name.startswith(('01', '03')) else 9)
    assert not page.locator('.donation-image').evaluate(
        'el => el.offsetWidth && el.getBoundingClientRect().top < innerHeight')
    assert page.inner_text('.version-badge') == 'v' + version
    visible = page.inner_text('body') + page.input_value('#scanPath')
    assert not re.search(r'/private/|/Users/|/tmp/|/home/|@|127\.0\.0\.1|192\.168\.', visible)
    box = page.locator(focus).bounding_box()
    assert box and box['x'] >= 0 and box['y'] >= 0 and box['x'] + box['width'] <= width + 1 \
        and box['y'] + box['height'] <= height + 1, (name, box)
    png = page.screenshot(animations='disabled')
    assert struct.unpack('>II', png[16:24]) == (1920, 1080) and not errors, errors
    (output / (name + '.png')).write_bytes(png)
    page.close()


def generate(tmp):
    root = tmp / '共享资料'
    samples(root)
    os.environ.update(FNOS_MOUNT_PATH=str(root), FNOS_DATA_DIR=str(tmp), FNOS_NATIVE='1',
                      FNOS_GATEWAY_SOCKET='gallery.sock', FNOS_LOG_FILE=str(tmp / 'test.log'),
                      FNOS_PASSWORD_KEY_FILE=str(tmp / 'test.key'))
    sys.path.insert(0, str(ROOT))
    import app
    icon = check_packages(app.APP_VERSION)
    # The disposable share has no external grants. All archive operations run locally.
    app._authorized_roots = lambda: ()
    client = app.app.test_client()
    headers = {'X-Trim-Userid': '1000', 'X-Trim-Isadmin': 'true', 'X-FNOS-Extractor-Request': '1'}

    def relay(route):
        req = route.request
        url = urlsplit(req.url)
        if url.hostname != 'gallery.test':
            return route.abort()
        if url.path.endswith('fnos-extractor.png'):
            return route.fulfill(content_type='image/png', body=icon)
        if url.path.endswith('trim-web-app.js'):
            return route.fulfill(content_type='text/javascript',
                                 body='export class TrimApp {parseAppAuthCallback(){}}')
        if url.path == '/api/nas-folders':
            return route.fulfill(json={'paths': [SHARE, SHARE + '/旅行归档', SHARE + '/摄影作品']})
        payload = req.post_data_json if req.method == 'POST' else None
        if payload:
            payload = json.loads(json.dumps(payload, ensure_ascii=False).replace(SHARE, str(root)))
        response = client.open(url.path, method=req.method, headers=headers, json=payload)
        if response.mimetype.startswith('image/'):
            return route.fulfill(content_type=response.content_type, body=response.get_data())
        if response.is_json:
            body = json.dumps(response.json, ensure_ascii=False)
        else:
            body = response.get_data(as_text=True)
        route.fulfill(status=response.status_code, content_type=response.content_type,
                      body=body.replace(str(root), SHARE))

    dest = ROOT / 'dist/飞牛上架材料' / f'{app.APP_VERSION}-商店截图'
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('CHROME_BIN'))
        for scene in SCENES:
            capture(browser, scene, tmp, relay, app.APP_VERSION)
        browser.close()
    dest.mkdir(parents=True, exist_ok=True)
    for name, *_ in SCENES:
        (dest / (name + '.png')).write_bytes((tmp / (name + '.png')).read_bytes())
    print('PASS', app.APP_VERSION, len(SCENES), 'screenshots', dest)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as work:
        generate(Path(work).resolve())
