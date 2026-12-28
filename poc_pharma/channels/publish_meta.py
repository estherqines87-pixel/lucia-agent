"""Facebook 主页 / Instagram / Threads 官方接口自动发布。

publish_approval 批准执行时按平台调这里（ADAPTER_FUNCS 登记进 publish_approval.ADAPTERS）。**绝不绕过审批**：
只有「老板确认过、内容指纹没变、正在发布中」的草稿会走到这里；本模块再做四道自查才真调平台：
  1. 渠道连了吗（本机有这个平台的发布授权、解得开）——没连 = 不调用，结果写「未连接，可下载素材包手动发布」；
  2. 发布安全闸再过一遍（publish_guard.check_draft）；没通过 = 不发；
  3. auto_publish_ok 为真才自动发（审查员不可用 = 不自动发，留给人手动发，审批通知里写明；审查员只是给了措辞建议、老板已在预览里确认 = 照发）；
  4. 幂等：同一条草稿 × 同一平台 × 同一份「这个平台会露出的内容」（platform_fingerprint·不含平台列表与别家选项），
     发出去过就直接回上次的帖子编号；上次开始了没结束（结果未知）= 不再发（发帖绝不重复，与 publish_approval 的
     执行打标是两道独立防线）。

各平台调用流程与官方依据（查·以官方文档为准）：
  · 纯文字/链接：POST /{page}/feed（message、link）
  · 图片：POST /{page}/photos（multipart 直接传文件·caption）；多图=每张 published=false 先传
  · 竖版 3~90 秒视频 → Reels
  · 其它视频：不需要公网地址。**
  · 先查当日额度 GET /{ig}/content_publishing_limit?fields=config,quota_usage（实时查·不写死）
  · 单图：POST /{ig}/media image_url=公网地址（**只收 JPEG**→本机先转码）→ 轮询 status_code → POST /{ig}/media_publish
  · 单个视频 → Reels：POST /{ig}/media media_type=REELS upload_type=resumable → POST rupload.facebook.com/ig-api-upload/
    {版本}/{容器}（直接传二进制）→ 轮询 status_code 到 FINISHED → media_publish
  · 轮播（2~10）：每项 is_carousel_item=true 建子容器（图片 image_url / 视频 media_type=VIDEO+video_url）→
    media_type=CAROUSEL + children → 轮询 → media_publish
  · 容器状态官方建议「每分钟查一次、最多查 5 分钟」：EXPIRED/ERROR/FINISHED/IN_PROGRESS/PUBLISHED
- Threads（Threads 用户令牌·graph.threads.net/v1.0）https://developers.facebook.com/documentation/threads/posts.md
  · 先查额度 GET /{uid}/threads_publishing_limit?fields=quota_usage,config（官方：每 24 小时 250 帖）
  · 文字（≤500 字·表情按 UTF-8 字节数计）/ 图片（JPEG/PNG）/ 视频 / 轮播（2~20）：POST /{uid}/threads 建容器 →
    轮询 GET /{容器}?fields=status,error_message 到 FINISHED（官方建议发布前平均等 30 秒）→ POST /{uid}/threads_publish
  · 媒体要公网地址 → channels/publish_media（本机签名地址优先·没有公网地址走中央临时中转）

令牌只放请求头（Authorization），绝不进 URL、日志、结果；错误码 → 人话来自 diagnose 固定表；
网络/限流对「建容器、查状态、传文件」这类可重复的步骤自动重试，**真正发布的那一步绝不自动重试**
（发布请求发出去后没收到回应 = 结果未知 → 不再试、请人到平台核对）。
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import math
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

from poc_pharma.channels import base, creds, diagnose, meta
from poc_pharma.channels.publish_media import MediaSession
from poc_pharma.shared import platform_rules

PLATFORMS: tuple[str, ...] = ("facebook", "instagram", "threads")
CRED_KEY: dict[str, str] = {"facebook": "fb_publish", "instagram": "ig_publish", "threads": "threads_publish"}
THREADS_GRAPH = "https://graph.threads.net"
THREADS_VERSION = "v1.0"
RUPLOAD_HOST = "rupload.facebook.com"
GRAPH_VIDEO_HOST = "https://graph-video.facebook.com"

# 字数 / 话题 / 素材数量 / 视频格式·大小·时长的上限全在 shared.platform_rules 规则表（内容中心、提交审批、这里同一份）；
# 发布前用 _rule_gate() 按规则表自查，这里不再另写数值。下面只留「怎么发」的路由参数：
FB_REELS_MIN_S, FB_REELS_MAX_S = 3.0, 90.0                          # Facebook 竖版 3~90 秒走 Reels（官方），其余走主页视频
INFLIGHT_TTL = 6 * 3600
DONE_TTL = 90 * 86400
POLL_WAITS: tuple[float, ...] = (3, 5, 10, 15, 30, 30, 60, 60, 60, 60)   # ≈5.5 分钟（官方：最多查 5 分钟）
RETRY_WAITS: tuple[float, ...] = (2, 6)

# 前端「自动发布状态」显示名（英/马译文在 i18n 词典·test_publish_meta_1018 锁）
STATE_LABELS: dict[str, str] = {"auto": "自动发布可用", "coming_soon": "即将开放", "not_connected": "未连接"}
PLATFORM_NAMES: dict[str, str] = {"facebook": "Facebook 主页", "instagram": "Instagram", "threads": "Threads"}


async def _sleep(seconds: float) -> None:
    """可替换的等待（单测换成立即返回）。"""
    await asyncio.sleep(seconds)


# ── 失败 ─────────────────────────────────────────────────────────────────
class PublishFailedError(Exception):
    """一次发布没成：diag=人话诊断；ambiguous=结果未知（发布请求发出去了但没收到回应）。"""

    def __init__(self, diag: dict[str, Any], *, ambiguous: bool = False) -> None:
        super().__init__(diag.get("kind", "other"))
        self.diag, self.ambiguous = diag, ambiguous


def _fail(platform: str, step: str, kind: str) -> PublishFailedError:
    return PublishFailedError(diagnose.publish_diagnose(platform, step, reason=kind))


def _result_fail(diag: dict[str, Any]) -> dict[str, Any]:
    return {"ok": False, "error": diag["title"], "next": diag["next"], "kind": diag["kind"],
            "code": diag.get("code") or "", **({"note": str(diag["note"])} if diag.get("note") else {})}


def _result_manual(platform: str, kind: str) -> dict[str, Any]:
    d = diagnose.publish_diagnose(platform, "gate", reason=kind)
    return {"ok": False, "manual": True, "error": d["title"], "next": d["next"], "kind": d["kind"]}


# ── HTTP（令牌只放请求头）────────────────────────────────────────────────
async def _req(method: str, url: str, *, token: str, auth: str = "Bearer", params: dict[str, Any] | None = None,
               json_body: dict[str, Any] | None = None, data: dict[str, Any] | None = None,
               files: dict[str, Any] | None = None, content: Any = None, headers: dict[str, str] | None = None,
               timeout: float = 60.0) -> tuple[int, dict[str, Any]]:
    h = {"Authorization": f"{auth} {token}", **(headers or {})}
    try:
        async with base.http_client(timeout=timeout) as c:
            r = await c.request(method, url, params=params, json=json_body, data=data, files=files,
                                content=content, headers=h)
            try:
                body = r.json() or {}
            except ValueError:
                body = {}
            return r.status_code, body if isinstance(body, dict) else {}
    except Exception as exc:  # noqa: BLE001 - 只打类型名（异常文本可能带 URL）
        print(f"[publish] 平台请求失败: {type(exc).__name__}")
        return 0, {}


def _rejected(status: int, body: dict[str, Any], kind: str) -> bool:
    """发布那一步的失败是不是「平台明确拒绝、没发出去」：诊断类别属于明确拒绝（内容/素材/额度/授权/限流…），
    或 Graph 参数校验错误（4xx + code 100·不是临时错误）。其余（临时错误/认不出）= 结果未知。"""
    if diagnose.publish_rejected(kind):
        return True
    e0 = body.get("error")
    err: dict[str, Any] = e0 if isinstance(e0, dict) else {}
    return 400 <= int(status or 0) < 500 and str(err.get("code")) == "100" and err.get("is_transient") is not True


async def _call(run: _Run, step: str, method: str, url: str, *, publish: bool = False,
                content_factory: Callable[[], Any] | None = None, attempts: int = 3,
                **kw: Any) -> dict[str, Any]:
    """一次平台调用。成功 → 响应体；失败 → PublishFailedError。

    可重复的步骤（建容器/查状态/传文件）：网络或限流自动重试（最多 3 次）；
    发布那一步（publish=True）：绝不重试——没收到回应或平台 5xx = 结果未知（ambiguous）。"""
    n = 1 if publish else max(1, attempts)
    for i in range(n):
        if content_factory is not None:
            kw["content"] = content_factory()
        st, body = await _req(method, url, token=run.token, **kw)
        if 200 <= st < 300 and not isinstance(body.get("error"), dict):
            return body
        if publish:
            # 发布那一步：只有平台明确拒绝（内容/素材/额度/授权等）才算没发出去；「临时错误」（Graph code 1/2、
            # is_transient）、5xx、没回应、认不出的错误 → 结果未知（帖子可能已经建好了·保留占位·绝不重试）
            diag = diagnose.publish_diagnose(run.platform, step, st, body) if st else {}
            if st == 0 or st >= 500 or not _rejected(st, body, str(diag.get("kind") or "")):
                raise PublishFailedError(diagnose.publish_diagnose(run.platform, step, reason="result_unknown"),
                                         ambiguous=True)
            raise PublishFailedError(diag)
        if diagnose.retryable(st, body) and i + 1 < n:
            await _sleep(RETRY_WAITS[min(i, len(RETRY_WAITS) - 1)])
            continue
        raise PublishFailedError(diagnose.publish_diagnose(run.platform, step, st, body))
    raise PublishFailedError(diagnose.publish_diagnose(run.platform, step, reason="network"))   # pragma: no cover


async def _file_chunks(path: Path) -> AsyncIterator[bytes]:
    with path.open("rb") as fh:
        while True:
            chunk = await asyncio.to_thread(fh.read, 1024 * 1024)
            if not chunk:
                break
            yield chunk


def _rupload_url(given: Any, fallback: str) -> str:
    """平台回的上传地址只认 https://rupload.facebook.com（防被喂别的主机把令牌发出去）。"""
    s = str(given or "")
    return s if base.host_allowed(s, (RUPLOAD_HOST,)) and s.startswith(f"https://{RUPLOAD_HOST}/") else fallback


# ── 一次发布的上下文（幂等记录）──────────────────────────────────────────
_LOCAL_CLAIMS: dict[str, float] = {}


async def _claim(key: str) -> bool:
    try:
        r = await base.redis()
        return bool(await r.set(key, "1", nx=True, ex=INFLIGHT_TTL))
    except Exception:  # noqa: BLE001 - Redis 不通：本进程内占位（main 单进程；publish_approval 执行打标是另一道）
        now = time.time()
        if _LOCAL_CLAIMS.get(key, 0) > now:
            return False
        _LOCAL_CLAIMS[key] = now + INFLIGHT_TTL
        return True


async def _unclaim(key: str) -> None:
    _LOCAL_CLAIMS.pop(key, None)
    try:
        r = await base.redis()
        await r.delete(key)
    except Exception:  # noqa: BLE001
        pass


def platform_fingerprint(draft: dict[str, Any], platform: str) -> str:
    """幂等键用的「这个平台会露出的内容」指纹：类型/标题/正文/话题/素材/成片 + **该平台自己的**选项。不含平台列表、不含别家平
    台的选项——去掉 TikTok、老板当场改 TikTok 选项，Facebook 这边的键不变，「发过就回原帖」「结果未知占位 6 小时」照样
    生效，不会重发。"""
    from poc_pharma.shared.content_jobs import video_for
    v = draft.get("video") or {}
    opts = draft.get("platform_opts")
    # 成片 = 这个平台要发的那一版（按平台各出一版时各平台的文件不同；没分版本时就是主版本·与以前逐字节相同）
    mine = video_for(draft, platform) if draft.get("kind") == "video" and v.get("mp4") else {}
    canon = {
        "kind": draft.get("kind") or "post",
        "title": draft.get("title") or "",
        "body": draft.get("body") or "",
        "hashtags": list(draft.get("hashtags") or []),
        "media": [str(m.get("sha256") or m.get("id") or "") for m in (draft.get("media") or []) if isinstance(m, dict)],
        "video": {"spec": v.get("spec") or {}, "mp4": mine.get("mp4_sha256") or v.get("mp4_sha256") or "",
                  "cover": v.get("cover_sha256") or ""},
        "opts": (opts.get(platform) if isinstance(opts, dict) else None) or {},
    }
    raw = json.dumps(canon, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def run_key(platform: str, draft: dict[str, Any]) -> str:
    return f"pubmeta:{int(draft['eid'])}:{int(draft['id'])}:{platform}:{platform_fingerprint(draft, platform)[:24]}"


async def done_record(platform: str, draft: dict[str, Any]) -> dict[str, Any] | None:
    """这条草稿（当前内容）在这个平台发出去过的记录（帖子编号/链接）；没有/读不到 → None。不调平台。
    执行中途重启后的恢复用：还标着「发布中」的平台先查这里，发出去了就标已发布，查不到才按结果未知处理。"""
    try:
        raw = await base.kv_get(f"{run_key(platform, draft)}:done")
        rec = json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None
    return rec if isinstance(rec, dict) else None


class _Run:
    def __init__(self, platform: str, draft: dict[str, Any], token: str, assets: dict[str, Any]) -> None:
        self.platform, self.draft, self.token, self.assets = platform, draft, token, assets
        self.eid, self.did = int(draft["eid"]), int(draft["id"])
        self.key = run_key(platform, draft)
        self.sent = False          # 发布请求已经发出（之后的任何意外都按「结果未知」处理）
        self.result: dict[str, Any] = {}

    async def published(self, post_id: str, link: str = "") -> None:
        """平台回了帖子编号：**先**记下来（之后取链接失败也不会再发一次）。"""
        self.result = {"post_id": str(post_id), "link": link, "at": _now(), "platform": self.platform}
        await base.kv_set(f"{self.key}:done", json.dumps(self.result, ensure_ascii=False), DONE_TTL)


def _now() -> str:
    from datetime import UTC, datetime
    return datetime.now(UTC).isoformat(timespec="seconds")


# ── 素材与正文 ───────────────────────────────────────────────────────────
def caption(draft: dict[str, Any]) -> str:
    """对外正文 = 标题 + 正文 + 话题（与手机素材包 caption.txt 同口径·这些文字审批前都过了安全闸）。
    实现在 shared.platform_rules（内容中心的字数判定用的是同一段文字）。"""
    return platform_rules.caption(draft)


threads_len = platform_rules.threads_len      # Threads 字数口径（表情按 UTF-8 字节）·与规则表同一份


def _first_link(text: str) -> str:
    m = platform_rules.LINK_RE.search(text or "")
    return m.group(0) if m else ""


def _rule_gate(platform: str, draft: dict[str, Any], items: list[dict[str, Any]]) -> None:
    """发布前按规则表自查（与内容中心草稿视图、提交审批同一份规则·文件大小/格式按真实文件算）：
    第一条没满足的官方硬性要求 → PublishFailedError（不调平台）；结果里 note 带具体是哪一条（人话）。"""
    hit = platform_rules.first_block(platform, platform_rules.facts_from_items(draft, items, platform))
    if hit is None:
        return
    step = "caption" if hit["kind"] == "text_too_long" else "media"
    diag = dict(diagnose.publish_diagnose(platform, step, reason=str(hit["kind"])))
    diag["note"] = platform_rules.problem_text(platform, platform_rules.RULES[platform]["checks"][hit["i"]], "block")
    raise PublishFailedError(diag)


def media_items(draft: dict[str, Any], platform: str = "") -> list[dict[str, Any]]:
    """要发出去的素材：短视频=成片（**这个平台那一版**·content_jobs.video_for·宽高 = 成片真实像素）；
    图文=图片/视频素材（按顺序·音频不算）。文件找不到 → PublishFailedError。
    （FB/IG/Threads/TikTok/YouTube/B站/快手/公众号/企业微信客户朋友圈的适配器都从这里取要发的文件。）"""
    from poc_pharma.shared import content_store as cs
    from poc_pharma.shared.content_jobs import video_for
    eid, did = int(draft["eid"]), int(draft["id"])
    v = draft.get("video") or {}
    out: list[dict[str, Any]] = []
    if draft.get("kind") == "video" and v.get("mp4"):
        mine = video_for(draft, platform)
        name = str(mine.get("mp4") or "").rsplit("/", 1)[-1]
        p = cs.safe_file(eid, did, name, draft)
        if p is None:
            raise _fail(platform, "media", "media_missing")
        out.append({"kind": "video", "name": name, "path": p, "w": int(mine.get("w") or 0) or None,
                    "h": int(mine.get("h") or 0) or None, "dur": float(v.get("duration") or 0) or None,
                    "sha256": str(mine.get("mp4_sha256") or ""),
                    "fps": str(mine.get("fps") or "")})   # 本平台那一版的帧率（规则表按平台官方范围核对）
        return out
    for m in draft.get("media") or []:
        if not isinstance(m, dict) or m.get("kind") not in ("image", "video"):
            continue
        p = cs.safe_file(eid, did, str(m.get("name") or ""), draft)
        if p is None:
            raise _fail(platform, "media", "media_missing")
        out.append({"kind": m["kind"], "name": str(m["name"]), "path": p, "w": m.get("w"), "h": m.get("h"),
                    "dur": float(m.get("dur") or 0) or None})
    return out


# 各平台的图片要求：(接受的格式, 最大字节, 宽度范围, 宽高比范围)
_IMG_RULES: dict[str, tuple[frozenset[str], int, tuple[int, int] | None, tuple[float, float] | None]] = {
    # Facebook：.jpeg/.bmp/.png/.gif/.tiff·10MB（graph-api/reference/page/photos）
    "facebook": (frozenset({"JPEG", "PNG", "GIF"}), 10 * 1024 * 1024, None, None),
    # Instagram：只收 JPEG·8MB·宽 320~1440·宽高比 4:5~1.91:1（ig-user/media）
    "instagram": (frozenset({"JPEG"}), 8 * 1024 * 1024, (320, 1440), (0.8, 1.91)),
    # Threads：JPEG/PNG·8MB·宽 320~1440·宽高比上限 10:1（threads/overview 媒体规格）
    "threads": (frozenset({"JPEG", "PNG"}), 8 * 1024 * 1024, (320, 1440), (0.1, 10.0)),
}


def _prep_image_sync(src: Path, platform: str) -> tuple[Path, str]:
    """一律从像素重建后再传（原图的精确 GPS / 机型 / 拍摄时间 / 注释不能跟着出系统）：符合平台要求 → 同格式重建（JPEG 质量 95
    并沿用原片色度采样·PNG 无损·GIF 逐帧，分辨率不变）；否则转成 JPEG（转正方向、去透明、比例超范围就补白边、宽度缩放、
    压到上限内）。"""
    from PIL import Image

    from poc_pharma.media_worker import heif
    from poc_pharma.shared import image_privacy as ip
    try:
        heif.register_heif_opener()       # HEIC 解码在独立的媒体解码助手进程
    except Exception:  # noqa: BLE001
        pass
    fmts, max_bytes, wrange, rrange = _IMG_RULES[platform]
    digest = hashlib.sha256(src.read_bytes()).hexdigest()[:10]
    with Image.open(src) as im:
        fmt = str(im.format or "").upper()
        w, h = im.size
        animated = bool(getattr(im, "is_animated", False))
        fits = (fmt in fmts and src.stat().st_size <= max_bytes and not (animated and platform != "facebook")
                and (wrange is None or wrange[0] <= w <= wrange[1])
                and (rrange is None or rrange[0] <= w / max(1, h) <= rrange[1]))
        if fits:
            dest = src.parent / f"pub_{digest}_{platform[:2]}.{ip.EXT[fmt]}"
            if ip.save_clean(im, dest, fmt, max_bytes=max_bytes):
                return dest, {"JPEG": "image/jpeg", "PNG": "image/png", "GIF": "image/gif"}[fmt]
            dest.unlink(missing_ok=True)      # 重建后超了大小上限（PNG / GIF 没原文件压得狠）→ 下面转 JPEG
        icc = ip.icc_of(im)
        img = ip.rebuild(im, flatten=True)
    w, h = img.size
    if rrange is not None:
        r = w / max(1, h)
        if r < rrange[0]:
            nw = math.ceil(h * rrange[0])
            canvas = Image.new("RGB", (nw, h), (255, 255, 255))
            canvas.paste(img, ((nw - w) // 2, 0))
            img = canvas
        elif r > rrange[1]:
            nh = math.ceil(w / rrange[1])
            canvas = Image.new("RGB", (w, nh), (255, 255, 255))
            canvas.paste(img, (0, (nh - h) // 2))
            img = canvas
    if wrange is not None:
        w, h = img.size
        target = min(max(w, wrange[0]), wrange[1])
        if target != w:
            img = img.resize((target, max(1, round(h * target / w))), Image.Resampling.LANCZOS)
    dest = src.parent / f"pub_{digest}_{platform[:2]}.jpg"
    if not ip.save_jpeg(img, dest, quality=90, max_bytes=max_bytes, icc=icc):
        dest.unlink(missing_ok=True)
        raise _fail(platform, "media", "media_invalid")
    return dest, "image/jpeg"


async def prep_image(run: _Run, item: dict[str, Any]) -> tuple[Path, str]:
    """转码后的文件登记进草稿（results.pub_files），签名地址端点才认它。"""
    from poc_pharma.shared import content_store as cs
    try:
        p, mime = await asyncio.to_thread(_prep_image_sync, item["path"], run.platform)
    except PublishFailedError:
        raise
    except Exception:  # noqa: BLE001 - 图片读不了（坏图/不支持的格式）
        raise _fail(run.platform, "media", "media_invalid") from None
    if p != item["path"]:
        cur = await cs._backend.get(run.eid, run.did)
        have = list(((cur or {}).get("results") or {}).get("pub_files") or [])
        if p.name not in have:
            await cs.merge_results(run.eid, run.did, {"pub_files": [*have, p.name][-60:]})
    return p, mime


def _video_mime(item: dict[str, Any]) -> str:
    ext = item["path"].suffix.lower().lstrip(".")
    return {"mp4": "video/mp4", "mov": "video/quicktime"}.get(ext, "")


_GUARD_CACHE: dict[tuple[int, int, str], tuple[float, dict[str, Any]]] = {}


@contextlib.contextmanager
def _ai_ctx(eid: int) -> Iterator[None]:
    from poc_pharma.shared.kb_tool import current_chat_id
    t = current_chat_id.set(f"dash:{int(eid)}:publish:content")
    try:
        yield
    finally:
        current_chat_id.reset(t)


async def recheck(draft: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import publish_guard
    k = (int(draft["eid"]), int(draft["id"]), str(draft.get("content_hash") or ""))
    hit = _GUARD_CACHE.get(k)
    if hit and time.time() - hit[0] < 120:
        return hit[1]
    with _ai_ctx(int(draft["eid"])):
        rep = await publish_guard.check_draft(draft)
    _GUARD_CACHE[k] = (time.time(), rep)
    for old in [x for x, (t, _r) in _GUARD_CACHE.items() if time.time() - t > 120]:
        _GUARD_CACHE.pop(old, None)
    return rep


# ── 总入口（publish_approval.ADAPTERS 调用）────────────────────────────────────
async def _connection(platform: str, eid: int) -> tuple[dict[str, Any], str] | None:
    from poc_pharma.shared import tenant
    if tenant.is_multi_tenant_sync():
        return None
    rec = await creds.load(eid, CRED_KEY[platform])
    sec = (rec or {}).get("secrets") or {}
    if not rec or not sec.get("token"):
        return None
    if rec.get("status") == "error" and (rec.get("last_check") or {}).get("kind") == "token_invalid":
        return None
    return rec, str(sec["token"])


async def publish(platform: str, draft: dict[str, Any]) -> dict[str, Any]:
    """发一条到一个平台。返回 {ok, post_id, link, at} / {ok:False, manual:True, error, next, kind}
    （没连接/审查员不可用=不调用、留给人手动发）/ {ok:False, error, next, kind, code}。绝不抛。"""
    try:
        return await _publish(platform, draft)
    except PublishFailedError as f:
        return _result_fail(f.diag)
    except Exception as exc:  # noqa: BLE001
        print(f"[publish] {platform} 发布异常: {type(exc).__name__}")
        return _result_fail(diagnose.publish_diagnose(platform, "publish", reason="other"))


async def _publish(platform: str, draft: dict[str, Any]) -> dict[str, Any]:
    eid = int(draft["eid"])
    conn = await _connection(platform, eid)
    if conn is None:
        return _result_manual(platform, "not_connected")          # 没连/没授权：绝不调用平台
    rec, token = conn
    rep = await recheck(draft)
    if not rep.get("ok"):
        return _result_fail(diagnose.publish_diagnose(platform, "guard", reason="guard_blocked"))
    if not rep.get("auto_publish_ok"):
        return _result_manual(platform, "review_pending")         # 审查员不可用：不自动发
    run = _Run(platform, draft, token, dict(rec.get("assets") or {}))
    done = await base.kv_get(f"{run.key}:done")
    if done:
        try:
            return {"ok": True, "dedup": True, **json.loads(done)}
        except ValueError:
            pass
    if not await _claim(f"{run.key}:run"):
        return _result_fail(diagnose.publish_diagnose(platform, "gate", reason="in_progress"))
    sess = MediaSession(run.eid, run.did)
    try:
        await _PLATFORM_FN[platform](run, sess)
        if not run.result:
            raise PublishFailedError(diagnose.publish_diagnose(platform, "publish", reason="other"))
        await _unclaim(f"{run.key}:run")
        _log("content_auto_published", platform=platform, draft=run.did, eid=run.eid)
        return {"ok": True, **run.result}
    except PublishFailedError as f:
        if not (f.ambiguous or run.result):
            await _unclaim(f"{run.key}:run")       # 平台明确拒绝 = 没发出去：允许改好后重新提交
        if run.result:                              # 已经拿到帖子编号：算成功（后面取链接之类的失败不影响）
            return {"ok": True, **run.result}
        _log("content_auto_publish_failed", platform=platform, draft=run.did, kind=f.diag.get("kind"))
        return _result_fail(f.diag)
    except Exception as exc:  # noqa: BLE001
        if run.result:
            return {"ok": True, **run.result}
        if not run.sent:
            await _unclaim(f"{run.key}:run")
        print(f"[publish] {platform} 发布异常: {type(exc).__name__}")
        kind = "result_unknown" if run.sent else "other"
        return _result_fail(diagnose.publish_diagnose(platform, "publish", reason=kind))
    finally:
        await sess.close()


# ── Facebook 主页 ────────────────────────────────────────────────────────
def _fb_link(post_id: str) -> str:
    return f"https://www.facebook.com/{post_id}"


async def _fb(run: _Run, sess: MediaSession) -> None:
    page = str(run.assets.get("page_id") or "")
    if not re.match(r"^\d{3,32}$", page):
        raise _fail("facebook", "gate", "not_connected")
    text = caption(run.draft)
    items = media_items(run.draft, run.platform)
    _rule_gate("facebook", run.draft, items)          # 图视频不混发 / 一帖一个视频（规则表）
    imgs = [i for i in items if i["kind"] == "image"]
    vids = [i for i in items if i["kind"] == "video"]
    if vids:
        await _fb_video(run, page, vids[0], text)
        return
    if not imgs:
        body: dict[str, Any] = {"message": text}
        link = _first_link(text)
        if link:
            body["link"] = link
        run.sent = True
        r = await _call(run, "fb_feed", "POST", meta.graph_url(f"{page}/feed"), publish=True, json_body=body)
        await run.published(str(r.get("id") or ""), _fb_link(str(r.get("id") or "")))
        return
    if len(imgs) == 1:
        p, mime = await prep_image(run, imgs[0])
        run.sent = True
        r = await _call(run, "fb_photo", "POST", meta.graph_url(f"{page}/photos"), publish=True,
                        data={"caption": text, "published": "true"},
                        files={"source": (p.name, p.read_bytes(), mime)}, timeout=120.0)
        pid = str(r.get("post_id") or r.get("id") or "")
        await run.published(pid, _fb_link(pid))
        return
    fbids: list[str] = []
    for it in imgs:            # 多图：先逐张以「不发布」上传（失败重传无副作用·未用的 24 小时后平台自动删）
        p, mime = await prep_image(run, it)
        r = await _call(run, "fb_photo_upload", "POST", meta.graph_url(f"{page}/photos"),
                        data={"published": "false"}, files={"source": (p.name, p.read_bytes(), mime)}, timeout=120.0)
        if not r.get("id"):
            raise PublishFailedError(diagnose.publish_diagnose("facebook", "fb_photo_upload", 200, r))
        fbids.append(str(r["id"]))
    run.sent = True
    r = await _call(run, "fb_feed", "POST", meta.graph_url(f"{page}/feed"), publish=True,
                    json_body={"message": text, "attached_media": [{"media_fbid": x} for x in fbids]})
    await run.published(str(r.get("id") or ""), _fb_link(str(r.get("id") or "")))


async def _fb_video(run: _Run, page: str, item: dict[str, Any], text: str) -> None:
    p: Path = item["path"]
    size = p.stat().st_size
    dur = item.get("dur")
    w, h = item.get("w") or 0, item.get("h") or 0
    vertical = bool(w and h and h > w)
    if dur is not None and vertical and FB_REELS_MIN_S <= dur <= FB_REELS_MAX_S:
        # Reels：start → 传二进制 → 查状态 → finish（发布）
        st = await _call(run, "fb_reel_start", "POST", meta.graph_url(f"{page}/video_reels"),
                         json_body={"upload_phase": "start"})
        vid = str(st.get("video_id") or "")
        if not re.match(r"^\d{3,32}$", vid):
            raise PublishFailedError(diagnose.publish_diagnose("facebook", "fb_reel_start", 200, st))
        up = _rupload_url(st.get("upload_url"), f"https://{RUPLOAD_HOST}/video-upload/{meta.graph_version()}/{vid}")
        await _call(run, "fb_reel_upload", "POST", up, auth="OAuth", timeout=900.0,
                    headers={"offset": "0", "file_size": str(size), "content-length": str(size)},
                    content_factory=lambda: _file_chunks(p))
        chk = await _call(run, "fb_reel_status", "GET", meta.graph_url(vid), params={"fields": "status"})
        s0 = chk.get("status")
        stt: dict[str, Any] = s0 if isinstance(s0, dict) else {}
        if str(stt.get("video_status") or "") in ("error", "upload_failed", "expired") or \
                str((stt.get("uploading_phase") or {}).get("status") or "") == "error":
            raise _fail("facebook", "fb_reel_status", "media_invalid")
        run.sent = True
        fin = await _call(run, "fb_reel_finish", "POST", meta.graph_url(f"{page}/video_reels"), publish=True,
                          json_body={"upload_phase": "finish", "video_id": vid, "video_state": "PUBLISHED",
                                     "description": text})
        if fin.get("success") is False:
            raise PublishFailedError(diagnose.publish_diagnose("facebook", "fb_reel_finish", 200, fin))
        await run.published(vid, f"https://www.facebook.com/reel/{vid}")
        return
    # 其它视频（横版/超过 90 秒/时长未知）：主页视频，multipart 直接传
    run.sent = True
    with p.open("rb") as fh:
        r = await _call(run, "fb_video", "POST", f"{GRAPH_VIDEO_HOST}/{meta.graph_version()}/{page}/videos",
                        publish=True, timeout=1800.0,
                        data={"description": text, "title": str(run.draft.get("title") or "")[:255]},
                        files={"source": (p.name, fh, _video_mime(item) or "video/mp4")})
    vid = str(r.get("id") or "")
    await run.published(vid, f"https://www.facebook.com/{page}/videos/{vid}")


# ── Instagram ────────────────────────────────────────────────────────────
async def _ig_quota(run: _Run, ig: str) -> None:
    """当日额度实时查（不写死）：用完了就不发；查不到不拦（平台自己会拒，错误照样翻成人话）。"""
    try:
        d = await _call(run, "ig_limit", "GET", meta.graph_url(f"{ig}/content_publishing_limit"), attempts=1,
                        params={"fields": "config,quota_usage"})
    except PublishFailedError:
        return
    row = (d.get("data") or [{}])[0] if isinstance(d.get("data"), list) and d.get("data") else {}
    used, total = row.get("quota_usage"), (row.get("config") or {}).get("quota_total")
    if isinstance(used, int) and isinstance(total, int) and total > 0 and used >= total:
        raise _fail("instagram", "ig_limit", "quota_exceeded")


async def _ig_wait(run: _Run, cid: str) -> None:
    for wait in (0.0, *POLL_WAITS):
        if wait:
            await _sleep(wait)
        b = await _call(run, "ig_status", "GET", meta.graph_url(cid), params={"fields": "status_code,status"})
        code = str(b.get("status_code") or "")
        if code == "FINISHED":
            return
        if code in ("ERROR", "EXPIRED"):
            m = re.search(r"\b(2207\d{3})\b", str(b.get("status") or ""))
            body = {"error": {"error_subcode": int(m.group(1))}} if m else {"error": {"message": "container error"}}
            if code == "EXPIRED":
                raise _fail("instagram", "ig_status", "processing_timeout")
            raise PublishFailedError(diagnose.publish_diagnose("instagram", "ig_status", 400, body))
    raise _fail("instagram", "ig_status", "processing_timeout")


async def _container_published(run: _Run, url: str, field: str) -> bool:
    """发布请求结果未知时查一次容器状态：PUBLISHED = 平台确认已发出（直接定论·帖子编号拿不到也算发出）。
    查不到 / 不是 PUBLISHED → False（仍按结果未知处理·绝不据此重发）。"""
    try:
        b = await _call(run, "container_check", "GET", url, attempts=1, params={"fields": field})
    except PublishFailedError:
        return False
    return str(b.get(field) or "").upper() == "PUBLISHED"


async def _ig_publish(run: _Run, ig: str, cid: str) -> None:
    run.sent = True
    try:
        r = await _call(run, "ig_publish", "POST", meta.graph_url(f"{ig}/media_publish"), publish=True,
                        json_body={"creation_id": cid})
    except PublishFailedError as f:
        if f.ambiguous and await _container_published(run, meta.graph_url(cid), "status_code"):
            await run.published("")
            return
        raise
    mid = str(r.get("id") or "")
    await run.published(mid)
    try:
        pl = await _call(run, "ig_permalink", "GET", meta.graph_url(mid), attempts=1, params={"fields": "permalink"})
        if str(pl.get("permalink") or "").startswith("https://"):
            await run.published(mid, str(pl["permalink"]))
    except PublishFailedError:
        pass


async def _ig(run: _Run, sess: MediaSession) -> None:
    ig = str(run.assets.get("ig_id") or "")
    if not re.match(r"^\d{3,32}$", ig):
        raise _fail("instagram", "gate", "not_connected")
    text = caption(run.draft)
    items = media_items(run.draft, run.platform)
    # 必须带图片或视频 / 合计 ≤20 / 正文 2200 字·30 话题·20 个 @ / 视频 MP4·MOV ≤300MB / Reels 3 秒~15 分钟（规则表）
    _rule_gate("instagram", run.draft, items)
    await _ig_quota(run, ig)
    if len(items) == 1 and items[0]["kind"] == "video":
        it = items[0]
        size = it["path"].stat().st_size
        opts = platform_rules.draft_options(run.draft, "instagram")
        c = await _call(run, "ig_container", "POST", meta.graph_url(f"{ig}/media"), json_body={
            "media_type": "REELS", "upload_type": "resumable", "caption": text,
            "share_to_feed": bool(opts.get("share_to_feed", True))})
        cid = str(c.get("id") or "")
        if not re.match(r"^\d{3,32}$", cid):
            raise PublishFailedError(diagnose.publish_diagnose("instagram", "ig_container", 200, c))
        up = _rupload_url(c.get("uri"), f"https://{RUPLOAD_HOST}/ig-api-upload/{meta.graph_version()}/{cid}")
        path = it["path"]
        await _call(run, "ig_upload", "POST", up, auth="OAuth", timeout=900.0,
                    headers={"offset": "0", "file_size": str(size), "content-length": str(size)},
                    content_factory=lambda: _file_chunks(path))
        await _ig_wait(run, cid)
        await _ig_publish(run, ig, cid)
        return
    urls: list[tuple[str, str]] = []              # (kind, 公网地址)
    for it in items:
        if it["kind"] == "image":
            p, mime = await prep_image(run, it)
        else:
            p, mime = it["path"], _video_mime(it)
        u = await sess.url_for(p.name, p, mime)
        if not u:
            raise _fail("instagram", "media_url", ({"relay_too_large": "relay_too_large", "relay_busy": "relay_busy"}.get(sess.error, "media_fetch_failed")))
        urls.append((it["kind"], u))
    if len(urls) == 1:
        c = await _call(run, "ig_container", "POST", meta.graph_url(f"{ig}/media"),
                        json_body={"image_url": urls[0][1], "caption": text})
        cid = str(c.get("id") or "")
    else:
        kids: list[str] = []
        for kind, u in urls:
            body: dict[str, Any] = ({"image_url": u, "is_carousel_item": True} if kind == "image"
                                    else {"media_type": "VIDEO", "video_url": u, "is_carousel_item": True})
            k = await _call(run, "ig_child", "POST", meta.graph_url(f"{ig}/media"), json_body=body)
            if not k.get("id"):
                raise PublishFailedError(diagnose.publish_diagnose("instagram", "ig_child", 200, k))
            kids.append(str(k["id"]))
        for kid in kids:
            await _ig_wait(run, kid)
        c = await _call(run, "ig_container", "POST", meta.graph_url(f"{ig}/media"),
                        json_body={"media_type": "CAROUSEL", "children": ",".join(kids), "caption": text})
        cid = str(c.get("id") or "")
    if not re.match(r"^\d{3,32}$", cid):
        raise PublishFailedError(diagnose.publish_diagnose("instagram", "ig_container", 200, {}))
    await _ig_wait(run, cid)
    await _ig_publish(run, ig, cid)


# ── Threads ──────────────────────────────────────────────────────────────
def _th(path: str) -> str:
    return f"{THREADS_GRAPH}/{THREADS_VERSION}/{path.lstrip('/')}"


async def _th_quota(run: _Run, uid: str) -> None:
    try:
        d = await _call(run, "th_limit", "GET", _th(f"{uid}/threads_publishing_limit"), attempts=1,
                        params={"fields": "quota_usage,config"})
    except PublishFailedError:
        return
    row = (d.get("data") or [{}])[0] if isinstance(d.get("data"), list) and d.get("data") else {}
    used, total = row.get("quota_usage"), (row.get("config") or {}).get("quota_total")
    if isinstance(used, int) and isinstance(total, int) and total > 0 and used >= total:
        raise _fail("threads", "th_limit", "quota_exceeded")


async def _th_wait(run: _Run, cid: str) -> None:
    for wait in (0.0, *POLL_WAITS):
        if wait:
            await _sleep(wait)
        b = await _call(run, "th_status", "GET", _th(cid), params={"fields": "status,error_message"})
        code = str(b.get("status") or "")
        if code == "FINISHED":
            return
        if code == "EXPIRED":
            raise _fail("threads", "th_status", "processing_timeout")
        if code == "ERROR":
            raise PublishFailedError(diagnose.publish_diagnose("threads", "th_status", 200,
                                                        {"error_message": str(b.get("error_message") or "")}))
    raise _fail("threads", "th_status", "processing_timeout")


async def _th_container(run: _Run, uid: str, form: dict[str, str]) -> str:
    c = await _call(run, "th_container", "POST", _th(f"{uid}/threads"), data=form)
    cid = str(c.get("id") or "")
    if not re.match(r"^\d{3,32}$", cid):
        raise PublishFailedError(diagnose.publish_diagnose("threads", "th_container", 200, c))
    return cid


async def _threads(run: _Run, sess: MediaSession) -> None:
    uid = str(run.assets.get("user_id") or "")
    if not re.match(r"^\d{3,32}$", uid):
        raise _fail("threads", "gate", "not_connected")
    text = caption(run.draft)
    items = media_items(run.draft, run.platform)
    # 正文 500 字（表情按字节）/ 链接 ≤5 / 合计 ≤20 / 视频 MP4·MOV ≤1GB ≤5 分钟（规则表）
    _rule_gate("threads", run.draft, items)
    # 谁可以回复（每帖设置·默认「所有人」）：官方没写默认值 → 每次都显式带上所选的值，放在帖子本身（单条容器 / 轮播父容器）上
    reply = {"reply_control": str(platform_rules.draft_options(run.draft, "threads").get("reply_control") or "everyone")}
    await _th_quota(run, uid)
    urls: list[tuple[str, str]] = []
    for it in items:
        if it["kind"] == "image":
            p, mime = await prep_image(run, it)
        else:
            p, mime = it["path"], _video_mime(it)
        u = await sess.url_for(p.name, p, mime)
        if not u:
            raise _fail("threads", "media_url", ({"relay_too_large": "relay_too_large", "relay_busy": "relay_busy"}.get(sess.error, "media_fetch_failed")))
        urls.append((it["kind"], u))
    if not urls:
        cid = await _th_container(run, uid, {"media_type": "TEXT", "text": text, **reply})
    elif len(urls) == 1:
        kind, u = urls[0]
        form = {"media_type": "IMAGE", "image_url": u} if kind == "image" else {"media_type": "VIDEO", "video_url": u}
        cid = await _th_container(run, uid, {**form, **({"text": text} if text else {}), **reply})
    else:
        kids = []
        for kind, u in urls:
            form = ({"media_type": "IMAGE", "image_url": u} if kind == "image"
                    else {"media_type": "VIDEO", "video_url": u})
            kids.append(await _th_container(run, uid, {**form, "is_carousel_item": "true"}))
        for kid in kids:
            await _th_wait(run, kid)
        cid = await _th_container(run, uid, {"media_type": "CAROUSEL", "children": ",".join(kids),
                                             **({"text": text} if text else {}), **reply})
    await _th_wait(run, cid)
    run.sent = True
    try:
        r = await _call(run, "th_publish", "POST", _th(f"{uid}/threads_publish"), publish=True,
                        data={"creation_id": cid})
    except PublishFailedError as f:
        if f.ambiguous and await _container_published(run, _th(cid), "status"):
            await run.published("")
            return
        raise
    mid = str(r.get("id") or "")
    await run.published(mid)
    try:
        pl = await _call(run, "th_permalink", "GET", _th(mid), attempts=1, params={"fields": "permalink"})
        if str(pl.get("permalink") or "").startswith("https://"):
            await run.published(mid, str(pl["permalink"]))
    except PublishFailedError:
        pass


_PLATFORM_FN: dict[str, Callable[[_Run, MediaSession], Awaitable[None]]] = {
    "facebook": _fb, "instagram": _ig, "threads": _threads}


async def publish_facebook(draft: dict[str, Any]) -> dict[str, Any]:
    return await publish("facebook", draft)


async def publish_instagram(draft: dict[str, Any]) -> dict[str, Any]:
    return await publish("instagram", draft)


async def publish_threads(draft: dict[str, Any]) -> dict[str, Any]:
    return await publish("threads", draft)


# 登记进 publish_approval.ADAPTERS（抖音/小红书/公众号/朋友圈/TikTok 不在这里=永远手动或）
ADAPTER_FUNCS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]] = {
    "facebook": publish_facebook, "instagram": publish_instagram, "threads": publish_threads}


async def _done_facebook(draft: dict[str, Any]) -> dict[str, Any] | None:
    return await done_record("facebook", draft)


async def _done_instagram(draft: dict[str, Any]) -> dict[str, Any] | None:
    return await done_record("instagram", draft)


async def _done_threads(draft: dict[str, Any]) -> dict[str, Any] | None:
    return await done_record("threads", draft)


# 登记进 publish_approval.DONE_LOOKUPS：执行中途重启后查「这个平台其实已经发出去了吗」（只读本机记录·不调平台）
DONE_FUNCS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]] = {
    "facebook": _done_facebook, "instagram": _done_instagram, "threads": _done_threads}


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass
