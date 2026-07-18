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
- Bảng nhập trực tiếp theo mẫu: tên/quy cách, mã số, đơn vị tính, số lượng yêu cầu,
  số lượng thực xuất, đơn giá và thành tiền.
- Tab/Shift+Tab chuyển nhanh giữa các ô; Enter cũng chuyển sang ô kế tiếp.
- Tự tính thành tiền khi có số lượng thực xuất và đơn giá.
- Có API `apply_ocr_rows()` để nhận các dòng dữ liệu có cấu trúc từ OCR sau này.
- Cảnh báo khi rời hồ sơ có thay đổi chưa lưu.

## Chạy kiểm thử

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s app\tests -v
```
