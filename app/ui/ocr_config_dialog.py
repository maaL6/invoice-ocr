"""Cấu hình OCR gọn cho người dùng cuối của ứng dụng chính."""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.ocr.api_client import MAX_BATCH_IMAGES, ModelListResult, OcrApiClient
from app.ocr.models import DEFAULT_TABLE_PROMPT, ApiProfile, built_in_profiles
from app.ocr.settings import OcrRunConfig, OcrSettingsStore, SessionCredentialStore
from app.ui.ui_settings import LAYOUT_AUTO, LAYOUT_MODES, normalize_layout_mode
from app.ui.background_task import BackgroundDispatchMixin
from app.ui.screen_fit import fit_to_screen


# Thử với 3 model này trên ảnh thật: đọc đúng số lượng, nhanh hơn các lựa chọn
# còn lại (2.5-flash đã bị 404, bản -pro bị hạn mức 0 ở gói free).
DEFAULT_FALLBACK_MODELS = ("gemini-3.7-flash", "gemini-3.6-flash")


class _ApiKeysEdit(QPlainTextEdit):
    """Ô nhiều dòng có API tương thích QLineEdit cho các test/tích hợp cũ."""

    def setText(self, value: str) -> None:
        self.setPlainText(value)

    def text(self) -> str:
        return self.toPlainText()


class OcrConfigDialog(BackgroundDispatchMixin, QDialog):
    """Chọn một provider/endpoint/model; prompt được app quản lý nội bộ."""

    def __init__(
        self,
        api_client: OcrApiClient,
        *,
        current: OcrRunConfig | None = None,
        layout_mode: str = LAYOUT_AUTO,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Cấu hình OCR")
        self.setMinimumWidth(560)
        self.api_client = api_client
        self._result_config: OcrRunConfig | None = None
        self._init_background_dispatch()
        self._models_running = False
        self._closed = False

        self.provider_combo = QComboBox()
        for profile in built_in_profiles():
            self.provider_combo.addItem(profile.name, profile)

        self.endpoint = QLineEdit()
        self.endpoint.setPlaceholderText("https://api.example.com/v1/chat/completions")

        self.api_key = _ApiKeysEdit()
        self.api_key.setPlaceholderText("Mỗi dòng một API key")
        self.api_key.setMaximumHeight(104)
        self.key_hint = QLabel(
            "Mỗi dòng một API key, lưu trực tiếp trong file JSON. "
            "Key có dấu * ở đầu đã bị loại; xóa dấu * để bật lại. "
            "Khi một key trong nhóm lỗi, key dự phòng kế tiếp sẽ thế chỗ."
        )
        self.key_hint.setObjectName("mutedText")
        self.key_hint.setWordWrap(True)

        self.import_button = QPushButton("Nhập cấu hình…")
        self.import_button.setObjectName("subtleButton")
        self.import_button.clicked.connect(self._import_settings)
        self.export_button = QPushButton("Xuất cấu hình…")
        self.export_button.setObjectName("subtleButton")
        self.export_button.clicked.connect(self._export_settings)
        settings_buttons = QWidget()
        settings_buttons_layout = QHBoxLayout(settings_buttons)
        settings_buttons_layout.setContentsMargins(0, 0, 0, 0)
        settings_buttons_layout.setSpacing(8)
        settings_buttons_layout.addWidget(self.import_button)
        settings_buttons_layout.addWidget(self.export_button)
        settings_buttons_layout.addStretch(1)

        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        if self.model.lineEdit() is not None:
            self.model.lineEdit().setPlaceholderText("Tên model OCR")

        self.test_connection_button = QPushButton("Kiểm tra kết nối")
        self.test_connection_button.clicked.connect(self._fetch_models)
        model_row = QWidget()
        model_layout = QHBoxLayout(model_row)
        model_layout.setContentsMargins(0, 0, 0, 0)
        model_layout.setSpacing(6)
        model_layout.addWidget(self.model, 1)
        model_layout.addWidget(self.test_connection_button)

        self.timeout_seconds = QSpinBox()
        self.timeout_seconds.setRange(5, 600)
        self.timeout_seconds.setSuffix(" giây")

        self.parallelism = QSpinBox()
        self.parallelism.setRange(1, 32)
        self.parallelism.setValue(3)
        self.parallelism.setSuffix(" ảnh")

        self.key_limit = QSpinBox()
        self.key_limit.setRange(1, 9999)
        self.key_limit.setValue(5)
        self.key_limit.setSuffix(" key")

        parallel_row = QWidget()
        parallel_layout = QHBoxLayout(parallel_row)
        parallel_layout.setContentsMargins(0, 0, 0, 0)
        parallel_layout.setSpacing(8)
        parallel_layout.addWidget(self.parallelism)
        parallel_layout.addWidget(QLabel("với nhóm"))
        parallel_layout.addWidget(self.key_limit)
        parallel_layout.addStretch(1)

        self.fallback_models = QPlainTextEdit()
        self.fallback_models.setPlaceholderText("Mỗi dòng một model, theo thứ tự ưu tiên")
        self.fallback_models.setMaximumHeight(64)
        self.fallback_hint = QLabel(
            "Khi model chính quá tải (503) hoặc không còn dùng được (404), app tự "
            "chuyển sang model này, rồi thử lại model chính sau vài phút. Ảnh do model "
            "dự phòng đọc được ghi chú trong kết quả."
        )
        self.fallback_hint.setObjectName("mutedText")
        self.fallback_hint.setWordWrap(True)

        self.batch_size = QSpinBox()
        self.batch_size.setRange(1, MAX_BATCH_IMAGES)
        self.batch_size.setValue(MAX_BATCH_IMAGES)
        self.batch_size.setSuffix(" ảnh/request")
        self.batch_hint = QLabel(
            "Chỉ áp dụng cho Google AI (Gemini). Gộp 2–4 ảnh mỗi request để giảm số lượt "
            "gọi; nhóm nhiều hơn dễ mất dòng và chạy lâu."
        )
        self.batch_hint.setObjectName("mutedText")
        self.batch_hint.setWordWrap(True)

        self.layout_mode_combo = QComboBox()
        for mode, label in LAYOUT_MODES:
            self.layout_mode_combo.addItem(label, mode)
        self.layout_mode_combo.setCurrentIndex(
            max(0, self.layout_mode_combo.findData(normalize_layout_mode(layout_mode)))
        )
        self.layout_mode_hint = QLabel(
            "Chế độ gọn thu nhỏ thanh bên, rút gọn tiêu đề và co các cột bảng cho vừa "
            "màn hình nhỏ. Tự động: chỉ gọn khi cửa sổ hẹp."
        )
        self.layout_mode_hint.setObjectName("mutedText")
        self.layout_mode_hint.setWordWrap(True)

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.addRow("Nhà cung cấp", self.provider_combo)
        form.addRow("Endpoint", self.endpoint)
        form.addRow("Model", model_row)
        form.addRow("Model dự phòng", self.fallback_models)
        form.addRow("", self.fallback_hint)
        form.addRow("API keys", self.api_key)
        form.addRow("", self.key_hint)
        form.addRow("", settings_buttons)
        form.addRow("Xử lý song song", parallel_row)
        form.addRow("Gộp ảnh", self.batch_size)
        form.addRow("", self.batch_hint)
        form.addRow("Timeout", self.timeout_seconds)
        form.addRow("Giao diện", self.layout_mode_combo)
        form.addRow("", self.layout_mode_hint)

        note = QLabel(
            "Prompt và định dạng kết quả do ứng dụng quản lý để mọi lần OCR trả về cùng cấu trúc."
        )
        note.setObjectName("mutedText")
        note.setWordWrap(True)

        self.button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        self.button_box.button(QDialogButtonBox.StandardButton.Save).setText("Lưu")
        self.button_box.button(QDialogButtonBox.StandardButton.Cancel).setText("Hủy")
        self.button_box.accepted.connect(self._confirm)
        self.button_box.rejected.connect(self.reject)

        # Form cuộn được để nút Lưu/Hủy luôn hiện trên màn hình nhỏ.
        form_panel = QWidget()
        form_panel.setLayout(form)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(form_panel)

        layout = QVBoxLayout(self)
        layout.addWidget(scroll, 1)
        layout.addWidget(note)
        layout.addWidget(self.button_box)
        fit_to_screen(self, 600, 680)

        self.provider_combo.currentIndexChanged.connect(self._profile_changed)
        if current is None:
            self._profile_changed()
        else:
            self._restore_from(current)

    def result_config(self) -> OcrRunConfig | None:
        return self._result_config

    def layout_mode(self) -> str:
        return normalize_layout_mode(self.layout_mode_combo.currentData())

    def _selected_profile(self) -> ApiProfile:
        profile = self.provider_combo.currentData()
        if isinstance(profile, ApiProfile):
            return profile
        return built_in_profiles()[0]

    def _profile_for_run(self) -> ApiProfile:
        base = self._selected_profile()
        return replace(
            base,
            id=f"production-{base.request_mode}",
            name=base.name,
            endpoint=self.endpoint.text().strip(),
            model=self.model.currentText().strip(),
            prompt_text=DEFAULT_TABLE_PROMPT,
            timeout_seconds=self.timeout_seconds.value(),
            built_in=False,
        )

    def _profile_changed(self) -> None:
        profile = self._selected_profile()
        self.endpoint.setText(profile.endpoint)
        self.model.clear()
        self.model.setEditText(profile.model)
        self.timeout_seconds.setValue(profile.timeout_seconds)
        if (
            profile.request_mode == "google_gemini"
            and not self.fallback_models.toPlainText().strip()
        ):
            self.fallback_models.setPlainText("\n".join(DEFAULT_FALLBACK_MODELS))

    def _api_key_entries(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        keys: list[str] = []
        disabled: set[str] = set()
        for raw_line in self.api_key.toPlainText().splitlines():
            line = raw_line.strip()
            marked_disabled = line.startswith("*")
            value = line.removeprefix("*").strip()
            if not value:
                continue
            if value not in keys:
                keys.append(value)
            if marked_disabled:
                disabled.add(value)
            else:
                disabled.discard(value)
        return tuple(keys), tuple(value for value in keys if value in disabled)

    def _api_keys(self) -> tuple[str, ...]:
        keys, disabled = self._api_key_entries()
        disabled_set = set(disabled)
        return tuple(value for value in keys if value not in disabled_set)

    def _restore_from(self, current: OcrRunConfig) -> None:
        index = next(
            (
                i
                for i in range(self.provider_combo.count())
                if isinstance(self.provider_combo.itemData(i), ApiProfile)
                and self.provider_combo.itemData(i).request_mode
                == current.profile.request_mode
            ),
            0,
        )
        self.provider_combo.blockSignals(True)
        self.provider_combo.setCurrentIndex(index)
        self.provider_combo.blockSignals(False)
        self.endpoint.setText(current.profile.endpoint)
        self.model.setEditText(current.profile.model)
        disabled = set(current.disabled_api_keys)
        self.api_key.setPlainText(
            "\n".join(
                f"* {value}" if value in disabled else value
                for value in current.api_keys
            )
        )
        self.fallback_models.setPlainText("\n".join(current.fallback_models))
        self.batch_size.setValue(current.batch_size)
        self.parallelism.setValue(current.parallelism)
        self.key_limit.setValue(current.key_limit)
        self.timeout_seconds.setValue(current.profile.timeout_seconds)

    def _drop_background_results(self) -> bool:
        return self._closed

    def done(self, result: int) -> None:
        self._closed = True
        super().done(result)

    def _fetch_models(self) -> None:
        if self._models_running:
            return
        profile = self._profile_for_run()
        api_keys = self._api_keys()
        if not profile.endpoint or not api_keys:
            QMessageBox.warning(
                self,
                "Thiếu cấu hình",
                "Hãy nhập endpoint và ít nhất một API key trước khi kiểm tra kết nối.",
            )
            return
        previous_model = self.model.currentText().strip()
        self._models_running = True
        self.test_connection_button.setEnabled(False)
        self.test_connection_button.setText(f"Đang kiểm tra {len(api_keys)} key…")

        def finish() -> None:
            self._models_running = False
            self.test_connection_button.setEnabled(True)
            self.test_connection_button.setText("Kiểm tra kết nối")

        def work() -> object:
            results: list[ModelListResult] = []
            errors: list[tuple[str, str]] = []
            for index, api_key in enumerate(api_keys, start=1):
                try:
                    results.append(self.api_client.fetch_models(profile, api_key=api_key))
                except Exception as error:
                    errors.append((api_key, f"Key {index}: {error}"))
            return results, errors

        def succeeded(result: object) -> None:
            finish()
            if (
                not isinstance(result, tuple)
                or len(result) != 2
                or not isinstance(result[0], list)
                or not isinstance(result[1], list)
            ):
                QMessageBox.warning(
                    self, "Không thể kiểm tra kết nối", "Kết quả kiểm tra không hợp lệ."
                )
                return
            results, errors = result
            if errors:
                all_keys, already_disabled = self._api_key_entries()
                disabled = set(already_disabled)
                disabled.update(str(value[0]) for value in errors)
                self.api_key.setPlainText(
                    "\n".join(
                        f"* {value}" if value in disabled else value
                        for value in all_keys
                    )
                )
            error_messages = [str(value[1]) for value in errors]
            valid_results = [item for item in results if isinstance(item, ModelListResult)]
            if not valid_results:
                QMessageBox.warning(
                    self,
                    "Không thể kiểm tra kết nối",
                    "\n".join(error_messages[:8])
                    or "Không API key nào trả danh sách model hợp lệ.",
                )
                return
            models = tuple(
                dict.fromkeys(
                    model_id
                    for item in valid_results
                    for model_id in item.models
                )
            )
            self.model.clear()
            self.model.addItems(list(models))
            if previous_model and previous_model not in models:
                self.model.insertItem(0, previous_model)
            selected = self.model.findText(previous_model)
            self.model.setCurrentIndex(selected if selected >= 0 else 0)
            suffix = f", {len(errors)} key lỗi" if errors else ""
            QMessageBox.information(
                self,
                "Kết nối thành công",
                f"Đã kiểm tra {len(valid_results)}/{len(api_keys)} API key"
                f" và nhận {len(models)} model{suffix}.",
            )

        def failed(message: str) -> None:
            finish()
            QMessageBox.warning(self, "Không thể kết nối OCR", message)

        self._start_background(
            work,
            succeeded,
            failed,
        )

    def _config_from_form(self) -> OcrRunConfig | None:
        profile = self._profile_for_run()
        api_keys, disabled_api_keys = self._api_key_entries()
        missing: list[str] = []
        if not profile.endpoint:
            missing.append("endpoint")
        if not profile.model:
            missing.append("model")
        if not self._api_keys():
            missing.append("API key")
        if missing:
            QMessageBox.warning(
                self,
                "Thiếu thông tin cấu hình OCR",
                "Cần bổ sung: " + ", ".join(missing) + ".",
            )
            return None
        return OcrRunConfig(
            profile=profile,
            api_keys=api_keys,
            disabled_api_keys=disabled_api_keys,
            parallelism=self.parallelism.value(),
            key_limit=self.key_limit.value(),
            fallback_models=tuple(self.fallback_models.toPlainText().splitlines()),
            batch_size=self.batch_size.value(),
        )

    def _import_settings(self) -> None:
        path, _selected_filter = QFileDialog.getOpenFileName(
            self,
            "Nhập cấu hình OCR",
            "",
            "JSON (*.json);;Tất cả tệp (*)",
        )
        if not path:
            return
        config = OcrSettingsStore.load_path(path)
        if config is None:
            QMessageBox.warning(
                self, "Không thể nhập cấu hình", "File JSON không đúng định dạng cấu hình OCR."
            )
            return
        self._restore_from(config)
        QMessageBox.information(
            self,
            "Đã nhập cấu hình",
            f"Đã nhập {len(config.api_keys)} API key từ file JSON.",
        )

    def _export_settings(self) -> None:
        config = self._config_from_form()
        if config is None:
            return
        path, _selected_filter = QFileDialog.getSaveFileName(
            self,
            "Xuất cấu hình OCR",
            "ocr_settings.json",
            "JSON (*.json);;Tất cả tệp (*)",
        )
        if not path:
            return
        try:
            OcrSettingsStore(
                path, credential_store=SessionCredentialStore()
            ).save(config)
        except Exception as error:
            QMessageBox.warning(self, "Không thể xuất cấu hình", str(error))
            return
        QMessageBox.information(
            self,
            "Đã xuất cấu hình",
            f"Đã xuất {len(config.api_keys)} API key vào:\n{path}",
        )

    def _confirm(self) -> None:
        config = self._config_from_form()
        if config is None:
            return
        self._result_config = config
        self.accept()


__all__ = ["OcrConfigDialog", "OcrRunConfig"]
