"""结果长图的渲染。

起因是 12-10 那单：群里那张合并转发只剩一个 [聊天记录] 空壳，客户端点开是空的，
而同一套内容用图片发就一点问题没有。所以把结论画成图这件事本身要能测——
尤其是「服务器上一个中文字体都没有」这种情况，得老老实实退回文字，不能画一堆方块。
"""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import render  # noqa: E402

JPEG_MAGIC = b"\xff\xd8\xff"
SAMPLE = "\n".join(
    [
        "🔍 盆地找鸡结果",
        "⚠️ 未找到可靠出处",
        "已比对 65 条候选，最近的一条指纹距离 10，但那条不能当原帖。",
        "👉 最接近的一条（bbs.nga.cn，指纹距离 10）",
        "https://bbs.nga.cn/read.php?tid=48070664",
        "可以点开评论找找看",
    ]
)


class RenderCardTest(unittest.TestCase):
    def test_returns_jpeg(self) -> None:
        """输出 JPEG 不是 PNG：QQ 的图片节点对体积敏感，PNG 长图会被宿主判失败。"""
        data = render.render_card(SAMPLE)
        self.assertIsNotNone(data)
        self.assertTrue(data.startswith(JPEG_MAGIC))
        from PIL import Image

        image = Image.open(io.BytesIO(data))
        self.assertEqual(image.width, render.CARD_WIDTH)
        self.assertLessEqual(image.height, render.MAX_HEIGHT)

    def test_width_fixed_height_grows_with_text(self) -> None:
        from PIL import Image

        short = Image.open(io.BytesIO(render.render_card("一行字")))
        long = Image.open(io.BytesIO(render.render_card("\n".join(["一行字"] * 12))))
        self.assertEqual(short.width, long.width)
        self.assertGreater(long.height, short.height)

    def test_missing_font_returns_none(self) -> None:
        """没有中文字体时必须返回 None，让调用方退回纯文字。"""
        with mock.patch.object(render, "load_fonts", return_value=(None, None)):
            self.assertIsNone(render.render_card(SAMPLE))

    def test_empty_text_still_renders(self) -> None:
        data = render.render_card("")
        self.assertIsNotNone(data)
        self.assertTrue(data.startswith(JPEG_MAGIC))

    def test_emoji_does_not_crash(self) -> None:
        for text in ("🔍👤🆔🐦", "🔗 https://x.com/a", "⚠️ 注意", "正常中文 🧠 理由"):
            with self.subTest(text=text):
                data = render.render_card(text)
                self.assertIsNotNone(data)

    def test_long_text_is_truncated(self) -> None:
        """超过 QQ 能显示的高度就截断，并明确写一句后面还有。"""
        data = render.render_card("\n".join(f"第 {index} 行内容" for index in range(400)))
        from PIL import Image

        image = Image.open(io.BytesIO(data))
        self.assertLessEqual(image.height, render.MAX_HEIGHT)


class WrapLinesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.font, cls.emoji_font = render.load_fonts()
        if cls.font is None:
            raise unittest.SkipTest("这台机器没有中文字体")

    def _lines(self, text: str, width: int = 700) -> list[str]:
        rows = render.wrap_lines(text, self.font, self.emoji_font, width)
        return ["".join(char for char, _ in row) for row in rows]

    def test_url_stays_in_one_piece(self) -> None:
        """网址不能被从中间劈开：原来会在 ``bbs.`` 处断行，复制出来是两截。"""
        url = "https://bbs.nga.cn/read.php?tid=48070664"
        rows = self._lines(f"最接近的一条在这：{url} 点进去看看")
        self.assertTrue(any(url in row for row in rows), rows)

    def test_no_punctuation_at_line_start(self) -> None:
        """中文禁则：折行后行首不能是逗号句号。"""
        text = "公开索引里没有原帖，换引擎也一样，这类图通常只在订阅里，公开索引没有原帖，"
        rows = self._lines(text, width=200)
        for row in rows[1:]:
            self.assertNotIn(row[:1], "，。、；：？！）】」』", rows)

    def test_blank_line_preserved(self) -> None:
        rows = self._lines("第一段\n\n第二段")
        self.assertIn("", rows)

    def test_paragraph_wraps_by_width(self) -> None:
        rows = self._lines("中" * 200, width=300)
        self.assertGreater(len(rows), 3)


if __name__ == "__main__":
    unittest.main()
