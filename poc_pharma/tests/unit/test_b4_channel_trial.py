"""渠道试运行。

锁住：① 没开试运行 = 照常（与原来一样）；② 试运行中只接待测试名单，别人的消息不进 AI、只计数；③ 发测试码进名单并收到一句确认；
④ 新接的渠道默认进试运行、已有记录的不动、开关可关；⑤ 结束试运行（正式上线）要再验身；⑥ 缓存库读不到 = 照常；⑦ 接线位置。"""
from __future__ import annotations

import inspect
from typing import Any

import pytest

from poc_pharma.shared import channel_trial as ct
from poc_pharma.tests.unit._stable import stable


class FakeRedis:
    def __init__(self) -> None:
        self.h: dict[str, dict[str, str]] = {}
        self.s: dict[str, set[str]] = {}

    async def hgetall(self, k: str) -> dict[str, str]:
        return dict(self.h.get(k, {}))

    async def hset(self, k: str, mapping: dict[str, str]) -> None:
        self.h.setdefault(k, {}).update({a: str(b) for a, b in mapping.items()})

    async def hincrby(self, k: str, f: str, n: int) -> None:
        d = self.h.setdefault(k, {})
        d[f] = str(int(d.get(f) or 0) + n)

    async def scard(self, k: str) -> int:
        return len(self.s.get(k, set()))

    async def sadd(self, k: str, v: str) -> None:
        self.s.setdefault(k, set()).add(v)

    async def sismember(self, k: str, v: str) -> bool:
        return v in self.s.get(k, set())

    async def exists(self, k: str) -> bool:
        return k in self.h

    async def get(self, k: str) -> str | None:
        return self.kv.get(k) if hasattr(self, "kv") else None

    async def set(self, k: str, v: str) -> None:
        if not hasattr(self, "kv"):
            self.kv: dict[str, str] = {}
        self.kv[k] = str(v)


@pytest.fixture
def r(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    fr = FakeRedis()

    async def _redis() -> FakeRedis:
        return fr
    monkeypatch.setattr(ct, "_r", _redis)
    return fr


class Msg:
    def __init__(self, conv: str, text: str = "你好", channel: str = "telegram") -> None:
        self.channel, self.conversation_id, self.sender_id, self.text = channel, conv, conv, text


class Ad:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_text(self, msg: Any, text: str) -> bool:
        self.sent.append(text)
        return True


async def test_没开试运行_照常(r: FakeRedis) -> None:
    assert await ct.intercept(Ad(), Msg("100")) is False


async def test_试运行_只接待测试名单(r: FakeRedis) -> None:
    st = await ct.start("telegram", by="boss")
    assert st["on"] and len(st["code"]) == 8
    ad = Ad()
    assert await ct.intercept(ad, Msg("100")) is True                      # 真客户：不进 AI
    assert await ct.intercept(ad, Msg("200", st["code"].lower())) is True   # 发测试码：进名单（这条本身不进 AI）
    assert ad.sent == [ct.MSG["joined"]]
    assert await ct.intercept(ad, Msg("200", "报价多少")) is False          # 测试名单：照常
    assert await ct.intercept(ad, Msg("100", "在吗")) is True
    s2 = await ct.state("telegram")
    assert s2["testers"] == 1 and s2["ignored"] == 2
    assert "200" not in stable(r.s)                                            # 会话号只存哈希
    await ct.stop("telegram", by="boss")
    assert await ct.intercept(ad, Msg("100")) is False


async def test_其它渠道不管(r: FakeRedis) -> None:
    await ct.start("telegram")
    assert await ct.intercept(Ad(), Msg("1", channel="feishu")) is False


async def test_新接的渠道默认进试运行(r: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    # 出厂默认改成不自动进（与原来一样接通即接待）；=1 才自动进（默认开不开待定）
    monkeypatch.delenv("CHANNEL_TRIAL_ON_CONNECT", raising=False)
    await ct.on_connected("whatsapp", by="boss")
    assert (await ct.state("whatsapp"))["on"] is False and r.h == {}
    monkeypatch.setenv("CHANNEL_TRIAL_ON_CONNECT", "1")
    await ct.on_connected("whatsapp", by="boss")
    assert (await ct.state("whatsapp"))["on"] is True
    await ct.stop("whatsapp")
    await ct.on_connected("whatsapp")                                       # 已有记录：不再打开
    assert (await ct.state("whatsapp"))["on"] is False
    monkeypatch.setenv("CHANNEL_TRIAL_ON_CONNECT", "0")
    await ct.on_connected("messenger")
    assert (await ct.state("messenger"))["on"] is False


async def test_老渠道重新授权不进试运行_判断不了也当老渠道(r: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    """升级前就在接待的渠道没有试运行记录——重新授权 / 换令牌走一键开通时，原来会被当成「新接的」放进试运行，真客户的消息从此
    没人回。"""
    monkeypatch.setenv("CHANNEL_TRIAL_ON_CONNECT", "1")
    from poc_pharma.channels import base

    async def _snap(ch: str) -> dict[str, Any]:
        return {"last_ok": None, "counts": {}, "last_err": None}
    monkeypatch.setattr(base, "health_snapshot", _snap)
    await ct.on_connected("whatsapp", was_live=True)
    assert (await ct.state("whatsapp"))["on"] is False
    from poc_pharma.channels import connect, creds, router

    class _Ad:
        def __init__(self, ok: bool) -> None:
            self.ok = ok

        def configured(self) -> bool:
            return self.ok

    async def _none(eid: int, ch: str) -> None:
        return None

    async def _rec(eid: int, ch: str) -> dict[str, Any]:
        return {"status": "ok"}

    async def _boom(eid: int, ch: str) -> None:
        raise RuntimeError("down")

    monkeypatch.setattr(creds, "load", _rec)
    assert await connect._was_live(1, "whatsapp") is True                       # 存过连接 = 老渠道
    monkeypatch.setattr(creds, "load", _none)
    monkeypatch.setattr(router, "adapter", lambda ch: _Ad(True))
    assert await connect._was_live(1, "whatsapp") is True                       # 环境变量 / 叠加层已配好 = 老渠道
    monkeypatch.setattr(router, "adapter", lambda ch: _Ad(False))
    assert await connect._was_live(1, "whatsapp") is False                      # 真·第一次接
    monkeypatch.setattr(creds, "load", _boom)
    assert await connect._was_live(1, "whatsapp") is True                       # 判断不了 = 当老渠道（照常接待）
    src = inspect.getsource(connect._save_and_check)
    assert src.index("_was_live(eid, ch)") < src.index("creds.save(eid, ch, record, sec)")   # 保存之前判
    assert "was_live=was_live" in src


async def test_缓存库读不到_照常(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _boom() -> Any:
        raise RuntimeError("down")
    monkeypatch.setattr(ct, "_r", _boom)
    assert await ct.intercept(Ad(), Msg("1")) is False
    assert (await ct.state("telegram"))["on"] is False


def test_接线与权限() -> None:
    from poc_pharma import channel_trial_api as api
    from poc_pharma.channels import connect, router
    src = inspect.getsource(router.process)
    assert src.index("channel_trial.intercept(ad, msg)") < src.index("_handle(ad, msg, mode)")
    assert "channel_trial.on_connected(ch" in inspect.getsource(connect._save_and_check)
    assert "_boss_only_stepup" in inspect.getsource(api.channel_trial_go_live)
    assert "_boss_only" in inspect.getsource(api.channel_trial_view)
