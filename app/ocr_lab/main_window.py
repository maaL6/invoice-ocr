from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QSize, QThreadPool, Qt
from PySide6.QtGui import QCloseEvent, QDragEnterEvent, QDropEvent, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.ocr_lab.api_client import ModelListResult, OcrApiClient, OcrRunResult
from app.ocr_lab.models import (
    DEFAULT_TABLE_PROMPT,
    OCR_TABLE_FIELDS,
    ApiProfile,
    OcrTableResult,
    built_in_profiles,
)
from app.ocr_lab.profile_store import ApiProfileStore
from app.services.image_processing import (
    SUPPORTED_IMAGE_EXTENSIONS,
    ImageEditRecipe,
    ImageProcessor,
)
from app.ui.background_task import BackgroundTask
from app.ui.image_viewer import ImageViewer


@dataclass(slots=True)
class LabImage:
    id: str
    path: Path
    recipe: ImageEditRecipe = field(default_factory=ImageEditRecipe)


class OcrLabWindow(QMainWindow):
    def __init__(
        self,
        profile_store: ApiProfileStore,
        api_client: OcrApiClient | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.profile_store = profile_store
        self.api_client = api_client or OcrApiClient()
        self.processor = ImageProcessor()
        self._selected_image: LabImage | None = None
        self._editing_image: LabImage | None = None
        self._edit_recipe = ImageEditRecipe()
        self._preview_generation = 0
        self._ocr_running = False
        self._models_running = False
        self._closing = False
        self._thread_pool = QThreadPool.globalInstance()
        self._background_tasks: dict[str, BackgroundTask] = {}
        self._background_callbacks: dict[
            str, tuple[Callable[[object], None], Callable[[str], None]]
        ] = {}

        self.setWindowTitle("OCR API Lab — Bảng vật tư")
        self.setMinimumSize(1200, 720)
        self.resize(1580, 920)
        self.setAcceptDrops(True)

        self.image_list = QListWidget()
        self.image_list.setObjectName("imageList")
        self.image_list.setIconSize(QSize(72, 58))
        self.image_list.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.image_list.currentItemChanged.connect(self._image_selected)

        self.add_image_button = QPushButton("+ Thêm ảnh")
        self.add_image_button.clicked.connect(self._choose_images)
        self.remove_image_button = QPushButton("Bỏ ảnh")
        self.remove_image_button.setObjectName("subtleButton")
        self.remove_image_button.clicked.connect(self._remove_selected_image)

        self.image_viewer = ImageViewer(
            title="Ảnh gửi OCR",
            empty_caption="Thêm hoặc kéo ảnh vào để bắt đầu",
            show_ocr_controls=False,
        )
        self.image_viewer.edit_requested.connect(self._begin_image_edit)
        self.image_viewer.rotation_requested.connect(self._rotate_image_edit)
        self.image_viewer.crop_toggled.connect(self._toggle_crop_edit)
        self.image_viewer.detect_requested.connect(self._detect_document)
        self.image_viewer.preset_changed.connect(self._change_image_preset)
        self.image_viewer.compare_toggled.connect(self._compare_original)
        self.image_viewer.save_edit_requested.connect(self._save_image_edit)
        self.image_viewer.cancel_edit_requested.connect(self._cancel_image_edit)
        self.image_viewer.reset_edit_requested.connect(self._reset_image_edit)

        self.result_table = QTableWidget(0, len(OCR_TABLE_FIELDS))
        self.result_table.setObjectName("ocrResultTable")
        self.result_table.setHorizontalHeaderLabels(
            [label for _key, label in OCR_TABLE_FIELDS]
        )
        self.result_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.result_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.result_table.setAlternatingRowColors(True)
        self.result_table.verticalHeader().setVisible(False)
        result_header = self.result_table.horizontalHeader()
        result_header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        result_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)

        self.canonical_view = QPlainTextEdit()
        self.canonical_view.setReadOnly(True)
        self.canonical_view.setPlaceholderText("JSON chuẩn sẽ xuất hiện tại đây.")
        self.raw_view = QPlainTextEdit()
        self.raw_view.setReadOnly(True)
        self.raw_view.setPlaceholderText("Phản hồi nguyên bản từ API sẽ xuất hiện tại đây.")

        self.result_tabs = QTabWidget()
        self.result_tabs.addTab(self.result_table, "Bảng chuẩn")
        self.result_tabs.addTab(self.canonical_view, "JSON chuẩn")
        self.result_tabs.addTab(self.raw_view, "Response gốc")

        self.result_status = QLabel("Chưa chạy OCR")
        self.result_status.setObjectName("mutedText")
        self.copy_json_button = QPushButton("Sao chép JSON")
        self.copy_json_button.setObjectName("subtleButton")
        self.copy_json_button.clicked.connect(self._copy_canonical_json)
        self.copy_json_button.setEnabled(False)

        result_header_layout = QHBoxLayout()
        result_header_layout.addWidget(QLabel("Kết quả bảng vật tư"))
        result_header_layout.addStretch(1)
        result_header_layout.addWidget(self.result_status)
        result_header_layout.addWidget(self.copy_json_button)

        result_panel = QFrame()
        result_panel.setObjectName("panel")
        result_layout = QVBoxLayout(result_panel)
        result_layout.setContentsMargins(12, 12, 12, 12)
        result_layout.addLayout(result_header_layout)
        result_layout.addWidget(self.result_tabs)

        content_splitter = QSplitter(Qt.Orientation.Vertical)
        content_splitter.setChildrenCollapsible(False)
        content_splitter.addWidget(self.image_viewer)
        content_splitter.addWidget(result_panel)
        content_splitter.setSizes([510, 330])
        content_splitter.setStretchFactor(0, 3)
        content_splitter.setStretchFactor(1, 2)

        main_splitter = QSplitter(Qt.Orientation.Horizontal)
        main_splitter.setChildrenCollapsible(False)
        main_splitter.addWidget(self._build_image_sidebar())
        main_splitter.addWidget(content_splitter)
        main_splitter.addWidget(self._build_api_panel())
        main_splitter.setSizes([220, 900, 440])
        main_splitter.setStretchFactor(0, 0)
        main_splitter.setStretchFactor(1, 1)
        main_splitter.setStretchFactor(2, 0)
        self.setCentralWidget(main_splitter)

        self.statusBar().showMessage(
            "Sẵn sàng — API key chỉ được giữ trong phiên hiện tại"
        )
        self._refresh_profiles()

    def _build_image_sidebar(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("sidebar")
        panel.setMinimumWidth(190)
        panel.setMaximumWidth(330)

        title = QLabel("Ảnh thử nghiệm")
        title.setObjectName("panelTitle")
        hint = QLabel("Kéo-thả ảnh hoặc chọn từ máy.\nẢnh gốc không bị thay đổi.")
        hint.setObjectName("mutedText")
        hint.setWordWrap(True)

        buttons = QHBoxLayout()
        buttons.addWidget(self.add_image_button)
        buttons.addWidget(self.remove_image_button)

        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 16, 14, 14)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addSpacing(6)
        layout.addWidget(self.image_list, 1)
        layout.addLayout(buttons)
        return panel

    def _build_api_panel(self) -> QScrollArea:
        panel = QFrame()
        panel.setObjectName("panel")
        panel.setMinimumWidth(390)
        panel.setMaximumWidth(520)

        title = QLabel("Cấu hình OCR API")
        title.setObjectName("panelTitle")
        scope_hint = QLabel(
            "Chọn loại API, nhập endpoint và API key. Schema bảng vật tư và "
            "cách xác thực được preset xử lý tự động."
        )
        scope_hint.setObjectName("mutedText")
        scope_hint.setWordWrap(True)

        self.profile_combo = QComboBox()
        self.profile_combo.currentIndexChanged.connect(self._profile_changed)
        self.profile_name = QLineEdit()
        self.profile_name.setPlaceholderText("Tên cấu hình")

        self.request_mode = QComboBox()
        self.request_mode.addItem("OpenAI-compatible Vision", "openai_compatible")
        self.request_mode.addItem("Google AI (Gemini)", "google_gemini")
        self.request_mode.addItem("Multipart/form-data", "multipart")
        self.request_mode.addItem("JSON chứa ảnh Base64", "json_base64")
        self.request_mode.currentIndexChanged.connect(self._update_mode_fields)

        self.endpoint = QLineEdit()
        self.endpoint.setPlaceholderText("https://…")
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        if self.model.lineEdit() is not None:
            self.model.lineEdit().setPlaceholderText(
                "Nhập hoặc lấy danh sách model"
            )
        self.fetch_models_button = QPushButton("Lấy model")
        self.fetch_models_button.setObjectName("subtleButton")
        self.fetch_models_button.setToolTip(
            "Tự suy ra endpoint /models và dùng cùng API key"
        )
        self.fetch_models_button.clicked.connect(self._fetch_models)
        model_row = QWidget()
        model_layout = QHBoxLayout(model_row)
        model_layout.setContentsMargins(0, 0, 0, 0)
        model_layout.setSpacing(6)
        model_layout.addWidget(self.model, 1)
        model_layout.addWidget(self.fetch_models_button)
        self.api_key = QLineEdit()
        self.api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key.setPlaceholderText("Không được lưu vào profile")

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.addRow("Cấu hình", self.profile_combo)
        form.addRow("Tên để lưu", self.profile_name)
        form.addRow("Loại API", self.request_mode)
        form.addRow("Endpoint", self.endpoint)
        form.addRow("API key", self.api_key)
        form.addRow("Model", model_row)

        self.prompt_toggle = QPushButton("Hiện prompt OCR")
        self.prompt_toggle.setObjectName("subtleButton")
        self.prompt_toggle.setCheckable(True)
        self.prompt_toggle.toggled.connect(self._toggle_prompt_panel)
        self.prompt_role = QComboBox()
        self.prompt_role.addItem("System prompt (khuyên dùng)", "system")
        self.prompt_role.addItem("User prompt", "user")
        self.prompt_editor = QPlainTextEdit(DEFAULT_TABLE_PROMPT)
        self.prompt_editor.setMinimumHeight(230)
        self.prompt_panel = QWidget()
        prompt_layout = QFormLayout(self.prompt_panel)
        prompt_layout.setContentsMargins(0, 0, 0, 0)
        prompt_layout.addRow("Vai trò", self.prompt_role)
        prompt_layout.addRow("Nội dung", self.prompt_editor)
        self.prompt_panel.setVisible(False)

        self.save_profile_button = QPushButton("Lưu profile")
        self.save_profile_button.setObjectName("subtleButton")
        self.save_profile_button.clicked.connect(self._save_profile)
        self.delete_profile_button = QPushButton("Xóa profile")
        self.delete_profile_button.setObjectName("subtleButton")
        self.delete_profile_button.clicked.connect(self._delete_profile)
        profile_buttons = QHBoxLayout()
        profile_buttons.addWidget(self.save_profile_button)
        profile_buttons.addWidget(self.delete_profile_button)

        key_hint = QLabel(
            "API key chỉ tồn tại trong phiên hiện tại và không được lưu cùng "
            "profile."
        )
        key_hint.setObjectName("mutedText")
        key_hint.setWordWrap(True)

        self.run_ocr_button = QPushButton("Chạy OCR với ảnh đã chỉnh")
        self.run_ocr_button.setObjectName("ocrButton")
        self.run_ocr_button.clicked.connect(self._run_ocr)
        request_status_title = QLabel("Trạng thái request")
        request_status_title.setObjectName("sectionTitle")
        self.request_status = QLabel("Chưa gửi request")
        self.request_status.setObjectName("requestStatus")
        self.request_status.setWordWrap(True)
        self.request_status.setProperty("state", "idle")

        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 16, 14, 16)
        layout.addWidget(title)
        layout.addWidget(scope_hint)
        layout.addSpacing(8)
        layout.addLayout(form)
        layout.addWidget(self.prompt_toggle)
        layout.addWidget(self.prompt_panel)
        layout.addLayout(profile_buttons)
        layout.addWidget(key_hint)
        layout.addSpacing(4)
        layout.addWidget(self.run_ocr_button)
        layout.addSpacing(10)
        layout.addWidget(request_status_title)
        layout.addWidget(self.request_status)
        layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setObjectName("apiScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(panel)
        scroll.setMinimumWidth(400)
        scroll.setMaximumWidth(520)
        return scroll

    def _refresh_profiles(self, selected_id: str | None = None) -> None:
        profiles = [*built_in_profiles(), *self.profile_store.list_all()]
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        selected_index = 0
        for index, profile in enumerate(profiles):
            label = (
                f"{profile.name} (preset)" if profile.built_in else profile.name
            )
            self.profile_combo.addItem(label, profile)
            if profile.id == selected_id:
                selected_index = index
        self.profile_combo.setCurrentIndex(selected_index)
        self.profile_combo.blockSignals(False)
        self._profile_changed()

    def _profile_changed(self) -> None:
        profile = self.profile_combo.currentData()
        if not isinstance(profile, ApiProfile):
            return
        self.api_key.clear()
        self.profile_name.setText(profile.name)
        mode_index = self.request_mode.findData(profile.request_mode)
        self.request_mode.setCurrentIndex(max(0, mode_index))
        self.endpoint.setText(profile.endpoint)
        self.model.clear()
        self.model.setEditText(profile.model)
        prompt_role_index = self.prompt_role.findData(profile.prompt_role)
        self.prompt_role.setCurrentIndex(max(0, prompt_role_index))
        self.prompt_editor.setPlainText(profile.prompt_text)
        self.delete_profile_button.setEnabled(not profile.built_in)
        self._update_mode_fields()

    def _toggle_prompt_panel(self, visible: bool) -> None:
        self.prompt_panel.setVisible(visible)
        self.prompt_toggle.setText(
            "Ẩn prompt OCR" if visible else "Hiện prompt OCR"
        )

    def _update_mode_fields(self) -> None:
        mode = str(self.request_mode.currentData())
        self.model.setEnabled(True)
        can_fetch_models = mode in {"openai_compatible", "google_gemini"}
        self.fetch_models_button.setEnabled(
            can_fetch_models
            and not self._models_running
            and not self._ocr_running
        )
        self.fetch_models_button.setToolTip(
            "Tự suy ra endpoint /models và dùng cùng API key"
            if can_fetch_models
            else "Loại API này không có chuẩn chung để lấy model"
        )
        supports_prompt_role = mode in {"openai_compatible", "google_gemini"}
        self.prompt_role.setEnabled(supports_prompt_role)
        self.prompt_role.setToolTip(
            ""
            if supports_prompt_role
            else "Multipart và Base64 gửi prompt trong trường dữ liệu, không có role."
        )

    def _profile_from_form(self, *, profile_id: str | None = None) -> ApiProfile:
        name = self.profile_name.text().strip()
        if not name:
            raise ValueError("Cần nhập tên profile.")
        mode = str(self.request_mode.currentData())
        current = self.profile_combo.currentData()
        if isinstance(current, ApiProfile) and current.request_mode == mode:
            base = current
        else:
            base = next(
                profile
                for profile in built_in_profiles()
                if profile.request_mode == mode
            )
        return ApiProfile(
            id=profile_id or str(uuid4()),
            name=name,
            request_mode=mode,
            endpoint=self.endpoint.text().strip(),
            model=self.model.currentText().strip(),
            prompt_role=str(self.prompt_role.currentData()),
            prompt_text=self.prompt_editor.toPlainText().strip()
            or DEFAULT_TABLE_PROMPT,
            api_key_header=base.api_key_header,
            api_key_prefix=base.api_key_prefix,
            image_field=base.image_field,
            prompt_field=base.prompt_field,
            response_path=base.response_path,
            timeout_seconds=base.timeout_seconds,
            extra_headers=base.extra_headers,
            extra_body=base.extra_body,
        )

    def _fetch_models(self) -> None:
        if self._models_running or self._ocr_running:
            return
        try:
            profile = self._profile_from_form(
                profile_id=(
                    current.id
                    if isinstance(
                        (current := self.profile_combo.currentData()), ApiProfile
                    )
                    else None
                )
            )
        except Exception as error:
            QMessageBox.warning(self, "Cấu hình API chưa hợp lệ", str(error))
            return

        previous_model = self.model.currentText().strip()
        api_key = self.api_key.text()
        self._models_running = True
        self.fetch_models_button.setEnabled(False)
        self.result_status.setText("Đang lấy danh sách model…")
        self._set_request_status("GET models • Đang gửi…", "processing")
        self.statusBar().showMessage("Đang gọi endpoint models…")

        def succeeded(result: object) -> None:
            self._models_running = False
            self.fetch_models_button.setEnabled(not self._ocr_running)
            if not isinstance(result, ModelListResult):
                QMessageBox.warning(
                    self,
                    "Không thể lấy model",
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
            self.result_status.setText(
                f"Đã lấy {len(result.models)} model • {result.elapsed_ms} ms"
            )
            self._set_request_status(
                f"GET models • HTTP {result.status_code} • "
                f"{result.elapsed_ms} ms • {len(result.models)} model",
                "success",
            )
            self.statusBar().showMessage(
                f"Đã lấy {len(result.models)} model từ {result.endpoint}", 5000
            )

        def failed(message: str) -> None:
            self._models_running = False
            self.fetch_models_button.setEnabled(not self._ocr_running)
            self.result_status.setText("Không thể lấy danh sách model")
            self._set_request_status(
                f"GET models • Thất bại\n{message}",
                "error",
            )
            QMessageBox.warning(self, "Không thể lấy model", message)
            self.statusBar().showMessage(
                f"Không thể lấy model: {message}", 7000
            )

        self._start_background(
            lambda: self.api_client.fetch_models(profile, api_key=api_key),
            succeeded,
            failed,
        )

    def _save_profile(self) -> None:
        current = self.profile_combo.currentData()
        session_api_key = self.api_key.text()
        profile_id = (
            current.id
            if isinstance(current, ApiProfile) and not current.built_in
            else None
        )
        try:
            profile = self._profile_from_form(profile_id=profile_id)
            self.profile_store.save(profile)
        except Exception as error:
            QMessageBox.warning(self, "Không thể lưu profile", str(error))
            return
        self._refresh_profiles(profile.id)
        self.api_key.setText(session_api_key)
        self.statusBar().showMessage(
            "Đã lưu profile; API key không được lưu", 4000
        )

    def _delete_profile(self) -> None:
        current = self.profile_combo.currentData()
        if not isinstance(current, ApiProfile) or current.built_in:
            return
        answer = QMessageBox.question(
            self,
            "Xóa profile",
            f"Xóa profile “{current.name}”?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.profile_store.delete(current.id)
        self._refresh_profiles()

    def _choose_images(self) -> None:
        patterns = " ".join(f"*{extension}" for extension in sorted(SUPPORTED_IMAGE_EXTENSIONS))
        paths, _selected_filter = QFileDialog.getOpenFileNames(
            self,
            "Chọn ảnh thử nghiệm OCR",
            "",
            f"Ảnh được hỗ trợ ({patterns});;Tất cả tệp (*)",
        )
        self.add_images([Path(path) for path in paths])

    def add_images(self, paths: list[Path | str]) -> list[str]:
        errors: list[str] = []
        existing = {
            str(item.data(Qt.ItemDataRole.UserRole).path.resolve())
            for index in range(self.image_list.count())
            if isinstance(
                (item := self.image_list.item(index)).data(Qt.ItemDataRole.UserRole),
                LabImage,
            )
        }
        first_new_item: QListWidgetItem | None = None
        for path_value in paths:
            path = Path(path_value).expanduser().resolve()
            if not path.is_file():
                errors.append(f"Không tìm thấy file: {path}")
                continue
            if path.suffix.lower() not in SUPPORTED_IMAGE_EXTENSIONS:
                errors.append(f"Định dạng chưa được hỗ trợ: {path.name}")
                continue
            if str(path) in existing:
                continue
            try:
                metadata = self.processor.inspect(path)
                preview = self.processor.preview_bytes(path, ImageEditRecipe(), max_dimension=220)
            except Exception as error:
                errors.append(f"Không thể đọc {path.name}: {error}")
                continue
            image = LabImage(str(uuid4()), path)
            pixmap = QPixmap()
            pixmap.loadFromData(preview)
            item = QListWidgetItem(
                QIcon(pixmap),
                f"{path.name}\n{metadata.width} × {metadata.height}",
            )
            item.setToolTip(str(path))
            item.setData(Qt.ItemDataRole.UserRole, image)
            self.image_list.addItem(item)
            existing.add(str(path))
            first_new_item = first_new_item or item
        if first_new_item is not None:
            self.image_list.setCurrentItem(first_new_item)
        if errors:
            QMessageBox.warning(self, "Một số ảnh không được thêm", "\n".join(errors))
        return errors

    def _remove_selected_image(self) -> None:
        row = self.image_list.currentRow()
        if row < 0 or self._ocr_running:
            return
        self._preview_generation += 1
        self._editing_image = None
        self._selected_image = None
        self.image_list.takeItem(row)
        if self.image_list.count():
            self.image_list.setCurrentRow(min(row, self.image_list.count() - 1))
        else:
            self.image_viewer.clear()
        self._clear_result()

    def _image_selected(
        self,
        current: QListWidgetItem | None,
        _previous: QListWidgetItem | None,
    ) -> None:
        if self._ocr_running:
            return
        value = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
        if not isinstance(value, LabImage):
            self._selected_image = None
            self.image_viewer.clear()
            return
        self._preview_generation += 1
        self._editing_image = None
        self._selected_image = value
        self.image_viewer.set_edit_mode(False)
        self._render_preview(value.recipe)
        self._clear_result()

    def _begin_image_edit(self) -> None:
        if self._selected_image is None or self._editing_image is not None:
            return
        self._editing_image = self._selected_image
        self._edit_recipe = self._selected_image.recipe
        self._set_edit_locked(True)
        self.image_viewer.set_edit_mode(True, self._edit_recipe)
        self.image_viewer.set_edit_busy(False)
        self._render_preview(self._edit_recipe)

    def _rotate_image_edit(self, degrees: int) -> None:
        if self._editing_image is None:
            self._begin_image_edit()
        if self._editing_image is None:
            return
        self._exit_compare()
        self._capture_crop_points()
        self._edit_recipe = replace(
            self._edit_recipe,
            rotation=(self._edit_recipe.rotation + degrees) % 360,
            crop_points=(),
        )
        self.image_viewer.crop_button.blockSignals(True)
        self.image_viewer.crop_button.setChecked(False)
        self.image_viewer.crop_button.blockSignals(False)
        self._render_preview(self._edit_recipe)

    def _toggle_crop_edit(self, enabled: bool) -> None:
        if self._editing_image is None:
            self._begin_image_edit()
        if self._editing_image is None:
            return
        self._exit_compare()
        if enabled:
            points = self._edit_recipe.crop_points
            self._render_preview(replace(self._edit_recipe, crop_points=()))
            self.image_viewer.set_crop_points(points)
        else:
            self._capture_crop_points()
            self._render_preview(self._edit_recipe)

    def _detect_document(self) -> None:
        if self._editing_image is None:
            self._begin_image_edit()
        image = self._editing_image
        if image is None:
            return
        self._exit_compare()
        rotation = self._edit_recipe.rotation
        self.image_viewer.set_edit_busy(True)
        self.statusBar().showMessage("Đang tìm vùng bảng/tờ giấy…")

        def succeeded(result: object) -> None:
            if self._editing_image is None or self._editing_image.id != image.id:
                return
            points = tuple(result)  # type: ignore[arg-type]
            self.image_viewer.set_edit_busy(False)
            self._edit_recipe = replace(self._edit_recipe, crop_points=points)
            self._render_preview(replace(self._edit_recipe, crop_points=()))
            self.image_viewer.set_crop_points(points)
            self.statusBar().showMessage(
                "Đã gợi ý bốn góc; hãy kéo sát vùng bảng cần OCR", 5000
            )

        def failed(message: str) -> None:
            if self._editing_image is not None and self._editing_image.id == image.id:
                self.image_viewer.set_edit_busy(False)
                QMessageBox.warning(self, "Không thể phát hiện vùng ảnh", message)

        self._start_background(
            lambda: self.processor.detect_document(image.path, rotation=rotation),
            succeeded,
            failed,
        )

    def _change_image_preset(self, preset: str) -> None:
        if self._editing_image is None:
            return
        self._exit_compare()
        crop_visible = self.image_viewer.crop_button.isChecked()
        self._capture_crop_points()
        self._edit_recipe = replace(self._edit_recipe, preset=preset)
        if crop_visible:
            points = self._edit_recipe.crop_points
            self._render_preview(replace(self._edit_recipe, crop_points=()))
            self.image_viewer.set_crop_points(points)
        else:
            self._render_preview(self._edit_recipe)

    def _compare_original(self, original: bool) -> None:
        if self._editing_image is None:
            return
        if original:
            self._capture_crop_points()
            self.image_viewer.view.disable_crop()
            self._render_preview(ImageEditRecipe())
            return
        if self.image_viewer.crop_button.isChecked():
            points = self._edit_recipe.crop_points
            self._render_preview(replace(self._edit_recipe, crop_points=()))
            self.image_viewer.set_crop_points(points)
        else:
            self._render_preview(self._edit_recipe)

    def _save_image_edit(self) -> None:
        if self._editing_image is None:
            return
        self._exit_compare()
        self._capture_crop_points()
        self._editing_image.recipe = self._edit_recipe.normalized()
        self._editing_image = None
        self.image_viewer.set_edit_mode(False)
        self._set_edit_locked(False)
        self._render_preview(self._selected_image.recipe if self._selected_image else ImageEditRecipe())
        self.statusBar().showMessage(
            "Đã áp dụng công thức chỉnh ảnh trong phiên thử nghiệm", 4000
        )

    def _cancel_image_edit(self) -> None:
        if self._editing_image is None:
            return
        recipe = self._editing_image.recipe
        self._editing_image = None
        self.image_viewer.set_edit_mode(False)
        self._set_edit_locked(False)
        self._render_preview(recipe)

    def _reset_image_edit(self) -> None:
        if self._selected_image is None:
            return
        answer = QMessageBox.question(
            self,
            "Về ảnh gốc",
            "Bỏ toàn bộ xoay, cắt và preset của ảnh này?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._selected_image.recipe = ImageEditRecipe()
        self._edit_recipe = ImageEditRecipe()
        if self._editing_image is not None:
            self.image_viewer.set_edit_mode(True, self._edit_recipe)
        self._render_preview(self._edit_recipe)

    def _capture_crop_points(self) -> None:
        points = self.image_viewer.current_crop_points()
        if points:
            self._edit_recipe = replace(self._edit_recipe, crop_points=points)

    def _exit_compare(self) -> None:
        if not self.image_viewer.compare_button.isChecked():
            return
        self.image_viewer.compare_button.blockSignals(True)
        self.image_viewer.compare_button.setChecked(False)
        self.image_viewer.compare_button.blockSignals(False)

    def _render_preview(self, recipe: ImageEditRecipe) -> None:
        image = self._selected_image
        if image is None:
            return
        self._preview_generation += 1
        generation = self._preview_generation

        def succeeded(result: object) -> None:
            if (
                self._selected_image is None
                or self._selected_image.id != image.id
                or generation != self._preview_generation
            ):
                return
            self.image_viewer.set_image_data(
                bytes(result), image.path.name  # type: ignore[arg-type]
            )

        def failed(message: str) -> None:
            if generation == self._preview_generation:
                self.image_viewer.clear()
                self.statusBar().showMessage(
                    f"Không thể tạo xem trước: {message}", 6000
                )

        self._start_background(
            lambda: self.processor.preview_bytes(image.path, recipe),
            succeeded,
            failed,
        )

    def _run_ocr(self) -> None:
        image = self._selected_image
        if image is None or self._ocr_running:
            QMessageBox.information(
                self, "Chưa có ảnh", "Hãy thêm và chọn một ảnh trước khi chạy OCR."
            )
            return
        try:
            profile = self._profile_from_form(
                profile_id=(
                    current.id
                    if isinstance(
                        (current := self.profile_combo.currentData()), ApiProfile
                    )
                    else None
                )
            )
        except Exception as error:
            QMessageBox.warning(self, "Cấu hình API chưa hợp lệ", str(error))
            return

        if self._editing_image is not None:
            self._exit_compare()
            self._capture_crop_points()
            recipe = self._edit_recipe.normalized()
        else:
            recipe = image.recipe
        api_key = self.api_key.text()
        self._set_ocr_busy(True)
        self._clear_result()
        self.result_status.setText("Đang render ảnh và gọi API…")
        self._set_request_status(
            "POST OCR • Đang render ảnh và gửi request…",
            "processing",
        )
        self.statusBar().showMessage("Đang chạy OCR…")

        def work() -> object:
            image_bytes = self.processor.render_bytes(image.path, recipe)
            return self.api_client.run(
                profile,
                image_bytes,
                api_key=api_key,
                filename=f"{image.path.stem}-processed.jpg",
                mime_type="image/jpeg",
                prompt=profile.prompt_text,
            )

        def succeeded(result: object) -> None:
            self._set_ocr_busy(False)
            if not isinstance(result, OcrRunResult):
                self._show_ocr_error("API trả kết quả nội bộ không hợp lệ.")
                return
            self._show_ocr_result(result)

        def failed(message: str) -> None:
            self._set_ocr_busy(False)
            self._show_ocr_error(message)

        self._start_background(work, succeeded, failed)

    def _show_ocr_result(self, result: OcrRunResult) -> None:
        canonical = result.canonical
        self._populate_result_table(canonical)
        self.canonical_view.setPlainText(canonical.to_json())
        self.raw_view.setPlainText(result.exchange.raw_response)
        self.copy_json_button.setEnabled(True)
        warning_count = len(canonical.warnings)
        summary = (
            f"HTTP {result.exchange.status_code} • "
        )
        if result.exchange.provider_status:
            summary += f"{result.exchange.provider_status} • "
        summary += f"{result.exchange.elapsed_ms} ms • {len(canonical.rows)} dòng"
        if warning_count:
            summary += f" • {warning_count} cảnh báo"
        self.result_status.setText(summary)
        self._set_request_status(
            f"POST OCR • {summary}",
            "success" if canonical.status == "success" else "warning",
        )
        self.statusBar().showMessage(
            "OCR hoàn tất" if canonical.status == "success" else "OCR cần kiểm tra",
            5000,
        )
        self.result_tabs.setCurrentIndex(0 if canonical.rows else 1)

    def _populate_result_table(self, result: OcrTableResult) -> None:
        self.result_table.setRowCount(len(result.rows))
        for row_index, row in enumerate(result.rows):
            for column_index, (key, _label) in enumerate(OCR_TABLE_FIELDS):
                value = getattr(row, key)
                item = QTableWidgetItem(str(value))
                if row.confidence is not None:
                    item.setToolTip(f"Độ tin cậy dòng: {row.confidence:.0%}")
                if key != "description":
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.result_table.setItem(row_index, column_index, item)
        self.result_table.resizeRowsToContents()

    def _show_ocr_error(self, message: str) -> None:
        self.result_status.setText("OCR thất bại")
        self._set_request_status(
            f"POST OCR • Thất bại\n{message}",
            "error",
        )
        self.canonical_view.setPlainText(
            json.dumps(
                {
                    "schema_version": "invoice-table/1.0",
                    "status": "error",
                    "rows": [],
                    "warnings": [message],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        self.raw_view.setPlainText(message)
        self.copy_json_button.setEnabled(True)
        self.result_tabs.setCurrentIndex(2)
        self.statusBar().showMessage(f"OCR thất bại: {message}", 8000)

    def _clear_result(self) -> None:
        self.result_table.setRowCount(0)
        self.canonical_view.clear()
        self.raw_view.clear()
        self.result_status.setText("Chưa chạy OCR")
        self.copy_json_button.setEnabled(False)

    def _copy_canonical_json(self) -> None:
        QApplication.clipboard().setText(self.canonical_view.toPlainText())
        self.statusBar().showMessage("Đã sao chép JSON chuẩn", 3000)

    def _set_request_status(self, text: str, state: str) -> None:
        self.request_status.setText(text)
        self.request_status.setProperty("state", state)
        self.request_status.style().unpolish(self.request_status)
        self.request_status.style().polish(self.request_status)

    def _set_edit_locked(self, locked: bool) -> None:
        if self._ocr_running:
            return
        self.image_list.setEnabled(not locked)
        self.add_image_button.setEnabled(not locked)
        self.remove_image_button.setEnabled(not locked)

    def _set_ocr_busy(self, busy: bool) -> None:
        self._ocr_running = busy
        self.run_ocr_button.setEnabled(not busy)
        self.fetch_models_button.setEnabled(
            not busy
            and not self._models_running
            and self.request_mode.currentData()
            in {"openai_compatible", "google_gemini"}
        )
        self.image_list.setEnabled(not busy and self._editing_image is None)
        self.add_image_button.setEnabled(not busy and self._editing_image is None)
        self.remove_image_button.setEnabled(not busy and self._editing_image is None)
        self.image_viewer.set_edit_busy(busy)
        self.profile_combo.setEnabled(not busy)
        self.save_profile_button.setEnabled(not busy)
        current = self.profile_combo.currentData()
        self.delete_profile_button.setEnabled(
            not busy and isinstance(current, ApiProfile) and not current.built_in
        )

    def _start_background(
        self,
        work: Callable[[], object],
        succeeded: Callable[[object], None],
        failed: Callable[[str], None],
    ) -> None:
        task = BackgroundTask(work, QApplication.instance())
        self._background_tasks[task.task_id] = task
        self._background_callbacks[task.task_id] = (succeeded, failed)
        task.signals.succeeded.connect(self._background_succeeded)
        task.signals.failed.connect(self._background_failed)
        task.signals.finished.connect(self._background_finished)
        self._thread_pool.start(task)

    def _background_succeeded(self, task_id: str, result: object) -> None:
        if self._closing:
            return
        callbacks = self._background_callbacks.get(task_id)
        if callbacks is not None:
            callbacks[0](result)

    def _background_failed(self, task_id: str, message: str) -> None:
        if self._closing:
            return
        callbacks = self._background_callbacks.get(task_id)
        if callbacks is not None:
            callbacks[1](message)

    def _background_finished(self, task_id: str) -> None:
        self._background_callbacks.pop(task_id, None)
        task = self._background_tasks.pop(task_id, None)
        if task is not None:
            task.signals.deleteLater()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls()]
        if any(
            path.is_file() and path.suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS
            for path in paths
        ):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls()]
        if paths:
            self.add_images(paths)
            event.acceptProposedAction()
            return
        super().dropEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._closing = True
        super().closeEvent(event)
