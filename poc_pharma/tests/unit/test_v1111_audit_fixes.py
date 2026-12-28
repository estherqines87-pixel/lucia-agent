"""深夜三路审查对今晚新功能的修复锁：改角色不复活已注销账号 + 改角色接口边界 / 中央本地也按次扣联网搜索 /测试单不催办 /
地区误判 / 深研按企业地区 / 通知过滤后补足条数。"""
from __future__ import annotations

import pathlib
from types import SimpleNamespace

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]


def test_改角色只激活待审批的_已注销的不动():
    s = (ROOT / "poc_pharma" / "shared" / "webauth.py").read_text(encoding="utf-8")
    i = s.index("async def approve_member")
    body = s[i:s.index("async def admin_reset_password", i)]
    assert "CASE WHEN status='pending' THEN 'active' ELSE status END" in body
    assert "<> 'disabled'" in body and "SET role=$1, status='active'" not in body


def test_改角色接口边界_不能设老板_不能改自己_不能改老板():
    s = (ROOT / "poc_pharma" / "dashboard_api.py").read_text(encoding="utf-8")
    for msg in ("不能把员工设成老板", "不能改自己的角色", "不能改老板的角色"):
        assert msg in s
    app = (ROOT / "frontend" / "src" / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert 'm.role !== "boss" && m.status === "active" && <QsBtn sm' in app


async def test_中央本地也按次扣联网搜索(monkeypatch):
    from poc_pharma.shared import points, usage_tracker
    got = {}

    async def _persist(op, agent, in_t, out_t, cache_r, pts, cost_micro, fam, **kw):
        got["pts"], got["cost"] = pts, cost_micro

    monkeypatch.setattr(usage_tracker, "_persist", _persist)
    monkeypatch.setattr(points, "points_for_usage", lambda *a, **k: 5)
    monkeypatch.setattr(points, "cost_usd_for_usage", lambda *a, **k: 0.0)
    monkeypatch.setattr(points, "is_projection_client", lambda: True)   # 不碰中央余额水位
    resp = SimpleNamespace(model="m", usage=SimpleNamespace(
        input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0,
        server_tool_use=SimpleNamespace(web_search_requests=3)))
    usage_tracker.record(resp, "cockpit")
    import asyncio
    await asyncio.sleep(0)
    assert got["pts"] == 5 + points.points_for_web_searches(3)
    assert got["cost"] == int(round(points.web_search_cost_usd(3) * 1_000_000))


def test_测试单不催办():
    s = (ROOT / "poc_pharma" / "shared" / "stall_watch.py").read_text(encoding="utf-8")
    assert "status='PENDING' AND NOT COALESCE(is_test, FALSE)" in s


@pytest.mark.parametrize("text,exp,lang", [
    ("5 thousand USD", None, "GLOBAL"), ("Busan weather", None, "GLOBAL"), ("API usage", None, "GLOBAL"),
    ("大马士革", None, "CN"), ("欧洲大陆市场", "GLOBAL", "CN"), ("東京の天気", None, "JP"),
    ("Dan Brown novel", None, "GLOBAL"), ("香港天气", "GLOBAL", "CN"), ("united states retail", "US", "GLOBAL"),
    ("cuaca hari ini", None, "MY"),
])
def test_地区误判修正(text, exp, lang):
    from poc_pharma.shared import market_region as m
    assert m.detect_explicit(text) == exp and m.from_language(text) == lang


def test_深研按企业地区():
    d = (ROOT / "poc_pharma" / "dashboard_api.py").read_text(encoding="utf-8")
    assert d.count('eid=user.get("enterprise_id"))') >= 2
    r = (ROOT / "poc_pharma" / "shared" / "deep_research.py").read_text(encoding="utf-8")
    assert "await market_region.resolve(q, eid)" in r


@pytest.mark.parametrize("t,ok", [("便宜一点给他特批", False), ("给他一个特殊价格", False), ("打八折", True),
                                  ("这单特批，三成定金", True)])
def test_说不清判定不误放(t, ok):
    from poc_pharma.shared import approval_gate
    assert approval_gate.is_concrete(t) is ok


async def test_通知过滤测试项后补足条数(monkeypatch):
    import json

    from poc_pharma.shared import secretary_outbox as so
    items = [json.dumps({"id": i, "text": f"n{i}", "ts": 9e9, **({"test": True} if i % 2 else {})}) for i in range(10, 0, -1)]

    class _R:
        async def lrange(self, k, a, b):
            return items

        async def ltrim(self, *a):
            return True

    async def _r():
        return _R()

    async def _sfx(eid):
        return ""
    monkeypatch.setattr(so, "_get_redis", _r)
    monkeypatch.setattr(so, "_eid_sfx", _sfx)
    out = await so.center_history(limit=3)
    assert [d["id"] for d in out] == [10, 8, 6]
