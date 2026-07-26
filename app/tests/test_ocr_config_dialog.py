from __future__ import annotations

import dataclasses
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QDialogButtonBox,
    QMessageBox,
)

from app.ocr_lab.api_client import ModelListResult, OcrApiError  # noqa: E402
from app.ocr_lab.models import (  # noqa: E402
    DEFAULT_TABLE_PROMPT,
    ApiProfile,
    built_in_profiles,
)
from app.ocr_lab.profile_store import ApiProfileStore  # noqa: E402
from app.ui.ocr_config_dialog import OcrConfigDialog, OcrRunConfig  # noqa: E402


class _FakeApiClient:
    def __init__(self) -> None:
        self.calls: list[tuple[ApiProfile, str]] = []
        self.models: tuple[str, ...] = ("vision-large", "vision-small")
        self.error: str | None = None

    def fetch_models(
        self, profile: ApiProfile, *, api_key: str = ""
    ) -> ModelListResult:
        self.calls.append((profile, api_key))
        if self.error:
            raise OcrApiError(self.error)
        return ModelListResult(
            self.models, "https://example.test/v1/models", 200, 25
        )


class OcrConfigDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.store = ApiProfileStore(Path(self.temporary.name) / "profiles.json")
        self.api_client = _FakeApiClient()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _dialog(self, current: OcrRunConfig | None = None) -> OcrConfigDialog:
        dialog = OcrConfigDialog(
            self.store,
            self.api_client,  # type: ignore[arg-type]
            current=current,
        )
        self.addCleanup(dialog.deleteLater)
        return dialog

    def _wait_for_background(self, dialog: OcrConfigDialog) -> None:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.app.processEvents()
            if not dialog._background_tasks:
                return
            time.sleep(0.01)
        self.fail("Tác vụ tải danh sách model không hoàn tất.")

    def _select_gemini(self, dialog: OcrConfigDialog) -> ApiProfile:
        index = next(
            i
            for i in range(dialog.profile_combo.count())
            if getattr(dialog.profile_combo.itemData(i), "id", "")
            == "preset-google-gemini"
        )
        dialog.profile_combo.setCurrentIndex(index)
        profile = dialog.profile_combo.itemData(index)
        assert isinstance(profile, ApiProfile)
        return profile

    def _click_ok(self, dialog: OcrConfigDialog) -> None:
        dialog.button_box.button(QDialogButtonBox.StandardButton.Ok).click()

    def test_dialog_defaults_show_presets_and_saved_profiles(self) -> None:
        saved = dataclasses.replace(
            built_in_profiles()[0],
            id="user-1",
            name="Profile đã lưu",
            endpoint="https://example.test/v1/chat/completions",
            model="vision-mini",
            built_in=False,
        )
        self.store.save(saved)

        dialog = self._dialog()

        presets = built_in_profiles()
        self.assertEqual(len(presets) + 1, dialog.profile_combo.count())
        self.assertEqual(
            f"{presets[0].name} (preset)", dialog.profile_combo.itemText(0)
        )
        self.assertEqual(
            "Profile đã lưu",
            dialog.profile_combo.itemText(dialog.profile_combo.count() - 1),
        )
        self.assertEqual(DEFAULT_TABLE_PROMPT, dialog.prompt_editor.toPlainText())
        self.assertEqual("", dialog.api_key.text())
        self.assertIn("không được lưu", dialog.key_hint.text())

    def test_selecting_a_profile_fills_model_and_prompt(self) -> None:
        dialog = self._dialog()

        profile = self._select_gemini(dialog)

        self.assertEqual("gemini-3.5-flash", dialog.model.currentText())
        self.assertEqual(profile.prompt_text, dialog.prompt_editor.toPlainText())

    def test_ok_requires_endpoint_model_and_api_key(self) -> None:
        dialog = self._dialog()
        self._select_gemini(dialog)
        dialog.api_key.clear()

        with patch.object(QMessageBox, "warning", return_value=None) as warning:
            self._click_ok(dialog)

        self.assertTrue(warning.called)
        self.assertIn("API key", warning.call_args.args[2])
        self.assertIsNone(dialog.result_config())
        self.assertNotEqual(QDialog.DialogCode.Accepted, dialog.result())

        # Preset OpenAI-compatible không có endpoint sẵn → cũng bị chặn.
        dialog.profile_combo.setCurrentIndex(0)
        dialog.api_key.setText("sk-test")
        dialog.model.setEditText("vision-model")
        with patch.object(QMessageBox, "warning", return_value=None) as warning:
            self._click_ok(dialog)
        self.assertTrue(warning.called)
        self.assertIn("endpoint", warning.call_args.args[2])
        self.assertIsNone(dialog.result_config())

    def test_fetch_models_populates_the_editable_model_combo(self) -> None:
        dialog = self._dialog()
        self._select_gemini(dialog)
        dialog.api_key.setText("key-abc")

        dialog.fetch_models_button.click()
        # Request chạy nền: nút bị khóa ngay, giao diện không bị chặn.
        self.assertFalse(dialog.fetch_models_button.isEnabled())
        self._wait_for_background(dialog)
        self.assertTrue(dialog.fetch_models_button.isEnabled())

        profile, api_key = self.api_client.calls[0]
        self.assertEqual("google_gemini", profile.request_mode)
        self.assertEqual("key-abc", api_key)
        # Model đang nhập được giữ lại ở đầu danh sách nếu API không trả về nó.
        self.assertEqual(3, dialog.model.count())
        self.assertEqual("gemini-3.5-flash", dialog.model.itemText(0))
        self.assertEqual("vision-large", dialog.model.itemText(1))
        self.assertEqual("gemini-3.5-flash", dialog.model.currentText())

    def test_fetch_models_failure_shows_warning_and_keeps_model(self) -> None:
        dialog = self._dialog()
        self._select_gemini(dialog)
        self.api_client.error = "API models trả HTTP 401"

        with patch.object(QMessageBox, "warning", return_value=None) as warning:
            dialog.fetch_models_button.click()
            self._wait_for_background(dialog)

        self.assertTrue(warning.called)
        self.assertIn("HTTP 401", warning.call_args.args[2])
        self.assertEqual("gemini-3.5-flash", dialog.model.currentText())
        self.assertTrue(dialog.fetch_models_button.isEnabled())

    def test_result_config_applies_edited_model_and_prompt(self) -> None:
        dialog = self._dialog()
        preset = self._select_gemini(dialog)
        dialog.api_key.setText("sk-session")
        dialog.model.setEditText("gemini-custom")
        dialog.prompt_editor.setPlainText("Prompt tùy chỉnh cho phiên")

        self._click_ok(dialog)

        config = dialog.result_config()
        self.assertIsNotNone(config)
        assert config is not None
        self.assertEqual(QDialog.DialogCode.Accepted, dialog.result())
        self.assertEqual("sk-session", config.api_key)
        self.assertEqual("gemini-custom", config.profile.model)
        self.assertEqual("Prompt tùy chỉnh cho phiên", config.profile.prompt_text)
        # Phần còn lại của profile giữ nguyên theo preset.
        self.assertEqual(preset.id, config.profile.id)
        self.assertEqual(preset.endpoint, config.profile.endpoint)
        self.assertEqual(preset.api_key_header, config.profile.api_key_header)

    def test_reopening_with_current_restores_the_previous_session(self) -> None:
        preset = next(
            profile
            for profile in built_in_profiles()
            if profile.id == "preset-google-gemini"
        )
        current = OcrRunConfig(
            profile=dataclasses.replace(
                preset,
                model="gemini-x",
                prompt_text="Prompt phiên trước",
            ),
            api_key="key-phien-truoc",
        )

        dialog = self._dialog(current=current)

        selected = dialog.profile_combo.currentData()
        self.assertEqual("preset-google-gemini", selected.id)
        self.assertEqual("gemini-x", dialog.model.currentText())
        self.assertEqual("key-phien-truoc", dialog.api_key.text())
        self.assertEqual("Prompt phiên trước", dialog.prompt_editor.toPlainText())

        self._click_ok(dialog)
        config = dialog.result_config()
        assert config is not None
        self.assertEqual(current, config)

    def test_restore_keeps_a_profile_that_was_deleted_from_the_store(self) -> None:
        deleted = dataclasses.replace(
            built_in_profiles()[0],
            id="user-da-xoa",
            name="Profile đã xóa",
            endpoint="https://example.test/v1/chat/completions",
            model="vision-old",
            built_in=False,
        )
        current = OcrRunConfig(profile=deleted, api_key="key-1")

        dialog = self._dialog(current=current)

        selected = dialog.profile_combo.currentData()
        self.assertEqual("user-da-xoa", selected.id)
        self.assertEqual("vision-old", dialog.model.currentText())
        self.assertEqual("key-1", dialog.api_key.text())


if __name__ == "__main__":
    unittest.main()
