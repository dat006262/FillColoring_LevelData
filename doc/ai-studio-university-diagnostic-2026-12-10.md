# Điều tra AI Studio — university — 10/12/2026

## Kết quả quan sát trực tiếp

Tài khoản và cấu hình AI Studio đang dùng: chat mới `/u/2/prompts/new_chat`, model `gemini-nano-banana-2.1`, độ phân giải 1K. Không sử dụng API có phí.

| Lượt | Tranh | Thời gian (Asia/Saigon) | Kết quả |
| --- | --- | --- | --- |
| 1 | university_diagnostic_01_campus | 20:20:13–20:21:22 | AI Studio tạo ảnh gốc 1024×1024 thành công |
| 2 | university_diagnostic_02_library | 20:21:37–20:21:55 | Thất bại; trang báo model tạm không khả dụng |
| 3 | university_diagnostic_02_library, giữ nguyên prompt | 20:23:01–20:23:56 | AI Studio tạo ảnh gốc 1024×1024 thành công |
| 4 | university_diagnostic_03_graduation | 20:24:30–20:25:10 | AI Studio tạo ảnh gốc 1024×1024 thành công |

Thông báo trực tiếp trong câu trả lời của AI Studio ở lượt 2:

> Model isn't available right now. Please wait a minute and try again.

Giao diện ghi thời gian phản hồi lỗi 4.9 giây. Tiện ích chỉ lưu `AI Studio báo lỗi: Failed to generate`.

Tạm tắt Gemini fallback từ lượt 2 để lỗi không bị che bởi một ảnh thành công từ nhà cung cấp khác. Lượt 3 chạy lại sau khi lượt 2 kết thúc hơn một phút, cùng prompt và cấu hình, thành công bằng AI Studio. Điều này xác nhận lỗi tạm không khả dụng trong lần tái hiện; chưa xác định được nguyên nhân hạ tầng bên trong Google (tải, định tuyến, hạn mức nội bộ...). Không có bằng chứng lỗi nội dung chủ đề university.

## Đối chiếu 4 tranh robot trước đó

Metadata của robot_level_01_4027, robot_level_03_3396, robot_level_04_9482 và robot_level_05_7537 đều ghi fallback ở bước origin. Robot 03 và 05 còn fallback ở bước color. Tổng cộng 6/8 lượt AI Studio của 4 tranh này thất bại rồi Gemini hoàn thành thay. Vì vậy, hoàn thành pipeline không có nghĩa AI Studio không lỗi.

Các metadata cũ chỉ còn `Failed to generate`, không đủ kết luận chắc chắn cả 6 lượt đều cùng nguyên nhân với lỗi university vừa quan sát.

## Sửa khả năng chẩn đoán

- Giữ nguyên thông báo lỗi thay vì chỉ lấy cụm khớp regex.
- Nhận diện thông báo `Model isn't available…`.
- Ưu tiên phần giải thích cụ thể hơn thông báo chung `Failed to generate`.
- Thêm kiểm thử cho việc giữ nguyên nguyên nhân và ưu tiên lỗi cụ thể; 8 kiểm thử trong `test_aistudio_retry.js` đều qua.

Lần retry trong bảng trên được chủ động thực hiện để đối chứng. Sau yêu cầu tiếp theo của người dùng, đã thêm retry tự động tại server: chỉ khi AI Studio báo rõ model không khả dụng, chờ 60 giây rồi thử lại cùng prompt/ảnh một lần; nếu còn lỗi mới fallback sang Gemini khi tùy chọn này bật. Có thể hủy trong lúc chờ, và metadata lưu lịch sử các lần thử. Cơ chế này xử lý lỗi tạm thời, không sửa hạ tầng model phía Google.

## Kiểm tra bước tô màu và đầu ra

Tranh graduation chạy đủ 5 bước, hoàn tất lúc 20:27:16. Bước origin và color đều dùng `aistudio-browser`; bước vá nét dùng Gemini đúng quy trình, không phải fallback. Tổng cộng thử 5 lượt AI Studio: 4 thành công và 1 lỗi model không khả dụng (lượt lỗi đã được chạy lại thành công).

Đầu ra trong `output/`:

- `university_diagnostic_01_campus_colored_origin.png`
- `university_diagnostic_02_library_colored_origin.png`
- Bộ 5 ảnh `university_diagnostic_03_graduation_*`.

Đã xem ảnh sân trường và ảnh tô màu tốt nghiệp; ảnh đúng chủ đề, kích thước 1024×1024. Đây là kiểm tra chẩn đoán, chưa đóng gói hoặc thêm chủ đề vào Library, chưa deploy. Hai tranh đầu mới chạy bước tạo ảnh gốc.

Đã khôi phục `aistudio_fallback_gemini=true` sau thử nghiệm. Đã Reload FillColoring Browser Bridge trong Chrome và xác nhận thông báo “Đã tải lại”. Các kiểm thử mã đã qua; lần lỗi tái hiện được ghi trước khi bản sửa được nạp lại.

## Điều tra sâu nguồn gốc lỗi (tiếp tục sau commit `e8a039c`)

### 1. Tái hiện trực tiếp trên `university_retry_04_science_lab` (20:49:57)

Sau **22 phút 41 giây** không có bất kỳ request AI Studio nào (lượt trước kết thúc lúc `20:27:16`), lượt tạo ảnh gốc đầu tiên của `university_retry_04_science_lab` trên `https://aistudio.google.com/u/2/prompts/new_chat` vẫn thất bại sau `28.08s` (gồm 10s chờ popup chào mừng + ~3s tải trang + ~15s xử lý sau khi bấm Run).

Thông báo đầy đủ lấy trực tiếp từ snackbar của AI Studio:

> `Failed to generate content: service is unavailable. Please try again later.`

*(Chuỗi gốc DOM kèm chữ icon/nút Material: `error\nFailed to generate content: service is unavailable. Please try again later.\nclose`.)*

### 2. Phân tách nguyên nhân gốc (Google backend vs. mạng vs. extension)

- **Nguyên nhân chính — lỗi tạm không khả dụng (HTTP 503 / gRPC `UNAVAILABLE`) từ backend Google AI Studio cho model đang mở ở `new_chat` (`gemini-nano-banana-2.1`):**
  - Hai thông báo thực tế ghi nhận được (`Model isn't available right now. Please wait a minute and try again.` ở lượt 2 và `Failed to generate content: service is unavailable. Please try again later.` ở lượt 4) đều là lỗi quá tải / thiếu capacity tạm thời từ máy chủ Google.
  - Việc lượt 4 lỗi ngay trên request đầu tiên sau 22 phút nghỉ cho thấy đây **không chỉ do gọi dồn dập (burst)**, dù gọi liên tiếp trong batch (`robot_01..05` lúc 19:55–20:08) làm tăng xác suất gặp lỗi.
  - Các metadata cũ của 4 tranh robot trước commit `e8a039c` chỉ còn `AI Studio báo lỗi: Failed to generate` vì regex cũ chỉ trả về `match[0]` — cắt mất phần `content: service is unavailable. Please try again later.` hoặc phần giải thích đi kèm.
- **Không phải do “check sớm quá” gây ra lỗi 503:**
  - Extension đã chờ đủ 10 giây ở `dismissWelcomePopup()` + tải editor rồi mới bấm `Run` một lần duy nhất; cả hai lỗi đều xuất hiện sau `Run` (`4.9s` và `~15s`) do chính UI AI Studio render từ phản hồi backend.
- **Không phải do rớt mạng nội bộ:**
  - Đo độ trễ `HEAD` trực tiếp lúc 20:51: `aistudio.google.com` (`312–1521ms`), `alkalimakersuite-pa.clients6.google.com` (`289–1419ms`), `generativelanguage.googleapis.com` (`81–217ms`), `gemini.google.com` (`205–424ms`) đều phản hồi ổn định, không timeout/drop. Thông báo là `service is unavailable` (503 từ server), không phải `Failed to fetch` / lỗi mạng phía client.
- **Đối chiếu lịch sử trong ngày 10/12:**
  - Khung `14:09–15:05` và `18:47` (dùng link saved prompt `1Km6m4vn…` / `1HGMZ3r…`, giãn cách 2–7 phút): **9/9 lượt** AI Studio thành công (trừ 1 lượt timeout 12 phút lúc 18:13 trước khi có `detectFatalError`).
  - Khung `19:55–20:50` (giờ cao điểm tối VN / sáng giờ làm việc US East, dùng `new_chat` với `gemini-nano-banana-2.1`): **8/14 lượt** AI Studio báo lỗi (`6/8` robot + `2/6` university).

### 3. Bốn lỗi mã nguồn nội bộ phát hiện trong quá trình điều tra và đã sửa (v1.2.25)

1. **`core.py` bỏ sót `service is unavailable` khi kích hoạt retry 60 giây:**
   - Regex `AISTUDIO_MODEL_UNAVAILABLE` ở commit `e8a039c` chỉ khớp `model isn't available`, nên khi AI Studio trả `Failed to generate content: service is unavailable. Please try again later.` ở `science_lab`, server **không chờ 60 giây thử lại** mà nhảy thẳng sang Gemini fallback ở lượt 1.
   - Đã mở rộng regex nhận diện `service (is) (currently/temporarily) unavailable`, `(model/service/server) overloaded`, `temporarily unavailable`, vẫn loại trừ lỗi hạn mức/an toàn/hủy tác vụ.
2. **`aistudio.js` nhận diện sai trạng thái `Stop` / `Thinking…` / `Running...` (`isGeneratingStatus()` trả `false`):**
   - Quan sát thực tế ở lượt 1 (`45.9s`, trang hiện `button Stop`, `[role="status"] Thinking…`, `Running...`) và lượt 4 (`15s` sau Run): `isGeneratingStatus()` vẫn trả `false`, làm tiện ích báo nhầm `AI Studio đã xử lý xong` ngay khi AI Studio đang tạo ảnh. Nếu `generationStarted` từng bật rồi tắt trong lúc AI Studio Thinking lâu hơn 45s (thực tế thường 50–120s), nhánh `idleAfterGenSince >= 45000` có nguy cơ cắt nhầm lượt tạo ảnh đang chạy bình thường.
   - Nguyên nhân: `label(el)` ghép `title` (`Run (Ctrl+Enter)`) / tên ligature icon (`stop_circle`) trước chữ `Stop` làm regex neo đầu `^stop` trượt; icon `span.material-symbols-outlined` không nằm trong truy vấn `mat-icon, svg`; và `isGeneratingStatus()` không kiểm tra `[role="status"]` (`Thinking…`) hay `Running...`.
   - Đã sửa `isStopButtonElement()`, `runButton()` (loại trừ nút Stop và sidebar `Add stop sequence`), và `isGeneratingStatus()`.
3. **`aistudio.js` `detectFatalError()` có nguy cơ cắt sớm thông báo chung và dính nhiễu DOM:**
   - Đã lọc sạch chữ icon/nút Material (`error` / `close`) quanh thông báo snackbar.
   - Thêm khoảng chờ đệm `2.5s` nếu chỉ thấy thông báo chung `Failed to generate` để đợi nguyên nhân cụ thể (`Model isn't available…` / `service is unavailable`) kịp render thay vì báo lỗi sớm làm mất điều kiện retry 60s.
   - Loại trừ `.user-turn` (tránh khớp nhầm từ khóa trong prompt người dùng) và vẫn tách được dòng lỗi trong `ms-chat-turn` dài hơn 600 ký tự.
4. **`background.js` ghi đè token đã làm mới khi có tab Studio cũ (`studio-heartbeat`):**
   - Đã sửa `studio-heartbeat` không ghi đè `connection.token` đã được `reconnect()` làm mới sau khi khởi động lại server.

### 4. Kiểm chứng thực tế bản `v1.2.25` trên 5 tranh chủ đề hoa hồng (21:03–21:22)

Chạy đủ 5 bước (xuất trọn bộ 25 file PNG ra `output/`, chưa push vào `ServerData`/Library) với `aistudio-resilient-v4` (`1.2.25`) và server `rev 40936e3e`:

| Tranh | Bước 1 — Origin (AI Studio) | Bước 4 — Color (AI Studio) | Fallback Gemini | Ghi chú |
| --- | --- | --- | --- | --- |
| `rose_test_01_garden_arch` | Thành công lượt 1 (`174.5s`) | Thành công lượt 1 (`33.7s`) | Không | Giữ đúng trạng thái `đang tạo ảnh` suốt `156s` |
| `rose_test_02_crystal_vase` | Thành công lượt 1 (`36.0s`) | Thành công lượt 1 (`39.1s`) | Không | Hoàn tất 5 bước liền mạch |
| `rose_test_03_flower_shop` | Thành công lượt 1 (`41.3s`) | Thành công lượt 1 (`37.5s`) | Không | Tab Gemini bị đóng ở bước 3 (`patch`); chạy lại bước 3–5 thành công |
| `rose_test_04_tea_table` | Thành công lượt 1 (`47.9s`) | Thành công lượt 1 (`38.2s`) | Không | Hoàn tất 5 bước liền mạch |
| `rose_test_05_rose_basket` | Thành công lượt 1 (`66.5s`) | Thành công lượt 1 (`35.0s`) | Không | Hoàn tất 5 bước liền mạch |

Tổng cộng **10/10 lượt AI Studio** (5 origin + 5 color) thành công ngay lượt 1, **0 lỗi AI Studio**, **0 fallback Gemini**, trạng thái `Stop`/`Thinking…` nhận diện chính xác trong mọi lượt (kể cả lượt `156s` của tranh 1).
