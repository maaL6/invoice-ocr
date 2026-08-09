from __future__ import annotations

from copy import copy
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import logging
import os
from pathlib import Path
import re
import time
from typing import Any
from uuid import uuid4

from openpyxl import load_workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.formula import Tokenizer
from openpyxl.styles import Border, PatternFill, Side
from openpyxl.worksheet.cell_range import CellRange
from openpyxl.worksheet.worksheet import Worksheet

from app.logging_config import sanitize_path_for_log
from app.services.invoice_business_engine import InvoiceAuditResult, decimal_json


logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())
DEFAULT_EXPORT_SUFFIX = ".xlsx"
SUPPORTED_EXPORT_SUFFIXES = (DEFAULT_EXPORT_SUFFIX,)
EXPORT_ERROR_CODE = "TECH XLSX.01"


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


@dataclass(slots=True)
class _CellSnapshot:
    value: Any
    style: Any
    hyperlink: Any
    comment: Any


@dataclass(slots=True)
class _RowSnapshot:
    cells: list[_CellSnapshot]
    dimension: Any


class InvoiceExportError(RuntimeError):
    def __init__(self, reference: str) -> None:
        self.reference = reference
        super().__init__(
            "Không thể tạo file XLSX "
            f"({EXPORT_ERROR_CODE}, tham chiếu {reference}). "
            "Chi tiết đã được ghi vào thư mục 'logs' cạnh phần mềm. "
            "Vui lòng thử lưu sang thư mục khác hoặc gửi file log cho bộ phận kỹ thuật."
        )


class InvoiceExcelExportService:
    """Create a new `.xlsx` directly from an OOXML template without Excel COM."""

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
        started_at = time.perf_counter()
        template = Path(template_path).expanduser().resolve()
        requested_output = Path(output_path).expanduser().resolve()
        logger.info(
            "xlsx_export.start template=%s requested_output=%s rows=%d",
            sanitize_path_for_log(template),
            sanitize_path_for_log(requested_output),
            len(rows),
        )

        try:
            export_metadata = self._validate_request(template, rows, metadata)
            output = next_available_export_path(normalize_export_path(requested_output))
            output.parent.mkdir(parents=True, exist_ok=True)
        except Exception as error:
            reference = _new_export_reference()
            logger.exception(
                "xlsx_export.validation_failed reference=%s exception_type=%s "
                "template=%s requested_output=%s",
                reference,
                type(error).__name__,
                sanitize_path_for_log(template),
                sanitize_path_for_log(requested_output),
            )
            raise

        workbook = None
        temporary_output: Path | None = None
        try:
            workbook = load_workbook(
                template,
                read_only=False,
                data_only=False,
                keep_links=True,
                rich_text=True,
            )
            sheet, header_row = self._find_target_sheet(workbook)
            logger.info(
                "xlsx_export.template_loaded sheets=%d target_sheet=%r header_row=%d "
                "merged_ranges=%d images=%d print_area=%r",
                len(workbook.worksheets),
                sheet.title,
                header_row,
                len(sheet.merged_cells.ranges),
                len(sheet._images),
                sheet.print_area,
            )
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
            self._insert_rows_preserving_layout(sheet, start_row, len(rows))
            style_source_row = (
                start_row - 1 if has_product_style_row else start_row + len(rows)
            )

            stt_values = export_stt_values(rows)
            for offset, row in enumerate(rows):
                target_row = start_row + offset
                self._copy_row_style(sheet, style_source_row, target_row, 1, 9)
                if not has_product_style_row:
                    self._convert_summary_style_to_product_style(sheet, target_row)
                self._write_export_row(sheet, target_row, row, stt_values[offset])

            subtotal_row, vat_row, grand_total_row = self._find_summary_rows(
                sheet, header_row
            )
            sheet.cell(subtotal_row, 6).value = (
                f"=SUM(F{header_row + 1}:F{subtotal_row - 1})"
            )
            vat_percent = self._vat_percent(sheet.cell(vat_row, 2).value)
            sheet.cell(vat_row, 6).value = f"=F{subtotal_row}*{vat_percent}%"
            sheet.cell(grand_total_row, 6).value = f"=SUM(F{subtotal_row}:F{vat_row})"

            calculation = workbook.calculation
            calculation.calcMode = "auto"
            calculation.fullCalcOnLoad = True
            calculation.forceFullCalc = True
            calculation.calcOnSave = True

            temporary_output = output.with_name(
                f".{output.stem}-{uuid4().hex}.tmp.xlsx"
            )
            logger.info(
                "xlsx_export.save_started output=%s temporary=%s",
                sanitize_path_for_log(output),
                sanitize_path_for_log(temporary_output),
            )
            workbook.save(temporary_output)
            os.replace(temporary_output, output)
            temporary_output = None
            logger.info(
                "xlsx_export.completed output=%s bytes=%d rows=%d duration_ms=%d",
                sanitize_path_for_log(output),
                output.stat().st_size,
                len(rows),
                round((time.perf_counter() - started_at) * 1000),
            )
            return output
        except Exception as error:
            reference = _new_export_reference()
            logger.exception(
                "xlsx_export.failed reference=%s code=%s exception_type=%s "
                "template=%s output=%s rows=%d",
                reference,
                EXPORT_ERROR_CODE,
                type(error).__name__,
                sanitize_path_for_log(template),
                sanitize_path_for_log(output),
                len(rows),
            )
            raise InvoiceExportError(reference) from error
        finally:
            if workbook is not None:
                workbook.close()
            if temporary_output is not None:
                try:
                    temporary_output.unlink(missing_ok=True)
                except OSError:
                    logger.warning(
                        "xlsx_export.temporary_cleanup_failed path=%s",
                        sanitize_path_for_log(temporary_output),
                        exc_info=True,
                    )

    @staticmethod
    def _validate_request(
        template: Path,
        rows: list[InvoiceExportRow],
        metadata: InvoiceExportMetadata | None,
    ) -> InvoiceExportMetadata:
        if not template.is_file():
            raise FileNotFoundError(f"Không tìm thấy template Excel: {template}")
        if template.suffix.lower() != ".xlsx":
            raise ValueError(
                "Template xuất phải là file .xlsx; định dạng .xls cũ không còn được hỗ trợ."
            )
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
        return export_metadata

    @staticmethod
    def _write_export_row(
        sheet: Worksheet,
        target_row: int,
        row: InvoiceExportRow,
        stt_value: str | int | None,
    ) -> None:
        for column in range(1, 10):
            sheet.cell(target_row, column).value = None
        if isinstance(stt_value, str):
            sheet.cell(target_row, 1).number_format = "@"
            sheet.cell(target_row, 1).value = stt_value
        elif isinstance(stt_value, int):
            sheet.cell(target_row, 1).number_format = "0"
            sheet.cell(target_row, 1).value = stt_value
        sheet.cell(target_row, 2).value = row.product_name
        sheet.cell(target_row, 3).value = row.unit
        sheet.cell(target_row, 4).value = decimal_json(row.quantity)
        sheet.cell(target_row, 5).value = decimal_json(row.unit_price)
        if row.quantity is not None and row.unit_price is not None:
            sheet.cell(target_row, 6).value = f"=D{target_row}*E{target_row}"
        else:
            sheet.cell(target_row, 6).value = decimal_json(row.amount)
        sheet.cell(target_row, 7).value = row.note

    @staticmethod
    def _copy_row_style(
        sheet: Worksheet,
        source_row: int,
        target_row: int,
        min_column: int,
        max_column: int,
    ) -> None:
        for column in range(min_column, max_column + 1):
            source = sheet.cell(source_row, column)
            target = sheet.cell(target_row, column)
            target._style = copy(source._style)
            target.number_format = source.number_format
            target.protection = copy(source.protection)
        if source_row in sheet.row_dimensions:
            dimension = copy(sheet.row_dimensions[source_row])
            dimension.index = target_row
            sheet.row_dimensions[target_row] = dimension

    @staticmethod
    def _convert_summary_style_to_product_style(
        sheet: Worksheet, row_number: int
    ) -> None:
        for column in range(1, 10):
            cell = sheet.cell(row_number, column)
            font = copy(cell.font)
            font.bold = False
            font.italic = False
            cell.font = font
            cell.fill = PatternFill(fill_type=None)
            alignment = copy(cell.alignment)
            alignment.vertical = "center"
            cell.alignment = alignment

        empty_border = Border()
        sheet.cell(row_number, 8).border = Border(
            left=Side(style="thin", color="000000")
        )
        sheet.cell(row_number, 9).border = empty_border

    def _find_target_sheet(self, workbook: Any) -> tuple[Worksheet, int]:
        for sheet in workbook.worksheets:
            last_row = min(sheet.max_row, 80)
            for row_number in range(1, last_row + 1):
                headers = tuple(
                    normalize_header(sheet.cell(row_number, column).value)
                    for column in range(1, 8)
                )
                if headers == self.HEADER_SIGNATURE:
                    return sheet, row_number
        raise ValueError("Không tìm thấy hàng tiêu đề STT → Ghi chú trong template.")

    @staticmethod
    def _write_export_metadata(
        sheet: Worksheet, metadata: InvoiceExportMetadata
    ) -> None:
        company_name = metadata.company_name.strip().upper()
        company_address = metadata.company_address.strip()
        tax_id = normalize_tax_id(metadata.tax_id)
        if company_name:
            sheet.cell(6, 1).value = company_name
        if company_address:
            sheet.cell(7, 1).value = company_address
        if tax_id:
            sheet.cell(8, 3).number_format = "@"
            sheet.cell(8, 3).value = tax_id
        sheet.cell(9, 5).number_format = "@"
        sheet.cell(9, 5).value = format_file_creation_date(metadata.created_date)
        for row_number in range(6, 9):
            for column in range(1, 10):
                cell = sheet.cell(row_number, column)
                if isinstance(cell, MergedCell):
                    continue
                font = copy(cell.font)
                font.bold = True
                cell.font = font

    def _find_summary_rows(
        self, sheet: Worksheet, header_row: int
    ) -> tuple[int, int, int]:
        subtotal_row = vat_row = grand_total_row = 0
        for row_number in range(header_row + 1, sheet.max_row + 1):
            label = normalize_header(sheet.cell(row_number, 2).value)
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

    def _find_last_product_row(self, sheet: Worksheet, header_row: int) -> int:
        last_product_row = header_row
        summary_labels = {self.SUBTOTAL_LABEL, self.GRAND_TOTAL_LABEL}
        for row_number in range(header_row + 1, sheet.max_row + 1):
            label = normalize_header(sheet.cell(row_number, 2).value)
            if not label or label in summary_labels or label.startswith(
                self.VAT_LABEL_PREFIX
            ):
                continue
            if any(
                sheet.cell(row_number, column).value not in (None, "")
                for column in (4, 5, 6)
            ):
                last_product_row = row_number
        return last_product_row

    def _move_summary_after_last_product(
        self,
        sheet: Worksheet,
        subtotal_row: int,
        grand_total_row: int,
        last_product_row: int,
    ) -> None:
        row_count = grand_total_row - subtotal_row + 1
        snapshots = self._capture_rows(sheet, subtotal_row, grand_total_row, 1, 9)
        block_merges = [
            CellRange(str(merged))
            for merged in sheet.merged_cells.ranges
            if merged.min_row >= subtotal_row and merged.max_row <= grand_total_row
        ]
        self._delete_rows_preserving_layout(sheet, subtotal_row, row_count)
        destination_row = last_product_row - row_count + 1
        self._insert_rows_preserving_layout(sheet, destination_row, row_count)
        self._restore_rows(sheet, destination_row, snapshots, 1)
        for merged in block_merges:
            merged.shift(row_shift=destination_row - subtotal_row)
            sheet.merge_cells(merged.coord)

    @staticmethod
    def _capture_rows(
        sheet: Worksheet,
        start_row: int,
        end_row: int,
        min_column: int,
        max_column: int,
    ) -> list[_RowSnapshot]:
        snapshots: list[_RowSnapshot] = []
        for row_number in range(start_row, end_row + 1):
            cells: list[_CellSnapshot] = []
            for column in range(min_column, max_column + 1):
                cell = sheet.cell(row_number, column)
                cells.append(
                    _CellSnapshot(
                        value=cell.value,
                        style=copy(cell._style),
                        hyperlink=copy(cell.hyperlink),
                        comment=copy(cell.comment),
                    )
                )
            dimension = (
                copy(sheet.row_dimensions[row_number])
                if row_number in sheet.row_dimensions
                else None
            )
            snapshots.append(_RowSnapshot(cells=cells, dimension=dimension))
        return snapshots

    @staticmethod
    def _restore_rows(
        sheet: Worksheet,
        start_row: int,
        snapshots: list[_RowSnapshot],
        min_column: int,
    ) -> None:
        for offset, row_snapshot in enumerate(snapshots):
            row_number = start_row + offset
            for cell_offset, cell_snapshot in enumerate(row_snapshot.cells):
                cell = sheet.cell(row_number, min_column + cell_offset)
                cell.value = cell_snapshot.value
                cell._style = copy(cell_snapshot.style)
                cell.hyperlink = copy(cell_snapshot.hyperlink)
                cell.comment = copy(cell_snapshot.comment)
            if row_snapshot.dimension is not None:
                dimension = copy(row_snapshot.dimension)
                dimension.index = row_number
                sheet.row_dimensions[row_number] = dimension

    @classmethod
    def _insert_rows_preserving_layout(
        cls, sheet: Worksheet, row_index: int, amount: int
    ) -> None:
        if amount <= 0:
            return
        affected_merges = [
            CellRange(str(merged))
            for merged in list(sheet.merged_cells.ranges)
            if merged.max_row >= row_index
        ]
        for merged in affected_merges:
            sheet.unmerge_cells(merged.coord)
        row_dimensions = {
            index: copy(dimension)
            for index, dimension in sheet.row_dimensions.items()
            if index >= row_index
        }
        print_ranges = cls._capture_print_ranges(sheet)
        auto_filter = CellRange(sheet.auto_filter.ref) if sheet.auto_filter.ref else None

        sheet.insert_rows(row_index, amount)
        for index in row_dimensions:
            del sheet.row_dimensions[index]
        for index, dimension in row_dimensions.items():
            target = index + amount
            dimension.index = target
            sheet.row_dimensions[target] = dimension
        cls._adjust_formula_references(sheet, row_index, amount)
        cls._shift_drawing_anchors(sheet, row_index, amount)
        cls._shift_row_breaks(sheet, row_index, amount)
        for merged in affected_merges:
            shifted = cls._range_after_insert(merged, row_index, amount)
            sheet.merge_cells(shifted.coord)
        cls._restore_shifted_ranges_after_insert(
            sheet, print_ranges, auto_filter, row_index, amount
        )

    @classmethod
    def _delete_rows_preserving_layout(
        cls, sheet: Worksheet, row_index: int, amount: int
    ) -> None:
        if amount <= 0:
            return
        end_row = row_index + amount - 1
        affected_merges = [
            CellRange(str(merged))
            for merged in list(sheet.merged_cells.ranges)
            if merged.max_row >= row_index
        ]
        for merged in affected_merges:
            sheet.unmerge_cells(merged.coord)
        row_dimensions = {
            index: copy(dimension)
            for index, dimension in sheet.row_dimensions.items()
            if index >= row_index
        }
        print_ranges = cls._capture_print_ranges(sheet)
        auto_filter = CellRange(sheet.auto_filter.ref) if sheet.auto_filter.ref else None

        sheet.delete_rows(row_index, amount)
        for index in row_dimensions:
            if index in sheet.row_dimensions:
                del sheet.row_dimensions[index]
        for index, dimension in row_dimensions.items():
            if index <= end_row:
                continue
            target = index - amount
            dimension.index = target
            sheet.row_dimensions[target] = dimension
        cls._adjust_formula_references(
            sheet, row_index, -amount, deleted_end=end_row
        )
        cls._shift_drawing_anchors(sheet, row_index, -amount, deleted_end=end_row)
        cls._shift_row_breaks(sheet, row_index, -amount, deleted_end=end_row)
        for merged in affected_merges:
            shifted = cls._range_after_delete(merged, row_index, amount)
            if shifted is not None:
                sheet.merge_cells(shifted.coord)
        cls._restore_shifted_ranges_after_delete(
            sheet, print_ranges, auto_filter, row_index, amount
        )

    @staticmethod
    def _adjust_formula_references(
        sheet: Worksheet,
        row_index: int,
        row_delta: int,
        *,
        deleted_end: int | None = None,
    ) -> None:
        cell_reference = re.compile(
            r"(?<![A-Za-z0-9_])(\$?[A-Za-z]{1,3})(\$?)(\d+)(?![A-Za-z0-9_])"
        )

        def shift_reference(match: re.Match[str]) -> str:
            column, absolute_row, row_text = match.groups()
            row_number = int(row_text)
            if deleted_end is None:
                if row_number < row_index:
                    return match.group(0)
                shifted_row = row_number + row_delta
            elif row_number > deleted_end:
                shifted_row = row_number + row_delta
            elif row_number >= row_index:
                # A deleted range endpoint collapses to the first surviving row.
                shifted_row = row_index
            else:
                return match.group(0)
            return f"{column}{absolute_row}{max(1, shifted_row)}"

        for row in sheet.iter_rows():
            for cell in row:
                if not isinstance(cell.value, str) or not cell.value.startswith("="):
                    continue
                try:
                    tokens = Tokenizer(cell.value).items
                    for token in tokens:
                        if token.type != "OPERAND" or token.subtype != "RANGE":
                            continue
                        if not InvoiceExcelExportService._range_token_targets_sheet(
                            token.value, sheet.title
                        ):
                            continue
                        token.value = cell_reference.sub(shift_reference, token.value)
                    cell.value = "=" + "".join(token.value for token in tokens)
                except Exception:
                    logger.debug(
                        "xlsx_export.formula_reference_update_skipped cell=%s formula=%r",
                        cell.coordinate,
                        cell.value,
                        exc_info=True,
                    )

    @staticmethod
    def _range_token_targets_sheet(token_value: str, sheet_title: str) -> bool:
        if "!" not in token_value:
            return True
        prefix = token_value.rsplit("!", 1)[0]
        if "[" in prefix or ":" in prefix:
            return False
        unquoted = prefix.strip("'").replace("''", "'")
        return unquoted.casefold() == sheet_title.casefold()

    @staticmethod
    def _range_after_insert(
        cell_range: CellRange, row_index: int, amount: int
    ) -> CellRange:
        shifted = CellRange(cell_range.coord)
        if shifted.min_row >= row_index:
            shifted.shift(row_shift=amount)
        elif shifted.max_row >= row_index:
            shifted.max_row += amount
        return shifted

    @staticmethod
    def _range_after_delete(
        cell_range: CellRange, row_index: int, amount: int
    ) -> CellRange | None:
        end_row = row_index + amount - 1
        shifted = CellRange(cell_range.coord)
        if shifted.max_row < row_index:
            return shifted
        if shifted.min_row > end_row:
            shifted.shift(row_shift=-amount)
            return shifted
        if shifted.min_row < row_index and shifted.max_row > end_row:
            shifted.max_row -= amount
            return shifted
        if shifted.min_row < row_index <= shifted.max_row <= end_row:
            shifted.max_row = row_index - 1
            return shifted if shifted.max_row >= shifted.min_row else None
        if row_index <= shifted.min_row <= end_row < shifted.max_row:
            shifted.min_row = row_index
            shifted.max_row -= amount
            return shifted if shifted.max_row >= shifted.min_row else None
        return None

    @staticmethod
    def _capture_print_ranges(sheet: Worksheet) -> list[CellRange]:
        print_area = getattr(sheet, "_print_area", None)
        if print_area is None:
            return []
        return [CellRange(item.coord) for item in print_area.ranges]

    @classmethod
    def _restore_shifted_ranges_after_insert(
        cls,
        sheet: Worksheet,
        print_ranges: list[CellRange],
        auto_filter: CellRange | None,
        row_index: int,
        amount: int,
    ) -> None:
        if print_ranges:
            sheet.print_area = [
                cls._range_after_insert(item, row_index, amount).coord
                for item in print_ranges
            ]
        if auto_filter is not None:
            sheet.auto_filter.ref = cls._range_after_insert(
                auto_filter, row_index, amount
            ).coord

    @classmethod
    def _restore_shifted_ranges_after_delete(
        cls,
        sheet: Worksheet,
        print_ranges: list[CellRange],
        auto_filter: CellRange | None,
        row_index: int,
        amount: int,
    ) -> None:
        shifted_print_ranges = [
            shifted
            for item in print_ranges
            if (shifted := cls._range_after_delete(item, row_index, amount)) is not None
        ]
        if print_ranges:
            sheet.print_area = [item.coord for item in shifted_print_ranges]
        if auto_filter is not None:
            shifted_filter = cls._range_after_delete(auto_filter, row_index, amount)
            sheet.auto_filter.ref = shifted_filter.coord if shifted_filter else None

    @staticmethod
    def _shift_drawing_anchors(
        sheet: Worksheet,
        row_index: int,
        row_delta: int,
        *,
        deleted_end: int | None = None,
    ) -> None:
        for drawing in [*sheet._images, *sheet._charts]:
            anchor = getattr(drawing, "anchor", None)
            for marker_name in ("_from", "to"):
                marker = getattr(anchor, marker_name, None)
                if marker is None:
                    continue
                one_based_row = marker.row + 1
                if deleted_end is not None and row_index <= one_based_row <= deleted_end:
                    marker.row = row_index - 1
                elif one_based_row >= row_index:
                    marker.row = max(0, marker.row + row_delta)

    @staticmethod
    def _shift_row_breaks(
        sheet: Worksheet,
        row_index: int,
        row_delta: int,
        *,
        deleted_end: int | None = None,
    ) -> None:
        for page_break in sheet.row_breaks.brk:
            if deleted_end is not None and row_index <= page_break.id <= deleted_end:
                page_break.id = row_index
            elif page_break.id >= row_index:
                page_break.id = max(1, page_break.id + row_delta)

    @staticmethod
    def _vat_percent(value: object) -> str:
        match = re.search(r"(\d+(?:[.,]\d+)?)\s*%", str(value or ""))
        return match.group(1).replace(",", ".") if match else "8"


def _new_export_reference() -> str:
    return f"XLSX-{datetime.now():%Y%m%d}-{uuid4().hex[:8].upper()}"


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
    if suffix not in SUPPORTED_EXPORT_SUFFIXES:
        raise ValueError("Định dạng xuất chưa hỗ trợ. Hãy chọn file .xlsx.")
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
