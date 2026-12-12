"""Automated Daily Builder & Calendar Schedule Editor for TabDaily:
Calendar Management + Prompts -> 5-Step Artwork -> .bytes + Thumbnail -> Daily Schedule & ServerData PUSH.
"""
from __future__ import annotations

import datetime as dt
import json
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from catalog import (
    ID_PATTERN,
    CatalogStore,
    gzip_bytes,
    sanitize_picture_id,
    validate_picture_id,
)
from core import Store, WorkflowError, atomic_json, now
from level_creator import DEFAULT_LEVELS_DIR_NAME, LevelCreatorSettings, generate_level_bytes
from theme_builder import STEP_PROGRESS, parse_theme_prompts, slugify_theme_tag

MIN_CALENDAR_YEAR = 2026
MIN_CALENDAR_MONTH = 11

DEFAULT_DAILY_PROMPT_TEMPLATE = (
    'Tôi muốn tạo {count} prompt để tạo {count} bức tranh tô màu Daily khác nhau cho các ngày ({dates}){theme_clause}. '
    'Mỗi tranh có bố cục rõ nét, mảng màu lớn dễ tô, không có chữ. '
    'Tranh square aspect ratio 1024x1024. cel shading, clean vector lines, bright colors.'
)


def parse_iso_date(raw: str) -> dt.date:
    text = str(raw or '').strip()
    parts = text.split('-')
    if len(parts) != 3:
        raise WorkflowError(f'Ngày không hợp lệ "{text}" (định dạng chuẩn: YYYY-MM-DD).')
    try:
        y, m, d = int(parts[0]), int(parts[1]), int(parts[2])
        return dt.date(y, m, d)
    except ValueError:
        raise WorkflowError(f'Ngày lịch không tồn tại: "{text}".') from None


def format_iso_date(year: int, month: int, day: int) -> str:
    if year <= 0 or month <= 0 or day <= 0:
        return ''
    try:
        return dt.date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return f'{int(year):04d}-{int(month):02d}-{int(day):02d}'


def consecutive_dates(start: dt.date, count: int) -> list[str]:
    return [(start + dt.timedelta(days=i)).isoformat() for i in range(max(0, count))]


def _sort_daily_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def sort_key(e: dict[str, Any]) -> tuple[int, int, int, int]:
        y = int(e.get('year', 0) or 0)
        m = int(e.get('month', 0) or 0)
        d = int(e.get('day', 0) or 0)
        if y <= 0 and m <= 0 and d <= 0:
            return (1, 9999, 99, 99)
        return (0, y, m, d)

    return sorted(entries, key=sort_key)


def _default_draft() -> dict[str, Any]:
    today = dt.date.today()
    if (today.year, today.month) < (MIN_CALENDAR_YEAR, MIN_CALENDAR_MONTH):
        today = dt.date(MIN_CALENDAR_YEAR, MIN_CALENDAR_MONTH, 1)
    cnt = 7
    return {
        'themeHint': '',
        'tag': '',
        'alsoAddToLibrary': False,
        'startDate': today.isoformat(),
        'count': cnt,
        'dates': consecutive_dates(today, cnt),
        'promptTemplate': DEFAULT_DAILY_PROMPT_TEMPLATE,
        'prompts': ['' for _ in range(cnt)],
        'lineThreshold': 70,
        'colorMergeThreshold': 1.1,
        'mergeSingletonColors': True,
        'singletonMergeThreshold': 2.5,
        'maxRetries': 2,
    }


def _idle_job() -> dict[str, Any]:
    return {
        'status': 'idle',  # idle | running | done | partial | error | cancelled
        'phase': '',       # prompts | generating | rebuilding | packaging | done
        'themeHint': '',
        'tag': '',
        'alsoAddToLibrary': False,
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


class DailyBatchManager:
    """Orchestrates Daily calendar editing & automated 5-step Daily artwork creation -> .bytes + thumb -> Daily & ServerData PUSH."""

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
        self.state_path = self.data_root / 'daily_builder_state.json'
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
                    self._normalize_draft_lists_locked()
                if isinstance(loaded.get('job'), dict):
                    self.job.update(loaded['job'])
                    if self.job.get('status') == 'running':
                        self.job['status'] = 'cancelled'
                        self.job['message'] = (
                            'Tiến trình Daily trước đó bị gián đoạn khi khởi động lại server. '
                            'Bạn có thể bấm "Chạy lại ngày chưa xong" để tiếp tục.'
                        )
                        for it in self.job.get('items', []):
                            if isinstance(it, dict) and it.get('status') in ('running', 'pending'):
                                it['status'] = 'cancelled'
                                it['message'] = 'Tạm dừng do server khởi động lại.'
        except (OSError, ValueError):
            pass

    def _persist(self) -> None:
        atomic_json(self.state_path, {'draft': self.draft, 'job': self.job})

    def _normalize_draft_lists_locked(self) -> None:
        cnt = max(1, min(100, int(self.draft.get('count') or 7)))
        self.draft['count'] = cnt
        try:
            start_dt = parse_iso_date(self.draft.get('startDate') or '')
        except WorkflowError:
            start_dt = dt.date.today()
            self.draft['startDate'] = start_dt.isoformat()

        raw_dates = self.draft.get('dates')
        dates: list[str] = []
        if isinstance(raw_dates, list):
            for x in raw_dates[:cnt]:
                s = str(x or '').strip()
                if s:
                    try:
                        dates.append(parse_iso_date(s).isoformat())
                        continue
                    except WorkflowError:
                        pass
                dates.append('')

        for i in range(cnt):
            if i >= len(dates) or not dates[i]:
                if i == 0:
                    next_d = start_dt
                else:
                    try:
                        prev_d = parse_iso_date(dates[i - 1])
                        next_d = prev_d + dt.timedelta(days=1)
                    except WorkflowError:
                        next_d = start_dt + dt.timedelta(days=i)
                if i < len(dates):
                    dates[i] = next_d.isoformat()
                else:
                    dates.append(next_d.isoformat())
        self.draft['dates'] = dates[:cnt]
        if self.draft['dates']:
            self.draft['startDate'] = self.draft['dates'][0]

        prompts = [str(x or '')[:6000] for x in (self.draft.get('prompts') or [])[:cnt]]
        while len(prompts) < cnt:
            prompts.append('')
        self.draft['prompts'] = prompts[:cnt]

    def _ensure_catalog_working_loaded(self) -> None:
        cat_st = self.catalog_store.state()
        if cat_st.get('hasWorking'):
            return
        sd = self.catalog_store.server_data_dir()
        if sd and ((sd / 'catalog.json').is_file() or (sd / 'daily.json').is_file()):
            try:
                self.catalog_store.pull_data(source='local')
            except WorkflowError:
                pass

    def _build_schedule_overview(self, cat_state: dict[str, Any]) -> dict[str, Any]:
        daily = cat_state.get('daily') or {}
        entries = list(daily.get('entries') or [])
        months_map: dict[str, dict[str, Any]] = {}
        max_date: dt.date | None = None
        duplicate_dates: list[str] = []
        invalid_entries: list[int] = []
        seen_dates: set[str] = set()

        for idx, e in enumerate(entries):
            y = int(e.get('year', 0) or 0)
            m = int(e.get('month', 0) or 0)
            d = int(e.get('day', 0) or 0)
            if y == 0 and m == 0 and d == 0:
                continue
            try:
                cur_dt = dt.date(y, m, d)
            except ValueError:
                invalid_entries.append(idx + 1)
                continue

            iso = cur_dt.isoformat()
            if iso in seen_dates and iso not in duplicate_dates:
                duplicate_dates.append(iso)
            seen_dates.add(iso)

            if max_date is None or cur_dt > max_date:
                max_date = cur_dt

            ym_key = f'{y:04d}-{m:02d}'
            if ym_key not in months_map:
                # Days in month calculation
                next_m = dt.date(y + 1, 1, 1) if m == 12 else dt.date(y, m + 1, 1)
                days_in_month = (next_m - dt.date(y, m, 1)).days
                months_map[ym_key] = {
                    'year': y,
                    'month': m,
                    'key': ym_key,
                    'daysInMonth': days_in_month,
                    'scheduledDays': 0,
                    'readyDays': 0,
                }
            pic = e.get('picture') or {}
            months_map[ym_key]['scheduledDays'] += 1
            if pic.get('hasFileByte') and pic.get('hasColor'):
                months_map[ym_key]['readyDays'] += 1

        today = dt.date.today()
        if (today.year, today.month) < (MIN_CALENDAR_YEAR, MIN_CALENDAR_MONTH):
            base_next = dt.date(MIN_CALENDAR_YEAR, MIN_CALENDAR_MONTH, 1)
        else:
            base_next = today
        next_cont = (max_date + dt.timedelta(days=1)) if max_date is not None else base_next

        return {
            'defaultPicture': daily.get('defaultPicture'),
            'entries': _sort_daily_entries(entries),
            'months': [months_map[k] for k in sorted(months_map.keys())],
            'maxScheduledDate': max_date.isoformat() if max_date else '',
            'nextContinuationDate': next_cont.isoformat(),
            'duplicateDates': duplicate_dates,
            'invalidEntryIndices': invalid_entries,
            'minCalendarMonth': f'{MIN_CALENDAR_YEAR:04d}-{MIN_CALENDAR_MONTH:02d}',
        }

    def _collect_all_known_pictures(self, cat_state: dict[str, Any]) -> list[dict[str, Any]]:
        by_id: dict[str, dict[str, Any]] = {}
        for p in (cat_state.get('library') or []):
            pid = str(p.get('id') or '').strip()
            if pid:
                by_id[pid.lower()] = {
                    'id': pid,
                    'name': p.get('name') or '',
                    'version': p.get('version', 1),
                    'tags': p.get('tags') or [],
                    'width': p.get('cachedTextureWidth', 0),
                    'height': p.get('cachedTextureHeight', 0),
                    'regionCount': p.get('regionCount', 0),
                    'hasColor': bool(p.get('hasColor')),
                    'hasThumbnail': bool(p.get('hasThumbnail')),
                    'hasFileByte': bool(p.get('hasFileByte')),
                    'source': 'library',
                }
        for e in ((cat_state.get('daily') or {}).get('entries') or []):
            p = e.get('picture') or {}
            pid = str(p.get('id') or '').strip()
            if pid and pid.lower() not in by_id:
                by_id[pid.lower()] = {
                    'id': pid,
                    'name': p.get('name') or '',
                    'version': p.get('version', 1),
                    'tags': p.get('tags') or [],
                    'width': p.get('cachedTextureWidth', 0),
                    'height': p.get('cachedTextureHeight', 0),
                    'regionCount': p.get('regionCount', 0),
                    'hasColor': bool(p.get('hasColor')),
                    'hasThumbnail': bool(p.get('hasThumbnail')),
                    'hasFileByte': bool(p.get('hasFileByte')),
                    'source': 'daily',
                }
        return [by_id[k] for k in sorted(by_id.keys())]

    def state(self) -> dict[str, Any]:
        self._ensure_catalog_working_loaded()
        cat_state = self.catalog_store.state()
        st_settings = self.store.settings()
        browser_st = self.store.browser.status()
        sd = self.catalog_store.server_data_dir()
        cat_settings = dict(cat_state.get('settings') or {})
        cat_settings['daily_json_exists'] = bool(sd and (sd / 'daily.json').is_file())

        with self.lock:
            return {
                'draft': json.loads(json.dumps(self.draft)),
                'job': json.loads(json.dumps(self.job)),
                'schedule': self._build_schedule_overview(cat_state),
                'knownPictures': self._collect_all_known_pictures(cat_state),
                'outputSources': cat_state.get('outputSources', []),
                'existingTags': sorted({
                    str(t).strip()
                    for p in (cat_state.get('library') or [])
                    for t in (p.get('tags') or [])
                    if str(t).strip()
                }),
                'aiMode': st_settings.get('mode', 'browser'),
                'aiReady': bool(browser_st['connected']) if st_settings.get('mode', 'browser') == 'browser' else bool(st_settings.get('has_key')),
                'browserConnected': bool(browser_st['connected']),
                'catalogSummary': cat_state.get('summary', {}),
                'catalogSettings': cat_settings,
            }

    def save_draft(self, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            d = dict(self.draft)
            if 'themeHint' in data:
                d['themeHint'] = str(data.get('themeHint') or '')[:120]
            if 'tag' in data:
                raw_tag = str(data.get('tag') or '').strip()
                d['tag'] = slugify_theme_tag(raw_tag) if raw_tag else ''
            if 'alsoAddToLibrary' in data and data.get('alsoAddToLibrary') is not None:
                d['alsoAddToLibrary'] = bool(data.get('alsoAddToLibrary'))
            if 'promptTemplate' in data:
                d['promptTemplate'] = str(data.get('promptTemplate') or '')[:12000]
            if 'startDate' in data and str(data.get('startDate') or '').strip():
                d['startDate'] = parse_iso_date(str(data['startDate'])).isoformat()
            if 'count' in data and data.get('count') is not None:
                d['count'] = max(1, min(100, int(data.get('count') or 1)))
            if 'dates' in data and isinstance(data['dates'], list):
                cleaned_dates = []
                for x in data['dates'][:100]:
                    s = str(x or '').strip()
                    cleaned_dates.append(parse_iso_date(s).isoformat() if s else '')
                d['dates'] = cleaned_dates
            elif 'startDate' in data and data.get('applyConsecutive'):
                start_dt = parse_iso_date(d['startDate'])
                d['dates'] = consecutive_dates(start_dt, int(d['count']))

            if 'prompts' in data and isinstance(data['prompts'], list):
                d['prompts'] = [str(x or '')[:6000] for x in data['prompts'][:100]]
            if 'lineThreshold' in data and data.get('lineThreshold') is not None:
                d['lineThreshold'] = max(0, min(255, int(data.get('lineThreshold'))))
            if 'colorMergeThreshold' in data and data.get('colorMergeThreshold') is not None:
                d['colorMergeThreshold'] = max(0.0, min(20.0, float(data.get('colorMergeThreshold'))))
            if 'mergeSingletonColors' in data and data.get('mergeSingletonColors') is not None:
                d['mergeSingletonColors'] = bool(data.get('mergeSingletonColors'))
            if 'singletonMergeThreshold' in data and data.get('singletonMergeThreshold') is not None:
                d['singletonMergeThreshold'] = max(0.0, min(20.0, float(data.get('singletonMergeThreshold'))))
            if 'maxRetries' in data and data.get('maxRetries') is not None:
                d['maxRetries'] = max(0, min(5, int(data.get('maxRetries'))))

            self.draft = d
            self._normalize_draft_lists_locked()
            self._persist()

            if self.level_creator is not None and any(
                k in data for k in ('lineThreshold', 'colorMergeThreshold', 'mergeSingletonColors', 'singletonMergeThreshold')
            ):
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

    # ---------- Direct Daily Calendar & Day Editing Operations ----------

    def _current_lc_settings(self) -> LevelCreatorSettings:
        lc_base: dict[str, Any] = {}
        if self.level_creator is not None:
            try:
                lc_base = dict(self.level_creator.state().get('settings') or {})
            except Exception:
                lc_base = {}
        with self.lock:
            lc_base.update({
                'lineThreshold': int(self.draft.get('lineThreshold', 70)),
                'colorMergeThreshold': float(self.draft.get('colorMergeThreshold', 1.1)),
                'mergeSingletonColors': bool(self.draft.get('mergeSingletonColors', True)),
                'singletonMergeThreshold': float(self.draft.get('singletonMergeThreshold', 2.5)),
            })
        return LevelCreatorSettings.from_dict(lc_base)

    def _upsert_daily_entry(
        self,
        *,
        target_date: dt.date | None,
        picture: dict[str, Any],
        is_default: bool = False,
        renames: list[dict[str, str]] | None = None,
    ) -> None:
        cat_st = self.catalog_store.state()
        daily = cat_st.get('daily') or {'defaultPicture': None, 'entries': []}
        entries = list(daily.get('entries') or [])
        pic_clean = dict(picture)
        pic_clean['priceType'] = 0
        pic_clean['price'] = 0

        if is_default:
            daily['defaultPicture'] = pic_clean
        else:
            if target_date is None:
                raise WorkflowError('Thiếu ngày lịch cần gán.')
            y, m, d = target_date.year, target_date.month, target_date.day
            replaced = False
            deduped: list[dict[str, Any]] = []
            for e in entries:
                if int(e.get('year', 0) or 0) == y and int(e.get('month', 0) or 0) == m and int(e.get('day', 0) or 0) == d:
                    if not replaced:
                        deduped.append({'year': y, 'month': m, 'day': d, 'picture': pic_clean})
                        replaced = True
                else:
                    deduped.append(e)
            if not replaced:
                deduped.append({'year': y, 'month': m, 'day': d, 'picture': pic_clean})
            daily['entries'] = _sort_daily_entries(deduped)

        self.catalog_store.save_daily(daily, renames=renames)

    def assign_day(self, data: dict[str, Any]) -> dict[str, Any]:
        """Assign or edit a Daily calendar day (or Default Picture):
        - mode='existing': assign an existing picture by pictureId
        - mode='output': compile .bytes + color.jpg + thumbnail.jpg from Output/Studio project and assign
        - mode='metadata': update pictureId / name / tags or move/swap to newDate
        """
        self._ensure_catalog_working_loaded()
        is_default = bool(data.get('isDefault'))
        target_dt = None if is_default else parse_iso_date(str(data.get('date') or ''))
        mode = str(data.get('mode') or 'existing').strip()

        cat_st = self.catalog_store.state()
        daily = cat_st.get('daily') or {'defaultPicture': None, 'entries': []}
        entries = list(daily.get('entries') or [])

        if mode == 'existing':
            pid = validate_picture_id(str(data.get('pictureId') or '').strip())
            # Find matching metadata in Library or Daily or content folder
            src_pic = next((p for p in (cat_st.get('library') or []) if str(p.get('id') or '').lower() == pid.lower()), None)
            if src_pic is None:
                for e in entries:
                    ep = e.get('picture') or {}
                    if str(ep.get('id') or '').lower() == pid.lower():
                        src_pic = ep
                        break
            if src_pic is None and daily.get('defaultPicture'):
                dp = daily['defaultPicture']
                if str(dp.get('id') or '').lower() == pid.lower():
                    src_pic = dp

            pic_obj = {
                'id': src_pic['id'] if src_pic else pid,
                'version': max(1, int((src_pic or {}).get('version', 1) or 1)),
                'name': str(data.get('name') if data.get('name') is not None else ((src_pic or {}).get('name') or '')),
                'tags': list(data.get('tags') if isinstance(data.get('tags'), list) else ((src_pic or {}).get('tags') or [])),
                'priceType': 0,
                'price': 0,
                'cachedTextureWidth': int((src_pic or {}).get('cachedTextureWidth', 0) or 0),
                'cachedTextureHeight': int((src_pic or {}).get('cachedTextureHeight', 0) or 0),
                'regionCount': int((src_pic or {}).get('regionCount', 0) or 0),
                'fileByteName': str((src_pic or {}).get('fileByteName') or ''),
            }
            self._upsert_daily_entry(target_date=target_dt, picture=pic_obj, is_default=is_default)
            self.catalog_store.cache_aspect(pic_obj['id'])
            return self.state()

        if mode == 'output':
            out_key = str(data.get('key') or '').strip() or None
            proj_id = str(data.get('projectId') or '').strip() or None
            if not out_key and not proj_id:
                raise WorkflowError('Hãy chọn cặp ảnh từ Output hoặc dự án Studio để nạp vào lịch Daily.')

            if proj_id:
                proj = self.store.load(proj_id)
                c_rec = self.store.version(proj, 'color')
                l_rec = self.store.version(proj, 'transparent')
                if not c_rec or not l_rec:
                    raise WorkflowError('Dự án Studio chưa có đủ ảnh màu (Bước 4) và line xóa nền (Bước 5).')
                pdir = self.store.directory(proj_id)
                color_png = (pdir / c_rec['file']).read_bytes()
                line_png = (pdir / l_rec['file']).read_bytes()
                src_label = proj.get('name') or proj_id
            else:
                cpath = self.store.output_dir / f'{out_key}_colored_final.png'
                lpath = self.store.output_dir / f'{out_key}_line_final.png'
                if not cpath.is_file() or not lpath.is_file():
                    raise WorkflowError(f'Không tìm thấy cặp {out_key}_colored_final.png & _line_final.png trong Output.')
                color_png = cpath.read_bytes()
                line_png = lpath.read_bytes()
                src_label = out_key or 'daily'

            custom_id = str(data.get('pictureId') or '').strip()
            if custom_id:
                pic_id = validate_picture_id(custom_id)
            elif is_default:
                pic_id = self._allocate_daily_id(None)[1]
            else:
                pic_id = self._allocate_daily_id(target_dt)[1]

            lc_res = generate_level_bytes(
                color_png,
                line_png,
                self._current_lc_settings(),
                source_file=f'{src_label}_colored_final.png',
            )
            raw_bytes = lc_res['bytes']
            out_bytes_path = self.levels_dir / f'{pic_id}.bytes'
            out_bytes_path.write_bytes(raw_bytes)

            raw_tags = data.get('tags') if isinstance(data.get('tags'), list) else []
            self.catalog_store.import_output_pair(
                key=out_key,
                project_id=proj_id,
                pic_id=pic_id,
                name=str(data.get('name') or ''),
                tags=raw_tags,
                target='library' if bool(data.get('alsoAddToLibrary')) else 'daily',
            )
            # Remove the temporary unscheduled 0-0-0 row added by import_output_pair(target='daily')
            st_after = self.catalog_store.state()
            d_after = st_after['daily']
            if not bool(data.get('alsoAddToLibrary')):
                cleaned_entries = []
                removed_temp = False
                for idx_e in range(len(d_after['entries']) - 1, -1, -1):
                    e_item = d_after['entries'][idx_e]
                    if (
                        not removed_temp
                        and e_item.get('year') == 0 and e_item.get('month') == 0 and e_item.get('day') == 0
                        and str((e_item.get('picture') or {}).get('id') or '').lower() == pic_id.lower()
                    ):
                        removed_temp = True
                        continue
                    cleaned_entries.append(e_item)
                d_after['entries'] = list(reversed(cleaned_entries))
                self.catalog_store.save_daily(d_after)

            self.catalog_store.upload_asset(pic_id, 'regions', raw_bytes, filename=out_bytes_path.name)
            pic_obj = {
                'id': pic_id,
                'version': 1,
                'name': str(data.get('name') or ''),
                'tags': raw_tags,
                'priceType': 0,
                'price': 0,
                'cachedTextureWidth': lc_res['width'],
                'cachedTextureHeight': lc_res['height'],
                'regionCount': lc_res['regionCount'],
                'fileByteName': out_bytes_path.name,
            }
            self._upsert_daily_entry(target_date=target_dt, picture=pic_obj, is_default=is_default)
            return self.state()

        if mode == 'metadata':
            if is_default:
                cur_pic = dict(daily.get('defaultPicture') or {})
                if not cur_pic:
                    raise WorkflowError('Chưa có Default Picture để chỉnh sửa.')
                old_id = str(cur_pic.get('id') or '')
                new_id = validate_picture_id(str(data.get('pictureId') or old_id))
                renames = [{'from': old_id, 'to': new_id}] if old_id and old_id != new_id else []
                cur_pic['id'] = new_id
                if 'name' in data:
                    cur_pic['name'] = str(data.get('name') or '')
                if isinstance(data.get('tags'), list):
                    cur_pic['tags'] = [str(t).strip() for t in data['tags'] if str(t).strip()]
                self._upsert_daily_entry(target_date=None, picture=cur_pic, is_default=True, renames=renames)
                return self.state()

            assert target_dt is not None
            idx = next(
                (
                    i for i, e in enumerate(entries)
                    if int(e.get('year', 0) or 0) == target_dt.year
                    and int(e.get('month', 0) or 0) == target_dt.month
                    and int(e.get('day', 0) or 0) == target_dt.day
                ),
                None,
            )
            if idx is None:
                raise WorkflowError(f'Ngày {target_dt.isoformat()} chưa có tranh để chỉnh sửa.')

            entry = dict(entries[idx])
            cur_pic = dict(entry.get('picture') or {})
            old_id = str(cur_pic.get('id') or '')
            new_id = validate_picture_id(str(data.get('pictureId') or old_id)) if (data.get('pictureId') or old_id) else ''
            renames = [{'from': old_id, 'to': new_id}] if old_id and new_id and old_id != new_id else []
            if new_id:
                cur_pic['id'] = new_id
            if 'name' in data:
                cur_pic['name'] = str(data.get('name') or '')
            if isinstance(data.get('tags'), list):
                cur_pic['tags'] = [str(t).strip() for t in data['tags'] if str(t).strip()]
            cur_pic['priceType'] = 0
            cur_pic['price'] = 0
            entry['picture'] = cur_pic

            new_date_raw = str(data.get('newDate') or '').strip()
            if new_date_raw:
                new_dt = parse_iso_date(new_date_raw)
                if new_dt != target_dt:
                    other_idx = next(
                        (
                            i for i, e in enumerate(entries)
                            if i != idx
                            and int(e.get('year', 0) or 0) == new_dt.year
                            and int(e.get('month', 0) or 0) == new_dt.month
                            and int(e.get('day', 0) or 0) == new_dt.day
                        ),
                        None,
                    )
                    if other_idx is not None:
                        if bool(data.get('swapIfOccupied', True)):
                            entries[other_idx]['year'] = target_dt.year
                            entries[other_idx]['month'] = target_dt.month
                            entries[other_idx]['day'] = target_dt.day
                        else:
                            entries.pop(other_idx)
                            if other_idx < idx:
                                idx -= 1
                    entry['year'] = new_dt.year
                    entry['month'] = new_dt.month
                    entry['day'] = new_dt.day

            entries[idx] = entry
            daily['entries'] = _sort_daily_entries(entries)
            self.catalog_store.save_daily(daily, renames=renames)
            return self.state()

        raise WorkflowError(f'Chế độ gán ngày Daily không hợp lệ: {mode}')

    def remove_day(self, data: dict[str, Any]) -> dict[str, Any]:
        self._ensure_catalog_working_loaded()
        cat_st = self.catalog_store.state()
        daily = cat_st.get('daily') or {'defaultPicture': None, 'entries': []}
        if bool(data.get('isDefault')):
            daily['defaultPicture'] = None
            self.catalog_store.save_daily(daily)
            return self.state()

        target_dt = parse_iso_date(str(data.get('date') or ''))
        entries = [
            e for e in (daily.get('entries') or [])
            if not (
                int(e.get('year', 0) or 0) == target_dt.year
                and int(e.get('month', 0) or 0) == target_dt.month
                and int(e.get('day', 0) or 0) == target_dt.day
            )
        ]
        daily['entries'] = _sort_daily_entries(entries)
        self.catalog_store.save_daily(daily)
        return self.state()

    # ---------- Automated 5-Step AI Pipeline for Daily Schedule ----------

    def _check_ai_ready(self) -> None:
        st_settings = self.store.settings()
        mode = st_settings.get('mode', 'browser')
        if mode == 'browser':
            if not self.store.browser.status()['connected']:
                raise WorkflowError('Chưa kết nối tiện ích Chrome. Hãy giữ tab Studio mở trong Chrome đã cài tiện ích trước khi chạy.')
        else:
            if not st_settings.get('has_key'):
                raise WorkflowError('Chưa cấu hình Gemini API key trong Cài đặt xử lý.')

    def _allocate_daily_id(self, target_date: dt.date | None) -> tuple[str, str]:
        cat_st = self.catalog_store.state()
        existing_ids = {str(p.get('id') or '').lower() for p in (cat_st.get('library') or [])}
        dp = (cat_st.get('daily') or {}).get('defaultPicture')
        if dp and dp.get('id'):
            existing_ids.add(str(dp['id']).lower())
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

        date_slug = target_date.strftime('%Y%m%d') if target_date else 'default'
        for _ in range(50):
            short4 = f'{secrets.randbelow(10000):04d}'
            proj_name = f'daily_{date_slug}_{short4}'
            pic_id = sanitize_picture_id(proj_name, ensure_bytes_suffix=True)
            if pic_id.lower() not in existing_ids and not (self.store.output_dir / f'{proj_name}_colored_final.png').exists():
                return proj_name, pic_id
        fallback = f'daily_{date_slug}_{int(time.time() * 1000) % 1000000}'
        return fallback, sanitize_picture_id(fallback, ensure_bytes_suffix=True)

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

    def _validate_batch_dates(self, raw_dates: list[str], count: int) -> list[dt.date]:
        if len(raw_dates) != count:
            raise WorkflowError(f'Số lượng ngày ({len(raw_dates)}) chưa khớp với số lượng tranh ({count}).')
        parsed: list[dt.date] = []
        seen: set[str] = set()
        for idx, d_str in enumerate(raw_dates):
            cur = parse_iso_date(d_str)
            iso = cur.isoformat()
            if iso in seen:
                raise WorkflowError(f'Ngày {iso} bị trùng ở dòng #{idx + 1}. Mỗi ngày Daily chỉ được gán 1 tranh duy nhất.')
            seen.add(iso)
            parsed.append(cur)
        return parsed

    def generate_prompts_and_start(self, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            if self.job.get('status') == 'running':
                raise WorkflowError('Tiến trình Daily đang chạy.')
            if not self.store.browser.status()['connected']:
                raise WorkflowError('Hãy kết nối tiện ích Chrome trước khi lấy prompt từ Gemini.')
            if 'theme-prompts' not in self.store.browser.status().get('capabilities', []):
                raise WorkflowError(
                    'Tiện ích đang kết nối chưa hỗ trợ nhận prompt chữ. '
                    'Vào chrome://extensions, tải lại FillColoring Browser Bridge từ level-tool/chrome-extension rồi tải lại Studio.'
                )
            self.save_draft(data)
            self._check_ai_ready()
            draft = json.loads(json.dumps(self.draft))
            count = int(draft['count'])
            parsed_dates = self._validate_batch_dates(draft['dates'][:count], count)
            dates_str = ', '.join(d.isoformat() for d in parsed_dates)
            theme_hint = str(draft.get('themeHint') or '').strip()
            theme_clause = f' với chủ đề / cảm hứng "{theme_hint}"' if theme_hint else ' (đa dạng chủ đề phong cảnh, ẩm thực, lễ hội, động vật dễ thương)'

            template = str(draft.get('promptTemplate') or DEFAULT_DAILY_PROMPT_TEMPLATE).strip()
            if '{count}' not in template:
                raise WorkflowError('Prompt mẫu cần có {count} (số lượng tranh).')
            prompt = (
                template
                .replace('{count}', str(count))
                .replace('{dates}', dates_str)
                .replace('{theme_clause}', theme_clause)
                .replace('{theme}', theme_hint or 'đa dạng theo ngày')
            )
            prompt += (
                '\n\nChỉ viết prompt, không tạo ảnh. Trả về duy nhất một mảng JSON gồm đúng '
                f'{count} chuỗi prompt khác nhau, không có lời dẫn hay markdown. '
                'Mỗi chuỗi là một prompt tiếng Anh hoàn chỉnh, tự chứa đầy đủ mô tả chủ thể và phong cách yêu cầu.'
            )

            self.cancel_requested = False
            self.job = _idle_job()
            self.job.update(
                status='running',
                phase='prompts',
                themeHint=theme_hint,
                total=count,
                startedAt=now(),
                promptRequestId=f'daily-prompts-{time.time_ns()}',
                message=f'Đang mở Gemini để lấy {count} prompt cho lịch Daily…',
            )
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

            text, _ = self.store.browser.generate(
                request_id,
                'theme-prompts',
                'daily',
                prompt,
                b'',
                'https://gemini.google.com/app',
                self.store.settings().get('browser_email', ''),
                progress,
            )
            with self.lock:
                if self.cancel_requested:
                    raise WorkflowError('Đã dừng lấy prompt từ Gemini.')
                self.job['promptResponse'] = text
                self._persist()
                draft['prompts'] = parse_theme_prompts(text, int(draft['count']))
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
                raise WorkflowError('Tiến trình Daily đang chạy. Hãy chờ hoàn tất hoặc bấm Dừng.')

            self.save_draft(data)
            self._check_ai_ready()
            self._ensure_catalog_working_loaded()

            count = int(self.draft['count'])
            parsed_dates = self._validate_batch_dates(self.draft['dates'][:count], count)
            prompts = [str(p or '').strip() for p in self.draft['prompts'][:count]]
            if len(prompts) != count:
                raise WorkflowError(f'Số lượng prompt ({len(prompts)}) chưa khớp với số lượng ngày ({count}).')
            empty_indices = [f'#{i + 1} ({parsed_dates[i].isoformat()})' for i, p in enumerate(prompts) if not p]
            if empty_indices:
                raise WorkflowError(f'Hãy nhập đầy đủ prompt cho từng ngày (đang trống ở {", ".join(empty_indices[:5])}).')

            items = [
                {
                    'index': i + 1,
                    'date': parsed_dates[i].isoformat(),
                    'year': parsed_dates[i].year,
                    'month': parsed_dates[i].month,
                    'day': parsed_dates[i].day,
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

            first_iso = parsed_dates[0].isoformat()
            last_iso = parsed_dates[-1].isoformat()
            range_lbl = first_iso if count == 1 else f'{first_iso} → {last_iso}'

            self.cancel_requested = False
            self.job = {
                'status': 'running',
                'phase': 'generating',
                'themeHint': str(self.draft.get('themeHint') or '').strip(),
                'tag': str(self.draft.get('tag') or '').strip(),
                'alsoAddToLibrary': bool(self.draft.get('alsoAddToLibrary', False)),
                'dateRangeLabel': range_lbl,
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
                'message': f'Đang bắt đầu tạo {count} tranh Daily ({range_lbl})…',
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
                raise WorkflowError('Tiến trình Daily đang chạy.')
            items = self.job.get('items') or []
            if not items:
                raise WorkflowError('Chưa có lô tranh Daily nào để chạy lại.')

            updated_prompts = (data or {}).get('prompts')
            if isinstance(updated_prompts, list):
                for idx, p_text in enumerate(updated_prompts):
                    if idx < len(items) and items[idx].get('status') != 'done' and str(p_text or '').strip():
                        items[idx]['prompt'] = str(p_text).strip()
                        if idx < len(self.draft.get('prompts', [])):
                            self.draft['prompts'][idx] = items[idx]['prompt']

            updated_dates = (data or {}).get('dates')
            if isinstance(updated_dates, list):
                candidate_dates = [
                    str(updated_dates[i]).strip() if (i < len(updated_dates) and items[i].get('status') != 'done' and str(updated_dates[i]).strip())
                    else items[i]['date']
                    for i in range(len(items))
                ]
                parsed = self._validate_batch_dates(candidate_dates, len(items))
                for idx, dt_val in enumerate(parsed):
                    if items[idx].get('status') != 'done':
                        items[idx]['date'] = dt_val.isoformat()
                        items[idx]['year'] = dt_val.year
                        items[idx]['month'] = dt_val.month
                        items[idx]['day'] = dt_val.day
                        if idx < len(self.draft.get('dates', [])):
                            self.draft['dates'][idx] = dt_val.isoformat()

            targets = [it for it in items if it.get('status') != 'done']
            if not targets:
                raise WorkflowError('Tất cả ngày trong lô Daily này đã hoàn tất.')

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
            self.job['message'] = f'Đang chạy lại {len(targets)} ngày chưa hoàn tất…'
            self._recompute_progress_locked(0.0)
            self._persist()

        threading.Thread(target=self._run_worker, daemon=True).start()
        return self.state()

    def repackage(self) -> dict[str, Any]:
        with self.lock:
            if self.job.get('status') == 'running':
                raise WorkflowError('Hãy chờ tiến trình hiện tại hoàn tất trước khi đóng gói lại.')
            self._ensure_catalog_working_loaded()
            # Ensure Daily entries are sorted and deduplicated by date before pushing
            cat_st = self.catalog_store.state()
            daily = cat_st.get('daily') or {'defaultPicture': None, 'entries': []}
            seen_dates: set[tuple[int, int, int]] = set()
            clean_entries: list[dict[str, Any]] = []
            for e in _sort_daily_entries(list(daily.get('entries') or [])):
                y, m, d = int(e.get('year', 0) or 0), int(e.get('month', 0) or 0), int(e.get('day', 0) or 0)
                if (y, m, d) != (0, 0, 0):
                    if (y, m, d) in seen_dates:
                        continue
                    seen_dates.add((y, m, d))
                clean_entries.append(e)
            daily['entries'] = clean_entries
            self.catalog_store.save_daily(daily)

            push_res = self.catalog_store.push_data(push_library=True, push_daily=True, push_explore=True)
            self.job['pushResult'] = push_res
            self.job['readyToDeploy'] = True
            self.job['message'] = (
                f'✅ Đã đóng gói & PUSH lịch Daily ({len(clean_entries)} ngày) + {push_res["exportedCount"]} tranh '
                f'+ versions.json sang ServerData/Pictures. Sẵn sàng Deploy Hosting!'
            )
            self._persist()
            return self.state()

    def rebuild_resources(self, data: dict[str, Any] | None = None) -> dict[str, Any]:
        """Re-generate .bytes & ServerData PUSH for already-exported Daily batch items using updated color merge settings."""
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
            self.job['message'] = (
                f'♻️ Đang tạo lại .bytes cho {len(rebuildable)} tranh Daily theo ngưỡng màu mới '
                f'(ColorMerge={self.job["colorMergeThreshold"]:g})…'
            )
            self._persist()

        threading.Thread(target=self._rebuild_worker, daemon=True).start()
        return self.state()

    def _rebuild_worker(self) -> None:
        try:
            with self.lock:
                tag = str(self.job.get('tag') or '').strip()
                also_lib = bool(self.job.get('alsoAddToLibrary', False))
                lc_settings = self._current_lc_settings()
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
                target_dt = dt.date(int(item['year']), int(item['month']), int(item['day']))
                with self.lock:
                    item['status'] = 'running'
                    item['step'] = 'resources'
                    item['stepLabel'] = 'Đang tạo lại .bytes…'
                    item['message'] = f'Đang gộp màu & sinh lại {item["pictureId"]}.bytes…'
                    self.job['progress'] = round((idx / total_t) * 0.9, 4)
                    self.job['message'] = f'♻️ [{idx + 1}/{total_t}] ({item["date"]}) Đang tạo lại .bytes cho {item["pictureId"]}…'
                    self._persist()

                res_meta = self._build_daily_picture_resources(
                    project_name=item['projectName'],
                    picture_id=item['pictureId'],
                    target_date=target_dt,
                    tag=tag,
                    also_add_to_library=also_lib,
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
                        f'✅ [{item["date"]}] Đã cập nhật {item["pictureId"]} '
                        f'({res_meta["regionCount"]} vùng · {res_meta["colorCount"]} màu · {res_meta["singletonColorCount"]} màu lẻ)'
                    )
                    self._persist()

            push_res = None
            if rebuilt > 0 and self.catalog_store.server_data_dir() is not None and not self.cancel_requested:
                with self.lock:
                    self.job['phase'] = 'packaging'
                    self.job['progress'] = 0.96
                    self.job['message'] = '📦 Đang PUSH daily.json, catalog.json & versions.json mới…'
                    self._persist()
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
                        f'🎉 Đã tạo lại .bytes & PUSH xong {rebuilt} ngày Daily với Color Merge = {self.job["colorMergeThreshold"]:g}! '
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

    def _build_daily_picture_resources(
        self,
        *,
        project_name: str,
        picture_id: str,
        target_date: dt.date,
        tag: str,
        also_add_to_library: bool,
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

        tags = [tag] if tag else []
        display_name = f'Daily {target_date.isoformat()}'

        if also_add_to_library:
            self.catalog_store.import_output_pair(
                key=project_name,
                pic_id=picture_id,
                name=display_name,
                tags=tags,
                target='library',
            )
        else:
            # Encode color.jpg + thumbnail.jpg into content/<picture_id> without adding an unscheduled 0-0-0 duplicate
            self.catalog_store.import_output_pair(
                key=project_name,
                pic_id=picture_id,
                name=display_name,
                tags=tags,
                target='daily',
            )
            st_after = self.catalog_store.state()
            d_after = st_after['daily']
            cleaned = []
            removed_temp = False
            for idx_e in range(len(d_after['entries']) - 1, -1, -1):
                e_item = d_after['entries'][idx_e]
                if (
                    not removed_temp
                    and e_item.get('year') == 0 and e_item.get('month') == 0 and e_item.get('day') == 0
                    and str((e_item.get('picture') or {}).get('id') or '').lower() == picture_id.lower()
                ):
                    removed_temp = True
                    continue
                cleaned.append(e_item)
            d_after['entries'] = list(reversed(cleaned))
            self.catalog_store.save_daily(d_after)

        self.catalog_store.upload_asset(picture_id, 'regions', raw_bytes, filename=out_bytes_path.name)

        pic_obj = {
            'id': picture_id,
            'version': 1,
            'name': display_name,
            'tags': tags,
            'priceType': 0,
            'price': 0,
            'cachedTextureWidth': lc_res['width'],
            'cachedTextureHeight': lc_res['height'],
            'regionCount': lc_res['regionCount'],
            'fileByteName': out_bytes_path.name,
        }
        self._upsert_daily_entry(target_date=target_date, picture=pic_obj, is_default=False)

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
                tag = str(self.job.get('tag') or '').strip()
                also_lib = bool(self.job.get('alsoAddToLibrary', False))
                line_threshold = int(self.job.get('lineThreshold', 70))
                color_merge_threshold = float(self.job.get('colorMergeThreshold', 1.1))
                merge_singleton_colors = bool(self.job.get('mergeSingletonColors', True))
                singleton_merge_threshold = float(self.job.get('singletonMergeThreshold', 2.5))
                max_retries = int(self.job.get('maxRetries', 2))
                total = len(self.job.get('items') or [])

            lc_base: dict[str, Any] = {}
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

                target_dt = dt.date(int(item['year']), int(item['month']), int(item['day']))
                max_attempts = 1 + max(0, max_retries)
                succeeded_5_steps = False
                proj_name = ''
                pic_id = ''
                proj_id = ''
                last_err = ''

                for attempt in range(1, max_attempts + 1):
                    if self.cancel_requested:
                        break

                    proj_name, pic_id = self._allocate_daily_id(target_dt)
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
                        self.job['message'] = f'[Ngày {item["date"]} · {item["index"]}/{total}] {item["stepLabel"]}…'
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
                            self.job['message'] = f'[Ngày {item["date"]} · {item["index"]}/{total}] [{step_lbl}] {step_msg}'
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
                            self.job['message'] = f'[Ngày {item["date"]} · {item["index"]}/{total}] Đang thử lại lần {attempt + 1}/{max_attempts}…'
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

                # Step 6/6: Generate .bytes, color.jpg, thumbnail.jpg & assign to Daily schedule date
                with self.lock:
                    frac, _ = STEP_PROGRESS['resources']
                    item['step'] = 'resources'
                    item['stepLabel'] = f'Bước 6/6 — Sinh .bytes, Thumbnail & gán ngày {item["date"]}'
                    item['message'] = f'Đang tạo file .bytes, thumbnail 256×256 và gán vào lịch Daily ({item["date"]})…'
                    self.job['message'] = f'[Ngày {item["date"]} · {item["index"]}/{total}] {item["message"]}'
                    self._recompute_progress_locked(frac)
                    self._persist()

                try:
                    res_meta = self._build_daily_picture_resources(
                        project_name=proj_name,
                        picture_id=pic_id,
                        target_date=target_dt,
                        tag=tag,
                        also_add_to_library=also_lib,
                        lc_settings=lc_settings,
                    )
                    with self.lock:
                        item['status'] = 'done'
                        item['step'] = 'done'
                        item['stepLabel'] = f'Hoàn tất ({item["date"]})'
                        item['width'] = res_meta['width']
                        item['height'] = res_meta['height']
                        item['regionCount'] = res_meta['regionCount']
                        item['colorCount'] = res_meta['colorCount']
                        item['singletonColorCount'] = res_meta['singletonColorCount']
                        item['bytesSize'] = res_meta['bytesSize']
                        item['error'] = ''
                        item['message'] = (
                            f'✅ Đã gán {item["date"]} → {pic_id} ({res_meta["width"]}×{res_meta["height"]} · '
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

                has_more = any(it.get('status') == 'pending' for it in items[idx + 1:])
                if has_more and not self.cancel_requested:
                    self._wait_with_cancel(min(1.5, self.retry_delay))

            # Finalize: Auto-PUSH to ServerData/Pictures (daily.json + catalog.json + versions.json)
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
                    self.job['message'] = '📦 Đang đóng gói PUSH daily.json, catalog.json & versions.json sang ServerData/Pictures…'
                    self._persist()
                try:
                    push_res = self.catalog_store.push_data(push_library=True, push_daily=True, push_explore=True)
                except Exception as p_exc:
                    push_err = str(p_exc)

            with self.lock:
                self.job['phase'] = 'done'
                self.job['finishedAt'] = now()
                if push_res is not None:
                    self.job['pushResult'] = push_res
                    self.job['readyToDeploy'] = True

                range_lbl = self.job.get('dateRangeLabel') or ''
                if self.cancel_requested:
                    self.job['status'] = 'cancelled'
                    self.job['message'] = (
                        f'🛑 Đã dừng theo yêu cầu ({done_cnt}/{total} ngày đã xong'
                        + (', đã PUSH vào ServerData — có thể Deploy hoặc Chạy tiếp).' if push_res else ').')
                    )
                elif push_err:
                    self.job['status'] = 'partial'
                    self.job['message'] = f'⚠️ Đã tạo xong {done_cnt}/{total} ngày nhưng lỗi khi PUSH ServerData: {push_err}'
                elif err_cnt == 0 and done_cnt == total:
                    self.job['status'] = 'done'
                    self.job['progress'] = 1.0
                    self.job['message'] = (
                        f'🎉 Hoàn tất 100% ({done_cnt}/{total} ngày Daily · {range_lbl})! '
                        f'Đã tạo đủ colored_final, line_final, regions.bytes, thumbnail 256×256 và PUSH daily.json + versions.json vào ServerData. '
                        f'Bạn chỉ cần nhấn nút "🚀 Deploy Hosting" bên trên!'
                    )
                elif done_cnt > 0:
                    self.job['status'] = 'partial'
                    self.job['progress'] = 1.0
                    self.job['message'] = (
                        f'⚠️ Đã hoàn tất & PUSH {done_cnt}/{total} ngày ({err_cnt} ngày lỗi). '
                        f'Bạn có thể bấm "🔄 Chạy lại ngày chưa xong" hoặc nhấn "🚀 Deploy Hosting" ngay.'
                    )
                else:
                    self.job['status'] = 'error'
                    self.job['message'] = f'❌ Không tạo được ngày nào ({err_cnt}/{total} lỗi). Hãy kiểm tra kết nối Chrome / Prompt rồi thử lại.'
                self._persist()
        except Exception as fatal_exc:
            with self.lock:
                self.job['status'] = 'error'
                self.job['phase'] = 'done'
                self.job['finishedAt'] = now()
                self.job['message'] = f'❌ Lỗi hệ thống khi chạy lô Daily: {fatal_exc}'
                self._persist()
