"""测试共用替身：沿用海外通道测试（test_channels）的 env 夹具与 FakeRedis / Net，零真网络 / 零真库 / 零真大模型。"""
from __future__ import annotations

from typing import Any

import pytest

from poc_pharma.tests.unit import test_channels as _tc

FakeRedis = _tc.FakeRedis
Net = _tc.Net


class FakeRedisH(FakeRedis):
    """多几个哈希 / 列表操作（凭证仓 creds.py、邮件 / 短信等模块用）。"""

    async def hget(self, k: str, f: str) -> Any:
        return self.h.get(k, {}).get(f)

    async def hdel(self, k: str, *fs: str) -> int:
        d = self.h.get(k, {})
        return sum(1 for f in fs if d.pop(f, None) is not None)

    async def incr(self, k: str) -> int:
        v = int(self.kv.get(k, 0)) + 1
        self.kv[k] = str(v)
        return v

    async def incrby(self, k: str, n: int) -> int:
        v = int(self.kv.get(k, 0)) + int(n)
        self.kv[k] = str(v)
        return v


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    """与 test_channels.env 同一个夹具（直接复用其函数体）。"""
    return _tc.env._get_wrapped_function()(monkeypatch)
