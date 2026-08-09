from __future__ import annotations

import os
import logging
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from app.database.connection import Database
from app.database.product_repository import ProductRepository
from app.logging_config import configure_logging
from app.ocr_lab.main_window import OcrLabWindow
from app.ocr_lab.profile_store import ApiProfileStore
from app.ocr_lab.session_store import OcrSessionStore


logger = logging.getLogger(__name__)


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
        product_repository=ProductRepository(database, allow_unscoped=True),
        session_store=OcrSessionStore(database),
    )


def main() -> int:
    logging_error: Exception | None = None
    try:
        configure_logging()
    except Exception as error:
        logging_error = error
    app = QApplication(sys.argv)
    app.setOrganizationName("InternalTools")
    app.setApplicationName("OcrApiLab")
    app.setApplicationDisplayName("OCR API Lab — Bảng vật tư")
    load_stylesheet(app)
    if logging_error is not None:
        QMessageBox.warning(
            None,
            "Không thể tạo file log",
            "Phần mềm không thể tạo thư mục 'logs' cạnh file chạy:\n"
            f"{logging_error}",
        )
    try:
        window = create_ocr_lab_window()
    except Exception as error:
        logger.exception("application.startup_failed exception_type=%s", type(error).__name__)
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
    logger.info("application.started entrypoint=ocr-api-lab")
    exit_code = app.exec()
    logger.info("application.stopped entrypoint=ocr-api-lab exit_code=%d", exit_code)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
