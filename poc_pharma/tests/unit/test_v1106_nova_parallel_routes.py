# ruff: noqa: N802  （中文测试名·与 pyproject 里同类测试文件的豁免同口径）
"""Nova 同轮并行派工行为锁。

改前：Nova 一轮派三位同事是排队一个个办（逐个 await）。现在：
- 第一段按原顺序逐个判定（风控 / Jev / 核销 / 改派原文 / 建单——逻辑与顺序原样）；
- 第二段相邻的转派并成一批同时办（上限 NOVA_PARALLEL_ROUTES·默认 3），其它工具是分隔点、按原顺序单独办；
- 一批只有一件 / NOVA_PARALLEL_ROUTES=1 → 本任务里直接办，与改前逐字节一致。

锁住：真并发（总耗时≈最慢那件）、回执顺序与 tool_use 一致、一件失败不拖垮其它、被拦的不执行、
核销放行只给对的那一件（并发下不串）、非转派工具仍串行且是分隔点、并发上限、tool_results_text
（价格红线跨轮累积）与串行逐字节一致、副作用标记与产出文件带回、外层超时不留孤儿任务、同一位同事同轮两件不串 PDF、
转派描述新句子在而 schema 不动。
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from poc_pharma.shared import approval_gate as ag

BOSS_CHAT = "oc_boss_chat"
APPROVED = "给华东代理商安排 3 个点的返点，本月执行"

# 假同事的 PDF 路径与真 Aria 一样存在 contextvar 里（按任务隔离）——实例属性的写法并发下会串号
_PDF: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar("t1106_pdf", default=None)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    """记忆/交接/时钟类开关关（单测无 Redis/DB）；Jev 与人设配置中继清掉；入口澄清门桩掉。"""
    for k in ("FF_CHAT_MEMORY", "FF_CONVO_ARCHIVE", "FF_MEMORY_CONTEXT", "FF_MEMORY_ROUTER",
              "FF_SEMCACHE", "FF_AUTO_MEMORY", "FF_CLOCK_CONTEXT", "FF_HANDOFF_CONTEXT"):
        monkeypatch.setenv(k, "0")
    for k in ("TYPESAFE_API_KEY", "SOUL_REMOTE_URL", "NOVA_PARALLEL_ROUTES"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr("poc_pharma.agents.orchestrator.agent.query_product",
                        AsyncMock(return_value={"needs_clarification": False}))
    yield


# ══════════════ 工具：假 LLM / 假同事 / 记录器 ══════════════

def _resp(stop: str, blocks):
    r = MagicMock()
    r.stop_reason = stop
    r.content = blocks
    r.usage = None
    return r


def _tu(i: int, name: str, inp: dict) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=f"tu{i}", name=name, input=inp)


def _nova(*rounds: list[tuple[str, dict]], final: str = "已安排。"):
    """Nova：每个 rounds 元素是一轮里的工具调用，最后一轮收口说人话（final 为空=不说人话）。"""
    from poc_pharma.agents.orchestrator.agent import PharmaOrchestratorAgent
    seq: list[Any] = []
    n = 0
    for calls in rounds:
        blocks = []
        for name, inp in calls:
            blocks.append(_tu(n, name, inp))
            n += 1
        seq.append(_resp("tool_use", blocks))
    seq.append(_resp("end_turn", [SimpleNamespace(type="text", text=final)] if final else []))
    client = AsyncMock()
    client.messages.create = AsyncMock(side_effect=seq)
    return PharmaOrchestratorAgent(client), client


class _Log:
    """记事件顺序 + 同时在办的件数（峰值）。"""

    def __init__(self) -> None:
        self.events: list[str] = []
        self.inflight = 0
        self.peak = 0
        self.tasks: list[Any] = []

    def start(self, who: str) -> None:
        self.events.append(f"{who}:start")
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        self.tasks.append(asyncio.current_task())

    def end(self, who: str) -> None:
        self.events.append(f"{who}:end")
        self.inflight -= 1


class _Worker:
    """假同事：按 task 里的标记决定睡多久 / 回什么 / 出什么 PDF；记录收到的消息与当时的放行标记。"""

    def __init__(self, name: str, log: _Log, *, delay: float = 0.2, fail: bool = False,
                 side_effect: bool = False, out_file: str = "", reply: str = "") -> None:
        self.name, self.log, self.delay, self.fail = name, log, delay, fail
        self.side_effect, self.out_file, self.reply = side_effect, out_file, reply
        self.inbox: list[str] = []
        self.seen_clear: list[tuple[str, bool]] = []   # (contextvar 原值, dispatch_cleared(APPROVED))
        self.cancelled = False

    async def ask(self, task: str, clarify: bool = True, content_blocks=None, **_kw) -> str:
        self.inbox.append(task)
        tag = task.split("【回执要求】")[0].strip()
        self.log.start(f"{self.name}[{tag}]")
        self.seen_clear.append((ag._DISPATCH_CLEARED.get(), ag.dispatch_cleared(APPROVED)))
        try:
            await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        # 睡醒再看一眼：别的件此刻正在自己的放行窗里——这里也不许看到
        self.seen_clear.append((ag._DISPATCH_CLEARED.get(), ag.dispatch_cleared(APPROVED)))
        if self.fail:
            self.log.end(f"{self.name}[{tag}]")
            raise RuntimeError("worker boom")
        _PDF.set([f"/out/{self.name}-{tag}.pdf"])
        if self.side_effect:
            from poc_pharma.shared.llm_retry import mark_side_effect
            mark_side_effect()
        if self.out_file:
            from poc_pharma.shared import output_files
            output_files.record(self.out_file)
        self.log.end(f"{self.name}[{tag}]")
        return self.reply or f"{self.name} 办完：{tag}"

    def take_last_pdf_paths(self) -> list[str]:
        return list(_PDF.get() or [])


def _team(nova, log: _Log, **over: dict) -> dict[str, _Worker]:
    ws = {k: _Worker(k, log, **over.get(k, {})) for k in ("aria", "iris", "atlas")}
    nova.workers.update(ws)
    return ws


def _receipts(client, call_idx: int = 1) -> list[dict]:
    """第 call_idx 次 LLM 请求里 Nova 看到的回执（最后一条 user 消息里的 tool_result JSON）。"""
    msgs = client.messages.create.await_args_list[call_idx].kwargs["messages"]
    return [json.loads(tr["content"]) for tr in msgs[-1]["content"]]


def _ids(client, call_idx: int = 1) -> list[str]:
    msgs = client.messages.create.await_args_list[call_idx].kwargs["messages"]
    return [tr["tool_use_id"] for tr in msgs[-1]["content"]]


THREE = [("route_to_aria", {"task": "给老客户王总出一份报价"}),
         ("route_to_iris", {"task": "查一下客户李四的跟进记录"}),
         ("route_to_atlas", {"task": "看看本月库存"})]


# ══════════════ 真并发 + 顺序 ══════════════

async def test_同轮三个转派真并发_总耗时约等于最慢那件():
    nova, _client = _nova(THREE)
    log = _Log()
    _team(nova, log, aria={"delay": 0.3}, iris={"delay": 0.3}, atlas={"delay": 0.3})
    t0 = time.monotonic()
    reply = await nova._ask_once("报价、跟进、库存一起看看", session_id=BOSS_CHAT)
    took = time.monotonic() - t0
    assert reply == "已安排。"
    assert log.peak == 3, log.events
    assert 0.29 <= took < 0.75, f"三件各 0.3 秒，排队要 0.9 秒，同时办应≈0.3 秒：实际 {took:.2f}"
    me = asyncio.current_task()
    assert all(t is not me for t in log.tasks), "并发的每件在自己的任务里办"


async def test_回执顺序与tool_use一致_先派的最慢也排第一():
    nova, client = _nova(THREE, final="")   # 末轮不说人话 → 用专员回复按顺序转述兜底
    log = _Log()
    _team(nova, log, aria={"delay": 0.3}, iris={"delay": 0.15}, atlas={"delay": 0.01})
    sent = AsyncMock()
    nova._send_to_feishu = sent
    reply = await nova._ask_once("三件事一起办", feishu_chat_id="oc_x", session_id=BOSS_CHAT)
    # 完成顺序是 atlas → iris → aria，回执顺序仍按派的顺序
    assert [e for e in log.events if e.endswith(":end")][0].startswith("atlas")
    assert _ids(client) == ["tu0", "tu1", "tu2"]
    rc = _receipts(client)
    assert [r["worker"] for r in rc] == ["aria", "iris", "atlas"]
    assert all(r["ok"] is True for r in rc)
    assert reply == "\n\n".join(r["reply"] for r in rc), "worker_replies 按派工顺序拼"
    assert sent.await_args.args[2] == ["/out/aria-给老客户王总出一份报价.pdf",
                                       "/out/iris-查一下客户李四的跟进记录.pdf",
                                       "/out/atlas-看看本月库存.pdf"], "pdf_paths 按派工顺序收"


async def test_同一位同事同轮两件_pdf与回复不串号():
    nova, client = _nova([("route_to_aria", {"task": "出甲客户报价"}),
                          ("route_to_aria", {"task": "出乙客户报价"})])
    log = _Log()
    _team(nova, log, aria={"delay": 0.1})
    await nova._ask_once("甲乙两家各出一份报价", session_id=BOSS_CHAT)
    assert log.peak == 2
    r1, r2 = _receipts(client)
    assert r1["pdf_paths"] == ["/out/aria-出甲客户报价.pdf"] and "甲" in r1["reply"]
    assert r2["pdf_paths"] == ["/out/aria-出乙客户报价.pdf"] and "乙" in r2["reply"]


# ══════════════ 失败与拦截 ══════════════

async def test_一件失败不拖垮其它_失败的回结构化失败回执():
    nova, client = _nova(THREE)
    log = _Log()
    _team(nova, log, iris={"delay": 0.05, "fail": True})
    reply = await nova._ask_once("三件事一起办", session_id=BOSS_CHAT)
    assert reply == "已安排。"
    a, i, t = _receipts(client)
    assert a["ok"] is True and t["ok"] is True
    assert i["ok"] is False and "RuntimeError" in i["error"] and i["next_step"]
    assert "boom" not in json.dumps(i, ensure_ascii=False), "异常原文不给模型"


async def test_run_route本身抛错_只记那一件失败_其它照常(monkeypatch):
    from poc_pharma.agents.orchestrator import agent as nova_mod
    real = nova_mod.run_route

    async def _flaky(name, inp, workers, **kw):
        if name == "route_to_iris":
            await asyncio.sleep(0.02)
            raise ConnectionError("内部主机名 db.internal:5432")
        return await real(name, inp, workers, **kw)
    monkeypatch.setattr(nova_mod, "run_route", _flaky)
    nova, client = _nova(THREE)
    log = _Log()
    ws = _team(nova, log)
    await nova._ask_once("三件事一起办", session_id=BOSS_CHAT)
    a, i, t = _receipts(client)
    assert a["ok"] is True and t["ok"] is True
    assert i == {"ok": False, "worker": "iris", "error": "同事服务暂时没接住（ConnectionError）",
                 "next_step": i["next_step"]}
    assert "db.internal" not in json.dumps(i, ensure_ascii=False)
    assert len(ws["aria"].inbox) == 1 and len(ws["atlas"].inbox) == 1


async def test_被风控拦的不执行_其余两件照常同时办():
    nova, client = _nova([("route_to_aria", {"task": "给老客户王总出一份报价"}),
                          ("route_to_iris", {"task": "给代理商安排 5 个点返点"}),
                          ("route_to_atlas", {"task": "看看本月库存"})])
    log = _Log()
    ws = _team(nova, log, aria={"delay": 0.2}, atlas={"delay": 0.2})
    await nova._ask_once("三件事一起办", session_id=BOSS_CHAT)
    assert ws["iris"].inbox == [], "被拦的一个字都不派"
    assert log.peak == 2, "被拦的不执行、也不打断前后两件的同一批"
    a, i, t = _receipts(client)
    assert a["ok"] is True and t["ok"] is True
    assert i["ok"] is False and "风控拦截" in i and i["已派工"] is False


# ══════════════ 核销放行只给对的那一件 ══════════════

async def test_核销放行只给对的那一件_并发下不串(monkeypatch):
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(ag, "_schema_ready", True)
    calls: list[tuple] = []

    async def _consume(chat_id, task):
        calls.append(("consume", task))
        if chat_id == BOSS_CHAT and task == APPROVED:
            return {"ticket_id": 7, "status": "CONSUMED", "task_text": APPROVED}
        return None

    async def _attach(reason, *, agent, task, chat_id=""):
        calls.append(("attach", task))
        return reason + "\n已自动提交审批单 #NEW"
    monkeypatch.setattr(ag, "consume_approved", _consume)
    monkeypatch.setattr(ag, "attach_approval_ticket", _attach)
    # 被批的那件先派、睡得最久：它整段放行窗期间，另两件都在跑
    nova, client = _nova([("route_to_aria", {"task": APPROVED}),
                          ("route_to_iris", {"task": "查一下客户李四的跟进记录"}),
                          ("route_to_atlas", {"task": "看看本月库存"})])
    log = _Log()
    ws = _team(nova, log, aria={"delay": 0.3}, iris={"delay": 0.1}, atlas={"delay": 0.1})
    await nova._ask_once(APPROVED, session_id=BOSS_CHAT)
    assert log.peak == 3
    assert ws["aria"].seen_clear == [(APPROVED, True), (APPROVED, True)], "批过的那件始终带放行标记"
    for k in ("iris", "atlas"):
        assert ws[k].seen_clear == [("", False), ("", False)], f"{k} 蹭到了别人的放行标记"
    assert not [c for c in calls if c[0] == "attach"], calls
    assert ag._DISPATCH_CLEARED.get() == "", "派工结束标记不泄到 Nova 本任务"
    assert all(r["ok"] is True for r in _receipts(client))


async def test_原话核销每轮只此一次_顺序与改前一致(monkeypatch):
    """两件都被拦、都靠用户原话核销：只有先出现的那件放行（改派原文），第二件照常建单不执行。"""
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(ag, "_schema_ready", True)
    calls: list[tuple] = []

    async def _consume(chat_id, task):
        calls.append(("consume", task))
        if task == APPROVED:
            return {"ticket_id": 7, "status": "CONSUMED", "task_text": APPROVED}
        return None

    async def _attach(reason, *, agent, task, chat_id=""):
        calls.append(("attach", task))
        return reason
    monkeypatch.setattr(ag, "consume_approved", _consume)
    monkeypatch.setattr(ag, "attach_approval_ticket", _attach)
    nova, client = _nova([("route_to_aria", {"task": "给华北代理商 8 个点返点"}),
                          ("route_to_iris", {"task": "给华南代理商 20 个点返点"})])
    log = _Log()
    ws = _team(nova, log)
    await nova._ask_once(APPROVED, session_id=BOSS_CHAT)
    assert len(ws["aria"].inbox) == 1 and APPROVED in ws["aria"].inbox[0]
    assert ws["iris"].inbox == []
    assert calls == [("consume", "给华北代理商 8 个点返点"), ("consume", APPROVED),
                     ("consume", "给华南代理商 20 个点返点"), ("attach", "给华南代理商 20 个点返点")]
    r1, r2 = _receipts(client)
    assert r1["ok"] is True and "审批单原文" in r1["说明"]
    assert r2["ok"] is False and "风控拦截" in r2


# ══════════════ 非转派工具：串行、是分隔点 ══════════════

async def test_非转派工具仍串行_且是分隔点(monkeypatch):
    log = _Log()

    async def _proj(name, inp):
        log.start(name)
        await asyncio.sleep(0.05)
        log.end(name)
        return {"ok": True, "reply": f"{name} 办好"}
    monkeypatch.setattr("poc_pharma.agents.orchestrator.agent.run_project_tool", _proj)
    nova, client = _nova([("route_to_aria", {"task": "甲"}),
                          ("update_project_progress", {"project": "华东铺货", "status": "进行中"}),
                          ("route_to_iris", {"task": "乙"}),
                          ("route_to_atlas", {"task": "丙"}),
                          ("list_project_progress", {}),
                          ("flow_status", {})])
    _team(nova, log, aria={"delay": 0.05}, iris={"delay": 0.1}, atlas={"delay": 0.1})
    await nova._ask_once("一堆事", session_id=BOSS_CHAT)
    ev = log.events
    assert ev[:4] == ["aria[甲]:start", "aria[甲]:end",
                      "update_project_progress:start", "update_project_progress:end"], ev
    assert set(ev[4:6]) == {"iris[乙]:start", "atlas[丙]:start"}, "分隔点之后的相邻两件同时开始"
    assert set(ev[6:8]) == {"iris[乙]:end", "atlas[丙]:end"}
    assert ev[8:] == ["list_project_progress:start", "list_project_progress:end",
                      "flow_status:start", "flow_status:end"], "项目类工具一件一件办"
    assert log.peak == 2
    assert _ids(client) == [f"tu{i}" for i in range(6)]


# ══════════════ 并发上限 ══════════════

FOUR = THREE + [("route_to_aria", {"task": "再出一份价目表"})]


@pytest.mark.parametrize("env,peak", [(None, 3), ("2", 2), ("abc", 3), ("0", 1), ("8", 4)])
async def test_并发上限生效(monkeypatch, env, peak):
    if env is not None:
        monkeypatch.setenv("NOVA_PARALLEL_ROUTES", env)
    nova, client = _nova(FOUR)
    log = _Log()
    _team(nova, log, aria={"delay": 0.1}, iris={"delay": 0.1}, atlas={"delay": 0.1})
    await nova._ask_once("四件事", session_id=BOSS_CHAT)
    assert log.peak == peak, log.events
    assert len(_receipts(client)) == 4 and all(r["ok"] for r in _receipts(client))


async def test_上限为1_回到本任务里逐个办(monkeypatch):
    monkeypatch.setenv("NOVA_PARALLEL_ROUTES", "1")
    nova, _client = _nova(THREE)
    log = _Log()
    _team(nova, log, aria={"delay": 0.01}, iris={"delay": 0.01}, atlas={"delay": 0.01})
    await nova._ask_once("三件事", session_id=BOSS_CHAT)
    me = asyncio.current_task()
    assert log.peak == 1 and all(t is me for t in log.tasks), "应急回退=与改前一样在本任务里办"


async def test_一批只有一件_在本任务里直接办():
    nova, _client = _nova([("route_to_aria", {"task": "出报价"})])
    log = _Log()
    _team(nova, log, aria={"delay": 0.01})
    await nova._ask_once("出报价", session_id=BOSS_CHAT)
    assert log.tasks == [asyncio.current_task()], "单件派工与改前逐字节同路"


# ══════════════ 价格红线：tool_results_text 跨轮累积与串行逐字节一致 ══════════════

def _rx_rounds():
    return ([("route_to_aria", {"task": "查甲品价格"}), ("route_to_iris", {"task": "查客户乙"}),
             ("route_to_atlas", {"task": "看库存"})],
            [("route_to_iris", {"task": "再查客户丙"}), ("route_to_atlas", {"task": "再看库存"})])


async def _run_rx(monkeypatch, env: str) -> tuple[str, str]:
    monkeypatch.setenv("NOVA_PARALLEL_ROUTES", env)
    from poc_pharma.agents.orchestrator import agent as nova_mod
    seen: list[str] = []
    real = nova_mod.filter_rx_price

    def _spy(result, tool_results_text):
        seen.append(tool_results_text)
        return real(result, tool_results_text)
    monkeypatch.setattr(nova_mod, "filter_rx_price", _spy)
    nova, _client = _nova(*_rx_rounds(), final="甲品单价 ¥88")
    log = _Log()
    _team(nova, log, aria={"delay": 0.05, "reply": "甲品 is_prescription compliance_note 价格不公开"},
          iris={"delay": 0.02}, atlas={"delay": 0.01})
    reply = await nova._ask_once("查价、查客户、看库存", session_id=BOSS_CHAT)
    return reply, seen[0]


async def test_tool_results_text累积_并发与串行逐字节一致_价格红线照拦(monkeypatch):
    from poc_pharma.shared.rx_filter import _RX_SAFE_REPLY
    par_reply, par_text = await _run_rx(monkeypatch, "3")
    ser_reply, ser_text = await _run_rx(monkeypatch, "1")
    assert par_text == ser_text, "并发收回执不改变价格红线判定材料（顺序/内容逐字节一致）"
    assert par_text.count('"worker"') == 5, "两轮五件回执全部累积"
    assert par_reply == ser_reply == _RX_SAFE_REPLY, "任一件带受管制标记 → 末轮价格照拦"


# ══════════════ 副作用标记 / 产出文件带回本任务 ══════════════

async def test_副作用标记与产出文件_从并发子任务带回():
    from poc_pharma.shared import llm_retry, output_files
    nova, _client = _nova(THREE)
    log = _Log()
    _team(nova, log, aria={"delay": 0.2, "side_effect": True, "out_file": "/out/a.pdf"},
          iris={"delay": 0.01, "out_file": "/out/i.docx"}, atlas={"delay": 0.1})
    llm_retry._SIDE_EFFECTS.set(False)
    output_files.reset()
    await nova._ask_once("三件事", session_id=BOSS_CHAT)
    assert llm_retry._SIDE_EFFECTS.get() is True, "任一件写了台账/出了文件 → 外层不整体重跑"
    assert output_files._FILES.get() == ["/out/a.pdf", "/out/i.docx"], "产出文件按派工顺序并回"
    output_files.reset()


async def test_没有副作用_标记不被凭空置位():
    from poc_pharma.shared import llm_retry, output_files
    nova, _client = _nova(THREE)
    _team(nova, _Log(), aria={"delay": 0.01}, iris={"delay": 0.01}, atlas={"delay": 0.01})
    llm_retry._SIDE_EFFECTS.set(False)
    output_files.reset()
    await nova._ask_once("三件事", session_id=BOSS_CHAT)
    assert llm_retry._SIDE_EFFECTS.get() is False
    assert output_files._FILES.get() is None


# ══════════════ 外层超时：各件随之取消 ══════════════

async def test_外层超时_并发各件一并取消_不留孤儿任务():
    nova, _client = _nova(THREE)
    log = _Log()
    ws = _team(nova, log, aria={"delay": 5}, iris={"delay": 5}, atlas={"delay": 5})
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.2):
            await nova._ask_once("三件事", session_id=BOSS_CHAT)
    await asyncio.sleep(0)
    assert all(w.cancelled for w in ws.values())
    assert all(t.done() for t in log.tasks)


# ══════════════ 转派描述 ══════════════

def test_转派描述补了同轮同时办与先后接力_schema不动():
    from poc_pharma.agents.orchestrator.tool_runner import ROUTE_TOOLS
    for t in ROUTE_TOOLS:
        sc = t["input_schema"]
        assert sc["type"] == "object" and sc["required"] == ["task"] and set(sc["properties"]) == {"task"}
        assert set(sc["properties"]["task"]) == {"type", "description"}
        d = t["description"]
        if t["name"] == "route_to_concierge":
            assert "同时调用多个转派工具" not in d
            continue
        assert "互不依赖的几件事可以在同一轮同时调用多个转派工具（会同时办）" in d
        assert "拿到回执后再派下一件，并把前一件的结果写进下一件的 task" in d
        assert '"' not in d
