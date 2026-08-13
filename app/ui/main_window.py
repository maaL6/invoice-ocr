from __future__ import annotations

import json
import re
import unicodedata
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QDate, QModelIndex, QRectF, QSize, QTimer, Qt
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QCloseEvent,
    QDragEnterEvent,
    QDropEvent,
    QIcon,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.database.repositories import InvoiceRepository
from app.database.product_repository import ProductRepository
from app.domain.invoice import Invoice, InvoiceImage, InvoiceImageOcrPayload, InvoiceItem
from app.domain.product import Product
from app.ocr.api_client import OcrApiClient, OcrRunResult
from app.ocr.models import (
    DEFAULT_TABLE_PROMPT,
    OcrTableResult,
    OcrTableRow,
    mime_type_for_path,
    normalize_ocr_payload,
)
from app.ocr.settings import OcrRunConfig, OcrSettingsStore
from app.services.image_service import (
    ImageService,
    PreparedOcrImage,
    SUPPORTED_IMAGE_EXTENSIONS,
)
from app.services.image_processing import ImageEditRecipe
from app.services.invoice_business_engine import (
    AUDIT_OK,
    AUDIT_UNKNOWN,
    AUDIT_WARNING_DATA,
    InvoiceAuditResult,
    InvoiceBusinessEngine,
    parse_decimal,
)
from app.services.invoice_excel_export import (
    InvoiceExcelExportService,
    InvoiceExportMetadata,
    InvoiceExportRow,
    next_available_export_path,
    parse_document_date,
)
from app.services.product_matcher import (
    MATCH_OK,
    MATCH_UNKNOWN,
    MATCH_WARNING,
    ProductMatcher,
    ProductMatchResult,
)
from app.ui.background_task import BackgroundDispatchMixin
from app.ui.image_edit_controller import ImageEditControllerMixin
from app.ui.image_viewer import ImageViewer, OCR_STATUS_LABELS
from app.ui.invoice_editor import InvoiceEditor
from app.ui.invoice_table import (
    InvoiceTableDraft,
    InvoiceTableEditor,
    InvoiceTableModel,
    RowFeedback,
)
from app.ui.ocr_config_dialog import OcrConfigDialog
from app.ui.history_dialog import HistoryDialog
from app.ui.export_selection_dialog import ExportSelectionDialog
from app.ui.product_catalog import ProductCatalogDialog

# Giới hạn độ dài thông điệp lỗi OCR lưu vào cột ocr_message.
OCR_MESSAGE_LIMIT = 300

# Sửa bảng xong chờ một nhịp ngắn rồi mới khớp lại để không chạy theo từng phím.
REVIEW_DEBOUNCE_MS = 400

# Ngưỡng của luồng người dùng cuối: mức trung bình vẫn tự điền nhưng phải giữ
# cảnh báo vàng; chỉ từ 90 điểm mới được xem là khớp chắc chắn.
AUTO_MATCH_REVIEW_THRESHOLD = 50.0
AUTO_MATCH_CONFIDENT_THRESHOLD = 90.0
EMPTY_IMAGE_DATE = QDate(1900, 1, 1)


@dataclass(frozen=True, slots=True)
class _BatchOcrInput:
    image: InvoiceImage
    image_bytes: bytes
    input_name: str
    mime_type: str


@dataclass(frozen=True, slots=True)
class _BatchOcrOutcome:
    image: InvoiceImage
    result: OcrRunResult | None = None
    error: str = ""


@dataclass(slots=True)
class _BulkOcrQueueEntry:
    image: InvoiceImage
    attempted_keys: set[str]


@dataclass(frozen=True, slots=True)
class _BulkOcrWorkResult:
    prepared: PreparedOcrImage | None = None
    result: OcrRunResult | None = None
    api_error: str = ""
    image_error: str = ""


@dataclass(slots=True)
class _InvoiceWorkspaceDraft:
    invoice: Invoice
    image_drafts: dict[str, InvoiceTableDraft]
    active_image_id: str


class ProfileDeletionDialog(QDialog):
    def __init__(
        self,
        invoices: list[Invoice],
        *,
        invoice_labeler,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Xóa hồ sơ")
        self.resize(560, 460)
        hint = QLabel(
            "Tick một hoặc nhiều hồ sơ, sau đó bấm Xóa hồ sơ đã chọn."
        )
        hint.setWordWrap(True)
        hint.setObjectName("mutedText")

        self.list_widget = QListWidget()
        self.list_widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        for invoice in invoices:
            item = QListWidgetItem(invoice_labeler(invoice))
            item.setData(Qt.ItemDataRole.UserRole, invoice.id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.list_widget.addItem(item)

        select_all = QPushButton("Chọn tất cả")
        select_all.clicked.connect(lambda: self._set_all(Qt.CheckState.Checked))
        clear_all = QPushButton("Bỏ chọn")
        clear_all.clicked.connect(lambda: self._set_all(Qt.CheckState.Unchecked))
        self.delete_button = QPushButton("Xóa hồ sơ đã chọn")
        self.delete_button.setObjectName("subtleButton")

        quick_actions = QHBoxLayout()
        quick_actions.addWidget(select_all)
        quick_actions.addWidget(clear_all)
        quick_actions.addStretch(1)
        quick_actions.addWidget(self.delete_button)

        layout = QVBoxLayout(self)
        layout.addWidget(hint)
        layout.addLayout(quick_actions)
        layout.addWidget(self.list_widget, 1)

    def _set_all(self, state: Qt.CheckState) -> None:
        for row in range(self.list_widget.count()):
            self.list_widget.item(row).setCheckState(state)

    def checked_invoice_ids(self) -> list[str]:
        return [
            str(item.data(Qt.ItemDataRole.UserRole))
            for row in range(self.list_widget.count())
            if (item := self.list_widget.item(row)).checkState()
            == Qt.CheckState.Checked
        ]

def _mean_ocr_confidence(rows: tuple[OcrTableRow, ...]) -> float | None:
    """Trung bình confidence của các dòng có confidence; None nếu không có."""
    values = [row.confidence for row in rows if row.confidence is not None]
    if not values:
        return None
    return sum(values) / len(values)


class SidebarImageItemDelegate(QStyledItemDelegate):
    """Delegate vẽ nền màu vàng (chưa xác nhận) hoặc xanh (đã xác nhận) cho các mục ảnh ở thanh bên."""

    def __init__(
        self,
        is_confirmed_func: Callable[[InvoiceImage], bool],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.is_confirmed_func = is_confirmed_func

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        image = index.data(Qt.ItemDataRole.UserRole)
        is_confirmed = (
            self.is_confirmed_func(image)
            if isinstance(image, InvoiceImage)
            else False
        )

        bg_color = QColor("#d9f4e3") if is_confirmed else QColor("#fff1cc")
        border_color = QColor("#a2e2b8") if is_confirmed else QColor("#f3d382")

        is_selected = bool(option.state & QStyle.StateFlag.State_Selected)
        is_hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        if is_selected:
            border_pen = QPen(QColor("#1976b9"), 2)
        elif is_hovered:
            border_pen = QPen(QColor("#1976b9"), 1)
        else:
            border_pen = QPen(border_color, 1)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(option.rect).adjusted(1.5, 1.5, -1.5, -1.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 6, 6)

        painter.fillPath(path, QBrush(bg_color))
        painter.setPen(border_pen)
        painter.drawPath(path)
        painter.restore()

        clean_option = QStyleOptionViewItem(option)
        clean_option.state &= ~QStyle.StateFlag.State_Selected
        clean_option.state &= ~QStyle.StateFlag.State_HasFocus

        dark_text = QColor("#17202a")
        clean_option.palette.setColor(
            QPalette.ColorGroup.Normal, QPalette.ColorRole.Text, dark_text
        )
        clean_option.palette.setColor(
            QPalette.ColorGroup.Active, QPalette.ColorRole.Text, dark_text
        )
        clean_option.palette.setColor(
            QPalette.ColorGroup.Normal, QPalette.ColorRole.HighlightedText, dark_text
        )
        clean_option.palette.setColor(
            QPalette.ColorGroup.Active, QPalette.ColorRole.HighlightedText, dark_text
        )

        super().paint(painter, clean_option, index)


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
        self.ocr_settings_store = OcrSettingsStore(
            self.data_dir / "ocr_settings.json"
        )
        # Một profile production với pool API key lưu trong JSON của ứng dụng.
        loaded_ocr_config = self.ocr_settings_store.load()
        self._ocr_config = (
            replace(
                loaded_ocr_config,
                profile=replace(
                    loaded_ocr_config.profile,
                    prompt_text=DEFAULT_TABLE_PROMPT,
                ),
            )
            if loaded_ocr_config is not None
            else None
        )
        self._ocr_pending = False
        # Ảnh đang được gửi OCR (để gỡ trạng thái 'processing' khi đóng app).
        self._ocr_image_id: str | None = None
        self._ocr_running_image_ids: set[str] = set()
        self._bulk_ocr_id: str | None = None
        self._bulk_ocr_queue: deque[_BulkOcrQueueEntry] = deque()
        self._bulk_ocr_keys: tuple[str, ...] = ()
        self._bulk_ocr_reserve_keys: deque[str] = deque()
        self._bulk_ocr_busy_keys: set[str] = set()
        self._bulk_ocr_disabled_keys: set[str] = set()
        self._bulk_ocr_total = 0
        self._bulk_ocr_done = 0
        self._bulk_ocr_success = 0
        self._bulk_ocr_reused = 0
        self._bulk_ocr_errors: list[str] = []
        self._bulk_ocr_parallelism = 1
        self._bulk_ocr_key_cursor = 0
        self._confirmed_ocr_images: set[str] = set()
        self._unconfirmed_ocr_images: set[str] = set()
        # Cửa sổ đang đóng: _drop_background_results bỏ mọi callback nền muộn.
        self._closing = False
        self.current_invoice: Invoice | None = None
        self.dirty = False
        self._changing_selection = False
        self._selected_image: InvoiceImage | None = None
        self._active_image_id: str = ""
        self._persisted_table_revision = -1
        self._thumbnail_icon_cache: dict[tuple[str, str], QIcon] = {}
        self._image_preview_cache: dict[tuple[str, int], bytes] = {}
        self._image_item_drafts: dict[str, InvoiceTableDraft] = {}
        self._invoice_workspace_drafts: dict[str, _InvoiceWorkspaceDraft] = {}
        self._dirty_invoice_ids: set[str] = set()
        self._editing_image: InvoiceImage | None = None
        self._edit_recipe = ImageEditRecipe()
        self._init_background_dispatch()
        self._preview_generation = 0
        self._image_display_generation = 0
        self._image_save_pending = False
        self._image_import_pending = False
        self._syncing_image_metadata = False

        self.setWindowTitle("Phần Mềm Xuất Kho")
        self.setMinimumSize(1200, 680)
        self.resize(1600, 880)
        self.setAcceptDrops(True)

        self.invoice_combo = QComboBox()
        self.invoice_combo.setObjectName("invoiceCombo")
        self.invoice_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.invoice_combo.setMinimumContentsLength(18)
        self.invoice_combo.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.invoice_combo.setFixedHeight(34)
        self.invoice_combo.currentIndexChanged.connect(self._invoice_selected)
        self.rename_invoice_button = QPushButton("Đổi tên")
        self.rename_invoice_button.setObjectName("renameInvoiceButton")
        self.rename_invoice_button.setToolTip("Đổi tên hồ sơ đang chọn")
        self.rename_invoice_button.setFixedSize(70, 34)
        self.rename_invoice_button.clicked.connect(self._rename_selected_invoice)

        self.image_list = QListWidget()
        self.image_list.setObjectName("imageList")
        self.image_list.setItemDelegate(
            SidebarImageItemDelegate(self._is_image_confirmed, self.image_list)
        )
        self.image_list.setIconSize(QSize(60, 52))
        self.image_list.setSpacing(1)
        self.image_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.image_list.setWordWrap(True)
        self.image_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.image_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.image_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.image_list.model().rowsMoved.connect(
            lambda *_args: QTimer.singleShot(0, self._persist_image_order)
        )
        self.image_list.currentItemChanged.connect(self._image_selected)
        self.select_images_button = QPushButton("Chọn")
        self.select_images_button.setObjectName("subtleButton")
        self.select_images_button.setCheckable(True)
        self.select_images_button.setToolTip("Bật chọn nhiều ảnh để xóa hàng loạt")
        self.select_images_button.toggled.connect(self._toggle_image_multi_select)

        self.add_image_button = QPushButton("+ Thêm ảnh")
        self.add_image_button.clicked.connect(self._choose_images)
        self.remove_image_button = QPushButton("Xóa ảnh")
        self.remove_image_button.setObjectName("subtleButton")
        self.remove_image_button.clicked.connect(self._delete_selected_image)
        self.sort_images_button = QPushButton("Sắp xếp theo tên")
        self.sort_images_button.setObjectName("subtleButton")
        self.sort_images_button.clicked.connect(self._sort_images_by_name)
        self.image_date_input = QDateEdit()
        self.image_date_input.setCalendarPopup(True)
        self.image_date_input.setDisplayFormat("dd/MM/yyyy")
        self.image_date_input.setMinimumDate(EMPTY_IMAGE_DATE)
        self.image_date_input.setSpecialValueText("Chưa có ngày")
        self.image_date_input.setKeyboardTracking(False)
        self.image_date_input.setDate(EMPTY_IMAGE_DATE)
        self.image_date_input.setToolTip("Ngày dùng cho ảnh đang chọn")
        self.image_date_input.dateChanged.connect(self._save_selected_image_metadata)
        self.image_date_toggle = QToolButton()
        self.image_date_toggle.setObjectName("imageDateToggle")
        self.image_date_toggle.setText("✓")
        self.image_date_toggle.setCheckable(True)
        self.image_date_toggle.setFixedSize(26, 26)
        self.image_date_toggle.setToolTip(
            "Bật/tắt ngày ảnh khi xuất Excel cho toàn bộ hồ sơ"
        )
        self.image_date_toggle.toggled.connect(self._toggle_image_dates)
        self.image_note_input = QLineEdit()
        self.image_note_input.setPlaceholderText("Ghi chú của ảnh (không bắt buộc)")
        self.image_note_input.editingFinished.connect(self._save_selected_image_metadata)
        self.image_note_toggle = QToolButton()
        self.image_note_toggle.setObjectName("imageNoteToggle")
        self.image_note_toggle.setText("✓")
        self.image_note_toggle.setCheckable(True)
        self.image_note_toggle.setFixedSize(26, 26)
        self.image_note_toggle.setToolTip(
            "Bật/tắt ghi chú ảnh khi xuất Excel cho toàn bộ hồ sơ"
        )
        self.image_note_toggle.toggled.connect(self._toggle_image_notes)

        self._sidebar_width = 260
        self.sidebar = self._build_sidebar()
        self.image_viewer = ImageViewer(show_edit_controls=False)
        self.image_viewer.ocr_requested.connect(self._request_ocr)
        self.image_viewer.ocr_all_requested.connect(self._request_all_ocr)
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
        self.editor.changed.connect(self._invalidate_active_confirmation)
        self.editor.changed.connect(self._schedule_review_refresh)
        self.editor.product_lookup_requested.connect(self._choose_product)
        self.editor.confirmation_requested.connect(self._confirm_active_image)
        self.editor.model.product_applied.connect(self._on_table_product_applied)
        self._suppress_product_alias_signal = False

        # Engine khớp sản phẩm dựng LƯỜI qua property product_matcher: tránh
        # đọc danh mục khi khởi động và không đòi hỏi bảng products lúc dựng
        # cửa sổ (một số test dựng MainWindow với repository tối giản).
        self._product_matcher: ProductMatcher | None = None
        self.business_engine = InvoiceBusinessEngine()
        self._review_matches: list[ProductMatchResult] = []
        # Thế hệ kết quả: worker cũ về muộn (đã có lượt khớp mới hơn) bị bỏ.
        self._review_generation = 0
        self._review_timer = QTimer(self)
        self._review_timer.setSingleShot(True)
        self._review_timer.setInterval(REVIEW_DEBOUNCE_MS)
        self._review_timer.timeout.connect(self._run_review_refresh)

        data_workspace = QWidget()
        data_workspace.setObjectName("dataWorkspace")
        # Bảng có nhiều cột nên minimumSizeHint rất rộng. Cho phép splitter thu gọn
        # khung dữ liệu ở màn hình nhỏ; người dùng vẫn cuộn ngang trong bảng khi cần.
        data_workspace.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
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
        self._build_status_indicators()
        self.statusBar().showMessage("Sẵn sàng")
        # Phiên trước có thể thoát giữa lúc OCR chạy: gỡ 'processing' mồ côi
        # để ảnh không hiển thị "Đang nhận dạng" vô thời hạn.
        self.repository.reset_stale_ocr_processing(
            message="Nhận diện bị gián đoạn ở phiên trước; hãy chạy lại."
        )
        self.repository.ensure_default_invoice_names()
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

        profile_selector = QHBoxLayout()
        profile_selector.setContentsMargins(0, 0, 0, 0)
        profile_selector.setSpacing(6)
        profile_selector.addWidget(self.invoice_combo, 1)
        self.image_title = QLabel("Ảnh đính kèm (0)")
        self.image_title.setObjectName("sectionTitle")
        image_header = QHBoxLayout()
        image_header.setContentsMargins(0, 0, 0, 0)
        image_header.addWidget(self.image_title)
        image_header.addStretch(1)
        image_header.addWidget(self.select_images_button)
        drop_hint = QLabel("Có thể kéo ảnh vào cửa sổ")
        drop_hint.setObjectName("mutedText")

        image_buttons = QHBoxLayout()
        image_buttons.setContentsMargins(0, 0, 0, 0)
        image_buttons.addWidget(self.add_image_button)
        image_buttons.addWidget(self.remove_image_button)

        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 16, 14, 14)
        layout.addLayout(sidebar_header)
        layout.addSpacing(4)
        layout.addLayout(profile_selector)
        layout.addSpacing(10)
        layout.addLayout(image_header)
        layout.addWidget(drop_hint)
        layout.addSpacing(4)
        layout.addWidget(self.image_list, 1)
        layout.addWidget(self.sort_images_button)
        layout.addLayout(image_buttons)
        image_date_row = QHBoxLayout()
        image_date_row.setContentsMargins(0, 0, 0, 0)
        image_date_row.setSpacing(5)
        image_date_row.addWidget(self.image_date_input, 1)
        image_date_row.addWidget(self.image_date_toggle)
        layout.addLayout(image_date_row)
        image_note_row = QHBoxLayout()
        image_note_row.setContentsMargins(0, 0, 0, 0)
        image_note_row.setSpacing(5)
        image_note_row.addWidget(self.image_note_input, 1)
        image_note_row.addWidget(self.image_note_toggle)
        layout.addLayout(image_note_row)
        return panel

    def _build_actions(self) -> None:
        style = self.style()
        self.new_action = QAction(
            style.standardIcon(QStyle.StandardPixmap.SP_FileIcon), "Tạo hồ sơ", self
        )
        self.new_action.setShortcut(QKeySequence.StandardKey.New)
        self.new_action.triggered.connect(self._create_invoice)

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
            style.standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton), "Lưu hồ sơ", self
        )
        self.save_action.setShortcut(QKeySequence.StandardKey.Save)
        self.save_action.triggered.connect(self._save_current)

        self.delete_action = QAction(
            style.standardIcon(QStyle.StandardPixmap.SP_TrashIcon), "Xóa hồ sơ", self
        )
        self.delete_action.setShortcut(QKeySequence("Ctrl+Delete"))
        self.delete_action.triggered.connect(self._open_profile_deletion_dialog)

        self.catalog_action = QAction("Danh mục sản phẩm", self)
        self.catalog_action.setShortcut(QKeySequence("Ctrl+Shift+P"))
        self.catalog_action.setEnabled(False)
        self.catalog_action.triggered.connect(self._open_product_catalog)

        self.export_action = QAction(
            self.style().standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton),
            "Xuất Excel hàng loạt…",
            self,
        )
        self.export_action.setShortcuts(
            [QKeySequence("Ctrl+E"), QKeySequence("Ctrl+Shift+O")]
        )
        self.export_action.triggered.connect(self._export_current)

        self.history_action = QAction("Lịch sử hồ sơ…", self)
        self.history_action.setShortcut(QKeySequence("Ctrl+H"))
        self.history_action.triggered.connect(self._open_history)

        # Alias tương thích cho mã/tests cũ; UI chỉ hiển thị một action xuất.
        self.batch_ocr_action = self.export_action

        self.ocr_config_action = QAction("Cài đặt", self)
        self.ocr_config_action.setToolTip("Cấu hình OCR")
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
        toolbar.addAction(self.save_action)
        toolbar.addAction(self.export_action)
        toolbar.addAction(self.toggle_sidebar_action)

        spacer = QWidget(toolbar)
        spacer.setObjectName("mainToolbarSpacer")
        spacer.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        toolbar.addWidget(spacer)

        toolbar.addAction(self.delete_action)
        toolbar.addAction(self.catalog_action)
        toolbar.addAction(self.ocr_config_action)
        self.addToolBar(toolbar)

    def _open_product_catalog(self) -> None:
        if self.current_invoice is None:
            QMessageBox.information(
                self, "Chưa có hồ sơ", "Hãy tạo hoặc mở một hồ sơ trước khi xem báo giá."
            )
            return
        dialog = ProductCatalogDialog(
            self.product_repository,
            catalog_name=self.current_invoice.document_number,
            prepare_import=self._prepare_catalog_import,
            parent=self,
        )
        # Nhập Excel trong dialog phải nạp lại cache để lượt kiểm tra nền
        # không tiếp tục đối chiếu danh mục cũ.
        dialog.catalog_changed.connect(self._on_catalog_changed)
        dialog.exec()

    def _prepare_catalog_import(self) -> bool:
        """Persist table drafts before a catalog transaction can reprice them."""
        return self._save_current()

    def _on_catalog_changed(self, replace_catalog: bool = False) -> None:
        """Danh mục vừa đổi (nhập Excel…): nạp lại cache khớp rồi hẹn khớp lại.

        Không có bước này, ProductMatcher giữ danh mục cũ vô thời hạn: bảng vẫn
        báo chưa khớp với sản phẩm đã nhập và áp giá cũ cho tới khi khởi động lại
        app hoặc học một alias mới.
        """
        if self._product_matcher is not None:
            self._product_matcher.reload_cache()
        if replace_catalog and self.current_invoice is not None:
            invoice_id = self.current_invoice.id
            active_image_id = self._active_image_id
            self._invoice_workspace_drafts.pop(invoice_id, None)
            self._image_item_drafts = {}
            if self._load_invoice(invoice_id) and active_image_id:
                for row in range(self.image_list.count()):
                    image = self.image_list.item(row).data(Qt.ItemDataRole.UserRole)
                    if isinstance(image, InvoiceImage) and image.id == active_image_id:
                        self.image_list.setCurrentRow(row)
                        break
        self._schedule_review_refresh()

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
            self.product_repository,
            select_mode=True,
            catalog_name=self.current_invoice.document_number,
            prepare_import=self._prepare_catalog_import,
            parent=self,
        )
        # Dialog chọn cũng có nút "Nhập từ Excel…" nên vẫn phải nạp lại cache.
        dialog.catalog_changed.connect(self._on_catalog_changed)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        product = dialog.selected_product()
        if product is not None and self.editor.apply_product(product):
            self.statusBar().showMessage(f"Đã điền sản phẩm: {product.name}", 3500)

    def _on_table_product_applied(self, row: int, product_value: object) -> None:
        """Ghi nhớ alias tiềm năng; học khi ảnh được xác nhận thành công."""
        if self._suppress_product_alias_signal or not isinstance(product_value, Product):
            return
        item = self.editor.model.item_at(row)
        if item is None or not item.ocr_source_text.strip():
            return
        self.editor.model.mark_alias_candidate(item.id)

    def _invalidate_active_confirmation(self) -> None:
        if self._active_image_id:
            self._confirmed_ocr_images.discard(self._active_image_id)
            image = self.repository.get_image(self._active_image_id)
            if image is not None and image.ocr_status == "confirmed":
                # Ghi xuống ngay để app/crash không mở lại dữ liệu đang sửa
                # như thể ảnh vẫn còn được xác nhận.
                updated = self._update_image_ocr_state(
                    image.id,
                    "review",
                    confidence=image.ocr_confidence,
                    message=image.ocr_message,
                )
                if updated is not None:
                    self._unconfirmed_ocr_images.discard(image.id)
            else:
                self._refresh_status_indicators()

    def _confirm_active_image(self) -> None:
        if self.current_invoice is None or not self._active_image_id:
            self.statusBar().showMessage("Chưa có ảnh để xác nhận", 3000)
            return
        if not self.editor.confirm_all_rows():
            self.statusBar().showMessage("Bảng chưa có dữ liệu để xác nhận", 3000)
            return
        # Xác nhận của người dùng là mốc chốt dữ liệu hiện tại. Hủy lượt kiểm
        # tra đã được hẹn và vô hiệu mọi worker đang chạy trên snapshot cũ;
        # nếu callback cũ tự điền sản phẩm sau đây, content_changed sẽ làm ảnh
        # vừa chuyển xanh bị hủy xác nhận ngay lập tức.
        self._review_timer.stop()
        self._review_generation += 1
        self._review_matches = []
        self.editor.clear_review_feedback()
        image = self.repository.get_image(self._active_image_id)
        if image is None:
            self.editor.model.clear_confirmations()
            self.statusBar().showMessage("Ảnh không còn tồn tại để xác nhận", 4000)
            return
        items = self.editor.invoice_items()
        for item in items:
            item.image_id = self._active_image_id
        try:
            _saved_items, confirmed_image = self.repository.confirm_image_items(
                self.current_invoice.id,
                self._active_image_id,
                items,
                confidence=image.ocr_confidence,
                message=image.ocr_message,
            )
        except Exception as error:
            self.editor.model.clear_confirmations()
            self._confirmed_ocr_images.discard(self._active_image_id)
            self._unconfirmed_ocr_images.add(self._active_image_id)
            self._refresh_status_indicators()
            QMessageBox.critical(
                self, "Không thể xác nhận ảnh", f"Không thể lưu ảnh đã xác nhận:\n{error}"
            )
            return

        self._confirmed_ocr_images.discard(self._active_image_id)
        self._unconfirmed_ocr_images.discard(self._active_image_id)
        self._refresh_image_entry(confirmed_image)
        self._update_current_invoice_combo_label()

        alias_errors: list[str] = []
        for candidate in self.editor.alias_learning_candidates():
            if candidate.product_id is None:
                continue
            product = self.product_repository.get(candidate.product_id)
            if product is None:
                continue
            try:
                if self._learn_product_alias(candidate.ocr_source_text, product):
                    self.editor.model.mark_alias_learned(candidate.id)
            except Exception as error:
                alias_errors.append(str(error))

        self._persisted_table_revision = self.editor.model.revision
        self._cache_active_image_items()
        if alias_errors:
            self.statusBar().showMessage(
                "Đã xác nhận và lưu ảnh; chưa thể cập nhật một số alias", 5000
            )
        else:
            self.statusBar().showMessage("Đã xác nhận và lưu ảnh", 4000)

    def _learn_product_alias(self, raw_text: str, product: Product) -> bool:
        """Ghi alias có xác nhận nếu chuỗi OCR đang thuộc sản phẩm khác."""
        raw_text = raw_text.strip()
        if not raw_text:
            return True
        current = self.product_repository.product_for_exact_alias(raw_text)
        if current is not None and current.id != product.id:
            answer = QMessageBox.question(
                self,
                "Alias có nhiều cách hiểu",
                f"“{raw_text}” hiện cũng được ghi nhớ cho:\n"
                f"{current.code} — {current.name}\n\n"
                f"Ghi nhớ thêm lựa chọn {product.code} — {product.name}?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return False
        try:
            self.product_matcher.learn(raw_text, product.id)
        except Exception as error:
            QMessageBox.warning(self, "Không thể ghi nhớ ánh xạ", str(error))
            return False
        self.statusBar().showMessage(
            f"Đã học: “{raw_text}” → {product.code} — {product.name}", 6000
        )
        return True

    @property
    def product_matcher(self) -> ProductMatcher:
        """Engine khớp sản phẩm dựng lười ở lần dùng đầu tiên."""
        if self._product_matcher is None:
            self._product_matcher = ProductMatcher(
                self.product_repository,
                ok_threshold=AUTO_MATCH_CONFIDENT_THRESHOLD,
                warning_threshold=AUTO_MATCH_REVIEW_THRESHOLD,
            )
        return self._product_matcher

    def _set_product_catalog_scope(self, invoice_id: str | None) -> None:
        """Atomically switch every product lookup to the active invoice catalog."""
        if hasattr(self, "catalog_action"):
            self.catalog_action.setEnabled(bool(invoice_id))
        if self.product_repository.invoice_id == invoice_id:
            return
        # Invalidate background review results before exposing a different catalog.
        self._review_generation += 1
        self.product_repository.set_invoice(invoice_id)
        if self._product_matcher is not None:
            self._product_matcher.reload_cache()

    def _schedule_review_refresh(self) -> None:
        """Hẹn tự khớp/đối soát; gõ liên tục chỉ chạy một lượt cuối."""
        if self._closing:
            # Cell editor còn mở có thể commit dữ liệu trong lúc cửa sổ đang
            # đóng; không hẹn giờ nữa để timer khỏi chạy khi DB đã giải phóng.
            return
        # Vô hiệu worker đang chạy NGAY khi dữ liệu đổi, không đợi timer 400ms.
        self._review_generation += 1
        if self.current_invoice is not None:
            self.editor.set_review_pending()
        self._review_timer.start()

    @staticmethod
    def _row_feedback(
        match: ProductMatchResult, audit: InvoiceAuditResult
    ) -> RowFeedback | None:
        messages: list[str] = []
        level = "ok"
        if match.status == MATCH_UNKNOWN or match.product is None:
            level = "error"
            if match.match_type == "ALIAS_NOT_IN_CATALOG":
                messages.append(
                    "Đã nhận diện sản phẩm qua alias dùng chung nhưng sản phẩm "
                    "không có trong báo giá của hồ sơ này."
                )
            else:
                messages.append("Chưa tìm thấy sản phẩm phù hợp trong danh mục.")
        elif match.status != MATCH_OK:
            level = "warning"
            messages.append(
                f"Khớp ở mức cần xem lại: {match.product.code} — "
                f"{match.product.name} ({match.score:.1f}%)."
            )
        if audit.status != AUDIT_OK and audit.warning_msg:
            if audit.status in {AUDIT_UNKNOWN, AUDIT_WARNING_DATA}:
                level = "error"
            elif level == "ok":
                level = "warning"
            messages.append(audit.warning_msg)
        if not messages:
            return None
        return RowFeedback(level=level, tooltip="\n".join(messages))

    @staticmethod
    def _is_exact_manual_product_name(value: str, product: Product) -> bool:
        """So tên người dùng với tên canonical, không dùng fuzzy hay bỏ dấu."""
        normalize = lambda text: unicodedata.normalize(  # noqa: E731
            "NFC", " ".join(text.split())
        ).casefold()
        return bool(value.strip()) and normalize(value) == normalize(product.name)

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
        table_revision = self.editor.model.revision
        snapshot = self.editor.content_rows()
        if not snapshot:
            self._clear_review_results()
            return
        items = [item for _row, item in snapshot]
        matcher = self.product_matcher
        engine = self.business_engine

        def work() -> object:
            match_inputs = [
                replace(item, description=item.ocr_source_text)
                if item.product_id is not None and item.ocr_source_text.strip()
                else item
                for item in items
            ]
            matches = matcher.match_rows(match_inputs)
            return matches, engine.process_rows(items, matches)

        def succeeded(result: object) -> None:
            if generation != self._review_generation:
                # Đã có lượt kiểm tra mới hơn: bỏ kết quả cũ.
                return
            if self.current_invoice is None or self.current_invoice.id != invoice_id:
                # Hồ sơ đã đổi trong lúc worker chạy: không đổ dữ liệu hồ sơ cũ.
                return
            if self.editor.model.revision != table_revision:
                # Bảng đã đổi nhưng callback content_changed/timer chưa kịp xử
                # lý: không hiển thị kết quả của snapshot cũ.
                return
            matches, audits = result  # type: ignore[misc]
            self._review_matches = list(matches)
            manual_match_rejected_ids = {
                item.id
                for item, match in zip(items, matches, strict=True)
                if self.editor.model.requires_exact_product_match(item.id)
                and not (
                    match.status == MATCH_OK
                    and match.product is not None
                    and self._is_exact_manual_product_name(
                        item.description, match.product
                    )
                )
            }
            assignments = [
                (
                    item,
                    match.product,
                    RowFeedback(
                        level="warning",
                        tooltip=(
                            "Đã tự khớp ở mức cần xem lại: "
                            f"{match.product.code} — {match.product.name} "
                            f"({match.score:.1f}%).\n"
                            "Hãy kiểm tra lại sản phẩm này."
                        ),
                    )
                    if match.status == MATCH_WARNING
                    else None,
                )
                for item, match in zip(items, matches, strict=True)
                if item.product_id is None
                and item.id not in manual_match_rejected_ids
                and match.product is not None
                and (
                    match.status == MATCH_OK
                    or (
                        match.status == MATCH_WARNING
                        and matcher.warning_threshold
                        <= match.score
                        < matcher.ok_threshold
                    )
                )
            ]
            if assignments and self.editor.model.apply_background_matches(assignments):
                # content_changed đã hẹn lượt kiểm tra mới cho dữ liệu vừa tự điền.
                return
            feedback: dict[str, RowFeedback] = {}
            for item, match, audit in zip(items, matches, audits, strict=True):
                if self.editor.model.is_item_confirmed(item.id):
                    continue
                if item.id in manual_match_rejected_ids:
                    feedback[item.id] = RowFeedback(
                        level="warning",
                        tooltip=(
                            "Tên người dùng nhập không trùng chính xác với sản phẩm "
                            "trong danh mục. Hệ thống giữ nguyên nội dung; hãy chọn "
                            "một sản phẩm từ gợi ý nếu muốn liên kết sản phẩm."
                        ),
                    )
                    continue
                row_feedback = self._row_feedback(match, audit)
                if row_feedback is not None:
                    feedback[item.id] = row_feedback
            self.editor.show_review_feedback(
                feedback,
                total=len(items),
            )
        def failed(message: str) -> None:
            if generation != self._review_generation:
                return
            self.editor.review_status.setText("Không thể tự kiểm tra dữ liệu")
            self.statusBar().showMessage(f"Không thể tự kiểm tra: {message}", 6000)

        self._start_background(work, succeeded, failed)

    def _clear_review_results(self) -> None:
        """Xóa cảnh báo trực tiếp và vô hiệu kết quả nền đang chạy."""
        self._review_generation += 1
        self._review_matches = []
        self.editor.clear_review_feedback()

    def _effective_invoice(self, invoice: Invoice) -> Invoice:
        workspace = self._invoice_workspace_drafts.get(invoice.id)
        if workspace is not None:
            return workspace.invoice
        if self.current_invoice is not None and self.current_invoice.id == invoice.id:
            return self.invoice_info.invoice_value()
        return invoice

    def _actual_invoice_status(self, invoice: Invoice) -> str:
        effective = self._effective_invoice(invoice)
        images = self.repository.list_images(invoice.id)
        image_statuses = [
            (
                "confirmed"
                if image.id in self._confirmed_ocr_images
                else (
                    "review"
                    if image.id in self._unconfirmed_ocr_images
                    else image.ocr_status
                )
            )
            for image in images
        ]
        if images and all(status == "confirmed" for status in image_statuses):
            return "Đã hoàn tất"

        workspace = self._invoice_workspace_drafts.get(invoice.id)
        has_draft_items = bool(
            workspace
            and any(
                draft.editable_items()
                for draft in workspace.image_drafts.values()
            )
        )
        has_live_items = bool(
            self.current_invoice is not None
            and self.current_invoice.id == invoice.id
            and self.editor.invoice_items()
        )
        has_saved_items = bool(self.repository.list_items(invoice.id))
        has_information = any(
            value.strip()
            for value in (
                effective.seller,
                effective.receiver,
                effective.address,
                effective.tax_code,
                effective.creator,
                effective.notes,
            )
        )
        if images or has_draft_items or has_live_items or has_saved_items or has_information:
            return "Đang nhập"
        return "Chưa nhập"

    def _invoice_combo_text(self, invoice: Invoice) -> str:
        effective = self._effective_invoice(invoice)
        title = (
            effective.document_number.strip()
            or InvoiceRepository.DEFAULT_INVOICE_NAME
        )
        return f"{title} — {self._actual_invoice_status(invoice)}"

    def _refresh_invoice_list(self, select_id: str | None = None) -> None:
        invoices = self.repository.list_all()
        self._changing_selection = True
        self.invoice_combo.blockSignals(True)
        self.invoice_combo.clear()
        self.invoice_combo.addItem("Chọn hồ sơ…", None)
        selected_index = 0
        for invoice in invoices:
            self.invoice_combo.addItem(self._invoice_combo_text(invoice), invoice.id)
            index = self.invoice_combo.count() - 1
            self.invoice_combo.setItemData(
                index,
                f"Cập nhật: {invoice.updated_at}",
                Qt.ItemDataRole.ToolTipRole,
            )
            if invoice.id == select_id:
                selected_index = index
        self.invoice_combo.setCurrentIndex(selected_index)
        self.invoice_combo.blockSignals(False)
        self._changing_selection = False
        self.rename_invoice_button.setEnabled(selected_index > 0)
        if not invoices:
            self._clear_workspace()

    def _update_current_invoice_combo_label(self) -> None:
        if self._closing or self.current_invoice is None:
            return
        index = self.invoice_combo.findData(self.current_invoice.id)
        if index >= 0:
            invoice = self.repository.get(self.current_invoice.id) or self.current_invoice
            self.invoice_combo.setItemText(index, self._invoice_combo_text(invoice))

    def _rename_selected_invoice(self) -> None:
        invoice_id = self.current_invoice.id if self.current_invoice is not None else ""
        if not invoice_id:
            return
        workspace = self._invoice_workspace_drafts.get(invoice_id)
        invoice = workspace.invoice if workspace is not None else self.repository.get(invoice_id)
        if invoice is None:
            QMessageBox.warning(self, "Không tìm thấy", "Hồ sơ này không còn tồn tại.")
            self._refresh_invoice_list(
                self.current_invoice.id if self.current_invoice is not None else None
            )
            return
        name, accepted = QInputDialog.getText(
            self,
            "Đổi tên hồ sơ",
            "Tên hồ sơ:",
            QLineEdit.EchoMode.Normal,
            invoice.document_number,
        )
        if not accepted:
            return
        name = name.strip()
        if not name:
            QMessageBox.warning(
                self,
                "Tên hồ sơ không hợp lệ",
                "Tên hồ sơ không được để trống.",
            )
            return
        try:
            renamed = self.repository.rename_invoice(invoice.id, name)
        except Exception as error:
            QMessageBox.critical(self, "Không thể đổi tên hồ sơ", str(error))
            return

        if workspace is not None:
            workspace.invoice = replace(
                workspace.invoice,
                document_number=renamed.document_number,
                updated_at=renamed.updated_at,
            )
        if self.current_invoice is not None and self.current_invoice.id == renamed.id:
            self.current_invoice = replace(
                self.current_invoice,
                document_number=renamed.document_number,
                updated_at=renamed.updated_at,
            )
            self.invoice_info.set_document_number(renamed.document_number)
            self._update_window_title()
        selected_id = (
            self.current_invoice.id if self.current_invoice is not None else renamed.id
        )
        self._refresh_invoice_list(selected_id)
        self.statusBar().showMessage(f"Đã đổi tên hồ sơ thành “{name}”", 3500)

    @staticmethod
    def _image_list_text(image: InvoiceImage, order: int) -> str:
        status = OCR_STATUS_LABELS.get(image.ocr_status, image.ocr_status)
        parsed = parse_document_date(image.document_date)
        lines = [f"{parsed.day}.{parsed.month}.{parsed.year}"] if parsed else []
        lines.append(image.original_name)
        lines.append(f"{order:02d} • {status}")
        return "\n".join(lines)

    def _is_image_confirmed(self, image: InvoiceImage) -> bool:
        if image.id in self._confirmed_ocr_images:
            return True
        if image.id in self._unconfirmed_ocr_images:
            return False
        return image.ocr_status == "confirmed"

    def _apply_image_item_style(
        self, item: QListWidgetItem, image: InvoiceImage
    ) -> None:
        confirmed = self._is_image_confirmed(image)
        item.setBackground(QBrush(QColor("#d9f4e3" if confirmed else "#fff1cc")))

    def _sync_image_counts(self) -> None:
        total = self.image_list.count()
        self.image_title.setText(f"Ảnh đính kèm ({total})")
        current = self.image_list.currentRow() + 1 if total else 0
        self.image_viewer.set_image_position(current, total)

    def _refresh_images(
        self,
        select_first: bool = True,
        images: list[InvoiceImage] | None = None,
    ) -> None:
        self.image_list.blockSignals(True)
        self.image_list.clear()
        self.image_viewer.clear()
        if self.current_invoice is None:
            self.image_list.blockSignals(False)
            self._sync_image_counts()
            self._refresh_status_indicators()
            return
        image_values = (
            images
            if images is not None
            else self.repository.list_images(self.current_invoice.id)
        )
        self._refresh_status_indicators(image_values)
        for order, image in enumerate(image_values, start=1):
            path = self.image_service.thumbnail_path(image)
            cache_key = (image.id, image.thumbnail_relative_path or image.relative_path)
            icon = self._thumbnail_icon_cache.get(cache_key)
            if icon is None:
                pixmap = QPixmap(str(path))
                icon = QIcon(
                    pixmap.scaled(
                        self.image_list.iconSize(),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
                self._thumbnail_icon_cache[cache_key] = icon
            status = OCR_STATUS_LABELS.get(image.ocr_status, image.ocr_status)
            item = QListWidgetItem(icon, self._image_list_text(image, order))
            item.setData(Qt.ItemDataRole.UserRole, image)
            self._apply_image_item_style(item, image)
            details = [str(path), f"Trạng thái OCR: {status}"]
            if image.ocr_confidence is not None:
                details.append(f"Độ tin cậy: {image.ocr_confidence:.0%}")
            if image.ocr_message:
                details.append(image.ocr_message)
            item.setToolTip("\n".join(details))
            self.image_list.addItem(item)
        self.image_list.blockSignals(False)
        self._sync_image_counts()
        if select_first and self.image_list.count():
            self.image_list.setCurrentRow(0)
        elif not self.image_list.count():
            self._selected_image = None
            self._load_image_metadata(None)

    def _persist_active_image_items(self) -> None:
        if self.current_invoice is None or not self._active_image_id:
            return
        if self.editor.model.revision == self._persisted_table_revision:
            return
        items = self.editor.invoice_items()
        for item in items:
            item.image_id = self._active_image_id
        self.repository.replace_items(
            self.current_invoice.id, items, image_id=self._active_image_id
        )
        self._persisted_table_revision = self.editor.model.revision

    def _save_selected_image_metadata(self) -> None:
        if self._syncing_image_metadata or self._selected_image is None:
            return
        selected_date = self.image_date_input.date()
        document_date = (
            ""
            if selected_date == EMPTY_IMAGE_DATE
            else selected_date.toString("yyyy-MM-dd")
        )
        note_text = self.image_note_input.text().strip()
        if (
            document_date == self._selected_image.document_date
            and note_text == self._selected_image.note_text
        ):
            return
        updated = self.repository.update_image_metadata(
            self._selected_image.id,
            document_date=document_date,
            note_text=note_text,
        )
        if updated is not None:
            self._selected_image = updated
            for row in range(self.image_list.count()):
                item = self.image_list.item(row)
                image = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(image, InvoiceImage) and image.id == updated.id:
                    item.setData(Qt.ItemDataRole.UserRole, updated)
                    item.setText(self._image_list_text(updated, row + 1))
                    item.setToolTip(
                        "\n".join(
                            [
                                str(self.image_service.thumbnail_path(updated)),
                                f"Trạng thái OCR: {OCR_STATUS_LABELS.get(updated.ocr_status, updated.ocr_status)}",
                                *(
                                    [
                                        "Ngày ảnh: "
                                        + self._image_list_text(updated, row + 1).splitlines()[0]
                                    ]
                                    if updated.document_date
                                    else []
                                ),
                                *([updated.note_text] if updated.note_text else []),
                            ]
                        )
                    )
                    break

    def _toggle_image_dates(self, enabled: bool) -> None:
        if self._syncing_image_metadata or self.current_invoice is None:
            return
        self.current_invoice = replace(
            self.current_invoice, use_image_dates=int(enabled)
        )
        self.invoice_info.set_use_image_dates(enabled)
        self._mark_dirty()

    def _toggle_image_notes(self, enabled: bool) -> None:
        if self._syncing_image_metadata or self.current_invoice is None:
            return
        self.current_invoice = replace(
            self.current_invoice, use_image_notes=int(enabled)
        )
        self.invoice_info.set_use_image_notes(enabled)
        self._mark_dirty()

    def _load_image_metadata(self, image: InvoiceImage | None) -> None:
        self._syncing_image_metadata = True
        try:
            parsed = parse_document_date(image.document_date) if image else None
            if parsed is None:
                self.image_date_input.setDate(EMPTY_IMAGE_DATE)
            else:
                self.image_date_input.setDate(
                    QDate(parsed.year, parsed.month, parsed.day)
                )
            self.image_note_input.setText(image.note_text if image else "")
            self.image_date_input.setEnabled(image is not None)
            self.image_note_input.setEnabled(image is not None)
            self.image_date_toggle.setChecked(
                bool(self.current_invoice and self.current_invoice.use_image_dates)
            )
            self.image_note_toggle.setChecked(
                bool(self.current_invoice and self.current_invoice.use_image_notes)
            )
            self.image_date_toggle.setEnabled(
                image is not None and self.current_invoice is not None
            )
            self.image_note_toggle.setEnabled(
                image is not None and self.current_invoice is not None
            )
        finally:
            self._syncing_image_metadata = False

    def _persist_image_order(self) -> None:
        if self.current_invoice is None or self.image_list.count() == 0:
            return
        image_ids: list[str] = []
        for row in range(self.image_list.count()):
            image = self.image_list.item(row).data(Qt.ItemDataRole.UserRole)
            if isinstance(image, InvoiceImage):
                image_ids.append(image.id)
        if len(image_ids) != self.image_list.count():
            return
        try:
            self.repository.save_image_order(self.current_invoice.id, image_ids)
        except ValueError:
            return
        for row in range(self.image_list.count()):
            item = self.image_list.item(row)
            image = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(image, InvoiceImage):
                image.display_order = row
                item.setText(self._image_list_text(image, row + 1))
        self._sync_image_counts()

    @staticmethod
    def _image_name_sort_key(item: QListWidgetItem) -> tuple[object, ...]:
        image = item.data(Qt.ItemDataRole.UserRole)
        name = image.original_name if isinstance(image, InvoiceImage) else item.text()
        return tuple(
            (0, int(part)) if part.isdigit() else (1, part.casefold())
            for part in re.split(r"(\d+)", name)
        )

    def _sort_images_by_name(self) -> None:
        if self._ocr_pending or self.image_list.count() < 2:
            return
        self._persist_active_image_items()
        selected = self.image_list.currentItem()
        items = [self.image_list.takeItem(0) for _ in range(self.image_list.count())]
        items.sort(key=self._image_name_sort_key)
        self.image_list.blockSignals(True)
        try:
            for item in items:
                self.image_list.addItem(item)
            if selected is not None:
                self.image_list.setCurrentItem(selected)
        finally:
            self.image_list.blockSignals(False)
        self._persist_image_order()
        self.statusBar().showMessage("Đã sắp xếp ảnh theo tên", 3000)

    def _create_invoice(self) -> None:
        self._cache_current_workspace()
        invoice = self.repository.create()
        self.current_invoice = invoice
        self._set_product_catalog_scope(invoice.id)
        self._active_image_id = ""
        self._selected_image = None
        self._image_item_drafts = {}
        self.invoice_info.set_invoice(invoice)
        self.editor.set_invoice_items(invoice.id, [])
        self._persisted_table_revision = self.editor.model.revision
        # Bảng được nạp lại: kết quả OCR đã áp trước đó không còn trong bảng.
        # Hồ sơ khác: xóa ngay kết quả kiểm tra cũ rồi hẹn giờ khớp lại.
        self._clear_review_results()
        self._schedule_review_refresh()
        self.dirty = bool(self._dirty_invoice_ids)
        self._refresh_invoice_list(invoice.id)
        self._refresh_images()
        self._update_window_title()
        self.invoice_info.focus_primary_field()
        self.statusBar().showMessage("Đã tạo hồ sơ mới", 3000)

    def _invoice_selected(self, index: int) -> None:
        if self._changing_selection:
            return
        invoice_id = str(self.invoice_combo.itemData(index) or "")
        self.rename_invoice_button.setEnabled(bool(invoice_id))
        if not invoice_id:
            self._cache_current_workspace()
            self._clear_workspace()
            return
        if self.current_invoice and invoice_id == self.current_invoice.id:
            return
        if not self._load_invoice(invoice_id):
            self._refresh_invoice_list(
                self.current_invoice.id if self.current_invoice is not None else None
            )

    def _load_invoice(self, invoice_id: str) -> bool:
        if self.current_invoice is not None and self.current_invoice.id != invoice_id:
            self._cache_current_workspace()
        try:
            invoice = self.repository.get(invoice_id)
            if invoice is None:
                QMessageBox.warning(self, "Không tìm thấy", "Hồ sơ này không còn tồn tại.")
                self._refresh_invoice_list()
                return False
            images = self.repository.list_images(invoice_id)
            first_image = images[0] if images else None
            active_image_id = first_image.id if first_image else ""
            image_items = (
                self.repository.list_items(invoice_id, image_id=active_image_id)
                if first_image
                else self.repository.list_items(invoice_id)
            )
            if not image_items and first_image:
                moved = self.repository.move_legacy_items_to_image(
                    invoice_id, first_image.id
                )
                if moved:
                    image_items = self.repository.list_items(
                        invoice_id, image_id=first_image.id
                    )
        except Exception as error:
            QMessageBox.critical(
                self, "Không thể mở hồ sơ", f"Không thể đọc dữ liệu hồ sơ:\n{error}"
            )
            return False

        # Chỉ thay workspace sau khi toàn bộ dữ liệu hồ sơ mới đã đọc thành công.
        self._review_timer.stop()
        self._selected_image = None
        workspace = self._invoice_workspace_drafts.get(invoice_id)
        if workspace is not None:
            invoice = workspace.invoice
            self.current_invoice = invoice
            self._active_image_id = workspace.active_image_id or active_image_id
            self._image_item_drafts = workspace.image_drafts
            self.invoice_info.set_invoice(invoice)
            persisted_confirmation = (
                any(
                    image.id == self._active_image_id and image.ocr_status == "confirmed"
                    for image in images
                )
                and self._active_image_id not in self._unconfirmed_ocr_images
            )
            draft = self._image_item_drafts.get(self._active_image_id)
            if draft is not None:
                self.editor.restore_draft(
                    invoice.id,
                    self._active_image_id,
                    draft,
                    confirmed=persisted_confirmation,
                )
            else:
                self.editor.set_invoice_items(
                    invoice.id,
                    self.repository.list_items(
                        invoice.id, image_id=self._active_image_id
                    ),
                    image_id=self._active_image_id,
                    confirmed=persisted_confirmation,
                )
        else:
            self.current_invoice = invoice
            self._active_image_id = active_image_id
            self._image_item_drafts = {}
            self.invoice_info.set_invoice(invoice)
            self.editor.set_invoice_items(
                invoice.id,
                image_items,
                image_id=self._active_image_id,
                confirmed=bool(
                    first_image
                    and first_image.ocr_status == "confirmed"
                    and first_image.id not in self._unconfirmed_ocr_images
                ),
            )
        self._set_product_catalog_scope(invoice.id)
        self._persisted_table_revision = self.editor.model.revision
        # Bảng được nạp lại: kết quả OCR đã áp trước đó không còn trong bảng.
        # Hồ sơ khác: xóa ngay kết quả kiểm tra cũ rồi hẹn giờ khớp lại.
        self._clear_review_results()
        self._schedule_review_refresh()
        self.dirty = bool(self._dirty_invoice_ids)
        self._update_window_title()
        self._refresh_images(images=images)
        self.statusBar().showMessage("Đã mở hồ sơ", 2500)
        return True

    def _save_current(self) -> bool:
        if self.current_invoice is None:
            self.statusBar().showMessage("Chưa có hồ sơ để lưu", 3000)
            return False
        self._cache_current_workspace()
        targets = sorted(self._dirty_invoice_ids)
        if not targets:
            self.statusBar().showMessage("Không có thay đổi cần lưu", 3000)
            return True
        saved_invoices: dict[str, Invoice] = {}
        active_catalog_id = self.current_invoice.id
        try:
            for invoice_id in targets:
                # Drafts from several invoices can be saved together. Alias learning
                # must resolve each product id in its owning invoice catalog.
                self._set_product_catalog_scope(invoice_id)
                workspace = self._invoice_workspace_drafts[invoice_id]
                saved_invoice = self.repository.save(workspace.invoice)
                saved_invoices[invoice_id] = saved_invoice
                workspace.invoice = saved_invoice
                for image_id, draft in workspace.image_drafts.items():
                    self.repository.replace_items(
                        invoice_id,
                        draft.editable_items(),
                        image_id=image_id,
                    )
                    image = self.repository.get_image(image_id)
                    if image_id in self._confirmed_ocr_images:
                        for candidate in draft.alias_learning_candidates():
                            if candidate.product_id is None:
                                continue
                            product = self.product_repository.get(candidate.product_id)
                            if product is not None and self._learn_product_alias(
                                candidate.ocr_source_text, product
                            ):
                                draft.alias_dirty_item_ids.discard(candidate.id)
                    if (
                        image is not None
                        and image.ocr_status in {"review", "confirmed"}
                        and image_id in self._confirmed_ocr_images
                    ):
                        self._update_image_ocr_state(
                            image.id,
                            "confirmed",
                            confidence=image.ocr_confidence,
                            message=image.ocr_message,
                        )
                    elif (
                        image is not None
                        and image.ocr_status == "confirmed"
                        and image_id in self._unconfirmed_ocr_images
                    ):
                        self._update_image_ocr_state(
                            image.id,
                            "review",
                            confidence=image.ocr_confidence,
                            message=image.ocr_message,
                        )
        except Exception as error:
            self._set_product_catalog_scope(active_catalog_id)
            QMessageBox.critical(self, "Không thể lưu", str(error))
            return False
        self._set_product_catalog_scope(active_catalog_id)
        self._dirty_invoice_ids.difference_update(targets)
        saved_image_ids = {
            image_id
            for invoice_id in targets
            for image_id in self._invoice_workspace_drafts[invoice_id].image_drafts
        }
        self._confirmed_ocr_images.difference_update(saved_image_ids)
        self._unconfirmed_ocr_images.difference_update(saved_image_ids)
        if self.current_invoice.id in saved_invoices:
            self.current_invoice = saved_invoices[self.current_invoice.id]
            self.invoice_info.set_invoice(self.current_invoice)
        self._persisted_table_revision = self.editor.model.revision
        self._schedule_review_refresh()
        self.dirty = bool(self._dirty_invoice_ids)
        self._refresh_invoice_list(self.current_invoice.id)
        self._refresh_status_indicators()
        self.statusBar().showMessage(
            f"Đã lưu {len(targets)} hồ sơ", 3000
        )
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
        self._dirty_invoice_ids.discard(invoice_id)
        self._invoice_workspace_drafts.pop(invoice_id, None)
        self.dirty = bool(self._dirty_invoice_ids)
        self._refresh_invoice_list()
        if self.invoice_combo.count() > 1:
            self.invoice_combo.setCurrentIndex(1)
        self.statusBar().showMessage("Đã xóa hồ sơ", 3000)

    def _build_status_indicators(self) -> None:
        """Tạo các chỉ báo cố định ở bên phải thanh trạng thái.

        Thông báo ngắn hạn (lưu, OCR, xuất file...) vẫn dùng vùng bên trái qua
        ``showMessage``; hai nhãn này luôn phản ánh tình trạng toàn bộ hồ sơ.
        """
        self.save_status_indicator = QLabel()
        self.confirmation_status_indicator = QLabel()
        separator = QLabel("  |  ")
        separator.setStyleSheet("color: #8a8f98;")

        status_bar = self.statusBar()
        status_bar.addPermanentWidget(self.save_status_indicator)
        status_bar.addPermanentWidget(separator)
        status_bar.addPermanentWidget(self.confirmation_status_indicator)
        self._refresh_status_indicators()

    def _refresh_status_indicators(
        self, images: list[InvoiceImage] | None = None
    ) -> None:
        """Đồng bộ trạng thái lưu và xác nhận ảnh của hồ sơ đang mở."""
        if self.current_invoice is None:
            self.save_status_indicator.setText("● Chưa có hồ sơ")
            self.save_status_indicator.setStyleSheet("color: #8a8f98;")
            self.confirmation_status_indicator.setText("Hồ sơ chưa có ảnh")
            self.confirmation_status_indicator.setStyleSheet("color: #8a8f98;")
            return

        is_dirty = self.current_invoice.id in self._dirty_invoice_ids
        if is_dirty:
            self.save_status_indicator.setText("● Có thay đổi chưa lưu")
            self.save_status_indicator.setStyleSheet("color: #b7791f;")
        else:
            self.save_status_indicator.setText("● Đã lưu")
            self.save_status_indicator.setStyleSheet("color: #2f855a;")

        image_values = (
            images
            if images is not None
            else [
                image
                for row in range(self.image_list.count())
                if isinstance(
                    image := self.image_list.item(row).data(
                        Qt.ItemDataRole.UserRole
                    ),
                    InvoiceImage,
                )
            ]
        )
        total = len(image_values)
        if not total:
            self.confirmation_status_indicator.setText("Hồ sơ chưa có ảnh")
            self.confirmation_status_indicator.setStyleSheet("color: #8a8f98;")
            return

        for row in range(self.image_list.count()):
            item = self.image_list.item(row)
            if item is not None:
                data = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(data, InvoiceImage):
                    self._apply_image_item_style(item, data)

        confirmed = sum(
            self._is_image_confirmed(image)
            for image in image_values
        )
        remaining = total - confirmed
        if not remaining:
            self.confirmation_status_indicator.setText("✓ Đã xác nhận tất cả")
            self.confirmation_status_indicator.setStyleSheet("color: #2f855a;")
        else:
            self.confirmation_status_indicator.setText(
                f"◷ Còn {remaining}/{total} ảnh chưa xác nhận"
            )
            self.confirmation_status_indicator.setStyleSheet("color: #b7791f;")

    def _delete_invoices(self, invoice_ids: list[str]) -> bool:
        ids = [invoice_id for invoice_id in dict.fromkeys(invoice_ids) if invoice_id]
        if not ids:
            return False
        if self._ocr_pending or self._bulk_ocr_id is not None:
            self.statusBar().showMessage(
                "Không thể xóa hồ sơ khi đang nhận diện", 3500
            )
            return False
        current_deleted = (
            self.current_invoice is not None and self.current_invoice.id in ids
        )
        try:
            for invoice_id in ids:
                self.repository.delete(invoice_id)
                self.image_service.remove_invoice_files(invoice_id)
        except Exception as error:
            QMessageBox.critical(self, "Không thể xóa", str(error))
            return False
        for invoice_id in ids:
            self._dirty_invoice_ids.discard(invoice_id)
            self._invoice_workspace_drafts.pop(invoice_id, None)
        if current_deleted:
            self.current_invoice = None
            self._selected_image = None
            self._active_image_id = ""
            self._image_item_drafts = {}
            self.invoice_info.set_invoice(None)
            self.editor.set_invoice_items(None, [])
            self.image_list.clear()
            self.image_viewer.clear()
            self._sync_image_counts()
            self._load_image_metadata(None)
        self.dirty = bool(self._dirty_invoice_ids)
        self._refresh_invoice_list()
        if current_deleted and self.invoice_combo.count() > 1:
            self.invoice_combo.setCurrentIndex(1)
        return True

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
                if imported and not self._active_image_id:
                    self._active_image_id = imported[0].id
                    current_items = self.editor.invoice_items()
                    for current_item in current_items:
                        current_item.image_id = self._active_image_id
                    self.repository.replace_items(
                        invoice_id,
                        current_items,
                        image_id=self._active_image_id,
                    )
                    self.editor.model.image_id = self._active_image_id
                    self._persisted_table_revision = self.editor.model.revision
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
        self, current: QListWidgetItem | None, previous: QListWidgetItem | None
    ) -> None:
        previous_image = (
            previous.data(Qt.ItemDataRole.UserRole) if previous is not None else None
        )
        if (
            isinstance(previous_image, InvoiceImage)
            and previous_image.id == self._active_image_id
        ):
            self._save_selected_image_metadata()
            self._persist_active_image_items()
        if current is None:
            self._selected_image = None
            self.image_viewer.clear()
            self._sync_image_counts()
            self._load_image_metadata(None)
            return
        image = current.data(Qt.ItemDataRole.UserRole)
        if not isinstance(image, InvoiceImage):
            return
        self._selected_image = image
        self._sync_image_counts()
        self._load_image_metadata(image)
        schedule_review = True
        if self.current_invoice and image.id != self._active_image_id:
            self._cache_active_image_items()
            self._review_generation += 1
            self._review_timer.stop()
            self._review_matches = []
            self._active_image_id = image.id
            draft = self._image_item_drafts.get(image.id)
            persisted_confirmation = (
                image.ocr_status == "confirmed"
                and image.id not in self._unconfirmed_ocr_images
            )
            if draft is None:
                items = self.repository.list_items(
                    self.current_invoice.id, image_id=image.id
                )
                self.editor.set_invoice_items(
                    self.current_invoice.id,
                    items,
                    image_id=image.id,
                    confirmed=persisted_confirmation,
                )
                self._schedule_review_refresh()
            else:
                self.editor.restore_draft(
                    self.current_invoice.id,
                    image.id,
                    draft,
                    confirmed=persisted_confirmation,
                )
                schedule_review = draft.review_status == "Đang tự kiểm tra…"
            self._persisted_table_revision = self.editor.model.revision
        self._show_selected_image(image)
        # Làm mới review feedback để đảm bảo dữ liệu còn chính xác khi
        # người dùng chuyển ảnh giữa các lần OCR.
        if schedule_review:
            self._schedule_review_refresh()

    def _cache_active_image_items(self) -> None:
        """Keep unsaved rows for each image while the user changes selection."""
        if self.current_invoice is None:
            return
        self._image_item_drafts[self._active_image_id] = self.editor.create_draft()

    def _cache_current_workspace(self) -> None:
        """Giữ toàn bộ bản nháp của hồ sơ hiện tại khi người dùng chuyển hồ sơ."""
        if self.current_invoice is None:
            return
        self._cache_active_image_items()
        invoice = (
            self.invoice_info.invoice_value()
            if self.current_invoice.id in self._dirty_invoice_ids
            else self.current_invoice
        )
        self._invoice_workspace_drafts[self.current_invoice.id] = (
            _InvoiceWorkspaceDraft(
                invoice=invoice,
                image_drafts=self._image_item_drafts,
                active_image_id=self._active_image_id,
            )
        )

    def _show_selected_image(self, image: InvoiceImage) -> None:
        cache_key = (image.id, image.edit_version)
        cached = self._image_preview_cache.get(cache_key)
        if cached is not None:
            self.image_viewer.set_image_data(
                cached,
                image.original_name,
                ocr_status=image.ocr_status,
                ocr_confidence=image.ocr_confidence,
            )
            self._sync_ocr_image_edit_lock()
            return

        # Hiển thị thumbnail nhỏ ngay lập tức; bản xem rõ được dựng ở luồng nền.
        try:
            thumbnail_data = self.image_service.thumbnail_path(image).read_bytes()
            self.image_viewer.set_image_data(
                thumbnail_data,
                image.original_name,
                ocr_status=image.ocr_status,
                ocr_confidence=image.ocr_confidence,
            )
            self._sync_ocr_image_edit_lock()
        except OSError:
            self.image_viewer.clear()

        self._image_display_generation += 1
        generation = self._image_display_generation

        def succeeded(value: object) -> None:
            if generation != self._image_display_generation or not isinstance(value, bytes):
                return
            if self._selected_image is None or self._selected_image.id != image.id:
                return
            current = self.repository.get_image(image.id)
            if current is None or current.edit_version != image.edit_version:
                return
            self._image_preview_cache[cache_key] = value
            self.image_viewer.set_image_data(
                value,
                current.original_name,
                ocr_status=current.ocr_status,
                ocr_confidence=current.ocr_confidence,
            )
            self._sync_ocr_image_edit_lock()

        def failed(message: str) -> None:
            if generation != self._image_display_generation:
                return
            self.statusBar().showMessage(f"Không thể đọc ảnh: {message}", 5000)

        self._start_background(
            lambda: self.image_service.view_bytes(image), succeeded, failed
        )

    def _begin_image_edit(self) -> None:
        if self._ocr_blocks_selected_image_edit():
            self.statusBar().showMessage(
                "Ảnh này đang được nhận diện; hãy đợi hoàn tất", 3500
            )
            return
        super()._begin_image_edit()

    def _rotate_image_edit(self, degrees: int) -> None:
        if self._ocr_blocks_selected_image_edit():
            self.statusBar().showMessage(
                "Ảnh này đang được nhận diện; hãy đợi hoàn tất", 3500
            )
            return
        image = self._selected_image
        if image is None or self._image_save_pending:
            return
        target_rotation = (image.rotation + degrees) % 360
        self._image_save_pending = True
        self.image_viewer.view.rotate_image(degrees)
        self.image_viewer.set_image_edit_locked(True)
        self.statusBar().showMessage("Đang lưu góc xoay…")

        def succeeded(result: object) -> None:
            self._image_save_pending = False
            self.image_viewer.set_image_edit_locked(False)
            if not isinstance(result, InvoiceImage):
                self._show_selected_image(image)
                QMessageBox.warning(self, "Không thể xoay ảnh", "Kết quả lưu không hợp lệ.")
                return
            self._refresh_image_entry(result)
            if self._selected_image is not None and self._selected_image.id == result.id:
                self._selected_image = result
                self._show_selected_image(result)
            self.statusBar().showMessage("Đã tự lưu góc xoay", 2500)

        def failed(message: str) -> None:
            self._image_save_pending = False
            self.image_viewer.set_image_edit_locked(False)
            if self._selected_image is not None and self._selected_image.id == image.id:
                self._show_selected_image(image)
            QMessageBox.warning(self, "Không thể xoay ảnh", message)

        self._start_background(
            lambda: self.image_service.save_rotation(image, target_rotation),
            succeeded,
            failed,
        )

    def _ocr_blocks_selected_image_edit(self) -> bool:
        # Giữ pixels và phạm vi hồ sơ ổn định trong suốt mọi tác vụ OCR. Điều
        # này cũng tránh việc đổi sang ảnh khác vô tình bật lại nút chỉnh sửa.
        return self._ocr_pending and self._selected_image is not None

    def _sync_ocr_image_edit_lock(self) -> None:
        locked = self._ocr_blocks_selected_image_edit()
        self.image_viewer.set_image_edit_locked(locked)
        if self._editing_image is None:
            self.remove_image_button.setEnabled(
                not locked and self._bulk_ocr_id is None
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
        self._image_preview_cache = {
            key: value
            for key, value in self._image_preview_cache.items()
            if key[0] != image.id
        }
        self.image_viewer.set_edit_mode(False)
        self._set_image_edit_locked(False)
        self._show_selected_image(image)
        self._refresh_image_entry(image)

    def _set_image_edit_locked(self, locked: bool) -> None:
        self.invoice_combo.setEnabled(not locked)
        self.image_list.setEnabled(not locked)
        self.select_images_button.setEnabled(not locked)
        self.add_image_button.setEnabled(not locked)
        self.remove_image_button.setEnabled(not locked)
        self.sort_images_button.setEnabled(not locked)
        self.image_date_input.setEnabled(not locked and self._selected_image is not None)
        self.image_date_toggle.setEnabled(
            not locked
            and self._selected_image is not None
            and self.current_invoice is not None
        )
        self.image_note_input.setEnabled(not locked and self._selected_image is not None)
        self.image_note_toggle.setEnabled(
            not locked
            and self._selected_image is not None
            and self.current_invoice is not None
        )
        self.new_action.setEnabled(not locked)
        self.add_image_action.setEnabled(not locked)
        self.delete_action.setEnabled(not locked)

    def _configure_ocr(self) -> bool:
        """Mở dialog Cấu hình OCR; trả về True khi người dùng xác nhận."""
        dialog = OcrConfigDialog(
            OcrApiClient(),
            current=self._ocr_config,
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        config = dialog.result_config()
        if config is None:
            return False
        try:
            self.ocr_settings_store.save(config)
        except Exception as error:
            QMessageBox.warning(
                self,
                "Không thể lưu cấu hình OCR",
                str(error),
            )
            return False
        self._ocr_config = config
        self.statusBar().showMessage("Đã lưu cấu hình OCR", 3000)
        return True

    def _get_template_path(self) -> Path | None:
        """Đường dẫn tới file template Excel; None nếu không tìm thấy."""
        candidates = [
            self.data_dir / "template xuất kho.xlsx",
            Path(__file__).parents[1] / "data" / "template xuất kho.xlsx",
            Path(__file__).parents[2] / "data" / "template xuất kho.xlsx",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return candidate.resolve()
        return None

    def _export_current(self) -> None:
        if self._ocr_pending or self._image_save_pending:
            self.statusBar().showMessage(
                "Đang xử lý ảnh; vui lòng đợi hoàn tất trước khi xuất Excel",
                4000,
            )
            return
        if self.current_invoice is None:
            QMessageBox.information(
                self, "Chưa có hồ sơ", "Hãy tạo hoặc mở hồ sơ trước khi xuất."
            )
            return
        if self.dirty and not self._save_current():
            return
        template = self._get_template_path()
        if template is None:
            QMessageBox.warning(
                self,
                "Thiếu template",
                "Không tìm thấy file template XLSX. Đặt file 'template xuất kho.xlsx' trong thư mục data/.",
            )
            return
        invoices = self.repository.list_all()
        dialog = ExportSelectionDialog(
            invoices,
            current_invoice_id=self.current_invoice.id,
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        selected_ids = dialog.selected_invoice_ids()
        output_dir_value = QFileDialog.getExistingDirectory(
            self, "Chọn thư mục lưu các file Excel", str(self.data_dir)
        )
        if not output_dir_value:
            return
        output_dir = Path(output_dir_value)
        jobs: list[tuple[Invoice, Path, list[InvoiceExportRow], InvoiceExportMetadata]] = []
        invalid: list[str] = []
        for invoice_id in selected_ids:
            invoice = self.repository.get(invoice_id)
            if invoice is None:
                continue
            export_name = (
                invoice.document_number.strip()
                or InvoiceRepository.DEFAULT_INVOICE_NAME
            )
            missing = [
                label
                for label, value in (
                    ("Tên đơn vị", invoice.seller),
                    ("Địa chỉ", invoice.address),
                    ("Mã số thuế", invoice.tax_code),
                )
                if not value.strip()
            ]
            if missing:
                invalid.append(
                    f"{export_name}: thiếu {', '.join(missing)}"
                )
                continue
            rows = self._export_rows_for_invoice(invoice)
            if not rows:
                invalid.append(f"{export_name}: bảng sản phẩm trống")
                continue
            safe_name = re.sub(r'[<>:"/\\|?*]+', "_", export_name).strip(" .")
            output_path = next_available_export_path(
                output_dir / f"{safe_name or 'ho_so'}.xlsx"
            )
            jobs.append(
                (
                    invoice,
                    output_path,
                    rows,
                    InvoiceExportMetadata(
                        company_name=invoice.seller,
                        company_address=invoice.address,
                        tax_id=invoice.tax_code,
                        created_date=invoice.document_date,
                    ),
                )
            )
        if invalid:
            QMessageBox.warning(
                self,
                "Một số hồ sơ chưa thể xuất",
                "\n".join(dict.fromkeys(invalid)),
            )
        if not jobs:
            return
        self.export_action.setEnabled(False)
        self.statusBar().showMessage(f"Đang xuất {len(jobs)} hồ sơ…")

        def work() -> object:
            service = InvoiceExcelExportService()
            exported: list[Path] = []
            errors: list[str] = []
            for invoice, output_path, rows, metadata in jobs:
                try:
                    exported.append(service.export(template, output_path, rows, metadata))
                except Exception as error:
                    errors.append(f"{invoice.document_number}: {error}")
            return exported, errors

        def succeeded(value: object) -> None:
            self.export_action.setEnabled(True)
            exported, errors = value  # type: ignore[misc]
            if errors:
                QMessageBox.warning(self, "Một số file xuất lỗi", "\n".join(errors))
            if exported:
                self.statusBar().showMessage(
                    f"Đã xuất {len(exported)} file mới vào {output_dir}", 7000
                )

        def failed(message: str) -> None:
            self.export_action.setEnabled(True)
            QMessageBox.critical(self, "Lỗi xuất Excel", message)

        self._start_background(work, succeeded, failed)

    def _export_rows_for_invoice(self, invoice: Invoice) -> list[InvoiceExportRow]:
        rows: list[InvoiceExportRow] = []
        for image in self.repository.list_images(invoice.id):
            items = self.repository.list_items(invoice.id, image_id=image.id)
            for index, item in enumerate(items):
                image_date = ""
                if invoice.use_image_dates and index == 0:
                    image_date = image.document_date
                rows.append(
                    InvoiceExportRow(
                        document_date=image_date,
                        product_name=item.description,
                        unit=item.unit,
                        quantity=parse_decimal(
                            item.actual_quantity or item.requested_quantity
                        ),
                        unit_price=parse_decimal(item.unit_price),
                        amount=parse_decimal(item.amount),
                        note=(
                            image.note_text
                            if invoice.use_image_notes and index == 0
                            else ""
                        ),
                    )
                )
        return rows

    def _open_history(self) -> None:
        dialog = HistoryDialog(self.repository, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        invoice_id = dialog.selected_invoice_id()
        if invoice_id is not None and self._can_leave_current():
            self._load_invoice(invoice_id)

    def _request_ocr(self) -> None:
        image = self._selected_image
        if not isinstance(image, InvoiceImage) or self.current_invoice is None:
            return
        if self._editing_image is not None:
            QMessageBox.information(
                self,
                "Ảnh đang chỉnh sửa",
                "Hãy lưu hoặc hủy chỉnh sửa ảnh trước khi nhận diện.",
            )
            return
        if self._ocr_pending:
            self.statusBar().showMessage(
                "Đang nhận diện một ảnh khác, vui lòng đợi hoàn tất", 3000
            )
            return
        if (
            self._ocr_config is None
            or not self._ocr_config.api_key.strip()
        ) and not self._configure_ocr():
            return
        config = self._ocr_config
        if config is None:
            return

        payload = self.repository.get_image_ocr_payload(image.id)
        if payload is not None and not self.image_service.is_ocr_payload_current(
            image, payload
        ):
            # Payload cũ/không rõ phiên bản tuyệt đối không được áp lên pixels
            # hiện tại. update_image_edit đã xóa payload trong luồng bình
            # thường; nhánh này bảo vệ dữ liệu nâng cấp hoặc chỉnh từ bên ngoài.
            payload = None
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

    def _run_ocr_batch(
        self,
        pending: list[_BatchOcrInput],
        config: OcrRunConfig,
        protected_image_ids: set[str] | None = None,
    ) -> None:
        protected = set(protected_image_ids or ())
        for entry in pending:
            self._update_image_ocr_state(entry.image.id, "processing")
        self._set_ocr_running(True)
        self.statusBar().showMessage(f"Đang OCR tuần tự {len(pending)} ảnh…")
        profile = config.profile
        api_key = config.api_key

        def work() -> object:
            outcomes: list[_BatchOcrOutcome] = []
            client = OcrApiClient()
            for entry in pending:
                try:
                    result = client.run(
                        profile,
                        entry.image_bytes,
                        api_key=api_key,
                        filename=entry.input_name,
                        mime_type=entry.mime_type,
                        prompt=profile.prompt_text,
                    )
                    outcomes.append(_BatchOcrOutcome(entry.image, result=result))
                except Exception as error:
                    outcomes.append(_BatchOcrOutcome(entry.image, error=str(error)))
            return outcomes

        def succeeded(value: object) -> None:
            self._set_ocr_running(False)
            outcomes = value if isinstance(value, list) else []
            completed = failed_count = skipped_deleted = recognized_rows = 0
            completed_invoice_ids: set[str] = set()
            for outcome in outcomes:
                if not isinstance(outcome, _BatchOcrOutcome):
                    continue
                current_image = self.repository.get_image(outcome.image.id)
                if current_image is None:
                    skipped_deleted += 1
                    continue
                if current_image.edit_version != outcome.image.edit_version:
                    self._update_image_ocr_state(
                        current_image.id,
                        "pending",
                        message="Ảnh đã thay đổi trong lúc OCR; hãy nhận dạng lại.",
                    )
                    continue
                if outcome.result is None:
                    failed_count += 1
                    self._update_image_ocr_state(
                        current_image.id,
                        "error",
                        message=(outcome.error.strip() or "Lỗi OCR không xác định")[:OCR_MESSAGE_LIMIT],
                    )
                    continue
                result = outcome.result
                self.repository.save_image_ocr_payload(
                    current_image.id,
                    original_json=result.canonical.to_json(),
                    raw_response=result.exchange.raw_response,
                    source_edit_version=current_image.edit_version,
                )
                current_image = self._apply_ocr_image_metadata(
                    current_image, result.canonical
                )
                if result.canonical.status == "error" or not result.canonical.rows:
                    failed_count += 1
                    message = "; ".join(result.canonical.warnings) or "OCR không có dòng dữ liệu."
                    self._update_image_ocr_state(
                        current_image.id, "error", message=message[:OCR_MESSAGE_LIMIT]
                    )
                    continue
                if current_image.id in protected:
                    self._update_image_ocr_state(
                        current_image.id,
                        "review",
                        confidence=_mean_ocr_confidence(result.canonical.rows),
                        message="Kết quả OCR đã lưu; bảng nhập tay được giữ nguyên.",
                    )
                else:
                    self._persist_ocr_table_result(current_image, result.canonical)
                completed += 1
                completed_invoice_ids.add(current_image.invoice_id)
                recognized_rows += len(result.canonical.rows)
            if (
                self._selected_image is None
                or self._selected_image.id not in protected
            ):
                self._reload_selected_image_items()
            if (
                completed
                and self.current_invoice is not None
                and self.current_invoice.id in completed_invoice_ids
            ):
                self._mark_dirty()
            self._schedule_review_refresh()
            if failed_count:
                QMessageBox.warning(
                    self,
                    "Một số ảnh OCR chưa thành công",
                    f"{failed_count}/{len(pending)} ảnh gặp lỗi. "
                    "Chi tiết đã được lưu tại từng ảnh để bạn kiểm tra và chạy lại.",
                )
            if skipped_deleted:
                status_message = (
                    f"Đã bỏ qua kết quả OCR của {skipped_deleted} ảnh đã bị xóa"
                )
            else:
                status_message = (
                    f"Đã OCR và lưu {completed}/{len(pending)} ảnh"
                    f" • {recognized_rows} dòng"
                )
                if failed_count:
                    status_message += f" • {failed_count} ảnh lỗi"
                if (
                    self.current_invoice is None
                    or any(
                        invoice_id != self.current_invoice.id
                        for invoice_id in completed_invoice_ids
                    )
                ):
                    status_message += " • mở lại hồ sơ để xem kết quả"
            self.statusBar().showMessage(status_message, 7000)

        def failed(message: str) -> None:
            self._set_ocr_running(False)
            for entry in pending:
                current = self.repository.get_image(entry.image.id)
                if current is not None and current.ocr_status == "processing":
                    self._update_image_ocr_state(
                        current.id, "error", message=message[:OCR_MESSAGE_LIMIT]
                    )
            QMessageBox.warning(self, "Không thể nhận dạng OCR", message)

        self._start_background(work, succeeded, failed)

    def _persist_ocr_table_result(
        self, image: InvoiceImage, result: OcrTableResult
    ) -> list[InvoiceItem]:
        prepared, _matched_count = self._matched_ocr_rows(result)
        items: list[InvoiceItem] = []
        for line_number, values in enumerate(prepared, start=1):
            quantity_text = str(
                values.get("actual_quantity") or values.get("requested_quantity") or ""
            ).strip()
            price_text = str(values.get("unit_price") or "").strip()
            amount_text = str(values.get("amount") or "").strip()
            quantity = parse_decimal(quantity_text)
            price = parse_decimal(price_text)
            if quantity is not None and price is not None:
                amount_text = format(quantity * price, "f")
                if "." in amount_text:
                    amount_text = amount_text.rstrip("0").rstrip(".")
            items.append(
                InvoiceItem(
                    id="",
                    invoice_id=image.invoice_id,
                    image_id=image.id,
                    line_number=line_number,
                    description=str(values.get("description") or "").strip(),
                    product_code=str(values.get("product_code") or "").strip(),
                    unit=str(values.get("unit") or "").strip(),
                    requested_quantity=str(values.get("requested_quantity") or "").strip(),
                    actual_quantity=str(values.get("actual_quantity") or "").strip(),
                    unit_price=price_text,
                    amount=amount_text,
                    notes="",
                    product_id=str(values.get("product_id") or "") or None,
                    ocr_source_text=str(values.get("ocr_source_text") or "").strip(),
                )
            )
        saved = self.repository.replace_items(image.invoice_id, items, image_id=image.id)
        self._update_image_ocr_state(
            image.id,
            "review",
            confidence=_mean_ocr_confidence(result.rows),
            message="",
        )
        return saved

    def _reload_selected_image_items(self) -> None:
        if self.current_invoice is None or self._selected_image is None:
            return
        self._active_image_id = self._selected_image.id
        self.editor.set_invoice_items(
            self.current_invoice.id,
            self.repository.list_items(
                self.current_invoice.id, image_id=self._selected_image.id
            ),
            image_id=self._selected_image.id,
            confirmed=(
                self._selected_image.ocr_status == "confirmed"
                and self._selected_image.id not in self._unconfirmed_ocr_images
            ),
        )
        self._persisted_table_revision = self.editor.model.revision

    def _request_all_ocr(self) -> None:
        """Nhận diện song song các ảnh chưa có payload hợp lệ của hồ sơ hiện tại."""
        invoice = self.current_invoice
        if invoice is None:
            QMessageBox.information(
                self, "Chưa có hồ sơ", "Hãy tạo hoặc mở hồ sơ trước khi nhận diện."
            )
            return
        if self._editing_image is not None:
            QMessageBox.information(
                self,
                "Ảnh đang chỉnh sửa",
                "Hãy lưu hoặc hủy chỉnh sửa ảnh trước khi nhận diện tất cả.",
            )
            return
        if self._image_import_pending or self._image_save_pending:
            self.statusBar().showMessage(
                "Ảnh đang được thêm hoặc lưu; vui lòng đợi hoàn tất", 3500
            )
            return
        if self._ocr_pending:
            self.statusBar().showMessage("Một tác vụ nhận diện đang chạy", 3000)
            return
        if (
            self._ocr_config is None or not self._ocr_config.active_api_keys
        ) and not self._configure_ocr():
            return
        config = self._ocr_config
        if config is None or not config.active_api_keys:
            return
        images = self.repository.list_images(invoice.id)
        if not images:
            QMessageBox.information(
                self, "Chưa có ảnh", "Hồ sơ hiện tại chưa có ảnh để nhận diện."
            )
            return

        self._bulk_ocr_id = str(uuid4())
        self._bulk_ocr_queue = deque()
        available_keys = config.active_api_keys
        initial_key_count = min(config.key_limit, len(available_keys))
        self._bulk_ocr_keys = available_keys[:initial_key_count]
        self._bulk_ocr_reserve_keys = deque(available_keys[initial_key_count:])
        self._bulk_ocr_busy_keys.clear()
        self._bulk_ocr_disabled_keys.clear()
        # Chỉ đếm các ảnh thực sự cần gọi API. Ảnh có payload còn hợp lệ được
        # dùng lại bên dưới và hiển thị bằng bộ đếm riêng, tránh tạo cảm giác
        # chúng đang được nhận diện lại.
        self._bulk_ocr_total = 0
        self._bulk_ocr_done = 0
        self._bulk_ocr_success = 0
        self._bulk_ocr_reused = 0
        self._bulk_ocr_errors = []
        self._bulk_ocr_key_cursor = 0
        self._set_ocr_running(True)
        self._set_bulk_ocr_controls_locked(True)

        for image in images:
            payload = self.repository.get_image_ocr_payload(image.id)
            if self.image_service.is_ocr_payload_current(image, payload):
                assert payload is not None
                try:
                    result = normalize_ocr_payload(
                        json.loads(payload.original_ocr_json)
                    )
                except (ValueError, TypeError, json.JSONDecodeError):
                    result = None
                if result is not None and result.status != "error" and result.rows:
                    self._apply_bulk_canonical_result(
                        image, result, preserve_confirmed=True
                    )
                    self._bulk_ocr_reused += 1
                    continue
            self._bulk_ocr_queue.append(_BulkOcrQueueEntry(image, set()))

        self._bulk_ocr_total = len(self._bulk_ocr_queue)
        self._bulk_ocr_parallelism = min(
            config.parallelism,
            config.key_limit,
            len(available_keys),
            self._bulk_ocr_total,
        )
        self._update_bulk_ocr_progress()
        self._pump_bulk_ocr()

    def _set_bulk_ocr_controls_locked(self, locked: bool) -> None:
        """Ngăn thao tác làm đổi phạm vi hồ sơ khi một lô OCR đang chạy."""
        enabled = not locked
        for widget in (
            self.invoice_combo,
            self.add_image_button,
            self.remove_image_button,
        ):
            widget.setEnabled(enabled)
        for action in (
            self.new_action,
            self.add_image_action,
            self.delete_action,
            self.export_action,
            self.ocr_config_action,
        ):
            action.setEnabled(enabled)

    def _next_bulk_ocr_key(self, attempted_keys: set[str]) -> str | None:
        if not self._bulk_ocr_keys:
            return None
        for _index in range(len(self._bulk_ocr_keys)):
            key = self._bulk_ocr_keys[
                self._bulk_ocr_key_cursor % len(self._bulk_ocr_keys)
            ]
            self._bulk_ocr_key_cursor += 1
            if (
                key not in self._bulk_ocr_busy_keys
                and key not in self._bulk_ocr_disabled_keys
                and key not in attempted_keys
            ):
                return key
        return None

    def _next_bulk_ocr_assignment(
        self,
    ) -> tuple[_BulkOcrQueueEntry, str] | None:
        for _index in range(len(self._bulk_ocr_queue)):
            entry = self._bulk_ocr_queue.popleft()
            api_key = self._next_bulk_ocr_key(entry.attempted_keys)
            if api_key is not None:
                entry.attempted_keys.add(api_key)
                return entry, api_key
            self._bulk_ocr_queue.append(entry)
        return None

    def _promote_bulk_ocr_reserve_key(self) -> None:
        while self._bulk_ocr_reserve_keys:
            key = self._bulk_ocr_reserve_keys.popleft()
            if key in self._bulk_ocr_disabled_keys:
                continue
            self._bulk_ocr_keys = (*self._bulk_ocr_keys, key)
            return

    def _persist_disabled_ocr_key(self, api_key: str) -> str:
        config = self._ocr_config
        if config is None:
            return ""
        updated = config.disable_key(api_key)
        self._ocr_config = updated
        try:
            self.ocr_settings_store.save(updated)
        except Exception as error:
            return f"Không thể lưu trạng thái key lỗi: {error}"
        return ""

    def _disable_bulk_ocr_key(self, api_key: str, _message: str) -> None:
        if api_key in self._bulk_ocr_disabled_keys:
            return
        self._bulk_ocr_disabled_keys.add(api_key)
        self._promote_bulk_ocr_reserve_key()
        save_error = self._persist_disabled_ocr_key(api_key)
        if save_error:
            self._bulk_ocr_errors.append(save_error)

    def _finalize_bulk_ocr_error(
        self, entry: _BulkOcrQueueEntry, message: str
    ) -> None:
        summary = message.strip()[:OCR_MESSAGE_LIMIT] or "Lỗi không xác định."
        self._update_image_ocr_state(entry.image.id, "error", message=summary)
        self._bulk_ocr_errors.append(f"{entry.image.original_name}: {summary}")
        self._bulk_ocr_done += 1
        self._ocr_running_image_ids.discard(entry.image.id)

    def _can_retry_bulk_ocr_entry(self, entry: _BulkOcrQueueEntry) -> bool:
        return any(
            key not in self._bulk_ocr_disabled_keys
            and key not in entry.attempted_keys
            for key in self._bulk_ocr_keys
        )

    def _pump_bulk_ocr(self) -> None:
        if self._bulk_ocr_id is None or self._closing:
            return
        while (
            self._bulk_ocr_queue
            and len(self._bulk_ocr_busy_keys) < self._bulk_ocr_parallelism
        ):
            assignment = self._next_bulk_ocr_assignment()
            if assignment is None:
                break
            entry, api_key = assignment
            self._start_bulk_ocr_job(entry, api_key, self._bulk_ocr_id)

        if self._bulk_ocr_queue and not self._bulk_ocr_busy_keys:
            while self._bulk_ocr_queue:
                entry = self._bulk_ocr_queue.popleft()
                self._finalize_bulk_ocr_error(
                    entry,
                    "Không còn API key chưa thử và khả dụng cho ảnh này.",
                )

        if not self._bulk_ocr_queue and not self._bulk_ocr_busy_keys:
            self._finish_bulk_ocr()

    def _start_bulk_ocr_job(
        self, entry: _BulkOcrQueueEntry, api_key: str, batch_id: str
    ) -> None:
        profile = self._ocr_config.profile if self._ocr_config is not None else None
        if profile is None:
            return
        image = entry.image
        self._bulk_ocr_busy_keys.add(api_key)
        self._ocr_running_image_ids.add(image.id)
        self._update_image_ocr_state(image.id, "processing")
        self._sync_ocr_image_edit_lock()

        def work() -> object:
            try:
                prepared = self.image_service.prepare_ocr_input(image)
                image_bytes = prepared.path.read_bytes()
            except Exception as error:
                return _BulkOcrWorkResult(image_error=str(error))
            try:
                result = OcrApiClient().run(
                    profile,
                    image_bytes,
                    api_key=api_key,
                    filename=prepared.path.name,
                    mime_type="image/jpeg",
                    prompt=profile.prompt_text,
                )
            except Exception as error:
                return _BulkOcrWorkResult(api_error=str(error))
            return _BulkOcrWorkResult(prepared=prepared, result=result)

        def succeeded(result: object) -> None:
            if batch_id != self._bulk_ocr_id:
                return
            if not isinstance(result, _BulkOcrWorkResult):
                self._disable_bulk_ocr_key(api_key, "Kết quả API không hợp lệ")
                self._complete_bulk_ocr_job(
                    entry, api_key, retry_message="Kết quả API không hợp lệ."
                )
                return
            if result.image_error:
                self._complete_bulk_ocr_job(
                    entry, api_key, final_error=result.image_error
                )
                return
            if result.api_error:
                self._disable_bulk_ocr_key(api_key, result.api_error)
                self._complete_bulk_ocr_job(
                    entry, api_key, retry_message=result.api_error
                )
                return
            if not isinstance(result.prepared, PreparedOcrImage) or not isinstance(
                result.result, OcrRunResult
            ):
                self._disable_bulk_ocr_key(api_key, "Kết quả API không hợp lệ")
                self._complete_bulk_ocr_job(
                    entry, api_key, retry_message="Kết quả API không hợp lệ."
                )
                return
            try:
                success = self._store_bulk_ocr_result(
                    image, result.prepared, result.result
                )
            except Exception as error:
                self._complete_bulk_ocr_job(
                    entry, api_key, final_error=str(error)
                )
                return
            if success:
                self._complete_bulk_ocr_job(entry, api_key, success=True)
                return
            current = self.repository.get_image(image.id)
            detail = (
                current.ocr_message
                if current is not None and current.ocr_message
                else "Kết quả OCR chưa dùng được"
            )
            self._complete_bulk_ocr_job(
                entry, api_key, retry_message=detail
            )

        def failed(message: str) -> None:
            if batch_id != self._bulk_ocr_id:
                return
            summary = message.strip()[:OCR_MESSAGE_LIMIT] or "Lỗi không xác định."
            self._disable_bulk_ocr_key(api_key, summary)
            self._complete_bulk_ocr_job(
                entry, api_key, retry_message=summary
            )

        self._start_background(work, succeeded, failed)

    def _store_bulk_ocr_result(
        self,
        source_image: InvoiceImage,
        prepared: PreparedOcrImage,
        ocr_result: OcrRunResult,
    ) -> bool:
        current = self.repository.get_image(source_image.id)
        if current is None:
            raise LookupError("Ảnh đã bị xóa trong lúc nhận diện.")
        if (
            current.edit_version != prepared.image.edit_version
            or current.ocr_input_fingerprint
            != prepared.image.ocr_input_fingerprint
        ):
            raise RuntimeError("Ảnh đã thay đổi trong lúc OCR; kết quả không được lưu.")
        self.repository.save_image_ocr_payload(
            current.id,
            original_json=ocr_result.canonical.to_json(),
            raw_response=ocr_result.exchange.raw_response,
            source_edit_version=current.edit_version,
            source_ocr_input_fingerprint=current.ocr_input_fingerprint,
        )
        return self._apply_bulk_canonical_result(current, ocr_result.canonical)

    def _apply_bulk_canonical_result(
        self,
        image: InvoiceImage,
        result: OcrTableResult,
        *,
        preserve_confirmed: bool = False,
    ) -> bool:
        image = self._apply_ocr_image_metadata(image, result)
        if result.status == "error" or not result.rows:
            message = (
                "; ".join(result.warnings)
                or "OCR không nhận dạng được dòng dữ liệu nào."
            )
            self._update_image_ocr_state(
                image.id, "error", message=message[:OCR_MESSAGE_LIMIT]
            )
            return False

        rows, matched_count = self._matched_ocr_rows(result)
        applied = self._save_bulk_rows_if_safe(image, rows)
        confidence = _mean_ocr_confidence(result.rows)
        current = self.repository.get_image(image.id)
        status = (
            "confirmed"
            if preserve_confirmed
            and current is not None
            and current.ocr_status == "confirmed"
            else "review"
        )
        message = f"OCR {len(result.rows)} dòng • tự khớp {matched_count} sản phẩm"
        if not applied:
            message += " • giữ nguyên dữ liệu bảng đã có"
        self._update_image_ocr_state(
            image.id,
            status,
            confidence=confidence,
            message=message[:OCR_MESSAGE_LIMIT],
        )
        return True

    def _save_bulk_rows_if_safe(
        self, image: InvoiceImage, rows: list[dict[str, object]]
    ) -> bool:
        """Chỉ điền bảng trống; tuyệt đối không ghi đè dữ liệu/undo của người dùng."""
        draft = self._image_item_drafts.get(image.id)
        if draft is not None and (
            draft.editable_items() or draft.undo_stack or draft.redo_stack
        ):
            return False
        if image.id == self._active_image_id:
            if self.editor.has_replaceable_content():
                return False
        elif self.repository.list_items(image.invoice_id, image_id=image.id):
            return False

        temporary_model = InvoiceTableModel()
        temporary_model.invoice_id = image.invoice_id
        temporary_model.image_id = image.id
        temporary_model.apply_structured_rows(rows)
        items = temporary_model.editable_items()
        saved = self.repository.replace_items(
            image.invoice_id, items, image_id=image.id
        )
        self._image_item_drafts.pop(image.id, None)
        if image.id == self._active_image_id:
            self.editor.set_invoice_items(
                image.invoice_id, saved, image_id=image.id
            )
            self._schedule_review_refresh()
        return True

    def _complete_bulk_ocr_job(
        self,
        entry: _BulkOcrQueueEntry,
        api_key: str,
        *,
        success: bool = False,
        retry_message: str = "",
        final_error: str = "",
    ) -> None:
        self._bulk_ocr_busy_keys.discard(api_key)
        image = entry.image
        if success:
            self._bulk_ocr_done += 1
            self._bulk_ocr_success += 1
            self._ocr_running_image_ids.discard(image.id)
        elif final_error:
            self._finalize_bulk_ocr_error(entry, final_error)
        elif self._can_retry_bulk_ocr_entry(entry):
            self._update_image_ocr_state(
                image.id,
                "processing",
                message="Đang thử lại bằng API key khác.",
            )
            self._bulk_ocr_queue.append(entry)
        else:
            self._finalize_bulk_ocr_error(
                entry,
                retry_message or "Không còn API key khả dụng để thử lại ảnh này.",
            )
        self._sync_ocr_image_edit_lock()
        self._update_bulk_ocr_progress()
        self._pump_bulk_ocr()

    def _update_bulk_ocr_progress(self) -> None:
        self.image_viewer.set_ocr_all_progress(
            self._bulk_ocr_done, self._bulk_ocr_total
        )
        running = len(self._bulk_ocr_busy_keys)
        errors = len(self._bulk_ocr_errors)
        active_keys = sum(
            key not in self._bulk_ocr_disabled_keys for key in self._bulk_ocr_keys
        )
        self.statusBar().showMessage(
            f"Đã nhận diện {self._bulk_ocr_done}/{self._bulk_ocr_total} ảnh"
            f" • dùng lại {self._bulk_ocr_reused} • đang chạy {running}"
            f" • key hoạt động {active_keys}"
            f" • key loại {len(self._bulk_ocr_disabled_keys)} • lỗi {errors}"
        )

    def _finish_bulk_ocr(self) -> None:
        total = self._bulk_ocr_total
        success = self._bulk_ocr_success
        reused = self._bulk_ocr_reused
        errors = len(self._bulk_ocr_errors)
        disabled_keys = len(self._bulk_ocr_disabled_keys)
        self._bulk_ocr_id = None
        self._bulk_ocr_queue.clear()
        self._bulk_ocr_reserve_keys.clear()
        self._bulk_ocr_busy_keys.clear()
        self._ocr_running_image_ids.clear()
        self._set_ocr_running(False)
        self._set_bulk_ocr_controls_locked(False)
        self.image_viewer.set_ocr_all_progress()
        self.statusBar().showMessage(
            f"Nhận diện tất cả hoàn tất: {success}/{total} ảnh đã gửi OCR"
            f" • dùng lại {reused} • key loại {disabled_keys} • lỗi {errors}",
            8000,
        )

    def _run_ocr(
        self,
        image: InvoiceImage,
        config: OcrRunConfig,
        attempted_keys: set[str] | None = None,
    ) -> None:
        """Gửi ảnh lên API OCR ở luồng nền; capture image/invoice tại thời điểm bấm."""
        invoice_id = image.invoice_id
        source_edit_version = image.edit_version
        profile = config.profile
        attempted = set(attempted_keys or ())
        api_key = next(
            (key for key in config.active_api_keys if key not in attempted), ""
        )
        if not api_key:
            message = "Không còn API key khả dụng để nhận diện ảnh này."
            self._update_image_ocr_state(image.id, "error", message=message)
            QMessageBox.warning(self, "Không thể nhận diện", message)
            return
        attempted.add(api_key)
        self._set_ocr_running(True, image.id)
        self._update_image_ocr_state(image.id, "processing")
        self.statusBar().showMessage(
            f"Đang chuẩn bị và nhận diện ảnh “{image.original_name}”…"
        )

        def work() -> object:
            try:
                prepared = self.image_service.prepare_ocr_input(image)
                image_bytes = prepared.path.read_bytes()
            except Exception as error:
                return _BulkOcrWorkResult(image_error=str(error))
            try:
                result = OcrApiClient().run(
                    profile,
                    image_bytes,
                    api_key=api_key,
                    filename=prepared.path.name,
                    mime_type="image/jpeg",
                    prompt=profile.prompt_text,
                )
            except Exception as error:
                return _BulkOcrWorkResult(api_error=str(error))
            return _BulkOcrWorkResult(prepared=prepared, result=result)

        def succeeded(result: object) -> None:
            self._set_ocr_running(False)
            current_image = self.repository.get_image(image.id)
            if current_image is None:
                # Ảnh (hoặc cả hồ sơ) đã bị xóa trong lúc chờ API: bỏ kết
                # quả, không INSERT payload cho image_id không còn tồn tại
                # (PRAGMA foreign_keys=ON sẽ ném IntegrityError).
                self.statusBar().showMessage(
                    f"Ảnh “{image.original_name}” đã bị xóa trong lúc nhận "
                    "dạng; bỏ qua kết quả OCR",
                    6000,
                )
                return
            if current_image.edit_version != source_edit_version:
                self._update_image_ocr_state(
                    image.id,
                    "pending",
                    message="Ảnh đã thay đổi trong lúc OCR; hãy nhận dạng lại.",
                )
                self.statusBar().showMessage(
                    f"Ảnh “{image.original_name}” đã thay đổi; bỏ kết quả OCR cũ",
                    6000,
                )
                return
            if not isinstance(result, _BulkOcrWorkResult):
                message = "Kết quả API không hợp lệ."
                self._persist_disabled_ocr_key(api_key)
                if self._retry_single_ocr(current_image, attempted, message):
                    return
                self._update_image_ocr_state(image.id, "error", message=message)
                QMessageBox.warning(self, "Không thể nhận diện", message)
                return
            if result.image_error:
                message = result.image_error[:OCR_MESSAGE_LIMIT] or "Lỗi xử lý ảnh."
                self._update_image_ocr_state(image.id, "error", message=message)
                QMessageBox.warning(self, "Không thể nhận diện", message)
                return
            if result.api_error:
                message = result.api_error[:OCR_MESSAGE_LIMIT] or "Lỗi API không xác định."
                save_error = self._persist_disabled_ocr_key(api_key)
                if self._retry_single_ocr(current_image, attempted, message):
                    return
                if save_error:
                    message = f"{message}\n{save_error}"
                self._update_image_ocr_state(
                    image.id, "error", message=message[:OCR_MESSAGE_LIMIT]
                )
                QMessageBox.warning(self, "Không thể nhận diện", message)
                return
            if not isinstance(result.prepared, PreparedOcrImage) or not isinstance(
                result.result, OcrRunResult
            ):
                message = "Kết quả API không hợp lệ."
                self._persist_disabled_ocr_key(api_key)
                if self._retry_single_ocr(current_image, attempted, message):
                    return
                self._update_image_ocr_state(image.id, "error", message=message)
                QMessageBox.warning(self, "Không thể nhận diện", message)
                return
            prepared, ocr_result = result.prepared, result.result
            if current_image.ocr_input_fingerprint != prepared.image.ocr_input_fingerprint:
                self._update_image_ocr_state(image.id, "pending")
                return
            self.repository.save_image_ocr_payload(
                image.id,
                original_json=ocr_result.canonical.to_json(),
                raw_response=ocr_result.exchange.raw_response,
                source_edit_version=source_edit_version,
                source_ocr_input_fingerprint=prepared.image.ocr_input_fingerprint,
            )
            if ocr_result.canonical.status == "error" or not ocr_result.canonical.rows:
                message = (
                    "; ".join(ocr_result.canonical.warnings)
                    or "OCR không nhận dạng được dòng dữ liệu nào."
                )
                if self._retry_single_ocr(current_image, attempted, message):
                    return
            self._handle_ocr_result(prepared.image, invoice_id, ocr_result.canonical)

        def failed(message: str) -> None:
            self._set_ocr_running(False)
            current_image = self.repository.get_image(image.id)
            if current_image is None:
                self.statusBar().showMessage(
                    f"Ảnh “{image.original_name}” đã bị xóa trong lúc nhận dạng; "
                    "bỏ qua kết quả OCR",
                    6000,
                )
                return
            if current_image.edit_version != source_edit_version:
                self._update_image_ocr_state(
                    image.id,
                    "pending",
                    message="Ảnh đã thay đổi trong lúc OCR; hãy nhận dạng lại.",
                )
                return
            summary = message.strip()[:OCR_MESSAGE_LIMIT] or "Lỗi không xác định."
            save_error = self._persist_disabled_ocr_key(api_key)
            if self._retry_single_ocr(current_image, attempted, summary):
                return
            if save_error:
                summary = f"{summary}\n{save_error}"
            self._update_image_ocr_state(image.id, "error", message=summary)
            QMessageBox.warning(self, "Không thể nhận diện", summary)

        self._start_background(work, succeeded, failed)

    def _retry_single_ocr(
        self,
        image: InvoiceImage,
        attempted_keys: set[str],
        message: str,
    ) -> bool:
        config = self._ocr_config
        if config is None or not any(
            key not in attempted_keys for key in config.active_api_keys
        ):
            return False
        self._update_image_ocr_state(
            image.id,
            "processing",
            message="Đang thử lại bằng API key khác.",
        )
        self.statusBar().showMessage(
            f"{message[:120]} • đang thử key khác cho “{image.original_name}”…"
        )
        self._run_ocr(image, config, attempted_keys)
        return True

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
        image = self._apply_ocr_image_metadata(image, result)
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

    def _apply_ocr_image_metadata(
        self, image: InvoiceImage, result: OcrTableResult
    ) -> InvoiceImage:
        """Persist recognized date and the joined per-image header note."""
        document_date = result.document_date.strip()
        recognized_note = result.combined_note_text().strip()
        if not document_date and not recognized_note:
            return image
        current = self.repository.get_image(image.id)
        if current is None:
            return image
        selected = self._selected_image is not None and self._selected_image.id == image.id
        existing_note = (
            self.image_note_input.text().strip()
            if selected
            else current.note_text
        )
        updated = self.repository.update_image_metadata(
            image.id,
            document_date=document_date or current.document_date,
            note_text=recognized_note or existing_note,
        )
        if updated is None:
            return current
        self._refresh_image_entry(updated)
        if selected:
            self._selected_image = updated
            self._load_image_metadata(updated)
        return updated

    def _matched_ocr_rows(
        self, result: OcrTableResult
    ) -> tuple[list[dict[str, object]], int]:
        """Chuẩn hóa và tự áp sản phẩm cho các kết quả khớp mức OK."""
        matches = self.product_matcher.match_rows(result.rows)
        prepared: list[dict[str, object]] = []
        matched_count = 0
        for row, match in zip(result.rows, matches, strict=True):
            values = row.to_dict()
            values["ocr_source_text"] = row.description
            if (
                match.product is not None
                and match.status in {MATCH_OK, MATCH_WARNING}
                and match.score >= AUTO_MATCH_REVIEW_THRESHOLD
            ):
                product = match.product
                values.update(
                    {
                        "product_id": product.id,
                        "description": product.name,
                        "product_code": product.code or row.product_code,
                        "unit": product.unit or row.unit,
                        "unit_price": product.unit_price or row.unit_price,
                    }
                )
                matched_count += 1
            prepared.append(values)
        return prepared, matched_count

    def _apply_ocr_result(
        self, image: InvoiceImage, invoice_id: str, result: OcrTableResult
    ) -> None:
        confidence = _mean_ocr_confidence(result.rows)
        if self.current_invoice is None or self.current_invoice.id != invoice_id:
            # Hồ sơ đã đổi trong lúc chạy: không đụng bảng của hồ sơ khác.
            self._update_image_ocr_state(image.id, "review", confidence=confidence)
            self.statusBar().showMessage(
                f"OCR xong cho {image.original_name}; mở lại hồ sơ và bấm "
                "Nhận diện để áp dụng",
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
        rows, matched_count = self._matched_ocr_rows(result)
        if image.id != self._active_image_id:
            self._active_image_id = image.id
            self.editor.model.image_id = image.id
        self.editor.apply_ocr_rows(rows)
        self._mark_dirty()
        # Kết quả đã thật sự vào bảng: khi lưu hồ sơ mới được phép 'confirmed'.
        self._update_image_ocr_state(image.id, "review", confidence=confidence)
        message = (
            f"OCR nhận dạng {len(result.rows)} dòng"
            f" • tự khớp {matched_count} sản phẩm"
        )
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
            self._update_current_invoice_combo_label()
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
            item.setText(self._image_list_text(image, row + 1))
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
        self._refresh_status_indicators()

    def _set_ocr_running(self, running: bool, image_id: str | None = None) -> None:
        """Khóa các nút nhận diện trong lúc một hoặc nhiều ảnh đang chạy.

        Dùng set_ocr_locked của viewer thay vì setEnabled trực tiếp: đổi ảnh
        trong lúc chạy làm set_image_data bật lại toàn bộ nút, còn khóa này
        được _set_tools_enabled tôn trọng nên nút OCR vẫn tắt.
        """
        previous_image_id = self._ocr_image_id
        self._ocr_pending = running
        self._ocr_image_id = image_id if running else None
        if running and image_id is not None:
            self._ocr_running_image_ids.add(image_id)
        elif not running and previous_image_id is not None:
            self._ocr_running_image_ids.discard(previous_image_id)
        self.image_viewer.set_ocr_locked(running)
        self._sync_ocr_image_edit_lock()

    def _toggle_image_multi_select(self, enabled: bool) -> None:
        current = self.image_list.currentItem()
        self.image_list.setSelectionMode(
            QAbstractItemView.SelectionMode.MultiSelection
            if enabled
            else QAbstractItemView.SelectionMode.SingleSelection
        )
        self.select_images_button.setText("Bỏ chọn" if enabled else "Chọn")
        self.image_list.setDragDropMode(
            QAbstractItemView.DragDropMode.NoDragDrop
            if enabled
            else QAbstractItemView.DragDropMode.InternalMove
        )
        if not enabled:
            self.image_list.clearSelection()
            if current is not None:
                current.setSelected(True)
                self.image_list.setCurrentItem(current)

    def _selected_image_items_for_delete(self) -> list[QListWidgetItem]:
        items = self.image_list.selectedItems()
        if self.select_images_button.isChecked() and items:
            return items
        current = self.image_list.currentItem()
        return [current] if current is not None else []

    def _delete_selected_image(self) -> None:
        items = self._selected_image_items_for_delete()
        images: list[InvoiceImage] = []
        for item in items:
            image = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(image, InvoiceImage):
                images.append(image)
        images = list({image.id: image for image in images}.values())
        if not images:
            return
        if self._bulk_ocr_id is not None or any(
            image.id in self._ocr_running_image_ids for image in images
        ):
            self.statusBar().showMessage(
                "Không thể xóa ảnh khi đang nhận diện", 3500
            )
            return
        if len(images) == 1:
            message = f"Xóa ảnh “{images[0].original_name}” khỏi hồ sơ?"
        else:
            message = f"Xóa {len(images)} ảnh đã chọn khỏi hồ sơ?"
        answer = QMessageBox.question(
            self,
            "Xóa ảnh",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        for image in images:
            deleted = self.repository.delete_image(image.id)
            if deleted:
                self._image_item_drafts.pop(deleted.id, None)
                self.image_service.delete_image_file(deleted)
                self._image_preview_cache = {
                    key: value
                    for key, value in self._image_preview_cache.items()
                    if key[0] != deleted.id
                }
                self._thumbnail_icon_cache = {
                    key: value
                    for key, value in self._thumbnail_icon_cache.items()
                    if key[0] != deleted.id
                }
        self._refresh_images()
        if self.select_images_button.isChecked():
            self.select_images_button.setChecked(False)
        if self.current_invoice:
            self._refresh_invoice_list(self.current_invoice.id)

    def _delete_selected_image_legacy(self) -> None:
        item = self.image_list.currentItem()
        if item is None:
            return
        image = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(image, InvoiceImage):
            return
        if image.id in self._ocr_running_image_ids or self._bulk_ocr_id is not None:
            self.statusBar().showMessage(
                "Không thể xóa ảnh khi đang nhận diện", 3500
            )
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
            self._image_item_drafts.pop(image.id, None)
            self.image_service.delete_image_file(deleted)
            self._image_preview_cache = {
                key: value
                for key, value in self._image_preview_cache.items()
                if key[0] != deleted.id
            }
            self._thumbnail_icon_cache = {
                key: value
                for key, value in self._thumbnail_icon_cache.items()
                if key[0] != deleted.id
            }
        self._refresh_images()
        if self.current_invoice:
            self._refresh_invoice_list(self.current_invoice.id)

    def _open_profile_deletion_dialog(self) -> None:
        self._cache_current_workspace()
        invoices = self.repository.list_all()
        if not invoices:
            QMessageBox.information(self, "Xóa hồ sơ", "Chưa có hồ sơ để xóa.")
            return
        dialog = ProfileDeletionDialog(
            invoices,
            invoice_labeler=self._invoice_combo_text,
            parent=self,
        )

        def delete_checked() -> None:
            checked_ids = dialog.checked_invoice_ids()
            if not checked_ids:
                self.statusBar().showMessage("Chưa chọn hồ sơ để xóa", 3000)
                return
            answer = QMessageBox.question(
                self,
                "Xóa hồ sơ",
                f"Xóa {len(checked_ids)} hồ sơ đã chọn và toàn bộ ảnh đính kèm?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            if not self._delete_invoices(checked_ids):
                return
            for row in reversed(range(dialog.list_widget.count())):
                item = dialog.list_widget.item(row)
                invoice_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
                if invoice_id in checked_ids:
                    dialog.list_widget.takeItem(row)
            self.statusBar().showMessage(f"Đã xóa {len(checked_ids)} hồ sơ", 3000)

        dialog.delete_button.clicked.connect(delete_checked)
        dialog.exec()

    def _focus_invoice_list(self) -> None:
        if not self.sidebar.isVisible():
            self._set_sidebar_visible(True)
        self.invoice_combo.setFocus()
        if self.invoice_combo.currentIndex() == 0 and self.invoice_combo.count() > 1:
            self.invoice_combo.showPopup()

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
        self._dirty_invoice_ids.add(self.current_invoice.id)
        self.dirty = True
        self._update_window_title()
        self._update_current_invoice_combo_label()
        self._refresh_status_indicators()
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
            self._dirty_invoice_ids.clear()
            self._invoice_workspace_drafts.clear()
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
        self._image_display_generation += 1
        self._image_save_pending = False
        self._image_import_pending = False
        self._editing_image = None
        self._selected_image = None
        self._set_image_edit_locked(False)
        self.current_invoice = None
        self._set_product_catalog_scope(None)
        self._active_image_id = ""
        self._persisted_table_revision = -1
        self._image_item_drafts = {}
        self.dirty = bool(self._dirty_invoice_ids)
        self.invoice_info.set_invoice(None)
        self.editor.set_invoice_items(None, [])
        self._review_timer.stop()
        self._clear_review_results()
        self.image_list.clear()
        self.image_viewer.clear()
        self._sync_image_counts()
        self._load_image_metadata(None)
        self._update_window_title()

    def _update_window_title(self) -> None:
        title = "Phần Mềm Xuất Kho"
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
            "Đang nhận diện",
            "Một hoặc nhiều ảnh đang được nhận diện. Thoát và bỏ kết quả đang chờ?",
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
        image_ids = set(self._ocr_running_image_ids)
        if self._ocr_image_id is not None:
            image_ids.add(self._ocr_image_id)
        self._bulk_ocr_id = None
        self._bulk_ocr_queue.clear()
        self._bulk_ocr_reserve_keys.clear()
        self._bulk_ocr_busy_keys.clear()
        self._ocr_running_image_ids.clear()
        self._set_ocr_running(False)
        for image_id in image_ids:
            self.repository.update_image_ocr_status(
                image_id,
                "pending",
                message="Nhận diện bị hủy do đóng ứng dụng; hãy chạy lại.",
            )
        if self.current_invoice is not None:
            for image in self.repository.list_images(self.current_invoice.id):
                if image.ocr_status == "processing":
                    self.repository.update_image_ocr_status(
                        image.id,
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
            event.accept()
        else:
            event.ignore()
