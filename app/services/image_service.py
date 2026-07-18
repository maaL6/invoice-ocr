from __future__ import annotations

import shutil
from pathlib import Path
from uuid import uuid4

from app.database.repositories import InvoiceRepository
from app.domain.invoice import InvoiceImage


SUPPORTED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff"}


class ImageService:
    def __init__(self, data_dir: Path | str, repository: InvoiceRepository) -> None:
        self.data_dir = Path(data_dir)
        self.images_dir = self.data_dir / "images"
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self.repository = repository

    @staticmethod
    def is_supported(path: Path | str) -> bool:
        return Path(path).suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS

    def import_images(self, invoice_id: str, paths: list[Path | str]) -> tuple[list[InvoiceImage], list[str]]:
        imported: list[InvoiceImage] = []
        errors: list[str] = []
        target_dir = self.images_dir / invoice_id
        target_dir.mkdir(parents=True, exist_ok=True)

        for source_value in paths:
            source = Path(source_value)
            if not source.is_file():
                errors.append(f"Không tìm thấy file: {source}")
                continue
            if not self.is_supported(source):
                errors.append(f"Định dạng chưa được hỗ trợ: {source.name}")
                continue

            target = target_dir / f"{uuid4().hex}{source.suffix.lower()}"
            try:
                shutil.copy2(source, target)
                relative_path = target.relative_to(self.data_dir).as_posix()
                imported.append(
                    self.repository.add_image(invoice_id, source.name, relative_path)
                )
            except Exception as error:
                target.unlink(missing_ok=True)
                errors.append(f"Không thể thêm {source.name}: {error}")
        return imported, errors

    def absolute_path(self, image: InvoiceImage) -> Path:
        return self.data_dir / Path(image.relative_path)

    def delete_image_file(self, image: InvoiceImage) -> None:
        self.absolute_path(image).unlink(missing_ok=True)

    def remove_invoice_files(self, invoice_id: str) -> None:
        folder = self.images_dir / invoice_id
        if folder.is_dir():
            shutil.rmtree(folder)
