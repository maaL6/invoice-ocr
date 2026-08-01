from __future__ import annotations

import unittest
from decimal import Decimal

from app.services.invoice_business_engine import InvoiceAuditResult
from app.services.invoice_excel_export import (
    InvoiceExportRow,
    InvoiceExportMetadata,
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
            import tempfile
            from pathlib import Path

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

    def test_export_rejects_missing_company_metadata_before_opening_excel(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as temporary:
            template = Path(temporary) / "template.xls"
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

    def test_export_rejects_invalid_creation_date_before_opening_excel(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as temporary:
            template = Path(temporary) / "template.xls"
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


if __name__ == "__main__":
    unittest.main()
