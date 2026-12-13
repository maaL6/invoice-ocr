from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from app.database.connection import Database
from app.database.repositories import InvoiceRepository
from app.services.image_service import ImageService
from app.ui.invoice_table import INVOICE_COLUMNS
from app.ui.main_window import NARROW_WINDOW_WIDTH, MainWindow
from app.ui.ui_settings import LAYOUT_COMPACT, LAYOUT_FULL, UiSettingsStore


class SmallScreenTableTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        database = Database(root / "test.sqlite3")
        database.initialize()
        repository = InvoiceRepository(database)
        self.window = MainWindow(repository, ImageService(root / "data", repository), data_dir=root)
        self.window._create_invoice()
        self.window.showNormal()

    def tearDown(self) -> None:
        self.window.dirty = False
        self.window.close()
        self.window.deleteLater()
        self.temp_dir.cleanup()

    def _resize(self, width: int, height: int) -> None:
        self.window.resize(width, height)
        end = time.monotonic() + 0.4
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.01)

    def _widths(self) -> list[int]:
        table = self.window.editor.table
        return [table.columnWidth(index) for index in range(len(INVOICE_COLUMNS))]

    def test_columns_shrink_to_fit_small_window_without_horizontal_scroll(self) -> None:
        self._resize(1024, 600)
        table = self.window.editor.table
        self.assertFalse(table.horizontalScrollBar().isVisible())
        self.assertLessEqual(sum(self._widths()), table.viewport().width())
        for column, width in zip(INVOICE_COLUMNS, self._widths()):
            self.assertGreaterEqual(width, column.min_width)

    def test_compact_titles_only_on_narrow_table(self) -> None:
        self._resize(1024, 600)
        model = self.window.editor.model
        self.assertEqual("ĐVT", model.headerData(3, Qt.Orientation.Horizontal))
        self._resize(1600, 900)
        self.assertEqual(INVOICE_COLUMNS[3].title, model.headerData(3, Qt.Orientation.Horizontal))
        self.assertEqual([column.width for column in INVOICE_COLUMNS][1], self._widths()[1])

    def test_table_header_row_is_shortened_when_the_panel_is_narrow(self) -> None:
        self._resize(1024, 600)
        self.assertEqual("Phiếu xuất kho", self.window.editor.title.text())
        self._resize(1600, 900)
        self.assertEqual("Bảng phiếu xuất kho", self.window.editor.title.text())

    def test_sidebar_is_narrower_on_small_windows(self) -> None:
        self._resize(1600, 900)
        wide = self.window.sidebar.width()
        self._resize(NARROW_WINDOW_WIDTH - 100, 600)
        self.assertLess(self.window.sidebar.width(), wide)
        self.assertLessEqual(self.window.sidebar.width(), 260)


    def test_forced_compact_mode_shrinks_even_on_a_big_window(self) -> None:
        self._resize(1600, 900)
        self.window._set_layout_mode(LAYOUT_COMPACT)
        self._resize(1600, 900)
        widths = self._widths()
        self.assertEqual("ĐVT", self.window.editor.model.headerData(3, Qt.Orientation.Horizontal))
        self.assertEqual("Phiếu xuất kho", self.window.editor.title.text())
        self.assertEqual(INVOICE_COLUMNS[2].min_width, widths[2])
        self.assertLessEqual(self.window.sidebar.width(), 260)
        self.assertFalse(self.window.editor.table.horizontalScrollBar().isVisible())

    def test_forced_full_mode_keeps_default_layout_on_a_small_window(self) -> None:
        self.window._set_layout_mode(LAYOUT_FULL)
        self._resize(1024, 600)
        self.assertEqual(
            [column.width for column in INVOICE_COLUMNS][:7], self._widths()[:7]
        )
        self.assertEqual("Bảng phiếu xuất kho", self.window.editor.title.text())
        self.assertGreaterEqual(self.window.sidebar.width(), 250)

    def test_layout_mode_is_saved_and_restored(self) -> None:
        self.window._set_layout_mode(LAYOUT_COMPACT)
        store = UiSettingsStore(self.window.data_dir / "ui_settings.json")
        self.assertEqual(LAYOUT_COMPACT, store.load_layout_mode())
        self.window.dirty = False
        self.window.close()
        reopened = MainWindow(
            self.window.repository,
            self.window.image_service,
            data_dir=self.window.data_dir,
        )
        self.addCleanup(reopened.deleteLater)
        self.assertEqual(LAYOUT_COMPACT, reopened._layout_mode)
        reopened.dirty = False
        reopened.close()

    def test_unknown_or_broken_settings_fall_back_to_auto(self) -> None:
        path = Path(self.temp_dir.name) / "broken_ui.json"
        store = UiSettingsStore(path)
        self.assertEqual("auto", store.load_layout_mode())
        path.write_text("{not json", encoding="utf-8")
        self.assertEqual("auto", store.load_layout_mode())
        path.write_text('{"layout_mode": "tiny"}', encoding="utf-8")
        self.assertEqual("auto", store.load_layout_mode())

    def test_settings_dialog_offers_the_three_layout_modes(self) -> None:
        from app.ocr.api_client import OcrApiClient
        from app.ui.ocr_config_dialog import OcrConfigDialog

        dialog = OcrConfigDialog(OcrApiClient(), layout_mode=LAYOUT_COMPACT)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(3, dialog.layout_mode_combo.count())
        self.assertEqual(LAYOUT_COMPACT, dialog.layout_mode())


if __name__ == "__main__":
    unittest.main()
