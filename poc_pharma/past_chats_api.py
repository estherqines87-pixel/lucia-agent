"""查以前的对话·内部接口（AI 同事 → main）。

同事的 `search_past_chats` / `recent_chats`（`shared/past_chats_tool.py`）把**本会话的 chat_id**交上来，这里：
1. 准入照抄 `sys_actions_api._internal_ok`（内部服务令牌 + 不带转发头 + 来源回环 / 私网·不过 → 403）；
2. 认人只认会话：严格形状 `dash:{企业}:{账号}:{会话}`（main 用登录会话拼出·AI 改不了），再按 `sys_actions_api._user_from_chat`
   从库里读出这个人（停用 / 企业对不上 → 人话拒绝）。飞书、企业微信等渠道 → 「这个渠道暂时查不了以前的对话」；
3. 范围、打分、清洗都在 `shared/past_chats`；每次调用留痕（谁、查询词的词数 / 字数 / 指纹、命中几个会话·不记查询词原文与内容）。
"""
from __future__ import annotations

import hashlib
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

from poc_pharma import sys_actions_api as _sa
from poc_pharma.shared import past_chats
from poc_pharma.shared.past_chats_tool import CHANNEL_MSG, HUB_CHAT_RE

router = APIRouter()
_FAIL = "以前的对话这会儿没查成，请稍后再试。"


class PastChatsBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    chat_id: str = ""
    op: str = ""                 # search | recent
    query: str = ""
    limit: Any = None
    count: Any = None
    before: str = ""


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass


def _hits(res: dict[str, Any]) -> int:
    return int(res.get("found") or res.get("count") or 0)


async def run(body: PastChatsBody) -> dict[str, Any]:
    """认人 → 查 → 留痕。永不抛（出错回人话）。"""
    m = HUB_CHAT_RE.match(body.chat_id or "")
    if not m:   # 不带会话号的老界面（会话号 main）也是本人登录的对话中枢：照查，只是 main 那个老桶本身不进结果
        return {"error": CHANNEL_MSG}
    try:
        user = await _sa._user_from_chat(body.chat_id)
    except ValueError as exc:
        return {"error": str(exc)}
    except Exception:  # noqa: BLE001
        return {"error": _FAIL}
    if int(user["enterprise_id"]) != int(m.group(1)) or int(user["user_id"]) != int(m.group(2)):
        return {"error": "没认出你的账号，请重新登录后再说。"}
    conv = m.group(3)
    who = {"uid": user["user_id"], "eid": user["enterprise_id"]}
    try:
        if body.op == "search":
            res = await past_chats.search(user, conv, body.chat_id, body.query, body.limit)
            # 留痕不记查询词原文（可能是客户名、手机号）——只记词数与指纹
            _q = str(body.query or "")
            _audit("past_chats_search", **who, q_words=len(_q.split()), q_chars=len(_q),
                   q_sig=hashlib.sha256(_q.encode("utf-8", "surrogatepass")).hexdigest()[:12], hits=_hits(res),
                   ok="error" not in res)
            return res
        if body.op == "recent":
            res = await past_chats.recent(user, conv, body.chat_id, body.count, body.before)
            _audit("past_chats_recent", **who, before=str(body.before or "")[:40], hits=_hits(res),
                   ok="error" not in res)
            return res
    except Exception as exc:  # noqa: BLE001 - 库抖动等：说人话，细节进留痕（不带内容）
        _audit("past_chats_error", **who, op=body.op, err=type(exc).__name__)
        return {"error": _FAIL}
    return {"error": "未知操作"}


@router.post("/api/internal/past-chats")
async def internal_past_chats(body: PastChatsBody, request: Request) -> dict[str, Any]:
    await _sa._internal_ok(request)
    return await run(body)
