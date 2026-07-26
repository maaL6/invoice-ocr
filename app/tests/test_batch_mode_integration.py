from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from app.database.connection import Database  # noqa: E402
from app.database.repositories import InvoiceRepository  # noqa: E402
from app.ocr_lab.profile_store import migrate_legacy_api_profiles  # noqa: E402
from app.services.image_service import ImageService  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402


class MigrateLegacyApiProfilesTest(unittest.TestCase):
    """Helper copy một lần api_profiles.json từ thư mục OcrApiLab cũ."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.data_dir = root / "InternalTools" / "InvoiceManager"
        self.data_dir.mkdir(parents=True)
        self.legacy_path = root / "InternalTools" / "OcrApiLab" / "api_profiles.json"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_copies_legacy_file_to_main_data_dir(self) -> None:
        self.legacy_path.parent.mkdir(parents=True)
        self.legacy_path.write_text('[{"id": "cu", "name": "Cấu hình cũ"}]', encoding="utf-8")

        target = migrate_legacy_api_profiles(self.data_dir)

        self.assertEqual(self.data_dir / "api_profiles.json", target)
        self.assertTrue(target.is_file())
        self.assertEqual('[{"id": "cu", "name": "Cấu hình cũ"}]', target.read_text(encoding="utf-8"))
        # File cũ vẫn còn nguyên (chỉ sao chép, không di chuyển).
        self.assertTrue(self.legacy_path.is_file())

    def test_without_legacy_file_nothing_is_created(self) -> None:
        target = migrate_legacy_api_profiles(self.data_dir)

        self.assertEqual(self.data_dir / "api_profiles.json", target)
        self.assertFalse(target.exists())

    def test_existing_target_is_never_overwritten(self) -> None:
        self.legacy_path.parent.mkdir(parents=True)
        self.legacy_path.write_text('[{"id": "cu"}]', encoding="utf-8")
        target = self.data_dir / "api_profiles.json"
        target.write_text('[{"id": "moi"}]', encoding="utf-8")

        result = migrate_legacy_api_profiles(self.data_dir)

        self.assertEqual(target, result)
        self.assertEqual('[{"id": "moi"}]', result.read_text(encoding="utf-8"))


class BatchModeIntegrationTest(unittest.TestCase):
    """Cửa sổ Xử lý lô OCR mở từ app chính và dùng chung Database."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.data_dir = root / "InternalTools" / "InvoiceManager"
        self.data_dir.mkdir(parents=True)
        self.database = Database(self.data_dir / "invoice_manager.sqlite3")
        self.database.initialize()
        self.repository = InvoiceRepository(self.database)
        service = ImageService(self.data_dir, self.repository)
        self.window = MainWindow(self.repository, service, data_dir=self.data_dir)

    def tearDown(self) -> None:
        self._wait_for_background()
        self.window.dirty = False
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp_dir.cleanup()

    def _wait_for_background(self) -> None:
        windows = [self.window]
        if self.window._batch_window is not None:
            windows.append(self.window._batch_window)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.app.processEvents()
            if not any(window._background_tasks for window in windows):
                return
            time.sleep(0.01)
        self.fail("Tác vụ nền không hoàn tất trong thời gian kiểm thử.")

    def test_action_opens_window_sharing_the_main_database(self) -> None:
        self.assertIsNone(self.window._batch_window)

        self.window.batch_ocr_action.trigger()
        batch = self.window._batch_window

        self.assertIsNotNone(batch)
        assert batch is not None
        self.assertTrue(batch.isVisible())
        self.assertFalse(batch.isModal())
        self.assertEqual("Xử lý lô OCR", batch.windowTitle())
        # Dùng CHUNG object Database của app chính, không mở file DB riêng.
        self.assertIs(self.repository.database, batch.session_store.database)
        self.assertIs(self.window.product_repository, batch.product_repository)
        self.assertEqual(self.data_dir / "api_profiles.json", batch.profile_store.path)

    def test_second_trigger_reuses_the_open_window(self) -> None:
        self.window.batch_ocr_action.trigger()
        first = self.window._batch_window

        self.window.batch_ocr_action.trigger()

        self.assertIs(first, self.window._batch_window)
        self.assertTrue(first.isVisible())

    def test_window_can_be_reopened_after_closing(self) -> None:
        self.window.batch_ocr_action.trigger()
        first = self.window._batch_window
        first.close()
        self.assertFalse(first.isVisible())

        self.window.batch_ocr_action.trigger()
        second = self.window._batch_window

        self.assertIsNotNone(second)
        self.assertIsNot(first, second)
        self.assertTrue(second.isVisible())
        self.assertIs(self.repository.database, second.session_store.database)

    def test_closing_main_window_closes_batch_window(self) -> None:
        self.window.show()
        self.app.processEvents()
        self.window.batch_ocr_action.trigger()
        batch = self.window._batch_window

        self.window.close()

        self.assertFalse(batch.isVisible())
        self.assertIsNone(self.window._batch_window)

    def test_cancelling_main_close_keeps_batch_window_open(self) -> None:
        self.window.show()
        self.app.processEvents()
        self.window.batch_ocr_action.trigger()
        batch = self.window._batch_window
        self.window.dirty = True

        with patch(
            "app.ui.main_window.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Cancel,
        ):
            self.window.close()

        self.assertTrue(batch.isVisible())
        self.assertIs(batch, self.window._batch_window)

    def test_opening_batch_window_migrates_legacy_api_profiles(self) -> None:
        legacy = self.data_dir.parent / "OcrApiLab" / "api_profiles.json"
        legacy.parent.mkdir(parents=True)
        legacy.write_text('[{"id": "cu", "name": "Cấu hình cũ"}]', encoding="utf-8")

        self.window.batch_ocr_action.trigger()
        batch = self.window._batch_window

        target = self.data_dir / "api_profiles.json"
        self.assertEqual(target, batch.profile_store.path)
        self.assertTrue(target.is_file())
        self.assertEqual('[{"id": "cu", "name": "Cấu hình cũ"}]', target.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
