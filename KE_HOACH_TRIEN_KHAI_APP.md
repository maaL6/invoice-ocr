# Kế hoạch triển khai ứng dụng quản lý và nhập liệu hóa đơn

## 1. Tổng quan

Xây dựng ứng dụng desktop chạy trên Windows để người dùng nội bộ xem ảnh chứng từ, nhập và chỉnh sửa thông tin hóa đơn, quản lý danh mục sản phẩm và giá, lưu lịch sử, sau đó xuất dữ liệu ra Excel.

Ứng dụng ưu tiên:

- Thao tác nhanh và dễ sử dụng.
- Đối chiếu ảnh và dữ liệu trên cùng một màn hình.
- Nhập liệu bằng bàn phím hiệu quả.
- Hoạt động hoàn toàn trên máy tính nội bộ.
- Có khả năng mở rộng thêm các chức năng tự động trong tương lai.

> **Phạm vi hiện tại:** Không triển khai OCR và không tự động nhận dạng nội dung từ ảnh. Toàn bộ dữ liệu được người dùng nhập, dán từ Excel hoặc chọn từ danh mục sản phẩm.

## 2. Mục tiêu

### 2.1. Mục tiêu chính

- Cung cấp GUI hoàn chỉnh cho người dùng cuối.
- Cho phép xem ảnh gốc và nhập dữ liệu song song.
- Cho phép chỉnh sửa trực tiếp các trường và bảng mặt hàng.
- Rút ngắn thời gian nhập liệu bằng danh mục sản phẩm, tự điền giá và phím tắt.
- Hỗ trợ import Excel để cập nhật danh mục và giá sản phẩm.
- Lưu lại hóa đơn, ảnh đính kèm và lịch sử chỉnh sửa.
- Xuất file Excel có cấu trúc rõ ràng và dễ sử dụng.
- Đóng gói thành ứng dụng `.exe` và bộ cài cho Windows.

### 2.2. Mục tiêu chưa thực hiện trong phiên bản đầu

- OCR hoặc nhận dạng nội dung tự động.
- Tự động điền dữ liệu từ ảnh.
- Điều khiển file Excel đang mở.
- Tự động thao tác trên website hoặc phần mềm thuế.
- Đồng bộ dữ liệu nhiều máy hoặc nhiều người dùng.
- Lưu trữ dữ liệu trên máy chủ hoặc đám mây.

## 3. Công nghệ đề xuất

| Thành phần | Công nghệ | Vai trò |
|---|---|---|
| Giao diện | PySide6 | Xây dựng ứng dụng desktop |
| Hiển thị và tương tác với ảnh | QGraphicsView | Zoom, pan, xoay và kéo vùng cắt |
| Xử lý ảnh | OpenCV, Pillow | Cắt, xoay và tăng cường ảnh |
| HEIC/HEIF | pillow-heif | Đọc ảnh từ thiết bị Apple và các nguồn tương thích |
| RAW | rawpy | Đọc ảnh RAW, triển khai sau nếu cần |
| Cơ sở dữ liệu | SQLite | Lưu hóa đơn, sản phẩm, giá và lịch sử |
| Excel | openpyxl | Import danh mục và xuất báo cáo `.xlsx` |
| Đóng gói | PyInstaller | Tạo chương trình Windows độc lập |
| Tạo bộ cài | Inno Setup | Tạo trình cài đặt và gỡ cài đặt |

## 4. Quy trình nghiệp vụ

```mermaid
flowchart LR
    A["Chọn hoặc kéo ảnh"] --> B["Xoay, cắt và chỉnh ảnh"]
    B --> C["Nhập thông tin chứng từ"]
    C --> D["Nhập bảng mặt hàng"]
    D --> E["Đối chiếu danh mục và giá"]
    E --> F["Kiểm tra và chỉnh sửa"]
    F --> G["Lưu lịch sử"]
    G --> H["Xuất Excel"]
```

### 4.1. Quy trình tiêu chuẩn

1. Người dùng tạo hồ sơ mới.
2. Người dùng chọn file, thư mục hoặc kéo ảnh vào ứng dụng.
3. Ứng dụng hiển thị thumbnail và ảnh gốc.
4. Người dùng xoay, cắt hoặc tăng cường ảnh nếu cần.
5. Người dùng nhập thông tin chung của chứng từ.
6. Người dùng nhập hoặc dán bảng mặt hàng.
7. Ứng dụng tìm sản phẩm và tự điền thông tin theo danh mục.
8. Người dùng kiểm tra đơn giá, số lượng và thành tiền.
9. Ứng dụng kiểm tra các trường bắt buộc và cảnh báo lỗi.
10. Người dùng lưu hồ sơ và xuất Excel.

## 5. Thiết kế giao diện

### 5.1. Màn hình chính

Màn hình chính được chia thành ba khu vực:

1. **Danh sách hồ sơ/ảnh:** hiển thị thumbnail, tên file và trạng thái xử lý.
2. **Khung ảnh:** hiển thị ảnh chứng từ và các công cụ xử lý ảnh.
3. **Khung dữ liệu:** hiển thị thông tin chung và bảng mặt hàng để nhập, sửa.

Các khu vực được ngăn bằng thanh kéo để người dùng thay đổi kích thước.

### 5.2. Thanh công cụ

- Tạo hồ sơ mới.
- Thêm ảnh.
- Thêm thư mục ảnh.
- Xoay trái/phải.
- Cắt ảnh.
- Khôi phục ảnh gốc.
- Lưu.
- Sao chép.
- Xuất Excel.
- Mở lịch sử.
- Mở danh mục sản phẩm.
- Mở cài đặt.

### 5.3. Danh sách ảnh

Mỗi ảnh hiển thị:

- Thumbnail.
- Tên file.
- Thứ tự.
- Trạng thái.
- Biểu tượng cảnh báo nếu file không đọc được.

Các trạng thái dự kiến:

- Chưa nhập.
- Đang nhập.
- Đã hoàn tất.
- Đã xuất Excel.
- Có lỗi.

### 5.4. Khung xem ảnh

Hỗ trợ:

- Phóng to và thu nhỏ.
- Di chuyển ảnh.
- Fit ảnh vào cửa sổ.
- Hiển thị kích thước thật.
- Xoay trái/phải.
- Chỉnh sáng, tương phản và độ nét.
- Phát hiện vùng tờ giấy bằng OpenCV.
- Hiển thị bốn điểm điều khiển.
- Kéo lại bốn góc bằng chuột.
- Cắt và hiệu chỉnh phối cảnh.
- So sánh ảnh gốc với ảnh đã xử lý.
- Hoàn tác về ảnh gốc.

### 5.5. Khung thông tin chung

Các trường mặc định:

- Loại chứng từ.
- Số chứng từ.
- Ngày chứng từ.
- Đơn vị bán hoặc giao.
- Đơn vị nhận.
- Địa chỉ.
- Mã số thuế.
- Người lập.
- Ghi chú.

Danh sách trường phải có khả năng cấu hình để bổ sung hoặc ẩn bớt trong tương lai.

### 5.6. Bảng mặt hàng

Các cột mặc định:

- STT.
- Mã sản phẩm.
- Tên sản phẩm.
- Quy cách.
- Đơn vị tính.
- Số lượng.
- Đơn giá.
- Thành tiền.
- Ghi chú.

Chức năng của bảng:

- Sửa trực tiếp trong ô.
- Thêm, xóa và nhân bản dòng.
- Chèn dòng ở vị trí đang chọn.
- Dán một hoặc nhiều ô từ Excel.
- Sao chép ô, dòng hoặc toàn bộ bảng.
- Tự tăng STT.
- Tự tính thành tiền.
- Tính tổng cộng.
- Undo và redo.
- Sắp xếp và thay đổi chiều rộng cột.
- Cảnh báo dữ liệu thiếu hoặc không hợp lệ.
- Điều hướng bằng Tab, Enter và các phím mũi tên.

### 5.7. Điểm nối giao diện OCR

Ứng dụng chưa triển khai bộ máy OCR trong phạm vi hiện tại, nhưng giao diện chuẩn bị sẵn
điểm nối để nhóm nghiên cứu tích hợp sau:

- Nút yêu cầu nhận dạng cho ảnh đang chọn.
- Trạng thái theo từng ảnh: chưa nhận dạng, đang nhận dạng, cần kiểm tra, đã xác nhận và lỗi.
- Hiển thị độ tin cậy và thông báo lỗi khi mô-đun OCR cung cấp dữ liệu.
- API nhận các dòng đã chuẩn hóa để đổ vào bảng mặt hàng.
- Luồng dự kiến: nhận dạng → người dùng kiểm tra → xác nhận kết quả.

## 6. Nhập liệu nhanh

Đây là nhóm chức năng ưu tiên cao nhất vì phiên bản hiện tại không sử dụng OCR.

### 6.1. Tự điền từ danh mục

Khi nhập mã hoặc tên sản phẩm, ứng dụng hiển thị gợi ý và có thể tự điền:

- Tên sản phẩm.
- Quy cách.
- Đơn vị tính.
- Đơn giá hiện hành.

### 6.2. Phím tắt đề xuất

| Phím tắt | Chức năng |
|---|---|
| Ctrl+N | Tạo hồ sơ mới |
| Ctrl+O | Thêm ảnh |
| Ctrl+S | Lưu |
| Ctrl+E | Xuất Excel |
| Ctrl+C | Sao chép vùng chọn |
| Ctrl+V | Dán dữ liệu |
| Ctrl+D | Nhân bản dòng |
| Insert | Thêm dòng |
| Delete | Xóa dòng có xác nhận |
| Ctrl+Z | Hoàn tác |
| Ctrl+Y | Làm lại |

Cho phép người dùng thay đổi phím tắt trong phần cài đặt ở giai đoạn sau.

### 6.3. Các tiện ích khác

- Lưu tự động bản nháp.
- Ghi nhớ các giá trị dùng gần đây.
- Nhân bản hóa đơn cũ để tạo hóa đơn tương tự.
- Dán trực tiếp vùng dữ liệu từ Excel.
- Cho phép đặt giá trị mặc định cho một số trường.
- Tự động chọn ô tiếp theo sau khi nhập.

## 7. Xử lý ảnh

### 7.1. Định dạng đầu vào

Phiên bản đầu ưu tiên:

- JPEG/JPG.
- PNG.
- BMP.
- TIFF.
- HEIC/HEIF.

RAW như CR2, NEF, ARW và DNG được đưa vào phạm vi mở rộng vì file lớn, đọc chậm và cần kiểm thử riêng theo từng loại máy ảnh.

### 7.2. Chuẩn hóa ảnh

Khi nhập ảnh, ứng dụng:

1. Đọc thông tin xoay từ EXIF.
2. Chuyển ảnh về không gian màu thống nhất.
3. Tạo thumbnail để hiển thị nhanh.
4. Giữ nguyên file gốc.
5. Chỉ tạo file ảnh đã xử lý khi người dùng lưu thay đổi.

### 7.3. Cắt bốn góc

1. Tìm đường biên và contour lớn có dạng tờ giấy.
2. Ước lượng bốn góc.
3. Hiển thị bốn điểm trên ảnh.
4. Cho phép người dùng kéo lại từng điểm.
5. Thực hiện biến đổi phối cảnh.
6. Cho phép xem trước và xác nhận.

Phát hiện tự động chỉ là gợi ý; người dùng luôn có quyền chỉnh lại hoặc bỏ qua.

### 7.4. Tăng cường ảnh

Các preset dự kiến:

- Không xử lý.
- Tự động.
- Ảnh thiếu sáng.
- Chữ mờ.
- Ảnh bị bóng.
- Trắng đen dễ đọc.

Mọi thay đổi cần có xem trước và nút quay lại ảnh gốc.

## 8. Danh mục sản phẩm và giá

### 8.1. Dữ liệu sản phẩm

- Mã sản phẩm.
- Tên sản phẩm.
- Quy cách.
- Nhóm sản phẩm.
- Đơn vị tính.
- Đơn giá hiện hành.
- Ngày áp dụng.
- Trạng thái sử dụng.
- Ghi chú.

Mã sản phẩm được sử dụng làm khóa đối chiếu chính.

### 8.2. Quản lý danh mục

- Thêm, sửa và ngừng sử dụng sản phẩm.
- Tìm kiếm theo mã hoặc tên.
- Lọc theo nhóm và trạng thái.
- Cập nhật giá từng sản phẩm.
- Cập nhật giá hàng loạt.
- Xem lịch sử thay đổi giá.
- Import và export Excel.

### 8.3. Import Excel

Quy trình import:

1. Chọn file và sheet.
2. Chọn dòng tiêu đề.
3. Ánh xạ cột nguồn với trường trong ứng dụng.
4. Hiển thị dữ liệu xem trước.
5. Kiểm tra mã trùng, thiếu mã, giá không hợp lệ và dữ liệu rỗng.
6. Phân loại thành thêm mới, cập nhật, không thay đổi và lỗi.
7. Cho phép chọn cập nhật hoặc bỏ qua từng nhóm.
8. Xác nhận trước khi ghi dữ liệu.
9. Lưu nhật ký của lần import.

Ứng dụng không tự động ghi đè giá nếu người dùng chưa xác nhận.

## 9. Lưu trữ và lịch sử

### 9.1. Cơ sở dữ liệu

Sử dụng SQLite với các bảng chính:

| Bảng | Nội dung |
|---|---|
| invoices | Thông tin chung của hồ sơ/hóa đơn |
| invoice_items | Các mặt hàng của hóa đơn |
| invoice_images | Ảnh gốc và ảnh đã xử lý |
| products | Danh mục sản phẩm |
| price_history | Lịch sử thay đổi giá |
| edit_history | Lịch sử chỉnh sửa dữ liệu |
| import_history | Lịch sử import Excel |
| export_history | Lịch sử xuất file |
| settings | Cấu hình ứng dụng |

### 9.2. Lưu ảnh

- Không lưu dữ liệu nhị phân của ảnh trực tiếp vào SQLite.
- Ảnh được sao chép vào thư mục dữ liệu của ứng dụng.
- SQLite lưu đường dẫn tương đối và metadata.
- Luôn giữ file gốc.
- Ảnh đã cắt hoặc tăng cường được lưu thành file riêng.

### 9.3. Màn hình lịch sử

- Tìm theo ngày, số chứng từ, tên file hoặc đơn vị.
- Lọc theo trạng thái.
- Mở lại để xem và sửa.
- Nhân bản hồ sơ.
- Xuất lại Excel.
- Xem ảnh gốc và ảnh đã xử lý.
- Xem thời gian và nội dung chỉnh sửa gần nhất.
- Xóa hồ sơ có xác nhận.

### 9.4. Sao lưu

- Sao lưu database và thư mục ảnh thành một gói dữ liệu.
- Khôi phục từ bản sao lưu.
- Cho phép đặt lịch nhắc sao lưu.
- Không tự động xóa bản sao lưu nếu chưa có quy tắc rõ ràng.

## 10. Xuất Excel

### 10.1. Cấu trúc workbook

Một workbook có thể gồm:

- `HoaDon`: thông tin chung ở trên và bảng mặt hàng ở dưới.
- `DuLieu`: dữ liệu dạng phẳng để lọc và tổng hợp.
- `DanhMucGia`: tùy chọn, nếu người dùng yêu cầu đính kèm.

### 10.2. Định dạng

- Tiêu đề rõ ràng.
- Phân biệt khu vực thông tin chung và bảng chi tiết.
- Freeze hàng tiêu đề bảng.
- Bật bộ lọc.
- Định dạng ngày, số lượng và tiền tệ.
- Tự điều chỉnh độ rộng cột trong giới hạn hợp lý.
- Hiển thị tổng tiền.
- Cảnh báo trước khi xuất nếu còn trường bắt buộc bị thiếu.

### 10.3. Chế độ xuất

- Một hóa đơn thành một file.
- Nhiều hóa đơn thành nhiều file.
- Nhiều hóa đơn vào một workbook tổng hợp.
- Cho phép chọn thư mục đích và quy tắc đặt tên file.

Không triển khai sửa trực tiếp trên workbook Excel đang mở trong phiên bản đầu.

## 11. Cài đặt ứng dụng

### 11.1. Giao diện

- Giao diện sáng, tối hoặc theo hệ thống.
- Cỡ chữ.
- Tỷ lệ hiển thị.
- Chiều rộng cột mặc định.
- Ẩn hoặc hiện các cột tùy chọn.

### 11.2. Nghiệp vụ

- Trường bắt buộc.
- Cách làm tròn tiền.
- Số chữ số thập phân.
- Đơn vị tiền tệ.
- Thuế suất mặc định nếu có.
- Giá trị mặc định cho loại chứng từ và đơn vị.

### 11.3. File và dữ liệu

- Thư mục dữ liệu.
- Thư mục xuất mặc định.
- Quy tắc đặt tên file.
- Mẫu Excel mặc định.
- Tần suất tự động lưu.
- Vị trí sao lưu.

## 12. Kiến trúc mã nguồn

```text
app/
  main.py
  ui/
    main_window.py
    invoice_editor.py
    image_viewer.py
    image_cropper.py
    product_manager.py
    import_dialog.py
    history_window.py
    settings_window.py
  domain/
    invoice.py
    product.py
    validation.py
  services/
    image_service.py
    product_importer.py
    excel_exporter.py
    backup_service.py
  database/
    connection.py
    migrations.py
    repositories.py
  resources/
    icons/
    styles/
    templates/
  tests/
```

Nguyên tắc:

- Giao diện không truy cập SQLite trực tiếp.
- Logic nghiệp vụ không phụ thuộc vào widget giao diện.
- Import và export được tách thành service riêng.
- Xử lý ảnh nặng chạy nền để không làm treo giao diện.
- Cấu trúc dữ liệu không phụ thuộc vào một mẫu Excel cố định.

## 13. Lộ trình triển khai

### Giai đoạn 1: Khung ứng dụng và dữ liệu

**Thời gian dự kiến:** 3–4 ngày.

- Tạo cấu trúc dự án.
- Tạo cửa sổ chính.
- Thiết lập SQLite và migration.
- Tạo, mở, lưu và xóa hồ sơ.
- Thêm ảnh và hiển thị thumbnail.
- Hiển thị ảnh song song với form dữ liệu.

**Kết quả:** Có thể tạo hồ sơ, đính kèm ảnh và lưu thông tin cơ bản.

### Giai đoạn 2: Bảng nhập liệu nhanh

**Thời gian dự kiến:** 4–6 ngày.

- Xây dựng bảng mặt hàng chỉnh sửa trực tiếp.
- Thêm, xóa, nhân bản dòng.
- Copy/paste nhiều ô.
- Tự tính thành tiền và tổng cộng.
- Undo/redo.
- Validation.
- Tự động lưu bản nháp.
- Phím tắt nhập liệu.

**Kết quả:** Người dùng có thể nhập hoàn chỉnh một hóa đơn với tốc độ tốt.

### Giai đoạn 3: Xử lý ảnh

**Thời gian dự kiến:** 4–6 ngày.

- Zoom, pan và fit ảnh.
- Xoay ảnh.
- Đọc EXIF.
- Hỗ trợ HEIC/HEIF.
- Phát hiện vùng giấy.
- Kéo bốn góc và cắt phối cảnh.
- Preset chỉnh sáng, tương phản và độ nét.

**Kết quả:** Người dùng có thể chỉnh ảnh để đối chiếu và đọc nội dung thuận tiện hơn.

### Giai đoạn 4: Danh mục và giá

**Thời gian dự kiến:** 4–5 ngày.

- Màn hình danh mục sản phẩm.
- Tìm kiếm và tự động hoàn thành.
- Tự điền thông tin sản phẩm và đơn giá.
- Import Excel có ánh xạ cột và xem trước.
- Kiểm tra dữ liệu trùng và không hợp lệ.
- Lưu lịch sử giá và lịch sử import.

**Kết quả:** Có thể quản lý và cập nhật giá hàng loạt, đồng thời nhập mặt hàng nhanh từ mã sản phẩm.

### Giai đoạn 5: Excel, lịch sử và cài đặt

**Thời gian dự kiến:** 3–5 ngày.

- Xuất một hoặc nhiều hóa đơn.
- Tạo workbook tổng hợp.
- Màn hình lịch sử.
- Cài đặt giao diện và nghiệp vụ.
- Sao lưu và phục hồi dữ liệu.

**Kết quả:** Hoàn chỉnh luồng nghiệp vụ từ nhập ảnh đến xuất dữ liệu.

### Giai đoạn 6: Kiểm thử và đóng gói

**Thời gian dự kiến:** 3–5 ngày.

- Kiểm thử chức năng chính.
- Kiểm thử file ảnh và Excel lỗi.
- Kiểm thử dữ liệu lớn.
- Kiểm thử trên máy Windows sạch.
- Đóng gói `.exe`.
- Tạo bộ cài và hướng dẫn sử dụng ngắn.

**Kết quả:** Có bản cài đặt sẵn sàng dùng nội bộ.

## 14. Phạm vi MVP

MVP bắt buộc có:

- Tạo và quản lý hồ sơ.
- Chọn hoặc kéo-thả nhiều ảnh.
- Hỗ trợ JPEG, PNG và HEIC/HEIF.
- Xem ảnh song song với dữ liệu.
- Zoom, pan và xoay ảnh.
- Nhập và sửa thông tin chung.
- Nhập và sửa bảng mặt hàng.
- Copy/paste từ Excel.
- Tự tính thành tiền.
- Danh mục sản phẩm và tự điền giá.
- Import bảng giá từ Excel.
- Lưu lịch sử bằng SQLite.
- Xuất `.xlsx`.
- Tự động lưu bản nháp.
- Đóng gói thành ứng dụng Windows.

MVP không bắt buộc có:

- RAW.
- Bộ cắt bốn góc nâng cao cho mọi loại nền.
- Tùy biến toàn bộ phím tắt.
- Nhiều mẫu Excel phức tạp.
- Tích hợp website thuế.
- Điều khiển Excel đang mở.
- Đồng bộ nhiều máy.
- OCR.

## 15. Tiêu chí nghiệm thu MVP

1. Ứng dụng cài đặt và chạy được trên máy Windows không có Python.
2. Người dùng kéo-thả được nhiều ảnh vào ứng dụng.
3. Người dùng xem ảnh và nhập dữ liệu trên cùng một màn hình.
4. Bảng mặt hàng hỗ trợ thêm, sửa, xóa, copy và paste nhiều ô.
5. Thành tiền và tổng tiền được tính chính xác theo cấu hình.
6. Có thể import danh mục sản phẩm và giá từ file Excel hợp lệ.
7. Khi chọn sản phẩm, ứng dụng tự điền đúng thông tin và đơn giá.
8. Dữ liệu được giữ nguyên sau khi đóng và mở lại ứng dụng.
9. Có thể tìm và mở lại hồ sơ trong lịch sử.
10. Có thể xuất file `.xlsx` đúng cấu trúc đã thống nhất.
11. Ảnh gốc không bị ghi đè khi người dùng chỉnh sửa ảnh.
12. Lỗi file hoặc dữ liệu được thông báo rõ ràng và không làm ứng dụng đóng đột ngột.

## 16. Rủi ro và hướng xử lý

| Rủi ro | Hướng xử lý |
|---|---|
| Ảnh dung lượng lớn làm giao diện chậm | Dùng thumbnail, tải ảnh theo nhu cầu và xử lý nền |
| File HEIC/RAW không tương thích | Kiểm tra định dạng, báo lỗi rõ ràng và cho phép chuyển đổi ngoài |
| Import Excel có cấu trúc khác nhau | Dùng màn hình ánh xạ cột và xem trước |
| Trùng mã sản phẩm | Bắt buộc chọn cập nhật, bỏ qua hoặc báo lỗi |
| Người dùng nhập nhầm giá | Validation, lịch sử giá và xác nhận trước cập nhật hàng loạt |
| Mất dữ liệu do tắt ứng dụng | Tự động lưu bản nháp và sao lưu định kỳ |
| Database hoặc ảnh bị di chuyển | Dùng thư mục dữ liệu do ứng dụng quản lý và đường dẫn tương đối |
| Bộ cài quá lớn | Chỉ đóng gói thư viện cần thiết và kiểm tra lại dependency |

## 17. Hướng mở rộng trong tương lai

- Thêm phương thức nhập dữ liệu tự động như một module độc lập.
- Tự động hóa website hoặc phần mềm thuế bằng Playwright.
- Nhiều mẫu xuất Excel.
- Xuất PDF.
- Báo cáo tổng hợp theo thời gian, sản phẩm hoặc đơn vị.
- Phân quyền người dùng.
- Đồng bộ dữ liệu qua mạng nội bộ.
- API kết nối hệ thống kế toán.
- Theo dõi tồn kho nếu phạm vi nghiệp vụ được mở rộng.

## 18. Ước tính tổng thể

Thời gian dự kiến cho một lập trình viên:

- Bản MVP dùng nội bộ: khoảng **2–3 tuần**.
- Bản ổn định, có bộ cài và kiểm thử đầy đủ: khoảng **3–4 tuần**.

Thời gian có thể thay đổi tùy theo:

- Số trường dữ liệu thực tế.
- Số mẫu Excel cần xuất.
- Quy tắc tính giá, thuế và làm tròn.
- Mức độ phức tạp của chức năng cắt ảnh.
- Số phiên bản Windows và cấu hình máy cần hỗ trợ.

## 19. Thứ tự ưu tiên

1. Xem ảnh và nhập dữ liệu song song.
2. Bảng nhập liệu nhanh, phím tắt và copy/paste.
3. Danh mục sản phẩm và tự điền giá.
4. Lưu lịch sử và tự động lưu.
5. Import và export Excel.
6. Xử lý ảnh nâng cao.
7. Cài đặt, sao lưu và đóng gói.

Thứ tự này đảm bảo ứng dụng tạo ra giá trị sử dụng sớm, trước khi đầu tư vào các chức năng mở rộng.
