"""业务流程引擎（借鉴④·SOP P1）——隐形流程管家。

设计：员工照常干活，引擎钩**本地库真实副作用**判定步骤完成（AI 自述不算数），自动推进；无本地凭据的步骤走人工确认（
Nova 带说明推进·留痕）。卡步=超 SLA 未动 →巡检点名。模板 = poc_pharma/flows/*.yaml（数据非代码·可随行业分身换）。

正交铁律：引擎不含任何价格逻辑（报价/协议走既有能力·价格红线不变）；多租户按
enterprise_id 隔离（单租户 NULL→COALESCE 0 零改动·同 customer_profiles 模式）；
留痕经 log_decision 全进审计链。资产归客户：流程实例数据永远在客户本地库。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from poc_pharma.db.db_client import get_connection

_FLOWS_DIR = Path(__file__).resolve().parents[1] / "flows"

_DDL = (
    "CREATE TABLE IF NOT EXISTS flow_instances (\n"
    "  flow_id       SERIAL PRIMARY KEY,\n"
    "  template_key  VARCHAR(40) NOT NULL,\n"
    "  subject       VARCHAR(120) NOT NULL,\n"        # 客户名等流程主体
    "  current_step  INTEGER NOT NULL DEFAULT 0,\n"
    "  status        VARCHAR(16) NOT NULL DEFAULT 'running',\n"   # running/done/cancelled
    "  started_by    VARCHAR(128) NOT NULL DEFAULT '',\n"
    "  enterprise_id BIGINT,\n"
    "  step_history  JSONB NOT NULL DEFAULT '[]'::jsonb,\n"
    "  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),\n"
    "  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),\n"
    "  stall_notified_at TIMESTAMPTZ\n"   # 停滞提醒水位（时间戳）
    ");"
)
_IDX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_flow_running ON flow_instances "
    "(COALESCE(enterprise_id, 0), template_key, subject) WHERE status = 'running'"
)
# 停滞提醒水位（全系统时间戳）：running 流程 N 天没动 → stall_watch 提醒老板一次；老库幂等补列（与 _DDL 双落）。
_ALTER_STALL = "ALTER TABLE flow_instances ADD COLUMN IF NOT EXISTS stall_notified_at TIMESTAMPTZ"


async def ensure_table(conn: Any) -> None:
    await conn.execute(_DDL)
    await conn.execute(_IDX)
    await conn.execute(_ALTER_STALL)


# ── 模板 ──

def load_template(key: str) -> dict[str, Any] | None:
    """读模板 YAML；不存在/不合法 → None（诚实报错在调用方话术）。"""
    import re as _re

    import yaml
    if not _re.fullmatch(r"[a-z0-9_]{1,40}", key or ""):   # 复核:LLM 入参·白名单防路径拼接
        return None
    p = _FLOWS_DIR / f"{key}.yaml"
    if not p.exists():
        return None
    try:
        t = yaml.safe_load(p.read_text(encoding="utf-8"))
        if not (isinstance(t, dict) and t.get("key") == key
                and isinstance(t.get("steps"), list) and t["steps"]):
            return None
        return t
    except Exception:  # noqa: BLE001
        return None


def list_templates() -> list[dict[str, Any]]:
    out = []
    for p in sorted(_FLOWS_DIR.glob("*.yaml")):
        t = load_template(p.stem)
        if t:
            out.append({"key": t["key"], "name": t.get("name", t["key"]), "steps": len(t["steps"])})
    return out


# ── 完成判定器：钩本地库真实副作用（绝不听 AI 自述）──

async def _chk_customer_profile(conn: Any, subject: str, eid: int | None) -> str | None:
    row = await conn.fetchrow(
        "SELECT updated_at FROM customer_profiles WHERE customer_name=$1 "
        "AND COALESCE(enterprise_id, 0)=COALESCE($2::bigint, 0)", subject, eid)
    return f"画像已建（{row['updated_at']:%m-%d}）" if row else None


async def _chk_customer_agreement(conn: Any, subject: str, eid: int | None) -> str | None:
    row = await conn.fetchrow(
        "SELECT a.created_at FROM customer_agreements a JOIN customers c "
        "ON a.customer_id=c.customer_id WHERE c.customer_name=$1 "
        "AND COALESCE(c.enterprise_id, 0)=COALESCE($2::bigint, 0) "
        "ORDER BY a.created_at DESC LIMIT 1", subject, eid)
    return f"协议已录（{row['created_at']:%m-%d}）" if row else None


async def _chk_first_order(conn: Any, subject: str, eid: int | None) -> str | None:
    row = await conn.fetchrow(
        "SELECT o.order_date FROM orders o JOIN customers c ON o.customer_id=c.customer_id "
        "WHERE c.customer_name=$1 AND COALESCE(c.enterprise_id, 0)=COALESCE($2::bigint, 0) "
        "ORDER BY o.order_date DESC LIMIT 1", subject, eid)
    return f"首单已落（{row['order_date']:%m-%d}）" if row else None


CHECKERS = {
    "customer_profile": _chk_customer_profile,
    "customer_agreement": _chk_customer_agreement,
    "first_order": _chk_first_order,
    # "manual" 不在此表：人工确认步只能经 manual_advance 带说明推进
}


# ── 实例操作 ──

def _log(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass




async def _mirror_state(subject: str, tpl: dict[str, Any], cur: int, status: str) -> None:
    """best-effort 飞书镜像（无凭据/失败静默·绝不阻断引擎）。
    复核:中央多租户栈跳过——镜像表无企业维度,A/B 同名客户会撞行互覆。"""
    import os
    if not os.getenv("FEISHU_APP_ID"):
        return
    try:
        from poc_pharma.shared import tenant
        if await tenant.is_multi_tenant():
            return
    except Exception:  # noqa: BLE001
        return
    try:
        from poc_pharma.feishu.flow_board import mirror_flow
        total = len(tpl["steps"]) or 1
        step_name = tpl["steps"][cur]["name"] if status == "running" and cur < total else ""
        zh = {"running": "进行中", "done": "已完成", "cancelled": "已取消"}.get(status, status)
        await mirror_flow(subject, tpl["name"], step_name, f"{min(cur, total)}/{total}", zh)
    except Exception:  # noqa: BLE001
        pass


async def create_flow(template_key: str, subject: str, operator: str = "",
                      eid: int | None = None) -> dict[str, Any]:
    subject = (subject or "").strip()
    tpl = load_template(template_key)
    # 模型没认出客户时会把占位「<UNKNOWN>」/「未命名客户」当客户名传进来——8-04 就这样建出一条永远停在第 1 步、每两周提醒老
    # 板一次的空流程。占位一律当没给，回头问清客户名。
    if subject.strip("<>").upper() in ("UNKNOWN", "NONE", "NULL", "N/A") or subject in ("未命名客户", "未知客户", "客户"):
        subject = ""
    if not subject or not tpl:
        return {"error": "流程模板不存在或客户名为空——请先问清楚是哪个客户（或项目名）再启动"}
    async with get_connection() as conn:
        await ensure_table(conn)
        dup = await conn.fetchrow(
            "SELECT flow_id, current_step FROM flow_instances WHERE template_key=$1 "
            "AND subject=$2 AND status='running' "
            "AND COALESCE(enterprise_id, 0)=COALESCE($3::bigint, 0)",
            template_key, subject, eid)
        if dup:
            return {"exists": True, "flow_id": dup["flow_id"],
                    "note": f"「{subject}」的{tpl['name']}流程已在进行中（第{dup['current_step'] + 1}步）"}
        row = await conn.fetchrow(
            "INSERT INTO flow_instances (template_key, subject, started_by, enterprise_id) "
            "VALUES ($1,$2,$3,$4) RETURNING flow_id", template_key, subject, operator, eid)
    _log("flow_started", template=template_key, subject=subject)
    await _mirror_state(subject, tpl, 0, "running")
    return {"flow_id": row["flow_id"], "template": tpl["name"], "subject": subject,
            "step": tpl["steps"][0]["name"], "hint": tpl["steps"][0].get("hint", "")}


async def _advance_one(conn: Any, flow: dict[str, Any], tpl: dict[str, Any]) -> list[str]:
    """对一个 running 实例做自动推进（连推：一步凭据齐了继续看下一步）。返回推进事件文本。"""
    import json
    events: list[str] = []
    orig_cur = int(flow["current_step"])
    cur = orig_cur
    # 复核:asyncpg 无 jsonb codec,step_history 是 str——必须先判类型再转 list(否则字符打散)
    hist = flow.get("step_history") or []
    if isinstance(hist, str):
        hist = json.loads(hist or "[]")
    hist = list(hist)
    while cur < len(tpl["steps"]):
        step = tpl["steps"][cur]
        checker = CHECKERS.get(str(step.get("check", "manual")))
        if checker is None:          # manual 步：自动推进到此为止
            break
        evidence = await checker(conn, flow["subject"], flow.get("enterprise_id"))
        if not evidence:
            break
        hist.append({"step": step["key"], "evidence": evidence, "by": "auto"})
        cur += 1
        events.append(f"「{flow['subject']}」{tpl['name']}：{step['name']} ✅（{evidence}）")
        _log("flow_advanced", template=tpl["key"], subject=flow["subject"], step=step["key"])
    if not events:
        return []          # 复核:没推进绝不 UPDATE——否则巡检天天把 idle 时钟归零,SLA 永不触发
    done = cur >= len(tpl["steps"])
    res = await conn.execute(
        "UPDATE flow_instances SET current_step=$1, step_history=$2::jsonb, "
        "status=$3, updated_at=now() WHERE flow_id=$4 AND current_step=$5",
        cur, json.dumps(hist, ensure_ascii=False), "done" if done else "running",
        flow["flow_id"], orig_cur)
    # 乐观守卫:巡检窗口内被人工推进 → 放弃本轮(绝不用旧值覆盖人工留痕·下轮重扫)
    if isinstance(res, str) and res.split()[-1] == "0":
        return []
    if done:
        events.append(f"🎉「{flow['subject']}」{tpl['name']}流程全部走完")
        _log("flow_done", template=tpl["key"], subject=flow["subject"])
    return events


async def manual_advance(subject: str, note: str, operator: str = "",
                         eid: int | None = None) -> dict[str, Any]:
    """人工确认推进当前步（manual 步的唯一通路；auto 步也可人工带说明强推·全留痕）。"""
    import json
    subject = (subject or "").strip()
    note = (note or "").strip()
    if not subject or not note:
        return {"error": "要推进哪个客户的流程、完成依据是什么，都得说清楚（留痕用）"}
    async with get_connection() as conn:
        await ensure_table(conn)
        flow = await conn.fetchrow(
            "SELECT * FROM flow_instances WHERE subject=$1 AND status='running' "
            "AND COALESCE(enterprise_id, 0)=COALESCE($2::bigint, 0) "
            "ORDER BY flow_id DESC LIMIT 1", subject, eid)
        if not flow:
            return {"error": f"没有找到「{subject}」正在进行的流程"}
        flow = dict(flow)
        tpl = load_template(flow["template_key"])
        if not tpl:
            return {"error": "流程模板缺失"}
        cur = int(flow["current_step"])
        step = tpl["steps"][cur]
        hist = flow.get("step_history") or []
        if isinstance(hist, str):
            hist = json.loads(hist or "[]")
        hist.append({"step": step["key"], "evidence": f"人工确认：{note[:200]}", "by": operator or "manual"})
        orig_cur = cur
        cur += 1
        done = cur >= len(tpl["steps"])
        res = await conn.execute(
            "UPDATE flow_instances SET current_step=$1, step_history=$2::jsonb, status=$3, "
            "updated_at=now() WHERE flow_id=$4 AND current_step=$5",
            cur, json.dumps(hist, ensure_ascii=False), "done" if done else "running",
            flow["flow_id"], orig_cur)
        if isinstance(res, str) and res.split()[-1] == "0":
            return {"error": "这条流程刚被同事推进过，请再问一下最新进度后重试"}
        _log("flow_manual_advance", template=flow["template_key"], subject=subject,
             step=step["key"])
        # 人工推完顺手看后面的 auto 步凭据是否已齐（连推），再重读落库终态取下一步
        flow.update(current_step=cur, step_history=hist)
        extra = [] if done else await _advance_one(conn, flow, tpl)
        fresh = await conn.fetchrow(
            "SELECT current_step, status FROM flow_instances WHERE flow_id=$1", flow["flow_id"])
    if fresh:
        await _mirror_state(subject, tpl, int(fresh["current_step"]), str(fresh["status"]))
    if not fresh or fresh["status"] == "done":
        nxt = "已全部完成 🎉"
    else:
        nxt = tpl["steps"][int(fresh["current_step"])]["name"]
    return {"ok": True, "step_done": step["name"], "advanced_more": extra, "next": nxt}


async def scan_and_advance(eid: int | None = None) -> dict[str, Any]:
    """巡检咽喉（挂定时）：所有 running 实例自动推进 + 找出卡步超 SLA 的。"""
    advanced: list[str] = []
    stuck: list[dict[str, Any]] = []
    async with get_connection() as conn:
        await ensure_table(conn)
        if eid is None:
            rows = await conn.fetch("SELECT * FROM flow_instances WHERE status='running'")
        else:
            rows = await conn.fetch(
                "SELECT * FROM flow_instances WHERE status='running' "
                "AND COALESCE(enterprise_id, 0)=COALESCE($1::bigint, 0)", eid)
        mirrors: list[tuple] = []
        for r in rows:
            flow = dict(r)
            tpl = load_template(flow["template_key"])
            if not tpl:
                continue
            ev = await _advance_one(conn, flow, tpl)
            advanced += ev
            fresh = await conn.fetchrow(
                "SELECT current_step, status, updated_at, "
                "EXTRACT(EPOCH FROM (now() - updated_at)) AS idle_s "
                "FROM flow_instances WHERE flow_id=$1", flow["flow_id"])
            if ev and fresh:
                mirrors.append((flow["subject"], tpl, int(fresh["current_step"]), str(fresh["status"])))
            if fresh and fresh["status"] == "running":
                step = tpl["steps"][int(fresh["current_step"])]
                sla = float(step.get("sla_days", 7) or 7)
                if float(fresh["idle_s"] or 0) > sla * 86400:
                    stuck.append({"subject": flow["subject"], "flow": tpl["name"],
                                  "step": step["name"], "role": step.get("role", ""),
                                  "idle_days": round(float(fresh["idle_s"]) / 86400, 1)})
    for m in mirrors:      # 复核:飞书镜像在连接释放后再发,不占连接池
        await _mirror_state(*m)
    if stuck:
        _log("flow_stuck", count=len(stuck))
    return {"advanced": advanced, "stuck": stuck}


async def flow_status(subject: str = "", eid: int | None = None,
                      limit: int = 20) -> list[dict[str, Any]]:
    """查流程状态（Nova 工具/Dashboard 共用）。subject 空=列最近的。"""
    async with get_connection() as conn:
        await ensure_table(conn)
        if subject.strip():
            rows = await conn.fetch(
                "SELECT * FROM flow_instances WHERE subject=$1 "
                "AND COALESCE(enterprise_id, 0)=COALESCE($2::bigint, 0) "
                "ORDER BY flow_id DESC LIMIT $3", subject.strip(), eid, int(limit))
        else:
            rows = await conn.fetch(
                "SELECT * FROM flow_instances WHERE "
                "COALESCE(enterprise_id, 0)=COALESCE($1::bigint, 0) "
                "ORDER BY updated_at DESC LIMIT $2", eid, int(limit))
    out = []
    for r in rows:
        tpl = load_template(r["template_key"]) or {"name": r["template_key"], "steps": []}
        cur = int(r["current_step"])
        total = len(tpl["steps"]) or 1
        # 时间戳：原字段一个不动，只追加「几天没动」（running 才叫停滞；今天动过=空串）
        idle_days = _idle_days(r["updated_at"])
        running = r["status"] == "running"
        out.append({
            "flow_id": r["flow_id"], "flow": tpl["name"], "subject": r["subject"],
            "status": r["status"], "progress": f"{min(cur, total)}/{total}",
            "current_step": (tpl["steps"][cur]["name"] if running and cur < total else ""),
            "updated_at": str(r["updated_at"])[:16],
            "idle_days": idle_days,
            "idle_text": (f"已停滞 {idle_days} 天" if running and idle_days else ""),
        })
    return out


def _idle_days(ts: Any) -> int:
    """updated_at 距今几天（统一走 shared/clock·任何异常 → 0，绝不让查进度因它炸）。"""
    try:
        from poc_pharma.shared.clock import days_ago
        return int(days_ago(ts) or 0)
    except Exception:  # noqa: BLE001
        return 0
