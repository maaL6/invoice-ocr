from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QInputDialog,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.database.product_repository import ProductRepository
from app.domain.product import Product, ProductImportPreview
from app.services.product_excel_service import ProductExcelService
from app.ui.screen_fit import fit_to_screen


def _money(value: str) -> str:
    try:
        number = Decimal(value)
    except (InvalidOperation, ValueError):
        return value
    return f"{number:,.0f}".replace(",", ".")


class ProductImportPreviewDialog(QDialog):
    def __init__(self, preview: ProductImportPreview, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.preview = preview
        self.setWindowTitle("Xem trước nhập danh mục")
        fit_to_screen(self, 1180, 720)

        summary = QLabel(
            f"Sheet: {preview.sheet_name}  •  {len(preview.rows)} sản phẩm hợp lệ  •  "
            f"{len(preview.skipped_rows)} dòng cần bỏ qua"
        )
        summary.setObjectName("panelTitle")
        source = QLabel(preview.source_path)
        source.setObjectName("mutedText")
        source.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        messages: list[str] = list(preview.warnings)
        if preview.skipped_rows:
            examples = ", ".join(str(row) for row, _ in preview.skipped_rows[:8])
            messages.append(f"Các dòng bị bỏ qua đầu tiên: {examples}.")
        warning = QLabel("\n".join(messages) if messages else "Không phát hiện cảnh báo cấu trúc.")
        warning.setObjectName("importWarning" if messages else "importSuccess")
        warning.setWordWrap(True)

        self.table = QTableWidget(len(preview.rows), 8)
        self.table.setHorizontalHeaderLabels(
            ["Dòng", "Nhóm", "Tên sản phẩm", "ĐVT", "Xuất xứ", "Quy cách", "Đơn giá", "Ghi chú"]
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        for row_index, product in enumerate(preview.rows):
            values = (
                str(product.source_row),
                product.category,
                product.name,
                product.unit,
                product.origin,
                product.specification,
                _money(product.unit_price),
                product.notes,
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column in (0, 6):
                    item.setTextAlignment(int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
                self.table.setItem(row_index, column, item)
        self.table.setColumnWidth(0, 58)
        self.table.setColumnWidth(1, 210)
        self.table.setColumnWidth(2, 245)
        self.table.setColumnWidth(3, 65)
        self.table.setColumnWidth(4, 90)
        self.table.setColumnWidth(5, 250)
        self.table.setColumnWidth(6, 100)
        self.table.horizontalHeader().setStretchLastSection(True)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(
            f"Nhập {len(preview.rows)} sản phẩm"
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(summary)
        layout.addWidget(source)
        layout.addWidget(warning)
        layout.addWidget(self.table, 1)
        layout.addWidget(buttons)


class ProductCatalogDialog(QDialog):
    # Phát sau khi nhập Excel thành công: cửa sổ mở dialog phải nạp lại
    # cache ProductMatcher (danh mục trong RAM đã lỗi thời).
    catalog_changed = Signal(bool)

    def __init__(
        self,
        repository: ProductRepository,
        *,
        select_mode: bool = False,
        catalog_name: str = "",
        prepare_import: Callable[[], bool] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.repository = repository
        self.select_mode = select_mode
        self.prepare_import = prepare_import
        self.excel_service = ProductExcelService()
        self._products: list[Product] = []
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(180)
        self._search_timer.timeout.connect(self.refresh)

        title = "Chọn sản phẩm" if select_mode else "Danh mục sản phẩm"
        if catalog_name.strip():
            title = f"{title} — {catalog_name.strip()}"
        self.setWindowTitle(title)
        fit_to_screen(self, 1120, 578)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Tìm theo tên sản phẩm — có thể gõ không dấu…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda: self._search_timer.start())

        self.import_button = QPushButton("Nhập từ Excel…")
        self.import_button.clicked.connect(self.import_excel)
        search_row = QHBoxLayout()
        search_row.addWidget(self.search, 1)
        search_row.addWidget(self.import_button)

        self.count_label = QLabel()
        self.count_label.setObjectName("mutedText")
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["Mã nội bộ", "Tên sản phẩm", "Nhóm", "ĐVT", "Xuất xứ", "Quy cách", "Đơn giá"]
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.doubleClicked.connect(self._accept_if_selecting)
        self.table.setColumnWidth(0, 110)
        self.table.setColumnWidth(1, 255)
        self.table.setColumnWidth(2, 200)
        self.table.setColumnWidth(3, 60)
        self.table.setColumnWidth(4, 90)
        self.table.setColumnWidth(5, 250)
        self.table.horizontalHeader().setStretchLastSection(True)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("Đóng")
        if select_mode:
            self.select_button = buttons.addButton("Dùng sản phẩm đã chọn", QDialogButtonBox.ButtonRole.AcceptRole)
            self.select_button.clicked.connect(self._accept_selected)
        else:
            self.select_button = None

        layout = QVBoxLayout(self)
        layout.addLayout(search_row)
        layout.addWidget(self.count_label)
        layout.addWidget(self.table, 1)
        layout.addWidget(buttons)
        self.refresh()
        self.search.setFocus()

    def refresh(self) -> None:
        self._products = self.repository.list_all(self.search.text(), limit=1000)
        total = self.repository.count()
        self.count_label.setText(
            f"Hiển thị {len(self._products)} / {total} sản phẩm"
            + (" • Enter hoặc nhấp đúp để chọn" if self.select_mode else "")
        )
        self.table.setRowCount(len(self._products))
        for row, product in enumerate(self._products):
            values = (
                product.code,
                product.name,
                product.category,
                product.unit,
                product.origin,
                product.specification,
                _money(product.unit_price),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 6:
                    item.setTextAlignment(int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
                self.table.setItem(row, column, item)
        if self._products:
            self.table.selectRow(0)

    def selected_product(self) -> Product | None:
        row = self.table.currentRow()
        return self._products[row] if 0 <= row < len(self._products) else None

    def import_excel(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn bảng giá Excel",
            "",
            "Excel (*.xlsx *.xlsm);;Tất cả file (*)",
        )
        if not path:
            return
        try:
            sheet_names = self.excel_service.sheet_names(Path(path))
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
            preview = self.excel_service.preview(Path(path), selected_sheet)
        except Exception as error:
            QMessageBox.critical(self, "Không thể đọc Excel", str(error))
            return
        preview_dialog = ProductImportPreviewDialog(preview, self)
        if preview_dialog.exec() != QDialog.DialogCode.Accepted:
            return
        replace_catalog = False
        if self.repository.count() > 0:
            mode_dialog = QMessageBox(self)
            mode_dialog.setWindowTitle("Cập nhật báo giá hồ sơ")
            mode_dialog.setIcon(QMessageBox.Icon.Question)
            mode_dialog.setText(
                "Hồ sơ đã có báo giá.\n\n"
                "Thay thế sẽ xóa toàn bộ danh mục hiện tại rồi nhập lại file mới.\n"
                "Gộp/cập nhật sẽ giữ lại các sản phẩm cũ."
            )
            replace_button = mode_dialog.addButton(
                "Thay thế", QMessageBox.ButtonRole.AcceptRole
            )
            merge_button = mode_dialog.addButton(
                "Gộp/cập nhật", QMessageBox.ButtonRole.ActionRole
            )
            cancel_button = mode_dialog.addButton(QMessageBox.StandardButton.Cancel)
            mode_dialog.setDefaultButton(merge_button)
            mode_dialog.exec()
            clicked = mode_dialog.clickedButton()
            if clicked is cancel_button or clicked is None:
                return
            replace_catalog = clicked is replace_button
        if self.prepare_import is not None and not self.prepare_import():
            return
        try:
            result = self.repository.import_rows(
                preview.rows,
                source_path=preview.source_path,
                sheet_name=preview.sheet_name,
                replace_catalog=replace_catalog,
            )
        except Exception as error:
            QMessageBox.critical(self, "Không thể nhập danh mục", str(error))
            return
        self.refresh()
        self.catalog_changed.emit(replace_catalog)
        QMessageBox.information(
            self,
            "Đã nhập danh mục",
            f"Tạo mới: {result.created}\n"
            f"Cập nhật: {result.updated}\n"
            f"Không thay đổi: {result.unchanged}\n"
            f"Mốc giá mới: {result.price_changes}\n"
            f"Đã xóa khi thay thế: {result.removed}\n"
            f"Dòng hóa đơn đã cập nhật giá: {result.repriced}",
        )

    def _accept_if_selecting(self) -> None:
        if self.select_mode:
            self._accept_selected()

    def _accept_selected(self) -> None:
        if self.selected_product() is None:
            QMessageBox.information(self, "Chưa chọn sản phẩm", "Hãy chọn một sản phẩm trong danh mục.")
            return
        self.accept()
