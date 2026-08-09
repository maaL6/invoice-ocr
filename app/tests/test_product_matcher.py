from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import app.services.product_matcher as product_matcher_module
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
        self.repository = ProductRepository(database, allow_unscoped=True)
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

    def test_confirmed_alias_wins_without_removing_other_product_canonical_name(
        self,
    ) -> None:
        target = next(
            product
            for product in self.repository.list_all()
            if product.name == "Bút ký Pentel" and product.unit_price == "65000"
        )

        self.matcher.learn("Băng dính 2cm", target.id)
        result = self.matcher.match_item("Băng dính 2cm")

        self.assertEqual(MATCH_OK, result.status)
        self.assertEqual(target.id, result.product.id)  # type: ignore[union-attr]
        self.assertEqual(3, self.matcher.product_count)

    def test_reload_cache_mid_match_keeps_a_consistent_snapshot(self) -> None:
        """learn()/reload_cache() ở luồng UI giữa lượt khớp không được xé cache.

        Giả lập đúng kịch bản race: worker vừa gọi process.extract trên danh
        sách alias cũ thì luồng UI reload cache với danh mục đã co lại. Nếu
        match_item đọc lại thuộc tính thay vì dùng snapshot đã chụp, chỉ số
        ứng viên cũ tra vào danh sách mới sẽ lệch sản phẩm hoặc IndexError.
        """
        original_extract = product_matcher_module.process.extract
        original_catalog = self.repository.list_matching_catalog

        def hostile_extract(*args: object, **kwargs: object) -> object:
            results = original_extract(*args, **kwargs)
            # Danh mục co về rỗng rồi reload NGAY sau bước trích ứng viên.
            self.repository.list_matching_catalog = lambda: []  # type: ignore[method-assign]
            self.matcher.reload_cache()
            return results

        try:
            with mock.patch.object(
                product_matcher_module.process, "extract", hostile_extract
            ):
                result = self.matcher.match_item("bot ky pentel", unit_price="48000")
        finally:
            self.repository.list_matching_catalog = original_catalog  # type: ignore[method-assign]

        # Lượt khớp phải trọn vẹn trên snapshot cũ: không IndexError, đúng hàng.
        self.assertEqual(MATCH_OK, result.status)
        self.assertEqual("Bút ký Pentel", result.product.name)  # type: ignore[union-attr]
        # Sau reload, các lượt khớp mới thấy danh mục rỗng như kỳ vọng.
        self.assertEqual(0, self.matcher.product_count)

    def test_match_rows_uses_one_cache_snapshot_for_the_whole_invoice(self) -> None:
        """Reload sau dòng đầu không được làm dòng sau dùng danh mục khác."""
        original_match_item = self.matcher.match_item
        original_catalog = self.repository.list_matching_catalog
        calls = 0

        def match_and_reload(*args: object, **kwargs: object) -> object:
            nonlocal calls
            result = original_match_item(*args, **kwargs)
            calls += 1
            if calls == 1:
                self.repository.list_matching_catalog = lambda: []  # type: ignore[method-assign]
                self.matcher.reload_cache()
            return result

        try:
            with mock.patch.object(self.matcher, "match_item", match_and_reload):
                results = self.matcher.match_rows(
                    [
                        SimpleNamespace(
                            description="bot ky pentel", unit_price="48000"
                        ),
                        SimpleNamespace(
                            description="bang dinh 2cm", unit_price="8000"
                        ),
                    ]
                )
        finally:
            self.repository.list_matching_catalog = original_catalog  # type: ignore[method-assign]

        self.assertEqual(2, len(results))
        self.assertTrue(all(result.product is not None for result in results))
        self.assertEqual(0, self.matcher.product_count)

    def test_cached_matching_stays_fast_for_a_small_business_catalog(self) -> None:
        started = time.perf_counter()
        for _ in range(100):
            self.matcher.match_item("bot ky pentel vo nhom mau do")
        elapsed = time.perf_counter() - started

        self.assertLess(elapsed, 1.0)


if __name__ == "__main__":
    unittest.main()
