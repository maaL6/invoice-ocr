from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QDialogButtonBox,
    QMessageBox,
)

from app.ocr.api_client import ModelListResult, OcrApiError  # noqa: E402
from app.ocr.models import DEFAULT_TABLE_PROMPT, ApiProfile, built_in_profiles  # noqa: E402
from app.ocr.settings import OcrRunConfig, OcrSettingsStore  # noqa: E402
from app.ui.ocr_config_dialog import OcrConfigDialog  # noqa: E402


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


class _MemoryCredentialStore:
    def __init__(self) -> None:
        self.value = ""

    def read(self) -> str:
        return self.value

    def write(self, value: str) -> None:
        self.value = value


class OcrConfigDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.api_client = _FakeApiClient()

    def _dialog(self, current: OcrRunConfig | None = None) -> OcrConfigDialog:
        dialog = OcrConfigDialog(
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
        self.fail("Tác vụ kiểm tra kết nối không hoàn tất.")

    def _select_provider(self, dialog: OcrConfigDialog, mode: str) -> ApiProfile:
        index = next(
            i
            for i in range(dialog.provider_combo.count())
            if getattr(dialog.provider_combo.itemData(i), "request_mode", "") == mode
        )
        dialog.provider_combo.setCurrentIndex(index)
        profile = dialog.provider_combo.itemData(index)
        assert isinstance(profile, ApiProfile)
        return profile

    def _click_save(self, dialog: OcrConfigDialog) -> None:
        dialog.button_box.button(QDialogButtonBox.StandardButton.Save).click()

    def test_dialog_exposes_one_active_provider_without_prompt_editor(self) -> None:
        dialog = self._dialog()

        self.assertEqual(len(built_in_profiles()), dialog.provider_combo.count())
        self.assertFalse(hasattr(dialog, "prompt_editor"))
        self.assertIn("file JSON", dialog.key_hint.text())
        self.assertEqual(QDialog.DialogCode.Rejected, dialog.result())

    def test_selecting_gemini_fills_endpoint_model_and_timeout(self) -> None:
        dialog = self._dialog()
        profile = self._select_provider(dialog, "google_gemini")

        self.assertEqual(profile.endpoint, dialog.endpoint.text())
        self.assertEqual(profile.model, dialog.model.currentText())
        self.assertEqual(profile.timeout_seconds, dialog.timeout_seconds.value())

    def test_save_requires_endpoint_model_and_api_key(self) -> None:
        dialog = self._dialog()
        self._select_provider(dialog, "google_gemini")
        dialog.api_key.clear()

        with patch.object(QMessageBox, "warning", return_value=None) as warning:
            self._click_save(dialog)

        self.assertTrue(warning.called)
        self.assertIn("API key", warning.call_args.args[2])
        self.assertIsNone(dialog.result_config())

    def test_connection_populates_models_and_keeps_current_model(self) -> None:
        dialog = self._dialog()
        self._select_provider(dialog, "google_gemini")
        dialog.api_key.setText("key-abc")

        with patch.object(QMessageBox, "information", return_value=None):
            dialog.test_connection_button.click()
            self._wait_for_background(dialog)

        profile, api_key = self.api_client.calls[0]
        self.assertEqual("google_gemini", profile.request_mode)
        self.assertEqual("key-abc", api_key)
        self.assertEqual("gemini-3.5-flash", dialog.model.currentText())
        self.assertEqual(3, dialog.model.count())

    def test_connection_checks_every_configured_api_key(self) -> None:
        dialog = self._dialog()
        self._select_provider(dialog, "google_gemini")
        dialog.api_key.setText("key-one\nkey-two\nkey-one")

        with patch.object(QMessageBox, "information", return_value=None):
            dialog.test_connection_button.click()
            self._wait_for_background(dialog)

        self.assertEqual(
            ["key-one", "key-two"],
            [api_key for _profile, api_key in self.api_client.calls],
        )

    def test_connection_failure_keeps_form_editable(self) -> None:
        dialog = self._dialog()
        self._select_provider(dialog, "google_gemini")
        dialog.api_key.setText("bad-key")
        self.api_client.error = "API models trả HTTP 401"

        with patch.object(QMessageBox, "warning", return_value=None) as warning:
            dialog.test_connection_button.click()
            self._wait_for_background(dialog)

        self.assertTrue(warning.called)
        self.assertIn("HTTP 401", warning.call_args.args[2])
        self.assertTrue(dialog.test_connection_button.isEnabled())
        self.assertEqual("* bad-key", dialog.api_key.text())

    def test_result_uses_fixed_prompt_and_restores_saved_config(self) -> None:
        preset = next(
            profile
            for profile in built_in_profiles()
            if profile.request_mode == "google_gemini"
        )
        current = OcrRunConfig(
            profile=ApiProfile.from_dict(
                {
                    **preset.to_dict(),
                    "id": "production-google_gemini",
                    "model": "gemini-custom",
                    "timeout_seconds": 45,
                }
            ),
            api_keys=("saved-key", "saved-key-2"),
            parallelism=2,
            key_limit=1,
        )
        dialog = self._dialog(current=current)

        self.assertEqual("gemini-custom", dialog.model.currentText())
        self.assertEqual("saved-key\nsaved-key-2", dialog.api_key.text())
        self.assertEqual(2, dialog.parallelism.value())
        self.assertEqual(1, dialog.key_limit.value())
        self.assertEqual(45, dialog.timeout_seconds.value())
        self._click_save(dialog)

        result = dialog.result_config()
        assert result is not None
        self.assertEqual(DEFAULT_TABLE_PROMPT, result.profile.prompt_text)
        self.assertEqual("saved-key", result.api_key)
        self.assertEqual(("saved-key", "saved-key-2"), result.api_keys)

    def test_disabled_key_is_shown_with_star_and_can_be_reenabled(self) -> None:
        preset = next(
            profile
            for profile in built_in_profiles()
            if profile.request_mode == "google_gemini"
        )
        current = OcrRunConfig(
            profile=preset,
            api_keys=("bad-key", "good-key"),
            disabled_api_keys=("bad-key",),
            key_limit=1,
        )
        dialog = self._dialog(current=current)

        self.assertEqual("* bad-key\ngood-key", dialog.api_key.text())
        dialog.api_key.setText("bad-key\ngood-key")
        self._click_save(dialog)

        result = dialog.result_config()
        assert result is not None
        self.assertEqual((), result.disabled_api_keys)
        self.assertEqual(("bad-key", "good-key"), result.active_api_keys)

    def test_fallback_models_and_batch_size_round_trip_through_the_form(self) -> None:
        preset = next(
            p for p in built_in_profiles() if p.request_mode == "google_gemini"
        )
        current = OcrRunConfig(
            profile=replace(preset, model="gemini-3.8-flash"),
            api_keys=("k1",),
            fallback_models=("gemini-3.7-flash", "gemini-3.6-flash"),
            batch_size=3,
        )
        dialog = self._dialog(current=current)

        self.assertEqual(
            "gemini-3.7-flash\ngemini-3.6-flash",
            dialog.fallback_models.toPlainText(),
        )
        self.assertEqual(3, dialog.batch_size.value())
        dialog.fallback_models.setPlainText(
            "gemini-3.7-flash\n\n  gemini-3.7-flash \ngemini-3.8-flash\nm-x"
        )
        dialog.batch_size.setValue(4)
        self._click_save(dialog)

        result = dialog.result_config()
        assert result is not None
        # Bỏ dòng trống, trùng lặp và trùng với model chính.
        self.assertEqual(("gemini-3.7-flash", "m-x"), result.fallback_models)
        self.assertEqual(4, result.batch_size)

    def test_batch_size_is_limited_to_four_images(self) -> None:
        dialog = self._dialog()
        self.assertEqual(4, dialog.batch_size.maximum())
        self.assertEqual(1, dialog.batch_size.minimum())


class OcrRunConfigBatchTests(unittest.TestCase):
    def _gemini(self) -> ApiProfile:
        return next(p for p in built_in_profiles() if p.request_mode == "google_gemini")

    def test_defaults_keep_the_previous_single_image_behaviour(self) -> None:
        config = OcrRunConfig(profile=self._gemini(), api_keys=("k",))
        self.assertEqual((), config.fallback_models)
        self.assertEqual(1, config.batch_size)
        self.assertEqual(1, config.effective_batch_size)

    def test_batch_size_is_clamped_and_only_applies_to_gemini(self) -> None:
        gemini = OcrRunConfig(profile=self._gemini(), api_keys=("k",), batch_size=99)
        self.assertEqual(4, gemini.batch_size)
        self.assertEqual(4, gemini.effective_batch_size)
        self.assertEqual(
            1,
            OcrRunConfig(
                profile=self._gemini(), api_keys=("k",), batch_size=0
            ).batch_size,
        )
        other = next(p for p in built_in_profiles() if p.request_mode == "multipart")
        self.assertEqual(
            1, OcrRunConfig(profile=other, api_keys=("k",), batch_size=4).effective_batch_size
        )

    def test_model_chain_starts_with_primary_and_skips_duplicates(self) -> None:
        profile = replace(self._gemini(), model="m-8")
        config = OcrRunConfig(
            profile=profile,
            api_keys=("k",),
            fallback_models=(" m-7 ", "m-8", "m-7", "", "m-6"),
        )
        self.assertEqual(("m-7", "m-6"), config.fallback_models)
        self.assertEqual(("m-8", "m-7", "m-6"), config.model_chain)

    def test_settings_file_round_trip_and_old_files_still_load(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "ocr_settings.json"
            store = OcrSettingsStore(path, credential_store=_MemoryCredentialStore())
            config = OcrRunConfig(
                profile=replace(
                    self._gemini(),
                    id="production-google_gemini",
                    model="m-8",
                    built_in=False,
                ),
                api_keys=("k1",),
                fallback_models=("m-7",),
                batch_size=4,
            )
            store.save(config)
            decoded = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(["m-7"], decoded["fallback_models"])
            self.assertEqual(4, decoded["batch_size"])
            self.assertEqual(config, store.load())

            del decoded["fallback_models"], decoded["batch_size"]
            path.write_text(json.dumps(decoded), encoding="utf-8")
            old = store.load()
            assert old is not None
            self.assertEqual((), old.fallback_models)
            self.assertEqual(1, old.batch_size)


class OcrSettingsStoreTest(unittest.TestCase):
    def test_api_keys_are_written_to_json_and_can_be_exported(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "ocr_settings.json"
            credential = _MemoryCredentialStore()
            store = OcrSettingsStore(path, credential_store=credential)
            profile = next(
                profile
                for profile in built_in_profiles()
                if profile.request_mode == "google_gemini"
            )
            profile = replace(
                profile,
                id="production-google_gemini",
                built_in=False,
            )
            config = OcrRunConfig(
                profile=profile,
                api_keys=("secret-key", "second-key"),
                parallelism=2,
            )

            store.save(config)
            decoded = json.loads(path.read_text(encoding="utf-8"))
            loaded = store.load()

            self.assertEqual(3, decoded["version"])
            self.assertEqual(["secret-key", "second-key"], decoded["api_keys"])
            self.assertEqual(2, decoded["parallelism"])
            self.assertEqual(5, decoded["key_limit"])
            self.assertEqual([], decoded["disabled_api_keys"])
            self.assertEqual("", credential.value)
            self.assertEqual(config, loaded)

            exported = Path(temporary) / "exported.json"
            store.export_to(exported, config)
            self.assertEqual(config, OcrSettingsStore.load_path(exported))

    def test_version_one_migrates_key_from_credential_store(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "ocr_settings.json"
            profile = next(
                profile
                for profile in built_in_profiles()
                if profile.request_mode == "google_gemini"
            )
            path.write_text(
                json.dumps({"version": 1, "profile": profile.to_dict()}),
                encoding="utf-8",
            )
            credential = _MemoryCredentialStore()
            credential.value = "legacy-key"

            loaded = OcrSettingsStore(path, credential_store=credential).load()

            assert loaded is not None
            self.assertEqual(("legacy-key",), loaded.api_keys)


if __name__ == "__main__":
    unittest.main()
