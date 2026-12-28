"""D5-6 各国按当地货币收款与显示。

锁：① 地区 → 当地货币对照表与公司所在地区清单是同一套 12 个；每个币种都在金额换算表里；② 带地区参数：只给当地货币的档位与
支持这个币种的支付方式；这个币种没有档位 / 没有支付方式 → 「该地区在线充值暂未开放，请联系服务方」，一个别的币种都不给
（**绝不回落人民币**）；认不出地区 → 请先选，不默认成某一国；③ 不带地区参数（旧版客户机）= 与原来逐字段相同；
④ 下单：带了地区就只许当地货币（换币种 / 认不出地区都拒），金额与积分照旧只取服务端档位表；⑤ 人民币以外没有任何默认价
（不自己编）；⑥ 客户侧：地区以本机存的为准（浮层里选的 > 对话里说的公司所在地区 > 空）、不信前端传的币种；设置只老板 + 再验身；
⑦ 网关路由把地区参数原样交给中央判定。
"""
from __future__ import annotations

import inspect
from typing import Any

import pytest

from poc_pharma.shared import billing_region, market_region

_MYR = [{"package_id": "cny100", "currency": "CNY", "amount_minor": 10000, "points": 10000, "active": True, "sort": 0},
        {"package_id": "p1", "currency": "MYR", "amount_minor": 5000, "points": 8000, "active": True, "sort": 1},
        {"package_id": "p2", "currency": "MYR", "amount_minor": 20000, "points": 34000, "active": True, "sort": 2},
        {"package_id": "old", "currency": "SGD", "amount_minor": 3000, "points": 9000, "active": False, "sort": 3}]


# ═══ ⑥ 客户侧 ═══
class _KV:
    def __init__(self) -> None:
        self.d: dict[str, str] = {}

    async def get(self, k: str) -> Any:
        return self.d.get(k)

    async def set(self, k: str, v: str) -> None:
        self.d[k] = v

    async def delete(self, k: str) -> None:
        self.d.pop(k, None)


@pytest.fixture
def kv(monkeypatch: pytest.MonkeyPatch) -> _KV:
    from poc_pharma.shared import tenant, webauth
    k = _KV()

    async def _r() -> _KV:
        return k

    async def _single() -> bool:
        return False
    monkeypatch.setattr(webauth, "_get_redis", _r)
    monkeypatch.setattr(tenant, "is_multi_tenant", _single)
    return k


async def test_地区取法_浮层选的优先_其次对话里说的_全球不算_都没有是空(kv: _KV) -> None:
    assert await billing_region.get(5) == ""                                    # 都没有：空（不默认中国）
    await market_region.set_enterprise_region(5, "GLOBAL")
    assert await billing_region.get(5) == ""                                    # 「全球」不是一个国家
    await market_region.set_enterprise_region(5, "MY")
    assert await billing_region.get(5) == "MY"
    assert await billing_region.set_region(5, "sg") == "SG"
    assert await billing_region.get(5) == "SG"                                  # 浮层里选的优先
    assert await market_region.enterprise_region(5) == "MY"                     # 不动联网查询的地区范围
    assert await billing_region.get(6) == ""                                    # 按企业分开
    for bad in ("", "GLOBAL", "XX", "CNY"):
        with pytest.raises(ValueError):
            await billing_region.set_region(5, bad)
    assert [c["code"] for c in billing_region.choices()] == list(market_region.REGIONS)


async def test_单租户客户机_对话里设的本机键也认(kv: _KV) -> None:
    await market_region.set_enterprise_region(None, "SG")
    assert await billing_region.get(9) == "SG"


async def test_客户侧接口_私有化经中央转_带地区_名字本机补(kv: _KV, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import commerce_api
    from poc_pharma.shared import commerce_client as cc
    sent: list[Any] = []

    async def fake_call(method: str, path: str, **kw: Any) -> tuple[int, Any]:
        sent.append((method, path, kw.get("params"), kw.get("json")))
        if method == "POST":
            return 200, {"ok": True, "order_no": "LP20261120ABCDEFGHJK"}
        return 200, {"enabled": True, "channels": [], "packages": [], "region": "SG", "currency": "SGD", "region_open": False,
                     "note": "该地区在线充值暂未开放，请联系服务方"}
    monkeypatch.setattr(cc, "relays", lambda: True)
    monkeypatch.setattr(cc, "call", fake_call)
    await billing_region.set_region(5, "SG")
    user = {"enterprise_id": 5, "user_id": 7, "role": "boss", "account": "13800000000"}
    v = await commerce_api.pay_channels(user)
    assert sent[0][:3] == ("GET", "/pay/channels", {"region": "SG"})
    assert v["region_name"] == "新加坡" and v["region_open"] is False
    await commerce_api.pay_create(commerce_api.PayOrderBody(package_id="p", channel="card", currency="CNY"), user)
    assert sent[1][3]["region"] == "SG"                                           # 地区取本机存的，不取前端的


def test_设置地区只老板加再验身_留痕_只存本机() -> None:
    from poc_pharma import commerce_api
    src = inspect.getsource(commerce_api.pay_set_region)
    assert "Depends(_boss_only_stepup)" in src and 'log_decision("pay_region_set"' in src and "cc.call" not in src
    assert "Depends(_boss_only)" in inspect.getsource(commerce_api.pay_channels)
