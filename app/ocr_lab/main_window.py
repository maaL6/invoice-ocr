from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QSize, QThreadPool, Qt
from PySide6.QtGui import (
    QBrush,
    QCloseEvent,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QIcon,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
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
    OcrTableRow,
    built_in_profiles,
)
from app.ocr_lab.profile_store import ApiProfileStore
from app.ocr_lab.session_store import (
    OcrSessionStateUpdate,
    OcrSessionStore,
    SavedOcrDocument,
)
from app.database.product_repository import ProductRepository
from app.domain.product import Product
from app.services.invoice_business_engine import (
    AUDIT_OK,
    AUDIT_UNKNOWN,
    AUDIT_WARNING_DATA,
    AUDIT_WARNING_MATCH,
    AUDIT_WARNING_MATH,
    AUDIT_WARNING_PRICE,
    InvoiceAuditResult,
    InvoiceBusinessEngine,
    decimal_json,
    format_decimal,
    format_money,
)
from app.services.invoice_excel_export import (
    InvoiceExportMetadata,
    InvoiceExportRow,
    InvoiceExcelExportService,
    export_rows_for_document,
    next_available_export_path,
    normalize_document_date,
    parse_document_date,
)
from app.services.product_matcher import (
    MATCH_OK,
    MATCH_UNKNOWN,
    MATCH_WARNING,
    ProductMatcher,
    ProductMatchResult,
)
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
    document_date: str = ""
    note_text: str = ""
    original_result: OcrTableResult | None = None
    corrected_result: OcrTableResult | None = None
    raw_response: str = ""
    added_to_batch: bool = False


@dataclass(slots=True)
class BatchOcrItem:
    image: LabImage
    result: OcrRunResult | None = None
    error: str = ""


@dataclass(frozen=True, slots=True)
class BatchDocumentSnapshot:
    image_id: str
    image_path: Path
    document_date: str
    note_text: str
    original_result: OcrTableResult | None
    corrected_result: OcrTableResult | None
    raw_response: str
    added_to_batch: bool


@dataclass(frozen=True, slots=True)
class BatchExportPreparation:
    export_rows: tuple[InvoiceExportRow, ...] = ()
    normalized_dates: tuple[tuple[str, str], ...] = ()
    problems: tuple[str, ...] = ()


class OcrLabWindow(QMainWindow):
    def __init__(
        self,
        profile_store: ApiProfileStore,
        api_client: OcrApiClient | None = None,
        product_repository: ProductRepository | None = None,
        session_store: OcrSessionStore | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.profile_store = profile_store
        self.api_client = api_client or OcrApiClient()
        self.product_repository = product_repository
        self.session_store = session_store
        self.product_matcher = (
            ProductMatcher(product_repository) if product_repository is not None else None
        )
        self.product_excel_service: object | None = None
        self.excel_export_service = InvoiceExcelExportService()
        self.template_path = (
            Path(__file__).parents[2]
            / "data"
            / "template xuất kho.xls"
        )
        self.business_engine = InvoiceBusinessEngine()
        self._raw_ocr_result: OcrTableResult | None = None
        self._ocr_result: OcrTableResult | None = None
        self._match_results: list[ProductMatchResult] = []
        self._audit_results: list[InvoiceAuditResult] = []
        self._manual_edits: set[tuple[int, str]] = set()
        self._populating_result_table = False
        self._syncing_metadata = False
        self._selection_guard = False
        self._last_export_path = ""
        self._batch_export_running = False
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
        self.move_image_up_button = QPushButton("↑")
        self.move_image_up_button.setObjectName("subtleButton")
        self.move_image_up_button.setToolTip("Đưa ảnh đang chọn lên một vị trí")
        self.move_image_up_button.clicked.connect(lambda: self._move_selected_image(-1))
        self.move_image_down_button = QPushButton("↓")
        self.move_image_down_button.setObjectName("subtleButton")
        self.move_image_down_button.setToolTip("Đưa ảnh đang chọn xuống một vị trí")
        self.move_image_down_button.clicked.connect(lambda: self._move_selected_image(1))
        self.sort_images_button = QPushButton("Sắp xếp tên")
        self.sort_images_button.setObjectName("subtleButton")
        self.sort_images_button.clicked.connect(self._sort_images_by_name)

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
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
        )
        self.result_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.result_table.setAlternatingRowColors(True)
        self.result_table.verticalHeader().setVisible(False)
        self.result_table.itemChanged.connect(self._ocr_cell_changed)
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
        self.result_tabs.addTab(self.result_table, "1. OCR có thể sửa")
        self.result_tabs.addTab(self._build_product_matching_panel(), "2. Khớp sản phẩm")
        self.result_tabs.addTab(self._build_audit_panel(), "3. Đối soát")
        self.result_tabs.addTab(self.canonical_view, "JSON chuẩn")
        self.result_tabs.addTab(self.raw_view, "Response gốc")

        self.result_status = QLabel("Chưa chạy OCR")
        self.result_status.setObjectName("mutedText")
        self.copy_json_button = QPushButton("Sao chép JSON")
        self.copy_json_button.setObjectName("subtleButton")
        self.copy_json_button.clicked.connect(self._copy_canonical_json)
        self.copy_json_button.setEnabled(False)
        self.reset_ocr_edits_button = QPushButton("Hoàn tác sửa OCR")
        self.reset_ocr_edits_button.setObjectName("subtleButton")
        self.reset_ocr_edits_button.clicked.connect(self._reset_ocr_edits)
        self.reset_ocr_edits_button.setEnabled(False)
        self.delete_ocr_rows_button = QPushButton("Xóa dòng đã chọn")
        self.delete_ocr_rows_button.setObjectName("subtleButton")
        self.delete_ocr_rows_button.clicked.connect(self._delete_selected_ocr_rows)
        self.delete_ocr_rows_button.setEnabled(False)

        result_header_layout = QHBoxLayout()
        result_header_layout.addWidget(
            QLabel("Kết quả bảng vật tư — nhấp đúp ô OCR để sửa trước khi khớp")
        )
        result_header_layout.addStretch(1)
        result_header_layout.addWidget(self.result_status)
        result_header_layout.addWidget(self.delete_ocr_rows_button)
        result_header_layout.addWidget(self.reset_ocr_edits_button)
        result_header_layout.addWidget(self.copy_json_button)

        result_panel = QFrame()
        result_panel.setObjectName("panel")
        result_layout = QVBoxLayout(result_panel)
        result_layout.setContentsMargins(12, 12, 12, 12)
        result_layout.addLayout(result_header_layout)
        result_layout.addWidget(self._build_document_workflow_panel())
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
        self._refresh_catalog_status()
        self._restore_export_settings()
        self._restore_saved_images()

    def _build_document_workflow_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("documentWorkflow")

        self.common_export_group = QGroupBox("THÔNG TIN CHUNG CỦA FILE EXCEL")
        self.common_export_group.setObjectName("commonExportGroup")

        self.company_name_input = QLineEdit()
        self.company_name_input.setPlaceholderText("Bắt buộc — tự chuyển IN HOA")
        self.company_name_input.editingFinished.connect(self._export_metadata_changed)
        self.company_address_input = QLineEdit()
        self.company_address_input.setPlaceholderText("Bắt buộc")
        self.company_address_input.editingFinished.connect(self._export_metadata_changed)
        self.tax_id_input = QLineEdit()
        self.tax_id_input.setPlaceholderText("Bắt buộc — mã số thuế")
        self.tax_id_input.setMaximumWidth(220)
        self.tax_id_input.editingFinished.connect(self._export_metadata_changed)
        self.export_date_input = QLineEdit()
        self.export_date_input.setPlaceholderText("Bắt buộc — dd.mm.yyyy")
        self.export_date_input.setMaximumWidth(180)
        now = datetime.now()
        self.export_date_input.setText(f"{now.day}.{now.month}.{now.year}")
        self.export_date_input.editingFinished.connect(self._export_metadata_changed)

        company_row = QHBoxLayout()
        company_row.addWidget(QLabel("Doanh nghiệp *"))
        company_row.addWidget(self.company_name_input, 2)
        company_row.addWidget(QLabel("MST *"))
        company_row.addWidget(self.tax_id_input)
        address_row = QHBoxLayout()
        address_row.addWidget(QLabel("Địa chỉ *"))
        address_row.addWidget(self.company_address_input, 1)
        address_row.addWidget(QLabel("Ngày tạo file *"))
        address_row.addWidget(self.export_date_input)
        company_hint = QLabel(
            "Chỉ nhập một lần cho cả phiên/file Excel. Ngày tạo file tự điền theo hôm nay và có thể sửa."
        )
        company_hint.setObjectName("mutedText")

        common_layout = QVBoxLayout(self.common_export_group)
        common_layout.setContentsMargins(10, 12, 10, 8)
        common_layout.setSpacing(6)
        common_layout.addWidget(company_hint)
        common_layout.addLayout(company_row)
        common_layout.addLayout(address_row)

        self.image_metadata_group = QGroupBox("THÔNG TIN RIÊNG CỦA ẢNH ĐANG CHỌN")
        self.image_metadata_group.setObjectName("imageMetadataGroup")

        self.document_date_input = QLineEdit()
        self.document_date_input.setPlaceholderText("Không bắt buộc — dd.mm.yyyy")
        self.document_date_input.setMaximumWidth(190)
        self.document_date_input.editingFinished.connect(self._metadata_changed)
        self.note_input = QLineEdit()
        self.note_input.setPlaceholderText("Không bắt buộc")
        self.note_input.editingFinished.connect(self._metadata_changed)

        fields = QHBoxLayout()
        fields.addWidget(QLabel("Ngày hóa đơn"))
        fields.addWidget(self.document_date_input)
        fields.addWidget(QLabel("Ghi chú"))
        fields.addWidget(self.note_input, 1)

        self.metadata_warning = QLabel(
            "Ngày và Ghi chú không bắt buộc. Nếu có ngày, dòng đầu hóa đơn sẽ ghi vào cột STT."
        )
        self.metadata_warning.setObjectName("metadataStatus")
        self.metadata_warning.setProperty("state", "warning")
        self.metadata_warning.setWordWrap(True)

        self.save_to_batch_button = QPushButton("Lưu hóa đơn vào tổng hợp")
        self.save_to_batch_button.clicked.connect(self._save_document_to_batch)
        self.export_excel_button = QPushButton("Xuất file Excel…")
        self.export_excel_button.setObjectName("subtleButton")
        self.export_excel_button.clicked.connect(self._export_batch_to_excel)
        self.export_excel_button.setToolTip(f"Template: {self.template_path}")
        self.save_all_export_button = QPushButton("Lưu tất cả & xuất bản mới")
        self.save_all_export_button.clicked.connect(self._save_all_and_reexport)
        self.save_all_export_button.setToolTip(
            "Lưu toàn bộ ảnh đã OCR rồi tạo một file Excel mới, không ghi đè bản trước."
        )
        self.batch_status = QLabel("Tổng hợp: 0 hóa đơn")
        self.batch_status.setObjectName("mutedText")

        actions = QHBoxLayout()
        actions.addWidget(self.metadata_warning, 1)
        actions.addWidget(self.batch_status)
        actions.addWidget(self.save_to_batch_button)
        actions.addWidget(self.export_excel_button)
        actions.addWidget(self.save_all_export_button)

        image_metadata_layout = QVBoxLayout(self.image_metadata_group)
        image_metadata_layout.setContentsMargins(10, 12, 10, 8)
        image_metadata_layout.setSpacing(6)
        image_metadata_layout.addLayout(fields)
        image_metadata_layout.addLayout(actions)

        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)
        layout.addWidget(self.common_export_group)
        layout.addWidget(self.image_metadata_group)
        return panel

    def _build_product_matching_panel(self) -> QWidget:
        panel = QWidget()
        self.catalog_status = QLabel()
        self.catalog_status.setObjectName("mutedText")

        self.import_catalog_button = QPushButton("Nhập bảng giá…")
        self.import_catalog_button.setObjectName("subtleButton")
        self.import_catalog_button.clicked.connect(self._import_product_catalog)
        self.rematch_button = QPushButton("Khớp lại")
        self.rematch_button.setObjectName("subtleButton")
        self.rematch_button.clicked.connect(self._run_product_matching)
        self.confirm_match_button = QPushButton("Xác nhận gợi ý")
        self.confirm_match_button.clicked.connect(self._confirm_suggested_match)
        self.choose_match_button = QPushButton("Chọn sản phẩm khác…")
        self.choose_match_button.clicked.connect(self._choose_product_for_match)
        self.copy_match_json_button = QPushButton("Sao chép JSON đã làm sạch")
        self.copy_match_json_button.setObjectName("subtleButton")
        self.copy_match_json_button.clicked.connect(self._copy_matched_json)

        actions = QHBoxLayout()
        actions.addWidget(self.catalog_status)
        actions.addStretch(1)
        actions.addWidget(self.import_catalog_button)
        actions.addWidget(self.rematch_button)
        actions.addWidget(self.confirm_match_button)
        actions.addWidget(self.choose_match_button)
        actions.addWidget(self.copy_match_json_button)

        self.match_table = QTableWidget(0, 9)
        self.match_table.setObjectName("productMatchTable")
        self.match_table.setHorizontalHeaderLabels(
            [
                "OCR đọc được",
                "Mã chuẩn",
                "Tên sản phẩm chuẩn",
                "Quy cách",
                "ĐVT",
                "Giá gợi ý",
                "Điểm",
                "Trạng thái",
                "Kiểu khớp",
            ]
        )
        self.match_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.match_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.match_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.match_table.setAlternatingRowColors(True)
        self.match_table.verticalHeader().setVisible(False)
        self.match_table.cellDoubleClicked.connect(
            lambda _row, _column: self._choose_product_for_match()
        )
        match_header = self.match_table.horizontalHeader()
        match_header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        match_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        match_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

        hint = QLabel(
            "Điểm khớp kết hợp tên + quy cách; quy cách xung đột sẽ bị hạ điểm mạnh. "
            "Xanh: tự khớp ≥80 • Vàng: cần kiểm tra 50–79.99 • "
            "Đỏ: chưa khớp <50. Nhấp đúp một dòng để chọn đúng sản phẩm; "
            "lựa chọn sẽ được học cho lần sau."
        )
        hint.setObjectName("mutedText")
        hint.setWordWrap(True)

        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addLayout(actions)
        layout.addWidget(hint)
        layout.addWidget(self.match_table, 1)
        return panel

    def _build_audit_panel(self) -> QWidget:
        panel = QWidget()
        self.audit_summary = QLabel("Chưa có dữ liệu đối soát")
        self.audit_summary.setObjectName("mutedText")
        self.copy_audit_json_button = QPushButton("Sao chép JSON Phase 3")
        self.copy_audit_json_button.setObjectName("subtleButton")
        self.copy_audit_json_button.clicked.connect(self._copy_audit_json)
        self.copy_audit_json_button.setEnabled(False)

        header = QHBoxLayout()
        header.addWidget(self.audit_summary)
        header.addStretch(1)
        header.addWidget(self.copy_audit_json_button)

        self.audit_table = QTableWidget(0, 10)
        self.audit_table.setObjectName("invoiceAuditTable")
        self.audit_table.setHorizontalHeaderLabels(
            [
                "Tên chuẩn",
                "SKU",
                "SL",
                "Giá hóa đơn",
                "Giá áp dụng",
                "Tiền hóa đơn",
                "Tiền tính lại",
                "Nguồn giá",
                "Trạng thái",
                "Cảnh báo",
            ]
        )
        self.audit_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.audit_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.audit_table.setAlternatingRowColors(True)
        self.audit_table.verticalHeader().setVisible(False)
        audit_header = self.audit_table.horizontalHeader()
        audit_header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        audit_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        audit_header.setSectionResizeMode(9, QHeaderView.ResizeMode.Stretch)

        hint = QLabel(
            "Giá áp dụng ưu tiên biến thể/danh mục; sản phẩm chưa có mới dùng giá OCR. "
            "Engine kiểm tra đồng thời giá hóa đơn và phép tính Số lượng × Đơn giá."
        )
        hint.setObjectName("mutedText")
        hint.setWordWrap(True)

        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addLayout(header)
        layout.addWidget(hint)
        layout.addWidget(self.audit_table, 1)
        return panel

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
        order_buttons = QHBoxLayout()
        order_buttons.addWidget(self.move_image_up_button)
        order_buttons.addWidget(self.move_image_down_button)
        order_buttons.addWidget(self.sort_images_button, 1)

        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 16, 14, 14)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addSpacing(6)
        layout.addWidget(self.image_list, 1)
        layout.addLayout(order_buttons)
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

        self.run_ocr_button = QPushButton("OCR tất cả ảnh chưa xử lý")
        self.run_ocr_button.setObjectName("ocrButton")
        self.run_ocr_button.clicked.connect(self._run_ocr)
        self.run_ocr_button.setToolTip(
            "Chạy tuần tự toàn bộ ảnh chưa có kết quả để tránh quá tải và giữ lại các ảnh đã sửa."
        )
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

    def _refresh_catalog_status(self) -> None:
        count = self.product_matcher.product_count if self.product_matcher else 0
        self.catalog_status.setText(f"Danh mục: {count} sản phẩm")
        enabled = self.product_repository is not None and self.product_matcher is not None
        self.import_catalog_button.setEnabled(enabled)
        self.rematch_button.setEnabled(enabled and self._ocr_result is not None)
        has_matches = bool(self._match_results)
        self.confirm_match_button.setEnabled(enabled and has_matches)
        self.choose_match_button.setEnabled(enabled and has_matches)
        self.copy_match_json_button.setEnabled(has_matches)

    def _import_product_catalog(self) -> None:
        if self.product_repository is None or self.product_matcher is None:
            return
        from app.services.product_excel_service import ProductExcelService
        from app.ui.product_catalog import ProductImportPreviewDialog

        if self.product_excel_service is None:
            self.product_excel_service = ProductExcelService()
        product_excel_service = self.product_excel_service
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn bảng giá Excel",
            "",
            "Excel (*.xlsx *.xlsm);;Tất cả file (*)",
        )
        if not path:
            return
        try:
            sheet_names = product_excel_service.sheet_names(Path(path))
            selected_sheet = sheet_names[0]
            if len(sheet_names) > 1:
                selected_sheet, accepted = QInputDialog.getItem(
                    self,
                    "Chọn sheet dữ liệu",
                    "Sheet cần nhập:",
                    list(sheet_names),
                    0,
                    False,
                )
                if not accepted:
                    return
            preview = product_excel_service.preview(Path(path), selected_sheet)
        except Exception as error:
            QMessageBox.critical(self, "Không thể đọc bảng giá", str(error))
            return
        preview_dialog = ProductImportPreviewDialog(preview, self)
        if preview_dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            imported = self.product_repository.import_rows(
                preview.rows,
                source_path=preview.source_path,
                sheet_name=preview.sheet_name,
            )
            self.product_matcher.reload_cache()
        except Exception as error:
            QMessageBox.critical(self, "Không thể nhập danh mục", str(error))
            return
        self._refresh_catalog_status()
        self._run_product_matching()
        QMessageBox.information(
            self,
            "Đã nhập bảng giá",
            f"Tạo mới: {imported.created}\n"
            f"Cập nhật: {imported.updated}\n"
            f"Không thay đổi: {imported.unchanged}\n"
            f"Mốc giá mới: {imported.price_changes}",
        )

    def _run_product_matching(self) -> None:
        if self.product_matcher is None or self._ocr_result is None:
            self._match_results = []
            self._populate_match_table()
            self._run_business_audit()
            self._refresh_catalog_status()
            return
        self._match_results = self.product_matcher.match_rows(self._ocr_result.rows)
        self._populate_match_table()
        self._run_business_audit()
        self._refresh_catalog_status()

    def _populate_match_table(self) -> None:
        self.match_table.setRowCount(len(self._match_results))
        colors = {
            MATCH_OK: QColor("#dff3e6"),
            MATCH_WARNING: QColor("#fff1cc"),
            MATCH_UNKNOWN: QColor("#fde2e2"),
        }
        labels = {
            MATCH_OK: "OK",
            MATCH_WARNING: "CẢNH BÁO",
            MATCH_UNKNOWN: "CHƯA KHỚP",
        }
        for row_index, match in enumerate(self._match_results):
            product = match.product
            values = (
                match.raw_text,
                product.code if product else "",
                product.name if product else "",
                product.specification if product else "",
                product.unit if product else "",
                product.unit_price if product else "",
                f"{match.score:.2f}%",
                labels.get(match.status, match.status),
                match.match_type,
            )
            background = QBrush(colors.get(match.status, QColor("white")))
            alternatives = "\n".join(
                f"{item.score:.2f}% • {item.product.code} • {item.product.name}"
                + (f" • {item.product.specification}" if item.product.specification else "")
                for item in match.alternatives[:5]
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setBackground(background)
                if alternatives:
                    item.setToolTip(f"Các gợi ý tốt nhất:\n{alternatives}")
                if column in (1, 4, 5, 6, 7, 8):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.match_table.setItem(row_index, column, item)
        if self._match_results:
            self.match_table.selectRow(0)
        self.match_table.resizeRowsToContents()

    def _selected_match_row(self) -> int:
        row = self.match_table.currentRow()
        return row if 0 <= row < len(self._match_results) else -1

    def _confirm_suggested_match(self) -> None:
        row = self._selected_match_row()
        if row < 0 or self.product_matcher is None:
            return
        current = self._match_results[row]
        if current.product is None:
            self._choose_product_for_match()
            return
        self._learn_match(row, current.product)

    def _choose_product_for_match(self) -> None:
        from app.ui.product_catalog import ProductCatalogDialog

        row = self._selected_match_row()
        if row < 0 or self.product_repository is None:
            return
        dialog = ProductCatalogDialog(
            self.product_repository,
            select_mode=True,
            parent=self,
        )
        dialog.search.setText(self._match_results[row].raw_text)
        dialog.refresh()
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        product = dialog.selected_product()
        if product is not None:
            self._learn_match(row, product)

    def _learn_match(self, row: int, product: Product) -> None:
        if self.product_matcher is None:
            return
        raw_text = self._match_results[row].raw_text
        try:
            self._match_results[row] = self.product_matcher.learn(raw_text, product.id)
        except Exception as error:
            QMessageBox.warning(self, "Không thể ghi nhớ ánh xạ", str(error))
            return
        self._populate_match_table()
        self.match_table.selectRow(row)
        self._run_business_audit()
        if self._selected_image is not None:
            self._selected_image.added_to_batch = False
            self._persist_image_state(self._selected_image)
            self._update_metadata_status()
        self._refresh_catalog_status()
        self.statusBar().showMessage(
            f"Đã học: “{raw_text}” → {product.code} — {product.name}", 6000
        )

    def matched_result_dict(self) -> dict[str, object]:
        if self._ocr_result is None:
            return {
                "schema_version": "invoice-table-matched/2.0",
                "status": "empty",
                "rows": [],
                "summary": {"ok": 0, "warning": 0, "unknown": 0},
            }
        rows: list[dict[str, object]] = []
        for ocr_row, match in zip(self._ocr_result.rows, self._match_results):
            values = ocr_row.to_dict()
            product = match.product if match.is_accepted else None
            if product is not None:
                values.update(
                    {
                        "description": product.name,
                        "product_code": product.code,
                        "unit": product.unit or ocr_row.unit,
                        "unit_price": product.unit_price or ocr_row.unit_price,
                    }
                )
            values["product_match"] = {
                "status": match.status,
                "type": match.match_type,
                "score": match.score,
                "raw_description": match.raw_text,
                "matched_alias": match.matched_alias,
                "product_id": product.id if product is not None else None,
                "specification": product.specification if product is not None else "",
            }
            rows.append(values)
        summary = {
            "ok": sum(item.status == MATCH_OK for item in self._match_results),
            "warning": sum(item.status == MATCH_WARNING for item in self._match_results),
            "unknown": sum(item.status == MATCH_UNKNOWN for item in self._match_results),
        }
        return {
            "schema_version": "invoice-table-matched/2.0",
            "status": "success" if summary["unknown"] == 0 else "review",
            "rows": rows,
            "summary": summary,
            "manual_corrections": self._manual_corrections(),
        }

    def _manual_corrections(self) -> list[dict[str, object]]:
        if self._raw_ocr_result is None or self._ocr_result is None:
            return []
        corrections: list[dict[str, object]] = []
        for row_index, key in sorted(self._manual_edits):
            if row_index >= len(self._raw_ocr_result.rows) or row_index >= len(
                self._ocr_result.rows
            ):
                continue
            corrections.append(
                {
                    "line_number": self._ocr_result.rows[row_index].line_number,
                    "field": key,
                    "original": getattr(self._raw_ocr_result.rows[row_index], key),
                    "corrected": getattr(self._ocr_result.rows[row_index], key),
                }
            )
        return corrections

    def _copy_matched_json(self) -> None:
        QApplication.clipboard().setText(
            json.dumps(self.matched_result_dict(), ensure_ascii=False, indent=2)
        )
        self.statusBar().showMessage("Đã sao chép JSON sau khớp sản phẩm", 3000)

    def _run_business_audit(self) -> None:
        if self._ocr_result is None or not self._match_results:
            self._audit_results = []
        else:
            self._audit_results = self.business_engine.process_rows(
                self._ocr_result.rows,
                self._match_results,
            )
        self._populate_audit_table()

    def _populate_audit_table(self) -> None:
        colors = {
            AUDIT_OK: QColor("#dff3e6"),
            AUDIT_WARNING_MATCH: QColor("#fff1cc"),
            AUDIT_WARNING_PRICE: QColor("#fff1cc"),
            AUDIT_WARNING_MATH: QColor("#ffe0a6"),
            AUDIT_WARNING_DATA: QColor("#fff1cc"),
            AUDIT_UNKNOWN: QColor("#fde2e2"),
        }
        labels = {
            AUDIT_OK: "OK",
            AUDIT_WARNING_MATCH: "KIỂM TRA KHỚP",
            AUDIT_WARNING_PRICE: "LỆCH GIÁ",
            AUDIT_WARNING_MATH: "LỆCH PHÉP TÍNH",
            AUDIT_WARNING_DATA: "THIẾU DỮ LIỆU",
            AUDIT_UNKNOWN: "CHƯA KHỚP",
        }
        source_labels = {
            "VARIANT_CATALOG": "Giá biến thể",
            "MASTER_CATALOG": "Bảng giá",
            "INVOICE_FALLBACK": "Giá OCR (dự phòng)",
            "INVOICE_VLM": "Giá OCR",
        }
        self.audit_table.setRowCount(len(self._audit_results))
        for row_index, audit in enumerate(self._audit_results):
            values = (
                audit.display_name,
                audit.matched_sku or "",
                format_decimal(audit.quantity),
                format_money(audit.invoice_price),
                format_money(audit.applied_price),
                format_money(audit.invoice_amount),
                format_money(audit.calculated_amount),
                source_labels.get(audit.price_source, audit.price_source),
                labels.get(audit.status, audit.status),
                audit.warning_msg,
            )
            background = QBrush(colors.get(audit.status, QColor("white")))
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setBackground(background)
                if audit.warning_msg:
                    item.setToolTip(audit.warning_msg)
                if column in (1, 2, 3, 4, 5, 6, 7, 8):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.audit_table.setItem(row_index, column, item)
        self.audit_table.resizeRowsToContents()
        counts = {
            status: sum(item.status == status for item in self._audit_results)
            for status in {
                AUDIT_OK,
                AUDIT_WARNING_MATCH,
                AUDIT_WARNING_PRICE,
                AUDIT_WARNING_MATH,
                AUDIT_WARNING_DATA,
                AUDIT_UNKNOWN,
            }
        }
        warning_count = len(self._audit_results) - counts[AUDIT_OK]
        self.audit_summary.setText(
            f"{len(self._audit_results)} dòng • {counts[AUDIT_OK]} OK • "
            f"{warning_count} cần kiểm tra"
            if self._audit_results
            else "Chưa có dữ liệu đối soát"
        )
        self.copy_audit_json_button.setEnabled(bool(self._audit_results))

    def audit_result_dict(self) -> dict[str, object]:
        counts = {
            status: sum(item.status == status for item in self._audit_results)
            for status in (
                AUDIT_OK,
                AUDIT_WARNING_MATCH,
                AUDIT_WARNING_PRICE,
                AUDIT_WARNING_MATH,
                AUDIT_WARNING_DATA,
                AUDIT_UNKNOWN,
            )
        }
        total = sum(
            (item.calculated_amount or 0 for item in self._audit_results),
            start=0,
        )
        return {
            "schema_version": "invoice-audit/3.0",
            "invoice_meta": {
                "total_invoice_amount": decimal_json(total),
                "line_count": len(self._audit_results),
            },
            "items": [item.to_dict() for item in self._audit_results],
            "manual_corrections": self._manual_corrections(),
            "summary": {
                "ok": counts[AUDIT_OK],
                "warning_match": counts[AUDIT_WARNING_MATCH],
                "warning_price": counts[AUDIT_WARNING_PRICE],
                "warning_math": counts[AUDIT_WARNING_MATH],
                "warning_data": counts[AUDIT_WARNING_DATA],
                "unknown": counts[AUDIT_UNKNOWN],
            },
        }

    def _copy_audit_json(self) -> None:
        QApplication.clipboard().setText(
            json.dumps(self.audit_result_dict(), ensure_ascii=False, indent=2)
        )
        self.statusBar().showMessage("Đã sao chép JSON đối soát Phase 3", 3000)

    def _restore_saved_images(self) -> None:
        if self.session_store is None:
            self._refresh_batch_status()
            return
        paths = [
            Path(record.image_path)
            for record in self.session_store.list_all()
            if Path(record.image_path).is_file()
        ]
        if paths:
            self.add_images(paths)
        self._refresh_batch_status()

    def _restore_export_settings(self) -> None:
        if self.session_store is None:
            return
        self.company_name_input.setText(
            self.session_store.get_setting("company_name")
        )
        self.company_address_input.setText(
            self.session_store.get_setting("company_address")
        )
        self.tax_id_input.setText(self.session_store.get_setting("tax_id"))
        saved_export_date = self.session_store.get_setting("export_date")
        if saved_export_date:
            self.export_date_input.setText(saved_export_date)
        else:
            self.session_store.set_setting(
                "export_date", self.export_date_input.text().strip()
            )
        self._last_export_path = self.session_store.get_setting("last_export_path")

    def _export_metadata_changed(self) -> None:
        company_name = self.company_name_input.text().strip().upper()
        if self.company_name_input.text() != company_name:
            self.company_name_input.setText(company_name)
        if self.session_store is None:
            return
        self.session_store.set_settings(
            {
                "company_name": company_name,
                "company_address": self.company_address_input.text().strip(),
                "tax_id": self.tax_id_input.text().strip(),
                "export_date": self.export_date_input.text().strip(),
            }
        )

    def _validate_export_metadata(self) -> bool:
        self._export_metadata_changed()
        required = (
            ("tên doanh nghiệp", self.company_name_input),
            ("địa chỉ", self.company_address_input),
            ("mã số thuế", self.tax_id_input),
            ("ngày tạo file", self.export_date_input),
        )
        missing = [(label, field) for label, field in required if not field.text().strip()]
        if missing:
            QMessageBox.warning(
                self,
                "Thiếu thông tin chung",
                "Bắt buộc nhập đầy đủ thông tin chung trước khi lưu hoặc xuất Excel.\n\n"
                + "Còn thiếu: "
                + ", ".join(label for label, _field in missing),
            )
            missing[0][1].setFocus()
            missing[0][1].selectAll()
            return False
        if parse_document_date(self.export_date_input.text().strip()) is None:
            QMessageBox.warning(
                self,
                "Ngày tạo file chưa hợp lệ",
                "Hãy nhập ngày tạo file theo dạng dd.mm.yyyy.",
            )
            self.export_date_input.setFocus()
            self.export_date_input.selectAll()
            return False
        return True

    @staticmethod
    def _apply_saved_record(image: LabImage, record: SavedOcrDocument) -> None:
        image.id = record.id
        image.document_date = record.document_date
        image.note_text = record.note_text
        image.original_result = record.original_result()
        image.corrected_result = record.corrected_result()
        image.raw_response = record.raw_response
        image.added_to_batch = record.added_to_batch

    def _persist_image_state(
        self, image: LabImage | None = None, *, sync_from_ui: bool = True
    ) -> None:
        image = image or self._selected_image
        if image is None:
            return
        if (
            sync_from_ui
            and image is self._selected_image
            and not self._syncing_metadata
        ):
            image.document_date = self.document_date_input.text().strip()
            image.note_text = self.note_input.text().strip()
            image.original_result = self._raw_ocr_result
            image.corrected_result = self._ocr_result
            image.raw_response = self.raw_view.toPlainText()
        if self.session_store is not None:
            self.session_store.save_state(
                image.path,
                document_date=image.document_date,
                note_text=image.note_text,
                original_result=image.original_result,
                corrected_result=image.corrected_result,
                raw_response=image.raw_response,
                added_to_batch=image.added_to_batch,
            )
        self._update_image_item_state(image)
        self._refresh_batch_status()

    def _restore_image_state(self, image: LabImage) -> None:
        self._syncing_metadata = True
        try:
            self.document_date_input.setText(image.document_date)
            self.note_input.setText(image.note_text)
        finally:
            self._syncing_metadata = False
        self._raw_ocr_result = image.original_result
        self._ocr_result = image.corrected_result
        self._manual_edits.clear()
        if image.corrected_result is None:
            self._clear_result()
            self._update_metadata_status()
            return
        self._refresh_manual_edit_markers()
        self._populate_result_table(image.corrected_result)
        self._run_product_matching()
        self.canonical_view.setPlainText(image.corrected_result.to_json())
        self.raw_view.setPlainText(image.raw_response)
        self.copy_json_button.setEnabled(True)
        self.reset_ocr_edits_button.setEnabled(self._has_ocr_edits())
        self.result_status.setText(
            f"Đã khôi phục {len(image.corrected_result.rows)} dòng OCR của ảnh này"
        )
        self.result_tabs.setCurrentIndex(0)
        self._update_metadata_status()

    def _metadata_changed(self) -> None:
        if self._syncing_metadata or self._selected_image is None:
            return
        self._selected_image.document_date = self.document_date_input.text().strip()
        self._selected_image.note_text = self.note_input.text().strip()
        self._persist_image_state(self._selected_image)
        self._update_metadata_status()

    def _update_metadata_status(self) -> None:
        image = self._selected_image
        if image is None:
            text, state = "Chọn một ảnh để bắt đầu.", "idle"
        elif image.corrected_result is None:
            text, state = "Ảnh này chưa chạy OCR.", "idle"
        elif image.added_to_batch:
            text, state = "Đã lưu hóa đơn này vào phiên tổng hợp.", "success"
        else:
            date_text = self.document_date_input.text().strip()
            if date_text and parse_document_date(date_text) is None:
                text = "Ngày đang nhập chưa đúng định dạng dd.mm.yyyy."
                state = "warning"
            else:
                text, state = (
                    "Ngày và Ghi chú có thể để trống; hãy lưu hóa đơn vào tổng hợp.",
                    "ready",
                )
        self.metadata_warning.setText(text)
        self.metadata_warning.setProperty("state", state)
        self.metadata_warning.style().unpolish(self.metadata_warning)
        self.metadata_warning.style().polish(self.metadata_warning)
        self.save_to_batch_button.setEnabled(
            not self._batch_export_running
            and image is not None
            and image.corrected_result is not None
        )

    def _save_document_to_batch(self) -> None:
        image = self._selected_image
        if image is None or self._ocr_result is None or not self._ocr_result.rows:
            QMessageBox.information(
                self, "Chưa có dữ liệu OCR", "Hãy chạy OCR cho ảnh hiện tại trước."
            )
            return
        if not self._validate_export_metadata():
            return
        document_date = self.document_date_input.text().strip()
        if document_date and parse_document_date(document_date) is None:
            QMessageBox.warning(
                self,
                "Ngày chưa hợp lệ",
                "Ngày có thể để trống; nếu nhập, hãy dùng dạng dd.mm.yyyy.",
            )
            self.document_date_input.setFocus()
            return
        if any(item.status == AUDIT_UNKNOWN for item in self._audit_results):
            QMessageBox.warning(
                self,
                "Còn sản phẩm chưa khớp",
                "Hãy sửa OCR hoặc chọn sản phẩm cho tất cả các dòng đỏ trước khi lưu.",
            )
            self.result_tabs.setCurrentIndex(1)
            return
        image.document_date = (
            normalize_document_date(document_date) if document_date else ""
        )
        image.note_text = self.note_input.text().strip()
        self._syncing_metadata = True
        self.document_date_input.setText(image.document_date)
        self._syncing_metadata = False
        image.added_to_batch = True
        self._persist_image_state(image)
        self._update_metadata_status()
        self.statusBar().showMessage(
            f"Đã lưu {image.path.name} vào phiên tổng hợp", 5000
        )
        self._select_next_unreviewed_image()

    def _select_next_unreviewed_image(self) -> None:
        current_row = self.image_list.currentRow()
        count = self.image_list.count()
        if current_row < 0 or count < 2:
            return
        for step in range(1, count):
            candidate_row = (current_row + step) % count
            candidate = self.image_list.item(candidate_row).data(Qt.ItemDataRole.UserRole)
            if isinstance(candidate, LabImage) and not candidate.added_to_batch:
                self.image_list.setCurrentRow(candidate_row)
                return

    def _refresh_batch_status(self) -> None:
        count = sum(
            isinstance(item.data(Qt.ItemDataRole.UserRole), LabImage)
            and item.data(Qt.ItemDataRole.UserRole).added_to_batch
            for item in (self.image_list.item(i) for i in range(self.image_list.count()))
        )
        self.batch_status.setText(f"Tổng hợp: {count} hóa đơn")
        self.export_excel_button.setEnabled(
            not self._batch_export_running and count > 0
        )
        self.save_all_export_button.setEnabled(
            not self._batch_export_running and self.image_list.count() > 0
        )

    def _set_batch_export_busy(self, busy: bool) -> None:
        self._batch_export_running = busy
        self._refresh_batch_status()
        self.save_to_batch_button.setEnabled(
            not busy
            and self._selected_image is not None
            and self._selected_image.corrected_result is not None
        )

    def _batch_document_snapshots(
        self, *, include_unsaved: bool
    ) -> list[BatchDocumentSnapshot]:
        snapshots: list[BatchDocumentSnapshot] = []
        for index in range(self.image_list.count()):
            image = self.image_list.item(index).data(Qt.ItemDataRole.UserRole)
            if not isinstance(image, LabImage):
                continue
            if not include_unsaved and not image.added_to_batch:
                continue
            snapshots.append(
                BatchDocumentSnapshot(
                    image_id=image.id,
                    image_path=image.path,
                    document_date=image.document_date,
                    note_text=image.note_text,
                    original_result=image.original_result,
                    corrected_result=image.corrected_result,
                    raw_response=image.raw_response,
                    added_to_batch=image.added_to_batch,
                )
            )
        return snapshots

    def _prepare_batch_export(
        self,
        snapshots: list[BatchDocumentSnapshot],
        *,
        persist_as_batch: bool,
    ) -> BatchExportPreparation:
        matcher = self.product_matcher
        problems: list[str] = []
        export_rows: list[InvoiceExportRow] = []
        normalized_dates: list[tuple[str, str]] = []

        for snapshot in snapshots:
            result = snapshot.corrected_result
            if result is None or not result.rows:
                problems.append(f"{snapshot.image_path.name}: chưa OCR")
                continue
            if snapshot.document_date and parse_document_date(snapshot.document_date) is None:
                problems.append(
                    f"{snapshot.image_path.name}: ngày chưa đúng định dạng"
                )
                continue
            if matcher is None:
                problems.append(
                    f"{snapshot.image_path.name}: chưa có danh mục sản phẩm"
                )
                continue
            matches = matcher.match_rows(result.rows)
            audits = self.business_engine.process_rows(result.rows, matches)
            if any(item.status == AUDIT_UNKNOWN for item in audits):
                problems.append(
                    f"{snapshot.image_path.name}: còn sản phẩm chưa khớp"
                )
                continue
            normalized_date = (
                normalize_document_date(snapshot.document_date)
                if snapshot.document_date
                else ""
            )
            normalized_dates.append((snapshot.image_id, normalized_date))
            export_rows.extend(
                export_rows_for_document(normalized_date, snapshot.note_text, audits)
            )

        if problems:
            return BatchExportPreparation(problems=tuple(problems))

        if persist_as_batch and self.session_store is not None:
            date_by_id = dict(normalized_dates)
            self.session_store.save_states(
                OcrSessionStateUpdate(
                    image_path=snapshot.image_path,
                    document_date=date_by_id[snapshot.image_id],
                    note_text=snapshot.note_text,
                    original_result=snapshot.original_result,
                    corrected_result=snapshot.corrected_result,
                    raw_response=snapshot.raw_response,
                    added_to_batch=True,
                )
                for snapshot in snapshots
            )

        return BatchExportPreparation(
            export_rows=tuple(export_rows),
            normalized_dates=tuple(normalized_dates),
        )

    def _save_all_and_reexport(self, _checked: bool = False) -> None:
        self._metadata_changed()
        if not self._validate_export_metadata():
            return
        snapshots = self._batch_document_snapshots(include_unsaved=True)
        if not snapshots:
            QMessageBox.information(
                self, "Chưa có dữ liệu", "Không có ảnh OCR hợp lệ để lưu và xuất."
            )
            return
        self._set_batch_export_busy(True)
        self.statusBar().showMessage(
            f"Đang chuẩn bị {len(snapshots)} hóa đơn ở chế độ nền…"
        )

        def prepared(result: object) -> None:
            if not isinstance(result, BatchExportPreparation):
                preparation_failed("Kết quả chuẩn bị dữ liệu không hợp lệ.")
                return
            if result.problems:
                self._set_batch_export_busy(False)
                QMessageBox.warning(
                    self,
                    "Chưa thể lưu hàng loạt",
                    "Hãy xử lý các ảnh sau trước khi xuất lại:\n\n"
                    + "\n".join(f"• {item}" for item in result.problems),
                )
                self.statusBar().showMessage("Chưa thể xuất: còn ảnh cần xử lý", 7000)
                return
            if not result.export_rows:
                self._set_batch_export_busy(False)
                QMessageBox.information(
                    self, "Chưa có dữ liệu", "Không có dòng hợp lệ để xuất Excel."
                )
                return

            date_by_id = dict(result.normalized_dates)
            for index in range(self.image_list.count()):
                item = self.image_list.item(index)
                image = item.data(Qt.ItemDataRole.UserRole)
                if not isinstance(image, LabImage) or image.id not in date_by_id:
                    continue
                image.document_date = date_by_id[image.id]
                image.added_to_batch = True
                base = str(
                    item.data(int(Qt.ItemDataRole.UserRole) + 1)
                    or image.path.name
                )
                item.setText("✓ " + base)
            self._refresh_batch_status()
            self._update_metadata_status()
            self._export_batch_to_excel(
                reuse_last_path=True,
                prepared_export_rows=result.export_rows,
            )

        def preparation_failed(message: str) -> None:
            self._set_batch_export_busy(False)
            QMessageBox.critical(self, "Không thể chuẩn bị dữ liệu", message)

        self._start_background(
            lambda: self._prepare_batch_export(
                snapshots,
                persist_as_batch=True,
            ),
            prepared,
            preparation_failed,
        )

    def _export_batch_to_excel(
        self,
        _checked: bool = False,
        *,
        reuse_last_path: bool = False,
        prepared_export_rows: tuple[InvoiceExportRow, ...] | None = None,
    ) -> None:
        self._metadata_changed()
        if not self._validate_export_metadata():
            self._set_batch_export_busy(False)
            return
        snapshots = (
            []
            if prepared_export_rows is not None
            else self._batch_document_snapshots(include_unsaved=False)
        )
        if prepared_export_rows is None and (
            not snapshots or self.product_matcher is None
        ):
            self._set_batch_export_busy(False)
            QMessageBox.information(
                self, "Chưa có dữ liệu tổng hợp", "Hãy lưu ít nhất một hóa đơn trước khi xuất."
            )
            return

        default_dir = Path.cwd() / "outputs"
        default_dir.mkdir(parents=True, exist_ok=True)
        default_name = f"Bang-chot-tong-hop-{datetime.now():%Y%m%d-%H%M%S}.xlsx"
        path = self._last_export_path if reuse_last_path else ""
        if not path:
            path, _ = QFileDialog.getSaveFileName(
                self,
                "Xuất bảng chốt tổng hợp",
                str(default_dir / default_name),
                "Excel Workbook (*.xlsx)",
            )
        if not path:
            self._set_batch_export_busy(False)
            return
        output_path = next_available_export_path(Path(path))
        metadata = InvoiceExportMetadata(
            company_name=self.company_name_input.text().strip(),
            company_address=self.company_address_input.text().strip(),
            tax_id=self.tax_id_input.text().strip(),
            created_date=self.export_date_input.text().strip(),
        )

        if prepared_export_rows is not None:
            self._begin_excel_file_export(
                output_path,
                prepared_export_rows,
                metadata,
            )
            return

        self._set_batch_export_busy(True)
        self.statusBar().showMessage(
            f"Đang chuẩn bị {len(snapshots)} hóa đơn ở chế độ nền…"
        )

        def prepared(result: object) -> None:
            if not isinstance(result, BatchExportPreparation):
                preparation_failed("Kết quả chuẩn bị dữ liệu không hợp lệ.")
                return
            if result.problems:
                self._set_batch_export_busy(False)
                QMessageBox.warning(
                    self,
                    "Chưa thể xuất Excel",
                    "Hãy xử lý các ảnh sau trước khi xuất:\n\n"
                    + "\n".join(f"• {item}" for item in result.problems),
                )
                return
            self._begin_excel_file_export(
                output_path,
                result.export_rows,
                metadata,
            )

        def preparation_failed(message: str) -> None:
            self._set_batch_export_busy(False)
            QMessageBox.critical(self, "Không thể chuẩn bị dữ liệu", message)

        self._start_background(
            lambda: self._prepare_batch_export(
                snapshots,
                persist_as_batch=False,
            ),
            prepared,
            preparation_failed,
        )

    def _begin_excel_file_export(
        self,
        output_path: Path,
        export_rows: tuple[InvoiceExportRow, ...],
        metadata: InvoiceExportMetadata,
    ) -> None:
        self._set_batch_export_busy(True)
        self.statusBar().showMessage("Đang tạo file Excel theo template…")

        def succeeded(result: object) -> None:
            self._set_batch_export_busy(False)
            self._refresh_batch_status()
            output = Path(str(result))
            self._last_export_path = str(output)
            if self.session_store is not None:
                self.session_store.set_setting("last_export_path", str(output))
            QMessageBox.information(
                self,
                "Đã xuất Excel bản mới",
                f"Đã tạo file mới gồm đầy đủ {len(export_rows)} dòng từ template:\n{output}",
            )
            self.statusBar().showMessage(f"Đã xuất {output.name}", 7000)

        def failed(message: str) -> None:
            self._set_batch_export_busy(False)
            QMessageBox.critical(self, "Không thể xuất Excel", message)

        self._start_background(
            lambda: self.excel_export_service.export(
                self.template_path, output_path, export_rows, metadata
            ),
            succeeded,
            failed,
        )

    def _update_image_item_state(self, image: LabImage) -> None:
        for index in range(self.image_list.count()):
            item = self.image_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) is not image:
                continue
            base = str(item.data(int(Qt.ItemDataRole.UserRole) + 1) or image.path.name)
            prefix = "✓ " if image.added_to_batch else ("● " if image.corrected_result else "")
            item.setText(prefix + base)
            break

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
            if self.session_store is not None:
                saved = self.session_store.ensure_image(path, image.id)
                self._apply_saved_record(image, saved)
            pixmap = QPixmap()
            pixmap.loadFromData(preview)
            base_label = f"{path.name}\n{metadata.width} × {metadata.height}"
            item = QListWidgetItem(
                QIcon(pixmap),
                base_label,
            )
            item.setToolTip(str(path))
            item.setData(Qt.ItemDataRole.UserRole, image)
            item.setData(int(Qt.ItemDataRole.UserRole) + 1, base_label)
            self.image_list.addItem(item)
            self._update_image_item_state(image)
            existing.add(str(path))
            first_new_item = first_new_item or item
        if first_new_item is not None:
            self.image_list.setCurrentItem(first_new_item)
        if errors:
            QMessageBox.warning(self, "Một số ảnh không được thêm", "\n".join(errors))
        self._persist_image_order()
        self._refresh_batch_status()
        return errors

    def _persist_image_order(self) -> None:
        if self.session_store is None:
            return
        paths: list[Path] = []
        for index in range(self.image_list.count()):
            image = self.image_list.item(index).data(Qt.ItemDataRole.UserRole)
            if isinstance(image, LabImage):
                paths.append(image.path)
        self.session_store.save_order(paths)

    def _move_selected_image(self, direction: int) -> None:
        if self._ocr_running:
            return
        row = self.image_list.currentRow()
        target_row = row + direction
        if row < 0 or not 0 <= target_row < self.image_list.count():
            return
        self._persist_image_state()
        self.image_list.blockSignals(True)
        try:
            item = self.image_list.takeItem(row)
            self.image_list.insertItem(target_row, item)
            self.image_list.setCurrentItem(item)
        finally:
            self.image_list.blockSignals(False)
        self._persist_image_order()
        self.statusBar().showMessage("Đã cập nhật thứ tự ảnh", 3000)

    @staticmethod
    def _image_name_sort_key(item: QListWidgetItem) -> tuple[object, ...]:
        image = item.data(Qt.ItemDataRole.UserRole)
        name = image.path.name if isinstance(image, LabImage) else item.text()
        return tuple(
            (0, int(part)) if part.isdigit() else (1, part.casefold())
            for part in re.split(r"(\d+)", name)
        )

    def _sort_images_by_name(self) -> None:
        if self._ocr_running or self.image_list.count() < 2:
            return
        self._persist_image_state()
        selected = self.image_list.currentItem()
        items = [
            self.image_list.takeItem(0) for _ in range(self.image_list.count())
        ]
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

    def _remove_selected_image(self) -> None:
        row = self.image_list.currentRow()
        if row < 0 or self._ocr_running:
            return
        item = self.image_list.item(row)
        image = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(image, LabImage) and image.corrected_result is not None:
            answer = QMessageBox.question(
                self,
                "Bỏ ảnh khỏi phiên",
                "Bỏ ảnh này và dữ liệu OCR đã lưu khỏi phiên tổng hợp?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._preview_generation += 1
        self._editing_image = None
        self._selected_image = None
        self.image_list.blockSignals(True)
        self.image_list.takeItem(row)
        self.image_list.blockSignals(False)
        if isinstance(image, LabImage) and self.session_store is not None:
            self.session_store.remove(image.path)
        self._persist_image_order()
        if self.image_list.count():
            self.image_list.setCurrentRow(min(row, self.image_list.count() - 1))
        else:
            self.image_viewer.clear()
            self._clear_result()
            self._update_metadata_status()
        self._refresh_batch_status()

    def _image_selected(
        self,
        current: QListWidgetItem | None,
        previous: QListWidgetItem | None,
    ) -> None:
        if self._ocr_running or self._selection_guard:
            return
        previous_image = (
            previous.data(Qt.ItemDataRole.UserRole) if previous is not None else None
        )
        if isinstance(previous_image, LabImage):
            self._persist_image_state(previous_image)
        value = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
        if not isinstance(value, LabImage):
            self._selected_image = None
            self.image_viewer.clear()
            self._clear_result()
            self._syncing_metadata = True
            self.document_date_input.clear()
            self.note_input.clear()
            self._syncing_metadata = False
            self._update_metadata_status()
            return
        self._preview_generation += 1
        self._editing_image = None
        self._selected_image = value
        self.image_viewer.set_edit_mode(False)
        self._render_preview(value.recipe)
        self._restore_image_state(value)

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
        if self._selected_image is None or self._ocr_running:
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

        selected_recipe: ImageEditRecipe | None = None
        if self._editing_image is not None:
            self._exit_compare()
            self._capture_crop_points()
            selected_recipe = self._edit_recipe.normalized()

        pending: list[tuple[LabImage, ImageEditRecipe]] = []
        for index in range(self.image_list.count()):
            value = self.image_list.item(index).data(Qt.ItemDataRole.UserRole)
            if not isinstance(value, LabImage) or value.corrected_result is not None:
                continue
            recipe = (
                selected_recipe
                if value is self._selected_image and selected_recipe is not None
                else value.recipe
            )
            pending.append((value, recipe))
        if not pending:
            QMessageBox.information(
                self,
                "Tất cả ảnh đã được OCR",
                "Không còn ảnh chưa xử lý. Kết quả đã OCR và các chỉnh sửa hiện tại được giữ nguyên.",
            )
            return

        api_key = self.api_key.text()
        self._set_ocr_busy(True)
        self.result_status.setText(f"Đang OCR {len(pending)} ảnh…")
        self._set_request_status(
            f"POST OCR • Đang xử lý tuần tự {len(pending)} ảnh…",
            "processing",
        )
        self.statusBar().showMessage(f"Đang OCR {len(pending)} ảnh…")

        def work() -> object:
            outcomes: list[BatchOcrItem] = []
            for image, recipe in pending:
                try:
                    image_bytes = self.processor.render_bytes(image.path, recipe)
                    result = self.api_client.run(
                        profile,
                        image_bytes,
                        api_key=api_key,
                        filename=f"{image.path.stem}-processed.jpg",
                        mime_type="image/jpeg",
                        prompt=profile.prompt_text,
                    )
                    outcomes.append(BatchOcrItem(image=image, result=result))
                except Exception as error:
                    outcomes.append(BatchOcrItem(image=image, error=str(error)))
            return outcomes

        def succeeded(result: object) -> None:
            self._set_ocr_busy(False)
            if not isinstance(result, list) or not all(
                isinstance(item, BatchOcrItem) for item in result
            ):
                self._show_ocr_error("API trả kết quả nội bộ không hợp lệ.")
                return
            outcomes: list[BatchOcrItem] = result
            successes = [item for item in outcomes if item.result is not None]
            failures = [item for item in outcomes if item.result is None]
            for item in successes:
                assert item.result is not None
                self._store_ocr_result(item.image, item.result)
            for item in failures:
                item.image.raw_response = item.error
                self._persist_image_state(item.image, sync_from_ui=False)

            if successes:
                display_image = next(
                    (
                        item.image
                        for item in successes
                        if item.image is self._selected_image
                    ),
                    successes[0].image,
                )
                if display_image is not self._selected_image:
                    self._select_image(display_image)
                else:
                    self._restore_image_state(display_image)

            total_rows = sum(
                len(item.result.canonical.rows)
                for item in successes
                if item.result is not None
            )
            status_codes = {
                item.result.exchange.status_code
                for item in successes
                if item.result is not None
            }
            http_summary = (
                f"HTTP {next(iter(status_codes))} • "
                if len(status_codes) == 1
                else ""
            )
            summary = (
                f"{http_summary}Hoàn tất {len(successes)}/{len(outcomes)} ảnh • "
                f"{total_rows} dòng"
            )
            if failures:
                summary += f" • {len(failures)} ảnh lỗi"
            self.result_status.setText(summary)
            self._set_request_status(
                f"POST OCR hàng loạt • {summary}",
                "warning" if failures else "success",
            )
            self.statusBar().showMessage(summary, 7000)
            if failures:
                details = "\n".join(
                    f"• {item.image.path.name}: {item.error}" for item in failures
                )
                QMessageBox.warning(
                    self,
                    "Một số ảnh OCR thất bại",
                    f"Các ảnh còn lại đã được lưu kết quả.\n\n{details}",
                )

        def failed(message: str) -> None:
            self._set_ocr_busy(False)
            self._show_ocr_error(message)

        self._start_background(work, succeeded, failed)

    def _select_image(self, image: LabImage) -> None:
        for index in range(self.image_list.count()):
            item = self.image_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) is image:
                self.image_list.setCurrentItem(item)
                return

    def _store_ocr_result(self, image: LabImage, result: OcrRunResult) -> None:
        canonical = replace(result.canonical, document_date="")
        image.original_result = canonical
        image.corrected_result = canonical
        image.raw_response = result.exchange.raw_response
        image.added_to_batch = False
        self._persist_image_state(image, sync_from_ui=False)

    def _show_ocr_result(self, result: OcrRunResult) -> None:
        canonical = replace(result.canonical, document_date="")
        self._raw_ocr_result = canonical
        self._ocr_result = canonical
        self._manual_edits.clear()
        self._populate_result_table(canonical)
        self._run_product_matching()
        self.canonical_view.setPlainText(canonical.to_json())
        self.raw_view.setPlainText(result.exchange.raw_response)
        if self._selected_image is not None:
            self._store_ocr_result(self._selected_image, result)
        self._update_metadata_status()
        self.copy_json_button.setEnabled(True)
        self.reset_ocr_edits_button.setEnabled(False)
        warning_count = len(canonical.warnings)
        summary = (
            f"HTTP {result.exchange.status_code} • "
        )
        if result.exchange.provider_status:
            summary += f"{result.exchange.provider_status} • "
        summary += f"{result.exchange.elapsed_ms} ms • {len(canonical.rows)} dòng"
        if warning_count:
            summary += f" • {warning_count} cảnh báo"
        if self._match_results:
            ok_count = sum(item.status == MATCH_OK for item in self._match_results)
            review_count = len(self._match_results) - ok_count
            summary += f" • khớp {ok_count}/{len(self._match_results)}"
            if review_count:
                summary += f" • cần xem {review_count}"
        if self._audit_results:
            audit_ok = sum(item.status == AUDIT_OK for item in self._audit_results)
            summary += f" • đối soát {audit_ok}/{len(self._audit_results)} OK"
        self.result_status.setText(summary)
        self._set_request_status(
            f"POST OCR • {summary}",
            "success" if canonical.status == "success" else "warning",
        )
        self.statusBar().showMessage(
            "OCR hoàn tất" if canonical.status == "success" else "OCR cần kiểm tra",
            5000,
        )
        self.result_tabs.setCurrentIndex(0 if canonical.rows else 3)

    def _populate_result_table(self, result: OcrTableResult) -> None:
        self._populating_result_table = True
        self.result_table.blockSignals(True)
        try:
            self.result_table.setRowCount(len(result.rows))
            for row_index, row in enumerate(result.rows):
                for column_index, (key, _label) in enumerate(OCR_TABLE_FIELDS):
                    value = getattr(row, key)
                    item = QTableWidgetItem(str(value))
                    tooltip: list[str] = []
                    if row.confidence is not None:
                        tooltip.append(f"Độ tin cậy dòng: {row.confidence:.0%}")
                    if (row_index, key) in self._manual_edits:
                        item.setBackground(QBrush(QColor("#dceeff")))
                        tooltip.append("Ô này đã được sửa thủ công; Phase 2 và 3 đã tính lại.")
                    if tooltip:
                        item.setToolTip("\n".join(tooltip))
                    if key != "description":
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.result_table.setItem(row_index, column_index, item)
            self.result_table.resizeRowsToContents()
        finally:
            self.result_table.blockSignals(False)
            self._populating_result_table = False
        self.delete_ocr_rows_button.setEnabled(bool(result.rows))

    def _delete_selected_ocr_rows(self) -> None:
        if self._ocr_result is None or self.result_table.rowCount() == 0:
            return
        selected_rows = sorted(
            {index.row() for index in self.result_table.selectionModel().selectedRows()},
            reverse=True,
        )
        if not selected_rows:
            current_row = self.result_table.currentRow()
            if current_row >= 0:
                selected_rows = [current_row]
        if not selected_rows:
            QMessageBox.information(
                self, "Chưa chọn dòng", "Hãy chọn ít nhất một dòng OCR cần xóa."
            )
            return

        self.result_table.blockSignals(True)
        try:
            for row_index in selected_rows:
                self.result_table.removeRow(row_index)
            for row_index in range(self.result_table.rowCount()):
                item = self.result_table.item(row_index, 0)
                if item is None:
                    item = QTableWidgetItem()
                    self.result_table.setItem(row_index, 0, item)
                item.setText(str(row_index + 1))
        finally:
            self.result_table.blockSignals(False)

        corrected = self._read_corrected_ocr_result()
        self._ocr_result = corrected
        self._refresh_manual_edit_markers()
        self._populate_result_table(corrected)
        self.canonical_view.setPlainText(corrected.to_json())
        self._run_product_matching()
        if self._selected_image is not None:
            self._selected_image.corrected_result = corrected
            self._selected_image.added_to_batch = False
            self._persist_image_state(self._selected_image)
        self._update_metadata_status()
        self.reset_ocr_edits_button.setEnabled(True)
        self.result_status.setText(
            f"Đã xóa {len(selected_rows)} dòng • còn {len(corrected.rows)} dòng • đã đánh lại STT"
        )

    def _ocr_cell_changed(self, _item: QTableWidgetItem) -> None:
        if self._populating_result_table or self._ocr_result is None:
            return
        corrected = self._read_corrected_ocr_result()
        self._ocr_result = corrected
        self._refresh_manual_edit_markers()
        self._populate_result_table(corrected)
        self.canonical_view.setPlainText(corrected.to_json())
        self._run_product_matching()
        if self._selected_image is not None:
            self._selected_image.corrected_result = corrected
            self._selected_image.added_to_batch = False
            self._persist_image_state(self._selected_image)
            self._update_metadata_status()
        self.reset_ocr_edits_button.setEnabled(self._has_ocr_edits())
        self.result_status.setText(
            f"Đã sửa OCR thủ công • {len(self._manual_edits)} ô • "
            "đã khớp và đối soát lại"
        )
        self.statusBar().showMessage(
            "Đã cập nhật OCR; Phase 2 và Phase 3 được chạy lại tự động", 5000
        )

    def _read_corrected_ocr_result(self) -> OcrTableResult:
        assert self._ocr_result is not None
        rows: list[OcrTableRow] = []
        for row_index in range(self.result_table.rowCount()):
            values = {
                key: (
                    self.result_table.item(row_index, column_index).text().strip()
                    if self.result_table.item(row_index, column_index) is not None
                    else ""
                )
                for column_index, (key, _label) in enumerate(OCR_TABLE_FIELDS)
            }
            try:
                line_number = int(values.pop("line_number"))
            except (TypeError, ValueError):
                line_number = row_index + 1
            confidence = (
                self._ocr_result.rows[row_index].confidence
                if row_index < len(self._ocr_result.rows)
                else None
            )
            rows.append(
                OcrTableRow(
                    line_number=line_number,
                    confidence=confidence,
                    **values,
                )
            )
        return OcrTableResult(
            status=self._ocr_result.status,
            rows=tuple(rows),
            warnings=self._ocr_result.warnings,
            document_date="",
            raw_text=self._ocr_result.raw_text,
            schema_version=self._ocr_result.schema_version,
        )

    def _refresh_manual_edit_markers(self) -> None:
        self._manual_edits.clear()
        if self._raw_ocr_result is None or self._ocr_result is None:
            return
        for row_index, row in enumerate(self._ocr_result.rows):
            if row_index >= len(self._raw_ocr_result.rows):
                continue
            original = self._raw_ocr_result.rows[row_index]
            for key, _label in OCR_TABLE_FIELDS:
                if str(getattr(row, key)) != str(getattr(original, key)):
                    self._manual_edits.add((row_index, key))

    def _has_ocr_edits(self) -> bool:
        if self._raw_ocr_result is None or self._ocr_result is None:
            return False
        return bool(self._manual_edits) or len(self._raw_ocr_result.rows) != len(
            self._ocr_result.rows
        )

    def _reset_ocr_edits(self) -> None:
        if self._raw_ocr_result is None:
            return
        self._ocr_result = self._raw_ocr_result
        self._manual_edits.clear()
        self._populate_result_table(self._ocr_result)
        self.canonical_view.setPlainText(self._ocr_result.to_json())
        self._run_product_matching()
        if self._selected_image is not None:
            self._selected_image.corrected_result = self._ocr_result
            self._selected_image.added_to_batch = False
            self._persist_image_state(self._selected_image)
            self._update_metadata_status()
        self.reset_ocr_edits_button.setEnabled(False)
        self.result_status.setText("Đã hoàn tác các chỉnh sửa OCR")
        self.statusBar().showMessage("Đã khôi phục kết quả OCR ban đầu", 4000)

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
        self.result_tabs.setCurrentIndex(4)
        self.statusBar().showMessage(f"OCR thất bại: {message}", 8000)

    def _clear_result(self) -> None:
        self._raw_ocr_result = None
        self._ocr_result = None
        self._match_results = []
        self._audit_results = []
        self._manual_edits.clear()
        self.result_table.blockSignals(True)
        self.result_table.setRowCount(0)
        self.result_table.blockSignals(False)
        self.match_table.setRowCount(0)
        self.audit_table.setRowCount(0)
        self.audit_summary.setText("Chưa có dữ liệu đối soát")
        self.canonical_view.clear()
        self.raw_view.clear()
        self.result_status.setText("Chưa chạy OCR")
        self.copy_json_button.setEnabled(False)
        self.copy_audit_json_button.setEnabled(False)
        self.reset_ocr_edits_button.setEnabled(False)
        self.delete_ocr_rows_button.setEnabled(False)
        self._refresh_catalog_status()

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
        self.move_image_up_button.setEnabled(not locked)
        self.move_image_down_button.setEnabled(not locked)
        self.sort_images_button.setEnabled(not locked)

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
        self.move_image_up_button.setEnabled(not busy and self._editing_image is None)
        self.move_image_down_button.setEnabled(not busy and self._editing_image is None)
        self.sort_images_button.setEnabled(not busy and self._editing_image is None)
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
