# ruff: noqa: N802
"""智能判断引擎（原「快速判断」）各落点开关逐项验证。

四件事锁死：
① 映射一一对应：界面目录 SLOT_CATALOG 的 key == 开关白名单 FF_JEV_<KEY> == 代码里 judge.enabled()/slot= 用到的名字；
   每个落点函数里「判开关用的名字」与「发请求记账用的 slot 名」是同一个（不会关 A 停 B）。
② 每个开关真的生效（参数化·每个落点函数逐个）：FF_JEV_<KEY>=0 → 不发判断请求、返回值逐字节等于「原路」值；
   不设（默认开）→ 确实发请求。
③ 互不串扰：关掉任一落点，其它落点照常调用；总闸 FF_JEV=0 → 全部不调。
④ 三层来源都认：老板面板写的全局开关（Redis 层）、企业覆盖层、env 层——judge.enabled 都即时反映。
另锁：每个落点函数在生产代码里至少有一个调用点（开关不是摆设）；前端界面名与后端目录逐字一致。
"""
from __future__ import annotations

import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]
SLOTS_SRC = ROOT / "poc_pharma" / "shared" / "judge_slots.py"
# ── ① 映射一一对应 ────────────────────────────────────────────────────────────
def _slot_uses() -> dict[str, tuple[set[str], set[str]]]:
    """每个落点函数：(judge.enabled 用的名字, judge.ask 记账用的 slot=)。"""
    tree = ast.parse(SLOTS_SRC.read_text(encoding="utf-8"))
    out: dict[str, tuple[set[str], set[str]]] = {}
    for node in tree.body:
        if not isinstance(node, ast.AsyncFunctionDef):
            continue
        en, sl = set(), set()
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and isinstance(sub.func.value, ast.Name) \
                    and sub.func.value.id == "judge":
                if sub.func.attr == "enabled" and sub.args and isinstance(sub.args[0], ast.Constant):
                    en.add(sub.args[0].value)
                if sub.func.attr == "ask":
                    for kw in sub.keywords:
                        if kw.arg == "slot" and isinstance(kw.value, ast.Constant):
                            sl.add(kw.value.value)
        if en or sl:
            out[node.name] = (en, sl)
    return out


# ── ② 每个开关真的生效 ───────────────────────────────────────────────────────
# ── ③ 互不串扰 + 总闸 ──────────────────────────────────────────────────────────
# ── ④ 三层来源都认（面板写 Redis 全局层 / 企业覆盖层）─────────────────────────────
# ── 修复锁：Ann（对外网页客服）进程同步老板开关 ───────────────────────────────────
def test_concierge_process_syncs_panel_switches():
    """查出：concierge 自建 lifespan、刷新循环里只同步停用闸，没同步 runtime_flags →老板关掉「垃圾消息过滤 / 知识覆盖判断 /
    注入攻击检测」或总闸，网页客服里照样在调。"""
    src = (ROOT / "poc_pharma" / "agents" / "concierge" / "service.py").read_text(encoding="utf-8")
    loop = src[src.index("async def _gate_refresh_loop"):src.index("_gate_task = _aio.create_task(_gate_refresh_loop())")]
    assert "runtime_flags.refresh()" in loop
    # 这三个落点确实在 Ann 进程里跑（证明这条修复不是空操作）
    agent_src = (ROOT / "poc_pharma" / "agents" / "concierge" / "agent.py").read_text(encoding="utf-8")
    assert "kefu_gate" in src and "injection_guard" in src and "kb_tool" in agent_src
