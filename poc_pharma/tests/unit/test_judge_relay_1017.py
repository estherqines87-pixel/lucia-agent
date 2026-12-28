"""判断引擎经中央中继——行为锁。

原来：钥匙只在中央、没下发、没中继 → 客户机上 16 个判断落点全部静默。
现在：客户机本机没钥匙但接着中央 → 同一份判断题发中央 /judge/ask，中央拿钥匙问、按企业扣积分
（不足 1 分先累计），客户机本地不扣（投射客户端=中央唯一计费方）。任何失败 fail-open 回原路。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import judge

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def customer_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.delenv("JEV_RELAY", raising=False)
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://llm.example.com/")
    monkeypatch.setenv("SOUL_TOKEN", "inst-tok-123")


def test_客户机没钥匙接着中央_走中继(customer_env: None) -> None:
    assert judge.relaying() is True and judge.configured() is True


def test_有钥匙永远直连_不转给自己(customer_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TYPESAFE_API_KEY", "k")
    assert judge.relaying() is False and judge.configured() is True


def test_关中继或没接中央_静默(customer_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JEV_RELAY", "0")
    assert judge.relaying() is False and judge.configured() is False
    monkeypatch.delenv("JEV_RELAY")
    monkeypatch.delenv("SOUL_REMOTE_URL")
    assert judge.configured() is False


class _Resp:
    status_code = 200

    def json(self) -> dict:
        return {"answers": {"q": {"type": "noul", "noul": 0.9}}, "usage": {"input_tokens": 300}}


class _Client:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def post(self, url: str, json: dict, timeout: float, headers: dict) -> _Resp:
        self.calls.append({"url": url, "json": json, "timeout": timeout, "headers": headers})
        return _Resp()


async def test_中继发到中央_带实例令牌不带厂商钥匙(customer_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    c = _Client()
    monkeypatch.setitem(judge._client_box, "c", c)
    data = await judge._post({"state": "x", "questions": {}}, 2.5)
    assert data["usage"]["input_tokens"] == 300
    call = c.calls[0]
    assert call["url"] == "https://llm.example.com/judge/ask"
    assert call["headers"].get("x-instance-token") == "inst-tok-123"
    assert "Authorization" not in call["headers"], "客户机不会有厂商钥匙，也不许拿实例令牌冒充"


async def test_中继多给往返余量_本地记零分用量不扣(customer_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def _post(payload: dict, timeout: float) -> dict:
        seen["timeout"] = timeout
        return {"answers": {"q": {"type": "noul", "noul": 0.9}}, "usage": {"input_tokens": 300}}

    acc: list[tuple] = []
    monkeypatch.setattr(judge, "_post", _post)
    monkeypatch.setattr(judge, "_account", lambda slot, it: acc.append((slot, it)))
    monkeypatch.setitem(judge._BREAKER, "until", 0.0)
    v = await judge.ask("客户说想退货", {"q": judge.noul("要不要转人工")}, slot="concierge_spam")
    assert v.ok and seen["timeout"] == pytest.approx(judge._TIMEOUT_DEFAULT + judge._RELAY_EXTRA)
    assert acc == [("concierge_spam", 300)], "本地仍记一行用量（投射客户端 usage_tracker 不扣分）"
    from poc_pharma.shared import points
    assert points.is_projection_client() is True


# ── 中央侧 ────────────────────────────────────────────────────────────────────
class _Redis:
    def __init__(self) -> None:
        self.store: dict[str, float] = {}

    async def incrbyfloat(self, k: str, amt: float) -> float:
        self.store[k] = float(self.store.get(k, 0)) + float(amt)
        return self.store[k]

    async def incr(self, k: str) -> int:
        self.store[k] = float(self.store.get(k, 0)) + 1
        return int(self.store[k])

    async def expire(self, k: str, s: int) -> None:
        return None

    async def eval(self, script: str, nkeys: int, key: str, arg: str) -> int:   # 模拟 points._ACCRUE_LUA
        v = await self.incrbyfloat(key, float(arg))
        w = int(v // 1)
        if w >= 1:
            await self.incrbyfloat(key, -w)
        return w


class _Req:
    def __init__(self, body: Any, raw: bytes | None = None) -> None:
        import json as _j
        self._raw = raw if raw is not None else _j.dumps(body).encode()
        self.headers = {"content-length": str(len(self._raw))}

    async def stream(self):  # type: ignore[no-untyped-def]
        for i in range(0, len(self._raw), 65536):
            yield self._raw[i:i + 65536]


def test_今日积分中继时不显示假零() -> None:
    d = (ROOT / "poc_pharma/dashboard_api.py").read_text(encoding="utf-8")
    assert "if judge.relaying():\n        points_today = None" in d and '"relay": judge.relaying(),' in d
    for f in ("frontend/src/ModuleDetail.tsx", "frontend/src/LiquidModules.tsx"):
        assert '{td0.points != null ? <CountUp' in (ROOT / f).read_text(encoding="utf-8"), f


async def test_中继回非200计入熔断_三次后一分钟不再发(customer_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    class _R503:
        status_code = 503

        def json(self) -> dict:
            return {}

    class _C:
        n = 0

        async def post(self, *a: Any, **k: Any) -> _R503:
            _C.n += 1
            return _R503()

    monkeypatch.setitem(judge._client_box, "c", _C())
    monkeypatch.setitem(judge._BREAKER, "until", 0.0)
    monkeypatch.setitem(judge._BREAKER, "fails", 0)
    q = {"q": judge.noul("?")}
    for _ in range(3):
        v = await judge.ask("x", q, slot="risk")
        assert not v.ok and v.error == "RelayUnavailableError"
    v = await judge.ask("x", q, slot="risk")
    assert v.error == "circuit" and _C.n == 3, "熔断打开后不再发请求（走原路）"


def test_单测默认关中继_防顺序相关熔断污染() -> None:
    c = (ROOT / "poc_pharma/tests/conftest.py").read_text(encoding="utf-8")
    assert 'os.environ.setdefault("JEV_RELAY", "0")' in c


async def test_请求本身有问题不计熔断_中央不可用才计(customer_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """400（题数超限等）只让这一次回原路；401/402/403/429/5xx 才计入熔断。"""
    codes = iter([400, 400, 400, 400, 503])

    class _R:
        def __init__(self, c: int) -> None:
            self.status_code = c

        def json(self) -> dict:
            return {}

    class _C:
        async def post(self, *a: Any, **k: Any) -> _R:
            return _R(next(codes))

    monkeypatch.setitem(judge._client_box, "c", _C())
    monkeypatch.setitem(judge._BREAKER, "until", 0.0)
    monkeypatch.setitem(judge._BREAKER, "fails", 0)
    q = {"q": judge.noul("?")}
    for _ in range(4):
        v = await judge.ask("x", q, slot="memory")
        assert v.error == "RuntimeError"
    assert judge._BREAKER["fails"] == 0
    v = await judge.ask("x", q, slot="memory")
    assert v.error == "RelayUnavailableError" and judge._BREAKER["fails"] == 1


async def test_公网客服落点标来源_题干也脱敏(customer_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    c = _Client()
    monkeypatch.setitem(judge._client_box, "c", c)
    monkeypatch.setitem(judge._BREAKER, "until", 0.0)
    await judge.ask("访客说话", {"q": judge.noul("客户手机 13812345678 要转人工吗")}, slot="kefu")
    await judge.ask("内部", {"q": judge.choice("选", {"a": "邮箱 a@b.com 的那条", "b": "其它"})}, slot="risk")
    assert c.calls[0]["headers"]["x-qk-judge-src"] == "public"
    assert c.calls[1]["headers"]["x-qk-judge-src"] == "internal"
    assert "13812345678" not in str(c.calls[0]["json"]) and "a@b.com" not in str(c.calls[1]["json"])
    assert judge._SLOT_CTX.get() == "", "落点上下文用完要还原"
