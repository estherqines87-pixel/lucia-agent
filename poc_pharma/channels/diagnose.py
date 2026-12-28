"""通道连接诊断：授权/自检任一步失败 → 一句人话原因 + 下一步按钮。

分两层（与 Jev 落点统一契约同口径）：
1. **判断模型分类**（judge_slots.channel_diagnose）：把平台返回的错误码与字段（脱敏·不含令牌·不含编号）
   做成选择题，只问「最可能是哪一类原因」——它只做分类，不碰凭证、不生成文字。
2. **确定性规则兜底**：没接 / 拿不准 / 出错（返回 None）→ 按错误码映射表判。网络不通（平台根本没回）
   不用问模型，规则直接判。

文案（原因 + 下一步）一律来自本文件固定表——模型只选类别，绝不让它写给老板看的话。
"""
from __future__ import annotations

import re
from typing import Any

from poc_pharma.shared import platform_rules as _pr

# 自动发布「超出平台上限」两类的下一步说明：数字从规则表取（与内容中心、适配器同一份），不在这里另写
_LIM = _pr.limit
_TOO_LONG_NEXT = (f"Instagram 正文最多 {_LIM('instagram', 'text_max')} 字、{_LIM('instagram', 'tags_max')} 个话题、"
                  f"{_LIM('instagram', 'mentions_max')} 个 @；Threads 最多 {_LIM('threads', 'text_max')} 字、"
                  f"{_LIM('threads', 'links_max')} 个链接。请精简后重新提交")
_TOO_MANY_NEXT = (f"Facebook 一帖一个视频；Instagram 轮播最多 {_LIM('instagram', 'media_max')} 个；"
                  f"Threads 轮播 2~{_LIM('threads', 'media_max')} 个。请调整后重新提交")
# YouTube标题/描述/标签不合规的下一步：数字同样从规则表取
_YT_META_NEXT = (f"标题不能为空、最多 {_LIM('youtube', 'text_max', part='title')} 字；描述（正文和话题）最多 "
                 f"{_LIM('youtube', 'text_max', part='body_tags')} 字节；标题和描述里不能有 < 或 >；话题合计最多 "
                 f"{_LIM('youtube', 'tags_total')} 个字符。请修改后重新提交")

# 类别 → (原因, 下一步, 按钮动作)。动作：reauth=重新授权 / retry=重试 / meta_settings=打开 Meta 商务设置 /
# wa_manager=打开 WhatsApp 管理器 / ig_settings=看 Instagram 设置说明 / manual=手动填写 / support=联系服务台
KINDS: dict[str, tuple[str, str, str]] = {
    "permission_missing": ("授权时没有勾选全部权限或资产",
                           "请重新授权，在授权窗口里选中要接入的商业账号、号码或主页，并保留全部权限勾选", "reauth"),
    "token_invalid": ("授权已失效或已被撤销",
                      "可能是改过 Facebook 密码、在商务设置里移除了本应用，或令牌已过期。请重新授权", "reauth"),
    "number_unverified": ("号码还没有完成验证或注册",
                          "请在 WhatsApp 管理器里完成号码验证（短信或电话验证码）；如果这个号码以前设置过两步验证 PIN，"
                          "请先在管理器里关闭它，然后点「重试」", "wa_manager"),
    "ig_not_linked": ("主页没有关联 Instagram 专业账号，或没有开放私信访问",
                      "请把 Instagram 切换为专业账号并关联到这个主页，再到 Instagram「设置 → 消息 → 已连接的工具」"
                      "打开「允许访问消息」，然后重新授权", "ig_settings"),
    "app_not_approved": ("平台还没有开放这项接入",
                         "服务商的平台审核尚未完成，暂时只能用手动方式接入。请联系服务台", "support"),
    "payment_missing": ("WhatsApp 商业账号还没有添加付款方式",
                        "请在 WhatsApp 管理器的「概览」里添加付款方式，然后点「重试」", "wa_manager"),
    "rate_limited": ("平台暂时限制了请求频率", "请过几分钟再点「重试」", "retry"),
    "network": ("暂时连不上平台或服务商", "请检查本机网络后点「重试」；持续失败请联系服务台", "retry"),
    "webhook_failed": ("平台无法把消息推送到本机",
                       "请确认本机公网地址可以访问（https），然后点「重试」", "retry"),
    "other": ("平台返回了一个未能识别的错误", "请点「重试」；仍然失败可以改用手动填写，或联系服务台并提供下方错误码",
              "retry"),
    # 以下三类只由我方流程判明（不送分类·判断模型的选项里没有它们）
    "cancelled": ("授权窗口被关闭，或授权被取消了", "准备好后再点一次「用 Facebook 继续」", "reauth"),
    "expired": ("这次授权已过期", "授权需要在 15 分钟内完成，请重新开始", "reauth"),
    "asset_in_use": ("这个号码或主页已经连接在另一家企业的系统里",
                     "请先在原来的系统里断开连接，或联系服务台处理", "support"),
    # ── 自动发布（Facebook 主页 / Instagram / Threads）的失败类别——只走确定性规则 ──
    # 新增动作：edit=回内容中心改稿 / manual_pack=下载素材包手动发布 / check_platform=到平台上核对 /
    # platform_app=在手机 App 里按平台提示处理 / connect=到「发布渠道」里连接
    "content_rejected": ("平台认为这条内容不符合它的规范，拒绝发布",
                         "请对照平台的社区规范修改内容后重新提交，不要原样再发", "edit"),
    "media_invalid": ("图片或视频不符合平台要求（格式、大小、比例或时长）",
                      "请换一张图片或重新成片后再提交", "edit"),
    "media_fetch_failed": ("平台取不到要发布的图片或视频",
                           "请确认本机公网地址能从外网打开；稍后重新提交即可", "retry"),
    "quota_exceeded": ("今天在这个平台的发布次数已经用完",
                       "平台按 24 小时滚动计算，请明天再发，或下载素材包手动发布", "manual_pack"),
    "duplicate": ("平台认为这条内容和最近发过的重复", "请修改内容后再提交", "edit"),
    "account_restricted": ("这个账号正受到平台限制", "请在手机 App 里按平台提示处理后再发", "platform_app"),
    "text_too_long": ("正文或话题超出了平台上限", _TOO_LONG_NEXT, "edit"),
    "result_unknown": ("发布结果未知（网络中断）",
                       "为防止重复发布没有再试。请到平台上核对这条有没有发出去；确认没有发出去的话，6 小时后可以重新提交",
                       "check_platform"),
    "in_progress": ("这条内容上一次的发布还没有结束，或结果未知",
                    "为防止重复发布这次没有再发，请到平台上核对", "check_platform"),
    "not_connected": ("未连接，可下载素材包手动发布",
                      "老板在「系统状态 → 发布渠道」里连接后，以后就能自动发布", "manual_pack"),
    # 审查员的修改建议只关措辞、不拦自动发布——只有它没能复核（关了/超时/出错）才走到这里
    "review_pending": ("审查员这次没能复核，没有自动发布",
                       "请下载素材包手动发布；也可以修改内容后重新提交", "manual_pack"),
    "guard_blocked": ("发布前复查没有通过", "请回内容中心按提示修改后重新提交", "edit"),
    "media_missing": ("要发布的素材文件找不到了", "请回内容中心重新上传素材或重新成片后再提交", "edit"),
    "too_many_media": ("素材数量超出了这个平台一帖的上限", _TOO_MANY_NEXT, "edit"),
    "mixed_media": ("这个平台一帖不能同时放图片和视频", "请把图片和视频分成两条内容分别提交", "edit"),
    "text_only": ("这个平台不能只发文字", "Instagram 必须带图片或视频，请加上素材后重新提交", "edit"),
    "processing_timeout": ("平台处理图片或视频超时，这条没有发出去",
                           "请稍后重新提交；视频太大时可以先压缩", "retry"),
    # ── TikTok 自动发布（只走确定性规则·依据见 tiktok_kind 上方）──
    "tt_options": ("TikTok 发布选项没有确认完整，没有自动发布",
                   "请在内容中心设置 TikTok 选项（可见范围等），由老板在预览里确认后重新提交；也可以下载素材包手动发布",
                   "manual_pack"),
    "tt_settings_changed": ("TikTok 账号的发帖设置和确认时不一样了，这次没有发布",
                            "请回内容中心刷新 TikTok 选项、重新确认后提交", "edit"),
    "tt_processing": ("TikTok 已收到这条，但还在处理中，结果暂未确认",
                      "为防止重复发布，系统不会再自动发这条。请过一会儿到 TikTok 主页核对；发出去了可以在这里手动标记已发布",
                      "check_platform"),
    "url_unverified": ("服务商的媒体中转地址还没有在 TikTok 完成验证，平台拒绝拉取素材",
                       "这一步要服务商在 TikTok 后台完成域名验证；在那之前请下载素材包手动发布", "manual_pack"),
    "platform_error": ("平台暂时出了问题，这条没有发出去", "请稍后重新提交", "retry"),
    "region_blocked": ("平台拒绝了本机所在网络地区的请求", "请联系服务台", "support"),
    # TikTok 账号信息现查不到时，老板可以选这次 TikTok 先手动发（其它平台照常自动发）
    "tt_skipped": ("老板这次选择 TikTok 手动发布", "请下载素材包，在 TikTok App 里发布；发完回来点「标记已发布」",
                   "manual_pack"),
    # 素材中转能分清的两种失败（原来一律报「平台取不到素材」·排障方向会被带偏）
    "relay_too_large": ("视频或图片超过了素材中转的上限（95MB）",
                        "请把视频剪短或压缩后重新成片；也可以下载素材包手动发布", "manual_pack"),
    "relay_busy": ("服务商的素材中转这会儿忙，或本企业的中转额度暂时用满了", "请稍后重新提交", "retry"),
    # ── YouTube 自动发布（只走确定性规则·依据见 youtube_kind 上方）──
    "yt_options": ("YouTube 发布选项没有确认完整，没有自动发布",
                   "请在内容中心选好隐私设置、是否面向儿童和 AI 合成内容披露，由老板在预览里确认后重新提交；"
                   "也可以下载素材包手动发布", "manual_pack"),
    "yt_quota": ("今天 YouTube 发布名额用完",
                 "服务商所有客户共用 YouTube 每天的发布名额，今天的已经用完；名额在太平洋时间每天 0 点"
                 "（北京时间 15 点或 16 点）重置。请到时重新提交，或下载素材包在 YouTube Studio 里手动上传", "manual_pack"),
    "yt_public_locked": ("服务商的 YouTube 接口审核还没完成，暂时不能直接公开",
                         "这次请改选「不公开」或「私享」后重新提交；也可以下载素材包在 YouTube Studio 里手动发布", "edit"),
    "yt_metadata": ("标题、描述、话题或类别不符合 YouTube 的要求", _YT_META_NEXT, "edit"),
    "yt_copyright": ("YouTube 认为这条视频涉及版权或商标问题，没有通过",
                     "请换用自己有权使用的画面和配乐，重新成片后再提交；具体原因可以在 YouTube Studio 里查看", "edit"),
    "yt_no_channel": ("这个 Google 账号还没有 YouTube 频道",
                      "请先用这个账号在 YouTube 上创建频道（品牌账号请在授权时选对应的频道），再重新连接", "reauth"),
    # ── 国内平台（B站 / 快手 / 微信公众号 / 企业微信客户朋友圈）：只走确定性规则（依据见各 *_kind 上方）──
    "text_missing": ("这个平台必填的标题、话题或文字没有填写", "请按这个平台的要求补上后重新提交", "edit"),
    "video_required": ("这个平台只能发视频", "请先成片，或上传一个视频后重新提交；图文内容请改发别的平台", "edit"),
    "bl_options": ("B站投稿设置没有确认完整，没有自动发布",
                   "请在内容中心选好 B站分区和「自制 / 转载」，由老板在预览里确认后重新提交；也可以下载素材包手动发布",
                   "manual_pack"),
    "ks_limited": ("快手拒绝了这次发布：账号可能受到限制，或今天的发布次数已经用完",
                   "请在快手 App 里查看账号状态；没有问题的话明天再发，或下载素材包手动发布", "manual_pack"),
    "wx_bad_credentials": ("公众号的 AppID 或 AppSecret 不对",
                           "请到微信公众平台「设置与开发 → 开发接口管理 → 基本配置」核对后重新填写", "reauth"),
    "wx_ip_whitelist": ("本机的公网 IP 不在公众号的 IP 白名单里",
                        "请到微信公众平台「设置与开发 → 开发接口管理 → 基本配置」把本机公网 IP 加进「IP 白名单」，然后点「重试」",
                        "retry"),
    "wx_unverified": ("这个公众号没有接口发布权限",
                      "接口发布只给企业主体、已完成微信认证的公众号（2025 年 7 月起个人和未认证账号已收回）。"
                      "请完成认证，或下载素材包在公众号后台手动发", "manual_pack"),
    "wx_video_needs_mass": ("公众号接口只能用「群发」自动发视频，这条没有打开群发",
                            "请在公众号后台手动发这条视频；或打开「群发给全部关注者」后重新提交", "manual_pack"),
    "wecom_no_contact": ("企业微信应用还没有客户联系的接口权限",
                         "请企业微信管理员到「客户与上下游 → 客户联系 → API」把本应用加进「可调用接口的应用」，然后点「重试」",
                         "retry"),
    "wecom_ip": ("本机的公网 IP 不在企业微信应用的「企业可信 IP」里",
                 "请企业微信管理员在「应用管理 → 本应用 → 企业可信 IP」里加上本机公网 IP，然后点「重试」", "retry"),
    # 平台收下了、但一直在处理中（如公众号 publish_status=1 超过几分钟）：不是网络中断，也不能再发
    "publishing_pending": ("平台已收到这条，但还在处理中，结果暂未确认",
                           "为防止重复发布，系统不会再自动发这条。请过一会儿到平台上核对；发出去了可以在这里手动标记已发布",
                           "check_platform"),
    # 半自动：不是失败——发表任务已推给成员，等成员在企业微信里确认（平台结果按「待手动」记·可下载素材包与标记已发布）
    "moment_task_sent": ("已推给企业微信成员，等成员确认后才发到客户朋友圈",
                         "成员在企业微信里确认发表后，回到这里点「标记已发布」", "check_platform"),
}
KIND_NAMES: tuple[str, ...] = tuple(KINDS)
PUBLISH_KINDS: tuple[str, ...] = ("content_rejected", "media_invalid", "media_fetch_failed", "quota_exceeded",
                                  "duplicate", "account_restricted", "text_too_long", "result_unknown",
                                  "in_progress", "not_connected", "review_pending", "guard_blocked",
                                  "media_missing", "too_many_media", "mixed_media", "text_only",
                                  "processing_timeout", "tt_options", "tt_settings_changed", "tt_processing",
                                  "url_unverified", "platform_error", "region_blocked", "tt_skipped",
                                  "relay_too_large", "relay_busy", "yt_options", "yt_quota", "yt_public_locked",
                                  "yt_metadata", "yt_copyright", "yt_no_channel",
                                  "text_missing", "video_required", "bl_options",
                                  "ks_limited", "wx_bad_credentials", "wx_ip_whitelist", "wx_unverified",
                                  "wx_video_needs_mass", "wecom_no_contact", "wecom_ip", "moment_task_sent",
                                  "publishing_pending")

# 脱敏：令牌形状 / 长数字编号 / 手机号 / 邮箱 一律打码（judge.mask 之外再加一道·Meta 与 Telegram 令牌形状）
_SCRUB: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bEA[A-Za-z0-9]{20,}"), "[令牌]"),
    (re.compile(r"\b\d{5,12}:[A-Za-z0-9_-]{25,}"), "[令牌]"),
    (re.compile(r"[A-Za-z0-9_\-]{40,}"), "[已隐去]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[邮箱]"),
    (re.compile(r"\+?\d[\d \-]{9,}\d"), "[编号]"),
)


# 发布渠道（*_publish）连接/自检时的文案：同一类别、同一按钮动作，只换掉收消息场景的说法
# （原文提「允许访问消息」「消息推送到本机」「号码」「手动填写」「用 Facebook 继续」，发布渠道都对不上）
PUBLISH_TEXT: dict[str, tuple[str, str]] = {
    "permission_missing": ("授权时没有勾选全部权限",
                           "请重新授权，在授权窗口里选中要发布的主页或账号，并保留全部权限勾选"),
    "token_invalid": ("授权已失效或已被撤销",
                      "可能是改过账号密码、在平台上移除了本应用的授权，或授权已过期。请重新授权"),
    "ig_not_linked": ("这个主页没有关联 Instagram 专业账号",
                      "请在 Instagram App 里把账号切换为专业账号（商家或创作者），并关联到这个 Facebook 主页，然后重新授权"),
    "app_not_approved": ("平台还没有开放这项发布接入",
                         "服务商的平台审核尚未完成，这段时间请下载素材包手动发布"),
    "webhook_failed": ("平台取不到要发布的图片和视频",
                       "本机公网地址打不开，服务商的素材中转也还没开通。请联系服务台开通素材中转，"
                       "或确认本机公网地址能用 https 打开后点「重试」"),
    "other": ("平台返回了一个未能识别的错误", "请点「重试」；仍然失败请联系服务台并提供下方错误码"),
    "cancelled": ("授权窗口被关闭，或授权被取消了", "准备好后在连接向导里重新开始授权"),
    "asset_in_use": ("这个主页或账号已经连接在另一家企业的系统里",
                     "请先在原来的系统里断开连接，或联系服务台处理"),
}


def scrub(text: Any, limit: int = 300) -> str:
    s = str(text or "")
    for pat, repl in _SCRUB:
        s = pat.sub(repl, s)
    return s[:limit]


def error_fields(status: int, body: dict[str, Any] | None) -> dict[str, str]:
    """平台响应 → 送去分类的字段（只取错误码/类型/说明·全部脱敏）。Graph 与 Telegram 两种形状都认。"""
    b = body if isinstance(body, dict) else {}
    out: dict[str, str] = {"http": str(int(status or 0))}
    err = b.get("error")
    if isinstance(err, dict):                       # Graph API
        for k in ("code", "error_subcode", "type"):
            if err.get(k) not in (None, ""):
                out[k] = scrub(err.get(k), 40)
        for k in ("message", "error_user_title", "error_user_msg"):
            if err.get(k):
                out[k] = scrub(err.get(k))
        data = err.get("error_data")
        if isinstance(data, dict) and data.get("details"):
            out["details"] = scrub(data.get("details"))
    elif "ok" in b:                                 # Telegram Bot API
        if b.get("error_code") is not None:
            out["code"] = scrub(b.get("error_code"), 20)
        if b.get("description"):
            out["message"] = scrub(b.get("description"))
    for k in ("reason", "last_error_message", "code_verification_status", "status_hint"):
        if b.get(k):
            out[k] = scrub(b.get(k))
    return out


def _num(v: Any) -> int:
    s = str(v or "").strip()
    return int(s) if s.isdigit() else 0


def rule_kind(channel: str, step: str, f: dict[str, str]) -> str:
    """确定性映射（纯函数）。"""
    http = _num(f.get("http"))
    code, sub = _num(f.get("code")), _num(f.get("error_subcode"))
    msg = " ".join(f.get(k, "") for k in ("message", "error_user_title", "error_user_msg", "details",
                                           "reason", "last_error_message")).lower()
    if f.get("reason") in KINDS:                    # 我方自己判明的（如主页没关联 IG）
        return str(f["reason"])
    if http == 0 and not code:
        return "network"
    if channel == "telegram":
        if http in (401, 404) or code in (401, 404):
            return "token_invalid"
        if http == 429 or code == 429:
            return "rate_limited"
        if http == 409 or code == 409:             # 轮询与 webhook 冲突=设置态问题·非推送失败
            return "other"
        if "webhook" in msg or f.get("last_error_message") or step == "webhook":
            return "webhook_failed"
        return "other"
    if f.get("code_verification_status") and f["code_verification_status"].upper() != "VERIFIED":
        return "number_unverified"
    if code in (190, 102) or http == 401 or sub in (458, 459, 460, 463, 464, 467):
        return "token_invalid"
    if sub == 2018278 or "outside of allowed window" in msg:   # 24 小时窗外·code 10 但不是缺权限
        return "other"
    if code in (4, 17, 32, 613, 80007, 130429, 131056, 133016):
        return "rate_limited"
    if code in (133010, 133000, 133005, 133004, 131045) or "not registered" in msg:
        return "number_unverified"
    if code == 131042 or "payment" in msg:
        return "payment_missing"
    if "instagram" in msg and ("link" in msg or "connected" in msg or "professional" in msg):
        return "ig_not_linked"
    if any(w in msg for w in ("advanced access", "app review", "not approved", "app is not live",
                              "development mode", "tech provider")):
        return "app_not_approved"
    if code in (3, 10, 200, 230, 250, 270, 294, 299) or "permission" in msg:
        return "permission_missing"
    if http >= 500:
        return "network"
    return "other"


async def diagnose(channel: str, step: str, status: int = 0, body: dict[str, Any] | None = None,
                   *, reason: str = "") -> dict[str, Any]:
    """失败一步 → {kind, title, next, action, code, basis}。basis：classifier=判断模型 / rules=规则。"""
    f = error_fields(status, body)
    if reason:
        f["reason"] = reason
    kind: str | None = None
    basis = "rules"
    platform_answered = bool(_num(f.get("http")) or f.get("code") or f.get("message"))
    if platform_answered and not reason:
        try:
            from poc_pharma.shared import judge_slots
            kind = await judge_slots.channel_diagnose(channel, step, f)
        except Exception:  # noqa: BLE001 - 分类不可用 → 规则
            kind = None
        if kind in KINDS:
            basis = "classifier"
        else:
            kind = None
    if kind is None:
        kind = rule_kind(channel, step, f)
    title, nxt, action = KINDS[kind]
    if channel.endswith("_publish") and kind in PUBLISH_TEXT:
        title, nxt = PUBLISH_TEXT[kind]
    code = f.get("code", "")
    if f.get("error_subcode"):
        code = f"{code}/{f['error_subcode']}"
    return {"kind": kind, "title": title, "next": nxt, "action": action,
            "code": code or (f"HTTP {f['http']}" if f.get("http") not in ("0", "") else ""),
            "basis": basis, "step": step}


# ── 自动发布失败 → 类别（纯确定性·不问判断模型：发帖失败的原因要能复核，不能靠概率）──────────────
# 依据：
# - 2207042=当日限额；2207051=被判垃圾内容；2207050=账号受限；2207052=取不到素材；
#   2207004/2207005/2207009/2207023/2207026/2207028=素材不合规；2207010/2207040=正文超限）
# - Threads 容器状态 error_message https://developers.facebook.com/documentation/threads/troubleshooting.md
# - Graph API 通用错误：190=令牌失效；4/17/32/613=限流；368=被判违规；506=重复内容
_IG_RETRY_SUB = (2207001, 2207003, 2207032, 2207053, 2207008, 2207020, 2207006)
_IG_MEDIA_SUB = (2207004, 2207005, 2207009, 2207023, 2207026, 2207028, 2207057, 2207035, 2207036, 2207037)
_THREADS_MEDIA_ERR = ("FAILED_PROCESSING_AUDIO", "FAILED_PROCESSING_VIDEO", "INVALID_ASPEC_RATIO",
                      "INVALID_ASPECT_RATIO", "INVALID_BIT_RATE", "INVALID_DURATION", "INVALID_FRAME_RATE",
                      "INVALID_AUDIO_CHANNELS", "INVALID_AUDIO_CHANNEL_LAYOUT")


def publish_kind(status: int, body: dict[str, Any] | None) -> str:
    """平台对一次发布调用的错误 → 类别（纯函数）。"""
    f = error_fields(status, body)
    b = body if isinstance(body, dict) else {}
    if f.get("reason") in KINDS:
        return str(f["reason"])
    http = _num(f.get("http"))
    code, sub = _num(f.get("code")), _num(f.get("error_subcode"))
    msg = " ".join(f.get(k, "") for k in ("message", "error_user_title", "error_user_msg", "details")).lower()
    cmsg = str(b.get("error_message") or "").upper()     # Threads 容器状态里的错误说明
    if http == 0 and not code and not cmsg:
        return "network"
    if cmsg == "FAILED_DOWNLOADING_VIDEO" or sub in (2207052,) or "could not be fetched" in msg \
            or "failed to download" in msg:
        return "media_fetch_failed"
    if any(c in cmsg for c in _THREADS_MEDIA_ERR) or sub in _IG_MEDIA_SUB:
        return "media_invalid"
    if sub == 2207042 or "maximum number of posts" in msg or "publishing limit" in msg:
        return "quota_exceeded"
    if sub == 2207051 or code == 368 or "spam" in msg or "community standards" in msg or "abusive" in msg:
        return "content_rejected"
    if sub == 2207050 or "checkpoint" in msg or ("restricted" in msg and "account" in msg):
        return "account_restricted"
    if sub in (2207010, 2207040) or ("caption" in msg and ("long" in msg or "exceed" in msg)):
        return "text_too_long"
    if code == 506 or "duplicate" in msg:
        return "duplicate"
    if code in (190, 102) or http == 401 or sub in (458, 459, 460, 463, 464, 467):
        return "token_invalid"
    if code in (4, 17, 32, 613, 80001, 80002) or http == 429:
        return "rate_limited"
    if code in (324, 352, 1363040, 1363041, 1363042) or (("video" in msg or "image" in msg) and (
            "format" in msg or "aspect" in msg or "duration" in msg or "resolution" in msg)):
        return "media_invalid"
    if code in (3, 10, 200, 230, 250, 270, 294, 299) or "permission" in msg:
        return "permission_missing"
    e0 = b.get("error")
    err: dict[str, Any] = e0 if isinstance(e0, dict) else {}
    if sub in _IG_RETRY_SUB or code in (1, 2) or http >= 500 or err.get("is_transient") is True:
        return "network"
    return "other"


# 发布那一步（真正发帖的那次请求）收到的这些类别 = 平台明确拒绝了这次发布、没有发出去（可以改好后重新提交）；其它一律按
# 「结果未知」处理——平台说「临时错误」（Graph code 1/2、is_transient、5xx）时帖子可能已经建好了，再发一次就是重复发帖。
PUBLISH_REJECTED: frozenset[str] = frozenset({
    "content_rejected", "media_invalid", "media_fetch_failed", "quota_exceeded", "duplicate", "account_restricted",
    "text_too_long", "token_invalid", "permission_missing", "rate_limited", "app_not_approved", "url_unverified",
    "region_blocked", "too_many_media", "mixed_media", "text_only",
    # YouTube：这些都是平台在受理前就明确拒绝（没有建出视频）
    "yt_quota", "yt_public_locked", "yt_metadata", "yt_copyright", "yt_no_channel",
    # 国内平台：同样是受理前就明确拒绝
    "text_missing", "video_required", "ks_limited", "bl_options",
    "wx_bad_credentials", "wx_ip_whitelist", "wx_unverified", "wecom_no_contact", "wecom_ip"})


def publish_rejected(kind: str) -> bool:
    """发布那一步的失败类别是不是「平台明确拒绝、没发出去」。不是 → 调用方按结果未知处理（保留占位、不许重试）。"""
    return kind in PUBLISH_REJECTED


def retryable(status: int, body: dict[str, Any] | None) -> bool:
    """这次调用值不值得原样再试一次：只有网络/平台临时故障/限流才试；内容或素材问题绝不重试。"""
    return publish_kind(status, body) in ("network", "rate_limited")


def publish_diagnose(platform: str, step: str, status: int = 0, body: dict[str, Any] | None = None,
                     *, reason: str = "") -> dict[str, Any]:
    """自动发布失败 → {kind, title, next, action, code, step}（文案全部来自固定表）。"""
    if platform == "tiktok":            # TikTok 的错误形状与码表和 Graph 不同（HTTP 200 + 顶层 code）
        kind = reason if reason in KINDS else tiktok_kind(status, body)
        body = tiktok_body(body)
    elif platform == "youtube":         # Google API 错误形状（error.errors[].reason）+ 上传后的 rejectionReason/failureReason
        kind = reason if reason in KINDS else youtube_kind(status, body)
        body = youtube_body(body)
    elif platform in CN_KIND:           # 国内平台：各自的错误形状与码表（确定性·不问判断模型）
        kind = reason if reason in KINDS else CN_KIND[platform](status, body)
        body = cn_body(body)
    else:
        kind = reason if reason in KINDS else publish_kind(status, body)
    title, nxt, action = KINDS[kind]
    f = error_fields(status, body)
    code = f.get("code", "")
    if f.get("error_subcode"):
        code = f"{code}/{f['error_subcode']}"
    cm = str((body or {}).get("error_message") or "") if isinstance(body, dict) else ""
    if not code and cm:
        code = scrub(cm, 40)
    return {"kind": kind, "title": title, "next": nxt, "action": action,
            "code": code or (f"HTTP {f['http']}" if f.get("http") not in ("0", "") else ""),
            "basis": "rules", "step": step, "platform": platform}


# ── TikTok（TikTok API for Business）：HTTP 200 + 顶层 code·发布状态 FAILED 带 reason ─────────────
# 依据（查）：
# - 返回码总表 https://business-api.tiktok.com/portal/docs?id=1737172488964097
#   （40102/40104/40105=访问令牌过期/为空/无效；40103/40107/40131=刷新令牌过期/无效/换令牌鉴权失败；
#     40100/40016/40133=请求太频繁；40001/40125=没有权限；40118=不在白名单；41000=请求来源地区被禁；
#     40902/40903/40912/40913=取不到网址/图片；50000/50002/60001=平台侧故障或维护）
# - 发布失败原因表 https://business-api.tiktok.com/portal/docs?id=1810515090228226
_TT_TOKEN = frozenset({40101, 40102, 40103, 40104, 40105, 40107, 40110, 40115, 40131})
_TT_RATE = frozenset({40016, 40100, 40132, 40133})
_TT_PERM = frozenset({40001, 40125})
_TT_APP = frozenset({40113, 40118, 40124})
_TT_FETCH = frozenset({40902, 40903, 40912, 40913})
_TT_PARAM = frozenset({40000, 40002, 40700, 40905, 40906, 40907, 40908, 40914, 40915})
_TT_RETRY = frozenset({40201, 40202, 50000, 50002, 51305, 60001})
_TT_REASON: dict[str, str] = {
    "file_format_check_failed": "media_invalid", "duration_check_failed": "media_invalid",
    "frame_rate_check_failed": "media_invalid", "picture_size_check_failed": "media_invalid",
    "internal": "platform_error", "video_pull_failed": "media_fetch_failed", "photo_pull_failed": "media_fetch_failed",
    "auth_removed": "token_invalid", "spam_risk_too_many_posts": "quota_exceeded",
    "spam_risk_user_banned_from_posting": "account_restricted", "spam_risk_text": "content_rejected",
    "spam_risk": "content_rejected", "publish_cancelled": "other",
}


def _tt_code(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    s = str(v or "").strip()
    return int(s) if s.isdigit() else None


def tiktok_body(body: dict[str, Any] | None) -> dict[str, Any]:
    """TikTok 响应 → Graph 同形（{error:{code, message}}），好让 error_fields / 错误码显示照常工作。已是同形的原样返回。"""
    b = body if isinstance(body, dict) else {}
    if isinstance(b.get("error"), dict):
        return b
    reason = str(b.get("tt_reason") or "")
    if reason:
        return {"error": {"code": scrub(reason, 40), "message": scrub(reason)}}
    code = _tt_code(b.get("code"))
    if code is None or code == 0:
        return {}
    return {"error": {"code": code, "message": scrub(b.get("message"))}}


def tiktok_kind(status: int, body: dict[str, Any] | None) -> str:
    """TikTok 一次调用（或发布状态 FAILED）→ 类别（纯函数·不问判断模型）。"""
    b = body if isinstance(body, dict) else {}
    if b.get("reason") in KINDS:
        return str(b["reason"])
    reason = str(b.get("tt_reason") or "").strip().lower()
    if reason:
        return _TT_REASON.get(reason, "other")
    err = b.get("error")
    if isinstance(err, dict):                       # 已转成 Graph 同形的
        code = _tt_code(err.get("code"))
        msg = str(err.get("message") or "").lower()
    else:
        code = _tt_code(b.get("code"))
        msg = str(b.get("message") or "").lower()
    http = int(status or 0)
    if http == 0 and code is None:
        return "network"
    if code in _TT_TOKEN or http == 401:
        return "token_invalid"
    if code in _TT_RATE or http == 429:
        return "rate_limited"
    if code == 41000:
        return "region_blocked"
    if code in _TT_APP:
        return "app_not_approved"
    if code in _TT_PERM or http == 403:
        return "permission_missing"
    if code in _TT_FETCH:
        return "media_fetch_failed"
    if code == 40050:
        return "duplicate"
    if code in _TT_PARAM:
        if any(w in msg for w in ("verif", "property", "ownership")):
            return "url_unverified"
        if ("caption" in msg or "title" in msg) and any(w in msg for w in ("length", "long", "exceed")):
            return "text_too_long"
        if any(w in msg for w in ("video", "image", "photo", "duration", "resolution", "format", "frame", "size")):
            return "media_invalid"
        return "other"
    if code in _TT_RETRY or http >= 500:
        return "platform_error"
    return "other"


def tiktok_retryable(status: int, body: dict[str, Any] | None) -> bool:
    """TikTok 这次调用值不值得原样再试：只有网络/平台临时故障/限流（内容或素材问题绝不重试）。"""
    return tiktok_kind(status, body) in ("network", "rate_limited", "platform_error")


async def tiktok_diagnose(step: str, status: int = 0, body: dict[str, Any] | None = None,
                          *, reason: str = "") -> dict[str, Any]:
    """TikTok 连接/自检失败 → 与 diagnose() 同形（类别按 TikTok 码表确定性判·不送判断模型）。"""
    kind = reason if reason in KINDS else tiktok_kind(status, body)
    return await diagnose("tiktok_publish", step, status, tiktok_body(body), reason=kind)


# ── YouTube（YouTube Data API v3 + Google OAuth）────────────────────────────────
# 依据（查）：
# - uploadLimitExceeded「The user has exceeded the number of videos they may upload」→ 账号当天上传数用完；
#   forbiddenPrivacySetting/forbiddenLicenseSetting；mediaBodyRequired/invalidFilename → 素材问题）
# - rateLimitExceeded/userRateLimitExceeded → 限流；authError/401 → 授权失效；insufficientPermissions/forbidden → 权限；
#   youtubeSignupRequired → 账号没有频道；backendError/5xx → 平台故障）
# - Google OAuth 换令牌/刷新的错误 {"error": "invalid_grant", …} https://developers.google.com/identity/protocols/oauth2/web-server
_YT_REASON: dict[str, str] = {
    "quotaExceeded": "yt_quota", "dailyLimitExceeded": "yt_quota",
    "uploadLimitExceeded": "quota_exceeded",
    "rateLimitExceeded": "rate_limited", "userRateLimitExceeded": "rate_limited",
    "uploadRateLimitExceeded": "rate_limited",
    "authError": "token_invalid", "invalid_grant": "token_invalid", "unauthorized_client": "token_invalid",
    "insufficientPermissions": "permission_missing", "forbidden": "permission_missing",
    "accessNotConfigured": "app_not_approved", "access_denied": "cancelled",
    "youtubeSignupRequired": "yt_no_channel", "channelNotFound": "yt_no_channel",
    "invalidTitle": "yt_metadata", "invalidDescription": "yt_metadata", "invalidTags": "yt_metadata",
    "invalidCategoryId": "yt_metadata", "invalidPublishAt": "yt_metadata", "invalidVideoMetadata": "yt_metadata",
    "defaultLanguageNotSet": "yt_metadata", "forbiddenPrivacySetting": "yt_metadata",
    "forbiddenLicenseSetting": "yt_metadata", "invalidRecordingDetails": "yt_metadata",
    "mediaBodyRequired": "media_invalid", "invalidFilename": "media_invalid",
    "backendError": "platform_error", "internalError": "platform_error",
}
YT_UPLOAD_STATUS: dict[str, str] = {
    "claim": "yt_copyright", "copyright": "yt_copyright", "trademark": "yt_copyright",
    "duplicate": "duplicate", "inappropriate": "content_rejected", "termsOfUse": "content_rejected",
    "legal": "content_rejected", "length": "media_invalid",
    "uploaderAccountClosed": "account_restricted", "uploaderAccountSuspended": "account_restricted",
    "codec": "media_invalid", "conversion": "media_invalid", "emptyFile": "media_invalid",
    "invalidFile": "media_invalid", "tooSmall": "media_invalid", "uploadAborted": "network",
}


def _yt_reason(b: dict[str, Any]) -> tuple[str, int | None, str]:
    """Google 错误体 → (原因码, code, 说明)。两种形状：API {"error":{"code","message","errors":[{"reason"}]}} /
    OAuth {"error":"invalid_grant","error_description":…}。"""
    err = b.get("error")
    if isinstance(err, str):
        return err, None, str(b.get("error_description") or "")
    if not isinstance(err, dict):
        return "", None, ""
    reason = ""
    errs = err.get("errors")
    if isinstance(errs, list) and errs and isinstance(errs[0], dict):
        reason = str(errs[0].get("reason") or "")
    code = err.get("code")
    return reason or str(err.get("status") or ""), (code if isinstance(code, int) and not isinstance(code, bool) else None), \
        str(err.get("message") or "")


def youtube_body(body: dict[str, Any] | None) -> dict[str, Any]:
    """Google 响应 → Graph 同形（{error:{code, message}}·code 放原因码），好让错误码显示照常工作。"""
    b = body if isinstance(body, dict) else {}
    up = str(b.get("yt_upload") or "")
    if up:
        return {"error": {"code": scrub(up, 40), "message": scrub(up)}}
    reason, code, msg = _yt_reason(b)
    if not reason and code is None:
        return {}
    return {"error": {"code": scrub(reason, 40) if reason else code, "message": scrub(msg)}}


def youtube_kind(status: int, body: dict[str, Any] | None) -> str:
    """YouTube / Google OAuth 一次调用（或上传后的 rejectionReason/failureReason）→ 类别（纯函数·不问判断模型）。"""
    b = body if isinstance(body, dict) else {}
    if b.get("reason") in KINDS:
        return str(b["reason"])
    up = str(b.get("yt_upload") or "")
    if up:
        return YT_UPLOAD_STATUS.get(up, "other")
    reason, code, _msg = _yt_reason(b)
    http = int(status or 0)
    if http == 0 and not reason and code is None:
        return "network"
    if reason in _YT_REASON:
        return _YT_REASON[reason]
    if http == 401 or code == 401:
        return "token_invalid"
    if http == 429 or code == 429:
        return "rate_limited"
    if http == 403 or code == 403:
        return "permission_missing"
    if http >= 500 or (code or 0) >= 500:
        return "platform_error"
    return "other"


def youtube_retryable(status: int, body: dict[str, Any] | None) -> bool:
    """YouTube 这次调用值不值得原样再试：只有网络/平台临时故障/限流（内容、配额、授权问题绝不重试）。"""
    return youtube_kind(status, body) in ("network", "rate_limited", "platform_error")


async def youtube_diagnose(step: str, status: int = 0, body: dict[str, Any] | None = None,
                           *, reason: str = "") -> dict[str, Any]:
    """YouTube 连接/自检失败 → 与 diagnose() 同形（类别按 Google 错误原因码确定性判·不送判断模型）。"""
    kind = reason if reason in KINDS else youtube_kind(status, body)
    return await diagnose("youtube_publish", step, status, youtube_body(body), reason=kind)


# ── 国内平台：B站 / 快手 / 微信公众号 / 企业微信（客户朋友圈）——错误形状各不相同，一律确定性映射 ─────────────
# 依据（查·官方文档原文）：
# - B站「接口签名和状态码」https://open.bilibili.com/doc/4/8673959e-f7bb-56e6-6e68-d225f971b81b
#   （{code, message}：4000~4012=请求/签名错误；122000/122001/122008=应用凭证不对；122007=refreshToken 不合法；
#     127001=access_token 验证错误；127003/127008=mid 不匹配；127005/127006/127007/127304/127305/127010=应用认证或接口权限；
#     127011=该接口用户未授权；127009/127306=频率；123xxx=视频稿件（123015 同标题短时间重复、123024/123052 内容不合规、
#     123026 投稿太快、123029/123036 稿件数上限、123037/123050/123051 账号等级或要图片验证、123009/123016/123020/123047 分区与
#     转载设置……））
# - 快手「创建视频」状态码 https://open.kuaishou.com/platform/openApi?group=GROUP_OPEN_PLATFORM&menu=20
#   （{result, error_msg}：result=1 成功；100120001~100120003 视频不存在/未上传/发布失败；100100400 参数；
#     100100402 用户被封禁或当日请求超限；常见问题：ACCESS_DENIED / INVALID_SCOPE / SERVER_ERROR / USER_REQUEST_LIMIT /
#     VIDEO_NOT_UPLOADED；refreshToken.discarded=刷新令牌已用过）
# - 微信公众号 各接口页错误码与全局返回码（{errcode, errmsg}：40001/40014/42001=access_token 失效；40164=调用 IP 不在白名单；
#     40013/40125/41004/40002=AppID/AppSecret 不对；48001=接口未授权（未认证）；45028=群发次数用完；45009/45011=调用频率；
#     40007/45001/40004/40005=素材无效或过大；53503/53504/53505=草稿未通过发布检查；45062=已接广告不支持接口群发；-1=系统繁忙）
# - 企业微信 全局错误码 https://developer.work.weixin.qq.com/document/path/90313
#   （40014/42001/40082=access_token 失效；60020=调用 IP 不在企业可信 IP；48002/301002=无接口权限；45009=频率；
#     40004/40006/40007=素材类型/大小/编号不对；add_moment_task 的 'invalid text size' / 'invalid attachments size|msgtype'）
_BL_TOKEN = frozenset({127001, 127003, 127008, 122007})
_BL_APP = frozenset({122000, 122001, 122008, 127004, 127005, 127006, 127007, 127010, 127304, 127305})
_BL_RATE = frozenset({127009, 127306, 123026})
_BL_QUOTA = frozenset({123029, 123036})
_BL_REJECT = frozenset({123012, 123013, 123014, 123022, 123024, 123052})
_BL_LONG = frozenset({123018, 123030, 123033})
_BL_OPTS = frozenset({123009, 123016, 123020, 123021, 123027, 123047})
_BL_ACCOUNT = frozenset({123037, 123050, 123051})
_BL_RETRY = frozenset({4010, 4011, 123002, 123023, 123028, 123039, 122009, 122010})


def _int_code(v: Any) -> int | None:
    """错误码（整数或数字字符串·可带负号）→ int；认不出 → None。"""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int):
        return v
    s = str(v).strip()
    return int(s) if re.fullmatch(r"-?\d{1,12}", s) else None


def bilibili_kind(status: int, body: dict[str, Any] | None) -> str:
    """B站一次调用 → 类别（纯函数）。"""
    b = body if isinstance(body, dict) else {}
    if b.get("reason") in KINDS:
        return str(b["reason"])
    code = _int_code(b.get("code"))
    http = int(status or 0)
    if http == 0 and code is None:
        return "network"
    if code in _BL_TOKEN or http == 401:
        return "token_invalid"
    if code in (127011, 123001):
        return "permission_missing"
    if code in _BL_APP:
        return "app_not_approved"
    if code in _BL_RATE or http == 429:
        return "rate_limited"
    if code in _BL_QUOTA:
        return "quota_exceeded"
    if code == 123015:
        return "duplicate"
    if code in _BL_REJECT:
        return "content_rejected"
    if code in _BL_LONG:
        return "text_too_long"
    if code == 123017:
        return "text_missing"
    if code in _BL_OPTS:
        return "bl_options"
    if code in _BL_ACCOUNT:
        return "account_restricted"
    if code in (123006, 123038, 123040):
        return "media_invalid"
    if code in _BL_RETRY or http >= 500:
        return "platform_error"
    return "other"


def kuaishou_kind(status: int, body: dict[str, Any] | None) -> str:
    """快手一次调用 → 类别（纯函数）。"""
    b = body if isinstance(body, dict) else {}
    if b.get("reason") in KINDS:
        return str(b["reason"])
    code = _int_code(b.get("result"))
    msg = f"{b.get('error') or ''} {b.get('error_msg') or ''}".lower()
    http = int(status or 0)
    if http == 0 and code is None:
        return "network"
    if http == 401 or "refreshtoken.discarded" in msg or "invalid_token" in msg or \
            ("token" in msg and ("expire" in msg or "invalid" in msg)):
        return "token_invalid"
    if http == 403 or "access_denied" in msg or "invalid_scope" in msg:
        return "permission_missing"
    if code == 100100402 or "user_request_limit" in msg:
        return "ks_limited"
    if code in (100120001, 100120002, 100120003) or "video_not_uploaded" in msg:
        return "media_invalid"
    if http == 429 or ("rate" in msg and "limit" in msg):
        return "rate_limited"
    if http >= 500 or "server_error" in msg:
        return "platform_error"
    return "other"


_WX_TOKEN = frozenset({40001, 40014, 42001})
_WX_CRED = frozenset({40002, 40013, 40125, 41002, 41004})
_WX_MEDIA = frozenset({40004, 40005, 40006, 40007, 40113, 45001})


def wechat_kind(status: int, body: dict[str, Any] | None) -> str:
    """微信公众号一次调用 → 类别（纯函数）。"""
    b = body if isinstance(body, dict) else {}
    if b.get("reason") in KINDS:
        return str(b["reason"])
    code = _int_code(b.get("errcode"))
    http = int(status or 0)
    if http == 0 and code is None:
        return "network"
    if code in _WX_TOKEN:
        return "token_invalid"
    if code == 40164:
        return "wx_ip_whitelist"
    if code in _WX_CRED:
        return "wx_bad_credentials"
    if code in (48001, 45062):
        return "wx_unverified"
    if code in (45028, 45009):
        return "quota_exceeded"
    if code in (45011, 45066):
        return "rate_limited"
    if code in _WX_MEDIA:
        return "media_invalid"
    if code in (53503, 53504, 53505):
        return "content_rejected"
    if code == -1 or http >= 500:
        return "platform_error"
    return "other"


def wecom_kind(status: int, body: dict[str, Any] | None) -> str:
    """企业微信一次调用 → 类别（纯函数）。"""
    b = body if isinstance(body, dict) else {}
    if b.get("reason") in KINDS:
        return str(b["reason"])
    code = _int_code(b.get("errcode"))
    msg = str(b.get("errmsg") or "").lower()
    http = int(status or 0)
    if http == 0 and code is None:
        return "network"
    if code in (40014, 42001, 40082):
        return "token_invalid"
    if code == 60020:
        return "wecom_ip"
    if code in (48001, 48002, 60011, 301002):
        return "wecom_no_contact"
    if code in (45009, 45033):
        return "rate_limited"
    if "invalid text size" in msg:
        return "text_too_long"
    if "invalid attachments msgtype" in msg:
        return "mixed_media"
    if "invalid attachments size" in msg:
        return "too_many_media"
    if code in (40004, 40006, 40007):
        return "media_invalid"
    if code == -1 or http >= 500:
        return "platform_error"
    return "other"


CN_KIND = {"bilibili": bilibili_kind, "kuaishou": kuaishou_kind, "wechat_mp": wechat_kind, "wecom_moments": wecom_kind}


def cn_body(body: dict[str, Any] | None) -> dict[str, Any]:
    """国内平台响应 → Graph 同形（{error:{code, message}}），好让错误码显示照常工作（说明一律脱敏）。成功形状 → {}。"""
    b = body if isinstance(body, dict) else {}
    if isinstance(b.get("error"), dict):
        return b
    for ck, mk, ok in (("errcode", "errmsg", 0), ("code", "message", 0), ("result", "error_msg", 1)):
        code = _int_code(b.get(ck))
        if code is not None and code != ok:
            return {"error": {"code": code, "message": scrub(b.get(mk) or b.get("error") or "")}}
    return {}


async def cn_diagnose(platform: str, step: str, status: int = 0, body: dict[str, Any] | None = None,
                      *, reason: str = "") -> dict[str, Any]:
    """国内平台连接/自检失败 → 与 diagnose() 同形（类别按各平台码表确定性判·不送判断模型）。"""
    kind = reason if reason in KINDS else CN_KIND[platform](status, body)
    return await diagnose(f"{platform}_publish", step, status, cn_body(body), reason=kind)
