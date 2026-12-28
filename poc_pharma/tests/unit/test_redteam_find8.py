"""行为锁：老板成本面板。

症结＝几个后台自动任务按表跑、老板既看不见也关不掉，只能改 env 重启。

本锁守四件事：
①四个后台任务的开关判定必须走 runtime_flags（只读 env ＝ 面板上点了没用）；
②默认值不许被这次改造改掉（三个默认开、秘书汇报默认关）；
③成本端点结构稳定、每一路独立兜底（一路挂了不许整页 500）；
④**客户可见面只许积分口径**（禁 tokens/模型名/美元）。
"""
from __future__ import annotations

import pathlib
import re

import pytest

from poc_pharma.shared import runtime_flags

ROOT = pathlib.Path(__file__).resolve().parents[3]


# ══════════ ① 开关判定必须走 runtime_flags（否则面板开关是摆设） ══════════

@pytest.mark.parametrize("path,flag", [
    ("poc_pharma/agents/orchestrator/loose_ends.py", "FF_LOOSE_ENDS"),
    ("poc_pharma/agents/orchestrator/team_pulse.py", "FF_TEAM_PULSE"),
    ("poc_pharma/shared/team_feed.py", "FF_TEAM_FEED"),
    ("poc_pharma/shared/secretary_outbox.py", "FF_SECRETARY_REPORT"),
    ("poc_pharma/agents/orchestrator/standup.py", "FF_MORNING_STANDUP"),
])
def test_task_switch_reads_runtime_flags(path, flag):
    """判定走 runtime_flags.is_on(FLAG)——只读 env 的写法会让老板在面板上点了没反应。"""
    src = (ROOT / path).read_text(encoding="utf-8")
    assert f'is_on("{flag}"' in src, f"{path} 没走 runtime_flags.is_on({flag}) → 面板开关会是摆设"
    assert f'os.getenv("{flag}"' not in src, f"{path} 仍在直接读 env {flag}"


@pytest.mark.parametrize("flag", [
    "FF_LOOSE_ENDS", "FF_TEAM_PULSE", "FF_TEAM_FEED", "FF_SECRETARY_REPORT", "FF_MORNING_STANDUP",
])
def test_task_flags_are_toggleable(flag):
    """五个后台任务开关必须在白名单里，否则 set_flag 会拒绝（老板关不掉）。"""
    assert flag in runtime_flags.TOGGLEABLE


# ══════════ ② 默认值语义不许被改造改掉 ══════════

@pytest.mark.parametrize("flag,expected", [
    ("FF_LOOSE_ENDS", True),        # 原 ff(default=True)
    ("FF_TEAM_PULSE", True),        # 原 ff(default=True)
    ("FF_TEAM_FEED", True),         # 原 ff(default=True)
    ("FF_MORNING_STANDUP", True),   # 原来压根没开关＝恒开，补开关后必须仍默认开
    ("FF_SECRETARY_REPORT", False),  # 原 os.getenv(...,"0")＝默认关
    ("FF_RBAC", True),              # 权限管控出厂默认开
])
def test_flag_defaults_unchanged(flag, expected, monkeypatch):
    """env 与 Redis 都没设过时的默认值——改错＝客户实例的功能被悄悄开/关。"""
    monkeypatch.delenv(flag, raising=False)
    runtime_flags._CACHE.pop(flag, None)
    assert runtime_flags.is_on(flag) is expected


def test_env_still_overrides_default(monkeypatch):
    """env 显式设值仍优先于默认表（存量客户的 .env 配置不能失效）。"""
    monkeypatch.delenv("FF_LOOSE_ENDS", raising=False)
    runtime_flags._CACHE.pop("FF_LOOSE_ENDS", None)
    monkeypatch.setenv("FF_LOOSE_ENDS", "0")
    assert runtime_flags.is_on("FF_LOOSE_ENDS") is False
    monkeypatch.setenv("FF_LOOSE_ENDS", "1")
    assert runtime_flags.is_on("FF_LOOSE_ENDS") is True


def test_redis_cache_beats_env(monkeypatch):
    """老板在面板上设过 → Redis 缓存优先于 env（这才是「点了就生效」）。"""
    monkeypatch.setenv("FF_TEAM_PULSE", "1")
    runtime_flags._CACHE["FF_TEAM_PULSE"] = False
    try:
        assert runtime_flags.is_on("FF_TEAM_PULSE") is False
    finally:
        runtime_flags._CACHE.pop("FF_TEAM_PULSE", None)


# ══════════ ③ 成本端点：结构稳定 + 每一路独立兜底 ══════════

async def _call_cost(monkeypatch, *, multi_tenant=False, db_boom=False, points_boom=False):
    from contextlib import asynccontextmanager

    from poc_pharma import dashboard_api as d
    from poc_pharma.db import db_client
    from poc_pharma.shared import points, tenant

    async def _mt():
        return multi_tenant
    monkeypatch.setattr(tenant, "is_multi_tenant", _mt)

    async def _ps(eid):
        if points_boom:
            raise RuntimeError("points down")
        return {"balance": 5000, "ok": True, "in_grace": False, "grace_until": None}
    monkeypatch.setattr(points, "points_state", _ps)

    class _Conn:
        async def fetch(self, sql, *a):
            if db_boom:
                raise RuntimeError("db down")
            import datetime as _dt
            return [
                {"day": _dt.date(2026, 8, 1), "operator": "", "agent": "orchestrator",
                 "pts": 0, "calls": 20},
                {"day": _dt.date(2026, 8, 1), "operator": "ou_a", "agent": "sales",
                 "pts": 300, "calls": 5},
            ]

    @asynccontextmanager
    async def _gc(dsn=None):
        yield _Conn()
    monkeypatch.setattr(db_client, "get_connection", _gc)

    return await d.cost_overview(days=30, user={"enterprise_id": 1, "user_id": 1, "role": "boss"})


async def test_cost_overview_shape(monkeypatch):
    """结构稳定：四块都在，前端不用到处判空。"""
    r = await _call_cost(monkeypatch)
    for k in ("balance", "service", "usage", "auto_tasks", "note", "days"):
        assert k in r, f"成本总览缺 {k}"
    assert r["usage"]["human_points"] == 300
    assert r["usage"]["auto_calls"] == 20 and r["usage"]["human_calls"] == 5
    assert r["auto_tasks"] and all("name" in t and "on" in t for t in r["auto_tasks"])


async def test_background_zero_points_is_not_reported_as_free(monkeypatch):
    """后台任务照样给运行次数（次数多、分数少也看得见它在跑）。

    后台任务真扣分——原来「后台这部分目前不计入您的积分」的说明与 auto_billed=False 已不成立：auto_billed 恒 True（只留
    给旧桌面端），说明改讲「都按实际用量扣、不足 1 分先累计」。
    """
    r = await _call_cost(monkeypatch)
    u = r["usage"]
    assert u["auto_points"] == 0
    assert u["auto_calls"] > 0, "后台跑了却不给次数 → 老板会以为它没在跑"
    assert u["auto_billed"] is True
    assert "不计入" not in r["note"] and "累计" in r["note"]


async def test_projection_flags_small_sample(monkeypatch):
    """样本不足一周 → 预估要标不可靠，不能拿两天数据糊一个月账。"""
    r = await _call_cost(monkeypatch)
    assert r["usage"]["projection_reliable"] is False   # 造的数据只有 1 天
    assert r["usage"]["projected_month"] >= 0


async def test_multi_tenant_honest_unavailable(monkeypatch):
    """多租户下 vendor_usage 没有企业维度 → 诚实说不可用，绝不给出别家的数。"""
    r = await _call_cost(monkeypatch, multi_tenant=True)
    assert r["usage"].get("unavailable") == "multi-tenant"
    assert "total_points" not in r["usage"]


async def test_each_lane_degrades_independently(monkeypatch):
    """一路挂了其余照出（绝不整页 500）。"""
    r1 = await _call_cost(monkeypatch, db_boom=True)
    assert r1["usage"].get("unavailable") == "error"
    assert r1["balance"]["points"] == 5000          # 余额这路不受影响
    assert r1["auto_tasks"], "任务清单这路不受影响"

    r2 = await _call_cost(monkeypatch, points_boom=True)
    assert r2["balance"].get("error") == "unavailable"
    assert "total_points" in r2["usage"], "用量这路不受影响"


# ══════════ ④ 客户可见面只许积分口径 ══════════

async def test_no_technical_billing_terms_leak(monkeypatch):
    """返回体里不得出现 tokens/模型名/美元/成本微单位——客户面只讲积分与次数。"""
    import json

    r = await _call_cost(monkeypatch)
    blob = json.dumps(r, ensure_ascii=False).lower()
    for banned in ("token", "opus", "sonnet", "haiku", "claude", "usd", "美元",
                   "cost_micro", "input_tokens", "output_tokens", "模型"):
        assert banned not in blob, f"成本面板泄露技术口径：{banned}"


def test_panel_copy_has_no_internal_terms():
    """面板文案是顾客可见面：不许出现内部服务名/技术腔。"""
    src = (ROOT / "poc_pharma" / "dashboard_api.py").read_text(encoding="utf-8")
    seg = src[src.index("_AUTO_TASKS: list"):src.index("@router.get(\"/api/dashboard/cost-overview\")")]
    for banned in ("orchestrator", "cron", "LLM", "token"):
        assert banned not in seg, f"任务清单文案出现内部词：{banned}"


# ══════════ 前端铁律：两份 CostDetail 必须一比一 ══════════

def test_frontend_registers_cost_module():
    """注册表两侧都要挂上，否则点进去是空白。"""
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        src = (ROOT / "frontend" / "src" / f).read_text(encoding="utf-8")
        assert "cost: <CostDetail />" in src, f"{f} 未注册 cost 模块"
        assert re.search(r'cost:\s*"成本与用量"', src), f"{f} 未注册 cost 标题"


def test_deck_page_count_matches_cards():
    """卡片每页 4 张、多出来必须开新页（overflow:hidden 会裁掉第 5 张）。"""
    src = (ROOT / "frontend" / "src" / "ModuleDeck.tsx").read_text(encoding="utf-8")
    assert "extraCards" in src, "成本卡没进第三页"
    assert "PAGES.map" in src, "分页指示器仍写死 [0,1] → 第三页点不到"
    assert "% PAGES.length" in src, "翻页仍是两页硬编码 → 翻不到第三页"


def test_liquid_backfill_block_is_identical():
    """2.0 补接批（隐藏面板与新字段接入）：两壳同块逐字节一致（只换色令牌在文件头）。"""
    start, end = "// ── 2.0 补接批", "// ── 2.0 补接批 结束 ──"
    a = (ROOT / "frontend" / "src" / "ModuleDetail.tsx").read_text(encoding="utf-8")
    b = (ROOT / "frontend" / "src" / "LiquidModules.tsx").read_text(encoding="utf-8")
    assert start in a and end in a and start in b and end in b
    assert a[a.index(start):a.index(end)] == b[b.index(start):b.index(end)], "补接批两壳不一致"


def test_liquid_kb_tabs_identical():
    """知识库页签版（三页签 + 卡片·一样不许少）：两壳逐字节一致 + 区块一个不少。"""
    a = (ROOT / "frontend" / "src" / "ModuleDetail.tsx").read_text(encoding="utf-8")
    b = (ROOT / "frontend" / "src" / "LiquidModules.tsx").read_text(encoding="utf-8")
    segs = []
    for start, end in (("// ── 知识库页签版（", "// ── 知识库页签版 结束 ──"),
                       ("  // ── 知识库页签版·资料页（", "  // ── 知识库页签版·资料页 结束 ──")):
        assert start in a and end in a and start in b and end in b
        sa, sb = a[a.index(start):a.index(end)], b[b.index(start):b.index(end)]
        assert sa == sb, f"知识库页签版两壳不一致：{start}"
        segs.append(sa)
    blocks, view = segs
    # 三页签 + 徽标来源
    for k in ('["docs", t("资料")', '["redline", t("价格红线")', '["topics", t("主题页与收件箱")',
              "onPending={setKbRedN}", "onCount={setKbInboxN}", 'id="qk-redline-sec"', "KB_TAB_EVT"):
        assert k in view, f"资料页丢了「{k}」"
    # 资料页签：资料库（筛选+列表+命中）/ 上传（主按钮+四个次要）/ 自测 / 处理情况 / 向导历史 / 上传结果 / 台账提醒
    for k in ('"全部", "对外", "内部", "机密"', "KbHitTag", "kbView(", "kbDel(", "kbSetLevel(", "api.kbRestore",
              'setV("wizard")', 'setV("research")', "kbSelfTest", "kbDoClear", "kbDoUpload", "recheckMiss(", "markNA(",
              "kbReady", "kbReport", "kbLedgerWarn", "ignoreFile(", "重传这份", "<WizardHistoryBlock card />",
              "资料标「机密」后 AI 永远检索不到"):
        assert k in view, f"资料页丢了「{k}」"
    # 价格红线 / 覆盖体检 / 留存材料 / 主题页 / 收件箱：原动作全在
    for k in ("api.redlineAdd", "api.redlineRemove", "api.redlineSetLevel", "api.redlineRescan", "api.redlineExtract",
              "api.redlineHealthAck", "api.redlineHealthAckAll", "api.redlineSuggest", "<RedlineReviewList",
              "<RedlineMaterialsBlock card />", "这些都无需保护", "按建议确认", "无需保护", "未生效",
              "价格红线：任何角色（含老板）受管制/敏感品类均 0 价",
              "api.topicPageAction", "立即重蒸", "标记失效", "api.experienceConfirm", "api.experienceDelete",
              "api.experienceUpdateItems", "驳回删除"):
        assert k in blocks, f"红线/主题页/收件箱丢了「{k}」"
