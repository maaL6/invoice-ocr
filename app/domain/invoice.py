from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import uuid4


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(slots=True)
class Invoice:
    id: str
    document_type: str = "Hóa đơn"
    document_number: str = ""
    document_date: str = ""
    seller: str = ""
    receiver: str = ""
    address: str = ""
    tax_code: str = ""
    creator: str = ""
    notes: str = ""
    status: str = "draft"
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def new(cls) -> "Invoice":
        now = utc_now()
        return cls(id=str(uuid4()), created_at=now, updated_at=now)

    def with_updates(self, **changes: str) -> "Invoice":
        return replace(self, **changes, updated_at=utc_now())


@dataclass(slots=True)
class InvoiceImage:
    id: str
    invoice_id: str
    original_name: str
    relative_path: str
    display_order: int
    created_at: str
    ocr_status: str = "pending"
    ocr_confidence: float | None = None
    ocr_message: str = ""


@dataclass(slots=True)
class InvoiceItem:
    """Một dòng dữ liệu có khóa ổn định để giao diện và OCR dùng chung."""

    id: str
    invoice_id: str
    line_number: int
    description: str = ""
    product_code: str = ""
    unit: str = ""
    requested_quantity: str = ""
    actual_quantity: str = ""
    unit_price: str = ""
    amount: str = ""
    notes: str = ""
    product_id: str | None = None

    def has_content(self) -> bool:
        return any(
            value.strip()
            for value in (
                self.description,
                self.product_code,
                self.unit,
                self.requested_quantity,
                self.actual_quantity,
                self.unit_price,
                self.amount,
                self.notes,
            )
        )
