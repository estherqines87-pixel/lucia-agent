"""飞书里「发语音来、回语音去」：员工给同事发语音消息时，文字回复照发，另外再补一条语音消息（本机合成）。

只走飞书官方接口：上传 opus 文件（`POST /im/v1/files`·file_type=opus·带时长）拿 file_key → 发 `msg_type=audio`。
本机没有这个语种的声音 / 开关关 / 合成失败 / 上传失败 → 静默不发（文字回复已经发了，不重复打扰）。
不调通讯录、不碰任何价格逻辑；念的内容就是已经过了价格红线出口的那条文字回复（tts 里再过一遍 rx_scrub）。
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

_BG: set[asyncio.Task[Any]] = set()


async def upload_opus(fc: Any, data: bytes, duration_ms: int, name: str = "reply.opus") -> str:
    """上传飞书语音文件 → file_key（模拟模式返回占位）。"""
    if getattr(fc, "mock_mode", False):
        return f"file_mock_{name}"
    from poc_pharma.feishu.client import DOWNLOAD_TIMEOUT, FEISHU_BASE
    from poc_pharma.shared.http_client import get_client
    token = await fc.get_tenant_access_token()
    files = {"file_type": (None, "opus"), "file_name": (None, name), "duration": (None, str(int(duration_ms))),
             "file": (name, data, "audio/ogg")}
    resp = await get_client().post(f"{FEISHU_BASE}/im/v1/files", headers={"Authorization": f"Bearer {token}"},
                                   files=files, timeout=DOWNLOAD_TIMEOUT)
    d = resp.json()
    if d.get("code") != 0:
        raise RuntimeError(f"飞书语音上传失败: {d.get('code')}")
    return str(d["data"]["file_key"])


async def send_voice(fc: Any, chat_id: str, text: str, *, enterprise_id: int | None = None) -> bool:
    """把一条文字回复念成语音发到同一个会话。发成了 → True；任何一步不行 → False（不抛）。"""
    if not chat_id or not text:
        return False
    try:
        from poc_pharma.shared import tts
        r = await tts.synthesize(text, enterprise_id=enterprise_id)
        if not r:
            return False
        opus = await asyncio.to_thread(tts.to_opus, r["wav"])
        if not opus:
            return False
        key = await upload_opus(fc, opus, int(float(r["seconds"]) * 1000))
        res = await fc.call_api("POST", "/im/v1/messages?receive_id_type=chat_id",
                                {"receive_id": chat_id, "msg_type": "audio",
                                 "content": json.dumps({"file_key": key})})
        return isinstance(res, dict) and res.get("code") == 0
    except Exception as exc:  # noqa: BLE001
        print(f"[voice-reply] 语音回复没发出去: {type(exc).__name__}")
        return False


async def resolve_eid(operator: str = "") -> tuple[int | None, bool]:
    """这条飞书消息归哪家企业 → (企业号, 认得出没有)。发起人反查我们自己的账号表（tenant.current_eid·不调通讯录）；
    单租户认不出 = 本机自己那家（own_eid）；中央多租户认不出 = 中央自家（CENTRAL_HOME_ENTERPRISE_ID）·没配 = 认不出。"""
    try:
        from poc_pharma.shared import tenant
        eid = await tenant.current_eid(chat_id=None, operator=operator or None)
        if eid is None and tenant.is_multi_tenant_sync():
            eid = tenant.home_eid_sync()
        return eid, (eid is not None or not tenant.is_multi_tenant_sync())
    except Exception:  # noqa: BLE001
        return None, False


async def _send_for(fc: Any, chat_id: str, reply: str, enterprise_id: int | None, operator: str) -> bool:
    eid, known = (enterprise_id, True) if enterprise_id is not None else await resolve_eid(operator)
    if not known:
        return False          # 中央多租户上认不出是哪家：看不了那家的开关 → 不发（文字回复已经发了）
    return await send_voice(fc, chat_id, reply, enterprise_id=eid)


def spawn_after_text(fc: Any, chat_id: str, reply: str, *, message_type: str, enterprise_id: int | None = None,
                     operator: str = "") -> bool:
    """main 在发完文字回复之后调：只对「员工发来的是语音」补一条语音（后台任务·不拖慢主链路）。

    按**这家企业**的「语音回答」开关与积分（tts.synthesize 用企业号判开关、计量）——原来不传企业号，开关只看全局（托管
    企业老板关了照样念）、托管上也不计量。企业号由调用方给，或按发起人反查（resolve_eid）。"""
    if message_type != "audio" or not reply:
        return False
    task = asyncio.get_running_loop().create_task(_send_for(fc, chat_id, reply, enterprise_id, operator))
    _BG.add(task)
    task.add_done_callback(_BG.discard)
    return True
