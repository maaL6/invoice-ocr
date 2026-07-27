from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ProductAliasRecord:
    alias_text: str
    normalized_alias: str
    product_id: str
    product_code: str
    product_name: str
    source: str


@dataclass(frozen=True, slots=True)
class ProductAliasImportCandidate:
    source_row: int
    alias_text: str
    product_code: str


@dataclass(frozen=True, slots=True)
class ProductAliasImportRow:
    source_row: int
    alias_text: str
    normalized_alias: str
    product_id: str
    product_code: str
    product_name: str
    previous_product_code: str = ""
    previous_product_name: str = ""


@dataclass(frozen=True, slots=True)
class ProductAliasImportPreview:
    source_path: str
    sheet_name: str
    rows: tuple[ProductAliasImportRow, ...]
    skipped_rows: tuple[tuple[int, str], ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ProductAliasImportResult:
    created: int
    updated: int
    unchanged: int
    reassigned: int

