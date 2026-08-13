from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.database.connection import Database
from app.database.migrations import MIGRATIONS
from app.database.repositories import InvoiceRepository
from app.domain.invoice import InvoiceItem
from app.ocr.models import OcrTableResult, OcrTableRow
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
        updated = invoice.with_updates(
            document_number="HD-001",
            seller="Công ty A",
            use_image_notes=1,
        )
        saved = self.repository.save(updated)

        loaded = self.repository.get(invoice.id)
        self.assertIsNotNone(loaded)
        self.assertEqual("HD-001", loaded.document_number)
        self.assertEqual("Công ty A", loaded.seller)
        self.assertEqual(1, loaded.use_image_notes)
        self.assertEqual(saved.updated_at, loaded.updated_at)

    def test_unnamed_invoices_receive_numbered_default_names(self) -> None:
        first = self.repository.create()
        second = self.repository.create()

        self.assertEqual("Hồ sơ chưa có tên (1)", first.document_number)
        self.assertEqual("Hồ sơ chưa có tên (2)", second.document_number)

    def test_legacy_blank_name_is_backfilled_and_can_be_renamed(self) -> None:
        invoice = self.repository.create()
        with self.repository.database.connect() as connection:
            connection.execute(
                "UPDATE invoices SET document_number = '' WHERE id = ?",
                (invoice.id,),
            )

        self.assertEqual(1, self.repository.ensure_default_invoice_names())
        backfilled = self.repository.get(invoice.id)
        assert backfilled is not None
        self.assertEqual("Hồ sơ chưa có tên (1)", backfilled.document_number)

        renamed = self.repository.rename_invoice(invoice.id, "Phiếu xuất tháng 7")
        self.assertEqual("Phiếu xuất tháng 7", renamed.document_number)
        self.assertEqual(
            "Phiếu xuất tháng 7", self.repository.get(invoice.id).document_number  # type: ignore[union-attr]
        )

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
                image_id="",
                line_number=1,
                description="Bu lông M8",
                product_code="BL-M8",
                unit="cái",
                requested_quantity="10",
                actual_quantity="8",
                unit_price="2500",
                amount="20000",
                ocr_source_text="BU LONGG M8",
                price_overridden=1,
            )
        ]

        self.repository.replace_items(invoice.id, items)
        loaded = self.repository.list_items(invoice.id)

        self.assertEqual(1, len(loaded))
        self.assertEqual("Bu lông M8", loaded[0].description)
        self.assertEqual("8", loaded[0].actual_quantity)
        self.assertEqual("20000", loaded[0].amount)
        self.assertEqual("BU LONGG M8", loaded[0].ocr_source_text)
        self.assertEqual(1, loaded[0].price_overridden)

    def test_empty_image_id_filters_only_legacy_rows(self) -> None:
        invoice = self.repository.create()
        image = self.repository.add_image(
            invoice.id, "phieu.png", "images/phieu.png"
        )
        self.repository.replace_items(
            invoice.id,
            [
                InvoiceItem(
                    id="item-on-image",
                    invoice_id=invoice.id,
                    image_id=image.id,
                    line_number=1,
                    description="Dòng của ảnh",
                )
            ],
            image_id=image.id,
        )

        self.assertEqual([], self.repository.list_items(invoice.id, image_id=""))
        self.assertEqual(
            ["item-on-image"],
            [item.id for item in self.repository.list_items(invoice.id)],
        )

    def test_legacy_items_move_to_first_image_without_reinserting_ids(self) -> None:
        invoice = self.repository.create()
        image = self.repository.add_image(
            invoice.id, "phieu.png", "images/phieu.png"
        )
        self.repository.replace_items(
            invoice.id,
            [
                InvoiceItem(
                    id="legacy-item",
                    invoice_id=invoice.id,
                    image_id="",
                    line_number=1,
                    description="Dòng cũ",
                )
            ],
        )

        moved = self.repository.move_legacy_items_to_image(invoice.id, image.id)

        self.assertEqual(1, moved)
        self.assertEqual([], self.repository.list_items(invoice.id, image_id=""))
        items = self.repository.list_items(invoice.id, image_id=image.id)
        self.assertEqual(["legacy-item"], [item.id for item in items])

    def test_confirm_image_items_persists_rows_and_status_together(self) -> None:
        invoice = self.repository.create()
        image = self.repository.add_image(invoice.id, "hoa-don.png", "images/hoa-don.png")
        self.repository.update_image_ocr_status(image.id, "review", confidence=0.82)
        item = InvoiceItem(
            id="confirmed-row",
            invoice_id=invoice.id,
            image_id=image.id,
            line_number=1,
            description="Giấy A4",
        )

        saved, confirmed = self.repository.confirm_image_items(
            invoice.id,
            image.id,
            [item],
            confidence=0.82,
            message="Đã kiểm tra",
        )

        self.assertEqual(["confirmed-row"], [value.id for value in saved])
        self.assertEqual("confirmed", confirmed.ocr_status)
        self.assertEqual(
            ["Giấy A4"],
            [
                value.description
                for value in self.repository.list_items(
                    invoice.id, image_id=image.id
                )
            ],
        )

    def test_confirm_image_items_rolls_back_rows_and_status_on_failure(self) -> None:
        invoice = self.repository.create()
        image = self.repository.add_image(invoice.id, "hoa-don.png", "images/hoa-don.png")
        self.repository.update_image_ocr_status(image.id, "review")
        old_item = InvoiceItem(
            id="old-row",
            invoice_id=invoice.id,
            image_id=image.id,
            line_number=1,
            description="Dữ liệu cũ",
        )
        self.repository.replace_items(invoice.id, [old_item], image_id=image.id)
        duplicate_rows = [
            InvoiceItem(
                id="duplicate-row",
                invoice_id=invoice.id,
                image_id=image.id,
                line_number=index,
                description=f"Dòng {index}",
            )
            for index in (1, 2)
        ]

        with self.assertRaises(Exception):
            self.repository.confirm_image_items(
                invoice.id, image.id, duplicate_rows
            )

        stored = self.repository.get_image(image.id)
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertEqual("review", stored.ocr_status)
        self.assertEqual(
            ["old-row"],
            [
                value.id
                for value in self.repository.list_items(
                    invoice.id, image_id=image.id
                )
            ],
        )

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

    def test_image_metadata_and_manual_order_are_persisted(self) -> None:
        invoice = self.repository.create()
        first = self.repository.add_image(invoice.id, "phieu-10.png", "images/10.png")
        second = self.repository.add_image(invoice.id, "phieu-2.png", "images/2.png")

        updated = self.repository.update_image_metadata(
            second.id,
            document_date="28.7.2026",
            note_text="Giao kho A",
        )
        self.repository.save_image_order(invoice.id, [second.id, first.id])

        self.assertIsNotNone(updated)
        images = self.repository.list_images(invoice.id)
        self.assertEqual([second.id, first.id], [image.id for image in images])
        self.assertEqual("28.7.2026", images[0].document_date)
        self.assertEqual("Giao kho A", images[0].note_text)

    def test_duplicate_image_name_check_is_case_insensitive_per_profile(self) -> None:
        first_invoice = self.repository.create()
        second_invoice = self.repository.create()
        self.repository.add_image(
            first_invoice.id, "Phieu-Xuat.PNG", "images/first.png"
        )

        self.assertTrue(
            self.repository.image_name_exists(first_invoice.id, "phieu-xuat.png")
        )
        self.assertFalse(
            self.repository.image_name_exists(second_invoice.id, "phieu-xuat.png")
        )


class LegacyOcrLabMigrationTest(unittest.TestCase):
    """Bảng Lab cũ còn đọc được nhưng không còn được production sử dụng."""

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

    def test_fresh_database_migrates_to_latest_with_versioned_payload(self) -> None:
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

        self.assertEqual(len(MIGRATIONS), version)
        self.assertIn("invoice_image_ocr", tables)
        self.assertEqual(
            {
                "image_id",
                "original_ocr_json",
                "raw_response",
                "updated_at",
                "source_edit_version",
                "source_ocr_input_fingerprint",
            },
            columns,
        )

    def test_save_and_get_image_ocr_payload_round_trip(self) -> None:
        invoice = self.repository.create()
        image = self.repository.add_image(invoice.id, "hoa-don.png", "images/hoa-don.png")

        saved = self.repository.save_image_ocr_payload(
            image.id,
            original_json='{"status": "success"}',
            raw_response="phản hồi thô",
            source_edit_version=3,
            source_ocr_input_fingerprint="fingerprint-3",
        )
        loaded = self.repository.get_image_ocr_payload(image.id)

        self.assertIsNotNone(loaded)
        self.assertEqual(image.id, loaded.image_id)  # type: ignore[union-attr]
        self.assertEqual('{"status": "success"}', loaded.original_ocr_json)  # type: ignore[union-attr]
        self.assertEqual("phản hồi thô", loaded.raw_response)  # type: ignore[union-attr]
        self.assertEqual(saved.updated_at, loaded.updated_at)  # type: ignore[union-attr]
        self.assertEqual(3, loaded.source_edit_version)  # type: ignore[union-attr]
        self.assertEqual("fingerprint-3", loaded.source_ocr_input_fingerprint)  # type: ignore[union-attr]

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

    def test_version_six_database_upgrades_to_latest(self) -> None:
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
        self.assertEqual(len(MIGRATIONS), version)
        self.assertIn("invoice_image_ocr", tables)

    def test_version_seven_backfills_only_payload_matching_current_image(self) -> None:
        legacy = Database(self.root / "version-seven.sqlite3")
        with legacy.connect() as connection:
            for version, script in enumerate(MIGRATIONS[:7], start=1):
                connection.executescript(script)
                connection.execute(f"PRAGMA user_version = {version}")
            connection.execute(
                "INSERT INTO invoices(id, created_at, updated_at) VALUES (?, ?, ?)",
                ("invoice", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
            )
            connection.executemany(
                """
                INSERT INTO invoice_images(
                    id, invoice_id, original_name, relative_path, display_order,
                    created_at, edit_version, updated_at
                ) VALUES (?, 'invoice', ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        "current",
                        "current.png",
                        "images/current.png",
                        0,
                        "2026-01-01T00:00:00+00:00",
                        3,
                        "2026-02-01T00:00:00+00:00",
                    ),
                    (
                        "stale",
                        "stale.png",
                        "images/stale.png",
                        1,
                        "2026-01-01T00:00:00+00:00",
                        4,
                        "2026-04-01T00:00:00+00:00",
                    ),
                ],
            )
            connection.executemany(
                """
                INSERT INTO invoice_image_ocr(
                    image_id, original_ocr_json, raw_response, updated_at
                ) VALUES (?, '{}', '', ?)
                """,
                [
                    ("current", "2026-03-01T00:00:00+00:00"),
                    ("stale", "2026-03-01T00:00:00+00:00"),
                ],
            )

        legacy.initialize()

        with legacy.connect() as connection:
            rows = {
                str(row["image_id"]): row["source_edit_version"]
                for row in connection.execute(
                    "SELECT image_id, source_edit_version FROM invoice_image_ocr"
                )
            }
        self.assertEqual(3, rows["current"])
        self.assertIsNone(rows["stale"])

    def test_editing_image_invalidates_saved_ocr_payload(self) -> None:
        invoice = self.repository.create()
        image = self.repository.add_image(
            invoice.id, "hoa-don.png", "images/hoa-don.png"
        )
        self.repository.save_image_ocr_payload(
            image.id,
            original_json='{"status": "success"}',
            source_edit_version=image.edit_version,
        )
        self.repository.update_image_ocr_status(image.id, "confirmed", confidence=0.9)

        updated = self.repository.update_image_edit(
            image.id,
            processed_relative_path="images/processed-v1.jpg",
            rotation=90,
            crop_points="",
            preset="document",
        )

        self.assertIsNotNone(updated)
        self.assertEqual(image.edit_version + 1, updated.edit_version)  # type: ignore[union-attr]
        self.assertEqual("pending", updated.ocr_status)  # type: ignore[union-attr]
        self.assertIsNone(self.repository.get_image_ocr_payload(image.id))


if __name__ == "__main__":
    unittest.main()
