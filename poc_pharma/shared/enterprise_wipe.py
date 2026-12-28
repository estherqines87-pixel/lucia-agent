"""按企业清数据的「清单 + 执行器」（演示企业重置 / 客户退订演练共用）。

只回答两件事：
  1. `plan(conn, eid)`：这家企业在库里有哪些数据、各多少行（按表列出·只读）；
  2. `execute(conn, eid, *, demo_only=True)`：真的删——**只许对登记过的演示 / 练习企业执行**（`demo_enterprises` 表里有
     这一行，由调用方传 demo_only=True 时本模块再核一次库）；这里一律不执行（只能 plan 预演）。

哪些表算「这家企业的数据」：库里所有带 `enterprise_id` 或 `eid` 列的表（information_schema 现查·新表自动纳入），
加上按会话号 / 资料范围归属的几张（知识库 `chat_id` 以 `internal:{企业}` / `dash:{企业}:` 开头、审批单 `chat_id` 以 `dash:{企业}:` 开头、
知识库音视频时间索引 `kb_media_index.scope` 同一套范围写法·见 SCOPE_TABLES）。
**留着不删**（法定 / 记账 / 安全台账·写进 RETAIN）：企业行本身（改状态）/ 积分流水 / 用量记账 / 审计哈希链 / 查毒记录 / 演示企业登记表 /
数据快照（防改动底稿·库里触发器到期前不许删·到期自己清）。
删的顺序：先删有外键指向别人的子表（价格 / 协议价 / 订单 / 会话消息 / 简历候选人…），再删父表，同一个事务里，失败整体回滚。
不碰任何价格判定、价格红线逻辑。
"""
from __future__ import annotations

from typing import Any

RETAIN: frozenset[str] = frozenset({
    "enterprises", "points_ledger", "vendor_usage", "audit_log", "audit_chain_head", "file_scan_log",
    "demo_enterprises", "incident_ledger", "drill_runs",
    # 数据快照（shared/data_snapshots）是防改动的历史底稿——库里有触发器，到期（expires_at）之前删不掉、也改不了；原来没列在
    # 这里 → 演示企业重置 / 退订演练整个事务被触发器拒掉、全部回滚。留着、到期由快照自己的清理删（内容本身按字段加密存）。
    "data_snapshots",
})
# 不按 enterprise_id / chat_id、而按「资料范围」归属的表：(表, 列)。与知识库 chat_id 同一套范围写法（internal:{企业} / dash:{企业}:…）。
# 知识库音视频时间索引 kb_media_index 只有 scope 列，原来漏删。
SCOPE_TABLES: dict[str, str] = {"kb_media_index": "scope"}
# 先删（子表 / 有外键指向其它业务表）；没列到的按表名顺序跟在后面
FIRST: tuple[str, ...] = (
    "approval_steps", "chat_messages", "resume_candidates", "customer_agreements", "prices", "price_tiers",
    "competitor_prices", "orders", "kb_contextual", "kb_chunks", "kb_topic_pages", "kb_sources",
)
LAST: tuple[str, ...] = ("products", "customers", "app_users")

_SQL_COLS = ("SELECT table_name, column_name FROM information_schema.columns "
             "WHERE table_schema = current_schema() AND column_name = ANY($1::text[])")


def _ident(name: str) -> str:
    if not name.replace("_", "").isalnum():
        raise ValueError(f"表名不合法：{name}")
    return '"' + name + '"'


# 「重置」演示企业时保留的：账号与登录相关（演示用的老板账号重置后还能登录）
ACCOUNT_TABLES: frozenset[str] = frozenset({"app_users", "user_avatars", "user_devices", "user_second_factor"})


async def _targets(conn: Any, eid: int, keep: frozenset[str] = frozenset()) -> list[tuple[str, str, list[Any]]]:
    """(表名, WHERE 子句, 参数)；只读。keep 里的表不列。"""
    rows = await conn.fetch(_SQL_COLS, ["enterprise_id", "eid", "chat_id", *sorted(set(SCOPE_TABLES.values()))])
    cols: dict[str, set[str]] = {}
    for r in rows:
        cols.setdefault(str(r["table_name"]), set()).add(str(r["column_name"]))
    out: list[tuple[str, str, list[Any]]] = []
    for t, cs in cols.items():
        if t in RETAIN or t in keep:
            continue
        if "enterprise_id" in cs:
            out.append((t, "enterprise_id = $1", [eid]))
        elif "eid" in cs:
            out.append((t, "eid = $1", [eid]))
        elif "chat_id" in cs and (t.startswith("kb_") or t == "approval_requests"):
            out.append((t, "(chat_id = $1 OR chat_id LIKE $2)", [f"internal:{eid}", f"dash:{eid}:%"]))
        elif t in SCOPE_TABLES and SCOPE_TABLES[t] in cs:
            col = SCOPE_TABLES[t]
            out.append((t, f"({col} = $1 OR {col} LIKE $2)", [f"internal:{eid}", f"dash:{eid}:%"]))
    order = {n: i for i, n in enumerate(FIRST)}
    last = {n: i for i, n in enumerate(LAST)}
    out.sort(key=lambda x: (0 if x[0] in order else (2 if x[0] in last else 1),
                            order.get(x[0], last.get(x[0], 0)), x[0]))
    return out


async def plan(conn: Any, eid: int, *, keep: frozenset[str] = frozenset()) -> list[dict[str, Any]]:
    """每张表这家企业有多少行（只读·0 行的不列）。"""
    out: list[dict[str, Any]] = []
    for t, where, args in await _targets(conn, int(eid), keep):
        try:
            n = int(await conn.fetchval(f"SELECT count(*) FROM {_ident(t)} WHERE {where}", *args) or 0)
        except Exception:  # noqa: BLE001 某张表读不了：如实标出来
            out.append({"table": t, "rows": None})
            continue
        if n:
            out.append({"table": t, "rows": n})
    return out


async def is_demo(conn: Any, eid: int) -> bool:
    try:
        return bool(await conn.fetchval("SELECT 1 FROM demo_enterprises WHERE enterprise_id=$1", int(eid)))
    except Exception:  # noqa: BLE001
        return False


class NotDemoError(RuntimeError):
    pass


async def execute(conn: Any, eid: int, *, demo_only: bool = True,
                  keep: frozenset[str] = frozenset()) -> list[dict[str, Any]]:
    """真删（一个事务）。demo_only 恒须为 True：库里核不到是演示 / 练习企业 → NotDemoError，一行不删。"""
    if not demo_only or not await is_demo(conn, int(eid)):
        raise NotDemoError("只能清演示或练习企业的数据")
    done: list[dict[str, Any]] = []
    async with conn.transaction():
        for t, where, args in await _targets(conn, int(eid), keep):
            res = await conn.execute(f"DELETE FROM {_ident(t)} WHERE {where}", *args)
            try:
                n = int(str(res).split()[-1])
            except (ValueError, IndexError):
                n = 0
            if n:
                done.append({"table": t, "rows": n})
    return done


__all__ = ["ACCOUNT_TABLES", "FIRST", "LAST", "NotDemoError", "RETAIN", "SCOPE_TABLES", "execute", "is_demo", "plan"]
