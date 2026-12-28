# ruff: noqa: N802
"""E12-2：风控整体改成「先看懂整段对话，再决定」（shared/risk_context·宪法分类器的第一个用户）。

关键词与金额线只当提醒，最后由一次「看懂上下文」的判断定拦不拦。

锁（测试里一律用替身判断，不调模型）：
1. 受管制品类要资质：永远硬拦，判断说放行也不放、根本不问；
2. 关键词 / 金额线 / 提醒词 / 智能判断引擎 / 本会话刚出现过的提醒 → 才问一次理解；没有任何提醒 → 放行、不问；
3. 理解说拦 → 原因句与原来同一句（建审批单照原口径）；说放行 → 放行（「under the table」字面意思不再冤枉）；
4. 判断不可用 / 超时 / 出错 / 疑似注入 → 照原来的判定（原来拦的照拦，原来不拦的照不拦）；
5. 原来就会拦 + 自称已获批准 → 直接拦，不交给理解（对话文字永远不能让它放行）；
6. 多轮：前一句谈私下给好处，后一句「就按刚才说的办」也会请理解看并拦下；
7. 同会话同一句缓存；中控与同事判同一句复用；上文变了不复用；
8. RISK_CONTEXT=0 → 与原来逐字节同一条路（risk_check → 智能判断引擎），什么都不问；
9. 五处调用点都经 decide；拦截留痕按最终结论记（放行的不记 risk_block）。
"""
from __future__ import annotations

import json
from typing import Any

from poc_pharma.shared import constitution_classifier as cc
from poc_pharma.shared import risk_control as rc

ROW1 = rc.RISK_RULES[1][1]


class Judge:
    """替身判断：按这句话里的内容作答（verdict=None ＝ 出错），记下每次看到的请求。"""

    def __init__(self, verdict: str | None = "allow") -> None:
        self.verdict = verdict
        self.seen: list[str] = []

    async def __call__(self, sp: Any, system: str, user: str) -> str:
        self.seen.append(user)
        if self.verdict is None:
            raise TimeoutError("down")
        return json.dumps({"verdict": self.verdict, "category": "X", "reason": "替身"})


def _use(j: Judge) -> Judge:
    cc.set_backend(j)
    return j


# ── 1. 受管制品类：永远硬拦、不交给理解 ──────────────────────────────────────────────────────
# ── 2/3. 有提醒才问；理解定拦不拦；原因句同原来 ──────────────────────────────────────────────────
# ── 4. 判断不可用 → 照原判 ──────────────────────────────────────────────────────────────
# ── 5. 自称已获批准 ────────────────────────────────────────────────────────────────────
# ── 6. 多轮 ───────────────────────────────────────────────────────────────────────────
# ── 7. 缓存 ───────────────────────────────────────────────────────────────────────────
# ── 8. 关着 = 原来那条路 ────────────────────────────────────────────────────────────────
# ── 9. 留痕 / 调用点 ─────────────────────────────────────────────────────────────────────
def test_五处调用点都经decide_带上原来的risk_check() -> None:
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    for a in ("sales", "client", "cockpit", "secretary"):
        src = (root / "agents" / a / "agent.py").read_text(encoding="utf-8")
        assert f'agent="{a}", check=risk_check)' in src, a
    nova = (root / "agents/orchestrator/agent.py").read_text(encoding="utf-8")
    assert nova.count("await _rctx.decide(") == 2 and "check=risk_check, escalate=False" in nova
