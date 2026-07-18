from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap, QResizeEvent
from PySide6.QtWidgets import QFrame, QLabel, QScrollArea, QVBoxLayout, QWidget


class ImageViewer(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("imagePanel")
        self._pixmap = QPixmap()

        self.title = QLabel("Ảnh chứng từ")
        self.title.setObjectName("panelTitle")
        self.caption = QLabel("Chọn ảnh ở danh sách bên trái để xem")
        self.caption.setObjectName("mutedText")

        self.image_label = QLabel("Chưa có ảnh")
        self.image_label.setObjectName("imageCanvas")
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setMinimumSize(320, 320)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.scroll.setWidget(self.image_label)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 16, 14, 14)
        layout.addWidget(self.title)
        layout.addWidget(self.caption)
        layout.addSpacing(8)
        layout.addWidget(self.scroll, 1)

    def set_image(self, path: Path | str | None, display_name: str = "") -> bool:
        if not path:
            self.clear()
            return False
        pixmap = QPixmap(str(path))
        if pixmap.isNull():
            self._pixmap = QPixmap()
            self.image_label.setPixmap(QPixmap())
            self.image_label.setText("Không thể đọc ảnh")
            self.caption.setText(display_name or Path(path).name)
            return False
        self._pixmap = pixmap
        self.image_label.setText("")
        self.caption.setText(display_name or Path(path).name)
        self._render()
        return True

    def clear(self) -> None:
        self._pixmap = QPixmap()
        self.image_label.setPixmap(QPixmap())
        self.image_label.setText("Chưa có ảnh")
        self.caption.setText("Chọn ảnh ở danh sách bên trái để xem")

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._render()

    def _render(self) -> None:
        if self._pixmap.isNull():
            return
        viewport = self.scroll.viewport().size()
        target = viewport.boundedTo(self._pixmap.size())
        scaled = self._pixmap.scaled(
            target,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.image_label.setPixmap(scaled)
