from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QAction, QCloseEvent, QDragEnterEvent, QDropEvent, QIcon, QKeySequence, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStyle,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from app.database.repositories import InvoiceRepository
from app.domain.invoice import Invoice, InvoiceImage
from app.services.image_service import ImageService, SUPPORTED_IMAGE_EXTENSIONS
from app.ui.image_viewer import ImageViewer
from app.ui.invoice_table import InvoiceTableEditor


class MainWindow(QMainWindow):
    def __init__(
        self,
        repository: InvoiceRepository,
        image_service: ImageService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.repository = repository
        self.image_service = image_service
        self.current_invoice: Invoice | None = None
        self.dirty = False
        self._changing_selection = False

        self.setWindowTitle("Quản lý hóa đơn")
        self.setMinimumSize(1200, 680)
        self.resize(1600, 880)
        self.setAcceptDrops(True)

        self.invoice_list = QListWidget()
        self.invoice_list.setObjectName("invoiceList")
        self.invoice_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.invoice_list.currentItemChanged.connect(self._invoice_selected)

        self.image_list = QListWidget()
        self.image_list.setObjectName("imageList")
        self.image_list.setIconSize(QSize(76, 62))
        self.image_list.setSpacing(4)
        self.image_list.currentItemChanged.connect(self._image_selected)

        self.add_image_button = QPushButton("+ Thêm ảnh")
        self.add_image_button.clicked.connect(self._choose_images)
        self.remove_image_button = QPushButton("Xóa ảnh")
        self.remove_image_button.setObjectName("subtleButton")
        self.remove_image_button.clicked.connect(self._delete_selected_image)

        sidebar = self._build_sidebar()
        self.image_viewer = ImageViewer()
        self.editor = InvoiceTableEditor()
        self.editor.changed.connect(self._mark_dirty)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(sidebar)
        splitter.addWidget(self.image_viewer)
        splitter.addWidget(self.editor)
        splitter.setSizes([260, 650, 690])
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 3)
        splitter.setStretchFactor(2, 2)
        self.setCentralWidget(splitter)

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
        layout.addWidget(invoice_title)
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
        self.open_action.setShortcut(QKeySequence.StandardKey.Open)
        self.open_action.triggered.connect(self._focus_invoice_list)

        self.add_image_action = QAction(
            style.standardIcon(QStyle.StandardPixmap.SP_DialogOpenButton), "Thêm ảnh", self
        )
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
        toolbar.addSeparator()
        toolbar.addAction(self.add_image_action)
        toolbar.addSeparator()
        toolbar.addAction(self.save_action)
        toolbar.addAction(self.delete_action)
        self.addToolBar(toolbar)

    def _build_menu(self) -> None:
        file_menu = self.menuBar().addMenu("&Tệp")
        file_menu.addAction(self.new_action)
        file_menu.addAction(self.open_action)
        file_menu.addAction(self.add_image_action)
        file_menu.addSeparator()
        file_menu.addAction(self.save_action)
        file_menu.addAction(self.delete_action)
        file_menu.addSeparator()
        file_menu.addAction(self.exit_action)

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
        for image in self.repository.list_images(self.current_invoice.id):
            path = self.image_service.absolute_path(image)
            pixmap = QPixmap(str(path))
            icon = QIcon(
                pixmap.scaled(
                    self.image_list.iconSize(),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
            item = QListWidgetItem(icon, image.original_name)
            item.setData(Qt.ItemDataRole.UserRole, image)
            item.setToolTip(str(path))
            self.image_list.addItem(item)
        if select_first and self.image_list.count():
            self.image_list.setCurrentRow(0)

    def _create_invoice(self) -> None:
        if not self._can_leave_current():
            return
        invoice = self.repository.create()
        self.current_invoice = invoice
        self.editor.set_invoice_items(invoice.id, [])
        self.dirty = False
        self._refresh_invoice_list(invoice.id)
        self._refresh_images()
        self._update_window_title()
        self.editor.focus_first_cell()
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
            self.current_invoice = self.repository.save(self.current_invoice)
            saved_items = self.repository.replace_items(
                self.current_invoice.id, self.editor.invoice_items()
            )
        except Exception as error:
            QMessageBox.critical(self, "Không thể lưu", str(error))
            return False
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
        if self.current_invoice is None:
            return
        imported, errors = self.image_service.import_images(self.current_invoice.id, paths)
        self._refresh_images(select_first=False)
        if imported:
            self.image_list.setCurrentRow(max(0, self.image_list.count() - len(imported)))
            self._refresh_invoice_list(self.current_invoice.id)
            self.statusBar().showMessage(f"Đã thêm {len(imported)} ảnh", 3500)
        if errors:
            QMessageBox.warning(self, "Một số ảnh chưa được thêm", "\n".join(errors))

    def _image_selected(
        self, current: QListWidgetItem | None, _previous: QListWidgetItem | None
    ) -> None:
        if current is None:
            self.image_viewer.clear()
            return
        image = current.data(Qt.ItemDataRole.UserRole)
        if not isinstance(image, InvoiceImage):
            return
        self.image_viewer.set_image(self.image_service.absolute_path(image), image.original_name)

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
        self.invoice_list.setFocus()
        if not self.invoice_list.currentItem() and self.invoice_list.count():
            self.invoice_list.setCurrentRow(0)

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

    def _clear_workspace(self) -> None:
        self.current_invoice = None
        self.dirty = False
        self.editor.set_invoice_items(None, [])
        self.image_list.clear()
        self.image_viewer.clear()
        self._update_window_title()

    def _update_window_title(self) -> None:
        title = "Quản lý hóa đơn"
        if self.current_invoice:
            label = self.current_invoice.document_number or "Hồ sơ mới"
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
        if self._can_leave_current():
            event.accept()
        else:
            event.ignore()
