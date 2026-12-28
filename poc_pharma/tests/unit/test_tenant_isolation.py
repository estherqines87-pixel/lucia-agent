"""企业租户隔离咽喉 shared/tenant.py（地基）。

钉死单租户/多租户/派生三种拓扑的 eid 解析语义——所有隔离过滤都依赖它，必须磐石可靠。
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


# ---------------- chat_id 派生（前端不可伪造） ----------------

@pytest.mark.parametrize("cid,exp", [
    ("dash:14:u5:conv1", 14),
    ("dash:7:u1", 7),
    ("dash:14", None),          # 缺 uid 段 → 不认（防半截伪造）
    ("oc_feishu_native", None),  # 飞书原生 → None
    ("dash:abc:u1", None),       # eid 非数字 → None
    (None, None),
    ("", None),
])
def test_eid_from_chat_id(cid, exp):
    assert tenant.eid_from_chat_id(cid) == exp


# ---------------- own_eid：单租户 vs 多租户 ----------------

async def test_own_eid_env显式最高优先(monkeypatch):
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "42")
    tenant.reset_cache()
    assert await tenant.own_eid() == 42


async def test_own_eid_单租户认领唯一企业(monkeypatch):
    async def _one(*a, **k):
        return [{"enterprise_id": 3}]
    _patch_fetch(monkeypatch, _one)
    assert await tenant.own_eid() == 3


async def test_own_eid_多租户不认领(monkeypatch):
    async def _two(*a, **k):
        return [{"enterprise_id": 1}, {"enterprise_id": 2}]
    _patch_fetch(monkeypatch, _two)
    assert await tenant.own_eid() is None   # ≥2 家 → 中央多租户 → None（迫使精确归属）


async def test_own_eid_零企业不认领(monkeypatch):
    async def _none(*a, **k):
        return []
    _patch_fetch(monkeypatch, _none)
    assert await tenant.own_eid() is None


# ---------------- current_eid：优先级链 ----------------

async def test_current_eid_chat优先于兜底(monkeypatch):
    async def _one(*a, **k):
        return [{"enterprise_id": 3}]
    _patch_fetch(monkeypatch, _one)
    # chat 派生出 9，即使本机 own=3，也认 chat（多租户下就是这样精确归属）
    assert await tenant.current_eid(chat_id="dash:9:u1") == 9


async def test_current_eid_单租户兜底own(monkeypatch):
    async def _one(*a, **k):
        return [{"enterprise_id": 3}]
    _patch_fetch(monkeypatch, _one)
    # 飞书原生 chat_id 无法派生 → 落 own_eid=3（单租户不破坏）
    assert await tenant.current_eid(chat_id="oc_xxx") == 3


async def test_current_eid_多租户无法归属返回None(monkeypatch):
    async def _two(*a, **k):
        return [{"enterprise_id": 1}, {"enterprise_id": 2}]
    _patch_fetch(monkeypatch, _two)
    # 中央多租户 + 飞书原生 chat + 无 operator → None → 调用方 fail-closed（绝不串）
    assert await tenant.current_eid(chat_id="oc_xxx") is None


# ---------------- is_multi_tenant 纯 env 开关（加固·客户永不误触） ----------------

async def test_multi_tenant_默认关(monkeypatch):
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    tenant.reset_cache()
    assert await tenant.is_multi_tenant() is False   # 客户机从不设 → 恒单租户


async def test_multi_tenant_中央显式开(monkeypatch):
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    tenant.reset_cache()
    assert await tenant.is_multi_tenant() is True


async def test_钉INSTANCE_ENTERPRISE_ID强制单租户(monkeypatch):
    """即便误开 FF_MULTI_TENANT，钉了实例企业号 → 仍单租户（双保险·绝不破客户库）。"""
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "1")
    tenant.reset_cache()
    assert await tenant.is_multi_tenant() is False


# ---------------- scope_kb 企业命名空间 ----------------

def test_scope_kb():
    assert tenant.scope_kb("internal", 14) == "internal:14"
    assert tenant.scope_kb("internal", None) == "internal"       # 无 eid → 裸（向后兼容）
    assert tenant.scope_kb("internal:9", 14) == "internal:9"     # 已带 eid → 不重复加
    assert tenant.scope_kb("", 14) == ""


def _patch_fetch(monkeypatch, fetch_fn):
    """把 db_client.get_connection 打桩成返回 conn.fetch=fetch_fn 的假连接。"""
    class _Conn:
        async def fetch(self, *a, **k):
            return await fetch_fn(*a, **k)

    class _Ctx:
        async def __aenter__(self):
            return _Conn()

        async def __aexit__(self, *a):
            return False

    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", lambda: _Ctx())
    tenant.reset_cache()


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
