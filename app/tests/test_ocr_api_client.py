from __future__ import annotations

import json
import unittest
from email.message import Message
from unittest.mock import patch

from app.ocr.api_client import (
    OcrApiClient,
    derive_google_models_endpoint,
    derive_models_endpoint,
)
from app.ocr.models import ApiProfile, built_in_profiles, mime_type_for_path


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self.status = 200
        self._body = body
        self.headers = Message()
        self.headers["Content-Type"] = "application/json; charset=utf-8"

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class OcrApiClientTest(unittest.TestCase):
    def setUp(self) -> None:
        self.client = OcrApiClient()

    def test_json_base64_request_contains_auth_prompt_and_image(self) -> None:
        profile = ApiProfile(
            id="json",
            name="JSON",
            request_mode="json_base64",
            endpoint="https://example.test/ocr",
            image_field="image_data",
            prompt_field="instruction",
            api_key_header="X-API-Key",
            api_key_prefix="",
            extra_body={"language": "vi"},
        )

        request = self.client.build_request(
            profile,
            b"image-bytes",
            api_key="secret",
            prompt="return rows",
        )
        body = json.loads(bytes(request.data).decode("utf-8"))

        self.assertEqual("secret", request.get_header("X-api-key"))
        self.assertEqual(
            "InvoiceManager-OCR/1.0",
            request.get_header("User-agent"),
        )
        self.assertEqual("aW1hZ2UtYnl0ZXM=", body["image_data"])
        self.assertEqual("return rows", body["instruction"])
        self.assertEqual("vi", body["language"])

    def test_models_endpoint_is_derived_from_openai_compatible_url(self) -> None:
        self.assertEqual(
            "https://example.test/v1/models",
            derive_models_endpoint(
                "https://example.test/v1/chat/completions?ignored=true"
            ),
        )
        self.assertEqual(
            "http://localhost:1234/v1/models",
            derive_models_endpoint("http://localhost:1234/v1/"),
        )

    def test_google_ai_builtin_profile_matches_the_official_rest_api(self) -> None:
        profile = next(
            profile
            for profile in built_in_profiles()
            if profile.request_mode == "google_gemini"
        )

        self.assertEqual(
            "https://generativelanguage.googleapis.com/v1beta/interactions",
            profile.endpoint,
        )
        self.assertEqual("x-goog-api-key", profile.api_key_header)
        self.assertEqual("", profile.api_key_prefix)
        self.assertEqual("system", profile.prompt_role)
        self.assertEqual(
            "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000",
            derive_google_models_endpoint(profile.endpoint),
        )

    def test_google_ai_request_uses_image_system_instruction_and_json_schema(
        self,
    ) -> None:
        profile = next(
            profile
            for profile in built_in_profiles()
            if profile.request_mode == "google_gemini"
        )

        request = self.client.build_request(
            profile,
            b"processed-image",
            api_key="gemini-secret",
            prompt="Chỉ đọc bảng vật tư",
        )
        body = json.loads(bytes(request.data).decode("utf-8"))

        self.assertEqual(
            "gemini-secret", request.get_header("X-goog-api-key")
        )
        self.assertEqual("Chỉ đọc bảng vật tư", body["system_instruction"])
        self.assertEqual("image", body["input"][1]["type"])
        self.assertEqual(
            "cHJvY2Vzc2VkLWltYWdl", body["input"][1]["data"]
        )
        self.assertFalse(body["store"])
        self.assertEqual(
            "application/json", body["response_format"]["mime_type"]
        )
        self.assertEqual(
            "invoice-table/1.0",
            body["response_format"]["schema"]["properties"]["schema_version"][
                "enum"
            ][0],
        )

    @patch("urllib.request.urlopen")
    def test_google_ai_interaction_response_is_normalized(
        self, mocked_urlopen: object
    ) -> None:
        response_body = json.dumps(
            {
                "id": "interaction-1",
                "status": "completed",
                "steps": [
                    {"type": "thought"},
                    {
                        "type": "model_output",
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {
                                        "schema_version": "invoice-table/1.0",
                                        "status": "success",
                                        "rows": [
                                            {
                                                "line_number": 1,
                                                "description": "Giấy A4",
                                                "product_code": "",
                                                "unit": "Ram",
                                                "requested_quantity": "10",
                                                "actual_quantity": "10",
                                                "unit_price": "",
                                                "amount": "",
                                            }
                                        ],
                                        "warnings": [],
                                    },
                                    ensure_ascii=False,
                                ),
                            }
                        ],
                    },
                ],
            },
            ensure_ascii=False,
        ).encode("utf-8")
        mocked_urlopen.return_value = _FakeResponse(response_body)  # type: ignore[attr-defined]
        profile = next(
            profile
            for profile in built_in_profiles()
            if profile.request_mode == "google_gemini"
        )

        result = self.client.run(profile, b"image", api_key="secret")

        self.assertEqual("success", result.canonical.status)
        self.assertEqual("Giấy A4", result.canonical.rows[0].description)
        self.assertEqual("completed", result.exchange.provider_status)

    @patch("urllib.request.urlopen")
    def test_google_ai_fetch_models_filters_non_generative_models(
        self, mocked_urlopen: object
    ) -> None:
        mocked_urlopen.return_value = _FakeResponse(  # type: ignore[attr-defined]
            json.dumps(
                {
                    "models": [
                        {
                            "name": "models/gemini-3.5-flash",
                            "baseModelId": "gemini-3.5-flash",
                            "supportedGenerationMethods": ["generateContent"],
                        },
                        {
                            "name": "models/text-embedding-005",
                            "baseModelId": "text-embedding-005",
                            "supportedGenerationMethods": ["embedContent"],
                        },
                    ]
                }
            ).encode("utf-8")
        )
        profile = next(
            profile
            for profile in built_in_profiles()
            if profile.request_mode == "google_gemini"
        )

        result = self.client.fetch_models(profile, api_key="secret")
        request = mocked_urlopen.call_args.args[0]  # type: ignore[attr-defined]

        self.assertEqual(("gemini-3.5-flash",), result.models)
        self.assertIn("/v1beta/models?pageSize=1000", request.full_url)
        self.assertEqual(
            "secret", request.get_header("X-goog-api-key")
        )

    @patch("urllib.request.urlopen")
    def test_fetch_models_uses_the_same_authentication(
        self, mocked_urlopen: object
    ) -> None:
        mocked_urlopen.return_value = _FakeResponse(  # type: ignore[attr-defined]
            json.dumps(
                {
                    "data": [
                        {"id": "vision-large"},
                        {"id": "vision-small"},
                    ]
                }
            ).encode("utf-8")
        )
        profile = ApiProfile(
            id="openai",
            name="OpenAI-compatible",
            request_mode="openai_compatible",
            endpoint="https://example.test/v1/chat/completions",
            api_key_header="Authorization",
            api_key_prefix="Bearer ",
        )

        result = self.client.fetch_models(profile, api_key="secret")
        request = mocked_urlopen.call_args.args[0]  # type: ignore[attr-defined]

        self.assertEqual(
            ("vision-large", "vision-small"),
            result.models,
        )
        self.assertEqual("https://example.test/v1/models", result.endpoint)
        self.assertEqual("Bearer secret", request.get_header("Authorization"))
        self.assertEqual(
            "InvoiceManager-OCR/1.0",
            request.get_header("User-agent"),
        )

    def test_multipart_request_contains_the_processed_image(self) -> None:
        profile = ApiProfile(
            id="multipart",
            name="Multipart",
            request_mode="multipart",
            endpoint="https://example.test/ocr",
            image_field="document",
            prompt_field="prompt",
        )

        request = self.client.build_request(
            profile,
            b"\xff\xd8processed-image\xff\xd9",
            filename="processed.jpg",
            prompt="schema",
        )
        body = bytes(request.data)

        self.assertIn(b'name="document"; filename="processed.jpg"', body)
        self.assertIn(b"processed-image", body)
        self.assertIn(b'name="prompt"', body)
        self.assertIn("multipart/form-data", request.get_header("Content-type"))

    def test_openai_prompt_can_be_sent_as_system_or_user(self) -> None:
        system_profile = ApiProfile(
            id="system",
            name="System",
            request_mode="openai_compatible",
            endpoint="https://example.test/v1/chat/completions",
            model="vision-model",
            prompt_role="system",
        )

        system_request = self.client.build_request(
            system_profile,
            b"image",
            prompt="Đọc bảng vật tư",
        )
        system_body = json.loads(bytes(system_request.data).decode("utf-8"))

        self.assertEqual(["system", "user"], [
            message["role"] for message in system_body["messages"]
        ])
        self.assertEqual(
            "Đọc bảng vật tư", system_body["messages"][0]["content"]
        )
        self.assertEqual(
            "image_url",
            system_body["messages"][1]["content"][1]["type"],
        )

        user_profile = ApiProfile(
            id="user",
            name="User",
            request_mode="openai_compatible",
            endpoint="https://example.test/v1/chat/completions",
            model="vision-model",
            prompt_role="user",
        )
        user_request = self.client.build_request(
            user_profile,
            b"image",
            prompt="Đọc bảng vật tư",
        )
        user_body = json.loads(bytes(user_request.data).decode("utf-8"))

        self.assertEqual(["user"], [
            message["role"] for message in user_body["messages"]
        ])
        self.assertEqual(
            "Đọc bảng vật tư",
            user_body["messages"][0]["content"][0]["text"],
        )

    @patch("urllib.request.urlopen")
    def test_openai_compatible_response_is_normalized(
        self, mocked_urlopen: object
    ) -> None:
        response_body = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "schema_version": "invoice-table/1.0",
                                    "status": "success",
                                    "rows": [
                                        {
                                            "line_number": 1,
                                            "description": "Giấy A4",
                                            "unit": "Ram",
                                            "requested_quantity": "10",
                                            "actual_quantity": "10",
                                        }
                                    ],
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            },
            ensure_ascii=False,
        ).encode("utf-8")
        mocked_urlopen.return_value = _FakeResponse(response_body)  # type: ignore[attr-defined]
        profile = ApiProfile(
            id="openai",
            name="OpenAI-compatible",
            request_mode="openai_compatible",
            endpoint="https://example.test/v1/chat/completions",
            model="vision-model",
            response_path="choices[0].message.content",
        )

        result = self.client.run(profile, b"image", api_key="secret")

        self.assertEqual(200, result.exchange.status_code)
        self.assertEqual("Giấy A4", result.canonical.rows[0].description)


class MimeTypeTest(unittest.TestCase):
    def test_jpeg_extensions(self) -> None:
        from pathlib import Path
        self.assertEqual("image/jpeg", mime_type_for_path(Path("img.jpg")))
        self.assertEqual("image/jpeg", mime_type_for_path(Path("img.jpeg")))
        self.assertEqual("image/jpeg", mime_type_for_path(Path("img.JPG")))

    def test_png_returns_png_mime(self) -> None:
        from pathlib import Path
        self.assertEqual("image/png", mime_type_for_path(Path("img.png")))

    def test_heic_returns_heic_mime(self) -> None:
        from pathlib import Path
        self.assertEqual("image/heic", mime_type_for_path(Path("img.heic")))
        self.assertEqual("image/heif", mime_type_for_path(Path("img.heif")))

    def test_unknown_extension_defaults_to_jpeg(self) -> None:
        from pathlib import Path
        self.assertEqual("image/jpeg", mime_type_for_path(Path("img.unknown")))
        self.assertEqual("image/jpeg", mime_type_for_path(Path("img")))


if __name__ == "__main__":
    unittest.main()
