# ruff: noqa: N802  （中文测试名里有 Nova / Iris / P001 等大小写混排·与同类测试文件同口径）
"""合并后跨分支复查的三件回归锁——全部用替身与内存库，不调任何真接口。

1（中）老板为同一件事批两次：Nova 按用户原话（特批 / 返点…）建单 × 工具层审批闸（改价 / 报价·合同额度）各拿自己那句比「同一句」。
   现在：Nova 当场核销的原话单是**老板本人**终审的 → 本轮派工期间标记；工具层只在结构化请求的关键字段（品号 / 客户 / 每个价格或数量
   与它的叫法 / 日期）都能在原话里对上时当已批。上级 / 代批人批的、对不上一处的 → 照旧另起单，续办回执如实写「还要再审批一次」。
2（低）后台调用（段落背景 / 精读重排 / 简历补打 / 音视频孤儿重排）在「成本与用量」里被算成人主动 → 用量行记 ent:{企业}，扣分不变。
3（低）音视频孤儿重排继承了清点它的那个请求（别家企业）的计费上下文 → 任务在新上下文里按这份资料自己的企业重新钉。
"""
from __future__ import annotations

import asyncio
import contextvars
import datetime as _dt
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from poc_pharma import dashboard_api as d
from poc_pharma.agents.client.capabilities import price_admin as pad
from poc_pharma.agents.sales.capabilities import quotation_gen
from poc_pharma.shared import approval_gate as ag
from poc_pharma.shared import brain_tiers as bt
from poc_pharma.shared import org_route, rbac, runtime_flags, usage_tracker
from poc_pharma.shared import quota_gate as qg
from poc_pharma.shared.kb_tool import current_chat_id
from poc_pharma.tests.unit import _phase4_fakedb as p4
from poc_pharma.tests.unit import test_org_phase4_1112 as t4

BOSS, CHEN, LI, SUN = t4.BOSS, t4.CHEN, t4.LI, t4.SUN
PRICE_MSG = "特批一下，把 P001 批发价改成 50"
PRICE_TASK = "把 P001 的批发价改成 50"
QUOTE_MSG = "特批一下，给 C1 出报价单，P1 3 件"
QUOTE_TASK = "给 C1 出报价单，P1 3 件"


@pytest.fixture
def world(monkeypatch):
    """同 的世界：老王(1·老板) ← 陈立(2·经理·销售部) ← 李伟(3·华东组) ← 王芳(4)；老王 ← 孙磊(8·经理)。"""
    db, sink, redis = p4.install(monkeypatch)
    for uid, eid, acct, name, role, kw in (
            (1, 1, "13900000001", "老王", "boss", {"open_id": "ou_boss"}),
            (2, 1, "chen@corp.com", "陈立", "manager", {"open_id": "ou_chen"}),
            (3, 1, "13800000003", "李伟", "sales", {"open_id": "ou_li"}),
            (4, 1, "13800000004", "王芳", "sales", {}),
            (5, 1, "13800000005", "赵强", "sales", {"status": "disabled"}),
            (6, 1, "13800000006", "刘洋", "sales", {}),
            (7, 1, "13800000007", "周敏", "ops", {}),
            (8, 1, "13800000008", "孙磊", "manager", {}),
            (9, 2, "18600000099", "别家老板", "boss", {}),
            (10, 2, "18600000010", "别家经理", "manager", {}),
            (11, 2, "18600000011", "别家员工", "sales", {})):
        db.add_user(uid, eid, acct, name, role=role, **kw)
    monkeypatch.setattr(rbac, "role_of", lambda k: t4.ROLE_OF.get(k, "default"))
    monkeypatch.setattr(rbac, "name_of", lambda k: "")
    monkeypatch.setattr(rbac, "_DISABLED", {"web:5"})
    monkeypatch.setattr(runtime_flags, "is_on", lambda name, default=None: name == "FF_RBAC" or bool(default))
    yield db, sink, redis
    p4.reset_caches()


@pytest.fixture
def nova_env(monkeypatch):
    """Nova 跑一轮要的替身：记忆 / 缓存 / 时钟关掉，智能判断不联网，受管制品名表为空。审批门用内存库（不旁路）。"""
    for k in ("FF_CHAT_MEMORY", "FF_CONVO_ARCHIVE", "FF_MEMORY_CONTEXT", "FF_MEMORY_ROUTER",
              "FF_SEMCACHE", "FF_AUTO_MEMORY", "FF_CLOCK_CONTEXT", "FF_THINKING"):
        monkeypatch.setenv(k, "0")
    for k in ("TYPESAFE_API_KEY", "SOUL_REMOTE_URL", "NOVA_PARALLEL_ROUTES", "NOVA_FORCE_ROUTE", "NOVA_PRECHECK_ROUTE",
              "NOVA_PASSTHROUGH"):
        monkeypatch.delenv(k, raising=False)
    from poc_pharma.shared import clock_context, judge_slots, kb_tool
    monkeypatch.setattr(judge_slots, "risk_escalate", AsyncMock(return_value=(False, "")))

    async def _no_names() -> set[str]:
        return set()
    monkeypatch.setattr(kb_tool, "_rx_product_names", _no_names)
    monkeypatch.setattr(clock_context, "context_text", lambda: "【当前时间】冻结")


@pytest.fixture
def price(monkeypatch):
    """改价工具的替身：正常价批发 100 / 出厂 60；产品 P001 维C片；写库只记不写。"""
    base = {"wholesale_price": 100.0, "retail_price": 150.0, "vip_price": 90.0, "factory_price": 60.0}
    monkeypatch.setattr(pad.pa, "current_normal_price", AsyncMock(side_effect=lambda *a, **k: dict(base)))
    added = AsyncMock(return_value={"ok": True, "row": {"price_id": 7}})
    monkeypatch.setattr(pad.pa, "add_price", added)
    warns = AsyncMock(return_value=[])
    monkeypatch.setattr(pad.pa, "change_warnings", warns)
    monkeypatch.setattr(pad, "_resolve_product",
                        AsyncMock(return_value=({"product_id": "P001", "product_name": "维C片", "category": "保健品"}, "")))
    monkeypatch.setattr(pad, "_rx_blocked", AsyncMock(return_value=False))
    monkeypatch.setattr(pad, "_emit", AsyncMock())
    from poc_pharma.feishu import colleague
    monkeypatch.setattr(colleague, "chat_kind", AsyncMock(return_value="p2p"))
    return added, warns


# ── Nova 一轮（真 Nova 代码·模型与转派用替身）────────────────────────────────────────────
def _tools(*calls: tuple[str, dict[str, Any]]) -> SimpleNamespace:
    blocks = [SimpleNamespace(type="tool_use", id=f"tu_{i}", name=n, input=inp) for i, (n, inp) in enumerate(calls)]
    return SimpleNamespace(content=blocks, stop_reason="tool_use", usage=None, model="m")


class _Plain:
    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.messages = self

    async def create(self, **kw: Any) -> Any:
        if self.script:
            return self.script.pop(0)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="好的")], stop_reason="end_turn",
                               usage=None, model="m")


async def _nova_turn(monkeypatch, message: str, tool: str, task: str, worker: Any, *, uid: int,
                     chat: str) -> tuple[str, dict[str, Any]]:
    """以 uid 的身份在 chat 里跟 Nova 说一句；Nova 派工（tool / task）→ 替身转派在 Nova 派工的上下文里调 worker()（真工具）。"""
    from poc_pharma.agents.orchestrator import agent as nova_mod
    monkeypatch.setattr(nova_mod, "query_product", AsyncMock(return_value={"needs_clarification": False}))
    seen: dict[str, Any] = {"calls": 0}

    async def _rr(name: str, raw: dict[str, Any], workers: Any, **kw: Any) -> dict[str, Any]:
        seen["calls"] += 1
        seen["cover"] = ag._ORIGINAL_COVER.get()
        r = await worker()
        return {"ok": True, "worker": "iris", "reply": str((r or {}).get("reply") or (r or {}).get("error") or "")}
    monkeypatch.setattr(nova_mod, "run_route", _rr)
    nova = nova_mod.PharmaOrchestratorAgent(_Plain([_tools((tool, {"task": task}))]), model=bt.MAX)
    with t4._As(uid, chat):
        reply = await nova._ask_once(message, session_id=chat)
    seen["after"] = ag._ORIGINAL_COVER.get()
    return reply, seen


def _set_price() -> Any:
    return pad.set_product_price("P001", wholesale_price=50)


def _pending(db: Any) -> list[int]:
    return [k for k, r in sorted(db.tickets.items()) if r["status"] == "PENDING"]


def _approved_by(db: Any, t: int, uid: int, by: str) -> None:
    """直接改库：这张单由 uid（上级 / 代批人）终审批准——审批步记实际点按钮的人（与 decide + mark_final / 补记代批步同形状）。
    原话单没有数字：按现行规则（delegation.power / org_route.covers）它在老板层只有老板本人能终审，上级、代批人都只能上送；
    这里模拟「万一以后规则放宽、或库里出现这种单」时，覆盖照样不生效。"""
    row = db.tickets[t]
    row.update(status="APPROVED", decided_by=by, decided_at=_dt.datetime.now(_dt.UTC))
    steps = [k for k in sorted(db.steps) if k[0] == t]
    if not steps:
        db.steps[(t, 1)] = {"ticket_id": t, "step_no": 1, "approver_uid": None, "acting_uid": uid, "delegation_id": 1,
                            "power": None, "decision": "approved", "comment": "", "started_at": None,
                            "reminded_at": None, "decided_at": _dt.datetime.now(_dt.UTC)}
        return
    pend = [k for k in steps if db.steps[k]["decision"] == "pending"]
    for i, k in enumerate(pend):
        db.steps[k].update(decision="approved" if i == 0 else "skipped", acting_uid=uid if i == 0 else None)


# ═════════════ 1. 原话覆盖判定（纯函数）═════════════
def _cov(text: str, chat: str = "") -> Any:
    return ag.original_cover((41, text, chat))


PRICE_COVER = {"need": [["P001", "维C片", "P001"]], "pairs": [(("批发",), 50.0)],
               "forbid": pad._PROMO_WORDS, "labels": pad._ALL_TIER_WORDS}


def test_原话覆盖_没有标记一律0_有标记且关键字段都在才给单号() -> None:
    assert ag.original_covers(**PRICE_COVER) == 0                                  # 本轮没有老板本人批过的原话单
    with _cov(PRICE_MSG):
        assert ag.original_covers(**PRICE_COVER) == 41
        assert ag.original_covers() == 0                                            # 一项要求都没有 = 不认
        assert ag.original_covers(need=[["P002"]], pairs=PRICE_COVER["pairs"]) == 0  # 换了品
        assert ag.original_covers(need=PRICE_COVER["need"], pairs=[(("批发",), 5.0)]) == 0      # 换了数
        assert ag.original_covers(need=PRICE_COVER["need"], pairs=[(("零售",), 50.0)]) == 0     # 换了哪一格
    assert ag.original_covers(**PRICE_COVER) == 0                                  # 出了 with 块就清掉


def test_原话覆盖_价格只认跟在自己叫法后面同一小句里的数_换位对不上() -> None:
    labels = pad._ALL_TIER_WORDS
    with _cov("特批：P001 批发价 50，零售价 60"):
        ok = {"need": [["P001"]], "labels": labels}
        assert ag.original_covers(**ok, pairs=[(("批发",), 50.0), (("零售",), 60.0)]) == 41
        assert ag.original_covers(**ok, pairs=[(("批发",), 60.0), (("零售",), 50.0)]) == 0    # 换了位置
    with _cov("特批一下 P001 批发价和零售价都改成 50 元"):
        assert ag.original_covers(need=[["P001"]], labels=labels,
                                  pairs=[(("批发",), 50.0), (("零售",), 50.0)]) == 41
    with _cov("特批，P001 批发价从 40 改成 1,000"):
        assert ag.original_covers(need=[["P001"]], labels=labels, pairs=[(("批发",), 1000.0)]) == 41


def test_原话覆盖_编号边界_日期_禁用词_会话() -> None:
    with _cov("特批 P0010 批发价 50"):
        assert ag.original_covers(need=[["P001"]], pairs=[(("批发",), 50.0)]) == 0          # P001 不是 P0010 的一部分
    with _cov("特批 P001 批发价 1 块"):
        assert ag.original_covers(need=[["P001"]], pairs=[(("批发",), 1.0)]) == 41
    with _cov("特批 P001 批发价改成 2 块"):
        assert ag.original_covers(need=[["P001"]], pairs=[(("批发",), 1.0)]) == 0          # P001 里的 001 不算「1」
    d0 = _dt.date(2026, 12, 1)
    with _cov("特批，P001 活动价批发 45，2026年12月1日截止"):
        c = {"need": [["P001"], [d0], list(pad._PROMO_WORDS)], "pairs": [(("批发",), 45.0)]}
        assert ag.original_covers(**c) == 41
        assert ag.original_covers(**{**c, "need": [["P001"], [_dt.date(2026, 12, 15)]]}) == 0
    with _cov("特批，P001 批发价临时改成 50"):
        assert ag.original_covers(**PRICE_COVER) == 0                                 # 原话说临时，正常价改价不认
    with _cov(PRICE_MSG, chat="dash:1:2:a"):
        tok = current_chat_id.set("dash:1:2:b")
        try:
            assert ag.original_covers(**PRICE_COVER) == 0                             # 不是同一个会话
        finally:
            current_chat_id.reset(tok)
        tok = current_chat_id.set("dash:1:2:a")
        try:
            assert ag.original_covers(**PRICE_COVER) == 41
        finally:
            current_chat_id.reset(tok)


def test_报价合同覆盖条件_客户_单据字_每个品紧跟数量() -> None:
    c = qg.doc_cover("报价", ["C1", "C1", "张三药店"], [("P1", "品P1", 3)])
    with _cov(QUOTE_MSG):
        assert ag.original_covers(**c) == 41
        assert ag.original_covers(**qg.doc_cover("合同", ["C1"], [("P1", "品P1", 3)])) == 0   # 原话要的是报价单
        assert ag.original_covers(**qg.doc_cover("报价", ["C1"], [("P1", "品P1", 30)])) == 0  # 数量不对
        assert ag.original_covers(**qg.doc_cover("报价", ["C2"], [("P1", "品P1", 3)])) == 0   # 客户不对
    assert qg.doc_cover("报价", ["C1"], []) is None


# ═════════════ 1. 谁终审的：只认老板本人 ═════════════
async def test_老板本人终审才算_上级终审_代批人终审_自动通过_查不了都不算(world):
    db, _, _ = world
    await t4._build(db)
    t_legacy = await t4._submit(PRICE_MSG, uid=2, chat="dash:1:2:a", agent="nova")       # 陈立的上级就是老板 → 只老板批
    assert db.tickets[t_legacy]["route_mode"] == "legacy"
    await t4._decide(BOSS, t_legacy, "approve")
    assert await ag.decided_by_boss(t_legacy) is True
    t_chain = await t4._submit(PRICE_MSG, uid=3, chat="dash:1:3:a", agent="nova")        # 李伟 → 陈立 → 老板
    await t4._decide(CHEN, t_chain, "forward")
    assert await ag.decided_by_boss(t_chain) is False
    await t4._decide(BOSS, t_chain, "approve")
    assert await ag.decided_by_boss(t_chain) is True
    await t4._q("user:2", "discount_pct", 20)
    t_sup = await t4._submit("给华康让价 10%", uid=3, chat="dash:1:3:b", measure={"item": "discount_pct", "value": 10})
    await t4._decide(CHEN, t_sup, "approve")
    assert db.tickets[t_sup]["status"] == "APPROVED" and await ag.decided_by_boss(t_sup) is False
    await t4._deleg(1, 8, caps={"discount_pct": 20})                                     # 老板交给孙磊代批（让价 20% 以内）
    t_del = await t4._submit("给华康让价 15%", uid=2, chat="dash:1:2:b", measure={"item": "discount_pct", "value": 15})
    await t4._decide(SUN, t_del, "approve")
    assert db.tickets[t_del]["decided_by"].endswith("（代老王批）")
    assert await ag.decided_by_boss(t_del) is False                                       # 代批人批的
    db.steps.pop((t_del, 1), None)                                                        # 补记的审批步万一没落库：签名照样认得出
    assert await ag.decided_by_boss(t_del) is False
    t_auto = db.new_ticket(chat_id="dash:1:2:c", status="CONSUMED", decided_by="额度内自动通过（老板设定：单笔 ≤ ¥5,000）")
    assert await ag.decided_by_boss(t_auto) is False
    assert await ag.decided_by_boss(await t4._submit("给华康返点 3 个点", uid=2, chat="dash:1:2:d")) is False   # 还在待批
    db.fail = True
    assert await ag.decided_by_boss(t_legacy) is False                                    # 查不了 → 宁严
    db.fail = False


# ═════════════ 1. 复现：经理 + 特批改价 ═════════════
async def test_经理特批改价_老板本人批了原话单_续办只这一张_改价真办了(world, nova_env, price, monkeypatch):
    db, _, _ = world
    added, warns = price
    chat = "dash:1:2:p"
    reply, seen = await _nova_turn(monkeypatch, PRICE_MSG, "route_to_iris", PRICE_TASK, _set_price, uid=2, chat=chat)
    t1 = next(iter(db.tickets))
    assert seen["calls"] == 0 and _pending(db) == [t1]                                    # 原话命中特批：按原话建单、不派
    assert db.tickets[t1]["task_text"] == PRICE_MSG and db.tickets[t1]["agent"] == "nova"
    await t4._decide(BOSS, t1, "approve")
    warns.return_value = ["和现价差了 50%"]                                                # 防胖手指护栏：老板看着这个数批了，不再复述确认
    reply, seen = await _nova_turn(monkeypatch, PRICE_MSG, "route_to_iris", PRICE_TASK, _set_price, uid=2, chat=chat)
    assert seen["calls"] == 1 and seen["cover"] == (t1, PRICE_MSG, chat) and seen["after"] is None
    assert list(db.tickets) == [t1] and db.tickets[t1]["status"] == "CONSUMED"           # 只有这一张
    assert added.await_count == 1 and added.await_args.kwargs["wholesale"] == 50


async def test_改价低于出厂价_老板本人批的原话单照办_代批人批的仍要只老板能批的单(world, nova_env, price, monkeypatch):
    """出厂 60、改成 50（低于出厂价）：老板本人批了原话 → 照办（价格红线本来就只认老板）；
    原话单是老板的代批人批的 → 不覆盖，工具层另起单；那张单按上级走时上级（额度再大）也只能上送，终审仍在老板层。"""
    db, _, _ = world
    added, _w = price
    await t4._build(db)
    await t4._q("user:2", "price_change_pct", 100)                                        # 陈立额度再大也覆盖不了红线
    chat = "dash:1:3:low"
    await _nova_turn(monkeypatch, PRICE_MSG, "route_to_iris", PRICE_TASK, _set_price, uid=3, chat=chat)
    t1 = next(iter(db.tickets))
    await t4._decide(CHEN, t1, "forward")
    _approved_by(db, t1, 8, "孙磊（代老王批）")                                            # 老板层由代批人批（模拟）
    _reply, seen = await _nova_turn(monkeypatch, PRICE_MSG, "route_to_iris", PRICE_TASK, _set_price, uid=3, chat=chat)
    assert seen["cover"] is None and added.await_count == 0
    t2 = _pending(db)[-1]
    assert t2 != t1 and db.tickets[t2]["agent"] == "client" and db.tickets[t2]["route_mode"] == "chain"
    row2 = await ag.get_request(t2, eid=1)
    can = org_route.can_decide(row2, db.steps_of(t2), 2, "manager", requester_uids={3}, snap=org_route.snap_for(1))
    assert can["approve"] is False and can["forward"] is True                             # 上级只能上送
    # 同一件事老板本人批 → 照办（另一个会话）
    chat2 = "dash:1:3:low2"
    await _nova_turn(monkeypatch, PRICE_MSG, "route_to_iris", PRICE_TASK, _set_price, uid=3, chat=chat2)
    t3 = max(db.tickets)
    await t4._decide(BOSS, t3, "approve")
    n = len(db.tickets)
    _reply, seen = await _nova_turn(monkeypatch, PRICE_MSG, "route_to_iris", PRICE_TASK, _set_price, uid=3, chat=chat2)
    assert seen["cover"] == (t3, PRICE_MSG, chat2) and len(db.tickets) == n and added.await_count == 1


async def test_原话单是上级终审的_工具层照旧另起单(world, nova_env, price, monkeypatch):
    """原话单没有数字，正常走不到上级终审；这里直接把审批步改成「陈立终审」——只要不是老板本人，就不覆盖。"""
    db, _, _ = world
    added, _w = price
    await t4._build(db)
    chat = "dash:1:3:sup"
    await _nova_turn(monkeypatch, PRICE_MSG, "route_to_iris", PRICE_TASK, _set_price, uid=3, chat=chat)
    t1 = next(iter(db.tickets))
    _approved_by(db, t1, 2, "陈立")
    assert await ag.decided_by_boss(t1) is False
    _reply, seen = await _nova_turn(monkeypatch, PRICE_MSG, "route_to_iris", PRICE_TASK, _set_price, uid=3, chat=chat)
    assert seen["cover"] is None and added.await_count == 0 and len(_pending(db)) == 1


async def test_原话里对不上_改的不是原话那一格_照旧另起单(world, nova_env, price, monkeypatch):
    db, _, _ = world
    added, _w = price
    chat = "dash:1:2:mis"
    await _nova_turn(monkeypatch, PRICE_MSG, "route_to_iris", PRICE_TASK, _set_price, uid=2, chat=chat)
    t1 = next(iter(db.tickets))
    await t4._decide(BOSS, t1, "approve")

    def _wrong() -> Any:                                                                   # 模型把批发价当成零售价改了
        return pad.set_product_price("P001", retail_price=50)
    _reply, seen = await _nova_turn(monkeypatch, PRICE_MSG, "route_to_iris", PRICE_TASK, _wrong, uid=2, chat=chat)
    assert seen["cover"] == (t1, PRICE_MSG, chat) and added.await_count == 0
    assert len(_pending(db)) == 1 and _pending(db)[0] != t1


async def test_放行窗命中不是当场核销_不覆盖(world, nova_env, price, monkeypatch):
    db, _, _ = world
    added, _w = price
    chat = "dash:1:2:g"
    await _nova_turn(monkeypatch, PRICE_MSG, "route_to_iris", PRICE_TASK, _set_price, uid=2, chat=chat)
    t1 = next(iter(db.tickets))
    await t4._decide(BOSS, t1, "approve")
    await _nova_turn(monkeypatch, PRICE_MSG, "route_to_iris", PRICE_TASK, _set_price, uid=2, chat=chat)
    assert added.await_count == 1
    # 10 分钟内把原话再发一遍：Nova 那边是放行窗命中（不是这一轮核销的）→ 工具层不当已批、另起单
    _reply, seen = await _nova_turn(monkeypatch, PRICE_MSG, "route_to_iris", PRICE_TASK, _set_price, uid=2, chat=chat)
    assert seen.get("cover") is None and added.await_count == 1 and len(_pending(db)) == 1


# ═════════════ 1. 第二张单的回执如实 ═════════════
async def test_续办途中又建了待批单_回执如实写还要再批一次_不写已继续办(world, nova_env, price, monkeypatch):
    """代批人批了原话单 → 续办时 Iris 另起单 → 回执写「还要再审批一次：已提交审批单 #N（原因）」，不再「已继续办」配「已提交 #N」。"""
    db, _, _ = world
    chat = "dash:1:2:r"
    await _nova_turn(monkeypatch, PRICE_MSG, "route_to_iris", PRICE_TASK, _set_price, uid=2, chat=chat)
    t1 = next(iter(db.tickets))
    _approved_by(db, t1, 8, "孙磊（代老王批）")                                            # 代批人批的（模拟）
    done = {"by": "孙磊（代老王批）"}

    async def _ask(url: str, message: str, chat_id: str, operator: str = "", web_uid: str = "") -> tuple[str, list]:
        reply, _seen = await _nova_turn(monkeypatch, message, "route_to_iris", PRICE_TASK, _set_price,
                                        uid=int(web_uid), chat=chat_id)
        return reply, []
    monkeypatch.setattr(ag, "_ask_agent", _ask)
    row = dict(db.tickets[t1])
    out: dict[str, Any] = {"resumed": False, "reply": "", "why": "", "attachments": [], "state": "not_run"}
    await ag._resume_once(row, t1, out)
    t2 = _pending(db)[-1]
    assert out["state"] == "again" and out["resumed"] is True and out["again"][0]["ticket_id"] == t2
    text = ag.receipt_text({**row, "decided_by_approver": True}, approved=True, by=done["by"], res=out, limit=600)
    assert f"还要再审批一次：已提交审批单 #{t2}（原因：改价须经老板审批）" in text
    assert "已继续办" not in text and f"#{t2} 批准后会自动接着办" in text
    assert ag.outcome_of({**row, "status": "CONSUMED"}, {"resume_state": "again"}) == "again"
    lines: list[str] = []

    async def _bosses(text: str, row: dict, **kw: Any) -> bool:
        lines.append(text)
        return True
    monkeypatch.setattr(ag, "_to_bosses", _bosses)
    await ag._tell_boss(row, approved=True, res=out, delivered=True, by_uid=8)
    assert lines and f"还要再审批一次（审批单 #{t2}）" in lines[0]


async def test_续办没有新单_回执与原来逐字相同() -> None:
    row = {"ticket_id": 41, "agent": "nova", "chat_id": "dash:1:2:x", "comment": ""}
    res = {"state": "done", "resumed": True, "reply": "已生效：批发价 ¥50"}
    assert ag.receipt_text(row, approved=True, by="老王", res=res, limit=600) == \
        "✅ 审批单 #41 老板已批准（签名：老王），Nova 已继续办：\n已生效：批发价 ¥50"


async def test_回复里点到的同会话待批单也算_别的会话的不算(world, monkeypatch):
    db, _, _ = world
    t_old = db.new_ticket(chat_id="dash:1:2:z", status="PENDING", reason="改价须经老板审批")
    t_other = db.new_ticket(chat_id="dash:1:9:z", status="PENDING", reason="x")
    got = await ag._pending_after("dash:1:2:z", 999, None, f"已提交审批单 #{t_old}，另外 #{t_other}")
    assert [x["ticket_id"] for x in got] == [t_old]
    assert await ag._pending_after("dash:1:2:z", 999, None, "没有单号") == []
    mark = await ag._ticket_mark()
    t_new = db.new_ticket(chat_id="dash:1:2:z", status="PENDING", reason="报价单金额超出单笔成交额度，须经审批")
    assert [x["ticket_id"] for x in await ag._pending_after("dash:1:2:z", t_old, mark, "")] == [t_new]
    monkeypatch.setenv("APPROVAL_GATE", "0")
    assert await ag._ticket_mark() is None and await ag._pending_after("dash:1:2:z", 1, 0, "#5") == []


# ═════════════ 1. 复现：经理 + 报价超单笔额度 ═════════════
@pytest.fixture
def quote(monkeypatch, tmp_path):
    monkeypatch.setattr(quotation_gen, "fetch_customer_by_id",
                        AsyncMock(return_value={"customer_id": "C1", "customer_name": "张三药店", "tier": "A"}))

    async def _prod(pid: str, *a: Any, **k: Any) -> dict:
        return {"product_id": pid, "product_name": f"品{pid}", "spec": "盒"}

    async def _price(pid: str, cid: Any = None) -> dict:
        return {"product_id": pid, "applicable_price": 10000.0, "factory_price": 7777.77}

    async def _line(product: dict, info: dict, qty: int, cid: Any) -> dict:
        return {"unit_price": info["applicable_price"], "unit": "", "tier_note": "", "notes": []}
    monkeypatch.setattr(quotation_gen, "fetch_product_by_id", _prod)
    monkeypatch.setattr(quotation_gen, "lookup_price", _price)
    monkeypatch.setattr(quotation_gen, "resolve_line", _line)
    monkeypatch.setattr(quotation_gen, "company_display_name", AsyncMock(return_value="X公司"))
    pdf = MagicMock()
    monkeypatch.setattr(quotation_gen, "generate_quotation_pdf", lambda data, path: pdf(data, path))
    from poc_pharma.agents.sales.capabilities import quotation_to_bitable
    monkeypatch.setattr(quotation_to_bitable, "record_quotation_to_bitable", AsyncMock())
    return pdf, tmp_path


async def test_经理特批报价超额度_老板本人批了原话单_只这一张照出单_代批人批的如实另起单(world, nova_env, quote, monkeypatch):
    db, _, _ = world
    pdf, out = quote
    await t4._q("user:2", "deal_amount", 10000)                                           # 陈立单笔成交额度 1 万，这单 3 万

    def _quote() -> Any:
        return quotation_gen.generate_quotation("C1", ["P1"], [3], output_dir=out)
    chat = "dash:1:2:q"
    await _nova_turn(monkeypatch, QUOTE_MSG, "route_to_aria", QUOTE_TASK, _quote, uid=2, chat=chat)
    t1 = next(iter(db.tickets))
    await t4._decide(BOSS, t1, "approve")
    _reply, seen = await _nova_turn(monkeypatch, QUOTE_MSG, "route_to_aria", QUOTE_TASK, _quote, uid=2, chat=chat)
    assert seen["cover"] == (t1, QUOTE_MSG, chat) and pdf.call_count == 1 and list(db.tickets) == [t1]
    # 代批人批的原话单：额度闸照旧另起「【报价单审批】…」那张
    chat2 = "dash:1:2:q2"
    await _nova_turn(monkeypatch, QUOTE_MSG, "route_to_aria", QUOTE_TASK, _quote, uid=2, chat=chat2)
    t3 = max(db.tickets)
    _approved_by(db, t3, 8, "孙磊（代老王批）")
    _reply, seen = await _nova_turn(monkeypatch, QUOTE_MSG, "route_to_aria", QUOTE_TASK, _quote, uid=2, chat=chat2)
    t4_ = _pending(db)[-1]
    assert seen["cover"] is None and pdf.call_count == 1
    assert db.tickets[t4_]["task_text"].startswith("【报价单审批】给客户 C1（张三药店）出报价单：品P1")


# ═════════════ 2. 后台调用的人 / 后台口径 ═════════════
@pytest.fixture
def ledger(monkeypatch):
    """_persist 的落库与扣分替身：记下写进用量表的 operator / 企业号，与扣分调用。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import points, synthetic
    rows: list[tuple[Any, ...]] = []
    deducts: list[tuple[Any, ...]] = []

    class _C:
        async def execute(self, sql: str, *a: Any) -> str:
            if sql.startswith("INSERT INTO vendor_usage"):
                rows.append(a)
            return "OK"

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _conn(*a: Any, **k: Any) -> Any:
        yield _C()

    async def _deduct(eid: int, pts: int, reason: str = "", note: str = "") -> bool:
        deducts.append((eid, pts, reason))
        return True

    async def _no_syn() -> set[int]:
        return set()
    monkeypatch.setattr(db_client, "get_connection", _conn)
    monkeypatch.setattr(usage_tracker, "_CW_COL_READY", True)
    monkeypatch.setattr(points, "is_projection_client", lambda: False)
    monkeypatch.setattr(points, "deduct_points", _deduct)
    monkeypatch.setattr(synthetic, "eids", _no_syn)
    return rows, deducts


async def test_后台调用_用量行记ent前缀_扣分企业与金额不变_人发起的照旧dash(ledger):
    rows, deducts = ledger
    await usage_tracker._persist("", "kb_context", 10, 5, 0, pts=3, cost_micro=9, model="haiku55", ent_fallback=7)
    assert rows[-1][1] == "dash:7" and deducts[-1] == (7, 3, "usage_deduct_dash")       # 没打标记：照旧
    with usage_tracker.background():
        await usage_tracker._persist("", "kb_context", 10, 5, 0, pts=3, cost_micro=9, model="haiku55", ent_fallback=7)
    assert rows[-1][1] == "ent:7" and rows[-1][-1] == 7                                    # 用量行：后台前缀 + 企业号
    assert deducts[-1] == (7, 3, "usage_deduct_dash")                                     # 扣分：同一家企业、同样的分
    assert usage_tracker._bg_now() is False                                               # with 块外清掉
    with usage_tracker.background():
        await usage_tracker._persist("ou_x", "kb_context", 1, 1, 0, pts=1, cost_micro=1, model="m")
    assert rows[-1][1] == "ou_x"                                                          # 有发起人的永远按人


def test_成本面板_后台前缀算后台_网页会话与发起人算人() -> None:
    assert d._cost_is_human("ent:7") is False and d._cost_is_human("") is False
    assert d._cost_is_human("dash:7") is True and d._cost_is_human("ou_abc") is True


async def test_记账那一刻的标记随落库任务带过去_各后台入口都打了标记(monkeypatch):
    seen: list[bool] = []

    async def _persist(*a: Any, **k: Any) -> None:
        seen.append(usage_tracker._bg_now())
    monkeypatch.setattr(usage_tracker, "_persist", _persist)
    from poc_pharma.shared import points
    monkeypatch.setattr(points, "is_projection_client", lambda: True)    # 不碰中央余额水位
    resp = SimpleNamespace(usage=SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0,
                                                 cache_creation_input_tokens=0), model="m")
    tok = current_chat_id.set("dash:7:kb_context")
    try:
        with usage_tracker.background():
            usage_tracker.record(resp, "kb_context")
        usage_tracker.record(resp, "kb_context")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    finally:
        current_chat_id.reset(tok)
    assert seen == [True, False]
    # 段落背景的记账段 / 资料精读重排 / 简历补打 / 音视频孤儿重排都在自己的上下文里打了后台标记
    from poc_pharma.shared import kb_contextual
    with kb_contextual._bill_to(7):
        assert usage_tracker._bg_now() is True and current_chat_id.get() == "dash:7:kb_context"
    assert usage_tracker._bg_now() is False
    import inspect

    from poc_pharma.shared import kb_vision, selfheal
    assert "usage_tracker.mark_background()" in inspect.getsource(kb_vision._requeued)
    assert "usage_tracker.mark_background()" in inspect.getsource(selfheal.rescore_batch)
    assert "unmark_background(btok)" in inspect.getsource(selfheal.rescore_batch)


# ═════════════ 3. 音视频孤儿重排按资料自己的企业计费 ═════════════
async def test_孤儿重排_任务按标记里的企业重新钉_不继承清点它的请求(monkeypatch, tmp_path):
    import os

    from poc_pharma.shared import kb_media, operator_context
    p = tmp_path / "kbm_x.mp4"
    p.write_bytes(b"x")
    monkeypatch.setattr(kb_media, "_is_spill_file", lambda path: True)
    monkeypatch.setattr(kb_media, "REQUEUED_TOTAL", kb_media.REQUEUED_TOTAL)   # 本进程计数用完还原
    seen: list[dict[str, Any]] = []

    async def _tx(scope: str, name: str, *a: Any, **k: Any) -> None:
        seen.append({"chat": current_chat_id.get(), "op": operator_context.current_operator.get(),
                     "uid": operator_context.current_web_uid.get(), "eid": runtime_flags._current_eid.get(),
                     "bg": usage_tracker._bg_now(), "kw_eid": k.get("eid")})
    monkeypatch.setattr(kb_media, "transcribe_and_ingest", _tx)
    from poc_pharma.shared import selfheal
    monkeypatch.setattr(selfheal, "note", AsyncMock())

    class _R:
        async def set(self, *a: Any, **k: Any) -> bool:
            return True
    # 清点它的是 A 企业（5）的上传请求：发起人 ou_a、会话 dash:5:...、企业视角 5
    ctx = contextvars.copy_context()

    async def _as_a(meta: dict[str, Any], scope: str) -> bool:
        operator_context.current_operator.set("ou_a")
        operator_context.current_web_uid.set("55")
        current_chat_id.set("dash:5:55:up")
        runtime_flags.set_request_eid(5)
        return await kb_media._requeue_orphan(_R(), f"{scope}|v.mp4", scope, "v.mp4", meta)

    meta_b = {"path": str(p), "retries": 0, "by": "ou_b", "spec": {"eid": 8}}
    assert await asyncio.get_running_loop().create_task(_as_a(meta_b, "internal:8"), context=ctx)
    meta_c = {"path": str(p), "retries": 0, "by": "", "spec": {}}                       # 标记里没企业：取库名末尾
    assert await asyncio.get_running_loop().create_task(_as_a(meta_c, "internal:9"), context=contextvars.copy_context())
    meta_d = {"path": str(p), "retries": 0, "by": "", "spec": {}}                       # 都认不出 → 系统口径（清空）
    assert await asyncio.get_running_loop().create_task(_as_a(meta_d, "internal"), context=contextvars.copy_context())
    for _ in range(5):
        await asyncio.sleep(0)
    assert seen[0] == {"chat": "dash:8:sys", "op": "", "uid": "", "eid": 8, "bg": True, "kw_eid": 8}
    assert seen[1]["chat"] == "dash:9:sys" and seen[1]["eid"] == 9 and seen[1]["op"] == "" and seen[1]["bg"]
    assert seen[2]["chat"] == "" and seen[2]["eid"] is None and seen[2]["op"] == "" and seen[2]["uid"] == ""
    assert kb_media._orphan_eid({"eid": True}, "internal:3") == 3 and kb_media._orphan_eid(None, "x") == 0
    kb_media._INFLIGHT.discard(os.path.realpath(p))


def test_额度与红线模块仍不认原话覆盖_判定源码没碰() -> None:
    """永不下放：毛利闸 / 受管制品类 / 风控判定不调原话覆盖（覆盖只接在改价工具与报价·合同额度闸上）。"""
    import inspect

    from poc_pharma.shared import margin_gate, risk_control, rx_categories
    for mod in (margin_gate, risk_control, rx_categories):
        src = inspect.getsource(mod)
        assert "original_cover" not in src and "decided_by_boss" not in src
    assert "original_covers(**cover)" in inspect.getsource(qg.doc_gate)
    assert "_covered(cover)" in inspect.getsource(pad._gate)
    src = inspect.getsource(pad._gate)
    assert src.index("if role == \"boss\":") < src.index("_covered(cover)") < src.index("quota_gate.price_quota")
