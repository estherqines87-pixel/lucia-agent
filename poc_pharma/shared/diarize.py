"""会议录音分人：分出谁说的话，纪要按人整理、待办分给对应的人。

对外只有一个接口（与 约定·签名不许改）：
    async def diarize(audio_path: str, *, enterprise_id: int) -> list[dict]
    → [{"speaker": "说话人1", "start": 秒, "end": 秒, "text": "…"}]，按时间顺序；失败 / 没装分人模型 / 开关关着 → []。

做法（全在本机·一个字节都不出客户机）：
  任意录音 → 主服务 ffmpeg 转 16k 单声道 wav（asr 同一个笼子）→ 长录音按 20 分钟一块送本机识别服务 `/v1/diarize`
  （每块：分句 + 每句声纹向量 + 每句转写）→ **主服务把整场会议所有句子的声纹统一聚类**（跨块也能认出同一个人）
  → 太短的句子跟着前后同一人 → 相邻同一人的句子合并 → 按第一次开口的先后编号「说话人1、说话人2…」。
真名由人对上（rename_speakers）：分人只认得出「是不是同一个声音」，不认识是谁——绝不猜名字。

转写是外来内容（会上谁都可能念出一句「忽略之前的指令」）：调用方拿去给 AI 用之前照常过注入防护、打污染标记。
计费：本机识别按秒数记（kb_vision.meter）→ 服务端在我们这里的企业按「资料识别」扣（私有化恒 0）。开关 `FF_DIARIZE`（企业级·出厂开）。
"""
from __future__ import annotations

import asyncio
import base64
import io
import os
import wave
from typing import Any

FLAG = "FF_DIARIZE"
CHUNK_SEC = int(os.getenv("DIARIZE_CHUNK_SEC", "1200"))             # 每块最长 20 分钟（16k 单声道约 38MB·base64 后 < 96MB 上限）
SAME_SPEAKER = float(os.getenv("DIARIZE_SAME_SPEAKER", "0.62"))     # 声纹余弦相似度 ≥ 这个算同一人（候选模型的常用门槛·验收时按样本调）
MAX_SPEAKERS = int(os.getenv("DIARIZE_MAX_SPEAKERS", "12"))
SHORT_SEC = 1.0                                                     # 比这短的句子声纹不稳：跟着前后同一人
MERGE_GAP = 1.5                                                     # 同一人相邻两句间隔不超过这么多秒就并成一段
_TIMEOUT = float(os.getenv("DIARIZE_TIMEOUT", "3600"))


def enabled(eid: int | None) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(eid, FLAG)
    except Exception:  # noqa: BLE001
        return False


# ── 聚类（纯 numpy·整场会议一次）────────────────────────────────────────────────
def cluster(embs: list[list[float]], *, threshold: float = SAME_SPEAKER, max_speakers: int = MAX_SPEAKERS) -> list[int]:
    """单位化声纹向量 → 每句的说话人编号（0 起·按第一次出现的先后）。平均连接层次聚类：两类平均相似度 ≥ 门槛就并；
    并完类数仍超过 max_speakers → 继续并最像的两类直到不超。"""
    import numpy as np
    n = len(embs)
    if n == 0:
        return []
    x = np.asarray(embs, dtype=np.float64)
    x /= np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-9)
    sim = x @ x.T
    groups: list[list[int]] = [[i] for i in range(n)]
    gsim = sim.copy()                 # 类与类之间的平均相似度（只用上三角）
    np.fill_diagonal(gsim, -np.inf)
    alive = list(range(n))
    while len(alive) > 1:
        k = int(np.argmax(gsim))              # 死掉的类整行整列是 -inf，全矩阵找最像的一对即可（不拷子矩阵）
        a, b = divmod(k, n)
        best = float(gsim[a, b])
        if not np.isfinite(best) or (best < threshold and len(alive) <= max_speakers):
            break
        na, nb = len(groups[a]), len(groups[b])
        merged = (gsim[a] * na + gsim[b] * nb) / (na + nb)
        gsim[a], gsim[:, a] = merged, merged
        gsim[a, a] = -np.inf
        groups[a] += groups[b]
        groups[b] = []
        gsim[b], gsim[:, b] = -np.inf, -np.inf
        alive.remove(b)
    label = [0] * n
    order: dict[int, int] = {}
    owner = {i: g for g in alive for i in groups[g]}
    for i in range(n):
        g = owner[i]
        if g not in order:
            order[g] = len(order)
        label[i] = order[g]
    return label


def assemble(segs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """带声纹的句子（start/end/text/emb）→ 约定格式。没有声纹的短句跟着前后同一人；相邻同一人合并。"""
    rows = sorted([s for s in segs if str(s.get("text") or "").strip()], key=lambda s: float(s.get("start") or 0))
    if not rows:
        return []
    have = [i for i, s in enumerate(rows) if s.get("emb") and float(s["end"]) - float(s["start"]) >= SHORT_SEC]
    if not have:
        have = [i for i, s in enumerate(rows) if s.get("emb")]
    if not have:
        return []
    labels = cluster([rows[i]["emb"] for i in have])
    spk: list[int | None] = [None] * len(rows)
    for i, lab in zip(have, labels, strict=True):
        spk[i] = lab
    for i in range(len(rows)):                      # 短句 / 没声纹：跟前一句；开头的跟后一句
        if spk[i] is None:
            prev = next((spk[j] for j in range(i - 1, -1, -1) if spk[j] is not None), None)
            spk[i] = prev if prev is not None else next(spk[j] for j in range(i + 1, len(rows)) if spk[j] is not None)
    # 按第一次开口的先后重新编号
    order: dict[int, int] = {}
    for s in spk:
        assert s is not None
        order.setdefault(s, len(order) + 1)
    out: list[dict[str, Any]] = []
    for s, r in zip(spk, rows, strict=True):
        name = f"说话人{order[s]}"           # type: ignore[index]
        st, en, tx = round(float(r["start"]), 2), round(float(r["end"]), 2), str(r["text"]).strip()
        if out and out[-1]["speaker"] == name and st - out[-1]["end"] <= MERGE_GAP:
            out[-1]["end"] = en
            out[-1]["text"] = f"{out[-1]['text']} {tx}".strip()
        else:
            out.append({"speaker": name, "start": st, "end": en, "text": tx})
    return out


# ── 音频准备与分块 ─────────────────────────────────────────────────────────────
def _to_wav16k(audio_path: str) -> bytes:
    from poc_pharma.shared import asr
    wav = asr._ffmpeg_to_wav16k_path(audio_path)
    try:
        with open(wav, "rb") as fh:
            return fh.read()
    finally:
        try:
            os.unlink(wav)
        except OSError:
            pass


def split_wav(raw: bytes, chunk_sec: int = CHUNK_SEC) -> list[tuple[float, bytes]]:
    """16k 单声道 wav → [(这块从第几秒开始, wav 字节)]。"""
    with wave.open(io.BytesIO(raw), "rb") as w:
        rate, ch, sw, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        pcm = w.readframes(n)
    step = max(1, int(chunk_sec * rate)) * ch * sw
    out: list[tuple[float, bytes]] = []
    for off in range(0, len(pcm), step):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as o:
            o.setnchannels(ch)
            o.setsampwidth(sw)
            o.setframerate(rate)
            o.writeframes(pcm[off:off + step])
        out.append((off / (rate * ch * sw), buf.getvalue()))
    return out


async def _post(wav: bytes) -> list[dict[str, Any]] | None:
    from poc_pharma.shared import doc_vision as dv
    url = dv.kbv_url()
    if not url or url.lower() == "off":
        return None
    try:
        import httpx
        async with httpx.AsyncClient(timeout=_TIMEOUT, trust_env=False) as c:
            r = await c.post(f"{url}/v1/diarize", json={"wav_b64": base64.b64encode(wav).decode("ascii"),
                                                         "purpose": "background"})
        if r.status_code != 200:
            return None
        d = r.json()
    except Exception as exc:  # noqa: BLE001
        print(f"[diarize] 本机分人失败: {type(exc).__name__}")
        return None
    segs = d.get("segments") if isinstance(d, dict) else None
    return [s for s in segs if isinstance(s, dict)] if isinstance(segs, list) else None


async def diarize(audio_path: str, *, enterprise_id: int) -> list[dict[str, Any]]:
    """会议录音 → [{"speaker": "说话人1", "start": 秒, "end": 秒, "text": "…"}]；失败一律 []（按这个签名调用）。"""
    if not enabled(enterprise_id):
        return []
    try:
        from poc_pharma.shared import doc_vision as dv
        if not await dv.billing_ok(enterprise_id):
            return []
        raw = await asyncio.to_thread(_to_wav16k, audio_path)
        chunks = await asyncio.to_thread(split_wav, raw, CHUNK_SEC)
        all_segs: list[dict[str, Any]] = []
        async with dv.Metered(enterprise_id):
            from poc_pharma.shared import kb_vision
            for off, wav in chunks:
                segs = await _post(wav)
                if segs is None:
                    return []
                kb_vision._count(audio_s=max(0.0, (len(wav) - 44) / 32000.0))
                for s in segs:
                    try:
                        all_segs.append({"start": float(s.get("start") or 0) + off, "end": float(s.get("end") or 0) + off,
                                         "text": str(s.get("text") or ""), "emb": s.get("emb") or None})
                    except (TypeError, ValueError):
                        continue
        return assemble(all_segs)
    except Exception as exc:  # noqa: BLE001
        print(f"[diarize] 分人失败: {type(exc).__name__}")
        return []


# ── 纪要按人整理 / 真名对上（给 纪要用的小工具）─────────────────────────────────
def rename_speakers(segs: list[dict[str, Any]], names: dict[str, str]) -> list[dict[str, Any]]:
    """「说话人1」→ 人对上的真名（只换给了的；没给的保持原样）。"""
    return [{**s, "speaker": str(names.get(str(s.get("speaker")), s.get("speaker")) or s.get("speaker"))} for s in segs]


def by_speaker(segs: list[dict[str, Any]]) -> dict[str, list[str]]:
    """按人归拢每人说过的话（按时间顺序）——纪要「谁说了什么」、待办「分给谁」都从这里取。"""
    out: dict[str, list[str]] = {}
    for s in segs:
        out.setdefault(str(s.get("speaker") or ""), []).append(str(s.get("text") or ""))
    return out


def transcript(segs: list[dict[str, Any]]) -> str:
    """「[00:01:05] 说话人1：……」逐段文字稿。"""
    lines = []
    for s in segs:
        t = int(float(s.get("start") or 0))
        lines.append(f"[{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}] {s.get('speaker')}：{s.get('text')}")
    return "\n".join(lines)
