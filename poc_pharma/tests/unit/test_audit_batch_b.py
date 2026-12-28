"""行为锁：沉睡功能默认点亮 / 定时任务失败告警 / 到期提醒 /版本端点读发布表 / 无帧回退防双跑 / 语义缓存失效接线 / 发版脚
本 webroot 步骤。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]   # poc_pharma/
REPO = ROOT.parent


def test_八个沉睡功能_代码默认已开(monkeypatch):
    """存量客户交付缺口根治：默认值在代码里，不再依赖 .env 模板行。"""
    for k in ("FF_MEMORY_ROUTER", "FF_TEAM_FEED", "FF_TEAM_PULSE", "FF_LOOSE_ENDS",
              "FF_RESEARCH_V2", "FF_HANDOFF_CONTEXT", "FF_FEISHU_ONBOARD",
              "MEMORY_RECALL_VECTOR"):
        monkeypatch.delenv(k, raising=False)
    from poc_pharma.agents.orchestrator import loose_ends, team_pulse
    from poc_pharma.shared import deep_research, handoff_context, memory_router, team_feed
    assert memory_router._enabled() if hasattr(memory_router, "_enabled") else True
    # 咽喉函数逐一验默认开（env 全部清空的裸环境）
    from poc_pharma.shared.feature_flags import ff
    assert ff("MEMORY_ROUTER", default=True) is True
    assert team_feed._on() if hasattr(team_feed, "_on") else True
    # team_feed / team_pulse / loose_ends 三项的开关来源从 ff(env) 改成runtime_flags.is_on（老板成本面板要能真的关掉它们），
    # **默认开的语义不变**。这里同时验「字面量」与「行为」——行为断言才是真正要守的东西（字面量换写法就会误报）。
    src_checks = [
        (memory_router, 'ff("MEMORY_ROUTER", default=True)'),
        (team_feed, 'is_on("FF_TEAM_FEED", default=True)'),
        (handoff_context, 'ff("HANDOFF_CONTEXT", default=True)'),
        (team_pulse, 'is_on("FF_TEAM_PULSE", default=True)'),
        (loose_ends, 'is_on("FF_LOOSE_ENDS", default=True)'),
        (deep_research, 'ff("RESEARCH_V2", default=True)'),
    ]
    # 裸环境（env 全清）下三项必须仍是「开」——换读取来源不许把客户实例悄悄改成默认关
    from poc_pharma.shared import runtime_flags
    for _f in ("FF_TEAM_FEED", "FF_TEAM_PULSE", "FF_LOOSE_ENDS"):
        runtime_flags._CACHE.pop(_f, None)
    assert team_feed._enabled() is True
    assert team_pulse._enabled() is True
    assert loose_ends._enabled() is True
    for mod, needle in src_checks:
        assert needle in Path(mod.__file__).read_text(encoding="utf-8"), mod.__name__
    assert 'ff("FEISHU_ONBOARD", True)' in (ROOT / "shared/onboarding.py").read_text(encoding="utf-8")
    assert '"MEMORY_RECALL_VECTOR", "1"' in (ROOT / "shared/memory_router.py").read_text(encoding="utf-8")
    # 显式 =0 仍能关（一键回旧）
    monkeypatch.setenv("FF_MEMORY_ROUTER", "0")
    assert ff("MEMORY_ROUTER", default=True) is False


def test_调用点默认一致_不再各说各话():
    """同一开关全部 ff() 调用点默认值必须一致（否则 env 缺席时行为分裂）。"""
    import re
    pat = re.compile(r'ff\("(MEMORY_ROUTER|HANDOFF_CONTEXT|TEAM_FEED|TEAM_PULSE|LOOSE_ENDS|RESEARCH_V2)",\s*default=(True|False)\)')
    seen: dict[str, set[str]] = {}
    for f in ROOT.rglob("*.py"):
        if "tests" in f.parts:
            continue
        for m in pat.finditer(f.read_text(encoding="utf-8")):
            seen.setdefault(m.group(1), set()).add(m.group(2))
    for name, vals in seen.items():
        assert vals == {"True"}, f"{name} 调用点默认不一致: {vals}"


def test_定时任务失败_接了节流告警():
    src = (ROOT / "shared/scheduler_base.py").read_text(encoding="utf-8")
    assert "alert_notify" in src and "sched:{job_id}" in src.replace("f\"sched:{job_id}\"", "sched:{job_id}")
    assert "21600" in src   # 6h 节流


def test_到期提醒_随服务费与试用取消():
    """原锁「服务费/试用到期提醒接进 6h 循环」改写：计费只按积分，没有到期可提醒了——提醒函数与调用点都删；6h 循环里只剩积分余
    额提醒（check_and_remind）。"""
    assert "check_expiry_and_remind" not in (ROOT / "shared/points_reminder.py").read_text(encoding="utf-8")
    sb = (ROOT / "shared/service_base.py").read_text(encoding="utf-8")
    assert "check_expiry_and_remind" not in sb and "points_reminder.check_and_remind()" in sb


def test_无帧回退防双跑_两端接线():
    dash = (ROOT / "dashboard_api.py").read_text(encoding="utf-8")
    assert dash.count("ask:seen:") == 2          # ask-multi 落标记 + /ask 查标记
    assert "x_ask_retry" in dash
    api_ts = (REPO / "frontend/src/api.ts").read_text(encoding="utf-8")
    assert '"X-Ask-Retry": "1"' in api_ts
    chat = (REPO / "frontend/src/LiquidChat.tsx").read_text(encoding="utf-8")
    assert ", true);" in chat or ", true)" in chat   # 回退调用带 isRetry


def test_语义缓存失效_接台账同步且脚本存在():
    jobs = (ROOT / "agents/cockpit/scheduled_jobs.py").read_text(encoding="utf-8")
    assert "semantic_cache" in jobs and "bump_version" in jobs
    assert (ROOT / "scripts/flush_semantic_cache.py").exists()


def test_流式回退_有心跳保活():
    dash = (ROOT / "dashboard_api.py").read_text(encoding="utf-8")
    seg = dash[dash.index("async def _stream_task"):]
    seg = seg[:seg.index("async def _aggregate_replies")]
    assert 'timeout=15' in seg and '("ka", "")' in seg   # 回退期间 15s 心跳
