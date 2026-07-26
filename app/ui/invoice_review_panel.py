from __future__ import annotations

from typing import Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.domain.invoice import InvoiceItem
from app.services.invoice_business_engine import (
    AUDIT_OK,
    AUDIT_UNKNOWN,
    AUDIT_WARNING_DATA,
    AUDIT_WARNING_MATCH,
    AUDIT_WARNING_MATH,
    AUDIT_WARNING_PRICE,
    InvoiceAuditResult,
    format_decimal,
    format_money,
)
from app.services.product_matcher import (
    MATCH_OK,
    MATCH_UNKNOWN,
    MATCH_WARNING,
    ProductMatchResult,
)


# Nhãn/màu trạng thái sao chép từ chế độ lô (app/ocr_lab/main_window.py);
# GĐ4 sẽ hợp nhất hai bản về một module dùng chung.
MATCH_STATUS_LABELS = {
    MATCH_OK: "OK",
    MATCH_WARNING: "CẢNH BÁO",
    MATCH_UNKNOWN: "CHƯA KHỚP",
}
MATCH_STATUS_COLORS = {
    MATCH_OK: "#dff3e6",
    MATCH_WARNING: "#fff1cc",
    MATCH_UNKNOWN: "#fde2e2",
}
AUDIT_STATUS_LABELS = {
    AUDIT_OK: "OK",
    AUDIT_WARNING_MATCH: "KIỂM TRA KHỚP",
    AUDIT_WARNING_PRICE: "LỆCH GIÁ",
    AUDIT_WARNING_MATH: "LỆCH PHÉP TÍNH",
    AUDIT_WARNING_DATA: "THIẾU DỮ LIỆU",
    AUDIT_UNKNOWN: "CHƯA KHỚP",
}
AUDIT_STATUS_COLORS = {
    AUDIT_OK: "#dff3e6",
    AUDIT_WARNING_MATCH: "#fff1cc",
    AUDIT_WARNING_PRICE: "#fff1cc",
    AUDIT_WARNING_MATH: "#ffe0a6",
    AUDIT_WARNING_DATA: "#fff1cc",
    AUDIT_UNKNOWN: "#fde2e2",
}
PRICE_SOURCE_LABELS = {
    "VARIANT_CATALOG": "Giá biến thể",
    "MASTER_CATALOG": "Bảng giá",
    "INVOICE_FALLBACK": "Giá OCR (dự phòng)",
    "INVOICE_VLM": "Giá OCR",
}

MATCH_TABLE_HEADERS = (
    "OCR đọc được",
    "Mã chuẩn",
    "Tên sản phẩm chuẩn",
    "Quy cách",
    "ĐVT",
    "Giá gợi ý",
    "Điểm",
    "Trạng thái",
    "Kiểu khớp",
)
AUDIT_TABLE_HEADERS = (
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
)


class InvoiceReviewPanel(QWidget):
    """Hai trang kiểm tra chất lượng cho luồng hồ sơ: khớp sản phẩm và đối soát.

    Panel giữ hai trang widget độc lập (``match_page``/``audit_page``) để
    MainWindow gắn thành hai tab riêng; mọi dữ liệu và signal vẫn đi qua một
    đối tượng duy nhất. Signal phát chỉ số dòng trong bảng KHỚP (0-based);
    MainWindow chịu trách nhiệm ánh xạ về dòng của bảng nhập liệu.
    """

    confirm_requested = Signal(int)
    choose_requested = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._items: list[InvoiceItem] = []
        self._match_results: list[ProductMatchResult] = []
        self._audit_results: list[InvoiceAuditResult] = []
        self.match_page = self._build_match_page()
        self.audit_page = self._build_audit_page()
        # Panel chỉ điều phối dữ liệu/signal; hai trang được reparent vào
        # QTabWidget của MainWindow nên bản thân panel không được hiển thị.
        self.hide()

    # ------------------------------------------------------------------ UI --
    def _build_match_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("productMatchPage")

        self.match_summary = QLabel("Chưa có dữ liệu khớp sản phẩm")
        self.match_summary.setObjectName("mutedText")
        self.confirm_match_button = QPushButton("Xác nhận gợi ý")
        self.confirm_match_button.clicked.connect(self._emit_confirm_requested)
        self.choose_match_button = QPushButton("Chọn sản phẩm khác…")
        self.choose_match_button.setObjectName("subtleButton")
        self.choose_match_button.clicked.connect(self._emit_choose_requested)

        actions = QHBoxLayout()
        actions.addWidget(self.match_summary, 1)
        actions.addWidget(self.confirm_match_button)
        actions.addWidget(self.choose_match_button)

        self.match_table = QTableWidget(0, len(MATCH_TABLE_HEADERS))
        self.match_table.setObjectName("productMatchTable")
        self.match_table.setHorizontalHeaderLabels(list(MATCH_TABLE_HEADERS))
        self.match_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.match_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.match_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.match_table.setAlternatingRowColors(True)
        self.match_table.verticalHeader().setVisible(False)
        self.match_table.cellDoubleClicked.connect(
            lambda row, _column: self.choose_requested.emit(row)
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

        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addLayout(actions)
        layout.addWidget(hint)
        layout.addWidget(self.match_table, 1)
        return page

    def _build_audit_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("invoiceAuditPage")

        self.audit_summary = QLabel("Chưa có dữ liệu đối soát")
        self.audit_summary.setObjectName("mutedText")

        header_row = QHBoxLayout()
        header_row.addWidget(self.audit_summary)
        header_row.addStretch(1)

        self.audit_table = QTableWidget(0, len(AUDIT_TABLE_HEADERS))
        self.audit_table.setObjectName("invoiceAuditTable")
        self.audit_table.setHorizontalHeaderLabels(list(AUDIT_TABLE_HEADERS))
        self.audit_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.audit_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.audit_table.setAlternatingRowColors(True)
        self.audit_table.verticalHeader().setVisible(False)
        audit_header = self.audit_table.horizontalHeader()
        audit_header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        audit_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        audit_header.setSectionResizeMode(
            len(AUDIT_TABLE_HEADERS) - 1, QHeaderView.ResizeMode.Stretch
        )

        hint = QLabel(
            "Giá áp dụng ưu tiên biến thể/danh mục; sản phẩm chưa có mới dùng giá OCR. "
            "Engine kiểm tra đồng thời giá hóa đơn và phép tính Số lượng × Đơn giá."
        )
        hint.setObjectName("mutedText")
        hint.setWordWrap(True)

        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addLayout(header_row)
        layout.addWidget(hint)
        layout.addWidget(self.audit_table, 1)
        return page

    # ----------------------------------------------------------------- API --
    def show_results(
        self,
        items: Sequence[InvoiceItem],
        match_results: Sequence[ProductMatchResult],
        audit_results: Sequence[InvoiceAuditResult],
    ) -> None:
        """Đổ kết quả khớp + đối soát; các sequence cùng thứ tự dòng."""
        self._items = list(items)
        self._match_results = list(match_results)
        self._audit_results = list(audit_results)
        self._populate_match_table()
        self._populate_audit_table()

    def clear(self) -> None:
        self._items = []
        self._match_results = []
        self._audit_results = []
        self.match_table.setRowCount(0)
        self.audit_table.setRowCount(0)
        self.match_summary.setText("Chưa có dữ liệu khớp sản phẩm")
        self.audit_summary.setText("Chưa có dữ liệu đối soát")

    def warning_counts(self) -> tuple[int, int]:
        """(số dòng khớp cần kiểm tra, số dòng đối soát cần kiểm tra)."""
        match_warnings = sum(
            1 for match in self._match_results if match.status != MATCH_OK
        )
        audit_warnings = sum(
            1 for audit in self._audit_results if audit.status != AUDIT_OK
        )
        return match_warnings, audit_warnings

    def selected_match_row(self) -> int:
        row = self.match_table.currentRow()
        return row if 0 <= row < len(self._match_results) else -1

    # ------------------------------------------------------------ internal --
    def _emit_confirm_requested(self) -> None:
        row = self.selected_match_row()
        if row >= 0:
            self.confirm_requested.emit(row)

    def _emit_choose_requested(self) -> None:
        row = self.selected_match_row()
        if row >= 0:
            self.choose_requested.emit(row)

    def _line_label(self, row_index: int) -> str:
        if 0 <= row_index < len(self._items):
            return f"Dòng bảng nhập liệu: {self._items[row_index].line_number}"
        return ""

    def _populate_match_table(self) -> None:
        self.match_table.setRowCount(len(self._match_results))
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
                MATCH_STATUS_LABELS.get(match.status, match.status),
                match.match_type,
            )
            background = QBrush(
                QColor(MATCH_STATUS_COLORS.get(match.status, "#ffffff"))
            )
            alternatives = "\n".join(
                f"{item.score:.2f}% • {item.product.code} • {item.product.name}"
                + (
                    f" • {item.product.specification}"
                    if item.product.specification
                    else ""
                )
                for item in match.alternatives[:5]
            )
            tooltip_parts = [self._line_label(row_index)]
            if alternatives:
                tooltip_parts.append(f"Các gợi ý tốt nhất:\n{alternatives}")
            tooltip = "\n".join(part for part in tooltip_parts if part)
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setBackground(background)
                if tooltip:
                    item.setToolTip(tooltip)
                if column in (1, 4, 5, 6, 7, 8):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.match_table.setItem(row_index, column, item)
        if self._match_results and self.match_table.currentRow() < 0:
            self.match_table.selectRow(0)
        self.match_table.resizeRowsToContents()
        total = len(self._match_results)
        warnings = sum(1 for match in self._match_results if match.status != MATCH_OK)
        self.match_summary.setText(
            f"{total} dòng • {total - warnings} tự khớp • {warnings} cần kiểm tra"
            if total
            else "Chưa có dữ liệu khớp sản phẩm"
        )

    def _populate_audit_table(self) -> None:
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
                PRICE_SOURCE_LABELS.get(audit.price_source, audit.price_source),
                AUDIT_STATUS_LABELS.get(audit.status, audit.status),
                audit.warning_msg,
            )
            background = QBrush(
                QColor(AUDIT_STATUS_COLORS.get(audit.status, "#ffffff"))
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setBackground(background)
                if audit.warning_msg:
                    item.setToolTip(audit.warning_msg)
                if column in (1, 2, 3, 4, 5, 6, 7, 8):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.audit_table.setItem(row_index, column, item)
        self.audit_table.resizeRowsToContents()
        total = len(self._audit_results)
        ok_count = sum(1 for audit in self._audit_results if audit.status == AUDIT_OK)
        self.audit_summary.setText(
            f"{total} dòng • {ok_count} OK • {total - ok_count} cần kiểm tra"
            if total
            else "Chưa có dữ liệu đối soát"
        )
