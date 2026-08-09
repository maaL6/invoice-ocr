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
    use_image_dates: int = 0
    use_image_notes: int = 0
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def new(cls) -> "Invoice":
        now = utc_now()
        return cls(id=str(uuid4()), created_at=now, updated_at=now)

    def with_updates(self, **changes: object) -> "Invoice":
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
    thumbnail_relative_path: str = ""
    processed_relative_path: str = ""
    ocr_input_relative_path: str = ""
    ocr_input_fingerprint: str = ""
    auto_crop_points: str = ""
    auto_crop_detected: int = 0
    mime_type: str = ""
    width: int = 0
    height: int = 0
    file_size: int = 0
    exif_orientation: int = 1
    rotation: int = 0
    crop_points: str = ""
    preset: str = "original"
    processing_status: str = "ready"
    processing_message: str = ""
    original_checksum: str = ""
    edit_version: int = 0
    updated_at: str = ""
    document_date: str = ""
    note_text: str = ""


@dataclass(slots=True)
class InvoiceImageOcrPayload:
    """Payload OCR gốc lưu theo từng ảnh của hồ sơ."""

    image_id: str
    original_ocr_json: str = ""
    raw_response: str = ""
    updated_at: str = ""
    # Phiên bản ảnh xử lý đã thực sự được gửi OCR. None nghĩa là payload cũ
    # không thể chứng minh còn khớp với pixels hiện tại.
    source_edit_version: int | None = None
    source_ocr_input_fingerprint: str = ""


@dataclass(slots=True)
class InvoiceItem:
    """Một dòng dữ liệu có khóa ổn định để giao diện và OCR dùng chung."""

    id: str
    invoice_id: str
    image_id: str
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
    # Mô tả nguyên bản API OCR trả về. Giá trị này không đổi khi app điền
    # tên sản phẩm chuẩn, nhờ đó lựa chọn sửa của người dùng học đúng alias.
    ocr_source_text: str = ""
    # Cờ bền vững: chỉ bật khi người dùng trực tiếp sửa ô đơn giá trong bảng.
    # Không suy luận từ chênh lệch bảng giá để tránh tô đỏ dữ liệu chưa hề được sửa.
    price_overridden: int = 0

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
