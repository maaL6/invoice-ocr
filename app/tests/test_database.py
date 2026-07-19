from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.database.connection import Database
from app.database.migrations import MIGRATIONS
from app.database.repositories import InvoiceRepository
from app.domain.invoice import InvoiceItem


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


if __name__ == "__main__":
    unittest.main()
