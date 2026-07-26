"""Dialog "Cấu hình OCR" gọn cho app chính.

Cho phép chọn một API profile (preset hoặc đã lưu), nhập API key phiên,
chọn model và chỉnh prompt trước khi chạy OCR trên hồ sơ. Đây không phải
trình soạn profile đầy đủ như cửa sổ Xử lý lô OCR: người dùng chỉ chọn và
dùng; model/prompt chỉnh tại đây được áp lên profile qua dataclasses.replace
và chỉ tồn tại trong phiên. API key tuyệt đối không được ghi xuống đĩa.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.ocr_lab.api_client import ModelListResult, OcrApiClient
from app.ocr_lab.models import DEFAULT_TABLE_PROMPT, ApiProfile, built_in_profiles
from app.ocr_lab.profile_store import ApiProfileStore
from app.ui.background_task import BackgroundDispatchMixin


@dataclass(frozen=True, slots=True)
class OcrRunConfig:
    """Cấu hình chạy OCR của phiên hiện tại.

    profile đã được áp model/prompt người dùng chỉnh trong dialog;
    api_key chỉ giữ trong bộ nhớ, không bao giờ được lưu.
    """

    profile: ApiProfile
    api_key: str


class OcrConfigDialog(BackgroundDispatchMixin, QDialog):
    """Dialog chọn cấu hình OCR: profile, API key phiên, model và prompt."""

    def __init__(
        self,
        profile_store: ApiProfileStore,
        api_client: OcrApiClient,
        *,
        current: OcrRunConfig | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Cấu hình OCR")
        self.setMinimumWidth(520)
        self.profile_store = profile_store
        self.api_client = api_client
        self._result_config: OcrRunConfig | None = None
        self._init_background_dispatch()
        self._models_running = False
        self._closed = False

        self.profile_combo = QComboBox()
        for profile in (*built_in_profiles(), *profile_store.list_all()):
            label = f"{profile.name} (preset)" if profile.built_in else profile.name
            self.profile_combo.addItem(label, profile)

        self.api_key = QLineEdit()
        self.api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key.setPlaceholderText("Nhập API key cho phiên này")
        self.key_hint = QLabel("API key chỉ giữ trong phiên, không được lưu")
        self.key_hint.setObjectName("mutedText")
        self.key_hint.setWordWrap(True)

        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        if self.model.lineEdit() is not None:
            self.model.lineEdit().setPlaceholderText(
                "Nhập hoặc tải danh sách model"
            )
        self.fetch_models_button = QPushButton("Tải danh sách model")
        self.fetch_models_button.setToolTip(
            "Tự suy ra endpoint /models từ profile và dùng cùng API key"
        )
        self.fetch_models_button.clicked.connect(self._fetch_models)
        model_row = QWidget()
        model_layout = QHBoxLayout(model_row)
        model_layout.setContentsMargins(0, 0, 0, 0)
        model_layout.setSpacing(6)
        model_layout.addWidget(self.model, 1)
        model_layout.addWidget(self.fetch_models_button)

        self.prompt_editor = QPlainTextEdit()
        self.prompt_editor.setMinimumHeight(180)

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.addRow("Cấu hình", self.profile_combo)
        form.addRow("API key", self.api_key)
        form.addRow("", self.key_hint)
        form.addRow("Model", model_row)
        form.addRow("Prompt", self.prompt_editor)

        self.button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        self.button_box.button(QDialogButtonBox.StandardButton.Cancel).setText("Hủy")
        self.button_box.accepted.connect(self._confirm)
        self.button_box.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.button_box)

        self.profile_combo.currentIndexChanged.connect(self._profile_changed)
        if current is not None:
            self._restore_from(current)
        else:
            self._profile_changed()

    # ------------------------------------------------------------------ API

    def result_config(self) -> OcrRunConfig | None:
        """Trả về cấu hình đã xác nhận, hoặc None nếu người dùng hủy."""
        return self._result_config

    # ------------------------------------------------------------- nội bộ

    def _selected_profile(self) -> ApiProfile:
        profile = self.profile_combo.currentData()
        if isinstance(profile, ApiProfile):
            return profile
        return built_in_profiles()[0]

    def _profile_for_run(self) -> ApiProfile:
        """Áp model/prompt người dùng chỉnh lên profile đang chọn."""
        base = self._selected_profile()
        return replace(
            base,
            model=self.model.currentText().strip(),
            prompt_text=self.prompt_editor.toPlainText().strip()
            or DEFAULT_TABLE_PROMPT,
        )

    def _profile_changed(self) -> None:
        profile = self.profile_combo.currentData()
        if not isinstance(profile, ApiProfile):
            return
        self.api_key.clear()
        self.model.clear()
        self.model.setEditText(profile.model)
        self.prompt_editor.setPlainText(profile.prompt_text or DEFAULT_TABLE_PROMPT)

    def _restore_from(self, current: OcrRunConfig) -> None:
        """Khôi phục form theo cấu hình của phiên trước."""
        index = next(
            (
                i
                for i in range(self.profile_combo.count())
                if isinstance(
                    (item := self.profile_combo.itemData(i)), ApiProfile
                )
                and item.id == current.profile.id
            ),
            -1,
        )
        if index < 0:
            # Profile đã bị xóa khỏi store: vẫn giữ lại để phiên dùng tiếp.
            self.profile_combo.addItem(current.profile.name, current.profile)
            index = self.profile_combo.count() - 1
        self.profile_combo.blockSignals(True)
        self.profile_combo.setCurrentIndex(index)
        self.profile_combo.blockSignals(False)
        self.api_key.setText(current.api_key)
        self.model.clear()
        self.model.setEditText(current.profile.model)
        self.prompt_editor.setPlainText(
            current.profile.prompt_text or DEFAULT_TABLE_PROMPT
        )

    def _drop_background_results(self) -> bool:
        # Dialog đã đóng: bỏ callback nền muộn, không đụng widget đã ẩn.
        return self._closed

    def done(self, result: int) -> None:
        self._closed = True
        super().done(result)

    def _fetch_models(self) -> None:
        """Tải danh sách model ở luồng nền để không đóng băng giao diện.

        Request /models có thể chờ tới profile.timeout_seconds (mặc định 90s)
        khi endpoint không kết nối được; chạy đồng bộ sẽ treo toàn bộ app.
        """
        if self._models_running:
            return
        profile = self._profile_for_run()
        api_key = self.api_key.text()
        previous_model = self.model.currentText().strip()
        self._models_running = True
        self.fetch_models_button.setEnabled(False)
        self.fetch_models_button.setText("Đang tải…")

        def finish() -> None:
            self._models_running = False
            self.fetch_models_button.setEnabled(True)
            self.fetch_models_button.setText("Tải danh sách model")

        def succeeded(result: object) -> None:
            finish()
            if not isinstance(result, ModelListResult) or not result.models:
                QMessageBox.warning(
                    self,
                    "Không thể tải danh sách model",
                    "API trả kết quả danh sách model không hợp lệ.",
                )
                return
            self.model.blockSignals(True)
            self.model.clear()
            self.model.addItems(list(result.models))
            if previous_model and previous_model not in result.models:
                self.model.insertItem(0, previous_model)
            selected = self.model.findText(previous_model)
            self.model.setCurrentIndex(selected if selected >= 0 else 0)
            self.model.blockSignals(False)

        def failed(message: str) -> None:
            finish()
            QMessageBox.warning(self, "Không thể tải danh sách model", message)

        self._start_background(
            lambda: self.api_client.fetch_models(profile, api_key=api_key),
            succeeded,
            failed,
        )

    def _confirm(self) -> None:
        profile = self._profile_for_run()
        missing: list[str] = []
        if not profile.endpoint.strip():
            missing.append("endpoint (profile đang chọn chưa có endpoint)")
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
            profile=profile, api_key=self.api_key.text()
        )
        self.accept()
