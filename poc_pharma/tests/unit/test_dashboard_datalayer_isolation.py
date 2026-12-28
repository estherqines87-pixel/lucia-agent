"""中央 Dashboard 数据层企业隔离（审批/监控/画像 A 见 B）。

安全设计同 KB：单租户不过滤（本库即本企业·对客户零改动）；多租户按 eid 严格隔离。
本文件用打桩验证"多租户下过滤子句/参数正确带上 eid、单租户下不带"。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import tenant


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    tenant.reset_cache()
    yield
    tenant.reset_cache()


def _pin_multi(monkeypatch, multi: bool):
    async def _mt():
        return multi
    monkeypatch.setattr(tenant, "is_multi_tenant", _mt)


# ---------------- 审批单 list_requests ----------------

async def test_审批_多租户带企业过滤(monkeypatch):
    from poc_pharma.shared import approval_gate
    _pin_multi(monkeypatch, True)
    seen = {}

    class _Conn:
        async def execute(self, *a, **k):
            return None

        async def fetch(self, sql, *args):
            seen["sql"], seen["args"] = sql, args
            return []

    class _Ctx:
        async def __aenter__(self):
            return _Conn()

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(approval_gate, "get_connection", lambda: _Ctx())
    approval_gate._schema_ready = True
    await approval_gate.list_requests("PENDING", eid=7)
    assert "enterprise_id" in seen["sql"] and 7 in seen["args"]


async def test_审批_单租户不带企业过滤(monkeypatch):
    from poc_pharma.shared import approval_gate
    _pin_multi(monkeypatch, False)
    seen = {}

    class _Conn:
        async def execute(self, *a, **k):
            return None

        async def fetch(self, sql, *args):
            seen["sql"] = sql
            return []

    class _Ctx:
        async def __aenter__(self):
            return _Conn()

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(approval_gate, "get_connection", lambda: _Ctx())
    approval_gate._schema_ready = True
    await approval_gate.list_requests("PENDING", eid=7)
    where = seen["sql"].split(" FROM ", 1)[1]   # 列表改为显式列名（不拉 payload），只看 FROM 之后的条件
    assert "enterprise_id" not in where   # 单租户 → 不加企业过滤（不破坏客户）


# ---------------- 客户画像 list_profiles ----------------

async def test_画像_多租户带企业过滤(monkeypatch):
    from poc_pharma.db import customer_profile
    _pin_multi(monkeypatch, True)
    seen = {}

    class _Conn:
        async def execute(self, *a, **k):
            return None

        async def fetch(self, sql, *args):
            seen["sql"], seen["args"] = sql, args
            return []

    class _Ctx:
        async def __aenter__(self):
            return _Conn()

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(customer_profile, "get_connection", lambda: _Ctx())
    await customer_profile.list_profiles(50, eid=9)
    assert "enterprise_id" in seen["sql"] and 9 in seen["args"]


async def test_画像_单租户全量(monkeypatch):
    from poc_pharma.db import customer_profile
    _pin_multi(monkeypatch, False)
    seen = {}

    class _Conn:
        async def execute(self, *a, **k):
            return None

        async def fetch(self, sql, *args):
            seen["sql"] = sql
            return []

    class _Ctx:
        async def __aenter__(self):
            return _Conn()

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(customer_profile, "get_connection", lambda: _Ctx())
    await customer_profile.list_profiles(50, eid=9)
    assert "enterprise_id" not in seen["sql"]


# ---------------- 员工监控 aggregate ----------------

async def test_监控_多租户按本企业成员过滤(monkeypatch):
    from poc_pharma.shared import employee_monitor as em
    _pin_multi(monkeypatch, True)
    seen = []

    class _Conn:
        async def execute(self, *a, **k):
            return None

        async def fetch(self, sql, *args):
            seen.append(sql)
            return []

    await em.aggregate(_Conn(), days=7, eid=5)
    joined = " ".join(seen)
    assert "app_users" in joined and "enterprise_id=5" in joined


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
