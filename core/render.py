"""把一段结果文本渲染成图片。

为什么要这个：合并转发卡片在群里偶发整条不画（客户端只留一个 [聊天记录] 空壳，
宿主只能拿到一个 bool，既预知不了也补救不了），而普通图文消息没这个毛病。
把结论画成一张图再发，等于把「文字」也变成「图片」，绕开文字侧的所有坑。

几条硬要求：
- **中文必须能看**：优先用 Windows 自带的微软雅黑，Linux 上退到 Noto CJK；
  一个中文字体都找不到时返回 None，让调用方退回纯文字，别画一堆方块出去。
- **emoji 要彩色**：正文里的 🔍👤🔗 是结果的一部分，微软雅黑画不出来，
  逐字符切到 Segoe UI Emoji（``embedded_color=True``）。
- **宽度固定、高度跟着内容走**：群里看图是按宽度铺满的，宽度固定才好读；
  但高度超过 QQ 的上限（约 1 万像素）会整张缩成一条，所以超了要截断。
"""

from __future__ import annotations

import io
import os

CARD_WIDTH = 900
PADDING = 36
FONT_SIZE = 27
EMOJI_SIZE = 26
LINE_HEIGHT = 46
MAX_HEIGHT = 12000

BACKGROUND = (255, 255, 255)
COLOR = (31, 35, 41)
COLOR_DIM = (134, 144, 156)
SEPARATOR = (229, 230, 235)

# 中文正文字体：Windows 优先，其次 Linux 常见路径。
_CN_FONTS = (
    ("msyh.ttc",),
    ("msyhbd.ttc",),
    ("simhei.ttf",),
    ("NotoSansCJK-Regular.ttc",),
    ("NotoSansCJKsc-Regular.otf",),
    ("wqy-microhei.ttc",),
    ("DroidSansFallback.ttf",),
)
_CN_DIRS = (
    ("WINDIR", "Fonts"),
    ("LOCALAPPDATA", "Microsoft", "Windows", "Fonts"),
)
_CN_ABS_DIRS = (
    "/usr/share/fonts/opentype/noto",
    "/usr/share/fonts/truetype/noto",
    "/usr/share/fonts/truetype/wqy",
    "/usr/share/fonts/truetype/droid",
)
_EMOJI_FONTS = (("seguiemj.ttf",),)
_EMOJI_ABS = (
    "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
    "/usr/share/fonts/truetype/ancient-scripts/Symbola_hint.ttf",
)

# 常见 emoji 区段。只用来决定「这个字符切到 emoji 字体画」，判断粗一点没关系，
# 判错的代价是某个符号换了字体，不是崩掉。
_EMOJI_RANGES = (
    (0x2190, 0x21FF),
    (0x2300, 0x23FF),
    (0x25A0, 0x25FF),
    (0x2600, 0x27BF),
    (0x2B00, 0x2BFF),
    (0xFE00, 0xFE0F),
    (0x1F000, 0x1FAFF),
)


def _is_emoji(char: str) -> bool:
    code = ord(char)
    return any(low <= code <= high for low, high in _EMOJI_RANGES)


def _font_paths(names: tuple[tuple[str, ...], ...], abs_dirs: tuple[str, ...]) -> list[str]:
    """候选字体路径：先拼 Windows 环境变量，再加上硬编码的 Linux 目录。"""
    found: list[str] = []
    for parts in names:
        for env in _CN_DIRS:
            root = os.environ.get(env[0])
            if not root:
                continue
            path = os.path.join(root, *env[1:], *parts)
            if os.path.exists(path):
                found.append(path)
    for directory in abs_dirs:
        for parts in names:
            path = os.path.join(directory, *parts)
            if os.path.exists(path):
                found.append(path)
    return found


def load_fonts():
    """返回 (正文字体, emoji 字体)；找不到中文字体时返回 (None, None)。"""
    from PIL import ImageFont

    for path in _font_paths(_CN_FONTS, _CN_ABS_DIRS):
        try:
            return (
                ImageFont.truetype(path, FONT_SIZE),
                _load_emoji(ImageFont, path),
            )
        except Exception:  # noqa: BLE001 - 换下一个候选
            continue
    return None, None


def _load_emoji(ImageFont, cn_path: str):
    candidates = _font_paths(_EMOJI_FONTS, _EMOJI_ABS)
    if not candidates:
        return None
    for path in candidates:
        if os.path.abspath(path) == os.path.abspath(cn_path):
            continue
        try:
            return ImageFont.truetype(path, EMOJI_SIZE)
        except Exception:  # noqa: BLE001
            continue
    return None


def _tokenize(line: str) -> list[list[tuple[str, bool]]]:
    """切成「排到一起才有意义」的小块。

    连续的非中西文标点字符算一块（``bbs.nga.cn``、``https://x.com/a``、``20261210``
    都不拆开），中文按单字成块，空格和中文标点各成一块。这样折行时英文单词和
    网址不会被从中间劈开——原来的实现只在中文标点上留断点，``bbs.nga.cn`` 就被
    劈成了 ``bbs.`` 和 ``nga.cn`` 两截。
    """
    chunks: list[list[tuple[str, bool]]] = []
    buffer: list[tuple[str, bool]] = []

    def flush() -> None:
        nonlocal buffer
        if buffer:
            chunks.append(buffer)
            buffer = []

    for char in line:
        emoji = _is_emoji(char)
        # 空格之外的所有 ASCII 字符算一块：URL 里的 ? = & / 都在这一块里，
        # 拆开它反而把网址切得没法复制。
        wordish = char.isascii() and not char.isspace()
        if wordish:
            buffer.append((char, False))
            continue
        flush()
        chunks.append([(char, emoji)])
    flush()
    return chunks


def wrap_lines(text: str, font, emoji_font, max_width: int) -> list[list[tuple[str, bool]]]:
    """按像素宽度折行，返回每一行的 [(字符, 是否 emoji)]。

    贪心排块：一块放不下就整体换行；单块本身比一行还宽（超长网址）时才逐字硬切。
    行首的空格丢掉，行尾的空格也丢掉，否则图里会出现诡异的缩进。
    """
    from PIL import Image, ImageDraw

    ruler = ImageDraw.Draw(Image.new("RGB", (1, 1), BACKGROUND))

    def measure(chunk: list[tuple[str, bool]]) -> float:
        return sum(
            ruler.textlength(char, font=emoji_font if emoji and emoji_font else font)
            for char, emoji in chunk
        )

    lines: list[list[tuple[str, bool]]] = []
    for raw in str(text or "").split("\n"):
        if not raw.strip():
            lines.append([])
            continue
        current: list[tuple[str, bool]] = []
        width = 0.0
        for chunk in _tokenize(raw.rstrip()):
            size = measure(chunk)
            if width + size > max_width and current:
                lines.append(current)
                current, width = [], 0.0
            if size > max_width:
                # 单块超宽（一整个长网址）：硬切，否则会溢出画布。
                piece: list[tuple[str, bool]] = []
                piece_width = 0.0
                for char, emoji in chunk:
                    step = ruler.textlength(char, font=emoji_font if emoji and emoji_font else font)
                    if piece_width + step > max_width and piece:
                        lines.append(piece)
                        piece, piece_width = [], 0.0
                    piece.append((char, emoji))
                    piece_width += step
                current, width = piece, piece_width
                continue
            current.extend(chunk)
            width += size
        lines.append(current)

    # 中文排版禁则：行首不能出现句读标点。折行后把上一行的最后一个字挪下来，
    # 否则会出现「悬」换行「，公开索引」这种行首逗号。
    no_line_start = "，。、；：？！）】」』%,.;:!?)"
    for index in range(1, len(lines)):
        if lines[index] and lines[index][0][0] in no_line_start and len(lines[index - 1]) > 1:
            lines[index].insert(0, lines[index - 1].pop())
    return lines


def _height(lines: int) -> int:
    return PADDING * 2 + max(1, lines) * LINE_HEIGHT


def primary_text(text: str) -> str:
    """长图放不下时截断用的短文本：保留前若干行，末尾补一句引导。"""
    rows = [row for row in str(text or "").split("\n") if row.strip()]
    if len(rows) <= 40:
        return str(text or "")
    return "\n".join(rows[:40]) + "\n…（后面还有，回「更多」看完整结果）"


def render_card(text: str) -> bytes | None:
    """把结果文本画成 JPEG；字体不可用时返回 None。

    输出用 JPEG 而不是 PNG：QQ 对图片节点有大小限制，一张 900 宽、几百行的
    PNG 轻松上 200~400KB，走宿主的 hybrid 发送会直接返回 False（12-10 那次
    「结果长图已发送 … 成功=False」就是这个），而同等内容的 JPEG 只有 1/4 大小。
    ``subsampling=0`` 保文字边缘，别让中文发虚。
    """
    try:
        from PIL import Image, ImageDraw
    except Exception:  # noqa: BLE001 - Pillow 装不上就退回文字
        return None

    font, emoji_font = load_fonts()
    if font is None:
        return None

    max_width = CARD_WIDTH - PADDING * 2
    lines = wrap_lines(primary_text(text), font, emoji_font, max_width)

    max_lines = max(1, (MAX_HEIGHT - PADDING * 2) // LINE_HEIGHT)
    truncated = len(lines) > max_lines
    if truncated:
        lines = lines[: max_lines - 1]
        lines.append([("…", False)])

    canvas = Image.new("RGB", (CARD_WIDTH, min(MAX_HEIGHT, _height(len(lines)))), BACKGROUND)
    draw = ImageDraw.Draw(canvas)

    y = PADDING
    for row in lines:
        if not row:
            y += LINE_HEIGHT
            continue
        x = PADDING
        for char, emoji in row:
            if emoji:
                draw.text((x, y), char, font=emoji_font, embedded_color=True)
                x += draw.textlength(char, font=emoji_font)
            else:
                draw.text((x, y), char, font=font, fill=COLOR)
                x += draw.textlength(char, font=font)
        y += LINE_HEIGHT

    buffer = io.BytesIO()
    canvas.save(buffer, format="JPEG", quality=90, optimize=True, subsampling=0)
    return buffer.getvalue()
