"""内容中心后端 API。

草稿库（增删改查）/ 发布安全闸 / 提交对外发布审批 / 老板在预览里确认发布 / 素材上传 / 短视频成片（后台排队+进度）/
剪辑工程包（达芬奇·剪映·CapCut 通用）/ 手机发布素材包 / 带鉴权的文件读取 / 手动渠道「已发布」标记。

挂法与 price_api 同款（main.py `app.router.routes.extend`）；鉴权复用 dashboard_api.current_user。
权限：任何企业成员都能建自己的草稿；老板/经理看改全企业，员工只能看改自己的（别人的草稿一律 404·不暴露存在）。
**谁发都要过审批单**（老板自己的也一样），确认发布只有老板能点，而且要带上他预览时看到的内容指纹。

成片/工程包模块（shared.short_video / shared.timeline_export）由并行任务实现：导入不到 → 503「成片模块未就绪」。

（TikTok）：草稿带 TikTok 每帖选项（DraftCreate/UpdateBody.tiktok → content_store.platform_opts·进内容指纹）；GET
/drafts/{id}/tiktok/creator-info 给每帖确认面板现查账号信息；连了 TikTok 时提交要求选项齐全、老板确认时必须带上看到的
那份选项 + 勾选同意声明（DecideBody.tiktok / tiktok_consent），确认记录写进 results.tiktok_consent 供适配器发布前核对。

草稿视图给每个已勾选的平台一块（platforms：发布要求逐条 ✓/✗ / 问题 / 平台提示 / 每帖设置·规则表 shared.platform_rules
唯一来源）；meta 带 rules 与 modes；提交时会自动发布的平台按同一份规则拦硬性问题（
publish_approval.check_platform_rules）；各平台每帖设置走 platform_opts。

（YouTube）：YouTube 每帖设置走 platform_opts.youtube（content_store.norm_youtube_opts·设置项定义在规则表settings）；
GET /drafts/{id}/youtube/channel-info 给确认面板（发到哪个频道 / 今天的发布名额 / 类别与语言选项 / 问题）；连了
YouTube 时提交要求设置齐全，老板确认时必须带上看到的那份设置 + 勾选「符合社区准则并同意发布」（DecideBody.youtube
/youtube_consent·确认记录写进 results.youtube_consent 供适配器发布前核对）；与 TikTok 同样「当场改当场生效」。国内平台：
B站投稿设置（分区 tid / 自制或转载 copyright / 转载来源 /禁止转载·分区与版权类型没有默认值）照 TikTok 做法——
DraftCreate/UpdateBody.bilibili 存进 platform_opts（进内容指纹）、GET /drafts/{id}/bilibili/info 现查分区与账号、连了
B站时提交要求设置齐全、老板确认时带回看到的那份 + 勾选投稿声明（DecideBody.bilibili / bilibili_consent·当场改当场生效
同一套换指纹）。快手 / 公众号 / 企业微信客户朋友圈没有要人逐项确认的选项。（专业视频全做·G3 成片引擎）：RenderBody 收
画幅两种入口（按平台 / 按原片）、有理数帧率、分辨率档、编码 / 位深 / HDR、码率（自动 / 画质优先 / 指定码率 + 封顶）、
各平台各出一版或出一版兼容、变形倍率、慢放、用户 LUT；取值与选路都在shared.video_presets。草稿视图 video 带 plan（按当
前设置每个平台会拿到什么）/ variants（成片后每个平台的那一版）/ hints（素材识别出的 Log / HDR / 高帧率 / 变形）；meta
带 video_presets 与本机编码器探测摘要；POST /drafts/{id}/lut 收 .cube。
"""
from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Iterator
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict

from poc_pharma.dashboard_api import _rate_limit, current_user
from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import platform_rules, video_log, video_lut
from poc_pharma.shared import publish_approval as pa
from poc_pharma.shared import video_presets as vp

router = APIRouter()

# 发给界面的固定文字（中文原文·英/马译文在前端 i18n 词典·test_content_center_1018 锁）
MSG: dict[str, str] = {
    "no_ent": "该账号未归属企业，暂无法使用内容中心",
    "vendor": "厂商账号不能使用内容中心",
    "not_found": "草稿不存在",
    "boss_only": "只有老板可以确认发布",
    "not_pending": "这条内容不在待确认状态",
    "hash_changed": "内容在您预览之后有改动，请刷新预览后再确认",
    "bad_action": "操作只能是确认发布或驳回",
    "render_not_ready": "成片模块未就绪",
    "package_not_ready": "剪辑工程包模块未就绪",
    "not_rendered": "先成片，再导出剪辑工程包",
    "share_not_ready": "老板确认发布后才能下载素材包",
    "file_missing": "文件不存在",
    "media_missing": "素材不存在",
    "mark_state": "只有已批准的内容才能标记已发布",
    "guard_failed": "发布前复查没有通过，请修改内容后重新提交",
    "mark_channel": "只能标记本条内容选择的、需要手动发布的平台",
    "bad_link": "链接只能是 http 或 https 开头",
    "too_fast": "操作太频繁了，请稍后再试",
    "deleted": "已删除",
    "lut_bad": "这不是 .cube 格式的 LUT 文件",
    "decided_ok": "已确认发布",
    "decided_reject": "已驳回",
    "marked": "已标记为已发布",
    "no_check": "当前状态不需要再检查",
    "changed_check": "这条内容刚被别人改动过，请刷新后再检查",
    "changed_mark": "这条内容刚被别人改动过，请刷新后再标记",
    "locked": "已发布的内容不能再修改",
    "tt_confirm": "请在预览里确认 TikTok 发布选项后再确认发布",
    "tt_consent": "请先勾选同意 TikTok 的发布声明，再确认发布",
    "tt_rebind": "确认时内容刚被别人改动过，请刷新预览后再确认",
    "mark_publishing": "正在自动发布中，请等发布结束后再标记",
    "yt_confirm": "请在预览里确认 YouTube 发布选项后再确认发布",
    "yt_consent": "请先勾选确认这条视频符合 YouTube 社区准则，再确认发布",
    "bl_confirm": "请在预览里确认 B站投稿设置后再确认发布",
    "bl_consent": "请先勾选同意 B站投稿声明，再确认发布",
    "package_desktop": "这条成片是在员工电脑上出的，剪辑工程包请在 Lucia 应用端导出",
}


# 可以由员工手动标记「已发布」的平台状态：手动渠道 + 自动发布没成功的（员工在 App 里补发后标记）
_MARKABLE = ("manual", "failed")
_MARK_STATES = ("approved", "partially_published", "failed")    # failed=自动平台全失败·在 App 里补发后照样能标记


def _err(exc: cs.ContentError) -> HTTPException:
    return HTTPException(status_code=getattr(exc, "status", 400), detail=str(exc))


# ── 请求体 ───────────────────────────────────────────────────────────────
class TikTokOptionsBody(BaseModel):
    """TikTok 每帖选项。privacy_level 不给 = 还没选（**没有默认值**·必须由人在界面上手动选）；互动三项默认都不勾；商业内容披
    露默认关，打开后「你的品牌」「品牌合作」至少勾一项；AI 生成标注默认开（我方产品规则）；to_draft=发到 TikTok 草稿箱
    （创作者在 App 里自己设置后发布）。取值与校验见 content_store.norm_tiktok_opts。"""
    model_config = ConfigDict(extra="ignore")
    privacy_level: str | None = None     # PUBLIC_TO_EVERYONE | MUTUAL_FOLLOW_FRIENDS | FOLLOWER_OF_CREATOR | SELF_ONLY
    allow_comment: bool = False
    allow_duet: bool = False
    allow_stitch: bool = False
    commercial: bool = False
    your_brand: bool = False
    branded_content: bool = False
    ai_generated: bool = True
    to_draft: bool = False


class YouTubeOptionsBody(BaseModel):
    """YouTube 每帖设置（设置项定义在 shared.platform_rules 的 RULES["youtube"]["settings"]）。privacy / made_for_kids /
    synthetic 不给 = 还没选（**没有默认值**·必须由人在界面上选）；publish_at=定时公开（带时区的ISO 时间·只在
    privacy=public 时有效）；category / language 取值来自 YouTube 现查（可不选）；thumbnail=auto|cover；notify=通知订
    阅者（官方默认开）。取值与校验见 content_store.norm_youtube_opts。"""
    model_config = ConfigDict(extra="ignore")
    privacy: str | None = None           # public | unlisted | private
    publish_at: str | None = None
    made_for_kids: bool | None = None
    synthetic: bool | None = None
    category: str | None = None
    language: str | None = None
    thumbnail: str | None = None         # auto | cover
    notify: bool | None = None


class BilibiliOptionsBody(BaseModel):
    """B站每帖投稿设置（国内平台）。tid（二级分区编号·现查 B站分区表）与 copyright（1=自制 / 2=转载）**没有默认值**·必须由人
    在界面上选；转载时 source（转载来源）必填；no_reprint=未经授权禁止转载（默认关）。校验见
    content_store.norm_bilibili_opts。"""
    model_config = ConfigDict(extra="ignore")
    tid: int | None = None
    copyright: int | None = None
    source: str = ""
    no_reprint: bool = False


class DraftCreateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    kind: str = "post"
    title: str = ""
    body: str = ""
    hashtags: list[str] | None = None
    lang: str = "zh"
    channels: list[str] | None = None
    tiktok: TikTokOptionsBody | None = None
    bilibili: BilibiliOptionsBody | None = None
    # TikTok 之外各平台的每帖设置 {平台: {设置项: 值}}（如 threads.reply_control / instagram.share_to_feed）——设置项与取值
    # 登记在 shared.platform_rules 规则表；不认识的平台/键丢掉，取值不对 400
    platform_opts: dict[str, dict[str, Any]] | None = None


class DraftUpdateBody(BaseModel):
    """只改给了的字段（None=不动）。media_order=按给定顺序重排素材（只认本草稿的素材 id）。
    tiktok=TikTok 每帖选项（整份替换·进内容指纹：改了就要老板重新确认）。"""
    model_config = ConfigDict(extra="ignore")
    kind: str | None = None
    title: str | None = None
    body: str | None = None
    hashtags: list[str] | None = None
    lang: str | None = None
    channels: list[str] | None = None
    media_order: list[str] | None = None
    tiktok: TikTokOptionsBody | None = None
    bilibili: BilibiliOptionsBody | None = None     # B站投稿设置（整份替换·进内容指纹）
    # 各平台每帖设置（给了的平台整份替换·没给的平台原样保留·与 tiktok 同一列）
    platform_opts: dict[str, dict[str, Any]] | None = None


class SubmitBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    channels: list[str] | None = None


class DecideBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    action: str = ""           # approve | reject
    comment: str = ""
    content_hash: str = ""     # 老板预览时看到的内容指纹（GET 草稿返回的 content_hash）·批准时必带
    # 目标平台含 TikTok 且已连 TikTok 自动发布 → 批准时必须带上预览里看到的 TikTok 选项（与库里逐字段相同）并勾选同意
    # TikTok 的发布声明（音乐使用确认 / 品牌内容政策）
    tiktok: TikTokOptionsBody | None = None
    tiktok_consent: bool = False
    # TikTok 账号信息现查不到时，老板可以选这次 TikTok 先手动发（其它平台照常自动发）
    tiktok_skip: bool = False
    # 目标平台含 YouTube 且已连 YouTube 自动发布 → 批准时带上预览里看到的 YouTube 设置（和库里不同 = 当场改了）并勾选「这条
    # 视频符合 YouTube 社区准则，同意按这些设置发布到这个频道」
    youtube: YouTubeOptionsBody | None = None
    youtube_consent: bool = False
    # 目标平台含 B站且已连 B站自动发布 → 批准时带上预览里看到的 B站投稿设置（分区/自制或转载）+ 勾选同意投稿声明
    bilibili: BilibiliOptionsBody | None = None
    bilibili_consent: bool = False


class RenderBody(BaseModel):
    """成片规格（只给要改的键；end_card 显式传 null = 不要片尾卡）。素材只能用本草稿的素材 id。
    取值以 shared.video_presets 为准（/api/content/meta 的 video_presets 有完整清单）。"""
    model_config = ConfigDict(extra="ignore")
    aspect: str | None = None            # 9:16 | 4:5 | 3:4 | 1:1 | 16:9 | 17:9 | 2.39:1 | 3:2 | 4:3 | 6:5 | source
    # auto | source | 预设 12～120（23.976 / 29.97 / 47.952 / 59.94 / 95.904 / 119.88 等）| 自定义 1～240 的整数或 1001 制式
    fps: int | float | str | None = None
    shots: list[dict[str, Any]] | None = None      # [{media_id, dur?, focus?:[x,y], caption?, rotate?, speed?, log?}]
    captions: list[dict[str, Any]] | None = None   # [{start, end, text}]
    music: str | None = None             # soft_keys | none | media:<音频素材 id>
    end_card: dict[str, Any] | None = None         # {title, subtitle}
    auto_captions: bool | None = None
    lang: str | None = None              # zh | en | ms
    frame_mode: str | None = None        # platform（按平台）| source（按原片）
    source_fit: str | None = None        # original | desqueeze | scope_matte | scope_crop
    matte_in: str | None = None          # 16:9 | 9:16（2.39:1 加黑边放进哪个外框）
    res: str | None = None               # 720p | 1080p | 1440p | 2160p
    codec: str | None = None             # h264 | hevc
    bit_depth: int | None = None         # 8 | 10
    hdr: str | None = None               # sdr | hlg | pq
    rate: dict[str, Any] | None = None   # {mode: auto|quality|bitrate, quality?: standard|high|max, mbps?, max_mbps?}
    outputs: str | None = None           # per_platform（各平台各出一版）| single（出一版兼容）
    anamorphic: float | None = None      # 1.0 | 1.25 | 1.33 | 1.5 | 1.6 | 1.8 | 2.0
    conform: str | None = None           # auto | off | all
    lut: dict[str, Any] | None = None    # {name: lut_<12位>.cube, label?}（POST /drafts/{id}/lut 的返回）；null = 不用
    lut_scope: str | None = None         # log（只套疑似 Log 的素材）| all（全部视频）


class MarkPublishedBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    channels: list[str] = []
    link: str = ""


class RenderServerBody(BaseModel):
    """本机出片断开后「要改用服务器出片吗？」的回答：server = 用服务器出片（照常扣积分）| wait = 继续等电脑。"""
    model_config = ConfigDict(extra="ignore")
    choice: str = "wait"


# ── 身份与载入 ───────────────────────────────────────────────────────────
async def _ctx(user: dict[str, Any]) -> int:
    if user.get("role") == "vendor":
        raise HTTPException(status_code=403, detail=MSG["vendor"])
    eid = user.get("enterprise_id")
    if eid is None:
        from poc_pharma.shared import tenant
        if not tenant.is_multi_tenant_sync():
            eid = await tenant.own_eid()   # 单租户 legacy 令牌：本机就这一家企业
    try:
        v = int(eid) if eid is not None else 0
    except (TypeError, ValueError):
        v = 0
    if v <= 0:
        raise HTTPException(status_code=403, detail=MSG["no_ent"])
    return v


def _with_eid(user: dict[str, Any], eid: int) -> dict[str, Any]:
    return {**user, "enterprise_id": eid}


async def _load(user: dict[str, Any], draft_id: int) -> tuple[int, dict[str, Any]]:
    eid = await _ctx(user)
    try:
        d = await cs.get(eid, draft_id)
    except cs.ContentError as exc:
        raise _err(exc) from None
    if not cs.can_see(user, d):
        raise HTTPException(status_code=404, detail=MSG["not_found"])   # 别人的草稿：不暴露存在
    return eid, d


@contextlib.contextmanager
def _ai_ctx(user: dict[str, Any], eid: int) -> Iterator[None]:
    """安全闸里的审查员是一次真 AI 调用：按本企业计积分（dash:{企业} 会话 + 本人飞书身份，同网页对话口径）。"""
    from poc_pharma.shared.kb_tool import current_chat_id
    from poc_pharma.shared.operator_context import current_operator
    t1 = current_chat_id.set(f"dash:{int(eid)}:{user.get('user_id') or 'u'}:content")
    t2 = current_operator.set(str(user.get("open_id") or ""))
    try:
        yield
    finally:
        current_operator.reset(t2)
        current_chat_id.reset(t1)


async def _withdraw_if_pending(eid: int, before: dict[str, Any], after: dict[str, Any]) -> None:
    """审批中的内容被改回草稿 → 旧审批单自动撤回（老板那边不再挂一张批了也执行不了的单）。"""
    if before.get("status") == "pending" and after.get("status") != "pending" and before.get("approval_id"):
        await pa.withdraw(eid, int(before["approval_id"]))


def _url(did: int, name: str) -> str:
    return f"/api/content/drafts/{int(did)}/files/{name}"


async def _auto(eid: int, drafts: list[dict[str, Any]] | None = None) -> frozenset[str]:
    """会真走官方接口自动发布的平台（与适配器、提交审批同口径·publish_connect.auto_channels）。
    这些草稿一个能自动发布的平台都没选 → 不查（省一次读）。查不到 → 空（一律按手动显示）。"""
    if drafts is not None and not any(c in platform_rules.RULES and platform_rules.RULES[c].get("auto_capable")
                                      for d in drafts for c in d.get("channels") or []):
        return frozenset()
    try:
        from poc_pharma.channels import publish_connect
        return (await publish_connect.auto_channels(eid)) & frozenset(pa.ensure_adapters())
    except Exception:  # noqa: BLE001
        return frozenset()


def platform_blocks(d: dict[str, Any], auto: frozenset[str]) -> list[dict[str, Any]]:
    """每个已勾选的平台一块「发布要求与设置」（按勾选顺序·规则表 shared.platform_rules 唯一来源）。TikTok 那块的问题文字与选
    项沿用（publish_tiktok.option_problems / tiktok_opts·结构性问题不现查平台）。"""
    out: list[dict[str, Any]] = []
    for c in d.get("channels") or []:
        if c not in platform_rules.RULES:
            continue
        if c == "tiktok":
            from poc_pharma.channels import publish_tiktok as ptt
            out.append(platform_rules.platform_view(d, c, auto=c in auto, problems=ptt.option_problems(d),
                                                    options=ptt.tiktok_opts(d), own_options=True))
        elif c == "youtube":
            from poc_pharma.channels import publish_youtube as pyt
            out.append(platform_rules.platform_view(d, c, auto=c in auto, problems=pyt.option_problems(d),
                                                    options=pyt.youtube_opts(d), own_options=True))
        elif c == "bilibili":
            # 连了 B站自动发布 → 问题 = 结构性要求 + 投稿设置（分区/自制或转载）；没连（手动）→ 只按规则表提示
            from poc_pharma.channels import publish_bilibili as pbl
            on = c in auto
            out.append(platform_rules.platform_view(d, c, auto=on, problems=pbl.option_problems(d) if on else None,
                                                    options=pbl.bilibili_opts(d), own_options=True))
        else:
            out.append(platform_rules.platform_view(d, c, auto=c in auto))
    return out


async def _view(d: dict[str, Any], user: dict[str, Any], eid: int,
                eff: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    if eff is None:
        eff = await cj.effective_media(eid, d) if _is_video(d) else {}
    return view(d, user, auto=await _auto(eid, [d]), eff=eff)


def _is_video(d: dict[str, Any]) -> bool:
    return d.get("kind") == "video" or bool(d.get("video"))


def view(d: dict[str, Any], user: dict[str, Any], *, auto: frozenset[str] = frozenset(),
         eff: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """草稿 → 界面形状（不露存储路径；文件给带鉴权的读取地址）。
    auto = 本企业会走官方接口自动发布的平台（_auto 查·没给 = 都按手动显示）——决定每个平台块是「自动/手动」。"""
    did, eid = int(d["id"]), int(d["eid"])
    own_prefix = f"{eid}/{did}/"
    media = []
    for m in d.get("media") or []:
        if not isinstance(m, dict):
            continue
        ready = str(m.get("rel_path") or "").startswith(own_prefix)
        it = {**{k: m.get(k) for k in ("id", "kind", "name", "label", "mime", "size", "w", "h", "dur",
                                        "sha256", "added_at")},
              "url": _url(did, str(m.get("name"))) if ready else None}
        # 格式名 / 「需要转码」的做法 / 照片 RAW 等另冲了 JPEG 时的原文件（带鉴权下载地址·不露存储路径）
        for k in ("fmt", "fmt_label", "transcode", "source"):
            if m.get(k):
                it[k] = m[k]
        o = m.get("original")
        if isinstance(o, dict) and o.get("name") and ready:
            it["original"] = {"url": _url(did, str(o["name"])), "size": o.get("size"), "fmt": o.get("fmt")}
        if isinstance(m.get("local"), dict):
            # 素材本地优先：原片在员工电脑上（在哪几台 / 找不到了 / 代理传上来没有）——不露电脑编号
            from poc_pharma.shared import local_media
            lv = local_media.view_of(m)
            if lv is not None:
                it["local"] = lv
        media.append(it)
    v = d.get("video") or {}

    def _vu(key: str) -> str | None:
        return _url(did, str(v[key]).rsplit("/", 1)[-1]) if v.get(key) else None

    from poc_pharma.shared.local_render import public_render
    video = {"spec": v.get("spec") or {}, "render": public_render(v.get("render") or {}), "duration": v.get("duration"),
             "rendered_at": v.get("rendered_at"), "mp4_url": _vu("mp4"), "mp4_size": v.get("mp4_size"), "srt_url": _vu("srt"),
             "cover_url": _vu("cover"), "has_timeline": bool(v.get("timeline")),
             "package_ready": bool(v.get("package") and v.get("package_for") == v.get("mp4_sha256")),
             **video_outputs_view(d, eff), **_edit_brief(d, eff)}
    r = d.get("results") or {}
    results = {k: r.get(k) for k in ("channels", "approved_by", "approved_at", "rejected_by", "rejected_at",
                                     "reject_note", "publishing") if k in r}
    st = str(d.get("status") or "draft")
    is_boss = str(user.get("role") or "") == "boss"
    manual_left = [c for c, x in ((r.get("channels") or {}).items() if isinstance(r.get("channels"), dict) else [])
                   if isinstance(x, dict) and x.get("state") in _MARKABLE]
    tiktok = None
    if "tiktok" in (d.get("channels") or []) or (d.get("platform_opts") or {}).get("tiktok"):
        from poc_pharma.channels import publish_tiktok as ptt
        opts = ptt.tiktok_opts(d)
        # 结构性问题（不现查平台）；连了 TikTok 后每次打开确认面板请调 /tiktok/creator-info 现查并重算
        tiktok = {"options": opts, "problems": ptt.option_problems(d), "consent": ptt.consent_ok(d),
                  "declaration": ptt.declaration(opts), "post_type": ptt.post_type(d)}
    youtube = None
    if "youtube" in (d.get("channels") or []) or (d.get("platform_opts") or {}).get("youtube"):
        from poc_pharma.channels import publish_youtube as pyt
        yo = pyt.youtube_opts(d)
        # 结构性问题 + 设置问题（不现查平台）；连了 YouTube 后确认面板请调 /youtube/channel-info（含「审核前不能公开」）
        youtube = {"options": yo, "problems": pyt.option_problems(d), "consent": pyt.consent_ok(d),
                   "shorts": pyt.likely_shorts(d), "scheduled": pyt.scheduled(yo)}
    bilibili = None
    if "bilibili" in (d.get("channels") or []) or (d.get("platform_opts") or {}).get("bilibili"):
        from poc_pharma.channels import publish_bilibili as pbl
        # 结构性 + 投稿设置问题（不现查平台）；连了 B站后每次打开确认面板请调 /bilibili/info 现查分区并重算
        bilibili = {"options": pbl.bilibili_opts(d), "problems": pbl.option_problems(d), "consent": pbl.consent_ok(d),
                    "declaration": pbl.declaration(), "auto": "bilibili" in auto}
    return {
        "id": did, "kind": d.get("kind"), "kind_label": cs.KIND_LABELS.get(str(d.get("kind")), ""),
        "title": d.get("title") or "", "body": d.get("body") or "", "hashtags": list(d.get("hashtags") or []),
        "lang": d.get("lang") or "zh", "channels": list(d.get("channels") or []),
        "channel_labels": [cs.CHANNEL_LABELS.get(c, c) for c in d.get("channels") or []],
        "status": st, "status_label": cs.STATUS_LABELS.get(st, st),
        "created_by_name": d.get("created_by_name") or "", "mine": str(d.get("created_by") or "") in cs.owner_keys(user),
        "created_at": cs.ts(d.get("created_at")), "updated_at": cs.ts(d.get("updated_at")),
        "media": media, "video": video, "guard": d.get("guard"),
        "approval_id": d.get("approval_id"), "content_hash": cs.content_hash(d),
        "locked_hash": d.get("content_hash"), "results": results,
        "share_pack_ready": bool(r.get("share_pack") and r.get("share_pack_for") == d.get("content_hash")),
        "scheduled_at": cs.ts(d.get("scheduled_at")),
        "tiktok": tiktok,
        "youtube": youtube,
        "bilibili": bilibili,
        # 每个已勾选的平台一块（发布要求逐条 ✓/✗ + 问题 + 平台提示 + 每帖设置）；platform_opts = TikTok / YouTube / B站之外各平
        # 台已存的每帖设置（只存跟默认值不同的项·那三家在各自的块里）
        "platforms": platform_blocks(d, auto),
        "platform_opts": {k: v for k, v in (d.get("platform_opts") or {}).items()
                          if k not in ("tiktok", "youtube", "bilibili")},
        "can": {
            "edit": st in cs.EDITABLE and not r.get("publishing"),
            "delete": st in cs.DELETABLE,
            "submit": st in pa.SUBMITTABLE,
            "decide": is_boss and st == "pending",
            # 自动发布进行中不许手动标记（标记与发布收尾互相覆盖、草稿卡死在「发布中」）
            "mark_published": st in _MARK_STATES and bool(manual_left) and not cj.guard_failed(d)
                              and not r.get("publishing"),
            "share_pack": cj.share_allowed(d),
        },
    }


def _edit_brief(d: dict[str, Any], eff: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """对话剪辑：草稿视图里只带剪辑描述的版本号 + 草稿预览摘要（完整剪辑描述走 GET /drafts/{id}/edit·列表不背它）。预览是低清
    草稿：不进内容指纹、不进素材包、不能发布——这里只给内部看的播放地址。fresh 按当前素材识别结果核对（eff·素材的色彩 /
    帧率意图 / 镜头改了 = 过期）。"""
    did = int(d["id"])
    v = d.get("video") or {}
    pv = v.get("preview") if isinstance(v.get("preview"), dict) else None
    e = v.get("edit") if isinstance(v.get("edit"), dict) else {}
    from poc_pharma.shared import publish_guard
    brief: dict[str, Any] = {"edit_rev": int(e.get("rev") or 0) if e else 0, "preview": None,
                             "final_stale": publish_guard.video_stale(d)}   # 终版和现在的规格对不上（提交时安全闸拦）
    if pv and pv.get("mp4"):
        brief["preview"] = {"url": _url(did, str(pv["mp4"]).rsplit("/", 1)[-1]),
                            "cover_url": _url(did, str(pv["cover"]).rsplit("/", 1)[-1]) if pv.get("cover") else None,
                            "duration": pv.get("duration"), "rev": pv.get("rev"), "fresh": cj.preview_fresh(d, eff)}
    return brief


def video_outputs_view(d: dict[str, Any], eff: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """成片输出相关的界面形状：plan = 按当前设置每个平台会拿到什么（成片前就能看）；out = 主版本实际规格；
    variants = 成片后每个平台的那一版（[{platform, url, w, h, fps, codec, bit_depth, hdr, mp4_size}]）；
    hints = 素材识别出来的 Log / HDR / 高帧率 / 变形 / 可变帧率；lut = 用着的 LUT（只给名字与标签）。"""
    did = int(d["id"])
    v = d.get("video") or {}
    spec = v.get("spec") or {}
    try:
        plan = vp.plan_outputs(spec, list(d.get("channels") or []))
    except Exception:  # noqa: BLE001 旧草稿的怪规格：界面不显示预览，别让整条草稿打不开
        plan = {"mode": "per_platform", "encodes": [], "per_platform": {}, "notes": []}
    variants = []
    raw_var = v.get("variants")
    var: dict[str, Any] = raw_var if isinstance(raw_var, dict) else {}
    for c in d.get("channels") or []:
        x = var.get(c)
        if isinstance(x, dict) and x.get("mp4"):
            variants.append({"platform": c, "url": _url(did, str(x["mp4"]).rsplit("/", 1)[-1]),
                             **{k: x.get(k) for k in ("w", "h", "fps", "codec", "bit_depth", "hdr", "mp4_size",
                                                      "bit_rate", "encoder")}})
    lut = spec.get("lut") if isinstance(spec.get("lut"), dict) else None
    return {"plan": {"mode": plan["mode"], "per_platform": plan["per_platform"], "notes": plan["notes"],
                     "encodes": [{k: e.get(k) for k in ("name", "short_side", "codec", "bit_depth", "hdr", "fps", "master",
                                                        "rate", "audio_kbps", "platforms")} for e in plan["encodes"]]},
            "out": v.get("out") if isinstance(v.get("out"), dict) else None, "variants": variants,
            "hints": cj.source_hints(d, eff),
            "lut": {"name": lut.get("name"), "label": lut.get("label") or ""} if lut else None}


# ── 元数据 ───────────────────────────────────────────────────────────────
@router.get("/api/content/meta")
async def content_meta(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """枚举与显示名、上传上限、成片/工程包模块是否就绪（前端据此决定按钮显不显示）。

    publish：Facebook 主页 / Instagram / Threads 各自的自动发布状态——auto=自动发布可用 / coming_soon=即将开放
    （服务商的平台审核还没过）/ not_connected=未连接（老板去「发布渠道」里连）。不含任何令牌。"""
    eid = await _ctx(user)
    pa.ensure_adapters()
    try:
        from poc_pharma.channels import publish_connect
        publish = await publish_connect.auto_status(eid)
    except Exception:  # noqa: BLE001 状态拿不到：一律按「未连接」显示（不会自动发布）
        publish = {}
    pub_view = {c: publish.get(c) or {"state": "not_connected", "label": "未连接", "reason": "", "account": ""}
                for c in cs.CHANNELS if c in pa.ADAPTERS}
    auto = await _auto(eid)
    from poc_pharma.channels import publish_tiktok as ptt
    tiktok_meta = {"privacy_labels": dict(ptt.PRIVACY_LABELS), "labels": dict(ptt.LABELS),
                   "defaults": cs.norm_tiktok_opts({}), "us_note": ptt.MSG["us_note"],
                   "links": {"music_usage": ptt.MUSIC_USAGE_URL, "branded_content_policy": ptt.BC_POLICY_URL}}
    from poc_pharma.channels import publish_youtube as pyt
    youtube_meta = {"settings": platform_rules.RULES["youtube"]["settings"], "defaults": pyt.default_opts(),
                    "certify": pyt.MSG["certify"], "shorts_hint": pyt.MSG["shorts_hint"],
                    "quota_hint": pyt.MSG["quota_hint"], "kids_note": pyt.MSG["kids_note"],
                    "links": {"terms": pyt.YT_TERMS_URL, "guidelines": pyt.YT_GUIDELINES_URL, "studio": pyt.YT_STUDIO_URL}}
    from poc_pharma.channels import publish_bilibili as pbl
    bilibili_meta = {"copyright_labels": {str(k): v for k, v in pbl.COPYRIGHT_LABELS.items()}, "labels": dict(pbl.LABELS),
                     "defaults": cs.norm_bilibili_opts({}), "declaration": pbl.declaration(),
                     "no_api_fields": pbl.MSG["no_api_fields"], "source_hint": pbl.MSG["source_hint"]}
    return {
        "kinds": [{"key": k, "label": cs.KIND_LABELS[k]} for k in cs.KINDS],
        "channels": [{"key": c, "label": cs.CHANNEL_LABELS[c],
                      "manual": c in cs.MANUAL_CHANNELS or (pub_view.get(c) or {}).get("state") != "auto",
                      "auto": (pub_view.get(c) or {}).get("state") == "auto"} for c in cs.CHANNELS],
        "publish": pub_view,
        "tiktok": tiktok_meta,
        "youtube": youtube_meta,
        "bilibili": bilibili_meta,
        # 各平台发布要求与每帖设置（规则表 shared.platform_rules·前端实时判定用）+ 每个平台这家企业走自动还是手动
        "rules": platform_rules.public_rules(),
        "modes": {c: ("auto" if c in auto else "manual") for c in cs.CHANNELS},
        "statuses": [{"key": s, "label": cs.STATUS_LABELS[s]} for s in cs.STATUSES],
        "langs": list(cs.LANGS), "aspects": list(cj.ASPECTS),
        # image_mb/video_mb/audio_mb = 一个请求一次传完的上限（旧版页面按这个拦·新版超过一片自动分片）；file_mb=各类单文件上限、
        # chunk_mb=分片大小、free_mb=本机还能放多少（扣了余量与进行中上传）、quota_left_mb=企业素材配额还剩多少（没设配额 =
        # null）
        "limits": _limits(eid),
        # 服务器文件夹导入：配了才开·只给老板、经理（员工看到的是 false=入口不显示·端点也 403）
        "import": {"enabled": cs.is_manager(user) and _import_enabled()},
        "render_ready": cj.render_available(), "package_ready": cj.package_available(),
        # 成片画幅 / 帧率 / 分辨率 / 编码 / 码率预设与各平台输出规格；本机编码器（没有显卡时不起任何子进程）
        "video_presets": vp.public(), "encoder": await _encoder_status(),
        # 后半：视频引擎（增强版 = 渲染容器在·能做 Log 自动还原 / 解 APV 等）+ Log 还原观感
        "render_engine": engine_view(await _engine_status()), "log_restore": video_log.public(),
        # 本机出片：这家企业新视频素材是否本地优先（应用端据此只传代理与截图）/ 服务器会不会把出片派给员工电脑
        "local_render": _local_render_meta(eid),
        # （审计 G-Y6）：中央托管（多租户栈）下自动发布通道恒空（publish_connect.auto_channels）——界面如实说「托管模式暂只支持
        # 下载素材包手动发布，自动发布下一版开放」；私有化 False、不多说话
        "hosted_manual_only": _hosted_manual_only(),
    }


def _hosted_manual_only() -> bool:
    try:
        from poc_pharma.shared import hosting
        return bool(hosting.is_hosted())
    except Exception:  # noqa: BLE001 判不了：不多说话
        return False


def _local_render_meta(eid: int) -> dict[str, Any]:
    try:
        from poc_pharma.shared import hosting
        return {"local_first": hosting.local_first(eid), "desktop_render": hosting.dispatch_mode() != "off"}
    except Exception:  # noqa: BLE001 判不了：按旧行为（上传原片·不派给电脑）
        return {"local_first": False, "desktop_render": False}


def _limits(eid: int) -> dict[str, Any]:
    from poc_pharma.shared import content_upload as cu
    mb = cj._MB
    single = cj.MAX_SINGLE_BYTES
    out: dict[str, Any] = {
        "image_mb": min(cj.MAX_IMAGE_BYTES, single) // mb, "video_mb": min(cj.MAX_VIDEO_BYTES, single) // mb,
        "audio_mb": min(cj.MAX_AUDIO_BYTES, single) // mb, "media_per_draft": cs.MAX_MEDIA,
        "file_mb": {"image": cj.MAX_IMAGE_BYTES // mb, "raw_photo": cj.MAX_RAW_PHOTO_BYTES // mb,
                    "video": cj.MAX_VIDEO_BYTES // mb, "audio": cj.MAX_AUDIO_BYTES // mb},
        "chunk_mb": cu.CHUNK_BYTES // mb, "single_mb": single // mb, "free_mb": None, "quota_left_mb": None}
    try:
        st = cu.disk_status(eid)
        if st["available"] is not None:
            out["free_mb"] = int(st["available"]) // mb
        if st["quota_left"] is not None:
            out["quota_left_mb"] = int(st["quota_left"]) // mb
    except Exception:  # noqa: BLE001 拿不到磁盘信息：不显示「还能放多少」
        pass
    return out


def _import_enabled() -> bool:
    try:
        from poc_pharma.shared import content_upload as cu
        return cu.import_root() is not None
    except Exception:  # noqa: BLE001
        return False
async def _engine_status() -> dict[str, Any]:
    try:
        from poc_pharma.shared import render_remote
        return await asyncio.to_thread(render_remote.status)
    except Exception:  # noqa: BLE001 探测出错：按标准版显示
        return {"engine": "local", "available": False, "hw": False, "pro": {}}


# 系统页「视频引擎」：只出人话与专业名词（中文原文·英/马译文在前端词典）。全设备适配：所有客户机都有渲染容器，按「谁在
# 加速」显示 NVIDIA 显卡加速 / Intel 加速 / AMD 加速 / CPU（加速方 = 渲染容器里真实试编 + 回读通过的那一家）。
ENGINE_LABELS: dict[str, str] = {"render_nvidia": "增强版（NVIDIA 显卡加速）", "render_intel": "增强版（Intel 加速）",
                                 "render_amd": "增强版（AMD 加速）", "render_gpu": "增强版（显卡加速）",
                                 "render_cpu": "增强版（CPU）", "local": "标准版"}
_ACCELS = ("nvidia", "intel", "amd", "gpu")
PRO_LABELS: tuple[tuple[str, str], ...] = (
    ("log_restore", "Log 自动还原（S-Log3 / V-Log / D-Log / Canon Log 2·3 / Apple Log / Blackmagic Film）"),
    ("apv", "三星 APV"),
    ("prores_raw", "Apple ProRes RAW"),
    ("hevc_422_hw_dec", "HEVC 4:2:2 10bit 显卡解码"),
    ("h264_422_hw_dec", "H.264 4:2:2 10bit 显卡解码"),
    ("h264_10_hw_enc", "H.264 10bit 显卡编码"),
    ("hevc_422_hw_enc", "HEVC 4:2:2 10bit 显卡编码"),
)


def engine_view(st: dict[str, Any]) -> dict[str, Any]:
    """render_remote.status() → 界面形状：{engine, key, label, hw, accel, tech, gpu, pro: [{key, label}], closed: [{key, label}]}。
    accel = 谁在加速（nvidia / intel / amd / gpu / cpu）；tech = 编码的专业名词；
    pro = 真实探测通过、能处理的专业素材；closed = 引擎能解但这台机器设置里关着的（PRORES_RAW_DECODE=0）。"""
    on = bool(st.get("available")) and st.get("engine") == "render"
    hw = on and bool(st.get("hw"))
    accel = str(st.get("accel") or ("gpu" if hw else "cpu"))
    accel = (accel if accel in _ACCELS else "gpu") if hw else "cpu"
    key = f"render_{accel}" if on else "local"
    raw_pro = st.get("pro")
    pro: dict[str, Any] = raw_pro if isinstance(raw_pro, dict) else {}
    return {"engine": "render" if on else "local", "key": key, "label": ENGINE_LABELS[key], "hw": hw,
            "accel": accel if on else "", "tech": str(st.get("tech") or "") if on else "",
            "gpu": str(st.get("gpu") or "") if hw else "",
            "pro": [{"key": k, "label": lb} for k, lb in PRO_LABELS if on and pro.get(k)],
            "closed": [{"key": "prores_raw", "label": "Apple ProRes RAW（未开放）"}] if on and pro.get("prores_raw_closed")
            else []}


@router.get("/api/content/video-engine")
async def video_engine(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """系统页「视频引擎」：增强版（NVIDIA 显卡加速 / Intel 加速 / AMD 加速 / CPU）/ 标准版 + 能处理哪些专业素材
    （只在真实探测通过后列出）。"""
    await _ctx(user)
    from poc_pharma.shared import render_remote
    return {**engine_view(await _engine_status()), "log_restore": video_log.public(),
            # 商标归属说明（系统页这一块放完整的一句·中文原文·英 / 马在前端词典）
            "trademark": render_remote.PRORES_TRADEMARK_NOTICE}


async def _encoder_status() -> dict[str, Any]:
    try:
        from poc_pharma.shared import video_encoders
        return await asyncio.to_thread(video_encoders.status)
    except Exception:  # noqa: BLE001 探测出错：按 CPU 显示
        return {"family": "cpu", "label": "CPU 软件编码", "hw": False}


# ── 草稿增删改查 ─────────────────────────────────────────────────────────
@router.get("/api/content/drafts")
async def list_drafts(status: str | None = Query(default=None), mine: int = 0,
                      limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                      user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """老板/经理=全企业（mine=1 只看自己的）；员工=只看自己的。"""
    eid = await _ctx(user)
    owners = None if (cs.is_manager(user) and not mine) else cs.owner_keys(user)
    try:
        items, total = await cs.list_drafts(eid, owners=owners, status=status or None, limit=limit, offset=offset)
    except cs.ContentError as exc:
        raise _err(exc) from None
    auto = await _auto(eid, items)
    # 素材识别合并结果一次读一批（预览是否过期要按它核对；与详情视图同一份口径）
    effs = await cj.effective_media_many(eid, [d for d in items if _is_video(d)])
    return {"items": [view(d, user, auto=auto, eff=effs.get(int(d["id"])) if _is_video(d) else None) for d in items],
            "total": total}


@router.post("/api/content/drafts")
async def create_draft(body: DraftCreateBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid = await _ctx(user)
    try:
        d = await cs.create(eid, created_by=cs.actor_key(user), created_by_name=str(user.get("name") or ""),
                            kind=body.kind, title=body.title, body=body.body, hashtags=body.hashtags,
                            lang=body.lang, channels=body.channels,
                            platform_opts={**{k: v for k, v in (body.platform_opts or {}).items()
                                              if k not in ("tiktok", "bilibili")},
                                           **({"tiktok": body.tiktok.model_dump()} if body.tiktok else {}),
                                           **({"bilibili": body.bilibili.model_dump()} if body.bilibili else {})} or None)
    except cs.ContentError as exc:
        raise _err(exc) from None
    return await _view(d, user, eid)


@router.get("/api/content/drafts/{draft_id}")
async def get_draft(draft_id: int, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid, d = await _load(user, draft_id)
    return await _view(d, user, eid)


@router.put("/api/content/drafts/{draft_id}")
async def update_draft(draft_id: int, body: DraftUpdateBody,
                       user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """改内容：任何改动都让状态回到草稿（审批中的单随之作废，要重新提交）。"""
    eid, d = await _load(user, draft_id)
    fields = body.model_dump(exclude={"media_order", "tiktok", "bilibili", "platform_opts"}, exclude_none=True)
    if body.tiktok is not None or body.bilibili is not None or body.platform_opts is not None:
        # 给了的平台整份替换（别的平台的专属选项原样保留）；TikTok / B站只认各自的字段（选项形状与校验不同）
        po = {**(d.get("platform_opts") or {}),
              **{k: v for k, v in (body.platform_opts or {}).items() if k not in ("tiktok", "bilibili")}}
        if body.tiktok is not None:
            po["tiktok"] = body.tiktok.model_dump()
        if body.bilibili is not None:
            po["bilibili"] = body.bilibili.model_dump()
        po = {k: v for k, v in po.items() if v != {}}     # 全回到默认的平台：不留空壳（norm 也会丢）
        if po != (d.get("platform_opts") or {}):
            fields["platform_opts"] = po
    media = None
    if body.media_order is not None:
        by_id = {str(m.get("id")): m for m in d.get("media") or [] if isinstance(m, dict)}
        order = [by_id[i] for i in dict.fromkeys(str(x) for x in body.media_order) if i in by_id]
        media = order + [m for i, m in by_id.items() if i not in set(body.media_order)]
        if [m.get("id") for m in media] == [m.get("id") for m in d.get("media") or []]:
            media = None
    try:   # 重排是按刚读到的那份算的：带 updated_at 条件（期间别人加/删了素材 → 拒绝，不拿旧清单盖掉）
        out = await cs.update(eid, draft_id, fields, media=media,
                              expect_updated_at=d.get("updated_at") if media is not None else None)
    except cs.ContentError as exc:
        raise _err(exc) from None
    await _withdraw_if_pending(eid, d, out)
    return await _view(out, user, eid)


@router.delete("/api/content/drafts/{draft_id}")
async def delete_draft(draft_id: int, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid, _d = await _load(user, draft_id)
    try:
        await cs.delete(eid, draft_id)
    except cs.ContentError as exc:
        raise _err(exc) from None
    return {"ok": True, "message": MSG["deleted"]}


# ── 安全闸 / 提交 / 老板确认 ─────────────────────────────────────────────
@router.post("/api/content/drafts/{draft_id}/check")
async def check_draft(draft_id: int, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """过一遍发布安全闸（不提交）。返回 {draft, guard}。"""
    eid, d = await _load(user, draft_id)
    await _rate_limit(f"content:check:{eid}:{cs.actor_key(user)}", 20, MSG["too_fast"])
    from poc_pharma.shared import publish_guard
    if d["status"] not in cs.CHECKABLE:
        raise HTTPException(status_code=409, detail=MSG["no_check"])
    try:
        start = d["status"]
        moved = d if start == "checking" else await cs.set_status(eid, draft_id, "checking", expect=[start])
        if moved is None:
            raise HTTPException(status_code=409, detail=MSG["changed_check"])
        with _ai_ctx(user, eid):
            rep = await publish_guard.check_draft(moved)
        new = "ready" if rep["ok"] else "blocked"
        out = await cs.set_status(eid, draft_id, new, expect=["checking"], extra={"guard": rep})
    except cs.ContentError as exc:
        raise _err(exc) from None
    if out is None or cs.content_hash(out) != rep["body_hash"]:
        out = await cs.get(eid, draft_id)   # 检查期间被改过：报告照给，状态以库为准
    return {"draft": await _view(out, user, eid), "guard": rep}


@router.post("/api/content/drafts/{draft_id}/submit")
async def submit_draft(draft_id: int, body: SubmitBody | None = None,
                       user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """提交对外发布审批（任何角色都落单·老板自己的也要在预览里确认）。

    返回 {ok, pending_approval, ticket_id, message, draft} 或 {ok: false, blocked: 安全闸报告, message, draft}。"""
    eid, _d = await _load(user, draft_id)
    await _rate_limit(f"content:submit:{eid}:{cs.actor_key(user)}", 10, MSG["too_fast"])
    try:
        with _ai_ctx(user, eid):
            res = await pa.submit(_with_eid(user, eid), draft_id, channels=(body.channels if body else None))
        d = await cs.get(eid, draft_id)
    except cs.ContentError as exc:
        raise _err(exc) from None
    return {**res, "draft": await _view(d, user, eid)}


async def _tiktok_confirm(eid: int, d: dict[str, Any], body: DecideBody, by: str) -> str:
    """目标平台含 TikTok / B站、且已连这家的自动发布：老板确认时必须带上这家的每帖选项 + 勾选同意声明；选项不齐（没选可见范围、
    没选分区或自制/转载等）不许批。通过后把「确认了哪一份」记进 results（适配器发布前再核对·没有这条记录一律不自动发）。
    没连的平台 → 手动，不强求。（函数名沿用·B站同一套做法，两家一起处理·一次换指纹。）

    - 「当场改当场生效」：老板带回的选项和库里不同 = 在预览里当场改了——只改平台选项（正文/素材/平台不动）不用重新提交、
      不重跑发布检查：按新选项重算问题清单 → 待批单与草稿的指纹一起换成新的（都带「仍是原指纹·同一张单·仍待确认」条件，
      任一步没对上就拒绝本次确认，宁可让老板再点一次）→ 确认记录写的是新选项。
    - 「其他平台照发」：tiktok_skip=True → 这次 TikTok 不自动发（记下绑定本指纹·适配器见到就留给人手动），其它平台照常。

    返回确认后的最终内容指纹（当场改了选项 = 新指纹；否则 = 原指纹）——decide_draft 把它作为「老板在预览里确认的指纹」写进单子。"""
    cur = cs.content_hash(d)
    chans = d.get("channels") or []
    po = dict(d.get("platform_opts") or {})
    cand_po = dict(po)
    tt: dict[str, Any] | None = None           # {"skip": True} / {"seen", "stored"}
    bl: dict[str, Any] | None = None
    if "tiktok" in chans:
        from poc_pharma.channels import publish_tiktok as ptt
        if await ptt.auto_ready(eid):
            if body.tiktok_skip:
                tt = {"skip": True}
            else:
                stored = ptt.tiktok_opts(d)
                seen = cs.norm_tiktok_opts(body.tiktok.model_dump()) if body.tiktok is not None else None
                if seen is None:
                    raise HTTPException(status_code=409, detail=MSG["tt_confirm"])
                if seen != stored:
                    cand_po["tiktok"] = seen
                tt = {"seen": seen, "stored": stored}
    if "bilibili" in chans:
        from poc_pharma.channels import publish_bilibili as pbl
        if await pbl.auto_ready(eid):
            bstored = pbl.bilibili_opts(d)
            try:
                bseen = cs.norm_bilibili_opts(body.bilibili.model_dump()) if body.bilibili is not None else None
            except cs.ContentError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from None
            if bseen is None:
                raise HTTPException(status_code=409, detail=MSG["bl_confirm"])
            if bseen != bstored:
                cand_po["bilibili"] = bseen
            bl = {"seen": bseen, "stored": bstored}
    if tt is None and bl is None:
        return cur
    cand = {**d, "platform_opts": cand_po} if cand_po != po else d
    if tt is not None and not tt.get("skip"):
        from poc_pharma.channels import publish_tiktok as ptt
        probs = ptt.option_problems(cand, scopes=await ptt.scopes_of(eid))
        if probs:
            raise HTTPException(status_code=409, detail=probs[0])
        if not body.tiktok_consent:
            raise HTTPException(status_code=409, detail=MSG["tt_consent"])
    if bl is not None:
        from poc_pharma.channels import publish_bilibili as pbl
        bprobs = pbl.option_problems(cand)
        if bprobs:
            raise HTTPException(status_code=409, detail=bprobs[0])
        if not body.bilibili_consent:
            raise HTTPException(status_code=409, detail=MSG["bl_consent"])
    changed = cand is not d
    old = str(d.get("content_hash") or "")
    final = cs.content_hash(cand) if changed else cur
    at = cj._now()
    patch: dict[str, Any] = {}
    if tt is not None:
        if tt.get("skip"):
            patch.update(tiktok_skip={"hash": final, "by": by, "at": at}, tiktok_consent=None)
        else:
            from poc_pharma.channels import publish_tiktok as ptt
            consent: dict[str, Any] = {"opts": tt["seen"], "by": by, "at": at, "declaration": ptt.declaration(tt["seen"])}
            adj = {"adjusted_from": tt["stored"]} if tt["seen"] != tt["stored"] else {}
            patch.update(tiktok_consent={"hash": final, **adj, **consent}, tiktok_skip=None)
    if bl is not None:
        from poc_pharma.channels import publish_bilibili as pbl
        badj = {"adjusted_from": bl["stored"]} if bl["seen"] != bl["stored"] else {}
        patch["bilibili_consent"] = {"hash": final, **badj, "opts": bl["seen"], "by": by, "at": at,
                                     "declaration": pbl.declaration()}
    if not changed:
        await cs.merge_results(eid, d["id"], patch)
        return cur
    ticket = int(d["approval_id"])
    if not await pa.rehash_ticket(ticket, old, final):
        raise HTTPException(status_code=409, detail=MSG["tt_rebind"])
    out = await cs.rebind_pending_opts(eid, d["id"], cand["platform_opts"], ticket=ticket, old_hash=old, new_hash=final,
                                       results_patch=patch)
    if out is None:
        await pa.rehash_ticket(ticket, final, old)      # 草稿没写进去：单子指纹换回去（换不回也是执行时拒绝·不会误发）
        raise HTTPException(status_code=409, detail=MSG["tt_rebind"])
    return final


async def _youtube_confirm(eid: int, d: dict[str, Any], body: DecideBody, by: str) -> str:
    """目标平台含 YouTube 且已连 YouTube 自动发布 → 老板确认时必须带上 YouTube 设置 + 勾选「符合社区准则、同意按这些设置发布
    到这个频道」（YouTube 开发者政策：用户对隐私等设置有最终决定权、每次上传前明确同意、上传者确认内容符合社区准则）。
    设置不齐（隐私/儿童/AI 披露没选、定时已过、审核前选了公开）不许批。通过后把「确认了哪一份」记进 results（适配器发
    布前再核对）。与 TikTok 同样「当场改当场生效」：带回的设置和库里不同 = 老板在预览里当场改了 → 待批单与草稿的指纹带
    条件一起换（本次确认里 TikTok / B站先确认过的记录指纹也跟着换·确认的是同一次动作）。没连 YouTube → 手动，不强求。
    返回最终内容指纹。"""
    cur = cs.content_hash(d)
    if "youtube" not in (d.get("channels") or []):
        return cur
    from poc_pharma.channels import publish_youtube as pyt
    if not await pyt.auto_ready(eid):
        return cur
    stored = pyt.youtube_opts(d)
    if body.youtube is None:
        raise HTTPException(status_code=409, detail=MSG["yt_confirm"])
    try:
        seen = cs.norm_youtube_opts(body.youtube.model_dump())
    except cs.ContentError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    cand = {**d, "platform_opts": {**(d.get("platform_opts") or {}), "youtube": seen}} if seen != stored else d
    probs = pyt.option_problems(cand, allow_public=await pyt.public_allowed())
    if probs:
        raise HTTPException(status_code=409, detail=probs[0])
    if not body.youtube_consent:
        raise HTTPException(status_code=409, detail=MSG["yt_consent"])
    consent: dict[str, Any] = {"opts": seen, "by": by, "at": cj._now(), "certify": pyt.MSG["certify"]}
    if seen == stored:
        await cs.merge_results(eid, d["id"], {"youtube_consent": {"hash": cur, **consent}})
        return cur
    old, new = str(d.get("content_hash") or ""), cs.content_hash(cand)
    ticket = int(d["approval_id"])
    if not await pa.rehash_ticket(ticket, old, new):
        raise HTTPException(status_code=409, detail=MSG["tt_rebind"])
    patch: dict[str, Any] = {"youtube_consent": {"hash": new, "adjusted_from": stored, **consent}}
    r0 = d.get("results") or {}
    # 同一次确认里 TikTok / B站那几份记录：指纹跟着换（选项不变）——漏换 = 那家适配器核对指纹不过、不自动发
    for k in ("tiktok_consent", "tiktok_skip", "bilibili_consent"):
        x = r0.get(k)
        if isinstance(x, dict) and x.get("hash") == old:
            patch[k] = {**x, "hash": new}
    out = await cs.rebind_pending_opts(eid, d["id"], cand["platform_opts"], ticket=ticket, old_hash=old, new_hash=new,
                                       results_patch=patch)
    if out is None:
        await pa.rehash_ticket(ticket, new, old)        # 草稿没写进去：单子指纹换回去（换不回也是执行时拒绝·不会误发）
        raise HTTPException(status_code=409, detail=MSG["tt_rebind"])
    return new


@router.post("/api/content/drafts/{draft_id}/decide")
async def decide_draft(draft_id: int, body: DecideBody,
                       user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """老板在预览里点「确认发布」/「驳回」。批准必须带预览时看到的 content_hash（看到的=批的）。"""
    if str(user.get("role") or "") != "boss":
        raise HTTPException(status_code=403, detail=MSG["boss_only"])
    eid, d = await _load(user, draft_id)
    action = body.action.strip()
    if action not in ("approve", "reject"):
        raise HTTPException(status_code=400, detail=MSG["bad_action"])
    if d["status"] != "pending" or not d.get("approval_id"):
        raise HTTPException(status_code=409, detail=MSG["not_pending"])
    if action == "approve" and (body.content_hash.strip() != cs.content_hash(d)
                                or cs.content_hash(d) != str(d.get("content_hash") or "")):
        raise HTTPException(status_code=409, detail=MSG["hash_changed"])
    by = str(user.get("name") or user.get("account") or "老板")[:80]
    if action == "approve":
        final = await _tiktok_confirm(eid, d, body, by)
        if "youtube" in (d.get("channels") or []):
            d2 = d if final == cs.content_hash(d) else await cs.get(eid, draft_id)   # TikTok/B站当场改过：按新的一份接着确认
            final = await _youtube_confirm(eid, d2, body, by)
        # 把老板在预览里确认的最终指纹 + 确认人写进单子——执行前核对它，不是在这里确认的单（命令行/旧审批台/回滚旧版批过的）一律
        # 不执行
        if not await pa.mark_previewed(int(d["approval_id"]), final, by):
            raise HTTPException(status_code=409, detail=MSG["not_pending"])
    from poc_pharma.shared import approval_gate
    row = await approval_gate.decide(int(d["approval_id"]), approved=(action == "approve"), by=by,
                                     comment=body.comment[:500], eid=eid)
    if row is None:
        raise HTTPException(status_code=409, detail=MSG["not_pending"])
    await pa.drain(timeout=20)   # 执行在后台任务里：等它一会儿，好把最新状态带回界面
    out = await cs.get(eid, draft_id)
    return {"ok": True, "ticket": int(d["approval_id"]), "status": row["status"],
            "message": MSG["decided_ok"] if action == "approve" else MSG["decided_reject"],
            "draft": await _view(out, user, eid)}


# ── TikTok 每帖确认面板────────────────────────────────────────────
@router.get("/api/content/drafts/{draft_id}/tiktok/creator-info")
async def tiktok_creator_info(draft_id: int, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """TikTok 发布确认面板要的数据（前端**每次打开面板都调一次**·TikTok 发布规范要求现查）：
    账号昵称/用户名/头像、这条能选的可见范围（视频只能「所有人」）、互动开关哪些可用、账号最长视频时长、
    商业披露提示文字、发布声明（按当前选项给）、问题清单（按现查设置重算）、老板是否已确认这一份。
    没连 TikTok / 多企业共享部署 → connected=false，**一次都不调平台**。"""
    eid, d = await _load(user, draft_id)
    await _rate_limit(f"content:ttinfo:{eid}:{cs.actor_key(user)}", 30, MSG["too_fast"])
    from poc_pharma.channels import publish_tiktok as ptt
    return await ptt.creator_info(eid, d)


# ── YouTube 每帖确认面板────────────────────────────────────────────
@router.get("/api/content/drafts/{draft_id}/youtube/channel-info")
async def youtube_channel_info(draft_id: int, lang: str = Query(default="zh", pattern="^(zh|en|ms)$"),
                               user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """YouTube 发布确认面板 / 草稿编辑要的数据（前端每次打开确认面板都调一次）：发到哪个频道（授权时现查并存下）、
    今天的发布名额（中央账本）、类别与语言选项（YouTube 现查·本机缓存一天）、Shorts 提示、问题清单（含「审核前只能
    不公开 / 私享」）、老板是否已确认这一份。没连 YouTube / 多企业共享部署 → connected=false，**一次都不调平台**。"""
    eid, d = await _load(user, draft_id)
    await _rate_limit(f"content:ytinfo:{eid}:{cs.actor_key(user)}", 30, MSG["too_fast"])
    from poc_pharma.channels import publish_youtube as pyt
    return await pyt.channel_info(eid, d, lang=lang)


# ── B站每帖确认面板（国内平台）────────────────────────────────────────────
@router.get("/api/content/drafts/{draft_id}/bilibili/info")
async def bilibili_info(draft_id: int, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """B站投稿设置面板要的数据（前端每次打开面板都调一次）：账号昵称、二级分区表（现查·分区编号投稿要用）、版权类型说明、
    投稿声明、问题清单（按现查分区重算）、老板是否已确认这一份。没连 B站 / 多企业共享部署 → connected=false，一次都不调平台。"""
    eid, d = await _load(user, draft_id)
    await _rate_limit(f"content:blinfo:{eid}:{cs.actor_key(user)}", 30, MSG["too_fast"])
    from poc_pharma.channels import publish_bilibili as pbl
    return await pbl.creator_info(eid, d)


# ── 素材 ─────────────────────────────────────────────────────────────────
@router.post("/api/content/drafts/{draft_id}/media")
async def upload_media(draft_id: int, file: UploadFile = File(...),
                       user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """上传一个素材（图片/视频/音频·按文件头判定类型·服务端重命名）。返回 {media, draft}。"""
    eid, d = await _load(user, draft_id)
    if d["status"] not in cs.EDITABLE or (d.get("results") or {}).get("publishing"):
        raise HTTPException(status_code=409, detail=MSG["locked"])
    scan: dict[str, Any] = {}
    try:   # C10-1：入库前先查毒（拦下 = 422 + 那句话·文件当场删）；结果放进回包（没配引擎 =「未启用查毒」）
        item = await cj.save_upload(eid, d, file, uid=user.get("user_id"), scan_out=scan)
    except cs.ContentError as exc:
        raise _err(exc) from None

    async def _add(cur: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        media = [m for m in cur.get("media") or [] if isinstance(m, dict)]
        if sum(int(m.get("size") or 0) for m in media) + int(item["size"]) > cj.MAX_DRAFT_BYTES:
            raise cs.ContentError("文件太大了，请压缩后再传")
        return [*media, item], None

    try:   # 按现读的素材清单追加、带 updated_at 条件写（多标签页/Aria 同时增删不再互相覆盖）
        before, out = await cs.edit_media(eid, draft_id, _add)
    except cs.ContentError as exc:
        cj.drop_media_file(eid, draft_id, item["name"])
        if isinstance(exc, cs.DraftNotFoundError):   # 上传途中草稿被删了：别留下刚被重新建出来的目录
            cs.remove_media_dir(eid, draft_id)
        raise _err(exc) from None
    await _withdraw_if_pending(eid, before, out)
    v = await _view(out, user, eid)
    res: dict[str, Any] = {"media": next((x for x in v["media"] if x.get("id") == item["id"]), v["media"][-1]), "draft": v}
    if scan:
        res["scan"] = scan
    return res


@router.delete("/api/content/drafts/{draft_id}/media/{media_id}")
async def delete_media(draft_id: int, media_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid, d = await _load(user, draft_id)
    if not any(isinstance(m, dict) and str(m.get("id")) == media_id for m in d.get("media") or []):
        raise HTTPException(status_code=404, detail=MSG["media_missing"])
    got: dict[str, Any] = {}

    async def _drop(cur: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        media = [m for m in cur.get("media") or [] if isinstance(m, dict)]
        hit = next((m for m in media if str(m.get("id")) == media_id), None)
        if hit is None:      # 另一个标签页刚删掉了
            raise HTTPException(status_code=404, detail=MSG["media_missing"])
        got["hit"] = hit
        spec = ((cur.get("video") or {}).get("spec") or {})
        video = None
        reset = False
        if any(str(s.get("media_id")) == media_id for s in spec.get("shots") or [] if isinstance(s, dict)) \
                or spec.get("music") == f"media:{media_id}":
            spec2 = {**spec, "shots": [s for s in spec.get("shots") or [] if str(s.get("media_id")) != media_id]}
            if spec2.get("music") == f"media:{media_id}":
                spec2["music"] = "soft_keys"
            # 旧成片里还烧着被删镜头的字：成片产物一并作废，要求重新成片
            video = {**(cur.get("video") or {}), "spec": spec2, **{k: None for k in cj._OUTPUT_KEYS}, "render": {}}
            reset = True
            if (cur.get("video") or {}).get("edit") or (cur.get("video") or {}).get("preview"):
                # 对话剪辑：剪辑描述也是这份规格——记成新的一版；用到这个素材的历史版本回不去了一并去掉；草稿预览作废
                from poc_pharma.shared import video_edit
                video["preview"] = None
                if (cur.get("video") or {}).get("edit"):
                    video["edit"] = video_edit.bumped(cur, "remove_media", by=str(user.get("name") or ""),
                                                      drop_media=media_id)
        elif (cur.get("video") or {}).get("edit"):
            from poc_pharma.shared import video_edit
            pe = video_edit.pruned(cur, media_id)
            if pe is not None:     # 当前剪辑没用它、历史版本用了：只去掉那几版（内容不变·版本号不变）
                video = {**(cur.get("video") or {}), "edit": pe}
        if (cur.get("video") or {}).get("preview") and hit.get("kind") in ("image", "video") \
                and (video or {}).get("preview", True) is not None:
            # 没写明镜头的草稿按全部素材出预览：删掉一个画面素材，旧预览里可能还有它 → 预览一并作废
            video = {**(video or cur.get("video") or {}), "preview": None}
        got["reset"] = reset
        return [m for m in media if m is not hit], video

    try:   # 读和写之间成片完成/别人改了素材 → 重读重算（不再拿旧快照盖掉新成片）
        before, out = await cs.edit_media(eid, draft_id, _drop)
    except cs.ContentError as exc:
        raise _err(exc) from None
    await _withdraw_if_pending(eid, before, out)
    hit = got["hit"]
    if str(hit.get("rel_path") or "").startswith(f"{eid}/{int(draft_id)}/"):
        cj.drop_media_file(eid, draft_id, str(hit.get("name") or ""))
    with contextlib.suppress(Exception):   # 删素材时它的代理文件一起删（同一文件的另一个素材条目还在就留着）
        from poc_pharma.shared import media_proxy
        media_proxy.drop_unused(eid, draft_id, out)
    with contextlib.suppress(Exception):   # 这个素材的人工判断 / 人工点选（带判断人姓名）一起删
        from poc_pharma.shared import media_library, media_organize
        await media_organize.forget(eid, draft_id, media_id)
        await media_library.forget(eid, draft_id, media_id)
    if got.get("reset"):
        cj.cancel_render(eid, draft_id)        # 正在做的成片也随之作废：叫它停下，不白跑完
    if got.get("reset") or ((before.get("video") or {}).get("preview") and not (out.get("video") or {}).get("preview")):
        cj._cleanup_outputs(cs.media_dir(eid, draft_id), out)   # 作废的成片 / 草稿预览文件不留成孤儿
    return {"ok": True, "draft": await _view(out, user, eid)}


# ── 成片 ─────────────────────────────────────────────────────────────────
@router.post("/api/content/drafts/{draft_id}/lut")
async def upload_lut(draft_id: int, file: UploadFile = File(...),
                     user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """上传用户自己的 .cube LUT（Log 素材还原用·我们不内置厂商 LUT）。校验后按我们的格式重写存进草稿目录，
    返回 {lut: {name, sha256, label, size}}；成片时在 RenderBody.lut 里带上 {name} 才会用。"""
    eid, d = await _load(user, draft_id)
    if d["status"] not in cs.EDITABLE or (d.get("results") or {}).get("publishing"):
        raise HTTPException(status_code=409, detail=MSG["locked"])
    await _rate_limit(f"content:lut:{eid}:{cs.actor_key(user)}", 20, MSG["too_fast"])
    buf = bytearray()
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        buf += chunk
        if len(buf) > video_lut.MAX_BYTES:
            raise HTTPException(status_code=400, detail="LUT 文件太大了（最大 16MB）")
    try:
        info = await asyncio.to_thread(video_lut.save, cs.media_dir(eid, draft_id), bytes(buf),
                                       cs.safe_label(file.filename))
    except video_lut.LutError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"lut": info}


@router.post("/api/content/drafts/{draft_id}/render")
async def render_draft(draft_id: int, body: RenderBody | None = None,
                       user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """排队成片（后台做·GET 同一路径看进度）。返回 {render, draft}。"""
    eid, _d = await _load(user, draft_id)
    if not cj.render_available():
        raise HTTPException(status_code=503, detail=MSG["render_not_ready"])
    patch: dict[str, Any] = {}
    lang = None
    if body is not None:
        for k in body.model_fields_set:
            if k == "lang":
                lang = body.lang
            else:
                patch[k] = getattr(body, k)
    try:
        out = await cj.queue_render(eid, draft_id, patch, lang=lang)
    except cs.ContentError as exc:
        raise _err(exc) from None
    from poc_pharma.shared.local_render import public_render
    return {"render": public_render((out.get("video") or {}).get("render") or {}), "draft": await _view(out, user, eid)}


@router.post("/api/content/drafts/{draft_id}/render/server")
async def render_server_confirm(draft_id: int, body: RenderServerBody,
                               user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """本机出片断开（或电脑没接单）后、服务器能出的那一刻先问员工：「要改用服务器出片吗？大约扣 N 积分」。choice=server → 查
    积分（不够 = 402 照现有提示）→ 交服务器整段重出（出完照常扣分）；choice=wait → 继续等电脑（期间合格电脑上线照常自
    动接单·最长等待到点标失败）。只在「等确认」状态有效，别的状态 409。看得到这条草稿的人才能答。"""
    from poc_pharma.shared import local_render
    eid, _d = await _load(user, draft_id)
    try:
        out = await local_render.confirm_server(eid, draft_id, body.choice,
                                                by=str(user.get("name") or user.get("account") or ""))
    except local_render.LocalRenderError as exc:
        hdr = {"X-QK-402": "points"} if exc.status == 402 else None   # 积分不足（不是断供）：前端不弹全屏拦截
        raise HTTPException(status_code=exc.status, detail=str(exc), headers=hdr) from None
    d = await cs.get(eid, draft_id)
    return {**out, "render": local_render.public_render((d.get("video") or {}).get("render") or {}),
            "draft": await _view(d, user, eid)}


@router.get("/api/content/drafts/{draft_id}/render")
async def render_status(draft_id: int, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """成片进度 {state: queued|running|done|failed, progress 0-100, error, …}。"""
    _eid, d = await _load(user, draft_id)
    v = d.get("video") or {}
    mp4 = str(v.get("mp4") or "").rsplit("/", 1)[-1]
    from poc_pharma.shared.local_render import public_render
    return {"render": public_render(v.get("render") or {}), "mp4_url": _url(int(d["id"]), mp4) if mp4 else None,
            "status": d.get("status")}


# ── 剪辑工程包 / 素材包 / 文件 ───────────────────────────────────────────
def _file(path: Any, name: str, *, download: bool = False) -> FileResponse:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    return FileResponse(path, media_type=cj.MIME_BY_EXT.get(ext, "application/octet-stream"),
                        filename=name if download else None, headers=headers,
                        content_disposition_type="attachment" if download else "inline")


@router.get("/api/content/drafts/{draft_id}/package")
async def download_package(draft_id: int, user: dict[str, Any] = Depends(current_user)) -> FileResponse:
    """剪辑工程包 zip（达芬奇/剪映/CapCut 通用；成片后可下·没有就现做）。"""
    eid, d = await _load(user, draft_id)
    if not cj.package_available():
        raise HTTPException(status_code=503, detail=MSG["package_not_ready"])
    if cj.guard_failed(d):    # 发布前复查没过 = 内容本身不合规
        raise HTTPException(status_code=409, detail=MSG["guard_failed"])
    v = d.get("video") or {}
    if v.get("mp4") and not v.get("timeline") and (v.get("render") or {}).get("where") == "desktop":
        # 本机出片：应用端交回的时间线不入库（里面是员工电脑上的路径）→ 工程包在应用端用本机原片导出
        raise HTTPException(status_code=409, detail=MSG["package_desktop"])
    if not v.get("mp4") or not v.get("timeline"):
        raise HTTPException(status_code=409, detail=MSG["not_rendered"])
    try:
        p = await cj.build_package(d)
    except cs.ContentError as exc:
        raise _err(exc) from None
    return _file(p, f"lucia_project_{int(draft_id)}.zip", download=True)


@router.get("/api/content/drafts/{draft_id}/share-pack")
async def download_share_pack(draft_id: int, user: dict[str, Any] = Depends(current_user)) -> FileResponse:
    """手机发布素材包 zip（老板确认后才有：成片/图片 + caption.txt + 三语说明）。"""
    eid, d = await _load(user, draft_id)
    if cj.guard_failed(d):
        raise HTTPException(status_code=409, detail=MSG["guard_failed"])
    if d["status"] not in cj.SHARE_READY:
        raise HTTPException(status_code=409, detail=MSG["share_not_ready"])
    try:
        p = await cj.build_share_pack(d)
    except cs.ContentError as exc:
        raise _err(exc) from None
    return _file(p, f"lucia_post_{int(draft_id)}.zip", download=True)


_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")


@router.get("/api/content/drafts/{draft_id}/files/{name}")
async def draft_file(draft_id: int, name: str, download: int = 0,
                     user: dict[str, Any] = Depends(current_user)) -> FileResponse:
    """读草稿里登记过的文件（预览/分享）。名字不合规/没登记/越出目录 → 404。"""
    eid, d = await _load(user, draft_id)
    if not _NAME.match(name or "") or ".." in name:
        raise HTTPException(status_code=404, detail=MSG["file_missing"])
    p = cs.safe_file(eid, draft_id, name, d)
    if p is None:
        raise HTTPException(status_code=404, detail=MSG["file_missing"])
    r = d.get("results") or {}
    v = d.get("video") or {}
    # 素材包 / 工程包走这里也要过同样的闸（原来任何状态都直接给已登记的 share_pack.zip）
    if r.get("share_pack") and name == str(r["share_pack"]).rsplit("/", 1)[-1]:
        if not cj.share_allowed(d):
            raise HTTPException(status_code=404, detail=MSG["file_missing"])
        try:
            p = await cj.build_share_pack(d)     # 出包前复查 + 内容指纹对不上就重打
        except cs.ContentError as exc:
            raise _err(exc) from None
    elif v.get("package") and name == str(v["package"]).rsplit("/", 1)[-1] and cj.guard_failed(d):
        raise HTTPException(status_code=404, detail=MSG["file_missing"])
    return _file(p, name, download=bool(download))


# ── 手动渠道：员工在 App 里发完后标记 ────────────────────────────────────
@router.post("/api/content/drafts/{draft_id}/mark-published")
async def mark_published(draft_id: int, body: MarkPublishedBody,
                         user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """把需要手动发布的平台标记为已发布（全部标完 → 已发布；标了一部分 → 部分已发布）。"""
    eid, d = await _load(user, draft_id)
    if d["status"] not in _MARK_STATES:
        raise HTTPException(status_code=409, detail=MSG["mark_state"])
    if cj.guard_failed(d):
        raise HTTPException(status_code=409, detail=MSG["guard_failed"])
    r = d.get("results") or {}
    if r.get("publishing"):   # 自动发布进行中不许标记（收尾会按平台合并结果、重算总状态）
        raise HTTPException(status_code=409, detail=MSG["mark_publishing"])
    link = body.link.strip()
    if link and (not re.match(r"^https?://", link, re.I) or len(link) > 500):
        raise HTTPException(status_code=400, detail=MSG["bad_link"])
    seen = r.get("channels") if isinstance(r.get("channels"), dict) else None
    chans = dict(seen or {})
    want = [str(c).strip().lower() for c in body.channels]
    if not want or any(c not in (d.get("channels") or []) or (chans.get(c) or {}).get("state") not in _MARKABLE
                       for c in want):
        raise HTTPException(status_code=400, detail=MSG["mark_channel"])
    who = str(user.get("name") or user.get("account") or "")[:80]
    for c in want:
        chans[c] = {"state": "published", "manual": True, "by": who, "at": cj._now(),
                    **({"link": link} if link else {})}
    left = [c for c in d.get("channels") or [] if (chans.get(c) or {}).get("state") not in ("published",)]
    new = "published" if not left else "partially_published"
    try:   # 写入条件：状态、单号、「没在发布中」、各平台结果都还是刚读到的样子（并发标记/新一轮发布开始了 → 409 重来）
        out = await cs.set_status(eid, draft_id, new, expect=[d["status"]],
                                  expect_approval=int(d["approval_id"]) if d.get("approval_id") else None,
                                  expect_results={"publishing": r.get("publishing"), "channels": seen},
                                  extra={"results": {"channels": chans}}, merge_results=True)
    except cs.ContentError as exc:
        raise _err(exc) from None
    if out is None:
        raise HTTPException(status_code=409, detail=MSG["changed_mark"])
    return {"ok": True, "message": MSG["marked"], "draft": await _view(out, user, eid)}
