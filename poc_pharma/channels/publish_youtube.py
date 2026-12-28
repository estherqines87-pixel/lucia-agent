"""YouTube 官方接口自动发布。

走 YouTube Data API v3 的 videos.insert **可续传上传**（uploadType=resumable）。publish_approval 批准执行时调这里
（ADAPTER_FUNCS 登记进 publish_approval.ADAPTERS）。**绝不绕过审批**：只有「老板确认过、内容指纹没变、正在发布中」的
草稿会走到这里；本模块再做这些自查才真调平台：
  1. 连了吗（本机有 YouTube 发布授权、解得开）——没连 = 一次都不调平台，结果写「未连接，可下载素材包手动发布」；
  2. 发布安全闸再过一遍（与 Meta 三家同一个 publish_meta.recheck）；没通过不发；审查员不可用不自动发；
  3. 规则表 YouTube 项（shared.platform_rules：只发视频、标题不能空且 ≤100 字、描述 ≤5000 字节、不能有 < >、话题合计 ≤500）
     + 每帖设置齐全（隐私 / 是否面向儿童 / AI 合成内容披露都由人选过·定时时间在将来）——不齐 = 不调用、留给人手动发；
  4. 老板在预览里确认过**这一份**设置（results.youtube_consent 的指纹 = 当前内容指纹，设置逐字段相同）——否则不调用；
  5. 向中央领当天的上传名额（全体客户共用·按企业公平分配）；名额用完 = 不调用，人话「今天 YouTube 发布名额用完」；
     服务商的接口审核/实测完成前（中央没开 YOUTUBE_BROKER_ALLOW_PUBLIC），「公开 / 定时公开」一律不发；
  6. 幂等 + 发布那一步不重试：同一草稿 × 同一份 YouTube 会露出的内容（platform_fingerprint）发出去过就回上次结果；
     一次上传会话（session URI）开了之后，**同一条内容绝不再开第二个会话**，除非上一个会话明确没传完（308）或明确过期（404）
     且最后一块从没发出过；最后一块发出后没收到回应 = 结果未知（只查断点、不重开）。

可续传上传（官方 Resumable Uploads 指南）：POST 会话（X-Upload-Content-Length / X-Upload-Content-Type）→ 200 + Location →
按块 PUT（块大小 256KB 的整数倍·Content-Range bytes 起-止/总）→ 308（Range 头 = 已收到多少）/ 201（视频资源）；
断线或 500/502/503/504 → 指数退避（有 Retry-After 照它）后用空 PUT「Content-Range: bytes */总」查断点续传；
其它 4xx = 永久失败；会话过期 → 404，只能重开会话。会话地址加密存本机（重启后重提交同一条内容可以从断点接着传）。

令牌：访问令牌约 1 小时；刷新要 client secret → 经中央无状态代理（gateway/youtube_broker.py·中央不存客户令牌、
交回前核频道归属）。本机加密存两把令牌（creds 发布表 chanpub:*·键 youtube_publish）；令牌只放请求头 Authorization，
绝不进网址、日志、结果。视频文件由本机直传 YouTube，不经过中央。

官方依据（YouTube Data API v3·逐条回官方文档核对）：
- 可续传上传 https://developers.google.com/youtube/v3/guides/using_resumable_upload_protocol
- 上传示例（MAX_RETRIES = 10·RETRIABLE_STATUS_CODES = [500, 502, 503, 504]）
  https://developers.google.com/youtube/v3/guides/uploading_a_video
- Shorts 判定（竖版或方形、≤3 分钟自动归 Shorts·接口文档未提）https://support.google.com/youtube/answer/15424877
- 自定义缩略图条件（验证手机号·Shorts 只能在电脑版 YouTube Studio 设）https://support.google.com/youtube/answer/72431
- 开发者政策（显示频道·用户选隐私·明确同意·社区准则确认·不偷加文字）https://developers.google.com/youtube/terms/developer-policies
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from poc_pharma.channels import base, connect, creds, diagnose
from poc_pharma.channels import publish_meta as pm
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import platform_rules

PLATFORM = "youtube"
CRED = "youtube_publish"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
THUMB_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
SCOPE_UPLOAD = "https://www.googleapis.com/auth/youtube.upload"
CHUNK_UNIT = 256 * 1024                    # 官方：「The chunk size must be a multiple of 256 KB.」
CHUNK = 32 * CHUNK_UNIT                    # 8MB 一块（调研建议 8~32MB）
UPLOAD_RETRIES = 10                        # 官方示例 MAX_RETRIES = 10
RETRY_STATUS = (500, 502, 503, 504)        # 官方示例 RETRIABLE_STATUS_CODES
REFRESH_MARGIN_S = 300                     # 访问令牌离到期不足 5 分钟：用前先刷新
PROACTIVE_REFRESH_S = 4000                 # 6 小时体检：一律经中央刷新一次（顺带「定期确认授权仍有效」·开发者政策）
INVALID_PURGE_S = 7 * 86400                # 授权失效满 7 天还没重连：删本机保存的频道信息（政策：刷新不了的用户数据要删）
DONE_TTL = 90 * 86400
STATE_TTL = 7 * 86400                      # 上传会话（断点）保留 7 天；会话本身多久过期官方没写，过期了 YouTube 回 404
SHORTS_MAX_S = 180.0
THUMB_MAX_BYTES = 50 * 1024 * 1024
POLL_WAITS: tuple[float, ...] = (8, 20)    # 上传完再看两眼处理结果（每次 1 单位）
META_TTL = 86400                           # 类别 / 语言选项本机缓存一天
_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{6,20}$")
_RANGE = re.compile(r"bytes=0-(\d+)")
YT_STUDIO_URL = "https://studio.youtube.com"
YT_TERMS_URL = "https://www.youtube.com/t/terms"
YT_GUIDELINES_URL = "https://www.youtube.com/howyoutubeworks/policies/community-guidelines/"
GOOGLE_PRIVACY_URL = "https://www.google.com/policies/privacy"
GOOGLE_PERMISSIONS_URL = "https://security.google.com/settings/security/permissions"
_HL = {"zh": "zh-CN", "en": "en", "ms": "ms"}

# 界面固定文字（中文原文·英/马译文在前端 i18n 词典·test_v1020_youtube 锁）
MSG: dict[str, str] = {
    "no_opts": "还没有设置 YouTube 发布选项（隐私设置、是否面向儿童、AI 合成内容披露）",
    "privacy_missing": "请选择 YouTube 隐私设置（公开 / 不公开 / 私享·必须由人选择，没有默认值）",
    "kids_missing": "请选择这条视频是否面向儿童（YouTube 要求每条视频都声明）",
    "synthetic_missing": "请选择这条视频是否含有逼真的 AI 合成或改动内容（YouTube 要求披露）",
    "schedule_past": "定时公开的时间已经过了，请重新选择",
    "public_locked": "服务商的 YouTube 接口审核完成前，暂时只能选「不公开」或「私享」",
    "consent_missing": "老板还没有在预览里确认这份 YouTube 发布选项",
    "certify": "我确认这条视频符合 YouTube 社区准则，并同意按上面的设置发布到这个频道",
    "note_processing": "YouTube 还要处理一会儿，处理完才能观看；如果被判重复或涉及版权，会在 YouTube Studio 里显示",
    "note_scheduled": "已上传为「私享」，到定时时间由 YouTube 自动公开",
    "note_locked": "YouTube 把这条设成了「私享」（可能是服务商的接口审核还没完成）：请到 YouTube Studio 核对；"
                   "这种情况不能申诉，需要重新上传",
    "thumb_shorts": "这条会被归为 Shorts：Shorts 的缩略图只能在电脑版 YouTube Studio 里设置，这次没有设置缩略图",
    "thumb_unverified": "缩略图没有设置上：频道需要先在 YouTube 验证手机号，才能用自定义缩略图",
    "thumb_failed": "缩略图没有设置上，可以在 YouTube Studio 里手动设置",
    "thumb_none": "没有可用的封面图，缩略图由 YouTube 自动选",
    "shorts_hint": "竖版或方形、3 分钟以内：YouTube 可能会把这条归为 Shorts（以 YouTube 现行规则为准）",
    "channel_hint": "发到这个频道",
    "quota_hint": "服务商所有客户共用 YouTube 每天的发布名额，按企业公平分配；太平洋时间每天 0 点（北京时间 15 点或 16 点）重置",
    "kids_note": "面向儿童的视频会关闭评论、个性化广告等功能（以 YouTube 规则为准）",
}


async def _sleep(seconds: float) -> None:
    """可替换的等待（单测换成立即返回）。"""
    await asyncio.sleep(seconds)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _d(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


# ── 草稿形状 / 设置校验（纯函数·内容中心与适配器共用）──────────────────────────────
def youtube_opts(draft: dict[str, Any]) -> dict[str, Any] | None:
    po = draft.get("platform_opts")
    o = po.get("youtube") if isinstance(po, dict) else None
    return dict(o) if isinstance(o, dict) else None


def default_opts() -> dict[str, Any]:
    return cs.norm_youtube_opts({})


def _ts(iso: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp() if iso else None
    except ValueError:
        return None


def scheduled(opts: dict[str, Any] | None) -> bool:
    o = opts or {}
    return o.get("privacy") == "public" and bool(o.get("publish_at"))


def effective_privacy(opts: dict[str, Any]) -> str:
    """发给 YouTube 的 privacyStatus：公开 + 定时 = 先私享上传、到点自动公开（publishAt 只能配 private·官方）。"""
    return "private" if scheduled(opts) else str(opts.get("privacy") or "")


def likely_shorts(draft: dict[str, Any]) -> bool:
    """竖版或方形、≤3 分钟（帮助中心判定规则）。只是提示：经接口上传是否一定归为 Shorts 官方没有写明。"""
    vids = platform_rules.facts(draft, PLATFORM).get("videos") or []   # 本平台那一版成片的真实宽高
    if len(vids) != 1:
        return False
    v = vids[0]
    w, h, dur = v.get("w"), v.get("h"), v.get("dur")
    return bool(w and h and float(w) <= float(h) and dur and float(dur) <= SHORTS_MAX_S)


def option_problems(draft: dict[str, Any], *, allow_public: bool | None = None, now: float | None = None) -> list[str]:
    """这条草稿发到 YouTube 前还差什么（人话·固定表）。结构性要求按规则表（与内容中心每平台一块同一套判定·硬性说法），
    其后是每帖设置的问题。allow_public=中央说现在能不能直接公开（None=不知道·不提这条，领名额时中央再把关）。"""
    out = [platform_rules.problem_text(PLATFORM, platform_rules.RULES[PLATFORM]["checks"][r["i"]], "block")
           for r in platform_rules.evaluate(PLATFORM, platform_rules.facts(draft, PLATFORM)) if r["hard"] and not r["ok"]]
    o = youtube_opts(draft)
    if not o:
        out.append(MSG["no_opts"])
        return list(dict.fromkeys(out))
    if o.get("privacy") is None:
        out.append(MSG["privacy_missing"])
    if o.get("made_for_kids") is None:
        out.append(MSG["kids_missing"])
    if o.get("synthetic") is None:
        out.append(MSG["synthetic_missing"])
    t = _ts(o.get("publish_at")) if scheduled(o) else None
    if t is not None and t <= (time.time() if now is None else now) + 60:
        out.append(MSG["schedule_past"])
    if allow_public is False and o.get("privacy") == "public":
        out.append(MSG["public_locked"])
    return list(dict.fromkeys(out))


def consent_ok(draft: dict[str, Any]) -> bool:
    """老板在预览里确认的是**这一份**：确认时记下的指纹 = 当前内容指纹，设置逐字段相同。"""
    c = (draft.get("results") or {}).get("youtube_consent")
    if not isinstance(c, dict):
        return False
    return bool(draft.get("content_hash")) and c.get("hash") == draft.get("content_hash") \
        and c.get("hash") == cs.content_hash(draft) and c.get("opts") == youtube_opts(draft)


def video_resource(draft: dict[str, Any], opts: dict[str, Any]) -> dict[str, Any]:
    """videos.insert 的请求体：标题 = 标题；描述 = 正文 + 话题；标签 = 话题（不带 #）。**一个字都不替人加**
    （开发者政策：不得追加录制日期、客户端名或任何其它文字）。隐私/儿童/AI 披露一律显式带上人选的值。"""
    snippet: dict[str, Any] = {"title": platform_rules.part_text(draft, "title"),
                               "description": platform_rules.part_text(draft, "body_tags")}
    tags = [str(t) for t in draft.get("hashtags") or [] if str(t).strip()]
    if tags:                                         # 官方示例：标签给空串会 400 → 没有就不发这个字段
        snippet["tags"] = tags
    if opts.get("category"):
        snippet["categoryId"] = str(opts["category"])
    if opts.get("language"):
        snippet["defaultLanguage"] = str(opts["language"])
    status: dict[str, Any] = {"privacyStatus": effective_privacy(opts),
                              "selfDeclaredMadeForKids": bool(opts.get("made_for_kids")),
                              "containsSyntheticMedia": bool(opts.get("synthetic"))}
    if scheduled(opts):
        status["publishAt"] = str(opts["publish_at"])
    return {"snippet": snippet, "status": status}


def watch_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}" if _VIDEO_ID.match(video_id or "") else ""


# ── 连接状态 ───────────────────────────────────────────────────────────────
async def connection_public(eid: int) -> dict[str, Any] | None:
    from poc_pharma.shared import tenant
    if tenant.is_multi_tenant_sync():
        return None
    return (await creds.load_all_publish_public(int(eid))).get(CRED)


def usable(pub: dict[str, Any] | None) -> bool:
    """连接在、而且不是「授权已失效」（与 publish_meta._connection、publish_connect.auto_channels 同口径）。"""
    if not pub:
        return False
    return not (pub.get("status") == "error" and (pub.get("last_check") or {}).get("kind") == "token_invalid")


async def auto_ready(eid: Any) -> bool:
    """本企业连了 YouTube 自动发布（授权没失效）→ 提交/确认时就要求设置齐全、老板逐项确认。没连 → 走手动素材包。不调平台。"""
    try:
        return bool(eid) and usable(await connection_public(int(eid)))
    except Exception:  # noqa: BLE001
        return False


async def public_allowed() -> bool | None:
    """中央现在放不放行「公开」（审核/实测前只放行不公开与私享）。中央不通 → None（不知道）。"""
    try:
        cfg = await asyncio.wait_for(connect.broker_config(), timeout=5.0)
    except Exception:  # noqa: BLE001
        cfg = None
    if not isinstance(cfg, dict):
        return None
    return bool(cfg.get("youtube_public"))


# ── HTTP（令牌只放请求头·上传会话地址只认 googleapis.com）────────────────────────────────
async def _req(method: str, url: str, token: str, *, params: dict[str, Any] | None = None,
               json_body: dict[str, Any] | None = None, content: bytes | None = None,
               headers: dict[str, str] | None = None, timeout: float = 120.0,
               ) -> tuple[int, dict[str, Any], dict[str, str]]:
    """→ (HTTP 码, 响应体, 响应头)。连不上（请求**确定没发出去**：建连失败/建连超时）→ -1；其它网络异常（可能发出去了）→ 0。"""
    import httpx
    h = {"Authorization": f"Bearer {token}", **(headers or {})}
    try:
        async with base.http_client(timeout=timeout) as c:
            r = await c.request(method, url, params=params, json=json_body, content=content, headers=h)
            try:
                body = r.json() or {}
            except ValueError:
                body = {}
            return r.status_code, body if isinstance(body, dict) else {}, {k.lower(): v for k, v in r.headers.items()}
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        print(f"[publish] YouTube 连不上: {type(exc).__name__}")
        return -1, {}, {}
    except Exception as exc:  # noqa: BLE001 - 只打类型名（异常文本可能带会话地址）
        print(f"[publish] YouTube 请求失败: {type(exc).__name__}")
        return 0, {}, {}


def _session_uri_ok(uri: str) -> bool:
    return uri.startswith("https://") and base.host_allowed(uri, ("googleapis.com",))


# ── 令牌：用前保鲜（刷新经中央无状态代理）───────────────────────────────────────────
def _secs(v: Any) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


async def _mark_invalid(eid: int, rec: dict[str, Any] | None) -> None:
    since = int(((rec or {}).get("last_check") or {}).get("since") or 0) or int(time.time())
    await creds.update_public(int(eid), CRED, status="error",
                              last_check={"at": int(time.time()), "ok": False, "kind": "token_invalid", "since": since})


async def ensure_fresh(eid: int, *, margin: int = REFRESH_MARGIN_S,
                       ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
    """→ (连接记录, 能用的访问令牌, 失败诊断)。没连接 → (None, "", None)。
    访问令牌离到期不足 margin 秒 → 带刷新令牌经中央刷新（中央加 client secret 换·核频道归属·不留存）→ 加密存回本机。
    刷新没成但旧令牌还没过期 → 先用旧的；已过期 → 诊断（授权失效=提醒重连 / 网络=稍后再试）。"""
    rec = await creds.load(int(eid), CRED)
    sec = (rec or {}).get("secrets") or {}
    if not rec or not sec.get("token"):
        return None, "", None
    now = time.time()
    exp = int(rec.get("expires_at") or 0)
    if exp - now > margin:
        return rec, str(sec["token"]), None
    if not sec.get("refresh"):
        return rec, "", await diagnose.youtube_diagnose("refresh", reason="token_invalid")
    lock = f"ytrefresh:{int(eid)}"
    if not await connect._lock(lock, 60):        # 别的请求正在刷：等它一会儿，读它刷好的
        for _ in range(10):
            await _sleep(0.5)
            again = await creds.load(int(eid), CRED)
            s2 = (again or {}).get("secrets") or {}
            if again and s2.get("token") and int(again.get("expires_at") or 0) - time.time() > min(margin, 120):
                return again, str(s2["token"]), None
        return (rec, str(sec["token"]), None) if exp > now + 30 else \
            (rec, "", await diagnose.youtube_diagnose("refresh", reason="network"))
    try:
        st, d = await connect._broker("POST", "/channels/youtube/refresh", {"refresh_token": sec["refresh"]},
                                      timeout=20.0)
        new = str(d.get("access_token") or "") if st == 200 and d.get("status") == "ok" else ""
        if new:
            t = int(time.time())
            rec2 = {k: v for k, v in rec.items() if k != "secrets"}
            scope = sorted({s for s in str(d.get("scope") or "").split() if s})
            rec2.update(expires_at=t + (_secs(d.get("expires_in")) or 3600), refreshed_at=t, status="ok",
                        last_check={"at": t, "ok": True, "kind": ""}, **({"scopes": scope[:20]} if scope else {}))
            try:
                await creds.save(int(eid), CRED, rec2, {"token": new, "refresh": str(sec["refresh"])})
            except Exception as exc:  # noqa: BLE001
                print(f"[publish] YouTube 新令牌保存失败: {type(exc).__name__}")
            _log("youtube_token_refreshed")
            return {**rec2, "secrets": {"token": new}}, new, None
        if st == 403 or (st == 200 and d.get("status") == "failed"):
            err = connect._dict(d.get("error"))
            body = connect._dict(err.get("body"))
            reason = str(err.get("reason") or "")
            kind = "token_invalid" if st == 403 else (reason if reason in diagnose.KINDS else
                                                      diagnose.youtube_kind(int(err.get("status") or 0), body))
            if kind in ("token_invalid", "permission_missing", "yt_no_channel"):
                await _mark_invalid(int(eid), rec)
                return rec, "", await diagnose.youtube_diagnose("refresh", int(err.get("status") or 0), body,
                                                                reason=kind)
            diag = await diagnose.youtube_diagnose("refresh", int(err.get("status") or 0), body, reason=kind)
        else:
            diag = await diagnose.youtube_diagnose("refresh", reason="rate_limited" if st == 429 else
                                                   "app_not_approved" if st == 409 else "network")
        if exp > now + 30:
            return rec, str(sec["token"]), None
        return rec, "", diag
    finally:
        await connect._unlock(lock)


# ── 名额（中央账本）────────────────────────────────────────────────────────────
async def quota_claim(kind: str, *, n: int = 1, privacy: str = "", sched: bool = False) -> tuple[str, dict[str, Any]]:
    """→ ("ok"|"denied"|"locked"|"offline", 中央回的内容)。offline = 中央不通（调用方决定放不放行）。"""
    body: dict[str, Any] = {"kind": kind, "n": int(n)}
    if kind == "upload":
        body.update(privacy=privacy, scheduled=bool(sched))
    st, d = await connect._broker("POST", "/channels/youtube/quota/claim", body, timeout=8.0)
    if st == 200 and d.get("ok"):
        return "ok", d
    if st == 429:
        return "denied", d
    if st == 409 and d.get("reason") == "public_locked":
        return "locked", d
    return "offline", d


async def quota_release(ticket: str) -> None:
    if ticket:
        await connect._broker("POST", "/channels/youtube/quota/release", {"ticket": ticket}, timeout=8.0)


async def quota_view() -> dict[str, Any] | None:
    st, d = await connect._broker("GET", "/channels/youtube/quota", timeout=8.0)
    return d if st == 200 and isinstance(d.get("left"), int) else None


async def _units(n: int) -> bool:
    """其余接口（查状态/设缩略图/列类别）先领单位：中央说用完了 → False（可选的调用就不做）；中央不通 → 放行。"""
    got, _d = await quota_claim("units", n=n)
    return got in ("ok", "offline")


# ── 上传会话（断点）本机加密暂存 ───────────────────────────────────────────────────
class _ExpiredError(Exception):
    """上传会话过期（YouTube 回 404）。"""


async def _state_get(key: str) -> dict[str, Any] | None:
    from poc_pharma.shared import field_crypto
    raw = await base.kv_get(f"{key}:up")
    if not raw:
        return None
    try:
        d = json.loads(field_crypto.decrypt(raw))
    except (TypeError, ValueError):
        return None
    return d if isinstance(d, dict) and _session_uri_ok(str(d.get("uri") or "")) else None


async def _state_put(key: str, st: dict[str, Any]) -> None:
    """会话地址等同上传凭据的一半：只在本机加密存（没加密密钥就不存——断点续传退化为本次运行内）。"""
    from poc_pharma.shared import field_crypto
    blob = field_crypto.encrypt(json.dumps(st))
    if blob.startswith("enc:"):
        await base.kv_set(f"{key}:up", blob, STATE_TTL)


async def _state_del(key: str) -> None:
    try:
        r = await base.redis()
        await r.delete(f"{key}:up")
    except Exception:  # noqa: BLE001
        pass


def _read_chunk(path: Path, start: int, size: int) -> bytes:
    with path.open("rb") as fh:
        fh.seek(start)
        return fh.read(size)


def _range_next(hdr: dict[str, str]) -> int:
    """308 的 Range 头「bytes=0-N」→ 下一个要传的字节位置（N+1）；没有 Range 头 = 一个字节都没收到。"""
    m = _RANGE.search(str(hdr.get("range") or ""))
    return int(m.group(1)) + 1 if m else 0


class _Run:
    def __init__(self, draft: dict[str, Any]) -> None:
        self.draft = draft
        self.eid, self.did = int(draft["eid"]), int(draft["id"])
        self.key = run_key(draft)
        self.sent = False          # 最后一块已经发出（之后的任何意外都按「结果未知」处理）
        self.token = ""
        self.refreshes = 0
        self.init_unsent = False   # 开会话的请求确定没发出去（连不上）：领的名额可以退

    async def fresh_token(self) -> str:
        """上传中途访问令牌过期（401）：经中央刷新一次（每次运行最多 3 次）。"""
        self.refreshes += 1
        if self.refreshes > 3:
            return ""
        _rec, tok, _diag = await ensure_fresh(self.eid, margin=10 ** 9)
        if tok:
            self.token = tok
        return tok


def run_key(draft: dict[str, Any]) -> str:
    """幂等键：只取 YouTube 会露出的内容 + YouTube 自己的设置（publish_meta.platform_fingerprint）——
    改别家平台的选项、增减别的平台都不改变这个键。"""
    return f"pubyt:{int(draft['eid'])}:{int(draft['id'])}:{pm.platform_fingerprint(draft, PLATFORM)[:24]}"


async def done_record(draft: dict[str, Any]) -> dict[str, Any] | None:
    """这条草稿（当前内容）在 YouTube 已有定论的发布记录；没有/读不到 → None。不调平台（中途重启后的恢复用）。"""
    try:
        raw = await base.kv_get(f"{run_key(draft)}:done")
        rec = json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None
    return rec if isinstance(rec, dict) else None


async def _query(run: _Run, uri: str, total: int) -> tuple[str, int, dict[str, Any]]:
    """查断点（空 PUT + Content-Range: bytes */总）→ ("done", total, 视频资源) / ("partial", 下一字节, {}) /
    ("expired", 0, {}) / ("unknown", 0, 原始响应：2xx 却解析不出视频 id) / ("error", 0, 原始响应)。401 → 刷新令牌后再查一次。"""
    for _ in range(2):
        st, b, h = await _req("PUT", uri, run.token, content=b"",
                              headers={"Content-Range": f"bytes */{total}", "Content-Length": "0"})
        if st in (200, 201):
            if b.get("id"):
                return "done", total, b
            return "unknown", 0, b          # YouTube 说「完成了」却没给出视频资源：不能当没传、也不能当传好
        if st == 308:
            return "partial", _range_next(h), {}
        if st == 404:
            return "expired", 0, {}
        if st == 401 and await run.fresh_token():
            continue
        return "error", st, b
    return "error", 401, {}


async def _upload(run: _Run, state: dict[str, Any], path: Path, total: int) -> dict[str, Any]:
    """按块传到底 → 视频资源。断线/5xx 退避后查断点接着传（官方协议·不是重新发布）；4xx = 永久失败（没建出视频）；
    最后一块发出后的任何意外 = 结果未知（不重开会话）。

    审计 A-B1：PUT 回 2xx 却解析不出视频 id（代理 / 边缘改写、响应半截、格式变了）——字节已被 YouTube 收下、视频很可能
    已经建出，**不能**按「永久失败」删会话放开再提交（老板再点一次 = 第二条视频、多扣一个名额）。先用会话状态核对一次：
    问出 id 就是成功；问不出一律「结果未知」（会话留着、占位不放·与「最后一块无回应」同口径）。没有 id 也没法查
    videos.list（那个接口要 id）——所以能核对的只有上传会话本身。"""
    uri = str(state["uri"])
    offset = 0

    async def _unknown() -> pm.PublishFailedError:
        # 标「最后一块发出过」：之后再提交只查断点、绝不重开会话（即便 2xx 来自中间某一块）
        run.sent = True
        if not state.get("final_sent"):
            state["final_sent"] = True
            await _state_put(run.key, state)
        return pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "upload", reason="result_unknown"),
                                     ambiguous=True)

    if state.get("started"):                     # 恢复/重试：先问 YouTube 收到了多少
        how, offset, body = await _query(run, uri, total)
        if how == "done":
            return body
        if how == "expired":
            raise _ExpiredError()
        if how == "unknown":
            raise await _unknown()
        if how == "error":
            offset = -1
    attempts = 0
    while True:
        if offset < 0:                           # 上一次没问到断点：退避后再问
            attempts += 1
            if attempts > UPLOAD_RETRIES:
                break
            await _sleep(min(2 ** attempts, 60))
            how, offset, body = await _query(run, uri, total)
            if how == "done":
                return body
            if how == "expired":
                raise _ExpiredError()
            if how == "unknown":
                raise await _unknown()
            if how == "error":
                offset = -1
                continue
        end = min(offset + CHUNK, total) - 1
        last = end >= total - 1
        if last and not state.get("final_sent"):
            state["final_sent"] = True           # **先**记下「最后一块发出过」，再发（之后没回应 = 结果未知）
            await _state_put(run.key, state)
        if last:
            run.sent = True
        data = await asyncio.to_thread(_read_chunk, path, offset, end - offset + 1)
        if not state.get("started"):
            state["started"] = True
            await _state_put(run.key, state)
        st, b, h = await _req("PUT", uri, run.token, content=data,
                              headers={"Content-Range": f"bytes {offset}-{end}/{total}"}, timeout=300.0)
        if st in (200, 201):
            if b.get("id"):
                return b
            # 2xx 没 id：核对一次会话状态——有 id 就成功；否则结果未知（不删会话、不放开再提交、不继续传）
            how, _next, body = await _query(run, uri, total)
            if how == "done":
                return body
            raise await _unknown()
        if st == 308:
            offset = _range_next(h)
            attempts = 0
            continue
        if st == 404:
            raise _ExpiredError()
        if st == 401 and await run.fresh_token():
            offset = -1 if attempts < UPLOAD_RETRIES else offset
            continue
        if st <= 0 or st in RETRY_STATUS or st == 429:
            attempts += 1
            if attempts > UPLOAD_RETRIES:
                break
            ra = _secs(h.get("retry-after"))
            await _sleep(float(ra) if 0 < ra <= 120 else min(2 ** attempts, 60))
            how, offset, body = await _query(run, uri, total)
            if how == "done":
                return body
            if how == "expired":
                raise _ExpiredError()
            if how == "unknown":
                raise await _unknown()
            if how == "error":
                offset = -1
            continue
        # 其它 4xx = 永久失败（官方）：没有建出视频 → 可以改好后重新提交
        await _state_del(run.key)
        raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "upload", st, b))
    if state.get("final_sent"):
        raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "upload", reason="result_unknown"),
                                    ambiguous=True)
    # 最后一块还没发出过：没有视频被建出；会话留着（重新提交同一条内容会从断点接着传）
    raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "upload", reason="network"))


async def _start_session(run: _Run, opts: dict[str, Any], total: int, mime: str) -> str:
    """开上传会话（只带元数据·还没有任何视频字节）。失败 = 没建出视频（不算结果未知）。"""
    params = {"uploadType": "resumable", "part": "snippet,status",
              "notifySubscribers": "true" if opts.get("notify", True) else "false"}
    headers = {"Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Length": str(total),
               "X-Upload-Content-Type": mime}
    for _ in range(2):
        st, b, h = await _req("POST", UPLOAD_URL, run.token, params=params, json_body=video_resource(run.draft, opts),
                              headers=headers, timeout=60.0)
        uri = str(h.get("location") or "")
        if st == 200 and _session_uri_ok(uri):
            return uri
        if st == 401 and await run.fresh_token():
            continue
        run.init_unsent = st < 0
        raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "session", max(st, 0), b))
    raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "session", reason="token_invalid"))


def _video_mime(path: Path) -> str:
    return {"mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm", "m4v": "video/mp4"}.get(
        path.suffix.lower().lstrip("."), "application/octet-stream")


# ── 上传完之后：隐私核对 / 处理结果 / 缩略图 ─────────────────────────────────────────
async def _check_processing(run: _Run, vid: str) -> tuple[str, str]:
    """看两眼处理结果 → ("ok"|"rejected"|"failed"|"unknown", 原因码)。没名额/查不到 = unknown（不当失败）。"""
    for wait in POLL_WAITS:
        await _sleep(wait)
        if not await _units(1):
            return "unknown", ""
        st, b, _h = await _req("GET", f"{API}/videos", run.token, params={"part": "status", "id": vid})
        items = b.get("items") if st == 200 else None
        s = _d(_d(items[0]).get("status")) if isinstance(items, list) and items else {}
        up = str(s.get("uploadStatus") or "")
        if up == "processed":
            return "ok", ""
        if up == "rejected":
            return "rejected", str(s.get("rejectionReason") or "")
        if up == "failed":
            return "failed", str(s.get("failureReason") or "")
    return "unknown", ""


def _cover_path(draft: dict[str, Any]) -> Path | None:
    """缩略图用的封面图：短视频 = 成片封面；图文 = 素材里的第一张图片（只认草稿里登记过的文件）。"""
    eid, did = int(draft["eid"]), int(draft["id"])
    v = draft.get("video") or {}
    if draft.get("kind") == "video" and v.get("cover"):
        return cs.safe_file(eid, did, str(v["cover"]).rsplit("/", 1)[-1], draft)
    m = next((x for x in draft.get("media") or [] if isinstance(x, dict) and x.get("kind") == "image"), None)
    return cs.safe_file(eid, did, str(m.get("name") or ""), draft) if m else None


def _thumb_bytes(src: Path) -> tuple[bytes, str] | None:
    """thumbnails.set 只收 JPEG/PNG·≤50MB。一律从像素重建（JPEG / PNG 同格式·其它转 JPEG 去透明白底）——图文稿拿第一张图当封面
    时，原图的 GPS / 机型 / 拍摄时间不跟着出去。读不了 / 太大 → None。"""
    try:
        import io

        from PIL import Image

        from poc_pharma.shared import image_privacy as ip
        buf = io.BytesIO()
        with Image.open(src) as im:
            fmt = str(im.format or "").upper()
            if fmt == "PNG":
                ip.save_png(im, buf, icc=ip.icc_of(im))
                mime = "image/png"
            else:
                ip.save_jpeg(im, buf, quality=ip.Q_PUBLISH if fmt == "JPEG" else 90, icc=ip.icc_of(im),
                             subsampling=ip.jpeg_sampling(im))
                mime = "image/jpeg"
        data = buf.getvalue()
        return (data, mime) if len(data) <= THUMB_MAX_BYTES else None
    except Exception:  # noqa: BLE001
        return None


async def _set_thumbnail(run: _Run, vid: str) -> str:
    """→ 给人看的提醒（空 = 设好了）。设不上不影响发布结果。"""
    if likely_shorts(run.draft):
        return MSG["thumb_shorts"]
    src = _cover_path(run.draft)
    got = await asyncio.to_thread(_thumb_bytes, src) if src is not None else None
    if got is None:
        return MSG["thumb_none"]
    if not await _units(50):                         # thumbnails.set 约 50 单位（官方）
        return MSG["thumb_failed"]
    data, mime = got
    st, b, _h = await _req("POST", THUMB_URL, run.token, params={"videoId": vid, "uploadType": "media"},
                           content=data, headers={"Content-Type": mime}, timeout=120.0)
    if st == 200:
        return ""
    reason = diagnose._yt_reason(b)[0]
    return MSG["thumb_unverified"] if st == 403 and reason != "quotaExceeded" else MSG["thumb_failed"]


# ── 发布 ─────────────────────────────────────────────────────────────────
def _manual(kind: str, note: str = "") -> dict[str, Any]:
    r = pm._result_manual(PLATFORM, kind)
    return {**r, **({"note": note} if note else {})}


def _fail(diag: dict[str, Any], note: str = "") -> dict[str, Any]:
    r = pm._result_fail(diag)
    return {**r, **({"note": note} if note else {})}


async def publish(draft: dict[str, Any]) -> dict[str, Any]:
    """发一条到 YouTube。返回 {ok, post_id, link, at, note?, warn?} / {ok:False, manual:True, …}（没调用平台·留给人手动发）/
    {ok:False, error, next, kind, code, note?}。绝不抛。"""
    try:
        return await _publish(draft)
    except pm.PublishFailedError as f:
        return _fail(f.diag)
    except Exception as exc:  # noqa: BLE001
        print(f"[publish] youtube 发布异常: {type(exc).__name__}")
        return _fail(diagnose.publish_diagnose(PLATFORM, "publish", reason="other"))


async def _publish(draft: dict[str, Any]) -> dict[str, Any]:
    eid = int(draft["eid"])
    if not usable(await connection_public(eid)):
        return _manual("not_connected")                          # 没连/授权已失效：绝不调用平台
    rep = await pm.recheck(draft)
    if not rep.get("ok"):
        return _fail(diagnose.publish_diagnose(PLATFORM, "guard", reason="guard_blocked"))
    if not rep.get("auto_publish_ok"):
        return _manual("review_pending")
    probs = option_problems(draft)
    if probs:
        return _manual("yt_options", probs[0])
    if not consent_ok(draft):
        return _manual("yt_options", MSG["consent_missing"])
    opts = youtube_opts(draft) or {}
    items = pm.media_items(draft, PLATFORM)                      # 文件找不到 → media_missing（不调平台）
    pm._rule_gate(PLATFORM, draft, items)                        # 规则表硬性要求（按真实文件算）
    item = next(it for it in items if it["kind"] == "video")
    path: Path = item["path"]
    total = path.stat().st_size
    run = _Run(draft)
    done = await base.kv_get(f"{run.key}:done")
    if done:
        try:
            return {"ok": True, "dedup": True, **json.loads(done)}
        except ValueError:
            pass
    if not await pm._claim(f"{run.key}:run"):
        return _fail(diagnose.publish_diagnose(PLATFORM, "gate", reason="in_progress"))
    try:
        _rec, token, diag = await ensure_fresh(eid)
        if not token:
            await pm._unclaim(f"{run.key}:run")
            return _fail(diag or diagnose.publish_diagnose(PLATFORM, "token", reason="token_invalid"))
        run.token = token
        state = await _state_get(run.key)
        if state is not None and int(state.get("total") or -1) != total:
            await _state_del(run.key)
            state = None
        restarted = False
        while True:
            if state is None:                                    # 没有可续的会话：领名额 → 开新会话
                got, q = await quota_claim("upload", privacy=effective_privacy(opts), sched=scheduled(opts))
                if got == "denied":
                    await pm._unclaim(f"{run.key}:run")
                    return _fail(diagnose.publish_diagnose(PLATFORM, "quota", reason="yt_quota"))
                if got == "locked" or (got == "offline" and opts.get("privacy") == "public"):
                    # 中央说现在不能直接公开（审核/实测前）；中央不通时也不冒险发公开（被锁私密不能申诉）
                    await pm._unclaim(f"{run.key}:run")
                    return _fail(diagnose.publish_diagnose(PLATFORM, "quota",
                                                           reason="yt_public_locked" if got == "locked" else "network"))
                try:
                    uri = await _start_session(run, opts, total, _video_mime(path))
                except pm.PublishFailedError:
                    if run.init_unsent:                          # 确定没发出去（连不上）：名额退回；发出去了 = 名额已用（不退）
                        await quota_release(str(q.get("ticket") or ""))
                    raise
                state = {"uri": uri, "total": total, "final_sent": False, "started": False, "at": int(time.time())}
                await _state_put(run.key, state)
            else:
                run.sent = bool(state.get("final_sent"))
            try:
                video = await _upload(run, state, path, total)
                break
            except _ExpiredError:
                await _state_del(run.key)
                if state.get("final_sent") or restarted:
                    # 最后一块发出过、会话又过期了：传没传完不知道 → 结果未知（请到 YouTube Studio 核对·不再开新会话）
                    if state.get("final_sent"):
                        raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "upload",
                                                                              reason="result_unknown"),
                                                    ambiguous=True) from None
                    raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "upload",
                                                                          reason="network")) from None
                state, restarted = None, True                    # 明确没传完就过期了：重开一次会话（没有视频被建出）
        vid = str(video.get("id") or "")
        res: dict[str, Any] = {"post_id": vid, "link": watch_url(vid), "at": _now(), "platform": PLATFORM}
        await base.kv_set(f"{run.key}:done", json.dumps(res, ensure_ascii=False), DONE_TTL)   # 先记下：之后绝不再传
        await _state_del(run.key)
        _log("content_auto_published", platform=PLATFORM, draft=run.did, eid=run.eid)
        s = _d(video.get("status"))
        warn = ""
        if opts.get("privacy") == "public" and not scheduled(opts) and s.get("privacyStatus") == "private":
            warn = MSG["note_locked"]                            # 「未审核项目上传锁私密」实测信号
        up = str(s.get("uploadStatus") or "")
        state2, why = ("rejected", str(s.get("rejectionReason") or "")) if up == "rejected" else \
            ("failed", str(s.get("failureReason") or "")) if up == "failed" else await _check_processing(run, vid)
        if state2 in ("rejected", "failed"):
            r = await base.redis()
            await r.delete(f"{run.key}:done")                    # 平台明确说没通过：改好后可以重新提交
            await pm._unclaim(f"{run.key}:run")
            d2 = diagnose.publish_diagnose(PLATFORM, "status", 200, {"yt_upload": why or state2})
            _log("content_auto_publish_failed", platform=PLATFORM, draft=run.did, kind=d2.get("kind"))
            return _fail(d2)
        if opts.get("thumbnail") == "cover":
            t = await _set_thumbnail(run, vid)
            warn = warn or t
        res["note"] = MSG["note_scheduled"] if scheduled(opts) else MSG["note_processing"]
        if warn:
            res["warn"] = warn
        await base.kv_set(f"{run.key}:done", json.dumps(res, ensure_ascii=False), DONE_TTL)
        await pm._unclaim(f"{run.key}:run")
        return {"ok": True, **res}
    except pm.PublishFailedError as f:
        if not f.ambiguous:
            await pm._unclaim(f"{run.key}:run")                  # 明确没发出去：允许改好后重新提交
        _log("content_auto_publish_failed", platform=PLATFORM, draft=run.did, kind=f.diag.get("kind"))
        return _fail(f.diag)
    except Exception as exc:  # noqa: BLE001
        if not run.sent:
            await pm._unclaim(f"{run.key}:run")
        print(f"[publish] youtube 发布异常: {type(exc).__name__}")
        return _fail(diagnose.publish_diagnose(PLATFORM, "publish", reason="result_unknown" if run.sent else "other"))


async def publish_youtube(draft: dict[str, Any]) -> dict[str, Any]:
    return await publish(draft)


# ── 预览确认面板 / 草稿编辑要的「频道信息」（前端每次打开 YouTube 确认面板都调）─────────────────────
async def _cached_meta(eid: int, token: str, country: str, hl: str) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """类别（videoCategories.list·只要能选的）与语言（i18nLanguages.list）——本机缓存一天，省配额。"""
    key = f"ytmeta:{int(eid)}:{hl}"
    raw = await base.kv_get(key)
    if raw:
        try:
            d = json.loads(raw)
            return list(d.get("categories") or []), list(d.get("languages") or [])
        except ValueError:
            pass
    if not await _units(2):
        return [], []
    st1, b1, _h1 = await _req("GET", f"{API}/videoCategories", token,
                              params={"part": "snippet", "regionCode": country or "US", "hl": hl}, timeout=20.0)
    cats = []
    for it in (b1.get("items") or []) if st1 == 200 else []:
        sn = _d(_d(it).get("snippet"))
        cid = str(_d(it).get("id") or "")
        if sn.get("assignable") and re.match(r"^\d{1,4}$", cid):
            cats.append({"id": cid, "title": str(sn.get("title") or cid)[:60]})
    st2, b2, _h2 = await _req("GET", f"{API}/i18nLanguages", token, params={"part": "snippet", "hl": hl}, timeout=20.0)
    langs = []
    for it in (b2.get("items") or []) if st2 == 200 else []:
        sn = _d(_d(it).get("snippet"))
        code = str(sn.get("hl") or "")
        if re.match(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,2}$", code):
            langs.append({"hl": code, "name": str(sn.get("name") or code)[:60]})
    if st1 == 200 and st2 == 200:
        await base.kv_set(key, json.dumps({"categories": cats, "languages": langs}, ensure_ascii=False), META_TTL)
    return cats, langs


async def channel_info(eid: int, draft: dict[str, Any], *, lang: str = "zh") -> dict[str, Any]:
    """YouTube 每帖确认面板的数据。没连接 / 多企业共享部署 → 不调平台，connected=false。
    连了 → 频道（授权时现查并存下的·政策要求显示发到哪个频道）+ 今天的发布名额 + 类别/语言选项（现查·缓存一天）
    + 问题清单（含「审核前只能不公开/私享」）。令牌或现查失败只影响类别/语言选项，**不挡老板确认**（频道名用存下的）。"""
    opts = youtube_opts(draft)
    pub = await connection_public(int(eid))
    out: dict[str, Any] = {
        "connected": pub is not None, "options": opts or default_opts(), "options_saved": opts is not None,
        "channel": {"title": "", "custom_url": "", "thumb_url": "", "channel_id": ""},
        "problems": option_problems(draft), "consent": consent_ok(draft), "allow_public": None,
        "shorts": likely_shorts(draft), "scheduled": scheduled(opts), "categories": [], "languages": [],
        "quota": None, "certify": MSG["certify"], "shorts_hint": MSG["shorts_hint"], "quota_hint": MSG["quota_hint"],
        "kids_note": MSG["kids_note"],
        "links": {"terms": YT_TERMS_URL, "guidelines": YT_GUIDELINES_URL, "studio": YT_STUDIO_URL},
        "error": None, "fetched_at": _now(),
    }
    if pub is None:
        return out
    a = pub.get("assets") or {}
    out["channel"].update(title=str(a.get("channel_title") or pub.get("label") or ""),
                          custom_url=str(a.get("custom_url") or ""), thumb_url=str(a.get("thumb_url") or ""),
                          channel_id=str(a.get("channel_id") or ""))
    ap = await public_allowed()
    out["allow_public"] = ap
    out["problems"] = option_problems(draft, allow_public=ap)
    q = await quota_view()
    if q is not None:
        out["quota"] = {k: q.get(k) for k in ("left", "used", "share", "reset_at")}
    rec, token, diag = await ensure_fresh(int(eid))
    if not token:
        out["error"] = diag
        return out
    hl = _HL.get(lang, "zh-CN")
    out["categories"], out["languages"] = await _cached_meta(int(eid), token, str(a.get("country") or ""), hl)
    return out


# ── 断开：中央不通时本机直接请 Google 作废（撤销不需要 client secret·政策：用户撤销后要立即撤销令牌）──────────
async def revoke_direct(token: str) -> bool:
    if not token:
        return False
    try:
        async with base.http_client(timeout=10.0) as c:
            r = await c.post(REVOKE_URL, data={"token": token},
                             headers={"Content-Type": "application/x-www-form-urlencoded"})
            return bool(r.status_code == 200)
    except Exception as exc:  # noqa: BLE001
        print(f"[publish] YouTube 撤销失败: {type(exc).__name__}")
        return False


async def forget_cache(eid: int) -> None:
    """断开/授权失效后删本机缓存的 YouTube 数据（类别/语言选项）。"""
    try:
        r = await base.redis()
        for hl in set(_HL.values()):
            await r.delete(f"ytmeta:{int(eid)}:{hl}")
    except Exception:  # noqa: BLE001
        pass


# 登记进 publish_approval.ADAPTERS（抖音/小红书/公众号/朋友圈永远不在这里）
ADAPTER_FUNCS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]] = {"youtube": publish_youtube}
# 登记进 publish_approval.DONE_LOOKUPS（中途重启后的恢复：只读本机记录·不调平台）
DONE_FUNCS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]] = {"youtube": done_record}
