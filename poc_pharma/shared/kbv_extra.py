"""本机识别服务 kbvision 的扩展端点——只在识别容器里跑（kb_vision_server 最后一行挂上本路由）。

- `/v1/extract`：票据单据按类型拆字段——看图模型 + JSON 结构约束（字段只能是 doc_types 表里那些、取值是文字或 null、拿
  不准的列进 unsure），模型「编」不出表外的字段。后面几项（图表还原 / 印章签字 / 手写 / 录音分人 / 语音合成）也挂在这
  里。

规矩同识别服务本体：同一时刻只装一个模型、请求排队串行、一个字节都不出客户机；本模块不 import 任何重依赖，
模型起停 / 排队 / 状态全部复用 kb_vision_server 里那一套（处理函数里才 import，避免循环导入）。
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from poc_pharma.shared.content_pack import text as content_text

router = APIRouter()
_MAX_B64 = 30 * 1024 * 1024


def _srv() -> Any:
    from poc_pharma.shared import kb_vision_server
    return kb_vision_server


def parse_json(text: str) -> dict[str, Any] | None:
    """模型输出 → JSON 对象（容忍前后多出的说明文字 / ```json 包裹）。不是对象 → None。"""
    s = (text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.S)
    try:
        d = json.loads(s)
    except ValueError:
        m = re.search(r"\{.*\}", s, re.S)
        if not m:
            return None
        try:
            d = json.loads(m.group(0))
        except ValueError:
            return None
    return d if isinstance(d, dict) else None


async def vl_json(prompt: str, image_b64: str, schema: dict[str, Any] | None, *, media_type: str = "image/png",
                  max_tokens: int = 2048, task: str = "extract") -> tuple[dict[str, Any] | None, str]:
    """一张图 + 提示词 → 看图模型（vl）按 schema 约束输出 → (JSON 对象或 None, 原文)。调用方已做体积检查。"""
    srv = _srv()
    if len(image_b64) > _MAX_B64:
        raise HTTPException(status_code=413, detail="图片过大")
    srv.S.queue += 1
    try:
        async with srv._sem():
            await srv._ensure("vl")
            srv.S.set("busy")
            srv.S.task = task
            try:
                raw = await srv._chat("vl", [
                    {"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{image_b64}"}},
                    {"type": "text", "text": prompt}], max(64, min(int(max_tokens), 4096)), schema)
            except HTTPException:
                raise
            except Exception as exc:  # noqa: BLE001
                print(f"[kbvision] {task} 推理失败: {type(exc).__name__}")
                raise HTTPException(status_code=502, detail="识别失败") from exc
            finally:
                srv.S.last_used = time.time()
                srv.S.set("ready")
                srv.S.task = ""
            srv.S.done += 1
    finally:
        srv.S.queue -= 1
    return parse_json(raw), raw


# ── 票据单据拆字段 ─────────────────────────────────────────────────────────────
class ExtractBody(BaseModel):
    doc_type: str
    image_b64: str
    media_type: str = "image/png"


def _clean_fields(d: dict[str, Any], doc_type: str) -> dict[str, Any]:
    """只留表里的字段与明细列；值一律转成去首尾空白的文字或 None（模型越界的键丢掉）。"""
    from poc_pharma.shared import doc_types as dt
    keys, ikeys = dt.field_keys(doc_type), dt.item_keys(doc_type)

    def _v(x: Any) -> str | None:
        if x is None:
            return None
        s = str(x).strip()
        return s[:500] if s and s.lower() not in ("null", "none") else None

    f = d.get("fields") if isinstance(d.get("fields"), dict) else {}
    out: dict[str, Any] = {"fields": {k: _v(f.get(k)) for k in keys},
                           "unsure": [k for k in (d.get("unsure") or []) if k in keys],
                           "handwritten": bool(d.get("handwritten"))}
    if ikeys:
        rows = d.get("items") if isinstance(d.get("items"), list) else []
        out["items"] = [{k: _v(r.get(k)) for k in ikeys} for r in rows[:60] if isinstance(r, dict)]
    return out


@router.post("/v1/extract")
async def extract(body: ExtractBody) -> dict[str, Any]:
    from poc_pharma.shared import doc_types as dt
    if body.doc_type not in dt.DOC_TYPES:
        raise HTTPException(status_code=400, detail="unknown doc_type")
    d, _raw = await vl_json(dt.prompt_for(body.doc_type), body.image_b64, dt.schema_for(body.doc_type),
                            media_type=body.media_type, max_tokens=3072, task="extract")
    if d is None:
        raise HTTPException(status_code=502, detail="识别结果不完整")
    return {"ok": True, **_clean_fields(d, body.doc_type)}


# ── 录音分人────────────────────────────────────────────────────────
# 本机分段（Silero VAD·按停顿切成一句一句）→ 每段：说话人声纹向量（小模型·onnxruntime·常驻也只有几十 MB）+ 转写（与 /v1/asr 同一套
# 三轮分流：Qwen3-ASR 判语种 → 中文交 FireRed → 马来语交 whisper，一个请求里每种模型最多加载一次）。
# 声纹向量原样回给主服务，**按整场会议统一聚类**（shared/diarize·长录音主服务分块送、跨块也能认出同一个人）。
# 声纹模型没上架 → 503「本机没装分人模型」，主服务按约定回 []（不假装分了人）。
SPEAKER_MODEL = "diarize/campplus_sv_zh-cn_16k.onnx"          # 3D-Speaker CAM++（Apache-2.0·候选·见交接）
_SEG_MAX_SEC = 15.0
_SEG_MIN_SEC = 0.4
_SPK: dict[str, Any] = {}


class DiarizeBody(BaseModel):
    wav_b64: str
    lang: str = ""
    purpose: str = "background"


def speaker_model_path() -> str:
    from poc_pharma.shared import model_store
    return model_store.find(SPEAKER_MODEL)


def _spk_session() -> Any:
    if "s" in _SPK and (_SPK["s"] is not None or time.time() - float(_SPK.get("at", 0)) < 300):
        return _SPK["s"]                     # 没装时 5 分钟再看一次（下载完不用重启容器）
    path = speaker_model_path()
    sess = None
    if path:
        try:
            import onnxruntime as ort
            sess = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
        except Exception as exc:  # noqa: BLE001
            print(f"[kbvision] 分人模型加载失败: {type(exc).__name__}")
    _SPK.update(s=sess, at=time.time())
    return sess


def _fbank(pcm: Any) -> Any:
    """16k int16 → 80 维 Kaldi fbank（减均值）。kaldi-native-fbank 已在识别镜像里（FireRed 同用·Apache-2.0）。"""
    import kaldi_native_fbank as knf
    import numpy as np
    opts = knf.FbankOptions()
    opts.frame_opts.dither = 0
    opts.frame_opts.samp_freq = 16000
    opts.mel_opts.num_bins = 80
    fb = knf.OnlineFbank(opts)
    fb.accept_waveform(16000, pcm.astype(np.float32).tolist())
    fb.input_finished()
    feats = np.stack([fb.get_frame(i) for i in range(fb.num_frames_ready)]).astype(np.float32)
    return feats - feats.mean(axis=0, keepdims=True)


def embed(pcm: Any) -> list[float] | None:
    """一段说话 → 单位化声纹向量；模型没装 / 太短 → None。"""
    import numpy as np
    sess = _spk_session()
    if sess is None or pcm.size < int(_SEG_MIN_SEC * 16000):
        return None
    try:
        feats = _fbank(pcm)[None]
        out = np.asarray(sess.run(None, {sess.get_inputs()[0].name: feats})[0]).reshape(-1)
    except Exception as exc:  # noqa: BLE001
        print(f"[kbvision] 声纹计算失败: {type(exc).__name__}")
        return None
    n = float(np.linalg.norm(out))
    return [round(float(v) / n, 5) for v in out] if n > 0 else None


def speech_segments(pcm: Any) -> list[tuple[int, int]]:
    """VAD → 一句一句（停顿 <0.3 秒的并起来，超过 15 秒的切开）→ [(起, 止) 采样点]。"""
    import numpy as np

    from poc_pharma.media_worker import fw_import
    vad = fw_import.load("faster_whisper.vad")
    ts = vad.get_speech_timestamps(pcm.astype(np.float32) / 32768.0, vad.VadOptions(max_speech_duration_s=_SEG_MAX_SEC))
    out: list[tuple[int, int]] = []
    for t in ts:
        a, b = int(t["start"]), int(t["end"])
        if out and a - out[-1][1] < int(0.3 * 16000) and (b - out[-1][0]) <= _SEG_MAX_SEC * 16000:
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return [(a, b) for a, b in out if b - a >= int(_SEG_MIN_SEC * 16000)]


async def transcribe_many(pcms: list[Any], lang: str, purpose: str) -> list[str]:
    """与 transcribe_wav 同一套三轮分流，只是输入已经是一段段说话（不再过 VAD）。"""
    srv = _srv()
    texts, langs = [""] * len(pcms), [""] * len(pcms)
    forced = (lang or "").strip().lower()
    if forced == "ms" and srv.whisper_present():
        for i, c in enumerate(pcms):
            texts[i] = await srv._run_inproc("whisper", srv._whisper_run, c, "ms")
        return texts
    for i, c in enumerate(pcms):
        texts[i], langs[i] = await srv._asr_qwen(c)
    if srv.zh_engine(purpose) == "firered":
        for i, c in enumerate(pcms):
            if langs[i].lower() == "chinese":
                t = await srv._run_inproc("firered", srv._firered_run, c)
                if t:
                    texts[i] = t
    if srv.whisper_present():
        for i, c in enumerate(pcms):
            if langs[i].lower() in srv._MALAY:
                texts[i] = await srv._run_inproc("whisper", srv._whisper_run, c, srv._malay_lang(langs[i]))
    return texts


@router.post("/v1/diarize")
async def diarize(body: DiarizeBody) -> dict[str, Any]:
    import asyncio
    import base64
    srv = _srv()
    if len(body.wav_b64) > 96 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="音频过大")
    if _spk_session() is None:
        raise HTTPException(status_code=503, detail="本机没装分人模型")
    try:
        pcm = srv._wav_to_i16(base64.b64decode(body.wav_b64))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="需要 16k 单声道 wav") from exc
    srv.S.queue += 1
    try:
        async with srv._sem():
            segs = await asyncio.to_thread(speech_segments, pcm)
            pieces = [pcm[a:b] for a, b in segs]
            embs = [await asyncio.to_thread(embed, p) for p in pieces]
            texts = await transcribe_many(pieces, body.lang, body.purpose)
            srv.S.done += 1
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"[kbvision] 分人失败: {type(exc).__name__}")
        raise HTTPException(status_code=502, detail="分人失败") from exc
    finally:
        srv.S.queue -= 1
    return {"ok": True, "segments": [
        {"start": round(a / 16000, 2), "end": round(b / 16000, 2), "text": srv.collapse_repeats(t or ""), "emb": e}
        for (a, b), t, e in zip(segs, texts, embs, strict=True)]}


# ── 语音合成（AI 用语音回答）──────────────────────────────────────────
# sherpa-onnx（Apache-2.0·deps/kbvision.txt）+ 签名清单下载的声音模型（交付方案 B）。声音按语种登记；没登记 / 没下载 /
# 运行库不在 → 503「本机还没有这个语种的声音」，主服务如实降级（飞书只发文字；网页用浏览器自带朗读）。
# 声音模型几百 MB、常驻内存约 300MB：空闲 10 分钟随识别服务的空闲回收一起卸（_drop_tts）。
TTS_VOICES: dict[str, dict[str, Any]] = {
    # MeloTTS 中英混读（sherpa-onnx 导出·MIT）：中文与英文同一个声音，中英夹杂也能读
    "zh": {"dir": "tts/vits-melo-tts-zh_en", "kind": "vits", "model": "model.onnx", "lexicon": "lexicon.txt",
           "tokens": "tokens.txt", "dict_dir": "dict", "fsts": ("phone.fst", "date.fst", "number.fst")},
    "en": {"same_as": "zh"},
    # 马来语：还没有许可宽松的本机声音
}
_TTS: dict[str, Any] = {}
_TTS_MAX_CHARS = 1200


class TtsBody(BaseModel):
    text: str
    lang: str = "zh"
    speed: float = 1.0


def tts_voice(lang: str) -> dict[str, Any] | None:
    v = TTS_VOICES.get((lang or "zh").lower())
    if v and v.get("same_as"):
        v = TTS_VOICES.get(str(v["same_as"]))
    return v


def tts_present(lang: str) -> bool:
    """这个语种本机读得出来吗（运行库在 + 声音模型文件齐）。"""
    import importlib.util
    v = tts_voice(lang)
    if not v or importlib.util.find_spec("sherpa_onnx") is None:
        return False
    from poc_pharma.shared import model_store
    base = model_store.find(f"{v['dir']}/{v['model']}")
    return bool(base) and all(model_store.find(f"{v['dir']}/{v[k]}") for k in ("lexicon", "tokens"))


def _build_tts(v: dict[str, Any]) -> Any:
    import os

    import sherpa_onnx

    from poc_pharma.shared import model_store
    root = os.path.dirname(model_store.find(f"{v['dir']}/{v['model']}"))
    vits = sherpa_onnx.OfflineTtsVitsModelConfig(
        model=os.path.join(root, v["model"]), lexicon=os.path.join(root, v["lexicon"]),
        tokens=os.path.join(root, v["tokens"]),
        dict_dir=os.path.join(root, v["dict_dir"]) if v.get("dict_dir") and os.path.isdir(os.path.join(root, v["dict_dir"])) else "")
    cfg = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(vits=vits, provider="cpu", num_threads=_srv()._threads()),
        rule_fsts=",".join(os.path.join(root, f) for f in v.get("fsts") or () if os.path.isfile(os.path.join(root, f))),
        max_num_sentences=1)
    return sherpa_onnx.OfflineTts(cfg)


_TTS_IDLE_SEC = 600


def _maybe_drop_tts() -> None:
    """空闲 10 分钟卸掉声音模型（约 300MB）。"""
    if time.time() - float(_TTS.get("_at") or 0) >= _TTS_IDLE_SEC:
        _TTS.clear()


def _gen(engine: Any, text: str, speed: float) -> tuple[Any, int]:
    import numpy as np
    audio = engine.generate(text, sid=0, speed=max(0.6, min(1.6, float(speed or 1.0))))
    return np.asarray(audio.samples, dtype=np.float32), int(audio.sample_rate)


def _wav_bytes(samples: Any, rate: int) -> bytes:
    import io as _io
    import wave as _wave

    import numpy as np
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
    buf = _io.BytesIO()
    with _wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


@router.post("/v1/tts")
async def tts(body: TtsBody) -> dict[str, Any]:
    import asyncio
    import base64
    srv = _srv()
    text = (body.text or "").strip()[:_TTS_MAX_CHARS]
    if not text:
        raise HTTPException(status_code=400, detail="空文本")
    lang = (body.lang or "zh").lower()
    v = tts_voice(lang)
    if not v or not tts_present(lang):
        raise HTTPException(status_code=503, detail="本机还没有这个语种的声音")
    key = str(v["dir"])
    if key not in _TTS:
        await srv._eng_make_room(700)          # 容器内存余量不够放声音模型 → 先卸掉空闲的识别模型（不打断正在跑的）
    srv.S.queue += 1
    try:
        async with srv._sem():
            if key not in _TTS:
                try:
                    _TTS.clear()
                    _TTS[key] = await asyncio.to_thread(_build_tts, v)
                except Exception as exc:  # noqa: BLE001
                    print(f"[kbvision] 语音合成模型加载失败: {type(exc).__name__}")
                    raise HTTPException(status_code=503, detail="本机语音合成启动失败") from exc
            srv.S.set("busy")
            srv.S.task = "tts"
            try:
                samples, rate = await asyncio.to_thread(_gen, _TTS[key], text, body.speed)
            except Exception as exc:  # noqa: BLE001
                print(f"[kbvision] 语音合成失败: {type(exc).__name__}")
                raise HTTPException(status_code=502, detail="语音合成失败") from exc
            finally:
                srv.S.last_used = time.time()
                srv.S.set("ready")
                srv.S.task = ""
            srv.S.done += 1
            _TTS["_at"] = time.time()
    finally:
        srv.S.queue -= 1
    asyncio.get_running_loop().call_later(_TTS_IDLE_SEC + 5, _maybe_drop_tts)
    wav = await asyncio.to_thread(_wav_bytes, samples, rate)
    return {"ok": True, "wav_b64": base64.b64encode(wav).decode("ascii"), "sample_rate": rate,
            "seconds": round(len(samples) / max(1, rate), 2)}


# ── 印章和签字检测（只看有没有，不判真假）────────────────────────────────
MARKS_PROMPT = content_text("recognition.marks_prompt")
MARKS_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "required": ["has_seal", "has_signature", "signature_where", "seal_where"],
    "properties": {"has_seal": {"type": "string", "enum": ["yes", "no", "unsure"]},
                   "has_signature": {"type": "string", "enum": ["yes", "no", "unsure"]},
                   "signature_where": {"type": "string", "maxLength": 60},
                   "seal_where": {"type": "string", "maxLength": 60}}}


class ImageBody(BaseModel):
    image_b64: str
    media_type: str = "image/png"


@router.post("/v1/marks")
async def marks(body: ImageBody) -> dict[str, Any]:
    d, _raw = await vl_json(MARKS_PROMPT, body.image_b64, MARKS_SCHEMA, media_type=body.media_type,
                            max_tokens=256, task="marks")
    if d is None:
        raise HTTPException(status_code=502, detail="识别结果不完整")
    ok = ("yes", "no", "unsure")
    return {"ok": True, "has_seal": d.get("has_seal") if d.get("has_seal") in ok else "unsure",
            "has_signature": d.get("has_signature") if d.get("has_signature") in ok else "unsure",
            "signature_where": str(d.get("signature_where") or "")[:60], "seal_where": str(d.get("seal_where") or "")[:60]}


# ── 手写识别（手写单据 / 白板照片）──────────────────────────────────────
HAND_PROMPT = content_text("recognition.handwriting_prompt")
HAND_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["lines"],
    "properties": {"lines": {"type": "array", "maxItems": 200, "items": {
        "type": "object", "additionalProperties": False, "required": ["text", "unsure"],
        "properties": {"text": {"type": "string", "maxLength": 400}, "unsure": {"type": "boolean"}}}}}}


@router.post("/v1/handwriting")
async def handwriting(body: ImageBody) -> dict[str, Any]:
    srv = _srv()
    d, _raw = await vl_json(HAND_PROMPT, body.image_b64, HAND_SCHEMA, media_type=body.media_type,
                            max_tokens=3072, task="handwriting")
    if d is None:
        raise HTTPException(status_code=502, detail="识别结果不完整")
    lines = [{"text": srv.collapse_repeats(str(x.get("text") or "")).strip(), "unsure": bool(x.get("unsure"))}
             for x in (d.get("lines") or []) if isinstance(x, dict)]
    return {"ok": True, "lines": [x for x in lines if x["text"]]}


# ── 图表截图还原数字（只做柱状图 / 折线图·任何 3D 样式都不做）────────────────
CHART_PROMPT = content_text("recognition.chart_restore_prompt")
CHART_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "required": ["chart_type", "title", "unit", "x_labels", "series", "labeled", "unsure"],
    "properties": {
        "chart_type": {"type": "string", "enum": ["bar", "line", "other"]},
        "title": {"type": "string", "maxLength": 120}, "unit": {"type": "string", "maxLength": 30},
        "x_labels": {"type": "array", "maxItems": 120, "items": {"type": "string", "maxLength": 60}},
        "series": {"type": "array", "maxItems": 12, "items": {
            "type": "object", "additionalProperties": False, "required": ["name", "values"],
            "properties": {"name": {"type": "string", "maxLength": 60},
                           "values": {"type": "array", "maxItems": 120,
                                      "items": {"anyOf": [{"type": "number"}, {"type": "null"}]}}}}},
        "labeled": {"type": "boolean"}, "unsure": {"type": "boolean"}}}


@router.post("/v1/chart-data")
async def chart_data(body: ImageBody) -> dict[str, Any]:
    d, _raw = await vl_json(CHART_PROMPT, body.image_b64, CHART_SCHEMA, media_type=body.media_type,
                            max_tokens=3072, task="chart")
    if d is None:
        raise HTTPException(status_code=502, detail="识别结果不完整")
    return {"ok": True, **d}
