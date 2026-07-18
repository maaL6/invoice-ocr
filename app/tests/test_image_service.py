from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path

from app.database.connection import Database
from app.database.repositories import InvoiceRepository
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

    def test_rejects_unsupported_file(self) -> None:
        invoice = self.repository.create()
        source = self.root / "data.txt"
        source.write_text("not an image", encoding="utf-8")

        imported, errors = self.service.import_images(invoice.id, [source])

        self.assertEqual([], imported)
        self.assertEqual(1, len(errors))


if __name__ == "__main__":
    unittest.main()
