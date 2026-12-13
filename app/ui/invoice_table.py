from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from typing import Callable
from uuid import uuid4

from PySide6.QtCore import QAbstractTableModel, QEvent, QModelIndex, QPoint, QTimer, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QContextMenuEvent,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPen,
    QStandardItem,
    QStandardItemModel,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractItemDelegate,
    QApplication,
    QCompleter,
    QFrame,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QInputDialog,
    QMenu,
    QPushButton,
    QStyle,
    QStyleFactory,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from app.domain.invoice import InvoiceItem
from app.domain.product import Product, normalize_product_text
from app.database.product_repository import ProductRepository


@dataclass(frozen=True, slots=True)
class InvoiceColumn:
    key: str
    title: str
    width: int
    alignment: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft
    # Co lại tới đây khi khung bảng hẹp (màn hình nhỏ) mà vẫn đọc được tiêu đề.
    min_width: int = 0
    # Tiêu đề ngắn dùng khi cột bị co hẹp; rỗng thì giữ nguyên tiêu đề đầy đủ.
    compact_title: str = ""


@dataclass(frozen=True, slots=True)
class RowFeedback:
    """Trạng thái kiểm tra ngầm hiển thị trực tiếp trên một dòng nhập liệu."""

    level: str
    tooltip: str


@dataclass(slots=True)
class _TableSnapshot:
    items: list[InvoiceItem]
    alias_dirty_item_ids: set[str]
    manual_match_only_item_ids: set[str]
    confirmed_item_ids: set[str]
    match_review_feedback: dict[str, RowFeedback]


@dataclass(slots=True)
class InvoiceTableDraft:
    """Complete in-memory table state retained while another image is shown."""

    items: list[InvoiceItem]
    row_feedback: dict[str, RowFeedback]
    match_review_feedback: dict[str, RowFeedback]
    alias_dirty_item_ids: set[str]
    manual_match_only_item_ids: set[str]
    confirmed_item_ids: set[str]
    undo_stack: list[_TableSnapshot]
    redo_stack: list[_TableSnapshot]
    review_status: str

    def editable_items(self) -> list[InvoiceItem]:
        result: list[InvoiceItem] = []
        for item in self.items:
            if item.has_content():
                result.append(replace(item, line_number=len(result) + 1))
        return result

    def alias_learning_candidates(self) -> list[InvoiceItem]:
        return [
            replace(item)
            for item in self.items
            if item.id in self.alias_dirty_item_ids
            and item.ocr_source_text.strip()
            and item.product_id is not None
        ]


ROW_FEEDBACK_COLORS = {
    "warning": "#fff1cc",
    "error": "#fde2e2",
}


# Các key này là giao diện chung giữa SQLite, bảng nhập liệu và OCR trong tương lai.
INVOICE_COLUMNS: tuple[InvoiceColumn, ...] = (
    InvoiceColumn("line_number", "Số\nTT", 42, Qt.AlignmentFlag.AlignCenter, min_width=32),
    InvoiceColumn(
        "description",
        "Tên, nhãn hiệu, quy cách,\nphẩm chất vật tư, dụng cụ,\nsản phẩm, hàng hóa",
        190,
        min_width=100,
        compact_title="Tên hàng hóa,\nquy cách",
    ),
    InvoiceColumn("product_code", "Mã\nsố", 52, Qt.AlignmentFlag.AlignCenter, min_width=40),
    InvoiceColumn(
        "unit", "Đơn vị\ntính", 52, Qt.AlignmentFlag.AlignCenter,
        min_width=40, compact_title="ĐVT",
    ),
    InvoiceColumn(
        "requested_quantity", "Số lượng\nyêu cầu", 70, Qt.AlignmentFlag.AlignRight,
        min_width=46, compact_title="Yêu\ncầu",
    ),
    InvoiceColumn(
        "actual_quantity", "Số lượng\nthực xuất", 70, Qt.AlignmentFlag.AlignRight,
        min_width=46, compact_title="Thực\nxuất",
    ),
    InvoiceColumn("unit_price", "Đơn giá", 75, Qt.AlignmentFlag.AlignRight, min_width=58),
    InvoiceColumn("amount", "Thành tiền", 85, Qt.AlignmentFlag.AlignRight, min_width=66),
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
    product_applied = Signal(int, object)
    confirmation_changed = Signal()
    MINIMUM_ROWS = 18

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.invoice_id = ""
        self.image_id = ""
        self._compact_headers = False
        self._items: list[InvoiceItem] = []
        self._row_feedback: dict[str, RowFeedback] = {}
        # Cảnh báo do hệ thống đã tự áp một kết quả khớp mức trung bình. Khác
        # cảnh báo đối soát, trạng thái này phải còn sau lượt chạy nền kế tiếp.
        self._match_review_feedback: dict[str, RowFeedback] = {}
        self._alias_dirty_item_ids: set[str] = set()
        # Sau khi người dùng sửa các trường nhận diện sản phẩm, không fuzzy
        # auto-apply nữa. Dòng chỉ được gắn ID khi tên trùng chính xác danh mục
        # hoặc khi người dùng chủ động chọn một sản phẩm từ gợi ý.
        self._manual_match_only_item_ids: set[str] = set()
        self._confirmed_item_ids: set[str] = set()
        # Tăng sau mỗi thay đổi dữ liệu/cấu trúc có thể làm kết quả khớp hoặc
        # đối soát đang chạy ở nền trở nên lỗi thời.
        self._revision = 0
        self._undo_stack: list[_TableSnapshot] = []
        self._redo_stack: list[_TableSnapshot] = []
        self._batch_depth = 0
        self._batch_snapshot: _TableSnapshot | None = None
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
        feedback = self._combined_feedback(item.id)
        if role == Qt.ItemDataRole.BackgroundRole and feedback is not None:
            color = ROW_FEEDBACK_COLORS.get(feedback.level)
            return QBrush(QColor(color)) if color else None
        if role == Qt.ItemDataRole.ToolTipRole and feedback is not None:
            return feedback.tooltip
        if role == Qt.ItemDataRole.TextAlignmentRole:
            vertical = Qt.AlignmentFlag.AlignVCenter
            return int(column.alignment | vertical)
        return None

    def set_compact_headers(self, compact: bool) -> None:
        if compact == self._compact_headers:
            return
        self._compact_headers = compact
        self.headerDataChanged.emit(
            Qt.Orientation.Horizontal, 0, len(INVOICE_COLUMNS) - 1
        )

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal and 0 <= section < len(INVOICE_COLUMNS):
            column = INVOICE_COLUMNS[section]
            if self._compact_headers and column.compact_title:
                return column.compact_title
            return column.title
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
        self._confirmed_item_ids.discard(item.id)
        if column.key in {"description", "product_code", "unit"} and item.product_id is not None:
            item.product_id = None
        if (
            column.key in {"description", "product_code", "unit"}
            and item.ocr_source_text.strip()
        ):
            self._manual_match_only_item_ids.add(item.id)
        if (
            item.ocr_source_text.strip()
            and column.key in {"description", "product_code", "unit"}
        ):
            self._alias_dirty_item_ids.add(item.id)
        had_feedback = self._combined_feedback(item.id) is not None
        self._row_feedback.pop(item.id, None)
        if column.key in {"description", "product_code", "unit"}:
            self._match_review_feedback.pop(item.id, None)
        setattr(item, column.key, text)
        if column.key == "unit_price" and item.product_id is not None:
            item.price_overridden = 1
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole])
        if had_feedback:
            self.dataChanged.emit(
                self.index(index.row(), 0),
                self.index(index.row(), len(INVOICE_COLUMNS) - 1),
                [Qt.ItemDataRole.BackgroundRole, Qt.ItemDataRole.ToolTipRole],
            )

        if column.key in {"actual_quantity", "unit_price"}:
            self.recalculate_amount(index.row(), clear_when_incomplete=True)

        if index.row() == len(self._items) - 1 and item.has_content():
            self.beginInsertRows(QModelIndex(), len(self._items), len(self._items))
            self._items.append(self._blank_item(len(self._items) + 1))
            self.endInsertRows()
        self._revision += 1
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

    def duplicate_row(self, source_row: int) -> int | None:
        if not 0 <= source_row < len(self._items):
            return None
        source = self._items[source_row]
        if not source.has_content():
            return None
        self._record_before_change()
        insert_position = source_row + 1
        new_item = self._blank_item(insert_position + 1)
        new_item.description = source.description
        new_item.product_code = source.product_code
        new_item.unit = source.unit
        new_item.requested_quantity = source.requested_quantity
        new_item.actual_quantity = source.actual_quantity
        new_item.unit_price = source.unit_price
        new_item.amount = source.amount
        new_item.notes = source.notes
        new_item.product_id = source.product_id
        new_item.price_overridden = source.price_overridden
        self.beginInsertRows(QModelIndex(), insert_position, insert_position)
        self._items.insert(insert_position, new_item)
        self._renumber_items()
        self.endInsertRows()
        self.content_changed.emit()
        return insert_position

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
        self._revision += 1
        self.content_changed.emit()
        return True

    def remove_rows_by_index(self, rows: list[int]) -> bool:
        valid_rows = sorted({row for row in rows if 0 <= row < len(self._items)})
        if not valid_rows:
            return False
        self._record_before_change()
        self.beginResetModel()
        for row in reversed(valid_rows):
            removed = self._items[row]
            self._row_feedback.pop(removed.id, None)
            self._match_review_feedback.pop(removed.id, None)
            self._alias_dirty_item_ids.discard(removed.id)
            self._manual_match_only_item_ids.discard(removed.id)
            self._confirmed_item_ids.discard(removed.id)
            del self._items[row]
        while len(self._items) < self.MINIMUM_ROWS:
            self._items.append(self._blank_item(len(self._items) + 1))
        self._renumber_items()
        self.endResetModel()
        self._revision += 1
        self.content_changed.emit()
        return True

    def load_items(self, invoice_id: str, items: list[InvoiceItem], image_id: str = "") -> None:
        self.beginResetModel()
        self.invoice_id = invoice_id
        self.image_id = image_id
        self._items = [replace(item) for item in items]
        self._row_feedback.clear()
        self._match_review_feedback.clear()
        self._alias_dirty_item_ids.clear()
        self._manual_match_only_item_ids.clear()
        self._confirmed_item_ids.clear()
        minimum = max(self.MINIMUM_ROWS, len(self._items) + 1)
        while len(self._items) < minimum:
            self._items.append(self._blank_item(len(self._items) + 1))
        self.endResetModel()
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._batch_depth = 0
        self._batch_snapshot = None
        self._revision += 1

    @staticmethod
    def _copy_snapshot(snapshot: _TableSnapshot) -> _TableSnapshot:
        return _TableSnapshot(
            items=[replace(item) for item in snapshot.items],
            alias_dirty_item_ids=set(snapshot.alias_dirty_item_ids),
            manual_match_only_item_ids=set(snapshot.manual_match_only_item_ids),
            confirmed_item_ids=set(snapshot.confirmed_item_ids),
            match_review_feedback=dict(snapshot.match_review_feedback),
        )

    def create_draft(self, review_status: str) -> InvoiceTableDraft:
        return InvoiceTableDraft(
            items=[replace(item) for item in self._items],
            row_feedback=dict(self._row_feedback),
            match_review_feedback=dict(self._match_review_feedback),
            alias_dirty_item_ids=set(self._alias_dirty_item_ids),
            manual_match_only_item_ids=set(self._manual_match_only_item_ids),
            confirmed_item_ids=set(self._confirmed_item_ids),
            undo_stack=[self._copy_snapshot(value) for value in self._undo_stack],
            redo_stack=[self._copy_snapshot(value) for value in self._redo_stack],
            review_status=review_status,
        )

    def restore_draft(
        self, invoice_id: str, image_id: str, draft: InvoiceTableDraft
    ) -> None:
        self.load_items(invoice_id, draft.items, image_id=image_id)
        self._row_feedback = dict(draft.row_feedback)
        self._match_review_feedback = dict(draft.match_review_feedback)
        self._alias_dirty_item_ids = set(draft.alias_dirty_item_ids)
        self._manual_match_only_item_ids = set(draft.manual_match_only_item_ids)
        self._confirmed_item_ids = set(draft.confirmed_item_ids)
        self._undo_stack = [self._copy_snapshot(value) for value in draft.undo_stack]
        self._redo_stack = [self._copy_snapshot(value) for value in draft.redo_stack]

    @property
    def revision(self) -> int:
        """Phiên bản hiện tại của dữ liệu bảng dùng để loại kết quả nền cũ."""
        return self._revision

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
        if before is not None and before != self._snapshot():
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

    def content_rows(self) -> list[tuple[int, InvoiceItem]]:
        """Snapshot (chỉ số dòng trong bảng, bản sao item) của dòng có nội dung.

        Trả về bản sao để worker nền đọc an toàn trong khi người dùng tiếp
        tục gõ; chỉ số dòng giữ nguyên vị trí thật trên bảng nhập liệu để
        kết quả khớp sản phẩm ánh xạ lại đúng dòng.
        """
        return [
            (row, replace(item))
            for row, item in enumerate(self._items)
            if item.has_content()
        ]

    def has_replaceable_content(self) -> bool:
        """Bảng còn nội dung hoặc lịch sử undo/redo sẽ mất nếu bị thay thế.

        Khác editable_items() (lọc theo has_content): bảng vừa bị người dùng
        xóa trắng nhưng còn hoàn tác được vẫn được coi là "có dữ liệu" — thay
        bảng lúc đó sẽ xóa sạch undo stack, dữ liệu đã gõ mất vĩnh viễn.
        """
        return (
            any(item.has_content() for item in self._items)
            or bool(self._undo_stack)
            or bool(self._redo_stack)
        )

    def apply_structured_rows(self, rows: list[dict[str, object]]) -> None:
        """Điểm nhận dữ liệu chuẩn hóa từ OCR hoặc import trong tương lai."""
        allowed_keys = {column.key for column in INVOICE_COLUMNS if column.key != "line_number"}
        items: list[InvoiceItem] = []
        for line_number, row in enumerate(rows, start=1):
            values = {key: str(row.get(key, "") or "").strip() for key in allowed_keys}
            item = InvoiceItem(
                id=str(uuid4()),
                invoice_id=self.invoice_id,
                image_id=self.image_id,
                line_number=line_number,
                product_id=str(row.get("product_id") or "") or None,
                ocr_source_text=str(row.get("ocr_source_text") or "").strip(),
                **values,
            )
            if item.product_id is not None:
                quantity = _decimal_value(item.actual_quantity)
                unit_price = _decimal_value(item.unit_price, money=True)
                if quantity is not None and unit_price is not None:
                    item.amount = _format_decimal(quantity * unit_price)
            items.append(item)
        self.load_items(self.invoice_id, items, image_id=self.image_id)
        self.content_changed.emit()

    def row_for_item(self, reference: InvoiceItem) -> int:
        """Tìm lại vị trí hiện tại của một dòng theo danh tính (id) của item.

        Chỉ số dòng đã snapshot không tin được: bảng có thể đổi cấu trúc sau
        đó (xóa/chèn dòng, lưu dồn dòng trống, OCR nạp lại bảng). Trả về -1
        khi dòng không còn tồn tại hoặc một đầu vào dùng để khớp sản phẩm đã
        đổi khác snapshot — người gọi phải khớp lại thay vì ghi đè nhầm dòng.
        """
        for row, item in enumerate(self._items):
            if item.id == reference.id:
                current_match_input = (
                    item.description,
                    item.product_code,
                    item.unit,
                    item.unit_price,
                )
                reference_match_input = (
                    reference.description,
                    reference.product_code,
                    reference.unit,
                    reference.unit_price,
                )
                return row if current_match_input == reference_match_input else -1
        return -1

    def apply_product(self, row: int, product: Product) -> bool:
        if not 0 <= row < len(self._items):
            return False
        self._record_before_change()
        item = self._items[row]
        self._confirmed_item_ids.discard(item.id)
        self._manual_match_only_item_ids.discard(item.id)
        had_feedback = self._combined_feedback(item.id) is not None
        self._row_feedback.pop(item.id, None)
        self._match_review_feedback.pop(item.id, None)
        item.product_id = product.id
        item.description = product.name
        item.product_code = product.code
        item.unit = product.unit
        item.unit_price = product.unit_price
        item.price_overridden = 0
        self.recalculate_amount(row, clear_when_incomplete=True)
        first = self.index(row, self.column_for_key("description"))
        last = self.index(row, self.column_for_key("unit_price"))
        self.dataChanged.emit(first, last, [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole])
        if had_feedback:
            self.dataChanged.emit(
                self.index(row, 0),
                self.index(row, len(INVOICE_COLUMNS) - 1),
                [Qt.ItemDataRole.BackgroundRole, Qt.ItemDataRole.ToolTipRole],
            )
        if row == len(self._items) - 1:
            self.ensure_row_count(len(self._items) + 1)
        self._revision += 1
        self.content_changed.emit()
        self.product_applied.emit(row, product)
        return True

    def confirm_product(self, row: int, product: Product) -> bool:
        """Duyệt sản phẩm hiện tại mà không ghi đè giá người dùng đã sửa."""
        if not 0 <= row < len(self._items):
            return False
        item = self._items[row]
        if item.product_id != product.id:
            return False
        self._row_feedback.pop(item.id, None)
        self._match_review_feedback.pop(item.id, None)
        self.dataChanged.emit(
            self.index(row, 0),
            self.index(row, len(INVOICE_COLUMNS) - 1),
            [Qt.ItemDataRole.BackgroundRole, Qt.ItemDataRole.ToolTipRole],
        )
        self._revision += 1
        self.content_changed.emit()
        self.product_applied.emit(row, product)
        return True

    def confirm_row(self, row: int) -> bool:
        if not 0 <= row < len(self._items) or not self._items[row].has_content():
            return False
        item = self._items[row]
        item_id = item.id
        had_feedback = self._combined_feedback(item_id) is not None
        self._row_feedback.pop(item_id, None)
        self._match_review_feedback.pop(item_id, None)
        if had_feedback:
            self.dataChanged.emit(
                self.index(row, 0),
                self.index(row, len(INVOICE_COLUMNS) - 1),
                [Qt.ItemDataRole.BackgroundRole, Qt.ItemDataRole.ToolTipRole],
            )
        if item_id not in self._confirmed_item_ids:
            self._confirmed_item_ids.add(item_id)
            self.confirmation_changed.emit()
        return True

    def confirm_all_rows(self) -> bool:
        content_items = [item for item in self._items if item.has_content()]
        content_ids = {item.id for item in content_items}
        if not content_ids:
            return False
        had_feedback = any(self._combined_feedback(item.id) is not None for item in content_items)
        for item in content_items:
            self._row_feedback.pop(item.id, None)
            self._match_review_feedback.pop(item.id, None)
        if had_feedback:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._items) - 1, len(INVOICE_COLUMNS) - 1),
                [Qt.ItemDataRole.BackgroundRole, Qt.ItemDataRole.ToolTipRole],
            )
        changed = not content_ids <= self._confirmed_item_ids
        self._confirmed_item_ids.update(content_ids)
        if changed:
            self.confirmation_changed.emit()
        return True

    def clear_confirmations(self) -> None:
        """Đưa các dòng về chưa xác nhận khi commit ảnh thất bại."""
        if not self._confirmed_item_ids:
            return
        self._confirmed_item_ids.clear()
        self.confirmation_changed.emit()

    def all_content_rows_confirmed(self) -> bool:
        content_ids = {item.id for item in self._items if item.has_content()}
        return bool(content_ids) and content_ids <= self._confirmed_item_ids

    def unconfirmed_content_row_count(self) -> int:
        """Số dòng có dữ liệu nhưng chưa được người dùng xác nhận."""
        return sum(
            item.has_content() and item.id not in self._confirmed_item_ids
            for item in self._items
        )

    def is_item_confirmed(self, item_id: str) -> bool:
        return item_id in self._confirmed_item_ids

    def requires_exact_product_match(self, item_id: str) -> bool:
        """True khi dòng đã được người dùng sửa và không được fuzzy auto-apply."""
        return item_id in self._manual_match_only_item_ids

    def mark_alias_candidate(self, item_id: str) -> None:
        self._alias_dirty_item_ids.add(item_id)

    def item_at(self, row: int) -> InvoiceItem | None:
        if not 0 <= row < len(self._items):
            return None
        return replace(self._items[row])

    def apply_background_matches(
        self,
        assignments: list[tuple[InvoiceItem, Product, RowFeedback | None]],
    ) -> int:
        """Tự điền các dòng chưa có product_id mà không làm mất vị trí đang chọn."""
        targets: list[tuple[int, Product, RowFeedback | None]] = []
        for reference, product, review_feedback in assignments:
            row = self.row_for_item(reference)
            if (
                row < 0
                or self._items[row].product_id is not None
                or self._items[row].id in self._confirmed_item_ids
            ):
                continue
            targets.append((row, product, review_feedback))
        if not targets:
            return 0
        for row, product, review_feedback in targets:
            item = self._items[row]
            item.product_id = product.id
            item.description = product.name
            item.product_code = product.code
            item.unit = product.unit
            item.unit_price = product.unit_price
            item.price_overridden = 0
            quantity = _decimal_value(item.actual_quantity)
            unit_price = _decimal_value(item.unit_price, money=True)
            if quantity is not None and unit_price is not None:
                item.amount = _format_decimal(quantity * unit_price)
            self._row_feedback.pop(item.id, None)
            if review_feedback is None:
                self._match_review_feedback.pop(item.id, None)
            else:
                self._match_review_feedback[item.id] = review_feedback
            self.dataChanged.emit(
                self.index(row, 0),
                self.index(row, len(INVOICE_COLUMNS) - 1),
                [
                    Qt.ItemDataRole.DisplayRole,
                    Qt.ItemDataRole.EditRole,
                    Qt.ItemDataRole.BackgroundRole,
                    Qt.ItemDataRole.ToolTipRole,
                ],
            )
        self._revision += 1
        self.content_changed.emit()
        return len(targets)

    def set_row_feedback(self, feedback: dict[str, RowFeedback]) -> int:
        self._row_feedback = dict(feedback)
        if not self._items or not INVOICE_COLUMNS:
            return 0
        self.dataChanged.emit(
            self.index(0, 0),
            self.index(len(self._items) - 1, len(INVOICE_COLUMNS) - 1),
            [Qt.ItemDataRole.BackgroundRole, Qt.ItemDataRole.ToolTipRole],
        )
        return len(set(self._row_feedback) | set(self._match_review_feedback))

    def clear_all_feedback(self) -> None:
        self._row_feedback.clear()
        self._match_review_feedback.clear()
        if not self._items or not INVOICE_COLUMNS:
            return
        self.dataChanged.emit(
            self.index(0, 0),
            self.index(len(self._items) - 1, len(INVOICE_COLUMNS) - 1),
            [Qt.ItemDataRole.BackgroundRole, Qt.ItemDataRole.ToolTipRole],
        )

    def _combined_feedback(self, item_id: str) -> RowFeedback | None:
        match_feedback = self._match_review_feedback.get(item_id)
        feedback_items = [
            feedback
            for feedback in (
                match_feedback,
                self._row_feedback.get(item_id),
            )
            if feedback is not None
        ]
        if not feedback_items:
            return None
        # Một dòng vừa được tự sửa ở mức 50–80 luôn giữ nền vàng "nên xem lại"
        # như cam kết giao diện; lỗi đối soát đi kèm vẫn nằm đầy đủ trong tooltip.
        level = (
            match_feedback.level
            if match_feedback is not None
            else feedback_items[0].level
        )
        messages = list(
            dict.fromkeys(
                line
                for feedback in feedback_items
                for line in feedback.tooltip.splitlines()
                if line
            )
        )
        return RowFeedback(level=level, tooltip="\n".join(messages))

    def alias_learning_candidates(self) -> list[InvoiceItem]:
        return [
            replace(item)
            for item in self._items
            if item.id in self._alias_dirty_item_ids
            and item.ocr_source_text.strip()
            and item.product_id is not None
        ]

    def mark_alias_learned(self, item_id: str) -> None:
        self._alias_dirty_item_ids.discard(item_id)

    def feedback_count(self) -> int:
        return len(
            {
                item.id
                for item in self._items
                if self._combined_feedback(item.id) is not None
            }
        )

    @staticmethod
    def column_for_key(key: str) -> int:
        return next(index for index, column in enumerate(INVOICE_COLUMNS) if column.key == key)

    def _blank_item(self, line_number: int) -> InvoiceItem:
        return InvoiceItem(
            id=str(uuid4()),
            invoice_id=self.invoice_id,
            image_id=self.image_id,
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

    def _snapshot(self) -> _TableSnapshot:
        return _TableSnapshot(
            items=[replace(item) for item in self._items],
            alias_dirty_item_ids=set(self._alias_dirty_item_ids),
            manual_match_only_item_ids=set(self._manual_match_only_item_ids),
            confirmed_item_ids=set(self._confirmed_item_ids),
            match_review_feedback=dict(self._match_review_feedback),
        )

    def _restore_snapshot(self, snapshot: _TableSnapshot) -> None:
        self.beginResetModel()
        self._items = [replace(item) for item in snapshot.items]
        self._alias_dirty_item_ids = set(snapshot.alias_dirty_item_ids)
        self._manual_match_only_item_ids = set(snapshot.manual_match_only_item_ids)
        self._confirmed_item_ids = set(snapshot.confirmed_item_ids)
        self._match_review_feedback = dict(snapshot.match_review_feedback)
        self._row_feedback.clear()
        self.endResetModel()
        self._revision += 1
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
            self.setProperty("confirmRow", True)
            self.cell_navigation_requested.emit(direction, 0, False)
            event.accept()
            return
        super().keyPressEvent(event)


@dataclass(frozen=True, slots=True)
class ProductNameSuggestion:
    name: str
    products: tuple[Product, ...]


class ProductSuggestionDelegate(QStyledItemDelegate):
    NORMAL_TEXT_COLOR = QColor("#17202a")
    SELECTED_TEXT_COLOR = QColor("#0b3558")
    NORMAL_BACKGROUND_COLOR = QColor("#ffffff")
    SELECTED_BACKGROUND_COLOR = QColor("#dceeff")
    HOVER_BACKGROUND_COLOR = QColor("#edf6ff")

    def __init__(
        self, query_provider: Callable[[], str], parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.query_provider = query_provider

    @staticmethod
    def completion_parts(name: str, query: str) -> tuple[str, str]:
        typed_length = min(len(query.strip()), len(name))
        return name[:typed_length], name[typed_length:]

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        clean = QStyleOptionViewItem(option)
        self.initStyleOption(clean, index)
        name = clean.text
        clean.text = ""
        style = clean.widget.style() if clean.widget is not None else QApplication.style()
        if clean.state & QStyle.StateFlag.State_Selected:
            background = self.SELECTED_BACKGROUND_COLOR
        elif clean.state & QStyle.StateFlag.State_MouseOver:
            background = self.HOVER_BACKGROUND_COLOR
        else:
            background = self.NORMAL_BACKGROUND_COLOR
        painter.fillRect(option.rect, background)
        text_rect = style.subElementRect(
            QStyle.SubElement.SE_ItemViewItemText, clean, clean.widget
        ).adjusted(8, 0, -8, 0)
        color = (
            self.SELECTED_TEXT_COLOR
            if clean.state & QStyle.StateFlag.State_Selected
            else self.NORMAL_TEXT_COLOR
        )
        painter.save()
        painter.setPen(color)
        normal_font = clean.font
        normal_font.setBold(False)
        painter.setFont(normal_font)
        typed_part, suggested_part = self.completion_parts(
            name, self.query_provider()
        )
        painter.drawText(
            text_rect,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            typed_part,
        )
        prefix_width = painter.fontMetrics().horizontalAdvance(typed_part)
        bold_font = clean.font
        bold_font.setBold(True)
        painter.setFont(bold_font)
        remaining_rect = text_rect.adjusted(prefix_width, 0, 0, 0)
        painter.drawText(
            remaining_rect,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            suggested_part,
        )
        painter.restore()


class ProductSuggestionEditor(TableCellEditor):
    suggestion_accepted = Signal(object)

    def __init__(
        self, repository: ProductRepository, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.repository = repository
        self._suggestions: list[ProductNameSuggestion] = []
        self._suggestion_model = QStandardItemModel(self)
        self.completer = QCompleter(self._suggestion_model, self)
        self.completer.setWidget(self)
        self.completer.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        self.completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.completer.setMaxVisibleItems(8)
        self.completer.popup().setItemDelegate(
            ProductSuggestionDelegate(self.text, self.completer.popup())
        )
        self.completer.popup().setStyleSheet(
            """
            QListView {
                background: #ffffff;
                color: #17202a;
                border: 1px solid #9fb4c8;
                border-radius: 4px;
                outline: 0;
                padding: 2px;
            }
            QListView::item {
                background: #ffffff;
                color: #17202a;
                min-height: 28px;
                padding: 4px 8px;
            }
            QListView::item:selected {
                background: #dceeff;
                color: #0b3558;
            }
            QListView::item:hover {
                background: #edf6ff;
                color: #0b3558;
            }
            """
        )
        self.completer.popup().setMinimumWidth(440)
        self.completer.activated[QModelIndex].connect(self._activate_index)

        self._suggestion_timer = QTimer(self)
        self._suggestion_timer.setSingleShot(True)
        self._suggestion_timer.setInterval(150)
        self._suggestion_timer.timeout.connect(self._refresh_suggestions)
        self.textEdited.connect(lambda: self._suggestion_timer.start())

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Hide:
            self._suggestion_timer.stop()
            self.completer.popup().hide()
        if event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            popup = self.completer.popup()
            if popup.isVisible():
                if event.key() == Qt.Key.Key_Escape:
                    popup.hide()
                    event.accept()
                    return True
                if event.key() == Qt.Key.Key_Tab and not (
                    event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                ):
                    current = popup.currentIndex()
                    if current.isValid():
                        self._activate_index(current)
                        event.accept()
                        return True
        return super().event(event)

    def _refresh_suggestions(self, force_all: bool = False) -> None:
        query = self.text().strip()
        try:
            if force_all or len(normalize_product_text(query)) < 2:
                products = self.repository.list_all(limit=32)
            else:
                products = self.repository.suggest_products(query, limit=32)
        except Exception:
            self.completer.popup().hide()
            return
        grouped: dict[str, list[Product]] = {}
        order: list[str] = []
        for product in products:
            key = normalize_product_text(product.name)
            if key not in grouped:
                grouped[key] = []
                order.append(key)
            grouped[key].append(product)
        self._suggestions = [
            ProductNameSuggestion(grouped[key][0].name, tuple(grouped[key]))
            for key in order[:8]
        ]
        self._suggestion_model.clear()
        for suggestion in self._suggestions:
            item = QStandardItem(suggestion.name)
            item.setEditable(False)
            item.setData(suggestion, Qt.ItemDataRole.UserRole)
            self._suggestion_model.appendRow(item)
        if not self._suggestions:
            self.completer.popup().hide()
            return
        self.completer.complete()
        first = self._suggestion_model.index(0, 0)
        self.completer.popup().setCurrentIndex(first)

    def show_suggestions(self) -> None:
        self._suggestion_timer.stop()
        self._refresh_suggestions(force_all=False)

    def _activate_index(self, index: QModelIndex) -> None:
        suggestion = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(suggestion, ProductNameSuggestion):
            return
        self.completer.popup().hide()
        self.suggestion_accepted.emit(suggestion)

    def accept_current_suggestion(self) -> bool:
        current = self.completer.popup().currentIndex()
        if not current.isValid():
            return False
        self._activate_index(current)
        return True


class SelectAllDelegate(QStyledItemDelegate):
    CURRENT_CELL_COLOR = QColor("#1976b9")

    def __init__(
        self,
        product_repository: ProductRepository | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.product_repository = product_repository

    def eventFilter(self, watched: object, event: QEvent) -> bool:
        if isinstance(watched, TableCellEditor) and event.type() == QEvent.Type.KeyPress:
            key_event = event if isinstance(event, QKeyEvent) else None
            if key_event is not None:
                if (
                    isinstance(watched, ProductSuggestionEditor)
                    and watched.completer.popup().isVisible()
                ):
                    if key_event.key() in (
                        Qt.Key.Key_Return,
                        Qt.Key.Key_Enter,
                        Qt.Key.Key_Tab,
                    ) and not (
                        key_event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                    ):
                        if watched.accept_current_suggestion():
                            key_event.accept()
                            return True
                    if key_event.key() == Qt.Key.Key_Escape:
                        watched.completer.popup().hide()
                        key_event.accept()
                        return True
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
        is_description = index.column() == InvoiceTableModel.column_for_key("description")
        if is_description and self.product_repository is not None:
            editor = ProductSuggestionEditor(self.product_repository, parent)
            editor.suggestion_accepted.connect(
                lambda suggestion, active_editor=editor, row=index.row(): self._apply_suggestion(
                    active_editor, row, suggestion
                )
            )
        else:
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

    def _apply_suggestion(
        self,
        editor: ProductSuggestionEditor,
        row: int,
        suggestion: ProductNameSuggestion,
    ) -> None:
        table = self.parent()
        if not isinstance(table, QTableView):
            return
        products = list(suggestion.products)
        if len(products) == 1:
            product = products[0]
        else:
            labels = [
                f"{item.unit or '—'} • {item.unit_price or 'chưa có giá'} • {item.code}"
                for item in products
            ]
            selected, accepted = QInputDialog.getItem(
                table,
                "Chọn đúng sản phẩm",
                f"“{suggestion.name}” có nhiều lựa chọn:",
                labels,
                0,
                False,
            )
            if not accepted:
                return
            product = products[labels.index(selected)]
        editor.blockSignals(True)
        editor.setText(product.name)
        editor.blockSignals(False)
        self.closeEditor.emit(editor, QAbstractItemDelegate.EndEditHint.NoHint)
        model = table.model()
        if not isinstance(model, InvoiceTableModel):
            return
        if model.apply_product(row, product):
            quantity = model.index(row, model.column_for_key("actual_quantity"))
            table.setCurrentIndex(quantity)
            table.scrollTo(quantity, QAbstractItemView.ScrollHint.EnsureVisible)
            table.setFocus()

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
        if bool(editor.property("confirmRow")) and hasattr(table, "confirm_row_at"):
            editor.setProperty("confirmRow", False)
            table.confirm_row_at(current_row)  # type: ignore[attr-defined]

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
    row_confirmed = Signal(int)

    def __init__(
        self,
        product_repository: ProductRepository | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.product_repository = product_repository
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
        self.setItemDelegate(SelectAllDelegate(product_repository, self))
        self.verticalHeader().setVisible(False)
        self.horizontalHeader().setMinimumHeight(76)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.horizontalHeader().setStretchLastSection(True)
        self.setWordWrap(True)
        # Tự co các cột cho vừa khung khi màn hình nhỏ; người dùng kéo cột
        # bằng tay thì không tự chỉnh nữa.
        self._auto_fitting = False
        self._user_resized_columns = False
        self._layout_mode = "auto"
        self.horizontalHeader().sectionResized.connect(self._on_section_resized)
        self.viewport().installEventFilter(self)

    def apply_default_column_widths(self) -> None:
        self._user_resized_columns = False
        self._fit_columns()

    def set_layout_mode(self, mode: str) -> None:
        """auto: tự co theo khung · compact: luôn gọn · full: luôn độ rộng mặc định."""
        self._layout_mode = mode
        self.apply_default_column_widths()

    def eventFilter(self, watched: object, event: QEvent) -> bool:
        if watched is self.viewport() and event.type() == QEvent.Type.Resize:
            QTimer.singleShot(0, self._fit_columns)
        return super().eventFilter(watched, event)

    def _on_section_resized(self, *_args: object) -> None:
        if self._auto_fitting:
            return
        header = self.horizontalHeader()
        dragging = bool(QApplication.mouseButtons() & Qt.MouseButton.LeftButton)
        if dragging and header.underMouse():
            self._user_resized_columns = True

    def _fit_columns(self) -> None:
        if self._user_resized_columns:
            return
        base = [column.width for column in INVOICE_COLUMNS]
        shrinkable = [
            max(0, column.width - column.min_width) for column in INVOICE_COLUMNS
        ]
        # Chưa hiển thị thì kích thước khung chưa thật: giữ độ rộng mặc định.
        available = self.viewport().width() if self.isVisible() else sum(base)
        if available <= 0:
            return
        excess = sum(base) - available
        if self._layout_mode == "full":
            excess = 0
        ratio = 0.0
        if self._layout_mode == "compact":
            ratio = 1.0
        elif excess > 0 and sum(shrinkable) > 0:
            ratio = min(1.0, excess / sum(shrinkable))
        widths = [round(width - room * ratio) for width, room in zip(base, shrinkable)]
        description = next(
            i for i, column in enumerate(INVOICE_COLUMNS) if column.key == "description"
        )
        if self._layout_mode == "compact" and available > sum(widths):
            # Bảng gọn nhưng còn chỗ thừa: dành cho cột tên.
            widths[description] += available - sum(widths)
        elif self._layout_mode != "full" and excess > 0 and ratio < 1.0:
            # Làm tròn có thể lệch 1-2px làm hiện thanh cuộn ngang: cột tên bù lại.
            widths[description] -= sum(widths) - available
        self._auto_fitting = True
        try:
            for index, width in enumerate(widths):
                if self.columnWidth(index) != width:
                    self.setColumnWidth(index, width)
            if self._layout_mode == "compact":
                compact = True
            elif self._layout_mode == "full":
                compact = False
            else:
                compact = widths[description] < INVOICE_COLUMNS[description].width - 20
            model = self.model()
            if isinstance(model, InvoiceTableModel):
                model.set_compact_headers(compact)
            self.horizontalHeader().setMinimumHeight(52 if compact else 76)
        finally:
            self._auto_fitting = False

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
            current = self.currentIndex()
            if current.isValid():
                self.confirm_row_at(current.row())
            direction = -1 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
            target = self._vertical_target(direction)
            if target.isValid():
                self.setCurrentIndex(target)
                self.scrollTo(target, QAbstractItemView.ScrollHint.EnsureVisible)
            return
        if event.key() == Qt.Key.Key_Insert:
            current = self.currentIndex()
            insert_row = current.row() if current.isValid() else 0
            self._insert_row_at(insert_row)
            event.accept()
            return
        if (
            event.key() == Qt.Key.Key_D
            and event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            self._duplicate_current_row()
            event.accept()
            return
        super().keyPressEvent(event)

    def _confirm_product_at_row(self, row: int) -> bool:
        model = self.model()
        if (
            not isinstance(model, InvoiceTableModel)
            or self.product_repository is None
        ):
            return False
        item = model.item_at(row)
        if item is None or item.product_id is None:
            return False
        product = self.product_repository.get(item.product_id)
        if product is None:
            return False
        return model.confirm_product(row, product)

    def confirm_row_at(self, row: int) -> bool:
        self._confirm_product_at_row(row)
        model = self.model()
        if not isinstance(model, InvoiceTableModel) or not model.confirm_row(row):
            return False
        self.row_confirmed.emit(row)
        return True

    def _duplicate_current_row(self) -> None:
        model = self.model()
        current = self.currentIndex()
        if model is None or not current.isValid():
            return
        if not hasattr(model, "duplicate_row"):
            return
        new_row = model.duplicate_row(current.row())  # type: ignore[attr-defined]
        if new_row is not None:
            target = model.index(new_row, current.column())
            self.setCurrentIndex(target)
            self.scrollTo(target, QAbstractItemView.ScrollHint.EnsureVisible)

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
            if isinstance(editor, ProductSuggestionEditor):
                editor.show_suggestions()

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
    product_lookup_requested = Signal()
    confirmation_requested = Signal()

    def __init__(
        self,
        product_repository: ProductRepository | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("tablePanel")
        self._compact_header = False
        self._layout_mode = "auto"
        self.title = QLabel("Bảng phiếu xuất kho")
        self.title.setObjectName("panelTitle")
        self.unconfirmed_count = QLabel(self)
        self.unconfirmed_count.setObjectName("unconfirmedRowCount")
        self.lookup_button = QPushButton("Tra sản phẩm…")
        self.lookup_button.setObjectName("subtleButton")
        self.lookup_button.clicked.connect(self.product_lookup_requested.emit)
        self.confirm_button = QPushButton("XÁC NHẬN")
        self.confirm_button.setObjectName("confirmButton")
        self.confirm_button.clicked.connect(self.confirmation_requested.emit)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        header.addWidget(self.title)
        header.addWidget(self.unconfirmed_count)
        header.addStretch(1)
        header.addWidget(self.lookup_button)
        header.addWidget(self.confirm_button)
        self.review_status = QLabel("Tự kiểm tra sau khi nhập", self)
        self.review_status.setObjectName("mutedText")
        self.review_status.setToolTip(
            "Khớp sản phẩm và đối soát được chạy tự động ở nền."
        )
        self.review_status.hide()

        self.model = InvoiceTableModel(self)
        self.model.content_changed.connect(self.changed)
        self.model.content_changed.connect(self._update_unconfirmed_count)
        self.model.confirmation_changed.connect(self._update_unconfirmed_count)
        self.table = InvoiceTableView(product_repository, self)
        self.table.setModel(self.model)
        self.table.row_confirmed.connect(self._on_row_confirmed)
        self.table.apply_default_column_widths()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 16, 14, 14)
        layout.addLayout(header)
        layout.addSpacing(8)
        layout.addWidget(self.table, 1)
        self.setEnabled(False)
        self._update_unconfirmed_count()

    def set_invoice_items(
        self,
        invoice_id: str | None,
        items: list[InvoiceItem],
        image_id: str = "",
        *,
        confirmed: bool = False,
    ) -> None:
        self.setEnabled(invoice_id is not None)
        self.model.load_items(invoice_id or "", items, image_id=image_id)
        if confirmed:
            self.model.confirm_all_rows()
        self._update_unconfirmed_count()

    def invoice_items(self) -> list[InvoiceItem]:
        return self.model.editable_items()

    def create_draft(self) -> InvoiceTableDraft:
        return self.model.create_draft(self.review_status.text())

    def restore_draft(
        self,
        invoice_id: str,
        image_id: str,
        draft: InvoiceTableDraft,
        *,
        confirmed: bool = False,
    ) -> None:
        self.setEnabled(True)
        self.model.restore_draft(invoice_id, image_id, draft)
        if confirmed:
            self.model.confirm_all_rows()
        self.review_status.setText(draft.review_status)
        self._update_unconfirmed_count()

    def content_rows(self) -> list[tuple[int, InvoiceItem]]:
        """Snapshot (chỉ số dòng, bản sao item) cho khớp sản phẩm/đối soát."""
        return self.model.content_rows()

    def has_replaceable_content(self) -> bool:
        """Bảng còn dữ liệu hoặc lịch sử hoàn tác sẽ mất nếu bị thay thế."""
        return self.model.has_replaceable_content()

    def focus_first_cell(self) -> None:
        index = self.model.index(0, self.model.column_for_key("description"))
        self.table.setCurrentIndex(index)
        self.table.setFocus()

    def apply_ocr_rows(self, rows: list[dict[str, object]]) -> None:
        self.model.apply_structured_rows(rows)

    def apply_product(self, product: Product) -> bool:
        current = self.table.currentIndex()
        row = current.row() if current.isValid() else 0
        applied = self.model.apply_product(row, product)
        if applied:
            quantity = self.model.index(row, self.model.column_for_key("actual_quantity"))
            self.table.setCurrentIndex(quantity)
            self.table.scrollTo(quantity, QAbstractItemView.ScrollHint.EnsureVisible)
            self.table.setFocus()
        return applied

    def _on_row_confirmed(self, _row: int) -> None:
        if self.model.all_content_rows_confirmed():
            self.confirmation_requested.emit()

    def confirm_all_rows(self) -> bool:
        confirmed = self.model.confirm_all_rows()
        self._update_unconfirmed_count()
        return confirmed

    def set_layout_mode(self, mode: str) -> None:
        self._layout_mode = mode
        self.table.set_layout_mode(mode)
        self._update_header_compactness()

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)
        self._update_header_compactness()

    def _update_header_compactness(self) -> None:
        # Khung hẹp (màn hình nhỏ): rút gọn chữ ở hàng đầu để không bị cắt nút.
        if self._layout_mode == "compact":
            compact = True
        elif self._layout_mode == "full":
            compact = False
        else:
            compact = self.width() < 600
        if compact == self._compact_header:
            return
        self._compact_header = compact
        self.title.setText("Phiếu xuất kho" if compact else "Bảng phiếu xuất kho")
        self.lookup_button.setText("Tra SP…" if compact else "Tra sản phẩm…")
        margins = (8, 12, 8, 8) if compact else (14, 16, 14, 14)
        self.layout().setContentsMargins(*margins)
        self._update_unconfirmed_count()

    def _update_unconfirmed_count(self) -> None:
        count = self.model.unconfirmed_content_row_count()
        confirmed = self.model.all_content_rows_confirmed()
        pending = f"{count} chưa xác nhận" if self._compact_header else f"{count} dòng chưa xác nhận"
        self.unconfirmed_count.setText("Đã xác nhận" if confirmed else pending)
        if self.unconfirmed_count.property("confirmed") != confirmed:
            self.unconfirmed_count.setProperty("confirmed", confirmed)
            self.unconfirmed_count.style().unpolish(self.unconfirmed_count)
            self.unconfirmed_count.style().polish(self.unconfirmed_count)

    def current_item(self) -> InvoiceItem | None:
        current = self.table.currentIndex()
        row = current.row() if current.isValid() else 0
        return self.model.item_at(row)

    def show_review_feedback(
        self,
        feedback: dict[str, RowFeedback],
        *,
        total: int,
    ) -> None:
        warnings = self.model.set_row_feedback(feedback)
        if total == 0:
            self.review_status.setText("Chưa có dữ liệu để kiểm tra")
        elif warnings:
            self.review_status.setText(f"Đã kiểm tra • {warnings} dòng cần xem lại")
        else:
            self.review_status.setText("Đã kiểm tra • Tất cả dòng hợp lệ")

    def set_review_pending(self) -> None:
        self.review_status.setText("Đang tự kiểm tra…")

    def clear_review_feedback(self) -> None:
        self.model.clear_all_feedback()
        self.review_status.setText("Tự kiểm tra sau khi nhập")

    def alias_learning_candidates(self) -> list[InvoiceItem]:
        return self.model.alias_learning_candidates()
