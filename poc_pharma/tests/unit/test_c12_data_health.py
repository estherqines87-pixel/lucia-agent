# ruff: noqa: N802
"""C12-4 数据质量体检：重复客户 / 关键字段缺失 / 过期来源 / 来源之间长期对不上 → 体检报告（页面一栏 + 通知中心周报），
每条一键处理（确认合并 / 拆开 / 去补 / 忽略 / 以某来源为准）。**只读检查，不自动删改任何数据**。业务视图一律替身。"""
from __future__ import annotations

import inspect
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import biz_store, bizscan
from poc_pharma.shared import compute_guard as g
from poc_pharma.shared import data_health as dh
from poc_pharma.tests.unit._stable import stable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from c12_fakes import FakeBizview, install  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
EID = 7
BOSS = {"user_id": 1, "enterprise_id": EID, "role": "boss"}
MGR = {"user_id": 2, "enterprise_id": EID, "role": "manager"}
DAY = 86400.0


@pytest.fixture
def bv(monkeypatch: pytest.MonkeyPatch) -> Any:
    biz_store.use_memory()
    bizscan._RUNNING.clear()
    fake = install(monkeypatch, FakeBizview())

    async def _names() -> set[str]:
        return {"管制品A", "受管制品类"}
    monkeypatch.setattr(g, "restricted_names", _names)
    monkeypatch.delenv("FF_DATA_HEALTH", raising=False)
    yield fake
    biz_store.use_postgres()


def _seed(fake: FakeBizview) -> None:
    now = time.time()
    fake.add("customer", 1, "华康医药", {"name": "华康医药", "phone_fp": "ab"}, updated_at=now)
    fake.add("customer", 2, "华康医药有限公司", {"name": "华康医药有限公司"}, updated_at=now)
    fake.add("customer", 3, "康华贸易", {"name": "康华贸易", "email": "x@y.com"}, updated_at=now)
    fake.add("order", 10, "SO-10", {"order_no": "SO-10", "order_date": "2026-10-01"}, updated_at=now)
    fake.add("order", 11, "SO-11", {"order_no": "SO-11", "amount": 50, "order_date": "2026-10-02"}, updated_at=now)
    fake.add("project", 20, "华康二期", {"status": "已完成"}, updated_at=now - 40 * DAY)
    fake.fact(20, "status", "已完成", "erp:kingdee", now - 30 * DAY)
    fake.fact(20, "status", "进行中", "crm:hubspot", now - 20 * DAY)
    fake.fact(20, "status", "还没验收", "chat:whatsapp", now - 1 * DAY, tainted=True)
    fake.fact(20, "amount", 1000, "erp:kingdee", now - 30 * DAY)
    fake.fact(20, "amount", 1200, "crm:hubspot", now - 25 * DAY)
    fake.fact(11, "amount", 50, "lucia", now - 1 * DAY)
    fake.fact(10, "order_no", "SO-10", "ecom:shopee", now - 2 * DAY)


async def test_体检_四类都查出来_只读不改任何数据(bv: FakeBizview) -> None:
    _seed(bv)
    rep = await dh.run_one(EID)
    assert rep is not None
    by = {}
    for f in rep["findings"]:
        by.setdefault(f["type"], []).append(f)
    dup = by["duplicate"]
    assert len(dup) == 1 and set(dup[0]["pair"]) == {1, 2} and dup[0]["via"] == "names"
    miss = {f["title"]: f for f in by["missing"]}
    assert "1 个客户没有联系方式" in miss and miss["1 个客户没有联系方式"]["examples"][0]["entity_id"] == 2
    assert "1 个订单没有金额" in miss
    dis = {f["field"]: f for f in by["disagree"]}
    assert set(dis) == {"status", "amount"}
    assert dis["status"]["examples"][0]["values"] == {"CRM（HubSpot）": "进行中", "进销存 / 财务（金蝶）": "已完成"}
    assert "values" not in dis["amount"]["examples"][0], "金额不出现在体检结果里"
    assert "chat:whatsapp" not in dis["status"]["sources"], "聊天这类未核实来源不参与「对不上」"
    stale = {f["source"] for f in by["stale"]}
    assert stale == {"erp:kingdee", "crm:hubspot"} and "lucia" not in stale and "ecom:shopee" not in stale
    assert bv.rules == [], "体检绝不自己写企业规矩"
    assert all(c[0] in ("entities", "facts") for c in bv.calls), "只调读接口"
    kinds = {r["kind"] for r in biz_store.store().rows.values()}
    assert kinds <= {"datahub_scan", "data_health"}


async def test_最近才对不上的不算长期_受管制名同现的值抹数字(bv: FakeBizview) -> None:
    now = time.time()
    bv.add("project", 30, "P30", {"status": "x"}, updated_at=now)
    bv.fact(30, "status", "A", "erp:kingdee", now - 2 * DAY)
    bv.fact(30, "status", "B", "crm:hubspot", now - 1 * DAY)
    bv.add("product", 40, "管制品A", {"category": "受管制品类"}, updated_at=now)
    bv.fact(40, "note", "单价 128", "erp:kingdee", now - 40 * DAY)
    bv.fact(40, "note", "单价 99", "crm:hubspot", now - 30 * DAY)
    rep = await dh.run_one(EID)
    dis = [f for f in rep["findings"] if f["type"] == "disagree"]
    assert [f["kind"] for f in dis] == ["product"]
    vals = dis[0]["examples"][0]["values"]
    assert "128" not in stable(vals) and "99" not in stable(vals)


async def test_业务视图给了中把握候选就用它_不自己猜(bv: FakeBizview) -> None:
    _seed(bv)

    async def _pend(eid: int, kind: str = "customer", limit: int = 60) -> list[dict[str, Any]]:
        return [{"a": 1, "b": 3, "confidence": 0.7}]
    bv.pending_candidates = _pend
    rep = await dh.run_one(EID)
    dup = [f for f in rep["findings"] if f["type"] == "duplicate"]
    assert [tuple(f["pair"]) for f in dup] == [(1, 3)] and dup[0]["via"] == "bizview"


def test_自己查重_后缀全半角大小写_不把名字不一样的连起来() -> None:
    pairs = dh.own_duplicates([(1, "ABC Trading Sdn Bhd"), (2, "abc trading"), (3, "ＡＢＣ　Trading"), (4, "XYZ Corp"),
                               (5, "康华"), (6, "华康")])
    got = {tuple(sorted((p["a"], p["b"]))) for p in pairs}
    assert {(1, 2), (1, 3), (2, 3)} <= got and (5, 6) not in got and not any(4 in p for p in got)


# ═══════════════ 页面 / 一键处理 ═══════════════
async def test_忽略_同样内容不再显示_内容变了再出现并标出(bv: FakeBizview) -> None:
    _seed(bv)
    await dh.run_one(EID)
    v = await dh.view(EID)
    f = next(x for x in v["findings"] if x["type"] == "missing" and "联系方式" in x["title"])
    assert (await dh.act(EID, f["id"], "ignore", user=MGR))["ok"]
    v2 = await dh.view(EID)
    assert all(x["id"] != f["id"] for x in v2["findings"]) and v2["ignored"] == 1
    bv.add("customer", 4, "新客户", {"name": "新客户"}, updated_at=time.time())
    await dh.run_one(EID)
    v3 = await dh.view(EID)
    again = next(x for x in v3["findings"] if x["id"] == f["id"])
    assert again["changed_since_ignore"] is True and again["count"] == 2


async def test_合并拆开_业务视图没这项能力就指路_有就交给它(bv: FakeBizview) -> None:
    _seed(bv)
    await dh.run_one(EID)
    fid = next(x["id"] for x in (await dh.view(EID))["findings"] if x["type"] == "duplicate")
    r = await dh.act(EID, fid, "merge", user=MGR)
    assert r["ok"] is False and "待确认" in r["message"]
    got: list[tuple] = []

    async def _decide(eid: int, a: Any, b: Any, decision: str, *, by_uid: Any) -> bool:
        got.append((eid, a, b, decision, by_uid))
        return True
    bv.decide_pair = _decide        # 补的按两边编号处理的口子（decide_pending 是按待确认记录编号·签名不同）
    r2 = await dh.act(EID, fid, "split", user=MGR)
    assert r2["ok"] and got == [(EID, 1, 2, "split", 2)]
    with pytest.raises(dh.HealthError):
        await dh.act(EID, fid, "rule", user=BOSS, source="erp:kingdee")      # 重复客户那条没有「以某来源为准」
    with pytest.raises(dh.HealthError) as ei:
        await dh.act(EID, "nope", "ignore", user=MGR)
    assert ei.value.status == 404


async def test_以某来源为准_写企业规矩_只能选这条里的来源_聊天不能当权威(bv: FakeBizview) -> None:
    _seed(bv)
    await dh.run_one(EID)
    f = next(x for x in (await dh.view(EID))["findings"] if x["type"] == "disagree" and x["field"] == "status")
    with pytest.raises(dh.HealthError):
        await dh.act(EID, f["id"], "rule", user=BOSS, source="chat:whatsapp")
    r = await dh.act(EID, f["id"], "rule", user=BOSS, source="erp:kingdee")
    assert r["ok"] and bv.rules[0][1] == {"type": "authority", "entity_kind": "project", "field": "status",
                                          "prefer": "erp:kingdee", "origin": "data_health",
                                          "note": "数据体检：进销存 / 财务（金蝶） 为准"} and bv.rules[0][2] == 1
    from poc_pharma import datahub_api as api
    assert "Depends(_boss_only_stepup)" in inspect.getsource(api.datahub_health_rule)
    assert "Depends(_biz_viewer_stepup)" in inspect.getsource(api.datahub_health_pair)
    assert "Depends(_biz_viewer)" in inspect.getsource(api.datahub_health)


# ═══════════════ 周报 / 每天一次 ═══════════════
async def test_周报_只写条数不写客户名_每周一次(bv: FakeBizview, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(bv)
    sent: list[tuple] = []

    async def _notify(text: str, from_agent: str = "team", eid: Any = None, **kw: Any) -> bool:
        sent.append((text, eid, kw))
        return True
    import poc_pharma.shared.secretary_outbox as so
    monkeypatch.setattr(so, "notify_secretary", _notify)
    rep = await dh.run_one(EID)
    assert await dh.maybe_weekly(EID, rep) is True
    text, eid, kw = sent[0]
    assert eid == EID and kw.get("audience") == "all" and "数据体检周报" in text
    assert "华康" not in text and "1000" not in text
    rep2 = await dh.run_one(EID)
    assert await dh.maybe_weekly(EID, rep2) is False and len(sent) == 1


async def test_每天一次_开关关或业务视图关不体检(bv: FakeBizview, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(bv)
    from poc_pharma.shared import clock, field_mapping

    async def _eids() -> list[int]:
        return [EID]
    monkeypatch.setattr(field_mapping, "_eids", _eids)
    monkeypatch.setattr(clock, "now_local", lambda: datetime(2026, 11, 16, 9, 0, tzinfo=clock.tz()))

    async def _quiet(eid: int, report: dict[str, Any]) -> bool:
        return False
    monkeypatch.setattr(dh, "maybe_weekly", _quiet)
    monkeypatch.setenv("FF_DATA_HEALTH", "0")
    assert await dh.tick() == 0
    monkeypatch.delenv("FF_DATA_HEALTH")
    bv.on = False
    assert await dh.tick() == 0
    bv.on = True
    monkeypatch.setattr(dh, "_int_env", lambda n, d, lo, hi: 23 if n == "DATA_HEALTH_HOUR" else d)
    assert await dh.tick() == 0, "还没到点"
    monkeypatch.undo()
    install(monkeypatch, bv)
    monkeypatch.setattr(field_mapping, "_eids", _eids)
    monkeypatch.setattr(dh, "maybe_weekly", _quiet)
    # undo 之后时钟回到真时间——凌晨跑（没到默认体检钟点）就会误红（CI 00:03）→ 钉成「今天 9 点」（ran_at 用真时间写，日期必
    # 须是今天才对得上「同一天只体检一次」）
    _today9 = datetime.now(clock.tz()).replace(hour=9, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(clock, "now_local", lambda: _today9)

    async def _names() -> set[str]:
        return {"管制品A"}
    monkeypatch.setattr(g, "restricted_names", _names)
    monkeypatch.delenv("FF_DATA_HEALTH", raising=False)
    ran = (await dh.latest(EID) or {}).get("ran_at")
    assert ran is None
    n1 = await dh.tick()
    n2 = await dh.tick()
    assert n1 == 1 and n2 == 0, "同一天只体检一次"


def test_开关三处_出厂开_不花积分() -> None:
    from poc_pharma import sys_actions_api as sa
    from poc_pharma.shared import runtime_flags
    assert dh.FLAG in runtime_flags.TOGGLEABLE and dh.FLAG in runtime_flags._DEFAULT_ON
    assert sa.FLAG_NAMES["数据质量体检"] == dh.FLAG
    assert '["FF_DATA_HEALTH", "数据质量体检",' in (ROOT / "frontend/src/LiquidApp.tsx").read_text(encoding="utf-8")
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        assert 'toggleFlag("FF_DATA_HEALTH")' in (ROOT / "frontend/src" / f).read_text(encoding="utf-8")
    src = Path(dh.__file__).read_text(encoding="utf-8") + Path(bizscan.__file__).read_text(encoding="utf-8")
    assert "messages.create" not in src and "log_cache_usage" not in src, "体检不调模型、不花积分"
    for bad in ("DELETE", "record_assertion", "forget("):
        assert bad not in src
