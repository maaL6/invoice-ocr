from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Iterable

from app.services.product_matcher import (
    MATCH_OK,
    MATCH_UNKNOWN,
    ProductMatchResult,
)


AUDIT_OK = "OK"
AUDIT_WARNING_MATCH = "WARNING_MATCH"
AUDIT_WARNING_PRICE = "WARNING_PRICE"
AUDIT_WARNING_MATH = "WARNING_MATH"
AUDIT_WARNING_DATA = "WARNING_DATA"
AUDIT_UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class InvoiceAuditResult:
    line_number: int
    raw_text: str
    matched_sku: str | None
    product_id: str | None
    display_name: str
    unit: str
    quantity: Decimal | None
    invoice_price: Decimal | None
    applied_price: Decimal | None
    invoice_amount: Decimal | None
    calculated_amount: Decimal | None
    price_source: str
    status: str
    warning_msg: str
    confidence_score: float

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.line_number,
            "raw_text": self.raw_text,
            "matched_sku": self.matched_sku,
            "product_id": self.product_id,
            "display_name": self.display_name,
            "unit": self.unit,
            "quantity": decimal_json(self.quantity),
            "invoice_price": decimal_json(self.invoice_price),
            "applied_price": decimal_json(self.applied_price),
            "invoice_amount": decimal_json(self.invoice_amount),
            "calculated_amount": decimal_json(self.calculated_amount),
            "total_amount": decimal_json(self.calculated_amount),
            "price_source": self.price_source,
            "status": self.status,
            "warning_msg": self.warning_msg,
            "confidence_score": self.confidence_score,
        }


class InvoiceBusinessEngine:
    """Giai đoạn 3: áp giá chuẩn và kiểm toán số lượng × đơn giá."""

    def process_item(
        self,
        ocr_row: object,
        matched: ProductMatchResult,
    ) -> InvoiceAuditResult:
        raw_text = str(getattr(ocr_row, "description", ""))
        line_number = int(getattr(ocr_row, "line_number", 0) or 0)
        quantity_text = str(
            getattr(ocr_row, "actual_quantity", "")
            or getattr(ocr_row, "requested_quantity", "")
        )
        quantity = parse_decimal(quantity_text)
        invoice_price = parse_decimal(str(getattr(ocr_row, "unit_price", "")))
        invoice_amount = parse_decimal(str(getattr(ocr_row, "amount", "")))

        product = matched.product if matched.status != MATCH_UNKNOWN else None
        if product is not None:
            applied_price = parse_decimal(product.unit_price)
            if applied_price is None:
                applied_price = invoice_price
                price_source = "INVOICE_FALLBACK"
            elif product.specification.strip():
                price_source = "VARIANT_CATALOG"
            else:
                price_source = "MASTER_CATALOG"
            matched_sku = product.code
            product_id = product.id
            display_name = product.name
            unit = product.unit or str(getattr(ocr_row, "unit", ""))
        else:
            applied_price = invoice_price
            price_source = "INVOICE_VLM"
            matched_sku = None
            product_id = None
            display_name = raw_text
            unit = str(getattr(ocr_row, "unit", "")) or "Cái"

        calculated_amount = (
            quantity * applied_price
            if quantity is not None and applied_price is not None
            else None
        )
        invoice_calculated = (
            quantity * invoice_price
            if quantity is not None and invoice_price is not None
            else None
        )

        status, warning = self._classify(
            matched,
            quantity=quantity,
            invoice_price=invoice_price,
            applied_price=applied_price,
            invoice_amount=invoice_amount,
            invoice_calculated=invoice_calculated,
            calculated_amount=calculated_amount,
        )
        return InvoiceAuditResult(
            line_number=line_number,
            raw_text=raw_text,
            matched_sku=matched_sku,
            product_id=product_id,
            display_name=display_name,
            unit=unit,
            quantity=quantity,
            invoice_price=invoice_price,
            applied_price=applied_price,
            invoice_amount=invoice_amount,
            calculated_amount=calculated_amount,
            price_source=price_source,
            status=status,
            warning_msg=warning,
            confidence_score=matched.score,
        )

    def process_rows(
        self,
        rows: Iterable[object],
        matches: Iterable[ProductMatchResult],
    ) -> list[InvoiceAuditResult]:
        return [
            self.process_item(row, match)
            for row, match in zip(rows, matches)
        ]

    @staticmethod
    def _classify(
        matched: ProductMatchResult,
        *,
        quantity: Decimal | None,
        invoice_price: Decimal | None,
        applied_price: Decimal | None,
        invoice_amount: Decimal | None,
        invoice_calculated: Decimal | None,
        calculated_amount: Decimal | None,
    ) -> tuple[str, str]:
        if matched.status == MATCH_UNKNOWN or matched.product is None:
            return AUDIT_UNKNOWN, "Sản phẩm chưa được xác nhận trong bảng giá."

        missing = [
            label
            for label, value in (
                ("số lượng", quantity),
                ("đơn giá áp dụng", applied_price),
                ("thành tiền hóa đơn", invoice_amount),
            )
            if value is None
        ]
        if missing:
            return (
                AUDIT_WARNING_DATA,
                "Thiếu dữ liệu để đối soát: " + ", ".join(missing) + ".",
            )

        assert quantity is not None
        assert applied_price is not None
        assert invoice_amount is not None
        assert calculated_amount is not None

        if invoice_calculated is not None and not money_equal(
            invoice_calculated, invoice_amount
        ):
            return (
                AUDIT_WARNING_MATH,
                "Lệch phép tính trên hóa đơn: "
                f"{format_decimal(quantity)} × {format_money(invoice_price)} = "
                f"{format_money(invoice_calculated)}, nhưng hóa đơn ghi "
                f"{format_money(invoice_amount)}.",
            )

        if invoice_price is not None and not money_equal(invoice_price, applied_price):
            return (
                AUDIT_WARNING_PRICE,
                f"Giá hóa đơn ({format_money(invoice_price)}) khác giá niêm yết "
                f"({format_money(applied_price)}). Theo giá chuẩn, thành tiền là "
                f"{format_money(calculated_amount)}.",
            )

        if not money_equal(calculated_amount, invoice_amount):
            return (
                AUDIT_WARNING_MATH,
                "Lệch phép tính thành tiền: "
                f"{format_decimal(quantity)} × {format_money(applied_price)} = "
                f"{format_money(calculated_amount)}, nhưng hóa đơn ghi "
                f"{format_money(invoice_amount)}.",
            )

        if matched.status != MATCH_OK:
            return (
                AUDIT_WARNING_MATCH,
                f"Sản phẩm mới chỉ khớp tạm thời ở mức {matched.score:.2f}%; "
                "cần xác nhận trước khi duyệt.",
            )
        return AUDIT_OK, ""


def parse_decimal(value: str) -> Decimal | None:
    text = str(value or "").strip()
    if not text:
        return None
    negative = text.startswith("-") or (text.startswith("(") and text.endswith(")"))
    compact = re.sub(r"[^0-9,.]", "", text)
    if not compact or not any(char.isdigit() for char in compact):
        return None
    if "," in compact and "." in compact:
        decimal_separator = "," if compact.rfind(",") > compact.rfind(".") else "."
        compact = compact.replace("." if decimal_separator == "," else ",", "")
        compact = compact.replace(decimal_separator, ".")
    elif "," in compact or "." in compact:
        separator = "," if "," in compact else "."
        groups = compact.split(separator)
        if len(groups) > 2 or (len(groups) == 2 and len(groups[1]) == 3):
            compact = "".join(groups)
        else:
            compact = ".".join(groups)
    try:
        result = Decimal(compact)
    except InvalidOperation:
        return None
    return -result if negative else result


def money_equal(left: Decimal, right: Decimal, tolerance: Decimal = Decimal("0.01")) -> bool:
    return abs(left - right) <= tolerance


def decimal_json(value: Decimal | int | float | None) -> int | float | None:
    if value is None:
        return None
    decimal_value = value if isinstance(value, Decimal) else Decimal(str(value))
    if decimal_value == decimal_value.to_integral_value():
        return int(decimal_value)
    return float(decimal_value)


def format_decimal(value: Decimal | None) -> str:
    if value is None:
        return "—"
    normalized = format(value, "f")
    return normalized.rstrip("0").rstrip(".") if "." in normalized else normalized


def format_money(value: Decimal | None) -> str:
    if value is None:
        return "—"
    return f"{value:,.0f}đ"
