"""团队资产沉淀：本地存储 + 共享工具(攒/复用) + RBAC 归类 + 价格红线补口。

价格红线正交：资产只存团队自写文本；find 命中含 Rx 名+价 → 附结构化标记，出口 filter_rx_price 兜底。
"""
from __future__ import annotations

import re

from poc_pharma.db import team_assets as store
from poc_pharma.shared import rbac
from poc_pharma.shared import team_asset_tool as tool


class FakeConn:
    """记录 execute/fetch 的假连接；fetch/fetchrow 返回预设。"""

    def __init__(self, rows=None, row=None):
        self.rows = rows or []
        self.row = row
        self.executed: list[tuple] = []
        self.fetched: list[tuple] = []

    async def execute(self, sql, *args):
        self.executed.append((sql, args))
        return "OK"

    async def fetch(self, sql, *args):
        self.fetched.append((sql, args))
        return self.rows

    async def fetchrow(self, sql, *args):
        self.executed.append((sql, args))
        return self.row


# ---------------- 本地存储 ----------------

async def test_save_asset_空标题_报错() -> None:
    conn = FakeConn()
    r = await store.save_asset(conn, "模板", "  ", "正文")
    assert "error" in r


async def test_save_asset_upsert_落库() -> None:
    conn = FakeConn(row={"id": 1, "kind": "模板", "title": "头孢报价模板",
                         "content": "x", "tags": "", "created_by": "ou_a", "use_count": 0})
    r = await store.save_asset(conn, "模板", "头孢报价模板", "x", created_by="ou_a")
    assert r["id"] == 1 and r["title"] == "头孢报价模板"
    sql, args = conn.executed[-1]
    # 判重键升级为 (企业,类型,标题)——多租户下两家企业的同名资产绝不互相覆盖
    assert "ON CONFLICT (COALESCE(enterprise_id, 0), kind, title) DO UPDATE" in sql
    assert "enterprise_id" in sql  # 写入带企业归属列


async def test_find_assets_带关键词与类型_构造ILIKE() -> None:
    conn = FakeConn(rows=[{"id": 1, "kind": "模板", "title": "头孢报价模板", "content": "c",
                           "tags": "", "created_by": "", "use_count": 3, "updated_at": "t"}])
    hits = await store.find_assets(conn, query="头孢", kind="模板", limit=5)
    assert len(hits) == 1 and hits[0]["title"] == "头孢报价模板"
    sql, args = conn.fetched[-1]
    assert "ILIKE" in sql and args[0] == "%头孢%" and args[1] == "模板" and args[-1] == 5


async def test_find_assets_无条件_不带where() -> None:
    conn = FakeConn(rows=[])
    await store.find_assets(conn)
    sql, _ = conn.fetched[-1]
    assert "WHERE" not in sql


async def test_stats_聚合各类型与最近() -> None:
    conn = FakeConn()

    async def _fetch(sql, *args):
        if "GROUP BY kind" in sql:
            return [{"kind": "模板", "n": 2}, {"kind": "话术", "n": 1}]
        return [{"id": 1, "kind": "模板", "title": "t", "created_by": "", "use_count": 5, "updated_at": "x"}]

    async def _fetchrow(sql, *args):
        return {"n": 3, "used": 12}

    conn.fetch = _fetch  # type: ignore
    conn.fetchrow = _fetchrow  # type: ignore
    s = await store.stats(conn)
    assert s["total"] == 3 and s["reused"] == 12
    assert {"kind": "模板", "n": 2} in s["by_kind"]
    assert len(s["recent"]) == 1


# ---------------- 工具层：攒(save) + 复用(find) ----------------

async def test_save_team_asset_带操作者(monkeypatch) -> None:
    captured = {}

    async def _save(**kw):
        captured.update(kw)
        return {"id": 9, "kind": kw["kind"], "title": kw["title"]}

    monkeypatch.setattr(tool.ta, "save_team_asset_db", _save)
    from poc_pharma.shared.operator_context import current_operator
    token = current_operator.set("ou_seller")
    try:
        r = await tool.save_team_asset(kind="话术", title="复购话术", content="正文")
    finally:
        current_operator.reset(token)
    assert r["ok"] is True and r["saved"]["id"] == 9
    assert captured["created_by"] == "ou_seller"  # operator 自动带上


async def test_find_team_assets_命中返回(monkeypatch) -> None:
    async def _find(**kw):
        return [{"kind": "模板", "title": "头孢报价模板", "content": "规范报价正文",
                 "tags": "报价", "use_count": 7}]

    monkeypatch.setattr(tool.ta, "find_team_assets_db", _find)
    r = await tool.find_team_assets(query="头孢")
    assert len(r["hits"]) == 1 and r["hits"][0]["title"] == "头孢报价模板"
    assert "is_prescription" not in r  # 无 Rx 名+价 → 不标


async def test_find_team_assets_无命中_友好() -> None:
    async def _empty(**kw):
        return []

    import poc_pharma.shared.team_asset_tool as t2
    t2.ta.find_team_assets_db = _empty  # type: ignore
    r = await t2.find_team_assets(query="不存在的东西xyz")
    assert r["hits"] == [] and "note" in r


async def test_进化包取消_经验引擎资产对所有企业照常返回(monkeypatch) -> None:
    """计费只按积分：就算有人把 experience_allowed 改回 False，团队资产检索也不再看它（门控调用点已删）。"""
    from poc_pharma.shared import soul_evolution

    async def _find(**kw):
        return [
            {"kind": "话术", "title": "越聊越懂沉淀", "content": "AI 提炼的打法",
             "tags": "经验沉淀", "use_count": 3, "created_by": soul_evolution.EXPERIENCE_ASSET_AUTHOR},
            {"kind": "模板", "title": "团队自存模板", "content": "人工写的模板",
             "tags": "报价", "use_count": 9, "created_by": "ou_seller"},
        ]

    monkeypatch.setattr(tool.ta, "find_team_assets_db", _find)

    async def _blocked():
        return False

    monkeypatch.setattr(soul_evolution, "experience_allowed", _blocked)
    r = await tool.find_team_assets(query="打法")
    assert {h["title"] for h in r["hits"]} == {"团队自存模板", "越聊越懂沉淀"}


# ---------------- 价格红线补口：Rx 名 + 价同片 → 标记 ----------------

async def test_价格红线_资产含Rx名加价_附标记(monkeypatch) -> None:
    async def _find(**kw):
        return [{"kind": "模板", "title": "误填了价的模板", "content": "阿莫西林 ¥5/盒 报价",
                 "tags": "", "use_count": 1}]

    monkeypatch.setattr(tool.ta, "find_team_assets_db", _find)
    from poc_pharma.shared import kb_tool

    async def _rx_names():
        return {"阿莫西林"}

    monkeypatch.setattr(kb_tool, "_rx_product_names", _rx_names)
    monkeypatch.setattr(kb_tool, "_PRICE_PAT", re.compile(r"[¥￥]\s*\d"))
    r = await tool.find_team_assets(query="阿莫西林")
    assert r.get("is_prescription") is True
    assert "compliance_note" in r  # 出口 filter_rx_price 据此接管 → 处方药 0 价


# ---------------- 工具归属：ay62 选「资产收归小秘一人(资产管家)」 ----------------

def test_资产工具只在小秘_不在3个worker() -> None:
    from poc_pharma.agents.client.tool_runner import CLIENT_TOOLS
    from poc_pharma.agents.cockpit.tool_runner import COCKPIT_TOOLS
    from poc_pharma.agents.sales.tool_runner import SALES_TOOLS
    for tools in (SALES_TOOLS, CLIENT_TOOLS, COCKPIT_TOOLS):
        names = {t["name"] for t in tools}
        assert "save_team_asset" not in names and "find_team_assets" not in names


def test_资产工具挂在小秘且可分发() -> None:
    from poc_pharma.agents.secretary.tool_runner import _TOOL_FUNCS, SECRETARY_TOOLS
    names = {t["name"] for t in SECRETARY_TOOLS}
    assert {"save_team_asset", "find_team_assets"} <= names
    assert "save_team_asset" in _TOOL_FUNCS and "find_team_assets" in _TOOL_FUNCS


def test_rbac_未碰_资产工具不在任何角色集() -> None:
    # 资产收归小秘。起小秘的 run_tool 也过 rbac.guard（原来不过、以老板身份运作）→找资产进人人可用的只读基础；攒资产单独一
    # 组只给经理/销售/运营，不混进各专员的业务工具组。
    for s in (rbac._SALES, rbac._CLIENT, rbac._COCKPIT, rbac._READONLY):
        assert "save_team_asset" not in s
    for s in (rbac._SALES, rbac._CLIENT, rbac._COCKPIT):
        assert "find_team_assets" not in s
    assert "find_team_assets" in rbac._READONLY and rbac._ASSET_WRITE == frozenset({"save_team_asset"})
