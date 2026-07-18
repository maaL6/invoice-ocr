from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.database.connection import Database  # noqa: E402
from app.database.repositories import InvoiceRepository  # noqa: E402
from app.services.image_service import ImageService  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402


class MainWindowWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        database = Database(root / "test.sqlite3")
        database.initialize()
        repository = InvoiceRepository(database)
        service = ImageService(root / "data", repository)
        self.window = MainWindow(repository, service)
        self.source_image = root / "hoa-don.png"
        image = QImage(64, 48, QImage.Format.Format_RGB32)
        image.fill(0xFF4C86C6)
        self.assertTrue(image.save(str(self.source_image)))

    def tearDown(self) -> None:
        self.window.dirty = False
        self.window.close()
        self.window.deleteLater()
        self.temp_dir.cleanup()

    def test_adding_image_does_not_discard_unsaved_form_values(self) -> None:
        self.window._create_invoice()
        model = self.window.editor.model
        description = model.index(0, model.column_for_key("description"))
        actual_quantity = model.index(0, model.column_for_key("actual_quantity"))
        unit_price = model.index(0, model.column_for_key("unit_price"))
        model.setData(description, "Bu lông M8")
        model.setData(actual_quantity, "8")
        model.setData(unit_price, "2500")

        self.window._import_images([self.source_image])

        self.assertEqual("Bu lông M8", model.data(description))
        amount = model.index(0, model.column_for_key("amount"))
        self.assertEqual("20000", model.data(amount))
        self.assertTrue(self.window.dirty)
        self.assertEqual(1, self.window.image_list.count())

    def test_tab_moves_to_next_editable_cell(self) -> None:
        self.window._create_invoice()
        self.window.show()
        self.app.processEvents()
        model = self.window.editor.model
        table = self.window.editor.table
        first = model.index(0, model.column_for_key("description"))
        table.setCurrentIndex(first)
        table.edit(first)
        self.app.processEvents()

        QTest.keyClick(self.app.focusWidget(), Qt.Key.Key_Tab)
        self.app.processEvents()

        self.assertEqual(model.column_for_key("product_code"), table.currentIndex().column())

        last = model.index(0, model.column_for_key("amount"))
        table.setCurrentIndex(last)
        table.edit(last)
        self.app.processEvents()
        QTest.keyClick(self.app.focusWidget(), Qt.Key.Key_Tab)
        self.app.processEvents()

        self.assertEqual(1, table.currentIndex().row())
        self.assertEqual(model.column_for_key("description"), table.currentIndex().column())

    def test_structured_ocr_rows_follow_stable_column_schema(self) -> None:
        self.window._create_invoice()
        self.window.editor.apply_ocr_rows(
            [
                {
                    "description": "Dòng do OCR trả về",
                    "product_code": "OCR-01",
                    "unit": "cái",
                    "actual_quantity": "3",
                    "unit_price": "12000",
                }
            ]
        )
        model = self.window.editor.model

        self.assertEqual(
            "Dòng do OCR trả về",
            model.data(model.index(0, model.column_for_key("description"))),
        )
        self.assertEqual(
            "OCR-01", model.data(model.index(0, model.column_for_key("product_code")))
        )

    def test_save_and_reopen_table_rows(self) -> None:
        self.window._create_invoice()
        invoice_id = self.window.current_invoice.id
        model = self.window.editor.model
        description = model.index(0, model.column_for_key("description"))
        model.setData(description, "Vật tư từ bảng")

        self.assertTrue(self.window._save_current())
        self.window._load_invoice(invoice_id)

        reloaded = self.window.editor.model.index(
            0, self.window.editor.model.column_for_key("description")
        )
        self.assertEqual("Vật tư từ bảng", self.window.editor.model.data(reloaded))


if __name__ == "__main__":
    unittest.main()
