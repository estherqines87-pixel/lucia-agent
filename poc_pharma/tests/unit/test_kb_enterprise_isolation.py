"""知识库企业隔离。

安全设计核心：
- 单租户客户机（is_multi_tenant=False）→ scope 原样（裸 internal）·对部署客户零改动·绝不弄坏其已有库；
- 中央多租户（≥2 企业挤一套库）→ internal:{eid} 命名空间，A 只搜自己、拒客户端传别家 scope。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import kb_tool, tenant


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    monkeypatch.delenv("KB_INTERNAL_SCOPE", raising=False)
    tenant.reset_cache()
    yield
    tenant.reset_cache()


def _pin_mode(monkeypatch, multi: bool, own: int | None = None):
    async def _mt():
        return multi

    async def _own():
        return own

    monkeypatch.setattr(tenant, "is_multi_tenant", _mt)
    monkeypatch.setattr(tenant, "own_eid", _own)


# ---------------- 检索端 _internal_scope ----------------

async def test_单租户检索scope不变(monkeypatch):
    _pin_mode(monkeypatch, multi=False)
    assert await kb_tool._internal_scope("internal", "oc_group1") == "internal"


async def test_多租户检索按会话企业命名空间(monkeypatch):
    _pin_mode(monkeypatch, multi=True)

    async def _eid(chat_id=None, operator=None):
        return 14 if chat_id == "dash:14:u1" else None
    monkeypatch.setattr(tenant, "current_eid", _eid)
    assert await kb_tool._internal_scope("internal", "dash:14:u1") == "internal:14"


async def test_多租户无法归属检索匹配空(monkeypatch):
    """中央多租户 + 飞书原生 chat（无法派生 eid）→ internal:__none__（搜不到任何真数据·绝不串）。"""
    _pin_mode(monkeypatch, multi=True)

    async def _eid(chat_id=None, operator=None):
        return None
    monkeypatch.setattr(tenant, "current_eid", _eid)
    sc = await kb_tool._internal_scope("internal", "oc_native")
    assert sc == "internal:__none__"


# ---------------- 上传/管理端 _kb_scope ----------------

async def test_单租户上传scope原样(monkeypatch):
    from poc_pharma import dashboard_api
    _pin_mode(monkeypatch, multi=False)
    assert await dashboard_api._kb_scope("", {"enterprise_id": 3}) == "internal"
    assert await dashboard_api._kb_scope("internal", {"enterprise_id": 3}) == "internal"


async def test_多租户上传归本企业(monkeypatch):
    from poc_pharma import dashboard_api
    _pin_mode(monkeypatch, multi=True, own=None)
    assert await dashboard_api._kb_scope("", {"enterprise_id": 7}) == "internal:7"


async def test_多租户拒客户端传别家scope(monkeypatch):
    """管理端点 scope 是客户端任意串→能读/删别家库。多租户下一律强制落本企业。"""
    from poc_pharma import dashboard_api
    _pin_mode(monkeypatch, multi=True, own=None)
    # 老板企业=7，却传 internal:99（别家）→ 必须落回 internal:7，绝不操作别家库
    assert await dashboard_api._kb_scope("internal:99", {"enterprise_id": 7}) == "internal:7"
    assert await dashboard_api._kb_scope("randomscope", {"enterprise_id": 7}) == "internal:7"


async def test_对外客服库多租户下不动(monkeypatch):
    from poc_pharma import dashboard_api
    _pin_mode(monkeypatch, multi=True, own=None)
    assert await dashboard_api._kb_scope("concierge_kb", {"enterprise_id": 7}) == "concierge_kb"


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
