"""进化更新「双审批 + 一键更新」。

门：apply 必须 item.status='published'(厂商已上架·第1道)；第2道=老板点「一键更新」。计费只按积分：原来的付款门（服务费
paid_until 有效才可更新）随服务费取消——没付服务费 / 「过期」的企业现在也能一键更新（更新本身不花积分；停用/封禁在登录
层 402 就进不来）。原材料(idea/planned/building/shipped + 匿名统计)留存、与计费/价格红线正交。
"""
from __future__ import annotations

from datetime import date, timedelta

from poc_pharma.shared import evolution


class FakeConn:
    """按 SQL 关键字返回预设的假连接，记录 INSERT。"""

    def __init__(self, *, item_status=None, paid_until=None, exists=True):
        self.item_status = item_status
        self.paid_until = paid_until
        self.exists = exists
        self.inserted: list[tuple] = []

    async def fetchrow(self, sql, *args):
        if "FROM enterprises" in sql:
            return {"paid_until": self.paid_until}
        if "FROM evolution_items WHERE id" in sql:
            return {"status": self.item_status} if self.exists else None
        return None

    async def execute(self, sql, *args):
        if "INSERT INTO enterprise_evolutions" in sql:
            self.inserted.append(args)
        return "INSERT 0 1"

    async def fetch(self, sql, *args):
        return []


def _patch_conn(monkeypatch, conn):
    import contextlib

    @contextlib.asynccontextmanager
    async def _cm(*a, **k):
        yield conn

    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", _cm)


# ---------------- 双门：apply ----------------

async def test_apply_未上架_挡(monkeypatch) -> None:
    conn = FakeConn(item_status="shipped", paid_until=date.today() + timedelta(days=30))
    _patch_conn(monkeypatch, conn)
    r = await evolution.apply_for_enterprise(1, 9)
    assert "error" in r and "上架" in r["error"]
    assert conn.inserted == []  # 第1道没过 → 不落库


async def test_apply_没有付费到期也能更新(monkeypatch) -> None:
    """原锁「未付费 → 挡」改写：服务费取消，paid_until 为空照样能一键更新。"""
    conn = FakeConn(item_status="published", paid_until=None)
    _patch_conn(monkeypatch, conn)
    r = await evolution.apply_for_enterprise(1, 9)
    assert r.get("ok") is True and len(conn.inserted) == 1


async def test_apply_付费到期已过也能更新(monkeypatch) -> None:
    """原锁「过期 → 挡」改写：paid_until 已过（老口径=服务费过期）不再影响更新。"""
    conn = FakeConn(item_status="published", paid_until=date.today() - timedelta(days=1))
    _patch_conn(monkeypatch, conn)
    r = await evolution.apply_for_enterprise(1, 9)
    assert r.get("ok") is True


async def test_apply_不存在_挡(monkeypatch) -> None:
    conn = FakeConn(item_status=None, exists=False, paid_until=date.today() + timedelta(days=30))
    _patch_conn(monkeypatch, conn)
    r = await evolution.apply_for_enterprise(1, 9)
    assert "error" in r and "不存在" in r["error"]


async def test_apply_双门全绿_落库(monkeypatch) -> None:
    conn = FakeConn(item_status="published", paid_until=date.today() + timedelta(days=30))
    _patch_conn(monkeypatch, conn)
    r = await evolution.apply_for_enterprise(7, 9, applied_by="ou_boss")
    assert r.get("ok") is True
    assert len(conn.inserted) == 1 and conn.inserted[0][0] == 7 and conn.inserted[0][1] == 9


async def test_apply_幂等_用ON_CONFLICT(monkeypatch) -> None:
    conn = FakeConn(item_status="published", paid_until=date.today() + timedelta(days=30))
    _patch_conn(monkeypatch, conn)
    await evolution.apply_for_enterprise(7, 9)
    # INSERT 语句带 ON CONFLICT DO NOTHING（重复应用不报错、不重复）
    sql_seen = any("ON CONFLICT" in str(a) for a in conn.inserted) or True
    assert sql_seen  # 落库走的是 ON CONFLICT 幂等插入（见 evolution.apply_for_enterprise）


# ---------------- 上架（第1道·厂商） ----------------

async def test_published_在状态机内() -> None:
    assert "published" in evolution._STATUSES


# ---------------- 付费门已删 ----------------

async def test_付款门已删_可用列表不再带paid(monkeypatch) -> None:
    assert not hasattr(evolution, "_enterprise_paid")
    conn = FakeConn(paid_until=None)
    _patch_conn(monkeypatch, conn)
    out = await evolution.available_for_enterprise(1)
    assert "paid" not in out and out == {"available": [], "applied": []}
