from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.database.connection import Database
from app.database.product_repository import ProductRepository
from app.domain.product import ProductImportRow
from app.ocr.models import OcrTableRow
from app.services.invoice_business_engine import (
    AUDIT_OK,
    AUDIT_UNKNOWN,
    AUDIT_WARNING_DATA,
    AUDIT_WARNING_MATH,
    AUDIT_WARNING_PRICE,
    InvoiceBusinessEngine,
    parse_decimal,
)
from app.services.product_matcher import ProductMatcher


class InvoiceBusinessEngineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        database = Database(Path(self.temporary.name) / "audit.sqlite3")
        database.initialize()
        self.repository = ProductRepository(database, allow_unscoped=True)
        self.repository.import_rows(
            [
                ProductImportRow(
                    1,
                    "Bút ký Pentel",
                    unit="Cây",
                    unit_price="48000",
                )
            ],
            source_path="bang-gia.xlsx",
            sheet_name="Data",
        )
        self.matcher = ProductMatcher(self.repository)
        self.engine = InvoiceBusinessEngine()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _process(self, row: OcrTableRow):
        match = self.matcher.match_rows([row])[0]
        return self.engine.process_item(row, match)

    def test_exact_product_and_math_are_ok(self) -> None:
        result = self._process(
            OcrTableRow(
                1,
                description="bot ky pentel",
                unit="Cây",
                actual_quantity="2",
                unit_price="48.000",
                amount="96.000",
            )
        )

        self.assertEqual(AUDIT_OK, result.status)
        self.assertEqual(96000, result.calculated_amount)
        self.assertEqual("MASTER_CATALOG", result.price_source)

    def test_invoice_price_difference_is_flagged(self) -> None:
        result = self._process(
            OcrTableRow(
                1,
                description="Bút ký Pentel",
                actual_quantity="2",
                unit_price="50.000",
                amount="100.000",
            )
        )

        self.assertEqual(AUDIT_WARNING_PRICE, result.status)
        self.assertIn("50,000đ", result.warning_msg)
        self.assertIn("48,000đ", result.warning_msg)

    def test_wrong_invoice_multiplication_is_flagged_before_price(self) -> None:
        result = self._process(
            OcrTableRow(
                1,
                description="Bút ký Pentel",
                actual_quantity="2",
                unit_price="48.000",
                amount="95.000",
            )
        )

        self.assertEqual(AUDIT_WARNING_MATH, result.status)
        self.assertIn("96,000đ", result.warning_msg)

    def test_unknown_product_uses_invoice_price_but_stays_unknown(self) -> None:
        result = self._process(
            OcrTableRow(
                1,
                description="Sổ tay hoàn toàn mới",
                actual_quantity="1",
                unit_price="35.000",
                amount="35.000",
            )
        )

        self.assertEqual(AUDIT_UNKNOWN, result.status)
        self.assertEqual("INVOICE_VLM", result.price_source)
        self.assertEqual(35000, result.applied_price)

    def test_missing_amount_is_explicitly_reported(self) -> None:
        result = self._process(
            OcrTableRow(
                1,
                description="Bút ký Pentel",
                actual_quantity="2",
                unit_price="48.000",
            )
        )

        self.assertEqual(AUDIT_WARNING_DATA, result.status)
        self.assertIn("thành tiền", result.warning_msg)

    def test_vietnamese_number_formats_are_parsed_without_floating_error(self) -> None:
        self.assertEqual(parse_decimal("1.250.000 đ"), 1250000)
        self.assertEqual(parse_decimal("2,5"), parse_decimal("2.5"))


if __name__ == "__main__":
    unittest.main()
