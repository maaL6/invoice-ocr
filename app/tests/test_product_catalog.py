from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from openpyxl import Workbook

from app.database.connection import Database
from app.database.product_repository import ProductRepository
from app.domain.product import ProductImportRow, normalize_product_text
from app.services.product_excel_service import ProductExcelService


class ProductCatalogTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        database = Database(Path(self.temp_dir.name) / "test.sqlite3")
        database.initialize()
        self.repository = ProductRepository(database, allow_unscoped=True)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_vietnamese_name_normalization_is_stable_for_ocr(self) -> None:
        self.assertEqual(
            "giay indo ik plus a4 dl70",
            normalize_product_text("Giấy Indo IK Plus A4 ĐL70"),
        )
        self.assertEqual(
            normalize_product_text("Mực in Epson—T6731"),
            normalize_product_text("Muc in Epson T6731"),
        )

    def test_import_updates_existing_product_and_keeps_price_history(self) -> None:
        first = ProductImportRow(
            source_row=12,
            name="Giấy Indo IK Plus A4 ĐL70",
            category="Văn phòng phẩm > Giấy",
            unit="Ram",
            origin="Indo",
            specification="Định lượng 70gsm",
            unit_price="70000",
        )
        result = self.repository.import_rows(
            [first], source_path="bao-gia-q1.xlsx", sheet_name="Bảng giá"
        )
        self.assertEqual(1, result.created)
        product = self.repository.list_all()[0]
        self.assertEqual("SP-000001", product.code)
        self.assertEqual("70000", product.unit_price)
        self.assertEqual(1, self.repository.price_history_count(product.id))

        changed = replace(first, source_row=18, unit_price="75000")
        result = self.repository.import_rows(
            [changed], source_path="bao-gia-q2.xlsx", sheet_name="Bảng giá"
        )
        self.assertEqual(1, result.updated)
        self.assertEqual(1, result.price_changes)
        product = self.repository.list_all()[0]
        self.assertEqual("SP-000001", product.code)
        self.assertEqual("75000", product.unit_price)
        self.assertEqual(2, self.repository.price_history_count(product.id))

    def test_confirmed_ocr_alias_can_be_matched(self) -> None:
        row = ProductImportRow(
            source_row=2,
            name="Mực in Epson Stylus 1390",
            unit="Hộp",
            specification="Epson T0851..56/1221…26",
            unit_price="450000",
        )
        self.repository.import_rows([row], source_path="gia.xlsx", sheet_name="Data")
        product = self.repository.list_all()[0]
        self.repository.add_alias(product.id, "Muc Epson StyIus 139O")

        matches = self.repository.match_ocr_name("Muc Epson StyIus 139O")

        self.assertTrue(matches)
        self.assertEqual(product.id, matches[0].product.id)
        self.assertEqual(1.0, matches[0].score)

    def test_ocr_row_context_disambiguates_products_with_the_same_name(self) -> None:
        products = [
            ProductImportRow(
                source_row=13,
                name="Laser HP (CF283A)",
                unit="Hộp",
                specification="HP M127FN, MFP M225dw",
                unit_price="2389000",
            ),
            ProductImportRow(
                source_row=43,
                name="Laser HP (CF283A)",
                unit="Lần",
                specification="HP M127FN, MFP M225dw",
                unit_price="95000",
            ),
        ]
        self.repository.import_rows(
            products, source_path="bao-gia.xlsx", sheet_name="Bảng giá"
        )

        cartridge = self.repository.match_ocr_row(
            "Laser HP CF283A", unit="Hop", unit_price="2.389.000"
        )
        refill = self.repository.match_ocr_row(
            "Laser HP CF283A", unit="Lan", unit_price="95000"
        )

        self.assertEqual("Hộp", cartridge[0].product.unit)
        self.assertEqual("2389000", cartridge[0].product.unit_price)
        self.assertEqual("Lần", refill[0].product.unit)
        self.assertEqual("95000", refill[0].product.unit_price)

    def test_excel_parser_detects_repeated_headers_and_categories(self) -> None:
        path = Path(self.temp_dir.name) / "sample.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Bảng giá"
        sheet.append(["I. MỰC IN"])
        sheet.append(["STT", "Tên mặt hàng", "Đơn vị tính", "Xuất xứ", "Loại máy in tương thích", "Số lượng bản in", "Đơn giá", "Ghi chú"])
        sheet.append([1, "Laser HP Q7553A", "Hộp", "Japan", "HP P2015", 2000, 2500000, "Phải đặt trước"])
        sheet.append(["II. VĂN PHÒNG PHẨM"])
        sheet.append(["CÁC LOẠI GIẤY"])
        sheet.append(["STT", "TÊN SẢN PHẨM", "ĐƠN VỊ TÍNH", "XUẤT XỨ", "QUY CÁCH", None, "GIÁ", "GHI CHÚ"])
        sheet.append([1, "Giấy A4", "Ram", "Indo", "70gsm", None, 70000, "từ 1/4/2026"])
        workbook.save(path)

        preview = ProductExcelService().preview(path)

        self.assertEqual((2, 6), preview.header_rows)
        self.assertEqual(2, len(preview.rows))
        self.assertEqual("I. MỰC IN", preview.rows[0].category)
        self.assertEqual("II. VĂN PHÒNG PHẨM > CÁC LOẠI GIẤY", preview.rows[1].category)
        self.assertEqual("2026-04-01", preview.rows[1].effective_date)

    def test_real_reference_workbook_yields_expected_product_count(self) -> None:
        sample = Path(__file__).parents[2] / "sample" / "BAO GIA Q2.26 -124 HQV.xlsx"
        if not sample.is_file():
            self.skipTest("File tham chiếu không có trong checkout này")

        preview = ProductExcelService().preview(sample)

        self.assertEqual("Bảng giá VPP", preview.sheet_name)
        self.assertEqual((10, 50), preview.header_rows)
        self.assertEqual(279, len(preview.rows))
        self.assertEqual("I. MỰC IN > MỰC IN LASER ĐEN TRẮNG HP, Canon, Epson", preview.rows[0].category)
        self.assertEqual("Laser HP Q7553A", preview.rows[0].name)
        self.assertEqual("2500000", preview.rows[0].unit_price)
        self.assertEqual("2026-04-01", preview.rows[-1].effective_date)

        result = self.repository.import_rows(
            preview.rows,
            source_path=preview.source_path,
            sheet_name=preview.sheet_name,
        )
        self.assertEqual(278, result.created)
        self.assertEqual(1, result.unchanged)
        self.assertEqual(278, self.repository.count())
        codes = {product.code for product in self.repository.list_all(limit=1000)}
        self.assertIn("SP-000001", codes)
        self.assertIn("SP-000278", codes)
        self.assertEqual(278, len(codes))
        canon = self.repository.list_all("may tinh canon as 1200")
        self.assertEqual(1, len(canon))
        self.assertEqual("Nhat", canon[0].origin)


if __name__ == "__main__":
    unittest.main()
