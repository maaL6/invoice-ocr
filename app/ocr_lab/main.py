from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from app.database.connection import Database
from app.database.product_repository import ProductRepository
from app.ocr_lab.main_window import OcrLabWindow
from app.ocr_lab.profile_store import ApiProfileStore
from app.ocr_lab.session_store import OcrSessionStore


def resolve_ocr_lab_data_dir() -> Path:
    override = os.environ.get("OCR_LAB_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if getattr(sys, "frozen", False):
        application_dir = Path(sys.executable).resolve().parent
    else:
        application_dir = Path(__file__).resolve().parent.parent.parent
    return application_dir / "app_data"


def load_stylesheet(app: QApplication) -> None:
    style_path = Path(__file__).parents[1] / "resources" / "styles" / "app.qss"
    if style_path.is_file():
        app.setStyleSheet(style_path.read_text(encoding="utf-8"))


def create_ocr_lab_window(data_dir: Path | None = None) -> OcrLabWindow:
    resolved_dir = data_dir or resolve_ocr_lab_data_dir()
    resolved_dir.mkdir(parents=True, exist_ok=True)
    database = Database(resolved_dir / "ocr_lab.sqlite3")
    database.initialize()
    return OcrLabWindow(
        ApiProfileStore(resolved_dir / "api_profiles.json"),
        product_repository=ProductRepository(database),
        session_store=OcrSessionStore(database),
    )


def main() -> int:
    app = QApplication(sys.argv)
    app.setOrganizationName("InternalTools")
    app.setApplicationName("OcrApiLab")
    app.setApplicationDisplayName("OCR API Lab — Bảng vật tư")
    load_stylesheet(app)
    try:
        window = create_ocr_lab_window()
    except Exception as error:
        QMessageBox.critical(
            None,
            "Không thể khởi động OCR API Lab",
            f"Không thể chuẩn bị ứng dụng:\n{error}",
        )
        return 1
    window.show()
    initial_images = [
        Path(argument)
        for argument in sys.argv[1:]
        if not argument.startswith("-") and Path(argument).is_file()
    ]
    if initial_images:
        window.add_images(initial_images)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
