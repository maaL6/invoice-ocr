from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QWidget  # noqa: E402

from app.database.connection import Database  # noqa: E402
from app.database.product_repository import ProductRepository  # noqa: E402
from app.domain.product import ProductImportPreview, ProductImportRow  # noqa: E402
from app.ui.export_selection_dialog import ExportSelectionDialog  # noqa: E402
from app.ocr.api_client import OcrApiClient  # noqa: E402
from app.ui.history_dialog import HistoryDialog  # noqa: E402
from app.ui.ocr_config_dialog import OcrConfigDialog  # noqa: E402
from app.ui.product_catalog import (  # noqa: E402
    ProductCatalogDialog,
    ProductImportPreviewDialog,
)
from app.ui.screen_fit import fit_to_screen  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _available() -> QRect:
    screen = QApplication.primaryScreen()
    assert screen is not None
    return screen.availableGeometry()


def _preview(warnings: int = 0, rows: int = 60) -> ProductImportPreview:
    return ProductImportPreview(
        source_path="/tmp/bao-gia.xlsx",
        sheet_name="Sheet1",
        rows=tuple(
            ProductImportRow(source_row=index + 2, name=f"Sản phẩm {index}")
            for index in range(rows)
        ),
        header_rows=(1,),
        skipped_rows=tuple((index, "trống") for index in range(30, 45)),
        warnings=tuple(f"Cảnh báo cấu trúc số {index} " * 4 for index in range(warnings)),
    )


def _assert_button_visible(test: unittest.TestCase, dialog: QWidget, button: QWidget) -> None:
    dialog.show()
    _APP.processEvents()
    avail = _available()
    top_left = button.mapToGlobal(QPoint(0, 0))
    rect = QRect(top_left, button.size())
    test.assertTrue(
        avail.contains(rect),
        f"nút {rect} nằm ngoài vùng làm việc {avail} của màn hình",
    )
    dialog.close()


class FitToScreenTests(unittest.TestCase):
    def test_clamps_to_available_screen_and_keeps_small_sizes(self) -> None:
        avail = _available()
        widget = QWidget()
        fit_to_screen(widget, 5000, 5000)
        self.assertLessEqual(widget.width(), avail.width())
        self.assertLessEqual(widget.height(), avail.height())
        fit_to_screen(widget, 300, 200)
        self.assertEqual((300, 200), (widget.width(), widget.height()))


class SmallScreenDialogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        database = Database(Path(self.temp_dir.name) / "test.sqlite3")
        database.initialize()
        self.repository = ProductRepository(database, allow_unscoped=True)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_import_preview_confirm_button_stays_on_screen(self) -> None:
        for warnings in (0, 12):
            with self.subTest(warnings=warnings):
                dialog = ProductImportPreviewDialog(_preview(warnings=warnings))
                ok = dialog.findChild(QDialogButtonBox).button(
                    QDialogButtonBox.StandardButton.Ok
                )
                _assert_button_visible(self, dialog, ok)

    def test_catalog_dialog_close_button_stays_on_screen(self) -> None:
        dialog = ProductCatalogDialog(self.repository, select_mode=True)
        buttons = dialog.findChild(QDialogButtonBox)
        _assert_button_visible(
            self, dialog, buttons.button(QDialogButtonBox.StandardButton.Close)
        )


class OcrConfigDialogSmallScreenTests(unittest.TestCase):
    def test_save_button_stays_reachable_when_the_dialog_is_short(self) -> None:
        dialog = OcrConfigDialog(OcrApiClient())
        # Laptop 1366×768 bật scale 150% chỉ còn ~470px chiều cao dùng được: hộp
        # thoại phải thu nhỏ được tới đó (phần form cuộn), không ép tối thiểu cao hơn.
        self.assertLessEqual(dialog.minimumSizeHint().height(), 420)
        dialog.resize(500, 400)
        dialog.show()
        _APP.processEvents()
        save = dialog.button_box.button(QDialogButtonBox.StandardButton.Save)
        top_left = save.mapTo(dialog, QPoint(0, 0))
        rect = QRect(top_left, save.size())
        self.assertTrue(
            dialog.rect().contains(rect),
            f"nút Lưu {rect} nằm ngoài hộp thoại {dialog.rect()}",
        )
        dialog.close()


class MainWindowSmallScreenTests(unittest.TestCase):
    def test_main_window_fits_small_screen(self) -> None:
        from app.main import create_main_window

        previous = os.environ.get("INVOICE_APP_DATA_DIR")
        with tempfile.TemporaryDirectory() as data_dir:
            os.environ["INVOICE_APP_DATA_DIR"] = data_dir
            try:
                window = create_main_window()
            finally:
                if previous is None:
                    os.environ.pop("INVOICE_APP_DATA_DIR", None)
                else:
                    os.environ["INVOICE_APP_DATA_DIR"] = previous
            avail = _available()
            self.assertEqual((0, 0), (window.minimumWidth(), window.minimumHeight()))
            self.assertLessEqual(window.width(), avail.width())
            self.assertLessEqual(window.height(), avail.height())
            window.close()


if __name__ == "__main__":
    unittest.main()
