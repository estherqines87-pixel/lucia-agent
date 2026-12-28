"""AI 用语音回答：念之前整理成能念的话、本机合成、价格红线、飞书语音消息、网页朗读接口、识别服务端点。"""
from __future__ import annotations

import base64
import io
import json
import wave
from typing import Any

import pytest

from poc_pharma.shared import tts


def _wav(sec: float = 1.0, rate: int = 22050) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(sec * rate))
    return buf.getvalue()


def test_整理成能念的话_去表格代码网址_截到整句() -> None:
    s = tts.speakable("## 本月情况\n**销售额**上涨。\n| a | b |\n|---|---|\n| 1 | 2 |\n详见 https://x.y/z\n```py\nprint(1)\n```\n- 第一点")
    assert "|" not in s and "**" not in s and "https" not in s and "print" not in s
    assert s.startswith("本月情况，销售额上涨。") and "（链接见文字）" in s and "第一点" in s
    long = "这是一句话。" * 200
    out = tts.speakable(long, limit=50)
    assert out.endswith(tts.MORE_NOTE) and len(out) <= 50 + len(tts.MORE_NOTE)


@pytest.mark.parametrize("text,lang", [("今天的销售额比上月高", "zh"), ("Sales are up this month", "en"),
                                       ("Terima kasih, saya akan semak dan maklumkan anda", "ms")])
def test_猜语种(text: str, lang: str) -> None:
    assert tts.guess_lang(text) == lang


@pytest.fixture()
def local(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from poc_pharma.shared import compute_billing, doc_vision
    st: dict[str, Any] = {"sent": [], "wav": _wav(2.0), "charged": []}
    monkeypatch.setattr(tts, "enabled", lambda _e: True)

    async def _loc(text: str, lang: str) -> bytes | None:
        st["sent"].append((text, lang))
        return st["wav"]

    async def _ok(_e: Any) -> bool:
        return True

    async def _charge(eid: Any, *, images: int = 0, audio_minutes: float = 0.0) -> int:
        st["charged"].append(round(audio_minutes, 3))
        return 0

    monkeypatch.setattr(tts, "_local", _loc)
    monkeypatch.setattr(doc_vision, "billing_ok", _ok)
    monkeypatch.setattr(compute_billing, "charge_kb_ai", _charge)
    return st


async def test_本机合成_按秒数记用量_马来语没本机声音就降级(local: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    r = await tts.synthesize("今天下午三点开会。", enterprise_id=4)
    assert r and r["lang"] == "zh" and r["seconds"] == 2.0 and local["charged"] == [0.033]
    assert await tts.synthesize("Terima kasih, saya akan semak dan maklumkan anda", enterprise_id=4) is None
    monkeypatch.setattr(tts, "enabled", lambda _e: False)
    assert await tts.synthesize("今天下午三点开会。", enterprise_id=4) is None
    assert tts.cloud_configured() is False


async def test_价格红线回归_受管制品价格念之前就抹掉(local: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool

    async def _names() -> set[str]:
        return {"管制甲片"}

    monkeypatch.setattr(kb_tool, "_rx_product_names", _names)
    await tts.synthesize("管制甲片单价 ¥88.00，普通乙 ¥5.00。", enterprise_id=4)
    said = local["sent"][-1][0]
    assert "88" not in said and "【依规不显示】" in said


def test_本机声音登记与识别服务一致() -> None:
    from poc_pharma.shared import kbv_extra
    assert set(tts.LOCAL_LANGS) == {k for k in kbv_extra.TTS_VOICES}
    assert kbv_extra.tts_voice("en") == kbv_extra.tts_voice("zh") and kbv_extra.tts_voice("ms") is None


# ── 飞书语音消息 ───────────────────────────────────────────────────────────────
class _FC:
    mock_mode = True

    def __init__(self) -> None:
        self.calls: list[Any] = []

    async def call_api(self, method: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((method, path, body))
        return {"code": 0}


async def test_飞书_语音来语音去_官方接口发audio(local: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu import voice_reply
    monkeypatch.setattr(tts, "to_opus", lambda wav: b"OggS-fake")
    fc = _FC()
    assert await voice_reply.send_voice(fc, "oc_1", "好的，已经记下了。") is True
    m, path, body = fc.calls[0]
    assert path.startswith("/im/v1/messages") and body["msg_type"] == "audio"
    assert json.loads(body["content"])["file_key"].startswith("file_mock_")
    monkeypatch.setattr(tts, "to_opus", lambda wav: None)
    assert await voice_reply.send_voice(fc, "oc_1", "好的") is False


async def test_飞书_只对语音消息补语音_没有本机声音不发(local: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu import voice_reply
    assert voice_reply.spawn_after_text(_FC(), "oc_1", "回复", message_type="text") is False
    local["wav"] = None
    fc = _FC()
    assert await voice_reply.send_voice(fc, "oc_1", "好的") is False and fc.calls == []


def test_接线_main发完文字回复后补语音() -> None:
    from pathlib import Path

    import poc_pharma.main as m
    src = Path(m.__file__).read_text(encoding="utf-8")
    i = src.index("voice_reply.spawn_after_text(route[\"client\"], chat_id, reply, message_type=mtype,")   # 修复R2· 带发起人
    assert src.rindex('await _send_reply(route["client"], chat_id, reply, as_card=True)', 0, i) < i


# ── 网页朗读接口 ───────────────────────────────────────────────────────────────
def _client(monkeypatch: pytest.MonkeyPatch, role: str = "sales") -> Any:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import poc_pharma.voice_api as va
    from poc_pharma.dashboard_api import current_user

    async def _u() -> dict[str, Any]:
        return {"user_id": 9, "enterprise_id": 2, "role": role}

    app = FastAPI()
    app.include_router(va.router)
    app.dependency_overrides[current_user] = _u
    va._RATE.clear()
    return TestClient(app)


async def test_网页朗读_出wav_没声音503_防刷429_厂商403(local: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.voice_api as va
    c = _client(monkeypatch)
    r = c.post("/api/dashboard/tts", json={"text": "你好，今天有三件事。"})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav" and r.content[:4] == b"RIFF"
    local["wav"] = None
    r = c.post("/api/dashboard/tts", json={"text": "你好"})
    assert r.status_code == 503 and r.json()["detail"] == va.MSG_NO_VOICE
    monkeypatch.setattr(va, "RATE_N", 2)
    assert c.post("/api/dashboard/tts", json={"text": "你好"}).status_code == 429
    assert c.post("/api/dashboard/tts", json={"text": "x", "evil": 1}).status_code == 422
    assert _client(monkeypatch, "vendor").post("/api/dashboard/tts", json={"text": "你好"}).status_code == 403
    st = c.get("/api/dashboard/tts/status").json()
    assert st["local_langs"] == ["zh", "en"] and st["cloud"] is False


# ── 识别服务端点（替身引擎）────────────────────────────────────────────────────
def test_识别服务_没声音503_有声音出wav(monkeypatch: pytest.MonkeyPatch) -> None:
    import numpy as np
    from fastapi.testclient import TestClient

    from poc_pharma.shared import kb_vision_server as srv
    from poc_pharma.shared import kbv_extra as kx
    c = TestClient(srv.app)
    monkeypatch.setattr(kx, "tts_present", lambda lang: False)
    assert c.post("/v1/tts", json={"text": "你好", "lang": "zh"}).status_code == 503
    assert c.post("/v1/tts", json={"text": "  ", "lang": "zh"}).status_code == 400
    monkeypatch.setattr(kx, "tts_present", lambda lang: True)

    class _Audio:
        samples = np.zeros(16000, dtype=np.float32)
        sample_rate = 16000

    class _Eng:
        def generate(self, text: str, sid: int = 0, speed: float = 1.0) -> Any:
            assert speed == 1.6
            return _Audio()

    async def _room(_mb: int) -> None:
        return None

    monkeypatch.setattr(kx, "_build_tts", lambda v: _Eng())
    monkeypatch.setattr(srv, "_eng_make_room", _room)
    kx._TTS.clear()
    r = c.post("/v1/tts", json={"text": "你好", "lang": "en", "speed": 3})
    assert r.status_code == 200 and r.json()["seconds"] == 1.0
    assert base64.b64decode(r.json()["wav_b64"])[:4] == b"RIFF"
    assert kx.tts_voice("ms") is None


def test_转成飞书要的opus_有ffmpeg才跑() -> None:
    import shutil
    if not shutil.which("ffmpeg"):
        pytest.skip("本机没有 ffmpeg")
    out = tts.to_opus(_wav(1.0))
    assert out and out[:4] == b"OggS"
