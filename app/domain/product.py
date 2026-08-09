from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256


def normalize_product_text(value: str) -> str:
    """Chuẩn hóa bảo toàn nghĩa để tìm kiếm và ghép tên OCR."""
    decomposed = unicodedata.normalize("NFKD", value.strip().lower())
    without_marks = "".join(char for char in decomposed if not unicodedata.combining(char))
    without_marks = without_marks.replace("đ", "d")
    return " ".join(re.findall(r"[a-z0-9]+", without_marks))


def make_product_key(name: str, unit: str, specification: str) -> str:
    identity = "|".join(
        (
            normalize_product_text(name),
            normalize_product_text(unit),
            normalize_product_text(specification),
        )
    )
    return sha256(identity.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ProductImportRow:
    source_row: int
    name: str
    category: str = ""
    unit: str = ""
    origin: str = ""
    specification: str = ""
    print_yield: str = ""
    unit_price: str = ""
    notes: str = ""
    effective_date: str = ""

    @property
    def product_key(self) -> str:
        return make_product_key(self.name, self.unit, self.specification)


@dataclass(slots=True)
class Product:
    id: str
    code: str
    name: str
    normalized_name: str
    product_key: str
    invoice_id: str | None = None
    category: str = ""
    unit: str = ""
    origin: str = ""
    specification: str = ""
    print_yield: str = ""
    unit_price: str = ""
    notes: str = ""
    effective_date: str = ""
    source_import_id: str | None = None
    source_row: int | None = None
    active: int = 1
    created_at: str = ""
    updated_at: str = ""


@dataclass(frozen=True, slots=True)
class ProductMatch:
    product: Product
    score: float
    matched_alias: str


@dataclass(frozen=True, slots=True)
class ProductImportPreview:
    source_path: str
    sheet_name: str
    rows: tuple[ProductImportRow, ...]
    header_rows: tuple[int, ...]
    skipped_rows: tuple[tuple[int, str], ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ProductImportResult:
    import_id: str
    created: int
    updated: int
    unchanged: int
    price_changes: int
    removed: int = 0
    relinked: int = 0
    repriced: int = 0


def normalize_price(value: object) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        decimal = Decimal(str(value))
    else:
        text = str(value).strip().replace(" ", "")
        if not text:
            return None
        if "," in text and "." in text:
            decimal_separator = "," if text.rfind(",") > text.rfind(".") else "."
            text = text.replace("." if decimal_separator == "," else ",", "")
            text = text.replace(decimal_separator, ".")
        elif "," in text:
            groups = text.split(",")
            text = "".join(groups) if len(groups) > 1 and all(len(group) == 3 for group in groups[1:]) else text.replace(",", ".")
        elif "." in text:
            groups = text.split(".")
            if len(groups) > 1 and all(len(group) == 3 for group in groups[1:]):
                text = "".join(groups)
        try:
            decimal = Decimal(text)
        except Exception:
            return None
    if not decimal.is_finite() or decimal <= 0:
        return None
    normalized = format(decimal, "f")
    return normalized.rstrip("0").rstrip(".") if "." in normalized else normalized
