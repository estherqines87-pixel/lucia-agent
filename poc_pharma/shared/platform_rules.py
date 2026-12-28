"""各平台「发布要求与设置」唯一规则表。

一处定义、处处同用（不许出现两套口径）：
- 内容中心草稿视图（content_api.view）：每个已勾选的平台一块——要求清单逐条 ✓/✗、问题提示、平台提示、每帖设置；
- 提交审批（publish_approval.check_platform_rules）：**会走官方接口自动发布**的平台，硬性问题（block）拦提交；
  手动平台（抖音/小红书/个人朋友圈/视频号，以及还没连接自动发布的平台）只提示不拦；
- 自动发布适配器（channels/publish_meta、channels/publish_tiktok）发布前自查：调同一个 evaluate()，
  失败类别 = 检查项登记的 kind（text_only / text_too_long / too_many_media / mixed_media / media_invalid）；
- 前端演示 / 旧后端兜底用的副本 frontend/src/platformRules.gen.ts 由 public_rules() 生成
  （python scripts/export_platform_rules.py·锁逐字节一致），前端实时判定的纯函数与 evaluate() 用 node 逐条对拍。

数值口径：每条检查都带 src（官方文档链接·查）与 hard——hard=True = 官方文档写明的硬性上限（自动发布平台据此拦提交，适配
  器据此不调平台）；hard=False = 官方原文没查到，只是「建议」（只提示，任何平台都不拦）。文字的计数口径：chars=按字符
  （码位）数；utf16=按 UTF-16 编码单元（TikTok 官方）；threads=普通字符 1 个算 1、表情按 UTF-8 字节数（Threads 官方）。
  正文（caption）= 标题 + 正文 + 话题，与手机素材包 caption.txt、各适配器发出去的文字同一口径。

新增一个平台 = RULES 加一项（checks/tips/options）+ 重新生成前端副本：
  · 检查项只用已有的 type（需要新判定才在 _EVAL 里加一个函数，前端对拍段同步加）；
  · 每帖设置是「单选 / 开关」就写进 options，前端通用设置组件自动渲染、content_store 自动规整存库，不用另写代码；
    复杂的（像 TikTok 那样要现查账号、逐项同意的）才在前端 PLAT_SETTINGS 注册一个组件。

YouTube：新增检查 need_video / need_title / no_angle / tags_total 与字数口径 utf8（描述按 UTF-8 字节计）；YouTube 的每
帖设置有「无默认值必须人选」「定时」「类别要现查」这类通用设置组件表达不了的项 → 写在规则项的 settings（不是 options）：
前端 YouTube 专用组件按它渲染、content_store.norm_youtube_opts按它规整——设置名、取值、说明仍只在这里定义一次。
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from poc_pharma.shared.video_presets import PLATFORM_FPS

# ── 检查项类型 → 界面文字（中文原文·英/马译文在前端 i18n 词典·test_platform_rules_1020 锁）─────────────
# must = 官方硬性要求的说法；advise = 「建议」口吻（官方没查到 / 手动平台只提示）。{n}=上限数值。
# 问题提示 = 「{p}：」+ 说法（p=平台名），提交被拦时原文回给界面（前端按句型三语）；界面块里不带平台名。
_TEXT: dict[str, tuple[str, str]] = {
    "need_media": ("至少要有 1 张图片或 1 个视频", "建议至少放 1 张图片或 1 个视频"),
    "no_mixed": ("图片和视频不能放在同一帖", "建议图片和视频不要放在同一帖"),
    "media_max": ("图片和视频合计最多 {n} 个", "建议图片和视频合计不超过 {n} 个"),
    "photo_max": ("图片最多 {n} 张", "建议图片不超过 {n} 张"),
    "video_max": ("一帖最多 {n} 个视频", "建议一帖不超过 {n} 个视频"),
    "text_max:caption": ("正文（含标题和话题）最多 {n} 字", "建议正文（含标题和话题）不超过 {n} 字"),
    "text_max:title": ("标题最多 {n} 字", "建议标题不超过 {n} 字"),
    "text_max:body": ("正文最多 {n} 字", "建议正文不超过 {n} 字"),
    "text_max:body_tags": ("正文（含话题）最多 {n} 字", "建议正文（含话题）不超过 {n} 字"),
    "tags_max": ("话题最多 {n} 个", "建议话题不超过 {n} 个"),
    "mentions_max": ("@ 提及最多 {n} 个", "建议 @ 提及不超过 {n} 个"),
    "links_max": ("正文里的链接最多 {n} 个", "建议正文里的链接不超过 {n} 个"),
    "video_min_s": ("视频至少 {n} 秒", "建议视频不短于 {n} 秒"),
    "video_max_s": ("视频最长 {n} 秒", "建议视频不超过 {n} 秒"),
    "video_max_s:min": ("视频最长 {n} 分钟", "建议视频不超过 {n} 分钟"),
    "video_max_mb": ("视频文件最大 {n} MB", "建议视频文件不超过 {n} MB"),
    "video_max_mb:gb": ("视频文件最大 {n} GB", "建议视频文件不超过 {n} GB"),
    "video_format": ("视频格式只能是 {x}", "建议视频用 {x} 格式"),
    "image_min_side": ("图片的长和宽都要至少 {n} 像素", "建议图片的长和宽都不小于 {n} 像素"),
    "no_end_card": ("成片不能带片尾品牌卡", "建议成片不带片尾品牌卡"),
    # YouTube
    "need_video": ("必须有 1 个视频（这个平台只发视频）", "建议放 1 个视频"),
    "need_title": ("标题不能为空", "建议填写标题"),
    "text_max:body_tags:bytes": ("描述（正文和话题）最多 {n} 字节（一个汉字约占 3 字节）", "建议描述（正文和话题）不超过 {n} 字节"),
    "no_angle": ("标题和描述里不能有 < 或 >", "建议标题和描述里不用 < 或 >"),
    "tags_total": ("话题合计最多 {n} 个字符（话题之间的逗号也算）", "建议话题合计不超过 {n} 个字符"),
    # 国内平台接入（B站 / 快手 / 公众号 / 企业微信客户朋友圈 / 视频号）新增的四种检查
    "need_text:title": ("要填写标题", "建议填写标题"),
    "need_text:caption": ("要写一段文字（标题、正文或话题）", "建议写一段文字（标题、正文或话题）"),
    "video_only": ("只能发视频，不能只发文字或图片", "建议发视频，这个平台以视频为主"),
    "tags_min": ("至少要有 {n} 个话题", "建议至少写 {n} 个话题"),
    "tags_chars": ("话题合计最多 {n} 字", "建议话题合计不超过 {n} 字"),
    # 各种帧率：成片帧率在官方范围内（正常成片每个平台那一版已按范围换算过；拦的是「成片后才勾的平台拿到了主版本」）
    "video_fps": ("视频帧率要在 {lo}～{n} 帧之间", "建议视频帧率在 {lo}～{n} 帧之间"),
    "video_fps:max": ("视频帧率最高 {n} 帧", "建议视频帧率不超过 {n} 帧"),
}
# 要求清单右侧的「现在多少」（只给有数量的检查项）
CUR_TEXT: dict[str, str] = {"chars": "现在 {d} 字", "count": "现在 {d} 个", "photos": "现在 {d} 张",
                            "seconds": "现在 {d} 秒", "videos": "现在 {d} 个", "bytes": "现在 {d} 字节"}
_CUR_OF: dict[str, str] = {"text_max": "chars", "tags_max": "count", "mentions_max": "count", "links_max": "count",
                           "media_max": "count", "photo_max": "photos", "video_max": "videos",
                           "video_min_s": "seconds", "video_max_s": "seconds", "tags_total": "chars",
                           "tags_min": "count", "tags_chars": "chars"}
# 自动发布适配器里的失败类别（channels/diagnose.KINDS）
_KIND_OF: dict[str, str] = {"need_media": "text_only", "no_mixed": "mixed_media", "media_max": "too_many_media",
                            "photo_max": "too_many_media", "video_max": "too_many_media", "text_max": "text_too_long",
                            "tags_max": "text_too_long", "mentions_max": "text_too_long",
                            "links_max": "text_too_long", "video_min_s": "media_invalid",
                            "video_max_s": "media_invalid", "video_max_mb": "media_invalid",
                            "video_format": "media_invalid", "image_min_side": "media_invalid",
                            "no_end_card": "media_invalid", "need_video": "media_invalid",
                            "need_title": "text_too_long", "no_angle": "text_too_long", "tags_total": "text_too_long",
                            "need_text": "text_missing", "video_only": "video_required",
                            "tags_min": "text_missing", "tags_chars": "text_too_long",
                            "video_fps": "media_invalid"}
# 界面固定文字（块头 / 摘要 / 设置区）
UI_TEXT: dict[str, str] = {
    "auto": "将自动发布", "manual": "需手动发布", "ok": "要求都满足", "todo": "{n} 项要处理", "todo_soft": "{n} 条建议",
    "prefix": "{p}：",
}

# ── 官方文档（逐条回原文核对·引用原句写在各平台规则旁）──────────────────────────────
# Instagram（Graph API v26.0）
_IG_MEDIA = "https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media"
_IG_PUB = "https://developers.facebook.com/docs/instagram-platform/content-publishing"
# Threads
_TH_POSTS = "https://developers.facebook.com/documentation/threads/posts"
_TH_OVERVIEW = "https://developers.facebook.com/documentation/threads/overview"
_TH_REPLY = "https://developers.facebook.com/documentation/threads/reply-management"
# Facebook 主页
_FB_PHOTOS = "https://developers.facebook.com/docs/graph-api/reference/page/photos"
_FB_VIDEOS = "https://developers.facebook.com/docs/graph-api/reference/page/videos/"
_FB_REELS = "https://developers.facebook.com/documentation/video-api/guides/reels-publishing"
# TikTok API for Business（Accounts API·数值 逐条回门户原文核对，见 channels/publish_tiktok 文件头）；用 TikTok for
# Developers 的 Content Posting API 文档旁证了 2200 / 35 / 90 / 4000 / 20MB / 23~60 帧
_TT_VIDEO = "https://business-api.tiktok.com/portal/docs?id=1762228496095234"
_TT_PHOTO = "https://business-api.tiktok.com/portal/docs?id=1803630424390658"
_TT_GUIDE = "https://developers.tiktok.com/doc/content-sharing-guidelines"
_TT_PHOTO_DEV = "https://developers.tiktok.com/doc/content-posting-api-reference-photo-post"
_TT_MEDIA = "https://developers.tiktok.com/doc/content-posting-api-media-transfer-guide"
# YouTube Data API v3 + YouTube 帮助中心（逐条回官方原文核对·API 页面「Last updated 2026-10-15」）
_YT_INSERT = "https://developers.google.com/youtube/v3/docs/videos/insert"
_YT_VIDEOS = "https://developers.google.com/youtube/v3/docs/videos"


def _c(type_: str, *, hard: bool, src: str = "", n: int | None = None, part: str = "", count: str = "",
       when: str = "", fmt: Sequence[str] = (), msg: str = "", kind: str = "", auto_only: bool = False,
       lo: int | None = None) -> dict[str, Any]:
    """auto_only=True：这条只是「走官方接口自动发布」那条路的限制（如公众号接口只能发图片消息）——没连接、人在 App / 后台里
    手动发时不列这条（手动发没有这个限制·别拿接口的限制去提醒手动发的人）。"""
    out: dict[str, Any] = {"type": type_, "hard": bool(hard)}
    if auto_only:
        out["auto_only"] = True
    if n is not None:
        out["n"] = int(n)
    if lo is not None:
        out["lo"] = int(lo)
    for k, v in (("part", part), ("count", count), ("when", when), ("msg", msg), ("kind", kind), ("src", src)):
        if v:
            out[k] = v
    if fmt:
        out["fmt"] = [str(x) for x in fmt]
    return out


def _fps(key: str, *, src: str = "", msg: str = "") -> dict[str, Any]:
    """成片帧率检查项——数值只从 video_presets.PLATFORM_FPS 派生（唯一来源·「一处定义处处同用」·审计 G-Y5：原来六个平台手抄常
    量、另七个平台没有这条兜底）：上限 = max；下限只在官方写了（没标【推断】）且大于 1 时才列（YouTube 官方「任何帧率
    都收」= 不列下限）；上限是【推断】的就不算硬性（只建议不拦·手动平台本来就只建议）。src 不给 = 取 PLATFORM_FPS 的出
    处。"""
    w = PLATFORM_FPS[key]
    inferred = tuple(w.get("inferred") or ())
    lo = int(w["min"]) if "min" not in inferred and int(w["min"]) > 1 else None
    return _c("video_fps", n=int(w["max"]), lo=lo, hard="max" not in inferred, src=src or str(w.get("src") or ""), msg=msg)


# ── 规则表（key = content_store.CHANNELS·顺序与之一致）─────────────────────────────────────
# checks 的顺序 = 要求清单与问题提示的顺序；TikTok 的 msg = publish_tiktok.MSG 的键（TikTok 那块沿用原问题文字）。
RULES: dict[str, dict[str, Any]] = {}
_FACEBOOK: dict[str, Any] = {
    "name": "Facebook", "auto_capable": True,
    "checks": [
        # 多图帖 = 先以「不发布」上传照片、再在 /feed 用 attached_media 挂这些照片："you can publish a multi-photo post
        # using the returned ids by using the /page-id/feed endpoint"——官方只给了挂照片的方式（接口能力边界）
        _c("no_mixed", hard=True, src=_FB_PHOTOS, kind="mixed_media"),
        # 视频走 /{page}/videos 或 /{page}/video_reels：一次上传一个视频文件（接口能力边界）
        _c("video_max", n=1, hard=True, src=_FB_VIDEOS, kind="too_many_media"),
        # Reels："Frame Rate 24 to 60 frames per second"·"Fixed frame rate"（2025-09 起主页视频也都按 Reels 分享）·数值取自 PLATFORM_FPS
        _fps("facebook"),
    ],
    # 正文长度：Graph API page/feed 参考页没有写上限数字（常见的 63,206 只见于第三方）→ 不设检查
    "tips": [
        "竖版 3～90 秒的视频会发成 Reels（推荐 1080×1920），其它视频发成主页视频",    # _FB_REELS "Duration: 3 to 90 seconds"
        "图片单张不超过 10MB，会自动转成平台支持的格式",                            # _FB_PHOTOS "Files can not exceed 10MB"
    ],
}
_INSTAGRAM: dict[str, Any] = {
    "name": "Instagram", "auto_capable": True,
    "checks": [
        # 建容器只有 图片 image_url / 视频·Reels video_url / CAROUSEL 三种（media_type "Value can be: CAROUSEL / REELS /
        # STORIES"·image_url "required for images"）——接口没有纯文字帖（由官方参数表得出·官方无单独一句）
        _c("need_media", hard=True, src=_IG_MEDIA, kind="text_only"),
        # "Carousels can have up to 20 total images, videos, or a mix of the two."（content-publishing 页同为 20）
        _c("media_max", n=20, hard=True, src=_IG_MEDIA),
        # caption："Maximum 2200 characters, 30 hashtags, and 20 @ tags."
        _c("text_max", n=2200, part="caption", count="chars", hard=True, src=_IG_MEDIA),
        _c("tags_max", n=30, part="caption", hard=True, src=_IG_MEDIA),
        _c("mentions_max", n=20, part="caption", hard=True, src=_IG_MEDIA),
        # Reels："Container: MOV or MP4" · "File size: 300MB maximum" · "Duration: 15 mins maximum, 3 seconds minimum"
        _c("video_format", fmt=("mp4", "mov"), hard=True, src=_IG_MEDIA),
        _c("video_max_mb", n=300, hard=True, src=_IG_MEDIA),
        _c("video_min_s", n=3, when="single_video", hard=True, src=_IG_MEDIA),
        _c("video_max_s", n=900, when="single_video", hard=True, src=_IG_MEDIA),
        _fps("instagram"),                                               # "Frame rate: 23-60 FPS."（数值取自 PLATFORM_FPS）
    ],
    "tips": [
        "图片会自动转成 JPEG，比例超出 4:5～1.91:1 时自动补白边",   # "JPEG is the only image format supported" / "4:5 to 1.91:1"
        "多张图片或视频发成轮播，轮播里的图片按第一张的比例统一裁切",  # "cropped based on the first image in the carousel"
        "单个视频发成 Reels，建议竖版 9:16",                       # "we recommend 9:16 to avoid cropping or blank space"
    ],
    # share_to_feed（v26.0 参考页仍列为有效参数）："For Reels only. When true, indicates that the reel can appear in both
    # the Feed and Reels tabs. When false, indicates the reel can only appear in the Reels tab."——官方没写默认值；我们一直
    # 显式传 true，默认值保持 true = 没改过设置的草稿行为不变
    "options": [
        {"key": "share_to_feed", "type": "bool", "default": True, "when": "single_video",
         "label": "Reels 同时出现在主页动态", "help": "关掉后这条 Reels 只出现在 Reels 栏目；能不能被推荐由平台决定"},
    ],
}
_THREADS: dict[str, Any] = {
    "name": "Threads", "auto_capable": True,
    "checks": [
        # "Text posts are limited to 500 characters." / "emojis are counted as the number of UTF-8 bytes."
        _c("text_max", n=500, part="caption", count="threads", hard=True, src=_TH_POSTS),
        # "The number of links is restricted to 5 or fewer."（超过 5 个在建容器时就失败）
        _c("links_max", n=5, part="caption", hard=True, src=_TH_POSTS),
        # "Carousels must have at least 2 and no more than 20 total images, videos, or a mix of the two."
        _c("media_max", n=20, hard=True, src=_TH_POSTS),
        # 视频："Duration: 300 seconds (5 minutes) maximum" · "File Size: 1 GB maximum." · MOV / MP4
        _c("video_format", fmt=("mp4", "mov"), hard=True, src=_TH_POSTS),
        _c("video_max_mb", n=1024, hard=True, src=_TH_POSTS),
        _c("video_max_s", n=300, hard=True, src=_TH_POSTS),
        _fps("threads", src=_TH_OVERVIEW),                                # "Frame Rate: 23-60 FPS"（数值取自 PLATFORM_FPS）
    ],
    "tips": [
        "每帖只认第一个话题标签（#），其余的按普通文字显示",   # "Only one topic tag is allowed per post"
        "图片会自动转成 JPEG 或 PNG，宽度缩放到 320～1440",      # "JPEG and PNG ..." / "Minimum Width: 320" / "Maximum Width: 1440"
    ],
    # reply_control："accepts one of the five options: everyone, accounts_you_follow, mentioned_only,
    # parent_post_author_only, and followers_only"——parent_post_author_only 是给回复用的（只许上一层帖子的作者回复），
    # 顶层帖子不提供；官方没写默认值 → 我们每次都显式带上所选的值（默认「所有人」）
    "options": [
        {"key": "reply_control", "type": "enum", "default": "everyone", "label": "谁可以回复",
         "values": [{"v": "everyone", "label": "所有人"}, {"v": "accounts_you_follow", "label": "你关注的账号"},
                    {"v": "followers_only", "label": "只有粉丝"}, {"v": "mentioned_only", "label": "只有提到的账号"}]},
    ],
}
_TIKTOK: dict[str, Any] = {
    "name": "TikTok", "auto_capable": True,
    # msg = publish_tiktok.MSG 的键：TikTok 那块的问题文字沿用原文（option_problems 按这里的判定结果出字）
    "checks": [
        _c("need_media", hard=True, src=_TT_VIDEO, msg="text_only"),           # 只有发视频 / 发图集两个接口
        _c("no_mixed", hard=True, src=_TT_PHOTO, msg="mixed"),
        _c("video_max", n=1, hard=True, src=_TT_VIDEO, msg="multi_video"),     # video_url 一个
        _c("photo_max", n=35, hard=True, src=_TT_PHOTO_DEV, msg="too_many_photos"),   # "up to 35 photo content URLs"
        _c("image_min_side", n=360, when="photo_post", hard=True, src=_TT_PHOTO, msg="photo_too_small"),
        # 发布规范："should not superimpose ... any brand name, logo, watermark"
        _c("no_end_card", hard=True, src=_TT_GUIDE, msg="watermark"),
        _c("text_max", n=2200, part="caption", count="utf16", when="video_post", hard=True, src=_TT_VIDEO,
           msg="video_caption_long"),                                         # "maximum length is 2200 in UTF-16 runes"
        _c("text_max", n=90, part="title", count="utf16", when="photo_post", hard=True, src=_TT_PHOTO_DEV,
           msg="photo_title_long"),
        _c("text_max", n=4000, part="body_tags", count="utf16", when="photo_post", hard=True, src=_TT_PHOTO_DEV,
           msg="photo_caption_long"),
        _c("video_min_s", n=3, when="video_post", hard=True, src=_TT_VIDEO, msg="too_short"),
        _fps("tiktok", msg="fps_range"),
    ],
    "tips": [
        "视频最长 10 分钟，以这个账号允许的最长时长为准",   # "The longest video ... 10 minutes" / max_video_post_duration_sec
        "图片会自动转成 JPEG，并缩到 1080×1920 以内",       # "Maximum 1080p" / "Maximum of 20MB for each image"
    ],
    # 每帖选项（可见范围/互动/商业披露/AI 标注/草稿箱）形状与校验在 content_store.norm_tiktok_opts，界面在前端 TikTok 组件
}
# ── YouTube（Data API v3 videos.insert 可续传上传）──────────────────────────────────────
# 官方原文（videos 资源 / videos.insert）：snippet.title "maximum length of 100 characters and may contain all valid
#   UTF-8 characters except < and >"；videos.insert 错误表 invalidTitle "The request metadata specifies an invalid or
#   empty video title"（→ 标题不能为空）；snippet.description "maximum length of 5000 bytes and may contain all valid
#   UTF-8 characters except < and >"；snippet.tags[] "maximum length of 500 characters … commas between items in the
#   list count toward the limit …If a tag contains a space … the quotation marks count toward the character limit"；
#   videos.insert "Maximum file size: 256GB" · "Accepted Media MIME types: video/*, application/octet-stream"（只收视频）。
#   发出去的样子：snippet.title = 标题；snippet.description = 正文 + 话题（#话题写在描述里）；snippet.tags = 话题（不带
#   #）。
_YOUTUBE: dict[str, Any] = {
    "name": "YouTube", "auto_capable": True,
    "checks": [
        _c("need_video", hard=True, src=_YT_INSERT, kind="media_invalid"),
        _c("video_max", n=1, hard=True, src=_YT_INSERT, kind="too_many_media"),     # 一次请求上传一个视频文件
        _c("need_title", hard=True, src=_YT_INSERT, kind="yt_metadata"),
        _c("text_max", n=100, part="title", count="chars", hard=True, src=_YT_VIDEOS, kind="yt_metadata"),
        _c("text_max", n=5000, part="body_tags", count="utf8", hard=True, src=_YT_VIDEOS, kind="yt_metadata"),
        _c("no_angle", hard=True, src=_YT_VIDEOS, kind="yt_metadata"),
        _c("tags_total", n=500, hard=True, src=_YT_VIDEOS, kind="yt_metadata"),
        _c("video_max_mb", n=256 * 1024, hard=True, src=_YT_INSERT),
        # 帧率：上传任何帧率都收、播放最高 60【推断】（PLATFORM_FPS）→ 只建议不拦（成片后才勾上的平台拿主版本时提醒）
        _fps("youtube"),
    ],
    "tips": [
        # 帮助中心 https://support.google.com/youtube/answer/15424877 ："Any videos uploaded on or after this date with a
        # square or vertical aspect ratio up to three minutes in length will be categorized as Shorts"；接口文档对 Shorts 一字未提
        "竖版或方形、3 分钟以内的视频会被 YouTube 归为 Shorts（以 YouTube 现行规则为准；经接口上传是否一定归为 Shorts，官方没有写明）",
        # 帮助中心 https://support.google.com/youtube/answer/71673 ："Verified accounts can upload videos longer than 15 minutes."
        "超过 15 分钟的视频，需要频道先在 YouTube 完成验证",
        "视频由本机直接上传到 YouTube，网络中断会从断点接着传，不经过服务商中心",
        # 配额 https://developers.google.com/youtube/v3/determine_quota_cost ：videos.insert 每个项目每天 100 次——我方一个项目所有客户共用
        "服务商所有客户共用 YouTube 每天的发布名额（太平洋时间每天 0 点重置）",
        "图片不会发到 YouTube；横版视频可以用封面图做缩略图",
    ],
    # 每帖设置（YouTube 专用组件渲染·content_store.norm_youtube_opts 规整·进内容指纹）。required=True + default None =
    # **没有默认值、必须由人选**——开发者政策 https://developers.google.com/youtube/terms/developer-policies ：支持上传的客户端
    # 「must clearly display an option for the user to choose」隐私设置、用户对发布的数据有最终决定权；API 服务条款
    # https://developers.google.com/youtube/terms/api-services-terms-of-service ：上传前让用户能把内容标为「面向儿童」。
    "settings": [
        {"key": "privacy", "type": "enum", "required": True, "default": None, "label": "隐私设置",
         "help": "必须由人选择，没有默认值",
         "values": [{"v": "public", "label": "公开"}, {"v": "unlisted", "label": "不公开（知道链接的人可以看）"},
                    {"v": "private", "label": "私享（只有你和你邀请的人可以看）"}]},
        # status.publishAt "can be set only if the privacy status of the video is private"：选「公开 + 定时」= 先以私享上传、
        # 到点由 YouTube 自动公开（与 YouTube Studio 的「定时」同义）
        {"key": "publish_at", "type": "datetime", "default": None, "only_if": {"privacy": "public"},
         "label": "定时公开", "help": "不选就是上传处理完立即公开；选了时间会先以「私享」上传，到点由 YouTube 自动公开"},
        {"key": "made_for_kids", "type": "yesno", "required": True, "default": None, "label": "是否面向儿童",
         "help": "YouTube 要求每条视频都声明是不是专为儿童制作的内容",
         "values": [{"v": "yes", "label": "是，面向儿童"}, {"v": "no", "label": "不是面向儿童"}]},
        # status.containsSyntheticMedia（修订记录 上线）；帮助中心 https://support.google.com/youtube/answer/14328491
        {"key": "synthetic", "type": "yesno", "required": True, "default": None, "label": "AI 合成内容披露",
         "help": "含有逼真的 AI 合成或改动内容（让真人说没说过的话、改动真实事件或地点、生成看起来真实的场景）要选「含有」；"
                 "只用 AI 写文案、做字幕或美化画面不用披露",
         "values": [{"v": "yes", "label": "含有，需要披露"}, {"v": "no", "label": "不含有"}]},
        # snippet.categoryId：取值来自 videoCategories.list（连接后现查·可不选；videos.insert 不要求必填）
        {"key": "category", "type": "category", "default": None, "label": "类别", "help": "可不选；选项来自 YouTube，连接后显示"},
        # snippet.defaultLanguage：取值来自 i18nLanguages.list（连接后现查·可不选）
        {"key": "language", "type": "language", "default": None, "label": "标题和描述的语言",
         "help": "可不选；选项来自 YouTube，连接后显示"},
        # thumbnails.set（JPEG/PNG ≤50MB）；帮助中心https://support.google.com/youtube/answer/72431 ：自定义缩略图要先验证手机
        # 号；Shorts 的缩略图目前只能在电脑版 YouTube Studio 里加
        {"key": "thumbnail", "type": "enum", "default": "auto", "label": "缩略图",
         "help": "自定义缩略图需要频道先验证手机号；Shorts 的缩略图只能在电脑版 YouTube Studio 里设置",
         "values": [{"v": "auto", "label": "由 YouTube 自动选"}, {"v": "cover", "label": "用封面图"}]},
        # videos.insert notifySubscribers "The default value is True."
        {"key": "notify", "type": "bool", "default": True, "label": "通知订阅者", "help": "一次发很多条时可以关掉，免得打扰订阅者"},
    ],
}

# ── 抖音 / 小红书 / 个人朋友圈（以及后面的视频号）：没有给普通企业的自动发布接口（素材包 + 人在 App 里点发布）→ 永远只提示
# 不拦，界面一律「建议」口吻。hard 照实记「官方有没有原文」，出处是平台自己的开放平台文档 / 创作者平台界面 / 官方帮助中心。
_DY_SDK = "https://developer.open-douyin.com/docs/resource/zh-CN/dop/develop/sdk/mobile-app/share/android"
_DY_CREATE = ("https://developer.open-douyin.com/docs/resource/zh-CN/dop/develop/openapi/video-management/douyin/"
              "create-video/video-create")
_DY_H5 = "https://developer.open-douyin.com/docs/resource/zh-CN/dop/develop/sdk/web-app/h5/share-to-h5"
_XHS_SDK = "https://agora.xiaohongshu.com/doc/android"
_XHS_CREATOR = "https://creator.xiaohongshu.com/publish/publish"
_WX_DRAFT = "https://developers.weixin.qq.com/doc/service/api/draftbox/draftmanage/api_draft_add.html"
_WX_VIDEO = "https://kf.qq.com/faq/1612213uum2I161221aU3yeq.html"
_MOMENTS_FAQ = "https://kf.qq.com/faq/161223iYjUbm161223eQ3eie.html"
_MOMENTS_VIDEO = "https://www.ithome.com/0/838/802.htm"     # 第三方转述「微信派」发文（官方原文打不开）

_DOUYIN: dict[str, Any] = {
    "name": "抖音", "auto_capable": False,
    "checks": [
        # H5 分享："image_path 、 image_list_path 和 video_path 三者至少要传一个"（App 内能否纯文字未见官方原文）
        _c("need_media", hard=False, src=_DY_H5),
        # 分享 SDK："抖音应用 12.3.0 及以上版本分享多图数量不能超过 35 个"
        _c("photo_max", n=35, hard=True, src=_DY_SDK),
        # 开放平台「创建视频」："视频标题。可以带话题，@用户。总字数不能超过1000。"（接口口径·App 内未见官方原文）
        _c("text_max", n=1000, part="caption", count="chars", hard=False, src=_DY_CREATE),
        # 帧率：创作者中心「最高支持播放 4K 60帧」（上限）·下限【推断】——数值取自 PLATFORM_FPS（手动平台只建议）
        _fps("douyin"),
    ],
    "tips": [
        "竖版 9:16 视频观看体验最好",                               # 创作者服务平台上传页提示
        "图文作品的图片建议 3:4 或 4:3，不支持 GIF",                   # 同上 + H5「多图分享不支持gif」
    ],
}
_XIAOHONGSHU: dict[str, Any] = {
    "name": "小红书", "auto_capable": False,
    "checks": [
        # 创作服务平台发布页："标题最多输入20字哦~"（计数：1 个汉字算 1 字，2 个英文或数字算 1 字——读页面代码得出）
        _c("text_max", n=20, part="title", count="half_ascii", hard=True, src=_XHS_CREATOR),
        # "正文最多支持1000字"（话题写在正文里）
        _c("text_max", n=1000, part="body_tags", count="chars", hard=True, src=_XHS_CREATOR),
        # "最多支持添加10个话题"
        _c("tags_max", n=10, part="body_tags", hard=True, src=_XHS_CREATOR),
        # 分享开放平台：图文笔记「图片」"必传，1-18 张"；视频笔记 "必传，1 个视频"；发布页 "不支持同时上传图片和视频文件"
        _c("no_mixed", hard=True, src=_XHS_CREATOR),
        _c("photo_max", n=18, hard=True, src=_XHS_SDK),
        _c("video_max", n=1, hard=True, src=_XHS_SDK),
        _fps("xiaohongshu", src=_XHS_CREATOR),   # 发布页没写帧率（只有「支持 4K 视频」）：两端【推断】→ 只建议（数值取自 PLATFORM_FPS）
    ],
    "tips": [
        "图片推荐 3:4 至 2:1、不低于 720×960，不支持 GIF",           # "推荐上传3:4至2:1之间、分辨率不低于720*960的照片"
        "只有文字时，可以在 App 里用「文字配图」生成图片",               # "上传图片，或写文字生成图片"
    ],
}
# 公众号从「永远手动」升级为「客户配了自己的公众号凭证 = 自动发，否则素材包」——自动那条路只发得了「图片消息」（
# draft/add 的 newspic·1～20 张图配文字）和视频群发（永久素材 ≤10MB MP4），这几条接口限制标 auto_only（手动在公众号后台
# 发图文不受它们约束·不拿来提醒手动发的人）。
_WX_FREEPUBLISH = "https://developers.weixin.qq.com/doc/service/api/public/api_freepublish_submit"
_WX_MATERIAL = "https://developers.weixin.qq.com/doc/service/api/material/permanent/api_addmaterial"
_WX_SENDALL = "https://developers.weixin.qq.com/doc/service/api/notify/message/api_sendall"
_WECHAT_MP: dict[str, Any] = {
    "name": "微信公众号", "auto_capable": True,
    "checks": [
        # draft/add：title「是」必填
        _c("need_text", part="title", hard=True, src=_WX_DRAFT),
        # 草稿箱接口 draft/add："标题，总长度不超过32个字。"（后台帮助另写 64 字 / 64 字节=32 汉字，取 32）
        _c("text_max", n=32, part="title", count="chars", hard=True, src=_WX_DRAFT),
        # 图片消息："图片数量最多为20张，首张图片即为封面图"
        _c("photo_max", n=20, hard=True, src=_WX_DRAFT),
        # 自动发布只有两条路：图片消息（article_type newspic·image_info 必填）/ 视频群发（mpvideo）——不能只有文字、不能图视频混发
        _c("need_media", hard=True, src=_WX_DRAFT, auto_only=True),
        _c("no_mixed", hard=True, src=_WX_SENDALL, auto_only=True),
        _c("video_max", n=1, hard=True, src=_WX_SENDALL, auto_only=True),
        # 永久素材："视频（video）：10MB，支持MP4格式"
        _c("video_format", fmt=("mp4",), hard=True, src=_WX_MATERIAL, auto_only=True),
        _c("video_max_mb", n=10, hard=True, src=_WX_MATERIAL, auto_only=True),
        _fps("wechat_mp", src=_WX_VIDEO),        # 帮助中心只写时长与 1080p、没写帧率：两端【推断】→ 只建议（数值取自 PLATFORM_FPS）
    ],
    "tips": [
        "摘要不超过 120 字，不填时默认取正文前 54 字",               # draft/add digest 字段说明
        "视频要先传到素材库：1 秒～30 分钟，最高 1080p",               # "支持大于1秒小于30分钟以内的视频"
        # 以下两条是自动发布（客户配了公众号凭证）时的说法
        "自动发布时，图片发成「图片消息」（1～20 张图配文字，第一张是封面）",
        "视频只能用「群发给全部关注者」自动发；没打开群发时，这条视频请在公众号后台手动发",
    ],
    # 群发（sendall）：会推到关注者的消息列表；"对于认证公众号，群发接口每天可成功调用1次"、服务号用户「每月只能接收4条」；
    # 不群发 = freepublish/submit 只发布到主页、不推送。官方没有「默认群发」——默认关
    "options": [
        {"key": "mass_send", "type": "bool", "default": False, "label": "群发给全部关注者",
         "help": "打开后会推送到关注者的消息列表（订阅号每天只能群发 1 次，服务号每位关注者每月最多收 4 条）；"
                 "关闭则只发布到公众号主页、不推送。视频只能用群发方式自动发"},
    ],
}
_MOMENTS: dict[str, Any] = {
    "name": "朋友圈", "auto_capable": False,
    "checks": [
        # 微信帮助中心："单次最多可添加9张照片"
        _c("photo_max", n=9, hard=True, src=_MOMENTS_FAQ),
        # 同页："最多可输入1500个汉字左右。1个符号相当于1个汉字，2个数字/英文相当于1个汉字"（「左右」→ 只当建议）
        _c("text_max", n=1500, part="caption", count="half_ascii", hard=False, src=_MOMENTS_FAQ),
        # 5 分钟：微信官方公众号 2025-03 发文（原文打不开，只有媒体转述）→ 只当建议
        _c("video_max_s", n=300, hard=False, src=_MOMENTS_VIDEO),
        _fps("moments", src=_MOMENTS_FAQ),       # 帮助中心没写帧率：两端【推断】→ 只建议（数值取自 PLATFORM_FPS）
    ],
    "tips": [
        "从相册选素材包里的图片或视频，文字从 caption.txt 复制",
    ],
}

# ── 国内平台接入（调研报告第九节 + 附录 P6·数值逐条回官方原文）──
# B站开放平台（视频稿件投递·文档经官方文档接口读到 markdown 原文）
_BL_INIT = "https://open.bilibili.com/doc/4/0c532c6a-e6fb-0aff-8021-905ae2409095"
_BL_SUBMIT = "https://open.bilibili.com/doc/4/f7fc57dd-55a1-5cb1-cba4-61fb2994bf0f"
_BL_COVER = "https://open.bilibili.com/doc/4/8243399e-50e3-4058-7f01-1ebe4c632cf8"
_BILIBILI: dict[str, Any] = {
    "name": "B站", "auto_capable": True,
    "checks": [
        # 「视频稿件投递」只收视频文件（init 的 name 要带视频扩展名）；一次投稿 = 一个 upload_token = 一个视频（单 P）
        _c("video_only", hard=True, src=_BL_INIT),
        _c("video_max", n=1, hard=True, src=_BL_SUBMIT),
        # add-by-utoken：title「稿件标题，长度小于80，短时间内标题不能相同」（必传）→ 最多 79
        _c("need_text", part="title", hard=True, src=_BL_SUBMIT),
        _c("text_max", n=79, part="title", count="chars", hard=True, src=_BL_SUBMIT),
        # desc「视频描述，长度小于250」→ 最多 249（话题单独走 tag 字段·不算进简介）
        _c("text_max", n=249, part="body", count="chars", hard=True, src=_BL_SUBMIT),
        # tag 必传：「视频标签，多个标签用英文逗号分隔，总长度小于200」
        _c("tags_min", n=1, hard=True, src=_BL_SUBMIT),
        _c("tags_chars", n=199, hard=True, src=_BL_SUBMIT),
        # 文件上传预处理：「文件大小限制为 4GB」「视频时长小于 5 小时」
        _c("video_max_mb", n=4096, hard=True, src=_BL_INIT),
        _c("video_max_s", n=18000, hard=True, src=_BL_INIT),
        _fps("bilibili"),                                                 # 同页「视频帧率最大支持 120fps」（数值取自 PLATFORM_FPS）
    ],
    "tips": [
        "投稿后进入 B站审核，审核通过后才对外公开",                         # 「稿件提交之后会存在审核过程，期间不对外开放」
        # 「分区和自制/转载由人选」不进提示：连了 B站时投稿设置块自己会说；没连时在 B站 App 里选（提示里写反而误导）
        "B站接口没有定时发布、AI 生成声明和商业推广声明：需要时请在 B站创作中心补充",   # add-by-utoken 字段表里没有这些
        "非正式会员每天最多投 5 个稿件（在 B站答题转为正式会员可解除）",            # 同页原文
        "封面用成片封面（JPG 或 PNG，至少 960×600，不超过 5MB）",                 # _BL_COVER
    ],
    # 每帖设置（分区 tid / 自制或转载 copyright / 转载来源 source / 禁止转载 no_reprint）形状与校验在
    # content_store.norm_bilibili_opts，界面在前端 B站 组件（分区要现查·无默认值）
}
# 快手开放平台（内容管理·创建视频：start_upload → 上传 → photo/publish）
_KS_PUBLISH = "https://open.kuaishou.com/platform/openApi?group=GROUP_OPEN_PLATFORM&menu=20"
_KS_FAQ = "https://open.kuaishou.com/platform/openApi?group=GROUP_OPEN_PLATFORM&menu=40"
_KUAISHOU: dict[str, Any] = {
    "name": "快手", "auto_capable": True,
    "checks": [
        # 「创建一个视频需要执行 发起上传、上传视频、发布视频 三个步骤」——发布接口只发视频，一次一个
        _c("video_only", hard=True, src=_KS_PUBLISH),
        _c("video_max", n=1, hard=True, src=_KS_PUBLISH),
        # photo/publish：caption「标题」必填（这里发的是 标题 + 正文 + 话题 一段）
        _c("need_text", part="caption", hard=True, src=_KS_PUBLISH),
        _fps("kuaishou"),         # 官方只写「可支持 60 帧上传」：两端【推断】→ 只建议（数值取自 PLATFORM_FPS）
    ],
    "tips": [
        "快手官方文档没有写标题字数，也没有写视频格式、时长和大小上限：建议竖版 1080×1920 的 MP4",
        "快手说明「用户被封禁通常是因为发布非原创视频」：请只发本企业原创的内容",   # _KS_FAQ / 创建视频·常见问题
        "封面用成片封面；没有封面时取视频第一帧",                                   # photo/publish：cover 必填（<10MB）
    ],
}
# 微信视频号：没有给企业的发布接口（视频号助手开放给第三方的权限集只有留资/直播数据/达人数据/橱窗）→ 永远手动（素材包）。
# 规格取视频号助手发表页的官方前端校验文字（帮助中心页 2024-04 口径数字不一致·以前端为准）
_CH_HELPER = "https://channels.weixin.qq.com/platform/post/create"
_WECHAT_CHANNELS: dict[str, Any] = {
    "name": "视频号", "auto_capable": False,
    "checks": [
        _c("video_format", fmt=("mp4",), hard=True, src=_CH_HELPER),   # 「格式为 MP4/H.264」
        _c("video_max_mb", n=4096, hard=True, src=_CH_HELPER),         # 默认 4GB
        _c("video_max_s", n=7200, hard=True, src=_CH_HELPER),          # 默认 2 小时
        _fps("wechat_channels", src=_CH_HELPER),                       # 「帧率60fps以内」（数值取自 PLATFORM_FPS）
    ],
    "tips": [
        "视频号没有给企业的发布接口：下载素材包，在视频号助手网页（channels.weixin.qq.com）或手机微信里发表",
        "建议竖版 1080×1920、30 帧、码率不超过 10Mbps；视频号不支持 HDR 视频和 GIF 图片",
        "画面比例要在 1:3 到 3:1 之间",
    ],
}
# 企业微信「客户朋友圈」（externalcontact/add_moment_task）：半自动——接口只创建发表任务，**成员在企业微信里确认后才发表**。
# 本企业已接入企业微信、并在设置里打开「用企业微信发客户朋友圈」= 自动建任务；否则成员在企业微信 App 里手动发。
_WC_MOMENT = "https://developer.work.weixin.qq.com/document/path/95094"
_WC_ATTACH = "https://developer.work.weixin.qq.com/document/path/95098"
_WECOM_MOMENTS: dict[str, Any] = {
    "name": "企业微信客户朋友圈", "auto_capable": True,
    "checks": [
        # attachments：「最多支持9个图片类型，或者1个视频，或者1个链接。类型只能三选一」
        _c("no_mixed", hard=True, src=_WC_MOMENT),
        _c("photo_max", n=9, hard=True, src=_WC_MOMENT),
        _c("video_max", n=1, hard=True, src=_WC_MOMENT),
        # text.content「最多支持传入2000个字（4000个字节）」
        _c("text_max", n=2000, part="caption", count="chars", hard=True, src=_WC_MOMENT),
        # 视频附件「最长不超过30S，最大不超过10MB」；上传附件资源「视频（video）：10MB，支持MP4格式」
        _c("video_max_s", n=30, hard=True, src=_WC_MOMENT),
        _c("video_max_mb", n=10, hard=True, src=_WC_ATTACH),
        _c("video_format", fmt=("mp4",), hard=True, src=_WC_ATTACH),
        _fps("wecom_moments", src=_WC_MOMENT),   # 官方只写 ≤30 秒 / ≤10MB / MP4、没写帧率：按 2Mbps 封顶 720p 推断 30 → 只建议（数值取自 PLATFORM_FPS）
    ],
    "tips": [
        "不是直接发出：企业微信把发表任务推给成员，成员在企业微信里确认后才发到客户朋友圈",
        "没指定发表成员和客户标签时，任务推给应用可见范围内的全部成员，客户朋友圈对他们的客户公开",
        "成员确认发表后，回到这里点「标记已发布」",
    ],
}

# 顺序 = content_store.CHANNELS（锁：两边平台集合一致）
RULES.update({"douyin": _DOUYIN, "xiaohongshu": _XIAOHONGSHU, "facebook": _FACEBOOK, "instagram": _INSTAGRAM,
              "threads": _THREADS, "tiktok": _TIKTOK, "youtube": _YOUTUBE, "wechat_mp": _WECHAT_MP, "moments": _MOMENTS,
              "bilibili": _BILIBILI, "kuaishou": _KUAISHOU, "wechat_channels": _WECHAT_CHANNELS,
              "wecom_moments": _WECOM_MOMENTS})


# ── 文字口径（与手机素材包 caption.txt、各适配器发出去的文字同一份实现）──────────────────────
def tags_text(tags: Any) -> str:
    return " ".join("#" + str(t) for t in tags or [] if str(t).strip())


def caption(draft: Mapping[str, Any]) -> str:
    """对外正文 = 标题 + 正文 + 话题（空的段落跳过·段落之间空一行）。"""
    parts = [str(draft.get("title") or "").strip(), str(draft.get("body") or "").strip(),
             tags_text(draft.get("hashtags"))]
    return "\n\n".join(p for p in parts if p)


def part_text(draft: Mapping[str, Any], part: str) -> str:
    """caption=标题+正文+话题 / title=标题 / body=正文 / body_tags=正文+话题（TikTok 图集正文口径）。"""
    if part == "title":
        return str(draft.get("title") or "").strip()
    if part == "body":
        return str(draft.get("body") or "").strip()
    if part == "body_tags":
        return "\n\n".join(p for p in (str(draft.get("body") or "").strip(), tags_text(draft.get("hashtags"))) if p)
    return caption(draft)


def threads_len(text: str) -> int:
    """Threads 字数：普通字符 1 个算 1；表情按 UTF-8 字节数算（官方口径）。"""
    n = 0
    for ch in text or "":
        cp = ord(ch)
        emoji = cp >= 0x1F000 or 0x2600 <= cp <= 0x27BF or unicodedata.category(ch) == "So"
        n += len(ch.encode("utf-8")) if emoji else 1
    return n


def utf16_len(text: str) -> int:
    """TikTok 字数口径：UTF-16 编码单元（表情等占 2）。"""
    return len((text or "").encode("utf-16-le")) // 2


def half_ascii_len(text: str) -> int:
    """国内 App 常见口径（小红书标题 / 朋友圈）：汉字等算 1 个字，2 个英文/数字算 1 个字（向上取整）。"""
    units = sum(1 if ord(ch) < 128 else 2 for ch in text or "")
    return (units + 1) // 2


def utf8_len(text: str) -> int:
    """YouTube 描述口径：UTF-8 字节数（官方「maximum length of 5000 bytes」）。"""
    return len((text or "").encode("utf-8"))


def youtube_tags_len(tags: Any) -> int:
    """YouTube 标签总长（官方 snippet.tags[]）：各标签字数之和 + 标签之间的逗号；带空格的标签按加了引号计（+2）。"""
    items = [str(t) for t in tags or [] if str(t).strip()]
    return sum(len(t) + (2 if " " in t else 0) for t in items) + max(0, len(items) - 1)


def has_angle(text: str) -> bool:
    return "<" in (text or "") or ">" in (text or "")


def text_len(text: str, how: str = "chars") -> int:
    if how == "utf8":
        return utf8_len(text)
    if how == "utf16":
        return utf16_len(text)
    if how == "threads":
        return threads_len(text)
    if how == "half_ascii":
        return half_ascii_len(text)
    return len(text or "")


_TAG = re.compile(r"#[^\s#]+")
_MENTION = re.compile(r"(?<![A-Za-z0-9._@])@[A-Za-z0-9._]+")
LINK_RE = re.compile(r"https?://[^\s<>\"'）)】]+")


def hashtag_count(text: str) -> int:
    """正文里的话题数（「#词」·正文里手写的也算——与 Instagram 平台计数一致）。"""
    return len(_TAG.findall(text or ""))


def mention_count(text: str) -> int:
    """正文里的 @ 提及数（@用户名·邮箱地址里的 @ 不算）。"""
    return len(_MENTION.findall(text or ""))


def link_count(text: str) -> int:
    """正文里不重复的 http(s) 链接数（Threads 官方按不重复链接计）。"""
    return len(set(LINK_RE.findall(text or "")))


# ── 草稿 → 判定用的事实（素材数量/尺寸/时长/大小/格式）───────────────────────────────────
# 短视频的宽高 / 大小 / 格式 = 这个平台真正要发的那一版成片（content_jobs.video_for：按平台各出一版时取本平台那一版·
# ffprobe 回读的真实像素）。画幅有十种 + 按原片，不再按「三种比例查表」猜横竖（4:3、2.39:1 曾被当成竖版）。


def _num(v: Any) -> float | None:
    """有效的正数 → float；没有/0/认不出 → None（判定时跳过这一项，不当成违规）。"""
    if v is None or isinstance(v, bool) or v == "":
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def fps_num(v: Any) -> float | None:
    """成片帧率（ffprobe 的「60000/1001」或数字）→ 帧/秒；没有 / 认不出 → None（这一项不判）。"""
    if isinstance(v, str) and "/" in v:
        a, _, b = v.partition("/")
        try:
            x, y = float(a), float(b)
        except ValueError:
            return None
        return x / y if x > 0 and y > 0 and math.isfinite(x / y) else None
    return _num(v)


def _ext(name: Any) -> str:
    s = str(name or "").rsplit("/", 1)[-1]
    return s.rsplit(".", 1)[-1].lower() if "." in s else ""


def _dict(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def facts(draft: Mapping[str, Any], platform: str = "") -> dict[str, Any]:
    """草稿元数据 → 判定事实。短视频 = 只算成片（没成片 = 没有素材）；图文 = 素材里的图片/视频（音频不算）。
    platform = 按哪个平台算：短视频取这个平台那一版成片的真实宽高 / 大小 / 格式（不给 = 主版本）。"""
    kind = str(draft.get("kind") or "post")
    v = _dict(draft.get("video"))
    spec = _dict(v.get("spec"))
    images: list[dict[str, Any]] = []
    videos: list[dict[str, Any]] = []
    if kind == "video":
        if v.get("mp4"):
            from poc_pharma.shared.content_jobs import video_for
            x = video_for(dict(draft), platform)
            videos.append({"w": _num(x.get("w")), "h": _num(x.get("h")), "dur": _num(v.get("duration")),
                           "size": _num(x.get("mp4_size")), "ext": _ext(x.get("mp4")), "fps": fps_num(x.get("fps"))})
    else:
        for m in draft.get("media") or []:
            if not isinstance(m, dict) or m.get("kind") not in ("image", "video"):
                continue
            item = {"w": _num(m.get("w")), "h": _num(m.get("h")), "size": _num(m.get("size")), "ext": _ext(m.get("name"))}
            if m["kind"] == "image":
                images.append(item)
            else:
                videos.append({**item, "dur": _num(m.get("dur"))})
    return {"kind": kind, "title": str(draft.get("title") or ""), "body": str(draft.get("body") or ""),
            "hashtags": [str(t) for t in draft.get("hashtags") or []], "images": images, "videos": videos,
            "end_card": bool(kind == "video" and spec.get("end_card"))}


def facts_from_items(draft: Mapping[str, Any], items: Sequence[Mapping[str, Any]], platform: str = "") -> dict[str, Any]:
    """自动发布时：按真正要发出去的文件（publish_meta.media_items·短视频 = 本平台那一版）算——文件大小/格式取真实文件。"""
    f = facts(draft, platform)
    images: list[dict[str, Any]] = []
    videos: list[dict[str, Any]] = []
    for it in items:
        p = it.get("path")
        try:
            size = _num(p.stat().st_size) if p is not None else None
        except OSError:
            size = None
        item = {"w": _num(it.get("w")), "h": _num(it.get("h")), "size": size,
                "ext": _ext(getattr(p, "name", "") or it.get("name"))}
        if it.get("kind") == "image":
            images.append(item)
        elif it.get("kind") == "video":
            vi = {**item, "dur": _num(it.get("dur"))}
            if "fps" in it:                 # 短视频成片（publish_meta.media_items 带本平台那一版的帧率）
                vi["fps"] = fps_num(it.get("fps"))
            videos.append(vi)
    return {**f, "images": images, "videos": videos}


def post_type(f: Mapping[str, Any]) -> str:
    """video / photo / mixed（图片和视频混着）/ ""（只有文字）。"""
    i, v = len(f.get("images") or []), len(f.get("videos") or [])
    return "mixed" if i and v else "video" if v else "photo" if i else ""


_WHEN: dict[str, Callable[[Mapping[str, Any]], bool]] = {
    "": lambda f: True,
    "video_post": lambda f: post_type(f) == "video",
    "photo_post": lambda f: post_type(f) == "photo",
    "single_video": lambda f: len(f.get("videos") or []) == 1 and not f.get("images"),
    "carousel": lambda f: len(f.get("images") or []) + len(f.get("videos") or []) >= 2,
}


# ── 判定（每种检查一个函数：返回 (适用吗, 通过吗, 现在多少)）──────────────────────────────
_Res = tuple[bool, bool, int | None]


def _media_n(f: Mapping[str, Any]) -> int:
    return len(f.get("images") or []) + len(f.get("videos") or [])


def _vals(f: Mapping[str, Any], what: str, key: str) -> list[float]:
    return [float(x[key]) for x in f.get(what) or [] if x.get(key)]


def _ev_text(f: Mapping[str, Any], c: Mapping[str, Any]) -> _Res:
    n = text_len(part_text(f, str(c.get("part") or "caption")), str(c.get("count") or "chars"))
    return True, n <= int(c["n"]), n


def _ev_in_text(counter: Callable[[str], int]) -> Callable[[Mapping[str, Any], Mapping[str, Any]], _Res]:
    def ev(f: Mapping[str, Any], c: Mapping[str, Any]) -> _Res:
        n = counter(part_text(f, str(c.get("part") or "caption")))
        return True, n <= int(c["n"]), n
    return ev


def _half_up(x: float) -> int:
    return int(math.floor(x + 0.5))      # 四舍五入（与前端 Math.round 一致·不用银行家舍入）


def _ev_vmin(f: Mapping[str, Any], c: Mapping[str, Any]) -> _Res:
    ds = _vals(f, "videos", "dur")
    return bool(f.get("videos")), all(d >= int(c["n"]) for d in ds), (_half_up(min(ds)) if ds else None)


def _ev_vmax(f: Mapping[str, Any], c: Mapping[str, Any]) -> _Res:
    ds = _vals(f, "videos", "dur")
    return bool(f.get("videos")), all(d <= int(c["n"]) for d in ds), (_half_up(max(ds)) if ds else None)


def _ev_vmb(f: Mapping[str, Any], c: Mapping[str, Any]) -> _Res:
    return bool(f.get("videos")), all(s <= int(c["n"]) * 1024 * 1024 for s in _vals(f, "videos", "size")), None


def _ev_vfmt(f: Mapping[str, Any], c: Mapping[str, Any]) -> _Res:
    ok = {str(x).lower() for x in c.get("fmt") or []}
    return bool(f.get("videos")), all(str(x.get("ext") or "") in ok for x in f.get("videos") or []), None


def _ev_side(f: Mapping[str, Any], c: Mapping[str, Any]) -> _Res:
    small = [x for x in f.get("images") or [] if x.get("w") and x.get("h") and min(x["w"], x["h"]) < int(c["n"])]
    return bool(f.get("images")), not small, None


def _ev_vfps(f: Mapping[str, Any], c: Mapping[str, Any]) -> _Res:
    rs = [float(x["fps"]) for x in f.get("videos") or [] if x.get("fps")]
    lo = float(c.get("lo") or 0)
    return bool(rs), all(lo - 0.001 <= r <= int(c["n"]) + 0.001 for r in rs), None


def _tags_of(f: Mapping[str, Any]) -> list[str]:
    return [str(t) for t in f.get("hashtags") or [] if str(t).strip()]


def _ev_count(what: str) -> Callable[[Mapping[str, Any], Mapping[str, Any]], _Res]:
    def ev(f: Mapping[str, Any], c: Mapping[str, Any]) -> _Res:
        n = _media_n(f) if what == "all" else len(f.get(what) or [])
        return True, n <= int(c["n"]), n
    return ev


def _ev_tags_total(f: Mapping[str, Any], c: Mapping[str, Any]) -> _Res:
    n = youtube_tags_len(f.get("hashtags"))
    return True, n <= int(c["n"]), n


_EVAL: dict[str, Callable[[Mapping[str, Any], Mapping[str, Any]], _Res]] = {
    "need_media": lambda f, c: (True, _media_n(f) >= 1, None),
    "no_mixed": lambda f, c: (True, post_type(f) != "mixed", None),
    "media_max": _ev_count("all"),
    "photo_max": _ev_count("images"),
    "video_max": _ev_count("videos"),
    "text_max": _ev_text,
    "tags_max": _ev_in_text(hashtag_count),
    "mentions_max": _ev_in_text(mention_count),
    "links_max": _ev_in_text(link_count),
    "video_min_s": _ev_vmin,
    "video_max_s": _ev_vmax,
    "video_max_mb": _ev_vmb,
    "video_format": _ev_vfmt,
    "image_min_side": _ev_side,
    "no_end_card": lambda f, c: (f.get("kind") == "video", not f.get("end_card"), None),
    # YouTube
    "need_video": lambda f, c: (True, len(f.get("videos") or []) >= 1, None),
    "need_title": lambda f, c: (True, bool(part_text(f, "title")), None),
    "no_angle": lambda f, c: (True, not (has_angle(part_text(f, "title")) or has_angle(part_text(f, "body_tags"))), None),
    "tags_total": _ev_tags_total,
    # 国内平台：必填文字 / 只收视频 / 至少 N 个话题 / 话题合计字数（B站 tag 用英文逗号拼成一个字段）
    "need_text": lambda f, c: (True, bool(part_text(f, str(c.get("part") or "caption"))), None),
    "video_only": lambda f, c: (True, bool(f.get("videos")) and not f.get("images"), None),
    "tags_min": lambda f, c: (True, len(_tags_of(f)) >= int(c["n"]), len(_tags_of(f))),
    "tags_chars": lambda f, c: (True, len(",".join(_tags_of(f))) <= int(c["n"]), len(",".join(_tags_of(f)))),
    "video_fps": _ev_vfps,
}


def evaluate(key: str, f: Mapping[str, Any]) -> list[dict[str, Any]]:
    """这条内容对某个平台逐条检查（只列适用的项·按规则表顺序）。
    每项：{i 规则表里的序号, type, ok, hard, cur 现在多少（没有=None）, kind 适配器失败类别, msg TikTok 原问题文字键}。"""
    out: list[dict[str, Any]] = []
    for i, c in enumerate(_dict(RULES.get(key)).get("checks") or []):
        if not _WHEN.get(str(c.get("when") or ""), _WHEN[""])(f):
            continue
        applies, ok, cur = _EVAL[str(c["type"])](f, c)
        if not applies:
            continue
        out.append({"i": i, "type": c["type"], "ok": bool(ok), "hard": bool(c.get("hard")), "cur": cur,
                    "kind": c.get("kind") or _KIND_OF.get(str(c["type"]), "media_invalid"), "msg": c.get("msg") or ""})
    return out


def first_block(key: str, f: Mapping[str, Any]) -> dict[str, Any] | None:
    """自动发布适配器发布前自查：第一条没通过的「官方硬性要求」（没有 → None）。只看 hard=True 的项（建议项不拦）。"""
    return next((r for r in evaluate(key, f) if r["hard"] and not r["ok"]), None)


def limit(key: str, type_: str, *, part: str = "") -> int:
    """规则表里某一项的上限数值（适配器/旧常量从这里取·一份口径）。"""
    for c in RULES[key]["checks"]:
        if c["type"] == type_ and (not part or c.get("part", "caption") == part):
            return int(c["n"])
    raise KeyError(f"{key}.{type_}")


# ── 文字 ───────────────────────────────────────────────────────────────────────
def render(tpl: str, vars_: Mapping[str, Any]) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: str(vars_[m.group(1)]) if m.group(1) in vars_ else m.group(0), tpl)


def phrase(c: Mapping[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """检查项 → (硬性说法, 建议说法, 代入值)。时长整分钟按分钟说、大小整 GB 按 GB 说（模板固定·前端照用）。"""
    t = str(c["type"])
    key = f"{t}:{c.get('part') or 'caption'}" if t in ("text_max", "need_text") else t
    if t == "text_max" and c.get("count") == "utf8":
        key += ":bytes"
    n = c.get("n")
    if t == "video_max_s" and n and int(n) >= 60 and int(n) % 60 == 0:
        key, n = "video_max_s:min", int(n) // 60
    if t == "video_max_mb" and n and int(n) >= 1024 and int(n) % 1024 == 0:
        key, n = "video_max_mb:gb", int(n) // 1024
    vars_: dict[str, Any] = {}
    if n is not None:
        vars_["n"] = int(n)
    if t == "video_format":
        vars_["x"] = " / ".join(str(x).upper() for x in c.get("fmt") or [])
    if t == "video_fps":
        if c.get("lo"):
            vars_["lo"] = int(c["lo"])
        else:
            key = "video_fps:max"
    must, advise = _TEXT[key]
    return must, advise, vars_


def _auto_capable(key: str) -> bool:
    return bool(_dict(RULES.get(key)).get("auto_capable"))


def level(key: str, c: Mapping[str, Any], auto: bool) -> str:
    """block = 会走官方接口自动发布 + 官方硬性要求（拦提交·适配器不调平台）；其余一律 warn（只提示不拦）。"""
    return "block" if auto and c.get("hard") and _auto_capable(key) else "warn"


def problem_text(key: str, c: Mapping[str, Any], lvl: str) -> str:
    must, advise, vars_ = phrase(c)
    return render(UI_TEXT["prefix"] + (must if lvl == "block" else advise), {**vars_, "p": RULES[key]["name"]})


def row_text(key: str, c: Mapping[str, Any]) -> str:
    """要求清单里那一行：官方硬性 + 能自动发布的平台 = 硬性说法；手动平台 / 建议项 = 建议口吻。"""
    must, advise, vars_ = phrase(c)
    return render(must if c.get("hard") and _auto_capable(key) else advise, vars_)


# ── 每帖设置（平台官方接口真支持的·单选/开关·只存跟默认值不同的项）──────────────────────────
def option_specs(key: str) -> list[dict[str, Any]]:
    return list(_dict(RULES.get(key)).get("options") or [])


def setting_spec(key: str, name: str) -> dict[str, Any]:
    """专用组件平台（YouTube）某一项每帖设置的定义（取值/默认值/是否必选只在规则表写一次）。"""
    for o in _dict(RULES.get(key)).get("settings") or []:
        if o.get("key") == name:
            return dict(o)
    raise KeyError(f"{key}.{name}")


def setting_values(key: str, name: str) -> list[str]:
    return [str(v["v"]) for v in setting_spec(key, name).get("values") or []]


def norm_options(key: str, raw: Any) -> dict[str, Any]:
    """规整某平台的每帖设置：只认登记过的键；开关→bool；单选只认登记的取值（认不出 → ValueError）；
    **跟默认值相同的项不存**（全是默认 = {}·该平台不写进 platform_opts——没改过设置的草稿指纹与以前逐字节相同）。"""
    if not isinstance(raw, dict):
        raise ValueError("options")
    out: dict[str, Any] = {}
    for o in option_specs(key):
        k = str(o["key"])
        if raw.get(k) is None:
            continue
        if o["type"] == "bool":
            v: Any = bool(raw[k])
        else:
            v = str(raw[k]).strip()
            if v not in [x["v"] for x in o.get("values") or []]:
                raise ValueError(k)
        if v != o["default"]:
            out[k] = v
    return out


def full_options(key: str, stored: Any) -> dict[str, Any] | None:
    """界面/适配器用：默认值 + 已存的（存的认不出就按默认）。这个平台没有每帖设置 → None。"""
    specs = option_specs(key)
    if not specs:
        return None
    try:
        got = norm_options(key, stored) if isinstance(stored, dict) else {}
    except ValueError:
        got = {}
    return {str(o["key"]): got.get(str(o["key"]), o["default"]) for o in specs}


def draft_options(draft: Mapping[str, Any], key: str) -> dict[str, Any]:
    """某平台这条草稿的每帖设置（默认值补齐）；平台没有设置项 → {}。"""
    return full_options(key, _dict(draft.get("platform_opts")).get(key)) or {}


# ── 草稿视图里每个平台一块 ───────────────────────────────────────────────────────────
def platform_view(draft: Mapping[str, Any], key: str, *, auto: bool, problems: Sequence[str] | None = None,
                  options: Any = None, own_options: bool = False) -> dict[str, Any]:
    """{key, name, mode: auto|manual, auto_capable, problems:[{level, text}], checks:[{i, ok, level, text, cur}], tips, options}。
    problems 给了（TikTok：沿用 publish_tiktok.option_problems 的原问题文字）就用它；否则 = 没通过的检查项。
    own_options=True：options 由调用方给（TikTok 的选项形状不同）；否则按规则表的每帖设置补齐默认值。"""
    rule = RULES[key]
    is_auto = bool(auto and rule.get("auto_capable"))
    # auto_only 的检查是「官方接口那条路」的限制：手动发（没连接 / 平台没有接口）时不列
    rows = [r for r in evaluate(key, facts(draft, key)) if is_auto or not rule["checks"][r["i"]].get("auto_only")]
    checks = [{"i": r["i"], "ok": r["ok"], "level": level(key, rule["checks"][r["i"]], is_auto),
               "text": row_text(key, rule["checks"][r["i"]]), "cur": r["cur"]} for r in rows]
    if problems is not None:
        probs = [{"level": "block" if is_auto else "warn", "text": str(p)} for p in problems]
    else:
        probs = []
        for r in rows:
            if not r["ok"]:
                c = rule["checks"][r["i"]]
                lv = level(key, c, is_auto)
                probs.append({"level": lv, "text": problem_text(key, c, lv)})
    return {"key": key, "name": rule["name"], "mode": "auto" if is_auto else "manual",
            "auto_capable": bool(rule.get("auto_capable")), "problems": probs, "checks": checks,
            "tips": list(rule.get("tips") or []),
            "options": options if own_options else full_options(key, _dict(draft.get("platform_opts")).get(key))}


def blocking_problems(draft: Mapping[str, Any], key: str) -> list[str]:
    """提交审批时（这个平台会自动发布）：官方硬性要求没满足的问题原文（人话·带平台名）。"""
    if not _auto_capable(key):
        return []
    return [problem_text(key, RULES[key]["checks"][r["i"]], "block")
            for r in evaluate(key, facts(draft, key)) if r["hard"] and not r["ok"]]


# ── 给前端的公开规则表（不含出处链接与适配器内部类别）──────────────────────────────────────
_PUBLIC_CHECK_KEYS = ("type", "hard", "n", "lo", "part", "count", "when", "fmt", "msg", "auto_only")


def public_rules() -> dict[str, Any]:
    plats = []
    for key, rule in RULES.items():
        checks = []
        for c in rule["checks"]:
            must, advise, vars_ = phrase(c)
            row = {k: c[k] for k in _PUBLIC_CHECK_KEYS if k in c}
            row.update(must=must, advise=advise, vars=vars_)
            if c["type"] in _CUR_OF:
                row["cur"] = "bytes" if c.get("count") == "utf8" else _CUR_OF[str(c["type"])]
            checks.append(row)
        plat = {"key": key, "name": rule["name"], "auto_capable": bool(rule.get("auto_capable")),
                "checks": checks, "tips": list(rule.get("tips") or []),
                "options": [dict(o) for o in rule.get("options") or []]}
        if rule.get("settings"):        # YouTube：专用组件渲染的每帖设置（只有它有·其余平台的副本逐字节不变）
            plat["settings"] = [dict(o) for o in rule["settings"]]
        plats.append(plat)
    return {"platforms": plats, "ui": dict(UI_TEXT), "cur": dict(CUR_TEXT)}


def ui_strings() -> list[str]:
    """会出现在界面上的全部固定文字（i18n 锁用）：说法 / 问题句型 / 提示 / 设置名与取值 / 块头摘要。"""
    out: list[str] = list(UI_TEXT.values()) + list(CUR_TEXT.values())
    for must, advise in _TEXT.values():
        out += [must, advise, UI_TEXT["prefix"] + must, UI_TEXT["prefix"] + advise]
    for rule in RULES.values():
        out += [str(rule["name"]), *[str(t) for t in rule.get("tips") or []]]
        for o in [*(rule.get("options") or []), *(rule.get("settings") or [])]:
            out += [str(o["label"]), *([str(o["help"])] if o.get("help") else [])]
            out += [str(v["label"]) for v in o.get("values") or []]
    return list(dict.fromkeys(s for s in out if s))


def gen_ts() -> str:
    """前端副本 frontend/src/platformRules.gen.ts 的全文（scripts/export_platform_rules.py 写盘·锁逐字节一致）。"""
    import json
    body = json.dumps(public_rules(), ensure_ascii=False, indent=1, sort_keys=False)
    return ("// GENERATED — do not edit. 来源 poc_pharma/shared/platform_rules.py（python scripts/export_platform_rules.py）\n"
            "// 各平台发布要求与每帖设置：演示 / 旧后端兜底用；真实环境以 /api/content/meta 的 rules 为准（同一份）。\n"
            f"export const PLATFORM_RULES = {body} as const;\n")
