from __future__ import annotations

from dataclasses import replace
from typing import Protocol

from PySide6.QtWidgets import QMessageBox

from app.services.image_processing import ImageEditRecipe


class EditableImage(Protocol):
    """Ảnh đang thao tác chỉ cần định danh ổn định để đối chiếu kết quả nền."""

    id: str


class ImageEditControllerMixin:
    """Máy trạng thái chỉnh ảnh dùng chung cho MainWindow và OcrLabWindow.

    Lớp sử dụng phải có sẵn ``image_viewer`` (ImageViewer), các thuộc tính
    ``_selected_image``, ``_editing_image``, ``_edit_recipe``,
    ``_preview_generation`` và ``_start_background`` (BackgroundDispatchMixin),
    đồng thời cài đặt các hook bên dưới cho phần hành vi khác nhau: nguồn công
    thức chỉnh, cách sinh/hiển thị xem trước, cách tìm vùng giấy và khóa UI.
    Hành vi lưu/hủy/khôi phục vẫn nằm riêng ở từng cửa sổ.
    """

    # Thông điệp bước tìm vùng giấy; OcrLabWindow ghi đè cho ngữ cảnh riêng.
    _DETECT_BUSY_MESSAGE = "Đang tìm vùng giấy…"
    _DETECT_DONE_MESSAGE = "Đã gợi ý bốn góc; hãy kéo lại nếu cần"
    _DETECT_DONE_TIMEOUT = 4000
    _DETECT_FAIL_TITLE = "Không thể phát hiện vùng giấy"

    # ----- Hook: phần khác nhau giữa hai cửa sổ -----

    def _load_edit_recipe(self, image: EditableImage) -> ImageEditRecipe:
        """Trả về công thức hiện có của ảnh khi bắt đầu chỉnh."""
        raise NotImplementedError

    def _set_image_edit_locked(self, locked: bool) -> None:
        """Khóa/mở các điều khiển xung quanh trong lúc chỉnh ảnh."""
        raise NotImplementedError

    def _preview_image(self) -> EditableImage | None:
        """Ảnh mà kết quả xem trước phải khớp khi callback nền trả về."""
        raise NotImplementedError

    def _preview_bytes_work(
        self, image: EditableImage, recipe: ImageEditRecipe
    ) -> bytes:
        """Sinh bytes xem trước; chạy ngoài luồng giao diện."""
        raise NotImplementedError

    def _show_preview_bytes(self, image: EditableImage, data: bytes) -> None:
        """Hiển thị bytes xem trước lên ImageViewer."""
        raise NotImplementedError

    def _preview_render_failed(self, image: EditableImage, message: str) -> None:
        """Thông báo khi không tạo được xem trước."""
        raise NotImplementedError

    def _detect_document_work(self, image: EditableImage, rotation: int) -> object:
        """Tìm bốn góc vùng giấy; chạy ngoài luồng giao diện."""
        raise NotImplementedError

    # ----- Máy trạng thái chỉnh ảnh dùng chung -----

    def _begin_image_edit(self) -> None:
        if self._selected_image is None or self._editing_image is not None:
            return
        self._editing_image = self._selected_image
        self._edit_recipe = self._load_edit_recipe(self._editing_image)
        self._set_image_edit_locked(True)
        self.image_viewer.set_edit_mode(True, self._edit_recipe)
        self.image_viewer.set_edit_busy(False)
        self._render_recipe_preview(self._edit_recipe)

    def _rotate_image_edit(self, degrees: int) -> None:
        if self._editing_image is None:
            self._begin_image_edit()
        if self._editing_image is None:
            return
        self._exit_image_compare()
        self._capture_crop_points()
        self._edit_recipe = replace(
            self._edit_recipe,
            rotation=(self._edit_recipe.rotation + degrees) % 360,
            crop_points=(),
        )
        self.image_viewer.crop_button.blockSignals(True)
        self.image_viewer.crop_button.setChecked(False)
        self.image_viewer.crop_button.blockSignals(False)
        self._render_recipe_preview(self._edit_recipe)

    def _toggle_crop_edit(self, enabled: bool) -> None:
        if self._editing_image is None:
            self._begin_image_edit()
        if self._editing_image is None:
            return
        self._exit_image_compare()
        if enabled:
            points = self._edit_recipe.crop_points
            self._render_recipe_preview(replace(self._edit_recipe, crop_points=()))
            self.image_viewer.set_crop_points(points)
        else:
            self._capture_crop_points()
            self._render_recipe_preview(self._edit_recipe)

    def _detect_document(self) -> None:
        if self._editing_image is None:
            self._begin_image_edit()
        image = self._editing_image
        if image is None:
            return
        self._exit_image_compare()
        rotation = self._edit_recipe.rotation
        self.image_viewer.set_edit_busy(True)
        self.statusBar().showMessage(self._DETECT_BUSY_MESSAGE)

        def succeeded(result: object) -> None:
            if self._editing_image is None or self._editing_image.id != image.id:
                return
            points = tuple(result)  # type: ignore[arg-type]
            self.image_viewer.set_edit_busy(False)
            self._edit_recipe = replace(self._edit_recipe, crop_points=points)
            self._render_recipe_preview(replace(self._edit_recipe, crop_points=()))
            self.image_viewer.set_crop_points(points)
            self.statusBar().showMessage(
                self._DETECT_DONE_MESSAGE, self._DETECT_DONE_TIMEOUT
            )

        def failed(message: str) -> None:
            if self._editing_image is not None and self._editing_image.id == image.id:
                self.image_viewer.set_edit_busy(False)
                QMessageBox.warning(self, self._DETECT_FAIL_TITLE, message)

        self._start_background(
            lambda: self._detect_document_work(image, rotation), succeeded, failed
        )

    def _change_image_preset(self, preset: str) -> None:
        if self._editing_image is None:
            return
        self._exit_image_compare()
        crop_visible = self.image_viewer.crop_button.isChecked()
        self._capture_crop_points()
        self._edit_recipe = replace(self._edit_recipe, preset=preset)
        if crop_visible:
            points = self._edit_recipe.crop_points
            self._render_recipe_preview(replace(self._edit_recipe, crop_points=()))
            self.image_viewer.set_crop_points(points)
        else:
            self._render_recipe_preview(self._edit_recipe)

    def _compare_original(self, original: bool) -> None:
        if self._editing_image is None:
            return
        if original:
            self._capture_crop_points()
            self.image_viewer.view.disable_crop()
            self._render_recipe_preview(ImageEditRecipe())
            return
        if self.image_viewer.crop_button.isChecked():
            points = self._edit_recipe.crop_points
            self._render_recipe_preview(replace(self._edit_recipe, crop_points=()))
            self.image_viewer.set_crop_points(points)
        else:
            self._render_recipe_preview(self._edit_recipe)

    def _exit_image_compare(self) -> None:
        if not self.image_viewer.compare_button.isChecked():
            return
        self.image_viewer.compare_button.blockSignals(True)
        self.image_viewer.compare_button.setChecked(False)
        self.image_viewer.compare_button.blockSignals(False)

    def _capture_crop_points(self) -> None:
        points = self.image_viewer.current_crop_points()
        if points:
            self._edit_recipe = replace(self._edit_recipe, crop_points=points)

    def _render_recipe_preview(self, recipe: ImageEditRecipe) -> None:
        image = self._preview_image()
        if image is None:
            return
        self._preview_generation += 1
        generation = self._preview_generation

        def succeeded(result: object) -> None:
            current = self._preview_image()
            if (
                current is None
                or current.id != image.id
                or generation != self._preview_generation
            ):
                return
            self._show_preview_bytes(image, bytes(result))  # type: ignore[arg-type]

        def failed(message: str) -> None:
            if generation != self._preview_generation:
                return
            self._preview_render_failed(image, message)

        self._start_background(
            lambda: self._preview_bytes_work(image, recipe), succeeded, failed
        )
