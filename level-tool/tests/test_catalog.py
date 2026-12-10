import base64
import io
import json
import struct
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw

from catalog import (
    APP_VERSION,
    CatalogStore,
    encode_thumbnail_jpg,
    parse_level_bytes,
    sanitize_picture_id,
    sync_versions_manifest_from_catalog,
)
from core import Store, WorkflowError, png_bytes
from server import make_server


def make_colored_png(size=(600, 800)):
    im = Image.new('RGBA', size, (255, 240, 220, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle((80, 100, size[0] - 80, size[1] - 100), fill=(90, 180, 120, 255), outline=(20, 20, 20, 255), width=6)
    return png_bytes(im)


def make_transparent_line_png(size=(600, 800)):
    im = Image.new('RGBA', size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    draw.rectangle((80, 100, size[0] - 80, size[1] - 100), outline=(0, 0, 0, 255), width=6)
    return png_bytes(im)


def make_valid_level_bytes(width=600, height=800, region_count=3):
    buf = bytearray()
    buf += struct.pack('<iii', width, height, 2)
    buf += struct.pack('<3i', 255, 0, 0)
    buf += struct.pack('<3i', 0, 255, 0)
    buf += struct.pack('<i', region_count)
    for i in range(region_count):
        buf += struct.pack('<8i', i % 2, 10, 10, 50, 50, 25, 25, 12)
        buf += struct.pack('<i', 3)
        buf += struct.pack('<6f', 10.0, 10.0, 60.0, 10.0, 60.0, 60.0)
        buf += struct.pack('<4i', 3, 0, 1, 2)
    buf += struct.pack('<i', 0)  # lineRegionCount = 0
    return bytes(buf)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / 'data'
        self.output_dir = self.root / 'output'
        self.fc_root = self.root / 'FillColoring'
        (self.fc_root / 'ServerData' / 'Pictures').mkdir(parents=True)
        self.output_dir.mkdir(parents=True)
        self.projects = Store(self.data_dir, output_dir=self.output_dir)
        self.catalog = CatalogStore(
            self.data_dir,
            output_dir=self.output_dir,
            fillcoloring_root=self.fc_root,
            projects_store=self.projects,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_thumbnail_from_transparent_line_preserves_white_bg_and_256_box(self):
        raw_line = make_transparent_line_png((600, 800))
        jpg, w, h = encode_thumbnail_jpg(raw_line, max_size=256)
        self.assertEqual((w, h), (192, 256))
        with Image.open(io.BytesIO(jpg)) as thumb:
            self.assertEqual(thumb.mode, 'RGB')
            self.assertEqual(thumb.size, (192, 256))
            # Corner pixel (was transparent) must be white, not black
            r, g, b = thumb.getpixel((2, 2))
            self.assertGreater(r, 240)
            self.assertGreater(g, 240)
            self.assertGreater(b, 240)

    def test_level_bytes_parser_and_invalid_rejection(self):
        raw = make_valid_level_bytes(600, 800, 4)
        parsed = parse_level_bytes(raw)
        self.assertEqual(parsed['width'], 600)
        self.assertEqual(parsed['height'], 800)
        self.assertEqual(parsed['regionCount'], 4)
        with self.assertRaises(WorkflowError):
            parse_level_bytes(b'bad')

    def test_import_output_pair_sets_free_aspect_and_256_thumb(self):
        (self.output_dir / 'Mâm cơm 01_colored_final.png').write_bytes(make_colored_png((600, 800)))
        (self.output_dir / 'Mâm cơm 01_line_final.png').write_bytes(make_transparent_line_png((600, 800)))

        res = self.catalog.import_output_pair(key='Mâm cơm 01', tags=['Food', 'nature'])
        self.assertEqual(res['importedId'], sanitize_picture_id('Mâm cơm 01'))
        pic = res['state']['library'][0]
        self.assertEqual(pic['priceType'], 0)
        self.assertEqual(pic['price'], 0)
        self.assertEqual(pic['cachedTextureWidth'], 600)
        self.assertEqual(pic['cachedTextureHeight'], 800)
        self.assertAlmostEqual(pic['aspectRatio'], 1.333, places=3)
        self.assertTrue(pic['hasColor'])
        self.assertTrue(pic['hasThumbnail'])
        self.assertFalse(pic['hasFileByte'])
        self.assertEqual(pic['tags'], ['Food', 'nature'])

    def test_rename_daily_free_and_push_pull_roundtrip(self):
        (self.output_dir / 'fox_colored_final.png').write_bytes(make_colored_png((500, 500)))
        (self.output_dir / 'fox_line_final.png').write_bytes(make_transparent_line_png((500, 500)))
        (self.output_dir / 'pending_colored_final.png').write_bytes(make_colored_png((400, 400)))
        (self.output_dir / 'pending_line_final.png').write_bytes(make_transparent_line_png((400, 400)))

        self.catalog.import_output_pair(key='fox', tags=['animal'])
        self.catalog.import_output_pair(key='pending', tags=['nature'])

        # Rename fox_bytes -> animal_99_bytes and save tagTranslations
        lib = self.catalog.state()['library']
        lib[0]['id'] = 'animal_99_bytes'
        lib[0]['name'] = 'Fox 99'
        lib[0]['priceType'] = 3
        lib[0]['price'] = 0
        tag_trans = [{'tag': 'animal', 'translations': [{'lang': 'EN', 'text': 'Animals'}, {'lang': 'VN', 'text': 'Động vật'}]}]
        self.catalog.save_library(lib, renames=[{'from': 'fox_bytes', 'to': 'animal_99_bytes'}], tag_translations=tag_trans)
        self.assertTrue(self.catalog.state()['library'][0]['hasColor'])
        self.assertEqual(self.catalog.state()['library'][0]['priceType'], 3)
        self.assertEqual(self.catalog.state()['tagTranslations'][0]['translations'][1]['text'], 'Động vật')

        # Upload .bytes only for animal_99_bytes (pending_bytes stays without FileByte)
        self.catalog.upload_asset('animal_99_bytes', 'regions', make_valid_level_bytes(500, 500, 5), 'fox.bytes')

        # Daily entry must force Free / price 0 even if paid values sent
        self.catalog.save_daily({
            'defaultPicture': {'id': 'animal_99_bytes', 'name': 'Default', 'priceType': 2, 'price': 50},
            'entries': [{'year': 2026, 'month': 11, 'day': 24, 'picture': {'id': 'animal_99_bytes', 'priceType': 1, 'price': 20}}],
        })
        daily_state = self.catalog.state()['daily']
        self.assertEqual(daily_state['defaultPicture']['priceType'], 0)
        self.assertEqual(daily_state['entries'][0]['picture']['priceType'], 0)
        self.assertEqual(daily_state['entries'][0]['picture']['price'], 0)

        # Explore section with translations + link_textures
        self.catalog.save_explore({
            'sections': [{
                'name': 'Chủ đề nổi bật',
                'nameTranslations': [{'lang': 'EN', 'text': 'Featured Themes'}, {'lang': 'VN', 'text': 'Chủ đề nổi bật'}],
                'iconName': 'featured_icon',
                'albums': [{
                    'name': 'Động vật',
                    'nameTranslations': [{'lang': 'EN', 'text': 'Animals'}],
                    'description': 'Mô tả',
                    'descriptionTranslations': [{'lang': 'EN', 'text': 'Cute animals'}],
                    'coverPictureId': '',
                    'pictures': [{'id': 'animal_99_bytes', 'priceType': 3, 'price': 0}],
                }],
            }]
        })
        self.catalog.link_textures()
        self.assertEqual(self.catalog.state()['explore']['sections'][0]['albums'][0]['pictures'][0]['cachedTextureWidth'], 500)

        # Push skips pending_bytes (no FileByte) and exports animal_99_bytes
        push_res = self.catalog.push_data(push_library=True, push_daily=True, push_explore=True)
        self.assertEqual(push_res['exportedCount'], 1)
        self.assertEqual(len(push_res['skipped']), 1)
        self.assertEqual(push_res['skipped'][0]['id'], 'pending_bytes')

        sd = self.fc_root / 'ServerData' / 'Pictures'
        self.assertTrue((sd / 'versions.json').is_file())
        self.assertTrue((sd / 'catalog.json').is_file())
        self.assertTrue((sd / 'daily.json').is_file())
        self.assertTrue((sd / 'explore.json').is_file())
        self.assertFalse((sd / 'pictures' / 'animal_99_bytes' / 'r1').exists())

        raw_versions = (sd / 'versions.json').read_text(encoding='utf-8')
        self.assertNotIn('\n', raw_versions)
        ver_json = json.loads(raw_versions)

        # Verify catalog.json bundles version + tagTranslations + explore with translations
        cat_json = json.loads((sd / 'catalog.json').read_text(encoding='utf-8'))
        self.assertEqual(ver_json['schemaVersion'], 1)
        self.assertEqual(ver_json['catalogRevision'], cat_json['revision'])
        self.assertEqual(ver_json['pictures'], [{'id': 'animal_99_bytes', 'version': 1}])

        entry0 = cat_json['pictures'][0]
        self.assertEqual(entry0['priceType'], 3)
        self.assertEqual(entry0['price'], 0)
        self.assertEqual(cat_json['explore']['sections'][0]['albums'][0]['pictures'][0]['priceType'], 3)
        self.assertEqual(entry0['version'], 1)
        self.assertTrue(entry0['regions']['path'].startswith('pictures/animal_99_bytes/regions_v1_'))
        self.assertTrue(entry0['color']['path'].startswith('pictures/animal_99_bytes/color_v1_'))
        self.assertTrue(entry0['thumbnail']['path'].startswith('pictures/animal_99_bytes/thumbnail_v1_'))
        self.assertTrue((sd / entry0['regions']['path']).is_file())
        self.assertTrue((sd / entry0['color']['path']).is_file())
        self.assertTrue((sd / entry0['thumbnail']['path']).is_file())

        self.assertEqual(cat_json['tagTranslations'][0]['tag'], 'animal')
        self.assertEqual(cat_json['tagTranslations'][0]['translations'][1]['text'], 'Động vật')
        self.assertTrue(cat_json['explore']['hasData'])
        self.assertEqual(cat_json['explore']['sections'][0]['nameTranslations'][0]['text'], 'Featured Themes')
        self.assertEqual(cat_json['explore']['sections'][0]['albums'][0]['descriptionTranslations'][0]['text'], 'Cute animals')
        self.assertEqual(cat_json['explore']['sections'][0]['albums'][0]['pictures'][0]['version'], 1)

        daily_json = json.loads((sd / 'daily.json').read_text(encoding='utf-8'))
        self.assertEqual(daily_json['defaultPicture']['version'], 1)
        self.assertEqual(daily_json['entries'][0]['version'], 1)

        # Fresh CatalogStore pulls from ServerData/Pictures cleanly
        fresh_data = self.root / 'fresh_data'
        fresh = CatalogStore(fresh_data, output_dir=self.output_dir, fillcoloring_root=self.fc_root)
        pull_res = fresh.pull_data(source='local')
        self.assertIn('versions:local', pull_res['sources'])
        self.assertIn('catalog:local', pull_res['sources'])
        f_state = pull_res['state']
        self.assertEqual(len(f_state['library']), 1)
        self.assertEqual(f_state['library'][0]['id'], 'animal_99_bytes')
        self.assertEqual(f_state['library'][0]['version'], 1)
        self.assertEqual(f_state['library'][0]['priceType'], 3)
        self.assertEqual(f_state['explore']['sections'][0]['albums'][0]['pictures'][0]['priceType'], 3)
        self.assertEqual(f_state['tagTranslations'][0]['translations'][1]['text'], 'Động vật')
        self.assertTrue(f_state['library'][0]['hasFileByte'])
        self.assertEqual(len(f_state['daily']['entries']), 1)
        self.assertEqual(f_state['daily']['entries'][0]['picture']['version'], 1)
        self.assertEqual(len(f_state['explore']['sections']), 1)
        self.assertEqual(f_state['explore']['sections'][0]['albums'][0]['pictures'][0]['version'], 1)
        self.assertEqual(f_state['explore']['sections'][0]['nameTranslations'][0]['text'], 'Featured Themes')
        self.assertEqual(f_state['explore']['sections'][0]['albums'][0]['nameTranslations'][0]['text'], 'Animals')

        # Also verify pulling Explore falls back to catalog.json['explore'] when explore.json is missing
        (sd / 'explore.json').unlink()
        fallback_store = CatalogStore(self.root / 'fallback_data', output_dir=self.output_dir, fillcoloring_root=self.fc_root)
        fb_res = fallback_store.pull_data(pull_library=False, pull_daily=False, pull_explore=True, source='local')
        self.assertIn('explore:catalog-explore', fb_res['sources'])
        self.assertEqual(fb_res['state']['explore']['sections'][0]['albums'][0]['descriptionTranslations'][0]['text'], 'Cute animals')

    def test_http_catalog_endpoints_and_csrf(self):
        (self.output_dir / 'sun_colored_final.png').write_bytes(make_colored_png((300, 300)))
        (self.output_dir / 'sun_line_final.png').write_bytes(make_transparent_line_png((300, 300)))

        server = make_server(self.projects, port=0, catalog=self.catalog)
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            port = server.server_port
            html = urllib.request.urlopen(f'http://127.0.0.1:{port}/').read().decode('utf-8')
            token = html.split('name="app-token" content="')[1].split('"')[0]

            health = json.loads(urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health').read())
            self.assertEqual(health['app_version'], APP_VERSION)

            js = urllib.request.urlopen(f'http://127.0.0.1:{port}/catalog.js').read()
            self.assertIn(b'RemotePictureLibrary', js)

            req = urllib.request.Request(
                f'http://127.0.0.1:{port}/api/catalog/import-output',
                data=json.dumps({'key': 'sun', 'tags': ['nature']}).encode(),
                headers={'Content-Type': 'application/json', 'X-App-Token': token},
                method='POST',
            )
            imported = json.loads(urllib.request.urlopen(req).read())
            self.assertEqual(imported['importedId'], 'sun_bytes')

            thumb = urllib.request.urlopen(f'http://127.0.0.1:{port}/api/catalog/asset/sun_bytes/thumbnail').read()
            self.assertTrue(thumb.startswith(b'\xff\xd8'))  # JPEG

            # Upload .bytes over HTTP
            b64 = base64.b64encode(make_valid_level_bytes(300, 300, 2)).decode()
            up_req = urllib.request.Request(
                f'http://127.0.0.1:{port}/api/catalog/upload-asset',
                data=json.dumps({'pic_id': 'sun_bytes', 'kind': 'regions', 'data': b64, 'filename': 'sun.bytes'}).encode(),
                headers={'Content-Type': 'application/json', 'X-App-Token': token},
                method='POST',
            )
            up_res = json.loads(urllib.request.urlopen(up_req).read())
            self.assertEqual(up_res['regionCount'], 2)
        finally:
            server.shutdown()
            server.server_close()

    def test_per_picture_version_bump_cleanup_and_manifest_sync(self):
        sd = self.fc_root / 'ServerData' / 'Pictures'
        (self.output_dir / 'cat_colored_final.png').write_bytes(make_colored_png((400, 400)))
        (self.output_dir / 'cat_line_final.png').write_bytes(make_transparent_line_png((400, 400)))

        self.catalog.import_output_pair(key='cat', tags=['animal'])
        self.catalog.upload_asset('cat_bytes', 'regions', make_valid_level_bytes(400, 400, 3), 'cat.bytes')
        self.catalog.save_daily({
            'defaultPicture': {'id': 'cat_bytes', 'name': 'Default Cat'},
            'entries': [{'year': 2026, 'month': 12, 'day': 1, 'picture': {'id': 'cat_bytes'}}],
        })
        self.catalog.save_explore({
            'sections': [{
                'name': 'Animals',
                'albums': [{'name': 'Cats', 'coverPictureId': 'cat_bytes', 'pictures': [{'id': 'cat_bytes'}]}],
            }]
        })

        # 1. Initial push -> v1
        self.catalog.push_data()
        cat_v1 = json.loads((sd / 'catalog.json').read_text(encoding='utf-8'))['pictures'][0]
        self.assertEqual(cat_v1['version'], 1)
        self.assertEqual(cat_v1['revision'], 1)
        self.assertEqual(cat_v1['layoutVersion'], 1)
        v1_regions_path = sd / cat_v1['regions']['path']
        self.assertTrue(v1_regions_path.is_file())

        # Create a legacy r1 directory and push again with no content change -> version remains 1, r1 cleaned
        legacy_dir = sd / 'pictures' / 'cat_bytes' / 'r1'
        legacy_dir.mkdir(parents=True)
        (legacy_dir / 'old.bin').write_bytes(b'legacy')

        mirror = CatalogStore(self.root / 'mirror_data', output_dir=self.output_dir, fillcoloring_root=self.fc_root)
        mirror.pull_data(source='local')
        self.assertEqual(mirror.state()['library'][0]['version'], 1)

        self.catalog.push_data()
        self.assertFalse(legacy_dir.exists())
        cat_same = json.loads((sd / 'catalog.json').read_text(encoding='utf-8'))['pictures'][0]
        self.assertEqual(cat_same['version'], 1)
        self.assertEqual(cat_same['revision'], 1)
        self.assertEqual(cat_same['layoutVersion'], 1)

        # 2. Change colored texture only -> version bumps 1 -> 2, revision 1 -> 2, layoutVersion stays 1
        alt_im = Image.new('RGBA', (400, 400), (20, 40, 200, 255))
        self.catalog.upload_asset('cat_bytes', 'color', png_bytes(alt_im), 'cat_v2.png')
        self.catalog.push_data()

        cat_v2 = json.loads((sd / 'catalog.json').read_text(encoding='utf-8'))['pictures'][0]
        self.assertEqual(cat_v2['version'], 2)
        self.assertEqual(cat_v2['revision'], 2)
        self.assertEqual(cat_v2['layoutVersion'], 1)
        self.assertFalse((sd / cat_v1['color']['path']).exists())
        self.assertTrue((sd / cat_v2['color']['path']).is_file())
        self.assertIn('_v2_', cat_v2['color']['path'])

        ver_v2 = json.loads((sd / 'versions.json').read_text(encoding='utf-8'))
        self.assertEqual(ver_v2['pictures'], [{'id': 'cat_bytes', 'version': 2}])
        self.assertEqual(json.loads((sd / 'daily.json').read_text(encoding='utf-8'))['entries'][0]['version'], 2)
        self.assertEqual(json.loads((sd / 'explore.json').read_text(encoding='utf-8'))['sections'][0]['albums'][0]['pictures'][0]['version'], 2)
        self.assertEqual(self.catalog.state()['library'][0]['version'], 2)

        # 3. Change regions.bytes -> version bumps 2 -> 3, layoutVersion bumps 1 -> 2
        self.catalog.upload_asset('cat_bytes', 'regions', make_valid_level_bytes(400, 400, 6), 'cat_v3.bytes')
        self.catalog.push_data()
        cat_v3 = json.loads((sd / 'catalog.json').read_text(encoding='utf-8'))['pictures'][0]
        self.assertEqual(cat_v3['version'], 3)
        self.assertEqual(cat_v3['revision'], 3)
        self.assertEqual(cat_v3['layoutVersion'], 2)
        self.assertFalse((sd / cat_v2['regions']['path']).exists())
        self.assertTrue((sd / cat_v3['regions']['path']).is_file())

        # 4. Manual version bump (3 -> 5) without changing assets -> emits v5 files & manifest
        lib = self.catalog.state()['library']
        lib[0]['version'] = 5
        self.catalog.save_library(lib)
        self.catalog.push_data()
        cat_v5 = json.loads((sd / 'catalog.json').read_text(encoding='utf-8'))['pictures'][0]
        self.assertEqual(cat_v5['version'], 5)
        self.assertIn('_v5_', cat_v5['regions']['path'])
        self.assertFalse((sd / cat_v3['regions']['path']).exists())

        # 5. sync_versions_manifest_from_catalog regenerates versions.json if missing
        (sd / 'versions.json').unlink()
        rebuilt = sync_versions_manifest_from_catalog(sd)
        self.assertIsNotNone(rebuilt)
        self.assertEqual(rebuilt['pictures'], [{'id': 'cat_bytes', 'version': 5}])
        self.assertTrue((sd / 'versions.json').is_file())

        # 6. Mirror store with stale v1 local content pulls v5 and overwrites stale files
        mirror.pull_data(source='local')
        m_pic = mirror.state()['library'][0]
        self.assertEqual(m_pic['version'], 5)
        self.assertEqual(m_pic['regionCount'], 6)

    def test_batch_builder_version_sync_and_versions_json(self):
        import batch_builder

        src_dir = self.root / 'TabLibrary'
        theme_dir = src_dir / 'meal'
        theme_dir.mkdir(parents=True)
        sd = self.fc_root / 'ServerData' / 'Pictures'
        local_cat = self.data_dir / 'remote_catalog'
        local_cat.mkdir(parents=True, exist_ok=True)
        (local_cat / 'working.json').write_text(json.dumps({'has_working': True, 'library': [], 'tagTranslations': []}), encoding='utf-8')

        (theme_dir / 'pho_01_colored_final.png').write_bytes(make_colored_png((200, 200)))
        (theme_dir / 'pho_01_line_final.png').write_bytes(make_transparent_line_png((200, 200)))

        # Create legacy r3 dir to ensure batch_builder cleans it
        legacy_r3 = sd / 'pictures' / 'meal_pho_01_bytes' / 'r3'
        legacy_r3.mkdir(parents=True)
        (legacy_r3 / 'color.jpg').write_bytes(b'old')

        # Run 1 -> v1
        items = batch_builder.scan_source_items(src_dir)
        self.assertEqual(len(items), 1)
        prev_map = batch_builder.load_previous_catalog_map(sd)
        items[0]['prev_entry'] = prev_map.get(items[0]['picture_id'].lower())
        res1 = batch_builder.process_single_picture(items[0], server_data_dir=sd, local_catalog_dir=local_cat)
        batch_builder.update_catalogs([res1], server_data_dir=sd, local_catalog_dir=local_cat)

        self.assertEqual(res1['version'], 1)
        self.assertFalse(legacy_r3.exists())
        self.assertTrue((sd / res1['regions']['path']).is_file())
        ver1 = json.loads((sd / 'versions.json').read_text(encoding='utf-8'))
        self.assertEqual(ver1['pictures'], [{'id': 'meal_pho_01_bytes', 'version': 1}])

        # Run 2 (unchanged) -> deterministic gzip + jpg keeps version == 1
        items2 = batch_builder.scan_source_items(src_dir)
        prev_map2 = batch_builder.load_previous_catalog_map(sd)
        items2[0]['prev_entry'] = prev_map2.get(items2[0]['picture_id'].lower())
        res2 = batch_builder.process_single_picture(items2[0], server_data_dir=sd, local_catalog_dir=local_cat)
        batch_builder.update_catalogs([res2], server_data_dir=sd, local_catalog_dir=local_cat)
        self.assertEqual(res2['version'], 1)
        self.assertEqual(res2['revision'], 1)

        # Run 3 (modified colored image) -> version bumps to 2 and cleans v1 files
        im_mod = Image.new('RGBA', (200, 200), (240, 200, 180, 255))
        ImageDraw.Draw(im_mod).rectangle((30, 30, 170, 170), fill=(210, 60, 80, 255), outline=(20, 20, 20, 255), width=6)
        (theme_dir / 'pho_01_colored_final.png').write_bytes(png_bytes(im_mod))

        items3 = batch_builder.scan_source_items(src_dir)
        prev_map3 = batch_builder.load_previous_catalog_map(sd)
        items3[0]['prev_entry'] = prev_map3.get(items3[0]['picture_id'].lower())
        res3 = batch_builder.process_single_picture(items3[0], server_data_dir=sd, local_catalog_dir=local_cat)
        batch_builder.update_catalogs([res3], server_data_dir=sd, local_catalog_dir=local_cat)

        self.assertEqual(res3['version'], 2)
        self.assertFalse((sd / res1['color']['path']).exists())
        self.assertTrue((sd / res3['color']['path']).is_file())
        ver3 = json.loads((sd / 'versions.json').read_text(encoding='utf-8'))
        self.assertEqual(ver3['pictures'], [{'id': 'meal_pho_01_bytes', 'version': 2}])
        work3 = json.loads((local_cat / 'working.json').read_text(encoding='utf-8'))
        self.assertEqual(work3['library'][0]['version'], 2)
