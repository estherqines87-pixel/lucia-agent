"""邮件通道·固定回执自动发（M11＝B·出厂关）。

老板可以在「渠道与数据 → 邮件」里打开「收到来信后自动回一封固定回执」。打开后，系统对每一封要处理的新来信，
自动回一封**老板写死的固定文字**（例：「您的来信已收到，我们会在一个工作日内回复」）——别的邮件照旧一封都不自动发
（AI 起草的回信仍然必须有人在确认卡里看过、点了发送才发出）。

规矩（每条有测试）：
- **不经 AI**：回执的主题与正文就是老板保存的那两段字，这条路上没有任何模型调用；主题也是固定的（不回显来信主题——
  来信主题是外部内容，回显会被人借来发垃圾信）。
- **保存时与发出前各过一遍**：去控制字符 / 零宽字符；注入防护扫一遍、命中的片段中和掉（保存时告诉老板实际会发出的是什么）；
  风控 `risk_check` 命中（返点 / 特批 / 大额…）→ 不存、不发（固定回执不走审批，带这些词就不许用）；
  价格红线文本侧 `compute_guard.outbound_ok`（受管制名单读不到 / 受管制品类 + 任何数字 / rx_scrub 会改动）→ 不存、不发。
- **同一发件人 24 小时最多一封**（按发件人地址的不可逆编号记·缓存库判不了 → 不发）。
- **计入对外消息熔断上限**：发之前问 `action_risk.begin(…, "email_auto_receipt")`（类别「对外消息」·到每小时 / 每天上限、
  这一类被暂停、紧急锁定、判不了 → 不发）；发完记一条 AI 工作日志（同一类别·上限就是按它数的·连续失败会触发暂停）。
- **回执自己还有一道更低的上限**：每小时 `EMAIL_RECEIPT_HOUR_CAP`（默认 15）、每天 `EMAIL_RECEIPT_DAY_CAP`（默认 100）封——
  对外消息类的激增熔断是「一小时 ≥ 20 件且远超平时」就暂停整类：有人伪造一批发件人灌信时，回执先到自己的上限停下，
  不会把整类对外消息的自动操作一起拖停、也不会把当天的类别名额用光。
- 自动发出的信 / 退信 / 群发列表 / 自己发的 / 规则里「不处理」的 / no-reply 这类地址 → 不回执（防两边自动回复打乒乓）。
- 回执信头带 `Auto-Submitted: auto-replied`（对方的自动回复程序据此不再回我们；我们自己收信时也按它跳过）。
- 运维应急：`EMAIL_AUTO_RECEIPT=0` → 不管老板开没开都不发。

设置存缓存库 `email:receipt:{企业}`（与邮件规则同一处·不设过期）。绝不抛到收信流程（回执发不发都不影响来信入库与起草）。
"""
from __future__ import annotations

import json
import os
import re
import time
from email.message import EmailMessage
from typing import Any

ACTION_KEY = "email_auto_receipt"          # shared/action_risk 登记的动作名（类别 external_msg）
DEFAULT_SUBJECT = "已收到您的来信"
SUBJECT_MAX = 120
TEXT_MAX = 1000
SENDER_WINDOW_SEC = 86400                  # 同一发件人多久最多一封
_ADDR = re.compile(r"^[^@\s<>\"]{1,64}@[A-Za-z0-9.-]{3,253}$")
_NO_REPLY = re.compile(r"(?i)^(?:no[-_.]?reply|do[-_.]?not[-_.]?reply|donotreply|noreply|mailer[-_.]?daemon|postmaster|"
                       r"bounces?|notifications?|newsletter|auto[-_.]?reply)\b")
_CTRL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f\u0085  ]+")
_ZERO_WIDTH = re.compile(r"[​-‏‪-‮⁠-⁤﻿]")
PROBLEMS: dict[str, str] = {
    "empty": "回执内容不能为空",
    "too_long": "回执内容太长了（最多 1000 字，主题最多 120 字）",
    "risk": "回执里有需要审批的内容（比如返点、特批、大额），固定回执不走审批，请改写后再保存",
    "rx": "回执没有通过受管制品类检查（出现了受管制品类和数字，或名单暂时读不到），请改写后再保存",
}


def _key(eid: int) -> str:
    return f"email:receipt:{int(eid)}"


def _sender_key(eid: int, addr: str) -> str:
    from poc_pharma.channels import email_store
    return f"email:receipt:sent:{int(eid)}:{email_store.addr_hash(addr)}"


def _cap(name: str, default: int) -> int:
    try:
        return max(0, int(os.getenv(name, str(default)) or default))
    except ValueError:
        return default


def hour_cap() -> int:
    return _cap("EMAIL_RECEIPT_HOUR_CAP", 15)


def day_cap() -> int:
    return _cap("EMAIL_RECEIPT_DAY_CAP", 100)


async def _within_own_caps(r: Any, eid: int) -> bool:
    """回执自己的每小时 / 每天上限（缓存库计数·先加后比）：超了 → False。计数出错由调用方当「判不了」处理。"""
    for key, cap, ttl in ((f"email:receipt:n:{int(eid)}:{time.strftime('%Y%m%d%H')}", hour_cap(), 2 * 3600),
                          (f"email:receipt:n:{int(eid)}:{time.strftime('%Y%m%d')}", day_cap(), 2 * 86400)):
        n = await r.incr(key)
        if int(n) == 1:
            await r.expire(key, ttl)
        if int(n) > cap:
            return False
    return True


def ops_on() -> bool:
    """运维应急总闸（默认不干预）：EMAIL_AUTO_RECEIPT=0 → 一封都不自动发。"""
    return (os.getenv("EMAIL_AUTO_RECEIPT", "1") or "1").strip() != "0"


def _tidy(raw: Any, limit: int, *, one_line: bool = False) -> str:
    s = str(raw if raw is not None else "").replace("\r\n", "\n").replace("\r", "\n")
    s = _ZERO_WIDTH.sub("", _CTRL.sub(" ", s))
    if one_line:
        s = re.sub(r"\s+", " ", s)
    return s.strip()[:limit + 1]


async def check_text(subject: Any, text: Any) -> tuple[str, str, str, bool]:
    """回执文字能不能用：返回 (主题, 正文, 问题代号, 是否被中和改动过)。问题代号空串 = 可以；见 PROBLEMS。判不了一律当有问题。"""
    subj = _tidy(subject, SUBJECT_MAX, one_line=True) or DEFAULT_SUBJECT
    body = _tidy(text, TEXT_MAX)
    if not body:
        return subj, body, "empty", False
    if len(body) > TEXT_MAX or len(subj) > SUBJECT_MAX:
        return subj[:SUBJECT_MAX], body[:TEXT_MAX], "too_long", False
    changed = False
    try:
        from poc_pharma.shared import injection_guard
        if injection_guard.scan(f"{subj}\n{body}", aggressive=True).risk != "none":
            subj2 = re.sub(r"\s+", " ", injection_guard.neutralize(subj)).strip()[:SUBJECT_MAX] or DEFAULT_SUBJECT
            body2 = injection_guard.neutralize(body).strip()[:TEXT_MAX]
            changed = (subj2, body2) != (subj, body)
            subj, body = subj2, body2
    except Exception:  # noqa: BLE001 - 防护层判不了：不放（宁可不发）
        return subj, body, "risk", False
    if not body:
        return subj, body, "empty", changed
    try:
        from poc_pharma.shared.risk_control import risk_check
        hit, _reason = risk_check(f"{subj}\n{body}")
    except Exception:  # noqa: BLE001
        hit = True
    if hit:
        return subj, body, "risk", changed
    try:
        from poc_pharma.shared import compute_guard
        ok = await compute_guard.outbound_ok(body, context=[subj]) and await compute_guard.outbound_ok(subj)
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        return subj, body, "rx", changed
    return subj, body, "", changed


async def load(eid: int) -> dict[str, Any]:
    """这家企业的回执设置（读不到 / 坏数据 → 关着）。"""
    out: dict[str, Any] = {"on": False, "subject": DEFAULT_SUBJECT, "text": "", "updated_at": 0, "updated_by": ""}
    try:
        from poc_pharma.channels import base
        raw = await (await base.redis()).get(_key(eid))
        d = json.loads(raw) if raw else None
        if isinstance(d, dict):
            out["subject"] = str(d.get("subject") or DEFAULT_SUBJECT)[:SUBJECT_MAX]
            out["text"] = str(d.get("text") or "")[:TEXT_MAX]
            out["on"] = bool(d.get("on")) and bool(out["text"].strip())
            out["updated_at"] = int(d.get("updated_at") or 0)
            out["updated_by"] = str(d.get("updated_by") or "")[:60]
    except Exception:  # noqa: BLE001 - 读不到：当没开（不开就一封都不自动发）
        out["on"] = False
    return out


async def save(eid: int, on: bool, subject: Any, text: Any, *, by: str = "") -> dict[str, Any]:
    """老板保存回执设置。返回 {"ok", "problem", "changed", **设置}；有问题 → 什么都不存（原设置不动）。
    关着保存时文字可以为空（只是关掉）；开着必须有合格的文字。"""
    subj, body, problem, changed = await check_text(subject, text)
    if problem == "empty" and not on:
        problem = ""
    if problem:
        return {"ok": False, "problem": problem, "changed": changed, "on": bool(on), "subject": subj, "text": body}
    d = {"on": bool(on) and bool(body), "subject": subj, "text": body, "updated_at": int(time.time()),
         "updated_by": str(by or "")[:60]}
    from poc_pharma.channels import base
    await (await base.redis()).set(_key(eid), json.dumps(d, ensure_ascii=False))
    return {"ok": True, "problem": "", "changed": changed, **d}


def no_receipt_addr(addr: str, mailbox: str = "") -> bool:
    """这个地址不回执：不像邮箱地址 / 就是我们自己 / no-reply、退信、通知这类不看信的地址。"""
    a = (addr or "").strip().lower()
    if not _ADDR.match(a) or a == (mailbox or "").strip().lower():
        return True
    return bool(_NO_REPLY.match(a.split("@", 1)[0]))


def build(to_addr: str, subject: str, body: str, *, in_reply_to: str = "", references: str = "") -> EmailMessage:
    """回执邮件（纯函数）：主题与正文都是老板写的固定文字；信头标明是自动回复（防两边自动回复打乒乓）。"""
    import email.utils

    from poc_pharma.channels import base, email_box
    msg = EmailMessage()
    sender = email_box.mailbox()
    name = base.env("EMAIL_FROM_NAME")
    msg["From"] = email.utils.formataddr((name, sender)) if name else sender
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid(domain=(sender.rsplit("@", 1)[-1] or None) if "@" in sender else None)
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = f"{references} {in_reply_to}".strip()[:2000]
    msg["Auto-Submitted"] = "auto-replied"
    msg["X-Auto-Response-Suppress"] = "All"
    msg["Precedence"] = "auto_reply"
    msg.set_content(body)
    return msg


async def maybe_send(eid: int, mailbox: str, mail: Any, row_id: Any = None) -> str:
    """一封刚入库、要处理的来信：该不该、能不能自动回固定回执。返回结果代号：
    sent / off（没开或运维关了）/ skip（自动信、自己发的、不看信的地址）/ blocked（文字此刻不合格）/
    paused（对外消息到上限、被暂停、紧急锁定或判不了）/ dup（这位发件人 24 小时内回过）/ capped（回执自己的每小时 / 每天上限）/
    unknown（缓存库判不了）/ failed。绝不抛。"""
    try:
        if not ops_on():
            return "off"
        cfg = await load(eid)
        if not cfg["on"]:
            return "off"
        addr = str(getattr(mail, "from_addr", "") or "")
        if getattr(mail, "auto", "") or no_receipt_addr(addr, mailbox):
            return "skip"
        subj, body, problem, _changed = await check_text(cfg["subject"], cfg["text"])
        if problem:
            _log("email_receipt_blocked", id=row_id, why=problem)
            return "blocked"
        from poc_pharma.shared import action_risk, ai_worklog
        if not (action_risk.policy_on() and ai_worklog.enabled()):
            # 上限是按 AI 工作日志数的：分级总闸或工作日志被运维关掉 = 数不了件数 → 不自动发（宁可不回执，绝不无上限地发）
            _log("email_receipt_paused", id=row_id, why="uncounted")
            return "paused"
        d = await action_risk.begin(int(eid), ACTION_KEY)
        if not d.get("allowed"):
            _log("email_receipt_paused", id=row_id)
            return "paused"
        skey = _sender_key(eid, addr)
        try:
            from poc_pharma.channels import base
            r = await base.redis()
            if not await r.set(skey, "1", nx=True, ex=SENDER_WINDOW_SEC):
                return "dup"
            if not await _within_own_caps(r, eid):
                await r.delete(skey)            # 到回执自己的上限：这位发件人的名额放开（过了这一小时 / 这一天再来信照回）
                _log("email_receipt_paused", id=row_id, why="own_cap")
                return "capped"
        except Exception:  # noqa: BLE001 - 判不了有没有回过 / 数不了：不发（宁可少回一封）
            return "unknown"
        from poc_pharma.channels import email_box
        msg = build(addr, subj, body, in_reply_to=str(getattr(mail, "message_id", "") or ""),
                    references=str(getattr(mail, "references", "") or ""))
        ok, why = await email_box.send(msg)
        if not ok:
            try:
                await r.delete(skey)            # 没发出去：放开这位发件人的名额
            except Exception:  # noqa: BLE001
                pass
        await _worklog(eid, ok, why)
        _log("email_receipt_sent" if ok else "email_receipt_failed", id=row_id, kind=why)
        return "sent" if ok else "failed"
    except Exception as exc:  # noqa: BLE001 - 只记类型名（异常文本可能带服务器地址与账号）
        print(f"[email] 自动回执没发成(忽略): {type(exc).__name__}")
        return "failed"


async def _worklog(eid: int, ok: bool, why: str) -> None:
    """记进 AI 工作日志（类别「对外消息」——每小时 / 每天上限按它数；连续失败会让这一类暂停）。只写固定句子，不放地址与内容。"""
    try:
        from poc_pharma.shared import ai_worklog
        await ai_worklog.record(int(eid), ACTION_KEY, actor="system", summary="收到客户来信后自动回了一封固定回执",
                                why="老板打开了「自动回执」", basis="企业设置（回执文字由老板写定）", ok=bool(ok),
                                result="已发出" if ok else "没有发出")
    except Exception:  # noqa: BLE001
        pass


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **{k: v for k, v in kw.items() if v not in (None, "")})
    except Exception:  # noqa: BLE001
        pass


__all__ = ["ACTION_KEY", "DEFAULT_SUBJECT", "PROBLEMS", "SENDER_WINDOW_SEC", "SUBJECT_MAX", "TEXT_MAX", "build",
           "check_text", "day_cap", "hour_cap", "load", "maybe_send", "no_receipt_addr", "ops_on", "save"]
