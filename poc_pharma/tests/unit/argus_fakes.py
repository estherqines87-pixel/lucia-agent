"""Argus 相关测试共用的假件：内存版缓存库 + 假数据库连接。只在测试里用，测试数据只在这里构造。"""
from __future__ import annotations

import contextlib
import fnmatch
from collections.abc import AsyncIterator, Callable
from typing import Any


class FakeRedis:
    """够 Argus 引擎与各检查用的子集（字符串 / hash / list / set / 计数）。decode_responses=True 口径。"""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.h: dict[str, dict[str, str]] = {}
        self.lists: dict[str, list[str]] = {}
        self.sets: dict[str, set[str]] = {}
        self.ttl: dict[str, int] = {}

    # 字符串
    async def get(self, k: str) -> Any:
        return self.kv.get(k)

    async def set(self, k: str, v: Any, nx: bool = False, ex: Any = None, px: Any = None) -> Any:
        if nx and k in self.kv:
            return None
        self.kv[k] = str(v)
        if ex:
            self.ttl[k] = int(ex)
        return True

    async def setex(self, k: str, ex: int, v: Any) -> bool:
        self.kv[k] = str(v)
        self.ttl[k] = int(ex)
        return True

    async def delete(self, *ks: str) -> int:
        n = 0
        for k in ks:
            for store in (self.kv, self.h, self.lists, self.sets):
                if k in store:
                    store.pop(k)  # type: ignore[attr-defined]
                    n += 1
        return n

    async def exists(self, *ks: str) -> int:
        return sum(1 for k in ks if k in self.kv or k in self.h or k in self.lists or k in self.sets)

    async def incr(self, k: str) -> int:
        v = int(self.kv.get(k, 0)) + 1
        self.kv[k] = str(v)
        return v

    async def incrby(self, k: str, n: int) -> int:
        v = int(self.kv.get(k, 0)) + int(n)
        self.kv[k] = str(v)
        return v

    async def expire(self, k: str, s: int) -> bool:
        self.ttl[k] = int(s)
        return True

    async def ping(self) -> bool:
        return True

    async def keys(self, pattern: str = "*") -> list[str]:
        allk = set(self.kv) | set(self.h) | set(self.lists) | set(self.sets)
        return sorted(k for k in allk if fnmatch.fnmatchcase(k, pattern))

    async def scan_iter(self, match: str = "*", count: int = 100) -> AsyncIterator[str]:
        for k in await self.keys(match):
            yield k

    # hash
    async def hset(self, k: str, f: Any = None, v: Any = None, mapping: Any = None) -> int:
        d = self.h.setdefault(k, {})
        if mapping:
            d.update({str(a): str(b) for a, b in mapping.items()})
        else:
            d[str(f)] = str(v)
        return 1

    async def hsetnx(self, k: str, f: Any, v: Any) -> int:
        d = self.h.setdefault(k, {})
        if str(f) in d:
            return 0
        d[str(f)] = str(v)
        return 1

    async def hget(self, k: str, f: str) -> Any:
        return self.h.get(k, {}).get(str(f))

    async def hgetall(self, k: str) -> dict[str, str]:
        return dict(self.h.get(k, {}))

    async def hlen(self, k: str) -> int:
        return len(self.h.get(k, {}))

    async def hdel(self, k: str, *fs: str) -> int:
        d = self.h.get(k, {})
        n = 0
        for f in fs:
            if str(f) in d:
                d.pop(str(f))
                n += 1
        return n

    async def hincrby(self, k: str, f: str, n: int = 1) -> int:
        d = self.h.setdefault(k, {})
        d[str(f)] = str(int(d.get(str(f), 0)) + int(n))
        return int(d[str(f)])

    # list
    async def lpush(self, k: str, *vals: Any) -> int:
        lst = self.lists.setdefault(k, [])
        for v in vals:
            lst.insert(0, str(v))
        return len(lst)

    async def rpush(self, k: str, *vals: Any) -> int:
        lst = self.lists.setdefault(k, [])
        lst.extend(str(v) for v in vals)
        return len(lst)

    async def rpop(self, k: str) -> Any:
        lst = self.lists.get(k) or []
        return lst.pop() if lst else None

    async def lpop(self, k: str) -> Any:
        lst = self.lists.get(k) or []
        return lst.pop(0) if lst else None

    async def ltrim(self, k: str, start: int, stop: int) -> bool:
        self.lists[k] = self.lists.get(k, [])[start:stop + 1 if stop >= 0 else None]
        return True

    async def lrange(self, k: str, start: int, stop: int) -> list[str]:
        lst = self.lists.get(k, [])
        return list(lst[start:stop + 1 if stop >= 0 else None])

    async def llen(self, k: str) -> int:
        return len(self.lists.get(k, []))

    # set
    async def sadd(self, k: str, *vals: Any) -> int:
        s = self.sets.setdefault(k, set())
        before = len(s)
        s.update(str(v) for v in vals)
        return len(s) - before

    async def srem(self, k: str, *vals: Any) -> int:
        s = self.sets.get(k, set())
        n = 0
        for v in vals:
            if str(v) in s:
                s.discard(str(v))
                n += 1
        return n

    async def smembers(self, k: str) -> set[str]:
        return set(self.sets.get(k, set()))

    async def sismember(self, k: str, v: Any) -> bool:
        return str(v) in self.sets.get(k, set())


class FakeConn:
    """假 asyncpg 连接：handler(sql, args) → 返回行（list[dict]）/ 值；没认出的 SQL 返回空。记下每条 SQL。"""

    def __init__(self, handler: Callable[[str, tuple[Any, ...]], Any] | None = None) -> None:
        self.handler = handler or (lambda sql, args: [])
        self.sqls: list[str] = []

    def _run(self, sql: str, args: tuple[Any, ...]) -> Any:
        self.sqls.append(sql)
        return self.handler(sql, args)

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        res = self._run(sql, args)
        return list(res) if isinstance(res, list) else []

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
        res = self._run(sql, args)
        if isinstance(res, list):
            return res[0] if res else None
        return res if isinstance(res, dict) else None

    async def fetchval(self, sql: str, *args: Any) -> Any:
        res = self._run(sql, args)
        if isinstance(res, list):
            if not res:
                return None
            first = res[0]
            return next(iter(first.values())) if isinstance(first, dict) else first
        return res

    async def execute(self, sql: str, *args: Any) -> str:
        res = self._run(sql, args)
        return res if isinstance(res, str) else "OK 0"

    def transaction(self) -> Any:
        return contextlib.nullcontext()


def patch_db(monkeypatch: Any, conn: FakeConn) -> None:
    """把 db_client.get_connection 换成给出这个假连接。"""
    from poc_pharma.db import db_client

    @contextlib.asynccontextmanager
    async def _gc() -> AsyncIterator[FakeConn]:
        yield conn
    monkeypatch.setattr(db_client, "get_connection", _gc)


def patch_redis(monkeypatch: Any, r: FakeRedis | None = None) -> FakeRedis:
    """Argus 引擎与各模块共用 argus.redis()——换成内存版。"""
    from poc_pharma.shared import argus
    r = r or FakeRedis()

    async def _g() -> FakeRedis:
        return r
    monkeypatch.setattr(argus, "redis", _g)
    return r
