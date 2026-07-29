from __future__ import annotations

import ast
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QToolBar, QWidget  # noqa: E402

from app.database.connection import Database  # noqa: E402
from app.database.repositories import InvoiceRepository  # noqa: E402
from app.services.image_service import ImageService  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402


class OcrArchitectureBoundaryTest(unittest.TestCase):
    def test_production_runtime_does_not_import_ocr_lab(self) -> None:
        app_root = Path(__file__).parents[1]
        offenders: list[str] = []
        for folder in ("database", "domain", "ocr", "services", "ui"):
            for path in (app_root / folder).rglob("*.py"):
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                for node in ast.walk(tree):
                    module = ""
                    if isinstance(node, ast.ImportFrom):
                        module = node.module or ""
                    elif isinstance(node, ast.Import):
                        module = ",".join(alias.name for alias in node.names)
                    if "app.ocr_lab" in module:
                        offenders.append(str(path.relative_to(app_root)))
        self.assertEqual([], offenders)


class MainWindowOcrMenuTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_main_app_has_compact_toolbar_and_export_only_batch_action(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = Database(root / "invoice.sqlite3")
            database.initialize()
            repository = InvoiceRepository(database)
            window = MainWindow(
                repository,
                ImageService(root / "data", repository),
                data_dir=root,
            )
            self.addCleanup(window.deleteLater)

            toolbar = window.findChild(QToolBar, "mainToolbar")
            self.assertIsNotNone(toolbar)
            toolbar_titles = [
                action.text().replace("&", "")
                for action in toolbar.actions()
                if action.text()
            ]
            action_titles = [
                action.text().replace("&", "")
                for action in window.findChildren(type(window.ocr_config_action))
            ]
            self.assertIsNone(window.menuWidget())
            self.assertEqual(
                [
                    "Tạo hồ sơ",
                    "Mở hồ sơ",
                    "Lưu",
                    "Xuất Excel hàng loạt…",
                    "Ẩn thanh bên",
                    "Xóa hồ sơ",
                    "Danh mục sản phẩm",
                    "Cài đặt",
                ],
                toolbar_titles,
            )
            self.assertIn("Cài đặt", action_titles)
            self.assertIsNotNone(window.findChild(QWidget, "mainToolbarSpacer"))
            self.assertTrue(hasattr(window, "batch_ocr_action"))
            self.assertIs(window.batch_ocr_action, window.export_action)
            self.assertIn("Xuất Excel hàng loạt…", action_titles)
            self.assertFalse(hasattr(window, "_open_batch_ocr"))
            self.assertFalse(hasattr(window, "_batch_window"))


if __name__ == "__main__":
    unittest.main()
