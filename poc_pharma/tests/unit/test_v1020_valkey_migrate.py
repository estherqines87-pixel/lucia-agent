# ruff: noqa: N802
"""缓存库换代（Redis → Valkey）：逐类型逻辑拷贝 / 核对 / 指纹的真服务器锁。

用本机的两个真镜像各起一个临时容器（随机端口·只绑 127.0.0.1·用完即删）：源 = redis:7-alpine（随包的那份 7.4.x），
目标 = valkey/valkey:9.1.2-alpine（钉 digest 的那份）。本机没有 docker 或没有这两个镜像 → 跳过（不去外网拉）。
锁住：① 每种类型（string / 位图 / HLL / hash 含字段级过期 / list / set / zset 含 ±inf / stream 含原 ID、计数器、消费者组、
消费者、待确认列表）+ Lua 函数库 + 非 0 号库都对，过期时刻按绝对毫秒一模一样；② 源只收到读命令（只读 ACL 用户 + 命令统计
双重证明）；③ Valkey 重启从新卷加载后指纹不变；④ 核对能发现差异、报告里不出完整键名；⑤ 目标不空 / 源 = 目标 → 拒绝；
⑥ 事实锁：Valkey 拒绝加载 Redis 7.4 写出的 RDB（第 12 版），relaxed 模式遇到 7.4 的字段级过期类型也中止。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from poc_pharma.shared import kv_migrate as km

REDIS_IMG = "redis:7-alpine"
VALKEY_IMG = "valkey/valkey:9.1.2-alpine"
SECRET = "tok_SECRET_do_not_log_0123456789abcdef"


def _docker(*a: str, check: bool = True, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *a], capture_output=True, text=True, timeout=timeout, check=check)


def _have_images() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        return all(_docker("image", "inspect", i, check=False).returncode == 0 for i in (REDIS_IMG, VALKEY_IMG))
    except (OSError, subprocess.SubprocessError):
        return False


pytestmark = pytest.mark.skipif(not _have_images(), reason="需要 docker 与本机已有 redis:7-alpine / valkey 镜像（不去外网拉）")


class Srv:
    def __init__(self, image: str, *args: str) -> None:
        self.name = f"kvt_{uuid.uuid4().hex[:10]}"
        self.url = ""
        _docker("run", "-d", "--name", self.name, "-p", "127.0.0.1::6379", image, *args)
        self.wait()

    def wait(self) -> None:
        port = _docker("port", self.name, "6379/tcp").stdout.strip().splitlines()[0].rsplit(":", 1)[1]
        self.url = f"redis://127.0.0.1:{port}/0"
        for _ in range(100):
            try:
                if km.Conn(self.url).cmd("PING") in (b"PONG", "PONG", True):
                    return
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.1)
        raise RuntimeError("服务没起来")

    def c(self, db: int = 0) -> km.Conn:
        return km.Conn(self.url, db)

    def rm(self) -> None:
        _docker("rm", "-f", self.name, check=False)


@pytest.fixture
def pair() -> Iterator[tuple[Srv, Srv]]:
    src = Srv(REDIS_IMG, "redis-server", "--save", "", "--appendonly", "no")
    dst = Srv(VALKEY_IMG, "valkey-server", "--appendonly", "yes")
    try:
        yield src, dst
    finally:
        src.rm()
        dst.rm()


def _seed(c: km.Conn) -> None:
    now = int(c.cmd("TIME")[0]) * 1000
    c.cmd("SET", f"sess:{SECRET}", json.dumps({"user_id": 1, "role": "boss"}), "PX", 7 * 86400_000)
    c.cmd("SET", "bin:blob", bytes(range(256)) * 4)
    c.cmd("SET", "quota:ask:1:20261022", "17", "PX", 86_400_000)
    c.cmd("SETBIT", "bitmap:active", 1000, 1)
    c.cmd("PFADD", "hll:uv", *[f"u{i}" for i in range(300)])
    c.cmd("HSET", "settings:ent:1", "FF_GOALS", "0", "FF_CONTEXT_SQUEEZE", "1")
    c.cmd("HSET", "hfe:demo", "keep", "1", "short", "2", "long", "3")
    c.cmd("HPEXPIRE", "hfe:demo", 3_600_000, "FIELDS", 1, "long")
    c.cmd("HSET", "bighash", *[x for i in range(1200) for x in (f"f{i}", f"v{i}")])
    c.cmd("RPUSH", "notify:center:log", *[json.dumps({"id": i}) for i in range(2300)])
    c.cmd("SADD", "taint:conv:abc", *[f"m{i}" for i in range(1500)])
    c.cmd("ZADD", "lb:scores", "1.5", "a", "-0.1", "b", "1e-300", "c", "+inf", "pinf", "-inf", "ninf",
          "3.141592653589793", "pi")
    c.cmd("ZADD", "alerts:recent", *[x for i in range(1100) for x in (str(now - i), f"al{i}")])
    ids = [c.cmd("XADD", "alerts:stream", "*", "lvl", "warn", "n", str(i), "n", "dup") for i in range(1050)]
    c.cmd("XGROUP", "CREATE", "alerts:stream", "ops", "0-0")
    c.cmd("XGROUP", "CREATE", "alerts:stream", "audit", "$")
    c.cmd("XGROUP", "CREATECONSUMER", "alerts:stream", "audit", "idle-consumer")
    c.cmd("XREADGROUP", "GROUP", "ops", "c1", "COUNT", 10, "STREAMS", "alerts:stream", ">")
    c.cmd("XREADGROUP", "GROUP", "ops", "c2", "COUNT", 5, "STREAMS", "alerts:stream", ">")
    c.cmd("XACK", "alerts:stream", "ops", ids[0], ids[1])
    c.cmd("XCLAIM", "alerts:stream", "ops", "c2", 0, ids[2])
    c.cmd("XDEL", "alerts:stream", ids[3])                      # 已删消息仍挂在 PEL：搬不过去，只计数
    c.cmd("PEXPIRE", "alerts:stream", 30 * 86_400_000)
    c.cmd("XGROUP", "CREATE", "empty:stream", "g", "$", "MKSTREAM")
    c.cmd("XADD", "trimmed:stream", "*", "a", "1")
    c.cmd("XADD", "trimmed:stream", "*", "a", "2")
    c.cmd("XTRIM", "trimmed:stream", "MAXLEN", 0)
    c.cmd("FUNCTION", "LOAD", "#!lua name=qklib\nredis.register_function('qk_echo', function(k, a) return a[1] end)")
    km.Conn(_url_of(c), 1).cmd("SET", "db1:k", "v", "PX", 3_600_000)


def _url_of(c: km.Conn) -> str:
    kw = c.r.connection_pool.connection_kwargs
    return f"redis://{kw['host']}:{kw['port']}/0"


def _ro_url(src: Srv) -> str:
    """源上建一个只读 ACL 用户——拷贝 / 核对 / 指纹只要发一条写命令就会被拒（NOPERM）→ 测试失败。"""
    src.c().cmd("ACL", "SETUSER", "kvro", "on", "nopass", "~*", "resetchannels", "-@all", "+@read", "+info",
                "+time", "+command", "+function|list", "+select", "+ping", "+client|setinfo", "+scan")
    return src.url.replace("redis://", "redis://kvro:x@")


def _streams(c: km.Conn, key: bytes) -> dict[str, Any]:
    info = km._pairs(c.cmd("XINFO", "STREAM", key))
    groups = []
    for g in c.cmd("XINFO", "GROUPS", key):
        gd = km._pairs(g)
        cons = sorted(km._pairs(x)["name"] for x in c.cmd("XINFO", "CONSUMERS", key, gd["name"]))
        pel = [(p[0], p[1], int(p[3])) for p in c.cmd("XPENDING", key, gd["name"], "-", "+", 10000)]
        groups.append((gd["name"], gd["last-delivered-id"], gd.get("entries-read"), cons, pel))
    return {k: info.get(k) for k in ("length", "last-generated-id", "max-deleted-entry-id", "entries-added")} | {
        "groups": sorted(groups)}


def test_逐类型拷贝_过期时刻一模一样_流与消费者组都在_源只被读(pair: tuple[Srv, Srv]) -> None:
    src, dst = pair
    _seed(src.c())
    src.c().cmd("CONFIG", "RESETSTAT")
    ro = _ro_url(src)
    res = km.migrate(ro, dst.url)
    assert res["ok"], json.dumps(res, ensure_ascii=False, default=str)[:2000]
    assert res["fp"] == res["fp_src"] and res["verify"]["mode"] == "full"
    assert res["copy"]["pel_lost"] == 1 and res["copy"]["functions"] == 1
    # 源只收到读命令（命令统计里没有任何写命令）
    stats = km._s(src.c().cmd("INFO", "commandstats"))
    writes = [ln for ln in stats.splitlines() if ln.startswith("cmdstat_") and ln.split(":")[0][8:] in
              {"set", "del", "unlink", "hset", "rpush", "sadd", "zadd", "xadd", "xsetid", "xgroup|create", "pexpireat",
               "flushall", "flushdb", "restore", "xclaim", "hpexpireat", "function|load", "expire", "pexpire"}]
    assert writes == [], writes
    s, d = src.c(), dst.c()
    for db in (0, 1):
        sm, dm = km.Meta(src.c(db)).all(), km.Meta(dst.c(db)).all()
        assert sm.keys() == dm.keys()
        for k, (t, e) in sm.items():
            assert dm[k] == (t, e), (km.mask(k), sm[k], dm[k])      # 类型一致 + 绝对过期毫秒一模一样
    assert s.cmd("HPEXPIRETIME", "hfe:demo", "FIELDS", 3, "keep", "short", "long") == \
        d.cmd("HPEXPIRETIME", "hfe:demo", "FIELDS", 3, "keep", "short", "long")
    assert d.cmd("ZSCORE", "lb:scores", "pinf") == b"inf" and d.cmd("ZSCORE", "lb:scores", "ninf") == b"-inf"
    assert d.cmd("ZRANGE", "lb:scores", 0, -1, "WITHSCORES") == s.cmd("ZRANGE", "lb:scores", 0, -1, "WITHSCORES")
    assert d.cmd("GET", "bin:blob") == bytes(range(256)) * 4 and d.cmd("PFCOUNT", "hll:uv") == s.cmd("PFCOUNT", "hll:uv")
    assert d.cmd("LRANGE", "notify:center:log", 0, -1) == s.cmd("LRANGE", "notify:center:log", 0, -1)
    # 流：条目（含同名字段）、计数器、组、消费者、待确认（已删消息那条除外）
    assert d.cmd("XRANGE", "alerts:stream", "-", "+") == s.cmd("XRANGE", "alerts:stream", "-", "+")
    a, b = _streams(s, b"alerts:stream"), _streams(d, b"alerts:stream")
    present = {r[0] for r in s.cmd("XRANGE", "alerts:stream", "-", "+")}
    a["groups"] = [(n, ld, er, cons, [p for p in pel if p[0] in present]) for n, ld, er, cons, pel in a["groups"]]
    assert a == b
    ops = next(g for g in b["groups"] if g[0] == b"ops")
    assert ops[2] == 15 and len(ops[4]) == 12 and any(p[2] == 2 for p in ops[4])     # entries-read / PEL / 投递次数
    assert next(g for g in b["groups"] if g[0] == b"audit")[3] == [b"idle-consumer"]
    for k in (b"empty:stream", b"trimmed:stream"):
        assert _streams(s, k) == _streams(d, k)
    assert [km._pairs(x)["library_name"] for x in d.cmd("FUNCTION", "LIST")] == [b"qklib"]
    assert d.cmd("FCALL", "qk_echo", 0, "hi") == b"hi"
    assert dst.c(1).cmd("GET", "db1:k") == b"v"


def test_Valkey重启从新卷加载后指纹不变(pair: tuple[Srv, Srv]) -> None:
    src, dst = pair
    _seed(src.c())
    res = km.migrate(src.url, dst.url)
    assert res["ok"]
    _docker("restart", dst.name)
    dst.wait()
    again = km.fingerprint(dst.url, res["cutoff_ms"])
    assert again["fp"] == res["fp"] and again["keys"] == res["fp_keys"]


def test_核对能发现差异_报告里没有完整键名(pair: tuple[Srv, Srv]) -> None:
    src, dst = pair
    _seed(src.c())
    km.copy_all(src.url, dst.url)
    assert km.verify(src.url, dst.url)["ok"]
    dst.c().cmd("HSET", "settings:ent:1", "FF_GOALS", "1")                        # 内容不同
    dst.c().cmd("PEXPIRE", f"sess:{SECRET}", 60_000)                                # 过期时刻不同
    src.c().cmd("SET", "late:write", "1")                                           # 拷贝后源又被写（编排外的写入方）
    rep = km.verify(src.url, dst.url)
    assert not rep["ok"]
    txt = "\n".join(rep["mismatches"])
    assert "内容不同 settings:ent:*" in txt and "过期时刻差" in txt and "目标缺键 late:write" in txt, txt
    assert SECRET not in json.dumps(rep, ensure_ascii=False), "报告里不许出现完整键名（登录令牌）"
    res = km.main(["verify", "--src", src.url, "--dst", dst.url])
    assert res == km.EXIT_MISMATCH


def test_目标不空或源等于目标_拒绝(pair: tuple[Srv, Srv]) -> None:
    src, dst = pair
    _seed(src.c())
    dst.c().cmd("SET", "already", "here")
    assert km.main(["copy", "--src", src.url, "--dst", dst.url]) == km.EXIT_PRECOND
    assert dst.c().cmd("DBSIZE") == 1, "一个键都不许写进不空的目标"
    assert km.main(["migrate", "--src", src.url, "--dst", src.url]) == km.EXIT_PRECOND


def test_事实锁_Valkey不认Redis74写出的RDB(pair: tuple[Srv, Srv]) -> None:
    """为什么必须逐键搬：官方迁移文档写明 Redis 7.4 起的数据文件与 Valkey 不兼容；这里用真文件再证一次。"""
    src, _dst = pair
    _seed(src.c())
    src.c().cmd("SAVE")
    tmpc, vol = f"kvt_{uuid.uuid4().hex[:10]}", f"kvt_{uuid.uuid4().hex[:10]}"
    try:
        for mode in ("strict", "relaxed"):
            _docker("rm", "-f", tmpc, check=False)
            _docker("create", "--name", tmpc, "-v", f"{vol}:/data", VALKEY_IMG, "valkey-server",
                    "--rdb-version-check", mode)
            out_p = subprocess.Popen(["docker", "cp", f"{src.name}:/data/dump.rdb", "-"], stdout=subprocess.PIPE)
            p = subprocess.run(["docker", "cp", "-", f"{tmpc}:/data/"], stdin=out_p.stdout, capture_output=True,
                               timeout=60)
            out_p.wait(timeout=60)
            assert p.returncode == 0 and out_p.returncode == 0, p.stderr
            r = _docker("start", "-a", tmpc, check=False, timeout=60)
            out = r.stdout + r.stderr
            assert r.returncode != 0
            assert ("Can't handle RDB format version 12" in out) if mode == "strict" else ("foreign type" in out), out[-400:]
    finally:
        _docker("rm", "-f", tmpc, check=False)
        _docker("volume", "rm", vol, check=False)
