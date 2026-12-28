"""成片画幅 / 帧率 / 输出规格 / 码率预设（专业视频全做·G3 成片引擎）。

唯一数据源（不许出现两套口径）：
- 内容中心规格规整（content_jobs.normalize_spec）只认这里登记的键与取值；
- 成片排队时「按平台各出一版 / 出一版兼容」的选路（plan_outputs）在这里算，成片模块（short_video）只管照单出片；
- 前端演示 / 旧后端兜底用的副本 frontend/src/videoPresets.gen.ts 由 public() 生成
  （python scripts/export_video_presets.py·锁逐字节一致）。

数值口径（出处查证日期均·调研报告「八」「四.5」与附录 P4/P11）：
- 平台码率「上限」= 官方硬上限（Instagram API ≤25Mbps、Threads ≤100Mbps、视频号 ≤10Mbps、B站 ≤60Mbps）；
- 「目标」= YouTube 官方推荐上传码率表（其它平台官方没给码率 → 借用 YouTube 值，标【推断】）；
- 画质优先（默认）= 恒定画质 + 峰值封顶：封顶 = 目标 × 1.5【推断·调研 4.5】且不超过平台硬上限，缓冲 = 2 × 封顶【推断·业界惯例】；
- 自动发布一律 H.264 High 8bit 4:2:0 SDR BT.709 + moov 在前 + 无 edit list + closed GOP（所有平台的交集）；
  只有 YouTube / 抖音开放 4K / HEVC 10bit / HDR（调研「三.3」「八」）。
"""
from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from fractions import Fraction
from typing import Any

# ── 画幅（宽:高）──────────────────────────────────────────────────────────
# 顺序 = 界面顺序。17:9 = DCI 4096×2160（256:135）；2.39:1 = 宽银幕（239:100）。
ASPECTS: dict[str, tuple[int, int]] = {
    "9:16": (9, 16), "4:5": (4, 5), "3:4": (3, 4), "1:1": (1, 1), "16:9": (16, 9),
    "17:9": (256, 135), "2.39:1": (239, 100), "3:2": (3, 2), "4:3": (4, 3), "6:5": (6, 5),
}
# 按平台入口：每个比例适合哪里（界面提示·中文原文，英/马在前端词典）
ASPECT_HINTS: dict[str, str] = {
    "9:16": "抖音、快手、TikTok、Reels、Shorts、视频号、小红书",
    "4:5": "Instagram / Facebook 信息流",
    "3:4": "小红书、抖音图文",
    "1:1": "朋友圈、信息流方图",
    "16:9": "YouTube、B 站、官网、公众号",
    "17:9": "电影机 DCI 4K（4096×2160）",
    "2.39:1": "宽银幕电影感",
    "3:2": "全画幅开闸",
    "4:3": "运动相机 / 无人机 4:3",
    "6:5": "变形镜头开闸",
}
# 按原片入口
SOURCE_FITS: tuple[str, ...] = ("original", "desqueeze", "scope_matte", "scope_crop")
MATTE_CONTAINERS: tuple[str, ...] = ("16:9", "9:16")
SCOPE = "2.39:1"
# 变形镜头去挤压倍率（调研「一」：Sony 1.3/1.5/1.6/2.0x、Canon 1.3/1.5/1.8/2.0x、SIRUI 1.25/1.33/1.5/1.6/1.8x……）
ANAMORPHIC: tuple[float, ...] = (1.0, 1.25, 1.33, 1.5, 1.6, 1.8, 2.0)

# ── 帧率（有理数）────────────────────────────────────────────────────────
# 低帧率 12/15/20（定格动画、延时、录屏、动图风格）+ 47.952/95.904/100/119.88/120；1001 系列（NTSC 制式·×1000/1001）分
# 子分母原样写进文件。顺序 = 老键的相对顺序不变（自动档平票时按它取·老草稿结果不变）。不做预设的：144（只有显示器刷新率
# 这么叫：没有相机按 144 录、没有平台按 144 播、剪辑软件时间线也没有这一档）、240（手机 / 运动相机的慢动作拍摄档：是「
# 素材」不是「成片」——素材进来按倍数慢放或整除降帧；平台最高播 60、常见剪辑软件时间线最高 120）。真要出这两种，用「自定
# 义」手填（1～240）。
FPS: dict[str, tuple[int, int]] = {
    "12": (12, 1), "15": (15, 1), "20": (20, 1),
    "23.976": (24000, 1001), "24": (24, 1), "25": (25, 1), "29.97": (30000, 1001), "30": (30, 1),
    "47.952": (48000, 1001), "48": (48, 1), "50": (50, 1), "59.94": (60000, 1001), "60": (60, 1),
    "95.904": (96000, 1001), "100": (100, 1), "119.88": (120000, 1001), "120": (120, 1),
}
# 界面分组（顺序 = 界面顺序·组名的中英马在前端词典）：常用 / 电影与广播 / 高帧率 / 低帧率；另有自动、跟随原片、自定义
FPS_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("common", ("24", "25", "30", "60")),
    ("cine", ("23.976", "29.97", "47.952", "48", "50", "59.94")),
    ("hfr", ("95.904", "100", "119.88", "120")),
    ("low", ("12", "15", "20")),
)
FPS_MODES: tuple[str, ...] = ("auto", "source")   # auto=跟原片同一制式的基础帧率（不自动升 60）；source=跟原片
# 自定义帧率：整数（18、72）或 1001 制式（23.98 = 24000/1001、30000/1001）；1～240 帧（含两端）。
# 只收这两种写法的原因：剪辑工程包要写时间码——SMPTE 时间码 / CMX3600 EDL / FCP7 XML 的帧率只能是整数
# （或整数 ×1000/1001 的 NTSC 制式），12.5、7.5 这类写不成标准时间码。上限 240：编码器与 MP4 都收（实测 libx264 4K240 = Level 6.1、
# libx265 4K240 = Level 6.1），再高没有相机以外的用途。
FPS_RANGE: tuple[int, int] = (1, 240)
FPS_SOURCE_MAX = 120     # 跟随原片最高出到 120（更高的高速素材按同制式整除到 ≤120·240→120、239.76→119.88）
DROP_FRAME_RATES: tuple[tuple[int, int], ...] = ((30000, 1001), (60000, 1001))   # 丢帧时间码只适用于 29.97 / 59.94
# H.264 Level 5.2 的上限（ITU-T H.264 表 A-1：MaxMBPS 2,073,600 宏块/秒、MaxFS 36,864 宏块）——超过就要 Level 6.x，
# 很多手机 / 电视的硬件解码器只到 5.1 / 5.2（4K60 = 5.2 刚好；4K120 = 6.0）。HEVC 4K120 = Level 5.2，解码面广得多。
H264_L52_MBPS = 2_073_600
H264_L52_FS = 36_864

# ── 分辨率档（短边·盒子按 16:9 / 9:16 展开，DCI 17:9 按 256:135）──────────────────────
RES: dict[str, int] = {"720p": 720, "1080p": 1080, "1440p": 1440, "2160p": 2160}
RES_LABELS: dict[str, str] = {"720p": "720p 高清", "1080p": "1080p 全高清", "1440p": "1440p（2K）",
                              "2160p": "2160p（4K）"}
DEFAULT_RES = "1080p"

CODECS: tuple[str, ...] = ("h264", "hevc")
HDR_MODES: tuple[str, ...] = ("sdr", "hlg", "pq")
QUALITY: tuple[str, ...] = ("standard", "high", "max")
RATE_MODES: tuple[str, ...] = ("auto", "quality", "bitrate")
OUTPUT_MODES: tuple[str, ...] = ("per_platform", "single")
CONFORM: tuple[str, ...] = ("auto", "off", "all")
LUT_SCOPES: tuple[str, ...] = ("log", "all")
MBPS_RANGE = (0.2, 400.0)

# YouTube 官方推荐上传码率（Mbps·「Recommended upload encoding settings」https://support.google.com/youtube/answer/1722171）
# (标准帧率 24/25/30, 高帧率 48/50/60)；4K 取官方区间上沿（35–45 / 53–68）
YT_SDR: dict[int, tuple[float, float]] = {720: (5.0, 7.5), 1080: (8.0, 12.0), 1440: (16.0, 24.0), 2160: (45.0, 68.0)}
YT_HDR: dict[int, tuple[float, float]] = {720: (6.5, 9.5), 1080: (10.0, 15.0), 1440: (20.0, 30.0), 2160: (56.0, 85.0)}
CAP_FACTOR = 1.5          # 峰值封顶 = 目标 × 1.5【推断·调研 4.5「可放到推荐的 1.5 倍」】
BUF_FACTOR = 2.0          # 缓冲 = 2 × 封顶【推断·业界惯例 1~2 倍】

_YT = "https://support.google.com/youtube/answer/1722171"
_YT_HDR = "https://support.google.com/youtube/answer/7126552"
_YT_SHORTS = "https://support.google.com/youtube/answer/12779649"
_IG = "https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media"
_FB = "https://developers.facebook.com/documentation/video-api/guides/reels-publishing"
_TH = "https://developers.facebook.com/docs/threads/overview"
_TT = "https://developers.tiktok.com/doc/content-posting-api-media-transfer-guide"
_DY = ("https://lf-fe-creator.douyinstatic.com/obj/douyn-creator-scm-cdn/douyin-creator-content-new/micro/static/"
       "js/async/6714.1b5322e6.js")
_XHS = "https://fe-static.xhscdn.com/formula-static/ugc/public/resource/js/project-publish-vue.8c29a95f.js"
_WXC = "https://res.wx.qq.com/t/wx_fed/finder/helper/finder-helper-web/res/static/js/chunk-common.7dbff146.js"
_WXC_HDR = ("https://findeross.weixin.qq.com/cgi-bin/mmfindernodelivecrmwebbroker-bin/helper-center/pages/"
            "Yhdpjlq2RIkcmnQu")
_WX_MP = "https://kf.qq.com/faq/1612213uum2I161221aU3yeq.html"
_BL = "https://open.bilibili.com/doc/4/0c532c6a-e6fb-0aff-8021-905ae2409095"
_KS = "https://open.kuaishou.com/platform/openApi?group=GROUP_OPEN_PLATFORM&menu=20"
_WC = "https://developer.work.weixin.qq.com/document/path/95094"

# ── 各平台输出预设（key = content_store.CHANNELS·锁：渠道全在表里）──────────
# max_res：这个平台最多出到哪一档（再高没有官方收益依据）；codecs：允许的编码（第一个=默认）；hdr：允许的 HDR；
# cap_mbps：官方码率硬上限（None=官方没写）；fps_min / fps_max：帧率范围（一处登记在下面的 PLATFORM_FPS·带官方原句）；audio_kbps：AAC-LC 48kHz 立体声码率；
# vertical_max_res：竖版另有上限（YouTube Shorts 最高 1080p）。
PLATFORMS: dict[str, dict[str, Any]] = {
    "tiktok": {"label": "TikTok", "aspect": "9:16", "max_res": 1080, "codecs": ("h264",), "hdr": (),
               "cap_mbps": None, "audio_kbps": 192,
               "src": _TT, "note": "1080×1920·23～60 帧·H.264（推荐）；码率官方没给，按 YouTube 1080p 推荐值【推断】"},
    "instagram": {"label": "Instagram", "aspect": "9:16", "max_res": 1080, "codecs": ("h264", "hevc"), "hdr": (),
                  "cap_mbps": 25.0, "audio_kbps": 192,
                  "src": _IG, "note": "H.264/HEVC 4:2:0·closed GOP·≤25Mbps·宽 ≤1920·moov 在前·无 edit list"},
    "facebook": {"label": "Facebook", "aspect": "9:16", "max_res": 1080, "codecs": ("h264", "hevc"), "hdr": (),
                 "cap_mbps": None, "audio_kbps": 192,
                 "src": _FB, "note": "Reels 1080×1920·24～60 固定帧率·AAC-LC 48kHz ≥128k；码率官方没给【推断】"},
    "threads": {"label": "Threads", "aspect": "9:16", "max_res": 1080, "codecs": ("h264", "hevc"), "hdr": (),
                "cap_mbps": 100.0, "audio_kbps": 192,
                "src": _TH, "note": "同 Instagram·≤100Mbps·≤5 分钟·≤1GB"},
    "douyin": {"label": "抖音", "aspect": "9:16", "max_res": 2160, "codecs": ("h264", "hevc"), "hdr": ("hlg", "pq"),
               "cap_mbps": None, "audio_kbps": 192,
               "src": _DY, "note": "竖版 1080×1920；高质量素材可上 2160×3840·2K/4K 可 60 帧；App 自动识别 HDR"},
    "xiaohongshu": {"label": "小红书", "aspect": "9:16", "max_res": 2160, "codecs": ("h264",), "hdr": (),
                    "cap_mbps": None, "audio_kbps": 192,
                    "src": _XHS, "note": "≥1080P·网页端可传 4K；编码/码率官方未写【推断 H.264】"},
    "wechat_mp": {"label": "微信公众号", "aspect": "16:9", "max_res": 1080, "codecs": ("h264",), "hdr": (),
                  "cap_mbps": None, "audio_kbps": 192,
                  "src": _WX_MP, "note": "素材库视频最高 1080p"},
    "moments": {"label": "朋友圈", "aspect": "9:16", "max_res": 1080, "codecs": ("h264",), "hdr": (),
                "cap_mbps": None, "audio_kbps": 192,
                "src": "", "note": "个人朋友圈没有官方规格，按通用 1080p H.264【推断】"},
    "youtube": {"label": "YouTube", "aspect": "16:9", "max_res": 2160, "vertical_max_res": 1080,
                "codecs": ("h264", "hevc"), "hdr": ("hlg", "pq"), "cap_mbps": None, "audio_kbps": 384,
                "src": _YT, "note": "H.264 High·2 个 B 帧·closed GOP·BT.709·faststart；HDR = PQ/HLG + BT.2020 10bit"
                                    "（10bit SDR 会被转成 8bit）；Shorts 最高 1080p"},
    "wechat_channels": {"label": "视频号", "aspect": "9:16", "max_res": 1080, "codecs": ("h264",), "hdr": (),
                        "cap_mbps": 10.0, "audio_kbps": 192,
                        "src": _WXC, "note": "MP4/H.264·≤60 帧（建议 30）·≤10Mbps（建议 6～8）·不支持 HDR"},
    # 国内平台接入后补登（与 shared/platform_rules 同一批出处）
    "bilibili": {"label": "B站", "aspect": "16:9", "max_res": 2160, "codecs": ("h264", "hevc"), "hdr": (),
                 "cap_mbps": 60.0, "audio_kbps": 192,
                 "src": _BL, "note": "开放平台「文件上传预处理」：分辨率 ≤4096×2160、峰值码率 ≤60Mbps、帧率 ≤120fps、关键帧间隔 ≤10 秒、"
                                     "≤4GB·<5 小时；编码 / HDR 没写：按 H.264/HEVC SDR【推断】"},
    "kuaishou": {"label": "快手", "aspect": "9:16", "max_res": 1080, "codecs": ("h264",), "hdr": (),
                 "cap_mbps": None, "audio_kbps": 192,
                 "src": _KS, "note": "官方没写格式 / 时长 / 大小：按竖版 1080×1920 MP4/H.264【推断】"},
    # 视频附件 ≤30 秒·≤10MB·MP4：30 秒装进 10MB → 峰值封顶 2Mbps（连音频与缓冲约 8.5MB）·720p【推断】
    "wecom_moments": {"label": "企业微信客户朋友圈", "aspect": "9:16", "max_res": 720, "codecs": ("h264",), "hdr": (),
                      "cap_mbps": 2.0, "audio_kbps": 128,
                      "src": _WC, "note": "视频 ≤30 秒·≤10MB·MP4：按 30 秒装进 10MB 反推码率封顶 2Mbps、720p【推断】"},
}
# 没选平台（或平台不在表里）时用的通用档：什么都允许、按 YouTube 推荐值
GENERIC: dict[str, Any] = {"label": "通用", "aspect": "9:16", "max_res": 2160, "codecs": ("h264", "hevc"),
                           "hdr": ("hlg", "pq"), "cap_mbps": None, "fps_min": 1, "fps_max": FPS_RANGE[1],
                           "audio_kbps": 192, "src": _YT, "note": "没选平台：按 YouTube 推荐值"}
DEFAULT_KEY = "_default"
MASTER_KEY = "_master"      # 成片原版（不归任何平台的那一版）在提示里的「平台」键
PLATFORMS["youtube"]["src_more"] = [_YT_HDR, _YT_SHORTS]
PLATFORMS["wechat_channels"]["src_more"] = [_WXC_HDR]

# ── 各平台帧率上下限（逐句回官方原文核对·查证日）───────────────
# min / max = 这个平台那一版成片的帧率范围：超上限整除降帧、低于下限每帧重复（fit_fps·只改这个平台那一版）；
# src = 帧率那句原文的出处（官方没写 = ""）；quote = 原句；inferred = 哪一端是【推断】——官方没写就按保守值：
# 下限沿用老口径 23（「自动」档按平台下限抬帧率的结果不变·有官方下限的平台是 23 / 24），上限 60（写了上限的平台
# TikTok / Instagram / Threads / Facebook / 视频号都是 60；X 与 Vimeo 也是 60）；企业微信客户朋友圈另按 30（见原句）。
# play = 官方写了「低于某分辨率最高按多少帧播放」：(最低短边, 低于它时的最高播放帧率)——只提示，不改帧率（上传收任意帧率）。
_YT_HFR = "https://support.google.com/youtube/answer/6124459"
_DY_PAGE = "https://creator.douyin.com/creator-micro/content/quality_statement"
_KS_HELP = "https://www.kuaishou.com/help/feedback/4000?categoryId=hot"
PLATFORM_FPS: dict[str, dict[str, Any]] = {
    "tiktok": {"min": 23, "max": 60, "src": _TT, "inferred": (),
               "quote": "Framerate restrictions: Minimum of 23 FPS / Maximum of 60 FPS"},
    "instagram": {"min": 23, "max": 60, "src": _IG, "inferred": (),
                  "quote": "Frame rate: 23-60 FPS.（Reels 与 Stories 两处同句）"},
    "facebook": {"min": 24, "max": 60, "src": _FB, "inferred": (),
                 "quote": "Frame Rate 24 to 60 frames per second · Fixed frame rate；错误码 1363129："
                          "Reels frame rate must be between 24 and 60 frames per second."},
    "threads": {"min": 23, "max": 60, "src": _TH, "inferred": (), "quote": "Frame Rate: 23-60 FPS"},
    "douyin": {"min": 23, "max": 60, "src": _DY_PAGE, "inferred": ("min",), "play": (1440, 30),
               "quote": "支持上传任意分辨率和帧率的视频，建议按照播放时支持的最高画质上传视频；4k 3840x2160 60帧、"
                        "2k 2560x1440 60帧、1080p 1920x1080 30帧；在抖音 APP，最高支持播放 4K分辨率、60帧视频"
                        "（原句在创作者中心前端包 " + _DY + "）"},
    "xiaohongshu": {"min": 23, "max": 60, "src": "", "inferred": ("min", "max"),
                    "quote": "官方没写帧率（发布页只有「支持 4K 视频」「建议上传1080P及以上」）"},
    "wechat_mp": {"min": 23, "max": 60, "src": "", "inferred": ("min", "max"),
                  "quote": "官方只写了大于 1 秒小于 30 分钟、最大清晰度 1080p，没写帧率（" + _WX_MP + "）"},
    "moments": {"min": 23, "max": 60, "src": "", "inferred": ("min", "max"), "quote": "个人朋友圈没有官方规格"},
    "youtube": {"min": 1, "max": 60, "src": _YT_HFR, "inferred": ("max",),
                "quote": "上传：Content should be encoded and uploaded in the same frame rate it was recorded … "
                         "(other frame rates are also acceptable)（" + _YT + "）；播放："
                         "a 1080p resolution video at 120 frames per second (FPS) will be listed as 1080p60"
                         " → 播放最高 60【推断】，超过 60 的由我们整除降帧（原文没说平台会怎么降）"},
    "wechat_channels": {"min": 23, "max": 60, "src": _WXC, "inferred": ("min",),
                        "quote": "码率10Mbps以内且原片无瑕疵，帧率60fps以内（视频号助手发表页）"},
    "bilibili": {"min": 23, "max": 120, "src": _BL, "inferred": ("min",),
                 "quote": "视频帧率最大支持 120fps（开放平台「文件上传预处理」）；官方活动「B站4K120FPS投稿权益全面开放」"},
    "kuaishou": {"min": 23, "max": 60, "src": _KS_HELP, "inferred": ("min", "max"),
                 "quote": "快手支持在电脑端无压缩上传视频，并且可支持60帧每秒的视频上传（写的是「支持」，没说是上限）"},
    "wecom_moments": {"min": 23, "max": 30, "src": "", "inferred": ("min", "max"),
                      "quote": "官方只写视频 ≤30 秒、≤10MB、MP4（" + _WC + "）：按 2Mbps 封顶的 720p 出，"
                               "60 帧会让每帧码率减半 → 30【推断】"},
}
for _k, _v in PLATFORM_FPS.items():
    PLATFORMS[_k].update(fps_min=_v["min"], fps_max=_v["max"], fps_src=_v["src"], fps_inferred=bool(_v["inferred"]))
    if _v.get("play"):
        PLATFORMS[_k]["fps_play"] = list(_v["play"])


class PresetError(ValueError):
    """规格取值不在预设里（message 是给人看的话）。"""


# ── 比例 / 尺寸 ─────────────────────────────────────────────────────────
_RATIO_RE = re.compile(r"^(\d{1,5}(?:\.\d{1,3})?):(\d{1,5}(?:\.\d{1,3})?)$")


def ratio_of(aspect: Any) -> Fraction | None:
    """画幅键 → 宽/高（Fraction）。预设键或「W:H」（宽高比在 1:4～4:1 之间）。认不出 → None。"""
    s = str(aspect or "").strip()
    if s in ASPECTS:
        w, h = ASPECTS[s]
        return Fraction(w, h)
    m = _RATIO_RE.match(s)
    if not m:
        return None
    try:
        r = Fraction(m.group(1)) / Fraction(m.group(2))
    except (ZeroDivisionError, ValueError):
        return None
    if not (Fraction(1, 4) <= r <= Fraction(4, 1)):
        return None
    return r


def frame_size(ratio: Fraction | float, box_short: int) -> tuple[int, int]:
    """比例 + 档位短边 → 成片宽高（偶数）。盒子 = 16:9（竖版 9:16）；比 16:9 宽一点的（17:9 DCI）按 DCI 宽度给，
    更宽的（2.39:1）按 16:9 宽度给、高度缩。例：1080 档 9:16=1080×1920、4:5=1080×1350、17:9=2048×1080、
    2.39:1=1920×804、4:3=1440×1080；2160 档 16:9=3840×2160、17:9=4096×2160。"""
    r = Fraction(ratio) if not isinstance(ratio, Fraction) else ratio
    if r <= 0:
        raise PresetError("画面比例不在可选范围内")
    s = Fraction(int(box_short))
    rl = r if r >= 1 else 1 / r
    wide = rl if Fraction(16, 9) <= rl <= Fraction(256, 135) else Fraction(16, 9)
    bw, bh = (s * wide, s) if r >= 1 else (s, s * wide)
    if bw / bh > r:
        h = bh
        w = h * r
    else:
        w = bw
        h = w / r
    return max(2, int(round(float(w) / 2)) * 2), max(2, int(round(float(h) / 2)) * 2)


def snap_aspect(r: float, tol: float = 0.02) -> str:
    """原片比例 → 最接近的预设键（相差 tol 以内）；否则写成「W:H」（宽高各取三位小数内的最简分数）。"""
    if not (r > 0 and math.isfinite(r)):
        return "9:16"
    best = min(ASPECTS, key=lambda k: abs(float(Fraction(*ASPECTS[k])) - r) / r)
    if abs(float(Fraction(*ASPECTS[best])) - r) / r <= tol:
        return best
    f = Fraction(r).limit_denominator(100)
    return f"{f.numerator}:{f.denominator}"


# ── 帧率 ────────────────────────────────────────────────────────────────
FPS_BAD = "帧率不在可选范围内"
FPS_BAD_FORM = "自定义帧率只能是整数（如 18）或 1001 制式（如 23.976、30000/1001）"
FPS_BAD_RANGE = "帧率要在 1～240 帧之间"
_PRESET_OF: dict[Fraction, str] = {Fraction(n, d): k for k, (n, d) in FPS.items()}
_NTSC = Fraction(1001, 1000)
_DEC_RE = re.compile(r"^\d{1,3}(?:\.\d{1,4})?$")
_INT_TOL = Fraction(15, 10000)       # 小数写法离整数 ≤0.0015 → 当整数（29.999 → 30）
_NTSC_TOL = Fraction(6, 1000)        # 小数写法离 1001 制式 <0.006 → 当 1001 制式（23.98 → 24000/1001、119.88 → 120000/1001）


def _valid_form(f: Fraction) -> bool:
    """整数，或整数 ×1000/1001（NTSC 制式）。"""
    return f.denominator == 1 or (f * _NTSC).denominator == 1


def fps_value(v: Any) -> Fraction:
    """帧率的任意写法 → 有理数（校验过的）。收：预设键（"29.97"）/ 整数 / 小数（"23.98"、29.97）/「30000/1001」/
    [30000, 1001]。小数离 1001 制式很近（<0.006）就当 1001 制式（23.98 = 24000/1001——剪辑行业的叫法）；
    分数写法按原值、不近似。只收整数或 1001 制式、1～240 帧；不合格 → PresetError（人话）。"""
    if isinstance(v, bool) or v is None:
        raise PresetError(FPS_BAD)
    if isinstance(v, str) and v.strip() in FPS:
        return Fraction(*FPS[v.strip()])
    exact = True
    try:
        if isinstance(v, (list, tuple)):
            if len(v) != 2 or not all(isinstance(x, int) and not isinstance(x, bool) for x in v):
                raise PresetError(FPS_BAD)
            f = Fraction(int(v[0]), int(v[1]))
        elif isinstance(v, int):
            f = Fraction(v)
        elif isinstance(v, float):
            if not math.isfinite(v):
                raise PresetError(FPS_BAD)
            f, exact = Fraction(v).limit_denominator(10000), False
        elif isinstance(v, str) and "/" in v:
            a, b = (x.strip() for x in v.split("/", 1))
            if not (a.isdigit() and b.isdigit() and len(a) <= 7 and len(b) <= 7):
                raise PresetError(FPS_BAD)
            f = Fraction(int(a), int(b))
        elif isinstance(v, str) and _DEC_RE.fullmatch(v.strip()):
            f, exact = Fraction(v.strip()), False
        else:
            raise PresetError(FPS_BAD)
    except (TypeError, ValueError, ZeroDivisionError):
        raise PresetError(FPS_BAD) from None
    if f <= 0:
        raise PresetError(FPS_BAD)
    if not exact and f.denominator != 1:
        n = round(f)
        m = round(f * _NTSC)
        if abs(f - n) <= _INT_TOL:
            f = Fraction(n)
        elif m >= 1 and abs(f - Fraction(m * 1000, 1001)) < _NTSC_TOL:
            f = Fraction(m * 1000, 1001)
    if not _valid_form(f):
        raise PresetError(FPS_BAD_FORM)
    if not (FPS_RANGE[0] <= f <= FPS_RANGE[1]):
        raise PresetError(FPS_BAD_RANGE)
    return f


def fps_parts(f: Fraction) -> tuple[int, int]:
    """有理数帧率 → 写进文件 / 工程包的 (分子, 分母)：整数 (n, 1)；1001 制式一律 (m×1000, 1001)
    （Fraction 会把 14000/1001 约成 2000/143——工程包要靠分母 1001 认 NTSC，这里还原）。"""
    if f.denominator == 1:
        return f.numerator, 1
    m = f * _NTSC
    if m.denominator == 1:
        return int(m) * 1000, 1001
    return f.numerator, f.denominator


def fps_key(f: Fraction) -> str:
    """有理数 → 存库 / 界面用的键：预设键（"119.88"）；其它整数 "18"；其它 1001 制式 "18000/1001"。"""
    if f in _PRESET_OF:
        return _PRESET_OF[f]
    n, d = fps_parts(f)
    return str(n) if d == 1 else f"{n}/{d}"


def fps_label(key: str) -> str:
    """界面上的帧率数字：预设键原样；自定义 1001 制式 → 三位小数（18000/1001 → 17.982）。"""
    if key in FPS:
        return key
    f = fps_value(key)
    return str(f.numerator) if f.denominator == 1 else f"{float(f):.3f}".rstrip("0").rstrip(".")


def fps_fraction(key: str) -> Fraction:
    """预设键或自定义键 → 有理数。"""
    if key in FPS:
        n, d = FPS[key]
        return Fraction(n, d)
    return fps_value(key)


def parse_fps(v: Any) -> str:
    """帧率取值 → 键（预设键 "29.97" / 自定义 "18"、"18000/1001"）。接受 int/float/小数/「30000/1001」/[30000, 1001]/键。
    不合格 → PresetError（人话）。"""
    return fps_key(fps_value(v))


def drop_frame_ok(num: int, den: int) -> bool:
    """丢帧时间码（DF）只适用于 29.97 与 59.94（SMPTE 12M）——23.976、47.952、119.88 等一律非丢帧。"""
    f = Fraction(int(num), int(den))
    return any(f == Fraction(a, b) for a, b in DROP_FRAME_RATES)


def _near_form(f: float, tol: float = 0.002) -> Fraction | None:
    """素材的实测帧率（ffprobe 给的是精确有理数的浮点）→ 贴着的整数或 1001 制式；都不贴 → None。"""
    if not (f > 0 and math.isfinite(f)):
        return None
    n = round(f)
    if n >= 1 and abs(f - n) <= tol:
        return Fraction(n)
    m = round(f * 1.001)
    if m >= 1 and abs(f - m * 1000 / 1001) <= tol:
        return Fraction(m * 1000, 1001)
    return None


def snap_fps(f: float) -> str:
    """任意帧率 → 跟随原片的键：贴着预设就取预设，贴着整数 / 1001 制式（18、17.982）就原样跟；
    超过 120 的高速素材按同制式整除到 ≤120 的最高帧率（240→120、239.76→119.88）；都不贴（可变帧率的平均值）→ 最接近的预设。"""
    if not (f > 0 and math.isfinite(f)):
        return "30"
    near = _near_form(f)
    if f > FPS_SOURCE_MAX + 0.5:
        if near is None:
            return family_fps(f)
        down = fit_fps(near, 1, FPS_SOURCE_MAX)
        return fps_key(down) if down <= FPS_SOURCE_MAX else family_fps(f)
    if near is not None and FPS_RANGE[0] <= near <= FPS_RANGE[1]:
        return fps_key(near)
    return min(FPS, key=lambda k: abs(FPS[k][0] / FPS[k][1] - f))


def fps_window(platform: str) -> tuple[float, float]:
    """平台的帧率范围（官方下限 fps_min ～ 上限 fps_max）；没选平台 = 1～240。"""
    pr = platform_preset(platform)
    return float(pr.get("fps_min") or FPS_RANGE[0]), float(pr.get("fps_max") or FPS_RANGE[1])


def fit_fps(f: Fraction, lo: float, hi: float) -> Fraction:
    """成片帧率放进平台范围（只改这个平台那一版·别的平台不动）：
    - 在范围内 → 原样；
    - 超上限 → 整除降帧（每 k 帧留 1 帧·不补帧不插帧）到范围内最高的：119.88→59.94、120→60、100→50、95.904→47.952、240→60；
    - 低于下限 → 每帧重复 k 次（画面与时长不变）到范围内最低的：12→24、15→30、23.976→47.952（Facebook 24～60）；
    同一方向里优先标准预设（平台转码对标准帧率最稳【推断】·72→24 而不是 36、20→60 而不是 40），没有预设才取别的整数 / 1001 制式；
    一个整除 / 整倍都没有（如自定义 61 帧进 23～60）→ 范围内最接近的预设（非整倍换算）。范围本身不成立（下限 > 上限）→ 原样。"""
    if lo > hi or lo <= f <= hi:
        return f
    if f > hi:
        cands = [f / k for k in range(2, 241) if lo <= f / k <= hi]
    else:
        cands = [f * k for k in range(2, 241) if lo <= f * k <= hi]
    cands = [c for c in cands if _valid_form(c)]
    pick = max if f > hi else min
    pre = [c for c in cands if c in _PRESET_OF]
    if pre or cands:
        return pick(pre or cands)
    inside = [Fraction(n, d) for n, d in FPS.values() if lo <= Fraction(n, d) <= hi]
    return min(inside, key=lambda c: (abs(c - f), c)) if inside else f


def family_fps(f: float) -> str:
    """原片帧率 → 同一制式的基础帧率（自动档：不跨制式、不自动升 60——避免抽帧/补帧与成本翻倍）。
    23.976→23.976、24/48→24、25/50/100→25、29.97/59.94/119.88→29.97、30/60/120/240→30。"""
    if not (f > 0 and math.isfinite(f)):
        return "30"
    film = ((24000 / 1001, "23.976"), (24.0, "24"))
    tv = ((30000 / 1001, "29.97"), (30.0, "30"), (25.0, "25"))
    # 先认 1 倍、2 倍；更高倍数（手机 120/240 慢动作）优先按 30 / 25 制式认（120 既是 24×5 也是 30×4）
    for mul, bases in ((1, (*film, *tv)), (2, (*film, *tv)), (4, (*tv, *film)), (5, (*tv, *film)),
                       (8, (*tv, *film)), (10, (*tv, *film))):
        for base, key in bases:
            if abs(f - base * mul) < 0.012 * mul:
                return key
    return "30"


def auto_fps(rates: Iterable[tuple[float, float]], *, mode: str = "auto", fps_min: float = 0.0) -> str:
    """按视频镜头（帧率, 时长权重）定成片帧率。没有视频 → 30。mode=auto 取同制式基础帧率；source 跟原片（≤120·见 snap_fps）。
    fps_min：平台最低帧率（Facebook 24）——算出来低于它就升到 24（成片模块直接收 auto/source 时的老口径；
    内容中心的「跟随原片」成片前先按素材算好帧率、再按各平台范围各出一版，不走这一步）。"""
    acc: dict[str, float] = {}
    for f, wgt in rates:
        if not (f and f > 0):
            continue
        k = snap_fps(f) if mode == "source" else family_fps(f)
        acc[k] = acc.get(k, 0.0) + max(0.001, float(wgt or 0))
    order = {k: i for i, k in enumerate(FPS)}
    key = max(acc, key=lambda k: (acc[k], -order.get(k, len(FPS)))) if acc else "30"
    if fps_min and fps_fraction(key) < fps_min:
        key = "24" if fps_min <= 24 else "30"
    return key


# ── 码率 ────────────────────────────────────────────────────────────────
def res_class(short: int) -> int:
    """短边像素 → 最近的码率表档（720/1080/1440/2160）。"""
    return min(YT_SDR, key=lambda c: abs(c - int(short)))


def target_mbps(short: int, fps: float | Fraction, hdr: bool) -> float:
    """YouTube 官方推荐上传码率（按档位、帧率高低、SDR/HDR）。官方表只到 60 帧：高于 60 帧按帧数线性外推
    （1080p 120 帧 = 12 × 2 = 24 Mbps【推断】），外推最多到 120 帧那一档（再高也按 120 帧算·峰值与缓冲不超过成片模块的上限）。
    外推用有理数算、两位小数四舍五入（前端 videoPlan.ts 用整数做同一算法·逐条对拍不差一分）。"""
    std, high = (YT_HDR if hdr else YT_SDR)[res_class(short)]
    if fps > 60.5:
        f = min(Fraction(fps).limit_denominator(1001) if isinstance(fps, float) else Fraction(fps), Fraction(120))
        cents = Fraction(round(high * 10), 10) * f / 60 * 100
        return int(math.floor(cents + Fraction(1, 2))) / 100
    return high if fps >= 47 else std


def cap_of(tgt: float) -> float:
    """峰值封顶 = 目标 × CAP_FACTOR，按分（两位小数）四舍五入、整数算（外推出来的 11.99 × 1.5 = 17.985 → 17.99·前端同算法）。
    老的目标值（8、12、7.5、68 …）× 1.5 本来就是整分，结果与以前一样。"""
    c = Fraction(round(tgt * 100)) * Fraction(str(CAP_FACTOR))
    return int(math.floor(c + Fraction(1, 2))) / 100


def platform_preset(p: str) -> dict[str, Any]:
    return PLATFORMS.get(p) or GENERIC


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


# ── 存库规格规整（content_jobs.normalize_spec 调·只存跟默认值不同的项）──────────────────────
def normalize(raw: Mapping[str, Any], base: Mapping[str, Any]) -> dict[str, Any]:
    """前端/Agent 给的成片输出相关键 → 存库形状。raw 里有就用 raw，否则沿用 base（库里的旧规格）。
    返回只含「跟默认值不同」的键（没改过设置的草稿规格与以前逐字节相同）；取值不在预设里 → PresetError（人话）。
    不管 aspect / fps 两个老键（content_jobs 照旧存）——那两个的校验也走这里的 check_aspect / check_fps。"""
    def pick(k: str) -> Any:
        return raw[k] if k in raw else base.get(k)

    out: dict[str, Any] = {}
    fm = pick("frame_mode")
    if fm not in (None, "", "platform"):
        if fm != "source":
            raise PresetError("画幅入口只能是按平台或按原片")
        out["frame_mode"] = "source"
        sf = pick("source_fit") or "original"
        if sf not in SOURCE_FITS:
            raise PresetError("按原片的画幅选项不在可选范围内")
        if sf != "original":
            out["source_fit"] = sf
        if sf == "scope_matte":
            mc = pick("matte_in") or "16:9"
            if mc not in MATTE_CONTAINERS:
                raise PresetError("加黑边的外框只能是 16:9 或 9:16")
            if mc != "16:9":
                out["matte_in"] = mc
    res = pick("res")
    if res not in (None, "", DEFAULT_RES, "auto"):
        if res not in RES:
            raise PresetError("分辨率不在可选范围内")
        out["res"] = res
    codec = pick("codec")
    if codec not in (None, "", "h264", "auto"):
        if codec not in CODECS:
            raise PresetError("编码只能选 H.264 或 HEVC（H.265）")
        out["codec"] = codec
    hdr = pick("hdr")
    if hdr not in (None, "", "sdr"):
        if hdr not in HDR_MODES:
            raise PresetError("HDR 只能选 HLG 或 PQ")
        out["hdr"] = hdr
    bd = pick("bit_depth")
    if bd not in (None, "", 8, "8"):
        if str(bd) != "10":
            raise PresetError("位深只能是 8bit 或 10bit")
        out["bit_depth"] = 10
    if out.get("hdr"):                       # HDR 只能 HEVC 10bit（YouTube 官方：PQ/HLG + BT.2020 + 10bit）
        out["codec"], out["bit_depth"] = "hevc", 10
    if out.get("bit_depth") == 10:           # 10bit 只走 HEVC（H.264 High10 平台普遍不收）
        out["codec"] = "hevc"
    rate = pick("rate")
    if isinstance(rate, Mapping) and rate.get("mode") not in (None, "", "auto"):
        mode = rate.get("mode")
        r: dict[str, Any] = {"mode": mode}
        if mode == "quality":
            q = rate.get("quality") or "high"
            if q not in QUALITY:
                raise PresetError("画质档只能是标准、高或极高")
            r["quality"] = q
        elif mode == "bitrate":
            mb = _num(rate.get("mbps"))
            if mb is None or not (MBPS_RANGE[0] <= mb <= MBPS_RANGE[1]):
                raise PresetError("码率要在 {a}～{b} Mbps 之间".replace("{a}", str(MBPS_RANGE[0]))
                                  .replace("{b}", str(int(MBPS_RANGE[1]))))
            r["mbps"] = round(mb, 2)
        else:
            raise PresetError("码率方式只能是自动、画质优先或指定码率")
        mx = _num(rate.get("max_mbps"))
        if rate.get("max_mbps") not in (None, ""):
            if mx is None or not (MBPS_RANGE[0] <= mx <= MBPS_RANGE[1]):
                raise PresetError("码率要在 {a}～{b} Mbps 之间".replace("{a}", str(MBPS_RANGE[0]))
                                  .replace("{b}", str(int(MBPS_RANGE[1]))))
            r["max_mbps"] = round(mx, 2)
            if mode == "bitrate" and r["max_mbps"] < r["mbps"]:
                r["max_mbps"] = r["mbps"]
        out["rate"] = r
    elif rate not in (None, "", {}) and not isinstance(rate, Mapping):
        raise PresetError("码率方式只能是自动、画质优先或指定码率")
    om = pick("outputs")
    if om not in (None, "", "per_platform"):
        if om not in OUTPUT_MODES:
            raise PresetError("出片方式只能是各平台各出一版或出一版兼容")
        out["outputs"] = om
    an = pick("anamorphic")
    if an not in (None, "", 1, 1.0, "1"):
        f = _num(an)
        k = next((x for x in ANAMORPHIC if f is not None and abs(x - f) < 0.005), None)
        if k is None:
            raise PresetError("变形倍率不在可选范围内")
        if k != 1.0:
            out["anamorphic"] = k
    cf = pick("conform")
    if cf not in (None, "", "auto"):
        if cf not in CONFORM:
            raise PresetError("慢动作设置不在可选范围内")
        out["conform"] = cf
    ls = pick("lut_scope")
    if ls not in (None, "", "log"):
        if ls not in LUT_SCOPES:
            raise PresetError("LUT 只能套在疑似 Log 的素材或全部视频上")
        out["lut_scope"] = ls
    return out


def check_aspect(v: Any) -> str:
    s = str(v or "9:16")
    if s not in ASPECTS:
        raise PresetError("画面比例不在可选范围内")
    return s


def check_fps(v: Any) -> int | str:
    """存库帧率：整数帧率一律存整数（老草稿的 30 照旧是 30·规格指纹不变；自定义 18 也存 18），
    1001 制式存键（预设 "29.97" / 自定义 "18000/1001"），另有 auto / source。不合格 → PresetError（人话）。"""
    if v in (None, ""):
        return "auto"
    if isinstance(v, str) and v in FPS_MODES:
        return v
    f = fps_value(v)
    return f.numerator if f.denominator == 1 else fps_key(f)


# ── 选路：一条草稿 → 几次合成、每次几路编码、每个平台拿哪一路 ──────────────────────────
def _domain(codec: str, bit_depth: int, hdr: str) -> tuple[int, str]:
    return (10 if (hdr != "sdr" or bit_depth == 10) else 8), hdr


def _mb_count(w: int, h: int) -> int:
    return -(-int(w) // 16) * -(-int(h) // 16)


def h264_level6(w: int, h: int, fps: float) -> bool:
    """H.264 这个尺寸 + 帧率超出 Level 5.2（宏块速率 / 帧大小）→ 要 Level 6.x（4K 超过 60 帧就是）。"""
    mbs = _mb_count(w, h)
    return mbs > H264_L52_FS or mbs * float(fps) > H264_L52_MBPS + 1e-6


def plan_outputs(spec: Mapping[str, Any], channels: Sequence[str], *, fps: Any = None) -> dict[str, Any]:
    """按存库规格 + 目标平台算出要出几版、每版什么规格（成片排队和界面预览都用这一份）。

    返回 {"mode", "fps"（合成帧率键·不确定 = None）, "encodes": [{name, short_side, codec, bit_depth, hdr, fps, master,
    rate{mode,quality?,target_mbps,
    max_mbps,buf_mbps,crf?}, audio_kbps, platforms[...] }], "per_platform": {平台: 编码名}, "notes": [人话...]}。
    同一份规格的平台合用一路编码（多数情况下所有平台都是 1080p H.264 8bit → 只出一版）。

    帧率：帧率确定时（选了具体帧率，或调用方 fps= 给了「跟随原片」按素材算好的帧率），每个平台那一版按平台的帧率范围放
    （fit_fps：超上限整除降帧、低于下限每帧重复）、记在 encode["fps"]（键·帧率还不确定 = None），提示 fps_cap /fps_up—
    —只改那个平台那一版，别的平台不动；所选帧率没有任何一个平台用上（如 119.88 而勾的平台都只到 60）→ 另出一版「成片原
    版」（master=True·不归任何平台），排第一 = 主版本（下载 / 预览 / 剪辑工程包用它）。「出一版兼容」只出一个文件：按
    所有平台都收的帧率出，不另出原版。"""
    chans = [c for c in channels if c] or [DEFAULT_KEY]
    mode = spec.get("outputs") or "per_platform"
    single = mode == "single" and len(chans) > 1
    res_key = spec.get("res") or DEFAULT_RES
    want_short = RES.get(str(res_key), RES[DEFAULT_RES])
    want_codec = spec.get("codec") or "h264"
    want_hdr = spec.get("hdr") or "sdr"
    want_bd = int(spec.get("bit_depth") or 8)
    raw_rate = spec.get("rate")
    rate_in: Mapping[str, Any] = raw_rate if isinstance(raw_rate, Mapping) else {}
    ratio = ratio_of(spec.get("aspect")) or Fraction(9, 16)
    vertical = ratio < 1
    box = ratio
    if spec.get("frame_mode") == "source" and spec.get("source_fit") == "scope_matte":
        box = ratio_of(spec.get("matte_in") or "16:9") or Fraction(16, 9)    # 加黑边：编码尺寸 = 外框
    fps_hint = spec.get("fps") if fps is None else fps
    fkey: str | None = None
    if isinstance(fps_hint, (int, str)) and not isinstance(fps_hint, bool) and str(fps_hint) not in FPS_MODES:
        try:
            fkey = parse_fps(fps_hint)
        except PresetError:
            fkey = None
    f = fps_fraction(fkey) if fkey else None
    notes: list[dict[str, Any]] = []     # 结构化提示（前端按 kind 出三语句子）

    def note(kind: str, p: str, value: Any = None) -> None:
        n = {"kind": kind, "platform": p, "value": value}
        if n not in notes:
            notes.append(n)

    def play_note(p: str, short: int, g: Fraction) -> None:
        play = platform_preset(p).get("fps_play")   # 抖音：1080p 及以下最高按 30 帧播放（官方表）——只提示怎么拿到高帧率播放
        if play and short < int(play[0]) and g > play[1] + 0.5:
            note("fps_play", p, _res_name(int(play[0])))

    def one(p: str, fps_note: bool = True) -> dict[str, Any]:
        pr = platform_preset(p)
        mx = int(pr["max_res"])
        if vertical and pr.get("vertical_max_res"):
            mx = min(mx, int(pr["vertical_max_res"]))
        short = min(want_short, mx)
        if short < want_short:
            note("max_res", p, _res_name(mx))
        codec = want_codec if want_codec in pr["codecs"] else pr["codecs"][0]
        if codec != want_codec:
            note("h264_only", p)
        hdr = want_hdr if want_hdr in pr["hdr"] else "sdr"
        if hdr != want_hdr:
            note("no_hdr", p)
        bd = want_bd if codec == "hevc" else 8
        if hdr != "sdr":
            codec, bd = "hevc", 10
        fo: str | None = None
        if f is not None:
            g = fit_fps(f, *fps_window(p))
            fo = fps_key(g)
            if fps_note and g != f:
                note("fps_cap" if g < f else "fps_up", p, fo)
            if fps_note:
                play_note(p, short, g)
        return {"short_side": short, "codec": codec, "bit_depth": bd, "hdr": hdr, "fps": fo,
                "cap_mbps": pr.get("cap_mbps"), "audio_kbps": int(pr["audio_kbps"])}

    if single:
        parts = [one(p, fps_note=False) for p in chans]
        merged = {"short_side": min(x["short_side"] for x in parts),
                  "codec": "hevc" if all(x["codec"] == "hevc" for x in parts) else "h264",
                  "hdr": parts[0]["hdr"] if all(x["hdr"] == parts[0]["hdr"] for x in parts) else "sdr",
                  "cap_mbps": min((x["cap_mbps"] for x in parts if x["cap_mbps"]), default=None),
                  "audio_kbps": max(x["audio_kbps"] for x in parts), "fps": None}
        merged["bit_depth"] = 10 if merged["hdr"] != "sdr" else (
            min(x["bit_depth"] for x in parts) if merged["codec"] == "hevc" else 8)
        if merged["hdr"] != "sdr":
            merged["codec"] = "hevc"
        if f is not None:                    # 一个文件给所有平台：帧率取所有平台范围的交集
            wins = [fps_window(p) for p in chans]
            g = fit_fps(f, max(w[0] for w in wins), min(w[1] for w in wins))
            merged["fps"] = fps_key(g)
            for p, (lo, hi) in zip(chans, wins, strict=True):
                if g != f and not (lo <= f <= hi):
                    note("fps_cap" if g < f else "fps_up", p, merged["fps"])
                play_note(p, int(merged["short_side"]), g)
        wants = {p: merged for p in chans}
    else:
        wants = {p: one(p) for p in chans}

    def rate_for(short: int, fps_f: float | Fraction, hdr_on: bool, hard: Any, p: str) -> dict[str, Any]:
        tgt = target_mbps(short, fps_f, hdr_on)
        cap = cap_of(tgt)
        rmode = str(rate_in.get("mode") or "auto")
        user_max = _num(rate_in.get("max_mbps"))
        rate: dict[str, Any]
        if rmode == "bitrate":
            mb = float(_num(rate_in.get("mbps")) or tgt)
            mx = float(user_max or max(mb, round(mb * CAP_FACTOR, 2)))
            rate = {"mode": "vbr", "target_mbps": mb, "max_mbps": max(mb, mx)}
        else:
            q = str(rate_in.get("quality") or "high") if rmode == "quality" else "high"
            rate = {"mode": "crf", "quality": q, "target_mbps": tgt, "max_mbps": float(user_max or cap)}
        if hard and rate["max_mbps"] > hard:
            note("cap", p, _fmt(hard))
            rate["max_mbps"] = float(hard)
            rate["target_mbps"] = min(rate["target_mbps"], float(hard))
        rate["buf_mbps"] = round(rate["max_mbps"] * BUF_FACTOR, 2)
        return rate

    encodes: list[dict[str, Any]] = []
    per: dict[str, str] = {}
    for p in chans:
        w = wants[p]
        fps_f: float | Fraction = fps_fraction(w["fps"]) if w["fps"] else 30.0
        rate = rate_for(w["short_side"], fps_f, w["hdr"] != "sdr", w.get("cap_mbps"), p)
        enc = {"short_side": w["short_side"], "codec": w["codec"], "bit_depth": w["bit_depth"], "hdr": w["hdr"],
               "fps": w["fps"], "master": False, "rate": rate, "audio_kbps": w["audio_kbps"]}
        hit = next((e for e in encodes if all(e[k] == enc[k] for k in enc)), None)
        if hit is None:
            hit = {**enc, "name": f"e{len(encodes)}", "platforms": []}
            encodes.append(hit)
        hit["platforms"].append(p)
        per[p] = hit["name"]
    encodes.sort(key=lambda e: (e["hdr"] != "sdr", int(e["name"][1:])))
    # 主版本的帧率必须 = 合成帧率（工程包的时间线、reference.mp4 都按它）；没有（全被平台上限换算了）→ 另出成片原版。「出一
    # 版兼容」= 整条按那一个帧率合成（plan["fps"]）。
    comp = fkey if not single else wants[chans[0]]["fps"]
    if f is not None and not single:
        dom0 = _domain(encodes[0]["codec"], int(encodes[0]["bit_depth"]), encodes[0]["hdr"])
        hit_i = next((i for i, e in enumerate(encodes)
                      if e["fps"] == fkey and _domain(e["codec"], int(e["bit_depth"]), e["hdr"]) == dom0), None)
        if hit_i is None:
            b = encodes[0]                   # 成片原版
            encodes.insert(0, {"short_side": b["short_side"], "codec": b["codec"], "bit_depth": b["bit_depth"],
                               "hdr": b["hdr"], "fps": fkey, "master": True,
                               "rate": rate_for(b["short_side"], f, b["hdr"] != "sdr", None, ""),
                               "audio_kbps": b["audio_kbps"], "name": "_m", "platforms": []})
        elif hit_i:
            encodes.insert(0, encodes.pop(hit_i))
    ren = {e["name"]: f"e{i}" for i, e in enumerate(encodes)}
    for e in encodes:
        e["name"] = ren[e["name"]]
    per = {p: ren[n] for p, n in per.items()}
    for e in encodes:                         # H.264 4K 超过 60 帧 = Level 6：很多设备的硬件解码只到 5.2
        if e["codec"] == "h264" and e["fps"]:
            fw, fh = frame_size(box, int(e["short_side"]))
            if h264_level6(fw, fh, float(fps_fraction(e["fps"]))):
                note("h264_l6", e["platforms"][0] if e["platforms"] else MASTER_KEY)
    return {"mode": mode, "encodes": encodes, "per_platform": per, "notes": notes, "fps": comp}


def groups(plan: Mapping[str, Any]) -> list[list[dict[str, Any]]]:
    """编码按合成域（8bit SDR / 10bit SDR / HLG / PQ）分组：同一组共用一次画面合成，组内每路只是缩放/编码不同。"""
    out: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for e in plan.get("encodes") or []:
        out.setdefault(_domain(e["codec"], int(e["bit_depth"]), e["hdr"]), []).append(e)
    return list(out.values())


def fps_min(channels: Sequence[str]) -> float:
    return max((float(platform_preset(c).get("fps_min") or 0) for c in channels if c), default=0.0)


def _res_name(short: int) -> str:
    for k, v in RES.items():
        if v == short:
            return k
    return f"{short}p"


def _fmt(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else str(x)


# ── 对外（/api/content/meta 与前端副本）────────────────────────────────────
def public() -> dict[str, Any]:
    return {
        "aspects": [{"key": k, "w": w, "h": h, "hint": ASPECT_HINTS.get(k, "")} for k, (w, h) in ASPECTS.items()],
        "source_fits": list(SOURCE_FITS), "matte_containers": list(MATTE_CONTAINERS), "scope": SCOPE,
        "anamorphic": list(ANAMORPHIC),
        "fps": [{"key": k, "num": n, "den": d} for k, (n, d) in FPS.items()], "fps_modes": list(FPS_MODES),
        "fps_groups": [{"key": g, "keys": list(ks)} for g, ks in FPS_GROUPS], "fps_range": list(FPS_RANGE),
        "fps_source_max": FPS_SOURCE_MAX, "drop_frame": [list(x) for x in DROP_FRAME_RATES],
        "h264_l52": [H264_L52_MBPS, H264_L52_FS],
        "res": [{"key": k, "short": v, "label": RES_LABELS[k]} for k, v in RES.items()], "default_res": DEFAULT_RES,
        "codecs": list(CODECS), "hdr": list(HDR_MODES), "quality": list(QUALITY), "rate_modes": list(RATE_MODES),
        "outputs": list(OUTPUT_MODES), "conform": list(CONFORM), "lut_scopes": list(LUT_SCOPES),
        "mbps_range": list(MBPS_RANGE),
        "yt_sdr": {str(k): list(v) for k, v in YT_SDR.items()}, "yt_hdr": {str(k): list(v) for k, v in YT_HDR.items()},
        "cap_factor": CAP_FACTOR, "buf_factor": BUF_FACTOR,
        "platforms": {k: {"label": v["label"], "aspect": v["aspect"], "max_res": v["max_res"],
                          "vertical_max_res": v.get("vertical_max_res"), "codecs": list(v["codecs"]),
                          "hdr": list(v["hdr"]), "cap_mbps": v.get("cap_mbps"), "fps_min": v.get("fps_min"),
                          "fps_max": v.get("fps_max"), "audio_kbps": v["audio_kbps"], "note": v.get("note", ""),
                          "src": v.get("src", ""), "fps_src": v.get("fps_src", ""),
                          "fps_inferred": bool(v.get("fps_inferred")), "fps_play": v.get("fps_play")}
                      for k, v in {**PLATFORMS, DEFAULT_KEY: GENERIC}.items()},
    }


def gen_ts() -> str:
    """前端副本 frontend/src/videoPresets.gen.ts 的全文（scripts/export_video_presets.py 写盘·锁逐字节一致）。"""
    import json
    body = json.dumps(public(), ensure_ascii=False, indent=1, sort_keys=False)
    return ("// GENERATED — do not edit. 来源 poc_pharma/shared/video_presets.py（python scripts/export_video_presets.py）\n"
            "// 成片画幅 / 帧率 / 分辨率 / 编码 / 码率预设与各平台输出规格：前端实时预览与演示用；真实环境以 /api/content/meta 的\n"
            "// video_presets 为准（同一份）。选路纯函数在 videoPlan.ts（与后端 plan_outputs 用 node 逐条对拍）。\n"
            f"export const VIDEO_PRESETS = {body} as const;\n")
