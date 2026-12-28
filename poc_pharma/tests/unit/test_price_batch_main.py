# ruff: noqa: N802
"""价格补充批·主线部分行为锁：
#0 非 VIP 协议价顺手标 VIP / #36 记忆抹价 / #37 群聊拒绝 / #2#10 护栏确认 / #3 底价按角色藏 /
#4#42 来源与真实原价 / #30 报价有效期不长过活动 / #12 SQL 今天用应用时区 / #26 价格记录工具 /
#16 渠道映射与等级折扣（没配=逐字节不变）/ #20 活动按小时结束。
"""
from __future__ import annotations

from datetime import date, time
from unittest.mock import AsyncMock

import pytest

from poc_pharma.agents.client.capabilities import price_admin as cap
from poc_pharma.agents.sales import tool_runner as sales_tr
from poc_pharma.agents.sales.capabilities import price_lookup, quotation_gen
from poc_pharma.db import db_client
from poc_pharma.db import price_admin as pa
from poc_pharma.db.db_client import pick_effective_price
from poc_pharma.shared import auto_memory

D = date.fromisoformat


def _row(pid, frm, to=None, **kw):
    r = {"price_id": pid, "product_id": "P1", "factory_price": None, "wholesale_price": None,
         "retail_price": None, "vip_price": None, "effective_from": D(frm),
         "effective_to": D(to) if to else None, "voided_at": None}
    r.update(kw)
    return r


# ── #20 小时级 + #42 原价 ───────────────────────────────────────────────
def test_活动按小时结束与真实原价() -> None:
    rows = [_row(1, "2026-10-01", factory_price=20, wholesale_price=32, retail_price=40),
            _row(2, "2026-10-15", "2026-10-31", wholesale_price=28, effective_to_time=time(20, 0))]
    r = pick_effective_price(rows, D("2026-10-31"), time(19, 59))
    assert float(r["wholesale_price"]) == 28 and r["original_wholesale"] == 32 and r["original_retail"] == 40
    r = pick_effective_price(rows, D("2026-10-31"), time(20, 1))
    assert float(r["wholesale_price"]) == 32 and r["original_wholesale"] is None
    assert float(pick_effective_price(rows, D("2026-10-31"))["wholesale_price"]) == 28   # 没给时间=整天


def test_sql_today_用应用时区且防注入(monkeypatch) -> None:
    monkeypatch.setenv("APP_TIMEZONE", "Asia/Shanghai")
    assert db_client.sql_today() == "(NOW() AT TIME ZONE 'Asia/Shanghai')::date"
    assert "CURRENT_DATE" not in db_client.current_price_join("p") and "Asia/" in db_client.current_price_join("p")
    import inspect
    assert "valid_from <= CURRENT_DATE" not in inspect.getsource(db_client.fetch_vip_price)


# ── #36 记忆不记价格数字 ────────────────────────────────────────────────
def test_strip_prices_只抹价格不抹日期数量() -> None:
    s = auto_memory.strip_prices("感冒灵批发价 44.33 元，10-20 要 100 盒，零售价：61.38，预算 ¥5,000，编号 P00098")
    assert "44.33" not in s and "61.38" not in s and "5,000" not in s
    assert "10-20" in s and "100 盒" in s and "P00098" in s and "（价格以系统为准）" in s
    assert auto_memory.strip_prices("") == ""


# ── #3 底价按角色藏 ─────────────────────────────────────────────────────
def test_底价对销售藏起来_老板经理系统不藏(monkeypatch) -> None:
    from poc_pharma.shared import rbac
    res = {"products": [{"price": {"factory_price": 20, "wholesale_price": 32}}], "factory_price": 20}
    monkeypatch.setattr(rbac, "subject_key", lambda: "ou_sales")
    monkeypatch.setattr(rbac, "role_of", lambda s: "sales")
    out = sales_tr._hide_factory_price(res)
    assert out["factory_price"] is None and out["factory_hidden"] is True
    assert out["products"][0]["price"]["factory_price"] is None and out["products"][0]["price"]["wholesale_price"] == 32
    assert res["factory_price"] == 20                      # 不改原 dict
    monkeypatch.setattr(rbac, "role_of", lambda s: "manager")
    assert sales_tr._hide_factory_price(res)["factory_price"] == 20
    monkeypatch.setattr(rbac, "subject_key", lambda: "")
    assert sales_tr._hide_factory_price(res)["factory_price"] == 20   # 系统调用不裁


# ── #16 渠道映射/等级折扣 ───────────────────────────────────────────────
async def test_lookup_price_带来源与原价_等级折扣默认不打折(monkeypatch) -> None:
    monkeypatch.setattr("poc_pharma.shared.rx_categories.refresh_extra", AsyncMock())
    monkeypatch.setattr(price_lookup, "fetch_product_by_id", AsyncMock(return_value={"product_name": "维C", "category": "OTC"}))
    monkeypatch.setattr(price_lookup, "fetch_price_by_product", AsyncMock(return_value={
        "factory_price": 10, "wholesale_price": 13, "retail_price": 18, "vip_price": 11,
        "price_source": "promo", "promo_until": D("2026-10-31"), "original_wholesale": 15, "original_retail": 20}))
    monkeypatch.setattr(price_lookup, "fetch_customer_by_id", AsyncMock(return_value={
        "is_vip": False, "customer_type": "clinic", "tier": "A"}))
    monkeypatch.delenv("PRICE_TIER_DISCOUNT", raising=False)
    monkeypatch.delenv("PRICE_TYPE_TIER_MAP", raising=False)
    out = await price_lookup.lookup_price("P1", "C1")
    assert out["price_source"] == "promo" and out["promo_until"] == "2026-10-31"
    assert out["original_wholesale"] == 15 and out["original_retail"] == 20
    assert out["applicable_tier"] == "wholesale" and out["applicable_price"] == 13 and "tier_discount_pct" not in out
    monkeypatch.setenv("PRICE_TIER_DISCOUNT", "A:10,B:5")
    monkeypatch.setenv("PRICE_TYPE_TIER_MAP", "clinic:retail")
    out = await price_lookup.lookup_price("P1", "C1")
    assert out["applicable_tier"] == "retail" and out["applicable_price"] == 16.2 and out["tier_discount_pct"] == 10
    # 协议价/会员价不叠折扣
    monkeypatch.setattr(price_lookup, "fetch_customer_by_id", AsyncMock(return_value={"is_vip": True, "customer_type": "clinic", "tier": "A"}))
    monkeypatch.setattr(price_lookup, "fetch_vip_price", AsyncMock(return_value=None))
    out = await price_lookup.lookup_price("P1", "C1")
    assert out["applicable_tier"] == "vip" and out["applicable_price"] == 11


# ── #2 #10 护栏 ────────────────────────────────────────────────────────
async def test_change_warnings_差30_低于出厂_倒挂(monkeypatch) -> None:
    monkeypatch.setattr(pa, "current_price", AsyncMock(return_value={
        "factory_price": 20, "wholesale_price": 32, "retail_price": 40, "vip_price": 28}))
    monkeypatch.setattr(pa, "_resolve_eid", AsyncMock(return_value=None))
    w = await pa.change_warnings("P1", {"factory_price": None, "wholesale_price": 3.2, "retail_price": None, "vip_price": None})
    assert any("90%" in x for x in w) and any("低于出厂价" in x for x in w) and any("会员价" in x for x in w)
    assert await pa.change_warnings("P1", {"factory_price": None, "wholesale_price": 33, "retail_price": None, "vip_price": None}) == []
    aw = await pa.agreement_warnings("P1", 15)
    assert any("低于出厂价" in x for x in aw)
    assert await pa.agreement_warnings("P1", 30) == []


# ── 改价通道：确认/群聊/VIP/记录 ────────────────────────────────────────
@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(cap, "fetch_product_by_id", AsyncMock(return_value={"product_id": "P1", "product_name": "维C", "category": "OTC"}))
    monkeypatch.setattr(cap, "fetch_customer_by_id", AsyncMock(return_value={"customer_id": "C1", "customer_name": "张三药店", "is_vip": False}))
    monkeypatch.setattr("poc_pharma.shared.rx_categories.refresh_extra", AsyncMock())
    monkeypatch.setattr("poc_pharma.shared.rx_categories.sensitive_categories", lambda: frozenset({"受管制品类"}))
    monkeypatch.setattr(pa, "add_price", AsyncMock(return_value={"ok": True, "row": {"price_id": 11}}))
    monkeypatch.setattr(pa, "add_agreement", AsyncMock(return_value={"ok": True, "row": {"agreement_id": 12}}))
    monkeypatch.setattr(pa, "change_warnings", AsyncMock(return_value=[]))
    monkeypatch.setattr(pa, "agreement_warnings", AsyncMock(return_value=[]))
    mv = AsyncMock(return_value=True)
    monkeypatch.setattr(pa, "mark_vip", mv)
    monkeypatch.setattr(cap, "_grace_open", AsyncMock(return_value=False))
    emitted: list = []

    async def _emit(kind, pid, name, summary, *, rx=False):
        emitted.append((kind, pid, summary))
    monkeypatch.setattr(cap, "_emit", _emit)
    monkeypatch.setattr("poc_pharma.feishu.colleague.chat_kind", AsyncMock(return_value=""))
    from poc_pharma.shared import rbac
    monkeypatch.setattr(rbac, "subject_key", lambda: "ou_boss")
    monkeypatch.setattr(rbac, "role_of", lambda s: "boss")
    monkeypatch.setattr(rbac, "name_of", lambda s: "Alex")
    from poc_pharma.shared.kb_tool import current_chat_id
    current_chat_id.set("dash:1:x")
    yield {"mp": monkeypatch, "mark_vip": mv, "emitted": emitted}
    # 测完复原：同步夹具里 set 的上下文变量会留给同一线程后面的测试——排在后面的test_security_batch4 /
    # test_billing_audit_1373 等因 current_chat_id 残留偶发失败（单跑过、全量看顺序挂）
    current_chat_id.set("")


async def test_护栏_老板也要确认_确认后生效并连带(world) -> None:
    pa.change_warnings.return_value = ["批发价 ¥32.00 → ¥3.20，变动 90%"]
    r = await cap.set_product_price("P1", wholesale_price=3.2)
    assert r["status"] == "needs_confirm" and "90%" in r["reply"] and "确认" in r["reply"]
    pa.add_price.assert_not_awaited()
    r = await cap.set_product_price("P1", wholesale_price=3.2, confirm=True)
    assert r["status"] == "ok"
    assert world["emitted"] and world["emitted"][0][0] == "normal"


async def test_小时级活动参数透传(world) -> None:
    r = await cap.set_product_price("P1", kind="promo", wholesale_price=28, effective_to="2026-10-31", effective_to_time="20:00")
    assert r["status"] == "ok" and "20:00" in r["reply"]
    assert pa.add_price.await_args.kwargs["effective_to_time"] == time(20, 0)
    bad = await cap.set_product_price("P1", kind="promo", wholesale_price=28, effective_to="2026-10-31", effective_to_time="晚上八点")
    assert bad["status"] == "error" and "20:00" in bad["reply"]


async def test_群聊里拒绝改价(world) -> None:
    world["mp"].setattr("poc_pharma.feishu.colleague.chat_kind", AsyncMock(return_value="group"))
    r = await cap.set_product_price("P1", wholesale_price=33)
    assert r["status"] == "refused" and "群" in r["reply"]
    pa.add_price.assert_not_awaited()


async def test_非VIP客户设协议价_顺手标VIP并说明(world) -> None:
    r = await cap.set_agreement_price("C1", "P1", 30, valid_until="2026-12-31")
    assert r["status"] == "ok" and r["vip_marked"] is True and "VIP" in r["reply"]
    world["mark_vip"].assert_awaited_once()
    # 已是 VIP → 不标、任务句不带那句
    cap.fetch_customer_by_id.return_value = {"customer_id": "C1", "customer_name": "张三药店", "is_vip": True}
    world["mark_vip"].reset_mock()
    r = await cap.set_agreement_price("C1", "P1", 30)
    assert r["vip_marked"] is False and "协议客户" not in r["reply"]
    world["mark_vip"].assert_not_awaited()


async def test_协议价护栏与经理审批单带VIP句(world) -> None:
    pa.agreement_warnings.return_value = ["协议价 ¥5.00 低于出厂价 ¥20.00（亏本）"]
    r = await cap.set_agreement_price("C1", "P1", 5)
    assert r["status"] == "needs_confirm" and "亏本" in r["reply"]
    pa.agreement_warnings.return_value = []
    from poc_pharma.shared import rbac
    world["mp"].setattr(rbac, "role_of", lambda s: "manager")
    sub = AsyncMock(return_value=7)
    world["mp"].setattr("poc_pharma.shared.approval_gate.submit", sub)
    r = await cap.set_agreement_price("C1", "P1", 30)
    assert r["status"] == "pending_approval" and "协议客户（VIP）" in sub.await_args.args[2]


async def test_价格记录工具_受管制只给条数(world) -> None:
    world["mp"].setattr(pa, "price_history", AsyncMock(return_value=[
        {"effective_from": D("2026-10-01"), "effective_to": None, "wholesale_price": 32, "retail_price": 40,
         "vip_price": 28, "changed_by": "Alex", "note": "", "created_at": "2026-10-01 09:00:00", "voided_at": None},
        {"effective_from": D("2026-09-01"), "effective_to": None, "wholesale_price": 31, "retail_price": 40,
         "vip_price": 28, "changed_by": "导入", "note": "", "created_at": "2026-09-01 09:00:00", "voided_at": "x"}]))
    r = await cap.price_history("P1")
    assert r["status"] == "ok" and r["items"][0]["kind"] == "正常价" and r["items"][1]["kind"] == "作废"
    assert "32.00" in r["items"][0]["wholesale"]
    cap.fetch_product_by_id.return_value = {"product_id": "P2", "product_name": "某受管制品", "category": "受管制品类"}
    r = await cap.price_history("P2")
    assert r["rx"] is True and r["count"] == 2 and "items" not in r and "32" not in r["reply"]


def test_price_history_登记只读_经理可用_销售不可() -> None:
    from poc_pharma.agents.client.tool_runner import CLIENT_TOOLS, TOOL_DISPATCH
    from poc_pharma.shared import rbac, tool_risk
    assert "price_history" in TOOL_DISPATCH and any(t["name"] == "price_history" for t in CLIENT_TOOLS)
    assert tool_risk.TIERS["price_history"] == "read"
    assert "price_history" in rbac.ROLE_TOOLS["manager"] and "price_history" not in rbac.ROLE_TOOLS["sales"]
    spp = [t for t in CLIENT_TOOLS if t["name"] == "set_product_price"][0]
    assert "confirm" in spp["input_schema"]["properties"] and "effective_to_time" in spp["input_schema"]["properties"]
    assert "needs_confirm" in spp["description"]


# ── #30 报价有效期不长过活动 ────────────────────────────────────────────
async def test_报价单有效期取活动结束日(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(quotation_gen, "fetch_customer_by_id", AsyncMock(return_value={"customer_id": "C1", "customer_name": "张三药店", "tier": "A"}))

    async def _prod(pid):
        return {"product_id": pid, "product_name": f"品{pid}", "spec": "盒"}
    monkeypatch.setattr(quotation_gen, "fetch_product_by_id", _prod)

    async def _price(pid, cid=None):
        return {"product_id": pid, "applicable_price": 10.0, "price_source": "promo", "promo_until": "2026-10-20"}
    monkeypatch.setattr(quotation_gen, "lookup_price", _price)
    monkeypatch.setattr(quotation_gen, "generate_quotation_pdf", lambda data, path: None)
    monkeypatch.setattr(quotation_gen, "company_display_name", AsyncMock(return_value="X公司"))
    r = await quotation_gen.generate_quotation("C1", ["P1"], [2], output_dir=tmp_path)
    assert r["valid_until"] == "2026-10-20" and "活动结束日" in r["validity_note"]


async def test_群聊标记读写_fail_open(monkeypatch) -> None:
    from poc_pharma.feishu import colleague
    store: dict = {}

    class _R:
        async def set(self, k, v, ex=None):
            store[k] = v

        async def get(self, k):
            return store.get(k)

    async def _gr():
        return _R()
    monkeypatch.setattr(colleague, "_get_redis", _gr)
    await colleague.mark_chat_kind("oc_1", "group")
    assert await colleague.chat_kind("oc_1") == "group" and await colleague.chat_kind("oc_2") == ""

    async def _boom():
        raise RuntimeError("down")
    monkeypatch.setattr(colleague, "_get_redis", _boom)
    assert await colleague.chat_kind("oc_1") == ""
    await colleague.mark_chat_kind("oc_1", "group")   # 不抛


def test_清理上下文() -> None:
    from poc_pharma.shared.kb_tool import current_chat_id
    current_chat_id.set("")


# ── 自然语言：产品/客户认名字──────────────────────
async def test_产品认名字_唯一命中_多候选反问_查无(monkeypatch) -> None:
    monkeypatch.setattr(cap, "fetch_product_by_id", AsyncMock(return_value={"product_id": "P00098", "product_name": "感冒灵颗粒"}))
    p, why = await cap._resolve_product("p00098")
    assert p["product_id"] == "P00098" and why == ""
    cands = [{"product_id": "P00098", "product_name": "感冒灵颗粒"}, {"product_id": "P00099", "product_name": "感冒灵颗粒 (经典)"}]
    monkeypatch.setattr("poc_pharma.db.db_client.fetch_products_by_name", AsyncMock(return_value=cands))
    p, why = await cap._resolve_product("感冒灵颗粒")
    assert p["product_id"] == "P00098"                       # 名字精确唯一命中
    p, why = await cap._resolve_product("感冒灵")
    assert p is None and "是哪一个" in why and "P00099" in why   # 多候选反问
    monkeypatch.setattr("poc_pharma.db.db_client.fetch_products_by_name", AsyncMock(return_value=[]))
    p, why = await cap._resolve_product("不存在的药")
    assert p is None and "没找到" in why
    assert (await cap._resolve_product(""))[0] is None


async def test_客户认名字走统一解析(monkeypatch) -> None:
    monkeypatch.setattr("poc_pharma.db.db_client.resolve_customer_ref", AsyncMock(return_value=({"customer_id": "C1", "customer_name": "张三药店"}, "")))
    c, why = await cap._resolve_customer("张三药店")
    assert c["customer_id"] == "C1" and why == ""
    monkeypatch.setattr("poc_pharma.db.db_client.resolve_customer_ref", AsyncMock(return_value=(None, "「张」匹配到多家客户：张三药店、张记——请确认")))
    c, why = await cap._resolve_customer("张")
    assert c is None and "请确认" in why


async def test_改价工具按名字也能办(world) -> None:
    world["mp"].setattr(cap, "_resolve_product", AsyncMock(return_value=({"product_id": "P1", "product_name": "维C", "category": "OTC"}, "")))
    r = await cap.set_product_price("维C", wholesale_price=33)
    assert r["status"] == "ok" and "P1" in r["reply"]
    world["mp"].setattr(cap, "_resolve_product", AsyncMock(return_value=(None, "「维」匹配到多个产品：维C（P1）、维E（P2）——是哪一个？")))
    r = await cap.cancel_price("维", kind="promo")
    assert r["status"] == "error" and "是哪一个" in r["reply"]


async def test_老板批准后系统原句重发_无发起人也放行_留痕回落(world) -> None:
    from poc_pharma.shared import rbac
    world["mp"].setattr(rbac, "subject_key", lambda: "")          # 自动续办：没有发起人上下文
    world["mp"].setattr(cap, "_grace_open", AsyncMock(return_value=True))
    r = await cap.set_product_price("P1", wholesale_price=33)
    assert r["status"] == "ok" and "老板批准·自动续办" in r["reply"]
    assert pa.add_price.await_args.kwargs["changed_by"] == "老板批准·自动续办"
    world["mp"].setattr(cap, "_grace_open", AsyncMock(return_value=False))
    r = await cap.set_product_price("P1", wholesale_price=33)
    assert r["status"] == "refused"                                # 没放行窗的系统调用仍拒


async def test_老板批过这句_工具自己核销放行(world) -> None:
    from poc_pharma.shared import rbac
    world["mp"].setattr(rbac, "subject_key", lambda: "")
    consumed = AsyncMock(return_value={"ticket_id": 38})
    world["mp"].setattr("poc_pharma.shared.approval_gate.consume_approved", consumed)
    # 放行前看这张单是不是上级 / 代批人按额度批的（要按此刻的价格重算）；老板批的 → 不用重算
    world["mp"].setattr("poc_pharma.shared.approval_gate.needs_price_recheck", AsyncMock(return_value=False))
    r = await cap.set_product_price("P1", wholesale_price=420)
    assert r["status"] == "ok"
    assert consumed.await_args.args[1].startswith("【改价】")       # 用规范化任务句核销=与审批单 task_text 逐字一致
    consumed.return_value = None
    assert (await cap.set_product_price("P1", wholesale_price=420))["status"] == "refused"


def test_日期参数算术必须显式转型() -> None:
    import inspect
    src = inspect.getsource(pa)
    assert "$2 + 1" not in src and "$3 + 1" not in src
    assert "($2::date + 1)" in src and "($3::date + 1)" in src
