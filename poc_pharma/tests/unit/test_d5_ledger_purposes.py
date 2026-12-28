"""D5-1 / D5-2 积分明细用途。

D5-1（A）：积分明细单列两个新用途——「AI 工具接入」（员工自己的 AI 工具经 /mcp）与「AI 买家前台」（外部买家的 AI 助手）。
  锁：本地登记表与网关白名单同名同字；员工 MCP 的会话号带 `.mcp` 尾巴（开放接口调用方造不出）→ 记账代号 / 用途头都换成
  mcp_tools，开放接口会话一字不变；买家前台会话记账代号与用途头是 agent_storefront，其它对外会话照旧 concierge、不带头；
  扣多少、扣谁不变；都不进免改写名单；发布前核对要网关先认这两个用途。之前写进账本的老备注「dispatch 服务 / i18n 服务
  / memory 服务」读出来时换成中文；充值行的备注绝不改；「按 AI 同事 / 用途」一栏不在花名表的不再回英文代号。
"""
from __future__ import annotations

import asyncio
import inspect
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from poc_pharma.shared import open_api_keys as ok
from poc_pharma.shared import points, usage_tracker
from poc_pharma.shared.kb_tool import current_chat_id
from poc_pharma.shared.operator_context import current_operator

KID = "abcdefghijkm"
API_CHAT = f"dash:7:2:sys:api{KID}xmain"
MCP_CHAT = f"dash:7:2:sys:api{KID}xmain.mcp"


def _resp(in_t: int = 100, out_t: int = 50) -> Any:
    return SimpleNamespace(model="claude-opus-4-8", usage=SimpleNamespace(input_tokens=in_t, output_tokens=out_t,
                                                                          cache_read_input_tokens=0))


def test_会话号尾巴_两处同字_开放接口调用方造不出() -> None:
    assert ok.MCP_CHAT_TAIL == usage_tracker._MCP_CHAT_TAIL == ".mcp"
    assert ok.chat_id_for(7, 2, KID, "main") == API_CHAT                      # 不带 via：与原来逐字相同
    assert ok.chat_id_for(7, 2, KID, "main", via="mcp") == MCP_CHAT
    assert ok.chat_id_for(7, 2, KID, "main", via="other") == API_CHAT         # 只认 mcp
    for forged in ("main.mcp", "x.mcp", ".mcp", "a:b.mcp", "mcp"):
        assert not ok.chat_id_for(7, 2, KID, forged).endswith(ok.MCP_CHAT_TAIL), forged
    assert ok.key_of_chat(MCP_CHAT) == (7, KID) == ok.key_of_chat(API_CHAT)   # 按钥匙记「约用积分」照旧认得出
    assert ":sys:api" in MCP_CHAT                                             # 其它地方认接口会话的写法不受影响


def test_员工MCP入口_上下文带via_开放接口不带() -> None:
    from poc_pharma import mcp_server, open_api
    assert '"via": "mcp"' in inspect.getsource(mcp_server.mcp_endpoint)
    ctx = {"eid": 7, "user": {"user_id": 2}, "key_id": KID}
    assert open_api._chat(ctx, "n-1") == f"dash:7:2:sys:api{KID}xn1"
    assert open_api._chat({**ctx, "via": "mcp"}, "n-1") == f"dash:7:2:sys:api{KID}xn1.mcp"


@pytest.mark.parametrize(("chat", "want"), [(MCP_CHAT, "mcp_tools"), (API_CHAT, "open_api")])
async def test_记账代号按会话分_扣多少扣谁不变(monkeypatch: pytest.MonkeyPatch, chat: str, want: str) -> None:
    got: dict[str, Any] = {}
    seen: list[Any] = []

    async def _persist(operator: str, agent: str, in_t: int, out_t: int, cache_r: int, pts: int = 0,
                       cost_micro: int = 0, model: str = "", **kw: Any) -> None:
        got.update(operator=operator, agent=agent, pts=pts, ent=kw.get("ent_fallback"), bg=usage_tracker._bg_now())

    async def _add(c: str, p: float) -> None:
        seen.append((c, p))
    monkeypatch.setattr(usage_tracker, "_persist", _persist)
    monkeypatch.setattr(ok, "add_points", _add)
    t1, t2 = current_operator.set("ou_someone"), current_chat_id.set(chat)
    try:
        usage_tracker.record(_resp(), "orchestrator")
        for _ in range(3):
            await asyncio.sleep(0)
    finally:
        current_operator.reset(t1)
        current_chat_id.reset(t2)
    assert got["agent"] == want
    assert got["operator"] == "" and got["ent"] == 7 and got["bg"] is True        # 归户口径与开放接口同一套
    assert got["pts"] == points.points_for_usage("claude-opus-4-8", 100, 50, 0)   # 扣多少一分不变
    assert seen and seen[0][0] == chat


def test_不是接口会话_用途为空_记账代号不动() -> None:
    for chat in ("dash:7:2:c123", "dash:7:sys", "dash:7:2:sys:trg5", "", "agentsf:7:abc", "dash:7:2:c1.mcp"):
        t = current_chat_id.set(chat)
        try:
            assert usage_tracker.api_purpose() == "", chat
        finally:
            current_chat_id.reset(t)


def test_客户机经网关_用途头按会话分_其余逐字节不变() -> None:
    from poc_pharma.shared import llm_client
    inner = SimpleNamespace(_client=SimpleNamespace(default_headers={"User-Agent": "x"}))
    inner_tr = SimpleNamespace(_client=SimpleNamespace(default_headers={"X-QK-Purpose": "translate"}))
    kw = {"model": "m", "messages": []}
    for chat, want in ((MCP_CHAT, "mcp_tools"), (API_CHAT, "open_api")):
        t = current_chat_id.set(chat)
        try:
            assert llm_client._purpose(inner, dict(kw))["extra_headers"] == {"X-QK-Purpose": want}
            assert llm_client._purpose(inner_tr, dict(kw)) == kw                 # 客户端已带用途头：不动
        finally:
            current_chat_id.reset(t)
    t = current_chat_id.set("dash:7:2:c1")
    try:
        same = dict(kw)
        assert llm_client._purpose(inner, same) is same                           # 普通会话：原对象原样
    finally:
        current_chat_id.reset(t)


# ═══ D5-1 AI 买家前台 ═══
class _Client:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.messages = self

    async def create(self, **kw: Any) -> Any:
        self.calls.append(kw)
        return SimpleNamespace(stop_reason="end_turn", model="m", usage=None,
                               content=[SimpleNamespace(type="text", text="你好")])


async def _ask_once(monkeypatch: pytest.MonkeyPatch, session_id: str) -> tuple[_Client, list[str]]:
    from poc_pharma.agents.concierge import agent as ca
    logged: list[str] = []

    async def _none(*a: Any, **k: Any) -> Any:
        return None

    async def _hist(*a: Any, **k: Any) -> list[Any]:
        return []

    async def _tools() -> list[dict[str, Any]]:
        return list(ca.CONCIERGE_TOOLS)

    async def _charge(resp: Any) -> int:
        return 0
    monkeypatch.setattr(ca.chat_memory, "get_history", _hist)
    monkeypatch.setattr(ca.chat_memory, "append", _none)
    monkeypatch.setattr(ca.memory_context, "prime", _none)
    monkeypatch.setattr(ca, "external_tools", _tools)
    monkeypatch.setattr(ca, "log_cache_usage", lambda resp, agent: logged.append(agent))
    monkeypatch.setattr(ca, "cached_system", lambda *a, **k: "sys")
    monkeypatch.setattr(ca, "effective_model", lambda m: "m")
    from poc_pharma.shared import agent_storefront, kefu_budget
    from poc_pharma.shared import memory_router as mr
    monkeypatch.setattr(mr, "prime", _none)
    monkeypatch.setattr(agent_storefront, "charge_response", _charge)
    monkeypatch.setattr(kefu_budget, "charge_response", _charge)
    a = ca.PharmaConciergeAgent.__new__(ca.PharmaConciergeAgent)
    c = _Client()
    a.client, a.model, a.system_prompt = c, "m", "p"
    out = await a._ask_once("请问营业时间？", session_id)
    assert "你好" in out
    return c, logged


async def test_买家前台会话_记账代号与用途头单列(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.concierge import agent as ca
    c, logged = await _ask_once(monkeypatch, ca.STOREFRONT_PREFIX + "7:abc")
    assert logged == ["agent_storefront"] == [ca.STOREFRONT_USAGE]
    assert c.calls[0]["extra_headers"] == {"X-QK-Purpose": "agent_storefront"}


async def test_其它对外会话_照旧记Ann_不带用途头(monkeypatch: pytest.MonkeyPatch) -> None:
    c, logged = await _ask_once(monkeypatch, "web:visitor-1")
    assert logged == ["concierge"]
    assert "extra_headers" not in c.calls[0]


# ═══ D5-2 老备注读出来是中文 ═══
def test_老备注换中文_别的备注一字不动() -> None:
    d = usage_tracker.display_note
    assert d("dispatch 服务") == "对话中枢拆分与汇总"
    assert d("i18n 服务") == "翻译" and d("memory 服务") == "记忆整理" and d("squeeze 服务") == "长对话整理"
    assert d("sales 服务") == "Aria·销售 服务"                 # 六位同事的代号 → 花名
    assert d("compat_retry 服务") == "AI 同事服务"              # 不在册的英文代号：绝不原样上屏
    for keep in ("Aria·销售 服务", "AI 同事服务", "知识库整理", "服务方充值", "admin", "LUCIA2026", "dispatch",
                 "Dispatch 服务", "", "在线充值", "boss@x.test 服务"):
        assert d(keep) == keep, keep
    assert d(None) == ""


def test_按用途显示名_不回英文代号() -> None:
    a = usage_tracker.agent_display
    assert a("sales") == "Aria·Aria" and a("concierge") == "Ann"          # 花名表原样
    assert a("dispatch") == "对话中枢拆分与汇总" and a("i18n") == "翻译" and a("memory") == "记忆整理"
    assert a("mcp_tools") == "AI 工具接入" and a("agent_storefront") == "AI 买家前台"
    assert a("compat_retry") == "其他" and a("") == "其他" and a(None) == "其他"
    for code in usage_tracker._NOTE_AGENT_CN:
        assert not re.search(r"\b[a-z][a-z_]{2,}", a(code)), code
    assert "agent_display(r[\"agent\"])" in inspect.getsource(usage_tracker.member_agent_usage)


class _Conn:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    async def execute(self, *a: Any, **k: Any) -> None:
        return None

    async def fetch(self, *a: Any, **k: Any) -> list[dict[str, Any]]:
        return self.rows


async def test_积分明细读出口_扣分行老备注换中文_充值行不动(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.db.db_client as db_client
    ts = datetime(2026, 11, 1, tzinfo=UTC)
    rows = [
        {"delta": -3, "reason": "usage_deduct", "balance_after": 97, "ts": ts, "note": "dispatch 服务"},
        {"delta": -1, "reason": "gateway_usage", "balance_after": 96, "ts": ts, "note": "i18n 服务"},
        {"delta": -2, "reason": "usage_deduct_bg", "balance_after": 94, "ts": ts, "note": "memory 服务"},
        {"delta": -2, "reason": "usage_deduct", "balance_after": 92, "ts": ts, "note": "Aria·销售 服务"},
        {"delta": 500, "reason": "recharge", "balance_after": 592, "ts": ts, "note": "dispatch 服务"},
        {"delta": -5, "reason": "compute_render", "balance_after": 587, "ts": ts, "note": "视频出片"},
    ]

    @asynccontextmanager
    async def fake() -> Any:
        yield _Conn(rows)
    monkeypatch.setattr(db_client, "get_connection", fake)
    out = await points.recent_ledger(7)
    assert [x["note"] for x in out] == ["对话中枢拆分与汇总", "翻译", "记忆整理", "Aria·销售 服务", "dispatch 服务", ""]
    assert [x["reason"] for x in out][:3] == ["AI 用量"] * 3
    for x in out[:4]:
        assert not re.search(r"\b[a-z][a-z_]{2,}", x["note"]), x
