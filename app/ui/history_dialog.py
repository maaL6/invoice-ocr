from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, QSortFilterProxyModel, QRegularExpression
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from app.database.repositories import InvoiceRepository
from app.ui.screen_fit import fit_to_screen


class HistoryDialog(QDialog):
    def __init__(self, repository: InvoiceRepository, parent=None):
        super().__init__(parent)
        self.repository = repository
        self._selected_id: str | None = None
        self._build_ui()
        self._populate()
        self.setWindowTitle("Lịch sử hồ sơ")
        fit_to_screen(self, 800, 500)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        search_layout = QHBoxLayout()
        search_label = QLabel("Tìm kiếm:")
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Nhập số hóa đơn, tên công ty…")
        self.search_input.textChanged.connect(self._filter)
        search_layout.addWidget(search_label)
        search_layout.addWidget(self.search_input, 1)
        layout.addLayout(search_layout)

        self.table = QTableWidget(0, 4)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self.table.setHorizontalHeaderLabels(
            ["Số hóa đơn", "Công ty", "Ngày tạo", "Số ảnh"]
        )
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.doubleClicked.connect(self._accept)
        layout.addWidget(self.table, 1)

        button_layout = QHBoxLayout()
        self.reopen_button = QPushButton(
            self.style().standardIcon(QStyle.StandardPixmap.SP_DialogOpenButton),
            "Mở lại",
        )
        self.reopen_button.clicked.connect(self._accept)
        self.reopen_button.setEnabled(False)
        cancel_button = QPushButton("Hủy")
        cancel_button.clicked.connect(self.reject)
        button_layout.addStretch()
        button_layout.addWidget(self.reopen_button)
        button_layout.addWidget(cancel_button)
        layout.addLayout(button_layout)

    def _populate(self) -> None:
        self.table.setRowCount(0)
        invoices = self.repository.list_all()
        if not invoices:
            self.table.insertRow(0)
            no_data = QTableWidgetItem("Chưa có hồ sơ nào")
            no_data.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(0, 0, no_data)
            self.table.setSpan(0, 0, 1, self.table.columnCount())
            return
        for invoice in invoices:
            row = self.table.rowCount()
            self.table.insertRow(row)
            doc_num = invoice.document_number or ""
            company = invoice.seller or ""
            created = (
                invoice.created_at.split("T")[0]
                if invoice.created_at
                else ""
            )
            images = self.repository.list_images(invoice.id)
            image_count = str(len(images))
            self.table.setItem(row, 0, QTableWidgetItem(doc_num))
            self.table.setItem(row, 1, QTableWidgetItem(company))
            self.table.setItem(row, 2, QTableWidgetItem(created))
            self.table.setItem(row, 3, QTableWidgetItem(image_count))
            item = self.table.item(row, 0)
            if item:
                item.setData(Qt.ItemDataRole.UserRole, invoice.id)

    def _filter(self) -> None:
        text = self.search_input.text().strip().lower()
        for row in range(self.table.rowCount()):
            visible = not text or any(
                (self.table.item(row, col).text() or "").lower().find(text) >= 0
                for col in range(self.table.columnCount())
            )
            self.table.setRowHidden(row, not visible)

    def _on_selection_changed(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        self.reopen_button.setEnabled(len(rows) > 0)

    def _accept(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        item = self.table.item(rows[0].row(), 0)
        if item is None:
            return
        self._selected_id = item.data(Qt.ItemDataRole.UserRole)
        self.accept()

    def selected_invoice_id(self) -> str | None:
        return self._selected_id
