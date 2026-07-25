# Ứng dụng quản lý hóa đơn

Ứng dụng desktop quản lý, nhập liệu và chuẩn bị ảnh chứng từ cho OCR.

## Chạy ứng dụng

```powershell
.\.venv\Scripts\python.exe -m app.main
```

Dữ liệu mặc định được lưu trong thư mục dữ liệu cục bộ của Windows dành cho ứng dụng `InvoiceManager`. Có thể dùng thư mục riêng khi chạy thử:

```powershell
$env:INVOICE_APP_DATA_DIR = "$PWD\.local-data"
.\.venv\Scripts\python.exe -m app.main
```

## Chạy OCR API Lab

OCR API Lab là ứng dụng riêng để chỉnh ảnh và thử nghiệm endpoint OCR cho bảng
vật tư của phiếu xuất kho. Ứng dụng không mở cơ sở dữ liệu hóa đơn và không sửa
file ảnh gốc.

```powershell
.\.venv\Scripts\python.exe -m app.ocr_lab.main
```

Có thể mở sẵn một hoặc nhiều ảnh từ lệnh khởi chạy:

```powershell
.\.venv\Scripts\python.exe -m app.ocr_lab.main .\sample\1.png
```

Lab hỗ trợ OpenAI-compatible Vision, Google AI Gemini Interactions API,
`multipart/form-data` và JSON chứa ảnh Base64. Preset Google AI tự dùng endpoint
`/v1beta/interactions`, xác thực bằng `x-goog-api-key`, lấy danh sách model từ
`/v1beta/models` và yêu cầu structured JSON theo schema của bảng. Kết quả được
chuẩn hóa về schema `invoice-table/1.0` với các trường:
`line_number`, `description`, `product_code`, `unit`, `requested_quantity`,
`actual_quantity`, `unit_price` và `amount`. API key chỉ được giữ trong phiên
hiện tại và không được lưu cùng profile.

## Chức năng đã có

- Tạo, mở, sửa, lưu và xóa hồ sơ.
- Lưu dữ liệu trong SQLite, có migration phiên bản đầu.
- Thêm nhiều ảnh bằng hộp chọn file hoặc kéo-thả.
- Sao chép ảnh vào vùng dữ liệu riêng, không sửa file gốc.
- Hiển thị thumbnail và xem ảnh cạnh bảng phiếu xuất kho.
- Khung ảnh hỗ trợ zoom bằng con lăn, kéo để di chuyển, fit, xem 1:1 và xoay 90°.
- Đọc đúng chiều ảnh theo EXIF; hỗ trợ JPEG, PNG, BMP, TIFF và HEIC/HEIF.
- Tạo thumbnail riêng khi nhập ảnh để danh sách tải nhanh; file gốc được giữ nguyên và kiểm tra bằng checksum.
- Chế độ chỉnh ảnh cho phép tự phát hiện tờ giấy, kéo bốn góc, cắt phối cảnh, xoay và xem trước.
- Các preset gồm: gốc, tự động, thiếu sáng, chữ mờ, khử bóng và trắng đen.
- Có thể so sánh ảnh gốc, hủy bản xem trước, lưu thành bản xử lý riêng hoặc khôi phục về ảnh gốc.
- Tạo xem trước, phát hiện vùng giấy và lưu ảnh chạy nền để không làm đứng giao diện.
- Khi đã lưu chỉnh sửa, đường dẫn đầu vào OCR tự dùng bản xử lý; nếu khôi phục thì quay lại file gốc.
- Mỗi ảnh có trạng thái OCR; giao diện có nút yêu cầu nhận dạng để tích hợp bộ xử lý sau.
- Nhập thông tin chung của hóa đơn trong khối có thể thu gọn phía trên bảng.
- Ẩn/hiện thanh bên bằng nút trên giao diện hoặc `Ctrl+B` để tăng không gian nhập liệu.
- Bảng nhập trực tiếp theo mẫu: tên/quy cách, mã số, đơn vị tính, số lượng yêu cầu,
  số lượng thực xuất, đơn giá và thành tiền.
- Phím ↑/↓ chuyển nhanh giữa các dòng trong cùng một cột khi đang nhập.
- Phím ←/→ xác nhận ô hiện tại và chuyển sang cột trái/phải.
- Enter/Shift+Enter chuyển xuống/lên trong cùng cột.
- Tab/Shift+Tab chuyển sang ô kế tiếp/trước đó và tự bỏ qua cột STT.
- Gõ trực tiếp để thay nội dung ô; F2 sửa nội dung hiện có; Esc hủy chỉnh sửa.
- Delete/Backspace xóa ô; Ctrl+C/Ctrl+V sao chép và dán vùng dữ liệu tương thích Excel.
- Bấm ô STT để chọn cả hàng; chuột phải để chèn/xóa hàng và ẩn/hiện cột.
- Ctrl+O mở hộp chọn ảnh từ thiết bị.
- Ctrl+Z/Ctrl+Y hoàn tác và làm lại; dán hoặc xóa nhiều ô được tính là một thao tác.
- Tự tính thành tiền khi có số lượng thực xuất và đơn giá.
- Có API `apply_ocr_rows()` để nhận các dòng dữ liệu có cấu trúc từ OCR sau này.
- Có danh mục sản phẩm dùng chung, tìm kiếm được cả khi gõ không dấu.
- Nhập bảng giá `.xlsx`/`.xlsm` qua bước xem trước, tự nhận diện nhóm, tên, đơn vị,
  xuất xứ, quy cách, đơn giá và ghi chú từ file mẫu nhiều vùng tiêu đề.
- Import lại cùng sản phẩm sẽ cập nhật dữ liệu, giữ lịch sử giá và không xóa thông tin
  đang có khi ô tương ứng trong file mới bị bỏ trống.
- Chọn sản phẩm từ danh mục để tự điền tên/quy cách, mã nội bộ, đơn vị và đơn giá
  vào bảng mặt hàng; liên kết `product_id` được giữ khi lưu hồ sơ.
- Khi sửa cột tên trên bảng chính, danh sách gợi ý chỉ hiển thị tên sản phẩm;
  phần tên còn lại được in đậm. Enter/Tab xác nhận và tự điền tên, mã, đơn vị, giá.
- Có thể nhập tên tự do. Sửa tên của dòng đã liên kết sẽ bỏ `product_id` nhưng giữ
  nguyên mã, đơn vị và giá để tránh mất dữ liệu ngoài ý muốn.
- Mã nội bộ được cấp tuần tự theo dạng `SP-000001` và không thay đổi khi import lại.
- Lưu tên chuẩn hóa và bí danh đã xác nhận để làm nền cho ánh xạ tên sản phẩm OCR.
- Cảnh báo khi rời hồ sơ có thay đổi chưa lưu.

## Nhập bảng giá sản phẩm

1. Mở **Dữ liệu → Danh mục sản phẩm** hoặc bấm **Danh mục sản phẩm** trên thanh công cụ.
2. Chọn **Nhập từ Excel…** và chọn file `.xlsx`/`.xlsm`.
3. Kiểm tra các dòng hợp lệ, cảnh báo và dòng bị bỏ qua trong màn hình xem trước.
4. Xác nhận import. Khi nhập hóa đơn, bấm **Tra sản phẩm…** để tìm và tự điền dữ liệu.

File Excel `.xls` đời cũ chưa được đọc trực tiếp; hãy mở và lưu lại thành `.xlsx` trước khi nhập.

## Chạy kiểm thử

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s app\tests -v
```
