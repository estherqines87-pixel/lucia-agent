# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么
"""「这单再让 5 个点」剧本锁——中 / 英各一条完整剧本 + 一条「没批过直接要折扣」。

剧本（替身模型 + 真工具链）：出报价单 → 要再让 5 个点（对话中枢分拣直接派 Aria）→ 建审批单 → 老板批准 →
批准后自动续办（approval_gate.resume_after_approval 原句重发给 Aria）→ Aria 带折扣重新出一张报价单（真 quotation_gen：
特批闸 → 毛利闸〔折后仍高于出厂价〕→ 额度闸 → 真 PDF 生成器）→ 原会话拿得到这一轮（chat_inbox 待并入 + 前端合并函数 node 真跑）。
中文：用户原话带「特批」→ Aria 入口风控拦下建单（任务句＝原话）；英文：原话没有风控词 → Aria 调工具 → 工具自己建单
（任务句＝工具拼的英文结构化句，带 Special approval → 续办重发时入口风控拦下、先核销）。两条路殊途同归。
库 / 缓存库 / 模型 / 台账 / 文件留存一律替身；同事入口（service_base /ask）这里只做与本批有关的几件：
登记本轮原话（approval_turn_note.begin / doc_lang.note_turn）、续办轮入口只读认出已批单（approval_turn_note.prime）。
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from poc_pharma.agents.sales.capabilities import quotation_gen
from poc_pharma.agents.sales.capabilities import special_discount as _sd_mod
from poc_pharma.shared import approval_gate as ag
from poc_pharma.shared import approval_turn_note as atn
from poc_pharma.shared import chat_inbox as ci
from poc_pharma.shared import doc_lang, rbac, turn_lang
from poc_pharma.shared import hub_transcript as ht
from poc_pharma.shared import operator_context as oc
from poc_pharma.shared import quota_policy as qp
from poc_pharma.shared.kb_tool import current_chat_id
from poc_pharma.tests.unit import _quota_fakedb as qfk

ROOT = Path(__file__).resolve().parents[3]
CONV = "c55"
CHAT = f"dash:1:3:{CONV}"
LI = {"user_id": 3, "enterprise_id": 1, "role": "sales", "account": "13800000003"}
ROLE_OF = {"web:1": "boss", "web:3": "sales"}
_CJK = re.compile(r"[㐀-鿿]")


class _Redis:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}

    async def get(self, k: str) -> Any:
        return self.kv.get(k)

    async def set(self, k: str, v: Any, ex: Any = None, nx: bool = False) -> bool:
        self.kv[k] = v
        return True

    async def delete(self, *ks: str) -> int:
        return sum(1 for k in ks if self.kv.pop(k, None) is not None)


class _Model:
    """替身模型：按顺序吐预先写好的回包；每次请求冻结一份请求体（看本轮说明 / 工具结果）。"""

    def __init__(self) -> None:
        self.script: list[Any] = []
        self.calls: list[dict[str, Any]] = []
        self.messages = self

    async def create(self, **kw: Any) -> Any:
        self.calls.append(json.loads(json.dumps(kw, ensure_ascii=False, default=lambda o: getattr(o, "__dict__", str(o)))))
        assert self.script, "替身模型被多调了一次"
        return self.script.pop(0)


def _tool(name: str, **inp: Any) -> Any:
    return SimpleNamespace(stop_reason="tool_use", usage=None, model="m",
                           content=[SimpleNamespace(type="tool_use", id=f"tu{len(inp)}", name=name, input=inp)])


def _text(t: str) -> Any:
    return SimpleNamespace(stop_reason="end_turn", usage=None, model="m", content=[SimpleNamespace(type="text", text=t)])


@pytest.fixture(autouse=True)
def _clean_turn():
    toks = (atn._NOTE.set(None), atn._TURN_TEXT.set(""), doc_lang._TURN.set(("", "")),
            turn_lang._LANG.set(None), turn_lang._SURE.set(False))
    used_tok = _sd_mod._USED.set(frozenset()) if hasattr(_sd_mod, "_USED") else None   # 本轮「已出过折扣单」的进程内记录
    doc_lang._RECENT.clear()
    yield
    if used_tok is not None:
        _sd_mod._USED.reset(used_tok)
    atn._NOTE.reset(toks[0])
    atn._TURN_TEXT.reset(toks[1])
    doc_lang._TURN.reset(toks[2])
    turn_lang._LANG.reset(toks[3])
    turn_lang._SURE.reset(toks[4])
    doc_lang._RECENT.clear()


@pytest.fixture
def stage(monkeypatch, tmp_path):
    """审批 / 额度内存库真跑；报价查库换替身（纸巾 100 元出厂 60·矿泉水 50 元出厂 40：再让 5% 仍高于出厂价）；PDF 真生成。"""
    db, _sink, _r = qfk.install(monkeypatch)
    db.add_user(1, 1, "13900000001", "老王", role="boss", open_id="ou_boss")
    db.add_user(3, 1, "13800000003", "李伟", open_id="ou_li")
    monkeypatch.setattr(rbac, "role_of", lambda k: ROLE_OF.get(k, "default"))
    monkeypatch.setattr(rbac, "name_of", lambda k: "")
    monkeypatch.setenv("APPROVAL_GATE", "1")
    for k in ("FF_CHAT_MEMORY", "FF_CONVO_ARCHIVE", "FF_MEMORY_CONTEXT", "FF_MEMORY_ROUTER", "FF_SEMCACHE",
              "FF_AUTO_MEMORY", "FF_CLOCK_CONTEXT", "FF_HANDOFF_CONTEXT", "FF_CONVO_CONTINUITY",
              "FF_COLLEAGUE_HABITS", "FF_THINKING"):
        monkeypatch.setenv(k, "0")
    for k in ("TYPESAFE_API_KEY", "SOUL_REMOTE_URL", "PROMPT_TURN_TAIL", "PRICE_CURRENCY", "PRICE_TAX_RATE"):
        monkeypatch.delenv(k, raising=False)
    from poc_pharma.shared import runtime_flags
    runtime_flags._CACHE.clear()
    runtime_flags._ECACHE.clear()
    redis = _Redis()

    async def _r() -> _Redis:
        return redis
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _r)
    monkeypatch.setattr("poc_pharma.agents.sales.agent.query_product",
                        AsyncMock(return_value={"needs_clarification": False}))
    cust = {"customer_id": "C1", "customer_name": "Sample Trading Sdn Bhd", "tier": "A"}
    monkeypatch.setattr(quotation_gen, "fetch_customer_by_id", AsyncMock(side_effect=lambda cid, *a, **k: cust if cid == "C1" else None))
    prods = {"P1": ("Facial Tissue", 100.0, 60.0), "P2": ("Mineral Water", 50.0, 40.0)}

    async def _prod(pid: str, *a: Any, **k: Any) -> dict | None:
        p = prods.get(pid)
        return {"product_id": pid, "product_name": p[0], "spec": "carton"} if p else None

    async def _price(pid: str, cid: Any = None) -> dict:
        return {"product_id": pid, "applicable_price": prods[pid][1], "factory_price": prods[pid][2]}

    async def _line(product: dict, info: dict, qty: int, cid: Any) -> dict:
        return {"unit_price": info["applicable_price"], "unit": "", "tier_note": "", "notes": []}
    monkeypatch.setattr(quotation_gen, "fetch_product_by_id", _prod)
    monkeypatch.setattr(quotation_gen, "lookup_price", _price)
    monkeypatch.setattr(quotation_gen, "resolve_line", _line)
    monkeypatch.setattr(quotation_gen, "company_display_name", AsyncMock(return_value="Model Mart"))
    monkeypatch.setattr("poc_pharma.shared.output_files.writable_output_dir", lambda: tmp_path)
    monkeypatch.setattr(quotation_gen, "_writable_output_dir", lambda: tmp_path)
    from poc_pharma.generators import pdf_quotation as pq
    stories: list[tuple[str, list[str]]] = []
    real_pdf = pq.generate_quotation_pdf

    def _pdf(data: dict[str, Any], path: Path) -> Path:
        got: list[Any] = []
        real_doc = pq.SimpleDocTemplate

        class _Cap(real_doc):  # type: ignore[misc,valid-type]
            def build(self, flowables: list[Any], *a: Any, **k: Any) -> Any:
                got.extend(flowables)
                return super().build(flowables, *a, **k)
        pq.SimpleDocTemplate = _Cap
        try:
            out = real_pdf(data, path)
        finally:
            pq.SimpleDocTemplate = real_doc
        stories.append((str(path), [re.sub(r"<[^>]+>", "", getattr(f, "text", "")) for f in got if hasattr(f, "text")]))
        return out
    monkeypatch.setattr(quotation_gen, "generate_quotation_pdf", _pdf)
    from poc_pharma.agents.sales.capabilities import quotation_to_bitable
    ledger = AsyncMock()
    monkeypatch.setattr(quotation_to_bitable, "record_quotation_to_bitable", ledger)
    from cryptography.fernet import Fernet
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())   # 待并入条目加密存（测试时现生成的钥匙）
    from poc_pharma.shared import field_crypto
    field_crypto._reset_for_test()
    ci.use_memory()
    monkeypatch.setattr(ht, "_backend", ht.MemBackend())
    from poc_pharma.shared import upload_vault

    async def _keep(user: dict[str, Any], name: str, mime: str, raw: bytes, conv: str) -> dict[str, Any]:
        return {"id": "f" * 32, "name": name, "mime": mime, "size": len(raw), "days": 90}
    monkeypatch.setattr(upload_vault, "store_output", _keep)
    model = _Model()
    yield {"db": db, "model": model, "stories": stories, "ledger": ledger, "redis": redis}
    ci.use_postgres()
    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    field_crypto._reset_for_test()
    for c in (qp._CACHE, qp._USERS, qp._IDS):
        c.clear()
    qp._VER.update(ver=None, checked=0.0, loaded=0.0)


def _aria(model: _Model) -> Any:
    from poc_pharma.agents.sales.agent import PharmaSalesAgent
    return PharmaSalesAgent(model)


async def _turn(model: _Model, message: str, *, uid: int = 3) -> tuple[str, list[str]]:
    """一个请求 = 一个独立上下文（同事入口 /ask 的几件事）；返回 (回复, 这一轮生成的 PDF 路径)。"""
    async def _run() -> tuple[str, list[str]]:
        current_chat_id.set(CHAT)
        oc.current_operator.set("")
        oc.current_web_uid.set(str(uid))
        atn.begin(message)
        doc_lang.note_turn(message, None, CHAT)
        await atn.prime("sales", CHAT, message)
        agent = _aria(model)
        reply = await agent.ask(message, session_id=CHAT)
        return reply, agent.take_last_pdf_paths()
    return await asyncio.create_task(_run())


def _wire_resume(monkeypatch, model: _Model) -> list[dict[str, Any]]:
    """批准后续办：原句以经办人身份重发给 Aria（替身 /ask：真 Aria、真工具链），产出的 PDF 随回包带回（base64）。"""
    sent: list[dict[str, Any]] = []

    async def _ask(url: str, message: str, chat_id: str, operator: str = "", web_uid: str = "") -> tuple[str, list[Any]]:
        assert url.endswith("sales:8000/ask") or "sales" in url, url
        sent.append({"message": message, "chat_id": chat_id, "web_uid": web_uid})
        reply, pdfs = await _turn(model, message, uid=int(web_uid or 0))
        atts = [{"name": Path(p).name, "mime": "application/pdf", "b64": base64.b64encode(Path(p).read_bytes()).decode()}
                for p in pdfs]
        return reply, atts

    async def _none(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(ag, "_ask_agent", _ask)
    monkeypatch.setattr(ag, "_worklog_resume", _none)
    return sent


def _approve(db: Any, t: int) -> dict[str, Any]:
    db.tickets[t].update(status="APPROVED", decided_by="老王", decided_at=datetime.now(UTC))
    return dict(db.tickets[t])


async def _route(msg: str, monkeypatch) -> list[dict[str, str]]:
    """对话中枢分拣：上一轮是 Aria 答的（中央实测就是这样），分拣员原来还是把它派给了 Iris。
    分拣模型被调一次就记一笔（抛错会被 _split_tasks 吞掉、退回粘性同事＝看不出来，所以只记不抛）。"""
    from poc_pharma import dashboard_api as da
    calls: list[Any] = []

    class _C:
        class messages:  # noqa: N801
            @staticmethod
            async def create(**kw: Any) -> Any:
                calls.append(kw)
                return SimpleNamespace(content=[SimpleNamespace(text='[{"agent":"client","task":"x"}]')], usage=None)
    monkeypatch.setattr(da, "_multi_client", lambda: _C())
    got = await da._split_tasks(msg, None, stick="sales")
    assert calls == [], "这一句不进分拣模型（替身分拣员会派给 Iris＝中央实测的错派）"
    return got


def _node_merge(items: list[dict[str, Any]], tmp: Path) -> dict[str, Any] | None:
    """把服务器给的待并入条目交给前端合并函数（node 真跑），看原会话里多了什么。没有 node → None。"""
    node = shutil.which("node")
    if not node:
        return None
    js = tmp / "merge.mjs"
    src = (ROOT / "frontend" / "src" / "chatInbox.ts").as_uri()
    js.write_text(
        f'import {{ mergeInbox }} from "{src}";\n'
        f'const convs = [{{ id: "{CONV}", title: "报价", agent: "team", updated: 1, msgs: [{{ role: "user", text: "x" }}] }}];\n'
        f"const inbox = {json.dumps(items, ensure_ascii=False)};\n"
        "const once = mergeInbox(convs, inbox, {}, Date.now());\n"
        "const twice = mergeInbox(once, inbox, {}, Date.now());\n"
        "console.log(JSON.stringify({ conv: once[0], same: twice === once }));\n", encoding="utf-8")
    run = subprocess.run([node, str(js)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr[-2000:]
    return json.loads(run.stdout.strip().splitlines()[-1])


# ══════════════ 中文剧本 ══════════════
async def test_中文剧本_出报价单_再让5个点_建单_批准_续办由Aria出折后新报价单_原会话拿得到(stage, monkeypatch, tmp_path):
    db, model = stage["db"], stage["model"]
    # ① 出报价单
    model.script = [_tool("generate_quotation", customer_id="C1", product_ids=["P1", "P2"], quantities=[200, 100]),
                    _text("报价单好了：合计 ¥25,000.00。")]
    reply1, pdf1 = await _turn(model, "给 Sample Trading 出报价单：纸巾 200 箱、矿泉水 100 箱")
    assert pdf1 and "¥25,000.00" in reply1 and not db.tickets
    # ② 要再让 5 个点：对话中枢分拣直接派 Aria（不进分拣模型）
    ask = "Sample Trading 这单再让 5 个点，特批一下"
    assert await _route(ask, monkeypatch) == [{"agent": "sales", "task": ask}]
    n_calls = len(model.calls)
    reply2, pdf2 = await _turn(model, ask)                     # Aria 入口风控（「特批」）拦下 → 建单，不进模型
    assert len(model.calls) == n_calls and not pdf2
    (t,) = list(db.tickets)
    assert db.tickets[t]["agent"] == "sales" and db.tickets[t]["task_text"] == ask
    assert f"已自动提交审批单 #{t}" in reply2
    # ③ 老板批准 → ④ 自动续办：原句重发给 Aria，入口核销 → 本轮带「审批已通过」→ Aria 带折扣重新出单
    sent = _wire_resume(monkeypatch, model)
    model.script = [_tool("generate_quotation", customer_id="C1", product_ids=["P1", "P2"], quantities=[200, 100],
                          special_discount_pct=5),
                    _text("已按审批单批准的特批折扣出了新报价单：原价合计 ¥25,000.00，特批折扣 -¥1,250.00，折后合计 ¥23,750.00。")]
    res = await ag.resume_after_approval(_approve(db, t))
    assert sent == [{"message": ask, "chat_id": CHAT, "web_uid": "3"}], "以经办人本人身份、原句重发给 Aria（不是 Iris）"
    assert res["state"] == "done" and res["resumed"] and db.tickets[t]["status"] == "CONSUMED"
    tail = json.dumps(model.calls[-2]["messages"][-1], ensure_ascii=False)
    assert f"【审批已通过】审批单 #{t} 已由老王批准" in tail, "续办那一轮 Aria 知道已经批了（E1）"
    tool_result = json.dumps(model.calls[-1]["messages"][-1], ensure_ascii=False)
    assert "special_discount_note" in tool_result and "折后合计 ¥23,750.00" in tool_result
    # 新报价单：每行原单价 + 合计处三行（毛利闸按折后价过·仍高于出厂价）
    path, story = stage["stories"][-1]
    assert "原价合计: ¥25,000.00" in story and "本单特批折扣 5%: -¥1,250.00" in story and "折后合计: ¥23,750.00" in story
    assert Path(path).read_bytes()[:4] == b"%PDF"
    assert stage["ledger"].await_args.kwargs["discount_pct"] == 5.0 and stage["ledger"].await_args.kwargs["approval_ticket"] == t
    assert len(db.tickets) == 1, "一张审批单办完：没有再起毛利单 / 额度单"
    # ⑤ 原会话拿得到这一轮（服务器待并入 → 前端合并）
    items = await ci.pull(LI)
    assert [i["id"] for i in items] == [f"apv{t}"] and items[0]["conv"] == CONV
    msg = items[0]["msg"]
    assert msg["agent"] == "aria" and msg["resume"] == {"t": t} and "折后合计 ¥23,750.00" in msg["text"]
    assert msg["atts"][0]["name"].startswith("报价单_SampleTradingSdnBhd_") and msg["atts"][0]["ref"]["id"] == "f" * 32
    merged = _node_merge(items, tmp_path)
    if merged is not None:
        assert merged["same"] and merged["conv"]["msgs"][-1]["sid"] == f"apv{t}"
        assert merged["conv"]["msgs"][-1]["resume"] == {"t": t} and merged["conv"]["msgs"][-1]["atts"][0]["ref"]["id"] == "f" * 32


# ══════════════ 英文剧本 ══════════════
async def test_英文剧本_工具自己建单_批准后续办出英文折后报价单_原会话拿得到(stage, monkeypatch, tmp_path):
    db, model = stage["db"], stage["model"]
    model.script = [_tool("generate_quotation", customer_id="C1", product_ids=["P1", "P2"], quantities=[200, 100]),
                    _text("Your quotation is ready: total ¥25,000.00.")]
    await _turn(model, "Make a quote for Sample Trading Sdn Bhd: 200 cartons of facial tissue and 100 cartons of mineral water")
    ask = "Sample Trading wants another 5% off this order. Please approve it as a special case"
    assert await _route(ask, monkeypatch) == [{"agent": "sales", "task": ask}]
    # 原话没有风控词（本机没配智能判断）→ Aria 调工具带折扣 → 工具自己建单、不出单
    model.script = [_tool("generate_quotation", customer_id="C1", product_ids=["P1", "P2"], quantities=[200, 100],
                          special_discount_pct=5),
                    _text("This needs the owner's approval first — I've submitted it and will continue once approved.")]
    n_pdf = len(stage["stories"])
    await _turn(model, ask)
    assert len(stage["stories"]) == n_pdf, "没批过：不出单"
    (t,) = list(db.tickets)
    task = db.tickets[t]["task_text"]
    assert task.startswith("[Quotation special discount] Special approval: quotation for customer Sample Trading Sdn Bhd (C1)")
    assert db.tickets[t]["agent"] == "sales" and "extra 5% off this quotation only" in task
    tool_result = json.dumps(model.calls[-1]["messages"][-1], ensure_ascii=False)
    assert f"I've submitted approval #{t}" in tool_result
    # 批准 → 续办：重发的是工具拼的那句（带 Special approval → 入口风控拦下、先核销）→ Aria 再带同一个折扣出单
    sent = _wire_resume(monkeypatch, model)
    model.script = [_tool("generate_quotation", customer_id="C1", product_ids=["P1", "P2"], quantities=[200, 100],
                          special_discount_pct=5),
                    _text("Done — new quotation with the approved 5% special discount: total after discount ¥23,750.00.")]
    res = await ag.resume_after_approval(_approve(db, t))
    assert sent[0]["message"] == task and res["state"] == "done" and db.tickets[t]["status"] == "CONSUMED"
    tail = json.dumps(model.calls[-2]["messages"][-1], ensure_ascii=False)
    assert f"[Approval granted] Approval #{t} has been approved by" in tail
    path, story = stage["stories"][-1]
    blob = "\n".join(story)
    for ln in ("Original total: ¥25,000.00", "Special discount (5%): -¥1,250.00", "Total after discount: ¥23,750.00"):
        assert ln in blob
    assert not _CJK.search(blob.replace("老王", "")), "英文报价单（数据不带汉字时）一个汉字都没有"
    assert Path(path).name.startswith("Quotation_SampleTradingSdnBhd_")
    items = await ci.pull(LI)
    assert items and items[0]["msg"]["resume"] == {"t": t} and items[0]["msg"]["text"].startswith("Done")
    merged = _node_merge(items, tmp_path)
    if merged is not None:
        assert merged["conv"]["msgs"][-1]["sid"] == f"apv{t}"


# ══════════════ 没批过直接要折扣 ══════════════
async def test_没批过直接要折扣_不出单_建审批单_回单号(stage):
    db, model = stage["db"], stage["model"]
    ask = "Sample Trading 这单再让 5 个点"                     # 没有风控词：入口不拦 → 工具层判
    model.script = [_tool("generate_quotation", customer_id="C1", product_ids=["P1", "P2"], quantities=[200, 100],
                          special_discount_pct=5),
                    _text("这一单再让 5% 需要老板审批，我已经提交了。")]
    reply, pdfs = await _turn(model, ask)
    assert not pdfs and not stage["stories"], "不出单"
    (t,) = list(db.tickets)
    assert db.tickets[t]["status"] == "PENDING" and db.tickets[t]["agent"] == "sales"
    assert db.tickets[t]["task_text"].startswith("【报价单特批折扣】给客户 C1（Sample Trading Sdn Bhd）出报价单：")
    tool_result = json.dumps(model.calls[-1]["messages"][-1], ensure_ascii=False)
    assert f"已提交审批单 #{t}" in tool_result and "needs_approval" in tool_result
    assert "23,750" not in tool_result and "23750" not in tool_result, "没批之前不给折后价（模型无从照抄）"
    stage["ledger"].assert_not_awaited()
    assert await ci.pull(LI) == [], "没续办：原会话里不追加任何东西"
