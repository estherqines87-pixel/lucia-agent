# ruff: noqa: N802
"""价格红线认价格的写法补币种——只加备选分支，原有分支与判定逻辑一行不动。

五处同一组正反例（参照 test_rx_multicurrency_1017）：
- rx_filter.filter_rx_price：结构化受管制标记 + 回复含价 → 整条换成替换句；
- rx_scrub.scrub_text：纯文本里受管制品名与价格同现 → 价格整段抹成占位（千分位 / 点号分组整段抹净，不留尾巴数字）；
- shared/price_patterns.MULTI_CCY 与它的三份副本（kb_tool 检索打标 / topic_pages 主题页抹价 / external_kb_guard 对客资料守卫）。
补的：£ GBP / ฿ THB baht บาท 泰铢 / Rp IDR rupiah 印尼盾 / ₫ VND đồng đ 越南盾 / ₱ PHP peso 比索 / ₩ KRW 원 韩元 /
JP¥ JPY yen 円 日元 / HK$ HKD 港币 / NT$ TWD NTD 新台币；数字在前的符号写法（「150.000 ₫」「100 €」「100$」）；中文「万 / 千 / 亿」。
企业本币清单（shared/ent_currency.CURRENCIES）每一种的代码、前端 money.ts 的符号、后端 money.fmt 的写法都认（锁）。
取舍写在 NOT_PRICE 里：「PHP 8.3」等编程语言版本 / 「won 3 deals」「2015 won the award」/ 「RP2040」/ 「12 pounds」/ 越南文「đơn」。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from poc_pharma.shared import ent_currency, money, price_patterns, rx_filter, rx_scrub

ROOT = Path(__file__).resolve().parents[3]
RX_CTX = '{"product": "管制品X", "is_prescription": true, "applicable_price": null}'

NEW_PRICES = [
    # 英镑
    "£120", "£ 1,200.50", "￡30", "GBP 99", "99 GBP", "gbp 5", "1,200 英镑", "300镑",
    # 泰铢
    "฿500", "500฿", "THB 1,500", "1,500 THB", "500 baht", "500 บาท", "500 泰铢", "300铢",
    # 印尼盾（点号分组 / 逗号小数 / 中文万）
    "Rp 150.000", "Rp150.000", "Rp. 150.000", "RP 150.000", "rp 25.000", "Rp 1.500.000,50", "IDR 150,000",
    "150.000 IDR", "150.000 rupiah", "10万印尼盾", "150000 印尼盾",
    # 越南盾
    "150.000 ₫", "150.000₫", "₫150.000", "150.000đ", "150.000 đ", "150.000 đồng", "150.000 dong", "VND 150,000",
    "150.000 VND", "150.000 VNĐ", "150.000 vnđ", "50万越南盾",
    # 菲律宾比索
    "₱1,500", "₱ 99.50", "PHP 1,500", "PHP 500", "Php 500", "PHP 8.50", "500 pesos", "1 peso", "200 比索", "300 菲律宾比索",
    "200 披索",
    # 韩元
    "₩5,000", "￦3000", "KRW 5000", "5,000 KRW", "5,000 won", "50000 won", "5,000원", "5000 韩元", "5000 韩币",
    # 日元
    "JP¥1,235", "JPY 1000", "1000 JPY", "1000 yen", "1,000円", "500 日元", "500 日币", "500¥",
    # 港币 / 新台币
    "HK$ 1,200", "HKD 120", "120 HKD", "120 港币", "120 港元", "NT$1,000", "TWD 300", "NTD 300", "300 TWD",
    "300 新台币", "300台币",
    # 原有币种的数字在前符号写法
    "100 €", "100€", "1.200,50 €", "100$",
]
NOT_PRICE = [
    "PHP 8.3", "php 7.4", "PHP 8", "PHP 5.6.40", "supports 8 PHP versions", "won 3 deals", "In 2015 won the award",
    "500 won", "RP2040", "150.000 đơn hàng", "2 đứa", "3 dongles", "Rp", "GBP", "THB", "baht", "won", "yen",
    "the yen for travel", "12 pounds of rice", "vnd.ms-excel 2", "Step 1 then", "共 12 盒", "编号 A45",
    # 原有反例照旧
    "farm 12", "USD", "RM", "arm 2000 型", "ARM 2000", "100 USDT",
]


def _copies() -> list[tuple[str, re.Pattern[str]]]:
    from poc_pharma.shared import external_kb_guard, kb_tool, topic_pages
    return [("kb_tool", kb_tool._PRICE_PAT), ("topic_pages", topic_pages._PRICE_PAT),
            ("external_kb_guard", external_kb_guard._PRICE_PAT), ("rx_scrub", rx_scrub._PRICE_PAT)]


async def _names() -> set[str]:
    return {"管制品X"}


@pytest.fixture
def rx_names(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool
    monkeypatch.setattr(kb_tool, "_rx_product_names", _names)


# ── 正例：五处都认 ──────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("txt", NEW_PRICES)
def test_filter_新币种写法受管制场景整条拦(txt: str) -> None:
    assert rx_filter.filter_rx_price(f"管制品X 现价 {txt}", RX_CTX) == rx_filter._RX_SAFE_REPLY, txt


@pytest.mark.parametrize("txt", NEW_PRICES)
def test_filter_无受管制标记不动(txt: str) -> None:
    body = f"维生素C片 现价 {txt}"
    assert rx_filter.filter_rx_price(body, '{"product": "维生素C片"}') == body


@pytest.mark.parametrize("txt", NEW_PRICES)
async def test_scrub_新币种同现整段抹净(rx_names: None, txt: str) -> None:
    out = await rx_scrub.scrub_text(f"客户问管制品X，报了 {txt}，下次注意。")
    assert rx_scrub._PLACEHOLDER in out, txt
    assert not re.search(r"\d", out.replace("管制品X", "")), f"{txt} 还留着数字：{out}"
    for sym in ("£", "￡", "฿", "₫", "₱", "₩", "￦", "Rp", "JP¥", "HK$", "NT$"):
        if sym in txt:
            assert sym not in out, f"{txt} 的符号没一起抹：{out}"


@pytest.mark.parametrize("txt", NEW_PRICES)
def test_四份价格写法副本也认(txt: str) -> None:
    for name, pat in _copies():
        assert pat.search(f"管制品X {txt}"), f"{name} 漏认 {txt}"


async def test_scrub_非受管制品不动(rx_names: None) -> None:
    body = "维生素C片 £12，฿300，Rp 15.000，150.000 ₫，₱99，₩5,000，JP¥120，HKD 30"
    assert await rx_scrub.scrub_text(body) == body


# ── 反例：五处都不误判 ───────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("txt", NOT_PRICE)
def test_filter_不是价格的不误杀(txt: str) -> None:
    body = f"管制品X {txt}"
    assert rx_filter.filter_rx_price(body, RX_CTX) == body, txt


@pytest.mark.parametrize("txt", NOT_PRICE)
def test_副本与清洗器不误判(txt: str) -> None:
    for name, pat in _copies():
        assert not pat.search(txt), f"{name} 把「{txt}」当成价格"
    assert not any(p.search(txt) for p in rx_filter._PRICE_PATTERNS), txt


# ── 企业本币清单 / 前端符号 / 后端写法：每一种都认 ──────────────────────────────────────────────
def _ts_symbols() -> dict[str, str]:
    src = (ROOT / "frontend/src/money.ts").read_text(encoding="utf-8")
    block = src[src.index("export const CURRENCIES"):src.index("const DEFAULT")]
    return dict(re.findall(r'^\s*([A-Z]{3}): \["([^"]+)"', block, re.M))


def _all_forms(code: str) -> list[str]:
    forms = [f"{code} 1,200", f"{code.lower()} 1,200", money.fmt(1200, code), money.fmt(1234.5, code, digits=0)]
    if code != "PHP":                          # 数字在后的 PHP 不认（「8 PHP versions」）——₱ / pesos / 比索照认
        forms.append(f"1,200 {code}")
    return forms


@pytest.mark.parametrize("code", list(ent_currency.CURRENCIES))   # E6-3 起含英镑
def test_企业本币清单每一种_代码与后端写法五处都认(code: str) -> None:
    for form in _all_forms(code):
        assert rx_filter.filter_rx_price(f"管制品X {form}", RX_CTX) == rx_filter._RX_SAFE_REPLY, form
        for name, pat in _copies():
            assert pat.search(f"管制品X {form}"), f"{name} 漏认 {form}"


def test_前端本币符号五处都认() -> None:
    syms = _ts_symbols()
    assert set(syms) >= set(ent_currency.CURRENCIES)
    for code, sym in syms.items():
        for form in (f"{sym}1,200", f"{sym} 1,200", f"{sym}1.200.000", f"{sym}99.50"):
            assert rx_filter.filter_rx_price(f"管制品X {form}", RX_CTX) == rx_filter._RX_SAFE_REPLY, (code, form)
            for name, pat in _copies():
                assert pat.search(f"管制品X {form}"), f"{name} 漏认 {code} {form}"


# ── 源码锁：只加不减 ─────────────────────────────────────────────────────────────────────────
def test_三份新增分支逐字相同_且不带捕获组() -> None:
    assert rx_filter._CCY_MORE == rx_scrub._CCY_MORE == price_patterns.CCY_MORE
    assert price_patterns.MULTI_CCY.endswith("|" + price_patterns.CCY_MORE)   # 三份副本经 MULTI_CCY 跟着认
    assert re.compile(price_patterns.CCY_MORE).groups == 0          # external_kb_guard 用 findall：不许多出捕获组
    assert external_groups() == 0


def external_groups() -> int:
    from poc_pharma.shared import external_kb_guard
    return external_kb_guard._PRICE_PAT.groups


def test_原有分支一字未动_条数不变() -> None:
    f = (ROOT / "poc_pharma/shared/rx_filter.py").read_text(encoding="utf-8")
    for line in ('_re.compile(r"[¥￥]\\s*\\d"),', '_re.compile(r"\\d+(\\.\\d+)?\\s*元"),',
                 '_re.compile(r"(出厂价|批发价|零售价|协议价|VIP\\s*价|单价)\\s*[:：]?\\s*\\d"),',
                 '_re.compile(r"(US\\$|AU?\\$|SG?\\$|\\$|€)\\s*\\d"),',
                 '_re.compile(r"(?<![A-Za-z])(?i:RM|MYR|USD|EUR|CNY|RMB|AUD|SGD)\\s*\\d"),',
                 '_re.compile(r"\\d+(,\\d{3})*(\\.\\d+)?\\s*(美元|美金|欧元|澳元|澳币|马币|令吉|新币|新元|新加坡元|人民币|'
                 '(?i:USD|EUR|CNY|RMB|AUD|MYR|SGD|dollars?|euros?|ringgit)(?![A-Za-z]))"\n                + "|" + _CCY_MORE),'):
        assert line in f, line
    assert len(rx_filter._PRICE_PATTERNS) == 6
    s = (ROOT / "poc_pharma/shared/rx_scrub.py").read_text(encoding="utf-8")
    old_scrub = ('    r"[¥￥]\\s*\\d+(?:\\.\\d+)?"\n'
                 '    r"|\\d+(?:\\.\\d+)?\\s*元"\n'
                 '    r"|(?:出厂价|批发价|零售价|协议价|VIP\\s*价|单价|底价|进价)\\s*[:：]?\\s*\\d+(?:\\.\\d+)?"\n')
    assert old_scrub in s
    for line in ('    r"|(?:US\\$|AU?\\$|SG?\\$|\\$|€)\\s*\\d+(?:,\\d{3})*(?:\\.\\d+)?"\n',
                 '    r"|(?<![A-Za-z])(?i:RM|MYR|USD|EUR|CNY|RMB|AUD|SGD)\\s*\\d+(?:,\\d{3})*(?:\\.\\d+)?"\n',
                 '    r"|\\d{1,3}(?:,\\d{3})+(?:\\.\\d+)?\\s*元"\n',
                 '    r"|\\d+(?:,\\d{3})*(?:\\.\\d+)?\\s*(?:美元|美金|欧元|澳元|澳币|马币|令吉|新币|新元|新加坡元|人民币)"\n',
                 '    r"|\\d+(?:,\\d{3})*(?:\\.\\d+)?\\s*(?i:USD|EUR|CNY|RMB|AUD|MYR|SGD|dollars?|euros?|ringgit)(?![A-Za-z])"\n'
                 '    + "|" + _CCY_MORE'):
        assert line in s, line
    pp = (ROOT / "poc_pharma/shared/price_patterns.py").read_text(encoding="utf-8")
    assert ('MULTI_CCY = (\n    r"(?:US\\$|AU?\\$|SG?\\$|\\$|€)\\s*\\d+(?:,\\d{3})*(?:\\.\\d+)?"\n'
            '    r"|(?<![A-Za-z])(?i:RM|MYR|USD|EUR|CNY|RMB|AUD|SGD)\\s*\\d+(?:,\\d{3})*(?:\\.\\d+)?"\n'
            '    r"|\\d{1,3}(?:,\\d{3})+(?:\\.\\d+)?\\s*元"\n') in pp
    # 原有正则对象逐个与改前同一串（新分支只出现在拼接后的第 6 条与 rx_scrub 末尾）
    old5 = [r"[¥￥]\s*\d", r"\d+(\.\d+)?\s*元", r"(出厂价|批发价|零售价|协议价|VIP\s*价|单价)\s*[:：]?\s*\d",
            r"(US\$|AU?\$|SG?\$|\$|€)\s*\d", r"(?<![A-Za-z])(?i:RM|MYR|USD|EUR|CNY|RMB|AUD|SGD)\s*\d"]
    assert [p.pattern for p in rx_filter._PRICE_PATTERNS[:5]] == old5
    assert rx_filter._PRICE_PATTERNS[5].pattern.endswith("|" + rx_filter._CCY_MORE)
    assert rx_scrub._PRICE_PAT.pattern.endswith("|" + rx_scrub._CCY_MORE)


def test_判定逻辑一行没动() -> None:
    f = (ROOT / "poc_pharma/shared/rx_filter.py").read_text(encoding="utf-8")
    body = f.split("def filter_rx_price(result: str, tool_results_text: str) -> str:")[1]
    assert body.count("\n    ") >= 6
    for k in ("has_rx = any(m in tool_results_text for m in _RX_MARKERS)",
              "has_price = any(p.search(result) for p in _PRICE_PATTERNS)", "if has_rx and has_price:",
              "_observe_filter()  # 只留痕，判定/替换逻辑不变", "return result"):
        assert k in body, k


# ── 本币是越南盾 / 印尼盾的企业：报价回复里的金额（money.fmt）整段抹净 ──────────────────────────────
@pytest.mark.parametrize("code", ["VND", "IDR", "THB", "PHP", "KRW", "JPY", "GBP", "HKD", "TWD"])
async def test_各本币的报价写法_受管制品同现整段抹净(rx_names: None, code: str) -> None:
    amt = money.fmt(1234567.5, code)
    out = await rx_scrub.scrub_text(f"管制品X 报价 {amt}")
    assert not re.search(r"\d", out.replace("管制品X", "")), (code, amt, out)
