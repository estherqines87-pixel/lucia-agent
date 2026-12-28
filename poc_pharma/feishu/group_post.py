"""以指定人设的飞书身份往群里/私信发卡片（小秘群内协作复用）。

晨会（standup._post_as）早就用这套：各 Agent 往群里发言不是因为"看见"了谁的群消息，而是**被后台调起来**用自己的飞书身
份发——所以不触发"bot 互相看见"的防风暴，却能让团队成员真的在群里冒泡。小秘的"群内协调"复用同一招：后台把活派给 Atlas→
Atlas 用自己身份在群里贴答案，群里看着就是 Atlas 在回小秘，但全程没有 bot 去读另一个 bot 的群消息。

价格红线正交：本模块只**搬运调用方传进来的安全文本**（和 `secretary_outbox.notify_secretary` 同契约）。
真正的处方药价格过滤在 worker 自己的 agent.py 出口（那里有 tool_results_text 结构化上下文，
`filter_rx_price` 靠 `compliance_note`/`is_prescription` 标记判定——成段人话里没这些标记，所以
**不能也不该**在这里假装再过滤一遍误伤 OTC）。relay_in_group 拿到的 reply 已是 worker 过滤后的。
可靠性：缺身份/发送失败 → 打日志、返回 False，绝不抛（协调失败顶多少贴一条，不阻断主流程）。
"""
from __future__ import annotations

import json
import os
from typing import Any

# 人设 → 飞书身份（env 变量名）。与 standup._IDENTITY_ENVS 同口径，多了小秘（secretary）。
_IDENTITY_ENVS: dict[str, tuple[str, str]] = {
    "orchestrator": ("FEISHU_APP_ID", "FEISHU_APP_SECRET"),
    "sales": ("FEISHU_SALES_APP_ID", "FEISHU_SALES_APP_SECRET"),
    "client": ("FEISHU_CLIENT_APP_ID", "FEISHU_CLIENT_APP_SECRET"),
    "cockpit": ("FEISHU_COCKPIT_APP_ID", "FEISHU_COCKPIT_APP_SECRET"),
    "concierge": ("FEISHU_CONCIERGE_APP_ID", "FEISHU_CONCIERGE_APP_SECRET"),
    "secretary": ("FEISHU_SECRETARY_APP_ID", "FEISHU_SECRETARY_APP_SECRET"),
    "argus": ("FEISHU_ARGUS_APP_ID", "FEISHU_ARGUS_APP_SECRET"),   # 安全值守（只私信老板）
}


def _client_for(persona: str) -> Any | None:
    """造指定人设的 FeishuClient（只看环境变量）；该人设飞书身份没在 env 配 → None。异步发送一律走 _client（含回退）。"""
    envs = _IDENTITY_ENVS.get((persona or "").split("-")[0])
    if not envs:
        return None
    app_id, secret = os.getenv(envs[0], "").strip(), os.getenv(envs[1], "").strip()
    if not app_id or not secret:
        return None
    from poc_pharma.feishu.client import FeishuClient
    return FeishuClient(app_id=app_id, app_secret=secret, mock_mode=False)


async def _client(persona: str) -> Any | None:
    """人设的飞书身份：env 配了用 env（原口径·逐字节不变）；没配 → 配置助手存的凭证。

    与 feishu/client.py 的 FeishuClient 回退链同一个思路（env 没配 → 配置助手存的凭证）：用「配置助手」接入飞书的客户
    凭证只在缓存库里，原来这里只读环境变量 → 晨会、Esther 群内协调、审批回执（post_as_persona / dm_as_persona）全部
    「身份未配」静默失败。这里按**这个人设自己**的那套取（feishu_provision.all_configured·env ∪ 配置助手·与 main 多机器人
    路由同一份真相）；它没配就是没配（不拿别的同事的身份冒名发）。读不到 → None。"""
    fc = _client_for(persona)
    if fc is not None:
        return fc
    role = (persona or "").split("-")[0]
    if role not in _IDENTITY_ENVS:
        return None
    try:
        from poc_pharma.shared import feishu_provision
        cred = (await feishu_provision.all_configured()).get(role) or {}
    except Exception:  # noqa: BLE001 - 缓存库不通：当没配（与原来一致）
        return None
    app_id, secret = str(cred.get("app_id") or "").strip(), str(cred.get("app_secret") or "").strip()
    if not app_id or not secret:
        return None
    from poc_pharma.feishu.client import FeishuClient
    return FeishuClient(app_id=app_id, app_secret=secret, mock_mode=False)


async def _send_rich(fc: Any, receive_id: str, receive_id_type: str, text: str) -> bool:
    """富卡片发送（通用：群=chat_id / 私信=open_id）。卡片被拒→回退纯文本。失败→False。"""
    import json

    from poc_pharma.feishu.card_render import rich_card_content
    from poc_pharma.feishu.messages import tidy_feishu_markdown

    async def _post(mt: str, content: str) -> dict[str, Any]:
        return await fc.call_api(
            "POST", f"/im/v1/messages?receive_id_type={receive_id_type}",
            {"receive_id": receive_id, "msg_type": mt, "content": content})

    try:
        r = await _post("interactive", rich_card_content(text))
        if r.get("code") == 0:
            return True
        print(f"[group_post] 卡片被拒 {r.get('code')} {r.get('msg')}，回退纯文本")
    except Exception as e:  # noqa: BLE001 - 渲染/网络失败回退纯文本，不漏发
        print(f"[group_post] 发卡片异常(回退纯文本): {type(e).__name__}")
    try:
        r2 = await _post("text", json.dumps({"text": tidy_feishu_markdown(text)}, ensure_ascii=False))
        # 原来纯文本这一下不看返回码就算发成功——机器人不在这个会话里（飞书回错误码、不抛异常）时也报 True，调用方（审批回执）就
        # 不会换下一个身份再试，老板还以为送到了。
        if (r2 or {}).get("code", 0) == 0:
            return True
        print(f"[group_post] 纯文本也被拒 {(r2 or {}).get('code')}（忽略）")
        return False
    except Exception as e:  # noqa: BLE001
        print(f"[group_post] 发纯文本也失败(忽略): {type(e).__name__}")
        return False


async def post_as_persona(persona: str, chat_id: str, text: str) -> bool:
    """以 persona 的飞书身份往群里(chat_id)发一条富卡片。价格红线兜底过滤。"""
    if not chat_id or not (text or "").strip():
        return False
    fc = await _client(persona)
    if fc is None:
        print(f"[group_post] {persona} 飞书身份未配，跳过群发")
        return False
    return await _send_rich(fc, chat_id, "chat_id", text)


async def send_file_as_persona(persona: str, chat_id: str, file_path: str, file_name: str,
                               receive_id_type: str = "chat_id") -> bool:
    """以 persona 的飞书身份往会话发一个文件（审批续办生成的报价单/合同要真发到经办人手里）。receive_id_type=open_id → 私信某
    人（外部群发起的单，文件改私信经办人）。"""
    if not chat_id or not file_path or receive_id_type not in ("chat_id", "open_id"):
        return False
    fc = await _client(persona)
    if fc is None:
        return False
    try:
        file_key = await fc.upload_file(file_path, file_name)
        r = await fc.call_api("POST", f"/im/v1/messages?receive_id_type={receive_id_type}",
                              {"receive_id": chat_id, "msg_type": "file",
                               "content": json.dumps({"file_key": file_key})})
        return (r or {}).get("code", 0) == 0
    except Exception as e:  # noqa: BLE001
        print(f"[group_post] 发文件失败(忽略): {type(e).__name__}")
        return False


async def chat_info(persona: str, chat_id: str) -> dict[str, Any] | None:
    """以 persona 的身份读群信息（是不是外部群 external 等·要 im:chat 权限）。读不到 / 机器人不在群里 / 没配 → None。"""
    if not chat_id or not chat_id.startswith("oc_"):
        return None
    fc = await _client(persona)
    if fc is None:
        return None
    try:
        r = await fc.call_api("GET", f"/im/v1/chats/{chat_id}", None)
        if (r or {}).get("code") == 0 and isinstance(r.get("data"), dict):
            return dict(r["data"])
    except Exception as e:  # noqa: BLE001
        print(f"[group_post] 读群信息失败(忽略): {type(e).__name__}")
    return None


async def dm_as_persona(persona: str, open_id: str, text: str) -> bool:
    """以 persona 的飞书身份私信某人(open_id)一条富卡片。价格红线兜底过滤。"""
    if not open_id or not (text or "").strip():
        return False
    fc = await _client(persona)
    if fc is None:
        print(f"[group_post] {persona} 飞书身份未配，跳过私信")
        return False
    return await _send_rich(fc, open_id, "open_id", text)


async def persona_for_app(app_id: str, default: str = "orchestrator") -> str:
    """飞书应用 app_id → 人设（env 优先·再看配置助手存的凭证）。认不出 → default。"""
    aid = (app_id or "").strip()
    if not aid:
        return default
    for persona, (id_env, _sec) in _IDENTITY_ENVS.items():
        if os.getenv(id_env, "").strip() == aid:
            return persona
    try:
        from poc_pharma.shared import feishu_provision
        for role, cred in (await feishu_provision.all_configured()).items():
            if role in _IDENTITY_ENVS and str((cred or {}).get("app_id") or "").strip() == aid:
                return role
    except Exception:  # noqa: BLE001
        pass
    return default


async def dm_user(open_id: str, text: str, default_persona: str = "orchestrator") -> bool:
    """私信一个已绑定的人：用他**绑定所经的那个机器人**发（open_id 按应用分命名空间·跨机器人认人后传下来的是
    绑定那个应用的 open_id；固定用 Nova 发，经 Aria/Esther 绑定的人会被飞书拒）。查不到绑定应用 → default_persona。"""
    oid = (open_id or "").strip()
    if not oid or not (text or "").strip():
        return False
    bind_app = ""
    try:
        from poc_pharma.shared import rbac
        bind_app = rbac.bind_app_of(oid)
    except Exception:  # noqa: BLE001
        bind_app = ""
    if not bind_app:
        try:
            from poc_pharma.db import db_client
            async with db_client.get_connection() as conn:
                bind_app = str(await conn.fetchval(
                    "SELECT COALESCE(feishu_bind_app_id,'') FROM app_users WHERE feishu_open_id=$1 LIMIT 1",
                    oid) or "")
        except Exception:  # noqa: BLE001 - 老库没这列 / 库抖动：用默认人设（与原来一致）
            bind_app = ""
    persona = await persona_for_app(bind_app, default_persona) if bind_app else default_persona
    return await dm_as_persona(persona, oid, text)


async def post_progress_card(persona: str, chat_id: str, text: str) -> str | None:
    """以 persona 身份发一张【可后续更新】的进度卡，返回 message_id（供更新成"完成")。失败→None。"""
    if not chat_id or not (text or "").strip():
        return None
    fc = await _client(persona)
    if fc is None:
        return None
    from poc_pharma.feishu.card_render import rich_card_content
    try:
        r = await fc.call_api(
            "POST", "/im/v1/messages?receive_id_type=chat_id",
            {"receive_id": chat_id, "msg_type": "interactive", "content": rich_card_content(text)})
        if r.get("code") == 0:
            return str((r.get("data") or {}).get("message_id") or "") or None
    except Exception as e:  # noqa: BLE001 进度卡可有可无，失败不影响主流程
        print(f"[group_post] 进度卡发送异常(忽略): {type(e).__name__}")
    return None


async def update_card_as_persona(persona: str, message_id: str, text: str) -> bool:
    """PATCH 更新某张卡片（进度卡 处理中→✅完成）。失败不抛。"""
    if not message_id or not (text or "").strip():
        return False
    fc = await _client(persona)
    if fc is None:
        return False
    from poc_pharma.feishu.card_render import rich_card_content
    try:
        r = await fc.call_api("PATCH", f"/im/v1/messages/{message_id}",
                              {"content": rich_card_content(text)})
        return r.get("code") == 0
    except Exception as e:  # noqa: BLE001
        print(f"[group_post] 更新进度卡异常(忽略): {type(e).__name__}")
        return False
