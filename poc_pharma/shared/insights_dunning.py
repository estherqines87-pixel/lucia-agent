"""ERP 之上的经营增值（C8-3）·应收催收：按账龄与优先级（insights_core.aging·确定性）挑客户，AI 起草催收消息（按客户语言），
**默认只起草**；发出去走现有对外发送单——与邮件 / 短信同一道闸：

  起草 → 人在确认卡里看到收件人 / 主题 / 正文原样 → 拿只对这一版内容有效 10 分钟的确认令牌 → 点发送 →
  价格红线（compute_guard.outbound_ok：宽名单读不到 / 受管制名 + 数字 / rx_scrub 会改动 → 不发）→
  Nova 风控（outbound_approval.gate·risk_check 原样·命中先落「对外发送」审批单·内容核对码＝全文差一个字就对不上）→
  用本企业接入的邮箱发出（channels/email_box·没接入就只能「复制后自己发，发完点我已发出」）。
  · AI 写的稿里出现事实里没有的数字、或者许了折扣 / 减免 / 延期这类承诺（那得人定）→ 不用，换固定模板；
  · 发之前问一句业务全景（C1 bizview）：别的系统显示已经付了 → 不起草、不发，先核对；
  · 自动发送（FF_DUNNING_AUTO_SEND·**出厂开**）：会给客户的客户发邮件，所以保险一道不少
    ① 只有本企业接入了自己的邮箱（单企业实例 + 配齐 + 开着 + 有加密钥匙）才会发；我方托管的多企业环境永远不自动发；
    ② 只对「人发过一次、记下了收件邮箱」的客户（邮箱加密存·只在开着时记），高 / 中优先级、14 天内没催过；
       自动发的稿**固定用模板**（不调模型·没有人看过的 AI 稿不会发出去）；
    ③ 照样过同一道价格红线与风控闸（`risk_check` 一字不改·命中落审批单不发）；另外按**系统里的应收合计**判一次大额审批线
       （模板里的金额不带货币符号，`risk_check` 的金额线认不出）——达到线、或金额显示不出来 → 每封先审批，批了下一轮才发；
    ④ 每封发出前问一次自动化熔断（action_risk「dunning_auto_send」·对外消息类上限 / 暂停 / 紧急锁定），发完记 AI 工作日志；
       每家企业每天最多 DUNNING_AUTO_DAILY_CAP（默认 5）封；
    ⑤ **首封提醒 + 24 小时可关窗口**：第一次有客户够条件时一封都不发，先只点名告诉老板「首封最早什么时候发给谁、去哪关」，
       满 24 小时（DUNNING_AUTO_FIRST_WAIT_H·只能更长）之后的那一轮才开始发；提醒没送到任何一位老板 = 窗口不起算 = 不发；
       关掉再打开 → 重新提醒、重新等 24 小时。
    ⑥**付了钱的客户不被反复催**：
       · 应收数据太旧不发：这份应收最近一次更新（导入应收余额表的时间 / 业务全景里发票的最近更新 / 本机订单最近一次有人
         标回款或导入收款流水）超过 DUNNING_AUTO_DATA_MAX_AGE_DAYS（默认 14 天）、或判断不了 → 整轮一封不发，只告诉老板；
       · 同一位客户最多自动催 DUNNING_AUTO_MAX_PER_CUSTOMER（2）次，之后只提醒老板和经理人工跟进。计数怎么重来：
         这位客户从应收里消失过（付清了 / 新导入的表里没有他）、人亲手给他发了一封（确认卡发送或「我已发出」）、
         或现在欠的单据和之前自动催的那几笔单号完全对不上（是新的一批）。只是重新导入而他还在表里、还是那几笔 → 不重来；
       · 每轮发完的通知写明发给了谁（邮箱打码）；
       · 发信一时失败：下一轮（约 DUNNING_SEND_RETRY_MIN 分钟后）重试，同一封最多试 DUNNING_SEND_ATTEMPTS（3）次；
         试满了告诉老板。老板批过的那一封没发出去 → 这张批准记在稿子上（内容与收件人不改·7 天内），再发不用重新审批。
    ⑦**发之前再看一眼、发不出去就停**：
       · 上一轮留下的那一封（等审批 / 等重试）真正发出前，和起草时一样再问一次业务全景「是不是已经付了」——已付 → 不发、
         这份稿放弃（稿上记原因）并告诉老板与经理；应收数据太旧的那道闸在任何发送之前，对这一封同样成立；
       · 每一封真正发出前再读一次这位客户最新的催收稿：挑人之后被人动过（刚发了一封 / 重新起草 / 改了 / 放弃了）→ 这一轮不碰他；
       · 发信失败按「谁的问题」分四种（_fail_class）：
         ① 自己这个邮箱的问题（登录失败 / 连不上 / TLS 握手失败 / 还没轮到收件人就断了）→ **整轮暂停**：这一轮后面的客户不再试，
            不记到任何客户头上（不算失败次数、不停、不占「最多 2 次」），只告诉老板一次；之后每轮开头先探一次发信服务器，
            通了自动继续（留着的那一封照常重发），不用人逐位恢复；
         ② 对方明确且永久的拒收（5xx：地址不存在 / 被对方策略拒绝）→ 不重试，这位客户的自动催收停下来；
         ③ 对方临时拒绝（4xx：邮箱满 / 灰名单 / 稍后再试）或到了收件人那一步之后连接中断 → 有限次重试，试满才按客户停；
         ④ 正文交出去之后连接才断（对方可能已收到）→ 不重试、按自动催过一次计。
       · 按客户停（记在联系邮箱记录的 auto_stop 上）= 不再每 14 天重来一轮，只告诉老板一次（哪位客户、原因类别、去哪处理）；
         有人亲手给他发过一次（确认卡发送 / 「我已发出」）才重新开始。
  · 人点「发送」的催收邮件与自动发送同口径：所催金额达到大额审批线 / 金额显示不出来 → 同样先审批（F3·`risk_check` 一字不改）。
**永远不改应收金额、不动钱**——金额只来自系统数据，AI 碰不到。只老板 + 经理（经营数据可见范围）。
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from poc_pharma.shared import byline
from poc_pharma.shared import insights_core as core
from poc_pharma.shared.content_pack import text as content_text

KIND = "dunning"
CONTACT_KIND = "dunning_contact"
AUTO_KIND = "dunning_auto"            # 自动发送的状态（每家企业一份：首封提醒发没发、最早什么时候能发）
AUTO_ACTION = "dunning_auto_send"     # action_risk 登记的动作名（熔断类别：对外消息）
AGENT = "dunning"
LANGS = ("zh", "en", "ms")
SENDABLE = ("draft", "approval", "failed")
_CJK = re.compile(r"[一-鿿]")
_EMAIL = re.compile(r"^[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,190}\.[A-Za-z]{2,24}$")
_PROMISE = re.compile(r"折扣|打折|减免|免除|免息|延期|宽限|优惠|返点|discount|waive|waiver|extension|rebate|diskaun|pengecualian"
                      r"|lanjutan tempoh", re.I)

MSG = {
    "not_found": "这位客户现在没有要催的应收（可能已经付了或数据更新了）",
    "no_draft": "没有这份催收稿",
    "paid_elsewhere": "别的系统显示这位客户可能已经付了款，先核对清楚再催（这次没有起草）",
    "state": "这份稿现在不能发（可能已经发出或已放弃）",
    "bad_to": "收件邮箱格式不对（一次只能填一个邮箱）",
    "token": "确认已过期或内容已改动，请重新打开确认卡再发送",
    "rx": "稿子里有受管制品类的名字和数字，依规不能发出（请删掉相关内容后再试）",
    "no_channel": "本企业还没接入邮箱，系统发不了：请复制内容自己发给客户，发完点「我已发出」",
    "approval": "这封里有需要审批的内容，已提交审批单；批准后回到这里再点一次「发送」",
    "approval_failed": "风控审批单没建成，这次没有发出，请稍后再试",
    "sent": "已发出",
    "send_failed": "发送没有成功，请稍后再试（稿子还在）",
    "send_unsure": "发送结果不确定：邮件交给对方服务器之后连接断开了，对方可能已经收到。请先向对方确认，再决定要不要重发（稿子还在）",
    "too_long": "内容太长了",
}

SUBJECT = {"zh": "关于未结款项的提醒（{customer}）", "en": "Payment reminder – {customer}",
           "ms": "Peringatan pembayaran – {customer}"}
_TONE_ZH = {
    "gentle": "{customer}您好：\n\n我们核对账目时看到，贵司还有 {count} 笔款项尚未结清{amount}，其中最早的一笔已经 {days} 天。"
              "如果已经安排付款，请忽略这条提醒；如有疑问，欢迎随时联系我们核对。\n\n谢谢！\n{company}",
    "firm": "{customer}您好：\n\n贵司有 {count} 笔款项尚未结清{amount}，其中最早的一笔已逾期 {days} 天。"
            "麻烦尽快安排付款，或回复告诉我们预计的付款时间；如账目有出入，也请告诉我们一起核对。\n\n谢谢！\n{company}",
    # 没有到期日（days 是开单至今的天数）：不说「逾期」——对方账期可能还没到（ai 第 7 条）
    "firm_issued": "{customer}您好：\n\n贵司有 {count} 笔款项尚未结清{amount}，其中最早的一笔开单已 {days} 天。"
                   "麻烦安排付款，或回复告诉我们预计的付款时间；如账目有出入、或还没到约定的付款期，也请告诉我们一起核对。\n\n谢谢！\n{company}",
    "final": "{customer}您好：\n\n贵司有 {count} 笔款项尚未结清{amount}，其中最早的一笔已经超过 90 天（{days} 天）。"
             "请尽快与我们联系确认付款安排；如果已经付款，请把付款凭证发给我们核对。\n\n谢谢！\n{company}",
}
_TONE_EN = {
    "gentle": "Dear {customer},\n\nWhile reviewing our accounts we noticed {count} unpaid item(s){amount}; the earliest is {days} days old. "
              "If payment is already on its way, please disregard this note. If anything looks wrong, just let us know.\n\n"
              "Thank you,\n{company}",
    "firm": "Dear {customer},\n\nThere are {count} unpaid item(s){amount}; the earliest is {days} days overdue. "
            "Could you arrange payment soon, or let us know when we can expect it? If our records differ from yours, "
            "please tell us so we can check together.\n\nThank you,\n{company}",
    "firm_issued": "Dear {customer},\n\nThere are {count} unpaid item(s){amount}; the earliest was issued {days} days ago. "
                   "Could you arrange payment, or let us know when we can expect it? If our records differ from yours, "
                   "or the agreed payment date has not yet arrived, please tell us so we can check together.\n\nThank you,\n{company}",
    "final": "Dear {customer},\n\nThere are {count} unpaid item(s){amount}; the earliest is more than 90 days old ({days} days). "
             "Please contact us soon to confirm the payment arrangement. If you have already paid, please send us the "
             "payment record so we can match it.\n\nThank you,\n{company}",
}
_TONE_MS = {
    "gentle": "Tuan/Puan {customer},\n\nSemasa menyemak akaun, kami dapati terdapat {count} bayaran yang belum dijelaskan{amount}; "
              "yang paling awal sudah {days} hari. Jika bayaran sudah diatur, sila abaikan peringatan ini. Jika ada "
              "percanggahan, sila maklumkan kepada kami.\n\nTerima kasih,\n{company}",
    "firm": "Tuan/Puan {customer},\n\nTerdapat {count} bayaran yang belum dijelaskan{amount}; yang paling awal sudah tertunggak "
            "{days} hari. Mohon atur bayaran secepat mungkin, atau maklumkan tarikh jangkaan bayaran. Jika rekod kami "
            "berbeza, sila maklumkan supaya kita boleh semak bersama.\n\nTerima kasih,\n{company}",
    "firm_issued": "Tuan/Puan {customer},\n\nTerdapat {count} bayaran yang belum dijelaskan{amount}; yang paling awal "
                   "dikeluarkan {days} hari lalu. Mohon atur bayaran, atau maklumkan tarikh jangkaan bayaran. Jika rekod kami "
                   "berbeza, atau tarikh bayaran yang dipersetujui belum tiba, sila maklumkan supaya kita boleh semak bersama."
                   "\n\nTerima kasih,\n{company}",
    "final": "Tuan/Puan {customer},\n\nTerdapat {count} bayaran yang belum dijelaskan{amount}; yang paling awal sudah melebihi "
             "90 hari ({days} hari). Sila hubungi kami secepat mungkin untuk mengesahkan aturan bayaran. Jika sudah dibayar, "
             "sila hantar bukti bayaran kepada kami untuk disemak.\n\nTerima kasih,\n{company}",
}
_OVERDUE = re.compile(r"逾期|超期|过期|逾時|overdue|past[\s-]*due|tertunggak|lewat tempoh", re.I)
TEMPLATES = {"zh": _TONE_ZH, "en": _TONE_EN, "ms": _TONE_MS}
AMOUNT_PART = {"zh": "，合计 {total}", "en": " totalling {total}", "ms": " berjumlah {total}"}


class DunningError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message, self.status = message, status


def _now() -> datetime:
    return datetime.now(UTC)


def guess_lang(customer: str) -> str:
    """按客户名猜语言（有汉字 → 中文；否则英文）。人在界面上可以改成马来文 / 英文 / 中文。"""
    return "zh" if _CJK.search(customer or "") else "en"


def tone_of(bucket: str) -> str:
    return "final" if bucket == "90+" else ("firm" if bucket == "61-90" else "gentle")


def days_basis(row: dict[str, Any]) -> str:
    """最久那一笔的天数是怎么来的：有到期日 → "due"（逾期天数）；没有 → "issued"（开单至今的天数·不能说成逾期）。
    账龄（insights_core.aging）每一笔带 due / days；最久的那几笔里只要有一笔带到期日就算 "due"。读不出 → "issued"（从严）。"""
    top = row.get("max_days")
    for r in row.get("refs") or []:
        if r.get("days") == top and r.get("due"):
            return "due"
    return "issued"


def facts_of(row: dict[str, Any], company: str) -> dict[str, Any]:
    """催收稿能用的全部事实（金额被价格红线藏了 → 不给金额）。days_basis：days 是逾期天数（due）还是开单天数（issued）。"""
    refs = [{"ref": r.get("ref"), "days": r.get("days"), **({"amount": r["amount"]} if r.get("amount") else {})}
            for r in (row.get("refs") or [])[:3]]
    return {"customer": row.get("customer"), "count": row.get("count"), "days": row.get("max_days"),
            "bucket": row.get("bucket"), "total": None if row.get("hidden") else row.get("total"), "refs": refs,
            "company": company, "days_basis": days_basis(row)}


def template_text(lang: str, facts: dict[str, Any]) -> tuple[str, str]:
    lg = lang if lang in LANGS else "zh"
    amount = AMOUNT_PART[lg].format(total=facts["total"]) if facts.get("total") else ""
    tone = tone_of(str(facts.get("bucket") or ""))
    if tone == "firm" and facts.get("days_basis") != "due":
        tone = "firm_issued"                    # 没有到期日：只说开单已 N 天（三语模板里只有 firm 这一档写「逾期」）
    body = TEMPLATES[lg][tone].format(
        customer=facts.get("customer") or "", count=facts.get("count") or 1, amount=amount, days=facts.get("days") or 0,
        company=facts.get("company") or "")
    return SUBJECT[lg].format(customer=facts.get("customer") or ""), body.rstrip()


async def _ai_text(eid: Any, lang: str, facts: dict[str, Any]) -> tuple[str, str] | None:
    """请 AI 按客户语言起草（事实全部由系统给定）。编数 / 许承诺 / 碰受管制品 → None（用模板）。"""
    import json

    from poc_pharma.shared import biz_llm, compute_guard
    lang_cn = {"zh": "简体中文", "en": "English", "ms": "Bahasa Melayu"}[lang]
    material, _t = biz_llm.as_material(json.dumps(facts, ensure_ascii=False, default=str), limit=4000)
    system = content_text("business.dunning_sys").format(lang_cn=lang_cn)
    res = await biz_llm.structure(eid, system, material, purpose=AGENT, max_tokens=900, tag="facts")
    if not res:
        return None
    subj, body = str(res.get("subject") or "").strip()[:200], str(res.get("body") or "").strip()[:4000]
    if not body or not subj:
        return None
    if core.invented_numbers(f"{subj}\n{body}", facts) or _PROMISE.search(f"{subj}\n{body}"):
        _audit("dunning_ai_rejected", eid=eid)
        return None
    if facts.get("days_basis") != "due" and _OVERDUE.search(f"{subj}\n{body}"):
        _audit("dunning_ai_rejected", eid=eid, why="overdue_without_due_date")     # 开单天数被写成逾期 → 不用，换模板
        return None
    if not await compute_guard.outbound_ok(body, context=[subj]):
        return None
    return subj, body


# ═══════════════════════════ 存取 ═══════════════════════════
def view(doc: dict[str, Any]) -> dict[str, Any]:
    d = doc.get("data") or {}
    return {"id": doc["id"], "customer_key": doc.get("ref"), "status": doc.get("status"),
            **{k: d.get(k) for k in ("customer", "lang", "subject", "text", "written_by", "ticket", "by", "at", "sent_at",
                                     "sent_to", "sent_by", "auto", "auto_draft", "facts")},
            # 署名的账号号：只给 byline.show() 现查用（删了账号的显示「已离开的同事」），show() 用完即去掉、不出接口
            **{k: d[k] for k in ("by_uid", "sent_by_uid") if d.get(k) is not None}}


async def shown(v: dict[str, Any]) -> dict[str, Any]:
    """视图出接口前过一遍署名（shared/byline）。"""
    await byline.show(v)
    return v


async def _latest(eid: Any, key: str) -> dict[str, Any] | None:
    from poc_pharma.shared import biz_store
    docs = await biz_store.store().list(KIND, eid, ref=key[:80], limit=5)
    return docs[0] if docs else None


async def _row_for(eid: Any, key: str) -> dict[str, Any]:
    from poc_pharma.shared import insights
    snap = await insights.snapshot(eid)
    row = next((r for r in snap["aging"].get("customers") or [] if r.get("key") == key), None)
    if row is None:
        raise DunningError(MSG["not_found"], 404)
    return dict(row)


async def paid_elsewhere(eid: Any, row: dict[str, Any]) -> bool:
    """催之前问一句业务全景：别的系统是不是显示这位客户已经付了。起草（draft）与自动轮发留存稿之前用的是同一个判断。"""
    from poc_pharma.shared import insights_data
    return bool(await insights_data.bizview_paid(eid, str(row.get("customer") or ""),
                                                 [str(r.get("ref") or "") for r in row.get("refs") or []]))


async def draft(eid: Any, user: dict[str, Any], key: str, *, lang: str = "", use_ai: bool = True,
                auto: bool = False) -> dict[str, Any]:
    """给一位客户起草催收稿（同一位客户已有没发的稿 → 覆盖成新的一版）。auto = 自动发送那一轮起的稿（标 auto_draft：
    这份稿不管之后由谁点发送，都按系统里的应收合计判大额审批线；人重新起草 = 新的一版、不带这个标）。"""
    from poc_pharma.shared import biz_store, insights_data
    row = await _row_for(eid, key)
    if await paid_elsewhere(eid, row):
        raise DunningError(MSG["paid_elsewhere"], 409)
    lg = lang if lang in LANGS else guess_lang(str(row.get("customer") or ""))
    facts = facts_of(row, await insights_data.enterprise_name(eid))
    got = await _ai_text(eid, lg, facts) if use_ai else None
    subj, body = got or template_text(lg, facts)
    data = {"customer": row.get("customer"), "lang": lg, "subject": subj, "text": body,
            "written_by": "ai" if got else "template", "facts": facts,
            "by": byline.name_of(user), "by_uid": user.get("user_id"),
            "at": _now().isoformat()}
    if auto:
        data["auto_draft"] = True
    cur = await _latest(eid, key)
    if cur and cur.get("status") in SENDABLE:
        await biz_store.store().update(KIND, eid, cur["id"], {"status": "draft", "data": data})
        did = int(cur["id"])
    else:
        did = await biz_store.store().insert(KIND, eid, data, status="draft", ref=key[:80],
                                             owner_uid=int(user.get("user_id") or 0) or None)
    _audit("dunning_drafted", eid=eid, id=did, ai=bool(got), lang=lg)
    return await shown(view(await biz_store.store().get(KIND, eid, did) or {"id": did, "data": data, "status": "draft", "ref": key}))


async def get(eid: Any, did: int) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    doc = await biz_store.store().get(KIND, eid, int(did))
    if not doc:
        raise DunningError(MSG["no_draft"], 404)
    return dict(doc)


async def edit(eid: Any, user: dict[str, Any], did: int, subject: str, text: str) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    doc = await get(eid, did)
    if doc.get("status") not in SENDABLE:
        raise DunningError(MSG["state"], 409)
    if len(subject) > 200 or len(text) > 4000:
        raise DunningError(MSG["too_long"])
    d = dict(doc.get("data") or {})
    d.update(subject=subject.strip(), text=text.strip(), written_by="human",
             **byline.stamp(user, "edited_by"), at=_now().isoformat())
    await biz_store.store().update(KIND, eid, doc["id"], {"status": "draft", "data": d})
    return await shown(view(await get(eid, did)))


async def discard(eid: Any, did: int) -> None:
    from poc_pharma.shared import biz_store
    doc = await get(eid, did)
    if doc.get("status") not in SENDABLE:
        raise DunningError(MSG["state"], 409)
    await biz_store.store().update(KIND, eid, doc["id"], {"status": "discarded"})


async def mark_sent(eid: Any, user: dict[str, Any], did: int) -> dict[str, Any]:
    """人自己复制发出去了：只记一笔（系统没发任何东西）。"""
    from poc_pharma.shared import biz_store
    doc = await get(eid, did)
    if doc.get("status") not in SENDABLE:
        raise DunningError(MSG["state"], 409)
    d = dict(doc.get("data") or {})
    d.update(sent_at=_now().isoformat(), **byline.stamp(user, "sent_by"), sent_to="")
    await biz_store.store().update(KIND, eid, doc["id"], {"status": "manual_sent", "data": d},
                                   expect_status=str(doc.get("status")))
    await _count_reset(eid, str(doc.get("ref") or ""), "human_marked_sent")
    _audit("dunning_manual_sent", eid=eid, id=int(did))
    return await shown(view(await get(eid, did)))


# ═══════════════════════════ 发送：确认卡 → 价格红线 → 风控审批 → 邮箱 ═══════════════════════════
_PROC_KEY = secrets.token_bytes(32)


def _key() -> bytes:
    try:
        from poc_pharma.shared import field_crypto
        k = field_crypto.subkey("dunning-send-confirm")
        if k:
            return k
    except Exception:  # noqa: BLE001
        pass
    return _PROC_KEY


def make_token(did: int, uid: Any, to: str, subject: str, body: str, now: float | None = None) -> str:
    ts = int(now if now is not None else time.time())
    digest = hashlib.sha256(f"{to}\n{subject}\n{body}".encode()).hexdigest()
    mac = hmac.new(_key(), f"{ts}|{int(did)}|{uid}|{digest}".encode(), hashlib.sha256)
    return f"{ts}.{mac.hexdigest()[:40]}"


def check_token(token: str, did: int, uid: Any, to: str, subject: str, body: str, now: float | None = None) -> bool:
    """确认令牌只对「这个人 × 这一份稿 × 这一版收件人 / 主题 / 正文」有效，10 分钟过期。"""
    ts_s, _, mac = str(token or "").partition(".")
    if not ts_s.isdigit() or not mac:
        return False
    t = now if now is not None else time.time()
    if not (0 <= t - int(ts_s) <= 600):
        return False
    want = make_token(did, uid, to, subject, body, now=int(ts_s)).partition(".")[2]
    return hmac.compare_digest(want, mac)


def channel_ready() -> bool:
    try:
        from poc_pharma.channels import email_api
        return bool(email_api.runnable())
    except Exception:  # noqa: BLE001
        return False


def _clean_to(to: str) -> str:
    t = str(to or "").strip()
    if not _EMAIL.match(t):
        raise DunningError(MSG["bad_to"])
    return t


def mask_to(addr: str) -> str:
    user, _, dom = (addr or "").partition("@")
    return f"{user[:2]}•••@{dom}" if dom else "•••"


async def preview(eid: Any, user: dict[str, Any], did: int, to: str) -> dict[str, Any]:
    from poc_pharma.shared import compute_guard
    from poc_pharma.shared.risk_control import risk_check
    doc = await get(eid, did)
    if doc.get("status") not in SENDABLE:
        raise DunningError(MSG["state"], 409)
    t = _clean_to(to)
    d = doc.get("data") or {}
    subj, body = str(d.get("subject") or ""), str(d.get("text") or "")
    hit, reason = risk_check(f"{subj}\n{body}")
    if not hit:                                         # F3：人工起的稿同口径（按系统里的应收合计判大额审批线）
        force = amount_hold_reason(eid, d.get("facts") or {}, auto=bool(d.get("auto_draft")))
        if force:
            hit, reason = True, force
    return {"to": t, "subject": subj, "body": body, "risk": {"hit": hit, "reason": reason},
            "rx_blocked": not await compute_guard.outbound_ok(body, context=[subj]), "channel_ready": channel_ready(),
            "token": make_token(did, user.get("user_id"), t, subj, body)}


def build_message(to: str, subject: str, body: str, *, auto: bool = False) -> Any:
    import email.utils
    from email.message import EmailMessage

    from poc_pharma.channels import base, email_box
    msg = EmailMessage()
    sender = email_box.mailbox()
    name = base.env("EMAIL_FROM_NAME")
    msg["From"] = email.utils.formataddr((name, sender)) if name else sender
    msg["To"] = to
    msg["Subject"] = subject.replace("\r", " ").replace("\n", " ")
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid(domain=(sender.rsplit("@", 1)[-1] or None) if "@" in sender else None)
    msg["Auto-Submitted"] = "auto-generated" if auto else "no"
    msg.set_content(body)
    return msg


async def send(eid: Any, user: dict[str, Any], did: int, to: str, token: str, *, auto: bool = False) -> dict[str, Any]:
    from poc_pharma.shared import biz_store, compute_guard, outbound_approval
    doc = await get(eid, did)
    st = str(doc.get("status") or "")
    if st not in SENDABLE:
        raise DunningError(MSG["state"], 409)
    t = _clean_to(to)
    d = dict(doc.get("data") or {})
    subj, body = str(d.get("subject") or ""), str(d.get("text") or "")
    uid = user.get("user_id")
    if not auto and not check_token(token, did, uid, t, subj, body):
        raise DunningError(MSG["token"], 409)
    if not channel_ready():
        raise DunningError(MSG["no_channel"], 409)
    if not await compute_guard.outbound_ok(body, context=[subj]):
        _audit("dunning_rx_blocked", eid=eid, id=int(did))
        raise DunningError(MSG["rx"], 409)
    # D3-2 + F3：催收邮件另按系统里的应收合计判大额审批线——达到线 / 金额显示不出来 → 先审批（risk_check 命中时照旧用它的理
    # 由）。自动发的与人点发送的同口径。自动起的稿在审批单开头的说明里带「自动发送」（两种点法写得一样，批过的那张才核销得
    # 上；批完的回执据此写「系统下一轮自己发」）。
    is_auto = bool(auto or d.get("auto_draft"))
    force = amount_hold_reason(eid, d.get("facts") or {}, auto=is_auto)
    note = f"催收邮件·收件人 {mask_to(t)}" + ("·自动发送" if is_auto else "")
    # Y-7：上一次老板批过、但信没发出去（邮箱一时不通）→ 批准记在稿子上；内容与收件人一字没改、7 天内 → 不用重新审批
    carried = _carry_ticket(d, f"{subj}\n{body}", note, t)
    d.pop("approved_carry", None)
    d.pop("unsure", None)
    d.pop("fail_class", None)
    if carried:
        g: dict[str, Any] = {"ok": True, "approved": carried}
    else:
        g = await outbound_approval.gate("dunning", did, f"{subj}\n{body}", uid=int(uid) if uid else None,
                                         note=note, force_reason=force)
    if not g.get("ok"):
        if g.get("ticket"):
            d["ticket"] = int(g["ticket"])
            await biz_store.store().update(KIND, eid, doc["id"], {"status": "approval", "data": d})
            return {"status": "approval", "ticket": int(g["ticket"]), "reason": g.get("reason", ""), "note": MSG["approval"]}
        return {"status": "failed", "note": MSG["approval_failed"]}
    d.update(sent_at=_now().isoformat(), sent_to=mask_to(t), **byline.stamp(user, "sent_by"),
             auto=auto)
    if not await biz_store.store().update(KIND, eid, doc["id"], {"status": "sent", "data": d}, expect_status=st):
        raise DunningError(MSG["state"], 409)           # 并发点两下 / 两个人同时点：只发一次
    from poc_pharma.channels import email_box
    res = await email_box.send(build_message(t, subj, body, auto=auto))
    ok, why = bool(res[0]), str(res[1])
    if not ok:
        # Y-7：没发出去就不留「已发出」的时间（原来留着 = 这位客户 14 天内不再催）；记第几次失败，自动轮据此有限次重试
        for k in ("sent_at", "sent_to", "sent_by", "auto"):
            d.pop(k, None)
        # R2：这次失败是谁的问题（_fail_class）。自己邮箱的问题不算这位客户的一次失败（不加次数）；
        # 正文交给对方服务器之后连接才断 = 对方可能已经收到（不是「确定没发出」）——记在稿上：自动轮不重试、按催过一次计
        cls = _fail_class(res)
        unsure = cls == "unsure"
        d.update(send_error=why, fail_class=cls, failed_at=_now().isoformat(),
                 fail_n=int(d.get("fail_n") or 0) + (0 if cls == "mailbox" else 1))
        if unsure:
            d["unsure"] = True
        if g.get("approved"):                          # 这一封是老板批过的：审批单已核销，把批准记在稿子上（不白批）
            d["approved_carry"] = {"ticket": int(g["approved"]), "fp": _carry_fp(f"{subj}\n{body}", note, t),
                                   "at": _now().isoformat()}
        await biz_store.store().update(KIND, eid, doc["id"], {"status": "failed", "data": d})
        _audit("dunning_send_failed", eid=eid, id=int(did), kind=why, tries=d["fail_n"], approved=g.get("approved") or 0,
               unsure=unsure)
        out: dict[str, Any] = {"status": "failed", "note": MSG["send_unsure" if unsure else "send_failed"],
                               "fail_n": d["fail_n"], "approved": int(g.get("approved") or 0), "kind": why, "class": cls}
        if unsure:
            out["unsure"] = True
        return out
    await remember_contact(eid, str(doc.get("ref") or ""), t)
    if not auto:                                       # 人亲手发了一封 = 人接手了：自动催的次数重新算
        await _count_reset(eid, str(doc.get("ref") or ""), "human_sent")
    _audit("dunning_sent", eid=eid, id=int(did), auto=auto, approved=g.get("approved") or 0)
    return {"status": "sent", "note": MSG["sent"]}


# ═══════════════════════════ 自动发送（出厂开·D3-2）═══════════════════════════
def auto_on(eid: Any) -> bool:
    try:
        from poc_pharma.shared import insights, runtime_flags
        return runtime_flags.is_on_for(eid, insights.AUTO_SEND_FLAG)
    except Exception:  # noqa: BLE001
        return False


def first_wait_hours() -> int:
    """首封提醒之后至少等多久才开始自动发（默认 24 小时·env 只能调得更长）。"""
    import os
    try:
        return max(24, min(720, int(os.getenv("DUNNING_AUTO_FIRST_WAIT_H") or 24)))
    except ValueError:
        return 24


def amount_cny(facts: dict[str, Any]) -> float | None:
    """系统里这位客户的应收合计折成人民币（只用来和大额审批线比·宁可略高估）。金额被藏 / 读不出 → None。
    币种 = 本实例的计价币种（shared/money）；汇率读风控那张表（只读常量·不碰判定）；表里没有的币种按表里最大的汇率算。"""
    raw = facts.get("total")
    if raw in (None, ""):
        return None
    try:
        v = float(str(raw).replace(",", ""))
    except ValueError:
        return None
    if v != v or v < 0:
        return None
    try:
        from poc_pharma.shared import money
        code = money.currency()
    except Exception:  # noqa: BLE001
        code = "CNY"
    if code in ("CNY", "RMB"):
        return v
    try:
        from poc_pharma.shared.risk_control import _FX
        fx = float(_FX.get(code) or max([1.0, *_FX.values()]))
    except Exception:  # noqa: BLE001
        fx = 10.0
    return v * fx


def amount_line(eid: Any) -> float:
    """这家企业此刻的大额审批线（env 值；老板在界面上调低过 → 用更低的·shared/risk_line）。"""
    from poc_pharma.shared import risk_line
    try:
        return float(risk_line.effective(risk_line.env_line(), int(eid) if eid is not None else None))
    except Exception:  # noqa: BLE001
        return float(risk_line.env_line())


def amount_hold_reason(eid: Any, facts: dict[str, Any], *, auto: bool = True) -> str:
    """这一封催收邮件要不要先审批（按系统里的数字·确定性）：达到大额审批线 / 金额显示不出来 → 理由；不用 → ""。
    auto 只决定理由开头怎么称呼（自动催收 / 催收邮件）；判定两种一样（F3·人工发送同口径）。"""
    amt = amount_cny(facts)
    line = amount_line(eid)
    what = "自动催收" if auto else "催收邮件"
    if amt is None:
        return f"{what}：这位客户的应收金额系统里显示不出来（依规隐藏或数据不全），须经老板审批后再发。"
    if amt >= line:
        return f"{what}：所催应收合计约 ¥{amt:,.0f}，达到大额审批线（¥{line:,.0f}），须经老板审批后再发。"
    return ""


# ═══════════════════════════ F3：批过的不白批 / 数据新旧 / 每位客户的自动次数 ═══════════════════════════
CARRY_DAYS = 7           # 与审批单的核销期同长


def _carry_fp(text: str, note: str, to: str) -> str:
    from poc_pharma.shared import outbound_approval
    return hashlib.sha256(f"{outbound_approval.approval_text(text, note)}\n{to}".encode()).hexdigest()


def _carry_ticket(d: dict[str, Any], text: str, note: str, to: str) -> int:
    """稿子上记着的「批过但没发出去」的那张单：内容、说明、收件人逐字相同且 7 天内 → 单号；否则 0（照常走审批闸）。"""
    c = d.get("approved_carry")
    if not isinstance(c, dict) or not c.get("ticket"):
        return 0
    if str(c.get("at") or "") < (_now() - timedelta(days=CARRY_DAYS)).isoformat():
        return 0
    if not hmac.compare_digest(str(c.get("fp") or ""), _carry_fp(text, note, to)):
        return 0
    try:
        return int(c["ticket"])
    except (TypeError, ValueError):
        return 0


def _env_clamp(name: str, default: int, lo: int, hi: int) -> int:
    import os
    try:
        return max(lo, min(hi, int(os.getenv(name) or default)))
    except ValueError:
        return default


def data_max_age_days() -> int:
    """应收数据最多多少天没更新还自动催（默认 14·可配 1~60）。"""
    return _env_clamp("DUNNING_AUTO_DATA_MAX_AGE_DAYS", 14, 1, 60)


def max_per_customer() -> int:
    """同一位客户最多自动催几次（默认 2·只能调成 1）。"""
    return _env_clamp("DUNNING_AUTO_MAX_PER_CUSTOMER", 2, 1, 2)


def send_attempts() -> int:
    """同一封自动催收邮件最多试几次（默认 3 = 首次 + 重试 2 次）。"""
    return _env_clamp("DUNNING_SEND_ATTEMPTS", 3, 1, 5)


def retry_minutes() -> int:
    """发信失败后多久再试（把下一次经营检查提前到这么多分钟之后·默认 30）。"""
    return _env_clamp("DUNNING_SEND_RETRY_MIN", 30, 15, 720)


AR_SOURCE_CN = {"imported": "导入的应收余额表", "bizview": "业务全景里的应收（进销存 / 财务软件同步来的）",
                "lucia": "Lucia 里没标回款的订单"}


def data_age(ar: Any) -> dict[str, Any]:
    """这份应收数据有多旧。ar = insights.snapshot 的 "ar"（{"source", "as_of"}·insights_data.ar_meta）。
    → {"source", "as_of", "age_days": 天数或 None, "max_days", "stale": bool}；读不出更新时间 = 判断不了 = 当作太旧（从严）。"""
    a = ar if isinstance(ar, dict) else {}
    out: dict[str, Any] = {"source": str(a.get("source") or ""), "as_of": str(a.get("as_of") or ""), "age_days": None,
                           "max_days": data_max_age_days(), "stale": True}
    raw = out["as_of"]
    if not raw:
        return out
    try:
        t = datetime.fromisoformat(raw)
    except ValueError:
        return out
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    out["age_days"] = max(0, (_now() - t).days)
    out["stale"] = out["age_days"] > out["max_days"]
    return out


def stale_text(age: dict[str, Any]) -> str:
    """告诉老板：应收数据太旧，自动催收这一轮没发，怎么恢复。"""
    src, n, mx = age.get("source"), age.get("age_days"), age.get("max_days")
    head = "自动催收先停一下，这一轮一封都没有发："
    if src == "imported":
        why = (f"应收余额表是 {n} 天前导入的（超过 {mx} 天没更新）" if n is not None else "应收余额表的导入时间读不到")
        how = "到「经营提醒」页重新导入最新的应收余额表之后，系统会自动继续。"
    elif src == "bizview":
        why = (f"进销存 / 财务软件同步来的应收已经 {n} 天没有更新（超过 {mx} 天）" if n is not None
               else "进销存 / 财务软件同步来的应收读不到更新时间")
        how = "同步恢复、或到「经营提醒」页导入最新的应收余额表之后，系统会自动继续。"
    elif src == "lucia":
        why = ("应收是按 Lucia 里没标回款的订单算的，而" + (f"最近 {n} 天" if n is not None else "一直")
               + f"没有任何回款记录（把订单标成已付、或导入收款流水对账）——超过 {mx} 天")
        how = "到「经营提醒」页导入最新的应收余额表、导入收款流水对账、或把已经收到钱的订单标成已付之后，系统会自动继续。"
    else:
        why = "应收数据的更新时间读不到"
        how = "到「经营提醒」页重新导入最新的应收余额表之后，系统会自动继续。"
    return f"{head}{why}，系统判断不了这些客户现在是不是还欠着，怕催到已经付了款的客户。{how}"


async def _stale_gate(eid: Any, age: dict[str, Any]) -> dict[str, Any] | None:
    """应收数据太旧 / 判断不了 → 这一轮不发，告诉老板（同一段时间只说一次·7 天后还旧再说一次）。新鲜 → None。"""
    from poc_pharma.shared import biz_store, insights
    doc = await _auto_doc(eid)
    d = dict((doc or {}).get("data") or {})
    if not age.get("stale"):
        if doc and d.get("stale_told_at"):             # 数据更新了：清掉记号，下次再旧重新告诉
            d.pop("stale_told_at", None)
            await biz_store.store().update(AUTO_KIND, eid, doc["id"], {"data": d})
        return None
    told = str(d.get("stale_told_at") or "")
    if told < (_now() - timedelta(days=7)).isoformat():
        try:
            n = int(await insights.notify_bosses(eid, stale_text(age)))
        except Exception:  # noqa: BLE001
            n = 0
        if n > 0:
            d["stale_told_at"] = _now().isoformat()
            if doc:
                await biz_store.store().update(AUTO_KIND, eid, doc["id"], {"data": d})
            else:
                await biz_store.store().insert(AUTO_KIND, eid, d, status="active")
    _audit("dunning_auto_stale_data", eid=eid, source=age.get("source"), age_days=age.get("age_days"))
    return {"skipped": "stale_data", "source": age.get("source"), "age_days": age.get("age_days")}


def _row_refs(row: dict[str, Any]) -> list[str]:
    """这位客户现在欠的单据号（最多 20 个·空的不算）。"""
    return sorted({str(r.get("ref") or "").strip()[:60] for r in row.get("refs") or []} - {""})[:20]


async def _contact_doc(eid: Any, key: str) -> dict[str, Any] | None:
    from poc_pharma.shared import biz_store
    docs = await biz_store.store().list(CONTACT_KIND, eid, ref=key[:80], limit=1)
    return docs[0] if docs else None


async def _count_auto(eid: Any, key: str, refs: list[str]) -> int:
    """自动发出了一封：这位客户的自动次数 +1，记下催的是哪几笔。返回现在的次数。"""
    from poc_pharma.shared import biz_store
    doc = await _contact_doc(eid, key) if key else None
    if not doc:
        return 0
    d = dict(doc.get("data") or {})
    d["auto_n"] = int(d.get("auto_n") or 0) + 1
    d["auto_refs"] = sorted(set(d.get("auto_refs") or []) | set(refs))[:40]
    d["auto_last"] = _now().isoformat()
    await biz_store.store().update(CONTACT_KIND, eid, doc["id"], {"data": d})
    return int(d["auto_n"])


HUMAN_RESETS = ("human_sent", "human_marked_sent")      # 人亲手发了一封（确认卡发送 / 「我已发出」）


async def _count_reset(eid: Any, key: str, why: str, doc: dict[str, Any] | None = None) -> bool:
    """这位客户的自动次数重新算（付清过 / 人接手了 / 换了一批单据）。没记过次数 → 什么都不做。绝不抛。
    「发不出去所以停了」（auto_stop·R2）只有人亲手发过一次才解除——付清过 / 换了一批单据不解除（邮箱的问题还在）。"""
    try:
        from poc_pharma.shared import biz_store
        doc = doc or (await _contact_doc(eid, key) if key else None)
        d = dict((doc or {}).get("data") or {})
        human = why in HUMAN_RESETS
        if not doc or not (d.get("auto_n") or d.get("capped_told") or (human and d.get("auto_stop"))):
            return False
        for k in ("auto_n", "auto_refs", "auto_last", "capped_told") + (("auto_stop",) if human else ()):
            d.pop(k, None)
        await biz_store.store().update(CONTACT_KIND, eid, doc["id"], {"data": d})
        _audit("dunning_auto_count_reset", eid=eid, why=why)
        return True
    except Exception:  # noqa: BLE001
        return False


# ── R2：发不出去就停（不再每 14 天重来一轮）──
STOP_KINDS = ("rejected", "busy", "network", "other")
# 给老板的那一条（每行一句·{x} = 哪几位客户、{n} = 数字——英 / 马词典里有同样的句型）
STOP_NOTE = {
    "head": "催收邮件没发出去：下面的客户，系统不再自动重试、也不会再自动给他发催收邮件，直到有人亲手给他发过一次。",
    "rejected": "{x}：对方的邮箱服务器拒收（收件地址可能不对或已停用），没有再试。请核对收件邮箱。",
    "busy": "{x}：连续 {n} 次被对方的邮箱服务器暂时拒收（对方邮箱可能已满或在限流）。请联系对方，或换一个收件邮箱。",
    "network": "{x}：连续 {n} 次发送失败（发送过程中连接中断）。",
    "other": "{x}：连续 {n} 次发送失败（原因不明，请检查邮箱设置）。",
    "how": "处理好之后，到「经营提醒」页的「应收」栏打开这位客户，手动发送一次；人发过之后，自动催收才会重新开始。",
    "carry": "其中你已经批准过的那一封，内容和收件人不改的话 {n} 天内不用重新审批。",
}
ROUND_NOTE = {
    "unsure": "发送结果不确定：{x}——邮件交给对方服务器之后连接断开了，对方可能已经收到。已按自动催过一次计，14 天内不再自动催。",
    "paid": "没有发、这份催收稿已放弃：{x}——别的系统显示可能已经付款，请先核对。",
}


# 自己这个邮箱出了问题（和发给谁无关）：整轮暂停，只告诉老板一次（按原因三句之一）
MAILBOX_NOTE = {
    "auth": "自动催收先停一下：公司邮箱登录失败（密码可能已过期或被改过），这一轮的催收邮件没有发。"
            "请更新邮箱设置里的密码；邮箱恢复后系统会自动继续，不用逐位客户重新操作。",
    "network": "自动催收先停一下：连不上公司邮箱的发信服务器，这一轮的催收邮件没有发。"
               "请检查邮箱设置和网络；邮箱恢复后系统会自动继续，不用逐位客户重新操作。",
    "other": "自动催收先停一下：公司邮箱的发信服务器没有接受这次发信（发件地址或邮箱设置可能有问题），这一轮的催收邮件没有发。"
             "请检查邮箱设置；邮箱恢复后系统会自动继续，不用逐位客户重新操作。",
}


def _fail_class(res: Any) -> str:
    """一次发信失败是谁的问题（res = email_box.send 的返回）：
    "unsure"  正文交出去之后才断开——对方可能已经收到；
    "mailbox" 自己这个邮箱的问题：登录失败，或者还没轮到收件人就失败了（连不上 / TLS 握手 / 发件人被拒）——和发给谁无关；
    "perm"    对方明确且永久的拒收（5xx；读不出拒绝码的也按这一种·从严 = 不重试）；
    "temp"    对方临时拒绝（4xx：邮箱满 / 灰名单 / 稍后再试）；
    "retry"   其它（到了收件人那一步之后连接中断 / 说不清的错）——和 "temp" 一样有限次重试。"""
    why = str(res[1]) if len(res) > 1 else ""
    if getattr(res, "handed_over", False):
        return "unsure"
    if why == "auth" or str(getattr(res, "stage", "") or "") in ("login", "mail"):
        return "mailbox"
    if why == "rejected":
        code = int(getattr(res, "code", 0) or 0)
        return "temp" if 400 <= code < 500 else "perm"
    return "retry"


def _stop_kind(cls: str, why: str) -> str:
    """按客户停的原因类别（给老板那一条按它分行）。"""
    if cls == "perm":
        return "rejected"
    if cls == "temp":
        return "busy"
    return "network" if why == "network" else "other"


def _gave_up(ld: dict[str, Any]) -> bool:
    """这份自动起的稿是不是已经不该再自动试了：对方明确且永久拒收（不重试），或者试满了次数。
    自己邮箱的问题（fail_class = mailbox）不算数——那种失败不加次数，邮箱通了照常重发。"""
    cls = str(ld.get("fail_class") or "")
    if cls == "mailbox":
        return False
    return cls == "perm" or int(ld.get("fail_n") or 0) >= send_attempts()


def _mailbox_kind(why: str) -> str:
    return why if why in ("auth", "network") else "other"


async def _mailbox_probe() -> tuple[bool, str]:
    """只登录发信服务器、不发任何东西：自己这个邮箱此刻通不通。→ (通, 失败类别)。探不了 = 当作还没通。"""
    try:
        from poc_pharma.channels import email_box
        res = await email_box.probe_send()
        return bool(res[0]), str(res[1])
    except Exception:  # noqa: BLE001
        return False, "other"


async def _mailbox_mark(eid: Any, why: str) -> dict[str, Any]:
    """这一轮发现自己这个邮箱不通：记下来（下一轮开头先探）、告诉老板一次（没送到下一轮补说·故障持续期间不重复说）。"""
    from poc_pharma.shared import biz_store, insights
    doc = await _auto_doc(eid)
    d = dict((doc or {}).get("data") or {})
    cur = d.get("mailbox_down") if isinstance(d.get("mailbox_down"), dict) else None
    kind = _mailbox_kind(why)
    state = {"why": kind, "at": (cur or {}).get("at") or _now().isoformat(), "told": bool((cur or {}).get("told")),
             "tries": int((cur or {}).get("tries") or 0) + 1}
    if not state["told"]:
        try:
            state["told"] = int(await insights.notify_bosses(eid, MAILBOX_NOTE[kind])) > 0
        except Exception:  # noqa: BLE001
            state["told"] = False
    d["mailbox_down"] = state
    if doc:
        await biz_store.store().update(AUTO_KIND, eid, doc["id"], {"data": d})
    else:
        await biz_store.store().insert(AUTO_KIND, eid, d, status="active")
    _audit("dunning_auto_mailbox_down", eid=eid, why=kind, tries=state["tries"], told=state["told"])
    return state


async def _mailbox_gate(eid: Any) -> dict[str, Any] | None:
    """上一轮发现自己这个邮箱不通 → 这一轮开头先探一次：通了 → 清掉记号、照常继续（None）；还不通 → 这一轮一位客户都不试。"""
    from poc_pharma.shared import biz_store
    doc = await _auto_doc(eid)
    d = dict((doc or {}).get("data") or {})
    if not isinstance(d.get("mailbox_down"), dict):
        return None
    ok, why = await _mailbox_probe()
    if ok:
        d.pop("mailbox_down", None)
        if doc:
            await biz_store.store().update(AUTO_KIND, eid, doc["id"], {"data": d})
        _audit("dunning_auto_mailbox_back", eid=eid)
        return None
    state = await _mailbox_mark(eid, why)
    return _mailbox_out({"skipped": "mailbox_down"}, state)


def _mailbox_out(out: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """邮箱不通时这一轮的回包：连不上的头几次把下一次检查提前（短间隔再探）；登录失败不提前——拿错密码反复登录可能把邮箱锁掉。"""
    out["mailbox_down"] = state["why"]
    if state["why"] == "network" and int(state["tries"]) < send_attempts():
        out["retry_in_min"] = retry_minutes()
    return out


async def _stop_auto(eid: Any, key: str, why: str, *, tries: int, approved: bool = False,
                     doc: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """这位客户的催收邮件发不出去 → 自动催收停下来（记在联系邮箱记录上·还没告诉老板）。返回更新后的联系记录。
    解除只有一条路：人亲手给他发过一次（_count_reset 的 HUMAN_RESETS）。"""
    from poc_pharma.shared import biz_store
    doc = doc or (await _contact_doc(eid, key) if key else None)
    if not doc:
        return None
    d = dict(doc.get("data") or {})
    if not d.get("auto_stop"):
        d["auto_stop"] = {"why": why if why in STOP_KINDS else "other", "tries": int(tries), "approved": bool(approved),
                          "at": _now().isoformat(), "told": False}
        await biz_store.store().update(CONTACT_KIND, eid, doc["id"], {"data": d})
        _audit("dunning_auto_stopped", eid=eid, why=d["auto_stop"]["why"], tries=int(tries))
    return {**doc, "data": d}


def stopped_text(items: list[dict[str, Any]]) -> str:
    """告诉老板：哪几位客户的催收邮件发不出去（按原因分行）、系统不再自动催、去哪处理。"""
    lines = [STOP_NOTE["head"]]
    for kind in STOP_KINDS:
        grp = [c for c in items if (c.get("why") if c.get("why") in STOP_KINDS else "other") == kind]
        if grp:
            n = max(int(c.get("tries") or 0) for c in grp) or send_attempts()
            lines.append(STOP_NOTE[kind].replace("{n}", str(n)).replace("{x}", _who(grp)))
    lines.append(STOP_NOTE["how"])
    if any(c.get("approved") for c in items):
        lines.append(STOP_NOTE["carry"].replace("{n}", str(CARRY_DAYS)))
    return "\n".join(lines)


async def _tell_stopped(eid: Any, items: list[dict[str, Any]]) -> bool:
    """把「发不出去、已停止自动催」告诉老板一次；送到了才记「已告诉」（没送到下一轮再说）。"""
    from poc_pharma.shared import biz_store, insights
    if not items:
        return False
    try:
        n = int(await insights.notify_bosses(eid, stopped_text(items)))
    except Exception:  # noqa: BLE001
        n = 0
    _audit("dunning_auto_gave_up", eid=eid, customers=len(items), approved=any(c.get("approved") for c in items),
           told=n > 0)
    if n <= 0:
        return False
    for c in items:
        doc = c.get("doc") or await _contact_doc(eid, c["key"])
        d = dict((doc or {}).get("data") or {})
        if doc and isinstance(d.get("auto_stop"), dict):
            d["auto_stop"] = {**d["auto_stop"], "told": True}
            await biz_store.store().update(CONTACT_KIND, eid, doc["id"], {"data": d})
    return True


def _sig(doc: dict[str, Any] | None) -> tuple[Any, ...]:
    """一份催收稿此刻的样子（哪一份 / 什么状态 / 最后一次改动的时间）——自动轮发之前拿它比「挑人之后有没有被人动过」。"""
    if not doc:
        return ()
    return int(doc.get("id") or 0), str(doc.get("status") or ""), str(doc.get("updated_at") or "")


async def _drop_paid(eid: Any, doc: dict[str, Any]) -> bool:
    """上一轮留下的那一封，发之前发现别的系统显示已付 → 这份稿放弃，稿上留一句原因（批过的批准也不再带着）。
    → 真的放弃了才是 True（这一刻状态被别人改了 → False：不发、也不说「已放弃」）。"""
    from poc_pharma.shared import biz_store
    d = dict(doc.get("data") or {})
    d.update(dropped_why="paid_elsewhere", dropped_at=_now().isoformat())
    d.pop("approved_carry", None)
    if not await biz_store.store().update(KIND, eid, doc["id"], {"status": "discarded", "data": d},
                                          expect_status=str(doc.get("status") or "")):
        return False
    _audit("dunning_auto_dropped_paid", eid=eid, id=int(doc["id"]), was=str(doc.get("status") or ""))
    return True


async def _reset_paid(eid: Any, snap: dict[str, Any]) -> int:
    """自动催过、现在已经不在应收里的客户（付清了 / 新导入的表里没有他）→ 次数重新算。只在这份数据读全了的时候做：
    读取有任何出错、或应收名单被截断（200 位）→ 这一轮不动（宁可不重来，也不把「没读到」当成「付清了」）。"""
    from poc_pharma.shared import biz_store
    rows = (snap.get("aging") or {}).get("customers") or []
    if snap.get("errors") or len(rows) >= 200:
        return 0
    have = {str(r.get("key") or "")[:80] for r in rows}
    n = 0
    for doc in await biz_store.store().list(CONTACT_KIND, eid, limit=2000):
        d = doc.get("data") or {}
        if (d.get("auto_n") or d.get("capped_told")) and str(doc.get("ref") or "") not in have:
            n += 1 if await _count_reset(eid, str(doc.get("ref") or ""), "not_in_receivables", doc) else 0
    return n


async def remember_contact(eid: Any, key: str, to: str) -> bool:
    """记下这位客户的催收邮箱（只在开着自动发送、且配了加密钥匙时·加密存）。"""
    from poc_pharma.shared import biz_store, field_crypto
    if not key or not auto_on(eid) or not field_crypto.encryption_on():
        return False
    enc = field_crypto.encrypt(to)
    docs = await biz_store.store().list(CONTACT_KIND, eid, ref=key[:80], limit=1)
    if docs:
        await biz_store.store().update(CONTACT_KIND, eid, docs[0]["id"], {"data": {**(docs[0].get("data") or {}), "to": enc}})
    else:
        await biz_store.store().insert(CONTACT_KIND, eid, {"to": enc}, status="active", ref=key[:80])
    return True


async def _contact(eid: Any, key: str) -> str:
    from poc_pharma.shared import biz_store, field_crypto
    docs = await biz_store.store().list(CONTACT_KIND, eid, ref=key[:80], limit=1)
    if not docs:
        return ""
    try:
        t = field_crypto.decrypt(str((docs[0].get("data") or {}).get("to") or ""))
    except Exception:  # noqa: BLE001
        return ""
    return t if _EMAIL.match(t or "") else ""


async def _boss(eid: Any) -> dict[str, Any] | None:
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            r = await conn.fetchrow("SELECT user_id, name, account FROM app_users WHERE enterprise_id IS NOT DISTINCT FROM $1 "
                                    "AND role='boss' AND COALESCE(status, 'active')='active' ORDER BY user_id LIMIT 1", eid)
        return dict(r) if r else None
    except Exception:  # noqa: BLE001
        return None


async def _ticket_status(eid: Any, ticket: Any) -> str:
    """那张对外发送审批单此刻的状态（PENDING / APPROVED / REJECTED / CONSUMED…）。读不到 → ""（当作还没批）。"""
    try:
        from poc_pharma.shared import approval_gate
        row = await approval_gate.get_request(int(ticket), int(eid) if eid is not None else None)
        return str((row or {}).get("status") or "")
    except Exception:  # noqa: BLE001
        return ""


async def _auto_candidates(eid: Any, snap: dict[str, Any], capped: list[dict[str, Any]] | None = None,
                           stopped: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """这一轮够条件自动催的客户（只挑·不起草不发）：高 / 中优先级、记下过邮箱、14 天内没催过、自动催还没到次数上限。
    上一轮自动起草后在等审批的那一封：已批准且应收合计没变 → 这一轮发它（pending）；还没批 → 等着；被驳回 → 按 14 天规矩。
    上一轮自动发失败的那一封：还没试满 → 这一轮重试（应收合计没变就发原稿）；可能已送达的 → 不重试、按 14 天规矩；
    试满了 / 被对方拒收 → 这位客户的自动催收停下来（R2·不再每 14 天重来），还没告诉老板的放进 stopped。
    到次数上限的客户放进 capped（调用方只提醒人跟进·不发）。每位候选带 seen = 挑人这一刻他最新那份稿的样子（_sig）。"""
    out: list[dict[str, Any]] = []
    recent = (_now() - timedelta(days=14)).isoformat()
    cap_n = max_per_customer()
    for row in snap.get("aging", {}).get("customers") or []:
        if row.get("priority") not in ("high", "mid"):
            continue
        key = str(row.get("key") or "")
        to = await _contact(eid, key) if key else ""
        if not to:
            continue
        cdoc = await _contact_doc(eid, key)
        cd = (cdoc or {}).get("data") or {}
        last = await _latest(eid, key)
        ld = (last or {}).get("data") or {}
        auto_failed = bool(last and last.get("status") == "failed" and ld.get("auto_draft") and "fail_n" in ld)
        # R2：发不出去就停——试满了 / 被拒收的那一封留在那里，这位客户不再自动起草、不再自动发，直到人亲手发过一次
        if not cd.get("auto_stop") and auto_failed and not ld.get("unsure") and _gave_up(ld):
            healed = await _stop_auto(eid, key, _stop_kind(str(ld.get("fail_class") or ""), str(ld.get("send_error") or "")),
                                      tries=int(ld.get("fail_n") or 0),
                                      approved=bool(ld.get("approved_carry")), doc=cdoc)   # 上一轮没来得及记：这里补上
            cdoc, cd = healed or cdoc, (healed or cdoc or {}).get("data") or {}
        stop = cd.get("auto_stop")
        if stop:
            if stopped is not None and not (isinstance(stop, dict) and stop.get("told")):
                st_d = stop if isinstance(stop, dict) else {}
                stopped.append({"row": row, "key": key, "to": to, "doc": cdoc, "why": st_d.get("why") or "other",
                                "tries": st_d.get("tries") or 0, "approved": bool(st_d.get("approved"))})
            continue
        if int(cd.get("auto_n") or 0) > 0:
            now_refs, old_refs = set(_row_refs(row)), set(cd.get("auto_refs") or [])
            if now_refs and old_refs and not (now_refs & old_refs):       # 现在欠的和之前自动催的完全不是同一批单据
                await _count_reset(eid, key, "new_documents", cdoc)
            elif int(cd.get("auto_n") or 0) >= cap_n:
                if capped is not None:
                    capped.append({"row": row, "key": key, "to": to, "told": bool(cd.get("capped_told")), "doc": cdoc})
                continue
        same = str((ld.get("facts") or {}).get("total")) == str(None if row.get("hidden") else row.get("total"))
        seen = _sig(last)
        if auto_failed:
            if ld.get("unsure"):                                          # R2：可能已送达 → 不重试；从那一次起 14 天内不再催
                if str(ld.get("failed_at") or ld.get("at") or "") > recent:
                    continue
            elif not _gave_up(ld):                                        # Y-7：还没试满 → 这一轮重试
                out.append({"row": row, "key": key, "to": to, "pending": last if same else None, "seen": seen})
                continue
            elif str(ld.get("failed_at") or ld.get("at") or "") > recent:   # 试满了却没记上「停」（联系记录写不进）：从严
                continue
        if last and last.get("status") == "approval" and ld.get("auto_draft") and ld.get("ticket"):
            st = await _ticket_status(eid, ld.get("ticket"))
            if st == "APPROVED" and same:
                out.append({"row": row, "key": key, "to": to, "pending": last, "seen": seen})
                continue
            if st in ("PENDING", ""):
                continue                      # 还在等老板批（或状态读不到）：不重起草、不重复建单
        if last and str(ld.get("sent_at") or ld.get("at") or "") > recent:
            continue
        out.append({"row": row, "key": key, "to": to, "pending": None, "seen": seen})
    return out


async def _auto_doc(eid: Any) -> dict[str, Any] | None:
    from poc_pharma.shared import biz_store
    docs = await biz_store.store().list(AUTO_KIND, eid, limit=1)
    return docs[0] if docs else None


def first_notice_text(cands: list[dict[str, Any]], when_local: str, cap: int) -> str:
    """首封提醒（只给老板）：自动催收已开、首封最早什么时候发给谁、有哪几道保险、去哪关。"""
    names = "、".join(f"{c['row'].get('customer')}（{mask_to(c['to'])}）" for c in cands[:5])
    more = f" 等 {len(cands)} 位" if len(cands) > 5 else ""
    return (f"自动催收已开：逾期的应收，系统会替你给欠款客户发催收邮件。首封最早在 {when_local} 之后的下一次经营检查时发出，"
            f"打算先发给：{names}{more}（到时按当时的应收情况为准）。"
            f"只发给你们亲手发过一次催收邮件的客户；所催金额达到大额审批线的每一封先等你审批；每天最多 {cap} 封；"
            f"同一位客户最多自动催 {max_per_customer()} 次，应收数据超过 {data_max_age_days()} 天没更新就不发。"
            "不想自动发：到「员工与权限」→「权限开关」关掉「自动发送催收消息」，在那之前关掉，一封都不会发。")


async def _first_notice_gate(eid: Any, cands: list[dict[str, Any]], cap: int) -> dict[str, Any] | None:
    """首封提醒 + 可关窗口。→ None = 可以发了；否则这一轮不发（返回原因）。提醒没送到任何一位老板 → 窗口不起算。"""
    from poc_pharma.shared import biz_store, insights
    doc = await _auto_doc(eid)
    d = dict((doc or {}).get("data") or {})
    now = _now()
    if not d.get("notice_at"):
        hours = first_wait_hours()
        after = now + timedelta(hours=hours)
        try:
            from poc_pharma.shared import clock
            when_local = (clock.now_local() + timedelta(hours=hours)).strftime("%m 月 %d 日 %H:%M")
        except Exception:  # noqa: BLE001
            when_local = after.strftime("%m 月 %d 日 %H:%M（UTC）")
        try:
            n = int(await insights.notify_bosses(eid, first_notice_text(cands, when_local, cap)))
        except Exception:  # noqa: BLE001
            n = 0
        if n <= 0:
            _audit("dunning_auto_notice_failed", eid=eid, candidates=len(cands))
            return {"skipped": "notice_failed"}
        body = {"notice_at": now.isoformat(), "send_after": after.isoformat(), "noticed": n, "candidates": len(cands)}
        if doc:
            await biz_store.store().update(AUTO_KIND, eid, doc["id"], {"data": body})
        else:
            await biz_store.store().insert(AUTO_KIND, eid, body, status="active")
        _audit("dunning_auto_first_notice", eid=eid, send_after=after.isoformat(), candidates=len(cands), noticed=n)
        return {"skipped": "first_notice", "send_after": after.isoformat()}
    if now.isoformat() < str(d.get("send_after") or "9999"):
        return {"skipped": "window", "send_after": str(d.get("send_after") or "")}
    return None


async def auto_off_seen(eid: Any) -> None:
    """经营提醒那一轮看到自动发送关着：把首封提醒的状态清掉——以后再打开，重新提醒、重新等 24 小时。绝不抛。"""
    try:
        from poc_pharma.shared import biz_store
        doc = await _auto_doc(eid)
        if doc and (doc.get("data") or {}).get("notice_at"):
            await biz_store.store().update(AUTO_KIND, eid, doc["id"], {"data": {}})
            _audit("dunning_auto_window_reset", eid=eid)
    except Exception:  # noqa: BLE001
        pass


async def auto_state(eid: Any) -> dict[str, Any]:
    """界面用：首封提醒发没发、最早什么时候开始发。"""
    try:
        d = dict(((await _auto_doc(eid)) or {}).get("data") or {})
    except Exception:  # noqa: BLE001
        d = {}
    after = str(d.get("send_after") or "")
    return {"notice_at": str(d.get("notice_at") or ""), "send_after": after,
            "waiting": bool(after and _now().isoformat() < after)}


async def _breaker_ok(eid: Any) -> tuple[bool, str]:
    """每封自动发出之前问一次自动化分级与熔断（企业调严成要审批 / 对外消息类到上限或已暂停 / 紧急锁定 / 判不了 → 不发）。"""
    try:
        from poc_pharma.shared import action_risk
        d = await action_risk.begin(int(eid) if eid is not None else None, AUTO_ACTION)
    except Exception:  # noqa: BLE001 - 判不了 = 宁可不自动发
        return False, "自动操作状态暂时判断不了，这次先不自动办"
    return bool(d.get("allowed")), str(d.get("reason") or "")


async def _worklog(eid: Any, boss_uid: Any, row: dict[str, Any], *, ok: bool, unsure: bool = False) -> None:
    try:
        from poc_pharma.shared import ai_worklog
        pr = "高" if row.get("priority") == "high" else "中"
        await ai_worklog.record(int(eid) if eid is not None else None, AUTO_ACTION, actor="cockpit",   # 界面显示 Atlas
                                owner_uid=int(boss_uid) if boss_uid else None,
                                summary=f"给「{row.get('customer')}」自动发了一封催收邮件" if ok
                                else f"给「{row.get('customer')}」自动发催收邮件，发送结果不确定（对方可能已收到）" if unsure
                                else f"给「{row.get('customer')}」自动发催收邮件没发出去",
                                why=f"应收最久的一笔已 {row.get('max_days')} 天，催收优先级{pr}",
                                basis="自动发送催收消息（老板可在权限开关里关）", ok=ok)
    except Exception:  # noqa: BLE001 - 日志写不进不影响主流程
        pass


def _who(items: list[dict[str, Any]], limit: int = 8) -> str:
    names = "、".join(f"{c['row'].get('customer')}（{mask_to(c['to'])}）" for c in items[:limit])
    return names + (f" 等 {len(items)} 位" if len(items) > limit else "")


async def auto_round(eid: Any, snap: dict[str, Any]) -> dict[str, Any]:
    """自动发送一轮（只在 FF_DUNNING_AUTO_SEND 开着时由经营提醒那一轮调）。保险见模块说明 ①~⑥。"""
    from poc_pharma.shared import biz_store, insights
    if not auto_on(eid) or not channel_ready():
        return {"skipped": "off"}
    boss = await _boss(eid)
    if not boss:
        return {"skipped": "no_boss"}
    user = {**boss, "role": "boss", "enterprise_id": eid}
    age = data_age(snap.get("ar"))
    if not age["stale"]:
        await _reset_paid(eid, snap)              # 已经不在应收里的客户：自动次数重新算（数据新鲜、读全了才做）
    capped: list[dict[str, Any]] = []
    stopped: list[dict[str, Any]] = []
    cands = await _auto_candidates(eid, snap, capped, stopped)
    if not cands and not any(not c["told"] for c in capped) and not stopped:
        return {"sent": 0, "held": 0}
    # ⑥ 应收数据太旧 / 判断不了新旧 → 整轮不发，只告诉老板（R-1：怕催到已经付了款的客户）
    stale = await _stale_gate(eid, age)
    if stale is not None:
        return stale
    # ⑥ 自动催满次数还欠着的：不再自动发，只提醒人跟进（每位只提醒一次·计数重来后才会再提醒）
    fresh_capped = [c for c in capped if not c["told"]]
    if fresh_capped:
        n_cap = max_per_customer()
        if await insights.notify(eid, f"催收需要人工跟进：{_who(fresh_capped)} 已经自动催过 {n_cap} 次、应收还没结清，"
                                      "系统不会再自动给他们发催收邮件。请直接联系对方，或到「经营提醒」页的「应收」栏"
                                      "打开这位客户亲手发一封（人发过之后，自动催收才会重新计数）。"):
            for c in fresh_capped:
                d = dict((c["doc"] or {}).get("data") or {})
                d["capped_told"] = True
                await biz_store.store().update(CONTACT_KIND, eid, c["doc"]["id"], {"data": d})
        _audit("dunning_auto_capped", eid=eid, customers=len(fresh_capped))
    # ⑦ 发不出去、已经停了自动催、但还没告诉到老板的（上一轮通知没送到 / 上一轮没来得及记）：这里补说一次
    await _tell_stopped(eid, stopped)
    if not cands:
        return {"sent": 0, "held": 0}
    cap = insights._int_env("DUNNING_AUTO_DAILY_CAP", 5)
    wait = await _first_notice_gate(eid, cands, cap)
    if wait is not None:
        return wait
    # ⑦ 上一轮发现自己这个邮箱不通：先探一次，还不通这一轮一位客户都不试（不记到任何客户头上）
    down = await _mailbox_gate(eid)
    if down is not None:
        return down
    sent_to: list[dict[str, Any]] = []
    held_for: list[dict[str, Any]] = []
    gave_up: list[dict[str, Any]] = []
    unsure_for: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    retry = False
    paused = ""
    mailbox: dict[str, Any] | None = None
    for c in cands:
        ok, why = await _breaker_ok(eid)
        if not ok:
            paused = why
            _audit("dunning_auto_paused", eid=eid, why=why[:80])
            break
        # ⑦真正发之前再读一次这位客户最新的催收稿：挑人之后被人动过（人刚发了一封 / 重新起草 / 改了 / 放弃了）→ 这一轮不碰他（
        # 下一轮按那时的情况重新判）。读不出来 = 判断不了 = 同样不碰。
        try:
            touched = _sig(await _latest(eid, c["key"])) != c["seen"]
        except Exception:  # noqa: BLE001
            touched = True
        if touched:
            _audit("dunning_auto_skip_touched", eid=eid)
            continue
        # ⑦上一轮留下的那一封（等审批 / 等重试）：发之前和起草时一样再问一次「别的系统是不是显示已经付了」
        if c["pending"] is not None:
            try:
                if await paid_elsewhere(eid, c["row"]):
                    if await _drop_paid(eid, c["pending"]):
                        dropped.append(c)
                    continue
            except Exception:  # noqa: BLE001 - 问不了 / 稿子放弃不了：这一轮不发它
                continue
        if not await insights._daily_ok(eid, "dunning_auto", cap):
            break
        try:
            if c["pending"] is not None:      # 上一轮在等审批 / 没发出去的那一封：老板批了、或该重试了 → 发它（只此一次）
                did = int(c["pending"]["id"])
            else:
                # 自动发的这一封没有人看过 → 固定用模板、一次模型都不调（ai 第 8 条·与邮件固定回执同口径）。人点「起草」仍可用 AI 稿——
                # 那条路要人在确认卡里看过原文才发得出去。
                with insights._bill_to(eid):          # 计费上下文留着：这条路现在不调模型＝不花积分
                    d = await draft(eid, user, c["key"], use_ai=False, auto=True)
                did = int(d["id"])
            r = await send(eid, user, did, c["to"], "", auto=True)
        except DunningError:
            continue
        if r.get("status") == "sent":
            sent_to.append(c)
            await _count_auto(eid, c["key"], _row_refs(c["row"]))
            await _worklog(eid, boss.get("user_id"), c["row"], ok=True)
        elif r.get("status") == "approval":
            held_for.append(c)
        elif r.get("status") == "failed" and r.get("unsure"):
            # R2：正文交出去之后连接才断——对方可能已经收到：不重试、按自动催过一次计（同一位客户最多 2 次照算）
            unsure_for.append(c)
            await _count_auto(eid, c["key"], _row_refs(c["row"]))
            await _worklog(eid, boss.get("user_id"), c["row"], ok=False, unsure=True)
        elif r.get("status") == "failed" and r.get("class") == "mailbox":
            # R2：自己这个邮箱的问题（登录失败 / 连不上 / 还没轮到收件人就断了）——和这位客户无关：不算他的失败、不停他，
            # 这一轮后面的客户也不再试（都会是同一个结果）；告诉老板一次，下一轮开头先探，通了自动继续
            await _worklog(eid, boss.get("user_id"), c["row"], ok=False)
            mailbox = await _mailbox_mark(eid, str(r.get("kind") or "other"))
            break
        elif r.get("status") == "failed":
            await _worklog(eid, boss.get("user_id"), c["row"], ok=False)
            if "fail_n" in r:                         # 信没发出去（不是审批单没建成）：没试满 → 下一轮重试；试满 → 告诉老板
                kind, cls = str(r.get("kind") or "other"), str(r.get("class") or "")
                if cls == "perm" or int(r["fail_n"]) >= send_attempts():   # R2：对方明确且永久拒收 → 不重试
                    gave_up.append({**c, "approved": int(r.get("approved") or 0), "why": _stop_kind(cls, kind),
                                    "tries": int(r["fail_n"])})
                else:
                    retry = True
    sent, held = len(sent_to), len(held_for)
    if sent or held or unsure_for or dropped:
        # 第一行与原来逐字相同（词典里有这句句型）；发给了谁 / 谁在等审批各占一行（R-1：老板看得到这一轮发给了谁·邮箱打码）
        lines = []
        if sent or held:
            lines.append(f"催收自动发送：这一轮发出 {sent} 封，{held} 封有需要审批的内容在等批。详情在「经营提醒」页的「应收」栏。")
        if sent_to:
            lines.append(f"发给了：{_who(sent_to)}")
        if held_for:
            lines.append(f"在等审批：{_who(held_for)}")
        if unsure_for:
            lines.append(ROUND_NOTE["unsure"].replace("{x}", _who(unsure_for)))
        if dropped:
            lines.append(ROUND_NOTE["paid"].replace("{x}", _who(dropped)))
        await insights.notify(eid, "\n".join(lines))
    if gave_up:
        # R2：试满放弃 / 被拒收 → 这位客户的自动催收停下来（不再每 14 天重来一轮），只告诉老板一次；人亲手发过一次才重新开始
        for c in gave_up:
            try:
                c["doc"] = await _stop_auto(eid, c["key"], c["why"], tries=c["tries"], approved=bool(c["approved"]))
            except Exception:  # noqa: BLE001 - 这一刻记不上：下一轮挑人时按稿子上的失败次数补记（_auto_candidates）
                c["doc"] = None
        await _tell_stopped(eid, gave_up)
    out: dict[str, Any] = {"sent": sent, "held": held}
    if paused:
        out["paused"] = paused
    if retry:
        out["retry_in_min"] = retry_minutes()
    if unsure_for:
        out["unsure"] = len(unsure_for)
    if dropped:
        out["dropped"] = len(dropped)
    if mailbox is not None:
        _mailbox_out(out, mailbox)
    return out


async def state_for(eid: Any, aging: dict[str, Any], ar: Any = None) -> dict[str, Any]:
    """总览用：每位客户最近一份催收稿的状态 + 邮箱有没有接入。ar = 应收数据的来源与更新时间（界面如实说为什么没自动发）。"""
    from poc_pharma.shared import biz_store
    out: dict[str, Any] = {"channel_ready": channel_ready(), "auto": auto_on(eid), "drafts": {}}
    if out["auto"]:
        out["auto_state"] = await auto_state(eid)
        out["auto_state"].update(max_per_customer=max_per_customer(), data=data_age(ar))
    want = {str(r.get("key") or "") for r in (aging or {}).get("customers") or []} - {""}
    for doc in await biz_store.store().list(KIND, eid, limit=2000):     # 新 → 旧：每位客户取最近一份
        key = str(doc.get("ref") or "")
        if key in want and key not in out["drafts"]:
            v = view(doc)
            out["drafts"][key] = {"id": v["id"], "status": v["status"], "sent_at": v.get("sent_at") or "",
                                  "ticket": v.get("ticket")}
    return out


def _audit(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


__all__ = ["AUTO_ACTION", "AUTO_KIND", "DunningError", "KIND", "LANGS", "MSG", "amount_hold_reason", "auto_off_seen",
           "auto_round", "auto_state", "check_token", "data_age", "data_max_age_days", "draft", "edit",
           "first_notice_text", "guess_lang", "make_token", "mark_sent", "max_per_customer", "preview", "send",
           "send_attempts", "stale_text", "state_for", "template_text"]
