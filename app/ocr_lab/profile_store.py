from __future__ import annotations

import json
from pathlib import Path

from app.ocr_lab.models import ApiProfile


class ApiProfileStore:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def list_all(self) -> list[ApiProfile]:
        if not self.path.is_file():
            return []
        try:
            decoded = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(decoded, list):
            return []
        profiles: list[ApiProfile] = []
        for item in decoded:
            if not isinstance(item, dict):
                continue
            try:
                profile = ApiProfile.from_dict(item)
            except (TypeError, ValueError):
                continue
            if profile.id:
                profiles.append(profile)
        return profiles

    def save(self, profile: ApiProfile) -> None:
        profiles = self.list_all()
        for index, current in enumerate(profiles):
            if current.id == profile.id:
                profiles[index] = profile
                break
        else:
            profiles.append(profile)
        self._write(profiles)

    def delete(self, profile_id: str) -> bool:
        profiles = self.list_all()
        remaining = [profile for profile in profiles if profile.id != profile_id]
        if len(remaining) == len(profiles):
            return False
        self._write(remaining)
        return True

    def _write(self, profiles: list[ApiProfile]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(f"{self.path.suffix}.tmp")
        temporary.write_text(
            json.dumps(
                [profile.to_dict() for profile in profiles],
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        temporary.replace(self.path)
