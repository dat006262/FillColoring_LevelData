# Kiến Trúc & Guardrails Kỹ Thuật Khi Tạo Tranh Hàng Loạt

Tài liệu tham chiếu chi tiết dành cho agent khi xử lý các tình huống đặc biệt hoặc gỡ lỗi sâu trong pipeline tạo tranh.

---

## 1. Danh mục Tag chuẩn trong `Library` (`tagTranslations`)

Luôn giữ đúng chữ hoa/thường để khớp bản dịch đa ngôn ngữ trong game:

| Tag chuẩn trong `catalog.json` | Tiền tố `slug` gợi ý | Lưu ý đặc biệt |
| :--- | :--- | :--- |
| `animal` | `animal` | **Chứa `animal_2_bytes` (tranh tutorial mặc định ở vị trí `#0` — cấm xóa!)** |
| `anime` | `anime` | Viết thường |
| `Food` | `food` | **Chữ `F` viết hoa** (`Food`) |
| `mandala` | `mandala` | Viết thường |
| `manimal` | `manimal` | Mandala + Animal, viết thường |
| `meal` | `meal` | Viết thường |
| `movie` | `movie` | Tránh tên nhân vật bản quyền để không vướng bộ lọc nội dung AI Studio |
| `nature` | `nature` | Viết thường |
| `robot` | `robot` | Viết thường |
| `rose` | `rose` | Viết thường |
| `school` | `school` | Viết thường (người dùng đôi khi gõ nhầm `schooll` -> chuẩn hóa về `school`) |
| `trend` | `trend` | Viết thường |
| `vehicle` | `vehicle` | Viết thường |
| `village` | `village` | Viết thường |

---

## 2. Xóa tranh theo chủ đề an toàn (Không làm hỏng `Daily` & `Explore`)

- Khi xóa tranh của một chủ đề khỏi `Library`, chỉ loại bỏ mục đó khỏi mảng `library` (qua `POST /api/catalog/library/save`).
- Các bức tranh cũ nếu vẫn đang được tham chiếu bởi `Daily` hoặc `Explore` sẽ tự động được `catalog.py -> push_data()` xuất vào `catalog.json` với cờ `"inLibrary": false` để không làm gãy lịch Daily hoặc album Explore.
- Riêng **`animal_2_bytes`** phải luôn giữ `"inLibrary": true`, `"version": 1`, ở đầu danh sách `library` để khớp với `Assets/Resources/PictureLibrary.asset` và `GameplayRuntimeSettings.Tutorial.cs`.

---

## 3. Lưu ý môi trường Windows & Chrome Extension (`FillColoring Browser Bridge`)

1. **Khởi chạy tiến trình nền tách rời (`Win32_Process.Create`):**
   - Mọi tiến trình con sinh trực tiếp từ shell thông thường sẽ bị đóng khi lệnh kết thúc. Khi cần mở mới hoặc khởi động lại `level-tool/server.py` hay `chrome.exe`, luôn khởi chạy qua WMI `Invoke-CimMethod -ClassName Win32_Process -MethodName Create` (đã tích hợp sẵn trong `--ensure-server` của `create_paintings.py`).
2. **Đổi phiên tài khoản Google trên Chrome (`/u/<N>/`):**
   - Mỗi tài khoản đăng nhập trên Chrome tương ứng một chỉ số `/u/0/`, `/u/1/`, `/u/2/`, `/u/4/`...
   - Cả 3 URL trong cài đặt Studio phải trỏ cùng một phiên `/u/<N>/`:
     - `aistudio_origin_url`: `https://aistudio.google.com/u/<N>/prompts/new_chat`
     - `aistudio_url`: `https://aistudio.google.com/u/<N>/prompts/new_chat`
     - `browser_url`: `https://gemini.google.com/u/<N>/app`
3. **Cơ chế chọn Model trên Google AI Studio:**
   - AI Studio hỗ trợ chọn model trực tiếp qua query string `https://aistudio.google.com/u/<N>/prompts/new_chat?model=<model_id>` **và** qua bảng `Model selection` → `Images` trong `aistudio.js` (`v1.2.30+`).
   - Mỗi model ảnh (`gemini-nano-banana-2.1`, `gemini-nano-banana-3`, `gemini-3.1-flash-image`, `gemini-3.1-flash-lite-image`) có hạn mức miễn phí ~100 request/ngày/tài khoản (~48–50 tranh/model, tổng ~400 request ≈ ~200 tranh/ngày trên một tài khoản Google).
4. **Nạp lại mã Chrome Extension khi sửa file `.js`:**
   - Chrome cache mã unpacked extension cho tới khi bấm **Reload 🔄** tại `chrome://extensions`. Sau khi Reload, nếu đổi `agent` UUID mới trong vòng 90 giây, khởi động lại `server.py` để nhận phiên kết nối mới ngay lập tức mà không cần chờ hết timeout 90 giây.
