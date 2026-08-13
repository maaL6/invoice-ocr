from __future__ import annotations

import sqlite3
from dataclasses import asdict
from uuid import uuid4

from app.database.connection import Database
from app.domain.invoice import (
    Invoice,
    InvoiceImage,
    InvoiceImageOcrPayload,
    InvoiceItem,
    utc_now,
)


class InvoiceRepository:
    DEFAULT_INVOICE_NAME = "Hồ sơ chưa có tên"

    def __init__(self, database: Database) -> None:
        self.database = database

    def create(self, invoice: Invoice | None = None) -> Invoice:
        invoice = invoice or Invoice.new()
        with self.database.connect() as connection:
            if not invoice.document_number.strip():
                invoice.document_number = self._next_default_invoice_name(connection)
            values = asdict(invoice)
            connection.execute(
                """
                INSERT INTO invoices (
                    id, document_type, document_number, document_date, seller,
                    receiver, address, tax_code, creator, notes, status,
                    use_image_dates, use_image_notes, created_at, updated_at
                ) VALUES (
                    :id, :document_type, :document_number, :document_date, :seller,
                    :receiver, :address, :tax_code, :creator, :notes, :status,
                    :use_image_dates, :use_image_notes, :created_at, :updated_at
                )
                """,
                values,
            )
            connection.execute(
                "INSERT INTO edit_history(invoice_id, action, created_at) VALUES (?, 'created', ?)",
                (invoice.id, invoice.created_at),
            )
        return invoice

    @classmethod
    def _default_invoice_name_numbers(
        cls, connection: sqlite3.Connection
    ) -> set[int]:
        prefix = f"{cls.DEFAULT_INVOICE_NAME} ("
        result: set[int] = set()
        for row in connection.execute("SELECT document_number FROM invoices"):
            name = str(row[0]).strip()
            if not name.startswith(prefix) or not name.endswith(")"):
                continue
            suffix = name[len(prefix) : -1]
            if suffix.isdigit() and int(suffix) > 0:
                result.add(int(suffix))
        return result

    @classmethod
    def _next_default_invoice_name(
        cls,
        connection: sqlite3.Connection,
        used_numbers: set[int] | None = None,
    ) -> str:
        used = (
            used_numbers
            if used_numbers is not None
            else cls._default_invoice_name_numbers(connection)
        )
        number = 1
        while number in used:
            number += 1
        used.add(number)
        return f"{cls.DEFAULT_INVOICE_NAME} ({number})"

    def ensure_default_invoice_names(self) -> int:
        """Gán tên duy nhất cho hồ sơ cũ còn để trống."""
        updated = 0
        with self.database.connect() as connection:
            used = self._default_invoice_name_numbers(connection)
            rows = connection.execute(
                """
                SELECT id FROM invoices
                WHERE TRIM(document_number) = ''
                ORDER BY created_at, id
                """
            ).fetchall()
            for row in rows:
                name = self._next_default_invoice_name(connection, used)
                connection.execute(
                    "UPDATE invoices SET document_number = ? WHERE id = ?",
                    (name, str(row[0])),
                )
                updated += 1
        return updated

    def rename_invoice(self, invoice_id: str, document_number: str) -> Invoice:
        name = document_number.strip()
        if not name:
            raise ValueError("Tên hồ sơ không được để trống.")
        now = utc_now()
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE invoices
                SET document_number = ?, updated_at = ?
                WHERE id = ?
                """,
                (name, now, invoice_id),
            )
            if cursor.rowcount != 1:
                raise LookupError(f"Không tìm thấy hồ sơ {invoice_id}")
            connection.execute(
                """
                INSERT INTO edit_history(invoice_id, action, created_at)
                VALUES (?, 'renamed', ?)
                """,
                (invoice_id, now),
            )
            row = connection.execute(
                "SELECT * FROM invoices WHERE id = ?", (invoice_id,)
            ).fetchone()
        if row is None:
            raise LookupError(f"Không tìm thấy hồ sơ {invoice_id}")
        return self._invoice_from_row(row)

    def get(self, invoice_id: str) -> Invoice | None:
        with self.database.connect() as connection:
            row = connection.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
        return self._invoice_from_row(row) if row else None

    def list_all(self) -> list[Invoice]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM invoices ORDER BY updated_at DESC, created_at DESC"
            ).fetchall()
        return [self._invoice_from_row(row) for row in rows]

    def save(self, invoice: Invoice) -> Invoice:
        saved = invoice.with_updates()
        values = asdict(saved)
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE invoices SET
                    document_type=:document_type,
                    document_number=:document_number,
                    document_date=:document_date,
                    seller=:seller,
                    receiver=:receiver,
                    address=:address,
                    tax_code=:tax_code,
                    creator=:creator,
                    notes=:notes,
                    status=:status,
                    use_image_dates=:use_image_dates,
                    use_image_notes=:use_image_notes,
                    updated_at=:updated_at
                WHERE id=:id
                """,
                values,
            )
            if cursor.rowcount != 1:
                raise LookupError(f"Không tìm thấy hồ sơ {invoice.id}")
            connection.execute(
                "INSERT INTO edit_history(invoice_id, action, created_at) VALUES (?, 'updated', ?)",
                (saved.id, saved.updated_at),
            )
        return saved

    def delete(self, invoice_id: str) -> bool:
        with self.database.connect() as connection:
            cursor = connection.execute("DELETE FROM invoices WHERE id = ?", (invoice_id,))
        return cursor.rowcount == 1

    def list_images(self, invoice_id: str) -> list[InvoiceImage]:
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM invoice_images
                WHERE invoice_id = ?
                ORDER BY display_order, created_at
                """,
                (invoice_id,),
            ).fetchall()
        return [self._image_from_row(row) for row in rows]

    def get_image(self, image_id: str) -> InvoiceImage | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM invoice_images WHERE id = ?", (image_id,)
            ).fetchone()
        return self._image_from_row(row) if row else None

    def image_name_exists(self, invoice_id: str, original_name: str) -> bool:
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM invoice_images
                WHERE invoice_id = ? AND original_name = ? COLLATE NOCASE
                LIMIT 1
                """,
                (invoice_id, original_name.strip()),
            ).fetchone()
        return row is not None

    def add_image(
        self,
        invoice_id: str,
        original_name: str,
        relative_path: str,
        *,
        image_id: str | None = None,
    ) -> InvoiceImage:
        now = utc_now()
        image = InvoiceImage(
            id=image_id or str(uuid4()),
            invoice_id=invoice_id,
            original_name=original_name,
            relative_path=relative_path,
            display_order=self._next_image_order(invoice_id),
            created_at=now,
        )
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO invoice_images(
                    id, invoice_id, original_name, relative_path, display_order, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    image.id,
                    image.invoice_id,
                    image.original_name,
                    image.relative_path,
                    image.display_order,
                    image.created_at,
                ),
            )
            connection.execute(
                "UPDATE invoices SET updated_at = ? WHERE id = ?", (now, invoice_id)
            )
        return image

    def delete_image(self, image_id: str) -> InvoiceImage | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM invoice_images WHERE id = ?", (image_id,)
            ).fetchone()
            if not row:
                return None
            image = self._image_from_row(row)
            connection.execute("DELETE FROM invoice_images WHERE id = ?", (image_id,))
            connection.execute(
                "UPDATE invoices SET updated_at = ? WHERE id = ?", (utc_now(), image.invoice_id)
            )
        return image

    def update_image_ocr_status(
        self,
        image_id: str,
        status: str,
        *,
        confidence: float | None = None,
        message: str = "",
    ) -> InvoiceImage | None:
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE invoice_images
                SET ocr_status = ?, ocr_confidence = ?, ocr_message = ?
                WHERE id = ?
                """,
                (status, confidence, message, image_id),
            )
            if cursor.rowcount != 1:
                return None
            row = connection.execute(
                "SELECT * FROM invoice_images WHERE id = ?", (image_id,)
            ).fetchone()
        return self._image_from_row(row) if row else None

    def update_image_metadata(
        self, image_id: str, *, document_date: str, note_text: str
    ) -> InvoiceImage | None:
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE invoice_images
                SET document_date = ?, note_text = ?, updated_at = ?
                WHERE id = ?
                """,
                (document_date.strip(), note_text.strip(), utc_now(), image_id),
            )
            if cursor.rowcount != 1:
                return None
            row = connection.execute(
                "SELECT * FROM invoice_images WHERE id = ?", (image_id,)
            ).fetchone()
        return self._image_from_row(row) if row else None

    def save_image_order(self, invoice_id: str, image_ids: list[str]) -> None:
        with self.database.connect() as connection:
            existing = {
                str(row[0])
                for row in connection.execute(
                    "SELECT id FROM invoice_images WHERE invoice_id = ?", (invoice_id,)
                ).fetchall()
            }
            if set(image_ids) != existing or len(image_ids) != len(existing):
                raise ValueError("Danh sách thứ tự ảnh không khớp hồ sơ hiện tại.")
            for display_order, image_id in enumerate(image_ids):
                connection.execute(
                    "UPDATE invoice_images SET display_order = ? WHERE id = ? AND invoice_id = ?",
                    (display_order, image_id, invoice_id),
                )
            connection.execute(
                "UPDATE invoices SET updated_at = ? WHERE id = ?", (utc_now(), invoice_id)
            )

    def reset_stale_ocr_processing(self, *, message: str = "") -> int:
        """Trả ảnh kẹt 'processing' về 'pending' khi mở lại ứng dụng.

        App thoát/crash giữa lúc OCR chạy sẽ để lại ocr_status='processing'
        mồ côi trong DB; không còn tác vụ nào cập nhật tiếp nên ảnh hiển thị
        "Đang nhận dạng" vô thời hạn. Gọi hàm này lúc khởi động để đưa các
        ảnh đó về 'pending' kèm thông điệp giải thích. Trả về số ảnh đã reset.
        """
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE invoice_images
                SET ocr_status = 'pending', ocr_confidence = NULL, ocr_message = ?
                WHERE ocr_status = 'processing'
                """,
                (message,),
            )
        return cursor.rowcount

    def save_image_ocr_payload(
        self,
        image_id: str,
        *,
        original_json: str,
        raw_response: str = "",
        source_edit_version: int = 0,
        source_ocr_input_fingerprint: str = "",
    ) -> InvoiceImageOcrPayload:
        """Lưu (upsert) payload OCR gốc của một ảnh hồ sơ."""
        payload = InvoiceImageOcrPayload(
            image_id=image_id,
            original_ocr_json=original_json,
            raw_response=raw_response,
            updated_at=utc_now(),
            source_edit_version=source_edit_version,
            source_ocr_input_fingerprint=source_ocr_input_fingerprint,
        )
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO invoice_image_ocr(
                    image_id, original_ocr_json, raw_response, updated_at,
                    source_edit_version, source_ocr_input_fingerprint
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(image_id) DO UPDATE SET
                    original_ocr_json=excluded.original_ocr_json,
                    raw_response=excluded.raw_response,
                    updated_at=excluded.updated_at,
                    source_edit_version=excluded.source_edit_version,
                    source_ocr_input_fingerprint=excluded.source_ocr_input_fingerprint
                """,
                (
                    payload.image_id,
                    payload.original_ocr_json,
                    payload.raw_response,
                    payload.updated_at,
                    payload.source_edit_version,
                    payload.source_ocr_input_fingerprint,
                ),
            )
        return payload

    def get_image_ocr_payload(self, image_id: str) -> InvoiceImageOcrPayload | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM invoice_image_ocr WHERE image_id = ?", (image_id,)
            ).fetchone()
        return InvoiceImageOcrPayload(**dict(row)) if row else None

    def update_image_assets(
        self,
        image_id: str,
        *,
        thumbnail_relative_path: str,
        mime_type: str,
        width: int,
        height: int,
        file_size: int,
        exif_orientation: int,
        original_checksum: str,
        processing_status: str = "ready",
        processing_message: str = "",
    ) -> InvoiceImage | None:
        now = utc_now()
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE invoice_images SET
                    thumbnail_relative_path=?, mime_type=?, width=?, height=?,
                    file_size=?, exif_orientation=?, original_checksum=?,
                    processing_status=?, processing_message=?, updated_at=?
                WHERE id=?
                """,
                (
                    thumbnail_relative_path,
                    mime_type,
                    width,
                    height,
                    file_size,
                    exif_orientation,
                    original_checksum,
                    processing_status,
                    processing_message,
                    now,
                    image_id,
                ),
            )
            if cursor.rowcount != 1:
                return None
            row = connection.execute(
                "SELECT * FROM invoice_images WHERE id = ?", (image_id,)
            ).fetchone()
        return self._image_from_row(row) if row else None

    def update_image_edit(
        self,
        image_id: str,
        *,
        processed_relative_path: str,
        rotation: int,
        crop_points: str,
        preset: str,
        processing_status: str = "ready",
        processing_message: str = "",
    ) -> InvoiceImage | None:
        now = utc_now()
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE invoice_images SET
                    processed_relative_path=?, rotation=?, crop_points=?, preset=?,
                    processing_status=?, processing_message=?, edit_version=edit_version + 1,
                    updated_at=?, ocr_status='pending', ocr_confidence=NULL,
                    ocr_message=''
                WHERE id=?
                """,
                (
                    processed_relative_path,
                    rotation % 360,
                    crop_points,
                    preset,
                    processing_status,
                    processing_message,
                    now,
                    image_id,
                ),
            )
            if cursor.rowcount != 1:
                return None
            # Payload OCR gắn với pixels của edit_version cũ; giữ lại sẽ cho
            # phép người dùng áp nhầm kết quả sau khi crop/xoay/preset đổi.
            connection.execute(
                "DELETE FROM invoice_image_ocr WHERE image_id = ?", (image_id,)
            )
            row = connection.execute(
                "SELECT * FROM invoice_images WHERE id = ?", (image_id,)
            ).fetchone()
        return self._image_from_row(row) if row else None

    def update_image_rotation(
        self, image_id: str, rotation: int
    ) -> InvoiceImage | None:
        """Persist a user rotation and invalidate every derived OCR artifact."""
        now = utc_now()
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE invoice_images SET
                    rotation=?, processed_relative_path='', crop_points='',
                    preset='original', ocr_input_relative_path='',
                    ocr_input_fingerprint='', auto_crop_points='',
                    auto_crop_detected=0, processing_status='ready',
                    processing_message='', edit_version=edit_version + 1,
                    updated_at=?, ocr_status='pending', ocr_confidence=NULL,
                    ocr_message=''
                WHERE id=?
                """,
                (rotation % 360, now, image_id),
            )
            if cursor.rowcount != 1:
                return None
            connection.execute(
                "DELETE FROM invoice_image_ocr WHERE image_id = ?", (image_id,)
            )
            row = connection.execute(
                "SELECT * FROM invoice_images WHERE id = ?", (image_id,)
            ).fetchone()
        return self._image_from_row(row) if row else None

    def update_ocr_input_asset(
        self,
        image_id: str,
        *,
        expected_edit_version: int,
        relative_path: str,
        fingerprint: str,
        crop_points: str,
        crop_detected: bool,
        message: str = "",
    ) -> InvoiceImage | None:
        """Attach a derived OCR JPEG only if its source version is still current."""
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE invoice_images SET
                    ocr_input_relative_path=?, ocr_input_fingerprint=?,
                    auto_crop_points=?, auto_crop_detected=?,
                    processing_status='ready', processing_message=?, updated_at=?
                WHERE id=? AND edit_version=?
                """,
                (
                    relative_path,
                    fingerprint,
                    crop_points,
                    int(crop_detected),
                    message,
                    utc_now(),
                    image_id,
                    expected_edit_version,
                ),
            )
            if cursor.rowcount != 1:
                return None
            row = connection.execute(
                "SELECT * FROM invoice_images WHERE id = ?", (image_id,)
            ).fetchone()
        return self._image_from_row(row) if row else None

    def list_items(self, invoice_id: str, image_id: str | None = None) -> list[InvoiceItem]:
        with self.database.connect() as connection:
            if image_id is not None:
                rows = connection.execute(
                    """
                    SELECT * FROM invoice_items
                    WHERE invoice_id = ? AND image_id = ?
                    ORDER BY line_number
                    """,
                    (invoice_id, image_id),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT * FROM invoice_items
                    WHERE invoice_id = ?
                    ORDER BY line_number
                    """,
                    (invoice_id,),
                ).fetchall()
        return [self._item_from_row(row) for row in rows]

    def move_legacy_items_to_image(self, invoice_id: str, image_id: str) -> int:
        """Gắn các dòng cũ chưa có image_id vào ảnh đầu tiên, không tạo lại id."""
        with self.database.connect() as connection:
            target_count = int(
                connection.execute(
                    """
                    SELECT COUNT(*) FROM invoice_items
                    WHERE invoice_id = ? AND image_id = ?
                    """,
                    (invoice_id, image_id),
                ).fetchone()[0]
            )
            if target_count:
                return 0
            cursor = connection.execute(
                """
                UPDATE invoice_items SET image_id = ?
                WHERE invoice_id = ? AND image_id = ''
                """,
                (image_id, invoice_id),
            )
        return cursor.rowcount

    def replace_items(self, invoice_id: str, items: list[InvoiceItem], image_id: str = "") -> list[InvoiceItem]:
        """Lưu ảnh chụp hiện tại của bảng trong một transaction."""
        with self.database.connect() as connection:
            saved_items = self._replace_items_in_connection(
                connection, invoice_id, items, image_id=image_id
            )
            connection.execute(
                "UPDATE invoices SET updated_at = ? WHERE id = ?", (utc_now(), invoice_id)
            )
        return saved_items

    def confirm_image_items(
        self,
        invoice_id: str,
        image_id: str,
        items: list[InvoiceItem],
        *,
        confidence: float | None = None,
        message: str = "",
    ) -> tuple[list[InvoiceItem], InvoiceImage]:
        """Lưu bảng và xác nhận ảnh nguyên tử trong cùng transaction SQLite."""
        with self.database.connect() as connection:
            image_row = connection.execute(
                "SELECT id FROM invoice_images WHERE id = ? AND invoice_id = ?",
                (image_id, invoice_id),
            ).fetchone()
            if image_row is None:
                raise ValueError("Ảnh không còn thuộc hồ sơ hiện tại.")
            saved_items = self._replace_items_in_connection(
                connection, invoice_id, items, image_id=image_id
            )
            if not saved_items:
                raise ValueError("Bảng chưa có dữ liệu để xác nhận.")
            connection.execute(
                """
                UPDATE invoice_images
                SET ocr_status = 'confirmed', ocr_confidence = ?, ocr_message = ?
                WHERE id = ? AND invoice_id = ?
                """,
                (confidence, message, image_id, invoice_id),
            )
            connection.execute(
                "UPDATE invoices SET updated_at = ? WHERE id = ?",
                (utc_now(), invoice_id),
            )
            confirmed_row = connection.execute(
                "SELECT * FROM invoice_images WHERE id = ?", (image_id,)
            ).fetchone()
        if confirmed_row is None:
            raise RuntimeError("Không thể đọc lại ảnh vừa xác nhận.")
        return saved_items, self._image_from_row(confirmed_row)

    @staticmethod
    def _replace_items_in_connection(
        connection: sqlite3.Connection,
        invoice_id: str,
        items: list[InvoiceItem],
        *,
        image_id: str = "",
    ) -> list[InvoiceItem]:
        saved_items: list[InvoiceItem] = []
        if image_id:
            connection.execute(
                "DELETE FROM invoice_items WHERE invoice_id = ? AND image_id = ?",
                (invoice_id, image_id),
            )
        else:
            connection.execute(
                "DELETE FROM invoice_items WHERE invoice_id = ?", (invoice_id,)
            )
        for line_number, item in enumerate(items, start=1):
            if not item.has_content():
                continue
            saved = InvoiceItem(
                id=item.id or str(uuid4()),
                invoice_id=invoice_id,
                image_id=image_id or item.image_id,
                line_number=line_number,
                description=item.description,
                product_code=item.product_code,
                unit=item.unit,
                requested_quantity=item.requested_quantity,
                actual_quantity=item.actual_quantity,
                unit_price=item.unit_price,
                amount=item.amount,
                notes=item.notes,
                product_id=item.product_id,
                ocr_source_text=item.ocr_source_text,
                price_overridden=int(bool(item.price_overridden)),
            )
            connection.execute(
                """
                INSERT INTO invoice_items(
                    id, invoice_id, image_id, line_number, description, product_code, unit,
                    requested_quantity, actual_quantity, unit_price, amount, notes,
                    product_id, ocr_source_text, price_overridden
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    saved.id,
                    saved.invoice_id,
                    saved.image_id,
                    saved.line_number,
                    saved.description,
                    saved.product_code,
                    saved.unit,
                    saved.requested_quantity,
                    saved.actual_quantity,
                    saved.unit_price,
                    saved.amount,
                    saved.notes,
                    saved.product_id,
                    saved.ocr_source_text,
                    saved.price_overridden,
                ),
            )
            saved_items.append(saved)
        return saved_items

    def _next_image_order(self, invoice_id: str) -> int:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(MAX(display_order), -1) + 1 FROM invoice_images WHERE invoice_id = ?",
                (invoice_id,),
            ).fetchone()
        return int(row[0])

    @staticmethod
    def _invoice_from_row(row: object) -> Invoice:
        return Invoice(**dict(row))  # type: ignore[arg-type]

    @staticmethod
    def _image_from_row(row: object) -> InvoiceImage:
        return InvoiceImage(**dict(row))  # type: ignore[arg-type]

    @staticmethod
    def _item_from_row(row: object) -> InvoiceItem:
        return InvoiceItem(**dict(row))  # type: ignore[arg-type]
