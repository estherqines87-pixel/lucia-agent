"""实例软停门（任务4A）测试：付费激活 / 远程停用——网页+bot 一起断。

默认放行(向后兼容)；vendor 远程停用即时生效+跨进程靠 refresh；license 到期/必需则不激活。
正交价格红线：本门只决定"对不对外服务"，绝不碰价格。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import instance_gate


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict = {}

    async def set(self, k, v, **kw):
        self.kv[k] = v
        return True

    async def get(self, k):
        return self.kv.get(k)


@pytest.fixture
def fake(monkeypatch):
    instance_gate._CACHE.update({"suspended": False, "msg": instance_gate._DEFAULT_MSG})
    fr = _FakeRedis()

    async def _gr():
        return fr

    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _gr)
    for k in ("LICENSE_FILE", "LICENSE_EXPIRES", "LICENSE_REQUIRED"):
        monkeypatch.delenv(k, raising=False)
    yield fr
    instance_gate._CACHE.update({"suspended": False, "msg": instance_gate._DEFAULT_MSG})


# ── 默认：什么都没配 → 放行（自托管/开发不被误停）──
def test_default_active(fake):
    assert instance_gate.license_ok() is True
    assert instance_gate.is_suspended() is False
    assert instance_gate.is_active() is True


# ── vendor 远程停用：即时停 + bot/网页都该断 ──
async def test_remote_suspend_blocks(fake):
    await instance_gate.set_suspended(True, reason="贵司服务已暂停，请联系供应商续费。")
    assert instance_gate.is_suspended() is True
    assert instance_gate.is_active() is False
    assert "暂停" in instance_gate.suspend_message()
    await instance_gate.set_suspended(False)            # 恢复
    assert instance_gate.is_active() is True


async def test_other_process_picks_up_via_refresh(fake):
    await instance_gate.set_suspended(True)
    instance_gate._CACHE["suspended"] = False           # 模拟别的进程还没拉
    assert instance_gate.is_active() is True
    await instance_gate.refresh()                        # 刷新循环拉 Redis
    assert instance_gate.is_active() is False


# ── license：必需但未配 → 不激活；时间锁过期/未过期 ──
def test_license_required_but_unset_blocks(fake, monkeypatch):
    monkeypatch.setenv("LICENSE_REQUIRED", "1")
    assert instance_gate.license_ok() is False
    assert instance_gate.is_active() is False


def test_license_timelock(fake, monkeypatch):
    monkeypatch.setenv("LICENSE_EXPIRES", "2000-01-01")
    assert instance_gate.license_ok() is False           # 过期
    monkeypatch.setenv("LICENSE_EXPIRES", "2099-12-31")
    assert instance_gate.license_ok() is True            # 未过期


def test_status_shape(fake):
    s = instance_gate.status()
    # AI 客服付费模块激活标志随对外客服不再单独收费删除（concierge_activated 不再下发）
    assert set(s) == {"suspended", "license_ok", "active", "message"}


# ── 价格红线正交：停用话术里绝无价格逻辑/数字（防误把价格塞进话术）──
def test_suspend_message_no_price(fake):
    assert "¥" not in instance_gate.suspend_message()
