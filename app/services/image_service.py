from __future__ import annotations

import shutil
from pathlib import Path
from uuid import uuid4

from app.database.repositories import InvoiceRepository
from app.domain.invoice import InvoiceImage
from app.services.image_processing import (
    SUPPORTED_IMAGE_EXTENSIONS,
    ImageEditRecipe,
    ImageProcessor,
)


class ImageService:
    def __init__(self, data_dir: Path | str, repository: InvoiceRepository) -> None:
        self.data_dir = Path(data_dir)
        self.images_dir = self.data_dir / "images"
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self.repository = repository
        self.processor = ImageProcessor()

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
        return self.display_path(image)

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
        for relative in (image.thumbnail_relative_path, image.processed_relative_path):
            if relative:
                (self.data_dir / Path(relative)).unlink(missing_ok=True)

    def remove_invoice_files(self, invoice_id: str) -> None:
        folder = self.images_dir / invoice_id
        if folder.is_dir():
            shutil.rmtree(folder)
