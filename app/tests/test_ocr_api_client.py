from __future__ import annotations

import json
import unittest
from email.message import Message
from unittest.mock import patch

from app.ocr.api_client import (
    BatchImage,
    OcrApiClient,
    OcrApiError,
    derive_google_models_endpoint,
    derive_models_endpoint,
    is_key_rejected_error,
    is_model_overloaded_error,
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


class KeyRejectedErrorTests(unittest.TestCase):
    def test_auth_failures_mean_the_key_itself_is_bad(self) -> None:
        for message in (
            "API trả HTTP 401: unauthorized",
            "API trả HTTP 403: PERMISSION_DENIED",
            'API trả HTTP 400: {"error": {"status": "INVALID_ARGUMENT", '
            '"message": "API key not valid. Please pass a valid API key."}}',
            "API trả HTTP 400: API_KEY_INVALID",
            "API trả HTTP 400: API key expired. Please renew the API key.",
        ):
            with self.subTest(message=message):
                self.assertTrue(is_key_rejected_error(message))

    def test_transient_failures_never_blame_the_key(self) -> None:
        for message in (
            "API trả HTTP 429: RESOURCE_EXHAUSTED",
            "API trả HTTP 500",
            "API trả HTTP 503: model is overloaded",
            "API trả HTTP 400: Unable to process input image",
            "API không phản hồi trong 90 giây.",
            "Không thể kết nối endpoint: [Errno 8] nodename nor servname",
            "Kết quả API không hợp lệ",
            "",
        ):
            with self.subTest(message=message):
                self.assertFalse(is_key_rejected_error(message))


class ModelOverloadedErrorTests(unittest.TestCase):
    def test_detects_high_demand_and_rate_limit(self) -> None:
        for message in (
            'API trả HTTP 503: {"error":{"message":"gemini-3.5-flash is currently '
            'experiencing high demand, spikes in demand are usually temporary.",'
            '"code":"service_unavailable"}}',
            "API trả HTTP 503",
            "API trả HTTP 429: RESOURCE_EXHAUSTED",
            "The model is overloaded. Please try again later.",
        ):
            with self.subTest(message=message):
                self.assertTrue(is_model_overloaded_error(message))

    def test_other_errors_are_not_overload(self) -> None:
        for message in (
            "API trả HTTP 401: unauthorized",
            "API trả HTTP 500",
            "API không phản hồi trong 90 giây.",
            "",
        ):
            with self.subTest(message=message):
                self.assertFalse(is_model_overloaded_error(message))


def _gemini_payload(results: list[dict]) -> bytes:
    text = json.dumps({"results": results}, ensure_ascii=False)
    return json.dumps(
        {"steps": [{"type": "model_output", "content": [{"type": "text", "text": text}]}]}
    ).encode("utf-8")


def _table(index: int, *names: str) -> dict:
    return {
        "image_index": index,
        "schema_version": "invoice-table/1.0",
        "status": "success",
        "rows": [
            {"line_number": n + 1, "description": name, "actual_quantity": "1"}
            for n, name in enumerate(names)
        ],
    }


class BatchRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = next(
            p for p in built_in_profiles() if p.request_mode == "google_gemini"
        )
        self.images = [
            BatchImage("a.jpg", b"AAA"),
            BatchImage("b.jpg", b"BBB"),
            BatchImage("c.jpg", b"CCC"),
        ]

    def _run(self, results: list[dict], captured: dict | None = None):
        def fake_urlopen(request, timeout=None):
            if captured is not None:
                captured["body"] = json.loads(bytes(request.data).decode("utf-8"))
                captured["timeout"] = timeout
                captured["key"] = request.get_header("X-goog-api-key")
            return _FakeResponse(_gemini_payload(results))

        with patch("urllib.request.urlopen", fake_urlopen):
            return OcrApiClient().run_batch(
                self.profile, self.images, api_key="secret", prompt="Đọc bảng"
            )

    def test_returns_one_result_per_image_in_sent_order(self) -> None:
        captured: dict = {}
        # API trả lộn thứ tự: kết quả phải được ghép lại theo image_index.
        results = self._run(
            [_table(3, "c1"), _table(1, "a1", "a2"), _table(2, "b1")], captured
        )

        self.assertEqual(
            [["a1", "a2"], ["b1"], ["c1"]],
            [[r.description for r in item.canonical.rows] for item in results],
        )
        body = captured["body"]
        images = [part for part in body["input"] if part["type"] == "image"]
        self.assertEqual(3, len(images))
        self.assertEqual("QUFB", images[0]["data"])
        self.assertEqual("secret", captured["key"])
        self.assertEqual("Đọc bảng", body["system_instruction"])
        self.assertEqual(
            "array", body["response_format"]["schema"]["properties"]["results"]["type"]
        )
        item_props = body["response_format"]["schema"]["properties"]["results"][
            "items"
        ]["properties"]
        self.assertIn("image_index", item_props)
        self.assertIn("rows", item_props)

    def test_timeout_scales_with_the_number_of_images(self) -> None:
        captured: dict = {}
        self._run([_table(1, "a"), _table(2, "b"), _table(3, "c")], captured)
        self.assertEqual(self.profile.timeout_seconds * 3, captured["timeout"])

    def test_missing_image_fails_the_whole_group(self) -> None:
        with self.assertRaisesRegex(OcrApiError, "thiếu ảnh"):
            self._run([_table(1, "a"), _table(3, "c")])

    def test_duplicate_or_unknown_index_fails_the_whole_group(self) -> None:
        with self.assertRaisesRegex(OcrApiError, "lệch ảnh"):
            self._run([_table(1, "a"), _table(1, "a"), _table(2, "b"), _table(3, "c")])
        with self.assertRaisesRegex(OcrApiError, "lệch ảnh"):
            self._run([_table(1, "a"), _table(2, "b"), _table(9, "z")])

    def test_only_google_gemini_supports_batches(self) -> None:
        profile = next(p for p in built_in_profiles() if p.request_mode == "multipart")
        with self.assertRaises(ValueError):
            OcrApiClient().run_batch(profile, self.images, api_key="k", prompt="p")

    def test_rejects_empty_and_oversized_groups(self) -> None:
        with self.assertRaises(ValueError):
            OcrApiClient().run_batch(self.profile, [], api_key="k", prompt="p")
        with self.assertRaises(ValueError):
            OcrApiClient().run_batch(
                self.profile, self.images * 3, api_key="k", prompt="p"
            )
