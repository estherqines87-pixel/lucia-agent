"""第12+13轮审计·黄/绿整改批（批次P/Y/Z）行为锁。

覆盖：
- P：PDF 收件 50MB + 原生块 31MB/100页 路由（超限→本地抽字/本地 OCR，绝不一刀拒）+ OCR 诚实截断
- Y：dashboard_ask 非200 透传人话 / 线索兜底真落库 / 项目台账读失败必炸 / 自测出题上限+沉淀件排除
- Z：取代链方向闸+删除回役 / 红线识别诚实(没跑成≠没识别到) / 分级TTL+机密回溯 / 投射端篡改 fail-closed
     / 建库向导超限诚实+任务读不回诚实 / 进化 absorbed=0 诚实
"""
from __future__ import annotations

import contextlib
import json

import pytest

# ============ P：PDF 50MB + 原生块路由（dashboard_ingest._ingest_pdf） ============

def test_收件与原生块上限常量() -> None:
    from poc_pharma.feishu import ingest
    assert ingest.MAX_PDF_BYTES == 50_000_000          # 收件上限 50MB（env 可调）
    assert ingest.NATIVE_PDF_MAX_BYTES == 31_000_000   # Claude document 块 API 硬上限
    assert ingest.NATIVE_PDF_MAX_PAGES == 100


async def test_大文字型PDF走本地抽字不走原生块(monkeypatch) -> None:
    """>31MB 但有文字层（哪怕只有 3 页）→ 必须本地抽字，绝不塞进原生块（API 会拒）。"""
    from poc_pharma.shared import dashboard_ingest as di
    monkeypatch.setattr(di, "_pdf_page_count", lambda raw: 3)
    monkeypatch.setattr(di, "_try_pdf_text", lambda raw: ("正文" * 200, 3))
    raw = b"%PDF" + b"0" * 32_000_000
    item = await di._ingest_pdf("大件.pdf", raw)
    assert not item["blocks"]                          # 没有原生 document 块
    assert "正文" in item["derived"]


async def test_大扫描件走本地OCR(monkeypatch) -> None:
    from poc_pharma.shared import dashboard_ingest as di
    from poc_pharma.shared import ocr as ocr_mod
    monkeypatch.setattr(di, "_pdf_page_count", lambda raw: 200)
    monkeypatch.setattr(di, "_try_pdf_text", lambda raw: ("", 0))
    monkeypatch.setattr(ocr_mod, "tesseract_available", lambda: True)

    def _fake_ocr(raw, max_pages=None, notes=None):
        if notes is not None:
            notes.append("扫描件共 200 页，本地 OCR 只识别了前 50 页——后面的没读")
        return "OCR识别出的文字"
    monkeypatch.setattr(ocr_mod, "ocr_pdf", _fake_ocr)
    raw = b"%PDF" + b"0" * 32_000_000
    item = await di._ingest_pdf("扫描件.pdf", raw)
    assert not item["blocks"]
    assert "OCR识别出的文字" in item["derived"]
    assert "只识别了前" in item["note"]                # 截断提示透传，不静默


async def test_大扫描件无OCR环境诚实拒(monkeypatch) -> None:
    from poc_pharma.shared import dashboard_ingest as di
    from poc_pharma.shared import ocr as ocr_mod
    monkeypatch.setattr(di, "_pdf_page_count", lambda raw: 200)
    monkeypatch.setattr(di, "_try_pdf_text", lambda raw: ("", 0))
    monkeypatch.setattr(ocr_mod, "tesseract_available", lambda: False)
    item = await di._ingest_pdf("扫描件.pdf", b"%PDF" + b"0" * 32_000_000)
    assert not item["blocks"] and "OCR" in item["note"]


async def test_小扫描件仍走原生块(monkeypatch) -> None:
    """≤31MB 且 ≤100 页的扫描件保持原行为：原生 document 块（Claude 视觉直读）。"""
    from poc_pharma.shared import dashboard_ingest as di
    monkeypatch.setattr(di, "_pdf_page_count", lambda raw: 10)
    monkeypatch.setattr(di, "_try_pdf_text", lambda raw: ("", 10))
    item = await di._ingest_pdf("小扫描.pdf", b"%PDF-1.4 tiny")
    assert item["blocks"] and item["blocks"][0]["type"] == "document"


async def test_超百页扫描件不进原生块(monkeypatch) -> None:
    from poc_pharma.shared import dashboard_ingest as di
    from poc_pharma.shared import ocr as ocr_mod
    monkeypatch.setattr(di, "_pdf_page_count", lambda raw: 150)
    monkeypatch.setattr(di, "_try_pdf_text", lambda raw: ("", 0))
    monkeypatch.setattr(ocr_mod, "tesseract_available", lambda: True)
    monkeypatch.setattr(ocr_mod, "ocr_pdf", lambda raw, max_pages=None, notes=None: "T")
    item = await di._ingest_pdf("百五十页.pdf", b"%PDF small-but-many-pages")
    assert not item["blocks"] and "T" in item["derived"]


async def test_飞书路大扫描件同样走OCR(monkeypatch) -> None:
    from poc_pharma.feishu import ingest as fi
    from poc_pharma.shared import dashboard_ingest as di
    from poc_pharma.shared import ocr as ocr_mod
    monkeypatch.setattr(di, "_pdf_page_count", lambda raw: 300)
    monkeypatch.setattr(fi, "_try_pdf_text", lambda raw: ("", 0))
    monkeypatch.setattr(ocr_mod, "tesseract_available", lambda: True)
    monkeypatch.setattr(ocr_mod, "ocr_pdf", lambda raw, max_pages=None, notes=None: "飞书OCR文字")

    class _FC:
        async def download_resource(self, *a, **k):
            return b"%PDF" + b"0" * 32_000_000
    r = await fi._handle_file(_FC(), {"file_name": "扫描.pdf", "file_key": "k"}, {"message_id": "m"})
    assert r["content_blocks"] is None
    assert "飞书OCR文字" in r["derived_text"]
    assert r["kb_text"] == "飞书OCR文字"               # OCR 出的文字也入库可反复问


def test_OCR截断与跳页诚实提示(monkeypatch) -> None:
    """3 页 PDF 只许 OCR 1 页 → notes 必须说「只识别了前 1 页」，绝不静默截断。"""
    import pytesseract

    from poc_pharma.shared import ocr as ocr_mod
    from poc_pharma.tests.unit.pdf_fixtures import blank_pdf
    raw = blank_pdf(3, size=(200, 200))
    monkeypatch.setattr(ocr_mod, "tesseract_available", lambda: True)
    monkeypatch.setattr(pytesseract, "image_to_string", lambda img, lang=None: "页文字")
    notes: list[str] = []
    out = ocr_mod.ocr_pdf(raw, 1, notes)
    assert out == "页文字"
    assert any("只识别了前 1 页" in n for n in notes)


def test_extract_with_ocr_不支持类型诚实说() -> None:
    from poc_pharma.shared.ocr import extract_with_ocr
    text, notes = extract_with_ocr("说明.docx", b"xx")
    assert text == "" and notes and "识别" in "".join(notes)


def test_kb上传文档上限提到50MB() -> None:
    import inspect

    import poc_pharma.dashboard_api as api
    src = inspect.getsource(api.kb_upload)
    assert "KB_UPLOAD_DOC_MAX_MB" in src and '"50"' in src
    assert "20 * 1024 * 1024" not in src               # 旧 20MB 写死上限必须消失


# ============ Y：非200透传 / 线索真落库 / 台账读失败必炸 / 自测上限 ============

async def test_dashboard_ask_402透传人话detail(monkeypatch) -> None:
    import httpx

    import poc_pharma.dashboard_api as api

    class _Resp:
        status_code = 402
        def json(self):
            return {"detail": "积分不足，请充值后再用"}

    class _C:
        def __init__(self, *a, **k): ...
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def post(self, *a, **k):
            return _Resp()
    monkeypatch.setattr(httpx, "AsyncClient", _C)
    r = await api.dashboard_ask(api.DashboardAskBody(**{"message": "你好"}), user={"enterprise_id": 1, "user_id": 2})
    assert "积分不足" in r["reply"]                     # 原来这里是"（没有返回内容）"


def test_线索兜底改用耐久落库() -> None:
    import inspect

    from poc_pharma.agents.concierge import lead_bridge as lb
    src = inspect.getsource(lb.record_external_lead)
    assert "log_decision_durable" in src               # saved=True 必须等 INSERT 真落地


async def test_log_decision_durable_语义(monkeypatch) -> None:
    from poc_pharma.shared import observability as ob

    async def _ok(*a, **k):
        return True
    monkeypatch.setattr(ob, "_persist_decision", _ok)
    monkeypatch.setenv("AUDIT_DB", "1")                    # conftest 默认 0（测试密闭）
    assert await ob.log_decision_durable("evt", k="v") is True
    monkeypatch.setenv("AUDIT_DB", "0")
    assert await ob.log_decision_durable("evt") is False   # 没配耐久库=如实 False


async def test_项目台账读失败必炸不装空(monkeypatch) -> None:
    from poc_pharma.feishu import project_board as pb
    from poc_pharma.shared import http_client

    class _Resp:
        def json(self):
            return {"code": 99991663, "msg": "token invalid"}

    class _HC:
        async def get(self, *a, **k):
            return _Resp()
    monkeypatch.setattr(http_client, "get_client", lambda: _HC())
    monkeypatch.setattr(pb, "_app_token", lambda: "apptok")

    class _FC:
        async def get_tenant_access_token(self):
            return "t"
    with pytest.raises(RuntimeError):
        await pb._list_records(_FC(), "tid")           # 原来静默当空 → upsert 长重复行


async def test_自测出题_上限与沉淀件排除(monkeypatch) -> None:
    from poc_pharma.shared import kb_self_test as st
    monkeypatch.setattr(st, "_MAX_SOURCES", 5)
    rows = ([{"source_name": f"资料{i}", "body": "内容"} for i in range(8)]
            + [{"source_name": "经验沉淀-售后套路", "body": "x"},
               {"source_name": "研究沉淀-竞品分析", "body": "y"}])

    class _Conn:
        async def fetch(self, sql, *a):
            return rows
    @contextlib.asynccontextmanager
    async def _get(dsn=None):
        yield _Conn()
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", _get)
    asked: list[str] = []

    class _Client:
        def __init__(self):
            self.messages = self
        async def create(self, **kw):
            name = kw["messages"][0]["content"].split("】")[0]
            asked.append(name)

            class _B:
                type = "text"
                text = json.dumps(["问题一"])
            return type("R", (), {"content": [_B()], "usage": None})()
    qs = await st.generate_questions("scope", n=100, anthropic_client=_Client())
    assert len(asked) == 5                              # 超上限只对前 5 篇出题（钱不失控）
    assert all("沉淀" not in q["source"] for q in qs)   # 系统自产件不出题


# ============ Z：取代链 / 红线 / 分级 / 门控 / 向导 ============

async def test_取代方向闸_自噬与成环挡死(monkeypatch) -> None:
    from poc_pharma.shared import kb_supersession as sup
    r = await sup.mark_superseded("c1", "同一份.docx", "同一份.docx")
    assert r.get("error") == "invalid"

    class _Conn:
        async def fetchval(self, sql, *a):
            return "A文档"                              # by_name 已被 old_name 取代 → 环

        async def execute(self, *a): ...
        def transaction(self):
            @contextlib.asynccontextmanager
            async def _tx():
                yield self
            return _tx()
    @contextlib.asynccontextmanager
    async def _get(dsn=None):
        yield _Conn()
    monkeypatch.setattr(sup, "get_connection", _get)
    r2 = await sup.mark_superseded("c1", "A文档", "B文档")
    assert r2.get("error") == "cycle"


async def test_删除新版_旧版自动回役(monkeypatch) -> None:
    from poc_pharma.shared import kb_supersession as sup
    from poc_pharma.shared import knowledge_base as kb

    class _Conn:
        async def execute(self, sql, *a):
            return "DELETE 1"
        async def fetch(self, sql, *a):
            if "superseded_by" in sql:
                return [{"source_name": "旧版价格政策"}]
            return []
        def transaction(self):
            @contextlib.asynccontextmanager
            async def _tx():
                yield self
            return _tx()
    @contextlib.asynccontextmanager
    async def _get(dsn=None):
        yield _Conn()
    monkeypatch.setattr(kb, "get_connection", _get)

    async def _noop():
        return None
    monkeypatch.setattr(kb, "ensure_kb_schema", _noop)
    restored: list[str] = []

    async def _restore(cid, name):
        restored.append(name)
        return {"ok": True}
    monkeypatch.setattr(sup, "restore_source", _restore)
    out = await kb.delete_source("c1", "价格政策v2")
    assert restored == ["旧版价格政策"]
    assert "旧版价格政策" in "".join(out.get("restored", []))
    assert "恢复" in out.get("note", "")


def test_取代与捞回有中文流水标签() -> None:
    from poc_pharma.shared.kb_changes import _ACTION_LABEL
    assert "supersede" in _ACTION_LABEL and "restore" in _ACTION_LABEL


async def test_红线识别_没跑成不冒充没识别到(monkeypatch) -> None:
    from poc_pharma.shared import redline_intake as ri

    class _Boom:
        def __init__(self):
            self.messages = self
        async def create(self, **kw):
            raise RuntimeError("llm down")
    r = await ri.propose("含处方药条款的材料" * 10, client=_Boom())
    assert r["angles"] == 0 and "没跑成" in r.get("note", "")


async def test_红线识别_超长材料如实说只看前段(monkeypatch) -> None:
    from poc_pharma.shared import redline_intake as ri

    class _C:
        def __init__(self):
            self.messages = self
        async def create(self, **kw):
            class _B:
                type = "text"
                text = json.dumps({"items": [{"term": "管制品", "quote": "q", "sure": True}]})
            return type("R", (), {"content": [_B()], "usage": None})()
    r = await ri.propose("字" * (ri._MAX_MATERIAL + 500), client=_C())
    assert r["sure"] and "只看前" in r.get("note", "")


async def test_红线分级_打机密回溯既有资料(monkeypatch) -> None:
    from poc_pharma.db import db_client
    from poc_pharma.shared import knowledge_base as kb
    from poc_pharma.shared import redline_levels as rl

    class _Conn:
        async def execute(self, *a): ...
        async def fetch(self, sql, *a):
            if "kb_chunks" in sql:
                return [{"chat_id": "internal", "source_name": "老资料.docx"}]
            return []
    @contextlib.asynccontextmanager
    async def _get(dsn=None):
        yield _Conn()
    monkeypatch.setattr(db_client, "get_connection", _get)
    marked: list[tuple] = []

    async def _set(cid, name, sens):
        marked.append((cid, name, sens))
        return {"ok": True}
    monkeypatch.setattr(kb, "set_sensitivity", _set)
    monkeypatch.setattr(rl, "_ready", True)
    r = await rl.set_level("内部工艺", "confidential", by="boss")
    assert r["ok"] and marked == [("internal", "老资料.docx", "confidential")]
    assert r.get("retro_marked") == 1


async def test_红线分级_缓存到期自动重拉(monkeypatch) -> None:
    from poc_pharma.shared import redline_levels as rl
    monkeypatch.setattr(rl, "_CACHE", {"旧词": "price"})
    monkeypatch.setattr(rl, "_cache_ts", -10_000.0)     # 早已过期
    called = []

    async def _refresh():
        called.append(1)
        return {}
    monkeypatch.setattr(rl, "refresh", _refresh)
    await rl.confidential_terms()
    assert called                                       # 非空缓存也到点重查（原来焊死）


async def test_投射端删网关env_付费门已取消_不再关死(monkeypatch) -> None:
    """两个付费档位取消、所有企业都能用且按积分扣（扣分权威在中央网关 _meter，删 SOUL_REMOTE_URL 也绕不过网关计费）→ 恒放开。"""
    from poc_pharma.shared import soul_evolution as se
    monkeypatch.setenv("SOUL_TOKEN", "tok-x")
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    assert await se.experience_allowed() is True
    assert await se.research_allowed() is True
    monkeypatch.delenv("SOUL_TOKEN", raising=False)
    assert await se.experience_allowed() is True


async def test_向导超限篇目如实列出(monkeypatch) -> None:
    from poc_pharma.shared import kb_wizard as kw
    monkeypatch.setattr(kw, "_MAX_DOCS", 2)

    async def _lock(eid):
        return True
    monkeypatch.setattr(kw, "_acquire_lock", _lock)

    async def _unlock(eid):
        return None
    monkeypatch.setattr(kw, "_release_lock", _unlock)

    async def _cls(client, name, text):
        return {"name": name, "scope": "对内", "sensitive": False, "summary": "s",
                "faqs": [], "reason": ""}
    monkeypatch.setattr(kw, "_classify", _cls)

    class _Conn:
        async def fetchval(self, *a):
            return 7
    @contextlib.asynccontextmanager
    async def _get(dsn=None):
        yield _Conn()
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", _get)
    docs = [{"name": f"d{i}", "text": "正文"} for i in range(4)]
    r = await kw.propose(docs, enterprise_id=1, anthropic_client=object())
    assert r["skipped"] == ["d2", "d3"] and "没分析" in r["note"]


async def test_向导任务读不回_确认诚实报错(monkeypatch) -> None:
    from poc_pharma.shared import kb_wizard as kw

    class _Conn:
        async def fetchrow(self, *a):
            return {"status": "draft", "enterprise_id": 1}
    @contextlib.asynccontextmanager
    async def _get(dsn=None):
        yield _Conn()
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", _get)

    async def _load_none(conn, jid):
        return None                                     # 解密失败
    monkeypatch.setattr(kw, "_load", _load_none)
    r = await kw.confirm(5, enterprise_id=1)
    assert "读不回来" in r.get("error", "")              # 原来静默标 done+0 入库


async def test_进化全失败_不报AI更懂公司了(monkeypatch) -> None:
    from poc_pharma.shared import deposit_review as dr

    async def _reports(eid, limit=100, status=None):
        return [{"id": 1, "status": "draft", "reviewed": True}]
    monkeypatch.setattr("poc_pharma.shared.experience_engine.list_reports", _reports)

    async def _confirm(rid, *, enterprise_id, confirmed_by=""):
        raise RuntimeError("db down")
    monkeypatch.setattr("poc_pharma.shared.experience_engine.confirm_report", _confirm)
    r = await dr.evolve_all(1)
    assert r.get("error") and "更懂公司" not in json.dumps(r, ensure_ascii=False)
