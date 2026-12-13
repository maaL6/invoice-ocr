from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtCore import QDate  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from app.database.connection import Database  # noqa: E402
from app.database.repositories import InvoiceRepository  # noqa: E402
from app.domain.invoice import InvoiceImage  # noqa: E402
from app.domain.product import ProductImportRow  # noqa: E402
from app.ocr.api_client import ApiExchange, OcrApiError, OcrRunResult  # noqa: E402
from app.ocr.models import (  # noqa: E402
    ApiProfile,
    OcrTableResult,
    OcrTableRow,
    built_in_profiles,
)
from app.services.image_service import ImageService  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.invoice_table import RowFeedback  # noqa: E402
from app.ocr.settings import OcrRunConfig  # noqa: E402


class _FakeOcrApiClient:
    """Giả lập OcrApiClient: trạng thái đặt ở class vì MainWindow tự khởi tạo."""

    result: OcrRunResult | None = None
    error: str | None = None
    errors_by_key: dict[str, str] = {}
    errors_by_model: dict[str, str] = {}
    batch_errors_by_key: dict[str, str] = {}
    # Ảnh "hỏng" theo thứ tự xuất hiện (từ 0): API luôn trả HTTP 400 cho request chứa nó.
    bad_image_index: int | None = None
    seen_names: list[str] = []
    calls: list[dict[str, object]] = []
    gate: threading.Event | None = None
    lock = threading.Lock()
    active = 0
    max_active = 0

    @classmethod
    def _raise_if_bad_image(cls, names: list[str]) -> None:
        with cls.lock:
            for name in names:
                if name not in cls.seen_names:
                    cls.seen_names.append(name)
            index = cls.bad_image_index
            bad = index is not None and len(cls.seen_names) > index
            bad = bad and cls.seen_names[index] in names  # type: ignore[index]
        if bad:
            raise OcrApiError(
                'API trả HTTP 400: {"error":{"message":"Unable to process input image."}}'
            )

    def run(
        self,
        profile: ApiProfile,
        image_bytes: bytes,
        *,
        api_key: str = "",
        filename: str = "ocr-input.jpg",
        mime_type: str = "image/jpeg",
        prompt: str = "",
    ) -> OcrRunResult:
        cls = type(self)
        with cls.lock:
            cls.active += 1
            cls.max_active = max(cls.max_active, cls.active)
            cls.calls.append(
                {
                    "profile_id": profile.id,
                    "model": profile.model,
                    "batch": 1,
                    "api_key": api_key,
                    "filename": filename,
                    "mime_type": mime_type,
                    "prompt": prompt,
                    "size": len(image_bytes),
                }
            )
        try:
            if cls.gate is not None:
                cls.gate.wait(timeout=5)
            cls._raise_if_bad_image([filename])
            if profile.model in cls.errors_by_model:
                raise OcrApiError(cls.errors_by_model[profile.model])
            if api_key in cls.errors_by_key:
                raise OcrApiError(cls.errors_by_key[api_key])
            if cls.error:
                raise OcrApiError(cls.error)
            if cls.result is None:
                raise AssertionError("_FakeOcrApiClient chưa được gán kết quả.")
            return cls.result
        finally:
            with cls.lock:
                cls.active -= 1

    def run_batch(
        self,
        profile: ApiProfile,
        images: list[object],
        *,
        api_key: str = "",
        prompt: str = "",
    ) -> list[OcrRunResult]:
        cls = type(self)
        with cls.lock:
            cls.calls.append(
                {
                    "profile_id": profile.id,
                    "model": profile.model,
                    "batch": len(images),
                    "api_key": api_key,
                    "filename": ",".join(str(getattr(i, "filename", "")) for i in images),
                    "prompt": prompt,
                }
            )
        cls._raise_if_bad_image([str(getattr(i, "filename", "")) for i in images])
        if profile.model in cls.errors_by_model:
            raise OcrApiError(cls.errors_by_model[profile.model])
        if api_key in cls.batch_errors_by_key:
            raise OcrApiError(cls.batch_errors_by_key[api_key])
        if api_key in cls.errors_by_key:
            raise OcrApiError(cls.errors_by_key[api_key])
        if cls.result is None:
            raise AssertionError("_FakeOcrApiClient chưa được gán kết quả.")
        return [cls.result for _ in images]


class ProfileOcrFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        database = Database(root / "test.sqlite3")
        database.initialize()
        self.repository = InvoiceRepository(database)
        self.data_dir = root
        self.service = ImageService(root / "data", self.repository)
        self.window = MainWindow(self.repository, self.service, data_dir=root)
        self.source_image = root / "phieu-xuat.png"
        image = QImage(64, 48, QImage.Format.Format_RGB32)
        image.fill(0xFF4C86C6)
        self.assertTrue(image.save(str(self.source_image)))
        self.second_source_image = root / "phieu-xuat-2.png"
        self.assertTrue(image.save(str(self.second_source_image)))

        _FakeOcrApiClient.result = None
        _FakeOcrApiClient.error = None
        _FakeOcrApiClient.errors_by_key = {}
        _FakeOcrApiClient.errors_by_model = {}
        _FakeOcrApiClient.batch_errors_by_key = {}
        _FakeOcrApiClient.bad_image_index = None
        _FakeOcrApiClient.seen_names = []
        _FakeOcrApiClient.calls = []
        _FakeOcrApiClient.gate = None
        _FakeOcrApiClient.active = 0
        _FakeOcrApiClient.max_active = 0
        patcher = patch("app.ui.main_window.OcrApiClient", _FakeOcrApiClient)
        patcher.start()
        self.addCleanup(patcher.stop)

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

    def _config(self) -> OcrRunConfig:
        profile = next(
            item
            for item in built_in_profiles()
            if item.id == "preset-google-gemini"
        )
        return OcrRunConfig(profile=profile, api_key="sk-test")

    def _success_result(self) -> OcrRunResult:
        rows = (
            OcrTableRow(
                line_number=1,
                description="Giấy A4",
                product_code="GA4",
                unit="Ram",
                requested_quantity="2",
                actual_quantity="2",
                unit_price="70000",
                amount="140000",
                confidence=0.9,
            ),
            OcrTableRow(
                line_number=2,
                description="Bút bi xanh",
                unit="Cái",
                actual_quantity="10",
                unit_price="5000",
                amount="50000",
                confidence=0.7,
            ),
        )
        return OcrRunResult(
            canonical=OcrTableResult(
                status="success",
                rows=rows,
                document_date="2026-07-26",
                recipient_name="C.Phương Anh",
                recipient_department="T4N7T",
                export_reason="",
            ),
            exchange=ApiExchange(
                status_code=200,
                elapsed_ms=42,
                response_content_type="application/json",
                raw_response='{"status": "success"}',
                payload={"status": "success"},
            ),
        )

    def _prepare_invoice_with_image(self) -> InvoiceImage:
        self.window._create_invoice()
        self.window._import_images([self.source_image])
        self._wait_for_background()
        image = self.window._selected_image
        self.assertIsNotNone(image)
        assert image is not None
        return image

    def test_successful_ocr_fills_table_sets_review_and_saves_payload(self) -> None:
        image = self._prepare_invoice_with_image()
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.result = self._success_result()

        self.window._request_ocr()
        self.assertFalse(self.window.image_viewer.ocr_button.isEnabled())
        self._wait_for_background()

        model = self.window.editor.model
        self.assertEqual(
            "Giấy A4", model.data(model.index(0, model.column_for_key("description")))
        )
        self.assertEqual(
            "140000", model.data(model.index(0, model.column_for_key("amount")))
        )
        self.assertEqual(2, len(self.window.editor.invoice_items()))
        self.assertTrue(self.window.dirty)

        stored = self.repository.get_image(image.id)
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertEqual("review", stored.ocr_status)
        self.assertEqual("2026-07-26", stored.document_date)
        self.assertEqual("C.Phương Anh T4N7T", stored.note_text)
        self.assertAlmostEqual(0.8, stored.ocr_confidence or 0)
        self.assertEqual(QDate(2026, 7, 26), self.window.image_date_input.date())
        self.assertEqual("C.Phương Anh T4N7T", self.window.image_note_input.text())

        payload = self.repository.get_image_ocr_payload(image.id)
        self.assertIsNotNone(payload)
        assert payload is not None
        self.assertIn("Giấy A4", payload.original_ocr_json)
        self.assertEqual('{"status": "success"}', payload.raw_response)
        self.assertEqual(image.edit_version, payload.source_edit_version)
        self.assertEqual(stored.ocr_input_fingerprint, payload.source_ocr_input_fingerprint)

        call = _FakeOcrApiClient.calls[0]
        self.assertEqual("sk-test", call["api_key"])
        self.assertEqual("image/jpeg", call["mime_type"])
        self.assertEqual("preset-google-gemini", call["profile_id"])
        self.assertTrue(self.window.image_viewer.ocr_button.isEnabled())
        self.assertIn("Cần kiểm tra", self.window.image_viewer.ocr_status.text())
        self.assertIn("2 dòng", self.window.statusBar().currentMessage())

    def test_recognize_all_uses_multiple_keys_in_parallel_and_saves_each_image(
        self,
    ) -> None:
        self.window._create_invoice()
        sources: list[Path] = []
        for index in range(4):
            source = self.data_dir / f"phieu-{index}.png"
            image = QImage(64, 48, QImage.Format.Format_RGB32)
            image.fill(0xFF4C86C6 + index)
            self.assertTrue(image.save(str(source)))
            sources.append(source)
        self.window._import_images(sources)
        self._wait_for_background()
        profile = next(
            item
            for item in built_in_profiles()
            if item.id == "preset-google-gemini"
        )
        self.window._ocr_config = OcrRunConfig(
            profile=profile,
            api_keys=("key-a", "key-b"),
            parallelism=2,
        )
        _FakeOcrApiClient.result = self._success_result()
        gate = threading.Event()
        _FakeOcrApiClient.gate = gate

        self.window._request_all_ocr()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.app.processEvents()
            if _FakeOcrApiClient.max_active >= 2:
                break
            time.sleep(0.01)

        self.assertEqual(2, _FakeOcrApiClient.max_active)
        self.assertFalse(self.window.image_viewer.ocr_button.isEnabled())
        self.assertFalse(self.window.image_viewer.ocr_all_button.isEnabled())
        gate.set()
        self._wait_for_background()

        self.assertEqual(4, len(_FakeOcrApiClient.calls))
        self.assertEqual(
            {"key-a", "key-b"},
            {str(call["api_key"]) for call in _FakeOcrApiClient.calls},
        )
        images = self.repository.list_images(self.window.current_invoice.id)  # type: ignore[union-attr]
        for image in images:
            self.assertIsNotNone(self.repository.get_image_ocr_payload(image.id))
            self.assertEqual(
                2,
                len(self.repository.list_items(image.invoice_id, image_id=image.id)),
            )
        self.assertFalse(self.window._ocr_pending)
        self.assertTrue(self.window.image_viewer.ocr_all_button.isEnabled())
        self.assertIn("4/4 ảnh", self.window.statusBar().currentMessage())

    def test_recognize_all_limits_active_keys_and_uses_reserve_after_failure(
        self,
    ) -> None:
        self.window._create_invoice()
        sources: list[Path] = []
        for index in range(2):
            source = self.data_dir / f"reserve-{index}.png"
            image = QImage(64, 48, QImage.Format.Format_RGB32)
            image.fill(0xFF336699 + index)
            self.assertTrue(image.save(str(source)))
            sources.append(source)
        self.window._import_images(sources)
        self._wait_for_background()
        profile = next(
            item for item in built_in_profiles() if item.id == "preset-google-gemini"
        )
        self.window._ocr_config = OcrRunConfig(
            profile=profile,
            api_keys=("bad-key", "reserve-key", "unused-key"),
            parallelism=2,
            key_limit=1,
        )
        _FakeOcrApiClient.result = self._success_result()
        _FakeOcrApiClient.errors_by_key = {"bad-key": "API trả HTTP 401"}

        self.window._request_all_ocr()
        self._wait_for_background()

        self.assertEqual(
            ["bad-key", "reserve-key", "reserve-key"],
            [str(call["api_key"]) for call in _FakeOcrApiClient.calls],
        )
        config = self.window._ocr_config
        assert config is not None
        self.assertEqual(("bad-key",), config.disabled_api_keys)
        self.assertEqual(("reserve-key", "unused-key"), config.active_api_keys)
        persisted = self.window.ocr_settings_store.load()
        assert persisted is not None
        self.assertEqual(("bad-key",), persisted.disabled_api_keys)
        self.assertEqual(2, self.window._bulk_ocr_success)
        self.assertIn("key loại 1", self.window.statusBar().currentMessage())

    def test_recognize_all_never_uses_more_than_configured_key_limit(self) -> None:
        self.window._create_invoice()
        sources: list[Path] = []
        for index in range(4):
            source = self.data_dir / f"limited-{index}.png"
            image = QImage(64, 48, QImage.Format.Format_RGB32)
            image.fill(0xFF5588AA + index)
            self.assertTrue(image.save(str(source)))
            sources.append(source)
        self.window._import_images(sources)
        self._wait_for_background()
        profile = next(
            item for item in built_in_profiles() if item.id == "preset-google-gemini"
        )
        self.window._ocr_config = OcrRunConfig(
            profile=profile,
            api_keys=("key-1", "key-2", "key-3", "key-4"),
            parallelism=4,
            key_limit=2,
        )
        _FakeOcrApiClient.result = self._success_result()
        gate = threading.Event()
        _FakeOcrApiClient.gate = gate

        self.window._request_all_ocr()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.app.processEvents()
            if _FakeOcrApiClient.max_active >= 2:
                break
            time.sleep(0.01)

        self.assertEqual(2, _FakeOcrApiClient.max_active)
        self.assertEqual(
            {"key-1", "key-2"},
            {str(call["api_key"]) for call in _FakeOcrApiClient.calls},
        )
        gate.set()
        self._wait_for_background()
        self.assertEqual(
            {"key-1", "key-2"},
            {str(call["api_key"]) for call in _FakeOcrApiClient.calls},
        )

    def test_multiple_failed_keys_are_replaced_without_losing_images(self) -> None:
        self.window._create_invoice()
        sources: list[Path] = []
        for index in range(4):
            source = self.data_dir / f"multi-failure-{index}.png"
            image = QImage(64, 48, QImage.Format.Format_RGB32)
            image.fill(0xFF774499 + index)
            self.assertTrue(image.save(str(source)))
            sources.append(source)
        self.window._import_images(sources)
        self._wait_for_background()
        profile = next(
            item for item in built_in_profiles() if item.id == "preset-google-gemini"
        )
        self.window._ocr_config = OcrRunConfig(
            profile=profile,
            api_keys=("bad-1", "bad-2", "good-1", "good-2"),
            parallelism=2,
            key_limit=2,
        )
        _FakeOcrApiClient.result = self._success_result()
        _FakeOcrApiClient.errors_by_key = {
            "bad-1": "API trả HTTP 401",
            "bad-2": "Phản hồi lạ không rõ nguyên nhân",
        }

        self.window._request_all_ocr()
        self._wait_for_background()

        called_keys = [str(call["api_key"]) for call in _FakeOcrApiClient.calls]
        self.assertEqual(1, called_keys.count("bad-1"))
        self.assertEqual(1, called_keys.count("bad-2"))
        self.assertEqual(4, called_keys.count("good-1") + called_keys.count("good-2"))
        self.assertEqual(4, self.window._bulk_ocr_success)
        config = self.window._ocr_config
        assert config is not None
        # 401 là key hỏng thật nên được ghi lại; lỗi không rõ chỉ loại key trong
        # lượt chạy này, không được đánh dấu "* " vĩnh viễn.
        self.assertEqual(("bad-1",), config.disabled_api_keys)
        persisted = self.window.ocr_settings_store.load()
        assert persisted is not None
        self.assertEqual(("bad-1",), persisted.disabled_api_keys)

    def test_all_failed_keys_terminate_every_queued_image(self) -> None:
        self.window._create_invoice()
        sources: list[Path] = []
        for index in range(5):
            source = self.data_dir / f"all-failed-{index}.png"
            image = QImage(64, 48, QImage.Format.Format_RGB32)
            image.fill(0xFF995533 + index)
            self.assertTrue(image.save(str(source)))
            sources.append(source)
        self.window._import_images(sources)
        self._wait_for_background()
        profile = next(
            item for item in built_in_profiles() if item.id == "preset-google-gemini"
        )
        keys = ("bad-1", "bad-2", "bad-3")
        self.window._ocr_config = OcrRunConfig(
            profile=profile,
            api_keys=keys,
            parallelism=2,
            key_limit=2,
        )
        _FakeOcrApiClient.errors_by_key = {
            key: "API không phản hồi" for key in keys
        }

        self.window._request_all_ocr()
        self._wait_for_background()

        called_keys = [str(call["api_key"]) for call in _FakeOcrApiClient.calls]
        self.assertEqual(set(keys), set(called_keys))
        # Timeout chỉ làm key bị bỏ qua sau 2 lần lỗi liên tiếp.
        self.assertTrue(all(called_keys.count(key) <= 2 for key in keys))
        self.assertEqual(5, self.window._bulk_ocr_done)
        self.assertEqual(0, self.window._bulk_ocr_success)
        self.assertEqual(5, len(self.window._bulk_ocr_errors))
        config = self.window._ocr_config
        assert config is not None
        # Timeout là lỗi tạm thời: key bị bỏ qua trong lượt này nhưng không bị
        # đánh dấu "* " vào cấu hình.
        self.assertEqual((), config.disabled_api_keys)
        self.assertEqual(keys, config.active_api_keys)
        self.assertIn("key loại 3", self.window.statusBar().currentMessage())
        images = self.repository.list_images(self.window.current_invoice.id)  # type: ignore[union-attr]
        self.assertTrue(all(image.ocr_status == "error" for image in images))

    def test_high_demand_keeps_keys_and_tells_user_to_change_model(self) -> None:
        self.window._create_invoice()
        self.window._import_images([self.source_image])
        self._wait_for_background()
        profile = next(
            item for item in built_in_profiles() if item.id == "preset-google-gemini"
        )
        keys = ("key-1", "key-2")
        self.window._ocr_config = OcrRunConfig(
            profile=profile, api_keys=keys, parallelism=2, key_limit=2
        )
        _FakeOcrApiClient.errors_by_key = {
            key: 'API trả HTTP 503: {"error":{"message":"gemini-3.5-flash is '
            'currently experiencing high demand","code":"service_unavailable"}}'
            for key in keys
        }

        with patch("app.ui.main_window.QMessageBox.warning") as warning:
            self.window._request_all_ocr()
            self._wait_for_background()

        config = self.window._ocr_config
        assert config is not None
        self.assertEqual((), config.disabled_api_keys)
        self.assertEqual(keys, config.active_api_keys)
        persisted = self.window.ocr_settings_store.load()
        self.assertTrue(persisted is None or persisted.disabled_api_keys == ())
        warning.assert_called_once()
        text = warning.call_args.args[2]
        self.assertIn("đổi sang model khác", text)
        # Thông báo nêu đúng model đang cấu hình, không gắn cứng theo tên model.
        self.assertIn(profile.model, text)

    # ---- gộp ảnh và tự đổi model -------------------------------------------
    def _import_many(self, count: int, prefix: str = "grp") -> list[Path]:
        self.window._create_invoice()
        sources: list[Path] = []
        for index in range(count):
            source = self.data_dir / f"{prefix}-{index}.png"
            image = QImage(64, 48, QImage.Format.Format_RGB32)
            image.fill(0xFF224466 + index * 7)
            self.assertTrue(image.save(str(source)))
            sources.append(source)
        self.window._import_images(sources)
        self._wait_for_background()
        return sources

    def _import_more(self, prefix: str, count: int) -> None:
        sources: list[Path] = []
        for index in range(count):
            source = self.data_dir / f"{prefix}-{index}.png"
            image = QImage(64, 48, QImage.Format.Format_RGB32)
            image.fill(0xFF883322 + index * 11)
            self.assertTrue(image.save(str(source)))
            sources.append(source)
        self.window._import_images(sources)
        self._wait_for_background()

    def _gemini_config(self, *, keys=("k1", "k2"), fallbacks=(), batch=4, **kwargs):
        profile = replace(
            next(i for i in built_in_profiles() if i.id == "preset-google-gemini"),
            model="m-8",
        )
        return OcrRunConfig(
            profile=profile,
            api_keys=keys,
            fallback_models=fallbacks,
            batch_size=batch,
            parallelism=kwargs.get("parallelism", 1),
            key_limit=kwargs.get("key_limit", len(keys)),
        )

    def _image_states(self) -> list[tuple[str, str]]:
        invoice_id = self.window.current_invoice.id  # type: ignore[union-attr]
        return [(i.ocr_status, i.ocr_message or "") for i in self.repository.list_images(invoice_id)]

    def test_bulk_ocr_groups_images_evenly_and_sends_one_request_per_group(self) -> None:
        self._import_many(5)
        self.window._ocr_config = self._gemini_config()
        _FakeOcrApiClient.result = self._success_result()

        self.window._request_all_ocr()
        self._wait_for_background()

        # 5 ảnh, tối đa 4 ảnh/request -> chia đều 3 + 2, không phải 4 + 1.
        self.assertEqual(
            [3, 2], [int(c["batch"]) for c in _FakeOcrApiClient.calls]
        )
        self.assertEqual(5, self.window._bulk_ocr_success)
        self.assertTrue(all(status == "review" for status, _ in self._image_states()))

    def test_batch_size_one_keeps_one_request_per_image(self) -> None:
        self._import_many(3)
        self.window._ocr_config = self._gemini_config(batch=1)
        _FakeOcrApiClient.result = self._success_result()

        self.window._request_all_ocr()
        self._wait_for_background()

        self.assertEqual([1, 1, 1], [int(c["batch"]) for c in _FakeOcrApiClient.calls])

    def test_failed_group_is_retried_whole_with_another_key_not_split(self) -> None:
        self._import_many(4)
        self.window._ocr_config = self._gemini_config()
        _FakeOcrApiClient.result = self._success_result()
        # API trả thiếu ảnh: lỗi của cả nhóm, không phải lỗi của key.
        _FakeOcrApiClient.batch_errors_by_key = {
            "k1": "API trả thiếu ảnh số 3 trong nhóm 4 ảnh."
        }

        self.window._request_all_ocr()
        self._wait_for_background()

        self.assertEqual(
            [("k1", 4), ("k2", 4)],
            [(str(c["api_key"]), int(c["batch"])) for c in _FakeOcrApiClient.calls],
        )
        config = self.window._ocr_config
        assert config is not None
        self.assertEqual((), config.disabled_api_keys)
        self.assertEqual(4, self.window._bulk_ocr_success)

    def test_overloaded_model_switches_to_fallback_keeping_every_key(self) -> None:
        self._import_many(4)
        self.window._ocr_config = self._gemini_config(fallbacks=("m-7", "m-6"))
        _FakeOcrApiClient.result = self._success_result()
        _FakeOcrApiClient.errors_by_model = {
            "m-8": 'API trả HTTP 503: {"error":{"message":"high demand"}}'
        }

        self.window._request_all_ocr()
        self._wait_for_background()

        calls = [(str(c["model"]), int(c["batch"])) for c in _FakeOcrApiClient.calls]
        # Thử model chính một lần, rồi nguyên cả nhóm 4 ảnh chạy lại bằng model
        # dự phòng (key nào cũng được vì key không hỏng).
        self.assertEqual([("m-8", 4), ("m-7", 4)], calls)
        config = self.window._ocr_config
        assert config is not None
        self.assertEqual((), config.disabled_api_keys)
        self.assertEqual(4, self.window._bulk_ocr_success)
        for status, message in self._image_states():
            self.assertEqual("review", status)
            self.assertIn("model dự phòng m-7", message)

    def test_bad_image_in_a_group_is_split_so_good_images_survive(self) -> None:
        self._import_many(5)
        self.window._ocr_config = self._gemini_config(batch=3)
        _FakeOcrApiClient.result = self._success_result()
        _FakeOcrApiClient.bad_image_index = 1

        self.window._request_all_ocr()
        self._wait_for_background()

        states = [status for status, _message in self._image_states()]
        # Chỉ đúng ảnh hỏng báo lỗi; các ảnh tốt cùng nhóm vẫn nhận diện được.
        self.assertEqual(1, states.count("error"))
        self.assertEqual(4, states.count("review"))
        self.assertEqual(4, self.window._bulk_ocr_success)
        config = self.window._ocr_config
        assert config is not None
        self.assertEqual((), config.disabled_api_keys)
        self.assertEqual(0, len(self.window._bulk.disabled))
        self.assertTrue(any(int(c["batch"]) == 1 for c in _FakeOcrApiClient.calls))

    def test_bad_single_image_fails_once_without_burning_keys(self) -> None:
        self._import_many(3)
        self.window._ocr_config = self._gemini_config(batch=1, keys=("k1", "k2", "k3"))
        _FakeOcrApiClient.result = self._success_result()
        _FakeOcrApiClient.bad_image_index = 1

        self.window._request_all_ocr()
        self._wait_for_background()

        states = [status for status, _message in self._image_states()]
        self.assertEqual(1, states.count("error"))
        self.assertEqual(2, states.count("review"))
        self.assertEqual(0, len(self.window._bulk.disabled))
        # Ảnh hỏng chỉ bị gửi đúng một lần, không thử lại bằng key khác.
        bad_name = _FakeOcrApiClient.seen_names[1]
        self.assertEqual(
            1, sum(1 for c in _FakeOcrApiClient.calls if c["filename"] == bad_name)
        )

    def test_timeout_makes_model_rest_and_switches_to_fallback(self) -> None:
        self._import_many(4)
        self.window._ocr_config = self._gemini_config(fallbacks=("m-7",))
        _FakeOcrApiClient.result = self._success_result()
        _FakeOcrApiClient.errors_by_model = {"m-8": "API không phản hồi trong 360 giây."}

        self.window._request_all_ocr()
        self._wait_for_background()

        calls = [(str(c["model"]), int(c["batch"])) for c in _FakeOcrApiClient.calls]
        self.assertEqual([("m-8", 4), ("m-7", 4)], calls)
        self.assertEqual(4, self.window._bulk_ocr_success)
        self.assertEqual(0, len(self.window._bulk.disabled))

    def test_single_image_bad_request_is_not_retried_with_other_keys(self) -> None:
        self._prepare_invoice_with_image()
        self.window._ocr_config = self._gemini_config(keys=("k1", "k2", "k3"))
        _FakeOcrApiClient.bad_image_index = 0
        _FakeOcrApiClient.result = self._success_result()
        with patch.object(QMessageBox, "warning") as warning:
            self.window._request_ocr()
            self._wait_for_background()

        self.assertEqual(1, len(_FakeOcrApiClient.calls))
        self.assertEqual(1, warning.call_count)

    def test_cooling_model_is_skipped_by_the_next_run(self) -> None:
        self._import_many(2)
        self.window._ocr_config = self._gemini_config(fallbacks=("m-7",), batch=1)
        _FakeOcrApiClient.result = self._success_result()
        _FakeOcrApiClient.errors_by_model = {"m-8": "API trả HTTP 503: high demand"}
        self.window._request_all_ocr()
        self._wait_for_background()

        _FakeOcrApiClient.calls = []
        self._import_more("later", 2)
        self.window._request_all_ocr()
        self._wait_for_background()

        self.assertTrue(_FakeOcrApiClient.calls)
        self.assertEqual({"m-7"}, {str(c["model"]) for c in _FakeOcrApiClient.calls})

    def test_model_gone_404_switches_model_for_the_whole_session(self) -> None:
        self._import_many(2)
        self.window._ocr_config = self._gemini_config(fallbacks=("m-7",), batch=1)
        _FakeOcrApiClient.result = self._success_result()
        _FakeOcrApiClient.errors_by_model = {
            "m-8": 'API trả HTTP 404: {"error":{"message":"This model models/m-8 is no longer available"}}'
        }

        self.window._request_all_ocr()
        self._wait_for_background()

        router = self.window._ocr_model_router()
        self.assertEqual("m-7", router.current_model())
        self.assertEqual(2, self.window._bulk_ocr_success)
        config = self.window._ocr_config
        assert config is not None
        self.assertEqual((), config.disabled_api_keys)

    def test_rejected_key_still_marked_while_models_stay_put(self) -> None:
        self._import_many(2)
        self.window._ocr_config = self._gemini_config(fallbacks=("m-7",), batch=1)
        _FakeOcrApiClient.result = self._success_result()
        _FakeOcrApiClient.errors_by_key = {"k1": "API trả HTTP 401: unauthorized"}

        self.window._request_all_ocr()
        self._wait_for_background()

        config = self.window._ocr_config
        assert config is not None
        self.assertEqual(("k1",), config.disabled_api_keys)
        self.assertEqual("m-8", self.window._ocr_model_router().current_model())
        self.assertEqual(2, self.window._bulk_ocr_success)

    def test_all_models_overloaded_ends_with_errors_and_keeps_keys(self) -> None:
        self._import_many(2)
        self.window._ocr_config = self._gemini_config(fallbacks=("m-7",), batch=2)
        _FakeOcrApiClient.result = self._success_result()
        _FakeOcrApiClient.errors_by_model = {
            "m-8": "API trả HTTP 503: high demand",
            "m-7": "API trả HTTP 503: high demand",
        }

        with patch("app.ui.main_window.QMessageBox.warning") as warning:
            self.window._request_all_ocr()
            self._wait_for_background()

        self.assertEqual(0, self.window._bulk_ocr_success)
        self.assertEqual(2, len(self.window._bulk_ocr_errors))
        config = self.window._ocr_config
        assert config is not None
        self.assertEqual((), config.disabled_api_keys)
        warning.assert_called_once()

    def test_single_image_switches_model_on_overload(self) -> None:
        image = self._prepare_invoice_with_image()
        self.window._ocr_config = self._gemini_config(fallbacks=("m-7",))
        _FakeOcrApiClient.result = self._success_result()
        _FakeOcrApiClient.errors_by_model = {"m-8": "API trả HTTP 503: high demand"}

        self.window._request_ocr()
        self._wait_for_background()

        self.assertEqual(
            [("m-8", "k1"), ("m-7", "k1")],
            [(str(c["model"]), str(c["api_key"])) for c in _FakeOcrApiClient.calls],
        )
        config = self.window._ocr_config
        assert config is not None
        self.assertEqual((), config.disabled_api_keys)
        stored = self.repository.get_image(image.id)
        assert stored is not None
        self.assertEqual("review", stored.ocr_status)

    def test_empty_ocr_result_tries_other_active_keys_without_disabling_them(
        self,
    ) -> None:
        self.window._create_invoice()
        self.window._import_images([self.source_image])
        self._wait_for_background()
        profile = next(
            item for item in built_in_profiles() if item.id == "preset-google-gemini"
        )
        self.window._ocr_config = OcrRunConfig(
            profile=profile,
            api_keys=("key-1", "key-2", "reserve-key"),
            parallelism=1,
            key_limit=2,
        )
        _FakeOcrApiClient.result = OcrRunResult(
            canonical=OcrTableResult(status="partial", rows=()),
            exchange=ApiExchange(
                status_code=200,
                elapsed_ms=10,
                response_content_type="application/json",
                raw_response='{"status": "partial"}',
                payload={"status": "partial"},
            ),
        )

        self.window._request_all_ocr()
        self._wait_for_background()

        self.assertEqual(
            ["key-1", "key-2"],
            [str(call["api_key"]) for call in _FakeOcrApiClient.calls],
        )
        config = self.window._ocr_config
        assert config is not None
        self.assertEqual((), config.disabled_api_keys)
        self.assertEqual(1, self.window._bulk_ocr_done)
        self.assertEqual(1, len(self.window._bulk_ocr_errors))

    def test_recognize_all_does_not_overwrite_manual_rows(self) -> None:
        image = self._prepare_invoice_with_image()
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.result = self._success_result()
        model = self.window.editor.model
        description = model.index(0, model.column_for_key("description"))
        model.setData(description, "Dòng nhập tay phải được giữ")

        self.window._request_all_ocr()
        self._wait_for_background()

        self.assertEqual("Dòng nhập tay phải được giữ", model.data(description))
        self.assertEqual([], self.repository.list_items(image.invoice_id, image.id))
        self.assertIsNotNone(self.repository.get_image_ocr_payload(image.id))
        stored = self.repository.get_image(image.id)
        assert stored is not None
        self.assertIn("giữ nguyên dữ liệu", stored.ocr_message)

    def test_ocr_rows_are_kept_when_switching_to_another_image_and_back(self) -> None:
        first = self._prepare_invoice_with_image()
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.result = self._success_result()
        self.window._request_ocr()
        self._wait_for_background()
        self.assertEqual(2, len(self.window.editor.invoice_items()))
        first_item = self.window.editor.model.item_at(0)
        assert first_item is not None
        warning = RowFeedback("warning", "Cần giữ nguyên cảnh báo")
        self.window.editor.model._match_review_feedback[first_item.id] = warning
        self.window.editor.show_review_feedback(
            {first_item.id: warning}, total=2
        )
        self.window.editor.model._alias_dirty_item_ids.add(first_item.id)
        expected_status = self.window.editor.review_status.text()

        self.window._import_images([self.second_source_image])
        self._wait_for_background()
        self.assertEqual(1, self.window.image_list.currentRow())
        self.assertEqual([], self.window.editor.invoice_items())

        self.window.image_list.setCurrentRow(0)
        self.app.processEvents()

        self.assertEqual(first.id, self.window._active_image_id)
        self.assertEqual(2, len(self.window.editor.invoice_items()))
        self.assertEqual("Giấy A4", self.window.editor.invoice_items()[0].description)
        self.assertEqual(expected_status, self.window.editor.review_status.text())
        self.assertEqual(
            warning,
            self.window.editor.model._match_review_feedback[first_item.id],
        )
        self.assertEqual(warning, self.window.editor.model._row_feedback[first_item.id])
        self.assertIn(first_item.id, self.window.editor.model._alias_dirty_item_ids)

    def test_save_persists_drafts_for_every_visited_image(self) -> None:
        first = self._prepare_invoice_with_image()
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.result = self._success_result()
        self.window._request_ocr()
        self._wait_for_background()

        self.window._import_images([self.second_source_image])
        self._wait_for_background()
        second = self.window._selected_image
        assert second is not None
        self.window._request_ocr()
        self._wait_for_background()

        self.assertTrue(self.window._save_current())
        self.assertEqual(2, len(self.repository.list_items(first.invoice_id, first.id)))
        self.assertEqual(2, len(self.repository.list_items(second.invoice_id, second.id)))

    def test_ocr_result_is_automatically_matched_before_showing_table(self) -> None:
        image = self._prepare_invoice_with_image()
        self.window.product_repository.import_rows(
            [ProductImportRow(1, "Giấy A4", unit="Ram", unit_price="70000")],
            source_path="catalog.xlsx",
            sheet_name="Products",
        )
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.result = OcrRunResult(
            canonical=OcrTableResult(
                status="success",
                rows=(
                    OcrTableRow(
                        1,
                        description="Giấy A4",
                        unit="Ram",
                        actual_quantity="2",
                        unit_price="65000",
                        amount="130000",
                    ),
                ),
            ),
            exchange=ApiExchange(200, 20, "application/json", "{}", {}),
        )

        self.window._request_ocr()
        self._wait_for_background()

        item = self.window.editor.model.item_at(0)
        self.assertIsNotNone(item)
        assert item is not None
        self.assertIsNotNone(item.product_id)
        self.assertEqual("Giấy A4", item.description)
        self.assertEqual("70000", item.unit_price)
        self.assertEqual("140000", item.amount)
        self.assertEqual("Giấy A4", item.ocr_source_text)
        self.assertEqual("review", self.repository.get_image(image.id).ocr_status)  # type: ignore[union-attr]

    def test_correcting_auto_match_learns_original_ocr_text(self) -> None:
        self._prepare_invoice_with_image()
        self.window.product_repository.import_rows(
            [
                ProductImportRow(1, "Giấy A4", unit="Ram", unit_price="70000"),
                ProductImportRow(2, "Giấy A3", unit="Ram", unit_price="90000"),
            ],
            source_path="catalog.xlsx",
            sheet_name="Products",
        )
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.result = OcrRunResult(
            canonical=OcrTableResult(
                status="success",
                rows=(OcrTableRow(1, description="Giấy A4", unit="Ram"),),
            ),
            exchange=ApiExchange(200, 20, "application/json", "{}", {}),
        )
        self.window._request_ocr()
        self._wait_for_background()
        target = next(
            product
            for product in self.window.product_repository.list_all()
            if product.name == "Giấy A3"
        )

        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self.assertTrue(self.window.editor.model.apply_product(0, target))

        # Chọn sản phẩm chỉ tạo ứng viên alias; xác nhận ảnh mới được học.
        learned = self.window.product_repository.product_for_exact_alias("Giấy A4")
        self.assertIsNotNone(learned)
        self.assertNotEqual(target.id, learned.id)  # type: ignore[union-attr]
        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self.window._confirm_active_image()
        learned = self.window.product_repository.product_for_exact_alias("Giấy A4")
        self.assertIsNotNone(learned)
        self.assertEqual(target.id, learned.id)  # type: ignore[union-attr]
        rematched = self.window.product_matcher.match_item("Giấy A4")
        self.assertEqual(target.id, rematched.product.id)  # type: ignore[union-attr]
        self.assertEqual(
            "Giấy A4",
            self.window.editor.model.item_at(0).ocr_source_text,  # type: ignore[union-attr]
        )

    def test_confirmed_product_outside_catalog_does_not_learn_alias(self) -> None:
        self._prepare_invoice_with_image()
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.result = OcrRunResult(
            canonical=OcrTableResult(
                status="success",
                rows=(
                    OcrTableRow(
                        1,
                        description="Vật tư OCR ngoài danh mục",
                        unit="Cái",
                        actual_quantity="1",
                        unit_price="10000",
                        amount="10000",
                    ),
                ),
            ),
            exchange=ApiExchange(200, 20, "application/json", "{}", {}),
        )
        self.window._request_ocr()
        self._wait_for_background()

        model = self.window.editor.model
        description = model.index(0, model.column_for_key("description"))
        model.setData(description, "Vật tư tự do đã kiểm tra")
        item = model.item_at(0)
        self.assertIsNotNone(item)
        assert item is not None
        self.assertIsNone(item.product_id)

        self.window._confirm_active_image()
        self.assertTrue(self.window._save_current())
        self.assertIsNone(
            self.window.product_repository.product_for_exact_alias(
                "Vật tư OCR ngoài danh mục"
            )
        )

    def test_declining_replacement_keeps_manual_table_rows(self) -> None:
        image = self._prepare_invoice_with_image()
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.result = self._success_result()
        model = self.window.editor.model
        description = model.index(0, model.column_for_key("description"))
        model.setData(description, "Dòng nhập tay")

        with patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.No
        ) as question:
            self.window._request_ocr()
            self._wait_for_background()

        self.assertTrue(question.called)
        self.assertEqual("Dòng nhập tay", model.data(description))
        self.assertEqual(1, len(self.window.editor.invoice_items()))
        stored = self.repository.get_image(image.id)
        assert stored is not None
        self.assertEqual("review", stored.ocr_status)
        self.assertIsNotNone(self.repository.get_image_ocr_payload(image.id))

    def test_api_error_marks_image_error_with_message(self) -> None:
        image = self._prepare_invoice_with_image()
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.error = "API trả HTTP 500: quota exceeded"

        with patch.object(QMessageBox, "warning", return_value=None) as warning:
            self.window._request_ocr()
            self._wait_for_background()

        self.assertTrue(warning.called)
        stored = self.repository.get_image(image.id)
        assert stored is not None
        self.assertEqual("error", stored.ocr_status)
        self.assertIn("HTTP 500", stored.ocr_message)
        self.assertIsNone(self.repository.get_image_ocr_payload(image.id))
        self.assertEqual([], self.window.editor.invoice_items())
        self.assertTrue(self.window.image_viewer.ocr_button.isEnabled())

    def test_single_recognition_rate_limit_retries_without_marking_key(self) -> None:
        image = self._prepare_invoice_with_image()
        profile = next(
            item for item in built_in_profiles() if item.id == "preset-google-gemini"
        )
        self.window._ocr_config = OcrRunConfig(
            profile=profile,
            api_keys=("busy-key", "good-key"),
        )
        _FakeOcrApiClient.result = self._success_result()
        _FakeOcrApiClient.errors_by_key = {
            "busy-key": "API trả HTTP 429: RESOURCE_EXHAUSTED"
        }

        self.window._request_ocr()
        self._wait_for_background()

        self.assertEqual(
            ["busy-key", "good-key"],
            [str(call["api_key"]) for call in _FakeOcrApiClient.calls],
        )
        config = self.window._ocr_config
        assert config is not None
        self.assertEqual((), config.disabled_api_keys)
        stored = self.repository.get_image(image.id)
        assert stored is not None
        self.assertEqual("review", stored.ocr_status)

    def test_single_recognition_disables_failed_key_and_retries_next_key(
        self,
    ) -> None:
        image = self._prepare_invoice_with_image()
        profile = next(
            item for item in built_in_profiles() if item.id == "preset-google-gemini"
        )
        self.window._ocr_config = OcrRunConfig(
            profile=profile,
            api_keys=("bad-key", "good-key"),
        )
        _FakeOcrApiClient.result = self._success_result()
        _FakeOcrApiClient.errors_by_key = {"bad-key": "API trả HTTP 401"}

        self.window._request_ocr()
        self._wait_for_background()

        self.assertEqual(
            ["bad-key", "good-key"],
            [str(call["api_key"]) for call in _FakeOcrApiClient.calls],
        )
        config = self.window._ocr_config
        assert config is not None
        self.assertEqual(("bad-key",), config.disabled_api_keys)
        self.assertIsNotNone(self.repository.get_image_ocr_payload(image.id))
        stored = self.repository.get_image(image.id)
        assert stored is not None
        self.assertEqual("review", stored.ocr_status)

    def test_saved_payload_is_reused_without_calling_api(self) -> None:
        image = self._prepare_invoice_with_image()
        self.window._ocr_config = self._config()
        result = self._success_result()
        prepared = self.service.prepare_ocr_input(image)
        image = prepared.image
        self.repository.save_image_ocr_payload(
            image.id,
            original_json=result.canonical.to_json(),
            raw_response="raw",
            source_edit_version=image.edit_version,
            source_ocr_input_fingerprint=image.ocr_input_fingerprint,
        )

        with patch.object(QMessageBox, "exec", return_value=None), patch.object(
            QMessageBox,
            "clickedButton",
            new=lambda box: next(
                button for button in box.buttons() if "đã lưu" in button.text()
            ),
        ):
            self.window._request_ocr()
        self._wait_for_background()

        self.assertEqual([], _FakeOcrApiClient.calls)
        model = self.window.editor.model
        self.assertEqual(
            "Giấy A4", model.data(model.index(0, model.column_for_key("description")))
        )
        stored = self.repository.get_image(image.id)
        assert stored is not None
        self.assertEqual("review", stored.ocr_status)
        self.assertTrue(self.window.dirty)

    def test_bulk_progress_excludes_images_reused_from_cache(self) -> None:
        image = self._prepare_invoice_with_image()
        self.window._ocr_config = self._config()
        result = self._success_result()
        prepared = self.service.prepare_ocr_input(image)
        self.repository.save_image_ocr_payload(
            image.id,
            original_json=result.canonical.to_json(),
            raw_response="raw",
            source_edit_version=prepared.image.edit_version,
            source_ocr_input_fingerprint=prepared.image.ocr_input_fingerprint,
        )
        self.window._import_images([self.second_source_image])
        self._wait_for_background()

        _FakeOcrApiClient.result = result
        gate = threading.Event()
        _FakeOcrApiClient.gate = gate
        self.window._request_all_ocr()
        deadline = time.monotonic() + 1
        while not _FakeOcrApiClient.calls and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        try:
            self.assertEqual("Đang nhận diện 0/1", self.window.image_viewer.ocr_all_button.text())
            self.assertIn("Đã nhận diện 0/1 ảnh • dùng lại 1", self.window.statusBar().currentMessage())
            self.assertEqual(1, len(_FakeOcrApiClient.calls))
        finally:
            gate.set()
        self._wait_for_background()

    def test_saving_invoice_only_confirms_explicitly_confirmed_images(self) -> None:
        image = self._prepare_invoice_with_image()
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.result = self._success_result()
        self.window._request_ocr()
        self._wait_for_background()

        self.assertTrue(self.window._save_current())

        stored = self.repository.get_image(image.id)
        assert stored is not None
        self.assertEqual("review", stored.ocr_status)

        self.window._confirm_active_image()
        stored = self.repository.get_image(image.id)
        assert stored is not None
        self.assertEqual("confirmed", stored.ocr_status)
        self.assertTrue(self.window._save_current())
        stored = self.repository.get_image(image.id)
        assert stored is not None
        self.assertEqual("confirmed", stored.ocr_status)
        self.assertAlmostEqual(0.8, stored.ocr_confidence or 0)
        self.assertIn("Đã xác nhận", self.window.image_viewer.ocr_status.text())

        model = self.window.editor.model
        description = model.index(0, model.column_for_key("description"))
        model.setData(description, "Dữ liệu đã sửa lại")
        stored = self.repository.get_image(image.id)
        assert stored is not None
        self.assertEqual("review", stored.ocr_status)

        self.assertTrue(self.window._save_current())
        stored = self.repository.get_image(image.id)
        assert stored is not None
        self.assertEqual("review", stored.ocr_status)

    def test_switching_invoice_mid_run_saves_payload_without_touching_table(
        self,
    ) -> None:
        image = self._prepare_invoice_with_image()
        first_invoice_id = self.window.current_invoice.id
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.result = self._success_result()
        gate = threading.Event()
        _FakeOcrApiClient.gate = gate

        self.window._request_ocr()
        self.window._create_invoice()
        second_invoice_id = self.window.current_invoice.id
        self.assertNotEqual(first_invoice_id, second_invoice_id)
        gate.set()
        self._wait_for_background()

        # Bảng của hồ sơ mới không bị đổ dữ liệu OCR của hồ sơ trước.
        self.assertEqual([], self.window.editor.invoice_items())
        self.assertEqual(second_invoice_id, self.window.current_invoice.id)
        stored = self.repository.get_image(image.id)
        assert stored is not None
        self.assertEqual("review", stored.ocr_status)
        self.assertIsNotNone(self.repository.get_image_ocr_payload(image.id))
        self.assertIn("mở lại hồ sơ", self.window.statusBar().currentMessage())

    def test_deleting_image_mid_run_discards_result_without_error(self) -> None:
        """Xóa ảnh trong lúc OCR chạy: bỏ kết quả, không ném IntegrityError."""
        image = self._prepare_invoice_with_image()
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.result = self._success_result()
        gate = threading.Event()
        _FakeOcrApiClient.gate = gate

        self.window._request_ocr()
        deleted = self.repository.delete_image(image.id)
        self.assertIsNotNone(deleted)
        gate.set()
        self._wait_for_background()

        self.assertIsNone(self.repository.get_image_ocr_payload(image.id))
        self.assertEqual([], self.window.editor.invoice_items())
        self.assertFalse(self.window._ocr_pending)
        self.assertIn(
            "bỏ qua kết quả OCR", self.window.statusBar().currentMessage()
        )

    def test_close_during_ocr_resets_processing_and_drops_late_callbacks(
        self,
    ) -> None:
        """Đóng cửa sổ giữa lúc OCR: hỏi trước, gỡ 'processing', bỏ callback."""
        image = self._prepare_invoice_with_image()
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.result = self._success_result()
        gate = threading.Event()
        _FakeOcrApiClient.gate = gate

        self.window._request_ocr()
        self.window.dirty = False
        with patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.No
        ) as question:
            self.assertFalse(self.window.close())
        self.assertTrue(question.called)

        with patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
        ):
            self.assertTrue(self.window.close())

        stored = self.repository.get_image(image.id)
        assert stored is not None
        self.assertEqual("pending", stored.ocr_status)
        self.assertIn("bị hủy", stored.ocr_message)

        gate.set()
        self._wait_for_background()
        stored = self.repository.get_image(image.id)
        assert stored is not None
        # Callback muộn đã bị bỏ: trạng thái không quay lại 'review'.
        self.assertEqual("pending", stored.ocr_status)
        self.assertIsNone(self.repository.get_image_ocr_payload(image.id))

    def test_switching_image_keeps_ocr_button_locked_while_running(self) -> None:
        """Đổi ảnh trong lúc OCR chạy: nút Nhận diện vẫn bị khóa."""
        self.window._create_invoice()
        second_image = self.data_dir / "phieu-xuat-2.png"
        image = QImage(64, 48, QImage.Format.Format_RGB32)
        image.fill(0xFFC64C86)
        self.assertTrue(image.save(str(second_image)))
        self.window._import_images([self.source_image, second_image])
        self._wait_for_background()
        self.assertEqual(2, self.window.image_list.count())
        self.window.image_list.setCurrentRow(0)
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.result = self._success_result()
        gate = threading.Event()
        _FakeOcrApiClient.gate = gate

        self.window._request_ocr()
        self.assertFalse(self.window.image_viewer.ocr_button.isEnabled())
        self.assertFalse(self.window.image_viewer.edit_button.isEnabled())
        self.assertFalse(self.window.remove_image_button.isEnabled())

        self.window.image_list.setCurrentRow(1)
        self.app.processEvents()
        # OCR mới xử lý toàn bộ ảnh chưa nhận dạng; ảnh thứ hai cũng đã nằm
        # trong hàng đợi nên cả OCR lẫn chỉnh sửa/xóa đều phải giữ khóa.
        self.assertFalse(self.window.image_viewer.ocr_button.isEnabled())
        self.assertFalse(self.window.image_viewer.edit_button.isEnabled())
        self.assertFalse(self.window.remove_image_button.isEnabled())

        self.window.image_list.setCurrentRow(0)
        self.app.processEvents()
        self.assertFalse(self.window.image_viewer.edit_button.isEnabled())
        self.assertFalse(self.window.remove_image_button.isEnabled())

        gate.set()
        self._wait_for_background()
        self.assertTrue(self.window.image_viewer.ocr_button.isEnabled())

    def test_ocr_is_blocked_while_image_has_unsaved_edits(self) -> None:
        self._prepare_invoice_with_image()
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.result = self._success_result()
        self.window._begin_image_edit()

        with patch.object(QMessageBox, "information", return_value=None) as info:
            self.window._request_ocr()

        self.assertTrue(info.called)
        self.assertFalse(self.window._ocr_pending)
        self.assertEqual([], _FakeOcrApiClient.calls)
        self.assertEqual([], self.window.editor.invoice_items())
        self.window._cancel_image_edit()

    def test_result_is_discarded_if_image_version_changes_during_ocr(self) -> None:
        image = self._prepare_invoice_with_image()
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.result = self._success_result()
        gate = threading.Event()
        _FakeOcrApiClient.gate = gate

        self.window._request_ocr()
        updated = self.repository.update_image_edit(
            image.id,
            processed_relative_path="",
            rotation=90,
            crop_points="",
            preset="document",
        )
        self.assertIsNotNone(updated)
        gate.set()
        self._wait_for_background()

        stored = self.repository.get_image(image.id)
        assert stored is not None
        self.assertEqual(image.edit_version + 1, stored.edit_version)
        self.assertEqual("pending", stored.ocr_status)
        self.assertIn("thay đổi", stored.ocr_message)
        self.assertIsNone(self.repository.get_image_ocr_payload(image.id))
        self.assertEqual([], self.window.editor.invoice_items())

    def test_saving_does_not_confirm_review_image_without_applied_result(
        self,
    ) -> None:
        """Ảnh 'review' chưa áp kết quả vào bảng không được đóng dấu 'confirmed'."""
        image = self._prepare_invoice_with_image()
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.result = self._success_result()
        model = self.window.editor.model
        description = model.index(0, model.column_for_key("description"))
        model.setData(description, "Dòng nhập tay")

        with patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.No
        ):
            self.window._request_ocr()
            self._wait_for_background()

        stored = self.repository.get_image(image.id)
        assert stored is not None
        self.assertEqual("review", stored.ocr_status)

        model.setData(description, "Dòng nhập tay (sửa)")
        self.assertTrue(self.window._save_current())

        stored = self.repository.get_image(image.id)
        assert stored is not None
        # Kết quả OCR chưa từng vào bảng nên trạng thái phải giữ 'review'.
        self.assertEqual("review", stored.ocr_status)

    def test_stale_processing_status_is_reset_when_app_restarts(self) -> None:
        """Ảnh kẹt 'processing' từ phiên trước được trả về 'pending' khi mở app."""
        image = self._prepare_invoice_with_image()
        self.repository.update_image_ocr_status(image.id, "processing")

        window = MainWindow(self.repository, self.service, data_dir=self.data_dir)
        try:
            stored = self.repository.get_image(image.id)
            assert stored is not None
            self.assertEqual("pending", stored.ocr_status)
            self.assertIn("gián đoạn", stored.ocr_message)
        finally:
            window.dirty = False
            window.close()
            window.deleteLater()

    def test_cleared_table_with_undo_history_still_asks_before_replacement(
        self,
    ) -> None:
        """Bảng xóa trắng còn hoàn tác được vẫn phải hỏi trước khi thay."""
        self._prepare_invoice_with_image()
        self.window._ocr_config = self._config()
        _FakeOcrApiClient.result = self._success_result()
        model = self.window.editor.model
        description = model.index(0, model.column_for_key("description"))
        model.setData(description, "Dòng sẽ bị xóa tạm")
        model.setData(description, "")
        self.assertEqual([], self.window.editor.invoice_items())
        self.assertTrue(self.window.editor.has_replaceable_content())

        with patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.No
        ) as question:
            self.window._request_ocr()
            self._wait_for_background()

        self.assertTrue(question.called)
        # Dữ liệu đã gõ vẫn cứu được bằng hoàn tác vì bảng không bị thay.
        self.assertTrue(model.undo())
        self.assertEqual("Dòng sẽ bị xóa tạm", model.data(description))


if __name__ == "__main__":
    unittest.main()
