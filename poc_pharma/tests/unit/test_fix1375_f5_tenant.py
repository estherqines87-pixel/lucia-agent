# ruff: noqa: N802
"""托管多企业三处（⚪b）。

① 托管栈上「使用情况上报预览」不再把整库（所有企业合计）的档位数回给任意一家的老板；
② 「数据去向」照实：授权令牌不再列在「从未离开本服务器」，新增「授权中转」去向（锁在 test_v1105_argus_egress.LOCKS）；
③ 字段映射 / 数据体检的后台循环只跑在用的企业（已停用 / 暂停 / 待开通 / 巡检测试 / 演示企业跳过）。全部替身，不连库。"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]


# ── ① 上报预览 ──────────────────────────────────────────────────────────────────────
@pytest.fixture()
def beacon(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from poc_pharma.db import db_client
    from poc_pharma.shared import feature_usage, go_live, health_beacon
    seen: list[str] = []

    async def _count(sql: str) -> int:
        seen.append(sql)
        return 4321                      # 假装整库有这么多

    class _Conn:
        async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
            seen.append(sql)
            return [{"k": a[0][0], "n": 999}] if a and a[0] else []

        async def fetchval(self, sql: str, *a: Any) -> int:
            seen.append(sql)
            return 777

        async def __aenter__(self) -> _Conn:
            return self

        async def __aexit__(self, *e: Any) -> bool:
            return False

    async def _rd(eid: Any) -> dict[str, Any]:
        seen.append("readiness")
        return {"checks": [], "online": True}
    monkeypatch.setattr(db_client, "get_connection", lambda: _Conn())
    monkeypatch.setattr(health_beacon, "_count", _count)
    monkeypatch.setattr(go_live, "readiness", _rd)
    monkeypatch.setattr(feature_usage, "_flywheel_on", lambda: True)
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    return {"seen": seen}


async def test_托管栈_预览不算不回任何整库数字(beacon: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """审计复现：企业 2 的老板拿到 users_total=1000+、colleague_chat=201-1000，被调到的 SQL 没有一句带企业条件。"""
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    from poc_pharma import c10_api
    out = await c10_api.health_beacon_preview(user={"user_id": 21, "enterprise_id": 2, "role": "boss"})
    assert out["hosted"] is True and out["payload"] is None and out["enabled"] is False and out["private"] is False
    assert beacon["seen"] == []                                   # 一句计数都没跑
    assert out["names"]["features"] and out["window_days"]        # 前端要的固定名单照给（不含任何数字）
    assert "1000+" not in str(out) and "201-1000" not in str(out)


async def test_独立部署_预览照旧(beacon: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "0")
    from poc_pharma import c10_api
    out = await c10_api.health_beacon_preview(user={"user_id": 1, "enterprise_id": 1, "role": "boss"})
    assert out["hosted"] is False and out["payload"]["users_total"] != "0" and out["payload"]["features"]
    assert beacon["seen"]


def test_前端_托管没有上报内容时照实说_不显示空表() -> None:
    src = (ROOT / "frontend/src/BeaconPreview.tsx").read_text(encoding="utf-8")
    assert 'st === "ok" && d && !d.payload' in src and 'st === "ok" && d && d.payload' in src
    key = "这套部署由服务方托管，数据本来就在服务方那里，不需要上报，所以没有上报内容可看。"
    assert f't("{key}")' in src
    for f in ("i18n_en.ts", "i18n_ms.ts"):
        assert f'"{key}": "' in (ROOT / "frontend/src" / f).read_text(encoding="utf-8"), f


# ── ② 数据去向 ──────────────────────────────────────────────────────────────────────
# ── ③ 后台循环 ──────────────────────────────────────────────────────────────────────
async def test_字段映射与数据体检_多企业下只跑在用的企业(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.db import db_client
    from poc_pharma.shared import data_health, field_mapping, synthetic
    ents = {1: "active", 2: "suspended", 3: "banned", 4: "pending", 5: "active", 9: "active"}
    sqls: list[str] = []

    class _Conn:
        async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
            sqls.append(sql)
            ok = [e for e, s in ents.items() if s == "active"] if "status='active'" in sql else list(ents)
            return [{"enterprise_id": e} for e in ok]

    @asynccontextmanager
    async def _gc() -> Any:
        yield _Conn()

    async def _fake(r: Any = None) -> frozenset[int]:
        return frozenset({9})                                    # 巡检测试 / 演示企业
    monkeypatch.setattr(db_client, "get_connection", _gc)
    monkeypatch.setattr(synthetic, "eids", _fake)
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    assert await field_mapping._eids() == [1, 5]                 # 审计复现：原来是全部六家
    assert await data_health._eids() == [1, 5]                   # 数据体检共用同一份名单
    assert all("status='active'" in s for s in sqls)


async def test_字段映射与数据体检_独立部署照旧只跑自己(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import field_mapping, tenant

    async def _own() -> int:
        return 7
    monkeypatch.setenv("FF_MULTI_TENANT", "0")
    monkeypatch.setattr(tenant, "own_eid", _own)
    assert await field_mapping._eids() == [7]
