"""客户画像（ay59）：本地权威存储 + 能力层 + best-effort 飞书镜像 + 工具/RBAC。

价格红线正交：画像不含任何药品价格字段；做方案回复仍由 worker 出口 filter_rx_price 兜底。
"""
from __future__ import annotations

import json

from poc_pharma.agents.client.capabilities import customer_profile as cap
from poc_pharma.db import customer_profile as store
from poc_pharma.db.customer_profile import PROFILE_FIELDS
from poc_pharma.shared.operator_context import current_operator


class FakeConn:
    """记录 execute、按需返回既有行的假连接。"""

    def __init__(self, existing: dict | None = None):
        self.existing = existing
        self.executed: list[str] = []
        self.last_values: tuple | None = None

    async def execute(self, sql, *args):
        self.executed.append(sql)
        if "INSERT INTO customer_profiles" in sql:
            self.last_values = args
        return "OK"

    async def fetchrow(self, sql, *args):
        return self.existing


async def test_upsert_多租户_跨企业同名客户_复合键各归各行(monkeypatch) -> None:
    """F3 残差收口：复合唯一键 (COALESCE(enterprise_id,0), customer_name) 取代「同名拒写」——
    企业 1 已有「协和医院」时，企业 2 照样能写自己的「协和医院」，各归各行互不抢写。"""
    from poc_pharma.shared import tenant

    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    tenant.reset_cache()

    conn = FakeConn(existing=None)   # 企业 2 名下查不到该客户（企业 1 的行按 eid 过滤不可见）
    r = await store.upsert_profile(conn, "协和医院", {"institution_type": "医院"}, eid=2)
    assert "error" not in r
    ins = [s for s in conn.executed if "INSERT INTO customer_profiles" in s]
    assert ins and "ON CONFLICT (COALESCE(enterprise_id, 0), customer_name)" in ins[0]
    tenant.reset_cache()


async def test_upsert_多租户_归属不明_拒写fail_closed(monkeypatch) -> None:
    """多租户下 eid=None（认不出操作者归属）→ 拒写，与读侧 get_profile fail-closed 对称。"""
    from poc_pharma.shared import tenant

    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    tenant.reset_cache()

    conn = FakeConn()
    r = await store.upsert_profile(conn, "协和医院", {"institution_type": "医院"}, eid=None)
    assert "error" in r
    assert not any("INSERT INTO customer_profiles" in s for s in conn.executed)
    tenant.reset_cache()


async def test_ensure_table_复合唯一索引先建_旧主键后摘_单租户零改动() -> None:
    """迁移顺序契约：先 CREATE UNIQUE INDEX(COALESCE) 再 DROP 旧 pkey——任一时刻唯一约束在位；
    建表 DDL 不再声明单列 PRIMARY KEY（唯一性全靠复合索引，单租户 COALESCE(NULL→0) 等价原主键）。"""
    conn = FakeConn()
    await store.ensure_table(conn)
    joined = "\n".join(conn.executed)
    assert "PRIMARY KEY" not in store._DDL
    idx = joined.find("uq_customer_profiles_ent_name")
    drop = joined.find("DROP CONSTRAINT IF EXISTS customer_profiles_pkey")
    assert 0 <= idx < drop, "必须先建复合唯一索引、后摘旧主键"
    assert "COALESCE(enterprise_id, 0)" in joined


async def test_upsert_多租户_同名客户归属本企业_照常写(monkeypatch) -> None:
    from poc_pharma.shared import tenant

    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    tenant.reset_cache()

    class OwnConn(FakeConn):
        async def fetchrow(self, sql, *args):
            if "SELECT enterprise_id FROM customer_profiles" in sql:
                return {"enterprise_id": 2}   # 已归属本企业 2
            return self.existing

    conn = OwnConn(existing={f: "" for f in PROFILE_FIELDS})
    r = await store.upsert_profile(conn, "协和医院", {"institution_type": "医院"}, eid=2)
    assert "error" not in r
    assert any("INSERT INTO customer_profiles" in s for s in conn.executed)
    tenant.reset_cache()


# ---------------- 本地存储：合并 upsert ----------------

async def test_upsert_只覆盖本次非空字段_其余保留() -> None:
    existing = {f: "" for f in PROFILE_FIELDS}
    existing.update({"customer_name": "成都安康", "institution_type": "连锁药店", "pain_points": "账期紧"})
    conn = FakeConn(existing=existing)
    merged = await store.upsert_profile(
        conn, "成都安康", {"price_sensitivity": "高", "pain_points": ""}, updated_by="ou_s"
    )
    assert merged["price_sensitivity"] == "高"        # 本次给 → 更新
    assert merged["pain_points"] == "账期紧"            # 本次空 → 保留旧
    assert merged["institution_type"] == "连锁药店"     # 本次未给 → 保留旧
    assert any("INSERT INTO customer_profiles" in s for s in conn.executed)


async def test_upsert_空客户名_报错() -> None:
    conn = FakeConn()
    r = await store.upsert_profile(conn, "  ", {"institution_type": "医院"})
    assert "error" in r


async def test_get_profile_无_返回None() -> None:
    conn = FakeConn(existing=None)
    assert await store.get_profile(conn, "查无此人") is None


def test_价格红线_画像schema绝无价格金额字段() -> None:
    for banned in ("unit_price", "factory_price", "wholesale_price", "retail_price",
                   "vip_price", "agreed_price", "applicable_price", "price", "amount"):
        assert banned not in PROFILE_FIELDS  # price_sensitivity 是"敏感度"不是金额，且全名不等于 banned


# ---------------- 能力层：录入带 operator + best-effort 镜像 ----------------

async def test_录入_带operator_且镜像best_effort(monkeypatch) -> None:
    saved: dict = {}

    async def fake_save(name, payload, updated_by=""):
        saved.update(name=name, payload=payload, by=updated_by)
        return {"customer_name": name, **payload, "updated_by": updated_by}

    async def fake_mirror(name, merged):
        return True

    monkeypatch.setattr(cap.store, "save_profile", fake_save)
    monkeypatch.setattr("poc_pharma.feishu.profile_board.mirror_profile", fake_mirror)
    current_operator.set("ou_sales1")
    r = await cap.update_customer_profile(customer="成都安康", institution_type="连锁药店", pain_points="账期紧")
    assert saved["by"] == "ou_sales1"
    assert saved["name"] == "成都安康"
    assert "已更新" in r["reply"]


async def test_录入_空客户名_报错() -> None:
    r = await cap.update_customer_profile(customer="")
    assert "error" in r


async def test_录入_无任何字段_报错() -> None:
    r = await cap.update_customer_profile(customer="成都安康")  # 只给名、无画像内容
    assert "error" in r


async def test_读取_命中_格式化含建议(monkeypatch) -> None:
    async def fake_load(name):
        return {f: "" for f in PROFILE_FIELDS} | {"institution_type": "连锁药店", "price_sensitivity": "高"}

    monkeypatch.setattr(cap.store, "load_profile", fake_load)
    r = await cap.get_customer_profile(customer="成都安康")
    assert r["found"] is True
    assert "连锁药店" in r["reply"]
    assert r["profile"]["price_sensitivity"] == "高"


async def test_读取_无画像_引导录入(monkeypatch) -> None:
    async def fake_load(name):
        return None

    monkeypatch.setattr(cap.store, "load_profile", fake_load)
    r = await cap.get_customer_profile(customer="陌生客户")
    assert r["found"] is False and "暂无" in r["reply"]


# ---------------- best-effort 镜像：失败绝不抛 ----------------

async def test_镜像_无凭据失败_静默返回False(monkeypatch) -> None:
    from poc_pharma.feishu import profile_board

    def boom():
        raise RuntimeError("no creds")

    monkeypatch.setattr(profile_board, "_client", boom)
    ok = await profile_board.mirror_profile("成都安康", {f: "" for f in PROFILE_FIELDS})
    assert ok is False


# ---------------- 工具登记 + 分发 + RBAC ----------------

async def test_两个画像工具登记到Iris() -> None:
    from poc_pharma.agents.client.tool_runner import CLIENT_TOOLS

    names = {t["name"] for t in CLIENT_TOOLS}
    assert {"update_customer_profile", "get_customer_profile"} <= names


async def test_get_customer_profile登记到Aria() -> None:
    from poc_pharma.agents.sales.tool_runner import SALES_TOOLS

    names = {t["name"] for t in SALES_TOOLS}
    assert "get_customer_profile" in names


def test_rbac_画像权限_销售运营可用_经理只读_default不可(monkeypatch) -> None:
    from poc_pharma.shared import rbac

    monkeypatch.setenv("FF_RBAC", "1")
    monkeypatch.setenv("RBAC_MEMBERS", json.dumps({
        "ou_s": "sales", "ou_ops": "ops", "ou_m": "manager", "ou_d": "default",
    }))
    rbac._ROLE_CACHE.clear()
    try:
        for op in ("ou_s", "ou_ops"):
            current_operator.set(op)
            assert rbac.can_use("update_customer_profile") is True
            assert rbac.can_use("get_customer_profile") is True
        current_operator.set("ou_m")  # 经理：只读画像，不录
        assert rbac.can_use("get_customer_profile") is True
        assert rbac.can_use("update_customer_profile") is False
        current_operator.set("ou_d")  # 基础员工：都不行（客户数据敏感）
        assert rbac.can_use("get_customer_profile") is False
        assert rbac.can_use("update_customer_profile") is False
    finally:
        rbac._ROLE_CACHE.clear()
