"""开放接口测试共用替身：内存缓存库 / 内存账号表 / 内存钥匙库，零真库零真网络零真模型。"""
from __future__ import annotations

import time
from typing import Any

import pytest

from poc_pharma.shared import open_api_keys as ok


class FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}
        self.h: dict[str, dict[str, Any]] = {}
        self.ttl: dict[str, int] = {}
        self.lists: dict[str, list[str]] = {}

    async def incr(self, k: str) -> int:
        v = int(self.kv.get(k, 0)) + 1
        self.kv[k] = v
        return v

    async def expire(self, k: str, s: int) -> bool:
        self.ttl[k] = int(s)
        return True

    async def get(self, k: str) -> Any:
        return self.kv.get(k)

    async def set(self, k: str, v: Any, ex: int | None = None, nx: bool = False) -> Any:
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True

    async def delete(self, *ks: str) -> int:
        return sum(1 for k in ks if self.kv.pop(k, None) is not None)

    async def exists(self, k: str) -> int:
        return int(k in self.kv or k in self.h)

    async def sadd(self, k: str, *vs: str) -> int:
        s = self.kv.setdefault(k, set())
        s.update(vs)
        return len(vs)

    async def hincrbyfloat(self, k: str, f: str, n: float) -> float:
        d = self.h.setdefault(k, {})
        d[f] = float(d.get(f, 0.0)) + float(n)
        return d[f]

    async def hgetall(self, k: str) -> dict[str, Any]:
        return dict(self.h.get(k, {}))

    async def hset(self, k: str, f: str | None = None, v: Any = None, mapping: dict | None = None) -> int:
        d = self.h.setdefault(k, {})
        if mapping:
            d.update(mapping)
        if f is not None:
            d[f] = v
        return 1

    async def lpush(self, k: str, *vs: str) -> int:
        lst = self.lists.setdefault(k, [])
        for v in vs:
            lst.insert(0, v)
        return len(lst)

    async def ltrim(self, k: str, a: int, b: int) -> bool:
        self.lists[k] = self.lists.get(k, [])[a:b + 1]
        return True


BOSS = {"user_id": 1, "account": "boss@x", "name": "老板", "role": "boss", "enterprise_id": 7, "open_id": ""}
ACCOUNTS: dict[int, dict[str, Any]] = {
    1: BOSS,
    2: {"user_id": 2, "account": "api@x", "name": "接口专用", "role": "sales", "enterprise_id": 7, "open_id": ""},
    3: {"user_id": 3, "account": "boss2@x", "name": "另一位老板", "role": "boss", "enterprise_id": 7, "open_id": ""},
    4: {"user_id": 4, "account": "mgr@x", "name": "经理", "role": "manager", "enterprise_id": 7, "open_id": ""},
}


def setup_c5(monkeypatch: pytest.MonkeyPatch) -> Any:
    """内存钥匙库 + 假缓存库 + 假账号 + 开关开着 + 私有化形态 + 没锁定。返回一个小盒子（可再改）。"""
    mem = ok.use_memory()
    fr = FakeRedis()
    state: dict[str, Any] = {"flag": True, "hosted": False, "locked": False, "disabled": set(), "redis": fr,
                             "mem": mem}

    async def _redis() -> Any:
        return fr

    async def _acct(eid: int, uid: int) -> dict[str, Any] | None:
        a = ACCOUNTS.get(int(uid))
        if not a or a["enterprise_id"] != eid or int(uid) in state["disabled"]:
            return None
        return dict(a)

    async def _accts(eid: int) -> list[dict[str, Any]]:
        return [{"user_id": a["user_id"], "name": a["name"], "role": a["role"]} for a in ACCOUNTS.values()
                if a["enterprise_id"] == eid]

    async def _locked(eid: Any) -> bool:
        return bool(state["locked"])

    monkeypatch.setattr(ok, "_redis", _redis)
    monkeypatch.setattr(ok, "load_account", _acct)
    monkeypatch.setattr(ok, "list_accounts", _accts)
    monkeypatch.setattr(ok, "flag_on", lambda eid: bool(state["flag"]))
    monkeypatch.setattr(ok, "enabled_here", lambda: not state["hosted"])
    from poc_pharma.shared import lockdown
    monkeypatch.setattr(lockdown, "is_locked", _locked)
    from poc_pharma.shared import webauth

    async def _active(eid: Any) -> bool:
        return True
    monkeypatch.setattr(webauth, "enterprise_active", _active)
    signals: list[Any] = []
    from poc_pharma.shared import argus

    async def _sig(eid: Any, f: Any = None, **k: Any) -> bool:
        signals.append((eid, f))
        return True
    monkeypatch.setattr(argus, "signal", _sig)
    state["signals"] = signals
    state["now"] = time.time
    return state
