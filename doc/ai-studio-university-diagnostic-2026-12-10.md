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
