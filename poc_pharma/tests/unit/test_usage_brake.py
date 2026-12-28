# ruff: noqa: N802
"""用量异常刹车：7 天基线判定 / 限流不断供 / 结构化拒绝 / 一键解除 / 客户端人话 / fail-open。"""
from __future__ import annotations

import re

import pytest

from poc_pharma.tests.unit.patrol_fake_redis import FakeRedis


@pytest.fixture
def quiet(monkeypatch):
    """把告警/事件的副作用收进列表。"""
    from poc_pharma.shared import alert_notify
    sent: list = []

    async def _alert(title, detail="", **kw):
        sent.append((title, detail, kw))
        return True
    monkeypatch.setattr(alert_notify, "alert", _alert)
    return sent


class _Hdrs(dict):
    def get(self, k, d=None):
        return super().get(k.lower(), d)


class _BrakeError(Exception):
    status_code = 429

    def __init__(self):
        super().__init__("Error code: 429")

        class _R:
            headers = _Hdrs({"x-qk-brake": "usage"})
        self.response = _R()


def test_客户端识别_重试层出人话_降级链不白打(monkeypatch):
    from poc_pharma.shared import llm_fallback, llm_retry, usage_brake_client
    called: list = []
    monkeypatch.setattr(usage_brake_client, "notify_boss_nowait", lambda: called.append(1))
    e = _BrakeError()
    assert usage_brake_client.is_brake_error(e)
    assert usage_brake_client.is_brake_error(Exception("...[usage_brake]..."))
    assert not usage_brake_client.is_brake_error(Exception("Error code: 429 rate limit"))
    fb = llm_retry._account_level_fallback(e)
    assert fb == llm_retry._BRAKE_FALLBACK and called == [1]
    assert not re.search(r"\d", fb) and "token" not in fb.lower()
    assert llm_fallback._is_retryable(e) is False
    plain = Exception("x")
    plain.status_code = 429  # type: ignore[attr-defined]
    assert llm_fallback._is_retryable(plain) is True     # 普通 429 照旧降级重试


async def test_老板通知每小时最多一次_只积分口径(monkeypatch):
    from poc_pharma.shared import secretary_outbox, tenant, usage_brake_client, webauth
    r = FakeRedis()

    async def _gr():
        return r
    sent: list = []

    async def _notify(text, from_agent="team", eid=None):
        sent.append((text, eid))
        return True

    async def _own():
        return 3
    monkeypatch.setattr(webauth, "_get_redis", _gr)
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _notify)
    monkeypatch.setattr(tenant, "own_eid", _own)
    assert await usage_brake_client.notify_boss_once() is True
    assert await usage_brake_client.notify_boss_once() is False
    assert len(sent) == 1 and sent[0][1] == 3
    txt = sent[0][0]
    for bad in ("token", "Token", "模型", "Claude", "美元", "$"):
        assert bad not in txt
    assert not re.search(r"\d{2,}", txt)


async def test_非投射实例不受刹车_面板状态恒未限流(monkeypatch):
    from poc_pharma.shared import usage_brake_client
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    assert await usage_brake_client.status() == {"active": False}
    assert (await usage_brake_client.release())["ok"] is True
