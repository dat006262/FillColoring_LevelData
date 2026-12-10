import json
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw

from catalog import CatalogStore, parse_level_bytes
from core import Store, WorkflowError, png_bytes
from level_creator import LevelCreatorManager
from server import make_server
from theme_builder import ThemeBatchManager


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
            # Step 1: origin (square colored image, distinct color per prompt)
            self.origin_prompts.append(prompt)
            seed = sum(ord(c) for c in prompt) % 150
            im = Image.new('RGBA', (256, 256), (250, 245, 235, 255))
            draw = ImageDraw.Draw(im)
            draw.rectangle((24, 24, 232, 128), fill=(60 + seed, 140, 210, 255), outline=(15, 15, 15, 255), width=5)
            draw.rectangle((24, 128, 232, 232), fill=(220, 90 + (seed // 2), 70, 255), outline=(15, 15, 15, 255), width=5)
            return png_bytes(im), {'model': model}

        # Determine if this is line generation/patching or recoloring
        if 'Output requirement' not in prompt and ('vá kín' in prompt.lower() or prompt == ''):
            # Step 2 (canva-line) or Step 3 (patch): black lines on white background
            im = Image.new('RGBA', (w, h), (255, 255, 255, 255))
            draw = ImageDraw.Draw(im)
            draw.rectangle((24, 24, w - 24, h // 2), outline=(0, 0, 0, 255), width=5)
            draw.rectangle((24, h // 2, w - 24, h - 24), outline=(0, 0, 0, 255), width=5)
            return png_bytes(im), {'model': model}

        # Step 4 (color): colored regions matching the line boundaries
        im = Image.new('RGBA', (w, h), (255, 248, 230, 255))
        draw = ImageDraw.Draw(im)
        draw.rectangle((24, 24, w - 24, h // 2), fill=(70, 175, 120, 255), outline=(10, 10, 10, 255), width=5)
        draw.rectangle((24, h // 2, w - 24, h - 24), fill=(230, 120, 65, 255), outline=(10, 10, 10, 255), width=5)
        return png_bytes(im), {'model': model}


class ThemeBuilderTests(unittest.TestCase):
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
        self.theme_mgr = ThemeBatchManager(
            self.data_dir,
            store=self.store,
            catalog_store=self.catalog,
            level_creator=self.creator,
            retry_delay=0.05,
            poll_interval=0.03,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_ads_price_type_survives_draft_save_and_reload(self):
        self.theme_mgr.save_draft({'priceType': 3, 'price': 0})
        self.assertEqual(self.theme_mgr.draft['priceType'], 3)
        fresh = ThemeBatchManager(
            self.data_dir, store=self.store, catalog_store=self.catalog,
            level_creator=self.creator,
        )
        self.assertEqual(fresh.draft['priceType'], 3)
        self.assertEqual(fresh.draft['price'], 0)

    def _wait_theme_done(self, timeout=25.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st = self.theme_mgr.state()
            if st['job']['status'] != 'running':
                return st
            time.sleep(0.05)
        self.fail(f"ThemeBatchManager timed out: {self.theme_mgr.state()['job']}")

    def test_create_new_theme_and_supplement_existing_theme_end_to_end(self):
        prompts = [
            'Coral reef with clownfish and sea turtles',
            'Sunken pirate treasure ship underwater',
            'Cute lighthouse on a rocky coastal cliff',
        ]
        self.theme_mgr.start_batch({
            'theme': 'ocean',
            'displayEn': 'Ocean',
            'displayVn': 'Đại dương',
            'count': 3,
            'prompts': prompts,
        })
        st = self._wait_theme_done()
        job = st['job']
        self.assertEqual(job['status'], 'done', job)
        self.assertEqual(job['doneCount'], 3)
        self.assertEqual(job['errorCount'], 0)
        self.assertTrue(job['readyToDeploy'])
        self.assertEqual(job['tag'], 'ocean')
        self.assertFalse(job['isExistingTheme'])

        # Verify each picture received its own distinct prompt at Step 1
        self.assertEqual(len(self.fake_ai.origin_prompts), 3)
        for expected_p, sent_p in zip(prompts, self.fake_ai.origin_prompts):
            self.assertIn(expected_p, sent_p)

        # Verify output PNGs, generated .bytes, Catalog Library, tagTranslations, catalog.json & versions.json
        sd = self.fc_root / 'ServerData' / 'Pictures'
        cat_json = json.loads((sd / 'catalog.json').read_text(encoding='utf-8'))
        ver_json = json.loads((sd / 'versions.json').read_text(encoding='utf-8'))
        self.assertEqual(len(cat_json['pictures']), 3)
        self.assertEqual(len(ver_json['pictures']), 3)

        ocean_trans = next((t for t in cat_json['tagTranslations'] if t['tag'] == 'ocean'), None)
        self.assertIsNotNone(ocean_trans)
        vn_entry = next(tr for tr in ocean_trans['translations'] if tr['lang'] == 'VN')
        self.assertEqual(vn_entry['text'], 'Đại dương')

        for item in job['items']:
            self.assertEqual(item['status'], 'done')
            self.assertGreaterEqual(item['regionCount'], 2)
            proj_name = item['projectName']
            pic_id = item['pictureId']
            self.assertTrue((self.output_dir / f'{proj_name}_colored_final.png').is_file())
            self.assertTrue((self.output_dir / f'{proj_name}_line_final.png').is_file())

            cat_entry = next(p for p in cat_json['pictures'] if p['id'] == pic_id)
            self.assertEqual(cat_entry['tags'], ['ocean'])
            self.assertEqual(cat_entry['version'], 1)
            self.assertTrue((sd / cat_entry['color']['path']).is_file())
            self.assertTrue((sd / cat_entry['thumbnail']['path']).is_file())
            self.assertTrue((sd / cat_entry['regions']['path']).is_file())
            parsed = parse_level_bytes((sd / cat_entry['regions']['path']).read_bytes())
            self.assertEqual(parsed['regionCount'], item['regionCount'])

        # Now supplement the SAME theme ('OCEAN' typed uppercase -> resolves to existing 'ocean') with 2 more pictures!
        self.theme_mgr.start_batch({
            'theme': 'OCEAN',
            'count': 2,
            'prompts': [
                'Friendly blue whale swimming under northern lights',
                'Submarine exploring glowing deep sea jellyfish',
            ],
        })
        st2 = self._wait_theme_done()
        job2 = st2['job']
        self.assertEqual(job2['status'], 'done', job2)
        self.assertTrue(job2['isExistingTheme'])
        self.assertEqual(job2['existingCountBefore'], 3)
        self.assertEqual(job2['tag'], 'ocean')

        cat_json2 = json.loads((sd / 'catalog.json').read_text(encoding='utf-8'))
        ver_json2 = json.loads((sd / 'versions.json').read_text(encoding='utf-8'))
        self.assertEqual(len(cat_json2['pictures']), 5)
        self.assertEqual(len(ver_json2['pictures']), 5)

    def test_partial_failure_and_retry_failed_items(self):
        # Force item #2 ('BAD_PROMPT') to fail all initial attempts (1 + maxRetries=1 => 2 attempts)
        self.fake_ai.fail_on_prompt_substring = 'BAD_PROMPT'
        self.fake_ai.fail_count_remaining = 5

        self.theme_mgr.start_batch({
            'theme': 'festival',
            'count': 2,
            'maxRetries': 1,
            'prompts': [
                'Lantern festival over river at night',
                'BAD_PROMPT fireworks',
            ],
        })
        st = self._wait_theme_done()
        self.assertEqual(st['job']['status'], 'partial')
        self.assertEqual(st['job']['doneCount'], 1)
        self.assertEqual(st['job']['errorCount'], 1)
        self.assertTrue(st['job']['readyToDeploy'])  # Completed item #1 was already packaged to ServerData!

        # Fix prompt #2 and call retry_failed -> only item #2 runs, total becomes 2/2 done!
        self.fake_ai.fail_count_remaining = 0
        self.theme_mgr.retry_failed({
            'prompts': [
                'Lantern festival over river at night',
                'Colorful dragon dance parade in spring festival',
            ]
        })
        st_retried = self._wait_theme_done()
        self.assertEqual(st_retried['job']['status'], 'done', st_retried['job'])
        self.assertEqual(st_retried['job']['doneCount'], 2)
        self.assertEqual(st_retried['job']['errorCount'], 0)

        sd = self.fc_root / 'ServerData' / 'Pictures'
        cat_json = json.loads((sd / 'catalog.json').read_text(encoding='utf-8'))
        self.assertEqual(len(cat_json['pictures']), 2)

        # Test rebuild_resources with updated color merge threshold (without calling AI again!)
        ai_calls_before = len(self.fake_ai.origin_prompts)
        self.theme_mgr.rebuild_resources({
            'colorMergeThreshold': 3.5,
            'mergeSingletonColors': True,
            'singletonMergeThreshold': 4.0,
        })
        st_rebuilt = self._wait_theme_done()
        self.assertEqual(st_rebuilt['job']['status'], 'done', st_rebuilt['job'])
        self.assertEqual(len(self.fake_ai.origin_prompts), ai_calls_before)
        self.assertTrue(st_rebuilt['job']['readyToDeploy'])

    def test_http_theme_endpoints_and_static_js(self):
        server = make_server(self.store, port=0, catalog=self.catalog, creator=self.creator, theme_builder=self.theme_mgr)
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            port = server.server_port
            html = urllib.request.urlopen(f'http://127.0.0.1:{port}/').read().decode('utf-8')
            token = html.split('name="app-token" content="')[1].split('"')[0]
            self.assertIn('theme_builder.js', html)
            self.assertIn('nav-theme-btn', html)

            js = urllib.request.urlopen(f'http://127.0.0.1:{port}/theme_builder.js').read()
            self.assertIn(b'AUTO LIBRARY THEME PIPELINE', js)

            req = urllib.request.Request(
                f'http://127.0.0.1:{port}/api/theme/draft',
                data=json.dumps({'theme': 'space', 'count': 2, 'prompts': ['Rocket', 'Moon base']}).encode(),
                headers={'Content-Type': 'application/json', 'X-App-Token': token},
                method='POST',
            )
            draft_res = json.loads(urllib.request.urlopen(req).read())
            self.assertEqual(draft_res['draft']['theme'], 'space')
            self.assertEqual(draft_res['draft']['count'], 2)
        finally:
            server.shutdown()
            server.server_close()
