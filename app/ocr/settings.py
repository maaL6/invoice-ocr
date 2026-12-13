"""Cấu hình OCR production, gồm pool API key lưu trong JSON của ứng dụng."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from app.ocr.api_client import MAX_BATCH_IMAGES
from app.ocr.models import ApiProfile


@dataclass(frozen=True, slots=True, init=False)
class OcrRunConfig:
    """Một profile OCR và các API key có thể chạy song song.

    ``api_key`` vẫn được nhận ở hàm khởi tạo và expose như property để giữ
    tương thích với các tích hợp cũ; mã mới nên dùng ``api_keys``.
    """

    profile: ApiProfile
    api_keys: tuple[str, ...]
    disabled_api_keys: tuple[str, ...]
    parallelism: int
    key_limit: int
    fallback_models: tuple[str, ...]
    batch_size: int

    def __init__(
        self,
        profile: ApiProfile,
        api_key: str = "",
        *,
        api_keys: tuple[str, ...] | list[str] = (),
        disabled_api_keys: tuple[str, ...] | list[str] = (),
        parallelism: int = 3,
        key_limit: int = 5,
        fallback_models: tuple[str, ...] | list[str] = (),
        batch_size: int = 1,
    ) -> None:
        values = list(api_keys)
        if api_key.strip() and not values:
            values.append(api_key)
        disabled_values = {
            value.strip().removeprefix("*").strip()
            for value in disabled_api_keys
            if value.strip().removeprefix("*").strip()
        }
        normalized_values: list[str] = []
        for raw_value in values:
            value = raw_value.strip()
            marked_disabled = value.startswith("*")
            value = value.removeprefix("*").strip()
            if not value or value in normalized_values:
                continue
            normalized_values.append(value)
            if marked_disabled:
                disabled_values.add(value)
        normalized = tuple(normalized_values)
        disabled = tuple(value for value in normalized if value in disabled_values)
        object.__setattr__(self, "profile", profile)
        object.__setattr__(self, "api_keys", normalized)
        object.__setattr__(self, "disabled_api_keys", disabled)
        object.__setattr__(self, "parallelism", max(1, min(32, int(parallelism))))
        object.__setattr__(self, "key_limit", max(1, int(key_limit)))
        primary = profile.model.strip()
        fallbacks: list[str] = []
        for model in fallback_models:
            value = str(model).strip()
            if value and value != primary and value not in fallbacks:
                fallbacks.append(value)
        object.__setattr__(self, "fallback_models", tuple(fallbacks))
        object.__setattr__(
            self, "batch_size", max(1, min(MAX_BATCH_IMAGES, int(batch_size)))
        )

    @property
    def model_chain(self) -> tuple[str, ...]:
        """Model chính rồi các model dự phòng theo thứ tự ưu tiên."""
        primary = self.profile.model.strip()
        return (*((primary,) if primary else ()), *self.fallback_models)

    @property
    def effective_batch_size(self) -> int:
        """Số ảnh mỗi request; chỉ preset Gemini hỗ trợ gộp nhiều ảnh."""
        return self.batch_size if self.profile.request_mode == "google_gemini" else 1

    @property
    def active_api_keys(self) -> tuple[str, ...]:
        disabled = set(self.disabled_api_keys)
        return tuple(value for value in self.api_keys if value not in disabled)

    @property
    def api_key(self) -> str:
        """API key đầu tiên, dành cho luồng nhận diện một ảnh và mã cũ."""
        return self.active_api_keys[0] if self.active_api_keys else ""

    def disable_key(self, api_key: str) -> OcrRunConfig:
        disabled = tuple(dict.fromkeys((*self.disabled_api_keys, api_key.strip())))
        return OcrRunConfig(
            profile=self.profile,
            api_keys=self.api_keys,
            disabled_api_keys=disabled,
            parallelism=self.parallelism,
            key_limit=self.key_limit,
            fallback_models=self.fallback_models,
            batch_size=self.batch_size,
        )


class CredentialStore(Protocol):
    def read(self) -> str: ...

    def write(self, value: str) -> None: ...


class SessionCredentialStore:
    """Fallback không ghi secret xuống đĩa khi Credential Manager vắng mặt."""

    def __init__(self) -> None:
        self._value = ""

    def read(self) -> str:
        return self._value

    def write(self, value: str) -> None:
        self._value = value


class WindowsCredentialStore:
    """Lưu API key dưới dạng Generic Credential của Windows."""

    def __init__(self, target_name: str = "InvoiceManager/OCR/APIKey") -> None:
        self.target_name = target_name

    @staticmethod
    def _module() -> Any:
        import win32cred  # type: ignore[import-not-found]

        return win32cred

    def read(self) -> str:
        win32cred = self._module()
        try:
            credential = win32cred.CredRead(  # type: ignore[attr-defined]
                self.target_name,
                win32cred.CRED_TYPE_GENERIC,  # type: ignore[attr-defined]
            )
        except Exception:
            return ""
        blob = credential.get("CredentialBlob", b"")
        if isinstance(blob, str):
            return blob
        try:
            return bytes(blob).decode("utf-8")
        except (TypeError, UnicodeDecodeError):
            return ""

    def write(self, value: str) -> None:
        win32cred = self._module()
        if not value:
            try:
                win32cred.CredDelete(  # type: ignore[attr-defined]
                    self.target_name,
                    win32cred.CRED_TYPE_GENERIC,  # type: ignore[attr-defined]
                )
            except Exception:
                pass
            return
        win32cred.CredWrite(  # type: ignore[attr-defined]
            {
                "Type": win32cred.CRED_TYPE_GENERIC,  # type: ignore[attr-defined]
                "TargetName": self.target_name,
                "UserName": "InvoiceManager",
                "CredentialBlob": value,
                "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE,  # type: ignore[attr-defined]
            },
            0,
        )


def default_credential_store() -> CredentialStore:
    try:
        WindowsCredentialStore._module()
    except Exception:
        return SessionCredentialStore()
    return WindowsCredentialStore()


class OcrSettingsStore:
    """Lưu profile production và pool API key dạng plaintext trong JSON."""

    def __init__(
        self,
        path: Path | str,
        *,
        credential_store: CredentialStore | None = None,
    ) -> None:
        self.path = Path(path)
        self.credential_store = credential_store or default_credential_store()

    def load(self) -> OcrRunConfig | None:
        return self.load_path(self.path, credential_store=self.credential_store)

    @staticmethod
    def load_path(
        path: Path | str,
        *,
        credential_store: CredentialStore | None = None,
    ) -> OcrRunConfig | None:
        source = Path(path)
        if not source.is_file():
            return None
        try:
            decoded = json.loads(source.read_text(encoding="utf-8"))
            profile_value = decoded.get("profile") if isinstance(decoded, dict) else None
            if not isinstance(profile_value, dict):
                return None
            profile = ApiProfile.from_dict(profile_value)
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return None
        if not profile.id:
            return None
        keys_value = decoded.get("api_keys", [])
        if isinstance(keys_value, list):
            api_keys = tuple(str(value).strip() for value in keys_value if str(value).strip())
        else:
            api_keys = ()
        disabled_value = decoded.get("disabled_api_keys", [])
        if isinstance(disabled_value, list):
            disabled_api_keys = tuple(
                str(value).strip() for value in disabled_value if str(value).strip()
            )
        else:
            disabled_api_keys = ()
        # Migration file version 1: key chưa nằm trong JSON mà ở Credential
        # Manager. Sau lần Save kế tiếp cấu hình sẽ được ghi theo version hiện tại.
        if not api_keys and credential_store is not None:
            legacy_key = credential_store.read().strip()
            api_keys = (legacy_key,) if legacy_key else ()
        try:
            parallelism = int(decoded.get("parallelism", 3))
        except (TypeError, ValueError):
            parallelism = 3
        try:
            key_limit = int(decoded.get("key_limit", parallelism))
        except (TypeError, ValueError):
            key_limit = parallelism
        fallback_value = decoded.get("fallback_models", [])
        fallback_models = (
            tuple(str(value) for value in fallback_value)
            if isinstance(fallback_value, list)
            else ()
        )
        try:
            batch_size = int(decoded.get("batch_size", 1))
        except (TypeError, ValueError):
            batch_size = 1
        return OcrRunConfig(
            profile=profile,
            api_keys=api_keys,
            disabled_api_keys=disabled_api_keys,
            parallelism=parallelism,
            key_limit=key_limit,
            fallback_models=fallback_models,
            batch_size=batch_size,
        )

    def save(self, config: OcrRunConfig) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(f"{self.path.suffix}.tmp")
        temporary.write_text(
            json.dumps(
                {
                    "version": 3,
                    "profile": config.profile.to_dict(),
                    "parallelism": config.parallelism,
                    "key_limit": config.key_limit,
                    "api_keys": list(config.api_keys),
                    "disabled_api_keys": list(config.disabled_api_keys),
                    "fallback_models": list(config.fallback_models),
                    "batch_size": config.batch_size,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        temporary.replace(self.path)
        # Xóa secret kiểu cũ để chỉ còn một nguồn dữ liệu là JSON version 2.
        self.credential_store.write("")

    def export_to(self, path: Path | str, config: OcrRunConfig) -> None:
        OcrSettingsStore(path, credential_store=SessionCredentialStore()).save(config)
