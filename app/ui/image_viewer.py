from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
    QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGraphicsEllipseItem,
    QGraphicsPixmapItem,
    QGraphicsPolygonItem,
    QGraphicsScene,
    QGraphicsTextItem,
    QGraphicsView,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.services.image_processing import ImageEditRecipe, PRESET_LABELS


OCR_STATUS_LABELS = {
    "pending": "Chưa nhận dạng",
    "processing": "Đang nhận dạng",
    "review": "Cần kiểm tra",
    "confirmed": "Đã xác nhận",
    "error": "Lỗi OCR",
}


class CropHandle(QGraphicsEllipseItem):
    def __init__(self, moved: object) -> None:
        super().__init__(-7, -7, 14, 14)
        self._moved = moved
        self.setBrush(QBrush(QColor("#ffffff")))
        self.setPen(QPen(QColor("#ff8a00"), 2))
        self.setZValue(11)
        self.setFlag(QGraphicsEllipseItem.GraphicsItemFlag.ItemIsMovable, True)
        self.setFlag(QGraphicsEllipseItem.GraphicsItemFlag.ItemSendsGeometryChanges, True)
        self.setFlag(QGraphicsEllipseItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self.setCursor(Qt.CursorShape.SizeAllCursor)

    def itemChange(self, change: QGraphicsEllipseItem.GraphicsItemChange, value: object) -> object:
        if change == QGraphicsEllipseItem.GraphicsItemChange.ItemPositionChange:
            scene = self.scene()
            if scene is not None and isinstance(value, QPointF):
                bounds = scene.sceneRect()
                return QPointF(
                    min(bounds.right(), max(bounds.left(), value.x())),
                    min(bounds.bottom(), max(bounds.top(), value.y())),
                )
        result = super().itemChange(change, value)
        if change == QGraphicsEllipseItem.GraphicsItemChange.ItemPositionHasChanged:
            self._moved()  # type: ignore[operator]
        return result


class CropOverlay:
    def __init__(self, scene: QGraphicsScene) -> None:
        self.scene = scene
        self.polygon = QGraphicsPolygonItem()
        pen = QPen(QColor("#ff8a00"), 2)
        pen.setCosmetic(True)
        self.polygon.setPen(pen)
        self.polygon.setBrush(QBrush(QColor(255, 138, 0, 28)))
        self.polygon.setZValue(10)
        self.scene.addItem(self.polygon)
        self.handles = [CropHandle(self.update_polygon) for _ in range(4)]
        for handle in self.handles:
            self.scene.addItem(handle)
        self.set_visible(False)

    def set_points(
        self,
        points: tuple[tuple[float, float], ...],
        bounds: object,
    ) -> None:
        if len(points) != 4:
            points = ((0.03, 0.03), (0.97, 0.03), (0.97, 0.97), (0.03, 0.97))
        for handle, (x, y) in zip(self.handles, points, strict=True):
            handle.setPos(
                bounds.left() + x * bounds.width(),  # type: ignore[attr-defined]
                bounds.top() + y * bounds.height(),  # type: ignore[attr-defined]
            )
        self.update_polygon()

    def normalized_points(self, bounds: object) -> tuple[tuple[float, float], ...]:
        if bounds.width() <= 0 or bounds.height() <= 0:  # type: ignore[attr-defined]
            return ()
        return tuple(
            (
                (handle.pos().x() - bounds.left()) / bounds.width(),  # type: ignore[attr-defined]
                (handle.pos().y() - bounds.top()) / bounds.height(),  # type: ignore[attr-defined]
            )
            for handle in self.handles
        )

    def update_polygon(self) -> None:
        if not self.handles:
            return
        self.polygon.setPolygon(QPolygonF([handle.pos() for handle in self.handles]))

    def set_visible(self, visible: bool) -> None:
        self.polygon.setVisible(visible)
        for handle in self.handles:
            handle.setVisible(visible)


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
        self._crop_overlay = CropOverlay(self._scene)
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
        crop_visible = self._crop_overlay.polygon.isVisible()
        crop_points = self.crop_points() if crop_visible and self.has_image() else ()
        self._pixmap_item.setPixmap(pixmap)
        self._pixmap_item.setTransformOriginPoint(self._pixmap_item.boundingRect().center())
        self._pixmap_item.setRotation(0)
        self._rotation = 0
        self._message_item.setVisible(False)
        self._scene.setSceneRect(self._pixmap_item.sceneBoundingRect())
        if crop_visible:
            self.enable_crop(crop_points)
        self.fit_image()

    def clear_image(self, message: str = "Chưa có ảnh") -> None:
        self.disable_crop()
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

    def enable_crop(self, points: tuple[tuple[float, float], ...] = ()) -> None:
        if not self.has_image():
            return
        self._crop_overlay.set_points(points, self._pixmap_item.sceneBoundingRect())
        self._crop_overlay.set_visible(True)

    def disable_crop(self) -> None:
        self._crop_overlay.set_visible(False)

    def crop_points(self) -> tuple[tuple[float, float], ...]:
        if not self._crop_overlay.polygon.isVisible() or not self.has_image():
            return ()
        return self._crop_overlay.normalized_points(self._pixmap_item.sceneBoundingRect())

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
    ocr_all_requested = Signal()
    edit_requested = Signal()
    rotation_requested = Signal(int)
    crop_toggled = Signal(bool)
    detect_requested = Signal()
    preset_changed = Signal(str)
    compare_toggled = Signal(bool)
    save_edit_requested = Signal()
    cancel_edit_requested = Signal()
    reset_edit_requested = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        title: str = "Ảnh chứng từ",
        empty_caption: str = "Chọn ảnh ở danh sách bên trái để xem",
        show_ocr_controls: bool = True,
        show_edit_controls: bool = True,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("imagePanel")
        self._pixmap = QPixmap()
        self._display_name = ""
        self._empty_caption = empty_caption
        self._show_edit_controls = show_edit_controls
        # Khóa riêng cho nút OCR: giữ nút tắt khi một ảnh đang nhận dạng,
        # kể cả khi người dùng đổi ảnh làm _set_tools_enabled chạy lại.
        self._ocr_locked = False
        # Ảnh đang được gửi OCR không được bắt đầu chỉnh/reset cùng lúc; khóa
        # này chỉ áp cho ảnh đích, ảnh khác vẫn có thể xem bình thường.
        self._image_edit_locked = False

        self.title = QLabel(title)
        self.title.setObjectName("panelTitle")
        self.caption = QLabel(empty_caption)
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

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.addWidget(self.title)
        if not self._show_edit_controls:
            title_row.addStretch(1)
            title_row.addWidget(self.rotate_left_button)
            title_row.addWidget(self.rotate_right_button)

        view_tools = QHBoxLayout()
        view_tools.setContentsMargins(0, 0, 0, 0)
        if self._show_edit_controls:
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

        self.edit_button = QPushButton("Chỉnh ảnh")
        self.edit_button.setObjectName("subtleButton")
        self.edit_button.clicked.connect(self.edit_requested.emit)
        self.crop_button = QPushButton("Chỉnh bốn góc")
        self.crop_button.setCheckable(True)
        self.crop_button.toggled.connect(self.crop_toggled.emit)
        self.detect_button = QPushButton("Tự phát hiện")
        self.detect_button.setObjectName("subtleButton")
        self.detect_button.clicked.connect(self.detect_requested.emit)
        self.preset_combo = QComboBox()
        for value, label in PRESET_LABELS.items():
            self.preset_combo.addItem(label, value)
        self.preset_combo.currentIndexChanged.connect(
            lambda: self.preset_changed.emit(str(self.preset_combo.currentData()))
        )
        self.compare_button = QPushButton("So sánh ảnh gốc")
        self.compare_button.setCheckable(True)
        self.compare_button.toggled.connect(self.compare_toggled.emit)
        self.save_edit_button = QPushButton("Lưu thay đổi")
        self.save_edit_button.clicked.connect(self.save_edit_requested.emit)
        self.cancel_edit_button = QPushButton("Hủy")
        self.cancel_edit_button.setObjectName("subtleButton")
        self.cancel_edit_button.clicked.connect(self.cancel_edit_requested.emit)
        self.reset_edit_button = QPushButton("Về ảnh gốc")
        self.reset_edit_button.setObjectName("subtleButton")
        self.reset_edit_button.clicked.connect(self.reset_edit_requested.emit)

        self.edit_tools = QWidget()
        edit_layout = QGridLayout(self.edit_tools)
        edit_layout.setContentsMargins(0, 0, 0, 0)
        edit_layout.setHorizontalSpacing(8)
        edit_layout.setVerticalSpacing(6)
        edit_layout.addWidget(self.crop_button, 0, 0)
        edit_layout.addWidget(self.detect_button, 0, 1)
        edit_layout.addWidget(self.compare_button, 0, 2)
        edit_layout.addWidget(QLabel("Chế độ xử lý:"), 1, 0)
        edit_layout.addWidget(self.preset_combo, 1, 1, 1, 2)
        edit_layout.addWidget(self.reset_edit_button, 2, 0)
        edit_layout.addWidget(self.cancel_edit_button, 2, 1)
        edit_layout.addWidget(self.save_edit_button, 2, 2)
        edit_layout.setColumnStretch(2, 1)

        self.ocr_status = QLabel(OCR_STATUS_LABELS["pending"])
        self.ocr_status.setObjectName("ocrStatus")
        self.image_position = QLabel()
        self.image_position.setObjectName("mutedText")
        self.ocr_button = QPushButton("Ảnh này")
        self.ocr_button.setObjectName("ocrButton")
        self.ocr_button.setToolTip("Nhận dạng bảng dữ liệu từ ảnh bằng API OCR")
        self.ocr_button.clicked.connect(self.ocr_requested.emit)
        self.ocr_all_button = QPushButton("Tất cả")
        self.ocr_all_button.setObjectName("ocrButton")
        self.ocr_all_button.setToolTip(
            "Nhận dạng song song tất cả ảnh chưa có kết quả hợp lệ trong hồ sơ"
        )
        self.ocr_all_button.clicked.connect(self.ocr_all_requested.emit)

        self.status_title_label = QLabel("Trạng thái:")
        self.ocr_tools = QWidget()
        ocr_tools = QHBoxLayout(self.ocr_tools)
        ocr_tools.setContentsMargins(0, 0, 0, 0)
        ocr_tools.addWidget(self.status_title_label)
        ocr_tools.addWidget(self.ocr_status)
        ocr_tools.addWidget(self.image_position)
        ocr_tools.addStretch(1)
        ocr_tools.addWidget(self.ocr_button)
        ocr_tools.addWidget(self.ocr_all_button)
        self.ocr_tools.setVisible(show_ocr_controls)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 16, 14, 14)
        layout.addLayout(title_row)
        if self._show_edit_controls:
            layout.addWidget(self.caption)
            layout.addLayout(view_tools)
        layout.addWidget(self.edit_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.edit_tools)
        layout.addWidget(self.ocr_tools)
        layout.addSpacing(4)
        layout.addWidget(self.view, 1)
        self._set_tools_enabled(False)
        self.set_edit_mode(False)
        if not self._show_edit_controls:
            self.edit_button.hide()
            self.edit_tools.hide()

        self.rotate_left_button.clicked.disconnect()
        self.rotate_right_button.clicked.disconnect()
        self.rotate_left_button.clicked.connect(lambda: self.rotation_requested.emit(-90))
        self.rotate_right_button.clicked.connect(lambda: self.rotation_requested.emit(90))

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

    def set_image_data(
        self,
        data: bytes,
        display_name: str,
        *,
        ocr_status: str = "pending",
        ocr_confidence: float | None = None,
    ) -> bool:
        pixmap = QPixmap()
        pixmap.loadFromData(data)
        self._display_name = display_name
        self.caption.setText(display_name)
        if pixmap.isNull():
            self.view.clear_image("Không thể đọc ảnh")
            self._set_tools_enabled(False)
            return False
        self._pixmap = pixmap
        self.view.set_pixmap(pixmap)
        self.set_ocr_status(ocr_status, ocr_confidence)
        self._set_tools_enabled(True)
        return True

    def set_preview_pixmap(self, pixmap: QPixmap) -> None:
        if pixmap.isNull():
            return
        self._pixmap = pixmap
        self.view.set_pixmap(pixmap)

    def set_edit_mode(self, editing: bool, recipe: ImageEditRecipe | None = None) -> None:
        self.edit_tools.setVisible(editing and self._show_edit_controls)
        self.edit_button.setVisible(not editing and self._show_edit_controls)
        self.crop_button.blockSignals(True)
        self.crop_button.setChecked(False)
        self.crop_button.blockSignals(False)
        self.compare_button.blockSignals(True)
        self.compare_button.setChecked(False)
        self.compare_button.blockSignals(False)
        self.view.disable_crop()
        if recipe is not None:
            index = self.preset_combo.findData(recipe.preset)
            self.preset_combo.blockSignals(True)
            self.preset_combo.setCurrentIndex(max(0, index))
            self.preset_combo.blockSignals(False)

    def set_edit_busy(self, busy: bool) -> None:
        for widget in (
            self.crop_button,
            self.detect_button,
            self.preset_combo,
            self.compare_button,
            self.reset_edit_button,
            self.cancel_edit_button,
            self.save_edit_button,
        ):
            widget.setEnabled(not busy)
        edit_enabled = (
            not busy and not self._image_edit_locked and not self._pixmap.isNull()
        )
        self.rotate_left_button.setEnabled(edit_enabled)
        self.rotate_right_button.setEnabled(edit_enabled)

    def set_crop_points(self, points: tuple[tuple[float, float], ...]) -> None:
        self.crop_button.blockSignals(True)
        self.crop_button.setChecked(True)
        self.crop_button.blockSignals(False)
        self.view.enable_crop(points)

    def current_crop_points(self) -> tuple[tuple[float, float], ...]:
        return self.view.crop_points()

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

    def set_image_position(self, current: int = 0, total: int = 0) -> None:
        self.image_position.setText(
            f"Ảnh {current}/{total}" if current > 0 and total > 0 else ""
        )

    def clear(self) -> None:
        self.set_edit_mode(False)
        self._pixmap = QPixmap()
        self._display_name = ""
        self.view.clear_image("Chưa có ảnh")
        self.caption.setText(self._empty_caption)
        self.set_ocr_status("pending")
        self.set_image_position()
        self._set_tools_enabled(False)

    def minimumSizeHint(self) -> QSize:
        return QSize(300, 360)

    def set_ocr_locked(self, locked: bool) -> None:
        """Khóa/mở nút Nhận diện trong lúc một ảnh đang chạy OCR.

        Trạng thái khóa được _set_tools_enabled tôn trọng, nên đổi ảnh
        (set_image/set_image_data) không bật lại nút khi OCR còn chạy.
        """
        self._ocr_locked = locked
        self.ocr_button.setEnabled(not locked and not self._pixmap.isNull())
        self.ocr_all_button.setEnabled(not locked and not self._pixmap.isNull())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if hasattr(self, "status_title_label"):
            self.status_title_label.setVisible(event.size().width() >= 360)

    def set_ocr_all_progress(self, done: int | None = None, total: int = 0) -> None:
        if done is None:
            self.ocr_all_button.setText("Tất cả")
        else:
            self.ocr_all_button.setText(f"Đang nhận diện {done}/{total}")

    def set_image_edit_locked(self, locked: bool) -> None:
        """Khóa thao tác làm đổi pixels của ảnh đang được gửi OCR."""
        self._image_edit_locked = locked
        enabled = not locked and not self._pixmap.isNull()
        self.rotate_left_button.setEnabled(enabled)
        self.rotate_right_button.setEnabled(enabled)
        self.edit_button.setEnabled(enabled)

    def _set_tools_enabled(self, enabled: bool) -> None:
        for widget in (
            self.zoom_out_button,
            self.zoom_in_button,
            self.fit_button,
            self.actual_size_button,
        ):
            widget.setEnabled(enabled)
        edit_enabled = enabled and not self._image_edit_locked
        self.rotate_left_button.setEnabled(edit_enabled)
        self.rotate_right_button.setEnabled(edit_enabled)
        self.edit_button.setEnabled(edit_enabled)
        self.ocr_button.setEnabled(enabled and not self._ocr_locked)
        self.ocr_all_button.setEnabled(enabled and not self._ocr_locked)

    def _update_zoom_label(self, percent: int) -> None:
        self.zoom_label.setText(f"{percent}%")
