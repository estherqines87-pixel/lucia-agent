"""「计费与积分」修复锁。

托管企业对话中枢拆任务 / 汇总等 main 直跑模型的端点不扣分 → 入口钉计费上下文；kb_vision 重排按企业补 dash:{eid} 托管直
连调用没入账 → 每处 log_cache_usage + 结构锁「messages.create 之后必须入账」 私有化客户机健康探针每次扣 1 分 → 客户机
默认不调模型（改免费中央通路探测）+ 网关探测轮用量极小免扣 私有化「我的积分 / 成本与用量」积分恒 0、文案「后台不计积分」
→ 从中央账本拉按天 / 按用途扣分；删过时文案 main 直跑模型端点没积分闸 → 统一 _points_gate
私有化对外客服预算少算 → 网关回包带扣分回执，客户机按回执记账；拿不到只靠次数 托管积分明细英文代号 → 全登记、未知回落
「AI 同事服务」、三语 价目表缺 Sonnet 5 / 5.5 → 单列
小额调用逐次向上取整 → 不足 1 分按企业累计
长提示分档按原始量判档 / 服务方充值备注 / 托管用量行写企业号 / 判断中继计费型号
"""
# ruff: noqa: N802
from __future__ import annotations

import ast
import asyncio
import inspect
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
BACK = ROOT / "poc_pharma"
SRC = ROOT / "frontend" / "src"


def _dict_keys(name: str) -> set[str]:
    out: set[str] = set()
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', (SRC / name).read_text(encoding="utf-8")):
        try:
            out.add(json.loads(m.group(1)))
        except ValueError:
            pass
    return out


# ══════════ main 直跑模型的端点：积分闸 + 计费上下文 ══════════

async def test_积分闸_投射放行_用尽402_周报安静回空(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import points
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)

    async def _bad(_eid: int) -> dict[str, Any]:
        return {"ok": False, "balance": -30000}
    monkeypatch.setattr(points, "points_state", _bad)
    user = {"enterprise_id": 7, "user_id": 1, "role": "boss"}
    assert await d._points_ok(user) is False
    with pytest.raises(HTTPException) as ei:
        await d._points_gate(user)
    assert ei.value.status_code == 402 and ei.value.headers == {"X-QK-402": "points"}
    assert await d.weekly_brief(user=user) == {"text": "", "cached": False}
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://central.example")
    assert await d._points_ok(user) is True      # 投射客户机：中央网关 402 兜，本地幽灵钱包不拦人


async def test_ask_multi_积分用尽_SSE之前就402(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import points
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)

    async def _bad(_eid: int) -> dict[str, Any]:
        return {"ok": False, "balance": -1}
    monkeypatch.setattr(points, "points_state", _bad)
    body = d.DashboardAskMultiBody(message="帮我拆两件事")
    with pytest.raises(HTTPException) as ei:
        await d.dashboard_ask_multi(body=body, user={"enterprise_id": 7, "user_id": 3, "open_id": ""})
    assert ei.value.status_code == 402


def test_计费上下文_钉到本企业_用量按企业扣() -> None:
    import contextvars

    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import usage_tracker

    def _run() -> int:
        d._set_billing_ctx({"enterprise_id": 12, "open_id": ""})
        return usage_tracker._dash_eid()
    assert contextvars.copy_context().run(_run) == 12


async def test_kb_vision_重排任务按企业入账_不外溢(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_vision
    from poc_pharma.shared.kb_tool import current_chat_id
    seen: list[str] = []

    async def _tracked(scope: str, name: str, path: str, lt: str, retries: int, kw: dict[str, Any]) -> dict[str, Any]:
        seen.append(str(current_chat_id.get() or ""))
        return {}
    monkeypatch.setattr(kb_vision, "_tracked", _tracked)
    await asyncio.get_running_loop().create_task(kb_vision._requeued("internal:9", "a.pdf", "/x", "", 1, {"eid": None}))
    await asyncio.get_running_loop().create_task(kb_vision._requeued("internal", "b.pdf", "/x", "", 1, {"eid": 5}))
    await asyncio.get_running_loop().create_task(kb_vision._requeued("internal", "c.pdf", "/x", "", 1, {}))
    assert seen == ["dash:9:sys", "dash:5:sys", ""]
    assert str(current_chat_id.get() or "") == ""          # 只在任务自己的上下文里，不外溢到维护循环
    src = inspect.getsource(kb_vision.recover_orphans)
    assert "_requeued(scope, name, p, lt_path, retries + 1, kw)" in src


# ══════════ 结构锁：每次 messages.create 的回包都要入账 ══════════
# 白名单（原因写清）：只转发回包的薄包装 / 把回包交给调用方入账的函数 / 系统自检与中央自用工具。
_CREATE_EXEMPT: dict[tuple[str, str], str] = {
    ("shared/llm_fallback.py", "_dispatch"): "降级包装：回包原样交给调用方入账",
    ("shared/llm_fallback.py", "__aenter__"): "降级包装（流式）",
    ("shared/streaming.py", "create_maybe_stream"): "流式包装：回包交给调用方入账",
    ("shared/deep_research.py", "_web_search"): "回包返回给 run_research，调用方 log_cache_usage(_web_resp, 'deep_research_web')",
    ("shared/web_lookup.py", "_call"): "回包返回给 lookup，调用方 log_cache_usage(resp, ...)",
    ("shared/health_probe.py", "_check_llm"): "系统自检：私有化客户机经网关（探测轮免扣）；中央 / 自托管是自己的成本",
    ("shared/soul_builder.py", "_classify"): "中央自用的人设配置构建工具，不向任何企业收费",
}


def _create_calls() -> list[tuple[str, str, int, ast.AST, ast.AST]]:
    out: list[tuple[str, str, int, ast.AST, ast.AST]] = []
    for p in sorted(BACK.rglob("*.py")):
        rel = p.relative_to(BACK).as_posix()
        if rel.startswith(("tests/", "scripts/")) or "/tests/" in rel:
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for n in ast.walk(fn):
                if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                        and n.func.attr in ("create", "stream") and isinstance(n.func.value, ast.Attribute)
                        and n.func.value.attr == "messages"):
                    out.append((rel, fn.name, n.lineno, n, fn))
    return out


def _innermost_fn(rel: str, fn: ast.AST, call: ast.AST) -> ast.AST:
    """嵌套函数里的调用归最里层那个函数。"""
    best = fn
    for n in ast.walk(fn):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n is not fn:
            if any(c is call for c in ast.walk(n)):
                best = _innermost_fn(rel, n, call)
    return best


def _target_name(fn: ast.AST, call: ast.AST) -> str | None:
    for st in ast.walk(fn):
        if isinstance(st, ast.Assign) and any(c is call for c in ast.walk(st.value)):
            t = st.targets[0]
            if isinstance(t, ast.Name):
                return t.id
    return None


def _logged(fn: ast.AST, var: str) -> bool:
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")
            if name in ("log_cache_usage", "record", "charge_response") and n.args:
                a0 = n.args[0]
                if isinstance(a0, ast.Name) and a0.id == var:
                    return True
    return False


def test_结构锁_每次调模型的回包都入账() -> None:
    calls = _create_calls()
    assert len(calls) > 40, "扫描范围不对（调模型的点应有几十处）"
    bad: list[str] = []
    used_exempt: set[tuple[str, str]] = set()
    for rel, _outer, line, call, fn in calls:
        inner = _innermost_fn(rel, fn, call)
        fname = getattr(inner, "name", "")
        if (rel, fname) in _CREATE_EXEMPT:
            used_exempt.add((rel, fname))
            continue
        var = _target_name(inner, call)
        if not var or not _logged(inner, var):
            bad.append(f"{rel}:{line} {fname}（回包没进 log_cache_usage）")
    assert not bad, "调模型之后没入账（托管直连＝白送）：\n" + "\n".join(bad)
    assert used_exempt == set(_CREATE_EXEMPT), f"白名单有过期项：{set(_CREATE_EXEMPT) - used_exempt}"


# ══════════ 健康探针不再每次扣分 ══════════

def test_客户机定时探针_默认不调模型_改免费中央通路(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import health_probe
    monkeypatch.delenv("HEALTH_PROBE_LLM", raising=False)
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://central.example")
    assert health_probe.periodic_llm_default() is False
    monkeypatch.setenv("HEALTH_PROBE_LLM", "1")
    assert health_probe.periodic_llm_default() is True          # 显式写了以它为准
    monkeypatch.delenv("HEALTH_PROBE_LLM", raising=False)
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    assert health_probe.periodic_llm_default() is True          # 中央 / 自托管照旧
    sb = (BACK / "shared" / "service_base.py").read_text(encoding="utf-8")
    assert "check_llm = health_probe.periodic_llm_default()" in sb
    assert 'os.environ.get("HEALTH_PROBE_LLM", "1") == "1"' not in sb


async def test_中央通路探测_不调模型_结果进同一套告警(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import health_probe

    async def _ok() -> tuple[bool, str]:
        return True, ""

    async def _llm() -> tuple[bool, str]:
        raise AssertionError("定时探针不该真调模型")

    async def _central_bad() -> tuple[bool, str]:
        return False, "central:403"
    monkeypatch.setattr(health_probe, "_check_db", _ok)
    monkeypatch.setattr(health_probe, "_check_redis", _ok)
    monkeypatch.setattr(health_probe, "_check_llm", _llm)
    monkeypatch.setattr(health_probe, "_check_central", _central_bad)
    r = await health_probe.deep_check(check_central=True)
    assert r["ok"] is True and r["llm"] is False and r["detail"]["llm"] == "central:403"
    r2 = await health_probe.deep_check()
    assert r2["llm"] is None                                    # 两样都不查 → 与原来一致


async def test_中央通路探测_没配中央地址视为通过(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import health_probe
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    assert await health_probe._check_central() == (True, "")


async def _drain() -> None:
    for _ in range(4):
        await asyncio.sleep(0)


# ══════════ 小额调用：不足 1 分按企业累计，不少收不重复收 ══════════

# ══════════ 网关扣分回执 + 客户机对外客服预算按回执记 ══════════

async def test_对外客服预算_投射按回执记_没回执不报积分(monkeypatch: pytest.MonkeyPatch) -> None:
    from anthropic.types import Message

    from poc_pharma.shared import kefu_budget
    kefu_budget.reset_memory()

    async def _eid() -> str:
        return "7"

    async def _no_redis() -> Any:
        raise RuntimeError("no redis")
    monkeypatch.setattr(kefu_budget, "enterprise_key", _eid)
    monkeypatch.setattr(kefu_budget, "_get_redis", _no_redis)
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://central.example")
    base = {"id": "m", "type": "message", "role": "assistant", "model": "qk-brain", "content": [],
            "stop_reason": "end_turn", "stop_sequence": None}
    no_rcpt = Message.model_validate({**base, "usage": {"input_tokens": 9000, "output_tokens": 800}})
    assert await kefu_budget.charge_response(no_rcpt) == 0     # 本地没有计费真值 → 不自己折算
    assert (await kefu_budget.usage())["points"] is None       # 一张回执都没有 → 不报积分数
    with_rcpt = Message.model_validate({**base, "usage": {"input_tokens": 9000, "output_tokens": 800, "qk_points": 37.0}})
    assert await kefu_budget.charge_response(with_rcpt) == 37
    small = Message.model_validate({**base, "usage": {"input_tokens": 10, "output_tokens": 1, "qk_points": 0.0213}})
    assert await kefu_budget.charge_response(small) == 1       # 不足 1 分向上取整（宁可多算）
    assert (await kefu_budget.usage())["points"] == 38
    assert kefu_budget._receipt(SimpleNamespace(qk_points="x")) is None
    assert kefu_budget._receipt(SimpleNamespace(qk_points=True)) is None
    kefu_budget.reset_memory()


async def test_对外客服预算_没回执时只靠次数上限(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kefu_budget
    kefu_budget.reset_memory()

    async def _eid() -> str:
        return "8"

    async def _no_redis() -> Any:
        raise RuntimeError("no redis")
    monkeypatch.setattr(kefu_budget, "enterprise_key", _eid)
    monkeypatch.setattr(kefu_budget, "_get_redis", _no_redis)
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://central.example")
    monkeypatch.setenv("KEFU_DAILY_POINTS_CAP", "1")
    monkeypatch.setenv("KEFU_DAILY_CALLS_CAP", "0")
    for _ in range(3):
        await kefu_budget.charge_call("s1")
    assert await kefu_budget.check("s2") == ""                 # 积分上限没有可信数字 → 不拿它拦人
    kefu_budget.reset_memory()


# ══════════ 私有化「我的积分 / 成本与用量」读中央账本 ══════════

async def _cost(monkeypatch: pytest.MonkeyPatch, central: dict[str, Any] | None) -> dict[str, Any]:
    import datetime as _dt

    from poc_pharma import dashboard_api as d
    from poc_pharma.db import db_client
    from poc_pharma.shared import points, tenant

    async def _mt() -> bool:
        return False

    async def _st() -> dict[str, Any]:
        return {"balance": 5000, "ok": True, "in_grace": False, "grace_until": None, "ledger": []}

    async def _cu(days: int) -> dict[str, Any] | None:
        return central
    monkeypatch.setattr(tenant, "is_multi_tenant", _mt)
    monkeypatch.setattr(points, "fetch_central_points_state", _st)
    monkeypatch.setattr(d, "_central_usage", _cu)
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://central.example")

    class _Conn:
        async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
            return [{"day": _dt.date(2026, 11, 1), "operator": "", "agent": "orchestrator", "pts": 0, "calls": 20},
                    {"day": _dt.date(2026, 11, 1), "operator": "ou_a", "agent": "sales", "pts": 0, "calls": 5}]

    @asynccontextmanager
    async def _gc(dsn: Any = None) -> Any:
        yield _Conn()
    monkeypatch.setattr(db_client, "get_connection", _gc)
    return await d.cost_overview(days=30, user={"enterprise_id": 7, "user_id": 1, "role": "boss"})


async def test_成本面板_私有化积分来自中央账本_拆分只给次数(monkeypatch: pytest.MonkeyPatch) -> None:
    central = {"days": 30, "total": 900,
               "daily": [{"day": "2026-11-01", "points": 500, "calls": 40}, {"day": "2026-11-02", "points": 400, "calls": 30}],
               "by_purpose": [{"purpose": "AI 同事服务", "points": 700, "calls": 50},
                              {"purpose": "知识库整理", "points": 200, "calls": 20}]}
    r = await _cost(monkeypatch, central)
    u = r["usage"]
    assert u["total_points"] == 900 and u["source"] == "central"
    assert u["daily"] == [{"day": "11-01", "points": 500}, {"day": "11-02", "points": 400}]
    assert u["human_points"] is None and u["auto_points"] is None and u["split_points"] is False
    assert u["auto_calls"] == 20 and u["human_calls"] == 5      # 次数照本地（本地次数是准的）
    assert u["by_agent"][0] == {"agent": "AI 同事服务", "points": 700, "calls": 50}
    assert u["projected_month"] == 900 // 2 * 30 and u["days_counted"] == 2
    assert "不计入" not in r["note"] and "服务方的计费记录" in r["note"]
    blob = json.dumps(r, ensure_ascii=False).lower()
    for banned in ("token", "opus", "sonnet", "haiku", "claude", "usd", "美元", "模型"):
        assert banned not in blob


async def test_成本面板_私有化中央拉不到_诚实标不可用_不拿0冒充(monkeypatch: pytest.MonkeyPatch) -> None:
    r = await _cost(monkeypatch, None)
    assert r["usage"] == {"unavailable": "central"}


def test_前端_删掉不计积分文案_两壳一致_缺积分显示横杠() -> None:
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        s = (SRC / f).read_text(encoding="utf-8")
        assert 't("未计积分")' not in s and "后台这部分目前不计入您的积分" not in s, f
        assert 'u.human_points == null ? "—"' in s and 'u.auto_points == null ? "—"' in s, f
        assert "auto_billed: false" not in s, f
    for f in ("i18n_en.ts", "i18n_ms.ts"):
        k = _dict_keys(f)
        assert "未计积分" not in k and "后台这部分目前不计入您的积分，但确实在按表运行——看次数更准" not in k, f
        assert "这两项只统计次数；积分按用途分列在下面" in k, f


# ══════════ 积分明细用途名：全登记、未知回落、三语 ══════════

def _literal_codes() -> set[str]:
    codes: set[str] = set()
    for p in BACK.rglob("*.py"):
        rel = p.relative_to(BACK).as_posix()
        if rel.startswith(("tests/", "scripts/")) or "/tests/" in rel:
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and len(n.args) >= 2:
                f = n.func
                is_log = isinstance(f, ast.Name) and f.id == "log_cache_usage" or (
                    isinstance(f, ast.Attribute) and f.attr == "log_cache_usage")
                is_rec = (isinstance(f, ast.Attribute) and f.attr == "record"
                          and isinstance(f.value, ast.Name) and f.value.id == "usage_tracker")
                a1 = n.args[1]
                if (is_log or is_rec) and isinstance(a1, ast.Constant) and isinstance(a1.value, str):
                    codes.add(a1.value)
    return codes


def test_所有入账代号都已登记中文用途_未知回落() -> None:
    from poc_pharma.agents.argus import agent as argus_agent
    from poc_pharma.shared import kb_contextual, usage_tracker
    codes = _literal_codes() | {"web_lookup", argus_agent.USAGE_AGENT, kb_contextual.AGENT, "kb_vision", "hr", "judge"}
    assert len(codes) > 20
    missing = sorted(c for c in codes if c not in usage_tracker._NOTE_AGENT_CN)
    assert not missing, f"入账代号没登记中文用途（会原样进积分明细）：{missing}"
    for c in ("", "compat_retry", "something_new", "dispatch2"):
        assert usage_tracker._usage_note(c, 1, 1) == "AI 同事服务"
    for c, want in (("dispatch", "对话中枢拆分与汇总"), ("i18n", "翻译"), ("web_lookup", "联网查询"),
                    ("reviewer", "输出质检 服务"), ("judge", "智能判断"), ("sales", "Aria·销售 服务"),
                    ("kb_context", "知识库整理"), ("memory", "记忆整理")):
        assert usage_tracker._usage_note(c, 1, 1) == want, c
    for c in codes:
        note = usage_tracker._usage_note(c, 1, 1)
        assert not re.search(r"\b[a-z][a-z_]{2,}", note), (c, note)   # 不出英文代号


def test_原因白名单_判断中继与后台扣分不再回落系统计费() -> None:
    from poc_pharma.shared import points
    assert points._public_reason("gateway_judge") == "智能判断"
    assert points._public_reason("usage_deduct_bg") == "AI 用量"


def test_成本面板说明_三语都有() -> None:
    from poc_pharma import dashboard_api as d
    src = inspect.getsource(d.cost_overview)
    base = re.search(r'out\["note"\] = \(\n((?:\s+".*"\n)+)\s+\)', src)
    assert base
    note = "".join(re.findall(r'"([^"]*)"', base.group(1)))
    suf = re.search(r'out\["note"\] \+= "([^"]+)"', src)
    assert suf
    for f in ("i18n_en.ts", "i18n_ms.ts"):
        k = _dict_keys(f)
        assert note in k and note + suf.group(1) in k, f


# ══════════ Sonnet 5 / 5.5 单列价目 ══════════

def test_Sonnet5与55单列价目_46不变() -> None:
    from poc_pharma.shared import brain_tiers as bt
    from poc_pharma.shared import model_registry as m
    assert m.family_of(bt.STD5) == "sonnet5" and m._rates("sonnet5") == (2.0, 10.0, 0.2, 2.5)
    assert m.family_of(bt.STD5 + "-5") == "sonnet55" and m._rates("sonnet55") == (2.0, 10.0, 0.1, 2.5)
    assert m.family_of(bt.STD5 + "-20261001") == "sonnet5"            # 带日期后缀不当成次版本
    assert m.family_of(bt.STD) == "sonnet" and m._rates("sonnet") == (3.0, 15.0, 0.3, 3.75)
    src = (BACK / "shared" / "model_registry.py").read_text(encoding="utf-8")
    assert "shared/models.md" in src and "model-migration.md" in src   # 写明价格出处


# ══════════ 长提示分档按原始量判档 ══════════

def test_长提示分档_按原始提示总长判档_折算量只计价() -> None:
    from poc_pharma.shared import brain_tiers as bt
    from poc_pharma.shared import points
    assert points.prompt_kw(bt.MAX55, 1, 2, 3) == {}                  # 不分档家族：调用形状不变
    kw = points.prompt_kw(bt.LITE55, 40_000, 0, 50_000)
    assert kw == {"prompt": 90_000}
    usage = {"cache_creation_input_tokens": 50_000, "cache_creation": {"ephemeral_1h_input_tokens": 50_000}}
    cw_bill = points.billable_cache_write(usage)
    assert cw_bill == 80_000                                          # 40k + 80k = 12 万 > 10 万（原来会被抬进长提示档）
    short = points.cost_usd_for_usage(bt.LITE55, 40_000, 100, 0, cw_bill, **kw)
    old = points.cost_usd_for_usage(bt.LITE55, 40_000, 100, 0, cw_bill)
    assert short < old
    assert short == pytest.approx((40_000 * 0.10 + 100 * 0.50 + 80_000 * 0.125) / 1_000_000)


# ══════════ 托管用量行写企业号 / 服务方充值 / 判断中继型号 ══════════

async def test_用量行_网页会话写企业号_operator记dash(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.db import db_client
    from poc_pharma.shared import points, synthetic, usage_tracker
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    sink: list[tuple[str, tuple[Any, ...]]] = []

    class _Conn:
        async def execute(self, sql: str, *a: Any) -> None:
            sink.append((sql, a))

    @asynccontextmanager
    async def _gc(dsn: Any = None) -> Any:
        yield _Conn()

    async def _ok(*_a: Any, **_k: Any) -> bool:
        return True

    async def _no_syn() -> set[int]:
        return set()
    monkeypatch.setattr(db_client, "get_connection", _gc)
    monkeypatch.setattr(points, "deduct_points", _ok)
    monkeypatch.setattr(synthetic, "eids", _no_syn)
    await usage_tracker._persist("", "dispatch", 10, 5, 0, pts=3, cost_micro=9, model="opus55", ent_fallback=11)
    sql, args = [x for x in sink if "INSERT INTO vendor_usage" in x[0]][-1]
    assert "enterprise_id" in sql and "COALESCE(vendor_usage.enterprise_id, EXCLUDED.enterprise_id)" in sql
    assert args[1] == "dash:11" and args[-1] == 11
    from poc_pharma import dashboard_api as d
    assert d._cost_is_human("dash:11")                               # 网页会话是人发起的


def test_前端_简历上传遇积分402不弹全屏停服层() -> None:
    """hr_screen 新挂了积分闸：api.ts 的简历上传原来见 402 一律弹「服务已暂停」全屏层——改成与 req() 同一分型。"""
    s = (SRC / "api.ts").read_text(encoding="utf-8")
    seg = s[s.index("hrScreen: async"):s.index("redlineExtract: async")]
    assert 'r.headers.get("X-QK-402")' in seg and "if (!isPoints) _onSuspended?.(msg);" in seg
    assert '_onSuspended?.("服务已暂停，请联系服务提供商。"); throw e; }' not in seg
