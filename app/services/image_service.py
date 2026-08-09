from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from uuid import uuid4

from app.database.repositories import InvoiceRepository
from app.domain.invoice import InvoiceImage, InvoiceImageOcrPayload
from app.services.image_processing import (
    SUPPORTED_IMAGE_EXTENSIONS,
    ImageEditRecipe,
    ImageProcessor,
)


OCR_PREPROCESS_VERSION = "document-auto-crop-header-metadata/3"
OCR_CROP_TOP_EXTENSION_RATIO = 0.36


@dataclass(frozen=True, slots=True)
class PreparedOcrImage:
    image: InvoiceImage
    path: Path
    crop_detected: bool
    reused: bool = False


class ImageService:
    def __init__(self, data_dir: Path | str, repository: InvoiceRepository) -> None:
        self.data_dir = Path(data_dir)
        self.images_dir = self.data_dir / "images"
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self.repository = repository
        self.processor = ImageProcessor()
        self._prepare_locks_guard = Lock()
        self._prepare_locks: dict[str, Lock] = {}

    @staticmethod
    def is_supported(path: Path | str) -> bool:
        return Path(path).suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS

    def import_images(self, invoice_id: str, paths: list[Path | str]) -> tuple[list[InvoiceImage], list[str]]:
        imported: list[InvoiceImage] = []
        errors: list[str] = []
        for source_value in paths:
            source = Path(source_value)
            if not source.is_file():
                errors.append(f"Không tìm thấy file: {source}")
                continue
            if not self.is_supported(source):
                errors.append(f"Định dạng chưa được hỗ trợ: {source.name}")
                continue
            if self.repository.image_name_exists(invoice_id, source.name):
                errors.append(f"Ảnh đã có trong hồ sơ, bỏ qua: {source.name}")
                continue

            image_id = str(uuid4())
            target_dir = self.images_dir / invoice_id / image_id
            target = target_dir / f"original{source.suffix.lower()}"
            thumbnail = target_dir / "thumbnail.jpg"
            registered = False
            try:
                metadata = self.processor.inspect(source)
                target_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
                relative_path = target.relative_to(self.data_dir).as_posix()
                thumbnail_relative_path = thumbnail.relative_to(self.data_dir).as_posix()
                self.processor.create_thumbnail(target, thumbnail)
                image = self.repository.add_image(
                    invoice_id,
                    source.name,
                    relative_path,
                    image_id=image_id,
                )
                registered = True
                updated = self.repository.update_image_assets(
                    image.id,
                    thumbnail_relative_path=thumbnail_relative_path,
                    mime_type=metadata.mime_type,
                    width=metadata.width,
                    height=metadata.height,
                    file_size=metadata.file_size,
                    exif_orientation=metadata.exif_orientation,
                    original_checksum=metadata.checksum,
                )
                if updated is None:
                    raise LookupError("Không thể ghi thông tin ảnh vào cơ sở dữ liệu.")
                imported.append(updated)
            except Exception as error:
                if registered:
                    self.repository.delete_image(image_id)
                if target_dir.is_dir():
                    shutil.rmtree(target_dir)
                errors.append(f"Không thể thêm {source.name}: {error}")
        return imported, errors

    def absolute_path(self, image: InvoiceImage) -> Path:
        return self.data_dir / Path(image.relative_path)

    def thumbnail_path(self, image: InvoiceImage) -> Path:
        if image.thumbnail_relative_path:
            path = self.data_dir / Path(image.thumbnail_relative_path)
            if path.is_file():
                return path
        return self.absolute_path(image)

    def display_path(self, image: InvoiceImage) -> Path:
        if image.processed_relative_path:
            path = self.data_dir / Path(image.processed_relative_path)
            if path.is_file():
                return path
        return self.absolute_path(image)

    def ocr_input_path(self, image: InvoiceImage) -> Path:
        if image.ocr_input_relative_path:
            path = self.data_dir / Path(image.ocr_input_relative_path)
            if path.is_file():
                return path
        return self.display_path(image)

    def expected_ocr_input_fingerprint(self, image: InvoiceImage) -> str:
        checksum = image.original_checksum or self.processor.checksum(
            self.absolute_path(image)
        )
        value = f"{checksum}:{image.rotation % 360}:{OCR_PREPROCESS_VERSION}"
        return self.processor.hash_text(value)

    def is_ocr_payload_current(
        self, image: InvoiceImage, payload: InvoiceImageOcrPayload | None
    ) -> bool:
        if (
            payload is None
            or not payload.original_ocr_json.strip()
            or payload.source_edit_version != image.edit_version
        ):
            return False
        try:
            return bool(
                self.verify_original(image)
                and payload.source_ocr_input_fingerprint
                == self.expected_ocr_input_fingerprint(image)
            )
        except OSError:
            return False

    def recipe_for(self, image: InvoiceImage) -> ImageEditRecipe:
        return ImageEditRecipe.from_values(
            image.rotation, image.crop_points, image.preset
        )

    def preview_bytes(self, image: InvoiceImage, recipe: ImageEditRecipe) -> bytes:
        return self.processor.preview_bytes(self.absolute_path(image), recipe)

    def view_bytes(self, image: InvoiceImage) -> bytes:
        processed = self.display_path(image)
        if image.processed_relative_path and processed.is_file():
            return processed.read_bytes()
        return self.processor.preview_bytes(
            self.absolute_path(image), self.recipe_for(image)
        )

    def detect_document(
        self, image: InvoiceImage, *, rotation: int = 0
    ) -> tuple[tuple[float, float], ...]:
        return self.processor.detect_document(
            self.absolute_path(image), rotation=rotation
        )

    @staticmethod
    def _expand_ocr_crop_upward(
        points: tuple[tuple[float, float], ...],
    ) -> tuple[tuple[float, float], ...]:
        """Keep the title/date when document detection locks onto the table.

        Export forms contain a large rectangular product table that can be
        mistaken for the paper boundary, especially when the paper itself
        reaches outside the photo. Extending each top corner away from its
        corresponding bottom corner makes the margin scale with the detected
        table/page instead of depending on absolute image pixels.
        """
        if len(points) != 4:
            return points
        top_left, top_right, bottom_right, bottom_left = points

        def extend(
            top: tuple[float, float], bottom: tuple[float, float]
        ) -> tuple[float, float]:
            x = top[0] + (top[0] - bottom[0]) * OCR_CROP_TOP_EXTENSION_RATIO
            y = top[1] + (top[1] - bottom[1]) * OCR_CROP_TOP_EXTENSION_RATIO
            return (min(1.0, max(0.0, x)), min(1.0, max(0.0, y)))

        return (
            extend(top_left, bottom_left),
            extend(top_right, bottom_right),
            bottom_right,
            bottom_left,
        )

    def save_rotation(self, image: InvoiceImage, rotation: int) -> InvoiceImage:
        """Persist rotation without exposing or retaining an editable crop."""
        previous_processed = self.display_path(image) if image.processed_relative_path else None
        previous_ocr = (
            self.data_dir / Path(image.ocr_input_relative_path)
            if image.ocr_input_relative_path
            else None
        )
        updated = self.repository.update_image_rotation(image.id, rotation)
        if updated is None:
            raise LookupError("Không tìm thấy ảnh để lưu góc xoay.")
        for path in (previous_processed, previous_ocr):
            if path is not None:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
        return updated

    def prepare_ocr_input(self, image: InvoiceImage) -> PreparedOcrImage:
        """Create/cache a JPEG from the current rotation and automatic crop."""
        with self._prepare_locks_guard:
            prepare_lock = self._prepare_locks.setdefault(image.id, Lock())
        with prepare_lock:
            current = self.repository.get_image(image.id)
            if current is None:
                raise LookupError("Ảnh đã bị xóa trước khi chuẩn bị OCR.")
            if not self.verify_original(current):
                raise RuntimeError(
                    "Ảnh gốc đã thay đổi ngoài ứng dụng; chưa thể chuẩn bị OCR."
                )
            fingerprint = self.expected_ocr_input_fingerprint(current)
            cached = self.ocr_input_path(current)
            if (
                current.ocr_input_relative_path
                and current.ocr_input_fingerprint == fingerprint
                and cached.is_file()
            ):
                return PreparedOcrImage(
                    current, cached, bool(current.auto_crop_detected), reused=True
                )

            points = self.processor.detect_document(
                self.absolute_path(current),
                rotation=current.rotation,
                fallback_to_full_frame=False,
            )
            ocr_points = self._expand_ocr_crop_upward(points)
            recipe = ImageEditRecipe(
                rotation=current.rotation,
                crop_points=ocr_points,
                preset="original",
            )
            target = self.absolute_path(current).parent / f"ocr-input-{fingerprint[:16]}.jpg"
            self.processor.render(self.absolute_path(current), target, recipe)
            if not self.verify_original(current):
                target.unlink(missing_ok=True)
                raise RuntimeError(
                    "Ảnh gốc thay đổi trong lúc chuẩn bị OCR; kết quả đã được hủy."
                )
            relative = target.relative_to(self.data_dir).as_posix()
            message = (
                "Đã tự phát hiện và cắt vùng ảnh."
                if points
                else "Không phát hiện được vùng; OCR toàn bộ ảnh đã xoay."
            )
            updated = self.repository.update_ocr_input_asset(
                current.id,
                expected_edit_version=current.edit_version,
                relative_path=relative,
                fingerprint=fingerprint,
                crop_points=recipe.crop_json(),
                crop_detected=bool(points),
                message=message,
            )
            if updated is None:
                target.unlink(missing_ok=True)
                raise RuntimeError(
                    "Ảnh đã thay đổi trong lúc chuẩn bị OCR; hãy thử lại."
                )
            if (
                current.ocr_input_relative_path
                and current.ocr_input_relative_path != relative
            ):
                try:
                    (self.data_dir / Path(current.ocr_input_relative_path)).unlink(
                        missing_ok=True
                    )
                except OSError:
                    pass
            return PreparedOcrImage(updated, target, bool(points))

    def save_edits(
        self, image: InvoiceImage, recipe: ImageEditRecipe
    ) -> InvoiceImage:
        recipe = recipe.normalized()
        original = self.absolute_path(image)
        if not self.verify_original(image):
            raise RuntimeError("Ảnh gốc đã thay đổi ngoài ứng dụng; chưa thể lưu bản xử lý.")
        processed = original.parent / f"processed-v{image.edit_version + 1}.jpg"
        self.processor.render(original, processed, recipe)
        if not self.verify_original(image):
            processed.unlink(missing_ok=True)
            raise RuntimeError("Ảnh gốc thay đổi trong lúc xử lý; kết quả đã được hủy.")
        relative = processed.relative_to(self.data_dir).as_posix()
        try:
            updated = self.repository.update_image_edit(
                image.id,
                processed_relative_path=relative,
                rotation=recipe.rotation,
                crop_points=recipe.crop_json(),
                preset=recipe.preset,
            )
        except Exception:
            processed.unlink(missing_ok=True)
            raise
        if updated is None:
            processed.unlink(missing_ok=True)
            raise LookupError("Không tìm thấy ảnh để lưu thay đổi.")
        previous = self.display_path(image)
        if image.processed_relative_path and previous != processed:
            try:
                previous.unlink(missing_ok=True)
            except OSError:
                pass
        return updated

    def reset_edits(self, image: InvoiceImage) -> InvoiceImage:
        previous = self.display_path(image)
        updated = self.repository.update_image_edit(
            image.id,
            processed_relative_path="",
            rotation=0,
            crop_points="",
            preset="original",
        )
        if updated is None:
            raise LookupError("Không tìm thấy ảnh để khôi phục.")
        if image.processed_relative_path:
            try:
                previous.unlink(missing_ok=True)
            except OSError:
                pass
        return updated

    def verify_original(self, image: InvoiceImage) -> bool:
        if not image.original_checksum:
            return True
        return self.processor.checksum(self.absolute_path(image)) == image.original_checksum

    def delete_image_file(self, image: InvoiceImage) -> None:
        original = self.absolute_path(image)
        parent = original.parent
        expected_root = (self.images_dir / image.invoice_id).resolve()
        resolved_parent = parent.resolve()
        if parent.is_dir() and resolved_parent.parent == expected_root:
            shutil.rmtree(parent)
            return
        original.unlink(missing_ok=True)
        for relative in (
            image.thumbnail_relative_path,
            image.processed_relative_path,
            image.ocr_input_relative_path,
        ):
            if relative:
                (self.data_dir / Path(relative)).unlink(missing_ok=True)

    def remove_invoice_files(self, invoice_id: str) -> None:
        folder = self.images_dir / invoice_id
        if folder.is_dir():
            shutil.rmtree(folder)
