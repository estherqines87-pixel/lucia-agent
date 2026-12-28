"""充值/联系意向端点（面板点检·计费只按积分改写）。

钉死：①kind 文案分清——缺省=充值；旧客户端的 renew 按充值办、pack:<名> 按能力咨询办（厂商群看到的是客户现在能办的事）②
只走厂商渠道 notify_vendor，绝不 notify_oncall（那会推回企业自己飞书=自己通知自己）③诚实回执不谎称已支付。
"""
from __future__ import annotations

import pytest

from poc_pharma import dashboard_api
from poc_pharma.shared import ops_notify

_USER = {"enterprise_id": 7, "account": "boss@x.com", "role": "boss"}


@pytest.fixture
def 捕获厂商通知(monkeypatch):
    sent: list[str] = []

    async def _vendor(msg: str, **k):
        sent.append(msg)
        return True

    async def _oncall(*a, **k):  # 泄漏钉子：企业→厂商请求绝不该走企业自己渠道
        raise AssertionError("renew-request 不该调 notify_oncall")

    monkeypatch.setattr(ops_notify, "notify_vendor", _vendor)
    monkeypatch.setattr(ops_notify, "notify_oncall", _oncall)
    return sent


async def test_默认_充值申请_不再有续费(捕获厂商通知) -> None:
    """原锁「默认=续费 N 个月」改写：服务费取消，缺省 kind=recharge；旧客户端发 renew 也按充值办。"""
    r = await dashboard_api.renew_request(dashboard_api.RenewRequestBody(**{"months": 6}), _USER)
    assert r["ok"] is True and "充值申请" in r["message"] and "续费" not in r["message"]
    assert "已支付" not in r["message"]                # 诚实：只说已提交
    assert 捕获厂商通知 and all("续费" not in m and "个月" not in m for m in 捕获厂商通知)
    r2 = await dashboard_api.renew_request(dashboard_api.RenewRequestBody(**{"kind": "renew"}), _USER)
    assert "充值申请" in r2["message"] and "积分充值" in 捕获厂商通知[-1]


async def test_充值意向(捕获厂商通知) -> None:
    r = await dashboard_api.renew_request(dashboard_api.RenewRequestBody(**{"kind": "recharge"}), _USER)
    assert "充值申请" in r["message"]
    assert any("积分充值" in m for m in 捕获厂商通知)


async def test_旧客户端进化包意向_按能力咨询办(捕获厂商通知) -> None:
    """旧界面发来的 pack:<名> 当能力咨询转厂商。"""
    r = await dashboard_api.renew_request(dashboard_api.RenewRequestBody(**{"kind": "pack:VIP 定制"}), _USER)
    assert "能力咨询" in r["message"] and "进化包" not in r["message"]
    assert any("「VIP 定制」" in m and "进化包" not in m for m in 捕获厂商通知)


async def test_厂商渠道挂了_回执不受影响(monkeypatch) -> None:
    async def _boom(*a, **k):
        raise RuntimeError("webhook down")
    monkeypatch.setattr(ops_notify, "notify_vendor", _boom)
    r = await dashboard_api.renew_request(dashboard_api.RenewRequestBody(**{}), _USER)
    assert r["ok"] is True                             # fire-and-forget：通知失败不炸对客回执


async def test_下载桌面版_不再被当成续费_带上电脑类型(捕获厂商通知) -> None:
    """「下载桌面版」原来落进续费分支=厂商群收到「申请续费 12 个月」。"""
    r = await dashboard_api.renew_request(dashboard_api.RenewRequestBody(**{"kind": "desktop_install:Windows-arm"}), _USER)
    assert "桌面安装包申请" in r["message"] and "续费" not in r["message"]
    assert any("arm64 版" in m and "续费" not in m for m in 捕获厂商通知)
    await dashboard_api.renew_request(dashboard_api.RenewRequestBody(**{"kind": "desktop_install:Windows-x86"}), _USER)
    assert "普通版" in 捕获厂商通知[-1]
    await dashboard_api.renew_request(dashboard_api.RenewRequestBody(**{"kind": "desktop_install:macOS-arm"}), _USER)
    assert "Mac 版" in 捕获厂商通知[-1]
    for k in ("desktop_install", "desktop_install:<script>-x", "desktop_install:Linux-x86"):
        await dashboard_api.renew_request(dashboard_api.RenewRequestBody(**{"kind": k}), _USER)
        assert "发包前请先问" in 捕获厂商通知[-1] and "<script>" not in 捕获厂商通知[-1]
