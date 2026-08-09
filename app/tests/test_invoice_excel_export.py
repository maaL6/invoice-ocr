from __future__ import annotations

import unittest
from decimal import Decimal
from io import BytesIO
from pathlib import Path
import tempfile

from openpyxl import Workbook, load_workbook
from openpyxl.drawing.image import Image as WorkbookImage
from openpyxl.styles import Border, Font, PatternFill, Side
from PIL import Image

from app.logging_config import configure_logging, shutdown_logging
from app.services.invoice_business_engine import InvoiceAuditResult
from app.services.invoice_excel_export import (
    EXPORT_ERROR_CODE,
    InvoiceExportRow,
    InvoiceExportMetadata,
    InvoiceExportError,
    InvoiceExcelExportService,
    export_rows_for_document,
    export_stt_values,
    format_file_creation_date,
    next_available_export_path,
    normalize_document_date,
    normalize_header,
    normalize_tax_id,
    parse_document_date,
)


class InvoiceExcelExportTest(unittest.TestCase):
    @staticmethod
    def _create_xlsx_template(directory: Path) -> Path:
        template = directory / "template.xlsx"
        logo = BytesIO()
        with Image.new("RGB", (8, 8), "red") as image:
            image.save(logo, format="PNG")
        logo.seek(0)

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Template"
        sheet.merge_cells("A5:F5")
        sheet.merge_cells("A6:F6")
        sheet.merge_cells("A7:F7")
        sheet.merge_cells("B9:C9")
        sheet.merge_cells("E9:F9")
        sheet["A5"] = "PHIẾU XUẤT KHO"
        sheet["B8"] = "MST:"
        sheet["B9"] = "Kèm hóa đơn số:"
        sheet["E9"] = "Ngày tháng năm"
        headers = (
            "STT",
            "Tên hàng hoá",
            "Đơn vị",
            "Số lượng",
            "Đơn giá",
            "Thành tiền",
            "Ghi chú",
            "Ban",
            "Check",
        )
        for column, value in enumerate(headers, start=1):
            sheet.cell(10, column).value = value
        for row, label in enumerate(
            (
                "Tổng cộng chưa bao gồm thuế VAT",
                "Thuế VAT (8%)",
                "Tổng cộng bao gồm thuế VAT",
            ),
            start=11,
        ):
            sheet.cell(row, 2).value = label
            sheet.row_dimensions[row].height = 24
            for column in range(1, 10):
                cell = sheet.cell(row, column)
                cell.font = Font(bold=True)
                cell.fill = PatternFill("solid", fgColor="FFF2CC")
                cell.border = Border(left=Side(style="thin"))
        sheet["G13"] = "=A1+A13"
        sheet.merge_cells("H13:I13")
        sheet.auto_filter.ref = "A10:I10"
        sheet.print_area = "A1:I13"
        sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
        sheet.page_setup.orientation = sheet.ORIENTATION_PORTRAIT
        sheet.page_setup.scale = 85
        sheet.add_image(WorkbookImage(logo), "I12")

        hidden = workbook.create_sheet("Hidden data")
        hidden.sheet_state = "veryHidden"
        hidden["A1"] = "=1+1"
        workbook.save(template)
        workbook.close()
        return template

    def test_template_headers_are_normalized(self) -> None:
        self.assertEqual("ten hang hoa", normalize_header("Tên hàng hoá"))
        self.assertEqual("don gia", normalize_header("Đơn giá"))
        self.assertEqual("8", InvoiceExcelExportService._vat_percent("Thuế VAT (8%)"))
        self.assertEqual("26.7.2026", normalize_document_date("26/07/2026"))
        self.assertIsNone(parse_document_date("không rõ"))
        self.assertEqual("0105140413", normalize_tax_id("MST: 0105140413"))
        self.assertEqual(
            "Ngày 26 tháng 7 năm 2026",
            format_file_creation_date("26/07/2026"),
        )

    def test_date_and_note_are_written_once_per_invoice(self) -> None:
        audits = [
            InvoiceAuditResult(
                line_number=index,
                raw_text=name,
                matched_sku=f"SP-{index}",
                product_id=f"p-{index}",
                display_name=name,
                unit="Hộp",
                quantity=Decimal("2"),
                invoice_price=Decimal("10000"),
                applied_price=Decimal("10000"),
                invoice_amount=Decimal("20000"),
                calculated_amount=Decimal("20000"),
                price_source="MASTER_CATALOG",
                status="OK",
                warning_msg="",
                confidence_score=100,
            )
            for index, name in enumerate(("Sản phẩm A", "Sản phẩm B"), start=1)
        ]

        rows = export_rows_for_document("26.7.2026", "E.Diệp T3N5T", audits)

        self.assertEqual("26.7.2026", rows[0].document_date)
        self.assertEqual("E.Diệp T3N5T", rows[0].note)
        self.assertEqual("", rows[1].document_date)
        self.assertEqual("", rows[1].note)

    def test_stt_is_sequential_only_when_the_whole_export_has_no_date(self) -> None:
        def row(document_date: str) -> InvoiceExportRow:
            return InvoiceExportRow(
                document_date=document_date,
                product_name="Sản phẩm",
                unit="Hộp",
                quantity=Decimal("1"),
                unit_price=Decimal("10000"),
                amount=Decimal("10000"),
            )

        self.assertEqual([1, 2], export_stt_values([row(""), row("")]))
        self.assertEqual(
            ["26.7.2026", None],
            export_stt_values([row("26/07/2026"), row("")]),
        )

    def test_existing_export_name_gets_a_new_incremented_copy(self) -> None:
        with self.subTest("first copy"):
            with tempfile.TemporaryDirectory() as temporary:
                base = Path(temporary) / "bang-chot.xlsx"
                base.touch()
                self.assertEqual(
                    (Path(temporary) / "bang-chot (2).xlsx").resolve(),
                    next_available_export_path(base),
                )
                (Path(temporary) / "bang-chot (2).xlsx").touch()
                self.assertEqual(
                    (Path(temporary) / "bang-chot (3).xlsx").resolve(),
                    next_available_export_path(Path(temporary) / "bang-chot (2).xlsx"),
                )

    def test_export_rejects_missing_company_metadata_before_loading_template(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            template = Path(temporary) / "template.xlsx"
            template.touch()
            row = InvoiceExportRow(
                document_date="",
                product_name="Sản phẩm",
                unit="Hộp",
                quantity=Decimal("1"),
                unit_price=Decimal("10000"),
                amount=Decimal("10000"),
            )
            with self.assertRaisesRegex(ValueError, "tên doanh nghiệp.*địa chỉ.*mã số thuế"):
                InvoiceExcelExportService().export(
                    template,
                    Path(temporary) / "output.xlsx",
                    [row],
                    InvoiceExportMetadata(),
                )

    def test_export_rejects_invalid_creation_date_before_loading_template(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            template = Path(temporary) / "template.xlsx"
            template.touch()
            row = InvoiceExportRow(
                document_date="",
                product_name="Sản phẩm",
                unit="Hộp",
                quantity=Decimal("1"),
                unit_price=Decimal("10000"),
                amount=Decimal("10000"),
            )
            metadata = InvoiceExportMetadata(
                company_name="Công ty",
                company_address="Địa chỉ",
                tax_id="0101234567",
                created_date="31.2.2026",
            )
            with self.assertRaisesRegex(ValueError, "Ngày tạo file"):
                InvoiceExcelExportService().export(
                    template,
                    Path(temporary) / "output.xlsx",
                    [row],
                    metadata,
                )

    def test_export_writes_xlsx_and_preserves_template_features(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            template = self._create_xlsx_template(directory)
            output = InvoiceExcelExportService().export(
                template,
                directory / "output.xlsx",
                [
                    InvoiceExportRow(
                        document_date="26/07/2026",
                        product_name="Sản phẩm A",
                        unit="Hộp",
                        quantity=Decimal("2"),
                        unit_price=Decimal("10000"),
                        amount=Decimal("20000"),
                        note="Ảnh 1",
                    ),
                    InvoiceExportRow(
                        document_date="",
                        product_name="Sản phẩm B",
                        unit="Cái",
                        quantity=Decimal("3"),
                        unit_price=Decimal("2500"),
                        amount=Decimal("7500"),
                    ),
                ],
                InvoiceExportMetadata(
                    company_name="Công ty thử nghiệm",
                    company_address="Hà Nội",
                    tax_id="MST: 0101234567",
                    created_date="09.08.2026",
                ),
            )

            workbook = load_workbook(output, data_only=False, keep_links=True)
            sheet = workbook["Template"]
            self.assertEqual(["Template", "Hidden data"], workbook.sheetnames)
            self.assertEqual("veryHidden", workbook["Hidden data"].sheet_state)
            self.assertEqual("=1+1", workbook["Hidden data"]["A1"].value)
            self.assertIn("A6:F6", {str(item) for item in sheet.merged_cells.ranges})
            self.assertIn("H15:I15", {str(item) for item in sheet.merged_cells.ranges})
            self.assertEqual(1, len(sheet._images))
            self.assertEqual(13, sheet._images[0].anchor._from.row)
            self.assertEqual("portrait", sheet.page_setup.orientation)
            self.assertEqual(9, sheet.page_setup.paperSize)
            self.assertEqual(85, sheet.page_setup.scale)
            self.assertEqual("'Template'!$A$1:$I$15", sheet.print_area)
            self.assertEqual("A10:I10", sheet.auto_filter.ref)
            self.assertEqual("CÔNG TY THỬ NGHIỆM", sheet["A6"].value)
            self.assertEqual("0101234567", sheet["C8"].value)
            self.assertEqual("Ngày 9 tháng 8 năm 2026", sheet["E9"].value)
            self.assertEqual("26.7.2026", sheet["A11"].value)
            self.assertEqual("Sản phẩm A", sheet["B11"].value)
            self.assertEqual("=D11*E11", sheet["F11"].value)
            self.assertEqual("=D12*E12", sheet["F12"].value)
            self.assertEqual("=SUM(F11:F12)", sheet["F13"].value)
            self.assertEqual("=F13*8%", sheet["F14"].value)
            self.assertEqual("=SUM(F13:F14)", sheet["F15"].value)
            self.assertEqual("=A1+A15", sheet["G15"].value)
            self.assertFalse(sheet["B11"].font.bold)
            self.assertIsNone(sheet["B11"].fill.fill_type)
            self.assertEqual(24, sheet.row_dimensions[11].height)
            self.assertTrue(workbook.calculation.fullCalcOnLoad)
            self.assertTrue(workbook.calculation.forceFullCalc)
            workbook.close()

    def test_operational_error_has_reference_and_traceback_log(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            log_path = configure_logging(directory / "logs", force=True)
            template = directory / "broken.xlsx"
            template.write_bytes(b"not an OOXML workbook")
            row = InvoiceExportRow(
                document_date="",
                product_name="Sản phẩm",
                unit="Hộp",
                quantity=Decimal("1"),
                unit_price=Decimal("10000"),
                amount=Decimal("10000"),
            )
            metadata = InvoiceExportMetadata(
                company_name="Công ty",
                company_address="Địa chỉ",
                tax_id="0101234567",
                created_date="09.08.2026",
            )
            try:
                with self.assertRaises(InvoiceExportError) as caught:
                    InvoiceExcelExportService().export(
                        template,
                        directory / "output.xlsx",
                        [row],
                        metadata,
                    )
                self.assertIn(EXPORT_ERROR_CODE, str(caught.exception))
                self.assertIn(caught.exception.reference, str(caught.exception))
                log_text = log_path.read_text(encoding="utf-8")
                self.assertIn(caught.exception.reference, log_text)
                self.assertIn("BadZipFile", log_text)
                self.assertIn("Traceback", log_text)
            finally:
                shutdown_logging()


if __name__ == "__main__":
    unittest.main()
