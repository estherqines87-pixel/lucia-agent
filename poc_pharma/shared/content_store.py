"""内容中心草稿库。

一条草稿 = 一条准备对外发布的内容（图文帖 post / 短视频 video），落 Postgres 表 content_drafts（迁移 0017 + schema.sql
+ 本模块 ensure_table 三保险）。本模块只管「存什么、谁能看、状态怎么走」，安全闸在 publish_guard、审批在
publish_approval、成片/工程包在 content_jobs。（TikTok）加一列 platform_opts（各平台专属发布选项·迁移 0018·同样三保险），
进内容指纹。（YouTube）：platform_opts.youtube 由 norm_youtube_opts 规整（设置项定义在 shared.platform_rules 的
settings）。

企业隔离（铁律）：
- 表里 eid 必填（单租户客户机也写自己那家），**每一条读写 SQL 都带 `eid = $N`**——新表没有历史 NULL 行，
  不需要 tenant.tenant_and 那种「单租户放宽」；拿不到 eid 的调用方必须自己拒绝，本模块不猜。
- 员工只能看/改自己的草稿；老板/经理看全企业（can_see / can_edit）。归属键 = 账号或飞书 open_id。

状态机（_TRANSITIONS 强制·所有写状态的 SQL 都带「期望旧状态」条件，并发下两个人同时改只有一个成功）：
  draft → checking → blocked | ready → pending（已提交审批）→ approved | rejected
  → published | partially_published | failed
  改了内容（正文/话题/渠道/素材/成片）= 回到 draft、清掉安全闸报告——审批时锁定的 content_hash 随之对不上，
  老板再批也不会执行（publish_approval 二次核对）。

媒体文件：持久卷（与知识库大文件暂存同一个真磁盘卷 /var/spool/qk）下的 content/{eid}/{draft_id}/。
**绝不用 output_files 的生成目录**（那里 72 小时自动清，客户素材会凭空消失）。文件名一律服务端生成，
读取只认草稿里登记过的文件名（防路径穿越）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import unicodedata
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

# ── 枚举 ────────────────────────────────────────────────────────────────
KINDS: tuple[str, ...] = ("post", "video")
CHANNELS: tuple[str, ...] = ("douyin", "xiaohongshu", "facebook", "instagram", "threads", "tiktok", "youtube",
                             "wechat_mp", "moments", "bilibili", "kuaishou", "wechat_channels", "wecom_moments")
# 抖音/小红书/个人朋友圈没有给普通企业的自动发布接口 → 只出素材包、人在 App 里发布后手动标记。
# Facebook/Instagram/Threads 接官方接口（channels/publish_meta·登记进 publish_approval.ADAPTERS）；TikTok （
# channels/publish_tiktok·TikTok API for Business 的 Accounts API）；YouTube （channels/publish_youtube·YouTube Data
# API v3 可续传上传）。国内平台：
# - B站（channels/publish_bilibili·开放平台视频稿件投递）、快手（channels/publish_kuaishou·开放平台创建视频）：官方接口自动发；
# - 微信公众号（channels/publish_wechat_mp）：从手动升级——客户配了自己公众号的开发者凭证 = 自动发，没配 = 素材包；
# - 企业微信客户朋友圈 wecom_moments（channels/publish_wecom_moments）：半自动，接口只建发表任务、成员在企业微信里确认后才发表；
# - 视频号 wechat_channels：没有给企业的发布接口 → 永远手动（素材包 + 视频号助手网页 / 手机微信里发）；
# - moments 仍指个人微信朋友圈（没有任何发布接口·永远手动）。
MANUAL_CHANNELS: frozenset[str] = frozenset({"douyin", "xiaohongshu", "moments", "wechat_channels"})
LANGS: tuple[str, ...] = ("zh", "en", "ms")
STATUSES: tuple[str, ...] = ("draft", "checking", "blocked", "ready", "pending", "approved", "rejected",
                             "published", "partially_published", "failed")

# 界面显示名（中文原文·英/马译文在前端 i18n 词典里·test_content_center_1018 锁）
STATUS_LABELS: dict[str, str] = {
    "draft": "草稿", "checking": "检查中", "blocked": "未通过检查", "ready": "可提交",
    "pending": "待老板确认", "approved": "已批准待发布", "rejected": "已驳回",
    "published": "已发布", "partially_published": "部分已发布", "failed": "发布失败",
}
CHANNEL_LABELS: dict[str, str] = {
    "douyin": "抖音", "xiaohongshu": "小红书", "facebook": "Facebook", "instagram": "Instagram",
    "threads": "Threads", "tiktok": "TikTok", "youtube": "YouTube", "wechat_mp": "微信公众号", "moments": "朋友圈",
    "bilibili": "B站", "kuaishou": "快手", "wechat_channels": "视频号", "wecom_moments": "企业微信客户朋友圈",
}
KIND_LABELS: dict[str, str] = {"post": "图文", "video": "短视频"}

_TRANSITIONS: dict[str, frozenset[str]] = {
    "draft": frozenset({"draft", "checking"}),
    "checking": frozenset({"checking", "ready", "blocked", "draft"}),
    "blocked": frozenset({"checking", "draft"}),
    "ready": frozenset({"checking", "pending", "draft"}),
    "pending": frozenset({"approved", "rejected", "draft"}),
    "approved": frozenset({"published", "partially_published", "failed", "draft"}),
    "rejected": frozenset({"checking", "draft"}),
    "partially_published": frozenset({"partially_published", "published", "failed"}),
    "failed": frozenset({"checking", "draft", "published", "partially_published"}),   # 后两个=失败平台在 App 里补发后标记
    "published": frozenset(),
}
# 能改内容的状态（改完一律回 draft）；已发布/部分已发布的不许改（已经发出去的东西改库里也收不回）
EDITABLE: frozenset[str] = frozenset({"draft", "checking", "blocked", "ready", "pending", "approved",
                                      "rejected", "failed"})
DELETABLE: frozenset[str] = frozenset({"draft", "blocked", "rejected"})
CHECKABLE: frozenset[str] = frozenset({"draft", "checking", "blocked", "ready", "rejected", "failed"})

# 内容上限（防一条草稿撑爆库/界面）
MAX_TITLE = 200
MAX_BODY = 20000
MAX_TAGS = 30
MAX_TAG_LEN = 50
MAX_MEDIA = int(os.getenv("CONTENT_MAX_MEDIA", "30"))


class ContentError(Exception):
    """内容中心业务错误（message=给人看的中文·界面经 i18n 词典翻译）。"""
    status = 400


class DraftNotFoundError(ContentError):
    status = 404


class InvalidTransitionError(ContentError):
    status = 409


class StorageUnavailableError(ContentError):
    status = 503


def can_transition(old: str, new: str) -> bool:
    return new in _TRANSITIONS.get(old, frozenset())


# ── 归属与权限 ──────────────────────────────────────────────────────────
def owner_keys(user: dict[str, Any]) -> list[str]:
    """一个人的归属键：账号 + 飞书 open_id（网页建的草稿记账号，飞书里让 Aria 建的记 open_id）。"""
    out: list[str] = []
    for k in (user.get("account"), user.get("open_id")):
        s = str(k or "").strip()
        if s and s not in out:
            out.append(s)
    return out


def is_manager(user: dict[str, Any]) -> bool:
    return str(user.get("role") or "") in ("boss", "manager")


def can_see(user: dict[str, Any], draft: dict[str, Any]) -> bool:
    if is_manager(user):
        return True
    return str(draft.get("created_by") or "") in owner_keys(user)


can_edit = can_see   # 看得到的就能改（老板/经理全企业·员工只自己的）


# ── 规整与校验 ──────────────────────────────────────────────────────────
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _clean_text(v: Any, limit: int) -> str:
    s = _CTRL.sub("", str(v or "")).replace("\r\n", "\n").strip()
    return s[:limit]


def norm_hashtags(tags: Any) -> list[str]:
    """话题：去 #、去空白、去重、限长限量。"""
    if tags is None:
        return []
    if isinstance(tags, str):
        tags = re.split(r"[\s,，、#]+", tags)
    out: list[str] = []
    for t in tags if isinstance(tags, (list, tuple)) else []:
        s = _CTRL.sub("", str(t or "")).strip().lstrip("#＃").strip()
        s = re.sub(r"\s+", "", s)[:MAX_TAG_LEN]
        if s and s not in out:
            out.append(s)
        if len(out) >= MAX_TAGS:
            break
    return out


def norm_channels(chs: Any) -> list[str]:
    if chs is None:
        return []
    if isinstance(chs, str):
        chs = [chs]
    out: list[str] = []
    for c in chs if isinstance(chs, (list, tuple)) else []:
        k = str(c or "").strip().lower()
        if k not in CHANNELS:
            raise ContentError("不认识的发布平台")
        if k not in out:
            out.append(k)
    return out


def norm_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """只认可改的内容字段；值规整+校验。不认识的键丢掉（绝不让调用方写 status/eid/approval_id）。"""
    out: dict[str, Any] = {}
    if "kind" in fields and fields["kind"] is not None:
        k = str(fields["kind"]).strip().lower()
        if k not in KINDS:
            raise ContentError("内容类型只能是图文或短视频")
        out["kind"] = k
    if "title" in fields and fields["title"] is not None:
        out["title"] = _clean_text(fields["title"], MAX_TITLE)
    if "body" in fields and fields["body"] is not None:
        if len(str(fields["body"])) > MAX_BODY:
            raise ContentError("正文太长了，请控制在两万字以内")
        out["body"] = _clean_text(fields["body"], MAX_BODY)
    if "hashtags" in fields and fields["hashtags"] is not None:
        out["hashtags"] = norm_hashtags(fields["hashtags"])
    if "lang" in fields and fields["lang"] is not None:
        lg = str(fields["lang"]).strip().lower()
        if lg not in LANGS:
            raise ContentError("语言只能是中文、英文或马来语")
        out["lang"] = lg
    if "channels" in fields and fields["channels"] is not None:
        out["channels"] = norm_channels(fields["channels"])
    if "platform_opts" in fields and fields["platform_opts"] is not None:
        out["platform_opts"] = norm_platform_opts(fields["platform_opts"])
    return out


# ── 各平台专属发布选项（platform_opts·TikTok）────────────────────────
# TikTok 每帖要由人确认的选项（依据 TikTok 发布界面规范 https://developers.tiktok.com/doc/content-sharing-guidelines
# 与 /business/photo/publish/、/business/video/publish/ 参数表）：
# - privacy_level：可见范围，**必须由人手动选、没有默认值**（None = 还没选）；取值以账号 privacy_level_options 为准
# - allow_comment / allow_duet / allow_stitch：互动开关，默认都不勾（规范：不许默认勾选）
# - commercial + your_brand / branded_content：商业内容披露，默认关；打开后至少勾一项
# - ai_generated：AI 生成标注，**默认开**（我方产品规则：内容中心出的稿与成片都经 AI 生成或改写）
# - to_draft：发到 TikTok 草稿箱（创作者在 TikTok App 里自己选可见范围后发布·需要 video.upload 权限）
TIKTOK_PRIVACY: tuple[str, ...] = ("PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY")
TIKTOK_FLAGS: dict[str, bool] = {"allow_comment": False, "allow_duet": False, "allow_stitch": False,
                                 "commercial": False, "your_brand": False, "branded_content": False,
                                 "ai_generated": True, "to_draft": False}


def norm_tiktok_opts(raw: Any) -> dict[str, Any]:
    """TikTok 选项规整：只认上面这些键；可见范围不给 = None（绝不替人选默认值）；商业披露关着时两项一律视为没勾。"""
    if not isinstance(raw, dict):
        raise ContentError("TikTok 发布选项格式不对")
    pl = raw.get("privacy_level")
    level = None if pl in (None, "") else str(pl).strip().upper()
    if level is not None and level not in TIKTOK_PRIVACY:
        raise ContentError("不认识的 TikTok 可见范围")
    out: dict[str, Any] = {"privacy_level": level}
    for k, default in TIKTOK_FLAGS.items():
        v = raw.get(k)
        out[k] = default if v is None else bool(v)
    if not out["commercial"]:
        out["your_brand"] = out["branded_content"] = False
    return out


# YouTube 每帖设置（设置项、取值、默认值只在 shared.platform_rules 的 RULES["youtube"]["settings"] 定义一次）：
# - privacy：公开 / 不公开 / 私享——**没有默认值**（None = 还没选·必须由人选）
# - publish_at：定时公开（UTC·只在 privacy=public 时有意义；其它隐私设置下一律丢掉）
# - made_for_kids / synthetic：是否面向儿童 / 是否含逼真的 AI 合成内容——**没有默认值**（None = 还没选）
# - category / language：类别编号 / 语言代码（取值来自 YouTube 现查·这里只核形状）；不选 = None（不发这个字段）
# - thumbnail：auto（YouTube 自动选）/ cover（用封面图）；notify：通知订阅者（官方默认 True）
_YT_CATEGORY = re.compile(r"^\d{1,4}$")
_YT_LANG = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,2}$")
_YESNO = {"yes": True, "no": False, "true": True, "false": False}


def _yesno(v: Any, what: str) -> bool | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return v
    got = _YESNO.get(str(v).strip().lower())
    if got is None:
        raise ContentError(f"YouTube「{what}」只能选是或否")
    return got


def norm_publish_at(v: Any) -> str | None:
    """定时公开时间 → UTC「YYYY-MM-DDTHH:MM:SSZ」。不带时区的一律拒（不猜时区）。是否在将来由提交/确认/发布时核对。"""
    if v in (None, ""):
        return None
    from datetime import UTC
    s = str(v).strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise ContentError("YouTube 定时公开的时间格式不对") from None
    if dt.tzinfo is None:
        raise ContentError("YouTube 定时公开的时间格式不对")
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def norm_youtube_opts(raw: Any) -> dict[str, Any]:
    """YouTube 每帖设置规整（整份存·键序固定好比较）。隐私/儿童/AI 披露不给 = None（**绝不替人选默认值**）。"""
    if not isinstance(raw, dict):
        raise ContentError("YouTube 发布选项格式不对")
    from poc_pharma.shared import platform_rules as pr
    pv = raw.get("privacy")
    privacy = None if pv in (None, "") else str(pv).strip().lower()
    if privacy is not None and privacy not in pr.setting_values("youtube", "privacy"):
        raise ContentError("不认识的 YouTube 隐私设置")
    cat = raw.get("category")
    category = None if cat in (None, "") else str(cat).strip()
    if category is not None and not _YT_CATEGORY.match(category):
        raise ContentError("不认识的 YouTube 类别")
    lg = raw.get("language")
    language = None if lg in (None, "") else str(lg).strip()
    if language is not None and not _YT_LANG.match(language):
        raise ContentError("不认识的 YouTube 语言")
    th = raw.get("thumbnail")
    thumb = pr.setting_spec("youtube", "thumbnail")["default"] if th in (None, "") else str(th).strip().lower()
    if thumb not in pr.setting_values("youtube", "thumbnail"):
        raise ContentError("不认识的 YouTube 缩略图设置")
    nt = raw.get("notify")
    return {
        "privacy": privacy,
        "publish_at": norm_publish_at(raw.get("publish_at")) if privacy == "public" else None,
        "made_for_kids": _yesno(raw.get("made_for_kids"), "是否面向儿童"),
        "synthetic": _yesno(raw.get("synthetic"), "AI 合成内容披露"),
        "category": category,
        "language": language,
        "thumbnail": thumb,
        "notify": bool(pr.setting_spec("youtube", "notify")["default"]) if nt is None else bool(nt),
    }
# B站每帖投稿设置（依据开放平台「视频稿件提交」add-by-utoken 字段表）：
# - tid：分区 id（必传·从「分区查询」现查的二级分区里选）——**没有默认值**（None = 还没选，照 TikTok 可见范围的做法）
# - copyright：1=自制（原创）/ 2=转载（必传）——**没有默认值**；转载时 source（转载来源）必填
# - no_reprint：是否禁止转载（官方默认 0=允许）→ 默认关
# 定时发布 / 可见范围 / AI 声明 / 商业声明：接口字段表里没有，不做（规则表 tips 写明）
BILIBILI_COPYRIGHT: tuple[int, ...] = (1, 2)
BILIBILI_SOURCE_MAX = 200


def norm_bilibili_opts(raw: Any) -> dict[str, Any]:
    """B站选项规整：只认 tid / copyright / source / no_reprint；分区与版权类型不给 = None（绝不替人选）；
    选「自制」时转载来源一律清空。"""
    if not isinstance(raw, dict):
        raise ContentError("B站投稿设置格式不对")
    tid_raw, cr_raw = raw.get("tid"), raw.get("copyright")
    tid: int | None = None
    if tid_raw not in (None, "", 0, "0"):
        try:
            tid = int(str(tid_raw).strip())
        except (TypeError, ValueError):
            raise ContentError("不认识的 B站分区") from None
        if tid <= 0 or tid > 100000:
            raise ContentError("不认识的 B站分区")
    cr: int | None = None
    if cr_raw not in (None, ""):
        try:
            cr = int(str(cr_raw).strip())
        except (TypeError, ValueError):
            raise ContentError("不认识的 B站版权类型") from None
        if cr not in BILIBILI_COPYRIGHT:
            raise ContentError("不认识的 B站版权类型")
    source = _clean_text(raw.get("source"), BILIBILI_SOURCE_MAX).replace("\n", " ") if cr == 2 else ""
    return {"tid": tid, "copyright": cr, "source": source, "no_reprint": bool(raw.get("no_reprint"))}


def norm_platform_opts(raw: Any) -> dict[str, Any]:
    """各平台每帖设置规整。TikTok 用上面的专用规整（整份存）；其余平台的设置项登记在 shared.platform_rules 规则表
    （单选/开关·**只存跟默认值不同的项**，全是默认 = 该平台不写——没改过设置的草稿内容指纹与以前逐字节相同）。
    不认识的平台键丢掉。新增平台的设置 = 规则表里加 options，这里不用改。"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ContentError("发布选项格式不对")
    from poc_pharma.shared import platform_rules
    out: dict[str, Any] = {}
    for key, val in raw.items():
        if val is None:
            continue
        if key == "tiktok":
            out["tiktok"] = norm_tiktok_opts(val)
        elif key == "youtube":
            out["youtube"] = norm_youtube_opts(val)
        elif key == "bilibili":
            out["bilibili"] = norm_bilibili_opts(val)
        elif platform_rules.option_specs(str(key)):
            try:
                got = platform_rules.norm_options(str(key), val)
            except ValueError:
                raise ContentError("不认识的发布设置") from None
            if got:
                out[str(key)] = got
    return out


def safe_label(name: Any) -> str:
    """客户端文件名只当展示标签（去路径/控制字符/限长）——绝不拿来当存储文件名。"""
    s = unicodedata.normalize("NFKC", str(name or ""))
    s = s.replace("\\", "/").rsplit("/", 1)[-1]
    s = _CTRL.sub("", s).strip()
    return s[:60]


# ── 内容指纹（审批时锁定·改了=审批作废）──────────────────────────────────
def content_hash(draft: dict[str, Any]) -> str:
    """对外会露出的一切：类型/标题/正文/话题/语言/平台/素材指纹/成片规格与成片文件指纹，以及各平台专属发布选项（TikTok 可见范
    围/互动/商业披露/AI 标注——改了就要老板重新确认）。没有专属选项的草稿指纹与第一、二期逐字节相同（不放这个键）。"""
    v = draft.get("video") or {}
    v_canon: dict[str, Any] = {"spec": v.get("spec") or {}, "mp4": v.get("mp4_sha256") or "",
                               "cover": v.get("cover_sha256") or ""}
    canon = {
        "kind": draft.get("kind") or "post",
        "title": draft.get("title") or "",
        "body": draft.get("body") or "",
        "hashtags": list(draft.get("hashtags") or []),
        "lang": draft.get("lang") or "zh",
        "channels": sorted(draft.get("channels") or []),
        "media": [str(m.get("sha256") or m.get("id") or "") for m in (draft.get("media") or [])
                  if isinstance(m, dict)],
        "video": v_canon,
    }
    opts = draft.get("platform_opts")
    if isinstance(opts, dict) and opts:
        canon["opts"] = opts
    var = v.get("variants")
    if isinstance(var, dict) and var:   # 按平台各出一版：每个平台发的那个文件也锁进指纹（没分版本的草稿指纹不变）
        canon["video"] = {**v_canon, "variants": {str(k): str(x.get("mp4_sha256") or "") for k, x in var.items()
                                                  if isinstance(x, dict)}}
    raw = json.dumps(canon, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def spec_hash(spec: dict[str, Any] | None) -> str:
    """成片规格指纹：成片完成时记进 video.rendered_spec；之后规格变了（删素材/改字幕）而没重新成片 → 安全闸拦。"""
    raw = json.dumps(spec or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ── 媒体持久目录 ────────────────────────────────────────────────────────
_DEFAULT_ROOT = "/var/spool/qk/content"   # 与 kb_media 暂存同一个真磁盘持久卷（main 容器挂 media_spool）


def content_root() -> Path:
    """媒体根目录：env CONTENT_MEDIA_DIR > 持久卷 /var/spool/qk/content。写不进 → StorageUnavailableError（不静默落内存盘）。"""
    root = Path((os.getenv("CONTENT_MEDIA_DIR") or "").strip() or _DEFAULT_ROOT)
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = root / ".wprobe"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError:
        raise StorageUnavailableError("素材存储暂时不可用，请联系管理员检查服务器存储") from None
    return root


def media_dir(eid: int, draft_id: int, *, create: bool = True) -> Path:
    d = content_root() / str(int(eid)) / str(int(draft_id))
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def rel_path(eid: int, draft_id: int, name: str) -> str:
    return f"{int(eid)}/{int(draft_id)}/{name}"


_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")


def referenced_files(draft: dict[str, Any]) -> set[str]:
    """草稿里登记过的文件名（文件读取端点只放行这些）。"""
    names: set[str] = set()
    for m in draft.get("media") or []:
        if isinstance(m, dict) and m.get("name"):
            names.add(str(m["name"]))
        o = m.get("original") if isinstance(m, dict) else None   # 照片 RAW 等的原文件（另冲了 JPEG 给成片用）
        if isinstance(o, dict) and o.get("name"):
            names.add(str(o["name"]))
    v = draft.get("video") or {}
    for k in ("mp4", "srt", "cover", "timeline", "package"):
        if v.get(k):
            names.add(str(v[k]).rsplit("/", 1)[-1])
    for a in v.get("aux") or []:   # 时间线引用的成片附带文件（片尾卡图、配乐）——工程包要用
        if a:
            names.add(str(a).rsplit("/", 1)[-1])
    var = v.get("variants")
    if isinstance(var, dict):       # 按平台各出的成片
        for x in var.values():
            if isinstance(x, dict) and x.get("mp4"):
                names.add(str(x["mp4"]).rsplit("/", 1)[-1])
    pv = v.get("preview")
    if isinstance(pv, dict):        # 对话剪辑的低清草稿预览（只给内部看·不进内容指纹·不进素材包）
        for k in ("mp4", "cover"):
            if pv.get(k):
                names.add(str(pv[k]).rsplit("/", 1)[-1])
    lut = (v.get("spec") or {}).get("lut") if isinstance(v.get("spec"), dict) else None
    if isinstance(lut, dict) and lut.get("name"):   # 用户上传的 .cube（成片要读）
        names.add(str(lut["name"]))
    r = draft.get("results") or {}
    if isinstance(r, dict) and r.get("share_pack"):
        names.add(str(r["share_pack"]).rsplit("/", 1)[-1])
    if isinstance(r, dict):   # 自动发布前按平台要求转码的图片（如 Instagram 只收 JPEG）
        for n in r.get("pub_files") or []:
            if n:
                names.add(str(n).rsplit("/", 1)[-1])
    return names


def safe_file(eid: int, draft_id: int, name: str, draft: dict[str, Any] | None = None) -> Path | None:
    """草稿目录里的一个文件。名字不合规/不在登记清单/越出目录/是链接/不存在 → None。"""
    n = str(name or "")
    if not _SAFE_NAME.match(n) or ".." in n:
        return None
    if draft is not None and n not in referenced_files(draft):
        return None
    try:
        base = media_dir(eid, draft_id, create=False).resolve()
        p = base / n
        if p.is_symlink() or not p.is_file():
            return None
        if p.resolve().parent != base:
            return None
        return p
    except (OSError, StorageUnavailableError):
        return None


def remove_media_dir(eid: int, draft_id: int) -> None:
    """删草稿时连目录一起删（只删 content/{eid}/{draft_id} 自己·绝不越界）。"""
    try:
        root = content_root().resolve()
        d = (root / str(int(eid)) / str(int(draft_id))).resolve()
        if d.parent.parent == root and d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
    except (OSError, StorageUnavailableError):
        pass


# ── 建表 ────────────────────────────────────────────────────────────────
_DDL = """
CREATE TABLE IF NOT EXISTS content_drafts (
    id              BIGSERIAL PRIMARY KEY,
    eid             INTEGER NOT NULL,
    created_by      TEXT NOT NULL DEFAULT '',
    created_by_name TEXT NOT NULL DEFAULT '',
    kind            TEXT NOT NULL DEFAULT 'post' CHECK (kind IN ('post', 'video')),
    title           TEXT NOT NULL DEFAULT '',
    body            TEXT NOT NULL DEFAULT '',
    hashtags        TEXT[] NOT NULL DEFAULT '{}',
    lang            TEXT NOT NULL DEFAULT 'zh',
    channels        TEXT[] NOT NULL DEFAULT '{}',
    media           JSONB NOT NULL DEFAULT '[]'::jsonb,
    video           JSONB NOT NULL DEFAULT '{}'::jsonb,
    status          TEXT NOT NULL DEFAULT 'draft',
    guard           JSONB,
    approval_id     BIGINT,
    content_hash    TEXT,
    scheduled_at    TIMESTAMPTZ,
    results         JSONB NOT NULL DEFAULT '{}'::jsonb,
    platform_opts   JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE content_drafts ADD COLUMN IF NOT EXISTS platform_opts JSONB NOT NULL DEFAULT '{}'::jsonb;
CREATE INDEX IF NOT EXISTS idx_content_drafts_eid_status ON content_drafts(eid, status);
CREATE INDEX IF NOT EXISTS idx_content_drafts_eid_updated ON content_drafts(eid, updated_at DESC);
"""
_DDL_DONE = False
_JSON_COLS = ("media", "video", "guard", "results", "platform_opts")
_ARRAY_COLS = ("hashtags", "channels")
# update() 只许写这些列（列名进 SQL 前白名单核对·绝不拼接调用方给的键）
_WRITABLE = frozenset({"kind", "title", "body", "hashtags", "lang", "channels", "media", "video", "status",
                       "guard", "approval_id", "content_hash", "scheduled_at", "results", "platform_opts",
                       "created_by", "created_by_name"})


async def ensure_table(conn: Any) -> None:
    global _DDL_DONE
    if _DDL_DONE:
        return
    await conn.execute(_DDL)
    _DDL_DONE = True


def _decode(row: Any) -> dict[str, Any]:
    d = dict(row)
    for c in _JSON_COLS:
        v = d.get(c)
        if isinstance(v, (str, bytes)):
            try:
                d[c] = json.loads(v)
            except ValueError:
                d[c] = None
    d["media"] = d.get("media") if isinstance(d.get("media"), list) else []
    d["video"] = d.get("video") if isinstance(d.get("video"), dict) else {}
    d["results"] = d.get("results") if isinstance(d.get("results"), dict) else {}
    d["platform_opts"] = d.get("platform_opts") if isinstance(d.get("platform_opts"), dict) else {}
    if not isinstance(d.get("guard"), dict):
        d["guard"] = None
    for c in _ARRAY_COLS:
        d[c] = list(d.get(c) or [])
    return d


def _enc(col: str, v: Any) -> Any:
    if col in _JSON_COLS:
        return None if v is None else json.dumps(v, ensure_ascii=False, default=str)
    if col in _ARRAY_COLS:
        return list(v or [])
    return v


def _cast(col: str) -> str:
    if col in _JSON_COLS:
        return "::jsonb"
    if col in _ARRAY_COLS:
        return "::text[]"
    return ""


class _PgBackend:
    """Postgres 实现。每条 SQL 都带 eid（除了跨企业的成片队列认领——认领后按行里的 eid 继续）。"""

    def _conn(self) -> Any:
        from poc_pharma.db.db_client import get_connection
        return get_connection()

    async def insert(self, row: dict[str, Any]) -> dict[str, Any]:
        cols = [c for c in row if c == "eid" or c in _WRITABLE]
        args = [_enc(c, row[c]) for c in cols]
        vals = ", ".join(f"${i + 1}{_cast(c)}" for i, c in enumerate(cols))
        sql = f"INSERT INTO content_drafts({', '.join(cols)}) VALUES({vals}) RETURNING *"
        async with self._conn() as conn:
            await ensure_table(conn)
            r = await conn.fetchrow(sql, *args)
        return _decode(r)

    async def get(self, eid: int, draft_id: int) -> dict[str, Any] | None:
        async with self._conn() as conn:
            await ensure_table(conn)
            r = await conn.fetchrow("SELECT * FROM content_drafts WHERE id=$1 AND eid=$2",
                                    int(draft_id), int(eid))
        return _decode(r) if r else None

    async def list_rows(self, eid: int, owners: list[str] | None, status: str | None,
                   limit: int, offset: int) -> tuple[list[dict[str, Any]], int]:
        where = "eid=$1 AND ($2::text[] IS NULL OR created_by = ANY($2::text[])) AND ($3::text IS NULL OR status=$3)"
        args: list[Any] = [int(eid), owners, status]
        async with self._conn() as conn:
            await ensure_table(conn)
            rows = await conn.fetch(
                f"SELECT * FROM content_drafts WHERE {where} ORDER BY updated_at DESC, id DESC "
                "LIMIT $4 OFFSET $5", *args, int(limit), int(offset))
            total = await conn.fetchval(f"SELECT count(*) FROM content_drafts WHERE {where}", *args)
        return [_decode(r) for r in rows], int(total or 0)

    async def update(self, eid: int, draft_id: int, fields: dict[str, Any], *,
                     expect_status: Sequence[str] | None = None,
                     expect_approval: int | None = None,
                     expect_hash: str | None = None,
                     expect_updated_at: Any = None,
                     merge_video: bool = False,
                     merge_results: bool = False,
                     expect_results: dict[str, Any] | None = None) -> dict[str, Any] | None:
        cols = [c for c in fields if c in _WRITABLE]
        if not cols:
            return await self.get(eid, draft_id)
        args: list[Any] = [int(draft_id), int(eid)]
        sets: list[str] = []
        for c in cols:
            args.append(_enc(c, fields[c]))
            if (c == "video" and merge_video) or (c == "results" and merge_results):
                sets.append(f"{c} = COALESCE({c}, '{{}}'::jsonb) || ${len(args)}::jsonb")
            else:
                sets.append(f"{c} = ${len(args)}{_cast(c)}")
        where = "id=$1 AND eid=$2"
        if expect_status is not None:
            args.append(list(expect_status))
            where += f" AND status = ANY(${len(args)}::text[])"
        if expect_approval is not None:
            args.append(int(expect_approval))
            where += f" AND approval_id = ${len(args)}"
        if expect_hash is not None:
            args.append(str(expect_hash))
            where += f" AND content_hash = ${len(args)}"
        if expect_updated_at is not None:   # 乐观锁：读到的那一版之后没人写过
            args.append(expect_updated_at)
            where += f" AND updated_at = ${len(args)}"
        for k, v in (expect_results or {}).items():   # results 里这几个键必须还是读到时的样子（乐观并发）
            args.append(str(k))
            kp = len(args)
            if v is None:   # 读到时没有这个键（或是 null）
                where += f" AND (results -> ${kp}::text IS NULL OR results -> ${kp}::text = 'null'::jsonb)"
            else:
                args.append(json.dumps(v, ensure_ascii=False, default=str))
                where += f" AND results -> ${kp}::text = ${len(args)}::jsonb"
        sql = f"UPDATE content_drafts SET {', '.join(sets)}, updated_at=now() WHERE {where} RETURNING *"
        async with self._conn() as conn:
            await ensure_table(conn)
            r = await conn.fetchrow(sql, *args)
        return _decode(r) if r else None

    async def render_mark(self, eid: int, draft_id: int, run: str, started_at: str, patch: dict[str, Any], *,
                          touch: bool = False, expect: dict[str, Any] | None = None) -> bool:
        """只改「本次成片」的进度/结果：render.state 仍是 running、且 run 号与 started_at 都是认领时那一份才写。超时后还在跑的旧
        线程、被删素材作废掉的旧成片，一律写不回来。touch=False（进度）不动 updated_at——进度不是内容改动，不该让同时在
        改素材的人撞上乐观锁。expect：render 里这几个键读到时的值也要对得上才写（如 {"job": 任务号}）——同一 run 内派给
        员工电脑的任务换了人（新任务号），拿着旧任务号的领单 / 心跳 / 交卷就写不进新派单。键只认白名单（不进 SQL 文本）。"""
        bump = ", updated_at=now()" if touch else ""
        conds: list[str] = []
        args: list[str] = []
        for k, val in render_expect_items(expect):
            conds.append(f"AND COALESCE(video->'render'->>'{k}', '') = ${6 + len(args)} ")
            args.append(val)
        async with self._conn() as conn:
            await ensure_table(conn)
            v = await conn.fetchval(
                "UPDATE content_drafts SET video = jsonb_set(COALESCE(video, '{}'::jsonb), '{render}', "
                f"COALESCE(video->'render', '{{}}'::jsonb) || $3::jsonb){bump} "
                "WHERE id=$1 AND eid=$2 AND video->'render'->>'state' = 'running' "
                "AND COALESCE(video->'render'->>'run', '') = $4 "
                f"AND COALESCE(video->'render'->>'started_at', '') = $5 {''.join(conds)}RETURNING id",
                int(draft_id), int(eid), json.dumps(patch, ensure_ascii=False, default=str), str(run), str(started_at),
                *args)
        return v is not None

    async def delete(self, eid: int, draft_id: int, expect_status: Sequence[str]) -> bool:
        async with self._conn() as conn:
            await ensure_table(conn)
            v = await conn.fetchval(
                "DELETE FROM content_drafts WHERE id=$1 AND eid=$2 AND status = ANY($3::text[]) RETURNING id",
                int(draft_id), int(eid), list(expect_status))
        return v is not None

    async def claim_render(self, stamp: dict[str, Any]) -> dict[str, Any] | None:
        """成片队列：认领一条排队中的（FOR UPDATE SKIP LOCKED·多进程也只会一个人拿到）。"""
        async with self._conn() as conn:
            await ensure_table(conn)
            r = await conn.fetchrow(
                "UPDATE content_drafts SET video = jsonb_set(COALESCE(video, '{}'::jsonb), '{render}', "
                "COALESCE(video->'render', '{}'::jsonb) || $1::jsonb), updated_at=now() "
                "WHERE id = (SELECT id FROM content_drafts WHERE video->'render'->>'state' = 'queued' "
                "ORDER BY updated_at LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *",
                json.dumps(stamp, ensure_ascii=False, default=str))
        return _decode(r) if r else None

    async def fail_stale_renders(self, stamp: dict[str, Any]) -> int:
        """进程重启时：还标着「成片中」的都是上一代进程留下的 → 标失败让人重点（不自动重跑）。派给员工电脑上的应用端出的（
        where=desktop）/ 等电脑上线的（where=wait）不在 main 进程里跑——不动，收回循环（shared/local_render.reap_loop）
        接着管。"""
        async with self._conn() as conn:
            await ensure_table(conn)
            rows = await conn.fetch(
                "UPDATE content_drafts SET video = jsonb_set(video, '{render}', "
                "COALESCE(video->'render', '{}'::jsonb) || $1::jsonb), updated_at=now() "
                "WHERE video->'render'->>'state' = 'running' "
                "AND COALESCE(video->'render'->>'where', '') NOT IN ('desktop', 'wait') RETURNING id",
                json.dumps(stamp, ensure_ascii=False, default=str))
        return len(rows)

    async def find_media(self, eid: int, ids: list[str]) -> list[dict[str, Any]]:
        """本企业草稿里按素材 id 找素材（Aria 用已上传的素材做新视频）。"""
        async with self._conn() as conn:
            await ensure_table(conn)
            rows = await conn.fetch(
                "SELECT d.id AS draft_id, d.created_by, m AS media FROM content_drafts d, "
                "jsonb_array_elements(d.media) m WHERE d.eid=$1 AND m->>'id' = ANY($2::text[])",
                int(eid), list(ids))
        out = []
        for r in rows:
            m = r["media"]
            if isinstance(m, (str, bytes)):
                m = json.loads(m)
            out.append({"draft_id": int(r["draft_id"]), "created_by": r["created_by"], "media": dict(m)})
        return out

    async def pending_rejected(self, min_age_s: int) -> list[dict[str, Any]]:
        """补偿：审批单已驳回、草稿还停在「待老板确认」的（驳回后的后台任务被重启打断）。"""
        async with self._conn() as conn:
            await ensure_table(conn)
            rows = await conn.fetch(
                "SELECT d.id, d.eid, a.ticket_id FROM content_drafts d "
                "JOIN approval_requests a ON a.ticket_id = d.approval_id "
                "WHERE d.status='pending' AND a.status='REJECTED' AND a.agent='content_pub' "
                "AND a.decided_at < NOW() - ($1 * interval '1 second') LIMIT 50", int(min_age_s))
        return [dict(r) for r in rows]


# 存储后端（单测换成内存版·接口同 _PgBackend）
_backend: _PgBackend = _PgBackend()


# ── 对外 API ────────────────────────────────────────────────────────────
def _require_eid(eid: Any) -> int:
    try:
        v = int(eid)
    except (TypeError, ValueError):
        raise ContentError("无法确定所属企业") from None
    if v <= 0:
        raise ContentError("无法确定所属企业")
    return v


async def create(eid: Any, *, created_by: str, created_by_name: str = "", kind: str = "post",
                 title: str = "", body: str = "", hashtags: Any = None, lang: str = "zh",
                 channels: Any = None, media: list[dict[str, Any]] | None = None,
                 video: dict[str, Any] | None = None, platform_opts: Any = None) -> dict[str, Any]:
    e = _require_eid(eid)
    f = norm_fields({"kind": kind or "post", "title": title, "body": body, "hashtags": hashtags or [],
                     "lang": lang or "zh", "channels": channels or [], "platform_opts": platform_opts})
    if not f.get("platform_opts"):
        f.pop("platform_opts", None)    # 没有专属选项：不写这一列（库里默认 {}·与第一、二期的行同形）
    row = {"eid": e, "created_by": str(created_by or "")[:120], "created_by_name": str(created_by_name or "")[:80],
           **f, "media": list(media or []), "video": dict(video or {}), "status": "draft", "results": {}}
    return await _backend.insert(row)


async def get(eid: Any, draft_id: Any) -> dict[str, Any]:
    e = _require_eid(eid)
    try:
        did = int(draft_id)
    except (TypeError, ValueError):
        raise DraftNotFoundError("草稿不存在") from None
    d = await _backend.get(e, did)
    if d is None:
        raise DraftNotFoundError("草稿不存在")
    return d


async def list_drafts(eid: Any, *, owners: list[str] | None = None, status: str | None = None,
                      limit: int = 50, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
    e = _require_eid(eid)
    if status is not None and status not in STATUSES:
        raise ContentError("不认识的状态")
    if owners is not None and not owners:
        return [], 0   # 员工没有任何归属键 → 看不到任何草稿（绝不退化成「全看」）
    return await _backend.list_rows(e, owners, status, max(1, min(int(limit), 200)), max(0, int(offset)))


async def update(eid: Any, draft_id: Any, fields: dict[str, Any], *,
                 media: list[dict[str, Any]] | None = None,
                 video: dict[str, Any] | None = None,
                 expect_updated_at: Any = None) -> dict[str, Any]:
    """改内容：任何内容变化 → 状态回 draft、清安全闸报告（审批锁定的指纹随之失效）。

    media / video 是整份替换：调用方是按自己读到的那一版算出来的，所以带 updated_at 乐观锁（调用方给了
    expect_updated_at 就用它，没给就用这里现读的那一版）——期间被别人改过就拒绝，绝不拿旧快照盖掉别人的改动。素材增删请
    用 edit_media（自动重读重算）。只改文字字段时 SQL 只写这几列，不需要锁。"""
    d = await get(eid, draft_id)
    if d["status"] not in EDITABLE:
        raise InvalidTransitionError("已发布的内容不能再修改")
    if (d.get("results") or {}).get("publishing"):
        raise InvalidTransitionError("正在发布中，请稍后再改")
    f = norm_fields(fields)
    if media is not None:
        if len(media) > MAX_MEDIA:
            raise ContentError("素材太多了，一条最多 30 个")
        f["media"] = media
    if video is not None:
        f["video"] = video
    merged = {**d, **f}
    if content_hash(merged) == content_hash(d) and not ({"video", "media"} & set(f)):
        return d   # 什么都没变：不动状态
    f["status"] = "draft"
    f["guard"] = None
    lock = None
    if media is not None or video is not None:
        lock = expect_updated_at if expect_updated_at is not None else d.get("updated_at")
    out = await _backend.update(d["eid"], d["id"], f, expect_status=[d["status"]], expect_updated_at=lock)
    if out is None:
        raise InvalidTransitionError("这条内容刚被别人改动过，请刷新后再改")
    return out


# 素材读改写的计算函数：拿现读的草稿 → (新素材清单, 新 video 整份或 None=不动 video)
MediaEdit = Callable[[dict[str, Any]], Awaitable[tuple[list[dict[str, Any]], dict[str, Any] | None]]]


async def edit_media(eid: Any, draft_id: Any, fn: MediaEdit, *, as_edit: bool = True,
                     attempts: int = 5) -> tuple[dict[str, Any], dict[str, Any]]:
    """素材（及随之作废的成片）读改写的唯一入口。

    每一轮：现读 → fn 按现读的那份算出新素材/新 video → 带「updated_at 仍是读到的那一版」（as_edit 时再加
    「状态仍是读到的那个」）条件写回；期间被别人改过（另一个标签页上传/删除、Aria 加素材、成片完成）就重读重算，
    最多 attempts 轮。as_edit=True=员工改素材：状态回草稿、清安全闸报告，已发布/发布中拒绝；
    as_edit=False=系统内部改存放位置（成片前把别的草稿的素材拷过来），状态不动。
    返回 (写入前读到的那份, 写入后)。fn 抛 ContentError/HTTPException = 放弃（如要删的素材已经不在了）。"""
    for _ in range(max(1, int(attempts))):
        d = await get(eid, draft_id)
        if as_edit:
            if d["status"] not in EDITABLE:
                raise InvalidTransitionError("已发布的内容不能再修改")
            if (d.get("results") or {}).get("publishing"):
                raise InvalidTransitionError("正在发布中，请稍后再改")
        media, video = await fn(d)
        if len(media) > MAX_MEDIA:
            raise ContentError("素材太多了，一条最多 30 个")
        f: dict[str, Any] = {"media": media}
        if video is not None:
            f["video"] = video
        if as_edit:
            f["status"] = "draft"
            f["guard"] = None
        out = await _backend.update(d["eid"], d["id"], f, expect_status=[d["status"]] if as_edit else None,
                                    expect_updated_at=d.get("updated_at"))
        if out is not None:
            return d, out
    raise InvalidTransitionError("这条内容刚被别人改动过，请刷新后再改")


async def set_status(eid: Any, draft_id: Any, new: str, *, expect: Iterable[str],
                     extra: dict[str, Any] | None = None,
                     expect_approval: int | None = None,
                     expect_hash: str | None = None,
                     merge_results: bool = False,
                     expect_results: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """状态迁移（带期望旧状态·不合法迁移直接拒）。并发下旧状态已变 → None。
    expect_results：results 里这些键必须仍是读到时的值（如 {"publishing": …, "channels": …}）——读改写不丢别人刚写的。"""
    exp = [s for s in expect if can_transition(s, new)]
    if not exp:
        raise InvalidTransitionError("当前状态不能做这一步")
    fields = {"status": new, **(extra or {})}
    if expect_results:
        return await _backend.update(_require_eid(eid), int(draft_id), fields, expect_status=exp,
                                     expect_approval=expect_approval, expect_hash=expect_hash,
                                     merge_results=merge_results, expect_results=expect_results)
    return await _backend.update(_require_eid(eid), int(draft_id), fields, expect_status=exp,
                                 expect_approval=expect_approval, expect_hash=expect_hash,
                                 merge_results=merge_results)


async def rebind_pending_opts(eid: Any, draft_id: Any, platform_opts: Any, *, ticket: int, old_hash: str,
                              new_hash: str, results_patch: dict[str, Any]) -> dict[str, Any] | None:
    """老板在预览里当场改平台专属选项：不改状态（仍待确认）、只认同一张单与原指纹；选项、新指纹、确认记录一次写入。并发下单子
    /指纹已变 → None（调用方拒绝本次确认）。正文/素材/平台不在此改。

    安全闸报告（guard）记着它检查的是哪个指纹（body_hash），发布前复查只有指纹对得上才复用审查员意见。平台选项不进审查
    员、不进安全闸规则（文字没变）→ 同一条带条件的更新里把 guard.body_hash 一起换成新指纹，否则发布前复查会再调一次审
    查员（多扣积分；审查员不可用时所有平台都降为手动）。"""
    e, did = _require_eid(eid), int(draft_id)
    fields: dict[str, Any] = {"platform_opts": norm_platform_opts(platform_opts), "content_hash": str(new_hash),
                              "results": results_patch}
    cur = await _backend.get(e, did)
    g = (cur or {}).get("guard")
    if isinstance(g, dict) and str(g.get("body_hash") or "") == str(old_hash):
        fields["guard"] = {**g, "body_hash": str(new_hash)}
    return await _backend.update(e, did, fields, expect_status=["pending"], expect_approval=int(ticket),
                                 expect_hash=str(old_hash), merge_results=True)


async def merge_video(eid: Any, draft_id: Any, patch: dict[str, Any], *,
                      expect_status: Sequence[str] | None = None) -> dict[str, Any] | None:
    """只合并 video 的顶层键（成片进度/产物），不覆盖同时被人改的其它字段。"""
    return await _backend.update(_require_eid(eid), int(draft_id), {"video": patch},
                                 expect_status=expect_status, merge_video=True)


# render_mark 的 expect 只认这几个键：任务号 / 电脑号 / 在哪出——键名要进 SQL 文本，白名单之外一律拒
RENDER_EXPECT_KEYS: frozenset[str] = frozenset({"job", "agent", "where"})


def render_expect_items(expect: dict[str, Any] | None) -> list[tuple[str, str]]:
    """expect → [(键, 读到时的值·字符串)]；键不在白名单 → ValueError（宁可写不进去，也不拼别的键进 SQL）。"""
    out: list[tuple[str, str]] = []
    for k, v in (expect or {}).items():
        if k not in RENDER_EXPECT_KEYS:
            raise ValueError(f"render_mark expect key not allowed: {k!r}")
        out.append((k, "" if v is None else str(v)))
    return out


async def render_mark(eid: Any, draft_id: Any, run: str, started_at: str, patch: dict[str, Any], *,
                      touch: bool = False, expect: dict[str, Any] | None = None) -> bool:
    """改「本次成片」的进度/结果（仍在成片中 + 认领时的 run 号与开始时间都对得上才写·见 _PgBackend.render_mark）。
    expect={"job": 任务号}：派给员工电脑的任务还得是同一个任务号才写（E-03）。"""
    kw: dict[str, Any] = {"touch": touch}
    if expect:
        kw["expect"] = dict(expect)
    return bool(await _backend.render_mark(_require_eid(eid), int(draft_id), str(run or ""), str(started_at or ""),
                                           dict(patch), **kw))


async def merge_results(eid: Any, draft_id: Any, patch: dict[str, Any], *,
                        expect_status: Sequence[str] | None = None, expect_approval: int | None = None,
                        expect_results: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """合并 results 的顶层键。给了期望条件（状态/单号/results 里某些键读到时的值）→ 对不上就不写、回 None。"""
    if expect_status is None and expect_approval is None and not expect_results:
        return await _backend.update(_require_eid(eid), int(draft_id), {"results": patch}, merge_results=True)
    return await _backend.update(_require_eid(eid), int(draft_id), {"results": patch}, merge_results=True,
                                 expect_status=expect_status, expect_approval=expect_approval,
                                 expect_results=expect_results or None)


async def delete(eid: Any, draft_id: Any) -> bool:
    d = await get(eid, draft_id)
    if d["status"] not in DELETABLE:
        raise InvalidTransitionError("只有草稿、未通过检查或已驳回的内容可以删除")
    ok = await _backend.delete(d["eid"], d["id"], sorted(DELETABLE))
    if not ok:
        raise InvalidTransitionError("这条内容刚被别人改动过，请刷新后再删")
    remove_media_dir(d["eid"], d["id"])
    try:   # 这条草稿的人工判断 / 人工点选（两张旁表·带判断人姓名）随草稿删；失败不影响删草稿
        from poc_pharma.shared import media_library, media_organize
        await media_organize.forget(d["eid"], d["id"])
        await media_library.forget(d["eid"], d["id"])
    except Exception:  # noqa: BLE001
        pass
    return True


# ── Agent 侧：从对话上下文认出「谁在让 Aria 干活」──────────────────────────
async def actor_from_context() -> dict[str, Any]:
    """返回 {account, open_id, name, role, enterprise_id}。网页会话按 web_uid 查账号；飞书按 open_id 查；
    都查不到就只有 open_id（角色走 RBAC 名单）。企业以服务端派生的 dash: 会话为准，两边对不上 → 拒绝。"""
    from poc_pharma.shared import tenant
    from poc_pharma.shared.kb_tool import current_chat_id
    from poc_pharma.shared.operator_context import get_operator, get_web_uid
    op = get_operator()
    wid = get_web_uid()
    chat = current_chat_id.get("")
    row: Any = None
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            if wid.isdigit():
                row = await conn.fetchrow(
                    "SELECT account, name, role, enterprise_id, feishu_open_id FROM app_users "
                    "WHERE user_id=$1 AND status='active'", int(wid))
            if row is None and op:
                row = await conn.fetchrow(
                    "SELECT account, name, role, enterprise_id, feishu_open_id FROM app_users "
                    "WHERE feishu_open_id=$1 AND status='active' LIMIT 1", op)
    except Exception:  # noqa: BLE001 查不到账号就按飞书身份走（角色看 RBAC 名单）
        row = None
    chat_eid = tenant.eid_from_chat_id(chat or None)
    if row is not None:
        eid = row["enterprise_id"]
        if chat_eid is not None and eid is not None and int(eid) != int(chat_eid):
            raise ContentError("无法确定所属企业")
        return {"account": str(row["account"] or ""), "open_id": str(row["feishu_open_id"] or op or ""),
                "name": str(row["name"] or ""), "role": str(row["role"] or "default"),
                "enterprise_id": int(eid) if eid is not None else chat_eid}
    eid = chat_eid if chat_eid is not None else await tenant.current_eid(chat_id=chat or None, operator=op or None)
    role = "default"
    if op:
        try:
            from poc_pharma.shared import rbac
            role = rbac.role_of(op)
        except Exception:  # noqa: BLE001
            role = "default"
    return {"account": "", "open_id": op, "name": "", "role": role, "enterprise_id": eid}


def actor_key(user: dict[str, Any]) -> str:
    keys = owner_keys(user)
    return keys[0] if keys else ""


def ts(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.isoformat(timespec="seconds")
    return str(v)
