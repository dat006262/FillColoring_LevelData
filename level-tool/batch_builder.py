"""Batch generator for TabLibrary levels into FillColoring ServerData & local RemoteCatalog."""
from __future__ import annotations

import concurrent.futures
import datetime
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

# Ensure level-tool directory is in sys.path
TOOL_DIR = Path(__file__).resolve().parent
if str(TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(TOOL_DIR))

from catalog import encode_color_jpg, encode_thumbnail_jpg, gzip_bytes, sha256_hex
from level_creator import LevelCreatorSettings, generate_level_bytes

SOURCE_DIR = Path(r"F:\noichualevelData\ColorUniverse\TabLibrary")
SERVER_DATA_DIR = Path(r"F:\noichuagit\FillColoring\ServerData\Pictures")
LOCAL_CATALOG_DIR = Path(r"F:\noichuagit\FillColoring_LevelData\level-tool\data\remote_catalog")
DEFAULT_LINE_THRESHOLD = 70
TARGET_REVISION = 3

NEW_TAG_TRANSLATIONS = [
    {
        "tag": "meal",
        "translations": [
            {"lang": "EN", "text": "Meals"},
            {"lang": "VN", "text": "Bữa ăn"},
            {"lang": "CN_s", "text": "餐点"},
            {"lang": "CN_t", "text": "餐點"},
            {"lang": "FR", "text": "Repas"},
            {"lang": "DE", "text": "Mahlzeiten"},
            {"lang": "ID", "text": "Makanan"},
            {"lang": "JP", "text": "食事"},
            {"lang": "KR", "text": "식사"},
            {"lang": "PT_BR", "text": "Refeições"},
            {"lang": "RU", "text": "Еда"},
            {"lang": "ES_ES", "text": "Comidas"},
        ],
    },
    {
        "tag": "vehicle",
        "translations": [
            {"lang": "EN", "text": "Vehicles"},
            {"lang": "VN", "text": "Phương tiện"},
            {"lang": "CN_s", "text": "交通工具"},
            {"lang": "CN_t", "text": "交通工具"},
            {"lang": "FR", "text": "Véhicules"},
            {"lang": "DE", "text": "Fahrzeuge"},
            {"lang": "ID", "text": "Kendaraan"},
            {"lang": "JP", "text": "乗り物"},
            {"lang": "KR", "text": "탈것"},
            {"lang": "PT_BR", "text": "Veículos"},
            {"lang": "RU", "text": "Транспорт"},
            {"lang": "ES_ES", "text": "Vehículos"},
        ],
    },
    {
        "tag": "village",
        "translations": [
            {"lang": "EN", "text": "Village"},
            {"lang": "VN", "text": "Làng quê"},
            {"lang": "CN_s", "text": "乡村"},
            {"lang": "CN_t", "text": "鄉村"},
            {"lang": "FR", "text": "Village"},
            {"lang": "DE", "text": "Dorf"},
            {"lang": "ID", "text": "Pedesaan"},
            {"lang": "JP", "text": "村"},
            {"lang": "KR", "text": "마을"},
            {"lang": "PT_BR", "text": "Vila"},
            {"lang": "RU", "text": "Деревня"},
            {"lang": "ES_ES", "text": "Aldea"},
        ],
    },
]


def scan_source_items(source_dir: Path) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for theme_dir in sorted(source_dir.iterdir()):
        if not theme_dir.is_dir():
            continue
        theme = theme_dir.name.strip().lower()
        for color_f in sorted(theme_dir.glob("*_colored_final.png")):
            line_f = color_f.parent / color_f.name.replace("_colored_final.png", "_line_final.png")
            if not line_f.is_file():
                print(f"[WARN] Missing line_final for: {color_f.name}", flush=True)
                continue

            stem = color_f.stem
            if stem.endswith("_picture_colored_final"):
                prefix = stem[:-len("_picture_colored_final")]
            elif stem.endswith("_colored_final"):
                prefix = stem[:-len("_colored_final")]
            else:
                prefix = stem

            clean_prefix = re.sub(r"[^A-Za-z0-9_-]+", "_", prefix).strip("_-").lower()
            picture_id = f"{theme}_{clean_prefix}_bytes"

            items.append({
                "theme": theme,
                "prefix": prefix,
                "picture_id": picture_id,
                "color_path": str(color_f),
                "line_path": str(line_f),
                "source_theme_dir": str(theme_dir),
            })
    return items


def process_single_picture(item: dict[str, str]) -> dict:
    theme = item["theme"]
    prefix = item["prefix"]
    picture_id = item["picture_id"]
    color_path = Path(item["color_path"])
    line_path = Path(item["line_path"])
    source_theme_dir = Path(item["source_theme_dir"])

    t0 = time.time()
    color_bytes = color_path.read_bytes()
    line_bytes = line_path.read_bytes()

    # 1. Generate regions.bytes with default line_threshold = 70
    settings = LevelCreatorSettings(line_threshold=DEFAULT_LINE_THRESHOLD)
    res = generate_level_bytes(
        color_bytes,
        line_bytes,
        settings,
        source_file=color_path.name,
    )
    raw_level_bytes = res["bytes"]
    gz_level_bytes = gzip_bytes(raw_level_bytes)
    width = res["width"]
    height = res["height"]
    region_count = res["regionCount"]
    color_count = res["colorCount"]

    # 2. Encode color.jpg and thumbnail.jpg
    color_jpg, _cw, _ch = encode_color_jpg(color_bytes, quality=85)
    thumb_jpg, _tw, _th = encode_thumbnail_jpg(line_bytes, max_size=256, quality=85)

    bytes_sha = sha256_hex(gz_level_bytes)
    color_sha = sha256_hex(color_jpg)
    thumb_sha = sha256_hex(thumb_jpg)

    # 3. Save to source directory (source backup)
    source_bytes_path = source_theme_dir / f"{prefix}_regions.bytes"
    source_bytes_path.write_bytes(gz_level_bytes)

    # 4. Save to ServerData/Pictures/pictures/{picture_id}/r{TARGET_REVISION}/ (clean older revisions)
    pic_base_dir = SERVER_DATA_DIR / "pictures" / picture_id
    if pic_base_dir.is_dir():
        for child in pic_base_dir.iterdir():
            if child.is_dir() and child.name != f"r{TARGET_REVISION}":
                shutil.rmtree(child, ignore_errors=True)

    rev_tag = f"r{TARGET_REVISION}"
    server_pic_dir = pic_base_dir / rev_tag
    server_pic_dir.mkdir(parents=True, exist_ok=True)
    (server_pic_dir / "color.jpg").write_bytes(color_jpg)
    (server_pic_dir / "thumbnail.jpg").write_bytes(thumb_jpg)
    (server_pic_dir / "regions.bytes").write_bytes(gz_level_bytes)

    # 5. Save to local remote_catalog/content/{picture_id}/
    local_pic_dir = LOCAL_CATALOG_DIR / "content" / picture_id
    local_pic_dir.mkdir(parents=True, exist_ok=True)
    (local_pic_dir / "color.jpg").write_bytes(color_jpg)
    (local_pic_dir / "thumbnail.jpg").write_bytes(thumb_jpg)
    (local_pic_dir / "regions.bytes").write_bytes(gz_level_bytes)

    dt = time.time() - t0

    return {
        "id": picture_id,
        "name": "",
        "revision": TARGET_REVISION,
        "layoutVersion": 1,
        "formatVersion": 1,
        "width": width,
        "height": height,
        "regionCount": region_count,
        "colorCount": color_count,
        "price": 0,
        "priceType": 0,
        "tags": [theme],
        "inLibrary": True,
        "color": {
            "path": f"pictures/{picture_id}/{rev_tag}/color.jpg",
            "size": len(color_jpg),
            "sha256": color_sha,
        },
        "thumbnail": {
            "path": f"pictures/{picture_id}/{rev_tag}/thumbnail.jpg",
            "size": len(thumb_jpg),
            "sha256": thumb_sha,
        },
        "regions": {
            "path": f"pictures/{picture_id}/{rev_tag}/regions.bytes",
            "size": len(gz_level_bytes),
            "sha256": bytes_sha,
        },
        "elapsed": dt,
    }


def update_catalogs(results: list[dict]) -> None:
    results_sorted = sorted(results, key=lambda x: x["id"])

    # 1. Update ServerData catalog.json
    server_catalog_path = SERVER_DATA_DIR / "catalog.json"
    if not server_catalog_path.is_file():
        raise FileNotFoundError(f"Not found: {server_catalog_path}")

    with open(server_catalog_path, "r", encoding="utf-8") as f:
        catalog_data = json.load(f)

    existing_trans_tags = {t.get("tag", "").lower(): t for t in catalog_data.get("tagTranslations", [])}
    for new_t in NEW_TAG_TRANSLATIONS:
        ntag = new_t["tag"].lower()
        if ntag not in existing_trans_tags:
            catalog_data.setdefault("tagTranslations", []).append(new_t)

    existing_pics = {p.get("id", "").lower(): i for i, p in enumerate(catalog_data.get("pictures", []))}
    added_count = 0
    updated_count = 0

    for item in results_sorted:
        entry = {
            "id": item["id"],
            "name": item["name"],
            "revision": item["revision"],
            "layoutVersion": item["layoutVersion"],
            "formatVersion": item["formatVersion"],
            "width": item["width"],
            "height": item["height"],
            "regionCount": item["regionCount"],
            "price": item["price"],
            "priceType": item["priceType"],
            "tags": item["tags"],
            "inLibrary": item["inLibrary"],
            "color": item["color"],
            "thumbnail": item["thumbnail"],
            "regions": item["regions"],
        }
        pid_lower = item["id"].lower()
        if pid_lower in existing_pics:
            catalog_data["pictures"][existing_pics[pid_lower]] = entry
            updated_count += 1
        else:
            catalog_data.setdefault("pictures", []).append(entry)
            added_count += 1

    catalog_data["revision"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S")

    tmp_path = server_catalog_path.with_suffix(".tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(catalog_data, f, ensure_ascii=False, indent=2)
    tmp_path.replace(server_catalog_path)
    print(f"[OK] ServerData catalog.json updated: {added_count} added, {updated_count} updated.", flush=True)

    # 2. Update local remote_catalog/working.json
    working_path = LOCAL_CATALOG_DIR / "working.json"
    if working_path.is_file():
        try:
            with open(working_path, "r", encoding="utf-8") as f:
                working_data = json.load(f)

            work_trans_tags = {t.get("tag", "").lower(): t for t in working_data.get("tagTranslations", [])}
            for new_t in NEW_TAG_TRANSLATIONS:
                ntag = new_t["tag"].lower()
                if ntag not in work_trans_tags:
                    working_data.setdefault("tagTranslations", []).append(new_t)

            lib_list = working_data.setdefault("library", [])
            existing_lib = {p.get("id", "").lower(): i for i, p in enumerate(lib_list)}
            for item in results_sorted:
                lib_entry = {
                    "id": item["id"],
                    "name": item["name"],
                    "priceType": item["priceType"],
                    "price": item["price"],
                    "cachedTextureWidth": item["width"],
                    "cachedTextureHeight": item["height"],
                    "tags": item["tags"],
                    "regionCount": item["regionCount"],
                    "fileByteName": "regions.bytes",
                    "revision": item["revision"],
                    "layoutVersion": item["layoutVersion"],
                    "formatVersion": item["formatVersion"],
                }
                pid_lower = item["id"].lower()
                if pid_lower in existing_lib:
                    lib_list[existing_lib[pid_lower]] = lib_entry
                else:
                    lib_list.append(lib_entry)

            working_data["has_working"] = True
            working_data["updated_at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

            work_tmp = working_path.with_suffix(".tmp")
            with open(work_tmp, "w", encoding="utf-8") as f:
                json.dump(working_data, f, ensure_ascii=False, indent=2)
            work_tmp.replace(working_path)
            print("[OK] Local working.json updated.", flush=True)
        except Exception as exc:
            print(f"[WARN] Failed to update working.json: {exc}", flush=True)


def main():
    items = scan_source_items(SOURCE_DIR)
    print(f"Discovered {len(items)} picture pairs across themes (lineThreshold={DEFAULT_LINE_THRESHOLD}):", flush=True)
    theme_counts: dict[str, int] = {}
    for it in items:
        theme_counts[it["theme"]] = theme_counts.get(it["theme"], 0) + 1
    for th, cnt in theme_counts.items():
        print(f"  - {th}: {cnt} pictures", flush=True)

    max_workers = min(18, os.cpu_count() or 4)
    print(f"\nStarting batch execution with {max_workers} parallel worker processes...\n", flush=True)

    results: list[dict] = []
    start_time = time.time()

    with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as executor:
        future_map = {executor.submit(process_single_picture, it): it for it in items}
        done_count = 0
        total = len(items)

        for future in concurrent.futures.as_completed(future_map):
            it = future_map[future]
            try:
                res = future.result()
                results.append(res)
                done_count += 1
                print(
                    f"[{done_count}/{total}] [{res['tags'][0]}] {res['id']}: "
                    f"{res['regionCount']} regions, {res['colorCount']} colors, "
                    f"gz={res['regions']['size']} B, in {res['elapsed']:.1f}s",
                    flush=True,
                )
            except Exception as exc:
                print(f"[ERROR] Failed processing {it['picture_id']}: {exc}", file=sys.stderr, flush=True)

    total_time = time.time() - start_time
    print(f"\nProcessing finished! Processed {len(results)}/{len(items)} items in {total_time:.1f}s.", flush=True)

    if results:
        print("\nUpdating ServerData & Local catalogs...", flush=True)
        update_catalogs(results)
        print("\nBatch build completed successfully!", flush=True)


if __name__ == "__main__":
    main()
