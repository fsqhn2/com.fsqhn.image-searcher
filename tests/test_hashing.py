"""指纹与压缩的单元测试：python -m unittest discover -s tests -v"""

from __future__ import annotations

import io
import random
import sys
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.hashing import aspect_ratio, dhash, hamming, measure, prepare_upload  # noqa: E402


def _sample(seed: int, size: tuple[int, int] = (768, 768)) -> bytes:
    """生成一张低频结构图，用来模拟真实照片而非随机噪声。"""
    rnd = random.Random(seed)
    image = Image.new("RGB", size, (18, 20, 28))
    draw = ImageDraw.Draw(image)
    width, height = size
    for y in range(height):
        shade = int(30 + 180 * y / height)
        draw.line([(0, y), (width, y)], fill=(shade, shade // 2 + 20, 200 - shade // 3))
    for _ in range(14):
        x0 = rnd.randint(0, width - 80)
        y0 = rnd.randint(0, height - 80)
        x1 = x0 + rnd.randint(60, 260)
        y1 = y0 + rnd.randint(60, 260)
        color = (rnd.randint(0, 255), rnd.randint(0, 255), rnd.randint(0, 255))
        if rnd.random() < 0.5:
            draw.rectangle([x0, y0, x1, y1], fill=color)
        else:
            draw.ellipse([x0, y0, x1, y1], fill=color)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _jpeg(raw: bytes, quality: int) -> bytes:
    with Image.open(io.BytesIO(raw)) as image:
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, format="JPEG", quality=quality)
        return buffer.getvalue()


def _resize(raw: bytes, ratio: float) -> bytes:
    with Image.open(io.BytesIO(raw)) as image:
        size = (max(1, int(image.width * ratio)), max(1, int(image.height * ratio)))
        buffer = io.BytesIO()
        image.resize(size, Image.Resampling.LANCZOS).save(buffer, format="PNG")
        return buffer.getvalue()


def _crop(raw: bytes, ratio: float) -> bytes:
    with Image.open(io.BytesIO(raw)) as image:
        left = int(image.width * (1 - ratio) / 2)
        top = int(image.height * (1 - ratio) / 2)
        box = (left, top, image.width - left, image.height - top)
        buffer = io.BytesIO()
        image.crop(box).save(buffer, format="PNG")
        return buffer.getvalue()


def _crop_left(raw: bytes, ratio: float) -> bytes:
    """裁掉左边一截，剩下的靠右对齐——4309 那单原图的真实情况。"""
    with Image.open(io.BytesIO(raw)) as image:
        keep = max(1, int(image.width * ratio))
        buffer = io.BytesIO()
        image.crop((image.width - keep, 0, image.width, image.height)).save(
            buffer, format="PNG"
        )
        return buffer.getvalue()


class DHashingTest(unittest.TestCase):
    """同一张图的缩放、重压不应改变指纹；不同图应当明显拉开。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.original = _sample(1)
        cls.other = _sample(2)
        cls.hash = dhash(cls.original)
        assert cls.hash is not None

    def test_identical(self) -> None:
        self.assertEqual(hamming(self.hash, dhash(self.original) or 0), 0)

    def test_resize_keeps_hash(self) -> None:
        for ratio in (0.25, 0.5, 0.75):
            distance = hamming(self.hash, dhash(_resize(self.original, ratio)) or 0)
            self.assertLessEqual(distance, 2, f"缩放 {ratio} 后距离 {distance}，阈值应 ≤2")

    def test_jpeg_recompress_keeps_hash(self) -> None:
        for quality in (50, 70, 90):
            distance = hamming(self.hash, dhash(_jpeg(self.original, quality)) or 0)
            self.assertLessEqual(distance, 2, f"JPEG {quality} 后距离 {distance}，阈值应 ≤2")

    def test_different_images_far_apart(self) -> None:
        distance = hamming(self.hash, dhash(self.other) or 0)
        self.assertGreater(distance, 20, f"不同图距离只有 {distance}，指纹区分度不足")

    def test_crop_is_not_silently_matched(self) -> None:
        """裁剪版应当被判定为「疑似」而不是直接匹配。"""
        distance = hamming(self.hash, dhash(_crop(self.original, 0.7)) or 0)
        self.assertGreater(distance, 0, "裁剪后距离仍为 0，说明指纹过于宽松")

    def test_undecodable_returns_none(self) -> None:
        self.assertIsNone(dhash(b"not an image"))


class CropToleranceTest(unittest.TestCase):
    """同一张图被裁掉一截时，只比原样会判成两张图（s-20261130-1235-4309）。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.full = _sample(7)
        # 用户手上的那张是「右边留下的一截」，网上那条是原样的宽版。
        cls.cropped = _crop_left(cls.full, 0.6)
        cls.cropped_hash = dhash(cls.cropped)
        assert cls.cropped_hash is not None
        cls.cropped_ratio = aspect_ratio(cls.cropped)

    def test_plain_hash_sees_two_different_images(self) -> None:
        """前提：不裁剪比对时，同一张图差得比阈值远得多——这就是本单的根因。"""
        distance = hamming(self.cropped_hash, dhash(self.full) or 0)
        self.assertGreater(distance, 8, f"原样距离只有 {distance}，这组用例没有意义")

    def test_measure_recovers_cropped_copy(self) -> None:
        measured = measure(self.full, self.cropped_hash, self.cropped_ratio)
        assert measured is not None
        distance, cropped = measured
        self.assertLessEqual(distance, 8, f"按裁剪比对后距离仍是 {distance}")
        self.assertTrue(cropped, "距离是靠裁剪拉近的，要标出来")

    def test_same_image_is_not_reported_as_cropped(self) -> None:
        measured = measure(self.full, dhash(self.full) or 0, self.cropped_ratio)
        assert measured is not None
        distance, cropped = measured
        self.assertEqual(distance, 0)
        self.assertFalse(cropped, "同一张图不该说成「按裁剪比对」")

    def test_unrelated_image_stays_far(self) -> None:
        """无关的图哪怕长宽比不一样，也不能靠裁一刀凑上来。"""
        other = _sample(107)
        measured = measure(other, self.cropped_hash, self.cropped_ratio)
        assert measured is not None
        distance, _cropped = measured
        self.assertGreater(distance, 20, f"无关图裁完只剩 {distance}，门槛太松")

    def test_without_ratio_falls_back_to_plain_hamming(self) -> None:
        measured = measure(self.full, self.cropped_hash)
        assert measured is not None
        self.assertEqual(measured[0], hamming(self.cropped_hash, dhash(self.full) or 0))
        self.assertFalse(measured[1])

    def test_extreme_ratio_keeps_plain_comparison(self) -> None:
        """长宽比差到只能抠一条缝时（剩不到三成）不做裁剪比对。"""
        with Image.open(io.BytesIO(self.full)) as image:
            buffer = io.BytesIO()
            image.resize((image.width * 3, image.height), Image.Resampling.LANCZOS).save(
                buffer, format="PNG"
            )
            wide = buffer.getvalue()
        measured = measure(wide, self.cropped_hash, self.cropped_ratio)
        assert measured is not None
        self.assertFalse(measured[1])

    def test_aspect_ratio_reads_size(self) -> None:
        with Image.open(io.BytesIO(self.full)) as image:
            buffer = io.BytesIO()
            image.resize((600, 1000), Image.Resampling.LANCZOS).save(buffer, format="PNG")
            tall = buffer.getvalue()
        self.assertAlmostEqual(aspect_ratio(tall) or 0, 0.6, places=3)
        self.assertIsNone(aspect_ratio(b"not an image"))

    def test_measure_undecodable_returns_none(self) -> None:
        self.assertIsNone(measure(b"not an image", 12345, 0.6))


class PrepareUploadTest(unittest.TestCase):
    """上传前压缩：必须小于接口上限，且仍可解码。"""

    def test_large_image_is_compressed(self) -> None:
        raw = _sample(3, size=(2600, 1800))
        compact, mime = prepare_upload(raw, limit=480 * 1024)
        self.assertLessEqual(len(compact), 480 * 1024)
        self.assertIn(mime, {"image/jpeg", "image/png", "image/webp"})
        with Image.open(io.BytesIO(compact)) as image:
            self.assertGreater(image.width, 0)

    def test_oversized_image_reencoded(self) -> None:
        """把上限压到很小，确认输出一定落在上限以内。"""
        raw = _sample(5, size=(1600, 1200))
        compact, _mime = prepare_upload(raw, limit=60 * 1024)
        self.assertLessEqual(len(compact), 60 * 1024)

    def test_small_image_untouched(self) -> None:
        raw = _sample(4, size=(320, 320))
        compact, _mime = prepare_upload(raw, limit=480 * 1024)
        self.assertEqual(compact, raw)

    def test_as_jpeg_converts_webp(self) -> None:
        """QQ 合并转发不认 webp，发出去的图必须先转成 JPEG。"""
        buffer = io.BytesIO()
        Image.new("RGB", (400, 300), (200, 120, 60)).save(buffer, format="WEBP")
        raw = buffer.getvalue()
        self.assertLess(len(raw), 480 * 1024)

        untouched, mime = prepare_upload(raw, limit=480 * 1024)
        self.assertEqual(mime, "image/webp")
        self.assertEqual(untouched, raw)

        converted, jpeg_mime = prepare_upload(raw, limit=480 * 1024, as_jpeg=True)
        self.assertEqual(jpeg_mime, "image/jpeg")
        self.assertTrue(converted.startswith(b"\xff\xd8"))


if __name__ == "__main__":
    unittest.main()
