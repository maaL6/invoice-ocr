from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from app.ocr_lab.api_client import (  # noqa: E402
    ApiExchange,
    ModelListResult,
    OcrRunResult,
)
from app.ocr_lab.main_window import OcrLabWindow  # noqa: E402
from app.ocr_lab.models import OcrTableResult, OcrTableRow  # noqa: E402
from app.ocr_lab.profile_store import ApiProfileStore  # noqa: E402
from app.ocr_lab.session_store import OcrSessionStore  # noqa: E402
from app.database.connection import Database  # noqa: E402
from app.database.product_repository import ProductRepository  # noqa: E402
from app.domain.product import ProductImportRow  # noqa: E402


class _FakeApiClient:
    def __init__(self) -> None:
        self.received_image = b""
        self.run_count = 0

    def run(self, _profile: object, image_bytes: bytes, **_kwargs: object) -> OcrRunResult:
        self.received_image = image_bytes
        self.run_count += 1
        canonical = OcrTableResult(
            status="success",
            rows=(
                OcrTableRow(
                    line_number=1,
                    description="Giấy A4",
                    unit="Ram",
                    requested_quantity="85",
                    actual_quantity="85",
                    confidence=0.95,
                ),
            ),
        )
        return OcrRunResult(
            canonical,
            ApiExchange(200, 42, "application/json", canonical.to_json(), {}),
        )

    def fetch_models(
        self, _profile: object, **_kwargs: object
    ) -> ModelListResult:
        return ModelListResult(
            ("vision-large", "vision-small"),
            "https://example.test/v1/models",
            200,
            25,
        )


class _FakeExcelExportService:
    def __init__(self) -> None:
        self.calls: list[tuple[Path, Path, list[object], object]] = []

    def export(
        self,
        template_path: Path,
        output_path: Path,
        rows: list[object],
        metadata: object,
    ) -> Path:
        self.calls.append((template_path, output_path, rows, metadata))
        return output_path


class OcrLabUiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.source = root / "sample.png"
        image = Image.new("RGB", (480, 320), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((30, 40, 450, 290), outline="black", width=3)
        draw.line((30, 110, 450, 110), fill="black", width=2)
        image.save(self.source)
        self.api_client = _FakeApiClient()
        database = Database(root / "ocr-lab.sqlite3")
        database.initialize()
        self.product_repository = ProductRepository(database, allow_unscoped=True)
        self.session_store = OcrSessionStore(database)
        self.window = OcrLabWindow(
            ApiProfileStore(root / "profiles.json"),
            self.api_client,  # type: ignore[arg-type]
            self.product_repository,
            self.session_store,
        )
        self.window.company_name_input.setText("Công ty mặc định")
        self.window.company_address_input.setText("Địa chỉ mặc định")
        self.window.tax_id_input.setText("0101234567")
        self.window.export_date_input.setText("26.7.2026")
    def tearDown(self) -> None:
        self._wait_for_background()
        self.window.close()
        self.window.deleteLater()
        self.temporary.cleanup()

    def _wait_for_background(self) -> None:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            self.app.processEvents()
            if not self.window._background_tasks:
                return
            time.sleep(0.01)
        self.fail("Tác vụ nền OCR Lab không hoàn tất.")

    def test_image_can_be_edited_and_ocr_returns_the_fixed_table(self) -> None:
        self.assertEqual("Chưa gửi request", self.window.request_status.text())
        self.assertEqual("idle", self.window.request_status.property("state"))

        errors = self.window.add_images([self.source])
        self._wait_for_background()

        self.assertEqual([], errors)
        self.assertTrue(self.window.image_viewer.view.has_image())
        self.window._begin_image_edit()
        self.window._rotate_image_edit(90)
        self._wait_for_background()
        self.window._save_image_edit()
        self._wait_for_background()

        self.window.endpoint.setText("https://example.test/ocr")
        self.window.model.setEditText("vision-model")
        self.window._run_ocr()
        self._wait_for_background()

        self.assertTrue(self.api_client.received_image.startswith(b"\xff\xd8"))
        self.assertEqual(1, self.window.result_table.rowCount())
        self.assertEqual("Giấy A4", self.window.result_table.item(0, 1).text())
        self.assertIn('"schema_version": "invoice-table/1.0"', self.window.canonical_view.toPlainText())
        self.assertIn("POST OCR", self.window.request_status.text())
        self.assertIn("HTTP 200", self.window.request_status.text())
        self.assertIn("1 dòng", self.window.request_status.text())
        self.assertEqual("success", self.window.request_status.property("state"))

    def test_fetch_models_populates_the_editable_model_selector(self) -> None:
        self.window.endpoint.setText(
            "https://example.test/v1/chat/completions"
        )

        self.window._fetch_models()
        self._wait_for_background()

        self.assertEqual(2, self.window.model.count())
        self.assertEqual("vision-large", self.window.model.itemText(0))
        self.assertIn("GET models", self.window.request_status.text())
        self.assertIn("HTTP 200", self.window.request_status.text())
        self.assertIn("2 model", self.window.request_status.text())
        self.assertEqual("success", self.window.request_status.property("state"))

    def test_ocr_result_is_matched_and_exported_as_phase_two_json(self) -> None:
        self.product_repository.import_rows(
            [ProductImportRow(1, "Giấy A4", unit="Ram", unit_price="70000")],
            source_path="bang-gia.xlsx",
            sheet_name="Data",
        )
        self.window.product_matcher.reload_cache()  # type: ignore[union-attr]
        self.window._refresh_catalog_status()
        self.window.add_images([self.source])
        self._wait_for_background()
        self.window.endpoint.setText("https://example.test/ocr")
        self.window.model.setEditText("vision-model")

        self.window._run_ocr()
        self._wait_for_background()

        self.assertEqual(1, self.window.match_table.rowCount())
        self.assertEqual("OK", self.window.match_table.item(0, 7).text())
        exported = self.window.matched_result_dict()
        self.assertEqual("invoice-table-matched/2.0", exported["schema_version"])
        self.assertEqual("SP-000001", exported["rows"][0]["product_code"])  # type: ignore[index]
        self.assertEqual("70000", exported["rows"][0]["unit_price"])  # type: ignore[index]

    def test_manual_ocr_code_correction_rematches_and_reaudits(self) -> None:
        self.product_repository.import_rows(
            [
                ProductImportRow(1, "Mực Epson 024", unit="Hộp", unit_price="24000"),
                ProductImportRow(2, "Mực Epson 027", unit="Hộp", unit_price="27000"),
            ],
            source_path="bang-gia.xlsx",
            sheet_name="Data",
        )
        self.window.product_matcher.reload_cache()  # type: ignore[union-attr]
        canonical = OcrTableResult(
            status="success",
            rows=(
                OcrTableRow(
                    1,
                    description="Mực Epson",
                    product_code="027",
                    unit="Hộp",
                    actual_quantity="1",
                    unit_price="27000",
                    amount="27000",
                ),
            ),
        )
        self.window._show_ocr_result(
            OcrRunResult(canonical, ApiExchange(200, 5, "application/json", "{}", {}))
        )

        self.assertEqual("Mực Epson 027", self.window._match_results[0].product.name)  # type: ignore[union-attr]
        self.window.result_table.item(0, 2).setText("024")

        self.assertEqual("Mực Epson 024", self.window._match_results[0].product.name)  # type: ignore[union-attr]
        self.assertEqual("WARNING_PRICE", self.window._audit_results[0].status)
        self.assertIn((0, "product_code"), self.window._manual_edits)
        self.assertTrue(self.window.reset_ocr_edits_button.isEnabled())

        self.window.result_table.item(0, 6).setText("24000")
        self.window.result_table.item(0, 7).setText("24000")
        self.assertEqual("OK", self.window._audit_results[0].status)
        audit_payload = self.window.audit_result_dict()
        self.assertEqual("invoice-audit/3.0", audit_payload["schema_version"])
        self.assertEqual(3, len(audit_payload["manual_corrections"]))  # type: ignore[arg-type]
        code_correction = next(
            item
            for item in audit_payload["manual_corrections"]  # type: ignore[union-attr]
            if item["field"] == "product_code"
        )
        self.assertEqual("024", code_correction["corrected"])

    def test_prompt_panel_defaults_to_system_and_can_select_user_role(self) -> None:
        self.assertTrue(self.window.prompt_panel.isHidden())
        self.assertEqual("system", self.window.prompt_role.currentData())

        self.window.prompt_toggle.setChecked(True)
        self.window.prompt_role.setCurrentIndex(
            self.window.prompt_role.findData("user")
        )
        profile = self.window._profile_from_form()

        self.assertFalse(self.window.prompt_panel.isHidden())
        self.assertEqual("user", profile.prompt_role)
        self.assertIn("schema_version", profile.prompt_text)

    def test_common_file_fields_are_visually_separate_from_image_fields(self) -> None:
        self.assertEqual(
            "THÔNG TIN CHUNG CỦA FILE EXCEL",
            self.window.common_export_group.title(),
        )
        self.assertEqual(
            "THÔNG TIN RIÊNG CỦA ẢNH ĐANG CHỌN",
            self.window.image_metadata_group.title(),
        )
        self.assertIs(
            self.window.export_date_input.parentWidget(),
            self.window.common_export_group,
        )
        self.assertIs(
            self.window.document_date_input.parentWidget(),
            self.window.image_metadata_group,
        )

    def test_export_date_is_saved_as_a_session_setting(self) -> None:
        self.window.export_date_input.setText("24.7.2026")
        self.window._export_metadata_changed()

        self.assertEqual("24.7.2026", self.session_store.get_setting("export_date"))

    def test_switching_images_restores_saved_ocr_rows_and_metadata(self) -> None:
        second = Path(self.temporary.name) / "second.png"
        Image.new("RGB", (320, 240), "white").save(second)
        self.product_repository.import_rows(
            [ProductImportRow(1, "Giấy A4", unit="Ram", unit_price="70000")],
            source_path="bang-gia.xlsx",
            sheet_name="Data",
        )
        self.window.product_matcher.reload_cache()  # type: ignore[union-attr]
        self.window.add_images([self.source, second])
        self._wait_for_background()
        self.window.endpoint.setText("https://example.test/ocr")
        self.window.model.setEditText("vision-model")
        self.window._run_ocr()
        self._wait_for_background()
        self.window.document_date_input.setText("26/07/2026")
        self.window.note_input.setText("E.Diệp T3N5T")
        self.window._metadata_changed()
        self.window._save_document_to_batch()

        self.assertEqual(2, self.api_client.run_count)
        self.assertEqual(1, self.window.image_list.currentRow())
        self.window.image_list.setCurrentRow(0)

        self.assertEqual(1, self.window.result_table.rowCount())
        self.assertEqual("Giấy A4", self.window.result_table.item(0, 1).text())
        self.assertEqual("26.7.2026", self.window.document_date_input.text())
        self.assertEqual("E.Diệp T3N5T", self.window.note_input.text())
        self.assertEqual(1, self.session_store.batch_count())

    def test_user_can_switch_away_from_unsaved_ocr_result(self) -> None:
        second = Path(self.temporary.name) / "second.png"
        Image.new("RGB", (320, 240), "white").save(second)
        self.window.add_images([self.source, second])
        self._wait_for_background()
        self.window.endpoint.setText("https://example.test/ocr")
        self.window.model.setEditText("vision-model")
        self.window._run_ocr()
        self._wait_for_background()

        self.window.image_list.setCurrentRow(1)

        self.assertEqual(1, self.window.image_list.currentRow())
        self.assertEqual(1, self.window.result_table.rowCount())

    def test_delete_ocr_row_renumbers_remaining_rows(self) -> None:
        canonical = OcrTableResult(
            status="success",
            rows=(
                OcrTableRow(1, description="Dòng bỏ"),
                OcrTableRow(2, description="Dòng giữ A"),
                OcrTableRow(3, description="Dòng giữ B"),
            ),
        )
        self.window._show_ocr_result(
            OcrRunResult(canonical, ApiExchange(200, 5, "application/json", "{}", {}))
        )
        self.window.result_table.selectRow(0)

        self.window._delete_selected_ocr_rows()

        self.assertEqual(2, self.window.result_table.rowCount())
        self.assertEqual("1", self.window.result_table.item(0, 0).text())
        self.assertEqual("Dòng giữ A", self.window.result_table.item(0, 1).text())
        self.assertEqual("2", self.window.result_table.item(1, 0).text())
        self.assertTrue(self.window.reset_ocr_edits_button.isEnabled())

    def test_date_and_note_are_optional_when_saving_to_batch(self) -> None:
        self.product_repository.import_rows(
            [ProductImportRow(1, "Giấy A4", unit="Ram", unit_price="70000")],
            source_path="bang-gia.xlsx",
            sheet_name="Data",
        )
        self.window.product_matcher.reload_cache()  # type: ignore[union-attr]
        self.window.add_images([self.source])
        self._wait_for_background()
        self.window.endpoint.setText("https://example.test/ocr")
        self.window.model.setEditText("vision-model")
        self.window._run_ocr()
        self._wait_for_background()

        self.window.document_date_input.clear()
        self.window.note_input.clear()
        self.window._save_document_to_batch()

        image = self.window.image_list.item(0).data(Qt.ItemDataRole.UserRole)
        self.assertTrue(image.added_to_batch)
        self.assertEqual("", image.document_date)
        self.assertEqual("", image.note_text)

    def test_images_can_be_sorted_naturally_and_moved(self) -> None:
        paths = []
        for name in ("invoice10.png", "invoice2.png", "invoice1.png"):
            path = Path(self.temporary.name) / name
            Image.new("RGB", (160, 120), "white").save(path)
            paths.append(path)
        self.window.add_images(paths)
        self._wait_for_background()

        self.window._sort_images_by_name()
        names = [
            self.window.image_list.item(index)
            .data(Qt.ItemDataRole.UserRole)
            .path.name
            for index in range(self.window.image_list.count())
        ]
        self.assertEqual(["invoice1.png", "invoice2.png", "invoice10.png"], names)

        self.window.image_list.setCurrentRow(2)
        self.window._move_selected_image(-1)
        names = [
            self.window.image_list.item(index)
            .data(Qt.ItemDataRole.UserRole)
            .path.name
            for index in range(self.window.image_list.count())
        ]
        self.assertEqual(["invoice1.png", "invoice10.png", "invoice2.png"], names)

    def test_save_all_reexports_to_last_path_with_company_metadata(self) -> None:
        self.product_repository.import_rows(
            [ProductImportRow(1, "Giấy A4", unit="Ram", unit_price="70000")],
            source_path="bang-gia.xlsx",
            sheet_name="Data",
        )
        self.window.product_matcher.reload_cache()  # type: ignore[union-attr]
        self.window.add_images([self.source])
        self._wait_for_background()
        self.window.endpoint.setText("https://example.test/ocr")
        self.window.model.setEditText("vision-model")
        self.window._run_ocr()
        self._wait_for_background()
        self.window.company_name_input.setText("Công ty thử nghiệm")
        self.window.company_address_input.setText("Địa chỉ giữ nguyên")
        self.window.tax_id_input.setText("MST: 0109998888")
        self.window.export_date_input.setText("25.7.2026")
        output = Path(self.temporary.name) / "previous-export.xlsx"
        output.touch()
        self.window._last_export_path = str(output)
        exporter = _FakeExcelExportService()
        self.window.excel_export_service = exporter  # type: ignore[assignment]
        matcher = self.window.product_matcher
        self.assertIsNotNone(matcher)
        original_match_rows = matcher.match_rows  # type: ignore[union-attr]

        def slow_match_rows(rows: object) -> object:
            time.sleep(0.35)
            return original_match_rows(rows)  # type: ignore[arg-type]

        with (
            patch.object(QMessageBox, "information", return_value=None),
            patch.object(
                matcher,
                "match_rows",
                side_effect=slow_match_rows,
            ) as match_rows,
        ):
            started = time.monotonic()
            self.window._save_all_and_reexport()
            returned_after = time.monotonic() - started
            self.assertLess(returned_after, 0.2)
            self.assertTrue(self.window._batch_export_running)
            self._wait_for_background()

        self.assertEqual(1, len(exporter.calls))
        self.assertEqual(1, match_rows.call_count)
        _template, exported_path, rows, metadata = exporter.calls[0]
        self.assertEqual(
            (Path(self.temporary.name) / "previous-export (2).xlsx").resolve(),
            exported_path,
        )
        self.assertEqual(1, len(rows))
        self.assertEqual("CÔNG TY THỬ NGHIỆM", metadata.company_name)
        self.assertEqual("Địa chỉ giữ nguyên", metadata.company_address)
        self.assertEqual("25.7.2026", metadata.created_date)
        self.assertTrue(
            self.window.image_list.item(0)
            .data(Qt.ItemDataRole.UserRole)
            .added_to_batch
        )

    def test_company_address_and_tax_id_are_required_before_batch_save(self) -> None:
        self.product_repository.import_rows(
            [ProductImportRow(1, "Giấy A4", unit="Ram", unit_price="70000")],
            source_path="bang-gia.xlsx",
            sheet_name="Data",
        )
        self.window.product_matcher.reload_cache()  # type: ignore[union-attr]
        self.window.add_images([self.source])
        self._wait_for_background()
        self.window.endpoint.setText("https://example.test/ocr")
        self.window.model.setEditText("vision-model")
        self.window._run_ocr()
        self._wait_for_background()
        self.window.company_name_input.clear()
        self.window.company_address_input.clear()
        self.window.tax_id_input.clear()

        with patch.object(QMessageBox, "warning", return_value=None) as warning:
            self.window._save_document_to_batch()

        self.assertTrue(warning.called)
        self.assertFalse(
            self.window.image_list.item(0)
            .data(Qt.ItemDataRole.UserRole)
            .added_to_batch
        )

    def test_google_ai_is_a_separate_ready_to_use_configuration(self) -> None:
        google_index = next(
            index
            for index in range(self.window.profile_combo.count())
            if getattr(
                self.window.profile_combo.itemData(index),
                "request_mode",
                "",
            )
            == "google_gemini"
        )

        self.window.profile_combo.setCurrentIndex(google_index)

        self.assertEqual("google_gemini", self.window.request_mode.currentData())
        self.assertEqual(
            "https://generativelanguage.googleapis.com/v1beta/interactions",
            self.window.endpoint.text(),
        )
        self.assertEqual("gemini-3.5-flash", self.window.model.currentText())
        self.assertEqual("system", self.window.prompt_role.currentData())
        self.assertTrue(self.window.fetch_models_button.isEnabled())


if __name__ == "__main__":
    unittest.main()
