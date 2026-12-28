"""功能使用度（服务方后台·只计次数）。

锁住：① 只按写死的功能名单计数、只报档位、读不到不报（不当 0）、匿名统计关着不报按工具数的那几项；
② 随「使用情况上报」一起发（同一个开关 FF_HEALTH_BEACON）·上报体白名单·中央收到再清洗一遍；四个来源的 SQL 不选任何内容 / 人名列；
③ 老板在开关旁能看到报了什么（与真正发出的同一份）·只老板；④ 服务方后台一张表（几家在用 / 几家报了 / 各档位）；
⑤ 报的内容变了 → 升级后开着的老客户提醒老板一次；Argus 数据去向照实写。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from poc_pharma import c10_api, dashboard_api
from poc_pharma.shared import feature_usage as fu
from poc_pharma.shared import health_beacon as hb

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"
PKG = Path(__file__).resolve().parents[2]


def _all_counts(n: int) -> dict[str, dict[str, int] | None]:
    out: dict[str, dict[str, int] | None] = {}
    for kind in ("agent", "upload", "tool"):
        out[kind] = {v: n for v in fu._values(kind)}
    out["table"] = {"approvals": n}
    return out


def test_名单写死_代号唯一_中文名都有三语() -> None:
    assert len(fu.FEATURE_KEYS) == len(set(fu.FEATURE_KEYS)) >= 30
    en = (SRC / "i18n_en.ts").read_text(encoding="utf-8")
    ms = (SRC / "i18n_ms.ts").read_text(encoding="utf-8")
    for k, name, srcs in fu.FEATURES:
        assert k.isascii() and k == k.lower() and len(k) <= 24
        assert f'  {json.dumps(name, ensure_ascii=False)}:' in en and f'  {json.dumps(name, ensure_ascii=False)}:' in ms, name
        assert all(kind in ("agent", "upload", "tool", "table") for kind, _v in srcs)


def test_计数按档位_读不到的来源不报_不当成0() -> None:
    got = fu.tally(_all_counts(7))
    assert set(got) == set(fu.FEATURE_KEYS)
    assert got["kefu"] == "6-10" and got["chat_files"] == "21-50"            # 4 个入口 × 7 = 28
    c = _all_counts(0)
    c["tool"] = None
    got2 = fu.tally(c)
    assert "quotation" not in got2 and "compute" not in got2                 # 按工具数的那几项：读不到不报
    assert got2["kb_upload"] == "0"                                          # 读得到但没用过 = 0
    c["table"] = None
    assert "approvals" not in fu.tally(c)


async def test_匿名统计关着_按工具数的那几项不报(monkeypatch: pytest.MonkeyPatch) -> None:
    class _C:
        async def fetch(self, sql: str, vals: list[str]) -> list[dict[str, Any]]:
            assert "operator" not in sql and "name_enc" not in sql            # 不读人 / 文件名
            return [{"k": v, "n": 3} for v in vals]

        async def fetchval(self, sql: str) -> int:
            return 2
    monkeypatch.setattr(fu, "_flywheel_on", lambda: False)
    got = fu.tally(await fu._counts(_C()))
    assert "quotation" not in got and got["kefu"] == "3-5" and got["approvals"] == "1-2"
    monkeypatch.setattr(fu, "_flywheel_on", lambda: True)
    assert fu.tally(await fu._counts(_C()))["quotation"] == "3-5"


def test_四个来源的SQL只数次数() -> None:
    for sql in [*fu._SQL.values(), *fu._TABLE_SQL.values()]:
        low = sql.lower().replace("::text[]", "")
        for bad in ("operator", "name_enc", "text", "payload", "task_text", "account", "content"):
            assert bad not in low, (bad, sql)
        assert "count(" in low or "sum(" in low


def test_清洗_只留名单与档位() -> None:
    raw = {"quotation": "6-10", "客户名": "1-2", "kb_upload": "张三", "approvals": 37, "compute": "1000+", "kefu": None}
    assert fu.clean(raw) == {"quotation": "6-10", "compute": "1000+"}
    assert fu.clean("x") == {} and fu.clean(None) == {}


async def test_随使用情况上报一起发_白名单_同一个开关(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import commerce_client as cc
    from poc_pharma.shared import go_live, tenant
    sent: list[Any] = []

    async def rd(eid: Any) -> dict[str, Any]:
        return {"online": False, "checks": []}

    async def cnt(sql: str) -> int:
        return 4

    async def feats() -> dict[str, str]:
        return {"quotation": "3-5", "kefu": "0"}

    async def fake_call(method: str, path: str, **kw: Any) -> tuple[int, Any]:
        sent.append(kw["json"])
        return 200, {}

    async def own() -> int:
        return 3
    monkeypatch.setattr(go_live, "readiness", rd)
    monkeypatch.setattr(hb, "_count", cnt)
    monkeypatch.setattr(hb, "_channels", lambda: [])
    monkeypatch.setattr(fu, "collect", feats)
    monkeypatch.setattr(cc, "call", fake_call)
    monkeypatch.setattr(cc, "relays", lambda: True)
    monkeypatch.setattr(tenant, "own_eid", own)
    monkeypatch.setattr(hb, "enabled_for", lambda eid: False)
    assert await hb.send_once() == 0 and not sent                          # 老板关了上报：功能使用度也不报
    monkeypatch.setattr(hb, "enabled_for", lambda eid: True)
    assert await hb.send_once() == 200
    assert set(sent[0]) == set(hb.WIRE_FIELDS) and sent[0]["features"] == {"quotation": "3-5", "kefu": "0"}


def test_中央存得下_满名单也不截断() -> None:
    w = hb.wire({"version": "1.3.75", "golive": dict.fromkeys(hb.GOLIVE_KEYS, True), "online": True,
                 "users_active_7d": "201-1000", "users_total": "201-1000", "kb_chunks": "201-1000", "turns_7d": "201-1000",
                 "channels": list(hb.CHANNEL_KEYS), "ts": int(time.time()), "features": dict.fromkeys(fu.FEATURE_KEYS, "201-1000")})
    assert len(json.dumps(w, ensure_ascii=False)) < 4000                     # cust_health.store_beacon 存 4000 字以内


def _app(role: str) -> TestClient:
    async def boss() -> dict[str, Any]:
        if role != "boss":
            from fastapi import HTTPException
            raise HTTPException(status_code=403, detail="只有老板能看")
        return {"user_id": 1, "role": "boss", "enterprise_id": 3}
    app = FastAPI()
    app.include_router(c10_api.router)
    app.dependency_overrides[dashboard_api._boss_only] = boss
    return TestClient(app)


def test_老板能看报了什么_与真正发出的同一份(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import commerce_client as cc

    async def col(eid: Any) -> dict[str, Any]:
        return {**hb.wire({"features": {"quotation": "3-5"}, "version": "1.3.75"}), "extra": "不该出现"}
    monkeypatch.setattr(hb, "collect", col)
    monkeypatch.setattr(hb, "enabled_for", lambda eid: True)
    monkeypatch.setattr(cc, "relays", lambda: True)
    r = _app("boss").get("/api/dashboard/health-beacon/preview")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["enabled"] is True and d["private"] is True and set(d["payload"]) == set(hb.WIRE_FIELDS)
    assert d["payload"]["features"] == {"quotation": "3-5"} and "extra" not in json.dumps(d, ensure_ascii=False)
    assert d["names"]["features"]["quotation"] == "报价单" and d["window_days"] == 30
    assert _app("staff").get("/api/dashboard/health-beacon/preview").status_code == 403


async def test_报的内容变了_开着就提醒老板一次(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import asynccontextmanager

    from poc_pharma.db import db_client
    from poc_pharma.shared import runtime_flags, tenant
    from poc_pharma.shared import upgrade_notices as un
    store: dict[str, str] = {}
    sent: list[str] = []

    class _R:
        async def hexists(self, k: str, f: str) -> bool:
            return f in store

        async def hsetnx(self, k: str, f: str, v: str) -> bool:
            if f in store:
                return False
            store[f] = v
            return True

    class _Conn:
        async def fetchval(self, sql: str) -> bool:
            return True

    @asynccontextmanager
    async def _gc(*a: Any, **k: Any):  # noqa: ANN202
        yield _Conn()

    async def _r() -> _R:
        return _R()

    async def _mt() -> bool:
        return False

    async def _notify(text: str, *, security: bool) -> None:
        sent.append(text)
    monkeypatch.setattr(un, "_redis", _r)
    monkeypatch.setattr(un, "_notify_boss", _notify)
    monkeypatch.setattr(tenant, "is_multi_tenant", _mt)
    monkeypatch.setattr(db_client, "get_connection", _gc)
    monkeypatch.setattr(runtime_flags, "origin", lambda fk: "boss")          # 老板自己开的也提醒（报的内容变了）
    monkeypatch.setattr(runtime_flags, "is_on", lambda fk: fk == "FF_HEALTH_BEACON")
    assert await un.feature_usage_notice() == "sent"
    assert len(sent) == 1 and "各功能近 30 天按档位的使用次数" in sent[0] and "看看报了什么" in sent[0]
    assert await un.feature_usage_notice() == "already" and len(sent) == 1
    store.clear()
    monkeypatch.setattr(runtime_flags, "is_on", lambda fk: False)
    assert await un.feature_usage_notice() == "nothing_new" and len(sent) == 1
    import inspect
    assert "feature_usage_notice" in inspect.getsource(un.run_once)


def test_数据去向照实写() -> None:
    from poc_pharma.shared import argus_egress
    assert "各功能按档位的使用次数（只有功能名）" in argus_egress.PROTECTIONS["health_counts"]
