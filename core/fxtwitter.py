"""FixTweet（fxtwitter）只读 API：已知推文就拉元数据与配图直链。

为什么要有这一层：Grok 偶尔会给一条对不上的链接，甚至编一条不存在的帖子。
光看到 ``x.com/xxx/status/...`` 就当结论，会把用户带到别人的帖子上。拿到推文
ID 之后调这里，把帖子里的图取回来跟用户发的图做 dHash，对得上才算真找到。

这个 API 不需要登录态，也不用 Cookie；同样的能力还有 vxtwitter，字段接近。
全部是纯函数，网络请求放在 plugin.py。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlparse

API_BASE = "https://api.fxtwitter.com"

_STATUS_PATH = re.compile(r"status/(\d{10,25})")
_BARE_ID = re.compile(r"^\d{10,25}$")
_HANDLE = re.compile(r"^[A-Za-z0-9_]{1,20}$")


@dataclass
class Tweet:
    """一条推文里我们关心的东西。"""

    ok: bool = False
    error: str = ""
    tweet_id: str = ""
    url: str = ""
    handle: str = ""
    name: str = ""
    text: str = ""
    media: list[str] = field(default_factory=list)
    protected: bool = False
    created_at: str = ""
    # 引用帖（quote）指向的那条原帖。引用帖自己没有配图时，图上一定来自原帖，
    # 结论要换成原帖作者——之前 YuMIkAnime 引用 @qyuuuz 的图吐槽，被当成了作者。
    quote_url: str = ""
    quote_id: str = ""
    quote_handle: str = ""
    quote_name: str = ""
    quote_text: str = ""
    # 这条是被转发出来的：``reposted_by`` 是转发者的号，``url``/``handle`` 已经
    # 是原帖和原作者。候选链接常常是这种 RT 地址（``x.com/<转发者>/status/<id>``），
    # 照抄就把结论挂到转发的人头上——实测 0.7.56 那单把 @sssmnms 的图判给了
    # 转发者 @redwine278。
    reposted_by: str = ""
    # 这条是回复帖时，被回复那条的账号与帖子 ID。回复帖自己没配图时，图只能来自
    # 被回复的那条——7d2a 那单把「叶✌」一句回复（distance 0，图是别人的）当成了
    # 作者，真正发这张图的人在旁边排 distance 1。
    reply_to_handle: str = ""
    reply_to_id: str = ""


def parse_tweet_id(text: str) -> str:
    """从链接、带评论的分享文案或裸数字里取出推文 ID；取不到返回空串。"""
    raw = (text or "").strip()
    if not raw:
        return ""
    found = _STATUS_PATH.search(raw)
    if found:
        return found.group(1)
    # 用户可能直接贴一串 ID，也可能写成「xid 2105…」之后的参数。
    for token in raw.split():
        if _BARE_ID.match(token):
            return token
    return ""


def parse_created_at(text: str) -> datetime | None:
    """fxtwitter 的 ``created_at`` 转成 UTC datetime。

    实测格式是 ``Fri Oct 16 12:58:55 +0000 2026``（RFC 2822）。解不出来返回
    None，调用方按「没拿到时间」处理，不影响判定。
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def build_api_url(tweet_id: str, handle: str = "") -> str:
    """拼 API 地址。带用户名更贴近官方路径；没有就用 /i/status/<id>。"""
    ident = (tweet_id or "").strip()
    user = (handle or "").strip().lstrip("@")
    if user and _HANDLE.match(user):
        return f"{API_BASE}/{user}/status/{ident}"
    return f"{API_BASE}/i/status/{ident}"


def parse_tweet(payload: dict | None, *, tweet_id: str = "") -> Tweet:
    """把 API 返回的 JSON 变成 Tweet。code 不是 200 或没有 tweet 就算失败。"""
    if not isinstance(payload, dict):
        return Tweet(error="返回不是 JSON 对象", tweet_id=tweet_id)
    code = payload.get("code")
    if code not in (None, 200):
        message = str(payload.get("message") or "").strip()
        text = f"{message}（code {code}）" if message else f"code={code}"
        return Tweet(error=text, tweet_id=tweet_id)
    data = payload.get("tweet")
    if not isinstance(data, dict):
        return Tweet(error="返回里没有 tweet", tweet_id=tweet_id)

    author = data.get("author") or {}
    handle = str(author.get("screen_name") or "").strip()
    name = str(author.get("name") or "").strip()
    media = data.get("media") or {}
    urls: list[str] = []
    for photo in media.get("photos") or []:
        url = str((photo or {}).get("url") or "").strip()
        if url and url not in urls:
            urls.append(url)
    # 视频只留海报图：海报能和原图比指纹，视频本身比不了。
    for video in media.get("videos") or []:
        url = str((video or {}).get("thumbnail_url") or "").strip()
        if url and url not in urls:
            urls.append(url)

    quote = data.get("quote") if isinstance(data.get("quote"), dict) else {}
    quote_author = quote.get("author") if isinstance(quote.get("author"), dict) else {}
    reposter = data.get("reposted_by") if isinstance(data.get("reposted_by"), dict) else {}
    # ``replying_to`` 实测是账号名字符串（"lantern_shark_"），也见过对象形式，
    # 两种都收；``replying_to_status`` 是被回复那条的 ID。
    reply_to = data.get("replying_to")
    if isinstance(reply_to, dict):
        reply_handle = str(reply_to.get("screen_name") or "").strip()
    else:
        reply_handle = str(reply_to or "").strip()
    reply_id = str(data.get("replying_to_status") or "").strip()

    return Tweet(
        ok=True,
        tweet_id=str(data.get("id") or tweet_id),
        url=str(data.get("url") or ""),
        handle=handle,
        name=name,
        text=str(data.get("text") or ""),
        media=urls,
        protected=bool(author.get("protected")),
        created_at=str(data.get("created_at") or ""),
        quote_url=str(quote.get("url") or ""),
        quote_id=str(quote.get("id") or ""),
        quote_handle=str(quote_author.get("screen_name") or "").strip(),
        quote_name=str(quote_author.get("name") or "").strip(),
        quote_text=str(quote.get("text") or ""),
        reposted_by=str(reposter.get("screen_name") or "").strip(),
        reply_to_handle=reply_handle,
        reply_to_id=reply_id,
    )


def judge(distances: list[int], threshold: int) -> str:
    """按指纹距离判定这条帖子是不是原图：hit / miss / unknown。

    一张图都没下到或者都解不出指纹时返回 unknown——那种情况不能当成「不是」，
    否则图床 403 一次就会把真结果打成假的。
    """
    usable = [d for d in distances if isinstance(d, int) and d >= 0]
    if not usable:
        return "unknown"
    return "hit" if min(usable) <= max(0, threshold) else "miss"


@dataclass
class MediaPost:
    """账号「自己的」一条带图帖子（``/2/profile/<id>/media`` 里的一项）。"""

    tweet_id: str = ""
    url: str = ""
    text: str = ""
    created_at: str = ""
    media: list[str] = field(default_factory=list)


def build_media_url(handle: str, count: int = 0) -> str:
    """账号最近的带图帖子列表。只包含它自己发的，不含转发。

    默认一页只有十几条，``count`` 能一次多要几条：2026-11 实测同一个号，不带
    ``count`` 回 14 条／15 张图，``count=50`` 回 39 条／42 张图。翻一位经常发图
    的 coser，十多条只盖得住最近几天，套图帖一过期就永远翻不到。
    """
    user = (handle or "").strip().lstrip("@")
    if not user or not _HANDLE.match(user):
        return ""
    base = f"{API_BASE}/2/profile/{user}/media"
    if count and count > 0:
        return f"{base}?count={min(int(count), 100)}"
    return base


def thumb_url(url: str, size: str = "small") -> str:
    """把 pbs.twimg.com 的原图地址换成缩略图（``?name=small``）。

    翻帖只用来比指纹，不需要原图：2026-11 实测同一批 12 张，原图 6 路并发
    10.3 秒，缩略图 4.2 秒，而两者 dHash 距离是 0～1（阈值 8），判定不受影响。
    省下来的时间全换成「多翻几十条帖」，一单里差的就是这个覆盖率。
    """
    text = (url or "").strip()
    if not text:
        return ""
    host = (urlparse(text).hostname or "").lower()
    if not (host == "pbs.twimg.com" or host.endswith(".pbs.twimg.com")):
        return text
    if "?name=" in text:
        return re.sub(r"\?name=[A-Za-z0-9_]+", f"?name={size}", text, count=1)
    joiner = "&" if "?" in text else "?"
    return f"{text}{joiner}name={size}"


# 账号核实结果。以前用 cdn.syndication.twimg.com 的 followbutton 接口，2026-11
# 实测对任何号都返回空（连肯定存在的号也是空），等于确认不了；换成 fxtwitter
# 的 profile，它能把「不存在」和「被封」分开。
PROFILE_OK = "ok"
PROFILE_MISSING = "missing"
PROFILE_SUSPENDED = "suspended"
PROFILE_UNKNOWN = "unknown"


def build_profile_url(handle: str) -> str:
    """账号本体。用来确认这个号到底存不存在。"""
    user = (handle or "").strip().lstrip("@")
    if not user or not _HANDLE.match(user):
        return ""
    return f"{API_BASE}/2/profile/{user}"


def build_stats_url(handle: str) -> str:
    """老版 ``/<号>`` 端点：能一次带回粉丝数、是否私人号、注册时间。

    ``/2/profile`` 只给 id/昵称/状态，判断「这个号像不像图上那个人」需要画像，
    所以只在水印号需要多核一道时才补这一次请求。
    """
    user = (handle or "").strip().lstrip("@")
    if not user or not _HANDLE.match(user):
        return ""
    return f"{API_BASE}/{user}"


@dataclass
class Stats:
    """账号画像：只取判断「像不像这个人」用得上的几项。"""

    ok: bool = False
    handle: str = ""
    name: str = ""
    followers: int = -1
    protected: bool = False
    joined: str = ""
    description: str = ""


def parse_stats(payload: dict | None) -> Stats:
    """解析老版端点返回的 ``user``。拿不到就返回 ``ok=False``，调用方不据此下判断。"""
    if not isinstance(payload, dict):
        return Stats()
    user = payload.get("user")
    if not isinstance(user, dict):
        return Stats()
    handle = str(user.get("screen_name") or "")
    if not handle:
        return Stats()
    followers = user.get("followers")
    return Stats(
        ok=True,
        handle=handle,
        name=str(user.get("name") or ""),
        followers=int(followers) if isinstance(followers, (int, float)) else -1,
        protected=bool(user.get("protected")),
        joined=str(user.get("joined") or ""),
        description=str(user.get("description") or ""),
    )


def parse_profile(payload: dict | None) -> str:
    """把 ``/2/profile/<号>`` 的返回归成四种状态。

    - ``ok``：200 且带 ``user``；
    - ``suspended``：404 且理由里写 suspended（人被 X 停了，号曾存在）；
    - ``missing``：404 其它情况（改名或从来没有过）；
    - ``unknown``：没拿到 JSON、结构不认识。

    「被封」单独一档：它说明这个人真实存在，只是内容看不了了；当成「查不到」
    会把一条有效线索丢掉，当成「正常」又会让用户点进封号页。
    """
    return parse_profile_info(payload).state


@dataclass
class Profile:
    """账号核实结果。``user_id`` 是数字 ID，改名、封号都不会变。

    ``confirmed`` 只对 suspended 有意义：接口说被封之后，再抓一次网页主页，
    真的看到 ``Account suspended`` 才算数——单凭 fxtwitter 一句话会误伤受限账号。
    """

    state: str = PROFILE_UNKNOWN
    user_id: str = ""
    handle: str = ""
    name: str = ""
    description: str = ""
    confirmed: bool = False


def parse_profile_info(payload: dict | None) -> Profile:
    """解析账号信息，把数字 ID 一起带出来。

    账号被封之后 handle 可能被释放、被改名，唯一还能对上人的就是这串数字 ID
    （``https://x.com/i/user/<id>``）。实测 @Babybaobaoya 被封时返回里仍带
    ``id``，所以被封的线索也要把 ID 写进结论，别只说一句「查不到」。
    """
    if not isinstance(payload, dict):
        return Profile()
    user = payload.get("user")
    if isinstance(user, dict) and user.get("screen_name"):
        return Profile(
            state=PROFILE_OK,
            user_id=str(user.get("id") or ""),
            handle=str(user.get("screen_name") or ""),
            name=str(user.get("name") or ""),
            # 简介要留着：判断这个号是自己拍还是集图/约拍号，靠的就是名字加简介
            # 这两句（769a 的「私信约拍，最近坐标」）。
            description=str(user.get("description") or ""),
        )
    user_id = str(payload.get("id") or "")
    code = payload.get("code")
    reason = str(payload.get("reason") or "").lower()
    message = str(payload.get("message") or "").lower()
    if "suspend" in reason or "suspend" in message:
        # 注意：fxtwitter 拿不到数据时也会回这句，不能当成「真的被封」。实测
        # @Babybaobaoya 返回 suspended，但网页主页能正常打开（0 关注 0 关注者，
        # 简介是引流话术）。这类号多半是被 X 限制，不是封号，所以状态只代表
        # 「第三方读不到」，文案不能替用户下结论。
        return Profile(state=PROFILE_SUSPENDED, user_id=user_id)
    if code == 404:
        return Profile(state=PROFILE_MISSING, user_id=user_id)
    return Profile(state=PROFILE_UNKNOWN, user_id=user_id)


def parse_media_list(payload: dict | None) -> list[MediaPost]:
    """把 ``/media`` 的返回拆成一串帖子。

    这个接口是判断「图是不是她自己发的」唯一不花钱的办法：转发页里的图不会
    出现在列表里，只有亲手发过的才会。所以列表为空就是「她自己没发过」，不能
    当成「查不到」——但调用方要自己记住窗口只有最近十几条。
    """
    if not isinstance(payload, dict):
        return []
    raw = payload.get("results")
    if not isinstance(raw, list):
        return []
    posts: list[MediaPost] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        urls: list[str] = []
        media = item.get("media")
        if isinstance(media, dict):
            for entry in media.get("all") or []:
                if not isinstance(entry, dict):
                    continue
                if str(entry.get("type") or "") not in ("photo", "video", "gif"):
                    continue
                link = str(entry.get("url") or "").strip()
                if link.startswith("http"):
                    urls.append(link)
        if not urls:
            continue
        tweet_id = str(item.get("id") or "")
        posts.append(
            MediaPost(
                tweet_id=tweet_id,
                url=str(item.get("url") or "") or (f"https://x.com/i/status/{tweet_id}" if tweet_id else ""),
                text=str(item.get("text") or ""),
                created_at=str(item.get("created_at") or ""),
                media=urls,
            )
        )
    return posts


# ---------------------------------------------------------------------------
# 搜索接口：按账号翻「她回复了谁」
# ---------------------------------------------------------------------------

MEDIA_HOST = "pbs.twimg.com"
_MEDIA_PATH = re.compile(r"/media/([A-Za-z0-9_-]{5,})")


@dataclass
class SearchHit:
    """一条搜索结果（``/2/search`` 里的一项）。"""

    tweet_id: str = ""
    url: str = ""
    text: str = ""
    created_at: str = ""
    media: list[str] = field(default_factory=list)
    # 这条本身是回复时，被回复那条帖子的 ID；不是回复就是空串。
    parent_id: str = ""
    # 作者。搜「转发」时搜索结果直接是被转的那条原帖，作者就是原作者，
    # 不是转发的人——这正是要拿去当结论的那个名字。
    author_handle: str = ""
    author_name: str = ""


def media_key(url: str = "") -> str:
    """从 ``pbs.twimg.com/media/<key>`` 里取出图片的媒体键。

    同一个文件在 X 上只对应一个键，键相同就等于同一张图：拿它去比父帖里有没有
    这张，比再下一次图算指纹更直接，也不用担心缩图压坏指纹。
    """
    raw = (url or "").strip()
    if MEDIA_HOST not in raw:
        return ""
    found = _MEDIA_PATH.search(raw)
    return found.group(1) if found else ""


def build_search_url(query: str, cursor: str = "") -> str:
    """X 搜索（走 fxtwitter 中转）。query 用 X 自己的语法，如 ``from:<号> filter:replies``。"""
    text = (query or "").strip()
    if not text:
        return ""
    params: dict[str, str] = {"q": text}
    if cursor:
        params["cursor"] = cursor
    return f"{API_BASE}/2/search?{urlencode(params)}"


def build_replies_query(handle: str) -> str:
    """某账号的回复列表查询式；号名不合法时返回空串。

    X 的回复页（``/<号>/with_replies``）免登录读不到，但搜索接口能按账号过滤，
    每条回复还带 ``replying_to.status``——顺着它就能回到「她到底回复了谁的帖子」。
    """
    user = (handle or "").strip().lstrip("@")
    if not user or not _HANDLE.match(user):
        return ""
    return f"from:{user} filter:replies"


def build_reposts_query(handle: str) -> str:
    """某账号转发的查询式；号名不合法时返回空串。

    ``/2/profile/<号>/reposts`` 是 404（转发列表没有公开接口），但 X 搜索认得
    ``filter:retweets``，返回的是**被转的那条原帖**（带 ``reposted_by``），
    作者字段就是原作者——正好能拿来核对转发页上的图是谁发的。
    """
    user = (handle or "").strip().lstrip("@")
    if not user or not _HANDLE.match(user):
        return ""
    return f"from:{user} filter:retweets"


def parse_search(payload: dict | None) -> tuple[list[SearchHit], str]:
    """把搜索返回拆成（结果列表，下一页游标）。

    游标缺失或结果为空都说明翻到头了，调用方按「没更多」处理。
    """
    if not isinstance(payload, dict):
        return [], ""
    raw = payload.get("results")
    hits: list[SearchHit] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        if str(item.get("type") or "status") != "status":
            continue
        tweet_id = str(item.get("id") or "").strip()
        link = str(item.get("url") or "").strip()
        if not tweet_id and not link:
            # 空壳条目（只有 type 或什么都没有）不参与，免得下游拿着空 id 去查。
            continue
        urls: list[str] = []
        media = item.get("media")
        if isinstance(media, dict):
            for entry in media.get("all") or []:
                if not isinstance(entry, dict):
                    continue
                # 名字不能叫 link：上面那条帖子地址用的是它，复用会把 url 写成图片直链。
                media_url = str(entry.get("url") or "").strip()
                if media_url.startswith("http") and media_url not in urls:
                    urls.append(media_url)
        replying = item.get("replying_to")
        parent_id = ""
        if isinstance(replying, dict):
            parent_id = str(replying.get("status") or "").strip()
        author = item.get("author") if isinstance(item.get("author"), dict) else {}
        hits.append(
            SearchHit(
                tweet_id=tweet_id,
                url=link or (f"https://x.com/i/status/{tweet_id}" if tweet_id else ""),
                text=str(item.get("text") or ""),
                created_at=str(item.get("created_at") or ""),
                media=urls,
                parent_id=parent_id,
                author_handle=str(author.get("screen_name") or "").strip(),
                author_name=str(author.get("name") or "").strip(),
            )
        )
    cursor = payload.get("cursor")
    bottom = ""
    if isinstance(cursor, dict):
        bottom = str(cursor.get("bottom") or "").strip()
    return hits, bottom
