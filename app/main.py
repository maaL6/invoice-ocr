from __future__ import annotations

import os
import logging
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from app.database.connection import Database
from app.database.repositories import InvoiceRepository
from app.logging_config import configure_logging
from app.services.image_service import ImageService
from app.ui.main_window import MainWindow


logger = logging.getLogger(__name__)


def resolve_data_dir() -> Path:
    override = os.environ.get("INVOICE_APP_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    # Keep all user data beside the application so the app can be backed up or
    # moved together with its database, settings, aliases, and images.
    if getattr(sys, "frozen", False):
        application_dir = Path(sys.executable).resolve().parent
    else:
        application_dir = Path(__file__).resolve().parent.parent
    return application_dir / "app_data"


def load_stylesheet(app: QApplication) -> None:
    source_root = Path(__file__).resolve().parent
    # Khi chạy từ source, tài nguyên nằm cạnh main.py trong app/. PyInstaller
    # đặt entry point ở _internal nhưng vẫn giữ dữ liệu ở _internal/app/.
    for root in (source_root, source_root / "app"):
        style_path = root / "resources" / "styles" / "app.qss"
        if style_path.is_file():
            app.setStyleSheet(style_path.read_text(encoding="utf-8"))
            return


def create_main_window(data_dir: Path | None = None) -> MainWindow:
    resolved_dir = data_dir or resolve_data_dir()
    resolved_dir.mkdir(parents=True, exist_ok=True)
    database = Database(resolved_dir / "invoice_manager.sqlite3")
    database.initialize()
    repository = InvoiceRepository(database)
    image_service = ImageService(resolved_dir, repository)
    return MainWindow(repository, image_service, data_dir=resolved_dir)


def main() -> int:
    logging_error: Exception | None = None
    try:
        configure_logging()
    except Exception as error:
        logging_error = error
    app = QApplication(sys.argv)
    app.setOrganizationName("InternalTools")
    # Giữ application name nội bộ để không làm mất dữ liệu/alias đã lưu khi
    # đổi tên hiển thị của sản phẩm.
    app.setApplicationName("InvoiceManager")
    app.setApplicationDisplayName("Phần Mềm Xuất Kho")
    load_stylesheet(app)
    if logging_error is not None:
        QMessageBox.warning(
            None,
            "Không thể tạo file log",
            "Phần mềm không thể tạo thư mục 'logs' cạnh file chạy:\n"
            f"{logging_error}",
        )
    try:
        window = create_main_window()
    except Exception as error:
        logger.exception("application.startup_failed exception_type=%s", type(error).__name__)
        QMessageBox.critical(None, "Không thể khởi động", f"Không thể chuẩn bị dữ liệu ứng dụng:\n{error}")
        return 1
    logger.info("application.started entrypoint=invoice-manager")
    window.show()
    exit_code = app.exec()
    logger.info("application.stopped entrypoint=invoice-manager exit_code=%d", exit_code)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
