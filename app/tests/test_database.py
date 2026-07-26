from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.database.connection import Database
from app.database.migrations import MIGRATIONS
from app.database.repositories import InvoiceRepository
from app.domain.invoice import InvoiceItem
from app.ocr_lab.models import OcrTableResult, OcrTableRow
from app.ocr_lab.session_store import OcrSessionStore


class InvoiceRepositoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        database = Database(Path(self.temp_dir.name) / "test.sqlite3")
        database.initialize()
        self.repository = InvoiceRepository(database)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_create_save_open_and_delete_invoice(self) -> None:
        invoice = self.repository.create()
        updated = invoice.with_updates(document_number="HD-001", seller="Công ty A")
        saved = self.repository.save(updated)

        loaded = self.repository.get(invoice.id)
        self.assertIsNotNone(loaded)
        self.assertEqual("HD-001", loaded.document_number)
        self.assertEqual("Công ty A", loaded.seller)
        self.assertEqual(saved.updated_at, loaded.updated_at)

        self.assertTrue(self.repository.delete(invoice.id))
        self.assertIsNone(self.repository.get(invoice.id))

    def test_migration_is_idempotent(self) -> None:
        self.repository.database.initialize()
        self.repository.database.initialize()
        self.assertEqual([], self.repository.list_all())

    def test_product_catalog_migration_upgrades_phase_one_database(self) -> None:
        legacy_database = Database(Path(self.temp_dir.name) / "legacy.sqlite3")
        with legacy_database.connect() as connection:
            for version, script in enumerate(MIGRATIONS[:3], start=1):
                connection.executescript(script)
                connection.execute(f"PRAGMA user_version = {version}")

        legacy_database.initialize()

        with legacy_database.connect() as connection:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            product_table = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='products'"
            ).fetchone()
            invoice_item_columns = {
                str(row[1]) for row in connection.execute("PRAGMA table_info(invoice_items)")
            }
            image_columns = {
                str(row[1]) for row in connection.execute("PRAGMA table_info(invoice_images)")
            }
        self.assertEqual(len(MIGRATIONS), version)
        self.assertIsNotNone(product_table)
        self.assertIn("product_id", invoice_item_columns)
        self.assertTrue(
            {
                "thumbnail_relative_path",
                "processed_relative_path",
                "rotation",
                "crop_points",
                "preset",
                "original_checksum",
            }.issubset(image_columns)
        )

    def test_replace_and_reload_invoice_items(self) -> None:
        invoice = self.repository.create()
        items = [
            InvoiceItem(
                id="item-1",
                invoice_id=invoice.id,
                line_number=1,
                description="Bu lông M8",
                product_code="BL-M8",
                unit="cái",
                requested_quantity="10",
                actual_quantity="8",
                unit_price="2500",
                amount="20000",
            )
        ]

        self.repository.replace_items(invoice.id, items)
        loaded = self.repository.list_items(invoice.id)

        self.assertEqual(1, len(loaded))
        self.assertEqual("Bu lông M8", loaded[0].description)
        self.assertEqual("8", loaded[0].actual_quantity)
        self.assertEqual("20000", loaded[0].amount)

    def test_image_ocr_status_is_persisted(self) -> None:
        invoice = self.repository.create()
        image = self.repository.add_image(invoice.id, "hoa-don.png", "images/hoa-don.png")

        self.assertEqual("pending", image.ocr_status)
        updated = self.repository.update_image_ocr_status(
            image.id,
            "review",
            confidence=0.86,
            message="Cần kiểm tra mã số thuế",
        )

        self.assertIsNotNone(updated)
        self.assertEqual("review", updated.ocr_status)
        self.assertEqual(0.86, updated.ocr_confidence)
        self.assertEqual("Cần kiểm tra mã số thuế", updated.ocr_message)


class OcrLabMigrationTest(unittest.TestCase):
    """Migration 6 đưa bảng phiên lô OCR vào database chính dùng chung."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_fresh_database_migrates_to_latest_with_ocr_lab_tables(self) -> None:
        database = Database(self.root / "fresh.sqlite3")
        database.initialize()

        with database.connect() as connection:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            tables = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            indexes = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                )
            }
            document_columns = {
                str(row[1])
                for row in connection.execute("PRAGMA table_info(ocr_lab_documents)")
            }

        self.assertEqual(len(MIGRATIONS), version)
        self.assertIn("ocr_lab_documents", tables)
        self.assertIn("ocr_lab_settings", tables)
        self.assertIn("idx_ocr_lab_documents_batch", indexes)
        self.assertEqual(
            {
                "id",
                "image_path",
                "image_name",
                "document_date",
                "note_text",
                "original_ocr_json",
                "corrected_ocr_json",
                "raw_response",
                "added_to_batch",
                "updated_at",
                "sort_index",
            },
            document_columns,
        )

    def test_session_store_round_trip_on_migrated_database(self) -> None:
        image = self.root / "invoice.png"
        image.write_bytes(b"anh-mau")
        database = Database(self.root / "shared.sqlite3")
        database.initialize()

        store = OcrSessionStore(database)
        store.ensure_image(image, "image-1")
        result = OcrTableResult(
            status="success",
            document_date="26.7.2026",
            rows=(OcrTableRow(1, description="Mực Epson 027"),),
        )
        store.save_state(
            image,
            document_date="26.7.2026",
            note_text="Ghi chú lô",
            original_result=result,
            corrected_result=result,
            raw_response="raw",
            added_to_batch=True,
        )
        store.set_setting("company_name", "CÔNG TY TEST")

        reopened = OcrSessionStore(database)
        record = reopened.get(image)

        self.assertIsNotNone(record)
        self.assertEqual("Ghi chú lô", record.note_text)  # type: ignore[union-attr]
        self.assertEqual(
            "Mực Epson 027",
            record.corrected_result().rows[0].description,  # type: ignore[union-attr]
        )
        self.assertTrue(record.added_to_batch)  # type: ignore[union-attr]
        self.assertEqual("CÔNG TY TEST", reopened.get_setting("company_name"))
        with database.connect() as connection:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        self.assertEqual(len(MIGRATIONS), version)

    def test_version_five_database_upgrades_past_six(self) -> None:
        database = Database(self.root / "legacy.sqlite3")
        with database.connect() as connection:
            for version, script in enumerate(MIGRATIONS[:5], start=1):
                connection.executescript(script)
                connection.execute(f"PRAGMA user_version = {version}")

        database.initialize()

        with database.connect() as connection:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            tables = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
        self.assertEqual(len(MIGRATIONS), version)
        self.assertIn("ocr_lab_documents", tables)
        self.assertIn("ocr_lab_settings", tables)


class InvoiceImageOcrMigrationTest(unittest.TestCase):
    """Migration 7 lưu payload OCR gốc theo từng ảnh của hồ sơ."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.database = Database(self.root / "ocr-payload.sqlite3")
        self.database.initialize()
        self.repository = InvoiceRepository(self.database)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_fresh_database_migrates_to_version_seven_with_payload_table(self) -> None:
        with self.database.connect() as connection:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            tables = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            columns = {
                str(row[1])
                for row in connection.execute("PRAGMA table_info(invoice_image_ocr)")
            }

        self.assertEqual(7, version)
        self.assertEqual(len(MIGRATIONS), version)
        self.assertIn("invoice_image_ocr", tables)
        self.assertEqual(
            {"image_id", "original_ocr_json", "raw_response", "updated_at"},
            columns,
        )

    def test_save_and_get_image_ocr_payload_round_trip(self) -> None:
        invoice = self.repository.create()
        image = self.repository.add_image(invoice.id, "hoa-don.png", "images/hoa-don.png")

        saved = self.repository.save_image_ocr_payload(
            image.id,
            original_json='{"status": "success"}',
            raw_response="phản hồi thô",
        )
        loaded = self.repository.get_image_ocr_payload(image.id)

        self.assertIsNotNone(loaded)
        self.assertEqual(image.id, loaded.image_id)  # type: ignore[union-attr]
        self.assertEqual('{"status": "success"}', loaded.original_ocr_json)  # type: ignore[union-attr]
        self.assertEqual("phản hồi thô", loaded.raw_response)  # type: ignore[union-attr]
        self.assertEqual(saved.updated_at, loaded.updated_at)  # type: ignore[union-attr]

        self.repository.save_image_ocr_payload(image.id, original_json='{"status": "review"}')
        reloaded = self.repository.get_image_ocr_payload(image.id)

        self.assertIsNotNone(reloaded)
        self.assertEqual('{"status": "review"}', reloaded.original_ocr_json)  # type: ignore[union-attr]
        self.assertEqual("", reloaded.raw_response)  # type: ignore[union-attr]

    def test_deleting_invoice_cascades_to_image_ocr_payload(self) -> None:
        invoice = self.repository.create()
        image = self.repository.add_image(invoice.id, "hoa-don.png", "images/hoa-don.png")
        self.repository.save_image_ocr_payload(image.id, original_json="{}")

        self.assertTrue(self.repository.delete(invoice.id))

        self.assertIsNone(self.repository.get_image(image.id))
        self.assertIsNone(self.repository.get_image_ocr_payload(image.id))

    def test_version_six_database_upgrades_to_seven(self) -> None:
        legacy = Database(self.root / "legacy.sqlite3")
        with legacy.connect() as connection:
            for version, script in enumerate(MIGRATIONS[:6], start=1):
                connection.executescript(script)
                connection.execute(f"PRAGMA user_version = {version}")

        legacy.initialize()

        with legacy.connect() as connection:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            tables = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
        self.assertEqual(7, version)
        self.assertIn("invoice_image_ocr", tables)


if __name__ == "__main__":
    unittest.main()
