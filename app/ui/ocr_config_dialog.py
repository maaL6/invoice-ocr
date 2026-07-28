"""Cấu hình OCR gọn cho người dùng cuối của ứng dụng chính."""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.ocr.api_client import ModelListResult, OcrApiClient
from app.ocr.models import DEFAULT_TABLE_PROMPT, ApiProfile, built_in_profiles
from app.ocr.settings import OcrRunConfig
from app.ui.background_task import BackgroundDispatchMixin


class OcrConfigDialog(BackgroundDispatchMixin, QDialog):
    """Chọn một provider/endpoint/model; prompt được app quản lý nội bộ."""

    def __init__(
        self,
        api_client: OcrApiClient,
        *,
        current: OcrRunConfig | None = None,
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

        self.api_key = QLineEdit()
        self.api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key.setPlaceholderText("Nhập API key")
        self.show_key = QCheckBox("Hiện API key")
        self.show_key.toggled.connect(
            lambda shown: self.api_key.setEchoMode(
                QLineEdit.EchoMode.Normal if shown else QLineEdit.EchoMode.Password
            )
        )
        key_row = QWidget()
        key_layout = QHBoxLayout(key_row)
        key_layout.setContentsMargins(0, 0, 0, 0)
        key_layout.setSpacing(8)
        key_layout.addWidget(self.api_key, 1)
        key_layout.addWidget(self.show_key)
        self.key_hint = QLabel(
            "API key được lưu trong Windows Credential Manager, không ghi vào file cấu hình."
        )
        self.key_hint.setObjectName("mutedText")
        self.key_hint.setWordWrap(True)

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

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.addRow("Nhà cung cấp", self.provider_combo)
        form.addRow("Endpoint", self.endpoint)
        form.addRow("Model", model_row)
        form.addRow("API key", key_row)
        form.addRow("", self.key_hint)
        form.addRow("Timeout", self.timeout_seconds)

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

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(note)
        layout.addWidget(self.button_box)

        self.provider_combo.currentIndexChanged.connect(self._profile_changed)
        if current is None:
            self._profile_changed()
        else:
            self._restore_from(current)

    def result_config(self) -> OcrRunConfig | None:
        return self._result_config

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
        self.api_key.setText(current.api_key)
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
        if not profile.endpoint or not self.api_key.text().strip():
            QMessageBox.warning(
                self,
                "Thiếu cấu hình",
                "Hãy nhập endpoint và API key trước khi kiểm tra kết nối.",
            )
            return
        api_key = self.api_key.text().strip()
        previous_model = self.model.currentText().strip()
        self._models_running = True
        self.test_connection_button.setEnabled(False)
        self.test_connection_button.setText("Đang kiểm tra…")

        def finish() -> None:
            self._models_running = False
            self.test_connection_button.setEnabled(True)
            self.test_connection_button.setText("Kiểm tra kết nối")

        def succeeded(result: object) -> None:
            finish()
            if not isinstance(result, ModelListResult) or not result.models:
                QMessageBox.warning(
                    self,
                    "Không thể kiểm tra kết nối",
                    "API phản hồi nhưng không trả danh sách model hợp lệ.",
                )
                return
            self.model.clear()
            self.model.addItems(list(result.models))
            if previous_model and previous_model not in result.models:
                self.model.insertItem(0, previous_model)
            selected = self.model.findText(previous_model)
            self.model.setCurrentIndex(selected if selected >= 0 else 0)
            QMessageBox.information(
                self,
                "Kết nối thành công",
                f"Đã kết nối và nhận {len(result.models)} model.",
            )

        def failed(message: str) -> None:
            finish()
            QMessageBox.warning(self, "Không thể kết nối OCR", message)

        self._start_background(
            lambda: self.api_client.fetch_models(profile, api_key=api_key),
            succeeded,
            failed,
        )

    def _confirm(self) -> None:
        profile = self._profile_for_run()
        missing: list[str] = []
        if not profile.endpoint:
            missing.append("endpoint")
        if not profile.model:
            missing.append("model")
        if not self.api_key.text().strip():
            missing.append("API key")
        if missing:
            QMessageBox.warning(
                self,
                "Thiếu thông tin cấu hình OCR",
                "Cần bổ sung: " + ", ".join(missing) + ".",
            )
            return
        self._result_config = OcrRunConfig(
            profile=profile,
            api_key=self.api_key.text().strip(),
        )
        self.accept()


__all__ = ["OcrConfigDialog", "OcrRunConfig"]
