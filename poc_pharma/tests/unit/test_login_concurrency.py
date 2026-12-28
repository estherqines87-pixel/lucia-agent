"""登录高并发加固。

锁的契约:authenticate 的 scrypt 校验必须在线程池跑(不卡事件循环),并发登录真并行。
价格红线/隔离正交:只动"在哪个线程算"，不动任何判定逻辑。
"""
from __future__ import annotations

import asyncio
import threading
import time

from poc_pharma.shared import webauth


async def test_authenticate_offloads_scrypt(monkeypatch):
    main_tid = threading.get_ident()
    seen: dict = {}

    def fake_verify(pw, stored):
        seen["tid"] = threading.get_ident()
        return True
    monkeypatch.setattr(webauth, "verify_password", fake_verify)

    async def fake_get_user(acc):
        return {"account": acc, "password_hash": "x", "status": "active"}
    monkeypatch.setattr(webauth, "get_user", fake_get_user)

    u = await webauth.authenticate("boss", "pw")
    assert u is not None
    assert seen["tid"] != main_tid          # scrypt 不在事件循环线程里跑


async def test_concurrent_logins_run_parallel(monkeypatch):
    """5 个并发登录、每次校验阻塞 0.1s:并行应远小于串行 0.5s(取宽松阈值防 CI 抖动)。"""
    def slow_verify(pw, stored):
        time.sleep(0.1)
        return True
    monkeypatch.setattr(webauth, "verify_password", slow_verify)

    async def fake_get_user(acc):
        return {"account": acc, "password_hash": "x", "status": "active"}
    monkeypatch.setattr(webauth, "get_user", fake_get_user)

    t0 = time.monotonic()
    rs = await asyncio.gather(*(webauth.authenticate(f"u{i}", "pw") for i in range(5)))
    dt = time.monotonic() - t0
    assert all(rs)
    assert dt < 0.4, f"并发登录仍在串行(耗时 {dt:.2f}s)"
