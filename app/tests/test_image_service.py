from __future__ import annotations

import base64
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

from app.database.connection import Database
from app.database.repositories import InvoiceRepository
from app.services.image_processing import ImageEditRecipe
from app.services.image_service import ImageService


ONE_PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class ImageServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        database = Database(self.root / "test.sqlite3")
        database.initialize()
        self.repository = InvoiceRepository(database)
        self.service = ImageService(self.root / "data", self.repository)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_import_keeps_original_and_registers_copy(self) -> None:
        invoice = self.repository.create()
        source = self.root / "hoa-don.png"
        source.write_bytes(ONE_PIXEL_PNG)

        imported, errors = self.service.import_images(invoice.id, [source])

        self.assertEqual([], errors)
        self.assertEqual(1, len(imported))
        self.assertTrue(source.exists())
        self.assertTrue(self.service.absolute_path(imported[0]).exists())
        self.assertEqual("hoa-don.png", imported[0].original_name)
        self.assertEqual("pending", imported[0].ocr_status)

    def test_import_skips_a_duplicate_filename_in_the_same_profile(self) -> None:
        invoice = self.repository.create()
        first_dir = self.root / "first"
        second_dir = self.root / "second"
        first_dir.mkdir()
        second_dir.mkdir()
        first = first_dir / "hoa-don.png"
        second = second_dir / "hoa-don.png"
        first.write_bytes(ONE_PIXEL_PNG)
        second.write_bytes(ONE_PIXEL_PNG)

        imported, errors = self.service.import_images(invoice.id, [first, second])

        self.assertEqual(1, len(imported))
        self.assertEqual(1, len(errors))
        self.assertIn("đã có", errors[0])
        self.assertEqual(1, len(self.repository.list_images(invoice.id)))

    def test_rejects_unsupported_file(self) -> None:
        invoice = self.repository.create()
        source = self.root / "data.txt"
        source.write_text("not an image", encoding="utf-8")

        imported, errors = self.service.import_images(invoice.id, [source])

        self.assertEqual([], imported)
        self.assertEqual(1, len(errors))

    def test_import_normalizes_exif_orientation_and_creates_thumbnail(self) -> None:
        invoice = self.repository.create()
        source = self.root / "anh-doc.jpg"
        exif = Image.Exif()
        exif[274] = 6
        Image.new("RGB", (80, 40), "white").save(source, exif=exif)

        imported, errors = self.service.import_images(invoice.id, [source])

        self.assertEqual([], errors)
        image = imported[0]
        self.assertEqual((40, 80), (image.width, image.height))
        self.assertEqual(6, image.exif_orientation)
        self.assertTrue(image.original_checksum)
        thumbnail = self.service.thumbnail_path(image)
        self.assertTrue(thumbnail.is_file())
        with Image.open(thumbnail) as preview:
            self.assertEqual((40, 80), preview.size)

    def test_heic_import_can_be_previewed(self) -> None:
        invoice = self.repository.create()
        source = self.root / "tu-dien-thoai.heic"
        Image.new("RGB", (64, 48), "#e8eef5").save(source, format="HEIF")

        imported, errors = self.service.import_images(invoice.id, [source])

        self.assertEqual([], errors)
        self.assertEqual(1, len(imported))
        self.assertEqual((64, 48), (imported[0].width, imported[0].height))
        with Image.open(BytesIO(self.service.view_bytes(imported[0]))) as preview:
            self.assertEqual((64, 48), preview.size)

    def test_ocr_crop_extends_above_detected_table_using_relative_size(self) -> None:
        table_points = (
            (0.12, 0.24),
            (0.96, 0.24),
            (0.97, 0.77),
            (0.10, 0.77),
        )

        expanded = self.service._expand_ocr_crop_upward(table_points)

        self.assertLess(expanded[0][1], 0.06)
        self.assertLess(expanded[1][1], 0.06)
        self.assertEqual(table_points[2:], expanded[2:])
        self.assertTrue(all(0.0 <= value <= 1.0 for point in expanded for value in point))

    def test_corrupt_supported_image_is_rejected_without_partial_record(self) -> None:
        invoice = self.repository.create()
        source = self.root / "hong.png"
        source.write_bytes(b"not a real png")

        imported, errors = self.service.import_images(invoice.id, [source])

        self.assertEqual([], imported)
        self.assertEqual(1, len(errors))
        self.assertEqual([], self.repository.list_images(invoice.id))
        self.assertFalse((self.service.images_dir / invoice.id).exists())

    def test_save_and_reset_edits_keep_original_unchanged(self) -> None:
        invoice = self.repository.create()
        source = self.root / "phieu.png"
        original = Image.new("RGB", (160, 100), "#d7d7d7")
        draw = ImageDraw.Draw(original)
        draw.rectangle((20, 10, 140, 90), fill="white", outline="black", width=3)
        draw.text((35, 35), "ABC 123", fill="black")
        original.save(source)
        imported, errors = self.service.import_images(invoice.id, [source])
        self.assertEqual([], errors)
        image = imported[0]
        managed_original = self.service.absolute_path(image)
        original_bytes = managed_original.read_bytes()

        recipe = ImageEditRecipe(
            rotation=90,
            crop_points=((0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)),
            preset="faint_text",
        )
        updated = self.service.save_edits(image, recipe)

        self.assertEqual(90, updated.rotation)
        self.assertEqual("faint_text", updated.preset)
        self.assertEqual(1, updated.edit_version)
        first_processed = self.service.display_path(updated)
        self.assertTrue(first_processed.is_file())
        self.assertEqual(self.service.display_path(updated), self.service.ocr_input_path(updated))
        self.assertTrue(self.service.verify_original(updated))
        self.assertEqual(original_bytes, managed_original.read_bytes())
        with Image.open(self.service.display_path(updated)) as processed:
            self.assertEqual("JPEG", processed.format)
            self.assertLess(processed.width, image.height)
            self.assertLess(processed.height, image.width)

        second = self.service.save_edits(
            updated, ImageEditRecipe(rotation=0, preset="auto")
        )

        self.assertEqual(2, second.edit_version)
        self.assertNotEqual(first_processed, self.service.display_path(second))
        self.assertFalse(first_processed.exists())
        self.assertTrue(self.service.display_path(second).is_file())

        reset = self.service.reset_edits(second)

        self.assertEqual("", reset.processed_relative_path)
        self.assertEqual(0, reset.rotation)
        self.assertEqual("", reset.crop_points)
        self.assertEqual("original", reset.preset)
        self.assertEqual(3, reset.edit_version)
        self.assertEqual(managed_original, self.service.display_path(reset))
        self.assertEqual(original_bytes, managed_original.read_bytes())

    def test_save_rejects_an_original_modified_outside_the_app(self) -> None:
        invoice = self.repository.create()
        source = self.root / "kiem-tra.png"
        Image.new("RGB", (80, 60), "white").save(source)
        imported, errors = self.service.import_images(invoice.id, [source])
        self.assertEqual([], errors)
        image = imported[0]
        first = self.service.save_edits(image, ImageEditRecipe(preset="auto"))
        first_processed = self.service.display_path(first)
        managed_original = self.service.absolute_path(first)
        managed_original.write_bytes(managed_original.read_bytes() + b"changed")

        with self.assertRaisesRegex(RuntimeError, "Ảnh gốc đã thay đổi"):
            self.service.save_edits(first, ImageEditRecipe(preset="black_white"))

        stored = self.repository.get_image(first.id)
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertEqual(1, stored.edit_version)
        self.assertEqual(first.processed_relative_path, stored.processed_relative_path)
        self.assertTrue(first_processed.is_file())
        self.assertFalse((first_processed.parent / "processed-v2.jpg").exists())


if __name__ == "__main__":
    unittest.main()
