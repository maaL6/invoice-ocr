from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QImage, QKeySequence, QResizeEvent  # noqa: E402
from PySide6.QtCore import QDate, QItemSelection, QItemSelectionModel, QSize, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from app.database.connection import Database  # noqa: E402
from app.database.repositories import InvoiceRepository  # noqa: E402
from app.domain.invoice import InvoiceItem  # noqa: E402
from app.domain.product import ProductImportRow  # noqa: E402
from app.services.image_service import ImageService  # noqa: E402
from app.services.invoice_excel_export import export_stt_values  # noqa: E402
from app.ui.main_window import MainWindow, ProfileDeletionDialog  # noqa: E402
from app.ui.product_catalog import ProductCatalogDialog  # noqa: E402
from app.ui.invoice_table import (  # noqa: E402
    ProductSuggestionDelegate,
    ProductSuggestionEditor,
    RowFeedback,
    TableCellEditor,
)


class MainWindowWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        database = Database(root / "test.sqlite3")
        database.initialize()
        repository = InvoiceRepository(database)
        service = ImageService(root / "data", repository)
        self.window = MainWindow(repository, service)
        self.source_image = root / "hoa-don.png"
        image = QImage(64, 48, QImage.Format.Format_RGB32)
        image.fill(0xFF4C86C6)
        self.assertTrue(image.save(str(self.source_image)))

    def tearDown(self) -> None:
        self._wait_for_background()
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

    def test_product_catalog_dialog_height_is_reduced_by_fifteen_percent(self) -> None:
        dialog = ProductCatalogDialog(self.window.product_repository)
        try:
            self.assertEqual(578, dialog.height())
        finally:
            dialog.close()
            dialog.deleteLater()

    def test_adding_image_does_not_discard_unsaved_form_values(self) -> None:
        self.window._create_invoice()
        self.window.invoice_info.document_number.setText("HD-CHUA-LUU")
        model = self.window.editor.model
        description = model.index(0, model.column_for_key("description"))
        actual_quantity = model.index(0, model.column_for_key("actual_quantity"))
        unit_price = model.index(0, model.column_for_key("unit_price"))
        model.setData(description, "Bu lông M8")
        model.setData(actual_quantity, "8")
        model.setData(unit_price, "2500")

        self.window._import_images([self.source_image])
        self._wait_for_background()

        self.assertEqual("Bu lông M8", model.data(description))
        amount = model.index(0, model.column_for_key("amount"))
        self.assertEqual("20000", model.data(amount))
        self.assertTrue(self.window.dirty)
        self.assertEqual(1, self.window.image_list.count())
        self.assertEqual("HD-CHUA-LUU", self.window.invoice_info.document_number.text())

    def test_image_count_and_selected_position_are_displayed(self) -> None:
        self.window._create_invoice()
        self.assertEqual("Ảnh đính kèm (0)", self.window.image_title.text())
        self.assertEqual("", self.window.image_viewer.image_position.text())

        second_image = self.source_image.with_name("hoa-don-2.png")
        self.assertTrue(QImage(str(self.source_image)).save(str(second_image)))
        self.window._import_images([self.source_image, second_image])
        self._wait_for_background()

        self.assertEqual("Ảnh đính kèm (2)", self.window.image_title.text())
        self.assertEqual("Ảnh 1/2", self.window.image_viewer.image_position.text())
        self.window.image_list.setCurrentRow(1)
        self.app.processEvents()
        self.assertEqual("Ảnh 2/2", self.window.image_viewer.image_position.text())

    def test_unconfirmed_row_count_is_shown_next_to_table_title(self) -> None:
        self.window._create_invoice()
        editor = self.window.editor
        model = editor.model
        description = model.index(0, model.column_for_key("description"))

        self.assertEqual("0 dòng chưa xác nhận", editor.unconfirmed_count.text())
        model.setData(description, "Bút bi")
        self.assertEqual("1 dòng chưa xác nhận", editor.unconfirmed_count.text())

        self.assertTrue(model.confirm_row(0))
        self.assertEqual("Đã xác nhận", editor.unconfirmed_count.text())
        self.assertTrue(editor.unconfirmed_count.property("confirmed"))

    def test_confirming_unknown_row_clears_catalog_feedback(self) -> None:
        self.window._create_invoice()
        model = self.window.editor.model
        description = model.index(0, model.column_for_key("description"))
        model.setData(description, "Sản phẩm ngoài danh mục")
        item = model.item_at(0)
        self.assertIsNotNone(item)
        assert item is not None
        model.set_row_feedback({item.id: RowFeedback("error", "Chưa có trong danh mục")})
        self.assertIsNotNone(model._combined_feedback(item.id))

        self.assertTrue(model.confirm_row(0))
        self.assertIsNone(model._combined_feedback(item.id))

    def test_saved_image_confirmation_restores_confirmed_unknown_rows(self) -> None:
        self.window._create_invoice()
        self.window._import_images([self.source_image])
        self._wait_for_background()
        image = self.window._selected_image
        self.assertIsNotNone(image)
        assert image is not None
        self.window.repository.update_image_ocr_status(image.id, "review")

        model = self.window.editor.model
        description = model.index(0, model.column_for_key("description"))
        model.setData(description, "Sản phẩm ngoài danh mục")
        self.window._confirm_active_image()
        stored = self.window.repository.get_image(image.id)
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertEqual("confirmed", stored.ocr_status)

        reloaded = MainWindow(
            self.window.repository,
            self.window.image_service,
            data_dir=Path(self.temp_dir.name),
        )
        try:
            invoice_id = self.window.current_invoice.id
            self.assertTrue(reloaded._load_invoice(invoice_id))
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and reloaded._background_tasks:
                self.app.processEvents()
                time.sleep(0.01)

            self.assertEqual("Đã xác nhận", reloaded.editor.unconfirmed_count.text())
            self.assertTrue(reloaded._is_image_confirmed(stored))
            item = reloaded.editor.model.item_at(0)
            self.assertIsNotNone(item)
            assert item is not None
            self.assertIsNone(reloaded.editor.model._combined_feedback(item.id))
        finally:
            reloaded.dirty = False
            reloaded.close()
            reloaded.deleteLater()

    def test_sidebar_uses_profile_dropdown_and_delete_dialog_has_no_open_buttons(self) -> None:
        first = self.window.repository.create()
        second = self.window.repository.create()
        self.window._refresh_invoice_list(first.id)
        dialog = ProfileDeletionDialog(
            [first, second],
            invoice_labeler=self.window._invoice_combo_text,
            parent=self.window,
        )

        self.assertIs(self.window.invoice_combo.parent(), self.window.sidebar)
        self.assertIsNone(self.window.rename_invoice_button.parent())
        self.assertFalse(hasattr(self.window, "open_action"))
        self.assertFalse(hasattr(dialog, "buttons"))
        self.assertEqual([], dialog.checked_invoice_ids())
        dialog._set_all(Qt.CheckState.Checked)
        self.assertEqual([first.id, second.id], dialog.checked_invoice_ids())

    def test_switching_profiles_keeps_drafts_and_save_persists_all(self) -> None:
        self.window._create_invoice()
        first_id = self.window.current_invoice.id
        self.window.invoice_info.document_number.setText("HS-NHAP-1")
        first_model = self.window.editor.model
        first_model.setData(
            first_model.index(0, first_model.column_for_key("description")),
            "Dòng hồ sơ một",
        )

        self.window._create_invoice()
        second_id = self.window.current_invoice.id
        self.window.invoice_info.document_number.setText("HS-NHAP-2")
        second_model = self.window.editor.model
        second_model.setData(
            second_model.index(0, second_model.column_for_key("description")),
            "Dòng hồ sơ hai",
        )

        self.assertTrue(self.window._load_invoice(first_id))
        self.assertEqual("HS-NHAP-1", self.window.invoice_info.document_number.text())
        self.assertEqual(
            "Dòng hồ sơ một",
            self.window.editor.model.data(
                self.window.editor.model.index(
                    0, self.window.editor.model.column_for_key("description")
                )
            ),
        )

        self.assertTrue(self.window._save_current())
        self.assertEqual("HS-NHAP-1", self.window.repository.get(first_id).document_number)
        self.assertEqual("HS-NHAP-2", self.window.repository.get(second_id).document_number)
        self.assertEqual(
            "Dòng hồ sơ một", self.window.repository.list_items(first_id)[0].description
        )
        self.assertEqual(
            "Dòng hồ sơ hai", self.window.repository.list_items(second_id)[0].description
        )

    def test_rename_profile_button_keeps_unsaved_form_data(self) -> None:
        self.window._create_invoice()
        invoice_id = self.window.current_invoice.id
        self.window.invoice_info.seller.setText("Đơn vị đang nhập dở")

        with patch(
            "app.ui.main_window.QInputDialog.getText",
            return_value=("Phiếu xuất kho tháng 7", True),
        ):
            self.window.rename_invoice_button.click()

        renamed = self.window.repository.get(invoice_id)
        assert renamed is not None
        self.assertEqual("Phiếu xuất kho tháng 7", renamed.document_number)
        self.assertEqual(
            "Phiếu xuất kho tháng 7",
            self.window.invoice_info.document_number.text(),
        )
        self.assertEqual("Đơn vị đang nhập dở", self.window.invoice_info.seller.text())
        self.assertIn(
            "Phiếu xuất kho tháng 7", self.window.invoice_combo.currentText()
        )

    def test_profile_dropdown_loads_images_only_after_selection(self) -> None:
        self.window._create_invoice()
        invoice_id = self.window.current_invoice.id
        self.window._import_images([self.source_image])
        self._wait_for_background()

        self.window.invoice_combo.setCurrentIndex(0)
        self.app.processEvents()
        self.assertIsNone(self.window.current_invoice)
        self.assertEqual(0, self.window.image_list.count())

        index = self.window.invoice_combo.findData(invoice_id)
        self.assertGreater(index, 0)
        self.window.invoice_combo.setCurrentIndex(index)
        self.app.processEvents()
        self.assertEqual(invoice_id, self.window.current_invoice.id)
        self.assertEqual(1, self.window.image_list.count())

    def test_profile_dropdown_uses_actual_status(self) -> None:
        self.window._create_invoice()
        self.assertIn("Chưa nhập", self.window.invoice_combo.currentText())

        self.window.invoice_info.seller.setText("Công ty đang nhập")
        self.assertIn("Đang nhập", self.window.invoice_combo.currentText())

        self.window._import_images([self.source_image])
        self._wait_for_background()
        image = self.window._selected_image
        assert image is not None
        self.window.repository.update_image_ocr_status(image.id, "confirmed")
        self.window._refresh_invoice_list(self.window.current_invoice.id)
        self.assertIn("Đã hoàn tất", self.window.invoice_combo.currentText())

    def test_batch_export_allows_a_legacy_blank_profile_name(self) -> None:
        self.window._create_invoice()
        invoice = self.window.current_invoice.with_updates(
            seller="Công ty A",
            address="Kho A",
            tax_code="0312345678",
        )
        invoice = self.window.repository.save(invoice)
        self.window.current_invoice = invoice
        self.window.invoice_info.set_invoice(invoice)
        self.window.dirty = False
        self.window._import_images([self.source_image])
        self._wait_for_background()
        image = self.window._selected_image
        assert image is not None
        self.window.repository.replace_items(
            invoice.id,
            [
                InvoiceItem(
                    id="",
                    invoice_id=invoice.id,
                    image_id=image.id,
                    line_number=1,
                    description="Giấy A4",
                    actual_quantity="1",
                )
            ],
            image_id=image.id,
        )
        with self.window.repository.database.connect() as connection:
            connection.execute(
                "UPDATE invoices SET document_number = '' WHERE id = ?",
                (invoice.id,),
            )

        class _Selection:
            def __init__(self, *_args, **_kwargs) -> None:
                pass

            def exec(self) -> int:
                return int(QDialog.DialogCode.Accepted)

            def selected_invoice_ids(self) -> list[str]:
                return [invoice.id]

        with (
            patch("app.ui.main_window.ExportSelectionDialog", _Selection),
            patch(
                "app.ui.main_window.QFileDialog.getExistingDirectory",
                return_value=str(self.source_image.parent),
            ),
            patch.object(
                self.window, "_get_template_path", return_value=self.source_image
            ),
            patch.object(self.window, "_start_background") as start_background,
            patch("app.ui.main_window.QMessageBox.warning") as warning,
        ):
            self.window._export_current()

        self.assertTrue(start_background.called)
        self.assertFalse(
            any(call.args[1] == "Một số hồ sơ chưa thể xuất" for call in warning.call_args_list)
        )

    def test_switching_images_persists_each_table_and_private_metadata(self) -> None:
        self.window._create_invoice()
        second_image = self.source_image.with_name("hoa-don-2.png")
        second_image.write_bytes(self.source_image.read_bytes())
        self.window._import_images([self.source_image, second_image])
        self._wait_for_background()
        self.window.image_list.setCurrentRow(0)
        self.app.processEvents()

        model = self.window.editor.model
        description_column = model.column_for_key("description")
        model.setData(model.index(0, description_column), "Sản phẩm ảnh một")
        self.window.image_date_input.setDate(QDate(2026, 7, 28))
        self.window.image_note_input.setText("Kho A")

        self.window.image_list.setCurrentRow(1)
        self.app.processEvents()
        model.setData(model.index(0, description_column), "Sản phẩm ảnh hai")
        self.window.image_note_input.setText("Kho B")
        self.window.image_list.setCurrentRow(0)
        self.app.processEvents()

        self.assertEqual(
            "Sản phẩm ảnh một", model.data(model.index(0, description_column))
        )
        self.assertEqual("28/07/2026", self.window.image_date_input.text())
        self.assertEqual("Kho A", self.window.image_note_input.text())
        self.assertTrue(self.window.image_list.item(0).text().startswith("28.7.2026\n"))
        self.assertIn("hoa-don.png", self.window.image_list.item(0).text().splitlines()[1])
        images = self.window.repository.list_images(self.window.current_invoice.id)
        self.assertEqual("Kho A", images[0].note_text)
        self.assertEqual("Kho B", images[1].note_text)

    def test_image_date_picker_saves_an_iso_date(self) -> None:
        self.window._create_invoice()
        self.window._import_images([self.source_image])
        self._wait_for_background()

        self.window.image_date_input.setDate(QDate(2026, 11, 2))
        self.window._save_selected_image_metadata()

        self.assertEqual("02/11/2026", self.window.image_date_input.text())
        image = self.window.repository.list_images(self.window.current_invoice.id)[0]
        self.assertEqual("2026-11-02", image.document_date)

    def test_image_without_an_ocr_date_does_not_default_to_today(self) -> None:
        self.window._create_invoice()
        self.window._import_images([self.source_image])
        self._wait_for_background()

        self.assertEqual("Chưa có ngày", self.window.image_date_input.text())
        self.assertEqual(
            "hoa-don.png", self.window.image_list.item(0).text().splitlines()[0]
        )
        image = self.window.repository.list_images(self.window.current_invoice.id)[0]
        self.assertEqual("", image.document_date)

    def test_profile_date_toggle_controls_export_for_all_images(self) -> None:
        invoice = self.window.repository.create()
        second_image = self.source_image.with_name("hoa-don-2.png")
        second_image.write_bytes(self.source_image.read_bytes())
        images, errors = self.window.image_service.import_images(
            invoice.id, [self.source_image, second_image]
        )
        self.assertEqual([], errors)
        for index, image in enumerate(images, start=1):
            self.window.repository.update_image_metadata(
                image.id,
                document_date=f"2026-08-0{index + 2}",
                note_text="",
            )
            self.window.repository.replace_items(
                invoice.id,
                [
                    InvoiceItem(
                        id=f"date-row-{index}",
                        invoice_id=invoice.id,
                        image_id=image.id,
                        line_number=1,
                        description=f"Sản phẩm {index}",
                        actual_quantity="1",
                        unit_price="1000",
                        amount="1000",
                    )
                ],
                image_id=image.id,
            )
        self.assertTrue(self.window._load_invoice(invoice.id))

        rows_without_dates = self.window._export_rows_for_invoice(invoice)
        self.assertEqual([1, 2], export_stt_values(rows_without_dates))
        self.assertFalse(self.window.image_date_toggle.isChecked())

        self.window.image_date_toggle.setChecked(True)
        enabled_invoice = self.window.current_invoice
        assert enabled_invoice is not None
        rows_with_dates = self.window._export_rows_for_invoice(enabled_invoice)
        self.assertEqual(
            ["3.8.2026", "4.8.2026"], export_stt_values(rows_with_dates)
        )
        self.assertEqual(QSize(26, 26), self.window.image_date_toggle.size())
        self.assertTrue(self.window._save_current())
        saved_invoice = self.window.repository.get(invoice.id)
        assert saved_invoice is not None
        self.assertEqual(1, saved_invoice.use_image_dates)

    def test_profile_note_toggle_exports_only_first_product_row_of_each_image(self) -> None:
        invoice = self.window.repository.create()
        second_image = self.source_image.with_name("hoa-don-2.png")
        second_image.write_bytes(self.source_image.read_bytes())
        images, errors = self.window.image_service.import_images(
            invoice.id, [self.source_image, second_image]
        )
        self.assertEqual([], errors)
        for image_index, image in enumerate(images, start=1):
            self.window.repository.update_image_metadata(
                image.id,
                document_date="",
                note_text=f"Ghi chú ảnh {image_index}",
            )
            self.window.repository.replace_items(
                invoice.id,
                [
                    InvoiceItem(
                        id=f"note-row-{image_index}-{row_index}",
                        invoice_id=invoice.id,
                        image_id=image.id,
                        line_number=row_index,
                        description=f"Sản phẩm {image_index}.{row_index}",
                        actual_quantity="1",
                        unit_price="1000",
                        amount="1000",
                    )
                    for row_index in (1, 2)
                ],
                image_id=image.id,
            )
        self.assertTrue(self.window._load_invoice(invoice.id))

        rows_without_notes = self.window._export_rows_for_invoice(invoice)
        self.assertEqual(["", "", "", ""], [row.note for row in rows_without_notes])
        self.assertFalse(self.window.image_note_toggle.isChecked())

        self.window.image_note_toggle.setChecked(True)
        enabled_invoice = self.window.current_invoice
        assert enabled_invoice is not None
        rows_with_notes = self.window._export_rows_for_invoice(enabled_invoice)
        self.assertEqual(
            ["Ghi chú ảnh 1", "", "Ghi chú ảnh 2", ""],
            [row.note for row in rows_with_notes],
        )
        self.assertEqual(QSize(26, 26), self.window.image_note_toggle.size())
        self.assertTrue(self.window._save_current())
        saved_invoice = self.window.repository.get(invoice.id)
        assert saved_invoice is not None
        self.assertEqual(1, saved_invoice.use_image_notes)

        other_invoice = self.window.repository.create()
        self.assertTrue(self.window._load_invoice(other_invoice.id))
        self.assertFalse(self.window.image_note_toggle.isChecked())

    def test_each_profile_shows_only_its_own_images(self) -> None:
        self.window._create_invoice()
        first_invoice_id = self.window.current_invoice.id
        self.window._import_images([self.source_image])
        self._wait_for_background()
        self.assertTrue(self.window._save_current())

        self.window._create_invoice()
        second_invoice_id = self.window.current_invoice.id
        second_image = self.source_image.with_name("anh-ho-so-hai.png")
        second_image.write_bytes(self.source_image.read_bytes())
        self.window._import_images([second_image])
        self._wait_for_background()
        self.assertTrue(self.window._save_current())

        self.assertTrue(self.window._load_invoice(first_invoice_id))
        self.assertEqual(1, self.window.image_list.count())
        self.assertIn("hoa-don.png", self.window.image_list.item(0).text())

        self.assertTrue(self.window._load_invoice(second_invoice_id))
        self.assertEqual(1, self.window.image_list.count())
        self.assertIn("anh-ho-so-hai.png", self.window.image_list.item(0).text())
        self.assertNotIn("hoa-don.png", self.window.image_list.item(0).text())

    def test_profile_with_empty_first_image_does_not_move_later_image_rows(self) -> None:
        invoice = self.window.repository.create()
        second_source = self.source_image.with_name("anh-thu-hai.png")
        second_source.write_bytes(self.source_image.read_bytes())
        imported, errors = self.window.image_service.import_images(
            invoice.id, [self.source_image, second_source]
        )
        self.assertEqual([], errors)
        self.window.repository.replace_items(
            invoice.id,
            [
                InvoiceItem(
                    id="second-image-item",
                    invoice_id=invoice.id,
                    image_id=imported[1].id,
                    line_number=1,
                    description="Chỉ thuộc ảnh thứ hai",
                )
            ],
            image_id=imported[1].id,
        )

        self.assertTrue(self.window._load_invoice(invoice.id))

        self.assertEqual(
            [], self.window.repository.list_items(invoice.id, image_id=imported[0].id)
        )
        later_items = self.window.repository.list_items(
            invoice.id, image_id=imported[1].id
        )
        self.assertEqual(["second-image-item"], [item.id for item in later_items])

    def test_unchanged_image_switch_does_not_rewrite_sqlite_rows(self) -> None:
        self.window._create_invoice()
        second_image = self.source_image.with_name("hoa-don-2.png")
        second_image.write_bytes(self.source_image.read_bytes())
        self.window._import_images([self.source_image, second_image])
        self._wait_for_background()
        self.window.image_list.setCurrentRow(0)
        self.app.processEvents()

        with patch.object(
            self.window.repository,
            "replace_items",
            wraps=self.window.repository.replace_items,
        ) as replace_items:
            self.window.image_list.setCurrentRow(1)
            self.app.processEvents()
            self.window.image_list.setCurrentRow(0)
            self.app.processEvents()

        self.assertEqual(0, replace_items.call_count)

    def test_general_information_is_saved_and_reopened(self) -> None:
        self.window._create_invoice()
        invoice_id = self.window.current_invoice.id
        info = self.window.invoice_info
        info.document_number.setText("HD-2026-018")
        info.document_date.setDate(QDate(2026, 7, 18))
        info.seller.setText("Công ty Minh Anh")
        info.address.setText("Kho trung tâm")
        info.tax_code.setText("0312345678")

        self.assertTrue(self.window._save_current())
        self.window._load_invoice(invoice_id)

        self.assertEqual("HD-2026-018", self.window.current_invoice.document_number)
        self.assertEqual("2026-07-18", self.window.current_invoice.document_date)
        self.assertEqual("Công ty Minh Anh", self.window.invoice_info.seller.text())
        self.assertEqual("Kho trung tâm", self.window.invoice_info.address.text())

    def test_general_information_panel_can_be_collapsed(self) -> None:
        self.window._create_invoice()

        self.window.invoice_info.set_collapsed(True)
        self.assertTrue(self.window.invoice_info.is_collapsed())
        self.assertTrue(self.window.invoice_info.content.isHidden())

        self.window.invoice_info.set_collapsed(False)
        self.assertFalse(self.window.invoice_info.is_collapsed())
        self.assertFalse(self.window.invoice_info.content.isHidden())

    def test_compact_invoice_information_and_table_headers(self) -> None:
        info = self.window.invoice_info
        form = info.content.layout()
        self.assertEqual(1, info.layout().count())
        self.assertEqual((1, 0, 1, 3), form.getItemPosition(form.indexOf(info.document_number)))
        self.assertEqual((1, 3, 1, 1), form.getItemPosition(form.indexOf(info.document_date)))
        self.assertEqual((1, 4, 1, 2), form.getItemPosition(form.indexOf(info.tax_code)))
        self.assertEqual((3, 0, 1, 3), form.getItemPosition(form.indexOf(info.seller)))
        self.assertEqual((3, 3, 1, 3), form.getItemPosition(form.indexOf(info.address)))

        table_header = self.window.editor.layout().itemAt(0).layout()
        self.assertGreaterEqual(table_header.indexOf(self.window.editor.lookup_button), 0)
        self.assertGreaterEqual(table_header.indexOf(self.window.editor.confirm_button), 0)
        self.assertTrue(self.window.editor.review_status.isHidden())

    def test_sidebar_can_be_hidden_and_restored(self) -> None:
        self.window.show()
        self.app.processEvents()

        self.window._set_sidebar_visible(False)
        self.assertTrue(self.window.sidebar.isHidden())
        self.assertFalse(self.window.toggle_sidebar_action.isChecked())

        self.window._set_sidebar_visible(True)
        self.assertFalse(self.window.sidebar.isHidden())
        self.assertTrue(self.window.toggle_sidebar_action.isChecked())

    def test_small_window_prioritizes_the_data_workspace(self) -> None:
        self.window.resize(1200, 680)
        self.window.show()
        self.app.processEvents()
        sizes = self.window.splitter.sizes()
        content_width = sizes[1] + sizes[2]

        self.assertGreater(content_width, 0)
        self.assertGreaterEqual(sizes[2] / content_width, 0.55)
        self.assertLessEqual(sizes[2] / content_width, 0.65)

    def test_ctrl_o_is_assigned_to_add_image(self) -> None:
        open_sequence = QKeySequence(QKeySequence.StandardKey.Open)

        self.assertEqual(open_sequence, self.window.add_image_action.shortcut())
        self.assertFalse(hasattr(self.window, "open_action"))

    def test_row_operations_insert_remove_and_support_undo(self) -> None:
        self.window._create_invoice()
        model = self.window.editor.model
        description_column = model.column_for_key("description")
        model.setData(model.index(0, description_column), "Dòng A")
        model.setData(model.index(1, description_column), "Dòng B")

        self.assertTrue(model.insert_blank_rows(1))
        self.assertEqual("", model.data(model.index(1, description_column)))
        self.assertEqual("Dòng B", model.data(model.index(2, description_column)))

        self.assertTrue(model.remove_rows_by_index([1]))
        self.assertEqual("Dòng B", model.data(model.index(1, description_column)))
        self.assertTrue(model.undo())
        self.assertEqual("", model.data(model.index(1, description_column)))

    def test_clicking_stt_selects_the_entire_row(self) -> None:
        self.window._create_invoice()
        self.window.show()
        self.app.processEvents()
        table = self.window.editor.table
        model = self.window.editor.model
        stt_index = model.index(0, model.column_for_key("line_number"))

        QTest.mouseClick(
            table.viewport(),
            Qt.MouseButton.LeftButton,
            pos=table.visualRect(stt_index).center(),
        )
        self.app.processEvents()

        selected_columns = {
            index.column() for index in table.selectedIndexes() if index.row() == 0
        }
        self.assertEqual(set(range(model.columnCount())), selected_columns)

    def test_image_tools_and_ocr_status_are_ready(self) -> None:
        self.window._create_invoice()
        self.window._import_images([self.source_image])
        self._wait_for_background()
        viewer = self.window.image_viewer

        self.assertIn("Chưa nhận dạng", self.window.image_list.currentItem().text())
        self.assertTrue(viewer.view.has_image())
        self.assertTrue(viewer.ocr_button.isEnabled())
        self.assertTrue(viewer.ocr_all_button.isEnabled())
        self.assertEqual("Ảnh này", viewer.ocr_button.text())
        self.assertEqual("Tất cả", viewer.ocr_all_button.text())
        viewer.resizeEvent(QResizeEvent(QSize(300, 400), viewer.size()))
        self.assertTrue(viewer.status_title_label.isHidden())
        viewer.resizeEvent(QResizeEvent(QSize(500, 400), viewer.size()))
        self.assertFalse(viewer.status_title_label.isHidden())
        self.assertIs(viewer.rotate_left_button.parent(), viewer)
        self.assertIs(viewer.rotate_right_button.parent(), viewer)
        self.assertIsNone(viewer.zoom_out_button.parent())
        self.assertIsNone(viewer.zoom_in_button.parent())
        self.assertIsNone(viewer.fit_button.parent())
        self.assertIsNone(viewer.actual_size_button.parent())
        self.assertIsNone(viewer.caption.parent())
        viewer.view.actual_size()
        viewer.view.zoom_by(1.2)
        self.assertEqual(120, viewer.view.zoom_percent())
        viewer.view.rotate_image(90)
        self.assertEqual(90, viewer.view._rotation)

    def test_rotation_is_saved_automatically_without_edit_mode(self) -> None:
        self.window._create_invoice()
        self.window._import_images([self.source_image])
        self._wait_for_background()
        original_image = self.window._selected_image
        self.assertIsNotNone(original_image)
        assert original_image is not None

        self.window._rotate_image_edit(90)
        self._wait_for_background()

        saved = self.window.repository.get_image(original_image.id)
        self.assertIsNotNone(saved)
        assert saved is not None
        self.assertEqual(90, saved.rotation)
        self.assertEqual("original", saved.preset)
        self.assertEqual("", saved.crop_points)
        self.assertEqual("", saved.processed_relative_path)
        self.assertTrue(self.window.image_service.verify_original(saved))
        self.assertIsNone(self.window._editing_image)
        self.assertFalse(self.window.image_viewer.edit_button.isVisible())
        self.assertFalse(self.window.image_viewer.edit_tools.isVisible())

    def test_second_auto_rotation_uses_the_saved_angle(self) -> None:
        self.window._create_invoice()
        self.window._import_images([self.source_image])
        self._wait_for_background()
        original_image = self.window._selected_image
        self.assertIsNotNone(original_image)
        assert original_image is not None

        self.window._rotate_image_edit(90)
        self._wait_for_background()
        self.window._rotate_image_edit(90)
        self._wait_for_background()

        stored = self.window.repository.get_image(original_image.id)
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertEqual(180, stored.rotation)
        self.assertEqual("original", stored.preset)
        self.assertEqual("", stored.processed_relative_path)

    def test_tab_moves_to_next_editable_cell(self) -> None:
        self.window._create_invoice()
        self.window.show()
        self.app.processEvents()
        model = self.window.editor.model
        table = self.window.editor.table
        first = model.index(0, model.column_for_key("description"))
        table.setCurrentIndex(first)
        table.edit(first)
        self.app.processEvents()

        editor = self.app.focusWidget()
        self.assertEqual(table.visualRect(first), editor.geometry())

        QTest.keyClick(editor, Qt.Key.Key_Tab)
        self.app.processEvents()

        self.assertEqual(model.column_for_key("product_code"), table.currentIndex().column())

        last = model.index(0, model.column_for_key("amount"))
        table.setCurrentIndex(last)
        table.edit(last)
        self.app.processEvents()
        QTest.keyClick(self.app.focusWidget(), Qt.Key.Key_Tab)
        self.app.processEvents()

        self.assertEqual(1, table.currentIndex().row())
        self.assertEqual(model.column_for_key("description"), table.currentIndex().column())

    def test_shift_tab_while_editing_moves_to_previous_cell(self) -> None:
        self.window._create_invoice()
        self.window.show()
        self.app.processEvents()
        model = self.window.editor.model
        table = self.window.editor.table
        code = model.index(0, model.column_for_key("product_code"))
        table.setCurrentIndex(code)
        table.edit(code)
        self.app.processEvents()

        QTest.keyClick(
            self.app.focusWidget(),
            Qt.Key.Key_Tab,
            Qt.KeyboardModifier.ShiftModifier,
        )
        self.app.processEvents()

        self.assertEqual(0, table.currentIndex().row())
        self.assertEqual(model.column_for_key("description"), table.currentIndex().column())
        self.assertIs(table, self.app.focusWidget())

    def test_vietnamese_money_format_and_clearing_inputs_update_amount(self) -> None:
        self.window._create_invoice()
        model = self.window.editor.model
        actual = model.column_for_key("actual_quantity")
        price = model.column_for_key("unit_price")
        amount = model.column_for_key("amount")
        model.setData(model.index(0, actual), "8")
        model.setData(model.index(0, price), "2.500")

        self.assertEqual("20000", model.data(model.index(0, amount)))

        model.setData(model.index(0, price), "")
        self.assertEqual("", model.data(model.index(0, amount)))

    def test_pasting_blank_amount_recalculates_after_the_whole_row(self) -> None:
        self.window._create_invoice()
        model = self.window.editor.model
        table = self.window.editor.table
        description = model.column_for_key("description")
        amount = model.column_for_key("amount")
        table.setCurrentIndex(model.index(0, description))
        QApplication.clipboard().setText("Sản phẩm\tSP-01\tcái\t8\t8\t2.500\t")

        table.paste_from_clipboard()

        self.assertEqual("20000", model.data(model.index(0, amount)))

    def test_enter_on_last_row_commits_and_moves_to_a_new_row(self) -> None:
        self.window._create_invoice()
        self.window.show()
        self.app.processEvents()
        model = self.window.editor.model
        table = self.window.editor.table
        description = model.column_for_key("description")
        previous_count = model.rowCount()
        last = model.index(previous_count - 1, description)
        table.setCurrentIndex(last)
        table.edit(last)
        self.app.processEvents()
        QTest.keyClicks(self.app.focusWidget(), "Dong cuoi")

        QTest.keyClick(self.app.focusWidget(), Qt.Key.Key_Return)
        self.app.processEvents()

        self.assertEqual("Dong cuoi", model.data(last))
        self.assertEqual(previous_count + 1, model.rowCount())
        self.assertEqual(previous_count, table.currentIndex().row())
        self.assertEqual(description, table.currentIndex().column())
        self.assertIs(table, self.app.focusWidget())

    def test_even_and_odd_rows_use_the_same_background_source(self) -> None:
        self.window._create_invoice()
        model = self.window.editor.model
        column = model.column_for_key("description")

        self.assertIsNone(
            model.data(model.index(0, column), Qt.ItemDataRole.BackgroundRole)
        )
        self.assertIsNone(
            model.data(model.index(1, column), Qt.ItemDataRole.BackgroundRole)
        )

    def test_up_and_down_move_between_rows_while_editing(self) -> None:
        self.window._create_invoice()
        self.window.show()
        self.app.processEvents()
        model = self.window.editor.model
        table = self.window.editor.table
        description_column = model.column_for_key("description")
        first = model.index(0, description_column)
        table.setCurrentIndex(first)
        table.edit(first)
        self.app.processEvents()

        editor = self.app.focusWidget()
        QTest.keyClicks(editor, "Dong thu nhat")
        QTest.keyClick(editor, Qt.Key.Key_Down)
        self.app.processEvents()

        self.assertEqual("Dong thu nhat", model.data(first))
        self.assertEqual(1, table.currentIndex().row())
        self.assertEqual(description_column, table.currentIndex().column())

        QTest.keyClick(self.app.focusWidget(), Qt.Key.Key_Up)
        self.app.processEvents()
        self.assertEqual(0, table.currentIndex().row())
        self.assertEqual(description_column, table.currentIndex().column())

        QTest.keyClick(self.app.focusWidget(), Qt.Key.Key_Tab)
        self.app.processEvents()
        self.assertEqual(model.column_for_key("product_code"), table.currentIndex().column())

    def test_left_and_right_move_between_columns_in_both_modes(self) -> None:
        self.window._create_invoice()
        self.window.show()
        self.app.processEvents()
        model = self.window.editor.model
        table = self.window.editor.table
        code_column = model.column_for_key("product_code")
        unit_column = model.column_for_key("unit")
        code_index = model.index(0, code_column)
        table.setCurrentIndex(code_index)
        table.edit(code_index)
        self.app.processEvents()

        QTest.keyClicks(self.app.focusWidget(), "SP-01")
        QTest.keyClick(self.app.focusWidget(), Qt.Key.Key_Right)
        self.app.processEvents()

        self.assertEqual("SP-01", model.data(code_index))
        self.assertEqual(unit_column, table.currentIndex().column())
        self.assertIs(table, self.app.focusWidget())

        QTest.keyClick(self.app.focusWidget(), Qt.Key.Key_Left)
        self.app.processEvents()
        self.assertEqual(code_column, table.currentIndex().column())

        QTest.keyClick(self.app.focusWidget(), Qt.Key.Key_Escape)
        self.app.processEvents()
        table.setFocus()
        QTest.keyClick(table, Qt.Key.Key_Right)
        self.app.processEvents()
        self.assertEqual(unit_column, table.currentIndex().column())

        QTest.keyClick(table, Qt.Key.Key_Left)
        self.app.processEvents()
        self.assertEqual(code_column, table.currentIndex().column())

    def test_enter_moves_down_and_shift_enter_moves_up(self) -> None:
        self.window._create_invoice()
        self.window.show()
        self.app.processEvents()
        model = self.window.editor.model
        table = self.window.editor.table
        description_column = model.column_for_key("description")
        first = model.index(0, description_column)
        table.setCurrentIndex(first)
        table.edit(first)
        self.app.processEvents()

        QTest.keyClicks(self.app.focusWidget(), "Noi dung dong mot")
        QTest.keyClick(self.app.focusWidget(), Qt.Key.Key_Return)
        self.app.processEvents()

        self.assertEqual("Noi dung dong mot", model.data(first))
        self.assertEqual(1, table.currentIndex().row())
        self.assertEqual(description_column, table.currentIndex().column())

        QTest.keyClick(
            self.app.focusWidget(),
            Qt.Key.Key_Return,
            Qt.KeyboardModifier.ShiftModifier,
        )
        self.app.processEvents()
        self.assertEqual(0, table.currentIndex().row())

    def test_escape_cancels_current_edit(self) -> None:
        self.window._create_invoice()
        self.window.show()
        self.app.processEvents()
        model = self.window.editor.model
        index = model.index(0, model.column_for_key("description"))
        QTest.keyClick(self.app.focusWidget(), Qt.Key.Key_Escape)
        self.app.processEvents()
        model.setData(index, "Noi dung goc")
        table = self.window.editor.table
        table.setCurrentIndex(index)
        table.edit(index)
        self.app.processEvents()

        QTest.keyClicks(self.app.focusWidget(), "Noi dung tam")
        QTest.keyClick(self.app.focusWidget(), Qt.Key.Key_Escape)
        self.app.processEvents()

        self.assertEqual("Noi dung goc", model.data(index))

    def test_typing_replaces_selected_cell_value(self) -> None:
        self.window._create_invoice()
        self.window.show()
        self.app.processEvents()
        model = self.window.editor.model
        table = self.window.editor.table
        index = model.index(0, model.column_for_key("description"))
        QTest.keyClick(self.app.focusWidget(), Qt.Key.Key_Escape)
        self.app.processEvents()
        model.setData(index, "Gia tri cu")
        table.setCurrentIndex(index)
        table.setFocus()

        QTest.keyClick(table, Qt.Key.Key_M)
        self.app.processEvents()
        QTest.keyClicks(self.app.focusWidget(), "oi")
        QTest.keyClick(self.app.focusWidget(), Qt.Key.Key_Tab)
        self.app.processEvents()

        self.assertEqual("moi", model.data(index))

    def test_double_click_keeps_existing_text_without_selecting_all(self) -> None:
        self.window._create_invoice()
        self.window.product_repository.import_rows(
            [ProductImportRow(1, "Giấy A4", unit="Ram", unit_price="70000")],
            source_path="bang-gia.xlsx",
            sheet_name="Bảng giá",
        )
        self.window.show()
        self.app.processEvents()
        model = self.window.editor.model
        table = self.window.editor.table
        index = model.index(0, model.column_for_key("description"))
        model.setData(index, "Giấy")
        table.setCurrentIndex(index)
        table.setFocus()
        self.app.processEvents()

        QTest.mouseDClick(
            table.viewport(),
            Qt.MouseButton.LeftButton,
            pos=table.visualRect(index).center(),
        )
        self.app.processEvents()

        editor = self.app.focusWidget()
        self.assertIsInstance(editor, ProductSuggestionEditor)
        self.assertEqual("Giấy", editor.text())
        self.assertEqual(0, editor.selectionLength())
        self.assertGreater(editor.cursorPosition(), 0)
        self.assertTrue(editor.completer.popup().isVisible())
        self.assertGreater(editor.completer.completionModel().rowCount(), 0)
        self.assertEqual(
            "Giấy A4", editor.completer.completionModel().index(0, 0).data()
        )

    def test_copy_paste_and_delete_rectangular_cells(self) -> None:
        self.window._create_invoice()
        model = self.window.editor.model
        table = self.window.editor.table
        description_column = model.column_for_key("description")
        code_column = model.column_for_key("product_code")
        model.setData(model.index(0, description_column), "Sản phẩm A")
        model.setData(model.index(0, code_column), "A-01")
        selection = QItemSelection(
            model.index(0, description_column), model.index(0, code_column)
        )
        table.selectionModel().select(
            selection, QItemSelectionModel.SelectionFlag.ClearAndSelect
        )

        table.copy_selection()
        self.assertEqual("Sản phẩm A\tA-01", QApplication.clipboard().text())

        destination = model.index(1, description_column)
        table.setCurrentIndex(destination)
        QApplication.clipboard().setText("Sản phẩm B\tB-02\nSản phẩm C\tC-03")
        table.paste_from_clipboard()
        self.assertEqual("Sản phẩm B", model.data(destination))
        self.assertEqual("B-02", model.data(model.index(1, code_column)))
        self.assertEqual("Sản phẩm C", model.data(model.index(2, description_column)))
        self.assertEqual("C-03", model.data(model.index(2, code_column)))

        table.selectionModel().clearSelection()
        table.setCurrentIndex(model.index(1, code_column))
        table.clear_selection()
        self.assertEqual("", model.data(model.index(1, code_column)))

    def test_undo_redo_and_batch_paste_history(self) -> None:
        self.window._create_invoice()
        model = self.window.editor.model
        table = self.window.editor.table
        description_column = model.column_for_key("description")
        first = model.index(0, description_column)

        model.setData(first, "Dữ liệu mới")
        self.assertTrue(model.undo())
        self.assertEqual("", model.data(first))
        self.assertTrue(model.redo())
        self.assertEqual("Dữ liệu mới", model.data(first))

        model.load_items(model.invoice_id, [])
        table.setCurrentIndex(first)
        QApplication.clipboard().setText("Dòng 1\nDòng 2")
        table.paste_from_clipboard()
        self.assertEqual("Dòng 1", model.data(first))
        self.assertEqual("Dòng 2", model.data(model.index(1, description_column)))

        self.assertTrue(model.undo())
        self.assertEqual("", model.data(first))
        self.assertEqual("", model.data(model.index(1, description_column)))
        self.assertTrue(model.redo())
        self.assertEqual("Dòng 1", model.data(first))
        self.assertEqual("Dòng 2", model.data(model.index(1, description_column)))

    def test_structured_ocr_rows_follow_stable_column_schema(self) -> None:
        self.window._create_invoice()
        self.window.editor.apply_ocr_rows(
            [
                {
                    "description": "Dòng do OCR trả về",
                    "product_code": "OCR-01",
                    "unit": "cái",
                    "actual_quantity": "3",
                    "unit_price": "12000",
                }
            ]
        )
        model = self.window.editor.model

        self.assertEqual(
            "Dòng do OCR trả về",
            model.data(model.index(0, model.column_for_key("description"))),
        )
        self.assertEqual(
            "OCR-01", model.data(model.index(0, model.column_for_key("product_code")))
        )

    def test_save_and_reopen_table_rows(self) -> None:
        self.window._create_invoice()
        invoice_id = self.window.current_invoice.id
        model = self.window.editor.model
        description = model.index(0, model.column_for_key("description"))
        model.setData(description, "Vật tư từ bảng")

        self.assertTrue(self.window._save_current())
        self.window._load_invoice(invoice_id)

        reloaded = self.window.editor.model.index(
            0, self.window.editor.model.column_for_key("description")
        )
        self.assertEqual("Vật tư từ bảng", self.window.editor.model.data(reloaded))

    def test_catalog_product_fills_and_persists_invoice_row(self) -> None:
        self.window._create_invoice()
        self.window.product_repository.import_rows(
            [
                ProductImportRow(
                    source_row=58,
                    name="Giấy Double A ĐL80",
                    category="Văn phòng phẩm > Giấy",
                    unit="Ram",
                    origin="Thai",
                    specification="Định lượng 80gsm",
                    unit_price="98000",
                )
            ],
            source_path="bang-gia.xlsx",
            sheet_name="Bảng giá",
        )
        product = self.window.product_repository.list_all()[0]
        invoice_id = self.window.current_invoice.id

        self.assertTrue(self.window.editor.apply_product(product))
        model = self.window.editor.model
        quantity = model.index(0, model.column_for_key("actual_quantity"))
        model.setData(quantity, "2")
        self.assertEqual(
            "196000", model.data(model.index(0, model.column_for_key("amount")))
        )
        self.assertTrue(self.window._save_current())

        self.window._load_invoice(invoice_id)
        item = self.window.editor.invoice_items()[0]
        self.assertEqual(product.id, item.product_id)
        self.assertEqual(product.code, item.product_code)
        self.assertEqual("98000", item.unit_price)

    def test_editing_linked_product_name_unlinks_without_clearing_values(self) -> None:
        self.window._create_invoice()
        self.window.product_repository.import_rows(
            [
                ProductImportRow(
                    source_row=2,
                    name="Giấy A4",
                    unit="Ram",
                    unit_price="70000",
                )
            ],
            source_path="bang-gia.xlsx",
            sheet_name="Bảng giá",
        )
        product = self.window.product_repository.list_all()[0]
        self.window.editor.apply_product(product)
        model = self.window.editor.model
        description = model.index(0, model.column_for_key("description"))

        model.setData(description, "Giấy A4 nhập thủ công")

        item = self.window.editor.invoice_items()[0]
        self.assertIsNone(item.product_id)
        self.assertEqual(product.code, item.product_code)
        self.assertEqual("Ram", item.unit)
        self.assertEqual("70000", item.unit_price)

    def test_inline_product_suggestion_shows_name_only_and_applies_four_fields(self) -> None:
        self.window._create_invoice()
        self.window.product_repository.import_rows(
            [
                ProductImportRow(
                    source_row=58,
                    name="Giấy Double A ĐL80",
                    unit="Ram",
                    unit_price="98000",
                )
            ],
            source_path="bang-gia.xlsx",
            sheet_name="Bảng giá",
        )
        product = self.window.product_repository.list_all()[0]
        self.window.show()
        self.app.processEvents()
        model = self.window.editor.model
        table = self.window.editor.table
        description = model.index(0, model.column_for_key("description"))
        table.setCurrentIndex(description)
        table.edit(description)
        self.app.processEvents()
        editor = QApplication.focusWidget()
        self.assertIsInstance(editor, ProductSuggestionEditor)
        assert isinstance(editor, ProductSuggestionEditor)
        editor.setText("Giay")
        editor._refresh_suggestions()

        self.assertTrue(editor._suggestions)
        self.assertEqual("Giấy Double A ĐL80", editor._suggestions[0].name)
        self.assertEqual(
            "Giấy Double A ĐL80",
            editor._suggestion_model.index(0, 0).data(Qt.ItemDataRole.DisplayRole),
        )
        self.assertTrue(editor.completer.popup().isVisible())
        QTest.keyClick(editor, Qt.Key.Key_Tab)
        self.app.processEvents()

        item = self.window.editor.invoice_items()[0]
        self.assertEqual(product.name, item.description)
        self.assertEqual(product.code, item.product_code)
        self.assertEqual(product.unit, item.unit)
        self.assertEqual(product.unit_price, item.unit_price)
        self.assertEqual(product.id, item.product_id)

    def test_suggestion_delegate_bolds_only_the_untyped_suffix(self) -> None:
        self.assertEqual(
            ("Giấy", " Double A ĐL80"),
            ProductSuggestionDelegate.completion_parts("Giấy Double A ĐL80", "Giay"),
        )
        self.assertEqual("#17202a", ProductSuggestionDelegate.NORMAL_TEXT_COLOR.name())
        self.assertEqual("#0b3558", ProductSuggestionDelegate.SELECTED_TEXT_COLOR.name())
        self.assertEqual("#ffffff", ProductSuggestionDelegate.NORMAL_BACKGROUND_COLOR.name())
        self.assertEqual("#dceeff", ProductSuggestionDelegate.SELECTED_BACKGROUND_COLOR.name())

    def test_escape_closes_suggestions_before_canceling_cell_edit(self) -> None:
        self.window._create_invoice()
        self.window.product_repository.import_rows(
            [ProductImportRow(source_row=1, name="Giấy A4", unit="Ram", unit_price="70000")],
            source_path="bang-gia.xlsx",
            sheet_name="Bảng giá",
        )
        self.window.show()
        self.app.processEvents()
        model = self.window.editor.model
        index = model.index(0, model.column_for_key("description"))
        table = self.window.editor.table
        table.setCurrentIndex(index)
        table.edit(index)
        self.app.processEvents()
        editor = QApplication.focusWidget()
        self.assertIsInstance(editor, ProductSuggestionEditor)
        assert isinstance(editor, ProductSuggestionEditor)
        editor.setText("Giay")
        editor._refresh_suggestions()
        self.assertTrue(editor.completer.popup().isVisible())

        QTest.keyClick(editor, Qt.Key.Key_Escape)
        self.app.processEvents()

        self.assertFalse(editor.completer.popup().isVisible())
        self.assertEqual("", model.data(index))
        self.assertFalse(editor.isHidden())

    def test_duplicate_suggestion_name_requires_variant_confirmation(self) -> None:
        self.window._create_invoice()
        self.window.product_repository.import_rows(
            [
                ProductImportRow(1, "Laser HP (CF283A)", unit="Hộp", unit_price="2389000"),
                ProductImportRow(2, "Laser HP (CF283A)", unit="Lần", unit_price="95000"),
            ],
            source_path="bang-gia.xlsx",
            sheet_name="Bảng giá",
        )
        self.window.show()
        self.app.processEvents()
        model = self.window.editor.model
        index = model.index(0, model.column_for_key("description"))
        table = self.window.editor.table
        table.setCurrentIndex(index)
        table.edit(index)
        self.app.processEvents()
        editor = QApplication.focusWidget()
        self.assertIsInstance(editor, ProductSuggestionEditor)
        assert isinstance(editor, ProductSuggestionEditor)
        editor.setText("Laser HP CF283A")
        editor._refresh_suggestions()
        suggestion = editor._suggestions[0]
        self.assertEqual(1, editor._suggestion_model.rowCount())
        self.assertEqual(2, len(suggestion.products))
        refill = next(product for product in suggestion.products if product.unit == "Lần")
        refill_label = f"{refill.unit} • {refill.unit_price} • {refill.code}"

        with patch(
            "app.ui.invoice_table.QInputDialog.getItem",
            return_value=(refill_label, True),
        ):
            editor.suggestion_accepted.emit(suggestion)
            self.app.processEvents()

        item = self.window.editor.invoice_items()[0]
        self.assertEqual("Lần", item.unit)
        self.assertEqual("95000", item.unit_price)
        self.assertEqual(refill.id, item.product_id)

    def test_sidebar_image_background_color_reflects_confirmation_status(self) -> None:
        self.window._create_invoice()
        self.window._import_images([self.source_image])
        self._wait_for_background()
        self.app.processEvents()
        self.assertEqual(1, self.window.image_list.count())
        list_item = self.window.image_list.item(0)

        # Unconfirmed image -> yellow background (#fff1cc)
        self.assertEqual("#fff1cc", list_item.background().color().name())

        # Confirm active image -> green background (#d9f4e3)
        self.window.editor.apply_ocr_rows([{"description": "Vật tư 1", "amount": 10000}])
        self.window._confirm_active_image()
        self.app.processEvents()
        self.assertEqual("#d9f4e3", list_item.background().color().name())

        # Modify row data -> invalidates confirmation -> reverts to yellow background (#fff1cc)
        self.window._invalidate_active_confirmation()
        self.app.processEvents()
        self.assertEqual("#fff1cc", list_item.background().color().name())

    def test_reconfirm_cancels_pending_review_and_keeps_image_confirmed(self) -> None:
        self.window._create_invoice()
        self.window._import_images([self.source_image])
        self._wait_for_background()
        image = self.window._selected_image
        self.assertIsNotNone(image)
        assert image is not None
        self.window.repository.update_image_ocr_status(image.id, "review")

        self.window.editor.apply_ocr_rows([{"description": "Vật tư 1"}])
        self.window._confirm_active_image()
        stored = self.window.repository.get_image(image.id)
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertTrue(self.window._is_image_confirmed(stored))

        model = self.window.editor.model
        model.setData(
            model.index(0, model.column_for_key("actual_quantity")), "2"
        )
        stored = self.window.repository.get_image(image.id)
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertFalse(self.window._is_image_confirmed(stored))
        self.assertTrue(self.window._review_timer.isActive())
        self.window._confirm_active_image()

        self.assertFalse(self.window._review_timer.isActive())
        stored = self.window.repository.get_image(image.id)
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertTrue(self.window._is_image_confirmed(stored))
        self.assertTrue(self.window.editor.model.all_content_rows_confirmed())
        self.assertEqual(
            "#d9f4e3",
            self.window.image_list.currentItem().background().color().name(),
        )
        self.assertTrue(self.window._save_current())
        self.assertEqual(
            "confirmed", self.window.repository.get_image(image.id).ocr_status
        )


if __name__ == "__main__":
    unittest.main()
