"""台账写入死信队列（「写失败=静默蒸发」根治）。

背景：11+ 个台账写入器对 write_bitable_records 失败一律 `except: print`——报价单 PDF已发给用户="成功"，台账缺行只留在容
器 stdout，审计链断裂且不可发现。方案：在 FeishuClient.write_bitable_records 这个**唯一咽喉**上挂兜底——失败的 records
原样落 Postgres bitable_dlq 表（耐久、进每日备份），并喊一声 on-call 群；补录跑`python -m
poc_pharma.scripts.bitable_dlq_replay`。

纪律：
- capture() 绝不抛——死信兜底自己不能成为新故障源（DB 也挂了就只剩 print，尽力而为）。
- 重放经由同一个 write_bitable_records，用 contextvar 防「重放失败→再入死信」套娃。
- batch_create 非幂等：重放成功但标记失败的窗口可能产生重复行——**宁重勿丢**
  （重复行对账/人眼能发现，丢失发现不了）。
- 价格红线正交：这里只存「写入器已构造好的 fields」，Rx 价在上游已是留空/None，
  死信不会比原始写入多任何一个价格数字。
- 单测密闭：conftest 置 BITABLE_DLQ=0 旁路（防单测写真库），专测自己开。
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import os
import re
from typing import Any

from poc_pharma.db.db_client import get_connection

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS bitable_dlq (
    dlq_id      SERIAL PRIMARY KEY,
    app_token   VARCHAR(80) NOT NULL,
    table_id    VARCHAR(80) NOT NULL,
    records     JSONB NOT NULL,
    error       VARCHAR(300) DEFAULT '',
    created_at  TIMESTAMPTZ DEFAULT NOW(),
    replayed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_bitable_dlq_pending
ON bitable_dlq(replayed_at) WHERE replayed_at IS NULL;
ALTER TABLE bitable_dlq ADD COLUMN IF NOT EXISTS attempts INT DEFAULT 0;
ALTER TABLE bitable_dlq ADD COLUMN IF NOT EXISTS last_error VARCHAR(300) DEFAULT '';
ALTER TABLE bitable_dlq ADD COLUMN IF NOT EXISTS dismissed_at TIMESTAMPTZ;
ALTER TABLE bitable_dlq ADD COLUMN IF NOT EXISTS dismissed_note VARCHAR(200) DEFAULT '';
"""
# dismissed_at：行照留（可查·可撤销）；补写命令 --dismiss 标、--undismiss 撤。

_schema_ready = False
# 重放进行中标记：重放路径再失败时不重复入队（行还在队里没标记，留给下次）
_replaying: contextvars.ContextVar[bool] = contextvars.ContextVar("dlq_replaying", default=False)


def enabled() -> bool:
    return os.getenv("BITABLE_DLQ", "1") != "0"


async def _ensure_schema() -> None:
    global _schema_ready
    if _schema_ready:
        return
    async with get_connection() as conn:
        await conn.execute(_SCHEMA_SQL)
    _schema_ready = True


async def capture(
    app_token: str, table_id: str, records: list[dict[str, Any]], error: str
) -> bool:
    """失败 records 落死信表 + on-call 提醒。绝不抛；入队成功返回 True。"""
    if not enabled() or _replaying.get():
        return False
    try:
        await _ensure_schema()
        async with get_connection() as conn:
            await conn.execute(
                "INSERT INTO bitable_dlq(app_token, table_id, records, error) "
                "VALUES($1,$2,$3::jsonb,$4)",
                app_token,
                table_id,
                json.dumps(records, ensure_ascii=False, default=str),
                str(error)[:300],
            )
    except Exception as exc:  # noqa: BLE001 - DB 也挂了只剩 print，尽力而为
        print(f"[bitable-dlq] 死信落库失败(已尽力): {type(exc).__name__}: {exc}")
        return False
    # 通知拆两路（老板看得到的消息绝不出现命令行/技术黑话）：
    #  · 老板/企业侧（notify_oncall→桌面弹窗/秘书）：只给人话安抚，说清"已留存·自动补录·无需操作"。
    #  · 厂商/技术侧（notify_vendor）：带 table_id/错误/补录命令，给真正处理的人。飞书台账是本机自家的（中央多租户下托管企
    # 业的数据不写台账）→ 多租户带中央自家企业号（原来不带 → 通知链认不出归属整条丢掉）；单租户不带（调用与原来一致）。
    try:
        from poc_pharma.shared import tenant
        from poc_pharma.shared.ops_notify import notify_oncall
        await notify_oncall(
            f"有 {len(records)} 条记录暂时没能存进台账，系统已自动留存，会在后台自动补写，"
            "通常无需您操作。",
            **tenant.home_eid_kw(),
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared.ops_notify import notify_vendor
        await notify_vendor(
            f"📥 台账写入失败，{len(records)} 条已入死信（table={table_id}）\n"
            f"错误：{str(error)[:120]}\n"
            "补录：docker exec poc_pharma_main python -m poc_pharma.scripts.bitable_dlq_replay"
        )
    except Exception:  # noqa: BLE001
        pass
    return True


async def pending(limit: int = 100, *, max_age_days: int | None = None,
                  max_attempts: int | None = None) -> list[dict[str, Any]]:
    """未重放的死信（对账/CLI/后台自动补写用）。max_age_days / max_attempts 只给自动补写用：
    太旧的、试了多次还失败的留给人工（CLI 不带这两个参数 = 全部）。"""
    await _ensure_schema()
    where = ["replayed_at IS NULL", "dismissed_at IS NULL"]
    args: list[Any] = [limit]
    if max_age_days is not None:
        args.append(int(max_age_days))
        where.append(f"created_at > NOW() - make_interval(days => ${len(args)})")
    if max_attempts is not None:
        args.append(int(max_attempts))
        where.append(f"COALESCE(attempts, 0) < ${len(args)}")
    async with get_connection() as conn:
        rows = await conn.fetch(
            "SELECT dlq_id, app_token, table_id, records, error, created_at, "
            "COALESCE(attempts, 0) AS attempts, COALESCE(last_error, '') AS last_error "
            f"FROM bitable_dlq WHERE {' AND '.join(where)} ORDER BY dlq_id LIMIT $1",
            *args,
        )
    return [dict(r) for r in rows]


# 之前没配企业子域名时，文档链接被拼成「https://.feishu.cn/docx/…」（非法链接）。存进死信的是当时已经拼好的字段 → 重放
# 前换成通用域名（与 feishu/docs.doc_url 修好后的拼法一致）。更正：1254069 AttachFieldConvFail 的真因不是域名，是经营建
# 议台账的「文档链接」列被预建成了附件列（ledger_tables 预建样本给错了占位）；链接已是 www 形式仍失败即为证。列类型改写
# 见 ledger_tables.fit_url_fields。
_BROKEN_HOST = re.compile(r"https://\.(feishu\.cn|larksuite\.com)(?=[/?#]|$)")


def repair_records(value: Any) -> Any:
    """重放前修复已知的坏字段（目前只有上面那种坏链接）；其余原样。不改动入参。"""
    if isinstance(value, str):
        return _BROKEN_HOST.sub(r"https://www.\1", value)
    if isinstance(value, list):
        return [repair_records(v) for v in value]
    if isinstance(value, dict):
        return {k: repair_records(v) for k, v in value.items()}
    return value


_REPLAY_LOCK_KEY = 0x5D1A_B17D   # Postgres 会话级咨询锁：后台自动补写与人工补录脚本互斥（批量写入非幂等）


class _ReplayLock:
    """拿到锁 → ok=True；别人正在补写 → ok=False（这一趟直接跳过，不排队）。整段持有同一条连接。"""

    def __init__(self) -> None:
        self.ok = False
        self._cm: Any = None
        self._conn: Any = None

    async def __aenter__(self) -> _ReplayLock:
        self._cm = get_connection()
        self._conn = await self._cm.__aenter__()
        self.ok = bool(await self._conn.fetchval("SELECT pg_try_advisory_lock($1)", _REPLAY_LOCK_KEY))
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        try:
            if self.ok:
                await self._conn.execute("SELECT pg_advisory_unlock($1)", _REPLAY_LOCK_KEY)
        finally:
            await self._cm.__aexit__(*exc)
        return False


_BUSY = {"pending": 0, "replayed": 0, "failed": 0, "busy": 1}


async def replay(limit: int = 100, *, max_age_days: int | None = None,
                 max_attempts: int | None = None) -> dict[str, int]:
    """重放 pending 死信：成功→标 replayed_at；失败→次数 +1、记下错误，留队下次再试。
    另一处正在补写（后台循环 / 人工脚本）→ 这趟跳过，返回 busy=1。"""
    async with _ReplayLock() as lk:
        if not lk.ok:
            return dict(_BUSY)
        items = await pending(limit, max_age_days=max_age_days, max_attempts=max_attempts)
        return await _replay_ids(items)


async def replay_all(batch: int = 100) -> dict[str, int]:
    """CLI 用：一批批重放。"""
    total = {"pending": 0, "replayed": 0, "failed": 0}
    tried: set[int] = set()
    async with _ReplayLock() as lk:
        if not lk.ok:
            return dict(_BUSY)
        while True:
            items = [it for it in await pending(len(tried) + batch) if it["dlq_id"] not in tried][:batch]
            if not items:
                break
            tried.update(it["dlq_id"] for it in items)
            res = await _replay_ids(items)
            for k in total:
                total[k] += res[k]
    return total


async def _replay_ids(items: list[dict[str, Any]]) -> dict[str, int]:
    """按给定的死信行重放（replay / replay_all 共用）：重放前先修已知坏字段、按表里真实的列类型改写超链接值（经营建议台账「文
    档链接」列建成了附件 / 文本列），经同一个写入咽喉。"""
    from poc_pharma.feishu.client import FeishuClient
    from poc_pharma.feishu.ledger_tables import fit_url_fields

    ok = fail = 0
    fc = FeishuClient(app_id=os.getenv("FEISHU_APP_ID"), app_secret=os.getenv("FEISHU_APP_SECRET"),
                      mock_mode=False)
    token = _replaying.set(True)
    try:
        for it in items:
            recs = it["records"]
            if isinstance(recs, str):
                recs = json.loads(recs)
            try:
                fixed = await fit_url_fields(fc, it["app_token"], it["table_id"], repair_records(recs))
                await fc.write_bitable_records(it["app_token"], it["table_id"], fixed)
            except Exception as exc:  # noqa: BLE001
                fail += 1
                print(f"  ❌ #{it['dlq_id']} 重放失败: {type(exc).__name__}: {str(exc)[:160]}")
                try:
                    async with get_connection() as conn:
                        await conn.execute(
                            "UPDATE bitable_dlq SET attempts=COALESCE(attempts,0)+1, last_error=$2 "
                            "WHERE dlq_id=$1", it["dlq_id"], f"{type(exc).__name__}: {exc}"[:300])
                except Exception:  # noqa: BLE001
                    pass
                continue
            async with get_connection() as conn:
                await conn.execute("UPDATE bitable_dlq SET replayed_at=NOW() WHERE dlq_id=$1", it["dlq_id"])
            ok += 1
    finally:
        _replaying.reset(token)
    return {"pending": len(items), "replayed": ok, "failed": fail}


async def dismiss(before: Any, note: str) -> int:
    """返回标了几条。行不删。"""
    await _ensure_schema()
    async with get_connection() as conn:
        res = await conn.execute(
            "UPDATE bitable_dlq SET dismissed_at=NOW(), dismissed_note=$2 "
            "WHERE replayed_at IS NULL AND dismissed_at IS NULL AND created_at < $1", before, str(note or "")[:200])
    return int(str(res).split()[-1]) if str(res).split() and str(res).split()[-1].isdigit() else 0


async def undismiss() -> int:
    """撤销「不补写」。"""
    await _ensure_schema()
    async with get_connection() as conn:
        res = await conn.execute(
            "UPDATE bitable_dlq SET dismissed_at=NULL, dismissed_note='' WHERE replayed_at IS NULL AND dismissed_at IS NOT NULL")
    return int(str(res).split()[-1]) if str(res).split() and str(res).split()[-1].isdigit() else 0


async def dismissed_count() -> int:
    await _ensure_schema()
    async with get_connection() as conn:
        return int(await conn.fetchval(
            "SELECT count(*) FROM bitable_dlq WHERE replayed_at IS NULL AND dismissed_at IS NOT NULL") or 0)


AUTO_MAX_AGE_DAYS = 7      # 自动补写只管最近 7 天的（更旧的人工决定）
AUTO_MAX_ATTEMPTS = 5      # 试 5 次还失败 → 停止自动重试、告诉厂商，留给人工


async def replay_loop() -> None:
    """后台自动补写（让给老板的那句「会在后台自动补写」成真）：每小时一趟，只补最近 7 天、试过不到 5 次的；没开死信 / 没配飞
    书凭证就什么都不做。BITABLE_DLQ_AUTO_SEC=0 关掉。"""
    try:
        interval = int(os.getenv("BITABLE_DLQ_AUTO_SEC", "3600"))
    except ValueError:
        interval = 3600
    if interval <= 0:
        return
    await asyncio.sleep(min(interval, 300))      # 启动先让一会儿，别和开机的一堆初始化抢
    while True:
        try:
            if enabled() and await _has_feishu_credentials():
                await _auto_replay_once()
        except Exception as exc:  # noqa: BLE001 - 后台循环绝不退出
            print(f"[bitable-dlq] 自动补写跳过: {type(exc).__name__}")
        await asyncio.sleep(interval)


async def _has_feishu_credentials() -> bool:
    """env 配了，或配置助手存过主应用凭证（FeishuClient 无参构造时同样回退到它）。"""
    if os.getenv("FEISHU_APP_ID") and os.getenv("FEISHU_APP_SECRET"):
        return True
    try:
        from poc_pharma.shared import feishu_provision
        return bool(await feishu_provision.primary_credentials())
    except Exception:  # noqa: BLE001
        return False


async def _auto_replay_once() -> dict[str, int]:
    res = await replay(50, max_age_days=AUTO_MAX_AGE_DAYS, max_attempts=AUTO_MAX_ATTEMPTS)
    if res.get("busy"):
        return res
    if res["replayed"]:
        print(f"[bitable-dlq] 自动补写：成功 {res['replayed']} / 失败 {res['failed']}")
    # 刚好试满次数的告诉厂商一次（之后不再进自动补写，不会重复报）
    try:
        async with get_connection() as conn:
            n = await conn.fetchval(
                "SELECT count(*) FROM bitable_dlq WHERE replayed_at IS NULL AND dismissed_at IS NULL AND attempts = $1 "
                "AND created_at > NOW() - make_interval(days => $2)", AUTO_MAX_ATTEMPTS, AUTO_MAX_AGE_DAYS)
        if n:
            from poc_pharma.shared.ops_notify import notify_vendor
            await notify_vendor(f"📥 台账死信自动补写 {AUTO_MAX_ATTEMPTS} 次仍失败：{n} 条，需人工看一下"
                                "（补录：docker exec poc_pharma_main python -m poc_pharma.scripts.bitable_dlq_replay --list）")
            async with get_connection() as conn:
                await conn.execute(
                    "UPDATE bitable_dlq SET attempts = attempts + 1 WHERE replayed_at IS NULL "
                    "AND dismissed_at IS NULL AND attempts = $1",
                    AUTO_MAX_ATTEMPTS)
    except Exception:  # noqa: BLE001
        pass
    return res
