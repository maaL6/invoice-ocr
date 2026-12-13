# Phần Mềm Xuất Kho

Ứng dụng desktop (PySide6) nhập phiếu xuất kho: chụp ảnh phiếu viết tay, OCR bằng
Google Gemini, tự khớp sản phẩm với bảng báo giá, kiểm tra rồi xuất Excel.

## Chạy

Cần Python 3.11 trở lên.

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt      # Windows: .venv\Scripts\pip
.venv/bin/python -m app.main                   # Windows: .venv\Scripts\python
```

Dữ liệu (SQLite, ảnh, cấu hình) nằm trong `app_data/` cạnh mã nguồn. Đổi chỗ lưu bằng
biến môi trường `INVOICE_APP_DATA_DIR`. Log ghi vào `logs/`.

## Cách dùng

1. **Danh mục sản phẩm** → nhập bảng báo giá `.xlsx` cho hồ sơ.
2. **Cài đặt** → nhập API key Google AI (mỗi dòng một key) và chọn model.
3. Thêm ảnh phiếu (bấm **+ Thêm ảnh** hoặc kéo-thả), bấm **Ảnh này** hoặc **Tất cả** để OCR.
4. Kiểm tra từng dòng, sửa nếu sai, bấm **XÁC NHẬN**.
5. **Xuất Excel hàng loạt** → tạo file `.xlsx` mới từ `data/template xuất kho.xlsx`.

Ảnh có thể sắp xếp theo tên hoặc theo ngày bằng nút **Sắp xếp ảnh**.

## Cài đặt OCR

| Mục | Ý nghĩa |
|---|---|
| API keys | Nhiều key chạy song song. Key bị Google từ chối thật được đánh dấu `* ` ở đầu dòng và bị bỏ qua; xóa `* ` để bật lại. |
| Model / Model dự phòng | Khi model chính quá tải (503), chậm hoặc không còn dùng được (404), app tự chuyển sang model dự phòng rồi thử lại model chính sau 5 phút. |
| Gộp ảnh | Gửi 1–4 ảnh mỗi request (chỉ Gemini). Nhiều hơn 4 ảnh dễ mất dòng. |
| Giao diện | Tự động / Luôn gọn / Luôn đầy đủ. Chế độ gọn dành cho màn hình nhỏ. |

Lỗi do nội dung ảnh (HTTP 400) không làm hỏng key: nhóm nhiều ảnh được tách ra gửi
riêng để chỉ ảnh hỏng báo lỗi. API key lưu dạng chữ thường trong `ocr_settings.json`.

## Kiểm thử và đóng gói

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s app/tests -t .
```

Đóng gói Windows: `scripts/build_windows.ps1` (cần đúng một file `.xlsx` trong `data/`).

## Cấu trúc

- `app/ui/` giao diện · `app/ocr/` gọi API, chọn model, lập lịch OCR hàng loạt
- `app/services/` khớp sản phẩm, xử lý ảnh, xuất Excel · `app/database/` SQLite và migration
