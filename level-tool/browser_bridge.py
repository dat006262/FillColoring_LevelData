from pathlib import Path
"""One-use leases between the local workflow and the Chrome content-script worker.

No Google credentials or internal Gemini HTTP endpoints are used here.
"""
import base64
import copy
import secrets
import threading
import time
import re
from urllib.parse import urlparse


class BrowserError(Exception):
    pass


def origin_url(value):
    """Validate the independently configured step-1 URL without replacing its chat."""
    checked = gemini_url(value)
    if urlparse(checked).netloc != 'aistudio.google.com':
        raise BrowserError('Bước 1 cần URL Google AI Studio.')
    return checked



def gemini_url(value):
    import re
    url = urlparse(value.strip())
    if url.scheme != 'https':
        raise BrowserError('URL phải bắt đầu bằng https://')
    if url.netloc == 'gemini.google.com':
        if not re.fullmatch(r'/(?:u/\d+/)?app/?', url.path):
            raise BrowserError('Dùng URL Gemini dạng https://gemini.google.com/u/2/app hoặc https://gemini.google.com/app.')
        return 'https://gemini.google.com' + url.path.rstrip('/')
    elif url.netloc == 'aistudio.google.com':
        if not url.path or url.path == '/':
            raise BrowserError('Dùng URL AI Studio dạng https://aistudio.google.com/prompts/... hoặc https://aistudio.google.com/u/2/prompts/...')
        return value.strip()
    elif url.netloc in ('www.canva.com', 'canva.com'):
        if '/design/' not in url.path:
            raise BrowserError('Dùng URL thiết kế Canva dạng https://www.canva.com/design/.../edit')
        return value.strip()
    else:
        raise BrowserError('Dùng URL Gemini (https://gemini.google.com/app), AI Studio (https://aistudio.google.com/prompts/...) hoặc Canva (https://www.canva.com/design/...)')


class BrowserBridge:
    # Allow several 30-second extension alarms while Studio is inactive.
    CONNECTION_TIMEOUT = 90

    def __init__(self, timeout=900):
        self.lock = threading.RLock()
        self.timeout = timeout
        self.last_seen = 0
        self.agent = None
        self.capabilities = []
        self.requests = {}
        self.capture_wanted = False
        self.capture_event = threading.Event()
        self.last_screenshot = None
        self.preferred_model = ''
        self.exhausted_models = []

    def set_aistudio_model_context(self, model='', exhausted_models=None):
        with self.lock:
            self.preferred_model = str(model or '').strip()[:120]
            self.exhausted_models = [str(m).strip()[:120] for m in (exhausted_models or []) if str(m).strip()][:20]

    def consume_capture_flag(self):
        with self.lock:
            if self.capture_wanted:
                self.capture_wanted = False
                return True
            return False

    def save_screenshot(self, agent, screenshot_b64, page_url=None, title=None, error=None):
        if not isinstance(agent, str) or len(agent) < 10 or len(agent) > 100:
            raise BrowserError('Mã kết nối Chrome không hợp lệ.')
        try:
            raw = base64.b64decode(str(screenshot_b64 or ''), validate=True)
        except (ValueError, TypeError):
            raise BrowserError('Ảnh chụp màn hình không hợp lệ.') from None
        if not raw or len(raw) > 18 * 1024 * 1024:
            raise BrowserError('Ảnh chụp màn hình trống hoặc vượt 18 MB.')
        with self.lock:
            self.last_seen = time.monotonic()
            self.last_screenshot = {
                'bytes': raw,
                'page_url': str(page_url or '')[:1000],
                'title': str(title or '')[:300],
                'error': str(error or '')[:1000],
                'captured_at': time.time(),
            }
            self.capture_event.set()
        return {'ok': True, 'size': len(raw)}

    def request_live_capture(self, wait_seconds=12):
        with self.lock:
            if not self.status()['connected']:
                raise BrowserError('Chrome chưa kết nối với Studio.')
            if 'screen-scan-v1' not in self.capabilities:
                raise BrowserError('Tiện ích Chrome đang ở bản cũ (chưa Reload bản 1.2.28 hỗ trợ screen-scan-v1).')
            self.capture_event.clear()
            self.capture_wanted = True
        if not self.capture_event.wait(max(1, min(30, float(wait_seconds)))):
            with self.lock:
                self.capture_wanted = False
            raise BrowserError('Hết thời gian chờ Chrome gửi ảnh chụp tab hiện tại.')
        with self.lock:
            if not self.last_screenshot:
                raise BrowserError('Không nhận được dữ liệu ảnh chụp từ Chrome.')
            return dict(self.last_screenshot)

    def status(self):
        with self.lock:
            return {'connected': self.agent is not None and time.monotonic() - self.last_seen < self.CONNECTION_TIMEOUT,
                    'pending': sum(not r['event'].is_set() for r in self.requests.values()),
                    'capabilities': list(self.capabilities)}

    def poll(self, agent, capabilities=None):
        if not isinstance(agent, str) or len(agent) < 10 or len(agent) > 100:
            raise BrowserError('Mã kết nối Chrome không hợp lệ.')
        with self.lock:
            if self.agent and self.agent != agent and self.status()['connected']:
                raise BrowserError('Một phiên Chrome khác đang kết nối. Đóng trang Studio ở phiên đó trước.')
            self.agent = agent
            self.capabilities = [c for c in (capabilities or []) if isinstance(c, str)] if isinstance(capabilities, list) else []
            self.last_seen = time.monotonic()
            # A claimed operation is never reissued: do not submit duplicate prompts
            # after extension/service-worker reload or a lost response.
            if any(r['claimed'] and not r['event'].is_set() for r in self.requests.values()):
                return None
            for request in self.requests.values():
                if not request['event'].is_set() and not request['claimed']:
                    request['claimed'] = True
                    request['agent'] = agent
                    return copy.deepcopy(request['payload'])
            return None

    def report(self, task_id, lease, agent, message=None, image=None, error=None, page_url=None, text=None, screenshot=None, active_model=None):
        with self.lock:
            request = self.requests.get(task_id)
            if not request or request['payload']['lease'] != lease or request['agent'] != agent:
                raise BrowserError('Tác vụ trình duyệt không còn hợp lệ.')
            if isinstance(active_model, str) and active_model.strip():
                request['active_model'] = active_model.strip()[:120]
            if screenshot:
                try:
                    self.save_screenshot(agent, screenshot, page_url=page_url, error=error)
                except BrowserError:
                    pass
            if request['event'].is_set():
                return {'accepted': False, 'cancelled': True}
            self.last_seen = time.monotonic()
            if page_url:
                parsed = urlparse(page_url)
                if parsed.scheme != 'https' or parsed.netloc not in ('gemini.google.com', 'aistudio.google.com', 'www.canva.com', 'canva.com'):
                    raise BrowserError('Kết quả không đến từ Gemini, Google AI Studio hoặc Canva.')
                request['page_url'] = page_url[:1000]
            if text is not None:
                if request['payload']['stage'] != 'theme-prompts' or not isinstance(text, str) or not text.strip() or len(text) > 650000:
                    raise BrowserError('Danh sách prompt từ trình duyệt không hợp lệ.')
                request['result'] = text
                request['event'].set()
            elif image is not None:
                if request['payload']['stage'] == 'theme-prompts':
                    raise BrowserError('Cần danh sách prompt dạng chữ, không phải ảnh.')
                try:
                    raw = base64.b64decode(image, validate=True)
                except (ValueError, TypeError):
                    raise BrowserError('Ảnh từ trình duyệt không hợp lệ.') from None
                if not raw or len(raw) > 18 * 1024 * 1024:
                    raise BrowserError('Ảnh từ trình duyệt trống hoặc vượt 18 MB.')
                request['result'] = raw
                request['event'].set()
            elif error:
                request['error'] = str(error)[:1000]
                request['event'].set()
            if message:
                request['message'] = str(message)[:500]
            reply = {'accepted': True, 'cancelled': False}
            if self.consume_capture_flag():
                reply['capture_now'] = True
            return reply

    def payload(self, task_id, lease, agent):
        with self.lock:
            request = self.requests.get(task_id)
            if (not request or request['event'].is_set() or request['payload']['lease'] != lease
                    or request['agent'] != agent):
                raise BrowserError('Tác vụ đã kết thúc hoặc không thuộc phiên Chrome này.')
            self.last_seen = time.monotonic()
            return copy.deepcopy(request['payload'])

    def cancel(self, project_id):
        with self.lock:
            found = False
            for request in self.requests.values():
                if request['payload']['project_id'] == project_id and not request['event'].is_set():
                    request['error'] = 'Đã hủy chờ trình duyệt. Nếu prompt đã gửi, AI có thể vẫn xử lý trong tab riêng.'
                    request['event'].set()
                    found = True
            return found

    def generate(self, project_id, stage, name, prompt, png, url, email, progress):
        if stage == 'origin':
            png = b''
            checked = gemini_url(url)
            if urlparse(checked).netloc not in ('aistudio.google.com', 'gemini.google.com'):
                raise BrowserError('Bước 1 cần URL Google AI Studio hoặc Gemini.')
            url = checked
        with self.lock:
            task_id = secrets.token_hex(12)
            checked_url = gemini_url(url)
            is_aistudio = urlparse(checked_url).netloc == 'aistudio.google.com'
            payload_model = self.preferred_model if is_aistudio else ''
            payload_exhausted = list(self.exhausted_models) if is_aistudio else []
            request = {'payload': {'id': task_id, 'lease': secrets.token_urlsafe(24),
                                  'project_id': project_id, 'stage': stage,
                                  'filename': f'{name}_{stage}_input.png', 'prompt': prompt,
                                  'image': base64.b64encode(png).decode() if png else '',
                                  'url': checked_url, 'email': email,
                                  'model': payload_model,
                                  'exhausted_models': payload_exhausted},
                       'event': threading.Event(), 'claimed': False, 'agent': None,
                       'message': 'Đang chờ Chrome nhận ảnh…', 'result': None, 'error': None,
                       'page_url': None, 'active_model': payload_model}
            self.requests[task_id] = request
        # Canva finishes within 5 minutes; AI Studio may retry once after its 12-minute image timeout.
        if 'canva.com' in url:
            wait_timeout = min(300, self.timeout)
        elif urlparse(url).netloc == 'aistudio.google.com':
            wait_timeout = self.timeout * 2
        else:
            wait_timeout = self.timeout
        deadline = time.monotonic() + wait_timeout
        connection_deadline = time.monotonic() + min(120, self.timeout)
        task_start = time.time()
        downloads_dir = Path.home() / 'Downloads'
        try:
            while not request['event'].wait(.5):
                progress(request['message'])
                if stage == 'source' and 'canva.com' in url and downloads_dir.exists():
                    try:
                        for entry in sorted(downloads_dir.glob('*.png'), key=lambda e: e.stat().st_mtime, reverse=True):
                            if entry.is_file() and entry.stat().st_mtime >= task_start - 2:
                                s1 = entry.stat().st_size
                                if s1 > 5000:
                                    time.sleep(0.3)
                                    if entry.stat().st_size == s1:
                                        raw_bytes = entry.read_bytes()
                                        try:
                                            from core import validate_artwork, read_image
                                            validate_artwork(read_image(raw_bytes), 'source')
                                            request['result'] = raw_bytes
                                            request['page_url'] = url
                                            request['event'].set()
                                            break
                                        except Exception:
                                            continue
                    except Exception:
                        pass
                if time.monotonic() >= deadline:
                    raise BrowserError(f"Hết thời gian chờ phản hồi AI ({wait_timeout / 60:g} phút). Bước { {'origin': '1 — Tạo tranh gốc', 'source': '2 — Line Canva', 'patch': '3 — Vá nét', 'color': '4 — Tô màu'}.get(stage, stage) }. Tranh: {name}. Trạng thái cuối: {request['message']}.")
                if not request['claimed']:
                    if time.monotonic() >= connection_deadline:
                        raise BrowserError('Không kết nối được Chrome sau 120 giây. Kiểm tra tiện ích và mở Chrome rồi thử lại.')
                    if not self.status()['connected']:
                        request['message'] = 'Đang chờ Chrome tự kết nối lại trước khi gửi ảnh...'
            if request['error']:
                raise BrowserError(request['error'])
            if 'canva.com' in url:
                processor = 'canva-browser'
            elif 'aistudio.google.com' in url:
                processor = 'aistudio-browser'
            else:
                processor = 'gemini-browser'
            meta = {'processor': processor, 'page_url': request['page_url'],
                    'account': email, 'api_used': False}
            if request.get('active_model'):
                meta['model'] = request['active_model']
            return request['result'], meta
        finally:
            with self.lock:
                request['event'].set()
                self.requests.pop(task_id, None)
