"""当前请求「是谁」——按我们自己的账号表（app_users）认真人身份。

用在「只给老板本人」的硬边界上（Esther 读走团队推给老板的消息、替老板转达团队/进群协调）。
**不依赖 FF_RBAC**：权限管控开不开，这几件事都只认老板本人——它们读的是老板的私人队列、
署的是老板的名，不是普通的工具权限。

身份来源（与 rbac.subject_key / user_profile 同口径，绝不调飞书通讯录）：
- 网页会话：web_uid（app_users.user_id）；
- 飞书：operator = open_id（app_users.feishu_open_id）；
- 企业微信：operator = ``wecom:<userid>``（app_users.wecom_userid·老库没这列就认不出）；
- 其它带冒号的通道身份（``whatsapp:<hash>`` 等未绑定访客）→ 认不出＝不是老板。部署时配好的老板身份（
``SECRETARY_OPERATOR[_<来源>]`` / ``SECRETARY_BOSS_OPEN_ID``，只有装机的人能写）**只在秘书对接请求里认**（会话号
``workbuddy-secretary…``，含 Esther 替它转达给同事的那一跳）——原来所有场景都认，存量客户 SECRETARY_OPERATOR 填的常是人
类秘书本人的飞书号，那个人在飞书里就成了老板。飞书里认老板只靠账号表（main 入口按事件自带的 union_id 换回账号表里那个
open_id）。

两种身份都没有＝系统调用（定时任务 / 长期目标续跑 / 没配身份的 WorkBuddy 桥），由调用方按场景决定。
查库失败一律当「认不出」（宁可不给老板专属的东西，也不放给别人）。
"""
from __future__ import annotations

import os
from typing import Any

SYSTEM = "system"
BOSS = "boss"
STAFF = "staff"

# 秘书对接会话号前缀（dashboard_api._secretary_chat_id：workbuddy-secretary:<来源>[:<发送人哈希>]）
BRIDGE_PREFIX = "workbuddy-secretary"


def bridge_source() -> str | None:
    """本轮是不是秘书对接请求：是 → 来源（老会话号没带来源 → ""）；不是 → None。
    认当前会话号（service_base /ask 入口登记）：``workbuddy-secretary[:<来源>[:<发送人>]]``，以及 Esther 替它转达给
    同事的 ``relay:workbuddy-secretary:…``。会话号只由秘书对接端点签出（飞书/网页/企业微信/海外通道各有自己的形状）。"""
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        cid = str(current_chat_id.get() or "")
    except Exception:  # noqa: BLE001
        return None
    if cid.startswith("relay:"):
        cid = cid[len("relay:"):]
    if cid == BRIDGE_PREFIX:
        return ""
    if not cid.startswith(BRIDGE_PREFIX + ":"):
        return None
    return cid.split(":")[1]


def bridge_boss_ids() -> set[str]:
    """装机配的老板身份——秘书对接请求里才有值（与对接端点同口径：先 ``SECRETARY_OPERATOR_<来源>``，
    再 ``SECRETARY_OPERATOR``、``SECRETARY_BOSS_OPEN_ID``）；其余场景一律空集。"""
    src = bridge_source()
    if src is None:
        return set()
    names = ["SECRETARY_OPERATOR", "SECRETARY_BOSS_OPEN_ID"]
    if src:
        names.insert(0, f"SECRETARY_OPERATOR_{src.upper().replace('-', '_')}")
    out: set[str] = set()
    for k in names:
        v = (os.getenv(k) or "").strip()
        if v and ":" not in v:
            out.add(v)
    return out


def _boss_env_ids() -> set[str]:
    return bridge_boss_ids()


def _ids() -> tuple[str, str]:
    from poc_pharma.shared.operator_context import get_operator, get_web_uid
    return (get_operator() or "").strip(), (get_web_uid() or "").strip()


async def resolve_actor(operator: str | None = None, web_uid: str | None = None) -> dict[str, Any] | None:
    """在职账号行 {user_id, role, enterprise_id, name}；认不出 / 不在职 / 查库失败 → None。

    不传参数＝取当前请求上下文（operator_context）。网页身份优先（服务端从登录会话派生、不可伪造）。"""
    if operator is None and web_uid is None:
        operator, web_uid = _ids()
    op, wid = (operator or "").strip(), (web_uid or "").strip()
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            row = None
            sel = ("SELECT user_id, role, enterprise_id, COALESCE(NULLIF(display_name,''), name) AS name "
                   "FROM app_users WHERE {w} AND status='active' LIMIT 1")
            sel_plain = "SELECT user_id, role, enterprise_id, name FROM app_users WHERE {w} AND status='active' LIMIT 1"

            async def _one(where: str, arg: Any) -> Any:
                try:
                    return await conn.fetchrow(sel.format(w=where), arg)
                except Exception:  # noqa: BLE001 - 老库没有 display_name 列 → 退回只取 name
                    return await conn.fetchrow(sel_plain.format(w=where), arg)

            if wid.isdigit():
                row = await _one("user_id=$1", int(wid))
            if row is None and op:
                if op.startswith("wecom:"):
                    uid = op.split(":", 1)[1]
                    if uid:
                        try:
                            row = await _one("wecom_userid=$1", uid)
                        except Exception:  # noqa: BLE001 - 老库没有 wecom_userid 列
                            row = None
                elif ":" not in op:
                    row = await _one("feishu_open_id=$1", op)
    except Exception:  # noqa: BLE001
        return None
    if row is None:
        return None
    return {"user_id": row["user_id"], "role": str(row["role"] or "default"),
            "enterprise_id": row["enterprise_id"], "name": str(row["name"] or "")}


async def caller() -> tuple[str, dict[str, Any] | None]:
    """(身份种类, 账号行)。种类：system=没有任何身份 / boss=老板本人 / staff=其他所有人（含认不出的）。"""
    op, wid = _ids()
    if not op and not wid:
        return SYSTEM, None
    actor = await resolve_actor(op, wid)
    if actor is not None:
        return (BOSS if actor["role"] == "boss" else STAFF), actor
    if op and ":" not in op and op in _boss_env_ids():
        return BOSS, None   # 秘书对接请求里装机配好的老板身份（库里还没这一行·如老板没在网页注册）
    return STAFF, None


async def is_boss() -> bool:
    kind, _ = await caller()
    return kind == BOSS
