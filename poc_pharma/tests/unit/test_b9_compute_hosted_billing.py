# ruff: noqa: N802, F811
"""计算环境托管开放 + 按算力扣积分（口径照服务器出片 compute_billing）。

私有化恒 0 且不碰库 / 缓存库；托管按 max(CPU 秒, 墙钟秒) × 机器时价 ÷ 参考核数 扣、不足 1 分累计、明细只写「数据计算」；
托管开放开关服务方后台 > env > 出厂关；跑前查积分；每家企业同时最多 1 个；出图那一趟也计；基础设施失败不扣；
价格红线出口照旧（受管制名出现 → 结构化标记）。
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from poc_pharma import compute_api as ca
from poc_pharma.shared import compute_billing as cb
from poc_pharma.shared import compute_client as cc
from poc_pharma.shared import points
from poc_pharma.shared import sandbox_billing as sb
from poc_pharma.tests.unit.test_compute_sandbox_1107 import (  # noqa: F401 （夹具按名字注入）
    _res,
    _table_bytes,
    env,
    pipeline,
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    sb._VENDOR.clear()
    sb._VENDOR_AT[0] = 0.0
    for k in (sb.HOSTED_ENV, sb.REF_VCPUS_ENV, "COMPUTE_BILLING", "COMPUTE_USD_PER_HOUR"):
        monkeypatch.delenv(k, raising=False)
    cb._VENDOR.clear()
    cb._VENDOR_ON.clear()


class _Spy:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []


def _hosted(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    from poc_pharma.shared import hosting
    monkeypatch.setattr(hosting, "is_hosted", lambda: on)


def _no_io(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("私有化不许碰库 / 缓存库")
    monkeypatch.setattr(points, "deduct_points", _boom)
    monkeypatch.setattr(points, "accrue_points", _boom)
    monkeypatch.setattr(points, "points_state", _boom)
    monkeypatch.setattr(sb, "_redis", _boom)
    monkeypatch.setattr(cb, "_redis", _boom)


# ═══════════════ 私有化恒 0 ═══════════════
def test_私有化_不扣不拦_不碰库不碰缓存库(monkeypatch: pytest.MonkeyPatch) -> None:
    _hosted(monkeypatch, False)
    _no_io(monkeypatch)
    assert asyncio.run(sb.charge(7, usage=[{"cpu_s": 999, "wall_s": 999}])) == 0
    assert asyncio.run(sb.allowed(7)) is True
    assert asyncio.run(sb.take_slot(7, 60)) == "free"
    asyncio.run(sb.release_slot(7, "free"))
    asyncio.run(sb.refresh(force=True))
    assert sb.hosted_open() is False


# ═══════════════ 成本公式 ═══════════════
def test_成本_按CPU秒与墙钟秒取大_除以参考核数() -> None:
    assert sb.billable_cpu_s(10, 3) == 10 and sb.billable_cpu_s(1, 120) == 120, "睡着也占名额：至少按 1 核×时长"
    assert sb.billable_cpu_s("x", None) == 0
    assert sb.cost_usd(3600 * 16, 0) == pytest.approx(cb.DEFAULTS["usd_per_hour"]), "16 核跑满一小时 = 一台机器一小时"
    assert sb.cost_usd(120, 120) == pytest.approx(0.80 * 120 / 3600 / 16)


def test_参考核数_服务方后台大于env大于默认_越界不认(monkeypatch: pytest.MonkeyPatch) -> None:
    assert sb.ref_vcpus() == 16.0
    monkeypatch.setenv(sb.REF_VCPUS_ENV, "8")
    assert sb.ref_vcpus() == 8.0
    monkeypatch.setenv(sb.REF_VCPUS_ENV, "9999")
    assert sb.ref_vcpus() == 16.0
    sb._VENDOR["ref_vcpus"] = 4.0
    assert sb.ref_vcpus() == 4.0


# ═══════════════ 托管开放开关 ═══════════════
def test_托管开放_出厂关_env开_服务方后台说了算(monkeypatch: pytest.MonkeyPatch) -> None:
    assert sb.DEFAULT_HOSTED_OPEN is False and sb.hosted_open() is False and sb.hosted_open_source() == "default"
    monkeypatch.setenv(sb.HOSTED_ENV, "1")
    assert sb.hosted_open() is True and sb.hosted_open_source() == "env"
    sb._VENDOR["hosted_open"] = False
    assert sb.hosted_open() is False and sb.hosted_open_source() == "vendor"


def test_托管判定_开了才放托管企业_自家企业与私有化不受影响(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import tenant
    _hosted(monkeypatch, True)
    monkeypatch.setattr(tenant, "is_home", lambda eid: int(eid) == 1)
    assert ca._hosted_closed(5) is True and ca._hosted_closed(1) is False
    sb._VENDOR["hosted_open"] = True
    assert ca._hosted_closed(5) is False
    _hosted(monkeypatch, False)
    sb._VENDOR["hosted_open"] = False
    assert ca._hosted_closed(5) is False


class _R:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}

    async def get(self, k: str) -> Any:
        return self.kv.get(k)

    async def set(self, k: str, v: Any, ex: Any = None, nx: bool = False) -> bool:
        if nx and k in self.kv:
            return False
        self.kv[k] = v
        return True

    async def delete(self, k: str) -> None:
        self.kv.pop(k, None)


def test_服务方后台设置_存缓存库_校验(monkeypatch: pytest.MonkeyPatch) -> None:
    _hosted(monkeypatch, True)
    r = _R()

    async def _redis() -> _R:
        return r
    monkeypatch.setattr(sb, "_redis", _redis)
    view = asyncio.run(sb.set_settings({"hosted_open": True, "ref_vcpus": 8}, by="v1"))
    assert view["hosted_open"] is True and view["ref_vcpus"] == 8.0 and view["hosted_open_source"] == "vendor"
    saved = json.loads(r.kv[sb.REDIS_KEY])
    assert saved["hosted_open"] is True and saved["by"] == "v1"
    with pytest.raises(sb.SettingError):
        asyncio.run(sb.set_settings({"hosted_open": "yes"}))
    with pytest.raises(sb.SettingError):
        asyncio.run(sb.set_settings({"ref_vcpus": 0}))
    view = asyncio.run(sb.set_settings({"hosted_open": None}))
    assert view["hosted_open_source"] == "default" and view["hosted_open"] is False


# ═══════════════ 托管扣分 ═══════════════
def test_托管_累计满一分才扣_明细写数据计算(monkeypatch: pytest.MonkeyPatch) -> None:
    _hosted(monkeypatch, True)

    async def _billable(eid: Any) -> bool:
        return True
    monkeypatch.setattr(cb, "billable", _billable)
    spy = _Spy()
    acc: dict[str, float] = {}

    async def _accrue(key: str, pf: float) -> int:
        acc[key] = acc.get(key, 0.0) + pf
        whole = int(acc[key])
        acc[key] -= whole
        spy.calls.append(("accrue", (key, pf)))
        return whole

    async def _deduct(eid: int, pts: int, reason: str = "", note: str = "") -> bool:
        spy.calls.append(("deduct", (eid, pts, reason, note)))
        return True

    async def _rec(agent: str, pts: int, cost: int, eid: Any = None) -> None:
        spy.calls.append(("usage", (agent, pts, eid)))
    monkeypatch.setattr(points, "accrue_points", _accrue)
    monkeypatch.setattr(points, "deduct_points", _deduct)
    monkeypatch.setattr(cb, "_record_usage", _rec)
    monkeypatch.setattr(cb, "points_float", lambda cost: cost * 1000.0)     # 换算真值不在源码里：测试按 1 美元 = 1000 分
    small = [{"cpu_s": 1.0, "wall_s": 2.0}]                                    # 0.8×2/3600/16×1000 ≈ 0.028 分
    assert asyncio.run(sb.charge(5, usage=small)) == 0
    assert not any(c[0] == "deduct" for c in spy.calls), "不到 1 分只累计"
    big = [{"cpu_s": 3000.0, "wall_s": 1500.0}, {"cpu_s": 10.0, "wall_s": 60.0}]   # 用户程序 + 出图那一趟
    got = asyncio.run(sb.charge(5, usage=big))
    want_pf = 0.80 * (3000 + 60) / 3600 / 16 * 1000
    assert got == int(want_pf + 0.028) and got >= 42
    d = [c for c in spy.calls if c[0] == "deduct"][-1][1]
    assert d == (5, got, "compute_sandbox", "数据计算")
    assert ("usage", ("compute_sandbox", got, 5)) in spy.calls
    assert points._public_reason("compute_sandbox") == "数据计算" == sb.NOTE


def test_积分明细标题_英马词典齐() -> None:
    from pathlib import Path
    src = Path(__file__).resolve().parents[3] / "frontend/src"
    for f in ("i18n_en.ts", "i18n_ms.ts"):
        assert '  "数据计算": ' in (src / f).read_text(encoding="utf-8"), f
    bad = ("token", "模型", "CPU", "美元", "$", "算力", "compute")
    assert not any(b.lower() in sb.NOTE.lower() for b in bad)
    for m in sb.MSG.values():
        assert not any(b.lower() in m.lower() for b in bad), m


def test_公平_每家企业同时最多一个_令牌对上才删(monkeypatch: pytest.MonkeyPatch) -> None:
    _hosted(monkeypatch, True)
    r = _R()

    async def _redis() -> _R:
        return r
    monkeypatch.setattr(sb, "_redis", _redis)
    t1 = asyncio.run(sb.take_slot(5, 60))
    assert t1 and t1 != "free"
    assert asyncio.run(sb.take_slot(5, 60)) is None, "同一家第二个排不上"
    assert asyncio.run(sb.take_slot(6, 60)), "别家照常"
    asyncio.run(sb.release_slot(5, "别人的令牌"))
    assert "compute:ent:5" in r.kv
    asyncio.run(sb.release_slot(5, t1))
    assert "compute:ent:5" not in r.kv


# ═══════════════ 接进 run_compute ═══════════════
@pytest.fixture
def hosted_pipe(pipeline: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    _hosted(monkeypatch, True)
    state: dict[str, Any] = {"ok": True, "charged": [], "slot": "tok", "released": []}

    async def _allowed(eid: Any) -> bool:
        return state["ok"]

    async def _charge(eid: Any, *, usage: list[dict[str, Any]]) -> int:
        state["charged"].append((eid, [dict(u) for u in usage]))
        return 3

    async def _take(eid: Any, ttl: int) -> str | None:
        return state["slot"]

    async def _rel(eid: Any, tok: Any) -> None:
        state["released"].append(tok)
    monkeypatch.setattr(sb, "allowed", _allowed)
    monkeypatch.setattr(sb, "charge", _charge)
    monkeypatch.setattr(sb, "take_slot", _take)
    monkeypatch.setattr(sb, "release_slot", _rel)
    state["pipe"] = pipeline
    return state


def _go() -> dict[str, Any]:
    return asyncio.run(ca.run_compute(ca._Body(chat_id="dash:1:7:main", agent="cockpit", code="import lucia\nprint(1)",
                                               purpose="汇总", inputs=[], data={})))


def test_跑前积分不够_不跑(hosted_pipe: dict[str, Any]) -> None:
    hosted_pipe["ok"] = False
    out = _go()
    assert out["ok"] is False and out["code"] == "no_points" and "积分不足" in out["message"]
    assert hosted_pipe["pipe"]["jobs"] == [] and hosted_pipe["charged"] == []


def test_同一家已有一个在跑_报忙_不跑(hosted_pipe: dict[str, Any]) -> None:
    hosted_pipe["slot"] = None
    out = _go()
    assert out["code"] == "busy_ent" and hosted_pipe["pipe"]["jobs"] == []


def test_跑完按两趟用量扣一次_名额放掉(hosted_pipe: dict[str, Any]) -> None:
    spec = json.dumps({"kind": "chart", "type": "bar", "title": "R1", "x": ["一层"],
                       "series": [{"name": "数量", "unit": "个", "values": [3]}]},
                      ensure_ascii=False).encode()
    hosted_pipe["pipe"]["result"] = _res("ok", [({"name": "c.chart.json", "kind": "chart", "size": len(spec)}, spec)])
    out = _go()
    assert out["ok"] is True
    assert len(hosted_pipe["charged"]) == 1
    eid, usage = hosted_pipe["charged"][0]
    assert eid == 1 and len(usage) == 2, "用户程序那一趟 + 出图那一趟"
    assert usage[0]["wall_s"] == 1.2 and usage[0]["cpu_s"] == 1.0
    assert hosted_pipe["released"] == ["tok"]


def test_计算环境连不上_不扣分_名额放掉(hosted_pipe: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    async def _down(**k: Any) -> Any:
        raise cc.ComputeUnavailableError("down")
    monkeypatch.setattr(cc, "run", _down)
    out = _go()
    assert out["code"] == "unavailable" and hosted_pipe["charged"] == [] and hosted_pipe["released"] == ["tok"]


def test_价格红线_托管路径_受管制名出现照样打结构化标记_文字抹价(hosted_pipe: dict[str, Any]) -> None:
    from poc_pharma.shared.rx_filter import filter_rx_price
    tb = _table_bytes(["产品", "数量", "金额"], [["管制品A", 3, 384.0]])
    hosted_pipe["pipe"]["result"] = _res("管制品A 单价 128 元，合计 384 元",
                                          [({"name": "汇总.table.json", "kind": "table", "size": len(tb)}, tb)])
    out = _go()
    assert out["ok"] and out["is_prescription"] is True and "128" not in out["summary"] and "384" not in out["summary"]
    assert "384" not in filter_rx_price("管制品A 合计 384 元", str({k: v for k, v in out.items() if k != "files"}))
    assert len(hosted_pipe["charged"]) == 1
