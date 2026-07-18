from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHeaderView,
    QLabel,
    QStyledItemDelegate,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from app.domain.invoice import InvoiceItem


@dataclass(frozen=True, slots=True)
class InvoiceColumn:
    key: str
    title: str
    width: int
    alignment: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft


# Các key này là giao diện chung giữa SQLite, bảng nhập liệu và OCR trong tương lai.
INVOICE_COLUMNS: tuple[InvoiceColumn, ...] = (
    InvoiceColumn("line_number", "Số\nTT", 42, Qt.AlignmentFlag.AlignCenter),
    InvoiceColumn("description", "Tên, nhãn hiệu, quy cách,\nphẩm chất vật tư, dụng cụ,\nsản phẩm, hàng hóa", 190),
    InvoiceColumn("product_code", "Mã\nsố", 52, Qt.AlignmentFlag.AlignCenter),
    InvoiceColumn("unit", "Đơn vị\ntính", 52, Qt.AlignmentFlag.AlignCenter),
    InvoiceColumn("requested_quantity", "Số lượng\nyêu cầu", 70, Qt.AlignmentFlag.AlignRight),
    InvoiceColumn("actual_quantity", "Số lượng\nthực xuất", 70, Qt.AlignmentFlag.AlignRight),
    InvoiceColumn("unit_price", "Đơn giá", 75, Qt.AlignmentFlag.AlignRight),
    InvoiceColumn("amount", "Thành tiền", 85, Qt.AlignmentFlag.AlignRight),
)


def _decimal_value(value: str) -> Decimal | None:
    normalized = value.strip().replace(" ", "")
    if not normalized:
        return None
    if "," in normalized and "." not in normalized:
        normalized = normalized.replace(",", ".")
    elif "," in normalized and "." in normalized:
        normalized = normalized.replace(".", "").replace(",", ".")
    try:
        return Decimal(normalized)
    except InvalidOperation:
        return None


def _format_decimal(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


class InvoiceTableModel(QAbstractTableModel):
    content_changed = Signal()
    MINIMUM_ROWS = 18

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.invoice_id = ""
        self._items: list[InvoiceItem] = []
        self.load_items("", [])

    def rowCount(self, _parent: QModelIndex = QModelIndex()) -> int:
        return len(self._items)

    def columnCount(self, _parent: QModelIndex = QModelIndex()) -> int:
        return len(INVOICE_COLUMNS)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid():
            return None
        item = self._items[index.row()]
        column = INVOICE_COLUMNS[index.column()]
        value = str(index.row() + 1) if column.key == "line_number" else str(getattr(item, column.key))
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            return value
        if role == Qt.ItemDataRole.TextAlignmentRole:
            vertical = Qt.AlignmentFlag.AlignVCenter
            return int(column.alignment | vertical)
        if role == Qt.ItemDataRole.BackgroundRole and index.row() % 2:
            return QColor("#fafbfd")
        return None

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal and 0 <= section < len(INVOICE_COLUMNS):
            return INVOICE_COLUMNS[section].title
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.isValid() and INVOICE_COLUMNS[index.column()].key != "line_number":
            flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def setData(self, index: QModelIndex, value: object, role: int = Qt.ItemDataRole.EditRole) -> bool:
        if role != Qt.ItemDataRole.EditRole or not index.isValid():
            return False
        column = INVOICE_COLUMNS[index.column()]
        if column.key == "line_number":
            return False
        text = str(value).strip()
        item = self._items[index.row()]
        if str(getattr(item, column.key)) == text:
            return False
        setattr(item, column.key, text)
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole])

        if column.key in {"actual_quantity", "unit_price"}:
            quantity = _decimal_value(item.actual_quantity)
            unit_price = _decimal_value(item.unit_price)
            if quantity is not None and unit_price is not None:
                item.amount = _format_decimal(quantity * unit_price)
                amount_index = self.index(index.row(), self.column_for_key("amount"))
                self.dataChanged.emit(amount_index, amount_index)

        if index.row() == len(self._items) - 1 and item.has_content():
            self.beginInsertRows(QModelIndex(), len(self._items), len(self._items))
            self._items.append(self._blank_item(len(self._items) + 1))
            self.endInsertRows()
        self.content_changed.emit()
        return True

    def load_items(self, invoice_id: str, items: list[InvoiceItem]) -> None:
        self.beginResetModel()
        self.invoice_id = invoice_id
        self._items = [replace(item) for item in items]
        minimum = max(self.MINIMUM_ROWS, len(self._items) + 1)
        while len(self._items) < minimum:
            self._items.append(self._blank_item(len(self._items) + 1))
        self.endResetModel()

    def editable_items(self) -> list[InvoiceItem]:
        result: list[InvoiceItem] = []
        for item in self._items:
            if item.has_content():
                result.append(replace(item, line_number=len(result) + 1))
        return result

    def apply_structured_rows(self, rows: list[dict[str, object]]) -> None:
        """Điểm nhận dữ liệu chuẩn hóa từ OCR hoặc import trong tương lai."""
        allowed_keys = {column.key for column in INVOICE_COLUMNS if column.key != "line_number"}
        items: list[InvoiceItem] = []
        for line_number, row in enumerate(rows, start=1):
            values = {key: str(row.get(key, "") or "").strip() for key in allowed_keys}
            items.append(
                InvoiceItem(
                    id=str(uuid4()),
                    invoice_id=self.invoice_id,
                    line_number=line_number,
                    **values,
                )
            )
        self.load_items(self.invoice_id, items)
        self.content_changed.emit()

    @staticmethod
    def column_for_key(key: str) -> int:
        return next(index for index, column in enumerate(INVOICE_COLUMNS) if column.key == key)

    def _blank_item(self, line_number: int) -> InvoiceItem:
        return InvoiceItem(
            id=str(uuid4()),
            invoice_id=self.invoice_id,
            line_number=line_number,
        )


class SelectAllDelegate(QStyledItemDelegate):
    def setEditorData(self, editor: QWidget, index: QModelIndex) -> None:
        super().setEditorData(editor, index)
        if hasattr(editor, "selectAll"):
            editor.selectAll()  # type: ignore[attr-defined]


class InvoiceTableView(QTableView):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setTabKeyNavigation(True)
        self.setAlternatingRowColors(False)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.SelectedClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
        )
        self.setItemDelegate(SelectAllDelegate(self))
        self.verticalHeader().setVisible(False)
        self.horizontalHeader().setMinimumHeight(76)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.horizontalHeader().setStretchLastSection(True)
        self.setWordWrap(True)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            forward = not bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            synthetic = QKeyEvent(
                event.type(),
                Qt.Key.Key_Tab if forward else Qt.Key.Key_Backtab,
                Qt.KeyboardModifier.NoModifier,
            )
            super().keyPressEvent(synthetic)
            return
        super().keyPressEvent(event)

    def moveCursor(
        self,
        cursor_action: QAbstractItemView.CursorAction,
        modifiers: Qt.KeyboardModifier,
    ) -> QModelIndex:
        if cursor_action not in (
            QAbstractItemView.CursorAction.MoveNext,
            QAbstractItemView.CursorAction.MovePrevious,
        ):
            return super().moveCursor(cursor_action, modifiers)
        model = self.model()
        current = self.currentIndex()
        if model is None or not current.isValid():
            return super().moveCursor(cursor_action, modifiers)

        column_count = model.columnCount()
        total_cells = model.rowCount() * column_count
        direction = 1 if cursor_action == QAbstractItemView.CursorAction.MoveNext else -1
        position = current.row() * column_count + current.column() + direction
        while 0 <= position < total_cells:
            index = model.index(position // column_count, position % column_count)
            if index.flags() & Qt.ItemFlag.ItemIsEditable:
                return index
            position += direction
        return current


class InvoiceTableEditor(QFrame):
    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("tablePanel")
        title = QLabel("Bảng phiếu xuất kho")
        title.setObjectName("panelTitle")
        hint = QLabel("Nhập trực tiếp trong ô • Tab sang ô kế tiếp • Shift+Tab quay lại • Ctrl+S để lưu")
        hint.setObjectName("mutedText")

        self.model = InvoiceTableModel(self)
        self.model.content_changed.connect(self.changed)
        self.table = InvoiceTableView(self)
        self.table.setModel(self.model)
        for index, column in enumerate(INVOICE_COLUMNS):
            self.table.setColumnWidth(index, column.width)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 16, 14, 14)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addSpacing(8)
        layout.addWidget(self.table, 1)
        self.setEnabled(False)

    def set_invoice_items(self, invoice_id: str | None, items: list[InvoiceItem]) -> None:
        self.setEnabled(invoice_id is not None)
        self.model.load_items(invoice_id or "", items)

    def invoice_items(self) -> list[InvoiceItem]:
        return self.model.editable_items()

    def focus_first_cell(self) -> None:
        index = self.model.index(0, self.model.column_for_key("description"))
        self.table.setCurrentIndex(index)
        self.table.setFocus()
        self.table.edit(index)

    def apply_ocr_rows(self, rows: list[dict[str, object]]) -> None:
        self.model.apply_structured_rows(rows)
