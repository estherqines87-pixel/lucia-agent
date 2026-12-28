"""运行时开关测试：老板后台开/关 FF_RBAC / FF_CHAT_BOUNDARY。

存 Redis(mock)、内存缓存、env 兜底；白名单外的开关拒设。价格红线正交：只管开关、不碰价格。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import runtime_flags


class _FakeRedis:
    def __init__(self):
        self.kv: dict = {}

    async def set(self, k, v, **kw):
        self.kv[k] = v
        return True

    async def get(self, k):
        return self.kv.get(k)


@pytest.fixture
def fake(monkeypatch):
    runtime_flags._CACHE.clear()
    fr = _FakeRedis()

    async def _gr():
        return fr

    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _gr)
    for k in runtime_flags.TOGGLEABLE:
        monkeypatch.delenv(k, raising=False)
    yield fr
    runtime_flags._CACHE.clear()


def test_default_on_for_rbac_off_for_boundary(fake):
    """权限管控出厂默认开；员工聊天边界仍默认关。"""
    assert runtime_flags.is_on("FF_RBAC") is True
    assert runtime_flags.is_on("FF_CHAT_BOUNDARY") is False


def test_env_fallback_when_unset(fake, monkeypatch):
    monkeypatch.setenv("FF_RBAC", "1")
    assert runtime_flags.is_on("FF_RBAC") is True   # Redis 没设过 → 回落 env


async def test_set_updates_cache_immediately(fake):
    await runtime_flags.set_flag("FF_RBAC", True)
    assert runtime_flags.is_on("FF_RBAC") is True


async def test_other_process_picks_up_via_refresh(fake):
    await runtime_flags.set_flag("FF_CHAT_BOUNDARY", True)
    runtime_flags._CACHE.clear()                     # 模拟"别的进程"还没拉
    assert runtime_flags.is_on("FF_CHAT_BOUNDARY") is False
    await runtime_flags.refresh()                     # 刷新循环拉 Redis
    assert runtime_flags.is_on("FF_CHAT_BOUNDARY") is True


async def test_set_rejects_unknown_flag(fake):
    assert "error" in await runtime_flags.set_flag("FF_HACK", True)


async def test_snapshot(fake):
    await runtime_flags.set_flag("FF_RBAC", True)
    snap = runtime_flags.snapshot()
    assert snap["FF_RBAC"] is True and snap["FF_CHAT_BOUNDARY"] is False
