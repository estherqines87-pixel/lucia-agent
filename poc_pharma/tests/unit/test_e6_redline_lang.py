# ruff: noqa: N802
"""价格红线两处中文固定文字按本轮语种出中 / 英 / 马——只换文字。

锁：
① rx_filter 整段替换句 / rx_scrub 占位：本轮登记英 / 马 → 对方语言那一版；中文 / 没登记 / 取语种出错 → 中文原句逐字节不变；
② 英 / 马文字意思与中文一致：没有数字、没有任何价格写法（含本轮新认的币种）、没有汉字、不出模型名 / 厂商名 / 内部代号；
③ 判定逻辑与调用方式不变：filter_rx_price / scrub_text 签名不变，只在函数里懒导入 turn_lang、吞错；中文常量原样保留（老调用方照用）；
④ 下游认「被价格红线换掉 / 抹掉」的地方三种写法都认：语义缓存不缓存、多任务汇总继承受管制判定、流式整帧替换、业务全景当「已抹」、
   查以前的对话从严抹价时占位与本轮同语种（共用 shared/price_patterns 的三语表·与价格红线文件逐字对上）。
"""
from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import price_patterns, rx_filter, rx_scrub, turn_lang
from poc_pharma.tests.unit.test_c1_bizview_core import mem  # noqa: F401 - 复用业务全景内存替身夹具

ROOT = Path(__file__).resolve().parents[3]
RX_CTX = '{"product": "管制品X", "is_prescription": true, "applicable_price": null}'
EN_Q = "How much is product X per box please"
MS_Q = "Berapa harga produk X untuk satu kotak"
ZH_SAFE = (   # 改前的中文原句（逐字节）
    "⚠️ 该查询涉及受管制/敏感品类。\n\n"
    "依规不可向无资质渠道提供价格或报价。如客户为持证机构，"
    "需先核验相应经营/采购资质，核验通过后由人工走合规流程报价。\n\n"
    "如需产品名称、品牌、规格、资质编号等非价格信息，请告知。"
)


class _Turn:
    """在本轮登记一句用户原话（与同事 ask 入口的 turn_lang.scoped 同一条路）。"""

    def __init__(self, text: str) -> None:
        self.text = text
        self.tok: Any = None

    def __enter__(self) -> _Turn:
        self.tok = turn_lang.begin(self.text)
        assert self.tok is not None
        return self

    def __exit__(self, *a: Any) -> None:
        turn_lang.end(self.tok)


async def _names() -> set[str]:
    return {"管制品X"}


@pytest.fixture
def rx_names(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool
    monkeypatch.setattr(kb_tool, "_rx_product_names", _names)


# ── ① 替换句 / 占位按本轮语种 ──────────────────────────────────────────────────────────────────
def test_中文常量原样_没登记就是中文原句() -> None:
    assert rx_filter._RX_SAFE_REPLY == ZH_SAFE
    assert rx_scrub._PLACEHOLDER == "【依规不显示】"
    assert not turn_lang.registered()
    out = rx_filter.filter_rx_price("管制品X 现价 ¥30", RX_CTX)
    assert out == ZH_SAFE and out is rx_filter._RX_SAFE_REPLY


def test_替换句_英马按本轮语种_中文本轮仍是原句() -> None:
    with _Turn(EN_Q):
        assert rx_filter.filter_rx_price("Product X is RM 120 per box.", RX_CTX) == rx_filter._RX_SAFE_REPLY_I18N["en"]
    with _Turn(MS_Q):
        assert rx_filter.filter_rx_price("Produk X RM 120 sekotak.", RX_CTX) == rx_filter._RX_SAFE_REPLY_I18N["ms"]
    with _Turn("管制品X多少钱一盒"):
        assert rx_filter.filter_rx_price("管制品X 单价 120 元", RX_CTX) == ZH_SAFE
    with _Turn("1"):                                            # 判不出（只回了序号）= 中文
        assert rx_filter.filter_rx_price("管制品X ¥30", RX_CTX) == ZH_SAFE
    # 没价格 / 没受管制标记：原样（判定一行没动）
    with _Turn(EN_Q):
        assert rx_filter.filter_rx_price("Product X needs a licence check.", RX_CTX) == "Product X needs a licence check."
        assert rx_filter.filter_rx_price("Vitamin C is RM 12.", '{"product": "Vitamin C"}') == "Vitamin C is RM 12."


def test_取语种出错_一律中文(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*a: Any, **k: Any) -> str:
        raise RuntimeError("x")
    monkeypatch.setattr(turn_lang, "current", _boom)
    assert rx_filter.filter_rx_price("Product X RM 120", RX_CTX) == ZH_SAFE
    assert rx_filter._safe_reply() == ZH_SAFE and rx_scrub._placeholder() == "【依规不显示】"
    monkeypatch.setattr(turn_lang, "current", lambda *a, **k: "ja")   # 不认识的语种 = 中文
    assert rx_filter._safe_reply() == ZH_SAFE and rx_scrub._placeholder() == "【依规不显示】"


async def test_占位_英马按本轮语种_中文与没登记原样(rx_names: None) -> None:
    body = "Customer asked about 管制品X, quoted RM 120 and US$ 30."
    assert await rx_scrub.scrub_text(body) == "Customer asked about 管制品X, quoted 【依规不显示】 and 【依规不显示】."
    with _Turn(EN_Q):
        assert await rx_scrub.scrub_text(body) == "Customer asked about 管制品X, quoted [not shown per policy] and [not shown per policy]."
    with _Turn(MS_Q):
        out = await rx_scrub.scrub_text("Pelanggan tanya 管制品X, harga RM 120.")
        assert out == "Pelanggan tanya 管制品X, harga [tidak dipaparkan mengikut peraturan]."
    with _Turn("管制品X报价多少"):
        assert await rx_scrub.scrub_text("管制品X 现价 ¥120") == "管制品X 现价 【依规不显示】"
    with _Turn(EN_Q):                                           # 不涉受管制品名：一个字不动
        assert await rx_scrub.scrub_text("Vitamin C RM 12") == "Vitamin C RM 12"


# ── ② 英 / 马文字本身 ───────────────────────────────────────────────────────────────────────
_BLACK = re.compile(r"(?i)anthropic|claude|openai|gpt|gemini|deepseek|opus|sonnet|haiku|token|价格红线|知识包|Lucia|人设配置|Boss|Day ?\d")


@pytest.mark.parametrize("lang", ["en", "ms"])
def test_英马文字_无数字无价格写法无汉字无模型名(lang: str) -> None:
    reply = rx_filter._RX_SAFE_REPLY_I18N[lang]
    ph = rx_scrub._PLACEHOLDER_I18N[lang]
    for s in (reply, ph):
        assert not re.search(r"\d", s), s
        assert not re.search(r"[一-鿿]", s), s
        assert not _BLACK.search(s), s
        assert not any(p.search(s) for p in rx_filter._PRICE_PATTERNS), s
        assert not rx_scrub._PRICE_PAT.search(s), s
        for pat in _copies():
            assert not pat.search(s), s
    assert reply.startswith("⚠️ ") and reply.count("\n\n") == ZH_SAFE.count("\n\n") == 2   # 三段，与中文同结构
    assert "\\" not in ph                                       # 作 re.sub 替换串用：不能有反斜杠 / 组引用


def _copies() -> list[re.Pattern[str]]:
    from poc_pharma.shared import external_kb_guard, kb_tool, topic_pages
    return [kb_tool._PRICE_PAT, topic_pages._PRICE_PAT, external_kb_guard._PRICE_PAT]


def test_替换句被价格红线再过一遍仍是自己_不会套娃() -> None:
    for lang in ("en", "ms"):
        r = rx_filter._RX_SAFE_REPLY_I18N[lang]
        assert rx_filter.filter_rx_price(r, RX_CTX) == r


# ── ③ 结构：只换文字、懒导入、吞错 ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize("rel", ["poc_pharma/shared/rx_filter.py", "poc_pharma/shared/rx_scrub.py"])
def test_价格红线文件_顶层只导入re_turn_lang只在函数里懒导入并吞错(rel: str) -> None:
    src = (ROOT / rel).read_text(encoding="utf-8")
    tree = ast.parse(src)
    top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    names = sorted({a.name for n in top for a in n.names})
    assert names in (["annotations", "re"],), names          # 顶层只有 from __future__ import annotations + import re
    lazy = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module == "poc_pharma.shared.turn_lang"]
    assert len(lazy) == 1 and [a.name for a in lazy[0].names] == ["current"]
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in ("_safe_reply", "_placeholder"))
    assert isinstance(fn.body[-1], ast.Try) and fn.body[-1].handlers and fn.body[-1].handlers[0].type.id == "Exception"  # type: ignore[union-attr]
    assert "judge" not in src and "doc_lang" not in src       # 旧锁：价格红线文件不碰判断引擎 / 对外文件语种


def test_签名与调用方式不变() -> None:
    import inspect
    assert str(inspect.signature(rx_filter.filter_rx_price)) == "(result: 'str', tool_results_text: 'str') -> 'str'"
    assert str(inspect.signature(rx_scrub.scrub_text)) == "(text: 'str') -> 'str'"
    assert rx_scrub.__all__ == ["scrub_items", "scrub_text"]
    f = (ROOT / "poc_pharma/shared/rx_filter.py").read_text(encoding="utf-8")
    body = f.split("def filter_rx_price(")[1]
    assert "has_rx = any(m in tool_results_text for m in _RX_MARKERS)" in body
    assert "has_price = any(p.search(result) for p in _PRICE_PATTERNS)" in body
    assert "if has_rx and has_price:" in body and "return result" in body
    s = (ROOT / "poc_pharma/shared/rx_scrub.py").read_text(encoding="utf-8")
    body = s.split("async def scrub_text(")[1].split("async def scrub_items")[0]
    for k in ("if not body or not _PRICE_PAT.search(body):", "names = await _rx_product_names()",
              "if not names or not any(n and n in body for n in names):", "return _PRICE_PAT.sub(_placeholder(), body)"):
        assert k in body, k


# ── ④ 下游三种写法都认 ──────────────────────────────────────────────────────────────────────
def test_三语表与价格红线文件逐字对上() -> None:
    assert price_patterns.MASK_TEXTS == (rx_scrub._PLACEHOLDER, rx_scrub._PLACEHOLDER_I18N["en"], rx_scrub._PLACEHOLDER_I18N["ms"])
    for t, m in zip(price_patterns.MASK_TEXTS, price_patterns.MASK_MARKS, strict=True):
        assert m in t and price_patterns.masked(t) and price_patterns.masked(f"金额 {t} 元")
    replies = (rx_filter._RX_SAFE_REPLY, rx_filter._RX_SAFE_REPLY_I18N["en"], rx_filter._RX_SAFE_REPLY_I18N["ms"])
    for r, m in zip(replies, price_patterns.RX_REPLY_MARKS, strict=True):
        assert m in r
    for bad in (None, 120, ["【依规不显示】"], "", "not shown", "120 元"):
        assert not price_patterns.masked(bad)


async def test_语义缓存_英马替换句同样不缓存(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import semantic_cache as sc
    from poc_pharma.shared.operator_context import current_operator, current_web_uid
    from poc_pharma.tests.unit.test_semantic_cache import _wire
    t1, t2 = current_operator.set(""), current_web_uid.set("")
    try:
        _wire(monkeypatch)
        assert set(price_patterns.RX_REPLY_MARKS[1:]) <= set(sc._NEVER_CACHE_MARKS)   # 中文原来就由「依规不可」认
        assert any(m in rx_filter._RX_SAFE_REPLY for m in sc._NEVER_CACHE_MARKS)
        for lang in ("en", "ms"):
            assert await sc.put("sales", "Amoxicillin price", rx_filter._RX_SAFE_REPLY_I18N[lang], {"query_product"}) is False
        assert await sc.put("sales", "阿莫西林多少钱", rx_filter._RX_SAFE_REPLY, {"query_product"}) is False
    finally:
        current_operator.reset(t1)
        current_web_uid.reset(t2)


def test_多任务汇总_英马替换句同样继承受管制判定() -> None:
    src = (ROOT / "poc_pharma/dashboard_api.py").read_text(encoding="utf-8")
    seg = src[src.index("async def _aggregate_replies("):src.index('@router.post("/api/dashboard/ask-multi")')]
    for m in price_patterns.RX_REPLY_MARKS:
        assert f'"{m}"' in seg, m
    assert '_ctx += "\\nis_prescription"' in seg


async def test_流式_英文本轮整帧换成英文替换句并封口() -> None:
    from poc_pharma.shared.streaming import StreamGuard
    frames: list[str] = []

    async def col(t: str) -> None:
        frames.append(t)
    with _Turn(EN_Q):
        g = StreamGuard(col)
        g.tool_results_text = "is_prescription compliance_note"
        await g.feed("Product X is RM 120 per box\n")   # 句末不带英文句号（句号算「价格可能没写完」会押后）
        await g.feed("More text\n")
    assert frames[-1] == rx_filter._RX_SAFE_REPLY_I18N["en"] and not g.enabled
    src = (ROOT / "poc_pharma/shared/streaming.py").read_text(encoding="utf-8")
    assert "from poc_pharma.shared.rx_filter import filter_rx_price\n" in src and "snapshot = safe" in src
    assert "_RX_SAFE_REPLY" not in src                          # 不再写死中文句：整帧换成价格红线这次给的那一句


def test_业务全景与信息不一致_三种占位都当已抹() -> None:
    bv = (ROOT / "poc_pharma/shared/bizview.py").read_text(encoding="utf-8")
    assert "from poc_pharma.shared.price_patterns import masked as _rx_masked" in bv
    assert "    if _rx_masked(value):   # 上游（单据识别 / 导入预览）已经按价格红线抹过的值" in bv
    assert '"依规不显示" in value' not in bv
    bc = (ROOT / "poc_pharma/shared/bizview_conflicts.py").read_text(encoding="utf-8")
    assert "and not _rx_masked(v):" in bc and '"依规不显示" not in v' not in bc


@pytest.mark.parametrize("ph", list(price_patterns.MASK_TEXTS))
async def test_业务全景_三种占位进来都记成已抹(mem: Any, ph: str) -> None:  # noqa: F811
    from poc_pharma.shared import bizview as bv
    aid = await bv.record_assertion(7, source="doc", source_ref="d1", entity_kind="customer",
                                    entity_key={"name": "示例客户"}, field="note", value=f"Price {ph} per box")
    assert aid is not None
    row = mem.state.assertions[aid]
    assert row["masked"] is True and row["value_json"] == "null", row


async def test_查以前的对话_从严抹价时占位与本轮同语种(monkeypatch: pytest.MonkeyPatch, rx_names: None) -> None:
    from poc_pharma.shared import injection_guard
    from poc_pharma.shared import past_chats as pc

    class _V:
        def blocked(self) -> bool:
            return False

    async def _inspect(*a: Any, **k: Any) -> _V:
        return _V()
    monkeypatch.setattr(injection_guard, "inspect", _inspect)
    texts = ["管制品X goes through a special channel", "Channel unit price RM 120"]   # 品名与价格分在两段
    with _Turn(EN_Q):
        out = await pc.sanitize(texts, "")
    assert "RM 120" not in out[1] and "[not shown per policy]" in out[1] and "【依规不显示】" not in str(out)
    out = await pc.sanitize(texts, "")
    assert "【依规不显示】" in out[1]                              # 没登记 = 中文原样
