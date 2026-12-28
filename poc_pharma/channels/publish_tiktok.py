"""TikTok 官方接口自动发布。

走 TikTok API for Business 的 Accounts API（business-api.tiktok.com）。publish_approval 批准执行时调这里
（ADAPTER_FUNCS 登记进 publish_approval.ADAPTERS）。**绝不绕过审批**：只有「老板确认过、内容指纹没变、正在发布中」的
草稿会走到这里；本模块再做这些自查才真调平台：
  1. 连了吗（本机有 TikTok 发布授权、解得开）——没连 = 一次都不调平台，结果写「未连接，可下载素材包手动发布」；
  2. 发布安全闸再过一遍（与 Meta 三家同一个 publish_meta.recheck）；没通过不发；审查员不可用不自动发；
  3. TikTok 每帖选项齐全且合规（可见范围由人选过、商业披露至少勾一项、视频不带片尾品牌卡……）——不齐 = 不调用、留给人手动发；
  4. 老板在预览里确认过**这一份**选项（results.tiktok_consent 的指纹 = 当前内容指纹，选项逐字段相同）——否则不调用；
  5. 发布前**现查**账号发帖设置（/business/video/settings/）：可见范围还在可选项里、关掉的互动没被打开、视频没超过账号最长时长；
  6. 幂等：同一草稿 × 同一份 TikTok 会露出的内容（不含平台列表与别家选项）发出去过就回上次结果；发布请求被 TikTok 接收后（拿到 share_id）先记下，之后无论发生什么
     都只查状态、绝不再发（发布那一步不自动重试；结果未知 = 请人到 TikTok 核对）。

令牌：访问令牌 1 天、刷新令牌 1 年；刷新要应用密钥 → 经中央无状态代理（gateway/tiktok_broker.py·中央不存客户令牌）。
本机加密存两把令牌（creds 发布表 chanpub:*·键 tiktok_publish）；令牌只放请求头 Access-Token，绝不进网址、日志、结果。
媒体：TikTok 只从**已验证归属的域名**拉取素材 → 默认一律走中央媒体中转（中央域名由我方在 TikTok 后台验证一次）；
本机公网域名也验证过时设 TIKTOK_LOCAL_MEDIA_VERIFIED=1 才用本机地址。
限额：每账号每分钟 6 帖、每天 15 帖（与该账号其他发布工具共用）——不写死，按接口错误码/发布失败原因翻人话；
应用总调用额度所有客户共用 → 每次发布前向中央领号（/channels/tiktok/permit·中央不通时放行，平台限额仍是硬闸）。
首期不接美国账号：TikTok 接口拿不到账号所在地区（/business/get/ 只有粉丝地区分布），识别不了就不硬判——连接页与选项里写明。

官方依据（TikTok API for Business v1.3·逐条回官方文档核对）：
- 发视频 POST /business/video/publish/ https://business-api.tiktok.com/portal/docs?id=1762228496095234
  （business_id=open_id；video_url=已验证归属网址·建议有效 ≥30 分钟；mp4/mov/webm·≤1GB·3~600 秒·宽高 ≥360·23~60 帧；
   post_info 必填：caption ≤2200（UTF-16）·is_brand_organic / is_branded_content 必填·disable_comment/duet/stitch·
   is_ai_generated·upload_to_draft（为真时其它字段全忽略·要 video.upload 权限）；**此接口只发公开视频，没有可见范围参数**；
   每账号每分钟 6 条、每天最多 15 条；返回 share_id）
- 发图集 POST /business/photo/publish/ https://business-api.tiktok.com/portal/docs?id=1803630424390658
  （photo_images ≤35 个已验证网址·JPG/JPEG/WebP·≤1080×1920 或 1920×1080·单张 ≤20MB；post_info.privacy_level 必填·
   取值以 privacy_level_options 为准；title ≤90、caption ≤4000（UTF-16）；disable_comment；is_draft；auto_add_music）
- 账号发帖设置 GET /business/video/settings/ https://business-api.tiktok.com/portal/docs?id=1816387951979521
  （privacy_level_options / comment_disabled / duet_disabled / stitch_disabled / max_video_post_duration_sec）
- 发布状态 GET /business/publish/status/ https://business-api.tiktok.com/portal/docs?id=1816387106635778
  （PROCESSING_DOWNLOAD / PUBLISH_COMPLETE / FAILED+reason / SEND_TO_USER_INBOX；post_ids 最多晚 3 分钟出）
- 账号资料 GET /business/get/ https://business-api.tiktok.com/portal/docs?id=1762228399168514
- 发布失败原因表 https://business-api.tiktok.com/portal/docs?id=1810515090228226 ；返回码 https://business-api.tiktok.com/portal/docs?id=1737172488964097
- 网址归属验证 https://business-api.tiktok.com/portal/docs?id=1769324038780930
- 发布界面规范（现查账号信息/可见范围人工选无默认/互动不默认勾/商业披露/声明/预览/明确同意/不加水印）
  https://developers.tiktok.com/doc/content-sharing-guidelines
- 令牌与刷新 https://business-api.tiktok.com/portal/docs?id=1738084387220481
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from poc_pharma.channels import base, connect, creds, diagnose
from poc_pharma.channels import publish_meta as pm
from poc_pharma.channels.publish_media import MediaSession
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import platform_rules

PLATFORM = "tiktok"
CRED = "tiktok_publish"
API = "https://business-api.tiktok.com/open_api/v1.3"
# 字数 / 张数 / 时长等上限在 shared.platform_rules 规则表（内容中心、提交审批、这里同一份）；下面的常量从规则表取，不另写数值
VIDEO_MIN_S = float(platform_rules.limit(PLATFORM, "video_min_s"))
VIDEO_CAPTION_MAX = platform_rules.limit(PLATFORM, "text_max", part="caption")
PHOTO_TITLE_MAX = platform_rules.limit(PLATFORM, "text_max", part="title")
PHOTO_CAPTION_MAX = platform_rules.limit(PLATFORM, "text_max", part="body_tags")
PHOTO_MAX = platform_rules.limit(PLATFORM, "photo_max")
# 素材一律经中央媒体中转给 TikTok（只认已验证归属的域名）：中转对每家企业同时存放的文件数有上限 →图集张数按「TikTok 最
# 多 35 张」与「中转上限」取小（中转上限由中央调到 ≥40）
RELAY_MAX_FILES = 40
PHOTO_LIMIT = min(PHOTO_MAX, RELAY_MAX_FILES)
PHOTO_BOX_PORTRAIT, PHOTO_BOX_LANDSCAPE = (1080, 1920), (1920, 1080)
PHOTO_MIN_SIDE = platform_rules.limit(PLATFORM, "image_min_side")
PHOTO_MAX_BYTES = 20 * 1024 * 1024
REFRESH_MARGIN_S = 600                 # 访问令牌离到期不足 10 分钟：用前先刷新
PROACTIVE_REFRESH_S = 7 * 3600         # 6 小时体检时：不足 7 小时就顺手刷新（发布时少等一步）
REAUTH_WARN_S = 14 * 86400             # 刷新令牌（1 年）到期前 14 天提醒老板重新授权
MEDIA_TTL = 3600                       # 本机签名地址（只在 TIKTOK_LOCAL_MEDIA_VERIFIED=1 时用）：TikTok 建议 ≥30 分钟
INFLIGHT_TTL = 6 * 3600
DONE_TTL = 90 * 86400
POLL_WAITS: tuple[float, ...] = (5, 5, 10, 10, 15, 15, 30, 30, 30, 60, 60, 60, 60, 60, 60, 60, 60)   # ≈10.5 分钟
RETRY_WAITS: tuple[float, ...] = (2, 6)
PERMIT_CALLS = 14                      # 一次发布预计调用次数（设置 1 + 发布 1 + 状态轮询）
_RETRY_CODES = (50000, 50002, 51305)
_USERNAME = re.compile(r"^[A-Za-z0-9._]{1,64}$")
_POST_ID = re.compile(r"^[0-9]{6,32}$")
MUSIC_USAGE_URL = "https://www.tiktok.com/legal/page/global/music-usage-confirmation/en"
BC_POLICY_URL = "https://www.tiktok.com/legal/page/global/bc-policy/en"

# 界面固定文字（中文原文·英/马译文在前端 i18n 词典·test_publish_tiktok_1018 锁）
PRIVACY_LABELS: dict[str, str] = {"PUBLIC_TO_EVERYONE": "所有人", "MUTUAL_FOLLOW_FRIENDS": "互关好友",
                                  "FOLLOWER_OF_CREATOR": "粉丝", "SELF_ONLY": "仅自己"}
LABELS: dict[str, str] = {"privacy_level": "谁可以看这条", "allow_comment": "允许评论", "allow_duet": "允许合拍",
                          "allow_stitch": "允许拼接", "commercial": "商业内容披露", "your_brand": "你的品牌",
                          "branded_content": "品牌合作", "ai_generated": "AI 生成标注", "to_draft": "发到 TikTok 草稿箱"}
MSG: dict[str, str] = {
    "no_opts": "还没有设置 TikTok 发布选项（可见范围、互动、商业内容披露）",
    "text_only": "TikTok 不能只发文字，请加图片或视频",
    "mixed": "TikTok 一帖不能同时放图片和视频",
    "multi_video": "TikTok 一帖只能发一个视频",
    "too_many_photos": "TikTok 图集一帖最多 35 张图片",
    "photo_too_small": "TikTok 图片的长和宽都要至少 360 像素",
    "privacy_missing": "请选择 TikTok 可见范围（必须由人手动选择，没有默认值）",
    "video_public_only": "TikTok 企业接口发视频只能设为「所有人」可见；不想公开可以改选「发到 TikTok 草稿箱」，"
                         "在 TikTok App 里自己选可见范围",
    "commercial_pick": "已打开「商业内容披露」：请至少勾选「你的品牌」或「品牌合作」中的一项",
    "branded_private": "品牌合作内容的可见范围不能设为「仅自己」",
    "watermark": "TikTok 不允许在内容里加品牌名、标志、水印或链接：请把成片的片尾品牌卡设为「不要」后重新成片",
    "video_caption_long": "TikTok 视频正文（含标题和话题）最多 2200 字，请精简",
    "photo_title_long": "TikTok 图集标题最多 90 字，请精简",
    "photo_caption_long": "TikTok 图集正文（含话题）最多 4000 字，请精简",
    "privacy_unavailable": "所选的可见范围这个 TikTok 账号现在不能用，请重新选择",
    "comment_off": "这个 TikTok 账号在 App 里关闭了评论，不能打开「允许评论」",
    "duet_off": "这个 TikTok 账号在 App 里关闭了合拍，不能打开「允许合拍」",
    "stitch_off": "这个 TikTok 账号在 App 里关闭了拼接，不能打开「允许拼接」",
    "too_long_for_account": "视频超过了这个 TikTok 账号允许的最长时长，请剪短后重新成片",
    "too_short": "TikTok 视频至少要 3 秒",
    "fps_range": "TikTok 视频帧率要在 23～60 帧之间：请重新生成视频（会自动按 TikTok 的范围出一版）",
    "draft_scope": "这个 TikTok 授权没有「上传到草稿箱」权限：请重新连接 TikTok 并同意该权限，或改为直接发布",
    "consent_missing": "老板还没有在预览里确认这份 TikTok 发布选项",
    "note_inbox": "已发到 TikTok 草稿箱：请在 TikTok App 的收件箱通知里打开，确认后发布",
    "note_processing": "TikTok 发布后需要几分钟处理，之后才会出现在账号主页",
    "note_relay": "图片和视频要经服务商中心临时中转给 TikTok：中转暂时不可用，或单个文件太大（约 95MB 以内）",
    "warn_multi": "这条内容同时发到了多个平台：TikTok 不鼓励直接搬运其他平台的内容，下次最好为各平台微调文案",
    "us_note": "首期暂不支持美国地区的 TikTok 账号：TikTok 接口不提供账号所在地区，系统无法自动识别，请不要连接美国地区的账号",
    "decl_music": "发布即表示你同意 TikTok 的《音乐使用确认》",
    "decl_branded": "发布即表示你同意 TikTok 的《品牌内容政策》和《音乐使用确认》",
    "label_your_brand": "你的内容会被标注为「推广内容」",
    "label_branded": "你的内容会被标注为「付费合作」",
    "commercial_hint": "需要说明这条内容是推广你自己、第三方，还是两者都有",
    "ai_note": "打开后，TikTok 会把这条标注为「创作者标注为 AI 生成」，发出后不能再改",
    "ai_photo_na": "TikTok 图集接口没有 AI 生成标注项",
    "draft_note": "发到 TikTok 草稿箱时，可见范围、互动、商业披露和 AI 标注由创作者在 TikTok App 里设置后发布；"
                  "视频的正文也要在 App 里填写",
}


async def _sleep(seconds: float) -> None:
    """可替换的等待（单测换成立即返回）。"""
    await asyncio.sleep(seconds)


def _now() -> str:
    from datetime import UTC, datetime
    return datetime.now(UTC).isoformat(timespec="seconds")


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


# ── 草稿形状 / 选项校验（纯函数·内容中心与适配器共用）──────────────────────────────
def tiktok_opts(draft: dict[str, Any]) -> dict[str, Any] | None:
    po = draft.get("platform_opts")
    t = po.get("tiktok") if isinstance(po, dict) else None
    return dict(t) if isinstance(t, dict) else None


def media_counts(draft: dict[str, Any]) -> tuple[int, int]:
    """(图片数, 视频数)。短视频 = 成片一个；图文 = 素材里的图片/视频（音频不算）。"""
    if draft.get("kind") == "video":
        return (0, 1) if (draft.get("video") or {}).get("mp4") else (0, 0)
    imgs = vids = 0
    for m in draft.get("media") or []:
        if isinstance(m, dict) and m.get("kind") == "image":
            imgs += 1
        elif isinstance(m, dict) and m.get("kind") == "video":
            vids += 1
    return imgs, vids


def post_type(draft: dict[str, Any]) -> str:
    """video / photo / mixed（图片和视频混着）/ ""（只有文字）。"""
    i, v = media_counts(draft)
    if i and v:
        return "mixed"
    return "video" if v else "photo" if i else ""


def video_duration(draft: dict[str, Any]) -> float | None:
    if draft.get("kind") == "video":
        d = (draft.get("video") or {}).get("duration")
    else:
        d = next((m.get("dur") for m in draft.get("media") or [] if isinstance(m, dict) and m.get("kind") == "video"),
                 None)
    try:
        return float(d) if d else None
    except (TypeError, ValueError):
        return None


utf16_len = platform_rules.utf16_len      # TikTok 字数口径（UTF-16 编码单元）·与规则表同一份


def photo_texts(draft: dict[str, Any]) -> tuple[str, str]:
    """图集：标题单独一栏（≤90），正文 = 正文 + 话题（≤4000）——与规则表 title / body_tags 同一段文字。"""
    return platform_rules.part_text(draft, "title"), platform_rules.part_text(draft, "body_tags")


def option_problems(draft: dict[str, Any], *, settings: dict[str, Any] | None = None,
                    scopes: list[str] | None = None) -> list[str]:
    """这条草稿发到 TikTok 前还差什么（人话·固定表）。settings=账号发帖设置（现查才有）·scopes=授权范围（连了才有）。
    素材/字数这些结构性要求按 shared.platform_rules 规则表判定（与内容中心每平台一块、Meta 三家同一套判定），
    问题文字沿用本模块 MSG 的原文（规则表每项登记了对应的 msg 键）；其后是 TikTok 每帖选项的问题。"""
    out: list[str] = [MSG[str(r["msg"])] for r in platform_rules.evaluate(PLATFORM, platform_rules.facts(draft, PLATFORM))
                      if not r["ok"] and r["msg"]]
    pt = post_type(draft)
    dur = video_duration(draft) if pt == "video" else None
    o = tiktok_opts(draft)
    if not o:
        out.append(MSG["no_opts"])
        return list(dict.fromkeys(out))
    to_draft, level = bool(o.get("to_draft")), o.get("privacy_level")
    video_draft = to_draft and pt == "video"        # 视频发草稿箱：接口忽略其它字段，可见范围由创作者在 App 里选
    if level is None and not video_draft:
        out.append(MSG["privacy_missing"])
    elif pt == "video" and not to_draft and level != "PUBLIC_TO_EVERYONE":
        out.append(MSG["video_public_only"])
    if o.get("commercial") and not (o.get("your_brand") or o.get("branded_content")):
        out.append(MSG["commercial_pick"])
    if o.get("commercial") and o.get("branded_content") and level == "SELF_ONLY" and not video_draft:
        out.append(MSG["branded_private"])
    if to_draft and scopes is not None and "video.upload" not in scopes:
        out.append(MSG["draft_scope"])
    if settings:
        options = settings.get("privacy_level_options")
        if level and not video_draft and isinstance(options, list) and level not in options:
            out.append(MSG["privacy_unavailable"])
        if o.get("allow_comment") and settings.get("comment_disabled") is True:
            out.append(MSG["comment_off"])
        if pt == "video" and o.get("allow_duet") and settings.get("duet_disabled") is True:
            out.append(MSG["duet_off"])
        if pt == "video" and o.get("allow_stitch") and settings.get("stitch_disabled") is True:
            out.append(MSG["stitch_off"])
        mx = settings.get("max_video_post_duration_sec")
        if pt == "video" and dur is not None and isinstance(mx, (int, float)) and mx > 0 and dur > float(mx):
            out.append(MSG["too_long_for_account"])
    return list(dict.fromkeys(out))


def consent_ok(draft: dict[str, Any]) -> bool:
    """老板在预览里确认的是**这一份**：确认时记下的指纹 = 当前内容指纹，选项逐字段相同。"""
    c = (draft.get("results") or {}).get("tiktok_consent")
    if not isinstance(c, dict):
        return False
    return bool(draft.get("content_hash")) and c.get("hash") == draft.get("content_hash") \
        and c.get("hash") == cs.content_hash(draft) and c.get("opts") == tiktok_opts(draft)


def skipped(draft: dict[str, Any]) -> bool:
    """老板确认时选了「这次 TikTok 先手动发」（记录绑定这一份内容指纹·内容改了重提就失效）。"""
    k = (draft.get("results") or {}).get("tiktok_skip")
    return isinstance(k, dict) and bool(k.get("hash")) and k.get("hash") == draft.get("content_hash") \
        and k.get("hash") == cs.content_hash(draft)


def declaration(opts: dict[str, Any] | None) -> str:
    """发布前声明（规范原文对应）：勾了品牌合作 → 品牌内容政策 + 音乐使用确认；否则只有音乐使用确认。"""
    o = opts or {}
    return MSG["decl_branded"] if o.get("commercial") and o.get("branded_content") else MSG["decl_music"]


# ── 连接状态 ───────────────────────────────────────────────────────────────
async def connection_public(eid: int) -> dict[str, Any] | None:
    from poc_pharma.shared import tenant
    if tenant.is_multi_tenant_sync():
        return None
    return (await creds.load_all_publish_public(int(eid))).get(CRED)


async def auto_ready(eid: Any) -> bool:
    """本企业连了 TikTok 自动发布（哪怕自检暂时异常）→ 提交/确认时就要求把 TikTok 选项设齐、老板逐项确认。
    没连 → TikTok 走手动（素材包 + 人在 App 里发），不强求这些选项。不调平台。"""
    try:
        return bool(eid) and await connection_public(int(eid)) is not None
    except Exception:  # noqa: BLE001
        return False


async def scopes_of(eid: Any) -> list[str] | None:
    try:
        pub = await connection_public(int(eid)) if eid else None
    except Exception:  # noqa: BLE001
        pub = None
    return [str(s) for s in pub.get("scopes") or []] if pub else None


# ── HTTP（令牌只放请求头 Access-Token）──────────────────────────────────────────
async def _req(method: str, path: str, token: str, *, params: dict[str, Any] | None = None,
               json_body: dict[str, Any] | None = None, timeout: float = 30.0) -> tuple[int, dict[str, Any]]:
    headers = {"Access-Token": token}
    if json_body is not None:
        headers["Content-Type"] = "application/json"
    try:
        async with base.http_client(timeout=timeout) as c:
            r = await c.request(method, f"{API}{path}", params=params, json=json_body, headers=headers)
            try:
                body = r.json() or {}
            except ValueError:
                body = {}
            return r.status_code, body if isinstance(body, dict) else {}
    except Exception as exc:  # noqa: BLE001 - 只打类型名
        print(f"[publish] TikTok 请求失败: {type(exc).__name__}")
        return 0, {}


def tt_ok(st: int, d: dict[str, Any]) -> bool:
    return st == 200 and d.get("code") == 0


def _data(d: dict[str, Any]) -> dict[str, Any]:
    v = d.get("data")
    return v if isinstance(v, dict) else {}


def _rejected(status: int, body: dict[str, Any], kind: str) -> bool:
    """发布请求是不是被 TikTok 明确拒绝、没受理（没拿到 share_id）：诊断类别属于明确拒绝，或 4 万段参数校验错误
    （HTTP 200 + code 40000~49999）；平台侧故障/维护/网络（platform_error/network）一律算结果未知。"""
    if kind in ("platform_error", "network"):
        return False
    if diagnose.publish_rejected(kind):
        return True
    code = body.get("code")
    return status == 200 and isinstance(code, int) and not isinstance(code, bool) and 40000 <= code < 50000


async def _call(step: str, method: str, path: str, token: str, *, publish: bool = False, attempts: int = 3,
                **kw: Any) -> dict[str, Any]:
    """成功 → data；失败 → PublishFailedError。查询类步骤：网络/限流/平台临时故障重试；发布那一步绝不重试——
    没收到回应或平台侧故障 = 结果未知（ambiguous）。"""
    n = 1 if publish else max(1, attempts)
    for i in range(n):
        st, b = await _req(method, path, token, **kw)
        if tt_ok(st, b):
            return _data(b)
        if publish:
            # 发布那一步：只有平台明确拒绝才算没发出去；平台侧故障/维护/没回应/认不出的错误 → 结果未知（绝不重试）
            diag = diagnose.publish_diagnose(PLATFORM, step, st, b) if st else {}
            if st == 0 or st >= 500 or b.get("code") in _RETRY_CODES \
                    or not _rejected(st, b, str(diag.get("kind") or "")):
                raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, reason="result_unknown"),
                                            ambiguous=True)
            raise pm.PublishFailedError(diag)
        if diagnose.tiktok_retryable(st, b) and i + 1 < n:
            await _sleep(RETRY_WAITS[min(i, len(RETRY_WAITS) - 1)])
            continue
        raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, st, b))
    raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, reason="network"))   # pragma: no cover


async def account_settings(token: str, open_id: str) -> tuple[int, dict[str, Any]]:
    return await _req("GET", "/business/video/settings/", token, params={"business_id": open_id})


async def account_profile(token: str, open_id: str) -> tuple[int, dict[str, Any]]:
    """账号昵称/用户名/头像（头像是 TikTok 给的临时地址·带过期参数）。没有 user.info.username 权限时退回只取昵称。"""
    st, d = await _req("GET", "/business/get/", token, params={
        "business_id": open_id, "fields": json.dumps(["display_name", "username", "profile_image"])})
    if not tt_ok(st, d) and d.get("code") in (40001, 40125):
        st, d = await _req("GET", "/business/get/", token, params={
            "business_id": open_id, "fields": json.dumps(["display_name", "profile_image"])})
    return st, d


# ── 令牌：用前保鲜（刷新经中央无状态代理）───────────────────────────────────────────
def _secs(v: Any) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


async def ensure_fresh(eid: int, *, margin: int = REFRESH_MARGIN_S,
                       ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
    """→ (连接记录, 能用的访问令牌, 失败诊断)。没连接 → (None, "", None)。
    访问令牌离到期不足 margin 秒 → 带刷新令牌经中央刷新（中央加应用密钥转发·不留存）→ 加密存回本机。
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
        return rec, "", await diagnose.tiktok_diagnose("refresh", reason="token_invalid")
    lock = f"ttrefresh:{int(eid)}"
    if not await connect._lock(lock, 60):        # 别的请求正在刷：等它一会儿，读它刷好的
        for _ in range(10):
            await _sleep(0.5)
            again = await creds.load(int(eid), CRED)
            s2 = (again or {}).get("secrets") or {}
            if again and s2.get("token") and int(again.get("expires_at") or 0) - time.time() > margin:
                return again, str(s2["token"]), None
        return (rec, str(sec["token"]), None) if exp > now + 30 else \
            (rec, "", await diagnose.tiktok_diagnose("refresh", reason="network"))
    try:
        st, d = await connect._broker("POST", "/channels/tiktok/refresh", {"refresh_token": sec["refresh"]},
                                      timeout=20.0)
        new = str(d.get("access_token") or "") if st == 200 and d.get("status") == "ok" else ""
        if new:
            t = int(time.time())
            rec2 = {k: v for k, v in rec.items() if k != "secrets"}
            assets = dict(rec2.get("assets") or {})
            rexp = _secs(d.get("refresh_token_expires_in"))
            if rexp:
                assets["refresh_expires_at"] = t + rexp
            scope = [s.strip() for s in str(d.get("scope") or "").split(",") if s.strip()]
            rec2.update(assets=assets, expires_at=t + (_secs(d.get("expires_in")) or 86400), refreshed_at=t,
                        status="ok", **({"scopes": sorted(set(scope))[:60]} if scope else {}))
            try:
                await creds.save(int(eid), CRED, rec2, {"token": new,
                                                        "refresh": str(d.get("refresh_token") or sec["refresh"])})
            except Exception as exc:  # noqa: BLE001
                print(f"[publish] TikTok 新令牌保存失败: {type(exc).__name__}")
            _log("tiktok_token_refreshed")
            return {**rec2, "secrets": {"token": new}}, new, None
        if st == 403 or (st == 200 and d.get("status") == "failed"):
            err = connect._dict(d.get("error"))
            body = connect._dict(err.get("body"))
            kind = "token_invalid" if st == 403 else diagnose.tiktok_kind(int(err.get("status") or 0), body)
            if kind in ("token_invalid", "permission_missing"):
                await creds.update_public(int(eid), CRED, status="error",
                                          last_check={"at": int(time.time()), "ok": False, "kind": "token_invalid"})
                return rec, "", await diagnose.tiktok_diagnose("refresh", int(err.get("status") or 0), body,
                                                               reason="token_invalid")
            diag = await diagnose.tiktok_diagnose("refresh", int(err.get("status") or 0), body, reason=kind)
        else:
            diag = await diagnose.tiktok_diagnose("refresh", reason="rate_limited" if st == 429 else
                                                  "app_not_approved" if st == 409 else "network")
        if exp > now + 30:
            return rec, str(sec["token"]), None
        return rec, "", diag
    finally:
        await connect._unlock(lock)


async def _permit(n: int = PERMIT_CALLS) -> bool:
    """全局节流领号：中央说超了（429）→ 等一下再领一次；中央不通 → 放行（平台自己的限额是硬闸）。"""
    for i in range(2):
        st, d = await connect._broker("POST", "/channels/tiktok/permit", {"n": int(n)}, timeout=5.0)
        if st != 429:
            return True
        wait = _secs(d.get("retry_after")) or 30
        if i == 0 and wait <= 30:
            await _sleep(wait)
            continue
    return False


# ── 素材 ─────────────────────────────────────────────────────────────────
def _prep_photo_sync(src: Path) -> Path:
    """TikTok 图集只收 JPG/JPEG/WebP、≤1080×1920（竖）或 1920×1080（横）、单张 ≤20MB、长宽 ≥360。一律从像素重建后再传（精确
    GPS / 机型 / 拍摄时间不出系统）：符合要求的 JPEG → 同尺寸重建（质量 95·沿用原片色度采样）；否则转正方向、去透明（
    白底）、等比缩进框内、转 JPEG。太小的不放大（放大糊了）→ 素材不合规。"""
    from PIL import Image

    from poc_pharma.media_worker import heif
    from poc_pharma.shared import image_privacy as ip
    try:
        heif.register_heif_opener()       # HEIC 解码在独立的媒体解码助手进程
    except Exception:  # noqa: BLE001
        pass
    dest = src.parent / f"pub_{hashlib.sha256(src.read_bytes()).hexdigest()[:10]}_tt.jpg"
    with Image.open(src) as im:
        fmt = str(im.format or "").upper()
        w, h = im.size
        box = PHOTO_BOX_LANDSCAPE if w > h else PHOTO_BOX_PORTRAIT
        if fmt == "JPEG" and not getattr(im, "is_animated", False) and w <= box[0] and h <= box[1] \
                and min(w, h) >= PHOTO_MIN_SIDE and src.stat().st_size <= PHOTO_MAX_BYTES:
            if not ip.save_clean(im, dest, "JPEG", max_bytes=PHOTO_MAX_BYTES):
                dest.unlink(missing_ok=True)
                raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "media", reason="media_invalid"))
            return dest
        icc = ip.icc_of(im)
        img = ip.rebuild(im, flatten=True)
    w, h = img.size
    box = PHOTO_BOX_LANDSCAPE if w > h else PHOTO_BOX_PORTRAIT
    scale = min(box[0] / w, box[1] / h, 1.0)
    if scale < 1.0:
        img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)
    if min(img.size) < PHOTO_MIN_SIDE:
        raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "media", reason="media_invalid"))
    if not ip.save_jpeg(img, dest, quality=90, max_bytes=PHOTO_MAX_BYTES, icc=icc):
        dest.unlink(missing_ok=True)
        raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "media", reason="media_invalid"))
    return dest


async def _prep_photo(eid: int, did: int, src: Path) -> Path:
    try:
        p = await asyncio.to_thread(_prep_photo_sync, src)
    except pm.PublishFailedError:
        raise
    except Exception:  # noqa: BLE001 - 坏图/不支持的格式
        raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "media", reason="media_invalid")) from None
    if p != src:      # 转码后的文件登记进草稿（本机签名地址端点只认登记过的文件）
        cur = await cs._backend.get(eid, did)
        have = list(((cur or {}).get("results") or {}).get("pub_files") or [])
        if p.name not in have:
            await cs.merge_results(eid, did, {"pub_files": [*have, p.name][-60:]})
    return p


def local_media_verified() -> bool:
    """客户机自己的公网域名也在 TikTok 后台验证过归属，才允许用本机地址（默认否：一律走中央中转）。"""
    return base.env("TIKTOK_LOCAL_MEDIA_VERIFIED") == "1"


# ── 每帖确认界面要的「创作者信息」（前端每次打开 TikTok 确认面板都现查）─────────────────────
def _privacy_choices(pt: str, options: Any) -> list[dict[str, str]]:
    opts = [str(o) for o in options] if isinstance(options, list) else []
    keep = [o for o in opts if o in PRIVACY_LABELS]
    if pt == "video":        # 视频接口只发公开视频
        keep = [o for o in keep if o == "PUBLIC_TO_EVERYONE"]
    return [{"key": o, "label": PRIVACY_LABELS[o]} for o in keep]


async def creator_info(eid: int, draft: dict[str, Any]) -> dict[str, Any]:
    """TikTok 每帖确认面板的数据。没连接 / 多企业共享部署 → 不调平台，connected=false。
    连了 → 现查账号资料（昵称/用户名/头像）+ 发帖设置（可选可见范围/互动开关/最长时长），并按现查结果重算问题清单。"""
    pt = post_type(draft)
    opts = tiktok_opts(draft)
    pub = await connection_public(int(eid))
    scopes = [str(s) for s in (pub or {}).get("scopes") or []] if pub else None
    out: dict[str, Any] = {
        "connected": pub is not None, "post_type": pt,
        "options": opts or cs.norm_tiktok_opts({}), "options_saved": opts is not None,
        "account": {"display_name": "", "username": "", "avatar_url": ""},
        "privacy_options": [], "interactions": [], "max_video_duration_s": None,
        "video_duration_s": video_duration(draft) if pt == "video" else None,
        "draft_supported": bool(scopes and "video.upload" in scopes),
        "ai_label_supported": pt == "video", "ai_note": MSG["ai_note"] if pt == "video" else MSG["ai_photo_na"],
        "commercial": {"your_brand": MSG["label_your_brand"], "branded_content": MSG["label_branded"],
                       "hint": MSG["commercial_hint"], "branded_private": MSG["branded_private"]},
        "declaration": declaration(opts), "links": {"music_usage": MUSIC_USAGE_URL, "branded_content_policy": BC_POLICY_URL},
        "processing_note": MSG["note_processing"], "draft_note": MSG["draft_note"], "us_note": MSG["us_note"],
        "labels": dict(LABELS), "privacy_labels": dict(PRIVACY_LABELS),
        "consent": consent_ok(draft), "problems": option_problems(draft, scopes=scopes),
        "settings_ok": False, "error": None, "fetched_at": _now(),
    }
    if pub is None:
        return out
    a = pub.get("assets") or {}
    out["account"].update(display_name=str(a.get("display_name") or ""), username=str(a.get("username") or ""))
    rec, token, diag = await ensure_fresh(int(eid))
    if not token:
        out["error"] = diag
        return out
    if not await _permit(2):
        out["error"] = await diagnose.tiktok_diagnose("creator_info", reason="rate_limited")
        return out
    oid = str(((rec or {}).get("assets") or {}).get("open_id") or "")
    st1, prof = await account_profile(token, oid)
    if tt_ok(st1, prof):
        pd = _data(prof)
        avatar = str(pd.get("profile_image") or "")
        out["account"].update(display_name=str(pd.get("display_name") or out["account"]["display_name"]),
                              username=str(pd.get("username") or out["account"]["username"]),
                              avatar_url=avatar if avatar.startswith("https://") else "")
    st2, sett = await account_settings(token, oid)
    if not tt_ok(st2, sett):
        out["error"] = await diagnose.tiktok_diagnose("creator_info", st2, sett)
        return out
    s = _data(sett)
    out["settings_ok"] = True
    out["privacy_options"] = _privacy_choices(pt, s.get("privacy_level_options"))
    inter = [("allow_comment", "comment_disabled")]
    if pt == "video":
        inter += [("allow_duet", "duet_disabled"), ("allow_stitch", "stitch_disabled")]
    out["interactions"] = [{"key": k, "label": LABELS[k], "available": s.get(flag) is not True} for k, flag in inter]
    mx = s.get("max_video_post_duration_sec")
    out["max_video_duration_s"] = mx if isinstance(mx, (int, float)) and not isinstance(mx, bool) else None
    out["problems"] = option_problems(draft, settings=s, scopes=scopes)
    return out


# ── 发布 ─────────────────────────────────────────────────────────────────
def _profile_link(username: str, post_id: str, pt: str) -> str:
    if not _USERNAME.match(username or ""):
        return ""
    if post_id and _POST_ID.match(post_id):
        return f"https://www.tiktok.com/@{username}/{'video' if pt == 'video' else 'photo'}/{post_id}"
    return f"https://www.tiktok.com/@{username}"


def _manual(kind: str, note: str = "") -> dict[str, Any]:
    r = pm._result_manual(PLATFORM, kind)
    return {**r, **({"note": note} if note else {})}


def _fail(diag: dict[str, Any], note: str = "") -> dict[str, Any]:
    r = pm._result_fail(diag)
    return {**r, **({"note": note} if note else {})}


def run_key(draft: dict[str, Any]) -> str:
    """幂等键：只取 TikTok 会露出的内容 + TikTok 自己的选项（publish_meta.platform_fingerprint）——改别家平台的选项、增减别的
    平台都不改变这个键。"""
    return f"pubtt:{int(draft['eid'])}:{int(draft['id'])}:{pm.platform_fingerprint(draft, PLATFORM)[:24]}"


async def done_record(draft: dict[str, Any]) -> dict[str, Any] | None:
    """这条草稿（当前内容）在 TikTok 已有定论的发布记录；没有/读不到 → None。不调平台（中途重启后的恢复用）。"""
    try:
        raw = await base.kv_get(f"{run_key(draft)}:done")
        rec = json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None
    return rec if isinstance(rec, dict) else None


class _Run:
    def __init__(self, draft: dict[str, Any]) -> None:
        self.draft = draft
        self.eid, self.did = int(draft["eid"]), int(draft["id"])
        self.key = run_key(draft)
        self.sent = False


async def _publish_body(run: _Run, pt: str, opts: dict[str, Any], urls: list[str], oid: str) -> tuple[str, dict[str, Any]]:
    d = run.draft
    brand = bool(opts.get("commercial") and opts.get("your_brand"))
    branded = bool(opts.get("commercial") and opts.get("branded_content"))
    if pt == "video":
        info: dict[str, Any] = {"caption": pm.caption(d), "is_brand_organic": brand, "is_branded_content": branded,
                                "disable_comment": not opts.get("allow_comment"),
                                "disable_duet": not opts.get("allow_duet"),
                                "disable_stitch": not opts.get("allow_stitch"),
                                "is_ai_generated": bool(opts.get("ai_generated"))}
        if opts.get("to_draft"):
            info["upload_to_draft"] = True
        return "/business/video/publish/", {"business_id": oid, "video_url": urls[0], "post_info": info}
    title, cap = photo_texts(d)
    pinfo: dict[str, Any] = {"title": title, "caption": cap, "privacy_level": opts.get("privacy_level"),
                             "disable_comment": not opts.get("allow_comment"), "is_brand_organic": brand,
                             "is_branded_content": branded, "auto_add_music": False}
    if opts.get("to_draft"):
        pinfo["is_draft"] = True
    return "/business/photo/publish/", {"business_id": oid, "photo_images": urls, "photo_cover_index": 0,
                                        "post_info": pinfo}


async def _poll(token: str, oid: str, share: str) -> tuple[str, dict[str, Any]]:
    """查发布状态到有定论：complete / inbox / failed / unknown（≈10 分钟还没定论·查询本身一直失败也算）。
    PUBLISH_COMPLETE 但帖子编号还没出（官方：最多晚 3 分钟）→ 再多查几次；仍没有也算发成功（链接给到账号主页）。"""
    complete: dict[str, Any] | None = None
    extra = 0
    for wait in (0.0, *POLL_WAITS):
        if wait:
            await _sleep(wait)
        st, b = await _req("GET", "/business/publish/status/", token,
                           params={"business_id": oid, "publish_id": share})
        if not tt_ok(st, b):
            continue                                 # 查不到不代表没发出去：接着查，最后按「结果未知」处理
        d = _data(b)
        s = str(d.get("status") or "")
        if s == "PUBLISH_COMPLETE":
            complete = d
            if d.get("post_ids") or extra >= 3:
                return "complete", d
            extra += 1
            continue
        if s == "SEND_TO_USER_INBOX":
            return "inbox", d
        if s == "FAILED":
            return "failed", d
    return ("complete", complete) if complete is not None else ("unknown", {})


async def publish(draft: dict[str, Any]) -> dict[str, Any]:
    """发一条到 TikTok。返回 {ok, post_id, link, at, note?, warn?} / {ok:False, manual:True, …}（没调用平台·留给人手动发）/
    {ok:False, error, next, kind, code, note?}。绝不抛。"""
    try:
        return await _publish(draft)
    except pm.PublishFailedError as f:
        return _fail(f.diag)
    except Exception as exc:  # noqa: BLE001
        print(f"[publish] tiktok 发布异常: {type(exc).__name__}")
        return _fail(diagnose.publish_diagnose(PLATFORM, "publish", reason="other"))


async def _publish(draft: dict[str, Any]) -> dict[str, Any]:
    eid = int(draft["eid"])
    pub = await connection_public(eid)
    if pub is None:
        return _manual("not_connected")                          # 没连/没授权：绝不调用平台
    rep = await pm.recheck(draft)
    if not rep.get("ok"):
        return _fail(diagnose.publish_diagnose(PLATFORM, "guard", reason="guard_blocked"))
    if not rep.get("auto_publish_ok"):
        return _manual("review_pending")
    if skipped(draft):
        return _manual("tt_skipped")                             # 老板确认时选了「这次 TikTok 先手动发」
    scopes = [str(s) for s in pub.get("scopes") or []]
    probs = option_problems(draft, scopes=scopes)
    if probs:
        return _manual("tt_options", probs[0])
    if not consent_ok(draft):
        return _manual("tt_options", MSG["consent_missing"])
    opts = tiktok_opts(draft) or {}
    pt = post_type(draft)
    run = _Run(draft)
    done = await base.kv_get(f"{run.key}:done")
    if done:
        try:
            return {"ok": True, "dedup": True, **json.loads(done)}
        except ValueError:
            pass
    if not await pm._claim(f"{run.key}:run"):
        return _fail(diagnose.publish_diagnose(PLATFORM, "gate", reason="in_progress"))
    keep_media = False
    sess = MediaSession(run.eid, run.did, local_ok=local_media_verified(), ttl=MEDIA_TTL)
    try:
        rec, token, diag = await ensure_fresh(eid)
        if not token:
            await pm._unclaim(f"{run.key}:run")
            return _fail(diag or diagnose.publish_diagnose(PLATFORM, "token", reason="token_invalid"))
        oid = str(((rec or {}).get("assets") or {}).get("open_id") or "")
        username = str(((rec or {}).get("assets") or {}).get("username") or "")
        share = await base.kv_get(f"{run.key}:share")
        if not share:                                            # 没发过：现查设置 → 备素材 → 发
            if not await _permit():
                await pm._unclaim(f"{run.key}:run")
                return _fail(diagnose.publish_diagnose(PLATFORM, "permit", reason="rate_limited"))
            s = await _call("settings", "GET", "/business/video/settings/", token, params={"business_id": oid})
            now_probs = option_problems(draft, settings=s, scopes=scopes)
            if now_probs:
                await pm._unclaim(f"{run.key}:run")
                return _fail(diagnose.publish_diagnose(PLATFORM, "settings", reason="tt_settings_changed"),
                             now_probs[0])
            items = pm.media_items(draft, PLATFORM)
            urls: list[str] = []
            for it in items:
                if it["kind"] == "image":
                    p, mime = await _prep_photo(run.eid, run.did, it["path"]), "image/jpeg"
                else:
                    p, mime = it["path"], pm._video_mime(it) or "video/mp4"
                u = await sess.url_for(p.name, p, mime)
                if not u:
                    await pm._unclaim(f"{run.key}:run")
                    return _fail(diagnose.publish_diagnose(PLATFORM, "media_url", reason=({"relay_too_large": "relay_too_large", "relay_busy": "relay_busy"}.get(sess.error, "media_fetch_failed"))),
                                 MSG["note_relay"])
                urls.append(u)
            path, body = await _publish_body(run, pt, opts, urls, oid)
            run.sent = True
            data = await _call("publish", "POST", path, token, publish=True, json_body=body, timeout=60.0)
            share = str(data.get("share_id") or "")
            if not share:
                raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "publish", reason="result_unknown"),
                                            ambiguous=True)
            await base.kv_set(f"{run.key}:share", share, DONE_TTL)   # 先记下：之后只查状态、绝不再发
        else:
            run.sent = True                                       # 上次发出去了、没等到定论：这次只接着查状态
        state, d = await _poll(token, oid, share)
        if state in ("complete", "inbox"):
            ids = [str(x) for x in d.get("post_ids") or [] if x]
            pid = ids[0] if ids else ""
            res: dict[str, Any] = {"post_id": pid, "link": _profile_link(username, pid, pt), "at": _now(),
                                   "platform": PLATFORM,
                                   "note": MSG["note_inbox"] if state == "inbox" else MSG["note_processing"]}
            if len(draft.get("channels") or []) > 1:
                res["warn"] = MSG["warn_multi"]
            await base.kv_set(f"{run.key}:done", json.dumps(res, ensure_ascii=False), DONE_TTL)
            await pm._unclaim(f"{run.key}:run")
            _log("content_auto_published", platform=PLATFORM, draft=run.did, eid=run.eid)
            return {"ok": True, **res}
        if state == "failed":                                    # 平台明确说没发成：可以改好后重新提交
            reason = str(d.get("reason") or "")
            r = await base.redis()
            await r.delete(f"{run.key}:share")
            await pm._unclaim(f"{run.key}:run")
            diag = diagnose.publish_diagnose(PLATFORM, "status", 200, {"tt_reason": reason})
            if diag["kind"] == "token_invalid":
                await creds.update_public(eid, CRED, status="error",
                                          last_check={"at": int(time.time()), "ok": False, "kind": "token_invalid"})
            _log("content_auto_publish_failed", platform=PLATFORM, draft=run.did, kind=diag.get("kind"))
            return _fail(diag)
        keep_media = True                                        # 还在下载/审核：素材地址留着（中转 2 小时兜底删）
        _log("content_auto_publish_unknown", platform=PLATFORM, draft=run.did)
        return _fail(diagnose.publish_diagnose(PLATFORM, "status", reason="tt_processing"))
    except pm.PublishFailedError as f:
        if not f.ambiguous:
            await pm._unclaim(f"{run.key}:run")                  # 平台明确拒绝/还没发 = 没发出去：允许改好后重新提交
        keep_media = f.ambiguous
        _log("content_auto_publish_failed", platform=PLATFORM, draft=run.did, kind=f.diag.get("kind"))
        return _fail(f.diag)
    except Exception as exc:  # noqa: BLE001
        if not run.sent:
            await pm._unclaim(f"{run.key}:run")
        keep_media = run.sent
        print(f"[publish] tiktok 发布异常: {type(exc).__name__}")
        return _fail(diagnose.publish_diagnose(PLATFORM, "publish", reason="result_unknown" if run.sent else "other"))
    finally:
        await sess.close(keep=keep_media)


async def publish_tiktok(draft: dict[str, Any]) -> dict[str, Any]:
    return await publish(draft)


# 登记进 publish_approval.ADAPTERS（抖音/小红书/公众号/朋友圈永远不在这里）
ADAPTER_FUNCS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]] = {"tiktok": publish_tiktok}
# 登记进 publish_approval.DONE_LOOKUPS（中途重启后的恢复：只读本机记录·不调平台）
DONE_FUNCS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]] = {"tiktok": done_record}
