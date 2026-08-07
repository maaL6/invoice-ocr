from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import re
import time

from app.services.invoice_business_engine import InvoiceAuditResult, decimal_json


EXCEL_FILE_FORMATS: dict[str, int] = {
    ".xlsx": 51,
    ".xls": 56,
    ".xlsm": 52,
    ".xlsb": 50,
}
DEFAULT_EXPORT_SUFFIX = ".xlsx"


@dataclass(frozen=True, slots=True)
class InvoiceExportRow:
    document_date: str
    product_name: str
    unit: str
    quantity: Decimal | None
    unit_price: Decimal | None
    amount: Decimal | None
    note: str = ""


@dataclass(frozen=True, slots=True)
class InvoiceExportMetadata:
    company_name: str = ""
    company_address: str = ""
    tax_id: str = ""
    created_date: str = ""


class InvoiceExcelExportService:
    """Xuất bản tổng hợp từ template BIFF `.xls` bằng Excel, không sửa file gốc."""

    HEADER_SIGNATURE = (
        "stt",
        "ten hang hoa",
        "don vi",
        "so luong",
        "don gia",
        "thanh tien",
        "ghi chu",
    )
    SUBTOTAL_LABEL = "tong cong chua bao gom thue vat"
    VAT_LABEL_PREFIX = "thue vat"
    GRAND_TOTAL_LABEL = "tong cong bao gom thue vat"

    def export(
        self,
        template_path: Path | str,
        output_path: Path | str,
        rows: list[InvoiceExportRow],
        metadata: InvoiceExportMetadata | None = None,
    ) -> Path:
        template = Path(template_path).expanduser().resolve()
        output = Path(output_path).expanduser().resolve()
        if not template.is_file():
            raise FileNotFoundError(f"Không tìm thấy template Excel: {template}")
        if not rows:
            raise ValueError("Chưa có dòng dữ liệu nào để xuất Excel.")
        export_metadata = metadata or InvoiceExportMetadata()
        missing_metadata = [
            label
            for label, value in (
                ("tên doanh nghiệp", export_metadata.company_name),
                ("địa chỉ", export_metadata.company_address),
                ("mã số thuế", export_metadata.tax_id),
                ("ngày tạo file", export_metadata.created_date),
            )
            if not value.strip()
        ]
        if missing_metadata:
            raise ValueError(
                "Thiếu thông tin bắt buộc: " + ", ".join(missing_metadata) + "."
            )
        if parse_document_date(export_metadata.created_date) is None:
            raise ValueError("Ngày tạo file phải có định dạng dd.mm.yyyy.")
        output = normalize_export_path(output)
        file_format = EXCEL_FILE_FORMATS[output.suffix.lower()]
        output = next_available_export_path(output)
        output.parent.mkdir(parents=True, exist_ok=True)

        try:
            import pythoncom
            import pywintypes
            import win32com.client
        except ImportError as error:
            raise RuntimeError(
                "Máy cần Microsoft Excel và pywin32 để đọc template .xls cũ."
            ) from error

        def com_retry(func, max_retries=10, delay=0.2):
            for attempt in range(max_retries):
                try:
                    return func()
                except pywintypes.com_error as err:
                    if (
                        getattr(err, "hresult", None) in (-2147418111, -2147417846)
                        and attempt < max_retries - 1
                    ):
                        time.sleep(delay)
                        continue
                    raise

        excel = workbook = None
        pythoncom.CoInitialize()
        try:
            excel = win32com.client.DispatchEx("Excel.Application")
            excel.Visible = False
            excel.DisplayAlerts = False
            excel.ScreenUpdating = False
            excel.EnableEvents = False
            excel.Interactive = False

            workbook = com_retry(
                lambda: excel.Workbooks.Open(
                    Filename=str(template),
                    UpdateLinks=0,
                    ReadOnly=True,
                    IgnoreReadOnlyRecommended=True,
                )
            )
            com_retry(lambda: workbook.SaveAs(str(output), FileFormat=file_format))
            sheet, header_row = self._find_target_sheet(workbook)
            self._write_export_metadata(sheet, export_metadata)
            subtotal_row, _vat_row, grand_total_row = self._find_summary_rows(
                sheet, header_row
            )
            last_product_row = self._find_last_product_row(sheet, header_row)
            if last_product_row > grand_total_row:
                self._move_summary_after_last_product(
                    sheet,
                    subtotal_row,
                    grand_total_row,
                    last_product_row,
                )
                subtotal_row, _vat_row, _grand_total_row = self._find_summary_rows(
                    sheet, header_row
                )
            start_row = subtotal_row
            has_product_style_row = last_product_row > header_row

            # Chèn dòng thật sự ngay trước khối Tổng/VAT để mọi nội dung phía dưới
            # được đẩy xuống, tuyệt đối không ghi đè các dòng tổng hay phần ký tên.
            com_retry(
                lambda: sheet.Rows(f"{start_row}:{start_row + len(rows) - 1}").Insert(
                    Shift=-4121,
                    CopyOrigin=0,
                )
            )

            # Template trống đặt khối Tổng/VAT ngay dưới hàng tiêu đề nên không có
            # dòng sản phẩm mẫu. Sau khi chèn, dòng Tổng đầu tiên đã được đẩy xuống;
            # dùng chính định dạng bảng của dòng đó rồi loại bỏ kiểu in đậm/nền tổng.
            style_source_row = (
                start_row - 1
                if has_product_style_row
                else start_row + len(rows)
            )

            stt_values = export_stt_values(rows)
            for offset, row in enumerate(rows):
                target_row = start_row + offset
                source = sheet.Range(f"A{style_source_row}:I{style_source_row}")
                target = sheet.Range(f"A{target_row}:I{target_row}")
                com_retry(lambda: source.Copy())
                com_retry(lambda: target.PasteSpecial(Paste=-4122))
                target.RowHeight = source.RowHeight
                if not has_product_style_row:
                    self._convert_summary_style_to_product_style(sheet, target_row)
                target.ClearContents()

                stt_value = stt_values[offset]
                if isinstance(stt_value, str):
                    sheet.Cells(target_row, 1).NumberFormat = "@"
                    sheet.Cells(target_row, 1).Value = stt_value
                elif isinstance(stt_value, int):
                    sheet.Cells(target_row, 1).NumberFormat = "0"
                    sheet.Cells(target_row, 1).Value = stt_value
                sheet.Cells(target_row, 2).Value = row.product_name
                sheet.Cells(target_row, 3).Value = row.unit
                sheet.Cells(target_row, 4).Value = decimal_json(row.quantity)
                sheet.Cells(target_row, 5).Value = decimal_json(row.unit_price)
                if row.quantity is not None and row.unit_price is not None:
                    sheet.Cells(target_row, 6).Formula = f"=D{target_row}*E{target_row}"
                else:
                    sheet.Cells(target_row, 6).Value = decimal_json(row.amount)
                sheet.Cells(target_row, 7).Value = row.note

            excel.CutCopyMode = False
            subtotal_row, vat_row, grand_total_row = self._find_summary_rows(
                sheet, header_row
            )
            sheet.Cells(subtotal_row, 6).Formula = (
                f"=SUM(F{header_row + 1}:F{subtotal_row - 1})"
            )
            vat_percent = self._vat_percent(sheet.Cells(vat_row, 2).Value)
            sheet.Cells(vat_row, 6).Formula = f"=F{subtotal_row}*{vat_percent}%"
            sheet.Cells(grand_total_row, 6).Formula = (
                f"=SUM(F{subtotal_row}:F{vat_row})"
            )
            com_retry(lambda: workbook.Application.CalculateFull())
            com_retry(lambda: workbook.Save())
            com_retry(lambda: workbook.Close(SaveChanges=True))
            workbook = None
            return output
        except Exception as error:
            if isinstance(error, pywintypes.com_error) and getattr(
                error, "hresult", None
            ) in (-2147418111, -2147417846):
                raise RuntimeError(
                    "Không thể xuất file Excel: Excel đang bận hoặc có cửa sổ thông báo ẩn. "
                    "Vui lòng đóng tất cả file Excel trong Task Manager và thử lại."
                ) from error
            raise RuntimeError(f"Không thể xuất file Excel: {error}") from error
        finally:
            if workbook is not None:
                try:
                    workbook.Close(SaveChanges=False)
                except Exception:
                    pass
            if excel is not None:
                try:
                    excel.Interactive = True
                except Exception:
                    pass
                try:
                    excel.Quit()
                except Exception:
                    pass
            pythoncom.CoUninitialize()

    @staticmethod
    def _convert_summary_style_to_product_style(
        sheet: object, row_number: int
    ) -> None:
        row = sheet.Range(f"A{row_number}:I{row_number}")
        row.Font.Bold = False
        row.Font.Italic = False
        row.Interior.Pattern = -4142
        row.VerticalAlignment = -4107

        # Hai cột phụ H/I không được xuất dữ liệu. Giữ chúng sạch như các dòng
        # sản phẩm cũ thay vì mang đường viền trên của khối Tổng.
        sheet.Range(f"H{row_number}:I{row_number}").Borders.LineStyle = -4142
        sheet.Cells(row_number, 8).Borders(7).LineStyle = 1

    def _find_target_sheet(self, workbook: object) -> tuple[object, int]:
        for sheet in workbook.Worksheets:  # type: ignore[attr-defined]
            used = sheet.UsedRange
            first_row = int(used.Row)
            last_row = first_row + int(used.Rows.Count) - 1
            for row_number in range(first_row, min(last_row, first_row + 80) + 1):
                headers = tuple(
                    normalize_header(sheet.Cells(row_number, column).Value)
                    for column in range(1, 8)
                )
                if headers == self.HEADER_SIGNATURE:
                    return sheet, row_number
        raise ValueError("Không tìm thấy hàng tiêu đề STT → Ghi chú trong template.")

    @staticmethod
    def _write_export_metadata(
        sheet: object, metadata: InvoiceExportMetadata
    ) -> None:
        company_name = metadata.company_name.strip().upper()
        company_address = metadata.company_address.strip()
        tax_id = normalize_tax_id(metadata.tax_id)
        if company_name:
            sheet.Cells(15, 1).Value = company_name
        if company_address:
            sheet.Cells(16, 1).Value = company_address
        if tax_id:
            sheet.Cells(17, 3).NumberFormat = "@"
            sheet.Cells(17, 3).Value = tax_id
        sheet.Cells(18, 5).NumberFormat = "@"
        sheet.Cells(18, 5).Value = format_file_creation_date(metadata.created_date)
        sheet.Range("A15:I17").Font.Bold = True

    def _find_summary_rows(self, sheet: object, header_row: int) -> tuple[int, int, int]:
        last_row = int(sheet.Cells(sheet.Rows.Count, 2).End(-4162).Row)
        subtotal_row = vat_row = grand_total_row = 0
        for row_number in range(header_row + 1, last_row + 1):
            label = normalize_header(sheet.Cells(row_number, 2).Value)
            if label == self.SUBTOTAL_LABEL:
                subtotal_row = row_number
            elif label.startswith(self.VAT_LABEL_PREFIX):
                vat_row = row_number
            elif label == self.GRAND_TOTAL_LABEL:
                grand_total_row = row_number
        if not subtotal_row or not vat_row or not grand_total_row:
            raise ValueError(
                "Không tìm thấy đủ ba dòng Tổng trước VAT, Thuế VAT và Tổng sau VAT."
            )
        if not (subtotal_row < vat_row < grand_total_row):
            raise ValueError("Thứ tự các dòng Tổng/VAT trong template không hợp lệ.")
        return subtotal_row, vat_row, grand_total_row

    def _find_last_product_row(self, sheet: object, header_row: int) -> int:
        last_used_row = int(sheet.UsedRange.Row) + int(sheet.UsedRange.Rows.Count) - 1
        last_product_row = header_row
        summary_labels = {
            self.SUBTOTAL_LABEL,
            self.GRAND_TOTAL_LABEL,
        }
        for row_number in range(header_row + 1, last_used_row + 1):
            label = normalize_header(sheet.Cells(row_number, 2).Value)
            if not label or label in summary_labels or label.startswith(self.VAT_LABEL_PREFIX):
                continue
            if any(
                sheet.Cells(row_number, column).Value not in (None, "")
                for column in (4, 5, 6)
            ):
                last_product_row = row_number
        return last_product_row

    @staticmethod
    def _move_summary_after_last_product(
        sheet: object,
        subtotal_row: int,
        grand_total_row: int,
        last_product_row: int,
    ) -> None:
        row_count = grand_total_row - subtotal_row + 1
        destination_row = last_product_row + 1
        sheet.Rows(
            f"{destination_row}:{destination_row + row_count - 1}"
        ).Insert(Shift=-4121, CopyOrigin=0)
        source = sheet.Range(f"A{subtotal_row}:I{grand_total_row}")
        target = sheet.Range(
            f"A{destination_row}:I{destination_row + row_count - 1}"
        )
        source.Copy()
        target.PasteSpecial(Paste=-4104)
        for offset in range(row_count):
            sheet.Rows(destination_row + offset).RowHeight = sheet.Rows(
                subtotal_row + offset
            ).RowHeight
        sheet.Rows(f"{subtotal_row}:{grand_total_row}").Delete(Shift=-4162)

    @staticmethod
    def _vat_percent(value: object) -> str:
        match = re.search(r"(\d+(?:[.,]\d+)?)\s*%", str(value or ""))
        return match.group(1).replace(",", ".") if match else "8"


def export_rows_for_document(
    document_date: str,
    note: str,
    audits: list[InvoiceAuditResult],
) -> list[InvoiceExportRow]:
    return [
        InvoiceExportRow(
            document_date=document_date if index == 0 else "",
            product_name=audit.display_name,
            unit=audit.unit,
            quantity=audit.quantity,
            unit_price=audit.applied_price,
            amount=audit.calculated_amount,
            note=note if index == 0 else "",
        )
        for index, audit in enumerate(audits)
    ]


def export_stt_values(rows: list[InvoiceExportRow]) -> list[str | int | None]:
    if any(row.document_date.strip() for row in rows):
        return [
            normalize_document_date(row.document_date)
            if row.document_date.strip()
            else None
            for row in rows
        ]
    return list(range(1, len(rows) + 1))


def normalize_export_path(path_value: Path | str) -> Path:
    path = Path(path_value).expanduser().resolve()
    suffix = path.suffix.lower()
    if suffix == ".xlxs":
        path = path.with_suffix(".xlsx")
        suffix = ".xlsx"
    if not suffix:
        path = path.with_suffix(DEFAULT_EXPORT_SUFFIX)
        suffix = DEFAULT_EXPORT_SUFFIX
    if suffix not in EXCEL_FILE_FORMATS:
        supported = ", ".join(EXCEL_FILE_FORMATS)
        raise ValueError(f"Định dạng xuất chưa hỗ trợ. Hãy chọn một trong: {supported}.")
    return path


def next_available_export_path(
    path_value: Path | str,
    reserved_paths: set[Path] | None = None,
) -> Path:
    path = normalize_export_path(path_value)
    reserved = {candidate.resolve() for candidate in (reserved_paths or set())}
    if not path.exists() and path not in reserved:
        return path

    base_stem = re.sub(r" \(\d+\)$", "", path.stem)
    index = 2
    while True:
        candidate = path.with_name(f"{base_stem} ({index}){path.suffix}")
        if not candidate.exists() and candidate not in reserved:
            return candidate
        index += 1


def normalize_header(value: object) -> str:
    import unicodedata

    text = unicodedata.normalize("NFKD", str(value or "").strip().lower())
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = text.replace("đ", "d")
    return " ".join(re.findall(r"[a-z0-9]+", text))


def normalize_tax_id(value: str) -> str:
    return re.sub(r"^\s*MST\s*:\s*", "", value, flags=re.IGNORECASE).strip()


def parse_document_date(value: str) -> datetime | None:
    for fmt in ("%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d %m %Y"):
        try:
            return datetime.strptime(value.strip(), fmt)
        except ValueError:
            continue
    return None


def normalize_document_date(value: str) -> str:
    parsed = parse_document_date(value)
    if parsed is None:
        raise ValueError("Ngày phải có dạng dd.mm.yyyy, dd/mm/yyyy hoặc dd-mm-yyyy.")
    return f"{parsed.day}.{parsed.month}.{parsed.year}"


def format_file_creation_date(value: str) -> str:
    parsed = parse_document_date(value)
    if parsed is None:
        raise ValueError("Ngày tạo file phải có định dạng dd.mm.yyyy.")
    return f"Ngày {parsed.day} tháng {parsed.month} năm {parsed.year}"
