from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from app.database.connection import Database
from app.database.product_repository import ProductRepository
from app.domain.product import ProductImportRow
from app.services.product_matcher import (
    MATCH_OK,
    MATCH_UNKNOWN,
    ProductMatcher,
)


class ProductMatcherTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        database = Database(Path(self.temporary.name) / "products.sqlite3")
        database.initialize()
        self.repository = ProductRepository(database)
        self.repository.import_rows(
            [
                ProductImportRow(
                    1,
                    "Bút ký Pentel",
                    unit="Cây",
                    specification="Vỏ nhựa màu xanh",
                    unit_price="48000",
                ),
                ProductImportRow(
                    2,
                    "Bút ký Pentel",
                    unit="Cây",
                    specification="Vỏ nhôm màu đỏ",
                    unit_price="65000",
                ),
                ProductImportRow(
                    3,
                    "Băng dính 2cm",
                    unit="Cuộn",
                    unit_price="8000",
                ),
            ],
            source_path="bang-gia.xlsx",
            sheet_name="Data",
        )
        self.matcher = ProductMatcher(self.repository)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_fuzzy_typo_is_accepted_without_an_alias(self) -> None:
        result = self.matcher.match_item("bot ky pentel", unit_price="48000")

        self.assertEqual(MATCH_OK, result.status)
        self.assertEqual("48000", result.product.unit_price)  # type: ignore[union-attr]
        self.assertGreaterEqual(result.score, 80)

    def test_variant_suffix_and_price_choose_the_correct_variant(self) -> None:
        result = self.matcher.match_item(
            "Bút ký Pentel vỏ nhôm màu đỏ",
            unit="cây",
            unit_price="65.000",
        )

        self.assertEqual(MATCH_OK, result.status)
        self.assertEqual("65000", result.product.unit_price)  # type: ignore[union-attr]
        self.assertEqual("Vỏ nhôm màu đỏ", result.product.specification)  # type: ignore[union-attr]

    def test_catalog_specification_outweighs_a_conflicting_price(self) -> None:
        result = self.matcher.match_item(
            "Bút ký Pentel",
            specification="Vỏ nhôm màu đỏ",
            unit="cây",
            unit_price="48.000",
        )

        self.assertEqual(MATCH_OK, result.status)
        self.assertEqual("Vỏ nhôm màu đỏ", result.product.specification)  # type: ignore[union-attr]
        self.assertEqual("65000", result.product.unit_price)  # type: ignore[union-attr]

    def test_user_confirmation_is_learned_as_an_exact_alias(self) -> None:
        first = self.matcher.match_item("bắp 2cm")
        target = next(
            product
            for product in self.repository.list_all()
            if product.name == "Băng dính 2cm"
        )
        learned = self.matcher.learn("bắp 2cm", target.id)
        next_time = self.matcher.match_item("BẮP--2cm")

        self.assertEqual(MATCH_UNKNOWN, first.status)
        self.assertEqual("USER_CONFIRMED", learned.match_type)
        self.assertEqual(MATCH_OK, next_time.status)
        self.assertEqual("EXACT_ALIAS", next_time.match_type)
        self.assertEqual(100, next_time.score)
        self.assertEqual(target.id, next_time.product.id)  # type: ignore[union-attr]

    def test_cached_matching_stays_fast_for_a_small_business_catalog(self) -> None:
        started = time.perf_counter()
        for _ in range(100):
            self.matcher.match_item("bot ky pentel vo nhom mau do")
        elapsed = time.perf_counter() - started

        self.assertLess(elapsed, 1.0)


if __name__ == "__main__":
    unittest.main()
