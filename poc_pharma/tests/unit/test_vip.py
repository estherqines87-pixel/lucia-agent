"""VIP 建档 + 专属服务：身份分级自动判 + 对外安全简报(无价无内部) + Iris简报 + 校验。

价格红线相邻：对外 safe_brief 绝不带 金额/单数/价格/内部阶段词；分级只用单据级数据不碰单价。
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from poc_pharma.db import customer_loyalty as cl


class FakeConn:
    def __init__(self, *, fetchrow=None, fetchval=None):
        self._fetchrow = list(fetchrow or [])
        self._fetchval = list(fetchval or [])

    async def fetchrow(self, sql, *a):
        return self._fetchrow.pop(0) if self._fetchrow else None

    async def fetchval(self, sql, *a):
        return self._fetchval.pop(0) if self._fetchval else None

    async def execute(self, sql, *a):
        return "OK"


# ---------------- 自动分级 ----------------

async def test_derive_新客_零单() -> None:
    conn = FakeConn(fetchrow=[{"cnt": 0, "amount": 0, "last": None}])
    assert await cl.derive(conn, "C1") == "新客"


async def test_derive_流失_久未下单() -> None:
    conn = FakeConn(fetchrow=[{"cnt": 3, "amount": 1000, "last": "x"}], fetchval=[200])
    assert await cl.derive(conn, "C1") == "流失"


async def test_derive_VIP_按累计额() -> None:
    conn = FakeConn(fetchrow=[{"cnt": 2, "amount": 60000, "last": "x"}], fetchval=[10])
    assert await cl.derive(conn, "C1") == "VIP"


async def test_derive_VIP_手动标记() -> None:
    conn = FakeConn(fetchrow=[{"cnt": 1, "amount": 100, "last": "x"}], fetchval=[10])
    assert await cl.derive(conn, "C1", is_vip=True) == "VIP"


async def test_derive_老客_有单不大近期() -> None:
    conn = FakeConn(fetchrow=[{"cnt": 2, "amount": 1000, "last": "x"}], fetchval=[10])
    assert await cl.derive(conn, "C1") == "老客"


# ---------------- 对外安全简报（价格红线相邻）----------------

def test_safe_brief_只回身份偏好_无金额无内部() -> None:
    lo = {"loyalty": "VIP", "amount": 99999.0, "orders": 50}
    prof = {"category_pref": "抗生素", "cooperation_stage": "稳定", "price_sensitivity": "高",
            "profile_notes": "内部机密备注", "decision_maker": "张总"}
    b = cl.safe_brief("王总", lo, prof)
    assert b["loyalty"] == "VIP" and b["is_vip"] is True and b["category_pref"] == "抗生素"
    # 绝不外泄：金额/单数/内部阶段/敏感度/备注/决策人
    assert "amount" not in b and "orders" not in b
    assert "cooperation_stage" not in b and "profile_notes" not in b and "price_sensitivity" not in b
    blob = str(b)
    assert "99999" not in blob and "内部机密备注" not in blob and "张总" not in blob and "稳定" not in blob


# ---------------- set_loyalty 校验 ----------------

async def test_set_loyalty_非法级别_报错() -> None:
    r = await cl.set_loyalty("王总", "钻石卡")
    assert "error" in r          # 校验先于落库（不碰 DB）


async def test_set_loyalty_空名_报错() -> None:
    r = await cl.set_loyalty("", "VIP")
    assert "error" in r


# ---------------- Iris VIP 简报 ----------------

async def test_iris_vip_brief_带身份与服务框架(monkeypatch) -> None:
    import poc_pharma.db.customer_loyalty as cl_mod
    import poc_pharma.db.customer_profile as cp
    import poc_pharma.db.db_client as dbc
    from poc_pharma.agents.client.capabilities import vip

    async def _lo(name):
        return {"loyalty": "VIP", "orders": 10, "amount": 80000.0, "override": "VIP", "last": None}

    async def _gp(conn, name):
        return {"category_pref": "抗生素", "cooperation_stage": "稳定"}

    @asynccontextmanager
    async def _fake():
        yield FakeConn()
    monkeypatch.setattr(cl_mod, "loyalty_for", _lo)
    monkeypatch.setattr(cp, "get_profile", _gp)
    monkeypatch.setattr(dbc, "get_connection", _fake)
    r = await vip.vip_customer_brief("王总")
    assert r["身份分级"] == "VIP" and "高规格" in r["专属服务框架"]
    assert r["成交单数"] == 10        # 内部可见成交统计(非单价)


async def test_iris_vip_brief_空名_报错() -> None:
    from poc_pharma.agents.client.capabilities import vip
    r = await vip.vip_customer_brief("")
    assert "error" in r


# ---------------- 接线：工具已挂 Iris + RBAC ----------------

def test_两个VIP工具已挂Iris() -> None:
    from poc_pharma.agents.client.tool_runner import CLIENT_TOOLS, TOOL_DISPATCH
    names = {t["name"] for t in CLIENT_TOOLS}
    assert "set_customer_loyalty" in names and "vip_customer_brief" in names
    assert "set_customer_loyalty" in TOOL_DISPATCH and "vip_customer_brief" in TOOL_DISPATCH


def test_VIP工具已登记RBAC() -> None:
    from poc_pharma.shared import rbac
    assert "vip_customer_brief" in rbac.ROLE_TOOLS["sales"]
    assert "set_customer_loyalty" in rbac.ROLE_TOOLS["sales"]
