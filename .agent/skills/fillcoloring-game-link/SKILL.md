---
name: fillcoloring-game-link
description: Liên kết FillColoring Studio (project này, publisher dữ liệu tranh lên Firebase Hosting coloruniverse-baa07) với project game Unity F:\noichuagit\FillColoring (đọc tranh lúc chạy). Dùng trước khi PUSH/Deploy, xóa tranh, sửa lịch Daily/Explore, đổi định dạng catalog.json/versions.json/daily.json/explore.json hoặc .bytes.
---

# Liên kết với game FillColoring

Hợp đồng dữ liệu đầy đủ, quy trình và bẫy đã biết nằm ở skill chuẩn bên repo game:
`F:\noichuagit\FillColoring\.codex\skills\fillcoloring-leveldata-link\SKILL.md` — **đọc file đó trước khi làm**.

Tóm tắt bắt buộc:
1. Project này là **publisher duy nhất**: Pull → sửa (Theme/Daily/Catalog) → PUSH vào `F:\noichuagit\FillColoring\ServerData\Pictures` → kiểm tra → Deploy. Không để Unity `RemoteDataManager` PUSH song song (cả hai ghi đè toàn bộ `catalog.json`).
2. Trước khi deploy, chạy kiểm tra hợp đồng (chỉ đọc) và dừng nếu FAIL:
   ```powershell
   powershell -ExecutionPolicy Bypass -File F:\noichuagit\FillColoring\.codex\skills\fillcoloring-leveldata-link\scripts\check_contract.ps1 -CompareLive
   ```
3. ID bị bỏ khỏi `catalog.json` ⇒ game **xóa hẳn** tranh đó trên máy người chơi. (`animal_2_bytes` đã ngừng dùng làm tutorial và đã xóa khỏi server).
4. Deploy chỉ site dữ liệu: `cd F:\noichuagit\FillColoring; firebase deploy --only hosting:coloruniverse-baa07 --project coloruniverse-baa07` (`catalog.py` hiện dùng `--only hosting`, deploy cả site `coloruniverse-site`).
5. Không đổi `schemaVersion`/`formatVersion`/layout `.bytes` khi game chưa phát hành bản hỗ trợ.
