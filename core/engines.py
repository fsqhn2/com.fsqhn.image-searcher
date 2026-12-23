"""各以图搜图引擎的适配器。

刻意不依赖 PicImageSearch：服务器上只需要 requests 和 Pillow，解析逻辑自己维护，
升级或改版时更好定位。所有引擎都用「直接上传图片字节」的方式，不依赖 QQ 图链
是否还在有效期内。
"""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse

from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import ReadTimeout, SSLError

from .extract import (
    AVATAR_NOTE,
    X_PAGE_LABELS,
    clean_url,
    extract_identity,
    is_avatar_image,
    is_crawler_placeholder,
    listing_page_kind,
    platform_of,
    promote_mirror,
    relevance_rank,
    rescue_image_url,
    x_page_kind,
)
from .handles import is_signature_only
from .httpclient import (
    HttpError,
    ProxySpec,
    download_image_multi,
    is_auth_failure,
    json_or_raise,
    make_session,
    proxy_routes,
)
from .identity import SERPER_LENS, is_serper_key
from .keypool import KeyPool
from .keystate import renewal_deadline

logger = logging.getLogger(__name__)

SERP_ENDPOINT = "https://serpapi.com/search.json"
SERP_IMAGE_ENDPOINT = "https://serpapi.com/image"
SERP_ACCOUNT_ENDPOINT = "https://serpapi.com/account"
SERP_UPLOAD_LIMIT = 500 * 1024
# 请求超时（网络抖动，不是 key 坏了）只冷却这么久就再试。原来是 60 秒，两单
# 同时进来时会把对方的 key 一起锁死，谁都用不了。
TIMEOUT_COOLDOWN = 15
# 转码重传用的长边：Lens 只认「这张图像什么」，不靠细节比对，1600 够用，
# 再大只是多传几秒。
_LENS_RETRY_SIDE = 1600
# SerpAPI 表示「这把 key 的搜索额度用完了」的说法。搜索接口和上传接口都会回，
# 上传接口回的是 HTTP 429 + {"error": "Your account has run out of searches."}。
_QUOTA_TOKENS = ("run out", "runout", "quota", "exceeded", "no searches", "searches left")


def _until_text(until: float | None) -> str:
    """额度到期日写进日志时用的短日期。"""
    if not until:
        return "下个自然月"
    return time.strftime("%m-%d", time.localtime(until))


def _looks_like_quota(text: str) -> bool:
    low = str(text or "").lower()
    return any(token in low for token in _QUOTA_TOKENS)


def _reencode_for_lens(raw: bytes) -> bytes:
    """把图重新编码成标准 JPEG（去掉 EXIF、统一 RGB、长边 1600），给 Lens 再传一次。

    只在「重试完仍然 0 条」时用。编不出来返回空字节，调用方按原样收场。
    """
    if not raw:
        return b""
    try:
        import io

        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(raw)) as image:
            image = ImageOps.exif_transpose(image)
            if image.mode != "RGB":
                image = image.convert("RGB")
            width, height = image.size
            scale = min(1.0, _LENS_RETRY_SIDE / max(1, max(width, height)))
            if scale < 1.0:
                image = image.resize(
                    (max(1, int(width * scale)), max(1, int(height * scale))),
                    Image.Resampling.LANCZOS,
                )
            for quality in (88, 80, 72, 64):
                buffer = io.BytesIO()
                image.save(buffer, format="JPEG", quality=quality, optimize=True)
                payload = buffer.getvalue()
                if 0 < len(payload) <= SERP_UPLOAD_LIMIT - 16 * 1024:
                    return payload
    except Exception:  # noqa: BLE001 - 转码失败就当没有这道兜底
        return b""
    return b""
# Serper 的 Lens 只收公网图片链接（base64 会回 400 Missing "url"），所以要先把图
# 传到一个能被 Google 抓到的图床换直链。三家按顺序试，前一家没换成自动换下一家；
# 每家的开关在配置 [hosting] 里。实测（2026-11-16，拿一张 Unsplash 的优胜美地照片）：
# uguu 的 d.uguu.se、ChatGLM 的 t1.chatglm.cn、CliIm 的阿里云 OSS 直链，喂 Lens
# 都回 60 条，抓得到。tmpfiles.org 的 dl 直链回 organic=0（Google 抓不到那台机器），
# telegra.ph 直接 400、file.io 回的是网页，都别换回去。
UGUU_UPLOAD = "https://uguu.se/upload?output=text"
CHATGLM_UPLOAD = "https://chatglm.cn/chatglm/backend-api/assistant/file_upload"
CLIIM_UPLOAD = "https://upload.api.cli.im/upload.php?kid=cliim"
HOSTING_ORDER = ("uguu", "chatglm", "cliim")
SERPER_HOST_LIMIT = 4 * 1024 * 1024
# ChatGLM 的接口按浏览器 UA 才收；requests 的默认 UA 会被挡。
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
)
SAUCENAO_ENDPOINT = "https://saucenao.com/search.php"
SIGHTENGINE_ENDPOINT = "https://api.sightengine.com/1.0/check.json"

# 引擎解析逻辑的版本号。改动结果解析、候选字段含义时把它加一，
# 按图缓存会自动作废，不会把旧格式的结果当成新结果发出去。
ENGINES_VERSION = "2026-12-11.1"

YANDEX_HOSTS = ("https://yandex.ru", "https://yandex.com.tr", "https://yandex.com")

# 单次尝试的超时上限（秒）。以前所有站点与线路共用 `engine_timeout`（线上 50 秒）
# 那一个总预算，每次尝试又取「剩余时间」，于是第一条线路一卡就把预算吃光，
# 后面的线路只剩两三秒——5 秒的上传跑不完，也被记成「超时」。
# 2026-11-21 早上那单（s-20261121-1102-f443）的错误串只剩三项
# `yandex.ru（代理）超时；yandex.ru（直连）超时；yandex.com.tr（代理）超时`，
# `com.tr` 直连和 `yandex.com` 根本没轮到，就是这个原因（实测同一时刻
# yandex.ru 两条线路都是 5.2 秒正常返回）。现在每次尝试单独封顶：
# 哪条线卡住只损失这一份，后来的线还能拿到完整时间。
# 12 秒在 6e92 那单上偏紧（代理 6.8 秒、直连 5.2 秒是常态，一抖就顶到上限），
# 按用户 11-22 的决定抬到 15 秒。
_ATTEMPT_TIMEOUT = 15.0
BAIDU_UPLOAD = "https://graph.baidu.com/upload"


class EngineError(RuntimeError):
    """引擎调用失败，消息直接进 errors 字段给用户看。"""


@dataclass
class Candidate:
    """一条搜索结果。"""

    engine: str
    url: str = ""
    title: str = ""
    source: str = ""
    image_url: str = ""
    fallback_image: str = ""
    similarity: float | None = None
    distance: int | None = None
    status: str = "unverified"  # match / suspect / unverified / mismatch
    note: str = ""
    platform: str = ""
    name: str = ""
    handle: str = ""
    # 账号本身的状态说明，只在结论里单独占一行。目前用来标「已被 X 封禁（用户 ID …）」：
    # 塞进 note 会被渲染成「匹配：…」，看着像判定依据。
    account_note: str = ""
    # 命中的是站点账号头像/图标，不是帖子原图。单独立字段：视觉复核对同一个候选
    # 降级时会改写 note，靠 note 前缀认头像会漏，挑参考图就会挑到 40×40 的头像。
    avatar: bool = False
    # 被降级的来源：vision=视觉复核挑中但不能当原帖，repost=搬运页命中又反查不到
    # 原作者，request=命中的是别人在求图的帖子。以前只靠 note 前缀认「视觉复核」，
    # 再加一种降级就得改五处字符串比对，漏一处就会出现「说不能当原帖、又按找到了
    # 展示」。老记录没有这个字段，downgrade_kind() 仍退回前缀判断。
    downgrade: str = ""
    # 列表页里挖出来的那篇帖子，页面自己标着的来源账号（gallery.parse_source_accounts）。
    # 只在「列表页 → 具体帖子」这条路上填：挖到帖子不等于到此为止，页面上写明的
    # 账号要接着拿去翻她的带图帖核指纹，命中了才换结论。
    source_accounts: list[dict[str, object]] = field(default_factory=list)
    # 这条候选是「账号主页」而不是某一篇帖子（目前只有搜索页反解出来的 B 站空间页）。
    # `_pick_best` 在真实帖子距离不比它差太多时优先选帖子：主页点进去看不到那张图，
    # 把它当结论等于让用户自己去翻。
    account_page: bool = False
    # 这个账号是从标题署名里读出来的，不是这一页的主人。reddit 这类「别人在转发」
    # 的站点，标题常写「Soppo cosplay by Mi Mi Mi (@heyymimimi)」——@heyymimimi 是
    # 原作者，可页面是别人发的。下游一堆判断只看 handle 有没有值就当「结论已经落到
    # 人身上」，于是反查整条链不跑、搬运页也不降级（s-20261208-2038-e152 就停在这：
    # lens 在 reddit 上距离 0，署名被当成落点账号，标题作者反查和搬运站翻号全被挡掉，
    # 结论停在 reddit 页上）。单独立一个字段，让「页面主人」和「署名」能分开判。
    signature_handle: bool = False
    # 同图多号：X 上几个号都发过同一张图（指纹都对得上）时，按 fxtwitter 的
    # created_at 排先后。最早那条 earliest=True，所有查到的帖都写 posted_at；
    # 晚的几条把「比 @最早 晚 N 天，疑似重发」追加进 note。老存档没有这两个字段。
    posted_at: str = ""
    earliest: bool = False

    def finalize(self) -> "Candidate":
        """补全平台与身份字段。"""
        self.url = clean_url(self.url)
        self.title = (self.title or "").strip()[:150]
        self.source = (self.source or urlparse(self.url).netloc or "").strip()
        self.platform = platform_of(self.url, self.source, self.title)
        name, handle = extract_identity(self.url, self.title)
        self.name = self.name or name
        self.handle = self.handle or handle
        # 标题里的署名不是页面主人。判站点用 URL 的主机名，不信 ``source``：
        # 引擎给回来的 display 名常是「Reddit」（不带 .com），拿它比会漏。
        if self.handle.strip() and is_signature_only(
            f"{self.source or ''} {urlparse(self.url).netloc}"
        ):
            self.signature_handle = True
        return self

    @property
    def rank(self) -> int:
        return relevance_rank(self.url, self.source)


def is_avatar_hit(item: Candidate) -> bool:
    """这条命中是不是「站点账号头像」。

    新版记录看 `avatar` 字段（按地址判定，跟距离无关）；旧摘要没有这个字段，
    退回 note 前缀，再看图片地址——X 的 `profile_images` 这类地址以前没识别，
    旧记录只能靠这一步补上。
    """
    if bool(getattr(item, "avatar", False)):
        return True
    if (item.note or "").startswith(AVATAR_NOTE):
        return True
    return is_avatar_image(item.image_url)


# 视觉复核降级的 note 前缀。`downgrade` 字段是后来加的，老记录只有 note。
VISION_DOWNGRADE_PREFIX = "视觉复核"


def downgrade_kind(item: Candidate | None) -> str:
    """这条候选是不是被降级过，以及因为什么：vision / repost / request / index / collector / 空。

    命中距离再近也不算「找到了」的几种情况都走这里：视觉复核挑中的落点不是原帖、
    搬运页上确实有这张图但那是转载、命中的是别人在求图的帖子、命中的是 booru
    索引站（页里有图但站点不标来源）、命中的是 X 上的集图／约拍号（发的是套图、
    接约拍，说不清图是不是她拍的）。文案侧按这个字段决定要不要走「未找到」
    分支——以前只认 note 里有没有「视觉复核」几个字，新加的几种降级写进去也对不上，
    回复里仍按找到了展示。
    """
    if item is None:
        return ""
    # 只有 suspect 才算降级：视觉复核命中时 status 是 vision、note 同样以「视觉复核」
    # 开头，那是结论不是降级，按前缀一概而论会把「同一个人」也算成没找到。
    if item.status != "suspect":
        return ""
    kind = str(getattr(item, "downgrade", "") or "").strip()
    if kind:
        return kind
    if (item.note or "").startswith(VISION_DOWNGRADE_PREFIX):
        return "vision"
    return ""


def _timeout(seconds: float) -> tuple[float, float]:
    return (min(10.0, seconds), seconds)


# ---------------------------------------------------------------------------
# Google Lens（SerpAPI，额度用完时换 Serper）
# ---------------------------------------------------------------------------


def serper_lens_candidates(payload: Any, engine: str = "lens") -> list[Candidate]:
    """Serper Lens 的 ``organic`` → 插件自己的候选。

    Serper 一次给 60 条（SerpAPI 只回四五条），全部收下来会让指纹比对跑很久，
    所以这里按原顺序留前 30 条——原顺序就是 Google 的相关度排序，够用了。
    """
    if not isinstance(payload, dict):
        return []
    items: list[Candidate] = []
    for row in (payload.get("organic") or [])[:30]:
        if not isinstance(row, dict):
            continue
        link = clean_url(str(row.get("link") or ""))
        if not link:
            continue
        title = str(row.get("title") or "")
        link, title = promote_mirror(link, title)
        items.append(
            Candidate(
                engine=engine,
                url=link,
                title=title,
                source=str(row.get("source") or urlparse(link).netloc),
                image_url=str(row.get("imageUrl") or ""),
            ).finalize()
        )
    return items


def _say_to(note: Callable[[str], None] | None) -> Callable[..., None]:
    """把日志回调包一层：回调没接、或自己写日志时抛异常，都不能影响检索。"""

    def _say(message: str, *args: Any) -> None:
        if note is None:
            return
        try:
            note(message % args if args else message)
        except Exception:  # noqa: BLE001 - 日志写不出去不能影响检索
            pass

    return _say


def _upload_uguu(raw: bytes, proxy: ProxySpec, timeout: float, say: Callable[..., None]) -> str:
    """uguu.se：``output=text`` 直接回一行直链，不用解 JSON。

    它偶尔整段回 502（实测直连和代理都一样，是它自己的故障），过一次再试一次
    往往就通了；不值得为它等太久。
    """
    for attempt in (1, 2):
        session = make_session(proxy)
        try:
            resp = session.post(
                UGUU_UPLOAD,
                files={"files[]": ("upload.jpg", raw, "image/jpeg")},
                timeout=_timeout(timeout),
            )
            if resp.status_code != 200:
                say(
                    "图床 uguu 第%s次回 HTTP %s：%s",
                    attempt,
                    resp.status_code,
                    (resp.text or "（空）")[:120].replace("\n", " "),
                )
            else:
                text = (resp.text or "").strip()
                link = text.splitlines()[0].strip() if text else ""
                if link.startswith("http"):
                    return link
                say("图床 uguu 没回直链：%s", (text[:120] or "（空响应）").replace("\n", " "))
                return ""
        except Exception as exc:  # noqa: BLE001 - 图床抽风就当这条路不通
            say("图床 uguu 第%s次出错：%s: %s", attempt, type(exc).__name__, str(exc)[:120])
        finally:
            session.close()
        if attempt == 1:
            time.sleep(2)
    return ""


def _upload_chatglm(raw: bytes, proxy: ProxySpec, timeout: float, say: Callable[..., None]) -> str:
    """ChatGLM（智谱）的文件上传：不用 key，回一个 ``t1.chatglm.cn`` 的签名直链。

    链接带 ``expired_at`` 与 ``sign``，有时效；换成之后立刻拿去搜，别存着。
    """
    session = make_session(proxy)
    try:
        resp = session.post(
            CHATGLM_UPLOAD,
            files={"file": ("image.jpg", raw, "image/jpeg")},
            headers={"User-Agent": _BROWSER_UA},
            timeout=_timeout(timeout),
        )
        if resp.status_code != 200:
            say(
                "图床 ChatGLM 回 HTTP %s：%s",
                resp.status_code,
                (resp.text or "（空）")[:120].replace("\n", " "),
            )
            return ""
        data = resp.json()
        link = str(((data or {}).get("result") or {}).get("file_url") or "").strip()
        if link.startswith("http"):
            return link
        say("图床 ChatGLM 没回直链：%s", str(data)[:120])
        return ""
    except Exception as exc:  # noqa: BLE001 - 图床抽风就当这条路不通
        say("图床 ChatGLM 出错：%s: %s", type(exc).__name__, str(exc)[:120])
        return ""
    finally:
        session.close()


def _upload_cliim(raw: bytes, proxy: ProxySpec, timeout: float, say: Callable[..., None]) -> str:
    """CliIm（草料二维码）的免费图床：文件名用图片 MD5，回阿里云杭州 OSS 直链。

    返回的是 ``http://oss-cn-hangzhou.aliyuncs.com/...``，Google 抓得到。
    """
    session = make_session(proxy)
    try:
        name = hashlib.md5(raw).hexdigest() + ".jpg"
        resp = session.post(
            CLIIM_UPLOAD,
            files={"Filedata": (name, raw, "image/jpeg")},
            headers={
                "User-Agent": _BROWSER_UA,
                "Origin": "https://cli.im",
                "Referer": "https://cli.im/deqr/",
            },
            timeout=_timeout(timeout),
        )
        if resp.status_code != 200:
            say(
                "图床 cli.im 回 HTTP %s：%s",
                resp.status_code,
                (resp.text or "（空）")[:120].replace("\n", " "),
            )
            return ""
        data = resp.json()
        link = str(((data or {}).get("data") or {}).get("path") or "").strip()
        if link and not link.startswith("http"):
            link = "https://" + link.lstrip("/")
        if link.startswith("http"):
            return link
        say("图床 cli.im 没回直链：%s", str(data)[:120])
        return ""
    except Exception as exc:  # noqa: BLE001 - 图床抽风就当这条路不通
        say("图床 cli.im 出错：%s: %s", type(exc).__name__, str(exc)[:120])
        return ""
    finally:
        session.close()


_UPLOADERS: dict[str, Callable[..., str]] = {
    "uguu": _upload_uguu,
    "chatglm": _upload_chatglm,
    "cliim": _upload_cliim,
}


def host_image_publicly(
    raw: bytes,
    proxy: ProxySpec = "",
    timeout: float = 40.0,
    note: Callable[[str], None] | None = None,
    hosting: Sequence[str] | None = None,
) -> str:
    """按顺序把图传到第一个能用的图床，返回一个 Google 抓得到的直链。

    Serper 的 Lens 不收 base64（回 400 ``Missing "url"``），只认公网链接。换不到
    就返回空串，让上层报「图床没换成」，不要拿一张不存在的图去搜。只在轮到 Serper
    的 key 时才走这里（SerpAPI 额度用完的替补），平时不会上传任何图。

    顺序默认 uguu → ChatGLM → CliIm，配置 ``[hosting]`` 里可以逐个关掉；关掉的那家
    直接跳过，一家都没开就返回空串。三家都被 Google 抓得到（2026-11-16 各拿一张
    Unsplash 照片喂 Lens，都回 60 条）；tmpfiles 的 dl 直链回 0 条，别换回去。

    每一步失败都经 ``note`` 写一行：以前 except 一把吞掉，日志只剩「图床没换成」，
    事后分不清是超时、被拒还是回了空（s-20261115-2237-0365 就是这样）。
    """
    say = _say_to(note)
    if not raw:
        say("图床：图为空，跳过")
        return ""
    if len(raw) > SERPER_HOST_LIMIT:
        say("图床：%sKB 超过 %sKB 上限，跳过", len(raw) // 1024, SERPER_HOST_LIMIT // 1024)
        return ""

    order = tuple(hosting) if hosting is not None else HOSTING_ORDER
    chain = [name for name in order if name in _UPLOADERS]
    if not chain:
        say("图床：配置里一家都没开，跳过")
        return ""
    for index, name in enumerate(chain):
        link = _UPLOADERS[name](raw, proxy, timeout, say)
        if link:
            if index:
                say("图床：换到 %s 成功（先跌过 %s）", name, "、".join(chain[:index]))
            return link
        if index + 1 < len(chain):
            say("图床 %s 没换成，换下一家", name)
    return ""


# ---------------------------------------------------------------------------
# Google Lens（SerpAPI）
# ---------------------------------------------------------------------------


class LensEngine:
    """Google Lens：先上传图片拿 image_id，再用 image_id 检索。

    SerpAPI 的 visual_matches 里同时有 thumbnail 和 image 两个字段：
    thumbnail 是 encrypted-tbn*.gstatic.com（国内不可达），image 才是推文原图，
    所以验证与配图都用 image。
    """

    name = "lens"
    # 一次 search() 要跑「上传图 + 检索」两步，外部超时必须按两步给。否则上网
    # 上传那一步慢一点，整条 lens 就先被外层砍掉，转码重传和 Serper 补枪都还没来得及跑
    # （s-20261114-1646-19f7：两步没跑完，55 秒到点，lens 整条消失）。
    deadline_factor = 2

    def __init__(
        self,
        pool: KeyPool,
        proxy: ProxySpec = "",
        timeout: float = 40.0,
        retries: int = 2,
        retry_delay: float = 1.5,
        serper_pool: KeyPool | None = None,
        note: Callable[[str], None] | None = None,
        hosting: Sequence[str] | None = None,
    ) -> None:
        self.pool = pool
        # Serper 是一把独立的池：只有 SerpAPI 那边全不可用时才轮到它，不参与轮询。
        self.serper_pool = serper_pool
        # 替补那一枪过去是静默的，事后完全查不出「没补成」还是「补了 0 条」。
        self._note = note
        # 图床链的顺序（uguu / chatglm / cliim 里开了哪几家），由配置决定。
        self.hosting = tuple(hosting) if hosting is not None else HOSTING_ORDER
        self.proxy = proxy
        self.timeout = timeout
        self.retries = max(0, int(retries))
        self.retry_delay = max(0.0, float(retry_delay))
        # 上一枪走的是哪家：空结果兜底要据此判断「Serper 是不是已经试过了」。
        self._last_channel = ""

    def _say(self, message: str, *args: Any) -> None:
        """写一行日志；没接日志回调时静默（单测和探针脚本里没有 ctx）。"""
        if self._note is None:
            return
        try:
            self._note(message % args if args else message)
        except Exception:  # noqa: BLE001 - 日志写不出去不能影响检索
            pass

    def _quota_deadline(self, session, key: str) -> float | None:
        """问 SerpAPI 这把 key 什么时候重置额度。

        免费档不是按自然月重置，而是各把 key 自己的开号日（实测两把是 11-22，
        另一把是 11-28）。问不到就回 None，让上层按自然月兜底。
        """
        try:
            resp = session.get(
                SERP_ACCOUNT_ENDPOINT,
                params={"api_key": key},
                timeout=_timeout(self.timeout),
            )
            if resp.status_code != 200:
                return None
            return renewal_deadline(str(resp.json().get("plan_renewal_date") or ""))
        except Exception:  # noqa: BLE001 - 查不到就按自然月算
            return None

    def _pick_key(self) -> tuple[str, KeyPool]:
        """先拿 SerpAPI 的 key，它那边一个都拿不到才用 Serper 顶。"""
        key = self.pool.acquire()
        if key:
            return key, self.pool
        if self.serper_pool is not None:
            key = self.serper_pool.acquire()
            if key:
                return key, self.serper_pool
        return "", self.pool

    def search(self, raw: bytes, image_url: str = "", stream_id: str = "") -> list[Candidate]:
        """空返回或上传失败时换一次上传重试，仍为空再让 Serper 补一枪。

        SerpAPI 的 google_lens 有两种失败都不代表「网上没有这张图」：
        一是同一张图随机返回 0 条（实测 6 次里 3 次为空，命中时恰好是同图原帖），
        二是图片上传接口偶发失败。两种都重试，有结果就立刻返回。

        三次都空的情况真实发生过（s-20261112-1250-f895：当天别的单 lens 都是
        59~60 条，那一单 0 条，48 条候选全来自 Yandex／百度／SauceNAO）。所以重试完
        仍为空、且这一轮没走过 Serper 时，用 Serper 的 Lens 再补一次——它一次扣
        3 次额度，只在最后补一枪，不参与轮询。
        """
        items: list[Candidate] = []
        last_error: EngineError | None = None
        self._last_channel = ""
        for attempt in range(self.retries + 1):
            try:
                items = self._search_once(raw, image_url)
                last_error = None
            except EngineError as exc:
                items = []
                last_error = exc
            if items:
                return items
            if attempt < self.retries:
                time.sleep(self.retry_delay)
        # 三次都空：把图重新编码成标准 JPEG 再传一次。SerpAPI 的 Lens 对同一张图
        # 会随机空返回（重试治的是这个），但也有一类是「图收下了、就是不出结果」——
        # PNG/WebP、带 EXIF 的照片常这样。s-20261113-1758-d40d 就是重试三次加
        # Serper 补枪全空，而机器上别的单都 59~60 条。换一种编码再试一次，代价只
        # 是一次上传（上传不计搜索额度），比直接放弃划算。
        if not items:
            payload = _reencode_for_lens(raw)
            if payload and payload != raw:
                try:
                    items = self._search_once(payload)
                except EngineError as exc:
                    items = []
                    last_error = last_error or exc
                self._say(
                    "Lens 转码重传：%sKB → %sKB，%s 条",
                    len(raw) // 1024,
                    len(payload) // 1024,
                    len(items),
                )
        # 补一枪 Serper：只在主路全空、且上面没走过它的时候。它自己失败也要留一句
        # 日志——不然事后分不清「没补成」和「补了 0 条」。
        if not items and self.serper_pool is not None and self._last_channel != "serper":
            key = self.serper_pool.acquire()
            if key:
                try:
                    items = self._search_serper(key, raw, image_url, self.serper_pool)
                except EngineError as exc:
                    items = []
                    self._say("Serper 补枪失败：%s", str(exc)[:120])
                else:
                    self._say("Serper 补枪：补出 %s 条", len(items))
            else:
                self._say("Serper 池里没有可用的 key，这次没补枪")
        if items:
            return items
        if last_error is not None:
            raise last_error
        return items

    def _search_once(self, raw: bytes, image_url: str = "") -> list[Candidate]:
        key, pool = self._pick_key()
        if not key:
            raise EngineError("没有可用的检索 key（未配置、额度用尽或全部冷却）")
        if is_serper_key(key):
            self._last_channel = "serper"
            return self._search_serper(key, raw, image_url, pool)
        self._last_channel = "serpapi"

        session = make_session(self.proxy)
        try:
            image_id = self._upload(session, key, raw, pool)
            params = {"engine": "google_lens", "api_key": key, "type": "all"}
            if image_id:
                params["image_id"] = image_id
            elif image_url:
                params["url"] = image_url
            else:
                raise EngineError("图片上传失败，且没有可用的图片链接")

            resp = session.get(SERP_ENDPOINT, params=params, timeout=_timeout(self.timeout))
            if is_auth_failure(resp.status_code):
                pool.mark_failure(key)
                raise EngineError(f"SerpAPI 返回 HTTP {resp.status_code}")
            data = json_or_raise(resp, "SerpAPI")
            if data.get("error"):
                message = str(data["error"])[:160]
                # 这一句是「Google 自己说没结果」，跟额度、key、代理都没关系，得留痕：
                # 不然事后只看到 lens=0，分不清是没搜到还是被拦了。
                self._say("Lens 这枪没结果：%s", message)
                if _looks_like_quota(message):
                    # 月额度跑完了：冷却几分钟救不回来，记到这把 key 自己的重置日，
                    # 期间别再每单撞一次。重置日问账号接口，问不到才按自然月兜底。
                    until = self._quota_deadline(session, key)
                    pool.mark_exhausted(key, until=until)
                    self._say("SerpAPI key …%s 额度已用完，%s 再启用", key[-4:], _until_text(until))
                elif any(token in message.lower() for token in ("key", "plan", "limit")):
                    pool.mark_failure(key)
                raise EngineError(message)
        except EngineError:
            raise
        except Exception as exc:  # noqa: BLE001
            pool.mark_failure(key, cooldown_seconds=TIMEOUT_COOLDOWN)
            raise EngineError(f"{type(exc).__name__}: {str(exc)[:160]}") from exc
        finally:
            session.close()

        pool.mark_success(key)
        items: list[Candidate] = []
        for group in ("visual_matches", "exact_matches"):
            for match in data.get(group) or []:
                link = clean_url(match.get("link") or "")
                if not link:
                    continue
                title = str(match.get("title") or "")
                image = str(match.get("image") or "")
                link, title = promote_mirror(link, title)
                items.append(
                    Candidate(
                        engine=self.name,
                        url=link,
                        title=title,
                        source=str(match.get("source") or urlparse(link).netloc),
                        image_url=image,
                        note="精确匹配" if group == "exact_matches" else "",
                    ).finalize()
                )
        return items

    def _upload(self, session, key: str, raw: bytes, pool: KeyPool | None = None) -> str:
        if len(raw) > SERP_UPLOAD_LIMIT:
            return ""
        try:
            resp = session.post(
                SERP_IMAGE_ENDPOINT,
                data={"api_key": key},
                files={"image": ("upload.jpg", raw, "image/jpeg")},
                timeout=_timeout(self.timeout),
            )
        except Exception:  # noqa: BLE001 - 上传失败就回退到按链接搜索
            return ""
        if resp.status_code >= 400:
            # 上传接口也会回 429「额度用完」和 401/403「key 无效」。以前一律当成
            # 「图没传上去」，于是死 key 一直留在轮询里：3 把 key 死 2 把时，三分之二
            # 的单 lens 都是 0，日志上还只写「图片上传失败」，事后根本查不出是额度
            # 用完了（s-20261116-2147-a881）。这类失败必须认到 key 头上，并拒掉它，
            # 让本轮直接换下一把。
            body = (resp.text or "")[:200]
            target = pool if pool is not None else self.pool
            if _looks_like_quota(body):
                until = self._quota_deadline(session, key)
                target.mark_exhausted(key, until=until)
                self._say(
                    "SerpAPI key …%s 额度已用完（上传接口 HTTP %s），%s 再启用",
                    key[-4:],
                    resp.status_code,
                    _until_text(until),
                )
                raise EngineError(f"SerpAPI key …{key[-4:]} 额度用完（HTTP {resp.status_code}）")
            if is_auth_failure(resp.status_code):
                target.mark_failure(key)
                raise EngineError(f"SerpAPI 上传接口不认这把 key（HTTP {resp.status_code}）")
            return ""
        try:
            payload = resp.json()
        except Exception:  # noqa: BLE001
            return ""
        return str(payload.get("image_id") or "")

    def _search_serper(
        self,
        key: str,
        raw: bytes,
        image_url: str = "",
        pool: KeyPool | None = None,
    ) -> list[Candidate]:
        """Serper 的 Lens：只收公网图片链接，自己先换一个直链再搜。

        一次调用扣 3 次额度（SerpAPI 是 1 次），所以它只当替补用——轮到它说明
        SerpAPI 那几把 key 都已经没了或全在冷却。上传图床的开关在配置层控制：
        ``serper.upload`` 关掉时根本不会把这个池挂到引擎上。
        """
        target = pool if pool is not None else self.pool
        link = str(image_url or "").strip()
        if not link.startswith("http"):
            link = host_image_publicly(
                raw,
                self.proxy,
                self.timeout,
                note=self._say,
                hosting=self.hosting,
            )
            if not link:
                raise EngineError("Serper Lens 需要公网图片链接，图床没换成")
        session = make_session(self.proxy)
        try:
            resp = session.post(
                SERPER_LENS,
                headers={"X-API-KEY": key, "Content-Type": "application/json"},
                json={"url": link},
                timeout=_timeout(self.timeout),
            )
            if is_auth_failure(resp.status_code):
                target.mark_failure(key)
                raise EngineError(f"Serper Lens 返回 HTTP {resp.status_code}")
            if resp.status_code >= 400:
                # 400 多半是链接被拒（图床临时抽风），不是 key 的问题，别冷却。
                detail = (resp.text or "").strip()[:80]
                raise EngineError(f"Serper Lens 返回 HTTP {resp.status_code}：{detail}")
            data = json_or_raise(resp, "Serper Lens")
        except EngineError:
            raise
        except Exception as exc:  # noqa: BLE001
            target.mark_failure(key, cooldown_seconds=TIMEOUT_COOLDOWN)
            raise EngineError(f"{type(exc).__name__}: {str(exc)[:160]}") from exc
        finally:
            session.close()
        target.mark_success(key)
        return serper_lens_candidates(data, engine=self.name)


# ---------------------------------------------------------------------------
# Yandex
# ---------------------------------------------------------------------------


class YandexEngine:
    """Yandex 以图搜图：POST 上传图片，结果页里内嵌 JSON。"""

    name = "yandex"

    def __init__(
        self,
        proxy: ProxySpec = "",
        timeout: float = 30.0,
        routes: Sequence[str] | None = None,
    ) -> None:
        self.proxy = proxy
        self.timeout = timeout
        # 显式配了一串线路时，逐条都跑、候选并起来（11-23 实测：出口地区不同，
        # Yandex 给的索引也不同——直连 72 条、美国出口 6 条且完全不是同一批站）。
        self.routes = normalize_yandex_routes(routes)

    def _routes(self) -> list[str]:
        """没配 routes 时走老规矩：主代理 → 备代理 → 直连（"" 表示直连）。"""
        if self.routes:
            return list(self.routes)
        routes: list[str] = []
        for route in proxy_routes(self.proxy) + [""]:
            if route not in routes:
                routes.append(route)
        return routes

    def _attempt(self, host: str, route: str, raw: bytes, deadline: float) -> tuple[str, object]:
        """一次请求：ok 拿到候选、retry 值得换个回合再试、stop 这条线别试了。"""
        host_name = host.split("//", 1)[-1]
        route_name = _route_name(route)
        remaining = deadline - time.monotonic()
        # 单次封顶：任何一条线卡住都只损失这一份，后面的线还能拿到完整时间
        attempt_timeout = min(remaining, float(self.timeout), _ATTEMPT_TIMEOUT)
        session = make_session(route)
        started = time.monotonic()
        try:
            resp = session.post(
                f"{host}/images/search",
                params={"rpt": "imageview", "cbir_page": "sites"},
                data={"prg": "1"},
                files={"upfile": ("blob", raw, "image/jpeg")},
                timeout=_timeout(attempt_timeout),
            )
            if resp.status_code != 200:
                return "stop", f"{host_name}（{route_name}）HTTP {resp.status_code}"
            sites = parse_yandex_sites(resp.text)
            if sites is None:
                # yandex.com 长期返回「服务建设中」空壳页，没有内嵌 state，
                # 别再把它说成「结构变化」，那会误导排查方向。
                kind = "返回空壳页" if is_yandex_shell_page(resp.text) else "结果页结构变化"
                return "stop", f"{host_name}（{route_name}）{kind}"
            return "ok", [to_yandex_candidate(site, self.name) for site in sites]
        except ReadTimeout:
            # 跨境链路偶发抖动：值得等所有线路都试完，再回头给一次机会
            cost = time.monotonic() - started
            return "retry", f"{host_name}（{route_name}）超时 {cost:.0f}s"
        except (SSLError, RequestsConnectionError) as exc:
            return "retry", f"{host_name}（{route_name}）{type(exc).__name__}"
        except Exception as exc:  # noqa: BLE001
            return "stop", f"{host_name}（{route_name}）{type(exc).__name__}"
        finally:
            session.close()

    def search(self, raw: bytes, image_url: str = "", stream_id: str = "") -> list[Candidate]:
        """先轮一遍所有线路，都不行再回头重试，别把时间耗在同一条线上。

        6e92 那单的教训：同一线路失败后原地重试一次，一次抖动就是 20 秒，
        50 秒总预算被 `yandex.ru` 代理+直连各两次吃光，`com.tr` 直连和
        `yandex.com` 压根没轮到。现在按「轮」走：第一轮把各条线各试一次，
        只有超时／TLS 这类瞬时错误才进第二轮，HTTP 错误和空壳页不重试。

        配了 `[yandex] routes` 时改走并集：同一条域名下每条线路都跑，候选去重后
        一起交出去——不同出口拿到的站点完全不一样，只取第一条会白丢一半召回。
        """
        failures: list[str] = []
        deadline = time.monotonic() + max(10.0, float(self.timeout))
        if self.routes:
            return self._search_merged(raw, deadline, failures)
        return self._search_first(raw, deadline, failures)

    def _search_first(
        self, raw: bytes, deadline: float, failures: list[str]
    ) -> list[Candidate]:
        """老逻辑：第一条拿到候选的线路就用它，剩下的不再跑。"""
        routes = self._routes()
        for host in YANDEX_HOSTS:
            retry_later: list[str] = []
            out_of_time = False
            for round_index in (1, 2):
                route_list = routes if round_index == 1 else retry_later
                for route in route_list:
                    if deadline - time.monotonic() <= 3:
                        out_of_time = True
                        break
                    state, payload = self._attempt(host, route, raw, deadline)
                    if state == "ok":
                        return payload  # type: ignore[return-value]
                    failures.append(str(payload))
                    if state == "retry" and round_index == 1:
                        retry_later.append(route)
                if out_of_time:
                    break
            if out_of_time:
                break
        raise EngineError(_attempt_summary(failures) or "Yandex 无响应")

    def _search_merged(
        self, raw: bytes, deadline: float, failures: list[str]
    ) -> list[Candidate]:
        """每条线路都跑一遍，候选去重后并起来；这个域名一条都没拿到才换下一个。"""
        routes = self._routes()
        for host in YANDEX_HOSTS:
            got: list[Candidate] = []
            retry_later: list[str] = []
            for round_index in (1, 2):
                route_list = routes if round_index == 1 else retry_later
                for route in route_list:
                    if deadline - time.monotonic() <= 3:
                        break
                    state, payload = self._attempt(host, route, raw, deadline)
                    if state == "ok":
                        got.extend(payload)  # type: ignore[arg-type]
                    else:
                        failures.append(str(payload))
                        if state == "retry" and round_index == 1:
                            retry_later.append(route)
                if got:
                    break
            if got:
                merged = merge_candidates(got)
                if failures:
                    # 并集里有一条线挂了不算失败，但得留痕：下次「怎么少了一半」能查到。
                    logger.info(
                        "Yandex 并集拿到 %s 条，另有线路失败：%s",
                        len(merged),
                        _attempt_summary(failures),
                    )
                return merged
            if deadline - time.monotonic() <= 3:
                break
        raise EngineError(_attempt_summary(failures) or "Yandex 无响应")


def normalize_yandex_routes(routes: Sequence[str] | None) -> list[str]:
    """把配置里的线路名整理成可用的地址列表；填 direct／直连／留空都算直连。"""
    cleaned: list[str] = []
    for raw in routes or ():
        text = str(raw or "").strip()
        if text.lower() in {"direct", "直连", "none", "off"}:
            text = ""
        if text not in cleaned:
            cleaned.append(text)
    return cleaned


def _route_name(route: str) -> str:
    """失败串里怎么称呼这条线路：直连，或者代理的端口号。"""
    if not route:
        return "直连"
    port = urlparse(route).port
    return f"代理{port}" if port else "代理"


def merge_candidates(rows: Sequence[Candidate]) -> list[Candidate]:
    """把几条线路拿回来的候选并成一份，按页面地址去重、保留先出现的顺序。"""
    seen: set[str] = set()
    merged: list[Candidate] = []
    for item in rows:
        key = _route_dedupe_key(item.url or "") or _route_dedupe_key(item.image_url or "")
        if not key or key in seen:
            continue
        seen.add(key)
        merged.append(item)
    return merged


# Yandex 会在结果里挂自己的追踪参数，两条线路对同一个页面拼的可能不一样。
_TRACKING_QUERY = {"hl", "lr", "redircnt", "yclid", "gclid", "fbclid"}


def _route_dedupe_key(url: str) -> str:
    """去重用的键：去掉追踪参数与结尾斜杠，同一个页面在两条线上算同一条。"""
    raw = clean_url(url or "")
    if not raw:
        return ""
    parsed = urlparse(raw)
    if not parsed.netloc:
        return ""
    query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in _TRACKING_QUERY and not key.lower().startswith("utm_")
    ]
    path = parsed.path.rstrip("/") or "/"
    tail = f"?{urlencode(query)}" if query else ""
    return f"{parsed.netloc.lower()}{path}{tail}"


def _attempt_summary(failures: list[str]) -> str:
    """把各站点各线路的失败原因压成一句，够诊断又不刷屏。"""
    seen: list[str] = []
    for item in failures:
        if item not in seen:
            seen.append(item)
    return "；".join(seen[:6])


def is_yandex_shell_page(page: str) -> bool:
    """Yandex 对部分出口返回的「服务建设中」页面，体积很小且没有 data-state。"""
    return len(page) < 5000 and "under construction" in page.lower()


def parse_yandex_sites(page: str) -> list[dict] | None:
    """从 Yandex 结果页提取 cbirSites.sites。"""
    for pattern in (
        r'<div[^>]*id="ImagesApp-[^"]*"[^>]*data-state="(.*?)"',
        r'<div[^>]*class="[^"]*Root[^"]*"[^>]*data-state="(.*?)"',
    ):
        match = re.search(pattern, page, re.S)
        if not match:
            continue
        try:
            state = json.loads(html_lib.unescape(match.group(1)))
        except Exception:  # noqa: BLE001
            continue
        sites = ((state.get("initialState") or {}).get("cbirSites") or {}).get("sites")
        if isinstance(sites, list):
            return sites
    return None


def to_yandex_candidate(site: dict, engine: str) -> Candidate:
    url = clean_url(str(site.get("url") or ""))
    title = str(site.get("title") or "")
    # thumb 是 yandex 裁成 148×90 的方框缩略图，裁剪本身就会把指纹打乱，
    # 拿它比对必然大面积「不符」。originalImage 才是站点上的原图。
    original = site.get("originalImage") or {}
    image = str(original.get("url") or "")
    if image.startswith("//"):
        image = "https:" + image
    thumb = str((site.get("thumb") or {}).get("url") or "")
    if thumb.startswith("//"):
        thumb = "https:" + thumb
    url, title = promote_mirror(url, title)
    return Candidate(
        engine=engine,
        url=url,
        title=title,
        source=str(site.get("domain") or ""),
        image_url=image or thumb,
        fallback_image=thumb if image else "",
        note="原图比对" if image else ("缩略图比对" if thumb else ""),
    ).finalize()


# ---------------------------------------------------------------------------
# 百度
# ---------------------------------------------------------------------------


class BaiduEngine:
    """百度以图搜图：上传拿结果页地址，再解析页面里的 window.cardData。"""

    name = "baidu"

    def __init__(self, proxy: ProxySpec = "", timeout: float = 30.0) -> None:
        self.proxy = proxy
        self.timeout = timeout

    def search(self, raw: bytes, image_url: str = "", stream_id: str = "") -> list[Candidate]:
        session = make_session(self.proxy, headers={"Acs-Token": ""})
        try:
            upload = session.post(
                BAIDU_UPLOAD,
                data={"from": "pc"},
                files={"image": ("image.jpg", raw, "image/jpeg")},
                timeout=_timeout(self.timeout),
            )
            payload = json_or_raise(upload, "百度")
            data_url = ((payload.get("data") or {}).get("url") or "").strip()
            if not data_url:
                raise EngineError("百度未返回结果页地址")

            page = session.get(data_url, timeout=_timeout(self.timeout))
            if page.status_code != 200:
                raise EngineError(f"百度结果页返回 HTTP {page.status_code}")

            candidates: list[Candidate] = []
            detail_url = ""
            for card in extract_card_data(page.text):
                card_name = str(card.get("cardName") or "")
                template = card.get("tplData") or {}
                if card_name == "noresult":
                    return []
                if card_name == "same":
                    for item in template.get("list") or []:
                        candidate = to_baidu_candidate(item, self.name)
                        if candidate:
                            candidate.note = "精确匹配"
                            candidates.append(candidate)
                elif card_name == "simipic":
                    detail_url = str(template.get("firstUrl") or "")

            if detail_url:
                detail = session.get(detail_url, timeout=_timeout(self.timeout))
                if detail.status_code == 200:
                    try:
                        detail_data = detail.json()
                    except Exception:  # noqa: BLE001
                        detail_data = {}
                    for item in ((detail_data.get("data") or {}).get("list") or []):
                        candidate = to_baidu_candidate(item, self.name)
                        if candidate:
                            candidates.append(candidate)
            return candidates
        except EngineError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise EngineError(f"{type(exc).__name__}: {str(exc)[:160]}") from exc
        finally:
            session.close()


def extract_card_data(page: str) -> list[dict]:
    """从百度结果页里取出 window.cardData 数组。"""
    index = page.find("window.cardData")
    if index < 0:
        return []
    start = page.find("[", index)
    if start < 0:
        return []
    try:
        data, _ = json.JSONDecoder().raw_decode(page[start:])
        return data if isinstance(data, list) else []
    except Exception:  # noqa: BLE001
        return []


def to_baidu_candidate(item: dict, engine: str) -> Candidate | None:
    url = clean_url(str(item.get("url") or item.get("fromUrl") or ""))
    title = item.get("title")
    if isinstance(title, list):
        title = title[0] if title else ""
    title = str(title or "")
    image = str(item.get("image_src") or item.get("thumbUrl") or "")
    if not url:
        return None
    return Candidate(
        engine=engine,
        url=url,
        title=title,
        image_url=image,
    ).finalize()


# ---------------------------------------------------------------------------
# SauceNAO
# ---------------------------------------------------------------------------


def group_listed(groups: list[str], stream_id: str, group_id: str) -> bool:
    """名单里可以写群号，也可以写会话 ID，两种都认（`g` 前缀自动忽略）。"""

    def norm(value: str) -> str:
        return str(value).strip().lstrip("g")

    wanted = {norm(item) for item in groups if str(item).strip()}
    if not wanted:
        return False
    candidates = [group_id, stream_id, stream_id.lstrip("g")]
    return any(value and norm(value) in wanted for value in candidates)


def resolve_saucenao_db(
    *,
    db_full: str,
    db_strict: str,
    policy_enabled: bool,
    invert: bool,
    groups: list[str],
    stream_id: str,
    group_id: str,
) -> str:
    """按群决定 SauceNAO 用哪个库。

    关闭名单策略时一律走全量；打开后默认「名单上的群全量、其他群收紧」，
    invert 反转为「名单上的群收紧、其他群全量」。名单为空时视为所有人
    都在名单外，即全部收紧（invert 时全部全量）。
    """
    if not policy_enabled:
        return db_full
    listed = group_listed(groups, stream_id, group_id)
    if invert:
        return db_strict if listed else db_full
    return db_full if listed else db_strict


class SauceNaoEngine:
    """SauceNAO 自带相似度，直接采用，不再做指纹比对。"""

    name = "saucenao"

    def __init__(
        self,
        pool: KeyPool,
        proxy: ProxySpec = "",
        timeout: float = 30.0,
        min_similarity: float = 75.0,
        db_full: str = "999",
        db_strict: str = "5,6,21,24",
        policy_enabled: bool = False,
        invert: bool = False,
        groups: list[str] | None = None,
        group_of: Callable[[str], str] | None = None,
    ) -> None:
        self.pool = pool
        self.proxy = proxy
        self.timeout = timeout
        self.min_similarity = min_similarity
        self.db_full = db_full
        self.db_strict = db_strict
        self.policy_enabled = policy_enabled
        self.invert = invert
        self.groups = list(groups or [])
        self.group_of = group_of

    def _db_for(self, stream_id: str) -> str:
        group_id = ""
        if self.group_of is not None and stream_id:
            try:
                group_id = str(self.group_of(stream_id) or "")
            except Exception:  # noqa: BLE001 - 查不到就按名单外处理
                group_id = ""
        return resolve_saucenao_db(
            db_full=self.db_full,
            db_strict=self.db_strict,
            policy_enabled=self.policy_enabled,
            invert=self.invert,
            groups=self.groups,
            stream_id=stream_id,
            group_id=group_id,
        )

    def _routes(self) -> list[str]:
        """先走配置的代理，失败再试直连（"" 表示直连）。

        代理到 saucenao.com 会偶发 TLS 握手失败（s-20261114-1958-d6b0：同一时段
        别的单都正常，这一单直接 SSLError），换条线路通常就过了，比原地等一次
        冷却划算——SauceNAO 是命中率最高的一条线之一，不该因为一次握手丢掉。
        """
        routes: list[str] = []
        for route in proxy_routes(self.proxy) + [""]:
            if route not in routes:
                routes.append(route)
        return routes

    def search(self, raw: bytes, image_url: str = "", stream_id: str = "") -> list[Candidate]:
        key = self.pool.acquire()
        if key is None:
            if self.pool.keys:
                raise EngineError("SauceNAO key 全部冷却中")
            raise EngineError("未配置 SauceNAO API key（匿名接口已不开放）")

        data = {"output_type": "2", "db": self._db_for(stream_id), "numres": "8", "minsim": "30"}
        if key:
            data["api_key"] = key

        payload: dict[str, Any] | None = None
        failures: list[str] = []
        for route in self._routes():
            route_name = "代理" if route else "直连"
            session = make_session(route)
            try:
                resp = session.post(
                    SAUCENAO_ENDPOINT,
                    data=data,
                    files={"file": ("image.jpg", raw, "image/jpeg")},
                    timeout=_timeout(self.timeout),
                )
                if is_auth_failure(resp.status_code):
                    if key:
                        self.pool.mark_failure(key)
                    raise EngineError(f"SauceNAO 返回 HTTP {resp.status_code}")
                payload = json_or_raise(resp, "SauceNAO")
                header = payload.get("header") or {}
                if header.get("status") not in (None, 0, "0"):
                    message = str(header.get("message") or "未知错误")[:160]
                    if key:
                        self.pool.mark_failure(key)
                    raise EngineError(message)
                break
            except EngineError:
                # key 有问题、服务端明确报错：换线路也没用，别白试。
                raise
            except Exception as exc:  # noqa: BLE001
                # 网络层失败（TLS、连接、超时、非 JSON）：换下一条线路。
                failures.append(f"{route_name}{type(exc).__name__}")
                continue
            finally:
                session.close()
        if payload is None:
            raise EngineError(_attempt_summary(failures) or "SauceNAO 无响应")

        if key:
            self.pool.mark_success(key)

        candidates: list[Candidate] = []
        for item in payload.get("results") or []:
            header_item = item.get("header") or {}
            detail = item.get("data") or {}
            try:
                similarity = round(float(header_item.get("similarity") or 0), 1)
            except (TypeError, ValueError):
                similarity = 0.0
            urls = detail.get("ext_urls") or []
            # booru 条目常把原帖写在 `source` 里（pixiv 作品页、作者主页），而
            # `ext_urls[0]` 只是它在索引站的那一页。537d 那单 gelbooru 的返回里
            # 没有 source，取到的就是索引页；有 source 的时候要顺着它追到原帖，
            # 否则等于把作者的地址丢在原地。source 是纯文本（作品名之类）时不能
            # 当地址用，只能像原来那样当标题。
            source = str(detail.get("source") or "").strip()
            source_link = (
                clean_url(source) if source.lower().startswith(("http://", "https://")) else ""
            )
            url = source_link or (clean_url(str(urls[0])) if urls else "")
            if not url:
                continue
            title = str(detail.get("title") or ("" if source_link else source))

            thumb = str(header_item.get("thumbnail") or "")
            handle = str(detail.get("twitter_user_handle") or "")
            name = str(detail.get("author_name") or detail.get("member_name") or detail.get("creator") or "")
            candidate = Candidate(
                engine=self.name,
                url=url,
                title=title,
                image_url=thumb,
                similarity=similarity,
                status="match" if similarity >= self.min_similarity else "suspect",
                name=name,
                handle=("@" + handle) if handle and not handle.startswith("@") else handle,
            ).finalize()
            if candidate.status == "match":
                candidate.distance = None
                candidate.note = f"相似度 {similarity:g}%"
            else:
                candidate.note = f"相似度偏低 {similarity:g}%"
            candidates.append(candidate)
        return candidates


# ---------------------------------------------------------------------------
# AI 生成检测（Sightengine）
# ---------------------------------------------------------------------------


def detect_ai(
    raw: bytes,
    pool: KeyPool,
    proxy: ProxySpec = "",
    timeout: float = 25.0,
) -> dict:
    """返回 {"ok": bool, "score": float|None, "error": str}。

    免费档单次 genai 调用计 5 个 op，因此只在低置信分支调用。
    """
    key = pool.acquire()
    if not key:
        return {"ok": False, "score": None, "error": "未配置 Sightengine 密钥或全部冷却中"}
    api_user, _, api_secret = key.partition(":")

    session = make_session(proxy)
    try:
        resp = session.post(
            SIGHTENGINE_ENDPOINT,
            data={"models": "genai", "api_user": api_user, "api_secret": api_secret},
            files={"media": ("upload.jpg", raw, "image/jpeg")},
            timeout=_timeout(timeout),
        )
        if is_auth_failure(resp.status_code):
            pool.mark_failure(key)
            return {"ok": False, "score": None, "error": f"HTTP {resp.status_code}"}
        payload = json_or_raise(resp, "Sightengine")
        if payload.get("status") != "success":
            error = payload.get("error") or {}
            pool.mark_failure(key)
            return {
                "ok": False,
                "score": None,
                "error": f"{error.get('message', '未知错误')} (code {error.get('code')})",
            }
    except Exception as exc:  # noqa: BLE001
        pool.mark_failure(key, cooldown_seconds=120)
        return {"ok": False, "score": None, "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
    finally:
        session.close()

    pool.mark_success(key)
    score = (payload.get("type") or {}).get("ai_generated")
    return {"ok": True, "score": score, "error": ""}


# ---------------------------------------------------------------------------
# 候选图下载与指纹比对
# ---------------------------------------------------------------------------


REFERENCE_MAX_DISTANCE = 12
"""没找到出处时，参考图最多允许差这么多位。

超过这条线就不是同一张了：s-20261112-2026-2504 给了张距离 27 的同款球衣，
群里只能补一句「不是同一张」，看着像插件认错了人。宁可不配图。
"""


def reference_candidates(
    best: Candidate | None,
    ordered: list[Candidate],
    picked: list[str] | tuple[str, ...] = (),
    max_distance: int | None = None,
) -> list[Candidate]:
    """挑参考图时的候选顺序。

    没有 best 时，视觉方案挑中的候选排在最前——模型说「同一个人、同款衣服」的那张，
    比一条指纹距离更小、但模型没认过的图更有对照价值；其次按距离从近到远排。
    头像命中的一律跳掉：那是账号头像，距离常常是 0，拿来当参考图会写成
    「距离 0，不是同一张」这种自相矛盾的话，页面里还看不到它。

    ``max_distance`` 只在「没找到」时传：距离超线、或者根本没算出距离的候选
    一律不进参考图——没算出距离的图连「像不像」都说不清，配出来只会误导。
    """
    if best is not None:
        return [best, *ordered]
    picks = set(picked or ())
    pool = [item for item in ordered if not is_avatar_hit(item)]
    if max_distance is not None:
        pool = [
            item
            for item in pool
            if item.distance is not None and int(item.distance) <= max_distance
        ]
    return sorted(
        pool,
        key=lambda item: (
            0 if item.image_url and item.image_url in picks else 1,
            item.distance is None,
            item.distance if item.distance is not None else 999,
        ),
    )


def verify_candidate(
    candidate: Candidate,
    target_hash: int | None,
    threshold: int,
    proxy: ProxySpec = "",
    timeout: float = 12.0,
    allow_nets: tuple = (),
    target_ratio: float | None = None,
) -> Candidate:
    """下载候选图并比对指纹，就地更新 status / distance。

    - 距离 ≤ threshold：match
    - threshold < 距离 ≤ threshold + 6：suspect（可能是裁剪或拼图）
    - 其余：mismatch
    - 下载失败或没有图片地址：保持 unverified

    ``allow_nets`` 是额外放行的地址段（fake-ip 场景），原样透传给下载层。
    ``target_ratio`` 是原图的宽高比：给了就按它把候选裁一刀再比（同一张图被
    裁掉一截时，原样距离能到 30 上下，裁完就对上了），距离取两者里近的那个。
    """
    if candidate.status in {"match", "suspect"} and candidate.similarity is not None:
        return candidate
    if target_hash is None or not candidate.image_url:
        candidate.status = "unverified"
        return candidate

    # Instagram / Facebook 的候选图常是 Google 索引到的「爬虫占位」地址，取回来
    # 是登录页 HTML。Instagram 能按短码换成真图直链，其余平台老实说取不到，
    # 不要留一条含糊的「无法解码」让人以为是偶发失败。
    if is_crawler_placeholder(candidate.image_url):
        rescued = rescue_image_url(candidate.url, candidate.image_url)
        if rescued:
            candidate.image_url = rescued
        else:
            candidate.status = "unverified"
            candidate.note = f"{candidate.platform or '该平台'}要登录才给图，取不到"
            return candidate

    from .hashing import measure

    try:
        raw = download_image_multi(
            candidate.image_url, proxy, timeout=timeout, allow_nets=allow_nets
        )
    except HttpError as exc:
        if candidate.fallback_image:
            try:
                raw = download_image_multi(
                    candidate.fallback_image, proxy, timeout=timeout, allow_nets=allow_nets
                )
            except HttpError:
                candidate.status = "unverified"
                candidate.note = f"候选图下载失败：{str(exc)[:60]}"
                return candidate
        else:
            candidate.status = "unverified"
            candidate.note = f"候选图下载失败：{str(exc)[:60]}"
            return candidate

    measured = measure(raw, target_hash, target_ratio)
    if measured is None:
        candidate.status = "unverified"
        candidate.note = "候选图无法解码"
        return candidate

    distance, cropped = measured
    candidate.distance = distance
    # 距离是靠「按原图长宽比裁一刀」才拉近的，说明候选是同一张图但被裁过一截。
    # 摊开写进说明：这条能当结论，但它不是原样的那张图，别让人以为距离本该是 0。
    crop_note = "，按裁剪比对" if cropped else ""
    # 头像要按地址判，跟距离无关：距离 22 的「同一个人头像」照样不是帖子，
    # 视觉复核把它当命中只会让人点进主页对不上图。
    candidate.avatar = is_avatar_image(candidate.image_url)
    # X 的主页、转发/点赞/回复列表页上出现的图，发布者是别人。指纹对上只能说明
    # 「这张图在这一页里出现过」，不能说明是这个号的帖子，所以不能当原帖发出去。
    page_kind = x_page_kind(candidate.url)
    listing = listing_page_kind(candidate.url, candidate.title or candidate.name)
    if distance <= threshold and candidate.avatar:
        # 头像对上只说明「这张图被这个账号拿去当头像」：页面本身往往不显示它，
        # 点进去看不到图，也不能当原帖出处。名字多半是站点标题，一并清掉。
        candidate.status = "suspect"
        candidate.note = f"{AVATAR_NOTE}（指纹距离 {distance}），不是帖子原图"
        candidate.name = ""
        candidate.handle = ""
    elif distance <= threshold and page_kind and page_kind != "post":
        label = X_PAGE_LABELS.get(page_kind, "页面")
        candidate.status = "suspect"
        candidate.note = f"指纹一致（距离 {distance}{crop_note}），但这是 X 的{label}，不是哪条帖子"
    elif distance <= threshold and listing:
        # 列表页上那张是缩略图，点进去是整页图片列表，找不到对应那一篇。
        candidate.status = "suspect"
        candidate.note = f"指纹一致（距离 {distance}{crop_note}），但这是{listing}，不是具体帖子"
    elif distance <= threshold:
        candidate.status = "match"
        candidate.note = f"指纹一致（距离 {distance}{crop_note}）"
    elif distance <= threshold + 6:
        candidate.status = "suspect"
        candidate.note = f"疑似同图（距离 {distance}{crop_note}，可能被裁剪）"
    else:
        candidate.status = "mismatch"
        candidate.note = f"指纹不符（距离 {distance}）"
    return candidate


# ---------------------------------------------------------------------------
# IQDB
# ---------------------------------------------------------------------------

# IQDB：老牌二次元图库反查，索引 danbooru / gelbooru / konachan / yande.re / zerochan
# 这一系 booru，免 key、无鉴权、返回 HTML。2026-12-11 实测：POST 表单字段名就是
# `file`，单次 27~37 秒；真人图 16 条相似度最高只有 50%（全是噪声），插画才有效。
# 它在这套插件里的位置是「照片路线里的插画兜底」——SauceNAO 没到 75% 时，这图其实
# 可能只是插画，靠它把「当真人查」这条错路标出来。命中的链接全是 booru，按既有口径
# 只当线索，不改路线判定（它对真人图也能给 50%，拿来切路线会把真人单带偏）。
IQDB_URL = "https://iqdb.org/"
_IQDB_BLOCK_RE = re.compile(r"<table\b[\s\S]*?</table>", re.I)
_IQDB_SIM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*similarity", re.I)
_IQDB_LINK_RE = re.compile(
    r"<td[^>]*class=['\"]image['\"][^>]*>\s*<a\s+href=[\"']([^\"']+)[\"']", re.I
)
_IQDB_THUMB_RE = re.compile(r"<img\s+[^>]*src=['\"]([^'\"]+)['\"]", re.I)
_IQDB_SITE_RE = re.compile(
    r"class=['\"]service-icon['\"][^>]*>\s*([^<]{1,40}?)\s*</td>", re.I
)
_IQDB_TAGS_RE = re.compile(r"(?:title|alt)=[\"']([^\"']{1,200})[\"']", re.I)


def parse_iqdb_results(page: str, *, min_similarity: float = 70.0) -> list[Candidate]:
    """把 IQDB 的结果页拆成候选。

    每个结果是独立的一张 `<table>`：`<td class='image'><a href=…>` 给原站链接，
    `<td class='service-icon'>Zerochan</td>` 给站点名，`<td>50% similarity</td>`
    给相似度。**「No relevant matches」和「Possible match」会同时出现**（实测同一页
    1 个 No relevant + 4 个 Possible），所以空结果只能按「一条 similarity 都没解析到」
    判，不能按那句话判——照那句判会把整块结果吞掉。
    """
    found: list[Candidate] = []
    for block in _IQDB_BLOCK_RE.findall(page or ""):
        sim = _IQDB_SIM_RE.search(block)
        link = _IQDB_LINK_RE.search(block)
        if not sim or not link:
            continue
        try:
            similarity = float(sim.group(1))
        except ValueError:
            continue
        if similarity < min_similarity:
            continue
        url = link.group(1).strip()
        if url.startswith("//"):
            url = "https:" + url
        if not url.startswith(("http://", "https://")):
            continue
        thumb = _IQDB_THUMB_RE.search(block)
        image = thumb.group(1).strip() if thumb else ""
        if image.startswith("//"):
            image = "https:" + image
        elif image.startswith("/"):
            image = "https://iqdb.org" + image
        site = _IQDB_SITE_RE.search(block)
        title = (site.group(1) if site else "").strip()
        if not title:
            tags = _IQDB_TAGS_RE.search(block)
            title = (tags.group(1) if tags else "").strip()
        found.append(
            Candidate(
                engine="iqdb",
                url=url,
                title=title,
                image_url=image,
                similarity=similarity,
                note=f"IQDB 相似度 {similarity:g}%（booru 库命中，只当线索）",
            ).finalize()
        )
    return found


class IqdbEngine:
    """IQDB 二次元图库反查：免 key、返回 HTML、慢。"""

    name = "iqdb"
    # 它自己就要跑半分钟。以前按 engine_timeout 的 0.6 折成 35 秒，结果连着三单
    # 全被外层砍掉（TimeoutError、0 条）。现在自带时限，不再跟 engine_timeout 挂钩：
    # deadline_seconds 交给 ``_engine_deadline`` 优先采用，timeout 同时是 HTTP 读超时。
    deadline_factor = 1

    def __init__(
        self,
        proxy: ProxySpec = "",
        timeout: float = 75.0,
        min_similarity: float = 70.0,
    ) -> None:
        self.proxy = proxy
        self.timeout = timeout
        # 外层总时限比 HTTP 超时多 5 秒，留出解析与线程收尾。
        self.deadline_seconds = float(timeout) + 5.0
        self.min_similarity = float(min_similarity)

    def search(self, raw: bytes, image_url: str = "", stream_id: str = "") -> list[Candidate]:
        session = make_session(self.proxy)
        try:
            upload = session.post(
                IQDB_URL,
                files={"file": ("image.png", raw, "image/png")},
                timeout=_timeout(self.timeout),
            )
            if upload.status_code != 200:
                raise EngineError(f"IQDB 返回 HTTP {upload.status_code}")
            return parse_iqdb_results(upload.text, min_similarity=self.min_similarity)
        except EngineError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise EngineError(f"{type(exc).__name__}: {str(exc)[:160]}") from exc
        finally:
            session.close()
