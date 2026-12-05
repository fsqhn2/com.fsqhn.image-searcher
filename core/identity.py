"""把落点在微博这类「认不到图」的站上的同一个人，换到她的 X 号去核。

三段都很窄，各自只做一件事：

1. 微博数字 UID → 昵称：``weibo.com/ajax/profile/info`` 免登录可读，但要先拿一次
   访客 cookie（``passport.weibo.com/visitor`` 那套）。候选里的微博链接只有 UID，
   没有昵称，而 UID 本身搜不出人。
2. 微博昵称 → 主页/粉丝数：``s.weibo.com/user`` 的用户搜索页是服务端渲染的，带上
   同一个访客 cookie 就能读出 UID、昵称、粉丝数。这一步是为了把「图上水印写着
   微博@某某」这种线索落地，免得读到微博号就丢掉。
3. 昵称 → X 号：复用 Lens 那套 SerpAPI key 跑一次 Google 网页检索，从结果标题和
   链接里挑 ``x.com/<handle>``。实测搜「纸悦Etsu_ko twitter」时 9 条结果全是同一个
   号，噪声很小；但同名同姓的人也存在，所以这里只出候选，能不能当结论砍在上层的
   指纹比对上——只有那个号自己的帖子里真有这张图才算数。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

import requests

from .httpclient import make_session
from . import handles

# 检索结果里常被当成 handle 抓到的路径词，不是账号。
NOISE_HANDLES = frozenset(
    {
        "i", "intent", "share", "home", "search", "hashtag", "explore",
        "settings", "notifications", "messages", "tos", "privacy", "login",
        "signup", "about", "download", "account", "compose", "signin",
        "help", "en", "zh", "ja", "status", "statuses", "followers", "following",
    }
)

_HANDLE_RE = re.compile(r"(?:x|twitter)\.com/([A-Za-z0-9_]{2,20})", re.I)
_CLEAN_RE = re.compile(r"[\s_\-·.]+")

# Serper（google.serper.dev）跟 SerpAPI 是两家：前者 key 是 40 位十六进制、按次扣
# 预付额度（不按月重置），后者是 64 位、按月算。插件两处网页检索原来只认 SerpAPI，
# 用户买的是 Serper 时会被当成无效 key。
SERPER_SEARCH = "https://google.serper.dev/search"
SERPER_LENS = "https://google.serper.dev/lens"
SERPER_ACCOUNT = "https://google.serper.dev/account"


def is_serper_key(api_key: str) -> bool:
    """40 位十六进制 = Serper；64 位 = SerpAPI。"""
    key = str(api_key or "").strip()
    if len(key) != 40:
        return False
    return all(char in "0123456789abcdefABCDEF" for char in key)


def name_query(name: str, suffix: str, api_key: str) -> str:
    """按名字检索的查询串。

    Serper 免费档会拒掉「引号 + 其它词」和 ``site:`` 这类写法（实测
    ``"kuru_xox" cosplay`` 直接 HTTP 400 ``Query pattern not allowed``），所以给它
    的查询串一律用裸词；SerpAPI 那边保留引号，能压掉不少同名噪声。
    """
    name = (name or "").strip()
    suffix = (suffix or "").strip()
    if is_serper_key(api_key):
        return f"{name} {suffix}".strip()
    return f'"{name}" {suffix}'.strip()


def web_search(
    query: str,
    api_key: str,
    proxy: str = "",
    num: int = 10,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """跑一次网页检索，把两家的返回统一成 ``{"organic_results": [...]}``。

    上层（``handles_from_search`` / ``profiles_from_search``）只认这一个形状，
    所以接谁都不用改解析。
    """
    query = (query or "").strip()
    if not query or not api_key:
        return {}
    session = make_session(proxy)
    try:
        if is_serper_key(api_key):
            response = session.post(
                SERPER_SEARCH,
                headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
                json={"q": query, "num": max(10, int(num))},
                timeout=timeout,
            )
            if response.status_code != 200:
                detail = (response.text or "").strip()[:80]
                raise IdentityError(f"网页检索 HTTP {response.status_code}：{detail}")
            payload = response.json()
            organic = payload.get("organic") if isinstance(payload, dict) else None
            rows = [item for item in (organic or []) if isinstance(item, dict)]
            return {"organic_results": rows}
        response = session.get(
            "https://serpapi.com/search.json",
            params={"engine": "google", "q": query, "num": str(num), "api_key": api_key},
            timeout=timeout,
        )
        if response.status_code != 200:
            raise IdentityError(f"网页检索 HTTP {response.status_code}")
        payload = response.json()
        if isinstance(payload, dict) and payload.get("error"):
            raise IdentityError(str(payload["error"])[:80])
        return payload if isinstance(payload, dict) else {}
    except ValueError as error:
        raise IdentityError("网页检索回的不是 JSON") from error
    finally:
        session.close()



class IdentityError(RuntimeError):
    """拿不到就说拿不到，不要静默当成「没有这个人」。"""


def _clean(text: str) -> str:
    # 先 NFKC 再删分隔符：X／微博的昵称常写成数学粗斜体（「𝑴𝒊𝒐 𝑲𝒖𝒖𝒌𝒐」）或全角，
    # 不折回普通字母的话，「Mio Kuuko」跟本人永远比不中（411f 的 @Kuukow002）。
    return _CLEAN_RE.sub("", unicodedata.normalize("NFKC", text or "").lower())


def name_matches(left: str, right: str) -> bool:
    """两个昵称是不是同一个人。

    比的是去掉空格、下划线、连字符之后的小写串，任一方包含另一方即算——微博叫
    「纸悦Etsu_ko」、X 上写「纸悦Etsu_ko」，也可能一边多挂个后缀。纯数字和长度
    不到 3 的串不比，避免「81」「ko」这种碎片撞上任何人。
    """
    left_clean = _clean(left)
    right_clean = _clean(right)
    if len(left_clean) < 3 or len(right_clean) < 3:
        return False
    if left_clean.isdigit() or right_clean.isdigit():
        return False
    return left_clean in right_clean or right_clean in left_clean


def parse_weibo_profile(payload: Any) -> dict[str, Any] | None:
    """从 ``ajax/profile/info`` 的返回里取出昵称、粉丝数、认证与简介。

    接口查不到人时 ``data.user`` 是空的（实测连 ``data`` 都没有），这时返回 None，
    让上层写「查不到这个号」，不要编一个昵称出来。
    """
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    user = (data or {}).get("user") if isinstance(data, dict) else None
    if not isinstance(user, dict):
        return None
    name = str(user.get("screen_name") or "").strip()
    uid = str(user.get("idstr") or user.get("id") or "").strip()
    if not name or not uid:
        return None
    return {
        "name": name,
        "uid": uid,
        "url": f"https://weibo.com/u/{uid}",
        "followers": int(user.get("followers_count") or 0),
        "verified": str(user.get("verified_reason") or "").strip(),
        "description": str(user.get("description") or "").strip(),
    }


def handles_from_search(payload: Any, limit: int = 3, prefer: str = "") -> list[str]:
    """从 SerpAPI 网页检索结果里挑 X 账号，按出现次数排序。

    只认标题、链接、摘要里出现的 ``x.com/<handle>``：Google 索引的 X 帖子标题
    本身就带账号名（「某人 on X」），同一页里重复出现就是在说同一个号。

    ``prefer`` 是「这个名字」：handle 里含它的排在最前面。实测 s-20261112-1511-7496
    搜 KURU，回来的是显示名正好叫 KURU 的三个无关号（helicopterfood 11.8 万粉、
    kuruupdates、kuru8k），真号 ``kuru_xox`` 的显示名是「クル / KURU」，按出现
    次数排根本进不了前三个。名字对得上号 handle 的，才更像本人。
    """
    if not isinstance(payload, dict):
        return []
    core = re.sub(r"[^0-9a-z]+", "", (prefer or "").lower())
    blocks: list[str] = []
    for item in payload.get("organic_results") or []:
        if not isinstance(item, dict):
            continue
        blocks.append(
            " ".join(
                str(item.get(key) or "")
                for key in ("title", "link", "snippet", "displayed_link")
            )
        )
    counts: dict[str, int] = {}
    order: list[str] = []
    for block in blocks:
        for handle in _HANDLE_RE.findall(block):
            if handle.lower() in NOISE_HANDLES:
                continue
            if handle not in counts:
                counts[handle] = 0
                order.append(handle)
            counts[handle] += 1

    def rank(handle: str) -> tuple[int, int]:
        # handle 里带着这个名字的排前面：名字整段开头（kuru_xox、kuru8k）最像本人，
        # 只是含在词里（kuruupdates）次之，完全不含的垫底；同档再按出现次数。
        low = handle.lower()
        if core and len(core) >= 3:
            if re.match(re.escape(core) + r"(?:[_.]|\d|$)", low):
                hit = 2
            elif core in low:
                hit = 1
            else:
                hit = 0
        else:
            hit = 1
        return (-hit, -counts[handle])

    order.sort(key=rank)
    return order[: max(1, limit)]


def _visitor_session(proxy: str, timeout: float) -> requests.Session:
    """拿一次微博访客 cookie（SUB/SUBP）。

    不带这一步，``ajax/profile/info`` 只回 ``{"error":"Forbidden"}``；带上之后
    同一个接口就能读到昵称。cookie 只在这个 session 里用，成功与否都不往外存。
    """
    session = make_session(proxy)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
        ),
        "Referer": "https://passport.weibo.com/visitor/visitor",
    }
    # UA 一定要落成 session 默认头：只在个别请求上传 UA 时，只要有一处忘了就会
    # 收到 HTTP 432（微博的反爬状态码），而且看起来像「接口没数据」。
    session.headers.update({"User-Agent": headers["User-Agent"]})
    response = session.post(
        "https://passport.weibo.com/visitor/genvisitor",
        data={"cb": "gen_callback", "fp": "{}"},
        headers=headers,
        timeout=timeout,
    )
    match = re.search(r'"tid":"([^"]+)"', response.text or "")
    if not match:
        raise IdentityError("微博访客 cookie 没拿到（genvisitor 没有 tid）")
    session.get(
        "https://passport.weibo.com/visitor/visitor",
        params={
            "a": "incarnate",
            "t": match.group(1),
            "w": "2",
            "c": "095",
            "gc": "",
            "cb": "cross_domain",
            "from": "weibo",
        },
        headers={"User-Agent": headers["User-Agent"], "Referer": "https://weibo.com/"},
        timeout=timeout,
    )
    if "SUB" not in session.cookies.keys():
        raise IdentityError("微博访客 cookie 没拿到（没有 SUB）")
    return session


def _weibo_cookie_session(cookie: str, proxy: str, timeout: float) -> requests.Session:
    """把用户配的微博 cookie 串直接塞进 session，不再走访客流程。

    配了登录 cookie 时用它：``s.weibo.com`` 的搜索结果更全、也不吃访客 cookie
    那套偶发的 432。没配时一律回落到 :func:`_visitor_session`，所以不登录也能跑。
    """
    session = make_session(proxy)
    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
            ),
            "Cookie": (cookie or "").strip(),
        }
    )
    return session


def weibo_cookie_header(sub: str = "", subp: str = "", cookie: str = "") -> str:
    """把配置里的 ``sub`` / ``subp`` 拼成 ``Cookie`` 头；老配置的整串优先权最低。

    拆成两项是用户 2026-11-13 的要求：微博那串 ``SUB=...; SUBP=...`` 一百多字符，
    整段粘贴容易带错引号或漏一半，拆开各自一格更好填。这里顺手容忍两种常见粘贴
    方式——带 ``SUB=`` 前缀和不带，带引号和不带。
    """

    def _one(value: str, name: str) -> str:
        text = str(value or "").strip().strip("'\"").strip()
        if not text:
            return ""
        low = text.lower()
        if low.startswith(name.lower() + "="):
            return f"{name}={text.split('=', 1)[1].strip()}"
        return f"{name}={text}"

    parts = [part for part in (_one(sub, "SUB"), _one(subp, "SUBP")) if part]
    if parts:
        return "; ".join(parts)
    return str(cookie or "").strip().strip("'\"").strip()


def _distance(left: str, right: str) -> int:
    """编辑距离，只用来判断两个昵称差几个字符。"""
    if left == right:
        return 0
    if not left:
        return len(right)
    if not right:
        return len(left)
    previous = list(range(len(right) + 1))
    for i, left_char in enumerate(left, start=1):
        current = [i]
        for j, right_char in enumerate(right, start=1):
            current.append(
                min(
                    previous[j] + 1,
                    current[j - 1] + 1,
                    previous[j - 1] + (left_char != right_char),
                )
            )
        previous = current
    return previous[-1]


def weibo_name_matches(query: str, name: str) -> bool:
    """微博搜出来的这个昵称，是不是真的对得上搜的那个名字。

    比 :func:`name_matches` 严：那个只要互相包含就算同一个人（换平台时昵称常带
    后缀），拿来过滤搜索结果会放过一堆无关号。实测搜 ``didasne``（图上水印读成
    这样）会召回 ``adidasneo``——阿迪达斯官方号，109.6 万粉；按粉丝数排序它排第一，
    于是结果里冒出「📱 微博：adidasneo（粉丝 10.9 万）」。

    所以这里要求：完全相同、或者一方以另一方开头／结尾（``萌生w`` → ``萌生www``），
    或者长度接近且编辑距离在 1~2 以内。纯粹「包含」不算。
    """
    left = _clean(query)
    right = _clean(name)
    if len(left) < 3 or len(right) < 3:
        return False
    if left == right:
        return True
    # 前后缀只在「多出来的部分很短」时才算：`萌生w` → `萌生www` 是多挂两个字母，
    # 而 `kuru` → `kuruupdates001` 只是碰巧同前缀，后者不能放行。
    if abs(len(left) - len(right)) <= 3 and (
        right.startswith(left) or left.startswith(right) or right.endswith(left)
    ):
        return True
    if abs(len(left) - len(right)) > 2:
        return False
    return _distance(left, right) <= (1 if min(len(left), len(right)) < 8 else 2)


def weibo_session(proxy: str = "", timeout: float = 15.0, cookie: str = "") -> requests.Session:
    """拿一个能用的微博 session：配了 cookie 就用 cookie，没配就取访客 cookie。"""
    if (cookie or "").strip():
        return _weibo_cookie_session(cookie, proxy, timeout)
    return _visitor_session(proxy, timeout)


# 微博搜索结果里的粉丝数写法有三种：「194」「1,234」「1.2万」。
_FANS = re.compile(r"([\d,]+(?:\.\d+)?)\s*([万wW]?)")


def weibo_fans(text: str) -> int:
    """「1.2万」→ 12000。读不出来返回 0，不猜。"""
    match = _FANS.search((text or "").replace(" ", ""))
    if not match:
        return 0
    try:
        value = float(match.group(1).replace(",", ""))
    except ValueError:
        return 0
    if match.group(2):
        value *= 10000
    return int(value)


_WEIBO_CARD = re.compile(r'<div class="card card-user-b(.*?)(?=<div class="card card-user-b|\Z)', re.S)
_WEIBO_CARD_UID = re.compile(r"weibo\.com/u/(\d+)")
_WEIBO_CARD_NAME = re.compile(r'class="name"[^>]*>(.*?)</a>', re.S)
_WEIBO_CARD_FANS = re.compile(r"粉丝：\s*([\d,\.]+\s*[万wW]?)")


def parse_weibo_search(html: str) -> list[dict[str, Any]]:
    """``s.weibo.com/user`` 的搜索页 → 用户列表。

    页面是服务端渲染的，用户卡片带 ``card-user-b`` 这个 class，卡里有 UID、昵称、
    粉丝数三项。这三项就是反查全部要的东西：UID 能拼主页，粉丝数用来挡同名路人号。
    """
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for block in _WEIBO_CARD.findall(html or ""):
        uid_match = _WEIBO_CARD_UID.search(block)
        name_match = _WEIBO_CARD_NAME.search(block)
        if not uid_match or not name_match:
            continue
        uid = uid_match.group(1)
        if uid in seen:
            continue
        name = re.sub(r"<[^>]+>", "", name_match.group(1)).strip()
        if not name:
            continue
        fans_match = _WEIBO_CARD_FANS.search(block)
        seen.add(uid)
        rows.append(
            {
                "uid": uid,
                "name": name,
                "followers": weibo_fans(fans_match.group(1) if fans_match else ""),
                "url": f"https://weibo.com/u/{uid}",
            }
        )
    return rows


def fetch_weibo_profile(
    uid: str, proxy: str = "", timeout: float = 15.0, cookie: str = ""
) -> dict[str, Any] | None:
    """微博数字 UID → 昵称/粉丝/认证/简介。查不到人返回 None，取不到数据抛 IdentityError。"""
    uid = (uid or "").strip()
    if not uid.isdigit():
        return None
    session = weibo_session(proxy, timeout, cookie)
    try:
        response = session.get(
            f"https://weibo.com/ajax/profile/info?uid={uid}",
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
                ),
                "Referer": f"https://weibo.com/u/{uid}",
            },
            timeout=timeout,
        )
    finally:
        session.close()
    if response.status_code != 200:
        raise IdentityError(f"微博资料接口 HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError as error:
        raise IdentityError("微博资料接口回的不是 JSON") from error
    return parse_weibo_profile(payload)


WEIBO_USER_SEARCH = "https://s.weibo.com/user"
WEIBO_POST_SEARCH = "https://s.weibo.com/weibo"
WEIBO_TIMELINE = "https://weibo.com/ajax/statuses/mymblog"


def search_weibo_users(
    name: str,
    proxy: str = "",
    timeout: float = 20.0,
    cookie: str = "",
    min_fans: int = 200,
    limit: int = 1,
) -> list[dict[str, Any]]:
    """微博昵称 → 主页候选，按粉丝数从多到少。

    微博没有独立的 handle，昵称就是账号名，所以「按 handle 反查」在这里等于
    「按昵称搜人」。搜索结果按相关度排，同名的路人号能占满整页（实测搜「青生w」
    出来 15 个「阮青生w*」，粉丝 1~102），所以这里只收粉丝数过线的，按粉丝排序
    取前几个——正主的粉丝量不会和路人号一个量级。

    ``min_fans`` 传 0 表示不过滤（给「一个都没像样的」这种结论留出统计依据）。
    """
    name = (name or "").strip()
    if len(name) < 2:
        return []
    session = weibo_session(proxy, timeout, cookie)
    try:
        response = session.get(
            WEIBO_USER_SEARCH,
            params={"q": name},
            headers={
                # 这里必须带 UA：访客 session 只在个别请求上设了 UA，漏掉时微博直接
                # 回 HTTP 432（实测线上第一次跑就撞上了）。
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
                ),
                "Referer": "https://weibo.com/",
            },
            timeout=timeout,
        )
    finally:
        session.close()
    if response.status_code != 200:
        raise IdentityError(f"微博用户搜索 HTTP {response.status_code}")
    rows = parse_weibo_search(response.text)
    if not rows:
        return []
    # 微博按「包含关键词」召回，同名的路人号能占满整页；名字对不上的直接丢，
    # 否则光按粉丝排序就会被「adidasneo」这种同名大号顶到最前面。
    rows = [row for row in rows if weibo_name_matches(name, str(row.get("name") or ""))]
    if not rows:
        return []
    kept = [row for row in rows if int(row.get("followers") or 0) >= max(0, min_fans)]
    kept.sort(key=lambda row: int(row.get("followers") or 0), reverse=True)
    return kept[: max(1, limit)]


def search_weibo_posts(
    query: str,
    proxy: str = "",
    timeout: float = 20.0,
    cookie: str = "",
    limit: int = 5,
) -> list[dict[str, Any]]:
    """按关键词搜微博帖子，返回作者 UID / 帖号 / 配图 id。

    和 :func:`search_weibo_users` 不是一回事：那个核「这个昵称有没有这个人」，
    这个搜的是**正文**。转载页（新浪这类）的正文往往就是原微博的正文，拿它来搜
    能直接落回原帖——``s-20261113-1250-26a8`` 就靠这条路找回 G44不会受伤 那条。

    需要登录态：没配 cookie 时 ``s.weibo.com`` 只回访客墙 HTML，这里直接抛
    :class:`IdentityError`，让上层安静跳过，不要当成「搜不到」。
    """
    from . import weibopost

    query = (query or "").strip()
    if len(query) < 2:
        return []
    if not (cookie or "").strip():
        raise IdentityError("微博帖搜索需要登录 cookie")
    session = weibo_session(proxy, timeout, cookie)
    try:
        response = session.get(
            WEIBO_POST_SEARCH,
            params={"q": query},
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
                ),
                "Referer": "https://weibo.com/",
            },
            timeout=timeout,
        )
    finally:
        session.close()
    if response.status_code != 200:
        raise IdentityError(f"微博帖搜索 HTTP {response.status_code}")
    if "Sina Visitor System" in (response.text or "")[:5000]:
        raise IdentityError("微博帖搜索被访客墙挡住（没有登录态）")
    return weibopost.parse_post_search(response.text, limit=limit)


def fetch_weibo_timeline(
    uid: str,
    proxy: str = "",
    timeout: float = 18.0,
    cookie: str = "",
    pages: int = 1,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """微博某人最近几页帖子 → 帖号、配图 id、正文。

    用来核「她自己的帖子里有没有这张图」：配图 id 能拼大图直链，和 X 那条
    ``_media_lookup`` 是同一个思路。没有登录态时接口回登录墙，这里抛
    :class:`IdentityError`，上层跳过即可。
    """
    uid = (uid or "").strip()
    if not uid.isdigit():
        return []
    if not (cookie or "").strip():
        raise IdentityError("微博翻帖需要登录 cookie")
    session = weibo_session(proxy, timeout, cookie)
    rows: list[dict[str, Any]] = []
    try:
        for page in range(1, max(1, pages) + 1):
            response = session.get(
                WEIBO_TIMELINE,
                params={"uid": uid, "page": page, "feature": 0},
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
                    ),
                    "Referer": f"https://weibo.com/u/{uid}",
                },
                timeout=timeout,
            )
            if response.status_code != 200:
                raise IdentityError(f"微博帖子列表 HTTP {response.status_code}")
            try:
                payload = response.json()
            except ValueError as error:
                raise IdentityError("微博帖子列表回的不是 JSON") from error
            items = (payload.get("data") or {}).get("list") or []
            if not isinstance(items, list) or not items:
                break
            for item in items:
                if not isinstance(item, dict):
                    continue
                mblogid = str(item.get("mblogid") or "").strip()
                if not mblogid:
                    continue
                rows.append(
                    {
                        "mblogid": mblogid,
                        "mid": str(item.get("mid") or item.get("idstr") or ""),
                        "pic_ids": [str(pic) for pic in (item.get("pic_ids") or []) if pic],
                        "created_at": str(item.get("created_at") or ""),
                        "url": f"https://weibo.com/{uid}/{mblogid}",
                    }
                )
                if len(rows) >= max(1, limit):
                    return rows
    finally:
        session.close()
    return rows


def search_x_handles(
    name: str,
    api_key: str,
    proxy: str = "",
    timeout: float = 30.0,
    limit: int = 3,
    prefer: str = "",
) -> list[str]:
    """昵称 → 疑似 X 账号（按检索结果里的出现次数排序）。

    用 Google 网页检索而不是 X 站内搜索：站内搜索只认帖文内容，昵称对不上号；
    网页检索的 X 帖子标题自带账号名，实测同一个号能在 9 条结果里反复出现。
    ``prefer`` 传名字本身时，handle 里含着这个名字的排最前（见
    :func:`handles_from_search`）。
    """
    name = (name or "").strip()
    if not name or not api_key:
        return []
    payload = web_search(name_query(name, "twitter", api_key), api_key, proxy, num=10, timeout=timeout)
    return handles_from_search(payload, limit=limit, prefer=prefer or name)


# 一条检索结果里能落地的平台主页。顺序就是展示优先级：X 排头，因为只有 X 能
# 顺着主页翻带图帖核对原图，其他平台这里只当线索。
_PROFILE_PATTERNS: tuple[tuple[str, re.Pattern[str], frozenset[str]], ...] = (
    # 左边锚一道：`coserindex.com/models/188` 里含「x.com/models/188」，不锚就会被
    # 当成 X 账号 @models 混进主页线索（411f 实测）。前面是字母或数字的一律不算，
    # 但 `www.` 这种以「.」结尾的子域要放行，所以点号不在排除项里。
    ("X", re.compile(r"(?<![A-Za-z0-9-])(?:x|twitter)\.com/([A-Za-z0-9_]{2,20})", re.I), NOISE_HANDLES),
    (
        "Instagram",
        re.compile(r"(?<![A-Za-z0-9-])instagram\.com/([A-Za-z0-9_.]{2,30})", re.I),
        # 站内功能页（popular / directory / p / reel…）不是账号，名单在 handles 里
        # 统一维护：渲染侧那条线索也要用同一份。
        handles.PAGE_SEGMENTS["Instagram"],
    ),
    ("TikTok", re.compile(r"(?<![A-Za-z0-9-])tiktok\.com/@([A-Za-z0-9_.]{2,30})", re.I), frozenset()),
    (
        "微博",
        re.compile(r"(?<![A-Za-z0-9-])weibo\.(?:com|cn)/(?:u/|profile/)?(\d{4,20})", re.I),
        frozenset(),
    ),
    (
        "Patreon",
        re.compile(
            r"(?<![A-Za-z0-9-])patreon\.com/(?:user\?u=)?([A-Za-z0-9_-]{2,30})"
            r"(?!/?(?:cw|posts|collections?|join|login)/)",
            re.I,
        ),
        frozenset({"join", "posts", "login", "home", "cw", "collection", "collections"}),
    ),
    ("Reddit", re.compile(r"(?<![A-Za-z0-9-])reddit\.com/(?:u|user)/([A-Za-z0-9_-]{3,20})", re.I), frozenset()),
    ("Bilibili", re.compile(r"(?<![A-Za-z0-9-])space\.bilibili\.com/(\d{4,20})", re.I), frozenset()),
    # `/videos/`、`/posts/`、`/photos/` 后面跟的是单条内容，前面那截只是页面 ID。
    # 不挡的话 `facebook.com/100092272067015/videos/...` 会被读成「账号
    # 100092272067015」（9b22 实测：那条其实是一段不相干的 cosplay 视频）。
    (
        "Facebook",
        re.compile(
            r"(?<![A-Za-z0-9-])facebook\.com/([A-Za-z0-9_.]{3,30})"
            r"(?![A-Za-z0-9_.])"
            r"(?!/(?:videos|posts|photos|reel|watch|story|permalink|media|share)/)",
            re.I,
        ),
        frozenset({"profile.php", "pages", "groups", "watch", "reel", "share", "login"}),
    ),
    ("YouTube", re.compile(r"(?<![A-Za-z0-9-])youtube\.com/@([A-Za-z0-9_.-]{2,30})", re.I), frozenset()),
    ("小红书", re.compile(r"(?<![A-Za-z0-9-])xiaohongshu\.com/user/profile/([0-9a-f]{10,40})", re.I), frozenset()),
)


def profiles_from_search(payload: Any, limit: int = 6) -> list[dict[str, str]]:
    """从检索结果里挑各平台主页，同一平台同一号只留一条。

    只认链接里长得像主页的那一截：``instagram.com/p/xxx`` 是单张图、
    ``facebook.com/profile.php`` 是跳转页，都不算主页。返回项固定三个字段
    （platform / handle / url），交给上层决定要不要去核图。
    """
    if not isinstance(payload, dict):
        return []
    found: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in payload.get("organic_results") or []:
        if not isinstance(item, dict):
            continue
        link = str(item.get("link") or "")
        text = " ".join(
            str(item.get(key) or "")
            for key in ("title", "link", "snippet", "displayed_link")
        )
        for platform, pattern, noise in _PROFILE_PATTERNS:
            for handle in pattern.findall(text):
                key = (platform, handle.lower())
                if handle.lower() in noise or key in seen:
                    continue
                # `facebook.com/photo.php?fbid=…`、`profile.php?id=…` 这类是脚本页，
                # 不是账号名（649c 的主页线索里就混进过一条「Facebook photo.php」）。
                if handle.lower().endswith(".php"):
                    continue
                seen.add(key)
                url = link or f"https://{platform.lower()}.com/{handle}"
                if platform == "X":
                    # 检索结果的 link 可能是引用它的别的页面：b08b 那条 danbooru
                    # 画师页的摘要里带着 x.com/xxx，被当成了「X 主页」。X 的主页
                    # 只能按 handle 拼，别把引用页挂在 X 名下。
                    url = f"https://x.com/{handle}"
                found.append(
                    {
                        "platform": platform,
                        "handle": handle,
                        "url": url,
                    }
                )
                if len(found) >= max(1, limit):
                    return found
    return found


def search_profiles(
    name: str,
    api_key: str,
    proxy: str = "",
    timeout: float = 30.0,
    limit: int = 6,
    fallback: bool = True,
) -> list[dict[str, str]]:
    """图上写着 ``id=某某`` → 各平台同名主页。只出线索，不替人认人。

    这类写法多是中文平台的 ID（微博、小红书），X 上往往查无此号，所以一次检索
    把各平台主页都捞出来：先按「名字 + cosplay」搜，一条主页都没捞到再退回裸名字
    搜一次（同名的人会变多，但总比空手强）。真正的结论仍要回到翻号核图那一步。
    """
    name = (name or "").strip()
    if not name or not api_key:
        return []
    queries = [name_query(name, "cosplay", api_key)]
    if fallback:
        queries.append(name_query(name, "", api_key))
    for index, query in enumerate(queries):
        payload = web_search(query, api_key, proxy, num=20, timeout=timeout)
        found = profiles_from_search(payload, limit=limit)
        if found or index == len(queries) - 1:
            return found
    return []
