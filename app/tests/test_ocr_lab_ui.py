from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.ocr_lab.api_client import (  # noqa: E402
    ApiExchange,
    ModelListResult,
    OcrRunResult,
)
from app.ocr_lab.main_window import OcrLabWindow  # noqa: E402
from app.ocr_lab.models import OcrTableResult, OcrTableRow  # noqa: E402
from app.ocr_lab.profile_store import ApiProfileStore  # noqa: E402


class _FakeApiClient:
    def __init__(self) -> None:
        self.received_image = b""

    def run(self, _profile: object, image_bytes: bytes, **_kwargs: object) -> OcrRunResult:
        self.received_image = image_bytes
        canonical = OcrTableResult(
            status="success",
            rows=(
                OcrTableRow(
                    line_number=1,
                    description="Giấy A4",
                    unit="Ram",
                    requested_quantity="85",
                    actual_quantity="85",
                    confidence=0.95,
                ),
            ),
        )
        return OcrRunResult(
            canonical,
            ApiExchange(200, 42, "application/json", canonical.to_json(), {}),
        )

    def fetch_models(
        self, _profile: object, **_kwargs: object
    ) -> ModelListResult:
        return ModelListResult(
            ("vision-large", "vision-small"),
            "https://example.test/v1/models",
            200,
            25,
        )


class OcrLabUiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.source = root / "sample.png"
        image = Image.new("RGB", (480, 320), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((30, 40, 450, 290), outline="black", width=3)
        draw.line((30, 110, 450, 110), fill="black", width=2)
        image.save(self.source)
        self.api_client = _FakeApiClient()
        self.window = OcrLabWindow(
            ApiProfileStore(root / "profiles.json"),
            self.api_client,  # type: ignore[arg-type]
        )

    def tearDown(self) -> None:
        self._wait_for_background()
        self.window.close()
        self.window.deleteLater()
        self.temporary.cleanup()

    def _wait_for_background(self) -> None:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            self.app.processEvents()
            if not self.window._background_tasks:
                return
            time.sleep(0.01)
        self.fail("Tác vụ nền OCR Lab không hoàn tất.")

    def test_image_can_be_edited_and_ocr_returns_the_fixed_table(self) -> None:
        self.assertEqual("Chưa gửi request", self.window.request_status.text())
        self.assertEqual("idle", self.window.request_status.property("state"))

        errors = self.window.add_images([self.source])
        self._wait_for_background()

        self.assertEqual([], errors)
        self.assertTrue(self.window.image_viewer.view.has_image())
        self.window._begin_image_edit()
        self.window._rotate_image_edit(90)
        self._wait_for_background()
        self.window._save_image_edit()
        self._wait_for_background()

        self.window.endpoint.setText("https://example.test/ocr")
        self.window.model.setEditText("vision-model")
        self.window._run_ocr()
        self._wait_for_background()

        self.assertTrue(self.api_client.received_image.startswith(b"\xff\xd8"))
        self.assertEqual(1, self.window.result_table.rowCount())
        self.assertEqual("Giấy A4", self.window.result_table.item(0, 1).text())
        self.assertIn('"schema_version": "invoice-table/1.0"', self.window.canonical_view.toPlainText())
        self.assertIn("POST OCR", self.window.request_status.text())
        self.assertIn("HTTP 200", self.window.request_status.text())
        self.assertIn("1 dòng", self.window.request_status.text())
        self.assertEqual("success", self.window.request_status.property("state"))

    def test_fetch_models_populates_the_editable_model_selector(self) -> None:
        self.window.endpoint.setText(
            "https://example.test/v1/chat/completions"
        )

        self.window._fetch_models()
        self._wait_for_background()

        self.assertEqual(2, self.window.model.count())
        self.assertEqual("vision-large", self.window.model.itemText(0))
        self.assertIn("GET models", self.window.request_status.text())
        self.assertIn("HTTP 200", self.window.request_status.text())
        self.assertIn("2 model", self.window.request_status.text())
        self.assertEqual("success", self.window.request_status.property("state"))

    def test_prompt_panel_defaults_to_system_and_can_select_user_role(self) -> None:
        self.assertTrue(self.window.prompt_panel.isHidden())
        self.assertEqual("system", self.window.prompt_role.currentData())

        self.window.prompt_toggle.setChecked(True)
        self.window.prompt_role.setCurrentIndex(
            self.window.prompt_role.findData("user")
        )
        profile = self.window._profile_from_form()

        self.assertFalse(self.window.prompt_panel.isHidden())
        self.assertEqual("user", profile.prompt_role)
        self.assertIn("schema_version", profile.prompt_text)

    def test_google_ai_is_a_separate_ready_to_use_configuration(self) -> None:
        google_index = next(
            index
            for index in range(self.window.profile_combo.count())
            if getattr(
                self.window.profile_combo.itemData(index),
                "request_mode",
                "",
            )
            == "google_gemini"
        )

        self.window.profile_combo.setCurrentIndex(google_index)

        self.assertEqual("google_gemini", self.window.request_mode.currentData())
        self.assertEqual(
            "https://generativelanguage.googleapis.com/v1beta/interactions",
            self.window.endpoint.text(),
        )
        self.assertEqual("gemini-3.5-flash", self.window.model.currentText())
        self.assertEqual("system", self.window.prompt_role.currentData())
        self.assertTrue(self.window.fetch_models_button.isEnabled())


if __name__ == "__main__":
    unittest.main()
