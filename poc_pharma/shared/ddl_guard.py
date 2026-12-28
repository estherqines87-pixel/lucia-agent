"""代码自愈建表的「排队 + 逐句」执行器（「升级后首次启动多进程同时建表撞车」）。

起因：客户机升级后第一次启动，main 与六位同事的进程几乎同时第一次读写同一批表，各自跑一遍「建表 / 补列 / 建索引」。
两条会话同时 `CREATE TABLE IF NOT EXISTS` 会撞 `duplicate key value violates unique constraint "pg_type_typname_nsp_index"`；
同一事务里先 `CREATE INDEX`（拿 SHARE 锁到事务结束）再 `ALTER TABLE`（要 ACCESS EXCLUSIVE）时，两条会话互等对方的
SHARE 锁 = 死锁。原来整段一次执行（审批建表）或逐句裸跑，撞上就整批失败、这个进程这一功能直到下次重试都用不了。

做法（只改「怎么执行」，不改任何一句建表语句——三保险锁核对的迁移 / schema.sql / 代码同一份一字不动）：
  1. 一个事务里先拿**全库同一把**事务级咨询锁 `pg_advisory_xact_lock(DDL_LOCK_KEY)`——所有模块的自愈建表排队一个一个来，
     跨模块（外键引用别的表）也不会互相卡；事务结束自动放锁，连接断了服务端也会放，不会漏锁。
  2. 排在「最后一句补列」之前的建索引挪到它后面（只挪这一种，其余语句相对顺序不变）：补列先拿到排他锁，不再出现
     「先拿 SHARE 再升级」的死锁形状；索引用到的新列也一定已经补上。
  3. 每一句一个保存点：某一句失败不连累其它句（原来整段一次执行时，一句失败全部回滚）。建索引失败只记一行日志、不算失败
     （例：老库里已有重复的待审批单 → 唯一索引建不上，审批本身照常可用）；建表 / 补列失败在全部跑完、已成功的提交之后再抛出，
     调用方照旧按「这次没建好、下次再试」处理。
不是 asyncpg 的连接（单元测试里的内存替身）→ 与原来**完全一样**地执行（传进来的是整段字符串就整段一次执行，是元组就逐句执行），
替身不需要认识咨询锁和保存点。
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Any

# 全库同一把：所有模块的自愈建表共用（值本身没有含义·只要全项目唯一；upload_vault / org 用的是另外两个类号的两参数锁，不冲突）
DDL_LOCK_KEY = 0x4C55_4349_4144_444C   # "LUCIADDL"

_RX_INDEX = re.compile(r"^\s*CREATE\s+(UNIQUE\s+)?INDEX\b", re.I)
_RX_ALTER = re.compile(r"^\s*ALTER\s+TABLE\b", re.I)


def split_statements(sql: str) -> list[str]:
    """一整段 SQL → 逐句（去掉 `--` 注释行内容；`$$ … $$` 块里的分号不切）。空句丢掉。"""
    text = re.sub(r"--[^\n]*", "", sql or "")
    out: list[str] = []
    buf: list[str] = []
    i, dollar = 0, ""
    while i < len(text):
        if not dollar:
            m = re.match(r"\$[A-Za-z_]*\$", text[i:])
            if m:
                dollar = m.group(0)
                buf.append(dollar)
                i += len(dollar)
                continue
            if text[i] == ";":
                st = "".join(buf).strip()
                if st:
                    out.append(st)
                buf = []
                i += 1
                continue
        elif text.startswith(dollar, i):
            buf.append(dollar)
            i += len(dollar)
            dollar = ""
            continue
        buf.append(text[i])
        i += 1
    st = "".join(buf).strip()
    if st:
        out.append(st)
    return out


def is_index(stmt: str) -> bool:
    return bool(_RX_INDEX.match(stmt or ""))


def ordered(stmts: Sequence[str]) -> list[str]:
    """把排在最后一句 ALTER TABLE 之前的 CREATE INDEX 挪到那句之后（保持各自原来的先后）；其它语句位置不动。"""
    last_alter = max((i for i, s in enumerate(stmts) if _RX_ALTER.match(s)), default=-1)
    if last_alter < 0:
        return list(stmts)
    head = [s for s in stmts[: last_alter + 1] if not is_index(s)]
    early_idx = [s for s in stmts[: last_alter + 1] if is_index(s)]
    return head + early_idx + list(stmts[last_alter + 1:])


def _is_asyncpg(conn: Any) -> bool:
    return type(conn).__module__.split(".", 1)[0] == "asyncpg"


async def run(conn: Any, ddl: str | Iterable[str], *, label: str = "") -> None:
    """执行一批自愈建表（见模块说明）。建表 / 补列失败 → 已成功的照样提交，再抛第一个错误；建索引失败只记日志。"""
    if not _is_asyncpg(conn):
        if isinstance(ddl, str):
            await conn.execute(ddl)
        else:
            for stmt in ddl:
                await conn.execute(stmt)
        return
    stmts = ordered(split_statements(ddl) if isinstance(ddl, str) else [str(s) for s in ddl])
    hard: list[BaseException] = []
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock($1)", DDL_LOCK_KEY)
        for stmt in stmts:
            try:
                async with conn.transaction():   # 保存点：这一句失败只回滚这一句
                    await conn.execute(stmt)
            except Exception as exc:  # noqa: BLE001
                if is_index(stmt):
                    print(f"[ddl_guard] {label or '自愈建表'} 建索引没成功（不影响功能·下次启动再试）："
                          f"{type(exc).__name__}·{stmt[:80]}")
                else:
                    hard.append(exc)
    if hard:
        raise hard[0]
