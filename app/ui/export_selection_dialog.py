from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.domain.invoice import Invoice
from app.ui.screen_fit import fit_to_screen


class ExportSelectionDialog(QDialog):
    """Chọn một hoặc nhiều hồ sơ để xuất, không chạy lại OCR."""

    def __init__(
        self,
        invoices: list[Invoice],
        *,
        current_invoice_id: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Chọn hồ sơ xuất Excel")
        fit_to_screen(self, 520, 430)

        hint = QLabel(
            "Chọn các hồ sơ cần xuất. Mỗi hồ sơ tạo một file Excel mới; "
            "dữ liệu bảng đã lưu được dùng nguyên trạng và không chạy OCR."
        )
        hint.setWordWrap(True)
        hint.setObjectName("mutedText")

        self.list_widget = QListWidget()
        for invoice in invoices:
            label = invoice.document_number.strip() or "Hồ sơ chưa đặt tên"
            detail = invoice.seller.strip() or "Chưa có tên đơn vị"
            item = QListWidgetItem(f"{label}\n{detail}")
            item.setData(Qt.ItemDataRole.UserRole, invoice.id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked
                if invoice.id == current_invoice_id
                else Qt.CheckState.Unchecked
            )
            self.list_widget.addItem(item)

        select_all = QPushButton("Chọn tất cả")
        select_all.clicked.connect(lambda: self._set_all(Qt.CheckState.Checked))
        clear_all = QPushButton("Bỏ chọn")
        clear_all.clicked.connect(lambda: self._set_all(Qt.CheckState.Unchecked))
        quick_actions = QHBoxLayout()
        quick_actions.addWidget(select_all)
        quick_actions.addWidget(clear_all)
        quick_actions.addStretch(1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Xuất Excel")
        buttons.accepted.connect(self._accept_if_selected)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(hint)
        layout.addLayout(quick_actions)
        layout.addWidget(self.list_widget, 1)
        layout.addWidget(buttons)

    def _set_all(self, state: Qt.CheckState) -> None:
        for row in range(self.list_widget.count()):
            self.list_widget.item(row).setCheckState(state)

    def selected_invoice_ids(self) -> list[str]:
        return [
            str(item.data(Qt.ItemDataRole.UserRole))
            for row in range(self.list_widget.count())
            if (item := self.list_widget.item(row)).checkState()
            == Qt.CheckState.Checked
        ]

    def _accept_if_selected(self) -> None:
        if self.selected_invoice_ids():
            self.accept()

