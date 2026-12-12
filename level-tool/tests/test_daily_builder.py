import json
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw

from catalog import CatalogStore, parse_level_bytes
from core import Store, WorkflowError, png_bytes
from daily_builder import DailyBatchManager, parse_iso_date
from level_creator import LevelCreatorManager
from server import make_server


class FakeAIClient:
    """Deterministic fake AI client producing valid colored & line-art images for all 5 stages."""

    def __init__(self):
        self.origin_prompts = []
        self.fail_on_prompt_substring = None
        self.fail_count_remaining = 0

    def generate(self, key, model, prompt, image):
        if self.fail_on_prompt_substring and self.fail_on_prompt_substring in prompt and self.fail_count_remaining > 0:
            self.fail_count_remaining -= 1
            raise WorkflowError('Giả lập lỗi tạm thời từ AI.')

        size = image.size if image is not None else (256, 256)
        w, h = size

        if image is None:
            self.origin_prompts.append(prompt)
            seed = sum(ord(c) for c in prompt) % 150
            im = Image.new('RGBA', (256, 256), (250, 245, 235, 255))
            draw = ImageDraw.Draw(im)
            draw.rectangle((24, 24, 232, 128), fill=(60 + seed, 140, 210, 255), outline=(15, 15, 15, 255), width=5)
            draw.rectangle((24, 128, 232, 232), fill=(220, 90 + (seed // 2), 70, 255), outline=(15, 15, 15, 255), width=5)
            return png_bytes(im), {'model': model}

        if 'Output requirement' not in prompt and ('vá kín' in prompt.lower() or prompt == ''):
            im = Image.new('RGBA', (w, h), (255, 255, 255, 255))
            draw = ImageDraw.Draw(im)
            draw.rectangle((24, 24, w - 24, h // 2), outline=(0, 0, 0, 255), width=5)
            draw.rectangle((24, h // 2, w - 24, h - 24), outline=(0, 0, 0, 255), width=5)
            return png_bytes(im), {'model': model}

        im = Image.new('RGBA', (w, h), (255, 248, 230, 255))
        draw = ImageDraw.Draw(im)
        draw.rectangle((24, 24, w - 24, h // 2), fill=(70, 175, 120, 255), outline=(10, 10, 10, 255), width=5)
        draw.rectangle((24, h // 2, w - 24, h - 24), fill=(230, 120, 65, 255), outline=(10, 10, 10, 255), width=5)
        return png_bytes(im), {'model': model}


class DailyBuilderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / 'data'
        self.output_dir = self.root / 'output'
        self.fc_root = self.root / 'FillColoring'
        (self.fc_root / 'ServerData' / 'Pictures').mkdir(parents=True)
        self.output_dir.mkdir(parents=True)

        self.fake_ai = FakeAIClient()
        self.store = Store(self.data_dir, client=self.fake_ai, output_dir=self.output_dir)
        self.store.save_settings({'mode': 'api', 'api_key': 'test-key-123'})

        self.catalog = CatalogStore(
            self.data_dir,
            output_dir=self.output_dir,
            fillcoloring_root=self.fc_root,
            projects_store=self.store,
        )
        self.creator = LevelCreatorManager(self.data_dir, output_dir=self.output_dir, catalog_store=self.catalog)
        self.daily_mgr = DailyBatchManager(
            self.data_dir,
            store=self.store,
            catalog_store=self.catalog,
            level_creator=self.creator,
            retry_delay=0.05,
            poll_interval=0.03,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _wait_daily_done(self, timeout=25.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st = self.daily_mgr.state()
            if st['job']['status'] != 'running':
                return st
            time.sleep(0.05)
        self.fail(f"DailyBatchManager timed out: {self.daily_mgr.state()['job']}")

    def test_date_validation_and_duplicate_rejection(self):
        self.assertEqual(parse_iso_date('2026-12-31').isoformat(), '2026-12-31')
        with self.assertRaises(WorkflowError):
            parse_iso_date('2026-02-30')
        with self.assertRaisesRegex(WorkflowError, 'bị trùng'):
            self.daily_mgr.start_batch({
                'count': 2,
                'dates': ['2027-01-10', '2027-01-10'],
                'prompts': ['Scene A', 'Scene B'],
            })

    def test_gemini_prompts_fill_draft_with_dates_and_start(self):
        self.store.browser.poll('chrome-daily-test-agent', ['theme-prompts'])
        prompts = ['Cozy snowy cottage', 'Lantern night market', 'Spring cherry blossom train']
        self.store.browser.generate = Mock(return_value=(json.dumps(prompts), {}))
        started = threading.Event()
        self.daily_mgr._run_worker = started.set

        self.daily_mgr.generate_prompts_and_start({
            'themeHint': 'Winter to Spring',
            'count': 3,
            'dates': ['2027-01-08', '2027-01-09', '2027-01-10'],
        })
        self.assertTrue(started.wait(3))
        self.assertEqual(self.daily_mgr.draft['prompts'], prompts)
        self.assertEqual([x['date'] for x in self.daily_mgr.job['items']], ['2027-01-08', '2027-01-09', '2027-01-10'])
        sent_prompt = self.store.browser.generate.call_args.args[3]
        self.assertIn('2027-01-08, 2027-01-09, 2027-01-10', sent_prompt)
        self.assertIn('Winter to Spring', sent_prompt)

    def test_end_to_end_daily_schedule_creation_and_in_place_date_replacement(self):
        prompts = [
            'Hot cocoa mug by a snowy window',
            'Cute penguin ice skating on a frozen pond',
            'Sunny greenhouse with blooming orchids',
        ]
        # Intentionally pass unsorted dates to verify daily.json is sorted ascending
        self.daily_mgr.start_batch({
            'count': 3,
            'dates': ['2027-01-10', '2027-01-08', '2027-01-09'],
            'prompts': prompts,
            'alsoAddToLibrary': False,
        })
        st = self._wait_daily_done()
        job = st['job']
        self.assertEqual(job['status'], 'done', job)
        self.assertEqual(job['doneCount'], 3)
        self.assertTrue(job['readyToDeploy'])

        sd = self.fc_root / 'ServerData' / 'Pictures'
        daily_json = json.loads((sd / 'daily.json').read_text(encoding='utf-8'))
        cat_json = json.loads((sd / 'catalog.json').read_text(encoding='utf-8'))
        ver_json = json.loads((sd / 'versions.json').read_text(encoding='utf-8'))

        self.assertEqual(len(daily_json['entries']), 3)
        self.assertEqual(
            [(e['year'], e['month'], e['day']) for e in daily_json['entries']],
            [(2027, 1, 8), (2027, 1, 9), (2027, 1, 10)],
        )
        for d_entry in daily_json['entries']:
            self.assertEqual(d_entry['priceType'], 0)
            self.assertEqual(d_entry['price'], 0)
            self.assertGreater(d_entry['width'], 0)

        self.assertEqual(len(cat_json['pictures']), 3)
        self.assertEqual(len(ver_json['pictures']), 3)
        for c_entry in cat_json['pictures']:
            self.assertFalse(c_entry['inLibrary'])
            self.assertTrue((sd / c_entry['color']['path']).is_file())
            self.assertTrue((sd / c_entry['thumbnail']['path']).is_file())
            self.assertTrue((sd / c_entry['regions']['path']).is_file())
            parsed = parse_level_bytes((sd / c_entry['regions']['path']).read_bytes())
            self.assertGreaterEqual(parsed['regionCount'], 2)

        old_jan9_id = daily_json['entries'][1]['pictureId']

        # Now re-generate 2027-01-09 -> must replace in-place without creating duplicate 2027-01-09!
        self.daily_mgr.start_batch({
            'count': 1,
            'dates': ['2027-01-09'],
            'prompts': ['Brand new replacement painting for Jan 9'],
        })
        st2 = self._wait_daily_done()
        self.assertEqual(st2['job']['status'], 'done', st2['job'])

        daily_json2 = json.loads((sd / 'daily.json').read_text(encoding='utf-8'))
        self.assertEqual(len(daily_json2['entries']), 3)
        self.assertEqual(
            [(e['year'], e['month'], e['day']) for e in daily_json2['entries']],
            [(2027, 1, 8), (2027, 1, 9), (2027, 1, 10)],
        )
        self.assertNotEqual(daily_json2['entries'][1]['pictureId'], old_jan9_id)
        self.assertEqual(st2['schedule']['nextContinuationDate'], '2027-01-11')

    def test_calendar_assign_from_output_swap_dates_default_and_remove(self):
        # Create an Output (_colored_final, _line_final) pair manually
        im_c = Image.new('RGBA', (256, 256), (255, 245, 230, 255))
        dc = ImageDraw.Draw(im_c)
        dc.rectangle((20, 20, 236, 128), fill=(80, 160, 230, 255), outline=(0, 0, 0, 255), width=5)
        dc.rectangle((20, 128, 236, 236), fill=(240, 140, 80, 255), outline=(0, 0, 0, 255), width=5)
        (self.output_dir / 'manual_tea_colored_final.png').write_bytes(png_bytes(im_c))

        im_l = Image.new('RGBA', (256, 256), (255, 255, 255, 255))
        dl = ImageDraw.Draw(im_l)
        dl.rectangle((20, 20, 236, 128), outline=(0, 0, 0, 255), width=5)
        dl.rectangle((20, 128, 236, 236), outline=(0, 0, 0, 255), width=5)
        (self.output_dir / 'manual_tea_line_final.png').write_bytes(png_bytes(im_l))

        # 1. Compile & assign directly from Output to 2026-12-24
        st1 = self.daily_mgr.assign_day({
            'mode': 'output',
            'date': '2026-12-24',
            'key': 'manual_tea',
            'name': 'Christmas Eve Tea',
            'tags': ['meal'],
        })
        entries = st1['schedule']['entries']
        self.assertEqual(len(entries), 1)
        self.assertEqual((entries[0]['year'], entries[0]['month'], entries[0]['day']), (2026, 12, 24))
        pic_24 = entries[0]['picture']
        self.assertTrue(pic_24['hasFileByte'])
        self.assertTrue(pic_24['hasColor'])
        self.assertTrue(pic_24['hasThumbnail'])

        # 2. Assign same existing picture to Default Picture and to 2026-12-25
        self.daily_mgr.assign_day({'mode': 'existing', 'isDefault': True, 'pictureId': pic_24['id']})
        self.daily_mgr.save_draft({})
        self.catalog.save_library([{
            'id': 'winter_gift_bytes',
            'version': 1,
            'name': 'Winter Gift',
            'tags': ['festival'],
            'priceType': 1,
            'price': 50,
            'cachedTextureWidth': 256,
            'cachedTextureHeight': 256,
        }])
        st2 = self.daily_mgr.assign_day({'mode': 'existing', 'date': '2026-12-25', 'pictureId': 'winter_gift_bytes'})
        self.assertEqual(st2['schedule']['defaultPicture']['id'], pic_24['id'])
        dec25 = next(e for e in st2['schedule']['entries'] if e['day'] == 25)
        self.assertEqual(dec25['picture']['priceType'], 0)  # Forced Free in Daily!
        self.assertEqual(dec25['picture']['price'], 0)

        # 3. Swap 2026-12-24 with 2026-12-25 via metadata newDate
        st3 = self.daily_mgr.assign_day({
            'mode': 'metadata',
            'date': '2026-12-24',
            'newDate': '2026-12-25',
            'swapIfOccupied': True,
            'pictureId': pic_24['id'],
            'name': 'Swapped Tea',
        })
        e24 = next(e for e in st3['schedule']['entries'] if e['day'] == 24)
        e25 = next(e for e in st3['schedule']['entries'] if e['day'] == 25)
        self.assertEqual(e24['picture']['id'], 'winter_gift_bytes')
        self.assertEqual(e25['picture']['id'], pic_24['id'])
        self.assertEqual(e25['picture']['name'], 'Swapped Tea')

        # 4. Remove 2026-12-24
        st4 = self.daily_mgr.remove_day({'date': '2026-12-24'})
        self.assertEqual(len(st4['schedule']['entries']), 1)
        self.assertEqual(st4['schedule']['entries'][0]['day'], 25)

    def test_partial_failure_retry_rebuild_and_http_endpoints(self):
        self.fake_ai.fail_on_prompt_substring = 'FAIL_ONCE'
        self.fake_ai.fail_count_remaining = 5

        self.daily_mgr.start_batch({
            'count': 2,
            'maxRetries': 1,
            'dates': ['2027-02-01', '2027-02-02'],
            'prompts': ['Cozy cafe in rain', 'FAIL_ONCE lantern boat'],
        })
        st = self._wait_daily_done()
        self.assertEqual(st['job']['status'], 'partial')
        self.assertEqual(st['job']['doneCount'], 1)
        self.assertEqual(st['job']['errorCount'], 1)

        self.fake_ai.fail_count_remaining = 0
        self.daily_mgr.retry_failed({
            'dates': ['2027-02-01', '2027-02-02'],
            'prompts': ['Cozy cafe in rain', 'Glowing lantern boat on river'],
        })
        st_retried = self._wait_daily_done()
        self.assertEqual(st_retried['job']['status'], 'done', st_retried['job'])
        self.assertEqual(st_retried['job']['doneCount'], 2)

        ai_calls_before = len(self.fake_ai.origin_prompts)
        self.daily_mgr.rebuild_resources({'colorMergeThreshold': 3.2})
        st_rebuilt = self._wait_daily_done()
        self.assertEqual(st_rebuilt['job']['status'], 'done')
        self.assertEqual(len(self.fake_ai.origin_prompts), ai_calls_before)

        # Verify HTTP server serves daily_builder.js and /api/daily/*
        server = make_server(
            self.store,
            port=0,
            catalog=self.catalog,
            creator=self.creator,
            daily_builder=self.daily_mgr,
        )
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            port = server.server_port
            html = urllib.request.urlopen(f'http://127.0.0.1:{port}/').read().decode('utf-8')
            token = html.split('name="app-token" content="')[1].split('"')[0]
            self.assertIn('daily_builder.js', html)
            self.assertIn('nav-daily-btn', html)

            js = urllib.request.urlopen(f'http://127.0.0.1:{port}/daily_builder.js').read()
            self.assertIn(b'AUTO DAILY SCHEDULE PIPELINE', js)

            req = urllib.request.Request(
                f'http://127.0.0.1:{port}/api/daily/draft',
                data=json.dumps({'themeHint': 'Lunar New Year', 'count': 2, 'startDate': '2027-02-10', 'applyConsecutive': True}).encode(),
                headers={'Content-Type': 'application/json', 'X-App-Token': token},
                method='POST',
            )
            draft_res = json.loads(urllib.request.urlopen(req).read())
            self.assertEqual(draft_res['draft']['themeHint'], 'Lunar New Year')
            self.assertEqual(draft_res['draft']['dates'], ['2027-02-10', '2027-02-11'])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == '__main__':
    unittest.main()
