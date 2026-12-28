"""价格红线多币种——美元/欧元/人民币/澳币/马币/新币都认，只加不减。

两道门各自独立：
- rx_filter.filter_rx_price：结构化标记 + 回复含价 → 整条换成合规提示；
- rx_scrub.scrub_text：纯文本里受管制品名与价格同现 → 价格抹成占位。
原有三条正则一字未动（源码锁），新币种只是追加的备选分支。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from poc_pharma.shared import rx_filter, rx_scrub

ROOT = Path(__file__).resolve().parents[3]
RX_CTX = '{"product": "管制品X", "is_prescription": true, "applicable_price": null}'

FOREIGN = [
    "售价RM120", "99USD一盒", "批发价 RM120/盒",
    "RM 120", "RM120", "MYR 120", "99 马币", "3 ringgit", "120 令吉",
    "$80", "US$ 1,200.50", "USD 80", "80 USD", "80 美元", "80 美金", "80 dollars",
    "€15", "EUR 15.5", "15 欧元", "15 euros",
    "A$45", "AU$45", "AUD 45", "45 澳币", "45 澳元",
    "S$99", "SG$99", "SGD 99", "99 新币", "99 新加坡元",
    "CNY 100", "RMB 100", "100 人民币", "1,200 元", "aud 45", "sgd 99",
]
NOT_PRICE = ["farm 12", "USD", "RM", "arm 2000 型", "共 12 盒", "编号 A45", "ARM 2000", "100 USDT"]


@pytest.mark.parametrize("txt", FOREIGN)
def test_filter_外币写法受管制场景整条拦(txt: str) -> None:
    out = rx_filter.filter_rx_price(f"管制品X 现价 {txt}", RX_CTX)
    assert out == rx_filter._RX_SAFE_REPLY, txt


@pytest.mark.parametrize("txt", FOREIGN)
def test_filter_无受管制标记不动(txt: str) -> None:
    body = f"维生素C片 现价 {txt}"
    assert rx_filter.filter_rx_price(body, '{"product": "维生素C片"}') == body


@pytest.mark.parametrize("txt", NOT_PRICE)
def test_filter_不是价格的不误杀(txt: str) -> None:
    body = f"管制品X {txt}"
    assert rx_filter.filter_rx_price(body, RX_CTX) == body


async def _names() -> set[str]:
    return {"管制品X"}


@pytest.mark.parametrize("txt", FOREIGN)
async def test_scrub_外币同现抹价(monkeypatch: pytest.MonkeyPatch, txt: str) -> None:
    from poc_pharma.shared import kb_tool
    monkeypatch.setattr(kb_tool, "_rx_product_names", _names)
    out = await rx_scrub.scrub_text(f"客户问管制品X，报了 {txt}，下次注意。")
    assert rx_scrub._PLACEHOLDER in out, txt
    digits = "".join(ch for ch in txt if ch.isdigit())
    assert digits not in out, f"{txt} 的数字仍在：{out}"


async def test_scrub_千分位整段抹净(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool
    monkeypatch.setattr(kb_tool, "_rx_product_names", _names)
    out = await rx_scrub.scrub_text("管制品X 协议价 1,200 元")
    assert "1," not in out and "200" not in out and rx_scrub._PLACEHOLDER in out


async def test_scrub_非受管制品不动(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool
    monkeypatch.setattr(kb_tool, "_rx_product_names", _names)
    body = "维生素C片 RM 12，US$ 3，€2"
    assert await rx_scrub.scrub_text(body) == body


def test_原有三条正则一字未动_只加不减() -> None:
    f = (ROOT / "poc_pharma/shared/rx_filter.py").read_text(encoding="utf-8")
    assert '_re.compile(r"[¥￥]\\s*\\d")' in f
    assert '_re.compile(r"\\d+(\\.\\d+)?\\s*元")' in f
    assert '_re.compile(r"(出厂价|批发价|零售价|协议价|VIP\\s*价|单价)\\s*[:：]?\\s*\\d")' in f
    s = (ROOT / "poc_pharma/shared/rx_scrub.py").read_text(encoding="utf-8")
    assert 'r"[¥￥]\\s*\\d+(?:\\.\\d+)?"' in s
    assert 'r"|\\d+(?:\\.\\d+)?\\s*元"' in s
    assert 'r"|(?:出厂价|批发价|零售价|协议价|VIP\\s*价|单价|底价|进价)\\s*[:：]?\\s*\\d+(?:\\.\\d+)?"' in s
    assert len(rx_filter._PRICE_PATTERNS) == 6


@pytest.mark.parametrize("txt", FOREIGN)
def test_知识库侧三份副本也认多币种(txt: str) -> None:
    """知识库检索打受管制标记（kb_tool）、主题页蒸馏抹价、外部资料守卫原来只认人民币。"""
    from poc_pharma.shared import external_kb_guard, kb_tool, topic_pages
    for name, pat in (("kb_tool", kb_tool._PRICE_PAT), ("topic_pages", topic_pages._PRICE_PAT),
                      ("external_kb_guard", external_kb_guard._PRICE_PAT)):
        assert pat.search(f"管制品X {txt}"), f"{name} 漏认 {txt}"


@pytest.mark.parametrize("txt", NOT_PRICE)
def test_知识库侧不误判(txt: str) -> None:
    from poc_pharma.shared import external_kb_guard, kb_tool, topic_pages
    for pat in (kb_tool._PRICE_PAT, topic_pages._PRICE_PAT, external_kb_guard._PRICE_PAT):
        assert not pat.search(txt), txt
