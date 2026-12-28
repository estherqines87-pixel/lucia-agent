"""对外客服不再单独收费、按积分扣。

原来开通对外客服要「付费 ¥10000 激活」（CONCIERGE_ACTIVATED / 服务方后台一键激活），还有月度许可证
（instance_gate.license_ok 的签名 license / 时间锁）；现在两道付费门都拆了，用了按积分扣。锁住：
① 没付费、没许可证的企业也能用（网页 /chat、海外公开通道 /channel/ask、对内 /ask 三个入口；付费门的代码与厂商端点删干净）；
② 每次使用扣积分：Ann 每次大模型回包都记账 + 进当日预算；自托管按本企业扣、对内面按会话归户；积分用尽 / 透支封顶 /
   每日预算 / 会话上限都在进大模型之前拦；投射客户机交中央网关（不拿本地幽灵钱包拦人）；
③ 停用 / 封禁 / 紧急锁定 / 内部入口令牌 / 公网打对内入口 / 会话号形状 / 限流 / 中央网关的实例令牌·企业停用·积分 逐个仍拦；
④ 客户与厂商可见文案（三语·服务方后台词典·手册·部署文档·客服服务里的话术）扫不到激活费 / 月度许可。
"""
from __future__ import annotations

import ast
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[2]          # poc_pharma/
REPO = ROOT.parent
SRC = REPO / "frontend" / "src"


class _Agent:
    """Ann 的替身：记下谁被调用、调用时的计费上下文（证明过了所有门才进大模型）。"""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.internal: list[tuple[str, str, int]] = []

    async def ask(self, message: str, session_id: str | None = None) -> str:
        self.asked.append(message)
        return "您好，这款现货，次日发货。"

    async def ask_internal(self, message: str, session_id: str | None = None) -> str:
        from poc_pharma.shared import usage_tracker
        from poc_pharma.shared.kb_tool import current_chat_id
        self.internal.append((message, current_chat_id.get(""), usage_tracker._dash_eid()))
        return "客服窗口今天接待 3 位客户。"


@pytest.fixture
def kefu(monkeypatch: pytest.MonkeyPatch) -> Any:
    """一个「没付费、没许可证」的企业：CONCIERGE_ACTIVATED 不设、LICENSE_REQUIRED=1（整实例许可判不过）。
    缓存库不可用 → 预算走进程内计数；输出审查员 / 判断引擎 / 注入防护打桩成放行（不碰网络）。"""
    from fastapi.testclient import TestClient

    from poc_pharma.agents.concierge import service
    from poc_pharma.shared import abuse_guard, kefu_budget, output_reviewer

    monkeypatch.delenv("CONCIERGE_ACTIVATED", raising=False)
    monkeypatch.delenv("LICENSE_FILE", raising=False)
    monkeypatch.delenv("LICENSE_EXPIRES", raising=False)
    monkeypatch.setenv("LICENSE_REQUIRED", "1")
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)

    async def _no_redis() -> Any:
        raise RuntimeError("no redis in unit test")
    monkeypatch.setattr(kefu_budget, "_get_redis", _no_redis)
    kefu_budget.reset_memory()

    async def _review(q: str, reply: str, **k: Any) -> str:
        return reply
    monkeypatch.setattr(output_reviewer, "review", _review)

    async def _not_banned(**k: Any) -> bool:
        return False
    monkeypatch.setattr(abuse_guard, "is_banned", _not_banned)

    async def _gate(msg: str) -> dict[str, Any]:
        return {}
    monkeypatch.setattr("poc_pharma.shared.judge_slots.kefu_gate", _gate)

    async def _unlocked() -> bool:
        return False
    monkeypatch.setattr("poc_pharma.shared.lockdown.home_locked", _unlocked)

    async def _online(_sid: Any = None) -> bool:
        return True
    monkeypatch.setattr("poc_pharma.shared.go_live.online_for_session", _online)

    async def _own() -> int:
        return 7
    monkeypatch.setattr("poc_pharma.shared.tenant.own_eid", _own)

    service._rl_by_ip.clear()
    service._rl_global.clear()
    agent = _Agent()
    monkeypatch.setitem(service._agent_box, "agent", agent)
    monkeypatch.setattr("poc_pharma.shared.service_base._refresh_agent_soul", lambda a: None)
    state = {"points": {"ok": True, "balance": 5000}}

    async def _ps(eid: int) -> dict[str, Any]:
        assert eid == 7
        return state["points"]
    monkeypatch.setattr("poc_pharma.shared.points.points_state", _ps)
    return {"c": TestClient(service.app), "agent": agent, "points": state, "svc": service}


# ══════════ ① 没付费、没许可证也能用；付费门的代码与端点删干净 ══════════
def test_没付费没许可证_三个入口都照常接客(kefu: Any) -> None:
    from poc_pharma.shared import instance_gate
    assert instance_gate.license_ok() is False                       # 整实例许可判不过（LICENSE_REQUIRED=1）
    c, agent = kefu["c"], kefu["agent"]
    r = c.post("/chat", json={"message": "这款有现货吗"})
    assert r.status_code == 200 and agent.asked == ["这款有现货吗"]
    assert r.json()["reply"].startswith("您好")
    r2 = c.post("/channel/ask", json={"message": "Ada stok?", "session_id": "whatsapp:0123456789abcdef"})
    assert r2.status_code == 200 and agent.asked[-1] == "Ada stok?"
    r3 = c.post("/ask", json={"message": "今天客服情况", "chat_id": "oc_group_1"})
    assert r3.status_code == 200 and agent.internal and agent.internal[-1][0] == "今天客服情况"
    h = c.get("/health").json()
    assert h == {"status": "ok", "agent": "concierge"}                # 不再回 licensed / activated / fee_cny


def test_对外客服只看停用_不看月度许可() -> None:
    """三处对外面判定都只认 is_suspended（整实例 is_active 里的 license_ok 不再管对外客服）。"""
    svc = (ROOT / "agents" / "concierge" / "service.py").read_text(encoding="utf-8")
    assert "instance_gate.is_active()" not in svc and "return not instance_gate.is_suspended()" in svc
    rt = (ROOT / "channels" / "router.py").read_text(encoding="utf-8")
    pub = rt[rt.index("async def public_reply"):rt.index("async def public_reply") + 1200]
    assert "instance_gate.is_suspended() or not go_live.is_online()" in pub
    assert "is_active()" not in pub.split("lockdown")[0].replace("instance_gate.is_active 里的", "")


# ══════════ ② 每次使用扣积分；积分用尽 / 透支封顶 / 每日预算 / 会话上限仍拦 ══════════
async def test_Ann每次大模型回包都记账并进当日预算(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.concierge.agent import PharmaConciergeAgent
    logged: list[str] = []
    charged: list[Any] = []
    monkeypatch.setattr("poc_pharma.agents.concierge.agent.log_cache_usage", lambda resp, agent: logged.append(agent))

    async def _charge(resp: Any) -> int:
        charged.append(resp)
        return 3
    monkeypatch.setattr("poc_pharma.shared.kefu_budget.charge_response", _charge)

    async def _online(_sid: Any = None) -> bool:
        return True
    monkeypatch.setattr("poc_pharma.shared.go_live.online_for_session", _online)
    tb = MagicMock(type="tool_use", id="tu1", input={"product_name_or_id": "维C"})
    tb.name = "query_product"
    r1 = MagicMock(stop_reason="tool_use", content=[tb])
    txt = MagicMock(type="text", text="有现货。")
    r2 = MagicMock(stop_reason="end_turn", content=[txt])
    client = AsyncMock()
    client.messages.create = AsyncMock(side_effect=[r1, r2])

    async def _q(term: str) -> dict[str, Any]:
        return {"product_name": "维C泡腾片", "retail_price": 18}
    monkeypatch.setattr("poc_pharma.agents.concierge.agent.query_product", _q)
    reply = await PharmaConciergeAgent(client).ask("维C 有货吗", session_id="pub:x")
    assert "有现货" in reply
    assert logged == ["concierge", "concierge"]                       # 两次大模型调用 → 两次记账（扣积分的单一咽喉）
    assert charged == [r1, r2]                                        # 两次都进对外客服当日预算


async def test_自托管_对外面用量按本企业扣积分(monkeypatch: pytest.MonkeyPatch) -> None:
    """对外面没有经办人也没有 dash 会话 → 后台分支按本实例企业扣（单租户）；投射客户机不在本地扣（中央网关扣）。"""
    from poc_pharma.shared import points, tenant, usage_tracker
    deducted: list[tuple[int, int, str]] = []

    async def _deduct(eid: int, pts: int, reason: str = "", note: str = "") -> bool:
        deducted.append((eid, pts, reason))
        return True

    async def _no(*a: Any, **k: Any) -> bool:
        return False

    async def _own() -> int:
        return 7

    @asynccontextmanager
    async def _conn() -> Any:
        c = MagicMock()
        c.execute = AsyncMock()
        yield c
    monkeypatch.setattr(points, "deduct_points", _deduct)
    monkeypatch.setattr(tenant, "is_multi_tenant", _no)
    monkeypatch.setattr(tenant, "own_eid", _own)
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _conn)
    monkeypatch.setattr("poc_pharma.shared.synthetic.eids", AsyncMock(return_value=set()))
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    await usage_tracker._persist("", "concierge", 1000, 200, 0, 12, 100, "opus")
    assert deducted == [(7, 12, "usage_deduct_bg")]
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://central.example")   # 投射：本地不扣（中央网关 _meter 已扣）
    await usage_tracker._persist("", "concierge", 1000, 200, 0, 12, 100, "opus")
    assert len(deducted) == 1


def test_对内面按会话归户_多租户也扣得到(kefu: Any) -> None:
    """对内面原来不钉会话号：中央多租户直连时操作人与会话号双空 → 后台分支一分不扣。现在按 dash:{企业} 归户。"""
    c, agent = kefu["c"], kefu["agent"]
    r = c.post("/ask", json={"message": "汇报一下", "chat_id": "dash:12:5:conv1"})
    assert r.status_code == 200
    assert agent.internal[-1][1] == "dash:12:5:conv1" and agent.internal[-1][2] == 12   # usage_tracker._dash_eid=12


def test_积分用尽_三个入口都不进大模型(kefu: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kefu_budget
    notified: list[int] = []

    async def _notify() -> None:
        notified.append(1)
    monkeypatch.setattr(kefu_budget, "notify_points_paused", _notify)
    c, agent = kefu["c"], kefu["agent"]
    kefu["points"]["points"] = {"ok": False, "balance": -100}
    r = c.post("/chat", json={"message": "多少钱"})
    assert r.status_code == 200 and r.json()["reply"] == kefu_budget.REPLY_POINTS and r.json()["points"] is False
    assert notified == [1]
    r2 = c.post("/channel/ask", json={"message": "how much", "session_id": "telegram:0123456789abcdef"})
    assert r2.status_code == 402 and r2.json()["points"] is False
    r3 = c.post("/ask", json={"message": "汇报", "chat_id": "dash:7:1:c"})
    assert "积分" in r3.json()["reply"] and "已用尽" in r3.json()["reply"]
    assert agent.asked == [] and agent.internal == []                 # 一次都没进大模型
    # 积分暂停的话术是固定话术：不过审查员、不再花大模型；对访客不说「积分」「欠费」
    from poc_pharma.agents.concierge.external_gate import is_fixed_reply
    assert is_fixed_reply(kefu_budget.REPLY_POINTS)
    assert "积分" not in kefu_budget.REPLY_POINTS and "欠费" not in kefu_budget.REPLY_POINTS


def test_投射客户机_中央判积分用尽时访客不看店家内部状态(kefu: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """投射客户机本地不判积分（交中央网关）；网关 402 后 Ann 回的是给员工看的充值话术 → 对外换成固定话术、告诉老板一次。"""
    from poc_pharma.shared import kefu_budget, llm_retry
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://central.example")
    notified: list[int] = []

    async def _notify() -> None:
        notified.append(1)
    monkeypatch.setattr(kefu_budget, "notify_points_paused", _notify)

    class _Broke(_Agent):
        async def ask(self, message: str, session_id: str | None = None) -> str:
            self.asked.append(message)
            return llm_retry._NOPOINTS_FALLBACK
    from poc_pharma.agents.concierge import service
    monkeypatch.setitem(service._agent_box, "agent", _Broke())
    c = kefu["c"]
    r = c.post("/chat", json={"message": "多少钱"})
    assert r.json()["reply"] == kefu_budget.REPLY_POINTS and notified == [1]
    r2 = c.post("/channel/ask", json={"message": "harga?", "session_id": "whatsapp:0123456789abcdef"})
    assert r2.json()["reply"] == kefu_budget.REPLY_POINTS
    assert "管理员充值" not in r.text and "管理员充值" not in r2.text


async def test_积分暂停_当天只告诉老板一次_Argus署名(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import argus, argus_checks, kefu_budget
    sent: list[Any] = []

    async def _sig(eid: Any, f: Any = None, **k: Any) -> bool:
        sent.append((eid, f))
        return True

    async def _no_redis() -> Any:
        raise RuntimeError("no redis")

    async def _own() -> int:
        return 7
    monkeypatch.setattr(argus, "signal", _sig)
    monkeypatch.setattr(kefu_budget, "_get_redis", _no_redis)
    monkeypatch.setattr("poc_pharma.shared.tenant.own_eid", _own)
    monkeypatch.setattr(kefu_budget, "_mem", {})
    await kefu_budget.notify_points_paused()
    await kefu_budget.notify_points_paused()
    assert len(sent) == 1 and sent[0][0] == 7
    f = sent[0][1]
    assert f.code == "atk.kefu_points" and f.title in argus_checks.EVENT_TITLES["atk.kefu_points"]
    i18n = (SRC / "i18n_en.ts").read_text(encoding="utf-8") + (SRC / "i18n_ms.ts").read_text(encoding="utf-8")
    assert i18n.count(f'"{f.title}":') == 2 and i18n.count(f'"{f.detail}":') == 2   # 通知中心三语齐


async def test_透支封顶_经真实points_state拦对外客服(monkeypatch: pytest.MonkeyPatch) -> None:
    """不 mock 判定本身：余额欠过 -POINTS_OVERDRAFT_CAP（缓冲窗还没到期）→ points_ok=False。"""
    from poc_pharma.shared import kefu_budget
    future = datetime.now(UTC) + timedelta(hours=3)
    st = {"bal": -25000}

    class _C:
        async def fetchrow(self, sql: str, *a: Any) -> Any:
            return {"points_balance": st["bal"], "points_grace_until": future}

    @asynccontextmanager
    async def _conn() -> Any:
        yield _C()
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _conn)
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    monkeypatch.delenv("POINTS_OVERDRAFT_CAP", raising=False)        # 默认上限 20000

    async def _own() -> int:
        return 7
    monkeypatch.setattr("poc_pharma.shared.tenant.own_eid", _own)
    assert await kefu_budget.points_ok() is False                     # 欠过上限：窗没到也停
    st["bal"] = -500
    assert await kefu_budget.points_ok() is True                      # 缓冲窗内、没到上限：放行
    st["bal"] = 800
    assert await kefu_budget.points_ok() is True


async def test_投射客户机不拿本地幽灵钱包拦人_多租户与异常放行(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kefu_budget
    called: list[int] = []

    async def _ps(eid: int) -> dict[str, Any]:
        called.append(eid)
        return {"ok": False}
    monkeypatch.setattr("poc_pharma.shared.points.points_state", _ps)
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://central.example")
    assert await kefu_budget.points_ok() is True and called == []    # 投射：中央网关 402 才是权威
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)

    async def _none() -> None:
        return None
    monkeypatch.setattr("poc_pharma.shared.tenant.own_eid", _none)
    assert await kefu_budget.points_ok() is True and called == []    # 多租户中央 / 查不到企业：不错扣别家

    async def _boom() -> int:
        raise RuntimeError("db down")
    monkeypatch.setattr("poc_pharma.shared.tenant.own_eid", _boom)
    assert await kefu_budget.points_ok() is True                      # fail-open（与其它积分闸同口径）


def test_每日预算与会话上限_照旧在大模型之前拦(kefu: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kefu_budget
    c, agent = kefu["c"], kefu["agent"]
    monkeypatch.setenv("KEFU_DAILY_CALLS_CAP", "2")
    monkeypatch.setenv("KEFU_DAILY_POINTS_CAP", "0")
    monkeypatch.setenv("KEFU_SESSION_HOURLY_MAX", "0")

    async def _quiet(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(kefu_budget, "_notify_once", _quiet)
    for _ in range(2):
        assert c.post("/chat", json={"message": "在吗"}).json()["reply"].startswith("您好")
    r = c.post("/chat", json={"message": "在吗"})
    assert r.json()["reply"] == kefu_budget.REPLY_DAY and r.json()["budget"] == "day"
    assert len(agent.asked) == 2
    r2 = c.post("/channel/ask", json={"message": "hi", "session_id": "whatsapp:0123456789abcdef"})
    assert r2.json()["reply"] == kefu_budget.REPLY_DAY and len(agent.asked) == 2
    # 每日积分预算 KEFU_DAILY_POINTS_CAP（默认 20000）同一道判定
    kefu_budget.reset_memory()
    monkeypatch.setenv("KEFU_DAILY_CALLS_CAP", "0")
    monkeypatch.setenv("KEFU_DAILY_POINTS_CAP", "5")
    monkeypatch.setenv("KEFU_POINTS_MIN_PER_CALL", "5")
    assert c.post("/chat", json={"message": "在吗"}).json()["reply"].startswith("您好")
    assert c.post("/chat", json={"message": "在吗"}).json()["reply"] == kefu_budget.REPLY_DAY
    # 每会话每小时上限
    kefu_budget.reset_memory()
    monkeypatch.setenv("KEFU_DAILY_POINTS_CAP", "0")
    monkeypatch.setenv("KEFU_SESSION_HOURLY_MAX", "1")
    sid = c.post("/chat", json={"message": "在吗"}).json()["session_id"]
    r3 = c.post("/chat", json={"message": "在吗", "session_id": sid})
    assert r3.json()["reply"] == kefu_budget.REPLY_SESSION


def test_每日积分预算默认值不变() -> None:
    import os

    from poc_pharma.shared import kefu_budget
    saved = os.environ.pop("KEFU_DAILY_POINTS_CAP", None)
    try:
        assert kefu_budget.default_caps()["points_cap"] == 20000
    finally:
        if saved is not None:
            os.environ["KEFU_DAILY_POINTS_CAP"] = saved


# ══════════ ③ 停用 / 封禁 / 锁定 / 令牌等安全门逐个仍拦 ══════════
def test_厂商停用_三个入口都拦(kefu: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import instance_gate
    c, agent = kefu["c"], kefu["agent"]
    monkeypatch.setattr(instance_gate, "is_suspended", lambda: True)
    monkeypatch.setattr(instance_gate, "suspend_message", lambda: "服务已暂停，请联系服务提供商。")
    r = c.post("/chat", json={"message": "你好"})
    assert r.status_code == 402 and r.json()["suspended"] is True
    assert c.post("/channel/ask", json={"message": "hi", "session_id": "whatsapp:0123456789abcdef"}).status_code == 402
    r3 = c.post("/ask", json={"message": "汇报", "chat_id": "oc_1"})
    assert r3.status_code == 402 and "暂停" in r3.json()["reply"]
    assert agent.asked == [] and agent.internal == []


async def test_厂商停用_海外公开通道main侧也拦(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    from poc_pharma.channels import router
    from poc_pharma.channels.base import InboundMessage
    from poc_pharma.shared import go_live, instance_gate
    monkeypatch.setenv("CHANNEL_AI_DISCLOSURE", "0")
    monkeypatch.setattr(go_live, "is_online", lambda: True)
    monkeypatch.setattr(instance_gate, "is_suspended", lambda: True)
    asked: list[str] = []

    async def _ask(text: str, sid: str) -> tuple[str, int]:
        asked.append(text)
        return "x", 200
    monkeypatch.setattr(router, "ask_ann", _ask)
    m = InboundMessage(channel="whatsapp", account="111", sender_id="60123", conversation_id="60123",
                       text="多少钱", ts=time.time(), msg_id="m1", is_group=False)
    out = await router.public_reply(m, "多少钱")
    assert out == router.T["unavailable"]["zh"] and asked == []


def test_紧急锁定_对外客服暂停(kefu: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import lockdown

    async def _locked() -> bool:
        return True
    monkeypatch.setattr(lockdown, "home_locked", _locked)
    c, agent = kefu["c"], kefu["agent"]
    assert c.post("/chat", json={"message": "多少钱"}).json()["reply"] == lockdown.PUBLIC_PAUSED["zh"]
    r = c.post("/channel/ask", json={"message": "how much", "session_id": "whatsapp:0123456789abcdef"})
    assert r.json()["reply"] == lockdown.PUBLIC_PAUSED["en"] and agent.asked == []


def test_内部入口令牌_公网打对内入口_会话号形状_限流(kefu: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.concierge import service
    from poc_pharma.shared import internal_auth
    c = kefu["c"]
    # 经公网隧道打对内入口 → 404（body 缓冲前拦）
    monkeypatch.delenv("FF_CONCIERGE_ASK_PUBLIC", raising=False)
    assert c.post("/ask", json={"message": "x"}, headers={"cf-connecting-ip": "1.2.3.4"}).status_code == 404
    assert c.post("/channel/ask", json={"message": "x", "session_id": "whatsapp:0123456789abcdef"},
                  headers={"cf-connecting-ip": "1.2.3.4"}).status_code == 404
    # 配了内部服务令牌 → 不带 / 带错一律 403；带对放行
    monkeypatch.setenv("INTERNAL_SERVICE_TOKEN", "tok-123")
    internal_auth.reset_cache()
    assert c.post("/ask", json={"message": "x", "chat_id": "oc_1"}).status_code == 403
    assert c.post("/ask", json={"message": "x", "chat_id": "oc_1"}, headers={"x-internal-token": "nope"}).status_code == 403
    assert c.post("/channel/ask", json={"message": "x", "session_id": "whatsapp:0123456789abcdef"}).status_code == 403
    assert c.post("/ask", json={"message": "x", "chat_id": "oc_1"}, headers={"x-internal-token": "tok-123"}).status_code == 200
    monkeypatch.delenv("INTERNAL_SERVICE_TOKEN")
    internal_auth.reset_cache()
    # 海外通道只认服务端生成的会话号形状
    assert c.post("/channel/ask", json={"message": "x", "session_id": "dash:7:1:c"}).status_code == 400
    # 公网限流（每 IP 每窗口上限）
    monkeypatch.setattr(service, "_RL_MAX", 2)
    service._rl_by_ip.clear()
    service._rl_global.clear()
    codes = [c.post("/chat", json={"message": "在吗"}).status_code for _ in range(3)]
    assert codes[-1] == 429


def test_滥用封禁中间件仍在(kefu: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import abuse_guard

    async def _banned(**k: Any) -> bool:
        return True
    monkeypatch.setattr(abuse_guard, "is_banned", _banned)
    r = kefu["c"].post("/chat", json={"message": "在吗"})
    assert r.status_code == 429 and kefu["agent"].asked == []


def test_价格红线风控注入审查员出口抹价_接线一个不少() -> None:
    """拆的只是付费门：/chat 作答链上的注入防护 / 审查员 / 藏模型 / 抹价，Ann 内的价格红线过滤，原样都在。"""
    svc = (ROOT / "agents" / "concierge" / "service.py").read_text(encoding="utf-8")
    ans = svc[svc.index("async def _chat_answer"):svc.index("async def _rx_scrub")]
    for k in ("injection_guard.inspect", "output_reviewer.review", "identity_guard import scrub",
              "await _rx_scrub(reply)", "kefu_budget.check(sid)", "kefu_budget.charge_call(sid)"):
        assert k in ans, k
    agent_src = (ROOT / "agents" / "concierge" / "agent.py").read_text(encoding="utf-8")
    assert "result = filter_rx_price(result, tool_results_text)" in agent_src
    assert "from poc_pharma.shared.risk_control" in agent_src or "classify(message)" in agent_src


# ══════════ ④ 客户与厂商可见文案扫不到激活费 / 月度许可（三语） ══════════
_BANNED = re.compile(r"¥\s?10,?000|1 万元|一万元|开通费|激活费|月度许可|续许可|付费模块|增值模块|AI 客服模块|客服付费"
                     r"|激活客服（已收款）|activation fee|Paid ¥|monthly licen[cs]e|yuran pengaktifan|Dibayar ¥"
                     r"|lesen bulanan|Customer Service Module|Modul Khidmat Pelanggan")


def _non_doc_strings(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docs.add(id(first.value))
    return [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]
