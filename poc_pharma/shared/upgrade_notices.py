"""存量客户升级后第一次启动的一次性判定与提醒。

只在 main 里跑一次（main 生命周期起一个后台任务·数据库 / 缓存库没就绪就隔一会儿再试）。每件事在缓存库 hash
`settings:upgrade_decided` 里占一个字段（HSETNX）——谁先写成谁做，做过的永远不再做（升级到再下一版也不重做）。
全新装机（库里没有一天以前的任何记录）只记一笔「全新装机」，什么都不改、什么都不发：出厂默认照旧。
中央多租户栈不做（托管企业的默认值由我们统一管·通知按企业分桶，另行公告）。

① 权限管控（FF_RBAC）：出厂默认开，开着时没认领账号的飞书 / 企业微信发言人一律只能查、不能办。存量实例升级后，如果 **
   近 30 天有还没认领账号的飞书 / 企业微信发言人**、**没有老板账号**、或 **老板账号没绑飞书 / 企业微信而公司在用它们**，
   就替老板写一个显式的「关」（和升级前一样·runtime_flags.set_upgrade_default：只在老板 / 运维从没表过态时写，来源记
   upgrade），并经 Argus（关着时走通知中心）告诉老板：先让大家认领账号，再到「员工与权限」→「权限开关」打开。老板随时
   可改回。查最近发言人超时（大库）按保守处理（先关 + 提醒）。老板 / 运维已经表过态（环境变量 / 后台开关 / 企业覆盖）→
   一律不动。
② 本版新开的自动功能（「积分跳升无提示」）：升级后通知中心给老板一条「本版新开的自动功能与大致积分消耗」，附各自去哪关。
   只列出厂默认开、老板没表过态、现在确实开着的那几项；一项都没有就不发。只发一次。
③ 新开的自动功能：使用情况上报 / 询盘自动分配 / AI 同事月报 / 计算用到本人文件与知识库，同一套规则另发一条（字段
   new_defaults:1.3.74），并说明询盘 / 预约里客户联系方式与原话的保留期。
④ 新开的自动功能：客户对话事实整理（按积分扣·每天封顶）+ 全渠道串进业务全景的说明（不花积分），字段
new_defaults:1.3.75。文案只许积分口径（不出现型号 / 厂商 / 计量单位 / 美元），去处只写界面上真实存在的路径。
"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any

DECIDED_KEY = "settings:upgrade_decided"
NOTICE_VERSION = "1.3.73"
NEW_DEFAULTS_FIELD = f"new_defaults:{NOTICE_VERSION}"
RBAC_FIELD = "FF_RBAC"
SPEAKER_DAYS = 30
QUERY_TIMEOUT_MS = 20000

# ── 本版新开的自动功能（出厂默认开·会多用积分）：开关 → (名字, 做什么、怎么花积分, 去哪关) ──────────────────────────────
NEW_DEFAULTS: tuple[tuple[str, str, str, str], ...] = (
    ("FF_THINKING", "先想再答",
     "同事回答前先把问题想清楚，答得更周全；每次回答会多用一些积分（问题越难越多）",
     "不想要：对 Nova 或 Esther 说「关闭先想再答」（要老板本人确认）"),
    ("FF_AUTO_MEMORY", "自动记忆",
     "对话中自动记下值得长期记住的偏好、规定和事实；每条消息后台多一次很小的整理",
     "在「员工与权限」→「权限开关」里可关"),
    ("FF_KB_CONTEXT", "资料段落背景",
     "给知识库里的非机密资料逐段写一句背景，查找更准；按资料长短一次性花积分（大约每一万字几个积分），以前的资料每天补一部分",
     "在「成本与用量」→「后台自动任务」里可关"),
    ("FF_WEB_LOOKUP", "联网查询",
     "遇到天气、新闻、汇率等要最新情况的公开问题时先上网查再答；每次搜索消耗少量积分",
     "在「员工与权限」→「权限开关」里可关"),
)
# 没有开关、但同样会让积分变多的（只说明·给出省积分的办法）
NEW_BEHAVIOR_NOTES: tuple[str, ...] = (
    "对话连续性：同一个对话里同事能看到更长的前文，长对话每一轮会多用积分；一件事说完了就新开一个对话，最省积分",
)

# ── 本版新开的自动功能：大多不花积分，但有的会把统计发给服务方、有的会给员工发通知
# 有的会让 Atlas 用到更多资料——老客户升级后不提醒就等于悄悄打开了。同一套规则：只列出厂默认开、老板没表过态、现在开着的；
# 去处只写界面上真实存在的路径（锁 test_fix1374_r4_biz）。全新装机 / 中央多租户不发；只发一次（字段 new_defaults:1.3.74）。
NOTICE_VERSION_1374 = "1.3.74"
NEW_DEFAULTS_FIELD_1374 = f"new_defaults:{NOTICE_VERSION_1374}"
NEW_DEFAULTS_1374: tuple[tuple[str, str, str, str], ...] = (
    ("FF_HEALTH_BEACON", "使用情况上报",
     "每天把上线检查进度、按档位的使用人数和次数报给服务方，方便服务方及时帮你解决卡住的地方——不含任何姓名、账号、聊天和"
     "客户内容；不花积分",
     "在「员工与权限」→「权限开关」里可关"),
    ("FF_INQUIRY_ROUTING", "询盘自动分配",
     "对外客服里客户留下联系方式时自动按意向打分；配了分配规则就派给对应销售并通知他，到点没跟进会提醒；不花积分",
     "在「助手与自动化」→「询盘」右上角的开关里可关"),
    ("FF_AI_MONTHLY_REPORT", "AI 同事月报",
     "每月 1 日给老板和经理推一份各位 AI 同事办成多少、转人工多少、被纠正多少的统计（只记次数、不存原文）；不花积分",
     "在「员工与权限」→「权限开关」里可关"),
    ("FF_COMPUTE_MATERIALS", "拿以前的文件来算",
     "Atlas 写程序算数时可以用本人 7 天内在别的对话里传过的文件、和同事给他生成的文件（只限本人）",
     "不想要：对 Nova 或 Esther 说「关闭拿以前的文件来算」（要老板本人确认）"),
    ("FF_COMPUTE_KB", "拿知识库资料来算",
     "Atlas 写程序算数时可以读知识库里本人有权看的资料（只读，标「机密」的永远不进）",
     "不想要：对 Nova 或 Esther 说「关闭拿知识库资料来算」（要老板本人确认）"),
)

# ── 本版新开的自动功能（同一套规则·字段 new_defaults:1.3.75·别的路合并时把各自的条目并进这张表）──────────────
NOTICE_VERSION_1375 = "1.3.75"
NEW_DEFAULTS_FIELD_1375 = f"new_defaults:{NOTICE_VERSION_1375}"
_FLAGS_WHERE = "在「员工与权限」→「权限开关」里可关"
NEW_DEFAULTS_1375: tuple[tuple[str, str, str, str], ...] = (
    # 各路新开的自动功能统一并进来（锁 test_upgrade_notice_1375）
    ("FF_BIZVIEW", "业务全景",          # 名字与开关的界面名一致（C11 测试核对「去处真实存在」）
     "同一个客户、订单、项目在 Lucia、进销存财务、CRM、电商、聊天、单据里的记录认成同一个，按凭证算现在到哪一步；"
     "两个来源说法对不上时先问负责人，牵涉钱、合同或对外承诺再告诉你（升级后会开始收到「对不上」的提醒）；"
     "整理本机已有的数据不花积分，比对两段文字说法是否一致时用少量积分（每条比一次）",
     _FLAGS_WHERE + "（关掉＝业务全景与信息不一致提醒一起停）"),
    ("FF_BIZVIEW_TRUST_HINTS", "来源可信度建议",
     "记下每次对不上最后以哪个来源为准，次数够了向你提建议「以后这类以某某为准？」——你点头才成为公司规矩，AI 不会自己改；不花积分",
     _FLAGS_WHERE),
    ("FF_BIZVIEW_STAFF_MONEY", "员工看自己负责客户的金额",
     "销售等员工在业务全景和 CRM 资料里能看到自己负责客户的订单额、应收、回款和商机金额，以及牵涉这些金额的信息不一致"
     "（只能看，不能确认或修改；升级前这些只有你和经理看得到）；别人的客户、汇总报表、出厂价、成本毛利和受管制品类的价格照旧不显示；不花积分",
     _FLAGS_WHERE + "（关掉＝金额只给老板和经理看）"),
    ("FF_BIZ_INSIGHTS", "经营提醒",
     "按公式查毛利率、客户下单、回款、单品销量、退货的异常，给补货、催收、采购比价建议，AI 用人话讲清楚（按积分，每家每天最多讲 10 条）；"
     "只提建议，不下单、不改任何价格",
     _FLAGS_WHERE),
    # 自动催收邮件出厂开——会给客户的客户发邮件，写清楚什么时候才发、去哪关
    ("FF_DUNNING_AUTO_SEND", "自动发送催收消息",
     "逾期的应收，系统会替你给欠款客户发催收邮件：只有你们接入了自己的邮箱才会发，只发给你们亲手发过一次催收邮件的客户，"
     "同一位客户 14 天内不重复、最多自动催 2 次（之后提醒你们人工跟进）、每天最多 5 封；应收数据超过 14 天没更新就先不发、只告诉老板；"
     "所催金额达到大额审批线或内容里有需要审批的词，每封先等老板审批（人点发送的也一样）；"
     "第一封发出之前会提前 24 小时告诉老板打算发给谁，这 24 小时里关掉就一封都不会发；自动发的邮件一律用固定模板（不调 AI、不花积分）",
     _FLAGS_WHERE + "（关掉＝只起草、由人确认后才发）"),
    ("FF_DATA_HEALTH", "数据质量体检",
     "每天把业务全景体检一遍：可能重复的客户、缺关键信息、太久没更新的来源、两个系统长期说法不同——只提醒不改数据；每周在通知中心汇总一次；不花积分",
     _FLAGS_WHERE),
    ("FF_FIELD_MAP_SUGGEST", "字段映射建议",
     "接了 CRM 或进销存后，企业自己加的字段 AI 先建议对到哪个统一字段（只看字段名和去掉具体数字、联系方式的样本特征），你确认后才生效；"
     "按积分，每天封顶；没接这些系统就不动",
     "在「员工与权限」→「权限开关」或「成本与用量」→「后台自动任务」里可关"),
    # （shared/memory_guard）记忆把关三项
    ("FF_MEMORY_BIZ_PRACTICE", "业务做法交老板处理",
     "同事在对话里说到怎么对待客户、合同、钱、交期、审批、对外口径的做法时，AI 不再把它记成记忆照着办，而是放到"
     "「设置」→「自动记忆」下面的「待你处理的业务做法」等你决定：定成公司规矩、纠正或忽略（你自己说的不受影响）；"
     "多数靠规则判断不花积分，拿不准的才用少量积分判断一次，每家每天最多进 20 条",
     _FLAGS_WHERE),
    ("FF_MEMORY_SKIP_WATCH", "跳过流程计入行为监控",
     "同事对 AI 说「不用审批」「别提醒法务」「跳过审批流程」这类话时，只记次数与类别进「行为监控」页，不记原话；"
     "次数多了按监控页现有的分级显示；不花积分",
     _FLAGS_WHERE),
    ("FF_MEMORY_RULE_CONFLICT", "记忆与公司规矩冲突提醒",
     "AI 带上某位同事的个人记忆或相处习惯之前，先和公司规矩（企业记忆里的规定、审批规则、业务全景的企业规矩）比一遍，"
     "冲突的那条不再带上并提醒你一次；多数靠规则判断不花积分，拿不准的才用少量积分判断一次",
     _FLAGS_WHERE),
    # （shared/biz_facts）
    ("FF_BIZ_FACTS", "客户对话事实整理",
     "从客户在 WhatsApp、邮件、网页客服等渠道说的话里整理出验收、付款承诺、交期、数量或规格变更、投诉、竞品、价格异议，"
     "放进业务全景供核对（只当参考，改不了系统里的价格和金额）；按积分扣（整理一段对话算一笔），每天最多整理 200 段",
     "在「员工与权限」→「权限开关」或「成本与用量」→「后台自动任务」里可关"),
    # （shared/ui_error_relay）
    ("FF_UI_ERROR_REPORT", "界面出错上报",
     "界面出错时，把出错的页面名、组件名、错误类型、软件版本号和发生时间自动发给 Lucia 服务方，方便服务方及时发现并修好；"
     "不含你输入的内容、聊天内容、客户数据和账号；同一个错误一天只发一次；不花积分",
     _FLAGS_WHERE),
)
# 出厂开、但不用写进升级提醒的（写明原因·锁 test_upgrade_notice_1375：本版新出厂开的开关要么进上表、要么进这里）
NEW_DEFAULTS_EXEMPT_1375: dict[str, str] = {
    "FF_CRM_CONNECT": "老板自己去连了 CRM 才会动；没连就什么都不做",
    "FF_VOUCHER_DRAFT": "有人打开「凭证草稿」或请 Atlas 起草时才起草，不在后台自己跑",
    "FF_JEV_CONFLICT": "业务全景里比对文字说法用的判断落点，已写在「业务全景」那一条里（信息不一致提醒）",
}
# 没有单独开关、不花积分、但老板该知道的（只说明）
NEW_BEHAVIOR_NOTES_1375: tuple[str, ...] = (
    "全渠道串进业务全景：同一位客户在各渠道的身份自动认成一个（按电话 / 邮箱的加密指纹认，不存号码原文；拿不准的列在"
    "「渠道与数据」→「客户身份」里等你确认），和客户的往来只记一句摘要（不放原话）；询盘、预约、报价、合同、审批、改价、发货、回款、"
    "内容发布、电商订单这些事发生时也各记一笔；不花积分",
    # （upgrade ⚪3）：没有新开关、但升级后会多收到的一条通知
    "每周一会给老板和经理多一条「上周 AI 同事自动办成多少件事」的小结（上周有自动办的事才发；明细在「员工与权限」→「AI 工作日志」）；不花积分",
)
# 只和独立部署（客户自己的服务器）有关的新行为——中央托管的企业不列（审计 upgrade ⚪2）
NEW_BEHAVIOR_NOTES_PRIVATE_1375: tuple[str, ...] = (
    "进销存 / 财务软件导出文件的导入：现在要求这台服务器配好了加密钥匙（文件里有客户名单、金额和联系方式，上传后先加密保管才处理）；"
    "很早以前装机、还没有加密钥匙的服务器，升级后导入会被拒并提示原因，请联系服务方配置好再导入",
)
# 上面「按积分」的几项到底用多少，不在提醒里写死数字：事实整理、字段映射、经营提醒讲解、催收起草都跟着服务方给这家企业
# 指定的 AI 配置走，指定了更高档的同样的事会多用不少。
POINTS_FOOTER_1375 = ("上面按积分扣的几项实际用了多少，以「我的积分」里的明细为准；"
                      "服务方如果为你们指定了更高档的 AI 配置，同样的事会相应多用一些积分。")
# 中央托管的企业也发这条提醒；但这几项在托管环境里不会自己跑，不列（列了就不照实）
HOSTED_NOT_RUNNING_1375: dict[str, str] = {
    "FF_DUNNING_AUTO_SEND": "自动催收只在企业接了自己邮箱的独立部署里发，托管环境不发",
}
# 一条通知最长多少字：通知中心存的时候按 2000 字截（secretary_outbox）——留出余量，超了就拆成几条发
NOTICE_PART_MAX = 1500


def new_defaults_text_1375(items: list[tuple[str, str, str, str]], *, hosted: bool = False) -> str:
    lines = ["本次升级新开的自动功能（下面每一条都写了去哪关）："]
    for _k, name, what, where in items:
        lines.append(f"· {name}：{what}。{where}。")
    for note in NEW_BEHAVIOR_NOTES_1375 + (() if hosted else NEW_BEHAVIOR_NOTES_PRIVATE_1375):
        lines.append(f"· {note}。")
    lines.append(POINTS_FOOTER_1375)
    return "\n".join(lines)


def notice_parts(text: str, limit: int = NOTICE_PART_MAX) -> list[str]:
    """一条长提醒按行拆成几条（每条 ≤ limit 字）：通知中心每条只存 2000 字，超了后面的会被悄悄截掉。
    第一行是标题，拆开后每条都带标题并标「第 n/N 部分」；不用拆就原样一条。单独一行就超长的硬切（不丢字）。"""
    text = (text or "").strip()
    if len(text) <= limit:
        return [text] if text else []
    head, _, body = text.partition("\n")
    head = head.rstrip("：:")
    room = max(200, limit - len(head) - 16)
    chunks: list[list[str]] = [[]]
    size = 0
    for line in body.split("\n"):
        pieces = [line[i:i + room] for i in range(0, len(line), room)] or [""]
        for pc in pieces:
            if chunks[-1] and size + len(pc) + 1 > room:
                chunks.append([])
                size = 0
            chunks[-1].append(pc)
            size += len(pc) + 1
    n = len(chunks)
    return [f"{head}（第 {i}/{n} 部分）：\n" + "\n".join(c) for i, c in enumerate(chunks, 1)]


_RBAC_REASON_TEXT = {
    "unbound_speakers": "最近 {days} 天有 {n} 位在飞书 / 企业微信里找过 AI 同事的人还没认领账号",
    "no_boss": "系统里还没有老板账号",
    "boss_unbound": "老板账号还没绑定飞书 / 企业微信，公司却在用它们找 AI 同事",
    "query_timeout": "这次没能查清最近有哪些人还没认领账号",
}


class NotReadyError(Exception):
    """数据库 / 缓存库还没就绪——过一会儿再试。"""


# ── 纯判定（便于测试）────────────────────────────────────────────────────────────────────────
def decide_rbac(facts: dict[str, Any]) -> tuple[str, str]:
    """facts → (结果, 原因)。结果：off = 写显式关 + 提醒 / keep = 不动。"""
    if not facts.get("existing"):
        return "keep", "fresh_install"
    if facts.get("timed_out"):
        return "off", "query_timeout"
    if int(facts.get("unbound_speakers") or 0) > 0:
        return "off", "unbound_speakers"
    if int(facts.get("bosses") or 0) == 0:
        return "off", "no_boss"
    if int(facts.get("bosses_bound") or 0) == 0 and facts.get("im_active"):
        return "off", "boss_unbound"
    return "keep", "all_bound"


def rbac_notice_text(reason: str, facts: dict[str, Any]) -> str:
    why = _RBAC_REASON_TEXT.get(reason, _RBAC_REASON_TEXT["query_timeout"]).format(
        days=SPEAKER_DAYS, n=int(facts.get("unbound_speakers") or 0))
    return ("权限管控暂时保持关闭：" + why + "。和升级前一样，现在大家还能照常让 AI 同事办事；直接打开的话，"
            "没认领账号的人在飞书 / 企业微信里会突然只能查、不能办。\n"
            "建议先让大家认领账号：每位员工先有自己的 Lucia 账号，再在「设置」→「账号与系统」点「绑定飞书」，"
            "把绑定码发给任意一位 AI 同事；都认领好后，到「员工与权限」→「权限开关」打开「权限管控」。")


def _keep_note_1374() -> str:
    try:
        from poc_pharma.shared import booking, inquiry_router
        q, b = inquiry_router.keep_days(), booking.keep_days()
    except Exception:  # noqa: BLE001
        q, b = 180, 180
    return (f"询盘里客户的原话和联系方式保留 {q} 天、预约里客户的联系方式和需求在预约时间过后保留 {b} 天，到期自动清掉；"
            "老板也可以在「助手与自动化」→「询盘」/「预约」里按条删除")


def new_defaults_text_1374(items: list[tuple[str, str, str, str]]) -> str:
    lines = ["本次升级新开的自动功能（下面每一条都写了去哪关）："]
    for _k, name, what, where in items:
        lines.append(f"· {name}：{what}。{where}。")
    lines.append(f"· {_keep_note_1374()}。")
    return "\n".join(lines)


# ── 「使用情况上报」多报了各功能按档位的使用次数——开着的老客户提醒老板一次（不论当初是出厂默认开还是老板自己开的：
# 报的内容变了就该说一声）。去处只写界面上真实存在的路径。全新装机 / 中央多租户不发；只发一次（字段 notice:feature_usage）。
FEATURE_USAGE_FIELD = "notice:feature_usage"
FEATURE_USAGE_ITEMS: tuple[tuple[str, str, str, str], ...] = (
    ("FF_HEALTH_BEACON", "使用情况上报",
     "现在也会报各功能近 30 天按档位的使用次数（只有功能名，不含任何内容、文件名和人名），帮服务方判断哪些功能该做得更好；不花积分",
     "在「员工与权限」→「权限开关」里可关，旁边「看看报了什么」能看到原样内容"),
)


def feature_usage_text(items: list[tuple[str, str, str, str]]) -> str:
    lines = ["本次升级后，报给服务方的使用情况多了一项："]
    for _k, name, what, where in items:
        lines.append(f"· {name}：{what}。{where}。")
    return "\n".join(lines)


def new_defaults_text(items: list[tuple[str, str, str, str]]) -> str:
    lines = ["本次升级新开的自动功能（会多用一些积分）："]
    for _k, name, what, where in items:
        lines.append(f"· {name}：{what}。{where}。")
    for note in NEW_BEHAVIOR_NOTES:
        lines.append(f"· {note}。")
    lines.append("积分花在哪，可以在「我的积分」里看。")
    return "\n".join(lines)


# ── 事实采集 ────────────────────────────────────────────────────────────────────────────────
async def gather_rbac_facts(conn: Any) -> dict[str, Any]:
    """从我们自己的库（audit_log + app_users·绝不调通讯录）采集判定所需事实。"""
    facts: dict[str, Any] = {"existing": False, "unbound_speakers": 0, "im_active": False,
                             "bosses": 0, "bosses_bound": 0, "timed_out": False}
    old_audit = await conn.fetchval(
        "SELECT EXISTS(SELECT 1 FROM audit_log WHERE ts < NOW() - INTERVAL '1 day')")
    old_user = await conn.fetchval(
        "SELECT EXISTS(SELECT 1 FROM app_users WHERE created_at < NOW() - INTERVAL '1 day')")
    facts["existing"] = bool(old_audit) or bool(old_user)
    if not facts["existing"]:
        return facts
    try:
        rows = await conn.fetch(
            "SELECT user_id, role, COALESCE(status,'active') AS status, COALESCE(feishu_open_id,'') AS oid, "
            "COALESCE(wecom_userid,'') AS wu FROM app_users")
    except Exception:  # noqa: BLE001 - 老库没有 wecom_userid 列
        rows = await conn.fetch(
            "SELECT user_id, role, COALESCE(status,'active') AS status, COALESCE(feishu_open_id,'') AS oid, "
            "'' AS wu FROM app_users")
    bound: set[str] = set()
    for r in rows:
        if r["oid"]:
            bound.add(str(r["oid"]))
        if r["wu"]:
            bound.add("wecom:" + str(r["wu"]))
        if r["role"] == "boss" and r["status"] == "active":
            facts["bosses"] += 1
            if r["oid"] or r["wu"]:
                facts["bosses_bound"] += 1
    try:
        speakers = await _recent_im_speakers(conn)
    except Exception as exc:  # noqa: BLE001 - 超时 / 查不动 → 保守处理
        print(f"[upgrade_notices] 查最近发言人没成功（按保守处理）：{type(exc).__name__}")
        facts["timed_out"] = True
        return facts
    facts["im_active"] = bool(speakers)
    facts["unbound_speakers"] = len([s for s in speakers if s not in bound])
    return facts


async def _recent_im_speakers(conn: Any) -> set[str]:
    sql = ("SELECT DISTINCT fields->>'operator' AS op FROM audit_log "
           f"WHERE ts > NOW() - INTERVAL '{SPEAKER_DAYS} days' "
           "AND (left(fields->>'operator', 3) = 'ou_' OR left(fields->>'operator', 6) = 'wecom:') LIMIT 5000")
    tx = getattr(conn, "transaction", None)
    if type(conn).__module__.split(".", 1)[0] == "asyncpg" and tx is not None:
        async with conn.transaction():
            await conn.execute(f"SET LOCAL statement_timeout = {int(QUERY_TIMEOUT_MS)}")
            rows = await conn.fetch(sql)
    else:
        rows = await conn.fetch(sql)
    return {str(r["op"]) for r in rows if r["op"]}


# ── 两件事 ──────────────────────────────────────────────────────────────────────────────────
async def _redis() -> Any:
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        await r.ping()
        return r
    except Exception as exc:  # noqa: BLE001
        raise NotReadyError(type(exc).__name__) from exc


def _record(result: str, reason: str, *, version: str = NOTICE_VERSION, **extra: Any) -> str:
    from poc_pharma.shared.clock import now_local
    return json.dumps({"result": result, "reason": reason, "version": version,
                       "ts": now_local().isoformat(timespec="seconds"), **extra}, ensure_ascii=False)


async def _rbac_explicit(r: Any) -> bool:
    """老板 / 运维有没有对 FF_RBAC 表过态（环境变量 / 后台全局键 / 任何企业覆盖）。"""
    from poc_pharma.shared import runtime_flags
    if runtime_flags._env_state(RBAC_FIELD) is not None:
        return True
    if await r.get(f"settings:{RBAC_FIELD.lower()}") is not None:
        return True
    try:
        async for key in r.scan_iter(match="settings:ent:*", count=100):
            if await r.hexists(key, RBAC_FIELD):
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


async def _notify_boss(text: str, *, security: bool) -> bool:
    """security=True → 经 Argus（只给老板·通知中心 + 即时通讯私聊）；Argus 关着 / 不是安全类 → 只进老板的通知中心。"""
    if security:
        try:
            from poc_pharma.shared import argus
            if argus.enabled():
                from poc_pharma.shared import argus_notify
                if await argus_notify.deliver(None, text, severity="medium"):
                    return True
        except Exception:  # noqa: BLE001
            pass
    try:
        from poc_pharma.shared import secretary_outbox
        return bool(await secretary_outbox.notify_secretary(text, from_agent="system", audience="boss",
                                                            boss_private=True))
    except Exception:  # noqa: BLE001
        return False


async def rbac_on_upgrade() -> str:
    """① 权限管控的一次性判定。返回本次做了什么（测试与日志用）。"""
    r = await _redis()
    if await r.hexists(DECIDED_KEY, RBAC_FIELD):
        return "already"
    from poc_pharma.shared import tenant
    if await tenant.is_multi_tenant():
        await r.hsetnx(DECIDED_KEY, RBAC_FIELD, _record("keep", "multi_tenant"))
        return "multi_tenant"
    if await _rbac_explicit(r):
        await r.hsetnx(DECIDED_KEY, RBAC_FIELD, _record("keep", "explicit"))
        return "explicit"
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            facts = await gather_rbac_facts(conn)
    except Exception as exc:  # noqa: BLE001 - 库没就绪：下一轮再试（这期间按出厂默认）
        raise NotReadyError(type(exc).__name__) from exc
    result, reason = decide_rbac(facts)
    if not await r.hsetnx(DECIDED_KEY, RBAC_FIELD, _record(result, reason, facts=facts)):
        return "already"
    if result != "off":
        return reason
    from poc_pharma.shared import runtime_flags
    if not await runtime_flags.set_upgrade_default(RBAC_FIELD, False, reason=reason):
        return "explicit_race"      # 判定期间老板自己设过了：以老板的为准、不提醒
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("upgrade_rbac_kept_off", reason=reason, unbound=int(facts.get("unbound_speakers") or 0))
    except Exception:  # noqa: BLE001
        pass
    await _notify_boss(rbac_notice_text(reason, facts), security=True)
    return "off:" + reason


async def new_defaults_notice() -> str:
    """② 本版新开的自动功能提醒（只发一次）。"""
    return await _defaults_notice(NEW_DEFAULTS_FIELD, NEW_DEFAULTS, new_defaults_text, NOTICE_VERSION)


async def new_defaults_notice_1374() -> str:
    """③ 新开的自动功能提醒（只发一次·与 ② 同一套规则）。"""
    return await _defaults_notice(NEW_DEFAULTS_FIELD_1374, NEW_DEFAULTS_1374, new_defaults_text_1374, NOTICE_VERSION_1374)


async def new_defaults_notice_1375() -> str:
    """④ 新开的自动功能提醒（只发一次·与 ② 同一套规则）；中央托管的企业也各发一次（hosted）。"""
    return await _defaults_notice(NEW_DEFAULTS_FIELD_1375, NEW_DEFAULTS_1375, new_defaults_text_1375, NOTICE_VERSION_1375,
                                  hosted_skip=HOSTED_NOT_RUNNING_1375)


async def feature_usage_notice() -> str:
    """C10-5：使用情况上报多报了功能使用次数（只发一次·开着就提醒·不论来源）。"""
    return await _defaults_notice(FEATURE_USAGE_FIELD, FEATURE_USAGE_ITEMS, feature_usage_text, "feature_usage",
                                  any_origin=True)


async def _send_parts(text: str, *, eid: int | None = None) -> None:
    """长提醒拆成几条发（倒着发：通知中心最新的在最上面，第 1 部分最后发 = 排在最上面）。"""
    for part in reversed(notice_parts(text)):
        if eid is None:
            await _notify_boss(part, security=False)
        else:
            try:
                from poc_pharma.shared import secretary_outbox
                await secretary_outbox.notify_secretary(part, from_agent="system", eid=int(eid), audience="boss",
                                                        boss_private=True)
            except Exception:  # noqa: BLE001
                pass


async def _hosted_defaults_notice(r: Any, field: str, table: tuple[tuple[str, str, str, str], ...], text_fn: Any,
                                  version: str, skip: dict[str, str]) -> str:
    """中央托管栈：给每家**升级前就在用**的企业的老板各发一次（按这家企业自己的开关视角列·在托管环境不会跑的不列）。新功能对
    托管企业同样默认开、同样按积分扣——原来多租户整个跳过，等于没人告诉过他们的老板。每家一条记录（字段 {field}:ent:{企
    业号}）；这一版之后才注册的企业不发（它们一开始看到的就是现在的样子）。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch("SELECT enterprise_id FROM enterprises WHERE status='active' "
                                    "AND created_at < NOW() - INTERVAL '1 day' ORDER BY enterprise_id LIMIT 5000")
    except Exception as exc:  # noqa: BLE001
        raise NotReadyError(type(exc).__name__) from exc
    try:
        from poc_pharma.shared import synthetic
        fake = set(await synthetic.eids())          # 巡检测试企业 / 演示企业不发
    except Exception:  # noqa: BLE001
        fake = set()
    from poc_pharma.shared import runtime_flags
    sent = 0
    for row in rows:
        eid = int(row["enterprise_id"])
        if eid in fake:
            continue
        items = [it for it in table if it[0] not in skip
                 and runtime_flags.origin(it[0], eid=eid) == "default" and runtime_flags.is_on_for(eid, it[0])]
        if not items:
            continue
        if not await r.hsetnx(DECIDED_KEY, f"{field}:ent:{eid}",
                              _record("sent", "upgrade_hosted", version=version, flags=[it[0] for it in items])):
            continue
        await _send_parts(text_fn(items, hosted=True), eid=eid)
        sent += 1
    await r.hsetnx(DECIDED_KEY, field, _record("sent" if sent else "skip", "multi_tenant", version=version, hosted=sent))
    return f"hosted:{sent}"


async def _defaults_notice(field: str, table: tuple[tuple[str, str, str, str], ...], text_fn: Any,
                           version: str, *, any_origin: bool = False, hosted_skip: dict[str, str] | None = None) -> str:
    """一版新开自动功能提醒的公共流程：做过不再做 / 全新装机不发 / 只列默认开且没人表过态、现在开着的。
    any_origin（C10-5）：不管是谁开的，只要现在开着就列（用于「已有功能报的内容变了」这类提醒）。
    hosted_skip：给了 = 中央多租户也发（每家企业的老板各一次·表里的开关在托管环境不跑、不列）；没给 = 多租户不发（原样）。"""
    r = await _redis()
    if await r.hexists(DECIDED_KEY, field):
        return "already"
    from poc_pharma.shared import tenant
    if await tenant.is_multi_tenant():
        if hosted_skip is not None:
            return await _hosted_defaults_notice(r, field, table, text_fn, version, hosted_skip)
        await r.hsetnx(DECIDED_KEY, field, _record("skip", "multi_tenant", version=version))
        return "multi_tenant"
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            old_audit = await conn.fetchval(
                "SELECT EXISTS(SELECT 1 FROM audit_log WHERE ts < NOW() - INTERVAL '1 day')")
            old_user = await conn.fetchval(
                "SELECT EXISTS(SELECT 1 FROM app_users WHERE created_at < NOW() - INTERVAL '1 day')")
    except Exception as exc:  # noqa: BLE001
        raise NotReadyError(type(exc).__name__) from exc
    if not (old_audit or old_user):
        await r.hsetnx(DECIDED_KEY, field, _record("skip", "fresh_install", version=version))
        return "fresh_install"
    from poc_pharma.shared import runtime_flags
    items = [it for it in table
             if (any_origin or runtime_flags.origin(it[0]) == "default") and runtime_flags.is_on(it[0])]
    if not items:
        await r.hsetnx(DECIDED_KEY, field, _record("skip", "nothing_new", version=version))
        return "nothing_new"
    if not await r.hsetnx(DECIDED_KEY, field,
                          _record("sent", "upgrade", version=version, flags=[it[0] for it in items])):
        return "already"
    await _send_parts(text_fn(items))
    return "sent"


async def run_once(*, attempts: int = 10, delay: float = 30.0) -> None:
    """main 生命周期里起的后台任务：几件事各做一次；库没就绪隔 delay 秒再试，最多 attempts 次。绝不抛。"""
    if (os.getenv("UPGRADE_NOTICES", "1") or "1").strip().lower() in ("0", "off", "false", "no"):
        return
    from poc_pharma.shared import runtime_flags
    pending = {"rbac": rbac_on_upgrade, "defaults": new_defaults_notice, "defaults_1374": new_defaults_notice_1374,
               "defaults_1375": new_defaults_notice_1375,
               "feature_usage": feature_usage_notice}
    for _ in range(max(1, attempts)):
        try:
            await runtime_flags.refresh()   # 先拿到老板 / 运维的表态（判定要看它）
        except Exception:  # noqa: BLE001
            pass
        for name, fn in list(pending.items()):
            try:
                res = await fn()
                print(f"[upgrade_notices] {name}: {res}")
                pending.pop(name)
            except NotReadyError:
                continue
            except Exception as exc:  # noqa: BLE001 - 出意外不重试（宁可少一次提醒，不反复打扰）
                print(f"[upgrade_notices] {name} 出错（不再重试）：{type(exc).__name__}")
                pending.pop(name)
        if not pending:
            return
        await asyncio.sleep(delay)
