from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from PySide6.QtCore import QAbstractTableModel, QEvent, QModelIndex, QPoint, QTimer, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractItemDelegate,
    QApplication,
    QFrame,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QStyle,
    QStyleFactory,
    QStyleOptionViewItem,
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


def _decimal_value(value: str, *, money: bool = False) -> Decimal | None:
    """Đọc số theo cả cách viết Việt Nam và dữ liệu dán từ Excel."""
    normalized = value.strip().replace(" ", "")
    if not normalized:
        return None
    if "," in normalized and "." in normalized:
        decimal_separator = "," if normalized.rfind(",") > normalized.rfind(".") else "."
        thousands_separator = "." if decimal_separator == "," else ","
        normalized = normalized.replace(thousands_separator, "")
        normalized = normalized.replace(decimal_separator, ".")
    elif "," in normalized:
        groups = normalized.lstrip("+-").split(",")
        if len(groups) > 2 and all(len(group) == 3 for group in groups[1:]):
            normalized = normalized.replace(",", "")
        else:
            normalized = normalized.replace(",", ".")
    elif "." in normalized and money:
        groups = normalized.lstrip("+-").split(".")
        if len(groups) > 1 and all(len(group) == 3 for group in groups[1:]):
            normalized = normalized.replace(".", "")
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
        self._undo_stack: list[list[InvoiceItem]] = []
        self._redo_stack: list[list[InvoiceItem]] = []
        self._batch_depth = 0
        self._batch_snapshot: list[InvoiceItem] | None = None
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
        return None

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal and 0 <= section < len(INVOICE_COLUMNS):
            return INVOICE_COLUMNS[section].title
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        if INVOICE_COLUMNS[index.column()].key == "line_number":
            return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        return (
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsEditable
        )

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
        self._record_before_change()
        setattr(item, column.key, text)
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole])

        if column.key in {"actual_quantity", "unit_price"}:
            self.recalculate_amount(index.row(), clear_when_incomplete=True)

        if index.row() == len(self._items) - 1 and item.has_content():
            self.beginInsertRows(QModelIndex(), len(self._items), len(self._items))
            self._items.append(self._blank_item(len(self._items) + 1))
            self.endInsertRows()
        self.content_changed.emit()
        return True

    def recalculate_amount(self, row: int, *, clear_when_incomplete: bool) -> None:
        if not 0 <= row < len(self._items):
            return
        item = self._items[row]
        quantity = _decimal_value(item.actual_quantity)
        unit_price = _decimal_value(item.unit_price, money=True)
        if quantity is not None and unit_price is not None:
            new_amount = _format_decimal(quantity * unit_price)
        elif clear_when_incomplete:
            new_amount = ""
        else:
            return
        if item.amount == new_amount:
            return
        item.amount = new_amount
        amount_index = self.index(row, self.column_for_key("amount"))
        self.dataChanged.emit(
            amount_index,
            amount_index,
            [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole],
        )

    def ensure_row_count(self, row_count: int) -> None:
        if row_count <= len(self._items):
            return
        first = len(self._items)
        self.beginInsertRows(QModelIndex(), first, row_count - 1)
        while len(self._items) < row_count:
            self._items.append(self._blank_item(len(self._items) + 1))
        self.endInsertRows()

    def insert_blank_rows(self, position: int, count: int = 1) -> bool:
        if count <= 0:
            return False
        position = min(max(0, position), len(self._items))
        self._record_before_change()
        self.beginInsertRows(QModelIndex(), position, position + count - 1)
        for offset in range(count):
            self._items.insert(position + offset, self._blank_item(position + offset + 1))
        self._renumber_items()
        self.endInsertRows()
        self.content_changed.emit()
        return True

    def remove_rows_by_index(self, rows: list[int]) -> bool:
        valid_rows = sorted({row for row in rows if 0 <= row < len(self._items)})
        if not valid_rows:
            return False
        self._record_before_change()
        self.beginResetModel()
        for row in reversed(valid_rows):
            del self._items[row]
        while len(self._items) < self.MINIMUM_ROWS:
            self._items.append(self._blank_item(len(self._items) + 1))
        self._renumber_items()
        self.endResetModel()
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
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._batch_depth = 0
        self._batch_snapshot = None

    def begin_batch(self) -> None:
        if self._batch_depth == 0:
            self._batch_snapshot = self._snapshot()
        self._batch_depth += 1

    def end_batch(self) -> None:
        if self._batch_depth == 0:
            return
        self._batch_depth -= 1
        if self._batch_depth != 0:
            return
        before = self._batch_snapshot
        self._batch_snapshot = None
        if before is not None and before != self._items:
            self._undo_stack.append(before)
            self._trim_history()
            self._redo_stack.clear()

    def undo(self) -> bool:
        if not self._undo_stack:
            return False
        self._redo_stack.append(self._snapshot())
        self._restore_snapshot(self._undo_stack.pop())
        return True

    def redo(self) -> bool:
        if not self._redo_stack:
            return False
        self._undo_stack.append(self._snapshot())
        self._restore_snapshot(self._redo_stack.pop())
        return True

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

    def _record_before_change(self) -> None:
        if self._batch_depth:
            return
        self._undo_stack.append(self._snapshot())
        self._trim_history()
        self._redo_stack.clear()

    def _renumber_items(self) -> None:
        for line_number, item in enumerate(self._items, start=1):
            item.line_number = line_number

    def _snapshot(self) -> list[InvoiceItem]:
        return [replace(item) for item in self._items]

    def _restore_snapshot(self, snapshot: list[InvoiceItem]) -> None:
        self.beginResetModel()
        self._items = [replace(item) for item in snapshot]
        self.endResetModel()
        self.content_changed.emit()

    def _trim_history(self) -> None:
        if len(self._undo_stack) > 100:
            del self._undo_stack[:-100]


class TableCellEditor(QLineEdit):
    cell_navigation_requested = Signal(int, int, bool)

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            if event.key() == Qt.Key.Key_Backtab or (
                event.key() == Qt.Key.Key_Tab
                and event.modifiers() & Qt.KeyboardModifier.ShiftModifier
            ):
                self.cell_navigation_requested.emit(0, -1, True)
                event.accept()
                return True
            if event.key() == Qt.Key.Key_Tab:
                self.cell_navigation_requested.emit(0, 1, True)
                event.accept()
                return True
        return super().event(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Up:
            self.cell_navigation_requested.emit(-1, 0, False)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Down:
            self.cell_navigation_requested.emit(1, 0, False)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Left:
            self.cell_navigation_requested.emit(0, -1, False)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Right:
            self.cell_navigation_requested.emit(0, 1, False)
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            direction = -1 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
            self.cell_navigation_requested.emit(direction, 0, False)
            event.accept()
            return
        super().keyPressEvent(event)


class SelectAllDelegate(QStyledItemDelegate):
    CURRENT_CELL_COLOR = QColor("#1976b9")

    def eventFilter(self, watched: object, event: QEvent) -> bool:
        if isinstance(watched, TableCellEditor) and event.type() == QEvent.Type.KeyPress:
            key_event = event if isinstance(event, QKeyEvent) else None
            if key_event is not None:
                is_previous = key_event.key() == Qt.Key.Key_Backtab or (
                    key_event.key() == Qt.Key.Key_Tab
                    and key_event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                )
                if is_previous:
                    self._move_after_commit(watched, 0, -1, True)
                    key_event.accept()
                    return True
                if key_event.key() == Qt.Key.Key_Tab:
                    self._move_after_commit(watched, 0, 1, True)
                    key_event.accept()
                    return True
        return super().eventFilter(watched, event)  # type: ignore[arg-type]

    def createEditor(
        self,
        parent: QWidget,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> QWidget:
        editor = TableCellEditor(parent)
        editor.setObjectName("tableCellEditor")
        editor.setFrame(False)
        editor.setAutoFillBackground(True)
        editor.cell_navigation_requested.connect(
            lambda row_delta, column_delta, wrap, active_editor=editor: self._move_after_commit(
                active_editor, row_delta, column_delta, wrap
            )
        )
        return editor

    def setEditorData(self, editor: QWidget, index: QModelIndex) -> None:
        super().setEditorData(editor, index)
        if hasattr(editor, "selectAll"):
            editor.selectAll()  # type: ignore[attr-defined]

    def updateEditorGeometry(
        self,
        editor: QWidget,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        # Phủ kín ô để không tạo dải trắng nhỏ nằm giữa dòng khi nhập.
        editor.setGeometry(option.rect)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        # Bỏ focus rectangle dạng chấm của style Windows rồi vẽ viền xanh liền.
        clean_option = QStyleOptionViewItem(option)
        clean_option.state &= ~QStyle.StateFlag.State_HasFocus
        table = self.parent()
        is_current = isinstance(table, QTableView) and index == table.currentIndex()
        if is_current:
            # Native Windows style có thể vẽ một vạch cam ở mép trái ô hiện tại.
            clean_option.state &= ~QStyle.StateFlag.State_Selected
        super().paint(painter, clean_option, index)
        if not is_current:
            return
        painter.save()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        current_pen = QPen(self.CURRENT_CELL_COLOR)
        current_pen.setWidth(2)
        current_pen.setCosmetic(True)
        painter.setPen(current_pen)
        painter.drawRect(option.rect.adjusted(1, 1, -2, -2))
        painter.restore()

    def _move_after_commit(
        self,
        editor: TableCellEditor,
        row_delta: int,
        column_delta: int,
        wrap: bool,
    ) -> None:
        table = self.parent()
        if not isinstance(table, QTableView):
            return
        current = table.currentIndex()
        model = table.model()
        if model is None or not current.isValid():
            return
        current_row = current.row()
        current_column = current.column()

        self.commitData.emit(editor)
        self.closeEditor.emit(editor, QAbstractItemDelegate.EndEditHint.NoHint)

        def activate_target() -> None:
            if wrap:
                column_count = model.columnCount()
                direction = 1 if column_delta > 0 else -1
                position = current_row * column_count + current_column + direction
                if position >= model.rowCount() * column_count and hasattr(
                    model, "ensure_row_count"
                ):
                    model.ensure_row_count(model.rowCount() + 1)  # type: ignore[attr-defined]
                total_cells = model.rowCount() * column_count
                target = QModelIndex()
                while 0 <= position < total_cells:
                    candidate = model.index(position // column_count, position % column_count)
                    if candidate.flags() & Qt.ItemFlag.ItemIsEditable:
                        target = candidate
                        break
                    position += direction
            else:
                target_row = current_row + row_delta
                target_column = current_column + column_delta
                if target_row >= model.rowCount() and row_delta > 0 and hasattr(
                    model, "ensure_row_count"
                ):
                    model.ensure_row_count(target_row + 1)  # type: ignore[attr-defined]
                if 0 <= target_row < model.rowCount() and 0 <= target_column < model.columnCount():
                    candidate = model.index(target_row, target_column)
                    target = (
                        candidate
                        if candidate.flags() & Qt.ItemFlag.ItemIsEditable
                        else QModelIndex()
                    )
                else:
                    target = QModelIndex()

            if not target.isValid():
                target = model.index(current_row, current_column)
            table.setCurrentIndex(target)
            table.scrollTo(target, QAbstractItemView.ScrollHint.EnsureVisible)
            table.setFocus()

        QTimer.singleShot(0, activate_target)


class InvoiceTableView(QTableView):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Tránh focus indicator màu cam không nhất quán của Windows native style.
        self._spreadsheet_style = QStyleFactory.create("Fusion")
        if self._spreadsheet_style is not None:
            self.setStyle(self._spreadsheet_style)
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

    def mousePressEvent(self, event: QMouseEvent) -> None:
        index = self.indexAt(event.position().toPoint())
        if (
            event.button() == Qt.MouseButton.LeftButton
            and index.isValid()
            and index.column() == 0
        ):
            self.setCurrentIndex(index)
            self.selectRow(index.row())
            event.accept()
            return
        super().mousePressEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        model = self.model()
        index = self.indexAt(event.pos())
        if model is None or not index.isValid():
            return
        selected_rows = sorted({selected.row() for selected in self.selectedIndexes()})
        if index.row() not in selected_rows:
            self.setCurrentIndex(index)
            self.selectRow(index.row())
            selected_rows = [index.row()]

        menu = QMenu(self)
        insert_above = menu.addAction("Chèn hàng phía trên")
        insert_below = menu.addAction("Chèn hàng phía dưới")
        delete_rows = menu.addAction(
            "Xóa hàng" if len(selected_rows) == 1 else f"Xóa {len(selected_rows)} hàng"
        )
        menu.addSeparator()

        column_title = str(
            model.headerData(index.column(), Qt.Orientation.Horizontal) or ""
        ).replace("\n", " ")
        hide_column = menu.addAction(f"Ẩn cột “{column_title}”")
        hide_column.setEnabled(index.column() != 0)
        show_columns = menu.addMenu("Chèn/hiện cột")
        hidden_columns = [
            column for column in range(model.columnCount()) if self.isColumnHidden(column)
        ]
        if hidden_columns:
            for column in hidden_columns:
                title = str(
                    model.headerData(column, Qt.Orientation.Horizontal) or ""
                ).replace("\n", " ")
                action = show_columns.addAction(title)
                action.setData(column)
        else:
            empty_action = show_columns.addAction("Không có cột đang ẩn")
            empty_action.setEnabled(False)

        chosen = menu.exec(event.globalPos())
        if chosen is None:
            return
        if chosen == insert_above:
            self._insert_row_at(min(selected_rows))
        elif chosen == insert_below:
            self._insert_row_at(max(selected_rows) + 1)
        elif chosen == delete_rows:
            if hasattr(model, "remove_rows_by_index"):
                model.remove_rows_by_index(selected_rows)  # type: ignore[attr-defined]
        elif chosen == hide_column:
            self.setColumnHidden(index.column(), True)
        elif chosen.parent() is show_columns:
            column = chosen.data()
            if isinstance(column, int):
                self.setColumnHidden(column, False)

    def _insert_row_at(self, row: int) -> None:
        model = self.model()
        if model is None or not hasattr(model, "insert_blank_rows"):
            return
        if not model.insert_blank_rows(row, 1):  # type: ignore[attr-defined]
            return
        description_column = 1
        target = model.index(row, description_column)
        self.setCurrentIndex(target)
        self.scrollTo(target, QAbstractItemView.ScrollHint.EnsureVisible)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.matches(QKeySequence.StandardKey.Undo):
            model = self.model()
            if hasattr(model, "undo"):
                model.undo()  # type: ignore[attr-defined]
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Redo):
            model = self.model()
            if hasattr(model, "redo"):
                model.redo()  # type: ignore[attr-defined]
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy_selection()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Paste):
            self.paste_from_clipboard()
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.clear_selection()
            event.accept()
            return
        if event.key() == Qt.Key.Key_F2:
            current = self.currentIndex()
            if current.isValid() and current.flags() & Qt.ItemFlag.ItemIsEditable:
                self.edit(current)
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            direction = -1 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
            target = self._vertical_target(direction)
            if target.isValid():
                self.setCurrentIndex(target)
                self.scrollTo(target, QAbstractItemView.ScrollHint.EnsureVisible)
            return
        super().keyPressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        index = self.indexAt(event.position().toPoint())
        click_position = event.position().toPoint()
        super().mouseDoubleClickEvent(event)
        if not index.isValid() or not index.flags() & Qt.ItemFlag.ItemIsEditable:
            return
        if not isinstance(QApplication.focusWidget(), TableCellEditor):
            self.setCurrentIndex(index)
            self.edit(index)

        def continue_editing() -> None:
            editor = QApplication.focusWidget()
            if not isinstance(editor, TableCellEditor):
                return
            local_position = editor.mapFrom(self.viewport(), click_position)
            cursor_position = editor.cursorPositionAt(
                QPoint(local_position.x(), editor.height() // 2)
            )
            editor.setCursorPosition(cursor_position)
            editor.deselect()

        QTimer.singleShot(0, continue_editing)

    def copy_selection(self) -> None:
        model = self.model()
        indexes = self.selectedIndexes()
        if model is None or not indexes:
            return
        rows = sorted({index.row() for index in indexes})
        columns = sorted({index.column() for index in indexes})
        selected = {(index.row(), index.column()) for index in indexes}
        lines: list[str] = []
        for row in range(rows[0], rows[-1] + 1):
            values: list[str] = []
            for column in range(columns[0], columns[-1] + 1):
                if (row, column) in selected:
                    value = model.data(model.index(row, column), Qt.ItemDataRole.DisplayRole)
                    values.append(str(value or ""))
                else:
                    values.append("")
            lines.append("\t".join(values))
        QApplication.clipboard().setText("\n".join(lines))

    def paste_from_clipboard(self) -> None:
        model = self.model()
        current = self.currentIndex()
        text = QApplication.clipboard().text()
        if model is None or not current.isValid() or not text:
            return
        rows = text.rstrip("\r\n").replace("\r\n", "\n").replace("\r", "\n").split("\n")
        values = [row.split("\t") for row in rows]
        required_rows = current.row() + len(values)
        if hasattr(model, "ensure_row_count"):
            model.ensure_row_count(required_rows)  # type: ignore[attr-defined]
        if hasattr(model, "begin_batch"):
            model.begin_batch()  # type: ignore[attr-defined]
        try:
            for row_offset, row_values in enumerate(values):
                for column_offset, value in enumerate(row_values):
                    row = current.row() + row_offset
                    column = current.column() + column_offset
                    if column >= model.columnCount() or row >= model.rowCount():
                        continue
                    index = model.index(row, column)
                    if index.flags() & Qt.ItemFlag.ItemIsEditable:
                        model.setData(index, value, Qt.ItemDataRole.EditRole)
                if hasattr(model, "recalculate_amount"):
                    model.recalculate_amount(  # type: ignore[attr-defined]
                        current.row() + row_offset,
                        clear_when_incomplete=False,
                    )
        finally:
            if hasattr(model, "end_batch"):
                model.end_batch()  # type: ignore[attr-defined]
        bottom_row = min(current.row() + len(values) - 1, model.rowCount() - 1)
        bottom_column = min(
            current.column() + max(len(row) for row in values) - 1,
            model.columnCount() - 1,
        )
        destination = model.index(bottom_row, bottom_column)
        if destination.flags() & Qt.ItemFlag.ItemIsEditable:
            self.setCurrentIndex(destination)
            self.scrollTo(destination, QAbstractItemView.ScrollHint.EnsureVisible)

    def clear_selection(self) -> None:
        model = self.model()
        if model is None:
            return
        indexes = self.selectedIndexes() or [self.currentIndex()]
        if hasattr(model, "begin_batch"):
            model.begin_batch()  # type: ignore[attr-defined]
        try:
            for index in indexes:
                if index.isValid() and index.flags() & Qt.ItemFlag.ItemIsEditable:
                    model.setData(index, "", Qt.ItemDataRole.EditRole)
        finally:
            if hasattr(model, "end_batch"):
                model.end_batch()  # type: ignore[attr-defined]

    def moveCursor(
        self,
        cursor_action: QAbstractItemView.CursorAction,
        modifiers: Qt.KeyboardModifier,
    ) -> QModelIndex:
        if cursor_action not in (
            QAbstractItemView.CursorAction.MoveNext,
            QAbstractItemView.CursorAction.MovePrevious,
            QAbstractItemView.CursorAction.MoveUp,
            QAbstractItemView.CursorAction.MoveDown,
            QAbstractItemView.CursorAction.MoveLeft,
            QAbstractItemView.CursorAction.MoveRight,
        ):
            return super().moveCursor(cursor_action, modifiers)
        model = self.model()
        current = self.currentIndex()
        if model is None or not current.isValid():
            return super().moveCursor(cursor_action, modifiers)

        if cursor_action == QAbstractItemView.CursorAction.MoveUp:
            return self._vertical_target(-1)
        if cursor_action == QAbstractItemView.CursorAction.MoveDown:
            return self._vertical_target(1)
        if cursor_action in (
            QAbstractItemView.CursorAction.MoveLeft,
            QAbstractItemView.CursorAction.MoveRight,
        ):
            direction = -1 if cursor_action == QAbstractItemView.CursorAction.MoveLeft else 1
            column = current.column() + direction
            while 0 <= column < model.columnCount():
                index = model.index(current.row(), column)
                if index.flags() & Qt.ItemFlag.ItemIsEditable:
                    return index
                column += direction
            return current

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

    def _vertical_target(self, direction: int) -> QModelIndex:
        model = self.model()
        current = self.currentIndex()
        if model is None or not current.isValid():
            return QModelIndex()
        row = current.row() + direction
        if not 0 <= row < model.rowCount():
            return current
        target = model.index(row, current.column())
        return target if target.flags() & Qt.ItemFlag.ItemIsEditable else current

    def currentChanged(self, current: QModelIndex, previous: QModelIndex) -> None:
        super().currentChanged(current, previous)
        if previous.isValid():
            self.viewport().update(self.visualRect(previous))
        if current.isValid():
            self.viewport().update(self.visualRect(current))



class InvoiceTableEditor(QFrame):
    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("tablePanel")
        title = QLabel("Bảng phiếu xuất kho")
        title.setObjectName("panelTitle")
        hint = QLabel(
            "Chuột phải: chèn/xóa hàng, ẩn/hiện cột • Bấm STT: chọn cả hàng • Ctrl+C/V • Ctrl+Z"
        )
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

    def apply_ocr_rows(self, rows: list[dict[str, object]]) -> None:
        self.model.apply_structured_rows(rows)
