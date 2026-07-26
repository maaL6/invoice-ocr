"""Logic thuần cho pipeline OCR Lab: truy vết sửa tay và serializer schema.

Module này không phụ thuộc Qt để cửa sổ OCR Lab lẫn app chính đều dùng chung
được cùng một nguồn sự thật cho JSON Phase 2 (khớp sản phẩm) và Phase 3
(đối soát nghiệp vụ).
"""

from __future__ import annotations

from collections.abc import Sequence

from app.ocr_lab.models import OCR_TABLE_FIELDS, OcrTableResult
from app.services.invoice_business_engine import (
    AUDIT_OK,
    AUDIT_UNKNOWN,
    AUDIT_WARNING_DATA,
    AUDIT_WARNING_MATCH,
    AUDIT_WARNING_MATH,
    AUDIT_WARNING_PRICE,
    InvoiceAuditResult,
    decimal_json,
)
from app.services.product_matcher import (
    MATCH_OK,
    MATCH_UNKNOWN,
    MATCH_WARNING,
    ProductMatchResult,
)


MATCHED_SCHEMA_VERSION = "invoice-table-matched/2.0"
AUDIT_SCHEMA_VERSION = "invoice-audit/3.0"


def compute_manual_edits(
    raw_result: OcrTableResult | None,
    corrected_result: OcrTableResult | None,
) -> set[tuple[int, str]]:
    """Tính các ô khác nhau giữa OCR gốc và bản đã sửa tay.

    Trả về tập (chỉ số dòng, tên field); dòng thêm mới ngoài phạm vi OCR gốc
    được bỏ qua đúng như hành vi của cửa sổ OCR Lab.
    """
    edits: set[tuple[int, str]] = set()
    if raw_result is None or corrected_result is None:
        return edits
    for row_index, row in enumerate(corrected_result.rows):
        if row_index >= len(raw_result.rows):
            continue
        original = raw_result.rows[row_index]
        for key, _label in OCR_TABLE_FIELDS:
            if str(getattr(row, key)) != str(getattr(original, key)):
                edits.add((row_index, key))
    return edits


def manual_corrections(
    raw_result: OcrTableResult | None,
    corrected_result: OcrTableResult | None,
) -> list[dict[str, object]]:
    """Liệt kê các ô đã sửa tay theo format {line_number, field, original, corrected}."""
    if raw_result is None or corrected_result is None:
        return []
    corrections: list[dict[str, object]] = []
    for row_index, key in sorted(compute_manual_edits(raw_result, corrected_result)):
        if row_index >= len(raw_result.rows) or row_index >= len(
            corrected_result.rows
        ):
            continue
        corrections.append(
            {
                "line_number": corrected_result.rows[row_index].line_number,
                "field": key,
                "original": getattr(raw_result.rows[row_index], key),
                "corrected": getattr(corrected_result.rows[row_index], key),
            }
        )
    return corrections


def build_matched_result(
    ocr_result: OcrTableResult | None,
    match_results: Sequence[ProductMatchResult],
    corrections: list[dict[str, object]],
) -> dict[str, object]:
    """Đóng gói kết quả Phase 2 theo schema invoice-table-matched/2.0."""
    if ocr_result is None:
        return {
            "schema_version": MATCHED_SCHEMA_VERSION,
            "status": "empty",
            "rows": [],
            "summary": {"ok": 0, "warning": 0, "unknown": 0},
        }
    rows: list[dict[str, object]] = []
    for ocr_row, match in zip(ocr_result.rows, match_results):
        values = ocr_row.to_dict()
        product = match.product if match.is_accepted else None
        if product is not None:
            values.update(
                {
                    "description": product.name,
                    "product_code": product.code,
                    "unit": product.unit or ocr_row.unit,
                    "unit_price": product.unit_price or ocr_row.unit_price,
                }
            )
        values["product_match"] = {
            "status": match.status,
            "type": match.match_type,
            "score": match.score,
            "raw_description": match.raw_text,
            "matched_alias": match.matched_alias,
            "product_id": product.id if product is not None else None,
            "specification": product.specification if product is not None else "",
        }
        rows.append(values)
    summary = {
        "ok": sum(item.status == MATCH_OK for item in match_results),
        "warning": sum(item.status == MATCH_WARNING for item in match_results),
        "unknown": sum(item.status == MATCH_UNKNOWN for item in match_results),
    }
    return {
        "schema_version": MATCHED_SCHEMA_VERSION,
        "status": "success" if summary["unknown"] == 0 else "review",
        "rows": rows,
        "summary": summary,
        "manual_corrections": corrections,
    }


def build_audit_result(
    audit_results: Sequence[InvoiceAuditResult],
    corrections: list[dict[str, object]],
) -> dict[str, object]:
    """Đóng gói kết quả Phase 3 theo schema invoice-audit/3.0."""
    counts = {
        status: sum(item.status == status for item in audit_results)
        for status in (
            AUDIT_OK,
            AUDIT_WARNING_MATCH,
            AUDIT_WARNING_PRICE,
            AUDIT_WARNING_MATH,
            AUDIT_WARNING_DATA,
            AUDIT_UNKNOWN,
        )
    }
    total = sum(
        (item.calculated_amount or 0 for item in audit_results),
        start=0,
    )
    return {
        "schema_version": AUDIT_SCHEMA_VERSION,
        "invoice_meta": {
            "total_invoice_amount": decimal_json(total),
            "line_count": len(audit_results),
        },
        "items": [item.to_dict() for item in audit_results],
        "manual_corrections": corrections,
        "summary": {
            "ok": counts[AUDIT_OK],
            "warning_match": counts[AUDIT_WARNING_MATCH],
            "warning_price": counts[AUDIT_WARNING_PRICE],
            "warning_math": counts[AUDIT_WARNING_MATH],
            "warning_data": counts[AUDIT_WARNING_DATA],
            "unknown": counts[AUDIT_UNKNOWN],
        },
    }
