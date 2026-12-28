"""E8（英文客户实测）：对外文件的抬头公司名 / 单位按语种 / 合同流水号 / 营销演示稿等生成物三语。

E8-1 抬头公司名（老问题）：原来 `SELECT name FROM enterprises ORDER BY id` —— 企业表没有 id 列（主键叫enterprise_id）→
每次查都失败 → 所有客户的报价单 / 合同 / 晨报抬头都是「我的企业」。锁住：
- 查询只用真表里有的列（从 schema.sql 读企业表的列名核对）；
- 单企业部署取本机那一家；钉的企业号在本机库里找不到 → 本机第一行（客户机上只有自己的数据）；
- 中央多租户：两家各拿各的（会话号 dash:{企业}:…）、缓存按企业分开；认不出是哪家 → 兜底文字，一条 SQL 都不发（不取「第一行」）；
- COMPANY_NAME 单企业最优先；多租户只给中央自家企业；
- 兜底文字按语种（中文「我的企业」逐字不变）；库后来查不了 → 这家上一次的名字。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import company_identity as ci
from poc_pharma.shared import doc_lang
from poc_pharma.tests.unit._stable import stable

_ROOT = Path(__file__).resolve().parents[2]


def _enterprise_columns() -> set[str]:
    sql = (_ROOT / "db" / "schema.sql").read_text(encoding="utf-8")
    m = re.search(r"CREATE TABLE IF NOT EXISTS enterprises \((.*?)\n\);", sql, re.S)
    assert m, "schema.sql 里找不到企业表"
    cols = set()
    for line in m.group(1).splitlines():
        w = re.match(r"\s*([a-z_]+)\s+[A-Z]", line)
        if w:
            cols.add(w.group(1))
    cols |= set(re.findall(r"ALTER TABLE enterprises ADD COLUMN IF NOT EXISTS ([a-z_]+)", sql))
    return cols


_COLS = _enterprise_columns()
_SQL_WORDS = {"select", "from", "where", "order", "by", "limit", "and", "or", "is", "not", "null", "enterprises",
              "asc", "desc"}


class _EntDB:
    """企业表的真形状：只认真表里有的列；写错列名（如 id）→ 抛错（与 asyncpg UndefinedColumnError 同一效果）。"""

    def __init__(self, rows: list[dict[str, Any]], *, broken: bool = False) -> None:
        self.rows = rows
        self.broken = broken
        self.sqls: list[str] = []

    def _check(self, sql: str) -> None:
        words = {w.lower() for w in re.findall(r"[A-Za-z_]+", sql)}
        bad = words - _SQL_WORDS - _COLS
        if bad:
            raise RuntimeError(f'column "{sorted(bad)[0]}" does not exist')

    async def fetchval(self, sql: str, *args: Any) -> Any:
        self.sqls.append(sql)
        if self.broken:
            raise ConnectionError("db down")
        self._check(sql)
        rows = sorted(self.rows, key=lambda r: r["enterprise_id"])
        if "WHERE enterprise_id = $1" in sql:
            got = [r for r in rows if r["enterprise_id"] == args[0]]
            return got[0]["name"] if got else None
        if "ORDER BY enterprise_id LIMIT 1" in sql:
            return rows[0]["name"] if rows else None
        raise AssertionError(f"没想到的查询: {sql}")

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        self.sqls.append(sql)
        if self.broken:
            raise ConnectionError("db down")
        self._check(sql)
        if "SELECT enterprise_id FROM enterprises LIMIT 2" in sql:      # tenant._resolve（本机企业）
            return [{"enterprise_id": r["enterprise_id"]} for r in self.rows[:2]]
        raise AssertionError(f"没想到的查询: {sql}")


def _patch_db(monkeypatch: pytest.MonkeyPatch, db: _EntDB) -> None:
    from contextlib import asynccontextmanager

    import poc_pharma.db.db_client as dbc

    @asynccontextmanager
    async def _conn(*_a: Any, **_k: Any) -> Any:
        yield db

    monkeypatch.setattr(dbc, "get_connection", _conn)


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Any:
    ci._reset_for_test()
    doc_lang._TURN.set(("", ""))
    doc_lang._RECENT.clear()
    monkeypatch.delenv("COMPANY_NAME", raising=False)
    monkeypatch.delenv("CENTRAL_HOME_ENTERPRISE_ID", raising=False)
    from poc_pharma.shared import kb_tool
    tok = kb_tool.current_chat_id.set("")
    yield
    kb_tool.current_chat_id.reset(tok)
    ci._reset_for_test()
    doc_lang._RECENT.clear()


def _chat(cid: str) -> None:
    from poc_pharma.shared import kb_tool
    kb_tool.current_chat_id.set(cid)


ROWS = [{"enterprise_id": 7, "name": "Sample Trading Sdn Bhd"}, {"enterprise_id": 9, "name": "示例贸易有限公司"}]


# ═══════════════ 真表形状 ═══════════════
def test_企业表没有id列_查询只用真列() -> None:
    assert "enterprise_id" in _COLS and "name" in _COLS and "id" not in _COLS


async def test_旧写法在真表形状上必失败_新写法取得到(monkeypatch) -> None:
    db = _EntDB(ROWS[:1])
    with pytest.raises(RuntimeError, match='column "id"'):
        await db.fetchval("SELECT name FROM enterprises ORDER BY id LIMIT 1")   # 改前的那一句
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "7")
    _patch_db(monkeypatch, db)
    assert await ci.company_display_name() == "Sample Trading Sdn Bhd"


# ═══════════════ 单企业部署 ═══════════════
async def test_单企业_取本机企业那一行(monkeypatch) -> None:
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "9")
    db = _EntDB(ROWS)
    _patch_db(monkeypatch, db)
    assert await ci.company_display_name() == "示例贸易有限公司"
    assert db.sqls == ["SELECT name FROM enterprises WHERE enterprise_id = $1"]


async def test_单企业_钉的企业号本机找不到_取本机第一行(monkeypatch) -> None:
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "42")
    _patch_db(monkeypatch, _EntDB(ROWS))
    assert await ci.company_display_name() == "Sample Trading Sdn Bhd"


async def test_单企业_没钉企业号_本机只有一家(monkeypatch) -> None:
    _patch_db(monkeypatch, _EntDB(ROWS[1:]))
    assert await ci.company_display_name() == "示例贸易有限公司"


async def test_单企业_COMPANY_NAME最优先(monkeypatch) -> None:
    monkeypatch.setenv("COMPANY_NAME", "Env Co")
    db = _EntDB(ROWS)
    _patch_db(monkeypatch, db)
    assert await ci.company_display_name() == "Env Co"


async def test_兜底文字_中文与原来逐字一样_英马按语种(monkeypatch) -> None:
    _patch_db(monkeypatch, _EntDB([], broken=True))
    assert await ci.company_display_name() == "我的企业"
    assert await ci.company_display_name(lang="zh") == "我的企业"
    assert await ci.company_display_name(lang="en") == "My Company"
    assert await ci.company_display_name(lang="ms") == "Syarikat Saya"
    assert await ci.company_display_name(lang="fr") == "我的企业"          # 认不出 = 中文
    doc_lang.note_turn("Make a quote for Sample Trading please", None, "oc_e8")   # 不指定 → 跟这份文件的语种
    assert await ci.company_display_name() == "My Company"


async def test_库后来查不了_用这家上一次的名字(monkeypatch) -> None:
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "7")
    db = _EntDB(ROWS)
    _patch_db(monkeypatch, db)
    assert await ci.company_display_name() == "Sample Trading Sdn Bhd"
    ci._CACHE["e7"] = ("Sample Trading Sdn Bhd", 0.0)      # 过期
    db.broken = True
    assert await ci.company_display_name() == "Sample Trading Sdn Bhd"


async def test_空名字不缓存_落兜底(monkeypatch) -> None:
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "7")
    _patch_db(monkeypatch, _EntDB([{"enterprise_id": 7, "name": "  "}]))
    assert await ci.company_display_name() == "我的企业"
    assert ci._CACHE == {}


# ═══════════════ 中央多租户 ═══════════════
async def test_多租户_两家各拿各的_缓存按企业分开(monkeypatch) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    db = _EntDB(ROWS)
    _patch_db(monkeypatch, db)
    _chat("dash:7:20:abc")
    assert await ci.company_display_name() == "Sample Trading Sdn Bhd"
    _chat("dash:9:31:xyz")
    assert await ci.company_display_name() == "示例贸易有限公司"
    _chat("dash:7:20:abc")
    assert await ci.company_display_name() == "Sample Trading Sdn Bhd"     # 走缓存也不串
    assert set(ci._CACHE) == {"e7", "e9"}
    assert all("ORDER BY" not in s for s in db.sqls)                       # 多租户永不取「第一行」


async def test_多租户_显式给企业号优先(monkeypatch) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    _patch_db(monkeypatch, _EntDB(ROWS))
    _chat("dash:7:20:abc")
    assert await ci.company_display_name(9) == "示例贸易有限公司"


@pytest.mark.parametrize("chat", ["", "oc_feishu_group", "relay:hdeadbeefdeadbeefdeadbeef", "dash:abc"])
async def test_多租户_认不出企业_兜底且一条SQL都不发(monkeypatch, chat: str) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    db = _EntDB(ROWS)
    _patch_db(monkeypatch, db)
    _chat(chat)
    assert await ci.company_display_name() == "我的企业"
    assert await ci.company_display_name(lang="en") == "My Company"
    assert db.sqls == []


async def test_多租户_企业号在库里没有_不回落到别家(monkeypatch) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    db = _EntDB(ROWS)
    _patch_db(monkeypatch, db)
    _chat("dash:55:1:q")
    assert await ci.company_display_name() == "我的企业"
    assert db.sqls == ["SELECT name FROM enterprises WHERE enterprise_id = $1"]


async def test_多租户_COMPANY_NAME只给中央自家企业(monkeypatch) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.setenv("COMPANY_NAME", "Central Home Co")
    monkeypatch.setenv("CENTRAL_HOME_ENTERPRISE_ID", "7")
    _patch_db(monkeypatch, _EntDB(ROWS))
    _chat("dash:9:31:xyz")
    assert await ci.company_display_name() == "示例贸易有限公司"            # 托管企业不印中央的名字
    _chat("dash:7:20:abc")
    assert await ci.company_display_name() == "Central Home Co"
    _chat("")
    assert await ci.company_display_name() == "我的企业"                    # 认不出 → 也不印中央的名字


# ═══════════════ 调用点：抬头与单据数据是同一家 ═══════════════
async def test_报价单_多租户_抬头取当前企业(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    _patch_db(monkeypatch, _EntDB(ROWS))
    from poc_pharma.agents.sales.capabilities import quotation_gen as qg
    seen: dict[str, Any] = {}

    async def _cust(cid: str, eid: Any = None) -> dict[str, Any]:
        return {"customer_id": "C1", "customer_name": "Model Mart", "tier": "A"}

    async def _prod(pid: str, eid: Any = None) -> dict[str, Any]:
        return {"product_id": pid, "product_name": "Tissue", "spec": "x"}

    async def _price(pid: str, cid: Any = None, **k: Any) -> dict[str, Any]:
        return {"applicable_price": 10.0}

    def _pdf(data: dict[str, Any], path: Path) -> None:
        seen["data"] = data
        path.write_bytes(b"%PDF")

    async def _none(**k: Any) -> dict[str, Any]:
        return {}
    monkeypatch.setattr(qg, "fetch_customer_by_id", _cust)
    monkeypatch.setattr(qg, "fetch_product_by_id", _prod)
    monkeypatch.setattr(qg, "lookup_price", _price)
    monkeypatch.setattr(qg, "generate_quotation_pdf", _pdf)
    import poc_pharma.agents.sales.capabilities.quotation_to_bitable as qtb
    monkeypatch.setattr(qtb, "record_quotation_to_bitable", _none)
    for chat, want in (("dash:9:31:xyz", "示例贸易有限公司"), ("dash:7:20:abc", "Sample Trading Sdn Bhd")):
        _chat(chat)
        await qg.generate_quotation("C1", ["P1"], [1], output_dir=tmp_path)
        assert seen["data"]["company_name"] == want


def test_调用点都不自带取名逻辑() -> None:
    """九处调用点（报价 / 合同 / 组合方案 / 价目表 / 产品图 / 跟进邮件 / 周期报表 / 周期报表台账 / 晨报）都只调这一个函数，
    不在自己那里写查企业表的 SQL。"""
    files = ["agents/sales/capabilities/quotation_gen.py", "agents/sales/capabilities/contract_gen.py",
             "agents/sales/capabilities/combo_proposal.py", "agents/sales/capabilities/price_list_gen.py",
             "agents/sales/capabilities/product_image_gen.py", "agents/client/capabilities/follow_up.py",
             "agents/cockpit/capabilities/periodic_report.py",
             "agents/cockpit/capabilities/periodic_report_to_bitable.py",
             "agents/cockpit/capabilities/morning_briefing.py"]
    for f in files:
        src = (_ROOT / f).read_text(encoding="utf-8")
        assert "await company_display_name(" in src, f
        assert "FROM enterprises" not in src, f


# ═══════════════ E8-2 单位按语种 ═══════════════
_CJK = re.compile(r"[㐀-鿿]")


@pytest.mark.parametrize("unit,en,en_many,ms", [
    ("件", "piece", "pieces", "unit"), ("盒", "box", "boxes", "kotak"), ("箱", "carton", "cartons", "karton"),
    ("瓶", "bottle", "bottles", "botol"), ("包", "pack", "packs", "pek"), ("袋", "bag", "bags", "beg"),
    ("个", "piece", "pieces", "unit"), ("套", "set", "sets", "set"), ("台", "unit", "units", "unit"),
    ("支", "piece", "pieces", "batang"), ("片", "piece", "pieces", "keping"), ("罐", "can", "cans", "tin"),
    ("桶", "bucket", "buckets", "baldi"), ("卷", "roll", "rolls", "gulung"), ("张", "sheet", "sheets", "helai"),
    ("双", "pair", "pairs", "pasang"), ("对", "pair", "pairs", "pasang"), ("公斤", "kg", "kg", "kg"),
])
def test_单位_常见中文单位英马都有(unit: str, en: str, en_many: str, ms: str) -> None:
    assert doc_lang.unit_label(unit, "en") == en                  # 单价后面「/box」：单数
    assert doc_lang.unit_label(unit, "en", 1) == en
    assert doc_lang.unit_label(unit, "en", 200) == en_many
    assert doc_lang.unit_label(unit, "ms", 200) == ms             # 马来语数字后面不变复数
    assert doc_lang.unit_label(unit, "zh", 200) == unit           # 中文原样
    assert doc_lang.unit_label(f" {unit} ", "zh") == unit         # 与原来同一种清洗（去空格）


def test_单位_认不出原样_空不显示_英文单数也换复数() -> None:
    assert doc_lang.unit_label("斤", "en") == "斤"                 # 认不出 = 原样（不猜：马来西亚的 kati 不等于斤）
    assert doc_lang.unit_label("", "en") == "" and doc_lang.unit_label(None, "ms", 3) == ""
    assert doc_lang.unit_label("carton", "en", 200) == "cartons"
    assert doc_lang.unit_label("Box", "en", 2) == "Boxes"
    assert doc_lang.unit_label("carton", "en") == "carton" and doc_lang.unit_label("carton", "ms", 9) == "carton"
    assert doc_lang.unit_label("tray", "en", 9) == "tray"
    assert doc_lang.unit_label("件", "fr") == "件"                  # 认不出的语种 = 中文


def _capture(monkeypatch: pytest.MonkeyPatch, mod: Any) -> list[Any]:
    got: list[Any] = []
    real = mod.SimpleDocTemplate

    class _Cap(real):  # type: ignore[misc,valid-type]
        def build(self, flowables: list[Any], *a: Any, **k: Any) -> Any:
            got.extend(flowables)
            return super().build(flowables, *a, **k)

    monkeypatch.setattr(mod, "SimpleDocTemplate", _Cap)
    return got


def _pdf_texts(flowables: list[Any]) -> list[str]:
    from reportlab.platypus import Paragraph, Table
    out: list[str] = []
    for f in flowables:
        if isinstance(f, Paragraph):
            out.append(re.sub(r"<[^>]+>", "", f.text))
        elif isinstance(f, Table):
            for row in f._cellvalues:
                for c in row:
                    if isinstance(c, (Paragraph, Table)):
                        out.extend(_pdf_texts([c]))
                    elif isinstance(c, (list, tuple)):
                        out.extend(_pdf_texts(list(c)))
                    else:
                        out.append(str(c))
    return out


def _qd(unit: str, **kw: Any) -> dict[str, Any]:
    d: dict[str, Any] = {"company_name": "Sample Trading Sdn Bhd", "customer_name": "Model Mart", "customer_tier": "A",
                         "valid_until": "2026-12-24", "sales_person": "Aria",
                         "items": [{"product_name": "Facial Tissue", "spec": "48", "qty": 200, "unit_price": 38.5,
                                    "total": 7700.0, "unit": unit, "tier_note": ""}],
                         "total_amount": 7700.0}
    d.update(kw)
    return d


@pytest.mark.parametrize("lang,want", [("en", "38.50/piece"), ("ms", "38.50/unit")])
def test_报价单_英马_单价后缀不再是件(monkeypatch, tmp_path, lang: str, want: str) -> None:
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    from poc_pharma.generators import pdf_quotation as pq
    got = _capture(monkeypatch, pq)
    pq.generate_quotation_pdf(_qd("件", lang=lang), tmp_path / "q.pdf")
    texts = _pdf_texts(got)
    assert want in texts
    assert not any(_CJK.search(t) for t in texts), [t for t in texts if _CJK.search(t)]


def test_报价单_中文_单位原样(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    from poc_pharma.generators import pdf_quotation as pq
    got = _capture(monkeypatch, pq)
    pq.generate_quotation_pdf(_qd("件"), tmp_path / "q.pdf")
    assert "38.50/件" in _pdf_texts(got)


@pytest.mark.parametrize("lang,qty,want", [("en", 200, "200 cartons"), ("en", 1, "1 carton"), ("ms", 200, "200 karton")])
def test_合同_英马_数量后的单位按语种(tmp_path, lang: str, qty: int, want: str) -> None:
    from docx import Document

    from poc_pharma.generators.contract_drafter import generate_contract_docx
    out = tmp_path / "c.docx"
    generate_contract_docx({"contract_no": "CONTRACT-20261124-001", "party_a": "Model Mart", "party_b": "Sample Trading",
                            "products": [{"name": "Tissue", "spec": "48", "qty": qty, "unit": "箱", "total": 10.0}],
                            "total_amount": 10.0, "validity_months": 12, "sales_person": "Aria", "lang": lang}, out)
    cells = [c.text for t in Document(str(out)).tables for r in t.rows for c in r.cells]
    assert want in cells
    assert not any(_CJK.search(c) for c in cells)


def test_合同_中文_单位原样(tmp_path) -> None:
    from docx import Document

    from poc_pharma.generators.contract_drafter import generate_contract_docx
    out = tmp_path / "c.docx"
    generate_contract_docx({"contract_no": "C-1", "party_a": "甲", "party_b": "乙",
                            "products": [{"name": "纸巾", "spec": "48", "qty": 200, "unit": "箱", "total": 10.0}],
                            "total_amount": 10.0, "validity_months": 12, "sales_person": "张"}, out)
    cells = [c.text for t in Document(str(out)).tables for r in t.rows for c in r.cells]
    assert "200 箱" in cells


def test_单位只在doc_lang一处定义() -> None:
    """报价单 / 合同取单位都经 doc_lang.unit_label（别各写一份对照表）。"""
    for f in ("generators/pdf_quotation.py", "generators/contract_drafter.py"):
        src = (_ROOT / f).read_text(encoding="utf-8")
        assert "doc_lang.unit_label(" in src, f
        assert '"kotak"' not in src and '"carton"' not in src, f


# ═══════════════ E8-3 合同编号改流水号 ═══════════════
_NO_RE = re.compile(r"CONTRACT-\d{8}-\d{3}")


@pytest.fixture
def mem_store() -> Any:
    from poc_pharma.shared import biz_store
    st = biz_store.use_memory()
    yield st
    biz_store.use_postgres()


def _fix_day(monkeypatch: pytest.MonkeyPatch, day: str) -> None:
    from datetime import datetime

    import poc_pharma.shared.clock as clock
    monkeypatch.setattr(clock, "now_local", lambda: datetime.strptime(day + "153012", "%Y%m%d%H%M%S"))


async def test_合同编号_流水号_不带客户编号_同一天递增_换天重来(monkeypatch, mem_store) -> None:
    from poc_pharma.agents.sales.capabilities import contract_gen as cg
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "7")
    _fix_day(monkeypatch, "20261124")
    assert [await cg.next_contract_no() for _ in range(3)] == [
        "CONTRACT-20261124-001", "CONTRACT-20261124-002", "CONTRACT-20261124-003"]
    _fix_day(monkeypatch, "20261125")
    assert await cg.next_contract_no() == "CONTRACT-20261125-001"
    rows = [r for r in mem_store.rows.values() if r["kind"] == cg.SERIAL_KIND]
    assert len(rows) == 4 and {r["enterprise_id"] for r in rows} == {7}     # 发出去的每一号都登记了


async def test_合同编号_多租户两家各数各的(monkeypatch, mem_store) -> None:
    from poc_pharma.agents.sales.capabilities import contract_gen as cg
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    _fix_day(monkeypatch, "20261124")
    _chat("dash:7:20:a")
    assert await cg.next_contract_no() == "CONTRACT-20261124-001"
    _chat("dash:9:31:b")
    assert await cg.next_contract_no() == "CONTRACT-20261124-001"
    _chat("dash:7:20:a")
    assert await cg.next_contract_no() == "CONTRACT-20261124-002"


async def test_合同编号_内存实现_二十份同时出不撞号(monkeypatch, mem_store) -> None:
    import asyncio

    from poc_pharma.agents.sales.capabilities import contract_gen as cg
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "7")
    _fix_day(monkeypatch, "20261124")
    nos = await asyncio.gather(*[cg.next_contract_no() for _ in range(20)])
    assert len(set(nos)) == 20 and all(_NO_RE.fullmatch(n) for n in nos)


class _FakePg:
    """只模拟 next_serial 用到的几句：咨询锁在事务结束时才放（与 pg_advisory_xact_lock 同语义）；读最大号与插入之间让出一次（制造竞争）。"""

    def __init__(self) -> None:
        import asyncio
        self.rows: list[dict[str, Any]] = []
        self.locks: dict[str, asyncio.Lock] = {}
        self.sqls: list[str] = []

    def conn(self) -> Any:
        from contextlib import asynccontextmanager
        pg = self

        class _Tx:
            def __init__(self, c: Any) -> None:
                self.c = c

            async def __aenter__(self) -> None:
                return None

            async def __aexit__(self, *a: Any) -> None:
                while self.c.held:
                    self.c.held.pop().release()

        class _Conn:
            def __init__(self) -> None:
                self.held: list[Any] = []

            def transaction(self) -> _Tx:
                return _Tx(self)

            async def execute(self, sql: str, *args: Any) -> str:
                import asyncio
                import json
                pg.sqls.append(sql)
                if "pg_advisory_xact_lock" in sql:
                    lk = pg.locks.setdefault(args[0], asyncio.Lock())
                    await lk.acquire()
                    self.held.append(lk)
                    return "SELECT 1"
                if sql.startswith("INSERT INTO biz_docs"):
                    await asyncio.sleep(0)
                    pg.rows.append({"eid": args[0], "kind": args[1], "ref": args[2], "data": json.loads(args[3])})
                    return "INSERT 0 1"
                raise AssertionError(sql)

            async def fetchval(self, sql: str, *args: Any) -> Any:
                import asyncio
                pg.sqls.append(sql)
                await asyncio.sleep(0)
                ns = [r["data"]["n"] for r in pg.rows if r["eid"] == args[0] and r["kind"] == args[1] and r["ref"] == args[2]]
                return max(ns, default=0)

        @asynccontextmanager
        async def _cm() -> Any:
            yield _Conn()
        return _cm()


async def test_合同编号_库实现_咨询锁保证并发不撞号(monkeypatch) -> None:
    import asyncio

    from poc_pharma.shared import biz_store
    pg = _FakePg()
    monkeypatch.setattr(biz_store._PgStore, "_conn", staticmethod(pg.conn))
    monkeypatch.setattr(biz_store._PgStore, "_ready", True)
    st = biz_store._PgStore()
    got = await asyncio.gather(*[st.next_serial("contract_no", 7, "20261124") for _ in range(15)])
    assert sorted(got) == list(range(1, 16))
    other = await st.next_serial("contract_no", 9, "20261124")
    assert other == 1                                                     # 别家从 1 数
    lock_sql = [s for s in pg.sqls if "pg_advisory_xact_lock" in s]
    assert len(lock_sql) == 16                                            # 每次发号都先拿锁


async def test_合同编号_发号失败不拦合同_位数与流水号分得开(monkeypatch) -> None:
    from poc_pharma.agents.sales.capabilities import contract_gen as cg
    from poc_pharma.shared import biz_store

    class _Down:
        async def next_serial(self, *a: Any, **k: Any) -> int:
            raise ConnectionError("db down")
    monkeypatch.setattr(biz_store, "_store", _Down())
    _fix_day(monkeypatch, "20261124")
    no = await cg.next_contract_no()
    assert re.fullmatch(r"CONTRACT-20261124-153012\d{2}", no)


async def test_合同能力_编号是流水号_中英马同一种_不含客户编号(monkeypatch, tmp_path, mem_store) -> None:
    from poc_pharma.agents.sales.capabilities import contract_gen as cg
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "7")
    _fix_day(monkeypatch, "20261124")
    seen: dict[str, Any] = {}

    async def _resolve(ref: str, eid: Any = None) -> tuple[dict[str, Any], str]:
        return {"customer_id": "D19-C01", "customer_name": "Sample Trading Sdn Bhd"}, ""

    async def _prod(pid: str, eid: Any = None) -> dict[str, Any]:
        return {"product_id": pid, "product_name": "Tissue", "spec": "x", "unit": "箱"}

    async def _price(pid: str, cid: Any = None, **k: Any) -> dict[str, Any]:
        return {"applicable_price": 10.0}

    def _docx(data: dict[str, Any], path: Path) -> None:
        seen["data"] = data
        path.write_bytes(b"PK")

    async def _no(**k: Any) -> dict[str, Any]:
        return {}

    async def _name(*a: Any, **k: Any) -> str:
        return "Sample Co"
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "resolve_customer_ref", _resolve)
    monkeypatch.setattr(cg, "fetch_product_by_id", _prod)
    monkeypatch.setattr(cg, "lookup_price", _price)
    monkeypatch.setattr(cg, "generate_contract_docx", _docx)
    monkeypatch.setattr(cg, "company_display_name", _name)
    import poc_pharma.agents.sales.capabilities.contract_to_bitable as ctb
    monkeypatch.setattr(ctb, "record_contract_to_bitable", _no)
    nos = []
    for said in ("给 Sample Trading 起草合同", "Draft a contract for Sample Trading please",
                 "Sila sediakan kontrak untuk Sample Trading"):
        doc_lang.note_turn(said, None, "oc_c")
        r = await cg.generate_contract("D19-C01", ["P1"], [10], output_dir=tmp_path)
        assert r["contract_no"] == seen["data"]["contract_no"]
        assert "D19-C01" not in r["contract_no"]
        nos.append(r["contract_no"])
    assert nos == ["CONTRACT-20261124-001", "CONTRACT-20261124-002", "CONTRACT-20261124-003"]
    assert "D19-C01" not in Path(r["contract_path"]).name


# ═══════════════ E8-4 生成物三语：Aria 的营销演示稿（对外） ═══════════════
def test_核实资料两句占位_键与product_knowledge原文逐字一样() -> None:
    from poc_pharma.jinnang.product_knowledge import _DOC_PLACEHOLDER, _EXAMPLE_DISCLAIMER
    assert set(doc_lang.KB_FIXED) == {_DOC_PLACEHOLDER, _EXAMPLE_DISCLAIMER}
    assert doc_lang.kb_fixed(_DOC_PLACEHOLDER, "zh") == _DOC_PLACEHOLDER
    assert doc_lang.kb_fixed(f"{_EXAMPLE_DISCLAIMER} 卖点甲；卖点乙", "en") == (
        "[Sample data · to be confirmed by the company, not official material] 卖点甲; 卖点乙")
    assert not _CJK.search(doc_lang.kb_fixed(_DOC_PLACEHOLDER, "ms"))


def _ppt_texts(path: Path) -> list[list[str]]:
    from pptx import Presentation
    return [[sh.text_frame.text for sh in s.shapes if sh.has_text_frame] for s in Presentation(str(path)).slides]


@pytest.fixture
def mkt_world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    from poc_pharma.agents.sales.capabilities import marketing_ppt_gen as mg
    seen: dict[str, Any] = {"names": 0}
    prods = {"P1": {"product_id": "P1", "product_name": "Facial Tissue 3-ply", "category": "Daily", "spec": "48 boxes"},
             "P2": {"product_id": "P2", "product_name": "Ultra Absorbent Kitchen Towel Family Value Pack With Extra "
                    "Long Rolls And Supercalifragilisticexpialidocious Embossing", "category": "Daily", "spec": ""}}

    async def _resolve(ref: str, eid: Any = None) -> tuple[dict[str, Any], str]:
        return {"customer_id": "D19-C01", "customer_name": "Model Mart Sdn Bhd"}, ""

    async def _prod(pid: str, eid: Any = None) -> dict[str, Any] | None:
        return prods.get(pid)

    async def _name(*a: Any, **k: Any) -> str:
        seen["names"] += 1
        return "Sample Trading Sdn Bhd"

    async def _no(**k: Any) -> dict[str, Any]:
        return {}
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "resolve_customer_ref", _resolve)
    monkeypatch.setattr(mg, "fetch_product_by_id", _prod)
    monkeypatch.setattr(ci, "company_display_name", _name)
    import poc_pharma.agents.sales.capabilities.marketing_ppt_to_bitable as mtb
    monkeypatch.setattr(mtb, "record_marketing_ppt_to_bitable", _no)
    seen["mg"], seen["dir"] = mg, tmp_path
    return seen


@pytest.mark.parametrize("said,lang,prefix,labels,theme", [
    ("Please make a promo deck for Model Mart", "en", "Marketing_Deck_",
     ("About Us", "Category: Daily", "Highlights:", "Suitable for:", "We look forward to working with you"),
     "Product Promotion"),
    ("Sila sediakan pembentangan untuk Model Mart", "ms", "Pembentangan_Pemasaran_",
     ("Tentang Kami", "Kategori: Daily", "Kelebihan:", "Sesuai untuk:", "Kami menantikan kerjasama dengan anda"),
     "Promosi Produk"),
])
async def test_营销演示稿_英马_固定字样全换_不编企业数据_文件名去编号(mkt_world, said, lang, prefix, labels, theme) -> None:
    doc_lang.note_turn(said, None, "oc_m")
    r = await mkt_world["mg"].generate_marketing_ppt("D19-C01", ["P1", "P2"], output_dir=mkt_world["dir"])
    name = Path(r["pptx_path"]).name
    assert re.fullmatch(re.escape(prefix) + r"ModelMartSdnBhd_\d{8}_\d{6}\.pptx", name) and "D19-C01" not in name
    slides = _ppt_texts(Path(r["pptx_path"]))
    assert len(slides) == 2 + 2 + 1                                      # 封面 / 关于我们 / 两个产品 / 结尾
    blob = "\n".join(t for s in slides for t in s)
    assert not _CJK.search(blob), [t for s in slides for t in s if _CJK.search(t)]
    assert slides[0][0] == theme and "Model Mart Sdn Bhd" in slides[0][1]
    for lb in labels:
        assert lb in blob
    assert "Sample Trading Sdn Bhd" in slides[1][1]                       # 关于我们 = 企业名 + 待核实（不编年限 / 客户数）
    assert "10+" not in blob and "300+" not in blob and "4000-000-000" not in blob
    assert ("to be confirmed by the company" if lang == "en" else "akan disahkan oleh syarikat") in blob
    assert slides[-1][1] == "Sample Trading Sdn Bhd"                      # 结尾只写企业名（不印热线）
    assert mkt_world["names"] == 1


async def test_营销演示稿_英文_拉丁字体与东亚字体_长品名缩字号(mkt_world) -> None:
    from pptx import Presentation
    from pptx.oxml.ns import qn
    doc_lang.note_turn("Please make a promo deck for Model Mart", None, "oc_m")
    r = await mkt_world["mg"].generate_marketing_ppt("D19-C01", ["P1", "P2"], theme="Spring Promo",
                                                    output_dir=mkt_world["dir"])
    prs = Presentation(r["pptx_path"])
    slides = list(prs.slides)
    assert slides[0].shapes.title.text_frame.text == "Spring Promo"       # 给了主题就用给的
    short = slides[2].shapes.title.text_frame.paragraphs[0].runs[0]
    long_ = slides[3].shapes.title.text_frame.paragraphs[0].runs[0]
    assert short.font.name == "Arial" and short._r.rPr.find(qn("a:ea")).get("typeface") == "Microsoft YaHei"
    assert long_.font.size.pt < short.font.size.pt                       # 长品名自动缩字号（不冲出标题框）
    assert slides[3].shapes.title.text_frame.word_wrap is True


async def test_营销演示稿_中文_不编企业数据_文件名去编号_其余照旧(mkt_world) -> None:
    """E8 修（中文同改）：原来「关于我们」写死「10+ 年行业经验 / 300+ 产品线 / 200+ 客户」、结尾写死「联系电话: 4000-000-000」、
    文件名带内部客户编号——改成企业名 + 待核实、不印电话、去编号；其余页照旧。"""
    doc_lang.note_turn("给 Model Mart 做个推广PPT", None, "oc_m")
    r = await mkt_world["mg"].generate_marketing_ppt("D19-C01", ["P1"], output_dir=mkt_world["dir"])
    name = Path(r["pptx_path"]).name
    assert re.fullmatch(r"营销方案_ModelMartSdnBhd_\d{8}_\d{6}\.pptx", name) and "D19-C01" not in name
    slides = _ppt_texts(Path(r["pptx_path"]))
    assert slides[0] == ["产品推广", "为 Model Mart Sdn Bhd 定制"]
    assert slides[1] == ["关于我们", "Sample Trading Sdn Bhd\n公司简介：—（待企业核实）"]
    assert slides[2][0] == "Facial Tissue 3-ply" and slides[2][1].startswith("类别: Daily\n规格: 48 boxes\n卖点: ")
    assert slides[-1] == ["期待与您合作", "Sample Trading Sdn Bhd"]
    blob = "\n".join(t for s in slides for t in s)
    assert not re.search(r"\d+\+|4000-000-000|联系电话", blob)            # 没有任何编出来的数字 / 电话
    assert mkt_world["names"] == 1
    from pptx import Presentation
    for s in Presentation(r["pptx_path"]).slides:                         # 中文不设任何字体 / 字号（版式与原来一样）
        for sh in s.shapes:
            for p in sh.text_frame.paragraphs:
                for run in p.runs:
                    assert run.font.name is None and run.font.size is None


def test_产品图_出图提示行业中性_三种语言都不写医药_占位不进提示() -> None:
    """E8 修（中文同改）：改前中文提示写死 pharmaceutical / health/pharma aesthetic，规格查不到时把「—（待企业核实）」写进提
    示。"""
    import poc_pharma.agents.sales.capabilities.product_image_gen as pig
    base = {"product_name": "抽纸", "spec": "—（待企业核实）", "indication": "家庭", "advantage": "柔软", "price": 9.9,
            "company_name": "示例公司"}
    for extra in ({}, {"lang": "en"}, {"lang": "ms"}):
        prompt = pig._build_prompt({**base, **extra})
        assert "pharma" not in prompt.lower() and "health" not in prompt.lower()
        assert "待企业核实" not in prompt and "9.9" not in prompt
    assert "native Chinese text" in pig._build_prompt(base)


def test_营销演示稿_源码字面量里不再有编造的企业数据() -> None:
    """只看代码里的字符串（注释里记的改前写法不算）。"""
    import ast
    tree = ast.parse((_ROOT / "agents/sales/capabilities/marketing_ppt_gen.py").read_text(encoding="utf-8"))
    lits = "\n".join(n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str))
    for bad in ("10+ 年", "300+ 产品线", "200+ 客户", "4000-000-000"):
        assert bad not in lits, bad
    fstr = [ast.unparse(n) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr)]
    assert not any("营销方案_" in f and "customer_id" in f for f in fstr)    # 文件名不拼内部客户编号


def test_估字号_放得下就不缩_越长越小_超长单词硬折() -> None:
    from poc_pharma.generators import pptx_text as pt
    assert pt.pick_size("About Us", 9.0, 1.25, pt.TITLE_SIZES) == 44
    sizes = [pt.pick_size("Word " * n, 9.0, 1.25, pt.TITLE_SIZES) for n in (5, 12, 25, 60)]
    assert sizes == sorted(sizes, reverse=True) and sizes[-1] < 44
    assert pt.lines_needed("x" * 400, 24, 9.0) > 1                        # 一个词比一行长也会折
    assert pt.lines_needed("一二三", 24, 9.0) == 1


# ═══════════════ E8-4 生成物三语：产品图（对外） ═══════════════
def _capture_card(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int, bool]]:
    from poc_pharma.generators import image_designer as idg
    got: list[tuple[str, int, bool]] = []
    real = idg._Mixed.draw

    def _draw(self: Any, d: Any, xy: Any, text: str, fill: Any) -> None:
        got.append((text, self.size, self.bold))
        real(self, d, xy, text, fill)
    monkeypatch.setattr(idg._Mixed, "draw", _draw)
    return got


_LONG_CARD = {"company_name": "Sample Trading Sdn Bhd (Kuala Lumpur Branch Office Headquarters Division)",
              "product_name": "Ultra Absorbent Kitchen Towel Family Value Pack With Extra Long Rolls "
                              "Supercalifragilisticexpialidocious",
              "spec": "—（待企业核实）",
              "indication": "Households, offices, hotels, restaurants, clinics and any place that needs reliable "
                            "everyday hygiene supplies all year round",
              "advantage": "【示例数据·待企业核实，非正式资料】 " + "Extra soft sheets that stay strong when wet；" * 12,
              "price": 12.5}


@pytest.mark.parametrize("lang,labels,footer", [
    ("en", ("Spec:", "Suitable for:", "Highlights:", "Price: RM 12.50"), "AI-generated | Please verify important details"),
    ("ms", ("Spesifikasi:", "Sesuai untuk:", "Kelebihan:", "Harga: RM 12.50"), "Dijana oleh AI | Sila semak maklumat penting"),
])
def test_产品卡片_英马_标签按语种_不出汉字_长文字不冲出卡片(monkeypatch, tmp_path, lang, labels, footer) -> None:
    monkeypatch.setenv("PRICE_CURRENCY", "MYR")
    from poc_pharma.generators import image_designer as idg
    got = _capture_card(monkeypatch)
    out = idg.generate_product_card({**_LONG_CARD, "lang": lang}, tmp_path / "c.png")
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    texts = [t for t, _s, _b in got]
    blob = "\n".join(texts)
    assert not _CJK.search(blob), [t for t in texts if _CJK.search(t)]
    for lb in labels:
        assert lb in blob
    assert texts[-1] == footer
    for t, size, bold in got:                                           # 每一行都在卡片内宽度以内
        assert idg._Mixed(size, bold).width(t) <= 800 - 60 + 1, t
    assert any(t.endswith("…") for t in texts)                          # 太长的卖点截断（最多 4 行）


def test_产品卡片_英文_汉字走中文字体_没有价格不画价格行(monkeypatch, tmp_path) -> None:
    from poc_pharma.generators import image_designer as idg
    got = _capture_card(monkeypatch)
    idg.generate_product_card({"company_name": "示例贸易", "product_name": "纸巾 Tissue", "spec": "48", "indication": "Home",
                               "advantage": "Soft", "price": None, "lang": "en"}, tmp_path / "c.png")
    assert not any(t.startswith("Price:") for t, _s, _b in got)               # 价格红线：受管制品价格 None → 不画
    m = idg._Mixed(20)
    if m.cjk is not m.latin:                                             # 本机有中文字体时：汉字交给中文字体
        assert m._f("纸") is m.cjk and m._f("T") is m.latin


def test_产品卡片_中文_中文标签_正常页脚_汉字用中文字体(monkeypatch, tmp_path) -> None:
    """改前中文卡片是英文标签（Spec / Indication / Advantages）+ 页脚「AI Auto-Generated |Demo Card」+ 全用 DejaVu（汉字画成
    方块）+ 价格裸数字「Price: 12.0」。"""
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    from poc_pharma.generators import image_designer as idg
    got = _capture_card(monkeypatch)
    out = idg.generate_product_card({"company_name": "演示集团", "product_name": "维生素C片", "spec": "100片",
                                     "indication": "日常补充", "advantage": "好" * 200, "price": 12.0}, tmp_path / "c.png")
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    texts = [t for t, _s, _b in got]
    assert texts[:4] == ["演示集团", "维生素C片", "规格：100片", "适用说明：日常补充"]
    assert "核心卖点：" in texts and "价格：¥12.00" in texts
    assert texts[-1] == "由 AI 生成 | 重要信息请核对"
    blob = "\n".join(texts)
    for bad in ("Spec:", "Indication:", "Advantages:", "Price:", "Demo Card"):
        assert bad not in blob, bad
    for t, size, bold in got:                                           # 每一行都在卡片内宽度以内（长卖点截断）
        assert idg._Mixed(size, bold).width(t) <= 800 - 60 + 1, t
    m = idg._Mixed(20)
    if m.cjk is not m.latin:                                             # 有中文字体时汉字交给它（不再画成方块）
        assert m._f("维") is m.cjk


def test_产品卡片_没给语种也按中文_认不出的语种也是中文(monkeypatch, tmp_path) -> None:
    from poc_pharma.generators import image_designer as idg
    got = _capture_card(monkeypatch)
    idg.generate_product_card({"company_name": "X", "product_name": "Y", "spec": "", "indication": "", "advantage": "",
                               "price": None, "lang": "fr"}, tmp_path / "c.png")
    assert got[-1][0] == "由 AI 生成 | 重要信息请核对" and not any(t.startswith("价格") for t, _s, _b in got)


@pytest.fixture
def img_world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    from unittest.mock import AsyncMock

    import poc_pharma.agents.sales.capabilities.product_image_gen as pig
    import poc_pharma.agents.sales.capabilities.product_image_to_bitable as pib
    seen: dict[str, Any] = {}
    monkeypatch.setattr(pig, "generate_product_card", lambda data, path: seen.update(data=data))
    monkeypatch.setattr(pig, "knowledge_for_doc", lambda *a, **k: {"indication": "—（待企业核实）", "selling": "Soft"})
    monkeypatch.setattr(pib, "record_product_image_to_bitable", AsyncMock(return_value={}))
    monkeypatch.setattr(pig, "gpt_image_available", lambda: False)
    monkeypatch.setattr(pig, "company_display_name", AsyncMock(return_value="Sample Co"))
    monkeypatch.setattr(pig, "fetch_product_by_id",
                        AsyncMock(side_effect=lambda pid, *a, **k: {"product_name": "Facial Tissue", "spec": "48"}
                                  if pid == "P1" else None))
    monkeypatch.setattr(pig, "lookup_price", AsyncMock(return_value={"applicable_price": 12.0}))
    seen["pig"], seen["dir"] = pig, tmp_path
    return seen


@pytest.mark.parametrize("said,lang,prefix", [("Make a product image for Facial Tissue", "en", "Product_Image_"),
                                              ("Sila buat imej produk untuk Facial Tissue", "ms", "Imej_Produk_")])
async def test_产品图能力_英马_卡片与出图提示按语种_文件名去编号(img_world, said, lang, prefix) -> None:
    pig = img_world["pig"]
    doc_lang.note_turn(said, None, "oc_i")
    r = await pig.generate_product_image("P1", customer_id="C1", output_dir=img_world["dir"])
    name = Path(r["image_path"]).name
    assert re.fullmatch(re.escape(prefix) + r"FacialTissue_\d{8}_\d{6}\.png", name) and "P1" not in name
    data = img_world["data"]
    assert data["lang"] == lang and data["price"] == 12.0
    prompt = pig._build_prompt(data)
    assert ("native English text" if lang == "en" else "native Malay (Bahasa Melayu) text") in prompt
    assert "Chinese" not in prompt and "pharma" not in prompt and "12" not in prompt   # 价格红线：价格不进 prompt
    assert "待企业核实" not in prompt                                       # 占位不进 prompt
    bad = await pig.generate_product_image("PX", output_dir=img_world["dir"])
    assert not _CJK.search(bad["error"])


async def test_产品图能力_英文_后台出图说明不提型号(img_world, monkeypatch) -> None:
    pig = img_world["pig"]
    monkeypatch.setattr(pig, "gpt_image_available", lambda: True)

    async def _bg(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(pig, "_gen_deliver_async", _bg)
    doc_lang.note_turn("Make a product image for Facial Tissue", None, "oc_i")
    r = await pig.generate_product_image("P1", output_dir=img_world["dir"], feishu_chat_id="oc_group")
    assert r["status"] == "generating_async"
    assert "Facial Tissue" in r["note"] and not _CJK.search(r["note"]) and "gpt" not in r["note"].lower()


async def test_产品图能力_中文_文件名去编号_提示中性_说明照旧(img_world) -> None:
    pig = img_world["pig"]
    doc_lang.note_turn("给纸巾做个产品图", None, "oc_i")
    r = await pig.generate_product_image("P1", customer_id="C1", output_dir=img_world["dir"])
    assert re.fullmatch(r"产品图_FacialTissue_\d{8}_\d{6}\.png", Path(r["image_path"]).name)   # E8 修：去内部产品编号
    assert "lang" not in img_world["data"]
    prompt = pig._build_prompt(img_world["data"])
    assert prompt.startswith("premium product marketing poster, full-image with native Chinese text.")
    assert "readable Chinese headings" in prompt and "「Soft」" in prompt
    bad = await pig.generate_product_image("PX", output_dir=img_world["dir"])
    assert bad["error"] == "产品 PX 不存在"


@pytest.mark.parametrize("lang,ok_word,fail_word", [("en", "is ready", "could not be generated"),
                                                    ("ms", "sudah siap", "tidak dapat dijana"),
                                                    ("zh", "产品图已生成", "产品图生成失败了")])
async def test_产品图_后台推回会话的两句按语种(monkeypatch, tmp_path, lang, ok_word, fail_word) -> None:
    import poc_pharma.agents.sales.capabilities.enterprise_visual_gen as evg
    import poc_pharma.agents.sales.capabilities.product_image_gen as pig
    sent: list[str] = []

    async def _send(chat: str, text: str) -> None:
        sent.append(text)

    class _Fs:
        async def send_file(self, *a: Any, **k: Any) -> None:
            return None

    async def _noop(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(evg, "_send_text_safe", _send)
    monkeypatch.setattr(evg, "_sales_feishu", lambda: _Fs())
    monkeypatch.setattr(pig, "_gpt_image", lambda *a, **k: {"ok": False})
    monkeypatch.setattr(pig, "_record_bitable", _noop)
    data = {"product_name": "Tissue"} | ({"lang": lang} if lang != "zh" else {})
    monkeypatch.setattr(pig, "generate_product_card", lambda d, p: None)
    await pig._gen_deliver_async("p", data, tmp_path / "x.png", feishu_chat_id="oc_g", product={"product_name": "Tissue"},
                                 product_id="P1", kb={})
    assert ok_word in sent[-1] and (lang == "zh" or not _CJK.search(sent[-1].split("Feishu:")[0]))

    def _boom(d: Any, p: Any) -> None:
        raise OSError("disk")
    monkeypatch.setattr(pig, "generate_product_card", _boom)
    await pig._gen_deliver_async("p", data, tmp_path / "x.png", feishu_chat_id="oc_g", product={"product_name": "Tissue"},
                                 product_id="P1", kb={})
    assert fail_word in sent[-1]
    if lang == "zh":
        assert sent[-1] == "⚠️ Tissue 产品图生成失败了，请稍后再试~ —— Aria"


# ═══════════════ E8-4 生成物三语：深度研究报告 Word ═══════════════
def _docx_texts(data: bytes) -> list[str]:
    import io

    from docx import Document
    return [p.text for p in Document(io.BytesIO(data)).paragraphs]


@pytest.mark.parametrize("lang,title,findings,sources,web", [
    ("en", "Research Report", "Findings", "Sources", "Web source https://x.example/a"),
    ("ms", "Laporan Penyelidikan", "Dapatan", "Sumber Rujukan", "Sumber web https://x.example/a"),
])
def test_研究报告_英马_固定字样全换_来源尾巴不重复(lang, title, findings, sources, web) -> None:
    from poc_pharma.generators.research_report import build_research_docx
    data = build_research_docx("Tissue market in Malaysia", "## Summary\n- Demand grows[1]\n\n📚 来源\n[1] a",
                               ["market.md", "网络来源 https://x.example/a"], lang)
    texts = _docx_texts(data)
    assert texts[0] == title and findings in texts and sources in texts and web in texts
    assert not any(_CJK.search(t) for t in texts), [t for t in texts if _CJK.search(t)]
    assert not any("📚" in t for t in texts)
    import io

    from docx import Document
    from docx.oxml.ns import qn
    rf = Document(io.BytesIO(data)).styles["Normal"].element.rPr.rFonts
    assert rf.get(qn("w:ascii")) == "Arial" and rf.get(qn("w:eastAsia")) == "Microsoft YaHei"


def test_研究报告_中文_与改前一样() -> None:
    from poc_pharma.generators.research_report import build_research_docx
    a = build_research_docx("配送和资质", "## 结论\n- 配送隔日达[1]\n\n📚 来源\n[1] a", ["配送.md", "网络来源 u"])
    b = build_research_docx("配送和资质", "## 结论\n- 配送隔日达[1]\n\n📚 来源\n[1] a", ["配送.md", "网络来源 u"], "fr")
    ta = _docx_texts(a)
    assert ta == _docx_texts(b)
    assert ta[0] == "研究报告" and ta[1] == "配送和资质" and ta[2].endswith(" · AI 深度研究")
    assert "研究结论" in ta and "引用来源" in ta and "网络来源 u" in ta


@pytest.mark.parametrize("q,a,want", [("配送和资质", "Delivery is fast", "zh"), ("Tissue market in Malaysia", "", "en"),
                                      ("ok", "The market for tissue keeps growing", "en"),
                                      ("Pasaran tisu di Malaysia untuk saya", "", "ms"), ("ok", "好", "zh"), ("", "", "zh")])
def test_研究报告_导出语种_先看问题再看答案(q, a, want) -> None:
    from poc_pharma.generators.research_report import report_lang
    assert report_lang(q, a) == want


async def test_研究报告导出接口_英文研究出英文Word(monkeypatch) -> None:
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import lockdown

    async def _unlocked(*a: Any, **k: Any) -> bool:
        return False
    monkeypatch.setattr(lockdown, "is_locked", _unlocked)
    boss = {"user_id": 7, "account": "boss@x.com", "name": "Boss", "role": "boss", "enterprise_id": 1}
    r = await d.kb_research_export(d.KbResearchExportBody(query="Tissue market in Malaysia", answer="Demand grows",
                                                          sources=["a.md"]), user=boss)
    assert _docx_texts(r.body)[0] == "Research Report"
    r = await d.kb_research_export(d.KbResearchExportBody(query="纸巾市场", answer="需求增长"), user=boss)
    assert _docx_texts(r.body)[0] == "研究报告"


# ═══════════════ E8-4 生成物三语：周期经营报告（内部） ═══════════════
@pytest.fixture
def report_world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    from contextlib import asynccontextmanager

    from poc_pharma.agents.cockpit.capabilities import periodic_report as pr

    class _C:
        async def fetchval(self, sql: str, *a: Any) -> int:
            return 4 if "is_vip" in sql else (20 if "customers" in sql else (12 if "products" in sql else 3))

        async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
            return [{"category": "Daily", "cnt": 8}, {"category": "Snacks", "cnt": 4}]

    @asynccontextmanager
    async def _conn() -> Any:
        yield _C()

    async def _name(*a: Any, **k: Any) -> str:
        return "Sample Trading Sdn Bhd"

    async def _no(**k: Any) -> dict[str, Any]:
        return {}
    monkeypatch.setattr(pr, "get_connection", _conn)
    monkeypatch.setattr(pr, "company_display_name", _name)
    import poc_pharma.agents.cockpit.capabilities.periodic_report_to_bitable as prb
    monkeypatch.setattr(prb, "record_periodic_report_to_bitable", _no)
    return {"pr": pr, "dir": tmp_path}


@pytest.mark.parametrize("said,title,labels", [
    ("Generate the weekly business report please", "Weekly Business Report",
     ("Key KPIs", "Total customers: 20", "VIP customers: 4 (20.0%)", "Product categories", "Daily: 8",
      "Recommendations", "Main categories: Daily (8), Snacks (4)")),
    ("Sila sediakan laporan mingguan untuk saya", "Laporan Perniagaan Mingguan",
     ("KPI Utama", "Jumlah pelanggan: 20", "Pelanggan VIP: 4 (20.0%)", "Taburan kategori produk", "Cadangan",
      "Kategori utama: Daily (8), Snacks (4)")),
])
async def test_周期报告_英马_固定字样全换(report_world, said, title, labels) -> None:
    doc_lang.note_turn(said, None, "oc_r")
    r = await report_world["pr"].generate_periodic_report(period="weekly", output_dir=report_world["dir"])
    slides = _ppt_texts(Path(r["pptx_path"]))
    assert len(slides) == 4 and slides[0][0] == title and "Sample Trading Sdn Bhd" in slides[0][1]
    blob = "\n".join(t for s in slides for t in s)
    assert not _CJK.search(blob), [t for s in slides for t in s if _CJK.search(t)]
    for lb in labels:
        assert lb in blob
    assert re.fullmatch(r"report_weekly_\d{8}_\d{6}\.pptx", Path(r["pptx_path"]).name)


async def test_周期报告_中文与定时任务_与改前一样(report_world) -> None:
    from pptx import Presentation
    for said in ("出一份周报", None):                                       # 中文提问 / 定时任务（没有原话）
        doc_lang._TURN.set(("", ""))
        if said:
            doc_lang.note_turn(said, None, "oc_r")
        r = await report_world["pr"].generate_periodic_report(period="weekly", output_dir=report_world["dir"])
        slides = _ppt_texts(Path(r["pptx_path"]))
        assert slides[0] == ["WEEKLY 经营报告", slides[0][1]] and slides[0][1].startswith("Sample Trading Sdn Bhd\n")
        assert slides[1] == ["核心 KPI", "总客户数: 20\nVIP 客户: 4 (20.0%)\n产品总数: 12\nVIP 协议价数: 3"]
        assert slides[2] == ["产品类别分布", "Daily: 8 个\nSnacks: 4 个"]
        for s in Presentation(r["pptx_path"]).slides:
            for sh in s.shapes:
                for p in sh.text_frame.paragraphs:
                    for run in p.runs:
                        assert run.font.name is None and run.font.size is None


async def test_价目表_面板端点_多租户没有会话号_抬头按传进来的企业号(monkeypatch, tmp_path) -> None:
    """面板 /api/dashboard/prices/pricelist 显式传企业号、没有会话号：抬头必须是这家（原来按上下文猜 = 认不出 = 兜底）。"""
    from unittest.mock import AsyncMock

    from poc_pharma.agents.sales.capabilities import price_list_gen as plg
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    _patch_db(monkeypatch, _EntDB(ROWS))
    seen: dict[str, Any] = {}

    async def _load(eid: Any, cid: Any, today: Any) -> tuple[Any, ...]:
        seen["eid"] = eid
        return [], {}, {}, None, ""

    def _pdf(data: dict[str, Any], path: Path) -> None:
        seen["data"] = data
        path.write_bytes(b"%PDF")
    monkeypatch.setattr(plg, "_load", _load)
    monkeypatch.setattr(plg, "ensure_price_schema", AsyncMock())
    monkeypatch.setattr(plg, "generate_price_list_pdf", _pdf)
    monkeypatch.setattr("poc_pharma.shared.rx_categories.refresh_extra", AsyncMock())
    monkeypatch.setattr("poc_pharma.shared.rx_categories.sensitive_categories", lambda: frozenset())
    await plg.generate_price_list("wholesale", eid=9, output_dir=tmp_path)
    assert seen["eid"] == 9 and seen["data"]["company_name"] == "示例贸易有限公司"
    await plg.generate_price_list("wholesale", eid=7, output_dir=tmp_path)
    assert seen["data"]["company_name"] == "Sample Trading Sdn Bhd"


@pytest.mark.parametrize("said", ["给纸巾做个产品图", "Make a product image for Facial Tissue",
                                  "Sila buat imej produk untuk Facial Tissue"])
async def test_产品图_给同事的工具结果不出型号名(img_world, monkeypatch, said) -> None:
    """改前中文后台出图说明「正在用 gpt-image-2 生成…」、同步结果 engine="gpt-image-2"——工具结果进同事上下文会被照抄给用户（
    客户可见面不许出模型名 / 厂商名）。"""
    pig = img_world["pig"]
    monkeypatch.setattr(pig, "gpt_image_available", lambda: True)

    async def _bg(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(pig, "_gen_deliver_async", _bg)
    monkeypatch.setattr(pig, "_gpt_image", lambda *a, **k: {"ok": True, "in_tokens": 1, "out_tokens": 1})
    monkeypatch.setattr(pig, "_bill_image", lambda res: None)
    doc_lang.note_turn(said, None, "oc_i")
    r_async = await pig.generate_product_image("P1", output_dir=img_world["dir"], feishu_chat_id="oc_group")
    r_sync = await pig.generate_product_image("P1", output_dir=img_world["dir"])
    assert r_sync["engine"] == "ai"
    for r in (r_async, r_sync):
        blob = stable(r).lower()
        for bad in ("gpt", "openai", "image-2", "dall"):
            assert bad not in blob, (bad, r)
    if doc_lang.detect(said) == "zh":
        assert r_async["note"] == "正在生成「Facial Tissue」的产品图（约 30~60 秒），完成后自动发到本会话，请稍候、不用重复发。"
