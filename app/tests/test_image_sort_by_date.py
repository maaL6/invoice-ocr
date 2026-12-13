from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from app.database.connection import Database
from app.database.repositories import InvoiceRepository
from app.services.image_service import ImageService
from app.ui.main_window import MainWindow


class ImageSortByDateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        database = Database(root / "test.sqlite3")
        database.initialize()
        self.repository = InvoiceRepository(database)
        self.service = ImageService(root / "data", self.repository)
        self.window = MainWindow(self.repository, self.service, data_dir=root)
        picture = QImage(64, 48, QImage.Format.Format_RGB32)
        picture.fill(0xFF4C86C6)
        self.paths = []
        for name in ("a.png", "b.png", "c.png", "d.png", "e.png"):
            path = root / name
            self.assertTrue(picture.save(str(path)))
            self.paths.append(path)
        self.window._create_invoice()
        self.window._import_images(self.paths)
        self._wait_for_background()
        # a: 5.3.2026, b: không ngày, c: 20.1.2026, d: 5.3.2026, e: 31/12/2025
        dates = {
            "a.png": "5.3.2026",
            "b.png": "",
            "c.png": "20.1.2026",
            "d.png": "5.3.2026",
            "e.png": "31/12/2025",
        }
        for image in self.repository.list_images(self.window.current_invoice.id):
            self.repository.update_image_metadata(
                image.id, document_date=dates[image.original_name], note_text=""
            )
        self.window._refresh_images()

    def tearDown(self) -> None:
        self._wait_for_background()
        self.window.dirty = False
        self.window.close()
        self.window.deleteLater()
        self.temp_dir.cleanup()

    def _wait_for_background(self) -> None:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.app.processEvents()
            if not self.window._background_tasks:
                return
            time.sleep(0.01)
        self.fail("Tác vụ nền không hoàn tất trong thời gian kiểm thử.")

    def _names(self) -> list[str]:
        return [
            self.window.image_list.item(row).data(Qt.ItemDataRole.UserRole).original_name
            for row in range(self.window.image_list.count())
        ]

    def _stored_names(self) -> list[str]:
        return [
            image.original_name
            for image in self.repository.list_images(self.window.current_invoice.id)
        ]

    def test_sort_by_date_oldest_first_puts_undated_last(self) -> None:
        self.window._sort_images_by_date(descending=False)
        self.assertEqual(["e.png", "c.png", "a.png", "d.png", "b.png"], self._names())

    def test_sort_by_date_newest_first_puts_undated_last(self) -> None:
        self.window._sort_images_by_date(descending=True)
        self.assertEqual(["a.png", "d.png", "c.png", "e.png", "b.png"], self._names())

    def test_sort_by_date_order_is_saved(self) -> None:
        self.window._sort_images_by_date(descending=False)
        self.assertEqual(self._names(), self._stored_names())

    def test_menu_offers_name_and_both_date_directions(self) -> None:
        menu = self.window.sort_images_button.menu()
        self.assertIsNotNone(menu)
        self.assertEqual(
            ["Theo tên", "Theo ngày (cũ → mới)", "Theo ngày (mới → cũ)"],
            [action.text() for action in menu.actions()],
        )
        self.window.sort_by_date_desc_action.trigger()
        self.assertEqual("a.png", self._names()[0])
        self.window.sort_by_name_action.trigger()
        self.assertEqual(["a.png", "b.png", "c.png", "d.png", "e.png"], self._names())


if __name__ == "__main__":
    unittest.main()
