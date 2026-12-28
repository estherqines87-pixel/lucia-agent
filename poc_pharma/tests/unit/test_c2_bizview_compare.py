# ruff: noqa: N802
"""信息一致 / 不一致的判定（shared/bizview_compare + bizview_flow + judge_slots.claim_agreement）。

锁住讨论全文「判定一致」四步：同一件事 → 同一套字段 → 按类型比（金额口径 / 日期 / 流程步骤 / 文字交判断服务）→ 时间先后；
原则：拿不准的一律「待确认」，绝不当一致放过。"""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from poc_pharma.shared import bizview_compare as bc
from poc_pharma.shared import bizview_flow as bf
from poc_pharma.shared import judge, judge_slots


def _t(day: int) -> float:
    return datetime(2026, 11, day, 10, 0, tzinfo=UTC).timestamp()


def C(src: str, val, day: int = 3, **kw) -> bc.Claim:
    return bc.Claim(source=src, value=val, as_of=_t(day) if day else 0.0, **kw)


@pytest.fixture(autouse=True)
def _generic_flow():
    bf.set_flow_for_tests(bf.GENERIC_FLOW)
    yield
    bf.set_flow_for_tests(None)


async def _fv(kind: str, *claims: bc.Claim, ctx: bc.Ctx | None = None) -> bc.FieldVerdict:
    return await bc.judge_field(kind, list(claims), ctx or bc.Ctx(judge_ok=False))


# ── 字段类型 ─────────────────────────────────────────────────────────────────
def test_字段类型():
    assert bc.field_kind("status") == bc.STATUS and bc.field_kind("项目状态") == bc.STATUS
    assert bc.field_kind("amount") == bc.MONEY and bc.field_kind("合同金额") == bc.MONEY
    assert bc.field_kind("unit_price") == bc.PRICE and bc.field_kind("单价") == bc.PRICE
    assert bc.field_kind("quantity") == bc.QTY
    assert bc.field_kind("delivery_date") == bc.DATE and bc.field_kind("paid_at") == bc.DATE   # 带 _at 的是日期不是金额
    assert bc.field_kind("payment_terms") == bc.COMMIT and bc.field_kind("验收标准") == bc.COMMIT
    assert bc.field_kind("contact_name") == bc.TEXT
    assert bc.field_kind("whatever", "money") == bc.MONEY   # evidence 显式写了类型优先
    assert bc.is_delivery_date("delivery_date") and not bc.is_delivery_date("invoice_date")


# ── 状态：流程步骤 ────────────────────────────────────────────────────────────
def test_状态说法映射到流程步骤():
    i = {st["key"]: n for n, st in enumerate(bf.steps())}
    assert bf.parse_status("项目完成") == {(i["delivered"], True)}
    assert bf.parse_status("还没验收") == {(i["accepted"], False)}
    assert bf.parse_status("已交付，还没验收") == {(i["delivered"], True), (i["accepted"], False)}
    assert bf.parse_status("未完成验收") == {(i["accepted"], False)}   # 长说法先挖掉，不会被「没完成」咬成交付
    assert bf.parse_status("Delivered") == {(i["delivered"], True)}
    assert bf.parse_status("not done") == {(i["delivered"], False)}
    assert bf.parse_status("belum dibayar") == {(i["paid"], False)}
    assert bf.parse_status("天气不错") is None
    assert bf.parse_status("已验收 未验收") is None                    # 自相矛盾 = 认不出
    assert bf.reached_step("已开票") == i["invoiced"]


async def test_ERP完成_客户没验收_不同步骤_不矛盾():
    fv = await _fv(bc.STATUS, C("erp:kingdee", "项目完成", 3), C("chat:wecom", "还没验收", 10))
    assert fv.verdict == "none" and fv.pairs[0].verdict == bc.ASPECT


async def test_ERP已验收_客户没验收_同一步骤两种说法_矛盾():
    fv = await _fv(bc.STATUS, C("erp:kingdee", "已验收", 3), C("chat:wecom", "还没验收", 10))
    assert fv.verdict == "conflict" and "验收" in fv.reason


async def test_流程往前走了是变化不是冲突():
    fv = await _fv(bc.STATUS, C("chat:wecom", "还没验收", 3), C("doc", "验收完成", 10))
    assert fv.verdict == "none" and fv.pairs[0].verdict == bc.CHANGE


async def test_时间不知道当同一时刻_从严判矛盾():
    fv = await _fv(bc.STATUS, C("erp:kingdee", "已验收", 0), C("doc", "还没验收", 0))
    assert fv.verdict == "conflict"


async def test_状态认不出走文字_没判断服务就待确认():
    fv = await _fv(bc.STATUS, C("erp:kingdee", "阶段 B2", 3), C("crm:hubspot", "Stage closed-won", 4))
    assert fv.verdict == "pending"


# ── 金额：口径统一后再比 ───────────────────────────────────────────────────────
async def test_金额含税不含税有税率就换算():
    a = C("erp:x", 11300, evidence={"tax": "含税"})
    b = C("doc", 10000, evidence={"tax": "不含税", "tax_rate": 13})
    assert (await _fv(bc.MONEY, a, b)).verdict == "none"
    b2 = C("doc", 10000, evidence={"tax": "excl"})
    fv = await _fv(bc.MONEY, a, b2)
    assert fv.verdict == "pending" and "税率" in fv.reason             # 不知道税率 = 待确认，不硬比


async def test_金额口径没写_差额像税率_待确认():
    fv = await _fv(bc.MONEY, C("erp:x", 11300), C("doc", 10000))
    assert fv.verdict == "pending" and "含税" in fv.reason


async def test_金额口径库默认口径与税率():
    ctx = bc.Ctx(tax_default="incl", tax_rate=0.13, judge_ok=False)
    fv = await bc.judge_field(bc.MONEY, [C("erp:x", 11300), C("doc", 10000, evidence={"tax": "不含税"})], ctx)
    assert fv.verdict == "none"


async def test_金额容差_单位_币种():
    assert (await _fv(bc.MONEY, C("erp:x", 10000), C("doc", "10,000.5 元"))).verdict == "none"   # 取整容差
    assert (await _fv(bc.MONEY, C("erp:x", "1.2万"), C("doc", 12000))).verdict == "none"
    assert (await _fv(bc.MONEY, C("erp:x", 10000), C("doc", 12000))).verdict == "conflict"
    fv = await _fv(bc.MONEY, C("erp:x", "RM 1000"), C("doc", "¥1000"))
    assert fv.verdict == "pending" and "币种" in fv.reason
    assert (await _fv(bc.MONEY, C("erp:x", "面议"), C("doc", 1000))).verdict == "pending"


async def test_企业把容差调严():
    ctx = bc.Ctx(tol={**bc.DEFAULT_TOL, "money_abs_tol": 0.0, "money_pct_tol": 0.0}, judge_ok=False)
    fv = await bc.judge_field(bc.MONEY, [C("erp:x", 10000), C("doc", 10000.5)], ctx)
    assert fv.verdict == "conflict"


# ── 数量 / 日期 ───────────────────────────────────────────────────────────────
async def test_数量单位():
    assert (await _fv(bc.QTY, C("erp:x", "1kg"), C("doc", "1000 g"))).verdict == "none"
    assert (await _fv(bc.QTY, C("erp:x", "10箱"), C("doc", "10个"))).verdict == "pending"
    assert (await _fv(bc.QTY, C("erp:x", 5), C("doc", 6))).verdict == "conflict"


async def test_日期同一时区():
    assert (await _fv(bc.DATE, C("erp:x", "2026-11-03"), C("doc", "2026年11月3日"))).verdict == "none"
    late = datetime(2026, 11, 3, 20, 0, tzinfo=UTC).timestamp()        # UTC 晚上 8 点 = 应用时区第二天凌晨
    assert (await _fv(bc.DATE, C("erp:x", "2026-11-04"), C("doc", late))).verdict == "none"
    fv = await _fv(bc.DATE, C("erp:x", "2026-11-03"), C("doc", "2026-11-09"))
    assert fv.verdict == "conflict" and "6 天" in fv.reason
    assert (await _fv(bc.DATE, C("erp:x", "3/11/2026"), C("doc", "2026-11-03"))).verdict == "pending"   # 有歧义


# ── 文字：判断服务只答选择题 ───────────────────────────────────────────────────
async def test_文字相同直接一致_不调判断():
    called = []

    async def _boom(*a):
        called.append(a)
        return "conflict"
    import poc_pharma.shared.judge_slots as js
    orig = js.claim_agreement
    js.claim_agreement = _boom
    try:
        fv = await bc.judge_field(bc.COMMIT, [C("doc", "质保一年"), C("crm:x", "质保 一年。")], bc.Ctx())
    finally:
        js.claim_agreement = orig
    assert fv.verdict == "none" and called == []


@pytest.mark.parametrize("got,expect", [("conflict", "conflict"), ("consistent", "none"),
                                        ("different_aspect", "none"), ("insufficient", "pending"), (None, "pending")])
async def test_文字交判断服务(monkeypatch, got, expect):
    async def _ans(topic, a, b):
        return got
    monkeypatch.setattr(judge_slots, "claim_agreement", _ans)
    fv = await bc.judge_field(bc.COMMIT, [C("doc", "质保一年，免费上门"), C("chat:wa", "保修只有半年")], bc.Ctx())
    assert fv.verdict == expect


async def test_后台让路时文字一律待确认(monkeypatch):
    async def _ans(*a):
        raise AssertionError("让路时不该调判断服务")
    monkeypatch.setattr(judge_slots, "claim_agreement", _ans)
    fv = await bc.judge_field(bc.COMMIT, [C("doc", "质保一年"), C("chat:wa", "保修半年")], bc.Ctx(judge_ok=False))
    assert fv.verdict == "pending"


# ── 时间 / 来源 / 不确定 ───────────────────────────────────────────────────────
async def test_同来源以最新为准_人拍板之前的不再比():
    fv = await _fv(bc.MONEY, C("erp:x", 100, 1), C("erp:x", 200, 5), C("doc", 200, 4))
    assert fv.verdict == "none"                                         # ERP 自己改了口 = 以新的为准
    fv2 = await _fv(bc.MONEY, C("erp:x", 100, 1), C("human", 200, 5), C("doc", 300, 2))
    assert fv2.verdict == "none" and [c.source for c in fv2.used] == ["human"]
    fv3 = await _fv(bc.MONEY, C("human", 200, 5), C("erp:x", 300, 8))
    assert fv3.verdict == "conflict"                                    # 之后又出来的不同说法照样比


async def test_带更新记录是变化_明说不同步骤是不同方面():
    old = C("erp:x", 100, 1, ref="ERP#7")
    new = C("doc", 150, 6, evidence={"supersedes": "ERP#7"})
    assert (await _fv(bc.MONEY, old, new)).pairs[0].verdict == bc.CHANGE
    a = C("erp:x", "2026-11-03", evidence={"step": "delivered"})
    b = C("doc", "2026-11-09", evidence={"step": "accepted"})
    assert (await _fv(bc.DATE, a, b)).pairs[0].verdict == bc.ASPECT


async def test_抽取不确定降为待确认_对象不确定不参与比():
    fv = await _fv(bc.MONEY, C("erp:x", 100), C("doc", 300, confidence=0.3))
    assert fv.verdict == "pending"
    fv2 = await _fv(bc.MONEY, C("erp:x", 100), C("doc", 300, evidence={"entity_confidence": 0.4}))
    assert fv2.verdict == "none" and fv2.skipped == 1                   # 不确定是不是这个对象 → 不比、另计


def test_facts归一():
    c = bc.claim_from_fact({"id": "9", "source": "erp:kingdee", "value": "已验收", "as_of": "2026-11-03T10:00:00Z",
                            "evidence": {"step": "x"}, "confidence": 0.9, "tainted": 1, "source_ref": "SO-1"})
    assert c is not None and c.aid == 9 and c.tainted is True and c.as_of == _t(3) and c.ref == "SO-1"
    assert bc.claim_from_fact({"value": 1}) is None
    assert bc.to_epoch(_t(3) * 1000) == _t(3)


# ── 判断落点：门槛（安全方向：「一致 / 不同方面」才不打扰人，所以门槛更高）─────────────────
def _verdict(label: str, p: float) -> judge.Verdict:
    return judge.Verdict(ok=True, answers={"relation": judge.Answer(type="choice", choice=label,
                                                                     probabilities={label: p}, confidence=0.95)})


@pytest.mark.parametrize("label,p,expect", [("conflict", 0.85, "conflict"), ("consistent", 0.85, None),
                                            ("consistent", 0.95, "consistent"), ("different_aspect", 0.88, None),
                                            ("insufficient", 0.9, "insufficient"), ("conflict", 0.6, None)])
async def test_claim_agreement门槛(monkeypatch, label, p, expect):
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-test")
    monkeypatch.delenv("FF_JEV", raising=False)
    monkeypatch.delenv("FF_JEV_CONFLICT", raising=False)

    async def _scrub(m):
        return m
    monkeypatch.setattr(judge_slots, "_scrub_material", _scrub)

    async def _ask(state, questions, *, slot, timeout=None):
        assert slot == "conflict" and "relation" in questions and state["说法一"] == "已验收"
        return _verdict(label, p)
    monkeypatch.setattr(judge, "ask", _ask)
    assert await judge_slots.claim_agreement("项目状态", "已验收", "还没验收") == expect


async def test_claim_agreement清洗失败不送(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-test")

    async def _scrub(m):
        return ""
    monkeypatch.setattr(judge_slots, "_scrub_material", _scrub)

    async def _ask(*a, **k):
        raise AssertionError("清洗失败不该送出")
    monkeypatch.setattr(judge, "ask", _ask)
    assert await judge_slots.claim_agreement("条款", "质保一年", "保修半年") is None
