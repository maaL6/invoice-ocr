"""Cấu hình OCR production, gồm pool API key lưu trong JSON của ứng dụng."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from app.ocr.models import ApiProfile


@dataclass(frozen=True, slots=True, init=False)
class OcrRunConfig:
    """Một profile OCR và các API key có thể chạy song song.

    ``api_key`` vẫn được nhận ở hàm khởi tạo và expose như property để giữ
    tương thích với các tích hợp cũ; mã mới nên dùng ``api_keys``.
    """

    profile: ApiProfile
    api_keys: tuple[str, ...]
    parallelism: int

    def __init__(
        self,
        profile: ApiProfile,
        api_key: str = "",
        *,
        api_keys: tuple[str, ...] | list[str] = (),
        parallelism: int = 3,
    ) -> None:
        values = list(api_keys)
        if api_key.strip() and not values:
            values.append(api_key)
        normalized = tuple(
            dict.fromkeys(value.strip() for value in values if value.strip())
        )
        object.__setattr__(self, "profile", profile)
        object.__setattr__(self, "api_keys", normalized)
        object.__setattr__(self, "parallelism", max(1, min(32, int(parallelism))))

    @property
    def api_key(self) -> str:
        """API key đầu tiên, dành cho luồng nhận diện một ảnh và mã cũ."""
        return self.api_keys[0] if self.api_keys else ""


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
        # Migration file version 1: key chưa nằm trong JSON mà ở Credential
        # Manager. Sau lần Save kế tiếp cấu hình sẽ được ghi theo version 2.
        if not api_keys and credential_store is not None:
            legacy_key = credential_store.read().strip()
            api_keys = (legacy_key,) if legacy_key else ()
        try:
            parallelism = int(decoded.get("parallelism", 3))
        except (TypeError, ValueError):
            parallelism = 3
        return OcrRunConfig(
            profile=profile,
            api_keys=api_keys,
            parallelism=parallelism,
        )

    def save(self, config: OcrRunConfig) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(f"{self.path.suffix}.tmp")
        temporary.write_text(
            json.dumps(
                {
                    "version": 2,
                    "profile": config.profile.to_dict(),
                    "parallelism": config.parallelism,
                    "api_keys": list(config.api_keys),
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
