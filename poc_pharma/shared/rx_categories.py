"""受管制/敏感品类清单（价格红线共用常量·单一事实源·行业中性底座）。

所有「按品类把敏感品类价格挡在源头」的消费方（查价源头堵、库存/晨报渲染、台账拼装、KB 检索标记）都从这里取，避免各处复
制漂移。改动名单前先和 （价格红线相邻）。

价格红线=所有行业的通用安全底座：默认保护「受管制/敏感品类」等中性品类；每个行业按自己知识库建自己的价格红线（药企
add_term("处方药")、别的行业加别的）。检测/过滤逻辑不随名单内容变——只是默认保护的品类名从药企特化改为行业中性。

价格红线企业可配：消费方用 `sensitive_categories()` = 代码默认(地板·永不削弱) ∪ 企业叠加。铁律——`RX_CATEGORIES` 这几个
**永远在保护内**(union 恒含)，企业只能"多保护"、不能"少保护"。企业叠加名单从 DB `sensitive_terms` 异步刷进 `_extra`(缓
存)；读不到/出错 → 仅用默认(价格红线不破)。
"""
from __future__ import annotations

from typing import Any

# 默认保护品类（行业中性底座）：新企业先跑通用价格红线，传知识库后按行业叠加自己的敏感品类。
RX_CATEGORIES: frozenset[str] = frozenset({"受管制品类", "敏感品类", "管制品类"})
_extra: set[str] = set()  # 企业叠加(实例级·从 sensitive_terms 刷)；只增不减价格红线


def sensitive_categories() -> frozenset[str]:
    """当前受价格红线保护的全部品类 = 代码默认 ∪ 企业叠加。消费方都调它（恒含 3 个默认）。"""
    return RX_CATEGORIES | _extra


_REDIS_KEY = "sensitive:extra"   # Fix1：企业叠加名单也存 Redis(快·跨进程即时·≤1ms 读)


async def _redis() -> Any:
    import os

    import redis.asyncio as aioredis
    return aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                            decode_responses=True, socket_connect_timeout=2, socket_timeout=2)


async def refresh_extra() -> None:
    """刷企业叠加名单进缓存。Fix1：优先读 Redis(快·写时即同步)，Redis 空/挂 → 回落 DB(权威)。
    失败 → 保留旧缓存（默认在 union 里恒在，价格红线不破）。价格红线-for-价格 链路每次查前都调它=零窗口。"""
    global _extra
    try:
        r = await _redis()
        if await r.exists(_REDIS_KEY):
            _extra = {str(t).strip() for t in await r.smembers(_REDIS_KEY) if str(t).strip()}
            return
    except Exception:  # noqa: BLE001 Redis 不可用 → 回落 DB
        pass
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch("SELECT term FROM sensitive_terms")
        terms = {str(x["term"]).strip() for x in rows if str(x["term"]).strip()}
        _extra = terms
        try:  # 顺手回填 Redis(下次走快路径)
            r = await _redis()
            await r.delete(_REDIS_KEY)
            if terms:
                await r.sadd(_REDIS_KEY, *terms)
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001 读不到就维持现状，绝不清空到少于默认
        pass


async def add_term(term: str, added_by: str = "") -> dict[str, Any]:
    """企业叠加一个敏感品类/品种。写 DB(权威)+Redis(即时跨进程)+本进程缓存。"""
    t = (term or "").strip()
    if not t:
        return {"error": "不能为空"}
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await conn.execute(
            "INSERT INTO sensitive_terms(term, added_by) VALUES($1,$2) ON CONFLICT (term) DO NOTHING",
            t, added_by or "")
    _extra.add(t)
    try:
        r = await _redis()
        await r.sadd(_REDIS_KEY, t)   # 其他进程下次 refresh(价格查前必刷)即见
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "term": t}


async def remove_term(term: str) -> dict[str, Any]:
    """移除企业叠加项（**只动企业叠加·删不掉代码默认 3 个**=价格红线不可削弱）。"""
    t = (term or "").strip()
    if t in RX_CATEGORIES:
        return {"error": "这是系统默认合规敏感品类，不可删除"}
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await conn.execute("DELETE FROM sensitive_terms WHERE term=$1", t)
    _extra.discard(t)
    try:
        r = await _redis()
        await r.srem(_REDIS_KEY, t)
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True}


async def list_terms() -> dict[str, Any]:
    """列当前价格红线名单：默认(锁定) + 企业叠加(可删)。供 Dashboard。

    D2（时间戳批）：额外多返回 `extra_meta: [{term, added_at, reviewed_at}]`——`extra` 字段原样不动（前端/旧测试零影响）；
    元数据读不到（库挂/旧库没这列）→ 日期全 None。
    """
    await refresh_extra()
    out: dict[str, Any] = {"defaults": sorted(RX_CATEGORIES), "extra": sorted(_extra)}
    out["extra_meta"] = await _extra_meta(sorted(_extra))
    return out


# ── 复核时间（D2·只增读写、判定集合语义一个字不动）────────────────────────────────
_REVIEWED_COL_DDL = "ALTER TABLE sensitive_terms ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMPTZ"


def _iso(ts: Any) -> str | None:
    try:
        return ts.isoformat(timespec="seconds") if ts is not None else None
    except Exception:  # noqa: BLE001
        return None


async def _fetch_meta() -> dict[str, dict[str, Any]]:
    """term → {added_at, reviewed_at}（datetime）。列不存在/库挂 → 能拿多少拿多少，最差空 dict。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        try:
            rows = await conn.fetch("SELECT term, added_at, reviewed_at FROM sensitive_terms")
        except Exception:  # noqa: BLE001 旧库没 reviewed_at 列 → 退一步只拿 added_at
            rows = await conn.fetch("SELECT term, added_at FROM sensitive_terms")
    out: dict[str, dict[str, Any]] = {}
    for x in rows:
        t = str(x["term"]).strip()
        if t:
            out[t] = {"added_at": x["added_at"],
                      "reviewed_at": x["reviewed_at"] if "reviewed_at" in x.keys() else None}
    return out


async def _extra_meta(terms: list[str]) -> list[dict[str, Any]]:
    try:
        meta = await _fetch_meta()
    except Exception:  # noqa: BLE001 fail-soft：名单照常、只是没日期
        meta = {}
    return [{"term": t,
             "added_at": _iso((meta.get(t) or {}).get("added_at")),
             "reviewed_at": _iso((meta.get(t) or {}).get("reviewed_at"))} for t in terms]


async def mark_reviewed(term: str) -> dict[str, Any]:
    """老板/经理点「我看过了，这条还准」：只盖复核时间戳，名单内容零变化。"""
    t = (term or "").strip()
    if not t:
        return {"error": "不能为空"}
    if t in RX_CATEGORIES:
        return {"error": "这是系统默认合规敏感品类，由系统维护，不需要复核"}
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        try:
            res = await conn.execute("UPDATE sensitive_terms SET reviewed_at=now() WHERE term=$1", t)
        except Exception:  # noqa: BLE001 旧库没这列 → 自愈加列后再试一次（幂等 DDL）
            await conn.execute(_REVIEWED_COL_DDL)
            res = await conn.execute("UPDATE sensitive_terms SET reviewed_at=now() WHERE term=$1", t)
    if not str(res).endswith(" 1"):
        return {"error": "名单里没有这一条"}
    from poc_pharma.shared.clock import now_local
    return {"ok": True, "term": t, "reviewed_at": now_local().isoformat(timespec="seconds")}


async def review_overdue(days: int) -> list[str]:
    """超过 days 天没复核的企业叠加词（从没复核过的按加入时间算）。读不到 → 空（只提醒不代劳）。"""
    try:
        from poc_pharma.shared.clock import days_ago
        meta = await _fetch_meta()
    except Exception:  # noqa: BLE001
        return []
    out: list[str] = []
    for t, m in meta.items():
        last = m.get("reviewed_at") or m.get("added_at")
        d = days_ago(last)
        if d is not None and d > int(days):
            out.append(t)
    return sorted(out)
