"""匿名统计·信号层（隐私匿名统计地基 P1）。

各客户独立实例 → 把【脱敏后的聚合信号】回传中央 → 我们分析改进 → 进化更新推回各实例。
本模块是匿名统计的**单一咽喉 + 去标识红线**（类比 rx_filter 之于价格红线）：信号只能从这里产出。

铁律（deny-by-default·只放行白名单字段·两层防护）：
1. **构造期安全**：build_signal 只接收枚举/数值参数（意图大类·agent·工具·质量档·延迟档·错误码·
   价格红线/风控触发计数），**根本不接收任何自由文本** → 原文进不来。
2. **防御性清洗**：sanitize 二次兜底——只保留白名单键；任何值若像 PII（手机/身份证/邮箱）或
   超长自由文本，整条信号作废（返回 None）。即便上游误传也漏不出去。

绝不出：聊天原文 / 姓名电话身份证 / 客户名 / open_id 明文 / 处方药价（价格红线正交）。
只出：实例号·日期·意图大类·agent/工具代号·质量档·延迟档·错误码·价格红线/风控触发计数。

FF_DATA_FLYWHEEL 默认开（与客户模板一致·显式 =0 可关）——只采上述脱敏信号。
"""
from __future__ import annotations

import os
import re
from collections import deque
from typing import Any

# 意图大类（固定枚举·从结构化字段派生，绝不从原文抽）。未知 → "other"。
INTENT_CATEGORIES: tuple[str, ...] = (
    "quote",        # 报价
    "product_qa",   # 产品咨询
    "contract",     # 合同
    "follow_up",    # 客户跟进
    "biz_analysis", # 经营分析
    "inventory",    # 库存
    "service_qa",   # 对外客服问答
    "small_talk",   # 闲聊
    "other",
)

# 质量档（这次任务结果如何·枚举）。
QUALITY: tuple[str, ...] = ("ok", "retry", "empty", "error", "blocked")

# 已知 agent 代号（其余 → "unknown"）。
_AGENTS: tuple[str, ...] = ("sales", "client", "cockpit", "orchestrator", "concierge")

# 信号里**唯一允许出现的键**（白名单·此外一律丢）。全是可枚举元数据，无原文无 PII。
_SAFE_KEYS: frozenset[str] = frozenset({
    "instance_id", "day", "intent", "agent", "tool", "quality",
    "latency_bucket", "error_code", "redline_blocks", "risk_blocks", "count",
})

# 防御性 PII 模式（值里出现任一 → 整条作废）。
_PII_RE = re.compile(
    r"(1[3-9]\d{9})"            # 手机号
    r"|(\d{17}[\dXx])"          # 身份证
    r"|([\w.+-]+@[\w-]+\.\w+)"  # 邮箱
    r"|(ou_[A-Za-z0-9]{6,})"    # 飞书 open_id 明文
)
_MAX_STR = 32   # 安全枚举值都很短；超长字符串视为可疑自由文本 → 作废


def enabled() -> bool:
    """匿名统计采集总开关（默认关 → 全模块 no-op·零变化）。"""
    return os.getenv("FF_DATA_FLYWHEEL", "1") == "1"   # 默认开（存量客户缺行也点亮）


def instance_id() -> str:
    """本实例标识（与 usage_tracker 同源·多实例上报时区分来源）。"""
    return os.getenv("INSTANCE_ID", "").strip() or "local"


def _latency_bucket(latency_ms: int | None) -> str:
    """延迟分档（不存精确值·避免指纹）：fast/normal/slow/unknown。"""
    if latency_ms is None:
        return "unknown"
    if latency_ms < 2000:
        return "fast"
    if latency_ms < 8000:
        return "normal"
    return "slow"


def _safe_token(v: Any, allow: tuple[str, ...] | None = None, default: str = "other") -> str:
    """把入参夹成安全短 token：在白名单里→原样；否则→default。无白名单时只做长度/字符净化。"""
    s = str(v or "").strip().lower()
    if allow is not None:
        return s if s in allow else default
    # 无枚举的字段（error_code）：只留短的字母数字下划线，截断，去掉一切自由文本风险
    s = re.sub(r"[^a-z0-9_]", "", s)[:24]
    return s or default


def build_signal(
    *,
    intent: str = "other",
    agent: str = "unknown",
    tool: str = "",
    quality: str = "ok",
    latency_ms: int | None = None,
    error_code: str = "",
    redline_blocks: int = 0,
    risk_blocks: int = 0,
    count: int = 1,
) -> dict[str, Any]:
    """构造一条信号——**只接受枚举/数值**，从源头杜绝原文/PII 进入。返回纯元数据 dict。"""
    return {
        "instance_id": instance_id(),
        "intent": _safe_token(intent, INTENT_CATEGORIES),
        "agent": _safe_token(agent, _AGENTS, default="unknown"),
        "tool": _safe_token(tool, default="") if tool else "",
        "quality": _safe_token(quality, QUALITY, default="ok"),
        "latency_bucket": _latency_bucket(latency_ms),
        "error_code": _safe_token(error_code, default="") if error_code else "",
        "redline_blocks": max(0, int(redline_blocks or 0)),
        "risk_blocks": max(0, int(risk_blocks or 0)),
        "count": max(1, int(count or 1)),
    }


def sanitize(signal: dict[str, Any]) -> dict[str, Any] | None:
    """防御性二次清洗（红线兜底）：只留白名单键；任一字符串值像 PII 或超长 → **整条作废**(None)。

    即便上游有 bug 误塞了原文/手机号/客户名，也绝不会回传出去。
    """
    if not isinstance(signal, dict):
        return None
    out: dict[str, Any] = {}
    for k, v in signal.items():
        if k not in _SAFE_KEYS:
            continue                      # 白名单外的键一律丢
        if isinstance(v, str):
            if len(v) > _MAX_STR or _PII_RE.search(v):
                return None               # 可疑值 → 整条作废，不冒险
        out[k] = v
    return out or None


# 采集缓冲（FF 开时·有界·满了丢最旧；P2 的 reporter 会 drain 它回传中央）。
_BUFFER: deque[dict[str, Any]] = deque(maxlen=5000)


def _synthetic_ctx() -> bool:
    """巡检测试企业的会话 → 匿名统计一条都不采（不进任何统计）。"""
    try:
        from poc_pharma.shared import synthetic
        return synthetic.current_is_synthetic()
    except Exception:  # noqa: BLE001
        return False


def record_signal(**fields: Any) -> None:
    """采集一条信号（FF 关→no-op）。构造→清洗→入缓冲。best-effort、绝不抛、绝不影响主流程。"""
    if not enabled() or _synthetic_ctx():
        return
    try:
        sig = sanitize(build_signal(**fields))
        if sig:
            _BUFFER.append(sig)
    except Exception:
        pass  # 信号采集是 best-effort，绝不影响对话


def drain(limit: int = 1000) -> list[dict[str, Any]]:
    """取出并清空缓冲里至多 limit 条（P2 reporter 回传中央后调用）。"""
    out: list[dict[str, Any]] = []
    for _ in range(min(limit, len(_BUFFER))):
        out.append(_BUFFER.popleft())
    return out


def buffered() -> int:
    """当前缓冲条数（监控用）。"""
    return len(_BUFFER)


# ── P2：工具→意图映射 + 采集包装 + 落库 + 聚合 ──
# 子串匹配工具名 → 意图大类（与实际工具名解耦·新增工具命中关键词即可·否则归 other）。
_INTENT_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("quote", "报价", "quotation", "combo", "组合"), "quote"),
    (("contract", "合同"), "contract"),
    (("talk_track", "话术", "product", "查产品", "query_product", "price", "查价",
      "ppt", "poster", "产品图", "image"), "product_qa"),
    (("follow", "跟进", "email", "邮件", "lead", "线索", "customer", "客户",
      "profile", "画像", "visit", "拜访"), "follow_up"),
    (("inventory", "库存"), "inventory"),
    (("sales", "经营", "analyze", "report", "报表", "advice", "建议", "standup", "晨会"),
     "biz_analysis"),
    (("service", "concierge", "客服", "brief"), "service_qa"),
)


def tool_intent(tool: str) -> str:
    """工具名 → 意图大类（子串规则·命不中→other）。route_to_* 等编排转发归 other。"""
    s = (tool or "").lower()
    for keys, intent in _INTENT_RULES:
        if any(k in s for k in keys):
            return intent
    return "other"


def record_tool_use(agent: str, tool: str, quality: str = "ok",
                    latency_ms: int | None = None) -> None:
    """采集一次工具使用信号（接进各 worker 的 run_tool·FF 关→no-op）。意图由工具名派生。

    route_to_* 编排转发不记（避免与被转发 worker 的真实工具重复计数）。
    """
    if not enabled():
        return
    if (tool or "").lower().startswith("route_to"):
        return
    record_signal(intent=tool_intent(tool), agent=agent, tool=tool,
                  quality=quality, latency_ms=latency_ms)


def record_tool_result(agent: str, tool: str, result: Any = None, *,
                       exc: BaseException | None = None,
                       latency_ms: int | None = None) -> None:
    """采集一次工具**执行结果**信号（质量+延迟）——取代"执行前记一笔 ok"的旧姿势。

    exc 非空或 result 带 error 键 → quality=error（failure_hotspots/进化建议的原料）；
    否则 ok。route_to_* 编排转发不记（避免与被转发 worker 重复计数）。FF 关→no-op。
    """
    _ok = exc is None and not (isinstance(result, dict) and result.get("error"))
    # 对话进度：该能力完成 / 失败（与各 run_tool 计时起点的 progress.tool_begin 配对·没人订阅=零开销·永不抛）
    try:
        from poc_pharma.shared import progress
        progress.tool_end(agent, tool, _ok)
    except Exception:  # noqa: BLE001
        pass
    # 团队动态旁路（FF_TEAM_FEED 自己把关·与匿名统计开关解耦）：办成值得说的事 →当事同事群里说一句 + 推老板通知。纯旁路，失
    # 败绝不影响采集与工具主流程。
    if not (tool or "").lower().startswith("route_to"):
        try:
            from poc_pharma.shared import team_feed
            team_feed.on_tool_done(agent, tool, ok=_ok)
        except Exception:  # noqa: BLE001
            pass
    if not (tool or "").lower().startswith("route_to"):
        stamp_activity(agent)   # goals：员工活跃戳（编排转发不算干活·与本函数口径一致）
    if not enabled():
        return
    if (tool or "").lower().startswith("route_to"):
        return
    if exc is not None:
        q, code = "error", type(exc).__name__
    elif isinstance(result, dict) and result.get("error"):
        q, code = "error", "tool_error"
    else:
        q, code = "ok", ""
    record_signal(intent=tool_intent(tool), agent=agent, tool=tool,
                  quality=q, latency_ms=latency_ms, error_code=code)


async def flush_to_db() -> int:
    """把本进程缓冲里的信号聚合后落 flywheel_signals（P2 的"上报"·单实例=同库）。

    本地先按维度聚合再 upsert（少打 DB）。best-effort、吞错、绝不影响主流程。返回落库的聚合行数。
    多实例阶段：这里改成 HTTP 签名 POST 到中央实例即可（drain 出的就是脱敏信号·可直接外发）。
    """
    if not enabled():
        return 0
    rows = drain(2000)
    if not rows:
        return 0
    agg: dict[tuple, dict[str, int]] = {}
    for s in rows:
        key = (s["instance_id"], s["intent"], s["agent"], s.get("tool", ""), s["quality"])
        a = agg.setdefault(key, {"count": 0, "redline": 0, "risk": 0})
        a["count"] += int(s.get("count", 1))
        a["redline"] += int(s.get("redline_blocks", 0))
        a["risk"] += int(s.get("risk_blocks", 0))
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            for (inst, intent, agent, tool, quality), a in agg.items():
                await conn.execute(
                    "INSERT INTO flywheel_signals(day, instance_id, intent, agent, tool, quality, "
                    "count, redline_blocks, risk_blocks) "
                    "VALUES (CURRENT_DATE, $1, $2, $3, $4, $5, $6, $7, $8) "
                    "ON CONFLICT (day, instance_id, intent, agent, tool, quality) DO UPDATE SET "
                    "count = flywheel_signals.count + EXCLUDED.count, "
                    "redline_blocks = flywheel_signals.redline_blocks + EXCLUDED.redline_blocks, "
                    "risk_blocks = flywheel_signals.risk_blocks + EXCLUDED.risk_blocks",
                    inst, intent, agent, tool, quality, a["count"], a["redline"], a["risk"])
    except Exception as exc:  # noqa: BLE001 - 信号落库失败绝不影响主流程
        print(f"[signals] flush 失败(忽略): {type(exc).__name__}")
        return 0
    return len(agg)


async def intent_distribution(days: int = 30) -> list[dict[str, Any]]:
    """近 days 天意图大类分布（匿名统计①：客户都在用 AI 干什么）。按量降序。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(
            "SELECT intent, SUM(count) c FROM flywheel_signals "
            "WHERE day >= CURRENT_DATE - $1::int GROUP BY intent ORDER BY c DESC", int(days))
    return [{"intent": r["intent"], "count": int(r["c"] or 0)} for r in rows]


async def failure_hotspots(days: int = 30) -> list[dict[str, Any]]:
    """近 days 天失败热点（匿名统计②：哪个 agent/工具老出问题→改进优先级）。质量非 ok 的聚合。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(
            "SELECT agent, tool, quality, SUM(count) c FROM flywheel_signals "
            "WHERE day >= CURRENT_DATE - $1::int AND quality <> 'ok' "
            "GROUP BY agent, tool, quality ORDER BY c DESC LIMIT 50", int(days))
    return [{"agent": r["agent"], "tool": r["tool"], "quality": r["quality"],
             "count": int(r["c"] or 0)} for r in rows]


async def quality_breakdown(days: int = 30) -> list[dict[str, Any]]:
    """近 days 天质量分布（ok/retry/empty/error/blocked 各多少）。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(
            "SELECT quality, SUM(count) c FROM flywheel_signals "
            "WHERE day >= CURRENT_DATE - $1::int GROUP BY quality ORDER BY c DESC", int(days))
    return [{"quality": r["quality"], "count": int(r["c"] or 0)} for r in rows]


# ── P3-B：脱敏样本通道（严格受控·只为人工评审失败案例）──
# 文本去标识：把客户原话里的 PII/价格抹成占位符。价格抹得狠(价格红线)，药品名保留(产品信息·非敏感)。
_REDACT: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"[\w.+-]+@[\w-]+\.\w+"), "[邮箱]"),
    (re.compile(r"ou_[A-Za-z0-9]{6,}"), "[ID]"),
    (re.compile(r"\d{17}[\dXx]"), "[身份证]"),
    (re.compile(r"1[3-9]\d{9}"), "[电话]"),
    (re.compile(r"0\d{2,3}-?\d{7,8}"), "[电话]"),              # 座机
    (re.compile(r"¥\s*\d[\d,]*(?:\.\d+)?"), "[金额]"),
    (re.compile(r"\d[\d,]*(?:\.\d+)?\s*(?:元|块|万元|万|RMB|人民币)"), "[金额]"),
    # 价格语境的数字（单价/进价/售价/报价/多少钱 附近）→ 抹掉（价格红线：绝不留价）
    (re.compile(r"(单价|进价|售价|报价|批发价|零售价|价格|多少钱|每盒|每瓶|每支)\s*[:：]?\s*\d[\d,]*(?:\.\d+)?"),
     r"\1[金额]"),
    (re.compile(r"\d{7,}"), "[数字]"),                          # 残留长数字串(卡号/单号等)
    # 客户/人名 主体（best-effort：X老板/X总/X经理 + XX药店/药房/医药/医院/诊所/公司/集团/连锁）
    (re.compile(r"[一-龥]{1,4}(?:老板|总|经理|主任|院长|药师)"), "[客户]"),
    (re.compile(r"[一-龥]{2,8}(?:大药房|药房|药店|医药|医院|诊所|公司|集团|连锁|门诊)"), "[客户]"),
)
_SAMPLE_QUALITIES = frozenset({"error", "empty", "blocked", "retry"})   # 只采"出问题"的
_MAX_SAMPLE = 180


def redact_text(raw: str) -> str:
    """文本去标识（P3-B 红线层）：抹手机/身份证/邮箱/open_id/各种价格金额/长数字/客户主体名。

    价格抹得狠(价格红线正交·绝不留价)；药品名/问题结构保留(产品信号·非 PII)。截断到 180 字。
    末了二次校验：若仍残留 PII 模式 → 返回 ""（宁可丢样本不冒险）。
    """
    s = str(raw or "").strip()
    if not s:
        return ""
    for pat, repl in _REDACT:
        s = pat.sub(repl, s)
    s = s[:_MAX_SAMPLE]
    if _PII_RE.search(s):     # 二次兜底：还像 PII → 整条作废
        return ""
    return s


# 样本缓冲（与信号缓冲分开·有界）。
_SAMPLE_BUFFER: deque[dict[str, Any]] = deque(maxlen=2000)


def record_sample(raw_text: str, *, intent: str = "other", agent: str = "unknown",
                  tool: str = "", quality: str = "error") -> None:
    """采集一条**失败案例**的脱敏样本供人工评审（FF 关→no-op）。只采 error/empty/blocked/retry。

    原文先过 redact_text 去标识；脱敏后为空（全是 PII 被抹光）则不存。best-effort、绝不抛。
    """
    if not enabled() or _synthetic_ctx():
        return
    try:
        q = _safe_token(quality, tuple(_SAMPLE_QUALITIES) + ("ok",), default="ok")
        if q not in _SAMPLE_QUALITIES:        # 成功的不采(省隐私)
            return
        red = redact_text(raw_text)
        if not red:
            return
        _SAMPLE_BUFFER.append({
            "instance_id": instance_id(),
            "intent": _safe_token(intent, INTENT_CATEGORIES),
            "agent": _safe_token(agent, _AGENTS, default="unknown"),
            "tool": _safe_token(tool, default="") if tool else "",
            "quality": q,
            "redacted_text": red,
        })
    except Exception:
        pass


async def flush_samples_to_db(limit: int = 500) -> int:
    """脱敏样本缓冲→flywheel_samples（每条一行·供人工评审）。best-effort·返回落库条数。"""
    if not enabled() or not _SAMPLE_BUFFER:
        return 0
    rows: list[dict[str, Any]] = []
    for _ in range(min(limit, len(_SAMPLE_BUFFER))):
        rows.append(_SAMPLE_BUFFER.popleft())
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            for s in rows:
                await conn.execute(
                    "INSERT INTO flywheel_samples(instance_id, intent, agent, tool, quality, redacted_text) "
                    "VALUES ($1,$2,$3,$4,$5,$6)",
                    s["instance_id"], s["intent"], s["agent"], s["tool"], s["quality"], s["redacted_text"])
    except Exception as exc:  # noqa: BLE001
        print(f"[signals] 样本 flush 失败(忽略): {type(exc).__name__}")
        return 0
    return len(rows)


async def list_samples(days: int = 30, only_unreviewed: bool = True,
                       limit: int = 100) -> list[dict[str, Any]]:
    """列脱敏样本供人工评审（匿名统计③·只 vendor 看）。默认只看未评审的、近 days 天、至多 limit 条。"""
    from poc_pharma.db import db_client
    cond = "WHERE created_at >= NOW() - ($1::int || ' days')::interval"
    if only_unreviewed:
        cond += " AND reviewed = FALSE"
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(
            f"SELECT id, day, intent, agent, tool, quality, redacted_text, reviewed, note "
            f"FROM flywheel_samples {cond} ORDER BY created_at DESC LIMIT {int(limit)}", int(days))
    return [dict(r) for r in rows]


async def mark_sample_reviewed(sample_id: int, note: str = "") -> bool:
    """标记某样本已评审 + 记一句改进备注（人工评审产出 → 改进 backlog 的最小形态）。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        r = await conn.execute(
            "UPDATE flywheel_samples SET reviewed = TRUE, note = $2 WHERE id = $1",
            int(sample_id), str(note or "")[:500])
    return r.endswith("1")


_STAMP_TASKS: set = set()   # 持引用防 GC


def stamp_activity(agent: str) -> None:
    """员工活跃戳（goals 续跑判空闲的唯一依据）。同步入口·fail-open 旁路。

    TTL=env GOALS_IDLE_MIN 分钟（默认 10）——原 3600 硬编码使 GOALS_IDLE_MIN成死配置、实际空闲窗恒 1 小时。"""
    try:
        import asyncio as _aio

        from poc_pharma.shared import team_feed as _tf

        try:
            ttl = max(60, int(os.getenv("GOALS_IDLE_MIN", "10")) * 60)
        except ValueError:
            ttl = 600

        async def _stamp() -> None:
            try:
                r = await _tf._get_redis()
                await r.set(f"agent:last_tool:{agent}", "1", ex=ttl)
            except Exception:  # noqa: BLE001
                pass
        t = _aio.get_running_loop().create_task(_stamp())
        _STAMP_TASKS.add(t)
        t.add_done_callback(_STAMP_TASKS.discard)
    except Exception:  # noqa: BLE001
        pass
