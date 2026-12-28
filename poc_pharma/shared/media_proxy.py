"""素材代理文件（专业视频 后半·调研报告十三 P0 / 十四「代理文件」/ 附录 P10 §2.9）。

大素材（4K 及以上 / 高码率 / 只有渲染容器能解的编码）上传并识别完之后，后台生成一份低码率代理：
**成片草稿预览（对话剪辑的「草稿预览」）、素材库播放、讲话命中「跳到时间点」取帧** 都用它；**终版、工程包一律回原片**。

规格（依据见各常量注释）：H.264 High 8bit 4:2:0 MP4（浏览器都能播·达芬奇 / Premiere 都收 H.264 代理·不用 DNxHR LB =浏
览器播不了，不用 ProRes Proxy = ）；短边 = 原片短边的一半、夹在 540~720（540 = 草稿预览短边·代理不比预览小；720 封顶 =
低码率）；帧率与时间戳原样（`-fps_mode passthrough`·与原片逐帧对齐，入点 / 时长换算不变·达芬奇手册：代理须「timecode
and frame rate … match the original」）；画质 CRF 23 + 峰值 4 Mbps；每秒一个关键帧（拖动 / 定位快）；转正（旋转矩阵烧
进画面）、像素比例原样；色彩原样（Log 仍是 Log·HDR 仍带 HLG/PQ 标记——预览照样按识别结果还原 / 色调映射）；音频 AAC
128k 立体声；**不带任何元数据**（GPS 等·-map_metadata -1）。

规矩：后台低优先级（本机 nice + 两个线程；渲染容器里两个线程）；成片 / 剪辑预览 / 打工程包时让路（做一半当场停、删半截文件、
下一轮重来）；磁盘不够就不生成（沿用上传那一组的余量判断 content_upload.disk_status：剩余 − 留余量 − 进行中上传预占，
再看企业素材配额）；删素材时代理一起删（drop_unused）；**代理不进内容指纹、不写库**（只是草稿目录里一个按文件指纹命名的文件：
proxy_<sha256 前 16 位>.mp4·写到临时名再原子改名，存在即完整）。

只有渲染容器能解的素材（APV 等·素材条目 engine=render）只在渲染容器里生成；其余渲染容器在就交给它（不占 main），
不在就本机生成。env：MEDIA_PROXY=0 关掉；PROXY_MIN_SHORT（默认 2160）/ PROXY_MIN_MBPS（默认 100）调阈值。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import secrets
import subprocess
import time
from pathlib import Path
from typing import Any

from poc_pharma.shared import content_store as cs

PROXY_SHORT_MAX = 720         # 代理短边上限（低码率；720p 约 1.3GB/小时素材）
PROXY_SHORT_MIN = 540         # 不比草稿预览（PREVIEW_SHORT=540）小——预览不放大
MAXRATE_MBPS = 4.0            # 峰值码率（720p H.264 画质档 CRF 23 时的封顶）
BUF_MBPS = 8.0
CRF = 23
AUDIO_KBPS = 128
THREADS = "2"
# 阈值（调研报告 4.1：手机 / 消费级 HEVC 35–130 Mbps、相机长 GOP 100–340、帧内 240–1200、ProRes 220 起 → 100 Mbps 以上
# 基本都是相机 4:2:2 / 帧内 / 中间编码，CPU 解码吃力、浏览器播不了；4K 及以上像素量是 1080p 的 4 倍起）
MIN_SHORT = int(os.getenv("PROXY_MIN_SHORT", "2160") or 2160)
MIN_MBPS = float(os.getenv("PROXY_MIN_MBPS", "100") or 100)
NAME_RE = re.compile(r"^proxy_[0-9a-f]{16}\.mp4$")
START_DELAY_S = float(os.getenv("MEDIA_PROXY_START_DELAY_S", "90"))
IDLE_S = 30.0
PAUSE_S = 1.0
SCAN_LIMIT = 400
RETRY_BASE_S = 600            # 失败退避：10 分钟 × 2^(次数-1)·最多 3 次（进程内记·重启重来）
MAX_TRIES = 3
NO_SPACE_RETRY_S = 1800       # 磁盘不够：半小时后再看
ORPHAN_AGE_S = 3600
SWEEP_EVERY_S = 6 * 3600

# 界面状态（中文原文·英/马译文在前端词典）
STATE_LABELS: dict[str, str] = {
    "ready": "已生成代理文件",
    "pending": "代理文件排队生成中",
    "no_space": "磁盘空间不够，代理文件没有生成",
    "failed": "代理文件没有生成成功",
    "no_engine": "这段素材要等视频引擎增强版在时才能生成代理文件",
    "none": "",
}

_FAILS: dict[str, tuple[int, float, str]] = {}      # 键 → (失败次数, 下次可试的时刻, 原因 failed/no_space/no_engine)


def enabled() -> bool:
    return (os.getenv("MEDIA_PROXY") or "1").strip() != "0"


def name_for(sha256: str) -> str:
    return f"proxy_{str(sha256)[:16]}.mp4"


def _key(eid: int, draft_id: int, sha: str) -> str:
    return f"{int(eid)}:{int(draft_id)}:{str(sha)[:16]}"


def _probe(m: dict[str, Any]) -> dict[str, Any]:
    p = m.get("probe")
    return p if isinstance(p, dict) and p.get("ok") and p.get("kind") == "video" else {}


def _num(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def needs_proxy(m: dict[str, Any]) -> str:
    """要不要代理：返回原因（"" = 不要）。规则：P1 显示短边 ≥ PROXY_MIN_SHORT（4K 及以上）；P2 视频码率 ≥ PROXY_MIN_MBPS；
    P3 只有渲染容器能解的编码（素材条目 engine=render）。只看识别成功的视频（还没识别完的下一轮再看）。"""
    if not isinstance(m, dict) or m.get("kind") != "video" or not m.get("sha256"):
        return ""
    p = _probe(m)
    if not p:
        return ""
    v = p.get("video") or {}
    if m.get("engine") == "render":
        return "engine"
    w, h = int(_num(v.get("display_width") or v.get("width"))), int(_num(v.get("display_height") or v.get("height")))
    if w and h and min(w, h) >= MIN_SHORT:
        return "resolution"
    br = _num(v.get("bit_rate")) or _num((p.get("container") or {}).get("bit_rate"))
    if br >= MIN_MBPS * 1e6:
        return "bitrate"
    return ""


def proxy_short(m: dict[str, Any]) -> int:
    """代理短边：原片短边的一半，夹在 540~720（偶数）；原片本来就更小 → 原片短边。"""
    v = _probe(m).get("video") or {}
    w, h = int(_num(v.get("display_width") or v.get("width"))), int(_num(v.get("display_height") or v.get("height")))
    src = min(w, h) if w and h else PROXY_SHORT_MAX
    s = max(PROXY_SHORT_MIN, min(PROXY_SHORT_MAX, src // 2))
    return max(2, min(s, src) // 2 * 2)


def ready_path(eid: int, draft_id: int, m: dict[str, Any]) -> Path | None:
    """这个素材已经生成好的代理（存在即完整：先写临时名再原子改名）；没有 → None。不跟链接、只在本草稿目录。"""
    sha = str((m or {}).get("sha256") or "")
    if not sha or (m or {}).get("kind") != "video":
        return None
    try:
        p = cs.media_dir(int(eid), int(draft_id), create=False) / name_for(sha)
        if p.is_symlink() or not p.is_file() or p.stat().st_size <= 0:
            return None
        return p
    except (OSError, cs.ContentError):
        return None


def state_of(eid: int, draft_id: int, m: dict[str, Any]) -> dict[str, Any]:
    """素材库要显示的代理状态：{state, label, reason}。state = ready / pending / no_space / failed / no_engine / none。"""
    reason = needs_proxy(m)
    if ready_path(eid, draft_id, m) is not None:
        st = "ready"
    elif not reason or not enabled():
        st = "none"
    else:
        f = _FAILS.get(_key(eid, draft_id, str(m.get("sha256") or "")))
        st = f[2] if f and (f[2] != "failed" or f[0] >= MAX_TRIES) else "pending"
    return {"state": st, "label": STATE_LABELS.get(st, ""), "reason": reason}


# ── 生成 ─────────────────────────────────────────────────────────────────
def _color_args(p: dict[str, Any]) -> list[str]:
    """色彩标记原样写进代理（Log / HDR 的还原与色调映射在预览时按识别结果做——代理不改色）。"""
    c = ((p.get("video") or {}).get("color") or {})
    out: list[str] = []
    for opt, key, ok in (("-color_primaries", "primaries", re.compile(r"^[a-z0-9-]{2,20}$")),
                         ("-color_trc", "transfer", re.compile(r"^[a-z0-9-]{2,20}$")),
                         ("-colorspace", "matrix", re.compile(r"^[a-z0-9-]{2,20}$")),
                         ("-color_range", "range", re.compile(r"^(tv|pc)$"))):
        val = str(c.get(key) or "")
        if val and val != "unknown" and ok.match(val):
            out += [opt, val]
    return out


def proxy_cmd(src: Path, dst: Path, m: dict[str, Any], encoder: str, enc_args: list[str], hw_args: list[str],
              *, nice: list[str] | None = None) -> list[str]:
    """一条代理的 ffmpeg 命令（参数数组·只许读本地文件）。enc_args = video_encoders.codec_args 给的编码参数。"""
    from poc_pharma.shared import video_encoders as venc
    p = _probe(m)
    s = proxy_short(m)
    # 横竖按旋转后的画面判（ffmpeg 默认先转正再进滤镜）；另一边 -2 = 按原比例取偶数（像素比例原样：变形素材仍带 SAR）
    vf = f"scale='if(gte(iw,ih),-2,{s})':'if(gte(iw,ih),{s},-2)':flags=bicubic,format={venc.pix_fmt_for(encoder, 8)}"
    if venc.needs_upload(encoder):
        vf += ",hwupload"
    return [*(nice or []), "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-threads", THREADS, "-filter_threads", "1", *hw_args, "-protocol_whitelist", "file",
            "-i", f"file:{src}", "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
            "-vf", vf, "-fps_mode", "passthrough", *enc_args, *_color_args(p),
            "-c:a", "aac", "-b:a", f"{AUDIO_KBPS}k", "-ac", "2",
            "-map_metadata", "-1", "-map_chapters", "-1", "-movflags", "+faststart", "-f", "mp4", str(dst)]


def _plan_engine(m: dict[str, Any]) -> tuple[str, str, list[str], list[str]] | None:
    """在哪生成、用哪个编码器：(引擎, 编码器, 编码参数, 硬件全局参数)；生成不了（要渲染容器但不在）→ None。
    同步算完（不跨 await·video_encoders 的引擎是线程局部的）。"""
    from poc_pharma.shared import render_remote as rr
    from poc_pharma.shared import video_encoders as venc
    need_remote = m.get("engine") == "render"
    engines = ["remote"] if need_remote else (["remote", "local"] if rr.available() else ["local"])
    rate = {"mode": "crf", "crf": CRF, "max_mbps": MAXRATE_MBPS, "buf_mbps": BUF_MBPS}
    gop = max(1, round(_num(((_probe(m).get("video") or {}).get("fps") or {}).get("value")) or 30))
    for eng in engines:
        if eng == "remote" and not rr.available():
            continue
        with venc.using(eng):
            enc = venc.select("h264", 8, prefer="auto")
            if not venc.engine_supports(enc):
                enc = "libx264"
                if not venc.engine_supports(enc):
                    continue                   # lgpl 档渲染容器、又没有能用的显卡编码 → 换本机
            args = venc.codec_args(enc, "h264", 8, "sdr", rate, gop=gop, draft=True, threads=int(THREADS),
                                   preset="veryfast")
            return eng, enc, args, venc.hw_global_args(enc)
    return None


def _disk_ok(eid: int, m: dict[str, Any]) -> bool:
    """磁盘余量（content_upload.disk_status 同一口径）够不够放这份代理（按峰值码率估·多留一成）。"""
    try:
        from poc_pharma.shared import content_upload as cu
        st = cu.disk_status(int(eid))
    except Exception:  # noqa: BLE001 判不了 = 不生成（宁可不做也不把盘写满）
        return False
    p = _probe(m)
    dur = _num((p.get("container") or {}).get("duration")) or _num((p.get("video") or {}).get("duration")) or 600.0
    need = int(dur * (MAXRATE_MBPS * 1e6 + AUDIO_KBPS * 1000) / 8 * 1.1)
    if st.get("available") is None or need > int(st["available"]):
        return False
    return not (st.get("quota_left") is not None and need > int(st["quota_left"]))


def busy() -> bool:
    """成片 / 对话剪辑出预览 / 打工程包在跑 → 让路（与素材整理同一口径）。"""
    try:
        from poc_pharma.shared import media_organize as mo
        return bool(mo.busy())
    except Exception:  # noqa: BLE001
        return False


async def _run_local(cmd: list[str], timeout: float) -> str:
    from poc_pharma.shared import media_subprocess as msp
    proc = await msp.create_subprocess_exec(*cmd, timeout=timeout, stdin=asyncio.subprocess.DEVNULL,
                                            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    t0 = time.monotonic()
    try:
        while True:
            try:
                await asyncio.wait_for(proc.wait(), timeout=1.0)
                return "ok" if proc.returncode == 0 else "failed"
            except TimeoutError:
                if busy():
                    return "yielded"
                if time.monotonic() - t0 > timeout:
                    return "failed"
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(proc.wait(), timeout=10)


async def _run_remote(cmd: list[str], timeout: float) -> str:
    from poc_pharma.shared import render_remote as rr
    try:
        proc = await asyncio.to_thread(rr.popen, cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, timeout=timeout)
    except rr.RemoteError:
        return "no_engine"
    t0 = time.monotonic()
    try:
        while proc.poll() is None:
            await asyncio.sleep(1.0)
            if busy():
                return "yielded"
            if time.monotonic() - t0 > timeout:
                return "failed"
        return "ok" if proc.returncode == 0 else ("no_engine" if proc.lost else "failed")
    finally:
        if proc.poll() is None:
            proc.kill()
            with contextlib.suppress(Exception):
                await asyncio.to_thread(proc.wait, 10)


async def make_proxy(eid: int, draft_id: int, m: dict[str, Any]) -> str:
    """生成一个素材的代理。返回 ok / exists / skip（不需要） / no_space / no_engine / yielded（让路·下一轮重来） / failed。
    从不抛异常（除取消）。写到临时名、成功才原子改名；失败 / 让路删掉半截文件。"""
    from poc_pharma.shared import media_library as ml
    from poc_pharma.shared import media_probe as mp
    if not needs_proxy(m):
        return "skip"
    if ready_path(eid, draft_id, m) is not None:
        return "exists"
    src = ml.media_path(eid, draft_id, m)
    if src is None:
        return "failed"
    if not _disk_ok(eid, m):
        return "no_space"
    plan = _plan_engine(m)
    if plan is None:
        return "no_engine"
    eng, enc, args, hw = plan
    try:
        ddir = cs.media_dir(eid, draft_id)
    except cs.ContentError:
        return "failed"
    tmp = ddir / f".proxy_{secrets.token_hex(4)}.mp4"
    dst = ddir / name_for(str(m["sha256"]))
    p = _probe(m)
    dur = _num((p.get("container") or {}).get("duration")) or 600.0
    timeout = min(6 * 3600.0, 300.0 + dur * 6.0)
    cmd = proxy_cmd(src, tmp, m, enc, args, hw, nice=None if eng == "remote" else mp._nice())
    try:
        res = await (_run_remote(cmd, timeout) if eng == "remote" else _run_local(cmd, timeout))
        if res == "ok" and tmp.is_file() and tmp.stat().st_size > 0:
            os.replace(tmp, dst)
            return "ok"
        return res if res != "ok" else "failed"
    finally:
        tmp.unlink(missing_ok=True)


# ── 循环 ─────────────────────────────────────────────────────────────────
_SCAN_SQL = """
SELECT d.id AS draft_id, d.eid AS eid, m.value AS media
FROM content_drafts d CROSS JOIN LATERAL jsonb_array_elements(
    CASE WHEN jsonb_typeof(d.media) = 'array' THEN d.media ELSE '[]'::jsonb END) AS m(value)
WHERE jsonb_typeof(m.value) = 'object' AND m.value->>'kind' = 'video' AND COALESCE(m.value->>'sha256', '') <> ''
  AND m.value->'probe'->>'ok' = 'true'
ORDER BY d.updated_at DESC
LIMIT $1
"""


class _PgBackend:
    async def candidates(self, limit: int) -> list[dict[str, Any]]:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            await cs.ensure_table(conn)
            rows = await conn.fetch(_SCAN_SQL, int(limit))
        out = []
        for r in rows:
            mv = r["media"]
            if isinstance(mv, (str, bytes)):
                try:
                    mv = json.loads(mv)
                except ValueError:
                    mv = None
            if isinstance(mv, dict):
                out.append({"eid": int(r["eid"]), "draft_id": int(r["draft_id"]), "media": mv})
        return out


_backend: Any = _PgBackend()


async def run_once() -> int:
    """一轮：按草稿更新时间从新到旧，给要代理、还没有代理的视频一个一个生成（让路 / 退避）。返回生成了几个。"""
    rows = await _backend.candidates(SCAN_LIMIT)
    n = 0
    now = time.monotonic()
    for r in rows:
        if busy():
            break
        eid, did, m = int(r["eid"]), int(r["draft_id"]), r["media"]
        if not needs_proxy(m) or ready_path(eid, did, m) is not None:
            continue
        if isinstance(m.get("local"), dict) and not m.get("name"):
            continue        # 素材本地优先：原片在员工电脑上，代理由应用端做好传上来（服务器没有原片可做）
        k = _key(eid, did, str(m.get("sha256") or ""))
        f = _FAILS.get(k)
        if f and (now < f[1] or (f[2] == "failed" and f[0] >= MAX_TRIES)):
            continue
        res = await make_proxy(eid, did, m)
        if res == "ok":
            _FAILS.pop(k, None)
            n += 1
        elif res == "yielded":
            break
        elif res in ("no_space", "no_engine"):
            _FAILS[k] = (f[0] if f else 0, time.monotonic() + NO_SPACE_RETRY_S, res)
        elif res == "failed":
            tries = (f[0] if f and f[2] == "failed" else 0) + 1
            _FAILS[k] = (tries, time.monotonic() + RETRY_BASE_S * (2 ** (tries - 1)), "failed")
        await asyncio.sleep(PAUSE_S)
    return n


def drop_unused(eid: int, draft_id: int, draft: dict[str, Any] | None) -> int:
    """删掉本草稿目录里没有素材再用的代理（删素材之后调·按文件指纹判断：同一文件的另一个素材条目还在就留着）。"""
    keep = {name_for(str(m.get("sha256") or "")) for m in (draft or {}).get("media") or []
            if isinstance(m, dict) and m.get("sha256") and m.get("kind") == "video"}
    n = 0
    try:
        ddir = cs.media_dir(int(eid), int(draft_id), create=False)
        for f in ddir.iterdir():
            if NAME_RE.match(f.name) and f.name not in keep and f.is_file() and not f.is_symlink():
                f.unlink(missing_ok=True)
                n += 1
    except (OSError, cs.ContentError):
        pass
    return n


async def sweep(now: float | None = None) -> int:
    """清孤儿：草稿目录里没有素材再用的代理、写到一半的临时文件（>1 小时）。查不到草稿就不动。"""
    t = time.time() if now is None else float(now)
    try:
        root = cs.content_root()
    except cs.ContentError:
        return 0
    n = 0
    for edir in [p for p in root.iterdir() if p.name.isdigit() and p.is_dir() and not p.is_symlink()]:
        for ddir in [p for p in edir.iterdir() if p.name.isdigit() and p.is_dir() and not p.is_symlink()]:
            olds = [f for f in ddir.iterdir() if (NAME_RE.match(f.name) or f.name.startswith(".proxy_"))
                    and f.is_file() and not f.is_symlink() and t - f.stat().st_mtime > ORPHAN_AGE_S]
            if not olds:
                continue
            try:
                d = await cs._backend.get(int(edir.name), int(ddir.name))
            except Exception:  # noqa: BLE001
                continue
            if d is None:
                continue
            keep = {name_for(str(m.get("sha256") or "")) for m in d.get("media") or []
                    if isinstance(m, dict) and m.get("sha256") and m.get("kind") == "video"}
            for f in olds:
                if f.name.startswith(".proxy_") or f.name not in keep:
                    f.unlink(missing_ok=True)
                    n += 1
    return n


async def loop(interval_s: float | None = None) -> None:
    """main 里的代理循环：开机先等一会儿（在素材识别之后）；有活一个接一个、没活每 30 秒看一眼；出错 15 秒起翻倍退避
    （最多 10 分钟）；每 6 小时清一次孤儿。MEDIA_PROXY=0 关掉。"""
    if not enabled():
        return
    idle = IDLE_S if interval_s is None else float(interval_s)
    await asyncio.sleep(START_DELAY_S)
    backoff = 0.0
    next_sweep = time.monotonic() + 1200
    while True:
        n = 0
        try:
            n = await run_once()
            backoff = 0.0
        except Exception:  # noqa: BLE001 库连不上等：退避后再试，绝不拖垮 main
            backoff = min(600.0, max(15.0, backoff * 2))
        if time.monotonic() >= next_sweep:
            next_sweep = time.monotonic() + SWEEP_EVERY_S
            with contextlib.suppress(Exception):
                await sweep()
        await asyncio.sleep(backoff or (2.0 if n else idle))


__all__ = ["MIN_MBPS", "MIN_SHORT", "NAME_RE", "STATE_LABELS", "drop_unused", "enabled", "loop", "make_proxy",
           "name_for", "needs_proxy", "proxy_cmd", "proxy_short", "ready_path", "run_once", "state_of", "sweep"]
