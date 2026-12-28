"""上线激活编排：默认在线(向后兼容) + 上线开关 + 四项就绪检查。

钉死：①默认在线(现网不受影响) ②set_online 切换 ③readiness 四项 ④Redis 挂 refresh 保旧值。
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from poc_pharma.shared import go_live as gl


def _reset():
    gl._CACHE["online"] = True


def test_默认在线() -> None:
    _reset()
    assert gl.is_online() is True   # 向后兼容：现网/老实例照常服务


async def test_set_online_切换(monkeypatch) -> None:
    _reset()

    class _R:
        async def set(self, *a, **k):
            return True

        async def get(self, *a):
            return None
    async def _r():
        return _R()
    monkeypatch.setattr(gl, "_redis", _r)
    await gl.set_online(False)
    assert gl.is_online() is False and "建设中" in gl.offline_message()
    await gl.set_online(True)
    assert gl.is_online() is True


async def test_refresh_redis挂_保旧值(monkeypatch) -> None:
    _reset()

    async def _boom():
        raise RuntimeError("redis down")
    monkeypatch.setattr(gl, "_redis", _boom)
    await gl.refresh()              # 不抛
    assert gl.is_online() is True   # 保留旧值(默认在线)，绝不误停


async def test_readiness_四项检查(monkeypatch) -> None:
    _reset()

    class _Conn:
        async def fetchval(self, sql, *a):
            if "kb_chunks" in sql:
                return 10
            if "products" in sql:
                return 0          # 产品没导 → 该项 not ok
            if "app_users" in sql:
                return 3
            return 0

    @asynccontextmanager
    async def _fake():
        yield _Conn()
    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", _fake)
    r = await gl.readiness()
    checks = {c["key"]: c["ok"] for c in r["checks"]}
    assert checks["kb"] is True and checks["product"] is False and checks["staff"] is True
    assert r["ready"] is False        # 有一项没就绪 → 整体未就绪
    assert r["online"] is True
