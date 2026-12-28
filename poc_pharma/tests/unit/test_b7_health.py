"""客户健康度：客户机上报只有档位 / 是否 / 固定名单 / 老板可关 / 只在客户实例报；中央打分规则 / 看板汇总 /托管企业直接算
上线进度 / 迁移中央专用。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import health_beacon

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"


def test_档位边界() -> None:
    cases = {0: "0", 1: "1-2", 2: "1-2", 3: "3-5", 10: "6-10", 11: "11-20", 50: "21-50", 51: "51-200", 1000: "201-1000",
             1001: "1000+", -3: "0", "x": "0", None: "0"}
    for n, want in cases.items():
        assert health_beacon.bucket(n) == want, n


async def test_收集_只出档位与固定名单(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import go_live

    async def rd(eid: Any) -> dict:
        return {"online": True, "checks": [{"key": "kb", "ok": True}, {"key": "product", "ok": False},
                                           {"key": "secret_step", "ok": True}]}

    async def cnt(sql: str) -> int:
        return 37
    monkeypatch.setattr(go_live, "readiness", rd)
    monkeypatch.setattr(health_beacon, "_count", cnt)
    monkeypatch.setattr(health_beacon, "_channels", lambda: ["feishu", "wecom"])
    monkeypatch.setenv("CLIENT_VERSION", "1.3.74")
    w = await health_beacon.collect(1)
    assert set(w) == set(health_beacon.WIRE_FIELDS)
    assert w["golive"] == {"kb": True, "product": False} and w["online"] is True
    assert w["users_active_7d"] == "21-50" and w["kb_chunks"] == "21-50" and w["channels"] == ["feishu", "wecom"]
    assert w["version"] == "1.3.74"


async def test_发送_只在客户实例_老板关了不报_只发白名单(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import commerce_client as cc
    from poc_pharma.shared import tenant
    sent: list = []

    async def fake_call(method: str, path: str, **kw: Any) -> tuple[int, Any]:
        sent.append((path, kw["json"]))
        return 200, {"ok": True}

    async def own() -> int:
        return 3

    async def col(eid: Any) -> dict:
        return {**health_beacon.wire({}), "extra": "不该出去"}
    monkeypatch.setattr(cc, "call", fake_call)
    monkeypatch.setattr(tenant, "own_eid", own)
    monkeypatch.setattr(health_beacon, "collect", col)
    monkeypatch.setattr(cc, "relays", lambda: False)
    assert await health_beacon.send_once() == 0 and not sent
    monkeypatch.setattr(cc, "relays", lambda: True)
    monkeypatch.setattr(health_beacon, "enabled_for", lambda eid: False)
    assert await health_beacon.send_once() == 0 and not sent
    monkeypatch.setattr(health_beacon, "enabled_for", lambda eid: True)
    assert await health_beacon.send_once() == 200
    assert sent[0][0] == "/client/health" and set(sent[0][1]) == set(health_beacon.WIRE_FIELDS)


class _Conn:
    def __init__(self, data: dict[str, list]) -> None:
        self.data = data

    async def fetch(self, sql: str, *a: Any) -> list:
        for k, v in self.data.items():
            if k in sql:
                return v
        return []

    async def execute(self, sql: str, *a: Any) -> str:
        self.data.setdefault("_exec", []).append(a)
        return "OK"


def test_开关进老板面板_数据去向写明() -> None:
    from poc_pharma.shared import argus_egress, runtime_flags
    assert health_beacon.FLAG in runtime_flags.TOGGLEABLE and health_beacon.FLAG in runtime_flags._DEFAULT_ON
    v = next(d for d in argus_egress.DESTS if d["key"] == "vendor")
    assert "health_counts" in v["protections"] and "使用情况统计" in v["categories"]
    app = (ROOT / "frontend" / "src" / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert '["FF_HEALTH_BEACON", "使用情况上报"' in app and '["FF_AI_MONTHLY_REPORT", "AI 同事月报"' in app
