from __future__ import annotations

import json
from pathlib import Path

LAYOUT_AUTO = "auto"
LAYOUT_COMPACT = "compact"
LAYOUT_FULL = "full"
LAYOUT_MODES: tuple[tuple[str, str], ...] = (
    (LAYOUT_AUTO, "Tự động theo cỡ cửa sổ"),
    (LAYOUT_COMPACT, "Luôn gọn (màn hình nhỏ)"),
    (LAYOUT_FULL, "Luôn đầy đủ"),
)


def normalize_layout_mode(value: object) -> str:
    valid = {mode for mode, _label in LAYOUT_MODES}
    return value if isinstance(value, str) and value in valid else LAYOUT_AUTO


class UiSettingsStore:
    """Cài đặt giao diện (không chứa key/API) lưu riêng khỏi cấu hình OCR."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load_layout_mode(self) -> str:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return LAYOUT_AUTO
        if not isinstance(data, dict):
            return LAYOUT_AUTO
        return normalize_layout_mode(data.get("layout_mode"))

    def save_layout_mode(self, mode: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"layout_mode": normalize_layout_mode(mode)}
        self.path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
