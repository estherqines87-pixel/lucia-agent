"""正规数据库迁移框架。

取代「零散 upgrade_*.py 脚本 + ensure_table 自愈」的非正规做法：给到**有顺序、有记录、
事务化、可重复跑**的 schema 演进机制，适合上生产后安全改表。

模型（与现有约定共存，不推翻）：
- `db/schema.sql` 仍是**全新安装的基线**（IF NOT EXISTS 一把建齐，fresh install 用）。
- `db/migrations/NNNN_*.sql` 是**从今往后的每一次增量改动**（编号递增，按文件名排序执行）。
- `schema_migrations` 表记录「哪个版本跑过、何时跑、校验和」——已跑的跳过，幂等。
- 每个迁移文件在**一个事务**里执行：要么整文件成功记账，要么回滚不记账（不会半截）。

用法：
  python -m poc_pharma.db.migrate            # 应用所有未跑的迁移
  python -m poc_pharma.db.migrate --status   # 只看状态（已跑/待跑），不改库
  python -m poc_pharma.db.migrate --baseline # 把现有 DB 标记为「已含某迁移」而不执行（接管老库用）

约束：迁移文件一旦发布**不可修改**（改了校验和对不上会告警）——要改就发新的下一号。

只在中央的迁移：文件首行带 `@central-only`（如 0024 事件台账 / 0025 台账链头保护）→ 只在中央执行；客户机跳过且**不记账**
（状态显示 central-only），日后这台若成了中央照样能补跑。中央 = 带中央控制面代码（gateway 包·客户镜像里剥离）
且没钉 INSTANCE_ENTERPRISE_ID（tenant 同一条规则：钉了 = 客户机独立实例）。
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import sys
from pathlib import Path

_MIGRATIONS_DIR = Path(__file__).parent / "migrations"

_TRACK_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    checksum    TEXT NOT NULL,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


def _discover() -> list[Path]:
    """按文件名排序的 *.sql 迁移文件（0001_xxx.sql, 0002_yyy.sql …）。"""
    if not _MIGRATIONS_DIR.is_dir():
        return []
    return sorted(p for p in _MIGRATIONS_DIR.glob("*.sql") if p.is_file())


CENTRAL_ONLY_MARK = "@central-only"
# 只在中央跑的迁移按文件名登记（出厂剥离会删掉所有 -- 注释行＝首行标记在客户镜像里不存在·单靠标记会让客户机建表）
CENTRAL_ONLY_FILES: frozenset[str] = frozenset()


def _central_only(text: str, name: str = "") -> bool:
    """文件名在登记表里，或首行带标记 = 只在中央跑的迁移。"""
    if name in CENTRAL_ONLY_FILES:
        return True
    first = text.split("\n", 1)[0] if text else ""
    return CENTRAL_ONLY_MARK in first


def _is_central() -> bool:
    return False


def _checksum(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


async def _applied(conn) -> dict[str, str]:  # noqa: ANN001
    rows = await conn.fetch("SELECT version, checksum FROM schema_migrations")
    return {r["version"]: r["checksum"] for r in rows}


async def status() -> list[dict[str, object]]:
    """返回每个迁移的状态：applied / pending / changed(校验和变了)。不改库。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await conn.execute(_TRACK_DDL)
        done = await _applied(conn)
    out: list[dict[str, object]] = []
    central = _is_central()
    for p in _discover():
        text = p.read_text(encoding="utf-8")
        cs = _checksum(text)
        if p.name not in done and _central_only(text, p.name) and not central:
            state = "central-only"   # 只在中央跑：这台不是中央 → 不跑也不记账
        elif p.name not in done:
            state = "pending"
        elif done[p.name] != cs:
            state = "changed"   # 已跑过但文件内容变了（不该发生）
        else:
            state = "applied"
        out.append({"version": p.name, "state": state})
    return out


async def migrate(baseline: bool = False) -> dict[str, object]:
    """应用所有未跑的迁移（按序、各自事务）。baseline=True 则只标记不执行（接管老库）。

    返回 {applied: [...], skipped: int, changed: [...]}。
    """
    from poc_pharma.db import db_client
    applied_now: list[str] = []
    changed: list[str] = []
    skipped = 0
    central = _is_central()
    async with db_client.get_connection() as conn:
        await conn.execute(_TRACK_DDL)
        done = await _applied(conn)
        for p in _discover():
            text = p.read_text(encoding="utf-8")
            cs = _checksum(text)
            if p.name in done:
                if done[p.name] != cs:
                    changed.append(p.name)
                skipped += 1
                continue
            if _central_only(text, p.name) and not central:
                skipped += 1          # 只在中央跑的迁移：客户机跳过、不记账
                continue
            if baseline:
                await conn.execute(
                    "INSERT INTO schema_migrations(version, checksum) VALUES($1, $2) "
                    "ON CONFLICT (version) DO NOTHING", p.name, cs)
                applied_now.append(p.name + " (baseline-marked)")
                continue
            # 真执行：整文件一个事务，失败回滚 + 不记账
            async with conn.transaction():
                await conn.execute(text)
                await conn.execute(
                    "INSERT INTO schema_migrations(version, checksum) VALUES($1, $2)",
                    p.name, cs)
            applied_now.append(p.name)
            print(f"[migrate] ✅ 已应用 {p.name}")
    if changed:
        print(f"[migrate] ⚠️ 这些迁移文件发布后被改过（校验和不符，请改用新号）：{changed}")
    return {"applied": applied_now, "skipped": skipped, "changed": changed}


def _main() -> int:
    ap = argparse.ArgumentParser(description="Lucia 数据库迁移")
    ap.add_argument("--status", action="store_true", help="只看状态，不改库")
    ap.add_argument("--baseline", action="store_true", help="标记为已应用而不执行（接管老库）")
    args = ap.parse_args()
    if args.status:
        rows = asyncio.run(status())
        for r in rows:
            print(f"  [{r['state']:>8}] {r['version']}")
        return 0
    res = asyncio.run(migrate(baseline=args.baseline))
    print(f"[migrate] 完成：新应用 {len(res['applied'])} 个，跳过 {res['skipped']} 个。")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
