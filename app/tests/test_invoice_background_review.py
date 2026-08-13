"""Kiểm thử khớp sản phẩm và đối soát nền trên bảng nhập liệu chính."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.database.connection import Database  # noqa: E402
from app.database.repositories import InvoiceRepository  # noqa: E402
from app.domain.invoice import InvoiceItem  # noqa: E402
from app.domain.product import ProductImportRow  # noqa: E402
from app.services.image_service import ImageService  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402


class InvoiceBackgroundReviewTest(unittest.TestCase):
    """Luồng chính tự khớp và đối soát ngay trên một bảng nhập liệu."""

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
        self.window._create_invoice()
        self.window.product_repository.import_rows(
            [
                ProductImportRow(1, "Giấy A4", unit="Ram", unit_price="70000"),
                ProductImportRow(2, "Bút bi xanh", unit="Cái", unit_price="5000"),
                ProductImportRow(
                    3,
                    "Phong bì trắng A4 DL100",
                    unit="Cái",
                    unit_price="1000",
                ),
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
        """Chạy tới khi lượt tự điền (nếu có) và lượt kiểm tra sau đó hoàn tất."""
        for _attempt in range(4):
            self.window._review_timer.stop()
            self.window._run_review_refresh()
            self._wait_for_background()
            self.app.processEvents()
            if not self.window._review_timer.isActive():
                return
        self.fail("Luồng tự khớp không ổn định sau bốn lượt.")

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

    def _product(self, name: str):
        return next(
            product
            for product in self.window.product_repository.list_all()
            if product.name == name
        )

    def _feedback(self, row: int) -> tuple[object, str]:
        model = self.window.editor.model
        index = model.index(row, model.column_for_key("description"))
        brush = model.data(index, Qt.ItemDataRole.BackgroundRole)
        tooltip = str(model.data(index, Qt.ItemDataRole.ToolTipRole) or "")
        return brush, tooltip

    def test_main_workspace_has_one_table_and_no_review_tabs(self) -> None:
        self.assertFalse(hasattr(self.window, "data_tabs"))
        self.assertFalse(hasattr(self.window, "review_panel"))
        self.assertEqual(3, self.window.splitter.count())
        self.assertEqual("dataWorkspace", self.window.splitter.widget(2).objectName())
        self.assertIs(self.window.editor.parentWidget(), self.window.splitter.widget(2))

    def test_exact_match_is_applied_automatically_and_audited(self) -> None:
        self._set_row(0, "Giấy A4", "2", "70000")
        model = self.window.editor.model
        selected = model.index(0, model.column_for_key("description"))
        self.window.editor.table.setCurrentIndex(selected)

        self._run_review_sync()

        product = self._product("Giấy A4")
        item = self.window.editor.invoice_items()[0]
        self.assertEqual(product.id, item.product_id)
        self.assertEqual(product.code, item.product_code)
        self.assertEqual("Ram", item.unit)
        self.assertEqual("70000", item.unit_price)
        self.assertEqual("140000", item.amount)
        brush, tooltip = self._feedback(0)
        self.assertIsNone(brush)
        self.assertEqual("", tooltip)
        self.assertIn("Tất cả dòng hợp lệ", self.window.editor.review_status.text())
        self.assertEqual(selected, self.window.editor.table.currentIndex())

    def test_manual_catalog_price_override_is_not_red_and_recalculates_amount(self) -> None:
        self._set_row(0, "Giấy A4", "2", "70000")
        self._run_review_sync()
        model = self.window.editor.model

        price = model.index(0, model.column_for_key("unit_price"))
        model.setData(price, "65000")
        self._run_review_sync()

        item = self.window.editor.invoice_items()[0]
        self.assertEqual("65000", item.unit_price)
        self.assertEqual("130000", item.amount)
        self.assertEqual(1, item.price_overridden)
        brush, tooltip = self._feedback(0)
        self.assertIsNotNone(brush)
        self.assertEqual("#fff1cc", brush.color().name())
        self.assertIn("khác giá niêm yết", tooltip)

        self.assertTrue(model.confirm_row(0))
        brush, tooltip = self._feedback(0)
        self.assertIsNone(brush)
        self.assertEqual("", tooltip)
        self.assertEqual(1, self.window.editor.invoice_items()[0].price_overridden)

    def test_catalog_price_difference_without_manual_edit_stays_yellow(self) -> None:
        product = self._product("Giấy A4")
        self.window.editor.set_invoice_items(
            self.window.current_invoice.id,
            [
                InvoiceItem(
                    id="price-from-source",
                    invoice_id=self.window.current_invoice.id,
                    image_id="",
                    line_number=1,
                    description=product.name,
                    product_code=product.code,
                    unit=product.unit,
                    actual_quantity="2",
                    unit_price="65000",
                    amount="130000",
                    product_id=product.id,
                    price_overridden=0,
                )
            ],
        )

        self._run_review_sync()

        brush, tooltip = self._feedback(0)
        self.assertIsNotNone(brush)
        self.assertEqual("#fff1cc", brush.color().name())
        self.assertIn("khác giá niêm yết", tooltip)

    def test_score_between_80_and_90_is_auto_applied_with_yellow_review(self) -> None:
        self.window.editor.apply_ocr_rows(
            [
                {
                    "description": "Giấy trắng A4",
                    "actual_quantity": "1",
                    "ocr_source_text": "Giấy trắng A4",
                }
            ]
        )

        self._run_review_sync()

        matcher = self.window.product_matcher
        self.assertEqual(50.0, matcher.warning_threshold)
        self.assertEqual(90.0, matcher.ok_threshold)
        item = self.window.editor.invoice_items()[0]
        self.assertEqual(self._product("Giấy A4").id, item.product_id)
        brush, tooltip = self._feedback(0)
        self.assertIsNotNone(brush)
        self.assertEqual("#fff1cc", brush.color().name())
        self.assertIn("Hãy kiểm tra lại sản phẩm này", tooltip)

    def test_unknown_product_is_highlighted_inline(self) -> None:
        self._set_row(0, "Máy khoan bê tông XYZ", "1", "9999")

        self._run_review_sync()

        item = self.window.editor.invoice_items()[0]
        self.assertIsNone(item.product_id)
        brush, tooltip = self._feedback(0)
        self.assertIsNotNone(brush)
        self.assertIn("Chưa tìm thấy sản phẩm", tooltip)
        self.assertIn("1 dòng cần xem lại", self.window.editor.review_status.text())

    def test_medium_match_is_auto_applied_but_stays_yellow_until_confirmed(self) -> None:
        self.window.editor.apply_ocr_rows(
            [
                {
                    "description": "Phôi trắng A4 D",
                    "actual_quantity": "1",
                    "ocr_source_text": "Phôi trắng A4 D",
                }
            ]
        )

        self._run_review_sync()

        product = self._product("Phong bì trắng A4 DL100")
        item = self.window.editor.invoice_items()[0]
        self.assertEqual(product.id, item.product_id)
        self.assertEqual(product.name, item.description)
        brush, tooltip = self._feedback(0)
        self.assertIsNotNone(brush)
        self.assertEqual("#fff1cc", brush.color().name())
        self.assertIn("Đã tự khớp ở mức cần xem lại", tooltip)
        self.assertIn("Hãy kiểm tra lại sản phẩm này", tooltip)
        self.assertIn("1 dòng cần xem lại", self.window.editor.review_status.text())
        # Tự khớp mức trung bình chưa phải xác nhận của người dùng nên không tự học.
        self.assertIsNone(
            self.window.product_repository.product_for_exact_alias("Phôi trắng A4 D")
        )

        # Chọn lại sản phẩm chưa đủ; Enter trên dòng mới là thao tác xác nhận.
        self.assertTrue(self.window.editor.model.apply_product(0, product))
        table = self.window.editor.table
        table.setCurrentIndex(
            self.window.editor.model.index(
                0, self.window.editor.model.column_for_key("description")
            )
        )
        QTest.keyClick(table, Qt.Key.Key_Return)
        self._run_review_sync()
        self.assertIsNone(self._feedback(0)[0])
        self.assertIsNone(
            self.window.product_repository.product_for_exact_alias("Phôi trắng A4 D")
        )

    def test_enter_confirms_yellow_product_and_turns_row_white(self) -> None:
        self.window.editor.apply_ocr_rows(
            [
                {
                    "description": "Phôi trắng A4 D",
                    "actual_quantity": "1",
                    "ocr_source_text": "Phôi trắng A4 D",
                }
            ]
        )
        self._run_review_sync()
        self.assertEqual("#fff1cc", self._feedback(0)[0].color().name())
        model = self.window.editor.model
        table = self.window.editor.table
        table.setCurrentIndex(model.index(0, model.column_for_key("description")))

        QTest.keyClick(table, Qt.Key.Key_Return)
        self.app.processEvents()
        self._run_review_sync()

        self.assertIsNone(self._feedback(0)[0])
        self.assertIsNone(
            self.window.product_repository.product_for_exact_alias("Phôi trắng A4 D")
        )

    def test_medium_match_stays_yellow_when_audit_data_is_also_missing(self) -> None:
        self.window.editor.apply_ocr_rows(
            [
                {
                    "description": "Phôi trắng A4 D",
                    "ocr_source_text": "Phôi trắng A4 D",
                }
            ]
        )

        self._run_review_sync()

        brush, tooltip = self._feedback(0)
        self.assertIsNotNone(brush)
        self.assertEqual("#fff1cc", brush.color().name())
        self.assertIn("Đã tự khớp ở mức cần xem lại", tooltip)
        self.assertIn("Thiếu dữ liệu", tooltip)

    def test_missing_quantity_is_highlighted_after_auto_match(self) -> None:
        self._set_row(0, "Giấy A4")

        self._run_review_sync()

        self.assertEqual(self._product("Giấy A4").id, self.window.editor.invoice_items()[0].product_id)
        brush, tooltip = self._feedback(0)
        self.assertIsNotNone(brush)
        self.assertIn("Thiếu dữ liệu", tooltip)

    def test_edit_invalidates_in_flight_result_before_debounce(self) -> None:
        self._set_row(0, "Giấy A4", "2", "70000")

        captured: list[tuple] = []
        original = self.window._start_background
        self.window._start_background = (  # type: ignore[method-assign]
            lambda work, succeeded, failed: captured.append((work, succeeded, failed))
        )
        try:
            self.window._review_timer.stop()
            self.window._run_review_refresh()
            work, succeeded, _failed = captured[0]
            old_result = work()
            model = self.window.editor.model
            model.setData(
                model.index(0, model.column_for_key("description")),
                "Máy khoan bê tông XYZ",
            )
            succeeded(old_result)
        finally:
            self.window._start_background = original  # type: ignore[method-assign]

        self.assertEqual([], self.window._review_matches)
        brush, tooltip = self._feedback(0)
        self.assertIsNone(brush)
        self.assertEqual("", tooltip)
        self.assertTrue(self.window._review_timer.isActive())

    def test_background_match_does_not_modify_a_confirmed_row(self) -> None:
        self._set_row(0, "Giấy A4", "2", "70000")
        model = self.window.editor.model
        reference = model.item_at(0)
        self.assertIsNotNone(reference)
        assert reference is not None

        self.assertTrue(model.confirm_row(0))
        applied = model.apply_background_matches(
            [(reference, self._product("Giấy A4"), None)]
        )

        self.assertEqual(0, applied)
        self.assertTrue(model.is_item_confirmed(reference.id))
        self.assertIsNone(model.item_at(0).product_id)

    def test_manual_ocr_name_edit_is_not_fuzzy_auto_applied(self) -> None:
        self.window.editor.apply_ocr_rows(
            [
                {
                    "description": "Giấy A4",
                    "actual_quantity": "1",
                    "ocr_source_text": "Giấy A4",
                }
            ]
        )
        self._run_review_sync()
        model = self.window.editor.model
        self.assertIsNotNone(model.item_at(0).product_id)

        model.setData(
            model.index(0, model.column_for_key("description")),
            "Giấy A bốn theo yêu cầu",
        )
        self._run_review_sync()

        item = model.item_at(0)
        self.assertEqual("Giấy A bốn theo yêu cầu", item.description)
        self.assertIsNone(item.product_id)
        self.assertIn("giữ nguyên nội dung", self._feedback(0)[1])

    def test_manual_ocr_name_edit_only_auto_binds_exact_canonical_name(self) -> None:
        self.window.editor.apply_ocr_rows(
            [
                {
                    "description": "Giấy A4",
                    "actual_quantity": "1",
                    "ocr_source_text": "Giấy A4",
                }
            ]
        )
        self._run_review_sync()
        model = self.window.editor.model
        description = model.index(0, model.column_for_key("description"))

        model.setData(description, "Giay A4")
        self._run_review_sync()
        self.assertEqual("Giay A4", model.item_at(0).description)
        self.assertIsNone(model.item_at(0).product_id)

        model.setData(description, "  GIẤY   A4  ")
        self._run_review_sync()
        target = self._product("Giấy A4")
        self.assertEqual(target.id, model.item_at(0).product_id)
        self.assertEqual(target.name, model.item_at(0).description)

    def test_switching_invoice_discards_stale_background_result(self) -> None:
        self._set_row(0, "Giấy A4", "2", "70000")

        captured: list[tuple] = []
        original = self.window._start_background
        self.window._start_background = (  # type: ignore[method-assign]
            lambda work, succeeded, failed: captured.append((work, succeeded, failed))
        )
        try:
            self.window._review_timer.stop()
            self.window._run_review_refresh()
            work, succeeded, _failed = captured[0]
            old_result = work()
            self.window.dirty = False
            self.window._create_invoice()
            succeeded(old_result)
        finally:
            self.window._start_background = original  # type: ignore[method-assign]

        self.assertEqual([], self.window._review_matches)
        self.assertEqual([], self.window.editor.invoice_items())
        self.assertEqual("Đang tự kiểm tra…", self.window.editor.review_status.text())
        self.assertTrue(self.window._review_timer.isActive())

    def test_unconfirmed_ocr_product_fields_do_not_learn_alias_when_saved(self) -> None:
        self.window.editor.apply_ocr_rows(
            [
                {
                    "description": "OCR-RAW-UNKNOWN-123",
                    "actual_quantity": "2",
                    "unit_price": "70000",
                    "ocr_source_text": "OCR-RAW-UNKNOWN-123",
                }
            ]
        )
        self._run_review_sync()

        self.assertIsNone(self.window.editor.model.item_at(0).product_id)

        model = self.window.editor.model
        model.setData(
            model.index(0, model.column_for_key("description")), "Giấy A4"
        )
        self._run_review_sync()
        self.assertEqual(self._product("Giấy A4").id, model.item_at(0).product_id)

        self.assertTrue(self.window._save_current())

        learned = self.window.product_repository.product_for_exact_alias(
            "OCR-RAW-UNKNOWN-123"
        )
        self.assertIsNone(learned)

    def test_quantity_edit_does_not_learn_alias(self) -> None:
        self.window.editor.apply_ocr_rows(
            [
                {
                    "description": "Giấy A4",
                    "actual_quantity": "1",
                    "unit_price": "70000",
                    "ocr_source_text": "giay a bon",
                }
            ]
        )
        self._run_review_sync()

        model = self.window.editor.model
        model.setData(
            model.index(0, model.column_for_key("actual_quantity")), "3"
        )
        self.assertTrue(self.window._save_current())

        self.assertIsNone(
            self.window.product_repository.product_for_exact_alias("giay a bon")
        )

    def test_undoing_product_correction_does_not_learn_alias(self) -> None:
        self.window.editor.apply_ocr_rows(
            [
                {
                    "description": "OCR-RAW-UNDO-456",
                    "actual_quantity": "1",
                    "unit_price": "70000",
                    "ocr_source_text": "OCR-RAW-UNDO-456",
                }
            ]
        )
        self._run_review_sync()

        model = self.window.editor.model
        model.setData(
            model.index(0, model.column_for_key("description")), "Giấy A4"
        )
        self._run_review_sync()
        self.assertEqual(self._product("Giấy A4").id, model.item_at(0).product_id)

        self.assertTrue(model.undo())
        self.window._review_timer.stop()
        restored = model.item_at(0)
        self.assertEqual("OCR-RAW-UNDO-456", restored.description)
        self.assertIsNone(restored.product_id)
        self.assertEqual([], model.alias_learning_candidates())

        self.assertTrue(self.window._save_current())
        self.assertIsNone(
            self.window.product_repository.product_for_exact_alias("OCR-RAW-UNDO-456")
        )

    def test_catalog_change_reloads_cache_and_schedules_a_new_check(self) -> None:
        self._set_row(0, "Bàn phím cơ học 87 phím", "1", "150000")
        self._run_review_sync()
        self.assertIsNotNone(self._feedback(0)[0])

        count_before = self.window.product_matcher.product_count
        self.window.product_repository.import_rows(
            [
                ProductImportRow(
                    1,
                    "Bàn phím cơ học 87 phím",
                    unit="Cái",
                    unit_price="150000",
                )
            ],
            source_path="bang-gia-bo-sung.xlsx",
            sheet_name="Bảng giá",
        )
        self.window._on_catalog_changed()

        self.assertEqual(count_before + 1, self.window.product_matcher.product_count)
        self.assertTrue(self.window._review_timer.isActive())
        self._run_review_sync()
        self.assertEqual(
            self._product("Bàn phím cơ học 87 phím").id,
            self.window.editor.invoice_items()[0].product_id,
        )
        self.assertIsNone(self._feedback(0)[0])


if __name__ == "__main__":
    unittest.main()
