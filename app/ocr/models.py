"""Hợp đồng dữ liệu OCR trung lập dùng bởi production và OCR Lab."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


OCR_TABLE_SCHEMA_VERSION = "invoice-table/1.0"

OCR_TABLE_FIELDS: tuple[tuple[str, str], ...] = (
    ("line_number", "Số TT"),
    ("description", "Tên, nhãn hiệu, quy cách"),
    ("product_code", "Mã số"),
    ("unit", "Đơn vị tính"),
    ("requested_quantity", "Số lượng yêu cầu"),
    ("actual_quantity", "Số lượng thực xuất"),
    ("unit_price", "Đơn giá"),
    ("amount", "Thành tiền"),
)

OCR_VALUE_FIELDS = tuple(key for key, _label in OCR_TABLE_FIELDS if key != "line_number")

OCR_TABLE_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "schema_version": {
            "type": "string",
            "enum": [OCR_TABLE_SCHEMA_VERSION],
        },
        "status": {
            "type": "string",
            "enum": ["success", "partial"],
        },
        "rows": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "line_number": {"type": "integer"},
                    "description": {"type": "string"},
                    "product_code": {"type": "string"},
                    "unit": {"type": "string"},
                    "requested_quantity": {"type": "string"},
                    "actual_quantity": {"type": "string"},
                    "unit_price": {"type": "string"},
                    "amount": {"type": "string"},
                    "confidence": {
                        "type": ["number", "null"],
                        "minimum": 0,
                        "maximum": 1,
                    },
                },
                "required": [
                    "line_number",
                    "description",
                    "product_code",
                    "unit",
                    "requested_quantity",
                    "actual_quantity",
                    "unit_price",
                    "amount",
                ],
            },
        },
        "warnings": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": ["schema_version", "status", "rows", "warnings"],
}

FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "line_number": ("line_number", "stt", "so_tt", "số_tt", "row_number"),
    "description": (
        "description",
        "name",
        "item_name",
        "ten_hang",
        "tên_hàng",
        "ten_nhan_hieu_quy_cach",
        "tên_nhãn_hiệu_quy_cách",
    ),
    "product_code": (
        "product_code",
        "code",
        "ma_so",
        "mã_số",
        "ma_hang",
        "mã_hàng",
    ),
    "unit": ("unit", "don_vi_tinh", "đơn_vị_tính", "dvt"),
    "requested_quantity": (
        "requested_quantity",
        "quantity_requested",
        "so_luong_yeu_cau",
        "số_lượng_yêu_cầu",
    ),
    "actual_quantity": (
        "actual_quantity",
        "quantity_actual",
        "so_luong_thuc_xuat",
        "số_lượng_thực_xuất",
    ),
    "unit_price": ("unit_price", "price", "don_gia", "đơn_giá"),
    "amount": ("amount", "total", "thanh_tien", "thành_tiền"),
}


DEFAULT_TABLE_PROMPT = """\
Chỉ nhận dạng các dòng dữ liệu trong bảng vật tư/hàng hóa của phiếu xuất kho.
Bỏ qua toàn bộ phần tiêu đề phiếu, thông tin người nhận, chữ ký, dòng "Cộng" và
mọi ghi chú nằm ngoài bảng.

Trả về duy nhất một JSON object, không kèm Markdown hay giải thích:
{
  "schema_version": "invoice-table/1.0",
  "status": "success",
  "rows": [
    {
      "line_number": 1,
      "description": "",
      "product_code": "",
      "unit": "",
      "requested_quantity": "",
      "actual_quantity": "",
      "unit_price": "",
      "amount": "",
      "confidence": null
    }
  ],
  "warnings": []
}

Quy tắc:
- Mỗi dòng viết tay trong bảng là một phần tử rows.
- Bỏ qua ngày lập phiếu, họ tên, bộ phận, địa chỉ và lý do xuất kho ở phần đầu ảnh.
- Chỉ tập trung nhận dạng bảng sản phẩm để giảm thời gian xử lý; người dùng sẽ nhập Ghi chú riêng.
- Không đoán nội dung. Ô không đọc được hoặc không có dữ liệu phải là chuỗi rỗng.
- Giữ số lượng, đơn giá và thành tiền dưới dạng chuỗi đúng như nhìn thấy.
- line_number là số thứ tự nguyên; nếu không đọc được thì dùng thứ tự dòng từ trên xuống.
- confidence nằm trong khoảng 0 đến 1 hoặc null nếu không xác định được.
"""


@dataclass(frozen=True, slots=True)
class OcrTableRow:
    line_number: int
    description: str = ""
    product_code: str = ""
    unit: str = ""
    requested_quantity: str = ""
    actual_quantity: str = ""
    unit_price: str = ""
    amount: str = ""
    confidence: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class OcrTableResult:
    status: str
    rows: tuple[OcrTableRow, ...] = ()
    warnings: tuple[str, ...] = ()
    document_date: str = ""
    raw_text: str = ""
    schema_version: str = OCR_TABLE_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "schema_version": self.schema_version,
            "status": self.status,
            "rows": [row.to_dict() for row in self.rows],
            "warnings": list(self.warnings),
        }
        if self.raw_text:
            result["raw_text"] = self.raw_text
        return result

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)


OCR_MIME_TYPES: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".heic": "image/heic",
    ".heif": "image/heif",
}


def mime_type_for_path(path: Path) -> str:
    return OCR_MIME_TYPES.get(path.suffix.lower(), "image/jpeg")


@dataclass(frozen=True, slots=True)
class ApiProfile:
    id: str
    name: str
    request_mode: str
    endpoint: str = ""
    model: str = ""
    prompt_role: str = "system"
    prompt_text: str = DEFAULT_TABLE_PROMPT
    api_key_header: str = "Authorization"
    api_key_prefix: str = "Bearer "
    image_field: str = "image"
    prompt_field: str = "prompt"
    response_path: str = ""
    timeout_seconds: int = 90
    extra_headers: dict[str, str] = field(default_factory=dict)
    extra_body: dict[str, Any] = field(default_factory=dict)
    built_in: bool = False

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("built_in", None)
        return data

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ApiProfile":
        request_mode = str(value.get("request_mode") or "multipart")
        if request_mode not in {
            "multipart",
            "json_base64",
            "openai_compatible",
            "google_gemini",
        }:
            request_mode = "multipart"
        prompt_role = str(value.get("prompt_role") or "system")
        if prompt_role not in {"system", "user"}:
            prompt_role = "system"
        headers = value.get("extra_headers")
        body = value.get("extra_body")
        return cls(
            id=str(value.get("id") or ""),
            name=str(value.get("name") or "Cấu hình OCR"),
            request_mode=request_mode,
            endpoint=str(value.get("endpoint") or ""),
            model=str(value.get("model") or ""),
            prompt_role=prompt_role,
            prompt_text=str(value.get("prompt_text") or DEFAULT_TABLE_PROMPT),
            api_key_header=str(value.get("api_key_header") or "Authorization"),
            api_key_prefix=str(value.get("api_key_prefix") or ""),
            image_field=str(value.get("image_field") or "image"),
            prompt_field=str(value.get("prompt_field") or "prompt"),
            response_path=str(value.get("response_path") or ""),
            timeout_seconds=max(1, min(600, int(value.get("timeout_seconds") or 90))),
            extra_headers={
                str(key): str(item)
                for key, item in (headers.items() if isinstance(headers, dict) else ())
            },
            extra_body=dict(body) if isinstance(body, dict) else {},
        )


def built_in_profiles() -> tuple[ApiProfile, ...]:
    return (
        ApiProfile(
            id="preset-openai-compatible",
            name="OpenAI-compatible Vision",
            request_mode="openai_compatible",
            model="",
            response_path="choices[0].message.content",
            built_in=True,
        ),
        ApiProfile(
            id="preset-google-gemini",
            name="Google AI (Gemini)",
            request_mode="google_gemini",
            endpoint="https://generativelanguage.googleapis.com/v1beta/interactions",
            model="gemini-3.5-flash",
            prompt_role="system",
            api_key_header="x-goog-api-key",
            api_key_prefix="",
            extra_headers={"Api-Revision": "2026-05-20"},
            built_in=True,
        ),
        ApiProfile(
            id="preset-multipart",
            name="Multipart chuẩn",
            request_mode="multipart",
            image_field="file",
            prompt_field="prompt",
            built_in=True,
        ),
        ApiProfile(
            id="preset-json-base64",
            name="JSON Base64 chuẩn",
            request_mode="json_base64",
            image_field="image",
            prompt_field="prompt",
            built_in=True,
        ),
    )


def normalize_ocr_payload(payload: Any, response_path: str = "") -> OcrTableResult:
    extracted = extract_response_value(payload, response_path) if response_path else payload
    raw_text = ""
    if isinstance(extracted, str):
        raw_text = extracted.strip()
        decoded = _decode_json_text(raw_text)
        if decoded is None:
            return OcrTableResult(
                status="partial",
                raw_text=raw_text,
                warnings=(
                    "API chỉ trả về văn bản; chưa có JSON rows theo schema invoice-table/1.0.",
                ),
            )
        extracted = decoded

    if isinstance(extracted, list):
        envelope: dict[str, Any] = {"rows": extracted}
    elif isinstance(extracted, dict):
        envelope = extracted
    else:
        raise ValueError("Phản hồi OCR không phải JSON object, JSON array hoặc văn bản.")

    if "rows" not in envelope:
        for key in ("data", "result", "output"):
            nested = envelope.get(key)
            if isinstance(nested, dict) and "rows" in nested:
                envelope = nested
                break

    rows_value = envelope.get("rows")
    if not isinstance(rows_value, list):
        content = envelope.get("text") or envelope.get("content") or envelope.get("full_text")
        if isinstance(content, str):
            decoded = _decode_json_text(content)
            if decoded is not None:
                return normalize_ocr_payload(decoded)
            return OcrTableResult(
                status="partial",
                raw_text=content.strip(),
                warnings=(
                    "Không tìm thấy mảng rows trong phản hồi OCR.",
                ),
            )
        raise ValueError("Không tìm thấy mảng rows trong phản hồi OCR.")

    normalized_rows: list[OcrTableRow] = []
    warnings = _normalize_warnings(envelope.get("warnings"))
    for index, row_value in enumerate(rows_value, start=1):
        if not isinstance(row_value, dict):
            warnings.append(f"Bỏ qua dòng {index} vì không phải JSON object.")
            continue
        row = _normalize_row(row_value, index)
        if any(getattr(row, key) for key in OCR_VALUE_FIELDS):
            normalized_rows.append(row)

    source_version = str(envelope.get("schema_version") or "")
    if source_version and source_version != OCR_TABLE_SCHEMA_VERSION:
        warnings.append(
            f"API trả schema {source_version}; kết quả đã được chuẩn hóa về "
            f"{OCR_TABLE_SCHEMA_VERSION}."
        )

    source_status = str(envelope.get("status") or "").lower()
    if source_status == "error":
        status = "error"
    elif normalized_rows and source_status != "partial":
        status = "success"
    else:
        status = "partial"
    if not normalized_rows and status != "error":
        warnings.append("Không nhận dạng được dòng dữ liệu nào trong bảng.")

    return OcrTableResult(
        status=status,
        rows=tuple(normalized_rows),
        warnings=tuple(dict.fromkeys(warnings)),
        document_date="",
        raw_text=raw_text,
    )


def extract_response_value(payload: Any, path: str) -> Any:
    clean_path = path.strip()
    if not clean_path or clean_path == "$":
        return payload
    if clean_path.startswith("$."):
        clean_path = clean_path[2:]
    elif clean_path.startswith("$"):
        clean_path = clean_path[1:]
    tokens = [
        match.group(1) or match.group(2)
        for match in re.finditer(r"([^.\[\]]+)|\[(\d+)\]", clean_path)
    ]
    current = payload
    for token in tokens:
        if isinstance(current, list):
            try:
                current = current[int(token)]
            except (ValueError, IndexError) as error:
                raise ValueError(f"Không tìm thấy phần tử [{token}] trong response path.") from error
        elif isinstance(current, dict):
            if token not in current:
                raise ValueError(f"Không tìm thấy khóa “{token}” trong response path.")
            current = current[token]
        else:
            raise ValueError(f"Không thể đi tiếp response path tại “{token}”.")
    return current


def _decode_json_text(text: str) -> Any | None:
    candidate = text.strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", candidate, re.DOTALL | re.IGNORECASE)
    if fence:
        candidate = fence.group(1).strip()
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        pass

    decoder = json.JSONDecoder()
    positions = [
        position
        for marker in ("{", "[")
        if (position := candidate.find(marker)) >= 0
    ]
    for position in sorted(positions):
        try:
            value, _end = decoder.raw_decode(candidate[position:])
            return value
        except json.JSONDecodeError:
            continue
    return None


def _normalize_row(value: dict[str, Any], fallback_line_number: int) -> OcrTableRow:
    normalized_keys = {_normalized_key(str(key)): item for key, item in value.items()}
    fields: dict[str, Any] = {}
    for target, aliases in FIELD_ALIASES.items():
        fields[target] = ""
        for alias in aliases:
            key = _normalized_key(alias)
            if key in normalized_keys:
                fields[target] = normalized_keys[key]
                break

    line_number = _parse_line_number(fields.pop("line_number"), fallback_line_number)
    confidence = _parse_confidence(value.get("confidence"))
    return OcrTableRow(
        line_number=line_number,
        confidence=confidence,
        **{key: _text_value(fields[key]) for key in OCR_VALUE_FIELDS},
    )


def _normalized_key(value: str) -> str:
    return re.sub(r"[\s\-]+", "_", value.strip().lower())


def _parse_line_number(value: Any, fallback: int) -> int:
    match = re.search(r"\d+", _text_value(value))
    if not match:
        return fallback
    number = int(match.group())
    return number if number > 0 else fallback


def _parse_confidence(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return None
    if 1 < confidence <= 100:
        confidence /= 100
    if not 0 <= confidence <= 1:
        return None
    return confidence


def _text_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value).strip()


def _normalize_warnings(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]
