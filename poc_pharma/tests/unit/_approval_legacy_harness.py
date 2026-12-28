"""审批「零变化」对拍用的固定剧本（组织架构）。

同一个剧本先在改前的代码（主线 cab2aaf5）上跑一遍，结果存成 `_approval_legacy_golden.json`；
`test_approval_chain_1112` 在新代码上「组织表全空」与「组织表有数据但 FF_ORG_POLICY=0」两种情况各跑一遍，逐字段比对。

比的东西：建单的每一句 SQL 与参数 + 老板收到的新单通知；老板列表 / 详情 / 批 / 驳的返回与 SQL；
非老板进审批接口的拒绝（状态码 + 原话）；飞书 / 企业微信文字「批准 N」的回话与是否真去批。
（列表那句 SELECT 新代码多取了三列，只比返回、不比 SQL 原文。）只用公开函数，新旧代码都能跑。
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
from datetime import UTC, datetime
from typing import Any

BOSS = {"user_id": 7, "account": "13900000007", "role": "boss", "enterprise_id": 1, "name": "老王"}
STAFF = {"user_id": 9, "account": "13900000009", "role": "manager", "enterprise_id": 1, "name": "张敏"}
DT = datetime(2026, 11, 12, 9, 0, tzinfo=UTC)
DT2 = datetime(2026, 11, 12, 10, 0, tzinfo=UTC)
ROW = {"ticket_id": 41, "chat_id": "dash:1:3:c", "agent": "sales", "task_text": "给华康连锁返点 8 个点",
       "reason": "返点须经老板审批", "status": "PENDING", "requester": "", "decided_by": "", "comment": "",
       "created_at": DT, "decided_at": None, "reminded_at": None, "enterprise_id": 1, "requester_uid": 3,
       "payload": None, "is_test": False}


class RecConn:
    def __init__(self, log: list) -> None:
        self.log = log

    def transaction(self) -> Any:
        return contextlib.nullcontext()

    async def execute(self, sql: str, *a: Any) -> str:
        self.log.append(["execute", sql, list(a)])
        return "OK"

    async def fetchval(self, sql: str, *a: Any) -> Any:
        self.log.append(["fetchval", sql, list(a)])
        if "INSERT INTO approval_requests" in sql:
            return 41
        return None

    async def fetchrow(self, sql: str, *a: Any) -> Any:
        self.log.append(["fetchrow", sql, list(a)])
        if "SELECT agent FROM approval_requests" in sql:
            return {"agent": "sales"}
        if sql.startswith("SELECT * FROM approval_requests WHERE ticket_id"):
            return dict(ROW)
        if sql.startswith("UPDATE approval_requests SET status=$2"):
            return {**ROW, "status": a[1], "decided_by": a[2], "comment": a[3], "decided_at": DT2}
        return None

    async def fetch(self, sql: str, *a: Any) -> list:
        self.log.append(["fetch", sql, list(a)])
        if "FROM approval_requests" in sql and "payload->>" not in sql:
            return [dict(ROW)]
        return []


def _jsonable(x: Any) -> Any:
    return json.loads(json.dumps(x, ensure_ascii=False, default=str))


async def _deny(dep: Any, user: dict) -> Any:
    from fastapi import HTTPException
    try:
        await dep(user=user)
        return "allowed"
    except HTTPException as e:
        return [e.status_code, e.detail]


def _dep_of(fn: Any) -> Any:
    return inspect.signature(fn).parameters["user"].default.dependency


def _inner_of(guarded: Any) -> Any:
    """stepup.guarded 包出来的依赖 → 里面那层角色门（再验身之前先判角色）。"""
    return inspect.signature(guarded).parameters["user"].default.dependency


async def run(mp: Any) -> dict:
    """mp = pytest 的 monkeypatch。返回可存 JSON 的结果。"""
    from poc_pharma import dashboard_api as d
    from poc_pharma import main as m
    from poc_pharma.db import db_client
    from poc_pharma.shared import approval_gate as ag
    from poc_pharma.shared import ops_notify, rbac, tenant
    from poc_pharma.wecom import client as wc
    from poc_pharma.wecom import service as ws

    log: list = []

    @contextlib.asynccontextmanager
    async def _conn(dsn: Any = None) -> Any:
        yield RecConn(log)

    oncall: list = []
    notified: list = []
    sent: list = []

    async def _eid(**k: Any) -> int:
        return 1

    async def _false() -> bool:
        return False

    async def _noop(*a: Any, **k: Any) -> None:
        return None

    async def _oncall(text: str, eid: Any = None, **k: Any) -> bool:
        oncall.append([text, eid])
        return True

    async def _hint(*a: Any, **k: Any) -> str:
        return ""

    async def _notify(row: dict, **k: Any) -> bool:
        notified.append({"ticket": row.get("ticket_id"), "status": row.get("status"), "approved": k.get("approved"),
                         "by": k.get("by"), "by_uid": k.get("by_uid")})
        return True

    async def _send(_client: Any, chat: str, text: str) -> bool:
        sent.append(["feishu", chat, text])
        return True

    async def _wsend(userid: str, text: str) -> bool:
        sent.append(["wecom", userid, text])
        return True

    async def _acct(userid: str) -> dict:
        if userid == "boss1":
            return {"user_id": 7, "name": "老王", "role": "boss", "status": "active", "enterprise_id": 1}
        return {"user_id": 9, "name": "张敏", "role": "manager", "status": "active", "enterprise_id": 1}

    mp.setattr(ag, "get_connection", _conn)
    mp.setattr(db_client, "get_connection", _conn)
    mp.setattr(tenant, "current_eid", _eid)
    mp.setattr(tenant, "is_multi_tenant", _false)
    mp.setattr(ag, "_bump_rev", _noop)
    mp.setattr(ag, "_schema_ready", True)
    mp.setattr(ag, "decide_hint", _hint)
    mp.setattr(ag, "notify_requester", _notify)
    mp.setattr(ops_notify, "notify_oncall", _oncall)
    mp.setattr(m, "_send_reply", _send)
    mp.setattr(rbac, "role_of", lambda oid: "boss" if oid == "ou_boss" else ("manager" if oid else ""))
    mp.setattr(rbac, "name_of", lambda oid: "老王" if oid == "ou_boss" else "张敏")
    mp.setattr(ws, "_account_of", _acct)
    mp.setattr(wc, "send_text", _wsend)

    out: dict = {}
    log.clear()
    t = await ag.submit("dash:1:3:c", "sales", "给华康连锁返点 8 个点", "返点须经老板审批", requester_uid=3)
    out["submit"] = {"ticket": t, "sql": list(log), "oncall": list(oncall)}

    out["list_all"] = await d.approvals_list(all=1, user=dict(BOSS))
    out["list_pending"] = await d.approvals_list(all=0, user=dict(BOSS))
    out["deny"] = {
        "list": await _deny(_dep_of(d.approvals_list), dict(STAFF)),
        "detail": await _deny(_dep_of(d.approval_detail), dict(STAFF)),
        "version": await _deny(_dep_of(d.approvals_version), dict(STAFF)),
        "decide": await _deny(_inner_of(_dep_of(d.approvals_decide)), dict(STAFF)),
    }
    log.clear()
    out["detail"] = {"res": await d.approval_detail(41, user=dict(BOSS)), "sql": list(log)}
    for act in ("approve", "reject"):
        log.clear()
        notified.clear()
        res = await d.approvals_decide(d.ApprovalDecideBody(ticket=41, action=act, comment="按规矩"), user=dict(BOSS))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        out[f"decide_{act}"] = {"res": res, "sql": list(log), "notified": list(notified)}
    for who in ("ou_staff", "ou_boss"):
        log.clear()
        sent.clear()
        notified.clear()
        await m._do_feishu_approval({"client": None}, "oc_1", who, True, 41, "")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        out[f"feishu_{who}"] = {"sent": list(sent), "sql": list(log), "notified": list(notified)}
    for who in ("staff1", "boss1"):
        log.clear()
        notified.clear()
        reply = await ws.do_approval(who, False, 41, "不行")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        out[f"wecom_{who}"] = {"reply": reply, "sql": list(log), "notified": list(notified)}
    return _jsonable(out)
