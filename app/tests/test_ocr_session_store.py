from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.database.connection import Database
from app.ocr_lab.models import OcrTableResult, OcrTableRow
from app.ocr_lab.session_store import OcrSessionStateUpdate, OcrSessionStore


class OcrSessionStoreTest(unittest.TestCase):
    def test_result_metadata_and_batch_flag_survive_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            image = root / "invoice.png"
            image.write_bytes(b"test")
            database = Database(root / "session.sqlite3")
            database.initialize()
            store = OcrSessionStore(database)
            store.ensure_image(image, "image-1")
            original = OcrTableResult(
                status="success",
                document_date="26.7.2026",
                rows=(OcrTableRow(1, description="Mực Epson 027"),),
            )
            corrected = OcrTableResult(
                status="success",
                document_date="26.7.2026",
                rows=(OcrTableRow(1, description="Mực Epson 024"),),
            )
            store.save_state(
                image,
                document_date="26.7.2026",
                note_text="E.Diệp T3N5T",
                original_result=original,
                corrected_result=corrected,
                raw_response="raw-response",
                added_to_batch=True,
            )

            reopened = OcrSessionStore(database).get(image)

            self.assertIsNotNone(reopened)
            self.assertEqual("Mực Epson 024", reopened.corrected_result().rows[0].description)  # type: ignore[union-attr]
            self.assertEqual("E.Diệp T3N5T", reopened.note_text)  # type: ignore[union-attr]
            self.assertEqual("26.7.2026", reopened.document_date)  # type: ignore[union-attr]
            self.assertTrue(reopened.added_to_batch)  # type: ignore[union-attr]
            self.assertEqual(1, store.batch_count())

    def test_image_order_and_export_settings_survive_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "10.png"
            second = root / "2.png"
            first.write_bytes(b"first")
            second.write_bytes(b"second")
            database = Database(root / "session.sqlite3")
            database.initialize()
            store = OcrSessionStore(database)
            store.ensure_image(first, "first")
            store.ensure_image(second, "second")
            store.save_order([second, first])
            store.set_setting("company_name", "CÔNG TY TEST")
            store.set_setting("export_date", "26.7.2026")
            store.set_setting("last_export_path", str(root / "export.xlsx"))

            reopened = OcrSessionStore(database)

            self.assertEqual(["2.png", "10.png"], [r.image_name for r in reopened.list_all()])
            self.assertEqual("CÔNG TY TEST", reopened.get_setting("company_name"))
            self.assertEqual("26.7.2026", reopened.get_setting("export_date"))
            self.assertTrue(reopened.get_setting("last_export_path").endswith("export.xlsx"))

    def test_multiple_states_are_saved_in_one_bulk_operation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "first.png"
            second = root / "second.png"
            first.write_bytes(b"first")
            second.write_bytes(b"second")
            database = Database(root / "session.sqlite3")
            database.initialize()
            store = OcrSessionStore(database)
            result = OcrTableResult(
                status="success",
                rows=(OcrTableRow(1, description="Sản phẩm"),),
            )

            store.save_states(
                (
                    OcrSessionStateUpdate(
                        image_path=path,
                        document_date="26.7.2026",
                        note_text=path.stem,
                        original_result=result,
                        corrected_result=result,
                        raw_response="raw",
                        added_to_batch=True,
                    )
                    for path in (first, second)
                )
            )

            self.assertEqual(2, store.batch_count())
            self.assertEqual(
                ["first", "second"],
                [record.note_text for record in store.list_all()],
            )


if __name__ == "__main__":
    unittest.main()
