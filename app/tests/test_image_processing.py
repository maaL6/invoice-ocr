from __future__ import annotations

import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

from app.services.image_processing import (
    PRESET_LABELS,
    ImageEditRecipe,
    ImageProcessor,
)


class ImageProcessingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.source = self.root / "document.png"
        image = Image.new("RGB", (500, 360), "#333333")
        draw = ImageDraw.Draw(image)
        draw.polygon(
            ((75, 45), (440, 70), (420, 320), (55, 295)),
            fill="white",
            outline="black",
            width=5,
        )
        for y in range(100, 270, 32):
            draw.line((115, y, 375, y + 8), fill="#555555", width=4)
        image.save(self.source)
        self.processor = ImageProcessor()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_detect_document_returns_four_ordered_normalized_corners(self) -> None:
        points = self.processor.detect_document(self.source)

        self.assertEqual(4, len(points))
        for x, y in points:
            self.assertGreaterEqual(x, 0.0)
            self.assertLessEqual(x, 1.0)
            self.assertGreaterEqual(y, 0.0)
            self.assertLessEqual(y, 1.0)
        top_left, top_right, bottom_right, bottom_left = points
        self.assertLess(top_left[0], top_right[0])
        self.assertLess(top_left[1], bottom_left[1])
        self.assertGreater(bottom_right[0], bottom_left[0])
        self.assertGreater(bottom_right[1], top_right[1])
        self.assertAlmostEqual(0.15, top_left[0], delta=0.08)
        self.assertAlmostEqual(0.12, top_left[1], delta=0.08)

    def test_detect_document_can_signal_no_region_for_ocr_fallback(self) -> None:
        blank = self.root / "blank.png"
        Image.new("RGB", (200, 100), "white").save(blank)

        points = self.processor.detect_document(
            blank, fallback_to_full_frame=False
        )

        self.assertEqual((), points)

    def test_every_preset_produces_valid_rgb_preview(self) -> None:
        for preset in PRESET_LABELS:
            with self.subTest(preset=preset):
                data = self.processor.preview_bytes(
                    self.source,
                    ImageEditRecipe(
                        rotation=90,
                        crop_points=((0.08, 0.08), (0.92, 0.08), (0.92, 0.92), (0.08, 0.92)),
                        preset=preset,
                    ),
                )
                with Image.open(BytesIO(data)) as preview:
                    preview.load()
                    self.assertEqual("RGB", preview.mode)
                    self.assertGreater(preview.width, 100)
                    self.assertGreater(preview.height, 100)

    def test_recipe_round_trip_and_validation(self) -> None:
        recipe = ImageEditRecipe(
            rotation=450,
            crop_points=((-0.1, 0.2), (0.9, 0.1), (1.2, 0.8), (0.2, 1.4)),
            preset="auto",
        ).normalized()

        restored = ImageEditRecipe.from_values(
            recipe.rotation, recipe.crop_json(), recipe.preset
        )

        self.assertEqual(90, restored.rotation)
        self.assertEqual(((0.0, 0.2), (0.9, 0.1), (1.0, 0.8), (0.2, 1.0)), restored.crop_points)
        self.assertEqual("auto", restored.preset)
        with self.assertRaises(ValueError):
            ImageEditRecipe(crop_points=((0.1, 0.1),), preset="original").normalized()
        with self.assertRaises(ValueError):
            ImageEditRecipe(preset="unknown").normalized()

    def test_rejects_degenerate_crop_area(self) -> None:
        with self.assertRaisesRegex(ValueError, "Vùng cắt quá nhỏ"):
            self.processor.preview_bytes(
                self.source,
                ImageEditRecipe(
                    crop_points=((0.5, 0.5), (0.5, 0.5), (0.5, 0.5), (0.5, 0.5))
                ),
            )

    def test_full_resolution_render_bytes_apply_the_recipe(self) -> None:
        data = self.processor.render_bytes(
            self.source,
            ImageEditRecipe(rotation=90, preset="black_white"),
        )

        with Image.open(BytesIO(data)) as rendered:
            rendered.load()
            self.assertEqual((360, 500), rendered.size)
            self.assertEqual("RGB", rendered.mode)
            self.assertEqual("JPEG", rendered.format)


if __name__ == "__main__":
    unittest.main()
