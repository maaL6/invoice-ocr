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
`document_date`, `recipient_name`, `recipient_department`, `export_reason`,
`line_number`, `description`, `product_code`, `unit`, `requested_quantity`,
`actual_quantity`, `unit_price` và `amount`. API key chỉ được giữ trong phiên
hiện tại và không được lưu cùng profile.

### Giai đoạn 2 — khớp và làm sạch sản phẩm

Sau khi OCR trả dữ liệu, tab **Khớp sản phẩm** tự chạy engine ba lớp:

- Chuẩn hóa tiếng Việt và ưu tiên alias đã được người dùng xác nhận.
- RapidFuzz khớp tên với danh mục đang giữ trong cache RAM.
- Tên và quy cách được chấm riêng để chọn đúng biến thể; quy cách có trọng số cao hơn
  đơn giá và các thông số xung đột như `0,5`/`0,7` hoặc `100`/`200` bị hạ điểm mạnh.

Điểm từ 80 trở lên được đánh dấu **OK**, từ 50 đến dưới 80 là **CẢNH BÁO**,
và dưới 50 là **CHƯA KHỚP**. Nhấp đúp một dòng để chọn sản phẩm chuẩn; alias OCR
sẽ được lưu vào SQLite và lần gặp sau khớp chính xác 100%. Nút **Nhập bảng giá…**
nhận file `.xlsx`/`.xlsm`; nút **Sao chép JSON đã làm sạch** xuất schema
`invoice-table-matched/2.0` mà không làm mất dữ liệu OCR gốc.

### Sửa OCR thủ công và Giai đoạn 3 — đối soát nghiệp vụ

Tab **1. OCR có thể sửa** cho phép nhấp đúp vào bất kỳ ô nào để sửa dữ liệu VLM
(ví dụ mã `027` thành `024`). Khi kết thúc sửa bằng Enter/Tab, hệ thống tự chạy lại
khớp sản phẩm và đối soát; ô đã sửa có nền xanh dương nhạt. Có thể dùng nút
**Hoàn tác sửa OCR** để quay lại phản hồi ban đầu. JSON đầu ra giữ danh sách
`manual_corrections` để truy vết giá trị gốc và giá trị đã sửa.

Tab **3. Đối soát** áp giá theo thứ tự: giá biến thể, giá danh mục, rồi giá OCR
cho sản phẩm chưa có. Mỗi dòng được kiểm tra số lượng × đơn giá và phân loại:
`OK`, `WARNING_MATCH`, `WARNING_PRICE`, `WARNING_MATH`, `WARNING_DATA` hoặc
`UNKNOWN`. Màu nền và tooltip cho biết nguyên nhân; JSON Phase 3 dùng schema
`invoice-audit/3.0`.

### Tổng hợp nhiều ảnh và xuất bảng chốt Excel

- Có thể thêm nhiều ảnh cùng lúc rồi bấm **OCR tất cả ảnh chưa xử lý**. Ứng dụng
  chạy tuần tự toàn bộ ảnh, lưu riêng kết quả từng ảnh và giữ nguyên các ảnh đã sửa.
- VLM đọc bảng sản phẩm, ngày ngay dưới tiêu đề **PHIẾU XUẤT KHO**, họ tên người
  nhận, địa chỉ/bộ phận và lý do xuất kho. Ngày OCR được lưu riêng theo từng ảnh
  và vẫn có thể sửa bằng lịch;
  nếu không đọc chắc chắn thì hiển thị **Chưa có ngày**, không tự lấy ngày hiện tại.
  Nút tích nhỏ cạnh ô ngày bật/tắt việc dùng ngày cho toàn bộ hồ sơ.
- Ba nội dung họ tên, địa chỉ/bộ phận và lý do được ghép bằng dấu cách vào Ghi chú
  của từng ảnh. Nút tích nhỏ cạnh ô Ghi chú bật/tắt xuất ghi chú cho riêng hồ sơ;
  khi bật, ghi chú chỉ nằm ở dòng sản phẩm đầu tiên của mỗi ảnh.
- Có thể chuyển tự do giữa các ảnh. Sau khi lưu một hóa đơn, ứng dụng tự chuyển tới
  ảnh chưa duyệt tiếp theo. Trong bảng OCR có nút xóa dòng và STT được đánh lại.
- Có thể đưa ảnh lên/xuống hoặc sắp xếp tự nhiên theo tên file; thứ tự này được lưu
  và cũng là thứ tự hóa đơn khi xuất Excel.
- Ảnh có dấu `●` đã OCR; dấu `✓` đã được lưu vào phiên tổng hợp.
- Nút **Xuất file Excel…** luôn tạo một bản `.xlsx` mới trực tiếp bằng `openpyxl`
  từ template `data/template xuất kho.xlsx` và không ghi đè template. Máy khách
  không cần cài Microsoft Excel để xuất file. Dòng sản phẩm
  mới được chèn ngay trước khối Tổng/VAT, cột G nhận ghi chú ở dòng đầu mỗi hóa đơn,
  và ba công thức Tổng/VAT được cập nhật trước khi lưu file.
- Khi bật ngày ảnh, dòng đầu của mỗi ảnh ghi ngày theo dạng `ngày.tháng.năm` ở cột
  STT. Khi tắt, cột STT tự đánh số từ 1 đến hết qua tất cả ảnh trong hồ sơ.
- Khung **Thông tin chung của file Excel** tách riêng tên doanh nghiệp, địa chỉ, MST và ngày tạo file
  khỏi ngày hóa đơn/ghi chú của từng ảnh. Các giá trị chung chỉ cần nhập một lần cho cả phiên.
  Ngày tạo file mặc định là hôm nay, vẫn sửa được, và được ghi vào ô gộp E18:F18 theo dạng
  `Ngày 26 tháng 7 năm 2026`.
- Tên doanh nghiệp, địa chỉ, MST và ngày tạo file là bắt buộc. Tên doanh nghiệp tự chuyển IN HOA;
  MST chỉ được điền vào ô C17 và cả ba dòng 15–17 được in đậm.
  Nút **Lưu tất cả & xuất bản mới** gom mọi ảnh đã OCR và tạo file kế tiếp như `(... 2).xlsx`,
  không ghi đè nên vẫn xuất được khi bản trước đang mở trong Excel.
- Công thức thành tiền/Tổng/VAT được giữ trong file và đặt chế độ tự tính lại khi mở bằng
  Excel hoặc phần mềm bảng tính tương thích. Merge, styles, hidden sheets, ảnh, page setup và
  print area của template được bảo toàn trong phạm vi hỗ trợ OOXML của `openpyxl`.
- Mỗi lần chạy, phần mềm ghi log vào `logs/app-YYYY-MM-DD.log` ngay cạnh file `.exe`
  (hoặc cạnh thư mục source khi phát triển). Log tự xoay khi đạt 5 MB và giữ tối đa 5 bản cũ.
  Lỗi xuất XLSX hiển thị mã `TECH XLSX.01` cùng mã tham chiếu để đối chiếu traceback trong log;
  phần mềm không khởi chạy hay đóng tiến trình Excel.
- Khi xuất hàng loạt, bước khớp/đối soát chạy ở nền để giao diện không bị đứng. Mỗi hóa đơn chỉ
  được khớp một lần cho lần xuất đó và trạng thái các ảnh được ghi SQLite trong một transaction.

## OCR trong ứng dụng chính

OCR API Lab ở trên chỉ là ứng dụng thử nghiệm độc lập. Ứng dụng chính không mở
cửa sổ Lab, không dùng session của Lab và không phụ thuộc vào database của Lab.

Trong ứng dụng chính, người dùng cấu hình một API đang hoạt động bằng cách mở
**Cài đặt** ở mép phải thanh công cụ. Endpoint, provider, model và timeout được lưu trong
dữ liệu ứng dụng. Có thể nhập nhiều API key (mỗi dòng một key), chọn số ảnh xử lý
song song và nhập/xuất toàn bộ cấu hình bằng file JSON. Các API key được lưu trực
tiếp trong `ocr_settings.json`. Prompt và schema đầu ra do ứng dụng quản lý nội bộ.

Sau khi cấu hình, người dùng chỉ cần xoay ảnh nếu cần rồi bấm **Nhận diện**, hoặc
bấm **Nhận diện tất cả ảnh** để xử lý song song các ảnh chưa có kết quả hợp lệ trong
hồ sơ đang mở. Mỗi API key giữ tối đa một request đang chạy; kết quả hợp lệ đã lưu
được dùng lại và dữ liệu bảng người dùng đã sửa không bị ghi đè.
Ứng dụng tự lưu góc xoay, phát hiện vùng giấy và tạo JPEG đầu vào; nếu không phát
hiện được vùng thì dùng toàn bộ ảnh đã xoay. Sau đó ứng dụng chạy chuỗi: gửi ảnh
đã chuẩn bị → chuẩn hóa kết quả → khớp danh mục
sản phẩm → tự điền kết quả từ 50 điểm trở lên → đối soát dữ liệu. Kết quả từ 50
đến dưới 90 vẫn được điền nhưng giữ nền vàng và tooltip yêu cầu kiểm tra lại; từ
90 trở lên được xem là khớp chắc chắn. Toàn bộ bước khớp và đối soát chạy nền,
không có màn hình hay tab trung gian. Khi người dùng sửa tên/mã/đơn vị của một
dòng OCR, hệ thống giữ nguyên nội dung và không fuzzy-match lại; chỉ tên trùng
chính xác danh mục hoặc sản phẩm do người dùng chọn từ gợi ý mới được gắn ID.
Mô tả OCR nguyên bản được học thành alias ngay khi ảnh xác nhận thành công.

## Chức năng đã có

- Tạo, mở, sửa, lưu và xóa hồ sơ.
- Lưu dữ liệu trong SQLite, có migration phiên bản đầu.
- Thêm nhiều ảnh bằng hộp chọn file hoặc kéo-thả.
- Sao chép ảnh vào vùng dữ liệu riêng, không sửa file gốc.
- Hiển thị thumbnail và xem ảnh cạnh bảng phiếu xuất kho.
- Khung ảnh hỗ trợ zoom bằng con lăn, kéo để di chuyển, fit, xem 1:1 và xoay 90°.
- Đọc đúng chiều ảnh theo EXIF; hỗ trợ JPEG, PNG, BMP, TIFF và HEIC/HEIF.
- Tạo thumbnail riêng khi nhập ảnh để danh sách tải nhanh; file gốc được giữ nguyên và kiểm tra bằng checksum.
- Ứng dụng chính chỉ hiển thị thao tác xoay; góc xoay được tự lưu mà không cần mở chế độ chỉnh ảnh.
- Trước khi OCR, ứng dụng tự phát hiện/cắt vùng giấy trong nền; nếu không phát hiện được thì OCR toàn bộ ảnh đã xoay.
- Ảnh người dùng xem và JPEG gửi OCR được lưu riêng nên thao tác cắt ngầm không thay đổi khung xem.
- OCR hàng loạt dùng pool API key để xử lý song song theo giới hạn cấu hình, dùng lại payload còn hợp lệ và lưu trạng thái từng ảnh.
- OCR API Lab vẫn giữ các công cụ kéo bốn góc, preset và so sánh ảnh để phục vụ thử nghiệm nâng cao.
- Mỗi ảnh có trạng thái OCR; nút nhận dạng gọi API và tự khớp kết quả với danh mục sản phẩm.
- Khớp sản phẩm và đối soát chạy tự động ở nền; kết quả chắc chắn được điền thẳng,
  còn lỗi hoặc dữ liệu thiếu được đánh dấu ngay trên dòng tương ứng.
- Có thể chuyển hồ sơ mà không mất dữ liệu đang nhập; nút **Lưu** ghi toàn bộ hồ sơ
  có thay đổi đang được giữ trong bộ nhớ.
- Kết quả OCR chưa xác nhận vẫn được lưu nhưng không học alias. Enter xác nhận dòng
  hiện tại; khi toàn bộ dòng đã xác nhận, hoặc khi bấm **XÁC NHẬN**, dữ liệu ảnh và
  trạng thái `confirmed` được lưu ngay trong cùng một transaction SQLite.
- Sửa ảnh đã xác nhận cập nhật ngay trạng thái về `review`. Alias chỉ được học khi
  ảnh xác nhận thành công; chỉnh số lượng hoặc đơn giá không làm học alias.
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
- Mỗi hồ sơ có một danh mục sản phẩm/báo giá riêng; chuyển hồ sơ sẽ đổi toàn bộ
  phạm vi tìm kiếm, gợi ý và đối chiếu giá. Xóa hồ sơ sẽ xóa danh mục đi kèm.
- Nhập bảng giá `.xlsx`/`.xlsm` qua bước xem trước, tự nhận diện nhóm, tên, đơn vị,
  xuất xứ, quy cách, đơn giá và ghi chú từ file mẫu nhiều vùng tiêu đề.
- **Gộp/cập nhật** giữ sản phẩm cũ, thêm sản phẩm mới và cập nhật các trường có dữ
  liệu trong file. **Thay thế** xóa toàn bộ danh mục/lịch sử giá của riêng hồ sơ rồi
  nhập lại file mới; dòng hóa đơn còn sản phẩm tương ứng được nối lại và tính lại
  đơn giá, thành tiền theo danh mục mới.
- Chọn sản phẩm từ danh mục để tự điền tên/quy cách, mã nội bộ, đơn vị và đơn giá
  vào bảng mặt hàng; liên kết `product_id` được giữ khi lưu hồ sơ.
- Khi sửa cột tên trên bảng chính, danh sách gợi ý chỉ hiển thị tên sản phẩm;
  phần tên còn lại được in đậm. Enter/Tab xác nhận và tự điền tên, mã, đơn vị, giá.
- Có thể nhập tên tự do. Sửa tên của dòng đã liên kết sẽ bỏ `product_id` nhưng giữ
  nguyên mã, đơn vị và giá để tránh mất dữ liệu ngoài ý muốn.
- Mã nội bộ được cấp tuần tự theo dạng `SP-000001` và không thay đổi khi import lại.
- Alias OCR đã xác nhận được dùng chung theo `product_key`, nhưng kết quả gợi ý cuối
  cùng luôn phải tồn tại trong danh mục của hồ sơ đang mở và dùng giá của hồ sơ đó.
- Cảnh báo khi rời hồ sơ có thay đổi chưa lưu.

## Nhập bảng giá sản phẩm

1. Tạo hoặc mở hồ sơ, sau đó bấm **Danh mục sản phẩm** trên thanh công cụ.
2. Chọn **Nhập từ Excel…** và chọn file `.xlsx`/`.xlsm`.
3. Kiểm tra các dòng hợp lệ, cảnh báo và dòng bị bỏ qua trong màn hình xem trước.
4. Nếu hồ sơ đã có báo giá, chọn **Thay thế** hoặc **Gộp/cập nhật**.
5. Xác nhận import. Khi nhập hóa đơn, bấm **Tra sản phẩm…** để tìm và tự điền dữ liệu.

File Excel `.xls` đời cũ chưa được đọc trực tiếp; hãy mở và lưu lại thành `.xlsx` trước khi nhập.

## Chạy kiểm thử

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s app\tests -v
```

Smoke test riêng cho luồng xuất bằng template thật:

```powershell
.\.venv\Scripts\python.exe .\scripts\smoke_test_excel_export.py
```

## Build bản Windows portable

Script build chạy test, smoke test, PyInstaller onedir và đóng gói ZIP:

```powershell
.\scripts\build_windows.ps1
```

Artifact được tạo tại `outputs/PhanMemXuatKho-portable.zip`. Bản portable tạo
`logs/` cạnh `PhanMemXuatKho.exe` ngay lần chạy đầu tiên.
