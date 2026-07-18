# Ứng dụng quản lý hóa đơn

Khung ứng dụng desktop của Giai đoạn 1 trong `KE_HOACH_TRIEN_KHAI_APP.md`.

## Chạy ứng dụng

```powershell
.\.venv\Scripts\python.exe -m app.main
```

Dữ liệu mặc định được lưu trong thư mục dữ liệu cục bộ của Windows dành cho ứng dụng `InvoiceManager`. Có thể dùng thư mục riêng khi chạy thử:

```powershell
$env:INVOICE_APP_DATA_DIR = "$PWD\.local-data"
.\.venv\Scripts\python.exe -m app.main
```

## Chức năng đã có

- Tạo, mở, sửa, lưu và xóa hồ sơ.
- Lưu dữ liệu trong SQLite, có migration phiên bản đầu.
- Thêm nhiều ảnh bằng hộp chọn file hoặc kéo-thả.
- Sao chép ảnh vào vùng dữ liệu riêng, không sửa file gốc.
- Hiển thị thumbnail và xem ảnh cạnh bảng phiếu xuất kho.
- Khung ảnh hỗ trợ zoom bằng con lăn, kéo để di chuyển, fit, xem 1:1 và xoay 90°.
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
- Cảnh báo khi rời hồ sơ có thay đổi chưa lưu.

## Chạy kiểm thử

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s app\tests -v
```
