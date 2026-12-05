"""图片指纹（dHash）与上传前压缩。

走指纹而不是视觉模型，是因为这里要回答的问题只有「搜出来的这张图是不是
用户发的同一张图」，缩放、二次压缩、换格式都不应改变结论。
"""

from __future__ import annotations

import io

from PIL import Image, ImageOps

_HASH_SIDE = 8
_TARGET_UPLOAD_BYTES = 480 * 1024
_MIN_SIDE = 320
# 12MB 的 JPEG 可以解出上亿像素，解码前先按尺寸拦一次，别把内存顶爆。
# 不要改成 Image.MAX_IMAGE_PIXELS：那是 PIL 的模块级全局，会连累同一 runner 进程里
# 的其他插件；下面每个入口都会在解码像素前用 _too_large() 自己拦一遍。
MAX_PIXELS = 40_000_000


def _too_large(image: Image.Image) -> bool:
    return image.width * image.height > MAX_PIXELS


def _hash_gray(gray: Image.Image, side: int) -> int:
    """已转灰度的图上算 dHash。"""
    resized = gray.resize((side + 1, side), Image.Resampling.LANCZOS)
    pixels = resized.tobytes()
    bits = 0
    for row in range(side):
        offset = row * (side + 1)
        for col in range(side):
            bits = (bits << 1) | (1 if pixels[offset + col] > pixels[offset + col + 1] else 0)
    return bits


def dhash(raw: bytes, side: int = _HASH_SIDE) -> int | None:
    """计算 64 位 dHash；无法解码时返回 None。"""
    if not raw:
        return None
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if _too_large(image):
                return None
            image = ImageOps.exif_transpose(image)
            gray = image.convert("L")
            return _hash_gray(gray, side)
    except Exception:
        return None


def hamming(left: int, right: int) -> int:
    """两个指纹的汉明距离，0 表示完全一致。"""
    return (left ^ right).bit_count()


# 裁剪比对的三个位置：靠左/靠上、居中、靠右/靠下。位置再多也只是把同一次
# 缩放算几遍，本单 s-20261130-1235-4309 实测三个位置里最右那一刀就对上了。
_CROP_POSITIONS = (0.0, 0.5, 1.0)
# 长宽比差不到 2% 就不当「被裁过」处理：重发、缩放、截图边缘少几个像素都会
# 造成这点差别，按裁剪去凑只会白算六次，还可能把无关图凑近。
_CROP_RATIO_TOLERANCE = 0.02
# 裁完只剩三成以下的内容就不比了：那是从照片里抠一小块去撞指纹，撞上了
# 也不说明是同一张图。
_CROP_MIN_KEEP = 0.3
# 裁之前先把长边缩到这么多：dHash 最终只取 8×8，缩这一步不改变结论，
# 但能避免对大图连做六次裁剪各占一份内存。
_CROP_SCAN_SIDE = 480


def aspect_ratio(raw: bytes) -> float | None:
    """图片的宽高比（宽 / 高），解不开时返回 None。

    只读文件头，不解像素；EXIF 里标了旋转的按旋转后的宽高算，跟 dhash 里
    `exif_transpose` 之后看到的画面一致，否则同一条候选在两步里会用到
    两个不同的长宽比。
    """
    if not raw:
        return None
    try:
        with Image.open(io.BytesIO(raw)) as image:
            width, height = image.size
            try:
                orientation = int(image.getexif().get(0x0112, 0) or 0)
            except Exception:  # noqa: BLE001 - 没有 EXIF 就当没旋转
                orientation = 0
    except Exception:
        return None
    if not width or not height:
        return None
    if orientation in (5, 6, 7, 8):
        width, height = height, width
    return width / height


def _crop_hashes(gray: Image.Image, ratio: float, side: int) -> list[int]:
    """把图按目标长宽比裁一刀后的指纹，最多三个位置。"""
    width, height = gray.size
    if not width or not height:
        return []
    current = width / height
    if abs(current - ratio) <= ratio * _CROP_RATIO_TOLERANCE:
        # 长宽比本来就对得上，没有「被裁掉一截」这回事。
        return []
    if max(width, height) > _CROP_SCAN_SIDE:
        scale = _CROP_SCAN_SIDE / max(width, height)
        gray = gray.resize(
            (max(side * 4, int(width * scale)), max(side * 4, int(height * scale))),
            Image.Resampling.BILINEAR,
        )
        width, height = gray.size
    hashes: list[int] = []
    seen: set[tuple[int, int, int, int]] = set()
    for position in _CROP_POSITIONS:
        if current > ratio:
            keep = max(1, min(width, int(round(height * ratio))))
            if keep < width * _CROP_MIN_KEEP:
                return []
            left = int(round((width - keep) * position))
            box = (left, 0, left + keep, height)
        else:
            keep = max(1, min(height, int(round(width / ratio))))
            if keep < height * _CROP_MIN_KEEP:
                return []
            top = int(round((height - keep) * position))
            box = (0, top, width, top + keep)
        if box in seen:
            continue
        seen.add(box)
        hashes.append(_hash_gray(gray.crop(box).convert("L"), side))
    return hashes


def measure(
    raw: bytes,
    target_hash: int,
    target_ratio: float | None = None,
    side: int = _HASH_SIDE,
) -> tuple[int, bool] | None:
    """候选图与目标指纹的距离，顺带容忍「同一张图被裁掉一截」。

    返回 `(距离, 是否靠裁剪拉近)`；图片解不开时返回 None。长宽比一致时只算一次，
    差得多的才按目标长宽比裁三个位置取最近的——本单实测：原图与搬运版原样距离
    29~32（阈值 8），按原图长宽比裁一刀后降到 5，裁掉的那一截就是唯一的原因。
    """
    if not raw:
        return None
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if _too_large(image):
                return None
            gray = ImageOps.exif_transpose(image).convert("L")
            base = _hash_gray(gray, side)
            distance = hamming(base, target_hash)
            if not target_ratio or target_ratio <= 0:
                return distance, False
            best = distance
            cropped = False
            for other in _crop_hashes(gray, float(target_ratio), side):
                value = hamming(other, target_hash)
                if value < best:
                    best = value
                    cropped = True
            return best, cropped
    except Exception:
        return None


def prepare_upload(
    raw: bytes,
    limit: int = _TARGET_UPLOAD_BYTES,
    *,
    as_jpeg: bool = False,
) -> tuple[bytes, str]:
    """把图片压到上传接口能接受的大小，返回 (字节, mime)。

    SerpAPI 的 Image API 上限 500KB；Yandex 与百度虽然更宽松，但统一压一次
    可以减少传输时间，也避免长图把整次搜索拖慢。

    `as_jpeg=True` 用于「要发到 QQ 里的图」：QQ 对 webp 的兼容很差，
    合并转发的图片节点会变成空白，所以这里强制转成 JPEG。
    """
    if not raw:
        return raw, "image/jpeg"
    # 小体积不等于小像素，纯色图能压到几百 KB 却有上亿像素，先读头部拦一次。
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            if _too_large(probe):
                raise ValueError("图片像素过大")
    except ValueError:
        raise
    except Exception:  # noqa: BLE001 - 解不开的图交给下面的分支按原逻辑处理
        pass
    if (
        not as_jpeg
        and len(raw) <= limit
        and _sniff_mime(raw) in {"image/jpeg", "image/png", "image/webp"}
    ):
        return raw, _sniff_mime(raw)

    try:
        with Image.open(io.BytesIO(raw)) as image:
            if _too_large(image):
                raise ValueError("图片像素过大")
            image = ImageOps.exif_transpose(image)
            if image.mode not in ("RGB", "L"):
                image = image.convert("RGB")
            elif image.mode == "L":
                image = image.convert("RGB")
            width, height = image.size
            scale = 1.0
            if max(width, height) > 2048:
                scale = 2048 / max(width, height)
            for _ in range(8):
                target = image
                if scale < 1.0:
                    target = image.resize(
                        (max(1, int(width * scale)), max(1, int(height * scale))),
                        Image.Resampling.LANCZOS,
                    )
                buffer = io.BytesIO()
                target.save(buffer, format="JPEG", quality=88, optimize=True)
                payload = buffer.getvalue()
                if len(payload) <= limit:
                    return payload, "image/jpeg"
                quality = 82
                while quality >= 55:
                    buffer = io.BytesIO()
                    target.save(buffer, format="JPEG", quality=quality, optimize=True)
                    payload = buffer.getvalue()
                    if len(payload) <= limit:
                        return payload, "image/jpeg"
                    quality -= 8
                scale *= 0.8
                if max(width * scale, height * scale) < _MIN_SIDE:
                    break
    except Exception:
        pass

    return raw, _sniff_mime(raw)


def _sniff_mime(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw.startswith(b"GIF8"):
        return "image/gif"
    return "image/jpeg"
