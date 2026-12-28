# ruff: noqa: N802
"""企业本币加英镑 + 后端金额符号表补齐到与前端同一张。

锁：
① shared/ent_currency：GBP 进本币清单（设置页下拉框）；英国 → GBP 只给**新开通**的企业按地区推，存量企业对话里设了英国
   也照旧人民币；地区对照与中央 pay_core.REGION_CURRENCY 现在逐项相同（中央收款侧原来就有 GB→GBP·这里不动收款）；
② shared/money._SYMBOL 与 frontend/src/money.ts 的符号表同一张（每个本币代码都有、符号逐个相同）；人民币与原有 7 种写法逐字节不变；
   新币种报价写法「฿1,234.50」「Rp 1,234.50」…（原来是「THB 1,234.50」）；合同里的中文币种名补齐；
③ 前端 money.ts 加 GBP（£·两位小数）、输入框剥「£ / GBP」；设置页下拉框跟着 CURRENCIES 走；「英镑」三语。
价格红线认这些写法的锁在 test_e6_ccy_redline（企业本币清单 / 前端符号 / money.fmt 每一种）。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import ent_currency as ec
from poc_pharma.shared import market_region, money
from poc_pharma.tests.unit.test_e4_currency import _KV, kv  # noqa: F401 - 复用本币缓存库替身夹具
from poc_pharma.tests.unit.test_e4_money_ui import _run_money

ROOT = Path(__file__).resolve().parents[3]


def _ts_table() -> dict[str, tuple[str, int, str]]:
    src = (ROOT / "frontend/src/money.ts").read_text(encoding="utf-8")
    block = src[src.index("export const CURRENCIES"):src.index("const DEFAULT")]
    return {c: (s, int(d), n) for c, s, d, n in re.findall(r'^\s*([A-Z]{3}): \["([^"]+)", (\d), "([^"]+)"\]', block, re.M)}


# ── ① 本币清单与地区推断 ─────────────────────────────────────────────────────────────────────
async def test_英镑进本币清单_新企业英国推英镑_存量企业不自动推(kv: _KV) -> None:  # noqa: F811
    assert ec.valid("gbp") == "GBP" and ec.CURRENCIES["GBP"] == "英镑"
    assert "GBP" in [c["code"] for c in ec.choices()]
    assert ec.from_region("GB") == "GBP"
    await market_region.set_enterprise_region(21, "GB")                 # 存量企业（没有新企业标记）
    assert await ec.resolve(21) == {"currency": "CNY", "source": "default", "region": ""}
    await ec.mark_new(22)
    await market_region.set_enterprise_region(22, "GB")
    assert await ec.resolve(22) == {"currency": "GBP", "source": "region", "region": "GB"}
    assert await ec.set_currency(21, "GBP") == "GBP"                    # 存量企业老板自己选
    assert await ec.resolve(21) == {"currency": "GBP", "source": "set", "region": ""}


# ── ② 后端符号表 ────────────────────────────────────────────────────────────────────────────
def test_后端符号表与前端同一张() -> None:
    ts = _ts_table()
    assert list(ts) == list(ec.CURRENCIES)                              # 前端与本币清单同一组、同一顺序
    for code, (sym, _dp, name) in ts.items():
        assert money._SYMBOL[code] == sym, code
        assert money.symbol(code) == sym
        assert ec.CURRENCIES[code] == name


def test_人民币与原有七种写法逐字节不变(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    old_sym = {"CNY": "¥", "RMB": "¥", "MYR": "RM", "USD": "$", "SGD": "S$", "HKD": "HK$", "EUR": "€"}
    old_name = {"CNY": "人民币", "RMB": "人民币", "MYR": "马币", "USD": "美元", "SGD": "新币", "HKD": "港币", "EUR": "欧元"}
    assert {k: money._SYMBOL[k] for k in old_sym} == old_sym
    assert {k: money._NAME_CN[k] for k in old_name} == old_name
    assert money.fmt(1234.5) == "¥1,234.50" and money.fmt_per(12, "盒") == "¥12.00/盒" and money.name_cn() == "人民币"
    assert money.fmt(1234.5, "MYR") == "RM 1,234.50" and money.fmt(3, "HKD") == "HK$ 3.00" and money.fmt(8, "EUR") == "€8.00"
    assert money.symbol("XYZ") == "XYZ " and money.name_cn("XYZ") == "XYZ"     # 认不出的照旧按代码原样


@pytest.mark.parametrize(("code", "want", "name"), [
    ("GBP", "£1,234.50", "英镑"), ("THB", "฿1,234.50", "泰铢"), ("IDR", "Rp 1,234.50", "印尼盾"),
    ("VND", "₫1,234.50", "越南盾"), ("PHP", "₱1,234.50", "菲律宾比索"), ("JPY", "JP¥ 1,234.50", "日元"),
    ("KRW", "₩1,234.50", "韩元"), ("AUD", "A$ 1,234.50", "澳元"), ("TWD", "NT$ 1,234.50", "新台币"),
])
def test_新币种报价写法印对符号(code: str, want: str, name: str) -> None:
    assert money.fmt(1234.5, code) == want
    assert money.name_cn(code) == name


def test_本次请求按企业本币出英镑符号(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import contextvars
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)

    async def go() -> tuple[str, str]:
        money.use_request_currency("GBP")
        return money.currency(), money.fmt(99)
    assert contextvars.copy_context().run(lambda: asyncio.new_event_loop().run_until_complete(go())) == ("GBP", "£99.00")


# ── ③ 前端 ─────────────────────────────────────────────────────────────────────────────────
def test_前端英镑_符号两位小数_输入框剥符号(tmp_path: Path) -> None:
    out: Any = _run_money(tmp_path, """
const r = [];
m.setCurrency("gbp"); r.push([m.currencyCode(), m.moneySym(), m.fmtPrice(36), m.fmtMoney(286000), m.curText("¥15,328")]);
r.push(["£1,200.50", "GBP 30", "30 gbp", "￡8"].map(m.stripMoney));
console.log(JSON.stringify(r));
""")
    assert out[0] == ["GBP", "£", "£36.00", "£28.6万", "£15,328"]       # 中文界面（替身默认 zh）的缩写规矩照旧，只换符号
    assert out[1] == ["1200.50", "30", "30", "8"]
    assert _ts_table()["GBP"] == ("£", 2, "英镑")


def test_英镑三语_设置页下拉框跟着清单走() -> None:
    from poc_pharma.tests.unit.test_i18n_coverage_1013 import _keys
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    assert "英镑" in en and "英镑" in ms
    en_src = (ROOT / "frontend/src/i18n_en.ts").read_text(encoding="utf-8")
    ms_src = (ROOT / "frontend/src/i18n_ms.ts").read_text(encoding="utf-8")
    assert '"英镑": "British pound",' in en_src and '"英镑": "Paun British",' in ms_src
    cs = (ROOT / "frontend/src/CurrencySetting.tsx").read_text(encoding="utf-8")
    assert "{Object.keys(CURRENCIES).map((c) => <option key={c} value={c}>" in cs
