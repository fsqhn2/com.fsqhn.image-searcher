"""合并转发节点拼装：重点是没找到匹配时也要带一张参考图。"""

from __future__ import annotations

import json
import unittest

from core import formatting
from core.engines import Candidate, downgrade_kind
from core.formatting import (
    build_engine_forward_nodes,
    build_first_reply,
    build_forward_nodes,
    build_help,
    build_result_forwards,
    build_text_summary,
    count_forward_images,
    engine_groups,
    stale_image_hint,
    ttl_text,
)
from core.tasks import SearchOutcome, SearchTask


def _task(outcome: SearchOutcome) -> SearchTask:
    return SearchTask(
        task_id="s-test",
        stream_id="g1",
        user_id="u1",
        status="done",
        outcome=outcome,
    )


def _images(nodes: list[dict]) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for index, node in enumerate(nodes):
        for part in node.get("content") or []:
            if part.get("type") == "image":
                found.append((index, part.get("content") or ""))
    return found


class HelpPostLineTest(unittest.TestCase):
    """求助帖正文里给出的出处要露在首屏（826c 那单 whos.tv 的最佳答案）。"""

    def _text(self, nodes) -> str:
        return "\n".join(
            part.get("content", "")
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "text"
        )

    def test_clue_names_the_handle_and_gap(self) -> None:
        outcome = SearchOutcome(
            status="not_found",
            best=None,
            candidates=[],
            help_post={
                "status": "clue",
                "host": "whos.tv",
                "page": "https://whos.tv/en/helps/18619",
                "handle": "Ahab_Channel",
                "post": "https://x.com/Ahab_Channel/status/1766582341927891150",
                "distance": 15,
            },
        )
        blocks = build_result_forwards(_task(outcome), command="盆地找鸡")
        text = self._text([node for block in blocks for node in block])
        self.assertIn("@Ahab_Channel", text)
        self.assertIn("whos.tv", text)
        self.assertIn("指纹距离 15", text)
        self.assertIn("1766582341927891150", text)

    def test_hit_says_where_it_came_from(self) -> None:
        outcome = SearchOutcome(
            status="ok",
            best=Candidate(engine="help_post", url="https://x.com/Ahab_Channel/status/1766582341927891150", platform="X (Twitter)", handle="@Ahab_Channel", status="match", distance=0),
            candidates=[],
            help_post={
                "status": "hit",
                "host": "whos.tv",
                "page": "https://whos.tv/en/helps/18619",
                "handle": "Ahab_Channel",
                "post": "https://x.com/Ahab_Channel/status/1766582341927891150",
                "distance": 0,
            },
        )
        text = self._text(build_forward_nodes(_task(outcome), command="盆地找鸡"))
        self.assertIn("出处来自求助帖的回复", text)
        self.assertIn("whos.tv", text)

    def test_unreadable_says_page_cannot_be_read(self) -> None:
        outcome = SearchOutcome(
            status="not_found",
            best=None,
            candidates=[],
            help_post={"status": "unreadable", "host": "whos.tv", "page": "https://whos.tv/en/helps/1"},
        )
        text = self._text(build_forward_nodes(_task(outcome), command="盆地找鸡"))
        self.assertIn("抓不到正文", text)

    def test_nothing_written_when_no_help_post(self) -> None:
        outcome = SearchOutcome(status="not_found", best=None, candidates=[])
        text = self._text(build_forward_nodes(_task(outcome), command="盆地找鸡"))
        self.assertNotIn("求助帖", text)


class MissLayoutWatermarkTest(unittest.TestCase):
    """没搜到的首屏也要露出图上水印和按名字找到的线索（s-20261222-1555）。"""

    def _text(self, blocks) -> str:
        return "\n".join(
            part.get("content", "")
            for block in blocks
            for node in block
            for part in node.get("content") or []
            if part.get("type") == "text"
        )

    def test_watermark_is_shown_when_missing(self) -> None:
        outcome = SearchOutcome(
            status="not_found",
            best=None,
            candidates=[],
            vision={
                "ok": True,
                "checked": 16,
                "watermark": "By绝世愚人",
                "watermark_text": "By绝世愚人",
            },
        )
        text = self._text(build_result_forwards(_task(outcome), command="盆地找鸡"))
        self.assertIn("图上水印：By绝世愚人", text)

    def test_name_hunt_clue_is_shown_when_missing(self) -> None:
        outcome = SearchOutcome(
            status="not_found",
            best=None,
            candidates=[],
            name_hunt={
                "name": "绝世愚人",
                "status": "seen",
                "profiles": [
                    {
                        "platform": "微博",
                        "handle": "6791234567",
                        "name": "绝世愚人",
                        "followers": 52000,
                        "url": "https://weibo.com/u/6791234567",
                    }
                ],
            },
        )
        text = self._text(build_result_forwards(_task(outcome), command="盆地找鸡"))
        self.assertIn("绝世愚人", text)
        self.assertIn("weibo.com/u/6791234567", text)


class ForwardNodesTest(unittest.TestCase):
    def test_best_candidate_image_goes_to_best_node(self) -> None:
        best = Candidate(engine="lens", url="https://x.com/a/status/1", distance=4, status="match")
        best.finalize()
        outcome = SearchOutcome(status="ok", best=best, candidates=[best], image_b64="BESTIMG")
        nodes = build_forward_nodes(_task(outcome), command="麦麦寻人")
        images = _images(nodes)
        self.assertEqual(images, [(0, "BESTIMG")])

    def test_not_found_still_carries_a_reference_image(self) -> None:
        other = Candidate(engine="yandex", url="https://www.pixiv.net/artworks/1", distance=21, status="suspect")
        other.finalize()
        outcome = SearchOutcome(
            status="not_found",
            best=None,
            candidates=[other],
            image_b64="REFIMG",
            image_source=other.image_url,
        )
        nodes = build_forward_nodes(_task(outcome), command="麦麦寻人")
        images = _images(nodes)
        self.assertEqual(images, [(1, "REFIMG")])
        text = "\n".join(
            part.get("content", "")
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertIn("未经指纹确认", text)

    def test_not_found_without_candidates_still_shows_image(self) -> None:
        outcome = SearchOutcome(status="not_found", best=None, candidates=[], image_b64="UPIMG", image_source="upload")
        nodes = build_forward_nodes(_task(outcome), command="麦麦寻人", show_reference=False)
        images = _images(nodes)
        self.assertEqual(images, [(1, "UPIMG")])
        joined = "\n".join(
            part.get("content", "")
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertIn("参考图", joined)

    def test_upload_reference_is_labelled_as_original(self) -> None:
        """一个候选图都没下到时，参考图其实是用户原图，别写成「候选里最近的一张」。"""
        outcome = SearchOutcome(status="not_found", best=None, candidates=[], image_b64="UPIMG", image_source="upload")
        nodes = build_forward_nodes(_task(outcome), command="麦麦寻人", show_reference=False)
        blob = json.dumps(nodes, ensure_ascii=False)
        self.assertIn("这张是你发的原图", blob)
        self.assertNotIn("引擎候选里跟原图最接近的一张", blob)

    def test_footer_carries_the_uploaded_image(self) -> None:
        """群里连着好几单时，页尾再贴一次原图，才知道这堆结果对应哪张。"""
        best = Candidate(engine="lens", url="https://x.com/a/status/1", distance=4, status="match")
        best.finalize()
        outcome = SearchOutcome(
            status="ok",
            best=best,
            candidates=[best],
            image_b64="BESTIMG",
            upload_b64="UPIMG",
        )
        nodes = build_forward_nodes(_task(outcome), command="麦麦寻人")
        self.assertEqual(nodes[-1]["content"][-1], {"type": "image", "content": "UPIMG"})
        self.assertIn("本次搜索的原图", json.dumps(nodes[-1], ensure_ascii=False))

    def test_footer_skips_upload_when_reference_is_the_upload(self) -> None:
        """参考区那张本来就是原图时，页尾不再贴一遍。"""
        outcome = SearchOutcome(
            status="not_found",
            best=None,
            candidates=[],
            image_b64="UPIMG",
            image_source="upload",
            upload_b64="UPIMG",
        )
        nodes = build_forward_nodes(_task(outcome), command="麦麦寻人", show_reference=False)
        self.assertEqual([image for _index, image in _images(nodes)].count("UPIMG"), 1)

    def test_more_reply_does_not_repeat_the_upload(self) -> None:
        """回「更多」是重发一遍详情，原图已经在首次回复里出现过。"""
        best = Candidate(engine="lens", url="https://x.com/a/status/1", distance=4, status="match")
        best.finalize()
        outcome = SearchOutcome(
            status="ok",
            best=best,
            candidates=[best],
            image_b64="BESTIMG",
            upload_b64="UPIMG",
        )
        nodes = build_forward_nodes(_task(outcome), command="麦麦寻人", replay=True)
        blob = json.dumps(nodes, ensure_ascii=False)
        self.assertNotIn("UPIMG", blob)

    def test_footer_without_upload_stays_text_only(self) -> None:
        """旧任务、按图缓存命中的结果没有原图，页尾只剩文字，不能报错。"""
        outcome = SearchOutcome(status="not_found", best=None, candidates=[])
        nodes = build_forward_nodes(_task(outcome), command="麦麦寻人", show_reference=False)
        self.assertEqual(nodes[-1]["content"][-1]["type"], "text")

    def _grouped_outcome(self, *, hit: bool = True) -> SearchOutcome:
        best = Candidate(
            engine="saucenao",
            url="https://www.pixiv.net/artworks/9",
            distance=3,
            status="match",
        )
        lens_a = Candidate(
            engine="lens",
            url="https://www.pixiv.net/artworks/1",
            image_url="https://img.example/1.jpg",
            distance=9,
            status="suspect",
        )
        lens_b = Candidate(
            engine="lens",
            url="https://www.pixiv.net/artworks/2",
            image_url="https://img.example/2.jpg",
            distance=11,
            status="suspect",
        )
        yandex_a = Candidate(
            engine="yandex",
            url="https://x.com/a/status/1",
            image_url="https://img.example/3.jpg",
            distance=12,
            status="suspect",
        )
        for item in (best, lens_a, lens_b, yandex_a):
            item.finalize()
        return SearchOutcome(
            status="ok" if hit else "not_found",
            best=best if hit else None,
            candidates=[lens_a, lens_b, yandex_a, best],
            image_b64="BEST",
            image_source=best.image_url,
        )

    def test_reference_is_grouped_by_engine(self) -> None:
        """没找到时的参考区按引擎分开，每个引擎一个节点，标题带引擎名和条数。"""
        nodes = build_forward_nodes(_task(self._grouped_outcome(hit=False)), command="麦麦寻人")
        text = "\n".join(
            part.get("content", "")
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertIn("▍Google Lens（2 条）", text)
        self.assertIn("▍Yandex（1 条）", text)
        # 最佳匹配那一条不重复出现在参考区
        self.assertEqual(text.count("artworks/9"), 1)

    def test_hit_hides_reference(self) -> None:
        """命中时首次回复只给结论，参考区留给「更多」。"""
        nodes = build_forward_nodes(_task(self._grouped_outcome()), command="麦麦寻人")
        text = "\n".join(
            part.get("content", "")
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertNotIn("▍Google Lens", text)
        self.assertNotIn("▍Yandex", text)
        self.assertIn("pixiv.net/artworks/9", text)

    def test_footer_carries_task_id(self) -> None:
        """首次回复要给出任务编号，用户靠它回「更多」定位到具体那一次。"""
        task = _task(self._grouped_outcome())
        nodes = build_forward_nodes(task, command="麦麦寻人", ttl_minutes=1440)
        text = "\n".join(
            part.get("content", "")
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertIn(task.task_id, text)
        self.assertIn("1 天", text)
        self.assertIn("更多", text)

    def test_footer_offers_force_research_after_more(self) -> None:
        """页脚在「更多」后面给出重搜入口：缓存秒回时也知道怎么强制重跑。"""
        task = _task(self._grouped_outcome())
        nodes = build_forward_nodes(task, command="麦麦寻人", ttl_minutes=1440)
        text = "\n".join(
            part.get("content", "")
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertIn("重搜", text)
        self.assertGreater(text.index("重搜"), text.index("更多"))

    def test_ttl_text_reads_in_human_units(self) -> None:
        self.assertEqual(ttl_text(15), "15 分钟")
        self.assertEqual(ttl_text(60), "1 小时")
        self.assertEqual(ttl_text(90), "1.5 小时")
        self.assertEqual(ttl_text(1440), "1 天")
        self.assertEqual(ttl_text(2880), "2 天")

    def test_first_reply_carries_one_image_per_engine(self) -> None:
        """没找到时首次回复：每个引擎最接近的那张带图，其余候选只列文字。"""
        outcome = self._grouped_outcome(hit=False)
        outcome.images = {"https://img.example/1.jpg": "LENS1", "https://img.example/3.jpg": "YANDEX1"}
        nodes = build_forward_nodes(_task(outcome), command="麦麦寻人")
        self.assertEqual(_images(nodes), [(1, "BEST"), (2, "LENS1"), (3, "YANDEX1")])

    def test_more_reply_carries_every_candidate_image(self) -> None:
        outcome = self._grouped_outcome(hit=False)
        outcome.images = {
            "https://img.example/1.jpg": "LENS1",
            "https://img.example/2.jpg": "LENS2",
            "https://img.example/3.jpg": "YANDEX1",
        }
        nodes = build_forward_nodes(_task(outcome), command="麦麦寻人", limit=10, replay=True)
        self.assertEqual(
            _images(nodes),
            [(1, "BEST"), (2, "LENS1"), (2, "LENS2"), (3, "YANDEX1")],
        )

    def test_engine_limit_caps_candidates_per_engine(self) -> None:
        nodes = build_forward_nodes(_task(self._grouped_outcome(hit=False)), command="麦麦寻人", limit=1)
        text = "\n".join(
            part.get("content", "")
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertIn("▍Google Lens（1 条）", text)
        self.assertNotIn("artworks/2", text)

    def test_every_engine_group_shows_its_closest_image(self) -> None:
        """参考图同时是某个引擎最接近的那张时，该引擎分组里也要再给一次。"""
        outcome = self._grouped_outcome()
        outcome.best = None
        outcome.status = "not_found"
        outcome.image_b64 = "REF"
        outcome.image_source = "https://img.example/1.jpg"
        outcome.images = {"https://img.example/1.jpg": "REF", "https://img.example/3.jpg": "YANDEX1"}
        nodes = build_forward_nodes(_task(outcome), command="麦麦寻人")
        self.assertEqual(_images(nodes), [(1, "REF"), (2, "REF"), (3, "YANDEX1")])

    def test_engine_group_sorted_by_distance(self) -> None:
        """组内按指纹距离从近到远排，第一条就是该引擎最接近的那张。"""
        outcome = self._grouped_outcome(hit=False)
        lens_one = next(item for item in outcome.candidates if item.url.endswith("/1"))
        lens_two = next(item for item in outcome.candidates if item.url.endswith("/2"))
        lens_one.distance, lens_two.distance = 15, 6
        nodes = build_forward_nodes(_task(outcome), command="麦麦寻人", limit=1)
        text = "\n".join(
            part.get("content", "")
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertIn("artworks/2", text)
        self.assertNotIn("artworks/1", text)

    def test_engine_forward_carries_best_only_on_first_batch(self) -> None:
        """图多时按引擎拆成多条，最佳匹配只在第一条出现，页脚只在最后一条。"""
        outcome = self._grouped_outcome()
        outcome.images = {
            "https://img.example/1.jpg": "LENS1",
            "https://img.example/2.jpg": "LENS2",
            "https://img.example/3.jpg": "YANDEX1",
        }
        groups = engine_groups(outcome, outcome.best, 10)
        self.assertTrue(groups)
        engine, items = groups[0]
        first = build_engine_forward_nodes(
            _task(outcome), engine, items, command="麦麦寻人", part=(1, 2), with_best=True
        )
        last = build_engine_forward_nodes(
            _task(outcome), groups[-1][0], groups[-1][1], command="麦麦寻人", part=(2, 2), include_footer=True
        )
        first_text = "\n".join(
            part.get("content", "")
            for node in first
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        last_text = "\n".join(
            part.get("content", "")
            for node in last
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertIn("1/2", first_text)
        self.assertIn("平台", first_text)  # 最佳匹配块在第一批
        self.assertIn("以上为全部参考结果", last_text)
        self.assertNotIn("平台", last_text)
        # 第一批的图只来自本批候选（含最佳匹配那张），不重复
        self.assertEqual(_images(first)[0], (1, "BEST"))

    def test_header_follows_configured_command(self) -> None:
        """指令可配置，转发标题也要跟着改，不能写死默认名。"""
        outcome = SearchOutcome(status="ok", best=None, candidates=[], image_b64="")
        nodes = build_forward_nodes(_task(outcome), command="示例指令")
        header = nodes[0]["content"][0]["content"]
        self.assertTrue(header.startswith("🔍 示例指令结果"))
        # 标题并进结论节点，别单独占一个只有一行字的节点
        self.assertIn("未找到可靠出处", header)

    def test_header_uses_nickname_but_footer_keeps_command(self) -> None:
        """页眉显示转发昵称，页脚的「回复「xx 更多」」必须还是真指令。

        生产里指令是「盆地找鸡」、昵称是「盆地寻人」：页眉跟着昵称变，但用户照
        页脚抄的那句必须能触发，不能换成昵称（s-20261124-1648-f5a9）。
        """
        nodes = build_forward_nodes(
            _task(self._grouped_outcome()),
            command="盆地找鸡",
            header_name="盆地寻人",
        )
        first_line = nodes[0]["content"][0]["content"].split("\n", 1)[0]
        self.assertEqual(first_line, "🔍 盆地寻人结果")
        text = "\n".join(
            part.get("content", "")
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertIn("「盆地找鸡 更多 s-test」", text)
        self.assertIn("「盆地找鸡 重搜」", text)

    def test_first_reply_header_follows_nickname(self) -> None:
        """首次回复走普通图文时，页眉同样用昵称。"""
        text, _images = build_first_reply(
            _task(self._grouped_outcome()),
            command="盆地找鸡",
            header_name="盆地寻人",
        )
        self.assertTrue(text.startswith("🔍 盆地寻人结果"))
        self.assertIn("「盆地找鸡 更多", text)


        """uin 为空时 QQ 端会提示消息异常，所以每个节点都要带 user_id。"""
        outcome = SearchOutcome(status="not_found", best=None, candidates=[], image_b64="", image_source="")
        nodes = build_forward_nodes(_task(outcome), command="麦麦寻人", user_id="2377510578")
        self.assertTrue(all(node.get("user_id") == "2377510578" for node in nodes))
        self.assertGreaterEqual(len(nodes), 2)


class CandidateAccountTest(unittest.TestCase):
    def test_unverified_candidate_hides_account(self) -> None:
        item = Candidate(
            engine="lens",
            url="https://x.com/someone",
            handle="@someone",
            name="Someone",
            status="unverified",
            note="插画路线参考，未做指纹比对",
        )
        item.finalize()
        outcome = SearchOutcome(status="not_found", best=None, candidates=[item])
        text = build_text_summary(_task(outcome), command="麦麦寻人")
        self.assertIn("账号未确认", text)
        self.assertNotIn("@someone", text)

    def test_matched_candidate_keeps_account(self) -> None:
        item = Candidate(engine="lens", url="https://x.com/someone", handle="@someone", distance=4, status="match")
        item.finalize()
        outcome = SearchOutcome(status="ok", best=item, candidates=[item])
        text = build_text_summary(_task(outcome), command="麦麦寻人")
        self.assertIn("@someone", text)


class WeiboPostRenderTest(unittest.TestCase):
    """转载页反查出的微博帖当结论时，名字/账号/链接三行都得在。"""

    def _weibo_outcome(self) -> SearchOutcome:
        item = Candidate(
            engine="weibo_post",
            url="https://weibo.com/2727362643/Rr1ciyuH8",
            image_url="https://wx1.sinaimg.cn/large/abc.jpg",
            distance=1,
            status="match",
            note="转载页正文反查到原帖，配图指纹距离 1",
            platform="微博",
            name="G44不会受伤",
            handle="2727362643",
        ).finalize()
        return SearchOutcome(status="ok", best=item, candidates=[item])

    def test_identity_lines_survive(self) -> None:
        text = build_text_summary(_task(self._weibo_outcome()), command="盆地找鸡")
        self.assertIn("🌐 平台：微博", text)
        self.assertIn("🔍 匹配：转载页正文反查到原帖", text)
        self.assertIn("👤 名字：G44不会受伤", text)
        self.assertIn("🆔 账号：2727362643", text)
        self.assertIn("https://weibo.com/2727362643/Rr1ciyuH8", text)

    def test_has_handle_so_no_repost_mislabel(self) -> None:
        text = build_text_summary(_task(self._weibo_outcome()), command="盆地找鸡")
        self.assertNotIn("不是作者主页", text)


class EtaTextTest(unittest.TestCase):
    def test_running_task_uses_given_eta(self) -> None:
        task = SearchTask(task_id="s-test", stream_id="g1", user_id="u1", status="running")
        text = build_text_summary(task, command="麦麦寻人", eta_text="约 2 分钟")
        self.assertIn("约 2 分钟", text)
        self.assertNotIn("40 秒", text)


class StaleImageHintTest(unittest.TestCase):
    def test_hint_mentions_minutes_and_msg_id(self) -> None:
        text = stale_image_hint(15_600)
        self.assertIn("260 分钟", text)
        self.assertIn("msg_id", text)
        self.assertIn("引用", text)
        self.assertIn("不是图片服务故障", text)

    def test_under_one_minute_rounds_up(self) -> None:
        self.assertIn("1 分钟", stale_image_hint(30))


class GrokReferenceTest(unittest.TestCase):
    """Grok 给的帖子配图对不上时，链接仍要放出来，但必须标明是存疑参考。"""
    def test_account_tier_keeps_post_as_reference(self) -> None:
        outcome = SearchOutcome(
            status="ok",
            best=None,
            candidates=[],
            grok={
                "tier": "account",
                "handle": "mian84232594",
                "post_url": "https://x.com/mian84232594/status/1",
                "reason": "帖子配图对不上（最近距离 28），帖子只当参考",
            },
            total_candidates=0,
        )
        text = build_text_summary(_task(outcome), command="盆地找鸡")
        self.assertIn("没核到原帖", text)
        self.assertIn("存疑参考", text)
        self.assertIn("https://x.com/mian84232594/status/1", text)
        self.assertIn("请自行核对", text)

    def test_account_without_post_has_no_reference_line(self) -> None:
        outcome = SearchOutcome(
            status="ok",
            best=None,
            candidates=[],
            grok={"tier": "account", "handle": "catxiu233", "post_url": "", "reason": "名字对上了"},
            total_candidates=0,
        )
        text = build_text_summary(_task(outcome), command="盆地找鸡")
        self.assertIn("catxiu233", text)
        self.assertNotIn("存疑参考", text)

    def test_reference_image_comes_from_closest_tweet_photo(self) -> None:
        """Grok 帖子核对失败时，参考图用帖子里距离最近的那张，并说明来源。"""
        ref = "https://pbs.twimg.com/media/abc.jpg"
        outcome = SearchOutcome(
            status="ok",
            best=None,
            candidates=[],
            grok={
                "tier": "account",
                "handle": "mian84232594",
                "post_url": "https://x.com/mian84232594/status/1",
                "reference_url": ref,
                "distance": 20,
                "reason": "帖子配图对不上（最近距离 20），帖子只当参考",
            },
            image_b64="AAAA",
            image_source=ref,
            total_candidates=0,
        )
        nodes = build_forward_nodes(_task(outcome), command="盆地找鸡")
        blob = json.dumps(nodes, ensure_ascii=False)
        self.assertIn("Grok 帖子配图里跟原图最接近", blob)
        # 距离要写在图上，免得把这张图当成结论。
        self.assertIn("指纹距离 20", blob)
        self.assertIn("不是同一张", blob)

    def test_reference_image_on_hit_is_the_matched_photo(self) -> None:
        """找到原帖那单也得带图：命中的帖子配图直接当参考图，别再写「没有可用的候选图」。"""
        ref = "https://pbs.twimg.com/media/HWuoYYraMAAnwqS.jpg"
        outcome = SearchOutcome(
            status="ok",
            best=None,
            candidates=[],
            grok={
                "tier": "post",
                "handle": "Banbanko_",
                "post_url": "https://x.com/Banbanko_/status/2119974818808492177",
                "reference_url": ref,
                "distance": 0,
                "verified": "hit",
                "reason": "帖子配图对得上（距离 0）",
            },
            image_b64="AAAA",
            image_source=ref,
            total_candidates=0,
        )
        blob = json.dumps(build_forward_nodes(_task(outcome), command="盆地找鸡"), ensure_ascii=False)
        self.assertIn("Grok 帖子配图里跟原图最接近", blob)
        self.assertIn("同一张", blob)
        self.assertNotIn("没有可用的候选图", blob)

    def test_reference_image_reports_candidate_distance(self) -> None:
        """参考图来自候选池时，也要标出它跟原图的距离。"""
        item = Candidate(
            engine="lens",
            url="https://example.com/a",
            image_url="https://img/a.jpg",
            distance=22,
            status="mismatch",
        )
        outcome = SearchOutcome(
            status="not_found",
            best=None,
            candidates=[item],
            image_b64="AAAA",
            image_source="https://img/a.jpg",
            total_candidates=1,
        )
        nodes = build_forward_nodes(_task(outcome), command="盆地找鸡")
        blob = json.dumps(nodes, ensure_ascii=False)
        self.assertIn("候选里跟原图最接近的一张", blob)
        self.assertIn("指纹距离 22", blob)

    def test_reference_from_downgraded_vision_pick_is_labelled_vision(self) -> None:
        """视觉挑中但被降级的那张当参考图时，也要写「视觉方案挑中的那张」。"""
        item = Candidate(
            engine="lens",
            url="https://nowbestshirt.com/p/1",
            image_url="https://img/p.jpg",
            distance=24,
            status="suspect",
        )
        item.note = "视觉复核：疑似同一个人，但来自电商商品页（指纹距离 24），仅供参考"
        outcome = SearchOutcome(
            status="not_found",
            best=None,
            candidates=[item],
            image_b64="AAAA",
            image_source="https://img/p.jpg",
            vision={"ok": True, "picked": [], "picked_images": ["https://img/p.jpg"], "downgraded": 1},
            total_candidates=1,
        )
        blob = json.dumps(build_forward_nodes(_task(outcome), command="盆地找鸡"), ensure_ascii=False)
        self.assertIn("视觉方案挑中的那张", blob)
        self.assertIn("指纹距离 24", blob)

    def test_x_profile_image_is_treated_as_avatar_even_without_flag(self) -> None:
        """s-20261106-1642：X 头像地址没被旧版识别，视觉还把它当成命中。"""
        item = Candidate(
            engine="lens",
            url="https://x.com/lonely82089351",
            title="lonely (@lonely82089351) / X",
            image_url="https://pbs.twimg.com/profile_images/2062750521325391872/Gk7_NOC2_400x400.jpg",
            distance=22,
            status="suspect",
        )
        item.note = "视觉复核：疑似同一个人，但没在 @lonely82089351 最近的带图帖里翻到这张，仅供参考"
        outcome = SearchOutcome(
            status="not_found",
            best=None,
            candidates=[item],
            image_b64="AAAA",
            image_source=item.image_url,
            total_candidates=1,
        )
        blob = json.dumps(build_forward_nodes(_task(outcome), command="盆地找鸡"), ensure_ascii=False)
        self.assertIn("另有 1 条是站点账号头像", blob)
        self.assertIn("这张是站点账号头像", blob)
        self.assertNotIn("最接近的一条", blob)
        self.assertNotIn("同角色或同款服装", blob)

    def test_reference_at_distance_zero_is_not_called_different(self) -> None:
        """距离 0 就是同一张，不能写成「不是同一张」。"""
        item = Candidate(
            engine="lens",
            url="https://x.com/someone",
            image_url="https://img/a.jpg",
            distance=0,
            status="suspect",
            note="指纹一致（距离 0），但这是 X 的账号主页，不是哪条帖子",
        )
        outcome = SearchOutcome(
            status="not_found",
            best=None,
            candidates=[item],
            image_b64="AAAA",
            image_source="https://img/a.jpg",
            total_candidates=1,
        )
        blob = json.dumps(build_forward_nodes(_task(outcome), command="盆地找鸡"), ensure_ascii=False)
        self.assertIn("指纹距离 0", blob)
        self.assertNotIn("不是同一张", blob)

    def test_avatar_reference_is_labelled_as_avatar(self) -> None:
        """参考图本身是头像命中时，要写清是账号头像，而不是「最接近的一张」。"""
        item = Candidate(
            engine="lens",
            url="https://dzmm.ai/user/x/following",
            image_url="https://pxlorbit.com/avatar/a.png",
            distance=0,
            status="suspect",
            avatar=True,
        )
        item.note = "视觉复核：疑似同一个人，但那是dzmm.ai上的页面、不是作者主页（指纹距离 0）"
        outcome = SearchOutcome(
            status="not_found",
            best=None,
            candidates=[item],
            image_b64="AAAA",
            image_source="https://pxlorbit.com/avatar/a.png",
            total_candidates=1,
        )
        blob = json.dumps(build_forward_nodes(_task(outcome), command="盆地找鸡"), ensure_ascii=False)
        self.assertIn("这张是站点账号头像", blob)
        self.assertIn("页面里看不到它", blob)
        self.assertNotIn("不是同一张", blob)

    def test_reference_image_from_vision_is_labelled(self) -> None:
        """参考图是视觉方案挑的那张时，标题要写明，别让人以为是引擎直接搜到的。"""
        item = Candidate(
            engine="lens",
            url="https://example.com/a",
            image_url="https://img/v.jpg",
            distance=19,
            status="suspect",
            note="视觉复核：疑似同一个人，仅供参考",
        )
        outcome = SearchOutcome(
            status="not_found",
            best=None,
            candidates=[item],
            vision={
                "ok": True,
                "checked": 10,
                "picked": ["https://img/v.jpg"],
                "downgraded": 1,
                "reason": "同款服装",
            },
            image_b64="VIS",
            image_source="https://img/v.jpg",
            total_candidates=1,
        )
        nodes = build_forward_nodes(_task(outcome), command="盆地找鸡")
        blob = json.dumps(nodes, ensure_ascii=False)
        self.assertIn("视觉方案挑中的那张", blob)
        self.assertNotIn("不是视觉方案挑的", blob)

    def test_reference_image_says_when_it_is_neither_vision_nor_grok(self) -> None:
        item = Candidate(
            engine="lens",
            url="https://example.com/a",
            image_url="https://img/a.jpg",
            distance=25,
            status="mismatch",
        )
        outcome = SearchOutcome(
            status="not_found",
            best=None,
            candidates=[item],
            vision={"ok": True, "checked": 8, "picked": [], "downgraded": 0, "reason": "都不像"},
            image_b64="AAAA",
            image_source="https://img/a.jpg",
            total_candidates=1,
        )
        nodes = build_forward_nodes(_task(outcome), command="盆地找鸡")
        blob = json.dumps(nodes, ensure_ascii=False)
        self.assertIn("不是视觉方案挑的，也不是 Grok 给的", blob)

    def test_footer_explains_grok_reference_image(self) -> None:
        ref = "https://pbs.twimg.com/media/abc.jpg"
        outcome = SearchOutcome(
            status="ok",
            best=None,
            candidates=[],
            grok={"tier": "account", "handle": "x", "post_url": "https://x.com/x/status/1",
                  "reference_url": ref, "reason": "对不上"},
            image_b64="AAAA",
            image_source=ref,
            total_candidates=0,
        )
        nodes = build_forward_nodes(_task(outcome), command="盆地找鸡")
        blob = json.dumps(nodes, ensure_ascii=False)
        self.assertIn("Grok 给的帖子里跟原图最接近的一张", blob)


class TwoSuggestionsTest(unittest.TestCase):
    """视觉和 Grok 同时给出结论时，两张图都要发。"""

    def _make_outcome(self, with_grok_image: bool) -> SearchOutcome:
        best = Candidate(
            engine="lens",
            url="https://x.com/a/status/1",
            distance=6,
            status="vision",
            image_url="https://img/vision.jpg",
        )
        return SearchOutcome(
            status="ok",
            best=best,
            candidates=[best],
            image_b64="VIS",
            image_source="https://img/vision.jpg",
            grok_image_b64="GROK" if with_grok_image else "",
            grok={
                "tier": "account",
                "handle": "someone",
                "post_url": "https://x.com/someone/status/2",
                "reference_url": "https://img/grok.jpg",
                "reason": "帖子配图对不上（最近距离 20），帖子只当参考",
            },
            total_candidates=1,
        )

    def test_both_images_are_sent(self) -> None:
        nodes = build_forward_nodes(_task(self._make_outcome(True)), command="盆地找鸡")
        images = [
            part.get("content")
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "image"
        ]
        self.assertIn("VIS", images)
        self.assertIn("GROK", images)

    def test_only_vision_image_when_grok_has_none(self) -> None:
        nodes = build_forward_nodes(_task(self._make_outcome(False)), command="盆地找鸡")
        images = [
            part.get("content")
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "image"
        ]
        self.assertEqual(images, ["VIS"])

    def test_vision_best_stays_in_reference_groups(self) -> None:
        """结论说「见参考区」，那条就得真的在参考区里。"""
        outcome = self._make_outcome(False)
        groups = engine_groups(outcome, outcome.best, 8)
        flat = [item for _, items in groups for item in items]
        self.assertIn(outcome.best, flat)


class SplitForwardsTest(unittest.TestCase):
    """视觉、Grok、页脚各自成一条，方便对照，不再挤在同一条转发里。"""

    def _make_outcome(self, *, with_grok: bool = True, best: bool = True) -> SearchOutcome:
        item = Candidate(
            engine="baidu",
            url="https://www.douyin.com/note/123",
            distance=27,
            status="vision",
            note="视觉复核：同一个人（距离 27）",
            handle="someone",
        )
        item.finalize()
        outcome = SearchOutcome(
            status="ok",
            best=item if best else None,
            candidates=[item],
            image_b64="VISIMG",
            image_source=item.image_url,
            grok={
                "ok": True,
                "tier": "account" if with_grok else "none",
                "handle": "someone",
                "post_url": "https://x.com/someone/status/1",
                "reference_url": "https://pbs.twimg.com/media/AAA.jpg",
                "distance": 25,
                "reason": "帖子配图对不上（最近距离 25），帖子只当参考",
            }
            if with_grok
            else None,
        )
        outcome.grok_image_b64 = "GROKIMG"
        return outcome

    def test_vision_and_grok_split_into_three_messages(self) -> None:
        blocks = build_result_forwards(_task(self._make_outcome()), command="盆地找鸡")
        self.assertEqual(len(blocks), 3)

        vision_text = blocks[0][0]["content"][0]["content"]
        self.assertIn("视觉复核认为是同一个人", vision_text)
        self.assertIn("可能认错", vision_text)
        self.assertEqual(
            [p["content"] for p in blocks[0][0]["content"] if p["type"] == "image"], ["VISIMG"]
        )

        grok_text = "\n".join(
            part["content"] for part in blocks[1][0]["content"] if part["type"] == "text"
        )
        self.assertIn("Grok 核对", grok_text)
        self.assertIn("someone", grok_text)
        self.assertIn("不是同一张", grok_text)
        self.assertEqual(
            [p["content"] for p in blocks[1][0]["content"] if p["type"] == "image"], ["GROKIMG"]
        )

        footer = blocks[2][0]["content"][0]["content"]
        self.assertIn("任务编号", footer)

    def test_not_found_puts_conclusion_first_and_keeps_grok_after_engines(self) -> None:
        outcome = self._make_outcome(best=False)
        blocks = build_result_forwards(_task(outcome), command="盆地找鸡")
        # 没搜到时只发一条：先说没搜到，引擎各一条，视觉/Grok 跟在后面，页脚收尾。
        self.assertEqual(len(blocks), 1)
        nodes = blocks[0]
        first = nodes[0]["content"][0]["content"]
        self.assertTrue(first.startswith("[s-test] "), first)
        self.assertIn("⚠️ 没搜到", first)
        blob = "\n".join(
            part["content"]
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertIn("Grok", blob)
        self.assertIn("@someone", blob)
        self.assertLess(blob.index("没搜到"), blob.index("Grok"))
        self.assertIn("任务编号", nodes[-1]["content"][0]["content"])

    def test_grok_found_post_does_not_contradict_with_not_found(self) -> None:
        """Grok 已给出原帖时，尾部再说「未找到可靠出处」就是自相矛盾（s-20261106-1659）。"""
        item = Candidate(
            engine="lens",
            url="https://x.com/other/status/1",
            image_url="https://img/a.jpg",
            distance=22,
            status="mismatch",
        )
        outcome = SearchOutcome(
            status="ok",
            best=None,
            candidates=[item],
            grok={
                "ok": True,
                "tier": "post",
                "handle": "Wunaijiangonly",
                "post_url": "https://x.com/Wunaijiangonly/status/2118547517633933360",
                "distance": 0,
                "reason": "翻了该号的带图帖子，这张图就在里面",
            },
            image_b64="AAAA",
            image_source="upload",
            total_candidates=1,
        )
        blocks = build_result_forwards(_task(outcome), command="盆地找鸡")
        blob = "\n".join(
            part["content"]
            for block in blocks
            for node in block
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertIn("找到 X 上的原帖", blob)
        self.assertIn("见上一条", blob)
        self.assertNotIn("未找到可靠出处", blob)

    def test_not_found_suspects_say_distance_range(self) -> None:
        """未找到时的疑似条目要说清是同角色/同款，并标出指纹距离区间。"""
        low = Candidate(engine="yandex", url="https://example.com/a", distance=24, status="suspect")
        low.finalize()
        high = Candidate(engine="yandex", url="https://example.com/b", distance=31, status="suspect")
        high.finalize()
        outcome = SearchOutcome(
            status="not_found",
            candidates=[low, high],
            total_candidates=2,
        )
        blocks = build_result_forwards(_task(outcome), command="盆地找鸡")
        head = blocks[0][0]["content"][0]["content"]
        self.assertIn("没搜到", head)
        self.assertIn("共 2 条结果", head)
        self.assertIn("距离 24", head)
        self.assertNotIn("疑似同图", head)
        # 同一引擎只摆最近的一条，另一条留到「更多」里。
        yandex_nodes = [
            node
            for node in blocks[0][1:]
            if "Yandex" in str(node.get("content")[0].get("content"))
        ]
        self.assertEqual(len(yandex_nodes), 1)
        text = "\n".join(
            str(part.get("content"))
            for part in yandex_nodes[0]["content"]
            if part.get("type") == "text"
        )
        self.assertIn("example.com/a", text)
        self.assertNotIn("example.com/b", text)

    def test_avatar_hits_are_not_counted_as_same_character(self) -> None:
        """头像命中不算「同角色或同款服装」，note 被视觉改写后也要认出来。"""
        avatar = Candidate(
            engine="lens",
            url="https://dzmm.ai/user/following",
            distance=0,
            status="suspect",
            avatar=True,
        )
        avatar.finalize()
        # 视觉降级会覆盖 note，头像标记必须还在。
        avatar.note = "视觉复核：疑似同一个人，但那是dzmm.ai上的页面、不是作者主页（指纹距离 0）"
        other = Candidate(engine="yandex", url="https://example.com/a", distance=26, status="suspect")
        other.finalize()
        outcome = SearchOutcome(
            status="not_found",
            candidates=[avatar, other],
            total_candidates=2,
        )
        nodes = build_forward_nodes(_task(outcome), command="盆地找鸡", replay=True)
        tail = "\n".join(
            part["content"]
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertIn("另有 1 条是站点账号头像", tail)
        self.assertIn("指纹对上了，但那是头像不是原帖", tail)
        self.assertIn("另有 1 条是同角色或同款服装的图", tail)
        self.assertNotIn("另有 2 条", tail)

    def test_three_messages_fit_in_one_forward(self) -> None:
        """三条合起来只有两张图，能塞进同一条合并转发（NapCat 单条约 6 张）。"""
        blocks = build_result_forwards(_task(self._make_outcome()), command="盆地找鸡")
        merged = [node for block in blocks for node in block]
        self.assertEqual(len(merged), 3)
        self.assertEqual(count_forward_images(merged), 2)
        self.assertLessEqual(count_forward_images(merged), 6)

    def test_no_fallback_content_stays_single_message(self) -> None:
        outcome = self._make_outcome(with_grok=False, best=False)
        outcome.grok = {"ok": True, "tier": "none", "error": ""}
        blocks = build_result_forwards(_task(outcome), command="盆地找鸡")
        self.assertEqual(len(blocks), 1)


class MissLayoutTest(unittest.TestCase):
    """没搜到时：结论打头，引擎各一条带图，视觉与 Grok 各一条并说清做了什么。"""

    def _make_outcome(self) -> SearchOutcome:
        lens = Candidate(
            engine="lens",
            url="https://shop.example/p/1",
            image_url="https://img/lens.jpg",
            distance=20,
            status="suspect",
            platform="shop.example",
            name="Susin",
        )
        lens.finalize()
        sauce = Candidate(
            engine="saucenao",
            url="https://pixiv.example/art/5",
            image_url="https://img/sauce.jpg",
            similarity=44.2,
            status="suspect",
            platform="pixiv.net",
            name="鳴",
        )
        sauce.finalize()
        outcome = SearchOutcome(
            status="not_found",
            best=None,
            candidates=[lens, sauce],
            images={"https://img/lens.jpg": "LENSIMG", "https://img/sauce.jpg": "SAUCEIMG"},
            total_candidates=68,
            engine_counts={"lens": 60, "yandex": 113, "baidu": 30, "saucenao": 8},
            vision={
                "ok": True,
                "checked": 16,
                "picked_images": ["https://img/lens.jpg"],
                "downgraded": 5,
                "reason": "银发双马尾、黑色长手套",
                "model": "m",
                "error": "",
                "elapsed": 8.5,
            },
            grok={
                "ok": True,
                "tier": "account",
                "handle": "nprcie",
                "name": "n",
                "post_url": "https://x.com/nprcie/status/1",
                "distance": 28,
                "reason": "帖子配图对不上（最近距离 28），帖子只当参考",
                "tools": ["x_user_search", "x_semantic_search", "x_keyword_search"],
                "hints": 8,
                "checked_posts": 2,
                "verified": "miss",
            },
        )
        outcome.grok_image_b64 = "GROKIMG"
        return outcome

    def _text(self, node: dict) -> str:
        return "\n".join(
            str(part.get("content")) for part in node.get("content") or [] if part.get("type") == "text"
        )

    def _images(self, node: dict) -> list[str]:
        return [part["content"] for part in node.get("content") or [] if part.get("type") == "image"]

    def test_headline_and_order(self) -> None:
        blocks = build_result_forwards(_task(self._make_outcome()), command="盆地找鸡")
        self.assertEqual(len(blocks), 1)
        nodes = blocks[0]
        head = self._text(nodes[0])
        self.assertTrue(head.startswith("[s-test] "), head)
        self.assertIn("⚠️ 没搜到", head)
        self.assertIn("共 211 条原始结果、去重后 68 条", head)
        self.assertIn("距离 20", head)
        # 引擎 → 视觉 → Grok → 页脚
        order = [self._text(node)[:12] for node in nodes]
        self.assertTrue(any(text.startswith("▍Google Lens") for text in order))
        self.assertTrue(any(text.startswith("▍SauceNAO") for text in order))
        self.assertTrue(any(text.startswith("🧠 视觉复核") for text in order))
        self.assertTrue(any(text.startswith("🔎 Grok") for text in order))
        self.assertIn("任务编号", self._text(nodes[-1]))

    def test_ai_probability_in_headline(self) -> None:
        """没搜到时把 AI 生成概率摆进结论：只多这一行，匹配路线仍只留在「更多」。"""
        outcome = self._make_outcome()
        outcome.ai = {"ok": True, "score": 0.001, "error": ""}
        head = self._text(build_result_forwards(_task(outcome), command="盆地找鸡")[0][0])
        self.assertIn("🤖 AI 生成概率：0.1%（大概率真人拍摄）", head)
        self.assertNotIn("匹配路线", head)

    def test_ai_probability_flagged_when_likely_generated(self) -> None:
        outcome = self._make_outcome()
        outcome.ai = {"ok": True, "score": 0.93, "error": ""}
        head = self._text(build_result_forwards(_task(outcome), command="盆地找鸡")[0][0])
        self.assertIn("疑似 AI 生成", head)

    def test_ai_line_absent_when_detection_not_run(self) -> None:
        """检测没跑或失败时不写：结论里多一句「未执行」只是占地。"""
        outcome = self._make_outcome()
        outcome.ai = None
        head = self._text(build_result_forwards(_task(outcome), command="盆地找鸡")[0][0])
        self.assertNotIn("AI 生成概率", head)
        self.assertNotIn("AI 检测", head)

    def test_each_engine_one_entry_with_image(self) -> None:
        nodes = build_result_forwards(_task(self._make_outcome()), command="盆地找鸡")[0]
        lens = next(node for node in nodes if self._text(node).startswith("▍Google Lens"))
        self.assertIn("60 条里最近的一条", self._text(lens))
        self.assertIn("同款或同角色的另一张（距离 20）", self._text(lens))
        self.assertEqual(self._images(lens), ["LENSIMG"])
        sauce = next(node for node in nodes if self._text(node).startswith("▍SauceNAO"))
        self.assertIn("相似度 44.2%", self._text(sauce))
        self.assertEqual(self._images(sauce), ["SAUCEIMG"])

    def test_vision_entry_says_what_it_did(self) -> None:
        nodes = build_result_forwards(_task(self._make_outcome()), command="盆地找鸡")[0]
        vision = next(node for node in nodes if self._text(node).startswith("🧠 视觉复核"))
        text = self._text(vision)
        self.assertIn("16 张候选", text)
        self.assertIn("挑了 1 条", text)
        self.assertIn("银发双马尾", text)
        self.assertIn("上面 ▍Google Lens 那条", text)
        # 图跟 Lens 那条重复，就不再发一次
        self.assertEqual(self._images(vision), [])

    def test_vision_entry_lists_picked_candidates(self) -> None:
        """挑中的几条要摆到首屏并写清是视觉判断、指纹没对上（12-15 用户要求）。

        s-20261214-2120：视觉挑了 3 条（Witch Rosemary 11、行觞 23、white⭐ 24），
        以前只写「挑了 3 条」+「最像的就是上面 Google Lens 那条」，另外两条找不到。
        """
        outcome = self._make_outcome()
        third = Candidate(
            engine="lens",
            url="https://x.com/ysb0526K/status/2105323638505574585",
            image_url="https://img/white.jpg",
            distance=24,
            status="vision",
            platform="X (Twitter)",
            handle="@ysb0526K",
            name="white⭐",
        )
        third.finalize()
        outcome.candidates.append(third)
        outcome.vision["picked_images"] = [
            "https://img/lens.jpg",
            "https://img/sauce.jpg",
            "https://img/white.jpg",
        ]
        nodes = build_result_forwards(_task(outcome), command="盆地找鸡")[0]
        text = self._text(next(node for node in nodes if self._text(node).startswith("🧠 视觉复核")))
        self.assertIn("视觉判断是同一个人，指纹没对上", text)
        self.assertIn("只当线索、不算原帖", text)
        self.assertIn("https://x.com/ysb0526K/status/2105323638505574585", text)
        self.assertIn("@ysb0526K", text)
        self.assertIn("指纹距离 24，没过阈值", text)
        self.assertIn("https://shop.example/p/1", text)

    def test_grok_entry_says_what_it_did(self) -> None:
        nodes = build_result_forwards(_task(self._make_outcome()), command="盆地找鸡")[0]
        grok = next(node for node in nodes if self._text(node).startswith("🔎 Grok"))
        text = self._text(grok)
        self.assertIn("8 组关键词", text)
        self.assertIn("用户搜索", text)
        self.assertIn("核了 2 条帖子", text)
        self.assertIn("距离 28", text)
        self.assertIn("@nprcie", text)
        self.assertEqual(self._images(grok), ["GROKIMG"])

    def test_grok_entry_reuses_shared_image_when_no_grok_image(self) -> None:
        """Grok 只给到账号时没有 grok_image_b64，但它核过的那张图已经存在 image_b64。"""
        outcome = self._make_outcome()
        outcome.grok_image_b64 = ""
        outcome.grok["reference_url"] = "https://img/grok.jpg"
        outcome.image_b64 = "SHARED"
        outcome.image_source = "https://img/grok.jpg"
        nodes = build_result_forwards(_task(outcome), command="盆地找鸡")[0]
        grok = next(node for node in nodes if self._text(node).startswith("🔎 Grok"))
        self.assertEqual(self._images(grok), ["SHARED"])

    def test_grok_entry_does_not_pass_upload_as_grok_image(self) -> None:
        """image_b64 是用户原图时不能冒充 Grok 的配图。"""
        outcome = self._make_outcome()
        outcome.grok_image_b64 = ""
        outcome.grok["reference_url"] = "https://img/grok.jpg"
        outcome.image_b64 = "UPLOAD"
        outcome.image_source = "upload"
        nodes = build_result_forwards(_task(outcome), command="盆地找鸡")[0]
        grok = next(node for node in nodes if self._text(node).startswith("🔎 Grok"))
        self.assertEqual(self._images(grok), [])

    def test_miss_footer_carries_the_uploaded_image(self) -> None:
        """没搜到的单子，页尾也要贴原图：一屏四五条结果，靠它才知道搜的是哪张。"""
        outcome = self._make_outcome()
        outcome.upload_b64 = "UPIMG"
        blocks = build_result_forwards(_task(outcome), command="盆地找鸡")
        footer = blocks[-1][-1]
        self.assertEqual(footer["content"][-1], {"type": "image", "content": "UPIMG"})
        self.assertIn("本次搜索的原图", self._text(footer))

    def test_miss_footer_with_upload_gets_its_own_block(self) -> None:
        """页脚带原图时单独一块：这套排版本来就卡在 6 张图上，再加一张会被 NapCat 拒收。"""
        outcome = self._make_outcome()
        outcome.upload_b64 = "UPIMG"
        blocks = build_result_forwards(_task(outcome), command="盆地找鸡")
        self.assertEqual(len(blocks), 2)
        self.assertNotIn("UPIMG", json.dumps(blocks[0], ensure_ascii=False))
        self.assertIn("UPIMG", json.dumps(blocks[1], ensure_ascii=False))
        self.assertIn("本次搜索的原图", json.dumps(blocks[1], ensure_ascii=False))

    def test_paid_pack_candidates_adds_a_note(self) -> None:
        """候选全落在付费图包页时，结论要说清这类图公开索引没有原帖。"""
        fantia = Candidate(
            engine="saucenao",
            url="https://fantia.jp/posts/123",
            distance=None,
            status="suspect",
            platform="fantia.jp",
        )
        fantia.finalize()
        outcome = SearchOutcome(status="not_found", best=None, candidates=[fantia], total_candidates=1)
        nodes = build_result_forwards(_task(outcome), command="盆地找鸡")[0]
        text = "\n".join(
            part.get("content", "")
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertIn("付费图包页", text)
        self.assertIn("fantia.jp", text)

    def test_paid_pack_note_absent_without_such_candidates(self) -> None:
        pixiv = Candidate(
            engine="saucenao",
            url="https://www.pixiv.net/artworks/1",
            distance=20,
            status="suspect",
            platform="pixiv.net",
        )
        pixiv.finalize()
        outcome = SearchOutcome(status="not_found", best=None, candidates=[pixiv], total_candidates=1)
        nodes = build_result_forwards(_task(outcome), command="盆地找鸡")[0]
        text = "\n".join(
            part.get("content", "")
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertNotIn("付费图包", text)

    def test_paid_pack_note_silent_when_paywall_known(self) -> None:
        """已经拿到她的售卖页时不再提这句，`_paywall_lines()` 已经说过了。"""
        fantia = Candidate(
            engine="saucenao",
            url="https://fantia.jp/posts/123",
            status="suspect",
            platform="fantia.jp",
        )
        fantia.finalize()
        outcome = SearchOutcome(
            status="not_found",
            best=None,
            candidates=[fantia],
            paywall={"platform": "fanbox", "shop": "https://x.fanbox.cc"},
        )
        self.assertEqual(formatting._paid_pack_line(outcome), "")

    def test_without_vision_or_grok_only_engines(self) -> None:
        outcome = SearchOutcome(
            status="not_found",
            candidates=[],
            total_candidates=1,
        )
        nodes = build_result_forwards(_task(outcome), command="盆地找鸡")[0]
        self.assertTrue(self._text(nodes[0]).startswith("[s-test] "))
        self.assertIn("⚠️ 没搜到", self._text(nodes[0]))
        self.assertIn("任务编号", self._text(nodes[-1]))


class XGuessTest(unittest.TestCase):
    """疑似 X 账号：必须带上「从哪条候选推出来的」，并说明不是原帖。"""

    def _make_outcome(self, *, with_grok: bool = False) -> SearchOutcome:
        item = Candidate(
            engine="lens",
            url="https://galleryepic.com/en/cosplay/5881",
            distance=2,
            status="match",
            platform="galleryepic.com",
            name="KuukoW – Nahida Cosplay",
        )
        item.finalize()
        return SearchOutcome(
            status="ok",
            best=item,
            candidates=[item],
            grok={"tier": "account", "handle": "Kuukow002"} if with_grok else None,
            x_guess={
                "handle": "Kuukow002",
                "followers": 1508263,
                "source_platform": "masterfap.net",
                "source_title": "Kuuko / kuukow002 / kuuko_w Nude OnlyFans Leak Picture",
            },
        )

    def test_shows_source_and_says_not_original(self) -> None:
        text = formatting._best_block(self._make_outcome())
        self.assertIn("@Kuukow002", text)
        # 账号后面直接给主页地址，方便点开核对；不要包在括号里。
        self.assertIn("@Kuukow002 https://x.com/Kuukow002（粉丝 150.8 万）", text)
        self.assertIn("150.8 万", text)
        self.assertIn("masterfap.net", text)
        self.assertIn("kuukow002", text)
        self.assertIn("不是这张图的原帖", text)
        # 原始结果仍然在，不能被疑似账号替换掉。
        self.assertIn("galleryepic.com/en/cosplay/5881", text)

    def test_hidden_when_grok_names_the_same_handle(self) -> None:
        text = formatting._best_block(self._make_outcome(with_grok=True))
        self.assertNotIn("疑似同一个人的 X", text)

    def test_checked_posts_says_she_has_no_such_post(self) -> None:
        """标题认到号、但翻过她的带图帖没这张：要说清翻过了。"""
        outcome = self._make_outcome()
        outcome.x_guess = dict(outcome.x_guess or {}, checked_posts=True)
        text = formatting._best_block(outcome)
        self.assertIn("带图帖里翻过，没有这张", text)


class ForumTitleTest(unittest.TestCase):
    """论坛帖的标题不能写成「名字」：inven 那单发了串韩文帖子标题出去。"""

    def test_forum_title_is_labelled_as_title(self) -> None:
        item = Candidate(
            engine="lens",
            url="https://www.inven.co.kr/board/lostark/6271/4036037",
            distance=1,
            status="match",
            platform="inven.co.kr",
            name="ㅇㅎ)키가 크고싶은 코스어 | 로아 인벤",
        )
        item.finalize()
        outcome = SearchOutcome(status="ok", best=item, candidates=[item])
        text = formatting._best_block(outcome)
        self.assertIn("📄 标题：ㅇㅎ", text)
        self.assertNotIn("👤 名字：", text)

    def test_social_page_still_shows_name(self) -> None:
        item = Candidate(
            engine="lens",
            url="https://x.com/NERUchi890/status/2117586176714612824",
            distance=0,
            status="match",
            platform="X (Twitter)",
            name="NERU",
        )
        item.finalize()
        outcome = SearchOutcome(status="ok", best=item, candidates=[item])
        self.assertIn("👤 名字：NERU", formatting._best_block(outcome))


class RepostModelNameTest(unittest.TestCase):
    """图集站标题里的名字是站方标注的模特名，不是作者账号名。"""

    def test_dead_site_is_labelled(self) -> None:
        """落在关站的站上要说清点不开，别让人以为是正常出处。"""
        item = Candidate(
            engine="saucenao",
            url="https://bcy.net/illust/detail/104171",
            similarity=62.6,
            status="match",
            platform="bcy.net",
            name="肆海",
        )
        item.finalize()
        outcome = SearchOutcome(status="ok", best=item, candidates=[item])
        text = formatting._best_block(outcome)
        self.assertIn("半次元已关站", text)

    def _make_best(self, name: str, handle: str = "") -> SearchOutcome:
        item = Candidate(
            engine="lens",
            url="https://cosplayrule34.com/us/post/102074",
            distance=0,
            status="match",
            platform="cosplayrule34.com",
            name=name,
            handle=handle,
        )
        item.finalize()
        return SearchOutcome(status="ok", best=item, candidates=[item])

    def test_model_name_is_cleaned_and_labelled(self) -> None:
        text = formatting._best_block(self._make_best("Model Misa Daidai ()"))
        self.assertIn("👤 名字：Misa Daidai（图集站标注的模特名）", text)
        self.assertNotIn("()", text)

    def test_name_with_handle_is_still_cleaned(self) -> None:
        text = formatting._best_block(
            self._make_best("Model Misa Daidai ()", "@xidaidai")
        )
        self.assertIn("👤 名字：Misa Daidai", text)
        self.assertIn("🆔 账号：@xidaidai", text)

    def test_title_is_split_into_name_and_set(self) -> None:
        """1063 那单：整条英文标题当名字摆着，切成名字 + 套图两行。"""
        text = formatting._best_block(
            self._make_best("Xidaidai – Aemeath 18+ Cosplay (Wuthering Waves), 18 Photos")
        )
        self.assertIn("👤 名字：Xidaidai（图集站标注的模特名）", text)
        self.assertIn("📦 套图：Aemeath 18+ Cosplay (Wuthering Waves), 18 张", text)

    def test_character_name_is_not_taken_as_model(self) -> None:
        """「Nahida – Genshin Impact」前半截是角色，不能当模特名。"""
        text = formatting._best_block(self._make_best("Nahida – Genshin Impact"))
        self.assertNotIn("模特名", text)
        self.assertIn("Nahida – Genshin Impact", text)


class PaidGuessTest(unittest.TestCase):
    """付费内容线索：给主页、X、IG，但必须说清不是原帖。"""

    def _make_outcome(self) -> SearchOutcome:
        item = Candidate(
            engine="lens",
            url="https://de.hentai-cosplay-xxx.com/image/dreamtamu-bride-vermeil/",
            distance=0,
            status="match",
            platform="de.hentai-cosplay-xxx.com",
            name="Dreamtamu - Bride Vermeil - Hentai Cosplay",
        )
        item.finalize()
        return SearchOutcome(
            status="ok",
            best=item,
            candidates=[item],
            paid={
                "handle": "dreamtamu",
                "name": "Dream Tamu",
                "page_url": "https://leakgallery.com/dreamtamu",
                "x_handle": "DreamTamuu",
                "x_followers": 16560,
                "instagram": "https://instagram.com/dream_tamu_",
                "source_platform": "de.hentai-cosplay-xxx.com",
                "source_title": "Dreamtamu - Bride Vermeil - Hentai Cosplay",
            },
        )

    def test_shows_profile_x_and_instagram(self) -> None:
        text = formatting._best_block(self._make_outcome())
        self.assertIn("疑似同一个人的 OnlyFans：Dream Tamu", text)
        self.assertIn("https://onlyfans.com/dreamtamu", text)
        self.assertIn("https://x.com/DreamTamuu", text)
        self.assertIn("1.7 万", text)
        self.assertIn("https://instagram.com/dream_tamu_", text)
        self.assertIn("https://leakgallery.com/dreamtamu", text)
        self.assertIn("不是这张图的原帖", text)
        # 原始结果仍然在，不能被付费线索替换掉。
        self.assertIn("hentai-cosplay-xxx.com/image/dreamtamu-bride-vermeil", text)

    def test_absent_when_no_paid_info(self) -> None:
        text = formatting._best_block(SearchOutcome(status="ok", candidates=[]))
        self.assertNotIn("OnlyFans", text)


class GrokMissTest(unittest.TestCase):
    """Grok 跑了但没找到时要给一句交代，否则分不清「没跑」和「跑了没结果」。"""

    def _make(self, tier: str = "none", ok: bool = True) -> SearchOutcome:
        return SearchOutcome(
            status="ok",
            candidates=[],
            grok={"ok": ok, "tier": tier, "handle": "", "reason": "图无文字ID，X 搜无此原图帖"},
        )

    def test_miss_line_appended(self) -> None:
        text = formatting._best_block(self._make())
        # 交代只能有一次：这句在未找到分支里已经写过，末尾不再补同义的「没撞见原帖」。
        self.assertIn("Grok 在 X 上搜过，没有找到对应的账号或帖子。", text)
        self.assertNotIn("没撞见原帖", text)
        self.assertEqual(text.count("Grok"), 1)

    def test_not_added_when_grok_has_a_result(self) -> None:
        text = formatting._best_block(self._make(tier="account"))
        self.assertNotIn("没撞见原帖", text)

    def test_not_added_when_grok_failed(self) -> None:
        text = formatting._best_block(self._make(ok=False))
        self.assertNotIn("没撞见原帖", text)

    def test_vision_block_carries_the_line(self) -> None:
        item = Candidate(
            engine="lens",
            url="https://x.com/someone/status/1",
            distance=28,
            status="vision",
            platform="X (Twitter)",
            name="someone",
        )
        item.finalize()
        outcome = SearchOutcome(status="ok", best=item, candidates=[item], grok={"ok": True, "tier": "none"})
        block = formatting._vision_block(outcome)
        self.assertIsNotNone(block)
        self.assertIn("没撞见原帖", block[0]["content"])


class SamePersonTest(unittest.TestCase):
    """几个号挂同一条外链：结论要带依据。"""

    def _make(self) -> SearchOutcome:
        item = Candidate(
            engine="lens",
            url="https://x.com/NENEchi8890/reposts",
            distance=28,
            status="vision",
            platform="X (Twitter)",
            name="NERU",
            handle="@NENEchi8890",
        )
        item.finalize()
        return SearchOutcome(
            status="ok",
            best=item,
            candidates=[item],
            same_person={
                "link": "patreon.com/NENE318",
                "members": [
                    {"handle": "NENEchi8890", "name": "NERU", "followers": 185456},
                    {"handle": "haru007312", "name": "nene", "followers": 59411},
                ],
            },
        )

    def test_lists_both_accounts_with_the_link(self) -> None:
        text = formatting._best_block(self._make())
        self.assertIn("这2个号是同一个人", text)
        self.assertIn("@NENEchi8890（18.5 万）", text)
        self.assertIn("@haru007312（5.9 万）", text)
        self.assertIn("patreon.com/NENE318", text)

    def test_says_it_is_not_the_author(self) -> None:
        """同一个人 ≠ 这张图的作者，必须写清楚，否则等于把无关的人挂到结论下面。"""
        text = formatting._best_block(self._make())
        self.assertIn("不表示他们就是这张图的作者", text)

    def test_marks_the_account_tied_to_the_image(self) -> None:
        outcome = self._make()
        outcome.same_person["members"][0]["exact"] = True
        text = formatting._best_block(outcome)
        self.assertIn("@NENEchi8890（18.5 万，跟这张图对上的那条）", text)
        self.assertNotIn("@haru007312（5.9 万，跟这张图", text)

    def test_vision_only_member_is_not_marked_as_tied(self) -> None:
        """视觉判的是「同一个人」不是同一张图，别让两个号都标成对上的那条。"""
        outcome = self._make()
        outcome.same_person["members"][0]["tied"] = True
        outcome.same_person["members"][1]["tied"] = True
        text = formatting._best_block(outcome)
        self.assertNotIn("跟这张图对上的那条", text)

    def test_absent_without_a_group(self) -> None:
        text = formatting._best_block(SearchOutcome(status="ok", candidates=[]))
        self.assertNotIn("个号是同一个人", text)


class BilibiliVideoIdTest(unittest.TestCase):
    """B 站的 BV 号是视频号，不是账号。"""

    @staticmethod
    def _make(handle: str) -> SearchOutcome:
        best = Candidate(
            engine="baidu",
            url="https://www.bilibili.com/video/BV16m4y1E7Tf",
            title="【ASMR/Cosplay】湊阿库娅",
            platform="B站",
            handle=handle,
            status="vision",
            note="视觉复核：同一个人（指纹距离 26，超过阈值 8）",
        )
        return SearchOutcome(status="ok", best=best, candidates=[best])

    def test_bv_is_labelled_video_id(self) -> None:
        text = formatting._best_block(self._make("BV16m4y1E7Tf"))
        self.assertIn("🎬 视频号：BV16m4y1E7Tf", text)
        self.assertNotIn("🆔 账号：BV", text)

    def test_real_account_keeps_account_label(self) -> None:
        text = formatting._best_block(self._make("@some_user"))
        self.assertIn("🆔 账号：@some_user", text)
        self.assertNotIn("视频号", text)


class EtaTextTest(unittest.TestCase):
    """耗时提示的口径：普通单 1 分钟，难找的单交代 2~6 分钟。"""

    def test_fast_eta(self) -> None:
        self.assertEqual(formatting.ETA_FAST, "约 1 分钟")

    def test_full_eta_has_slow_window(self) -> None:
        self.assertEqual(formatting.eta_full(), "约 1 分钟，如果这图比较难找，会需要 2 到 6 分钟")

    def test_slow_ping_seconds_is_three_minutes(self) -> None:
        self.assertEqual(formatting.SLOW_PING_SECONDS, 180)

    def test_slow_ping_text(self) -> None:
        self.assertEqual(formatting.SLOW_PING_TEXT, "这图有点难找，我需要细细对比，再稍等下哦。")

    def test_trace_ping_text_says_whats_happening(self) -> None:
        """回复页反查要花几十秒，这句得交代在干什么、还要多久。"""
        self.assertIn("蛛丝马迹", formatting.TRACE_PING_TEXT)
        self.assertIn("原帖", formatting.TRACE_PING_TEXT)
        self.assertIn("1 分钟", formatting.TRACE_PING_TEXT)


class DowngradedNearMissTest(unittest.TestCase):
    """距离够近但落点不对时，结论不能写成「均未通过阈值」。"""

    def _near_miss_outcome(self) -> SearchOutcome:
        hit = Candidate(
            engine="lens",
            url="https://x.com/someone/with_replies",
            image_url="https://pbs.twimg.com/media/abc.jpg",
            distance=0,
            status="suspect",
            platform="X (Twitter)",
            handle="@someone",
            note="视觉复核：疑似同一个人，但那是转发页、图不是她发的（指纹距离 0，超过阈值 8），仅供参考",
        )
        other = Candidate(
            engine="yandex",
            url="https://example.com/a",
            distance=31,
            status="mismatch",
        )
        vision = {"ok": True, "checked": 16, "downgraded": 1, "reason": "姿势一致"}
        return SearchOutcome(status="not_found", best=None, candidates=[hit, other], vision=vision)

    def test_no_false_threshold_claim(self) -> None:
        text = formatting.build_text_summary(
            self._task(), command="麦麦寻人", show_reference=True, limit=3
        )
        self.assertNotIn("均未通过阈值", text)
        self.assertIn("最近的一条指纹距离 0", text)
        self.assertIn("但那条不能当原帖", text)

    def test_downgrade_reason_comes_from_candidate(self) -> None:
        text = formatting.build_text_summary(
            self._task(), command="麦麦寻人", show_reference=True, limit=3
        )
        self.assertIn("但那是转发页、图不是她发的", text)
        self.assertNotIn("落点在图库站、商品页这类页面", text)

    def _task(self) -> SearchTask:
        task = SearchTask(task_id="s-test", stream_id="s1", user_id="u1")
        task.status = "done"
        task.outcome = self._near_miss_outcome()
        return task


class DowngradedByKindTest(unittest.TestCase):
    """降级来源记在字段里：搬运页、求图帖都不算「找到了」，但链接要留在结论里。"""

    def _repost_best(self) -> Candidate:
        best = Candidate(
            engine="lens",
            url="https://www.gamersky.com/ent/202601/13451846.shtml",
            platform="gamersky.com",
            name="弟弟中考换亲姐cos委托提出严厉批评的囧图|游民星空",
            distance=3,
            status="suspect",
            downgrade="repost",
            note="搬运页命中：这页上确实有这张图，但那是转载，不是作者发的",
        )
        best.finalize()
        return best

    def test_repost_hit_is_not_a_conclusion(self) -> None:
        """s-20261111-2327-5138：命中游民星空囧图合集，不能当出处报出去。"""
        best = self._repost_best()
        outcome = SearchOutcome(status="ok", best=best, candidates=[best])
        text = formatting._best_block(outcome)
        self.assertIn("未找到可靠出处", text)
        self.assertNotIn("👤 名字：弟弟中考换亲姐", text)
        self.assertIn("搬运页命中", text)
        self.assertIn("https://www.gamersky.com/ent/202601/13451846.shtml", text)
        self.assertIn("只找到别的网站的转发，没能找到原始出处", text)

    def _aggregator_best(self) -> Candidate:
        """b3b4：百度动态页，标题账号和水印同名，但内容号证明不了本人。"""
        best = Candidate(
            engine="baidu",
            url="http://mbd.baidu.com/newspage/data/dtlandingsuper?nid=dt_4737138101278019876",
            platform="mbd.baidu.com",
            name="夜色温柔，风也轻，jk女孩出没#jk元气少女#",
            distance=1,
            status="suspect",
            downgrade="aggregator",
            note="内容号落地页：这个号（诗诗爱生活）和图上水印同名，但内容号证明不了图是她拍的",
        )
        best.finalize()
        return best

    def test_content_page_is_not_a_conclusion(self) -> None:
        """百度动态/百家号上的同名账号不能当出处。"""
        best = self._aggregator_best()
        outcome = SearchOutcome(status="ok", best=best, candidates=[best])
        text = formatting._best_block(outcome)
        self.assertIn("未找到可靠出处", text)
        self.assertIn("只找到内容号发的同款", text)
        self.assertIn("诗诗爱生活", text)
        self.assertIn("mbd.baidu.com", text)

    def test_request_post_is_not_a_conclusion(self) -> None:
        """0.7.93 把求图帖降成 suspect，文案这边也得跟着走「未找到」。"""
        item = Candidate(
            engine="lens",
            url="https://www.sijishe.com/thread-1611",
            platform="sijishe.com",
            distance=0,
            status="suspect",
            downgrade="request",
            note="命中的是求图帖（发帖人也在找出处），不能当原帖",
        )
        item.finalize()
        outcome = SearchOutcome(status="ok", best=item, candidates=[item])
        text = formatting._best_block(outcome)
        self.assertIn("未找到可靠出处", text)
        self.assertIn("求图帖", text)
        self.assertIn("sijishe.com/thread-1611", text)
        self.assertNotIn("仅能找到其他网站的转发", text)

    def test_field_wins_over_note_prefix(self) -> None:
        item = Candidate(engine="lens", status="suspect", downgrade="repost", note="视觉复核：随便写")
        self.assertEqual(downgrade_kind(item), "repost")

    def test_old_record_falls_back_to_note_prefix(self) -> None:
        """老会话记录没有 downgrade 字段，仍旧按 note 前缀认视觉复核。"""
        item = Candidate(
            engine="lens",
            status="suspect",
            note="视觉复核：疑似同一个人，但那是转发页（指纹距离 0），仅供参考",
        )
        self.assertEqual(downgrade_kind(item), "vision")

    def test_plain_hit_has_no_kind(self) -> None:
        item = Candidate(engine="lens", status="match", note="指纹一致（距离 2）")
        self.assertEqual(downgrade_kind(item), "")


class ShopPageHitTest(unittest.TestCase):
    """d268：命中的是网店在卖同款，商品页不能当出处，商品名也不能当人名。"""

    def _shop_best(self) -> Candidate:
        best = Candidate(
            engine="lens",
            url=(
                "https://www.yami.com/us/en/p/love-apron-butterfly-buttless-maid-costume"
                "-erotic-lingerie-sexy-free-uniform-set/3031123911"
            ),
            platform="yami.com",
            name="Love Apron Butterfly Buttless Maid Costume Erotic Lingerie .",
            distance=3,
            status="suspect",
            downgrade="shop",
            note="网店商品页：这页上确实有这张图，但那是店家在用，不是作者发的",
        )
        best.finalize()
        return best

    def test_shop_hit_is_not_a_conclusion(self) -> None:
        best = self._shop_best()
        outcome = SearchOutcome(status="ok", best=best, candidates=[best])
        text = formatting._best_block(outcome)
        self.assertIn("未找到可靠出处", text)
        # 得把「命中的是网店在卖同款」说透，不能只写一句未找到。
        self.assertIn("命中的是网店在卖同款", text)
        # 商品名不能被摆成「名字」。
        self.assertNotIn("👤 名字：Love Apron", text)
        self.assertIn("yami.com", text)

    def test_shop_downgrade_keeps_kind(self) -> None:
        self.assertEqual(downgrade_kind(self._shop_best()), "shop")


class CollectorAccountHitTest(unittest.TestCase):
    """769a：结论落在 X 的集图/约拍号上，首屏要说「不是作者本人」。"""

    def _best(self) -> Candidate:
        best = Candidate(
            engine="lens",
            url="https://x.com/FFeadzyEvY4ieiQ/status/2100965479582171460",
            platform="X (Twitter)",
            name="私房写真摄影",
            handle="@FFeadzyEvY4ieiQ",
            distance=1,
            status="suspect",
            downgrade="collector",
            note=(
                "X 集图号：这个号（私房写真摄影）发的是套图、简介里接约拍，"
                "帖子里的图不一定是本人拍的，不能当作者"
            ),
        )
        best.finalize()
        return best

    def test_collector_hit_is_not_a_conclusion(self) -> None:
        best = self._best()
        outcome = SearchOutcome(status="ok", best=best, candidates=[best])
        text = formatting._best_block(outcome)
        self.assertIn("未找到可靠出处", text)
        self.assertIn("命中的是 X 上的集图号，不是作者本人", text)
        self.assertIn("x.com/FFeadzyEvY4ieiQ", text)

    def test_collector_downgrade_keeps_kind(self) -> None:
        self.assertEqual(downgrade_kind(self._best()), "collector")


class IndexPageHitTest(unittest.TestCase):
    """537d：命中的是 booru 索引站上的一张同图，站点自己不标来源。"""

    def _index_best(self) -> Candidate:
        best = Candidate(
            engine="saucenao",
            url="https://gelbooru.com/index.php?page=post&s=view&id=7452888",
            platform="gelbooru.com",
            similarity=85.6,
            status="suspect",
            downgrade="index",
            note="插画索引站：这页上确实有这张图，但它是索引页，站点没标来源",
        )
        best.finalize()
        return best

    def test_index_hit_is_not_a_conclusion(self) -> None:
        best = self._index_best()
        outcome = SearchOutcome(status="ok", best=best, candidates=[best])
        text = formatting._best_block(outcome)
        self.assertIn("未找到可靠出处", text)
        # 说法要落到「索引站上有一张同图、站点没标来源」，不能只说一句未找到。
        self.assertIn("插画索引站", text)
        self.assertIn("站点没标来源", text)
        self.assertIn("gelbooru.com", text)
        self.assertIn("7452888", text)

    def test_index_downgrade_keeps_kind(self) -> None:
        self.assertEqual(downgrade_kind(self._index_best()), "index")

    def test_index_line_names_the_site(self) -> None:
        best = self._index_best()
        outcome = SearchOutcome(status="ok", best=best, candidates=[best])
        line = formatting._downgraded_pick_line(outcome)
        self.assertIn("👉", line)
        self.assertIn("站点没标来源", line)
        self.assertIn("gelbooru.com", line)


class NameHuntSourceTest(unittest.TestCase):
    """线索是哪来的要写对：1f93 的水印号被写成了「从标题里读出来的」。"""

    def test_watermark_name_says_so(self) -> None:
        outcome = SearchOutcome()
        outcome.name_hunt = {
            "name": "咲鱼咔咔",
            "status": "seen",
            "source": "水印",
            "profiles": [
                {
                    "platform": "微博",
                    "handle": "7946243118",
                    "name": "咲鱼咔咔",
                    "followers": 14000,
                    "url": "https://weibo.com/u/7946243118",
                }
            ],
        }
        text = "\n".join(formatting._name_hunt_lines(outcome))
        self.assertIn("图上水印读出来的", text)
        self.assertNotIn("从标题里读出来的", text)

    def test_title_name_keeps_the_old_wording(self) -> None:
        outcome = SearchOutcome()
        outcome.name_hunt = {
            "name": "小仓千代w",
            "status": "seen",
            "source": "",
            "profiles": [{"platform": "X", "handle": "xiaocangw", "url": "https://x.com/xiaocangw"}],
        }
        text = "\n".join(formatting._name_hunt_lines(outcome))
        self.assertIn("从标题里读出来的", text)


class RepostPlatformLabelTest(unittest.TestCase):
    """落在图集 / 搬运站又没有账号时，平台那行得说清这不是作者主页。"""

    def test_gallery_page_is_marked(self) -> None:
        item = Candidate(
            engine="lens",
            url="https://galleryepic.com/en/cosplay/9768",
            status="match",
            platform="galleryepic.com",
            distance=0,
            note="指纹一致（距离 0）",
        )
        text = formatting._best_block(SearchOutcome(status="ok", best=item, candidates=[item]))
        self.assertIn("搬运/图集站，不是作者主页", text)

    def test_x_post_is_not_marked(self) -> None:
        item = Candidate(
            engine="grok",
            url="https://x.com/someone/status/1",
            status="match",
            platform="X (Twitter)",
            handle="@someone",
            distance=0,
        )
        text = formatting._best_block(SearchOutcome(status="ok", best=item, candidates=[item]))
        self.assertNotIn("不是作者主页", text)


class GrokQuietOnceTest(unittest.TestCase):
    """Grok 空手那句只许出现一次，且不能跟「最近的一条」自相矛盾。"""

    def _task(self, outcome: SearchOutcome) -> SearchTask:
        task = SearchTask(task_id="s-test", stream_id="s1", user_id="u1")
        task.status = "done"
        task.outcome = outcome
        return task

    def test_not_found_says_it_once(self) -> None:
        """s-20261111-0847-24c4：两行连着说同一件事。"""
        outcome = SearchOutcome(
            status="not_found",
            candidates=[
                Candidate(engine="yandex", url="https://example.com/a", distance=30, status="mismatch")
            ],
            grok={"ok": True, "tier": "none", "handle": "", "reason": "图无文字水印"},
        )
        text = formatting.build_text_summary(
            self._task(outcome), command="麦麦寻人", show_reference=True, limit=3
        )
        self.assertEqual(text.count("Grok 在 X 上搜过"), 1)
        self.assertNotIn("没撞见原帖", text)

    def test_pick_beyond_nearest_is_not_called_nearest(self) -> None:
        """视觉挑中那条距离 30、全局最近 25 时，不能还标「最接近的一条」。"""
        picked = Candidate(
            engine="yandex",
            url="https://wtftime.ru/articles/149142/",
            image_url="https://img2.wtftime.ru/store/2024/12/18/Cdd3RsoZ.jpg",
            distance=30,
            status="suspect",
            platform="wtftime.ru",
            note="视觉复核：疑似同一个人，但那是 wtftime.ru 上的页面、不是作者主页（指纹距离 30，超过阈值 8），仅供参考",
        )
        nearer = Candidate(
            engine="lens",
            url="https://gamek.vn/chiem-nguong/",
            image_url="https://gamek.mediacdn.vn/photo.png",
            distance=25,
            status="mismatch",
        )
        outcome = SearchOutcome(
            status="not_found",
            candidates=[picked, nearer],
            vision={"ok": True, "checked": 15, "downgraded": 1, "reason": "同款红色服饰"},
        )
        text = formatting.build_text_summary(
            self._task(outcome), command="麦麦寻人", show_reference=True, limit=3
        )
        self.assertIn("最近的一条指纹距离 25", text)
        self.assertIn("视觉挑中的那条", text)
        self.assertNotIn("👉 最接近的一条", text)


class ResultPresentationTest(unittest.TestCase):
    """首次回复只给结论，「怎么找的」留在「更多」里。"""

    def _task(self) -> SearchTask:
        best = Candidate(
            engine="lens",
            url="https://x.com/hinatahimarii/status/2118658490315276514",
            platform="X (Twitter)",
            handle="@hinatahimarii",
            name="土狗小黄",
            distance=0,
            status="match",
            note="指纹一致（距离 0）：这是 @wn40536699 的回复页，顺着她的回复找到原帖在 @hinatahimarii 名下",
        )
        outcome = SearchOutcome(status="ok", best=best, candidates=[best], route="photo")
        task = SearchTask(task_id="s-test", stream_id="s1", user_id="u1")
        task.status = "done"
        task.outcome = outcome
        return task

    def test_first_reply_hides_the_search_path(self) -> None:
        text = build_text_summary(self._task(), command="麦麦搜图", show_reference=True, limit=3)
        self.assertIn("指纹一致（距离 0）", text)
        self.assertNotIn("回复页", text)
        self.assertNotIn("匹配路线", text)

    def test_more_keeps_the_full_note(self) -> None:
        nodes = build_forward_nodes(
            self._task(), command="麦麦搜图", show_reference=True, limit=3, replay=True
        )
        text = "\n".join(
            str(part.get("content"))
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertIn("回复页", text)
        self.assertIn("匹配路线", text)

    def test_first_reply_footer_has_no_route(self) -> None:
        blocks = build_result_forwards(self._task(), command="麦麦搜图", show_reference=True, limit=3)
        nodes = [node for block in blocks for node in block]
        text = "\n".join(
            str(part.get("content"))
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertNotIn("匹配路线", text)

    def test_more_explains_why_it_is_not_an_illustration(self) -> None:
        """照片路线也要说清原因：常见的疑问是「明明是插画，怎么没走 pixiv」。"""
        task = self._task()
        task.outcome.route_reason = "SauceNAO 最高 37.3%，不到插画阈值 75%"
        nodes = build_forward_nodes(
            task, command="麦麦搜图", show_reference=True, limit=3, replay=True
        )
        text = "\n".join(
            str(part.get("content"))
            for node in nodes
            for part in node.get("content") or []
            if part.get("type") == "text"
        )
        self.assertIn("匹配路线：照片", text)
        self.assertIn("不到插画阈值 75%", text)


class WatermarkProfileTest(unittest.TestCase):
    """水印号核到存在就把主页与数字 ID 给出来，别让用户自己去试。"""

    def test_verified_account_shows_profile_and_id(self) -> None:
        outcome = SearchOutcome()
        outcome.vision = {
            "watermark": "X@Miharu",
            "watermark_handle": "Miharu",
            "watermark_url": "https://x.com/Miharu",
            "watermark_state": "ok",
            "watermark_user_id": "6143712",
            "watermark_note": "@Miharu 这个号存在，但这次没翻成它的帖子（HTTP 500），不能据此说没有",
        }
        outcome.grok = {"watermark": "X@Moliuwy"}
        text = formatting._best_block(outcome)
        self.assertIn("https://x.com/Miharu", text)
        self.assertIn("6143712", text)
        self.assertIn("不是同一个", text)

    def test_unknown_account_keeps_no_link(self) -> None:
        outcome = SearchOutcome()
        outcome.vision = {"watermark": "X@Miharu", "watermark_url": "https://x.com/Miharu"}
        outcome.grok = {"watermark": "X@Moliuwy"}
        text = formatting._best_block(outcome)
        self.assertNotIn("https://x.com/Miharu", text)

    def test_tieba_board_name_is_not_an_account(self) -> None:
        """`@cosplay吧` 是贴吧板块名，不是账号：b55a 那单附了个被封的 @cosplay。"""
        outcome = SearchOutcome()
        outcome.vision = {
            "watermark": "@cosplay吧",
            "watermark_handle": "cosplay",
            "watermark_url": "https://x.com/cosplay",
            "watermark_state": "suspended",
        }
        text = formatting._best_block(outcome)
        self.assertIn("板块名", text)
        self.assertNotIn("https://x.com/cosplay", text)

    def test_suspended_account_keeps_no_link(self) -> None:
        """同名号已被封禁时不附主页：点开是空白页，看着像「人找到了」。"""
        outcome = SearchOutcome()
        outcome.vision = {
            "watermark": "@someone",
            "watermark_handle": "someone",
            "watermark_url": "https://x.com/someone",
            "watermark_state": "suspended",
        }
        text = formatting._best_block(outcome)
        self.assertIn("封禁", text)
        self.assertNotIn("https://x.com/someone", text)

    def test_missing_account_keeps_no_link(self) -> None:
        """d268 水印读出 F077、x.com/F077 查无此号：别附个 404 让人以为人找到了。"""
        outcome = SearchOutcome()
        outcome.vision = {
            "watermark": "F077",
            "watermark_handle": "F077",
            "watermark_url": "https://x.com/F077",
            "watermark_state": "missing",
            "watermark_note": "查无此号",
        }
        text = formatting._best_block(outcome)
        self.assertIn("X 上没有这个号", text)
        self.assertNotIn("https://x.com/F077", text)

    def test_weak_read_shows_no_profile_link(self) -> None:
        """读歪撞上的同名号：写清「读不准」，但不给主页（832b 的 Stellach）。"""
        outcome = SearchOutcome()
        outcome.vision = {
            "watermark": "Stellach",
            "watermark_weak": "是私人号、只有 71 个粉丝（2010 年注册）",
            "watermark_state": "ok",
            "watermark_note": "X 上的同名号是私人号、只有 71 个粉丝，不像图上的人",
        }
        text = formatting._best_block(outcome)
        self.assertIn("读不准", text)
        self.assertIn("Stellach", text)
        self.assertIn("私人号", text)
        self.assertNotIn("x.com/STELLACH", text)
        self.assertNotIn("已核实这个号存在", text)

    def test_misread_handle_explains_the_fix(self) -> None:
        """号名读偏、靠近似拼写才找回来时，必须写清楚「读的是啥、核到的是谁」。"""
        outcome = SearchOutcome()
        outcome.vision = {
            "watermark": "X@Miharu",
            "watermark_readings": [
                {"source": "vision", "raw": "X@Miharu", "handle": "Miharu", "state": "ok"},
                {
                    "source": "grok",
                    "raw": "X@Moliuwy",
                    "handle": "Moliww",
                    "from": "Moliuwy",
                    "fixed": "Moliww",
                    "state": "ok",
                    "distance": 0,
                    "post": "https://x.com/Moliww/status/2119651416868540557",
                    "note": "自己的带图帖里有这张图，指纹距离 0",
                },
            ],
        }
        outcome.grok = {"watermark": "X@Moliuwy"}
        text = formatting._best_block(outcome)
        self.assertIn("读偏了", text)
        self.assertIn("X@Moliuwy", text)
        self.assertIn("@Moliww", text)
        self.assertIn("x.com/Moliww/status/2119651416868540557", text)

    def test_reread_hit_is_not_listed_as_misread(self) -> None:
        """原图重读直接读对时，这个写法算读对了，不列进「读偏了」。"""
        outcome = SearchOutcome()
        outcome.vision = {
            "watermark": "X@Miharu",
            "watermark_readings": [
                {"source": "vision", "raw": "X@Miharu", "handle": "miharu", "state": "ok"},
                {"source": "grok", "raw": "X@Moliuwy", "handle": "Moliww", "from": "Moliuwy",
                 "fixed": "Moliww", "state": "ok", "distance": 0,
                 "post": "https://x.com/Moliww/status/2119651416868540557"},
                {"source": "vision-original", "raw": "X@Moliww", "handle": "Moliww",
                 "state": "ok", "distance": 0,
                 "post": "https://x.com/Moliww/status/2119651416868540557"},
            ],
        }
        text = formatting._best_block(outcome)
        self.assertIn("X@Miharu、X@Moliuwy", text)
        self.assertNotIn("X@Moliww 都", text)

    def test_readings_without_hit_still_warn(self) -> None:
        """两个读法都没核到这张图时，仍然按线索写，不能变成「核对上了」。"""
        outcome = SearchOutcome()
        outcome.vision = {
            "watermark": "X@Miharu",
            "watermark_handle": "Miharu",
            "watermark_url": "https://x.com/Miharu",
            "watermark_state": "ok",
            "watermark_user_id": "6143712",
            "watermark_note": "最近十几条带图帖和搜索结果里都没有这张，可能是模型读错了",
            "watermark_readings": [
                {"source": "vision", "raw": "X@Miharu", "handle": "Miharu", "state": "ok"},
                {"source": "grok", "raw": "X@Moliuwy", "handle": "Moliuwy", "state": "missing"},
            ],
        }
        outcome.grok = {"watermark": "X@Moliuwy"}
        text = formatting._best_block(outcome)
        self.assertIn("线索，不是结论", text)
        self.assertNotIn("核对上了", text)

    def test_wrong_read_hint_is_written_once(self) -> None:
        """「可能读错」只能出现一次：note 自带这句时，括号里不再叠一遍。"""
        outcome = SearchOutcome()
        outcome.vision = {
            "watermark": "X@Halloween",
            "watermark_handle": "Halloween",
            "watermark_url": "https://x.com/halloween",
            "watermark_state": "ok",
            "watermark_user_id": "388575726",
            "watermark_note": "最近十几条带图帖和搜索结果里都没有这张，可能是模型读错了",
        }
        text = formatting._best_block(outcome)
        self.assertEqual(text.count("读错"), 1, text)
        self.assertIn("388575726", text)


class WatermarkSameAccountTest(unittest.TestCase):
    """水印读法跟结论只差一个符号时，不能摆出另一个同名账号来打自己的脸。"""

    def _same_account_case(self) -> SearchOutcome:
        outcome = SearchOutcome()
        outcome.status = "ok"
        outcome.grok = {
            "tier": "post",
            "handle": "Banbanko_",
            "name": "半半子💖BANBANKO",
            "post_url": "https://x.com/Banbanko_/status/2119974818808492177",
            "watermark": "@Banbanko",
            "verified": "hit",
            "distance": 0,
            "reason": "帖子配图对得上（距离 0）",
        }
        outcome.vision = {
            "watermark": "@Banbanko",
            "watermark_handle": "banbanko",
            "watermark_url": "https://x.com/banbanko",
            "watermark_state": "ok",
            "watermark_user_id": "96473546",
            "watermark_name": "ばんこ(高塚ばんこ)",
            "watermark_note": "最近十几条带图帖和搜索结果里都没有这张，可能是模型读错了",
        }
        return outcome

    def test_trailing_underscore_is_the_same_account(self) -> None:
        """@Banbanko 与 @Banbanko_ 只差末尾下划线，就是同一个号没读全。"""
        text = formatting._best_block(self._same_account_case())
        self.assertIn("就是这个号", text)
        self.assertNotIn("与上面的结论不同", text)

    def test_other_account_is_not_offered_as_clue(self) -> None:
        """那个 @banbanko 是另一个人（日本议员号），不该出现在结论下面。"""
        text = formatting._best_block(self._same_account_case())
        self.assertNotIn("https://x.com/banbanko", text)
        self.assertNotIn("96473546", text)

    def test_post_tier_writes_name_and_account(self) -> None:
        """只有一条链接不够：首次回复要写明名字和账号。"""
        text = formatting._best_block(self._same_account_case())
        self.assertIn("半半子", text)
        self.assertIn("@Banbanko_", text)


class WatermarkOtherAccountTest(unittest.TestCase):
    """水印落在本人另一个号上：两边同名时写「她自己的另一个号」，别写成「与结论不同」。"""

    def _case(self) -> SearchOutcome:
        outcome = SearchOutcome(status="ok", best=None, candidates=[], total_candidates=0)
        outcome.grok = {
            "tier": "post",
            "handle": "asagiriairi002",
            "name": "朝霧愛理",
            "post_url": "https://x.com/asagiriairi002/status/2120058321285886140",
            "watermark": "@Asagiriairi001",
            "verified": "hit",
            "distance": 0,
            "reason": "帖子配图对得上（距离 0）",
        }
        outcome.vision = {
            "watermark": "@Asagiriairi001",
            "watermark_handle": "Asagiriairi001",
            "watermark_url": "https://x.com/Asagiriairi001",
            "watermark_state": "ok",
            "watermark_user_id": "1111971545025601537",
            "watermark_name": "朝霧愛理",
            "watermark_note": "最近十几条带图帖和搜索结果里都没有这张，可能是模型读错了",
            "watermark_readings": [
                {"source": "grok", "raw": "@Asagiriairi001", "handle": "Asagiriairi001", "state": "ok"},
            ],
        }
        return outcome

    def test_same_name_reads_as_her_other_account(self) -> None:
        text = formatting._best_block(self._case())
        self.assertIn("她自己的另一个号", text)
        self.assertNotIn("与上面的结论不同", text)
        self.assertNotIn("可能读错", text)

    def test_does_not_say_it_twice(self) -> None:
        """水印那行讲过一次就够了，Grok 不再补一句「图上读到 ID」。"""
        text = formatting._best_block(self._case())
        self.assertEqual(text.count("@Asagiriairi001"), 1)


class PaywallTest(unittest.TestCase):
    """确认作者后找到的售卖页：卖在哪、多少钱、要不要订阅。"""

    def _paid_case(self) -> SearchOutcome:
        outcome = SearchOutcome(status="ok", best=None, candidates=[], total_candidates=0)
        outcome.paywall = {
            "platform": "patreon",
            "handle": "oioioi525",
            "shop": "https://www.patreon.com/oioioi525",
            "post": {
                "title": "Rossi 108p",
                "url": "https://www.patreon.com/oioioi525/posts/rossi-108p-171677785",
                "published": "2026-10-07",
                "min_cents": 0,
                "locked": True,
                "currency": "HKD",
            },
            "tiers": [
                {"title": "Free", "cents": 0, "currency": "HKD", "free": True},
                {"title": "ranran", "cents": 5500, "currency": "HKD", "free": False},
            ],
            "preview": None,
        }
        return outcome

    def test_shows_shop_tiers_and_gate(self) -> None:
        text = formatting._best_block(self._paid_case())
        self.assertIn("售卖页（Patreon）：Rossi 108p", text)
        self.assertIn("rossi-108p-171677785", text)
        self.assertIn("档位", text)
        self.assertIn("ranran HK$55", text)
        self.assertIn("订阅", text)

    def test_preview_replaces_gate_line(self) -> None:
        outcome = self._paid_case()
        outcome.paywall["preview"] = {"title": "Rossi 预告", "url": "https://x.com/oioioi525/status/1"}
        text = formatting._best_block(outcome)
        self.assertIn("免费预览", text)
        self.assertNotIn("🔒", text)

    def test_x_profile_line_when_known(self) -> None:
        """结论落在付费页、没有 X 账号时，campaign 里挂的 X 就是唯一能落到人身上的信息。"""
        outcome = self._paid_case()
        outcome.paywall["x_url"] = "https://twitter.com/ChizuCheese8"
        text = formatting._best_block(outcome)
        self.assertIn("🐦 她的 X：https://twitter.com/ChizuCheese8", text)

    def test_free_only_tier_line_is_dropped(self) -> None:
        """只有 Free 档时「档位：Free（免费）」等于没说。"""
        outcome = self._paid_case()
        outcome.paywall["tiers"] = [{"title": "Free", "cents": 0, "currency": "USD", "free": True}]
        text = formatting._best_block(outcome)
        self.assertNotIn("档位", text)

    def test_teaser_equal_to_conclusion_post_is_dropped(self) -> None:
        """预告指向的帖子就是结论那一条时，别自己再引用一遍自己。"""
        outcome = self._paid_case()
        outcome.grok = {"post_url": "https://x.com/asagiriairi002/status/2120058321285886140"}
        outcome.paywall["teaser"] = {
            "url": "https://x.com/asagiriairi002/status/2120058321285886140?utm=1",
            "kind": "teaser",
            "same_period": False,
            "when": "2026-11-10",
        }
        text = formatting._best_block(outcome)
        self.assertNotIn("免费预告", text)
        self.assertNotIn("顺带看到", text)

    def test_teaser_same_post_with_photo_suffix_is_dropped(self) -> None:
        """结论给的是 /photo/1，预告给的是同一条帖子，后缀不同也得认作同一帖。"""
        outcome = self._paid_case()
        outcome.best = Candidate(
            engine="lens",
            url="https://x.com/oioioi525/status/2106399214397988987/photo/1",
            platform="X (Twitter)",
            handle="@oioioi525",
            name="ran3",
            distance=18,
            status="vision",
        )
        outcome.paywall["teaser"] = {
            "url": "https://x.com/oioioi525/status/2106399214397988987",
            "kind": "teaser",
            "same_period": True,
            "when": "2026-10-03",
        }
        text = formatting._best_block(outcome)
        self.assertNotIn("免费预告", text)
        self.assertNotIn("顺带看到", text)

    def test_teaser_line_for_same_period(self) -> None:
        """这一期她自己 X 上发过预告时，给出链接并注明不一定是同一张。"""
        outcome = self._paid_case()
        outcome.paywall["teaser"] = {
            "url": "https://x.com/oioioi525/status/1974108040506069456",
            "kind": "announcement",
            "when": "2026-10-03",
            "same_period": True,
        }
        text = formatting._best_block(outcome)
        self.assertIn("免费预告", text)
        self.assertIn("这一期", text)
        self.assertIn("不一定是同一张", text)
        self.assertNotIn("🔒", text)

    def test_teaser_from_other_period_not_sold_as_preview(self) -> None:
        """搜到的是上一期的上架通知时，不能写成这一期的免费预告。"""
        outcome = self._paid_case()
        outcome.paywall["teaser"] = {
            "url": "https://x.com/oioioi525/status/1974108040506069456",
            "kind": "announcement",
            "when": "2026-10-03",
            "same_period": False,
        }
        text = formatting._best_block(outcome)
        self.assertIn("顺带看到", text)
        self.assertIn("2026-10-03", text)
        self.assertIn("不是这一期", text)
        self.assertNotIn("免费预告", text)

    def test_nothing_when_no_paywall(self) -> None:
        outcome = SearchOutcome(status="not_found", best=None, candidates=[], total_candidates=0)
        self.assertNotIn("售卖页", formatting._best_block(outcome))


class XProfileLinkTest(unittest.TestCase):
    """X 上给的是帖子链接，账号主页还得单独写出来。"""

    def test_best_candidate_shows_profile(self) -> None:
        best = Candidate(
            engine="lens",
            url="https://x.com/oioioi525/status/2119651416868540557",
            platform="X (Twitter)",
            handle="oioioi525",
            name="ran3",
            status="match",
            note="本人发过这张图",
        )
        outcome = SearchOutcome(status="ok", best=best, candidates=[best], total_candidates=1)
        self.assertIn("🐦 X 主页：https://x.com/oioioi525", formatting._best_block(outcome))

    def test_grok_post_shows_profile(self) -> None:
        outcome = SearchOutcome(status="ok", best=None, candidates=[], total_candidates=0)
        outcome.grok = {
            "tier": "post",
            "handle": "Banbanko_",
            "post_url": "https://x.com/Banbanko_/status/2119974818808492177",
        }
        self.assertIn("🐦 X 主页：https://x.com/Banbanko_", formatting._best_block(outcome))


class XIdentityTest(unittest.TestCase):
    """微博 UID 换昵称、再换到 X 号那条线怎么落到文案上。"""

    def _vision_best(self, uid: str = "7652767178") -> Candidate:
        best = Candidate(
            engine="lens",
            url=f"https://weibo.com/{uid}/RqDnJ6SQY",
            platform="微博",
            handle=uid,
            distance=29,
            status="vision",
            note="视觉复核：同一个人（指纹距离 29，超过阈值 8）",
        )
        best.finalize()
        return best

    def test_seen_reports_the_right_account_without_claiming_source(self) -> None:
        """找到她的 X 号、但最近没发这张：要写清「人没错、原帖在别处」。"""
        outcome = SearchOutcome(
            status="not_found",
            best=self._vision_best(),
            x_identity={
                "status": "seen",
                "name": "纸悦Etsu_ko",
                "weibo": {"name": "纸悦Etsu_ko", "followers": 153067},
                "handle": "Etsuko827",
                "x_name": "纸悦Etsu_ko",
                "followers": 12345,
                "reason": "最近十几条带图帖里没这张",
            },
        )
        text = formatting._best_block(outcome)
        self.assertIn("@Etsuko827", text)
        self.assertIn("15.3 万粉", text)
        self.assertIn("这人应该没错", text)
        self.assertIn("没找到同一张图", text)

    def test_hit_explains_how_the_handle_was_found(self) -> None:
        """换到号并命中时，结论是那条帖子，另起一行交代号是怎么来的。"""
        best = Candidate(
            engine="identity",
            url="https://x.com/Etsuko827/status/2119988412052840742",
            platform="X (Twitter)",
            handle="@Etsuko827",
            name="纸悦Etsu_ko",
            distance=0,
            status="match",
            note="按微博昵称找到 X @Etsuko827：它自己的带图帖里有这张图（距离 0）",
        )
        best.finalize()
        outcome = SearchOutcome(
            status="ok",
            best=best,
            x_identity={
                "status": "hit",
                "name": "纸悦Etsu_ko",
                "weibo": {"name": "纸悦Etsu_ko", "followers": 153067},
                "handle": "Etsuko827",
                "x_name": "纸悦Etsu_ko",
                "followers": 12345,
                "post": "https://x.com/Etsuko827/status/2119988412052840742",
                "distance": 0,
            },
        )
        text = formatting._best_block(outcome)
        self.assertIn("本人发过这张图", text)
        self.assertIn("https://x.com/Etsuko827/status/2119988412052840742", text)
        self.assertIn("这个 X 号是按名字找到的", text)

    def test_none_only_mentions_the_weibo_name(self) -> None:
        """检索没给出号时，至少把昵称写出来——UID 本身搜不出人。"""
        outcome = SearchOutcome(
            status="not_found",
            best=self._vision_best(),
            x_identity={
                "status": "none",
                "name": "纸悦Etsu_ko",
                "weibo": {"name": "纸悦Etsu_ko", "followers": 153067},
                "reason": "检索没给出 X 号",
            },
        )
        text = formatting._best_block(outcome)
        self.assertIn("纸悦Etsu_ko", text)
        self.assertIn("没搜到对应的 X 号", text)

    def test_no_identity_leaves_the_block_untouched(self) -> None:
        outcome = SearchOutcome(status="not_found", best=self._vision_best())
        text = formatting._best_block(outcome)
        self.assertNotIn("按名字", text)


class RepostAuthorTest(unittest.TestCase):
    """命中搬运站之后翻没翻候选里的 X 号，要能看出来。"""

    def _site_best(self) -> Candidate:
        best = Candidate(
            engine="lens",
            url="https://www.jh361.com/archives/196738",
            platform="jh361.com",
            name="推特高颜值萝莉染三COS明日方舟终末地洛茜大尺度写真",
            distance=2,
            status="match",
            note="指纹一致（距离 2）",
        )
        best.finalize()
        return best

    def test_scanned_handles_only_show_up_in_more(self) -> None:
        """「翻过哪几个号」属于怎么找的，只在「更多」里出现。"""
        outcome = SearchOutcome(
            status="ok",
            best=self._site_best(),
            repost_author={"status": "none", "scanned": ["oioioi525", "Purugear"], "failed": []},
        )
        first = formatting._best_block(outcome)
        self.assertNotIn("oioioi525", first)
        more = formatting._best_block(outcome, detail=True)
        self.assertIn("@oioioi525", more)
        self.assertIn("@Purugear", more)
        self.assertIn("没找到这张", more)

    def test_dirty_scan_value_is_not_shown_as_handle(self) -> None:
        """图集页编号被当成 handle 收进来（"UID 1856233540"），不能写成 @UID …。"""
        outcome = SearchOutcome(
            status="ok",
            best=self._site_best(),
            repost_author={
                "status": "none",
                "scanned": ["xidaidai", "UID 1856233540"],
                "failed": [],
            },
        )
        more = formatting._best_block(outcome, detail=True)
        self.assertIn("@xidaidai", more)
        self.assertNotIn("UID 1856233540", more)

    def test_failed_lookup_is_not_written_as_absent(self) -> None:
        """某个号这次没翻成，要单独说，不能混进「都没有」。"""
        outcome = SearchOutcome(
            status="ok",
            best=self._site_best(),
            repost_author={"status": "none", "scanned": ["a_one"], "failed": ["a_one"]},
        )
        more = formatting._best_block(outcome, detail=True)
        self.assertIn("没翻成", more)

    def test_hit_says_the_repost_was_just_a_copy(self) -> None:
        outcome = SearchOutcome(
            status="ok",
            best=self._site_best(),
            repost_author={
                "status": "hit",
                "scanned": ["oioioi525"],
                "failed": [],
                "handle": "oioioi525",
                "post": "https://x.com/oioioi525/status/2114312460266090942",
                "distance": 0,
                "x_name": "ran3",
            },
        )
        text = formatting._best_block(outcome)
        self.assertIn("@oioioi525", text)
        self.assertIn("搬运站那条只是转贴", text)

    def test_no_hunt_leaves_no_trace(self) -> None:
        outcome = SearchOutcome(status="ok", best=self._site_best())
        more = formatting._best_block(outcome, detail=True)
        self.assertNotIn("也翻过候选里", more)


if __name__ == "__main__":
    unittest.main()


class WeiboClueLineTest(unittest.TestCase):
    """微博反查那句：搜到谁要写清粉丝数和主页，只有路人号也要照实说。"""

    def _make(self, weibo: dict | None) -> SearchOutcome:
        item = Candidate(
            engine="baidu",
            url="https://weibo.com/u/1234567890",
            distance=22,
            status="suspect",
            platform="weibo.com",
        )
        item.finalize()
        return SearchOutcome(status="not_found", best=None, candidates=[item], weibo=weibo)

    def test_hit_shows_name_fans_and_url(self) -> None:
        text = formatting._best_block(
            self._make(
                {
                    "status": "hit",
                    "kind": "name",
                    "query": "萌生w",
                    "name": "萌生www",
                    "followers": 194,
                    "url": "https://weibo.com/u/2729265057",
                    "source": "Grok 读数",
                }
            )
        )
        self.assertIn("📱 微博：萌生www（粉丝 194）https://weibo.com/u/2729265057", text)
        self.assertIn("Grok 读数", text)

    def test_none_says_what_it_found(self) -> None:
        """只搜到路人号时要说「搜过」＋最大粉丝数，别让人以为没查。"""
        text = formatting._best_block(
            self._make(
                {
                    "status": "none",
                    "query": "青生w",
                    "max_fans": 102,
                    "source": "水印",
                }
            )
        )
        self.assertIn("按「青生w」搜过", text)
        self.assertIn("102", text)
        self.assertIn("路人号", text)

    def test_none_without_any_match(self) -> None:
        text = formatting._best_block(
            self._make({"status": "none", "query": "青生w", "max_fans": None})
        )
        self.assertIn("没有昵称对得上的号", text)

    def test_absent_weibo_adds_nothing(self) -> None:
        text = formatting._best_block(self._make(None))
        self.assertNotIn("📱 微博", text)

    def test_expired_cookie_is_said_out_loud(self) -> None:
        """填了登录 cookie 又失效时，必须说一句，否则看着像「微博反查没反应」。"""
        text = formatting._best_block(
            self._make({"status": "error", "reason": "cookie", "query": "青生w"})
        )
        self.assertIn("登录态失效", text)
        self.assertIn("不填 cookie 也能用", text)


class FirstReplyTest(unittest.TestCase):
    """首次结果改成普通图文消息：文字带结论与「更多」入口，图最多三张。"""

    def _candidate(self, index: int) -> Candidate:
        item = Candidate(
            engine="lens",
            url=f"https://www.pixiv.net/artworks/{index}",
            platform="pixiv",
            distance=20 + index,
            status="suspect",
            image_url=f"https://img.example/{index}.jpg",
        )
        item.finalize()
        return item

    def test_text_carries_conclusion_and_more_entry(self) -> None:
        best = Candidate(engine="lens", url="https://x.com/a/status/1", status="match", distance=4)
        best.finalize()
        outcome = SearchOutcome(status="ok", best=best, candidates=[best], image_b64="BEST")
        text, images = build_first_reply(_task(outcome), command="盆地找鸡")
        self.assertIn("盆地找鸡", text)
        self.assertIn("s-test", text)
        self.assertIn("盆地找鸡 更多 s-test", text)
        self.assertEqual(images, ["BEST"])

    def test_images_capped_at_three(self) -> None:
        items = [self._candidate(i) for i in range(1, 6)]
        outcome = SearchOutcome(
            status="not_found",
            best=None,
            candidates=items,
            image_b64="REF",
            images={item.image_url: f"IMG{i}" for i, item in enumerate(items, start=1)},
        )
        _text, images = build_first_reply(_task(outcome), command="盆地找鸡")
        self.assertLessEqual(len(images), 3)
        self.assertEqual(images[0], "REF")

    def test_same_image_is_not_repeated(self) -> None:
        best = Candidate(engine="lens", url="https://x.com/a/status/1", status="match", distance=4)
        best.finalize()
        outcome = SearchOutcome(
            status="ok",
            best=best,
            candidates=[best],
            image_b64="SAME",
            images={best.image_url: "SAME"},
        )
        _text, images = build_first_reply(_task(outcome), command="盆地找鸡")
        self.assertEqual(images, ["SAME"])

    def test_max_images_argument_is_respected(self) -> None:
        items = [self._candidate(i) for i in range(1, 6)]
        outcome = SearchOutcome(
            status="not_found",
            candidates=items,
            images={item.image_url: f"IMG{i}" for i, item in enumerate(items, start=1)},
        )
        _text, images = build_first_reply(_task(outcome), command="盆地找鸡", max_images=1)
        self.assertEqual(len(images), 1)


class GallerySourceLineTest(unittest.TestCase):
    """落点是泄露站时，发布者主页上的 X 要摆进结论——那单就是这样丢的。"""

    POST = "https://picazor.com/en/maonu164196-1/48"

    def _make_outcome(self, **kwargs) -> SearchOutcome:
        best = Candidate(
            engine="lens",
            url=self.POST,
            distance=7,
            status="match",
            platform="picazor.com",
            name="Maonu164196 | 猫奴",
        )
        best.finalize()
        return SearchOutcome(status="ok", best=best, candidates=[best], **kwargs)

    def test_author_page_link_is_shown(self) -> None:
        outcome = self._make_outcome(
            gallery_sources=[
                {
                    "platform": "X",
                    "handle": "maonu164196",
                    "url": "https://x.com/maonu164196",
                    "count": 1,
                    "site": "picazor.com",
                    "page": self.POST,
                    "author_page": "https://picazor.com/en/maonu164196-1",
                }
            ]
        )
        text = formatting._best_block(outcome)
        self.assertIn("发布者主页写着 X @maonu164196", text)
        self.assertIn("https://x.com/maonu164196", text)
        self.assertIn("点开核对", text)

    def test_post_page_source_keeps_old_wording(self) -> None:
        outcome = self._make_outcome(
            gallery_sources=[
                {
                    "platform": "Instagram",
                    "handle": "menruinyanko",
                    "url": "https://instagram.com/menruinyanko",
                    "count": 9,
                    "site": "4play.to",
                    "page": "https://4play.to/koleksi/235/1847",
                }
            ]
        )
        text = formatting._best_block(outcome)
        self.assertIn("来自 4play.to 页面标的来源", text)
        self.assertIn("站方标注，未必是作者本人", text)

    def test_same_handle_from_two_paths_is_listed_once(self) -> None:
        outcome = self._make_outcome(
            vision={"sources": [{"platform": "X", "handle": "maonu164196", "url": "https://x.com/maonu164196", "site": "picazor.com"}]},
            gallery_sources=[
                {"platform": "X", "handle": "maonu164196", "url": "https://x.com/maonu164196", "site": "picazor.com", "author_page": "https://picazor.com/en/maonu164196-1"}
            ],
        )
        text = formatting._best_block(outcome)
        self.assertEqual(text.count("@maonu164196"), 1)


class TitleAuthorLineTest(unittest.TestCase):
    """标题里的名字对上一个 X 号时，要写清来历，别让人以为是指纹对上的。"""

    def _make_outcome(self, **kwargs) -> SearchOutcome:
        best = Candidate(
            engine="lens",
            url="https://blog.52ku.uk/2248/",
            distance=2,
            status="match",
            platform="blog.52ku.uk",
            name="染三ran3 - 露露卡[108P7V-1.23GB]",
        )
        best.finalize()
        return SearchOutcome(status="ok", best=best, candidates=[best], **kwargs)

    def test_named_account_is_shown_as_a_clue(self) -> None:
        outcome = self._make_outcome(
            title_author={
                "status": "named",
                "author": "染三ran3",
                "name": "染三",
                "handle": "ran3ran3ran3",
                "x_name": "染三 ran3",
                "variants": ["ran3", "ran3ran3", "ran3ran3ran3"],
                "scanned": ["ran3ran3ran3"],
                "via": "rule",
            }
        )
        text = formatting._best_block(outcome)
        self.assertIn("https://x.com/ran3ran3ran3", text)
        self.assertIn("点开自己核一下", text)

    def test_page_written_handle_is_shown_as_a_clue(self) -> None:
        """页面标题自己写着的号（2c76 的 @yummychiyo）：只当线索，说明来路。"""
        outcome = self._make_outcome(
            title_author={
                "status": "seen",
                "author": "Model Kokura Chiyo",
                "name": "Kokura Chiyo",
                "handle": "yummychiyo",
                "x_name": "こくらちよ",
                "variants": ["yummychiyo"],
                "scanned": ["yummychiyo"],
                "via": "title",
                "explicit": True,
            }
        )
        lines = formatting._title_author_lines(outcome)
        self.assertTrue(lines)
        self.assertIn("页面标题里直接写着 @yummychiyo", lines[0])
        self.assertIn("https://x.com/yummychiyo", lines[0])
        self.assertIn("点开自己核一下", lines[1])

    def test_broken_profile_url_is_not_printed(self) -> None:
        """老任务里存着 ``x.com/me/xxx`` 这种垃圾地址时，别把链接摆出去。"""
        outcome = SearchOutcome(
            vision={
                "watermark": "t.me/exhentai5starcosplay",
                "watermark_handle": "me/exhentai5starcosplay",
                "watermark_url": "https://x.com/me/exhentai5starcosplay",
                "watermark_state": "ok",
                "watermark_note": "这个号存在，但没有原图，没法核对它发没发过",
            }
        )
        text = formatting._vision_watermark_line(outcome)
        self.assertIn("t.me/exhentai5starcosplay", text)
        self.assertNotIn("x.com/me/", text)

    def test_normal_profile_url_is_kept(self) -> None:
        outcome = SearchOutcome(
            vision={
                "watermark": "kuru_xox",
                "watermark_handle": "kuru_xox",
                "watermark_url": "https://x.com/kuru_xox",
                "watermark_state": "ok",
                "watermark_note": "这个号存在，但没有原图，没法核对它发没发过",
            }
        )
        self.assertIn("https://x.com/kuru_xox", formatting._vision_watermark_line(outcome))

    def test_sentence_watermark_is_not_shown(self) -> None:
        """视觉把漫画对话框整句读成水印：那是台词，不摆到首屏当线索。"""
        outcome = SearchOutcome(
            vision={
                "watermark": "你就给我 艾草 再跟我说 说这几个字",
                "watermark_state": "missing",
            }
        )
        text = formatting._vision_watermark_line(outcome)
        self.assertNotIn("艾草", text)
        self.assertEqual(text, "")

    def test_name_and_account_are_split_in_the_line(self) -> None:
        """「染三ran3」要拆成名字「染三」+ 账号「ran3」，别当成一个人名。"""
        outcome = self._make_outcome(
            title_author={
                "status": "named",
                "author": "染三ran3",
                "name": "染三",
                "handle": "ran3ran3ran3",
                "x_name": "染三 ran3",
                "via": "rule",
            }
        )
        lines = formatting._title_author_lines(outcome)
        # 拆的是标题里那串原样名字（染三ran3），不是最后命中的反拼号（ran3ran3ran3）
        self.assertIn("拆开是名字「染三」+ 账号「ran3」", lines[0])
        self.assertIn("@ran3ran3ran3", lines[0])

    def test_llm_extraction_is_mentioned(self) -> None:
        """走模型抽的名字要说明，别让人以为还是规则切的。"""
        outcome = self._make_outcome(
            title_author={
                "status": "named",
                "author": "染三ran3",
                "name": "染三",
                "handle": "ran3ran3ran3",
                "x_name": "染三 ran3",
                "via": "llm",
            }
        )
        lines = formatting._title_author_lines(outcome)
        self.assertTrue(any("模型" in line for line in lines))
        self.assertFalse(
            any("模型" in line for line in formatting._title_author_lines(self._make_outcome(
                title_author={
                    "status": "named",
                    "author": "染三ran3",
                    "name": "染三",
                    "handle": "ran3ran3ran3",
                    "x_name": "染三 ran3",
                    "via": "rule",
                }
            )))
        )

    def test_hit_is_not_repeated_in_extra_lines(self) -> None:
        """命中时结论已经换成那条帖，别再加一行重复的账号。"""
        outcome = self._make_outcome(
            title_author={"status": "hit", "author": "染三ran3", "handle": "ran3ran3ran3", "post": "https://x.com/ran3ran3ran3/status/1"}
        )
        self.assertEqual(formatting._title_author_lines(outcome), [])

    def test_none_only_speaks_in_detail(self) -> None:
        outcome = self._make_outcome(
            title_author={"status": "none", "author": "染三ran3", "variants": ["ran3", "ran3ran3"], "scanned": []}
        )
        self.assertEqual(formatting._title_author_lines(outcome), [])
        self.assertTrue(formatting._title_author_lines(outcome, detail=True))


class TraceLinesTest(unittest.TestCase):
    """「这次是怎么找的」只在更多里给，首条不加。"""

    def _make(self, trace):
        return SearchOutcome(status="not_found", trace=trace)

    def test_hidden_in_first_reply(self) -> None:
        outcome = self._make([{"step": "读水印", "state": "skip", "note": "视觉开关关着"}])
        self.assertEqual(formatting._trace_lines(outcome), [])

    def test_shown_in_more(self) -> None:
        outcome = self._make(
            [
                {"step": "读水印", "state": "ran", "note": "原图单独读，图上读到「染三ran3」"},
                {"step": "标题作者", "state": "none", "note": "标题里没认出名字"},
                {"step": "重读水印", "state": "skip", "note": "水印已经核到帖子 https://x.com/a/status/1"},
            ]
        )
        lines = formatting._trace_lines(outcome, detail=True)
        self.assertEqual(lines[1], "🧭 这次是怎么找的")
        self.assertTrue(any("读水印：原图单独读" in line for line in lines))
        self.assertTrue(any(line.startswith("× 标题作者") for line in lines))
        self.assertTrue(any(line.startswith("○ 重读水印") for line in lines))

    def test_empty_trace_writes_nothing(self) -> None:
        self.assertEqual(formatting._trace_lines(self._make([]), detail=True), [])

    def test_bad_entries_are_skipped(self) -> None:
        lines = formatting._trace_lines(self._make([{"state": "ran"}, "乱码"]), detail=True)
        self.assertEqual(lines, ["—", "🧭 这次是怎么找的"])

    def test_trace_survives_the_round_trip(self) -> None:
        """落盘再读回来不能把这份记录弄丢：回「更多」和重放都要看得到。"""
        outcome = SearchOutcome(
            status="ok", trace=[{"step": "读水印", "state": "ran", "note": "读到「染三ran3」"}]
        )
        restored = SearchOutcome.from_summary(outcome.to_summary())
        self.assertEqual(restored.trace, outcome.trace)


class SearchPageLineTest(unittest.TestCase):
    """反解到号、图对不上时，这句话必须出现在结论里。

    以前只挂在搜索页那条候选的 account_note 上，而那条永远是 suspect、不会被
    `_pick_best` 选中——用户完全看不到这一步跑过。
    """

    def test_miss_note_reaches_the_conclusion(self) -> None:
        outcome = SearchOutcome(status="not_found")
        outcome.search_page = {
            "state": "none",
            "note": "「XxMiss Naruko」反解到 3 个号，投稿封面都对不上",
        }
        text = formatting._best_block_core(outcome)
        self.assertIn("搜索页反解", text)
        self.assertIn("XxMiss Naruko", text)

    def test_no_search_page_keeps_quiet(self) -> None:
        outcome = SearchOutcome(status="not_found")
        self.assertNotIn("搜索页反解", formatting._best_block_core(outcome))

    def test_search_page_survives_the_round_trip(self) -> None:
        outcome = SearchOutcome(status="not_found", search_page={"state": "none", "note": "x"})
        restored = SearchOutcome.from_summary(outcome.to_summary())
        self.assertEqual(restored.search_page, {"state": "none", "note": "x"})


class ShopPageFilterTest(unittest.TestCase):
    """838e：可莉背包的图，参考区被同款商品页占满，看着像淘宝搜索。"""

    def test_shop_pages_are_not_listed(self) -> None:
        shop = Candidate(
            engine="lens",
            url="https://dokidokicos.com/products/dokidoki-game-genshin-impact-cosplay-klee-itabag",
            platform="dokidokicos.com",
            distance=24,
            status="mismatch",
        )
        shop.finalize()
        other = Candidate(
            engine="lens",
            url="https://example.com/post/1",
            platform="example.com",
            distance=30,
            status="mismatch",
        )
        other.finalize()
        outcome = SearchOutcome(status="not_found", best=None, candidates=[shop, other])
        groups = engine_groups(outcome, None, 10)
        urls = [item.url for _, items in groups for item in items]
        self.assertNotIn(shop.url, urls)
        self.assertIn(other.url, urls)

    def test_only_shop_pages_drop_the_engine_group(self) -> None:
        shop = Candidate(
            engine="baidu",
            url="https://www.gcosplay.com/products/x",
            platform="gcosplay.com",
            distance=25,
            status="mismatch",
        )
        shop.finalize()
        outcome = SearchOutcome(status="not_found", best=None, candidates=[shop])
        self.assertEqual(engine_groups(outcome, None, 10), [])


class OtherAccountsLinesTest(unittest.TestCase):
    """其它平台账号那一行：核到图才敢说「也发过这张」，没核到只能列账号。

    838e 那单的 TikTok `@starrychibun` 以前根本没露过面；现在要露，也必须写清
    它只是账号线索——TikTok 和 IG 没有公开封面可比，含糊过去就等于骗人。
    """

    def test_hit_says_she_posted_it_elsewhere(self) -> None:
        outcome = SearchOutcome(
            status="ok",
            other_accounts={
                "status": "hit",
                "hit": {
                    "platform": "B站",
                    "handle": "9",
                    "name": "真号",
                    "url": "https://space.bilibili.com/9",
                    "distance": 3,
                },
                "accounts": [
                    {
                        "kind": "bilibili",
                        "platform": "B站",
                        "handle": "9",
                        "url": "https://space.bilibili.com/9",
                        "name": "真号",
                    },
                    {
                        "kind": "tiktok",
                        "platform": "TikTok",
                        "handle": "starrychibun",
                        "url": "https://www.tiktok.com/@starrychibun",
                    },
                ],
            },
        )
        lines = formatting._other_accounts_lines(outcome)
        self.assertIn("也发过这张", lines[0])
        self.assertIn("指纹距离 3", lines[0])
        joined = "\n".join(lines)
        self.assertIn("TikTok @starrychibun", joined)
        # 已经当结论的那个号不再在线索里重复一遍
        self.assertEqual(joined.count("B站 真号"), 1)
        self.assertIn("只是账号线索", joined)

    def test_clues_only_do_not_claim_verification(self) -> None:
        outcome = SearchOutcome(
            status="not_found",
            other_accounts={
                "status": "seen",
                "hit": None,
                "accounts": [
                    {
                        "kind": "tiktok",
                        "platform": "TikTok",
                        "handle": "starrychibun",
                        "url": "https://www.tiktok.com/@starrychibun",
                    }
                ],
            },
        )
        lines = formatting._other_accounts_lines(outcome)
        self.assertTrue(lines)
        self.assertNotIn("也发过这张", "\n".join(lines))
        self.assertIn("TikTok @starrychibun", lines[0])
        # 一个号都没核过图，必须写出来——「列出来」不等于「确认了」
        self.assertIn("没核到这张图", lines[0])

    def test_same_name_search_is_a_separate_sentence(self) -> None:
        """按 X handle 去别的平台搜到的号，不能和「候选页面上写着」混成一句。

        537b/22d8 那两单里，B 站号全是这么搜出来的（bili_75579684928、zhu回来了、
        TUCvintage…），说成「候选里写着」会让人以为这张图也发在那些号上。
        """
        outcome = SearchOutcome(
            status="ok",
            other_accounts={
                "status": "seen",
                "hit": None,
                "accounts": [
                    {
                        "kind": "instagram",
                        "platform": "Instagram",
                        "handle": "takina.lycoris_",
                        "url": "https://www.instagram.com/takina.lycoris_/",
                    },
                    {
                        "kind": "bilibili",
                        "platform": "B站",
                        "handle": "355633293",
                        "name": "TUCvintage",
                        "url": "https://space.bilibili.com/355633293",
                        "source": "按 X @thaiwang 找的同名 UP 主",
                    },
                ],
            },
        )
        lines = formatting._other_accounts_lines(outcome)
        joined = "\n".join(lines)
        page_line = next(line for line in lines if line.startswith("🌐 候选页面上写着"))
        name_line = next(line for line in lines if "同名搜到" in line)
        # 候选页面自带的 IG 号在前一句，按 handle 搜到的 B 站号在后一句
        self.assertIn("takina.lycoris_", page_line)
        self.assertNotIn("TUCvintage", page_line)
        self.assertIn("TUCvintage", name_line)
        self.assertIn("没核到这张图", joined)

    def test_nothing_collected_renders_nothing(self) -> None:
        self.assertEqual(formatting._other_accounts_lines(SearchOutcome()), [])

    def test_best_block_includes_the_line(self) -> None:
        best = Candidate(
            engine="lens",
            url="https://hotgirlpix.com/p/coser-x",
            title="小仓千代w",
            platform="hotgirlpix.com",
            distance=2,
            status="match",
        )
        best.finalize()
        outcome = SearchOutcome(
            status="ok",
            best=best,
            candidates=[best],
            other_accounts={
                "status": "seen",
                "hit": None,
                "accounts": [
                    {
                        "kind": "tiktok",
                        "platform": "TikTok",
                        "handle": "starrychibun",
                        "url": "https://www.tiktok.com/@starrychibun",
                    }
                ],
            },
        )
        self.assertIn("TikTok @starrychibun", formatting._best_block(outcome))


class HelpTextTest(unittest.TestCase):
    """帮助文案：纯文字、照着抄能触发，且不再提昵称。"""

    def test_lists_every_command(self) -> None:
        text = build_help("盆地找鸡", ttl_minutes=1440)
        for word in ("重搜", "更多", "直发", "xid"):
            self.assertIn(word, text)
        self.assertIn("盆地找鸡 图", text)

    def test_uses_real_command_not_nickname(self) -> None:
        """例子里必须是真指令：昵称只是显示名，抄了触发不了。"""
        text = build_help("盆地找鸡", ttl_minutes=60)
        self.assertNotIn("盆地寻人", text)
        self.assertIn("结果默认保留 1 小时", text)

    def test_is_plain_text_without_markdown_emphasis(self) -> None:
        text = build_help("盆地找鸡")
        self.assertNotIn("**", text)
        self.assertNotIn("```", text)
        self.assertLess(len(text), 600)

    def test_says_result_is_drawn_as_image(self) -> None:
        """12-10 改的口径：三种发法各有自己的指令，帮助里要写全。"""
        text = build_help("盆地找鸡")
        self.assertNotIn("卡片", text)
        self.assertIn("盆地找鸡 图", text)
        self.assertIn("盆地找鸡 直发", text)
        self.assertIn("盆地找鸡 转发", text)


class NameHuntPageSegmentTest(unittest.TestCase):
    """「按名字找出的主页」里不能出现站内功能页。

    11-28 那批摘要里存着 `Instagram/popular`，首屏原样印成「Instagram popular」，
    而且这些旧摘要还会被「更多」和重放再印一次——所以渲染侧也得挡。
    """

    def _text(self, profiles: list[dict]) -> str:
        outcome = SearchOutcome(status="not_found", total_candidates=1)
        outcome.name_hunt = {
            "status": "seen",
            "name": "小拿铁ouo",
            "profiles": profiles,
            "source": "",
        }
        text, _images = build_first_reply(_task(outcome), command="盆地找鸡")
        return text

    def test_drops_instagram_popular_page(self) -> None:
        text = self._text(
            [
                {
                    "platform": "Instagram",
                    "handle": "popular",
                    "url": "https://www.instagram.com/popular/xiaonatie/",
                }
            ]
        )
        self.assertNotIn("Instagram popular", text)
        # 全被挡掉时整行都不出现，而不是留个「：」挂空
        self.assertNotIn("按名字找出这些主页", text)

    def test_keeps_real_profile_next_to_it(self) -> None:
        text = self._text(
            [
                {
                    "platform": "Instagram",
                    "handle": "popular",
                    "url": "https://www.instagram.com/popular/xiaonatie/",
                },
                {"platform": "TikTok", "handle": "xiaonatie", "url": "https://tiktok.com/@xiaonatie"},
            ]
        )
        self.assertIn("TikTok xiaonatie", text)
        self.assertNotIn("popular", text)


class GrokErrorBriefTest(unittest.TestCase):
    """Grok 的报错原文不能进群：里面带着余额、request id 和整段中转站 JSON。"""

    def test_quota_is_called_quota(self) -> None:
        raw = (
            '调用 grok-4.7 失败：HTTP 403：{"error":{"message":"Insufficient user quota, '
            'remaining quota: ¥-0.007248 (request id: 2026（试过 grok-4.7）'
        )
        brief = formatting.grok_error_brief(raw)
        self.assertEqual(brief, "额度用完了")
        self.assertNotIn("quota", brief)
        self.assertNotIn("¥", brief)

    def test_auth_vs_timeout_vs_unknown(self) -> None:
        self.assertEqual(formatting.grok_error_brief("调用 x 失败：HTTP 401"), "中转站没认这个 key")
        self.assertEqual(formatting.grok_error_brief("中转站 210 秒内没响应"), "中转站没响应")
        self.assertEqual(formatting.grok_error_brief("奇怪的报错 abc"), "没跑通")
        self.assertEqual(formatting.grok_error_brief(""), "")

    def test_pending_block_is_explained(self) -> None:
        """额度刚用完的那十分钟里，提示要说得像人话。"""
        brief = formatting.grok_error_brief("上一次额度用完／key 被拒，这会儿先不试")
        self.assertIn("额度用完", brief)

    def test_first_reply_does_not_leak_raw_error(self) -> None:
        outcome = SearchOutcome(status="not_found", total_candidates=3)
        outcome.grok = {
            "ok": False,
            "tier": "none",
            "error": "调用 grok-4.7 失败：HTTP 403：Insufficient user quota, remaining quota: ¥-0.007248",
        }
        text, _images = build_first_reply(_task(outcome), command="盆地找鸡")
        self.assertIn("Grok 找人没做成：额度用完了", text)
        self.assertNotIn("Insufficient", text)
        self.assertNotIn("request id", text)


class SuspectsTailTest(unittest.TestCase):
    """「另有 N 条同角色」和「共收到 M 条」并成一句，别再让两个数字各说各话。"""

    def test_merges_total_into_one_line(self) -> None:
        first = Candidate(engine="lens", url="https://example.com/a", distance=22, status="suspect")
        first.finalize()
        second = Candidate(engine="yandex", url="https://example.com/b", distance=26, status="suspect")
        second.finalize()
        outcome = SearchOutcome(
            status="not_found",
            candidates=[first, second],
            total_candidates=68,
        )
        text, _images = build_first_reply(_task(outcome), command="盆地找鸡")
        self.assertIn("另有 2 条是同角色或同款服装的图", text)
        self.assertIn("备选全在参考区（共 68 条）", text)
        # 老写法会再单起一行「共收到 68 条结果」
        self.assertNotIn("共收到 68 条结果", text)


class VisionPickPreferenceTest(unittest.TestCase):
    """s-20261130-1235-4309：首屏摆的是距离 29 的搬运站，真正的线索在 X 上。"""

    def _task(self, outcome) -> SearchTask:
        return SearchTask(
            task_id="s-20261130-1235-4309",
            stream_id="g1",
            user_id="u1",
            status="done",
            outcome=outcome,
        )

    def test_x_account_beats_a_closer_repost_site(self) -> None:
        repost = Candidate(
            engine="lens",
            url="https://masterfap.net/photo/1",
            image_url="https://masterfap.net/1.jpg",
            distance=29,
            status="suspect",
            platform="masterfap.net",
            note="视觉复核：疑似同一个人，但那是 masterfap.net 上的页面、不是作者主页（指纹距离 29，超过阈值 8），仅供参考",
        )
        on_x = Candidate(
            engine="lens",
            url="https://x.com/moliyuYy/with_replies",
            image_url="https://pbs.twimg.com/media/a.jpg",
            distance=32,
            status="suspect",
            platform="X (Twitter)",
            handle="@moliyuYy",
            note="视觉复核：疑似同一个人，但那是转发页、图不是她发的（指纹距离 32，超过阈值 8），仅供参考",
        )
        outcome = SearchOutcome(
            status="not_found",
            candidates=[repost, on_x],
            vision={"ok": True, "checked": 4, "downgraded": 2, "reason": "同一张砖墙背景"},
        )
        text = formatting.build_text_summary(
            self._task(outcome), command="麦麦寻人", show_reference=True, limit=3
        )
        self.assertIn("视觉挑中的、带账号的那条", text)
        self.assertIn("x.com/moliyuYy", text)
        # 搬运站仍在参考区里，只是不再霸占首屏那一行
        self.assertNotIn("👉 视觉挑中的那条（masterfap.net", text)


class KnownAuthorOnRepostTest(unittest.TestCase):
    """搬运页降级但人已经认出来时，首屏要说清「是谁」，不能只有一句「未找到」。

    b0f7 那单：reddit 转载、标题署名 Mi Mi Mi (@heyymimimi)，Patreon 2026-09-20
    发过「soppo ❤️」。改之前首屏只有「未找到可靠出处」，看着像什么都没查到。
    """

    def _make_outcome(self) -> SearchOutcome:
        best = Candidate(
            engine="lens",
            url="https://www.reddit.com/r/GirlsFrontline2/comments/1wn1g3c/x/",
            title="Soppo cosplay by Mi Mi Mi (@heyymimimi) : r/GirlsFrontline2",
            source="Reddit",
            distance=0,
            status="suspect",
            downgrade="repost",
            platform="reddit.com",
            note="搬运页命中：这页上确实有这张图，但那是转载，不是作者发的",
            handle="@heyymimimi",
        )
        best.signature_handle = True
        return SearchOutcome(
            status="not_found",
            best=best,
            candidates=[best],
            title_author={
                "status": "named",
                "handle": "heyymimimi",
                "x_name": "Mi Mi Mi",
                "author": "heyymimimi",
            },
            paywall={
                "platform": "patreon",
                "shop": "https://www.patreon.com/heyymimimi",
                "post": {
                    "title": "soppo ❤️",
                    "url": "https://www.patreon.com/heyymimimi/posts/soppo-170060121",
                    "published": "2026-09-20",
                },
                "tiers": [
                    {"title": "Free", "cents": 0, "currency": "USD", "free": True}
                ],
                "handle": "heyymimimi",
            },
        )

    def test_names_the_author_and_points_at_the_paywall(self) -> None:
        text, _ = build_first_reply(_task(self._make_outcome()), command="盆地找鸡")
        self.assertIn("👤 人已经对上了：@heyymimimi（Mi Mi Mi）", text)
        self.assertIn("Patreon", text)
        # 已经说清是谁，标题账号那行只留链接，别把同一件事说两遍。
        self.assertIn("🔗 X 账号：https://x.com/heyymimimi", text)
        self.assertNotIn("她最近的带图帖里没翻到这张", text)

    def test_no_author_line_when_the_page_is_the_post(self) -> None:
        outcome = self._make_outcome()
        assert outcome.best is not None
        outcome.best.downgrade = ""
        outcome.best.status = "match"
        outcome.best.note = "指纹一致（距离 0）"
        text, _ = build_first_reply(_task(outcome), command="盆地找鸡")
        self.assertNotIn("人已经对上了", text)

