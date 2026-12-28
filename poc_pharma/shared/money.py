"""金额显示（价格补充批·#21 多币种）——全系统钱数怎么写只有这一个出处。

币种由 PRICE_CURRENCY 决定（默认 CNY）；海外实例设 MYR/USD 即可，符号与小数位随之变。
零 I/O、绝不抛：认不出的币种按代码原样当符号。
"""
from __future__ import annotations

import contextvars
import os

# 本次请求这家企业设的本币（合并）：同事服务入口按企业本币（shared/ent_currency）设一次，报价单 / 合同 / 回复里的金额符
# 号与界面一致；没设（定时任务 / 单测 / 单企业客户机没选过）= 按 PRICE_CURRENCY，与改前一样。只换符号，不换算金额。
_REQ_CURRENCY: contextvars.ContextVar[str] = contextvars.ContextVar("qk_req_currency", default="")

_SYMBOL = {"CNY": "¥", "RMB": "¥", "MYR": "RM", "USD": "$", "SGD": "S$", "HKD": "HK$", "EUR": "€",
           # E6-3：补齐到与前端 frontend/src/money.ts 同一张符号表（锁）——泰铢 / 印尼盾等企业的报价单 / 合同 / 回复印对符号
           # （原来是「代码 + 空格」）；人民币与原有 7 种一个字没动。价格红线认得这些写法（shared/price_patterns.CCY_MORE·锁）。
           "AUD": "A$", "TWD": "NT$", "THB": "฿", "IDR": "Rp", "VND": "₫", "PHP": "₱", "JPY": "JP¥", "KRW": "₩",
           "GBP": "£"}
_NAME_CN = {"CNY": "人民币", "RMB": "人民币", "MYR": "马币", "USD": "美元", "SGD": "新币",
            "HKD": "港币", "EUR": "欧元",
            "AUD": "澳元", "TWD": "新台币", "THB": "泰铢", "IDR": "印尼盾", "VND": "越南盾", "PHP": "菲律宾比索",
            "JPY": "日元", "KRW": "韩元", "GBP": "英镑"}


def currency() -> str:
    """当前币种代码（大写）：本次请求设了企业本币就用它，否则 PRICE_CURRENCY（默认 CNY）。"""
    req = _REQ_CURRENCY.get()
    if req:
        return req
    return (os.getenv("PRICE_CURRENCY") or "CNY").strip().upper() or "CNY"


def use_request_currency(code: object) -> None:
    """同事服务入口：本次请求按这家企业的本币出符号（只在本请求上下文有效·每请求必设·不串）。空 / 认不出 → 清掉＝按 PRICE_CURRENCY。"""
    c = str(code or "").strip().upper()
    _REQ_CURRENCY.set(c if c.isalpha() and 3 <= len(c) <= 4 else "")


_TURN_NOTE = {
    "zh": "【本企业货币】本企业记账货币是{name}（{code}·符号「{sym}」）：回复里写金额一律用「{sym}」，不要写成别的货币符号；"
          "系统里查到的金额就是按这个货币录入的，不要换算。",
    "en": "[Company currency] This company keeps its books in {code} (symbol \"{sym}\"). Write every amount in your reply "
          "with \"{sym}\" and never with another currency symbol. Amounts from the system are already in {code}; do not convert them.",
}


def turn_block() -> list[dict[str, str]]:
    """llm_cache.turn_blocks 用（二轮中央实测）：工具结果里的金额只有数字，同事要自己猜货币——马来西亚企业实测报价单是 RM、回
    复却写成「¥20,510.00」。本次请求的币种不是人民币（企业本币设过 / 按地区推出 / 本机 PRICE_CURRENCY）→每轮一句告诉同
    事用哪个符号；人民币（没设过的默认）→ []＝请求体与改前逐字节一样。永不抛。"""
    try:
        code = currency()
        if code in ("CNY", "RMB"):
            return []
        try:
            from poc_pharma.shared import turn_lang
            lang = turn_lang.current() if turn_lang.registered() else "zh"
        except Exception:  # noqa: BLE001
            lang = "zh"
        tpl = _TURN_NOTE["zh" if lang == "zh" else "en"]
        return [{"type": "text", "text": tpl.format(name=name_cn(code), code=code, sym=symbol(code).strip())}]
    except Exception:  # noqa: BLE001
        return []


def symbol(code: str | None = None) -> str:
    c = (code or currency()).upper()
    return _SYMBOL.get(c, c + " ")


def name_cn(code: str | None = None) -> str:
    c = (code or currency()).upper()
    return _NAME_CN.get(c, c)


def fmt(value: object, code: str | None = None, *, digits: int = 2) -> str:
    """'¥1,234.50' / 'RM 1,234.50'；None/坏值 → ''。"""
    if value is None:
        return ""
    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return ""
    s = symbol(code)
    sep = "" if s.endswith(" ") or len(s) == 1 else " "
    return f"{s}{sep}{v:,.{digits}f}"


def fmt_per(value: object, unit: str | None = None, code: str | None = None, *,
            digits: int = 2) -> str:
    """带计价单位的写法（#18）：'¥12.00/盒'；unit 为空 → 与 fmt 完全一样（存量显示不变）。"""
    s = fmt(value, code, digits=digits)
    u = (unit or "").strip()
    return f"{s}/{u}" if s and u else s


# ── 含税/不含税（价格补充批 #17）──────────────────────────────────────────
# PRICE_TAX_RATE：税率百分数（"6"=6%；也认 "6%" 与 "0.06"），默认 0 = 不提税·文档一字不变。
# PRICE_TAX_INCLUDED：1（默认）=系统里的价是含税价；0=不含税价（文档在总额之外再列税额与含税价）。
def tax_rate() -> float:
    """税率百分数（6.0 表示 6%）。没配/配坏 → 0。"""
    raw = (os.getenv("PRICE_TAX_RATE") or "").strip().rstrip("%").strip()
    if not raw:
        return 0.0
    try:
        r = float(raw)
    except ValueError:
        return 0.0
    if r < 0:
        return 0.0
    if r < 1:                      # "0.06" 这种小数写法 → 6%
        r = r * 100
    return min(r, 100.0)


def tax_included() -> bool:
    """系统价是否含税（默认含税）。"""
    return (os.getenv("PRICE_TAX_INCLUDED") or "1").strip() not in ("0", "false", "no", "off")


def tax_lines(total: object, code: str | None = None) -> dict:
    """给报价单/合同用的税额拆分。税率 0 → tax_rate=0、label 空（调用方据此一字不加）。

    含税口径：gross=总额，net=总额/(1+税率)，tax=gross-net；
    不含税口径：net=总额，tax=net×税率，gross=net+tax。
    """
    try:
        t = float(total)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        t = 0.0
    rate = tax_rate()
    if rate <= 0:
        return {"tax_rate": 0.0, "included": tax_included(), "tax_amount": 0.0,
                "net": t, "gross": t, "label": ""}
    r = rate / 100.0
    inc = tax_included()
    if inc:
        gross = t
        net = round(t / (1 + r), 2)
        tax = round(gross - net, 2)
        label = f"含税（税率 {rate:g}%）/ 税额 {fmt(tax, code)} / 不含税 {fmt(net, code)}"
    else:
        net = t
        tax = round(net * r, 2)
        gross = round(net + tax, 2)
        label = f"不含税（税率 {rate:g}%）/ 税额 {fmt(tax, code)} / 含税 {fmt(gross, code)}"
    return {"tax_rate": rate, "included": inc, "tax_amount": tax, "net": net, "gross": gross,
            "label": label}
