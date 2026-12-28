"""匿名统计·改进 backlog（闭环最后一环）。

匿名统计闭环：信号/样本(P2/P3) → **本模块汇成改进 backlog** → 我们决定改什么/改了没 → 改完即「进化更新」内容。计费只按
积分：进化更新对所有企业免费一键生效（不再有付款门），用新能力时照常按积分扣。
- 改进项有状态机：idea(点子) → planned(排期) → building(在改) → shipped(已发布)。
- `suggest_from_flywheel` 从失败热点(flywheel_signals) + 已评审样本备注(flywheel_samples.note)
  自动**提建议**(不自动入库·由 vendor 采纳)，把"数据"变成"该改什么"的清单。

只 vendor 看·纯产品改进元数据·无 PII·与计费/价格红线正交。可靠性：查询失败抛给端点兜底。
"""
from __future__ import annotations

from typing import Any

_STATUSES = ("idea", "planned", "building", "shipped", "published")
# published = 厂商上架给客户（第1道审批·ay62「两道都要」）。idea/planned/building = 匿名统计原材料(永不删)；shipped =
# 厂商已建好；published = 已上架可推客户。


async def add_item(title: str, detail: str = "", source: str = "manual") -> int:
    """加一条改进项（vendor 采纳建议或手动加）。返回新 id。"""
    src = source if source in ("failure", "sample", "manual") else "manual"
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        return int(await conn.fetchval(
            "INSERT INTO evolution_items(title, detail, source) VALUES ($1,$2,$3) RETURNING id",
            str(title)[:200], str(detail or "")[:2000], src))


async def list_items(status: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    """列改进 backlog（可按状态筛）。最新在前。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        if status in _STATUSES:
            rows = await conn.fetch(
                "SELECT id, title, detail, source, status, created_at, shipped_at "
                "FROM evolution_items WHERE status=$1 ORDER BY created_at DESC LIMIT $2",
                status, int(limit))
        else:
            rows = await conn.fetch(
                "SELECT id, title, detail, source, status, created_at, shipped_at "
                "FROM evolution_items ORDER BY created_at DESC LIMIT $1", int(limit))
    return [dict(r) for r in rows]


async def set_item_status(item_id: int, status: str) -> bool:
    """流转改进项状态；置 shipped 时盖 shipped_at（=进化更新发布时点）。"""
    if status not in _STATUSES:
        return False
    from poc_pharma.db import db_client
    shipped = ", shipped_at = NOW()" if status == "shipped" else ""
    async with db_client.get_connection() as conn:
        r = await conn.execute(
            f"UPDATE evolution_items SET status=$2{shipped} WHERE id=$1", int(item_id), status)
    return r.endswith("1")


async def counts() -> dict[str, int]:
    """各状态条数（看板小计）。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        rows = await conn.fetch("SELECT status, COUNT(*) c FROM evolution_items GROUP BY status")
    out = {s: 0 for s in _STATUSES}
    for r in rows:
        if r["status"] in out:
            out[r["status"]] = int(r["c"] or 0)
    return out


# ── 进化更新"双审批 + 一键更新"──
# 第1道=厂商上架(publish_item·把 shipped→published)；第2道=客户老板一键更新(apply_for_enterprise)。计费只按积分：原来的
# 第三道「付款门」（服务费付到期内才可更新）随服务费一起取消；厂商停用/封禁的企业在登录层（current_user 402）就进不来，
# 这里不另设门。原材料(idea/planned/building/shipped + 匿名统计信号样本)全程留存，从不删除。

_EE_DDL = (
    "CREATE TABLE IF NOT EXISTS enterprise_evolutions ("
    "  enterprise_id INTEGER NOT NULL, item_id BIGINT NOT NULL,"
    "  applied_by VARCHAR(80) NOT NULL DEFAULT '', applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),"
    "  PRIMARY KEY (enterprise_id, item_id))"
)


async def _ensure_ee(conn: Any) -> None:
    """自建 enterprise_evolutions（自愈·像 team_assets，免手动迁移）。"""
    await conn.execute(_EE_DDL)


async def publish_item(item_id: int) -> bool:
    """厂商上架一个进化项给客户（第1道审批）。置 status=published。"""
    return await set_item_status(item_id, "published")


async def available_for_enterprise(enterprise_id: int) -> dict[str, Any]:
    """客户侧：已上架(published)且本企业尚未应用的进化更新 + 已应用列表（不再有「是否已付费」）。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure_ee(conn)
        avail = await conn.fetch(
            "SELECT id, title, detail, shipped_at FROM evolution_items "
            "WHERE status='published' AND id NOT IN "
            "(SELECT item_id FROM enterprise_evolutions WHERE enterprise_id=$1) "
            "ORDER BY shipped_at DESC NULLS LAST, created_at DESC", int(enterprise_id))
        applied = await conn.fetch(
            "SELECT e.item_id AS id, i.title, e.applied_at FROM enterprise_evolutions e "
            "JOIN evolution_items i ON i.id = e.item_id WHERE e.enterprise_id=$1 "
            "ORDER BY e.applied_at DESC", int(enterprise_id))
    return {"available": [dict(r) for r in avail], "applied": [dict(r) for r in applied]}


async def apply_for_enterprise(enterprise_id: int, item_id: int, applied_by: str = "") -> dict[str, Any]:
    """客户老板「一键更新」（第2道审批）。门：必须 published(厂商已上架)。幂等。无付款门。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure_ee(conn)
        item = await conn.fetchrow("SELECT status FROM evolution_items WHERE id=$1", int(item_id))
        if not item:
            return {"error": "该进化项不存在"}
        if item["status"] != "published":
            return {"error": "该更新尚未上架，暂不可更新"}
        await conn.execute(
            "INSERT INTO enterprise_evolutions(enterprise_id, item_id, applied_by) VALUES($1,$2,$3) "
            "ON CONFLICT (enterprise_id, item_id) DO NOTHING",
            int(enterprise_id), int(item_id), str(applied_by or "")[:80])
    return {"ok": True}


# ── 改进需求信号（数据 → 该给哪家企业、哪个场景做什么改进）──
# 三路数据合一：①显式意向(老板在「我的积分」点的 充值/能力咨询·audit_log；旧客户端还会发 pack:<名>)
# ②用量画像(vendor_usage 按企业) ③使用/失败热点(flywheel_signals·FF_DATA_FLYWHEEL 开才有)。只聚合元数据，无聊天原文
# /PII/价格（价格红线正交）。计费只按积分：不再有「卖哪个包」，只剩「改什么」。


async def pack_intent_signals(days: int = 90) -> list[dict[str, Any]]:
    """老板显式意向：audit_log 里的 renewal_request 按 企业×类型 聚合（最强需求信号=人家点名要）。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(
            "SELECT COALESCE(fields->>'enterprise_id','') eid, "
            "COALESCE(fields->>'kind','renew') kind, COUNT(*) c, MAX(ts) last_ts "
            "FROM audit_log WHERE event='renewal_request' "
            "AND ts >= NOW() - ($1::int || ' days')::interval "
            "GROUP BY 1, 2 ORDER BY c DESC LIMIT 100", int(days))
    out: list[dict[str, Any]] = []
    for r in rows:
        k = str(r["kind"] or "renew")
        out.append({
            "enterprise_id": int(r["eid"]) if str(r["eid"]).isdigit() else None,
            "kind": "pack" if k.startswith("pack:") else k,
            "pack": k[5:] if k.startswith("pack:") else "",
            "count": int(r["c"] or 0),
            "last_at": r["last_ts"].isoformat() if r["last_ts"] else "",
        })
    return out


async def pack_insights(days: int = 90) -> dict[str, Any]:
    """改进工坊数据面：意向 + 用量画像 + 意图/失败热点 + 规则派生的「该做什么」建议。

    每一路独立兜底（一路挂了其余照出）；建议只从真数据派生，没有数据=诚实空清单。
    """
    from poc_pharma.shared import signals, usage_tracker

    async def _safe(coro: Any, default: Any) -> Any:
        try:
            return await coro
        except Exception:  # noqa: BLE001
            return default

    intents = await _safe(pack_intent_signals(days), [])
    usage = await _safe(usage_tracker.usage_by_enterprise(min(days, 30)), [])
    top_intents = await _safe(signals.intent_distribution(min(days, 30)), [])
    failures = await _safe(signals.failure_hotspots(min(days, 30)), [])
    # 企业名映射（意向/用量行都带上名字，服务方后台不用对号）
    names: dict[int, str] = {}
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch("SELECT enterprise_id, name FROM enterprises")
        names = {int(r["enterprise_id"]): str(r["name"] or "") for r in rows}
    except Exception:  # noqa: BLE001
        pass
    for i in intents:
        i["name"] = names.get(i.get("enterprise_id") or -1, "")
    for u in usage:
        u["name"] = names.get(u.get("enterprise_id") or -1, "") or "系统/未归属"

    recs: list[dict[str, Any]] = []
    # ① 显式能力咨询（旧客户端的 pack:<名>）→ 逐条跟进（最高优先级：客户点名要的）
    for i in intents:
        if i["kind"] == "pack" and i["pack"]:
            who = i["name"] or (f"企业#{i['enterprise_id']}" if i["enterprise_id"] else "未知企业")
            recs.append({"priority": 1, "type": "explicit",
                         "title": f"跟进 {who} 对「{i['pack']}」的咨询",
                         "basis": f"近{days}天主动提出 {i['count']} 次（最近 {i['last_at'][:10]}）"})
    # ② 用量前列 → 重点回访（用得多=依赖深=最该先听他们的意见）
    for u in [x for x in usage if x.get("enterprise_id")][:3]:
        if u.get("calls", 0) > 0:
            recs.append({"priority": 2, "type": "vip",
                         "title": f"{u['name']}：用量前列·重点回访",
                         "basis": f"近30天 {u['calls']} 次调用 / {u['points']} 积分（用量前列）"})
    # ③ 失败热点 → 修复类更新（发所有客户）
    for f in failures[:3]:
        recs.append({"priority": 3, "type": "fix",
                     "title": f"修复更新：{f.get('agent')}·{f.get('tool')}",
                     "basis": f"近30天 {f.get('count')} 次 {f.get('quality')}"})
    # ④ 意图大头 → 场景增强方向（客户都在干什么，就往哪个场景加深）
    for ti in top_intents[:2]:
        if ti.get("intent") not in ("other", "small_talk") and ti.get("count", 0) > 0:
            recs.append({"priority": 4, "type": "generic",
                         "title": f"场景增强方向：「{ti['intent']}」",
                         "basis": f"近30天 {ti['count']} 次使用（意图大头）"})
    recs.sort(key=lambda r: r["priority"])
    return {"intents": intents, "usage": usage, "top_intents": top_intents,
            "failures": failures, "recommendations": recs, "window_days": days}


async def suggest_from_flywheel(days: int = 30) -> list[dict[str, Any]]:
    """从匿名统计数据**自动提改进建议**（不入库·vendor 采纳才进 backlog）：

    - 失败热点(flywheel_signals 非 ok)：「改进 {agent}·{tool}：近{days}天 {count} 次 {quality}」
    - 已评审样本备注(flywheel_samples.note)：避免重复建议。失败返空。
    """
    from poc_pharma.shared import signals
    suggestions: list[dict[str, Any]] = []
    try:
        hot = await signals.failure_hotspots(days)
    except Exception:  # noqa: BLE001
        hot = []
    _q = {"error": "出错", "empty": "空答", "blocked": "拦截", "retry": "重试"}
    for h in hot:
        suggestions.append({
            "title": f"改进 {h.get('agent')}·{h.get('tool')}：{_q.get(h.get('quality'), h.get('quality'))} {h.get('count')} 次",
            "detail": f"近 {days} 天失败热点：{h.get('agent')} 的 {h.get('tool')} 出现 {h.get('count')} 次「{_q.get(h.get('quality'), h.get('quality'))}」，排查并修复。",
            "source": "failure",
        })
    # 已评审样本的人工备注 → 候选改进项
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            notes = await conn.fetch(
                "SELECT DISTINCT note FROM flywheel_samples "
                "WHERE reviewed = TRUE AND note <> '' "
                "AND created_at >= NOW() - ($1::int || ' days')::interval LIMIT 50", int(days))
        for n in notes:
            suggestions.append({"title": str(n["note"])[:200], "detail": "", "source": "sample"})
    except Exception:  # noqa: BLE001
        pass
    # 去掉已在 backlog 的同标题
    try:
        existing = {i["title"] for i in await list_items()}
        suggestions = [s for s in suggestions if s["title"] not in existing]
    except Exception:  # noqa: BLE001
        pass
    return suggestions
