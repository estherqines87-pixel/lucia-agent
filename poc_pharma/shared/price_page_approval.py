"""价格页改价走审批。

此前：经理跟 Iris 说改价 → 开审批单、老板批了才生效；经理在「价格管理」页面直接改 → 立刻生效、没人审。
现在两条路一个口径：老板直办照旧；其他角色在页面上的四种写操作（导入提交 / 撤销导入 / 改状态 / 结束活动价）
都变成一张审批单，老板批准后由本模块替经办人执行同一段写入逻辑，并把结果推到通知中心。

设计要点：
- 复用 approval_requests 表（新列 payload JSONB 存结构化请求），agent='price_page'；
  审批台/飞书「批准 N」/「驳回 N」全部照旧，决定后 approval_gate.decide 分派到 on_decided。
- 执行走 price_api 的 do_* 函数（与老板直办同一段代码·同一套价格红线/受管制判定），changed_by=经办人。
- 执行在后台任务里跑（老板点批准不等导入跑完），失败如实通知「执行失败·请在价格页重新提交」。
- 导入行数封顶（JSONB 里存整批预览行），超了让老板直接导。
- 执行留痕（审计 C/D）：payload 里写 exec_started_at / executed_at / exec_error。main 每 5 分钟巡一次「已批准但没执行」
  的单：没开始过 → 现在补跑；开始了没结束（进程重启打断）→不重跑（导入可能已写了一半），标记中断并通知经办人与老板去核
  对。命令行批复会等执行完再退出。
"""
from __future__ import annotations

import asyncio
import json
import secrets
from datetime import UTC
from typing import Any

AGENT = "price_page"
KINDS = ("import_commit", "import_undo", "status", "cancel_promo")
MAX_IMPORT_ROWS = 5000
_BG: set[asyncio.Task[Any]] = set()


def needs_approval(user: dict[str, Any]) -> bool:
    """老板直办；其他角色（经理）落审批单。"""
    return str(user.get("role") or "") != "boss"


def _who(user: dict[str, Any]) -> str:
    return str(user.get("account") or user.get("name") or "")[:120]


def _uid(user: dict[str, Any]) -> int | None:
    try:
        v = user.get("user_id")
        return int(v) if v not in (None, "", 0) else None
    except (TypeError, ValueError):
        return None


def pending_reply(ticket: int, *, chained: bool = False) -> dict[str, Any]:
    """chained（组织架构·措辞修正）：按上级逐级走的单审批人不一定是老板 →「审批通过后」；只老板批的单一字不变。"""
    return {"ok": True, "pending_approval": True, "ticket_id": int(ticket),
            "message": (f"已提交审批（单号 {int(ticket)}），审批通过后自动生效" if chained
                        else f"已提交审批（单号 {int(ticket)}），老板批准后自动生效")}


async def submit(user: dict[str, Any], kind: str, payload: dict[str, Any], summary: str,
                 reason: str = "经理在价格页改价", measure: dict[str, Any] | None = None) -> dict[str, Any]:
    """落单。chat_id 用 dash:{eid}:{uid}:price:{nonce}——企业章可从 chat_id 解析，nonce 让两次相同摘要不互相吞单。measure（组
    织架构）：这批改价能比的数；没有 → 调用与原来一字不差。"""
    if kind not in KINDS:
        raise ValueError(kind)
    from poc_pharma.shared import approval_gate
    from poc_pharma.shared.operator_context import current_operator, current_web_uid
    uid = _who(user)
    eid = user.get("enterprise_id")
    try:
        eid_i = int(eid) if eid is not None else 0
    except (TypeError, ValueError):
        eid_i = 0
    chat_id = f"dash:{eid_i}:{uid}:price:{secrets.token_hex(4)}"[:80]
    tok = current_operator.set(uid)
    # 提交人网页账号一并记下（submit 从本次请求的网页身份取）：列表按它认名字，不露手机号
    tok2 = current_web_uid.set(str(_uid(user) or ""))
    approval_gate._ROUTE_NOTE.set("")
    try:
        if measure is None:
            ticket = await approval_gate.submit(chat_id, AGENT, summary[:2000], reason,
                                                payload={"kind": kind, **payload})
        else:
            ticket = await approval_gate.submit(chat_id, AGENT, summary[:2000], reason,
                                                payload={"kind": kind, **payload}, measure=measure)
        chained = bool(approval_gate._ROUTE_NOTE.get())
    finally:
        current_web_uid.reset(tok2)
        current_operator.reset(tok)
    return pending_reply(ticket, chained=chained)


async def on_decided(row: dict[str, Any], *, approved: bool, by: str) -> None:
    """approval_gate.decide 分派进来：后台执行 + 通知，绝不阻塞老板的批复请求、绝不抛。"""
    t = asyncio.create_task(_run(dict(row), approved=approved, by=by))
    _BG.add(t)
    t.add_done_callback(_BG.discard)


def _payload(row: dict[str, Any]) -> dict[str, Any]:
    p = row.get("payload")
    if isinstance(p, (str, bytes)):
        try:
            p = json.loads(p)
        except Exception:  # noqa: BLE001
            p = None
    return dict(p) if isinstance(p, dict) else {}


async def apply(payload: dict[str, Any], *, who: str, eid: int | None) -> dict[str, Any]:
    """按单执行（与老板直办同一段 do_* 代码）。返回 {"summary": 人话}。"""
    from datetime import date

    from poc_pharma import price_api as api
    kind = str(payload.get("kind") or "")
    if kind == "import_commit":
        d_from = None
        if payload.get("effective_from"):
            d_from = date.fromisoformat(str(payload["effective_from"]))
        res = await api.do_import_commit(eid=eid, who=who, rows=list(payload.get("rows") or []),
                                         filename=str(payload.get("filename") or ""), default_from=d_from)
        return {"summary": f"导入「{payload.get('filename') or ''}」新增 {res.get('inserted_prices', 0)} 条价格、"
                           f"{res.get('inserted_products', 0)} 个产品（跳过 {len(res.get('skipped') or [])} 行）",
                **res}
    if kind == "import_undo":
        res = await api.do_import_undo(eid=eid, who=who, bid=int(payload.get("batch_id") or 0))
        return {"summary": f"撤销导入批次 #{res.get('batch_id')}（作废 {res.get('voided_prices', 0)} 条价格）", **res}
    if kind == "status":
        until = None
        if payload.get("until"):
            until = date.fromisoformat(str(payload["until"]))
        res = await api.do_set_status(eid=eid, who=who, pid=str(payload.get("product_id") or ""),
                                      status=str(payload.get("status") or ""), until=until)
        row = res.get("row") or {}
        lab = {"on_sale": "在售", "off_shelf": "临时下架", "discontinued": "停售"}.get(str(row.get("status") or ""), str(row.get("status") or ""))
        return {"summary": f"{row.get('product_name') or payload.get('product_id')} 已改为{lab}", **res}
    if kind == "cancel_promo":
        res = await api.do_cancel_promo(eid=eid, who=who, pid=str(payload.get("product_id") or ""))
        return {"summary": str(res.get("message") or "活动价已结束"), **res}
    raise ValueError(f"未知改价类型 {kind}")


async def _mark(ticket: int, **fields: Any) -> bool:
    """往审批单 payload 里并入执行状态。返回是否写进去了。"""
    if not ticket:
        return False
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            await conn.execute(
                "UPDATE approval_requests SET payload = COALESCE(payload, '{}'::jsonb) || $2::jsonb "
                "WHERE ticket_id=$1", ticket, json.dumps(fields, ensure_ascii=False, default=str))
        return True
    except Exception:  # noqa: BLE001
        return False


def _now() -> str:
    from datetime import datetime
    return datetime.now(UTC).isoformat(timespec="seconds")


async def _run(row: dict[str, Any], *, approved: bool, by: str) -> None:
    ticket = int(row.get("ticket_id") or 0)
    eid = row.get("enterprise_id")
    who = str(row.get("requester") or "") or "经理"
    task = str(row.get("task_text") or "")[:120]
    # 组织架构（措辞修正·3 遗留）：价格页的单按上级逐级走时，终审 / 驳回的可能是上级或代批人——照回执同一口径写「XX 已批准 /
    # XX 已驳回」「审批人备注」；老板批的一字不变（decide 返回的单上带 decided_by_approver）
    sup = bool(row.get("decided_by_approver"))
    if not approved:
        text = (f"⛔ 价格审批单 #{ticket} {by}已驳回：{task}" if sup
                else f"⛔ 价格审批单 #{ticket} 老板已驳回（签名：{by}）：{task}")
    else:
        # 上级 / 代批人按「改正常价幅度」额度批的导入单：执行前按此刻的价格重算（建单后出厂价 / 正常价可能变了·改完可能已低于
        # 出厂价＝价格红线只认老板本人）。算不出 → 这次不执行，改建一张只老板能批的单（同一份内容）。
        moved = await _recheck_or_escalate(row, ticket, eid, who)
        if moved:
            await _notify(moved, eid)
            return
        # 「开始执行」标记写不进去就不执行（审计附录：否则执行完也写不进「已执行」，补偿巡检会把同一批导入再跑一遍）
        if not await _mark(ticket, exec_started_at=_now()):
            await _notify(f"⚠ 价格审批单 #{ticket} 暂未执行：系统暂时记录不了执行状态，稍后会自动重试。", eid)
            return
        try:
            res = await apply(_payload(row), who=who, eid=eid)
            await _mark(ticket, executed_at=_now())
            text = (f"✅ 价格审批单 #{ticket} {by}已批准，已生效：{res.get('summary', task)}" if sup
                    else f"✅ 价格审批单 #{ticket} 老板已批准（签名：{by}），已生效：{res.get('summary', task)}")
        except Exception as exc:  # noqa: BLE001 执行失败如实说，别让单子「批了却没生效」无人知
            detail = getattr(exc, "detail", None) or str(exc) or type(exc).__name__
            await _mark(ticket, exec_error=str(detail)[:300])
            # 开头别用「审批单 #N 老板已批准」句式——通知中心会把它识别成「已批准」，轻提示只显示标题
            text = (f"⚠ 价格审批单 #{ticket} 执行失败：{str(detail)[:160]}。"
                    + (f"{by}已批准" if sup else f"老板已批准（签名：{by}）") + "，请在价格页重新提交一次。")
    comment = str(row.get("comment") or "").strip()
    if comment:
        text += f"（{'审批人' if sup else '老板'}备注：{comment[:120]}）"
    await _notify(text, eid)


async def _recheck_or_escalate(row: dict[str, Any], ticket: int, eid: Any, who: str) -> str:
    """返回 "" = 照常执行；否则 = 已改建只老板能批的单，返回要发的通知（并在原单记 exec_error·补偿巡检不再重跑）。"""
    p = _payload(row)
    if str(p.get("kind") or "") != "import_commit":
        return ""
    try:
        from poc_pharma import price_api as api
        from poc_pharma.shared import approval_gate
        if not await approval_gate.needs_price_recheck(ticket):
            return ""
        rows = list(p.get("rows") or [])
        if await api._import_measure(int(eid) if eid is not None else None, rows) is not None:
            return ""
        from poc_pharma.shared.org_policy import BOSS_ONLY_MEASURE
        base = {k: v for k, v in p.items() if k not in ("kind", "exec_started_at", "executed_at", "exec_error",
                                                        "resume_state", "resume_at", "resume_why")}
        user = {"account": who, "user_id": approval_gate.requester_uid_of(row), "enterprise_id": eid}
        res = await submit(user, "import_commit", base, str(row.get("task_text") or "")[:2000],
                           reason="改价条件有变，须经老板本人审批", measure=dict(BOSS_ONLY_MEASURE))
        nt = int(res.get("ticket_id") or 0)
    except Exception as exc:  # noqa: BLE001 - 复核本身出错：这次不执行（宁严），记下原因让人重提
        await _mark(ticket, exec_error=f"执行前复核失败（{type(exc).__name__}）")
        return f"⚠ 价格审批单 #{ticket} 暂未执行：执行前复核价格没成功，请在价格页重新提交一次。"
    await _mark(ticket, exec_error=f"价格条件有变，已转老板审批 #{nt}")
    return (f"⚠ 价格审批单 #{ticket} 这次没有执行：审批通过后价格条件有变（出厂价或正常价调整过），"
            f"这批改价已不在审批人能批的范围里，按规定须由老板本人审批；已重新提交审批单 #{nt}，老板批准后自动生效。")


async def _notify(text: str, eid: Any) -> None:
    try:
        from poc_pharma.shared.rx_scrub import scrub_text
        text = await scrub_text(text)
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        await notify_secretary(text, from_agent="价格管理", eid=eid)
    except Exception:  # noqa: BLE001
        pass


async def drain(timeout: float = 900.0) -> None:
    """等本进程里的执行任务跑完（命令行批复用：asyncio.run 一退出，后台任务就被取消）。"""
    if _BG:
        await asyncio.wait(list(_BG), timeout=timeout)


async def sweep_unexecuted(min_age_s: int = 180) -> int:
    """补偿：已批准但没执行完的价格页单。返回处理了几张。"""
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            rows = await conn.fetch(
                "SELECT ticket_id, agent, task_text, requester, enterprise_id, decided_by, comment, payload "
                "FROM approval_requests WHERE agent=$1 AND status='APPROVED' "
                "AND decided_at < NOW() - ($2 * interval '1 second') "
                "AND NOT (COALESCE(payload, '{}'::jsonb) ?| ARRAY['executed_at','exec_error']) "
                "ORDER BY ticket_id LIMIT 20", AGENT, int(min_age_s))
    except Exception:  # noqa: BLE001
        return 0
    n = 0
    for r in rows:
        row = dict(r)
        ticket = int(row["ticket_id"])
        if "exec_started_at" in _payload(row):
            await _mark(ticket, exec_error="执行中断")
            await _notify(f"⚠ 价格审批单 #{ticket} 执行中断（系统重启），可能只写入了一部分。"
                          f"请到价格页核对（导入单看「导入记录」，必要时撤销后重新提交）：{str(row.get('task_text') or '')[:80]}",
                          row.get("enterprise_id"))
        else:
            await _run(row, approved=True, by=str(row.get("decided_by") or "老板"))
        n += 1
    return n


async def sweep_loop(interval_s: int = 300) -> None:
    """审批补偿巡检（main 每 5 分钟一趟）：①价格页单（本模块）②普通对话单「批了却没人接着办」（主服务重启丢了进行中的续办 →
    approval_gate.sweep_unresumed 补续办一次）。

    ②一轮最多补 20 张、每张要等同事办完（最长约半小时），原来和①串在同一个循环里——②一跑起来，价格页的补偿要等它整轮跑
    完才轮得到（饿死）。现在②单独起一个任务跑，上一轮没跑完就不叠新一轮；①照常每 5 分钟一趟。"""
    await asyncio.sleep(60)
    resume_task: asyncio.Task[int] | None = None
    while True:
        try:
            await sweep_unexecuted()
        except Exception:  # noqa: BLE001
            pass
        if resume_task is None or resume_task.done():
            try:
                from poc_pharma.shared import approval_gate
                resume_task = asyncio.create_task(approval_gate.sweep_unresumed())
            except Exception:  # noqa: BLE001
                resume_task = None
        await asyncio.sleep(interval_s)
