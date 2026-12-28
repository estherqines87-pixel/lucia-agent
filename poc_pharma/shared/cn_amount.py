"""人民币金额大写——合同 / 报价单上「金额大写」一行的唯一出处（main 侧）。

计算沙箱里同名函数在 compute_sandbox/lucia_kit.rmb_upper（沙箱库不进主镜像、主服务也不许 import 它）：两份实现由
test_compute_toolkit_1115 拿同一批用例逐条对拍，改一份必须两份一起改。
规则（财政部会计基础工作规范）：整数部分按「万 / 亿 / 万亿」分节；中间连续的零只写一个「零」；节内全零不写节名；
到元为止写「整」；有角无分不写「整」；无角有分写「零 X 分」（如 1.05 → 壹元零伍分）。
开关 FF_AMOUNT_IN_WORDS（企业级·出厂开·只对人民币单据生效；海外币种不写）。纯函数、零 I/O。
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

FLAG = "FF_AMOUNT_IN_WORDS"
_UP = "零壹贰叁肆伍陆柒捌玖"
_UNIT4 = ("", "拾", "佰", "仟")
_UNIT_BIG = ("", "万", "亿", "万亿")


def rmb_upper(amount: Any) -> str:
    """1234.56 → 壹仟贰佰叁拾肆元伍角陆分；100 → 壹佰元整；0.5 → 伍角；负数前加「负」。认不出 / 太大 → ValueError。"""
    try:
        d = Decimal(str(amount).replace(",", "").replace("¥", "").replace("￥", "").strip())
    except (InvalidOperation, TypeError):
        raise ValueError(f"认不出金额：{amount!r}") from None
    if not d.is_finite():
        raise ValueError(f"认不出金额：{amount!r}")
    neg = d < 0
    d = abs(d).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if d >= Decimal("10") ** 16:
        raise ValueError("金额太大（上限九千九百九十九万亿）")
    yuan = int(d)
    jiao, fen = int(d * 10) % 10, int(d * 100) % 10
    s = ""
    if yuan:
        digits = str(yuan)
        n = len(digits)
        zero = False
        for i, ch in enumerate(digits):
            p = n - 1 - i
            dg = int(ch)
            if dg:
                if zero:
                    s += "零"
                    zero = False
                s += _UP[dg] + _UNIT4[p % 4]
            else:
                zero = True
            if p % 4 == 0 and p > 0 and int(digits[max(0, i - 3): i + 1]):
                s += _UNIT_BIG[p // 4]
        s += "元"
    if jiao == 0 and fen == 0:
        s = (s or "零元") + "整"
    else:
        if jiao:
            s += _UP[jiao] + "角"
        elif yuan:
            s += "零"
        if fen:
            s += _UP[fen] + "分"
    return ("负" if neg else "") + s


def enabled() -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on(FLAG)
    except Exception:  # noqa: BLE001
        return False


def upper_line(total: Any, prefix: str = "金额大写：人民币") -> str | None:
    """单据上的那一行：只在开关开着、币种是人民币、金额认得出时给；否则 None（单据与原来一字不差）。"""
    try:
        from poc_pharma.shared import money
        if money.currency() not in ("CNY", "RMB") or not enabled():
            return None
        return prefix + rmb_upper(total)
    except (ValueError, ImportError):
        return None
