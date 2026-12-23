"""同图多号：X 上几个号发同一张图时，按发帖时间把最早那条标出来。

起因 s-20261215-1143：用户点出 X 上「下载原图再自己发一遍」的搬运帖在
fxtwitter 里跟原创帖一样（reposted_by 是 null），接口层面能分先后的只剩
created_at。这里守三件事：① 至少两个不同账号才比；② 指纹对得上（match）
的帖子才进池；③ 拿不到时间就不标，不改判定。
"""

from __future__ import annotations

import asyncio
import logging
import types
import unittest
from unittest import mock

from test_plugin_import import import_plugin


def _plugin():
    module = import_plugin()
    plugin = object.__new__(module.ImageSearcherPlugin)
    plugin._ctx = types.SimpleNamespace(logger=logging.getLogger("test"))
    config = mock.Mock()
    config.plugin.verbose_log = False
    plugin._plugin_config_instance = config
    try:
        plugin.config = config
    except AttributeError:
        pass
    return module, plugin


def _x_post(module, handle, tweet_id, *, distance=0, status="match", note=""):
    return module.Candidate(
        engine="lens",
        url=f"https://x.com/{handle}/status/{tweet_id}",
        platform="x.com",
        handle=handle,
        status=status,
        distance=distance,
        note=note,
    )


class OrderSameImageXPostsTest(unittest.TestCase):
    STAMPS = {
        "white": "Fri Sep 30 15:47:00 +0000 2026",
        "witch": "Fri Oct 16 12:58:55 +0000 2026",
        "xing": "Sat Nov 14 14:36:00 +0000 2026",
    }

    def _run(self, posts, stamps=None):
        module, plugin = _plugin()
        stamps = self.STAMPS if stamps is None else stamps
        fetched: list[str] = []

        async def fetch(self, ref):
            fetched.append(ref)
            for handle, raw in stamps.items():
                if f"/{handle}/" in ref:
                    return types.SimpleNamespace(created_at=raw)
            return types.SimpleNamespace(created_at="")

        logs: list[tuple] = []
        with mock.patch.object(
            module.ImageSearcherPlugin, "_vlog", lambda *args, **kwargs: logs.append(args)
        ), mock.patch.object(module.ImageSearcherPlugin, "_fetch_tweet", fetch):
            asyncio.run(plugin._order_same_image_x_posts(posts))
        return posts, logs, fetched

    def test_earliest_flagged_and_later_marked_repost(self) -> None:
        """拿 1143 那单的三条真实时间：white 9-30 最早，Witch 和行觞都更晚。"""
        module, _plugin_obj = _plugin()
        white = _x_post(module, "ysb0526K", "2105323638505574585", note="原注")
        witch = _x_post(module, "witchrosemary", "2106000000000000001")
        xing = _x_post(module, "_XingShang_", "2123753441646500001", distance=2)
        # 故意把最早那条放最后：结果不能靠列表顺序
        stamps = {
            "ysb0526K": "Fri Sep 30 15:47:00 +0000 2026",
            "witchrosemary": "Fri Oct 16 12:58:55 +0000 2026",
            "_XingShang_": "Sat Nov 14 14:36:00 +0000 2026",
        }
        posts, logs, _fetched = self._run([witch, xing, white], stamps=stamps)

        self.assertTrue(white.earliest)
        self.assertFalse(witch.earliest)
        self.assertFalse(xing.earliest)

        self.assertEqual(white.posted_at, "2026-09-30 15:47 UTC")
        self.assertEqual(witch.posted_at, "2026-10-16 12:58 UTC")
        self.assertEqual(xing.posted_at, "2026-11-14 14:36 UTC")

        self.assertEqual(white.note, "原注；同图多号里最早发布（2026-09-30 15:47 UTC）")
        self.assertIn("比 @ysb0526K 晚 15.9 天", witch.note)
        self.assertIn("疑似重发", witch.note)
        self.assertIn("比 @ysb0526K 晚 45.0 天", xing.note)
        self.assertIn("疑似重发", xing.note)
        self.assertEqual(len(logs), 1)
        self.assertIn("同图多号", logs[0][1])

    def test_single_handle_is_not_compared(self) -> None:
        """只有一个号时不花请求去拉时间。"""
        module, _ = _plugin()
        only = _x_post(module, "ysb0526K", "2105323638505574585", note="原注")
        posts, logs, fetched = self._run([only])
        self.assertFalse(only.earliest)
        self.assertEqual(only.note, "原注")
        self.assertEqual(fetched, [])
        self.assertEqual(logs, [])

    def test_two_posts_same_handle_are_not_compared(self) -> None:
        module, _ = _plugin()
        a = _x_post(module, "ysb0526K", "2105323638505574585")
        b = _x_post(module, "YSB0526K", "2105323638505574586")
        self._run([a, b])
        self.assertFalse(a.earliest)
        self.assertFalse(b.earliest)

    def test_non_match_candidates_are_ignored(self) -> None:
        """指纹没对上的（suspect 等）不进池，也不因为它时间早就被标。"""
        module, _ = _plugin()
        white = _x_post(module, "ysb0526K", "2105323638505574585")
        suspect = _x_post(
            module, "other", "2105323638505574586", status="suspect", note="线索"
        )
        self._run([white, suspect])
        self.assertFalse(white.earliest)
        self.assertEqual(suspect.note, "线索")
        self.assertEqual(suspect.posted_at, "")

    def test_lookup_failure_leaves_posts_untouched(self) -> None:
        module, plugin = _plugin()
        white = _x_post(module, "ysb0526K", "2105323638505574585", note="原注")
        witch = _x_post(module, "witchrosemary", "2106000000000000001")

        async def broken(self, ref):
            raise RuntimeError("fxtwitter 挂了")

        with mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None), mock.patch.object(
            module.ImageSearcherPlugin, "_fetch_tweet", broken
        ):
            asyncio.run(plugin._order_same_image_x_posts([white, witch]))

        self.assertFalse(white.earliest)
        self.assertFalse(witch.earliest)
        self.assertEqual(white.note, "原注")
        self.assertEqual(witch.note, "")

    def test_one_known_time_is_not_enough(self) -> None:
        """只有一条拿到时间：分不出先后，就都不标。"""
        module, _ = _plugin()
        white = _x_post(module, "ysb0526K", "2105323638505574585", note="原注")
        witch = _x_post(module, "witchrosemary", "2106000000000000001")
        self._run([white, witch], stamps={"white": self.STAMPS["white"], "witch": ""})
        self.assertFalse(white.earliest)
        self.assertFalse(witch.earliest)
        self.assertEqual(white.posted_at, "")
        self.assertEqual(white.note, "原注")

    def test_identical_timestamps_are_not_flagged(self) -> None:
        module, _ = _plugin()
        a = _x_post(module, "a", "2105323638505574585")
        b = _x_post(module, "b", "2105323638505574586")
        stamp = "Fri Oct 16 12:58:55 +0000 2026"
        self._run([a, b], stamps={"a": stamp, "b": stamp})
        self.assertFalse(a.earliest)
        self.assertFalse(b.earliest)
        self.assertEqual(a.posted_at, "")


class PickBestEarliestTest(unittest.TestCase):
    """`_pick_best`：同图多号里最早那条优先，但距离仍然排第一。"""

    def test_earliest_wins_among_same_image_x_posts(self) -> None:
        module = import_plugin()
        later = _x_post(module, "witchrosemary", "2106000000000000001", distance=3)
        early = _x_post(module, "ysb0526K", "2105323638505574585", distance=3)
        early.earliest = True
        # 不靠列表顺序：最早那条放后面也照样选它
        self.assertIs(module.ImageSearcherPlugin._pick_best([later, early]), early)

    def test_distance_still_beats_earliest(self) -> None:
        module = import_plugin()
        far = _x_post(module, "ysb0526K", "2105323638505574585", distance=6)
        far.earliest = True
        near = _x_post(module, "witchrosemary", "2106000000000000001", distance=2)
        self.assertIs(module.ImageSearcherPlugin._pick_best([far, near]), near)

    def test_without_earliest_keeps_old_order(self) -> None:
        module = import_plugin()
        first = _x_post(module, "a", "2105323638505574585", distance=3)
        second = _x_post(module, "b", "2105323638505574586", distance=3)
        self.assertIs(module.ImageSearcherPlugin._pick_best([first, second]), first)
