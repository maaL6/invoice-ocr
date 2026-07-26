from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QSize, QTimer, Qt
from PySide6.QtGui import QAction, QCloseEvent, QDragEnterEvent, QDropEvent, QIcon, QKeySequence, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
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
    QTabWidget,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.database.repositories import InvoiceRepository
from app.database.product_repository import ProductRepository
from app.domain.invoice import Invoice, InvoiceImage, InvoiceImageOcrPayload, InvoiceItem
from app.domain.product import Product
from app.ocr_lab.api_client import OcrApiClient, OcrRunResult
from app.ocr_lab.main_window import OcrLabWindow
from app.ocr_lab.models import OcrTableResult, OcrTableRow, normalize_ocr_payload
from app.ocr_lab.profile_store import ApiProfileStore, migrate_legacy_api_profiles
from app.ocr_lab.session_store import OcrSessionStore
from app.services.image_service import ImageService, SUPPORTED_IMAGE_EXTENSIONS
from app.services.image_processing import ImageEditRecipe
from app.services.invoice_business_engine import InvoiceBusinessEngine
from app.services.product_matcher import ProductMatcher, ProductMatchResult
from app.ui.background_task import BackgroundDispatchMixin
from app.ui.image_edit_controller import ImageEditControllerMixin
from app.ui.image_viewer import ImageViewer, OCR_STATUS_LABELS
from app.ui.invoice_editor import InvoiceEditor
from app.ui.invoice_review_panel import InvoiceReviewPanel
from app.ui.invoice_table import InvoiceTableEditor
from app.ui.ocr_config_dialog import OcrConfigDialog, OcrRunConfig
from app.ui.product_catalog import ProductCatalogDialog


# MIME type gửi kèm ảnh OCR theo đuôi file; mặc định JPEG khi không nhận ra.
OCR_MIME_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".heic": "image/heic",
    ".heif": "image/heif",
}

# Giới hạn độ dài thông điệp lỗi OCR lưu vào cột ocr_message.
OCR_MESSAGE_LIMIT = 300

# Tiêu đề gốc của hai tab kiểm tra chất lượng; khi có cảnh báo sẽ kèm số đếm.
REVIEW_MATCH_TAB_TITLE = "Khớp sản phẩm"
REVIEW_AUDIT_TAB_TITLE = "Đối soát"

# Sửa bảng xong chờ một nhịp ngắn rồi mới khớp lại để không chạy theo từng phím.
REVIEW_DEBOUNCE_MS = 400


def _mean_ocr_confidence(rows: tuple[OcrTableRow, ...]) -> float | None:
    """Trung bình confidence của các dòng có confidence; None nếu không có."""
    values = [row.confidence for row in rows if row.confidence is not None]
    if not values:
        return None
    return sum(values) / len(values)


class MainWindow(ImageEditControllerMixin, BackgroundDispatchMixin, QMainWindow):
    def __init__(
        self,
        repository: InvoiceRepository,
        image_service: ImageService,
        parent: QWidget | None = None,
        data_dir: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self.repository = repository
        self.product_repository = ProductRepository(repository.database)
        self.image_service = image_service
        # Thư mục dữ liệu app chính; suy ra từ vị trí database khi không truyền
        # (giữ tương thích với các chỗ dựng MainWindow trực tiếp trong test).
        self.data_dir = Path(data_dir) if data_dir is not None else repository.database.path.parent
        self._batch_window: OcrLabWindow | None = None
        # Cấu hình OCR của phiên (profile + API key): chỉ giữ trong RAM,
        # tuyệt đối không ghi xuống đĩa.
        self._ocr_config: OcrRunConfig | None = None
        self._ocr_pending = False
        # Ảnh đang được gửi OCR (để gỡ trạng thái 'processing' khi đóng app).
        self._ocr_image_id: str | None = None
        # Ảnh 'review' có kết quả OCR ĐÃ áp vào bảng trong phiên này; chỉ các
        # ảnh này mới được chuyển 'confirmed' khi lưu hồ sơ.
        self._ocr_applied_images: set[str] = set()
        # Cửa sổ đang đóng: _drop_background_results bỏ mọi callback nền muộn.
        self._closing = False
        self.current_invoice: Invoice | None = None
        self.dirty = False
        self._changing_selection = False
        self._selected_image: InvoiceImage | None = None
        self._editing_image: InvoiceImage | None = None
        self._edit_recipe = ImageEditRecipe()
        self._init_background_dispatch()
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
        self.editor.changed.connect(self._schedule_review_refresh)
        self.editor.product_lookup_requested.connect(self._choose_product)

        # Engine khớp sản phẩm dựng LƯỜI qua property product_matcher: tránh
        # đọc danh mục khi khởi động và không đòi hỏi bảng products lúc dựng
        # cửa sổ (một số test dựng MainWindow với repository tối giản).
        self._product_matcher: ProductMatcher | None = None
        self.business_engine = InvoiceBusinessEngine()
        self._review_matches: list[ProductMatchResult] = []
        # Bản sao item của snapshot đã khớp: khi áp sản phẩm, dòng đích được
        # TÌM LẠI theo danh tính (id + mô tả) thay vì tin chỉ số cũ — bảng có
        # thể đã đổi cấu trúc (xóa/chèn dòng, lưu dồn dòng trống, OCR nạp lại)
        # trong lúc kết quả còn hiển thị chờ debounce khớp lại.
        self._review_items: list[InvoiceItem] = []
        # Ánh xạ: dòng thứ i của bảng khớp/đối soát ↔ chỉ số dòng thật trên
        # bảng nhập liệu TẠI THỜI ĐIỂM snapshot (chỉ dòng has_content() mới
        # được khớp); chỉ mang tính hiển thị/chẩn đoán, không dùng để ghi.
        self._review_row_map: list[int] = []
        # Thế hệ kết quả: worker cũ về muộn (đã có lượt khớp mới hơn) bị bỏ.
        self._review_generation = 0
        self._review_timer = QTimer(self)
        self._review_timer.setSingleShot(True)
        self._review_timer.setInterval(REVIEW_DEBOUNCE_MS)
        self._review_timer.timeout.connect(self._run_review_refresh)

        self.review_panel = InvoiceReviewPanel(self)
        self.review_panel.confirm_requested.connect(self._confirm_match_suggestion)
        self.review_panel.choose_requested.connect(self._choose_product_for_match)

        data_workspace = QWidget()
        data_workspace.setObjectName("dataWorkspace")
        data_layout = QVBoxLayout(data_workspace)
        data_layout.setContentsMargins(0, 0, 0, 0)
        data_layout.setSpacing(6)
        data_layout.addWidget(self.invoice_info)
        data_layout.addWidget(self.editor, 1)

        self.data_tabs = QTabWidget()
        self.data_tabs.setObjectName("dataTabs")
        self.data_tabs.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding
        )
        self.data_tabs.addTab(data_workspace, "Nhập liệu")
        self.data_tabs.addTab(self.review_panel.match_page, REVIEW_MATCH_TAB_TITLE)
        self.data_tabs.addTab(self.review_panel.audit_page, REVIEW_AUDIT_TAB_TITLE)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.sidebar)
        self.splitter.addWidget(self.image_viewer)
        self.splitter.addWidget(self.data_tabs)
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
        # Phiên trước có thể thoát giữa lúc OCR chạy: gỡ 'processing' mồ côi
        # để ảnh không hiển thị "Đang nhận dạng" vô thời hạn.
        self.repository.reset_stale_ocr_processing(
            message="Nhận dạng OCR bị gián đoạn ở phiên trước; hãy chạy lại."
        )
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

        self.batch_ocr_action = QAction("Xử lý lô OCR…", self)
        self.batch_ocr_action.setShortcut(QKeySequence("Ctrl+Shift+O"))
        self.batch_ocr_action.triggered.connect(self._open_batch_ocr)

        self.ocr_config_action = QAction("Cấu hình OCR…", self)
        self.ocr_config_action.triggered.connect(self._configure_ocr)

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
        toolbar.addAction(self.batch_ocr_action)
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
        data_menu.addAction(self.ocr_config_action)
        data_menu.addAction(self.batch_ocr_action)

    def _open_product_catalog(self) -> None:
        dialog = ProductCatalogDialog(self.product_repository, parent=self)
        # Nhập Excel trong dialog phải nạp lại cache khớp (như chế độ lô);
        # thiếu bước này hai tab kiểm tra tiếp tục đối chiếu danh mục cũ.
        dialog.catalog_changed.connect(self._on_catalog_changed)
        dialog.exec()

    def _on_catalog_changed(self) -> None:
        """Danh mục vừa đổi (nhập Excel…): nạp lại cache khớp rồi hẹn khớp lại.

        Tương đương bước reload_cache() + re-match của chế độ lô sau import
        (app/ocr_lab/main_window.py). Không có bước này, ProductMatcher giữ
        danh mục cũ vô thời hạn: tab Khớp sản phẩm vẫn báo CHƯA KHỚP với sản
        phẩm đã nhập, tab Đối soát vẫn áp giá cũ, cho tới khi khởi động lại
        app hoặc tình cờ learn() một alias.
        """
        if self._product_matcher is not None:
            self._product_matcher.reload_cache()
        self._schedule_review_refresh()

    def _open_batch_ocr(self) -> None:
        """Mở cửa sổ Xử lý lô OCR dùng chung Database với app chính."""
        if self._batch_window is not None:
            if self._batch_window.isVisible():
                # Chỉ giữ một instance: đưa cửa sổ đang mở lên trước.
                self._batch_window.raise_()
                self._batch_window.activateWindow()
                return
            # Cửa sổ cũ đã đóng: bỏ instance cũ để dựng lại từ đầu.
            self._batch_window.deleteLater()
            self._batch_window = None
        profile_path = migrate_legacy_api_profiles(self.data_dir)
        window = OcrLabWindow(
            ApiProfileStore(profile_path),
            product_repository=self.product_repository,
            session_store=OcrSessionStore(self.repository.database),
        )
        window.setWindowTitle("Xử lý lô OCR")
        # Cửa sổ lô dùng chung ProductRepository: nhập bảng giá bên đó cũng
        # phải nạp lại cache ProductMatcher của cửa sổ chính.
        window.catalog_changed.connect(self._on_catalog_changed)
        self._batch_window = window
        window.show()
        window.raise_()
        window.activateWindow()

    def _close_batch_window(self) -> None:
        """Đóng cửa sổ Xử lý lô OCR (nếu đang mở) khi app chính thoát."""
        if self._batch_window is None:
            return
        window = self._batch_window
        self._batch_window = None
        window.close()
        window.deleteLater()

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
        # Dialog chọn cũng có nút "Nhập từ Excel…" nên vẫn phải nạp lại cache.
        dialog.catalog_changed.connect(self._on_catalog_changed)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        product = dialog.selected_product()
        if product is not None and self.editor.apply_product(product):
            self.statusBar().showMessage(f"Đã điền sản phẩm: {product.name}", 3500)

    @property
    def product_matcher(self) -> ProductMatcher:
        """Engine khớp sản phẩm dựng lười ở lần dùng đầu tiên."""
        if self._product_matcher is None:
            self._product_matcher = ProductMatcher(self.product_repository)
        return self._product_matcher

    def _schedule_review_refresh(self) -> None:
        """Hẹn giờ khớp lại (debounce): gõ liên tục chỉ chạy một lượt cuối."""
        if self._closing:
            # Cell editor còn mở có thể commit dữ liệu trong lúc cửa sổ đang
            # đóng; không hẹn giờ nữa để timer khỏi chạy khi DB đã giải phóng.
            return
        self._review_timer.start()

    def _run_review_refresh(self) -> None:
        """Khớp sản phẩm + đối soát ở luồng nền trên snapshot bảng hiện tại."""
        if self._closing:
            return
        self._review_timer.stop()
        self._review_generation += 1
        generation = self._review_generation
        if self.current_invoice is None:
            self._clear_review_results()
            return
        invoice_id = self.current_invoice.id
        snapshot = self.editor.content_rows()
        if not snapshot:
            self._clear_review_results()
            return
        items = [item for _row, item in snapshot]
        row_map = [row for row, _item in snapshot]
        matcher = self.product_matcher
        engine = self.business_engine

        def work() -> object:
            matches = matcher.match_rows(items)
            return matches, engine.process_rows(items, matches)

        def succeeded(result: object) -> None:
            if generation != self._review_generation:
                # Đã có lượt khớp mới hơn (hoặc panel vừa bị xóa): bỏ kết quả cũ.
                return
            if self.current_invoice is None or self.current_invoice.id != invoice_id:
                # Hồ sơ đã đổi trong lúc worker chạy: không đổ dữ liệu hồ sơ cũ.
                return
            matches, audits = result  # type: ignore[misc]
            self._review_matches = list(matches)
            self._review_items = list(items)
            self._review_row_map = row_map
            self.review_panel.show_results(items, matches, audits)
            self._update_review_tab_titles()

        def failed(message: str) -> None:
            if generation != self._review_generation:
                return
            self.statusBar().showMessage(f"Không thể khớp sản phẩm: {message}", 6000)

        self._start_background(work, succeeded, failed)

    def _clear_review_results(self) -> None:
        """Xóa hai bảng kiểm tra và vô hiệu kết quả nền đang chạy (nếu có)."""
        self._review_generation += 1
        self._review_matches = []
        self._review_items = []
        self._review_row_map = []
        self.review_panel.clear()
        self._update_review_tab_titles()

    def _update_review_tab_titles(self) -> None:
        match_warnings, audit_warnings = self.review_panel.warning_counts()
        self.data_tabs.setTabText(
            1,
            f"{REVIEW_MATCH_TAB_TITLE} ({match_warnings})"
            if match_warnings
            else REVIEW_MATCH_TAB_TITLE,
        )
        self.data_tabs.setTabText(
            2,
            f"{REVIEW_AUDIT_TAB_TITLE} ({audit_warnings})"
            if audit_warnings
            else REVIEW_AUDIT_TAB_TITLE,
        )

    def _confirm_match_suggestion(self, match_row: int) -> None:
        """Bấm “Xác nhận gợi ý”: học gợi ý hiện có, không có thì mở danh mục."""
        if not 0 <= match_row < len(self._review_matches):
            return
        match = self._review_matches[match_row]
        if match.product is None:
            self._choose_product_for_match(match_row)
            return
        self._learn_review_match(match_row, match.product)

    def _choose_product_for_match(self, match_row: int) -> None:
        """Nhấp đúp hoặc “Chọn sản phẩm khác…”: chọn tay từ danh mục rồi học."""
        if not 0 <= match_row < len(self._review_matches):
            return
        # Chụp raw_text + item snapshot TRƯỚC exec(): trong event loop của
        # dialog modal, timer debounce vẫn nổ và callback worker vẫn được
        # giao nên _review_matches/_review_items có thể bị thay bằng bộ kết
        # quả khác; tra lại match_row sau exec() sẽ học alias của SAI dòng.
        raw_text = self._review_matches[match_row].raw_text
        snapshot_item = (
            self._review_items[match_row]
            if match_row < len(self._review_items)
            else None
        )
        dialog = ProductCatalogDialog(
            self.product_repository, select_mode=True, parent=self
        )
        # Dialog chọn cũng có nút "Nhập từ Excel…" nên vẫn phải nạp lại cache.
        dialog.catalog_changed.connect(self._on_catalog_changed)
        dialog.search.setText(raw_text)
        dialog.refresh()
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        product = dialog.selected_product()
        if product is not None:
            self._apply_learned_product(raw_text, snapshot_item, product)

    def _learn_review_match(self, match_row: int, product: Product) -> None:
        """Học alias rồi áp sản phẩm vào đúng dòng của bảng nhập liệu."""
        if not 0 <= match_row < len(self._review_matches):
            return
        raw_text = self._review_matches[match_row].raw_text
        snapshot_item = (
            self._review_items[match_row]
            if match_row < len(self._review_items)
            else None
        )
        self._apply_learned_product(raw_text, snapshot_item, product)

    def _apply_learned_product(
        self, raw_text: str, snapshot_item: InvoiceItem | None, product: Product
    ) -> None:
        """Học alias cho raw_text rồi áp sản phẩm vào dòng tìm lại theo danh tính.

        Không tin chỉ số dòng đã snapshot: bảng có thể đã đổi cấu trúc trong
        lúc kết quả khớp còn hiển thị (debounce 400ms chưa nổ) nên chỉ số cũ
        vẫn trong biên nhưng trỏ nhầm dòng. Dòng đích được tìm lại theo id +
        mô tả của item snapshot; không tìm được thì chỉ học alias và khớp lại,
        tuyệt đối không ghi đè dòng khác.
        """
        try:
            self.product_matcher.learn(raw_text, product.id)
        except Exception as error:
            QMessageBox.warning(self, "Không thể ghi nhớ ánh xạ", str(error))
            return
        table_row = (
            self.editor.model.row_for_item(snapshot_item)
            if snapshot_item is not None
            else -1
        )
        # apply_product phát content_changed → editor.changed → _mark_dirty
        # và _schedule_review_refresh (khớp lại sau khi áp).
        if table_row >= 0 and self.editor.model.apply_product(table_row, product):
            self.statusBar().showMessage(
                f"Đã học: “{raw_text}” → {product.code} — {product.name}", 6000
            )
        else:
            # Dòng không còn tìm lại được (bảng vừa đổi): chỉ khớp lại cho đúng.
            self.statusBar().showMessage(
                f"Đã học: “{raw_text}” → {product.code} — {product.name}; "
                "bảng đã thay đổi nên không điền lại dòng",
                6000,
            )
            self._schedule_review_refresh()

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
        # Bảng được nạp lại: kết quả OCR đã áp trước đó không còn trong bảng.
        self._ocr_applied_images.clear()
        # Hồ sơ khác: xóa ngay kết quả kiểm tra cũ rồi hẹn giờ khớp lại.
        self._clear_review_results()
        self._schedule_review_refresh()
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
        # Bảng được nạp lại: kết quả OCR đã áp trước đó không còn trong bảng.
        self._ocr_applied_images.clear()
        # Hồ sơ khác: xóa ngay kết quả kiểm tra cũ rồi hẹn giờ khớp lại.
        self._clear_review_results()
        self._schedule_review_refresh()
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
        # Lưu xong bảng được nạp lại (dòng trống bị dồn): khớp lại để ánh xạ
        # dòng khớp ↔ dòng bảng không bị lỗi thời.
        self._schedule_review_refresh()
        self.dirty = False
        self._confirm_reviewed_images(self.current_invoice.id)
        self._refresh_invoice_list(self.current_invoice.id)
        self.statusBar().showMessage("Đã lưu hồ sơ", 3000)
        return True

    def _confirm_reviewed_images(self, invoice_id: str) -> None:
        """Lưu hồ sơ thành công: ảnh 'review' ĐÃ áp vào bảng thành 'confirmed'.

        Ảnh 'review' mà kết quả OCR chưa từng vào bảng (hồ sơ bị đổi trong
        lúc chạy, hoặc người dùng giữ dữ liệu cũ khi được hỏi) giữ nguyên
        trạng thái để còn được kiểm tra; nếu không, ocr_status trong DB sẽ
        nói dối rằng dữ liệu đã được xác nhận.
        """
        for image in self.repository.list_images(invoice_id):
            if image.ocr_status != "review":
                continue
            if image.id not in self._ocr_applied_images:
                continue
            self._ocr_applied_images.discard(image.id)
            self._update_image_ocr_state(
                image.id,
                "confirmed",
                confidence=image.ocr_confidence,
                message=image.ocr_message,
            )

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

    def _load_edit_recipe(self, image: InvoiceImage) -> ImageEditRecipe:
        return self.image_service.recipe_for(image)

    def _preview_image(self) -> InvoiceImage | None:
        return self._editing_image

    def _preview_bytes_work(self, image: InvoiceImage, recipe: ImageEditRecipe) -> bytes:
        return self.image_service.preview_bytes(image, recipe)

    def _show_preview_bytes(self, image: InvoiceImage, data: bytes) -> None:
        pixmap = QPixmap()
        pixmap.loadFromData(data)
        self.image_viewer.set_preview_pixmap(pixmap)

    def _preview_render_failed(self, image: InvoiceImage, message: str) -> None:
        if self._editing_image is not None and self._editing_image.id == image.id:
            QMessageBox.warning(self, "Không thể tạo xem trước", message)

    def _detect_document_work(self, image: InvoiceImage, rotation: int) -> object:
        return self.image_service.detect_document(image, rotation=rotation)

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

    def _set_image_edit_locked(self, locked: bool) -> None:
        self.invoice_list.setEnabled(not locked)
        self.image_list.setEnabled(not locked)
        self.add_image_button.setEnabled(not locked)
        self.remove_image_button.setEnabled(not locked)
        self.new_action.setEnabled(not locked)
        self.open_action.setEnabled(not locked)
        self.add_image_action.setEnabled(not locked)
        self.delete_action.setEnabled(not locked)

    def _configure_ocr(self) -> bool:
        """Mở dialog Cấu hình OCR; trả về True khi người dùng xác nhận."""
        profile_path = migrate_legacy_api_profiles(self.data_dir)
        dialog = OcrConfigDialog(
            ApiProfileStore(profile_path),
            OcrApiClient(),
            current=self._ocr_config,
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        config = dialog.result_config()
        if config is None:
            return False
        self._ocr_config = config
        self.statusBar().showMessage("Đã cập nhật cấu hình OCR cho phiên này", 3000)
        return True

    def _request_ocr(self) -> None:
        image = self._selected_image
        if not isinstance(image, InvoiceImage) or self.current_invoice is None:
            return
        if self._ocr_pending:
            self.statusBar().showMessage(
                "Đang nhận dạng OCR một ảnh khác, vui lòng đợi hoàn tất", 3000
            )
            return
        if self._ocr_config is None and not self._configure_ocr():
            return
        config = self._ocr_config
        if config is None:
            return

        payload = self.repository.get_image_ocr_payload(image.id)
        if payload is not None and payload.original_ocr_json.strip():
            box = QMessageBox(self)
            box.setWindowTitle("Ảnh đã có kết quả OCR")
            box.setText(
                f"Ảnh “{image.original_name}” đã có kết quả OCR được lưu.\n"
                "Bạn muốn dùng lại kết quả đó hay gửi ảnh nhận dạng lại?"
            )
            use_saved_button = box.addButton(
                "Dùng kết quả đã lưu", QMessageBox.ButtonRole.AcceptRole
            )
            rerun_button = box.addButton(
                "Chạy lại API", QMessageBox.ButtonRole.DestructiveRole
            )
            box.addButton("Hủy", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(use_saved_button)
            box.exec()
            clicked = box.clickedButton()
            if clicked is use_saved_button:
                self._apply_saved_ocr_payload(image, payload)
                return
            if clicked is not rerun_button:
                return
        self._run_ocr(image, config)

    def _run_ocr(self, image: InvoiceImage, config: OcrRunConfig) -> None:
        """Gửi ảnh lên API OCR ở luồng nền; capture image/invoice tại thời điểm bấm."""
        invoice_id = image.invoice_id
        input_path = self.image_service.ocr_input_path(image)
        profile = config.profile
        api_key = config.api_key
        self._set_ocr_running(True, image.id)
        self._update_image_ocr_state(image.id, "processing")
        self.statusBar().showMessage(
            f"Đang nhận dạng OCR ảnh “{image.original_name}”…"
        )

        def work() -> object:
            image_bytes = input_path.read_bytes()
            return OcrApiClient().run(
                profile,
                image_bytes,
                api_key=api_key,
                filename=input_path.name,
                mime_type=OCR_MIME_TYPES.get(
                    input_path.suffix.lower(), "image/jpeg"
                ),
                prompt=profile.prompt_text,
            )

        def succeeded(result: object) -> None:
            self._set_ocr_running(False)
            if self.repository.get_image(image.id) is None:
                # Ảnh (hoặc cả hồ sơ) đã bị xóa trong lúc chờ API: bỏ kết
                # quả, không INSERT payload cho image_id không còn tồn tại
                # (PRAGMA foreign_keys=ON sẽ ném IntegrityError).
                self.statusBar().showMessage(
                    f"Ảnh “{image.original_name}” đã bị xóa trong lúc nhận "
                    "dạng; bỏ qua kết quả OCR",
                    6000,
                )
                return
            if not isinstance(result, OcrRunResult):
                message = "Kết quả OCR trả về không hợp lệ."
                self._update_image_ocr_state(image.id, "error", message=message)
                QMessageBox.warning(self, "Không thể nhận dạng OCR", message)
                return
            self.repository.save_image_ocr_payload(
                image.id,
                original_json=result.canonical.to_json(),
                raw_response=result.exchange.raw_response,
            )
            self._handle_ocr_result(image, invoice_id, result.canonical)

        def failed(message: str) -> None:
            self._set_ocr_running(False)
            summary = message.strip()[:OCR_MESSAGE_LIMIT] or "Lỗi không xác định."
            self._update_image_ocr_state(image.id, "error", message=summary)
            QMessageBox.warning(self, "Không thể nhận dạng OCR", summary)

        self._start_background(work, succeeded, failed)

    def _apply_saved_ocr_payload(
        self, image: InvoiceImage, payload: InvoiceImageOcrPayload
    ) -> None:
        """Dùng lại payload OCR đã lưu trong DB, không gọi API."""
        try:
            result = normalize_ocr_payload(json.loads(payload.original_ocr_json))
        except (ValueError, TypeError, json.JSONDecodeError):
            result = None
        if result is None:
            QMessageBox.warning(
                self,
                "Kết quả OCR đã lưu không hợp lệ",
                "Không đọc được kết quả OCR đã lưu; hãy chạy lại API.",
            )
            return
        self._handle_ocr_result(image, image.invoice_id, result)

    def _handle_ocr_result(
        self, image: InvoiceImage, invoice_id: str, result: OcrTableResult
    ) -> None:
        if result.status == "error" or not result.rows:
            message = (
                "; ".join(result.warnings)
                or "OCR không nhận dạng được dòng dữ liệu nào."
            )
            self._update_image_ocr_state(
                image.id, "error", message=message[:OCR_MESSAGE_LIMIT]
            )
            QMessageBox.warning(self, "Kết quả OCR chưa dùng được", message)
            return
        self._apply_ocr_result(image, invoice_id, result)

    def _apply_ocr_result(
        self, image: InvoiceImage, invoice_id: str, result: OcrTableResult
    ) -> None:
        confidence = _mean_ocr_confidence(result.rows)
        if self.current_invoice is None or self.current_invoice.id != invoice_id:
            # Hồ sơ đã đổi trong lúc chạy: không đụng bảng của hồ sơ khác.
            self._update_image_ocr_state(image.id, "review", confidence=confidence)
            self.statusBar().showMessage(
                f"OCR xong cho {image.original_name}; mở lại hồ sơ và bấm "
                "Nhận dạng OCR để áp dụng",
                7000,
            )
            return
        # Hỏi cả khi bảng vừa bị xóa trắng nhưng còn hoàn tác được: thay bảng
        # sẽ xóa sạch lịch sử undo nên dữ liệu đã gõ mất không khôi phục được.
        if self.editor.has_replaceable_content():
            answer = QMessageBox.question(
                self,
                "Bảng đang có dữ liệu",
                "Bảng đang có dữ liệu hoặc thao tác còn hoàn tác được.\n"
                "Thay bằng kết quả OCR? (Lịch sử hoàn tác sẽ bị xóa.)",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self._update_image_ocr_state(
                    image.id, "review", confidence=confidence
                )
                self.statusBar().showMessage(
                    "Đã lưu kết quả OCR; bảng giữ nguyên dữ liệu hiện tại", 5000
                )
                return
        self.editor.apply_ocr_rows([row.to_dict() for row in result.rows])
        self._mark_dirty()
        # Kết quả đã thật sự vào bảng: khi lưu hồ sơ mới được phép 'confirmed'.
        self._ocr_applied_images.add(image.id)
        self._update_image_ocr_state(image.id, "review", confidence=confidence)
        message = f"OCR nhận dạng {len(result.rows)} dòng"
        if result.warnings:
            message += f" • {len(result.warnings)} cảnh báo"
        self.statusBar().showMessage(message, 6000)

    def _update_image_ocr_state(
        self,
        image_id: str,
        status: str,
        *,
        confidence: float | None = None,
        message: str = "",
    ) -> InvoiceImage | None:
        updated = self.repository.update_image_ocr_status(
            image_id, status, confidence=confidence, message=message
        )
        if updated is not None:
            self._refresh_image_entry(updated)
        return updated

    def _refresh_image_entry(self, image: InvoiceImage) -> None:
        """Cập nhật caption/viewer cho đúng một ảnh, không reload danh sách."""
        for row in range(self.image_list.count()):
            item = self.image_list.item(row)
            data = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(data, InvoiceImage) or data.id != image.id:
                continue
            status = OCR_STATUS_LABELS.get(image.ocr_status, image.ocr_status)
            item.setData(Qt.ItemDataRole.UserRole, image)
            item.setText(f"{image.original_name}\n{row + 1:02d} • {status}")
            details = [
                str(self.image_service.thumbnail_path(image)),
                f"Trạng thái OCR: {status}",
            ]
            if image.ocr_confidence is not None:
                details.append(f"Độ tin cậy: {image.ocr_confidence:.0%}")
            if image.ocr_message:
                details.append(image.ocr_message)
            item.setToolTip("\n".join(details))
            break
        if self._selected_image is not None and self._selected_image.id == image.id:
            self._selected_image = image
            self.image_viewer.set_ocr_status(image.ocr_status, image.ocr_confidence)

    def _set_ocr_running(self, running: bool, image_id: str | None = None) -> None:
        """Khóa nút Nhận dạng OCR trong lúc chạy để chống bấm đúp.

        Dùng set_ocr_locked của viewer thay vì setEnabled trực tiếp: đổi ảnh
        trong lúc chạy làm set_image_data bật lại toàn bộ nút, còn khóa này
        được _set_tools_enabled tôn trọng nên nút OCR vẫn tắt.
        """
        self._ocr_pending = running
        self._ocr_image_id = image_id if running else None
        self.image_viewer.set_ocr_locked(running)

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
        self._ocr_applied_images.clear()
        self.dirty = False
        self.invoice_info.set_invoice(None)
        self.editor.set_invoice_items(None, [])
        self._review_timer.stop()
        self._clear_review_results()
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

    def _drop_background_results(self) -> bool:
        # Cửa sổ đang đóng: bỏ mọi callback nền muộn (OCR, import ảnh…)
        # để không đụng widget/DB sau khi người dùng đã thoát.
        return self._closing

    def _can_abort_ocr(self) -> bool:
        """Hỏi người dùng trước khi thoát lúc OCR đang chạy."""
        if not self._ocr_pending:
            return True
        answer = QMessageBox.question(
            self,
            "Đang nhận dạng OCR",
            "Ảnh đang được nhận dạng OCR. Thoát và bỏ kết quả đang chờ?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _abort_pending_ocr(self) -> None:
        """Thoát khi OCR còn chạy: chặn callback muộn, gỡ trạng thái 'processing'.

        Event loop sắp dừng nên callback succeeded/failed không còn cơ hội
        cập nhật trạng thái; nếu không gỡ tại đây, ảnh sẽ kẹt 'processing'
        trong DB tới lần mở app sau (được reset_stale_ocr_processing đỡ nốt
        trường hợp crash/mất điện).
        """
        self._closing = True
        if not self._ocr_pending:
            return
        image_id = self._ocr_image_id
        self._set_ocr_running(False)
        if image_id is not None:
            self.repository.update_image_ocr_status(
                image_id,
                "pending",
                message="Nhận dạng OCR bị hủy do đóng ứng dụng; hãy chạy lại.",
            )

    def closeEvent(self, event: QCloseEvent) -> None:
        if (
            self._can_abort_ocr()
            and self._can_leave_image_edit()
            and self._can_leave_current()
        ):
            # Ngừng lượt khớp lại đang hẹn giờ; kết quả nền muộn đã bị
            # _drop_background_results chặn qua cờ _closing.
            self._review_timer.stop()
            self._abort_pending_ocr()
            # Chỉ đóng cửa sổ lô khi thực sự thoát (user không bấm Cancel).
            self._close_batch_window()
            event.accept()
        else:
            event.ignore()
