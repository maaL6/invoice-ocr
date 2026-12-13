"""Chọn model OCR và quyết định khi nào đổi sang model dự phòng.

Router thuần Python (không phụ thuộc Qt) để test được. Trạng thái "model đang
hỏng" dùng chung cho cả phiên: một lần chuyển là các ảnh sau dùng thẳng model
kế tiếp thay vì lần lượt thử lại model đang lỗi.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable
from enum import Enum

from app.ocr.api_client import is_key_rejected_error

DEFAULT_COOLDOWN_SECONDS = 300.0

_UNAVAILABLE = re.compile(
    r"no longer available"
    r"|HTTP\s+404\b[\s\S]*\bmodel"
    r"|limit:\s*0\b",
    re.IGNORECASE,
)
_OVERLOADED = re.compile(
    r"HTTP\s+503\b|high demand|overloaded|service_unavailable",
    re.IGNORECASE,
)
_RATE_LIMITED = re.compile(r"HTTP\s+429\b|RESOURCE_EXHAUSTED", re.IGNORECASE)
_BAD_RESPONSE = re.compile(r"không hợp lệ|thiếu ảnh|lệch ảnh", re.IGNORECASE)
# Yêu cầu bị từ chối vì nội dung (ảnh hỏng, quá lớn, tham số sai): thử lại y hệt
# bằng key/model khác cũng lỗi y như vậy.
_BAD_REQUEST = re.compile(r"HTTP\s+(?:400|413|422)\b", re.IGNORECASE)
# Model chậm hoặc lỗi máy chủ: timeout, 500/502/504.
_SERVER_ERROR = re.compile(
    r"HTTP\s+(?:500|502|504)\b|không phản hồi trong|timed out", re.IGNORECASE
)
_NETWORK = re.compile(r"Không thể kết nối endpoint", re.IGNORECASE)


class FailureKind(Enum):
    KEY_REJECTED = "key_rejected"
    MODEL_UNAVAILABLE = "model_unavailable"
    MODEL_OVERLOADED = "model_overloaded"
    RATE_LIMITED = "rate_limited"
    BAD_RESPONSE = "bad_response"
    BAD_REQUEST = "bad_request"
    SERVER_ERROR = "server_error"
    NETWORK = "network"
    OTHER = "other"


def classify_failure(message: str) -> FailureKind:
    text = message or ""
    if is_key_rejected_error(text):
        return FailureKind.KEY_REJECTED
    # Kiểm tra "không còn dùng được" trước 429: hạn mức 0 cũng là HTTP 429 nhưng
    # model sẽ không bao giờ chạy được với tài khoản này.
    if _UNAVAILABLE.search(text):
        return FailureKind.MODEL_UNAVAILABLE
    if _OVERLOADED.search(text):
        return FailureKind.MODEL_OVERLOADED
    if _RATE_LIMITED.search(text):
        return FailureKind.RATE_LIMITED
    if _BAD_RESPONSE.search(text):
        return FailureKind.BAD_RESPONSE
    if _BAD_REQUEST.search(text):
        return FailureKind.BAD_REQUEST
    if _SERVER_ERROR.search(text):
        return FailureKind.SERVER_ERROR
    if _NETWORK.search(text):
        return FailureKind.NETWORK
    return FailureKind.OTHER


class OcrModelRouter:
    def __init__(
        self,
        models: Iterable[str],
        *,
        cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        chain: list[str] = []
        for model in models:
            value = model.strip()
            if value and value not in chain:
                chain.append(value)
        self.models: tuple[str, ...] = tuple(chain)
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._cool_until: dict[str, float] = {}
        self._unavailable: set[str] = set()
        self._rate_limited: dict[str, set[str]] = {}

    def current_model(self) -> str:
        if not self.models:
            return ""
        now = self._clock()
        candidates = [m for m in self.models if m not in self._unavailable]
        for model in candidates:
            if self._cool_until.get(model, 0.0) <= now:
                return model
        if candidates:
            # Mọi model còn lại đều đang nghỉ: dùng cái sắp hồi phục sớm nhất.
            return min(candidates, key=lambda m: self._cool_until.get(m, 0.0))
        return self.models[0]

    def available_models(self) -> list[str]:
        """Các model nên thử ngay, theo thứ tự ưu tiên.

        Bỏ model đang nghỉ hoặc đã loại. Nếu mọi model đều đang nghỉ thì trả về
        đúng một model sắp hồi phục sớm nhất để vẫn có thể thử.
        """
        now = self._clock()
        ready = [
            m
            for m in self.models
            if m not in self._unavailable and self._cool_until.get(m, 0.0) <= now
        ]
        if ready:
            return ready
        current = self.current_model()
        return [current] if current else []

    def is_fallback(self, model: str) -> bool:
        return bool(self.models) and model != self.models[0]

    def report(
        self,
        model: str,
        key: str,
        message: str,
        active_keys: Iterable[str],
    ) -> FailureKind:
        kind = classify_failure(message)
        if kind is FailureKind.MODEL_UNAVAILABLE:
            self._unavailable.add(model)
        elif kind in (FailureKind.MODEL_OVERLOADED, FailureKind.SERVER_ERROR):
            self._cool(model)
        elif kind is FailureKind.RATE_LIMITED:
            limited = self._rate_limited.setdefault(model, set())
            limited.add(key)
            if set(active_keys) <= limited:
                self._cool(model)
        return kind

    def report_success(self, model: str) -> None:
        self._cool_until.pop(model, None)
        self._rate_limited.pop(model, None)

    def _cool(self, model: str) -> None:
        self._cool_until[model] = self._clock() + self.cooldown_seconds
        self._rate_limited.pop(model, None)
