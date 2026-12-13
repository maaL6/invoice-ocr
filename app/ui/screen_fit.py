"""Giữ cửa sổ và hộp thoại nằm gọn trong vùng làm việc của màn hình.

Kích thước cố định như 1180×720 vượt chiều cao của laptop 1366×768 (trừ thanh
taskbar) hoặc màn hình bật scale 125–150%, khiến các nút ở đáy hộp thoại bị đẩy
ra ngoài màn hình và không bấm được.
"""

from __future__ import annotations

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget

# Chừa một chút lề cho thanh tiêu đề và viền cửa sổ, vốn không nằm trong
# availableGeometry nhưng vẫn chiếm chỗ.
SCREEN_MARGIN = 0.92


def fit_to_screen(widget: QWidget, width: int, height: int) -> None:
    """Đặt kích thước mong muốn nhưng không vượt quá vùng làm việc của màn hình."""
    screen = widget.screen() or QGuiApplication.primaryScreen()
    if screen is None:
        widget.resize(width, height)
        return
    available = screen.availableGeometry()
    widget.resize(
        min(width, int(available.width() * SCREEN_MARGIN)),
        min(height, int(available.height() * SCREEN_MARGIN)),
    )
