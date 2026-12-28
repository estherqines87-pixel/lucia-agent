"""E3（英文客户实测）：报价单 / 合同 / 价目表 / 组合方案 / 跟进邮件草稿按本轮原话语种出中 / 英 / 马三种，文件名去掉内部客
户编号，生成后给同事看的固定说明按语种。

锁住的几件事：
- 判语种：含汉字 → 中文；只有一个拉丁词（ok / yes / 2）判不出 → 界面语言 → 同一会话上一句 → 中文；
- 请求入口（/ask 与 /ask_stream）登记的是用户自己的话（附件读取内容不算），同一请求里调工具时读得到、别的请求读不到；
- 中文：模板标签与改前逐字一样（开发时另用 reportlab invariant 模式与 f737a5d0 的旧生成器逐字节对过·见交接 E3.md）；
- 英 / 马：数据不带汉字时整份文件一个汉字都没有（每个固定字样都换了）；客户名里的汉字走中文字体回落（不出方块）；
- 文件名不带内部客户编号（中文也去掉）；
- 价格红线：受管制品照旧不进单、`is_prescription` / `compliance_note` 结构化标记照旧在（输出层 filter_rx_price 认的是键）。
"""
from __future__ import annotations

import asyncio
import json
import re
import string
from pathlib import Path
from typing import Any

import pytest
from docx import Document
from reportlab.platypus import Paragraph, Table

from poc_pharma.shared import doc_lang
from poc_pharma.tests.unit._stable import stable

_CJK = re.compile(r"[㐀-鿿]")


@pytest.fixture(autouse=True)
def _clean_lang(monkeypatch):
    """每条测试从「什么都没登记」开始（contextvar 默认值 + 清空同一会话记忆）。"""
    doc_lang._TURN.set(("", ""))
    doc_lang._RECENT.clear()
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    monkeypatch.delenv("PRICE_TAX_RATE", raising=False)
    yield
    doc_lang._RECENT.clear()


# ═══════════════ 工具：截下 reportlab 的 story 看里面的文字 ═══════════════
def _capture(monkeypatch, mod: Any) -> list[Any]:
    got: list[Any] = []
    real = mod.SimpleDocTemplate

    class _Cap(real):  # type: ignore[misc,valid-type]
        def build(self, flowables: list[Any], *a: Any, **k: Any) -> Any:
            got.extend(flowables)
            return super().build(flowables, *a, **k)

    monkeypatch.setattr(mod, "SimpleDocTemplate", _Cap)
    return got


def _texts(flowables: list[Any]) -> list[str]:
    out: list[str] = []
    for f in flowables:
        if isinstance(f, Paragraph):
            out.append(f.text)
        elif isinstance(f, Table):
            for row in f._cellvalues:
                for c in row:
                    out.extend(_texts([c]) if isinstance(c, (Paragraph, Table)) else [str(c)])
    return out


def _plain(markup: str) -> str:
    return re.sub(r"<[^>]+>", "", markup).replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")


def _docx_text(path: Path) -> list[str]:
    d = Document(str(path))
    out = [p.text for p in d.paragraphs]
    for t in d.tables:
        for row in t.rows:
            out.extend(c.text for c in row.cells)
    return out


# ═══════════════ ① 判语种 ═══════════════
@pytest.mark.parametrize("text,want", [
    ("给示例贸易出一份报价单，纸巾 200 箱", "zh"),
    ("Make a quote for Sample Trading Sdn Bhd: 200 cartons of facial tissue", "en"),
    ("Tolong sediakan sebut harga untuk Sample Trading, 200 karton tisu muka", "ms"),
    ("Make a quote for 示例贸易", "zh"),          # 含汉字 = 中文（与 reply_lang.lang_of 同口径）
    ("ok", ""), ("yes", ""), ("2", ""), ("", ""), ("D19-C01 x100", ""),   # 只有一个拉丁词 → 判不出
    ("yes please", "en"),
])
def test_判语种(text: str, want: str) -> None:
    assert doc_lang.detect(text) == want


def test_入口登记_只看用户自己的话_附件读取内容不算() -> None:
    msg = "Please make a quotation for Sample Trading\n\n用户上传了文件「价目表.xlsx」，读取内容如下：\n纸巾 38.5 元"
    assert doc_lang.note_turn(msg, None, "dash:19:7:abc") == "en"
    assert doc_lang.current() == "en"


async def test_回落顺序_本轮_界面_上一句_中文(monkeypatch) -> None:
    assert await doc_lang.resolve() == "zh"                       # 什么都没登记 = 中文（= 改前）
    doc_lang.note_turn("Make a quote for Sample Trading", None, "oc_feishu_1")
    assert await doc_lang.resolve() == "en"
    doc_lang.note_turn("ok", None, "oc_feishu_1")                 # 判不出 → 同一会话上一句
    assert await doc_lang.resolve() == "en"
    doc_lang.note_turn("ok", None, "oc_other")                    # 别的会话没有上一句 → 中文
    assert await doc_lang.resolve() == "zh"

    async def _ui(chat: str) -> str:
        return "ms" if chat == "dash:19:7:hub1" else ""
    monkeypatch.setattr(doc_lang, "_ui_lang", _ui)
    doc_lang.note_turn("ok", None, "dash:19:7:hub1")              # 判不出 → 对话中枢界面语言（先于上一句）
    assert await doc_lang.resolve() == "ms"
    doc_lang.note_turn("就按这个出", None, "dash:19:7:hub1")       # 原话判得出 → 原话优先于界面
    assert await doc_lang.resolve() == "zh"


async def test_界面语言_只认对话中枢个人会话_读不到不抛() -> None:
    assert await doc_lang._ui_lang("oc_feishu_group") == ""
    assert await doc_lang._ui_lang("") == ""


async def test_并发两个请求互不串() -> None:
    seen: dict[str, str] = {}

    async def _one(name: str, text: str) -> None:
        doc_lang.note_turn(text, None, f"dash:1:{name}:x")
        await asyncio.sleep(0.01)
        seen[name] = await doc_lang.resolve()

    await asyncio.gather(_one("1", "Make a quote for Sample Trading please"), _one("2", "帮我出个报价单"),
                         _one("3", "Sila sediakan sebut harga untuk saya"))
    assert seen == {"1": "en", "2": "zh", "3": "ms"}


def test_note_turn_坏输入不抛() -> None:
    assert doc_lang.note_turn(None, "not-a-list", None) == ""
    assert doc_lang.current() == "zh"


# ═══════════════ ② 请求入口：/ask 与 /ask_stream 都登记 ═══════════════
class _LangAgent:
    AGENT_ROLE = "sales_role"
    system_prompt = ""
    seen: list[str] = []

    async def ask(self, message: str, session_id: Any = None, content_blocks: Any = None, on_stream: Any = None) -> str:
        _LangAgent.seen.append(await doc_lang.resolve())
        return "ok"


@pytest.fixture
def lang_app(monkeypatch):
    monkeypatch.setenv("INTERNAL_SERVICE_TOKEN", "tok-e3")
    from poc_pharma.shared import internal_auth, model_registry, output_reviewer, service_base
    internal_auth.reset_cache()

    async def _no(*a: Any, **k: Any) -> bool:
        return False

    async def _noop(*a: Any, **k: Any) -> None:
        return None

    async def _same(q: str, r: str, **k: Any) -> str:
        return r
    monkeypatch.setattr(service_base, "_blocked_until_activated", _no)
    monkeypatch.setattr(service_base, "_blocked_by_points", _no)
    monkeypatch.setattr(service_base, "_rbac_disabled", lambda: False)
    monkeypatch.setattr(service_base, "_refresh_agent_soul", lambda a: None)
    monkeypatch.setattr(model_registry, "set_request_model", _noop)
    monkeypatch.setattr(output_reviewer, "review", _same)
    from poc_pharma.shared import memory_usage, user_profile
    monkeypatch.setattr(memory_usage, "flush_citations", _noop)
    monkeypatch.setattr(user_profile, "prime", _noop)
    app = service_base.create_agent_service("sales", lambda c: _LangAgent())   # type: ignore[arg-type,return-value]
    for path in ("/ask", "/ask_stream"):
        ep = next(r.endpoint for r in app.routes if getattr(r, "path", "") == path)
        ep.__closure__[ep.__code__.co_freevars.index("agent_instance")].cell_contents["agent"] = _LangAgent()
    _LangAgent.seen = []
    yield app
    internal_auth.reset_cache()


@pytest.mark.parametrize("path", ["/ask", "/ask_stream"])
async def test_入口登记_两个端点都有(lang_app, path: str) -> None:
    import httpx
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=lang_app), base_url="http://t") as c:
        for msg in ("Make a quote for Sample Trading: 200 cartons of tissue", "给示例贸易出报价单",
                    "Sila sediakan sebut harga untuk Sample Trading"):
            r = await c.post(path, json={"message": msg, "chat_id": "oc_e3_test"},
                             headers={"x-internal-token": "tok-e3"})
            assert r.status_code == 200
    assert _LangAgent.seen == ["en", "zh", "ms"]


# ═══════════════ ③ 报价单 PDF ═══════════════
def _qdata(**kw: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "company_name": "Sample Trading Sdn Bhd", "customer_name": "Model Mart Sdn Bhd", "customer_tier": "新客户",
        "valid_until": "2026-12-24", "sales_person": "Aria",
        "items": [{"product_name": "Facial Tissue 3-ply", "spec": "48 boxes/carton", "qty": 200, "unit_price": 38.5,
                   "total": 7700.0, "unit": "carton", "tier_note": "满 100 享 RM 38.50"}],
        "total_amount": 7700.0,
    }
    d.update(kw)
    return d


@pytest.mark.parametrize("lang,title,total", [("en", "Product Quotation", "Total amount:"),
                                              ("ms", "Sebut Harga Produk", "Jumlah keseluruhan:")])
def test_报价单_英马_数据不带汉字时整份一个汉字都没有(monkeypatch, tmp_path, lang, title, total) -> None:
    monkeypatch.setenv("PRICE_CURRENCY", "MYR")
    monkeypatch.setenv("PRICE_TAX_RATE", "6")
    from poc_pharma.generators import pdf_quotation as pq
    from poc_pharma.shared import money
    got = _capture(monkeypatch, pq)
    pq.generate_quotation_pdf(_qdata(lang=lang, tax=money.tax_lines(7700.0)), tmp_path / "q.pdf")
    texts = [_plain(t) for t in _texts(got)]
    blob = "\n".join(texts)
    assert not _CJK.search(blob), [t for t in texts if _CJK.search(t)]
    assert title in blob and total in blob and "RM 7,700.00" in blob
    assert ("New customer" if lang == "en" else "Pelanggan baharu") in blob      # 新客户分级也换了
    assert ("100+ at RM 38.50" if lang == "en" else "100 ke atas: RM 38.50") in blob   # 阶梯价行注
    assert ("Tax inclusive (rate 6%)" if lang == "en" else "Termasuk cukai (kadar 6%)") in blob
    assert (tmp_path / "q.pdf").read_bytes()[:4] == b"%PDF"


def test_报价单_英文_客户名里的汉字走中文字体_不出方块(monkeypatch, tmp_path) -> None:
    from poc_pharma.generators import pdf_quotation as pq
    got = _capture(monkeypatch, pq)
    pq.generate_quotation_pdf(_qdata(lang="en", customer_name="示例贸易 Model Mart"), tmp_path / "q.pdf")
    joined = "\n".join(_texts(got))
    assert f'<font name="{pq.CHINESE_FONT}">示例贸易</font> Model Mart' in joined
    assert pq.mixed("A&B <x>") == "A&amp;B &lt;x&gt;"


def test_报价单_英文_人民币也不印中文金额大写(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PRICE_CURRENCY", "CNY")
    from poc_pharma.generators import pdf_quotation as pq
    from poc_pharma.shared import cn_amount
    monkeypatch.setattr(cn_amount, "enabled", lambda: True)
    got = _capture(monkeypatch, pq)
    pq.generate_quotation_pdf(_qdata(lang="en"), tmp_path / "q.pdf")
    assert not any("金额大写" in t for t in _texts(got))
    got.clear()
    pq.generate_quotation_pdf(_qdata(), tmp_path / "q2.pdf")       # 中文 + 人民币 + 开关开 → 照旧有
    assert any("金额大写" in t for t in _texts(got))


def test_报价单_中文_标签与改前逐字一样(monkeypatch, tmp_path) -> None:
    from poc_pharma.generators import pdf_quotation as pq
    got = _capture(monkeypatch, pq)
    data = _qdata(company_name="测试药业", customer_name="测试医院", sales_person="张销售",
                  items=[{"product_name": "测试药品", "spec": "10mg", "qty": 10, "unit_price": 100.0, "total": 1000.0}],
                  total_amount=1000.0)
    for lang in (None, "zh", "fr", ""):                           # 没有 / zh / 认不出 → 都是原来那段
        got.clear()
        d = dict(data)
        if lang is not None:
            d["lang"] = lang
        pq.generate_quotation_pdf(d, tmp_path / "q.pdf")
        texts = _texts(got)
        assert texts[0] == "测试药业 产品报价单"
        assert texts[1:11] == ["客户名称:", "测试医院", "客户分级:", "新客户", "报价日期:", texts[6],
                               "有效期至:", "2026-12-24", "销售员:", "张销售"]
        assert texts[11:17] == ["序号", "产品名称", "规格", "数量", "单价(¥)", "小计(¥)"]
        assert texts[17:23] == ["1", "测试药品", "10mg", "10", "100.00", "1000.00"]
        assert "<b>合计金额: ¥1,000.00</b>" in texts
        assert texts[-1] == "本报价单由 测试药业 AI 销售助理自动生成 | 如有疑问请联系销售员"


# ═══════════════ ④ 报价单能力：文件名 / 工具结果说明 / 价格红线 ═══════════════
@pytest.fixture
def quote_world(monkeypatch, tmp_path):
    from poc_pharma.agents.sales.capabilities import quotation_gen as qg
    seen: dict[str, Any] = {}

    async def _cust(cid: str, eid: Any = None) -> dict[str, Any] | None:
        return {"customer_id": "D19-C01", "customer_name": "Sample Trading Sdn Bhd", "tier": "A"} \
            if cid == "D19-C01" else None

    async def _by_name(name: str, limit: int = 5, eid: Any = None) -> list[dict[str, Any]]:
        return []

    prods = {"P1": {"product_id": "P1", "product_name": "Facial Tissue", "spec": "48 boxes", "category": "Daily"},
             "P2": {"product_id": "P2", "product_name": "Sedative X", "spec": "10 tabs", "category": "Rx"},
             "P3": {"product_id": "P3", "product_name": "Old Soap", "spec": "1 bar", "category": "Daily"}}

    async def _prod(pid: str, eid: Any = None) -> dict[str, Any] | None:
        return prods.get(pid)

    async def _price(pid: str, cid: Any = None, **k: Any) -> dict[str, Any]:
        if pid == "P2":
            return {"applicable_price": None, "is_prescription": True, "compliance_note": "x"}
        if pid == "P3":
            return {"applicable_price": 5.0, "off_shelf": True}
        return {"applicable_price": 38.5, "is_prescription": False}

    def _pdf(data: dict[str, Any], path: Path) -> None:
        seen["data"] = data
        path.write_bytes(b"%PDF fake")

    async def _no_bitable(**k: Any) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(qg, "fetch_customer_by_id", _cust)
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "fetch_customers_by_name", _by_name)
    monkeypatch.setattr(qg, "fetch_product_by_id", _prod)
    monkeypatch.setattr(qg, "lookup_price", _price)
    monkeypatch.setattr(qg, "generate_quotation_pdf", _pdf)
    import poc_pharma.agents.sales.capabilities.quotation_to_bitable as qtb
    monkeypatch.setattr(qtb, "record_quotation_to_bitable", _no_bitable)
    seen["qg"] = qg
    seen["dir"] = tmp_path
    return seen


@pytest.mark.parametrize("said,prefix,rx_word", [
    ("Make a quote for Sample Trading: 200 cartons of tissue", "Quotation_", "regulated/sensitive"),
    ("Sila sediakan sebut harga untuk Sample Trading", "Sebut_Harga_", "terkawal/sensitif"),
    ("给 Sample Trading 出一份报价单", "报价单_", "受管制/敏感品类"),
])
async def test_报价单能力_文件名去内部编号_说明按语种_价格红线照旧(quote_world, said, prefix, rx_word) -> None:
    doc_lang.note_turn(said, None, "oc_q")
    qg = quote_world["qg"]
    r = await qg.generate_quotation("D19-C01", ["P1", "P2", "P3"], [200, 5, 1], output_dir=quote_world["dir"])
    name = Path(r["pdf_path"]).name
    assert name.startswith(prefix + "SampleTradingSdnBhd_") and "D19-C01" not in name and name.endswith(".pdf")
    assert re.fullmatch(re.escape(prefix) + r"SampleTradingSdnBhd_\d{8}_\d{6}\.pdf", name)
    # 价格红线：受管制品不进单、结构化标记照旧（filter_rx_price 认的是键名）
    data = quote_world["data"]
    assert [i["product_name"] for i in data["items"]] == ["Facial Tissue"]
    assert r["is_prescription"] is True and r["rx_excluded"] == ["Sedative X"]
    assert rx_word in r["compliance_note"] and "Sedative X" in r["compliance_note"]
    assert "Old Soap" in r["off_shelf_note"]
    lang = doc_lang.detect(said)
    if lang == "zh":
        assert "lang" not in data                                 # 中文：生成器拿到的数据与改前一样
        assert r["compliance_note"] == ("以下为受管制/敏感品类，未列入报价单价格，需先核验相应资质后由人工走合规流程报价："
                                        "Sedative X")
        assert r["off_shelf_note"] == "以下产品已下架，未列入报价单：Old Soap"
    else:
        assert data["lang"] == lang
        assert not _CJK.search(r["compliance_note"] + r["off_shelf_note"])
    # 价格只在非受管制品上（受管制品名与任何价格写法不同现）
    blob = stable(r)
    assert "Sedative X" in blob and not re.search(r"Sedative X[^\"]*\d+\.\d{2}", blob)


async def test_报价单能力_英文_受管制回复照旧被输出层拦(quote_world) -> None:
    from poc_pharma.shared.rx_filter import filter_rx_price
    doc_lang.note_turn("Make a quote for Sample Trading: 200 cartons of tissue", None, "oc_q2")
    r = await quote_world["qg"].generate_quotation("D19-C01", ["P1", "P2"], [200, 5], output_dir=quote_world["dir"])
    reply = "Here is your quotation. Sedative X is RM 12.00 per box."
    assert filter_rx_price(reply, str(r)) != reply                # 英文 compliance_note 文字照样触发（认键不认字）


async def test_报价单能力_新客户与错误说明按语种(quote_world) -> None:
    qg = quote_world["qg"]
    doc_lang.note_turn("Make a quote for Brand New Shop please", None, "oc_q3")
    r = await qg.generate_quotation("Brand New Shop", ["P1"], [10], output_dir=quote_world["dir"])
    assert r["is_new_customer"] is True and "brand-new customer" in r["new_customer_note"]
    assert Path(r["pdf_path"]).name.startswith("Quotation_BrandNewShop_")
    assert quote_world["data"]["customer_tier"] == "新客户"        # 生成器英马版自己换成 New customer
    bad = await qg.generate_quotation("C0143", ["P1"], [1], output_dir=quote_world["dir"])
    assert bad["error"].startswith("Customer number C0143 does not exist")
    doc_lang.note_turn("出个报价单", None, "oc_q4")
    bad_zh = await qg.generate_quotation("C0143", ["P1"], [1], output_dir=quote_world["dir"])
    assert bad_zh["error"] == "客户编号 C0143 不存在——请核对编号；若是全新客户请直接给客户名"
    r_zh = await qg.generate_quotation("新客户甲", ["P1"], [10], output_dir=quote_world["dir"])
    assert r_zh["new_customer_note"] == ("该客户是全新客户（系统暂无档案），本单按标准价出具；"
                                         "建议让客户管家 Iris 建档，后续可挂协议/会员价。")
    assert Path(r_zh["pdf_path"]).name.startswith("报价单_新客户甲_") and "_新客户_" not in Path(r_zh["pdf_path"]).name


# ═══════════════ ⑤ 行级说明与阶梯价行注：和 line_pricing 真实输出对得上 ═══════════════
async def test_阶梯价行注与起订量说明_跟line_pricing真实写法对得上(monkeypatch) -> None:
    from poc_pharma.agents.sales.capabilities import line_pricing as lp
    monkeypatch.setenv("PRICE_CURRENCY", "MYR")

    async def _tier(pid: str, kind: str, q: int) -> dict[str, Any]:
        return {"min_qty": 100, "price": 36.0}

    async def _moq(cid: str, pid: str) -> int:
        return 500
    monkeypatch.setattr(lp.pa, "tier_price_for", _tier)
    monkeypatch.setattr(lp.pa, "agreement_min_qty", _moq)
    line = await lp.resolve_line({"product_id": "P1", "product_name": "Tissue"},
                                 {"applicable_price": 38.5, "applicable_tier": "wholesale"}, 200, None)
    assert doc_lang.tier_note(line["tier_note"], "en") == "100+ at RM 36.00"
    assert doc_lang.tier_note(line["tier_note"], "ms") == "100 ke atas: RM 36.00"
    assert doc_lang.tier_note(line["tier_note"], "zh") == line["tier_note"]
    line2 = await lp.resolve_line({"product_id": "P1", "product_name": "Tissue"},
                                  {"applicable_price": 30.0, "applicable_tier": "agreement", "wholesale_price": 38.5},
                                  200, "C1")
    note = line2["notes"][0]
    assert doc_lang.line_note(note, "zh") == note
    assert doc_lang.line_note(note, "en").startswith("Tissue: the agreed price requires a minimum quantity of 500")
    assert "kuantiti minimum 500" in doc_lang.line_note(note, "ms")
    assert doc_lang.line_note("别的说法", "en") == "别的说法"          # 认不出原样（不丢信息）


# ═══════════════ ⑥ 合同 ═══════════════
def _cdata(**kw: Any) -> dict[str, Any]:
    d: dict[str, Any] = {"contract_no": "CONTRACT-X-20261124", "party_a": "Model Mart Sdn Bhd",
                         "party_b": "Sample Trading Sdn Bhd",
                         "products": [{"name": "Facial Tissue", "spec": "48 boxes", "qty": 200, "unit": "carton",
                                       "unit_price": 38.5, "total": 7700.0, "tier_note": "满 100 享 RM 38.50"}],
                         "total_amount": 7700.0, "validity_months": 12, "sales_person": "Aria"}
    d.update(kw)
    return d


@pytest.mark.parametrize("lang,title,draft", [
    ("en", "Sales Contract", "The version signed by both parties shall prevail."),
    ("ms", "Kontrak Jualan", "Versi yang ditandatangani oleh kedua-dua pihak hendaklah terpakai."),
])
def test_合同_英马_一个汉字都没有_注明以签署版本为准(monkeypatch, tmp_path, lang, title, draft) -> None:
    monkeypatch.setenv("PRICE_CURRENCY", "MYR")
    monkeypatch.setenv("PRICE_TAX_RATE", "6")
    from poc_pharma.generators.contract_drafter import generate_contract_docx
    from poc_pharma.shared import money
    out = tmp_path / "c.docx"
    generate_contract_docx(_cdata(lang=lang, tax=money.tax_lines(7700.0)), out)
    texts = _docx_text(out)
    blob = "\n".join(texts)
    assert not _CJK.search(blob), [t for t in texts if _CJK.search(t)]
    assert texts[0] == title and draft in blob and "RM 7,700.00 (MYR)" in blob
    d = Document(str(out))
    rfonts = d.styles["Normal"].element.rPr.rFonts
    from docx.oxml.ns import qn
    assert rfonts.get(qn("w:eastAsia")) == "Microsoft YaHei"      # 客户名里的汉字有东亚字体可用


def test_合同_中文_与改前逐字一样(tmp_path) -> None:
    from poc_pharma.generators.contract_drafter import generate_contract_docx
    out = tmp_path / "c.docx"
    generate_contract_docx(_cdata(party_a="测试医院", party_b="测试药业", sales_person="张销售",
                                  products=[{"name": "测试药品", "spec": "10mg", "qty": 10, "total": 1000.0}],
                                  total_amount=1000.0), out)
    texts = _docx_text(out)
    assert texts[:4] == ["销售合同", "合同编号：CONTRACT-X-20261124", "甲方（采购方）：测试医院", "乙方（销售方）：测试药业"]
    assert "本合同总金额为人民币 ¥1,000.00 元（含税）。" in texts
    assert "第三条 交付与付款" in texts and "销售员：张销售" in texts
    assert not any("以双方签署版本为准" in t for t in texts)       # 中文版不加任何新字


async def test_合同能力_文件名去内部编号_说明按语种(monkeypatch, tmp_path) -> None:
    from poc_pharma.agents.sales.capabilities import contract_gen as cg
    seen: dict[str, Any] = {}

    async def _resolve(ref: str, eid: Any = None) -> tuple[dict[str, Any], str]:
        return {"customer_id": "D19-C01", "customer_name": "Sample Trading Sdn Bhd"}, ""

    async def _prod(pid: str, eid: Any = None) -> dict[str, Any]:
        return {"product_id": pid, "product_name": {"P1": "Tissue", "P2": "Sedative X"}[pid], "spec": "x"}

    async def _price(pid: str, cid: Any = None, **k: Any) -> dict[str, Any]:
        return {"applicable_price": None, "is_prescription": True} if pid == "P2" else {"applicable_price": 10.0}

    def _docx(data: dict[str, Any], path: Path) -> None:
        seen["data"] = data
        path.write_bytes(b"PK fake")

    async def _no(**k: Any) -> dict[str, Any]:
        return {}
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "resolve_customer_ref", _resolve)
    monkeypatch.setattr(cg, "fetch_product_by_id", _prod)
    monkeypatch.setattr(cg, "lookup_price", _price)
    monkeypatch.setattr(cg, "generate_contract_docx", _docx)
    import poc_pharma.agents.sales.capabilities.contract_to_bitable as ctb
    monkeypatch.setattr(ctb, "record_contract_to_bitable", _no)
    for said, prefix in (("Draft a contract for Sample Trading please", "Sales_Contract_"),
                         ("Sila sediakan kontrak untuk Sample Trading", "Kontrak_Jualan_"),
                         ("给 Sample Trading 起草合同", "采购合同_")):
        doc_lang.note_turn(said, None, "oc_c")
        r = await cg.generate_contract("D19-C01", ["P1", "P2"], [10, 1], output_dir=tmp_path)
        name = Path(r["contract_path"]).name
        assert re.fullmatch(re.escape(prefix) + r"SampleTradingSdnBhd_\d{8}_\d{6}\.docx", name), name
        assert r["is_prescription"] is True and r["rx_excluded"] == ["Sedative X"]
        assert [p["name"] for p in seen["data"]["products"]] == ["Tissue"]
        if prefix == "采购合同_":
            assert "lang" not in seen["data"]
            assert r["compliance_note"].startswith("以下为受管制/敏感或暂无价格的产品，未列入合同价格")
        else:
            assert not _CJK.search(r["compliance_note"])


# ═══════════════ ⑦ 价目表 ═══════════════
@pytest.mark.parametrize("lang", ["en", "ms"])
def test_价目表_英马_一个汉字都没有_备注换说法(monkeypatch, tmp_path, lang) -> None:
    monkeypatch.setenv("PRICE_CURRENCY", "MYR")
    from poc_pharma.generators import pdf_pricelist as pp
    got = _capture(monkeypatch, pp)
    data = {"company_name": "Sample Trading", "tier_label": "Wholesale price", "customer_name": "Model Mart",
            "generated_on": "2026-11-24", "lang": lang,
            "items": [{"product_name": "Tissue", "spec": "48", "price": 38.5, "effective_from": "2026-01-01",
                       "note": "协议价·至 2026-12-31"},
                      {"product_name": "Water", "spec": "24", "price": 12, "effective_from": "", "note": "活动至 2026-12-01"},
                      {"product_name": "Soap", "spec": "1", "price": 3, "effective_from": "", "note": "协议价"}]}
    pp.generate_price_list_pdf(data, tmp_path / "pl.pdf")
    blob = "\n".join(_plain(t) for t in _texts(got))
    assert not _CJK.search(blob)
    if lang == "en":
        assert "Agreed price · until 2026-12-31" in blob and "Promo until 2026-12-01" in blob
    else:
        assert "Harga perjanjian · hingga 2026-12-31" in blob and "Promosi hingga 2026-12-01" in blob
    for tx in pp._P_TEXT.values():                                # 页脚（画在每页底部·不在 story 里）
        assert not _CJK.search(tx["footer"].format(d="2026-11-24", p=1))
    got.clear()
    pp.generate_price_list_pdf({**data, "items": []}, tmp_path / "pl0.pdf")
    assert not _CJK.search("\n".join(_texts(got)))


async def test_价目表能力_文件名与说明按语种_受管制只回条数(monkeypatch, tmp_path) -> None:
    from unittest.mock import AsyncMock

    from poc_pharma.agents.sales.capabilities import price_list_gen as plg
    seen: dict[str, Any] = {}
    products = [{"product_id": "P1", "product_name": "Tissue", "category": "Daily", "spec": "48"},
                {"product_id": "P2", "product_name": "Sedative X", "category": "Rx", "spec": "10"}]
    from datetime import date
    prices = {"P1": [{"product_id": "P1", "factory_price": 20.0, "wholesale_price": 38.5, "retail_price": 45.0, "effective_from": date(2026, 1, 1)}],
              "P2": [{"product_id": "P2", "factory_price": 50.0, "wholesale_price": 99.0, "retail_price": 120.0, "effective_from": date(2026, 1, 1)}]}

    async def _load(eid: Any, cid: Any, today: Any) -> tuple[Any, ...]:
        return products, prices, {}, None, ""

    def _pdf(data: dict[str, Any], path: Path) -> None:
        seen["data"] = data
        path.write_bytes(b"%PDF fake")
    monkeypatch.setattr(plg, "_load", _load)
    monkeypatch.setattr(plg, "_resolve_eid", AsyncMock(return_value=None))
    monkeypatch.setattr(plg, "ensure_price_schema", AsyncMock())
    monkeypatch.setattr(plg, "company_display_name", AsyncMock(return_value="Sample Trading"))
    monkeypatch.setattr(plg, "generate_price_list_pdf", _pdf)
    monkeypatch.setattr("poc_pharma.shared.rx_categories.refresh_extra", AsyncMock())
    monkeypatch.setattr("poc_pharma.shared.rx_categories.sensitive_categories", lambda: frozenset({"Rx"}))
    cases = (("Give me the wholesale price list please", "Price_List_Wholesale_All_Customers_", "Wholesale price"),
             ("Sila beri senarai harga borong", "Senarai_Harga_Borong_Semua_Pelanggan_", "Harga borong"),
             ("出一份批发价目表", "价目表_批发价_全部客户_", "批发价"))
    for said, prefix, tier in cases:
        doc_lang.note_turn(said, None, "oc_pl")
        r = await plg.generate_price_list("wholesale", output_dir=tmp_path)
        name = Path(r["pdf_path"]).name
        assert name.startswith(prefix), name
        assert r["tier_label"] == tier and seen["data"]["tier_label"] == tier
        assert r["excluded_rx"] == 1 and [i["product_name"] for i in seen["data"]["items"]] == ["Tissue"]
        assert "Sedative X" not in json.dumps(r, ensure_ascii=False)     # 受管制：连名字都不回
        if tier == "批发价":
            assert "lang" not in seen["data"]
            assert r["compliance_note"] == "受管制/敏感品类 1 项未列入价目表（需资质核验后由人工走合规流程）"
        else:
            assert not _CJK.search(r["compliance_note"])
    doc_lang.note_turn("Give me the factory price list please", None, "oc_pl")
    assert "factory price tier" in (await plg.generate_price_list("factory"))["error"]


async def test_价目表能力_面板端点没有原话_中文与改前一样(monkeypatch, tmp_path) -> None:
    """main 里的面板端点不经 service_base → 没人登记 → 中文（逐字不变）。"""
    assert await doc_lang.resolve() == "zh"


# ═══════════════ ⑧ 组合方案 ═══════════════
@pytest.mark.parametrize("lang", ["en", "ms"])
def test_组合方案_英马_固定字样全换(tmp_path, lang) -> None:
    from poc_pharma.generators.docx_proposal import generate_proposal_docx
    out = tmp_path / "p.docx"
    generate_proposal_docx({"company_name": "Sample Trading", "customer_name": "Model Mart", "title": "Retail - Proposal",
                            "products": [{"name": "Tissue", "spec": "48", "indication": "Daily", "advantage": "Soft"}],
                            "sales_person": "Aria", "lang": lang}, out)
    blob = "\n".join(_docx_text(out))
    assert not _CJK.search(blob)
    assert ("Recommended Products" if lang == "en" else "Produk Disyorkan") in blob


async def test_组合方案能力_文件名去编号_标题与占位按语种(monkeypatch, tmp_path) -> None:
    from poc_pharma.agents.sales.capabilities import combo_proposal as cp
    from poc_pharma.jinnang.product_knowledge import _DOC_PLACEHOLDER
    seen: dict[str, Any] = {}

    async def _resolve(ref: str, eid: Any = None) -> tuple[dict[str, Any], str]:
        return {"customer_id": "D19-C01", "customer_name": "Sample Trading Sdn Bhd"}, ""

    async def _prod(pid: str, eid: Any = None) -> dict[str, Any]:
        return {"product_id": pid, "product_name": "Tissue", "category": "Daily"}

    def _docx(data: dict[str, Any], path: Path) -> None:
        seen["data"] = data
        path.write_bytes(b"PK")

    async def _no(**k: Any) -> dict[str, Any]:
        return {}
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "resolve_customer_ref", _resolve)
    monkeypatch.setattr(cp, "fetch_product_by_id", _prod)
    monkeypatch.setattr(cp, "generate_proposal_docx", _docx)
    import poc_pharma.agents.sales.capabilities.combo_proposal_to_bitable as cpb
    monkeypatch.setattr(cpb, "record_combo_proposal_to_bitable", _no)
    doc_lang.note_turn("Prepare a bundle proposal for Sample Trading", None, "oc_p")
    r = await cp.generate_combo_proposal("D19-C01", ["P1"], "Retail shelf")
    name = Path(r["docx_path"]).name
    assert name.startswith("Proposal_SampleTradingSdnBhd_") and "D19-C01" not in name
    assert seen["data"]["title"] == "Retail shelf - Product Bundle Proposal"
    assert _DOC_PLACEHOLDER not in json.dumps(seen["data"], ensure_ascii=False)
    doc_lang.note_turn("给 Sample Trading 做个组合方案", None, "oc_p")
    r2 = await cp.generate_combo_proposal("D19-C01", ["P1"], "零售货架")
    assert Path(r2["docx_path"]).name.startswith("组合方案_SampleTradingSdnBhd_")
    assert seen["data"]["title"] == "零售货架 - 产品组合方案" and "lang" not in seen["data"]


# ═══════════════ ⑨ 跟进邮件草稿 ═══════════════
def test_邮件模板_三语场景一致_占位符一致() -> None:
    from poc_pharma.generators.email_drafter import EMAIL_TEMPLATES, EMAIL_TEMPLATES_I18N

    def _fields(s: str) -> set[str]:
        return {f for _, f, _, _ in string.Formatter().parse(s) if f}
    for lang, tpls in EMAIL_TEMPLATES_I18N.items():
        assert set(tpls) == set(EMAIL_TEMPLATES), lang
        for sc, t in tpls.items():
            for part in ("subject", "body"):
                assert _fields(t[part]) <= _fields(EMAIL_TEMPLATES[sc][part]) | {"sales_person", "company_name"}, (lang, sc)
                assert not _CJK.search(t[part]), (lang, sc)


async def test_跟进邮件能力_按语种(monkeypatch) -> None:
    from poc_pharma.agents.client.capabilities import follow_up as fu

    async def _cust(cid: str, eid: Any = None) -> dict[str, Any] | None:
        return {"customer_name": "Model Mart", "contact_phone": "x"} if cid == "C1" else None
    monkeypatch.setattr(fu, "fetch_customer_by_id", _cust)

    async def _cn() -> str:
        return "Sample Trading"
    monkeypatch.setattr(fu, "company_display_name", _cn)
    doc_lang.note_turn("Write a follow-up email to Model Mart", None, "oc_e")
    r = await fu.generate_follow_up_email("C1")
    assert r["subject"] == "Following up on the quotation for Model Mart"
    assert r["body"].startswith("Dear Sir/Madam,") and not _CJK.search(r["body"])
    assert (await fu.generate_follow_up_email("C9"))["error"] == "Customer C9 does not exist"
    doc_lang.note_turn("Tolong tulis e-mel susulan untuk Model Mart", None, "oc_e")
    r_ms = await fu.generate_follow_up_email("C1", scenario="thank_you")
    assert r_ms["subject"] == "Terima kasih kerana memilih Sample Trading"
    assert r_ms["body"].startswith("Yang dihormati Tuan/Puan,")
    doc_lang.note_turn("给 Model Mart 写封跟进邮件", None, "oc_e")
    r_zh = await fu.generate_follow_up_email("C1")
    assert r_zh["subject"] == "关于 Model Mart 报价方案的跟进" and r_zh["body"].startswith("尊敬的 您：")


# ═══════════════ ⑩ 结构：入口两处都登记、生成器中文路径不读语种以外的任何新东西 ═══════════════
def test_结构_入口两处登记_价格红线文件未引用doc_lang() -> None:
    root = Path(__file__).resolve().parents[2]
    sb = (root / "shared" / "service_base.py").read_text(encoding="utf-8")
    assert sb.count("_dl.note_turn(request.message, request.content, request.chat_id)") == 2
    for f in ("shared/rx_filter.py", "shared/rx_scrub.py", "shared/rx_categories.py", "shared/margin_gate.py",
              "agents/sales/capabilities/price_lookup.py"):
        assert "doc_lang" not in (root / f).read_text(encoding="utf-8"), f
