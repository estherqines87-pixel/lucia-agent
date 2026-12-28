# ruff: noqa: N802
"""来源可信度学习（shared/bizview_trust）；样本够了向老板提建议，老板点头才调 add_company_rule 成为公司规矩；AI 绝不自己
升级成规则；外来说法（客户聊天）永远不建议当权威来源。"""
from __future__ import annotations

import pathlib
import re
import time

import pytest

from poc_pharma.shared import biz_store
from poc_pharma.shared import bizview_actions as bva
from poc_pharma.shared import bizview_conflicts as bvc
from poc_pharma.shared import bizview_trust as bt
from poc_pharma.tests.unit._c2_fakes import FakeBizview, ts
from poc_pharma.tests.unit._c2_fakes import fake_bv as fake_bv  # noqa: PLC0414 - 夹具按名字注入

E = 7
BOSS = {"role": "boss", "user_id": 1, "enterprise_id": E, "name": "陈总"}
MGR = {"role": "manager", "user_id": 2, "enterprise_id": E, "name": "周经理"}
ROOT = pathlib.Path(__file__).resolve().parents[3]


@pytest.fixture
def env(fake_bv, monkeypatch):
    pushed: list = []
    boss_notes: list = []

    async def _push(eid, uid, text):
        pushed.append((uid, text))
        return True

    async def _active(eid, uids):
        return set(uids)

    async def _bosses(eid):
        return [1]

    async def _f(*a, **k):
        return False

    async def _t(*a, **k):
        return True

    async def _ns(text, from_agent="team", eid=None, **kw):
        boss_notes.append((text, kw))
        return True
    monkeypatch.setattr(bva, "_push", _push)
    monkeypatch.setattr(bva, "_active", _active)
    monkeypatch.setattr(bva, "_bosses", _bosses)
    monkeypatch.setattr(bva, "_locked", _f)
    monkeypatch.setattr(bva, "_quota_ok", _t)

    async def _gov_ok(eid, key):          # C6 动作风险登记表（接上）：本组测试默认放行，专测见 test_c2_gov_1117
        return True, ""

    async def _gov_log(*a, **k):
        return None
    monkeypatch.setattr(bva, "gov_begin", _gov_ok)
    monkeypatch.setattr(bva, "gov_log", _gov_log)
    monkeypatch.setattr("poc_pharma.shared.secretary_outbox.notify_secretary", _ns)
    monkeypatch.delenv(bt.FLAG, raising=False)
    fake_bv.auth["status"] = ["lucia", "erp", "doc"]
    return {"fb": fake_bv, "pushed": pushed, "boss": boss_notes}


async def _resolve_one(fb: FakeBizview, ent: int, *, pick: str = "doc", erp: str = "已验收", doc_v: str = "验收未通过",
                       chat: str | None = None, erp_day: int = 3) -> dict:
    fb.add(E, ent, "status", "erp:kingdee", erp, ts(erp_day))
    fb.add(E, ent, "status", "doc", doc_v, ts(5))
    if chat:
        fb.add(E, ent, "status", "chat:wecom", chat, ts(6))
    await bvc.scan_entity(E, ent)
    [d] = [r for r in await biz_store.store().list(bvc.KIND, E, limit=200) if r["data"]["entity_id"] == ent]
    v = await bva.propose(BOSS, d["id"], choice="source", source=pick)
    return await bva.confirm(BOSS, d["id"], v["card"]["id"])


# ── 记对错 ──────────────────────────────────────────────────────────────────────
async def test_拍板后记下哪个来源对哪个错(env):
    await _resolve_one(env["fb"], 1, chat="还没验收")
    [row] = await biz_store.store().list(bt.TRUST, E, limit=5)
    s = row["data"]["sources"]
    assert s["doc"]["right"] == 1 and s["erp:kingdee"]["wrong"] == 1 and s["chat:wecom"]["right"] == 1
    st = await bt.stats(E)
    erp = next(x for x in st if x["source"] == "erp:kingdee")
    assert erp["samples"] == 1 and erp["accuracy"] == 0.0 and erp["source_label"] == "进销存 / 财务（金蝶）"


async def test_说的不同步骤不冤枉人(env):
    fb = env["fb"]
    fb.add(E, 2, "status", "erp:kingdee", "已验收", ts(3))
    fb.add(E, 2, "status", "doc", "验收未通过", ts(5))
    fb.add(E, 2, "status", "lucia", "已交付", ts(4))                         # 只说交付了：跟哪边都不矛盾
    await bvc.scan_entity(E, 2)
    [d] = await biz_store.store().list(bvc.KIND, E, limit=5)
    v = await bva.propose(BOSS, d["id"], choice="value", value="验收未通过")
    await bva.confirm(BOSS, d["id"], v["card"]["id"])
    [row] = await biz_store.store().list(bt.TRUST, E, limit=5)
    assert "lucia" not in row["data"]["sources"] and row["data"]["sources"]["erp:kingdee"]["wrong"] == 1


# ── 建议 ──────────────────────────────────────────────────────────────────────
async def test_样本够了向老板提建议_只提一次(env, monkeypatch):
    monkeypatch.setenv("BIZVIEW_TRUST_MIN_SAMPLES", "4")
    for i in range(1, 4):
        await _resolve_one(env["fb"], i)
    assert await biz_store.store().list(bt.SUGGEST, E, limit=5) == []      # 3 次不够
    await _resolve_one(env["fb"], 4)
    [sug] = await biz_store.store().list(bt.SUGGEST, E, limit=5)
    assert sug["status"] == "open" and sug["data"]["prefer"] == "doc"
    assert "以后「状态」以单据为准？" in sug["data"]["text"] and "进销存 / 财务（金蝶）有 4 次不对" in sug["data"]["text"]
    [(text, kw)] = [n for n in env["boss"] if "我发现" in n[0]]
    assert kw.get("audience") == "boss" and "要不要以后按这个处理" in text
    assert env["fb"].rules == []                                             # 只提建议：没有自己定成规矩
    await _resolve_one(env["fb"], 5)
    assert len(await biz_store.store().list(bt.SUGGEST, E, limit=5)) == 1


async def test_客户聊天再准也不建议以它为准(env, monkeypatch):
    monkeypatch.setenv("BIZVIEW_TRUST_MIN_SAMPLES", "3")
    for i in range(1, 5):
        await _resolve_one(env["fb"], i, pick="chat:wecom", doc_v="已验收", chat="还没验收")
    sugs = await biz_store.store().list(bt.SUGGEST, E, limit=5)
    assert all(not bvc.is_external(s["data"]["prefer"]) for s in sugs)
    assert not any(s["data"]["prefer"] == "chat:wecom" for s in sugs)


async def test_开关关了不提_已是头号权威不提(env, monkeypatch):
    monkeypatch.setenv("BIZVIEW_TRUST_MIN_SAMPLES", "3")
    monkeypatch.setenv(bt.FLAG, "0")
    for i in range(1, 5):
        await _resolve_one(env["fb"], i)
    assert await biz_store.store().list(bt.SUGGEST, E, limit=5) == []
    monkeypatch.setenv(bt.FLAG, "1")
    env["fb"].auth["status"] = ["doc", "erp"]
    assert await bt.maybe_suggest(E, "status") is None


async def test_晚更新几天也记下来(env, monkeypatch):
    monkeypatch.setenv("BIZVIEW_TRUST_MIN_SAMPLES", "3")
    fb = env["fb"]
    for i in range(1, 4):
        await _resolve_one(fb, i, erp="未验收", doc_v="已验收", erp_day=8)   # 单据 说已验收，ERP 还说没验收
    for i in range(1, 4):
        fb.add(E, i, "status", "erp:kingdee", "已验收", time.time() + 60)   # ERP 后来跟上了
        await bvc.scan_entity(E, i)
    st = {x["source"]: x for x in await bt.stats(E)}
    assert st["erp:kingdee"]["lag_days"] is not None and st["erp:kingdee"]["lag_days"] >= 1
    docs = [r for r in await biz_store.store().list(bvc.KIND, E, limit=50) if r["status"] == "resolved"]
    assert all(not (r["data"].get("catchup") or {}) for r in docs)          # 跟上了就不再等


# ── 老板点头 / 先不用 ──────────────────────────────────────────────────────────
async def _sug(env, monkeypatch) -> int:
    monkeypatch.setenv("BIZVIEW_TRUST_MIN_SAMPLES", "3")
    for i in range(1, 4):
        await _resolve_one(env["fb"], i)
    [s] = await biz_store.store().list(bt.SUGGEST, E, limit=5)
    return int(s["id"])


async def test_老板点头才成公司规矩(env, monkeypatch):
    sid = await _sug(env, monkeypatch)
    with pytest.raises(bt.TrustError):
        await bt.accept(MGR, sid)
    assert env["fb"].rules == []
    out = await bt.accept(BOSS, sid)
    assert out["status"] == "accepted" and out["rule_id"] == 1
    [(eid, rule, by)] = env["fb"].rules
    assert eid == E and by == 1 and rule["type"] == "authority" and rule["field"] == "status"
    assert rule["prefer"] == ["doc"] and rule["origin"] == "trust_suggestion"
    with pytest.raises(bt.TrustError):
        await bt.accept(BOSS, sid)                                           # 只执行一次


async def test_定规矩失败不改状态(env, monkeypatch):
    sid = await _sug(env, monkeypatch)

    async def _boom(*a, **k):
        raise RuntimeError("x")
    env["fb"].add_company_rule = _boom
    with pytest.raises(bt.TrustError) as e:
        await bt.accept(BOSS, sid)
    assert e.value.code == "rule_failed"
    assert (await biz_store.store().get(bt.SUGGEST, E, sid))["status"] == "open"


async def test_先不用_90天内不再提_到期可再提(env, monkeypatch):
    sid = await _sug(env, monkeypatch)
    await bt.decline(BOSS, sid)
    assert await bt.maybe_suggest(E, "status") is None
    await biz_store.store().update(bt.SUGGEST, E, sid, {"due_at": bvc._now()})
    assert await bt.sweep() == 1
    again = await bt.maybe_suggest(E, "status")
    assert again is not None and again["prefer"] == "doc"


async def test_接口(env, monkeypatch):
    from poc_pharma import bizview_conflicts_api as api
    sid = await _sug(env, monkeypatch)
    got = await api.bv_trust(user=MGR)
    assert got["enabled"] is True and got["can_accept"] is False and got["suggestions"][0]["id"] == sid
    assert any(x["source"] == "doc" for x in got["stats"])
    r = await api.bv_trust_accept(sid, user=BOSS)
    assert r["suggestion"]["status"] == "accepted"


def test_只有老板点头那一处会定规矩():
    """AI 绝不自己升级成规则：C2 的模块里只有 bizview_trust.accept 调 add_company_rule。"""
    hits = []
    for f in ("bizview_conflicts.py", "bizview_actions.py", "bizview_flow.py", "bizview_compare.py", "bizview_trust.py"):
        src = (ROOT / "poc_pharma" / "shared" / f).read_text(encoding="utf-8")
        hits += [(f, m.start()) for m in re.finditer(r"\.add_company_rule\(", src)]
    assert [h[0] for h in hits] == ["bizview_trust.py"]
    src = (ROOT / "poc_pharma" / "shared" / "bizview_trust.py").read_text(encoding="utf-8")
    acc = src[src.index("async def accept("):src.index("async def decline(")]
    assert ".add_company_rule(" in acc and 'user.get("role") != "boss"' in acc
