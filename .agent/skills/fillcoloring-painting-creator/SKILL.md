---
name: fillcoloring-painting-creator
description: >-
  Tự động tạo tranh tô màu đơn lẻ hoặc hàng loạt theo chủ đề từ đầu đến cuối (5 bước AI Studio -> Canva -> Gemini Patch -> AI Studio Color -> Xóa nền, biên dịch file .bytes + thumbnail 256x256, gắn vào Library/Explore, PUSH sang ServerData/Pictures và deploy lên Firebase Hosting). Sử dụng skill này mỗi khi người dùng yêu cầu tạo tranh mới, tạo bộ level theo chủ đề, thay thế/dọn tranh trong Library, hoặc xuất bản tranh mới lên game FillColoring.
---

# FillColoring Painting Creator — Quy Trình Tạo & Xuất Bản Tranh Tái Sử Dụng

Skill chuẩn hóa toàn bộ quy trình tự động tạo tranh tô màu hoàn chỉnh từ prompt chữ đến dữ liệu `.bytes` chạy trực tiếp trong game Unity và trên Firebase Hosting (`https://coloruniverse-baa07.web.app`).

---

## 1. Quy tắc an toàn bắt buộc trước khi chạy

1. **Bảo vệ tuyệt đối tranh Tutorial mặc định (`animal_2_bytes`):**
   - Trong Unity (`GameplayRuntimeSettings.Tutorial.cs` & `PictureLibrary.asset`), `animal_2_bytes` là tranh hướng dẫn mở đầu tiên khi người chơi mới vào game (`firstTutorialPictureId = "animal_2_bytes"`).
   - **TUYỆT ĐỐI KHÔNG xóa `animal_2_bytes`** khỏi `Library` khi dọn chủ đề `animal` hay làm mới danh mục. Script [create_paintings.py](./scripts/create_paintings.py) đã tự động khóa bảo vệ `animal_2_bytes`.
2. **Đúng chữ hoa/thường của Tag (`tagTranslations`):**
   - Tag trong `Library` phân biệt hoa/thường theo `tagTranslations` của game (ví dụ: **`Food`** viết hoa chữ `F`, trong khi `animal`, `anime`, `mandala`, `manimal`, `meal`, `movie`, `nature`, `vehicle`, `village`, `school`, `trend`, `rose`, `robot` viết thường). Script sẽ tự đối chiếu và chuẩn hóa theo `tagTranslations`.
3. **Không hỏi người dùng chụp màn hình & tự xoay vòng Model khi hết Quota:**
   - Kết hợp tự động với [aistudio-quota-switcher](../aistudio-quota-switcher/SKILL.md) (xoay vòng `gemini-nano-banana-2.1` → `gemini-nano-banana-3` → `gemini-3.1-flash-image` → `gemini-3.1-flash-lite-image`) và [screen-scanner](../screen-scanner/SKILL.md) khi cần chẩn đoán giao diện Chrome.
   - Chi tiết kỹ thuật sâu xem tại [guardrails-and-internals.md](./references/guardrails-and-internals.md).

---

## 2. Chuẩn viết Prompt tạo tranh tô màu (1024 × 1024)

Mỗi bức tranh cần mô tả bố cục rõ ràng, mảng lớn, không có chữ, kèm hậu tố chuẩn để Bước 2 (Canva Line) và Bước 6 (`.bytes` Region Builder) tách vùng sạch, ít màu lẻ:

```text
<Mô tả chủ thể chính + bối cảnh rõ nét, ít chi tiết vụn>. Square 1024x1024, clean bold closed black outlines, bright vivid flat colors, cel shading, large clear coloring regions, no text.
```

Mẫu khai báo nhiều chủ đề xem tại [sample_batch_spec.json](./examples/sample_batch_spec.json).

---

## 3. Các lệnh chạy chuẩn bằng `create_paintings.py`

Script chính: [create_paintings.py](./scripts/create_paintings.py)

```powershell
$py = "C:\Users\ADMIN\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
$script = "f:\noichuagit\FillColoring_LevelData\.agent\skills\fillcoloring-painting-creator\scripts\create_paintings.py"
```

### Bước A — Kiểm tra trước khi chạy (`--dry-run`)
Luôn chạy `--dry-run` đầu tiên để xác nhận Studio Server (`127.0.0.1:8765`), kết nối Chrome Extension, tài khoản Google, chuẩn hóa tên Tag và sự tồn tại của `animal_2_bytes`:
```powershell
& $py -u $script --tag "rose" --prompt "A blooming red rose in a glass vase" --dry-run
```

### Bước B1 — Tạo nhanh vài bức tranh cho 1 chủ đề từ CLI
```powershell
& $py -u $script `
  --tag "rose" `
  --slug "rose" `
  --prompt "A single blooming red rose with dewdrops and green leaves" `
  --prompt "A cozy woven basket filled with pink and yellow garden roses" `
  --state "<ArtifactDir>\scratch\rose_state.json" `
  --report "f:\noichuagit\FillColoring_LevelData\doc\rose-batch-log.md"
```

### Bước B2 — Chạy Batch lớn nhiều chủ đề (kèm dọn tag cũ & tự resume)
1. Tạo file JSON danh sách prompts trong `<ArtifactDir>\scratch\prompts_spec.json` theo mẫu [sample_batch_spec.json](./examples/sample_batch_spec.json).
2. Khởi chạy (nếu bị ngắt giữa chừng, chạy lại đúng lệnh này sẽ **tự nối tiếp từ đúng bức tranh và đúng bước đang dở** nhờ `--state`):
```powershell
& $py -u $script `
  --spec "<ArtifactDir>\scratch\prompts_spec.json" `
  --prune-tags "animal,Food" `
  --state "<ArtifactDir>\scratch\batch_state.json" `
  --report "f:\noichuagit\FillColoring_LevelData\doc\batch-log.md" `
  --screenshot-dir "<ArtifactDir>\scratch\error_scans" `
  --max-retries 2 `
  --push-every 5
```
*(Nếu người dùng yêu cầu deploy luôn sau khi tạo xong, thêm cờ `--deploy`; hoặc đổi tài khoản Google bằng `--account-email "user@gmail.com" --account-index 4`).*

---

## 4. Quy trình nghiệm thu sau khi hoàn tất

Trước khi báo cáo hoàn thành cho người dùng, luôn kiểm tra đủ 4 tiêu chí từ `/api/catalog/state`:
1. `missingFileByteIds == []` và `missingColorIds == []` (100% tranh có đủ `.bytes`, `color.jpg`, `thumbnail.jpg`).
2. `animal_2_bytes` vẫn nằm trong `Library` (`inLibrary: true`, `version: 1`).
3. Đã chạy `PUSH` sang `F:\noichuagit\FillColoring\ServerData\Pictures` với `skipped == []`.
4. Nếu có yêu cầu **Deploy Firebase Hosting**: xác nhận `https://coloruniverse-baa07.web.app/versions.json` khớp `catalogRevision` mới nhất và tải thử `HTTP 200` bộ 3 file (`regions.bytes`, `color.jpg`, `thumbnail.jpg`) của tranh mới.
