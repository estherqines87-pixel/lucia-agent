"""价格红线覆盖体检（价格红线文件零改动）。

**为什么要它**：价格红线按「品类名」判定——系统默认保护的是行业中性品类名，而客户导入
自己的产品时，类目叫什么只有他自己知道（"特殊商品" / "需资质品" / 行业惯用叫法…）。
名字对不上就不触发保护，而**没人会主动提醒老板去红线区加一条**。这是唯一的真缺口。

**这个模块只做一件事**：把「库里实际有哪些品类」和「红线已保护哪些」对一遍，把没被保护的
如实列出来给老板看，由他自己判断要不要加。

铁律（审计时按这四条核）：
1. **零行业假设**——不写死任何品类名、不猜哪个"该"保护，只做名单比对；
2. **零判定改动**——不 import 也不触碰输出过滤/查价的过滤逻辑，只读
   `rx_categories.sensitive_categories()`（**只读取、绝不增删任何条目**；会调 refresh_extra
   把名单刷新到最新，那是刷缓存不是改名单，回归锁 test 会核对集合内容前后一致）；
3. **只提醒不代劳**——发现未保护品类绝不自动加红线，必须老板在「价格红线」里点；
4. **fail-silent**——读不到库/Redis 挂 → 返回 unknown 且 ok=True，绝不因为体检失败
   把老板卡在上线自检外面，更不会反向影响任何价格链路。

**口径必须与判定层一致**：判定层比的是库里**原始**类目值（`str(product.get("category","")) in sensitive_categories()`，
不做 strip）。所以本模块**绝不能** strip 后再比——否则库里存成 `"受管制品类 "`（带尾空格/全角空格/NBSP，Excel、ERP导出
的典型残留）时，判定层其实没保护，体检却报「已在红线内·任何场合 0 价」= 对第一红线的主动虚假保证。这类"只差空白/形近"
的值单列成 `mismatch`，**不可确认、恒 ok=False**——它不是"要不要保护"的选择题，是数据脏导致保护静默失效，只能清数据。

老板确认过"这些都不需要保护"的品类记在 Redis（多租户下按企业命名空间）；将来**新导入的
品类**没在确认名单里，会重新冒出来提醒一次。
"""
from __future__ import annotations

import os
import unicodedata
from typing import Any

_ACK_KEY = "settings:redline_health_ack"        # 老板确认"无需保护"的品类集合
_ALERT_KEY = "settings:redline_health_alerted"  # 主动提醒节流（默认 30 天一次）
_SCAN_KEY = "settings:redline_health_scanned"   # 体检节流（默认 6 小时一次·省一次 GROUP BY）
_MAX_GROUPS = 500      # 品类分组上限（防脏数据把返回撑爆）；**超了会如实报 truncated，绝不静默**
_MAX_ACK = 500         # 单次确认条数上限（防客户端灌爆 Redis 集合）
_MAX_TERM = 200        # 单条品类名长度上限（products.category 是 VARCHAR(50)，留足余量不截断真名）
_ZERO_WIDTH = "".join(chr(c) for c in (0x200B, 0x200C, 0x200D, 0xFEFF))


def _env_int(name: str, default: int) -> int:
    """安全读整数 env：写坏了退回默认值。

    原来在模块顶层直接 int(os.getenv(...))，env 写成 "30d" 这类值会在 **import 时**抛 ValueError；而 main.py 的 60s 刷
    新循环是在循环体里 import 本模块的 → 一次配错会连坐把 RBAC 同步 / 远程停用闸 / 上线开关 / 价格红线叠加名单同步整条
    循环静默打死。
    """
    try:
        v = int(str(os.getenv(name, "")).strip() or default)
    except Exception:  # noqa: BLE001
        return default
    return v if v >= 0 else default


def _alert_ttl() -> int:
    """主动提醒节流秒数；配 0 = **关掉主动提醒**（不是"每次都发"——语义反转是审计点）。"""
    return _env_int("REDLINE_HEALTH_ALERT_DAYS", 30) * 86400


def _scan_ttl() -> int:
    """体检节流秒数；配 0 → 退回默认 6 小时（0 会变成每分钟一次全库 GROUP BY）。"""
    h = _env_int("REDLINE_HEALTH_SCAN_HOURS", 6)
    return (h if h > 0 else 6) * 3600


def _review_days() -> int:
    """红线词条多少天没复核算「该回头看看」（D2·默认 180；配 0 退回默认）。"""
    d = _env_int("REDLINE_REVIEW_DAYS", 180)
    return d if d > 0 else 180


async def _review_overdue_sentence() -> str:
    """「红线名单现有 N 条企业自定词，其中 M 条超过 D 天没复核」；没有超期的/读不到 → 空串。

    只拼一句话、只读时间戳，绝不触碰名单内容（判定集合零改动）。
    """
    try:
        from poc_pharma.shared import rx_categories
        days = _review_days()
        overdue = await rx_categories.review_overdue(days)
        if not overdue:
            return ""
        total = len(rx_categories.sensitive_categories() - rx_categories.RX_CATEGORIES)
        return f"红线名单现有 {max(total, len(overdue))} 条企业自定词，其中 {len(overdue)} 条超过 {days} 天没复核"
    except Exception:  # noqa: BLE001 fail-soft：这句加不上也不影响原提醒
        return ""


def _norm(s: str) -> str:
    """只用于**识别"形近但不相等"**：去零宽 + NFKC + 去首尾空白（含全角空格/NBSP）。

    ⚠️ 绝不用它做"受不受保护"的判定——判定必须用原始值，与判定层逐字节同口径。
    """
    t = (s or "").translate({ord(c): None for c in _ZERO_WIDTH})
    return unicodedata.normalize("NFKC", t).strip()


async def _redis() -> Any:
    import redis.asyncio as aioredis
    return aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                             decode_responses=True, socket_connect_timeout=2, socket_timeout=2)


def _ns(eid: int | None) -> str:
    """键后缀。**只在多租户中央栈下按企业分开**——单租户客户机恒用裸键。

    原来"有 eid 就加后缀"，而后台 60s 循环调的是无参版本(eid=None)、看板传的是真实 eid → 两边读写两把不同的键：老板在
    界面上点了「无需保护」，后台照样每 30 天提醒一次。
    """
    try:
        from poc_pharma.shared.tenant import is_multi_tenant_sync
        if is_multi_tenant_sync() and eid is not None:
            return f":{int(eid)}"
    except Exception:  # noqa: BLE001
        pass
    return ""


def _ack_key(eid: int | None) -> str:
    return f"{_ACK_KEY}{_ns(eid)}"


async def _acked(eid: int | None = None) -> set[str]:
    """老板已确认"无需保护"的品类。读不到 → 空集（宁可多提醒一次，不吞掉提醒）。"""
    try:
        r = await _redis()
        return {str(x) for x in await r.smembers(_ack_key(eid)) if str(x)}
    except Exception:  # noqa: BLE001
        return set()


async def _category_counts(eid: int | None = None) -> dict[str, Any] | None:
    """库里实际的品类分布（**原样，不做任何清洗**）。读不到 → None（区分"空库"和"读不到"）。

    多租户中央栈按企业隔离（`tenant_and`：单租户恒空串=客户机查询逐字节不变）。
    """
    try:
        from poc_pharma.db import db_client
        from poc_pharma.shared import tenant
        params: list[Any] = []
        f = tenant.tenant_and(eid, params)
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(
                "SELECT category, COUNT(*) AS n FROM products "
                f"WHERE COALESCE(category,'') <> ''{f} "
                f"GROUP BY category ORDER BY n DESC, category LIMIT {_MAX_GROUPS + 1}", *params)
            # 类目为空/NULL 的产品：按品类判定的保护对它们完全不生效，如实报出来
            p2: list[Any] = []
            f2 = tenant.tenant_and(eid, p2)
            blank = int(await conn.fetchval(
                f"SELECT COUNT(*) FROM products WHERE COALESCE(category,'') = ''{f2}", *p2) or 0)
        items = [(str(r["category"]), int(r["n"] or 0)) for r in rows]
        truncated = len(items) > _MAX_GROUPS
        return {"items": items[:_MAX_GROUPS], "truncated": truncated, "blank": blank}
    except Exception:  # noqa: BLE001
        return None


async def scan(eid: int | None = None) -> dict[str, Any]:
    """对一遍：库里品类 vs 红线名单。纯只读、纯比对，不改任何东西。

    status:
      unknown  读不到产品库 → 不下结论（ok=True，绝不卡上线）
      empty    库里还没产品 → 无从谈起（ok=True）
      ok       没有"未保护且老板还没确认"的品类、也没有形近失配（ok=True）
      pending  有品类既没进红线、老板也没确认过（ok=False）
      dirty    有品类"只差空白/形近"于红线里的名字 → 保护实际没生效（ok=False·不可确认）
    """
    data = await _category_counts(eid)
    if data is None:
        return {"status": "unknown", "ok": True, "protected": [], "unprotected": [],
                "mismatch": [], "pending": [], "acked": [], "total_categories": 0,
                "truncated": False, "blank_category": 0,
                "hint": "暂时读不到产品库，稍后再看"}
    counts = data["items"]
    if not counts and not data["blank"]:
        return {"status": "empty", "ok": True, "protected": [], "unprotected": [],
                "mismatch": [], "pending": [], "acked": [], "total_categories": 0,
                "truncated": False, "blank_category": 0,
                "hint": "还没导入产品，导入后这里会自动对一遍"}

    # 只读价格红线名单（默认 ∪ 企业叠加）——refresh 失败也不影响：默认恒在
    from poc_pharma.shared import rx_categories
    try:
        await rx_categories.refresh_extra()
    except Exception:  # noqa: BLE001
        pass
    guarded = rx_categories.sensitive_categories()
    guarded_norm = {_norm(g): g for g in guarded}

    acked = await _acked(eid)
    protected: list[dict[str, Any]] = []
    unprotected: list[dict[str, Any]] = []
    mismatch: list[dict[str, Any]] = []
    for name, cnt in counts:
        if name in guarded:                      # 与判定层同口径：原样比对
            protected.append({"name": name, "products": cnt})
        elif _norm(name) in guarded_norm:        # 只差空白/形近 → 保护静默失效
            mismatch.append({"name": name, "products": cnt,
                             "expected": guarded_norm[_norm(name)]})
        else:
            unprotected.append({"name": name, "products": cnt, "acked": name in acked})
    pending = [x["name"] for x in unprotected if not x["acked"]]

    notes: list[str] = []
    if mismatch:
        notes.append(f"{len(mismatch)} 个品类名与红线里的写法只差空格/符号，保护没生效")
    if pending:
        notes.append(f"{len(pending)} 个品类不在价格红线内，看一眼要不要加")
    if data["truncated"]:
        notes.append(f"品类数超过 {_MAX_GROUPS}，只对了产品数最多的前 {_MAX_GROUPS} 个")
    if data["blank"]:
        notes.append(f"{data['blank']} 个产品没填类目，按品类的保护对它们不生效")
    status = "dirty" if mismatch else ("pending" if pending else "ok")
    return {
        "status": status,
        # 截断时不敢下"都对过了"的结论：宁可留一个待确认，也不给假绿
        "ok": not mismatch and not pending and not data["truncated"],
        "protected": protected,
        "unprotected": unprotected,
        "mismatch": mismatch,
        "pending": pending,
        "acked": sorted(acked),
        "total_categories": len(counts),
        "truncated": data["truncated"],
        "blank_category": data["blank"],
        "hint": " · ".join(notes) if notes else "库里的品类都已确认过",
    }


async def acknowledge(names: list[str] | None = None, on: bool = True,
                      eid: int | None = None, by: str = "") -> dict[str, Any]:
    """老板确认某些品类"无需价格保护"（或撤销确认）。**不动红线名单**，只记"别再提醒我"。

    names 为空 → 对当前全部未保护品类一次性确认（前端的「这些都无需保护」）。形近失配（mismatch）的品类**不可确认**——
    那是数据脏导致保护失效，确认掉等于把警报关了。每次都留痕（抑制一条安全提醒是需要可追溯的动作）。
    """
    blocked: list[str] = []
    if names is None:
        r0 = await scan(eid)
        names = [x["name"] for x in r0.get("unprotected", [])]
    else:
        r0 = await scan(eid)
        bad = {x["name"] for x in r0.get("mismatch", [])}
        blocked = [n for n in names if n in bad]
        names = [n for n in names if n not in bad]
    clean: list[str] = []
    for n in (names or []):
        s = str(n or "")[:_MAX_TERM]
        if s and s not in clean:
            clean.append(s)
        if len(clean) >= _MAX_ACK:
            break
    if not clean:
        return {"ok": True, "changed": 0,
                **({"blocked": blocked, "note": "名字带空格/符号的品类不能确认，请先清理数据"}
                   if blocked else {})}
    try:
        r = await _redis()
        if on:
            await r.sadd(_ack_key(eid), *clean)
        else:
            await r.srem(_ack_key(eid), *clean)
    except Exception:  # noqa: BLE001 记不上 → 下次照常提醒（错在"多提醒"一侧）
        return {"ok": False, "error": "暂时存不上，请稍后重试"}
    try:   # 留痕：谁在什么时候关掉/打开了哪些品类的提醒
        from poc_pharma.shared.observability import log_decision
        log_decision("redline_health_ack", on=bool(on), count=len(clean),
                     terms=clean[:20], enterprise_id=eid, by=by or "")
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "changed": len(clean), "on": on,
            **({"blocked": blocked} if blocked else {})}


async def alert_if_needed(eid: int | None = None) -> bool:
    """主动提醒老板一句（节流：默认 30 天一次；体检本身 6 小时一次）。

    发的是**行业中性且不含具体品类名**的一句话（品类清单是 boss-only 数据，不该广播到 on-call 群/秘书队列），只报条数
    + 指路去看板。

    中央多租户：后台循环不带企业号——原来体检按「归属不明」查空、提醒就算发出也被通知链整条丢掉。现在不带时体检中央自家
    那家（CENTRAL_HOME_ENTERPRISE_ID·没配 → 不体检不提醒），提醒带上体检的那家企业号。单租户一个字不变（不带企业号·调
    用与原来一致）。
    """
    if _alert_ttl() <= 0:            # 配 0 = 关掉主动提醒
        return False
    try:   # Argus（安全值守）开着 = 它的「有品类还没进价格红线」检查接手提醒（同一件事不发两遍）
        from poc_pharma.shared import argus
        if argus.enabled():
            return False
    except Exception:  # noqa: BLE001
        pass
    from poc_pharma.shared import tenant
    multi = tenant.is_multi_tenant_sync()
    if multi and eid is None:
        eid = tenant.home_eid_sync()
        if eid is None:
            return False
    try:
        r = await _redis()
        # 原子占位：exists→set 两步之间有窗口，多进程会双发
        if not await r.set(_SCAN_KEY + _ns(eid), "1", ex=_scan_ttl(), nx=True):
            return False
        if await r.exists(_ALERT_KEY + _ns(eid)):   # 提醒节流：已经提醒过就不再烦
            return False
    except Exception:  # noqa: BLE001 Redis 挂 → 不提醒（宁可不发，不刷屏）
        return False

    res = await scan(eid)
    if res.get("status") not in ("pending", "dirty"):
        return False
    n_bad = len(res.get("mismatch") or [])
    n_pend = len(res.get("pending") or [])
    parts = []
    if n_bad:
        parts.append(f"{n_bad} 个品类的名字与红线里的写法只差空格/符号，保护没生效")
    if n_pend:
        parts.append(f"{n_pend} 个品类还不在价格红线内")
    _review = await _review_overdue_sentence()   # D2：有超期没复核的词条才多这一句
    if _review:
        parts.append(_review)
    text = ("【价格红线提醒】" + "；".join(parts) + "。\n"
            "请到后台「知识库 → 价格红线」看一眼：需要对外保密价格的加进去，"
            "确认不需要的点「无需保护」，以后不再提醒。")
    sent = False
    try:
        from poc_pharma.shared import ops_notify
        sent = bool(await ops_notify.notify_oncall(text, **({"eid": eid} if multi else {})))
    except Exception:  # noqa: BLE001
        sent = False
    if not sent:      # 发失败还写 30 天节流键 = 这条提醒永远丢了。没发出去就不占坑。
        return False
    try:
        r = await _redis()
        await r.set(_ALERT_KEY + _ns(eid), "1", ex=_alert_ttl())
    except Exception:  # noqa: BLE001
        pass
    return True


__all__ = ["scan", "acknowledge", "alert_if_needed"]
