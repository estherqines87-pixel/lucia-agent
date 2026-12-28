"""合并：报价单 / 合同 / 回复金额符号按企业本币（shared/ent_currency）——同事服务入口设一次本次请求的币种。没设本币（老板
没选过、也不是新企业按地区推出的）＝ money 照旧按 PRICE_CURRENCY，与改前逐字节一样。"""
import asyncio
import contextvars
import types

import pytest

from poc_pharma.shared import money, service_base


def _run(coro_fn):
    ctx = contextvars.copy_context()
    return ctx.run(lambda: asyncio.new_event_loop().run_until_complete(coro_fn()))


def test_request_currency_overrides_env(monkeypatch):
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)

    async def go():
        assert money.currency() == "CNY"
        money.use_request_currency("MYR")
        return money.currency(), money.symbol(), money.fmt(1234.5)
    assert _run(go) == ("MYR", "RM", money.fmt(1234.5, "MYR"))


def test_request_currency_does_not_leak():
    async def go():
        money.use_request_currency("MYR")
    _run(go)
    assert money.currency() == "CNY" or money.currency() == (__import__("os").getenv("PRICE_CURRENCY") or "CNY").upper()


@pytest.mark.parametrize("source,want", [("set", "MYR"), ("region", "MYR"), ("env", "CNY"), ("default", "CNY")])
def test_entry_only_overrides_when_set_or_region(monkeypatch, source, want):
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    from poc_pharma.shared import ent_currency, tenant

    async def fake_eid(chat_id=None, operator=None):
        return 19

    async def fake_resolve(eid):
        return {"currency": "MYR", "source": source, "region": ""}
    monkeypatch.setattr(tenant, "current_eid", fake_eid)
    monkeypatch.setattr(ent_currency, "resolve", fake_resolve)

    async def go():
        await service_base._apply_ent_currency(types.SimpleNamespace(chat_id="dash:19:7:c", operator=""))
        return money.currency()
    assert _run(go) == want


def test_entry_never_raises(monkeypatch):
    from poc_pharma.shared import tenant

    async def boom(chat_id=None, operator=None):
        raise RuntimeError("x")
    monkeypatch.setattr(tenant, "current_eid", boom)

    async def go():
        money.use_request_currency("MYR")
        await service_base._apply_ent_currency(types.SimpleNamespace(chat_id="dash:19:7:c", operator=""))
        return money.currency()
    assert _run(go) == "CNY"
