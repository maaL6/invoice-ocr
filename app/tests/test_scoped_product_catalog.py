from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.database.connection import Database
from app.database.product_repository import ProductRepository
from app.database.repositories import InvoiceRepository
from app.domain.invoice import InvoiceItem
from app.domain.product import ProductImportRow
from app.services.product_matcher import MATCH_OK, MATCH_UNKNOWN, ProductMatcher
from app.services.product_excel_service import ProductExcelService


class ScopedProductCatalogTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temporary.name) / "scoped.sqlite3")
        self.database.initialize()
        self.invoices = InvoiceRepository(self.database)
        self.invoice_a = self.invoices.create()
        self.invoice_b = self.invoices.create()
        self.catalog_a = ProductRepository(self.database, self.invoice_a.id)
        self.catalog_b = ProductRepository(self.database, self.invoice_b.id)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    @staticmethod
    def _paper(price: str) -> ProductImportRow:
        return ProductImportRow(
            1,
            "Giấy A4 Double A",
            unit="Ram",
            specification="Định lượng 80gsm",
            unit_price=price,
        )

    def test_same_product_has_independent_prices_and_ids_per_invoice(self) -> None:
        self.catalog_a.import_rows(
            [self._paper("70000")], source_path="q3.xlsx", sheet_name="Data"
        )
        self.catalog_b.import_rows(
            [self._paper("75000")], source_path="q4.xlsx", sheet_name="Data"
        )

        product_a = self.catalog_a.list_all()[0]
        product_b = self.catalog_b.list_all()[0]

        self.assertNotEqual(product_a.id, product_b.id)
        self.assertEqual(product_a.product_key, product_b.product_key)
        self.assertEqual("70000", product_a.unit_price)
        self.assertEqual("75000", product_b.unit_price)
        self.assertIsNone(self.catalog_a.get(product_b.id))
        self.assertIsNone(self.catalog_b.get(product_a.id))

    def test_learned_alias_is_global_but_resolves_to_the_active_catalog_price(self) -> None:
        self.catalog_a.import_rows(
            [self._paper("70000")], source_path="q3.xlsx", sheet_name="Data"
        )
        self.catalog_b.import_rows(
            [self._paper("75000")], source_path="q4.xlsx", sheet_name="Data"
        )
        product_a = self.catalog_a.list_all()[0]
        ProductMatcher(self.catalog_a).learn("giay double a tam muoi", product_a.id)

        result = ProductMatcher(self.catalog_b).match_item("GIAY DOUBLE A TAM MUOI")

        self.assertEqual(MATCH_OK, result.status)
        self.assertIsNotNone(result.product)
        self.assertEqual("75000", result.product.unit_price)  # type: ignore[union-attr]
        self.assertEqual(self.invoice_b.id, result.product.invoice_id)  # type: ignore[union-attr]

    def test_global_alias_does_not_leak_a_product_missing_from_current_catalog(self) -> None:
        self.catalog_a.import_rows(
            [self._paper("70000")], source_path="q3.xlsx", sheet_name="Data"
        )
        product_a = self.catalog_a.list_all()[0]
        ProductMatcher(self.catalog_a).learn("giay double a tam muoi", product_a.id)
        self.catalog_b.import_rows(
            [ProductImportRow(1, "Bút bi xanh", unit="Cái", unit_price="5000")],
            source_path="q4.xlsx",
            sheet_name="Data",
        )

        result = ProductMatcher(self.catalog_b).match_item("giay double a tam muoi")

        self.assertEqual(MATCH_UNKNOWN, result.status)
        self.assertIsNone(result.product)

    def test_replacing_catalog_unlinks_removed_product_without_losing_row_values(self) -> None:
        self.catalog_a.import_rows(
            [
                self._paper("70000"),
                ProductImportRow(2, "Bút bi xanh", unit="Cái", unit_price="5000"),
            ],
            source_path="old.xlsx",
            sheet_name="Data",
        )
        pen = next(product for product in self.catalog_a.list_all() if product.name == "Bút bi xanh")
        self.invoices.replace_items(
            self.invoice_a.id,
            [
                InvoiceItem(
                    id="row-1",
                    invoice_id=self.invoice_a.id,
                    image_id="",
                    line_number=1,
                    description=pen.name,
                    product_code=pen.code,
                    unit=pen.unit,
                    actual_quantity="2",
                    unit_price=pen.unit_price,
                    amount="10000",
                    product_id=pen.id,
                )
            ],
        )

        result = self.catalog_a.import_rows(
            [self._paper("72000")],
            source_path="new.xlsx",
            sheet_name="Data",
            replace_catalog=True,
        )
        saved = self.invoices.list_items(self.invoice_a.id)[0]

        self.assertEqual(2, result.removed)
        self.assertIsNone(saved.product_id)
        self.assertEqual("Bút bi xanh", saved.description)
        self.assertEqual("5000", saved.unit_price)
        self.assertEqual("10000", saved.amount)

    def test_replacing_catalog_recreates_and_reprices_linked_rows_in_one_profile(self) -> None:
        self.catalog_a.import_rows(
            [self._paper("70000")], source_path="old-a.xlsx", sheet_name="Data"
        )
        self.catalog_b.import_rows(
            [self._paper("99000")], source_path="old-b.xlsx", sheet_name="Data"
        )
        old_product_a = self.catalog_a.list_all()[0]
        product_b = self.catalog_b.list_all()[0]
        self.invoices.replace_items(
            self.invoice_a.id,
            [
                InvoiceItem(
                    id="priced-row-a",
                    invoice_id=self.invoice_a.id,
                    image_id="",
                    line_number=1,
                    description="Tên sản phẩm đã nhập trong hóa đơn",
                    product_code=old_product_a.code,
                    unit="Ram",
                    actual_quantity="2",
                    unit_price="70000",
                    amount="140000",
                    product_id=old_product_a.id,
                    price_overridden=1,
                )
            ],
        )

        result = self.catalog_a.import_rows(
            [self._paper("72000")],
            source_path="new-a.xlsx",
            sheet_name="Data",
            replace_catalog=True,
        )

        new_product_a = self.catalog_a.list_all()[0]
        saved = self.invoices.list_items(self.invoice_a.id)[0]
        self.assertNotEqual(old_product_a.id, new_product_a.id)
        self.assertEqual(old_product_a.code, new_product_a.code)
        self.assertEqual(1, result.removed)
        self.assertEqual(1, result.relinked)
        self.assertEqual(1, result.repriced)
        self.assertEqual(new_product_a.id, saved.product_id)
        self.assertEqual("Tên sản phẩm đã nhập trong hóa đơn", saved.description)
        self.assertEqual("72000", saved.unit_price)
        self.assertEqual("144000", saved.amount)
        self.assertEqual(0, saved.price_overridden)
        self.assertEqual("99000", self.catalog_b.list_all()[0].unit_price)
        self.assertEqual(product_b.id, self.catalog_b.list_all()[0].id)
        with self.database.connect() as connection:
            imports_a = connection.execute(
                "SELECT COUNT(*) FROM product_imports WHERE invoice_id = ?",
                (self.invoice_a.id,),
            ).fetchone()[0]
            imports_b = connection.execute(
                "SELECT COUNT(*) FROM product_imports WHERE invoice_id = ?",
                (self.invoice_b.id,),
            ).fetchone()[0]
        self.assertEqual(1, imports_a)
        self.assertEqual(1, imports_b)

    def test_deleting_invoice_cascades_catalog_but_preserves_global_alias_knowledge(self) -> None:
        self.catalog_a.import_rows(
            [self._paper("70000")], source_path="q3.xlsx", sheet_name="Data"
        )
        self.catalog_b.import_rows(
            [self._paper("75000")], source_path="q4.xlsx", sheet_name="Data"
        )
        product_a = self.catalog_a.list_all()[0]
        ProductMatcher(self.catalog_a).learn("giay double a tam muoi", product_a.id)

        self.assertTrue(self.invoices.delete(self.invoice_a.id))

        self.assertEqual(0, self.catalog_a.count())
        self.assertEqual(1, self.catalog_b.count())
        with self.database.connect() as connection:
            aliases = connection.execute(
                "SELECT COUNT(*) FROM global_product_aliases "
                "WHERE normalized_alias = 'giay double a tam muoi'"
            ).fetchone()[0]
            imports_a = connection.execute(
                "SELECT COUNT(*) FROM product_imports WHERE invoice_id = ?",
                (self.invoice_a.id,),
            ).fetchone()[0]
        self.assertEqual(1, aliases)
        self.assertEqual(0, imports_a)

    def test_strict_catalog_rejects_import_without_an_open_invoice(self) -> None:
        catalog = ProductRepository(self.database)
        with self.assertRaisesRegex(ValueError, "mở một hồ sơ"):
            catalog.import_rows(
                [self._paper("70000")], source_path="q3.xlsx", sheet_name="Data"
            )

    def test_database_rejects_cross_invoice_product_link(self) -> None:
        self.catalog_a.import_rows(
            [self._paper("70000")], source_path="q3.xlsx", sheet_name="Data"
        )
        foreign_product = self.catalog_a.list_all()[0]
        with self.assertRaisesRegex(sqlite3.IntegrityError, "does not belong"):
            self.invoices.replace_items(
                self.invoice_b.id,
                [
                    InvoiceItem(
                        id="cross-scope-row",
                        invoice_id=self.invoice_b.id,
                        image_id="",
                        line_number=1,
                        description=foreign_product.name,
                        product_id=foreign_product.id,
                    )
                ],
            )

    def test_two_reference_quotes_remain_isolated_with_real_price_differences(self) -> None:
        sample_dir = Path(__file__).parents[2] / "sample_data"
        q3 = sample_dir / "BAO-GIA-Q3.26-124-HQV.xlsx"
        q4 = sample_dir / "BAO-GIA-Q4.25-124-HQV.xlsx"
        if not q3.is_file() or not q4.is_file():
            self.skipTest("Hai file báo giá tham chiếu không có trong checkout")
        excel = ProductExcelService()
        preview_q3 = excel.preview(q3)
        preview_q4 = excel.preview(q4)
        self.catalog_a.import_rows(
            preview_q3.rows,
            source_path=preview_q3.source_path,
            sheet_name=preview_q3.sheet_name,
        )
        self.catalog_b.import_rows(
            preview_q4.rows,
            source_path=preview_q4.source_path,
            sheet_name=preview_q4.sheet_name,
        )

        products_q3 = {product.product_key: product for product in self.catalog_a.list_all(limit=2000)}
        products_q4 = {product.product_key: product for product in self.catalog_b.list_all(limit=2000)}
        common_keys = products_q3.keys() & products_q4.keys()
        changed_prices = {
            key
            for key in common_keys
            if products_q3[key].unit_price != products_q4[key].unit_price
        }

        self.assertEqual(280, len(products_q3))
        self.assertEqual(271, len(products_q4))
        self.assertGreaterEqual(len(common_keys), 250)
        self.assertGreaterEqual(len(changed_prices), 50)
        self.assertTrue(
            all(product.invoice_id == self.invoice_a.id for product in products_q3.values())
        )
        self.assertTrue(
            all(product.invoice_id == self.invoice_b.id for product in products_q4.values())
        )


if __name__ == "__main__":
    unittest.main()
