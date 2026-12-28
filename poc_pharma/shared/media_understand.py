"""素材整理 P2：画面内容（固定标签 + 一句描述）+ 讲话内容（带时间点的转写）——**只用本机识别容器 kbvision，永不上云**。

- 画面：每个素材挑 1～3 张代表帧（照片就是它本身；视频取不是废片的最长几段的代表时刻·长边 896 像素）交 kbvision
  `/v1/read task=tags`：同一个看图模型（Qwen VL）按 media_tags 的固定标签表选标签 + 一句中文 / 英文描述，输出被 JSON 约束解码
  限死取值；这边再按表过滤（表外的丢掉）。旧版识别服务没有 tags 任务（400）→ 退回 describe 看图描述 + 按同义词表对标签
  （置信度降为 low）。
  置信度：多帧素材里 ≥2 张帧都选了 = high（规则 V1）；只有一张帧选了 / 照片 = medium（V2）；从描述里按词对上 = low（V3）。
- 讲话：有音轨的视频与音频 → 按约 15 秒切段（切点吸附到静音处·复用 asr 的切段）→ 每段交 kbvision `/v1/asr`
  （现有三轮分流：Qwen3-ASR 判语种 → 中文 FireRed / 马来语 whisper）→ 存「第几秒到第几秒说了什么」，搜索命中能跳到时间点。
  **kbvision 不在就不转**（不回落 main 进程里的 whisper：那会占主服务内存）。
- 隐私与安全：不做人脸识别、不认是谁；描述里的人名与称呼抹掉（尽力而为·提示词也要求不写）；画面里的字与讲话内容都是
  不可信外部输入 → 过注入防护（纯本地正则·不调任何外部判断服务）并标「taint」；受管制品类 + 价格同现 → rx_scrub 抹价。
- 资源（机器内存只有 11GB 那档也能跑）：kbvision 同一时刻只装一个模型（它自己管）；这里按「现在装着哪个模型」把同一类活
  攒在一起做（先画面后讲话或反过来），并在要换模型前看宿主剩余内存——不够就降档（画面只看 1 帧、讲话只用 Qwen3-ASR 不用
  FireRed），再不够就只做 P1（镜头切分 / 废片 / 去重）。`MEDIA_AI=auto|full|lite|p1|off`。
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any

from poc_pharma.shared import media_probe as mp
from poc_pharma.shared import media_tags as mt

VIS_VERSION = 1
ASR_VERSION = 1
VIS_SIDE = int(os.getenv("MEDIA_VIS_SIDE", "896"))
SPEECH_SEG_S = int(os.getenv("MEDIA_SPEECH_SEG_S", "15"))   # 讲话按约 15 秒一段转写：搜到之后能跳到 15 秒以内
_URL = (os.getenv("KB_VISION_URL", "http://kbvision:8000") or "").strip()
_TIMEOUT = float(os.getenv("MEDIA_VIS_TIMEOUT", "600"))

# 资源档位：各模型装进内存大约要多少（MB）
MODEL_MB: dict[str, int] = {"vl4": 5200, "vl8": 7600, "asr": 2800, "firered": 5200, "doc": 2600}
MARGIN_MB = 1024
SMALL_HOST_MB = 7 * 1024          # 宿主总内存低于它：只做 P1
TIERS = ("full", "lite", "p1", "off")
REASONS: dict[str, str] = {
    "ok": "本机识别正常", "forced": "按设置的档位", "env_off": "已关闭画面与讲话识别",
    "no_service": "本机识别服务没有启用", "low_memory": "机器内存紧张，先只做镜头切分、废片和重复",
    "small_host": "机器内存较小，只做镜头切分、废片和重复", "lite": "机器内存紧张，画面只看一张、讲话用轻量模型",
    "flag_off": "本企业关闭了本机识图",
    "no_points": "积分不足，充值后自动继续识别画面和讲话",   # hosted 积分用完（与网关 402 同一判定）
}


# ── 档位 ────────────────────────────────────────────────────────────────
def host_mem() -> tuple[int, int]:
    """(总内存, 可用内存) MB。容器里 /proc/meminfo 看到的是宿主（docker 默认不隔离）；读不到 → (-1, -1)。"""
    tot = av = -1
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    tot = int(line.split()[1]) // 1024
                elif line.startswith("MemAvailable:"):
                    av = int(line.split()[1]) // 1024
    except (OSError, ValueError):
        return -1, -1
    return tot, av


def _vl_key(status: dict[str, Any]) -> str:
    return "vl8" if "8B" in str(status.get("vl_model") or "") else "vl4"


def plan(status: dict[str, Any] | None, mem: tuple[int, int], env: str | None = None) -> dict[str, Any]:
    """这一轮 P2 能做到哪一档（纯函数·可测）。status = kbvision /status（取不到 = None）；mem = host_mem()。
    返回 {tier, visual, speech('background'|'chat'|''), frames, reason}。"""
    want = (env if env is not None else os.getenv("MEDIA_AI", "auto") or "auto").strip().lower()
    off = {"tier": "off", "visual": False, "speech": "", "frames": 0}
    p1 = {"tier": "p1", "visual": False, "speech": "", "frames": 0}
    full = {"tier": "full", "visual": True, "speech": "background", "frames": 3}
    lite = {"tier": "lite", "visual": True, "speech": "chat", "frames": 1}
    if want in ("off", "0", "false", "no"):
        return {**off, "reason": "env_off"}
    st = status or {}
    models = st.get("models") or {}
    if not st or not (models.get("vl") or models.get("asr")):
        return {**p1, "reason": "no_service"}
    if want == "p1":
        return {**p1, "reason": "forced"}
    if want in ("full", "lite"):
        return {**(full if want == "full" else lite), "reason": "forced"}
    total, avail = mem
    if 0 < total < SMALL_HOST_MB:
        return {**p1, "reason": "small_host"}
    if avail < 0 or st.get("on_gpu"):
        return {**full, "reason": "ok"}
    loaded = str(st.get("loaded") or "")
    vl = _vl_key(st)
    freed = MODEL_MB.get(vl if loaded == "vl" else loaded, 0) if loaded else 0

    def room(need: str) -> int:        # 换到这个模型之后还剩多少（装着的就是它 = 不用再占）
        cur = (loaded == "vl" and need in ("vl4", "vl8")) or loaded == need
        return avail if cur else avail + freed - MODEL_MB[need]

    if room(vl) >= MARGIN_MB and room("asr") - MODEL_MB["firered"] >= MARGIN_MB:
        return {**full, "reason": "ok"}
    if room(vl) >= MARGIN_MB and room("asr") >= MARGIN_MB:
        return {**lite, "reason": "lite"}
    return {**p1, "reason": "low_memory"}


async def kb_status() -> dict[str, Any] | None:
    try:
        import httpx
        async with httpx.AsyncClient(timeout=3, trust_env=False) as c:
            r = await c.get(f"{_URL}/status")
        return dict(r.json()) if r.status_code == 200 else None
    except Exception:  # noqa: BLE001
        return None


# ── 文本清洗（描述 / 转写都是不可信外部输入）──────────────────────────────
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]")
_ZH_TITLE = re.compile(r"[\u4e00-\u9fff]{1,3}(?:先生|女士|小姐|老师|经理|总监|总裁|老板|医生|教授|同学|师傅|阿姨|大爷)")
_ZH_NAMED = re.compile(r"(?:名叫|叫做|名为|名字是|姓)\s*(?:[\u4e00-\u9fff·]{1,3}|[A-Za-z][\w'-]*(?:\s+[A-Z][\w'-]*)?)")
_EN_TITLE = re.compile(r"\b(?:Mr|Mrs|Ms|Miss|Dr|Prof|Mdm|Encik|Puan|Cik)\.?\s+[A-Z][\w'-]*(?:\s+[A-Z][\w'-]*)?")
_EN_NAMED = re.compile(r"\b(?:named|called|bernama)\s+[A-Z][\w'-]*(?:\s+[A-Z][\w'-]*)?", re.I)


def scrub_names(s: str, lang: str = "zh") -> str:
    """描述里不出现具体人名（提示词也要求了·这里再兜一层·尽力而为）：称呼 + 名字 → 某人 / someone。"""
    who = "某人" if lang == "zh" else "someone"
    out = _ZH_NAMED.sub("", s)
    out = _ZH_TITLE.sub(who if lang == "zh" else "", out)
    out = _EN_NAMED.sub("", out)
    out = _EN_TITLE.sub("someone", out)
    return re.sub(r"\s{2,}", " ", out).strip(" ，,。.")


def _plain(s: Any, limit: int) -> str:
    t = unicodedata.normalize("NFKC", str(s or ""))
    t = _CTRL.sub("", t).replace("\n", " ").replace("\r", " ")
    return re.sub(r"\s{2,}", " ", t).strip()[:limit]


def guard_text(s: str) -> tuple[str, bool]:
    """注入防护（纯本地正则·不调外部判断服务）→ (中和后的文字, 是否命中)。"""
    from poc_pharma.shared import injection_guard as ig
    v = ig.scan(s)
    if v.risk == "none":
        return s, False
    return ig.neutralize(s), True


async def scrub_price(s: str) -> str:
    try:
        from poc_pharma.shared import rx_scrub
        return await rx_scrub.scrub_text(s)
    except Exception:  # noqa: BLE001 名单读不到：原样（承重门与数据层仍在）
        return s


async def clean_desc(s: Any, lang: str) -> tuple[str, bool]:
    lim = mt.DESC_MAX if lang == "zh" else mt.DESC_EN_MAX
    t = scrub_names(_plain(s, lim * 2), lang)[:lim]
    t, hit = guard_text(t)
    return await scrub_price(t), hit


# ── 画面：解析与回落 ────────────────────────────────────────────────────
_FENCE = re.compile(r"\{.*\}", re.S)


def parse_tags(txt: str) -> dict[str, Any] | None:
    """模型输出 → {tags, desc, desc_en}；不是 JSON / 结构不对 → None。表外标签一律丢掉。"""
    m = _FENCE.search(txt or "")
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    raw = d.get("tags")
    tags: list[str] = []
    for x in raw if isinstance(raw, list) else []:
        k = str(x or "").strip().lower()
        if k in mt.TAG_KEYS and k not in tags:
            tags.append(k)
    return {"tags": tags[: mt.MAX_TAGS], "desc": str(d.get("desc") or ""), "desc_en": str(d.get("desc_en") or "")}


def tags_from_text(txt: str) -> list[str]:
    """旧版识别服务只给看图描述：按同义词表对标签（置信度 low）。"""
    low = (txt or "").lower()
    out: list[str] = []
    for k, zh, _hint, syn in mt.TAGS:
        if any(w and w.lower() in low for w in (zh, *syn)) and k not in out:
            out.append(k)
    return out[: mt.MAX_TAGS]


_DESC_LEAD = ("这是", "画面", "图中", "照片", "图片", "一张", "一名", "一位", "一个")


def first_sentence(txt: str, limit: int = mt.DESC_MAX) -> str:
    """旧版识别服务的看图描述 → 一句画面描述：只要像「这是 / 画面里 / 一张…」开头的那一句（看图描述常先逐字抄画面里的字，
    那些不当描述）；找不到 → 空（宁可不写，也不把抄下来的零碎文字当描述）。"""
    for raw in (txt or "").replace("\r", "\n").split("\n"):
        line = _plain(re.sub(r"^[\s#*>\-•·\d.、]+", "", raw), 400)
        if not line.startswith(_DESC_LEAD):
            continue
        for sep in ("。", "！", "？", ". "):
            if sep in line:
                line = line.split(sep, 1)[0]
        return line[:limit]
    return ""


async def _read(task: str, jpeg: bytes, max_tokens: int) -> tuple[int, str]:
    import httpx
    body = {"task": task, "image_b64": base64.b64encode(jpeg).decode("ascii"), "media_type": "image/jpeg",
            "max_tokens": max_tokens}
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, trust_env=False) as c:
            r = await c.post(f"{_URL}/v1/read", json=body)
        return r.status_code, str(r.json().get("text") or "") if r.status_code == 200 else ""
    except Exception:  # noqa: BLE001
        return 0, ""


async def look(jpeg: bytes) -> dict[str, Any] | None:
    """一张画面 → {tags, desc, desc_en, via: tags|describe}。服务不在 / 失败 → None。"""
    code, txt = await _read("tags", jpeg, 320)
    if code == 200:
        p = parse_tags(txt)
        if p is not None:
            return {**p, "via": "tags"}
    if code in (200, 400, 404, 422):      # 旧版识别服务（没有 tags 任务）/ 输出不是 JSON → 退回看图描述
        c2, t2 = await _read("describe", jpeg, 400)
        if c2 == 200 and t2.strip():
            return {"tags": tags_from_text(t2), "desc": first_sentence(t2), "desc_en": "", "via": "describe"}
    return None


def to_jpeg(raw: bytes, label: str, side: int = VIS_SIDE) -> bytes:
    from poc_pharma.shared import media_reader
    return media_reader.to_jpeg(label or "x.jpg", raw, max_side=side)


def frame_cmd(path: Path, t: float, probe: dict[str, Any], side: int = VIS_SIDE) -> list[str]:
    """视频某一时刻 → 一张 JPEG（长边 side·按显示宽高去挤压 / 已转正）。只读本地文件、低优先级。"""
    v = probe.get("video") or {}
    w = int(v.get("display_width") or v.get("width") or 0)
    h = int(v.get("display_height") or v.get("height") or 0)
    if w > 0 and h > 0:
        if w >= h:
            ow, oh = side, max(2, int(round(side * h / w / 2)) * 2)
        else:
            ow, oh = max(2, int(round(side * w / h / 2)) * 2), side
        vf = f"scale={ow}:{oh}:flags=area,setsar=1"
    else:
        vf = f"scale={side}:-2:flags=area"
    return [*mp._nice(), "ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-threads", "1",
            "-ss", f"{max(0.0, float(t)):.3f}", "-i", f"file:{path}", "-map", "0:v:0", "-an", "-sn", "-dn",
            "-frames:v", "1", "-vf", vf, "-q:v", "4", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"]


async def grab_frame(path: Path, t: float, probe: dict[str, Any], side: int = VIS_SIDE) -> bytes | None:
    code, out = await mp.run_capped(frame_cmd(path, t, probe, side), 60.0, limit=16 * 1024 * 1024)
    return out if code == 0 and out[:2] == b"\xff\xd8" else None


def pick_shots(p1: dict[str, Any] | None, k: int) -> list[dict[str, Any]]:
    """挑看图的代表帧：不是废片的段里最长的 k 段（按时间排回去）；一段都没有 → 整段中间。"""
    shots = [s for s in (p1 or {}).get("shots") or [] if isinstance(s, dict)]
    good = [s for s in shots if not s.get("flags")]
    pool = good or shots
    best = sorted(pool, key=lambda s: -(float(s.get("out") or 0) - float(s.get("in") or 0)))[: max(1, k)]
    return sorted(best, key=lambda s: float(s.get("in") or 0))


def merge_looks(looks: list[tuple[int | None, dict[str, Any]]], *, multi: bool) -> list[dict[str, Any]]:
    """各帧结果 → 素材级标签结论（带规则号 + 依据 + 置信度）。looks = [(段号 | None, look 结果)]。"""
    by: dict[str, list[int | None]] = {}
    via: dict[str, str] = {}
    for n, lk in looks:
        for k in lk.get("tags") or []:
            by.setdefault(k, []).append(n)
            if lk.get("via") == "tags" or k not in via:
                via[k] = str(lk.get("via") or "tags")
    out: list[dict[str, Any]] = []
    for k in mt.TAG_KEYS:
        if k not in by:
            continue
        ns = by[k]
        where = "、".join(str(n) for n in ns if n is not None)
        if via[k] != "tags":
            conf, rule = "low", "V3"
        elif multi and len(ns) >= 2:
            conf, rule = "high", "V1"
        else:
            conf, rule = "medium", "V2"
        ev = f"frames={len(ns)}/{len(looks)}" + (f" shots={where}" if where else "")
        out.append(mp._det(k, conf, rule, ev, shots=[n for n in ns if n is not None]))
    return out


VIS_RULES: dict[str, str] = {"V1": "多张代表帧里都识别到", "V2": "一张代表帧里识别到", "V3": "从画面描述里按关键词对上"}


async def visual(path: Path, m: dict[str, Any], p1: dict[str, Any] | None, *, frames: int,
                 should_stop: Callable[[], bool] | None = None) -> dict[str, Any]:
    """一个素材的画面识别 → vis 结论（ok / tags / desc / desc_en / shots[{n, tags, desc}] / tainted）。"""
    kind = str(m.get("kind") or "")
    probe = m.get("probe") if isinstance(m.get("probe"), dict) else {}
    looks: list[tuple[int | None, dict[str, Any]]] = []
    jpg: bytes | None = None
    t0 = time.monotonic()
    if kind == "image":
        try:
            jpg = await asyncio.to_thread(to_jpeg, path.read_bytes(), str(m.get("label") or path.name))
        except Exception:  # noqa: BLE001
            return {"v": VIS_VERSION, "ok": False, "error": "unreadable"}
        lk = await look(jpg)
        if lk is None:
            return {"v": VIS_VERSION, "ok": False, "error": "service"}
        looks.append((None, lk))
    else:
        for s in pick_shots(p1, frames):
            if should_stop is not None and should_stop():
                from poc_pharma.shared.media_shots import YieldedError
                raise YieldedError()
            rep = s.get("rep")
            t = float(rep) if rep is not None else (float(s.get("in") or 0) + float(s.get("out") or 0)) / 2
            jpg = await grab_frame(path, t, probe or {})
            if jpg is None:
                continue
            lk = await look(jpg)
            if lk is None:
                return {"v": VIS_VERSION, "ok": False, "error": "service"}
            looks.append((int(s.get("n") or 0) or None, lk))
        if not looks:
            dur = float(((probe or {}).get("container") or {}).get("duration") or 0)
            jpg = await grab_frame(path, dur / 2 if dur > 0 else 0.0, probe or {})
            if jpg is None:
                return {"v": VIS_VERSION, "ok": False, "error": "unreadable"}
            lk = await look(jpg)
            if lk is None:
                return {"v": VIS_VERSION, "ok": False, "error": "service"}
            looks.append((None, lk))
    tainted = False
    shots_out: list[dict[str, Any]] = []
    for n, lk in looks:
        d, h1 = await clean_desc(lk.get("desc"), "zh")
        tainted = tainted or h1
        lk["desc"] = d
        if lk.get("desc_en"):
            e, h2 = await clean_desc(lk.get("desc_en"), "en")
            tainted = tainted or h2
            lk["desc_en"] = e
        if n is not None:
            shots_out.append({"n": n, "tags": list(lk.get("tags") or []), "desc": d})
    main = next((lk for _n, lk in looks if lk.get("desc")), looks[0][1] if looks else {})
    return {"v": VIS_VERSION, "ok": True, "error": "", "tags": merge_looks(looks, multi=len(looks) > 1),
            "desc": str(main.get("desc") or ""), "desc_en": str(main.get("desc_en") or ""),
            "shots": shots_out, "frames": len(looks), "via": sorted({str(lk.get("via")) for _n, lk in looks}),
            "tainted": tainted, "ms": int((time.monotonic() - t0) * 1000)}


# ── 讲话 ────────────────────────────────────────────────────────────────
def has_audio(m: dict[str, Any]) -> bool:
    p = m.get("probe") if isinstance(m.get("probe"), dict) else {}
    return bool((p or {}).get("audio"))


def _segment_blocking(src: str, seg_s: int) -> tuple[str, list[str]]:
    from poc_pharma.shared import asr
    return asr._ffmpeg_segment(src, seg_s)


def _wav_s(p: str) -> float:
    from poc_pharma.shared import asr
    return asr._wav_seconds(p)


def _asr_blocking(path: str, purpose: str) -> dict[str, Any] | None:
    from poc_pharma.shared import asr, kb_vision
    try:
        with open(path, "rb") as fh:
            wav = fh.read()
    except OSError:
        return None
    return kb_vision.local_asr_blocking(wav, purpose=purpose, lang=asr._force_lang())


async def speech(path: Path, *, purpose: str, should_stop: Callable[[], bool] | None = None,
                 wait_s: float = 1800.0) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """有音轨的素材 → (asr 结论, 转写分段 [{s, e, t}])。kbvision 不在 / 中途失败 → ok=False（下一轮再来）。
    每段之间如果成片 / 剪辑预览在跑就等（最多 wait_s 秒·还在跑就让路）。"""
    from poc_pharma.shared import asr
    from poc_pharma.shared.media_shots import YieldedError
    d: str = ""
    parts: list[str] = []
    try:
        d, parts = await asyncio.to_thread(_segment_blocking, str(path), SPEECH_SEG_S)
    except Exception:  # noqa: BLE001
        d, parts = "", []
    segs: list[dict[str, Any]] = []
    langs: dict[str, float] = {}
    engines: set[str] = set()
    tainted = False
    t = 0.0
    try:
        if not parts:
            return {"v": ASR_VERSION, "ok": False, "error": "unreadable"}, []
        for p in parts:
            waited = 0.0
            while should_stop is not None and should_stop():
                if waited >= wait_s:
                    raise YieldedError()
                await asyncio.sleep(3.0)
                waited += 3.0
            n = _wav_s(p)
            r = await asyncio.to_thread(_asr_blocking, p, purpose)
            if r is None:
                return {"v": ASR_VERSION, "ok": False, "error": "service"}, []
            txt = _plain(r.get("text"), 4000)
            if txt:
                txt, hit = guard_text(txt)
                tainted = tainted or hit
                txt = await scrub_price(txt)
                segs.append({"s": round(t, 2), "e": round(t + n, 2), "t": txt})
                lg = str(r.get("language") or "")
                if lg:
                    langs[lg] = langs.get(lg, 0.0) + n
                engines.update(str(x) for x in r.get("engines") or [] if x)
            t += n
            Path(p).unlink(missing_ok=True)          # 每段转完立刻删（磁盘不翻倍）
    finally:
        if d:
            asr._rmtree(d)
    body = "\n".join(s["t"] for s in segs)
    return ({"v": ASR_VERSION, "ok": True, "error": "", "state": "done" if segs else "silent",
             "lang": max(langs, key=lambda k: langs[k]) if langs else "", "segs": len(segs), "chars": len(body),
             "engines": sorted(engines), "purpose": purpose, "dur": round(t, 2), "tainted": tainted}, segs)
