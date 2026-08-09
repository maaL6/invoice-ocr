"""Hợp đồng dữ liệu OCR trung lập dùng bởi production và OCR Lab."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date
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
        "document_date": {
            "type": "string",
            "description": (
                "Ngày lập phiếu ngay dưới tiêu đề PHIẾU XUẤT KHO, chuẩn hóa yyyy-MM-dd; "
                "để trống nếu không đọc chắc chắn."
            ),
        },
        "recipient_name": {
            "type": "string",
            "description": "Nội dung điền sau nhãn Họ và tên người nhận hàng.",
        },
        "recipient_department": {
            "type": "string",
            "description": "Nội dung điền sau nhãn Địa chỉ (bộ phận).",
        },
        "export_reason": {
            "type": "string",
            "description": "Nội dung điền sau nhãn Lý do xuất kho.",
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
    "required": [
        "schema_version",
        "status",
        "document_date",
        "recipient_name",
        "recipient_department",
        "export_reason",
        "rows",
        "warnings",
    ],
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
Chỉ nhận dạng các dòng dữ liệu trong bảng vật tư/hàng hóa và bốn trường ở phần đầu
của phiếu xuất kho: ngày lập phiếu, họ tên người nhận, địa chỉ/bộ phận và lý do xuất kho.
Nhận dạng ngày lập phiếu theo mốc nội dung sau:
- Tìm tiêu đề in hoa, cỡ chữ lớn "PHIẾU XUẤT KHO".
- document_date là dòng "Ngày ... tháng ... năm ..." nằm NGAY BÊN DƯỚI tiêu đề đó,
  thường ở giữa phần đầu phiếu và phía trên thông tin người nhận/bảng sản phẩm.
- Xác định vị trí tương đối theo tiêu đề, không dùng tọa độ pixel tuyệt đối; tờ phiếu
  có thể chiếm phần lớn hoặc chỉ một phần nhỏ của ảnh, bị nghiêng hoặc méo phối cảnh.
Bỏ qua các phần tiêu đề khác, chữ ký, dòng "Cộng" và mọi ghi chú nằm ngoài bảng.

Trả về duy nhất một JSON object, không kèm Markdown hay giải thích:
{
  "schema_version": "invoice-table/1.0",
  "status": "success",
  "document_date": "2026-07-26",
  "recipient_name": "C.Phương Anh",
  "recipient_department": "T4N7T",
  "export_reason": "",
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
- Chỉ đọc ngày lập phiếu ở dòng ngay dưới tiêu đề lớn "PHIẾU XUẤT KHO". Không lấy
  dòng ngày gần khu vực chữ ký cuối trang, ngày trong dòng thông tư/mẫu biểu, hoặc
  bất kỳ ngày nào ở vị trí khác.
- Ghép phần số in sẵn với chữ/số viết tay trên cùng dòng. Ví dụ mẫu in sẵn "năm 202..."
  và người dùng viết thêm "6" phải được hiểu là năm 2026.
- Chuẩn hóa ngày đọc được thành yyyy-MM-dd. Nếu không nhìn rõ đủ ngày, tháng, năm thì trả chuỗi rỗng.
- recipient_name chỉ chứa phần viết tay/điền sau nhãn "Họ và tên người nhận hàng".
- recipient_department chỉ chứa phần viết tay/điền sau nhãn "Địa chỉ (bộ phận)".
- export_reason chỉ chứa phần viết tay/điền sau nhãn "Lý do xuất kho" ở gạch đầu dòng thứ hai.
- Không đưa các nhãn in sẵn, dấu chấm dẫn, dấu gạch đầu dòng hoặc nội dung của trường
  kế bên vào ba giá trị trên. Giữ nguyên chữ viết tắt nhìn thấy; trường trống trả chuỗi rỗng.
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
    recipient_name: str = ""
    recipient_department: str = ""
    export_reason: str = ""
    raw_text: str = ""
    schema_version: str = OCR_TABLE_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "schema_version": self.schema_version,
            "status": self.status,
            "document_date": self.document_date,
            "recipient_name": self.recipient_name,
            "recipient_department": self.recipient_department,
            "export_reason": self.export_reason,
            "rows": [row.to_dict() for row in self.rows],
            "warnings": list(self.warnings),
        }
        if self.raw_text:
            result["raw_text"] = self.raw_text
        return result

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)

    def combined_note_text(self) -> str:
        """Join recognized header fields in their visual order for one image."""
        return " ".join(
            value
            for value in (
                self.recipient_name,
                self.recipient_department,
                self.export_reason,
            )
            if value
        )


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
    raw_document_date = str(
        envelope.get("document_date")
        or envelope.get("ngay_chung_tu")
        or envelope.get("ngày_chứng_từ")
        or ""
    ).strip()
    document_date = normalize_ocr_document_date(raw_document_date)
    if raw_document_date and not document_date:
        warnings.append("Ngày phía trên bảng không hợp lệ nên không được áp dụng.")
    recipient_name = normalize_ocr_metadata_text(
        envelope.get("recipient_name")
        or envelope.get("receiver_name")
        or envelope.get("ho_ten_nguoi_nhan")
        or envelope.get("họ_tên_người_nhận")
    )
    recipient_department = normalize_ocr_metadata_text(
        envelope.get("recipient_department")
        or envelope.get("recipient_address")
        or envelope.get("dia_chi_bo_phan")
        or envelope.get("địa_chỉ_bộ_phận")
    )
    export_reason = normalize_ocr_metadata_text(
        envelope.get("export_reason")
        or envelope.get("reason")
        or envelope.get("ly_do_xuat_kho")
        or envelope.get("lý_do_xuất_kho")
    )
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
        document_date=document_date,
        recipient_name=recipient_name,
        recipient_department=recipient_department,
        export_reason=export_reason,
        raw_text=raw_text,
    )


def normalize_ocr_metadata_text(value: object) -> str:
    """Clean one handwritten header value without inventing missing content."""
    text = " ".join(str(value or "").split())
    return text.strip(" .,:;|-–—")


def normalize_ocr_document_date(value: object) -> str:
    """Normalize the fixed date above the item table without guessing missing parts."""
    text = str(value or "").strip()
    if not text:
        return ""
    patterns = (
        r"(?:ngày\s*:?\s*)?(\d{1,2})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*(\d{4})",
        r"(?:ngày\s*:?\s*)?(\d{1,2})\s*tháng\s*(\d{1,2})\s*năm\s*(\d{4})",
        r"(\d{4})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*(\d{1,2})",
    )
    for index, pattern in enumerate(patterns):
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match is None:
            continue
        first, second, third = (int(part) for part in match.groups())
        year, month, day = (
            (first, second, third) if index == 2 else (third, second, first)
        )
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            return ""
    return ""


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
