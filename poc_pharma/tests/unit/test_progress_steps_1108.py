"""对话中枢「一步步显示进度」。

钉死：
① 咽喉：各同事 run_tool 计时起点 tool_begin + signals.record_tool_result 里 tool_end——Nova/Aria/Iris/Atlas/Esther + Argus 都覆盖；
② 标签全部来自固定表，表外文字（工具名、入参、价格、用户原话）一律丢弃；Ann 不发；
③ 派工 / 并发派工（上下文副本）/ 计算沙箱的事件顺序；没有订阅时零副作用；
④ 管道：同事 /ask_stream 带头才发 progress 帧、不带头帧序不变；main 出口再查一次；ask-multi 单任务 / 多任务按件号转发；
⑤ 前端两个对话界面接上、三语齐全；进行中的步骤不持久化，定稿的「用了 N 步」随对话保存。
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import re
import types
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import progress
from poc_pharma.tests.unit._stable import stable

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"
SRC = ROOT / "frontend" / "src"


class _Rec:
    """订阅回调：收下所有事件。"""

    def __init__(self) -> None:
        self.evts: list[dict[str, Any]] = []

    def __call__(self, evt: dict[str, Any]) -> None:
        self.evts.append(evt)

    def brief(self) -> list[tuple[str, str, str, str]]:
        return [(e["kind"], e["phase"], e["label"], e["who"]) for e in self.evts]


def _subscribed(fn):
    """在全新的上下文里挂订阅跑同步的 fn，返回收到的事件。"""
    rec = _Rec()

    def _run():
        _sink, tok = progress.attach(rec)
        try:
            return fn()
        finally:
            progress.detach(tok)
    contextvars.Context().run(_run)
    return rec


async def _asubscribed(coro_fn) -> _Rec:
    rec = _Rec()
    _sink, tok = progress.attach(rec)
    try:
        await coro_fn()
    finally:
        progress.detach(tok)
    return rec


# ═══════════════ ① 没有订阅：零副作用 ═══════════════
def test_没订阅_所有发事件函数都是空操作_不碰上下文变量() -> None:
    def _run() -> None:
        progress.think("cockpit")
        progress.replying("cockpit")
        progress.tool_begin("sales", "lookup_price")
        progress.tool_end("sales", "lookup_price", True)
        assert progress.route_begin("atlas") == 0
        progress.route_end(0, "atlas", True)
        assert progress.compute_begin(1) == 0
        progress.compute_end(0, 1, False, will_retry=True)
        ctx = contextvars.copy_context()
        assert progress._OPEN not in ctx and progress._SINK not in ctx   # 一个上下文变量都没设过
    contextvars.Context().run(_run)


def test_永不抛_回调自己炸了也不影响() -> None:
    def _boom(evt: dict[str, Any]) -> None:
        raise RuntimeError("推送通道坏了")

    def _run() -> None:
        _s, tok = progress.attach(_boom)
        progress.tool_begin("sales", "lookup_price")
        progress.tool_end("sales", "lookup_price", True)
        assert progress.compute_begin(1) > 0
        progress.detach(tok)
    contextvars.Context().run(_run)


# ═══════════════ ② 出口检查：只放行固定表 ═══════════════
def _evt(**kw: Any) -> dict[str, Any]:
    base = {"id": 3, "kind": "tool", "phase": "start", "label": "查价格", "who": "Aria", "x": "", "n": 0, "ts": 1.0}
    base.update(kw)
    return base


def test_出口检查_合法事件原样放行且只留固定键() -> None:
    out = progress.sanitize({**_evt(), "task": "给康明报价 128 元", "tool": "lookup_price", "input": {"q": 1}})
    assert out == {"id": 3, "kind": "tool", "phase": "start", "label": "查价格", "who": "Aria", "x": "", "n": 0, "ts": 1.0}


@pytest.mark.parametrize("bad", [
    _evt(label="lookup_price"),                         # 工具名
    _evt(label="查价格 维C 128元"),                      # 夹带用户数据 / 价格
    _evt(label="帮老板查一下康明的报价"),                 # 任务原文
    _evt(kind="tool", label="计算中（第 {n} 次）", n=1),  # 种类与标签对不上
    _evt(kind="route", label="转给 {x}", x=""),          # 占位没有值
    _evt(kind="route", label="转给 {x}", x="康明医药"),   # 名字不在花名册
    _evt(who="王老板"),                                   # 同事名不在花名册
    _evt(who="Ann"),                                      # Ann 自己的步骤一律不出
    _evt(label="查价格", x="Atlas"),                       # 不带占位却塞了名字
    _evt(kind="compute", label="计算中（第 {n} 次）", n=0),
    _evt(kind="compute", label="计算中（第 {n} 次）", n=100),
    _evt(id=True), _evt(id=0), _evt(id="3"), _evt(n="1"),
    _evt(kind="magic"), _evt(phase="half"),
    "data", None, [1, 2],
])
def test_出口检查_表外一律丢弃(bad: Any) -> None:
    assert progress.sanitize(bad) is None


def test_允许的标签_全部来自固定表且不含工具名() -> None:
    from poc_pharma.shared.tool_labels import PROGRESS_EXTRA_LABELS, TOOL_LABELS
    allowed = progress.allowed_labels()
    assert set(TOOL_LABELS.values()) <= allowed and set(PROGRESS_EXTRA_LABELS.values()) <= allowed
    assert set(progress.FIXED_LABELS) <= allowed
    for lab in allowed:
        assert not re.search(r"[A-Za-z_]{3,}", lab.replace("{x}", "").replace("{n}", "").replace("AI", "").replace("VIP", "")), lab
    # 工具名没有人话名 → 统一说法（工具名绝不出容器）
    assert progress.tool_label("some_internal_tool_v2") == progress.LABEL_TOOL_OTHER
    assert progress.tool_label("lookup_price") == "查价格"


def test_每个工具都有人话名_没有的只能落到统一说法() -> None:
    """六位同事 + Argus 的全部工具：要么在固定表里，要么就是 route_to_*（转派走「转给 X」）。"""
    from poc_pharma.agents.argus import tools as argus_tools
    from poc_pharma.agents.client.tool_runner import TOOL_DISPATCH as C
    from poc_pharma.agents.cockpit.tool_runner import TOOL_DISPATCH as K
    from poc_pharma.agents.orchestrator.tool_runner import PROJECT_TOOL_NAMES, ROUTE_MAP
    from poc_pharma.agents.sales.tool_runner import TOOL_DISPATCH as S
    from poc_pharma.agents.secretary.tool_runner import _TOOL_FUNCS as M
    from poc_pharma.shared.tool_labels import progress_label
    names = set(S) | set(C) | set(K) | set(M) | set(PROJECT_TOOL_NAMES) | set(argus_tools.TOOL_NAMES)
    missing = sorted(n for n in names if not progress_label(n) and n not in ROUTE_MAP)
    assert not missing, missing


def test_能力权限页口径不变_表只是搬了家() -> None:
    from poc_pharma import dashboard_api
    from poc_pharma.shared import tool_labels
    assert dashboard_api._TOOL_LABELS is tool_labels.TOOL_LABELS
    assert not set(tool_labels.PROGRESS_EXTRA_LABELS) & set(tool_labels.TOOL_LABELS)   # 专用几项不进能力目录


# ═══════════════ ③ 咽喉：六位同事 + Argus 都覆盖 ═══════════════
RUNNERS = {"sales": "agents/sales/tool_runner.py", "client": "agents/client/tool_runner.py",
           "cockpit": "agents/cockpit/tool_runner.py", "secretary": "agents/secretary/tool_runner.py",
           "orchestrator": "agents/orchestrator/tool_runner.py"}


def test_源码_每个run_tool都在计时起点发开始_完成走signals咽喉() -> None:
    for agent, rel in RUNNERS.items():
        s = (PKG / rel).read_text(encoding="utf-8")
        assert f'progress.tool_begin("{agent}", tool_name)' in s, rel
        assert f'signals.record_tool_result("{agent}", tool_name' in s, rel
        i = s.index(f'progress.tool_begin("{agent}", tool_name)')
        assert s.index("_t0 = _time.monotonic()") < i, rel                    # 越权 / 未知工具早退的不发（不留半截步骤）
    sig = (PKG / "shared/signals.py").read_text(encoding="utf-8")
    seg = sig[sig.index("def record_tool_result("):]
    assert "progress.tool_end(agent, tool, _ok)" in seg[:2500]
    argus = (PKG / "agents/argus/agent.py").read_text(encoding="utf-8")
    assert "progress.tool_begin(USAGE_AGENT, name)" in argus and "progress.tool_end(USAGE_AGENT, name," in argus
    # Ann 自己的工具循环不接（对外面 / 对内同事面都不发）
    ann = (PKG / "agents/concierge/agent.py").read_text(encoding="utf-8")
    assert "progress." not in ann


async def _fake_tool(**kw: Any) -> dict[str, Any]:
    return {"ok": True, "rows": 3}


async def _bad_tool(**kw: Any) -> dict[str, Any]:
    raise ValueError("库连不上")


@pytest.mark.parametrize("agent,mod,tool,who", [
    ("sales", "poc_pharma.agents.sales.tool_runner", "query_product", "Aria"),
    ("client", "poc_pharma.agents.client.tool_runner", "analyze_customers", "Iris"),
    ("cockpit", "poc_pharma.agents.cockpit.tool_runner", "analyze_sales", "Atlas"),
    ("secretary", "poc_pharma.agents.secretary.tool_runner", "find_team_assets", "Esther"),
])
async def test_各同事run_tool_成功失败都成对发(monkeypatch, agent, mod, tool, who) -> None:
    import importlib
    m = importlib.import_module(mod)
    table = m._TOOL_FUNCS if agent == "secretary" else m.TOOL_DISPATCH
    monkeypatch.setitem(table, tool, _fake_tool)
    rec = await _asubscribed(lambda: m.run_tool(tool, {}))
    assert rec.brief() == [("tool", "start", progress.tool_label(tool), who), ("tool", "ok", progress.tool_label(tool), who)]
    assert rec.evts[0]["id"] == rec.evts[1]["id"]
    monkeypatch.setitem(table, tool, _bad_tool)
    rec = await _asubscribed(lambda: m.run_tool(tool, {}))
    assert [e["phase"] for e in rec.evts] == ["start", "fail"]
    for e in rec.evts:
        assert "库连不上" not in json.dumps(e, ensure_ascii=False) and tool not in json.dumps(e)


async def test_Nova自己办的工具_也成对发(monkeypatch) -> None:
    from poc_pharma.agents.orchestrator import tool_runner as tr

    async def _inner(name: str, inp: dict[str, Any]) -> dict[str, Any]:
        return {"projects": [], "count": 0}
    monkeypatch.setattr(tr, "_run_project_tool_inner", _inner)
    rec = await _asubscribed(lambda: tr.run_project_tool("list_project_progress", {}))
    assert rec.brief() == [("tool", "start", "查项目看板", "Nova"), ("tool", "ok", "查项目看板", "Nova")]


async def test_Argus的工具循环_也成对发(monkeypatch) -> None:
    from poc_pharma.agents.argus import agent as ag
    from poc_pharma.agents.argus import tools as at

    async def _yes(eid: Any) -> bool:
        return True

    async def _sp() -> str:
        return "你是安全值守。"

    async def _names(eid: Any) -> dict[int, str]:
        return {}

    async def _run(name: str, args: dict[str, Any], *, eid: Any, names: dict[int, str]) -> str:
        return json.dumps({"概况": "正常"}, ensure_ascii=False)

    async def _fin(answer: str, names: dict[int, str]) -> str:
        return answer

    class _Blk:
        def __init__(self, **kw: Any) -> None:
            self.__dict__.update(kw)

    class _Msgs:
        def __init__(self) -> None:
            self.n = 0

        async def create(self, **kw: Any) -> Any:
            self.n += 1
            if self.n == 1:
                return types.SimpleNamespace(stop_reason="tool_use", content=[
                    _Blk(type="tool_use", name="security_overview", input={}, id="t1")])
            return types.SimpleNamespace(stop_reason="end_turn", content=[_Blk(type="text", text="一切正常。")])

    monkeypatch.setattr(ag, "_points_ok", _yes)
    monkeypatch.setattr(ag, "load_system_prompt", _sp)
    monkeypatch.setattr(at, "staff_names", _names)
    monkeypatch.setattr(at, "run_tool", _run)
    monkeypatch.setattr(ag, "finalize", _fin)
    monkeypatch.setattr(ag, "_audit", lambda *a, **k: None)
    cli = types.SimpleNamespace(messages=_Msgs())
    out: dict[str, Any] = {}

    async def _go() -> None:
        out.update(await ag.ask("现在安全吗", user={"role": "boss", "enterprise_id": 1, "user_id": 1},
                                channel="dashboard", client=cli))
    rec = await _asubscribed(_go)
    assert out["answer"] == "一切正常。"
    assert rec.brief() == [("tool", "start", "查看安全概况", "Argus"), ("tool", "ok", "查看安全概况", "Argus")]


def test_Ann不发_工具与开始想都静默() -> None:
    def _go() -> None:
        progress.think("concierge")
        progress.replying("concierge")
        progress.tool_begin("concierge", "search_knowledge_base")
        progress.tool_end("concierge", "search_knowledge_base", True)
    assert _subscribed(_go).evts == []
    from poc_pharma.shared import signals
    assert _subscribed(lambda: signals.record_tool_result("concierge", "search_knowledge_base", {"ok": 1})).evts == []
    # Ann 的服务不走 service_base、没有流式端点（对外面绝不发）；service_base 对她也不挂订阅
    cs = (PKG / "agents/concierge/service.py").read_text(encoding="utf-8")
    assert '"/ask_stream"' not in cs and "progress" not in cs
    sb = (PKG / "shared/service_base.py").read_text(encoding="utf-8")
    assert "agent_name not in _progress.SILENT_AGENTS" in sb


def test_转派和计算_不重复发通用工具步骤() -> None:
    def _go() -> None:
        progress.tool_begin("orchestrator", "route_to_atlas")
        progress.tool_end("orchestrator", "route_to_atlas", True)
        progress.tool_begin("cockpit", "compute_sandbox")
        progress.tool_end("cockpit", "compute_sandbox", True)
    assert _subscribed(_go).evts == []


def test_同一工具嵌套与交错_按本上下文最近一个配对() -> None:
    def _go() -> None:
        progress.tool_begin("cockpit", "analyze_sales")
        progress.tool_begin("cockpit", "analyze_inventory")
        progress.tool_end("cockpit", "analyze_inventory", False)
        progress.tool_end("cockpit", "analyze_sales", True)
        progress.tool_end("cockpit", "analyze_sales", True)   # 多出来的完成：找不到开始 → 不发
    rec = _subscribed(_go)
    ids = [(e["label"], e["phase"], e["id"]) for e in rec.evts]
    assert ids == [("销售分析", "start", 1), ("库存分析", "start", 2), ("库存分析", "fail", 2), ("销售分析", "ok", 1)]


# ═══════════════ ④ 派工 / 并发派工 / 计算沙箱的顺序 ═══════════════
class _Worker:
    """进程内同事替身：ask() 里像真同事一样用两项能力（开始 + signals 完成）。"""

    def __init__(self, agent: str, tools: list[str], delay: float = 0.0) -> None:
        self.agent, self.tools, self.delay = agent, tools, delay

    async def ask(self, task: str, **kw: Any) -> str:
        from poc_pharma.shared import signals
        for t in self.tools:
            progress.tool_begin(self.agent, t)
            await asyncio.sleep(self.delay)
            signals.record_tool_result(self.agent, t, {"ok": True})
        return f"{self.agent} 办好了"

    async def ask_internal(self, task: str, **kw: Any) -> str:
        progress.tool_begin("concierge", "search_knowledge_base")
        progress.tool_end("concierge", "search_knowledge_base", True)
        return "Ann 查好了"


@pytest.fixture
def quiet_route(monkeypatch):
    """run_route 的旁路（对话前情 / 回执要求）不连库。"""
    from poc_pharma.shared import handoff_context
    monkeypatch.setattr(handoff_context, "material_text", lambda *a, **k: "")

    async def _cp(chat_id: Any) -> Any:
        return None
    monkeypatch.setattr(handoff_context, "context_pack", _cp)


async def test_派工_转给X在前_同事的步骤夹在中间_回来才算完成(quiet_route) -> None:
    from poc_pharma.agents.orchestrator.tool_runner import run_route
    workers = {"atlas": _Worker("cockpit", ["analyze_sales", "analyze_inventory"])}

    async def _go() -> None:
        r = await run_route("route_to_atlas", {"task": "看看上个月销售"}, workers, chat_id="dash:1:2:main")
        assert r["ok"] is True
    rec = await _asubscribed(_go)
    assert rec.brief() == [
        ("route", "start", "转给 {x}", "Nova"),
        ("tool", "start", "销售分析", "Atlas"), ("tool", "ok", "销售分析", "Atlas"),
        ("tool", "start", "库存分析", "Atlas"), ("tool", "ok", "库存分析", "Atlas"),
        ("route", "ok", "转给 {x}", "Nova"),
    ]
    assert rec.evts[0]["x"] == "Atlas" and "看看上个月销售" not in json.dumps(rec.evts, ensure_ascii=False)


async def test_转给Ann_只显示Nova那一步(quiet_route) -> None:
    from poc_pharma.agents.orchestrator.tool_runner import run_route
    rec = await _asubscribed(lambda: run_route("route_to_concierge", {"task": "问问知识库"}, {"concierge": _Worker("concierge", [])}))
    assert rec.brief() == [("route", "start", "转给 {x}", "Nova"), ("route", "ok", "转给 {x}", "Nova")]
    assert rec.evts[0]["x"] == "Ann"


async def test_派工失败_标失败(quiet_route) -> None:
    from poc_pharma.agents.orchestrator.tool_runner import run_route

    class _Boom:
        async def ask(self, *a: Any, **k: Any) -> str:
            raise ConnectionError("worker down")
    rec = await _asubscribed(lambda: run_route("route_to_iris", {"task": "x"}, {"iris": _Boom()}))
    assert [(e["kind"], e["phase"], e["x"]) for e in rec.evts] == [("route", "start", "Iris"), ("route", "fail", "Iris")]


async def test_并发派工_各件上下文副本里的步骤汇进同一条流_编号不撞(quiet_route) -> None:
    """Nova 的 _route_batch 每件一个 contextvars.copy_context()：副本里的订阅是同一个对象 → 同一条流。"""
    from poc_pharma.agents.orchestrator import agent as nova_mod
    from poc_pharma.agents.orchestrator.tool_runner import run_route
    workers = {"aria": _Worker("sales", ["query_product", "lookup_price"], 0.01),
               "atlas": _Worker("cockpit", ["analyze_sales"], 0.005)}

    async def _route_one(it: dict[str, Any], cb: Any, sid: Any, msg: Any = None) -> Any:
        return await run_route(it["block"].name, it["raw_input"], workers, chat_id=sid)
    dummy = types.SimpleNamespace(_route_one=_route_one)
    batch = [{"block": types.SimpleNamespace(name="route_to_aria"), "raw_input": {"task": "报价"}, "cleared": False},
             {"block": types.SimpleNamespace(name="route_to_atlas"), "raw_input": {"task": "销售"}, "cleared": False}]
    rec = await _asubscribed(lambda: nova_mod.PharmaOrchestratorAgent._route_batch(dummy, batch, 2, None, "dash:1:2:main", "m"))
    assert all(it["routed"]["ok"] for it in batch)
    ids = [e["id"] for e in rec.evts if e["phase"] == "start"]
    assert len(ids) == len(set(ids)) == 5                       # 2 次转派 + 3 项能力，编号不撞
    # 每件自己的顺序：转给 X → 该同事的能力开始/完成 → 转给 X 完成
    for name, who, tools in (("Aria", "Aria", ["查产品", "查价格"]), ("Atlas", "Atlas", ["销售分析"])):
        seq = [(e["kind"], e["phase"], e["label"]) for e in rec.evts if e["x"] == name or e["who"] == who]
        exp = [("route", "start", "转给 {x}")]
        for t in tools:
            exp += [("tool", "start", t), ("tool", "ok", t)]
        exp.append(("route", "ok", "转给 {x}"))
        assert seq == exp, (name, seq)
    # 开始 / 完成同号配对
    starts = {e["id"]: e for e in rec.evts if e["phase"] == "start"}
    for e in rec.evts:
        if e["phase"] != "start":
            assert e["id"] in starts and starts[e["id"]]["label"] == e["label"]


async def test_别的线程里发的事件_转回事件循环线程() -> None:
    rec = _Rec()
    seen_threads: list[int] = []
    import threading

    def _cb(evt: dict[str, Any]) -> None:
        seen_threads.append(threading.get_ident())
        rec(evt)
    _s, tok = progress.attach(_cb)
    try:
        await asyncio.to_thread(progress.tool_begin, "cockpit", "analyze_sales")
        await asyncio.sleep(0.01)
    finally:
        progress.detach(tok)
    assert rec.brief() == [("tool", "start", "销售分析", "Atlas")]
    assert seen_threads == [threading.get_ident()]


async def test_计算沙箱_写程序_计算中第N次_没成功改程序_计算完成(monkeypatch) -> None:
    from poc_pharma.shared import compute_tool
    replies = [{"ok": False, "code": "runtime_error", "message": "第 3 行报错 secret=128元", "fixable": True, "retries_left": 1},
               {"ok": True, "run_id": "r1", "files": [], "summary": "统计好了"}]

    async def _post(path: str, payload: dict[str, Any], timeout: float) -> Any:
        return replies.pop(0)
    monkeypatch.setattr(compute_tool, "_post", _post)

    async def _go() -> None:
        compute_tool.begin_turn()
        a = await compute_tool.compute_sandbox(code="print(1/0)", purpose="按房间数编号 康明 128元")
        b = await compute_tool.compute_sandbox(code="print(1)", purpose="按房间数编号")
        assert a["ok"] is False and b["ok"] is True
    rec = await _asubscribed(_go)
    assert [(e["kind"], e["phase"], e["label"], e["n"]) for e in rec.evts] == [
        ("compute", "ok", "写程序", 0),
        ("compute", "start", "计算中（第 {n} 次）", 1),
        ("compute", "fail", "计算（第 {n} 次）", 1),
        ("compute", "start", "改程序", 0),
        ("compute", "start", "计算中（第 {n} 次）", 2),
        ("compute", "ok", "计算完成（第 {n} 次）", 2),
    ]
    assert {e["who"] for e in rec.evts} == {"Atlas"}
    blob = stable(rec.evts)      # 事件带秒级时间戳（…5128771.98 会偶然撞上「128」·全量红过一次）→ 先盖掉易变部分再查
    assert "128" not in blob and "康明" not in blob and "print" not in blob   # 程序与用途原文一个字都不出


async def test_计算沙箱_不能再改_或连不上_不亮改程序(monkeypatch) -> None:
    from poc_pharma.shared import compute_tool
    replies: list[Any] = [{"ok": False, "code": "forbidden", "fixable": False}, None,
                          {"ok": False, "code": "runtime_error", "fixable": True, "retries_left": 0}]

    async def _post(path: str, payload: dict[str, Any], timeout: float) -> Any:
        return replies.pop(0)
    monkeypatch.setattr(compute_tool, "_post", _post)

    async def _go() -> None:
        compute_tool.begin_turn()
        for _ in range(3):
            await compute_tool.compute_sandbox(code="x", purpose="y")
    rec = await _asubscribed(_go)
    assert "改程序" not in [e["label"] for e in rec.evts]
    assert [e["n"] for e in rec.evts if e["phase"] == "fail"] == [1, 2, 3]


async def test_计算沙箱经Atlas的run_tool_只有计算步骤没有通用工具步骤(monkeypatch) -> None:
    from poc_pharma.agents.cockpit import tool_runner as ktr
    from poc_pharma.shared import compute_tool

    async def _post(path: str, payload: dict[str, Any], timeout: float) -> Any:
        return {"ok": True, "run_id": "r2", "files": []}
    monkeypatch.setattr(compute_tool, "_post", _post)

    async def _go() -> None:
        compute_tool.begin_turn()
        await ktr.run_tool("compute_sandbox", {"code": "print(1)", "purpose": "算"})
    rec = await _asubscribed(_go)
    assert {e["kind"] for e in rec.evts} == {"compute"}


# ═══════════════ ⑤ 管道：同事 /ask_stream ═══════════════
class _FakeAgent:
    AGENT_ROLE = "cockpit_role"
    system_prompt = ""

    async def ask(self, message: str, session_id: Any = None, content_blocks: Any = None, on_stream: Any = None) -> str:
        from poc_pharma.shared import signals
        progress.tool_begin("cockpit", "analyze_sales")
        signals.record_tool_result("cockpit", "analyze_sales", {"ok": True})
        progress.tool_begin("cockpit", "lookup_price")       # 一项 Atlas 没有人话名的？用 lookup_price 也行：表里有
        signals.record_tool_result("cockpit", "lookup_price", {"error": "x"})
        if on_stream:
            await on_stream("上个月卖了不少。")
        return "上个月卖了不少。详情如下。"


@pytest.fixture
def stream_app(monkeypatch):
    monkeypatch.setenv("INTERNAL_SERVICE_TOKEN", "tok-p")
    from poc_pharma.shared import internal_auth, model_registry, output_reviewer, service_base
    internal_auth.reset_cache()

    async def _no(*a: Any, **k: Any) -> bool:
        return False

    async def _noop(*a: Any, **k: Any) -> None:
        return None

    async def _same(q: str, r: str, **k: Any) -> str:
        return r
    monkeypatch.setattr(service_base, "_blocked_until_activated", _no)
    monkeypatch.setattr(service_base, "_blocked_by_points", _no)
    monkeypatch.setattr(service_base, "_rbac_disabled", lambda: False)
    monkeypatch.setattr(service_base, "_refresh_agent_soul", lambda a: None)
    monkeypatch.setattr(model_registry, "set_request_model", _noop)
    monkeypatch.setattr(output_reviewer, "review", _same)
    from poc_pharma.shared import memory_usage, user_profile
    monkeypatch.setattr(memory_usage, "flush_citations", _noop)
    monkeypatch.setattr(user_profile, "prime", _noop)
    app = service_base.create_agent_service("cockpit", lambda c: _FakeAgent())   # type: ignore[arg-type,return-value]
    ep = next(r.endpoint for r in app.routes if getattr(r, "path", "") == "/ask_stream")
    cell = ep.__closure__[ep.__code__.co_freevars.index("agent_instance")]
    cell.cell_contents["agent"] = _FakeAgent()
    yield app
    internal_auth.reset_cache()


async def _stream_frames(app: Any, chat_id: str, progress_header: bool) -> list[dict[str, Any]]:
    import httpx
    headers = {"x-internal-token": "tok-p"}
    if progress_header:
        headers[progress.HEADER] = "1"
    out: list[dict[str, Any]] = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        async with c.stream("POST", "/ask_stream", json={"message": "上个月销售", "chat_id": chat_id},
                            headers=headers) as r:
            assert r.status_code == 200
            async for line in r.aiter_lines():
                if line.startswith("data: "):
                    out.append(json.loads(line[6:]))
    return out


async def test_同事流式端点_带头才发进度帧_帧形状(stream_app) -> None:
    frames = await _stream_frames(stream_app, "dash:1:7:main", True)
    prog = [f["progress"] for f in frames if "progress" in f]
    assert all(set(f) == {"progress"} for f in frames if "progress" in f)          # 进度帧只有这一个键（旧前端不认识就忽略）
    assert [(p["kind"], p["phase"], p["label"]) for p in prog] == [
        ("think", "start", "开始想"),
        ("tool", "start", "销售分析"), ("tool", "ok", "销售分析"),
        ("tool", "start", "查价格"), ("tool", "fail", "查价格"),
        ("reply", "start", "正在整理回复"),
    ]
    kinds = ["progress" if "progress" in f else "snapshot" if "snapshot" in f else "done" for f in frames]
    assert kinds[-1] == "done" and kinds.index("snapshot") > kinds.index("progress")
    assert frames[-1]["full"].startswith("上个月卖了不少")
    for p in prog:
        assert progress.sanitize(p) == p


@pytest.mark.parametrize("chat_id,hdr", [("dash:1:7:main", False), ("oc_feishu_group", True), ("", True)])
async def test_同事流式端点_不带头或不是对话中枢_帧序逐字节不变(stream_app, chat_id, hdr) -> None:
    frames = await _stream_frames(stream_app, chat_id, hdr)
    assert not any("progress" in f for f in frames)
    assert [list(f) for f in frames] == [["snapshot"], ["done", "full", "attachments"]]


# ═══════════════ ⑥ 管道：main 的 _stream_task 与 ask-multi ═══════════════
class _Lines:
    status_code = 200

    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    async def aiter_lines(self):
        for ln in self._lines:
            yield ln

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a: Any) -> bool:
        return False


class _Client:
    def __init__(self, lines: list[str], seen: list[dict[str, Any]]) -> None:
        self._lines, self._seen = lines, seen

    def stream(self, *a: Any, **k: Any):
        self._seen.append(k)
        return _Lines(self._lines)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a: Any) -> bool:
        return False


def _pl(**kw: Any) -> str:
    return "data: " + json.dumps({"progress": _evt(**kw)}, ensure_ascii=False)


async def test_main出口_表外进度帧丢弃_带头请求(monkeypatch) -> None:
    import httpx

    from poc_pharma import dashboard_api as dapi
    seen: list[dict[str, Any]] = []
    lines = [_pl(), _pl(id=4, label="lookup_price"), _pl(id=5, label="查价格 128元"), _pl(id=6, who="Ann"),
             'data: {"progress": "坏"}', _pl(phase="ok"),
             'data: {"snapshot": "好"}', 'data: {"done": true, "full": "好的"}']
    monkeypatch.setattr(httpx, "AsyncClient", lambda **k: _Client(lines, seen))
    out = [x async for x in dapi._stream_task("http://cockpit:8000/ask", "t", "op", "dash:1:7:main")]
    assert [k for k, _ in out] == ["prog", "prog", "snap", "done"]
    assert [v["phase"] for k, v in out if k == "prog"] == ["start", "ok"]
    assert seen[0]["headers"] == {progress.HEADER: "1"}


async def test_main_收到过开工步骤后断流_不整单重放(monkeypatch) -> None:
    import httpx

    from poc_pharma import dashboard_api as dapi

    async def _boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("已开工就不该整单重放（报价 / 台账会做两遍）")
    monkeypatch.setattr(httpx, "AsyncClient", lambda **k: _Client([_pl()], []))
    monkeypatch.setattr(dapi, "_run_task", _boom)
    out = [x async for x in dapi._stream_task("http://sales:8000/ask", "t", "op", "dash:1:7:main")]
    assert out[0][0] == "prog" and out[-1][0] == "done" and "历史会话" in out[-1][1]["reply"]


async def test_main_只收到开始想就断流_照旧回退非流式(monkeypatch) -> None:
    import httpx

    from poc_pharma import dashboard_api as dapi

    async def _fb(*a: Any, **k: Any) -> Any:
        return {"ok": True, "reply": "回退办好了", "attachments": []}
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **k: _Client([_pl(kind="think", label="开始想", who="Atlas")], []))
    monkeypatch.setattr(dapi, "_run_task", _fb)
    out = [x async for x in dapi._stream_task("http://sales:8000/ask", "t", "op", "dash:1:7:main")]
    assert out[-1] == ("done", {"ok": True, "reply": "回退办好了", "attachments": []})


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}

    async def incr(self, k: str) -> int:
        self.kv[k] = int(self.kv.get(k, 0)) + 1
        return self.kv[k]

    async def expire(self, *a: Any) -> None:
        return None

    async def get(self, k: str) -> Any:
        return self.kv.get(k)

    async def set(self, k: str, v: Any, ex: Any = None) -> None:
        self.kv[k] = v

    async def delete(self, k: str) -> None:
        self.kv.pop(k, None)


@pytest.fixture
def multi_env(monkeypatch):
    from poc_pharma import dashboard_api as dapi
    from poc_pharma.shared import webauth
    r = _FakeRedis()

    async def _r() -> Any:
        return r
    monkeypatch.setattr(dapi, "_stick_r", _r)
    monkeypatch.setattr(webauth, "_get_redis", _r)
    monkeypatch.setattr(dapi, "_hub_on", lambda cid: False)

    async def _noop(*a: Any, **k: Any) -> Any:
        return None
    import poc_pharma.compute_api as ca
    import poc_pharma.sys_actions_api as sa
    monkeypatch.setattr(sa, "note_client_cards", _noop)
    monkeypatch.setattr(ca, "note_live_turn", _noop)

    async def _cards(*a: Any, **k: Any) -> list[Any]:
        return []
    monkeypatch.setattr(sa, "pop_turn_cards", _cards)
    return dapi


async def _sse_frames(resp: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    async for chunk in resp.body_iterator:
        s = chunk if isinstance(chunk, str) else chunk.decode()
        for part in s.split("\n\n"):
            if part.startswith("data: "):
                out.append(json.loads(part[6:]))
    return out


_USER = {"enterprise_id": 1, "user_id": 7, "open_id": "ou_boss", "account": "boss"}


async def test_ask_multi_单任务_进度帧带件号与同事key(multi_env, monkeypatch) -> None:
    dapi = multi_env

    async def _split(message: str, locked: Any, stick: Any = None, context: Any = None,
                     eid: Any = None) -> list[dict[str, str]]:   # 拆任务多传企业号（跟着指派模型）
        return [{"agent": "cockpit", "task": message}]

    async def _st(url: str, *a: Any, **k: Any):
        yield ("prog", progress.sanitize(_evt(who="Atlas", label="销售分析")))
        yield ("ka", "")
        yield ("snap", "上个月")
        yield ("done", {"ok": True, "reply": "上个月卖了不少", "attachments": []})
    monkeypatch.setattr(dapi, "_split_tasks", _split)
    monkeypatch.setattr(dapi, "_stream_task", _st)
    resp = await dapi.dashboard_ask_multi(dapi.DashboardAskMultiBody(message="上个月销售"), user=_USER)
    frames = await _sse_frames(resp)
    pf = [f for f in frames if "progress" in f]
    assert pf == [{"progress": progress.sanitize(_evt(who="Atlas", label="销售分析")), "i": 0, "k": "atlas"}]
    order = [next(iter(f)) for f in frames]
    assert order[0] == "plan" and order.index("progress") < order.index("snap") < order.index("task_done")
    assert frames[-1]["done"] is True


async def test_ask_multi_多任务_各件进度按件号转发_完成帧在它自己的步骤之后(multi_env, monkeypatch) -> None:
    dapi = multi_env

    async def _split(message: str, locked: Any, stick: Any = None, context: Any = None,
                     eid: Any = None) -> list[dict[str, str]]:   # 拆任务多传企业号（跟着指派模型）
        return [{"agent": "sales", "task": "报价"}, {"agent": "cockpit", "task": "销售"}, {"agent": "concierge", "task": "知识库"}]

    calls: list[str] = []

    async def _st(url: str, *a: Any, **k: Any):
        calls.append(url)
        who, lab = ("Aria", "查价格") if "sales" in url else ("Atlas", "销售分析")
        yield ("prog", progress.sanitize(_evt(id=1, who=who, label=lab)))
        await asyncio.sleep(0.01 if "sales" in url else 0.03)
        yield ("snap", "中间快照（多任务不用）")
        yield ("prog", progress.sanitize(_evt(id=1, who=who, label=lab, phase="ok")))
        yield ("done", {"ok": True, "reply": f"{who} 好了", "attachments": []})

    async def _run(url: str, *a: Any, **k: Any) -> dict[str, Any]:
        calls.append("run:" + url)
        return {"ok": True, "reply": "Ann 好了", "attachments": []}

    async def _agg(message: str, items: list[dict[str, Any]]) -> str:
        return "都办好了"
    monkeypatch.setattr(dapi, "_split_tasks", _split)
    monkeypatch.setattr(dapi, "_stream_task", _st)
    monkeypatch.setattr(dapi, "_run_task", _run)
    monkeypatch.setattr(dapi, "_aggregate_replies", _agg)
    resp = await dapi.dashboard_ask_multi(dapi.DashboardAskMultiBody(message="报价、销售、知识库"), user=_USER)
    frames = await _sse_frames(resp)
    assert not any("snap" in f for f in frames)                                     # 多任务不出中间快照（与改前一致）
    assert any(c.startswith("run:") and "concierge" in c for c in calls)            # Ann 原路非流式
    pf = [(f["i"], f["k"], f["progress"]["phase"]) for f in frames if "progress" in f]
    assert sorted(pf) == [(0, "aria", "ok"), (0, "aria", "start"), (1, "atlas", "ok"), (1, "atlas", "start")]
    for i in (0, 1):   # 每件：自己的步骤都在自己的完成帧之前
        last_prog = max(n for n, f in enumerate(frames) if f.get("i") == i and "progress" in f)
        done_at = next(n for n, f in enumerate(frames) if f.get("task_done", {}).get("i") == i)
        assert last_prog < done_at
    assert frames[-1] == {"done": True, "reply": "都办好了", "attachments": []}


# ═══════════════ ⑦ 前端：两个对话界面 + 三语 ═══════════════
def _keys(name: str) -> set[str]:
    out: set[str] = set()
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', (SRC / name).read_text(encoding="utf-8")):
        try:
            out.add(json.loads(m.group(1)))
        except ValueError:
            pass
    return out


def test_三语_每个进度标签与界面字都有英文和马来语() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    need = set(progress.allowed_labels()) | {"没成功", "用了 {n} 步"}
    miss = sorted(k for k in need if k not in en or k not in ms)
    assert not miss, miss


def test_前端_两个对话界面都接上_定稿步骤随对话保存() -> None:
    """定稿后的步骤随本机历史 / 云同步保存（保存逻辑在 chatAtts·锁 test_output_files_keep_1108）；进行中的那串（live）照旧不
    持久化——刷新 / 切会话不残留转圈。"""
    st = (SRC / "StepTrail.tsx").read_text(encoding="utf-8")
    assert 'import "./steps.css";' in st and "slice(-4)" in st and 'tf("用了 {n} 步", { n })' in st and 't("没成功")' in st
    for f in ("LiquidChat.tsx", "ChatHub.tsx"):
        s = (SRC / f).read_text(encoding="utf-8")
        assert 'from "./StepTrail"' in s, f
        assert "if (f?.progress) {" in s and "applyProgress(stepsAcc, f)" in s, f            # 收进度帧
        assert "<StepTrail steps={live.steps}" in s and "<StepSummary steps={m.steps}" in s, f   # 进行中 / 办完两种样子
        assert "live.cid === activeId" in s, f                                                # 只在这一轮所属会话显示（切会话不残留）
        assert "finalizeSteps(stepsAcc)" in s and "lastStepOf(live.steps, tk.i)" in s, f     # 收成一行 / 多任务卡片
        assert "steps: undefined" not in s, f                                                 # 定稿步骤不再在保存时剥掉
        assert 'import { fitSyncPayload, liteConvs } from "./chatAtts";' in s, f             # 本机历史 + 云同步走同一份保存逻辑
        assert "JSON.stringify(liteConvs(cs))" in s and "fitSyncPayload(convs, getDels())" in s, f
        assert "useState<{ cid: string; tid: string; steps: Step[] } | null>(null)" in s, f   # 进行中的步骤只在组件状态里
    lc = (SRC / "LiquidChat.tsx").read_text(encoding="utf-8")
    assert '<ThinkIsland prev={think.prev} cur={think.cur} />\n                  {live && live.cid === activeId && <StepTrail' in lc   # 思考胶囊下面


def test_前端_样式守界面规矩() -> None:
    css = (SRC / "steps.css").read_text(encoding="utf-8")
    assert "prefers-reduced-motion: reduce" in css                       # 减少动态效果时不做动画
    for purple in ("#7c3aed", "#8b5cf6", "#6d28d9", "#9333ea", "violet", "purple", "139, 92, 246"):
        assert purple not in css, purple                                 # 紫只给主按钮
    assert "box-shadow" not in css and "blur(" not in css               # 不做发光圈 / 毛玻璃光斑
    st = (SRC / "StepTrail.tsx").read_text(encoding="utf-8")
    assert "qk-pri" not in st                                            # 「用了 N 步」不是主按钮


def test_旧前端兼容_进度帧不带旧帧的任何键() -> None:
    """旧前端只认 plan / snap / task_done / done：进度帧这四个键一个都不带 → 旧界面原样忽略。"""
    da = (PKG / "dashboard_api.py").read_text(encoding="utf-8")
    for m in re.finditer(r'_sse\(\{"progress": [^}]*\}\)', da):
        for k in ('"plan"', '"snap"', '"task_done"', '"done"'):
            assert k not in m.group(0)
    assert len(re.findall(r'_sse\(\{"progress": ', da)) == 3      # 单任务 / 多任务等待中 / 多任务收尾取队列
    api = (SRC / "api.ts").read_text(encoding="utf-8")
    assert "if (f.done) done = f;" in api                          # 帧解析只按 done 收尾：多出来的帧不影响
