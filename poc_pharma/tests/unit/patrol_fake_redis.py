"""巡检修复 Agent 测试共用的内存版 async Redis（只实现用到的命令·decode_responses 语义=全是 str）。"""
from __future__ import annotations

import fnmatch
import time
from typing import Any


class FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}
        self.exp: dict[str, float] = {}

    # ── 通用 ──
    def _alive(self, k: str) -> bool:
        e = self.exp.get(k)
        if e is not None and e <= time.time():
            self.kv.pop(k, None)
            self.exp.pop(k, None)
            return False
        return k in self.kv

    async def exists(self, *keys: str) -> int:
        return sum(1 for k in keys if self._alive(k))

    async def delete(self, *keys: str) -> int:
        n = 0
        for k in keys:
            if k in self.kv:
                n += 1
            self.kv.pop(k, None)
            self.exp.pop(k, None)
        return n

    async def expire(self, k: str, sec: int) -> bool:
        if not self._alive(k):
            return False
        self.exp[k] = time.time() + sec
        return True

    async def ttl(self, k: str) -> int:
        if not self._alive(k):
            return -2
        e = self.exp.get(k)
        return -1 if e is None else max(0, int(e - time.time()))

    async def persist(self, k: str) -> bool:
        return self.exp.pop(k, None) is not None

    async def keys(self, pattern: str = "*") -> list[str]:
        return [k for k in list(self.kv) if self._alive(k) and fnmatch.fnmatchcase(k, pattern)]

    async def scan_iter(self, match: str = "*", count: int = 100) -> Any:
        for k in await self.keys(match):
            yield k

    # ── string ──
    async def get(self, k: str) -> Any:
        return self.kv.get(k) if self._alive(k) else None

    async def set(self, k: str, v: Any, nx: bool = False, ex: int | None = None, **_: Any) -> Any:
        if nx and self._alive(k):
            return None
        self.kv[k] = str(v) if not isinstance(v, str) else v
        if ex:
            self.exp[k] = time.time() + ex
        else:
            self.exp.pop(k, None)
        return True

    async def incr(self, k: str) -> int:
        v = int(await self.get(k) or 0) + 1
        self.kv[k] = str(v)
        return v

    async def decr(self, k: str) -> int:
        v = int(await self.get(k) or 0) - 1
        self.kv[k] = str(v)
        return v

    async def incrby(self, k: str, n: int = 1) -> int:
        v = int(await self.get(k) or 0) + int(n)
        self.kv[k] = str(v)
        return v

    async def getdel(self, k: str) -> Any:
        v = await self.get(k)
        await self.delete(k)
        return v

    # ── hash ──
    def _h(self, k: str) -> dict[str, str]:
        if not self._alive(k):
            self.kv[k] = {}
        return self.kv[k]

    async def hget(self, k: str, f: str) -> Any:
        return self._h(k).get(f) if self._alive(k) else None

    async def hset(self, k: str, f: str | None = None, v: Any = None, mapping: dict[str, Any] | None = None) -> int:
        h = self._h(k)
        n = 0
        if f is not None:
            n += 0 if f in h else 1
            h[f] = str(v)
        for kk, vv in (mapping or {}).items():
            n += 0 if kk in h else 1
            h[kk] = str(vv)
        return n

    async def hgetall(self, k: str) -> dict[str, str]:
        return dict(self.kv[k]) if self._alive(k) else {}

    async def hdel(self, k: str, *fs: str) -> int:
        if not self._alive(k):
            return 0
        h = self.kv[k]
        return sum(1 for f in fs if h.pop(f, None) is not None)

    async def hincrby(self, k: str, f: str, n: int = 1) -> int:
        h = self._h(k)
        h[f] = str(int(h.get(f) or 0) + int(n))
        return int(h[f])

    async def hlen(self, k: str) -> int:
        return len(self.kv[k]) if self._alive(k) else 0

    # ── list ──
    def _l(self, k: str) -> list[str]:
        if not self._alive(k):
            self.kv[k] = []
        return self.kv[k]

    async def lpush(self, k: str, *vs: Any) -> int:
        lst = self._l(k)
        for v in vs:
            lst.insert(0, str(v))
        return len(lst)

    async def rpush(self, k: str, *vs: Any) -> int:
        lst = self._l(k)
        lst.extend(str(v) for v in vs)
        return len(lst)

    async def lpop(self, k: str) -> Any:
        lst = self._l(k)
        return lst.pop(0) if lst else None

    async def lrange(self, k: str, a: int, b: int) -> list[str]:
        lst = self._l(k)
        return lst[a:] if b == -1 else lst[a:b + 1]

    async def ltrim(self, k: str, a: int, b: int) -> bool:
        lst = self._l(k)
        self.kv[k] = lst[a:] if b == -1 else lst[a:b + 1]
        return True

    async def llen(self, k: str) -> int:
        return len(self._l(k))

    # ── set ──
    def _s(self, k: str) -> set[str]:
        if not self._alive(k):
            self.kv[k] = set()
        return self.kv[k]

    async def sadd(self, k: str, *vs: Any) -> int:
        s = self._s(k)
        n = sum(1 for v in vs if str(v) not in s)
        s.update(str(v) for v in vs)
        return n

    async def srem(self, k: str, *vs: Any) -> int:
        s = self._s(k)
        n = sum(1 for v in vs if str(v) in s)
        for v in vs:
            s.discard(str(v))
        return n

    async def sismember(self, k: str, v: Any) -> bool:
        return str(v) in self._s(k)

    async def smembers(self, k: str) -> set[str]:
        return set(self._s(k))

    # ── zset ──
    def _z(self, k: str) -> dict[str, float]:
        if not self._alive(k):
            self.kv[k] = {}
        return self.kv[k]

    async def zadd(self, k: str, mapping: dict[str, float]) -> int:
        z = self._z(k)
        n = sum(1 for m in mapping if m not in z)
        z.update({m: float(s) for m, s in mapping.items()})
        return n

    async def zcard(self, k: str) -> int:
        return len(self._z(k))

    async def zrem(self, k: str, *ms: str) -> int:
        z = self._z(k)
        return sum(1 for m in ms if z.pop(m, None) is not None)

    def _sorted(self, k: str, rev: bool) -> list[str]:
        z = self._z(k)
        return [m for m, _ in sorted(z.items(), key=lambda kv: (kv[1], kv[0]), reverse=rev)]

    async def zrange(self, k: str, a: int, b: int) -> list[str]:
        s = self._sorted(k, False)
        return s[a:] if b == -1 else s[a:b + 1]

    async def zrevrange(self, k: str, a: int, b: int) -> list[str]:
        s = self._sorted(k, True)
        return s[a:] if b == -1 else s[a:b + 1]
