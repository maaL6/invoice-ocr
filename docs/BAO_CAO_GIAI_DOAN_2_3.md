# BÁO CÁO TỔNG HỢP TRIỂN KHAI GIAI ĐOẠN 2–3

## Engine khớp sản phẩm, đối soát nghiệp vụ và xuất bảng tổng hợp

| Thuộc tính | Nội dung |
|---|---|
| Hệ thống | Invoice OCR – OCR API Lab |
| Phạm vi | Từ đầu ra OCR Giai đoạn 1 đến hết Giai đoạn 3 |
| Phiên bản báo cáo | 1.0 |
| Ngày lập | 26/07/2026 |
| Trạng thái | Đã triển khai, kiểm thử và sẵn sàng vận hành nội bộ |

## 1. Tóm tắt điều hành

Giai đoạn 2 và Giai đoạn 3 hoàn thiện phần lõi nghiệp vụ sau OCR. Hệ thống không chỉ
đọc nội dung hóa đơn mà còn chuyển dữ liệu OCR thành các dòng sản phẩm có định danh,
đơn giá chuẩn, trạng thái kiểm soát và khả năng xuất báo cáo theo mẫu Excel thực tế.

Giải pháp được thiết kế theo nguyên tắc **human-in-the-loop**: máy tự động chuẩn hóa,
gợi ý và đối soát; người dùng có quyền sửa OCR, xác nhận sản phẩm và loại bỏ dòng sai
trước khi dữ liệu được đưa vào bảng tổng hợp. Mọi lần sửa quan trọng đều được giữ lại
trong đầu ra JSON để phục vụ truy vết.

Kết quả chính:

- Nhập và quản lý bảng giá sản phẩm có lịch sử thay đổi.
- Khớp sản phẩm bằng tên, mã, quy cách, đơn vị và giá; ưu tiên quy cách để phân biệt biến thể.
- Học alias từ lựa chọn thủ công nhằm tăng độ chính xác ở các lần xử lý sau.
- Đối soát số lượng, đơn giá và thành tiền bằng số học thập phân chính xác.
- Phân loại rõ dòng hợp lệ, lệch giá, lệch phép tính, thiếu dữ liệu hoặc chưa khớp.
- Quản lý nhiều ảnh trong một phiên, sửa từng ảnh, lưu hàng loạt và xuất bản Excel mới.
- Bảo toàn template, chèn dòng sản phẩm đúng vị trí và cập nhật công thức Tổng/VAT.
- Chạy khớp và chuẩn bị xuất ở nền để không làm đứng giao diện.

## 2. Phạm vi và đầu vào hệ thống

### 2.1. Điểm bắt đầu

Giai đoạn 1 cung cấp dữ liệu OCR theo schema `invoice-table/1.0`, trong đó mỗi dòng gồm:

- số thứ tự;
- tên, nhãn hiệu và quy cách;
- mã sản phẩm;
- đơn vị tính;
- số lượng yêu cầu và số lượng thực xuất;
- đơn giá;
- thành tiền;
- độ tin cậy OCR nếu API cung cấp.

Giai đoạn 2–3 không phụ thuộc vào một nhà cung cấp VLM cụ thể. Miễn đầu ra được chuẩn
hóa về schema trên, toàn bộ logic khớp, đối soát và xuất file được xử lý nội bộ.

### 2.2. Nguồn dữ liệu chuẩn

Bảng giá `.xlsx` hoặc `.xlsm` là nguồn danh mục sản phẩm chuẩn. Bộ nhập tự phát hiện
hàng tiêu đề lặp, nhóm hàng và các cột tên, đơn vị, xuất xứ, quy cách, định mức in,
đơn giá, ghi chú và ngày hiệu lực.

Mỗi sản phẩm được định danh bằng `product_key` tạo từ tổ hợp đã chuẩn hóa:

```text
product_key = SHA-256(tên sản phẩm | đơn vị | quy cách)
```

Cách định danh này giúp cập nhật đúng sản phẩm cũ, đồng thời vẫn phân biệt các biến thể
có cùng tên nhưng khác đơn vị hoặc quy cách.

## 3. Kiến trúc xử lý tổng thể

```mermaid
flowchart LR
    A["Kết quả OCR có thể sửa"] --> B["Chuẩn hóa dữ liệu"]
    C["Bảng giá sản phẩm"] --> D["Danh mục + alias trong SQLite"]
    D --> E["Cache khớp trong RAM"]
    B --> F["Engine khớp sản phẩm"]
    E --> F
    F --> G["Kết quả khớp Giai đoạn 2"]
    G --> H["Engine đối soát nghiệp vụ"]
    H --> I["Kết quả kiểm toán Giai đoạn 3"]
    I --> J["Lưu phiên nhiều ảnh"]
    J --> K["Xuất Excel từ template"]
    L["Xác nhận/sửa thủ công"] --> F
    L --> M["Học alias"]
    M --> D
```

Các thành phần lõi được tách riêng:

| Thành phần | Trách nhiệm |
|---|---|
| `ProductExcelService` | Đọc, nhận diện cấu trúc và chuẩn hóa bảng giá |
| `ProductRepository` | Lưu sản phẩm, alias, lịch sử giá và lịch sử nhập |
| `ProductMatcher` | Sinh ứng viên, chấm điểm và xếp hạng sản phẩm |
| `InvoiceBusinessEngine` | Áp giá, tính thành tiền và phân loại cảnh báo |
| `OcrSessionStore` | Lưu trạng thái OCR/sửa/lô của từng ảnh |
| `InvoiceExcelExportService` | Tạo bản Excel mới từ template và cập nhật công thức |

## 4. Giai đoạn 2 – Engine khớp sản phẩm

### 4.1. Mục tiêu

Biến mô tả OCR chưa ổn định thành một sản phẩm chuẩn trong bảng giá mà không đánh đổi
độ chính xác giữa các biến thể gần giống nhau. Ví dụ, mã `024` và `027`, định lượng
`70gsm` và `80gsm`, hoặc quy cách `0,5 mm` và `0,7 mm` phải được xem là các tín hiệu
phân biệt quan trọng.

### 4.2. Chuẩn hóa dữ liệu

Tên OCR, mã, alias và thông tin danh mục được chuẩn hóa bằng các bước:

1. chuyển chữ thường;
2. chuẩn Unicode NFKD;
3. loại dấu tiếng Việt và chuyển `đ` thành `d`;
4. loại ký tự không phải chữ hoặc số;
5. chuẩn hóa khoảng trắng.

Việc chuẩn hóa giúp so sánh ổn định trước lỗi dấu, viết hoa/thường và dấu câu, trong
khi vẫn giữ các chữ số mang ý nghĩa mã hoặc quy cách.

### 4.3. Sinh tập ứng viên

Engine sử dụng hai đường khớp:

- **Exact alias:** tra trực tiếp chuỗi chuẩn hóa trong bảng alias. Đây là đường nhanh
  và được ưu tiên khi tên OCR đã từng được xác nhận.
- **Fuzzy matching:** nếu không có exact alias, dùng đồng thời `WRatio` và
  `token_sort_ratio` của RapidFuzz. Engine lấy tập hợp ứng viên tốt nhất từ cả hai
  phép đo, sau đó mới chấm điểm theo ngữ cảnh.

Danh mục và alias được nạp thành snapshot trong RAM. Vì vậy, thao tác khớp không phải
truy vấn SQLite cho từng dòng hóa đơn.

### 4.4. Công thức chấm điểm theo ngữ cảnh

Khi OCR có bằng chứng quy cách, trọng số cơ sở là:

| Tín hiệu | Trọng số |
|---|---:|
| Tên/alias | 60% |
| Quy cách | 30% |
| Đơn vị | 6% |
| Đơn giá | 4% |

Khi không có quy cách rõ ràng, trọng số được chuyển thành:

| Tín hiệu | Trọng số |
|---|---:|
| Tên/alias | 82% |
| Đơn vị | 6% |
| Đơn giá | 12% |

Chỉ các tín hiệu thực sự có dữ liệu mới tham gia; tổng điểm được chuẩn hóa theo tổng
trọng số hiện hữu. Đơn giá là tín hiệu hỗ trợ, không được phép lấn át quy cách.

Để tránh khớp nhầm biến thể, nếu tập chữ số trong quy cách OCR xung đột với tập chữ số
trong quy cách danh mục, điểm quy cách bị chặn tối đa ở mức 20. Cơ chế này xử lý trực
tiếp các trường hợp như `024/027`, `100/200` hoặc `0,5/0,7`.

### 4.5. Ngưỡng quyết định

| Điểm | Trạng thái | Ý nghĩa vận hành |
|---:|---|---|
| `>= 80` | `OK` | Có thể sử dụng tự động |
| `50–<80` | `WARNING` | Có ứng viên nhưng cần người dùng kiểm tra |
| `< 50` | `UNKNOWN` | Không đủ tin cậy để ánh xạ |

Ngay cả khi tên khớp chính xác, nếu hai biến thể đứng đầu chênh nhau dưới 2 điểm,
engine trả `EXACT_ALIAS_AMBIGUOUS_SPEC` thay vì tự động chọn im lặng.

### 4.6. Cơ chế học từ người dùng

Khi người dùng chọn lại sản phẩm đúng, chuỗi OCR được lưu thành alias có nguồn
`ocr_confirmed` và độ tin cậy 1.0. Một alias chuẩn hóa chỉ ánh xạ tới một sản phẩm;
nếu người dùng sửa quyết định, ánh xạ mới thay thế ánh xạ cũ để không tạo mơ hồ.

Sau khi học, cache được nạp lại và cùng cách viết OCR sẽ khớp chính xác 100% ở lần sau.
Đây là cơ chế học có kiểm soát, không tự huấn luyện từ các gợi ý chưa được xác nhận.

### 4.7. Đầu ra Giai đoạn 2

Schema `invoice-table-matched/2.0` lưu:

- dữ liệu OCR gốc và dữ liệu đã sửa;
- sản phẩm, SKU và quy cách được chọn;
- loại khớp, điểm và các ứng viên thay thế;
- số lượng dòng `OK`, `WARNING`, `UNKNOWN`;
- danh sách `manual_corrections` để truy vết.

## 5. Giai đoạn 3 – Sửa OCR và đối soát nghiệp vụ

### 5.1. Sửa OCR có kiểm soát

Người dùng có thể sửa trực tiếp từng ô OCR trước khi khớp lại, xóa dòng nhận dạng thừa
và hoàn tác về kết quả ban đầu. Khi một ô thay đổi, hệ thống tự động:

1. cập nhật mô hình OCR đã hiệu chỉnh;
2. chạy lại engine khớp sản phẩm;
3. chạy lại engine đối soát;
4. đánh dấu ô đã sửa;
5. cập nhật danh sách thay đổi gốc/mới.

Do đó, lỗi OCR có tính quyết định như `027` thành `024` không bị truyền âm thầm sang
sản phẩm hoặc đơn giá sai.

### 5.2. Phương án áp giá

Thứ tự nguồn giá được xác định rõ:

1. `VARIANT_CATALOG`: giá của sản phẩm có quy cách cụ thể;
2. `MASTER_CATALOG`: giá chuẩn của sản phẩm trong danh mục;
3. `INVOICE_FALLBACK`: sản phẩm đã khớp nhưng danh mục chưa có giá;
4. `INVOICE_VLM`: chưa khớp sản phẩm, tạm giữ giá OCR để tham khảo.

Giá dùng để xuất chính thức là giá danh mục khi có. Giá OCR vẫn được giữ lại để phát
hiện chênh lệch thay vì bị ghi đè và mất dấu vết.

### 5.3. Tính toán chính xác

Số lượng, đơn giá và thành tiền được chuyển sang `Decimal`, hỗ trợ các cách ghi số phổ
biến của Việt Nam như `1.000`, `1,000`, `1.234,50` hoặc `1,234.50`. Không sử dụng số
thực nhị phân cho quyết định tiền tệ.

Hai phép kiểm tra được thực hiện:

```text
Thành tiền ghi trên hóa đơn ?= Số lượng × Đơn giá OCR
Thành tiền chuẩn          ?= Số lượng × Đơn giá danh mục
```

Sai số tiền tệ cho phép mặc định là `0,01`.

### 5.4. Thứ tự phân loại cảnh báo

Engine áp dụng thứ tự ưu tiên sau để mỗi dòng có một nguyên nhân chính rõ ràng:

| Ưu tiên | Trạng thái | Điều kiện |
|---:|---|---|
| 1 | `UNKNOWN` | Sản phẩm chưa được xác nhận trong bảng giá |
| 2 | `WARNING_DATA` | Thiếu số lượng, giá áp dụng hoặc thành tiền |
| 3 | `WARNING_MATH` | Phép tính trên hóa đơn không khớp |
| 4 | `WARNING_PRICE` | Giá OCR khác giá danh mục |
| 5 | `WARNING_MATH` | Thành tiền chuẩn vẫn không khớp hóa đơn |
| 6 | `WARNING_MATCH` | Sản phẩm mới khớp ở mức cảnh báo |
| 7 | `OK` | Tất cả điều kiện hợp lệ |

Giao diện sử dụng màu sắc và tooltip để người dùng nhận biết nhanh nguyên nhân, nhưng
trạng thái dạng chữ luôn được giữ để không phụ thuộc riêng vào màu.

### 5.5. Đầu ra Giai đoạn 3

Schema `invoice-audit/3.0` gồm:

- SKU, tên chuẩn, đơn vị và điểm tin cậy;
- số lượng, giá OCR, giá áp dụng và thành tiền tính lại;
- nguồn giá;
- trạng thái và thông báo cảnh báo;
- lịch sử sửa OCR;
- tổng số dòng theo từng nhóm trạng thái.

## 6. Quản lý phiên nhiều ảnh

Mỗi ảnh là một tài liệu độc lập trong cùng phiên tổng hợp. Trạng thái được lưu vào
SQLite gồm ngày hóa đơn, ghi chú, kết quả OCR gốc, kết quả đã sửa, phản hồi API và cờ
đã thêm vào lô.

Các chức năng vận hành:

- chọn nhiều ảnh và OCR toàn bộ ảnh chưa xử lý;
- chuyển ảnh mà không mất dữ liệu;
- sắp xếp tự nhiên theo tên hoặc đưa ảnh lên/xuống;
- tự chuyển tới ảnh chưa duyệt tiếp theo sau khi lưu;
- xóa dòng OCR thừa và đánh lại số thứ tự;
- lưu tất cả ảnh hợp lệ rồi xuất lại thành một bản Excel mới.

Thông tin doanh nghiệp, địa chỉ, MST và ngày tạo file được tách thành **thông tin chung
của file Excel**. Ngày hóa đơn và ghi chú là **thông tin riêng của từng ảnh**.

## 7. Phương án xuất Excel

### 7.1. Nguyên tắc

Hệ thống sử dụng `data/template xuất kho.xls` làm mẫu nguồn và luôn tạo file `.xlsx`
mới. Template không bị sửa và file đã xuất trước đó không bị ghi đè; tên mới lần lượt
có hậu tố `(2)`, `(3)`, ... nếu cần.

### 7.2. Ánh xạ dữ liệu

| Dữ liệu | Vị trí/Quy tắc |
|---|---|
| Tên doanh nghiệp | Dòng 15, chuyển IN HOA và in đậm |
| Địa chỉ | Dòng 16, giữ nguyên và in đậm |
| MST | Chỉ ghi số vào `C17`; nhãn `MST:` giữ từ template |
| Ngày tạo file | Ô gộp `E18:F18`, dạng `Ngày d tháng m năm yyyy` |
| Ngày hóa đơn | Cột STT ở dòng đầu của hóa đơn nếu có |
| STT tự động | Đánh số `1..n` nếu toàn bộ lô không có ngày hóa đơn |
| Ghi chú | Cột G, chỉ ghi ở dòng đầu của mỗi hóa đơn |

### 7.3. Bảo toàn template và công thức

Service tự tìm hàng tiêu đề `STT → Ghi chú` và ba dòng tổng bằng chữ ký nội dung,
không phụ thuộc cứng hoàn toàn vào số dòng. Dòng sản phẩm mới được chèn ngay trước
khối Tổng/VAT nên nội dung phía dưới được đẩy xuống, không bị ghi đè.

Trước khi lưu, hệ thống cập nhật:

```text
Tổng trước VAT = SUM(cột Thành tiền của các dòng sản phẩm)
Thuế VAT       = Tổng trước VAT × tỷ lệ đọc từ nhãn VAT
Tổng sau VAT   = Tổng trước VAT + Thuế VAT
```

Microsoft Excel COM được dùng để đọc template `.xls` cũ và lưu sang `.xlsx`, nhờ đó
giữ được định dạng, ô gộp, chiều cao dòng và các đặc tính của mẫu gốc.

## 8. Tối ưu hiệu năng và độ ổn định

- Danh mục và alias được cache trong RAM.
- Khớp fuzzy chỉ chấm sâu trên tập ứng viên rút gọn.
- Khi lưu tất cả và xuất, khớp/đối soát chạy ở background thread.
- Mỗi hóa đơn chỉ được khớp một lần cho một lần xuất; kết quả được tái sử dụng cho Excel.
- Trạng thái nhiều ảnh và các thiết lập chung được ghi bằng transaction SQLite hàng loạt.
- Excel chạy nền; giao diện phản hồi ngay và khóa nút xuất để tránh chạy trùng.
- Mỗi lần xuất tạo đường dẫn mới, nên file Excel cũ đang mở không chặn lần xuất sau.

Bài kiểm tra hiệu năng giao diện mô phỏng một lần khớp mất 350 ms cho thấy thao tác bấm
nút trả quyền điều khiển dưới 200 ms; công việc nặng tiếp tục ở nền.

## 9. An toàn dữ liệu

- API key chỉ tồn tại trong bộ nhớ của phiên chạy, không lưu cùng profile.
- SQLite cục bộ, ảnh hóa đơn và file xuất được loại khỏi Git.
- Template nguồn được mở chỉ đọc và không bị thay đổi.
- Các lỗi chưa khớp sản phẩm chặn thao tác lưu/xuất chính thức.
- Kết quả OCR gốc, kết quả đã sửa và lịch sử chỉnh sửa được giữ tách biệt để truy vết.

## 10. Kiểm thử và tiêu chí nghiệm thu

Hệ thống hiện có **106 kiểm thử tự động**, bao phủ:

- migration và repository SQLite;
- nhập bảng giá và lịch sử giá;
- chuẩn hóa tiếng Việt và khớp fuzzy;
- phân biệt biến thể bằng quy cách;
- học alias từ xác nhận thủ công;
- đối soát giá, dữ liệu và phép tính;
- sửa/xóa OCR và khôi phục trạng thái theo ảnh;
- sắp xếp ảnh, lưu lô và xuất bản mới;
- metadata Excel, ngày tạo file, STT, ghi chú và công thức Tổng/VAT;
- tính phản hồi của giao diện khi xuất nền.

Kết quả kiểm thử gần nhất: **106/106 đạt**; biên dịch toàn bộ package Python thành công.

## 11. Giới hạn hiện tại và khuyến nghị

### 11.1. Giới hạn

- Xuất từ template `.xls` yêu cầu Microsoft Excel và `pywin32` trên Windows.
- Độ chính xác đầu vào vẫn phụ thuộc chất lượng ảnh và VLM ở Giai đoạn 1.
- Ngưỡng 80/50 phù hợp với danh mục hiện tại nhưng cần đánh giá lại nếu quy mô hoặc
  chủng loại sản phẩm thay đổi lớn.
- Ứng dụng hiện tối ưu cho một người dùng trên một máy, chưa phải mô hình nhiều người
  cùng ghi một cơ sở dữ liệu.

### 11.2. Khuyến nghị tiếp theo

1. Thu thập tập hóa đơn đã xác nhận để đo Precision/Recall theo từng nhóm sản phẩm.
2. Theo dõi tỷ lệ `WARNING` và `UNKNOWN` nhằm điều chỉnh ngưỡng bằng dữ liệu thực tế.
3. Bổ sung nhật ký xuất file có checksum để phục vụ kiểm toán nội bộ.
4. Đóng gói ứng dụng Windows và kiểm tra trên máy người dùng không có môi trường Python.
5. Nếu triển khai nhiều người dùng, tách session store sang dịch vụ cơ sở dữ liệu tập trung.

## 12. Kết luận

Giai đoạn 2–3 đã chuyển đầu ra OCR thành một quy trình nghiệp vụ hoàn chỉnh: sản phẩm
được ánh xạ theo danh mục và quy cách, sai lệch được phát hiện có giải thích, người dùng
có thể hiệu chỉnh có truy vết, và kết quả được tổng hợp vào đúng template Excel mà không
làm mất dữ liệu hoặc ghi đè bản cũ.

Kiến trúc hiện tại phù hợp để vận hành nội bộ, đồng thời đủ tách lớp để tiếp tục nâng cấp
thuật toán khớp, thay VLM hoặc thay định dạng báo cáo mà không phải viết lại toàn hệ thống.
