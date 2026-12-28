"""员工自己的 AI 工具接入用的远程 MCP 入口。

锁住：① 个人接入令牌：明文只显示一次、库里只存哈希、建要再验身、只能管自己的、每人最多 5 个；② 认令牌：没带 / 不对 401（带 WWW-Authenticate）、
开关关 403、账号停用即拒、紧急锁定 423；③ 协议：initialize 协商版本、tools/list 五个工具、通知 202、未知方法 -32601、GET 405、Origin 不同源 403；
④ 工具按本人权限走开放接口同一套函数、会话是系统会话、起草走「先出方案」开关（只读）、业务全景只认老板经理、我的待办不带单子正文；
⑤ 价格红线 / 注入 / 积分 / 留痕（不记原文）/ 上限 429；⑥ 文案不出现具体产品名与厂商名；出厂关。"""
from __future__ import annotations

import inspect
import json
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from poc_pharma import mcp_server, open_api
from poc_pharma.shared import mcp_tokens as mt
from poc_pharma.shared import open_api_keys as ok
from poc_pharma.tests.unit._c5_fakes import ACCOUNTS, setup_c5
from poc_pharma.tests.unit._stable import stable

SALES = ACCOUNTS[2]
MGR = ACCOUNTS[4]


@pytest.fixture()
def c5(monkeypatch: pytest.MonkeyPatch) -> Any:
    st = setup_c5(monkeypatch)
    st["tokens"] = mt.use_memory()
    st["mcp_flag"] = True
    st["tasks"] = []
    st["points_ok"] = True
    st["can"] = set()
    monkeypatch.setattr(mt, "flag_on", lambda eid: bool(st["mcp_flag"]))

    async def _run_task(url: str, text: str, operator: str, chat_id: str, content: Any = None,
                        web_uid: str = "", plan_only: bool = False) -> dict[str, Any]:
        st["tasks"].append({"text": text, "chat_id": chat_id, "web_uid": web_uid, "plan_only": plan_only})
        return {"ok": True, "reply": st.get("reply", "办好了"), "attachments": []}

    async def _points_ok(user: dict[str, Any]) -> bool:
        return bool(st["points_ok"])

    async def _names() -> Any:
        return {"处方药甲"}

    async def _noop(*a: Any, **k: Any) -> None:
        return None

    async def _can(user: dict[str, Any], tool: str) -> bool:
        return tool not in st["can"]

    from poc_pharma import dashboard_api, sys_actions_api
    from poc_pharma.shared import alert_notify, compute_guard, kb_tool, taint
    monkeypatch.setattr(dashboard_api, "_run_task", _run_task)
    monkeypatch.setattr(dashboard_api, "_points_ok", _points_ok)
    monkeypatch.setattr(compute_guard, "restricted_names", _names)
    monkeypatch.setattr(kb_tool, "_rx_product_names", _names)
    monkeypatch.setattr(taint, "mark_tainted", _noop)
    monkeypatch.setattr(sys_actions_api, "note_client_cards", _noop)
    monkeypatch.setattr(alert_notify, "alert", _noop)
    monkeypatch.setattr(open_api, "can_use", _can)
    app = FastAPI()
    app.router.routes.extend(mcp_server.router.routes)
    st["client"] = TestClient(app)
    return st


async def _tok(user: dict[str, Any] = SALES) -> str:
    return str((await mt.create(user, name="我的 AI 工具"))["token"])


def _rpc(c: Any, tok: str, method: str, params: dict | None = None, id_: Any = 1, headers: dict | None = None) -> Any:
    body: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if id_ is not None:
        body["id"] = id_
    return c.post("/mcp", json=body, headers={"Authorization": f"Bearer {tok}", **(headers or {})})


def _call(c: Any, tok: str, name: str, args: dict | None = None) -> dict[str, Any]:
    r = _rpc(c, tok, "tools/call", {"name": name, "arguments": args or {}})
    assert r.status_code == 200, r.text
    return r.json()["result"]


async def test_令牌_明文只显示一次_只存哈希_每人最多5个_只能管自己的(c5: Any) -> None:
    out = await mt.create(SALES, name="笔记本上的工具")
    tid, secret = mt.parse(out["token"])  # type: ignore[misc]
    row = c5["tokens"].rows[tid]
    assert row["secret_hash"] == ok.hash_secret(secret) and secret not in repr(row) and secret not in repr(out["item"])
    for i in range(mt.MAX_PER_USER - 1):
        await mt.create(SALES, name=f"t{i}")
    with pytest.raises(mt.TokenError) as e:
        await mt.create(SALES, name="多一个")
    assert e.value.status == 409
    with pytest.raises(mt.TokenError) as e2:
        await mt.revoke(MGR, tid)                       # 别人的令牌：当没有
    assert e2.value.status == 404
    assert len(await mt.list_mine(MGR)) == 0 and len(await mt.list_mine(SALES)) == mt.MAX_PER_USER
    assert (await mt.revoke(SALES, tid))["state"] == "revoked"


def test_建令牌要再验身_作废不用_列表要登录() -> None:
    assert "Depends(_user_stepup)" in inspect.getsource(mcp_server.my_mcp_token_create)
    assert "Depends(current_user)" in inspect.getsource(mcp_server.my_mcp_token_revoke)
    assert "Depends(current_user)" in inspect.getsource(mcp_server.my_mcp_tokens)


async def test_开关关_不能建也不认_出厂关(c5: Any) -> None:
    tok = await _tok()
    c5["mcp_flag"] = False
    r = _rpc(c5["client"], tok, "tools/list")
    assert r.status_code == 403
    with pytest.raises(mt.TokenError):
        await mt.create(SALES, name="x")
    from poc_pharma.shared import runtime_flags
    assert "FF_MCP_SERVER" in runtime_flags.TOGGLEABLE and "FF_MCP_SERVER" not in runtime_flags._DEFAULT_ON
    from poc_pharma import sys_actions_api as sa
    assert sa.FLAG_NAMES["AI 工具接入"] == "FF_MCP_SERVER"


async def test_没带_不对_401带认证提示_停用即拒_锁定423(c5: Any) -> None:
    c = c5["client"]
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401 and r.headers["WWW-Authenticate"].startswith("Bearer")
    assert _rpc(c, "lpt_aaaaaaaaaaaa_" + "B" * 40, "tools/list").status_code == 401
    tok = await _tok()
    c5["disabled"].add(2)
    assert _rpc(c, tok, "tools/list").status_code == 403
    c5["disabled"].clear()
    c5["locked"] = True
    assert _rpc(c, tok, "tools/list").status_code == 423


async def test_协议_初始化_工具列表_通知_未知方法_GET405_Origin(c5: Any) -> None:
    c = c5["client"]
    tok = await _tok()
    init = _rpc(c, tok, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "x"}}).json()
    assert init["result"]["protocolVersion"] == "2025-03-26" and "tools" in init["result"]["capabilities"]
    assert _rpc(c, tok, "initialize", {"protocolVersion": "1999-01-01"}).json()["result"]["protocolVersion"] == mcp_server.PROTOCOLS[0]
    assert _rpc(c, tok, "notifications/initialized", id_=None).status_code == 202
    tools = _rpc(c, tok, "tools/list").json()["result"]["tools"]
    assert [t["name"] for t in tools] == ["ask_colleague", "search_knowledge", "my_todos", "business_view", "draft"]
    assert all(t["inputSchema"]["type"] == "object" for t in tools)
    assert _rpc(c, tok, "resources/list").json()["error"]["code"] == -32601
    assert _rpc(c, tok, "tools/call", {"name": "rm_rf"}).json()["error"]["code"] == -32602
    assert c.get("/mcp").status_code == 405
    assert _rpc(c, tok, "tools/list", headers={"Origin": "https://evil.example.com"}).status_code == 403


async def test_问AI同事_本人权限_系统会话_回复过价格红线_留痕不记原文(c5: Any) -> None:
    c5["reply"] = "处方药甲 零售价 ¥99，明天到货"
    tok = await _tok()
    tid = mt.parse(tok)[0]  # type: ignore[index]
    res = _call(c5["client"], tok, "ask_colleague", {"message": "查一下处方药甲", "conversation": "n-1"})
    t = c5["tasks"][-1]
    assert t["chat_id"] == f"dash:7:2:sys:api{tid}xn1.mcp" and t["web_uid"] == "2" and t["plan_only"] is False   # D5：员工 AI 工具接入的会话号带 .mcp 尾巴（积分明细单列）
    assert res["isError"] is False and "99" not in res["content"][0]["text"]
    rec = c5["mem"].calls[-1]
    assert rec["endpoint"] == "mcp.ask_colleague" and rec["key_id"] == tid and rec["billable"] is True
    assert "处方药甲" not in repr(c5["mem"].calls)


async def test_起草_走先出方案开关_只读(c5: Any) -> None:
    tok = await _tok()
    res = _call(c5["client"], tok, "draft", {"kind": "email", "instructions": "给客户 A 写催款邮件"})
    t = c5["tasks"][-1]
    assert t["plan_only"] is True and "只出草稿" in t["text"] and "请起草一封邮件" in t["text"]
    assert res["structuredContent"]["draft"] and "没有发送" in res["structuredContent"]["note"]


async def test_检索没权限_业务全景只认老板经理_积分用尽都报工具错(c5: Any) -> None:
    tok = await _tok()
    c5["can"].add("search_knowledge_base")
    r = _call(c5["client"], tok, "search_knowledge", {"query": "x"})
    assert r["isError"] and "权限" in r["content"][0]["text"]
    r2 = _call(c5["client"], tok, "business_view", {"kind": "customer", "name": "A"})
    assert r2["isError"] and "老板和经理" in r2["content"][0]["text"]
    c5["points_ok"] = False
    r3 = _call(c5["client"], tok, "ask_colleague", {"message": "x"})
    assert r3["isError"] and "积分" in r3["content"][0]["text"]


async def test_我的待办_按人过滤_不带单子正文(c5: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import approval_gate

    async def _list(status: Any = "PENDING", eid: Any = None) -> list[dict[str, Any]]:
        return [{"ticket_id": 1, "agent": "orchestrator", "reason": "大额", "task_text": "客户张三 手机 138…", "requester_uid": 2,
                 "assignee_uid": None, "created_at": "2026-11-16"},
                {"ticket_id": 2, "agent": "price_page", "reason": "改价", "task_text": "P001 改成 80", "requester_uid": 9,
                 "assignee_uid": 2, "created_at": "2026-11-16"},
                {"ticket_id": 3, "agent": "outbound", "reason": "对外发送", "task_text": "x", "requester_uid": 9,
                 "assignee_uid": 5, "created_at": "2026-11-16"}]
    monkeypatch.setattr(approval_gate, "list_requests", _list)
    tok = await _tok()
    s = _call(c5["client"], tok, "my_todos")["structuredContent"]
    assert [x["ticket_id"] for x in s["my_pending_requests"]] == [1] and [x["ticket_id"] for x in s["to_approve"]] == [2]
    assert "task_text" not in json.dumps(s) and "138" not in stable(s, ensure_ascii=False)


async def test_上限_429(c5: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_PER_MIN", "2")
    tok = await _tok()
    c = c5["client"]
    assert _rpc(c, tok, "tools/list").status_code == 200
    assert _rpc(c, tok, "ping").status_code == 200
    r = _rpc(c, tok, "tools/list")
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1


def test_文案只写支持MCP的AI工具_不出现具体产品名厂商名() -> None:
    txt = json.dumps(mcp_server.TOOLS, ensure_ascii=False) + mcp_server.INSTRUCTIONS + json.dumps(mt.MSG, ensure_ascii=False)
    txt += inspect.getsource(mcp_server) + inspect.getsource(mt)
    import re
    assert not re.search(r"(?i)claude|anthropic|openai|chatgpt|\bgpt|gemini|copilot|cursor|windsurf|cline|kimi|deepseek", txt)


def test_工具都走开放接口同一套函数() -> None:
    src = inspect.getsource(mcp_server.call_tool)
    for must in ("open_api.ask_once(", "open_api.kb_search(", "open_api.biz_state(", "plan_only=True"):
        assert must in src, must


def test_前端_个人资料里建令牌_开关两页对齐_文案有英马译文() -> None:
    from pathlib import Path
    src = Path(__file__).resolve().parents[3] / "frontend" / "src"
    m = (src / "McpTokens.tsx").read_text(encoding="utf-8")
    assert "withReauth" in m and "uiConfirm(" in m and "e?.status === 404" in m and "<LoadFail" in m
    import re
    assert not re.search(r"(?<![\w.])(prompt|confirm|alert)\(", m.replace("uiConfirm(", ""))
    assert "<McpTokens demo={demo} />" in (src / "ProfilePage.tsx").read_text(encoding="utf-8")
    assert '["FF_MCP_SERVER", "AI 工具接入",' in (src / "LiquidApp.tsx").read_text(encoding="utf-8")
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        assert 'toggleFlag("FF_MCP_SERVER")' in (src / f).read_text(encoding="utf-8")
    from poc_pharma.tests.unit.test_c5_open_api_frontend import _keys
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    from poc_pharma.shared import open_api_hooks
    miss = [x for x in [*mt.MSG.values(), *open_api_hooks.MSG.values(), "AI 工具接入", "员工建了 AI 工具接入令牌"]
            if x not in en or x not in ms]
    assert not miss, miss
