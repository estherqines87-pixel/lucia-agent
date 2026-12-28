"""「写程序算数」在飞书 / 企业微信私聊里也能用——多一道身份核对，认人绝不调通讯录。

谁能用（全部过了才放行，原来网页 / 桌面那几道照旧再过一遍：企业总开关 FF_COMPUTE_SANDBOX、能力项 compute、托管开放）：
- **只认私聊**：飞书 p2p 会话（main 收到消息时按事件里的 chat_type 判；群聊永远不行）、企业微信自建应用消息（本就一对一）。
- **认人只用本系统自己的绑定表**：飞书 open_id（跨机器人换算成同一个人后）→ app_users.feishu_open_id；企业微信 userid →
  app_users.wecom_userid。**绝不调任何一家的通讯录接口**。
- **这一轮是谁在问由 main 在收到消息那一刻登记**（`compute:imlive:{会话}`·15 分钟·值里有账号 / 企业 / 平台身份 / 机器人），
  AI 改不了；同时写 `compute:live:{会话}`（与对话中枢同一个「这一轮有人在问」标记）。
- **多一道身份核对**：①真跑之前按平台身份**再查一次绑定**（登记之后解绑 / 换绑 / 停用 / 换企业 → 拒）；②这个账号近
  COMPUTE_IM_LOGIN_DAYS（默认 30）天内在 Lucia 网页版或桌面端成功登录过（密码 + 老板经理的二次验证）——证明飞书 / 企业微信
  那头确实是账号本人在用；没有 → 「先在网页版或桌面端登录一次」。
- **企业开关 FF_COMPUTE_IM**（出厂关·老板在「功能开关」里开）。

输入：只能用本轮查出的数据（data:序号）；私聊里发的文件已经读成文字交给同事了，程序拿不到原件（upload: 一律说清楚去网页版传）。
输出：文件由 main 直接发到这个私聊（飞书用这个会话所属机器人的身份发、企业微信发给本人），回给同事的结果里不再带文件内容
（免得企业微信那边按附件再发一遍）。
"""
from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime, timedelta
from typing import Any

FLAG = "FF_COMPUTE_IM"
LIVE_TTL = 900
FEISHU_RE = re.compile(r"^oc_[A-Za-z0-9_-]{6,80}$")
WECOM_RE = re.compile(r"^wecom-([A-Za-z0-9._@-]{1,64})$")
_CHANNELS = ("feishu", "wecom")
_PERSONAS = ("orchestrator", "sales", "client", "cockpit", "concierge", "secretary")
_CHANNEL_CN = {"feishu": "飞书", "wecom": "企业微信"}

MSG: dict[str, str] = {
    "im_off": "在飞书 / 企业微信私聊里写程序算数还没打开（老板可以在「功能开关」里打开），可以先到 Lucia 网页版或桌面端的对话里算。",
    "im_unbound": "没认出你在 Lucia 里的账号（飞书 / 企业微信还没绑定，或刚解绑、换绑过），先发「绑定 认领码」绑好再试。",
    "im_login": "为了确认是你本人在用，请先在 Lucia 网页版或桌面端登录一次（{days} 天内登录过就行），再回来算。",
    "im_no_upload": "私聊里发的文件已经读成文字交给我了，程序拿不到原件；要让程序直接处理原件（表格、图纸），"
                    "请到 Lucia 网页版或桌面端的对话里上传后再算。这次可以先用我刚查出的数据算。",
}


def looks_like_im(chat_id: str) -> bool:
    c = chat_id or ""
    return bool(FEISHU_RE.match(c) or WECOM_RE.match(c))


def login_days() -> int:
    try:
        return max(1, min(365, int(os.getenv("COMPUTE_IM_LOGIN_DAYS") or 30)))
    except ValueError:
        return 30


def flag_on(eid: int) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on_for(eid, FLAG))
    except Exception:  # noqa: BLE001 - 读不到 = 关（宁可不开）
        return False


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


def _s(v: Any) -> str:
    return v.decode() if isinstance(v, (bytes, bytearray)) else str(v or "")


async def note_turn(chat_id: str, *, channel: str, ext_id: str, uid: Any, eid: Any, persona: str = "") -> None:
    """main / 企业微信接入在收到**私聊**消息、且发送人已绑定且在职时调：登记「这个私聊这一轮是谁在问」。永不抛。
    形状不对（群会话号 / 平台不认识 / 账号号不是数字）一律不登记。"""
    try:
        if channel not in _CHANNELS or not ext_id or not looks_like_im(chat_id):
            return
        if channel == "feishu" and not FEISHU_RE.match(chat_id):
            return
        if channel == "wecom" and WECOM_RE.match(chat_id) is None:
            return
        u, e = int(str(uid)), int(str(eid))
        if u <= 0 or e <= 0 or not flag_on(e):       # 企业没开私聊算数 → 不登记（零额外开销）
            return
        turn = os.urandom(6).hex()
        val = json.dumps({"uid": u, "eid": e, "channel": channel, "ext": str(ext_id)[:128],
                          "persona": persona if persona in _PERSONAS else "", "turn": turn}, ensure_ascii=False)
        r = await _redis()
        await r.set(f"compute:imlive:{chat_id}", val, ex=LIVE_TTL)
        await r.set(f"compute:live:{chat_id}", turn, ex=LIVE_TTL)
    except Exception:  # noqa: BLE001
        pass


_EXT_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}
_EXT_TTL = 30.0


async def note_turn_from(channel: str, chat_id: str, ext_id: str, persona: str = "") -> None:
    """飞书私聊入口用：只知道平台身份 → 按本系统绑定表查出账号（30 秒缓存·在职才算）再登记。永不抛。"""
    import time as _t
    try:
        ext = (ext_id or "").strip()
        if channel not in _CHANNELS or not ext or not looks_like_im(chat_id):
            return
        now = _t.monotonic()
        hit = _EXT_CACHE.get(f"{channel}:{ext}")
        if hit is not None and now - hit[0] < _EXT_TTL:
            acct = hit[1]
        else:
            acct = await _account_by_ext(channel, ext)
            if len(_EXT_CACHE) > 2000:
                _EXT_CACHE.clear()
            _EXT_CACHE[f"{channel}:{ext}"] = (now, acct)
        if not acct or str(acct.get("status") or "active") != "active" or str(acct.get("role") or "") == "vendor":
            return
        await note_turn(chat_id, channel=channel, ext_id=ext, uid=acct.get("user_id"), eid=acct.get("enterprise_id"),
                        persona=(persona or "").split("-")[0])
    except Exception:  # noqa: BLE001
        pass


async def marker(chat_id: str) -> dict[str, Any] | None:
    if not looks_like_im(chat_id):
        return None
    try:
        raw = await (await _redis()).get(f"compute:imlive:{chat_id}")
        d = json.loads(_s(raw)) if raw else None
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(d, dict) or d.get("channel") not in _CHANNELS:
        return None
    return d


async def _account_by_ext(channel: str, ext_id: str) -> dict[str, Any] | None:
    """按平台身份查绑定（本系统自己的账号表·绝不调通讯录）。"""
    col = "feishu_open_id" if channel == "feishu" else "wecom_userid"
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        row = await conn.fetchrow(
            f"SELECT user_id, account, name, role, enterprise_id, status, last_login_at FROM app_users "   # noqa: S608
            f"WHERE {col}=$1 ORDER BY (COALESCE(status,'active')='active') DESC LIMIT 1", ext_id)
    return dict(row) if row else None


def _recent(ts: Any, days: int) -> bool:
    if not isinstance(ts, datetime):
        return False
    t = ts if ts.tzinfo else ts.replace(tzinfo=UTC)
    return datetime.now(UTC) - t <= timedelta(days=days)


async def user_of(chat_id: str) -> tuple[dict[str, Any] | None, str]:
    """私聊会话 → (用户, '') 或 (None / 用户, 失败代号)。代号：''=不是登记过的私聊（按原来的 not_personal 处理）/
    im_unbound / im_login。"""
    m = await marker(chat_id)
    if m is None:
        return None, ""
    channel, ext = str(m.get("channel")), str(m.get("ext") or "")
    try:
        acct = await _account_by_ext(channel, ext)
    except Exception:  # noqa: BLE001 - 查不到库 = 认不出（宁可不放）
        acct = None
    if (not acct or int(acct.get("user_id") or 0) != int(m.get("uid") or -1)
            or int(acct.get("enterprise_id") or 0) != int(m.get("eid") or -1)
            or str(acct.get("status") or "active") != "active" or str(acct.get("role") or "") == "vendor"):
        return None, "im_unbound"
    user = {"user_id": int(acct["user_id"]), "account": acct.get("account"), "name": acct.get("name") or "",
            "role": acct.get("role") or "default", "enterprise_id": int(acct["enterprise_id"]), "conv": "im",
            "channel": channel, "chat_id": chat_id, "ext": ext, "persona": str(m.get("persona") or "")}
    if not _recent(acct.get("last_login_at"), login_days()):
        return user, "im_login"
    return user, ""


def fail_message(code: str) -> str:
    msg = MSG.get(code, "")
    return msg.replace("{days}", str(login_days())) if msg else ""


# ── 输出：文件直接发到这个私聊 ─────────────────────────────────────────────────────────
async def _send(user: dict[str, Any], files: list[dict[str, Any]]) -> list[str]:
    """发文件 → 没发出去的文件名。飞书：会话所属机器人（main 收消息时记过）→ 没记过用 Atlas → 再 Nova；企业微信：发给本人。"""
    channel = user.get("channel")
    if channel == "wecom":
        m = WECOM_RE.match(str(user.get("chat_id") or ""))
        if not m:
            return [str(f.get("name") or "") for f in files]
        failed: list[dict[str, Any]] = []
        try:
            from poc_pharma.wecom import service as wsvc
            await wsvc._send_files(m.group(1), files, failed_out=failed)
        except Exception:  # noqa: BLE001
            return [str(f.get("name") or "") for f in files]
        return [str(f.get("name") or "") for f in failed]
    if channel == "feishu":
        chat_id = str(user.get("chat_id") or "")
        bot = str(user.get("persona") or "")
        try:
            from poc_pharma.feishu.colleague import chat_bot
            bot = await chat_bot(chat_id) or bot
        except Exception:  # noqa: BLE001
            pass
        remaining = list(files)
        for persona in dict.fromkeys(p for p in (bot, "cockpit", "orchestrator") if p):
            try:
                from poc_pharma.shared import approval_gate
                remaining = await approval_gate._send_attachments(persona, chat_id, remaining)
            except Exception:  # noqa: BLE001
                pass
            if not remaining:
                break
        return [str(f.get("name") or "") for f in remaining]
    return [str(f.get("name") or "") for f in files]


async def deliver(user: dict[str, Any], out: dict[str, Any]) -> dict[str, Any]:
    """计算成功的结果：文件直接发到私聊；回给同事的结果去掉文件内容，只留发出去 / 没发出去的名字（价格红线已在前面做完）。"""
    files = [f for f in (out.get("files") or []) if isinstance(f, dict)]
    if not files:
        return out
    failed = set(await _send(user, files))
    sent = [str(f.get("name") or "") for f in files if str(f.get("name") or "") not in failed]
    where = _CHANNEL_CN.get(str(user.get("channel")), "私聊")
    res = dict(out)
    res["files"] = []
    res["delivered_files"] = sent
    notes = list(res.get("notes") or [])
    if sent:
        notes.append(f"文件已直接发到这个{where}私聊：{'、'.join(sent)}（不用你再转发）。")
    if failed:
        notes.append(f"有 {len(failed)} 个文件没能在{where}里发出（{'、'.join(sorted(failed))}）：请到 Lucia 网页版或桌面端的对话里"
                     "再算一次，文件会直接显示在回复里。")
    res["notes"] = notes
    return res


__all__ = ["FLAG", "MSG", "deliver", "fail_message", "flag_on", "login_days", "looks_like_im", "marker", "note_turn",
           "note_turn_from", "user_of"]
