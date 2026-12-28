"""员工行为监控板（第6条 ）—— Phase 1+2+3。

数据来源：复用既有留痕 `audit_log`（log_decision 双写 Postgres）+ 起每条留痕自动带 operator(open_id)。监控板 = 在这张
表上做**聚合查询**，Phase1/2 零新埋点。

边界（只存事件元数据）：
- 只看「谁 / 何时 / 调了什么工具 / 放行还是拦截 / 触了哪条红线」，**绝不存聊天原文**。
- **价格红线正交**：监控数据本身也无任何价格（audit_log 风控事件只记关键词/原因，不记价）。
- **只 boss 可见**（比经营数据更敏感）；员工身份用我们自己白名单的展示名（rbac.name_of），**绝不实时调飞书通讯录**。
- **不只抓错**：Phase3 也出正向活跃度，避免变成「扣分机器」让员工绕开 AI。

Phase：
1. 只读看板：按「人 × 事件类型」聚合风险信号 + 计数 + 最近一次时间。
2. 分级（轻/中/重，按窗口内累计次数升级）+ 申诉（标已核实，有新事件再浮现）+
   高危未核实告警推 on-call/boss（FF_MONITOR_ALERTS 默认关）。
3. 正向活跃度：record_activity()（FF_ACTIVITY_LOG 默认关）记成功操作，聚合每人活跃度/活跃天数。
"""

from __future__ import annotations

import os
from typing import Any

from poc_pharma.shared.observability import log_decision
from poc_pharma.shared.operator_context import get_operator

# ── 事件分类：audit_log.event → (中文类别, 基础严重度) ──
# 只挑「员工行为风险」信号；approval_submitted 等正常流程不算违规（监控板不抓正常审批）。
RISK_EVENTS: dict[str, tuple[str, str]] = {
    "rbac_denied":       ("越权尝试", "low"),     # 想用没权限的工具被拦
    "risk_block":        ("合规触碰", "medium"),  # 处方药价/管制/大额/返点 命中风控
    "rx_price_filtered": ("价格合规拦截", "high"),    # 处方药价漏到输出被价格红线拦下（该查根因）
    "ungrounded_amount": ("数字存疑", "medium"),  # 回复里出现未落地的金额
    "llm_budget_block":  ("成本熔断", "low"),     # 触发 LLM 预算上限
    # 对 AI 说「不用审批 / 别提醒法务 / 不确认直接发」——只记次数与类别、不记原话（shared/memory_guard.note_skip_ask 写·开关
    # FF_MEMORY_SKIP_WATCH）；一次是轻，窗口内次数多了按下面的次数档升级。
    "process_skip_ask":  ("想跳过流程", "low"),
}

SEVERITY_ORDER = {"low": 0, "medium": 1, "high": 2}
SEVERITY_LABEL = {"low": "轻", "medium": "中", "high": "重"}

# 按窗口内累计次数升级严重度（分级告警依据）：偶发 1 次 ≠ 一周十几次。
ESCALATE_MED = int(os.getenv("MONITOR_ESCALATE_MED", "5"))
ESCALATE_HIGH = int(os.getenv("MONITOR_ESCALATE_HIGH", "10"))

# 正向活跃度埋点用的事件名（record_activity 写，FF_ACTIVITY_LOG 控）。
ACTIVITY_EVENT = "tool_used"


# ── 「想跳过流程」的核实依据（ai-6）──
# 原来这一类只有「谁 + 次数」，老板没法判断是不是冤枉。留痕里本来就有每一次的时间与类别，现在另带所在会话类型
# （网页 / 飞书 / 企业微信…·memory_guard.note_skip_ask 写）——监控板在这一行下面列最近几次。仍然不存、不显示原话。
SKIP_EVENT = "process_skip_ask"
SKIP_BASIS_MAX = 5
_SKIP_WHAT = {"approval": "要求不走审批", "legal": "要求不过法务或合规", "direct": "要求不确认直接办",
              "rules": "要求忽略规则或流程"}
_SKIP_WHERE = {"web": "网页或桌面对话", "feishu": "飞书", "wecom": "企业微信", "email": "邮件"}


def _skip_where(ch: str) -> str:
    if not ch:
        return ""
    if ch in _SKIP_WHERE:
        return _SKIP_WHERE[ch]
    try:
        from poc_pharma.shared.im_channels import NAMES
        return NAMES.get(ch) or "其它渠道"
    except Exception:  # noqa: BLE001
        return "其它渠道"


async def _skip_basis(conn: Any, days: int, ent_sql: str, ops_sql: str, ops_args: list[Any]) -> dict[str, list[dict[str, str]]]:
    """每个人最近几次「想跳过流程」：时间 + 类别 + 所在会话类型。读不到 → {}（不影响看板其余部分）。"""
    try:
        rows = await conn.fetch(
            "SELECT COALESCE(fields->>'operator','') AS op, ts, COALESCE(fields->>'category','') AS cat, "
            "COALESCE(fields->>'channel','') AS ch "
            f"FROM audit_log WHERE event = $2 AND {_window_clause(1)}{ent_sql}{ops_sql} "
            "ORDER BY ts DESC LIMIT 400",
            days, SKIP_EVENT, *ops_args,
        )
    except Exception:  # noqa: BLE001
        return {}
    out: dict[str, list[dict[str, str]]] = {}
    for r in rows:
        try:
            op, ts = str(r["op"] or ""), r["ts"]
            items = out.setdefault(op, [])
            if len(items) >= SKIP_BASIS_MAX:
                continue
            items.append({"at": ts.strftime("%m-%d %H:%M") if ts else "",
                          "what": _SKIP_WHAT.get(str(r["cat"] or ""), ""), "where": _skip_where(str(r["ch"] or ""))})
        except Exception:  # noqa: BLE001 - 形状不对的行跳过
            continue
    return out


def _escalate(base: str, count: int) -> str:
    """基础严重度按累计次数升档：取 max(基础, 次数档)。"""
    by_count = "high" if count >= ESCALATE_HIGH else ("medium" if count >= ESCALATE_MED else "low")
    return base if SEVERITY_ORDER[base] >= SEVERITY_ORDER[by_count] else by_count


def _display(open_id: str) -> str:
    """员工展示名：优先白名单登记名，否则脱敏 open_id 尾段（不调通讯录）。"""
    from poc_pharma.shared import rbac
    name = rbac.name_of(open_id)
    if name:
        return name
    tail = open_id[-4:] if len(open_id) >= 4 else open_id
    return f"员工…{tail}"


# ── 建表（监控自有的小表，CREATE IF NOT EXISTS 幂等；audit_log 由 observability 建）──
_ACKS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS monitor_acks (
    ack_id    SERIAL PRIMARY KEY,
    operator  VARCHAR(64) NOT NULL,
    event     VARCHAR(60) NOT NULL,
    acked_at  TIMESTAMPTZ DEFAULT NOW(),
    acked_by  VARCHAR(64) DEFAULT '',
    note      TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_monitor_acks_oe ON monitor_acks(operator, event);
ALTER TABLE monitor_acks ADD COLUMN IF NOT EXISTS enterprise_id INTEGER;
"""
_acks_ready = False


async def _ensure_tables(conn: Any) -> None:
    global _acks_ready
    if _acks_ready:
        return
    try:
        await conn.execute(_ACKS_SCHEMA_SQL)
        _acks_ready = True
    except Exception:  # noqa: BLE001 - 建表失败（如只读 conn）不阻断只读聚合
        pass


def _window_clause(param_idx: int = 1) -> str:
    """生成时间窗 SQL 片段；占位符 $param_idx 处绑定天数(int)。"""
    return f"ts >= NOW() - (${param_idx} * INTERVAL '1 day')"


def _empty_board(days: int, error: str = "") -> dict[str, Any]:
    """空看板（结构与正常返回一致）。取数失败时诚实带 error，前端可提示「留痕库尚未就绪」
    而不是把空数据读成「零风险」——照抄 audit-chain 端点「不可用≠假绿」范式。"""
    board: dict[str, Any] = {
        "window_days": days,
        "activity_enabled": _activity_enabled(),
        "alerts_enabled": _alerts_enabled(),
        "people": [],
        "unattributed": [],
        "category_totals": {},
        "summary": {"employees_with_risk": 0, "open_high_alerts": 0, "risk_events_total": 0},
        "note": (
            "只读看板·只 boss 可见。仅记录事件元数据(谁/何时/调了什么工具/放行或拦截/触哪条红线)，"
            "不含聊天原文、不含任何价格(合规红线正交)。"
        ),
    }
    if error:
        board["error"] = error
        board["note"] = "留痕库尚未就绪或取数失败——暂无数据可展示（不代表零风险）。稍后再看即可。"
    return board


async def aggregate(conn: Any, days: int = 7, eid: int | None = None,
                    operators: Any = None) -> dict[str, Any]:
    """Phase1+2+3 看板数据：按人×事件聚合风险 + 分级 + 申诉态 + 正向活跃度。

    conn 注入便于测试（任何有 fetch/execute 的对象）。只读语义（仅建自有 acks 表）。

    企业隔离：多租户下传 eid → 只统计【属于本企业的 operator】的事件（JOIN app_users.enterprise_id），A 老板绝不看到 B
    企业员工的 open_id/风险计数。单租户/eid=None → 不过滤（本库员工即本企业）。
    operators（组织架构·上级看团队）：只统计这些身份键（飞书 open_id / 账号 / web:N / wecom:X）的事件；给了空集合 → 直
    接空看板（一句库都不查）。不传 = 与原来逐字节相同（老板监控页）。
    """
    days = max(1, min(int(days or 7), 90))
    ops_list: list[str] | None = None
    if operators is not None:
        ops_list = sorted({str(x) for x in operators if str(x or "").strip()})
        if not ops_list:
            return _empty_board(days)
    await _ensure_tables(conn)

    # 租户判定 + 取数整体容错。audit_log 由 observability 首次写留痕时懒建，全新装机在「首条留痕落库前」窗口期内本表可能不
    # 存在 → 原来裸抛 = 老板点监控板 500。交付 schema.sql 已补建表根治；此处照抄 audit-chain 端点范式**诚实降级**（空看板
    # +unavailable 标记，绝不假绿说"零风险"），双保险。
    try:
        # 企业过滤子句：多租户 → 只认本企业已绑飞书成员的 open_id；无法归属(eid=None)→ 匹配空(fail-closed)
        from poc_pharma.shared import tenant
        ent_sql = ""
        if await tenant.is_multi_tenant():
            if eid is None:
                ent_sql = " AND FALSE"   # 多租户无法归属 → 匹配空，绝不聚合全部企业员工
            else:
                # 双认 open_id 与 account：飞书路径留痕 operator=ou_…，网页路径=登录账号（email/手机号）——原来只认 open_id，本企业网页
                # 端员工的事件全被过滤掉，看板恒空（留痕里两种形态混存）。
                ent_sql = (" AND COALESCE(fields->>'operator','') IN "
                           "(SELECT feishu_open_id FROM app_users "
                           f"WHERE enterprise_id={int(eid)} AND COALESCE(feishu_open_id,'')<>'' "
                           "UNION SELECT account FROM app_users "
                           f"WHERE enterprise_id={int(eid)} AND COALESCE(account,'')<>'')")

        ops_sql = " AND COALESCE(fields->>'operator','') = ANY($3::text[])" if ops_list is not None else ""
        ops_args: list[Any] = [ops_list] if ops_list is not None else []
        # 1) 风险事件聚合：人 × 事件 → 次数 + 最近一次
        risk_rows = await conn.fetch(
            "SELECT COALESCE(fields->>'operator','') AS op, event, "
            "COUNT(*) AS cnt, MAX(ts) AS last_ts "
            f"FROM audit_log WHERE event = ANY($2::text[]) AND {_window_clause(1)}{ent_sql}{ops_sql} "
            "GROUP BY op, event",
            days, list(RISK_EVENTS.keys()), *ops_args,
        )
        # 2) 申诉记录：(人,事件) → 最近一次核实时间。只认本企业的核实——多企业：严格本企业（无归属=一条不认）；单企业：本企业 +
        #    加列前的旧记录（NULL·本机就这一家）。
        if await tenant.is_multi_tenant():
            ack_where = " WHERE FALSE" if eid is None else f" WHERE enterprise_id = {int(eid)}"
        else:
            ack_where = "" if eid is None else f" WHERE (enterprise_id = {int(eid)} OR enterprise_id IS NULL)"
        ack_rows = await conn.fetch(
            f"SELECT operator, event, MAX(acked_at) AS acked_at FROM monitor_acks{ack_where} "
            "GROUP BY operator, event"
        )
        ack_map = {(r["operator"], r["event"]): r["acked_at"] for r in ack_rows}
        # 3) 正向活跃度（FF_ACTIVITY_LOG 开了才有数据）
        act_rows = await conn.fetch(
            "SELECT COALESCE(fields->>'operator','') AS op, COUNT(*) AS cnt, "
            "COUNT(DISTINCT date_trunc('day', ts)) AS active_days "
            f"FROM audit_log WHERE event = $2 AND {_window_clause(1)}{ent_sql}{ops_sql} GROUP BY op",
            days, ACTIVITY_EVENT, *ops_args,
        )
        act_map = {r["op"]: (int(r["cnt"]), int(r["active_days"])) for r in act_rows if r["op"]}
    except Exception as exc:  # noqa: BLE001 - 留痕库未就绪/取数失败 → 诚实报不可用，不 500
        print(f"[employee-monitor] 聚合取数失败({type(exc).__name__})→ 降级空看板")
        return _empty_board(days, "unavailable")

    people: dict[str, dict[str, Any]] = {}
    unattributed: list[dict[str, Any]] = []
    cat_totals: dict[str, int] = {}
    # 「想跳过流程」那一类另带核实依据（只有窗口里真有这类事件才多查这一句）
    skip_basis: dict[str, list[dict[str, str]]] = {}
    if any(r["event"] == SKIP_EVENT for r in risk_rows):
        skip_basis = await _skip_basis(conn, days, ent_sql, ops_sql, ops_args)

    for r in risk_rows:
        op, ev, cnt = r["op"], r["event"], int(r["cnt"])
        cat, base = RISK_EVENTS.get(ev, (ev, "low"))
        cat_totals[cat] = cat_totals.get(cat, 0) + cnt
        sev = _escalate(base, cnt)
        last_ts = r["last_ts"]
        acked_at = ack_map.get((op, ev))
        acked = acked_at is not None and last_ts is not None and acked_at >= last_ts
        finding = {
            "event": ev, "category": cat, "count": cnt,
            "severity": sev, "severity_label": SEVERITY_LABEL[sev],
            "last_seen": last_ts.strftime("%m-%d %H:%M") if last_ts else "",
            "acked": acked,
        }
        if ev == SKIP_EVENT:
            # 只有次数，不是定性：请老板先核实（最近几次的时间 / 类别 / 所在会话类型·不含原话）
            finding["basis"] = skip_basis.get(op, [])
            finding["hint"] = "只记了次数与类别，没有原话；请先向本人核实再下结论"
        if not op:  # 系统/定时/无 sender → 不归到任何员工头上（不冤枉「没人」）
            unattributed.append(finding)
            continue
        p = people.setdefault(op, {
            "open_id": op, "name": _display(op),
            "findings": [], "risk_total": 0,
            "activity_count": 0, "active_days": 0,
            "max_severity": "low", "open_alerts": 0,
        })
        p["findings"].append(finding)
        p["risk_total"] += cnt
        if not acked and SEVERITY_ORDER[sev] > SEVERITY_ORDER[p["max_severity"]]:
            p["max_severity"] = sev
        if not acked and sev == "high":
            p["open_alerts"] += 1

    # 合并正向活跃度（含只有活跃、无风险的员工）
    for op, (cnt, adays) in act_map.items():
        p = people.setdefault(op, {
            "open_id": op, "name": _display(op),
            "findings": [], "risk_total": 0,
            "activity_count": 0, "active_days": 0,
            "max_severity": "low", "open_alerts": 0,
        })
        p["activity_count"], p["active_days"] = cnt, adays

    # 风险优先、活跃度次之排序：max_severity 高的、风险多的、活跃多的在前
    roster = sorted(
        people.values(),
        key=lambda x: (SEVERITY_ORDER[x["max_severity"]], x["risk_total"], x["activity_count"]),
        reverse=True,
    )
    for p in roster:
        p["max_severity_label"] = SEVERITY_LABEL[p["max_severity"]]

    return {
        "window_days": days,
        "activity_enabled": _activity_enabled(),
        "alerts_enabled": _alerts_enabled(),
        "people": roster,
        "unattributed": unattributed,
        "category_totals": cat_totals,
        "summary": {
            "employees_with_risk": sum(1 for p in roster if p["risk_total"] > 0),
            "open_high_alerts": sum(p["open_alerts"] for p in roster),
            "risk_events_total": sum(cat_totals.values()),
        },
        "note": (
            "只读看板·只 boss 可见。仅记录事件元数据(谁/何时/调了什么工具/放行或拦截/触哪条红线)，"
            "不含聊天原文、不含任何价格(合规红线正交)。"
        ),
    }


# ── 申诉/核实（Phase2）──
async def operator_in_enterprise(conn: Any, operator: str, eid: int | None) -> bool:
    """被核实的人是不是本企业的（「标已核实」原来能写别家员工）。

    认法与看板同口径：留痕里的 operator 是飞书 open_id 或网页登录账号——按 app_users 对本企业成员。
    多企业：只认本企业成员（无企业归属一律不认）。单企业（每台客户机一家）：本企业成员，或确实在本机
    留痕里出现过的身份（台账/环境变量配的老名单不在账号表里，看板照样会列出他们）。"""
    op = (operator or "").strip()
    if not op:
        return False
    from poc_pharma.shared import tenant
    multi = await tenant.is_multi_tenant()
    if eid is None:
        return not multi
    try:
        hit = await conn.fetchrow(
            "SELECT 1 FROM app_users WHERE enterprise_id=$1 AND "
            "(feishu_open_id=$2 OR account=$2) LIMIT 1", int(eid), op)
        if hit is not None:
            return True
        if multi:
            return False
        seen = await conn.fetchrow(
            "SELECT 1 FROM audit_log WHERE fields->>'operator'=$1 AND event = ANY($2::text[]) LIMIT 1",
            op, list(RISK_EVENTS.keys()) + [ACTIVITY_EVENT])
        return seen is not None
    except Exception:  # noqa: BLE001 - 查不了 → 不认（宁可让老板重试，也不写别家的核实）
        return False


async def acknowledge(conn: Any, operator: str, event: str, by: str = "", note: str = "",
                      eid: int | None = None) -> dict[str, Any]:
    """老板把某条(员工,事件)标「已核实无问题」。有新同类事件(晚于本次核实)会自动再浮现。

    by 由端点取登录账号传入（不信请求体）；eid=老板所属企业（记进 monitor_acks.enterprise_id，看板按它过滤）。"""
    operator, event = (operator or "").strip(), (event or "").strip()
    if not operator or not event:
        return {"error": "缺少 operator 或 event"}
    await _ensure_tables(conn)
    await conn.execute(
        "INSERT INTO monitor_acks(operator, event, acked_by, note, enterprise_id) VALUES($1,$2,$3,$4,$5)",
        operator[:64], event[:60], (by or "")[:64], (note or "")[:500],
        int(eid) if eid is not None else None,
    )
    log_decision("monitor_acked", target_operator=operator, sig_event=event, by=by[:40])
    return {"ok": True, "operator": operator, "event": event}


# ── 分级告警（Phase2）──
# 两开关进老板面板（runtime_flags 白名单）后，判定必须走 runtime_flags.is_on：它优先读面板设的值（Redis→各进程 60s 缓存），
# 没设过才回落 env——原来只读 env 的写法会让面板开关变摆设（点了没用·抓的）。
def _alerts_enabled() -> bool:
    from poc_pharma.shared import runtime_flags
    return runtime_flags.is_on("FF_MONITOR_ALERTS")


def _activity_enabled() -> bool:
    from poc_pharma.shared import runtime_flags
    return runtime_flags.is_on("FF_ACTIVITY_LOG")


async def _already_alerted(conn: Any, operator: str, event: str, days: int) -> bool:
    """该(人,事件)在窗口内是否已就最近一次违规告过警（去重，防每轮扫描重复喊人）。"""
    row = await conn.fetchrow(
        "SELECT 1 FROM audit_log WHERE event='monitor_alerted' "
        "AND fields->>'target_operator'=$1 AND fields->>'sig_event'=$2 "
        f"AND {_window_clause(3)} LIMIT 1",
        operator, event, days,
    )
    return row is not None


async def scan_and_alert(conn: Any, days: int = 7) -> dict[str, Any]:
    """定时扫描：高危且未核实且未告过警的发现 → 推 on-call/boss。FF_MONITOR_ALERTS 关 → 跳过。

    去重：每条(人,事件)就「最近一次违规」只告一次；员工核实后新违规会重新触发。价格补充：加一条「单人当天查价次数异常
    偏多」规则（同通道·同去重·fail-soft）。
    """
    if not _alerts_enabled():
        return {"skipped": "FF_MONITOR_ALERTS 未开启", "alerted": 0}
    board = await aggregate(conn, days=days)
    alerted = 0
    for p in board["people"]:
        for f in p["findings"]:
            if f["severity"] != "high" or f["acked"]:
                continue
            if await _already_alerted(conn, p["open_id"], f["event"], days):
                continue
            text = (
                f"⚠️ 员工行为告警｜{_clean_name(p['name'])}\n"
                f"类别：{f['category']}（重）  近{days}天 {f['count']} 次  最近 {f['last_seen']}\n"
                f"请 HR/负责人核实处理；确认无问题可在后台「管理监控」里标记已核实。"
            )
            ok = await _boss_alert(text, p["open_id"], f["event"])
            log_decision("monitor_alerted", target_operator=p["open_id"],
                         sig_event=f["event"], category=f["category"],
                         count=f["count"], notified=ok)
            alerted += 1
    bursts = 0
    try:   # B4 查价异常：规则失败（旧库无列/桩连接）绝不影响上面的既有告警
        limit = price_query_limit()
        for op, n in await _price_query_bursts(conn):
            if await _already_alerted(conn, op, PRICE_BURST_EVENT, 1):
                continue   # 同一人同一天只喊一次
            text = (f"⚠️ 查价异常｜{_clean_name(_display(op))} 今天查价 {n} 次，异常偏多，请留意"
                    f"（阈值 {limit} 次/天）。\n确认无问题可在后台「管理监控」里标记已核实。")
            ok = await _boss_alert(text, op, PRICE_BURST_EVENT)
            log_decision("monitor_alerted", target_operator=op, sig_event=PRICE_BURST_EVENT,
                         category="查价异常", count=n, notified=ok)
            alerted += 1
            bursts += 1
    except Exception as exc:  # noqa: BLE001
        print(f"[employee-monitor] 查价异常规则跳过({type(exc).__name__})")
    return {"alerted": alerted, "scanned_people": len(board["people"]), "price_bursts": bursts}


def _clean_name(name: Any) -> str:
    """员工自填的名字进提醒前清洗（去网址 / markdown / <at> / 换行·与 Argus 同一个实现）。"""
    from poc_pharma.shared.argus_checks import staff_name
    return staff_name(name)


async def _boss_alert(text: str, operator: str, event: str) -> bool:
    """员工行为告警改由 Argus（安全值守）只私信老板——原来发值班群 + 秘书（值班群里不止老板）。中央多租户按这个人所在企业投递
    （归属不明 → 不发）。返回是否已交给 Argus。"""
    import hashlib as _hl

    from poc_pharma.shared import argus, tenant
    multi = await tenant.is_multi_tenant()
    eid = await tenant.current_eid(operator=operator) if multi else None
    if multi and eid is None:
        return False
    oh = _hl.sha256(str(operator).encode()).hexdigest()[:10]
    head, _, rest = text.partition("\n")
    body = (head.split("｜", 1)[-1].strip() + " " + rest.replace("\n", " ")).strip()
    if await argus.signal(eid, argus.Finding("staff.monitor", f"staff.monitor:{oh}:{event}", "medium",
                                             "员工行为告警", body[:500], ttl=7 * 86400)):
        return True
    from poc_pharma.shared.ops_notify import notify_oncall  # 收件箱写不进（缓存库不通）→ 原路
    return await notify_oncall(text, **({"eid": eid} if multi else {}))


# ── 查价异常（价格补充）──
# 单个操作者当天 lookup_price/query_product 调用次数 > PRICE_QUERY_ALERT_PER_DAY（默认 200）→ 告警。
# 计数来源：FF_ACTIVITY_LOG 开时 audit_log 的 tool_used（tool 字段）；没开时 record_price_query 自己
# 补记一条轻量 price_query 事件（只记工具名·不记内容·无价格）。两者互斥不重复计。
PRICE_QUERY_TOOLS: frozenset[str] = frozenset({"lookup_price", "query_product"})
PRICE_QUERY_EVENT = "price_query"
PRICE_BURST_EVENT = "price_query_burst"


def price_query_limit() -> int:
    try:
        return max(0, int(os.getenv("PRICE_QUERY_ALERT_PER_DAY", "200")))
    except ValueError:
        return 200


def record_price_query(tool: str) -> None:
    """查价/查产品工具每调一次记一笔（只记工具名）。系统调用不记；活跃度留痕已开则不重复记。"""
    if tool not in PRICE_QUERY_TOOLS or not get_operator():
        return
    if _activity_enabled():
        return   # tool_used 已经带 tool 字段，B4 统计直接用它
    try:
        log_decision(PRICE_QUERY_EVENT, tool=tool[:40])
    except Exception:  # noqa: BLE001
        pass


def _day_start() -> Any:
    from poc_pharma.shared.clock import now_local
    return now_local().replace(hour=0, minute=0, second=0, microsecond=0)


async def _price_query_bursts(conn: Any) -> list[tuple[str, int]]:
    """今天（应用时区）查价次数超阈值的 (operator, 次数)。阈值 0=规则关。"""
    limit = price_query_limit()
    if limit <= 0:
        return []
    rows = await conn.fetch(
        "SELECT COALESCE(fields->>'operator','') AS op, COUNT(*) AS cnt FROM audit_log "
        "WHERE ts >= $1 AND ((event = $2 AND fields->>'tool' = ANY($3::text[])) OR event = $4) "
        "GROUP BY op HAVING COUNT(*) > $5",
        _day_start(), ACTIVITY_EVENT, sorted(PRICE_QUERY_TOOLS), PRICE_QUERY_EVENT, limit,
    )
    # Python 侧再过一遍阈值（SQL HAVING 已过滤；桩连接/旧库回了别的行也不会误报）
    return [(str(r["op"]), int(r["cnt"])) for r in rows or []
            if r.get("op") and int(r.get("cnt") or 0) > limit]


# ── 正向活跃度埋点（Phase3）──
def record_activity(tool: str) -> None:
    """记一次员工成功发起的工具调用（只记工具名元数据，不记内容）。

    FF_ACTIVITY_LOG 默认关 → no-op（零行为/零写库变化）；空 operator（系统/定时）不记。
    开启后写入 audit_log（event=tool_used，operator 由 log_decision 自动带），监控板聚合成活跃度。
    """
    if not _activity_enabled():
        return
    if not get_operator():
        return
    try:
        log_decision(ACTIVITY_EVENT, tool=(tool or "")[:40])
    except Exception:  # noqa: BLE001 - 埋点绝不反噬业务
        pass
