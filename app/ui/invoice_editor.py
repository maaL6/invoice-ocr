from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.domain.invoice import Invoice


class InvoiceEditor(QFrame):
    """Khối thông tin chung gọn, dùng cho một mẫu hóa đơn cố định."""

    changed = Signal()

    STATUS_VALUES = {
        "draft": "Chưa nhập",
        "in_progress": "Đang nhập",
        "completed": "Đã hoàn tất",
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("invoiceInfoPanel")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self._loading = False
        self._invoice: Invoice | None = None
        self._collapsed = False

        self.toggle_button = QToolButton()
        self.toggle_button.setObjectName("sectionToggle")
        self.toggle_button.setText("Thông tin chung")
        self.toggle_button.setArrowType(Qt.ArrowType.DownArrow)
        self.toggle_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle_button.clicked.connect(self.toggle_collapsed)

        hint = QLabel("Một mẫu hóa đơn cố định • Ctrl+S để lưu")
        hint.setObjectName("mutedText")

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(self.toggle_button)
        header.addStretch(1)
        header.addWidget(hint)

        self.document_number = QLineEdit()
        self.document_number.setPlaceholderText("Ví dụ: HD-00125")
        self.document_date = QDateEdit()
        self.document_date.setCalendarPopup(True)
        self.document_date.setDisplayFormat("dd/MM/yyyy")
        self.document_date.setDate(QDate.currentDate())
        self.seller = QLineEdit()
        self.receiver = QLineEdit()
        self.address = QLineEdit()
        self.tax_code = QLineEdit()
        self.creator = QLineEdit()
        self.status = QComboBox()
        for value, label in self.STATUS_VALUES.items():
            self.status.addItem(label, value)
        self.notes = QLineEdit()
        self.notes.setPlaceholderText("Ghi chú thêm về hóa đơn...")

        self.content = QWidget()
        self.content.setObjectName("invoiceInfoContent")
        form = QGridLayout(self.content)
        form.setContentsMargins(0, 8, 0, 0)
        form.setHorizontalSpacing(8)
        form.setVerticalSpacing(4)
        for column in range(5):
            form.setColumnStretch(column, 1)

        self._add_field(form, 0, 0, "Số hóa đơn", self.document_number, 2)
        self._add_field(form, 0, 2, "Ngày hóa đơn", self.document_date)
        self._add_field(form, 0, 3, "Mã số thuế", self.tax_code)
        self._add_field(form, 0, 4, "Trạng thái", self.status)
        self._add_field(form, 1, 0, "Đơn vị bán", self.seller, 2)
        self._add_field(form, 1, 2, "Đơn vị nhận", self.receiver, 2)
        self._add_field(form, 1, 4, "Người lập", self.creator)
        self._add_field(form, 2, 0, "Địa chỉ", self.address, 3)
        self._add_field(form, 2, 3, "Ghi chú", self.notes, 2)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 12)
        layout.setSpacing(0)
        layout.addLayout(header)
        layout.addWidget(self.content)

        for widget in (
            self.document_number,
            self.document_date,
            self.seller,
            self.receiver,
            self.address,
            self.tax_code,
            self.creator,
            self.status,
            self.notes,
        ):
            if isinstance(widget, QLineEdit):
                widget.textChanged.connect(self._emit_changed)
            elif isinstance(widget, QComboBox):
                widget.currentTextChanged.connect(self._emit_changed)
            elif isinstance(widget, QDateEdit):
                widget.dateChanged.connect(self._emit_changed)
            else:
                widget.textChanged.connect(self._emit_changed)

        self.setEnabled(False)

    @staticmethod
    def _field_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("fieldLabel")
        return label

    def _add_field(
        self,
        layout: QGridLayout,
        row: int,
        column: int,
        label: str,
        widget: QWidget,
        column_span: int = 1,
    ) -> None:
        grid_row = row * 2
        layout.addWidget(self._field_label(label), grid_row, column, 1, column_span)
        layout.addWidget(widget, grid_row + 1, column, 1, column_span)

    def toggle_collapsed(self) -> None:
        self.set_collapsed(not self._collapsed)

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = collapsed
        self.content.setVisible(not collapsed)
        self.toggle_button.setArrowType(
            Qt.ArrowType.RightArrow if collapsed else Qt.ArrowType.DownArrow
        )
        self.updateGeometry()

    def is_collapsed(self) -> bool:
        return self._collapsed

    def set_invoice(self, invoice: Invoice | None) -> None:
        self._loading = True
        self._invoice = invoice
        self.setEnabled(invoice is not None)
        if invoice is None:
            self.document_number.clear()
            self.document_date.setDate(QDate.currentDate())
            self.seller.clear()
            self.receiver.clear()
            self.address.clear()
            self.tax_code.clear()
            self.creator.clear()
            self.status.setCurrentIndex(0)
            self.notes.clear()
        else:
            self.document_number.setText(invoice.document_number)
            date = QDate.fromString(invoice.document_date, "yyyy-MM-dd")
            self.document_date.setDate(date if date.isValid() else QDate.currentDate())
            self.seller.setText(invoice.seller)
            self.receiver.setText(invoice.receiver)
            self.address.setText(invoice.address)
            self.tax_code.setText(invoice.tax_code)
            self.creator.setText(invoice.creator)
            status_index = self.status.findData(invoice.status)
            self.status.setCurrentIndex(max(0, status_index))
            self.notes.setText(invoice.notes)
        self._loading = False

    def invoice_value(self) -> Invoice:
        if self._invoice is None:
            raise RuntimeError("Chưa có hồ sơ đang mở")
        return replace(
            self._invoice,
            document_number=self.document_number.text().strip(),
            document_date=self.document_date.date().toString("yyyy-MM-dd"),
            seller=self.seller.text().strip(),
            receiver=self.receiver.text().strip(),
            address=self.address.text().strip(),
            tax_code=self.tax_code.text().strip(),
            creator=self.creator.text().strip(),
            status=str(self.status.currentData()),
            notes=self.notes.text().strip(),
        )

    def focus_primary_field(self) -> None:
        self.document_number.setFocus()

    def _emit_changed(self, *_args: object) -> None:
        if not self._loading:
            self.changed.emit()
