"""通知中心呈现层。

一条通知原文（各业务点 notify_secretary 推来的人话/告警/AI 回复）→ 结构化呈现：
  title   一行标题（≤40 字）
  summary 一段摘要（≤240 字·前端两行截断）
  body    清洗后的全文（点开看详情）
  kind    approval / price / flow / system（前端分组图标）
  agent   来源同事显示名（Nova/Aria/Iris/Atlas/Ann/Esther/系统·绝不露 orchestrator/client 等内部代号）
  target  点了去哪页（approvals/prices/flows/goals/content/staff/billing/""=只展开不跳）
  ticket  审批单号（0=无）；actionable=还待批的单张审批（前端放「批准/驳回」）

清洗规则（写入处与读取处共用这一处；前端 notifyFormat.ts 同款兜底历史脏数据）：
  ① 去 markdown 符号（**粗体**、`代码`、# 标题、> 引用、[文字](链接)）
  ② 去 emoji（含变体选择符/零宽连接）
  ③ 去 AI 客套与落款（「搞定啦！」「这下就齐活了哦~」「—— 客户管家 Iris」）
  ④ <UNKNOWN>/空客户名 → 「未命名客户」
  ⑤ 去操作说明（「处理：后台『管理监控→待我审批』…或在飞书直接回『批准 39』」——前端换成按钮）

纯函数·零 IO·绝不抛（任何异常 → 退回最保守的「原文去空白」）。价格红线正交：只做删减不做生成，
不会把任何价格带回来（输入本就是调用方已过滤的安全文本）。
"""
from __future__ import annotations

import re
from typing import Any

# ── 来源同事：内部代号 → 显示名 ──
_AGENT_NAMES = {
    "orchestrator": "Nova", "nova": "Nova", "中控": "Nova",
    "sales": "Aria", "aria": "Aria",
    "client": "Iris", "iris": "Iris",
    "cockpit": "Atlas", "atlas": "Atlas",
    "concierge": "Ann", "ann": "Ann",
    "secretary": "Esther", "esther": "Esther",
    "argus": "Argus",   # 安全值守（第 7 位同事·只对老板）
    "content_pub": "内容中心",   # 对外发布单（不是 AI 同事·显示所在板块名·与前端 notifyFormat.ts 同步）
    # 价格页改价单 / 账户删除单同样显示所在板块名；新审批单通知里写的已是显示名，原样认回来
    "price_page": "价格管理", "account": "账户管理",
    "outbound": "对外发送",   # 对外发邮件 / 短信的审批单
    "open_api": "开放接口",   # 企业系统经开放接口提交的审批单（与前端 notifyFormat.ts 同步）
    "email": "邮件",          # 邮件通道的「已起草等确认」提醒
    "内容中心": "内容中心", "价格管理": "价格管理", "账户管理": "账户管理", "对外发送": "对外发送",
    "开放接口": "开放接口",
}
_SYSTEM = "系统"


def agent_display(raw: Any) -> str:
    """来源 → 显示名。认识的代号/花名归一；其余（运维/team/constant/空/英文小写标识符）→「系统」。"""
    s = str(raw or "").strip()
    if not s:
        return _SYSTEM
    k = s.lower()
    if k in _AGENT_NAMES:
        return _AGENT_NAMES[k]
    for name in ("Nova", "Aria", "Iris", "Atlas", "Ann", "Esther", "Argus"):   # 「客户管家 Iris」这类带头衔的
        if re.search(rf"(?<![A-Za-z]){name}(?![A-Za-z])", s):
            return name
    return _SYSTEM


# ── ① markdown ──
_MD_LINK = re.compile(r"\[([^\]\n]+)\]\((?:https?://|/)[^)\s]*\)")
_MD_BOLD = re.compile(r"(\*\*|__|~~)")
_MD_CODE = re.compile(r"`+")
_MD_HEAD = re.compile(r"^[ \t]{0,3}(?:#{1,6}[ \t]+|>+[ \t]*)", re.M)
_MD_LIST = re.compile(r"^\s*[-*+]\s+", re.M)

# ── ② emoji ──
_EMOJI = re.compile(
    "["
    "\U0001F000-\U0001FAFF"   # 各类 emoji / 符号图形 / 补充
    "☀-➿"           # 杂项符号 + Dingbats（✅⛔⚠✉☕…）
    "⬀-⯿"           # ⭐⬆ 等
    "⌚⌛⌨⏏⏩-⏳⏸-⏺"   # ⏰⏸⌛ 等
    "︎️‍⃣"   # 变体选择符 / 零宽连接 / 键帽
    "]+"
)

# ── ③ 客套与落款 ──
# 英文 / 马来语落款「— Aria, Sales Assistant」「— Aria, Pembantu Jualan」同样去掉（第二个分支·只多认不少认；前端
# notifyFormat.ts 同一条）
_SIGNOFF = re.compile(
    r"[ \t　]*(?:——|—|--|－－)\s*(?:(?:[\u4e00-\u9fa5]{0,6}\s*)?"
    r"(?:Nova|Aria|Iris|Atlas|Ann|Esther|中控|客户管家|销售助理|经营驾驶舱|私人秘书|小秘)[^\n]{0,6}"
    r"|(?:Nova|Aria|Iris|Atlas|Ann|Esther|Argus)\s*,\s*[A-Za-z][A-Za-z .&'\-]{0,40})$", re.M)
_FILLER_WHOLE = re.compile(
    r"^(好的|好嘞|收到|搞定|搞定啦|搞定了|完成啦|完成了|没问题|妥了|ok|OK|okay)[!！~～。.,，]*$")
_FILLER_ANY = re.compile(
    r"(齐活|随时(叫|找|吩咐|告诉)我|还有(什么|啥|其他)(需要|要)|希望(对您|能)?有(帮助|用)"
    r"|有(任何)?(问题|需要)随时|请(随时)?吩咐|为您效劳|乐意效劳)")
_TILDE = re.compile(r"[~～]+")

# ── ④ 未知客户 ──
_UNKNOWN_CUST = re.compile(r"客户\s*[『「“\"]?\s*(?:<\s*unknown\s*>|unknown|none|null)?\s*[』」”\"]", re.I)
_UNKNOWN_ANY = re.compile(r"[『「“\"]?\s*<\s*unknown\s*>\s*[』」”\"]?", re.I)

# ── ⑤ 操作说明（换成按钮）──
_HOWTO = [
    re.compile(r"(?:^|(?<=\n))[ \t]*处理[:：][^\n]*"),
    re.compile(r"[，,；;。]?\s*(?:或)?在(?:飞书|企业微信)(?:[/／](?:飞书|企业微信))?(?:里)?直接回[「『“]?批准\s*#?\d*[」』”]?[^\n]*"),
    re.compile(r"[，,；;。]?\s*(?:请)?(?:到|去)?后台[「『]管理监控\s*[→>-]+\s*待我审批[」』][^\n；;。]*[；;。]?"),
    re.compile(r"[，,；;。]?\s*详情(?:请)?(?:到|见)(?:后台)?[^\n，。；;]{0,12}(?:页|飞书)[^\n，。；;]*[。]?"),
    # 英文客户批第二轮：给审批人的英 / 马通知末尾那行「To handle: …」/「Untuk mengendalikan: …」（approval_lang._HOWTO）
    re.compile(r"(?:^|(?<=\n))[ \t]*(?:To handle|Untuk mengendalikan)[:：][^\n]*"),
]


def _strip_emoji(s: str) -> str:
    return _EMOJI.sub("", s)


def _split_sentences(s: str) -> list[str]:
    # 按「句末标点 / 中文逗号 / 波浪号之后」与「emoji 留下的双空格」切成小句（保留标点）
    parts = re.split(r"(?<=[。！!？?\n，~～])|(?<=  )", s)
    return [p for p in parts if p]


def _tidy(s: str) -> str:
    s = _TILDE.sub("", s)
    s = s.replace("｜", " · ").replace("|", " · ")
    s = re.sub(r"[ \t　]+", " ", s)
    s = re.sub(r" *\n *", "\n", s)
    s = re.sub(r"\n{2,}", "\n", s)
    s = re.sub(r"^[\s，,；;：:]+", "", s)
    s = re.sub(r"[，,；;：:\s]+$", "", s)          # 句尾客套被删后残留的逗号
    s = re.sub(r"[，,；;]+(?=\n)", "", s)
    return s.strip()


def clean_text(raw: Any) -> str:
    """全文清洗（①~⑤）。绝不抛；清洗后为空则退回原文去空白。"""
    src = str(raw or "")
    try:
        s = src.replace("\r\n", "\n")
        s = _MD_LINK.sub(r"\1", s)
        s = _MD_BOLD.sub("", s)
        s = _MD_CODE.sub("", s)
        s = _MD_HEAD.sub("", s)
        s = _MD_LIST.sub("· ", s)
        s = _EMOJI.sub("  ", s)   # 双空格=软分句点（客套常跟在 emoji 后）·最后统一压空白
        s = _UNKNOWN_CUST.sub("未命名客户", s)
        s = _UNKNOWN_ANY.sub("未命名客户", s)
        for rx in _HOWTO:
            s = rx.sub("", s)
        s = _SIGNOFF.sub("", s)
        kept: list[str] = []
        for sent in _split_sentences(s):
            core = sent.strip().strip("。！!？?~～ ")
            if core and (_FILLER_WHOLE.match(core) or _FILLER_ANY.search(core)):
                if sent.endswith("\n"):
                    kept.append("\n")
                continue
            kept.append(sent)
        out = _tidy("".join(kept))
        return out or _tidy(s) or src.strip()   # 全是客套=保留去 markdown/emoji 后的原句
    except Exception:  # noqa: BLE001
        return src.strip()


def _cut(s: str, n: int) -> str:
    s = s.strip()
    return s if len(s) <= n else s[: n - 1].rstrip("，,；;：: ") + "…"


def _one_line(s: str) -> str:
    """多行 → 一行（列表项用「；」连）。"""
    lines = [ln.strip().lstrip("·•").strip() for ln in s.split("\n")]
    out = ""
    for ln in lines:
        if not ln:
            continue
        if out and not re.search(r"[：:，,；;。！!？?]$", out):
            out += "；"
        out += ln
    return out


# ── 分类 ──
_RX_NEW_APPR = re.compile(r"新审批单\s*#(\d+)\s*[｜|]\s*([^｜|\n]*)[｜|]\s*([^\n]*)(?:\n\s*内容[:：]\s*([^\n]*))?")
_RX_APPR_DONE = re.compile(r"审批单\s*#(\d+)\s*老板已(批准|驳回)")
_RX_APPR_WHO = re.compile(r"[，,]\s*([A-Za-z]+)\s*已继续办[:：]?\s*")
_RX_APPR_STALL = re.compile(r"有\s*(\d+)\s*张审批单挂了超过一天")
# 英 / 马发起人的审批回执与老板那一句（approval_lang）——「Approval #N approved / rejected (by …).」「Kelulusan #N
# diluluskan / ditolak (oleh …).」·批准人写法里不会有句点（approval_lang.clean_name 去掉了）；前端 notifyFormat.ts 同两
# 条（对拍）
_RX_APPR_DONE_L = re.compile(
    r"\b(Approval|Kelulusan) #(\d+) (approved|rejected|diluluskan|ditolak)\b(?: (?:by|oleh) [^.\n]*)?\.?")
_RX_APPR_WHO_L = re.compile(r"^\s*([A-Za-z]+) (?:has carried on|telah meneruskan):\s*")
_RX_APPR_KIND_L = re.compile(r"(?<![A-Za-z])(?:Approval|Kelulusan) #\d", re.I)
# 给审批人的英 / 马通知（approval_lang.approver_new / approver_remind / stall_digest）——前端同三条
_RX_NEW_APPR_L = re.compile(r"(?:New approval|Permohonan kelulusan baharu) #(\d+)\s*[｜|]\s*([^｜|\n]*)[｜|]\s*([^\n]*)"
                            r"(?:\n\s*(?:Details|Butiran)[:：]\s*([^\n]*))?")
_RX_APPR_REMIND_L = re.compile(r"(Approval|Kelulusan) #(\d+) (?:has been waiting for your decision for over a day|"
                               r"telah menunggu keputusan anda lebih sehari)[:：]?\s*")
_RX_APPR_STALL_L = re.compile(r"(\d+) (?:approvals? (?:have|has) been waiting for over a day|"
                              r"permohonan kelulusan telah menunggu lebih sehari)")
_PRICE_LABELS = ("正常价更新", "活动价更新", "协议价更新", "价格取消/撤回", "上下架变更", "价格变更")
# 对外客服当日名额到顶（kefu_budget._notify_once 的原文）——前端 notifyFormat.ts 同一条规则
_RX_KEFU_QUOTA = re.compile(r"对外客服[^\n]{0,30}(?:名额|预算)")

# ── 可见角色（经理看得到老板专属通知）──
# 只给老板的五类：员工行为监控告警 / 闲置账号 / 账户删除 / 长期目标 / 积分与充值（含对外客服名额·用量刹车）。先认这几类
# 的专属字样（它们的原文可能带「审批单」「已批准」，不能被审批规则抢走），再按跳转目标兜底：去「我的积分」「员工与权限」
# 「上线页（客服名额）」的=老板专属。员工申请删除账户的「新审批单」原来按审批类判成 all（经理也收到·谁申请删账户是人事
# 隐私）→ 老板专属。
_RX_BOSS_FIRST = re.compile(
    r"长期目标|员工行为告警|查价异常|账户已删除|账户无法删除|删除账户申请|申请删除(?:自己的)?账户"
    r"|员工账号[^\n]{0,30}没登录|AI 用量[^\n]{0,20}异常")
_BOSS_TARGETS = ("billing", "staff", "golive", "goals")


def audience_for(raw_text: Any, raw_from: Any = "") -> str:  # noqa: ARG001 - 来源暂不参与判定（留口子）
    """一条通知该给谁看：boss=只给老板；all=老板与经理（全企业不点名的通知）。纯函数·绝不抛·判不了=all。"""
    try:
        body = clean_text(raw_text)
        if _RX_BOSS_FIRST.search(body):
            return "boss"
        return "boss" if _kind_target(body)[1] in _BOSS_TARGETS else "all"
    except Exception:  # noqa: BLE001
        return "all"


def _kind_target(text: str) -> tuple[str, str]:
    if text.startswith("本次升级"):     # 升级提醒（新开的自动功能 / 上报内容变化）：系统类·去「员工与权限」（开关都在那里）
        return "system", "staff"
    if re.search(r"审批", text):
        return "approval", "approvals"
    if _RX_APPR_KIND_L.search(text):     # E9-2：英 / 马审批回执（Approval #N / Kelulusan #N）
        return "approval", "approvals"
    if re.search(r"改价|调价|价格|活动价|协议价|正常价|价目|上下架", text):
        return "price", "prices"
    if re.search(r"长期目标", text):
        return "flow", "goals"
    if re.search(r"(?<!按)流程|项目|交付|停滞|没动", text):
        return "flow", "flows"
    if re.search(r"出片", text):          # 本机出片：要改用服务器出片吗（带「积分」也去内容中心·不是去充值页）
        return "system", "content"
    if _RX_KEFU_QUOTA.search(text):     # 对外客服当日名额到顶（带「积分」也去上线页·不是去充值页）
        return "system", "golive"
    if re.search(r"积分|余额|充值", text):
        return "system", "billing"
    if re.search(r"员工账号|没登录|账号停用", text):
        return "system", "staff"
    return "system", ""


def _generic_title(body: str) -> tuple[str, str]:
    first, _, rest = body.partition("\n")
    m = re.match(r"^([^：:]{2,24})[：:]\s*(.+)$", first)
    if m and not re.search(r"\d{1,2}$", m.group(1)):   # 「12:30」这种时间别当冒号切
        return m.group(1).strip(), _one_line(m.group(2) + ("\n" + rest if rest else ""))
    if rest and len(first) <= 40:
        return first.rstrip("：:，,。"), _one_line(rest)
    sents = re.split(r"(?<=[。！!？?；;])", first)
    head = sents[0] if sents else first
    if len(head) > 40:
        cm = re.split(r"(?<=[，,])", head)
        head = cm[0] if cm and 6 <= len(cm[0]) <= 40 else head
    tail = (first[len(head):] + ("\n" + rest if rest else "")).strip()
    if len(head) > 22:   # 标题太长：在第一个逗号处切成「短标题 + 摘要」（逗号太靠前/太靠后不切）
        i = head.find("，")   # 只认中文逗号（「12,000」里的半角逗号不切）
        if 4 <= i <= 22:
            tail = (head[i + 1:] + tail).strip()
            head = head[:i]
    return head.rstrip("，,。；;！!"), _one_line(tail)


def present(raw_text: Any, raw_from: Any = "") -> dict[str, Any]:
    """原文 → 结构化呈现（见模块注释）。绝不抛。"""
    raw = str(raw_text or "")
    try:
        body = clean_text(raw)
        agent = agent_display(raw_from)
        kind, target = _kind_target(body)
        if agent == "Argus":   # 安全值守的提醒：一律系统类、点了去安全值守页（正文里的「积分」「审批」字样不改去向）
            kind, target = "system", "argus"
            body = re.sub(r"^【Argus · 安全值守】", "", body)
        ticket = 0
        actionable = False
        title = ""
        summary = ""
        m = _RX_NEW_APPR.search(_strip_emoji(raw))
        ml = None if m else _RX_NEW_APPR_L.search(_strip_emoji(raw))
        if ml:   # 英 / 马新单 / 上送 / 改派给审批人的那一条（与中文那条同口径·可直接批 / 驳）
            ticket = int(ml.group(1))
            agent = agent_display(ml.group(2))
            reason = clean_text(ml.group(3) or "")
            task = clean_text(ml.group(4) or "")
            en = ml.group(0).startswith("New")
            title = f"Approval #{ticket} awaits your decision" if en else f"Kelulusan #{ticket} menunggu keputusan anda"
            summary = " · ".join(x for x in (reason, task) if x)
            kind, target, actionable = "approval", "approvals", True
            body = "\n".join(x for x in (reason, task and (f"Details: {task}" if en else f"Butiran: {task}")) if x)
        elif m:
            ticket = int(m.group(1))
            agent = agent_display(m.group(2))
            reason = clean_text(m.group(3) or "")
            task = clean_text(m.group(4) or "")
            title = f"审批单 #{ticket} 待您批复"
            summary = " · ".join(x for x in (reason, task) if x)
            kind, target, actionable = "approval", "approvals", True
            body = "\n".join(x for x in (reason, task and f"内容：{task}") if x)
        elif (m2 := _RX_APPR_DONE.search(body)):
            ticket = int(m2.group(1))
            ok = m2.group(2) == "批准"
            title = f"审批单 #{ticket} 已{'批准' if ok else '驳回'}"
            who = _RX_APPR_WHO.search(body)
            if who:
                agent = agent_display(who.group(1))
                summary = _one_line(body[who.end():])
            else:
                rest = body[m2.end():]
                rest = re.sub(r"^[（(]签名[:：][^）)]*[）)][，,。]?\s*", "", rest)
                summary = _one_line(rest)
            kind, target = "approval", "approvals"
        elif (m2l := _RX_APPR_DONE_L.search(body)):   # E9-2：英 / 马回执与老板那一句
            ticket = int(m2l.group(2))
            ok = m2l.group(3) in ("approved", "diluluskan")
            title = (f"Approval #{ticket} {'approved' if ok else 'rejected'}" if m2l.group(1) == "Approval"
                     else f"Kelulusan #{ticket} {'diluluskan' if ok else 'ditolak'}")
            rest = body[m2l.end():]
            who = _RX_APPR_WHO_L.match(rest)
            if who:
                agent = agent_display(who.group(1))
                summary = _one_line(rest[who.end():])
            else:
                summary = _one_line(re.sub(r"^[ ,.;:—-]+", "", rest))
            kind, target = "approval", "approvals"
        elif (m4 := _RX_APPR_REMIND_L.search(body)):   # 上级手里挂了一天（英 / 马）
            ticket = int(m4.group(2))
            title = (f"Approval #{ticket} waiting over a day" if m4.group(1) == "Approval"
                     else f"Kelulusan #{ticket} menunggu lebih sehari")
            summary = _one_line(body[m4.end():])
            kind, target = "approval", "approvals"
        elif (m3l := _RX_APPR_STALL_L.search(body)):   # 老板层挂了一天的汇总（英 / 马）
            n = int(m3l.group(1))
            title = (f"{n} approval{'s' if n != 1 else ''} pending for over a day" if "permohonan" not in m3l.group(0)
                     else f"{n} kelulusan belum diproses lebih sehari")
            first_nl = body.find("\n")
            summary = _one_line(body[first_nl + 1:]) if first_nl >= 0 else ""
            kind, target = "approval", "approvals"
            t0 = re.search(r"#(\d+)", summary)
            ticket = int(t0.group(1)) if t0 else 0
        elif (m3 := _RX_APPR_STALL.search(body)):
            title = f"{m3.group(1)} 张审批单超过一天未处理"
            first_nl = body.find("\n")
            summary = _one_line(body[first_nl + 1:]) if first_nl >= 0 else ""
            kind, target = "approval", "approvals"
            t0 = re.search(r"#(\d+)", summary)
            ticket = int(t0.group(1)) if t0 else 0
        else:
            for lb in _PRICE_LABELS:
                if body.startswith(lb):
                    title = lb
                    summary = _one_line(body[len(lb):].lstrip("：: "))
                    kind, target = "price", "prices"
                    break
            if not title and re.search(r"流程停在第", body):
                title, summary = "客户流程停滞提醒", _one_line(body)
            elif not title and re.search(r"长期目标.{0,40}(没有进展|没进展)", body):
                title, summary = "长期目标停滞提醒", _one_line(body)
            if not title:
                title, summary = _generic_title(body)
        if agent == "Argus":
            kind, target, actionable = "system", "argus", False
        title = _cut(title or _cut(body, 40), 40)
        summary = _cut(summary, 240)
        return {"title": title, "summary": summary, "body": body[:2000], "kind": kind,
                "agent": agent, "target": target, "ticket": ticket, "actionable": actionable}
    except Exception:  # noqa: BLE001
        s = raw.strip()
        return {"title": _cut(s, 40), "summary": "", "body": s[:2000], "kind": "system",
                "agent": _SYSTEM, "target": "", "ticket": 0, "actionable": False}


def enrich(item: dict[str, Any]) -> dict[str, Any]:
    """历史账一条 {id,ts,from,text,...} → 补齐呈现字段（已有 title 的=写入时已算过·不重算）。"""
    if not isinstance(item, dict):
        return item
    if item.get("title") and item.get("kind"):
        return item
    p = present(item.get("text", ""), item.get("from", ""))
    return {**item, **p, "text": p["body"]}
