from __future__ import annotations

import hashlib
import io
import json
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np
from PIL import Image, ImageCms, ImageEnhance, ImageFilter, ImageOps
from pillow_heif import register_heif_opener


register_heif_opener()
# Nạp các bộ giải mã Pillow trên luồng chính khi mô-đun khởi tạo. Việc để
# Pillow tự nạp plug-in lần đầu trong QRunnable có thể làm chậm lần nhập đầu.
Image.init()


PRESET_LABELS = {
    "original": "Gốc",
    "auto": "Tự động",
    "low_light": "Thiếu sáng",
    "faint_text": "Chữ mờ",
    "shadow_removal": "Khử bóng",
    "black_white": "Trắng đen",
}

SUPPORTED_IMAGE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".bmp",
    ".tif",
    ".tiff",
    ".heic",
    ".heif",
}


@dataclass(frozen=True, slots=True)
class ImageMetadata:
    width: int
    height: int
    mime_type: str
    file_size: int
    exif_orientation: int
    checksum: str


@dataclass(frozen=True, slots=True)
class ImageEditRecipe:
    rotation: int = 0
    crop_points: tuple[tuple[float, float], ...] = ()
    preset: str = "original"

    def normalized(self) -> "ImageEditRecipe":
        points = tuple(
            (min(1.0, max(0.0, float(x))), min(1.0, max(0.0, float(y))))
            for x, y in self.crop_points
        )
        if len(points) not in (0, 4):
            raise ValueError("Vùng cắt cần đúng bốn điểm.")
        if self.preset not in PRESET_LABELS:
            raise ValueError(f"Preset không hợp lệ: {self.preset}")
        return ImageEditRecipe(self.rotation % 360, points, self.preset)

    def crop_json(self) -> str:
        return json.dumps(self.crop_points, ensure_ascii=False) if self.crop_points else ""

    @classmethod
    def from_values(
        cls, rotation: int, crop_points: str, preset: str
    ) -> "ImageEditRecipe":
        points: tuple[tuple[float, float], ...] = ()
        if crop_points:
            try:
                decoded = json.loads(crop_points)
                points = tuple((float(value[0]), float(value[1])) for value in decoded)
            except (ValueError, TypeError, json.JSONDecodeError):
                points = ()
        return cls(rotation, points, preset if preset in PRESET_LABELS else "original").normalized()


class ImageProcessor:
    THUMBNAIL_SIZE = (360, 280)

    def inspect(self, path_value: Path | str) -> ImageMetadata:
        path = Path(path_value)
        with Image.open(path) as source:
            source.load()
            orientation = int(source.getexif().get(274, 1) or 1)
            normalized = ImageOps.exif_transpose(source)
            width, height = normalized.size
            mime_type = Image.MIME.get(source.format or "", "application/octet-stream")
        return ImageMetadata(
            width=width,
            height=height,
            mime_type=mime_type,
            file_size=path.stat().st_size,
            exif_orientation=orientation,
            checksum=self.checksum(path),
        )

    def create_thumbnail(self, source: Path | str, target: Path | str) -> None:
        image = self._open_normalized(source)
        image.thumbnail(self.THUMBNAIL_SIZE, Image.Resampling.LANCZOS)
        target_path = Path(target)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        image.save(target_path, "JPEG", quality=86, optimize=True)

    def preview_bytes(
        self,
        source: Path | str,
        recipe: ImageEditRecipe,
        *,
        max_dimension: int = 1800,
    ) -> bytes:
        image = self._open_normalized(source)
        image.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
        rendered = self.apply_recipe(image, recipe)
        output = io.BytesIO()
        rendered.save(output, "PNG", optimize=True)
        return output.getvalue()

    def render_bytes(
        self,
        source: Path | str,
        recipe: ImageEditRecipe,
        *,
        image_format: str = "JPEG",
        quality: int = 94,
    ) -> bytes:
        """Render the current edit recipe at the source image's full resolution."""
        image = self._open_normalized(source)
        rendered = self.apply_recipe(image, recipe)
        output = io.BytesIO()
        normalized_format = image_format.upper()
        if normalized_format == "JPEG":
            rendered.save(
                output,
                "JPEG",
                quality=max(1, min(100, quality)),
                optimize=True,
                subsampling=0,
            )
        elif normalized_format == "PNG":
            rendered.save(output, "PNG", optimize=True)
        else:
            raise ValueError(f"Định dạng ảnh đầu ra chưa được hỗ trợ: {image_format}")
        return output.getvalue()

    def render(
        self,
        source: Path | str,
        target: Path | str,
        recipe: ImageEditRecipe,
    ) -> None:
        image = self._open_normalized(source)
        rendered = self.apply_recipe(image, recipe)
        target_path = Path(target)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = target_path.with_name(
            f".{target_path.stem}-{uuid4().hex}.tmp.jpg"
        )
        rendered.save(temporary, "JPEG", quality=92, optimize=True, subsampling=0)
        temporary.replace(target_path)

    def apply_recipe(self, image: Image.Image, recipe: ImageEditRecipe) -> Image.Image:
        recipe = recipe.normalized()
        result = image
        if recipe.rotation:
            result = result.rotate(-recipe.rotation, expand=True, resample=Image.Resampling.BICUBIC)
        if recipe.crop_points:
            result = self._perspective_crop(result, recipe.crop_points)
        return self._apply_preset(result, recipe.preset)

    def detect_document(
        self,
        source: Path | str,
        *,
        rotation: int = 0,
        max_dimension: int = 1600,
        fallback_to_full_frame: bool = True,
    ) -> tuple[tuple[float, float], ...]:
        image = self._open_normalized(source)
        if rotation:
            image = image.rotate(-rotation, expand=True, resample=Image.Resampling.BILINEAR)
        original_width, original_height = image.size
        scale = min(1.0, max_dimension / max(original_width, original_height))
        if scale < 1.0:
            image = image.resize(
                (max(1, round(original_width * scale)), max(1, round(original_height * scale))),
                Image.Resampling.LANCZOS,
            )
        rgb = np.asarray(image)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        blurred = cv2.GaussianBlur(gray, (5, 5), 0)
        edges = cv2.Canny(blurred, 50, 150)
        edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=1)
        contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        image_area = float(image.width * image.height)
        candidates: list[tuple[float, np.ndarray]] = []
        for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:30]:
            area = float(cv2.contourArea(contour))
            if area < image_area * 0.15:
                continue
            perimeter = cv2.arcLength(contour, True)
            approximation = cv2.approxPolyDP(contour, 0.02 * perimeter, True)
            if len(approximation) == 4 and cv2.isContourConvex(approximation):
                candidates.append((area, approximation.reshape(4, 2).astype(np.float32)))
        if not candidates:
            if fallback_to_full_frame:
                return ((0.03, 0.03), (0.97, 0.03), (0.97, 0.97), (0.03, 0.97))
            return ()
        points = self._order_points(max(candidates, key=lambda item: item[0])[1])
        return tuple(
            (float(x / image.width), float(y / image.height)) for x, y in points
        )

    @staticmethod
    def checksum(path_value: Path | str) -> str:
        digest = hashlib.sha256()
        with Path(path_value).open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def hash_text(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def _open_normalized(self, path_value: Path | str) -> Image.Image:
        with Image.open(path_value) as source:
            source.load()
            image = ImageOps.exif_transpose(source)
            icc_profile = source.info.get("icc_profile")
            if icc_profile:
                try:
                    input_profile = ImageCms.ImageCmsProfile(io.BytesIO(icc_profile))
                    output_profile = ImageCms.createProfile("sRGB")
                    image = ImageCms.profileToProfile(image, input_profile, output_profile, outputMode="RGB")
                except Exception:
                    image = image.convert("RGB")
            else:
                image = image.convert("RGB")
            return image.copy()

    def _perspective_crop(
        self, image: Image.Image, normalized_points: tuple[tuple[float, float], ...]
    ) -> Image.Image:
        width, height = image.size
        source = np.array(
            [(x * width, y * height) for x, y in normalized_points], dtype=np.float32
        )
        source = self._order_points(source)
        area = abs(float(cv2.contourArea(source)))
        if area < width * height * 0.002:
            raise ValueError("Vùng cắt quá nhỏ hoặc bốn góc đang trùng nhau.")
        top_width = np.linalg.norm(source[1] - source[0])
        bottom_width = np.linalg.norm(source[2] - source[3])
        left_height = np.linalg.norm(source[3] - source[0])
        right_height = np.linalg.norm(source[2] - source[1])
        target_width = max(2, round(max(top_width, bottom_width)))
        target_height = max(2, round(max(left_height, right_height)))
        destination = np.array(
            [[0, 0], [target_width - 1, 0], [target_width - 1, target_height - 1], [0, target_height - 1]],
            dtype=np.float32,
        )
        matrix = cv2.getPerspectiveTransform(source, destination)
        warped = cv2.warpPerspective(
            np.asarray(image),
            matrix,
            (target_width, target_height),
            flags=cv2.INTER_CUBIC,
            borderMode=cv2.BORDER_REPLICATE,
        )
        return Image.fromarray(warped)

    @staticmethod
    def _order_points(points: np.ndarray) -> np.ndarray:
        ordered = np.zeros((4, 2), dtype=np.float32)
        sums = points.sum(axis=1)
        differences = np.diff(points, axis=1).reshape(-1)
        ordered[0] = points[np.argmin(sums)]
        ordered[2] = points[np.argmax(sums)]
        ordered[1] = points[np.argmin(differences)]
        ordered[3] = points[np.argmax(differences)]
        return ordered

    @staticmethod
    def _apply_preset(image: Image.Image, preset: str) -> Image.Image:
        if preset == "original":
            return image
        rgb = np.asarray(image)
        if preset == "auto":
            lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)
            lightness, a_channel, b_channel = cv2.split(lab)
            lightness = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8)).apply(lightness)
            enhanced = cv2.cvtColor(cv2.merge((lightness, a_channel, b_channel)), cv2.COLOR_LAB2RGB)
            return Image.fromarray(enhanced)
        if preset == "low_light":
            brightened = ImageEnhance.Brightness(image).enhance(1.28)
            return ImageEnhance.Contrast(brightened).enhance(1.12)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        if preset == "faint_text":
            enhanced = cv2.createCLAHE(clipLimit=2.6, tileGridSize=(8, 8)).apply(gray)
            sharpened = Image.fromarray(enhanced, "L").filter(
                ImageFilter.UnsharpMask(radius=1.5, percent=170, threshold=3)
            )
            return sharpened.convert("RGB")
        if preset == "shadow_removal":
            background = cv2.medianBlur(
                cv2.dilate(gray, np.ones((7, 7), np.uint8)), 31
            )
            flattened = cv2.divide(gray, background, scale=255)
            enhanced = cv2.createCLAHE(clipLimit=1.6, tileGridSize=(8, 8)).apply(
                flattened
            )
            return Image.fromarray(enhanced, "L").convert("RGB")
        if preset == "black_white":
            threshold = cv2.adaptiveThreshold(
                gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 12
            )
            return Image.fromarray(threshold, "L").convert("RGB")
        raise ValueError(f"Preset không hợp lệ: {preset}")
