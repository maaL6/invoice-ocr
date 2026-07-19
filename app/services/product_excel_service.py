from __future__ import annotations

import re
from pathlib import Path

from openpyxl import load_workbook

from app.domain.product import (
    ProductImportPreview,
    ProductImportRow,
    normalize_price,
    normalize_product_text,
)


class ProductExcelService:
    SUPPORTED_EXTENSIONS = {".xlsx", ".xlsm"}

    def sheet_names(self, path_value: Path | str) -> tuple[str, ...]:
        path = Path(path_value)
        if not path.is_file():
            raise FileNotFoundError(f"Không tìm thấy file: {path}")
        if path.suffix.lower() not in self.SUPPORTED_EXTENSIONS:
            raise ValueError("Hiện chỉ hỗ trợ Excel .xlsx và .xlsm; file .xls cần lưu lại thành .xlsx.")
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            return tuple(workbook.sheetnames)
        finally:
            workbook.close()

    def preview(self, path_value: Path | str, sheet_name: str | None = None) -> ProductImportPreview:
        path = Path(path_value)
        if not path.is_file():
            raise FileNotFoundError(f"Không tìm thấy file: {path}")
        if path.suffix.lower() not in self.SUPPORTED_EXTENSIONS:
            raise ValueError("Hiện chỉ hỗ trợ Excel .xlsx và .xlsm; file .xls cần lưu lại thành .xlsx.")
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            if sheet_name is not None and sheet_name not in workbook.sheetnames:
                raise ValueError(f"Không tìm thấy sheet “{sheet_name}”.")
            worksheet = workbook[sheet_name] if sheet_name else workbook[workbook.sheetnames[0]]
            return self._parse_rows(path, worksheet.title, worksheet.iter_rows(values_only=True))
        finally:
            workbook.close()

    def _parse_rows(
        self, path: Path, sheet_name: str, raw_rows: object
    ) -> ProductImportPreview:
        mapping: dict[str, int | list[int]] | None = None
        header_rows: list[int] = []
        products: list[ProductImportRow] = []
        skipped: list[tuple[int, str]] = []
        warnings: list[str] = []
        major_category = ""
        minor_category = ""

        for row_number, row_values in enumerate(raw_rows, start=1):  # type: ignore[arg-type]
            values = [self._text(value) for value in row_values]
            detected = self._detect_header(values)
            if detected is not None:
                mapping = detected
                header_rows.append(row_number)
                continue
            if mapping is None:
                category_title = self._category_title(values, {})
                if category_title:
                    if re.match(r"^[IVX]+\.\s+", category_title, re.IGNORECASE):
                        major_category = category_title
                        minor_category = ""
                    else:
                        minor_category = category_title
                continue

            price_index = int(mapping["price"])
            name_index = int(mapping["name"])
            price = normalize_price(self._value_at(row_values, price_index))
            name = self._value_at(values, name_index)
            populated = [value for value in values if value]

            if not price:
                category_title = self._category_title(values, mapping)
                if category_title:
                    if re.match(r"^[IVX]+\.\s+", category_title, re.IGNORECASE):
                        major_category = category_title
                        minor_category = ""
                    else:
                        minor_category = category_title
                elif name and len(populated) >= 3:
                    skipped.append((row_number, "Có tên nhưng đơn giá trống hoặc không hợp lệ"))
                continue
            if not name:
                skipped.append((row_number, "Có đơn giá nhưng thiếu tên sản phẩm"))
                continue

            notes = " | ".join(
                value
                for index in mapping.get("notes", [])  # type: ignore[union-attr]
                if (value := self._value_at(values, int(index)))
            )
            category = " > ".join(value for value in (major_category, minor_category) if value)
            effective_date = self._effective_date(notes)
            products.append(
                ProductImportRow(
                    source_row=row_number,
                    name=name,
                    category=category,
                    unit=self._mapped(values, mapping, "unit"),
                    origin=self._mapped(values, mapping, "origin"),
                    specification=self._mapped(values, mapping, "specification"),
                    print_yield=self._mapped(values, mapping, "print_yield"),
                    unit_price=price,
                    notes=notes,
                    effective_date=effective_date,
                )
            )

        if not header_rows:
            raise ValueError("Không nhận diện được hàng tiêu đề có cột tên sản phẩm và đơn giá.")
        if not products:
            raise ValueError("Không tìm thấy dòng sản phẩm hợp lệ trong sheet đã chọn.")
        missing_units = sum(not product.unit for product in products)
        if missing_units:
            warnings.append(f"{missing_units} sản phẩm chưa có đơn vị tính.")
        duplicate_keys = len(products) - len({product.product_key for product in products})
        if duplicate_keys:
            warnings.append(f"{duplicate_keys} dòng trùng tên + đơn vị + quy cách trong chính file.")
        return ProductImportPreview(
            source_path=str(path.resolve()),
            sheet_name=sheet_name,
            rows=tuple(products),
            header_rows=tuple(header_rows),
            skipped_rows=tuple(skipped),
            warnings=tuple(warnings),
        )

    @staticmethod
    def _detect_header(values: list[str]) -> dict[str, int | list[int]] | None:
        normalized = [normalize_product_text(value) for value in values]
        name_index = next(
            (
                index
                for index, value in enumerate(normalized)
                if any(token in value for token in ("ten mat hang", "ten san pham", "ten hang"))
            ),
            None,
        )
        price_index = next(
            (
                index
                for index, value in enumerate(normalized)
                if value in {"gia", "don gia", "gia ban"}
            ),
            None,
        )
        if name_index is None or price_index is None:
            return None
        mapping: dict[str, int | list[int]] = {"name": name_index, "price": price_index, "notes": []}
        for index, value in enumerate(normalized):
            if "don vi" in value:
                mapping["unit"] = index
            elif "xuat xu" in value:
                mapping["origin"] = index
            elif "quy cach" in value or "loai may in" in value or "thong so" in value:
                mapping["specification"] = index
            elif "so luong ban in" in value:
                mapping["print_yield"] = index
            elif "ghi chu" in value:
                notes = mapping["notes"]
                assert isinstance(notes, list)
                notes.append(index)
        notes = mapping["notes"]
        assert isinstance(notes, list)
        if not notes:
            notes.extend(
                index
                for index in (price_index + 1, price_index + 2)
                if index < len(values)
            )
        return mapping

    @classmethod
    def _category_title(cls, values: list[str], mapping: dict[str, int | list[int]]) -> str:
        ignored_indexes = {
            int(index)
            for key, index in mapping.items()
            if key != "notes" and not isinstance(index, list)
        }
        meaningful = [(index, value) for index, value in enumerate(values) if value]
        if not meaningful or len(meaningful) > 2:
            return ""
        if any(index in ignored_indexes and index not in (0, 1) for index, _ in meaningful):
            return ""
        title = next((value for index, value in meaningful if index in (0, 1)), "")
        if not title or len(title) > 100 or normalize_product_text(title).startswith("kinh gui"):
            return ""
        return title

    @staticmethod
    def _effective_date(notes: str) -> str:
        match = re.search(r"(?:từ|tu)\s*(\d{1,2})/(\d{1,2})/(\d{4})", notes, re.IGNORECASE)
        if not match:
            return ""
        day, month, year = map(int, match.groups())
        try:
            from datetime import date

            return date(year, month, day).isoformat()
        except ValueError:
            return ""

    @staticmethod
    def _text(value: object) -> str:
        if value is None:
            return ""
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return " ".join(str(value).replace("\r", " ").replace("\n", " ").split())

    @staticmethod
    def _value_at(values: object, index: int) -> object:
        try:
            return values[index]  # type: ignore[index]
        except IndexError:
            return ""

    @classmethod
    def _mapped(cls, values: list[str], mapping: dict[str, int | list[int]], key: str) -> str:
        index = mapping.get(key)
        return cls._value_at(values, int(index)) if isinstance(index, int) else ""  # type: ignore[return-value]
