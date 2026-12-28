"""开放接口的进出两道检查——只调用现有防线，不另起判定。

进（外部系统传来的文字 = 数据不是指令）：
- `inbound(text, eid, chat_id)`：注入防护按**对外不可信面**扫（`injection_guard.inspect(source="external:open_api")`·
  归一化 + 五类话术 + 语义层只留痕）→ 恶意就中和（`neutralize`）；给这次会话打污染标记（`taint`·长期记忆管道见标记即跳过）。
  客户系统里的一句话永远改不了系统里的价格 / 金额 / 审批结论：开放接口只把文字交给原来的同事 / 函数，价格只认系统现查。

出（回给外部系统的一切 = 新出口·价格红线照守）：
- `guard_obj(obj)`：整份回包里的文字先过 `rx_scrub.scrub_text`（受管制品名与价格同现抹价），再按**宽名单**
  `compute_guard.restricted_names()` 整份判一次（读不到名单 = 当命中·从严）：命中 → 每段文字 `mask_price`
  （价格写法与裸数字 → 占位·规格 / 编号保留），价格类数字字段一律置空。没命中 = 原样（逐字节不变）。
- 价格红线文件一个字不改：这里只调用 rx_scrub / compute_guard。
"""
from __future__ import annotations

import re
from typing import Any

SOURCE = "external:open_api"
_MISSING: Any = object()
# 价格 / 金额类字段名（命中受管制品时数字值置空）：英文键 + 常见中文键
_PRICE_KEY = re.compile(r"(?i)(price|amount|total|cost|fee|revenue|sales|paid|balance|subtotal|margin|"
                        r"金额|价|费用|成本|营收|销售额|回款|余额|毛利)")


async def inbound(text: str, eid: int | None, chat_id: str = "") -> tuple[str, bool]:
    """外部传入的一段文字 → (送进系统的文字, 是否被中和)。绝不抛（防线 4 非承重：失败按原文走，价格红线 / 权限仍独立兜底）。"""
    s = str(text or "")
    neutralized = False
    try:
        from poc_pharma.shared import injection_guard
        v = await injection_guard.inspect(s, source=SOURCE, enterprise_id=eid, chat_id=chat_id)
        if v.blocked() and injection_guard.enforce_for(SOURCE):
            s, neutralized = injection_guard.neutralize(s), True
    except Exception:  # noqa: BLE001
        pass
    if chat_id:
        await mark_untrusted(chat_id)
    return s, neutralized


async def mark_untrusted(chat_id: str) -> None:
    """开放接口的会话一律打污染标记（外部系统的内容进过这里·不可逆·只影响长期记忆沉淀）。"""
    try:
        from poc_pharma.shared import taint
        await taint.mark_tainted(chat_id, "open_api")
    except Exception:  # noqa: BLE001
        pass


async def restricted() -> set[str] | None:
    try:
        from poc_pharma.shared import compute_guard
        return await compute_guard.restricted_names()
    except Exception:  # noqa: BLE001 - 读不到 = 从严
        return None


def _strings(obj: Any, out: list[str]) -> None:
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _strings(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _strings(v, out)


async def _scrub(s: str) -> str:
    try:
        from poc_pharma.shared.rx_scrub import scrub_text
        return await scrub_text(s)
    except Exception:  # noqa: BLE001 - 文本侧清洗失败：下面宽名单那步照样按名单判
        return s


async def guard_obj(obj: Any, *, names: Any = _MISSING, skip_keys: frozenset[str] = frozenset({"b64"})) -> tuple[Any, bool]:
    """整份回包过价格红线。返回 (清洗后的对象, 是否命中受管制品 / 名单读不到)。skip_keys：不当文字处理的字段（文件 base64）。"""
    if names is _MISSING:
        names = await restricted()
    texts: list[str] = []
    _strings(_strip(obj, skip_keys), texts)
    from poc_pharma.shared import compute_guard
    hit = compute_guard.rx_hit(texts, names)

    async def _walk(o: Any, key: str = "", pricey: bool = False) -> Any:
        # pricey：这个值本身或它的上级字段名像价格 / 金额（{"amount": {"value": 3000}} 里的 3000 也算）
        pricey = pricey or bool(key and _PRICE_KEY.search(key))
        if isinstance(o, str):
            if key in skip_keys:
                return o
            s = await _scrub(o)
            return compute_guard.mask_price(s, names) if hit else s
        if isinstance(o, bool) or o is None:
            return o
        if isinstance(o, (int, float)):
            return None if (hit and pricey) else o
        if isinstance(o, dict):
            return {k: await _walk(v, str(k), pricey) for k, v in o.items()}
        if isinstance(o, (list, tuple)):
            return [await _walk(v, key, pricey) for v in o]
        return o
    return await _walk(obj), hit


def _strip(obj: Any, skip: frozenset[str]) -> Any:
    if isinstance(obj, dict):
        return {k: _strip(v, skip) for k, v in obj.items() if k not in skip}
    if isinstance(obj, (list, tuple)):
        return [_strip(v, skip) for v in obj]
    return obj


async def guard_text(text: str, *, names: Any = _MISSING) -> str:
    out, _hit = await guard_obj(str(text or ""), names=names)
    return str(out)


__all__ = ["SOURCE", "guard_obj", "guard_text", "inbound", "mark_untrusted", "restricted"]
