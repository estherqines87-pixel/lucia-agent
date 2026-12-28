"""组织架构：额度。

锁（第 14 节 测试清单逐条 + 任务要求）：
- 三保险 DDL（迁移 0033 / schema.sql / 代码自愈）；
- 每个额度项都有真实落点（登记表 ↔ 调用点对拍）；预留项（批量触达人数）任何业务文件都没接；
- 有效额度来源顺序（老板不限 > 个人 > 角色 > 没有）；下发值按授予人此刻的额度动态收紧（授予人被调低 / 停用立刻生效）；
- **没设额度 = 现有行为逐字段相同**（空表 + FF_ORG_POLICY=0 两种）：金额线 5 万走老板、经理改价一律审批、报价照出、点咖啡照旧；
- 超额建单、单子任务句不带出厂价；续办那轮核销放行一次；
- 客情单笔超不过 COFFEE_MAX_CNY；毛利闸 / 受管制品类 / 出厂价可见性不受任何额度影响（额度再大也越不过）；
- ③b 额度内免审批：只认金额线、任何关键词句永不免、按企业开关默认关、放行也落一张 CONSUMED 单且 decided_by 写额度来源；
- power 接上后：逐级审批里额度够的那一级能终审、不够的只能同意并上送；额度变了在途单当场重算；
- 价格页经理写操作：额度内直办仍要再验身、超了按链路建单；
- 措辞修正两处（上级批 / 驳的回执写名字；按上级走的改价单写「审批通过后」·只老板批的逐字不变）；
- 额度设置接口只老板 + 再验身、校验、多租户隔离；三语；前端接线。
"""
from __future__ import annotations

import asyncio
import copy
import inspect
import json
import math
import pathlib
import re
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from poc_pharma import dashboard_api as d
from poc_pharma import price_api, quota_api
from poc_pharma.agents.client.capabilities import coffee_order as co
from poc_pharma.agents.client.capabilities import price_admin as pad
from poc_pharma.agents.client.capabilities import price_agreements as pag
from poc_pharma.agents.sales.capabilities import contract_gen, quotation_gen
from poc_pharma.shared import approval_gate as ag
from poc_pharma.shared import operator_context as oc
from poc_pharma.shared import org, org_route, rbac
from poc_pharma.shared import price_page_approval as ppa
from poc_pharma.shared import quota_gate as qg
from poc_pharma.shared import quota_items as qi
from poc_pharma.shared import quota_policy as qp
from poc_pharma.shared import risk_control as rc
from poc_pharma.shared.kb_tool import current_chat_id
from poc_pharma.tests.unit import _quota_fakedb as qfk

ROOT = pathlib.Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"
SRC = ROOT / "frontend" / "src"
BOSS = {"user_id": 1, "account": "13900000001", "role": "boss", "enterprise_id": 1, "name": "老王"}
CHEN = {"user_id": 2, "account": "chen@corp.com", "role": "manager", "enterprise_id": 1, "name": "陈立"}
LI = {"user_id": 3, "account": "13800000003", "role": "sales", "enterprise_id": 1, "name": "李伟"}
OTHER_BOSS = {"user_id": 9, "account": "18600000099", "role": "boss", "enterprise_id": 2, "name": "别家老板"}
ROLE_OF = {"web:1": "boss", "web:2": "manager", "web:3": "sales", "web:4": "sales", "web:6": "sales",
           "web:8": "manager", "web:9": "boss", "web:10": "manager", "web:11": "sales"}


@pytest.fixture
def world(monkeypatch):
    """老王(1·老板) ← 陈立(2·经理) ← 李伟(3) ← 王芳(4)；陈立 ← 刘洋(6)；老王 ← 孙磊(8)；赵强(5) 停用；
    别家企业：别家老板(9) ← 别家经理(10) ← 别家员工(11)。组织架构要 _build 才有（默认没有 = 只老板批）。"""
    db, sink, _r = qfk.install(monkeypatch)
    db.add_user(1, 1, "13900000001", "老王", role="boss", open_id="ou_boss")
    db.add_user(2, 1, "chen@corp.com", "陈立", role="manager", open_id="ou_chen")
    db.add_user(3, 1, "13800000003", "李伟", open_id="ou_li", wecom="li")
    db.add_user(4, 1, "13800000004", "王芳", open_id="ou_wang")
    db.add_user(5, 1, "13800000005", "赵强", status="disabled")
    db.add_user(6, 1, "13800000006", "刘洋", open_id="ou_liu")
    db.add_user(8, 1, "13800000008", "孙磊", role="manager")
    db.add_user(9, 2, "18600000099", "别家老板", role="boss")
    db.add_user(10, 2, "18600000010", "别家经理", role="manager")
    db.add_user(11, 2, "18600000011", "别家员工")
    monkeypatch.setattr(rbac, "role_of", lambda k: ROLE_OF.get(k, "default"))
    monkeypatch.setattr(rbac, "name_of", lambda k: "")
    yield db, sink
    for c in (qp._CACHE, qp._USERS, qp._IDS, org._CACHE):
        c.clear()
    qp._VER.update(ver=None, checked=0.0, loaded=0.0)
    org._VER.update(ver=None, checked=0.0, loaded=0.0)


async def _build(db) -> dict[int, int]:
    pid = {}
    for uid, eid in ((1, 1), (2, 1), (3, 1), (4, 1), (5, 1), (6, 1), (8, 1), (9, 2), (10, 2), (11, 2)):
        pid[uid] = (await org.save_person(eid, 1, {}, user_id=uid))["person_id"]
    for who, mgr in ((2, 1), (3, 2), (4, 3), (6, 2), (8, 1)):
        await org.save_person(1, 1, {"manager_person_id": pid[mgr]}, person_id=pid[who])
    for who, mgr in ((10, 9), (11, 10)):
        await org.save_person(2, 9, {"manager_person_id": pid[mgr]}, person_id=pid[who])
    return pid


def _as(uid: int | None) -> None:
    oc.current_operator.set("")
    oc.current_web_uid.set("" if uid is None else str(uid))


async def _q(eid: int, subject: str, item: str, v: Any) -> None:
    await qp.set_limit(eid, subject, item, v, by_uid=1)


async def _decide(user, t, action, step=None):
    return await d.approvals_decide(d.ApprovalDecideBody(ticket=t, action=action, step=step), user=dict(user))


# ── 三保险 / 登记表 / 永不下放（源码锁）──────────────────────────────────────────────────────
def _norm(sql: str) -> str:
    s = re.sub(r"\s+", " ", sql).strip().rstrip(";").strip()
    return re.sub(r"\s*\)", ")", re.sub(r"\(\s*", "(", s))


def test_登记表与调用点对拍_每一项都有真实落点_预留项没接():
    assert set(qi.WIRED) == {"deal_amount", "discount_pct", "price_change_pct", "gift_spend"}
    assert qi.RESERVED == ("outreach_size",) and set(qi.ITEMS) == set(qi.WIRED) | set(qi.RESERVED)
    assert set(qi.SITES) == set(qi.WIRED)
    for item, sites in qi.SITES.items():
        for rel, mark in sites:
            assert mark in (PKG / rel).read_text(encoding="utf-8"), (item, rel, mark)
    pat = re.compile(r'(?:tool_check|doc_gate)\("(\w+)"|"item": "(\w+)"')
    used: set[str] = set()
    for f in PKG.rglob("*.py"):
        if "tests" in f.parts or f.name == "quota_items.py":
            continue
        src = f.read_text(encoding="utf-8")
        assert "outreach_size" not in src, f"预留项不许接：{f}"
        if "quota_gate" in src or "quota_policy" in src:
            used |= {m.group(1) or m.group(2) for m in pat.finditer(src)}
    assert used == set(qi.WIRED), used
    # 自办额度 = 审批额度：逐级审批的 power 用的就是同一个 effective
    assert "quota_policy.effective(int(approver_uid), item" in inspect.getsource(org_route.power)


def test_永不下放_红线与价格红线文件一行额度都不读():
    marks = ("quota_policy", "quota_gate", "quota_items")
    for rel in qi.NEVER_FILES:
        src = (PKG / rel).read_text(encoding="utf-8")
        assert not any(m in src for m in marks), rel
    for fn in (rbac.sees_factory_price, rbac.can_use):
        assert not any(m in inspect.getsource(fn) for m in marks)


# ── 有效额度 / 一次判定 ───────────────────────────────────────────────────────────────────
async def test_有效额度来源顺序_下发按授予人此刻额度动态收紧(world, monkeypatch):
    db, _ = world
    assert qp.effective(3, "deal_amount", eid=1) is None                                    # 没设
    await _q(1, "role:sales", "deal_amount", 10000)
    assert qp.effective(3, "deal_amount", eid=1) == 10000 and qp.detail(3, "deal_amount", eid=1)["source"] == "role"
    await _q(1, "user:3", "deal_amount", 30000)
    assert qp.effective(3, "deal_amount", eid=1) == 30000 and qp.detail(3, "deal_amount", eid=1)["source"] == "user"
    await _q(1, "user:3", "deal_amount", 5000)                                               # 个人优先（可比角色低）
    assert qp.effective(3, "deal_amount", eid=1) == 5000
    assert qp.effective(1, "deal_amount", eid=1) == math.inf                                 # 老板不限
    assert qp.effective(2, "deal_amount", eid=1) is None                                     # 经理角色没设
    assert qp.effective(3, "deal_amount", "dash:1:3:x", eid=1) == 5000                      # 破例那层 才读
    # 下发（入口在·判定已就绪）：granted_by=陈立 → min(设的数, 陈立此刻的额度)；陈立没额度 = 0
    # 下发只在对象此刻仍在授予人手下时算数 → 先建组织架构（王芳 ← 李伟 ← 陈立）
    await _build(db)
    db.quota[(1, "user:4", "discount_pct")] = {"limit_value": Decimal("15"), "granted_by_uid": 2, "updated_by": ""}
    await qp.refresh()
    assert qp.effective(4, "discount_pct", eid=1) == 0
    await _q(1, "user:2", "discount_pct", 20)
    assert qp.effective(4, "discount_pct", eid=1) == 15
    await _q(1, "user:2", "discount_pct", 8)                                                 # 授予人被调低 → 立刻收紧
    assert qp.effective(4, "discount_pct", eid=1) == 8 and qp.detail(4, "discount_pct", eid=1)["source"] == "granted"
    db.users[2]["status"] = "disabled"
    await qp.refresh()
    assert qp.effective(4, "discount_pct", eid=1) == 0 and qp.effective(2, "discount_pct", eid=1) is None
    # 客情单笔只能比硬顶更低（库里就算写了更大的数也越不过）
    await _q(1, "role:sales", "gift_spend", 80)
    assert qp.effective(3, "gift_spend", eid=1) == 80
    db.quota[(1, "role:sales", "gift_spend")]["limit_value"] = Decimal("500")
    await qp.refresh()
    assert qp.effective(3, "gift_spend", eid=1) == qi.gift_cap() == 100
    # 别家企业 / 停用的人 / 总闸关
    assert qp.effective(10, "deal_amount", eid=1) is None and qp.effective(3, "deal_amount", eid=2) is None
    assert qp.effective(5, "deal_amount", eid=1) is None
    monkeypatch.setenv("FF_ORG_POLICY", "0")
    assert qp.effective(3, "deal_amount", eid=1) is None and not qp.active(1)


async def test_check_不适用_放行_需要审批带measure(world):
    _as(3)
    assert qp.check("deal_amount", 1000)["status"] == qp.NA                                 # 一行额度都没有
    await _q(1, "user:3", "deal_amount", 10000)
    r = qp.check("deal_amount", 8000)
    assert r["status"] == qp.PASS and r["limit"] == 10000 and r["source"] == "user"
    r = qp.check("deal_amount", 12000)
    assert r["status"] == qp.OVER and r["measure"] == {"item": "deal_amount", "value": 12000.0}
    _as(4)
    assert qp.check("deal_amount", 12000)["status"] == qp.NA                                # 王芳没设
    _as(1)
    assert qp.check("deal_amount", 10 ** 9)["status"] == qp.PASS                            # 老板不限
    _as(None)
    assert qp.check("deal_amount", 12000)["status"] == qp.NA                                # 系统调用
    _as(3)
    assert qp.check("outreach_size", 1)["status"] == qp.NA and qp.check("deal_amount", "x")["status"] == qp.NA
    oc.current_operator.set("ou_li")                                                         # 飞书身份按绑定认回账号（本地账号表）
    oc.current_web_uid.set("")
    assert qp.check("deal_amount", 12000)["status"] == qp.OVER
    oc.current_operator.set("ou_nobody")
    assert qp.check("deal_amount", 12000)["status"] == qp.NA                                # 认不出账号 = 不适用


# ── 没设额度 = 现状逐字段相同 ──────────────────────────────────────────────────────────────
@pytest.fixture
def price(world, monkeypatch):
    sub = AsyncMock(return_value=42)
    monkeypatch.setattr(ag, "submit", sub)
    base = {"wholesale_price": 100.0, "retail_price": 150.0, "vip_price": 90.0, "factory_price": 60.0}
    monkeypatch.setattr(pad.pa, "current_normal_price", AsyncMock(side_effect=lambda *a, **k: dict(base)))
    added = AsyncMock(return_value={"ok": True, "row": {"agreement_id": 9, "price_id": 7}})
    for fn in ("add_agreement", "add_price"):
        monkeypatch.setattr(pad.pa, fn, added)
    monkeypatch.setattr(pad.pa, "mark_vip", AsyncMock(return_value=True))
    monkeypatch.setattr(pad.pa, "agreement_warnings", AsyncMock(return_value=[]))
    monkeypatch.setattr(pad.pa, "change_warnings", AsyncMock(return_value=[]))
    monkeypatch.setattr(pad.pa, "clear_price_tiers", AsyncMock(return_value=0))
    monkeypatch.setattr(pad.pa, "set_price_tier", AsyncMock(return_value={"ok": True}))
    prod = ({"product_id": "P1", "product_name": "维C片", "category": "保健品"}, "")
    cust = ({"customer_id": "C1", "customer_name": "张三药店", "is_vip": True}, "")
    for mod in (pad, pag):
        monkeypatch.setattr(mod, "_resolve_product", AsyncMock(return_value=prod))
        monkeypatch.setattr(mod, "_resolve_customer", AsyncMock(return_value=cust))
        monkeypatch.setattr(mod, "_rx_blocked", AsyncMock(return_value=False))
    monkeypatch.setattr(pad, "_rx_name_blocked", AsyncMock(return_value=False))
    monkeypatch.setattr(pad, "_emit", AsyncMock())
    tok = current_chat_id.set("dash:1:3:p")     # 同步夹具里设的会话号会漏到后面的用例 → 用完复位
    _as(3)
    yield sub, added
    current_chat_id.reset(tok)


LEGACY_PRICE_REPLY = "改价须经老板审批，已提交审批单 #42；老板批准后我会自动继续办，不用再发一遍。"


async def test_没设额度_现状逐字段相同_空表与总闸关(world, price, monkeypatch, tmp_path):
    db, _ = world
    sub, added = price
    for state in ("空表", "有额度但总闸关"):
        if state != "空表":
            await _q(1, "user:3", "discount_pct", 50)
            await _q(1, "user:3", "price_change_pct", 50)
            await _q(1, "user:3", "deal_amount", 1)
            await _q(1, "user:3", "gift_spend", 1)
            monkeypatch.setenv("FF_ORG_POLICY", "0")
        sub.reset_mock()
        added.reset_mock()
        r = await pad.set_agreement_price("C1", "P1", 95)
        assert r == {"status": "pending_approval", "ticket": 42, "reply": LEGACY_PRICE_REPLY}, state
        assert sub.await_args.args[1:] == ("client", sub.await_args.args[2], "改价须经老板审批")
        assert sub.await_args.kwargs == {}, "没设额度时 submit 的调用与原来一字不差（不带 measure）"
        added.assert_not_awaited()
        r = await pad.set_product_price("P1", wholesale_price=101)
        assert r["reply"] == LEGACY_PRICE_REPLY and sub.await_args.kwargs == {}
        # 点咖啡：照旧（演示下单）
        r = await co.coffee_call("create_order", {"amount": 60}, confirm=True)
        assert r.get("mode") == "mock" and "error" not in r
        # 额度内免审批：照旧拦
        task = "给华康连锁签一份 8 万的采购合同"
        _b, reason = rc.risk_check(task)
        assert await qg.autopass_amount_line("dash:1:3:z", task, reason, agent="sales") is None
        # 报价：照出（不进额度闸）
        assert await qg.doc_gate("deal_amount", 30000.0, doc_label="报价单", customer_id="C1",
                                 customer_name="张三药店", names=["维C片"]) is None


# ── 报价 / 合同：超额建单、任务句不带出厂价、续办核销放行一次 ─────────────────────────────────────
@pytest.fixture
def quote(world, monkeypatch, tmp_path):
    monkeypatch.setattr(quotation_gen, "fetch_customer_by_id",
                        AsyncMock(return_value={"customer_id": "C1", "customer_name": "张三药店", "tier": "A"}))

    async def _prod(pid: str, *a: Any, **k: Any) -> dict:
        return {"product_id": pid, "product_name": f"品{pid}", "spec": "盒"}

    async def _price(pid: str, cid: Any = None) -> dict:
        if pid == "P9":                                       # 受管制品类：价格红线在查价那一层就是 None 价
            return {"product_id": pid, "is_prescription": True, "applicable_price": None}
        if pid == "PL":                                       # 低于出厂价
            return {"product_id": pid, "applicable_price": 50.0, "factory_price": 60.0}
        return {"product_id": pid, "applicable_price": 10000.0, "factory_price": 7777.77}

    async def _line(product: dict, info: dict, qty: int, cid: Any) -> dict:
        return {"unit_price": info["applicable_price"], "unit": "", "tier_note": "", "notes": []}
    for mod in (quotation_gen, contract_gen):
        monkeypatch.setattr(mod, "fetch_product_by_id", _prod)
        monkeypatch.setattr(mod, "lookup_price", _price)
        monkeypatch.setattr(mod, "resolve_line", _line)
        monkeypatch.setattr(mod, "company_display_name", AsyncMock(return_value="X公司"))
    pdf = MagicMock()
    monkeypatch.setattr(quotation_gen, "generate_quotation_pdf", lambda data, path: pdf(data, path))
    monkeypatch.setattr(contract_gen, "generate_contract_docx", lambda data, path: pdf(data, path))
    from poc_pharma.agents.sales.capabilities import contract_to_bitable, quotation_to_bitable
    from poc_pharma.db import db_client
    monkeypatch.setattr(quotation_to_bitable, "record_quotation_to_bitable", AsyncMock())
    monkeypatch.setattr(contract_to_bitable, "record_contract_to_bitable", AsyncMock())
    monkeypatch.setattr(db_client, "resolve_customer_ref",
                        AsyncMock(return_value=({"customer_id": "C1", "customer_name": "张三药店"}, "")))
    tok = current_chat_id.set("dash:1:4:q")     # 同步夹具里设的会话号会漏到后面的用例 → 用完复位
    _as(4)
    yield pdf, tmp_path
    current_chat_id.reset(tok)


async def test_报价超单笔成交额度_不出单建单_任务句不带出厂价_续办核销放行一次(world, quote):
    db, _ = world
    pdf, out = quote
    await _q(1, "user:4", "deal_amount", 10000)
    r = await quotation_gen.generate_quotation("C1", ["P1", "P9"], [3, 1], output_dir=out)
    assert r["status"] == "needs_approval" and "pdf_path" not in r and r["quota"]["limit"] == 10000
    pdf.assert_not_called()
    t = r["ticket"]
    row = db.tickets[t]
    assert row["task_text"] == "【报价单审批】给客户 C1（张三药店）出报价单：品P1，合计 ¥30,000（超出单笔成交额度）"
    assert "7777" not in row["task_text"] and "7,777" not in row["task_text"], "任务句不带出厂价"
    assert "品P9" not in row["task_text"], "受管制品类在价格红线那一层已 None 价·进不到额度闸"
    assert row["reason"] == "报价单金额超出单笔成交额度，须经审批" and row["route_mode"] == "legacy"
    assert "超出你的单笔成交额度（¥10,000）" in r["reply"] and "老板批准后我会自动继续办" in r["reply"]
    # 老板批了（库里硬状态）→ 续办那一轮核销放行一次
    db.tickets[t].update(status="APPROVED", decided_at=datetime.now(UTC))
    r2 = await quotation_gen.generate_quotation("C1", ["P1", "P9"], [3, 1], output_dir=out)
    assert "pdf_path" in r2 and pdf.call_count == 1 and db.tickets[t]["status"] == "CONSUMED"
    assert r2["rx_excluded"] == ["品P9"]
    r3 = await quotation_gen.generate_quotation("C1", ["P1", "P9"], [3, 1], output_dir=out)  # 只放一次
    assert r3["status"] == "needs_approval" and r3["ticket"] != t and pdf.call_count == 1
    # 额度内照出单；合同同一套
    r4 = await quotation_gen.generate_quotation("C1", ["P1"], [1], output_dir=out)
    assert "pdf_path" in r4 and pdf.call_count == 2
    r5 = await contract_gen.generate_contract("C1", ["P1"], [2], output_dir=out)
    assert r5["status"] == "needs_approval" and db.tickets[r5["ticket"]]["task_text"].startswith("【合同审批】给客户 C1（张三药店）出合同：品P1，合计 ¥20,000")


async def test_额度再大也越不过_毛利闸_受管制品类_出厂价可见(world, quote, monkeypatch):
    db, _ = world
    pdf, out = quote
    await _build(db)
    for item, v in (("deal_amount", 9_999_999_999), ("discount_pct", 100), ("price_change_pct", 100)):
        await _q(1, "user:4", item, v)
        await _q(1, "user:3", item, v)
        await _q(1, "user:2", item, v)
    current_chat_id.set("dash:1:4:q")
    _as(4)
    # 毛利闸：低于出厂价 → 照样不出单；单子是红线类 → 只老板批（不按上级走、谁的额度都覆盖不了）
    r = await quotation_gen.generate_quotation("C1", ["PL"], [1], output_dir=out)
    assert r["status"] == "needs_approval" and r["margin_issues"][0]["label"] == "成交价低于出厂价"
    t = r["ticket"]
    assert db.tickets[t]["route_mode"] == "legacy" and db.steps_of(t) == []
    snap = org._CACHE[1]
    for m in ({"item": "margin_redline"}, {"item": "below_factory", "value": 1}, {"item": "factory_price", "value": 1},
              {"item": "rx_price", "value": 1}, None):
        assert org_route.power(snap, 2, m) is None and not org_route.covers(snap, 2, m)
    # 受管制品类：额度再大也是 0 价、不进报价单
    r = await quotation_gen.generate_quotation("C1", ["P9"], [1], output_dir=out)
    assert r["rx_excluded"] == ["品P9"] and r["items_count"] == 0 and r["total_amount"] == 0
    # 出厂价（底价）可见性只按角色：销售有再大的额度也看不到
    assert rbac.sees_factory_price() is False


async def test_额度再大也越不过_改价改到低于出厂价或改出厂价本身(world, price):
    sub, added = price
    for item in ("discount_pct", "price_change_pct"):
        await _q(1, "user:3", item, 100)
    r = await pad.set_agreement_price("C1", "P1", 50)
    assert r["status"] == "pending_approval" and sub.await_args.kwargs == {}
    added.assert_not_awaited()
    r = await pad.set_product_price("P1", factory_price=55)                                 # 改出厂价本身 = 动红线
    assert r["status"] == "pending_approval" and sub.await_args.kwargs == {}


# ── 改价类工具：额度内直办 / 超了建单带 measure ───────────────────────────────────────────────
async def test_改价工具_老板给了额度且在额度内直办_超了建单带measure(world, price, monkeypatch):
    sub, added = price
    await _q(1, "user:3", "discount_pct", 10)
    await _q(1, "user:3", "price_change_pct", 10)
    r = await pad.set_agreement_price("C1", "P1", 95)                                       # 让价 5%
    assert r["status"] == "ok" and added.await_count == 1 and not sub.await_count
    r = await pad.set_agreement_price("C1", "P1", 80)                                       # 让价 20%
    assert r["status"] == "pending_approval" and r["quota"] == {"item": "discount_pct", "value": 20.0, "limit": 10.0}
    assert sub.await_args.kwargs == {"measure": {"item": "discount_pct", "value": 20.0}}
    assert sub.await_args.args[3] == "让价超出额度，须经审批"
    assert "超出你的额度（10%）" in r["reply"] and "老板批准后我会自动继续办" in r["reply"]
    assert "60" not in r["reply"], "回话里不出现出厂价"
    r = await pad.set_product_price("P1", wholesale_price=105)                              # 改正常价 5%
    assert r["status"] == "ok"
    r = await pad.set_product_price("P1", wholesale_price=130, retail_price=150)            # 30%
    assert r["status"] == "pending_approval"
    assert sub.await_args.kwargs == {"measure": {"item": "price_change_pct", "value": 30.0}}
    r = await pad.set_product_price("P1", kind="promo", wholesale_price=92,                 # 活动价 = 让价 8%
                                    effective_to=(date.today() + timedelta(days=9)).isoformat())
    assert r["status"] == "ok"
    r = await pad.set_promo_by_discount("P1", 5, effective_to=(date.today() + timedelta(days=9)).isoformat())
    assert r["status"] == "ok"
    r = await pad.set_promo_by_discount("P1", 50, effective_to=(date.today() + timedelta(days=9)).isoformat())
    assert r["status"] == "pending_approval" and sub.await_args.kwargs == {}                # 换算后低于出厂价 → 不接额度
    r = await pad.set_price_tiers("P1", "wholesale", [{"min_qty": 100, "price": 95}])       # 最低一档让价 5%
    assert r["status"] == "ok"
    r = await pad.set_price_tiers("P1", "wholesale", [{"min_qty": 100, "price": 85}])       # 15%
    assert r["status"] == "pending_approval" and sub.await_args.kwargs["measure"]["item"] == "discount_pct"
    # 续签（同价 95 → 让价 5%）
    monkeypatch.setattr(pag, "_find_agreement", AsyncMock(return_value=(
        {"agreement_id": 5, "agreed_price": 95.0, "valid_until": date.today() + timedelta(days=5)}, False)))
    monkeypatch.setattr(pag, "_resolve_eid", AsyncMock(return_value=1))
    monkeypatch.setattr(pag.pa, "add_agreement", added)
    r = await pag.renew_agreement("C1", "P1", (date.today() + timedelta(days=200)).isoformat())
    assert r["status"] == "ok"
    # 没有可比数字的操作（上下架 / 取消价格 / 计价单位）不接额度：照旧建单
    monkeypatch.setattr(pad.pa, "set_product_status", added)
    r = await pad.set_product_status("P1", "off_shelf")
    assert r["status"] == "pending_approval" and sub.await_args.kwargs == {}


async def test_品类活动按折扣才接额度_任何一品换算后低于出厂价不接(world, price, monkeypatch):
    sub, added = price
    await _q(1, "user:3", "discount_pct", 10)
    monkeypatch.setattr(pad, "_resolve_category", AsyncMock(return_value=("保健品", "")))
    monkeypatch.setattr(pad.pa, "products_in_category", AsyncMock(return_value=[
        {"product_id": "P1", "product_name": "维C片", "status": "on_sale"},
        {"product_id": "P2", "product_name": "钙片", "status": "on_sale"}]))
    from poc_pharma.shared import rx_categories
    monkeypatch.setattr(rx_categories, "refresh_extra", AsyncMock())
    monkeypatch.setattr(rx_categories, "sensitive_categories", lambda: frozenset())
    end = (date.today() + timedelta(days=9)).isoformat()
    r = await pad.set_category_promo("保健品", discount_pct=5, effective_to=end)
    assert r["status"] == "ok" and not sub.await_count
    r = await pad.set_category_promo("保健品", discount_pct=20, effective_to=end)
    assert r["status"] == "pending_approval" and sub.await_args.kwargs["measure"] == {"item": "discount_pct", "value": 20.0}
    r = await pad.set_category_promo("保健品", retail_price=99, effective_to=end)          # 统一零售价：没有可比的数
    assert r["status"] == "pending_approval" and sub.await_args.kwargs == {}


# ── 客情单笔 ─────────────────────────────────────────────────────────────────────────────
async def test_客情单笔额度只能更低_超不过硬顶_超了拦下不建单(world, monkeypatch):
    sub = AsyncMock(return_value=1)
    monkeypatch.setattr(ag, "submit", sub)
    _as(3)
    await _q(1, "user:3", "gift_spend", 50)
    r = await co.coffee_call("create_order", {"amount": 60}, confirm=True)
    assert "客情单笔额度（¥50）" in r["error"] and "找上级" in r["error"]
    r = await co.coffee_call("create_order", {"amount": 40}, confirm=True)
    assert r.get("mode") == "mock"
    r = await co.coffee_call("create_order", {"amount": 150}, confirm=True)                # 硬顶先拦（原话）
    assert "COFFEE_MAX_CNY" in r["error"]
    with pytest.raises(qp.QuotaError) as e:
        await _q(1, "user:3", "gift_spend", 500)
    assert e.value.message == "客情单笔不能超过系统上限（¥100）"
    _as(1)                                                                                  # 老板：额度不限，硬顶照样在
    assert "COFFEE_MAX_CNY" in (await co.coffee_call("create_order", {"amount": 150}, confirm=True))["error"]
    sub.assert_not_awaited()


# ── 价格页（经理）─────────────────────────────────────────────────────────────────────────
async def test_价格页经理_额度内直办仍要再验身_超了按链路建单(world, monkeypatch):
    MGR = {"user_id": 2, "role": "manager", "enterprise_id": 1, "account": "chen@corp.com", "name": "陈立"}
    store: dict[str, Any] = {}

    class _R:
        async def get(self, k: str) -> Any:
            return store.get(k)

        async def delete(self, k: str) -> int:
            return 1 if store.pop(k, None) is not None else 0

        async def set(self, k: str, v: Any, **kw: Any) -> None:
            store[k] = v

    async def _redis() -> _R:
        return _R()

    def _row(**kw: Any) -> dict:
        return {"row": 2, "action": "price", "product_id": "P1", "product_name": "维C片", "wholesale": 105.0,
                "retail": None, "vip": None, "factory": None, "effective_from": None, "effective_to": None,
                "sensitive": False, "warnings": [], **kw}

    def _put(*rows: dict) -> None:
        store[price_api._pv_key(1, "tk")] = json.dumps({"rows": list(rows), "filename": "十一月.xlsx"})
    monkeypatch.setattr(price_api, "_redis", _redis)
    monkeypatch.setattr(price_api, "_prices_for", AsyncMock(return_value={"P1": [
        {"product_id": "P1", "price_id": 1, "effective_from": date(2026, 1, 1), "effective_to": None,
         "voided_at": None, "factory_price": 60.0, "wholesale_price": 100.0, "retail_price": 150.0,
         "vip_price": 90.0}]}))
    done = AsyncMock(return_value={"batch_id": 5})
    monkeypatch.setattr(price_api, "do_import_commit", done)
    got: list[dict] = []

    async def _sub(user: dict, kind: str, payload: dict, summary: str, reason: str = "", **kw: Any) -> dict:
        got.append({"kind": kind, **kw})
        return ppa.pending_reply(42)
    monkeypatch.setattr(ppa, "submit", _sub)
    body = price_api.ImportCommitBody(batch_token="tk", ui=2)
    # 没设额度：照旧落单（不带 measure·不问再验身）
    _put(_row())
    res = await price_api.import_commit(body, user=dict(MGR))
    assert res["pending_approval"] and got[-1] == {"kind": "import_commit"} and not done.await_count
    await _q(1, "user:2", "price_change_pct", 10)
    _put(_row())
    with pytest.raises(HTTPException) as e:                                                 # 额度内：要先再验身
        await price_api.import_commit(body, user=dict(MGR))
    assert e.value.status_code == 428 and price_api._pv_key(1, "tk") in store, "428 之前不能把预览取走"
    res = await price_api.import_commit(body, user={**MGR, "reauth_at": time.time()})
    assert res == {"batch_id": 5} and done.await_count == 1 and len(got) == 1
    _put(_row(wholesale=130.0))                                                              # 30%：超了 → 建单带 measure
    res = await price_api.import_commit(body, user=dict(MGR))
    assert res["pending_approval"] and got[-1]["measure"] == {"item": "price_change_pct", "value": 30.0}
    _put(_row(), _row(row=3, action="new_product", product_id="N1"))                        # 有新产品：没有可比的数
    await price_api.import_commit(body, user={**MGR, "reauth_at": time.time()})
    assert got[-1] == {"kind": "import_commit"} and done.await_count == 1
    _put(_row(wholesale=55.0))                                                               # 低于出厂价：红线不接额度
    await price_api.import_commit(body, user={**MGR, "reauth_at": time.time()})
    assert got[-1] == {"kind": "import_commit"} and done.await_count == 1


# ── ③b 额度内免审批──────────────────────────────────────────────────────────────────
async def test_额度内免审批_只认金额线_关键词永不免_默认关_落CONSUMED单留痕(world, monkeypatch):
    db, _ = world
    chat = "dash:1:4:big"
    task = "给华康连锁签一份 8 万的采购合同"
    blocked, reason = rc.risk_check(task)
    assert blocked and qg.AUTOPASS_MARK in reason and qg.amount_line_only(task, reason) == 80000
    kw_task = "给华康连锁特批一份 8 万的采购合同"
    _b, kw_reason = rc.risk_check(kw_task)
    assert qg.amount_line_only(kw_task, kw_reason) is None                                    # 关键词句永不免
    assert qg.amount_line_only(kw_task, reason) is None                                       # 原因对得上也不行：句子里有关键词
    from poc_pharma.shared import judge_slots
    assert qg.amount_line_only(task, judge_slots._RISK_REASON) is None                        # 智能判断复核的原因不算
    en = "Please sign a contract for RMB 80,000 with ABC"
    _b, en_reason = rc.risk_check(en)
    assert qg.amount_line_only(en, en_reason) == 80000                                        # 英文提问：对方语言一句 + 中文原句
    _as(4)
    await _q(1, "user:4", "deal_amount", 100000)
    assert await qg.autopass_amount_line(chat, task, reason, agent="sales") is None           # 出厂关
    await org.save_settings(1, 1, {"self_quota_autopass": True})
    row = await qg.autopass_amount_line(chat, task, reason, agent="sales")
    assert row and row["status"] == "CONSUMED" and row["decided_by"] == "额度内自动通过（老板设定：单笔 ≤ ¥100,000）"
    rec = db.tickets[int(row["ticket_id"])]
    assert rec["measure"] == {"item": "deal_amount", "value": 80000.0} and rec["requester_uid"] == 4
    assert rec["enterprise_id"] == 1 and rec["task_text"] == task and rec["decided_at"] is not None
    ev = [a["event"] for a in db.audit]
    assert {"approval_submitted", "approval_auto_quota", "approval_consumed"} <= set(ev)
    aq = next(a for a in db.audit if a["event"] == "approval_auto_quota")["fields"]
    assert aq["amount"] == 80000 and aq["limit"] == 100000 and aq["source"] == "user"
    assert await qg.autopass_amount_line(chat, kw_task, kw_reason, agent="sales") is None     # 关键词句
    big = "给华康连锁签一份 20 万的采购合同"
    _b, big_reason = rc.risk_check(big)
    assert await qg.autopass_amount_line(chat, big, big_reason, agent="sales") is None        # 超额
    _as(1)
    assert await qg.autopass_amount_line("dash:1:1:b", task, reason, agent="sales") is None   # 老板不走这条
    _as(3)
    assert await qg.autopass_amount_line("dash:1:3:b", task, reason, agent="sales") is None   # 没设额度的人
    _as(4)
    t = await ag.submit("dash:1:4:p2", "sales", task, reason, requester_uid=4)
    assert await qg.autopass_amount_line("dash:1:4:p2", task, reason, agent="sales") is None  # 同句已有待批单
    assert db.tickets[t]["status"] == "PENDING"
    monkeypatch.setenv("APPROVAL_GATE", "0")
    assert await qg.autopass_amount_line(chat, task, reason, agent="sales") is None
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setenv("FF_ORG_POLICY", "0")                                                   # 总闸关
    assert await qg.autopass_amount_line(chat, task, reason, agent="sales") is None


async def test_额度内免审批_接在五个入口_专员入口放行不建第二张单(world, monkeypatch):
    for ag_name in ("sales", "client", "cockpit", "secretary"):
        src = (PKG / f"agents/{ag_name}/agent.py").read_text(encoding="utf-8")
        i_consume = src.index("dispatch_cleared(message) or await consume_approved(_chat, message)")
        i_auto = src.index(f'autopass_amount_line(_chat, message, _reason, agent="{ag_name}")')
        i_attach = src.index("attach_approval_ticket(_reason")
        assert i_consume < i_auto < i_attach, ag_name
    nova = (PKG / "agents/orchestrator/agent.py").read_text(encoding="utf-8")
    # Nova 派工时用户原话也过风控——原话命中的按原话判额度 / 建单（两句里较大的金额）
    assert nova.index('autopass_amount_line(session_id or "", _own if _by_msg else task, reason,') < \
        nova.index('reason, agent="nova", task=_own if _by_msg else task, chat_id=session_id or ""')
    # 端到端（Aria 入口）：开关开 + 额度够 → 不拦、进正常作答；开关关 → 照旧拦并建单
    from poc_pharma.agents.sales.agent import PharmaSalesAgent
    agent = PharmaSalesAgent(MagicMock())
    agent._ask_once = AsyncMock(return_value="合同初稿已出")
    db, _ = world
    _as(4)
    await _q(1, "user:4", "deal_amount", 100000)
    msg = "给华康连锁签一份 8 万的采购合同"
    out = await agent.ask(msg, session_id="dash:1:4:e2e")
    assert "已自动提交审批单" in out and "老板批准后我再继续办" in out and not agent._ask_once.await_count
    await org.save_settings(1, 1, {"self_quota_autopass": True})
    out = await agent.ask(msg, session_id="dash:1:4:e2e2")
    assert out == "合同初稿已出" and agent._ask_once.await_count == 1
    assert [r["status"] for r in db.tickets.values() if r["chat_id"] == "dash:1:4:e2e2"] == ["CONSUMED"]


# ── power 接上后：额度够的那一级能终审 ───────────────────────────────────────────────────────
async def test_power接上后_额度够的上级能终审_不够的同意并上送_额度变了在途单重算(world):
    db, sink = world
    await _build(db)
    await _q(1, "user:2", "deal_amount", 100000)                                              # 陈立
    snap = org._CACHE[1]
    m = {"item": "deal_amount", "value": 80000}
    assert org_route.power(snap, 2, m) == {"item": "deal_amount", "limit": 100000.0}
    assert org_route.power(snap, 3, m) is None                                                # 李伟没设 = 0
    assert org_route.power(snap, 2, {"item": "deal_amount", "value": 200000}) is None
    assert [s["approver_uid"] for s in org_route.plan(snap, requester_uid=4, agent="sales", measure=m)["steps"]] == [3, 2]
    snap2 = copy.deepcopy(snap)
    snap2["settings"]["route_mode"] = "direct"
    p = org_route.plan(snap2, requester_uid=4, agent="sales", measure=m)
    assert [s["approver_uid"] for s in p["steps"]] == [2] and p["fyi"] == [3]
    # 端到端：王芳 8 万 → 李伟同意并上送 → 陈立终审批准（不到老板）
    t = await ag.submit("dash:1:4:c9", "sales", "给华康签 8 万的合同", "金额须经老板审批", requester_uid=4, measure=m)
    assert db.tickets[t]["route_mode"] == "chain" and db.tickets[t]["measure"] == m
    assert [(s["approver_uid"], s["decision"]) for s in db.steps_of(t)] == [(3, "pending"), (2, "pending")]
    assert db.steps_of(t)[1]["power"] == {"item": "deal_amount", "limit": 100000.0}
    r = await _decide(LI, t, "approve")
    assert r["forwarded"] and db.tickets[t]["assignee_uid"] == 2
    r = await _decide(CHEN, t, "approve")
    assert r["status"] == "APPROVED" and db.tickets[t]["status"] == "APPROVED"
    assert [(s["approver_uid"], s["decision"]) for s in db.steps_of(t)] == [(3, "forwarded"), (2, "approved")]
    for _ in range(3):
        await asyncio.sleep(0)
    assert sink.notified[-1]["approved"] is True and sink.notified[-1]["by"] == "陈立"
    # 20 万：陈立也覆盖不了 → 一路到老板层
    t2 = await ag.submit("dash:1:4:c10", "sales", "给华康签 20 万的合同", "金额须经老板审批", requester_uid=4,
                         measure={"item": "deal_amount", "value": 200000})
    assert [s["approver_uid"] for s in db.steps_of(t2)] == [3, 2, None]
    # 老板把陈立的额度调到 30 万 → 在途单当场重算：陈立能终审了（不用再送老板）
    await quota_api.quota_set_person(quota_api.QuotaPersonBody(user_id=2, item="deal_amount", limit=300000),
                                     user=dict(BOSS))
    assert [s["approver_uid"] for s in db.steps_of(t2) if s["decision"] == "pending"] == [3, 2]
    # 调回 5 万 → 又补回老板层
    await quota_api.quota_set_person(quota_api.QuotaPersonBody(user_id=2, item="deal_amount", limit=50000),
                                     user=dict(BOSS))
    assert [s["approver_uid"] for s in db.steps_of(t2) if s["decision"] == "pending"][-1] is None


# ── 措辞修正两处 ───────────────────────────────────────────────────────────────────────────
async def test_措辞修正_上级批驳回执写名字_老板照旧(world):
    row = {"ticket_id": 7, "agent": "sales", "comment": "价格再谈"}
    old = ag.receipt_text(row, approved=False, by="老王", res=None, limit=600)
    assert old == "⛔ 审批单 #7 老板已驳回（签名：老王）。这单先不办了。\n老板备注：价格再谈"
    ok = ag.receipt_text(row, approved=True, by="老王", res={"state": "done", "reply": "已出合同"}, limit=600)
    assert ok.startswith("✅ 审批单 #7 老板已批准（签名：老王），Aria 已继续办")
    sup = {**row, "decided_by_approver": True}
    assert ag.receipt_text(sup, approved=False, by="陈立", res=None, limit=600) == \
        "⛔ 审批单 #7 陈立已驳回。这单先不办了。\n审批人备注：价格再谈"
    t2 = ag.receipt_text(sup, approved=True, by="陈立", res={"state": "done", "reply": "已出合同"}, limit=600)
    assert t2.startswith("✅ 审批单 #7 陈立已批准，Aria 已继续办") and "老板已批准" not in t2
    # decide：上级（expect_assignee）终审 / 驳回的单带标记，老板批的不带
    db, _ = world
    await _build(db)
    await _q(1, "user:3", "deal_amount", 100000)
    t = await ag.submit("dash:1:4:w1", "sales", "给华康签 8 万的合同", "须审批", requester_uid=4,
                        measure={"item": "deal_amount", "value": 80000})
    done = await ag.decide(t, approved=True, by="李伟", eid=1, by_uid=3, expect_assignee=3)
    assert done and done["decided_by_approver"] is True
    t3 = await ag.submit("dash:1:4:w2", "sales", "给华康签 9 万的合同", "须审批", requester_uid=4,
                         measure={"item": "deal_amount", "value": 90000})
    boss = await ag.decide(t3, approved=False, by="老王", eid=1, by_uid=1)
    assert boss and "decided_by_approver" not in boss


async def test_措辞修正_改价回话按上级走写审批通过后_只老板批的逐字不变(world, monkeypatch):
    db, _ = world
    monkeypatch.setattr(pad.pa, "current_normal_price", AsyncMock(return_value={"wholesale_price": 100.0}))
    current_chat_id.set("dash:1:4:pc")
    _as(4)
    r = await pad._gate("【改价】把产品 P1（维C片）的正常价设为 批发价 ¥101.00，长期有效")
    assert r["reply"] == f"改价须经老板审批，已提交审批单 #{r['ticket']}；老板批准后我会自动继续办，不用再发一遍。"
    assert db.tickets[r["ticket"]]["route_mode"] == "legacy"
    await _build(db)
    r = await pad._gate("【改价】把产品 P1（维C片）的正常价设为 批发价 ¥102.00，长期有效")
    assert db.tickets[r["ticket"]]["route_mode"] == "chain"
    assert r["reply"] == f"改价须经审批，已提交审批单 #{r['ticket']}；审批通过后我会自动继续办，不用再发一遍。"
    assert ppa.pending_reply(5)["message"] == "已提交审批（单号 5），老板批准后自动生效"
    assert ppa.pending_reply(5, chained=True)["message"] == "已提交审批（单号 5），审批通过后自动生效"
    # 毛利闸的单永远只老板批（红线·legacy）→ 那句「老板批准后」本来就对，一字没动
    assert "老板批准后我会自动继续办" in (PKG / "shared/margin_gate.py").read_text(encoding="utf-8")


# ── 额度设置接口 ──────────────────────────────────────────────────────────────────────────
async def test_额度接口_只老板再验身_校验_多租户隔离_留痕(world):
    db, _ = world
    assert "Depends(_boss_only)" in inspect.getsource(quota_api.quota_get)
    for fn in (quota_api.quota_set_role, quota_api.quota_set_person):
        assert "Depends(_boss_only_stepup)" in inspect.getsource(fn)
    await quota_api.quota_set_role(quota_api.QuotaRoleBody(role="sales", item="deal_amount", limit=20000), user=dict(BOSS))
    await quota_api.quota_set_person(quota_api.QuotaPersonBody(user_id=3, item="discount_pct", limit=8), user=dict(BOSS))
    v = await quota_api.quota_get(user=dict(BOSS))
    assert v["roles"]["sales"] == {"deal_amount": 20000.0} and v["people"]["3"]["discount_pct"]["set"] == 8.0
    assert v["people"]["3"]["discount_pct"]["effective"] == 8.0 and v["people"]["3"]["discount_pct"]["source"] == "user"
    assert [i["key"] for i in v["items"]] == list(qi.WIRED) and v["gift_cap"] == 100 and v["autopass"] is False
    bad = [(quota_api.QuotaPersonBody(user_id=10, item="deal_amount", limit=1), 404, qp.MSG["no_user"]),
           (quota_api.QuotaPersonBody(user_id=1, item="deal_amount", limit=1), 400, qp.MSG["boss_unlimited"]),
           (quota_api.QuotaPersonBody(user_id=3, item="gift_spend", limit=500), 400, "客情单笔不能超过系统上限（¥100）"),
           (quota_api.QuotaPersonBody(user_id=3, item="outreach_size", limit=5), 400, qp.MSG["no_item"]),
           (quota_api.QuotaPersonBody(user_id=3, item="discount_pct", limit=101), 400, "额度不能超过 100%"),
           (quota_api.QuotaPersonBody(user_id=3, item="deal_amount", limit=-1), 400, qp.MSG["bad_number"])]
    for body, code, msg in bad:
        with pytest.raises(HTTPException) as e:
            await quota_api.quota_set_person(body, user=dict(BOSS))
        assert e.value.status_code == code and e.value.detail == msg, body
    with pytest.raises(HTTPException) as e:
        await quota_api.quota_set_role(quota_api.QuotaRoleBody(role="boss", item="deal_amount", limit=1), user=dict(BOSS))
    assert e.value.detail == qp.MSG["bad_role"]
    await quota_api.quota_set_person(quota_api.QuotaPersonBody(user_id=3, item="discount_pct", limit=None), user=dict(BOSS))
    assert (1, "user:3", "discount_pct") not in db.quota                                      # None = 删掉（跟随角色）
    # 多租户：别家老板设的额度只作用于别家
    await quota_api.quota_set_role(quota_api.QuotaRoleBody(role="sales", item="deal_amount", limit=1), user=dict(OTHER_BOSS))
    assert qp.effective(3, "deal_amount", eid=1) == 20000 and qp.effective(11, "deal_amount", eid=2) == 1
    assert qp.effective(11, "deal_amount", eid=1) is None and qp.check("deal_amount", 5, uid=11, eid=1)["status"] == qp.NA
    logs = [a["fields"] for a in db.audit if a["event"] == "quota_set"]
    assert logs and all(x.get("enterprise_id") in (1, 2) and x.get("by_uid") in (1, 9) for x in logs)
    assert not any("13800000003" in json.dumps(x, ensure_ascii=False, default=str) for x in logs), "留痕不记手机号"


# ── 三语 / 前端接线 ───────────────────────────────────────────────────────────────────────
def _keys(name: str) -> set[str]:
    out: set[str] = set()
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', (SRC / name).read_text(encoding="utf-8")):
        try:
            out.add(json.loads(m.group(1)))
        except ValueError:
            pass
    return out


def test_三语_后端给人看的话都有英文马来语():
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    want = [v for k, v in qp.MSG.items() if "{" not in v] + [qi.ITEMS[k]["name"] for k in qi.WIRED] + \
        [qi.ITEMS[k]["desc"] for k in qi.WIRED] + list(qp.ROLE_CN.values())
    for s in want:
        assert s in en and s in ms, s
    for pat in ("额度不能超过 {x}", "客情单笔不能超过系统上限（{x}）"):
        assert pat in en and pat in ms, pat


def test_前端_额度设置只在2点0外壳_旧后端提示升级_组织设置有免审批开关():
    panel = (SRC / "QuotaPanel.tsx").read_text(encoding="utf-8")
    app = (SRC / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert "<QuotaPanel " in app and "{quotaSec}" in app
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        assert "QuotaPanel" not in (SRC / f).read_text(encoding="utf-8")
    api = (SRC / "api.ts").read_text(encoding="utf-8")
    for fn in ("quotaView:", "setRoleQuota:", "setPersonQuota:"):
        assert fn in api
    assert 'withReauth(() => req("/api/dashboard/quota/role"' in api
    assert 'withReauth(() => req("/api/dashboard/quota/person"' in api
    assert "e?.status === 404" in panel and "需要升级服务端后才能设置额度" in panel
    orgp = (SRC / "OrgPanel.tsx").read_text(encoding="utf-8")
    assert "self_quota_autopass" in orgp and "额度内免审批" in orgp
    assert "只认金额线" in orgp and "关键词" in orgp
    assert "我的订阅" not in panel


# ── （英文客户批）：额度类回话按语种 + 额度内自动通过本轮记「审批已通过」──────────────
async def test_E1_额度内自动通过_本轮记审批已通过说明(world, monkeypatch):
    from poc_pharma.shared import approval_turn_note as atn
    from poc_pharma.tests.unit._stable import stable
    _as(4)
    await _q(1, "user:4", "deal_amount", 100000)
    await org.save_settings(1, 1, {"self_quota_autopass": True})
    task = "给华康连锁签一份 8 万的采购合同"
    _b, reason = rc.risk_check(task)
    atn.begin(task)
    row = await qg.autopass_amount_line("dash:1:4:e1", task, reason, agent="sales")
    assert row and atn.current()["ticket"] == int(row["ticket_id"])
    assert atn.note_text().startswith(f"【审批已通过】审批单 #{int(row['ticket_id'])} 在发起人的额度内已自动通过，")
    assert "¥100,000" not in stable(atn.note_text())


async def test_E1_英文马来语提问_超额度回话用对方语言_单子与中文回话一字不变(world, price):
    from poc_pharma.shared import approval_turn_note as atn
    sub, _added = price
    await _q(1, "user:3", "discount_pct", 10)
    atn.begin("Set ABC Pharmacy's agreement price for P1 to 80")
    r = await pad.set_agreement_price("C1", "P1", 80)                                       # 让价 20%
    assert r["status"] == "pending_approval" and sub.await_args.args[3] == "让价超出额度，须经审批"
    assert r["reply"] == ("This discount (20%) is over your limit (10%), so it needs approval. I've submitted approval "
                          "#42; once the owner approves it I'll continue automatically — no need to send it again.")
    atn.begin("Tetapkan harga perjanjian P1 untuk Farmasi ABC kepada 80")
    r = await pad.set_agreement_price("C1", "P1", 80)
    assert r["reply"].startswith("Diskaun ini (20%) melebihi had anda (10%)") and "kelulusan #42" in r["reply"]
    assert not re.search(r"[㐀-鿿]", r["reply"])
    atn.begin("把张三药店 P1 的协议价改成 80")
    r = await pad.set_agreement_price("C1", "P1", 80)
    assert r["reply"] == ("这次让价20%，超出你的额度（10%），须经审批；"
                          "已提交审批单 #42，老板批准后我会自动继续办，不用再发一遍。")


async def test_E1_英文提问_报价超单笔成交额度_回话英文_任务句原因仍中文(world, quote, monkeypatch):
    from poc_pharma.shared import approval_turn_note as atn
    from poc_pharma.tests.unit._stable import stable
    db, _ = world
    _pdf, out = quote
    await _q(1, "user:4", "deal_amount", 10000)
    atn.begin("Make a quotation for C1: 3 boxes of P1 and 1 of P9")
    r = await quotation_gen.generate_quotation("C1", ["P1", "P9"], [3, 1], output_dir=out)
    assert r["status"] == "needs_approval"
    t = r["ticket"]
    assert r["reply"] == (f"This order totals ¥30,000, which is over your single-deal limit (¥10,000), so the quotation "
                          f"needs approval before it can be issued. I've submitted approval #{t}; once the owner "
                          "approves it I'll continue automatically — no need to send it again.")
    assert db.tickets[t]["task_text"].startswith("【报价单审批】") and db.tickets[t]["reason"] == "报价单金额超出单笔成交额度，须经审批"
    assert "7777" not in stable(r["reply"]) and "7,777" not in stable(r["reply"]), "回话不出出厂价"
    monkeypatch.setenv("APPROVAL_GATE", "0")
    r = await quotation_gen.generate_quotation("C1", ["P1"], [3], output_dir=out)
    assert r["reply"].endswith("the approval gate is currently switched off, so please ask the owner to issue it in person.")
    monkeypatch.setenv("APPROVAL_GATE", "1")
    tok = current_chat_id.set("")
    try:
        r = await contract_gen.generate_contract("C1", ["P1"], [3], output_dir=out)
        assert r["reply"].startswith("This order totals ¥30,000") and "so the contract needs approval" in r["reply"]
        assert "can't tell which conversation" in r["reply"]
    finally:
        current_chat_id.reset(tok)
