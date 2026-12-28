"""对外发送的风控闸：邮件/ 短信真正发出去之前的最后一道。

架构决策 3：「碰钱 / 合规 / 对外的操作要 Nova 把关」。做法与对话里一样，用的就是 Nova 的风控 `risk_control.risk_check`
（管制 / 麻醉 → 资质；大额 / 返点 / 特批 / 回扣 → 审批；金额线）——**判定一字不改**：没命中 → 放行；
  命中 → 先看这一封（这一条）的这段原文老板批过没有（`approval_gate.consume_approved`·核销后只此一次）→ 批过放行；没批
          过 → 落一张审批单（agent=outbound·结构化单·绝不拿去对话续办）→ 不发，告诉经办人「已提交审批单 #N」。批完由
          on_decided 通知经办人回去点发送（核销那一张）。改过内容 = 另一段原文 = 要重新审批（防 发 B）。

会话号 `outbound:{种类}:{编号}`：一封邮件 / 一条短信一个，互不串（批这一封不等于放行别的）。

**全文口径**：原来先截前 2000 字再风控 / 建单 / 核销——2000 字之后写「返点」不过审批；批了 A、只改后半段发 B 照样放行；
英 / 马文改动在相似句容差内也当同一句。现在：
  - 风控看**全文**（`risk_check` 判定一字不改，只是不再截断）；
  - 审批单文字 = 开头一行「内容核对码（全文 sha256 前 24 位）+ 全文字数 + 调用方给的说明（如短信的号码数 / 模板名）」+ 正文（放得下多少显示多少）；
  - 核销拿同样算出来的审批单文字去比：核对码是审批单文字里的第一个「关键字段」（引号里的那一段），
    `approval_gate._same_sentence` 关键字段不等即判不同句——所以**全文差一个字就对不上**，不会落进相似句容差。
  approval_gate（红区）一行没改。
"""
from __future__ import annotations

import hashlib
from typing import Any

AGENT = "outbound"
KIND_CN = {"email": "邮件", "sms": "短信", "dunning": "催收邮件"}
# 批完回去点发送的地方（催收邮件在「经营提醒」页·邮件 / 短信照旧「渠道与数据」·文字逐字不变）
PAGE_CN = {"dunning": "经营提醒"}
TASK_MAX = 2000      # approval_gate.submit 存的上限（审批单文字超出部分会被它截掉）
FP_LEN = 24          # 内容核对码长度（sha256 十六进制前 24 位 = 96 位）


def fingerprint(text: str) -> str:
    """全文核对码：全文（去掉 NUL）的 sha256 前 FP_LEN 位。改一个字就不同。"""
    return hashlib.sha256((text or "").replace("\x00", "").encode("utf-8")).hexdigest()[:FP_LEN]


def approval_text(text: str, note: str = "") -> str:
    """审批单文字（建单与核销用同一个函数算·两边逐字相同才算同一封）：
    开头一行带内容核对码与全文字数（核对码在「」里＝审批单文字的第一个关键字段），再接正文——放不下的部分写明省略了多少字。"""
    full = (text or "").replace("\x00", "")
    head = f"〔对外发送·内容核对码「{fingerprint(full)}」·全文共 {len(full)} 字"
    note = (note or "").replace("\x00", "").replace("\n", " ").strip()[:200]
    head += f"·{note}〕\n" if note else "〕\n"
    room = TASK_MAX - len(head)
    if len(full) <= room:
        return head + full
    suffix = "\n……（后面 {n} 字没有显示，全文请到「渠道与数据」里打开看）"
    keep = max(0, room - len(suffix) - 8)
    return head + full[:keep] + suffix.format(n=len(full) - keep)


def chat_id_for(kind: str, item_id: Any) -> str:
    return f"outbound:{kind}:{item_id}"[:80]


async def gate(kind: str, item_id: Any, text: str, *, uid: int | None, note: str = "",
               force_reason: str = "") -> dict[str, Any]:
    """{"ok": True} 放行（"approved": 单号 = 用掉了一张批过的单）；{"ok": False, "ticket", "reason"} 已提交审批不发；{"ok":
    False, "error"} 判不了（建单失败等）→ 不发（宁可少发一封，绝不绕过风控）。note：写进审批单开头的一句说明（短信 =
    号码数 / 模板名），让老板批之前看得到这批发给多少人。force_reason：调用方按**系统里的数字**另有一条必须先审批的理
    由（如自动催收所催金额达到大额审批线——模板里的金额不带货币符号，`risk_check` 的金额线认不出）。只在 `risk_check`
    没命中时才用它，只会多拦、不会少拦；不传 = 与原来逐字节一样。`risk_check` 判定一字不改。"""
    from poc_pharma.shared.risk_control import risk_check
    full = (text or "").replace("\x00", "")
    hit, reason = risk_check(full)          # 全文（原来只看前 2000 字）
    if not hit and force_reason:
        hit, reason = True, str(force_reason)[:300]
    if not hit:
        return {"ok": True}
    body = approval_text(full, note)        # 带全文核对码：核销时全文差一个字就对不上
    from poc_pharma.shared import approval_gate
    cid = chat_id_for(kind, item_id)
    try:
        done = await approval_gate.consume_approved(cid, body)
    except Exception:  # noqa: BLE001
        done = None
    if done:
        return {"ok": True, "approved": int(done.get("ticket_id") or 0)}
    try:
        ticket = await approval_gate.submit(cid, AGENT, body, reason,
                                            payload={"kind": kind, "item": str(item_id)}, requester_uid=uid)
    except Exception as exc:  # noqa: BLE001
        print(f"[outbound] 建审批单失败(不发): {type(exc).__name__}")
        return {"ok": False, "error": "approval_failed", "reason": reason}
    return {"ok": False, "ticket": int(ticket), "reason": reason}


async def on_decided(row: dict[str, Any], *, approved: bool, by: str) -> None:
    """批 / 驳后通知经办人本人（通知中心点名·不进全企业）。绝不抛。"""
    try:
        import json
        p = row.get("payload")
        if isinstance(p, (str, bytes)):
            p = json.loads(p)
        kind = str((p or {}).get("kind") or "") if isinstance(p, dict) else ""
        uid = row.get("requester_uid")
        if not uid:
            return
        what = KIND_CN.get(kind, "对外内容")
        t = int(row.get("ticket_id") or 0)
        page = PAGE_CN.get(kind, "渠道与数据")
        text = (f"你提交的对外{what}（审批单 #{t}）已获批准，请回到「{page}」找到这一{'封' if kind in ('email', 'dunning') else '条'}，"
                "再点一次「发送」；内容如有改动需要重新审批。") if approved else (
                f"你提交的对外{what}（审批单 #{t}）未获批准，没有发出。")
        # D3-2：自动催收那一封（审批单开头的说明带「·自动发送」）——批了系统下一轮自己发，不用人再点（邮件 / 短信与人工催收的回执逐字不变）
        if kind == "dunning" and "·自动发送〕" in str(row.get("task_text") or ""):
            text = (f"自动催收邮件（审批单 #{t}）已获批准，系统会在下一次经营检查时自动发出这一封（只发一次）；"
                    f"想现在就发，也可以到「{page}」的「应收」栏打开这一封点「发送」。") if approved else (
                    f"自动催收邮件（审批单 #{t}）未获批准，这一封不会发出。")
        from poc_pharma.shared import secretary_outbox
        await secretary_outbox.notify_secretary(text, AGENT, eid=row.get("enterprise_id"), to_uid=int(uid))
    except Exception as exc:  # noqa: BLE001
        print(f"[outbound] 审批回执失败(忽略): {type(exc).__name__}")
