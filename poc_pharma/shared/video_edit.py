"""对话剪辑路 A v1（专业视频·调研报告 11.3 / 十四节「对话剪辑路 A v1」）。

把「选镜头 / 改入出点 / 调顺序 / 改字幕 / 变速 / 转场 / 画幅 / 码率预设 / 帧率」做成**固定编辑操作**（OPS 枚举·不让 AI 写脚本、
不跑任何命令）：员工在对话里一句话（或在内容中心直接点改）→ 改草稿里的剪辑描述 → 先出低清草稿预览 → 员工确认后出终版。
预览和终版都走 G3 成片引擎（shared.short_video + video_presets·content_jobs 排队）。

剪辑描述 = 草稿 video.spec 本身（唯一数据源：成片引擎直接吃它，内容指纹 / 安全闸 / 「成片和规格对不上」的核对也都看它）：
  shots[]   {sid 镜头编号（稳定·界面用）, media_id, dur 成片里占几秒, start 视频从素材第几秒开始用（入点）, speed 速度,
             lines[] 这个镜头的字幕（一行一条·按镜头时长依次出现）, transition 进这个镜头的转场 dissolve|cut|fade_black,
             focus / rotate / log 原样保留}
  captions=[] · captions_auto=False · auto_captions=False（剪辑描述里的字幕不再随正文自动重排）· end_card 显式写出
  aspect / fps / res / rate / … 成片引擎的画幅与输出规格键（video_presets.normalize 规整·只存非默认项）fps 的取值与成
  片面板同一个校验（video_presets.check_fps·set_fps）：各平台那一版按 PLATFORM_FPS 换算、所选帧率没有平台能直接用时另
  出成片原版——都在成片时由 plan_outputs 算（与面板改帧率同一条路）video.edit = {v, rev 版本号（只增不减）, by, at, ops
  这一版改了什么, history[] 之前每一版的完整规格（撤回用·最多 15 版）}video.preview = {mp4, cover, duration, key 渲染
  输入指纹, rev, rendered_at}（低清草稿·不进内容指纹·不进素材包·不能发布）还没剪过的草稿（规格里镜头没有 sid）按成片时
  的同一套默认值现算一份「起始剪辑描述」给人看，第一次真改动时才写进库——只是打开看看、或改了等于没改，绝不动库（不会让
  已经做好的成片失效）。

安全边界（锁：tests/unit/test_v1020_chatedit*.py）：
- 任何改动 = 规格变 → 内容指纹变 → 状态回草稿、清安全闸报告、审批中的单自动撤回；老板之前在预览里的确认作废
  （publish_approval._verified 要求 previewed_hash == 当前指纹）；旧终版的 rendered_spec 对不上 → 安全闸 video_stale 拦。
- 镜头字幕 lines 由 publish_guard.texts_of 一行不漏地查（受管制价 / 内部用语 / 绝对化用语）；成片只烧 lines，烧进画面的字 = 安全闸看到的字。
- 终版前必须有「当前这一版」的草稿预览（渲染输入指纹对得上）且版本号与员工看过的一致——员工看过的才出终版。
- 只有能编辑这条草稿的人能改（content_store.can_edit·别人的草稿一律当不存在）；每一条读写都带企业。
- 正在等老板确认（审批中 pending）的稿子，改 / 撤回之前先问一句——不带 confirm_withdraw 的第一次调用**不写库、不撤单**，
  抛 NeedsConfirmError（409·「这条正在等老板确认，改了要重新确认，确定改吗？」）；员工确认后带 confirm_withdraw=True
  才改并撤单。改了等于没改、操作本身不合法 → 照旧（先说不合法的原因，不先问）；不在审批中的稿子一字不变（参数被忽略）。
- 草稿预览的指纹含「镜头用到的素材经识别合并后成片会用的那几项」（content_jobs.render_key 的 eff）——素材识别里改了色彩
  / 帧率意图 / 镜头（含同机型记忆）→ 预览标「已过期」、出终版前要重新预览；识别结果只经 effective_media 读。
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime
from typing import Any

from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import video_presets as vp

SCHEMA = 1
TRANSITIONS: tuple[str, ...] = tuple(cj.SHOT_TRANSITIONS)
# 固定编辑操作（AI 工具与界面共用一份；set_format 只给界面的「成片设置」面板用，AI 用 set_aspect / set_output / set_fps）
# set_fps单独一个操作、不并进 set_output：版本记录要写准「改帧率」（set_output 的名字是「改清晰度和码率」）、set_output
# 的语义与报错一字不动；帧率的取值（auto / source / 预设 / 自定义有理数）与清晰度码率的枚举是两回事。「4K 60 帧」= 同一
# 次调用里 set_output + set_fps 两项（仍是一版）。
OPS: tuple[str, ...] = ("add_shot", "remove_shot", "move_shot", "replace_media", "trim", "set_in_out",
                        "set_duration", "set_caption", "set_speed", "set_transition", "set_aspect", "set_output",
                        "set_fps", "set_format")
AI_OPS: tuple[str, ...] = tuple(o for o in OPS if o != "set_format")
MODES: tuple[str, ...] = ("preview", "final")
QUALITY: tuple[str, ...] = ("auto", *vp.QUALITY)          # auto / standard / high / max
RES: tuple[str, ...] = tuple(vp.RES)                       # 720p / 1080p / 1440p / 2160p
ASPECTS: tuple[str, ...] = (*vp.ASPECTS, "source")
MIN_DUR, MAX_DUR = 1.0, 20.0                               # 与 short_video.MIN_SHOT_SEC / MAX_SHOT_SEC 一致（锁）
SPEED_MIN, SPEED_MAX = 0.25, 4.0
MAX_SHOTS = 30                                             # 与 short_video.MAX_SHOTS 一致（锁）
MAX_OPS = 20
LINE_MAX = 120                                             # 一行字幕最多几个字（content_jobs.normalize_spec 同口径）
LINES_PER_SHOT = 20
MAX_LINES = 80
LINE_MIN_SEC = 0.5                                         # 每行字幕至少显示多久（成片引擎丢掉 <0.3 秒的字幕）
HISTORY_MAX = 15
_LEAD_FIRST, _LEAD, _TRAIL = 0.35, 0.12, 0.12              # 与 short_video 每镜字幕的前后留白一致
_FORMAT_KEYS: tuple[str, ...] = ("aspect", "frame_mode", "source_fit", "matte_in", "res", "fps", "codec", "bit_depth",
                                 "hdr", "rate", "outputs", "anamorphic", "conform", "lut", "lut_scope", "music",
                                 "end_card")
_SHOT_KEEP: tuple[str, ...] = ("focus", "rotate", "log", "speed", "start", "transition", "lines")

# 界面显示名（中文原文·英/马译文在前端 i18n 词典·test_v1020_chatedit 锁）
OP_LABELS: dict[str, str] = {
    "add_shot": "加镜头", "remove_shot": "删镜头", "move_shot": "调顺序", "replace_media": "换素材",
    "trim": "剪掉头尾", "set_in_out": "改入出点", "set_duration": "改时长", "set_caption": "改字幕",
    "set_speed": "变速", "set_transition": "改转场", "set_aspect": "改画幅", "set_output": "改清晰度和码率",
    "set_fps": "改帧率", "set_format": "改成片设置", "render_settings": "改成片设置", "remove_media": "删素材", "start": "开始剪辑",
    "undo": "撤回上一步", "revert": "回到之前的版本",
}
TRANSITION_LABELS: dict[str, str] = {"dissolve": "溶解", "cut": "硬切", "fade_black": "黑场过渡"}
QUALITY_LABELS: dict[str, str] = {"auto": "自动", "standard": "标准", "high": "高", "max": "极高", "bitrate": "指定码率"}
# 给人看的话（{n}=数字·{x}=文字·与前端 i18n 词典里的句型逐字一致）
MSG: dict[str, str] = {
    "no_ops": "没有要改的内容",
    "too_many_ops": "一次最多改 {n} 处，请分几次说",
    "bad_op": "不认识的剪辑操作",
    "need_shot": "请说是第几个镜头",
    "no_shot": "没有第 {n} 个镜头",
    "shot_gone": "第 {n} 个镜头在这次修改里已经删掉了",
    "media_missing": "素材不在这条内容里（只能用这条内容里上传的图片或视频）",
    "too_many_shots": "镜头最多 {n} 个",
    "keep_one": "至少要留一个镜头",
    "bad_to": "要放到第几个位置？只能是 1 到 {n}",
    "need_trim": "要剪掉前面几秒还是后面几秒？",
    "trim_short": "第 {n} 个镜头剪完只剩 {x} 秒，镜头最短 1 秒",
    "image_no_inout": "第 {n} 个镜头是图片，没有入点出点，可以改时长",
    "need_inout": "请给入点或出点（视频里的第几秒）",
    "bad_inout": "第 {n} 个镜头的出点要在入点之后",
    "out_too_far": "第 {n} 个镜头的视频只有 {x} 秒，出点不能超过它",
    "dur_range": "镜头时长只能是 1 到 20 秒",
    "dur_range_n": "第 {n} 个镜头会变成 {x} 秒，镜头只能是 1 到 20 秒",
    "need_text": "要把字幕改成什么？",
    "line_long": "一行字幕最多 {n} 个字，请分成几行",
    "lines_fit": "第 {n} 个镜头只有 {x} 秒，放不下这么多行字幕（每行至少 0.5 秒），请减几行或把镜头放长",
    "too_many_lines": "字幕一共最多 {n} 行",
    "image_no_speed": "第 {n} 个镜头是图片，不能变速",
    "no_video_shot": "没有视频镜头可以变速",
    "speed_range": "速度只能在 0.25 倍到 4 倍之间",
    "bad_transition": "转场只能是溶解、硬切或黑场过渡",
    "first_no_transition": "第 1 个镜头前面没有转场（开头固定从黑场淡入）",
    "bad_aspect": "画幅不在可选范围内",
    "bad_res": "清晰度只能是 720p、1080p、1440p 或 2160p",
    "bad_quality": "码率只能选自动、标准、高或极高，或者给一个指定码率",
    "need_output": "要改清晰度还是码率？",
    "need_fps": "要改成多少帧？",
    "bad_number": "数字格式不对",
    "too_long": "视频太长了，请控制在三分钟以内",
    "changed": "这条视频刚被别人改过，请刷新后再改",
    "final_running": "正在出终版，做好后再改",
    "no_undo": "没有可以撤回的修改",
    "no_such_rev": "没有找到第 {n} 版",
    "undo_media_gone": "那一版用到的素材已经删掉了，回不到那一版",
    "bad_mode": "出片只能选草稿预览或终版",
    "final_need_rev": "出终版要带上看过预览的那一版的版本号",
    "final_changed": "这条视频在你看过预览之后又改过了，请先看最新的草稿预览再出终版",
    "need_preview": "请先出草稿预览，看过没问题再出终版",
    "busy": "正在出片，做好后再试",
    "preview_running": "草稿预览还在生成，看过之后再出终版",
    "render_not_ready": "成片模块未就绪",
    "no_video": "请告诉我是哪条短视频（草稿编号）",
    "needs_confirm": "这条正在等老板确认，改了要重新确认，确定改吗？",
    "preview_media_stale": "素材的色彩、帧率或镜头设置有变化，预览已过期，请重新预览，看过没问题再出终版",
    # 素材整理：按「素材的第几段」选镜头（段 = 素材库按镜头切点自动切好的·见 shared.media_organize）
    "seg_not_video": "只有视频素材才能按段选（图片没有分段）",
    "seg_pending": "这个素材还没分好段（后台正在整理），请稍后再试，或者直接给入点出点",
    "seg_range": "这个素材只有 {n} 段",
    "seg_short": "第 {n} 段只有 {x} 秒，镜头最短 1 秒，可以直接给入点出点放长一点",
}


class EditError(cs.ContentError):
    """剪辑描述改不了（message=给人看的中文）。"""
    status = 400


class EditConflictError(cs.ContentError):
    status = 409


class NeedsConfirmError(cs.ContentError):
    """审批中的稿子要改 / 撤回：先问员工（message=原话问的那一句）。没写库、没撤单。"""
    status = 409
    code = "needs_confirm"


def _m(key: str, **kw: Any) -> str:
    s = MSG[key]
    for k, v in kw.items():
        s = s.replace("{" + k + "}", str(v))
    return s


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _fmt(x: float) -> str:
    return f"{float(x):.2f}".rstrip("0").rstrip(".")


# ── 素材与镜头 ──────────────────────────────────────────────────────────
def _media(draft: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """这条草稿里能做镜头的素材（图片 / 视频）。"""
    return {str(m.get("id")): m for m in draft.get("media") or []
            if isinstance(m, dict) and m.get("kind") in ("image", "video") and m.get("id")}


def _src_dur(m: dict[str, Any] | None) -> float | None:
    try:
        v = float((m or {}).get("dur") or 0)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def default_dur(m: dict[str, Any]) -> float:
    """与 content_jobs._render_spec 同一套默认值：图片 3 秒；视频 = 素材时长（1～12 秒之间·读不出按 5 秒）。"""
    if m.get("kind") != "video":
        return 3.0
    return max(1.0, min(12.0, float(_src_dur(m) or 5.0)))


def _sid_for(i: int, mid: str) -> str:
    """起始剪辑描述的镜头编号：同一份素材顺序 → 同一组编号（多次打开看不会变）。"""
    return "s" + hashlib.sha1(f"{i}:{mid}".encode(), usedforsecurity=False).hexdigest()[:6]


def segments(m: dict[str, Any] | None) -> list[dict[str, Any]]:
    """素材库自动切好的镜头段（素材条目 sift.p1.shots·入出点是素材视频里的秒数）。还没整理 / 不是视频 → []。"""
    sift = (m or {}).get("sift")
    p1 = sift.get("p1") if isinstance(sift, dict) else None
    if not isinstance(p1, dict) or not p1.get("ok") or (m or {}).get("kind") != "video":
        return []
    out: list[dict[str, Any]] = []
    for x in p1.get("shots") or []:
        try:
            a, b = float(x["in"]), float(x["out"])
        except (KeyError, TypeError, ValueError):
            continue
        if b > a:
            flags = [str(f.get("value")) for f in x.get("flags") or [] if isinstance(f, dict)]
            out.append({"n": len(out) + 1, "in": round(a, 3), "out": round(b, 3), "flags": flags})
    return out


def segment_span(m: dict[str, Any], seg: Any) -> tuple[float, float]:
    """「素材的第 N 段」→ (入点, 素材里的长度·最长 20 秒)。不是视频 / 还没分段 / 没有这一段 / 太短 → EditError（人话）。"""
    n = _int(seg)
    if m.get("kind") != "video":
        raise EditError(MSG["seg_not_video"])
    segs = segments(m)
    if not segs:
        raise EditError(MSG["seg_pending"])
    if n is None or n < 1 or n > len(segs):
        raise EditError(_m("seg_range", n=len(segs)))
    s = segs[n - 1]
    d = float(s["out"]) - float(s["in"])
    if d < MIN_DUR - 1e-6:
        raise EditError(_m("seg_short", n=n, x=_fmt(d)))
    return float(s["in"]), min(d, MAX_DUR)


def _new_sid(taken: set[str]) -> str:
    while True:
        s = "s" + secrets.token_hex(3)
        if s not in taken:
            return s


def is_materialized(spec: dict[str, Any] | None) -> bool:
    """规格已经是剪辑描述了（每个镜头都有 sid）。"""
    shots = (spec or {}).get("shots")
    return isinstance(shots, list) and bool(shots) and all(
        isinstance(s, dict) and cj._SID.match(str(s.get("sid") or "")) for s in shots)


def rev_of(draft: dict[str, Any]) -> int:
    e = (draft.get("video") or {}).get("edit")
    try:
        return int((e or {}).get("rev") or 0) if isinstance(e, dict) else 0
    except (TypeError, ValueError):
        return 0


def _window(i: int, dur: float) -> float:
    """第 i 个镜头里字幕能用的时间（去掉前后留白）。"""
    return max(0.0, dur - (_LEAD_FIRST if i == 0 else _LEAD) - _TRAIL)


def _fit_lines(lines: list[str], window: float, lang: str) -> list[str]:
    """起始剪辑描述用：一个镜头里放不下的几行字幕两两合并（不丢字），直到每行至少 LINE_MIN_SEC。"""
    out = [x for x in lines if x][:LINES_PER_SHOT]
    sep = "，" if lang == "zh" else " "
    while len(out) > 1 and len(out) * LINE_MIN_SEC > window:
        merged = [sep.join(out[i:i + 2]) for i in range(0, len(out), 2)]
        out = [x[:LINE_MAX] for x in merged]
    return out


def _lines_from_captions(durs: list[float], caps: list[dict[str, Any]]) -> list[list[str]]:
    """按时间排的字幕 → 每个镜头的几行（字幕中点落在哪个镜头就归哪个镜头·顺序不变）。"""
    bounds, t = [], 0.0
    for d in durs:
        bounds.append((t, t + d))
        t += d
    out: list[list[str]] = [[] for _ in durs]
    for c in caps:
        if not isinstance(c, dict) or not str(c.get("text") or "").strip() or not durs:
            continue
        try:
            mid = (float(c.get("start") or 0) + float(c.get("end") or 0)) / 2
        except (TypeError, ValueError):
            continue
        k = next((i for i, (a, b) in enumerate(bounds) if a <= mid < b), len(durs) - 1)
        out[k].append(cs._clean_text(c["text"], LINE_MAX).replace("\n", " "))
    return out


def _seed_candidate(draft: dict[str, Any], end_card: dict[str, Any] | None) -> dict[str, Any]:
    """还没剪过的草稿：按成片时的同一套默认值写出完整剪辑描述（镜头时长 / 入点 / 字幕都显式写出来）。"""
    spec0 = dict((draft.get("video") or {}).get("spec") or {})
    by_id = _media(draft)
    raw = spec0.get("shots") or [{"media_id": m["id"]} for m in draft.get("media") or []
                                 if isinstance(m, dict) and m.get("kind") in ("image", "video")]
    shots: list[dict[str, Any]] = []
    for i, s in enumerate(raw):
        if not isinstance(s, dict):
            continue
        mid = str(s.get("media_id") or "")
        m = by_id.get(mid)
        if m is None:
            continue
        it: dict[str, Any] = {k: s[k] for k in _SHOT_KEEP if k in s}
        sid = str(s.get("sid") or "")
        it["sid"] = sid if cj._SID.match(sid) else _sid_for(i, mid)
        it["media_id"] = mid
        try:
            it["dur"] = float(s.get("dur") or default_dur(m))
        except (TypeError, ValueError):
            it["dur"] = default_dur(m)
        if m.get("kind") != "video":
            it.pop("speed", None)
            it.pop("start", None)
        if "lines" not in it and str(s.get("caption") or "").strip():
            it["lines"] = [cs._clean_text(s["caption"], LINE_MAX).replace("\n", " ")]
        shots.append(it)
    # 字幕：与 _render_spec 同一条规则——按时间排的字幕（手写的或从正文自动排的）盖过每镜的字
    sc = spec0.get("captions") if isinstance(spec0.get("captions"), list) else []
    body = str(draft.get("body") or "")
    lang = str(draft.get("lang") or "zh")
    caps: list[dict[str, Any]] | None = None
    total = sum(float(s["dur"]) for s in shots)
    if (not sc or spec0.get("captions_auto")) and spec0.get("auto_captions", True) and body:
        caps = cj.auto_captions(body, total, lang)
    elif sc:
        caps = sc
    if caps:
        per = _lines_from_captions([float(s["dur"]) for s in shots], caps)
        for i, (s, ls) in enumerate(zip(shots, per, strict=False)):
            ls = _fit_lines(ls, _window(i, float(s["dur"])), lang)
            if ls:
                s["lines"] = ls
            else:
                s.pop("lines", None)
    for i, s in enumerate(shots):
        if s.get("lines"):
            s["lines"] = _fit_lines(list(s["lines"]), _window(i, float(s["dur"])), lang)
    cand: dict[str, Any] = {k: spec0[k] for k in _FORMAT_KEYS if k in spec0 and k != "end_card"}
    cand["music"] = spec0.get("music", "soft_keys")
    cand.update(shots=shots, end_card=end_card, captions=[], captions_auto=False, auto_captions=False)
    return cand


def _finalize(cand: dict[str, Any], draft: dict[str, Any]) -> dict[str, Any]:
    """剪辑描述 → 存库规格（content_jobs.normalize_spec 规整·base 为空=没写的就是默认值）。"""
    c = dict(cand)
    c["captions"] = []
    c["captions_auto"] = False
    c["auto_captions"] = False
    if "end_card" not in c:
        c["end_card"] = None
    return cj.normalize_spec(c, {**draft, "video": {}})


async def base_of(draft: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """当前剪辑描述（规格）与「是不是已经写进库」。没剪过 = 现算的起始剪辑描述（不写库）。"""
    spec = dict((draft.get("video") or {}).get("spec") or {})
    if is_materialized(spec):
        return spec, True
    ec = spec["end_card"] if "end_card" in spec else await cj.default_end_card(draft)
    return _finalize(_seed_candidate(draft, ec), draft), False


# ── 固定编辑操作 ────────────────────────────────────────────────────────
def _num(v: Any) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        raise EditError(MSG["bad_number"])
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise EditError(MSG["bad_number"]) from None
    if x != x or x in (float("inf"), float("-inf")):
        raise EditError(MSG["bad_number"])
    return x


def _int(v: Any) -> int | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        raise EditError(MSG["bad_number"])
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise EditError(MSG["bad_number"]) from None
    if f != int(f):
        raise EditError(MSG["bad_number"])
    return int(f)


def _split_lines(text: str) -> list[str]:
    out: list[str] = []
    for part in str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        s = cs._clean_text(part, 10_000)
        if not s:
            continue
        if len(s) > LINE_MAX:
            raise EditError(_m("line_long", n=LINE_MAX))
        out.append(s)
    if len(out) > LINES_PER_SHOT:
        raise EditError(_m("too_many_lines", n=LINES_PER_SHOT))
    return out


def fps_choice(v: Any) -> int | str:
    """set_fps 的取值 → 存库帧率。校验只用成片面板同一个（video_presets.check_fps：17 档预设键 / auto / source /
    自定义 1～240 的整数或 1001 制式·12.5 这类拒并说人话）——这里只去掉首尾空格、auto / source 不分大小写，不另写一套规则。
    没给 → 问一句要多少帧（空值在 check_fps 里会被当成 auto，对话里不能这样猜）。"""
    if isinstance(v, str):
        v = v.strip()
        if v.lower() in vp.FPS_MODES:
            v = v.lower()
    if v is None or v == "":
        raise EditError(MSG["need_fps"])
    try:
        return vp.check_fps(v)
    except vp.PresetError as exc:
        raise EditError(str(exc)) from None


def apply_ops(spec: dict[str, Any], ops: list[dict[str, Any]], draft: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """在剪辑描述上依次做一组固定操作（纯函数·不碰库）。shot 编号一律按**这组操作开始前**的编号（从 1 起）——
    「删掉第 2 和第 4 个」不会因为先删了第 2 个而删错。返回 (新的剪辑描述候选, 用到的操作种类)。出错抛 EditError（人话）。"""
    if not ops:
        raise EditError(MSG["no_ops"])
    if len(ops) > MAX_OPS:
        raise EditError(_m("too_many_ops", n=MAX_OPS))
    by_id = _media(draft)
    out: dict[str, Any] = {k: v for k, v in spec.items() if k != "shots"}
    shots: list[dict[str, Any]] = [dict(s) for s in spec.get("shots") or [] if isinstance(s, dict)]
    orig = [str(s.get("sid") or "") for s in shots]
    used: list[str] = []

    def idx_of(n: Any) -> int:
        k = _int(n)
        if k is None:
            raise EditError(MSG["need_shot"])
        if k < 1 or k > len(orig):
            raise EditError(_m("no_shot", n=k))
        sid = orig[k - 1]
        for i, s in enumerate(shots):
            if s.get("sid") == sid:
                return i
        raise EditError(_m("shot_gone", n=k))

    def media_of(mid: Any) -> dict[str, Any]:
        m = by_id.get(str(mid or ""))
        if m is None:
            raise EditError(MSG["media_missing"])
        return m

    def span(s: dict[str, Any]) -> float:
        return float(s["dur"]) * float(s.get("speed") or 1.0)

    def check_dur(n: int, d: float) -> None:
        if d < MIN_DUR - 1e-6 or d > MAX_DUR + 1e-6:
            raise EditError(_m("dur_range_n", n=n, x=_fmt(d)))

    def check_out(n: int, s: dict[str, Any], end: float) -> None:
        sd = _src_dur(by_id.get(str(s.get("media_id"))))
        if sd is not None and end > sd + 0.05:
            raise EditError(_m("out_too_far", n=n, x=_fmt(sd)))

    for op in ops:
        kind = str((op or {}).get("op") or "") if isinstance(op, dict) else ""
        if kind not in OPS:
            raise EditError(MSG["bad_op"])
        n = _int(op.get("shot"))
        if kind == "add_shot":
            m = media_of(op.get("media_id"))
            if len(shots) >= MAX_SHOTS:
                raise EditError(_m("too_many_shots", n=MAX_SHOTS))
            to = _int(op.get("to"))
            pos = len(shots) + 1 if to is None else to
            if pos < 1 or pos > len(shots) + 1:
                raise EditError(_m("bad_to", n=len(shots) + 1))
            shot: dict[str, Any] = {"sid": _new_sid({str(s.get("sid")) for s in shots} | set(orig)),
                                    "media_id": str(m["id"]), "dur": default_dur(m)}
            if op.get("segment") is not None:            # 素材的第 N 段（素材库自动切好的镜头）
                shot["start"], shot["dur"] = segment_span(m, op.get("segment"))
            shots.insert(pos - 1, shot)
        elif kind == "remove_shot":
            i = idx_of(n)
            if len(shots) <= 1:
                raise EditError(MSG["keep_one"])
            shots.pop(i)
        elif kind == "move_shot":
            i = idx_of(n)
            to = _int(op.get("to"))
            if to is None or to < 1 or to > len(shots):
                raise EditError(_m("bad_to", n=len(shots)))
            shots.insert(to - 1, shots.pop(i))
        elif kind == "replace_media":
            i = idx_of(n)
            m = media_of(op.get("media_id"))
            s = shots[i]
            s["media_id"] = str(m["id"])
            s.pop("start", None)
            if m.get("kind") != "video":
                s.pop("speed", None)
            elif op.get("segment") is not None:          # 换成素材的第 N 段：入点 = 那一段开头，时长 = 那一段（按速度换算）
                seg_in, seg_len = segment_span(m, op.get("segment"))
                s["start"] = seg_in
                s["dur"] = max(MIN_DUR, min(MAX_DUR, seg_len / float(s.get("speed") or 1.0)))
            else:
                sd = _src_dur(m)
                if sd is not None:
                    s["dur"] = max(MIN_DUR, min(float(s["dur"]), sd / float(s.get("speed") or 1.0)))
        elif kind == "trim":
            i = idx_of(n)
            s = shots[i]
            head, tail = _num(op.get("head_sec")) or 0.0, _num(op.get("tail_sec")) or 0.0
            if head < 0 or tail < 0 or (head <= 0 and tail <= 0):
                raise EditError(MSG["need_trim"])
            nd = float(s["dur"]) - head - tail
            if nd < MIN_DUR - 1e-6:
                raise EditError(_m("trim_short", n=n, x=_fmt(max(0.0, nd))))
            if by_id.get(str(s["media_id"]), {}).get("kind") == "video":
                s["start"] = float(s.get("start") or 0.0) + head * float(s.get("speed") or 1.0)
            s["dur"] = nd
        elif kind == "set_in_out":
            i = idx_of(n)
            s = shots[i]
            if by_id.get(str(s["media_id"]), {}).get("kind") != "video":
                raise EditError(_m("image_no_inout", n=n))
            a, b = _num(op.get("in_sec")), _num(op.get("out_sec"))
            if a is None and b is None:
                raise EditError(MSG["need_inout"])
            st = float(s.get("start") or 0.0)
            new_in = st if a is None else a
            new_out = st + span(s) if b is None else b
            if new_in < 0 or new_out <= new_in + 0.05:
                raise EditError(_m("bad_inout", n=n))
            check_out(int(n or 0), s, new_out)
            nd = (new_out - new_in) / float(s.get("speed") or 1.0)
            check_dur(int(n or 0), nd)
            s["start"], s["dur"] = new_in, nd
        elif kind == "set_duration":
            i = idx_of(n)
            s = shots[i]
            sec = _num(op.get("seconds"))
            if sec is None or sec < MIN_DUR - 1e-6 or sec > MAX_DUR + 1e-6:
                raise EditError(MSG["dur_range"])
            if by_id.get(str(s["media_id"]), {}).get("kind") == "video":
                check_out(int(n or 0), s, float(s.get("start") or 0.0) + sec * float(s.get("speed") or 1.0))
            s["dur"] = sec
        elif kind == "set_caption":
            i = idx_of(n)
            if op.get("text") is None:
                raise EditError(MSG["need_text"])
            lines = _split_lines(str(op.get("text")))
            if lines:
                shots[i]["lines"] = lines
            else:
                shots[i].pop("lines", None)
            shots[i].pop("caption", None)
        elif kind == "set_speed":
            sp = _num(op.get("speed"))
            if sp is None or sp < SPEED_MIN - 1e-9 or sp > SPEED_MAX + 1e-9:
                raise EditError(MSG["speed_range"])
            if n == 0:
                targets = [(k + 1, i) for k, sid in enumerate(orig) for i, s in enumerate(shots)
                           if s.get("sid") == sid and by_id.get(str(s["media_id"]), {}).get("kind") == "video"]
                if not targets:
                    raise EditError(MSG["no_video_shot"])
            else:
                i = idx_of(n)
                if by_id.get(str(shots[i]["media_id"]), {}).get("kind") != "video":
                    raise EditError(_m("image_no_speed", n=n))
                targets = [(int(n or 0), i)]
            for k, i in targets:
                s = shots[i]
                nd = span(s) / sp            # 用的那段素材不变（入点出点不动），成片里变长 / 变短
                check_dur(k, nd)
                s["dur"] = nd
                if abs(sp - 1.0) < 1e-6:
                    s.pop("speed", None)
                else:
                    s["speed"] = sp
        elif kind == "set_transition":
            tr = str(op.get("transition") or "")
            if tr not in TRANSITIONS:
                raise EditError(MSG["bad_transition"])
            if n == 0:
                idxs = list(range(1, len(shots)))
            else:
                if n == 1:
                    raise EditError(MSG["first_no_transition"])
                idxs = [idx_of(n)]
            for i in idxs:
                if tr == "dissolve":
                    shots[i].pop("transition", None)
                else:
                    shots[i]["transition"] = tr
        elif kind == "set_aspect":
            asp = str(op.get("aspect") or "")
            if asp not in ASPECTS:
                raise EditError(MSG["bad_aspect"])
            for key in ("frame_mode", "source_fit", "matte_in"):
                out.pop(key, None)
            if asp == "source":
                out["aspect"], out["frame_mode"] = "source", "source"
            else:
                out["aspect"] = asp
        elif kind == "set_output":
            res_v = str(op.get("res") or "")
            q_v = str(op.get("quality") or "")
            mb_v = _num(op.get("mbps"))
            if not res_v and not q_v and mb_v is None:
                raise EditError(MSG["need_output"])
            if res_v:
                if res_v not in RES:
                    raise EditError(MSG["bad_res"])
                out["res"] = res_v
            if mb_v is not None:
                if not (vp.MBPS_RANGE[0] <= mb_v <= vp.MBPS_RANGE[1]):
                    raise EditError(MSG["bad_quality"])
                out["rate"] = {"mode": "bitrate", "mbps": mb_v}
            elif q_v:
                if q_v not in QUALITY:
                    raise EditError(MSG["bad_quality"])
                if q_v == "auto":
                    out.pop("rate", None)
                else:
                    out["rate"] = {"mode": "quality", "quality": q_v}
        elif kind == "set_fps":
            out["fps"] = fps_choice(op.get("fps"))      # 存库形状与面板 set_format / 成片设置同一份（_finalize 再规整一遍·幂等）
        elif kind == "set_format":
            fmt = op.get("format")
            if not isinstance(fmt, dict) or not fmt:
                raise EditError(MSG["no_ops"])
            if "frame_mode" in fmt or "aspect" in fmt:
                for key in ("frame_mode", "source_fit", "matte_in"):
                    out.pop(key, None)
            for key in _FORMAT_KEYS:
                if key in fmt:
                    out[key] = fmt[key]
            if out.get("aspect") == "source" and "frame_mode" not in out:
                out["frame_mode"] = "source"
        if kind not in used:
            used.append(kind)
    # 收尾核对：总长 / 字幕放得下 / 字幕总行数
    total = sum(float(s["dur"]) for s in shots)
    if total > float(cj.MAX_TOTAL_SECONDS) + 1e-6:
        raise EditError(MSG["too_long"])
    nlines = 0
    for i, s in enumerate(shots):
        ls = s.get("lines") or []
        nlines += len(ls)
        if ls and len(ls) * LINE_MIN_SEC > _window(i, float(s["dur"])) + 1e-6:
            raise EditError(_m("lines_fit", n=i + 1, x=_fmt(float(s["dur"]))))
    if nlines > MAX_LINES:
        raise EditError(_m("too_many_lines", n=MAX_LINES))
    for s in shots:                         # 时长 / 入点存库前统一取整（与 normalize_spec 同精度）
        s["dur"] = round(float(s["dur"]), 2)
        if s.get("start") is not None:
            s["start"] = round(float(s["start"]), 3)
            if s["start"] <= 0:
                s.pop("start", None)
    out["shots"] = shots
    return out, used


def _uses_media(spec: dict[str, Any] | None, media_id: str) -> bool:
    s = spec or {}
    return any(isinstance(x, dict) and str(x.get("media_id")) == media_id for x in s.get("shots") or []) \
        or s.get("music") == f"media:{media_id}"


def _history_entry(draft: dict[str, Any]) -> dict[str, Any]:
    v = draft.get("video") or {}
    raw = v.get("edit")
    e: dict[str, Any] = raw if isinstance(raw, dict) else {}
    return {"rev": rev_of(draft), "spec": dict(v.get("spec") or {}), "ops": list(e.get("ops") or []),
            "by": str(e.get("by") or ""), "at": str(e.get("at") or "")}


def bumped(draft: dict[str, Any], op: str, *, by: str = "", drop_media: str | None = None) -> dict[str, Any]:
    """剪辑描述（规格）被别的入口改了（成片设置面板 / 删素材）：记成新的一版、当前这版进历史（能撤回）。
    drop_media：删掉的素材——用到它的历史版本一并去掉（回不去了）。"""
    e = (draft.get("video") or {}).get("edit") or {}
    hist = [h for h in (e.get("history") or []) if isinstance(h, dict)] + [_history_entry(draft)]
    if drop_media:
        hist = [h for h in hist if not _uses_media(h.get("spec"), drop_media)]
    return {"v": SCHEMA, "rev": rev_of(draft) + 1, "by": str(by or "")[:80], "at": _now(), "ops": [op],
            "history": hist[-HISTORY_MAX:]}


def pruned(draft: dict[str, Any], media_id: str) -> dict[str, Any] | None:
    """删掉一个当前剪辑没用到、但历史版本用到的素材：只去掉那些历史版本（版本号不变）。没有要去的 → None。"""
    e = (draft.get("video") or {}).get("edit")
    if not isinstance(e, dict):
        return None
    hist = [h for h in e.get("history") or [] if isinstance(h, dict)]
    keep = [h for h in hist if not _uses_media(h.get("spec"), media_id)]
    return None if len(keep) == len(hist) else {**e, "history": keep}


# ── 视图（界面与 AI 共用一份）──────────────────────────────────────────────
def _quality_of(spec: dict[str, Any]) -> tuple[str, float | None]:
    raw = spec.get("rate")
    r: dict[str, Any] = raw if isinstance(raw, dict) else {}
    if r.get("mode") == "bitrate":
        return "bitrate", float(r.get("mbps") or 0) or None
    if r.get("mode") == "quality":
        return str(r.get("quality") or "high"), None
    return "auto", None


def view(draft: dict[str, Any], spec: dict[str, Any], materialized: bool, *,
         url: Any = None, for_ai: bool = False, eff: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """剪辑描述 → 界面 / AI 看的形状。url(name) → 带鉴权的文件地址（界面用·AI 不给）。
    eff = 现在的素材识别合并结果（content_jobs.effective_media）——预览是不是按当前素材设置出的看它。"""
    v = draft.get("video") or {}
    all_media = {str(m.get("id")): m for m in draft.get("media") or [] if isinstance(m, dict)}
    shots_v = []
    t = 0.0
    for i, s in enumerate(spec.get("shots") or []):
        m = all_media.get(str(s.get("media_id"))) or {}
        kind = str(m.get("kind") or "")
        dur = float(s.get("dur") or 0)
        sp = float(s.get("speed") or 1.0)
        it: dict[str, Any] = {"n": i + 1, "sid": s.get("sid"), "media_id": s.get("media_id"), "kind": kind,
                              "label": cs.safe_label(m.get("label")) or str(s.get("media_id") or ""),
                              "dur": round(dur, 2), "at": round(t, 2),
                              "lines": list(s.get("lines") or []),
                              "transition": "" if i == 0 else str(s.get("transition") or "dissolve")}
        if kind == "video":
            st0 = float(s.get("start") or 0.0)
            it.update({"in": round(st0, 2), "out": round(st0 + dur * sp, 2), "speed": sp, "src_dur": _src_dur(m)})
        if not for_ai and url is not None and m.get("name"):
            it["thumb"] = url(str(m["name"])) if kind == "image" else None
        shots_v.append(it)
        t += dur
    raw_ec = spec.get("end_card")
    ec: dict[str, Any] | None = raw_ec if isinstance(raw_ec, dict) else None
    total = t + (2.5 if ec and (ec.get("title") or ec.get("subtitle")) else 0.0)
    q, mbps = _quality_of(spec)
    raw_r = v.get("render")
    render: dict[str, Any] = raw_r if isinstance(raw_r, dict) else {}
    rstate, rmode = str(render.get("state") or ""), ("preview" if render.get("mode") == "preview" else "final")
    raw_pv = v.get("preview")
    pv: dict[str, Any] | None = raw_pv if isinstance(raw_pv, dict) else None
    fresh = cj.preview_fresh(draft, eff)
    if rmode == "preview" and rstate in ("queued", "running", "failed"):
        p_state = rstate
    elif pv and pv.get("mp4"):
        p_state = "done" if fresh else "stale"
    else:
        p_state = "none"
    if rmode == "final" and rstate in ("queued", "running", "failed"):
        f_state = rstate
    elif v.get("mp4"):
        from poc_pharma.shared import publish_guard
        f_state = "stale" if publish_guard.video_stale(draft) else "done"
    else:
        f_state = "none"
    preview: dict[str, Any] = {"state": p_state, "fresh": fresh, "rev": (pv or {}).get("rev"),
                               "stale_reason": cj.preview_stale_reason(draft, eff) if p_state == "stale" else "",
                               "duration": (pv or {}).get("duration"),
                               "error": str(render.get("error") or "") if p_state == "failed" else "",
                               "progress": int(render.get("progress") or 0) if p_state == "running" else 0}
    if not for_ai and url is not None and pv:
        preview["url"] = url(str(pv.get("mp4") or "").rsplit("/", 1)[-1]) if pv.get("mp4") else None
        preview["cover_url"] = url(str(pv.get("cover") or "").rsplit("/", 1)[-1]) if pv.get("cover") else None
    raw_e = v.get("edit")
    e: dict[str, Any] = raw_e if isinstance(raw_e, dict) else {}
    hist = [h for h in e.get("history") or [] if isinstance(h, dict)]
    used_ids = {str(s.get("media_id")) for s in spec.get("shots") or []}
    unused = [{"media_id": str(m.get("id")), "kind": m.get("kind"), "label": cs.safe_label(m.get("label"))}
              for m in draft.get("media") or [] if isinstance(m, dict) and m.get("kind") in ("image", "video")
              and str(m.get("id")) not in used_ids]
    # 素材整理：每个视频素材自动切好的段（「素材 X 的第 N 段」·给 Aria 与界面按段选镜头）
    seg_map = {str(m.get("id")): segments(m) for m in draft.get("media") or []
               if isinstance(m, dict) and m.get("kind") == "video" and segments(m)}
    rev = rev_of(draft)
    st = str(draft.get("status") or "draft")
    busy = rstate in ("queued", "running")
    out: dict[str, Any] = {
        "draft_id": int(draft["id"]), "rev": rev, "materialized": materialized, "status": st,
        "shots": shots_v, "total": round(total, 2),
        "aspect": str(spec.get("aspect") or "9:16"),
        "res": str(spec.get("res") or vp.DEFAULT_RES), "quality": q, "mbps": mbps,
        "fps": str(spec.get("fps") or "auto"),
        "music": str(spec.get("music") or "soft_keys"), "end_card": ec,
        "preview": preview, "final": {"state": f_state},
        "history": [{"rev": int(h.get("rev") or 0), "ops": list(h.get("ops") or []),
                     "by": str(h.get("by") or ""), "at": str(h.get("at") or "")} for h in reversed(hist)],
        "current": {"ops": list(e.get("ops") or []), "by": str(e.get("by") or ""), "at": str(e.get("at") or "")},
        "can_undo": bool(hist), "unused_media": unused, "segments": seg_map,
        "can_final": fresh and p_state == "done" and not busy and st in cs.EDITABLE and st != "pending",
        "can_preview": not busy and st in cs.EDITABLE and st not in ("pending", "approved"),
    }
    if not for_ai:
        out["limits"] = {"min_dur": MIN_DUR, "max_dur": MAX_DUR, "max_shots": MAX_SHOTS, "speed": [SPEED_MIN, SPEED_MAX],
                         "line_max": LINE_MAX, "line_min_sec": LINE_MIN_SEC}
        out["options"] = {"transitions": list(TRANSITIONS), "aspects": list(ASPECTS), "res": list(RES),
                          "quality": list(QUALITY), "ops": list(OPS)}
    return out


# ── 读写（权限 / 企业 / 并发）──────────────────────────────────────────────
async def load(user: dict[str, Any], eid: Any, draft_id: Any) -> dict[str, Any]:
    """读一条能编辑的草稿：别人的（员工）一律当不存在。"""
    d = await cs.get(eid, draft_id)
    ue = user.get("enterprise_id")
    if ue is not None and str(ue) != "" and int(str(ue)) != int(d["eid"]):   # 防线纵深：企业号由服务端定，人和企业对不上一律当不存在
        raise cs.DraftNotFoundError("草稿不存在")
    if not cs.can_edit(user, d):
        raise cs.DraftNotFoundError("草稿不存在")
    return d


async def latest_video(user: dict[str, Any], eid: Any) -> dict[str, Any]:
    """这个人最近改过的那条短视频（只看自己的——老板/经理也只取自己的，免得改到同事那条）。"""
    keys = cs.owner_keys(user)
    if not keys:
        raise EditError(MSG["no_video"])
    rows, _n = await cs.list_drafts(eid, owners=keys, limit=30)
    for d in rows:
        if d.get("kind") == "video" or (d.get("video") or {}).get("spec"):
            return d
    raise EditError(MSG["no_video"])


def _check_editable(d: dict[str, Any]) -> None:
    if d["status"] not in cs.EDITABLE:
        raise cs.InvalidTransitionError("已发布的内容不能再修改")
    if (d.get("results") or {}).get("publishing"):
        raise cs.InvalidTransitionError("正在发布中，请稍后再改")
    r = (d.get("video") or {}).get("render") or {}
    if r.get("state") in ("queued", "running") and r.get("mode") != "preview":
        raise EditConflictError(MSG["final_running"])


def _who(user: dict[str, Any]) -> str:
    return str(user.get("name") or user.get("account") or "")[:80]


def _ask_first(d: dict[str, Any], confirm_withdraw: bool) -> None:
    """正在等老板确认的稿子：没带确认就先问（不写库、不撤单）。只看 pending——别的状态一字不变。"""
    if d.get("status") == "pending" and not confirm_withdraw:
        raise NeedsConfirmError(MSG["needs_confirm"])


async def _withdraw(eid: int, before: dict[str, Any]) -> None:
    """审批中的内容被改回草稿：旧单自动撤回（老板那边不再挂一张批了也执行不了的单）。"""
    if before.get("status") == "pending" and before.get("approval_id"):
        from poc_pharma.shared import publish_approval as pa
        await pa.withdraw(eid, int(before["approval_id"]))


async def caption_hints(draft: dict[str, Any], before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """这次改过的字幕先过一遍发布安全闸的确定性规则（不调审查员·不扣积分）——会被拦的当场告诉人。只提醒、不拦这次修改。"""
    old = {str(s.get("sid")): list(s.get("lines") or []) for s in before.get("shots") or [] if isinstance(s, dict)}
    texts: dict[str, str] = {}
    for i, s in enumerate(after.get("shots") or []):
        ls = list(s.get("lines") or [])
        if ls and old.get(str(s.get("sid"))) != ls:
            texts[f"shots[{i}]"] = "\n".join(ls)
    if not texts:
        return []
    try:
        from poc_pharma.shared import publish_guard
        rep = await publish_guard.check(texts, str(draft.get("lang") or "zh"), draft.get("channels") or [],
                                        draft.get("eid"), review=False)
    except Exception:  # noqa: BLE001 提醒拿不到不影响修改（提交时安全闸照样全查）
        return []
    out = []
    for h in rep.get("blocked") or []:
        f = str(h.get("field") or "")
        try:
            n = int(f.split("[", 1)[1].split("]", 1)[0]) + 1 if f.startswith("shots[") else 0
        except (IndexError, ValueError):
            n = 0
        out.append({"shot": n, "rule": h.get("rule"), "label": h.get("label"), "snippet": h.get("snippet") or ""})
    return out


async def _write(user: dict[str, Any], d: dict[str, Any], new: dict[str, Any], ops: list[str]) -> dict[str, Any] | None:
    """把新的剪辑描述写成新的一版（当前这版进历史）：状态回草稿、清安全闸报告。带「状态 + updated_at 仍是读到的那一版」条件；
    期间被别人改过 → None（调用方重读重算）。"""
    hist = [h for h in ((d.get("video") or {}).get("edit") or {}).get("history") or [] if isinstance(h, dict)]
    hist.append(_history_entry(d))
    new_edit = {"v": SCHEMA, "rev": rev_of(d) + 1, "by": _who(user), "at": _now(), "ops": list(ops),
                "history": hist[-HISTORY_MAX:]}
    fields = {"kind": "video", "video": {"spec": new, "edit": new_edit}, "status": "draft", "guard": None}
    return await cs._backend.update(d["eid"], d["id"], fields, expect_status=[d["status"]],
                                    expect_updated_at=d.get("updated_at"), merge_video=True)


async def edit(user: dict[str, Any], eid: Any, draft_id: Any, ops: list[dict[str, Any]], *,
               base_rev: int | None = None, preview: bool = False, confirm_withdraw: bool = False) -> dict[str, Any]:
    """改剪辑描述（一组固定操作 = 一版）。返回 {draft, changed, rev, ops, hints, preview_queued}。
    base_rev：调用方读到的版本号——期间别人改过就拒绝（409·不拿旧编号改错镜头）。没改出任何不同 → 不写库、不起新版本。
    改了 = 状态回草稿、清安全闸报告、审批中的单撤回（内容指纹随规格变）。preview=True 改完接着排一次草稿预览。
    审批中（pending）的稿子：confirm_withdraw=False → NeedsConfirmError（先问员工·不写库不撤单）；True → 改并撤单。"""
    e = cs._require_eid(eid)
    first: int | None = None
    out: dict[str, Any] | None = None
    changed = False
    used: list[str] = []
    hints: list[dict[str, Any]] = []
    for _ in range(4):
        d = await load(user, e, draft_id)
        _check_editable(d)
        rev = rev_of(d)
        if (base_rev is not None and rev != int(base_rev)) or (first is not None and rev != first):
            raise EditConflictError(MSG["changed"])
        first = rev
        base, _mat = await base_of(d)
        cand, used = apply_ops(base, ops, d)
        new = _finalize(cand, d)
        if new == base:
            out, changed = d, False
            break
        _ask_first(d, confirm_withdraw)
        out = await _write(user, d, new, used)
        if out is None:
            continue
        changed = True
        await _withdraw(e, d)
        hints = await caption_hints(out, base, new)
        break
    if out is None:
        raise EditConflictError(MSG["changed"])
    queued, why = False, ""
    if preview:
        try:
            r = await render(user, e, out["id"], "preview")
            out, queued = r["draft"], True
        except cs.ContentError as exc:   # 改动已经存好了；预览没排上如实带回（如成片模块未就绪 / 审批中）
            why = str(exc)
    return {"draft": out, "changed": changed, "rev": rev_of(out), "ops": used, "hints": hints,
            "preview_queued": queued, "preview_error": why}


async def undo(user: dict[str, Any], eid: Any, draft_id: Any, *, to_rev: int | None = None,
               base_rev: int | None = None, confirm_withdraw: bool = False) -> dict[str, Any]:
    """撤回上一步（to_rev=回到历史里的那一版）。撤回也是新的一版（rev 只增不减·同一个版本号永远对应同一份内容）。
    审批中（pending）的稿子同 edit：没带 confirm_withdraw → NeedsConfirmError（先问·不写库不撤单）。"""
    e = cs._require_eid(eid)
    for _ in range(4):
        d = await load(user, e, draft_id)
        _check_editable(d)
        rev = rev_of(d)
        if base_rev is not None and rev != int(base_rev):
            raise EditConflictError(MSG["changed"])
        ed = (d.get("video") or {}).get("edit") or {}
        hist = [h for h in ed.get("history") or [] if isinstance(h, dict)]
        if not hist:
            raise EditError(MSG["no_undo"])
        if to_rev is None:
            k = len(hist) - 1
        else:
            k = next((i for i, h in enumerate(hist) if int(h.get("rev") or 0) == int(to_rev)), -1)
            if k < 0:
                raise EditError(_m("no_such_rev", n=int(to_rev)))
        target = hist[k]
        spec = dict(target.get("spec") or {})
        have = {str(m.get("id")) for m in d.get("media") or [] if isinstance(m, dict)}
        if any(isinstance(s, dict) and str(s.get("media_id")) not in have for s in spec.get("shots") or []):
            raise EditError(MSG["undo_media_gone"])
        _ask_first(d, confirm_withdraw)
        new_edit = {"v": SCHEMA, "rev": rev + 1, "by": _who(user), "at": _now(),
                    "ops": ["undo" if to_rev is None else "revert"], "from_rev": int(target.get("rev") or 0),
                    "history": hist[:k]}
        fields = {"kind": "video", "video": {"spec": spec, "edit": new_edit}, "status": "draft", "guard": None}
        out = await cs._backend.update(d["eid"], d["id"], fields, expect_status=[d["status"]],
                                       expect_updated_at=d.get("updated_at"), merge_video=True)
        if out is None:
            continue
        await _withdraw(e, d)
        return {"draft": out, "rev": rev + 1, "back_to": int(target.get("rev") or 0)}
    raise EditConflictError(MSG["changed"])


async def render(user: dict[str, Any], eid: Any, draft_id: Any, mode: str, rev: int | None = None) -> dict[str, Any]:
    """出片：preview = 低清草稿预览（只写预览·不改状态·不能发布）；final = 终版（必须有当前这一版的草稿预览、
    且版本号是员工看过的那一版）。都按库里的规格原样排队（预览与终版是同一份规格）。返回 {draft, mode, queued}。"""
    if mode not in MODES:
        raise EditError(MSG["bad_mode"])
    if not cj.render_available():
        raise cs.StorageUnavailableError(MSG["render_not_ready"])
    e = cs._require_eid(eid)
    d = await load(user, e, draft_id)
    r = (d.get("video") or {}).get("render") or {}
    busy = r.get("state") in ("queued", "running")
    if mode == "preview" and not busy:
        if d["status"] in ("pending", "approved"):   # 先拒再说：不能为了排预览把审批中的稿子写成新的一版（会撤掉审批）
            raise cs.InvalidTransitionError("审批中的内容不能重新成片，请先修改内容")
        d = await _materialize_unrendered(user, e, d)
    if mode == "final":
        if rev is None:
            raise EditError(MSG["final_need_rev"])
        if int(rev) != rev_of(d):
            raise EditConflictError(MSG["final_changed"])
        if busy:
            raise EditConflictError(MSG["preview_running"] if r.get("mode") == "preview" else MSG["busy"])
        eff = await cj.effective_media(e, d)
        if not cj.preview_fresh(d, eff):
            raise EditError(MSG["preview_media_stale"] if cj.preview_stale_reason(d, eff) == "media"
                            else MSG["need_preview"])
        out = await cj.queue_exact(d, "final")
        return {"draft": out, "mode": mode, "queued": True}
    if busy:
        if r.get("mode") == "preview":
            return {"draft": d, "mode": mode, "queued": True}   # 已在排：预览会按最新的剪辑出（中途改了会自动重出）
        raise EditConflictError(MSG["busy"])
    out = await cj.queue_exact(d, "preview")
    return {"draft": out, "mode": mode, "queued": True}


async def _materialize_unrendered(user: dict[str, Any], e: int, d: dict[str, Any]) -> dict[str, Any]:
    """还没剪过、也还没出过片的草稿要出第一次草稿预览：先把起始剪辑描述写进库（= 旧流程「先规整再成片」那一步），
    预览和之后的终版都按这一份出——看到的预览就是终版的样子。已经出过片的老成片不动（按它原来的规格出预览，旧成片不失效）。"""
    for _ in range(4):
        spec = (d.get("video") or {}).get("spec") or {}
        if is_materialized(spec) or (d.get("video") or {}).get("mp4"):
            return d
        _check_editable(d)
        base, _m0 = await base_of(d)
        out = await _write(user, d, base, ["start"])
        if out is not None:
            await _withdraw(e, d)
            return out
        d = await load(user, e, d["id"])
    raise EditConflictError(MSG["changed"])


async def current(user: dict[str, Any], eid: Any, draft_id: Any, *, url: Any = None,
                  for_ai: bool = False) -> dict[str, Any]:
    d = await load(user, eid, draft_id)
    spec, mat = await base_of(d)
    return view(d, spec, mat, url=url, for_ai=for_ai, eff=await cj.effective_media(int(d["eid"]), d))
