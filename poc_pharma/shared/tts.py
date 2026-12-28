"""AI 用语音回答：飞书语音消息、开车时听。

**本机优先**：声音在本机识别服务 kbvision 里合成（`/v1/tts`·sherpa-onnx + 签名清单下载的声音模型），一个字节都不出客户
机。**云端语音合成 = 外部服务，还没定** → 这一版不接任何云端：本机没有这个语种的声音（马来语现在就没有）时如实降级。

读之前先把回复整理成「能念的话」：去掉 markdown / 表格 / 代码 / 网址（念出来没意义·写「详细内容见文字」）、截到约 500 字一个整句，
再过一遍价格红线文本侧（rx_scrub·回复本来已经过了出口过滤，这里是双保险）。

开关 `FF_VOICE_REPLY`（企业级·出厂开）：关 = 飞书语音消息不再回语音、网页朗读按钮不出声（浏览器自带朗读不受影响）。
"""
from __future__ import annotations

import base64
import os
import re
import subprocess
import tempfile
from typing import Any

FLAG = "FF_VOICE_REPLY"
MAX_SPEAK_CHARS = int(os.getenv("TTS_MAX_CHARS", "500"))
_TIMEOUT = float(os.getenv("TTS_TIMEOUT", "120"))
MORE_NOTE = "详细内容请看文字。"
LOCAL_LANGS = ("zh", "en")       # 本机已登记声音的语种（与 kbv_extra.TTS_VOICES 一致·锁）


def enabled(eid: int | None) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(eid, FLAG)
    except Exception:  # noqa: BLE001
        return False


def cloud_configured() -> bool:
    """云端语音合成：外部服务，待定 → 这一版恒 False（不调任何外部接口）。"""
    return False


_MALAY_WORDS = re.compile(r"\b(?:dan|yang|untuk|saya|anda|tidak|dengan|ini|itu|boleh|kami|sila|terima kasih)\b", re.I)


def guess_lang(text: str) -> str:
    """回复主要是什么话：汉字多 → zh；拉丁字母里马来语常用词多 → ms；其余 → en。"""
    s = text or ""
    cjk = len(re.findall(r"[一-鿿]", s))
    latin = len(re.findall(r"[A-Za-z]", s))
    if cjk >= max(4, latin // 4):
        return "zh"
    return "ms" if len(_MALAY_WORDS.findall(s)) >= 2 else "en"


def speakable(text: str, limit: int = MAX_SPEAK_CHARS) -> str:
    """回复 → 适合念出来的话（去 markdown / 表格 / 代码 / 网址·截到整句）。"""
    s = text or ""
    s = re.sub(r"```.*?```", "（代码见文字）", s, flags=re.S)
    lines = []
    for ln in s.splitlines():
        t = ln.strip()
        if not t or re.match(r"^\|.*\|$", t) or re.match(r"^[-|:\s]+$", t):
            continue
        t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)
        t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
        t = re.sub(r"https?://\S+", "（链接见文字）", t)
        t = re.sub(r"^#{1,6}\s*|^[>*\-+]\s+|^\d+[.)、]\s*", "", t)
        t = re.sub(r"[*_`~#]+", "", t)
        lines.append(t)
    s = "，".join(x.rstrip("，,") for x in lines if x)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    m = max(cut.rfind(p) for p in "。！？!?；;")
    return (cut[:m + 1] if m > limit // 3 else cut) + MORE_NOTE


async def _safe(text: str) -> str:
    try:
        from poc_pharma.shared import rx_scrub
        return await rx_scrub.scrub_text(text)
    except Exception:  # noqa: BLE001
        return text


async def _local(text: str, lang: str) -> bytes | None:
    from poc_pharma.shared import doc_vision as dv
    url = dv.kbv_url()
    if not url or url.lower() == "off":
        return None
    try:
        import httpx
        async with httpx.AsyncClient(timeout=_TIMEOUT, trust_env=False) as c:
            r = await c.post(f"{url}/v1/tts", json={"text": text, "lang": lang})
        if r.status_code != 200:
            return None
        return base64.b64decode(str(r.json().get("wav_b64") or ""))
    except Exception as exc:  # noqa: BLE001
        print(f"[tts] 本机语音合成失败: {type(exc).__name__}")
        return None


def wav_seconds(wav: bytes) -> float:
    import io
    import wave
    try:
        with wave.open(io.BytesIO(wav), "rb") as w:
            return w.getnframes() / float(w.getframerate() or 1)
    except Exception:  # noqa: BLE001
        return 0.0


def to_opus(wav: bytes) -> bytes | None:
    """wav → ogg/opus（飞书语音消息只认 opus）。ffmpeg 经 media_subprocess 的笼子起。失败 → None。"""
    import shutil
    ff = shutil.which("ffmpeg")
    if not ff:
        return None
    with tempfile.TemporaryDirectory(prefix="tts_") as d:
        src, dst = os.path.join(d, "in.wav"), os.path.join(d, "out.opus")
        with open(src, "wb") as fh:
            fh.write(wav)
        try:
            from poc_pharma.shared import media_subprocess as msp
            r = msp.run([ff, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-ac", "1",
                         "-ar", "16000", "-c:a", "libopus", "-b:a", "24k", "-f", "ogg", dst],
                        capture_output=True, timeout=60, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        if r.returncode != 0 or not os.path.isfile(dst):
            return None
        with open(dst, "rb") as fh:
            return fh.read()


async def synthesize(text: str, *, enterprise_id: int | None, lang: str = "") -> dict[str, Any] | None:
    """回复 → {wav, seconds, lang, text(实际念的)}；开关关 / 本机没这个语种的声音 / 合成失败 → None（调用方降级）。"""
    if not enabled(enterprise_id):
        return None
    words = speakable(text)
    if not words:
        return None
    lg = (lang or guess_lang(words)).lower()
    if lg not in LOCAL_LANGS:
        return None
    words = await _safe(words)
    from poc_pharma.shared import doc_vision as dv
    if not await dv.billing_ok(enterprise_id):
        return None
    async with dv.Metered(enterprise_id):
        wav = await _local(words, lg)
        if wav:
            from poc_pharma.shared import kb_vision
            kb_vision._count(audio_s=wav_seconds(wav))
    if not wav:
        return None
    return {"wav": wav, "seconds": round(wav_seconds(wav), 2), "lang": lg, "text": words}
