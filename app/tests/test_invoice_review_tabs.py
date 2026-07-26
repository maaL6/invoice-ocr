from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QLineEdit  # noqa: E402

import app.ui.main_window as main_window_module  # noqa: E402
from app.database.connection import Database  # noqa: E402
from app.database.repositories import InvoiceRepository  # noqa: E402
from app.domain.product import ProductImportRow  # noqa: E402
from app.services.image_service import ImageService  # noqa: E402
from app.services.product_matcher import MATCH_OK  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402


class _FakeSignal:
    """Thế chỗ Signal của dialog giả: chỉ cần chấp nhận connect()."""

    def connect(self, *_args: object) -> None:
        return None


class InvoiceReviewTabsTest(unittest.TestCase):
    """Hai tab Khớp sản phẩm / Đối soát trong luồng hồ sơ của MainWindow."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.database = Database(root / "test.sqlite3")
        self.database.initialize()
        self.repository = InvoiceRepository(self.database)
        service = ImageService(root / "data", self.repository)
        self.window = MainWindow(self.repository, service, data_dir=root)
        self.window.product_repository.import_rows(
            [
                ProductImportRow(1, "Giấy A4", unit="Ram", unit_price="70000"),
                ProductImportRow(2, "Bút bi xanh", unit="Cái", unit_price="5000"),
            ],
            source_path="bang-gia.xlsx",
            sheet_name="Bảng giá",
        )

    def tearDown(self) -> None:
        self._wait_for_background()
        self.window._review_timer.stop()
        self.window.dirty = False
        self.window.close()
        self.window.deleteLater()
        self.temp_dir.cleanup()

    def _wait_for_background(self) -> None:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.app.processEvents()
            if not self.window._background_tasks:
                return
            time.sleep(0.01)
        self.fail("Tác vụ nền không hoàn tất trong thời gian kiểm thử.")

    def _run_review_sync(self) -> None:
        """Ép chạy một lượt khớp + đối soát trọn vẹn thay cho debounce."""
        self.window._review_timer.stop()
        self.window._run_review_refresh()
        self._wait_for_background()
        self.app.processEvents()

    def _set_row(
        self, row: int, description: str, quantity: str = "", unit_price: str = ""
    ) -> None:
        model = self.window.editor.model
        model.setData(
            model.index(row, model.column_for_key("description")), description
        )
        if quantity:
            model.setData(
                model.index(row, model.column_for_key("actual_quantity")), quantity
            )
        if unit_price:
            model.setData(
                model.index(row, model.column_for_key("unit_price")), unit_price
            )

    def test_review_tables_show_rows_statuses_and_tab_warning_counts(self) -> None:
        self.window._create_invoice()
        self._set_row(0, "Giấy A4", "2", "70000")
        self._set_row(1, "Máy khoan bê tông XYZ", "1", "9999")

        self._run_review_sync()

        panel = self.window.review_panel
        self.assertEqual(2, panel.match_table.rowCount())
        self.assertEqual(2, panel.audit_table.rowCount())
        self.assertEqual("OK", panel.match_table.item(0, 7).text())
        self.assertEqual("CHƯA KHỚP", panel.match_table.item(1, 7).text())
        self.assertEqual("OK", panel.audit_table.item(0, 8).text())
        self.assertEqual("CHƯA KHỚP", panel.audit_table.item(1, 8).text())
        self.assertEqual((1, 1), panel.warning_counts())
        self.assertEqual("Khớp sản phẩm (1)", self.window.data_tabs.tabText(1))
        self.assertEqual("Đối soát (1)", self.window.data_tabs.tabText(2))
        # Ánh xạ dòng khớp ↔ dòng bảng nhập liệu.
        self.assertEqual([0, 1], self.window._review_row_map)

    def test_confirm_suggestion_learns_alias_and_fills_entry_row(self) -> None:
        self.window._create_invoice()
        self._set_row(0, "Giấy trắng A4", "3", "70000")
        self._run_review_sync()

        match = self.window._review_matches[0]
        self.assertIsNotNone(match.product)

        self.window._confirm_match_suggestion(0)
        self._wait_for_background()

        # Alias được ghi vào repository qua vòng tự học.
        with self.database.connect() as connection:
            aliases = [
                str(row["alias_text"])
                for row in connection.execute(
                    "SELECT alias_text FROM product_aliases WHERE source = 'ocr_confirmed'"
                ).fetchall()
            ]
        self.assertIn("Giấy trắng A4", aliases)

        # Dòng bảng nhập liệu được điền đủ mã/đơn vị/giá và giữ product_id.
        product = next(
            item
            for item in self.window.product_repository.list_all()
            if item.name == "Giấy A4"
        )
        row = self.window.editor.invoice_items()[0]
        self.assertEqual(product.id, row.product_id)
        self.assertEqual(product.code, row.product_code)
        self.assertEqual("Ram", row.unit)
        self.assertEqual("70000", row.unit_price)
        self.assertEqual("210000", row.amount)
        self.assertTrue(self.window.dirty)

        # Lần khớp sau cùng câu chữ đó phải trúng alias đã học (EXACT).
        rematch = self.window.product_matcher.match_item("giấy trắng a4")
        self.assertEqual(MATCH_OK, rematch.status)
        self.assertTrue(rematch.match_type.startswith("EXACT_ALIAS"))
        self.assertEqual(product.id, rematch.product.id)  # type: ignore[union-attr]

    def test_switching_invoice_discards_stale_worker_results(self) -> None:
        self.window._create_invoice()
        self._set_row(0, "Giấy A4", "2", "70000")

        captured: list[tuple] = []
        original = self.window._start_background
        self.window._start_background = (  # type: ignore[method-assign]
            lambda work, succeeded, failed: captured.append((work, succeeded, failed))
        )
        try:
            self.window._review_timer.stop()
            self.window._run_review_refresh()
            self.assertEqual(1, len(captured))
            work, succeeded, _failed = captured[0]
            result = work()
            # Đổi hồ sơ trong lúc "worker" còn chạy rồi mới trả kết quả.
            self.window.dirty = False
            self.window._create_invoice()
            succeeded(result)
        finally:
            self.window._start_background = original  # type: ignore[method-assign]

        panel = self.window.review_panel
        self.assertEqual(0, panel.match_table.rowCount())
        self.assertEqual(0, panel.audit_table.rowCount())
        self.assertEqual([], self.window._review_matches)
        self.assertEqual("Khớp sản phẩm", self.window.data_tabs.tabText(1))
        self.assertEqual("Đối soát", self.window.data_tabs.tabText(2))

    def test_invoice_without_content_rows_clears_review_tabs(self) -> None:
        self.window._create_invoice()
        self._set_row(0, "Giấy A4", "2", "70000")
        self._run_review_sync()
        panel = self.window.review_panel
        self.assertEqual(1, panel.match_table.rowCount())
        # Không có cảnh báo thì tiêu đề tab không kèm số đếm.
        self.assertEqual("Khớp sản phẩm", self.window.data_tabs.tabText(1))
        self.assertEqual("Đối soát", self.window.data_tabs.tabText(2))

        self.window.editor.set_invoice_items(self.window.current_invoice.id, [])
        self._run_review_sync()

        self.assertEqual(0, panel.match_table.rowCount())
        self.assertEqual(0, panel.audit_table.rowCount())
        self.assertEqual((0, 0), panel.warning_counts())
        self.assertEqual("Khớp sản phẩm", self.window.data_tabs.tabText(1))
        self.assertEqual("Đối soát", self.window.data_tabs.tabText(2))

    def _product(self, name: str):
        return next(
            item
            for item in self.window.product_repository.list_all()
            if item.name == name
        )

    def _learned_aliases(self) -> list[str]:
        with self.database.connect() as connection:
            return [
                str(row["alias_text"])
                for row in connection.execute(
                    "SELECT alias_text FROM product_aliases WHERE source = 'ocr_confirmed'"
                ).fetchall()
            ]

    def test_confirm_after_deleting_row_applies_to_surviving_row(self) -> None:
        """Xóa dòng làm bảng dồn chỉ số: xác nhận phải tìm lại dòng theo danh tính."""
        self.window._create_invoice()
        self._set_row(0, "May khoan be tong XYZ", "1", "9999")
        self._set_row(1, "But bi xanh", "1", "5000")
        self._set_row(2, "Giấy A4", "2", "70000")
        self._run_review_sync()
        self.assertEqual([0, 1, 2], self.window._review_row_map)

        # Xóa dòng đầu qua model (như menu chuột phải): debounce 400ms chưa
        # nổ nên bộ kết quả cũ (match_row=2 ↔ table_row=2) vẫn đang hiển thị.
        self.window.editor.model.remove_rows_by_index([0])
        self.window._confirm_match_suggestion(2)
        self._wait_for_background()

        product = self._product("Giấy A4")
        items = self.window.editor.model._items
        # Dòng "Giấy A4" nay nằm ở index 1 và phải nhận đúng sản phẩm.
        self.assertEqual(product.id, items[1].product_id)
        self.assertEqual("Giấy A4", items[1].description)
        # Dòng ở index 2 (trước là dòng trống kế tiếp) không được ghi đè.
        self.assertIsNone(items[2].product_id)
        self.assertEqual("", items[2].description)

    def test_stale_confirm_after_ocr_replaced_table_does_not_overwrite(self) -> None:
        """Bảng bị OCR thay mới: chỉ học alias đã chụp, không điền nhầm dòng mới."""
        self.window._create_invoice()
        self._set_row(0, "May khoan be tong ABC", "1", "9999")
        self._run_review_sync()

        # OCR nền áp bảng mới (item id mới) trong lúc kết quả cũ còn hiển thị.
        self.window.editor.apply_ocr_rows(
            [{"description": "But bi xanh", "actual_quantity": "1", "unit_price": "5000"}]
        )
        product = self._product("Giấy A4")
        self.window._learn_review_match(0, product)
        self._wait_for_background()

        # Alias học được là raw_text của snapshot, không phải dòng mới.
        aliases = self._learned_aliases()
        self.assertIn("May khoan be tong ABC", aliases)
        self.assertNotIn("But bi xanh", aliases)
        # Dòng "But bi xanh" của bảng mới không bị ghi đè thành Giấy A4.
        first = self.window.editor.model._items[0]
        self.assertEqual("But bi xanh", first.description)
        self.assertIsNone(first.product_id)
        # Ánh xạ lỗi thời → phải hẹn giờ khớp lại cho đúng.
        self.assertTrue(self.window._review_timer.isActive())

    def test_choose_product_dialog_uses_snapshot_captured_before_exec(self) -> None:
        """Kết quả bị thay trong lúc dialog mở: học alias và điền theo dòng đã chụp."""
        self.window._create_invoice()
        self._set_row(0, "Giấy A4", "2", "70000")
        self._set_row(1, "But bi xanh", "1", "5000")
        self._run_review_sync()

        product = self._product("Bút bi xanh")
        test = self

        class _FakeChooseDialog:
            """Dialog chọn giả: trong exec() bảng đổi và lượt khớp mới hoàn tất."""

            def __init__(
                self, repository, *, select_mode: bool = False, parent=None
            ) -> None:
                self.search = QLineEdit(parent)
                self.catalog_changed = _FakeSignal()

            def refresh(self) -> None:
                return None

            def exec(self) -> int:
                model = test.window.editor.model
                model.insert_blank_rows(1, 1)
                model.setData(
                    model.index(1, model.column_for_key("description")),
                    "Dong moi chen",
                )
                # Lượt khớp mới thay _review_matches/_review_items: chỉ số 1
                # bây giờ trỏ vào "Dong moi chen" chứ không còn "But bi xanh".
                test._run_review_sync()
                return QDialog.DialogCode.Accepted

            def selected_product(self):
                return product

        with mock.patch.object(
            main_window_module, "ProductCatalogDialog", _FakeChooseDialog
        ):
            self.window._choose_product_for_match(1)
        self._wait_for_background()

        # Học đúng alias đã chụp trước exec(), không học dòng chen vào.
        aliases = self._learned_aliases()
        self.assertIn("But bi xanh", aliases)
        self.assertNotIn("Dong moi chen", aliases)
        items = self.window.editor.model._items
        # Dòng "But bi xanh" (nay ở index 2) nhận sản phẩm; dòng chen giữ nguyên.
        self.assertEqual(product.id, items[2].product_id)
        self.assertEqual("Dong moi chen", items[1].description)
        self.assertIsNone(items[1].product_id)

    def test_catalog_changed_reloads_matcher_cache_and_reschedules_match(self) -> None:
        """Nhập danh mục Excel xong hai tab phải khớp lại trên danh mục mới."""
        self.window._create_invoice()
        self._set_row(0, "Bàn phím cơ học 87 phím", "1", "150000")
        self._run_review_sync()
        panel = self.window.review_panel
        self.assertEqual("CHƯA KHỚP", panel.match_table.item(0, 7).text())

        count_before = self.window.product_matcher.product_count
        self.window.product_repository.import_rows(
            [
                ProductImportRow(
                    1, "Bàn phím cơ học 87 phím", unit="Cái", unit_price="150000"
                )
            ],
            source_path="bang-gia-bo-sung.xlsx",
            sheet_name="Bảng giá",
        )
        # Handler được nối vào catalog_changed của mọi dialog danh mục và
        # cửa sổ lô: phải nạp lại cache ngay và hẹn giờ khớp lại.
        self.window._on_catalog_changed()

        self.assertEqual(count_before + 1, self.window.product_matcher.product_count)
        self.assertTrue(self.window._review_timer.isActive())
        self._run_review_sync()
        self.assertEqual("OK", panel.match_table.item(0, 7).text())
        self.assertEqual("Khớp sản phẩm", self.window.data_tabs.tabText(1))

    def test_editing_and_opening_invoices_schedule_a_debounced_rematch(self) -> None:
        self.window._create_invoice()
        # Tạo/mở hồ sơ hẹn giờ khớp lại ngay từ đầu.
        self.assertTrue(self.window._review_timer.isActive())
        self.window._review_timer.stop()

        self._set_row(0, "Giấy A4")
        self.assertTrue(self.window._review_timer.isActive())


if __name__ == "__main__":
    unittest.main()
