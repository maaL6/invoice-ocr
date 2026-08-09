from __future__ import annotations

from datetime import datetime
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys


LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUP_COUNT = 5
_HANDLER_MARKER = "_invoice_manager_file_handler"


def application_dir() -> Path:
    """Return the portable application directory for source and frozen builds."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resolve_log_dir() -> Path:
    override = os.environ.get("INVOICE_APP_LOG_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return application_dir() / "logs"


def configure_logging(
    log_dir: Path | str | None = None,
    *,
    force: bool = False,
) -> Path:
    """Configure a size-rotated daily log file beside the portable app."""
    resolved_dir = (
        Path(log_dir).expanduser().resolve() if log_dir is not None else resolve_log_dir()
    )
    resolved_dir.mkdir(parents=True, exist_ok=True)
    log_path = resolved_dir / f"app-{datetime.now():%Y-%m-%d}.log"

    root_logger = logging.getLogger()
    existing_handlers = [
        handler
        for handler in root_logger.handlers
        if getattr(handler, _HANDLER_MARKER, False)
    ]
    if force:
        for handler in existing_handlers:
            root_logger.removeHandler(handler)
            handler.close()
        existing_handlers = []
    for handler in existing_handlers:
        if Path(getattr(handler, "baseFilename", "")).resolve() == log_path:
            return log_path

    handler = RotatingFileHandler(
        log_path,
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    setattr(handler, _HANDLER_MARKER, True)
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s | %(levelname)s | %(name)s | %(threadName)s | %(message)s"
        )
    )
    root_logger.addHandler(handler)
    root_logger.setLevel(logging.INFO)
    logging.getLogger(__name__).info(
        "logging.ready path=%s max_bytes=%d backups=%d frozen=%s",
        sanitize_path_for_log(log_path),
        LOG_MAX_BYTES,
        LOG_BACKUP_COUNT,
        bool(getattr(sys, "frozen", False)),
    )
    return log_path


def shutdown_logging() -> None:
    """Close only handlers installed by this module (primarily useful for tests)."""
    root_logger = logging.getLogger()
    for handler in list(root_logger.handlers):
        if not getattr(handler, _HANDLER_MARKER, False):
            continue
        root_logger.removeHandler(handler)
        handler.close()


def sanitize_path_for_log(path_value: Path | str) -> str:
    """Hide the current user's home prefix while keeping the path useful."""
    path = Path(path_value).expanduser().resolve()
    try:
        relative = path.relative_to(Path.home().resolve())
    except ValueError:
        return str(path)
    return str(Path("~") / relative)
