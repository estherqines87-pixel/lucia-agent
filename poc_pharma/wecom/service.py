"""企业微信消息编排：绑定拦截 → 停机三闸 → 转 Nova 分诊 → 回复。

口径与飞书私聊完全一致（第二个 IM 通道，不是新体系）：
- 价格红线/风控/RBAC 全在 /ask 里正交照旧（worker 层 filter_rx_price + risk_check），本层不重复造。
- 停机三闸同飞书 `_process_message_bg`：instance_gate（远程停用）/ go_live（未上线）/ points（积分耗尽）。
- 注入防护：企业微信=内部员工通道，同飞书口径**只扫+告警不拦**（不误伤老板正常说话）。
- 绑定：网页「绑飞书」发的同一张认领码，在企业微信里发「绑定 <码>」也认（写 app_users.wecom_userid）。
- 操作归因：wecom userid → 已绑账号的 feishu_open_id（与飞书同源，RBAC/记忆/积分一体）；
  没绑 → "wecom:<userid>"（RBAC 开了落 default 只读，与未绑飞书同口径）。
"""
from __future__ import annotations

import os
import re
from typing import Any

_BIND_RE = re.compile(r"^(?:绑定|绑定码|bind)\s*[:：]?\s*([A-Za-z0-9]{4,12})$")
_BARE_CODE_RE = re.compile(r"^[A-Za-z0-9]{6}$")

_REQUIRED_ENV = ("WECOM_CORP_ID", "WECOM_AGENT_ID", "WECOM_APP_SECRET",
                 "WECOM_CB_TOKEN", "WECOM_CB_AESKEY")


def configured() -> bool:
    """五件 env 齐才算接通（缺一即整条通道禁用，向后兼容默认关）。"""
    return all(os.getenv(k, "").strip() for k in _REQUIRED_ENV)


async def identity_of(userid: str) -> dict[str, Any]:
    """企业微信发送人 → {operator, web_uid, status, eid, bound}。

    原来只取飞书 open_id——**没绑飞书的员工（包括老板）一律成了「wecom:<userid>」只读身份**。现在与海外通道同口径：查到
    账号就把 user_id 作为网页身份线一并透传（RBAC/记忆/积分按账号本人），open_id 有就带上；账号状态一并带回（停用的拒
    绝、待审批的提示）。查不到/出错 → wecom:<userid>（诚实降级，绝不抛）。"""
    uid = (userid or "").strip()
    out: dict[str, Any] = {"operator": f"wecom:{uid}" if uid else "", "web_uid": "", "status": "",
                           "eid": None, "bound": False}
    if not uid:
        return out
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            row = await conn.fetchrow(
                "SELECT user_id, feishu_open_id, status, enterprise_id FROM app_users WHERE wecom_userid=$1", uid)
        if row:
            r = dict(row)
            oid = str(r.get("feishu_open_id") or "").strip()
            wid = r.get("user_id")
            out.update(bound=True, status=str(r.get("status") or "active"), eid=r.get("enterprise_id"),
                       web_uid=str(wid) if wid is not None else "", operator=oid or ("" if wid is not None
                                                                                     else f"wecom:{uid}"))
    except Exception as exc:  # noqa: BLE001
        print(f"[wecom] 身份归因失败(降级): {type(exc).__name__}")
    return out


async def operator_of(userid: str) -> str:
    """企业微信发送人 → 统一操作者身份。查不到/异常 → wecom:<userid>（诚实降级，绝不抛）。"""
    uid = (userid or "").strip()
    if not uid:
        return ""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            row = await conn.fetchrow(
                "SELECT feishu_open_id FROM app_users WHERE wecom_userid=$1", uid)
        if row and (row["feishu_open_id"] or "").strip():
            return str(row["feishu_open_id"]).strip()
    except Exception as exc:  # noqa: BLE001
        print(f"[wecom] operator 归因失败(降级): {type(exc).__name__}")
    return f"wecom:{uid}"


async def _detect_bind_code(text: str) -> str | None:
    """绑定意图：「绑定 <码>」显式；或整条就是 6 位有效认领码（免输「绑定」二字）。"""
    text = (text or "").strip()
    m = _BIND_RE.match(text)
    if m:
        return m.group(1)
    if _BARE_CODE_RE.match(text):
        from poc_pharma.shared import webauth
        if await webauth.claim_code_valid(text):
            return text
    return None


async def _do_bind(userid: str, code: str) -> str:
    """执行绑定，返回给用户的回执文案（绝不抛）。"""
    from poc_pharma.shared import webauth
    try:
        r = await webauth.bind_wecom_by_code(code, userid)
        if "error" in r:
            return f"绑定失败：{r['error']}"
        u = r["user"]
        role_cn = {"boss": "老板", "manager": "经理", "sales": "销售",
                   "ops": "运营", "default": "普通成员", "vendor": "厂商"}.get(u.get("role"), u.get("role"))
        tail = "" if u.get("status") == "active" else "（账号待审批/开通，通过后权限即生效）"
        return f"✅ 已把你的企业微信和账号 {u.get('account')} 绑定，身份：{role_cn}{tail}"
    except Exception as exc:  # noqa: BLE001
        print(f"[wecom] 绑定异常(忽略): {type(exc).__name__}")
        return "绑定出了点小问题，请稍后在中控台重新取码再试。"


_LOCKS: dict[str, Any] = {}


def _lock_for(userid: str) -> Any:
    """同一个人的消息串行处理（原来连发几条会并发转 Nova，回复乱序、同一会话记忆互相覆盖）。"""
    import asyncio
    lk = _LOCKS.get(userid)
    if lk is None:
        if len(_LOCKS) > 5000:          # 防无界增长：清掉没人持有的
            for k in [k for k, v in _LOCKS.items() if not v.locked()]:
                _LOCKS.pop(k, None)
        lk = _LOCKS[userid] = asyncio.Lock()
    return lk


def plain(text: str) -> str:
    """企业微信文本消息不渲染 markdown：去掉 **粗体** / 标题井号 / 代码块围栏（与海外通道同一个收拾法）。"""
    try:
        from poc_pharma.channels.base import plain_text
        return plain_text(text)
    except Exception:  # noqa: BLE001
        return text


_BG: set[Any] = set()   # 审批回执后台任务持引用（防 GC）


async def _account_of(userid: str) -> dict[str, Any] | None:
    """企业微信成员 → 已绑定的账号（角色按本地账号表判定·绝不调通讯录）。查不到/出错 → None。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            row = await conn.fetchrow(
                "SELECT user_id, name, role, status, enterprise_id FROM app_users WHERE wecom_userid=$1 "
                "ORDER BY user_id LIMIT 1", userid)
        return dict(row) if row else None
    except Exception as exc:  # noqa: BLE001
        print(f"[wecom] 审批身份查询失败(忽略): {type(exc).__name__}")
        return None


async def do_approval(userid: str, approved: bool, ticket: int, comment: str) -> str:
    """执行企业微信审批：只认绑了账号的老板本人；对外发布单只能在内容中心预览里确认。返回回给老板的一句话。绝不抛。组织架构：
    设了组织架构的企业里，上级也能批**派给他、轮到他**的那一张（与网页同一个 can_decide）。"""
    from poc_pharma.shared import approval_gate
    try:
        acct = await _account_of(userid)
        if acct and str(acct.get("status") or "active") == "active" and acct.get("role") != "boss":
            chain_reply = await _chain_decide(userid, acct, approved, ticket, comment)
            if chain_reply:
                return chain_reply
        if not acct or str(acct.get("status") or "active") != "active" or acct.get("role") != "boss":
            return ("审批需要老板本人来哦——如果你就是老板，先在 Lucia 里取认领码，"
                    "在这里发「绑定 认领码」把企业微信绑上再回我。")
        by = str(acct.get("name") or "").strip() or "老板"
        eid = acct.get("enterprise_id")
        if approved:   # 查不到单子类型 → 拒批（fail-closed）；对外发布单只能在内容中心预览里确认
            kind = await approval_gate.agent_of(ticket, eid=eid)
            if kind is None:
                return f"审批单 #{ticket}：{approval_gate.LOOKUP_FAILED}。"
            pv = approval_gate.PREVIEW_ONLY_AGENTS.get(kind)
            if pv:
                return f"审批单 #{ticket}：{pv}"
        row = await approval_gate.decide(ticket, approved=approved, by=by, comment=comment, eid=eid)
        if row is None:
            return f"没找到待批的审批单 #{ticket}（可能已被处理过，Lucia「经营概览 → 待我审批」可查全部）。"
        import asyncio

        from poc_pharma.wecom import client as wc

        async def _boss_back(line: str) -> bool:   # 没送到经办人的那句也回到老板这个企业微信私信里
            return bool(await wc.send_text(userid, line))
        t = asyncio.get_running_loop().create_task(approval_gate.notify_requester(
            row, approved=approved, by=by, by_uid=int(acct["user_id"]) if acct.get("user_id") else None,
            boss_reply=_boss_back))
        _BG.add(t)
        t.add_done_callback(_BG.discard)
        verdict = "✅ 已批准" if approved else "⛔ 已驳回"
        tail = ("我这就让经办同事继续办，办完把结果回给他。" if approved
                else "这单就不办了，我会如实回复经办同事。")
        return f"{verdict}审批单 #{ticket}（签名：{by}）。{tail}"
    except Exception as exc:  # noqa: BLE001
        print(f"[wecom] 审批异常(忽略): {type(exc).__name__}")
        return "审批处理出了点小问题，请稍后再试或到 Lucia「经营概览 → 待我审批」处理。"


async def _chain_decide(userid: str, acct: dict[str, Any], approved: bool, ticket: int, comment: str) -> str:
    """非老板回「批准 N」/「驳回 N」：本企业有组织架构才接手（只能批轮到他的那一张）；没有 → ""（调用方照原来回）。"""
    from poc_pharma.shared import approval_chain, approval_gate, org_route
    try:
        await org_route.refresh()
        eid = acct.get("enterprise_id")
        if not acct.get("user_id"):
            return ""
        if not org_route.any_org() or not org_route.has_org(eid):
            # 组织架构：老板的代批人（企业没设组织架构也能有）——只认此刻有效的代批行（没有 → 照原来回）
            from poc_pharma.shared import delegation
            if delegation.boss_acting(eid, int(acct["user_id"])) is None:
                return ""
        uid = int(acct["user_id"])
        by = str(acct.get("name") or "").strip() or "审批人"
        reply, row = await approval_chain.decide_by_text(uid=uid, eid=eid, approved=approved, ticket=ticket,
                                                         comment=comment, by=by)
        if row is not None:
            import asyncio

            from poc_pharma.wecom import client as wc

            async def _back(line: str) -> bool:
                return bool(await wc.send_text(userid, line))
            t = asyncio.get_running_loop().create_task(approval_gate.notify_requester(
                row, approved=approved, by=by, by_uid=uid, boss_reply=_back))
            _BG.add(t)
            t.add_done_callback(_BG.discard)
        return reply
    except Exception as exc:  # noqa: BLE001 - 判不了 = 照原来只认老板
        print(f"[wecom] 上级审批异常(按只老板): {type(exc).__name__}")
        return ""


async def _locked_for(userid: str) -> bool:
    """Argus 紧急锁定：锁着且这个人不是在职老板 → True（挡）。没锁 → False。"""
    from poc_pharma.shared import lockdown
    if not await lockdown.home_locked():
        return False
    acct = await _account_of(userid)
    return str((acct or {}).get("role") or "") != "boss" or str((acct or {}).get("status") or "active") != "active"


async def handle_text(userid: str, text: str) -> None:
    """处理一条企业微信文本消息（后台任务里跑）：拦截绑定 → 三闸 → 转 Nova → 主动回复。同一人串行。"""
    userid = (userid or "").strip()
    if not userid:
        return
    async with _lock_for(userid):
        await _handle_text(userid, text)


async def _handle_text(userid: str, text: str) -> None:
    from poc_pharma.wecom import client as wc
    text = (text or "").strip()
    if not userid or not text:
        return
    # ⓪ Argus 紧急锁定：锁着时除老板以外一律回「系统已临时锁定」（认领绑定也不接）
    from poc_pharma.shared import lockdown
    if await _locked_for(userid):
        await wc.send_text(userid, lockdown.locked_staff_reply_for(text))
        return
    # ① 绑定拦截（与飞书同一套认领码）
    code = await _detect_bind_code(text)
    if code:
        await wc.send_text(userid, await _do_bind(userid, code))
        return
    # ①b 审批口令：老板在企业微信回「批准 N」/「驳回 N」——与飞书同一套严格解析、同样只认老板
    from poc_pharma.shared import approval_gate
    appr = approval_gate.parse_decision_text(text)
    if appr:
        # E9-6：英 / 马口令（approve / reject / lulus / tolak）也认；回给批复人的那一句按口令的语种（中文口令 → 原句）
        await wc.send_text(userid, approval_gate.cmd_reply(await do_approval(userid, *appr),
                                                           approval_gate.decision_lang(text)))
        return
    # 「批准 12 号」「驳回 3 天内再提」「批准 12, 13」这类像口令却没认出来的——原来交给 AI 闲聊，AI 回「好的」老板就以为批了。
    # 确定性回一句格式提示（一次只批一张），不交给 AI。
    hint = approval_gate.decision_hint(text)
    if hint:
        await wc.send_text(userid, hint)
        return
    # ② 停机三闸（与飞书 _process_message_bg 同口径，价格红线正交）
    from poc_pharma.shared import go_live, instance_gate
    if not instance_gate.is_active():
        await wc.send_text(userid, instance_gate.suspend_message())
        return
    if not go_live.is_online():
        await wc.send_text(userid, go_live.offline_message())
        return
    who = await identity_of(userid)
    if who["bound"] and who["status"] == "pending":
        await wc.send_text(userid, "你的账号还在等老板审批，审批通过后就能在这里派活了。")
        return
    if who["bound"] and who["status"] != "active":
        # 停用 / 已删除的账号：原来照样能在企业微信里派活（离职员工的企业微信没被管理员及时删时）
        await wc.send_text(userid, "你的账号已停用，暂时不能在这里使用 AI 同事；如有疑问请联系管理员。")
        return
    operator, web_uid = who["operator"], who["web_uid"]
    from poc_pharma.shared import points
    if not points.is_projection_client():
        try:
            if operator and not operator.startswith("wecom:"):
                ok = (await points.operator_state(operator)).get("ok", True)
            elif who["eid"]:
                ok = (await points.points_state(int(who["eid"]))).get("ok", True)
            elif operator:
                ok = (await points.operator_state(operator)).get("ok", True)
            else:
                ok = True
        except Exception:  # noqa: BLE001 - 积分查询失败放行（与 operator_state 同口径 fail-open）
            ok = True
        if not ok:
            await wc.send_text(userid, "本企业 AI 额度（积分）已用尽，请联系管理员充值后继续使用。")
            return
    chat_id = f"wecom-{userid}"
    # 私聊里也能「写程序算数」——登记这一轮是谁在问（企业微信应用消息本就一对一·已绑定在职·企业开了才登记）
    if who["bound"] and who["status"] == "active" and who["web_uid"] and who["eid"]:
        from poc_pharma.shared import compute_im
        await compute_im.note_turn(chat_id, channel="wecom", ext_id=userid, uid=who["web_uid"], eid=who["eid"])
    # ③ 注入防护（内部员工通道：只扫+告警不拦，同飞书）；带上会话号 → 命中时给该会话打污染标记
    try:
        from poc_pharma.shared import injection_guard
        await injection_guard.inspect(text, source="wecom_internal", chat_id=chat_id)
    except Exception:  # noqa: BLE001 防护绝不反噬主链路
        pass
    # ④ 转 Nova 分诊（价格红线/风控/RBAC 在 /ask 内正交照旧）；chat_id 按人分区=每人独立会话记忆
    url = os.getenv("ORCHESTRATOR_URL", "http://localhost:8104/ask")
    reply = ""
    atts: list[dict[str, Any]] = []
    try:
        import httpx

        from poc_pharma.shared import internal_auth
        async with httpx.AsyncClient(timeout=300, headers=await internal_auth.headers()) as c:   # T-09 内部服务令牌
            r = await c.post(url, json={"message": text, "operator": operator, "web_uid": web_uid,
                                        "chat_id": chat_id})
            if r.status_code == 200:
                body = r.json() or {}
                reply = body.get("reply", "") or ""
                atts = [a for a in (body.get("attachments") or []) if isinstance(a, dict)]
    except Exception as exc:  # noqa: BLE001
        print(f"[wecom] 转发失败(忽略): {type(exc).__name__}")
    await wc.send_text(userid, plain(reply) or "抱歉，这条我暂时没接住，请稍后再试一次。")
    if atts:
        note = await _send_files(userid, atts)
        if note:
            await wc.send_text(userid, note)


_FILE_FALLBACK = ("文件「{n}」已经生成，但没能在企业微信里发出。请在 Lucia 网页版或桌面端的「对话中枢」"
                  "把这句话再发一次，文件会直接显示在回复里，点一下就能下载。")


async def _send_files(userid: str, atts: list[dict[str, Any]], *,
                      failed_out: list[dict[str, Any]] | None = None) -> str:
    """本轮产出的文件（报价单 / 合同 / PPT / 图）用企业微信文件消息发过去；发不了的 → 一句「去网页版下载」提示。原来只取了
    /ask 的文字，文件整个丢了。failed_out：传了就把没发出去的那几份原样追加进去（审批回执另有拿法·不用这句「再发一次」
    的提示）。"""
    import base64

    from poc_pharma.wecom import client as wc
    failed: list[str] = []
    for a in atts[:6]:
        name = str(a.get("name") or "文件").replace("/", "_")[:120]
        ok = False
        if a.get("b64") and not a.get("too_large"):
            try:
                ok = await wc.send_file(userid, name, base64.b64decode(str(a["b64"])),
                                        str(a.get("mime") or "application/octet-stream"))
            except Exception:  # noqa: BLE001
                ok = False
        if not ok:
            failed.append(name)
            if failed_out is not None:
                failed_out.append(a)
    return _FILE_FALLBACK.format(n="」「".join(failed)) if failed else ""


_MEDIA_DEFAULT_NAME = {"image": "image.jpg", "voice": "voice.amr", "video": "video.mp4", "file": "file"}


async def handle_media(userid: str, msg_type: str, media_id: str, fmt: str = "", file_name: str = "") -> None:
    """企业微信图片/语音/视频/文件消息（「所有入口同一套能力」）：下载 → 统一读取层读成文字（照片=本机认字+图意·语音=新语音路
    由·视频=转写+画面·文档=全格式抽取）→ 当成一条文字消息走同一条链路（三闸/注入防护/Nova/价格红线全照旧）。读不出 →
    如实回一句。"""
    from poc_pharma.shared import universal_reader
    from poc_pharma.wecom import client as wc
    userid = (userid or "").strip()
    if not userid:
        return
    # 锁定时先判锁再下载识别（原来先下载、识别完才在文字链路里被挡——白白把外来文件拉进服务器）
    if await _locked_for(userid):
        from poc_pharma.shared import lockdown
        await wc.send_text(userid, lockdown.locked_staff_reply("zh"))
        return
    raw, name = await wc.download_media(media_id)
    if not raw:
        await wc.send_text(userid, "这个文件我没收到（可能太大或已过期），麻烦再发一次。")
        return
    if not name or "." not in name:
        base = file_name or _MEDIA_DEFAULT_NAME.get(msg_type, "file")
        if msg_type == "voice" and fmt:
            base = f"voice.{fmt.lower()}"
        name = base
    # 先查毒再识别（统一读取层 scan_first）——拦下了直接告诉发件人；引擎真扫过的文件回一句「已查毒」
    from poc_pharma.shared import file_guard
    who = await identity_of(userid)
    scan = await universal_reader.scan_first(name, raw, source="wecom", enterprise_id=who.get("eid"),
                                             user_id=who.get("web_uid") or None)
    if scan.get("blocked"):
        await wc.send_text(userid, f"「{name}」{scan.get('message') or ''}")
        return
    if msg_type == "file" and file_guard.chat_note(scan):
        await wc.send_text(userid, f"「{name}」{file_guard.chat_note(scan)}，正在读取。")
    async with _lock_for(userid):     # 与同一人的文字消息串行（锁内调 _handle_text·不重复加锁）
        text, notes = await universal_reader.read_any(name, raw, purpose="chat")
        if not text.strip():
            await wc.send_text(userid, "；".join(notes) or "这个文件里没读出可用的内容，麻烦换个格式或直接打字。")
            return
        label = {"image": "一张图片", "voice": "一段语音", "video": "一段视频"}.get(msg_type, f"文件「{name}」")
        if msg_type == "voice":
            msg = f"用户语音说（语音转写，同音字按业务词理解）：{text}"
        else:
            msg = f"用户发来{label}，识别出的内容如下：\n{text[:12000]}"
        await _handle_text(userid, msg)


def parse_incoming_xml(xml_text: str) -> dict[str, Any]:
    """解析解密后的明文 XML → {msg_type, userid, content}。解析失败 → 空 dict（拒收不抛）。"""
    try:
        import xml.etree.ElementTree as ET
        root = ET.fromstring(xml_text)  # noqa: S314 - 内容是我们自己解密出的官方回调，非任意外部 XML
        get = lambda tag: (root.findtext(tag) or "").strip()  # noqa: E731
        return {"msg_type": get("MsgType"), "userid": get("FromUserName"), "content": get("Content"),
                "media_id": get("MediaId"), "format": get("Format"), "file_name": get("FileName")}
    except Exception:  # noqa: BLE001
        return {}
