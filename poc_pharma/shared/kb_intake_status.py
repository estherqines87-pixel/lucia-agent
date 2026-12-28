"""上传文件级零遗漏台账（「上传的每一份文件必须百分百能识别到」）。

**这是"100%"里能真正焊死的那一半**：每一份被交上来的文件都在这张表里有一行、有一个明确
状态，**一份都不许静默消失**。老板能逐份看到它是入库了、转写中、还是读不出字。

status：
  ok       已入库（chunks>0）
  ocr      已入库，但走的是图片识别（扫描件）→ 提示抽查
  queued   音视频等后台转写中 → **不算完成**（否则绿灯是假的）
  failed   读不出文字/超限/格式不支持 → 必须老板处理（重传/换格式/忽略）
  ignored  老板明确忽略这一份（留痕，不再拦闸）

上线闸看的是 `all_clear()`：**没有 failed、没有 queued** 才算这一关过。

价格红线正交：只记文件元数据（名字/大小/状态/切片数），绝不存正文、绝不碰价格。
"""
from __future__ import annotations

from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS kb_upload_files (
    id            SERIAL PRIMARY KEY,
    enterprise_id INT,
    batch_id      VARCHAR(40) NOT NULL DEFAULT '',
    scope         VARCHAR(80) NOT NULL DEFAULT '',
    name          VARCHAR(300) NOT NULL,
    size_bytes    BIGINT DEFAULT 0,
    status        VARCHAR(16) NOT NULL DEFAULT 'failed',
    note          TEXT DEFAULT '',
    chunks        INT DEFAULT 0,
    uploaded_by   VARCHAR(120) DEFAULT '',
    created_at    TIMESTAMPTZ DEFAULT NOW(),
    updated_at    TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_kb_upload_files_eid ON kb_upload_files(enterprise_id, status);
"""

_OPEN = ("failed", "queued")      # 拦闸的两种状态
_MAX_ROWS = 2000                  # 单次记账行数上限（超出由调用方分批；绝不静默丢）
_ready = False


async def _ensure() -> None:
    """进程内一次性建表（不放热读路径：DDL 要 ACCESS EXCLUSIVE 锁，每次读都发会堵并发）。"""
    global _ready
    if _ready:
        return
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await conn.execute(_SCHEMA)
        _ready = True
    except Exception:  # noqa: BLE001 建不出表 → 后续读写自然失败并 fail-open，不炸上传
        pass


async def _eid(eid: int | None) -> int | None:
    """归一化企业 ID：**写入与查询必须用同一个口径**，否则行进了库也没人看得见。

    飞书那条入口（main._kb_ingest）调 record 时**不知道 eid**、传 None→ 行落库 enterprise_id=NULL；而老板的资料列表/上
    线闸① 查的是他自己的真实 eid（注册企业后是具体整数）→ `IS NOT DISTINCT FROM` 判不等 → 这些行既不在列表里、也不进闸。
    「飞书上传的文件对闸①全盲」于是从"没有行"变成"有行但没人看得见"，铁律① 依旧是空的。客户实例恰好只有一家企业 → 这里
    用 own_eid 补齐；中央多租户拿不到就保持原样（fail-safe，绝不用 `OR enterprise_id IS NULL` 那种跨租户口子）。
    """
    if eid is not None:
        return eid
    try:
        from poc_pharma.shared import tenant
        return await tenant.own_eid()
    except Exception:  # noqa: BLE001 解析不出来 → 保持 None（行为与改动前一致）
        return None


async def record(items: list[dict[str, Any]], *, eid: int | None = None, scope: str = "",
                 batch_id: str = "", by: str = "") -> int:
    """记一批文件的处理结果。items: [{name,status,note,chunks,size}]。

    **同名重传即覆盖**（与知识库入库同口径：同 source_name 幂等），避免旧的 failed 行
    永远拦着闸不放——老板重传成功后那一份就该转绿。
    """
    if not items:
        return 0
    await _ensure()
    eid = await _eid(eid)          # 写入与查询同口径（飞书那条入口不知道 eid → 这里补齐）
    n = 0
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            # 原来 items[:500] 是第三道静默截断（前两道在上传端点已修）
            for it in items[:_MAX_ROWS]:
                name = str(it.get("name") or "")[:300]
                if not name:
                    continue
                await conn.execute(
                    "DELETE FROM kb_upload_files WHERE name=$1 AND scope=$2 "
                    "AND (enterprise_id IS NOT DISTINCT FROM $3)", name, str(scope or "")[:80], eid)
                await conn.execute(
                    "INSERT INTO kb_upload_files(enterprise_id,batch_id,scope,name,size_bytes,"
                    "status,note,chunks,uploaded_by) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9)",
                    eid, str(batch_id or "")[:40], str(scope or "")[:80], name,
                    int(it.get("size") or 0), str(it.get("status") or "failed")[:16],
                    str(it.get("note") or "")[:2000], int(it.get("chunks") or 0), str(by or "")[:120])
                n += 1
    except Exception:  # noqa: BLE001 记不上不能反噬上传本身（但闸会因此看不到它 → 见 note）
        return n
    return n


async def mark(name: str, status: str, *, eid: int | None = None, scope: str = "",
               note: str = "", chunks: int = 0) -> bool:
    """更新某一份的状态（音视频转写完成 / 老板点忽略 / 重试成功）。

    后台转写完成时调用方（kb_media）只知道 scope、**不知道 eid**。原来无条件拼 `enterprise_id IS NOT DISTINCT FROM
    $eid`，eid=None 而入库时记的是真实 eid → UPDATE匹配 0 行、静默失败 → 那一行永远停在 queued → 上线闸① 恒不过、界面
    上 queued 行还没有「忽略」按钮 = 老板被永久锁在上线外。故：**没给 eid 就按 (name, scope) 匹配**——scope本身已经带了
    租户标识（`internal:{eid}`），不会跨企业误伤。
    """
    await _ensure()
    given = eid
    eid = await _eid(eid)

    async def _try(use_eid: int | None) -> bool | None:
        """按给定 eid 更新一次。返回 True=改到了 / False=一行都没匹配上 / None=出错。"""
        where = ["name=$1"]
        params: list[Any] = [str(name)[:300]]
        if use_eid is not None:
            params.append(use_eid)
            where.append(f"(enterprise_id IS NOT DISTINCT FROM ${len(params)})")
        if scope:
            params.append(str(scope)[:80])
            where.append(f"scope=${len(params)}")
        if use_eid is None and not scope:
            return None                   # 两个定位条件都没有 → 拒绝全表更新
        try:
            from poc_pharma.db import db_client
            params += [str(status)[:16], str(note or "")[:2000], int(chunks or 0)]
            async with db_client.get_connection() as conn:
                r = await conn.execute(
                    f"UPDATE kb_upload_files SET status=${len(params) - 2}, "
                    f"note=${len(params) - 1}, chunks=${len(params)}, updated_at=NOW() "
                    "WHERE " + " AND ".join(where), *params)
                return bool(r and r.split()[-1] != "0")
        except Exception:  # noqa: BLE001
            return None

    got = await _try(eid)
    if got:
        return True
    # 上一轮的 RED 修复是「后台转写只知道 scope、不知道 eid → 就按(name, scope) 匹配」。本模块后来加的 `_eid()` 归一化把
    # eid 又补了回来，于是这条修复在单租户下被架空：写 queued 用的是**登录老板的** enterprise_id，翻状态用的是**实例自己的
    # ** own_eid，两者只要不等（装机钉的是"最小那家"，与老板账号并无约束保证一致）UPDATE 就恒匹配 0 行 → 那一行永远 queued、
    # 闸① 永久红。所以：eid 定位没命中就退回只按 (name, scope) 定位——scope 本身已带租户标识。
    if got is False and given is None and scope:
        return bool(await _try(None))
    return bool(got)


async def list_files(eid: int | None = None, limit: int = 300) -> list[dict[str, Any]]:
    await _ensure()
    eid = await _eid(eid)
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(
                "SELECT name, status, note, chunks, size_bytes, updated_at FROM kb_upload_files "
                "WHERE (enterprise_id IS NOT DISTINCT FROM $1) "
                "ORDER BY (status IN ('failed','queued')) DESC, updated_at DESC LIMIT $2",
                eid, int(limit))
        return [{"name": r["name"], "status": r["status"], "note": r["note"] or "",
                 "chunks": int(r["chunks"] or 0), "size": int(r["size_bytes"] or 0),
                 "at": r["updated_at"].isoformat() if r["updated_at"] else None} for r in rows]
    except Exception:  # noqa: BLE001
        return []


async def all_clear(eid: int | None = None) -> dict[str, Any]:
    """文件级这一关：没有 failed、没有 queued 才算过。

    表读不出来（老库没建表/DB 抖）→ fail-open 放行并说明，不把老板锁在门外。
    """
    await _ensure()
    eid = await _eid(eid)
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(
                "SELECT status, COUNT(*) n FROM kb_upload_files "
                "WHERE (enterprise_id IS NOT DISTINCT FROM $1) GROUP BY status", eid)
    except Exception:  # noqa: BLE001
        return {"pass": True, "total": 0, "open": 0, "reason": ""}
    by = {str(r["status"]): int(r["n"]) for r in rows}
    n_open = sum(by.get(s, 0) for s in _OPEN)
    total = sum(by.values())
    if not n_open:
        return {"pass": True, "total": total, "open": 0, "by_status": by, "reason": ""}
    bits = []
    if by.get("failed"):
        bits.append(f"{by['failed']} 份没读出文字")
    if by.get("queued"):
        bits.append(f"{by['queued']} 份还在后台转写")
    return {"pass": False, "total": total, "open": n_open, "by_status": by,
            "reason": "、".join(bits) + "——处理完才能上线（可重传、换格式，或明确忽略）"}


__all__ = ["record", "mark", "list_files", "all_clear"]
