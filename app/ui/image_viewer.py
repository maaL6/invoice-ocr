from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap, QResizeEvent, QWheelEvent
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsTextItem,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)


OCR_STATUS_LABELS = {
    "pending": "Chưa nhận dạng",
    "processing": "Đang nhận dạng",
    "review": "Cần kiểm tra",
    "confirmed": "Đã xác nhận",
    "error": "Lỗi OCR",
}


class ImageGraphicsView(QGraphicsView):
    zoom_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("imageCanvas")
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self._pixmap_item = QGraphicsPixmapItem()
        self._pixmap_item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self._scene.addItem(self._pixmap_item)
        self._message_item = QGraphicsTextItem("Chưa có ảnh")
        self._message_item.setDefaultTextColor(QColor("#b9c4cd"))
        self._scene.addItem(self._message_item)
        self._fit_mode = True
        self._rotation = 0

        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._show_message("Chưa có ảnh")

    def has_image(self) -> bool:
        return not self._pixmap_item.pixmap().isNull()

    def set_pixmap(self, pixmap: QPixmap) -> None:
        self._pixmap_item.setPixmap(pixmap)
        self._pixmap_item.setTransformOriginPoint(self._pixmap_item.boundingRect().center())
        self._pixmap_item.setRotation(0)
        self._rotation = 0
        self._message_item.setVisible(False)
        self._scene.setSceneRect(self._pixmap_item.sceneBoundingRect())
        self.fit_image()

    def clear_image(self, message: str = "Chưa có ảnh") -> None:
        self._pixmap_item.setPixmap(QPixmap())
        self._rotation = 0
        self._show_message(message)

    def fit_image(self) -> None:
        if not self.has_image():
            return
        self.resetTransform()
        self._scene.setSceneRect(self._pixmap_item.sceneBoundingRect())
        self.fitInView(self._pixmap_item.sceneBoundingRect(), Qt.AspectRatioMode.KeepAspectRatio)
        self._fit_mode = True
        self.zoom_changed.emit(self.zoom_percent())

    def actual_size(self) -> None:
        if not self.has_image():
            return
        self.resetTransform()
        self.centerOn(self._pixmap_item)
        self._fit_mode = False
        self.zoom_changed.emit(100)

    def zoom_by(self, factor: float) -> None:
        if not self.has_image():
            return
        current_scale = self.transform().m11()
        target_scale = max(0.1, min(8.0, current_scale * factor))
        if current_scale == 0:
            return
        self.scale(target_scale / current_scale, target_scale / current_scale)
        self._fit_mode = False
        self.zoom_changed.emit(self.zoom_percent())

    def rotate_image(self, degrees: int) -> None:
        if not self.has_image():
            return
        was_fit = self._fit_mode
        self._rotation = (self._rotation + degrees) % 360
        self._pixmap_item.setRotation(self._rotation)
        self._scene.setSceneRect(self._pixmap_item.sceneBoundingRect())
        if was_fit:
            self.fit_image()
        else:
            self.centerOn(self._pixmap_item)

    def zoom_percent(self) -> int:
        return max(1, round(self.transform().m11() * 100))

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self.has_image():
            super().wheelEvent(event)
            return
        self.zoom_by(1.15 if event.angleDelta().y() > 0 else 1 / 1.15)
        event.accept()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self._fit_mode and self.has_image():
            self.fit_image()

    def _show_message(self, message: str) -> None:
        self.resetTransform()
        self._message_item.setPlainText(message)
        bounds = self._message_item.boundingRect()
        self._message_item.setPos(-bounds.width() / 2, -bounds.height() / 2)
        self._message_item.setVisible(True)
        self._scene.setSceneRect(-150, -150, 300, 300)
        self.centerOn(0, 0)
        self._fit_mode = True
        self.zoom_changed.emit(100)


class ImageViewer(QFrame):
    ocr_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("imagePanel")
        self._pixmap = QPixmap()
        self._display_name = ""

        self.title = QLabel("Ảnh chứng từ")
        self.title.setObjectName("panelTitle")
        self.caption = QLabel("Chọn ảnh ở danh sách bên trái để xem")
        self.caption.setObjectName("mutedText")

        self.view = ImageGraphicsView()
        self.view.zoom_changed.connect(self._update_zoom_label)

        self.zoom_out_button = self._tool_button("−", "Thu nhỏ", lambda: self.view.zoom_by(1 / 1.2))
        self.zoom_in_button = self._tool_button("+", "Phóng to", lambda: self.view.zoom_by(1.2))
        self.fit_button = self._tool_button("Fit", "Vừa ảnh vào khung", self.view.fit_image)
        self.actual_size_button = self._tool_button("1:1", "Hiển thị kích thước thật 100%", self.view.actual_size)
        self.rotate_left_button = self._tool_button("↶", "Xoay trái 90°", lambda: self.view.rotate_image(-90))
        self.rotate_right_button = self._tool_button("↷", "Xoay phải 90°", lambda: self.view.rotate_image(90))
        self.zoom_label = QLabel("100%")
        self.zoom_label.setObjectName("zoomLabel")

        view_tools = QHBoxLayout()
        view_tools.setContentsMargins(0, 0, 0, 0)
        for button in (
            self.zoom_out_button,
            self.zoom_in_button,
            self.fit_button,
            self.actual_size_button,
            self.rotate_left_button,
            self.rotate_right_button,
        ):
            view_tools.addWidget(button)
        view_tools.addStretch(1)
        view_tools.addWidget(self.zoom_label)

        self.ocr_status = QLabel(OCR_STATUS_LABELS["pending"])
        self.ocr_status.setObjectName("ocrStatus")
        self.ocr_button = QPushButton("Nhận dạng OCR")
        self.ocr_button.setObjectName("ocrButton")
        self.ocr_button.setToolTip("Điểm nối giao diện cho mô-đun OCR sẽ tích hợp sau")
        self.ocr_button.clicked.connect(self.ocr_requested.emit)

        ocr_tools = QHBoxLayout()
        ocr_tools.setContentsMargins(0, 0, 0, 0)
        ocr_tools.addWidget(QLabel("Trạng thái:"))
        ocr_tools.addWidget(self.ocr_status)
        ocr_tools.addStretch(1)
        ocr_tools.addWidget(self.ocr_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 16, 14, 14)
        layout.addWidget(self.title)
        layout.addWidget(self.caption)
        layout.addLayout(view_tools)
        layout.addLayout(ocr_tools)
        layout.addSpacing(4)
        layout.addWidget(self.view, 1)
        self._set_tools_enabled(False)

    @staticmethod
    def _tool_button(text: str, tooltip: str, callback: object) -> QToolButton:
        button = QToolButton()
        button.setText(text)
        button.setToolTip(tooltip)
        button.clicked.connect(callback)  # type: ignore[arg-type]
        return button

    def set_image(
        self,
        path: Path | str | None,
        display_name: str = "",
        *,
        ocr_status: str = "pending",
        ocr_confidence: float | None = None,
    ) -> bool:
        if not path:
            self.clear()
            return False
        pixmap = QPixmap(str(path))
        self._display_name = display_name or Path(path).name
        self.caption.setText(self._display_name)
        if pixmap.isNull():
            self._pixmap = QPixmap()
            self.view.clear_image("Không thể đọc ảnh")
            self.set_ocr_status("error")
            self._set_tools_enabled(False)
            return False
        self._pixmap = pixmap
        self.view.set_pixmap(pixmap)
        self.set_ocr_status(ocr_status, ocr_confidence)
        self._set_tools_enabled(True)
        return True

    def set_ocr_status(
        self, status: str, confidence: float | None = None
    ) -> None:
        label = OCR_STATUS_LABELS.get(status, status)
        if confidence is not None:
            label = f"{label} • {confidence:.0%}"
        self.ocr_status.setText(label)
        self.ocr_status.setProperty("state", status)
        self.ocr_status.style().unpolish(self.ocr_status)
        self.ocr_status.style().polish(self.ocr_status)

    def clear(self) -> None:
        self._pixmap = QPixmap()
        self._display_name = ""
        self.view.clear_image("Chưa có ảnh")
        self.caption.setText("Chọn ảnh ở danh sách bên trái để xem")
        self.set_ocr_status("pending")
        self._set_tools_enabled(False)

    def minimumSizeHint(self) -> QSize:
        return QSize(300, 360)

    def _set_tools_enabled(self, enabled: bool) -> None:
        for widget in (
            self.zoom_out_button,
            self.zoom_in_button,
            self.fit_button,
            self.actual_size_button,
            self.rotate_left_button,
            self.rotate_right_button,
            self.ocr_button,
        ):
            widget.setEnabled(enabled)

    def _update_zoom_label(self, percent: int) -> None:
        self.zoom_label.setText(f"{percent}%")
