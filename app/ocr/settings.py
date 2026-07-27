"""Cấu hình OCR production và nơi lưu API key tách khỏi OCR Lab."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from app.ocr.models import ApiProfile


@dataclass(frozen=True, slots=True)
class OcrRunConfig:
    """Một cấu hình OCR đang hoạt động trong ứng dụng chính."""

    profile: ApiProfile
    api_key: str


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
                "CredentialBlob": value.encode("utf-8"),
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
    """Lưu một profile production; API key luôn đi qua credential store."""

    def __init__(
        self,
        path: Path | str,
        *,
        credential_store: CredentialStore | None = None,
    ) -> None:
        self.path = Path(path)
        self.credential_store = credential_store or default_credential_store()

    def load(self) -> OcrRunConfig | None:
        if not self.path.is_file():
            return None
        try:
            decoded = json.loads(self.path.read_text(encoding="utf-8"))
            profile_value = decoded.get("profile") if isinstance(decoded, dict) else None
            if not isinstance(profile_value, dict):
                return None
            profile = ApiProfile.from_dict(profile_value)
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return None
        if not profile.id:
            return None
        return OcrRunConfig(profile=profile, api_key=self.credential_store.read())

    def save(self, config: OcrRunConfig) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(f"{self.path.suffix}.tmp")
        temporary.write_text(
            json.dumps(
                {"version": 1, "profile": config.profile.to_dict()},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        temporary.replace(self.path)
        self.credential_store.write(config.api_key)
