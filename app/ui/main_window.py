from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QSize, QThreadPool, QTimer, Qt
from PySide6.QtGui import QAction, QCloseEvent, QDragEnterEvent, QDropEvent, QIcon, QKeySequence, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStyle,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.database.repositories import InvoiceRepository
from app.database.product_repository import ProductRepository
from app.domain.invoice import Invoice, InvoiceImage
from app.services.image_service import ImageService, SUPPORTED_IMAGE_EXTENSIONS
from app.services.image_processing import ImageEditRecipe
from app.ui.background_task import BackgroundTask
from app.ui.image_viewer import ImageViewer, OCR_STATUS_LABELS
from app.ui.invoice_editor import InvoiceEditor
from app.ui.invoice_table import InvoiceTableEditor
from app.ui.product_catalog import ProductCatalogDialog


class MainWindow(QMainWindow):
    def __init__(
        self,
        repository: InvoiceRepository,
        image_service: ImageService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.repository = repository
        self.product_repository = ProductRepository(repository.database)
        self.image_service = image_service
        self.current_invoice: Invoice | None = None
        self.dirty = False
        self._changing_selection = False
        self._selected_image: InvoiceImage | None = None
        self._editing_image: InvoiceImage | None = None
        self._edit_recipe = ImageEditRecipe()
        self._thread_pool = QThreadPool.globalInstance()
        self._background_tasks: dict[str, BackgroundTask] = {}
        self._background_callbacks: dict[
            str, tuple[Callable[[object], None], Callable[[str], None]]
        ] = {}
        self._preview_generation = 0
        self._image_save_pending = False
        self._image_import_pending = False

        self.setWindowTitle("Quản lý hóa đơn")
        self.setMinimumSize(1200, 680)
        self.resize(1600, 880)
        self.setAcceptDrops(True)

        self.invoice_list = QListWidget()
        self.invoice_list.setObjectName("invoiceList")
        self.invoice_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.invoice_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.invoice_list.setWordWrap(True)
        self.invoice_list.currentItemChanged.connect(self._invoice_selected)

        self.image_list = QListWidget()
        self.image_list.setObjectName("imageList")
        self.image_list.setIconSize(QSize(76, 62))
        self.image_list.setSpacing(4)
        self.image_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.image_list.setWordWrap(True)
        self.image_list.currentItemChanged.connect(self._image_selected)

        self.add_image_button = QPushButton("+ Thêm ảnh")
        self.add_image_button.clicked.connect(self._choose_images)
        self.remove_image_button = QPushButton("Xóa ảnh")
        self.remove_image_button.setObjectName("subtleButton")
        self.remove_image_button.clicked.connect(self._delete_selected_image)

        self._sidebar_width = 260
        self.sidebar = self._build_sidebar()
        self.image_viewer = ImageViewer()
        self.image_viewer.ocr_requested.connect(self._request_ocr)
        self.image_viewer.edit_requested.connect(self._begin_image_edit)
        self.image_viewer.rotation_requested.connect(self._rotate_image_edit)
        self.image_viewer.crop_toggled.connect(self._toggle_crop_edit)
        self.image_viewer.detect_requested.connect(self._detect_document)
        self.image_viewer.preset_changed.connect(self._change_image_preset)
        self.image_viewer.compare_toggled.connect(self._compare_original)
        self.image_viewer.save_edit_requested.connect(self._save_image_edit)
        self.image_viewer.cancel_edit_requested.connect(self._cancel_image_edit)
        self.image_viewer.reset_edit_requested.connect(self._reset_image_edit)
        self.invoice_info = InvoiceEditor()
        self.invoice_info.changed.connect(self._mark_dirty)
        self.editor = InvoiceTableEditor(self.product_repository)
        self.editor.changed.connect(self._mark_dirty)
        self.editor.product_lookup_requested.connect(self._choose_product)

        data_workspace = QWidget()
        data_workspace.setObjectName("dataWorkspace")
        data_workspace.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding
        )
        data_layout = QVBoxLayout(data_workspace)
        data_layout.setContentsMargins(0, 0, 0, 0)
        data_layout.setSpacing(6)
        data_layout.addWidget(self.invoice_info)
        data_layout.addWidget(self.editor, 1)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.sidebar)
        self.splitter.addWidget(self.image_viewer)
        self.splitter.addWidget(data_workspace)
        self.splitter.setSizes([260, 500, 840])
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setStretchFactor(2, 3)
        self.setCentralWidget(self.splitter)
        QTimer.singleShot(0, self._apply_splitter_proportions)

        self._build_actions()
        self._build_toolbar()
        self._build_menu()
        self.statusBar().showMessage("Sẵn sàng")
        self._refresh_invoice_list()

    def _build_sidebar(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("sidebar")
        panel.setMinimumWidth(250)
        panel.setMaximumWidth(390)

        invoice_title = QLabel("Hồ sơ")
        invoice_title.setObjectName("panelTitle")
        self.sidebar_hide_button = QToolButton()
        self.sidebar_hide_button.setObjectName("sidebarHideButton")
        self.sidebar_hide_button.setArrowType(Qt.ArrowType.LeftArrow)
        self.sidebar_hide_button.setToolTip("Ẩn thanh bên (Ctrl+B)")
        self.sidebar_hide_button.clicked.connect(lambda: self._set_sidebar_visible(False))

        sidebar_header = QHBoxLayout()
        sidebar_header.setContentsMargins(0, 0, 0, 0)
        sidebar_header.addWidget(invoice_title)
        sidebar_header.addStretch(1)
        sidebar_header.addWidget(self.sidebar_hide_button)

        invoice_hint = QLabel("Chọn một hồ sơ để mở")
        invoice_hint.setObjectName("mutedText")
        image_title = QLabel("Ảnh đính kèm")
        image_title.setObjectName("sectionTitle")
        drop_hint = QLabel("Có thể kéo ảnh vào cửa sổ")
        drop_hint.setObjectName("mutedText")

        image_buttons = QHBoxLayout()
        image_buttons.setContentsMargins(0, 0, 0, 0)
        image_buttons.addWidget(self.add_image_button)
        image_buttons.addWidget(self.remove_image_button)

        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 16, 14, 14)
        layout.addLayout(sidebar_header)
        layout.addWidget(invoice_hint)
        layout.addSpacing(6)
        layout.addWidget(self.invoice_list, 3)
        layout.addSpacing(12)
        layout.addWidget(image_title)
        layout.addWidget(drop_hint)
        layout.addSpacing(4)
        layout.addWidget(self.image_list, 2)
        layout.addLayout(image_buttons)
        return panel

    def _build_actions(self) -> None:
        style = self.style()
        self.new_action = QAction(
            style.standardIcon(QStyle.StandardPixmap.SP_FileIcon), "Tạo hồ sơ", self
        )
        self.new_action.setShortcut(QKeySequence.StandardKey.New)
        self.new_action.triggered.connect(self._create_invoice)

        self.open_action = QAction(
            style.standardIcon(QStyle.StandardPixmap.SP_DirOpenIcon), "Mở hồ sơ", self
        )
        self.open_action.triggered.connect(self._focus_invoice_list)

        self.toggle_sidebar_action = QAction("Ẩn thanh bên", self)
        self.toggle_sidebar_action.setCheckable(True)
        self.toggle_sidebar_action.setChecked(True)
        self.toggle_sidebar_action.setShortcut(QKeySequence("Ctrl+B"))
        self.toggle_sidebar_action.toggled.connect(self._set_sidebar_visible)

        self.add_image_action = QAction(
            style.standardIcon(QStyle.StandardPixmap.SP_DialogOpenButton), "Thêm ảnh", self
        )
        self.add_image_action.setShortcut(QKeySequence.StandardKey.Open)
        self.add_image_action.triggered.connect(self._choose_images)

        self.save_action = QAction(
            style.standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton), "Lưu", self
        )
        self.save_action.setShortcut(QKeySequence.StandardKey.Save)
        self.save_action.triggered.connect(self._save_current)

        self.delete_action = QAction(
            style.standardIcon(QStyle.StandardPixmap.SP_TrashIcon), "Xóa hồ sơ", self
        )
        self.delete_action.setShortcut(QKeySequence("Ctrl+Delete"))
        self.delete_action.triggered.connect(self._delete_current)

        self.catalog_action = QAction("Danh mục sản phẩm", self)
        self.catalog_action.setShortcut(QKeySequence("Ctrl+Shift+P"))
        self.catalog_action.triggered.connect(self._open_product_catalog)

        self.exit_action = QAction("Thoát", self)
        self.exit_action.setShortcut(QKeySequence.StandardKey.Quit)
        self.exit_action.triggered.connect(self.close)

    def _build_toolbar(self) -> None:
        toolbar = QToolBar("Công cụ chính")
        toolbar.setObjectName("mainToolbar")
        toolbar.setMovable(False)
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toolbar.setIconSize(QSize(20, 20))
        toolbar.addAction(self.new_action)
        toolbar.addAction(self.open_action)
        toolbar.addAction(self.toggle_sidebar_action)
        toolbar.addSeparator()
        toolbar.addAction(self.add_image_action)
        toolbar.addAction(self.catalog_action)
        toolbar.addSeparator()
        toolbar.addAction(self.save_action)
        toolbar.addAction(self.delete_action)
        self.addToolBar(toolbar)

    def _build_menu(self) -> None:
        file_menu = self.menuBar().addMenu("&Tệp")
        file_menu.addAction(self.new_action)
        file_menu.addAction(self.open_action)
        file_menu.addAction(self.add_image_action)
        file_menu.addAction(self.catalog_action)
        file_menu.addSeparator()
        file_menu.addAction(self.save_action)
        file_menu.addAction(self.delete_action)
        file_menu.addSeparator()
        file_menu.addAction(self.exit_action)

        view_menu = self.menuBar().addMenu("&Hiển thị")
        view_menu.addAction(self.toggle_sidebar_action)

        data_menu = self.menuBar().addMenu("&Dữ liệu")
        data_menu.addAction(self.catalog_action)

    def _open_product_catalog(self) -> None:
        ProductCatalogDialog(self.product_repository, parent=self).exec()

    def _choose_product(self) -> None:
        if self.current_invoice is None:
            QMessageBox.information(
                self, "Chưa có hồ sơ", "Hãy tạo hoặc mở một hồ sơ trước khi chọn sản phẩm."
            )
            return
        if self.product_repository.count() == 0:
            answer = QMessageBox.question(
                self,
                "Danh mục đang trống",
                "Danh mục chưa có sản phẩm. Bạn có muốn mở danh mục để nhập bảng giá Excel không?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self._open_product_catalog()
            return
        dialog = ProductCatalogDialog(
            self.product_repository, select_mode=True, parent=self
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        product = dialog.selected_product()
        if product is not None and self.editor.apply_product(product):
            self.statusBar().showMessage(f"Đã điền sản phẩm: {product.name}", 3500)

    def _refresh_invoice_list(self, select_id: str | None = None) -> None:
        self._changing_selection = True
        self.invoice_list.clear()
        selected_item: QListWidgetItem | None = None
        status_labels = {
            "draft": "Chưa nhập",
            "in_progress": "Đang nhập",
            "completed": "Đã hoàn tất",
        }
        for invoice in self.repository.list_all():
            title = invoice.document_number or f"Hồ sơ {invoice.created_at[8:10]}/{invoice.created_at[5:7]}"
            secondary = invoice.seller or invoice.document_type
            item = QListWidgetItem(f"{title}\n{secondary}  •  {status_labels.get(invoice.status, invoice.status)}")
            item.setData(Qt.ItemDataRole.UserRole, invoice.id)
            item.setToolTip(f"Cập nhật: {invoice.updated_at}")
            self.invoice_list.addItem(item)
            if invoice.id == select_id:
                selected_item = item
        if selected_item is not None:
            self.invoice_list.setCurrentItem(selected_item)
        self._changing_selection = False
        if self.invoice_list.count() == 0:
            self._clear_workspace()

    def _refresh_images(self, select_first: bool = True) -> None:
        self.image_list.clear()
        self.image_viewer.clear()
        if self.current_invoice is None:
            return
        for order, image in enumerate(self.repository.list_images(self.current_invoice.id), start=1):
            path = self.image_service.thumbnail_path(image)
            pixmap = QPixmap(str(path))
            icon = QIcon(
                pixmap.scaled(
                    self.image_list.iconSize(),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
            status = OCR_STATUS_LABELS.get(image.ocr_status, image.ocr_status)
            item = QListWidgetItem(icon, f"{image.original_name}\n{order:02d} • {status}")
            item.setData(Qt.ItemDataRole.UserRole, image)
            details = [str(path), f"Trạng thái OCR: {status}"]
            if image.ocr_confidence is not None:
                details.append(f"Độ tin cậy: {image.ocr_confidence:.0%}")
            if image.ocr_message:
                details.append(image.ocr_message)
            item.setToolTip("\n".join(details))
            self.image_list.addItem(item)
        if select_first and self.image_list.count():
            self.image_list.setCurrentRow(0)

    def _create_invoice(self) -> None:
        if not self._can_leave_current():
            return
        invoice = self.repository.create()
        self.current_invoice = invoice
        self.invoice_info.set_invoice(invoice)
        self.editor.set_invoice_items(invoice.id, [])
        self.dirty = False
        self._refresh_invoice_list(invoice.id)
        self._refresh_images()
        self._update_window_title()
        self.invoice_info.focus_primary_field()
        self.statusBar().showMessage("Đã tạo hồ sơ mới", 3000)

    def _invoice_selected(
        self, current: QListWidgetItem | None, previous: QListWidgetItem | None
    ) -> None:
        if self._changing_selection or current is None:
            return
        invoice_id = str(current.data(Qt.ItemDataRole.UserRole))
        if self.current_invoice and invoice_id == self.current_invoice.id:
            return
        if not self._can_leave_current():
            self._changing_selection = True
            self.invoice_list.setCurrentItem(previous)
            self._changing_selection = False
            return
        self._load_invoice(invoice_id)

    def _load_invoice(self, invoice_id: str) -> None:
        invoice = self.repository.get(invoice_id)
        if invoice is None:
            QMessageBox.warning(self, "Không tìm thấy", "Hồ sơ này không còn tồn tại.")
            self._refresh_invoice_list()
            return
        self.current_invoice = invoice
        self.invoice_info.set_invoice(invoice)
        self.editor.set_invoice_items(invoice.id, self.repository.list_items(invoice.id))
        self.dirty = False
        self._update_window_title()
        self._refresh_images()
        self.statusBar().showMessage("Đã mở hồ sơ", 2500)

    def _save_current(self) -> bool:
        if self.current_invoice is None:
            self.statusBar().showMessage("Chưa có hồ sơ để lưu", 3000)
            return False
        try:
            self.current_invoice = self.repository.save(self.invoice_info.invoice_value())
            saved_items = self.repository.replace_items(
                self.current_invoice.id, self.editor.invoice_items()
            )
        except Exception as error:
            QMessageBox.critical(self, "Không thể lưu", str(error))
            return False
        self.invoice_info.set_invoice(self.current_invoice)
        self.editor.set_invoice_items(self.current_invoice.id, saved_items)
        self.dirty = False
        self._refresh_invoice_list(self.current_invoice.id)
        self.statusBar().showMessage("Đã lưu hồ sơ", 3000)
        return True

    def _delete_current(self) -> None:
        if self.current_invoice is None:
            return
        label = self.current_invoice.document_number or "hồ sơ chưa đặt số"
        answer = QMessageBox.question(
            self,
            "Xóa hồ sơ",
            f"Bạn có chắc muốn xóa “{label}” và toàn bộ ảnh đính kèm?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        invoice_id = self.current_invoice.id
        try:
            self.repository.delete(invoice_id)
            self.image_service.remove_invoice_files(invoice_id)
        except Exception as error:
            QMessageBox.critical(self, "Không thể xóa", str(error))
            return
        self.current_invoice = None
        self.dirty = False
        self._refresh_invoice_list()
        if self.invoice_list.count():
            self.invoice_list.setCurrentRow(0)
        self.statusBar().showMessage("Đã xóa hồ sơ", 3000)

    def _choose_images(self) -> None:
        if self.current_invoice is None:
            QMessageBox.information(self, "Chưa có hồ sơ", "Hãy tạo hoặc mở một hồ sơ trước khi thêm ảnh.")
            return
        extensions = " ".join(f"*{extension}" for extension in sorted(SUPPORTED_IMAGE_EXTENSIONS))
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Chọn ảnh chứng từ",
            "",
            f"Ảnh ({extensions});;Tất cả file (*)",
        )
        if paths:
            self._import_images([Path(path) for path in paths])

    def _import_images(self, paths: list[Path]) -> None:
        if self.current_invoice is None or self._image_import_pending:
            return
        invoice_id = self.current_invoice.id
        source_paths = list(paths)
        self._image_import_pending = True
        self._set_image_edit_locked(True)
        self.statusBar().showMessage(f"Đang thêm {len(source_paths)} ảnh…")

        def succeeded(result: object) -> None:
            imported, errors = result  # type: ignore[misc]
            self._image_import_pending = False
            self._set_image_edit_locked(self._editing_image is not None)
            if self.current_invoice is not None and self.current_invoice.id == invoice_id:
                self._refresh_images(select_first=False)
                if imported:
                    self.image_list.setCurrentRow(
                        max(0, self.image_list.count() - len(imported))
                    )
                    self._refresh_invoice_list(invoice_id)
                    self.statusBar().showMessage(
                        f"Đã thêm {len(imported)} ảnh", 3500
                    )
            if errors:
                QMessageBox.warning(
                    self, "Một số ảnh chưa được thêm", "\n".join(errors)
                )

        def failed(message: str) -> None:
            self._image_import_pending = False
            self._set_image_edit_locked(self._editing_image is not None)
            QMessageBox.critical(self, "Không thể thêm ảnh", message)

        self._start_background(
            lambda: self.image_service.import_images(invoice_id, source_paths),
            succeeded,
            failed,
        )

    def _image_selected(
        self, current: QListWidgetItem | None, _previous: QListWidgetItem | None
    ) -> None:
        if current is None:
            self._selected_image = None
            self.image_viewer.clear()
            return
        image = current.data(Qt.ItemDataRole.UserRole)
        if not isinstance(image, InvoiceImage):
            return
        self._selected_image = image
        self._show_selected_image(image)

    def _show_selected_image(self, image: InvoiceImage) -> None:
        try:
            data = self.image_service.view_bytes(image)
        except Exception as error:
            self.image_viewer.clear()
            self.statusBar().showMessage(f"Không thể đọc ảnh: {error}", 5000)
            return
        self.image_viewer.set_image_data(
            data,
            image.original_name,
            ocr_status=image.ocr_status,
            ocr_confidence=image.ocr_confidence,
        )

    def _begin_image_edit(self) -> None:
        if self._selected_image is None:
            return
        if self._editing_image is not None:
            return
        self._editing_image = self._selected_image
        self._edit_recipe = self.image_service.recipe_for(self._editing_image)
        self._set_image_edit_locked(True)
        self.image_viewer.set_edit_mode(True, self._edit_recipe)
        self.image_viewer.set_edit_busy(False)
        self._render_image_edit(show_crop=False)

    def _rotate_image_edit(self, degrees: int) -> None:
        if self._editing_image is None:
            self._begin_image_edit()
        if self._editing_image is None:
            return
        self._exit_image_compare()
        self._capture_crop_points()
        self._edit_recipe = replace(
            self._edit_recipe,
            rotation=(self._edit_recipe.rotation + degrees) % 360,
            crop_points=(),
        )
        self.image_viewer.crop_button.blockSignals(True)
        self.image_viewer.crop_button.setChecked(False)
        self.image_viewer.crop_button.blockSignals(False)
        self._render_image_edit(show_crop=False)

    def _toggle_crop_edit(self, enabled: bool) -> None:
        if self._editing_image is None:
            self._begin_image_edit()
        if self._editing_image is None:
            return
        self._exit_image_compare()
        if enabled:
            points = self._edit_recipe.crop_points
            base_recipe = replace(self._edit_recipe, crop_points=())
            self._render_image_edit(recipe=base_recipe, show_crop=False)
            self.image_viewer.set_crop_points(points)
        else:
            self._capture_crop_points()
            self._render_image_edit(show_crop=False)

    def _detect_document(self) -> None:
        if self._editing_image is None:
            self._begin_image_edit()
        if self._editing_image is None:
            return
        self._exit_image_compare()
        image = self._editing_image
        rotation = self._edit_recipe.rotation
        self.image_viewer.set_edit_busy(True)
        self.statusBar().showMessage("Đang tìm vùng giấy…")

        def succeeded(result: object) -> None:
            if self._editing_image is None or self._editing_image.id != image.id:
                return
            points = tuple(result)  # type: ignore[arg-type]
            self.image_viewer.set_edit_busy(False)
            self._edit_recipe = replace(self._edit_recipe, crop_points=points)
            self._render_image_edit(
                recipe=replace(self._edit_recipe, crop_points=()), show_crop=False
            )
            self.image_viewer.set_crop_points(points)
            self.statusBar().showMessage("Đã gợi ý bốn góc; hãy kéo lại nếu cần", 4000)

        def failed(message: str) -> None:
            if self._editing_image is not None and self._editing_image.id == image.id:
                self.image_viewer.set_edit_busy(False)
                QMessageBox.warning(self, "Không thể phát hiện vùng giấy", message)

        self._start_background(
            lambda: self.image_service.detect_document(image, rotation=rotation),
            succeeded,
            failed,
        )

    def _change_image_preset(self, preset: str) -> None:
        if self._editing_image is None:
            return
        self._exit_image_compare()
        crop_visible = self.image_viewer.crop_button.isChecked()
        self._capture_crop_points()
        self._edit_recipe = replace(self._edit_recipe, preset=preset)
        if crop_visible:
            points = self._edit_recipe.crop_points
            self._render_image_edit(
                recipe=replace(self._edit_recipe, crop_points=()), show_crop=False
            )
            self.image_viewer.set_crop_points(points)
        else:
            self._render_image_edit(show_crop=False)

    def _compare_original(self, original: bool) -> None:
        if self._editing_image is None:
            return
        if original:
            self._capture_crop_points()
            self.image_viewer.view.disable_crop()
            self._render_image_edit(recipe=ImageEditRecipe(), show_crop=False)
            return
        crop_visible = self.image_viewer.crop_button.isChecked()
        if crop_visible:
            points = self._edit_recipe.crop_points
            self._render_image_edit(
                recipe=replace(self._edit_recipe, crop_points=()), show_crop=False
            )
            self.image_viewer.set_crop_points(points)
        else:
            self._render_image_edit(show_crop=False)

    def _exit_image_compare(self) -> None:
        if not self.image_viewer.compare_button.isChecked():
            return
        self.image_viewer.compare_button.blockSignals(True)
        self.image_viewer.compare_button.setChecked(False)
        self.image_viewer.compare_button.blockSignals(False)

    def _capture_crop_points(self) -> None:
        points = self.image_viewer.current_crop_points()
        if points:
            self._edit_recipe = replace(self._edit_recipe, crop_points=points)

    def _render_image_edit(
        self,
        *,
        recipe: ImageEditRecipe | None = None,
        show_crop: bool = False,
    ) -> None:
        if self._editing_image is None:
            return
        image = self._editing_image
        recipe_snapshot = recipe or self._edit_recipe
        self._preview_generation += 1
        generation = self._preview_generation

        def succeeded(result: object) -> None:
            if (
                self._editing_image is None
                or self._editing_image.id != image.id
                or generation != self._preview_generation
            ):
                return
            pixmap = QPixmap()
            pixmap.loadFromData(bytes(result))  # type: ignore[arg-type]
            self.image_viewer.set_preview_pixmap(pixmap)
            if show_crop:
                self.image_viewer.set_crop_points(self._edit_recipe.crop_points)

        def failed(message: str) -> None:
            if (
                self._editing_image is not None
                and self._editing_image.id == image.id
                and generation == self._preview_generation
            ):
                QMessageBox.warning(self, "Không thể tạo xem trước", message)

        self._start_background(
            lambda: self.image_service.preview_bytes(image, recipe_snapshot),
            succeeded,
            failed,
        )

    def _save_image_edit(self) -> bool:
        if self._editing_image is None or self._image_save_pending:
            return False
        self._exit_image_compare()
        self._capture_crop_points()
        image = self._editing_image
        recipe = self._edit_recipe
        self._image_save_pending = True
        self._preview_generation += 1
        self.image_viewer.set_edit_busy(True)
        self.statusBar().showMessage("Đang lưu ảnh xử lý…")

        def work() -> object:
            updated = self.image_service.save_edits(
                image, recipe
            )
            if not self.image_service.verify_original(updated):
                raise RuntimeError("Checksum ảnh gốc đã thay đổi; kết quả không được chấp nhận.")
            return updated

        def succeeded(result: object) -> None:
            if self._editing_image is None or self._editing_image.id != image.id:
                return
            self._image_save_pending = False
            updated = result
            if not isinstance(updated, InvoiceImage):
                self.image_viewer.set_edit_busy(False)
                QMessageBox.critical(self, "Không thể lưu ảnh", "Kết quả lưu ảnh không hợp lệ.")
                return
            self._finish_image_edit(updated)
            self.statusBar().showMessage(
                "Đã lưu ảnh xử lý; ảnh gốc được giữ nguyên", 4000
            )

        def failed(message: str) -> None:
            if self._editing_image is not None and self._editing_image.id == image.id:
                self._image_save_pending = False
                self.image_viewer.set_edit_busy(False)
                QMessageBox.critical(self, "Không thể lưu ảnh", message)

        self._start_background(work, succeeded, failed)
        return True

    def _cancel_image_edit(self) -> None:
        if self._image_save_pending:
            return
        image = self._editing_image
        if image is not None:
            self._finish_image_edit(image)

    def _reset_image_edit(self) -> None:
        if self._editing_image is None or self._image_save_pending:
            return
        answer = QMessageBox.question(
            self,
            "Khôi phục ảnh gốc",
            "Bỏ toàn bộ xoay, cắt và preset của ảnh này? Ảnh gốc vẫn được giữ nguyên.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            updated = self.image_service.reset_edits(self._editing_image)
        except Exception as error:
            QMessageBox.critical(self, "Không thể khôi phục", str(error))
            return
        self._finish_image_edit(updated)

    def _finish_image_edit(self, image: InvoiceImage) -> None:
        self._preview_generation += 1
        self._image_save_pending = False
        self._editing_image = None
        self._selected_image = image
        self.image_viewer.set_edit_mode(False)
        self._set_image_edit_locked(False)
        self._show_selected_image(image)
        item = self.image_list.currentItem()
        if item is not None:
            item.setData(Qt.ItemDataRole.UserRole, image)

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
        callbacks = self._background_callbacks.get(task_id)
        if callbacks is not None:
            callbacks[0](result)

    def _background_failed(self, task_id: str, message: str) -> None:
        callbacks = self._background_callbacks.get(task_id)
        if callbacks is not None:
            callbacks[1](message)

    def _background_finished(self, task_id: str) -> None:
        self._background_callbacks.pop(task_id, None)
        task = self._background_tasks.pop(task_id, None)
        if task is not None:
            task.signals.deleteLater()

    def _set_image_edit_locked(self, locked: bool) -> None:
        self.invoice_list.setEnabled(not locked)
        self.image_list.setEnabled(not locked)
        self.add_image_button.setEnabled(not locked)
        self.remove_image_button.setEnabled(not locked)
        self.new_action.setEnabled(not locked)
        self.open_action.setEnabled(not locked)
        self.add_image_action.setEnabled(not locked)
        self.delete_action.setEnabled(not locked)

    def _request_ocr(self) -> None:
        item = self.image_list.currentItem()
        image = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if not isinstance(image, InvoiceImage):
            return
        self.statusBar().showMessage(
            "Giao diện OCR đã sẵn sàng; mô-đun nhận dạng chưa được kết nối.",
            5000,
        )

    def _delete_selected_image(self) -> None:
        item = self.image_list.currentItem()
        if item is None:
            return
        image = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(image, InvoiceImage):
            return
        answer = QMessageBox.question(
            self,
            "Xóa ảnh",
            f"Xóa ảnh “{image.original_name}” khỏi hồ sơ?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        deleted = self.repository.delete_image(image.id)
        if deleted:
            self.image_service.delete_image_file(deleted)
        self._refresh_images()
        if self.current_invoice:
            self._refresh_invoice_list(self.current_invoice.id)

    def _focus_invoice_list(self) -> None:
        if not self.sidebar.isVisible():
            self._set_sidebar_visible(True)
        self.invoice_list.setFocus()
        if not self.invoice_list.currentItem() and self.invoice_list.count():
            self.invoice_list.setCurrentRow(0)

    def _set_sidebar_visible(self, visible: bool) -> None:
        if not visible and self.sidebar.isVisible():
            self._sidebar_width = max(250, self.sidebar.width())
        self.sidebar.setVisible(visible)

        self.toggle_sidebar_action.blockSignals(True)
        self.toggle_sidebar_action.setChecked(visible)
        self.toggle_sidebar_action.setText("Ẩn thanh bên" if visible else "Hiện thanh bên")
        self.toggle_sidebar_action.blockSignals(False)

        self._apply_splitter_proportions()

    def _apply_splitter_proportions(self) -> None:
        total_width = max(1, self.splitter.width() - 2 * self.splitter.handleWidth())
        table_ratio = 0.62 if self.width() <= 1366 else 0.60

        if self.sidebar.isVisible():
            sidebar_width = min(390, max(250, self._sidebar_width))
            available = max(1, total_width - sidebar_width)
            table_width = round(available * table_ratio)
            self.splitter.setSizes(
                [sidebar_width, available - table_width, table_width]
            )
        else:
            table_width = round(total_width * table_ratio)
            self.splitter.setSizes([0, total_width - table_width, table_width])

    def _mark_dirty(self) -> None:
        if self.current_invoice is None:
            return
        self.dirty = True
        self._update_window_title()
        self.statusBar().showMessage("Có thay đổi chưa lưu")

    def _can_leave_current(self) -> bool:
        if not self.dirty:
            return True
        answer = QMessageBox.question(
            self,
            "Thay đổi chưa lưu",
            "Bạn muốn lưu thay đổi trước khi tiếp tục?",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if answer == QMessageBox.StandardButton.Save:
            return self._save_current()
        if answer == QMessageBox.StandardButton.Discard:
            self.dirty = False
            return True
        return False

    def _can_leave_image_edit(self) -> bool:
        if self._image_import_pending:
            self.statusBar().showMessage("Ảnh đang được thêm, vui lòng đợi hoàn tất", 3000)
            return False
        if self._image_save_pending:
            self.statusBar().showMessage("Ảnh đang được lưu, vui lòng đợi hoàn tất", 3000)
            return False
        if self._editing_image is None:
            return True
        answer = QMessageBox.question(
            self,
            "Ảnh đang chỉnh sửa",
            "Bạn muốn lưu thay đổi ảnh trước khi tiếp tục?",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if answer == QMessageBox.StandardButton.Save:
            self._save_image_edit()
            return False
        if answer == QMessageBox.StandardButton.Discard:
            self._cancel_image_edit()
            return True
        return False

    def _clear_workspace(self) -> None:
        self._preview_generation += 1
        self._image_save_pending = False
        self._image_import_pending = False
        self._editing_image = None
        self._selected_image = None
        self._set_image_edit_locked(False)
        self.current_invoice = None
        self.dirty = False
        self.invoice_info.set_invoice(None)
        self.editor.set_invoice_items(None, [])
        self.image_list.clear()
        self.image_viewer.clear()
        self._update_window_title()

    def _update_window_title(self) -> None:
        title = "Quản lý hóa đơn"
        if self.current_invoice:
            label = (
                self.invoice_info.document_number.text().strip()
                or self.current_invoice.document_number
                or "Hồ sơ mới"
            )
            title = f"{label} — {title}"
        if self.dirty:
            title = f"* {title}"
        self.setWindowTitle(title)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls() and any(
            self.image_service.is_supported(url.toLocalFile()) for url in event.mimeData().urls()
        ):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        if self._editing_image is not None or self._image_import_pending:
            event.ignore()
            return
        if self.current_invoice is None:
            QMessageBox.information(self, "Chưa có hồ sơ", "Hãy tạo hoặc mở hồ sơ trước khi kéo ảnh vào.")
            return
        paths = [
            Path(url.toLocalFile())
            for url in event.mimeData().urls()
            if self.image_service.is_supported(url.toLocalFile())
        ]
        if paths:
            self._import_images(paths)
            event.acceptProposedAction()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._can_leave_image_edit() and self._can_leave_current():
            event.accept()
        else:
            event.ignore()
