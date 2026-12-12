#!/usr/bin/env python3
"""Reusable end-to-end FillColoring painting generator, .bytes packager, catalog publisher & Hosting deployer.

Pipeline per painting:
  1. Step 1 (origin): Google AI Studio text-to-image (1024x1024 colored origin, auto-rotates image models on quota)
  2. Step 2 (source): Canva line-art extraction (_line_notpatch.png)
  3. Step 3 (patch):  Gemini Web line repair + approve (_line_pathched.png)
  4. Step 4 (color):  Google AI Studio recoloring + approve (_colored_final.png)
  5. Step 5 (transparent) + export: Local alpha line extraction (_line_final.png) + export 5 PNGs to output/
  6. Step 6 (package): Compile Unity .bytes regions + 256x256 thumbnail + attach to Library/Explore + periodic PUSH
  7. Optional (--deploy): Deploy ServerData/Pictures to Firebase Hosting and verify live HTTP 200 + SHA-256/size
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

WORKSPACE_ROOT = Path(__file__).resolve().parents[4]
TOOL_DIR = WORKSPACE_ROOT / 'level-tool'
sys.path.insert(0, str(TOOL_DIR))

from catalog import find_firebase_executable, sync_versions_manifest_from_catalog  # noqa: E402
from level_creator import LevelCreatorSettings, generate_level_bytes  # noqa: E402

DEFAULT_SERVER = 'http://127.0.0.1:8765'
OUTPUT_DIR = WORKSPACE_ROOT / 'output'
LEVELS_DIR = TOOL_DIR / 'data' / 'generated_levels'
LC_SETTINGS_PATH = TOOL_DIR / 'data' / 'level_creator_settings.json'

# Protected pictures that must never be deleted when pruning Library tags (empty: animal_2_bytes is no longer used for tutorial)
PROTECTED_PICTURE_IDS: set[str] = set()

PROMPT_STYLE_SUFFIX = (
    'Square 1024x1024, clean bold closed black outlines, bright vivid flat colors, '
    'cel shading, large clear coloring regions, no text.'
)

VN_TZ = timezone(timedelta(hours=7))


def vn_now() -> str:
    return datetime.now(VN_TZ).strftime('%Y-%m-%d %H:%M:%S')


def log(msg: str) -> None:
    print(f'[{vn_now()}] {msg}', flush=True)


def safe_atomic_write(target: Path, content: str, *, non_fatal: bool = False) -> None:
    """Windows file-lock resilient atomic write (handles IDE/Defender transient locks)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + '.tmp')
    last_err: Exception | None = None
    for attempt in range(12):
        try:
            tmp.write_text(content, encoding='utf-8')
            os.replace(tmp, target)
            return
        except PermissionError as exc:
            last_err = exc
            time.sleep(0.25 * (attempt + 1))
    try:
        target.write_text(content, encoding='utf-8')
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return
    except OSError as exc:
        last_err = exc
    if not non_fatal and last_err is not None:
        raise last_err


class StudioClient:
    def __init__(self, base_url: str = DEFAULT_SERVER):
        self.base_url = base_url.rstrip('/')
        self.token = ''
        self.refresh_token()

    def refresh_token(self) -> str:
        html = urllib.request.urlopen(self.base_url + '/', timeout=15).read().decode('utf-8')
        match = re.search(r'name="app-token" content="([^"]+)"', html)
        if not match:
            raise RuntimeError('Không đọc được app-token từ FillColoring Studio.')
        self.token = match.group(1)
        return self.token

    def get(self, path: str, timeout: int = 30) -> dict[str, Any]:
        req = urllib.request.Request(self.base_url + path, method='GET')
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode('utf-8'))

    def post(self, path: str, body: dict[str, Any], retried: bool = False, timeout: int = 180) -> dict[str, Any]:
        data = json.dumps(body).encode('utf-8')
        req = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers={'Content-Type': 'application/json', 'X-App-Token': self.token},
            method='POST',
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            raw_err = exc.read().decode('utf-8', errors='replace')
            if exc.code == 403 and not retried:
                self.refresh_token()
                return self.post(path, body, retried=True, timeout=timeout)
            try:
                detail = json.loads(raw_err).get('error', raw_err)
            except Exception:
                detail = raw_err
            raise RuntimeError(f'HTTP {exc.code} {path}: {detail}') from None


def ensure_server_and_chrome(server_url: str) -> None:
    """Start Studio server and Chrome detached via WMI Win32_Process if not already running/connected."""
    server_up = False
    try:
        health = json.loads(urllib.request.urlopen(server_url.rstrip('/') + '/api/health', timeout=3).read().decode('utf-8'))
        server_up = bool(health.get('pid'))
    except Exception:
        server_up = False

    if not server_up and os.name == 'nt':
        log('FillColoring Studio server chưa chạy; đang khởi động tiến trình tách rời qua WMI...')
        py_exe = sys.executable
        ps_cmd = (
            f"$c = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{{ "
            f"CommandLine = '\"{py_exe}\" \"{TOOL_DIR / 'server.py'}\" --no-browser --port 8765'; "
            f"CurrentDirectory = '{TOOL_DIR}' }}; "
            f"$c.ProcessId | Set-Content -LiteralPath '{TOOL_DIR / 'data' / 'server.pid'}'"
        )
        subprocess.run(['powershell.exe', '-NoProfile', '-Command', ps_cmd], check=True, timeout=20)
        for _ in range(20):
            time.sleep(0.5)
            try:
                urllib.request.urlopen(server_url.rstrip('/') + '/api/health', timeout=2).read()
                server_up = True
                break
            except Exception:
                pass
    if not server_up:
        raise RuntimeError(f'Không kết nối được FillColoring Studio tại {server_url}.')

    st = json.loads(urllib.request.urlopen(server_url.rstrip('/') + '/api/state', timeout=5).read().decode('utf-8'))
    if not (st.get('browser') or {}).get('connected') and os.name == 'nt':
        log('Chrome Extension chưa kết nối; đang mở cửa sổ Chrome tới Studio...')
        ps_chrome = (
            "$procs = @(Get-Process chrome -ErrorAction SilentlyContinue); "
            "if ($procs.Count -eq 0) { "
            "$exe = @('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', "
            "'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe', "
            "\"$env:LOCALAPPDATA\\Google\\Chrome\\Application\\chrome.exe\") | "
            "Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1; "
            f"if ($exe) {{ Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{{ CommandLine = \"`\"$exe`\" --new-window {server_url}\" }} | Out-Null }} "
            "}"
        )
        subprocess.run(['powershell.exe', '-NoProfile', '-Command', ps_chrome], check=False, timeout=20)
        for _ in range(20):
            time.sleep(1.0)
            st = json.loads(urllib.request.urlopen(server_url.rstrip('/') + '/api/state', timeout=5).read().decode('utf-8'))
            if (st.get('browser') or {}).get('connected'):
                break

    if not (st.get('browser') or {}).get('connected'):
        raise RuntimeError('Tiện ích Chrome FillColoring Browser Bridge chưa kết nối. Hãy mở http://127.0.0.1:8765 trong Chrome.')


def normalize_spec(args: argparse.Namespace) -> list[dict[str, Any]]:
    if args.spec:
        spec_path = Path(args.spec).resolve()
        raw = json.loads(spec_path.read_text(encoding='utf-8'))
        if isinstance(raw, dict) and 'themes' in raw:
            themes = raw['themes']
        elif isinstance(raw, list):
            themes = raw
        else:
            raise ValueError('File --spec phải là mảng JSON các chủ đề hoặc object có khóa "themes".')
    elif args.tag and args.prompt:
        slug = args.slug or re.sub(r'[^a-z0-9_]+', '_', args.tag.strip().lower()).strip('_') or 'level'
        prompts = []
        for p in args.prompt:
            p_clean = p.strip()
            if args.append_style and '1024' not in p_clean:
                p_clean = p_clean.rstrip('.') + '. ' + PROMPT_STYLE_SUFFIX
            prompts.append(p_clean)
        themes = [{'tag': args.tag.strip(), 'slug': slug, 'prompts': prompts}]
    else:
        raise ValueError('Cần truyền --spec <file.json> hoặc cặp --tag <tag> --prompt "<mô tả>".')

    cleaned: list[dict[str, Any]] = []
    for item in themes:
        tag = str(item['tag']).strip()
        slug = str(item.get('slug') or re.sub(r'[^a-z0-9_]+', '_', tag.lower()).strip('_') or 'level')
        prompts = [str(p).strip() for p in item.get('prompts') or [] if str(p).strip()]
        if not tag or not prompts:
            raise ValueError(f'Chủ đề không hợp lệ (thiếu tag hoặc prompts): {item}')
        cleaned.append({'tag': tag, 'slug': slug, 'prompts': prompts})
    return cleaned


def resolve_canonical_tags(client: StudioClient, themes: list[dict[str, Any]]) -> dict[str, str]:
    """Match requested tags against catalog tagTranslations case-insensitively to prevent tag-case drift (e.g. 'Food')."""
    cat_state = client.get('/api/catalog/state')
    known_tags = [str(t.get('tag') or '') for t in (cat_state.get('tagTranslations') or []) if t.get('tag')]
    lower_map = {t.lower(): t for t in known_tags}
    warnings: dict[str, str] = {}
    for theme in themes:
        req_tag = theme['tag']
        canonical = lower_map.get(req_tag.lower())
        if canonical and canonical != req_tag:
            warnings[req_tag] = canonical
            theme['tag'] = canonical
    return warnings


def prune_library_tags(
    client: StudioClient,
    tags_to_remove: list[str],
    *,
    allow_delete_protected: bool = False,
) -> dict[str, Any]:
    """Remove existing Library items matching given tags while ALWAYS preserving tutorial pictures (animal_2_bytes)."""
    cat_state = client.get('/api/catalog/state')
    target_lower = {t.strip().lower() for t in tags_to_remove if t.strip()}
    kept = []
    removed_by_tag: dict[str, int] = {}
    protected_kept: list[str] = []

    for pic in cat_state.get('library') or []:
        pid = str(pic.get('id') or '')
        ptags = [str(t) for t in (pic.get('tags') or [])]
        hit_tags = [t for t in ptags if t.lower() in target_lower]
        if hit_tags:
            if not allow_delete_protected and pid.lower() in {x.lower() for x in PROTECTED_PICTURE_IDS}:
                kept.append(pic)
                protected_kept.append(pid)
                continue
            for ht in hit_tags:
                removed_by_tag[ht] = removed_by_tag.get(ht, 0) + 1
        else:
            kept.append(pic)

    client.post('/api/catalog/library/save', {
        'pictures': kept,
        'tagTranslations': cat_state.get('tagTranslations'),
    })
    push_res = client.post('/api/catalog/push', {'library': True, 'daily': True, 'explore': True})
    return {
        'removedByTag': removed_by_tag,
        'removedTotal': sum(removed_by_tag.values()),
        'protectedPreserved': protected_kept,
        'remainingLibraryCount': len(kept),
        'catalogRevision': push_res.get('catalogRevision'),
    }


def allocate_pic_id(client: StudioClient, slug: str, idx: int) -> str:
    cat_state = client.get('/api/catalog/state')
    existing = {str(p.get('id') or '').lower() for p in (cat_state.get('library') or [])}
    for _ in range(80):
        suffix = f'{secrets.randbelow(10000):04d}'
        cand = f'{slug}_level_{idx:02d}_{suffix}_bytes'
        if cand.lower() not in existing and not (LEVELS_DIR / f'{cand}.bytes').exists():
            return cand
    raise RuntimeError(f'Không cấp phát được picture_id duy nhất cho {slug} #{idx}')


def load_or_init_state(state_path: Path, themes: list[dict[str, Any]]) -> dict[str, Any]:
    if state_path.is_file():
        st = json.loads(state_path.read_text(encoding='utf-8'))
        st['total_paintings'] = sum(len(t['prompts']) for t in themes)
        return st
    return {
        'started_at': vn_now(),
        'updated_at': vn_now(),
        'status': 'running',
        'stop_reason': '',
        'total_paintings': sum(len(t['prompts']) for t in themes),
        'completed_count': 0,
        'aistudio_calls_succeeded': 0,
        'aistudio_error_attempts': 0,
        'aistudio_retries_triggered': 0,
        'completed': {},
        'model_switches': [],
        'aistudio_errors': [],
        'other_errors': [],
        'in_progress': {},
    }


def save_state_and_report(
    state: dict[str, Any],
    themes: list[dict[str, Any]],
    state_path: Path,
    report_path: Path | None,
) -> None:
    state['updated_at'] = vn_now()
    safe_atomic_write(state_path, json.dumps(state, ensure_ascii=False, indent=2))
    if not report_path:
        return

    lines = [
        f'# Nhật ký tạo tranh tự động ({state["completed_count"]}/{state["total_paintings"]} tranh)',
        '',
        f'- **Bắt đầu:** `{state["started_at"]}`',
        f'- **Cập nhật gần nhất:** `{state["updated_at"]}`',
        f'- **Trạng thái:** **`{state["status"]}`**' + (f' — {state["stop_reason"]}' if state.get('stop_reason') else ''),
        f'- **Tiến độ tranh hoàn tất:** **{state["completed_count"]} / {state["total_paintings"]}**',
        f'- **Lượt AI Studio thành công:** **{state["aistudio_calls_succeeded"]}**',
        f'- **Số lần tự động đổi Model AI Studio khi hết Quota:** **{len(state.get("model_switches") or [])}**',
        f'- **Tổng số lần AI Studio báo lỗi đã ghi nhận:** **{state["aistudio_error_attempts"]}** (retry: **{state["aistudio_retries_triggered"]}**)',
        '',
        '## Tiến độ theo từng chủ đề',
        '',
        '| # | Tag | Hoàn tất | Danh sách Picture ID |',
        '| --- | --- | --- | --- |',
    ]
    for idx, theme in enumerate(themes, 1):
        tag = theme['tag']
        done_ids = [
            state['completed'][f'{tag}:{i}']['pictureId']
            for i in range(1, len(theme['prompts']) + 1)
            if f'{tag}:{i}' in state['completed']
        ]
        preview = ', '.join(f'`{x}`' for x in done_ids) if done_ids else '—'
        lines.append(f'| {idx} | `{tag}` | **{len(done_ids)}/{len(theme["prompts"])}** | {preview} |')

    if state.get('model_switches'):
        lines.extend([
            '',
            '## Lịch sử tự động đổi Model AI Studio khi hết Quota',
            '',
            '| Thời gian | Chủ đề | Tranh | Bước | Từ Model | Sang Model | Lý do |',
            '| --- | --- | --- | --- | --- | --- | --- |',
        ])
        for sw in state['model_switches']:
            rc = str(sw.get('reason') or '').replace('\r', ' ').replace('\n', ' / ').replace('|', '\\|')
            lines.append(
                f'| `{sw["time"]}` | `{sw["tag"]}` | `{sw["project_name"]}` (#{sw["global_index"]}) | '
                f'`{sw["stage"]}` | `{sw["from_model"]}` | **`{sw["to_model"]}`** | {rc} |'
            )

    lines.extend(['', '## Nhật ký lỗi AI Studio (nếu có)', ''])
    if not state.get('aistudio_errors'):
        lines.append('_Chưa ghi nhận lỗi AI Studio nào._')
    else:
        lines.append('| Thời gian | Chủ đề | Tranh | Bước | Lần thử | Thời lượng | Nguyên nhân |')
        lines.append('| --- | --- | --- | --- | --- | --- | --- |')
        for err in state['aistudio_errors']:
            rc = str(err['reason']).replace('\r', ' ').replace('\n', ' / ').replace('|', '\\|')
            lines.append(
                f'| `{err["time"]}` | `{err["tag"]}` | `{err["project_name"]}` (#{err["global_index"]}) | '
                f'`{err["stage"]}` | {err["attempt_num"]} | `{err["duration_s"]}s` | {rc} |'
            )

    if state.get('other_errors'):
        lines.extend([
            '',
            '## Nhật ký lỗi tạm thời ở bước Canva / Gemini Patch',
            '',
            '| Thời gian | Chủ đề | Tranh | Bước | Lần thử | Nguyên nhân |',
            '| --- | --- | --- | --- | --- | --- |',
        ])
        for err in state['other_errors']:
            rc = str(err['reason']).replace('\r', ' ').replace('\n', ' / ').replace('|', '\\|')
            lines.append(
                f'| `{err["time"]}` | `{err["tag"]}` | `{err["project_name"]}` | `{err["stage"]}` | {err["attempt_num"]} | {rc} |'
            )

    safe_atomic_write(report_path, '\n'.join(lines) + '\n', non_fatal=True)


class AiStudioStopError(Exception):
    pass


class OtherStageStopError(Exception):
    pass


def run_aistudio_stage(
    client: StudioClient,
    state: dict[str, Any],
    themes: list[dict[str, Any]],
    state_path: Path,
    report_path: Path | None,
    *,
    pid: str,
    project_name: str,
    tag: str,
    global_index: int,
    action: str,
    stage_label: str,
    max_retries: int = 2,
    screenshot_dir: Path | None = None,
    prompt: str | None = None,
) -> None:
    max_attempts = max(1, max_retries + 1)
    stage_errors: list[dict[str, Any]] = []

    while True:
        body: dict[str, Any] = {'id': pid, 'action': action}
        if prompt:
            body['prompt'] = prompt
        client.post('/api/run', body)
        seen_attempts = 0
        last_msg = ''
        call_t0 = time.monotonic()

        while True:
            time.sleep(1.5)
            st = client.get('/api/state')
            job = (st.get('jobs') or {}).get(pid) or {}
            j_status = job.get('status')
            j_msg = str(job.get('message') or '')
            norm_msg = re.sub(r'\(\d+s\)', '(Ns)', j_msg)
            if norm_msg != last_msg:
                log(f'[{tag} #{global_index} {stage_label}] {j_status} | {j_msg}')
                last_msg = norm_msg

            attempts_list = job.get('aistudio_attempts') or []
            while seen_attempts < len(attempts_list):
                att = attempts_list[seen_attempts]
                seen_attempts += 1
                if att.get('status') == 'error':
                    if att.get('switched_to_model'):
                        sw_rec = {
                            'time': vn_now(),
                            'tag': tag,
                            'global_index': global_index,
                            'project_id': pid,
                            'project_name': project_name,
                            'stage': stage_label,
                            'from_model': att.get('model') or 'unknown',
                            'to_model': att['switched_to_model'],
                            'reason': str(att.get('error') or 'Quota exceeded'),
                        }
                        state.setdefault('model_switches', []).append(sw_rec)
                        stage_errors.clear()
                        save_state_and_report(state, themes, state_path, report_path)
                        log(f'🔀 ĐỔI MODEL DO HẾT QUOTA: {sw_rec["from_model"]} -> {sw_rec["to_model"]}')
                        continue

                    scan_file = ''
                    if screenshot_dir is not None:
                        try:
                            snap = client.get('/api/browser/last-screenshot')
                            if snap.get('screenshot'):
                                screenshot_dir.mkdir(parents=True, exist_ok=True)
                                sp = screenshot_dir / f'error_{project_name}_{action}_att{len(stage_errors)+1}.png'
                                sp.write_bytes(base64.b64decode(snap['screenshot']))
                                scan_file = str(sp)
                        except Exception:
                            pass

                    err_rec = {
                        'time': vn_now(),
                        'tag': tag,
                        'global_index': global_index,
                        'project_id': pid,
                        'project_name': project_name,
                        'stage': stage_label,
                        'attempt_num': f'{len(stage_errors) + 1}/{max_attempts}',
                        'duration_s': att.get('duration_seconds', round(time.monotonic() - call_t0, 2)),
                        'reason': str(att.get('error') or j_msg or 'AI Studio lỗi không rõ nguyên nhân'),
                        'screenshot': scan_file,
                    }
                    stage_errors.append(err_rec)
                    state['aistudio_error_attempts'] += 1
                    state['aistudio_errors'].append(err_rec)
                    save_state_and_report(state, themes, state_path, report_path)
                    log(f'⚠️ AI STUDIO LỖI [{tag} #{global_index} {stage_label}] ({err_rec["attempt_num"]}): {err_rec["reason"]}')

                    if len(stage_errors) >= max_attempts and j_status == 'running':
                        try:
                            client.post('/api/cancel', {'id': pid})
                        except Exception:
                            pass
                        raise AiStudioStopError(
                            f'AI Studio lỗi cả {max_attempts} lần ở tranh {project_name} ({tag}, {stage_label}). '
                            f'Nguyên nhân cuối: {err_rec["reason"]}'
                        )
                    if j_status == 'running':
                        state['aistudio_retries_triggered'] += 1
                        save_state_and_report(state, themes, state_path, report_path)

            if j_status != 'running':
                break

        if j_status == 'done':
            state['aistudio_calls_succeeded'] += 1
            save_state_and_report(state, themes, state_path, report_path)
            return

        if seen_attempts == 0:
            err_rec = {
                'time': vn_now(),
                'tag': tag,
                'global_index': global_index,
                'project_id': pid,
                'project_name': project_name,
                'stage': stage_label,
                'attempt_num': f'{len(stage_errors) + 1}/{max_attempts}',
                'duration_s': round(time.monotonic() - call_t0, 2),
                'reason': j_msg or 'AI Studio thất bại trước khi nhận phản hồi',
            }
            stage_errors.append(err_rec)
            state['aistudio_error_attempts'] += 1
            state['aistudio_errors'].append(err_rec)
            save_state_and_report(state, themes, state_path, report_path)
            log(f'⚠️ AI STUDIO LỖI [{tag} #{global_index} {stage_label}] ({err_rec["attempt_num"]}): {err_rec["reason"]}')

        if len(stage_errors) >= max_attempts:
            raise AiStudioStopError(
                f'AI Studio lỗi cả {max_attempts} lần ở tranh {project_name} ({tag}, {stage_label}): '
                + ' || '.join(f'{e["attempt_num"]}: {e["reason"]}' for e in stage_errors)
            )

        retry_idx = len(stage_errors)
        last_reason = stage_errors[-1]['reason']
        wait_s = 60 if re.search(r'unavailable|overloaded|rate limit|quota|503|kết nối', last_reason, re.I) else 20
        state['aistudio_retries_triggered'] += 1
        save_state_and_report(state, themes, state_path, report_path)
        log(f'🔄 Thử lại AI Studio lần {retry_idx}/{max_retries} sau {wait_s}s cho {project_name} ({stage_label})...')
        time.sleep(wait_s)


def run_other_stage(
    client: StudioClient,
    state: dict[str, Any],
    themes: list[dict[str, Any]],
    state_path: Path,
    report_path: Path | None,
    *,
    pid: str,
    project_name: str,
    tag: str,
    global_index: int,
    action: str,
    stage_label: str,
) -> None:
    errors: list[str] = []
    for attempt_num in range(1, 4):
        client.post('/api/run', {'id': pid, 'action': action})
        last_msg = ''
        zero_turn_since: float | None = None
        while True:
            time.sleep(1.5)
            st = client.get('/api/state')
            job = (st.get('jobs') or {}).get(pid) or {}
            j_status = job.get('status')
            j_msg = str(job.get('message') or '')
            norm_msg = re.sub(r'\(\d+s\)', '(Ns)', j_msg)
            if norm_msg != last_msg:
                log(f'[{tag} #{global_index} {stage_label}] {j_status} | {j_msg}')
                last_msg = norm_msg

            if action == 'patch' and '0 vùng trả lời, 0 ảnh đã tải' in j_msg:
                if zero_turn_since is None:
                    zero_turn_since = time.monotonic()
                elif time.monotonic() - zero_turn_since > 75:
                    log(f'⚠️ Gemini Patch đứng ở (0 vùng trả lời) quá 75s; hủy để thử lại tab mới...')
                    try:
                        client.post('/api/cancel', {'id': pid})
                    except Exception:
                        pass
                    time.sleep(2)
                    j_status = 'error'
                    j_msg = 'Gemini Patch không nhận phản hồi sau 75s (watchdog)'
                    break
            else:
                zero_turn_since = None

            if j_status != 'running':
                break

        if j_status == 'done':
            return

        err_msg = j_msg or f'Lỗi bước {stage_label}'
        errors.append(err_msg)
        state.setdefault('other_errors', []).append({
            'time': vn_now(),
            'tag': tag,
            'project_name': project_name,
            'stage': stage_label,
            'attempt_num': f'{attempt_num}/3',
            'reason': err_msg,
        })
        save_state_and_report(state, themes, state_path, report_path)
        log(f'⚠️ Lỗi bước {stage_label} (Lần {attempt_num}/3): {err_msg}')
        if attempt_num < 3:
            time.sleep(15)

    raise OtherStageStopError(f'Bước {stage_label} thất bại sau 2 lần thử lại ở {project_name} ({tag}): {errors[-1]}')


def deploy_and_verify_hosting(client: StudioClient, sample_ids: list[str]) -> dict[str, Any]:
    push_res = client.post('/api/catalog/push', {'library': True, 'daily': True, 'explore': True})
    if push_res.get('skipped'):
        raise RuntimeError(f"PUSH có mục bị bỏ qua: {push_res['skipped']}")

    cat_state = client.get('/api/catalog/state')
    fc_root = cat_state['settings']['fillcoloring_root']
    project_id = cat_state['settings'].get('firebase_project') or 'coloruniverse-baa07'
    base_url = (cat_state['settings'].get('base_url') or 'https://coloruniverse-baa07.web.app/').rstrip('/')
    sync_versions_manifest_from_catalog(Path(push_res['serverDataDir']))

    firebase_exe, node_dir = find_firebase_executable()
    log(f'🚀 Đang deploy ServerData/Pictures ({push_res["exportedCount"]} tranh, rev={push_res["catalogRevision"]}) lên Firebase Hosting ({project_id})...')
    env = os.environ.copy()
    extra_paths = [p for p in (node_dir, os.path.join(os.environ.get('ProgramFiles', ''), 'nodejs')) if p and os.path.isdir(p)]
    for p in reversed(extra_paths):
        if p not in env.get('PATH', ''):
            env['PATH'] = p + os.pathsep + env.get('PATH', '')

    cmd = ['cmd.exe', '/c', firebase_exe, 'deploy', '--only', 'hosting', '--project', project_id] if os.name == 'nt' else [
        firebase_exe, 'deploy', '--only', 'hosting', '--project', project_id
    ]
    proc = subprocess.run(cmd, cwd=fc_root, env=env, text=True, encoding='utf-8', errors='replace')
    if proc.returncode != 0:
        raise RuntimeError(f'Firebase deploy thất bại với mã thoát {proc.returncode}.')

    ts = int(time.time())
    ver = json.loads(urllib.request.urlopen(f'{base_url}/versions.json?t={ts}', timeout=20).read().decode('utf-8'))
    cat = json.loads(urllib.request.urlopen(f'{base_url}/catalog.json?t={ts}', timeout=20).read().decode('utf-8'))
    if ver.get('catalogRevision') != push_res['catalogRevision']:
        raise RuntimeError(f"Revision trên CDN ({ver.get('catalogRevision')}) chưa khớp với bản vừa push ({push_res['catalogRevision']}).")

    by_id = {p['id']: p for p in cat.get('pictures', [])}
    verified_ids = []
    for sid in sample_ids[:5]:
        if sid not in by_id:
            continue
        entry = by_id[sid]
        for kind in ('regions', 'color', 'thumbnail'):
            info = entry[kind]
            raw = urllib.request.urlopen(f"{base_url}/{info['path']}?t={ts}", timeout=20).read()
            sha = hashlib.sha256(raw).hexdigest()
            if len(raw) != info['size'] or sha != info['sha256']:
                raise RuntimeError(f'File CDN không khớp kích thước/SHA256: {info["path"]}')
        verified_ids.append(sid)

    log(f'✅ Xác minh live thành công trên {base_url} (rev={ver.get("catalogRevision")}, verified={verified_ids})')
    return {
        'baseUrl': base_url,
        'catalogRevision': ver.get('catalogRevision'),
        'totalPictures': len(cat.get('pictures', [])),
        'verifiedSampleIds': verified_ids,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description='Tạo tranh tô màu tự động 5 bước, đóng gói .bytes, gắn Library/Explore và deploy Firebase Hosting.')
    parser.add_argument('--server', default=DEFAULT_SERVER, help='Địa chỉ FillColoring Studio (mặc định http://127.0.0.1:8765)')
    parser.add_argument('--spec', default='', help='Đường dẫn file JSON khai báo danh sách chủ đề & prompts')
    parser.add_argument('--tag', default='', help='Tên tag chủ đề khi chạy nhanh từ dòng lệnh (kết hợp --prompt)')
    parser.add_argument('--slug', default='', help='Tiền tố tên file/ID tranh (mặc định tự suy từ --tag)')
    parser.add_argument('--prompt', action='append', default=[], help='Prompt tạo tranh (có thể lặp lại nhiều lần)')
    parser.add_argument('--append-style', action='store_true', default=True, help='Tự nối chuẩn style 1024x1024 flat cel-shading nếu prompt chưa ghi kích thước')
    parser.add_argument('--state', default='', help='File JSON lưu checkpoint tiến trình để chạy tiếp khi gián đoạn')
    parser.add_argument('--report', default='', help='File Markdown xuất báo cáo tiến độ và lịch sử đổi model/lỗi AI Studio')
    parser.add_argument('--screenshot-dir', default='', help='Thư mục lưu ảnh chụp tab khi AI Studio báo lỗi')
    parser.add_argument('--target', choices=('library', 'explore'), default='library', help='Đích gắn tranh trong Catalog (mặc định: library)')
    parser.add_argument('--section-index', type=int, default=0, help='Chỉ số section khi --target=explore')
    parser.add_argument('--album-index', type=int, default=0, help='Chỉ số album khi --target=explore')
    parser.add_argument('--prune-tags', default='', help='Danh sách tag cần xóa khỏi Library trước khi tạo mới (phân tách dấu phẩy; luôn bảo vệ animal_2_bytes)')
    parser.add_argument('--allow-delete-protected', action='store_true', help='Cho phép xóa cả tranh tutorial bảo vệ (KHÔNG KHUYẾN NGHỊ)')
    parser.add_argument('--account-email', default='', help='Cập nhật email tài khoản Google trên Studio trước khi chạy')
    parser.add_argument('--account-index', type=int, default=-1, help='Chỉ số phiên Chrome /u/<N>/ cho AI Studio & Gemini Web (ví dụ: 4)')
    parser.add_argument('--strict-aistudio', action='store_true', default=True, help='Tắt fallback sang Gemini Web trong lúc chạy để giám sát trực tiếp AI Studio')
    parser.add_argument('--allow-gemini-fallback', dest='strict_aistudio', action='store_false', help='Cho phép tự rơi sang Gemini Web nếu mọi model AI Studio đều lỗi')
    parser.add_argument('--max-retries', type=int, default=2, help='Số lần thử lại tối đa khi AI Studio lỗi ngoài quota (mặc định: 2)')
    parser.add_argument('--push-every', type=int, default=5, help='Số tranh hoàn tất mỗi lần checkpoint PUSH sang ServerData (mặc định: 5)')
    parser.add_argument('--deploy', action='store_true', help='Tự động deploy lên Firebase Hosting và kiểm tra live sau khi tạo xong')
    parser.add_argument('--ensure-server', action='store_true', default=True, help='Tự khởi động Studio server & Chrome nếu chưa mở')
    parser.add_argument('--dry-run', action='store_true', help='Chỉ kiểm tra kết nối, chuẩn hóa tag/prompts và kiểm tra bảo vệ animal_2_bytes, không tạo tranh')
    args = parser.parse_args()

    themes = normalize_spec(args)
    if args.ensure_server:
        ensure_server_and_chrome(args.server)

    client = StudioClient(args.server)
    tag_fixes = resolve_canonical_tags(client, themes)
    for old_t, new_t in tag_fixes.items():
        log(f'ℹ️ Chuẩn hóa tên tag theo tagTranslations: "{old_t}" -> "{new_t}"')

    st_now = client.get('/api/state')
    cat_now = client.get('/api/catalog/state')
    lib_ids = {str(p.get('id') or '') for p in (cat_now.get('library') or [])}
    missing_protected = [p for p in PROTECTED_PICTURE_IDS if p not in lib_ids]

    if args.dry_run:
        print(json.dumps({
            'ok': True,
            'dryRun': True,
            'browser': st_now.get('browser'),
            'activeAccount': (st_now.get('settings') or {}).get('browser_email'),
            'activeAiStudioModel': (st_now.get('settings') or {}).get('aistudio_model'),
            'autoSwitchModelOnQuota': (st_now.get('settings') or {}).get('aistudio_auto_switch_model', True),
            'currentLibraryCount': (cat_now.get('summary') or {}).get('libraryCount'),
            'protectedTutorialPresent': len(missing_protected) == 0,
            'missingProtectedIds': missing_protected,
            'themesCount': len(themes),
            'totalPaintingsPlanned': sum(len(t['prompts']) for t in themes),
            'themesPreview': [{'tag': t['tag'], 'slug': t['slug'], 'count': len(t['prompts'])} for t in themes],
        }, ensure_ascii=False, indent=2))
        return 0

    settings_patch: dict[str, Any] = {'aistudio_auto_switch_model': True}
    if args.account_email:
        settings_patch['browser_email'] = args.account_email.strip().lower()
    if args.account_index >= 0:
        u = args.account_index
        settings_patch['aistudio_origin_url'] = f'https://aistudio.google.com/u/{u}/prompts/new_chat'
        settings_patch['aistudio_url'] = f'https://aistudio.google.com/u/{u}/prompts/new_chat'
        settings_patch['browser_url'] = f'https://gemini.google.com/u/{u}/app'
    if args.strict_aistudio:
        settings_patch['aistudio_fallback_gemini'] = False
    client.post('/api/settings', settings_patch)

    if args.prune_tags:
        prune_list = [t.strip() for t in args.prune_tags.split(',') if t.strip()]
        prune_res = prune_library_tags(client, prune_list, allow_delete_protected=args.allow_delete_protected)
        log(f'🧹 Đã dọn Library cho tags={prune_list}: {json.dumps(prune_res, ensure_ascii=False)}')

    state_path = Path(args.state).resolve() if args.state else (TOOL_DIR / 'data' / 'last_batch_state.json')
    report_path = Path(args.report).resolve() if args.report else None
    screenshot_dir = Path(args.screenshot_dir).resolve() if args.screenshot_dir else None

    lc_cfg = json.loads(LC_SETTINGS_PATH.read_text(encoding='utf-8')) if LC_SETTINGS_PATH.is_file() else {}
    lc_settings = LevelCreatorSettings.from_dict(lc_cfg)
    LEVELS_DIR.mkdir(parents=True, exist_ok=True)

    state = load_or_init_state(state_path, themes)
    state['status'] = 'running'
    state['stop_reason'] = ''
    save_state_and_report(state, themes, state_path, report_path)

    unpushed_count = 0
    exit_code = 0
    newly_created_ids: list[str] = []

    try:
        global_idx = 0
        for theme in themes:
            tag = theme['tag']
            slug = theme['slug']
            prompts = theme['prompts']
            for idx, prompt in enumerate(prompts, 1):
                global_idx += 1
                item_key = f'{tag}:{idx}'
                if item_key in state['completed']:
                    continue

                project_name = f'{slug}_batch_{idx:02d}'
                partial = (state.get('in_progress') or {}).get(item_key)
                if partial and partial.get('projectId'):
                    pid = partial['projectId']
                    done_stages = set(partial.get('done_stages') or [])
                    log(f'=== [{global_idx}/{state["total_paintings"]}] TIẾP TỤC {project_name} (id={pid}, xong={sorted(done_stages)}) ===')
                else:
                    log(f'=== [{global_idx}/{state["total_paintings"]}] BẮT ĐẦU {project_name} (tag={tag}) ===')
                    created = client.post('/api/create', {'name': project_name})
                    pid = created['id']
                    done_stages = set()
                    state.setdefault('in_progress', {})[item_key] = {'projectId': pid, 'done_stages': []}
                    save_state_and_report(state, themes, state_path, report_path)

                def mark_stage_done(st_name: str) -> None:
                    done_stages.add(st_name)
                    state.setdefault('in_progress', {})[item_key] = {'projectId': pid, 'done_stages': sorted(done_stages)}
                    save_state_and_report(state, themes, state_path, report_path)

                if 'origin' not in done_stages:
                    run_aistudio_stage(
                        client, state, themes, state_path, report_path,
                        pid=pid, project_name=project_name, tag=tag, global_index=global_idx,
                        action='origin', stage_label='origin (Bước 1 AI Studio)',
                        max_retries=args.max_retries, screenshot_dir=screenshot_dir, prompt=prompt,
                    )
                    mark_stage_done('origin')

                if 'source' not in done_stages:
                    run_other_stage(
                        client, state, themes, state_path, report_path,
                        pid=pid, project_name=project_name, tag=tag, global_index=global_idx,
                        action='canva-line', stage_label='source (Bước 2 Canva)',
                    )
                    mark_stage_done('source')

                if 'patch' not in done_stages:
                    run_other_stage(
                        client, state, themes, state_path, report_path,
                        pid=pid, project_name=project_name, tag=tag, global_index=global_idx,
                        action='patch', stage_label='patch (Bước 3 Gemini)',
                    )
                    client.post('/api/approve', {'id': pid, 'stage': 'patch'})
                    mark_stage_done('patch')

                if 'color' not in done_stages:
                    run_aistudio_stage(
                        client, state, themes, state_path, report_path,
                        pid=pid, project_name=project_name, tag=tag, global_index=global_idx,
                        action='color-aistudio', stage_label='color (Bước 4 AI Studio)',
                        max_retries=args.max_retries, screenshot_dir=screenshot_dir,
                    )
                    client.post('/api/approve', {'id': pid, 'stage': 'color'})
                    mark_stage_done('color')

                if 'transparent' not in done_stages:
                    run_other_stage(
                        client, state, themes, state_path, report_path,
                        pid=pid, project_name=project_name, tag=tag, global_index=global_idx,
                        action='transparent', stage_label='transparent (Bước 5 Xóa nền)',
                    )
                    client.post('/api/export', {'id': pid})
                    mark_stage_done('transparent')

                state.get('in_progress', {}).pop(item_key, None)

                color_file = OUTPUT_DIR / f'{project_name}_colored_final.png'
                line_file = OUTPUT_DIR / f'{project_name}_line_final.png'
                pic_id = allocate_pic_id(client, slug, idx)
                lc_res = generate_level_bytes(
                    color_file.read_bytes(),
                    line_file.read_bytes(),
                    lc_settings,
                    source_file=color_file.name,
                )
                raw_bytes = lc_res['bytes']
                out_bytes = LEVELS_DIR / f'{pic_id}.bytes'
                out_bytes.write_bytes(raw_bytes)

                client.post('/api/catalog/import-output', {
                    'key': project_name,
                    'pic_id': pic_id,
                    'name': '',
                    'tags': [tag],
                    'target': args.target,
                    'section_index': args.section_index,
                    'album_index': args.album_index,
                })
                up_res = client.post('/api/catalog/upload-asset', {
                    'pic_id': pic_id,
                    'kind': 'regions',
                    'data': base64.b64encode(raw_bytes).decode('ascii'),
                    'filename': out_bytes.name,
                })

                newly_created_ids.append(pic_id)
                state['completed'][item_key] = {
                    'tag': tag,
                    'index': idx,
                    'global_index': global_idx,
                    'projectId': pid,
                    'projectName': project_name,
                    'pictureId': pic_id,
                    'regionCount': lc_res['regionCount'],
                    'colorCount': lc_res['colorCount'],
                    'singletonColorCount': lc_res['singletonColorCount'],
                    'gzBytes': up_res['size'],
                    'completed_at': vn_now(),
                }
                state['completed_count'] = len(state['completed'])
                save_state_and_report(state, themes, state_path, report_path)
                unpushed_count += 1
                log(
                    f'✅ HOÀN TẤT [{state["completed_count"]}/{state["total_paintings"]}] {pic_id} '
                    f'({lc_res["regionCount"]} vùng · {lc_res["colorCount"]} màu · {lc_res["singletonColorCount"]} màu lẻ)'
                )

                if unpushed_count >= max(1, args.push_every) or idx == len(prompts):
                    push_res = client.post('/api/catalog/push', {'library': True, 'daily': True, 'explore': True})
                    unpushed_count = 0
                    log(f'📦 Checkpoint PUSH ServerData: exported={push_res["exportedCount"]} rev={push_res["catalogRevision"]}')

        state['status'] = 'done'
        state['stop_reason'] = f'Hoàn tất đủ {state["completed_count"]}/{state["total_paintings"]} tranh.'
        save_state_and_report(state, themes, state_path, report_path)
        log(f'🎉 ĐÃ HOÀN TẤT TOÀN BỘ {state["completed_count"]}/{state["total_paintings"]} TRANH!')

        if args.deploy:
            sample_ids = newly_created_ids[-3:] if newly_created_ids else [
                v['pictureId'] for v in list(state['completed'].values())[-3:]
            ]
            deploy_and_verify_hosting(client, sample_ids)

    except AiStudioStopError as stop_exc:
        exit_code = 2
        state['status'] = 'stopped_aistudio_error'
        state['stop_reason'] = str(stop_exc)
        save_state_and_report(state, themes, state_path, report_path)
        log(f'🛑 DỪNG DO LỖI AI STUDIO SAU {args.max_retries} LẦN THỬ LẠI: {stop_exc}')
    except OtherStageStopError as other_exc:
        exit_code = 3
        state['status'] = 'stopped_other_error'
        state['stop_reason'] = str(other_exc)
        save_state_and_report(state, themes, state_path, report_path)
        log(f'🛑 DỪNG DO LỖI BƯỚC PHỤ TRỢ: {other_exc}')
    except Exception as unexpected:
        exit_code = 4
        state['status'] = 'stopped_exception'
        state['stop_reason'] = f'{type(unexpected).__name__}: {unexpected}'
        save_state_and_report(state, themes, state_path, report_path)
        log(f'🛑 LỖI HỆ THỐNG: {type(unexpected).__name__}: {unexpected}')
    finally:
        if unpushed_count > 0:
            try:
                push_res = client.post('/api/catalog/push', {'library': True, 'daily': True, 'explore': True})
                log(f'📦 Flush PUSH ServerData trước khi thoát: exported={push_res["exportedCount"]}')
            except Exception as push_err:
                log(f'⚠️ Không flush PUSH được khi thoát: {push_err}')
        if args.strict_aistudio:
            try:
                client.post('/api/settings', {'aistudio_fallback_gemini': True})
                log('Đã khôi phục aistudio_fallback_gemini=True.')
            except Exception:
                pass
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
