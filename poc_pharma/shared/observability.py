"""可观测性（第五章）：structlog 结构化日志 + trace_id 贯穿 + 决策留痕 + Sentry。

每个请求一个 trace_id（contextvars），中间件设一次，之后所有日志/决策事件自动带上——
日志聚合后按 trace_id 就能把一次请求的全链路串起来查。日志 JSON 化（LOG_JSON=1）便于采集；
Sentry 仅在 SENTRY_DSN 配了才启（懒导入，没装 sentry-sdk 也不报错）。

注意：不强改满屏 print()（成本高、且 stdout 本就被采集）；新增结构化通道 + 关键决策留痕。
"""

from __future__ import annotations

import logging
import os
import uuid
from typing import Any

import structlog
from starlette.requests import Request  # /metrics 端点签名解析需在模块全局（future annotations）


def setup_logging() -> None:
    """进程启动调一次：配置 structlog（JSON / 开发态彩色）。"""
    json_logs = os.getenv("LOG_JSON", "1") != "0"
    renderer = structlog.processors.JSONRenderer() if json_logs else structlog.dev.ConsoleRenderer()
    level = getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO)
    from poc_pharma.shared.log_sanitize import mask_pii_processor  # 懒导入避免环
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,   # 把 bind 的 trace_id 等并进每条日志
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.format_exc_info,
            mask_pii_processor,                        # PIPL 日志脱敏(手机/身份证/邮箱掩码)
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str = "pharma") -> Any:
    return structlog.get_logger(name)


# ---------- trace_id（每请求一条链路） ----------

def new_trace_id() -> str:
    return uuid.uuid4().hex[:16]


def bind_trace_id(trace_id: str) -> None:
    structlog.contextvars.bind_contextvars(trace_id=trace_id)


def clear_trace() -> None:
    structlog.contextvars.clear_contextvars()


def current_trace_id() -> str:
    return structlog.contextvars.get_contextvars().get("trace_id", "")


# ---------- 决策留痕 ----------

_decision_log = get_logger("decision")

# 留痕双写 Postgres audit_log——原来只进 structlog→stdout，容器 force-recreate 即蒸发，风控命中/审批/预算熔断全部不可追
# 溯。落库后随每日 pg_dump 备份。fire-and-forget + 全程吞错（留痕绝不反噬主流程）；conftest 置 AUDIT_DB=0 密闭单测。
_AUDIT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS audit_log (
    audit_id  SERIAL PRIMARY KEY,
    ts        TIMESTAMPTZ DEFAULT NOW(),
    trace_id  VARCHAR(40) DEFAULT '',
    event     VARCHAR(60) NOT NULL,
    fields    JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_audit_log_ts ON audit_log(ts);
CREATE INDEX IF NOT EXISTS idx_audit_log_event ON audit_log(event);
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS chain_hash VARCHAR(64) NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS audit_chain_head (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    last_hash  VARCHAR(64) NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ DEFAULT NOW()
);
INSERT INTO audit_chain_head(id, last_hash) VALUES (1, '') ON CONFLICT DO NOTHING;
"""
_audit_schema_ready = False
_audit_tasks: set[Any] = set()  # fire-and-forget 引用防 GC


async def _persist_decision(event: str, trace_id: str, fields: dict[str, Any]) -> bool:
    """落 audit_log。返回是否真落库了——后台任务路径不看返回值；log_decision_durable 靠它说真话。"""
    global _audit_schema_ready
    try:
        import json

        from poc_pharma.db.db_client import get_connection

        if not _audit_schema_ready:
            async with get_connection() as conn:
                await conn.execute(_AUDIT_SCHEMA_SQL)
                # 机会式保留清理：超 365 天的旧留痕随建表顺手清（无独立 cron 依赖）
                await conn.execute("DELETE FROM audit_log WHERE ts < NOW() - INTERVAL '365 days'")
            _audit_schema_ready = True
        fjson = json.dumps(fields, ensure_ascii=False, default=str)
        async with get_connection() as conn:
            # 哈希链存证（借鉴①·防篡改）：本条哈希 = sha256(上条哈希|id|ts|trace|event|字段)。FOR UPDATE 串行化多进程并发写；任何环
            # 节失败 → 回退普通写入（留痕可用性优先，未串链的行 verify 时如实计数=降级可见）。改任何历史行/删中间行 → 下一环断链可
            # 查。
            try:
                async with conn.transaction():
                    head = await conn.fetchrow(
                        "SELECT last_hash FROM audit_chain_head WHERE id=1 FOR UPDATE")
                    prev = (head["last_hash"] if head else "") or ""
                    row = await conn.fetchrow(
                        "INSERT INTO audit_log(trace_id, event, fields) VALUES($1,$2,$3::jsonb) "
                        "RETURNING audit_id, ts, fields::text AS fjson",
                        trace_id[:40], event[:60], fjson,
                    )
                    link = chain_link(prev, row["audit_id"], row["ts"], trace_id[:40],
                                      event[:60], row["fjson"])
                    await conn.execute(
                        "UPDATE audit_log SET chain_hash=$1 WHERE audit_id=$2", link, row["audit_id"])
                    await conn.execute(
                        "UPDATE audit_chain_head SET last_hash=$1, updated_at=NOW() WHERE id=1", link)
            except Exception:  # noqa: BLE001 - 链路故障（如迁移未跑/锁超时）→ 无链普通写入
                await conn.execute(
                    "INSERT INTO audit_log(trace_id, event, fields) VALUES($1,$2,$3::jsonb)",
                    trace_id[:40], event[:60], fjson,
                )
        return True
    except Exception:  # noqa: BLE001 - DB 不可用时只剩 stdout 这路，绝不抛
        return False


def chain_link(prev: str, audit_id: int, ts: Any, trace_id: str, event: str, fjson: str) -> str:
    """一环的哈希：材料用库端归一化后的字段文本(fields::text)——verify 重读同一渲染，绝无假断链。"""
    import hashlib
    mat = f"{prev}|{audit_id}|{ts.isoformat() if hasattr(ts, 'isoformat') else ts}|{trace_id}|{event}|{fjson}"
    return hashlib.sha256(mat.encode("utf-8")).hexdigest()


def check_links(rows: list[dict[str, Any]], head_hash: str | None = None) -> dict[str, Any]:
    """纯函数验链（可单测）：rows 按 audit_id 升序，逐环重算比对。

    - 未串链的行(chain_hash 空=历史遗留/降级写入) → 跳过并计数 unchained；
    - 首条串链行无上文可证（365 天保留清理会滚掉最老前缀·设计如此），从它往后逐环验；
    - head_hash 给了 → 末环还须与链头一致（防「悄悄砍掉最新几条」）。
    """
    prev: str | None = None
    checked = unchained = 0
    broken: list[int] = []
    last = ""
    for r in rows:
        ch = (r.get("chain_hash") or "").strip()
        if not ch:
            unchained += 1
            continue
        if prev is not None:
            want = chain_link(prev, r["audit_id"], r["ts"], r.get("trace_id") or "",
                              r["event"], r["fjson"])
            if want != ch:
                broken.append(int(r["audit_id"]))
        prev = ch
        last = ch
        checked += 1
    # 链头比对：窗口里一条串链行都没有 → 无从比（不误报）；有 → 末环必须等于链头
    # （防「悄悄砍掉最新几条」——砍尾后末环≠链头立刻现形）。
    head_ok = head_hash is None or checked == 0 or last == head_hash
    return {"ok": not broken and head_ok, "checked": checked, "unchained": unchained,
            "broken": broken[:5], "head_match": head_ok}


async def verify_chain(limit: int = 5000) -> dict[str, Any]:
    """审计链体检：重算最近 limit 条的链环 + 对链头。断链=有人改过历史留痕。"""
    from poc_pharma.db.db_client import get_connection
    async with get_connection() as conn:
        rows = await conn.fetch(
            "SELECT audit_id, ts, trace_id, event, chain_hash, fields::text AS fjson "
            "FROM audit_log ORDER BY audit_id DESC LIMIT $1", int(limit))
        head = await conn.fetchrow("SELECT last_hash FROM audit_chain_head WHERE id=1")
    rows = [dict(r) for r in reversed(rows)]
    # 只验窗口内：窗口首条的上一环在窗口外 → 从窗口首条起验（与保留清理语义一致）。
    # 链头行整个没了（被删=可疑）→ 传空串：只要窗口有串链行就必然对不上 → 现形。
    return check_links(rows, head["last_hash"] if head else "")


# Argus「受管制品价格被拦下」要说清「哪个渠道、哪个同事、几次」：价格红线文件（rx_filter）一行不改，在留痕这一侧（调用
# 方之外的公共咽喉）只对这一个事件补三个元数据字段——同事代号、渠道、企业号。不记价格、不记原文。
_WHERE_EVENTS = frozenset({"rx_price_filtered"})


def channel_of(chat_id: str) -> str:
    """会话号 → 渠道代号（纯函数）：dash: 网页/桌面；wecom: 企业微信；whatsapp-/messenger-/instagram-/telegram- 海外通道；
    kefu/web 访客 对外客服；oc_/ou_/飞书 其余 → feishu；认不出 → other。"""
    c = str(chat_id or "")
    if c.startswith("dash:"):
        return "web"
    if c.startswith(("wecom:", "wecom-")):
        return "wecom"
    # 钉钉 / LINE / Zalo / Slack / Teams 一并认（名单唯一一份在 im_channels）
    from poc_pharma.shared.im_channels import head_of
    if head_of(c):
        return head_of(c)
    if c.startswith("email:"):
        return "email"
    if c.startswith(("kefu", "web-", "visitor", "public", "pub:")):   # Ann 公网会话号 pub:… = 网页客服
        return "kefu"
    if c.startswith(("oc_", "ou_")):
        return "feishu"
    return "other"


def _add_where(fields: dict[str, Any]) -> None:
    try:
        from poc_pharma.shared.operator_context import get_agent
        fields.setdefault("agent", (get_agent() or "")[:32])
    except Exception:
        pass
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        cid = str(current_chat_id.get() or "")
        fields.setdefault("channel", channel_of(cid))
        from poc_pharma.shared import tenant
        e = tenant.eid_from_chat_id(cid)
        if e is None and tenant.is_multi_tenant_sync() and fields.get("channel") in ("kefu", "feishu", "wecom",
                                                                                     "whatsapp", "messenger",
                                                                                     "instagram", "telegram"):
            e = tenant.home_eid_sync()   # 中央的公网客服 / 全局渠道是中央自家企业的
        if e is not None:
            fields.setdefault("eid", str(int(e)))
    except Exception:
        pass


def log_decision(event: str, **fields: Any) -> None:
    """全量决策留痕：结构化事件 + 自动带当前 trace_id；同时落 Postgres audit_log（耐久）。

    关键决策点调它（风控拦截/LLM 降级/路由选择…），聚合后按 trace_id 可串起一次请求的全部判断。
    """
    # 集中归因——把当前发起人 open_id 并进每条留痕（仅「谁」这个元数据，绝不碰聊天内容），员工监控板据此按人聚合。空
    # operator（定时任务/晨会/无 sender）不加 → 正交不影响系统级事件。
    if "operator" not in fields:
        try:
            from poc_pharma.shared.operator_context import get_operator
            op = get_operator()
            if op:
                fields["operator"] = op
        except Exception:
            pass
    if event in _WHERE_EVENTS:
        _add_where(fields)
    try:
        _decision_log.info(event, **fields)
    except Exception:
        pass  # 留痕绝不影响主流程
    if os.environ.get("AUDIT_DB", "1") == "0":
        return
    try:
        import asyncio

        task = asyncio.get_running_loop().create_task(
            _persist_decision(event, current_trace_id(), dict(fields))
        )
        _audit_tasks.add(task)
        task.add_done_callback(_audit_tasks.discard)
    except RuntimeError:
        pass  # 无事件循环（同步 CLI 上下文）→ 只走 stdout
    except Exception:  # noqa: BLE001
        pass


async def log_decision_durable(event: str, **fields: Any) -> bool:
    """log_decision 的耐久版：**等 audit_log INSERT 真落库**才返回 True。

    后台任务版适合"尽力留痕"；AUDIT_DB=0（没配耐久库）如实返回 False——stdout 不算耐久留存。绝不抛。
    """
    if "operator" not in fields:
        try:
            from poc_pharma.shared.operator_context import get_operator
            op = get_operator()
            if op:
                fields["operator"] = op
        except Exception:  # noqa: BLE001
            pass
    try:
        _decision_log.info(event, **fields)
    except Exception:  # noqa: BLE001
        pass
    if os.environ.get("AUDIT_DB", "1") == "0":
        return False
    try:
        return await _persist_decision(event, current_trace_id(), dict(fields))
    except Exception:  # noqa: BLE001
        return False


# ---------- 服务质量（SLO）口径：一次提问只记一处·巡检流量不计 ----------网页/应用端一句话 = main 的
# /api/dashboard/ask(-multi) 一次 + main 转给同事的 /ask 一次 → 原来被记两次；ask-multi 拆成几件事还要多记几次。规矩：
# **最外层入口记一次**——main 转给同事的那一跳带下面这个头，同事那边把这条请求的 path 标签记成 `/ask#hop`（总量照记·按服
# 务求和不变，只是不再落进 SLO 认的路径）。飞书/企业微信等没有外层同步入口的路（main 后台转 /ask）不带头 = 仍在同事的
# /ask 记一次。头只在内部令牌守着的路径上认（外面带了也只会把自己的请求挪出统计，伤不到别人）。
SLO_HOP_HEADER = "x-qk-slo-hop"
# 巡检测试企业（shared/synthetic.py 唯一判据·按企业身份认，不按问句内容）的请求 → path 记成 `…#synthetic`
_SLO_EXCLUDE_ATTR = "qk_slo_exclude"


def slo_hop_headers() -> dict[str, str]:
    """main 把用户这一句转给同事时并进请求头：告诉下游「上游入口已经记过这次了」。"""
    return {SLO_HOP_HEADER: "1"}


def mark_slo_exclude(request: Any, reason: str) -> None:
    """把这条请求标成不进 SLO（reason 进 path 标签后缀）。绝不抛。"""
    try:
        if request is not None and reason:
            setattr(request.state, _SLO_EXCLUDE_ATTR, str(reason))
    except Exception:  # noqa: BLE001 - 监控标记绝不影响业务
        pass


async def mark_if_synthetic(request: Any, enterprise_id: Any) -> None:
    """请求者属于巡检测试企业 → 标成 synthetic（不进 SLO）。读不到名单 = 不标（照常计）。"""
    if request is None or enterprise_id is None:
        return
    try:
        from poc_pharma.shared import synthetic
        if int(enterprise_id) in await synthetic.eids():
            mark_slo_exclude(request, "synthetic")
    except Exception:  # noqa: BLE001
        pass


async def mark_if_selftest(request: Any) -> None:
    """认法与 S3 滥用计数同一个判断 `abuse_guard.selftest_request`（自带令牌头 = Redis 令牌 + 无转发头 + 内网对端），绝不看内
    容；没带这个头 → 直接返回（不碰 Redis·正常流量零开销）。公网来的伪造头过不了后两条，照常计。"""
    try:
        from poc_pharma.shared import abuse_guard
        if request is None or not request.headers.get(abuse_guard.SELFTEST_HEADER):
            return
        if await abuse_guard.selftest_request(request):
            mark_slo_exclude(request, "selftest")
    except Exception:  # noqa: BLE001 - 判不了 = 照常计
        pass


def metrics_path_label(request: Any, path: str) -> str:
    """指标里的 path 标签：上游已计的内部一跳 → `#hop`；巡检测试企业 → `#synthetic`；其余原样。"""
    try:
        from poc_pharma.shared.internal_auth import GUARDED_PREFIXES
        if path.startswith(GUARDED_PREFIXES) and request.headers.get(SLO_HOP_HEADER):
            return f"{path}#hop"
    except Exception:  # noqa: BLE001
        pass
    try:
        why = getattr(request.state, _SLO_EXCLUDE_ATTR, "")
    except Exception:  # noqa: BLE001
        why = ""
    return f"{path}#{why}" if why else path


# ---------- Sentry（异常追踪，可选） ----------

def install_observability(app: Any, service_name: str) -> None:
    """给 FastAPI app 装上：每请求 trace_id + 请求/延迟指标 + /metrics 端点。"""
    import time

    from starlette.responses import Response

    from poc_pharma.shared import metrics

    @app.middleware("http")
    async def _trace_and_metrics(request: Any, call_next: Any) -> Any:  # type: ignore[no-untyped-def]
        tid = request.headers.get("x-trace-id") or new_trace_id()
        clear_trace()
        bind_trace_id(tid)
        path = request.url.path
        try:   # 先在外层把 scope["state"] 建出来：端点里写的 SLO 排除标记（mark_slo_exclude）落在同一份字典
            _ = request.state
        except Exception:  # noqa: BLE001
            pass
        start = time.monotonic()
        status = 500
        try:
            resp = await call_next(request)
            status = resp.status_code
            resp.headers["X-Trace-Id"] = tid  # 回写，方便端到端追一条请求
            return resp
        except Exception as exc:
            # 巡检修复 Agent 第 2 层：没被路由接住的异常（=500）归一成签名计数后照原样抛出，
            # 行为零变化；签名只有类型+仓库帧+版本，绝不含消息/参数/请求内容。
            try:
                from poc_pharma.shared import error_signatures
                await error_signatures.record(exc, "http")
            except Exception:  # noqa: BLE001
                pass
            raise
        finally:
            dur = time.monotonic() - start
            # 放中间件里认，不靠各端点记得标
            await mark_if_selftest(request)
            try:
                label = metrics_path_label(request, path)   # SLO 一处计·巡检不计（见上方说明）
                metrics.REQUESTS.labels(service_name, label, request.method, str(status)).inc()
                metrics.LATENCY.labels(service_name, label).observe(dur)
            except Exception:
                pass

    @app.get("/metrics")
    async def _metrics_endpoint(request: Request) -> Any:
        # 上线收口：/metrics 只给内网 Prometheus 抓。经 cloudflared 隧道来的公网请求必带 cf-connecting-ip 头 → 拒绝（经营指标/
        # 成本数据不上公网）。
        if request.headers.get("cf-connecting-ip"):
            return Response(content="forbidden", status_code=403)
        data, ctype = metrics.render()
        return Response(content=data, media_type=ctype)


_sentry_ready = False


def init_sentry() -> bool:
    """SENTRY_DSN 配了才启（懒导入）。返回是否启用。"""
    global _sentry_ready
    dsn = os.getenv("SENTRY_DSN", "").strip()
    if not dsn:
        return False
    try:
        import sentry_sdk  # 懒导入：没装也不报错

        sentry_sdk.init(
            dsn=dsn,
            traces_sample_rate=float(os.getenv("SENTRY_TRACES", "0.0")),
            environment=os.getenv("APP_ENV", "prod"),
        )
        _sentry_ready = True
        return True
    except Exception as exc:
        print(f"[observability] Sentry 初始化失败: {exc!r}")
        return False
