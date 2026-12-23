"""链接解析、账号提取与 key 池的单元测试。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import extract  # noqa: E402
from core.extract import (  # noqa: E402
    account_key,
    canonical_account_url,
    dead_site,
    dedupe_accounts,
    extract_identity,
    is_avatar_image,
    is_pixiv_platform,
    is_social_platform,
    pixiv_url_hint,
    is_x_platform,
    match_account,
    platform_of,
    promote_mirror,
    relevance_rank,
)
from core.engines import Candidate  # noqa: E402
from core.keypool import KeyPool  # noqa: E402


class ExtractIdentityTest(unittest.TestCase):
    """账号直接从链接或标题取，不抓页面。"""

    def test_x_status_url(self) -> None:
        name, handle = extract_identity(
            "https://x.com/NERUchi890/status/2111815792396493110",
            "NENE on X: \"...\"",
        )
        self.assertEqual(handle, "@NERUchi890")

    def test_x_profile_url(self) -> None:
        _name, handle = extract_identity("https://x.com/usagi_rr", "荣小兔头")
        self.assertEqual(handle, "@usagi_rr")

    def test_title_handle(self) -> None:
        name, handle = extract_identity("https://example.com/post/1", "荣小兔头 @usagi_rr - Twitter")
        self.assertEqual(handle, "@usagi_rr")
        self.assertEqual(name, "荣小兔头")

    def test_x_page_title_suffix_is_not_part_of_the_name(self) -> None:
        """x.com 标题是「名字 (@handle) / X」：账号抽走后不能剩「名字 () / X」。"""
        name, handle = extract_identity(
            "https://x.com/ranrankanu/status/2116861599533477933",
            "甘雨ランのお家 (@ranrankanu) / X",
        )
        self.assertEqual(handle, "@ranrankanu")
        self.assertEqual(name, "甘雨ランのお家")

    def test_bilibili_space(self) -> None:
        _name, handle = extract_identity("https://space.bilibili.com/123456", "某个UP")
        self.assertEqual(handle, "UID 123456")

    def test_bilibili_video(self) -> None:
        _name, handle = extract_identity("https://www.bilibili.com/video/BV1xx411c7mD", "视频标题")
        self.assertEqual(handle, "BV1xx411c7mD")

    def test_douyin_user(self) -> None:
        _name, handle = extract_identity("https://www.douyin.com/user/MS4wLjABAAAA", "某人")
        self.assertEqual(handle, "@MS4wLjABAAAA")

    def test_x_post_title_name_drops_body(self) -> None:
        """正文里的词不能当名字：``Happy Halloween!`` 曾推出 @halloween。"""
        self.assertEqual(
            extract.x_title_name('kiko on X: "Happy Halloween!" / X'), "kiko"
        )
        self.assertEqual(extract.x_title_name("普通标题"), "普通标题")

    def test_x_post_title_name_without_space(self) -> None:
        """中文名常把 on 贴在后面：``关先生on X: "…"``，不能整条当名字。"""
        self.assertEqual(
            extract.x_title_name('关先生on X: "转发的一条帖子正文"'),
            "关先生",
        )
        # 全角冒号、Twitter 老写法、空格随意都要认。
        self.assertEqual(extract.x_title_name("小明on Twitter：正文"), "小明")
        self.assertEqual(extract.x_title_name("小明  on   X : 正文"), "小明")

    def test_x_post_title_name_without_body(self) -> None:
        """截断的 X 标题 `Tsuki_月隐on X / X` 也要拆开。

        cf7d 那单：标题里 `on X` 后面没有冒号和正文，要求冒号的老规则匹配不上，
        名字尾巴带着 `on`（「Tsuki_月隐on」）去各平台搜了一轮，白花额度。
        """
        self.assertEqual(extract.x_title_name("Tsuki_月隐on X / X"), "Tsuki_月隐")
        self.assertEqual(extract.x_title_name("Tsuki_月隐on X"), "Tsuki_月隐")
        self.assertEqual(extract.x_title_name("Mio Kuuko on X / X"), "Mio Kuuko")
        # 名字自带 on 的英文词照旧不切
        self.assertEqual(extract.x_title_name("Canon X"), "Canon X")

    def test_x_post_title_name_keeps_word_ending_in_on(self) -> None:
        """名字里自带 on 的词不能被切开：``Nikon X: …`` 没有连接词，不算 X 帖标题。"""
        self.assertEqual(extract.x_title_name("Nikon X: 一台相机"), "Nikon X: 一台相机")

    def test_x_post_title_name_with_localized_connector(self) -> None:
        """连接词跟着 X 的界面语言走：阿拉伯语界面下就是 ``على X``。

        s-20261206-0116-0161071ddd14 那单：@panpianoatelier 的帖子标题整条
        「panpiano على X: "新しいメンバー限定動画！ #ノエラート ...」被当成名字
        摆上了首屏，连省略号一起。
        """
        self.assertEqual(
            extract.x_title_name(
                'panpiano على X: "新しいメンバー限定動画！ #ノエラート ...'
            ),
            "panpiano",
        )
        self.assertEqual(extract.x_title_name('panpiano sur X: "bonjour"'), "panpiano")
        self.assertEqual(extract.x_title_name('panpiano auf X: "hallo"'), "panpiano")
        self.assertEqual(extract.x_title_name("panpiano على X / X"), "panpiano")

    def test_x_post_title_name_drops_trailing_ellipsis(self) -> None:
        """搜索引擎截断留下的省略号不该挂在名字后面。"""
        self.assertEqual(extract.x_title_name("夏夏子 …"), "夏夏子")
        self.assertEqual(extract.x_title_name("夏夏子 ..."), "夏夏子")

    def test_x_title_text_strips_quotes(self) -> None:
        """正文单独取：名字那截不进正文，外面那圈引号也不该留给用户。"""
        self.assertEqual(
            extract.x_title_text('关先生on X: "转发的一条帖子正文"'),
            "转发的一条帖子正文",
        )
        self.assertEqual(extract.x_title_text("普通标题"), "")

    def test_no_identity(self) -> None:
        name, handle = extract_identity("https://example.com/gallery/9", "一张相册图")
        self.assertEqual(handle, "")
        self.assertEqual(name, "一张相册图")

    def test_x_post_title_keeps_only_name(self) -> None:
        """X 帖子的标题是「名字 on X: "正文"」，正文不能当名字发出去。"""
        name, handle = extract_identity(
            "https://x.com/YuMIkAnime/status/2117959676180701586",
            '□카🕯 on X: "그러니까 중국 사이트 듣도보도못한 계정 찾아서 ...',
        )
        self.assertEqual(name, "□카🕯")
        self.assertEqual(handle, "@YuMIkAnime")

    def test_x_post_identity_splits_body_from_name(self) -> None:
        """名字和正文挤在一串里要拆开（s-20261124-1648-f5a9）。"""
        name, handle = extract_identity(
            "https://x.com/someone/status/1981041372112310319",
            '关先生on X: "正文里 @了别人，但这不是作者"',
        )
        self.assertEqual(name, "关先生")
        # 正文里 @ 到的是别人，不能拿来当这条的作者号
        self.assertEqual(handle, "@someone")


class DeadSiteTest(unittest.TestCase):
    """关站的站不能当结论：半次元 2023-07 停服，链接点开是空页。"""

    def test_half_dimension_is_dead(self) -> None:
        self.assertEqual(dead_site("https://bcy.net/illust/detail/104171"), "半次元")
        self.assertEqual(dead_site("", "bcy.net"), "半次元")

    def test_live_site_is_not_dead(self) -> None:
        self.assertEqual(dead_site("https://www.pixiv.net/member_illust.php?id=1"), "")


class AccountPageTest(unittest.TestCase):
    """账号页识别：只认账号页，帖子页/搜索页不硬猜。"""

    def test_instagram_profile(self) -> None:
        _name, handle = extract_identity("https://www.instagram.com/usagi_rr/", "ins")
        self.assertEqual(handle, "@usagi_rr")

    def test_instagram_post_is_not_account(self) -> None:
        _name, handle = extract_identity("https://www.instagram.com/p/Cabc123/", "一条帖子")
        self.assertEqual(handle, "")

    def test_pixiv_member_normalized(self) -> None:
        _name, handle = extract_identity("https://www.pixiv.net/member.php?id=123456", "画师")
        self.assertEqual(handle, "UID 123456")
        self.assertEqual(
            canonical_account_url("https://www.pixiv.net/member.php?id=123456"),
            "https://www.pixiv.net/users/123456",
        )

    def test_weibo_uid(self) -> None:
        _name, handle = extract_identity("https://weibo.com/u/1234567890", "")
        self.assertEqual(handle, "UID 1234567890")

    def test_weibo_nickname(self) -> None:
        _name, handle = extract_identity("https://weibo.com/n/%E5%B0%8F%E7%99%BD", "")
        self.assertEqual(handle, "@小白")

    def test_weibo_status_is_not_account(self) -> None:
        self.assertIsNone(match_account("https://weibo.com/status/1234567890"))
        self.assertIsNone(match_account("https://m.weibo.cn/status/1234567890"))

    def test_x_intent_is_not_account(self) -> None:
        self.assertIsNone(match_account("https://x.com/intent/follow?screen_name=abc"))

    def test_x_status_gives_profile(self) -> None:
        account = match_account("https://x.com/usagi_rr/status/123")
        self.assertIsNotNone(account)
        assert account is not None
        self.assertEqual(account[1], "usagi_rr")
        self.assertEqual(account[2], "https://x.com/usagi_rr")


class AccountKeyTest(unittest.TestCase):
    def test_uid_and_at_normalized(self) -> None:
        self.assertEqual(account_key("微博", "UID 123"), account_key("微博", "123"))
        self.assertEqual(account_key("X (Twitter)", "@Usagi_RR"), account_key("X (Twitter)", "usagi_rr"))

    def test_empty(self) -> None:
        self.assertEqual(account_key("微博", ""), "")

    def test_dedupe_keeps_better_one(self) -> None:
        weak = Candidate(engine="lens", handle="@usagi_rr", platform="X (Twitter)", status="unverified")
        strong = Candidate(engine="yandex", handle="@Usagi_RR", platform="X (Twitter)", status="match", distance=0)
        kept = dedupe_accounts([weak, strong])
        self.assertEqual(kept, [strong])

    def test_dedupe_keeps_first(self) -> None:
        first = Candidate(engine="lens", handle="@usagi_rr", platform="X (Twitter)", distance=0)
        dup = Candidate(engine="yandex", handle="@usagi_rr", platform="X (Twitter)", distance=12)
        other = Candidate(engine="baidu", handle="@someone", platform="X (Twitter)")
        blank = Candidate(engine="lens", platform="aliexpress.ru")
        blank2 = Candidate(engine="baidu", platform="aliexpress.ru")
        kept = dedupe_accounts([first, dup, other, blank, blank2])
        self.assertEqual(kept, [first, other, blank, blank2])


class PromoteSotweTest(unittest.TestCase):
    """X 镜像站还原成 x.com；handle 以标题为准，避免路径多余下划线。"""

    def test_promote_uses_title_handle(self) -> None:
        url, title = promote_mirror("https://sotwe.com/usagi_rr_", "荣小兔头 @usagi_rr - Twitter")
        self.assertEqual(url, "https://x.com/usagi_rr")
        self.assertEqual(title, "荣小兔头 @usagi_rr")

    def test_promote_falls_back_to_path(self) -> None:
        url, _title = promote_mirror("https://sotwe.com/miaomiaonyaw", "喵喵")
        self.assertEqual(url, "https://x.com/miaomiaonyaw")

    def test_promote_twstalker_subdomain(self) -> None:
        url, title = promote_mirror(
            "https://site.twstalker.com/www_wdzzsa",
            "白武男.帝者战神@www_wdzzsa - Twitter Profile | TwStalker",
        )
        self.assertEqual(url, "https://x.com/www_wdzzsa")
        self.assertEqual(title, "白武男.帝者战神@www_wdzzsa")

    def test_non_sotwe_untouched(self) -> None:
        url, title = promote_mirror("https://x.com/a/status/1", "标题")
        self.assertEqual((url, title), ("https://x.com/a/status/1", "标题"))


class PlatformTest(unittest.TestCase):
    def test_platform_names(self) -> None:
        self.assertEqual(platform_of("https://x.com/a/status/1"), "X (Twitter)")
        self.assertEqual(platform_of("https://www.bilibili.com/video/BV1"), "B站")
        self.assertEqual(platform_of("https://www.douyin.com/user/x"), "抖音")
        self.assertEqual(platform_of("https://weibo.com/u/123"), "微博")
        self.assertEqual(platform_of("https://www.pinterest.com/pin/1"), "Pinterest")

    def test_xxx_domain_not_x(self) -> None:
        # `"x.com" in "de.hentai-cosplay-xxx.com"` 会命中，曾经把带 xxx 的资源站判成 X。
        self.assertEqual(platform_of("https://de.hentai-cosplay-xxx.com/a"), "de.hentai-cosplay-xxx.com")
        self.assertEqual(platform_of("https://xxx.com/a"), "xxx.com")

    def test_x_subdomain_still_x(self) -> None:
        self.assertEqual(platform_of("https://mobile.x.com/a/status/1"), "X (Twitter)")
        self.assertEqual(platform_of("https://twitter.com/a/status/1"), "X (Twitter)")
        self.assertEqual(platform_of("https://sotwe.com/a"), "X (Twitter)")

    def test_lookalike_domains_are_not_those_platforms(self) -> None:
        """其余平台原来是子串判断，`notbilibili.com`、`fakeinstagram.com` 都会认错。"""
        for url, expected in (
            ("https://notbilibili.com/video/BV1", "notbilibili.com"),
            ("https://fakeinstagram.com/p/1", "fakeinstagram.com"),
            ("https://fakepinterest.com/pin/1", "fakepinterest.com"),
        ):
            with self.subTest(url=url):
                self.assertEqual(platform_of(url), expected)

    def test_pinterest_country_domains_still_work(self) -> None:
        # Pinterest 的国别域名不逐个列，按品牌前缀认
        self.assertEqual(platform_of("https://pinterest.de/pin/1"), "Pinterest")
        self.assertEqual(platform_of("https://media.pinterest.com/pin/1"), "Pinterest")

    def test_relevance_rank(self) -> None:
        self.assertEqual(relevance_rank("https://x.com/a"), 0)
        self.assertEqual(relevance_rank("https://pinterest.com/pin/1"), 2)

    def test_forum_pages(self) -> None:
        """论坛帖的标题不是人名：inven 那单把韩文帖子标题当名字发了出去。"""
        self.assertTrue(extract.is_forum_page("https://www.inven.co.kr/board/lostark/6271/4036037"))
        self.assertTrue(extract.is_forum_page("https://gall.dcinside.com/board/view/?id=1"))
        self.assertFalse(extract.is_forum_page("https://x.com/NERUchi890/status/1"))
        self.assertFalse(extract.is_forum_page("https://galleryepic.com/a"))
        self.assertFalse(extract.is_forum_page(""))
        # 12-17 20:44：OurPlay 帖子标题被当名字、NGA 帖的板块名被当作者、知乎回答同样
        self.assertTrue(extract.is_forum_page("https://m.ourplay.net/planet/thread/626307"))
        self.assertTrue(extract.is_forum_page("https://bbs.nga.cn/read.php?tid=47305007"))
        self.assertTrue(
            extract.is_forum_page(
                "https://www.zhihu.com/question/1966113839541097957/answer/1967876508438749290"
            )
        )
        # 12-22 15:51：233乐园《战舰世界》吐槽帖的漫画梗图被当成了出处
        self.assertTrue(
            extract.is_forum_page("https://www.233leyuan.com/post-detail/2121098286126825472")
        )

    def test_listing_pages(self) -> None:
        """站点标签页不是帖子：c8e9 那单把 nudebird 的 /tag/bang-dream/ 当成了命中。"""
        self.assertTrue(
            extract.listing_page_kind("https://nudebird.biz/tag/bang-dream/", "")
        )
        self.assertTrue(
            extract.listing_page_kind("https://site.example/category/cosplay/page/2/", "")
        )
        self.assertTrue(extract.listing_page_kind("https://site.example/?s=ran3", ""))
        # 标题里带 Archives 的也认，哪怕 URL 看着像一篇帖子
        self.assertTrue(
            extract.listing_page_kind(
                "https://site.example/post/1", "bang dream Archives - Nude Bird"
            )
        )
        # 具体帖子页不能误杀
        self.assertEqual(extract.listing_page_kind("https://xx.knit.bid/en/article/32501/", ""), "")
        self.assertEqual(extract.listing_page_kind("https://x.com/ran3ran3ran3/status/1", ""), "")
        # `/page/N` 自己不是列表页信号：文章、图集分页仍是同一篇（c077 就栽在这）
        self.assertEqual(
            extract.listing_page_kind(
                "https://www.hotgirlpix.com/p/coser-xiao-cang-qian-dai-w-8211-ming-ri-fang-zhou-w-yong-zhuang/page/2",
                "",
            ),
            "",
        )
        self.assertEqual(
            extract.listing_page_kind("https://xx.knit.bid/en/article/27949/page/3/", ""), ""
        )
        # 但列表页带分页时照样要认出来
        self.assertTrue(
            extract.listing_page_kind("https://nudebird.biz/tag/bang-dream/page/2/", "")
        )
        # 站点的合集页是列表，不是一篇帖子
        self.assertTrue(extract.listing_page_kind("https://www.hotgirlpix.com/collection/coser", ""))
        # 站内搜索结果页也是列表：946e5b 的 best 就是 joyreactor 搜「bbw big tits」的第 20 页
        self.assertTrue(
            extract.listing_page_kind("https://joyreactor.com/search/bbw big tits/20", "")
        )
        # 聚合站的招牌标题也认，哪怕 URL 看着像一篇帖子
        self.assertTrue(
            extract.listing_page_kind(
                "https://joyreactor.com/post/9564480",
                "bbw big tits - pictures, memes and posts on JoyReactor",
            )
        )
        self.assertEqual(extract.listing_page_kind("", ""), "")

    def test_listing_entry_link(self) -> None:
        """列表页里那张缩略图所属的帖子：往前找最近的链接。"""
        html = (
            '<div class="item"><a href="https://site.example/post/one/" title="[X] Maru">'
            '<img src="https://site.example/img/21-1792635363-592x888-c.webp"></a></div>'
        )
        self.assertEqual(
            extract.listing_entry_link(
                html,
                "https://site.example/img/21-1792635363-592x888-c.webp",
                "https://site.example/tag/bang-dream/",
            ),
            "https://site.example/post/one/",
        )
        # 懒加载把尺寸后缀改写过时，按文件名主干也能认出来
        self.assertEqual(
            extract.listing_entry_link(
                html, "https://site.example/img/21-1792635363.webp", "https://site.example/tag/x/"
            ),
            "https://site.example/post/one/",
        )
        # 定位不到图就返回空，别乱指一篇
        self.assertEqual(extract.listing_entry_link(html, "", "https://site.example/tag/x/"), "")
        # 指向列表页本身或图片文件的链接跳过
        nav = (
            '<a href="https://site.example/tag/other/">x</a>'
            '<a href="https://site.example/img/21-1792635363.webp">y</a>'
            '<img src="https://site.example/img/21-1792635363-592x888-c.webp">'
        )
        self.assertEqual(
            extract.listing_entry_link(
                nav, "21-1792635363", "https://site.example/tag/x/"
            ),
            "",
        )

    def test_site_name_is_not_an_account(self) -> None:
        """图的角落印着站名时，那不是作者账号。"""
        urls = [
            "https://cosplay.pixibb.com/coser-detective-precure-moria-ruruka/",
            "https://xx.knit.bid/en/article/32501/",
        ]
        self.assertTrue(extract.is_site_name("pixiBB", urls))
        self.assertTrue(extract.is_site_name("@PixiBB", urls))
        self.assertTrue(extract.is_site_name("knitbid", urls))
        # 真账号不能误杀
        self.assertFalse(extract.is_site_name("ran3ran3ran3", urls))
        self.assertFalse(extract.is_site_name("Pixi", urls))  # 不足 4 个字符不判
        self.assertFalse(extract.is_site_name("pixiBB", []))

    def test_page_main_image(self) -> None:
        """帖子页只认 og:image / twitter:image，别把站标当主图。"""
        self.assertEqual(
            extract.page_main_image(
                '<meta property="og:image" content="/uploads/a.webp">',
                "https://site.example/post/one/",
            ),
            "https://site.example/uploads/a.webp",
        )
        self.assertEqual(
            extract.page_main_image(
                '<meta content="https://cdn.example/b.jpg" name="twitter:image">',
                "https://site.example/post/one/",
            ),
            "https://cdn.example/b.jpg",
        )
        self.assertEqual(extract.page_main_image("<html></html>", "https://a.example/"), "")

    def test_request_posts(self) -> None:
        """求图帖不是出处：实测那单距离 0 命中「求出处」帖，被当成结论回了群。"""
        self.assertTrue(
            extract.is_request_post("有没有大佬知道这个远旅的动图出自哪里- 求出处- 司机社")
        )
        self.assertTrue(extract.is_request_post("求这个2D动画的出处- 求出处- 司机社"))
        # 求资源／求合集是同一个模子：946e 那单距离 2 命中「求大佬整理悠宝三岁
        # 最新合集」，被当成出处发了出去。
        self.assertTrue(
            extract.is_request_post("求大佬整理悠宝三岁最新合集- 咖啡馆- 萌の领域")
        )
        self.assertTrue(extract.is_request_post("求分享 小仓千代w 的合集"))
        self.assertTrue(extract.is_request_post("求全套 某某某"))
        self.assertTrue(extract.is_request_post("这是哪部番的角色"))
        self.assertTrue(extract.is_request_post("Who is this? found on pinterest"))
        # 正常帖子不能被误杀：标题里带「求」不代表是求图帖。
        self.assertFalse(extract.is_request_post("天宮こころ GIF"))
        self.assertFalse(extract.is_request_post("Kokoro Amamiya, virtual YouTuber, Nijisanji"))
        self.assertFalse(extract.is_request_post("ミミ on X: \"in da void\""))
        self.assertFalse(extract.is_request_post(""))
        self.assertFalse(extract.is_request_post("   "))

    def test_x_page_kind(self) -> None:
        """只有 status/<id> 能当原帖，主页和转发/回复列表页都不行。"""
        self.assertEqual(extract.x_page_kind("https://x.com/NERUchi890/status/2117586176714612824"), "post")
        self.assertEqual(extract.x_page_kind("https://x.com/a/status/1/photo/1"), "post")
        self.assertEqual(extract.x_page_kind("https://twitter.com/i/web/status/800792643705962496"), "post")
        self.assertEqual(extract.x_page_kind("https://x.com/NENEchi8890"), "profile")
        self.assertEqual(extract.x_page_kind("https://x.com/"), "profile")
        self.assertEqual(extract.x_page_kind("https://x.com/AlbertGreen69/with_replies"), "with_replies")
        self.assertEqual(extract.x_page_kind("https://x.com/a/reposts"), "reposts")
        self.assertEqual(extract.x_page_kind("https://x.com/a/media"), "media")
        self.assertEqual(extract.x_page_kind("https://x.com/search?q=abc"), "search")
        self.assertEqual(extract.x_page_kind("https://sotwe.com/a"), "profile")
        self.assertEqual(extract.x_page_kind("https://nudogram.com/models/x/1/"), "")

    def test_only_post_pages_count_as_original(self) -> None:
        self.assertTrue(extract.is_x_post_page("https://x.com/a/status/1"))
        self.assertFalse(extract.is_x_post_page("https://x.com/a/with_replies"))
        self.assertFalse(extract.is_x_post_page("https://x.com/a"))


class KeyPoolTest(unittest.TestCase):
    """多 key 轮询与冷却。"""

    def test_round_robin(self) -> None:
        pool = KeyPool(["a", "b"])
        self.assertEqual(pool.acquire(), "a")
        self.assertEqual(pool.acquire(), "b")
        self.assertEqual(pool.acquire(), "a")

    def test_failure_switches_key(self) -> None:
        pool = KeyPool(["a", "b"])
        first = pool.acquire()
        pool.mark_failure(first, cooldown_seconds=60)
        self.assertEqual(pool.acquire(), "b")
        pool.mark_failure("b", cooldown_seconds=60)
        self.assertIsNone(pool.acquire())
        self.assertEqual(pool.available_count(), 0)

    def test_success_clears_cooldown(self) -> None:
        pool = KeyPool(["a"])
        pool.mark_failure("a", cooldown_seconds=60)
        self.assertIsNone(pool.acquire())
        pool.mark_success("a")
        self.assertEqual(pool.acquire(), "a")

    def test_empty_pool(self) -> None:
        pool = KeyPool([])
        self.assertFalse(pool)
        self.assertIsNone(pool.acquire())


class XPlatformPreferenceTest(unittest.TestCase):
    def test_detects_x_platform(self) -> None:
        self.assertTrue(is_x_platform("X (Twitter)"))
        self.assertTrue(is_x_platform("x.com"))
        self.assertTrue(is_x_platform("twitter"))

    def test_other_platforms_are_not_x(self) -> None:
        for platform in ("picazor.com", "B站", "抖音", "pixiv.net", ""):
            with self.subTest(platform=platform):
                self.assertFalse(is_x_platform(platform))


class PixivPlatformTest(unittest.TestCase):
    def test_detects_pixiv(self) -> None:
        self.assertTrue(is_pixiv_platform("pixiv.net"))
        self.assertTrue(is_pixiv_platform("i.pximg.net"))
        self.assertTrue(is_pixiv_platform("", "https://www.pixiv.net/artworks/12345"))

    def test_fanbox_is_not_main_site(self) -> None:
        for platform, url in (("Pixiv FANBOX", "https://xxx.fanbox.cc/posts/1"), ("Twitter", "https://x.com/a")):
            with self.subTest(platform=platform):
                self.assertFalse(is_pixiv_platform(platform, url))


class PixivUrlHintTest(unittest.TestCase):
    """作品页地址里的作品号：镜像站路径、老式疑问参数都要读得出来，别的站不许认。"""

    def test_artwork_page(self) -> None:
        self.assertEqual(pixiv_url_hint("https://www.pixiv.net/artworks/152342429"), "152342429")
        self.assertEqual(pixiv_url_hint("https://pixiv.net/artworks/152342429?lang=zh"), "152342429")

    def test_mirror_uses_illust_path(self) -> None:
        # b08b：kurocore 把 pixiv 作品按 /illust/<id> 原样重发
        self.assertEqual(pixiv_url_hint("https://kurocore.com/illust/145241123"), "145241123")
        self.assertEqual(pixiv_url_hint("https://www.pixiv.re/illust/145241123"), "145241123")

    def test_old_query_form(self) -> None:
        self.assertEqual(
            pixiv_url_hint("https://www.pixiv.net/member_illust.php?mode=medium&illust_id=145241123"),
            "145241123",
        )

    def test_other_hosts_are_not_pixiv_ids(self) -> None:
        # 别的站自家 /illust/123 是站内编号，拿来当 pixiv 作品号会撞上不相干的作品
        self.assertEqual(pixiv_url_hint("https://example.com/illust/145241123"), "")
        self.assertEqual(pixiv_url_hint("https://x.com/illust/145241123"), "")
        self.assertEqual(pixiv_url_hint("https://pixiv.net.evil.example/illust/145241123"), "")
        self.assertEqual(pixiv_url_hint(""), "")

    def test_needs_a_long_enough_number(self) -> None:
        self.assertEqual(pixiv_url_hint("https://kurocore.com/illust/123"), "")


class SocialPlatformTest(unittest.TestCase):
    """社交平台候选要能认出来，普通站点不能被误判。"""

    def test_detects_main_social_sites(self) -> None:
        for url in (
            "https://x.com/NERUchi890/status/2111815792396493110",
            "https://twitter.com/a/status/1",
            "https://weibo.com/1234/abcd",
            "https://m.weibo.cn/detail/456",
            "https://www.xiaohongshu.com/explore/abc",
            "https://www.instagram.com/p/abc/",
            "https://www.bilibili.com/video/BV1xx",
            "https://b23.tv/abc",
            "https://www.pixiv.net/artworks/12345",
            "https://t.me/somechannel/12",
            "https://www.pinterest.com/pin/1/",
        ):
            with self.subTest(url=url):
                self.assertTrue(is_social_platform(url))

    def test_falls_back_to_source(self) -> None:
        self.assertTrue(is_social_platform("", "x.com"))
        self.assertTrue(is_social_platform("https://example.org/a", "weibo.com"))

    def test_plain_sites_are_not_social(self) -> None:
        for url in (
            "https://netflix.com/title/1",
            "https://skebetter.com/author/1",
            "https://dto.to/title/157409",
            "https://www.google.com/search?q=1",
            "",
        ):
            with self.subTest(url=url):
                self.assertFalse(is_social_platform(url))


if __name__ == "__main__":
    unittest.main()

class AvatarImageTest(unittest.TestCase):
    """Lens 会把站点账号头像当结果图返回，这种命中不算原帖。"""

    def test_avatar_path_is_detected(self) -> None:
        self.assertTrue(is_avatar_image("https://pxlorbit.example.com/avatar/ab/12/cd.png"))

    def test_uploaded_avatar_path_is_detected(self) -> None:
        self.assertTrue(is_avatar_image("https://cdn.example.com/uploads/avatars/u123.jpg"))

    def test_logo_and_favicon_are_detected(self) -> None:
        self.assertTrue(is_avatar_image("https://site.example.com/static/logo-256.png"))
        self.assertTrue(is_avatar_image("https://site.example.com/favicon.ico"))

    def test_x_profile_image_is_detected(self) -> None:
        """X 的头像地址不带 avatar 字样，s-20261106-1642 就是栽在这里。"""
        self.assertTrue(
            is_avatar_image(
                "https://pbs.twimg.com/profile_images/2062750521325391872/Gk7_NOC2_400x400.jpg"
            )
        )

    def test_normal_image_url_is_not_avatar(self) -> None:
        self.assertFalse(is_avatar_image("https://cdn.example.com/photos/2026/miku-01.jpg"))
        self.assertFalse(is_avatar_image("https://hentaiera.com/gallery/1741778/cover.jpg"))

    def test_empty_and_pathless_url_are_not_avatar(self) -> None:
        self.assertFalse(is_avatar_image(""))
        self.assertFalse(is_avatar_image("https://example.com"))


class CrawlerPlaceholderTest(unittest.TestCase):
    """Instagram / Facebook 的爬虫占位图：取回来是登录页 HTML，不是图。"""

    def test_detects_lookaside_hosts(self) -> None:
        self.assertTrue(
            extract.is_crawler_placeholder(
                "https://lookaside.instagram.com/seo/google_widget/crawler/?media_id=4008272337751746138"
            )
        )
        self.assertTrue(
            extract.is_crawler_placeholder(
                "https://lookaside.fbsbx.com/lookaside/crawler/media/?media_id=1060386696364398"
            )
        )

    def test_normal_cdn_is_not_placeholder(self) -> None:
        self.assertFalse(extract.is_crawler_placeholder("https://pbs.twimg.com/media/HWMtZrJbcAA82KO.jpg"))
        self.assertFalse(extract.is_crawler_placeholder(""))

    def test_rescue_instagram(self) -> None:
        """短码能拼出免登录直链；实测 5/5 返回 JPEG。"""
        self.assertEqual(
            extract.rescue_image_url(
                "https://www.instagram.com/reel/C2xmUF8LrMd/",
                "https://lookaside.instagram.com/seo/google_widget/crawler/?media_id=1",
            ),
            "https://www.instagram.com/p/C2xmUF8LrMd/media/?size=l",
        )

    def test_rescue_gives_up_on_facebook(self) -> None:
        self.assertEqual(
            extract.rescue_image_url(
                "https://www.facebook.com/61558497137816/videos/sunna-cosplay",
                "https://lookaside.fbsbx.com/lookaside/crawler/media/?media_id=1",
            ),
            "",
        )

    def test_rescue_ignores_real_images(self) -> None:
        self.assertEqual(
            extract.rescue_image_url(
                "https://www.instagram.com/p/DX18cbMCLqr/",
                "https://scontent.cdninstagram.com/v/t51/abc.jpg",
            ),
            "",
        )


class XPageHandleTest(unittest.TestCase):
    """从 X 页面链接里取账号名，回复页反查要用它去翻这个号的回复。"""

    def test_reply_page(self) -> None:
        self.assertEqual(
            extract.x_page_handle("https://x.com/wn40536699/with_replies"), "wn40536699"
        )

    def test_post_url(self) -> None:
        self.assertEqual(
            extract.x_page_handle("https://twitter.com/hinatahimarii/status/2118658490315276514?s=20"),
            "hinatahimarii",
        )

    def test_function_paths_and_other_hosts(self) -> None:
        self.assertEqual(extract.x_page_handle("https://x.com/i/status/2118658490315276514"), "")
        self.assertEqual(extract.x_page_handle("https://x.com/search?q=abc"), "")
        self.assertEqual(extract.x_page_handle("https://sotwe.com/someone"), "")
        self.assertEqual(extract.x_page_handle(""), "")


class SplitRepostTitleTest(unittest.TestCase):
    """图集站标题切成「名字 + 套图」，别把整条脏标题摆给用户看。"""

    def test_chinese_title_with_work_name(self) -> None:
        """5832 那单：分类标签被吃掉、竖线两边没空格。"""
        self.assertEqual(
            extract.split_repost_title("Cosplay] 小仓千代w 明日方舟W泳装| Xasiat"),
            ("小仓千代w", "明日方舟W泳装"),
        )

    def test_english_set_title_still_splits(self) -> None:
        self.assertEqual(
            extract.split_repost_title("Xidaidai – Aemeath 18+ Cosplay (Wuthering Waves), 18 Photos"),
            ("Xidaidai", "Aemeath 18+ Cosplay (Wuthering Waves), 18 张"),
        )

    def test_character_name_only_is_left_alone(self) -> None:
        """「Nahida – Genshin Impact」前面的 Nahida 是角色，不是模特。"""
        self.assertEqual(
            extract.split_repost_title("Nahida – Genshin Impact"),
            ("Nahida – Genshin Impact", ""),
        )


class CleanUrlTest(unittest.TestCase):
    """X 的看图页尾巴要去掉：5aac 的结论原来长成 ``…/status/<id>/photo/2``。"""

    def test_photo_tail_is_stripped(self) -> None:
        self.assertEqual(
            extract.clean_url("https://x.com/ApriletteB99660/status/2124807087880589769/photo/2"),
            "https://x.com/ApriletteB99660/status/2124807087880589769",
        )

    def test_query_tail_is_stripped(self) -> None:
        self.assertEqual(
            extract.clean_url("https://x.com/ios17040102026/status/2105708541210407296?lang=da"),
            "https://x.com/ios17040102026/status/2105708541210407296",
        )

    def test_other_sites_keep_their_query(self) -> None:
        url = "https://www.pixiv.net/member_illust.php?mode=medium&illust_id=29155096"
        self.assertEqual(extract.clean_url(url), url)
