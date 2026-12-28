# ruff: noqa: N802
"""E4（英文客户实测）：界面金额按企业本币显示——马来西亚企业的经营概览 / 营收图 / 待批单 / 团队动态原来一律「¥」。

锁：
① 后端 `shared/ent_currency`：存量企业没设过 = CNY（对话里设了地区也不变 = 与改前逐字节一样）；这一版之后新开通的企业
   按公司所在地区推（全球 / 清单外推不出 → CNY）；老板设定 > 本机 PRICE_CURRENCY > 新企业地区推断 > CNY；读不到缓存库不抛；
   单企业部署同时写本机键；地区 → 本币对照与中央 pay_core 同一套；开通企业时打「新企业」标记。
② 接口：/api/auth/me 带 currency（所有角色）；GET /api/dashboard/currency 老板 + 经理（经理只读）；POST 只老板、认不出 400、
   多租户认不出企业 403、改动留痕；改币种不换算任何金额（接口只存一个代码）。
前端（money.ts / 两壳 / 设置页）的锁在 test_e4_money_ui.py。
"""
from __future__ import annotations

import inspect
from typing import Any

import pytest

from poc_pharma.shared import ent_currency as ec
from poc_pharma.shared import market_region
from poc_pharma.tests.unit.test_webauth import fake_db  # noqa: F401 - 复用企业注册的假库夹具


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

    async def _multi() -> bool:   # 默认按中央多租户（按企业分开·不写本机键）；单企业部署的用例自己改
        return True
    monkeypatch.setattr(webauth, "_get_redis", _r)
    monkeypatch.setattr(tenant, "is_multi_tenant", _multi)
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    return k


# ── ① 后端取值顺序 ──────────────────────────────────────────────────────────────────────────────
async def test_存量企业没设过_人民币_对话里设了地区也不变(kv: _KV) -> None:
    assert await ec.resolve(7) == {"currency": "CNY", "source": "default", "region": ""}
    await market_region.set_enterprise_region(7, "MY")
    assert await ec.currency(7) == "CNY"                                      # 存量企业不打标 = 照旧人民币（逐字节同改前）
    assert await ec.currency(None) == "CNY"


async def test_新开通企业_按公司所在地区推_全球不算_推不出人民币(kv: _KV) -> None:
    await ec.mark_new(9)
    assert await ec.resolve(9) == {"currency": "CNY", "source": "default", "region": ""}   # 地区还不知道
    await market_region.set_enterprise_region(9, "GLOBAL")
    assert await ec.currency(9) == "CNY"                                      # 「全球」不是一个国家
    await market_region.set_enterprise_region(9, "MY")
    assert await ec.resolve(9) == {"currency": "MYR", "source": "region", "region": "MY"}
    await market_region.set_enterprise_region(9, "JP")
    assert await ec.currency(9) == "JPY"
    await market_region.set_enterprise_region(9, "GB")
    assert await ec.currency(9) == "GBP"                                      # 英国 → 英镑
    await market_region.set_enterprise_region(9, None)
    from poc_pharma.shared import billing_region
    await billing_region.set_region(9, "SG")                                  # 充值浮层里选的国家也算公司所在地区
    assert await ec.currency(9) == "SGD"
    assert await ec.currency(10) == "CNY"                                     # 按企业分开


async def test_老板设定优先_空串清掉_认不出拒_小写与RMB都认(kv: _KV) -> None:
    await ec.mark_new(3)
    await market_region.set_enterprise_region(3, "MY")
    assert await ec.set_currency(3, "usd") == "USD"
    assert await ec.resolve(3) == {"currency": "USD", "source": "set", "region": ""}
    assert await ec.set_currency(3, "RMB") == "CNY"
    assert await ec.set_currency(3, "") == "MYR"                              # 清掉 → 回到默认取法（新企业按地区）
    assert "ent_currency:3" not in kv.d
    for bad in ("CHF", "XX", "¥", "人民币", "MYRR"):                           # E6-3 起英镑认得（换成清单外的瑞郎）
        with pytest.raises(ValueError):
            await ec.set_currency(3, bad)
    assert [c["code"] for c in ec.choices()] == list(ec.CURRENCIES)
    assert set(ec.CURRENCIES) == {"CNY", "MYR", "SGD", "USD", "EUR", "GBP", "AUD", "HKD", "TWD", "THB", "IDR", "VND",
                                  "PHP", "JPY", "KRW"}


async def test_本机价格币种配置_没设过时用它_老板设定仍优先_配坏了不认(kv: _KV, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRICE_CURRENCY", "myr")
    assert await ec.resolve(4) == {"currency": "MYR", "source": "env", "region": ""}
    await ec.set_currency(4, "SGD")
    assert await ec.currency(4) == "SGD"
    monkeypatch.setenv("PRICE_CURRENCY", "CHF")
    assert await ec.currency(5) == "CNY"
    monkeypatch.setenv("PRICE_CURRENCY", "RMB")
    assert await ec.resolve(5) == {"currency": "CNY", "source": "env", "region": ""}


async def test_单企业部署_同时写本机键_没有请求上下文也读得到(kv: _KV, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import tenant

    async def _single() -> bool:
        return False
    monkeypatch.setattr(tenant, "is_multi_tenant", _single)
    await ec.set_currency(1, "MYR")
    assert kv.d["ent_currency:1"] == "MYR" and kv.d["ent_currency:self"] == "MYR"
    assert await ec.currency(None) == "MYR"
    await ec.mark_new(1)
    assert kv.d["ent_currency:auto:1"] == "1" and kv.d["ent_currency:auto:self"] == "1"
    await ec.set_currency(1, "")
    assert "ent_currency:self" not in kv.d and "ent_currency:1" not in kv.d


async def test_缓存库读不到_当没设过_不抛(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import webauth

    async def _boom() -> Any:
        raise ConnectionError("down")
    monkeypatch.setattr(webauth, "_get_redis", _boom)
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    assert await ec.resolve(1) == {"currency": "CNY", "source": "default", "region": ""}
    await ec.mark_new(1)                                                      # 打标失败不抛（不影响开通）


async def test_开通企业打新企业标记_失败不影响开通(kv: _KV, fake_db: dict) -> None:  # noqa: F811
    from poc_pharma.shared import webauth
    r = await webauth.create_enterprise("示例贸易", "13800138000", "Pw1!pass", boss_name="张三")
    eid = r["enterprise"]["enterprise_id"]
    assert kv.d.get(f"ent_currency:auto:{eid}") == "1"
    await market_region.set_enterprise_region(eid, "MY")
    assert await ec.currency(eid) == "MYR"
    bad = await webauth.create_enterprise("", "13800138001", "Pw1!pass")      # 没建成的不打标
    assert "error" in bad and len([k for k in kv.d if k.startswith("ent_currency:auto:")]) == 1


# ── ② 接口 ─────────────────────────────────────────────────────────────────────────────────────
async def test_me带本币_读不到不带(kv: _KV, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as d
    await ec.set_currency(2, "MYR")
    me = await d.auth_me(user={"account": "a@b.com", "role": "sales", "enterprise_id": 2})
    assert me["currency"] == "MYR"                                            # 员工也要显示金额 → 所有角色都带
    me = await d.auth_me(user={"account": "a@b.com", "role": "boss", "enterprise_id": 8})
    assert me["currency"] == "CNY"

    async def _boom(_eid: Any) -> str:
        raise RuntimeError("x")
    monkeypatch.setattr(ec, "currency", _boom)
    me = await d.auth_me(user={"account": "a@b.com", "role": "boss", "enterprise_id": 8})
    assert "currency" not in me                                               # 读不到不带 → 前端按人民币（= 改前）


async def test_设置接口_老板可改_经理只读_认不出400_多租户无企业403_留痕(kv: _KV, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import observability, tenant
    logs: list[tuple[str, dict]] = []
    monkeypatch.setattr(observability, "log_decision", lambda ev, **kw: logs.append((ev, kw)))
    boss = {"user_id": 11, "role": "boss", "enterprise_id": 5}
    mgr = {"user_id": 12, "role": "manager", "enterprise_id": 5}
    g = await d.get_ent_currency(user=mgr)
    assert g["currency"] == "CNY" and g["source"] == "default" and g["can_edit"] is False
    assert [c["code"] for c in g["choices"]] == list(ec.CURRENCIES)
    r = await d.set_ent_currency(d.EntCurrencySetBody(currency="myr"), user=boss)
    assert r["ok"] and r["currency"] == "MYR" and r["source"] == "set" and r["can_edit"] is True
    assert (await d.get_ent_currency(user=mgr))["currency"] == "MYR"
    assert logs == [("ent_currency_set", {"enterprise_id": 5, "old": "CNY", "new": "MYR", "cleared": False, "by_uid": 11})]
    with pytest.raises(HTTPException) as ei:
        await d.set_ent_currency(d.EntCurrencySetBody(currency="CHF"), user=boss)
    assert ei.value.status_code == 400 and ei.value.detail == "不认识这个币种"
    assert kv.d["ent_currency:5"] == "MYR"                                    # 认不出不动原值
    r = await d.set_ent_currency(d.EntCurrencySetBody(currency=""), user=boss)
    assert r["currency"] == "CNY" and r["source"] == "default" and logs[-1][1]["cleared"] is True
    with pytest.raises(HTTPException) as ei:
        await d.set_ent_currency(d.EntCurrencySetBody(currency="MYR"), user={"user_id": 1, "role": "boss", "enterprise_id": None})
    assert ei.value.status_code == 403 and not any(k.endswith(":self") for k in kv.d)

    async def _single() -> bool:
        return False
    monkeypatch.setattr(tenant, "is_multi_tenant", _single)
    r = await d.set_ent_currency(d.EntCurrencySetBody(currency="SGD"), user={"user_id": 1, "role": "boss", "enterprise_id": 1})
    assert r["currency"] == "SGD" and kv.d["ent_currency:self"] == "SGD"


async def test_设置接口_角色门_经理与员工改不了_员工读不到() -> None:
    from fastapi import HTTPException

    from poc_pharma import dashboard_api as d
    get_dep = inspect.signature(d.get_ent_currency).parameters["user"].default.dependency
    set_dep = inspect.signature(d.set_ent_currency).parameters["user"].default.dependency
    assert get_dep is d._biz_viewer and set_dep is d._boss_only
    for role in ("manager", "sales", "default"):
        with pytest.raises(HTTPException) as ei:
            await set_dep(user={"role": role})
        assert ei.value.status_code == 403
    with pytest.raises(HTTPException):
        await get_dep(user={"role": "sales"})
    assert (await get_dep(user={"role": "manager"}))["role"] == "manager"
    src = inspect.getsource(d.set_ent_currency)
    assert "set_currency(eid, code)" in src and "convert" not in src and "rate" not in src   # 只存代码，不换算任何金额
