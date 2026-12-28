# ruff: noqa: N802
"""供应链 / 发布链 / 升级兼容修复的行为锁。

锁住：
 ① 系统包安全修复下限：apt / libapt-pkg7.0 / zlib1g 下限清单 + 核对脚本接进出厂硬闸 ⑪、渲染镜像打包（复用前核对·不够就重建）、
    计算镜像 ensure、release.sh 3/9；三个 Dockerfile 的安全更新补丁层由 APT_REFRESH 驱动（发版脚本传当天日期·不进配方指纹）；
 ② ddl_guard：全库同一把咨询锁、补列排在建索引前、逐句保存点；替身连接与原来逐字节相同；十个模块改经它；能力设置只建一次；
 ③ 迁移覆盖：每个迁移的每一句都在某个模块的代码自愈里（老迁移只许几条说明过的例外·且必须在 schema.sql 里）；
 ④ 网关编排透传 ADMIN_REQUIRE_CF 等（默认值与代码一致）；
 ⑤ 发布前核对网关是同一版（代码指纹 + 能力清单）·不过 409；
 ⑥ 升级后一次性判定：飞书 / 企业微信有人没认领 → 权限管控先保持关（来源 upgrade·可改回）+ 提醒；全新装机不动；只做一次；
    本版新开的自动功能提醒只发一次；
 ⑦ release.sh：binfmt 预检 / 宿主盘 50G / --from 续跑（跳过逐个打印·前提缺就停）；
 ⑧ 文档与 .env.example 更正。
"""
from __future__ import annotations

import ast
import asyncio
import json
import os
import re
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _bash_n(rel: str) -> None:
    assert subprocess.run(["bash", "-n", str(ROOT / rel)]).returncode == 0, rel


# ═════════════════════ ① 系统包安全修复下限 + APT_REFRESH ═════════════════════
def test_下限清单_三个包与修复版本() -> None:
    rows = {}
    for ln in _src("deploy/apt_security_floor.txt").splitlines():
        ln = ln.split("#", 1)[0].strip()
        if ln:
            pkg, ver = ln.split()[:2]
            rows[pkg] = ver
    assert rows["apt"] == "3.0.4" and rows["libapt-pkg7.0"] == "3.0.4"
    assert rows["zlib1g"] == "1:1.3.dfsg+really1.3.1-1+deb13u1", "trixie-security 的修复版（+b1 是有漏洞的那版）"


def _stages(df: str) -> list[tuple[str, str]]:
    """Dockerfile → [(阶段名, 阶段正文)]。"""
    parts = re.split(r"(?m)^FROM\s+", df)[1:]
    out = []
    for p in parts:
        head = p.splitlines()[0]
        m = re.search(r"\bAS\s+(\S+)", head)
        out.append((m.group(1) if m else head, p))
    return out


def _refresh_layer_ok(body: str, *, before: str = "USER ") -> None:
    i_arg = body.index("ARG APT_REFRESH=none")
    run = body[i_arg:]
    assert re.search(r"RUN[^\n]*\$\{APT_REFRESH\}", run), "RUN 里要引用 APT_REFRESH（值一变本层必重跑）"
    assert "apt-get -y --no-install-recommends upgrade" in run[:900]
    assert "rm -rf /var/lib/apt/lists/*" in run[:900]
    if before in body:
        assert i_arg < body.rindex(before), "补丁层要在切换到非 root 用户之前"


def test_主Dockerfile_两个最终镜像末尾都有安全更新补丁层_rtdeps不连带() -> None:
    st = dict(_stages(_src("Dockerfile")))
    _refresh_layer_ok(st["kbvision"])
    _refresh_layer_ok(st["runtime"])
    assert "APT_REFRESH" not in st["rtdeps"] and "APT_REFRESH" not in st["embed_models"], \
        "补丁层只在最终阶段——放进 rtdeps 会连带重下模型 / torch"
    assert _stages(_src("Dockerfile"))[-1][0] == "runtime", "agents 仍是最后一个 FROM"


def test_渲染与计算Dockerfile_补丁层在最终阶段_编译阶段不受影响() -> None:
    st = dict(_stages(_src("deploy/render/Dockerfile")))
    assert "APT_REFRESH" in st["render"] and "APT_REFRESH" not in st["ffbuild"] and "APT_REFRESH" not in st["fetch"]
    body = st["render"]
    assert body.index("ARG APT_REFRESH=none") < body.index("apt-get -y --no-install-recommends upgrade")
    assert re.search(r'echo "安全更新批次：\$\{APT_REFRESH\}"', body)
    _refresh_layer_ok(dict(_stages(_src("deploy/compute/Dockerfile")))["compute"])


def _fake_docker(tmp: Path, versions: dict[str, str]) -> dict[str, str]:
    """假 docker：docker run … sh -c <脚本> 时用本机 sh 跑那段脚本，dpkg-query / dpkg 换成按表回答的假命令。"""
    bin_ = tmp / "bin"
    bin_.mkdir()
    (bin_ / "dpkg-query").write_text(
        "#!/usr/bin/env bash\npkg=\"${@: -1}\"\ncase \"$pkg\" in\n"
        + "".join(f"  {k}) printf '%s' '{v}';;\n" for k, v in versions.items())
        + "  *) exit 1;;\nesac\n")
    (bin_ / "dpkg").write_text(   # --compare-versions a ge b：用 python 按 Debian 规则太重——这里只认「相同或在表里标了够」
        "#!/usr/bin/env bash\n[ \"$1\" = --compare-versions ] || exit 2\n"
        "case \"$2\" in *+b1) exit 1;; *) exit 0;; esac\n")
    (bin_ / "docker").write_text(
        "#!/usr/bin/env bash\n# docker run --rm -i --network none --entrypoint sh <img> -c <script>\n"
        "while [ \"$1\" != \"-c\" ]; do shift; done; shift; exec sh -c \"$1\"\n")
    for f in bin_.iterdir():
        f.chmod(0o755)
    return {**os.environ, "PATH": f"{bin_}:{os.environ.get('PATH', '')}"}


def test_核对脚本_低于下限退出1_够了退出0_没装的跳过(tmp_path: Path) -> None:
    script = str(ROOT / "scripts/apt_floor_check.sh")
    (tmp_path / "a").mkdir()
    bad = _fake_docker(tmp_path / "a", {"apt": "3.0.4", "libapt-pkg7.0": "3.0.4",
                                        "zlib1g": "1:1.3.dfsg+really1.3.1-1+b1"})
    p = subprocess.run(["bash", script, "img:x"], capture_output=True, text=True, env=bad, timeout=60)
    assert p.returncode == 1 and "zlib1g" in p.stdout and "低于修复版" in p.stdout
    (tmp_path / "b").mkdir()
    good = _fake_docker(tmp_path / "b", {"apt": "3.0.4", "zlib1g": "1:1.3.dfsg+really1.3.1-1+deb13u1"})
    p = subprocess.run(["bash", script, "img:y"], capture_output=True, text=True, env=good, timeout=60)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "libapt-pkg7.0 没装（不涉及）" in p.stdout
    assert subprocess.run(["bash", script], capture_output=True, text=True, timeout=30).returncode == 2


# ═════════════════════ ② ddl_guard ═════════════════════
def test_ddl_guard_切句与排序() -> None:
    from poc_pharma.shared import ddl_guard as g
    sql = ("CREATE TABLE IF NOT EXISTS t (a INT); -- 注释; 不切\nCREATE INDEX IF NOT EXISTS i1 ON t(a);\n"
           "ALTER TABLE t ADD COLUMN IF NOT EXISTS b INT;\nDO $$ BEGIN PERFORM 1; END $$;\nCREATE INDEX IF NOT EXISTS i2 ON t(b)")
    st = g.split_statements(sql)
    assert len(st) == 5 and st[3].startswith("DO $$") and st[3].endswith("$$")
    o = g.ordered(st)
    assert [s.split()[0] + s.split()[1] for s in o] == ["CREATETABLE", "ALTERTABLE", "CREATEINDEX", "DO$$", "CREATEINDEX"]
    assert o[2].endswith("i1 ON t(a)"), "排在最后一句补列之前的索引挪到它后面·其余不动"
    assert g.ordered(["CREATE TABLE x (a INT)", "CREATE INDEX IF NOT EXISTS ix ON x(a)"]) == \
        ["CREATE TABLE x (a INT)", "CREATE INDEX IF NOT EXISTS ix ON x(a)"], "没有补列 = 原样"
    assert 0 < g.DDL_LOCK_KEY < 2 ** 63


class _PlainConn:
    def __init__(self) -> None:
        self.calls: list[Any] = []

    async def execute(self, sql: str, *args: Any) -> str:
        self.calls.append(sql)
        return "OK"


def test_ddl_guard_替身连接与原来逐字节相同() -> None:
    from poc_pharma.shared import ddl_guard as g
    c = _PlainConn()
    asyncio.run(g.run(c, "CREATE TABLE a (x INT);\nCREATE INDEX i ON a(x);"))
    assert c.calls == ["CREATE TABLE a (x INT);\nCREATE INDEX i ON a(x);"], "整段字符串整段执行"
    c = _PlainConn()
    asyncio.run(g.run(c, ("CREATE TABLE a (x INT)", "CREATE INDEX i ON a(x)")))
    assert c.calls == ["CREATE TABLE a (x INT)", "CREATE INDEX i ON a(x)"]


def _asyncpg_like(fail: tuple[str, ...] = ()) -> Any:
    log: list[Any] = []

    class _Tx:
        def __init__(self, depth: int) -> None:
            self.depth = depth

        async def __aenter__(self) -> None:
            log.append(("begin", self.depth))

        async def __aexit__(self, et: Any, ev: Any, tb: Any) -> bool:
            log.append(("rollback" if et else "commit", self.depth))
            return False

    class Connection:
        def __init__(self) -> None:
            self.depth = 0
            self.log = log

        def transaction(self) -> _Tx:
            self.depth += 1
            return _Tx(self.depth)

        async def execute(self, sql: str, *args: Any) -> str:
            log.append(("exec", sql, args))
            if any(f in sql for f in fail):
                raise RuntimeError("boom")
            return "OK"

    Connection.__module__ = "asyncpg.connection"   # 让 ddl_guard 当真连接处理
    return Connection()


def test_ddl_guard_真连接_先拿锁_逐句保存点_索引失败不算_建表失败最后抛() -> None:
    from poc_pharma.shared import ddl_guard as g
    conn = _asyncpg_like()
    asyncio.run(g.run(conn, ("CREATE TABLE a (x INT)", "CREATE INDEX IF NOT EXISTS i ON a(x)",
                             "ALTER TABLE a ADD COLUMN IF NOT EXISTS y INT")))
    ex = [e for e in conn.log if e[0] == "exec"]
    assert ex[0][1] == "SELECT pg_advisory_xact_lock($1)" and ex[0][2] == (g.DDL_LOCK_KEY,)
    assert [e[1].split()[0] for e in ex[1:]] == ["CREATE", "ALTER", "CREATE"], "补列先于建索引"
    assert sum(1 for e in conn.log if e[0] == "begin") == 4, "外层事务 + 每句一个保存点"
    # 索引失败：只记日志、不抛、其它照样提交
    conn = _asyncpg_like(fail=("CREATE INDEX",))
    asyncio.run(g.run(conn, ("CREATE TABLE a (x INT)", "CREATE INDEX IF NOT EXISTS i ON a(x)")))
    assert conn.log[-1] == ("commit", 1)
    # 补列失败：其它句子照样执行并提交，最后再抛
    conn = _asyncpg_like(fail=("ALTER TABLE",))
    with pytest.raises(RuntimeError):
        asyncio.run(g.run(conn, ("ALTER TABLE a ADD COLUMN IF NOT EXISTS y INT", "CREATE TABLE b (x INT)")))
    assert ("exec", "CREATE TABLE b (x INT)", ()) in conn.log and ("commit", 1) in conn.log


def test_十个模块的自愈建表改经ddl_guard_语句本身不动() -> None:
    import inspect

    from poc_pharma.shared import (
        approval_gate,
        capability_policy,
        colleague_habits,
        compute_runs,
        hub_transcript,
        kb_contextual,
        org,
        org_grants,
        quota_policy,
        upload_vault,
    )
    sites = [approval_gate._ensure_schema, capability_policy._ensure, org_grants.ensure, org.ensure,
             quota_policy.ensure, colleague_habits._PgBackend._ensure, hub_transcript._PgBackend._ensure,
             upload_vault._PgBackend._ensure, compute_runs._PgBackend._ensure, kb_contextual.ensure_schema]
    for fn in sites:
        src = inspect.getsource(fn)
        assert "ddl_guard.run(conn," in src, fn.__qualname__
        assert "for ddl in" not in src and "for stmt in" not in src, fn.__qualname__


def test_能力设置每进程只建一次表() -> None:
    from poc_pharma.shared import capability_policy as cp
    saved = dict(cp._ENSURED)
    try:
        cp._ENSURED["ok"] = False
        c = _PlainConn()
        asyncio.run(cp._ensure(c))
        asyncio.run(cp._ensure(c))
        assert c.calls == list(cp._DDL), "第二次不再跑（原来每分钟每进程都跑·补列那句每次拿排他锁）"
    finally:
        cp._ENSURED.update(saved)


# ═════════════════════ ③ 迁移覆盖：每句都在代码自愈里 ═════════════════════
_ID = r'"?([a-z_][a-z0-9_]*)"?'
_CONSTRAINT = ("primary key", "unique", "check", "foreign key", "constraint", "exclude")


def _norm(s: str) -> str:
    s = re.sub(r"--[^\n]*", " ", s).lower()
    s = re.sub(r"\s+", " ", s)
    return re.sub(r"\s*([(),;=<>])\s*", r"\1", s).strip().rstrip(";").strip()


def _split_top(s: str) -> list[str]:
    depth, cur, out = 0, [], []
    for ch in s:
        depth += (ch == "(") - (ch == ")")
        if ch == "," and depth == 0:
            out.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
    out.append("".join(cur))
    return [x.strip() for x in out if x.strip()]


def _facts(stmt: str) -> set[tuple[str, ...]]:
    """一句 DDL → 它建立的「事实」（表 / 列 / 索引）；不是这三种 → 整句规范化后原样比。"""
    n = _norm(stmt)
    m = re.match(r"create table if not exists " + _ID + r"\s*\((.*)\)\s*$", n)
    if m:
        out: set[tuple[str, ...]] = {("table", m.group(1))}
        for part in _split_top(m.group(2)):
            if not part.startswith(_CONSTRAINT) and (cm := re.match(_ID, part)):
                out.add(("column", m.group(1), cm.group(1)))
        return out
    m = re.match(r"alter table (?:if exists )?(?:only )?" + _ID + r" add column if not exists " + _ID, n)
    if m:
        return {("column", m.group(1), m.group(2))}
    m = re.match(r"create (?:unique )?index (?:concurrently )?if not exists " + _ID + r" on (?:only )?" + _ID, n)
    if m:
        return {("index", m.group(1), m.group(2))}
    return {("verbatim", n)}


def _code_corpus() -> tuple[set[tuple[str, ...]], str]:
    from poc_pharma.shared import ddl_guard
    facts: set[tuple[str, ...]] = set()
    texts: list[str] = []
    for p in PKG.rglob("*.py"):
        sp = p.as_posix()
        if "/tests/" in sp or sp.endswith("db/migrate.py"):
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) > 15:
                val = node.value
            elif isinstance(node, ast.JoinedStr):
                val = "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
            else:
                continue
            if not re.search(r"(?i)\b(create|alter|do)\b", val):
                continue
            for st in ddl_guard.split_statements(val):
                facts |= _facts(st)
            texts.append(_norm(val))
    return facts, "\n".join(texts)


# 0017 及以前的老迁移（定「三保险」规矩之前）：只许下面这几条不在代码自愈里——都是中央多租户栈才用的企业归属列 / 索引 /
# 单企业数据回填（客户机单租户不按企业号过滤业务表·中央当年手工跑过迁移）。其余老迁移的句子要么已在代码自愈里，要么至少在
# schema.sql（全新装机）里。0018 起一句例外都不许有。名单只许变短。
LEGACY_LAST = "0017"
LEGACY_NOT_SELF_HEALED: frozenset[tuple[str, tuple[str, ...]]] = frozenset({
    *(("0010_business_tables_tenant.sql", ("column", t, "enterprise_id"))
      for t in ("products", "customers", "prices", "customer_agreements", "orders")),
    *(("0010_business_tables_tenant.sql", ("index", i, t)) for i, t in (
        ("idx_products_ent", "products"), ("idx_customers_ent", "customers"), ("idx_prices_ent", "prices"),
        ("idx_cagr_ent", "customer_agreements"), ("idx_orders_ent", "orders"))),
    ("0012_team_assets_tenant.sql", ("index", "idx_team_assets_ent", "team_assets")),
})
LEGACY_DATA_BACKFILL = frozenset({"0010_business_tables_tenant.sql", "0012_team_assets_tenant.sql"})


def test_迁移每一句都在某个模块的代码自愈里() -> None:
    from poc_pharma.shared import ddl_guard
    code_facts, code_text = _code_corpus()
    schema_facts: set[tuple[str, ...]] = set()
    for st in ddl_guard.split_statements(_src("poc_pharma/db/schema.sql")):
        schema_facts |= _facts(st)
    misses: list[str] = []
    used_exceptions: set[tuple[str, tuple[str, ...]]] = set()
    files = sorted((PKG / "db/migrations").glob("*.sql"))
    assert len(files) >= 35
    for f in files:
        legacy = f.name[:4] <= LEGACY_LAST
        for st in ddl_guard.split_statements(f.read_text(encoding="utf-8")):
            for fa in _facts(st):
                if fa in code_facts or (fa[0] == "verbatim" and fa[1] in code_text):
                    continue
                if legacy and fa[0] == "verbatim" and f.name in LEGACY_DATA_BACKFILL and fa[1].startswith("do $$"):
                    continue
                if legacy and (f.name, fa) in LEGACY_NOT_SELF_HEALED:
                    used_exceptions.add((f.name, fa))
                    continue
                if legacy and fa in schema_facts:
                    continue
                misses.append(f"{f.name}: {fa if fa[0] != 'verbatim' else fa[1][:80]}")
    assert not misses, "这些迁移语句客户机上没有任何代码会建（客户机不跑迁移文件）：\n" + "\n".join(misses)
    assert used_exceptions == set(LEGACY_NOT_SELF_HEALED), \
        f"例外名单里有已经被代码自愈覆盖的条目——删掉它们：{set(LEGACY_NOT_SELF_HEALED) - used_exceptions}"


def test_早年漏建的红线词与简历表_代码自愈与schema与迁移同一份() -> None:
    from poc_pharma.shared import ddl_guard, legacy_schema
    for mig, ddl in (("0008_sensitive_terms.sql", legacy_schema.SENSITIVE_TERMS_DDL),
                     ("0009_resume_screener.sql", legacy_schema.RESUME_DDL)):
        want = set().union(*(_facts(s) for s in ddl_guard.split_statements(_src(f"poc_pharma/db/migrations/{mig}"))))
        got = set().union(*(_facts(s) for s in ddl))
        assert want == got, mig
    sch = set().union(*(_facts(s) for s in ddl_guard.split_statements(_src("poc_pharma/db/schema.sql"))))
    assert set().union(*(_facts(s) for s in legacy_schema.DDL)) <= sch
    main = _src("poc_pharma/main.py")
    assert "_lsc.ensure_once()" in main and "_upn.run_once()" in main
    c = _PlainConn()

    @asynccontextmanager
    async def _gc() -> Any:
        yield c
    import poc_pharma.db.db_client as dbc
    orig = dbc.get_connection
    dbc.get_connection = _gc  # type: ignore[assignment]
    try:
        assert asyncio.run(legacy_schema.ensure_once(attempts=1, delay=0)) is True
    finally:
        dbc.get_connection = orig  # type: ignore[assignment]
    assert c.calls == list(legacy_schema.DDL)
    # 价格红线模块与简历模块本身一行没动（只在别处补建）
    assert "CREATE TABLE" not in _src("poc_pharma/shared/rx_categories.py")


# ═════════════════════ ④ 网关编排透传 ═════════════════════
_GW_PASS = {"ADMIN_REQUIRE_CF": "0", "VENDOR_ALERT_DM": "0", "FEEDBACK_DAY_CAP": "20",
            "GW_IP_RATE_BOOTSTRAP": "20", "GW_IP_RATE_CLIENT_EVENT": "60",
            "GW_IP_RATE_CLIENT_FEEDBACK": "30", "GW_IP_RATE_VENDOR_FAIL": "10"}


class _Body:
    def __init__(self) -> None:
        self.version = "1.3.73"
        self.notes = ""
        self.signed_manifest = None


# ═════════════════════ ⑥ 升级后一次性判定与提醒 ═════════════════════
class _R:
    """够 upgrade_notices / runtime_flags 用的内存缓存库。"""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.h: dict[str, dict[str, str]] = {}
        self.lists: dict[str, list[str]] = {}

    async def ping(self) -> bool:
        return True

    async def get(self, k: str) -> Any:
        return self.kv.get(k)

    async def set(self, k: str, v: str, nx: bool = False, **kw: Any) -> Any:
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True

    async def delete(self, *ks: str) -> int:
        return sum(1 for k in ks if self.kv.pop(k, None) is not None)

    async def hset(self, k: str, f: str, v: str) -> int:
        self.h.setdefault(k, {})[f] = v
        return 1

    async def hsetnx(self, k: str, f: str, v: str) -> int:
        if f in self.h.get(k, {}):
            return 0
        self.h.setdefault(k, {})[f] = v
        return 1

    async def hexists(self, k: str, f: str) -> bool:
        return f in self.h.get(k, {})

    async def hgetall(self, k: str) -> dict[str, str]:
        return dict(self.h.get(k, {}))

    async def hdel(self, k: str, f: str) -> int:
        return 1 if self.h.get(k, {}).pop(f, None) is not None else 0

    async def lpush(self, k: str, v: str) -> int:
        self.lists.setdefault(k, []).insert(0, v)
        return 1

    async def ltrim(self, k: str, a: int, b: int) -> bool:
        return True

    async def lrange(self, k: str, a: int, b: int) -> list[str]:
        return list(self.lists.get(k, []))

    async def scan_iter(self, match: str = "*", count: int = 100) -> Any:
        pre = match.rstrip("*")
        for k in list(self.kv) + list(self.h):
            if k.startswith(pre):
                yield k


class _DB:
    def __init__(self, *, existing: bool = True, speakers: tuple[str, ...] = (), users: tuple[dict, ...] = (),
                 slow: bool = False) -> None:
        self.existing, self.speakers, self.users, self.slow = existing, speakers, users, slow

    async def fetchval(self, sql: str, *a: Any) -> Any:
        return self.existing

    async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
        if "FROM audit_log" in sql:
            if self.slow:
                raise TimeoutError("statement timeout")
            return [{"op": s} for s in self.speakers]
        return [dict(u) for u in self.users]


@pytest.fixture
def up(monkeypatch: pytest.MonkeyPatch) -> Any:
    from poc_pharma.shared import runtime_flags as rf
    from poc_pharma.shared import tenant
    from poc_pharma.shared import upgrade_notices as un
    r = _R()

    async def _gr() -> _R:
        return r
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _gr)
    for k in rf.TOGGLEABLE:
        monkeypatch.delenv(k, raising=False)
    saved = (dict(rf._CACHE), dict(rf._ECACHE), dict(rf._UPGRADE))
    rf._CACHE.clear()
    rf._ECACHE.clear()
    rf._UPGRADE.clear()

    async def _mt() -> bool:
        return False
    monkeypatch.setattr(tenant, "is_multi_tenant", _mt)
    sent: list[tuple[str, bool]] = []

    async def _nb(text: str, *, security: bool) -> bool:
        sent.append((text, security))
        return True
    monkeypatch.setattr(un, "_notify_boss", _nb)
    state: dict[str, Any] = {"db": _DB()}

    @asynccontextmanager
    async def _gc() -> Any:
        yield state["db"]
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _gc)
    yield {"r": r, "sent": sent, "state": state, "un": un, "rf": rf}
    rf._CACHE.clear()
    rf._CACHE.update(saved[0])
    rf._ECACHE.clear()
    rf._ECACHE.update(saved[1])
    rf._UPGRADE.clear()
    rf._UPGRADE.update(saved[2])


BOSS_BOUND = {"user_id": 1, "role": "boss", "status": "active", "oid": "ou_boss", "wu": ""}
STAFF_BOUND = {"user_id": 2, "role": "sales", "status": "active", "oid": "ou_li", "wu": "li"}


def test_判定纯函数() -> None:
    from poc_pharma.shared.upgrade_notices import decide_rbac
    assert decide_rbac({"existing": False}) == ("keep", "fresh_install")
    assert decide_rbac({"existing": True, "timed_out": True}) == ("off", "query_timeout")
    assert decide_rbac({"existing": True, "unbound_speakers": 3, "bosses": 1, "bosses_bound": 1}) == \
        ("off", "unbound_speakers")
    assert decide_rbac({"existing": True, "bosses": 0}) == ("off", "no_boss")
    assert decide_rbac({"existing": True, "bosses": 1, "bosses_bound": 0, "im_active": True}) == ("off", "boss_unbound")
    assert decide_rbac({"existing": True, "bosses": 1, "bosses_bound": 0, "im_active": False}) == ("keep", "all_bound")
    assert decide_rbac({"existing": True, "bosses": 1, "bosses_bound": 1, "im_active": True}) == ("keep", "all_bound")


async def test_存量_有人没认领_先保持关_来源upgrade_提醒老板_只做一次_老板可改回(up: Any) -> None:
    un, rf, r = up["un"], up["rf"], up["r"]
    up["state"]["db"] = _DB(speakers=("ou_boss", "ou_li", "ou_stranger", "wecom:li", "wecom:zhao"),
                            users=(BOSS_BOUND, STAFF_BOUND))
    assert await un.rbac_on_upgrade() == "off:unbound_speakers"
    assert r.kv["settings:ff_rbac"] == "0" and rf.is_on("FF_RBAC") is False
    assert rf.origin("FF_RBAC") == "upgrade" and rf.explain()["FF_RBAC"]["upgrade"]["reason"] == "unbound_speakers"
    rec = json.loads(r.h[un.DECIDED_KEY]["FF_RBAC"])
    assert rec["result"] == "off" and rec["facts"]["unbound_speakers"] == 2
    (text, security), = up["sent"]
    assert security is True and "2 位" in text and "「员工与权限」→「权限开关」" in text and "绑定飞书" in text
    assert await un.rbac_on_upgrade() == "already" and len(up["sent"]) == 1, "只做一次"
    await rf.set_flag("FF_RBAC", True)          # 老板改回
    assert rf.is_on("FF_RBAC") is True and rf.origin("FF_RBAC") == "global" and "FF_RBAC" not in r.h.get(rf._UPGRADE_KEY, {})


async def test_全新装机_表过态_多租户_全都绑好_一律不动不提醒(up: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    un, rf, r = up["un"], up["rf"], up["r"]
    up["state"]["db"] = _DB(existing=False)
    assert await un.rbac_on_upgrade() == "fresh_install" and "settings:ff_rbac" not in r.kv
    r.h.clear()
    up["state"]["db"] = _DB(speakers=("ou_boss", "wecom:li"), users=(BOSS_BOUND, STAFF_BOUND))
    assert await un.rbac_on_upgrade() == "all_bound" and rf.is_on("FF_RBAC") is True
    r.h.clear()
    r.kv["settings:ff_rbac"] = "1"               # 老板 / 运维早就表过态
    up["state"]["db"] = _DB(speakers=("ou_x",), users=(BOSS_BOUND,))
    assert await un.rbac_on_upgrade() == "explicit" and r.kv["settings:ff_rbac"] == "1"
    r.h.clear()
    del r.kv["settings:ff_rbac"]
    monkeypatch.setenv("FF_RBAC", "1")
    assert await un.rbac_on_upgrade() == "explicit"
    monkeypatch.delenv("FF_RBAC")
    r.h.clear()

    async def _mt() -> bool:
        return True
    from poc_pharma.shared import tenant
    monkeypatch.setattr(tenant, "is_multi_tenant", _mt)
    assert await un.rbac_on_upgrade() == "multi_tenant"
    assert up["sent"] == [] and "settings:ff_rbac" not in r.kv


async def test_老板没账号_老板没绑而公司在用飞书_查询超时_都按保守关(up: Any) -> None:
    un, r = up["un"], up["r"]
    for db, why in ((_DB(speakers=(), users=(STAFF_BOUND,)), "no_boss"),
                    (_DB(speakers=("ou_li",), users=({**BOSS_BOUND, "oid": ""}, STAFF_BOUND)), "boss_unbound"),
                    (_DB(slow=True, users=(BOSS_BOUND,)), "query_timeout")):
        r.h.clear()
        r.kv.clear()
        up["rf"]._CACHE.clear()
        up["state"]["db"] = db
        assert await un.rbac_on_upgrade() == "off:" + why
        assert r.kv["settings:ff_rbac"] == "0"


async def test_系统代写只在没人表过态时写_判定期间老板设了以老板为准(up: Any) -> None:
    rf, r = up["rf"], up["r"]
    r.kv["settings:ff_rbac"] = "1"
    assert await rf.set_upgrade_default("FF_RBAC", False, reason="x") is False
    assert r.kv["settings:ff_rbac"] == "1" and "FF_RBAC" not in rf._UPGRADE
    assert await rf.set_upgrade_default("FF_NOT_A_FLAG", False) is False


async def test_本版新开功能提醒_存量发一次_只列默认开且没表过态的_全新装机不发(up: Any) -> None:
    un, rf, r = up["un"], up["rf"], up["r"]
    r.kv["settings:ff_web_lookup"] = "0"         # 老板早就关过联网查询 → 不列
    await rf.refresh()
    assert await un.new_defaults_notice() == "sent"
    (text, security), = up["sent"]
    assert security is False
    for name in ("先想再答", "自动记忆", "资料段落背景"):
        assert name in text
    assert "联网查询" not in text and "「我的积分」" in text and "关闭先想再答" in text
    assert "「员工与权限」→「权限开关」" in text and "「成本与用量」→「后台自动任务」" in text
    for bad in ("token", "Token", "Claude", "Anthropic", "Opus", "美元", "$"):
        assert bad not in text, bad
    assert await un.new_defaults_notice() == "already" and len(up["sent"]) == 1
    r.h.clear()
    up["sent"].clear()
    up["state"]["db"] = _DB(existing=False)
    assert await un.new_defaults_notice() == "fresh_install" and up["sent"] == []
