---
name: screen-scanner
description: >-
  Chủ động chụp và quét màn hình tab trình duyệt Chrome (Google AI Studio, Gemini, Canva, FillColoring Studio) hoặc cửa sổ Windows để tự quan sát trạng thái UI, tự chẩn đoán lỗi và sửa code trực tiếp mà không cần nhờ người dùng chụp màn hình. Kích hoạt ngay khi tiến trình tự động hóa UI bị treo, báo lỗi bất thường, không tìm thấy phần tử/ảnh, hoặc khi người dùng yêu cầu kiểm tra màn hình hiện tại.
---

# Screen Scanner — Tự Động Chụp & Chẩn Đoán Giao Diện Không Cần Nhờ Người Dùng

Skill này cho phép agent **tự chụp ảnh giao diện thực tế** thông qua hai tầng:
1. **Chrome Bridge Capture (`screen-scan-v1`, mặc định & ưu tiên số 1):** Gọi `chrome.tabs.captureVisibleTab` ngay từ tiện ích **FillColoring Browser Bridge (`v1.2.28+`)** qua server cục bộ `http://127.0.0.1:8765/api/browser/capture` (hoặc lấy ảnh chụp tự động ngay thời điểm xảy ra lỗi qua `/api/browser/last-screenshot`). Hoạt động **100% cả trong shell nền không có GUI desktop lẫn khi Chrome nằm ở Virtual Desktop khác**.
2. **Win32 DPI-Aware Fallback (`PrintWindow` / `CopyFromScreen`):** Dự phòng cho cửa sổ ứng dụng desktop khi chạy trong phiên Windows tương tác trực tiếp.

> **Nguyên tắc bắt buộc:** Khi tự động hóa trình duyệt (AI Studio, Gemini, Canva, FillColoring Studio) gặp lỗi, đứng tiến trình, hoặc không nhận được phần tử/ảnh mong đợi, **TUYỆT ĐỐI không nhờ người dùng chụp màn hình** khi chưa tự chạy `capture_screen.ps1` và đọc ảnh bằng `read_file`.

---

## 1. Cách gọi Script chụp màn hình

Script: [capture_screen.ps1](./scripts/capture_screen.ps1)

Luôn xuất ảnh vào thư mục `scratch/` trong `<Artifact Directory Path>` của cuộc hội thoại hiện tại để không tạo file rác trong git workspace.

### A. Chụp trực tiếp tab đang mở / đang treo trên Chrome (Mặc định `-Mode Auto`)
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "f:\noichuagit\FillColoring_LevelData\.agent\skills\screen-scanner\scripts\capture_screen.ps1" -OutputPath "<ArtifactDir>\scratch\live_scan.png"
```

### B. Lấy ảnh chụp tự động tại đúng thời điểm xảy ra lỗi gần nhất (`-Mode LastError`)
*(Mỗi khi `aistudio.js`, `gemini.js` hoặc `canva.js` báo lỗi, `background.js v1.2.28+` tự động chụp lại tab trước khi đóng và gửi về server).*
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "f:\noichuagit\FillColoring_LevelData\.agent\skills\screen-scanner\scripts\capture_screen.ps1" -Mode LastError -OutputPath "<ArtifactDir>\scratch\last_error_scan.png"
```

---

## 2. Quy trình tự xử lý khép kín (Scan → Inspect → Fix → Resume)

1. **Chụp giao diện:** Chạy `capture_screen.ps1` lấy file PNG về `<ArtifactDir>\scratch\...`.
2. **Đọc ảnh bằng `read_file`:** Quan sát trực tiếp toàn bộ thông báo, popup, trạng thái nút `Run`/`Stop`, model đang chọn, tài khoản đang đăng nhập, hoặc ảnh kết quả mà DOM lọc sót.
3. **Sửa lỗi & kiểm thử:** Cập nhật selector/logic trong mã nguồn (`aistudio.js`, `gemini.js`, `canva.js`, `core.py`...), chạy `node --test` / `unittest` để xác nhận không hồi quy.
4. **Tiếp tục công việc:** Tự chạy tiếp bước đang dở mà không làm gián đoạn người dùng. Chỉ báo người dùng khi cần quyết định thuộc quyền người dùng (ví dụ: hết hạn mức ngày cần đổi tài khoản, đăng nhập mật khẩu/2FA, hoặc CAPTCHA).
