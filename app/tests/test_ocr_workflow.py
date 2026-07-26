from __future__ import annotations

import unittest
from decimal import Decimal

from app.domain.product import Product
from app.ocr_lab.models import OcrTableResult, OcrTableRow
from app.services.invoice_business_engine import (
    AUDIT_OK,
    AUDIT_WARNING_PRICE,
    InvoiceAuditResult,
)
from app.services.ocr_workflow import (
    AUDIT_SCHEMA_VERSION,
    MATCHED_SCHEMA_VERSION,
    build_audit_result,
    build_matched_result,
    compute_manual_edits,
    manual_corrections,
)
from app.services.product_matcher import (
    MATCH_OK,
    MATCH_UNKNOWN,
    ProductMatchResult,
)


def _product(**overrides: object) -> Product:
    values: dict[str, object] = {
        "id": "p1",
        "code": "SP-000001",
        "name": "Giấy A4",
        "normalized_name": "giay a4",
        "product_key": "key-1",
        "unit": "Ram",
        "unit_price": "70000",
    }
    values.update(overrides)
    return Product(**values)  # type: ignore[arg-type]


def _match_ok(product: Product) -> ProductMatchResult:
    return ProductMatchResult(
        raw_text="Giấy A4",
        normalized_text="giay a4",
        status=MATCH_OK,
        match_type="EXACT_ALIAS",
        score=100.0,
        product=product,
        matched_alias="Giấy A4",
    )


def _audit(**overrides: object) -> InvoiceAuditResult:
    values: dict[str, object] = {
        "line_number": 1,
        "raw_text": "Giấy A4",
        "matched_sku": "SP-000001",
        "product_id": "p1",
        "display_name": "Giấy A4",
        "unit": "Ram",
        "quantity": Decimal("2"),
        "invoice_price": Decimal("70000"),
        "applied_price": Decimal("70000"),
        "invoice_amount": Decimal("140000"),
        "calculated_amount": Decimal("140000"),
        "price_source": "MASTER_CATALOG",
        "status": AUDIT_OK,
        "warning_msg": "",
        "confidence_score": 100.0,
    }
    values.update(overrides)
    return InvoiceAuditResult(**values)  # type: ignore[arg-type]


class ComputeManualEditsTest(unittest.TestCase):
    def test_identical_results_have_no_edits(self) -> None:
        result = OcrTableResult(
            status="success",
            rows=(OcrTableRow(1, description="Giấy A4", unit="Ram"),),
        )

        self.assertEqual(set(), compute_manual_edits(result, result))

    def test_missing_results_have_no_edits(self) -> None:
        result = OcrTableResult(status="success")

        self.assertEqual(set(), compute_manual_edits(None, result))
        self.assertEqual(set(), compute_manual_edits(result, None))

    def test_single_cell_edit_is_tracked_by_index_and_field(self) -> None:
        raw = OcrTableResult(
            status="success",
            rows=(
                OcrTableRow(1, description="Mực Epson", product_code="027"),
                OcrTableRow(2, description="Giấy A4"),
            ),
        )
        corrected = OcrTableResult(
            status="success",
            rows=(
                OcrTableRow(1, description="Mực Epson", product_code="024"),
                OcrTableRow(2, description="Giấy A4"),
            ),
        )

        self.assertEqual(
            {(0, "product_code")}, compute_manual_edits(raw, corrected)
        )

    def test_deleted_row_shifts_diff_to_remaining_rows(self) -> None:
        raw = OcrTableResult(
            status="success",
            rows=(
                OcrTableRow(1, description="Dòng bỏ"),
                OcrTableRow(2, description="Dòng giữ A"),
                OcrTableRow(3, description="Dòng giữ B"),
            ),
        )
        corrected = OcrTableResult(
            status="success",
            rows=(
                OcrTableRow(1, description="Dòng giữ A"),
                OcrTableRow(2, description="Dòng giữ B"),
            ),
        )

        self.assertEqual(
            {(0, "description"), (1, "description")},
            compute_manual_edits(raw, corrected),
        )

    def test_added_rows_beyond_raw_result_are_ignored(self) -> None:
        raw = OcrTableResult(
            status="success",
            rows=(OcrTableRow(1, description="Giấy A4"),),
        )
        corrected = OcrTableResult(
            status="success",
            rows=(
                OcrTableRow(1, description="Giấy A4"),
                OcrTableRow(2, description="Dòng thêm tay"),
            ),
        )

        self.assertEqual(set(), compute_manual_edits(raw, corrected))


class ManualCorrectionsTest(unittest.TestCase):
    def test_corrections_keep_line_number_field_original_and_corrected(self) -> None:
        raw = OcrTableResult(
            status="success",
            rows=(
                OcrTableRow(
                    1,
                    description="Mực Epson",
                    product_code="027",
                    unit_price="27000",
                    amount="27000",
                ),
            ),
        )
        corrected = OcrTableResult(
            status="success",
            rows=(
                OcrTableRow(
                    1,
                    description="Mực Epson",
                    product_code="024",
                    unit_price="24000",
                    amount="27000",
                ),
            ),
        )

        self.assertEqual(
            [
                {
                    "line_number": 1,
                    "field": "product_code",
                    "original": "027",
                    "corrected": "024",
                },
                {
                    "line_number": 1,
                    "field": "unit_price",
                    "original": "27000",
                    "corrected": "24000",
                },
            ],
            manual_corrections(raw, corrected),
        )

    def test_missing_results_return_empty_list(self) -> None:
        result = OcrTableResult(status="success")

        self.assertEqual([], manual_corrections(None, result))
        self.assertEqual([], manual_corrections(result, None))


class BuildMatchedResultTest(unittest.TestCase):
    def test_empty_result_uses_empty_status_without_corrections(self) -> None:
        payload = build_matched_result(None, [], [])

        self.assertEqual(
            {
                "schema_version": MATCHED_SCHEMA_VERSION,
                "status": "empty",
                "rows": [],
                "summary": {"ok": 0, "warning": 0, "unknown": 0},
            },
            payload,
        )
        self.assertNotIn("manual_corrections", payload)

    def test_accepted_match_overrides_row_with_catalog_values(self) -> None:
        ocr_result = OcrTableResult(
            status="success",
            rows=(
                OcrTableRow(
                    1,
                    description="Giay A4",
                    unit="Ram",
                    requested_quantity="85",
                    actual_quantity="85",
                    confidence=0.95,
                ),
            ),
        )
        corrections = [
            {
                "line_number": 1,
                "field": "description",
                "original": "Giay A4",
                "corrected": "Giấy A4",
            }
        ]

        payload = build_matched_result(
            ocr_result, [_match_ok(_product())], corrections
        )

        self.assertEqual(MATCHED_SCHEMA_VERSION, payload["schema_version"])
        self.assertEqual("success", payload["status"])
        self.assertEqual({"ok": 1, "warning": 0, "unknown": 0}, payload["summary"])
        self.assertEqual(corrections, payload["manual_corrections"])
        self.assertEqual(
            {
                "line_number": 1,
                "description": "Giấy A4",
                "product_code": "SP-000001",
                "unit": "Ram",
                "requested_quantity": "85",
                "actual_quantity": "85",
                "unit_price": "70000",
                "amount": "",
                "confidence": 0.95,
                "product_match": {
                    "status": MATCH_OK,
                    "type": "EXACT_ALIAS",
                    "score": 100.0,
                    "raw_description": "Giấy A4",
                    "matched_alias": "Giấy A4",
                    "product_id": "p1",
                    "specification": "",
                },
            },
            payload["rows"][0],  # type: ignore[index]
        )

    def test_unknown_match_keeps_ocr_values_and_review_status(self) -> None:
        ocr_result = OcrTableResult(
            status="success",
            rows=(OcrTableRow(1, description="Hàng lạ", unit="Cái"),),
        )
        match = ProductMatchResult(
            raw_text="Hàng lạ",
            normalized_text="hang la",
            status=MATCH_UNKNOWN,
            match_type="LOW_CONFIDENCE",
            score=12.5,
        )

        payload = build_matched_result(ocr_result, [match], [])

        self.assertEqual("review", payload["status"])
        self.assertEqual({"ok": 0, "warning": 0, "unknown": 1}, payload["summary"])
        row = payload["rows"][0]  # type: ignore[index]
        self.assertEqual("Hàng lạ", row["description"])
        self.assertEqual("", row["product_code"])
        self.assertEqual(
            {
                "status": MATCH_UNKNOWN,
                "type": "LOW_CONFIDENCE",
                "score": 12.5,
                "raw_description": "Hàng lạ",
                "matched_alias": "",
                "product_id": None,
                "specification": "",
            },
            row["product_match"],
        )


class BuildAuditResultTest(unittest.TestCase):
    def test_empty_audit_has_zero_totals(self) -> None:
        payload = build_audit_result([], [])

        self.assertEqual(AUDIT_SCHEMA_VERSION, payload["schema_version"])
        self.assertEqual(
            {"total_invoice_amount": 0, "line_count": 0}, payload["invoice_meta"]
        )
        self.assertEqual([], payload["items"])
        self.assertEqual([], payload["manual_corrections"])
        self.assertEqual(
            {
                "ok": 0,
                "warning_match": 0,
                "warning_price": 0,
                "warning_math": 0,
                "warning_data": 0,
                "unknown": 0,
            },
            payload["summary"],
        )

    def test_totals_items_and_summary_follow_audit_rows(self) -> None:
        audits = [
            _audit(),
            _audit(
                line_number=2,
                status=AUDIT_WARNING_PRICE,
                warning_msg="Giá hóa đơn khác giá niêm yết.",
                invoice_price=Decimal("50000"),
                applied_price=Decimal("48000"),
                invoice_amount=Decimal("50000"),
                calculated_amount=Decimal("48000"),
                quantity=Decimal("1"),
            ),
        ]
        corrections = [
            {
                "line_number": 1,
                "field": "unit_price",
                "original": "68000",
                "corrected": "70000",
            }
        ]

        payload = build_audit_result(audits, corrections)

        self.assertEqual(
            {"total_invoice_amount": 188000, "line_count": 2},
            payload["invoice_meta"],
        )
        self.assertEqual(corrections, payload["manual_corrections"])
        self.assertEqual(
            {
                "ok": 1,
                "warning_match": 0,
                "warning_price": 1,
                "warning_math": 0,
                "warning_data": 0,
                "unknown": 0,
            },
            payload["summary"],
        )
        first_item = payload["items"][0]  # type: ignore[index]
        self.assertEqual(1, first_item["id"])
        self.assertEqual(140000, first_item["calculated_amount"])
        self.assertEqual(140000, first_item["total_amount"])
        self.assertEqual("MASTER_CATALOG", first_item["price_source"])


if __name__ == "__main__":
    unittest.main()
