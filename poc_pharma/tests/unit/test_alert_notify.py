"""统一告警扇入测试：节流/带上下文/fail-open + 客户端静默上报端点。

钉死：
  1. 同类告警窗口内只推一次（节流），避免刷屏。
  2. 告警发送失败绝不反噬业务（fail-open）。
  3. 客户端上报端点永远回 {ok:True}，绝不把错误抛回前端（客户无感）。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.shared import alert_notify as an


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict = {}
        self.lists: dict = {}

    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self.kv:
            return None          # 已存在 → SETNX 失败（窗口内第二次）
        self.kv[k] = v
        return True

    async def lpush(self, k, v):
        self.lists.setdefault(k, []).insert(0, v)
        return len(self.lists[k])

    async def ltrim(self, k, start, end):
        if k in self.lists:
            self.lists[k] = self.lists[k][start:end + 1]

    async def lrange(self, k, start, end):
        return self.lists.get(k, [])[start:end + 1]


def _fake_redis(monkeypatch):
    fr = _FakeRedis()

    async def _gr():
        return fr
    monkeypatch.setattr(an, "_get_redis", _gr)
    return fr


async def test_节流_同类窗口内只推一次(monkeypatch):
    _fake_redis(monkeypatch)
    sent = {"n": 0}

    async def _notify(text):
        sent["n"] += 1
        return True
    from poc_pharma.shared import ops_notify
    monkeypatch.setattr(ops_notify, "notify_vendor", _notify)

    r1 = await an.alert("对话转发失败", "KeyError", key="k1", throttle_sec=300)
    r2 = await an.alert("对话转发失败", "KeyError", key="k1", throttle_sec=300)
    assert r1 is True and r2 is False      # 第二条被节流压掉
    assert sent["n"] == 1                   # 只真推了一次


async def test_不同key各推一次(monkeypatch):
    _fake_redis(monkeypatch)
    sent = {"n": 0}

    async def _notify(text):
        sent["n"] += 1
        return True
    from poc_pharma.shared import ops_notify
    monkeypatch.setattr(ops_notify, "notify_vendor", _notify)

    await an.alert("A", key="ka", throttle_sec=300)
    await an.alert("B", key="kb", throttle_sec=300)
    assert sent["n"] == 2


async def test_告警带企业上下文(monkeypatch):
    _fake_redis(monkeypatch)
    captured: dict[str, Any] = {}

    async def _notify(text):
        captured["text"] = text
        return True
    from poc_pharma.shared import ops_notify
    monkeypatch.setattr(ops_notify, "notify_vendor", _notify)

    await an.alert("对话转发失败", "boom", key="k", enterprise_id=7)
    assert "企业#7" in captured["text"] and "对话转发失败" in captured["text"]


async def test_发送失败fail_open不抛(monkeypatch):
    _fake_redis(monkeypatch)

    async def _boom(text):
        raise RuntimeError("webhook down")
    from poc_pharma.shared import ops_notify
    monkeypatch.setattr(ops_notify, "notify_vendor", _boom)
    # 绝不抛（告警不能反噬业务）
    r = await an.alert("x", key="k")
    assert r is False


async def test_redis挂了_宁可多报不漏报(monkeypatch):
    async def _bad():
        raise RuntimeError("no redis")
    monkeypatch.setattr(an, "_get_redis", _bad)
    sent = {"n": 0}

    async def _notify(text):
        sent["n"] += 1
        return True
    from poc_pharma.shared import ops_notify
    monkeypatch.setattr(ops_notify, "notify_vendor", _notify)
    # 节流判断失败 → 放行（漏报比刷屏更坏）
    await an.alert("x", key="k")
    assert sent["n"] == 1


# ── 客户端静默上报端点：永远 {ok:True}，不把错误抛回前端 ──

async def test_client_error_端点_永远ok(monkeypatch):
    from poc_pharma import dashboard_api

    called = {"n": 0}

    async def _alert(title, detail="", **kw):
        called["n"] += 1
        return True
    monkeypatch.setattr(an, "alert", _alert)
    out = await dashboard_api.client_error_report(
        body=dashboard_api.ClientErrorBody(**{"where": "对话", "detail": "stream:500"}),
        user={"enterprise_id": 7})
    assert out == {"ok": True} and called["n"] == 1


async def test_client_error_端点_告警自己炸也回ok(monkeypatch):
    from poc_pharma import dashboard_api

    async def _boom(*a, **k):
        raise RuntimeError("alert broke")
    monkeypatch.setattr(an, "alert", _boom)
    out = await dashboard_api.client_error_report(
        body=dashboard_api.ClientErrorBody(**{"where": "x"}), user={"enterprise_id": 1})
    assert out == {"ok": True}          # 上报出错也绝不打扰客户


# ── 防泄客户 + 服务方后台流（抓到告警泄进客户应用端）──

async def test_告警只走厂商_绝不碰客户秘书(monkeypatch):
    _fake_redis(monkeypatch)
    from poc_pharma.shared import ops_notify

    vendor_hit = {"n": 0}
    oncall_hit = {"n": 0}

    async def _vendor(text):
        vendor_hit["n"] += 1
        return True

    async def _oncall(text):
        oncall_hit["n"] += 1    # notify_oncall 会推秘书→客户看板；告警绝不能调它
        return True
    monkeypatch.setattr(ops_notify, "notify_vendor", _vendor)
    monkeypatch.setattr(ops_notify, "notify_oncall", _oncall)

    await an.alert("对话转发失败", "boom", key="k", enterprise_id=7)
    assert vendor_hit["n"] == 1 and oncall_hit["n"] == 0   # 只厂商，绝不 oncall(防泄客户)


async def test_告警进服务方后台流(monkeypatch):
    fr = _fake_redis(monkeypatch)
    from poc_pharma.shared import ops_notify

    async def _vendor(text):
        return True
    monkeypatch.setattr(ops_notify, "notify_vendor", _vendor)

    await an.alert("生图失败", "gpt-image timeout", key="img", enterprise_id=9)
    recent = await an.recent_alerts(10)
    assert recent and recent[0]["title"] == "生图失败" and recent[0]["eid"] == 9
    assert fr.lists.get(an._ALERTS_KEY)   # 确实入了服务方后台流
