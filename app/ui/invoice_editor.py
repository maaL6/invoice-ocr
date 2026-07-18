from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import QDate, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QFormLayout,
    QFrame,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.domain.invoice import Invoice


class InvoiceEditor(QFrame):
    changed = Signal()

    STATUS_VALUES = {
        "draft": "Chưa nhập",
        "in_progress": "Đang nhập",
        "completed": "Đã hoàn tất",
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel")
        self._loading = False
        self._invoice: Invoice | None = None

        title = QLabel("Thông tin chứng từ")
        title.setObjectName("panelTitle")
        hint = QLabel("Nhập thông tin cơ bản và nhấn Ctrl+S để lưu")
        hint.setObjectName("mutedText")

        self.document_type = QComboBox()
        self.document_type.setEditable(True)
        self.document_type.addItems(["Hóa đơn", "Phiếu giao hàng", "Phiếu nhập kho", "Khác"])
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
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText("Ghi chú thêm về hồ sơ...")
        self.notes.setMinimumHeight(90)

        form_widget = QWidget()
        form = QFormLayout(form_widget)
        form.setContentsMargins(0, 4, 8, 8)
        form.setSpacing(12)
        form.setLabelAlignment(form.labelAlignment())
        form.addRow("Loại chứng từ", self.document_type)
        form.addRow("Số chứng từ", self.document_number)
        form.addRow("Ngày chứng từ", self.document_date)
        form.addRow("Đơn vị bán/giao", self.seller)
        form.addRow("Đơn vị nhận", self.receiver)
        form.addRow("Địa chỉ", self.address)
        form.addRow("Mã số thuế", self.tax_code)
        form.addRow("Người lập", self.creator)
        form.addRow("Trạng thái", self.status)
        form.addRow("Ghi chú", self.notes)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(form_widget)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 10, 12)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addSpacing(8)
        layout.addWidget(scroll, 1)

        for widget in (
            self.document_type,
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

    def set_invoice(self, invoice: Invoice | None) -> None:
        self._loading = True
        self._invoice = invoice
        self.setEnabled(invoice is not None)
        if invoice is not None:
            self.document_type.setCurrentText(invoice.document_type)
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
            self.notes.setPlainText(invoice.notes)
        self._loading = False

    def invoice_value(self) -> Invoice:
        if self._invoice is None:
            raise RuntimeError("Chưa có hồ sơ đang mở")
        return replace(
            self._invoice,
            document_type=self.document_type.currentText().strip(),
            document_number=self.document_number.text().strip(),
            document_date=self.document_date.date().toString("yyyy-MM-dd"),
            seller=self.seller.text().strip(),
            receiver=self.receiver.text().strip(),
            address=self.address.text().strip(),
            tax_code=self.tax_code.text().strip(),
            creator=self.creator.text().strip(),
            status=str(self.status.currentData()),
            notes=self.notes.toPlainText().strip(),
        )

    def focus_primary_field(self) -> None:
        self.document_number.setFocus()

    def _emit_changed(self, *_args: object) -> None:
        if not self._loading:
            self.changed.emit()
