"""对话中枢「一步步显示进度」。

同事干活时，回答出来之前在思考胶囊下面逐步亮起「正在做什么」；回答出来后前端收成一行「用了 N 步」。
本模块只管「发事件」：

**事件只带**：步骤种类（开始想 / 转给同事 / 用某项能力 / 计算 / 正在整理回复）、阶段（开始 / 完成 / 失败）、
人话标签（固定表生成）、同事显示名（花名册）、第几次、时间戳——**绝不带**工具名、工具入参、任务原文、工具结果、
模型写的任何文字。派工只显示「转给 Atlas」，不带事由。

**订阅**：`attach(callback)` 把一个 Sink 挂进当前上下文（contextvar）。asyncio 新任务、`contextvars.copy_context()`
的副本复制的是「变量 → 值」映射，值是同一个 Sink 对象的引用——所以 Nova 并发派工（`_route_batch` 每件一个上下文副本）
里各件发的事件都汇进同一条流；步骤编号由 Sink 统一分配（带锁），不会撞号。没人订阅 → 每个发事件函数第一行
`_SINK.get()` 拿到 None 就返回：不建对象、不碰任何上下文变量（零开销·零副作用）。

**发事件的点（咽喉）**：
- 工具开始：各同事 `run_tool` 的计时起点 `tool_begin(agent, tool)`（Aria/Iris/Atlas/Esther 各一行·Nova 在
  `run_project_tool`）；完成 / 失败：已有的工具执行结果咽喉 `signals.record_tool_result` 里的 `tool_end`。
  Argus 不走 signals，在它自己的工具循环里成对调。
- Nova 转派：`run_route` 里 `route_begin / route_end`（「转给 X」）。
- 计算沙箱：`compute_tool.compute_sandbox` 里 `compute_begin / compute_end`（写程序 / 计算中（第 N 次）/ 计算完成）；
  通用的工具开始 / 完成对它不发（不重复）。
- 开始想 / 正在整理回复：service_base `/ask_stream` 入口与第一帧快照。

**范围**：只有对话中枢（网页 / 桌面）的流式请求会挂订阅（main 带 `X-QK-Progress: 1` 头·会话号 dash: 开头）；
飞书 / 企业微信 / 海外渠道走的同一个 `/ask_stream` 不带这个头 → 不发。Ann（concierge）一律不发：她的对外面
不走 service_base、没有订阅；Nova 进程内转给她的对内同事面也静默（只显示 Nova 那一步「转给 Ann」）。

**出口**：`sanitize(evt)` 只放行固定表里的标签、花名册里的名字、范围内的数字；表外文字一律丢弃（同事侧发之前
自检一次，main 转给浏览器之前再查一次）。

**永不抛**：任何异常吞掉，绝不影响同事办事。
"""
from __future__ import annotations

import asyncio
import contextvars
import itertools
import threading
import time
from collections.abc import Callable
from typing import Any

# ── 固定表 ──────────────────────────────────────────────────────────────────────────────
KIND_THINK, KIND_ROUTE, KIND_TOOL, KIND_COMPUTE, KIND_REPLY = "think", "route", "tool", "compute", "reply"
KINDS = frozenset({KIND_THINK, KIND_ROUTE, KIND_TOOL, KIND_COMPUTE, KIND_REPLY})
PHASES = frozenset({"start", "ok", "fail"})

LABEL_THINK = "开始想"
LABEL_REPLY = "正在整理回复"
LABEL_ROUTE = "转给 {x}"
LABEL_TOOL_OTHER = "用一项能力"          # 工具没有人话名 → 统一说法（工具名绝不出容器）
LABEL_COMPUTE_WRITE = "写程序"           # 第 1 次计算开始时：程序刚写好（模型这一轮写的就是它）
LABEL_COMPUTE_FIX = "改程序"             # 上一次没算成、还能改 → 同事接着改程序（下一步来了就算完成）
LABEL_COMPUTE_RUN = "计算中（第 {n} 次）"
LABEL_COMPUTE_DONE = "计算完成（第 {n} 次）"
LABEL_COMPUTE_FAIL = "计算（第 {n} 次）"   # 失败时前端在后面标「没成功」

FIXED_LABELS: tuple[str, ...] = (
    LABEL_THINK, LABEL_REPLY, LABEL_ROUTE, LABEL_TOOL_OTHER, LABEL_COMPUTE_WRITE, LABEL_COMPUTE_FIX,
    LABEL_COMPUTE_RUN, LABEL_COMPUTE_DONE, LABEL_COMPUTE_FAIL,
)
_COMPUTE_LABELS = frozenset({LABEL_COMPUTE_WRITE, LABEL_COMPUTE_FIX, LABEL_COMPUTE_RUN,
                             LABEL_COMPUTE_DONE, LABEL_COMPUTE_FAIL})

SILENT_AGENTS = frozenset({"concierge"})   # Ann：对外客服 / 对内同事面一律不发
COMPUTE_TOOL = "compute_sandbox"
COMPUTE_AGENT = "cockpit"                  # 只挂 Atlas
MAX_N = 99
MAX_ID = 1_000_000

# 头：main 的对话中枢流式请求带它，同事 /ask_stream 才挂订阅（旧同事不认识头 → 照旧不发，不会 422）
HEADER = "X-QK-Progress"


def _names() -> dict[str, str]:
    """代号 → 显示名（花名册一处定义）。"""
    from poc_pharma.shared.team_roster import display_names
    return display_names()


def display_name(agent: str) -> str:
    try:
        return _names().get(str(agent or ""), "")
    except Exception:  # noqa: BLE001
        return ""


def tool_label(tool: str) -> str:
    """工具名 → 人话标签（固定表）；没登记 → 「用一项能力」。"""
    try:
        from poc_pharma.shared.tool_labels import progress_label
        return progress_label(tool) or LABEL_TOOL_OTHER
    except Exception:  # noqa: BLE001
        return LABEL_TOOL_OTHER


_ALLOWED_CACHE: dict[str, frozenset[str]] = {}


def tool_labels() -> frozenset[str]:
    got = _ALLOWED_CACHE.get("tool")
    if got is None:
        from poc_pharma.shared.tool_labels import progress_labels
        got = progress_labels() | {LABEL_TOOL_OTHER}
        _ALLOWED_CACHE["tool"] = got
    return got


def allowed_labels() -> frozenset[str]:
    """出口检查允许的全部标签（前端三语词典按这张表补齐·锁 test_progress_steps_1108）。"""
    return tool_labels() | frozenset(FIXED_LABELS)


def _labels_for(kind: str) -> frozenset[str]:
    if kind == KIND_TOOL:
        return tool_labels()
    if kind == KIND_COMPUTE:
        return _COMPUTE_LABELS
    return frozenset({{KIND_THINK: LABEL_THINK, KIND_ROUTE: LABEL_ROUTE, KIND_REPLY: LABEL_REPLY}.get(kind, "")})


# ── 订阅 ────────────────────────────────────────────────────────────────────────────────
class Sink:
    """一次对话请求的订阅：编号统一分配；从别的线程发来的事件转回事件循环线程再交给回调（asyncio 队列不跨线程）。"""

    def __init__(self, callback: Callable[[dict[str, Any]], None]) -> None:
        self._cb = callback
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        try:
            self._loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None
        self._thread = threading.get_ident()
        self.closed = False

    def next_id(self) -> int:
        with self._lock:
            return next(self._ids)

    def push(self, evt: dict[str, Any]) -> None:
        if self.closed:
            return
        try:
            if self._loop is None or threading.get_ident() == self._thread:
                self._cb(evt)
            else:
                self._loop.call_soon_threadsafe(self._cb, evt)
        except Exception:  # noqa: BLE001 - 推送通道坏了只是少显示几步
            pass


_SINK: contextvars.ContextVar[Sink | None] = contextvars.ContextVar("qk_progress_sink", default=None)
# 当前上下文里「开始了、还没完成」的工具步骤：((步骤号, 同事代号, 工具名), ...)。不可变元组——并发副本各推各的。
_OPEN: contextvars.ContextVar[tuple[tuple[int, str, str], ...]] = contextvars.ContextVar("qk_progress_open", default=())


def attach(callback: Callable[[dict[str, Any]], None]) -> tuple[Sink, contextvars.Token[Sink | None]]:
    """挂订阅（返回 Sink 与复位令牌）。用法：挂上 → 建同事的后台任务（任务复制上下文、带着订阅）→ `detach(令牌)`。"""
    sink = Sink(callback)
    return sink, _SINK.set(sink)


def detach(token: contextvars.Token[Sink | None]) -> None:
    try:
        _SINK.reset(token)
    except Exception:  # noqa: BLE001 - 跨上下文复位失败：退回清空
        _SINK.set(None)


def active() -> bool:
    return _SINK.get() is not None


# ── 出口检查 ─────────────────────────────────────────────────────────────────────────────
def sanitize(evt: Any) -> dict[str, Any] | None:
    """只放行固定形状：种类 / 阶段 / 固定表标签 / 花名册名字 / 范围内数字。任何一项不对 → None（整条丢弃）。
    返回新字典（只有这几个键），多余字段一律不带出去。"""
    try:
        if not isinstance(evt, dict):
            return None
        kind, phase, label = evt.get("kind"), evt.get("phase"), evt.get("label")
        if kind not in KINDS or phase not in PHASES or not isinstance(label, str):
            return None
        if label not in _labels_for(str(kind)):
            return None
        names = _names()
        silent = {names.get(a, "") for a in SILENT_AGENTS}
        who = evt.get("who") or ""
        x = evt.get("x") or ""
        if not isinstance(who, str) or not isinstance(x, str):
            return None
        if who and (who not in names.values() or who in silent):
            return None
        if x and x not in names.values():
            return None
        n = evt.get("n") or 0
        sid = evt.get("id")
        if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= MAX_N:
            return None
        if isinstance(sid, bool) or not isinstance(sid, int) or not 0 < sid < MAX_ID:
            return None
        # 占位与取值一一对应：带 {x} 的标签必须有名字、不带的不许塞名字；{n} 同理
        if ("{x}" in label) != bool(x) or ("{n}" in label) != bool(n):
            return None
        ts = evt.get("ts")
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            ts = time.time()
        return {"id": sid, "kind": kind, "phase": phase, "label": label, "who": who, "x": x, "n": n,
                "ts": round(float(ts), 3)}
    except Exception:  # noqa: BLE001
        return None


def _emit(sink: Sink, *, kind: str, phase: str, label: str, agent: str = "", x: str = "", n: int = 0,
          sid: int = 0) -> int:
    evt = {"id": sid or sink.next_id(), "kind": kind, "phase": phase, "label": label,
           "who": display_name(agent) if agent else "", "x": x, "n": n, "ts": time.time()}
    clean = sanitize(evt)   # 发之前自检：表外的根本发不出去
    if clean is None:
        return 0
    sink.push(clean)
    return int(clean["id"])


# ── 发事件（全部永不抛）────────────────────────────────────────────────────────────────────
def think(agent: str) -> None:
    """同事开始想（/ask_stream 入口）。"""
    s = _SINK.get()
    if s is None or agent in SILENT_AGENTS:
        return
    try:
        _emit(s, kind=KIND_THINK, phase="start", label=LABEL_THINK, agent=agent)
    except Exception:  # noqa: BLE001
        pass


def replying(agent: str) -> None:
    """最终回答开始流式（第一帧快照之前）。"""
    s = _SINK.get()
    if s is None or agent in SILENT_AGENTS:
        return
    try:
        _emit(s, kind=KIND_REPLY, phase="start", label=LABEL_REPLY, agent=agent)
    except Exception:  # noqa: BLE001
        pass


def _quiet_tool(agent: str, tool: str) -> bool:
    t = str(tool or "")
    return agent in SILENT_AGENTS or t == COMPUTE_TOOL or t.lower().startswith("route_to")


def tool_begin(agent: str, tool: str) -> None:
    """某位同事开始用一项能力（各同事 run_tool 计时起点）。"""
    s = _SINK.get()
    if s is None or _quiet_tool(agent, tool):
        return
    try:
        sid = _emit(s, kind=KIND_TOOL, phase="start", label=tool_label(tool), agent=agent)
        if sid:
            _OPEN.set(_OPEN.get() + ((sid, str(agent), str(tool)),))
    except Exception:  # noqa: BLE001
        pass


def tool_end(agent: str, tool: str, ok: bool) -> None:
    """该能力完成 / 失败（signals.record_tool_result 咽喉里调）。找本上下文里最近一个同人同工具的开始步骤配对。"""
    s = _SINK.get()
    if s is None or _quiet_tool(agent, tool):
        return
    try:
        stack = _OPEN.get()
        for i in range(len(stack) - 1, -1, -1):
            sid, a, t = stack[i]
            if a == str(agent) and t == str(tool):
                _OPEN.set(stack[:i] + stack[i + 1:])
                _emit(s, kind=KIND_TOOL, phase="ok" if ok else "fail", label=tool_label(tool), agent=agent, sid=sid)
                return
    except Exception:  # noqa: BLE001
        pass


def route_begin(target: str) -> int:
    """Nova 转给某位同事（run_route）。返回步骤号（没订阅 → 0）。target=同事代号（aria/iris/atlas/concierge 或服务名）。"""
    s = _SINK.get()
    if s is None:
        return 0
    try:
        x = display_name(_ROUTE_KEYS.get(str(target), str(target)))
        if not x:
            return 0
        return _emit(s, kind=KIND_ROUTE, phase="start", label=LABEL_ROUTE, agent="orchestrator", x=x)
    except Exception:  # noqa: BLE001
        return 0


def route_end(sid: int, target: str, ok: bool) -> None:
    s = _SINK.get()
    if s is None or not sid:
        return
    try:
        x = display_name(_ROUTE_KEYS.get(str(target), str(target)))
        if x:
            _emit(s, kind=KIND_ROUTE, phase="ok" if ok else "fail", label=LABEL_ROUTE, agent="orchestrator",
                  x=x, sid=sid)
    except Exception:  # noqa: BLE001
        pass


# run_route 用的代号（aria/iris/atlas/concierge）→ 花名册服务名
_ROUTE_KEYS = {"aria": "sales", "iris": "client", "atlas": "cockpit", "concierge": "concierge",
               "esther": "secretary", "nova": "orchestrator"}


def compute_begin(n: int) -> int:
    """计算沙箱第 n 次开始（本轮第几次调计算工具）。第 1 次先补一步「写程序」（程序这一刻刚写好）。返回步骤号。"""
    s = _SINK.get()
    if s is None:
        return 0
    try:
        n = max(1, min(MAX_N, int(n)))
        if n == 1:
            _emit(s, kind=KIND_COMPUTE, phase="ok", label=LABEL_COMPUTE_WRITE, agent=COMPUTE_AGENT)
        return _emit(s, kind=KIND_COMPUTE, phase="start", label=LABEL_COMPUTE_RUN, agent=COMPUTE_AGENT, n=n)
    except Exception:  # noqa: BLE001
        return 0


def compute_end(sid: int, n: int, ok: bool, will_retry: bool = False) -> None:
    """计算完成 / 失败；失败且还能改 → 再亮一步「改程序」（同事接着改）。"""
    s = _SINK.get()
    if s is None or not sid:
        return
    try:
        n = max(1, min(MAX_N, int(n)))
        _emit(s, kind=KIND_COMPUTE, phase="ok" if ok else "fail",
              label=LABEL_COMPUTE_DONE if ok else LABEL_COMPUTE_FAIL, agent=COMPUTE_AGENT, n=n, sid=sid)
        if not ok and will_retry:
            _emit(s, kind=KIND_COMPUTE, phase="start", label=LABEL_COMPUTE_FIX, agent=COMPUTE_AGENT)
    except Exception:  # noqa: BLE001
        pass


__all__ = [
    "FIXED_LABELS", "HEADER", "KINDS", "PHASES", "SILENT_AGENTS", "Sink", "active", "allowed_labels", "attach",
    "compute_begin", "compute_end", "detach", "display_name", "replying", "route_begin", "route_end", "sanitize",
    "think", "tool_begin", "tool_end", "tool_label", "tool_labels",
]
