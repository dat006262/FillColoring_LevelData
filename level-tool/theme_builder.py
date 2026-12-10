"""Automated Theme Builder for TabLibrary: Prompts -> 5-Step Artwork -> .bytes + Thumbnail -> Library & ServerData PUSH."""
from __future__ import annotations

import json
import re
import secrets
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any

from catalog import (
    PRICE_TYPE_NAMES,
    SUPPORTED_LANGUAGES,
    CatalogStore,
    gzip_bytes,
    sanitize_picture_id,
)
from core import Store, WorkflowError, atomic_json, now
from level_creator import DEFAULT_LEVELS_DIR_NAME, LevelCreatorSettings, generate_level_bytes

STEP_PROGRESS = {
    'origin': (0.10, 'Bước 1/6 — AI Studio tạo tranh gốc'),
    'source': (0.30, 'Bước 2/6 — Canva chuyển nét đen'),
    'patch': (0.50, 'Bước 3/6 — Gemini vá kín nét hở'),
    'color': (0.72, 'Bước 4/6 — AI Studio tô màu'),
    'transparent': (0.86, 'Bước 5/6 — Xóa nền line trong suốt'),
    'resources': (0.94, 'Bước 6/6 — Sinh .bytes, Thumbnail & nạp Library'),
    'done': (1.00, 'Hoàn tất'),
}


def slugify_theme_tag(raw: str) -> str:
    text = str(raw or '').strip()
    text = text.replace('đ', 'd').replace('Đ', 'D')
    normalized = unicodedata.normalize('NFKD', text)
    ascii_text = normalized.encode('ascii', 'ignore').decode('ascii')
    cleaned = re.sub(r'[^A-Za-z0-9_-]+', '_', ascii_text).strip('_-').lower()
    return cleaned[:64]


def resolve_theme_info(raw_theme: str, catalog_state: dict[str, Any]) -> dict[str, Any]:
    raw_clean = str(raw_theme or '').strip()
    if not raw_clean:
        raise WorkflowError('Hãy nhập tên chủ đề (Tag) cho Tab Library.')

    lib_pics = catalog_state.get('library') or []
    tag_trans = catalog_state.get('tagTranslations') or []

    existing_tags: dict[str, str] = {}
    tag_counts: dict[str, int] = {}
    for p in lib_pics:
        for t in (p.get('tags') or []):
            ts = str(t or '').strip()
            if ts:
                existing_tags.setdefault(ts.lower(), ts)
                tag_counts[ts.lower()] = tag_counts.get(ts.lower(), 0) + 1
    for t_obj in tag_trans:
        ts = str((t_obj or {}).get('tag') or '').strip()
        if ts:
            existing_tags.setdefault(ts.lower(), ts)

    slug = slugify_theme_tag(raw_clean)
    if not slug:
        raise WorkflowError('Tên chủ đề không hợp lệ. Hãy dùng chữ cái hoặc số (ví dụ: ocean, festival, ẩm thực).')

    matched_key = None
    if raw_clean.lower() in existing_tags:
        matched_key = raw_clean.lower()
    elif slug.lower() in existing_tags:
        matched_key = slug.lower()

    if matched_key is not None:
        canonical_tag = existing_tags[matched_key]
        return {
            'tag': canonical_tag,
            'slug': slugify_theme_tag(canonical_tag) or slug,
            'isExisting': True,
            'existingCount': tag_counts.get(matched_key, 0),
        }

    return {
        'tag': slug,
        'slug': slug,
        'isExisting': False,
        'existingCount': 0,
    }


DEFAULT_PROMPT_TEMPLATE = ('Tôi muốn tạo {count} prompt để tạo {count} bức tranh khác nhau chủ đề {theme}. '
                           'Tranh square aspect ratio 1024x1024. cel shading, clean vector lines, bright colors.')


def parse_theme_prompts(text: str, count: int) -> list[str]:
    raw = text.strip()
    if raw.startswith('```'):
        lines = raw.splitlines()
        if lines[-1].strip() == '```':
            raw = '\n'.join(lines[1:-1])
    try:
        prompts = json.loads(raw)
    except (ValueError, TypeError):
        raise WorkflowError('Gemini chưa trả danh sách JSON hợp lệ. Xem phản hồi trong tab Gemini và thử lại.') from None
    if not isinstance(prompts, list) or len(prompts) != count:
        raise WorkflowError(f'Gemini phải trả đúng {count} prompt. Chưa bắt đầu tạo level.')
    if any(not isinstance(p, str) or not p.strip() or len(p) > 6000 for p in prompts):
        raise WorkflowError('Danh sách có prompt trống, không phải chữ hoặc dài quá 6000 ký tự.')
    prompts = [p.strip() for p in prompts]
    if len({' '.join(p.casefold().split()) for p in prompts}) != count:
        raise WorkflowError('Gemini trả prompt trùng nhau. Chưa bắt đầu tạo level.')
    return prompts


def _default_draft() -> dict[str, Any]:
    return {
        'theme': '',
        'displayEn': '',
        'displayVn': '',
        'count': 5,
        'promptTemplate': DEFAULT_PROMPT_TEMPLATE,
        'prompts': ['', '', '', '', ''],
        'priceType': 0,
        'price': 0,
        'lineThreshold': 70,
        'colorMergeThreshold': 1.1,
        'mergeSingletonColors': True,
        'singletonMergeThreshold': 2.5,
        'maxRetries': 2,
    }


def _idle_job() -> dict[str, Any]:
    return {
        'status': 'idle',  # idle | running | done | partial | error | cancelled
        'phase': '',       # generating | rebuilding | packaging | done
        'themeRaw': '',
        'tag': '',
        'isExistingTheme': False,
        'existingCountBefore': 0,
        'displayEn': '',
        'displayVn': '',
        'priceType': 0,
        'price': 0,
        'lineThreshold': 70,
        'colorMergeThreshold': 1.1,
        'mergeSingletonColors': True,
        'singletonMergeThreshold': 2.5,
        'maxRetries': 2,
        'total': 0,
        'doneCount': 0,
        'errorCount': 0,
        'currentIndex': 0,
        'progress': 0.0,
        'message': '',
        'readyToDeploy': False,
        'pushResult': None,
        'startedAt': None,
        'finishedAt': None,
        'items': [],
    }


class ThemeBatchManager:
    """Orchestrates end-to-end Library Theme creation: AI 5-step pipeline -> .bytes + thumb -> Catalog + ServerData PUSH."""

    def __init__(
        self,
        data_root: Path | str,
        *,
        store: Store,
        catalog_store: CatalogStore,
        level_creator: Any = None,
        retry_delay: float = 3.0,
        poll_interval: float = 0.25,
    ):
        self.data_root = Path(data_root).resolve()
        self.data_root.mkdir(parents=True, exist_ok=True)
        self.state_path = self.data_root / 'theme_builder_state.json'
        self.levels_dir = self.data_root / DEFAULT_LEVELS_DIR_NAME
        self.levels_dir.mkdir(parents=True, exist_ok=True)
        self.store = store
        self.catalog_store = catalog_store
        self.level_creator = level_creator
        self.retry_delay = retry_delay
        self.poll_interval = poll_interval
        self.lock = threading.RLock()
        self.cancel_requested = False

        self.draft: dict[str, Any] = _default_draft()
        self.job: dict[str, Any] = _idle_job()
        self._load_disk_state()

    def _load_disk_state(self) -> None:
        if not self.state_path.is_file():
            return
        try:
            loaded = json.loads(self.state_path.read_text(encoding='utf-8'))
            if isinstance(loaded, dict):
                if isinstance(loaded.get('draft'), dict):
                    self.draft.update(loaded['draft'])
                if isinstance(loaded.get('job'), dict):
                    self.job.update(loaded['job'])
                    if self.job.get('status') == 'running':
                        self.job['status'] = 'cancelled'
                        self.job['message'] = 'Tiến trình trước đó bị gián đoạn khi khởi động lại server. Bạn có thể bấm "Chạy lại tranh chưa xong" để tiếp tục.'
                        for it in self.job.get('items', []):
                            if isinstance(it, dict) and it.get('status') in ('running', 'pending'):
                                it['status'] = 'cancelled'
                                it['message'] = 'Tạm dừng do server khởi động lại.'
        except (OSError, ValueError):
            pass

    def _persist(self) -> None:
        atomic_json(self.state_path, {'draft': self.draft, 'job': self.job})

    def _existing_themes_summary(self, cat_state: dict[str, Any]) -> list[dict[str, Any]]:
        counts: dict[str, int] = {}
        canonical: dict[str, str] = {}
        vn_map: dict[str, str] = {}
        en_map: dict[str, str] = {}

        for t_obj in (cat_state.get('tagTranslations') or []):
            t = str((t_obj or {}).get('tag') or '').strip()
            if not t:
                continue
            key = t.lower()
            canonical.setdefault(key, t)
            counts.setdefault(key, 0)
            for tr in (t_obj.get('translations') or []):
                lang = str(tr.get('lang') or '').strip()
                txt = str(tr.get('text') or '').strip()
                if lang == 'VN' and txt:
                    vn_map[key] = txt
                elif lang == 'EN' and txt:
                    en_map[key] = txt

        for p in (cat_state.get('library') or []):
            for t in (p.get('tags') or []):
                ts = str(t or '').strip()
                if ts:
                    key = ts.lower()
                    canonical.setdefault(key, ts)
                    counts[key] = counts.get(key, 0) + 1

        out = []
        for key in sorted(canonical.keys()):
            out.append({
                'tag': canonical[key],
                'count': counts.get(key, 0),
                'en': en_map.get(key, ''),
                'vn': vn_map.get(key, ''),
            })
        return out

    def state(self) -> dict[str, Any]:
        cat_state = self.catalog_store.state()
        st_settings = self.store.settings()
        browser_st = self.store.browser.status()
        with self.lock:
            return {
                'draft': dict(self.draft),
                'job': json.loads(json.dumps(self.job)),
                'existingThemes': self._existing_themes_summary(cat_state),
                'aiMode': st_settings.get('mode', 'browser'),
                'aiReady': bool(browser_st['connected']) if st_settings.get('mode', 'browser') == 'browser' else bool(st_settings.get('has_key')),
                'browserConnected': bool(browser_st['connected']),
                'catalogSummary': cat_state.get('summary', {}),
                'catalogSettings': cat_state.get('settings', {}),
            }

    def save_draft(self, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            d = dict(self.draft)
            if 'theme' in data:
                d['theme'] = str(data.get('theme') or '')[:80]
            if 'promptTemplate' in data:
                d['promptTemplate'] = str(data.get('promptTemplate') or '')[:12000]
            if 'displayEn' in data:
                d['displayEn'] = str(data.get('displayEn') or '')[:80]
            if 'displayVn' in data:
                d['displayVn'] = str(data.get('displayVn') or '')[:80]
            if 'count' in data:
                cnt = max(1, min(100, int(data.get('count') or 1)))
                d['count'] = cnt
            if 'prompts' in data and isinstance(data['prompts'], list):
                d['prompts'] = [str(x or '')[:6000] for x in data['prompts'][:100]]
            while len(d['prompts']) < d['count']:
                d['prompts'].append('')
            if len(d['prompts']) > d['count']:
                d['prompts'] = d['prompts'][:d['count']]
            if 'priceType' in data:
                pt = int(data.get('priceType') or 0)
                d['priceType'] = pt if pt in PRICE_TYPE_NAMES else 0
            if 'price' in data:
                d['price'] = max(0, int(data.get('price') or 0))
            if 'lineThreshold' in data:
                d['lineThreshold'] = max(0, min(255, int(data.get('lineThreshold') if data.get('lineThreshold') is not None else 70)))
            if 'colorMergeThreshold' in data and data.get('colorMergeThreshold') is not None:
                d['colorMergeThreshold'] = max(0.0, min(20.0, float(data.get('colorMergeThreshold'))))
            if 'mergeSingletonColors' in data and data.get('mergeSingletonColors') is not None:
                d['mergeSingletonColors'] = bool(data.get('mergeSingletonColors'))
            if 'singletonMergeThreshold' in data and data.get('singletonMergeThreshold') is not None:
                d['singletonMergeThreshold'] = max(0.0, min(20.0, float(data.get('singletonMergeThreshold'))))
            if 'maxRetries' in data:
                d['maxRetries'] = max(0, min(5, int(data.get('maxRetries') if data.get('maxRetries') is not None else 2)))
            self.draft = d
            self._persist()
            if self.level_creator is not None and any(k in data for k in ('lineThreshold', 'colorMergeThreshold', 'mergeSingletonColors', 'singletonMergeThreshold')):
                try:
                    self.level_creator.save_settings({
                        'lineThreshold': d['lineThreshold'],
                        'colorMergeThreshold': d['colorMergeThreshold'],
                        'mergeSingletonColors': d['mergeSingletonColors'],
                        'singletonMergeThreshold': d['singletonMergeThreshold'],
                    })
                except Exception:
                    pass
            return self.state()

    def _check_ai_ready(self) -> None:
        st_settings = self.store.settings()
        mode = st_settings.get('mode', 'browser')
        if mode == 'browser':
            if not self.store.browser.status()['connected']:
                raise WorkflowError('Chưa kết nối tiện ích Chrome. Hãy giữ tab Studio mở trong Chrome đã cài tiện ích trước khi chạy.')
        else:
            if not st_settings.get('has_key'):
                raise WorkflowError('Chưa cấu hình Gemini API key trong Cài đặt xử lý.')

    def _ensure_catalog_working_loaded(self) -> None:
        cat_st = self.catalog_store.state()
        if cat_st.get('hasWorking'):
            return
        sd = self.catalog_store.server_data_dir()
        if sd and (sd / 'catalog.json').is_file():
            self.catalog_store.pull_data(source='local')

    def _allocate_unique_names(self, tag_slug: str, idx: int) -> tuple[str, str]:
        cat_st = self.catalog_store.state()
        existing_ids = {str(p.get('id') or '').lower() for p in (cat_st.get('library') or [])}
        for e in (cat_st.get('daily') or {}).get('entries', []):
            pid = str((e.get('picture') or {}).get('id') or '').lower()
            if pid:
                existing_ids.add(pid)
        for s in (cat_st.get('explore') or {}).get('sections', []):
            for a in s.get('albums', []):
                for p in a.get('pictures', []):
                    pid = str(p.get('id') or '').lower()
                    if pid:
                        existing_ids.add(pid)

        for _ in range(50):
            short4 = f'{secrets.randbelow(10000):04d}'
            proj_name = f'{tag_slug}_level_{idx:02d}_{short4}'
            pic_id = sanitize_picture_id(proj_name, ensure_bytes_suffix=True)
            if pic_id.lower() not in existing_ids and not (self.store.output_dir / f'{proj_name}_colored_final.png').exists():
                return proj_name, pic_id
        fallback = f'{tag_slug}_level_{idx:02d}_{int(time.time() * 1000) % 1000000}'
        return fallback, sanitize_picture_id(fallback, ensure_bytes_suffix=True)

    def _ensure_tag_translation(self, tag: str, display_en: str, display_vn: str) -> None:
        cat_st = self.catalog_store.state()
        tag_trans = list(cat_st.get('tagTranslations') or [])
        en_default = display_en.strip() or tag.replace('_', ' ').replace('-', ' ').title()
        vn_default = display_vn.strip()

        existing = next((t for t in tag_trans if str(t.get('tag') or '').strip().lower() == tag.lower()), None)
        if existing is None:
            translations = []
            for lang in SUPPORTED_LANGUAGES:
                text = en_default if lang == 'EN' else (vn_default if lang == 'VN' else '')
                translations.append({'lang': lang, 'text': text})
            tag_trans.append({'tag': tag, 'translations': translations})
            self.catalog_store.save_library(cat_st['library'], tag_translations=tag_trans)
        elif display_en.strip() or display_vn.strip():
            changed = False
            trans_list = list(existing.get('translations') or [])
            for tr in trans_list:
                if tr.get('lang') == 'EN' and not str(tr.get('text') or '').strip() and display_en.strip():
                    tr['text'] = display_en.strip()
                    changed = True
                elif tr.get('lang') == 'VN' and not str(tr.get('text') or '').strip() and display_vn.strip():
                    tr['text'] = display_vn.strip()
                    changed = True
            if changed:
                existing['translations'] = trans_list
                self.catalog_store.save_library(cat_st['library'], tag_translations=tag_trans)

    def _recompute_progress_locked(self, active_item_frac: float = 0.0) -> None:
        items = self.job.get('items') or []
        total = len(items)
        if total <= 0:
            self.job['progress'] = 0.0
            return
        done_cnt = sum(1 for it in items if it.get('status') == 'done')
        err_cnt = sum(1 for it in items if it.get('status') == 'error')
        self.job['doneCount'] = done_cnt
        self.job['errorCount'] = err_cnt
        completed_units = sum(1.0 for it in items if it.get('status') in ('done', 'error', 'cancelled'))
        raw_prog = min(0.96, (completed_units + active_item_frac) / total * 0.96)
        self.job['progress'] = round(raw_prog, 4)

    def generate_prompts_and_start(self, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            if self.job.get('status') == 'running':
                raise WorkflowError('Tiến trình tạo chủ đề đang chạy.')
            if not self.store.browser.status()['connected']:
                raise WorkflowError('Hãy kết nối tiện ích Chrome trước khi lấy prompt từ Gemini.')
            if 'theme-prompts' not in self.store.browser.status().get('capabilities', []):
                raise WorkflowError('Tiện ích đang kết nối chưa hỗ trợ nhận prompt chữ. Trong đúng trình duyệt mở Gemini, vào chrome://extensions, Tải lại FillColoring Browser Bridge từ thư mục level-tool/chrome-extension, rồi tải lại Studio. Không cần gửi lại Gemini nếu đã có kết quả: dán mảng JSON vào mục Dán nhanh nhiều Prompt.')
            self.save_draft(data)
            self._check_ai_ready()
            draft = json.loads(json.dumps(self.draft))
            theme = draft['theme'].strip()
            resolve_theme_info(theme, self.catalog_store.state())
            template = draft['promptTemplate'].strip()
            if '{count}' not in template or '{theme}' not in template:
                raise WorkflowError('Prompt mẫu cần có {count} (số lượng) và {theme} (chủ đề).')
            prompt = template.replace('{count}', str(draft['count'])).replace('{theme}', theme)
            prompt += ('\n\nChỉ viết prompt, không tạo ảnh. Trả về duy nhất một mảng JSON gồm đúng '
                       f'{draft["count"]} chuỗi prompt khác nhau, không có lời dẫn hay markdown. '
                       'Mỗi chuỗi là một prompt hoàn chỉnh, tự chứa đầy đủ mô tả và phong cách yêu cầu.')
            self.cancel_requested = False
            self.job = _idle_job()
            self.job.update(status='running', phase='prompts', themeRaw=theme,
                            total=draft['count'], startedAt=now(),
                            promptRequestId=f'theme-prompts-{time.time_ns()}',
                            message='Đang mở Gemini để lấy danh sách prompt…')
            self._persist()
            request_id = self.job['promptRequestId']
        threading.Thread(target=self._generate_prompts_worker, args=(draft, prompt, request_id), daemon=True).start()
        return self.state()

    def _generate_prompts_worker(self, draft: dict[str, Any], prompt: str, request_id: str) -> None:
        try:
            def progress(message):
                with self.lock:
                    if self.cancel_requested:
                        self.store.browser.cancel(request_id)
                    self.job['message'] = message
            # progress also handles a stop arriving just before the bridge registers its request.
            text, _ = self.store.browser.generate(
                request_id, 'theme-prompts', 'theme', prompt, b'',
                'https://gemini.google.com/app', self.store.settings().get('browser_email', ''), progress)
            with self.lock:
                if self.cancel_requested:
                    raise WorkflowError('Đã dừng lấy prompt từ Gemini.')
                self.job['promptResponse'] = text
                self._persist()
                draft['prompts'] = parse_theme_prompts(text, draft['count'])
                self.save_draft(draft)
                self.job['status'] = 'idle'
                self.start_batch(draft)
        except Exception as exc:
            with self.lock:
                self.job['status'] = 'cancelled' if self.cancel_requested else 'error'
                self.job['message'] = str(exc)
                self.job['finishedAt'] = now()
                self._persist()

    def start_batch(self, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            if self.job.get('status') == 'running':
                raise WorkflowError('Tiến trình tạo chủ đề đang chạy. Hãy chờ hoàn tất hoặc bấm Dừng.')

            self.save_draft(data)
            self._check_ai_ready()
            self._ensure_catalog_working_loaded()

            cat_state = self.catalog_store.state()
            raw_theme = str(self.draft.get('theme') or '').strip()
            theme_info = resolve_theme_info(raw_theme, cat_state)
            tag = theme_info['tag']
            tag_slug = theme_info['slug']

            count = int(self.draft['count'])
            prompts = [str(p or '').strip() for p in self.draft['prompts'][:count]]
            if len(prompts) != count:
                raise WorkflowError(f'Số lượng prompt ({len(prompts)}) chưa khớp với số lượng tranh ({count}).')
            empty_indices = [str(i + 1) for i, p in enumerate(prompts) if not p]
            if empty_indices:
                raise WorkflowError(f'Hãy nhập đầy đủ prompt cho từng tranh (đang trống ở tranh #{", #".join(empty_indices[:8])}).')

            display_en = str(self.draft.get('displayEn') or '').strip()
            display_vn = str(self.draft.get('displayVn') or '').strip()
            if not display_vn and any(ord(ch) > 127 for ch in raw_theme):
                display_vn = raw_theme

            items = [
                {
                    'index': i + 1,
                    'prompt': prompts[i],
                    'status': 'pending',
                    'step': '',
                    'stepLabel': 'Chờ xử lý',
                    'message': 'Chờ đến lượt…',
                    'attempts': 0,
                    'projectId': '',
                    'projectName': '',
                    'pictureId': '',
                    'width': 0,
                    'height': 0,
                    'regionCount': 0,
                    'colorCount': 0,
                    'singletonColorCount': 0,
                    'bytesSize': 0,
                    'error': '',
                }
                for i in range(count)
            ]

            self.cancel_requested = False
            self.job = {
                'status': 'running',
                'phase': 'generating',
                'themeRaw': raw_theme,
                'tag': tag,
                'tagSlug': tag_slug,
                'isExistingTheme': theme_info['isExisting'],
                'existingCountBefore': theme_info['existingCount'],
                'displayEn': display_en,
                'displayVn': display_vn,
                'priceType': int(self.draft.get('priceType', 0) or 0),
                'price': max(0, int(self.draft.get('price', 0) or 0)),
                'lineThreshold': int(self.draft.get('lineThreshold', 70)),
                'colorMergeThreshold': float(self.draft.get('colorMergeThreshold', 1.1)),
                'mergeSingletonColors': bool(self.draft.get('mergeSingletonColors', True)),
                'singletonMergeThreshold': float(self.draft.get('singletonMergeThreshold', 2.5)),
                'maxRetries': int(self.draft.get('maxRetries', 2)),
                'total': count,
                'doneCount': 0,
                'errorCount': 0,
                'currentIndex': 1,
                'progress': 0.0,
                'message': f'Đang bắt đầu tạo {count} tranh cho chủ đề "{tag}"…',
                'readyToDeploy': False,
                'pushResult': None,
                'startedAt': now(),
                'finishedAt': None,
                'items': items,
            }
            self._persist()

        threading.Thread(target=self._run_worker, daemon=True).start()
        return self.state()

    def retry_failed(self, data: dict[str, Any] | None = None) -> dict[str, Any]:
        with self.lock:
            if self.job.get('status') == 'running':
                raise WorkflowError('Tiến trình tạo chủ đề đang chạy.')
            items = self.job.get('items') or []
            if not items:
                raise WorkflowError('Chưa có lô tranh nào để chạy lại.')

            updated_prompts = (data or {}).get('prompts')
            if isinstance(updated_prompts, list):
                for idx, p_text in enumerate(updated_prompts):
                    if idx < len(items) and items[idx].get('status') != 'done' and str(p_text or '').strip():
                        items[idx]['prompt'] = str(p_text).strip()
                        if idx < len(self.draft.get('prompts', [])):
                            self.draft['prompts'][idx] = items[idx]['prompt']

            targets = [it for it in items if it.get('status') != 'done']
            if not targets:
                raise WorkflowError('Tất cả tranh trong chủ đề này đã hoàn tất.')

            self._check_ai_ready()
            self._ensure_catalog_working_loaded()

            for it in targets:
                it['status'] = 'pending'
                it['step'] = ''
                it['stepLabel'] = 'Chờ chạy lại'
                it['message'] = 'Chờ đến lượt chạy lại…'
                it['error'] = ''

            self.cancel_requested = False
            self.job['status'] = 'running'
            self.job['phase'] = 'generating'
            self.job['readyToDeploy'] = False
            self.job['finishedAt'] = None
            self.job['message'] = f'Đang chạy lại {len(targets)} tranh chưa hoàn tất của chủ đề "{self.job.get("tag")}"…'
            self._recompute_progress_locked(0.0)
            self._persist()

        threading.Thread(target=self._run_worker, daemon=True).start()
        return self.state()

    def repackage(self) -> dict[str, Any]:
        with self.lock:
            if self.job.get('status') == 'running':
                raise WorkflowError('Hãy chờ tiến trình hiện tại hoàn tất trước khi đóng gói lại.')
            tag = str(self.job.get('tag') or '').strip()
            if tag:
                self._ensure_tag_translation(tag, str(self.job.get('displayEn') or ''), str(self.job.get('displayVn') or ''))
            push_res = self.catalog_store.push_data(push_library=True, push_daily=True, push_explore=True)
            self.job['pushResult'] = push_res
            self.job['readyToDeploy'] = True
            self.job['message'] = f'✅ Đã đóng gói & PUSH {push_res["exportedCount"]} tranh + versions.json sang ServerData/Pictures. Sẵn sàng Deploy Hosting!'
            self._persist()
            return self.state()

    def rebuild_resources(self, data: dict[str, Any] | None = None) -> dict[str, Any]:
        """Re-generate .bytes & ServerData PUSH for already-exported batch items using updated color merge settings."""
        with self.lock:
            if self.job.get('status') == 'running':
                raise WorkflowError('Tiến trình đang chạy. Hãy chờ hoàn tất trước khi tạo lại .bytes.')
            if data:
                self.save_draft(data)
            items = self.job.get('items') or []
            rebuildable = [
                it for it in items
                if it.get('projectName') and it.get('pictureId')
                and (self.store.output_dir / f'{it["projectName"]}_colored_final.png').is_file()
                and (self.store.output_dir / f'{it["projectName"]}_line_final.png').is_file()
            ]
            if not rebuildable:
                raise WorkflowError('Không tìm thấy cặp ảnh xuất (_colored_final & _line_final) nào của lô hiện tại để tạo lại .bytes.')

            self._ensure_catalog_working_loaded()
            self.cancel_requested = False
            self.job['lineThreshold'] = int(self.draft.get('lineThreshold', 70))
            self.job['colorMergeThreshold'] = float(self.draft.get('colorMergeThreshold', 1.1))
            self.job['mergeSingletonColors'] = bool(self.draft.get('mergeSingletonColors', True))
            self.job['singletonMergeThreshold'] = float(self.draft.get('singletonMergeThreshold', 2.5))
            self.job['status'] = 'running'
            self.job['phase'] = 'rebuilding'
            self.job['readyToDeploy'] = False
            self.job['progress'] = 0.05
            self.job['finishedAt'] = None
            self.job['message'] = f'♻️ Đang tạo lại .bytes cho {len(rebuildable)} tranh theo ngưỡng màu mới (ColorMerge={self.job["colorMergeThreshold"]:g})…'
            self._persist()

        threading.Thread(target=self._rebuild_worker, daemon=True).start()
        return self.state()

    def _rebuild_worker(self) -> None:
        try:
            with self.lock:
                tag = str(self.job.get('tag') or '').strip()
                display_en = str(self.job.get('displayEn') or '')
                display_vn = str(self.job.get('displayVn') or '')
                price_type = int(self.job.get('priceType', 0) or 0)
                price = max(0, int(self.job.get('price', 0) or 0))
                lc_base = {}
                if self.level_creator is not None:
                    try:
                        lc_base = dict(self.level_creator.state().get('settings') or {})
                    except Exception:
                        lc_base = {}
                lc_base.update({
                    'lineThreshold': int(self.job.get('lineThreshold', 70)),
                    'colorMergeThreshold': float(self.job.get('colorMergeThreshold', 1.1)),
                    'mergeSingletonColors': bool(self.job.get('mergeSingletonColors', True)),
                    'singletonMergeThreshold': float(self.job.get('singletonMergeThreshold', 2.5)),
                })
                lc_settings = LevelCreatorSettings.from_dict(lc_base)
                items = self.job.get('items') or []

            targets = [
                it for it in items
                if it.get('projectName') and it.get('pictureId')
                and (self.store.output_dir / f'{it["projectName"]}_colored_final.png').is_file()
                and (self.store.output_dir / f'{it["projectName"]}_line_final.png').is_file()
            ]
            total_t = max(1, len(targets))
            rebuilt = 0

            for idx, item in enumerate(targets):
                if self.cancel_requested:
                    break
                with self.lock:
                    item['status'] = 'running'
                    item['step'] = 'resources'
                    item['stepLabel'] = 'Đang tạo lại .bytes…'
                    item['message'] = f'Đang gộp màu & sinh lại {item["pictureId"]}.bytes…'
                    self.job['progress'] = round((idx / total_t) * 0.9, 4)
                    self.job['message'] = f'♻️ [{idx + 1}/{total_t}] Đang tạo lại .bytes cho {item["pictureId"]}…'
                    self._persist()

                res_meta = self._build_picture_resources(
                    project_name=item['projectName'],
                    picture_id=item['pictureId'],
                    tag=tag,
                    price_type=price_type,
                    price=price,
                    lc_settings=lc_settings,
                )
                rebuilt += 1
                with self.lock:
                    item['status'] = 'done'
                    item['step'] = 'done'
                    item['stepLabel'] = 'Đã cập nhật .bytes'
                    item['width'] = res_meta['width']
                    item['height'] = res_meta['height']
                    item['regionCount'] = res_meta['regionCount']
                    item['colorCount'] = res_meta['colorCount']
                    item['singletonColorCount'] = res_meta['singletonColorCount']
                    item['bytesSize'] = res_meta['bytesSize']
                    item['error'] = ''
                    item['message'] = (
                        f'✅ Đã cập nhật {item["pictureId"]} ({res_meta["regionCount"]} vùng · '
                        f'{res_meta["colorCount"]} màu · {res_meta["singletonColorCount"]} màu lẻ)'
                    )
                    self._persist()

            push_res = None
            if rebuilt > 0 and self.catalog_store.server_data_dir() is not None and not self.cancel_requested:
                with self.lock:
                    self.job['phase'] = 'packaging'
                    self.job['progress'] = 0.96
                    self.job['message'] = '📦 Đang PUSH .bytes mới & tăng version trong versions.json…'
                    self._persist()
                if tag:
                    self._ensure_tag_translation(tag, display_en, display_vn)
                push_res = self.catalog_store.push_data(push_library=True, push_daily=True, push_explore=True)

            with self.lock:
                done_cnt = sum(1 for it in items if it.get('status') == 'done')
                err_cnt = sum(1 for it in items if it.get('status') == 'error')
                self.job['doneCount'] = done_cnt
                self.job['errorCount'] = err_cnt
                self.job['phase'] = 'done'
                self.job['finishedAt'] = now()
                if push_res is not None:
                    self.job['pushResult'] = push_res
                    self.job['readyToDeploy'] = True
                if self.cancel_requested:
                    self.job['status'] = 'cancelled'
                    self.job['message'] = '🛑 Đã dừng tạo lại .bytes.'
                else:
                    self.job['status'] = 'done' if err_cnt == 0 else 'partial'
                    self.job['progress'] = 1.0
                    self.job['message'] = (
                        f'🎉 Đã tạo lại .bytes & PUSH xong {rebuilt} tranh chủ đề "{tag}" với Color Merge = {self.job["colorMergeThreshold"]:g}! '
                        f'Nhấn "🚀 Deploy Hosting" để cập nhật lên game.'
                    )
                self._persist()
        except Exception as exc:
            with self.lock:
                self.job['status'] = 'error'
                self.job['phase'] = 'done'
                self.job['finishedAt'] = now()
                self.job['message'] = f'❌ Lỗi tạo lại .bytes: {exc}'
                self._persist()

    def stop(self) -> dict[str, Any]:
        active_pid = ''
        with self.lock:
            self.cancel_requested = True
            if self.job.get('phase') == 'prompts':
                self.store.browser.cancel(self.job.get('promptRequestId', ''))
            for it in (self.job.get('items') or []):
                if it.get('status') == 'running' and it.get('projectId'):
                    active_pid = it['projectId']
                    break
        if active_pid:
            try:
                self.store.cancel(active_pid)
            except Exception:
                pass
        return self.state()

    def _wait_with_cancel(self, seconds: float) -> bool:
        deadline = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < deadline:
            if self.cancel_requested:
                return False
            time.sleep(min(0.1, max(0.01, deadline - time.monotonic())))
        return not self.cancel_requested

    def _build_picture_resources(
        self,
        *,
        project_name: str,
        picture_id: str,
        tag: str,
        price_type: int,
        price: int,
        lc_settings: LevelCreatorSettings,
    ) -> dict[str, Any]:
        color_file = self.store.output_dir / f'{project_name}_colored_final.png'
        line_file = self.store.output_dir / f'{project_name}_line_final.png'
        if not color_file.is_file() or not line_file.is_file():
            raise WorkflowError(f'Không tìm thấy cặp ảnh xuất {project_name}_colored_final.png / _line_final.png trong Output.')

        color_png = color_file.read_bytes()
        line_png = line_file.read_bytes()

        lc_res = generate_level_bytes(
            color_png,
            line_png,
            lc_settings,
            source_file=color_file.name,
            cancel_check=lambda: self.cancel_requested,
        )
        raw_bytes = lc_res['bytes']
        gz_bytes = gzip_bytes(raw_bytes)

        out_bytes_path = self.levels_dir / f'{picture_id}.bytes'
        out_bytes_path.write_bytes(raw_bytes)

        self.catalog_store.import_output_pair(
            key=project_name,
            pic_id=picture_id,
            name='',
            tags=[tag],
            target='library',
        )
        if price_type != 0 or price != 0:
            st = self.catalog_store.state()
            lib = st['library']
            for p in lib:
                if str(p.get('id') or '').lower() == picture_id.lower():
                    p['priceType'] = price_type
                    p['price'] = price
            self.catalog_store.save_library(lib, tag_translations=st.get('tagTranslations'))

        self.catalog_store.upload_asset(picture_id, 'regions', raw_bytes, filename=out_bytes_path.name)

        return {
            'width': lc_res['width'],
            'height': lc_res['height'],
            'regionCount': lc_res['regionCount'],
            'colorCount': lc_res['colorCount'],
            'singletonColorCount': lc_res.get('singletonColorCount', 0),
            'bytesSize': len(gz_bytes),
        }

    def _run_worker(self) -> None:
        try:
            with self.lock:
                tag = str(self.job['tag'])
                tag_slug = str(self.job.get('tagSlug') or slugify_theme_tag(tag) or 'theme')
                display_en = str(self.job.get('displayEn') or '')
                display_vn = str(self.job.get('displayVn') or '')
                price_type = int(self.job.get('priceType', 0) or 0)
                price = max(0, int(self.job.get('price', 0) or 0))
                line_threshold = int(self.job.get('lineThreshold', 70))
                color_merge_threshold = float(self.job.get('colorMergeThreshold', 1.1))
                merge_singleton_colors = bool(self.job.get('mergeSingletonColors', True))
                singleton_merge_threshold = float(self.job.get('singletonMergeThreshold', 2.5))
                max_retries = int(self.job.get('maxRetries', 2))
                total = len(self.job.get('items') or [])

            lc_base = {}
            if self.level_creator is not None:
                try:
                    lc_base = dict(self.level_creator.state().get('settings') or {})
                except Exception:
                    lc_base = {}
            lc_base.update({
                'lineThreshold': line_threshold,
                'colorMergeThreshold': color_merge_threshold,
                'mergeSingletonColors': merge_singleton_colors,
                'singletonMergeThreshold': singleton_merge_threshold,
            })
            lc_settings = LevelCreatorSettings.from_dict(lc_base)

            self._ensure_tag_translation(tag, display_en, display_vn)

            items = self.job['items']
            for idx, item in enumerate(items):
                if self.cancel_requested:
                    with self.lock:
                        if item.get('status') in ('pending', 'running'):
                            item['status'] = 'cancelled'
                            item['stepLabel'] = 'Đã hủy'
                            item['message'] = 'Đã dừng theo yêu cầu.'
                    continue

                if item.get('status') == 'done':
                    continue

                max_attempts = 1 + max(0, max_retries)
                succeeded_5_steps = False
                proj_name = ''
                pic_id = ''
                proj_id = ''
                last_err = ''

                for attempt in range(1, max_attempts + 1):
                    if self.cancel_requested:
                        break

                    proj_name, pic_id = self._allocate_unique_names(tag_slug, item['index'])
                    proj = self.store.create(proj_name, stage='origin')
                    proj_id = proj['id']

                    with self.lock:
                        item['status'] = 'running'
                        item['attempts'] = attempt
                        item['projectId'] = proj_id
                        item['projectName'] = proj_name
                        item['pictureId'] = pic_id
                        item['step'] = 'origin'
                        item['stepLabel'] = STEP_PROGRESS['origin'][1]
                        item['message'] = f'Đang khởi chạy Bước 1 → 5 (lần thử {attempt}/{max_attempts})…'
                        self.job['currentIndex'] = item['index']
                        self.job['message'] = f'[Tranh {item["index"]}/{total}] {item["stepLabel"]}…'
                        self._recompute_progress_locked(0.05)
                        self._persist()

                    try:
                        self.store.run(proj_id, 'all', prompt=item['prompt'])
                    except Exception as run_exc:
                        last_err = str(run_exc)
                        try:
                            self.store.delete(proj_id)
                        except Exception:
                            pass
                        if attempt < max_attempts and not self.cancel_requested:
                            with self.lock:
                                item['message'] = f'⚠️ Lỗi khởi chạy ({last_err}). Thử lại sau {self.retry_delay:g}s…'
                                self._persist()
                            if not self._wait_with_cancel(self.retry_delay):
                                break
                            continue
                        break

                    # Poll Store job until completion or cancellation
                    while True:
                        if self.cancel_requested:
                            try:
                                self.store.cancel(proj_id)
                            except Exception:
                                pass
                        with self.store.lock:
                            s_job = dict(self.store.jobs.get(proj_id) or {})
                        st = s_job.get('status')
                        step_key = str(s_job.get('step') or 'origin')
                        frac, step_lbl = STEP_PROGRESS.get(step_key, (0.10, 'Đang xử lý AI'))
                        step_msg = str(s_job.get('message') or '')

                        with self.lock:
                            item['step'] = step_key
                            item['stepLabel'] = step_lbl
                            item['message'] = step_msg
                            self.job['message'] = f'[Tranh {item["index"]}/{total}] [{step_lbl}] {step_msg}'
                            self._recompute_progress_locked(frac)

                        if st in ('done', 'error', 'cancelled') or not st:
                            break
                        time.sleep(self.poll_interval)

                    if self.cancel_requested:
                        break

                    if s_job.get('status') == 'done':
                        c_out = self.store.output_dir / f'{proj_name}_colored_final.png'
                        l_out = self.store.output_dir / f'{proj_name}_line_final.png'
                        if c_out.is_file() and l_out.is_file():
                            succeeded_5_steps = True
                            break
                        last_err = 'Thiếu file xuất _colored_final.png hoặc _line_final.png.'
                    else:
                        last_err = str(s_job.get('message') or 'Bước xử lý AI thất bại.')

                    if attempt < max_attempts and not self.cancel_requested:
                        try:
                            self.store.delete(proj_id)
                        except Exception:
                            pass
                        with self.lock:
                            item['message'] = f'⚠️ Lần {attempt}/{max_attempts} gặp lỗi: {last_err} — Tự động tạo lại…'
                            self.job['message'] = f'[Tranh {item["index"]}/{total}] Đang tự động thử lại lần {attempt + 1}/{max_attempts}…'
                            self._persist()
                        if not self._wait_with_cancel(self.retry_delay):
                            break

                if self.cancel_requested:
                    with self.lock:
                        item['status'] = 'cancelled'
                        item['stepLabel'] = 'Đã hủy'
                        item['message'] = 'Đã dừng theo yêu cầu của bạn.'
                        self._recompute_progress_locked(0.0)
                        self._persist()
                    continue

                if not succeeded_5_steps:
                    with self.lock:
                        item['status'] = 'error'
                        item['stepLabel'] = 'Lỗi tạo ảnh'
                        item['error'] = last_err
                        item['message'] = f'❌ {last_err}'
                        self._recompute_progress_locked(0.0)
                        self._persist()
                    continue

                # Step 6/6: Generate .bytes, color.jpg, thumbnail.jpg & attach to Working Copy Library
                with self.lock:
                    frac, step_lbl = STEP_PROGRESS['resources']
                    item['step'] = 'resources'
                    item['stepLabel'] = step_lbl
                    item['message'] = 'Đang tạo file .bytes, thumbnail 256×256 và nạp vào Library…'
                    self.job['message'] = f'[Tranh {item["index"]}/{total}] {item["message"]}'
                    self._recompute_progress_locked(frac)
                    self._persist()

                try:
                    res_meta = self._build_picture_resources(
                        project_name=proj_name,
                        picture_id=pic_id,
                        tag=tag,
                        price_type=price_type,
                        price=price,
                        lc_settings=lc_settings,
                    )
                    with self.lock:
                        item['status'] = 'done'
                        item['step'] = 'done'
                        item['stepLabel'] = 'Hoàn tất (đủ tài nguyên)'
                        item['width'] = res_meta['width']
                        item['height'] = res_meta['height']
                        item['regionCount'] = res_meta['regionCount']
                        item['colorCount'] = res_meta['colorCount']
                        item['singletonColorCount'] = res_meta['singletonColorCount']
                        item['bytesSize'] = res_meta['bytesSize']
                        item['error'] = ''
                        item['message'] = (
                            f'✅ Đã tạo {pic_id} ({res_meta["width"]}×{res_meta["height"]} · '
                            f'{res_meta["regionCount"]} vùng · {res_meta["colorCount"]} màu'
                            f' · {res_meta["singletonColorCount"]} màu lẻ)'
                        )
                        self._recompute_progress_locked(0.0)
                        self._persist()
                except Exception as build_exc:
                    err_text = str(build_exc) if isinstance(build_exc, WorkflowError) else f'Lỗi tạo tài nguyên level: {build_exc}'
                    with self.lock:
                        item['status'] = 'error'
                        item['stepLabel'] = 'Lỗi tạo .bytes'
                        item['error'] = err_text
                        item['message'] = f'❌ {err_text}'
                        self._recompute_progress_locked(0.0)
                        self._persist()

                # Brief pause before starting next picture if more remain
                has_more = any(it.get('status') == 'pending' for it in items[idx + 1:])
                if has_more and not self.cancel_requested:
                    self._wait_with_cancel(min(1.5, self.retry_delay))

            # Finalize: Auto-PUSH to ServerData/Pictures if any item completed!
            with self.lock:
                done_cnt = sum(1 for it in items if it.get('status') == 'done')
                err_cnt = sum(1 for it in items if it.get('status') == 'error')
                self.job['doneCount'] = done_cnt
                self.job['errorCount'] = err_cnt

            push_res = None
            push_err = ''
            if done_cnt > 0 and self.catalog_store.server_data_dir() is not None:
                with self.lock:
                    self.job['phase'] = 'packaging'
                    self.job['progress'] = 0.98
                    self.job['message'] = '📦 Đang đóng gói PUSH toàn bộ tài nguyên sang ServerData/Pictures (catalog.json + versions.json)…'
                    self._persist()
                try:
                    self._ensure_tag_translation(tag, display_en, display_vn)
                    push_res = self.catalog_store.push_data(push_library=True, push_daily=True, push_explore=True)
                except Exception as p_exc:
                    push_err = str(p_exc)

            with self.lock:
                self.job['phase'] = 'done'
                self.job['finishedAt'] = now()
                if push_res is not None:
                    self.job['pushResult'] = push_res
                    self.job['readyToDeploy'] = True

                if self.cancel_requested:
                    self.job['status'] = 'cancelled'
                    self.job['message'] = (
                        f'🛑 Đã dừng theo yêu cầu ({done_cnt}/{total} tranh đã xong'
                        + (', đã PUSH vào ServerData — có thể Deploy hoặc Chạy tiếp).' if push_res else ').')
                    )
                elif push_err:
                    self.job['status'] = 'partial'
                    self.job['message'] = f'⚠️ Đã tạo xong {done_cnt}/{total} tranh nhưng lỗi khi PUSH ServerData: {push_err}'
                elif err_cnt == 0 and done_cnt == total:
                    self.job['status'] = 'done'
                    self.job['progress'] = 1.0
                    self.job['message'] = (
                        f'🎉 Hoàn tất 100% ({done_cnt}/{total} tranh chủ đề "{tag}")! '
                        f'Đã tạo đủ colored_final, line_final, regions.bytes, thumbnail 256×256 và PUSH vào ServerData. '
                        f'Bạn chỉ cần nhấn nút "🚀 Deploy Hosting" bên dưới!'
                    )
                elif done_cnt > 0:
                    self.job['status'] = 'partial'
                    self.job['progress'] = 1.0
                    self.job['message'] = (
                        f'⚠️ Đã hoàn tất & PUSH {done_cnt}/{total} tranh ({err_cnt} tranh lỗi). '
                        f'Bạn có thể bấm "🔄 Chạy lại tranh lỗi" hoặc nhấn "🚀 Deploy Hosting" ngay.'
                    )
                else:
                    self.job['status'] = 'error'
                    self.job['message'] = f'❌ Không tạo được tranh nào ({err_cnt}/{total} lỗi). Hãy kiểm tra kết nối Chrome / Prompt rồi thử lại.'
                self._persist()
        except Exception as fatal_exc:
            with self.lock:
                self.job['status'] = 'error'
                self.job['phase'] = 'done'
                self.job['finishedAt'] = now()
                self.job['message'] = f'❌ Lỗi hệ thống khi chạy lô chủ đề: {fatal_exc}'
                self._persist()
