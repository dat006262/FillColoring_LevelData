---
name: aistudio-quota-switcher
description: >-
  Tự động phát hiện lỗi hết hạn mức (Quota exceeded, Daily limit, Rate limit, Resource exhausted) trên Google AI Studio và chuyển ngay sang model tạo ảnh khác chưa hết quota (Nano Banana 3, Nano Banana 2.1, Nano Banana 2, Nano Banana 2 Lite...) trên cùng tài khoản để tiếp tục tạo tranh gốc (Bước 1) và tô màu (Bước 4) không bị gián đoạn. Kích hoạt khi AI Studio báo hết quota model hoặc khi người dùng yêu cầu đổi/xoay vòng model tạo ảnh.
---

# AI Studio Quota Model Switcher — Tự Động Chuyển Model Ảnh Khi Hết Quota

Mỗi tài khoản Google trên **Google AI Studio** có hạn mức theo ngày riêng biệt cho **từng model tạo ảnh** trong nhóm **Images** (~100 lượt/model/ngày). Khi một model chạm ngưỡng `Quota exceeded` / `You've reached your daily limit for this model`, các model tạo ảnh khác trên cùng tài khoản vẫn còn nguyên hạn mức.

Skill này kết hợp với `level-tool/core.py`, `level-tool/browser_bridge.py` và `level-tool/chrome-extension/aistudio.js` để **tự động xoay vòng sang model ảnh kế tiếp chưa hết quota** mà không cần đổi tài khoản hay chờ reset hạn mức ngày.

---

## 1. Danh sách Model Tạo Ảnh (Nhóm `Images` trên Google AI Studio)

Thứ tự ưu tiên mặc định (`AISTUDIO_IMAGE_MODELS` trong [core.py](../../../level-tool/core.py)):

| Thứ tự | Tên hiển thị trên AI Studio | Mã Model (`model_id`) | Ghi chú |
| :---: | :--- | :--- | :--- |
| **1** | **Nano Banana 2.1** | `gemini-nano-banana-2.1` | Model mặc định chất lượng cao, giữ nét ổn định |
| **2** | **Nano Banana 3** (`New`) | `gemini-nano-banana-3` | Thế hệ mới, kiểm soát không gian & vùng màu sắc nét |
| **3** | **Nano Banana 2** | `gemini-3.1-flash-image` | Gemini 3.1 Flash Image tốc độ nhanh, màu phẳng rõ |
| **4** | **Nano Banana 2 Lite** | `gemini-3.1-flash-lite-image` | Gemini 3.1 Flash Lite Image nhẹ, tối ưu chạy số lượng lớn |

*(Ngoài 4 model chuẩn trên, tiện ích `aistudio.js` còn hỗ trợ quét trực tiếp tab `Images` trong bảng `Model selection` của AI Studio nếu có model ảnh mới xuất hiện).*

---

## 2. Cơ chế tự động chuyển Model 2 tầng

1. **Tầng Điều phối & Lưu vết (`core.py` + `browser_bridge.py`):**
   - Lưu `aistudio_model` đang hoạt động và bảng `aistudio_exhausted_models` theo từng phiên tài khoản (`<email_hoặc_/u/N>:<model_id>` → `reset_timestamp`) trong `settings.json`.
   - Tự động gắn tham số `?model=<aistudio_model>` vào URL `new_chat` của AI Studio và truyền `model` + `exhausted_models` xuống payload của Chrome Extension.
   - Khi gặp lỗi khớp `AISTUDIO_QUOTA_EXCEEDED` (`Quota exceeded`, `daily limit`, `reached your rate/daily limit`, `resource has been exhausted`, `select a different model`):
     1. Tự động đọc thời gian reset từ thông báo lỗi (ví dụ `resets in 3 hours, 38 minutes`; mặc định `2 giờ` nếu không ghi rõ).
     2. Đánh dấu model vừa lỗi vào `aistudio_exhausted_models` của tài khoản hiện tại.
     3. Chuyển ngay `aistudio_model` sang model kế tiếp chưa hết quota trong `AISTUDIO_IMAGE_MODELS` và lưu vào `settings.json` (để các bức tranh tiếp theo dùng thẳng model mới, không tốn lượt thử lại vào model đã hết quota).
     4. Chạy lại ngay bước hiện tại (`origin` hoặc `color`) với model mới.
   - Chỉ khi **tất cả** các model ảnh trong danh sách đều đã hết quota trên tài khoản hiện tại, hệ thống mới dừng và báo hết toàn bộ model (hoặc chuyển sang Gemini Web nếu `aistudio_fallback_gemini = True`).

2. **Tầng Giao diện Google AI Studio (`aistudio.js` → `ensureModelSelected`):**
   - Trước khi đính kèm ảnh hoặc nhấn nút **Run**, `aistudio.js` đọc thẻ model đang chọn trong khung **Run settings** bên phải.
   - Nếu model đang chọn khác với `task.model` (hoặc nằm trong danh sách `exhausted_models`):
     1. Tự mở bảng **Model selection** từ khung **Run settings** (mở nút `Run settings` trước nếu khung đang thu gọn).
     2. Nhấn chip lọc **`Images`** để chỉ hiển thị model sinh/chỉnh sửa ảnh.
     3. Tìm thẻ chứa đúng mã `task.model` (nếu danh sách dài sẽ gõ mã model vào ô `Search for a model or agent`), click chọn model đó và đóng bảng `Model selection`.
     4. Xác nhận khung **Run settings** đã đổi sang model mới rồi mới gửi prompt và bấm **Run**.

---

## 3. Công cụ CLI kiểm tra / chuyển Model thủ công

Script tiện ích: [switch_aistudio_model.py](./scripts/switch_aistudio_model.py)

```powershell
$py = "C:\Users\ADMIN\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"

# Xem model đang dùng và danh sách model đã hết quota / còn khả dụng
& $py "f:\noichuagit\FillColoring_LevelData\.agent\skills\aistudio-quota-switcher\scripts\switch_aistudio_model.py" --status

# Xoay ngay sang model ảnh kế tiếp chưa hết quota
& $py "f:\noichuagit\FillColoring_LevelData\.agent\skills\aistudio-quota-switcher\scripts\switch_aistudio_model.py" --next

# Chỉ định cứng một model cụ thể (ví dụ Nano Banana 3)
& $py "f:\noichuagit\FillColoring_LevelData\.agent\skills\aistudio-quota-switcher\scripts\switch_aistudio_model.py" --set gemini-nano-banana-3

# Xóa danh sách model bị đánh dấu hết quota (khi vừa đổi tài khoản hoặc qua giờ reset)
& $py "f:\noichuagit\FillColoring_LevelData\.agent\skills\aistudio-quota-switcher\scripts\switch_aistudio_model.py" --reset-quota
```

---

## 4. Quy tắc phối hợp khi chạy Batch lớn (100+ tranh)

- Giữ `aistudio_auto_switch_model = True` để khi một model chạm trần ~100 request/ngày, tiến trình tự động lướt sang các model còn lại (`Nano Banana 2.1` → `Nano Banana 3` → `Nano Banana 2` → `Nano Banana 2 Lite` ≈ ~400 request/ngày/tài khoản).
- Mỗi lần chuyển model đều được ghi nhận vào `aistudio_attempts` (`model`, `switched_to_model`, `error`) để nhật ký batch theo dõi minh bạch từng model đã sử dụng và lý do chuyển đổi.
- Nếu tất cả 4 model ảnh trên tài khoản hiện tại đều báo hết quota sau khi đã xoay vòng và thử lại theo quy định, mới dừng tiến trình hoặc yêu cầu đổi sang tài khoản Google khác.
