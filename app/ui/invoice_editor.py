from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtWidgets import (
    QDateEdit,
    QFrame,
    QGridLayout,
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

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("invoiceInfoPanel")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self._loading = False
        self._invoice: Invoice | None = None
        self._collapsed = False

        self.toggle_button = QToolButton()
        self.toggle_button.setObjectName("sectionToggle")
        self.toggle_button.setText("")
        self.toggle_button.setArrowType(Qt.ArrowType.DownArrow)
        self.toggle_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle_button.clicked.connect(self.toggle_collapsed)

        self.document_number = QLineEdit()
        self.document_number.setPlaceholderText("Ví dụ: Hồ sơ xuất kho Quý 2")
        self.document_date = QDateEdit()
        self.document_date.setCalendarPopup(True)
        self.document_date.setDisplayFormat("dd/MM/yyyy")
        self.document_date.setDate(QDate.currentDate())
        self.seller = QLineEdit()
        self.seller.setPlaceholderText("Tên doanh nghiệp")
        self.address = QLineEdit()
        self.address.setPlaceholderText("Địa chỉ")
        self.tax_code = QLineEdit()
        self.tax_code.setPlaceholderText("Mã số thuế")

        self.content = QWidget()
        self.content.setObjectName("invoiceInfoContent")
        form = QGridLayout(self.content)
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(8)
        form.setVerticalSpacing(4)
        for column in range(6):
            form.setColumnStretch(column, 1)

        self._add_field(form, 0, 0, "Tên hồ sơ", self.document_number, 3)
        self._add_field(form, 0, 3, "Ngày hóa đơn", self.document_date)
        self._add_field(form, 0, 4, "Mã số thuế", self.tax_code, 2)
        self._add_field(form, 1, 0, "Tên đơn vị", self.seller, 3)
        self._add_field(form, 1, 3, "Địa chỉ", self.address, 3)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 12)
        layout.setSpacing(0)
        layout.addWidget(self.content)

        for widget in (
            self.document_number,
            self.document_date,
            self.seller,
            self.address,
            self.tax_code,
        ):
            if isinstance(widget, QLineEdit):
                widget.textChanged.connect(self._emit_changed)
            elif isinstance(widget, QDateEdit):
                widget.dateChanged.connect(self._emit_changed)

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
            self.address.clear()
            self.tax_code.clear()
        else:
            self.document_number.setText(invoice.document_number)
            date = QDate.fromString(invoice.document_date, "yyyy-MM-dd")
            self.document_date.setDate(date if date.isValid() else QDate.currentDate())
            self.seller.setText(invoice.seller)
            self.address.setText(invoice.address)
            self.tax_code.setText(invoice.tax_code)
        self._loading = False

    def invoice_value(self) -> Invoice:
        if self._invoice is None:
            raise RuntimeError("Chưa có hồ sơ đang mở")
        return replace(
            self._invoice,
            document_number=self.document_number.text().strip(),
            document_date=self.document_date.date().toString("yyyy-MM-dd"),
            seller=self.seller.text().strip(),
            address=self.address.text().strip(),
            tax_code=self.tax_code.text().strip(),
            creator="",
            status="draft",
            notes="",
        )

    def set_document_number(self, value: str) -> None:
        """Đồng bộ tên hồ sơ mà không làm mất các trường đang nhập dở."""
        self._loading = True
        try:
            if self._invoice is not None:
                self._invoice = replace(self._invoice, document_number=value)
            self.document_number.setText(value)
        finally:
            self._loading = False

    def set_use_image_dates(self, enabled: bool) -> None:
        """Keep the profile-level export option when the sidebar toggle changes."""
        if self._invoice is not None:
            self._invoice = replace(self._invoice, use_image_dates=int(enabled))

    def set_use_image_notes(self, enabled: bool) -> None:
        """Keep the profile-level note export option when its toggle changes."""
        if self._invoice is not None:
            self._invoice = replace(self._invoice, use_image_notes=int(enabled))

    def get_metadata(self) -> dict[str, str]:
        return {
            "company_name": self.seller.text().strip(),
            "address": self.address.text().strip(),
            "tax_code": self.tax_code.text().strip(),
            "created_date": self.document_date.date().toString("yyyy-MM-dd"),
        }

    def focus_primary_field(self) -> None:
        self.document_number.setFocus()

    def _emit_changed(self, *_args: object) -> None:
        if not self._loading:
            self.changed.emit()
