# ruff: noqa: N802
"""价格数据模型 + 改价通道（九连问定案）行为锁。

逐天表＝聊天里认可的那张（21/23/26/11-01 × 散客/VIP）；六条规则逐条锁；改价通道：老板直办 / 其他人落审批单 / 批准后放
行窗放行 / 系统调用拒绝 / 受管制品类拒绝；下架：查价不报价、报价单与合同跳过并单列；价格红线先行（受管制品类下架不下架
都 rx_blocked）。
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date, timedelta
from unittest.mock import AsyncMock

import pytest

from poc_pharma.db import db_client
from poc_pharma.db import price_admin as pa
from poc_pharma.db.db_client import is_off_shelf, pick_effective_price

D = date.fromisoformat


def _row(pid: int, frm: str, to: str | None = None, *, factory=None, wholesale=None,
         retail=None, vip=None, voided=False) -> dict:
    return {"price_id": pid, "product_id": "P1", "factory_price": factory,
            "wholesale_price": wholesale, "retail_price": retail, "vip_price": vip,
            "effective_from": D(frm), "effective_to": D(to) if to else None,
            "voided_at": "x" if voided else None}


def _table() -> list[dict]:
    """¥32 正常价(会员28) / ¥28 促销 / ¥25 闪购 / ¥33 正常价(会员28)"""
    return [
        _row(1, "2026-10-01", factory=20, wholesale=32, retail=40, vip=28),
        _row(2, "2026-10-15", "2026-10-31", wholesale=28),
        _row(3, "2026-10-20", "2026-10-22", wholesale=25),
        _row(4, "2026-10-25", factory=21, wholesale=33, retail=41, vip=28),
    ]


# ── 逐天表（那张）──────────────────────────────────────────────
@pytest.mark.parametrize("day,wholesale,vip,source", [
    ("2026-10-16", 28, 28, "promo"),    # 促销期内；VIP 取低=28
    ("2026-10-21", 25, 25, "promo"),    # 两个活动都在期内，起始日更晚的闪购赢；VIP 也 25
    ("2026-10-23", 28, 28, "promo"),    # 闪购结束，回到促销
    ("2026-10-26", 28, 28, "promo"),    # 正常价涨到 33 了，活动没结束还是活动价
    ("2026-11-01", 33, 28, "normal"),   # 促销结束，回到最新正常价；会员格没动
    ("2026-10-05", 32, 28, "normal"),   # 活动前
])
def test_逐天取价与Boss表一致(day, wholesale, vip, source) -> None:
    r = pick_effective_price(_table(), D(day))
    assert r is not None
    assert float(r["wholesale_price"]) == wholesale
    assert float(r["vip_price"]) == vip
    assert r["price_source"] == source


def test_规则6活动行留空的格沿用正常价() -> None:
    r = pick_effective_price(_table(), D("2026-10-16"))
    assert r["factory_price"] == 20 and r["retail_price"] == 40   # 促销行只填了批发
    assert r["promo_until"] == D("2026-10-31")


def test_规则4活动提前结束_结束日改成昨天() -> None:
    rows = _table()
    rows[1]["effective_to"] = D("2026-10-17")   # 提前取消
    r = pick_effective_price(rows, D("2026-10-19"))
    assert float(r["wholesale_price"]) == 32 and r["price_source"] == "normal"


def test_规则5撤回最新正常价_自动回上一条() -> None:
    rows = _table()
    rows[3]["voided_at"] = "x"
    assert float(pick_effective_price(rows, D("2026-11-01"))["wholesale_price"]) == 32


def test_规则5一条不剩_诚实没价不报过期价() -> None:
    rows = [_row(1, "2026-10-01", factory=1, wholesale=2, retail=3, voided=True)]
    assert pick_effective_price(rows, D("2026-10-08")) is None
    # 已到期的活动 + 没有正常价 → 也不能把过期活动价翻出来
    rows = [_row(2, "2026-09-01", "2026-09-30", factory=1, wholesale=2, retail=3)]
    assert pick_effective_price(rows, D("2026-10-08")) is None


def test_未来才生效的新价今天不报() -> None:
    rows = [_row(1, "2026-10-01", factory=1, wholesale=32, retail=3),
            _row(2, "2026-11-01", factory=1, wholesale=99, retail=3)]
    assert float(pick_effective_price(rows, D("2026-10-08"))["wholesale_price"]) == 32


def test_规则3同日同区间两条_后录覆盖先录() -> None:
    rows = [_row(1, "2026-10-01", factory=1, wholesale=31, retail=3),
            _row(2, "2026-10-01", factory=1, wholesale=32, retail=3)]   # 同日纠错
    assert float(pick_effective_price(rows, D("2026-10-08"))["wholesale_price"]) == 32


def test_只有活动行没有正常价_四格齐才当底否则没价() -> None:
    full = [_row(2, "2026-10-01", "2026-10-31", factory=1, wholesale=2, retail=3)]
    assert float(pick_effective_price(full, D("2026-10-08"))["wholesale_price"]) == 2
    partial = [_row(2, "2026-10-01", "2026-10-31", wholesale=2)]
    assert pick_effective_price(partial, D("2026-10-08")) is None


def test_VIP取低只在活动期内_且不动存储的会员格() -> None:
    rows = _table()
    r_before = pick_effective_price(rows, D("2026-10-05"))
    assert float(r_before["vip_price"]) == 28
    assert rows[0]["vip_price"] == 28   # 纯函数不改入参


# ── 下架状态 ────────────────────────────────────────────────────────────
def test_is_off_shelf_各状态() -> None:
    today = D("2026-10-08")
    assert is_off_shelf(None) is False
    assert is_off_shelf({"status": None}) is False                      # 老库无列=在售
    assert is_off_shelf({"status": "on_sale"}) is False
    assert is_off_shelf({"status": "discontinued"}) is True
    assert is_off_shelf({"status": "off_shelf", "off_shelf_until": None}, today) is True
    assert is_off_shelf({"status": "off_shelf", "off_shelf_until": D("2026-10-20")}, today) is True
    assert is_off_shelf({"status": "off_shelf", "off_shelf_until": D("2026-10-07")}, today) is False  # 到恢复日自动回来


# ── 写入口 db/price_admin ───────────────────────────────────────────────
class _Conn:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []

    async def fetchrow(self, sql, *a):
        self.calls.append((sql, a))
        if "INSERT INTO prices" in sql:
            return {"price_id": 9, "product_id": a[0]}
        if "INSERT INTO customer_agreements" in sql:
            return {"agreement_id": 7}
        if "UPDATE products" in sql:
            return {"product_id": a[0], "product_name": "X", "status": a[1], "off_shelf_until": a[2]}
        return None

    async def fetch(self, sql, *a):
        self.calls.append((sql, a))
        return []

    async def fetchval(self, sql, *a):
        self.calls.append((sql, a))
        return 5 if "SELECT price_id" in sql else None

    async def execute(self, sql, *a):
        self.calls.append((sql, a))
        return "UPDATE 2" if "effective_to = $2" in sql or "valid_until = $3" in sql else "UPDATE 0"


@pytest.fixture
def conn(monkeypatch):
    c = _Conn()

    @asynccontextmanager
    async def _fake(dsn=None):
        yield c
    monkeypatch.setattr(db_client, "get_connection", _fake)
    monkeypatch.setattr(pa, "get_connection", _fake)
    monkeypatch.setattr(db_client, "_PRICE_SCHEMA_DONE", True)

    async def _eid(e):
        return e
    monkeypatch.setattr(pa, "_resolve_eid", _eid)
    return c


async def test_add_price_正常价只说一格_其余沿用当前价(conn, monkeypatch) -> None:
    monkeypatch.setattr(pa, "current_normal_price", AsyncMock(return_value={
        "factory_price": 20, "wholesale_price": 31, "retail_price": 40, "vip_price": 28}))
    monkeypatch.setattr(pa, "current_price", AsyncMock(return_value={      # 活动期内的合并价（零售 36 是活动价）——绝不能被抄进正常价
        "factory_price": 20, "wholesale_price": 31, "retail_price": 36, "vip_price": 28}))
    r = await pa.add_price("P1", wholesale=32, changed_by="老板", note="涨价")
    assert r["ok"] and r["row"]["price_id"] == 9
    sql, args = [c for c in conn.calls if "INSERT INTO prices" in c[0]][0]
    assert args[1:5] == (20.0, 32, 40.0, 28.0)       # 出厂/零售/会员抄自当前价，批发用新的
    assert args[6] is None and args[7] == "老板"      # effective_to 空=正常价；留痕
    assert "changed_by" in sql and "note" in sql


async def test_add_price_首次录价三格不齐拒绝(conn, monkeypatch) -> None:
    monkeypatch.setattr(pa, "current_normal_price", AsyncMock(return_value=None))
    r = await pa.add_price("P1", wholesale=32)
    assert not r["ok"] and "三格" in r["error"]


async def test_add_price_活动价留空不抄_至少一格_结束日不能早于开始(conn) -> None:
    r = await pa.add_price("P1", wholesale=28, effective_from=D("2026-10-15"),
                           effective_to=D("2026-10-31"))
    assert r["ok"]
    _, args = [c for c in conn.calls if "INSERT INTO prices" in c[0]][0]
    assert args[1] is None and args[3] is None and args[6] == D("2026-10-31")   # 留空不抄
    assert not (await pa.add_price("P1", effective_to=D("2026-10-31")))["ok"]
    bad = await pa.add_price("P1", wholesale=1, effective_from=D("2026-10-31"),
                             effective_to=D("2026-10-01"))
    assert "结束日" in bad["error"]
    assert "负数" in (await pa.add_price("P1", wholesale=-1, effective_to=D("2027-01-01")))["error"]


async def test_end_promos_与_void_与_status(conn, monkeypatch) -> None:
    assert await pa.end_promos("P1", changed_by="老板") == 2
    monkeypatch.setattr(pa, "current_price", AsyncMock(return_value=None))
    r = await pa.void_current_normal("P1", changed_by="老板")
    assert r["ok"] and r["voided_price_id"] == 5 and r["now"] is None
    assert any("voided_at = NOW()" in c[0] for c in conn.calls)       # 只打标记不 DELETE
    assert not any("DELETE" in c[0] for c in conn.calls)
    _until = date.today() + timedelta(days=30)   # 相对今天（原写死·到期后用例变红的日历炸弹）
    s = await pa.set_product_status("P1", "off_shelf", until=_until, changed_by="老板")
    assert s["ok"] and s["row"]["off_shelf_until"] == _until
    assert not (await pa.set_product_status("P1", "sold_out"))["ok"]


async def test_add_agreement_与_end_agreements(conn) -> None:
    r = await pa.add_agreement("C1", "P1", 30, valid_until=date.today() + timedelta(days=30), changed_by="老板")
    assert r["ok"] and r["row"]["agreement_id"] == 7
    assert await pa.end_agreements("C1", "P1", changed_by="老板") == 2
    assert "负数" in (await pa.add_agreement("C1", "P1", -3))["error"]


def test_协议价查询_取最晚起始_跳过作废() -> None:
    import inspect
    src = inspect.getsource(db_client.fetch_vip_price)
    assert "voided_at IS NULL" in src and "ORDER BY valid_from DESC, agreement_id DESC LIMIT 1" in src


# ── 改价通道（对话层）────────────────────────────────────────────────────
from poc_pharma.agents.client.capabilities import price_admin as cap  # noqa: E402


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(cap, "fetch_product_by_id",
                        AsyncMock(return_value={"product_id": "P1", "product_name": "维C", "category": "OTC"}))
    monkeypatch.setattr(cap, "fetch_customer_by_id",
                        AsyncMock(return_value={"customer_id": "C1", "customer_name": "张三药店"}))
    monkeypatch.setattr("poc_pharma.shared.rx_categories.refresh_extra", AsyncMock())
    monkeypatch.setattr("poc_pharma.shared.rx_categories.sensitive_categories",
                        lambda: frozenset({"受管制品类"}))
    added = AsyncMock(return_value={"ok": True, "row": {"price_id": 11, "agreement_id": 12}})
    monkeypatch.setattr(pa, "add_price", added)
    monkeypatch.setattr(pa, "add_agreement", added)
    monkeypatch.setattr(pa, "end_promos", AsyncMock(return_value=1))
    monkeypatch.setattr(pa, "set_product_status", AsyncMock(return_value={"ok": True, "row": {}}))
    submitted = AsyncMock(return_value=42)
    monkeypatch.setattr("poc_pharma.shared.approval_gate.submit", submitted)
    monkeypatch.setattr(cap, "_grace_open", AsyncMock(return_value=False))
    # 价格补充批：护栏/VIP 标记/连带动作/群聊标记都桩掉（各自在 test_price_batch_main 单独锁）
    monkeypatch.setattr(pa, "change_warnings", AsyncMock(return_value=[]))
    monkeypatch.setattr(pa, "agreement_warnings", AsyncMock(return_value=[]))
    monkeypatch.setattr(pa, "mark_vip", AsyncMock(return_value=True))
    monkeypatch.setattr(cap, "_emit", AsyncMock())
    monkeypatch.setattr("poc_pharma.feishu.colleague.chat_kind", AsyncMock(return_value=""))
    from poc_pharma.shared.kb_tool import current_chat_id
    current_chat_id.set("dash:1:sess")
    return {"added": added, "submitted": submitted, "mp": monkeypatch}


def _as(monkeypatch, subj: str, role: str, name: str = "") -> None:
    from poc_pharma.shared import rbac
    monkeypatch.setattr(rbac, "subject_key", lambda: subj)
    monkeypatch.setattr(rbac, "role_of", lambda s: role)
    monkeypatch.setattr(rbac, "name_of", lambda s: name)


async def test_老板说的直接生效_留痕带名字(world) -> None:
    _as(world["mp"], "ou_boss", "boss", "Alex")
    r = await cap.set_product_price("P1", kind="normal", wholesale_price=32)
    assert r["status"] == "ok" and "32.00" in r["reply"] and "Alex" in r["reply"]
    assert world["added"].await_args.kwargs["changed_by"] == "Alex"
    world["submitted"].assert_not_awaited()


async def test_经理说的落审批单_不执行(world) -> None:
    _as(world["mp"], "ou_mgr", "manager", "王经理")
    r = await cap.set_agreement_price("C1", "P1", 30, valid_until="2026-10-31")
    assert r["status"] == "pending_approval" and r["ticket"] == 42 and "#42" in r["reply"]
    world["added"].assert_not_awaited()
    task = world["submitted"].await_args.args[2]
    assert task.startswith("【改协议价】") and "张三药店" in task and "2026-10-31" in task
    assert world["submitted"].await_args.args[0] == "dash:1:sess"   # 单挂在本会话=续办时对得上


async def test_老板批准后放行窗放行_自动续办(world) -> None:
    _as(world["mp"], "ou_mgr", "manager", "王经理")
    world["mp"].setattr(cap, "_grace_open", AsyncMock(return_value=True))
    r = await cap.cancel_price("P1", kind="promo")
    assert r["status"] == "ok" and "1 条活动价" in r["reply"]
    world["submitted"].assert_not_awaited()


async def test_认不出角色的员工也走审批_不是拒绝(world) -> None:
    _as(world["mp"], "ou_x", "default")
    r = await cap.set_product_status("P1", status="off_shelf", until="2026-11-01")
    assert r["status"] == "pending_approval"


async def test_系统调用不能改价(world) -> None:
    _as(world["mp"], "", "")
    r = await cap.set_product_price("P1", wholesale_price=32)
    assert r["status"] == "refused" and "定时任务" in r["reply"]
    world["submitted"].assert_not_awaited()


async def test_受管制品类不走对话改价_回执无价格(world) -> None:
    _as(world["mp"], "ou_boss", "boss", "Alex")
    cap.fetch_product_by_id.return_value = {"product_id": "P2", "product_name": "某受管制品", "category": "受管制品类"}
    for coro in (cap.set_product_price("P2", wholesale_price=99.5),
                 cap.set_agreement_price("C1", "P2", 99.5),
                 cap.cancel_price("P2", kind="normal")):
        r = await coro
        assert r["status"] == "refused" and "99.5" not in r["reply"]
    world["added"].assert_not_awaited()


async def test_活动价必须有结束日_正常价不能带_日期格式(world) -> None:
    _as(world["mp"], "ou_boss", "boss")
    assert "结束日" in (await cap.set_product_price("P1", kind="promo", wholesale_price=28))["reply"]
    assert "kind=promo" in (await cap.set_product_price("P1", kind="normal", wholesale_price=28,
                                                       effective_to="2026-10-31"))["reply"]
    assert "格式" in (await cap.set_product_price("P1", wholesale_price=28, effective_from="10月20日"))["reply"]
    assert "customer_id" in (await cap.cancel_price("P1", kind="agreement"))["reply"]


def test_四个工具登记齐_白名单_风险档_权限() -> None:
    from poc_pharma.agents.client.tool_runner import CLIENT_TOOLS, TOOL_DISPATCH
    from poc_pharma.shared import rbac, tool_risk
    names = {"set_product_price", "set_agreement_price", "cancel_price", "set_product_status"}
    assert names <= {t["name"] for t in CLIENT_TOOLS} and names <= set(TOOL_DISPATCH)
    assert all(tool_risk.TIERS[n] == "money" for n in names)
    assert names <= rbac.ROLE_TOOLS["manager"] and not (names & rbac.ROLE_TOOLS["sales"])
    for t in CLIENT_TOOLS:
        if t["name"] in names:
            assert "不构成执行许可" in t["description"]


# ── 下架联动：查价 / 产品查询 / 报价单 ──────────────────────────────────
from poc_pharma.agents.sales.capabilities import (  # noqa: E402
    price_lookup,
    product_query,
    quotation_gen,
)


async def test_lookup_price_下架不报价_价格红线先行(monkeypatch) -> None:
    monkeypatch.setattr("poc_pharma.shared.rx_categories.refresh_extra", AsyncMock())
    monkeypatch.setattr(price_lookup, "fetch_product_by_id", AsyncMock(return_value={
        "product_name": "维C", "category": "OTC", "status": "off_shelf", "off_shelf_until": None}))
    out = await price_lookup.lookup_price("P1")
    assert out["off_shelf"] is True and out["applicable_price"] is None
    assert out["applicable_tier"] == "off_shelf" and "下架" in out["error"]
    # 受管制品类下架 → 仍是 rx_blocked（价格红线在下架判定之前）
    monkeypatch.setattr(price_lookup, "fetch_product_by_id", AsyncMock(return_value={
        "product_name": "某受管制品", "category": "受管制品类", "status": "off_shelf"}))
    monkeypatch.setattr(price_lookup, "sensitive_categories", lambda: frozenset({"受管制品类"}))
    out = await price_lookup.lookup_price("P2")
    assert out["applicable_tier"] == "rx_blocked" and "off_shelf" not in out


async def test_query_product_下架标注_不给价(monkeypatch) -> None:
    monkeypatch.setattr("poc_pharma.shared.rx_categories.refresh_extra", AsyncMock())
    monkeypatch.setattr(product_query, "fetch_price_by_product", AsyncMock(return_value={"wholesale_price": 1}))
    _until = date.today() + timedelta(days=30)   # 相对今天（原写死·到期后自动回在售=用例变红的日历炸弹）
    items = await product_query._attach_prices([
        {"product_id": "P1", "category": "OTC", "status": "off_shelf", "off_shelf_until": _until},
        {"product_id": "P3", "category": "OTC", "status": "on_sale"},
    ])
    assert items[0]["price"] is None and items[0]["off_shelf"] is True and _until.isoformat() in items[0]["note"]
    assert items[1]["price"] == {"factory_price": None, "wholesale_price": 1, "retail_price": None, "vip_price": None}


async def test_报价单跳过下架品并注一行(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(quotation_gen, "fetch_customer_by_id",
                        AsyncMock(return_value={"customer_id": "C1", "customer_name": "张三药店", "tier": "A"}))

    async def _prod(pid):
        return {"product_id": pid, "product_name": f"品{pid}", "spec": "盒"}
    monkeypatch.setattr(quotation_gen, "fetch_product_by_id", _prod)

    async def _price(pid, cid=None):
        if pid == "P9":
            return {"product_id": pid, "off_shelf": True, "applicable_price": None}
        return {"product_id": pid, "applicable_price": 10.0}
    monkeypatch.setattr(quotation_gen, "lookup_price", _price)
    monkeypatch.setattr(quotation_gen, "generate_quotation_pdf", lambda data, path: None)
    monkeypatch.setattr(quotation_gen, "company_display_name", AsyncMock(return_value="X公司"))
    r = await quotation_gen.generate_quotation("C1", ["P1", "P9"], [2, 3], output_dir=tmp_path)
    assert r["items_count"] == 1 and r["total_amount"] == 20.0
    assert r["off_shelf_excluded"] == ["品P9"] and "下架" in r["off_shelf_note"]
    assert "rx_excluded" not in r          # 下架≠价格红线单列，两件事分开报


def test_经营侧JOIN只取当前正常价一行() -> None:
    import inspect

    from poc_pharma.agents.cockpit.capabilities import (
        inventory_advice,
        management_advice,
        morning_briefing,
    )
    for m in (inventory_advice, management_advice, morning_briefing):
        src = inspect.getsource(m)
        assert "JOIN prices pr ON" not in src and "FROM prices WHERE TRUE" not in src
    assert "LATERAL" in db_client.CURRENT_PRICE_LATERAL and "effective_to IS NULL" in db_client.CURRENT_PRICE_LATERAL


def test_清理会话上下文() -> None:
    from poc_pharma.shared.kb_tool import current_chat_id
    current_chat_id.set("")
    assert timedelta(days=1).days == 1
