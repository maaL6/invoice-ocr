"""HTTP client OCR trung lập; không phụ thuộc giao diện hoặc session của Lab."""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from email.message import Message
from typing import Any
from urllib.parse import urlparse, urlunparse
from uuid import uuid4

from app.ocr.models import (
    DEFAULT_TABLE_PROMPT,
    OCR_TABLE_RESPONSE_SCHEMA,
    ApiProfile,
    OcrTableResult,
    normalize_ocr_payload,
)

DEFAULT_USER_AGENT = "InvoiceManager-OCR/1.0"


class OcrApiError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ApiExchange:
    status_code: int
    elapsed_ms: int
    response_content_type: str
    raw_response: str
    payload: Any
    provider_status: str = ""


@dataclass(frozen=True, slots=True)
class OcrRunResult:
    canonical: OcrTableResult
    exchange: ApiExchange


@dataclass(frozen=True, slots=True)
class ModelListResult:
    models: tuple[str, ...]
    endpoint: str
    status_code: int
    elapsed_ms: int


class OcrApiClient:
    def fetch_models(
        self,
        profile: ApiProfile,
        *,
        api_key: str = "",
    ) -> ModelListResult:
        endpoint = (
            derive_google_models_endpoint(profile.endpoint)
            if profile.request_mode == "google_gemini"
            else derive_models_endpoint(profile.endpoint)
        )
        _validate_endpoint(endpoint, "Endpoint models")
        headers = _request_headers(profile)
        if api_key.strip() and profile.api_key_header.strip():
            headers[profile.api_key_header.strip()] = (
                f"{profile.api_key_prefix}{api_key.strip()}"
            )
        request = urllib.request.Request(
            endpoint,
            headers=headers,
            method="GET",
        )
        started = time.monotonic()
        try:
            with urllib.request.urlopen(
                request, timeout=profile.timeout_seconds
            ) as response:
                response_bytes = response.read()
                status_code = int(response.status)
                content_type = response.headers.get("Content-Type", "")
                response_headers = response.headers
        except urllib.error.HTTPError as error:
            response_text = _decode_response(error.read(), error.headers)
            summary = response_text[:1000].strip()
            raise OcrApiError(
                f"API models trả HTTP {error.code}"
                + (f": {summary}" if summary else ".")
            ) from error
        except urllib.error.URLError as error:
            reason = getattr(error, "reason", error)
            raise OcrApiError(f"Không thể kết nối endpoint models: {reason}") from error
        except TimeoutError as error:
            raise OcrApiError(
                f"API models không phản hồi trong {profile.timeout_seconds} giây."
            ) from error

        elapsed_ms = round((time.monotonic() - started) * 1000)
        raw_response = _decode_response(response_bytes, response_headers)
        payload = _parse_response(raw_response, content_type)
        models = _extract_model_ids(
            payload,
            gemini_only=profile.request_mode == "google_gemini",
        )
        if not models:
            raise OcrApiError(
                "Endpoint models phản hồi thành công nhưng không tìm thấy model nào."
            )
        return ModelListResult(
            models=tuple(models),
            endpoint=endpoint,
            status_code=status_code,
            elapsed_ms=elapsed_ms,
        )

    def run(
        self,
        profile: ApiProfile,
        image_bytes: bytes,
        *,
        api_key: str = "",
        filename: str = "ocr-input.jpg",
        mime_type: str = "image/jpeg",
        prompt: str = DEFAULT_TABLE_PROMPT,
    ) -> OcrRunResult:
        request = self.build_request(
            profile,
            image_bytes,
            api_key=api_key,
            filename=filename,
            mime_type=mime_type,
            prompt=prompt,
        )
        started = time.monotonic()
        try:
            with urllib.request.urlopen(
                request, timeout=profile.timeout_seconds
            ) as response:
                response_bytes = response.read()
                status_code = int(response.status)
                content_type = response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as error:
            response_bytes = error.read()
            response_text = _decode_response(response_bytes, error.headers)
            summary = response_text[:1000].strip()
            raise OcrApiError(
                f"API trả HTTP {error.code}"
                + (f": {summary}" if summary else ".")
            ) from error
        except urllib.error.URLError as error:
            reason = getattr(error, "reason", error)
            raise OcrApiError(f"Không thể kết nối endpoint: {reason}") from error
        except TimeoutError as error:
            raise OcrApiError(
                f"API không phản hồi trong {profile.timeout_seconds} giây."
            ) from error

        elapsed_ms = round((time.monotonic() - started) * 1000)
        raw_response = _decode_response(response_bytes, response.headers)
        payload = _parse_response(raw_response, content_type)
        if profile.request_mode == "google_gemini":
            canonical = normalize_ocr_payload(_extract_gemini_output_text(payload))
        else:
            canonical = normalize_ocr_payload(payload, profile.response_path)
        return OcrRunResult(
            canonical=canonical,
            exchange=ApiExchange(
                status_code=status_code,
                elapsed_ms=elapsed_ms,
                response_content_type=content_type,
                raw_response=raw_response,
                payload=payload,
                provider_status=(
                    str(payload.get("status") or "")
                    if isinstance(payload, dict)
                    else ""
                ),
            ),
        )

    def build_request(
        self,
        profile: ApiProfile,
        image_bytes: bytes,
        *,
        api_key: str = "",
        filename: str = "ocr-input.jpg",
        mime_type: str = "image/jpeg",
        prompt: str = DEFAULT_TABLE_PROMPT,
    ) -> urllib.request.Request:
        endpoint = profile.endpoint.strip()
        _validate_endpoint(endpoint, "Endpoint")
        if not image_bytes:
            raise ValueError("Ảnh gửi OCR đang trống.")

        headers = _request_headers(profile)
        if api_key.strip() and profile.api_key_header.strip():
            headers[profile.api_key_header.strip()] = (
                f"{profile.api_key_prefix}{api_key.strip()}"
            )

        if profile.request_mode == "multipart":
            body, content_type = _multipart_body(
                profile,
                image_bytes,
                filename=filename,
                mime_type=mime_type,
                prompt=prompt,
            )
            headers["Content-Type"] = content_type
        elif profile.request_mode == "google_gemini":
            if not profile.model.strip():
                raise ValueError("Cần chọn model Gemini.")
            image_data = base64.b64encode(image_bytes).decode("ascii")
            if profile.prompt_role == "system":
                input_items: list[dict[str, Any]] = [
                    {
                        "type": "text",
                        "text": "Hãy nhận dạng bảng trong ảnh theo chỉ dẫn hệ thống.",
                    },
                    {
                        "type": "image",
                        "data": image_data,
                        "mime_type": mime_type,
                    },
                ]
            else:
                input_items = [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image",
                        "data": image_data,
                        "mime_type": mime_type,
                    },
                ]
            body_value = dict(profile.extra_body)
            body_value.update(
                {
                    "model": profile.model.strip().removeprefix("models/"),
                    "input": input_items,
                    "response_format": {
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": OCR_TABLE_RESPONSE_SCHEMA,
                    },
                    "store": False,
                }
            )
            if profile.prompt_role == "system":
                body_value["system_instruction"] = prompt
            body = json.dumps(body_value, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        elif profile.request_mode == "json_base64":
            body_value = dict(profile.extra_body)
            body_value[profile.image_field or "image"] = base64.b64encode(
                image_bytes
            ).decode("ascii")
            body_value["mime_type"] = mime_type
            if profile.prompt_field:
                body_value[profile.prompt_field] = prompt
            if profile.model:
                body_value.setdefault("model", profile.model)
            body = json.dumps(body_value, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        elif profile.request_mode == "openai_compatible":
            if not profile.model.strip():
                raise ValueError("Cần nhập tên model cho preset OpenAI-compatible.")
            body_value = dict(profile.extra_body)
            image_content = {
                "type": "image_url",
                "image_url": {
                    "url": (
                        f"data:{mime_type};base64,"
                        f"{base64.b64encode(image_bytes).decode('ascii')}"
                    )
                },
            }
            if profile.prompt_role == "system":
                messages: list[dict[str, Any]] = [
                    {"role": "system", "content": prompt},
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": "Hãy nhận dạng bảng trong ảnh theo chỉ dẫn hệ thống.",
                            },
                            image_content,
                        ],
                    },
                ]
            else:
                messages = [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            image_content,
                        ],
                    }
                ]
            body_value.update(
                {
                    "model": profile.model.strip(),
                    "messages": messages,
                }
            )
            body_value.setdefault("temperature", 0)
            body = json.dumps(body_value, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        else:
            raise ValueError(f"Kiểu request chưa được hỗ trợ: {profile.request_mode}")

        return urllib.request.Request(
            endpoint,
            data=body,
            headers=headers,
            method="POST",
        )


def _request_headers(profile: ApiProfile) -> dict[str, str]:
    return {
        "Accept": "application/json",
        "User-Agent": DEFAULT_USER_AGENT,
        **profile.extra_headers,
    }


def _multipart_body(
    profile: ApiProfile,
    image_bytes: bytes,
    *,
    filename: str,
    mime_type: str,
    prompt: str,
) -> tuple[bytes, str]:
    boundary = f"----InvoiceManagerOCR{uuid4().hex}"
    chunks: list[bytes] = []

    fields = dict(profile.extra_body)
    if profile.prompt_field:
        fields[profile.prompt_field] = prompt
    if profile.model:
        fields.setdefault("model", profile.model)

    for name, value in fields.items():
        chunks.extend(
            (
                f"--{boundary}\r\n".encode("ascii"),
                (
                    f'Content-Disposition: form-data; name="{_quoted(str(name))}"'
                    "\r\n\r\n"
                ).encode("utf-8"),
                (
                    json.dumps(value, ensure_ascii=False)
                    if isinstance(value, (dict, list))
                    else str(value)
                ).encode("utf-8"),
                b"\r\n",
            )
        )

    chunks.extend(
        (
            f"--{boundary}\r\n".encode("ascii"),
            (
                f'Content-Disposition: form-data; name="{_quoted(profile.image_field or "file")}"; '
                f'filename="{_quoted(filename)}"\r\n'
            ).encode("utf-8"),
            f"Content-Type: {mime_type}\r\n\r\n".encode("ascii"),
            image_bytes,
            b"\r\n",
            f"--{boundary}--\r\n".encode("ascii"),
        )
    )
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _quoted(value: str) -> str:
    return value.replace("\\", "_").replace('"', "_").replace("\r", "").replace("\n", "")


def _decode_response(data: bytes, headers: Message | Any) -> str:
    charset = None
    if headers is not None:
        try:
            charset = headers.get_content_charset()
        except AttributeError:
            charset = None
    return data.decode(charset or "utf-8", errors="replace")


def _parse_response(text: str, content_type: str) -> Any:
    if "json" in content_type.lower():
        try:
            return json.loads(text)
        except json.JSONDecodeError as error:
            raise OcrApiError("API khai báo JSON nhưng nội dung JSON không hợp lệ.") from error
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def derive_models_endpoint(endpoint: str) -> str:
    """Suy ra endpoint liệt kê model từ URL OpenAI-compatible."""
    parsed = urlparse(endpoint.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Cần nhập endpoint OCR hợp lệ trước khi lấy model.")
    path = parsed.path.rstrip("/")
    known_suffixes = (
        "/chat/completions",
        "/completions",
        "/responses",
        "/models",
    )
    for suffix in known_suffixes:
        if path.endswith(suffix):
            path = path[: -len(suffix)] + "/models"
            break
    else:
        last_segment = path.rsplit("/", 1)[-1].lower()
        if not path or last_segment in {"api", "v1", "v2"}:
            path = f"{path}/models"
        else:
            parent = path.rsplit("/", 1)[0] if "/" in path else ""
            path = f"{parent}/models"
    return urlunparse(parsed._replace(path=path, query="", fragment=""))


def derive_google_models_endpoint(endpoint: str) -> str:
    parsed = urlparse(endpoint.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Cần nhập endpoint Google AI hợp lệ trước khi lấy model.")
    path = parsed.path.rstrip("/")
    marker = "/v1beta/"
    if marker in f"{path}/":
        prefix = path.split(marker, 1)[0]
        models_path = f"{prefix}/v1beta/models"
    else:
        models_path = "/v1beta/models"
    return urlunparse(
        parsed._replace(
            path=models_path,
            query="pageSize=1000",
            fragment="",
        )
    )


def _validate_endpoint(endpoint: str, label: str) -> None:
    parsed = urlparse(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"{label} phải là URL http:// hoặc https:// hợp lệ.")


def _extract_model_ids(payload: Any, *, gemini_only: bool = False) -> list[str]:
    values: Any
    if isinstance(payload, dict):
        values = payload.get("data")
        if not isinstance(values, list):
            values = payload.get("models")
    else:
        values = payload
    if not isinstance(values, list):
        return []

    models: list[str] = []
    for item in values:
        if isinstance(item, str):
            model_id = item.strip()
        elif isinstance(item, dict):
            model_id = str(
                item.get("baseModelId")
                or item.get("id")
                or item.get("name")
                or item.get("model")
                or ""
            ).strip()
            if gemini_only:
                actions = (
                    item.get("supportedActions")
                    or item.get("supportedGenerationMethods")
                    or ()
                )
                if isinstance(actions, list) and actions and not any(
                    action in {"generateContent", "interactions", "createInteraction"}
                    for action in actions
                ):
                    model_id = ""
        else:
            model_id = ""
        model_id = model_id.removeprefix("models/")
        if gemini_only and "gemini" not in model_id.lower():
            model_id = ""
        if model_id and model_id not in models:
            models.append(model_id)
    return models


def _extract_gemini_output_text(payload: Any) -> str:
    if not isinstance(payload, dict):
        raise OcrApiError("Google AI trả phản hồi không phải JSON object.")
    steps = payload.get("steps")
    if isinstance(steps, list):
        for step in reversed(steps):
            if not isinstance(step, dict) or step.get("type") != "model_output":
                continue
            content = step.get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                if (
                    isinstance(block, dict)
                    and block.get("type") == "text"
                    and isinstance(block.get("text"), str)
                ):
                    return str(block["text"])
    status = str(payload.get("status") or "")
    error = payload.get("error")
    details = f": {error}" if error else ""
    raise OcrApiError(
        f"Google AI không trả về nội dung text"
        + (f" (status: {status})" if status else "")
        + details
    )
