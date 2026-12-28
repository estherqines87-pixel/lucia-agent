"""🅲章 P2 批行为锁（审批多端实时刷新 #6 + worker 未完成/风险自述 #7）。"""
from __future__ import annotations

import pathlib

_REPO = pathlib.Path(__file__).resolve().parents[3]
_ROOT = _REPO / "poc_pharma"


# ---------- #6 审批多端实时刷新（版本戳+轻探测端点） ----------

def test_p2_审批版本戳_建单与批驳都bump() -> None:
    src = (_ROOT / "shared" / "approval_gate.py").read_text()
    assert "async def _bump_rev" in src and "async def get_rev" in src
    # 建单（fresh 才 bump·复用单不打扰）与决定后都要广播
    assert "await _bump_rev(eid)   # 新单即刻可见" in src
    assert "决定即广播" in src
    # 双桶：单租户行内 eid 与登录态 eid 可能一空一有——两个口径都要命中
    assert "_rev_key(None)" in src.split("def _bump_rev", 1)[1][:700]


def test_p2_审批版本戳_失败不反噬() -> None:
    """Redis 挂：bump 静默跳过（审批主链不受影响）、get_rev 恒 0（前端退化为原节奏）。"""
    src = (_ROOT / "shared" / "approval_gate.py").read_text()
    seg_bump = src.split("async def _bump_rev", 1)[1].split("async def", 1)[0]
    seg_get = src.split("async def get_rev", 1)[1].split("async def", 1)[0]
    assert "except Exception" in seg_bump and "pass" in seg_bump
    assert "except Exception" in seg_get and "return 0" in seg_get


def test_p2_审批version端点与前端接线() -> None:
    api_src = (_ROOT / "dashboard_api.py").read_text()
    assert '"/api/dashboard/approvals/version"' in api_src
    # 组织架构：列表与版本戳一起换成 _approver_view（老板照旧·有组织架构时审批人也能探）
    assert "_approver_view" in api_src.split("approvals/version", 1)[1][:300], "与审批列表同闸"
    assert "_approver_view" in api_src.split('@router.get("/api/dashboard/approvals")', 1)[1][:300]
    ts = (_REPO / "frontend" / "src" / "api.ts").read_text()
    assert "approvalsVersion" in ts
    for f in ["ModuleDetail.tsx", "LiquidModules.tsx"]:   # 两壳同款（铁律）
        t = (_REPO / "frontend" / "src" / f).read_text()
        assert "approvalsVersion" in t and "5000" in t, f"{f} 缺 version 轮询"
        # 探测失败原来一次就永久停轮（断网/后端重启后再不刷新）→ 退避重试（不刷错误·最长 5 分钟）
        seg = t.split("approvalsVersion", 1)[1][:700]
        assert "catch { delay = Math.min(300000, delay * 2); }" in seg and "clearInterval(id)" not in seg, \
            f"{f} 探测失败须退避重试（fail-soft·不永久停）"


# ---------- #7 worker 未完成/风险自述（协作契约 P2） ----------

def test_p2_转派契约注入与回执解析() -> None:
    src = (_ROOT / "agents" / "orchestrator" / "tool_runner.py").read_text()
    assert "【回执要求】" in src and "【未完成/风险】" in src
    # 解析出的自述提为独立字段；无自述不带字段（回执瘦身）
    seg = src.split("unfinished = \"\"", 1)[1][:800]
    assert 'out["unfinished"] = unfinished' in seg
    assert "if unfinished:" in seg


def test_p2_契约只给对内专员_Ann保持干净输入() -> None:
    """口径延续：concierge（Ann）不掺内部调度语境——回执契约与交接背景同门。"""
    src = (_ROOT / "agents" / "orchestrator" / "tool_runner.py").read_text()
    seg = src.split('if key != "concierge":', 1)[1]
    assert "【回执要求】" in seg.split("blocks = ", 1)[0], "契约注入须在 concierge 排除块内"
