"""在线充值按哪个国家 / 地区的当地货币收款。

「公司所在国家 / 地区」取法（客户机 / 托管都在本机缓存库·按企业）：
  1. 老板在充值浮层里选过的（`billing_region:{企业}`·只影响充值币种，不动联网查询的地区范围）；
  2. 没选过 → 老板在对话里告诉过的「公司所在地区」（shared/market_region·是某个国家才算，「全球」不算）；
  3. 都没有 → 空串（充值浮层请老板先选·**绝不默认成中国**——那就又成了拿人民币金额硬显示）。
每个地区对应哪种货币、卖多少钱都在中央（gateway/pay_core.REGION_CURRENCY + 服务方后台档位表）；这里只管「是哪个地区」。
地区清单与 market_region.REGIONS 同一套（中央那张对照表也是这 12 个·有锁）。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.shared import market_region

_PREFIX = "billing_region:"


def _key(eid: Any) -> str:
    return f"{_PREFIX}{int(eid)}" if eid is not None else f"{_PREFIX}self"


def valid(code: Any) -> str:
    c = str(code or "").strip().upper()
    return c if c in market_region.REGIONS else ""


def label(code: str) -> str:
    return market_region.label(code) if code in market_region.REGIONS else ""


def choices() -> list[dict[str, str]]:
    """浮层里的可选项（代码 + 中文名·前端按界面语言翻）。"""
    return [{"code": c, "name": market_region.REGIONS[c][0]} for c in market_region.REGIONS]


async def _chosen(eid: Any) -> str:
    try:
        from poc_pharma.shared.webauth import _get_redis
        v = await (await _get_redis()).get(_key(eid))
        return valid(v.decode() if isinstance(v, bytes) else v)
    except Exception:  # noqa: BLE001
        return ""


async def get(eid: Any) -> str:
    """这家企业充值按哪个地区算：代码（如 "MY"）；还不知道 → 空串。"""
    c = await _chosen(eid)
    if c:
        return c
    try:
        m = await market_region.enterprise_region(eid)
        if not m and eid is not None:
            from poc_pharma.shared import tenant
            if not await tenant.is_multi_tenant():      # 单租户（客户机）：对话里设的那份也写在本机键上
                m = await market_region.enterprise_region(None)
        return valid(m)
    except Exception:  # noqa: BLE001
        return ""


async def set_region(eid: Any, code: str) -> str:
    """老板在充值浮层里选的国家 / 地区（只认清单里的）。返回存下的代码；不认识 → ValueError。"""
    c = valid(code)
    if not c:
        raise ValueError("不认识这个国家 / 地区")
    from poc_pharma.shared.webauth import _get_redis
    await (await _get_redis()).set(_key(eid), c)
    return c
