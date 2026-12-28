# ruff: noqa: N802
"""自动催收的保险（审计 reliability R-1 / Y-7、ai 第 7 / 8 条、D3 交接待定「人工发送同口径审批」）。

自动催收「出厂开」是 选择，这里锁的是保险：
- ai-7：没有到期日的应收，三语模板不说「逾期」，只说「开单已 N 天」；有到期日才说逾期；
- ai-8：自动轮固定用模板（一次模型都不调）；人工起草仍可用 AI；
- R-1：应收数据超过 N 天没更新 / 判断不了新旧 → 整轮不发并告诉老板；同一位客户自动催最多 2 次，之后只提醒老板人工跟进；
        每轮发完的通知写明发给了谁；回款 / 人接手 / 换了一批单据 → 计数重来；
- 人工发送同口径：人点发送的催收邮件，所催金额达到大额审批线同样先审批（`risk_check` 一字不改）；
- Y-7：发信一时失败 → 下一轮重试（有限次）；最终失败通知老板；老板批过的那一封不白批。
"""
from __future__ import annotations

import inspect
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from poc_pharma.shared import insights_core as core
from poc_pharma.shared import insights_dunning as dn
from poc_pharma.tests.unit.test_d3_dunning_auto import env as env  # noqa: F401, PLC0414

TODAY = date(2026, 11, 20)


def _aging_row(days: int, *, due: date | None = None, issued_days: int | None = None) -> dict[str, Any]:
    issued = TODAY - timedelta(days=issued_days if issued_days is not None else days)
    return core.aging([{"customer": "Acme Trading", "amount": "18000", "issued": issued, "due": due, "ref": "INV-1"}],
                      TODAY)["customers"][0]


# ═══════════════ ai-7 没有到期日不说「逾期」 ═══════════════
def test_ai7_没有到期日_三语模板只说开单天数_不说逾期() -> None:
    row = _aging_row(75)
    assert row["max_days"] == 75 and row["bucket"] == "61-90"          # 75 = 开单到今天（没有到期日）
    facts = dn.facts_of(row, "示例公司")
    assert facts["days_basis"] == "issued"
    zh, en, ms = (dn.template_text(lg, facts)[1] for lg in ("zh", "en", "ms"))
    assert "逾期" not in zh and "开单已 75 天" in zh
    assert "overdue" not in en.lower() and "issued 75 days ago" in en
    assert "tertunggak" not in ms.lower() and "dikeluarkan 75 hari lalu" in ms


def test_ai7_有到期日_才说逾期() -> None:
    row = _aging_row(75, due=TODAY - timedelta(days=75), issued_days=105)
    facts = dn.facts_of(row, "示例公司")
    assert facts["days_basis"] == "due"
    assert "已逾期 75 天" in dn.template_text("zh", facts)[1]
    assert "75 days overdue" in dn.template_text("en", facts)[1]
    assert "tertunggak 75 hari" in dn.template_text("ms", facts)[1]


@pytest.mark.parametrize("days", [10, 45, 75, 130])
def test_ai7_没有到期日_哪一档语气都不出现逾期字样(days: int) -> None:
    facts = dn.facts_of(_aging_row(days), "示例公司")
    for lg in ("zh", "en", "ms"):
        subj, body = dn.template_text(lg, facts)
        low = f"{subj}\n{body}".lower()
        assert "逾期" not in low and "overdue" not in low and "tertunggak" not in low, (lg, days)


async def test_ai7_人工起草的AI稿_没有到期日却写逾期_不用_换模板(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import biz_llm, compute_guard
    facts = dn.facts_of(_aging_row(75), "示例公司")

    async def _structure(eid: Any, system: str, material: str, **kw: Any) -> dict[str, Any]:
        assert "days_basis" in system                                  # 提示词里讲清楚了天数是哪一种
        return {"subject": "关于未结款项的提醒", "body": "Acme Trading 您好：贵司有 1 笔款项已逾期 75 天，请尽快安排。\n示例公司"}

    async def _ok(body: str, context: Any = None) -> bool:
        return True
    monkeypatch.setattr(biz_llm, "structure", _structure)
    monkeypatch.setattr(compute_guard, "outbound_ok", _ok)
    assert await dn._ai_text(1, "zh", facts) is None                   # 开单天数被写成逾期 → 不用这份稿
    due_facts = dn.facts_of(_aging_row(75, due=TODAY - timedelta(days=75), issued_days=105), "示例公司")
    assert await dn._ai_text(1, "zh", due_facts) is not None           # 真有到期日：可以说逾期


# ═══════════════ ai-8 自动轮固定用模板 ═══════════════
def test_ai8_自动轮起草固定不用AI_源码里写死() -> None:
    src = inspect.getsource(dn.auto_round)
    assert "use_ai=False" in src and "_points_ok" not in src


async def test_ai8_自动轮一次模型都不调_发出去的是固定模板(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import biz_llm, insights
    from poc_pharma.tests.unit.test_d3_dunning_auto import _contacts, _open_window, _round
    calls = {"n": 0}

    async def _structure(*a: Any, **k: Any) -> dict[str, Any]:
        calls["n"] += 1
        return {"subject": "关于未结款项的提醒",
                "body": "甲贸易您好：若 7 日内仍未付款，我们将立即停止供货并采取法律行动，一切后果由贵司承担。\n某某公司"}

    async def _pts(eid: Any) -> bool:
        return True                                                    # 积分够：原来这时候自动轮会请 AI 起草
    monkeypatch.setattr(biz_llm, "structure", _structure)
    monkeypatch.setattr(insights, "_points_ok", _pts)
    await _contacts("甲")
    assert (await _round(env))["skipped"] == "first_notice"
    await _open_window()
    r = await _round(env)
    assert r["sent"] == 1 and calls["n"] == 0
    body = env["sent"][-1].get_content()
    assert "法律行动" not in body and "停止供货" not in body
    from poc_pharma.shared import biz_store
    doc = (await biz_store.store().list(dn.KIND, 7, limit=1))[0]
    assert doc["data"]["written_by"] == "template" and doc["data"]["auto_draft"] is True


async def test_ai8_人工起草仍可用AI(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import biz_llm
    from poc_pharma.tests.unit.test_d3_dunning_auto import BOSS

    async def _structure(*a: Any, **k: Any) -> dict[str, Any]:
        return {"subject": "关于未结款项的提醒", "body": "甲贸易您好：贵司还有 2 笔款项尚未结清，请核对。\n某某公司"}
    monkeypatch.setattr(biz_llm, "structure", _structure)
    d = await dn.draft(7, BOSS, "甲", use_ai=True)
    assert d["written_by"] == "ai" and not d.get("auto_draft")         # 人起的稿要人在确认卡里看过才发（send 认确认令牌）
    src = inspect.getsource(dn.send)
    assert "if not auto and not check_token(" in src


# ═══════════════ R-1 应收数据新旧 ═══════════════
from poc_pharma.shared import biz_store, insights  # noqa: E402
from poc_pharma.tests.unit.test_d3_dunning_auto import (  # noqa: E402
    BIG,
    BOSS,
    HIDDEN,
    SMALL,
    _contacts,
    _open_window,
    _round,
    _row,
)


def _ar(days_old: int, source: str = "imported") -> dict[str, str]:
    return {"source": source, "as_of": (dn._now() - timedelta(days=days_old)).isoformat()}


async def _ready(env: Any, *keys: str) -> None:
    await _contacts(*keys)
    assert (await _round(env))["skipped"] == "first_notice"
    await _open_window()


async def test_R1_应收数据太旧_整轮一封不发_只告诉老板一次_更新后自动继续(env: Any) -> None:
    await _ready(env, "甲")
    told = len(env["boss_notes"])
    env["ar"] = _ar(20)                                                # 应收余额表是 20 天前导入的
    r = await _round(env)
    assert r["skipped"] == "stale_data" and r["age_days"] == 20 and env["sent"] == []
    note = env["boss_notes"][-1]
    assert len(env["boss_notes"]) == told + 1
    for must in ("一封都没有发", "20 天前导入", "超过 14 天没更新", "已经付了款", "重新导入"):
        assert must in note, must
    for _ in range(3):                                                 # 之后每一轮照样不发，但不重复打扰老板
        assert (await _round(env))["skipped"] == "stale_data"
    assert env["sent"] == [] and len(env["boss_notes"]) == told + 1
    assert await biz_store.store().list(dn.KIND, 7) == []              # 连稿都不起
    env["ar"] = _ar(1)                                                 # 老板重新导入了
    assert await _round(env) == {"sent": 1, "held": 0}
    assert "stale_told_at" not in (await dn._auto_doc(7))["data"]      # 记号清掉：以后再旧会重新告诉


@pytest.mark.parametrize("ar", [None, {}, {"source": "imported", "as_of": ""}, {"source": "lucia", "as_of": "不是时间"}])
async def test_R1_判断不了数据新旧_当作太旧_不发(env: Any, ar: Any) -> None:
    await _ready(env, "甲")
    r = await dn.auto_round(7, {"aging": {"customers": list(env["rows"])}, **({"ar": ar} if ar is not None else {})})
    assert r["skipped"] == "stale_data" and r["age_days"] is None and env["sent"] == []


async def test_R1_老板批过的大额那一封_数据旧了也不发_审批单不动(env: Any) -> None:
    env["rows"] = [BIG]
    await _ready(env, "乙")
    assert await _round(env) == {"sent": 0, "held": 1}
    (tid,) = env["tickets"]
    env["tickets"][tid]["status"] = "APPROVED"
    env["ar"] = _ar(30)
    assert (await _round(env))["skipped"] == "stale_data"
    assert env["sent"] == [] and env["tickets"][tid]["status"] == "APPROVED"     # 没发、也没把批准用掉
    env["ar"] = _ar(0)
    assert await _round(env) == {"sent": 1, "held": 0} and env["tickets"][tid]["status"] == "CONSUMED"


def test_R1_数据新旧的判定_默认14天_可配_三种来源的说法(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DUNNING_AUTO_DATA_MAX_AGE_DAYS", raising=False)
    assert dn.data_max_age_days() == 14
    assert dn.data_age(_ar(14))["stale"] is False and dn.data_age(_ar(15))["stale"] is True
    for raw, want in (("7", 7), ("0", 1), ("999", 60), ("x", 14)):
        monkeypatch.setenv("DUNNING_AUTO_DATA_MAX_AGE_DAYS", raw)
        assert dn.data_max_age_days() == want
    monkeypatch.delenv("DUNNING_AUTO_DATA_MAX_AGE_DAYS")
    assert "同步" in dn.stale_text(dn.data_age(_ar(40, "bizview")))
    lucia = dn.stale_text(dn.data_age(_ar(40, "lucia")))
    assert "没标回款的订单" in lucia and "标成已付" in lucia and "收款流水" in lucia
    assert "读不到" in dn.stale_text(dn.data_age({"source": "imported", "as_of": ""}))


async def test_R1_应收来源与更新时间_导入表看导入时间_本机订单看有没有人在记回款(env: Any) -> None:
    from poc_pharma.shared import insights_data as idata
    assert await idata.ar_meta(7, {"sources": {}, "ars": []}) == {"source": "none", "as_of": ""}
    # 导入的应收余额表：现在生效的那一批的导入时间
    await biz_store.store().insert(idata.BATCH_KIND, 7, {"dataset": "receivables", "at": "2026-10-25T03:00:00+00:00"},
                                   status="replaced", ref="receivables")
    await biz_store.store().insert(idata.BATCH_KIND, 7, {"dataset": "receivables", "at": "2026-11-18T03:00:00+00:00"},
                                   status="active", ref="receivables")
    got = await idata.ar_meta(7, {"sources": {"imported_receivables": 3}, "ars": [{}]})
    assert got == {"source": "imported", "as_of": "2026-11-18T03:00:00+00:00"}
    # 业务全景：发票对象最近一次更新
    got = await idata.ar_meta(7, {"sources": {"bizview_receivables": 2}, "ars": [{}], "bizview_as_of": 1795000000.0})
    assert got["source"] == "bizview" and got["as_of"].startswith("2026-11-1")
    assert (await idata.ar_meta(7, {"sources": {"bizview_receivables": 2}, "ars": [{}]}))["as_of"] == ""

    async def _synced(eid: Any) -> float:                              # 官方接口同步在跑、只是发票这段时间没变化：也算新
        return 1795600000.0
    orig = idata._erp_synced_at
    idata._erp_synced_at = _synced
    try:
        got = await idata.ar_meta(7, {"sources": {"bizview_receivables": 2}, "ars": [{}], "bizview_as_of": 1795000000.0})
        assert got["as_of"] == datetime.fromtimestamp(1795600000.0, UTC).isoformat()
    finally:
        idata._erp_synced_at = orig
    # 本机订单：没人标过回款、也没导入过收款流水 → 读不出（= 判断不了 = 不自动催）
    orders = [{"source": "lucia", "status": "pending", "date": date(2026, 11, 19)},
              {"source": "erp", "status": "paid", "date": date(2026, 11, 19)}]
    assert await idata.ar_meta(7, {"sources": {}, "ars": [{}], "orders": orders}) == {"source": "lucia", "as_of": ""}
    orders.append({"source": "lucia", "status": "paid", "date": date(2026, 11, 10)})
    assert (await idata.ar_meta(7, {"sources": {}, "ars": [{}], "orders": orders}))["as_of"] == "2026-11-10"
    got = await idata.ar_meta(7, {"sources": {}, "ars": [{}], "orders": orders,
                                  "recon_latest": datetime(2026, 11, 15, 8, tzinfo=UTC)})
    assert got["as_of"] == "2026-11-15"


def test_R1_经营检查的总览带着应收来源与更新时间() -> None:
    src = inspect.getsource(insights.snapshot)                         # 总览带着它，auto_round 才看得到
    assert '"ar": await data_mod.ar_meta(eid, data)' in src
    assert 'age = data_age(snap.get("ar"))' in inspect.getsource(dn.auto_round)


async def test_R1_审计复现_同一份旧应收表两个月不更新_不再每14天自动催(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """reliability R-1 的复现改写：10 月导入的应收表之后没人更新——原来第 0 / 15 / 30 / 45 / 60 天各发一封、语气升到「超过 90 天」。"""
    real_now = dn._now
    shift = {"d": 0}
    monkeypatch.setattr(dn, "_now", lambda: real_now() + timedelta(days=shift["d"]))
    imported_at = real_now().isoformat()                               # 导入那天有人亲手催过一次（记下了邮箱）
    env["ar"] = {"source": "imported", "as_of": imported_at}
    await _ready(env, "甲")
    for step in (0, 15, 30, 45, 60):
        shift["d"] = step
        env["rows"] = [_row("甲", "甲贸易", "1200.00", days=61 + step)]
        insights._LOCAL.clear()
        await _round(env)
    assert len(env["sent"]) == 1                                       # 只有导入当天数据还新鲜的那一封
    assert "超过 90 天" not in env["sent"][0].get_content()


# ═══════════════ R-1 同一位客户最多自动催 2 次 ═══════════════
async def _auto_n(key: str) -> int:
    doc = await dn._contact_doc(7, key)
    return int(((doc or {}).get("data") or {}).get("auto_n") or 0)


async def _age_drafts(days: int = 20) -> None:
    """把已有的催收稿拨到 days 天前（模拟过了 14 天）。"""
    old = (dn._now() - timedelta(days=days)).isoformat()
    for doc in await biz_store.store().list(dn.KIND, 7, limit=50):
        d = {**doc["data"], "at": old}
        if d.get("sent_at"):
            d["sent_at"] = old
        await biz_store.store().update(dn.KIND, 7, doc["id"], {"data": d})
    insights._LOCAL.clear()


async def test_R1_同一位客户最多自动催2次_之后只提醒人跟进一次(env: Any) -> None:
    await _ready(env, "甲")
    assert await _round(env) == {"sent": 1, "held": 0} and await _auto_n("甲") == 1
    await _age_drafts()
    assert await _round(env) == {"sent": 1, "held": 0} and await _auto_n("甲") == 2
    notes = len(env["notes"])
    for _ in range(3):                                                 # 数据一直是新鲜的、每次都过了 14 天——也不再发第三封
        await _age_drafts()
        assert await _round(env) == {"sent": 0, "held": 0}
    assert len(env["sent"]) == 2 and len(env["notes"]) == notes + 1    # 只提醒一次
    tip = env["notes"][-1]
    for must in ("需要人工跟进", "甲贸易（pa•••@", "已经自动催过 2 次", "不会再自动", "亲手发一封"):
        assert must in tip, must
    assert "pay@" not in tip


async def test_R1_计数重来_人亲手发了一封(env: Any) -> None:
    await _ready(env, "甲")
    for _ in range(2):
        assert (await _round(env))["sent"] == 1
        await _age_drafts()
    assert (await _round(env))["sent"] == 0 and await _auto_n("甲") == 2
    d = await dn.draft(7, BOSS, "甲", use_ai=False)                     # 人接手：亲手发一封
    p = await dn.preview(7, BOSS, d["id"], "pay@human.com")
    assert (await dn.send(7, BOSS, d["id"], "pay@human.com", p["token"]))["status"] == "sent"
    assert await _auto_n("甲") == 0
    await _age_drafts()
    assert (await _round(env))["sent"] == 1 and await _auto_n("甲") == 1   # 14 天后还欠着：重新从第 1 次算


async def test_R1_计数重来_人点了我已发出(env: Any) -> None:
    await _ready(env, "甲")
    assert (await _round(env))["sent"] == 1 and await _auto_n("甲") == 1
    await _age_drafts()
    d = await dn.draft(7, BOSS, "甲", use_ai=False)
    await dn.mark_sent(7, BOSS, d["id"])
    assert await _auto_n("甲") == 0


async def test_R1_计数重来_客户从应收里消失过_但读取出错或名单被截断时不动(env: Any) -> None:
    await _ready(env, "甲")
    assert (await _round(env))["sent"] == 1 and await _auto_n("甲") == 1
    snap = {"aging": {"customers": []}, "ar": _ar(0)}
    await dn.auto_round(7, {**snap, "errors": ["db:TimeoutError"]})     # 这一轮没读全：不能当成「付清了」
    assert await _auto_n("甲") == 1
    await dn.auto_round(7, {"aging": {"customers": [_row(f"x{i}", f"别家{i}", "1.00", priority="low") for i in range(200)]},
                            "ar": _ar(0)})                              # 名单到 200 位上限（可能被截断）：不动
    assert await _auto_n("甲") == 1
    await dn.auto_round(7, {**snap, "ar": _ar(30)})                     # 数据太旧：也不动
    assert await _auto_n("甲") == 1
    await dn.auto_round(7, snap)                                        # 新鲜、读全了、他不在应收里了 = 付清了
    assert await _auto_n("甲") == 0


async def test_R1_计数重来_换了一批单据_同一批单据重新导入不重来(env: Any) -> None:
    await _ready(env, "甲")
    for _ in range(2):
        assert (await _round(env))["sent"] == 1
        await _age_drafts()
    assert (await _round(env))["sent"] == 0                             # 同一批（F1）：重新导入多少次都还是那笔账
    env["rows"] = [{**SMALL, "refs": [{"ref": "F1", "days": 150, "amount": "1200.00"},
                                      {"ref": "G7", "days": 40, "amount": "300.00"}]}]
    await _age_drafts()
    assert (await _round(env))["sent"] == 0 and await _auto_n("甲") == 2   # 旧的那笔还在：不重来
    env["rows"] = [{**SMALL, "refs": [{"ref": "G7", "days": 95, "amount": "300.00"}]}]
    await _age_drafts()
    assert (await _round(env))["sent"] == 1 and await _auto_n("甲") == 1   # 旧的都结了、欠的是新的一批：重新算
    env["rows"] = [{**SMALL, "refs": [{"ref": "", "days": 95, "amount": "300.00"}]}]
    cd = await dn._contact_doc(7, "甲")
    await biz_store.store().update(dn.CONTACT_KIND, 7, cd["id"], {"data": {**cd["data"], "auto_n": 2}})
    await _age_drafts()
    assert (await _round(env))["sent"] == 0                             # 没有单号对不出来：从严，不重来


def test_R1_次数上限默认2_只能调成1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DUNNING_AUTO_MAX_PER_CUSTOMER", raising=False)
    assert dn.max_per_customer() == 2
    for raw, want in (("1", 1), ("0", 1), ("5", 2), ("x", 2)):
        monkeypatch.setenv("DUNNING_AUTO_MAX_PER_CUSTOMER", raw)
        assert dn.max_per_customer() == want


async def test_R1_每轮通知写明发给了谁_邮箱打码(env: Any) -> None:
    env["rows"] = [SMALL, BIG]
    await _ready(env, "甲", "乙")
    assert await _round(env) == {"sent": 1, "held": 1}
    note = env["notes"][-1]
    assert note.split("\n")[0] == "催收自动发送：这一轮发出 1 封，1 封有需要审批的内容在等批。详情在「经营提醒」页的「应收」栏。"
    for must in ("发给了：甲贸易（", "在等审批：乙实业（", "•••@"):
        assert must in note, must
    assert "pay@" not in note
    first = env["boss_notes"][0]
    assert "同一位客户最多自动催 2 次" in first and "超过 14 天没更新就不发" in first


async def test_R1_记邮箱不冲掉自动次数(env: Any) -> None:
    await _ready(env, "甲")
    assert (await _round(env))["sent"] == 1 and await _auto_n("甲") == 1
    assert await dn.remember_contact(7, "甲", "new@jia.com") is True
    assert await _auto_n("甲") == 1 and await dn._contact(7, "甲") == "new@jia.com"


# ═══════════════ 人工发送与自动发送同口径审批 ═══════════════
async def test_人工发送_所催金额达到大额线_同样先审批_批了才发(env: Any) -> None:
    env["rows"] = [BIG]
    d = await dn.draft(7, BOSS, "乙", use_ai=False)
    assert not d.get("auto_draft")
    p = await dn.preview(7, BOSS, d["id"], "ap@yi.com")
    assert p["risk"]["hit"] is True and "催收邮件：所催应收合计约 ¥180,000，达到大额审批线" in p["risk"]["reason"]
    r = await dn.send(7, BOSS, d["id"], "ap@yi.com", p["token"])
    assert r["status"] == "approval" and env["sent"] == []
    (tid, t), = env["tickets"].items()
    assert "·自动发送〕" not in t["task"] and "达到大额审批线" in t["reason"]      # 人工的单：回执仍是「回去再点一次发送」
    r = await dn.send(7, BOSS, d["id"], "ap@yi.com", (await dn.preview(7, BOSS, d["id"], "ap@yi.com"))["token"])
    assert r["status"] == "approval" and len(env["tickets"]) == 1 and env["sent"] == []   # 没批：再点也不发、不叠单
    t["status"] = "APPROVED"
    r = await dn.send(7, BOSS, d["id"], "ap@yi.com", (await dn.preview(7, BOSS, d["id"], "ap@yi.com"))["token"])
    assert r["status"] == "sent" and len(env["sent"]) == 1 and t["status"] == "CONSUMED"


async def test_人工发送_小额照旧直接发_金额显示不出来先审批(env: Any) -> None:
    d = await dn.draft(7, BOSS, "甲", use_ai=False)
    p = await dn.preview(7, BOSS, d["id"], "ap@jia.com")
    assert p["risk"]["hit"] is False
    assert (await dn.send(7, BOSS, d["id"], "ap@jia.com", p["token"]))["status"] == "sent" and env["tickets"] == {}
    env["rows"] = [HIDDEN]
    d = await dn.draft(7, BOSS, "丙", use_ai=False)
    p = await dn.preview(7, BOSS, d["id"], "ap@bing.com")
    assert p["risk"]["hit"] is True and "显示不出来" in p["risk"]["reason"]
    assert (await dn.send(7, BOSS, d["id"], "ap@bing.com", p["token"]))["status"] == "approval"


def test_人工同口径_判定不看是不是自动_风控文件没动() -> None:
    src = inspect.getsource(dn.send)
    assert "force = amount_hold_reason(eid, d.get(\"facts\") or {}, auto=is_auto)" in src
    assert "if is_auto else \"\"\n" not in src.split("note =")[0]      # 不再只对自动的才算
    hold = inspect.getsource(dn.amount_hold_reason)
    assert "risk_check" not in hold                                    # 不碰风控判定：只读大额线与汇率常量
    from poc_pharma.shared import outbound_approval
    gate = inspect.getsource(outbound_approval.gate)
    assert "if not hit and force_reason:" in gate                      # force_reason 只会多拦、不会少拦（D3 加的那条路）


# ═══════════════ Y-7 发信一时失败 ═══════════════
async def test_Y7_发信失败不留已发出时间_下一轮重试_成功只发一次(env: Any) -> None:
    await _ready(env, "甲")
    env["send_ok"] = False
    r = await _round(env)
    assert r == {"sent": 0, "held": 0, "retry_in_min": 30}
    doc = (await biz_store.store().list(dn.KIND, 7))[0]
    assert doc["status"] == "failed" and "sent_at" not in doc["data"] and doc["data"]["fail_n"] == 1
    assert await _auto_n("甲") == 0                                     # 没发出去不算一次
    env["send_ok"] = True
    insights._LOCAL.clear()
    assert await _round(env) == {"sent": 1, "held": 0}                 # 下一轮：重试成功
    assert (await dn.get(7, doc["id"]))["status"] == "sent" and await _auto_n("甲") == 1
    assert len(await biz_store.store().list(dn.KIND, 7)) == 1          # 发的还是那一份稿，没有另起
    insights._LOCAL.clear()
    assert await _round(env) == {"sent": 0, "held": 0}


async def test_Y7_老板批过的那一封发不出去_不白批_重试不用重新审批(env: Any) -> None:
    """reliability Y-7 的复现改写（原 test_C）：批了的那一封碰上邮箱一时发不出。"""
    env["rows"] = [BIG]
    await _ready(env, "乙")
    assert await _round(env) == {"sent": 0, "held": 1}
    (tid,) = env["tickets"]
    env["tickets"][tid]["status"] = "APPROVED"
    env["send_ok"] = False
    n_submit = env["submits"]
    r = await _round(env)
    assert r == {"sent": 0, "held": 0, "retry_in_min": 30} and env["tickets"][tid]["status"] == "CONSUMED"
    doc = (await biz_store.store().list(dn.KIND, 7))[0]
    assert doc["status"] == "failed" and doc["data"]["approved_carry"]["ticket"] == tid
    env["send_ok"] = True                                              # 半小时后邮箱恢复
    insights._LOCAL.clear()
    emails = len(env["sent"])
    assert await _round(env) == {"sent": 1, "held": 0}
    assert len(env["sent"]) == emails + 1 and env["submits"] == n_submit and len(env["tickets"]) == 1   # 没有再建审批单
    doc = await dn.get(7, doc["id"])
    assert doc["status"] == "sent" and "approved_carry" not in doc["data"]     # 用掉了：只此一次


async def test_Y7_试满次数_告诉老板_不再自动试_批准7天内人工发不用再批(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    env["rows"] = [BIG]
    await _ready(env, "乙")
    await _round(env)
    (tid,) = env["tickets"]
    env["tickets"][tid]["status"] = "APPROVED"
    env["send_ok"] = False
    told = len(env["boss_notes"])
    outs = []
    for _ in range(3):
        insights._LOCAL.clear()
        outs.append(await _round(env))
    assert [o.get("retry_in_min") for o in outs] == [30, 30, None]     # 第 3 次失败：不再排重试
    assert len(env["boss_notes"]) == told + 1
    note = env["boss_notes"][-1]
    for must in ("没发出去", "乙实业（", "连续 3 次发送失败", "不再自动重试", "手动发送", "不用重新审批"):
        assert must in note, must
    attempts = len(env["sent"])
    env["send_ok"] = True
    for _ in range(3):
        insights._LOCAL.clear()
        assert await _round(env) == {"sent": 0, "held": 0}             # 试满了：14 天内不再自动试
    assert len(env["sent"]) == attempts and len(env["boss_notes"]) == told + 1
    doc = (await biz_store.store().list(dn.KIND, 7))[0]
    to = await dn._contact(7, "乙")
    p = await dn.preview(7, BOSS, doc["id"], to)                       # 老板修好邮箱后手动发：内容收件人没改 → 不用再批
    assert (await dn.send(7, BOSS, doc["id"], to, p["token"]))["status"] == "sent" and len(env["tickets"]) == 1
    assert env["sent"][-1]["To"] == to


async def test_Y7_批准只认原内容原收件人_改了就要重新审批_过期也要(env: Any) -> None:
    env["rows"] = [BIG]
    d = await dn.draft(7, BOSS, "乙", use_ai=False)
    p = await dn.preview(7, BOSS, d["id"], "ap@yi.com")
    assert (await dn.send(7, BOSS, d["id"], "ap@yi.com", p["token"]))["status"] == "approval"
    (tid,) = env["tickets"]
    env["tickets"][tid]["status"] = "APPROVED"
    env["send_ok"] = False
    p = await dn.preview(7, BOSS, d["id"], "ap@yi.com")
    r = await dn.send(7, BOSS, d["id"], "ap@yi.com", p["token"])
    assert r["status"] == "failed" and r["fail_n"] == 1 and r["approved"] == tid
    env["send_ok"] = True
    p = await dn.preview(7, BOSS, d["id"], "other@yi.com")             # 换了收件人：批准不算
    assert (await dn.send(7, BOSS, d["id"], "other@yi.com", p["token"]))["status"] == "approval"
    assert len(env["tickets"]) == 2 and len([m for m in env["sent"] if m["To"] == "other@yi.com"]) == 0
    doc = await dn.get(7, d["id"])
    assert "approved_carry" not in doc["data"]                         # 走了一次审批闸：旧的批准记号不留
    # 过期：7 天前记的批准不算
    carry = {"ticket": tid, "fp": dn._carry_fp("s\nb", "n", "a@b.co"), "at": (dn._now() - timedelta(days=8)).isoformat()}
    assert dn._carry_ticket({"approved_carry": carry}, "s\nb", "n", "a@b.co") == 0
    carry["at"] = dn._now().isoformat()
    assert dn._carry_ticket({"approved_carry": carry}, "s\nb", "n", "a@b.co") == tid
    assert dn._carry_ticket({"approved_carry": carry}, "s\nb 改了一个字", "n", "a@b.co") == 0
    assert dn._carry_ticket({"approved_carry": carry}, "s\nb", "n", "c@b.co") == 0


async def test_Y7_经营检查把下一轮提前_只提前不推后(env: Any) -> None:
    from datetime import UTC, datetime
    now = datetime.now(UTC)
    await insights._mark_run(7, now, {"check_hours": 12})
    await insights._run_sooner(7, now, 30)
    doc = await insights._run_doc(7)
    assert doc["due_at"] == now + timedelta(minutes=30)
    await insights._run_sooner(7, now, 600)                             # 比现在排的还晚：不动
    assert (await insights._run_doc(7))["due_at"] == now + timedelta(minutes=30)
    src = inspect.getsource(insights._run)
    assert 'if auto.get("retry_in_min"):' in src and "_run_sooner(eid, now" in src
    for raw, want in (("", 3), ("1", 1), ("9", 5)):
        import os
        os.environ["DUNNING_SEND_ATTEMPTS"] = raw
        try:
            assert dn.send_attempts() == want
        finally:
            os.environ.pop("DUNNING_SEND_ATTEMPTS", None)
