# ruff: noqa: N802
"""业务视图认 C11 全渠道记的物流 / 对账流水 / 内容发布。

原来 C1 的来源只认 lucia / doc / human / ai / erp / crm / ecom / chat / agent 九族、对象只认七类：C11 记的
`logistics:<快递公司>`（快递已签收）、`bank:<bank|wechat|alipay|other>`（对账配上的到账）整条被拒，`content`（内容发布）建不出——
业务全景里看不到「快递说已签收 / 银行说已到账」。现在两族都认：物流能当状态依据、不能当金额；流水能当金额与状态依据、
不能定价格；流程里「交付」认物流、「回款」认流水；内容发布按 lucia_id + 名称建对象。
"""
from __future__ import annotations

from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_policy as pol
from poc_pharma.shared import bizview_store as bs
from poc_pharma.tests.unit.test_c1_bizview_core import EID, _rec, _root
from poc_pharma.tests.unit.test_c1_bizview_core import mem as mem  # noqa: PLC0414 - 夹具按名字注入


def test_两族来源都认_底线照旧() -> None:
    assert pol.valid_source("logistics:sf") and pol.valid_source("bank:wechat") and pol.valid_pattern("bank:*")
    assert pol.allowed("status", "logistics:*") and not pol.allowed("money", "logistics:*")
    assert pol.allowed("money", "bank:*") and not pol.allowed("price", "bank:*") and not pol.allowed("approval", "bank:*")
    assert pol.source_label("bank:alipay") == "银行 / 支付流水（支付宝）" and pol.source_label("logistics:*") == "物流"


async def test_快递已签收_业务全景记得下_交付这一步有凭证(mem: bs.MemStore) -> None:
    k = {"lucia_id": "O1", "name": "华东订单"}
    a = await _rec(source="lucia", source_ref="o1", entity_kind="order", entity_key=k, field="status", value="已签约")
    assert a
    b = await _rec(source="logistics:sf", source_ref="logistics:SF123:signed", entity_kind="order", entity_key=k,
                   field="delivered_at", value=1.79e9)
    assert b, "物流断言原来整条被拒"
    flow = (await bv.current_state(EID, _root(mem, a)))["flow"]
    assert {s["key"]: s["state"] for s in flow["steps"]}["delivered"] == "done"


async def test_银行流水到账_回款这一步有凭证(mem: bs.MemStore) -> None:
    k = {"lucia_id": "O2", "name": "华南订单"}
    a = await _rec(source="lucia", source_ref="o2", entity_kind="order", entity_key=k, field="status", value="已开票")
    b = await _rec(source="bank:bank", source_ref="recon:9:auto", entity_kind="order", entity_key=k,
                   field="paid_at", value=1.79e9)
    assert a and b, "对账流水断言原来整条被拒"
    flow = (await bv.current_state(EID, _root(mem, a)))["flow"]
    assert {s["key"]: s["state"] for s in flow["steps"]}["paid"] == "done"


async def test_内容发布_建得出对象(mem: bs.MemStore) -> None:
    a = await _rec(source="lucia", source_ref="content:5:1", entity_kind="content",
                   entity_key={"lucia_id": "draft5", "name": "双十一新品海报"}, field="published",
                   value={"status": "done", "published": ["facebook"]})
    assert a
    st = await bv.current_state(EID, _root(mem, a))
    assert st["entity"]["name"] == "双十一新品海报"


def test_C11发内容事件_键名业务视图认得() -> None:
    import inspect

    from poc_pharma.shared import omni_events
    src = inspect.getsource(omni_events.published)
    assert '"lucia_id": f"draft{draft_id}"' in src and '"name": title[:60]' in src
