"""会议录音分人：shared/diarize.diarize 约定签名、整场统一聚类、短句跟随、合并、失败返回 []。"""
from __future__ import annotations

import base64
import inspect
import io
import wave
from typing import Any

import pytest

from poc_pharma.shared import diarize as dz


def _emb(center: int, i: int) -> list[float]:
    import numpy as np
    rng = np.random.default_rng(center * 100 + i)
    v = np.zeros(32)
    v[center * 8:(center + 1) * 8] = 1.0
    v += rng.normal(0, 0.12, 32)
    return list(v / np.linalg.norm(v))


def test_约定签名不许改() -> None:
    sig = inspect.signature(dz.diarize)
    assert list(sig.parameters) == ["audio_path", "enterprise_id"]
    assert sig.parameters["enterprise_id"].kind is inspect.Parameter.KEYWORD_ONLY
    assert inspect.iscoroutinefunction(dz.diarize)


def test_聚类_三个人按第一次开口编号_类数封顶() -> None:
    seq = [1, 0, 1, 2, 0, 2, 1]
    labels = dz.cluster([_emb(c, i) for i, c in enumerate(seq)])
    assert labels == [0, 1, 0, 2, 1, 2, 0]
    assert len(set(dz.cluster([_emb(c, i) for i, c in enumerate(seq)], max_speakers=2))) == 2
    assert dz.cluster([]) == []


def test_拼段_短句跟前一句_相邻同一人合并_空话丢掉() -> None:
    segs = [
        {"start": 0.0, "end": 3.0, "text": "大家好", "emb": _emb(0, 1)},
        {"start": 3.2, "end": 3.6, "text": "嗯", "emb": None},
        {"start": 4.0, "end": 8.0, "text": "我先说进度", "emb": _emb(0, 2)},
        {"start": 9.0, "end": 12.0, "text": "我补充一点", "emb": _emb(1, 3)},
        {"start": 12.5, "end": 13.0, "text": "  ", "emb": _emb(1, 4)},
        {"start": 20.0, "end": 24.0, "text": "好的散会", "emb": _emb(0, 5)},
    ]
    out = dz.assemble(segs)
    assert [(s["speaker"], s["text"]) for s in out] == [
        ("说话人1", "大家好 嗯 我先说进度"), ("说话人2", "我补充一点"), ("说话人1", "好的散会")]
    assert set(out[0]) == {"speaker", "start", "end", "text"} and out[0]["end"] == 8.0
    assert dz.assemble([{"start": 0, "end": 3, "text": "x", "emb": None}]) == []


def _wav(sec: float) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(sec * 16000))
    return buf.getvalue()


def test_长录音分块_偏移秒数对() -> None:
    parts = dz.split_wav(_wav(25), chunk_sec=10)
    assert [round(o) for o, _ in parts] == [0, 10, 20]


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from poc_pharma.shared import compute_billing, doc_vision
    st: dict[str, Any] = {"posts": 0, "fail": False, "charged": []}
    monkeypatch.setattr(dz, "enabled", lambda _e: True)
    monkeypatch.setattr(dz, "_to_wav16k", lambda p: _wav(25))
    monkeypatch.setattr(dz, "CHUNK_SEC", 10)

    async def _ok(_e: Any) -> bool:
        return True

    async def _post(wav: bytes) -> Any:
        st["posts"] += 1
        if st["fail"]:
            return None
        n = st["posts"]
        return [{"start": 1.0, "end": 4.0, "text": f"第{n}块", "emb": _emb(n % 2, n)}]

    async def _charge(eid: Any, *, images: int = 0, audio_minutes: float = 0.0) -> int:
        st["charged"].append(round(audio_minutes, 2))
        return 0

    monkeypatch.setattr(doc_vision, "billing_ok", _ok)
    monkeypatch.setattr(dz, "_post", _post)
    monkeypatch.setattr(compute_billing, "charge_kb_ai", _charge)
    return st


async def test_整场统一聚类_跨块认出同一人_按秒计识别用量(env: dict[str, Any]) -> None:
    out = await dz.diarize("/tmp/x.m4a", enterprise_id=3)
    assert [(s["speaker"], s["text"], s["start"]) for s in out] == [
        ("说话人1", "第1块", 1.0), ("说话人2", "第2块", 11.0), ("说话人1", "第3块", 21.0)]
    assert env["charged"] == [0.42]


async def test_失败一律空_开关关也空(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    env["fail"] = True
    assert await dz.diarize("/tmp/x.m4a", enterprise_id=3) == []
    monkeypatch.setattr(dz, "enabled", lambda _e: False)
    env["fail"] = False
    assert await dz.diarize("/tmp/x.m4a", enterprise_id=3) == []

    def _boom(_p: str) -> bytes:
        raise RuntimeError("ffmpeg")

    monkeypatch.setattr(dz, "enabled", lambda _e: True)
    monkeypatch.setattr(dz, "_to_wav16k", _boom)
    assert await dz.diarize("/tmp/x.m4a", enterprise_id=3) == []


def test_真名对上_按人归拢_文字稿() -> None:
    segs = [{"speaker": "说话人1", "start": 65, "end": 70, "text": "进度正常"},
            {"speaker": "说话人2", "start": 71, "end": 75, "text": "我来跟"}]
    named = dz.rename_speakers(segs, {"说话人1": "王经理"})
    assert [s["speaker"] for s in named] == ["王经理", "说话人2"]
    assert dz.by_speaker(named) == {"王经理": ["进度正常"], "说话人2": ["我来跟"]}
    assert dz.transcript(segs).splitlines()[0] == "[00:01:05] 说话人1：进度正常"


# ── 识别服务端点（替身模型）────────────────────────────────────────────────────
def test_识别服务_没装分人模型503_装了出每句声纹与转写(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from poc_pharma.shared import kb_vision_server as srv
    from poc_pharma.shared import kbv_extra as kx
    monkeypatch.setattr(kx, "_spk_session", lambda: None)
    c = TestClient(srv.app)
    body = {"wav_b64": base64.b64encode(_wav(3)).decode()}
    assert c.post("/v1/diarize", json=body).status_code == 503
    monkeypatch.setattr(kx, "_spk_session", lambda: object())
    monkeypatch.setattr(kx, "speech_segments", lambda pcm: [(0, 16000), (20000, 40000)])
    monkeypatch.setattr(kx, "embed", lambda p: [1.0, 0.0])

    async def _tm(pcms: list[Any], lang: str, purpose: str) -> list[str]:
        assert purpose == "background" and len(pcms) == 2
        return ["你好", "再见再见再见再见再见"]

    monkeypatch.setattr(kx, "transcribe_many", _tm)
    r = c.post("/v1/diarize", json=body)
    assert r.status_code == 200
    segs = r.json()["segments"]
    assert segs[0] == {"start": 0.0, "end": 1.0, "text": "你好", "emb": [1.0, 0.0]} and segs[1]["start"] == 1.25


async def test_识别服务_分句后转写三轮分流_每种模型只轮一遍(monkeypatch: pytest.MonkeyPatch) -> None:
    import numpy as np

    from poc_pharma.shared import kb_vision_server as srv
    from poc_pharma.shared import kbv_extra as kx
    calls: list[str] = []

    async def _qwen(pcm: Any) -> tuple[str, str]:
        calls.append("qwen")
        return ("hello", "English") if pcm[0] == 2 else ("中文原稿", "Chinese") if pcm[0] == 1 else ("apa", "Malay")

    async def _inproc(model: str, fn: Any, *args: Any) -> str:
        calls.append(model)
        return "火红中文" if model == "firered" else "Selamat pagi"

    monkeypatch.setattr(srv, "_asr_qwen", _qwen)
    monkeypatch.setattr(srv, "_run_inproc", _inproc)
    monkeypatch.setattr(srv, "zh_engine", lambda p: "firered")
    monkeypatch.setattr(srv, "whisper_present", lambda: True)
    pcms = [np.array([1] * 10), np.array([2] * 10), np.array([3] * 10)]
    texts = await kx.transcribe_many(pcms, "", "background")
    assert texts == ["火红中文", "hello", "Selamat pagi"] and calls == ["qwen", "qwen", "qwen", "firered", "whisper"]
