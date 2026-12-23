"""插件本体至少得能导入。

这一步是给「测试全绿但插件根本加载不起来」兜底的：0.7.76 上线时
``plugin.py`` 里有个方法定义被挤成一行（``def …:        \"\"\"…``），
core 的 504 项测试一个都不碰 plugin.py，全过了，可插件在服务器上直接
`unexpected indent` 起不来。所以这里按包名导入一次，语法或缩进有问题当场报。
"""

from __future__ import annotations

import asyncio
import base64
import importlib
import logging
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def import_plugin():
    """plugin.py 用的是包内相对导入，必须挂在包名下面导入。"""
    if "isplug" not in sys.modules:
        package = types.ModuleType("isplug")
        package.__path__ = [str(ROOT)]
        sys.modules["isplug"] = package
    return importlib.import_module("isplug.plugin")


def store_with(tasks: dict):
    """造一个装着这些任务的 TaskStore（不落盘，只当内存表用）。"""
    import tempfile

    from core.tasks import TaskStore

    store = TaskStore(tempfile.mkdtemp(prefix="isplug-"), ttl_seconds=86400)
    for task in tasks.values() if isinstance(tasks, dict) else tasks:
        store._tasks[task.task_id] = task
    return store


class PluginImportTest(unittest.TestCase):
    def test_imports_and_exposes_plugin_class(self) -> None:
        module = import_plugin()
        self.assertTrue(hasattr(module, "ImageSearcherPlugin"))

    def test_sauce_default_threshold_matches_drawing_route(self) -> None:
        """SauceNAO 的命中阈值要和插画阈值一致：低于 75% 既不算插画也不算命中。

        s-20261111-1403-e15a 那条 62.6% 就是两个阈值打架的产物——不够插画、
        又被当照片命中，结论给出一张相似但不相干的图。
        """
        module = import_plugin()
        self.assertEqual(module.SauceNaoConfig().min_similarity, 75)

    def test_serper_is_its_own_section(self) -> None:
        """Serper 单独一节、单独开关，key 不跟 SerpAPI 混在一起。

        两家的 key 长度都不一样（Serper 40 位、SerpAPI 64 位），混进 Lens 那一栏
        会互相报 401；额度算法也不同，Serper 是预付总量、用完不按月刷新。
        """
        module = import_plugin()
        config = module.SerperConfig()
        self.assertTrue(config.enabled)
        self.assertTrue(config.lens_fallback)
        self.assertTrue(config.upload)
        self.assertEqual(config.keys, [])
        self.assertIn("serper", module.ImageSearcherConfig.model_fields)

    def test_watermark_following_defaults_on(self) -> None:
        """水印号的关注列表里找小号，默认开。"""
        module = import_plugin()
        self.assertTrue(module.VisionConfig().watermark_following)

    def test_name_core_strips_punctuation(self) -> None:
        module = import_plugin()
        self.assertEqual(module.ImageSearcherPlugin._name_core("NENE・890"), "nene890")
        self.assertEqual(module.ImageSearcherPlugin._name_core("  "), "")

    def test_hunts_alt_account_in_following(self) -> None:
        """s-20261112-1030-176c：水印号 @NERUchi890 本人没发这张，小号挂在她的关注里。

        她只关注 5 个人，其中 @oharapekopeko 挂的是同一个 patreon.com/NENE318，
        也发的正是这张（距离 0）。这条要能顺着关注列表摸过去，并且只翻筛出来的
        那几个号，别人不翻。
        """
        import asyncio
        from unittest import mock

        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)

        async def following(self, handle):
            return [
                {
                    "screen_name": "oharapekopeko",
                    "name": "ne",
                    "website": {"url": "https://www.patreon.com/NENE318"},
                },
                {"screen_name": "stranger", "name": "other", "website": {"url": "https://example.com/z"}},
                {"screen_name": "NERUchi890", "name": "NENE", "website": {}},
            ]

        async def profile(self, handle):
            return {"name": "NENE", "website": {"url": "https://www.patreon.com/NENE318"}}

        scanned: list[str] = []

        async def media(self, handle, upload):
            scanned.append(handle)
            if handle == "oharapekopeko":
                return {"url": "https://x.com/oharapekopeko/status/2120454779109519482", "distance": 0}
            return None

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_following_accounts", following),
            mock.patch.object(module.ImageSearcherPlugin, "_profile", profile),
            mock.patch.object(module.ImageSearcherPlugin, "_media_lookup", media),
        ):
            found = asyncio.run(plugin._hunt_following_account("NERUchi890", b"x"))

        self.assertIsNotNone(found)
        self.assertEqual(found["handle"], "oharapekopeko")
        self.assertEqual(found["distance"], 0)
        # 无关的人不能翻，自己也不翻
        self.assertEqual(scanned, ["oharapekopeko"])

    def test_hunts_alt_account_by_similar_name_without_links(self) -> None:
        """外链对不上时按昵称同词根兜底：NENE 与 ne 算同一个词根。"""
        import asyncio
        from unittest import mock

        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)

        async def following(self, handle):
            return [
                {"screen_name": "somebody", "name": "ne", "website": {}},
                {"screen_name": "unrelated", "name": "totally different", "website": {}},
            ]

        async def profile(self, handle):
            return {"name": "NENE", "website": {}}

        async def media(self, handle, upload):
            return {"url": f"https://x.com/{handle}/status/1", "distance": 3}

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_following_accounts", following),
            mock.patch.object(module.ImageSearcherPlugin, "_profile", profile),
            mock.patch.object(module.ImageSearcherPlugin, "_media_lookup", media),
        ):
            found = asyncio.run(plugin._hunt_following_account("NERUchi890", b"x"))

        self.assertIsNotNone(found)
        self.assertEqual(found["handle"], "somebody")

    def test_following_hunt_off_when_switch_closed(self) -> None:
        """开关关掉时一次关注列表都不拉。"""
        import asyncio
        from unittest import mock

        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)

        called: list[str] = []

        async def following(self, handle):
            called.append(handle)
            return []

        vision_info = {}
        results = [{"state": "ok", "handle": "NERUchi890", "post": ""}]
        config = mock.Mock()
        config.vision.watermark_following = False

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_following_accounts", following),
            mock.patch.object(
                module.ImageSearcherPlugin,
                "config",
                new_callable=mock.PropertyMock,
                return_value=config,
            ),
        ):
            asyncio.run(plugin._follow_up_following(vision_info, results, b"x"))

        self.assertEqual(called, [])
        self.assertEqual(vision_info, {})

    def test_account_mentioned_prefers_the_handle_in_candidates(self) -> None:
        """176c 那单视觉读到两个真号，只有 neruchi890 出现在搬运站标题里。"""
        from types import SimpleNamespace

        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)

        ordered = [
            SimpleNamespace(
                url="https://fapello.com/video/anime-cosplay/30750978/nenechi890-neruchi890/",
                title="",
            ),
            SimpleNamespace(url="https://leakgallery.com/nene/13052904", title="Nene Exclusive"),
        ]
        self.assertTrue(plugin._account_mentioned("neruchi890", ordered))
        self.assertFalse(plugin._account_mentioned("PINKYKISS", ordered))
        # 太短的名字不作数，免得两三个字母到处都能撞上
        self.assertFalse(plugin._account_mentioned("ne", ordered))

    def test_watermark_reread_defaults_on(self) -> None:
        """「原图再读一次水印」是独立开关，默认开。

        s-20261111-1403-e15a 那单图上写着 KWATERIN，前两条读水印的线都没落到，
        这道兜底本该救回来，却因为开关藏在「拼图读到东西」的分支里被一起跳过。
        """
        module = import_plugin()
        self.assertTrue(module.VisionConfig().watermark_reread)

    def test_should_reread_watermark_when_composite_read_nothing(self) -> None:
        """拼图一个字都没读出来时，兜底重读照样要跑——这就是 1403 那单的翻车点。"""
        module = import_plugin()
        self.assertTrue(
            module.ImageSearcherPlugin._should_reread_watermark(
                vision_enabled=True,
                reread_enabled=True,
                had_best=False,
                watermark_post="",
                grok_post="",
            )
        )

    def test_should_reread_watermark_skips_when_watermark_already_landed(self) -> None:
        """水印号已经翻到本人发的帖子，就不必再多花一次视觉调用。"""
        module = import_plugin()
        self.assertFalse(
            module.ImageSearcherPlugin._should_reread_watermark(
                vision_enabled=True,
                reread_enabled=True,
                had_best=False,
                watermark_post="https://x.com/kwaterin/status/1",
                grok_post="",
            )
        )

    def test_should_reread_watermark_skips_when_grok_already_landed(self) -> None:
        """Grok 已经给出帖子地址，同样收工。"""
        module = import_plugin()
        self.assertFalse(
            module.ImageSearcherPlugin._should_reread_watermark(
                vision_enabled=True,
                reread_enabled=True,
                had_best=False,
                watermark_post="",
                grok_post="https://x.com/kwaterin/status/1",
            )
        )

    def test_should_reread_watermark_skips_when_hit_or_switched_off(self) -> None:
        """有结论就不兜底；开关关掉也不兜底。"""
        module = import_plugin()
        cases = [
            dict(vision_enabled=True, reread_enabled=True, had_best=True),
            dict(vision_enabled=True, reread_enabled=False, had_best=False),
            dict(vision_enabled=False, reread_enabled=True, had_best=False),
        ]
        for case in cases:
            with self.subTest(**case):
                self.assertFalse(
                    module.ImageSearcherPlugin._should_reread_watermark(
                        watermark_post="",
                        grok_post="",
                        **case,
                    )
                )

    def test_watermark_tiles_defaults_off(self) -> None:
        """切块读默认关：六块要四十秒，还最容易读出假号。

        实测 s-20261112-0858-c44f 那单切块读出 MURUA／MIRUI／idcNothinglose
        三个号，一个都没核上，却花了 50 秒；整图那边早就读到了真号。
        """
        module = import_plugin()
        self.assertFalse(module.VisionConfig().watermark_tiles)

    def test_signature_hunt_defaults_on(self) -> None:
        """标题署名反查是独立开关，默认开。"""
        module = import_plugin()
        self.assertTrue(module.VisionConfig().signature_hunt)

    def test_should_reread_watermark_on_repost_page_without_account(self) -> None:
        """命中的是搬运页、又没给出账号时，重读这道也要跑。

        s-20261112-0752-4fdf：命中的是 reddit 转载帖，has_best 为真，旧条件直接
        跳过重读，而图上写着 @kuru_xox。
        """
        module = import_plugin()
        self.assertTrue(
            module.ImageSearcherPlugin._should_reread_watermark(
                vision_enabled=True,
                reread_enabled=True,
                had_best=True,
                repost_unresolved=True,
                watermark_post="",
                grok_post="",
            )
        )

    def test_should_reread_watermark_skips_repost_page_that_already_landed(self) -> None:
        """搬运页那条已经核到本人帖子，就别再读一遍。"""
        module = import_plugin()
        self.assertFalse(
            module.ImageSearcherPlugin._should_reread_watermark(
                vision_enabled=True,
                reread_enabled=True,
                had_best=True,
                repost_unresolved=True,
                watermark_post="https://x.com/kuru_xox/status/1",
                grok_post="",
            )
        )

    def test_deep_trace_defaults_on(self) -> None:
        """追查模式（读候选图的水印）是独立开关，默认开。"""
        module = import_plugin()
        self.assertTrue(module.VisionConfig().deep_trace)

    def test_watermark_hit_beats_vision_guess(self) -> None:
        """水印核到本人发过这张图时，视觉猜的那个号要让位。

        s-20261112-0950-af18：水印那条距离 0（@idtNothinglose 自己发的），视觉
        挑的 @ayawan1012 距离 22，原来水印被「已有结论」挡住，一条回复里两个账号。
        """
        module = import_plugin()
        plugin = module.ImageSearcherPlugin.__new__(module.ImageSearcherPlugin)
        plugin._ctx = types.SimpleNamespace(logger=logging.getLogger("test"))
        guess = module.Candidate(
            engine="lens",
            url="https://x.com/ayawan1012/status/1",
            platform="X (Twitter)",
            handle="@ayawan1012",
            name="Aya Wan",
            distance=22,
            status="vision",
        )
        info = {
            "watermark_post": "https://x.com/idtNothinglose/status/2120509160668409975",
            "watermark_handle": "idtNothinglose",
            "watermark_name": "Reng",
            "watermark_distance": 0,
        }
        promoted = plugin._promote_watermark_hit(guess, info)
        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.handle, "@idtNothinglose")
        self.assertEqual(promoted.distance, 0)

    def test_watermark_hit_keeps_confirmed_match(self) -> None:
        """已经是指纹对上、又落到账号上的帖子不被水印顶掉。"""
        module = import_plugin()
        plugin = module.ImageSearcherPlugin.__new__(module.ImageSearcherPlugin)
        plugin._ctx = types.SimpleNamespace(logger=logging.getLogger("test"))
        solid = module.Candidate(
            engine="lens",
            url="https://x.com/someone/status/2",
            platform="X (Twitter)",
            handle="@someone",
            name="某人",
            distance=3,
            status="match",
        )
        info = {
            "watermark_post": "https://x.com/other/status/9",
            "watermark_handle": "other",
            "watermark_distance": 0,
        }
        kept = plugin._promote_watermark_hit(solid, info)
        self.assertEqual(kept.handle, "@someone")

    def test_id_name_search_defaults_on(self) -> None:
        """按 id= 的名字查各平台是独立开关，默认开。"""
        module = import_plugin()
        self.assertTrue(module.VisionConfig().id_name_search)

    def test_id_name_runs_when_vision_picked_someone(self) -> None:
        """视觉已经给了「同一个人」时，id= 那一步仍要跑。

        s-20261112-0925-cad4：视觉命中 1 条、结论落到微博 UID，而图上写着
        id=NaohingLace，那一步因为「已经有结论」被整条跳过。
        """
        module = import_plugin()
        decide = module.ImageSearcherPlugin._should_search_id_name
        self.assertTrue(
            decide(
                enabled=True,
                has_upload=True,
                names=["NaohingLace"],
                watermark_post="",
                best_status="vision",
                best_is_x=False,
            )
        )

    def test_id_name_skipped_when_watermark_already_verified(self) -> None:
        module = import_plugin()
        decide = module.ImageSearcherPlugin._should_search_id_name
        self.assertFalse(
            decide(
                enabled=True,
                has_upload=True,
                names=["NaohingLace"],
                watermark_post="https://x.com/someone/status/1",
                best_status="vision",
                best_is_x=False,
            )
        )
        # 结论已经是指纹对上的 X 帖，也不用再查。
        self.assertFalse(
            decide(
                enabled=True,
                has_upload=True,
                names=["NaohingLace"],
                watermark_post="",
                best_status="match",
                best_is_x=True,
            )
        )
        # 开关关掉、没有名字、没有图，都不跑。
        self.assertFalse(
            decide(
                enabled=False,
                has_upload=True,
                names=["NaohingLace"],
                watermark_post="",
                best_status="",
                best_is_x=False,
            )
        )
        self.assertFalse(
            decide(
                enabled=True,
                has_upload=True,
                names=[],
                watermark_post="",
                best_status="",
                best_is_x=False,
            )
        )

    def test_watermark_reread_runs_before_id_name(self) -> None:
        """先读水印（含候选图与切块），再拿 id= 的名字去各平台。

        顺序反了的话，水印还没读出来就没有名字可查。
        """
        module = import_plugin()
        source = Path(module.__file__).read_text(encoding="utf-8")
        reread = source.index("await self._reread_watermark(")
        hunt = source.index("await self._hunt_from_id_name(")
        self.assertLess(reread, hunt)

    def test_watermark_candidates_prefers_closest_images(self) -> None:
        """按指纹距离挑候选图：判死的、没图链的都不读，越像越先读。

        s-20261112-0752-4fdf：原图没水印，reddit 那张同套图有，得先读它。
        """
        module = import_plugin()
        candidate = module.Candidate
        rows = [
            candidate(
                engine="lens",
                url="https://example.com/1",
                image_url="https://img/1.jpg",
                status="mismatch",
                distance=0,
            ),
            candidate(
                engine="lens",
                url="https://example.com/2",
                image_url="",
                status="match",
                distance=2,
            ),
            candidate(
                engine="yandex",
                url="https://example.com/3",
                image_url="https://img/3.jpg",
                status="match",
                distance=5,
            ),
            candidate(
                engine="yandex",
                url="https://example.com/4",
                image_url="https://img/4.jpg",
                status="suspect",
                distance=1,
            ),
            candidate(
                engine="lens",
                url="https://example.com/5",
                image_url="https://img/5.jpg",
                status="suspect",
                distance=40,
            ),
        ]
        picked = module.ImageSearcherPlugin._watermark_candidates(rows)
        self.assertEqual(
            [item.image_url for item in picked],
            ["https://img/4.jpg", "https://img/3.jpg", "https://img/5.jpg"],
        )

    def test_watermark_candidates_without_ordered(self) -> None:
        module = import_plugin()
        self.assertEqual(module.ImageSearcherPlugin._watermark_candidates(None), [])
        self.assertEqual(module.ImageSearcherPlugin._watermark_candidates([]), [])

    def test_pick_best_skips_dead_site(self) -> None:
        """半次元已关站，落在那上面的候选不能当结论（s-20261111-1403-e15a）。"""
        module = import_plugin()
        from core.engines import Candidate

        dead = Candidate(
            engine="saucenao",
            url="https://bcy.net/illust/detail/104171",
            similarity=62.6,
            status="match",
            platform="bcy.net",
            name="肆海",
        )
        live = Candidate(
            engine="saucenao",
            url="https://www.pixiv.net/member_illust.php?mode=medium&illust_id=70349455",
            similarity=62.1,
            status="match",
            platform="pixiv.net",
            name="ばむけろ399",
        )
        for item in (dead, live):
            item.finalize()
        best = module.ImageSearcherPlugin._pick_best([dead, live])
        self.assertIsNotNone(best)
        self.assertEqual(best.url, live.url)
        self.assertIsNone(module.ImageSearcherPlugin._pick_best([dead]))

    def test_repost_handles_include_non_x_candidates(self) -> None:
        """号挂在图集站标题里时也要收：s-20261111-1028-1063 整条线因此没跑。"""
        module = import_plugin()
        from core.engines import Candidate

        class Stub:
            _REPOST_AUTHOR_LIMIT = 2

        ordered = [
            Candidate(
                engine="lens",
                url="https://galleryepic.com/en/cosplay/9768",
                status="match",
                platform="galleryepic.com",
                distance=0,
            ),
            Candidate(
                engine="lens",
                url="https://cosplayrule34.com/us/post/102074",
                status="match",
                platform="cosplayrule34.com",
                distance=0,
                handle="@xidaidai",
            ),
        ]
        handles = module.ImageSearcherPlugin._repost_x_handles(Stub(), ordered, ordered[0])
        self.assertEqual(handles, ["xidaidai"])

    def test_paywall_helpers_wired(self) -> None:
        module = import_plugin()
        plugin_class = module.ImageSearcherPlugin
        self.assertTrue(hasattr(plugin_class, "_track_paywall"))
        self.assertTrue(hasattr(plugin_class, "_patreon_track"))
        self.assertTrue(hasattr(plugin_class, "_fanbox_track"))
        self.assertTrue(hasattr(plugin_class, "_hunt_teaser"))

    def test_watermark_hints_dedupes_and_keeps_primary_first(self) -> None:
        """7496：给标题署名那条线当锚点的，只该是图上真读出来的号。"""
        module = import_plugin()
        hints = module.ImageSearcherPlugin._watermark_hints(
            {
                "watermark_handle": "KUFU_xox",
                "watermark_state": "ok",
                "watermark_user_id": "123",
                "watermark_readings": [
                    {"handle": "kufu_xox", "state": "ok", "user_id": "123"},
                    {"handle": ""},
                    {"handle": "KUFU_xox", "state": "ok"},
                    {"handle": "kuru_xox", "state": "missing"},
                ],
            }
        )
        self.assertEqual([item["handle"] for item in hints], ["kufu_xox", "kuru_xox"])
        self.assertEqual(hints[0]["state"], "ok")
        self.assertEqual(hints[0]["user_id"], "123")
        self.assertEqual(module.ImageSearcherPlugin._watermark_hints(None), [])

    def test_cross_author_takes_over_a_repost_page(self) -> None:
        """1710/1713：认出是谁但没有帖子时，别停在搬运页，也别判成没找到。"""
        module = import_plugin()

        class Quiet:
            def _vlog(self, *args, **kwargs) -> None:
                return None

        repost = module.Candidate(
            engine="lens",
            url="https://www.reddit.com/r/Seia/comments/1xgosaw/seia_cosplay_by_kuru",
            platform="reddit.com",
            name="Seia cosplay by KURU",
            distance=1,
            status="match",
        )
        promoted = module.ImageSearcherPlugin._promote_cross_author(
            Quiet(), repost, {"handle": "kuru_xox", "name": "KURU", "x_name": "クル / KURU"}
        )
        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.engine, "author")
        self.assertEqual(promoted.handle, "@kuru_xox")
        self.assertEqual(promoted.status, "match")
        self.assertIn("已经翻不到", promoted.note)

    def test_cross_author_never_overrides_a_confirmed_post(self) -> None:
        module = import_plugin()

        class Quiet:
            def _vlog(self, *args, **kwargs) -> None:
                return None

        solid = module.Candidate(
            engine="lens",
            url="https://x.com/myao_nyaa_/status/1",
            platform="X (Twitter)",
            handle="@myao_nyaa_",
            distance=0,
            status="match",
        )
        kept = module.ImageSearcherPlugin._promote_cross_author(
            Quiet(), solid, {"handle": "kuru_xox", "name": "KURU"}
        )
        self.assertIs(kept, solid)

    def test_cross_author_ignores_watermark_from_another_picture(self) -> None:
        """4631：候选只是「疑似同一个人」时，它身上的水印不能拿来定作者。

        那单 Lens 给的是一条距离 24 的 reddit 帖（白发带角拿镰刀，别人另一套图），
        上面带微博水印 @Natsuko_夏夏子；插件据此认定作者，既认错了人，还把微博号
        当 X 号去查。
        """
        module = import_plugin()

        class Quiet:
            def _vlog(self, *args, **kwargs) -> None:
                return None

        suspect = module.Candidate(
            engine="lens",
            url="https://www.reddit.com/r/arknights/comments/1bynepe/x",
            platform="reddit.com",
            name="Shining 'Silent Night DN02' cosplay by Natsuko_夏夏子",
            distance=24,
            status="suspect",
        )
        kept = module.ImageSearcherPlugin._promote_cross_author(
            Quiet(),
            suspect,
            {"handle": "natsuko_", "name": "Natsuko_夏夏子", "x_name": "おおらい なつこ"},
        )
        self.assertIs(kept, suspect)

    def test_cross_author_ignores_watermark_with_no_source_at_all(self) -> None:
        module = import_plugin()

        class Quiet:
            def _vlog(self, *args, **kwargs) -> None:
                return None

        self.assertIsNone(
            module.ImageSearcherPlugin._promote_cross_author(
                Quiet(), None, {"handle": "natsuko_", "name": "Natsuko_夏夏子"}
            )
        )


class PlainFirstReplySwitchTest(unittest.TestCase):
    """`plain_first_reply` 开关：关着（默认）走合并转发，打开换成一条普通图文消息。

    合并转发卡片偶发拿不到新的 real_seq，客户端整条不画，插件又补救不了；
    所以留了这个开关让用户在「一定看得见」和「省地方」之间自己选。不管开关
    怎么设，「更多」始终是合并转发。
    """

    def _plugin(self, plain: bool, calls: list[tuple[str, str]]):
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        plugin._self_id = ""
        plugin._tasks = object()

        class Sender:
            async def forward(self, nodes, where):
                calls.append(("forward", where))
                return True

            async def text(self, text, where, **kwargs):
                calls.append(("text", where))
                return True

            async def hybrid(self, segments, where):
                calls.append(("hybrid", where))
                return True

        plugin._ctx = types.SimpleNamespace(logger=logging.getLogger("test"), send=Sender())
        config = mock.Mock()
        config.plugin.plain_first_reply = plain
        # 这个类只测老的两个布尔开关：first_result_mode 留空，走兜底逻辑。
        config.plugin.first_result_mode = ""
        config.plugin.result_card_image = False
        config.plugin.show_reference = True
        config.plugin.nickname = "麦麦寻人"
        config.plugin.task_ttl_minutes = 15
        return module, plugin, config

    def _run(self, *, plain: bool, replay: bool) -> list[tuple[str, str]]:
        import asyncio

        from core.tasks import SearchOutcome, SearchTask

        calls: list[tuple[str, str]] = []
        module, plugin, config = self._plugin(plain, calls)

        async def noop_image(self, task) -> None:
            return None

        async def noop_engine_images(self, task, *, limit, whole) -> None:
            return None

        task = SearchTask(
            task_id="s-test",
            stream_id="g1",
            user_id="u1",
            status="done",
            outcome=SearchOutcome(status="ok", image_b64="IMG"),
        )
        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_ensure_image", noop_image),
            mock.patch.object(module.ImageSearcherPlugin, "_ensure_engine_images", noop_engine_images),
            mock.patch.object(
                module.ImageSearcherPlugin,
                "config",
                new_callable=mock.PropertyMock,
                return_value=config,
            ),
        ):
            asyncio.run(plugin._send_forward(task, 5, replay=replay))
        return calls

    def test_defaults_to_forward(self) -> None:
        """发版默认还是合并转发，老部署升级上来行为不变。"""
        module = import_plugin()
        self.assertFalse(module.PluginSectionConfig().plain_first_reply)

    def test_switch_off_sends_forward(self) -> None:
        calls = self._run(plain=False, replay=False)
        self.assertEqual(calls[0][0], "forward")

    def test_switch_on_sends_hybrid(self) -> None:
        calls = self._run(plain=True, replay=False)
        self.assertEqual(calls[0][0], "hybrid")

    def test_more_always_forwards(self) -> None:
        """「更多」不受开关影响：它是用户主动要的，卡片发得出来就够。"""
        calls = self._run(plain=True, replay=True)
        self.assertEqual(calls[0][0], "forward")


class ResultImageSwitchTest(unittest.TestCase):
    """`first_result_mode` 决定首次结果怎么发：forward 卡片 / text 图文 / image 长图。

    12-10 定下的：默认仍是合并转发卡片，但群里能用「图」「直发」「转发」临时换一种，
    配置也能改默认。不管选哪个，「更多」仍然按合并转发发。
    """

    def _run(self, *, mode: str, replay: bool):
        import asyncio

        from core.tasks import SearchOutcome, SearchTask

        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        plugin._self_id = ""
        plugin._tasks = object()
        calls: list[tuple[str, object]] = []

        class Sender:
            async def forward(self, nodes, where):
                calls.append(("forward", where))
                return True

            async def text(self, text, where, **kwargs):
                calls.append(("text", where))
                return True

            async def hybrid(self, segments, where):
                calls.append(("hybrid", segments))
                return True

        plugin._ctx = types.SimpleNamespace(logger=logging.getLogger("test"), send=Sender())
        config = mock.Mock()
        config.plugin.first_result_mode = mode
        config.plugin.result_card_image = False
        config.plugin.plain_first_reply = False
        config.plugin.show_reference = True
        config.plugin.nickname = "麦麦寻人"
        config.plugin.task_ttl_minutes = 15

        task = SearchTask(
            task_id="s-test",
            stream_id="g1",
            user_id="u1",
            status="done",
            outcome=SearchOutcome(status="ok", image_b64="IMG"),
        )

        async def noop_image(self, task) -> None:
            return None

        async def noop_engine_images(self, task, *, limit, whole) -> None:
            return None

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_ensure_image", noop_image),
            mock.patch.object(module.ImageSearcherPlugin, "_ensure_engine_images", noop_engine_images),
            mock.patch.object(module.render, "render_card", lambda text: b"JPEGDATA"),
            mock.patch.object(
                module.formatting, "build_first_reply", lambda *a, **k: ("结论文本", ["Q0FORDE="])
            ),
            mock.patch.object(
                module.ImageSearcherPlugin,
                "config",
                new_callable=mock.PropertyMock,
                return_value=config,
            ),
        ):
            asyncio.run(plugin._send_forward(task, 5, replay=replay))
        return calls

    def test_image_mode_sends_card_first(self) -> None:
        calls = self._run(mode="image", replay=False)
        self.assertEqual(calls[0][0], "hybrid")
        segments = calls[0][1]
        self.assertEqual(len(segments), 2)
        # 宿主的 send.hybrid 用 str(segment["content"]) 塞 binary_data_base64，
        # 给 bytes 会变成 "b'\\xff\\xd8…'" 废串、图片段失效（12-10 13:18 的根因）。
        self.assertEqual(segments[0]["content"], base64.b64encode(b"JPEGDATA").decode())
        self.assertEqual(segments[1]["content"], "Q0FORDE=")
        self.assertTrue(all(isinstance(segment["content"], str) for segment in segments))

    def test_text_mode_sends_hybrid(self) -> None:
        calls = self._run(mode="text", replay=False)
        self.assertEqual(calls[0][0], "hybrid")

    def test_forward_mode_sends_forward(self) -> None:
        calls = self._run(mode="forward", replay=False)
        self.assertEqual(calls[0][0], "forward")

    def test_more_still_forwards(self) -> None:
        calls = self._run(mode="image", replay=True)
        self.assertEqual(calls[0][0], "forward")

    def test_default_mode_is_forward(self) -> None:
        module = import_plugin()
        self.assertEqual(module.PluginSectionConfig().first_result_mode, "forward")

    def test_legacy_flags_still_map(self) -> None:
        """老配置的两个布尔开关只在 first_result_mode 没写时兜底。"""
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)

        def mode_of(section) -> str:
            config = mock.Mock()
            config.plugin = section
            with mock.patch.object(
                module.ImageSearcherPlugin, "config", new_callable=mock.PropertyMock, return_value=config
            ):
                return plugin._first_result_mode()

        section = mock.Mock(first_result_mode="", result_card_image=True, plain_first_reply=False)
        self.assertEqual(mode_of(section), "image")
        section = mock.Mock(first_result_mode="", result_card_image=False, plain_first_reply=True)
        self.assertEqual(mode_of(section), "text")
        section = mock.Mock(first_result_mode="", result_card_image=False, plain_first_reply=False)
        self.assertEqual(mode_of(section), "forward")
        section = mock.Mock(first_result_mode="image", result_card_image=False, plain_first_reply=False)
        self.assertEqual(mode_of(section), "image")


class HelpCommandTest(unittest.TestCase):
    """「帮助」：纯文字回一段用法，不取图、不建任务。"""

    def test_help_sends_plain_text(self) -> None:
        import asyncio

        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        sent: list[str] = []

        class Sender:
            async def text(self, text, where, **kwargs):
                sent.append(text)
                return True

        plugin._ctx = types.SimpleNamespace(logger=logging.getLogger("test"), send=Sender())
        config = mock.Mock()
        config.plugin.task_ttl_minutes = 1440

        async def boom(self, kwargs):
            raise AssertionError("帮助不该走到取图")

        kwargs = {
            "message": {"session_id": "g1", "message_info": {"user_info": {"user_id": "u1"}}},
            "matched_groups": {"arg": "帮助"},
        }
        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_resolve_image", boom),
            mock.patch.object(
                module.ImageSearcherPlugin,
                "config",
                new_callable=mock.PropertyMock,
                return_value=config,
            ),
        ):
            result = asyncio.run(plugin._handle_command("g1", kwargs))

        self.assertTrue(result[0])
        self.assertEqual(len(sent), 1)
        self.assertIn("怎么用", sent[0])
        self.assertIn("直发", sent[0])
        self.assertIn("1 天", sent[0])


class ToolDescriptionTest(unittest.TestCase):
    """工具描述的口径：模糊的「搜一下」不算，必须明确要出处／来源／画师。

    11-27 群里有人对着图说「你自己搜」，planner 就调了 image_search，跑了一分钟、
    往群里丢了一张没结果的卡片。所以命中条件要写在描述最前面。
    """

    def test_brief_requires_explicit_source_request(self) -> None:
        module = import_plugin()
        brief = module.IMAGE_SEARCH_BRIEF
        for word in ("出处", "来源", "画师", "找鸡", "找来源"):
            self.assertIn(word, brief)
        self.assertIn("你自己搜", brief)

    def test_detailed_lists_allowed_and_rejected_cases(self) -> None:
        module = import_plugin()
        text = module.IMAGE_SEARCH_DETAILED
        self.assertIn("使用条件", text)
        self.assertIn("不要用的场合", text)
        for word in ("你自己搜", "搜一下", "去查查", "web_search"):
            self.assertIn(word, text)
        self.assertIn("确实有一张图可搜", text)

    def test_decorator_uses_those_constants(self) -> None:
        module = import_plugin()
        meta = getattr(module.ImageSearcherPlugin.image_search, "_host_meta", None)
        if meta is None:  # 宿主版 SDK 不保留元数据，这个断言只在桩里跑
            self.skipTest("当前 SDK 不暴露装饰器元数据")
        args, kwargs = meta
        self.assertEqual(kwargs["brief_description"], module.IMAGE_SEARCH_BRIEF)
        self.assertEqual(kwargs["detailed_description"], module.IMAGE_SEARCH_DETAILED)


class PlainResendCommandTest(unittest.TestCase):
    """「直发」指令：卡片没被客户端画出来时，把同一份结果换成一条普通图文消息重发。

    用户 11-27 定的方案：首次结果维持纯卡片，另外给一条手动退路。所以这条指令
    不能走合并转发，也不能因为指令里没带图就掉进「等待补图」。
    """

    def _plugin(self, tasks_map: dict, latest=None):
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        plugin._self_id = ""
        plugin._tasks = store_with(tasks_map)
        calls: list[tuple[str, str]] = []

        class Sender:
            async def hybrid(self, segments, where):
                calls.append(("hybrid", where))
                return True

            async def text(self, text, where, **kwargs):
                calls.append(("text", where))
                return True

            async def forward(self, nodes, where):
                calls.append(("forward", where))
                return True

        plugin._ctx = types.SimpleNamespace(logger=logging.getLogger("test"), send=Sender())
        plugin._latest_task = lambda stream_id, user_id: latest
        config = mock.Mock()
        config.plugin.task_ttl_minutes = 15
        config.plugin.nickname = "麦麦寻人"
        config.plugin.show_reference = True
        config.plugin.deep_scan = False
        config.plugin.more_limit = 5
        config.plugin.deep_more_limit = 8
        return module, plugin, config, calls

    def _task(self):
        from core.tasks import SearchOutcome, SearchTask

        return SearchTask(
            task_id="s-test",
            stream_id="g1",
            user_id="u1",
            status="done",
            outcome=SearchOutcome(status="ok", image_b64="IMG"),
        )

    def _run(self, plugin, module, config, wanted: str, stream_id: str = "g1", user_id: str = "u1"):
        import asyncio

        async def noop_image(self, task) -> None:
            return None

        async def noop_engine_images(self, task, *, limit, whole) -> None:
            return None

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_ensure_image", noop_image),
            mock.patch.object(module.ImageSearcherPlugin, "_ensure_engine_images", noop_engine_images),
            mock.patch.object(
                module.ImageSearcherPlugin,
                "config",
                new_callable=mock.PropertyMock,
                return_value=config,
            ),
        ):
            return asyncio.run(plugin._plain_task(stream_id, user_id, wanted))

    def test_resends_as_single_hybrid(self) -> None:
        task = self._task()
        module, plugin, config, calls = self._plugin({"s-test": task})
        ok, _note, code = self._run(plugin, module, config, "s-test")
        self.assertTrue(ok)
        self.assertEqual(code, 2)
        self.assertEqual(calls, [("hybrid", "g1")])

    def test_falls_back_to_latest_without_id(self) -> None:
        task = self._task()
        module, plugin, config, calls = self._plugin({}, latest=task)
        ok, _note, _code = self._run(plugin, module, config, "")
        self.assertTrue(ok)
        self.assertEqual(calls, [("hybrid", "g1")])

    def test_silent_when_nothing_to_resend(self) -> None:
        """裸「直发」没搜过就静静返回，跟「更多」一个脾气，别在群里蹦提示。"""
        module, plugin, config, calls = self._plugin({}, latest=None)
        ok, note, code = self._run(plugin, module, config, "")
        self.assertFalse(ok)
        self.assertEqual((note, code), ("", 0))
        self.assertEqual(calls, [])

    def test_expired_id_tells_user(self) -> None:
        module, plugin, config, calls = self._plugin({})
        ok, _note, _code = self._run(plugin, module, config, "s-gone")
        self.assertTrue(ok)
        self.assertEqual(calls[0][0], "text")

    def test_other_chats_task_is_not_resendable(self) -> None:
        """别的群、别人的任务编号不能拿来把结果拉到自己的会话里（审核 0.9.24）。"""
        task = self._task()
        module, plugin, config, calls = self._plugin({"s-test": task})
        ok, note, code = self._run(plugin, module, config, "s-test", stream_id="g2", user_id="u2")
        self.assertTrue(ok)
        # 跟过期一样回答，别透露这个编号其实存在。
        self.assertEqual(note, "任务缓存已过期")
        self.assertEqual(code, 2)
        self.assertEqual(calls, [("text", "g2")])

    def test_owner_can_pull_their_own_task_from_another_chat(self) -> None:
        """搜图的那个人换到私聊再拉一次，是他自己的东西。"""
        task = self._task()
        module, plugin, config, calls = self._plugin({"s-test": task})
        ok, _note, code = self._run(plugin, module, config, "s-test", stream_id="dm1", user_id="u1")
        self.assertTrue(ok)
        self.assertEqual(code, 2)
        self.assertEqual(calls, [("hybrid", "dm1")])

    def test_same_chat_any_member_can_resend(self) -> None:
        """群里搜出来的结果本来就发在群里，同群换个人回「更多」不算越权。"""
        task = self._task()
        module, plugin, config, calls = self._plugin({"s-test": task})
        ok, _note, _code = self._run(plugin, module, config, "s-test", stream_id="g1", user_id="u2")
        self.assertTrue(ok)
        self.assertEqual(calls, [("hybrid", "g1")])

    def test_command_head_routes_to_plain_resend(self) -> None:
        """「直发」要在取图之前被拦住，不能掉进等待补图。"""
        import asyncio

        module, plugin, config, calls = self._plugin({})
        seen: list[tuple[str, str, str, str]] = []

        async def fake_plain(self, current, user_id, wanted, *, mode="text"):
            seen.append((current, user_id, wanted, mode))
            return True, "已重发", 2

        async def boom(self, kwargs):
            raise AssertionError("不该走到取图")

        kwargs = {
            "message": {"session_id": "g1", "message_info": {"user_info": {"user_id": "u1"}}},
            "matched_groups": {"arg": "直发 s-test"},
        }
        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_plain_task", fake_plain),
            mock.patch.object(module.ImageSearcherPlugin, "_resolve_image", boom),
            mock.patch.object(
                module.ImageSearcherPlugin,
                "config",
                new_callable=mock.PropertyMock,
                return_value=config,
            ),
        ):
            result = asyncio.run(plugin._handle_command("g1", kwargs))
        self.assertTrue(result[0])
        self.assertEqual(seen, [("g1", "u1", "s-test", "text")])

    def test_each_mode_has_its_own_head(self) -> None:
        """三种发法各有一条指令：图 = image、转发／卡片 = forward、直发／文字 = text。"""
        import asyncio

        for arg, expected in (
            ("图 s-test", "image"),
            ("图片 s-test", "image"),
            ("转发 s-test", "forward"),
            ("卡片 s-test", "forward"),
            ("直发 s-test", "text"),
            ("文字 s-test", "text"),
        ):
            with self.subTest(arg=arg):
                module, plugin, config, _calls = self._plugin({})
                seen: list[str] = []

                async def fake_plain(self, current, user_id, wanted, *, mode="text"):
                    seen.append(mode)
                    return True, "已重发", 2

                async def boom(self, kwargs):
                    raise AssertionError("不该走到取图")

                kwargs = {
                    "message": {
                        "session_id": "g1",
                        "message_info": {"user_info": {"user_id": "u1"}},
                    },
                    "matched_groups": {"arg": arg},
                }
                with (
                    mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
                    mock.patch.object(module.ImageSearcherPlugin, "_plain_task", fake_plain),
                    mock.patch.object(module.ImageSearcherPlugin, "_resolve_image", boom),
                    mock.patch.object(
                        module.ImageSearcherPlugin,
                        "config",
                        new_callable=mock.PropertyMock,
                        return_value=config,
                    ),
                ):
                    asyncio.run(plugin._handle_command("g1", kwargs))
                self.assertEqual(seen, [expected])


class WeiboLowFansHuntTest(unittest.TestCase):
    """微博昵称搜到的是小号（粉丝低于门槛）时，也得翻她的带图帖比指纹。

    s-20261117-0741-4631 就栽在这：水印「昭君睡不醒」只搜到 98 粉的同名号，
    被 200 粉门槛直接挡回去，于是结论停在「同名路人号」。粉丝少不等于不是本人，
    让图说话才是实锤。
    """

    def _plugin(self):
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        config = mock.Mock()
        config.weibo.enabled = True
        config.weibo.min_fans = 200
        return module, plugin, config

    def _run(self, plugin, module, config, lookup):
        async def search(self, name):
            return [
                {
                    "uid": "6004281123",
                    "name": "昭昭睡不醒-",
                    "followers": 98,
                    "url": "https://weibo.com/u/6004281123",
                }
            ]

        async def with_post(self, row, target_hash=None):
            return lookup(dict(row))

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_search_weibo_users", search),
            mock.patch.object(module.ImageSearcherPlugin, "_with_weibo_post", with_post),
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
        ):
            return asyncio.run(
                plugin._hunt_weibo(
                    [],
                    {"watermark": "@昭君睡不醒 From 小红书"},
                    {},
                    target_hash=12345,
                )
            )

    def test_low_fans_with_matching_post_becomes_hit(self) -> None:
        """小号自己的帖子里有这张图 → 实锤，落到那条微博上。"""
        module, plugin, config = self._plugin()
        seen: list[dict] = []

        def lookup(row):
            seen.append(row)
            row.update(
                {
                    "post": "https://weibo.com/6004281123/Pd1abcd",
                    "distance": 4,
                    "image": "https://wx1.sinaimg.cn/large/x.jpg",
                }
            )
            return row

        found = self._run(plugin, module, config, lookup)
        # 得真的去比过指纹，不能因为粉丝少就跳过
        self.assertEqual(seen[0]["uid"], "6004281123")
        self.assertIsNotNone(found)
        self.assertEqual(found["status"], "hit")
        self.assertEqual(found["post"], "https://weibo.com/6004281123/Pd1abcd")
        self.assertEqual(found["distance"], 4)

    def test_low_fans_without_matching_post_stays_clue(self) -> None:
        """翻过但没这张图 → 仍按同名路人号处理，不能升级成作者。"""
        module, plugin, config = self._plugin()
        found = self._run(plugin, module, config, lambda row: row)
        self.assertIsNotNone(found)
        self.assertEqual(found["status"], "none")
        self.assertNotIn("post", found)
        self.assertEqual(found["max_fans"], 98)


class RoleHintHuntTest(unittest.TestCase):
    """按角色找人：只在开关开着、Grok 配好的时候才发请求。"""

    def _plugin(self):
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        config = mock.Mock()
        config.grok.enabled = True
        config.grok.role_hint = True
        config.grok.api_key = "test-key"
        config.grok.base_url = "https://example.com/v1"
        config.grok.model = "grok-4.7"
        config.grok.models = ["grok-4.7"]
        config.grok.role_timeout = 30
        config.plugin.proxy = ""
        return module, plugin, config

    def _run(self, module, plugin, config):
        body = {
            "model": "grok-4.7",
            "output": [
                {"type": "custom_tool_call", "name": "x_search", "input": "{}"},
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [
                        {
                            "type": "output_text",
                            "text": "角色：明日方舟｜死芒\n账号：@tsurumi57 | 1.7K | 无\n依据：黑面纱猫耳",
                        }
                    ],
                },
            ],
        }
        response = mock.Mock()
        response.status_code = 200
        response.text = ""
        response.json.return_value = body
        session = mock.Mock()
        session.post.return_value = response
        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
            mock.patch.object(module, "prepare_upload", lambda *a, **k: (b"img", "")),
            mock.patch.object(module, "make_session", lambda *a, **k: session),
        ):
            return asyncio.run(plugin._hunt_role_hint(b"raw"))

    def test_returns_role_and_accounts(self) -> None:
        module, plugin, config = self._plugin()
        found = self._run(module, plugin, config)
        self.assertIsNotNone(found)
        self.assertEqual(found["roles"], ["明日方舟｜死芒"])
        self.assertEqual(found["accounts"][0]["handle"], "tsurumi57")
        self.assertEqual(found["accounts"][0]["fans"], 1700)

    def test_switch_off_sends_nothing(self) -> None:
        module, plugin, config = self._plugin()
        config.grok.role_hint = False
        with (
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
            mock.patch.object(
                module, "make_session", side_effect=AssertionError("不该发请求")
            ),
        ):
            self.assertIsNone(asyncio.run(plugin._hunt_role_hint(b"raw")))

    def test_without_key_sends_nothing(self) -> None:
        module, plugin, config = self._plugin()
        config.grok.api_key = ""
        with (
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
            mock.patch.object(
                module, "make_session", side_effect=AssertionError("不该发请求")
            ),
        ):
            self.assertIsNone(asyncio.run(plugin._hunt_role_hint(b"raw")))


class HostingChainConfigTest(unittest.TestCase):
    """图床链的开关：三家默认都开，关掉的直接跳过，顺序不变。"""

    def test_defaults_to_all_three_in_order(self) -> None:
        module = import_plugin()
        self.assertEqual(module.HostingConfig().order(), ("uguu", "chatglm", "cliim"))

    def test_disabled_host_drops_out(self) -> None:
        module = import_plugin()
        self.assertEqual(module.HostingConfig(uguu=False).order(), ("chatglm", "cliim"))
        self.assertEqual(module.HostingConfig(chatglm=False).order(), ("uguu", "cliim"))
        self.assertEqual(module.HostingConfig(cliim=False).order(), ("uguu", "chatglm"))

    def test_all_disabled_is_empty(self) -> None:
        module = import_plugin()
        config = module.HostingConfig(uguu=False, chatglm=False, cliim=False)
        self.assertEqual(config.order(), ())


class TitleAuthorLlmSwitchTest(unittest.TestCase):
    """「从转载页标题里抽作者名」这一步：开关开着问模型，关着走固定规则。"""

    def _plugin(self, enabled: bool):
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        config = mock.Mock()
        config.title_author.enabled = enabled
        config.title_author.task = "utils"
        config.title_author.model = ""
        config.title_author.timeout = 60
        return module, plugin, config

    def _best(self, module):
        best = module.Candidate(
            engine="yandex",
            url="https://xx.knit.bid/en/article/32501/",
            title="Cosplay] ran3 - Cure Nyammy black stockings purple staff ...",
            source="xx.knit.bid",
            platform="xx.knit.bid",
            status="match",
            distance=0,
        )
        best.name = "Cosplay] ran3 - Cure Nyammy black stockings purple staff ..."
        best.finalize()
        return best

    def _run(self, plugin, module, config, best, answer):
        async def ask(self, item):
            return answer

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_ask_title_author", ask),
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
        ):
            return asyncio.run(plugin._title_author_candidates(best))

    def test_llm_answer_wins_and_handle_comes_first(self) -> None:
        module, plugin, config = self._plugin(True)
        best = self._best(module)
        author, variants, via, name = self._run(
            plugin, module, config, best, ("染三ran3", "ran3ran3ran3", "染三")
        )
        self.assertEqual(via, "llm")
        self.assertEqual(author, "染三ran3")
        self.assertEqual(name, "染三")
        # 模型直接给的号排在规则展开的前面，避免先白查一遍 ran3、ran3ran3
        self.assertEqual(variants[0], "ran3ran3ran3")
        self.assertIn("ran3", variants)

    def test_llm_says_no_author_stops_here(self) -> None:
        """模型明确说标题里没作者时，不再拿规则硬抽。"""
        module, plugin, config = self._plugin(True)
        best = self._best(module)
        author, variants, via, name = self._run(plugin, module, config, best, ("", "", ""))
        self.assertEqual(via, "llm")
        self.assertEqual(variants, [])

    def test_timeout_falls_back_to_rules(self) -> None:
        """模型没回（None）就退回规则，规则剥掉分类标签后是 ran3。"""
        module, plugin, config = self._plugin(True)
        best = self._best(module)
        author, variants, via, name = self._run(plugin, module, config, best, None)
        self.assertEqual(via, "rule")
        self.assertEqual(author, "ran3")
        self.assertEqual(name, "")
        self.assertIn("ran3ran3ran3", variants)

    def test_switch_off_never_calls_the_model(self) -> None:
        module, plugin, config = self._plugin(False)
        best = self._best(module)
        called: list[object] = []

        async def ask(self, item):
            called.append(item)
            return ("不该被调用", "", "")

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_ask_title_author", ask),
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
        ):
            author, variants, via, name = asyncio.run(plugin._title_author_candidates(best))
        self.assertEqual(called, [])
        self.assertEqual(via, "rule")
        self.assertIn("ran3ran3ran3", variants)

    def test_default_section_is_on_with_utils(self) -> None:
        """默认开着，任务组是 MaiBot 自带的 utils。"""
        module = import_plugin()
        section = module.TitleAuthorConfig()
        self.assertTrue(section.enabled)
        self.assertEqual(section.task, "utils")
        self.assertEqual(section.model, "")

    def test_page_body_goes_into_the_prompt(self) -> None:
        """模型不联网，光给 URL 没用：页面正文里的署名要一起递过去。"""
        module, plugin, config = self._plugin(True)
        captured: dict = {}

        async def call(name, **kwargs):
            captured.update(kwargs)
            return {"success": True, "response": '{"author": "ran3", "handle": "ran3ran3ran3"}'}

        plugin_ctx = mock.Mock()
        plugin_ctx.call_capability = call

        async def fetch(self, url):
            return "<html><body><p>导航</p><p>Photo by ran3</p><p>x.com/ran3ran3ran3</p></body></html>"

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_fetch_page_html", fetch),
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
            mock.patch.object(module.ImageSearcherPlugin, "ctx", plugin_ctx, create=True),
        ):
            answer = asyncio.run(plugin._ask_title_author(self._best(module)))

        self.assertEqual(answer, ("ran3", "ran3ran3ran3", ""))
        self.assertIn("Photo by ran3", captured["prompt"])
        self.assertIn("x.com/ran3ran3ran3", captured["prompt"])
        self.assertEqual(captured["task_name"], "utils")
        # 纯文本任务用字符串 prompt，不是多模态的消息数组
        self.assertIsInstance(captured["prompt"], str)

    def test_page_fetch_failure_still_asks(self) -> None:
        """页面抓不到（403/超时）时只凭标题问，不能整步跳过。"""
        module, plugin, config = self._plugin(True)
        captured: dict = {}

        async def call(name, **kwargs):
            captured.update(kwargs)
            return {"success": True, "response": '{"author": "ran3", "handle": ""}'}

        plugin_ctx = mock.Mock()
        plugin_ctx.call_capability = call

        async def fetch(self, url):
            return ""

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_fetch_page_html", fetch),
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
            mock.patch.object(module.ImageSearcherPlugin, "ctx", plugin_ctx, create=True),
        ):
            answer = asyncio.run(plugin._ask_title_author(self._best(module)))

        self.assertEqual(answer, ("ran3", "ran3", ""))
        self.assertIn("Cosplay] ran3", captured["prompt"])
        # 抓不到页面就不带正文那一段（规则里「优先看页面正文…」这句是固定文案，不算）
        self.assertNotIn("页面正文（去掉标签后的纯文字", captured["prompt"])

    def test_empty_answer_is_treated_as_failure(self) -> None:
        """模型回空串不是「页面里没作者」：0fd8 那单就此收工，标题里明明写着染三ran3。"""
        module, plugin, config = self._plugin(True)

        async def call(name, **kwargs):
            return {"success": True, "response": "   "}

        plugin_ctx = mock.Mock()
        plugin_ctx.call_capability = call

        async def fetch(self, url):
            return ""

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_fetch_page_html", fetch),
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
            mock.patch.object(module.ImageSearcherPlugin, "ctx", plugin_ctx, create=True),
        ):
            answer = asyncio.run(plugin._ask_title_author(self._best(module)))

        # None 表示「这次没问出结果」，调用方会退回规则，而不是当成没有作者。
        self.assertIsNone(answer)

    def test_explicit_empty_json_still_stops(self) -> None:
        """真回了空 JSON 才算模型明确说「页面里没作者名」。"""
        module, plugin, config = self._plugin(True)

        async def call(name, **kwargs):
            return {
                "success": True,
                "response": '{"author": "", "name": "", "handle": "", "x": ""}',
            }

        plugin_ctx = mock.Mock()
        plugin_ctx.call_capability = call

        async def fetch(self, url):
            return ""

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_fetch_page_html", fetch),
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
            mock.patch.object(module.ImageSearcherPlugin, "ctx", plugin_ctx, create=True),
        ):
            answer = asyncio.run(plugin._ask_title_author(self._best(module)))

        self.assertEqual(answer, ("", "", ""))


class XGuessSourceFilterTest(unittest.TestCase):
    """疑似 X 账号只从核过图的候选里抽名字，别拿没比过图的页面标题去撞。"""

    def test_unverified_page_title_is_not_a_source(self) -> None:
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        config = mock.Mock()
        matched = module.Candidate(
            engine="lens",
            url="https://xx.knit.bid/en/article/32501/",
            title="Cosplay] ran3 - Cure Nyammy black stockings purple staff ...",
            source="爱妹子",
        )
        matched.status = "match"
        matched.distance = 0
        facebook = module.Candidate(
            engine="lens",
            url=(
                "https://www.facebook.com/vivivision/posts/"
                "my-kda-ahri-cosplay-for-twitch-con-europe-is-almost-done/"
            ),
            title="My KDA Ahri cosplay for Twitch Con Europe is almost done ...",
            source="facebook.com",
        )
        facebook.status = "unverified"
        asked: list[str] = []

        async def profile(self, handle):
            asked.append(handle)
            return {"screen_name": handle, "name": handle, "followers": 9446496}

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_profile", profile),
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
        ):
            asyncio.run(plugin._hunt_x_handle([matched, facebook]))

        # 0fd8 那单就冒出过 944 万粉的 @Twitch：Twitch 只是那篇帖子的活动名。
        self.assertNotIn("Twitch", asked)

    def test_unhashed_suspect_is_not_a_source(self) -> None:
        """没量过距离的 suspect 也不参与：158d 那单从 danbooru 的图片地址里抽出了 @Strike。"""
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        config = mock.Mock()
        matched = module.Candidate(
            engine="lens",
            url="https://xx.knit.bid/en/article/32501/",
            title="Cosplay] ran3 - Cure Nyammy black stockings purple staff ...",
        )
        matched.status = "match"
        matched.distance = 0
        danbooru = module.Candidate(
            engine="saucenao",
            url="https://danbooru.donmai.us/post/show/2715953",
            title=(
                "https://vignette3.wikia.nocookie.net/strike-the-blood/images/f/fc/P073.jpg"
            ),
            name="manyako, manyako (mohumohu)",
        )
        danbooru.status = "suspect"
        danbooru.distance = None
        asked: list[str] = []

        async def profile(self, handle):
            asked.append(handle)
            return {"screen_name": handle, "name": handle, "followers": 165791}

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_profile", profile),
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
        ):
            asyncio.run(plugin._hunt_x_handle([matched, danbooru]))

        self.assertNotIn("Strike", asked)


class XGuessSiteNameTest(unittest.TestCase):
    """候选标题里的站名不能当账号：2c76 那单的 @Telegraph 就是这么来的。"""

    def test_site_name_in_title_is_not_a_handle(self) -> None:
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        config = mock.Mock()
        matched = module.Candidate(
            engine="lens",
            url="https://misskon.com/p/coser-w-yong-zhuang/",
            title="MissKon - cosplay W from Ark",
            name="MissKon",
        )
        matched.status = "match"
        matched.distance = 0
        asked: list[str] = []

        async def profile(self, handle):
            asked.append(handle)
            return {"screen_name": handle, "name": handle, "followers": 300000}

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_profile", profile),
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
        ):
            asyncio.run(plugin._hunt_x_handle([matched]))

        self.assertEqual(asked, [])


class ShopPageNotANameSourceTest(unittest.TestCase):
    """网店商品页的标题是商品名：d268 从 yami.com 那串商品名里抽出了 @Lingerie。"""

    def _shop(self):
        module = self.module
        shop = module.Candidate(
            engine="lens",
            url=(
                "https://www.yami.com/us/en/p/love-apron-butterfly-buttless-maid-costume"
                "-erotic-lingerie-sexy-free-uniform-set/3031123911"
            ),
            platform="yami.com",
            title="Love Apron Butterfly Buttless Maid Costume Erotic Lingerie .",
        )
        shop.status = "match"
        shop.distance = 3
        return shop

    def setUp(self) -> None:
        self.module = import_plugin()

    def _plugin(self):
        plugin = object.__new__(self.module.ImageSearcherPlugin)
        return plugin

    def test_shop_page_cannot_supply_a_name(self) -> None:
        plugin = self._plugin()
        config = mock.Mock()
        config.plugin.hash_threshold = 8
        page = self.module.Candidate(
            engine="lens",
            url="https://xx.knit.bid/en/article/32501/",
            title="Cosplay] ran3 - Cure Nyammy black stockings purple staff ...",
        )
        page.status = "match"
        page.distance = 3
        with mock.patch.object(
            self.module.ImageSearcherPlugin, "config", config, create=True
        ):
            self.assertFalse(plugin._name_source_page(self._shop()))
            self.assertTrue(plugin._name_source_page(page))

    def test_forum_page_cannot_supply_a_name(self) -> None:
        """论坛／社区帖的标题是帖子标题，不是人名（s-20261217-2044）。

        NGA 帖开头的板块名「安达与岛村氵」、OurPlay 帖的整句标题都被当成人名
        拿去各平台搜号；同一条口径见 ``extract.is_forum_page``。
        """
        plugin = self._plugin()
        config = mock.Mock()
        config.plugin.hash_threshold = 8
        ourplay = self.module.Candidate(
            engine="lens",
            url="https://m.ourplay.net/planet/thread/626307",
            title="你知道吗安吉拉太好用了,边狱巴士公司玩家社区-OurPlay星球",
        )
        ourplay.status = "match"
        ourplay.distance = 7
        nga = self.module.Candidate(
            engine="lens",
            url="https://bbs.nga.cn/read.php?tid=47305007",
            title="安达与岛村氵 - 这是啥",
        )
        nga.status = "match"
        nga.distance = 4
        with mock.patch.object(
            self.module.ImageSearcherPlugin, "config", config, create=True
        ):
            self.assertFalse(plugin._name_source_page(ourplay))
            self.assertFalse(plugin._name_source_page(nga))

    def test_shop_title_does_not_feed_the_x_hunt(self) -> None:
        """「Erotic Lingerie」里的 Lingerie 是个 1.5 万粉的同名号，跟图没关系。"""
        plugin = self._plugin()
        asked: list[str] = []

        async def profile(self, handle):
            asked.append(handle)
            return {"screen_name": handle, "name": handle, "followers": 15362}

        with (
            mock.patch.object(
                self.module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None
            ),
            mock.patch.object(self.module.ImageSearcherPlugin, "_profile", profile),
        ):
            found = asyncio.run(plugin._hunt_x_handle([self._shop()]))

        self.assertIsNone(found)
        self.assertEqual(asked, [])

    def test_shop_title_does_not_feed_the_paid_hunt(self) -> None:
        """同一串商品名里的 Butterfly 曾在泄露站撞上一个无关的 OnlyFans 主页。"""
        plugin = self._plugin()

        async def probe(self, name):
            raise AssertionError(f"不该拿商品名去探付费页：{name}")

        with mock.patch.object(self.module.ImageSearcherPlugin, "_paid_probe", probe):
            found = asyncio.run(plugin._hunt_paid([self._shop()]))

        self.assertIsNone(found)


class NameHuntClosenessTest(unittest.TestCase):
    """按名字找号拿回来的是模糊检索结果，名字不像的不许写进首屏（1f93 的 @yugioh）。"""

    def test_fuzzy_result_is_dropped(self) -> None:
        module = import_plugin()
        row = {"platform": "YouTube", "handle": "yugioh", "url": "https://www.youtube.com/@yugioh"}
        self.assertFalse(module.ImageSearcherPlugin._name_profile_close("yuyuioioih", row))

    def test_other_reading_of_the_same_watermark_is_kept(self) -> None:
        module = import_plugin()
        row = {"platform": "X", "handle": "yuyuoiioioih", "url": "https://x.com/yuyuoiioioih"}
        self.assertTrue(module.ImageSearcherPlugin._name_profile_close("yuyuioioih", row))


class ReplyTweetDemotionTest(unittest.TestCase):
    """回复帖自己没配图，图就不是它发的。

    s-20261203-0916-7d2a：原图是小梅ｻﾝ的，候选里「叶✌」那条一句回复
    「你别说皮下真有可能是男的在盗你图」distance 0 排第一，她本人 distance 1 排第二。
    插件认了前者，还因为「已经有指纹命中」把按名字找号、角色线索全跳过了。
    """

    def _plugin(self):
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        plugin._vlog = mock.Mock()
        return module, plugin

    def _candidate(self, module):
        return module.Candidate(
            engine="lens",
            url="https://x.com/ios17040102026/status/2105708541210407296?lang=da",
            title="叶✌ on X",
            status="match",
            distance=0,
            platform="X (Twitter)",
        )

    def test_reply_without_media_is_demoted(self) -> None:
        module, plugin = self._plugin()
        item = self._candidate(module)
        tweet = module.fxtwitter.Tweet(
            ok=True,
            tweet_id="2105708541210407296",
            handle="ios17040102026",
            name="叶✌",
            text="你别说皮下真有可能是男的在盗你图",
            media=[],
            reply_to_handle="lantern_shark_",
            reply_to_id="2105693476285489377",
        )
        changed = module.ImageSearcherPlugin._apply_tweet_identity(plugin, item, tweet)
        self.assertTrue(changed)
        self.assertEqual(item.status, "suspect")
        self.assertIn("回复帖", item.note)

    def test_reply_with_own_media_is_kept(self) -> None:
        module, plugin = self._plugin()
        item = self._candidate(module)
        tweet = module.fxtwitter.Tweet(
            ok=True,
            tweet_id="2105708541210407296",
            handle="ios17040102026",
            media=["https://pbs.twimg.com/media/HTDh9A5b0AAioec.jpg"],
            reply_to_handle="lantern_shark_",
            reply_to_id="2105693476285489377",
        )
        self.assertFalse(module.ImageSearcherPlugin._apply_tweet_identity(plugin, item, tweet))
        self.assertEqual(item.status, "match")


class ImageByIdScopeTest(unittest.TestCase):
    """按 msg_id 取图必须落在当前会话里（审核 0.9.24 点的那条）。

    模型在 Tool 里填的 msg_id 是它自己抄的，插件原来先不带 chat_id 查一次全局，
    等于别人群里的图填个号就能拿过来搜。
    """

    def _plugin(self, payloads: dict):
        import types

        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        plugin._image_cache = {}
        sent: list[tuple[str, str]] = []

        class Message:
            async def get_by_id(self, message_id, chat_id="", include_binary_data=False):
                sent.append((message_id, chat_id))
                if chat_id:
                    return payloads.get(f"{chat_id}:{message_id}") or {}
                return payloads.get(f"*:{message_id}") or {}

        plugin._ctx = types.SimpleNamespace(
            logger=logging.getLogger("test"), message=Message(), send=None
        )
        return module, plugin, sent

    def _payload(self, session_id: str, raw: bytes = b"IMG"):
        return {
            "session_id": session_id,
            "message_segments": [{"type": "image", "base64": base64.b64encode(raw).decode()}],
        }

    def test_scoped_lookup_refuses_another_chat(self) -> None:
        module, plugin, _sent = self._plugin({"*:123": self._payload("group-2")})
        with mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None):
            raw, _url = asyncio.run(plugin._image_by_id("123", "group-1", scoped=True))
        self.assertIsNone(raw)

    def test_scoped_lookup_accepts_own_chat(self) -> None:
        module, plugin, sent = self._plugin({"*:123": self._payload("group-1")})
        with mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None):
            raw, _url = asyncio.run(plugin._image_by_id("123", "group-1", scoped=True))
        self.assertEqual(raw, b"IMG")
        # 先带 chat_id 查一次，全局那次查回来也会核会话，所以最多两次。
        self.assertLessEqual(len(sent), 2)

    def test_cache_is_per_chat(self) -> None:
        """缓存键带上会话：别人会话里缓过的图，这边不许捡。"""
        module, plugin, _sent = self._plugin({"*:123": self._payload("group-2")})
        plugin._image_cache = {"group-2:123": (time.time(), b"OTHER")}
        with mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None):
            raw, _url = asyncio.run(plugin._image_by_id("123", "group-1", scoped=True))
        self.assertIsNone(raw)


class CollectorAccountDemotionTest(unittest.TestCase):
    """769a：结论落在 X 的「私房写真摄影」这种集图/约拍号上，不能当作者本人。"""

    def _candidate(self, module, name="私房写真摄影"):
        return module.Candidate(
            engine="lens",
            url="https://x.com/FFeadzyEvY4ieiQ/status/2100965479582171460",
            platform="X (Twitter)",
            name=name,
            handle="@FFeadzyEvY4ieiQ",
            distance=1,
            status="match",
            note="指纹一致（距离 1）",
        )

    def _profile(self, module, name="私房写真摄影", description="五年私房摄影师，私信约拍，最近坐标，青岛"):
        return module.fxtwitter.Profile(
            state=module.fxtwitter.PROFILE_OK,
            user_id="1275590274631294981",
            handle="FFeadzyEvY4ieiQ",
            name=name,
            description=description,
        )

    def test_collector_account_is_demoted(self) -> None:
        module = import_plugin()
        item = self._candidate(module)
        self.assertTrue(
            module.ImageSearcherPlugin._demote_collector_account(item, self._profile(module))
        )
        self.assertEqual(item.status, "suspect")
        self.assertEqual(item.downgrade, "collector")
        self.assertIn("集图号", item.note)
        self.assertIn("私房写真摄影", item.note)

    def test_personal_account_is_kept(self) -> None:
        """她自己拍的照片，名字也是自己的：不许降级。"""
        module = import_plugin()
        item = self._candidate(module, name="小梅ｻﾝ")
        profile = self._profile(module, name="小梅ｻﾝ", description="喜欢拍照，偶尔约拍")
        self.assertFalse(module.ImageSearcherPlugin._demote_collector_account(item, profile))
        self.assertEqual(item.status, "match")

    def test_photographer_with_a_personal_name_is_kept(self) -> None:
        module = import_plugin()
        item = self._candidate(module, name="老王摄影")
        profile = self._profile(module, name="老王摄影", description="接单中，私信报价")
        self.assertFalse(module.ImageSearcherPlugin._demote_collector_account(item, profile))
        self.assertEqual(item.status, "match")

    def test_topic_name_without_booking_bio_is_kept(self) -> None:
        """名字全题材、简介却只是爱好：这一道不放行，别把真作者误伤。"""
        module = import_plugin()
        item = self._candidate(module)
        profile = self._profile(module, description="喜欢拍照，随便发发")
        self.assertFalse(module.ImageSearcherPlugin._demote_collector_account(item, profile))
        self.assertEqual(item.status, "match")

    def test_missing_profile_is_ignored(self) -> None:
        module = import_plugin()
        item = self._candidate(module)
        self.assertFalse(
            module.ImageSearcherPlugin._demote_collector_account(
                item, module.fxtwitter.Profile()
            )
        )
        self.assertFalse(module.ImageSearcherPlugin._demote_collector_account(None, None))


class IndexSiteDemotionTest(unittest.TestCase):
    """537d：落在 booru 索引站上的命中，不能当「找到了」。

    SauceNAO 85.6% 落在 gelbooru 的 post 7452888，那条原始返回里连 source 都没有，
    首屏只剩平台名／相似度／链接三行。索引页上有这张图，但站点自己不标作者。
    """

    def _candidate(self, module, url=None, platform="gelbooru.com", handle=""):
        return module.Candidate(
            engine="saucenao",
            url=url or "https://gelbooru.com/index.php?page=post&s=view&id=7452888",
            platform=platform,
            similarity=85.6,
            status="match",
            handle=handle,
        )

    def test_index_page_hit_is_demoted(self) -> None:
        module = import_plugin()
        item = self._candidate(module)
        self.assertTrue(module.ImageSearcherPlugin._demote_index_site(item))
        self.assertEqual(item.status, "suspect")
        self.assertEqual(item.downgrade, "index")
        self.assertIn("站点没标来源", item.note)

    def test_author_page_hit_is_kept(self) -> None:
        module = import_plugin()
        item = self._candidate(module, url="https://www.pixiv.net/artworks/1", platform="pixiv")
        self.assertFalse(module.ImageSearcherPlugin._demote_index_site(item))
        self.assertEqual(item.status, "match")

    def test_hit_with_a_handle_is_kept(self) -> None:
        """已经追到人身上了（有 handle），就不该再按索引页降级。"""
        module = import_plugin()
        item = self._candidate(module, handle="@someone")
        self.assertFalse(module.ImageSearcherPlugin._demote_index_site(item))
        self.assertEqual(item.status, "match")

    def test_empty_or_suspect_is_ignored(self) -> None:
        module = import_plugin()
        self.assertFalse(module.ImageSearcherPlugin._demote_index_site(None))
        item = self._candidate(module)
        item.status = "suspect"
        self.assertFalse(module.ImageSearcherPlugin._demote_index_site(item))


class ListingPageExpansionTest(unittest.TestCase):
    """指纹命中落在站点列表页上时，顺着那张缩略图挖到具体那篇帖子。"""

    def _plugin(self):
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        config = mock.Mock()
        config.plugin.hash_threshold = 8
        config.plugin.download_timeout = 5
        plugin._verify_pool = None
        return module, plugin, config

    def _page(self, module):
        page = module.Candidate(
            engine="lens",
            url="https://site.example/tag/bang-dream/",
            title="bang dream Archives - Nude Bird",
            source="Nude Bird",
            platform="site.example",
            image_url="https://site.example/img/21-1792635363-592x888-c.webp",
        )
        page.distance = 4
        page.status = "suspect"
        return page

    def test_listing_entry_becomes_the_post(self) -> None:
        module, plugin, config = self._plugin()
        listing_html = (
            '<div class="item"><a href="https://site.example/post/one/" title="[X] Maru">'
            '<img src="https://site.example/img/21-1792635363-592x888-c.webp"></a></div>'
        )
        post_html = (
            "<html><head>"
            '<meta property="og:image" content="https://site.example/img/21-1792635363.webp">'
            "<title>[X] Maru on the road</title></head><body>"
            # 页面自己标的来源账号（出现 3 次以上才算，见 gallery.MIN_HITS）
            '<a href="https://x.com/ran3ran3ran3">1</a>'
            '<a href="https://x.com/ran3ran3ran3">2</a>'
            '<a href="https://x.com/ran3ran3ran3">3</a>'
            "</body></html>"
        )

        async def fetch(self, url):
            return post_html if "/post/" in url else listing_html

        def fake_verify(candidate, target, threshold, proxy, timeout, nets=None, ratio=None):
            candidate.distance = 3
            candidate.status = "match"
            candidate.note = "指纹一致（距离 3）"
            return candidate

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_fetch_page_html", fetch),
            mock.patch.object(module, "verify_candidate", fake_verify),
            mock.patch.object(module.ImageSearcherPlugin, "_proxy", lambda self: ""),
            mock.patch.object(module.ImageSearcherPlugin, "_fake_ip_nets", lambda self: ()),
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
        ):
            found = asyncio.run(plugin._expand_listing_pages([self._page(module)], 12345))

        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].url, "https://site.example/post/one/")
        self.assertIn("列表页里那一篇", found[0].note)
        # 挖到帖子不算完：页面上标的来源账号要接着往下用
        self.assertEqual(
            [str(account.get("handle")) for account in found[0].source_accounts],
            ["ran3ran3ran3"],
        )

    def test_listing_account_goes_into_the_repost_hunt(self) -> None:
        """挖到的帖子上标着 X 号时，那个号要排进「翻她带图帖」的名单最前面。"""
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        best = module.Candidate(
            engine="lens",
            url="https://site.example/post/one/",
            title="[X] Maru on the road",
        )
        best.status = "match"
        best.source_accounts = [
            {"platform": "X", "handle": "ran3ran3ran3", "url": "https://x.com/ran3ran3ran3", "count": 3}
        ]
        other = module.Candidate(engine="lens", url="https://x.com/someone", title="x")
        other.handle = "someone"
        plugin._REPOST_AUTHOR_LIMIT = 5
        handles = plugin._repost_x_handles([other], best)
        self.assertEqual(handles[0], "ran3ran3ran3")
        self.assertIn("someone", handles)

    def test_post_that_does_not_match_is_dropped(self) -> None:
        """挖出来的那篇对不上指纹时不能拿它顶替，宁可保持「列表页」的降级。"""
        module, plugin, config = self._plugin()
        listing_html = (
            '<a href="https://site.example/post/one/">'
            '<img src="https://site.example/img/21-1792635363-592x888-c.webp"></a>'
        )

        async def fetch(self, url):
            return "" if "/post/" in url else listing_html

        def fake_verify(candidate, target, threshold, proxy, timeout, nets=None, ratio=None):
            candidate.distance = 30
            candidate.status = "mismatch"
            candidate.note = "指纹不符（距离 30）"
            return candidate

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_fetch_page_html", fetch),
            mock.patch.object(module, "verify_candidate", fake_verify),
            mock.patch.object(module.ImageSearcherPlugin, "_proxy", lambda self: ""),
            mock.patch.object(module.ImageSearcherPlugin, "_fake_ip_nets", lambda self: ()),
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
        ):
            found = asyncio.run(plugin._expand_listing_pages([self._page(module)], 12345))

        self.assertEqual(found, [])

    def test_plain_post_is_not_expanded(self) -> None:
        """普通帖子页不参与这一步，别白白多抓两页。"""
        module, plugin, config = self._plugin()
        best = module.Candidate(
            engine="lens",
            url="https://xx.knit.bid/en/article/32501/",
            title="Cosplay] ran3 - Cure Nyammy",
        )
        best.distance = 0
        best.status = "match"
        with mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True):
            self.assertEqual(asyncio.run(plugin._expand_listing_pages([best], 1)), [])

    def test_expansion_refuses_to_land_on_another_listing(self) -> None:
        """挖到的链接本身是合集页时不许用：c077 从帖子挖到了 `/collection/coser`。"""
        module, plugin, config = self._plugin()
        post_html = (
            "<html><head>"
            '<meta property="og:image" content="https://site.example/img/x.webp">'
            "<title>Collection: Coser</title></head><body></body></html>"
        )

        async def fetch(self, url):
            return post_html

        def fake_verify(candidate, target, threshold, proxy, timeout, nets=None, ratio=None):
            candidate.distance = 0
            candidate.status = "match"
            candidate.note = "指纹一致（距离 0）"
            return candidate

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_fetch_page_html", fetch),
            # 直接让这一步吐出合集页链接，专门验插件自己那道闸
            mock.patch.object(
                module, "listing_entry_link", lambda *a, **k: "https://site.example/collection/coser/"
            ),
            mock.patch.object(module, "verify_candidate", fake_verify),
            mock.patch.object(module.ImageSearcherPlugin, "_proxy", lambda self: ""),
            mock.patch.object(module.ImageSearcherPlugin, "_fake_ip_nets", lambda self: ()),
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
        ):
            found = asyncio.run(plugin._expand_listing_pages([self._page(module)], 12345))

        self.assertEqual(found, [])

    def test_expansion_skips_post_without_its_own_image(self) -> None:
        """帖子页没有主图时不许退回列表页缩略图，那等于自己跟自己比，必然距离 0。"""
        module, plugin, config = self._plugin()
        listing_html = (
            '<a href="https://site.example/post/one/">'
            '<img src="https://site.example/img/21-1792635363-592x888-c.webp"></a>'
        )
        post_html = "<html><head><title>one</title></head><body></body></html>"

        async def fetch(self, url):
            return post_html if "/post/" in url else listing_html

        def fake_verify(candidate, target, threshold, proxy, timeout, nets=None, ratio=None):
            candidate.distance = 0
            candidate.status = "match"
            candidate.note = "指纹一致（距离 0）"
            return candidate

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_fetch_page_html", fetch),
            mock.patch.object(module, "verify_candidate", fake_verify),
            mock.patch.object(module.ImageSearcherPlugin, "_proxy", lambda self: ""),
            mock.patch.object(module.ImageSearcherPlugin, "_fake_ip_nets", lambda self: ()),
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
        ):
            found = asyncio.run(plugin._expand_listing_pages([self._page(module)], 12345))

        self.assertEqual(found, [])


class MultiSiteAuthorTest(unittest.TestCase):
    """一次搜索命中好几个搬运站时，每个站上的作者名都得追，不能只看 best。

    45de 那单 best 是 nudebird 的搬运页（署 By admin、页面里抽不出任何账号），
    另一条 d=0 是 pixibb 的图集页；158d 那单更是 xx.knit.bid 和 pixibb 都写着
    「染三ran3」。以前只按 best 那条链抽名字，别的站上白纸黑字写着的名字没人看。
    """

    @staticmethod
    def _page(module, url, title, distance, status="match"):
        item = module.Candidate(engine="lens", url=url, title=title, source="")
        item.name = title
        item.status = status
        item.distance = distance
        return item

    def _plugin(self, llm=False):
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        config = mock.Mock()
        config.title_author.enabled = llm
        config.title_author.task = "utils"
        config.title_author.model = ""
        config.title_author.timeout = 30
        return module, plugin, config

    def test_lead_pages_skips_accounts_far_matches_and_same_host(self) -> None:
        """只追「网页上没账号、核过图、距离够近」的落点，同域名只留一条。"""
        module, plugin, _config = self._plugin()
        best = self._page(
            module, "https://nudebird.biz/x-maru-on-the-road/", "[X] Maru on the road", 0
        )
        same_host = self._page(
            module, "https://nudebird.biz/tag/bang-dream/", "bang dream Archives", 4
        )
        profile = self._page(module, "https://x.com/chinojam1", "有栖酱", 0)
        profile.platform = "X"
        handled = self._page(module, "https://xx.knit.bid/en/article/1/", "Cosplay] ran3", 0)
        handled.handle = "ran3"
        far = self._page(module, "https://danbooru.donmai.us/posts/6765832", "higuchi madoka", 26)
        gallery_page = self._page(
            module, "https://cosplay.pixibb.com/x/", "染三ran3 - 森亚露露卡", 0
        )

        leads = plugin._lead_pages(
            [best, same_host, profile, handled, far, gallery_page], best
        )

        self.assertEqual([item.url for item in leads], [best.url, gallery_page.url])

    def test_author_from_another_site_is_followed(self) -> None:
        """best 那个站标题里没名字，另一个站写着「染三ran3」：要顺着它追到人。"""
        module, plugin, config = self._plugin()
        best = self._page(
            module,
            "https://nudebird.biz/x-maru-on-the-road/",
            "[X] Maru on the road - Nude Bird",
            0,
        )
        other = self._page(
            module, "https://cosplay.pixibb.com/x/", "染三ran3 - 名侦探光之美少女", 0
        )
        asked: list[str] = []

        async def excerpt(self, url):
            return ""

        async def profile(self, handle):
            asked.append(handle)
            if handle == "ran3ran3ran3":
                return {"screen_name": handle, "name": "染三 ran3", "followers": 24037}
            return {"screen_name": handle, "name": "あんらん", "followers": 1}

        async def media(self, handle, upload):
            return {"url": "https://x.com/ran3ran3ran3/status/123", "distance": 0}

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_fetch_page_html", excerpt),
            mock.patch.object(module.ImageSearcherPlugin, "_profile", profile),
            mock.patch.object(module.ImageSearcherPlugin, "_media_lookup", media),
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
        ):
            result = asyncio.run(plugin._hunt_title_author(best, b"img", [best, other]))

        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "hit")
        self.assertEqual(result["handle"], "ran3ran3ran3")
        self.assertEqual(result["site"], other.url)
        # 标题里剥出来的一句话（[X] Maru on the road）不该拿去查号。
        self.assertTrue(all(not handle.startswith("Maru") for handle in asked))

    def test_model_is_asked_once_for_all_sites(self) -> None:
        """两个站都不带名字时，模型只问一次（一次看完所有页）。"""
        module, plugin, config = self._plugin(llm=True)
        first = self._page(module, "https://a.com/1", "sample page one", 0)
        second = self._page(module, "https://b.com/2", "sample page two", 0)
        calls: list[str] = []

        async def call(name, **kwargs):
            calls.append(str(kwargs.get("prompt") or ""))
            return {
                "success": True,
                "response": '[{"site": "https://b.com/2", "author": "染三ran3"}]',
            }

        plugin_ctx = mock.Mock()
        plugin_ctx.call_capability = call

        async def excerpt(self, url):
            return ""

        async def profile(self, handle):
            if handle == "ran3ran3ran3":
                return {"screen_name": handle, "name": "染三 ran3", "followers": 24037}
            return None

        async def media(self, handle, upload):
            return {"url": "https://x.com/ran3ran3ran3/status/9", "distance": 0}

        with (
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_fetch_page_html", excerpt),
            mock.patch.object(module.ImageSearcherPlugin, "_profile", profile),
            mock.patch.object(module.ImageSearcherPlugin, "_media_lookup", media),
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
            mock.patch.object(module.ImageSearcherPlugin, "ctx", plugin_ctx, create=True),
        ):
            result = asyncio.run(plugin._hunt_title_author(first, b"img", [first, second]))

        self.assertEqual(len(calls), 1)
        self.assertEqual(result["status"], "hit")
        self.assertEqual(result["handle"], "ran3ran3ran3")


class WatermarkPlanTest(unittest.TestCase):
    """水印读哪一次收成一个决策：行为跟以前一样，但理由能说清。

    以前三处各判各的（兜底那段的 needs_watermark、拼图顺带读、重读再判一遍），
    结果页上「没触发」和「触发了没读到」长得一模一样。
    """

    def _plan(self, **kwargs):
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        base = {
            "vision_enabled": True,
            "on_repost": True,
            "has_best": False,
            "has_handle": False,
            "is_drawing": False,
            "has_upload": True,
        }
        base.update(kwargs)
        return plugin._watermark_plan(**base)

    def test_alone_when_repost_page_has_no_account(self) -> None:
        plan = self._plan(has_best=True)
        self.assertEqual(plan["mode"], "alone")
        self.assertTrue(plan["read"])
        self.assertIn("落点没有账号", plan["reason"])

    def test_nothing_when_site_already_gives_an_account(self) -> None:
        plan = self._plan(has_best=True, has_handle=True)
        self.assertEqual(plan["mode"], "none")
        self.assertFalse(plan["read"])
        self.assertIn("本来就有账号", plan["reason"])

    def test_puzzle_when_no_fingerprint_hit(self) -> None:
        plan = self._plan()
        self.assertEqual(plan["mode"], "puzzle")

    def test_repost_switch_off_is_said_out_loud(self) -> None:
        plan = self._plan(has_best=True, on_repost=False)
        self.assertEqual(plan["mode"], "none")
        self.assertIn("watermark_on_repost", plan["reason"])

    def test_drawing_route_and_no_upload_skip(self) -> None:
        self.assertEqual(self._plan(is_drawing=True)["mode"], "none")
        self.assertEqual(self._plan(has_upload=False)["mode"], "none")
        self.assertEqual(self._plan(vision_enabled=False)["mode"], "none")


    def test_helpers_can_be_called_through_an_instance(self) -> None:
        """这两个函数以前都是 staticmethod，加新代码时装饰器挪错位置会当场炸：
        通过实例调用会报 `takes 0 positional arguments`，整单直接失败。
        2026-11-20 上午群里那次「搜图直接失败」就是这么来的，这里用实例调一遍。"""
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        self.assertTrue(
            plugin._should_reread_watermark(
                vision_enabled=True,
                reread_enabled=True,
                had_best=False,
                watermark_post="",
                grok_post="",
            )
        )
        self.assertEqual(
            plugin._watermark_plan(
                vision_enabled=True,
                on_repost=True,
                has_best=False,
                has_handle=False,
                is_drawing=False,
                has_upload=True,
            )["mode"],
            "puzzle",
        )


class SiteNameWatermarkTest(unittest.TestCase):
    """水印读出来的是站点名时，别把它当账号，也别顺着它去查微博。"""

    def test_site_name_watermark_is_dropped(self) -> None:
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        vision = {
            "watermark": "PixiBB",
            "watermark_text": "免费分享 Q群:176675909",
            "watermark_handle": "pixiBB",
            "watermark_url": "https://x.com/pixiBB",
            "watermark_state": "ok",
            "watermark_user_id": "1071945139",
            "watermark_name": "brandy french",
            "watermark_note": "最近十几条带图帖和搜索结果里都没有这张",
            "watermark_readings": [
                {
                    "source": "vision-候选2",
                    "raw": "PixiBB",
                    "handle": "pixiBB",
                    "state": "ok",
                    "name": "brandy french",
                }
            ],
        }
        ordered = [
            module.Candidate(
                engine="lens",
                url="https://cosplay.pixibb.com/coser-detective-precure-moria-ruruka/",
                title="染三ran3: 名侦探光之美少女森亚露露卡",
            )
        ]
        with mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None):
            plugin._drop_site_name_watermarks(vision, ordered)

        self.assertEqual(vision["watermark_handle"], "")
        self.assertEqual(vision["watermark_url"], "")
        self.assertEqual(vision["watermark_readings"], [])
        # 图上确实写着这串字，原文留着，只是不再当账号线索
        self.assertEqual(vision["watermark"], "PixiBB")

    def test_real_account_survives(self) -> None:
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        vision = {
            "watermark": "@ran3ran3ran3",
            "watermark_handle": "ran3ran3ran3",
            "watermark_url": "https://x.com/ran3ran3ran3",
            "watermark_readings": [{"handle": "ran3ran3ran3", "state": "ok"}],
        }
        ordered = [module.Candidate(engine="lens", url="https://xx.knit.bid/en/article/32501/")]
        with mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None):
            plugin._drop_site_name_watermarks(vision, ordered)
        self.assertEqual(vision["watermark_handle"], "ran3ran3ran3")
        self.assertEqual(len(vision["watermark_readings"]), 1)


class ProfileLookupRetryTest(unittest.TestCase):
    """查 X 账号资料失败时：404 直接收手，429／5xx 重试一次，失败要留日志。"""
    class _Response:
        def __init__(self, code: int, payload: dict | None = None) -> None:
            self.status_code = code
            self._payload = payload or {}

        def json(self):
            return self._payload

    def _run(self, responses):
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        seen: list[str] = []
        queue = list(responses)

        class Session:
            def get(self, url, timeout=0):
                seen.append(url)
                return queue.pop(0) if queue else ProfileLookupRetryTest._Response(500)

            def close(self):
                pass

        config = mock.Mock()
        config.plugin.proxy = ""
        with (
            mock.patch.object(module.ImageSearcherPlugin, "config", config, create=True),
            mock.patch.object(module.ImageSearcherPlugin, "_vlog", lambda *a, **k: None),
            mock.patch.object(module.ImageSearcherPlugin, "_PROFILE_RETRY_DELAY", 0),
            mock.patch.object(module, "make_session", lambda proxy: Session()),
        ):
            user = asyncio.run(plugin._profile("ran3ran3ran3"))
        return user, seen

    def test_retries_once_after_server_error(self):
        """9aa1 那单四个变体全静默返回空，才需要靠重试兜住一次抖动。"""
        user, seen = self._run(
            [self._Response(429), self._Response(200, {"user": {"name": "染三 ran3"}})]
        )
        self.assertEqual(user, {"name": "染三 ran3"})
        self.assertEqual(len(seen), 2)

    def test_404_is_not_retried(self):
        user, seen = self._run([self._Response(404)])
        self.assertIsNone(user)
        self.assertEqual(len(seen), 1)

    def test_gives_up_after_second_failure(self):
        user, seen = self._run([self._Response(502), self._Response(503)])
        self.assertIsNone(user)
        self.assertEqual(len(seen), 2)


class ProxyFallbackConfigTest(unittest.TestCase):
    """主代理 + 备代理：`_proxy()` 交出的是线路列表，底层认这个列表才会换线。"""

    def _plugin(self, primary: str, alt: str):
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        config = mock.Mock()
        config.plugin.proxy = primary
        config.plugin.proxy_alt = alt
        plugin._plugin_config_instance = config
        try:
            plugin.config = config
        except AttributeError:
            pass
        return module, plugin

    def test_proxy_alt_is_a_field(self) -> None:
        module = import_plugin()
        self.assertIn("proxy_alt", module.PluginSectionConfig.model_fields)

    def test_primary_then_spare(self) -> None:
        _module, plugin = self._plugin("http://127.0.0.1:6789", "http://127.0.0.1:10809")
        self.assertEqual(
            plugin._proxy(), ["http://127.0.0.1:6789", "http://127.0.0.1:10809"]
        )

    def test_spare_left_empty_means_single_route(self) -> None:
        _module, plugin = self._plugin("http://127.0.0.1:6789", "")
        self.assertEqual(plugin._proxy(), ["http://127.0.0.1:6789"])

    def test_direct_keyword_means_no_proxy(self) -> None:
        _module, plugin = self._plugin("direct", "http://127.0.0.1:10809")
        self.assertEqual(plugin._proxy(), ["http://127.0.0.1:10809"])
        _module, plugin = self._plugin("direct", "direct")
        self.assertEqual(plugin._proxy(), [""])


class VisionRepostRescueTest(unittest.TestCase):
    """s-20261130-1235-4309：视觉挑中的落在转发页，先去翻那个号的带图帖。

    以前这里一句「转发页、图不是她发的」就降级，四条全降、best 变空，后面那条
    「视觉认人后翻带图帖核实」的路一步都没跑。翻到才升 match，翻不到维持降级。
    """

    def _candidate(
        self,
        module,
        *,
        url: str,
        platform: str = "X (Twitter)",
        handle: str = "@moliyuYy",
        distance: int = 32,
    ):
        item = module.Candidate(
            engine="lens", url=url, image_url="https://pbs.twimg.com/media/a.jpg"
        )
        item.platform = platform
        item.handle = handle
        item.distance = distance
        item.status = "suspect"
        item.downgrade = "vision"
        item.note = "视觉复核：疑似同一个人，但那是转发页、图不是她发的，仅供参考"
        return item

    def _stub(self, hit):
        calls: list[str] = []

        class Stub:
            def _vlog(self, *args, **kwargs) -> None:
                pass

            async def _media_lookup(self, handle: str, upload: bytes):
                calls.append(handle)
                return hit

        return Stub(), calls

    def test_promotes_when_the_posts_match(self) -> None:
        module = import_plugin()
        item = self._candidate(module, url="https://x.com/moliyuYy/with_replies")
        stub, calls = self._stub(
            {
                "url": "https://x.com/moliyuYy/status/2125198248872976434",
                "distance": 5,
                "image": "https://pbs.twimg.com/media/x.jpg",
            }
        )
        info = {"downgraded": 1, "picked": [], "picked_images": []}
        degraded = [item]
        asyncio.run(
            module.ImageSearcherPlugin._rescue_vision_repost(
                stub, [item], b"img", info, degraded
            )
        )
        self.assertEqual(calls, ["moliyuYy"])
        self.assertEqual(item.status, "match")
        self.assertEqual(item.distance, 5)
        self.assertIn("找到这张", item.note)
        self.assertEqual(info["downgraded"], 0)
        self.assertEqual(degraded, [])
        self.assertIn("x.com/moliyuYy/status/2125198248872976434", item.url)
        self.assertEqual(info["picked"], ["https://pbs.twimg.com/media/x.jpg"])

    def test_stays_downgraded_when_nothing_is_found(self) -> None:
        module = import_plugin()
        item = self._candidate(module, url="https://x.com/moliyuYy/with_replies")
        stub, _calls = self._stub({"error": "HTTP 404"})
        info = {"downgraded": 1, "picked": [], "picked_images": []}
        degraded = [item]
        asyncio.run(
            module.ImageSearcherPlugin._rescue_vision_repost(
                stub, [item], b"img", info, degraded
            )
        )
        self.assertEqual(item.status, "suspect")
        self.assertEqual(item.downgrade, "vision")
        self.assertEqual(info["downgraded"], 1)
        self.assertEqual(degraded, [item])

    def test_only_the_closest_account_is_looked_up(self) -> None:
        """每条单只翻一条：预算有限，先翻最有可能是本人的那个号。"""
        module = import_plugin()
        far = self._candidate(
            module, url="https://x.com/someone/with_replies", handle="@someone", distance=30
        )
        near = self._candidate(module, url="https://x.com/moliyuYy/with_replies", distance=5)
        stub, calls = self._stub(None)
        asyncio.run(
            module.ImageSearcherPlugin._rescue_vision_repost(
                stub, [far, near], b"img", {"downgraded": 2, "picked": [], "picked_images": []}, [far, near]
            )
        )
        self.assertEqual(calls, ["moliyuYy"])

    def test_non_x_candidates_are_not_looked_up(self) -> None:
        module = import_plugin()
        item = self._candidate(
            module,
            url="https://reddit.com/r/x/comments/1",
            platform="reddit",
            handle="",
            distance=32,
        )
        stub, calls = self._stub(None)
        asyncio.run(
            module.ImageSearcherPlugin._rescue_vision_repost(
                stub, [item], b"img", {"downgraded": 1, "picked": [], "picked_images": []}, [item]
            )
        )
        self.assertEqual(calls, [])


class OwnHandleTest(unittest.TestCase):
    """搬运页标题里的署名不能当「结论已经落到人身上」。

    s-20261208-2038-e152：lens 在 reddit 上距离 0，标题写着
    「Soppo cosplay by Mi Mi Mi (@heyymimimi)」。署名被当成落点账号后，标题作者
    反查、搬运站翻候选号、repost 降级一条都没跑，结论就停在 reddit 页上。
    """

    _URL = "https://www.reddit.com/r/GirlsFrontline2/comments/1wn1g3c/soppo/"
    _TITLE = "Soppo cosplay by Mi Mi Mi (@heyymimimi) : r/GirlsFrontline2"

    def _candidate(self, module, *, url: str = "", title: str = ""):
        return module.Candidate(
            engine="lens",
            url=url or self._URL,
            source="Reddit",
            title=title or self._TITLE,
            distance=0,
            status="match",
        ).finalize()

    def test_signature_handle_is_not_an_own_account(self) -> None:
        module = import_plugin()
        item = self._candidate(module)
        # 账号留着当线索，但不能算落点自己的账号。
        self.assertEqual(item.handle, "@heyymimimi")
        self.assertEqual(module.handles.own_handle(item), "")

    def test_signature_handle_does_not_block_repost_demotion(self) -> None:
        module = import_plugin()
        plugin = module.ImageSearcherPlugin.__new__(module.ImageSearcherPlugin)
        item = self._candidate(module)
        self.assertTrue(plugin._is_repost_result(item))

    def test_own_account_still_counts(self) -> None:
        module = import_plugin()
        plugin = module.ImageSearcherPlugin.__new__(module.ImageSearcherPlugin)
        item = self._candidate(
            module,
            url="https://x.com/ayawan1012/status/1",
            title="",
        )
        self.assertEqual(module.handles.own_handle(item), "@ayawan1012")
        self.assertFalse(plugin._is_repost_result(item))


class RepostScanNoteTest(unittest.TestCase):
    """翻号池的结果不能把「接口报错」写成「谁都没发这张」。

    e92a 那单日志里 @youtiao99 的带图帖 404、X 搜索 503，trace 却写
    「翻过 2 个候选号，谁都没发这张」，看着像查过、确实没有。
    """

    def test_all_failed_is_not_a_negative_finding(self) -> None:
        module = import_plugin()
        note = module.ImageSearcherPlugin._repost_scan_note(
            {"scanned": ["youtiao99", "youmenzi"], "failed": ["youtiao99", "youmenzi"]}
        )
        self.assertIn("接口全都报错", note)
        self.assertNotIn("谁都没发这张", note)

    def test_partial_failure_names_both_sides(self) -> None:
        module = import_plugin()
        note = module.ImageSearcherPlugin._repost_scan_note(
            {"scanned": ["okname", "badname"], "failed": ["badname"]}
        )
        self.assertIn("@badname 没翻成", note)
        self.assertIn("@okname", note)

    def test_clean_scan_says_nobody_posted_it(self) -> None:
        module = import_plugin()
        note = module.ImageSearcherPlugin._repost_scan_note(
            {"scanned": ["a", "b"], "failed": []}
        )
        self.assertIn("谁都没发这张", note)


class LatestTaskScopeTest(unittest.TestCase):
    """「状态」「直发」「更多」不带编号时取本会话最近一单，不各挑各的。

    12-10 11:50 群里 3354956006 搜的那单跑完，11:53 另一个用户查「状态」，
    回的是他自己 11:22 那单；紧接着的「直发」又把 11:22 的结果贴了一遍。
    原因是 `_latest_task` 先按 (会话+用户) 匹配，只要这个人以前搜过一次，
    群里之后别人搜的单永远看不见。
    """

    def _plugin(self, tasks):
        module = import_plugin()
        plugin = object.__new__(module.ImageSearcherPlugin)
        plugin._self_id = ""
        plugin._tasks = store_with(tasks)
        return plugin

    @staticmethod
    def _done(task_id: str, stream: str, user: str, created: float):
        from core.tasks import SearchTask

        return SearchTask(
            task_id=task_id,
            stream_id=stream,
            user_id=user,
            status="done",
            created_at=created,
            finished_at=created + 5,
        )

    def test_recent_in_stream_beats_own_previous(self) -> None:
        now = time.time()
        own = self._done("s-own", "g1", "u1", now - 300)
        other = self._done("s-other", "g1", "u2", now - 60)
        plugin = self._plugin([own, other])
        self.assertEqual(plugin._latest_task("g1", "u1").task_id, "s-other")

    def test_running_task_is_picked(self) -> None:
        """本会话有一单还在跑时，「状态」要回「搜索中」，不能被上一单顶掉。"""
        from core.tasks import SearchTask

        now = time.time()
        own = self._done("s-own", "g1", "u1", now - 300)
        running = SearchTask(
            task_id="s-run", stream_id="g1", user_id="u2", created_at=now - 30
        )
        plugin = self._plugin([own, running])
        self.assertEqual(plugin._latest_task("g1", "u1").task_id, "s-run")

    def test_other_stream_does_not_leak(self) -> None:
        now = time.time()
        mine = self._done("s-mine", "g1", "u1", now - 300)
        elsewhere = self._done("s-elsewhere", "g2", "u2", now - 60)
        plugin = self._plugin([mine, elsewhere])
        self.assertEqual(plugin._latest_task("g1", "u1").task_id, "s-mine")
        self.assertIsNone(plugin._latest_task("g3", "u1"))


if __name__ == "__main__":
    unittest.main()
