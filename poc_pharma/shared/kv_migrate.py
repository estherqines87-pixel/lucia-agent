"""缓存库换代：Redis → Valkey 的按类型逻辑拷贝 + 逐项核对 + 内容指纹。

为什么不把旧数据文件直接交给 Valkey：Redis 7.4 起写出的 RDB 版本号是 12（开了 AOF 的话，AOF 的基底文件也是
同一种 RDB），Valkey 官方迁移文档写明「Redis CE 7.4 及以后产生的数据文件与 Valkey 不兼容」；Valkey 9 源码把
RDB 12–79 划为「外来版本」，默认 strict 直接拒绝加载（relaxed 只是尽力而为、遇到不认识的类型就中止）。
DUMP / RESTORE 的负载带同一个版本号，同样不行。
→ 本模块只读地从旧 Redis 逐个键按类型读出、写进新 Valkey（新卷）；旧 Redis 只收到读命令，旧卷由它自己照常维护，
  迁移工具对它零写入。

支持的数据：string（含位图 / HyperLogLog——它们本身就是字符串）、hash（含 7.4 的字段级过期）、list、set、zset、
stream（条目原 ID、last-generated-id / entries-added / max-deleted-entry-id、消费者组读到的位置与 entries-read、
全部消费者、待确认列表 PEL）、Lua 函数库；所有键的过期时间按绝对毫秒时刻搬（PEXPIRETIME → PEXPIREAT），
拷贝花多久都不会让过期时间漂移。不认识的类型（模块类型等）→ 前提不满足、整次不拷。
PEL 的边界（如实）：待确认条目所指的消息若已被删 / 裁掉，Valkey 没有办法凭空建这条待确认记录（XCLAIM 只认还在
流里的消息）——这类条目只计数报告、不算核对失败；每条的投递次数原样带过去，空闲时长按拷贝时刻折算（差几秒）；
消费者的「上次活动时间」无法设置（新库里从拷贝时刻算起）。

所有命令都走「不做任何回复转换」的原始客户端（redis-py 默认会把 XRANGE 的字段转成 dict——同名字段会丢、
XPENDING 扩展形式会解析错），回复由本模块自己解析，结果只取决于服务端给了什么。

用法（客户机上由更新器在主镜像里跑；开发 / 中央机可以直接用 scripts/redis_to_valkey.py）：
  python -m poc_pharma.shared.kv_migrate inventory   --src redis://…            只读盘点（按前缀 × 类型 × 有无过期）
  python -m poc_pharma.shared.kv_migrate migrate     --src redis://旧 --dst redis://新   拷贝 + 逐项核对 + 指纹
  python -m poc_pharma.shared.kv_migrate verify      --src … --dst …            只核对
  python -m poc_pharma.shared.kv_migrate fingerprint --url … --cutoff-ms N      切换后复核（与迁移时的指纹比）
最后一行打印一行 JSON（更新器据此判断）。退出码：0 通过 / 2 核对不过 / 3 前提不满足（目标不空、源 = 目标、
有不支持的类型、目标不支持源用到的能力）/ 1 其它错误（连不上等）。
日志里不出现完整键名（键里可能有登录令牌）：只出「模式 + 键名哈希前 8 位」。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
import time
from collections.abc import Iterable, Iterator
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit

import redis

TYPES: tuple[str, ...] = ("string", "hash", "list", "set", "zset", "stream")
CHUNK = 500                      # 每条写命令最多带多少个元素（大集合分批写）
FULL_COMPARE_MAX = 200_000       # 键总数不超过它就逐个全量比对；超过就数量全核 + 随机抽样
SAMPLE = 5_000
TTL_TOL_MS = 2_000               # 过期时刻允许的误差（同一台机器同一个时钟，正常应为 0）
GRACE_MS = 5_000                 # 核对时一边有一边没有的键：剩余寿命不到这么久的算「核对途中自然过期」
CUTOFF_AHEAD_MS = 30 * 60_000    # 指纹排除「这段时间内会过期」的键（切换后复核要在这段时间内做完）

EXIT_OK, EXIT_ERR, EXIT_MISMATCH, EXIT_PRECOND = 0, 1, 2, 3


class PreconditionError(Exception):
    """前提不满足（目标不空 / 源 = 目标 / 不支持的类型 / 目标缺能力）——整次不拷。"""


# ══════════════════════════ 小工具 ══════════════════════════
def _b(x: Any) -> bytes:
    if isinstance(x, bytes):
        return x
    if isinstance(x, bytearray | memoryview):
        return bytes(x)
    return str(x).encode()


def _s(x: Any) -> str:
    return x.decode("utf-8", "replace") if isinstance(x, bytes | bytearray) else str(x)


def _pairs(flat: Any) -> dict[str, Any]:
    """RESP2 的扁平 [k1, v1, k2, v2…] → {k: v}（键转成 str）。"""
    if isinstance(flat, dict):
        return {_s(k): v for k, v in flat.items()}
    it = list(flat or [])
    return {_s(it[i]): it[i + 1] for i in range(0, len(it) - 1, 2)}


def _intish(v: Any) -> int | None:
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _chunks(seq: list[Any], n: int = CHUNK) -> Iterator[list[Any]]:
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def db_url(url: str, db: int) -> str:
    """把 URL 的库号换成 db（redis://host:port/N）。"""
    p = urlsplit(url)
    return urlunsplit((p.scheme, p.netloc, f"/{int(db)}", p.query, p.fragment))


class Conn:
    """原始连接：命令原样发、回复原样收（不经 redis-py 的回复转换）。"""

    def __init__(self, url: str, db: int | None = None) -> None:
        r = redis.Redis.from_url(db_url(url, db) if db is not None else url, decode_responses=False,
                                 socket_timeout=120, socket_connect_timeout=10)
        cast(Any, r).response_callbacks = {}   # 关掉全部回复转换（流水线也用这张表）
        self.r: Any = r

    def cmd(self, *args: Any) -> Any:
        return self.r.execute_command(*args)

    def pipe(self) -> Any:
        return self.r.pipeline(transaction=False)

    def info(self, section: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for line in _s(self.cmd("INFO", section)).splitlines():
            if line and not line.startswith("#") and ":" in line:
                k, v = line.split(":", 1)
                out[k.strip()] = v.strip()
        return out

    def now_ms(self) -> int:
        sec, usec = self.cmd("TIME")
        return int(sec) * 1000 + int(usec) // 1000

    def scan(self) -> list[bytes]:
        seen: set[bytes] = set()
        cur: bytes = b"0"
        while True:
            cur, keys = self.cmd("SCAN", cur, "COUNT", 1000)
            seen.update(_b(k) for k in keys or [])
            if _b(cur) == b"0":
                return sorted(seen)

    def has(self, command: str) -> bool:
        try:
            res = self.cmd("COMMAND", "INFO", command)
        except redis.ResponseError:
            return False
        return bool(res) and res[0] is not None


def keyspace(c: Conn) -> dict[int, int]:
    """{库号: 键数}（INFO keyspace·只列有键的库）。"""
    out: dict[int, int] = {}
    for k, v in c.info("keyspace").items():
        m = re.match(r"^db(\d+)$", k)
        kv = dict(x.split("=", 1) for x in v.split(",") if "=" in x)
        if m and int(kv.get("keys") or 0) > 0:
            out[int(m.group(1))] = int(kv["keys"])
    return out


def server_info(c: Conn) -> dict[str, str]:
    info = c.info("server")
    name = "valkey" if info.get("valkey_version") or info.get("server_name", "").lower() == "valkey" else "redis"
    return {"name": name, "version": info.get("valkey_version") or info.get("redis_version") or "",
            "run_id": info.get("run_id") or ""}


_ID_SEG = re.compile(r"^(\d+|[0-9a-fA-F]{8,}|[A-Za-z0-9_\-+/=.]{20,}|o[ucn]_[A-Za-z0-9]+|.*@.*|"
                     r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$")
_ID_RUN = re.compile(r"\d{4}-\d{2}(?:-\d{2})?|[0-9a-fA-F]{8,}|\d{4,}")


def key_pattern(key: bytes | str, depth: int = 3) -> str:
    """键 → 模式（ID / 令牌 / 邮箱 / 哈希段换成 *），盘点与日志用——绝不输出完整键名。"""
    segs = _s(key).split(":")
    out: list[str] = []
    for i, seg in enumerate(segs):
        if i >= depth:
            out.append("…")
            break
        if not seg or _ID_SEG.match(seg) or len(seg) > 40:
            out.append("*")
        else:   # 段内的日期 / 长十六进制 / 长数字也换成 *（alert-043999596d75 → alert-*）
            out.append(_ID_RUN.sub("*", seg))
    return ":".join(out)


def mask(key: bytes | str) -> str:
    return f"{key_pattern(key)}#{hashlib.sha256(_b(key)).hexdigest()[:8]}"


# ══════════════════════════ 类型 + 过期时刻（绝对毫秒）══════════════════════════
class Meta:
    """一次往返取一批键的「类型 + 绝对过期时刻」：有 PEXPIRETIME（Redis ≥7.0 / Valkey）直接取，没有就 TIME + PTTL 折算。
    过期时刻：-1 = 不过期；-2 = 键不在了。"""

    def __init__(self, c: Conn) -> None:
        self.c = c
        self.native = c.has("PEXPIRETIME")

    def expire_at(self, key: bytes) -> int:
        if self.native:
            return int(self.c.cmd("PEXPIRETIME", key))
        ttl = int(self.c.cmd("PTTL", key))
        return ttl if ttl < 0 else self.c.now_ms() + ttl

    def batch(self, keys: list[bytes]) -> list[tuple[str, int]]:
        p = self.c.pipe()
        for k in keys:
            p.execute_command("TYPE", k)
            p.execute_command("PEXPIRETIME" if self.native else "PTTL", k)
        res = p.execute()
        now = 0 if self.native else self.c.now_ms()
        out: list[tuple[str, int]] = []
        for i in range(len(keys)):
            t, e = _s(res[2 * i]), int(res[2 * i + 1])
            out.append((t, now + e if (not self.native and e >= 0) else e))
        return out

    def all(self) -> dict[bytes, tuple[str, int]]:
        """库里全部键 → (类型, 过期时刻)（读的途中已经消失的不列）。"""
        keys = self.c.scan()
        out: dict[bytes, tuple[str, int]] = {}
        for ch in _chunks(keys):
            for k, te in zip(ch, self.batch(ch), strict=True):
                if te[0] != "none":
                    out[k] = te
        return out


# ══════════════════════════ 按类型读 ══════════════════════════
def _paged(c: Conn, prefix: tuple[Any, ...], suffix: tuple[Any, ...], step: int = 1000) -> list[Any]:
    """XRANGE / XPENDING 这类「以上一页最后一个 ID 为界继续」的分页读：命令 = prefix + 起点 + suffix。"""
    out: list[Any] = []
    start: bytes = b"-"
    while True:
        rows = list(c.cmd(*prefix, start, *suffix) or [])
        out += rows
        if len(rows) < step:
            return out
        start = b"(" + _b(rows[-1][0])


def _read_stream(c: Conn, key: bytes) -> dict[str, Any] | None:
    try:
        info = _pairs(c.cmd("XINFO", "STREAM", key))
    except redis.ResponseError:
        return None
    rows = _paged(c, ("XRANGE", key), (b"+", b"COUNT", 1000))
    entries = [(_b(eid), [_b(x) for x in (fields or [])]) for eid, fields in rows]
    groups: list[dict[str, Any]] = []
    for g in c.cmd("XINFO", "GROUPS", key) or []:
        gd = _pairs(g)
        gname = _b(gd["name"])
        consumers = sorted(_b(_pairs(x)["name"]) for x in (c.cmd("XINFO", "CONSUMERS", key, gname) or []))
        pel = [(_b(p[0]), _b(p[1]), int(p[2]), int(p[3]))
               for p in _paged(c, ("XPENDING", key, gname), (b"+", 1000))]
        groups.append({"name": gname, "last_delivered": _b(gd.get("last-delivered-id") or b"0-0"),
                       "entries_read": _intish(gd.get("entries-read")), "consumers": consumers, "pel": pel})
    md = info.get("max-deleted-entry-id")
    return {"entries": entries, "last_id": _b(info.get("last-generated-id") or b"0-0"),
            "entries_added": _intish(info.get("entries-added")), "max_deleted": _b(md) if md is not None else None,
            "groups": groups}


def _hash_field_expiry(c: Conn, key: bytes, fields: list[bytes]) -> dict[bytes, int]:
    """字段级过期（Redis 7.4 / Valkey 9）：{字段: 绝对毫秒}，只列有过期的。"""
    out: dict[bytes, int] = {}
    for ch in _chunks(fields):
        res = c.cmd("HPEXPIRETIME", key, "FIELDS", len(ch), *ch)
        for f, ts in zip(ch, res or [], strict=False):
            if int(ts) > 0:
                out[f] = int(ts)
    return out


def _sscan(c: Conn, cmd: str, key: bytes) -> list[bytes]:
    cur: bytes = b"0"
    out: list[bytes] = []
    while True:
        cur, part = c.cmd(cmd, key, cur, "COUNT", 1000)
        out += [_b(x) for x in part or []]
        if _b(cur) == b"0":
            return out


def read_value(c: Conn, key: bytes, typ: str, *, hfe: bool = False) -> Any:
    """按类型读出（键在读的途中过期了 → None）。"""
    if typ == "string":
        v = c.cmd("GET", key)
        return None if v is None else _b(v)
    if typ == "hash":
        flat = _sscan(c, "HSCAN", key)
        h = {flat[i]: flat[i + 1] for i in range(0, len(flat) - 1, 2)}
        if not h:
            return None
        return {"fields": h, "fexp": _hash_field_expiry(c, key, sorted(h)) if hfe else {}}
    if typ == "list":
        out: list[bytes] = []
        i = 0
        while True:
            part = [_b(x) for x in c.cmd("LRANGE", key, i, i + 999) or []]
            out += part
            if len(part) < 1000:
                return out or None
            i += 1000
    if typ == "set":
        return sorted(set(_sscan(c, "SSCAN", key))) or None
    if typ == "zset":
        z: list[tuple[bytes, bytes]] = []
        i = 0
        while True:
            # 分数保持服务端给的十进制文本（最短可还原写法），原样写回 = 同一个 double
            part = list(c.cmd("ZRANGE", key, i, i + 999, "WITHSCORES") or [])
            z += [(_b(part[j]), _b(part[j + 1])) for j in range(0, len(part) - 1, 2)]
            if len(part) < 2000:
                return z or None
            i += 1000
    if typ == "stream":
        return _read_stream(c, key)
    raise PreconditionError(f"不支持的类型 {typ}")


_BATCH_READ = {"string": ("GET",), "hash": ("HGETALL",), "list": ("LRANGE", 0, -1), "set": ("SMEMBERS",),
               "zset": ("ZRANGE", 0, -1, "WITHSCORES")}


def _norm(typ: str, r: Any) -> Any:
    """批量读回来的原始回复 → 与 read_value 相同的形态（键在读的途中过期了 → None）。"""
    if r is None:
        return None
    if typ == "string":
        return _b(r)
    flat = [_b(x) for x in r or []]
    if not flat:
        return None
    if typ == "hash":
        return {"fields": {flat[i]: flat[i + 1] for i in range(0, len(flat) - 1, 2)}, "fexp": {}}
    if typ == "list":
        return flat
    if typ == "set":
        return sorted(set(flat))
    return [(flat[j], flat[j + 1]) for j in range(0, len(flat) - 1, 2)]       # zset


def read_many(c: Conn, items: list[tuple[bytes, str]], *, hfe: bool = False) -> list[Any]:
    """一批键按类型读出：普通类型一次往返（流水线）、字段级过期再一次往返、stream 逐个读。结果与 read_value 逐个读相同。"""
    p = c.pipe()
    for k, t in items:
        if t == "stream":
            continue
        if t not in _BATCH_READ:
            raise PreconditionError(f"不支持的类型 {t}")
        p.execute_command(_BATCH_READ[t][0], k, *_BATCH_READ[t][1:])
    raw = iter(p.execute())
    out: list[Any] = [_read_stream(c, k) if t == "stream" else _norm(t, next(raw)) for k, t in items]
    if hfe:
        hs = [(i, k, sorted(v["fields"])) for i, ((k, t), v) in enumerate(zip(items, out, strict=True))
              if t == "hash" and v]
        p = c.pipe()
        for _i, k, fields in hs:
            for ch in _chunks(fields):
                p.execute_command("HPEXPIRETIME", k, "FIELDS", len(ch), *ch)
        res = iter(p.execute())
        for i, _k, fields in hs:
            for ch in _chunks(fields):
                for f, ts in zip(ch, next(res) or [], strict=False):
                    if int(ts) > 0:
                        out[i]["fexp"][f] = int(ts)
    return out


# ══════════════════════════ 按类型写 ══════════════════════════
_TMP_GROUP = b"__lucia_kvmig_tmp__"


def _write_stream(d: Conn, key: bytes, v: dict[str, Any]) -> int:
    """→ 没能搬过去的待确认条目数（所指消息已不在流里）。"""
    p = d.pipe()
    if v["entries"]:
        for eid, fields in v["entries"]:
            p.execute_command("XADD", key, eid, *fields)
    else:
        # 空流（条目全删 / 只建过组）：借一个临时组用 MKSTREAM 建出空流再删掉这个组（不能用「加一条再删」——
        # 那样会把「删过的最大 ID」抬高，XSETID 设回 0-0 会被拒），下面 XSETID 再把计数器设回原样
        p.execute_command("XGROUP", "CREATE", key, _TMP_GROUP, b"$", "MKSTREAM")
        p.execute_command("XGROUP", "DESTROY", key, _TMP_GROUP)
    args: list[Any] = ["XSETID", key, v["last_id"]]
    if v.get("entries_added") is not None:
        args += ["ENTRIESADDED", int(v["entries_added"])]
    if v.get("max_deleted") is not None:
        args += ["MAXDELETEDID", v["max_deleted"]]
    p.execute_command(*args)
    p.execute()
    present = {eid for eid, _ in v["entries"]}
    lost = 0
    for g in v["groups"]:
        gargs: list[Any] = ["XGROUP", "CREATE", key, g["name"], g["last_delivered"]]
        if g.get("entries_read") is not None:
            gargs += ["ENTRIESREAD", int(g["entries_read"])]
        d.cmd(*gargs)
        p = d.pipe()
        for cn in g["consumers"]:
            p.execute_command("XGROUP", "CREATECONSUMER", key, g["name"], cn)
        for eid, consumer, idle, deliveries in g["pel"]:
            if eid not in present:
                lost += 1
                continue
            # FORCE：PEL 里没有也建；JUSTID：不让投递次数 +1；RETRYCOUNT：投递次数原样；IDLE：空闲时长原样（折算到此刻）
            p.execute_command("XCLAIM", key, g["name"], consumer, 0, eid, "IDLE", int(idle),
                              "RETRYCOUNT", int(deliveries), "FORCE", "JUSTID")
        p.execute()
    return lost


def _queue_write(p: Any, key: bytes, typ: str, v: Any, expire_at: int) -> None:
    """普通类型（非 stream）的写命令排进流水线：值 → 字段级过期 → 整键过期（同一条流水线里按顺序执行）。"""
    if typ == "string":
        p.execute_command("SET", key, v)
    elif typ == "hash":
        for ch in _chunks(sorted(v["fields"].items())):
            p.execute_command("HSET", key, *[x for kv in ch for x in kv])
        by_ts: dict[int, list[bytes]] = {}
        for f, ts in (v.get("fexp") or {}).items():
            by_ts.setdefault(ts, []).append(f)
        for ts, fs in sorted(by_ts.items()):
            for ch in _chunks(sorted(fs)):
                p.execute_command("HPEXPIREAT", key, ts, "FIELDS", len(ch), *ch)
    elif typ == "list":
        for ch in _chunks(v):
            p.execute_command("RPUSH", key, *ch)
    elif typ == "set":
        for ch in _chunks(v):
            p.execute_command("SADD", key, *ch)
    elif typ == "zset":
        for ch in _chunks(v):
            p.execute_command("ZADD", key, *[x for m, sc in ch for x in (sc, m)])
    if expire_at > 0:
        p.execute_command("PEXPIREAT", key, expire_at)   # 已经过了的时刻 = 立刻删掉，与源一致


def write_value(d: Conn, key: bytes, typ: str, v: Any, expire_at: int) -> int:
    """写入一个键（含过期时刻）。→ 没能搬过去的待确认条目数（只有 stream 可能非 0）。"""
    if typ == "stream":
        lost = _write_stream(d, key, v)
        if expire_at > 0:
            d.cmd("PEXPIREAT", key, expire_at)
        return lost
    p = d.pipe()
    _queue_write(p, key, typ, v, expire_at)
    p.execute()
    return 0


def _functions(c: Conn) -> list[bytes]:
    try:
        libs = c.cmd("FUNCTION", "LIST", "WITHCODE")
    except redis.ResponseError:
        return []
    return sorted(_b(_pairs(lib)["library_code"]) for lib in libs or [] if _pairs(lib).get("library_code"))


# ══════════════════════════ 盘点（只读）══════════════════════════
def inventory(url: str) -> dict[str, Any]:
    c0 = Conn(url)
    srv = server_info(c0)
    out: dict[str, Any] = {"server": {"name": srv["name"], "version": srv["version"]}, "dbs": {},
                           "functions": len(_functions(c0))}
    for db in sorted(keyspace(c0)):
        c = Conn(url, db)
        now = c.now_ms()
        by_type: dict[str, int] = {}
        by_pat: dict[str, dict[str, Any]] = {}
        for k, (t, e) in Meta(c).all().items():
            by_type[t] = by_type.get(t, 0) + 1
            pat = by_pat.setdefault(key_pattern(k), {"n": 0, "types": {}, "ttl_n": 0, "ttl_min_s": None,
                                                     "ttl_max_s": None})
            pat["n"] += 1
            pat["types"][t] = pat["types"].get(t, 0) + 1
            if e > 0:
                left = max(0, (e - now) // 1000)
                pat["ttl_n"] += 1
                pat["ttl_min_s"] = left if pat["ttl_min_s"] is None else min(pat["ttl_min_s"], left)
                pat["ttl_max_s"] = left if pat["ttl_max_s"] is None else max(pat["ttl_max_s"], left)
        out["dbs"][str(db)] = {"keys": sum(by_type.values()), "by_type": dict(sorted(by_type.items())),
                               "patterns": dict(sorted(by_pat.items(), key=lambda kv: (-kv[1]["n"], kv[0])))}
    return out


# ══════════════════════════ 拷贝 ══════════════════════════
def precheck(src_url: str, dst_url: str) -> tuple[Conn, Conn]:
    s, d = Conn(src_url), Conn(dst_url)
    si, di = server_info(s), server_info(d)
    if si["run_id"] and si["run_id"] == di["run_id"]:
        raise PreconditionError("源和目标是同一个服务（run_id 相同）")
    if keyspace(d) or _functions(d):
        raise PreconditionError("目标库不是空的（只往全新的库里拷，防止和旧数据混在一起）")
    return s, d


def copy_all(src_url: str, dst_url: str) -> dict[str, Any]:
    """逻辑拷贝全部库。→ 统计。目标必须是空库（precheck）。"""
    s0, d0 = precheck(src_url, dst_url)
    hfe_src, hfe_dst = s0.has("HPEXPIRETIME"), d0.has("HPEXPIREAT")
    stats: dict[str, Any] = {"by_type": {}, "copied": 0, "expired_in_flight": 0, "pel_lost": 0, "functions": 0}
    plan: list[tuple[int, dict[bytes, tuple[str, int]]]] = []
    for db in sorted(keyspace(s0)):
        meta = Meta(Conn(src_url, db)).all()
        bad = sorted(t for t, _e in meta.values() if t not in TYPES)
        if bad:   # 有不认识的类型（模块类型等）→ 一个键都不写
            raise PreconditionError(f"库 {db} 有不支持的类型 {sorted(set(bad))}")
        plan.append((db, meta))
    for code in _functions(s0):
        d0.cmd("FUNCTION", "LOAD", "REPLACE", code)
        stats["functions"] += 1
    for db, meta in plan:
        s, d = Conn(src_url, db), Conn(dst_url, db)
        sm = Meta(s)
        for ch in _chunks(sorted(meta)):
            items = [(k, meta[k][0]) for k in ch]
            vals = read_many(s, items, hfe=hfe_src)
            after = sm.batch(ch)          # 读完再取一次：读的途中过期 / 被续期 / 改成不过期都以最新为准
            p = d.pipe()
            for (k, t), v, (t2, e) in zip(items, vals, after, strict=True):
                if v is None or e == -2 or t2 != t:
                    stats["expired_in_flight"] += 1
                    continue
                if t == "hash" and v.get("fexp") and not hfe_dst:
                    raise PreconditionError("源库用了字段级过期，目标不支持 HPEXPIREAT")
                if t == "stream":
                    stats["pel_lost"] += write_value(d, k, t, v, e)
                else:
                    _queue_write(p, k, t, v, e)
                stats["copied"] += 1
                stats["by_type"][t] = stats["by_type"].get(t, 0) + 1
            p.execute()
    stats["by_type"] = dict(sorted(stats["by_type"].items()))
    return stats


# ══════════════════════════ 规范化（核对 / 指纹共用）══════════════════════════
def canon(c: Conn, key: bytes, typ: str, *, hfe: bool) -> Any:
    """一个键的可比较形态。stream 的 PEL 只保留「消息还在流里」的条目、不含空闲时长（空闲时长随时间走）。"""
    return canon_value(typ, read_value(c, key, typ, hfe=hfe))


def canon_value(typ: str, v: Any) -> Any:
    if v is None:
        return None
    if typ == "zset":
        return [(m, float(sc)) for m, sc in v]
    if typ == "hash":
        return {"fields": sorted(v["fields"].items()), "fexp": sorted(v["fexp"].items())}
    if typ == "stream":
        present = {eid for eid, _ in v["entries"]}
        return {"entries": v["entries"], "last_id": v["last_id"], "entries_added": v["entries_added"],
                "max_deleted": v["max_deleted"],
                "groups": sorted(([g["name"], g["last_delivered"], g["entries_read"], g["consumers"],
                                   sorted((eid, cn, n) for eid, cn, _idle, n in g["pel"] if eid in present)]
                                  for g in v["groups"]), key=lambda x: x[0])}
    return v


def _canon_bytes(o: Any) -> bytes:
    """确定性编码（带类型与长度前缀·不同的值不会编成同一串）。"""
    if o is None:
        return b"n"
    if isinstance(o, bool):
        return b"t" if o else b"f"
    if isinstance(o, bytes):
        return b"b%d:" % len(o) + o
    if isinstance(o, int):
        return b"i%d;" % o
    if isinstance(o, float):
        return b"d" + repr(o).encode() + b";"
    if isinstance(o, str):
        return b"s" + _canon_bytes(o.encode())
    if isinstance(o, list | tuple):
        return b"l%d:" % len(o) + b"".join(_canon_bytes(x) for x in o)
    if isinstance(o, dict):
        items = sorted((_canon_bytes(k), _canon_bytes(v)) for k, v in o.items())
        return b"m%d:" % len(items) + b"".join(k + v for k, v in items)
    raise TypeError(type(o).__name__)


def _pel_lost(c: Conn, key: bytes) -> int:
    raw = read_value(c, key, "stream")
    if not raw:
        return 0
    present = {eid for eid, _ in raw["entries"]}
    return sum(1 for g in raw["groups"] for p in g["pel"] if p[0] not in present)


# ══════════════════════════ 核对 ══════════════════════════
def _gone_or_going(m: Meta, key: bytes, grace_ms: int) -> bool:
    e = m.expire_at(key)
    return e == -2 or (e > 0 and e - m.c.now_ms() <= grace_ms)


def verify(src_url: str, dst_url: str, *, full_max: int = FULL_COMPARE_MAX, sample: int = SAMPLE,
           ttl_tol_ms: int = TTL_TOL_MS, grace_ms: int = GRACE_MS, seed: int | None = None) -> dict[str, Any]:
    """数量（总数 / 每种类型）+ 逐键比对（规模不大就全量）+ 过期时刻误差。→ 报告（ok=True 才算通过）。"""
    s0, d0 = Conn(src_url), Conn(dst_url)
    hfe = s0.has("HPEXPIRETIME") and d0.has("HPEXPIRETIME")
    rep: dict[str, Any] = {"ok": True, "src_keys": 0, "dst_keys": 0, "by_type_src": {}, "by_type_dst": {},
                           "compared": 0, "mode": "full", "expired_in_flight": 0, "pel_lost": 0,
                           "ttl_max_diff_ms": 0, "mismatches": []}

    def bad(msg: str) -> None:
        rep["ok"] = False
        if len(rep["mismatches"]) < 50:
            rep["mismatches"].append(msg)

    fs, fd = _functions(s0), _functions(d0)
    if fs != fd:
        bad(f"Lua 函数库不一致（源 {len(fs)} 个 / 目标 {len(fd)} 个）")
    if sum(keyspace(s0).values()) > full_max:
        rep["mode"] = f"sample{sample}"
    rng = random.Random(seed)
    for db in sorted(set(keyspace(s0)) | set(keyspace(d0))):
        s, d = Conn(src_url, db), Conn(dst_url, db)
        smeta, dmeta = Meta(s), Meta(d)
        sm, dm = smeta.all(), dmeta.all()
        for k in sorted(set(sm) - set(dm)):
            if _gone_or_going(smeta, k, grace_ms):
                rep["expired_in_flight"] += 1
                sm.pop(k)
            else:
                bad(f"库{db} 目标缺键 {mask(k)}（{sm[k][0]}）")
        for k in sorted(set(dm) - set(sm)):
            if _gone_or_going(dmeta, k, grace_ms):
                rep["expired_in_flight"] += 1
                dm.pop(k)
            else:
                bad(f"库{db} 目标多出键 {mask(k)}（{dm[k][0]}）")
        for side, meta in (("by_type_src", sm), ("by_type_dst", dm)):
            for t, _e in meta.values():
                rep[side][t] = rep[side].get(t, 0) + 1
        rep["src_keys"] += len(sm)
        rep["dst_keys"] += len(dm)
        common = sorted(set(sm) & set(dm))
        if rep["mode"] != "full" and len(common) > sample:
            common = sorted(rng.sample(common, sample))
        same = [k for k in common if sm[k][0] == dm[k][0]]
        for k in common:
            if sm[k][0] != dm[k][0]:
                bad(f"库{db} 类型不同 {mask(k)}：{sm[k][0]} → {dm[k][0]}")
        values: dict[bytes, tuple[Any, Any]] = {}
        for ch in _chunks(same):
            items = [(k, sm[k][0]) for k in ch]
            for (k, t), a, b in zip(items, read_many(s, items, hfe=hfe), read_many(d, items, hfe=hfe), strict=True):
                values[k] = (canon_value(t, a), canon_value(t, b))
        for k in same:
            (ts, es), (_td, ed) = sm[k], dm[k]
            if (es < 0) != (ed < 0):
                bad(f"库{db} 过期设置不同 {mask(k)}：{'不过期' if es < 0 else '会过期'} → "
                    f"{'不过期' if ed < 0 else '会过期'}")
            elif es > 0:
                diff = abs(es - ed)
                rep["ttl_max_diff_ms"] = max(rep["ttl_max_diff_ms"], diff)
                if diff > ttl_tol_ms:
                    bad(f"库{db} 过期时刻差 {diff}ms {mask(k)}")
            a, b = values[k]
            if a is None or b is None:
                if _gone_or_going(smeta, k, grace_ms):
                    rep["expired_in_flight"] += 1
                    continue
                bad(f"库{db} 读不到值 {mask(k)}")
                continue
            rep["compared"] += 1
            if a != b:
                bad(f"库{db} 内容不同 {mask(k)}（{ts}）")
            if ts == "stream":
                rep["pel_lost"] += _pel_lost(s, k)
    rep["by_type_src"] = dict(sorted(rep["by_type_src"].items()))
    rep["by_type_dst"] = dict(sorted(rep["by_type_dst"].items()))
    if rep["by_type_src"] != rep["by_type_dst"]:
        bad(f"每种类型的键数不一致：源 {rep['by_type_src']} / 目标 {rep['by_type_dst']}")
    if rep["src_keys"] != rep["dst_keys"]:
        bad(f"键总数不一致：源 {rep['src_keys']} / 目标 {rep['dst_keys']}")
    return rep


# ══════════════════════════ 指纹（切换后复核用）══════════════════════════
def fingerprint(url: str, cutoff_ms: int) -> dict[str, Any]:
    """全部库的内容指纹：只算「不过期」或「过期时刻 ≥ cutoff_ms」的键（快过期的键两次计算之间可能消失）。
    → {fp, keys}。迁移时对源与新库各算一次（必须相同），切换（重启 + 从新卷加载）后对正式容器再算一次（也必须相同）。"""
    c0 = Conn(url)
    hfe = c0.has("HPEXPIRETIME")
    h = hashlib.sha256()
    n = 0
    for code in _functions(c0):
        h.update(b"F" + _canon_bytes(code))
    for db in sorted(keyspace(c0)):
        c = Conn(url, db)
        meta = Meta(c).all()
        keep = [k for k in sorted(meta) if not (meta[k][1] > 0 and meta[k][1] < cutoff_ms)]
        for ch in _chunks(keep):
            items = [(k, meta[k][0]) for k in ch]
            for (k, t), raw in zip(items, read_many(c, items, hfe=hfe), strict=True):
                v = canon_value(t, raw)
                if v is None:
                    continue
                h.update(_canon_bytes([db, k, t, meta[k][1], v]))
                n += 1
    return {"fp": h.hexdigest(), "keys": n, "cutoff_ms": cutoff_ms}


def migrate(src_url: str, dst_url: str, *, cutoff_ahead_ms: int = CUTOFF_AHEAD_MS) -> dict[str, Any]:
    """拷贝 → 核对 → 源 / 目标指纹必须相同。→ 报告（ok=True 才能切换）。"""
    t0 = time.monotonic()
    out: dict[str, Any] = {"ok": False, "stage": "copy"}
    out["copy"] = copy_all(src_url, dst_url)
    out["stage"] = "verify"
    rep = verify(src_url, dst_url)
    out["verify"] = rep
    if rep["ok"]:
        out["stage"] = "fingerprint"
        cutoff = Conn(dst_url).now_ms() + cutoff_ahead_ms
        fs, fd = fingerprint(src_url, cutoff), fingerprint(dst_url, cutoff)
        out.update(fp=fd["fp"], fp_keys=fd["keys"], fp_src=fs["fp"], cutoff_ms=cutoff)
        out["ok"] = fs["fp"] == fd["fp"] and fs["keys"] == fd["keys"]
        out["stage"] = "done" if out["ok"] else "fingerprint_mismatch"
    out["ms"] = int((time.monotonic() - t0) * 1000)
    return out


# ══════════════════════════ 命令行 ══════════════════════════
def _line(o: dict[str, Any]) -> str:
    return json.dumps(o, ensure_ascii=False, default=lambda x: _s(x) if isinstance(x, bytes) else str(x))


def inventory_table(inv: dict[str, Any]) -> Iterable[str]:
    yield f"服务：{inv['server']['name']} {inv['server']['version']}·Lua 函数库 {inv.get('functions', 0)} 个"
    for db, d in inv["dbs"].items():
        yield f"库 {db}：{d['keys']} 个键·{d['by_type']}"
        for pat, p in d["patterns"].items():
            ttl = "" if not p["ttl_n"] else f"·带过期 {p['ttl_n']}（剩 {p['ttl_min_s']}–{p['ttl_max_s']} 秒）"
            yield f"  {pat:<48} {p['n']:>6}  {p['types']}{ttl}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="kv_migrate", description="Redis → Valkey 按类型逻辑拷贝 + 核对 + 指纹")
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("inventory")
    i.add_argument("--src", required=True)
    i.add_argument("--json", action="store_true")
    for name in ("migrate", "verify", "copy"):
        p = sub.add_parser(name)
        p.add_argument("--src", required=True)
        p.add_argument("--dst", required=True)
    f = sub.add_parser("fingerprint")
    f.add_argument("--url", required=True)
    f.add_argument("--cutoff-ms", type=int, required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "inventory":
            inv = inventory(a.src)
            print(_line(inv)) if a.json else print("\n".join(inventory_table(inv)))
            return EXIT_OK
        if a.cmd == "copy":
            print(_line({"ok": True, **copy_all(a.src, a.dst)}))
            return EXIT_OK
        if a.cmd == "verify":
            rep = verify(a.src, a.dst)
            print(_line(rep))
            return EXIT_OK if rep["ok"] else EXIT_MISMATCH
        if a.cmd == "fingerprint":
            print(_line({"ok": True, **fingerprint(a.url, a.cutoff_ms)}))
            return EXIT_OK
        res = migrate(a.src, a.dst)
        print(_line(res))
        return EXIT_OK if res["ok"] else EXIT_MISMATCH
    except PreconditionError as e:
        print(_line({"ok": False, "stage": "precondition", "error": str(e)}))
        return EXIT_PRECOND
    except Exception as e:  # noqa: BLE001 - 任何异常都落成一行 JSON 交给更新器判断
        print(_line({"ok": False, "stage": "error", "error": f"{type(e).__name__}: {str(e)[:300]}"}))
        return EXIT_ERR


if __name__ == "__main__":
    sys.exit(main())
