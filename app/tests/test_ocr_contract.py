from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.ocr.models import (
    DEFAULT_TABLE_PROMPT,
    OCR_TABLE_SCHEMA_VERSION,
    ApiProfile,
    extract_response_value,
    normalize_ocr_document_date,
    normalize_ocr_payload,
)
from app.ocr_lab.profile_store import ApiProfileStore
from app.ui.invoice_table import INVOICE_COLUMNS


class OcrContractTest(unittest.TestCase):
    def test_default_prompt_anchors_issue_date_below_the_large_title(self) -> None:
        self.assertIn("document_date", DEFAULT_TABLE_PROMPT)
        self.assertIn('NGAY BÊN DƯỚI tiêu đề đó', DEFAULT_TABLE_PROMPT)
        self.assertIn('tiêu đề lớn "PHIẾU XUẤT KHO"', DEFAULT_TABLE_PROMPT)
        self.assertIn("không dùng tọa độ pixel tuyệt đối", DEFAULT_TABLE_PROMPT)
        self.assertIn("khu vực chữ ký cuối trang", DEFAULT_TABLE_PROMPT)
        self.assertIn('mẫu in sẵn "năm 202..."', DEFAULT_TABLE_PROMPT)
        self.assertIn('"Họ và tên người nhận hàng"', DEFAULT_TABLE_PROMPT)
        self.assertIn('"Địa chỉ (bộ phận)"', DEFAULT_TABLE_PROMPT)
        self.assertIn('"Lý do xuất kho"', DEFAULT_TABLE_PROMPT)

    def test_contract_fields_match_the_existing_invoice_table(self) -> None:
        result = normalize_ocr_payload(
            {
                "schema_version": OCR_TABLE_SCHEMA_VERSION,
                "status": "success",
                "document_date": "Ngày 26 tháng 7 năm 2026",
                "recipient_name": "  C.Phương   Anh  ",
                "recipient_department": "T4N7T",
                "export_reason": "",
                "rows": [
                    {
                        "line_number": 1,
                        "description": "Giấy in A4",
                        "product_code": "",
                        "unit": "Ram",
                        "requested_quantity": "85",
                        "actual_quantity": "85",
                        "unit_price": "",
                        "amount": "",
                        "confidence": 0.94,
                    }
                ],
            }
        )

        self.assertEqual("success", result.status)
        self.assertEqual(1, len(result.rows))
        self.assertEqual("Giấy in A4", result.rows[0].description)
        self.assertEqual("85", result.rows[0].requested_quantity)
        self.assertEqual("2026-07-26", result.document_date)
        self.assertEqual("2026-07-26", result.to_dict()["document_date"])
        self.assertEqual("C.Phương Anh", result.recipient_name)
        self.assertEqual("T4N7T", result.recipient_department)
        self.assertEqual("", result.export_reason)
        self.assertEqual("C.Phương Anh T4N7T", result.combined_note_text())
        self.assertEqual("C.Phương Anh", result.to_dict()["recipient_name"])
        self.assertEqual(
            [column.key for column in INVOICE_COLUMNS if column.key != "line_number"],
            [
                key
                for key in result.rows[0].to_dict()
                if key not in {"line_number", "confidence"}
            ],
        )

    def test_document_date_is_normalized_without_guessing_invalid_values(self) -> None:
        self.assertEqual(
            "2026-07-26",
            normalize_ocr_document_date("Ngày 26 tháng 7 năm 2026"),
        )
        self.assertEqual("2026-07-26", normalize_ocr_document_date("Ngày: 26/07/2026"))
        self.assertEqual("", normalize_ocr_document_date("Ngày 31 tháng 2 năm 2026"))
        self.assertEqual("", normalize_ocr_document_date("tháng 7 năm 2026"))

    def test_openai_fenced_content_is_extracted_and_aliases_are_normalized(self) -> None:
        payload = {
            "choices": [
                {
                    "message": {
                        "content": """```json
                        {
                          "rows": [{
                            "stt": "2)",
                            "ten_hang": "Bút bi",
                            "ma_so": "BB-01",
                            "don_vi_tinh": "cái",
                            "so_luong_yeu_cau": "02",
                            "so_luong_thuc_xuat": "02",
                            "don_gia": "",
                            "thanh_tien": ""
                          }]
                        }
                        ```"""
                    }
                }
            ]
        }

        content = extract_response_value(payload, "choices[0].message.content")
        result = normalize_ocr_payload(content)

        self.assertEqual(2, result.rows[0].line_number)
        self.assertEqual("Bút bi", result.rows[0].description)
        self.assertEqual("02", result.rows[0].actual_quantity)

    def test_plain_text_remains_available_but_is_not_guessed_into_rows(self) -> None:
        result = normalize_ocr_payload("Giấy A4 | Ram | 10 | 10")

        self.assertEqual("partial", result.status)
        self.assertEqual((), result.rows)
        self.assertIn("Giấy A4", result.raw_text)
        self.assertTrue(result.warnings)

    def test_profile_store_never_has_an_api_key_field(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "profiles.json"
            store = ApiProfileStore(path)
            profile = ApiProfile(
                id="custom-1",
                name="API nội bộ",
                request_mode="multipart",
                endpoint="https://example.test/ocr",
            )

            store.save(profile)
            stored_text = path.read_text(encoding="utf-8")
            restored = store.list_all()

        self.assertNotIn('"api_key":', stored_text)
        self.assertEqual([profile], restored)
        self.assertEqual(profile.to_dict(), json.loads(stored_text)[0])


if __name__ == "__main__":
    unittest.main()
