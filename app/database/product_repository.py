from __future__ import annotations

from difflib import SequenceMatcher
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from app.database.connection import Database
from app.domain.invoice import utc_now
from app.domain.product_alias import (
    ProductAliasImportResult,
    ProductAliasImportRow,
    ProductAliasRecord,
)
from app.domain.product import (
    Product,
    ProductImportResult,
    ProductImportRow,
    ProductMatch,
    normalize_product_text,
)


class ProductRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def count(self) -> int:
        with self.database.connect() as connection:
            return int(connection.execute("SELECT COUNT(*) FROM products WHERE active = 1").fetchone()[0])

    def get(self, product_id: str) -> Product | None:
        with self.database.connect() as connection:
            row = connection.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        return self._from_row(row) if row else None

    def list_all(self, search: str = "", *, limit: int = 1000) -> list[Product]:
        normalized = normalize_product_text(search)
        with self.database.connect() as connection:
            if normalized:
                tokens = [token for token in normalized.split() if token]
                conditions = " AND ".join("normalized_name LIKE ?" for _ in tokens)
                params: list[object] = [f"%{token}%" for token in tokens]
                params.append(limit)
                rows = connection.execute(
                    f"""
                    SELECT * FROM products
                    WHERE active = 1 AND {conditions}
                    ORDER BY name COLLATE NOCASE
                    LIMIT ?
                    """,
                    params,
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM products WHERE active = 1 ORDER BY name COLLATE NOCASE LIMIT ?",
                    (limit,),
                ).fetchall()
        return [self._from_row(row) for row in rows]

    def import_rows(
        self,
        rows: tuple[ProductImportRow, ...] | list[ProductImportRow],
        *,
        source_path: str,
        sheet_name: str,
    ) -> ProductImportResult:
        import_id = str(uuid4())
        now = utc_now()
        created = updated = unchanged = price_changes = 0
        source_name = Path(source_path).name
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO product_imports(
                    id, source_path, source_name, sheet_name, imported_at, row_count
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (import_id, source_path, source_name, sheet_name, now, len(rows)),
            )
            for imported in rows:
                existing = connection.execute(
                    "SELECT * FROM products WHERE product_key = ?", (imported.product_key,)
                ).fetchone()
                if existing is None:
                    product_id = str(uuid4())
                    code = self._next_product_code(connection, now)
                    connection.execute(
                        """
                        INSERT INTO products(
                            id, code, name, normalized_name, product_key, category, unit,
                            origin, specification, print_yield, unit_price, notes,
                            effective_date, source_import_id, source_row, active,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                        """,
                        (
                            product_id,
                            code,
                            imported.name,
                            normalize_product_text(imported.name),
                            imported.product_key,
                            imported.category,
                            imported.unit,
                            imported.origin,
                            imported.specification,
                            imported.print_yield,
                            imported.unit_price,
                            imported.notes,
                            imported.effective_date,
                            import_id,
                            imported.source_row,
                            now,
                            now,
                        ),
                    )
                    connection.execute(
                        """
                        INSERT OR IGNORE INTO product_aliases(
                            id, product_id, alias_text, normalized_alias, source, confidence, created_at
                        ) VALUES (?, ?, ?, ?, 'canonical', 1.0, ?)
                        """,
                        (
                            str(uuid4()),
                            product_id,
                            imported.name,
                            normalize_product_text(imported.name),
                            now,
                        ),
                    )
                    created += 1
                    old_price = ""
                else:
                    product_id = str(existing["id"])
                    old_price = str(existing["unit_price"])
                    merged = {
                        "name": imported.name,
                        "category": imported.category or str(existing["category"]),
                        "unit": imported.unit or str(existing["unit"]),
                        "origin": imported.origin or str(existing["origin"]),
                        "specification": imported.specification or str(existing["specification"]),
                        "print_yield": imported.print_yield or str(existing["print_yield"]),
                        "unit_price": imported.unit_price or str(existing["unit_price"]),
                        "notes": imported.notes or str(existing["notes"]),
                        "effective_date": imported.effective_date or str(existing["effective_date"]),
                    }
                    changed = any(
                        str(existing[field] or "") != str(value or "")
                        for field, value in merged.items()
                    )
                    if changed:
                        connection.execute(
                            """
                            UPDATE products SET
                                name=?, normalized_name=?, category=?, unit=?, origin=?,
                                specification=?, print_yield=?, unit_price=?, notes=?,
                                effective_date=?, source_import_id=?, source_row=?,
                                active=1, updated_at=?
                            WHERE id=?
                            """,
                            (
                                merged["name"],
                                normalize_product_text(merged["name"]),
                                merged["category"],
                                merged["unit"],
                                merged["origin"],
                                merged["specification"],
                                merged["print_yield"],
                                merged["unit_price"],
                                merged["notes"],
                                merged["effective_date"],
                                import_id,
                                imported.source_row,
                                now,
                                product_id,
                            ),
                        )
                        updated += 1
                        outcome = "updated"
                    else:
                        unchanged += 1
                        outcome = "unchanged"
                if existing is None:
                    outcome = "created"
                connection.execute(
                    """
                    INSERT OR IGNORE INTO product_aliases(
                        id, product_id, alias_text, normalized_alias, source, confidence, created_at
                    ) VALUES (?, ?, ?, ?, 'canonical', 1.0, ?)
                    """,
                    (
                        str(uuid4()),
                        product_id,
                        imported.name,
                        normalize_product_text(imported.name),
                        now,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO product_import_rows(
                        id, import_id, product_id, source_row, source_name, product_key, outcome
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid4()),
                        import_id,
                        product_id,
                        imported.source_row,
                        imported.name,
                        imported.product_key,
                        outcome,
                    ),
                )
                if imported.unit_price and imported.unit_price != old_price:
                    connection.execute(
                        """
                        INSERT INTO product_price_history(
                            id, product_id, unit_price, effective_date,
                            source_import_id, source_row, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(uuid4()),
                            product_id,
                            imported.unit_price,
                            imported.effective_date,
                            import_id,
                            imported.source_row,
                            now,
                        ),
                    )
                    price_changes += 1
            connection.execute(
                """
                UPDATE product_imports
                SET created_count=?, updated_count=?, unchanged_count=?, price_change_count=?
                WHERE id=?
                """,
                (created, updated, unchanged, price_changes, import_id),
            )
        return ProductImportResult(import_id, created, updated, unchanged, price_changes)

    def add_alias(
        self,
        product_id: str,
        alias_text: str,
        *,
        source: str = "ocr_confirmed",
        confidence: float = 1.0,
    ) -> None:
        normalized = normalize_product_text(alias_text)
        if not normalized:
            return
        with self.database.connect() as connection:
            product_exists = connection.execute(
                "SELECT 1 FROM products WHERE id = ? AND active = 1", (product_id,)
            ).fetchone()
            if product_exists is None:
                raise ValueError("Sản phẩm được chọn không còn trong danh mục.")
            # Một cách viết OCR chỉ được học về một sản phẩm. Khi người dùng sửa
            # lựa chọn, ánh xạ học cũ phải được thay thế. Alias canonical là tên
            # gốc của sản phẩm nên không được xóa; matcher sẽ dùng quy cách/ngữ
            # cảnh để xử lý trường hợp chuỗi OCR trùng một tên canonical khác.
            connection.execute(
                """
                DELETE FROM product_aliases
                WHERE normalized_alias = ? AND product_id <> ? AND source <> 'canonical'
                """,
                (normalized, product_id),
            )
            connection.execute(
                """
                INSERT INTO product_aliases(
                    id, product_id, alias_text, normalized_alias, source, confidence, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(product_id, normalized_alias) DO UPDATE SET
                    alias_text=excluded.alias_text,
                    source=excluded.source,
                    confidence=excluded.confidence,
                    created_at=excluded.created_at
                """,
                (str(uuid4()), product_id, alias_text.strip(), normalized, source, confidence, utc_now()),
            )

    def list_exportable_aliases(self) -> list[ProductAliasRecord]:
        """Chỉ xuất alias đã học/nhập; tên canonical thuộc danh mục sản phẩm."""
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT a.alias_text, a.normalized_alias, a.product_id, a.source,
                    p.code AS product_code, p.name AS product_name
                FROM product_aliases a
                JOIN products p ON p.id = a.product_id
                WHERE a.source <> 'canonical' AND p.active = 1
                ORDER BY p.code COLLATE NOCASE, a.normalized_alias
                """
            ).fetchall()
        return [ProductAliasRecord(**dict(row)) for row in rows]

    def active_products_by_code(self) -> dict[str, Product]:
        """Ánh xạ mã sản phẩm không phân biệt hoa/thường phục vụ nhập alias."""
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM products
                WHERE active = 1
                ORDER BY code COLLATE NOCASE
                """
            ).fetchall()
        products = [self._from_row(row) for row in rows]
        return {product.code.strip().casefold(): product for product in products}

    def alias_owners(
        self, normalized_aliases: set[str]
    ) -> dict[str, ProductAliasRecord]:
        """Chủ sở hữu hiện tại của các alias không phải canonical."""
        if not normalized_aliases:
            return {}
        placeholders = ",".join("?" for _ in normalized_aliases)
        with self.database.connect() as connection:
            rows = connection.execute(
                f"""
                SELECT a.alias_text, a.normalized_alias, a.product_id, a.source,
                    p.code AS product_code, p.name AS product_name
                FROM product_aliases a
                JOIN products p ON p.id = a.product_id
                WHERE a.source <> 'canonical' AND p.active = 1
                    AND a.normalized_alias IN ({placeholders})
                ORDER BY CASE WHEN a.source = 'ocr_confirmed' THEN 0 ELSE 1 END,
                    a.created_at DESC
                """,
                tuple(sorted(normalized_aliases)),
            ).fetchall()
        owners: dict[str, ProductAliasRecord] = {}
        for row in rows:
            record = ProductAliasRecord(**dict(row))
            owners.setdefault(record.normalized_alias, record)
        return owners

    def import_aliases(
        self, rows: tuple[ProductAliasImportRow, ...] | list[ProductAliasImportRow]
    ) -> ProductAliasImportResult:
        """Nhập alias trong một transaction và chuyển ánh xạ cũ khi cần."""
        created = updated = unchanged = reassigned = 0
        now = utc_now()
        with self.database.connect() as connection:
            for imported in rows:
                product_exists = connection.execute(
                    "SELECT 1 FROM products WHERE id = ? AND active = 1",
                    (imported.product_id,),
                ).fetchone()
                if product_exists is None:
                    raise ValueError(
                        f"Sản phẩm {imported.product_code} không còn trong danh mục."
                    )
                existing_rows = connection.execute(
                    """
                    SELECT product_id, alias_text, source, confidence
                    FROM product_aliases
                    WHERE normalized_alias = ?
                    """,
                    (imported.normalized_alias,),
                ).fetchall()
                target = next(
                    (
                        row
                        for row in existing_rows
                        if str(row["product_id"]) == imported.product_id
                    ),
                    None,
                )
                other_noncanonical = [
                    row
                    for row in existing_rows
                    if str(row["product_id"]) != imported.product_id
                    and str(row["source"]) != "canonical"
                ]
                if other_noncanonical:
                    connection.execute(
                        """
                        DELETE FROM product_aliases
                        WHERE normalized_alias = ? AND product_id <> ?
                            AND source <> 'canonical'
                        """,
                        (imported.normalized_alias, imported.product_id),
                    )

                if target is not None and str(target["source"]) == "canonical":
                    # Alias trùng chính tên chuẩn của sản phẩm: không biến bản ghi
                    # canonical thành alias nhập, nhưng vẫn dọn ánh xạ cũ nơi khác.
                    if other_noncanonical:
                        reassigned += 1
                    else:
                        unchanged += 1
                    continue

                if target is None:
                    connection.execute(
                        """
                        INSERT INTO product_aliases(
                            id, product_id, alias_text, normalized_alias,
                            source, confidence, created_at
                        ) VALUES (?, ?, ?, ?, 'ocr_confirmed', 1.0, ?)
                        """,
                        (
                            str(uuid4()),
                            imported.product_id,
                            imported.alias_text,
                            imported.normalized_alias,
                            now,
                        ),
                    )
                    if other_noncanonical:
                        reassigned += 1
                    else:
                        created += 1
                    continue

                is_unchanged = (
                    str(target["alias_text"]) == imported.alias_text
                    and str(target["source"]) == "ocr_confirmed"
                    and float(target["confidence"]) == 1.0
                )
                if not is_unchanged:
                    connection.execute(
                        """
                        UPDATE product_aliases
                        SET alias_text = ?, source = 'ocr_confirmed',
                            confidence = 1.0, created_at = ?
                        WHERE product_id = ? AND normalized_alias = ?
                        """,
                        (
                            imported.alias_text,
                            now,
                            imported.product_id,
                            imported.normalized_alias,
                        ),
                    )
                if other_noncanonical:
                    reassigned += 1
                elif is_unchanged:
                    unchanged += 1
                else:
                    updated += 1
        return ProductAliasImportResult(created, updated, unchanged, reassigned)

    def product_for_exact_alias(self, alias_text: str) -> Product | None:
        """Trả sản phẩm đang sở hữu chính xác alias chuẩn hóa, nếu có."""
        normalized = normalize_product_text(alias_text)
        if not normalized:
            return None
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT p.*
                FROM product_aliases a
                JOIN products p ON p.id = a.product_id
                WHERE a.normalized_alias = ? AND a.source <> 'canonical'
                    AND p.active = 1
                ORDER BY CASE WHEN a.source = 'ocr_confirmed' THEN 0 ELSE 1 END
                LIMIT 1
                """,
                (normalized,),
            ).fetchone()
            if row is None:
                row = connection.execute(
                    """
                    SELECT * FROM products
                    WHERE normalized_name = ? AND active = 1
                    ORDER BY name COLLATE NOCASE
                    LIMIT 1
                    """,
                    (normalized,),
                ).fetchone()
        return Product(**dict(row)) if row is not None else None

    def list_matching_catalog(self) -> list[tuple[Product, str, str, str]]:
        """Nạp một snapshot sản phẩm + alias để engine giữ cache trong RAM."""
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT p.*, p.name AS alias_text,
                    p.normalized_name AS normalized_alias,
                    'canonical' AS alias_source
                FROM products p
                WHERE p.active = 1
                UNION ALL
                SELECT p.*, a.alias_text, a.normalized_alias,
                    a.source AS alias_source
                FROM products p
                JOIN product_aliases a ON a.product_id = p.id
                WHERE p.active = 1 AND a.source <> 'canonical'
                ORDER BY name COLLATE NOCASE, unit_price, normalized_alias
                """
            ).fetchall()
        catalog: list[tuple[Product, str, str, str]] = []
        for row in rows:
            product_values = {key: row[key] for key in Product.__dataclass_fields__}
            catalog.append(
                (
                    Product(**product_values),
                    str(row["alias_text"]),
                    str(row["normalized_alias"]),
                    str(row["alias_source"]),
                )
            )
        return catalog

    def match_ocr_name(
        self, text: str, *, limit: int = 5, minimum_score: float = 0.45
    ) -> list[ProductMatch]:
        query = normalize_product_text(text)
        if not query:
            return []
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT p.*, a.alias_text, a.normalized_alias
                FROM products p
                JOIN product_aliases a ON a.product_id = p.id
                WHERE p.active = 1
                """
            ).fetchall()
        best_by_product: dict[str, ProductMatch] = {}
        for row in rows:
            alias = str(row["normalized_alias"])
            score = self._match_score(query, alias)
            if score < minimum_score:
                continue
            product_values = {key: row[key] for key in Product.__dataclass_fields__}
            product = Product(**product_values)
            match = ProductMatch(product, score, str(row["alias_text"]))
            previous = best_by_product.get(product.id)
            if previous is None or match.score > previous.score:
                best_by_product[product.id] = match
        return sorted(best_by_product.values(), key=lambda item: (-item.score, item.product.name))[:limit]

    def suggest_products(self, text: str, *, limit: int = 24) -> list[Product]:
        """Gợi ý nhanh khi nhập tên; ưu tiên tiền tố, sau đó từ khóa và bí danh."""
        query = normalize_product_text(text)
        if len(query) < 2:
            return []
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT p.*, a.normalized_alias
                FROM products p
                JOIN product_aliases a ON a.product_id = p.id
                WHERE p.active = 1
                """
            ).fetchall()
        query_tokens = query.split()
        best: dict[str, tuple[float, Product]] = {}
        for row in rows:
            candidate = str(row["normalized_alias"])
            score = 0.0
            if candidate == query:
                score = 1.0
            elif candidate.startswith(query):
                score = 0.96 + min(0.03, len(query) / max(len(candidate), 1) * 0.03)
            elif any(word.startswith(query) for word in candidate.split()):
                score = 0.90
            elif query in candidate:
                score = 0.86
            elif all(token in candidate for token in query_tokens):
                score = 0.80
            elif len(query) >= 4:
                fuzzy = self._match_score(query, candidate)
                if fuzzy >= 0.55:
                    score = fuzzy * 0.75
            if score <= 0:
                continue
            values = {key: row[key] for key in Product.__dataclass_fields__}
            product = Product(**values)
            previous = best.get(product.id)
            if previous is None or score > previous[0]:
                best[product.id] = (score, product)
        return [
            product
            for _, product in sorted(
                best.values(),
                key=lambda item: (-item[0], item[1].name, item[1].unit_price),
            )[:limit]
        ]

    def match_ocr_row(
        self,
        name: str,
        *,
        unit: str = "",
        unit_price: str = "",
        specification: str = "",
        limit: int = 5,
        minimum_score: float = 0.45,
    ) -> list[ProductMatch]:
        """Ghép một dòng OCR; ngữ cảnh giúp phân biệt các sản phẩm trùng tên."""
        name_matches = self.match_ocr_name(name, limit=100, minimum_score=0.25)
        contextual: list[ProductMatch] = []
        for match in name_matches:
            weighted_score = match.score * 0.70
            weight = 0.70
            if unit.strip():
                weighted_score += self._text_similarity(unit, match.product.unit) * 0.10
                weight += 0.10
            if specification.strip():
                weighted_score += self._text_similarity(
                    specification, match.product.specification
                ) * 0.08
                weight += 0.08
            if unit_price.strip():
                weighted_score += self._price_similarity(
                    unit_price, match.product.unit_price
                ) * 0.12
                weight += 0.12
            score = weighted_score / weight
            if score >= minimum_score:
                contextual.append(
                    ProductMatch(match.product, score, match.matched_alias)
                )
        return sorted(
            contextual,
            key=lambda item: (-item.score, item.product.name, item.product.unit_price),
        )[:limit]

    def price_history_count(self, product_id: str) -> int:
        with self.database.connect() as connection:
            return int(
                connection.execute(
                    "SELECT COUNT(*) FROM product_price_history WHERE product_id = ?",
                    (product_id,),
                ).fetchone()[0]
            )

    @staticmethod
    def _next_product_code(connection: sqlite3.Connection, now: str) -> str:
        row = connection.execute(
            "SELECT value FROM settings WHERE key = 'product_code_sequence'"
        ).fetchone()
        if row is None:
            codes = connection.execute("SELECT code FROM products").fetchall()
            sequence = max(
                (
                    int(match.group(1))
                    for code_row in codes
                    if (match := re.fullmatch(r"SP-(\d+)", str(code_row[0])))
                ),
                default=0,
            )
        else:
            sequence = int(row[0])
        sequence += 1
        connection.execute(
            """
            INSERT INTO settings(key, value, updated_at)
            VALUES ('product_code_sequence', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
            """,
            (str(sequence), now),
        )
        return f"SP-{sequence:06d}"

    @staticmethod
    def _match_score(query: str, candidate: str) -> float:
        if query == candidate:
            return 1.0
        sequence = SequenceMatcher(None, query, candidate).ratio()
        query_tokens = set(query.split())
        candidate_tokens = set(candidate.split())
        intersection = len(query_tokens & candidate_tokens)
        token_score = (
            2 * intersection / (len(query_tokens) + len(candidate_tokens))
            if query_tokens and candidate_tokens
            else 0.0
        )
        containment = 0.0
        if query in candidate or candidate in query:
            containment = 0.9 * min(len(query), len(candidate)) / max(len(query), len(candidate))
        return max(sequence, token_score, containment)

    @classmethod
    def _text_similarity(cls, left: str, right: str) -> float:
        normalized_left = normalize_product_text(left)
        normalized_right = normalize_product_text(right)
        if not normalized_left or not normalized_right:
            return 0.0
        return cls._match_score(normalized_left, normalized_right)

    @staticmethod
    def _price_similarity(left: str, right: str) -> float:
        try:
            left_value = Decimal(left.replace(".", "").replace(",", ""))
            right_value = Decimal(right.replace(".", "").replace(",", ""))
        except (InvalidOperation, AttributeError):
            return 0.0
        maximum = max(abs(left_value), abs(right_value))
        if maximum == 0:
            return 1.0
        return float(max(Decimal(0), Decimal(1) - abs(left_value - right_value) / maximum))

    @staticmethod
    def _from_row(row: object) -> Product:
        values = dict(row)  # type: ignore[arg-type]
        return Product(**{key: values[key] for key in Product.__dataclass_fields__})
