"""只读复查·中央多租户这一路的行为锁（FF_MULTI_TENANT=1·中央自家企业 = 1·托管企业 = 7）。

① 托管企业的业务数据不再写进中央自家的飞书：台账写入咽喉 write_ledger / upsert_ledger、11 个写入器
   （附件也不传）、三个同步工具、价格台账镜像（面板改价那条路没有会话号·按企业判）、内容工厂、
   项目进度台账（写 + 读 + 晨会摘要）、客户拜访台账（含日历）；回执 recorded=False，不说「已记入」。
② Esther「群内协调」：不是中央自家（网页会话 / 转达 / 发起人账号）→ 退化成纯转达，不进中央的 AI 团队群。
③ 没带企业号的通知：本机自家的（台账死信 / 后台配额 / 巡检 / 项目台账提醒 / 红线体检）带中央自家企业号，
   请求触发的（出图完成）带发起那家的企业号；单租户调用形状与原来一字不差（不带 eid）。
④ 台账链接经 Esther 转达（relay:dash:7:…）不再放行；relay:h… 认不出 → 多租户下不给。
⑤ 中央自家企业的飞书接入 / 拉群 / 换凭证 / 一键建台账 / 诊断包 / 公网客服库 / 建库向导对外资料放行，
   托管企业照旧拒，没配 CENTRAL_HOME_ENTERPRISE_ID 谁都不放；红线名单（对所有企业生效）照旧一律拒。
单租户（客户机）逐字节不变的地方都有对照断言。
"""
from __future__ import annotations

import contextlib
import importlib
import inspect
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma.feishu import workspace as ws
from poc_pharma.shared import tenant
from poc_pharma.shared.kb_tool import current_chat_id

BOSS1 = {"role": "boss", "user_id": 11, "enterprise_id": 1, "account": "b1"}
BOSS7 = {"role": "boss", "user_id": 71, "enterprise_id": 7, "account": "b7"}
HASHED_RELAY = "relay:h" + "0123456789abcdef01234567"


@pytest.fixture
def multi(monkeypatch):
    """中央多租户：FF_MULTI_TENANT=1、没钉 INSTANCE_ENTERPRISE_ID、中央自家企业 = 1。"""
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    monkeypatch.setenv("CENTRAL_HOME_ENTERPRISE_ID", "1")


@pytest.fixture
def single(monkeypatch):
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    monkeypatch.delenv("CENTRAL_HOME_ENTERPRISE_ID", raising=False)


@contextlib.contextmanager
def _chat(cid: str):
    tok = current_chat_id.set(cid)
    try:
        yield
    finally:
        current_chat_id.reset(tok)


class _NoFeishu:
    """一碰就炸的飞书客户端：托管企业那条路绝不该构造它（连附件上传都不该发生）。"""

    def __init__(self, *a: Any, **k: Any) -> None:
        raise AssertionError("托管企业的数据不该进中央的飞书")


# ══ ④ 会话归属：先剥 relay: 再认 ═══════════════════════════════════════════

def test_unwrap_relay_variants():
    """转达会话号还原：不是转达原样；relay:{原会话}（多层也剥）；哈希尾认不出 → None。"""
    assert tenant.unwrap_relay("dash:7:73:main") == "dash:7:73:main"
    assert tenant.unwrap_relay("relay:dash:7:73:main") == "dash:7:73:main"
    assert tenant.unwrap_relay("relay:relay:dash:7:73") == "dash:7:73"
    assert tenant.unwrap_relay("relay:ou_abc") == "ou_abc"
    assert tenant.unwrap_relay(HASHED_RELAY) is None
    assert tenant.unwrap_relay("") == "" and tenant.unwrap_relay(None) == ""


def test_session_is_home_multi_tenant(multi):
    """多租户：网页会话只认中央自家；转达按原会话判；哈希尾 / 企业号解析不出 → 不算；非网页会话 → 算。"""
    for cid in ("dash:1:5:main", "relay:dash:1:5:main", "oc_feishu", "relay:oc_feishu", "",
                "workbuddy-secretary", "secretary-relay"):
        assert ws.session_is_home(cid) is True, cid
    for cid in ("dash:7:73:main", "relay:dash:7:73:main", "relay:relay:dash:7:73", HASHED_RELAY,
                "dash:None:None", "dash:7:goal:secretary"):
        assert ws.session_is_home(cid) is False, cid


def test_session_is_home_single_tenant_always_true(single):
    for cid in ("dash:7:73:main", "relay:dash:7:73:main", HASHED_RELAY, "oc_x", ""):
        assert ws.session_is_home(cid) is True


def test_ledger_link_via_esther_relay_blocked_for_hosted(monkeypatch, multi):
    """实测拿到中央 base 链接的那条路：托管企业经 Esther 转达（relay:dash:7:…）→ 链接空；哈希尾也不给；
    中央自家经转达照常。"""
    from poc_pharma.feishu import ledger_links
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "bascnCENTRAL")
    for cid in ("relay:dash:7:73:main", HASHED_RELAY):
        with _chat(cid):
            assert ws.links_allowed() is False
            assert ws.ledger_base_url() == ""
            assert "bascnCENTRAL" not in ledger_links.ledger_link("报价表")
            assert "bascnCENTRAL" not in ledger_links.ledger_footer("报价表")
    with _chat("relay:dash:1:5:main"):
        assert "bascnCENTRAL" in ws.ledger_base_url()


def test_ledger_link_single_tenant_relay_unchanged(monkeypatch, single):
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "bascnX")
    with _chat("relay:dash:7:73:main"):
        assert ws.ledger_base_url().endswith("/base/bascnX")


def test_ledger_write_allowed_by_session_and_eid(multi):
    """写台账的判断：会话不属于中央自家 → 不写；另给的数据归属企业不是中央自家 → 不写；没配自家企业 → 网页会话都不写。"""
    with _chat(""):
        assert ws.ledger_write_allowed() is True
        assert ws.ledger_write_allowed(1) is True
        assert ws.ledger_write_allowed(7) is False
    with _chat("dash:7:73"):
        assert ws.ledger_write_allowed() is False and ws.ledger_write_allowed(1) is False
    with _chat("dash:1:5"):
        assert ws.ledger_write_allowed() is True


def test_ledger_write_allowed_without_home_config(monkeypatch, multi):
    monkeypatch.delenv("CENTRAL_HOME_ENTERPRISE_ID")
    with _chat("dash:1:5"):
        assert ws.ledger_write_allowed() is False
    with _chat("oc_feishu"):
        assert ws.ledger_write_allowed() is True      # 非网页会话 = 本机自家渠道（与台账链接同口径）


# ══ ① 台账写入咽喉 ════════════════════════════════════════════════════════

class _FC:
    def __init__(self) -> None:
        self.writes: list = []

    async def write_bitable_records(self, app, tid, records):
        self.writes.append((app, tid, records))
        return {"code": 0}


async def test_write_ledger_skips_hosted_session(monkeypatch, multi):
    """托管企业（含经 Esther 转达）：不建表、不写，返回 False；中央自家照写。"""
    from poc_pharma.feishu import ledger_tables as lt
    seen: list = []

    async def _ensure(fc, slug, sample=None):
        seen.append(slug)
        return "tbl"

    monkeypatch.setattr(lt, "ensure_table", _ensure)
    fc = _FC()
    for cid in ("dash:7:73:main", "relay:dash:7:73:main", HASHED_RELAY):
        with _chat(cid):
            assert await lt.write_ledger(fc, "quotation", [{"客户": "华康"}]) is False
    assert seen == [] and fc.writes == []
    with _chat("dash:1:5:main"):
        assert await lt.write_ledger(fc, "quotation", [{"客户": "自家"}]) is True
    assert seen == ["quotation"] and fc.writes[0][2] == [{"客户": "自家"}]


async def test_write_ledger_single_tenant_unchanged(monkeypatch, single):
    from poc_pharma.feishu import ledger_tables as lt

    async def _ensure(fc, slug, sample=None):
        return "tbl"

    monkeypatch.setattr(lt, "ensure_table", _ensure)
    fc = _FC()
    with _chat("dash:7:73:main"):
        assert await lt.write_ledger(fc, "quotation", [{"客户": "华康"}]) is True
    assert len(fc.writes) == 1


async def test_upsert_ledger_skips_hosted_session(monkeypatch, multi):
    """整表同步：托管企业的会话连锁都不抢、表都不读，直接 0。"""
    from poc_pharma.feishu import ledger_tables as lt

    async def _boom(*a, **k):
        raise AssertionError("不该碰锁/表")

    monkeypatch.setattr(lt, "_sync_lock", _boom)
    monkeypatch.setattr(lt, "ensure_table", _boom)
    with _chat("dash:7:73"):
        assert await lt.upsert_ledger(_FC(), "sales_order", [{"订单号": "O1"}], "订单号") == 0


_CAP = "poc_pharma.agents"
_WRITERS = [
    (f"{_CAP}.sales.capabilities.quotation_to_bitable", "record_quotation_to_bitable", "quotation",
     {"customer_name": "华康", "total_amount": 99.0, "items_count": 1}),
    (f"{_CAP}.sales.capabilities.contract_to_bitable", "record_contract_to_bitable", "contract",
     {"customer_name": "华康", "total_amount": 99.0, "items_count": 1}),
    (f"{_CAP}.sales.capabilities.product_image_to_bitable", "record_product_image_to_bitable", "product_image",
     {"product_name": "维C", "product_id": "P1"}),
    (f"{_CAP}.sales.capabilities.marketing_ppt_to_bitable", "record_marketing_ppt_to_bitable", "marketing_ppt",
     {"customer_name": "华康", "theme": "新品", "products_count": 2}),
    (f"{_CAP}.sales.capabilities.combo_proposal_to_bitable", "record_combo_proposal_to_bitable", "combo",
     {"customer_name": "华康", "scenario": "秋冬", "products_count": 2}),
    (f"{_CAP}.sales.capabilities.enterprise_visual_to_bitable", "record_enterprise_visual_to_bitable",
     "enterprise_visual", {"company_name": "华康", "output_type": "海报", "slides_count": 1}),
    (f"{_CAP}.client.capabilities.follow_up_to_bitable", "record_follow_up_to_bitable", "follow_up",
     {"customer_name": "华康", "follow_up_type": "电话", "action": "回访", "result": "已回复"}),
    (f"{_CAP}.cockpit.capabilities.periodic_report_to_bitable", "record_periodic_report_to_bitable",
     "periodic_report", {"period": "weekly", "kpis": {}, "company_name": "华康"}),
    (f"{_CAP}.cockpit.capabilities.management_advice_to_bitable", "record_management_advice_to_bitable",
     "management_advice", {"advice": "多备货", "focus_area": "库存"}),
    (f"{_CAP}.cockpit.capabilities.inventory_advice_to_bitable", "record_inventory_advice_to_bitable",
     "inventory", {"summary": "正常", "categories": [], "high_value_products": []}),
]


def _touch_spy(monkeypatch) -> list:
    from poc_pharma.shared import customer_touch
    calls: list = []

    async def _touch(**kw):
        calls.append(kw)
        return True

    monkeypatch.setattr(customer_touch, "touch_contact", _touch)
    return calls


@pytest.mark.parametrize(("modname", "fn", "slug", "kwargs"), _WRITERS, ids=[w[2] for w in _WRITERS])
async def test_writers_hosted_skip_feishu_and_attachments(monkeypatch, multi, tmp_path, modname, fn, slug, kwargs):
    """10 个写入器：托管企业 → 飞书客户端都不构造（附件不传、云文档不建、台账不写），回执 recorded=False。"""
    mod = importlib.import_module(modname)
    monkeypatch.setattr(mod, "FeishuClient", _NoFeishu)
    if hasattr(mod, "FeishuDocs"):
        monkeypatch.setattr(mod, "FeishuDocs", _NoFeishu)
    touched = _touch_spy(monkeypatch)
    att = tmp_path / "att.pdf"
    att.write_bytes(b"%PDF-1.4")
    extra = {k: str(att) for k in ("pdf_path", "docx_path", "image_path", "pptx_path", "asset_path",
                                   "attachment_path") if k in inspect.signature(getattr(mod, fn)).parameters}
    with _chat("relay:dash:7:73:main"):
        out = await getattr(mod, fn)(**kwargs, **extra)
    assert out["recorded"] is False and out["ledger_skipped"] is True
    assert "不要说已记入台账" in out["note"]
    if slug == "follow_up":     # 本地「最近联系时间」照刷（本地库照旧）
        assert touched == [{"customer_name": "华康"}] and out["last_contact_updated"] is True


@pytest.mark.parametrize(("modname", "fn", "slug", "kwargs"), _WRITERS, ids=[w[2] for w in _WRITERS])
async def test_writers_single_tenant_still_write(monkeypatch, single, modname, fn, slug, kwargs):
    """单租户：同一个网页会话照常写进本机台账（与原来一致）。"""
    mod = importlib.import_module(modname)
    written: list = []

    class _FakeFC:
        def __init__(self, **k: Any) -> None:
            pass

    class _FakeDocs:
        async def create_doc_with_content(self, title, content):
            return {"url": "https://x.feishu.cn/docx/abc"}

    async def _wl(fc, sl, records):
        written.append(sl)
        return True

    monkeypatch.setattr(mod, "FeishuClient", _FakeFC)
    if hasattr(mod, "FeishuDocs"):
        monkeypatch.setattr(mod, "FeishuDocs", _FakeDocs)
    monkeypatch.setattr(mod, "write_ledger", _wl)
    _touch_spy(monkeypatch)
    with _chat("dash:7:73:main"):
        out = await getattr(mod, fn)(**kwargs)
    assert written == [slug] and out["recorded"] is True and "ledger_skipped" not in out


async def test_analytics_export_hosted_says_not_written(monkeypatch, multi):
    """客户分析写表：托管企业 → 分析照给，但不说「已写入多维表格」。"""
    from poc_pharma.agents.client.capabilities import analytics_to_bitable as ab

    async def _stats():
        return {"total_customers": 2, "by_type": {"药店": 2}, "by_tier": {}}

    monkeypatch.setattr(ab, "analyze_customers", _stats)
    monkeypatch.setattr(ab, "FeishuClient", _NoFeishu)
    with _chat("dash:7:73"):
        out = await ab.export_analytics_to_bitable()
    assert out["written"] == 0 and out["ledger_skipped"] is True and out["total_customers"] == 2
    assert "写入多维表格" not in out["message"] and "没有记进飞书台账" in out["message"]


async def test_sync_tools_hosted_skip_without_reading_db(monkeypatch, multi):
    """订单 / 协议 / 价格三个整表同步：托管企业 → 一行都不读、不写，回执 recorded=False（价格红线留空逻辑零改动）。"""
    from poc_pharma.agents.client.capabilities import customer_agreement_to_bitable as agr
    from poc_pharma.agents.cockpit.capabilities import sales_order_to_bitable as so_
    from poc_pharma.db import db_client
    from poc_pharma.feishu import price_ledger as pl

    def _no_db(*a, **k):
        raise AssertionError("托管企业不该读库同步中央台账")

    async def _no_load(*a, **k):
        raise AssertionError("不该读价格")

    monkeypatch.setattr(db_client, "get_connection", _no_db)
    monkeypatch.setattr(pl, "load_records", _no_load)
    with _chat("dash:7:73"):
        for out in (await so_.sync_order_ledger(), await agr.sync_agreement_ledger(),
                    await pl.sync_price_ledger()):
            assert out["recorded"] is False and out["ledger_skipped"] is True and out["synced"] == 0
            assert "没有记台账" in out["ledger_link"]


async def test_price_mirror_from_panel_judged_by_enterprise(monkeypatch, multi):
    """面板改价后的镜像没有会话号：传进来的企业是托管企业 → 不镜像；中央自家照镜像。"""
    from unittest.mock import AsyncMock

    from poc_pharma.feishu import price_ledger as pl
    load = AsyncMock(return_value={"records": [{"产品ID": "P1"}], "total": 1, "rx_skipped": 0})
    up = AsyncMock(return_value=1)
    monkeypatch.setattr(pl, "load_records", load)
    monkeypatch.setattr(pl, "upsert_ledger", up)
    monkeypatch.setattr(pl, "_fc", lambda: object())
    with _chat(""):
        assert (await pl.mirror_product("P1", 7))["ledger_skipped"] is True
        assert (await pl.sync_all(7))["ledger_skipped"] is True
        assert load.await_count == 0 and up.await_count == 0
        assert await pl.mirror_product("P1", 1) == {"synced": 1, "rx_skipped": 0}
    assert up.await_count == 1


async def test_content_factory_ledger_log_hosted_false(monkeypatch, multi):
    from poc_pharma.agents.sales.capabilities import content_factory as cf
    from poc_pharma.feishu import ledger_tables as lt

    async def _boom(*a, **k):
        raise AssertionError("不该写内容工厂台账")

    monkeypatch.setattr(lt, "upsert_ledger", _boom)
    with _chat("dash:7:73"):
        assert await cf._log_ledger([{"topic": "t", "channel": "c", "text": "x"}]) is False


def test_ledger_link_and_footer_hosted_never_claim_recorded(monkeypatch, multi):
    """托管企业：脚注不再写「已记入」，也不叫它去「完成飞书接入」（它接不了）。"""
    from poc_pharma.feishu import ledger_links
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "")
    with _chat("dash:7:73"):
        foot = ledger_links.ledger_footer("经营建议台账")
        link = ledger_links.ledger_link("报价表")
    assert "已记入" not in foot and "没有记进「经营建议台账」" in foot
    assert "没有记台账" in link and "完成飞书接入" not in link


def test_ledger_link_single_tenant_text_unchanged(monkeypatch, single):
    from poc_pharma.feishu import ledger_links
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "")
    with _chat("dash:7:73"):
        assert ledger_links.ledger_link("报价表") == "「报价表」（台账链接暂不可用，请先在后台完成飞书接入）"
        assert ledger_links.ledger_footer("报价表") == \
            "\n\n📊 内容已记入「报价表」（链接暂不可用，完成飞书接入后可直达）"


def test_enterprise_visual_ledger_line_hosted(monkeypatch, multi):
    from poc_pharma.agents.sales.capabilities import enterprise_visual_gen as ev
    with _chat("dash:7:73"):
        assert "已自动记入" not in ev._ledger_link() and "没有记台账" in ev._ledger_link()
    with _chat("dash:1:5"):
        assert ev._ledger_link().startswith("📊 已自动记入飞书")


async def test_lead_recording_hosted_reports_ledger_skipped(monkeypatch, multi):
    """记线索：托管企业 → status=ledger_skipped + 如实说明，不给「已记入」的台账链接。"""
    from poc_pharma.agents.client.capabilities import lead_recording as lr

    async def _cust(cid):
        return {"customer_name": "华康"}

    monkeypatch.setattr(lr, "fetch_customer_by_id", _cust)
    _touch_spy(monkeypatch)
    with _chat("dash:7:73"):
        out = await lr.record_lead("C1", "phone", "想要报价")
    assert out["status"] == "ledger_skipped" and "ledger_link" not in out and "没有记进飞书台账" in out["note"]


# ── 项目进度台账 / 客户拜访台账 ───────────────────────────────────────────

def _wire_board(monkeypatch, mod, box: dict) -> None:
    async def _ensure(fc):
        return "tbl"

    async def _list(fc, tid):
        return box.get("rows", [])

    monkeypatch.setattr(mod, "_ensure_table", _ensure)
    if hasattr(mod, "_list_records"):
        monkeypatch.setattr(mod, "_list_records", _list)


async def test_project_board_hosted_neither_writes_nor_reads(monkeypatch, multi):
    """托管企业：不登记进中央的项目台账、不发中央群提醒；也读不到中央的项目（Nova 查询 / 晨会摘要 / 记忆层 L6）。"""
    from poc_pharma.agents.orchestrator.tool_runner import run_project_tool
    from poc_pharma.feishu import project_board as pb
    from poc_pharma.shared import secretary_outbox as so
    reminds: list = []
    notes: list = []

    def _no_client():
        raise AssertionError("不该连中央飞书")

    async def _remind(text):
        reminds.append(text)
        return True

    async def _notify(text, from_agent="team", **kw):
        notes.append(text)

    monkeypatch.setattr(pb, "_client", _no_client)
    monkeypatch.setattr(pb, "_remind", _remind)
    monkeypatch.setattr(so, "notify_secretary", _notify)
    for cid in ("dash:7:73:main", "relay:dash:7:73:main"):
        with _chat(cid):
            out = await pb.upsert_project("七号的项目", status="紧急")
            assert out["recorded"] is False and out["ledger_skipped"] is True
            assert out["reply"] == pb.HOSTED_NOTE and "已立项登记" not in out["reply"]
            assert await pb.list_board() == [] and await pb.board_digest() == ""
            r = await run_project_tool("list_project_progress", {})
            assert r["count"] == 0 and r["reply"] == pb.HOSTED_NOTE
    assert reminds == [] and notes == []


async def test_project_board_home_alarm_notice_carries_home_eid(monkeypatch, multi):
    """中央自家照常登记；紧急提醒推老板时带中央自家企业号（原来不带 → 多租户下整条丢掉）。"""
    from poc_pharma.feishu import project_board as pb
    from poc_pharma.shared import secretary_outbox as so
    fc, kws = _FC(), []

    async def _remind(text):
        return True

    async def _notify(text, from_agent="team", **kw):
        kws.append(kw)

    monkeypatch.setattr(pb, "_client", lambda: fc)
    _wire_board(monkeypatch, pb, {})
    monkeypatch.setattr(pb, "_remind", _remind)
    monkeypatch.setattr(so, "notify_secretary", _notify)
    with _chat("dash:1:5:main"):
        out = await pb.upsert_project("自家项目", status="紧急")
    assert out["created"] is True and fc.writes and kws == [{"eid": 1}]


async def test_project_board_single_tenant_notice_shape_unchanged(monkeypatch, single):
    from poc_pharma.feishu import project_board as pb
    from poc_pharma.shared import secretary_outbox as so
    fc, kws = _FC(), []

    async def _remind(text):
        return True

    async def _notify(text, from_agent="team", **kw):
        kws.append(kw)

    monkeypatch.setattr(pb, "_client", lambda: fc)
    _wire_board(monkeypatch, pb, {})
    monkeypatch.setattr(pb, "_remind", _remind)
    monkeypatch.setattr(so, "notify_secretary", _notify)
    with _chat("dash:7:73"):
        await pb.upsert_project("客户机项目", status="阻塞")
    assert fc.writes and kws == [{}]


async def test_visit_board_hosted_skips_ledger_and_calendar(monkeypatch, multi):
    """拜访：托管企业 → 不写中央拜访台账、不建中央日历日程，如实说；本地最近联系时间照刷。"""
    from poc_pharma.agents.client.capabilities.schedule_visit import schedule_customer_visit
    from poc_pharma.feishu import visit_board as vb

    def _no_client():
        raise AssertionError("不该连中央飞书")

    async def _no_cal(*a, **k):
        raise AssertionError("不该建中央日历")

    monkeypatch.setattr(vb, "_client", _no_client)
    monkeypatch.setattr(vb, "_best_effort_calendar", _no_cal)
    touched = _touch_spy(monkeypatch)
    with _chat("relay:dash:7:73:main"):
        out = await schedule_customer_visit("华康", "2026-11-06 15:00", "吉隆坡", "签约")
    assert out["recorded"] is False and out["calendar_event"] is None and out["board_url"] == ""
    assert "已登记拜访" not in out["reply"] and "没有登记" in out["reply"]
    assert touched == [{"customer_name": "华康"}] and out["last_contact_updated"] is True


async def test_visit_board_single_tenant_unchanged(monkeypatch, single):
    from poc_pharma.feishu import visit_board as vb
    fc = _FC()
    monkeypatch.setattr(vb, "_client", lambda: fc)
    _wire_board(monkeypatch, vb, {})

    async def _nocal(*a, **k):
        return None

    monkeypatch.setattr(vb, "_best_effort_calendar", _nocal)
    with _chat("dash:7:73"):
        out = await vb.add_visit("华康", "2026-11-06 15:00")
    assert fc.writes and "已登记拜访" in out["reply"]


# ══ ② Esther 群内协调 ═════════════════════════════════════════════════════

def _relay_wire(monkeypatch, kind: str, actor: dict | None) -> dict:
    import httpx

    from poc_pharma.feishu import colleague, group_post
    from poc_pharma.shared import caller_identity as ci
    box: dict = {"group_calls": 0, "posts": [], "http": 0}

    async def _caller():
        return kind, actor

    async def _group(*a):
        box["group_calls"] += 1
        return "oc_central_team"

    async def _post(persona, chat_id, text):
        box["posts"].append((persona, chat_id, text))
        return True

    class _R:
        status_code = 200

        def json(self):
            return {"reply": "本月销售额 10 万"}

    class _C:
        def __init__(self, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **k):
            box["http"] += 1
            return _R()

    monkeypatch.setattr(ci, "caller", _caller)
    monkeypatch.setattr(colleague, "agent_group_chat_id", _group)
    monkeypatch.setattr(group_post, "post_as_persona", _post)
    monkeypatch.setattr(httpx, "AsyncClient", _C)
    return box


async def test_relay_in_group_hosted_boss_degrades_to_plain_relay(monkeypatch, multi):
    """托管企业老板（网页会话 / 经转达 / 飞书会话但账号属别家）：照常拿到结果，但不碰中央的团队群。"""
    from poc_pharma.agents.secretary.capabilities import team_relay
    from poc_pharma.shared import caller_identity as ci
    for cid in ("dash:7:71:main", "relay:dash:7:71:main", "oc_somewhere"):
        box = _relay_wire(monkeypatch, ci.BOSS, {"user_id": 71, "enterprise_id": 7, "name": "七号老板"})
        with _chat(cid):
            out = await team_relay.relay_in_group("本月销售额", "Atlas")
        assert out["reply"] == "本月销售额 10 万" and out["posted_to_group"] is False, cid
        assert box["group_calls"] == 0 and box["posts"] == [] and box["http"] == 1, cid


async def test_relay_in_group_home_boss_still_posts(monkeypatch, multi):
    from poc_pharma.agents.secretary.capabilities import team_relay
    from poc_pharma.shared import caller_identity as ci
    box = _relay_wire(monkeypatch, ci.BOSS, {"user_id": 11, "enterprise_id": 1, "name": "张总"})
    with _chat("dash:1:11:main"):
        out = await team_relay.relay_in_group("本月销售额", "Atlas")
    assert out["posted_to_group"] is True and [p[0] for p in box["posts"]] == ["secretary", "cockpit"]


async def test_relay_in_group_no_home_config_identified_boss_not_posted(monkeypatch, multi):
    """没配中央自家企业：认得出账号的一律不进群；系统调用（飞书会话·无身份）照旧。"""
    from poc_pharma.agents.secretary.capabilities import team_relay
    from poc_pharma.shared import caller_identity as ci
    monkeypatch.delenv("CENTRAL_HOME_ENTERPRISE_ID")
    box = _relay_wire(monkeypatch, ci.BOSS, {"user_id": 11, "enterprise_id": 1, "name": "张总"})
    with _chat("oc_feishu"):
        assert (await team_relay.relay_in_group("看下库存", "Atlas"))["posted_to_group"] is False
    assert box["group_calls"] == 0
    box = _relay_wire(monkeypatch, ci.SYSTEM, None)
    with _chat("oc_feishu"):
        assert (await team_relay.relay_in_group("看下库存", "Atlas"))["posted_to_group"] is True


async def test_relay_in_group_single_tenant_unchanged(monkeypatch, single):
    from poc_pharma.agents.secretary.capabilities import team_relay
    from poc_pharma.shared import caller_identity as ci
    box = _relay_wire(monkeypatch, ci.BOSS, {"user_id": 71, "enterprise_id": 7, "name": "张总"})
    with _chat("dash:7:71:main"):
        out = await team_relay.relay_in_group("看下库存", "Atlas")
    assert out["posted_to_group"] is True and box["group_calls"] == 1


# ══ ③ 通知归属 ════════════════════════════════════════════════════════════

def test_home_eid_kw_shapes(monkeypatch, single):
    assert tenant.home_eid_kw() == {}
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    assert tenant.home_eid_kw() == {}                 # 多租户没配自家企业 → 不带（通知链照旧不推）
    monkeypatch.setenv("CENTRAL_HOME_ENTERPRISE_ID", "1")
    assert tenant.home_eid_kw() == {"eid": 1}


async def test_request_eid_kw_from_session_relay_and_operator(monkeypatch, multi):
    """请求触发的通知：会话号（含 Esther 转达）→ 那家；转达哈希尾 → 按发起人反查，认不出 → 不带；
    非网页会话（本机自家的飞书渠道）发起人认不出 → 中央自家；没配自家企业 → 不带。"""
    from poc_pharma.shared import operator_context as oc
    from poc_pharma.shared import webauth

    async def _of(operator=None, **k):
        return 9 if operator == "ou_nine" else None

    async def _none():
        return None

    monkeypatch.setattr(webauth, "enterprise_id_of", _of)
    monkeypatch.setattr(tenant, "_OP_EID_CACHE", {})
    monkeypatch.setattr(tenant, "own_eid", _none)
    with _chat("dash:7:73:main"):
        assert await tenant.request_eid_kw() == {"eid": 7}
    with _chat("relay:dash:7:73:main"):
        assert await tenant.request_eid_kw() == {"eid": 7}
    oc.current_operator.set("ou_nine")
    with _chat(HASHED_RELAY):
        assert await tenant.request_eid_kw() == {"eid": 9}
    with _chat("oc_x"):
        assert await tenant.request_eid_kw() == {"eid": 9}     # 认得出发起人 → 以发起人为准
    oc.current_operator.set("")
    with _chat(HASHED_RELAY):
        assert await tenant.request_eid_kw() == {}             # 转达来源认不出、也没发起人 → 不带
    with _chat("oc_x"):
        assert await tenant.request_eid_kw() == {"eid": 1}     # 本机自家飞书渠道 → 中央自家
    with _chat("dash:None:None"):
        assert await tenant.request_eid_kw() == {}             # 网页会话却认不出企业 → 不带
    monkeypatch.delenv("CENTRAL_HOME_ENTERPRISE_ID")
    with _chat("oc_x"):
        assert await tenant.request_eid_kw() == {}


async def test_request_eid_kw_single_tenant_empty(single):
    with _chat("dash:7:73:main"):
        assert await tenant.request_eid_kw() == {}


class _Conn:
    async def execute(self, sql, *a):
        return "INSERT 1"


@contextlib.asynccontextmanager
async def _gc(*a, **k):
    yield _Conn()


def _dlq_wire(monkeypatch) -> list:
    from poc_pharma.feishu import bitable_dlq
    from poc_pharma.shared import ops_notify
    calls: list = []

    async def _oncall(text, *a, **kw):
        calls.append(kw)
        return True

    async def _vendor(text):
        return True

    monkeypatch.setenv("BITABLE_DLQ", "1")
    monkeypatch.setattr(bitable_dlq, "_schema_ready", True)
    monkeypatch.setattr(bitable_dlq, "get_connection", _gc)
    monkeypatch.setattr(ops_notify, "notify_oncall", _oncall)
    monkeypatch.setattr(ops_notify, "notify_vendor", _vendor)
    return calls


async def test_dlq_notice_carries_home_eid_multi(monkeypatch, multi):
    from poc_pharma.feishu import bitable_dlq
    calls = _dlq_wire(monkeypatch)
    assert await bitable_dlq.capture("tk", "tbl", [{"x": 1}], "boom") is True
    assert calls == [{"eid": 1}]


async def test_dlq_notice_single_tenant_shape_unchanged(monkeypatch, single):
    from poc_pharma.feishu import bitable_dlq
    calls = _dlq_wire(monkeypatch)
    assert await bitable_dlq.capture("tk", "tbl", [{"x": 1}], "boom") is True
    assert calls == [{}]


class _Redis:
    def __init__(self) -> None:
        self.kv: dict = {}
        self.lists: dict = {}

    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True

    async def get(self, k):
        return self.kv.get(k)

    async def incr(self, k):
        self.kv[k] = int(self.kv.get(k, 0)) + 1
        return self.kv[k]

    async def lpush(self, k, v):
        self.lists.setdefault(k, []).insert(0, v)

    async def ltrim(self, k, a, b):
        self.lists[k] = self.lists.get(k, [])[a:b + 1]


async def test_dlq_notice_reaches_home_bucket_end_to_end(monkeypatch, multi):
    """端到端：台账死信提醒走真通知链 → 落进中央自家企业那一桶（原来归属不明 → 一个桶都不进）。"""
    from poc_pharma.feishu import bitable_dlq
    from poc_pharma.shared import ops_notify
    from poc_pharma.shared import secretary_outbox as so
    r = _Redis()

    async def _gr():
        return r

    async def _noop(*a, **k):
        return None

    async def _vendor(text):
        return True

    monkeypatch.setenv("BITABLE_DLQ", "1")
    monkeypatch.delenv("FEISHU_ONCALL_WEBHOOK", raising=False)
    monkeypatch.setattr(bitable_dlq, "_schema_ready", True)
    monkeypatch.setattr(bitable_dlq, "get_connection", _gc)
    monkeypatch.setattr(ops_notify, "notify_vendor", _vendor)
    monkeypatch.setattr(so, "_get_redis", _gr)
    monkeypatch.setattr(so, "_push_wecom", _noop)
    monkeypatch.setattr(so, "_push_wecom_dm", _noop)
    assert await bitable_dlq.capture("tk", "tbl", [{"x": 1}], "boom") is True
    assert r.lists and all(k.endswith(":1") or ":1:" in k for k in r.lists), r.lists


async def test_loose_ends_notices_carry_home_eid(monkeypatch, multi):
    """遗漏巡检的两条老板通知（Iris 巡检 / 项目卡点）：多租户带中央自家企业号；单租户不带。"""
    from poc_pharma.agents.orchestrator import loose_ends
    from poc_pharma.agents.orchestrator import standup as st
    from poc_pharma.feishu import colleague as col
    from poc_pharma.feishu import project_board as pb
    from poc_pharma.shared import secretary_outbox as so
    kws: list = []

    async def _chat_id():
        return "oc_g"

    async def _yes(*a, **k):
        return True

    class _Iris:
        async def _ask_once(self, prompt, **kw):
            return "查漏发现 2 个客户超期没跟进，建议今天回访。—— 客户管家 Iris"

    class _Nova:
        workers = {"iris": _Iris()}

    async def _post(persona, chat_id, text):
        return None

    async def _digest():
        return "🚨 紧急：新品上线卡在物料审批"

    async def _notify(text, from_agent="team", **kw):
        kws.append(kw)

    monkeypatch.setenv("FF_LOOSE_ENDS", "1")
    monkeypatch.setattr(col, "agent_group_chat_id", _chat_id)
    monkeypatch.setattr(loose_ends, "_dedupe", _yes)
    monkeypatch.setattr(st, "_get_nova", lambda: _Nova())
    monkeypatch.setattr(st, "_post_as", _post)
    monkeypatch.setattr(pb, "board_digest", _digest)
    monkeypatch.setattr(so, "notify_secretary", _notify)
    assert await loose_ends.run_loose_ends("am") is True
    assert kws == [{"eid": 1}, {"eid": 1}]
    kws.clear()
    monkeypatch.delenv("FF_MULTI_TENANT")
    assert await loose_ends.run_loose_ends("pm") is True
    assert kws == [{}, {}]


async def test_product_image_async_notice_carries_request_eid(monkeypatch, multi, tmp_path):
    """产品图后台出图完成：通知带发起那家（经 Esther 转达也认得出）；托管企业的回帖不说「已记入」。"""
    from poc_pharma.agents.sales.capabilities import enterprise_visual_gen as ev
    from poc_pharma.agents.sales.capabilities import product_image_gen as pig
    from poc_pharma.shared import secretary_outbox as so
    texts, kws = [], []

    class _Msg:
        async def send_file(self, *a, **k):
            return None

    async def _send(chat_id, text):
        texts.append(text)

    async def _noop(*a, **k):
        return None

    async def _notify(text, from_agent="team", **kw):
        kws.append(kw)

    monkeypatch.setattr(pig, "_gpt_image", lambda *a, **k: {"ok": True, "in_tokens": 0, "out_tokens": 0})
    monkeypatch.setattr(pig, "_bill_image", lambda res: None)
    monkeypatch.setattr(pig, "_record_bitable", _noop)
    monkeypatch.setattr(ev, "_sales_feishu", lambda: _Msg())
    monkeypatch.setattr(ev, "_send_text_safe", _send)
    monkeypatch.setattr(so, "notify_secretary", _notify)
    kw = {"feishu_chat_id": "relay:dash:7:73:main", "product": {"product_name": "维C"},
          "product_id": "P1", "kb": {"indication": "-"}}
    with _chat("relay:dash:7:73:main"):
        await pig._gen_deliver_async("p", {}, tmp_path / "a.png", **kw)
    assert kws == [{"eid": 7}] and "已记入" not in texts[0]
    texts.clear()
    kws.clear()
    monkeypatch.delenv("FF_MULTI_TENANT")
    with _chat("oc_chat"):
        await pig._gen_deliver_async("p", {}, tmp_path / "b.png", **{**kw, "feishu_chat_id": "oc_chat"})
    assert kws == [{}] and "📊 已记入飞书" in texts[0]


async def test_enterprise_visual_async_notice_carries_request_eid(monkeypatch, multi, tmp_path):
    from poc_pharma.agents.sales.capabilities import enterprise_visual_gen as ev
    from poc_pharma.shared import secretary_outbox as so
    from poc_pharma.shared import usage_tracker
    texts, kws = [], []

    async def _send(chat_id, text):
        texts.append(text)

    async def _notify(text, from_agent="team", **kw):
        kws.append(kw)

    monkeypatch.setattr(ev, "_run_generator", lambda *a, **k: None)
    monkeypatch.setattr(usage_tracker, "record_image", lambda *a, **k: None)
    monkeypatch.setattr(ev, "_sales_feishu", lambda: type("M", (), {})())
    monkeypatch.setattr(ev, "_send_text_safe", _send)
    monkeypatch.setattr(so, "notify_secretary", _notify)
    with _chat("dash:7:73:main"):
        await ev._generate_and_deliver(tmp_path / "spec.json", tmp_path, feishu_chat_id="dash:7:73:main",
                                       output_type="poster", company_name="七号", label="海报",
                                       slides_count=1, redacted=False)
    assert kws == [{"eid": 7}]
    assert "已自动记入" not in texts[0] and "没有记台账" in texts[0]


async def test_bg_quota_yield_notice_carries_home_eid(monkeypatch, multi):
    from poc_pharma.shared import bg_quota, team_feed
    from poc_pharma.shared import secretary_outbox as so
    kws: list = []
    r = _Redis()

    async def _gr():
        return r

    async def _notify(text, from_agent="team", **kw):
        kws.append(kw)

    monkeypatch.setattr(team_feed, "_get_redis", _gr)
    monkeypatch.setattr(so, "notify_secretary", _notify)
    await bg_quota._notify_yield_once(100)
    assert kws == [{"eid": 1}]
    r.kv.clear()
    kws.clear()
    monkeypatch.delenv("FF_MULTI_TENANT")
    await bg_quota._notify_yield_once(100)
    assert kws == [{}]


async def test_redline_alert_multi_scans_home_and_notifies_with_eid(monkeypatch, multi):
    monkeypatch.setenv("ARGUS_ENABLED", "0")   # Argus 关着时走原来的 30 天提醒（开着由 Argus 接手）
    """红线体检后台循环不带企业号：多租户体检中央自家那家、提醒带它；没配自家企业 → 不体检不提醒。"""
    from poc_pharma.shared import ops_notify
    from poc_pharma.shared import redline_health as rh
    scanned, kws = [], []
    r = _Redis()

    async def _redis():
        async def _exists(k):
            return 0
        r.exists = _exists   # type: ignore[attr-defined]
        return r

    async def _scan(eid=None):
        scanned.append(eid)
        return {"status": "pending", "pending": ["X"], "mismatch": []}

    async def _notify(text, *a, **kw):
        kws.append(kw)
        return True

    async def _no_review():
        return ""

    monkeypatch.setattr(rh, "_redis", _redis)
    monkeypatch.setattr(rh, "scan", _scan)
    monkeypatch.setattr(rh, "_review_overdue_sentence", _no_review)
    monkeypatch.setattr(ops_notify, "notify_oncall", _notify)
    assert await rh.alert_if_needed() is True
    assert scanned == [1] and kws == [{"eid": 1}]
    monkeypatch.delenv("CENTRAL_HOME_ENTERPRISE_ID")
    r.kv.clear()
    assert await rh.alert_if_needed() is False and scanned == [1]


# ══ ⑤ 中央自家企业放行 ═══════════════════════════════════════════════════

def _no_stepup_db(monkeypatch):
    from poc_pharma.shared import stepup

    async def _mode(user):
        return "password"

    monkeypatch.setattr(stepup, "mode_for", _mode)


async def test_deny_helper_home_allowed_hosted_denied(multi):
    from poc_pharma import dashboard_api as d
    await d._deny_on_multi_tenant("飞书接入", BOSS1)
    await d._deny_shared_scope_write("concierge_kb", BOSS1)
    for call in (lambda: d._deny_on_multi_tenant("飞书接入", BOSS7),
                 lambda: d._deny_on_multi_tenant("红线名单的移除"),     # 不传 user = 对所有企业生效的面
                 lambda: d._deny_shared_scope_write("concierge_kb", BOSS7)):
        with pytest.raises(HTTPException) as ei:
            await call()
        assert ei.value.status_code == 403
    await d._deny_shared_scope_write("internal:7", BOSS7)          # 本企业内部库不受影响


async def test_deny_helper_no_home_config_denies_everyone(monkeypatch, multi):
    from poc_pharma import dashboard_api as d
    monkeypatch.delenv("CENTRAL_HOME_ENTERPRISE_ID")
    with pytest.raises(HTTPException) as ei:
        await d._deny_on_multi_tenant("飞书接入", BOSS1)
    assert ei.value.status_code == 403


async def test_deny_helper_single_tenant_unchanged(single):
    from poc_pharma import dashboard_api as d
    await d._deny_on_multi_tenant("飞书接入", BOSS7)
    await d._deny_on_multi_tenant("红线名单的移除")
    await d._deny_shared_scope_write("concierge_kb", BOSS7)


async def test_home_enterprise_reaches_feishu_ledger_diag_endpoints(monkeypatch, multi):
    """中央自家老板：飞书配置助手 / 拉群 / 换凭证（过了拒绝闸、停在再验身）/ 一键建台账 / 诊断包（过了拒绝闸、
    停在勾选同意）都能进；托管企业照旧 403。"""
    from poc_pharma import dashboard_api as d
    from poc_pharma.feishu import team_chat
    from poc_pharma.shared import constant_agent, feishu_provision, onboarding
    _no_stepup_db(monkeypatch)

    async def _empty():
        return {}

    async def _status():
        return {"configured": True, "live": True, "why": "", "role_status": {}}

    async def _tc():
        return "oc_team"

    async def _dispatch(kind, payload):
        return {"ok": True, "result": {"ok": True, "chat_id": "oc_team"}}

    async def _seed():
        return {"ok": True, "created": ["报价表"], "failed": []}

    monkeypatch.setattr(feishu_provision, "all_configured", _empty)
    monkeypatch.setattr(feishu_provision, "unified_status", _status)
    monkeypatch.setattr(feishu_provision, "app_specs", lambda: [])
    monkeypatch.setattr(feishu_provision, "webhook_url", lambda: "https://central.example/feishu")
    monkeypatch.setattr(team_chat, "team_chat_id", _tc)
    monkeypatch.setattr(constant_agent, "dispatch", _dispatch)
    monkeypatch.setattr(onboarding, "seed_ledgers", _seed)

    info = await d.feishu_setup_info(user=BOSS1)
    assert info["feishu_ok"] is True and info["team_chat_id"] == "oc_team"
    assert (await d.feishu_team_chat(user=BOSS1))["ok"] is True
    assert (await d.ledgers_seed_all(user=BOSS1))["created"] == ["报价表"]
    with pytest.raises(HTTPException) as e1:
        await d.feishu_save_credentials(d.FeishuCredentialsBody(items=[]), user=BOSS1)
    assert e1.value.status_code == 428                     # 过了多租户闸 → 换凭证照样要再验身
    with pytest.raises(HTTPException) as e2:
        await d.diag_bundle_upload(d.DiagUploadBody(consent=False), user=BOSS1)
    assert e2.value.status_code == 400                     # 过了多租户闸 → 停在「请先勾选同意」
    for call in (lambda: d.feishu_setup_info(user=BOSS7),
                 lambda: d.feishu_team_chat(user=BOSS7),
                 lambda: d.feishu_save_credentials(d.FeishuCredentialsBody(items=[]), user=BOSS7),
                 lambda: d.ledgers_seed_all(user=BOSS7),
                 lambda: d.diag_bundle_download(user=BOSS7),
                 lambda: d.diag_bundle_upload(d.DiagUploadBody(consent=True), user=BOSS7)):
        with pytest.raises(HTTPException) as ei:
            await call()
        assert ei.value.status_code == 403


async def test_redline_global_list_still_denied_for_home(multi):
    """红线名单对所有托管企业一起生效 → 中央自家在网页端也照旧拒（没在本批放开）。"""
    from poc_pharma import dashboard_api as d
    with pytest.raises(HTTPException) as ei:
        await d.redline_remove(term="精神类", user=BOSS1)
    assert ei.value.status_code == 403


async def test_kb_wizard_confirm_home_publishes_public_docs(monkeypatch, multi):
    """建库向导：中央自家企业的「对外公开」资料照常进公网客服库，「对内」落自家内部库
    （托管企业照旧拒对外——那条由 test_v1112_tenant_notify_isolation 锁着）。"""
    from poc_pharma import dashboard_api as d
    from poc_pharma.db import db_client
    from poc_pharma.shared import (
        kb_intake_status,
        kb_wizard,
        knowledge_base,
        rx_scrub,
        soul_builder,
    )

    class _C:
        async def fetchrow(self, sql, *a):
            return {"status": "pending", "enterprise_id": 1}

        async def execute(self, sql, *a):
            return "UPDATE 1"

    @contextlib.asynccontextmanager
    async def _gcx(*a, **k):
        yield _C()

    async def _load(conn, job_id):
        return [{"name": "外.pdf", "scope": "对外公开", "text": "公开", "faqs": []},
                {"name": "内.pdf", "scope": "对内", "text": "内部", "faqs": []}]

    targets: list[str] = []

    async def _ingest(target, name, text, **kw):
        targets.append(target)
        return {"chunks": 1}

    async def _same(t):
        return t

    async def _rec(*a, **k):
        return None

    monkeypatch.setattr(db_client, "get_connection", _gcx)
    monkeypatch.setattr(kb_wizard, "_load", _load)
    monkeypatch.setattr(knowledge_base, "ingest_document_whole", _ingest)
    monkeypatch.setattr(rx_scrub, "scrub_text", _same)
    monkeypatch.setattr(kb_intake_status, "record", _rec)
    monkeypatch.setattr(soul_builder, "fire_and_forget", lambda *a, **k: None)
    r = await d.kb_wizard_confirm(5, d.KbWizardConfirmBody(), user=BOSS1)
    assert targets == ["concierge_kb", "internal:1"] and r["ingested"] == 2 and "rejected" not in r


def test_listed_endpoints_pass_user_to_deny_helpers():
    """锁：本批放开的端点都把 user 交给拒绝闸（漏传 = 中央自家又被一并拒）；红线三处照旧不传。"""
    from poc_pharma import dashboard_api as d
    for fn, needle in ((d.diag_bundle_download, '_deny_on_multi_tenant("诊断包", user)'),
                       (d.diag_bundle_upload, '_deny_on_multi_tenant("诊断包", user)'),
                       (d.feishu_setup_info, '_deny_on_multi_tenant("飞书接入", user)'),
                       (d.feishu_team_chat, '_deny_on_multi_tenant("飞书接入", user)'),
                       (d.feishu_save_credentials, '_deny_on_multi_tenant("飞书接入", user)'),
                       (d.ledgers_seed_all, '_deny_on_multi_tenant("飞书台账", user)'),
                       (d.kb_upload, "_deny_shared_scope_write(sc, user)"),
                       (d.kb_restore_source, "_deny_shared_scope_write(sc, user)"),
                       (d.kb_topic_page_action, "_deny_shared_scope_write(sc, user)"),
                       (d.kb_delete_source, "_deny_shared_scope_write(sc, user)"),
                       (d.kb_set_sensitivity, "_deny_shared_scope_write(sc, user)"),
                       (d.kb_clear_scope, "_deny_shared_scope_write(sc, user)")):
        assert needle in inspect.getsource(fn), fn.__name__
    for fn in (d.redline_remove, d.redline_set_level, d.redline_mark_reviewed):
        src = inspect.getsource(fn)
        assert "_deny_on_multi_tenant(" in src and ", user)" not in src.split("_deny_on_multi_tenant(")[1][:40]
