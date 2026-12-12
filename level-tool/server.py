from __future__ import annotations

import argparse
import hashlib
import base64
import json
import mimetypes
import os
import re
import secrets
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from core import Store, WorkflowError, GLOBAL_OUTPUT_DIR
from browser_bridge import BrowserError
from catalog import CatalogStore, APP_VERSION
from level_creator import LevelCreatorManager
from theme_builder import ThemeBatchManager
from daily_builder import DailyBatchManager

HERE = Path(__file__).resolve().parent
SERVER_REVISION = hashlib.sha256(b''.join((HERE / name).read_bytes() for name in
    ('server.py', 'core.py', 'browser_bridge.py', 'catalog.py', 'level_creator.py', 'theme_builder.py', 'daily_builder.py'))).hexdigest()


def _browse_windows_folder(initial_dir: str = '') -> str:
    if os.name != 'nt':
        return ''
    import subprocess
    safe_init = (initial_dir or '').replace("'", "''")
    script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
        f"if ('{safe_init}' -and (Test-Path -LiteralPath '{safe_init}')) {{ $d.SelectedPath = '{safe_init}' }}; "
        "$f = New-Object System.Windows.Forms.Form; $f.TopMost = $true; "
        "if ($d.ShowDialog($f) -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.SelectedPath }"
    )
    proc = subprocess.run(
        ['powershell.exe', '-NoProfile', '-STA', '-Command', script],
        capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120,
    )
    return (proc.stdout or '').strip()


def make_server(store, port=0, catalog=None, creator=None, theme_builder=None, daily_builder=None):
    token = secrets.token_urlsafe(32)
    if catalog is None:
        catalog = CatalogStore(store.root, output_dir=store.output_dir, projects_store=store)
    if creator is None:
        creator = LevelCreatorManager(store.root, output_dir=store.output_dir, catalog_store=catalog)
    if theme_builder is None:
        theme_builder = ThemeBatchManager(store.root, store=store, catalog_store=catalog, level_creator=creator)
    if daily_builder is None:
        daily_builder = DailyBatchManager(store.root, store=store, catalog_store=catalog, level_creator=creator)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, body, status=200, mime='application/json; charset=utf-8'):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' blob: data:; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def valid_host(self):
            return self.headers.get('Host') == f'127.0.0.1:{self.server.server_port}'

        def do_GET(self):
            if not self.valid_host():
                return self.send({'error': 'Host không hợp lệ.'}, 403)
            path = urllib.parse.urlparse(self.path).path
            try:
                if path == '/api/health':
                    return self.send({'app': 'FillColoring Studio', 'version': 3, 'app_version': APP_VERSION,
                                      'revision': SERVER_REVISION, 'pid': os.getpid()})
                if path == '/api/state':
                    with store.lock:
                        return self.send({'projects': store.list(), 'jobs': store.jobs, 'settings': store.settings(),
                                          'browser': store.browser.status(), 'app_version': APP_VERSION})
                if path == '/api/browser/last-screenshot':
                    with store.browser.lock:
                        snap = dict(store.browser.last_screenshot) if store.browser.last_screenshot else None
                    if not snap:
                        return self.send({'error': 'Chưa có ảnh chụp màn hình nào được ghi nhận.'}, 404)
                    return self.send({
                        'ok': True,
                        'page_url': snap['page_url'],
                        'title': snap['title'],
                        'error': snap['error'],
                        'captured_at': snap['captured_at'],
                        'screenshot': base64.b64encode(snap['bytes']).decode('ascii'),
                    })
                if path == '/api/catalog/state':
                    return self.send(catalog.state())
                if path == '/api/creator/state':
                    return self.send(creator.state())
                if path == '/api/theme/state':
                    return self.send(theme_builder.state())
                if path == '/api/daily/state':
                    return self.send(daily_builder.state())
                if path.startswith('/api/catalog/asset/'):
                    parts = path.split('/')
                    if len(parts) != 6:
                        raise WorkflowError('Đường dẫn asset không hợp lệ.')
                    return self.send(catalog.read_asset_bytes(urllib.parse.unquote(parts[4]), urllib.parse.unquote(parts[5])), mime='image/jpeg')
                if path.startswith('/api/catalog/output-preview/'):
                    fname = urllib.parse.unquote(path[len('/api/catalog/output-preview/'):])
                    return self.send(catalog.read_output_preview(fname), mime='image/png')
                if path.startswith('/asset/'):
                    parts = path.split('/')
                    if len(parts) != 4:
                        raise WorkflowError('Đường dẫn ảnh không hợp lệ.')
                    with store.lock:
                        project = store.load(parts[2])
                        records = [r for versions in project['versions'].values() for r in versions]
                        record = next((r for r in records if r['id'] == parts[3]), None)
                        if not record:
                            raise WorkflowError('Không tìm thấy ảnh.')
                        return self.send((store.directory(project['id']) / record['file']).read_bytes(), mime='image/png')
                files = {'/': 'index.html', '/app.js': 'app.js', '/catalog.js': 'catalog.js',
                         '/level_creator.js': 'level_creator.js', '/theme_builder.js': 'theme_builder.js',
                         '/daily_builder.js': 'daily_builder.js',
                         '/style.css': 'style.css', '/browser-help': 'browser-help.html'}
                if path not in files:
                    return self.send({'error': 'Không tìm thấy.'}, 404)
                file = HERE / 'web' / files[path]
                body = file.read_bytes()
                if path == '/':
                    body = body.replace(b'__APP_TOKEN__', token.encode())
                self.send(body, mime=mimetypes.guess_type(file.name)[0] + '; charset=utf-8')
            except WorkflowError as exc:
                self.send({'error': str(exc)}, 400)
            except Exception:
                self.send({'error': 'Không đọc được dữ liệu cục bộ.'}, 500)

        def do_POST(self):
            origin = self.headers.get('Origin')
            path = urllib.parse.urlparse(self.path).path
            extension_origin = bool(origin and re.fullmatch(r'chrome-extension://[a-p]{32}', origin))
            if not self.valid_host() or self.headers.get('X-App-Token') != token or (
                origin and origin != f'http://127.0.0.1:{self.server.server_port}'
                and not (extension_origin and path.startswith('/api/browser/'))):
                return self.send({'error': 'Phiên không hợp lệ. Hãy tải lại trang.'}, 403)
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if length <= 0 or length > 26 * 1024 * 1024:
                    raise WorkflowError('Dữ liệu tải lên quá lớn hoặc trống.')
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise WorkflowError('Yêu cầu không hợp lệ.')
                pid = data.get('id')
                if path == '/api/browser/poll':
                    browser_agent = self.headers.get('User-Agent', '').lower().replace('_', '').replace(' ', '')
                    if any(name in browser_agent for name in ('coccoc', 'edg/', 'opr/')):
                        raise BrowserError('Studio chỉ chạy tác vụ trong Google Chrome. Hãy mở Studio và tiện ích bằng Google Chrome.')
                    result = {'task': store.browser.poll(data.get('agent'), data.get('capabilities'))}
                    if store.browser.consume_capture_flag():
                        result['capture_now'] = True
                elif path == '/api/browser/payload':
                    result = {'task': store.browser.payload(data.get('task_id'), data.get('lease'), data.get('agent'))}
                    if store.browser.consume_capture_flag():
                        result['capture_now'] = True
                elif path == '/api/browser/report':
                    result = store.browser.report(data.get('task_id'), data.get('lease'), data.get('agent'),
                        message=data.get('message'), image=data.get('image'), error=data.get('error'),
                        page_url=data.get('page_url'), text=data.get('text'), screenshot=data.get('screenshot'),
                        active_model=data.get('active_model'))
                elif path == '/api/browser/screenshot':
                    result = store.browser.save_screenshot(
                        data.get('agent'), data.get('screenshot'),
                        page_url=data.get('page_url'), title=data.get('title'), error=data.get('error'))
                elif path == '/api/browser/capture':
                    snap = store.browser.request_live_capture(data.get('timeout', 12))
                    result = {
                        'ok': True,
                        'page_url': snap['page_url'],
                        'title': snap['title'],
                        'captured_at': snap['captured_at'],
                        'screenshot': base64.b64encode(snap['bytes']).decode('ascii'),
                    }
                elif path == '/api/cancel-browser' or path == '/api/cancel':
                    result = {'cancelled': store.cancel(pid)}
                elif path == '/api/settings':
                    result = store.save_settings(data)
                elif path == '/api/create':
                    raw = base64.b64decode(data['image'], validate=True) if data.get('image') else None
                    result = store.create(data['name'], raw, data.get('stage', 'source'))
                elif path == '/api/import':
                    result = store.import_version(pid, data['stage'], base64.b64decode(data['image'], validate=True))
                elif path == '/api/run':
                    result = store.run(pid, data['action'], data.get('prompt'))
                elif path == '/api/approve':
                    result = store.approve(pid, data['stage'])
                elif path == '/api/select':
                    result = store.select(pid, data['stage'], data['version'])
                elif path == '/api/export':
                    result = store.export(pid)
                elif path == '/api/delete':
                    result = store.delete(pid)
                elif path == '/api/cleanup':
                    result = store.cleanup(pid, data.get('mode', 'raw'))
                elif path == '/api/open-folder':
                    if data.get('output'):
                        folder = store.output_dir
                        folder.mkdir(parents=True, exist_ok=True)
                    else:
                        project = store.load(pid)
                        folder = store.directory(pid)
                        if data.get('export') and project.get('exported'):
                            folder = folder / project['exported']
                    os.startfile(str(folder))
                    result = {'ok': True}
                elif path == '/api/catalog/settings':
                    result = catalog.save_settings(data)
                elif path == '/api/catalog/pull':
                    result = catalog.pull_data(
                        pull_library=bool(data.get('library', True)),
                        pull_daily=bool(data.get('daily', True)),
                        pull_explore=bool(data.get('explore', True)),
                        source=data.get('source', 'auto'),
                    )
                elif path == '/api/catalog/push':
                    result = catalog.push_data(
                        push_library=bool(data.get('library', True)),
                        push_daily=bool(data.get('daily', True)),
                        push_explore=bool(data.get('explore', True)),
                    )
                elif path == '/api/catalog/deploy':
                    result = catalog.deploy_hosting()
                elif path == '/api/catalog/clear-working':
                    result = catalog.clear_working()
                elif path == '/api/catalog/library/save':
                    result = catalog.save_library(data.get('pictures', []), data.get('renames'), data.get('tagTranslations'))
                elif path == '/api/catalog/daily/save':
                    result = catalog.save_daily(data.get('daily', {}), data.get('renames'))
                elif path == '/api/catalog/explore/save':
                    result = catalog.save_explore(data.get('explore', {}), data.get('renames'))
                elif path == '/api/catalog/upload-asset':
                    raw_b = base64.b64decode(data['data'], validate=True) if data.get('data') else b''
                    result = catalog.upload_asset(data['pic_id'], data['kind'], raw_b, data.get('filename', ''))
                elif path == '/api/catalog/clear-asset':
                    result = catalog.clear_asset(data['pic_id'], data['kind'])
                elif path == '/api/catalog/cache-aspect':
                    result = catalog.cache_aspect(data.get('pic_id'))
                elif path == '/api/catalog/link-textures':
                    result = catalog.link_textures()
                elif path == '/api/catalog/import-output':
                    result = catalog.import_output_pair(
                        key=data.get('key'),
                        project_id=data.get('project_id'),
                        pic_id=data.get('pic_id'),
                        name=data.get('name'),
                        tags=data.get('tags'),
                        target=data.get('target', 'library'),
                        section_index=int(data.get('section_index', 0) or 0),
                        album_index=int(data.get('album_index', 0) or 0),
                    )
                elif path == '/api/catalog/open-folder':
                    kind = data.get('kind', 'serverdata')
                    if kind == 'working':
                        folder = catalog.root
                    elif kind == 'output':
                        folder = catalog.output_dir
                    else:
                        sd = catalog.server_data_dir()
                        if not sd:
                            raise WorkflowError('Chưa cấu hình thư mục FillColoring.')
                        folder = sd
                    folder.mkdir(parents=True, exist_ok=True)
                    os.startfile(str(folder))
                    result = {'ok': True}
                elif path == '/api/creator/settings':
                    result = creator.save_settings(data)
                elif path == '/api/creator/start-batch':
                    result = creator.start_batch(data)
                elif path == '/api/creator/start-single':
                    c_bytes = base64.b64decode(data['colored_data'], validate=True) if data.get('colored_data') else None
                    l_bytes = base64.b64decode(data['line_data'], validate=True) if data.get('line_data') else None
                    c_path = data.get('colored_path')
                    l_path = data.get('line_path')
                    if data.get('output_key'):
                        k = data['output_key']
                        c_path = str(creator.output_dir / f'{k}_colored_final.png')
                        l_path = str(creator.output_dir / f'{k}_line_final.png')
                    result = creator.create_single(
                        colored_bytes=c_bytes,
                        line_bytes=l_bytes,
                        colored_path=c_path,
                        line_path=l_path,
                        filename=data.get('filename', ''),
                        params=data.get('params') or data,
                    )
                elif path == '/api/creator/stop':
                    result = creator.stop()
                elif path == '/api/creator/browse-folder':
                    selected_dir = _browse_windows_folder(data.get('initial', ''))
                    if selected_dir and data.get('target') in ('batchInputFolder', 'outputFolder'):
                        result = {'path': selected_dir, 'state': creator.save_settings({data['target']: selected_dir})}
                    else:
                        result = {'path': selected_dir}
                elif path == '/api/creator/attach-catalog':
                    bytes_path = Path(data['bytes_path'])
                    if not bytes_path.is_file():
                        raise WorkflowError('Không tìm thấy file .bytes để gắn vào Catalog.')
                    result = catalog.upload_asset(data['pic_id'], 'regions', bytes_path.read_bytes(), filename=bytes_path.name)
                elif path == '/api/creator/open-folder':
                    kind = data.get('kind', 'output')
                    st = creator.state()['settings']
                    folder = Path(st['batchInputFolder'] if kind == 'input' else st['outputFolder'])
                    folder.mkdir(parents=True, exist_ok=True)
                    os.startfile(str(folder))
                    result = {'ok': True}
                elif path == '/api/theme/draft':
                    result = theme_builder.save_draft(data)
                elif path == '/api/theme/start':
                    result = theme_builder.start_batch(data)
                elif path == '/api/theme/generate-prompts':
                    result = theme_builder.generate_prompts_and_start(data)
                elif path == '/api/theme/retry-failed':
                    result = theme_builder.retry_failed(data)
                elif path == '/api/theme/repackage':
                    result = theme_builder.repackage()
                elif path == '/api/theme/rebuild-resources':
                    result = theme_builder.rebuild_resources(data)
                elif path == '/api/theme/stop':
                    result = theme_builder.stop()
                elif path == '/api/daily/draft':
                    result = daily_builder.save_draft(data)
                elif path == '/api/daily/start':
                    result = daily_builder.start_batch(data)
                elif path == '/api/daily/generate-prompts':
                    result = daily_builder.generate_prompts_and_start(data)
                elif path == '/api/daily/retry-failed':
                    result = daily_builder.retry_failed(data)
                elif path == '/api/daily/repackage':
                    result = daily_builder.repackage()
                elif path == '/api/daily/rebuild-resources':
                    result = daily_builder.rebuild_resources(data)
                elif path == '/api/daily/stop':
                    result = daily_builder.stop()
                elif path == '/api/daily/assign-day':
                    result = daily_builder.assign_day(data)
                elif path == '/api/daily/remove-day':
                    result = daily_builder.remove_day(data)
                else:
                    return self.send({'error': 'Không tìm thấy.'}, 404)
                self.send(result)
            except (WorkflowError, BrowserError) as exc:
                self.send({'error': str(exc)}, 400)
            except (ValueError, KeyError, TypeError):
                self.send({'error': 'Dữ liệu yêu cầu không hợp lệ.'}, 400)
            except Exception:
                self.send({'error': 'Không thể hoàn tất thao tác. Kiểm tra quyền ghi dữ liệu.'}, 500)

    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.daemon_threads = True
    return server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--data', type=Path, default=HERE / 'data')
    parser.add_argument('--output', type=Path, default=GLOBAL_OUTPUT_DIR)
    parser.add_argument('--no-browser', action='store_true')
    args = parser.parse_args()
    store = Store(args.data, output_dir=args.output)
    server = make_server(store, args.port)
    url = f'http://127.0.0.1:{server.server_port}'
    print(f'FillColoring Studio: {url}', flush=True)
    if not args.no_browser:
        threading.Timer(.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
