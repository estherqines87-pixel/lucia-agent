# ruff: noqa: N802
"""价格红线认价格的写法补全——只加备选分支，原有分支逐字节不变，判定逻辑一行不动。

语料 tests/fixtures/price_formats_e11.json（prices＝整段是价格 / partial＝价格后面紧跟的字不属于价格 / not_price＝带受管制品名但没有价格）：
- rx_filter.filter_rx_price（承重门）：结构化受管制标记 + 回复含价 → 整条换成替换句（行为不变，只是认得更多）；
- rx_scrub.scrub_text（纯文字链路）：受管制品名与价格同现 → 只抹价格、整段抹成一个占位（不再「¥1,200 → 占位,200」）；
- shared/price_patterns.MULTI_CCY 与三份副本（kb_tool 检索打标 / topic_pages 主题页抹价 / external_kb_guard 对客资料守卫）认同一组。
重点防误换：承重门认到价格会把整段回复换掉——「200 箱」「24 包」「掰成 2 块」「报价 3 份」「价格 5%」这类数量绝不算价格。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

import pytest

from poc_pharma.shared import price_patterns, rx_filter, rx_scrub

ROOT = Path(__file__).resolve().parents[3]
DATA = json.loads((ROOT / "poc_pharma/tests/fixtures/price_formats_e11.json").read_text(encoding="utf-8"))
PRICES = [t for items in DATA["prices"].values() for t in items]
PARTIAL = [(a, b) for a, b in DATA["partial"]]
NOT_PRICE = DATA["not_price"]
RX_CTX = '{"product": "管制品X", "is_prescription": true, "applicable_price": null}'
PH = rx_scrub._PLACEHOLDER
# E10 十五种语言 610 句日常语料里本来就是真报价的 6 句（改前改后都认·其余一句都不许新认成价格）
EVERYDAY_PRICES = {
    "Never skip the approval step for orders above RM 10,000.",
    "この商品は10万円です。",
    "この商品は¥120,000です。",
    "合同会社サンプル様の見積金額は10万円です。",
    "가격은 ₩1,200,000입니다.",
    "ราคา ฿12,000 ค่ะ",
}


def _sites() -> dict[str, re.Pattern[str] | None]:
    from poc_pharma.shared import external_kb_guard, kb_tool, topic_pages
    return {"rx_filter": None, "rx_scrub": rx_scrub._PRICE_PAT, "MULTI_CCY": re.compile(price_patterns.MULTI_CCY),
            "kb_tool": kb_tool._PRICE_PAT, "topic_pages": topic_pages._PRICE_PAT,
            "external_kb_guard": external_kb_guard._PRICE_PAT}


def _detect(t: str) -> dict[str, bool]:
    out = {}
    for name, pat in _sites().items():
        out[name] = any(p.search(t) for p in rx_filter._PRICE_PATTERNS) if pat is None else bool(pat.search(t))
    return out


async def _names() -> set[str]:
    return {"管制品X"}


@pytest.fixture
def rx_names(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool
    monkeypatch.setattr(kb_tool, "_rx_product_names", _names)


def test_语料够用() -> None:
    assert len(PRICES) >= 150 and len(PARTIAL) >= 15 and len(NOT_PRICE) >= 120
    assert set(DATA["prices"]) == {"cn_magnitude", "colloquial", "grouping", "price_word", "fullwidth"}
    assert len(set(PRICES)) == len(PRICES) and len(set(NOT_PRICE)) == len(NOT_PRICE)


# ── ① 承重门：受管制标记 + 新写法 → 整条换；没有受管制标记不动 ─────────────────────────────────────
@pytest.mark.parametrize("txt", PRICES)
def test_承重门_新写法受管制场景整条换(txt: str) -> None:
    assert rx_filter.filter_rx_price(f"管制品X 现价 {txt}", RX_CTX) == rx_filter._RX_SAFE_REPLY, txt


@pytest.mark.parametrize("txt", PRICES)
def test_承重门_无受管制标记不动(txt: str) -> None:
    body = f"维生素C片 现价 {txt}"
    assert rx_filter.filter_rx_price(body, '{"product": "维生素C片"}') == body


# ── ② 纯文字链路：只抹价格那一截、整段抹成一个占位（前后文字一字不动）────────────────────────────────
@pytest.mark.parametrize("txt", PRICES)
async def test_scrub_新写法整段抹_前后文字不动(rx_names: None, txt: str) -> None:
    out = await rx_scrub.scrub_text(f"客户问管制品X，报了 {txt}，下次注意。")
    assert out == f"客户问管制品X，报了 {PH}，下次注意。", (txt, out)


@pytest.mark.parametrize(("txt", "want"), PARTIAL)
async def test_scrub_价格后面的字不属于价格(rx_names: None, txt: str, want: str) -> None:
    assert await rx_scrub.scrub_text(f"管制品X {txt}") == "管制品X " + want.replace("@", PH)


async def test_scrub_非受管制品不动(rx_names: None) -> None:
    body = "维生素C片 单价 12，1.5万元，¥1,200，€1.500,00，RM1.2k，两万元，price 12，harga 30"
    assert await rx_scrub.scrub_text(body) == body


async def test_scrub_英文本轮占位跟语种(rx_names: None) -> None:
    from poc_pharma.shared import turn_lang
    tok = turn_lang.begin("Please tell me the price of this product today")
    try:
        out = await rx_scrub.scrub_text("管制品X unit price: 45.5, total €1.500,00")
    finally:
        turn_lang.end(tok)
    ph = rx_scrub._PLACEHOLDER_I18N["en"]
    assert out == f"管制品X {ph}, total {ph}", out


# ── ③ 副本：MULTI_CCY 与三份副本认同一组；主题页抹价整段、对客资料守卫举的例子是整段 ─────────────────────
@pytest.mark.parametrize("txt", PRICES)
def test_四处副本也认(txt: str) -> None:
    got = _detect(f"管制品X {txt}")
    assert all(got.values()), (txt, got)


@pytest.mark.parametrize("txt", PRICES)
def test_主题页抹价整段_对客守卫举整段(txt: str) -> None:
    from poc_pharma.shared import external_kb_guard, topic_pages
    assert topic_pages._PRICE_PAT.sub("@", txt) == "@", txt
    assert external_kb_guard._PRICE_PAT.findall(txt) == [txt], txt


@pytest.mark.parametrize(("txt", "want"), PARTIAL)
def test_主题页抹价_价格后面的字不属于价格(txt: str, want: str) -> None:
    from poc_pharma.shared import topic_pages
    assert topic_pages._PRICE_PAT.sub("@", txt) == want


# ── ④ 反例：带受管制品名、但没有价格的句子——三处都不认、承重门不整段换、清洗器不动 ─────────────────────────
@pytest.mark.parametrize("txt", NOT_PRICE)
def test_反例_受管制品名加数量不算价格(txt: str) -> None:
    got = _detect(txt)
    assert not any(got.values()), (txt, got)
    assert rx_filter.filter_rx_price(txt, RX_CTX) == txt


async def test_反例_清洗器一句都不动(rx_names: None) -> None:
    changed = [t for t in NOT_PRICE if await rx_scrub.scrub_text(t) != t]
    assert changed == []


# ── ⑤ 同一组正反样例三处结论一致 ─────────────────────────────────────────────────────────────────
def test_同一组样例六处结论一致() -> None:
    samples = [f"管制品X {t}" for t in PRICES] + [f"管制品X {a}" for a, _ in PARTIAL] + NOT_PRICE
    split = [(t, g) for t in samples if len(set((g := _detect(t)).values())) != 1]
    assert split == []


# ── ⑥ 十五种语言日常语料：认成价格的仍只有原来那 6 句真报价（零新增误报）─────────────────────────────────
def test_日常语料零新增误报() -> None:
    from poc_pharma.tests import multilang_fp as mf
    data = mf.load()
    for name in _sites():
        hits = {t for _lg, _sc, t in mf.everyday(data) if _detect(t)[name]}
        assert hits == EVERYDAY_PRICES, (name, hits ^ EVERYDAY_PRICES)


# ── ⑦ 全角：\d 本来就认全角数字（不靠归一化）；新补全角 ＄ 与全角逗号 / 点号分组 ───────────────────────────
def test_全角数字本来就认_新补全角符号与分组() -> None:
    assert re.fullmatch(r"\d+", "１２００")                                 # Python 的 \d 认全角数字
    assert rx_filter._PRICE_PATTERNS[1].search("１２００元")                 # 原有「数字 + 元」那条本来就认
    assert rx_filter._PRICE_PATTERNS[0].search("￥８８")                     # 原有「¥ / ￥ + 数字」那条本来就认
    for t in ("＄１２", "１，２００元", "１．５万元", "价格：１２", "单价：８８"):
        assert rx_scrub._PRICE_PAT.sub("@", t) == "@", t


# ── ⑧ 源码锁：只加不减（去掉新段与两处接法后，与改前逐字节相同）─────────────────────────────────────────
_BASE_FILE_SHA = {   # 6384e980 的文件内容指纹（rx_filter / rx_scrub 与 E6 登记的点头指纹是同一份）
    "poc_pharma/shared/rx_filter.py": "b2f7cc64cf0a5f7461c7f09c3f936afbdcf5e2cf155cb752c3fe59c7014d2515",
    "poc_pharma/shared/rx_scrub.py": "00fe41f52e9adc14bb637d9d855f0f28f443f34982295a6bf9540284dd33ea43",
    "poc_pharma/shared/price_patterns.py": "730fc64f427430eb4b9af72a76f5dc9f57b897285d4a9309b5c66d7be045cf84",
}
_BLOCK_HEAD = "# 价格写法补全（只加备选分支"
_BLOCK_TAIL = "# 本轮补的币种写法（Boss 点头·只加备选分支"


def _strip_e11(rel: str) -> str:
    src = (ROOT / rel).read_text(encoding="utf-8")
    name = "FMT_MORE" if rel.endswith("price_patterns.py") else "_FMT_MORE"
    i, j = src.index(_BLOCK_HEAD), src.index(_BLOCK_TAIL)
    src = src[:i] + src[j:]
    src = src.replace(f'    + "|" + {name}   # 价格写法补全接在最后（见上面那一段·不带捕获组）\n', "", 1)
    src = src.replace('    _FMT_MORE + "|"   # 价格写法补全放最前：同一位置先试前面的分支，才能整段抹（见 _FMT_MORE 上面的说明）\n',
                      "", 1)
    return src.replace('__all__ = ["CCY_MORE", "FMT_MORE", "MASK_MARKS"', '__all__ = ["CCY_MORE", "MASK_MARKS"', 1)


def _block(rel: str) -> str:
    src = (ROOT / rel).read_text(encoding="utf-8")
    blk = src[src.index(_BLOCK_HEAD):src.index(_BLOCK_TAIL)]
    return re.sub(r"(?m)^FMT_MORE = \(", "_FMT_MORE = (", blk).replace("这一段接在 CCY_MORE 最后", "这一段接在 _CCY_MORE 最后")


def test_接法_承重门接在第6条最后_清洗器与两份副本放最前() -> None:
    from poc_pharma.shared import external_kb_guard, topic_pages
    fmt = price_patterns.FMT_MORE
    for ccy in (rx_filter._CCY_MORE, rx_scrub._CCY_MORE, price_patterns.CCY_MORE):
        assert ccy.endswith("|" + fmt)
    assert len(rx_filter._PRICE_PATTERNS) == 6 and rx_filter._PRICE_PATTERNS[5].pattern.endswith("|" + fmt)
    assert rx_scrub._PRICE_PAT.pattern.startswith(fmt + "|[¥￥]")
    assert topic_pages._PRICE_PAT.pattern.startswith(fmt + "|[¥￥]")
    assert external_kb_guard._PRICE_PAT.pattern.startswith(fmt + "|[¥￥]")
    assert price_patterns.MULTI_CCY.endswith("|" + price_patterns.CCY_MORE)


_BASE_PAT_SHA = {   # 6384e980 的各正则串指纹：去掉新段后逐字节相同（= 原有分支一个字没动、顺序没动）
    "filter": "2b3b6a9c8be65fb525ade8e517b2d1dc37596696feec41b90789777ea94e5be5",
    "scrub": "d47f1e873182428f943a6960d14c783ffa6008b2f0aea3b346b34deb9050191a",
    "multi": "452ddf02c49557a3fa177478a5c4da7103ce01ad6eb507bd9866fdeb9b0fdc6a",
    "topic": "4093bcff658995f60c78a2c2a05321991fd5974eb0489b58b47c3d936f91dbfe",
}


def _h(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def test_去掉新段后各正则串与改前相同() -> None:
    from poc_pharma.shared import external_kb_guard, topic_pages
    fmt = price_patterns.FMT_MORE
    tail, head = "|" + fmt, fmt + "|"
    pats = [p.pattern for p in rx_filter._PRICE_PATTERNS]
    pats[5] = pats[5].removesuffix(tail)
    assert _h("\x00".join(pats)) == _BASE_PAT_SHA["filter"]
    assert _h(rx_scrub._PRICE_PAT.pattern.removeprefix(head).removesuffix(tail)) == _BASE_PAT_SHA["scrub"]
    assert _h(price_patterns.MULTI_CCY.removesuffix(tail)) == _BASE_PAT_SHA["multi"]
    assert _h(topic_pages._PRICE_PAT.pattern.removeprefix(head).removesuffix(tail)) == _BASE_PAT_SHA["topic"]
    assert _h(external_kb_guard._PRICE_PAT.pattern.removeprefix(head).removesuffix(tail)) == _BASE_PAT_SHA["scrub"]


def test_判定逻辑一行没动() -> None:
    f = (ROOT / "poc_pharma/shared/rx_filter.py").read_text(encoding="utf-8")
    body = f.split("def filter_rx_price(result: str, tool_results_text: str) -> str:")[1]
    for k in ("has_rx = any(m in tool_results_text for m in _RX_MARKERS)",
              "has_price = any(p.search(result) for p in _PRICE_PATTERNS)", "if has_rx and has_price:",
              "return _safe_reply()", "return result"):
        assert k in body, k
    s = (ROOT / "poc_pharma/shared/rx_scrub.py").read_text(encoding="utf-8")
    body = s.split("async def scrub_text(")[1].split("async def scrub_items")[0]
    for k in ("if not body or not _PRICE_PAT.search(body):", "return _PRICE_PAT.sub(_placeholder(), body)"):
        assert k in body, k


# ── ⑨ 耗时：新段对长串数字 / 空格分组 / 数词不会卡死（原有分支对长串数字本来就慢·登记在交接第 7 节）──────────
@pytest.mark.parametrize("txt", ["1" * 5000, "1,22" * 2000, "123 " * 2000, "one " * 3000, "one-" * 3000, "lima " * 3000,
                                 "price " * 2000, "价格 " * 2000, "一" * 5000 + "元", "1万" * 2000, "１，" * 3000,
                                 "12块" * 2000, "1.5" * 2000, "$" * 3000 + "1"])
def test_新段耗时上限(txt: str) -> None:
    pat = re.compile(price_patterns.FMT_MORE)
    t0 = time.perf_counter()
    pat.search(txt)
    pat.sub("@", txt)
    assert time.perf_counter() - t0 < 1.0


# ── ⑩ 改前认不出的写法（反跑用·撤掉新段这条必红）──────────────────────────────────────────────────────
def test_改前认不出的代表写法现在都认() -> None:
    for t in ("报价1.5万元", "5万美元", "两万元", "三百块", "12块钱", "RM 1.5 juta", "20 bucks", "价格：88", "price 12",
              "unit price: 45.5", "harga 30", "₹1,20,000", "twenty dollars"):
        assert rx_filter.filter_rx_price(f"管制品X {t}", RX_CTX) == rx_filter._RX_SAFE_REPLY, t
    for t, want in (("¥1,200", "@"), ("协议价：12,345.50", "@"), ("€1.500,00", "@"), ("$1.500.000", "@"),
                    ("1 200 €", "@"), ("RM1.2k", "@"), ("C$1,200", "@")):
        assert rx_scrub._PRICE_PAT.sub("@", t) == want, t
