from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.request

DEFAULT_SERVER = 'http://127.0.0.1:8765'
IMAGE_MODELS = [
    'gemini-nano-banana-2.1',
    'gemini-nano-banana-3',
    'gemini-3.1-flash-image',
    'gemini-3.1-flash-lite-image',
]


def get_token(server: str) -> str:
    html = urllib.request.urlopen(server + '/', timeout=15).read().decode('utf-8')
    m = re.search(r'name="app-token" content="([^"]+)"', html)
    if not m:
        raise RuntimeError('Không lấy được app-token từ FillColoring Studio.')
    return m.group(1)


def get_state(server: str) -> dict:
    return json.loads(urllib.request.urlopen(server + '/api/state', timeout=15).read().decode('utf-8'))


def post_settings(server: str, token: str, payload: dict) -> dict:
    req = urllib.request.Request(
        server + '/api/settings',
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json', 'X-App-Token': token},
        method='POST',
    )
    return json.loads(urllib.request.urlopen(req, timeout=15).read().decode('utf-8'))


def account_key(settings: dict) -> str:
    email = str(settings.get('browser_email') or '').strip().lower()
    if email:
        return email
    for field in ('aistudio_origin_url', 'aistudio_url'):
        m = re.search(r'/u/(\d+)/', str(settings.get(field) or ''))
        if m:
            return f'u/{m.group(1)}'
    return 'default'


def active_exhausted_for_account(settings: dict) -> dict[str, float]:
    raw = settings.get('aistudio_exhausted_models') or {}
    if not isinstance(raw, dict):
        return {}
    acc = account_key(settings)
    now_ts = time.time()
    out: dict[str, float] = {}
    for k, exp in raw.items():
        try:
            exp_f = float(exp)
        except (TypeError, ValueError):
            continue
        if exp_f <= now_ts:
            continue
        if k.startswith(acc + ':'):
            out[k.split(':', 1)[1]] = exp_f
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description='Quản lý và xoay vòng model ảnh Google AI Studio khi hết quota.')
    parser.add_argument('--server', default=DEFAULT_SERVER, help='URL FillColoring Studio (mặc định http://127.0.0.1:8765)')
    parser.add_argument('--status', action='store_true', help='Hiển thị trạng thái model hiện tại và các model đã hết quota')
    parser.add_argument('--next', action='store_true', help='Đánh dấu model hiện tại hết quota (2h) và chuyển sang model kế tiếp')
    parser.add_argument('--set', dest='set_model', default='', help='Chỉ định model AI Studio cụ thể')
    parser.add_argument('--reset-quota', action='store_true', help='Xóa toàn bộ trạng thái hết quota đã lưu')
    args = parser.parse_args()

    server = args.server.rstrip('/')
    state = get_state(server)
    settings = state.get('settings') or {}
    token = get_token(server)

    if args.reset_quota:
        settings = post_settings(server, token, {'aistudio_exhausted_models': {}})
        print('[OK] Đã xóa danh sách model hết quota.')

    if args.set_model:
        target = args.set_model.strip()
        settings = post_settings(server, token, {'aistudio_model': target, 'model': target})
        print(f'[OK] Đã chuyển model AI Studio sang: {target}')

    if args.next:
        acc = account_key(settings)
        cur = str(settings.get('aistudio_model') or settings.get('model') or IMAGE_MODELS[0]).strip()
        raw_ex = dict(settings.get('aistudio_exhausted_models') or {})
        raw_ex[f'{acc}:{cur}'] = round(time.time() + 7200, 1)
        exhausted = active_exhausted_for_account({**settings, 'aistudio_exhausted_models': raw_ex})
        pool = list(dict.fromkeys([*(settings.get('aistudio_image_models') or IMAGE_MODELS), *IMAGE_MODELS]))
        avail = [m for m in pool if m not in exhausted]
        if not avail:
            post_settings(server, token, {'aistudio_exhausted_models': raw_ex})
            print('[WARN] Tất cả các model ảnh trong danh sách đều đã bị đánh dấu hết quota!', file=sys.stderr)
            return 2
        nxt = avail[0]
        settings = post_settings(server, token, {
            'aistudio_exhausted_models': raw_ex,
            'aistudio_model': nxt,
            'model': nxt,
        })
        print(f'[OK] Đã chuyển từ {cur} -> {nxt} (tài khoản: {acc})')

    cur = str(settings.get('aistudio_model') or settings.get('model') or IMAGE_MODELS[0]).strip()
    acc = account_key(settings)
    exhausted = active_exhausted_for_account(settings)
    pool = list(dict.fromkeys([*(settings.get('aistudio_image_models') or IMAGE_MODELS), *IMAGE_MODELS]))
    avail = [m for m in pool if m not in exhausted]
    print(json.dumps({
        'account': acc,
        'active_model': cur,
        'auto_switch_enabled': bool(settings.get('aistudio_auto_switch_model', True)),
        'available_models': avail,
        'exhausted_models': {
            m: f'còn {max(1, int((exp - time.time()) / 60))} phút'
            for m, exp in exhausted.items()
        },
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
