"""企业本币（英文客户实测：马来西亚企业的界面金额一律显示「¥」）。

只管**界面上金额用什么符号和写法**——改币种绝不换算金额：数据本身按什么币种录入就是什么，这里只换显示。
积分不是货币，不受它影响（积分口径照旧）。

取值顺序（`resolve`）：
  1. 老板在设置里选过的（`ent_currency:{企业}`）；
  2. 本机配过的价格币种 `PRICE_CURRENCY`（shared/money·报价单等文件早就按它出符号；没配就跳过）；
  3. 这一版之后**新开通**的企业（开通时 `mark_new` 打了标记）：按公司所在地区推（shared/market_region，
     对话里说过「我们公司在马来西亚」→ MYR；没说过再看充值浮层里选的国家）；推不出跳过；
  4. 都没有 → CNY。**存量企业没设过 = CNY = 与改前逐字节一样**（地区推断只给新企业，不改存量企业的显示）。

存储：与 market_region / billing_region 同一种企业级设置（本机缓存库按企业一个键·不加表·不加迁移）。
单企业部署（客户机）同时写一份本机键（`ent_currency:self`），没有请求上下文的地方也读得到。
读不到缓存库 = 当没设过（不抛）。
"""
from __future__ import annotations

from typing import Any

DEFAULT = "CNY"

# 代码 → 中文名（界面再按语言翻）。顺序 = 设置页下拉框的顺序。与价格红线多币种已认的写法对齐（shared/price_patterns）。
CURRENCIES: dict[str, str] = {
    "CNY": "人民币",
    "MYR": "马来西亚令吉",
    "SGD": "新加坡元",
    "USD": "美元",
    "EUR": "欧元",
    "GBP": "英镑",
    "AUD": "澳元",
    "HKD": "港币",
    "TWD": "新台币",
    "THB": "泰铢",
    "IDR": "印尼盾",
    "VND": "越南盾",
    "PHP": "菲律宾比索",
    "JPY": "日元",
    "KRW": "韩元",
}
_ALIAS = {"RMB": "CNY"}

# 公司所在地区（market_region.REGIONS）→ 本币。与中央 gateway/pay_core.REGION_CURRENCY 同一套对照（有锁·现在逐项相同）；
# 英国 → GBP（只给新开通的企业按地区推·存量企业老板自己选·不自动推）。客户镜像没有 gateway，所以这里放一份。
REGION_CURRENCY: dict[str, str] = {
    "CN": "CNY", "MY": "MYR", "SG": "SGD", "ID": "IDR", "TH": "THB", "VN": "VND", "PH": "PHP",
    "JP": "JPY", "KR": "KRW", "US": "USD", "GB": "GBP", "AU": "AUD",
}

_PREFIX = "ent_currency:"
_AUTO = "ent_currency:auto:"


def _key(eid: Any) -> str:
    return f"{_PREFIX}{int(eid)}" if eid is not None else f"{_PREFIX}self"


def _auto_key(eid: Any) -> str:
    return f"{_AUTO}{int(eid)}" if eid is not None else f"{_AUTO}self"


def valid(code: Any) -> str:
    """认得的本币代码（大写）；认不出 → 空串。"""
    c = str(code or "").strip().upper()
    c = _ALIAS.get(c, c)
    return c if c in CURRENCIES else ""


def choices() -> list[dict[str, str]]:
    return [{"code": c, "name": n} for c, n in CURRENCIES.items()]


def from_region(region: Any) -> str:
    return REGION_CURRENCY.get(str(region or "").strip().upper(), "")


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


async def _get(key: str) -> str:
    try:
        v = await (await _redis()).get(key)
    except Exception:  # noqa: BLE001 - 读不到缓存库 = 当没设过
        return ""
    return v.decode() if isinstance(v, bytes) else str(v or "")


async def _single_tenant() -> bool:
    try:
        from poc_pharma.shared import tenant
        return not await tenant.is_multi_tenant()
    except Exception:  # noqa: BLE001
        return False


def _env_currency() -> str:
    """本机配过的 PRICE_CURRENCY（没配 → 空串；配了认不出 → 空串）。"""
    import os
    return valid(os.getenv("PRICE_CURRENCY") or "")


async def _region_of(eid: Any) -> str:
    """公司所在地区（只认清单里的国家·「全球」不算）：对话里设的 → 单企业部署的本机键 → 充值浮层选的。"""
    try:
        from poc_pharma.shared import market_region
        r = await market_region.enterprise_region(eid)
        if not r and eid is not None and await _single_tenant():
            r = await market_region.enterprise_region(None)
        if r in REGION_CURRENCY:
            return str(r)
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import billing_region
        r = await billing_region.get(eid)
        return r if r in REGION_CURRENCY else ""
    except Exception:  # noqa: BLE001
        return ""


async def resolve(eid: Any) -> dict[str, str]:
    """{"currency": 代码, "source": "set" | "env" | "region" | "default", "region": 推断用到的地区代码或空串}。绝不抛。"""
    c = valid(await _get(_key(eid)))
    if not c and eid is not None and await _single_tenant():
        c = valid(await _get(_key(None)))
    if c:
        return {"currency": c, "source": "set", "region": ""}
    c = _env_currency()
    if c:
        return {"currency": c, "source": "env", "region": ""}
    if await _get(_auto_key(eid)) == "1":
        reg = await _region_of(eid)
        c = from_region(reg)
        if c:
            return {"currency": c, "source": "region", "region": reg}
    return {"currency": DEFAULT, "source": "default", "region": ""}


async def currency(eid: Any) -> str:
    """这家企业界面金额用的本币代码（没设过的存量企业 = CNY）。"""
    return (await resolve(eid))["currency"]


async def set_currency(eid: Any, code: Any) -> str:
    """老板在设置里选的本币。空 → 清掉（回到默认的取法）；认不出 → ValueError。返回此刻生效的代码。"""
    r = await _redis()
    raw = str(code or "").strip()
    single = eid is not None and await _single_tenant()
    if not raw:
        await r.delete(_key(eid))
        if single:
            await r.delete(_key(None))
        return await currency(eid)
    c = valid(raw)
    if not c:
        raise ValueError("不认识这个币种")
    await r.set(_key(eid), c)
    if single:   # 单企业部署：没有请求上下文的地方读本机键
        await r.set(_key(None), c)
    return c


async def mark_new(eid: Any) -> None:
    """这一版之后新开通的企业：没设过本币时按公司所在地区推。开通流程调一次；失败不影响开通。"""
    if eid is None:
        return
    try:
        r = await _redis()
        await r.set(_auto_key(eid), "1")
        if await _single_tenant():
            await r.set(_auto_key(None), "1")
    except Exception:  # noqa: BLE001
        pass
