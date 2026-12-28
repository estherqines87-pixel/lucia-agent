"""第12+13轮审计确认红 11 条的行为锁。

R12（审普查18条修复批）2 红：①定时汇报回退「最近活跃群」漂移 ②飞书 PDF 孪生路缺三件套；9 红：GBK 乱码入库 / docx·pptx
表格丢失 / 截断提示被吞 / 红线格式矩阵产零 / 深研会话 scope 分叉 / 同名重传不失效主题页 / rx 品名缓存焊死（×2 同处）/
品名不进价格判定；另有第10轮漏网红：kb_upload 分支内 import contextlib → 纯文档批 500。

锁的纪律：每条都是**行为锁**（真调真断言），不是「源码里有没有这个词」；
逐条做过变异验证（临时改回错误写法 → 锁必须变红）。价格红线三文件零改动。
"""

from __future__ import annotations

import ast
import contextlib as _ctx
import io
import symtable
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[3]


# ══════════════ R12红① 定时汇报只发受控群 ══════════════

async def test_report_chat_id_优先级_env先于团队群(monkeypatch) -> None:
    from poc_pharma.feishu import team_chat
    monkeypatch.setenv("FEISHU_TEST_CHAT_ID", "oc_dev")
    assert await team_chat.report_chat_id() == "oc_dev"
    monkeypatch.delenv("FEISHU_TEST_CHAT_ID", raising=False)
    monkeypatch.setenv("FEISHU_AGENT_GROUP_CHAT_ID", "oc_explicit")
    assert await team_chat.report_chat_id() == "oc_explicit"
    monkeypatch.delenv("FEISHU_AGENT_GROUP_CHAT_ID", raising=False)

    async def _team():
        return "oc_team"
    monkeypatch.setattr(team_chat, "team_chat_id", _team)
    assert await team_chat.report_chat_id() == "oc_team"


@pytest.mark.parametrize("mod_path,label", [
    ("poc_pharma.agents.client.scheduled_jobs", "Iris"),
    ("poc_pharma.agents.sales.scheduled_jobs", "Aria"),
    ("poc_pharma.agents.cockpit.scheduled_jobs", "Atlas"),
])
async def test_定时汇报_绝不投最近活跃群(monkeypatch, mod_path, label) -> None:
    """R12红①：经营数据=boss+manager。回退目标必须是受控群（AI 团队群），
    哪怕 Redis「最近活跃群」有值也**绝不能**用它——那个键随任何群的发言漂移。"""
    import importlib
    mod = importlib.import_module(mod_path)
    monkeypatch.delenv("FEISHU_TEST_CHAT_ID", raising=False)
    monkeypatch.delenv("FEISHU_AGENT_GROUP_CHAT_ID", raising=False)

    # 漂移群有值（模拟员工群刚有人说话）——绝不能被选中
    async def _drift():
        return "oc_drift_any_group"
    from poc_pharma.feishu import colleague, team_chat
    monkeypatch.setattr(colleague, "agent_group_chat_id", _drift)

    async def _team():
        return "oc_team_controlled"
    monkeypatch.setattr(team_chat, "team_chat_id", _team)

    async def _fc():
        return object()
    monkeypatch.setattr(mod, "_get_fc", _fc)
    sent: dict[str, Any] = {}

    async def _card(fc, chat_id, text):
        sent["chat_id"] = chat_id
    from poc_pharma.feishu import messages as _msgs
    monkeypatch.setattr(_msgs, "send_rich_card", _card)
    if hasattr(mod, "send_rich_card"):
        monkeypatch.setattr(mod, "send_rich_card", _card)

    await mod._send_to_feishu("测试汇报")
    assert sent.get("chat_id") == "oc_team_controlled", \
        f"{label} 发去了 {sent.get('chat_id')}（受控群明明可用）"
    assert sent.get("chat_id") != "oc_drift_any_group"

    # 受控群也没有 → 宁可不发（绝不落回漂移群）
    async def _no_team():
        return ""
    monkeypatch.setattr(team_chat, "team_chat_id", _no_team)
    sent.clear()
    await mod._send_to_feishu("测试汇报2")
    assert not sent, f"{label} 无受控收件群还发出去了（发给了谁？）"


async def test_外呼提醒_同走受控群(monkeypatch) -> None:
    from poc_pharma.agents.client import scheduled_jobs as cj
    from poc_pharma.agents.client.capabilities import outreach
    from poc_pharma.feishu import colleague, team_chat
    monkeypatch.delenv("FEISHU_TEST_CHAT_ID", raising=False)
    monkeypatch.delenv("FEISHU_AGENT_GROUP_CHAT_ID", raising=False)

    async def _drift():
        return "oc_drift"
    monkeypatch.setattr(colleague, "agent_group_chat_id", _drift)

    async def _no_team():
        return ""
    monkeypatch.setattr(team_chat, "team_chat_id", _no_team)
    called: list[str] = []

    async def _send(text):
        called.append(text)
    monkeypatch.setattr(cj, "_send_to_feishu", _send)
    assert await outreach._send_feishu("提醒") is False
    assert not called, "无受控群时外呼提醒不应发送"


# ══════════════ 第10轮漏网红 contextlib + R13红③ 截断提示透传 ══════════════

class _FakeUpload:
    def __init__(self, name: str, data: bytes) -> None:
        self.filename = name
        self.size = None
        self._buf = io.BytesIO(data)

    async def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)


@pytest.fixture()
def _kbup(monkeypatch, tmp_path):
    """kb_upload 直调环境：真跑文档循环（contextlib 作用域真踩），外设全打桩。"""
    import poc_pharma.dashboard_api as dapi
    from poc_pharma.shared import kb_media

    async def _scope(scope, user):
        return "internal"
    monkeypatch.setattr(dapi, "_kb_scope", _scope)
    monkeypatch.setattr(kb_media, "_spill_dir", lambda: str(tmp_path))

    def _spill(raw: bytes) -> str:
        p = tmp_path / f"doc_{len(list(tmp_path.iterdir()))}.bin"
        p.write_bytes(raw)
        return str(p)
    monkeypatch.setattr(dapi, "_spill_bytes", _spill)

    async def _store(sc, name, raw):
        return None
    monkeypatch.setattr(dapi, "_kb_store_original", _store)

    from poc_pharma.shared import knowledge_base as kb

    async def _whole(sc, name, text, **kw):
        return {"chunks": 2}
    monkeypatch.setattr(kb, "ingest_document_whole", _whole)

    from poc_pharma.shared import kb_intake_status
    booked: list[dict] = []

    async def _record(rows, **kw):
        booked.extend(rows)
        return len(rows)
    monkeypatch.setattr(kb_intake_status, "record", _record)

    from poc_pharma.feishu import kb_ledger
    monkeypatch.setattr(kb_ledger, "fire_and_forget_uploads", lambda *a, **k: None)
    from poc_pharma.shared import soul_builder
    monkeypatch.setattr(soul_builder, "fire_and_forget", lambda *a, **k: None)
    return dapi, booked


async def test_kb_upload_纯文档批不再500(monkeypatch, _kbup) -> None:
    """第10轮漏网红：媒体分支里的 `import contextlib` 把名字整函数局部化，
    纯文档批走到清暂存那行 → UnboundLocalError → 整批 500。现在必须正常入库。"""
    dapi, booked = _kbup
    from poc_pharma.feishu import ingest as fin

    def _ext(name, raw):
        return "这是正文内容" * 10, []
    monkeypatch.setattr(fin, "extract_document_text", _ext)
    r = await dapi.kb_upload(files=[_FakeUpload("a.txt", "正文".encode())],
                             scope="", user={"enterprise_id": 1, "account": "t"})
    assert [x["name"] for x in r["ok"]] == ["a.txt"], f"纯文档批没入库成功：{r}"
    assert not r["failed"]


async def test_kb_upload_截断提示透传到回执和台账(monkeypatch, _kbup) -> None:
    """R13红③：抽取层的截断 note 原来在成功路径被整个扔掉——回执与台账必须如实带上。"""
    dapi, booked = _kbup
    from poc_pharma.feishu import ingest as fin

    def _ext(name, raw):
        return "正文" * 100, ["工作表「价目」超过 500 行，已截断。"]
    monkeypatch.setattr(fin, "extract_document_text", _ext)
    r = await dapi.kb_upload(files=[_FakeUpload("价目.xlsx", b"x" * 10)],
                             scope="", user={"enterprise_id": 1, "account": "t"})
    assert r["ok"] and "已截断" in r["ok"][0].get("note", ""), \
        f"回执 ok 行没带截断提示：{r['ok']}"
    ok_rows = [b for b in booked if b.get("status") == "ok"]
    assert ok_rows and "已截断" in ok_rows[0].get("note", ""), \
        f"台账 ok 行没带截断提示：{booked}"


def test_结构锁_分支内import不得跨分支使用() -> None:
    """类锁：dashboard_api/main/feishu.ingest 里，任何**函数内且嵌在分支/循环/try 里**的 import，其名字不得在该语句子树之外被
    使用——那正是 contextlib 500 的成因模式。symtable 双保险：kb_upload 里 contextlib 必须是全局名。"""
    offenders: list[str] = []
    for rel in ("poc_pharma/dashboard_api.py", "poc_pharma/main.py", "poc_pharma/feishu/ingest.py"):
        src = (_ROOT / rel).read_text(encoding="utf-8")
        tree = ast.parse(src)
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            # ①收集：函数体**顶层**import 的名字（整函数可用=豁免）与**嵌套**import 的名字
            top_level_imports: set[str] = set()
            nested_imports: set[str] = set()
            for top in fn.body:
                if isinstance(top, (ast.Import, ast.ImportFrom)):
                    for a in top.names:
                        top_level_imports.add((a.asname or a.name).split(".")[0])
                    continue
                for node in ast.walk(top):
                    if isinstance(node, (ast.Import, ast.ImportFrom)):
                        for a in node.names:
                            nested_imports.add((a.asname or a.name).split(".")[0])
            risky = nested_imports - top_level_imports
            if not risky:
                continue
            # ②判定：引用了该名字的顶层语句，必须**自带**它的 import——
            #   「各分支各自 import 各自用」安全；「A 分支 import、B 分支裸用」= contextlib 500 模式
            for top in fn.body:
                if isinstance(top, (ast.Import, ast.ImportFrom)):
                    continue
                own_imports: set[str] = set()
                for node in ast.walk(top):
                    if isinstance(node, (ast.Import, ast.ImportFrom)):
                        for a in node.names:
                            own_imports.add((a.asname or a.name).split(".")[0])
                for node in ast.walk(top):
                    if (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
                            and node.id in risky and node.id not in own_imports):
                        offenders.append(
                            f"{rel}:{fn.name}:{node.lineno} 用了 {node.id}，但它只在别的"
                            "分支里 import（该分支没走到 = UnboundLocalError）")
    assert not offenders, "分支内 import 跨分支使用（UnboundLocalError 隐患）：\n" + "\n".join(offenders)

    src = (_ROOT / "poc_pharma/dashboard_api.py").read_text(encoding="utf-8")
    st = symtable.symtable(src, "dashboard_api.py", "exec")

    def _find(scope, name):
        for ch in scope.get_children():
            if ch.get_name() == name:
                return ch
            r = _find(ch, name)
            if r:
                return r
        return None
    kb_scope = _find(st, "kb_upload")
    assert kb_scope is not None
    assert not kb_scope.lookup("contextlib").is_local(), \
        "kb_upload 里 contextlib 又变回局部名了（分支内 import 回归）"


# ══════════════ R13红① GBK/ANSI 解码 ══════════════

def test_GBK文本_正确解码不再乱码() -> None:
    from poc_pharma.feishu.ingest import extract_document_text
    body = "产品目录\n阿莫西林胶囊,国药准字H12345678,处方药"
    text, notes = extract_document_text("产品目录.txt", body.encode("gbk"))
    assert "阿莫西林胶囊" in text and "国药准字H12345678" in text, f"GBK 解出：{text[:60]!r}"
    assert "�" not in text


def test_UTF8与UTF16照常() -> None:
    from poc_pharma.feishu.ingest import extract_document_text
    t1, _ = extract_document_text("a.txt", "维生素C 说明".encode())
    assert "维生素C" in t1
    t2, _ = extract_document_text("b.csv", "品名,批号\n感冒灵,X1".encode("utf-16"))
    assert "感冒灵" in t2


def test_烂编码_诚实判失败不入库() -> None:
    """utf-8/gb18030 都解不动且乱码占比高 → 返回空 + 诚实 note（走 failed，不静默入库乱码）。"""
    from poc_pharma.feishu.ingest import extract_document_text
    junk = bytes([0xFF, 0x00, 0xFE, 0x81]) * 40   # 两种编码都非法
    text, notes = extract_document_text("坏.txt", junk)
    assert not text.strip(), f"烂编码居然出了正文：{text[:40]!r}"
    assert any("编码" in n for n in notes), f"没有诚实说明：{notes}"


# ══════════════ R13红② docx/pptx 表格 ══════════════

def _docx_with_table() -> bytes:
    import docx
    d = docx.Document()
    d.add_paragraph("产品资质总表说明")
    t = d.add_table(rows=2, cols=2)
    t.rows[0].cells[0].text = "阿莫西林胶囊"
    t.rows[0].cells[1].text = "国药准字H44021518"
    t.rows[1].cells[0].text = "维生素C片"
    t.rows[1].cells[1].text = "国药准字H10983036"
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def test_docx表格内容必须抽出() -> None:
    from poc_pharma.feishu.ingest import extract_document_text
    text, _ = extract_document_text("资质总表.docx", _docx_with_table())
    assert "产品资质总表说明" in text            # 段落还在
    assert "国药准字H44021518" in text, "docx 表格内容又丢了（只抽段落的老毛病）"
    assert "维生素C片" in text


def test_pptx表格内容必须抽出() -> None:
    from pptx import Presentation
    from pptx.util import Inches

    from poc_pharma.feishu.ingest import extract_document_text
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    shape = slide.shapes.add_table(2, 2, Inches(1), Inches(1), Inches(6), Inches(2))
    shape.table.cell(0, 0).text = "批文清单"
    shape.table.cell(1, 1).text = "国药准字H20044444"
    buf = io.BytesIO()
    prs.save(buf)
    text, _ = extract_document_text("批文.pptx", buf.getvalue())
    assert "国药准字H20044444" in text, "pptx 表格（GraphicFrame）内容又丢了"


# ══════════════ R12红② 飞书 PDF 三件套 ══════════════

async def test_飞书PDF_尺寸闸前置_不再先解析(monkeypatch) -> None:
    from poc_pharma.feishu import ingest as fin

    # 先加载：它在模块顶部引用 fin 的 _try_pdf_text；若第一次加载正好落在下面替换期间，假函数会被永久记住、连累别的测试
    from poc_pharma.shared import dashboard_ingest  # noqa: F401

    async def _dl(mid, key, kind="file"):
        return b"%PDF" + b"x" * (fin.MAX_PDF_BYTES + 100)

    class _FC:
        download_resource = staticmethod(_dl)

    def _boom(raw):
        raise AssertionError("尺寸超限还去解析了（闸没前置）")
    monkeypatch.setattr(fin, "_try_pdf_text", _boom)
    r = await fin._handle_file(_FC(), {"file_name": "大.pdf", "file_key": "k"}, {"message_id": "m"})
    assert "太大" in r["derived_text"]


async def test_飞书PDF_页数闸_超限诚实拒(monkeypatch) -> None:
    from poc_pharma.feishu import ingest as fin
    from poc_pharma.shared import dashboard_ingest as din

    async def _dl(mid, key, kind="file"):
        return b"%PDF-1.4 tiny"

    class _FC:
        download_resource = staticmethod(_dl)
    monkeypatch.setattr(din, "_pdf_page_count", lambda raw: 36000)

    def _boom(raw):
        raise AssertionError("页数超限还去整份解析了")
    monkeypatch.setattr(fin, "_try_pdf_text", _boom)
    r = await fin._handle_file(_FC(), {"file_name": "巨.pdf", "file_key": "k"}, {"message_id": "m"})
    assert "页数太多" in r["derived_text"]


async def test_飞书PDF_解析下线程池(monkeypatch) -> None:
    """真解析必须在工作线程跑（事件循环不再被堵死 76~224s）。"""
    import threading

    from poc_pharma.feishu import ingest as fin
    from poc_pharma.shared import dashboard_ingest as din

    async def _dl(mid, key, kind="file"):
        return b"%PDF-1.4 tiny"

    class _FC:
        download_resource = staticmethod(_dl)
    monkeypatch.setattr(din, "_pdf_page_count", lambda raw: 3)
    seen = {}

    def _fake_parse(raw):
        seen["thread"] = threading.current_thread()
        return "", 1
    monkeypatch.setattr(fin, "_try_pdf_text", _fake_parse)
    await fin._handle_file(_FC(), {"file_name": "s.pdf", "file_key": "k"}, {"message_id": "m"})
    assert seen["thread"] is not threading.main_thread(), "PDF 解析仍在事件循环线程上同步跑"


# ══════════════ R13红④ 红线/经验格式矩阵 ══════════════

async def test_红线录入_xlsx_docx真识别不再产零(monkeypatch) -> None:
    import poc_pharma.dashboard_api as dapi
    from poc_pharma.shared import redline_intake
    saved: list[tuple] = []
    proposed: list[str] = []

    async def _save(name, text, eid):
        saved.append((name, text))
        return True
    monkeypatch.setattr(redline_intake, "save_material", _save)

    async def _prop(text, source=""):
        proposed.append(text)
        return {"sure": [{"term": "管制品A"}], "unsure": [], "angles": 2}
    monkeypatch.setattr(redline_intake, "propose", _prop)
    r = await dapi.redline_extract_file(
        files=[_FakeUpload("管制清单.docx", _docx_with_table())], user={"enterprise_id": 1})
    assert proposed and "国药准字H44021518" in proposed[0], \
        "docx 红线材料没读出表格内容（格式矩阵那格还是空的）"
    assert saved, "红线材料没留底（重新扫一遍捞不回）"
    assert any(x["term"] == "管制品A" for x in r["sure"])


async def test_红线录入_读不出字必须说出来(monkeypatch) -> None:
    import poc_pharma.dashboard_api as dapi
    from poc_pharma.shared import redline_intake
    called = {"prop": 0}

    async def _prop(text, source=""):
        called["prop"] += 1
        return {"sure": [], "unsure": [], "angles": 2}
    monkeypatch.setattr(redline_intake, "propose", _prop)
    r = await dapi.redline_extract_file(
        files=[_FakeUpload("旧格式.doc", b"\xd0\xcf\x11\xe0 legacy")], user={"enterprise_id": 1})
    assert any("旧格式.doc" in n and "没能读出文字" in n for n in r["notes"]), \
        f"读不出字没点名说明：{r['notes']}"
    assert called["prop"] == 0, "空文本还去跑识别了"


async def test_经验录入_docx真出文本(monkeypatch) -> None:
    import poc_pharma.dashboard_api as dapi
    r = await dapi.experience_extract_file(
        files=[_FakeUpload("成交复盘.docx", _docx_with_table())], user={"enterprise_id": 1})
    f0 = r["files"][0]
    assert "国药准字H44021518" in f0["text"], "经验录入 docx 仍产零（半静默）"


# ══════════════ R13红⑤ 深研双 scope ══════════════

async def test_深研工具_合并公司库与会话scope(monkeypatch) -> None:
    from poc_pharma.shared import deep_research as dr
    from poc_pharma.shared import soul_evolution
    from poc_pharma.shared.kb_tool import current_chat_id

    async def _ok():
        return True
    monkeypatch.setattr(soul_evolution, "research_allowed", _ok)

    async def _internal(base, conv):
        return "internal"
    monkeypatch.setattr("poc_pharma.shared.kb_tool._internal_scope", _internal)
    got = {}

    async def _research(query, scope="internal", **kw):
        got["scope"] = scope
        got["extra"] = kw.get("extra_scopes")
        return {"answer": "x"}
    monkeypatch.setattr(dr, "research", _research)
    tok = current_chat_id.set("oc_feishu_group_1")
    try:
        await dr.deep_research_tool("综合讲讲资质")
    finally:
        current_chat_id.reset(tok)
    assert got["scope"] == "internal", f"主 scope 不是公司库：{got}"
    assert got["extra"] == ["oc_feishu_group_1"], f"会话 scope 没并进来：{got}"


async def test_深研工具_无会话也查公司库(monkeypatch) -> None:
    """新契约：没有会话上下文 ≠ 报错——公司知识库(internal)永远在检索面里。"""
    from poc_pharma.shared import deep_research as dr
    from poc_pharma.shared import soul_evolution

    async def _ok():
        return True
    monkeypatch.setattr(soul_evolution, "research_allowed", _ok)
    got = {}

    async def _research(query, scope="internal", **kw):
        got["scope"] = scope
        return {"answer": "x"}
    monkeypatch.setattr(dr, "research", _research)
    r = await dr.deep_research_tool("讲讲配送", chat_id="")
    assert "error" not in r and got["scope"].startswith("internal")


async def test_research_检索真跨两个scope(monkeypatch) -> None:
    from poc_pharma.shared import deep_research as dr
    from poc_pharma.shared import knowledge_base as kb
    seen_scopes: list[str] = []

    async def _search(scope, q, top_k=4):
        seen_scopes.append(scope)
        return [{"source_name": f"s-{scope}", "chunk_idx": 0, "text": f"{scope} 的资料"}]
    monkeypatch.setattr(kb, "search", _search)

    async def _lock(scope):
        return True
    monkeypatch.setattr(dr, "_lock", _lock)

    async def _release(scope):
        return None
    monkeypatch.setattr(dr, "_release", _release)

    class _Msg:
        def __init__(self, text):
            self.content = [type("B", (), {"type": "text", "text": text})()]
            self.usage = None

    class _C:
        class messages:  # noqa: N801
            calls = 0

            @classmethod
            async def create(cls, **kw):
                cls.calls += 1
                return _Msg('["子问题"]' if cls.calls == 1 else "综合答案（见 s-internal 资料）")
    monkeypatch.setattr("poc_pharma.shared.llm_cache.log_cache_usage", lambda *a, **k: None)
    r = await dr.research("综合", scope="internal", extra_scopes=["oc_conv"],
                          anthropic_client=_C())
    assert set(seen_scopes) == {"internal", "oc_conv"}, f"检索没跨两个 scope：{seen_scopes}"
    assert r.get("answer")


# ══════════════ R13红⑥ 同名覆盖重传失效主题页 ══════════════

class _OverwriteConn:
    """最小假连接：kb_sources 存名单，DELETE 返回真实计数（asyncpg 口径）。"""

    def __init__(self, store: dict) -> None:
        self.store = store

    async def execute(self, sql: str, *args):
        s = sql.lstrip()
        if s.startswith("DELETE FROM kb_sources"):
            chat, name = args
            n = len([x for x in self.store["sources"] if x == (chat, name)])
            self.store["sources"] = [x for x in self.store["sources"] if x != (chat, name)]
            return f"DELETE {n}"
        if s.startswith("DELETE FROM kb_chunks"):
            return "DELETE 0"
        return "OK"

    async def fetchval(self, sql: str, *args):
        if "INSERT INTO kb_sources" in sql:
            self.store["sources"].append((args[0], args[1]))
            return len(self.store["sources"])
        return None

    async def fetch(self, sql: str, *args):
        return []

    def transaction(self):
        @_ctx.asynccontextmanager
        async def _tx():
            yield self
        return _tx()


@pytest.fixture()
def _overwrite_kb(monkeypatch):
    from poc_pharma.shared import knowledge_base as kb
    store = {"sources": []}

    @_ctx.asynccontextmanager
    async def _conn(dsn=None):
        yield _OverwriteConn(store)
    monkeypatch.setattr(kb, "get_connection", _conn)
    monkeypatch.setattr(kb, "embed_texts", lambda ts: [[1.0] for _ in ts])

    async def _schema():
        return None
    monkeypatch.setattr(kb, "ensure_kb_schema", _schema)
    invalidated: list[tuple] = []
    from poc_pharma.shared import topic_pages

    async def _inv(chat_id, name):
        invalidated.append((chat_id, name))
    monkeypatch.setattr(topic_pages, "invalidate_by_source", _inv)
    return kb, invalidated


async def test_同名覆盖重传_必须失效主题页(_overwrite_kb) -> None:
    kb, invalidated = _overwrite_kb
    await kb.ingest_document("chatA", "价格政策.md", "旧政策 全场九折")
    assert invalidated == [], "首次入库不该失效主题页（没页可失效还白跑）"
    await kb.ingest_document("chatA", "价格政策.md", "新政策 恢复原价")
    assert ("chatA", "价格政策.md") in invalidated, \
        "同名覆盖重传没有失效旧主题页——冻结旧政策仍会以权威页身份压过新原文"


# ══════════════ R13红⑦/⑨ rx 品名缓存 TTL ══════════════

@pytest.fixture()
def _rx_cache(monkeypatch):
    from poc_pharma.shared import kb_tool
    monkeypatch.setattr(kb_tool, "_rx_names_cache", None)
    monkeypatch.setattr(kb_tool, "_rx_names_ts", 0.0)
    from poc_pharma.shared import rx_categories

    async def _refresh():
        return None
    monkeypatch.setattr(rx_categories, "refresh_extra", _refresh)
    monkeypatch.setattr(rx_categories, "sensitive_categories", lambda: {"处方药"})
    rows_holder: dict[str, list] = {"rows": []}

    class _Conn:
        async def fetch(self, sql, *a):
            return rows_holder["rows"]

    @_ctx.asynccontextmanager
    async def _conn(dsn=None):
        yield _Conn()
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _conn)
    return kb_tool, rows_holder


async def test_rx品名缓存_空集不焊死(_rx_cache) -> None:
    """R13红⑨：新装机产品导入前查过一次 → 原来空集缓存终身，标记层整进程焊死在关闭态。"""
    kb_tool, rows = _rx_cache
    assert await kb_tool._rx_product_names() == set()
    rows["rows"] = [{"product_name": "盐酸吗啡片"}]        # 之后导入了管制品
    kb_tool._rx_names_ts = -10_000.0                        # 模拟 TTL 到期（不重启进程）
    assert "盐酸吗啡片" in await kb_tool._rx_product_names(), \
        "空集被缓存死了——导入管制品后标记层仍失明"


async def test_rx品名缓存_TTL内命中_到期换新(_rx_cache) -> None:
    """R13红⑦：老板事后加红线/新导入处方品，最多 TTL 就该被看见，不用等重启。"""
    kb_tool, rows = _rx_cache
    rows["rows"] = [{"product_name": "阿莫西林胶囊"}]
    first = await kb_tool._rx_product_names()
    assert first == {"阿莫西林胶囊"}
    rows["rows"] = [{"product_name": "阿莫西林胶囊"}, {"product_name": "新管制品"}]
    assert await kb_tool._rx_product_names() == {"阿莫西林胶囊"}   # TTL 内走缓存（省查库）
    kb_tool._rx_names_ts = -10_000.0
    assert "新管制品" in await kb_tool._rx_product_names(), "TTL 到期后没刷新"


async def test_rx品名缓存_查库失败保留旧名单(_rx_cache, monkeypatch) -> None:
    kb_tool, rows = _rx_cache
    rows["rows"] = [{"product_name": "阿莫西林胶囊"}]
    assert await kb_tool._rx_product_names() == {"阿莫西林胶囊"}

    class _Boom:
        async def fetch(self, sql, *a):
            raise RuntimeError("db down")

    @_ctx.asynccontextmanager
    async def _conn(dsn=None):
        yield _Boom()
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _conn)
    kb_tool._rx_names_ts = -10_000.0
    assert await kb_tool._rx_product_names() == {"阿莫西林胶囊"}, \
        "查库失败把旧名单丢了（读旧好过读空——旧名单只多不少保护）"


# ══════════════ R13红⑧ redline_add 品名→品类关联 ══════════════

@pytest.fixture()
def _redline_add(monkeypatch):
    import poc_pharma.dashboard_api as dapi
    from poc_pharma.shared import rx_categories
    added: list[str] = []

    async def _add(term, added_by=""):
        added.append(term)
        return {"term": term}
    monkeypatch.setattr(rx_categories, "add_term", _add)
    monkeypatch.setattr(rx_categories, "sensitive_categories", lambda: {"处方药"})
    db: dict[str, Any] = {"cats_for_name": [], "is_cat": False}

    class _Conn:
        async def fetch(self, sql, *a):
            return [{"category": c} for c in db["cats_for_name"]]

        async def fetchval(self, sql, *a):
            return 1 if db["is_cat"] else None

    @_ctx.asynccontextmanager
    async def _conn(dsn=None):
        yield _Conn()
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _conn)
    from poc_pharma.feishu import kb_ledger
    monkeypatch.setattr(kb_ledger, "fire_and_forget_redline", lambda *a, **k: None)
    return dapi, added, db


async def test_加入品名_自动关联所属品类(_redline_add) -> None:
    dapi, added, db = _redline_add
    db["cats_for_name"] = ["麻醉药品"]
    r = await dapi.redline_add(body=dapi.RedlineAddBody(**{"term": "盐酸吗啡片"}), user={"account": "boss"})
    assert "盐酸吗啡片" in added and "麻醉药品" in added, \
        f"品名没自动带上品类（判定只按品类，光加品名=零保护）：{added}"
    assert "麻醉药品" in r.get("note", "")


async def test_加入词_两头都对不上_诚实提醒(_redline_add) -> None:
    dapi, added, db = _redline_add
    r = await dapi.redline_add(body=dapi.RedlineAddBody(**{"term": "不存在的词"}), user={"account": "boss"})
    assert added == ["不存在的词"]                     # 词本身照进名单（只增机制）
    assert "保护不到" in r.get("note", ""), \
        f"对不上品类/产品没提醒，老板会带着假安全感上线：{r}"


async def test_加入的就是品类名_不打扰(_redline_add) -> None:
    dapi, added, db = _redline_add
    db["is_cat"] = True
    r = await dapi.redline_add(body=dapi.RedlineAddBody(**{"term": "处方药"}), user={"account": "boss"})
    assert "note" not in r or "保护不到" not in r.get("note", "")
