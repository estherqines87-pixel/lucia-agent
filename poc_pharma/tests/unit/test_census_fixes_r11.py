"""第 11 轮三类模式普查（P1 先做再检查 / P2 静默消失 / P3 语义折叠）确认 18 条的行为锁。

每条锁对应普查编号（#1~#18），锁的是**行为**不是字符串——除前端 TSX 两条（无 JS 测试栈，
用「前后端契约双向核对」兜底）。
"""
from __future__ import annotations

import contextlib
import json
import threading
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[3]


# ── #1 建库向导：前端读的字段必须是后端真回的字段 ────────────────────────────
async def test_wizard_contract_backend_side(monkeypatch) -> None:
    """后端 propose 的契约=**{job_id, preview}**，preview 项带 name/scope/will_ingest。
    这半边锁后端别改名；前端半边见下一条。"""
    from poc_pharma.shared import kb_wizard

    async def _yes(_eid):
        return True

    async def _no(_eid):
        return None
    monkeypatch.setattr(kb_wizard, "_acquire_lock", _yes)
    monkeypatch.setattr(kb_wizard, "_release_lock", _no)

    class _Blk:
        type = "text"
        text = json.dumps({"scope": "对内", "sensitive": False, "summary": "手册",
                           "faqs": [], "reason": "r"})

    class _Usage:
        input_tokens = 1
        output_tokens = 1
        cache_creation_input_tokens = 0
        cache_read_input_tokens = 0

    class _Resp:
        content = [_Blk()]
        usage = _Usage()
        model = "m"

    seen: dict[str, Any] = {}

    class _Msgs:
        async def create(self, **kw):
            seen["messages"] = kw.get("messages")
            return _Resp()

    class _Client:
        messages = _Msgs()

    class _Conn:
        async def fetchval(self, sql, *a):
            seen["insert_args"] = a
            return 77

    @contextlib.asynccontextmanager
    async def _conn():
        yield _Conn()
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", _conn)
    from poc_pharma.shared import field_crypto
    monkeypatch.setattr(field_crypto, "encrypt", lambda s: s)

    r = await kb_wizard.propose([{"name": "员工手册", "text": "字" * 10_000}],
                                enterprise_id=1, anthropic_client=_Client())
    assert r.get("job_id") == 77, r
    assert r.get("preview") and r["preview"][0]["name"] == "员工手册"
    assert "scope" in r["preview"][0] and "will_ingest" in r["preview"][0]


def test_wizard_contract_frontend_side() -> None:
    """前端半边：ModuleDetail 必须消费 preview/job_id（原来读 items/proposals/.id——
    三个键全对不上，界面永远停在「稍候」、确认按钮永不出现）。"""
    src = (_ROOT / "frontend/src/ModuleDetail.tsx").read_text(encoding="utf-8")
    assert "wizJob.preview" in src, "前端没读 preview（后端真回的键）"
    assert "wizJob.job_id" in src, "前端没读 job_id → 确认入库按钮永不出现"
    assert "wizJob.items" not in src, "死键 items 又回来了（后端从来不回它）"


# ── #6 建库向导：入库正文必须是全文，6000 字只是喂分类模型的裁剪 ─────────────
async def test_wizard_stores_full_text_not_classifier_clip(monkeypatch) -> None:
    from poc_pharma.shared import kb_wizard

    async def _yes(_eid):
        return True

    async def _no(_eid):
        return None
    monkeypatch.setattr(kb_wizard, "_acquire_lock", _yes)
    monkeypatch.setattr(kb_wizard, "_release_lock", _no)

    seen: dict[str, Any] = {}

    class _Msgs:
        async def create(self, **kw):
            seen["prompt"] = kw["messages"][0]["content"]
            raise RuntimeError("分类失败也不该影响正文留存")

    class _Client:
        messages = _Msgs()

    class _Conn:
        async def fetchval(self, sql, *a):
            seen["proposals_json"] = a[2]   # (eid, count, proposals_enc, created_by)
            return 1

    @contextlib.asynccontextmanager
    async def _conn():
        yield _Conn()
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", _conn)
    from poc_pharma.shared import field_crypto
    monkeypatch.setattr(field_crypto, "encrypt", lambda s: s)

    text = "字" * 20_000
    await kb_wizard.propose([{"name": "手册", "text": text}],
                            enterprise_id=1, anthropic_client=_Client())
    stored = json.loads(seen["proposals_json"])[0]["text"]
    assert len(stored) == 20_000, f"入库正文被裁成 {len(stored)} 字（分类裁剪混进了正文）"
    assert len(seen["prompt"]) <= 6000 + 50, "喂分类模型的却没裁（成本失控方向）"


# ── #2 定时汇报：必须发**受控**收件群（第12轮红①返修：原「回退最近活跃群」的修法
#    本身被判红——那个 Redis 键随任何群发言漂移=经营数据发给不受控收件人。
#    新语义的行为锁在 test_audit_r12r13_reds.py；这里锁「有 env 显式指定时用 env」这半。）
@pytest.mark.parametrize("mod_path,label", [
    ("poc_pharma.agents.client.scheduled_jobs", "Iris"),
    ("poc_pharma.agents.sales.scheduled_jobs", "Aria"),
    ("poc_pharma.agents.cockpit.scheduled_jobs", "Atlas"),
])
async def test_scheduled_send_uses_controlled_recipient(monkeypatch, mod_path, label) -> None:
    import importlib
    mod = importlib.import_module(mod_path)
    monkeypatch.delenv("FEISHU_TEST_CHAT_ID", raising=False)
    monkeypatch.setenv("FEISHU_AGENT_GROUP_CHAT_ID", "oc_env_group")

    async def _fc():
        return object()
    monkeypatch.setattr(mod, "_get_fc", _fc)
    sent: dict[str, Any] = {}

    async def _card(fc, chat_id, text):
        sent["chat_id"] = chat_id
    # client/sales 顶层 import；cockpit 函数内 import → 两头都打
    from poc_pharma.feishu import messages as _msgs
    monkeypatch.setattr(_msgs, "send_rich_card", _card)
    if hasattr(mod, "send_rich_card"):
        monkeypatch.setattr(mod, "send_rich_card", _card)

    await mod._send_to_feishu("测试汇报")
    assert sent.get("chat_id") == "oc_env_group", f"{label} 没用 env 显式指定的收件群"

    # 受控地址都没有 → 不发，但也不崩
    monkeypatch.delenv("FEISHU_AGENT_GROUP_CHAT_ID", raising=False)
    from poc_pharma.feishu import team_chat

    async def _empty():
        return ""
    monkeypatch.setattr(team_chat, "team_chat_id", _empty)
    sent.clear()
    await mod._send_to_feishu("测试汇报2")
    assert not sent, "无受控收件地址还发出去了（发给了谁？）"


# ── #7 台账读路径：表 id 必须与写入方同源（ledger_tables），不再只认 env ──────
@pytest.mark.parametrize("mod_path", [
    "poc_pharma.agents.client.scheduled_jobs",
    "poc_pharma.agents.sales.scheduled_jobs",
])
async def test_fetch_records_resolves_table_like_writer(monkeypatch, mod_path) -> None:
    import importlib
    mod = importlib.import_module(mod_path)

    class _FC:
        async def get_tenant_access_token(self):
            return "tok"

    async def _fc():
        return _FC()
    monkeypatch.setattr(mod, "_get_fc", _fc)
    from poc_pharma.feishu import ledger_tables
    asked: list[str] = []

    async def _ensure(fc, slug, sample=None):
        asked.append(slug)
        return "tblFOUND"
    monkeypatch.setattr(ledger_tables, "ensure_table", _ensure)
    urls: list[str] = []

    class _Resp:
        def json(self):
            return {"data": {"items": [{"fields": {"客户": "甲"}}]}}

    class _Http:
        async def get(self, url, **kw):
            urls.append(url)
            return _Resp()
    from poc_pharma.shared import http_client
    monkeypatch.setattr(http_client, "get_client", lambda: _Http())
    if hasattr(mod, "get_client"):
        monkeypatch.setattr(mod, "get_client", lambda: _Http())

    out = await mod._fetch_records("follow_up")
    assert asked == ["follow_up"], "没走 ledger_tables 同源解析"
    assert out and "/tables/tblFOUND/" in urls[0], f"URL 用的不是解析到的表 id：{urls}"

    # 找不到表 → 如实回空，绝不拼 /tables//records 打空炮
    async def _none(fc, slug, sample=None):
        return ""
    monkeypatch.setattr(ledger_tables, "ensure_table", _none)
    urls.clear()
    assert await mod._fetch_records("follow_up") == []
    assert not urls, "表 id 为空还发了请求（/tables//records）"


# ── #3 红线材料：每一份都要有交代（处理 or 明说没处理），一份都不许静默消失 ────
async def test_redline_extract_accounts_for_every_file(monkeypatch) -> None:
    import poc_pharma.dashboard_api as api
    from poc_pharma.shared import kb_media, ocr, redline_intake
    monkeypatch.setattr(kb_media, "is_media", lambda n: False)
    monkeypatch.setattr(ocr, "extract_with_ocr", lambda n, raw: ("含管制品类的清单", []))
    saved: list[str] = []

    async def _save(name, text, eid=None):
        saved.append(name)
        return True
    monkeypatch.setattr(redline_intake, "save_material", _save)

    async def _prop(text, source=""):
        return {"sure": [], "unsure": []}
    monkeypatch.setattr(redline_intake, "propose", _prop)

    class _F:
        def __init__(self, i):
            self.filename = f"清单{i}.pdf"

        async def read(self, n=-1):
            return b"data"

    files = [_F(i) for i in range(8)]
    r = await api.redline_extract_file(files=files, user={"enterprise_id": 1, "account": "boss"})
    assert len(saved) == api._REDLINE_MAX_FILES, "处理数与上限不符"
    for i in range(api._REDLINE_MAX_FILES, 8):
        assert any(f"清单{i}.pdf" in n and "未处理" in n for n in r["notes"]), \
            f"第 {i + 1} 份静默消失了（价格红线喂料不许漏）：{r['notes']}"


# ── #9 经验录入：同上 ────────────────────────────────────────────────────────
async def test_experience_extract_accounts_for_every_file(monkeypatch) -> None:
    import poc_pharma.dashboard_api as api
    from poc_pharma.shared import kb_media, ocr
    monkeypatch.setattr(kb_media, "is_media", lambda n: False)
    monkeypatch.setattr(ocr, "extract_with_ocr", lambda n, raw: ("成交经过", []))

    class _F:
        def __init__(self, i):
            self.filename = f"记录{i}.docx"

        async def read(self, n=-1):
            return b"data"

    files = [_F(i) for i in range(13)]
    r = await api.experience_extract_file(files=files, user={"enterprise_id": 1, "account": "boss"})
    assert len(r["files"]) == 13, "回执数 ≠ 收到数（有文件没交代）"
    names = [x["name"] for x in r["files"]]
    for i in range(13):
        assert f"记录{i}.docx" in names
    skipped = [x for x in r["files"] if any("未处理" in n for n in x.get("notes", []))]
    assert len(skipped) == 13 - api._EXPERIENCE_MAX_FILES, f"超出上限的没如实标：{skipped}"


# ── #4 ask/ask-multi：纯 JSON 端点必须有自己的体上限（不许挂 6GB 档）──────────
async def test_ask_json_body_has_own_sane_cap() -> None:
    from starlette.requests import Request

    import poc_pharma.main as main
    assert main._MAX_ASK_BODY_BYTES <= 128 * 1024 * 1024, "ask JSON 档太松（会被整段缓冲+解析）"
    assert main._MAX_ASK_BODY_BYTES < main._MAX_UPLOAD_BODY_BYTES
    for p in main._ASK_PATHS:
        assert not p.startswith(main._UPLOAD_PATHS), "ask 路径还挂在 6GB 上传档里"

    def _req(path: str, clen: int) -> Request:
        return Request({"type": "http", "method": "POST", "path": path,
                        "headers": [(b"content-length", str(clen).encode())],
                        "query_string": b"", "scheme": "http", "server": ("t", 80)})

    async def _next(_r):
        return "PASSED"

    r = await main._limit_body_size(_req("/api/dashboard/ask", 400 * 1024 * 1024), _next)
    assert getattr(r, "status_code", None) == 413, "400MB 的 ask JSON 体没被 content-length 早拒"
    assert "附件" in bytes(r.body).decode("utf-8"), "413 话术没说人话（老板看不懂）"
    assert await main._limit_body_size(_req("/api/dashboard/ask", 1 * 1024 * 1024), _next) == "PASSED"
    assert await main._limit_body_size(
        _req("/api/dashboard/upload", 1024 * 1024 * 1024), _next) == "PASSED", "上传大档被误伤"


# ── #8/#12 转发预算 + 截断诚实 ──────────────────────────────────────────────
def test_clean_upload_payload_reports_every_drop() -> None:
    import poc_pharma.dashboard_api as api
    body = {"content": [{"type": "text", "text": "b"}] * 120,
            "derived": [f"派生{i}" for i in range(15)]}
    blocks, derived, notes = api._clean_upload_payload(body)
    assert len(blocks) == 100 and len(derived) == api._MAX_DERIVED
    assert any("3" in n and "没有" in n for n in notes), f"少了 3 份派生没交代：{notes}"
    assert any("上限" in n for n in notes), "块数截断没交代"
    # 没截断时绝不加噪音
    _, _, quiet = api._clean_upload_payload({"content": [], "derived": ["a"]})
    assert quiet == []


def test_compose_multimodal_budgets_blocks_with_honest_note(monkeypatch) -> None:
    import poc_pharma.dashboard_api as api
    monkeypatch.setattr(api, "_FORWARD_BLOCK_BUDGET", 10_000)
    big = {"type": "document", "source": {"data": "a" * 4000}}
    blocks = [dict(big), dict(big), dict(big)]           # 3×4512 > 10000 → 第 3 块超预算
    fwd, content = api._compose_multimodal("对比这些合同", blocks, [], notes=[])
    kept_docs = [b for b in content if b.get("type") == "document"]
    assert len(kept_docs) == 2, "超预算的块没被截（下游 42MB 闸必 413）"
    assert any(b.get("type") == "text" and "没有" in b.get("text", "") for b in content), \
        "content 里没有诚实提示（LLM 看不到就不会转告老板）"
    assert "没有" in fwd and "分批" in fwd, "风控/记忆侧的 fwd 没带提示"
    # 预算内 → 原样直通，零噪音
    fwd2, content2 = api._compose_multimodal("看图", [dict(big)], ["转写"], notes=[])
    assert content2[-1]["text"] == "看图" and len(content2) == 2
    assert fwd2 == "看图\n\n转写"


async def test_run_task_413_speaks_honestly(monkeypatch) -> None:
    import httpx

    import poc_pharma.dashboard_api as api

    class _R:
        status_code = 413

        def json(self):
            return {"detail": "request body too large"}

    class _C:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *e):
            return False

        async def post(self, *a, **k):
            return _R()
    monkeypatch.setattr(httpx, "AsyncClient", _C)
    r = await api._run_task("http://x/ask", "task", "op", "chat")
    assert r["ok"] is False
    assert "附件" in r["reply"] and "（没有返回内容）" not in r["reply"], \
        f"413 还在说「没有返回内容」：{r['reply']}"


# ── #5 PDF 摄取：闸在解析前 + 解析不堵事件循环 ───────────────────────────────
async def test_pdf_size_gate_runs_before_parse(monkeypatch) -> None:
    from poc_pharma.shared import dashboard_ingest as di
    called: list[int] = []
    monkeypatch.setattr(di, "_try_pdf_text", lambda raw: called.append(1) or ("", 0))
    raw = b"x" * (di.MAX_PDF_BYTES + 1)
    item = await di.ingest_upload("大.pdf", raw, "application/pdf")
    assert "太大" in item["note"], item
    assert not called, "超限文件还是被整份解析了（先付代价后检查）"


async def test_pdf_pagecount_gate_blocks_pathological(monkeypatch) -> None:
    from poc_pharma.shared import dashboard_ingest as di
    called: list[int] = []
    monkeypatch.setattr(di, "_pdf_page_count", lambda raw: 36_000)
    monkeypatch.setattr(di, "_try_pdf_text", lambda raw: called.append(1) or ("", 0))
    item = await di.ingest_upload("病理.pdf", b"%PDF-tiny", "application/pdf")
    assert "页数太多" in item["note"], item
    assert not called, "3.6 万页还进了全文抽取（1600m 实测 224 秒后 OOM）"


async def test_pdf_parse_runs_off_event_loop(monkeypatch) -> None:
    from poc_pharma.shared import dashboard_ingest as di
    monkeypatch.setattr(di, "_pdf_page_count", lambda raw: 10)
    seen: dict[str, Any] = {}

    def _parse(raw):
        seen["thread"] = threading.current_thread().name
        return ("正文" * 200, 10)
    monkeypatch.setattr(di, "_try_pdf_text", _parse)
    await di.ingest_upload("a.pdf", b"%PDF-x", "application/pdf")
    assert seen.get("thread") and seen["thread"] != threading.main_thread().name, \
        "解析仍在事件循环线程里跑（main 会整机卡死）"


# ── #10 自测：每篇资料至少 1 题，绝不按篇裁剪覆盖面 ─────────────────────────
@pytest.mark.parametrize("n_sources,expect_per", [(120, 1), (10, 4), (300, 1)])
async def test_selftest_covers_every_source(monkeypatch, n_sources, expect_per) -> None:
    from poc_pharma.shared import kb_self_test as st

    class _Conn:
        async def fetch(self, sql, *a):
            assert "LIMIT" not in sql.upper(), "又按篇数 LIMIT 裁剪覆盖面了"
            return [{"source_name": f"资料{i:03d}", "body": "正文"} for i in range(n_sources)]

    @contextlib.asynccontextmanager
    async def _conn():
        yield _Conn()
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", _conn)

    async def _gen(client, name, text, k):
        return [{"q": f"{name}-q{j}", "source": name} for j in range(k)]
    monkeypatch.setattr(st, "_gen_for_source", _gen)

    qs = await st.generate_questions("scope", n=200, anthropic_client=object())
    covered = {q["source"] for q in qs}
    assert len(covered) == n_sources, \
        f"只覆盖 {len(covered)}/{n_sources} 篇——第 51 篇起从没被测过的老毛病"
    per = len(qs) // n_sources
    assert per == expect_per, f"每篇题数摊薄不对：{per}"


# ── #11 红线识别：识别口径必须=留存口径（20000），别再只扫前 8000 字 ─────────
async def test_redline_propose_reads_full_material(monkeypatch) -> None:
    from poc_pharma.shared import redline_intake as ri
    seen: dict[str, Any] = {}

    async def _ask(sys, body, client):
        seen["body"] = body
        return []
    monkeypatch.setattr(ri, "_ask_one", _ask)
    text = "x" * 12_000 + "深部管制目录乙"
    await ri.propose(text, client=object())
    assert len(seen["body"]) > 8000, "识别仍只扫前 8000 字（rescan 也救不回来）"
    assert "深部管制目录乙" in seen["body"], "材料后半段没进识别"
    assert len(seen["body"]) <= ri._MAX_MATERIAL + 10


# ── #13 外部留资：按登记结果如实回话 + 台账断了线索也不消失 ──────────────────
async def test_external_lead_truth_and_fallback(monkeypatch) -> None:
    from poc_pharma.agents.concierge import lead_bridge as lb
    from poc_pharma.feishu import client as fc_mod
    from poc_pharma.shared import observability, ops_notify

    class _FC:
        def __init__(self, *a, **k):
            pass

        async def write_bitable_records(self, *a, **k):
            raise RuntimeError("飞书没配")
    monkeypatch.setattr(fc_mod, "FeishuClient", _FC)

    async def _boom(fc):
        raise RuntimeError("建表失败")
    monkeypatch.setattr(lb, "_ensure_table", _boom)
    logged: list[dict] = []

    # 兜底改用 log_decision_durable（等 INSERT 真落库才 True），saved 不再说早
    async def _durable(ev, **kw):
        logged.append({"ev": ev, **kw})
        return True
    monkeypatch.setattr(observability, "log_decision_durable", _durable)
    alerts: list[str] = []

    async def _oncall(text, eid=None):   # 告警带企业号（中央多租户下不带会被丢掉）
        alerts.append(text)
        return True
    monkeypatch.setattr(ops_notify, "notify_oncall", _oncall)

    # 没配飞书=只落本地不告警；这里测的是「配了飞书但写台账失败」那条路
    monkeypatch.setenv("FEISHU_APP_ID", "cli_test")
    monkeypatch.setenv("FEISHU_APP_SECRET", "sec_test")
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "tk_test_ledger")
    ok = await lb.record_external_lead("contact", "想合作", "s1", contact="13300000000")
    assert ok is True, "本地兜底成功也该算记上了"
    assert logged and logged[0]["ev"] == "external_lead_fallback", "线索没落本地兜底"
    assert alerts and "13300000000" not in alerts[0], "on-call 告警不该带客户联系方式"

    # 兜底也失败（落库没成）→ 必须如实 False——durable 版返回 False 或抛异常都算失败
    async def _durable_fail(ev, **kw):
        return False
    monkeypatch.setattr(observability, "log_decision_durable", _durable_fail)
    assert await lb.record_external_lead("contact", "想合作", "s1") is False


async def test_concierge_leave_contact_never_lies(monkeypatch) -> None:
    from poc_pharma.agents.concierge import lead_bridge as lb
    from poc_pharma.agents.concierge.agent import PharmaConciergeAgent
    agent = object.__new__(PharmaConciergeAgent)

    async def _fail(*a, **k):
        return False
    monkeypatch.setattr(lb, "record_external_lead", _fail)
    r = await PharmaConciergeAgent._run_external_tool_inner(
        agent, "leave_contact", {"contact": "133"}, "s1", "留个电话")
    assert r["ok"] is False and "已记下" not in r["note"], f"没记上还承诺「已记下」：{r}"

    async def _okay(*a, **k):
        return True
    monkeypatch.setattr(lb, "record_external_lead", _okay)
    r2 = await PharmaConciergeAgent._run_external_tool_inner(
        agent, "leave_contact", {"contact": "133"}, "s1", "留个电话")
    assert r2["ok"] is True and "已记下" in r2["note"]


# ── #14/#15 台账翻页：第二页的记录必须找得到 ────────────────────────────────
def _paged_http(pages: dict[str, dict], urls: list[str]):
    class _Resp:
        def __init__(self, body):
            self._body = body

        def raise_for_status(self):
            return None

        def json(self):
            return self._body

    class _Http:
        async def get(self, url, **kw):
            urls.append(url)
            tok = url.split("page_token=")[1].split("&")[0] if "page_token=" in url else ""
            return _Resp(pages[tok])
    return _Http()


async def test_profile_board_find_record_paginates(monkeypatch) -> None:
    from poc_pharma.feishu import profile_board as pb
    from poc_pharma.shared import http_client
    urls: list[str] = []
    pages = {
        "": {"code": 0, "data": {"items": [{"record_id": "r1", "fields": {"客户": "别人"}}],
                                 "has_more": True, "page_token": "p2"}},
        "p2": {"code": 0, "data": {"items": [{"record_id": "r2", "fields": {"客户": "第二页客户"}}],
                                   "has_more": False, "page_token": ""}},
    }
    monkeypatch.setattr(http_client, "get_client", lambda: _paged_http(pages, urls))

    class _FC:
        async def get_tenant_access_token(self):
            return "tok"
    rid = await pb._find_record(_FC(), "tbl", "第二页客户")
    assert rid == "r2", "第二页的客户没找到 → upsert 退化成重复新增"
    assert len(urls) == 2


async def test_project_board_list_records_paginates(monkeypatch) -> None:
    from poc_pharma.feishu import project_board as jb
    from poc_pharma.shared import http_client
    urls: list[str] = []
    pages = {
        "": {"code": 0, "data": {"items": [{"record_id": f"a{i}"} for i in range(200)],
                                 "has_more": True, "page_token": "p2"}},
        "p2": {"code": 0, "data": {"items": [{"record_id": "b0"}], "has_more": False, "page_token": ""}},
    }
    monkeypatch.setattr(http_client, "get_client", lambda: _paged_http(pages, urls))

    class _FC:
        async def get_tenant_access_token(self):
            return "tok"
    out = await jb._list_records(_FC(), "tbl")
    assert len(out) == 201, f"只拿到 {len(out)} 条（第 201 个项目起 upsert 会重复新增）"


# ── #16 Ann 「最近线索」：必须是按时间最新的 8 条，不赌飞书默认顺序 ────────────
async def test_service_brief_leads_are_newest_first(monkeypatch) -> None:
    from poc_pharma.agents.concierge import internal_face as inf
    from poc_pharma.feishu import client as fc_mod
    from poc_pharma.shared import http_client

    class _FC:
        def __init__(self, *a, **k):
            pass

        async def get_tenant_access_token(self):
            return "tok"
    monkeypatch.setattr(fc_mod, "FeishuClient", _FC)

    async def _tid(fc):
        return "tbl"
    monkeypatch.setattr(inf, "_ensure_table", _tid)
    urls: list[str] = []
    old = [{"fields": {"时间": i, "类型": "留资", "客户原话": f"老{i}", "联系方式": "", "状态": ""}}
           for i in range(1, 11)]
    new = [{"fields": {"时间": i, "类型": "留资", "客户原话": f"新{i}", "联系方式": "", "状态": ""}}
           for i in range(11, 21)]
    pages = {
        "": {"code": 0, "data": {"items": old, "has_more": True, "page_token": "p2"}},
        "p2": {"code": 0, "data": {"items": new, "has_more": False, "page_token": ""}},
    }
    monkeypatch.setattr(http_client, "get_client", lambda: _paged_http(pages, urls))

    brief = await inf.get_service_brief()
    leads = brief["recent_leads"]
    assert len(leads) == 8
    assert leads[0]["客户原话"] == "新20" and leads[-1]["客户原话"] == "新13", \
        f"拿到的不是最新 8 条：{[x['客户原话'] for x in leads]}"


# ── #17 i18n：前端分批数必须=后端单次上限（两边失同步就会回到「静默拉黑」）──────
def test_i18n_frontend_batches_match_backend_cap() -> None:
    import re
    api_src = (_ROOT / "poc_pharma/dashboard_api.py").read_text(encoding="utf-8")
    m = re.search(r"translate_batch\(\[str\(x\) for x in texts\[:(\d+)\]\]", api_src)
    assert m, "后端翻译上限的写法变了，锁需要同步"
    cap = m.group(1)
    fe = (_ROOT / "frontend/src/i18n.ts").read_text(encoding="utf-8")
    # 三语改造后分批循环变量 all→texts,分批行为不变——锁改按 ".slice(i, i + cap)" 匹配
    assert f"i += {cap}" in fe and f".slice(i, i + {cap})" in fe, \
        f"前端没按后端上限 {cap} 分批——第 {int(cap) + 1} 条起会被当「译失败」永久拉黑"


# ── #10 回执：覆盖率必须进 last_result（前端才有得显示）────────────────────
async def test_selftest_last_result_carries_coverage(monkeypatch) -> None:
    from poc_pharma.shared import kb_self_test as st

    class _Row(dict):
        def __getitem__(self, k):
            return dict.__getitem__(self, k)

    class _Conn:
        async def fetchrow(self, sql, *a):
            return _Row(scope="s", n_questions=200, top_k=3, recall=1.0, mrr=1.0,
                        created_at=None,
                        detail_json=json.dumps({"misses": [], "hit": 200,
                                                "sources_total": 200, "sources_covered": 50}))

    @contextlib.asynccontextmanager
    async def _conn():
        yield _Conn()
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", _conn)
    r = await st.last_result(1)
    assert r["sources_total"] == 200 and r["sources_covered"] == 50, \
        "覆盖率没进回执——「200 题全中」又能冒充「全库测过」了"
