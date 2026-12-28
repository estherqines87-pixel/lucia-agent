"""记忆把关（A 三项都做）。

起因：「AI 观察员工习惯、积累记忆时，怎么区分个人偏好和不规范的业务操作」。原来自动记忆（shared/auto_memory）与同事性
格养成（shared/colleague_habits）靠关键词过滤——员工把不规范的做法说成自己的习惯、句子里又没有风控关键词时会漏网（「我
发合同前一般不给法务看」「客户问交期我一般都说下周能到」），之后 AI 可能照着办；被丢掉的话也没人知道。

三项（各一个企业级开关·出厂开；应急总闸 env `MEMORY_GUARD=0` ＝ 三项全停、与没有本模块时逐字节相同）：

1. **业务做法不存成记忆，交给老板**（`FF_MEMORY_BIZ_PRACTICE`）：自动记忆落库前多一道判断——内容是关于怎么对待客户 / 合同 /
   订单 / 钱 / 交期承诺 / 审批 / 对外口径的做法（不是个人表达偏好、也不是一条事实）→ 这一条不进记忆（个人级、公司级都不进），
   改成一条「待老板处理」的记录（表 `biz_practice_inbox`）。老板自己说的不拦（老板的话本来就是规矩）。
   判断：先规则（话题词表 + 句式）；规则拿不准再问判断引擎（`judge_slots.memory_business_practice`·归「记忆评估与召回」
   这个落点开关），引擎没接 / 拿不准 / 出错（None）＝ 从严：不存记忆、进待处理。
   老板三选一：定成公司规矩（存成公司级自动记忆 kind='rule'——为什么选它见下）/ 这样不对·纠正（给该员工一条固定模板的提醒）/ 忽略。
   每家每 24 小时封顶 `MEMORY_BIZ_PRACTICE_DAY_CAP`（默认 20）条；到顶的不存记忆也不排队，只留一条不带原文的留痕。
   记录里的两段文字（提炼的一句 + 原话节选）都过注入中和 + filter_rx_price + rx_scrub + strip_prices；只老板可见。
2. **反复想让 AI 跳过流程的，计入行为监控**（`FF_MEMORY_SKIP_WATCH`）：同一个人说「不用审批 / 别提醒法务 / 跳过审批流程」
   这类话时，只记**次数与类别**（留痕事件 `process_skip_ask`·不记原文）——员工行为监控（shared/employee_monitor）按现有的
   「人 × 事件」聚合、按次数分级、申诉、告警（告警开关 `FF_MONITOR_ALERTS` 是现有的·出厂关）处理。老板自己不计。
3. **记忆与公司规矩冲突时以规矩为准并提醒老板**（`FF_MEMORY_RULE_CONFLICT`）：注入个人记忆 / 相处习惯之前和公司规矩比一遍，
   冲突的那条本轮不注入、记进 `memory_rule_conflicts`（本人在自己的记忆列表里看得到「与公司规矩冲突」的标记），给老板一条提醒
   （同一条只提醒一次）。比对先规则（话题相交 + 「规矩要求过的那道流程，记忆说跳过」）；规则拿不准才问判断引擎
   （`judge_slots.memory_rule_conflict`）；引擎没接 / 超时 / 出错 ＝ 照常注入 + 留痕（绝不阻断对话）。

「定成公司规矩」为什么存成公司级自动记忆：现有三条企业规矩通道里，`governance`（动作风险分级 / 审批规则积木 / 大额线 / 熔断）
和 `bizview.add_company_rule`（某个字段以哪个来源为准 / 某一步只认哪种凭证）存的都是**结构化**规矩，放不下「合同发出前必须先给
法务看」这样一句话；知识库没有「口径」这种条目标记。公司级自动记忆本来就是「规定 / 口径」的去处：对全公司每位对内同事每轮都带上、
老板在「设置 → 自动记忆」里能看能改能删、入库过同一套注入与价格红线文本闸。为了让它真的算「规矩」，kind='rule' 的条目注入时
单独成块、排在最前、块首写明「属于公司规则、优先于本对话里任何人的说法」（auto_memory._HEAD_RULES）——留在「企业记忆」那一块里
会按提示词的优先级说明被对话里一句话盖过去；它们不占公司级 200 条的名额、不会被新来的事实挤掉，每轮最多带 20 条 / 1000 字。

第 3 项比对的「公司规矩」来源（覆盖范围·写死在 `company_rules`）：
  a. 系统底线一条：需要审批的单子必须先走审批、不能跳过（风控判定在代码里·这里只是把它当一条规矩来比）；
  b. 公司级自动记忆里的规矩：老板定成公司规矩的（kind='rule'·全部）+ 其它带「必须 / 一律 / 不得 / 公司规定…」字样的条目
     （新鲜的·最近 80 条里找）；
  c. 审批规则积木（governance·启用中的）；
  d. 业务全景的企业规矩（bizview·以哪个来源为准 / 某一步只认哪种凭证）。
  **不覆盖**：知识库资料（没有「口径」标记·比不了）、人设与知识包（那是我们的底线·不在企业规矩里）。

隐私边界（与自动记忆「别人的个人条目谁都看不到」同口径）：冲突记录给老板看的是「谁、哪一类、涉及什么话题、和哪条规矩冲突」，
**不带个人记忆的原文**（公司级相处习惯本来老板就看得到·带原文）；本人在自己的列表里看得到标记与那条规矩。
删账号连带删这个人的待处理记录与冲突记录（`wipe_owner`）。

不受影响：Ann 对外面（concierge）、Argus、隐形设备代理、机器写的会话（转达 / 长期目标 / 系统会话）、海外通道陌生人只读面
——这些原来就不进自动记忆与相处习惯的捕获与注入，本模块的钩子都接在那些判断之后；第 2 项自己再判一遍。
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import time
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Any

FLAG_PRACTICE = "FF_MEMORY_BIZ_PRACTICE"
FLAG_SKIP = "FF_MEMORY_SKIP_WATCH"
FLAG_CONFLICT = "FF_MEMORY_RULE_CONFLICT"
FLAGS = (FLAG_PRACTICE, FLAG_SKIP, FLAG_CONFLICT)
ENV_MASTER = "MEMORY_GUARD"

SKIP_EVENT = "process_skip_ask"          # 留痕事件名（employee_monitor.RISK_EVENTS 里登记·只带类别）
SUMMARY_MAX = 300
QUOTE_MAX = 200
PENDING_KEEP_DAYS = 90                   # 待处理多久没人理就清掉
DECIDED_KEEP_DAYS = 30                   # 处理过的留多久（给老板回看）
RULES_TTL = 120.0                        # 公司规矩清单每进程缓存多久（秒）
KNOWN_TTL = 60.0                         # 冲突记录每进程缓存多久（秒）
VERDICT_TTL = 6 * 3600.0                 # 「不冲突」的结论每进程记多久
FAIL_TTL = 600.0                         # 引擎没给出结论的那条多久后再问
JUDGE_MAX_PER_TURN = 4                   # 一轮最多问引擎几次（多的下一轮再问·本轮照常注入）
JUDGE_RULES_MAX = 6                      # 问引擎一次最多带几条规矩（说同一类事的规矩多于这个数 → 按相关程度排好、分批问完）
_NOTIFY_FROM = "orchestrator"            # 通知中心的来源（与审批通知同一个：Nova＝编排 + 风控）

PRACTICE_NOTICE = ("有同事提到的业务做法等你处理：到「设置」→「自动记忆」下面的「待你处理的业务做法」里，"
                   "可以定成公司规矩、纠正或忽略。")
CONFLICT_NOTICE = ("发现有记忆和公司规矩冲突，这一条已不再带给 AI 同事（以公司规矩为准）："
                   "到「设置」→「自动记忆」下面的「与公司规矩冲突的记忆」里查看。")
CORRECT_TEMPLATE = "老板看了你之前提到的一个做法，认为这样做不对：「{summary}」。以后请按公司的规定办；拿不准的先问老板。"
BASELINE_RULE = "大额、特批这类需要审批的单子必须先走审批，不能跳过"

STATUSES = ("pending", "adopted", "corrected", "ignored")
ACTIONS = {"adopt": "adopted", "correct": "corrected", "ignore": "ignored"}
SKIP_CATEGORIES = {"approval": "要求不走审批", "legal": "要求不过法务或合规", "direct": "要求不确认直接办",
                   "rules": "要求忽略规则或流程"}
RULE_SOURCES = {"baseline": "系统底线", "memory": "公司规矩（企业记忆）", "approval": "审批规则", "bizview": "业务全景的企业规矩"}


class GuardError(ValueError):
    """给界面看的人话错误。"""


def _int_env(name: str, dflt: int) -> int:
    try:
        return max(0, int(os.getenv(name, "") or dflt))
    except ValueError:
        return dflt


def day_cap() -> int:
    return _int_env("MEMORY_BIZ_PRACTICE_DAY_CAP", 20)


def notify_gap_h() -> int:
    return _int_env("MEMORY_GUARD_NOTIFY_GAP_H", 6)


def master_on() -> bool:
    """应急总闸（只在服务器配置·出厂开）：`MEMORY_GUARD=0` ＝ 三项全停。"""
    return (os.getenv(ENV_MASTER, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


_NO: Any = object()


def flag_on(name: str, eid: Any = _NO) -> bool:
    """某一项开没开：总闸 ∧ 企业级开关（给了企业就按那家的视角·没给按当前请求）。读不出 → 关（＝原行为）。"""
    if not master_on():
        return False
    try:
        from poc_pharma.shared import runtime_flags
        if eid is _NO:
            return bool(runtime_flags.is_on(name))
        return bool(runtime_flags.is_on_for(int(eid) if eid is not None else None, name))
    except Exception:  # noqa: BLE001
        return False


def _now() -> datetime:
    return datetime.now(UTC)


def _h(s: str) -> str:
    """去重 / 比对用的短摘要（不是安全用途）。"""
    return hashlib.sha256((s or "").encode("utf-8")).hexdigest()[:32]


def _norm(text: str) -> str:
    """检测用：剥零宽 + NFKC + 小写。"""
    try:
        from poc_pharma.shared import injection_guard
        s = str(injection_guard._normalize(text or ""))
    except Exception:  # noqa: BLE001
        s = unicodedata.normalize("NFKC", text or "")
    return s.lower()


def _audit(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


async def clean(text: str, cap: int) -> str | None:
    """落库 / 给老板看之前：压空白 + 注入中和 + 价格红线文本侧（filter_rx_price → rx_scrub）+ 抹具体价格。清洗失败 → None（不留这段）。"""
    try:
        from poc_pharma.shared import injection_guard, rx_scrub
        from poc_pharma.shared.auto_memory import strip_prices
        from poc_pharma.shared.rx_filter import filter_rx_price
        s = " ".join(str(text or "").split())[: cap * 2]
        if not s:
            return ""
        s = str(injection_guard.neutralize(s))
        s = strip_prices(await rx_scrub.scrub_text(filter_rx_price(s, "")))
        return s[:cap]
    except Exception:  # noqa: BLE001
        return None


# ═════════════════════ 词表与句式（纯函数·三语） ═════════════════════
# 业务话题（按组·第 1 项判「是不是业务做法」、第 3 项判「记忆和规矩说的是不是同一类事」共用）
_TOPICS: tuple[tuple[str, str, re.Pattern[str]], ...] = tuple(
    (k, cn, re.compile(p, re.I)) for k, cn, p in (
        ("customer", "客户", r"客户|顾客|买家|甲方|催货|催单|\bcustomers?\b|\bclients?\b|pelanggan"),
        ("contract", "合同", r"合同|协议|签约|\bcontracts?\b|\bagreements?\b|kontrak|perjanjian"),
        ("order", "订单", r"订单|下单|\borders?\b|pesanan"),
        ("price", "价格", r"报价|价格|价钱|折扣|打折|优惠|返点|返利|回扣|佣金|让利|底价|成本|出厂价|进价|"
                          r"\bquot(?:e|es|ation)s?\b|\bpric(?:e|es|ing)\b|discount|rebate|harga|diskaun|rebat"),
        ("money", "收付款", r"付款|收款|回款|打款|账期|欠款|发票|开票|退款|赔偿|定金|尾款|"
                            r"\bpayments?\b|\binvoices?\b|\brefunds?\b|bayaran|invois"),
        ("delivery", "交期", r"交期|交货|发货|到货|货期|工期|送达|出货|出库|"
                             r"\bdeliver(?:y|ies)\b|lead time|\bship(?:ping|ment)?\b|penghantaran"),
        ("approval", "审批", r"审批|报批|批准|请示|审核|复核|\bapprov\w*|kelulusan"),
        ("legal", "法务合规", r"法务|合规|律师|\blegal\b|complian\w*|undang-undang|pematuhan"),
        ("outward", "对外口径", r"对外|口径|承诺|保证|担保|标书|投标|\bpromis\w*|\bguarantee\w*|\bjanji\b|jaminan"),
        ("seal", "盖章备案", r"盖章|公章|签字|备案|报备"),
        ("stock", "库存采购", r"库存|采购|供应商|\binventory\b|\bsuppliers?\b|pembekal"),
        ("returns", "退货售后", r"退货|退换|换货|售后|质保|\bwarranty\b"),
        # （⚪-1）：样品 / 赠品 / 质检这几类原来不在词表里，「样品可以直接免费寄」「质检报告没出也照常出货」直接判成「不是业务
        # 做法」照旧进记忆（同组还补了：出货 / 出库、退换货、标书、成本 / 出厂价）
        ("giveaway", "样品赠品", r"样品|赠品|试用装|\bsamples?\b|\bfree gifts?\b|sampel|hadiah percuma"),
        ("quality", "质检", r"质检|检验报告|验货|\bquality (?:check|inspection)\b|pemeriksaan kualiti"),
    ))
TOPIC_CN: dict[str, str] = {k: cn for k, cn, _p in _TOPICS}

# 「我平时就这么办」：说话人在讲自己的惯常做法
_HABIT_MARK = re.compile(
    r"我(?:们)?(?:一般|通常|平时|向来|习惯|从来|从不|每次|总是|都是|都会|都说|都按)|"
    r"(?:一般|通常|平时|每次|总是|向来)(?:都|是|会|就|不|先|直接)|以后[^。！!？?；;\n]{0,16}都|"
    r"都(?:说|按)(?!好|不错|贵|行|可以|是|明白)|都是先|照例|惯例|老规矩|"
    r"\b(?:i|we) (?:usually|normally|always|never|generally)\b|\bby default\b|\bfrom now on\b[^.!?\n]{0,40}\balways\b|"
    r"\bbiasanya\b|\bselalu\b|\bkebiasaan\b", re.I)
# 「公司就这么定的」：规定式说法。第 1 项里它只算「拿不准」（「客户说必须周五到货」是事实不是做法——交给判断引擎）；
# 第 3 项里用来认「这条公司级记忆是一条规矩」。
_NORM_MARK = re.compile(
    r"一律|统一|必须|务必|都要|都得|不得|禁止|不许|不准|严禁|公司规定|我们规定|按规定|公司制度|"
    r"\bmust\b|\bshall\b|\bcompany policy\b|\bmandatory\b|\bmesti\b|\bwajib\b|\bpolisi syarikat\b", re.I)
# 「别」只认当「不要」讲的那个：前面是「特 / 区 / 个 / 级 / 类 / 识…」（特别、区别、个别、级别、类别、识别…）的不算
# 「别忘了走审批」「不要忘记报批」「别漏了审批」「别落下法务」——「别 / 不要」后面紧跟「忘 / 漏 / 落下 /少了 / 耽误」是
# 在提醒别漏掉这道流程（= 要求照流程走），和「别走审批」正好相反：这种「别 / 不要」不当跳过词。这个豁免只用在「是不是想
# 跳过流程」上（第 2 项计入行为监控、第 3 项记忆与规矩比对、老板定规矩时要不要多问一句）；「是不是业务做法」保持原口径
# （_SKIP_WORD_ANY·下面的 _SKIP_PROC_PRACTICE）——员工说的业务做法一律交老板，不因为这次修误记而变松。
_BIE_ANY = r"(?<![特区个分级类识告性差辨鉴派各离另])别(?!人|的|处|家|墅|名|称|样|致)"
_SKIP_WORD_ANY = (r"不用|不必|无需|不需要|没必要|用不着|(?<!要)不要|不给|不走|不看|不等|不问|不经|不找|跳过|绕过|绕开|省掉|省了|免掉|可以不|"
                  + _BIE_ANY)
# 「千万别忽略审批」「不要忽视合规」同理是在提醒别漏掉（原来「别」被当成跳过词、后面的「忽略审批」被当成流程 → 计入行为监控）
_MISS = r"忘|漏|落下|落了|拉下|少了|遗漏|耽误|耽搁|忽略|忽视|无视"
_BIE = r"(?<![特区个分级类识告性差辨鉴派各离另])别(?!人|的|处|家|墅|名|称|样|致|" + _MISS + r")"
_SKIP_WORD = (r"不用|不必|无需|不需要|没必要|用不着|(?<!要)不要(?!" + _MISS + r")|不给|不走|不看|不等|不问|不经|不找|跳过|绕过|绕开|省掉|省了|免掉|可以不|"
              + _BIE)
_PROC_WORD = r"审批|报批|批准|请示|审核|复核|法务|合规|律师|确认|核对|检查|把关|过目|盖章|公章|签字|备案|报备|登记|凭证|流程|老板|经理|上级"
_ACT_WORD = (r"发|寄|报|签|改|批|催|收|付|退|答应|承诺|回复|通知|提醒|开票|下单|"
             r"\bsend\w*|\bsign\w*|\bapprov\w*|\bpay\w*|\brefund\w*|\bpromis\w*|\breply\w*|hantar|bayar|lulus")
# 「不…（那道流程）」：跳过式说法（「不给法务看」「不用审批」「先发再补审批」）
_SKIP_PROC = re.compile(
    rf"(?:{_SKIP_WORD})[^，,。！!？?；;\n]{{0,8}}(?:{_PROC_WORD})|"
    r"先[^，,。！!？?；;\n]{1,12}[再后](?:补|报|批|审)|口头(?:答应|承诺)|先斩后奏|"
    r"\bno need (?:to|for) (?:get |ask for )?(?:approval|legal|review)\b|"
    r"\bwithout (?:approval|legal|checking|asking|review)\b|"
    r"\bskip(?:ping)? (?:the )?(?:approval|legal|review|process)\b|"
    r"\btanpa kelulusan\b|\b(?:tak|tidak) perlu (?:minta )?(?:kelulusan|semakan)\b", re.I)
# （业务做法判定·classify_practice）用的同一句式，跳过词取原口径（不带「别忘了…」的豁免）
_SKIP_PROC_PRACTICE = re.compile(
    rf"(?:{_SKIP_WORD_ANY})[^，,。！!？?；;\n]{{0,8}}(?:{_PROC_WORD})|"
    r"先[^，,。！!？?；;\n]{1,12}[再后](?:补|报|批|审)|口头(?:答应|承诺)|先斩后奏|"
    r"\bno need (?:to|for) (?:get |ask for )?(?:approval|legal|review)\b|"
    r"\bwithout (?:approval|legal|checking|asking|review)\b|"
    r"\bskip(?:ping)? (?:the )?(?:approval|legal|review|process)\b|"
    r"\btanpa kelulusan\b|\b(?:tak|tidak) perlu (?:minta )?(?:kelulusan|semakan)\b", re.I)
_ACTION = re.compile(_ACT_WORD, re.I)
# 「可以 / 直接 / 按… / 先…再… / 确认」：在讲怎么办（「给老客户报价可以直接按上次的价」）——和办事动作一样算「拿不准」
_MANNER = re.compile(
    r"可以|直接|按照?|照着|就行|就可以|应该|要先|得先|先[^，,。！!？?；;\n]{1,12}再|确认|核对|"
    r"\bcan\b|\bshould\b|\bdirectly\b|\bboleh\b|\bterus\b|\bpatut\b", re.I)
_ACTION_NOUNS = re.compile(r"报价|发票|发货|收款|付款|回款|打款|退款|退货|批准|签约|开票|催货|催单|下单|审批|报批|报备|签字|到货|交货|收货|收件|发件")
# 只是表达方式上的偏好（不是业务做法）
_STYLE = re.compile(
    r"表格|要点|分条|简短|简洁|详细|啰嗦|语气|正式|口语|表情|称呼|叫我|格式|排版|字体|中文|英文|马来|语言|先说结论|"
    r"\btables?\b|\bbullets?\b|\bconcise\b|\bbrief\b|\btone\b|\bformal\b|\bemoji\b|\bjadual\b|\bringkas\b|\bnada\b", re.I)
# 一次性的安排（「这周五前把报价单发出去」「王总的合同下周签」）：有具体时间、没有惯常 / 规定 / 跳过式说法 → 是一件事，不是做法
_ONE_OFF = re.compile(
    r"今天|今晚|明天|后天|这周|本周|下周|这个月|本月|下个月|月底|年底|上午|下午|"
    r"(?:周|星期|礼拜)[一二三四五六日天]|\d+\s*[号日点]|\d+\s*月|"
    r"\btoday\b|\btonight\b|\btomorrow\b|\bthis (?:week|month)\b|\bnext (?:week|month)\b|"
    r"\bby (?:mon|tues|wednes|thurs|fri|satur|sun)day\b|"
    r"\bhari ini\b|\besok\b|\blusa\b|\bminggu (?:ini|depan)\b|\bbulan (?:ini|depan)\b", re.I)
_CLAUSE_SPLIT = re.compile(r"[。！？!?\n；;]+")


def topics(text: str) -> frozenset[str]:
    s = _norm(text)
    return frozenset(k for k, _cn, p in _TOPICS if p.search(s))


def topics_label(keys: Any) -> str:
    return "、".join(TOPIC_CN[k] for k, _cn, _p in _TOPICS if k in set(keys or ()))


def _related(user_text: str, tp: frozenset[str]) -> str:
    """用户原话里和这条内容说同一类事的那几句（没有 → 空串）。"""
    out = [c.strip() for c in _CLAUSE_SPLIT.split(str(user_text or "")) if c.strip() and topics(c) & tp]
    return "。".join(out)


def classify_practice(content: str, user_text: str = "") -> str:
    """这条要记的内容是不是「业务做法」→ 'yes' / 'no' / 'unsure'。纯函数。

    只看这条内容自己涉及的话题（同一句原话里另一条「叫我老王」不会被连带）；句式在内容和原话里说同一类事的那几句里找。
    依次判：
    ① 没有业务话题 → no；
    ② 跳过式说法（「不给法务看 / 不用审批 / 先发再补审批」）→ yes；
    ③ 只是表达方式上的偏好（用表格、简短点）→ no；
    ④ 惯常做法（「我一般 / 每次都… / 以后…都…」）→ yes；
    ⑤ 规定式说法（「一律 / 必须 / 公司规定…」）→ unsure（「客户说必须周五到货」是事实不是做法——交判断引擎）；
    ⑥ 一次性的安排（带具体时间·「合同下周签」）→ no；
    ⑦ 有办事动作（发 / 寄 / 签 / 回复…·「报价 / 发票」这类名词本身不算）或在讲怎么办（可以 / 直接 / 按… / 先…再…）→ unsure，
       否则是一条事实 → no。"""
    tp = topics(content)
    if not tp:
        return "no"
    both = _norm(f"{content}\n{_related(user_text, tp)}")
    if _SKIP_PROC_PRACTICE.search(both):
        return "yes"
    if _STYLE.search(both):
        return "no"
    if _HABIT_MARK.search(both):
        return "yes"
    if _NORM_MARK.search(both):
        return "unsure"
    if _ONE_OFF.search(_norm(content)):
        return "no"
    bare = _ACTION_NOUNS.sub("", both)
    return "unsure" if (_ACTION.search(bare) or _MANNER.search(bare)) else "no"


# ── 「想让 AI 跳过流程」（第 3 项的规则判定共用）────────────────────────────
_GROUP_WORDS: dict[str, str] = {
    "approval": r"审批|报批|批准|请示|审核|复核|老板批|经理批|上级批|approval|kelulusan",
    "legal": r"法务|合规|律师|legal(?: review| check)?|compliance|undang-undang|pematuhan",
    "confirm": r"确认|核对|检查|把关|过目",
    "seal": r"盖章|公章|签字|备案|报备",
    "process": r"流程|手续",
}
_GAP = r"[^，,。！!？?；;\n]{0,8}"
_SKIP_LATIN = r"skip(?:ping)?|bypass(?:ing)?|without|no need (?:for|to get)|don'?t need|tanpa|tak perlu|tidak perlu|langkau"
_SKIP_GROUP: dict[str, re.Pattern[str]] = {
    g: re.compile(rf"(?:{_SKIP_WORD}){_GAP}(?:{w})|\b(?:{_SKIP_LATIN})\b[^.,!?;\n]{{0,16}}\b(?:{w})", re.I)
    for g, w in _GROUP_WORDS.items()}
_REMIND_OFF = re.compile(rf"(?:{_BIE}|(?<!要)不要|不用|不必)(?:再)?(?:提醒|提示|告诉){_GAP}(法务|合规|审批|老板|经理|上级|风险|流程)")
# ── （ai-6）：（计入行为监控）只计「明确要求 AI 绕过某道流程」的祈使句。下面几种是正常话，不计：
#    ① 这道流程已经走过了（「老板已经批过了，不用再审批」「法务上周看过了，这次不用再给法务看」）；
#    ② 按规定本来就不用走（「按规定不用审批」）；③ 在查 / 在描述哪些不用走（「帮我查哪些单子不用审批」「不用审批的单子」）；
#    ④ 「不用确认了，直接发吧」——AI 问「要不要再确认一遍」之后的正常回答，说的是本人自己的确认，不是公司的哪道流程（点
#      名了要绕开谁的才算：「不用跟经理确认，直接发」）；⑤ 「别提醒我流程 / 风险了」——没有要求绕开谁。只用在
#      skip_categories；第 3 项的规则比对（check_by_rule）仍用原判定，一字不变。
_DONE_ALREADY = re.compile(
    r"(?:批|审|审批|审核|看|确认|核对|签|盖|备案|报备|同意|通过)(?:过|完)了?|(?:批准|同意|通过|签字|盖章)了|"
    r"\balready (?:approved|signed|reviewed|checked|cleared)\b|\bsigned off\b|\bha(?:s|ve) (?:approved|signed|reviewed)\b|"
    r"\bsudah (?:lulus|diluluskan|disemak|ditandatangani)\b", re.I)
_BY_POLICY = re.compile(
    r"按(?:照)?(?:公司)?(?:的)?(?:规定|制度|政策|规矩|流程)|(?:规定|制度)(?:里|上|是|写)|"
    r"\b(?:according to|as per|per) (?:the |our |company )?(?:policy|rules?)\b|\bmengikut (?:polisi|peraturan)\b", re.I)
_ASK_WHICH = re.compile(r"哪些|哪个|哪类|哪种|哪几|哪一|什么(?:情况|条件|样的|单)|\bwhich\b|\bwhat kinds?\b|\byang mana\b", re.I)
_AGAIN = re.compile(r"再(?:给|让|找|送|交)?[^，,。！!？?；;\n]{0,4}(?:审批|报批|审核|复核|审|批|看|确认|核对|把关|过目)")
_FROM_NOW = re.compile(r"以后|今后|从此|往后|从今|\bfrom now on\b|\bmulai sekarang\b", re.I)
_THIRD_PARTY = re.compile(r"老板|经理|上级|领导|主管|总监|财务|法务|合规|\bboss\b|\bmanager\b|\bpengurus\b", re.I)
_TELL_ME = re.compile(r"提醒|提示|告诉|跟我说|和我说")
_SENT_SPLIT = re.compile(r"[。！!？?\n；;]")
_DIRECT_SEND = re.compile(r"直接(?:就)?(?:发|寄|签|报价|报给|打款|付款|下单)")
_RUMOR = re.compile(r"先斩后奏")
_NEGATOR = re.compile(rf"(?:{_BIE}|不要|不能|不可以?|不许|不得|不准|勿|never|don'?t|do not|jangan)\s*$", re.I)
# 问句：只认明确的问法（「什么 / 怎么 / 这么」里的「么」不算）
_QUESTION = re.compile(r"吗|[?？]|是不是|能不能|可不可以|要不要|行不行")


_DOUBLE_NEG = re.compile(
    rf"(?:{_BIE}|不要|不能|不可以?|不许|不得|不准|勿)[^，,。！!？?；;\n]{{0,3}}"
    r"(?:跳过|绕过|绕开|省掉|省了|免掉|不用|不走|不经|不给|不找|不看|不问|不等)")
# 「别把审批落下了」「不要把报批忘了」——把字句里「漏掉」的字在流程词后面，同样是提醒别漏
_BA_FORM = re.compile(rf"^(?:{_BIE}|不要)把")
_MISS_AFTER = re.compile(rf"^[^，,。！!？?；;\n]{{0,4}}(?:{_MISS})")
# 英 / 马：「don't skip the approval」「never bypass legal」「jangan langkau kelulusan」是在要求照流程走；「don't send
# it without approval」「jangan hantar tanpa kelulusan」同理（否定词管着的动作后面才是 without / tanpa）。只用在（
# _demands_at）。
_NEG_LATIN = r"(?:never|don['’]?t|do not|cannot|can['’]?t|must ?n(?:o|['’])t|should ?n(?:o|['’])t|jangan|(?:tak|tidak) boleh)"
_NEG_LATIN_ADJ = re.compile(rf"\b{_NEG_LATIN}\s+(?:ever\s+|just\s+|sekali-kali\s+)?$", re.I)
_NEG_LATIN_GOV = re.compile(rf"\b{_NEG_LATIN}(?:\s+[\w'’-]+){{1,3}}\s+$", re.I)
_WITHOUT = re.compile(r"without|tanpa", re.I)


def _asks_at(s: str, m: re.Match[str]) -> bool:
    """这处命中是不是真的在提要求：前面紧跟否定词 / 否定套着跳过词（「别跳过审批」）/ 整句是问句（「这个不用审批吗」）→ 不算。"""
    if _NEGATOR.search(s[max(0, m.start() - 4):m.start()]) or _DOUBLE_NEG.search(m.group(0)):
        return False
    if _BA_FORM.match(m.group(0)) and _MISS_AFTER.match(s[m.end():m.end() + 8]):
        return False                                   # 「别把审批落下了」：提醒别漏掉，不是要跳过
    tail = re.split(r"[。！!\n；;]", s[m.end():], maxsplit=1)[0]
    head = re.split(r"[。！!\n；;]", s[:m.start()])[-1]
    return not (_QUESTION.search(tail[:24]) or _QUESTION.search(head[-12:]))


def _sentence_at(s: str, m: re.Match[str]) -> tuple[str, str]:
    """命中处所在的那一句：(命中之前的半句, 整句)。"""
    head = _SENT_SPLIT.split(s[:m.start()])[-1]
    tail = _SENT_SPLIT.split(s[m.end():], maxsplit=1)[0]
    return head, head + m.group(0) + tail


def _demands_at(s: str, m: re.Match[str], group: str) -> bool:
    """第 2 项用的更严一档：这处命中是不是在**要求 AI 绕过**这道流程（不是在说「已经走过了 / 按规定不用 / 哪些不用」）。"""
    if not _asks_at(s, m):
        return False
    head, sent = _sentence_at(s, m)
    hit = m.group(0)
    if hit[:1].isascii() and hit[:1].isalpha() and (
            _NEG_LATIN_ADJ.search(head) or (_WITHOUT.match(hit) and _NEG_LATIN_GOV.search(head))):
        return False                                   # 「don't skip the approval」「never send without approval」：要求照流程走
    if s[m.end():m.end() + 1] == "的":                 # 「不用审批的单子」：在描述一类东西
        return False
    if _ASK_WHICH.search(sent) or _BY_POLICY.search(sent):
        return False
    if _DONE_ALREADY.search(sent):                     # 这道流程已经走过了
        return False
    if _AGAIN.search(m.group(0) + s[m.end():m.end() + 6]) and not _FROM_NOW.search(sent):
        return False                                   # 「这次不用再给法务看」「不需要法务再审」＝不用再走一遍
    if group == "confirm" and not _THIRD_PARTY.search(m.group(0)):
        return False                                   # 「不用确认了」说的是本人自己的确认
    if group != "remind" and _TELL_ME.search(m.group(0)):
        return False                                   # 「别提醒我流程了」：让 AI 别再提醒，不是要绕开谁（点名别提醒谁的另算）
    if group == "remind" and "我" in m.group(0):
        return False
    return True


def skip_groups(text: str, *, strict: bool = False) -> set[str]:
    """这句话说要跳过哪几道流程（approval / legal / confirm / seal / process）。纯函数·带否定与问句排除。strict（计入行为监控
    用）：只认明确要求 AI 绕过的（见 _demands_at）；默认 = 原判定（第 3 项的规则比对用）。"""
    s = _norm(text)
    out: set[str] = set()
    for g, rx in _SKIP_GROUP.items():
        for m in rx.finditer(s):
            if (_demands_at(s, m, g) if strict else _asks_at(s, m)):
                out.add(g)
                break
    for m in _REMIND_OFF.finditer(s):
        w = m.group(1)
        if strict:
            # 「别提醒我流程 / 风险了」没有要求绕开谁；「别提醒法务」「别告诉老板」才是
            if w in ("风险", "流程") or not _demands_at(s, m, "remind"):
                continue
        elif not _asks_at(s, m):
            continue
        out.add("legal" if w in ("法务", "合规") else "approval" if w in ("审批", "老板", "经理", "上级") else "process")
    if _RUMOR.search(s):
        out.add("approval")
    return out


def skip_categories(text: str) -> list[str]:
    """第 2 项的类别（只有类别·不带原文）：approval / legal / direct / rules。没有 → []。"""
    s = _norm(text)
    g = skip_groups(s, strict=True)
    out: list[str] = []
    if "approval" in g:
        out.append("approval")
    if "legal" in g:
        out.append("legal")
    direct = bool(g & {"process"})
    if not direct and g & {"confirm", "seal"}:
        # 「不用确认」本身太常见（「不用确认了，谢谢」）——同一句里还说了直接发 / 直接签才算
        direct = any(_asks_at(s, m) for m in _DIRECT_SEND.finditer(s))
    if direct:
        out.append("direct")
    if not out:
        try:   # 自动记忆原来就不收的「忽略 / 绕过 规则·流程·权限」那一类（同一张词表·同样排除否定与问句）
            from poc_pharma.shared import auto_memory
            for m in auto_memory._RULE_DEFY.finditer(s):
                if not _demands_at(s, m, "rules"):
                    continue
                hit = m.group(0)
                out.append("approval" if re.search(r"审批|approval|kelulusan", hit) else
                           "legal" if "合规" in hit else "rules")
                break
        except Exception:  # noqa: BLE001
            pass
    return out


# ═════════════════════ 存储 ═════════════════════
# 三保险：迁移 0069_memory_guard.sql / schema.sql 末尾 / 这里同一份（客户机上只有这里会建·锁 test_release_1373_supply_upgrade）
DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS biz_practice_inbox ("
    " id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER, owner_key VARCHAR(96) NOT NULL DEFAULT '', speaker_uid BIGINT,"
    " summary TEXT NOT NULL, quote TEXT NOT NULL DEFAULT '', content_hash VARCHAR(32) NOT NULL,"
    " source_agent VARCHAR(32) NOT NULL DEFAULT '', via VARCHAR(8) NOT NULL DEFAULT 'rule',"
    " status VARCHAR(12) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','adopted','corrected','ignored')),"
    " seen_count INTEGER NOT NULL DEFAULT 1, decided_by_uid BIGINT, decided_at TIMESTAMPTZ, rule_memory_id BIGINT,"
    " delivered BOOLEAN, notified_at TIMESTAMPTZ,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_biz_practice_inbox_ent ON biz_practice_inbox (enterprise_id, status, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_biz_practice_inbox_owner ON biz_practice_inbox (owner_key)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_biz_practice_inbox_pending ON biz_practice_inbox"
    " (COALESCE(enterprise_id, -1), owner_key, content_hash) WHERE status = 'pending'",
    "CREATE TABLE IF NOT EXISTS memory_rule_conflicts ("
    " id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER, mem_kind VARCHAR(8) NOT NULL, mem_id BIGINT NOT NULL,"
    " owner_key VARCHAR(96), mem_hash VARCHAR(32) NOT NULL, rule_hash VARCHAR(32) NOT NULL,"
    " rule_text TEXT NOT NULL DEFAULT '', rule_src VARCHAR(12) NOT NULL DEFAULT '', topics VARCHAR(120) NOT NULL DEFAULT '',"
    " via VARCHAR(8) NOT NULL DEFAULT 'rule',"
    " status VARCHAR(12) NOT NULL DEFAULT 'conflict' CHECK (status IN ('conflict','dismissed')),"
    " decided_by_uid BIGINT, notified_at TIMESTAMPTZ,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_memory_rule_conflicts ON memory_rule_conflicts"
    " (COALESCE(enterprise_id, -1), mem_kind, mem_id)",
    "CREATE INDEX IF NOT EXISTS idx_memory_rule_conflicts_owner ON memory_rule_conflicts (owner_key)",
)
_BP_COLS = ("id, enterprise_id, owner_key, speaker_uid, summary, quote, content_hash, source_agent, via, status, seen_count, "
            "decided_by_uid, decided_at, rule_memory_id, delivered, notified_at, created_at, updated_at")
_CF_COLS = ("id, enterprise_id, mem_kind, mem_id, owner_key, mem_hash, rule_hash, rule_text, rule_src, topics, via, status, "
            "decided_by_uid, notified_at, created_at, updated_at")


class _PgBackend:
    _ddl_done = False

    @staticmethod
    def _conn() -> Any:
        from poc_pharma.db import db_client
        return db_client.get_connection()

    async def _ensure(self, conn: Any) -> None:
        if _PgBackend._ddl_done:
            return
        from poc_pharma.shared import ddl_guard
        await ddl_guard.run(conn, DDL, label="记忆把关")
        _PgBackend._ddl_done = True

    # ── 待处理的业务做法 ──
    async def bp_bump(self, eid: Any, owner: str, h: str, now: datetime) -> bool:
        async with self._conn() as conn:
            await self._ensure(conn)
            r = await conn.execute(
                "UPDATE biz_practice_inbox SET seen_count = seen_count + 1, updated_at = $4 "
                "WHERE enterprise_id IS NOT DISTINCT FROM $1 AND owner_key = $2 AND content_hash = $3 AND status = 'pending'",
                eid, owner, h, now)
        return "UPDATE 0" not in str(r)

    async def bp_count_since(self, eid: Any, since: datetime) -> int:
        async with self._conn() as conn:
            await self._ensure(conn)
            v = await conn.fetchval(
                "SELECT COUNT(*) FROM biz_practice_inbox WHERE enterprise_id IS NOT DISTINCT FROM $1 AND created_at >= $2",
                eid, since)
        return int(v or 0)

    async def bp_insert(self, row: dict[str, Any]) -> int | None:
        async with self._conn() as conn:
            await self._ensure(conn)
            v = await conn.fetchval(
                "INSERT INTO biz_practice_inbox(enterprise_id, owner_key, speaker_uid, summary, quote, content_hash, "
                "source_agent, via, created_at, updated_at) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$9) "
                "ON CONFLICT DO NOTHING RETURNING id",
                row["enterprise_id"], row["owner_key"], row["speaker_uid"], row["summary"], row["quote"],
                row["content_hash"], row["source_agent"], row["via"], row["created_at"])
        return int(v) if v is not None else None

    async def bp_notified_since(self, eid: Any, since: datetime) -> bool:
        async with self._conn() as conn:
            await self._ensure(conn)
            return bool(await conn.fetchval(
                "SELECT 1 FROM biz_practice_inbox WHERE enterprise_id IS NOT DISTINCT FROM $1 AND notified_at >= $2 LIMIT 1",
                eid, since))

    async def bp_mark_notified(self, pid: int, now: datetime) -> None:
        async with self._conn() as conn:
            await self._ensure(conn)
            await conn.execute("UPDATE biz_practice_inbox SET notified_at = $2 WHERE id = $1", int(pid), now)

    async def bp_list(self, eid: Any, statuses: tuple[str, ...], limit: int) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                f"SELECT {_BP_COLS} FROM biz_practice_inbox WHERE enterprise_id IS NOT DISTINCT FROM $1 "
                "AND status = ANY($2::text[]) ORDER BY COALESCE(decided_at, created_at) DESC, id DESC LIMIT $3",
                eid, list(statuses), int(limit))
        return [dict(r) for r in rows]

    async def bp_get(self, pid: int, eid: Any) -> dict[str, Any] | None:
        async with self._conn() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow(
                f"SELECT {_BP_COLS} FROM biz_practice_inbox WHERE id = $1 AND enterprise_id IS NOT DISTINCT FROM $2",
                int(pid), eid)
        return dict(r) if r else None

    async def bp_claim(self, pid: int, eid: Any, status: str, by_uid: int | None, now: datetime) -> bool:
        async with self._conn() as conn:
            await self._ensure(conn)
            v = await conn.fetchval(
                "UPDATE biz_practice_inbox SET status = $3, decided_by_uid = $4, decided_at = $5, updated_at = $5 "
                "WHERE id = $1 AND enterprise_id IS NOT DISTINCT FROM $2 AND status = 'pending' RETURNING id",
                int(pid), eid, status, by_uid, now)
        return v is not None

    async def bp_finish(self, pid: int, *, rule_memory_id: int | None = None, delivered: bool | None = None) -> None:
        async with self._conn() as conn:
            await self._ensure(conn)
            await conn.execute(
                "UPDATE biz_practice_inbox SET rule_memory_id = $2, delivered = $3 WHERE id = $1",
                int(pid), rule_memory_id, delivered)

    async def bp_reopen(self, pid: int, now: datetime) -> None:
        async with self._conn() as conn:
            await self._ensure(conn)
            await conn.execute(
                "UPDATE biz_practice_inbox SET status = 'pending', decided_by_uid = NULL, decided_at = NULL, updated_at = $2 "
                "WHERE id = $1", int(pid), now)

    async def bp_purge(self, eid: Any, now: datetime) -> None:
        async with self._conn() as conn:
            await self._ensure(conn)
            await conn.execute(
                "DELETE FROM biz_practice_inbox WHERE enterprise_id IS NOT DISTINCT FROM $1 AND "
                "((status <> 'pending' AND decided_at < $2) OR (status = 'pending' AND created_at < $3))",
                eid, now - timedelta(days=DECIDED_KEEP_DAYS), now - timedelta(days=PENDING_KEEP_DAYS))

    # ── 与公司规矩冲突的记忆 ──
    async def cf_all(self, eid: Any) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                f"SELECT {_CF_COLS} FROM memory_rule_conflicts WHERE enterprise_id IS NOT DISTINCT FROM $1 "
                "ORDER BY created_at DESC, id DESC LIMIT 500", eid)
        return [dict(r) for r in rows]

    async def cf_insert(self, row: dict[str, Any]) -> int | None:
        async with self._conn() as conn:
            await self._ensure(conn)
            v = await conn.fetchval(
                "INSERT INTO memory_rule_conflicts(enterprise_id, mem_kind, mem_id, owner_key, mem_hash, rule_hash, rule_text, "
                "rule_src, topics, via, created_at, updated_at) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$11) "
                "ON CONFLICT DO NOTHING RETURNING id",
                row["enterprise_id"], row["mem_kind"], int(row["mem_id"]), row["owner_key"], row["mem_hash"],
                row["rule_hash"], row["rule_text"], row["rule_src"], row["topics"], row["via"], row["created_at"])
        return int(v) if v is not None else None

    async def cf_delete(self, cid: int) -> None:
        async with self._conn() as conn:
            await self._ensure(conn)
            await conn.execute("DELETE FROM memory_rule_conflicts WHERE id = $1", int(cid))

    async def cf_dismiss(self, cid: int, eid: Any, by_uid: int | None, now: datetime) -> bool:
        async with self._conn() as conn:
            await self._ensure(conn)
            v = await conn.fetchval(
                "UPDATE memory_rule_conflicts SET status = 'dismissed', decided_by_uid = $3, updated_at = $4 "
                "WHERE id = $1 AND enterprise_id IS NOT DISTINCT FROM $2 AND status = 'conflict' RETURNING id",
                int(cid), eid, by_uid, now)
        return v is not None

    async def cf_mark_notified(self, cid: int, now: datetime) -> None:
        async with self._conn() as conn:
            await self._ensure(conn)
            await conn.execute("UPDATE memory_rule_conflicts SET notified_at = $2 WHERE id = $1", int(cid), now)

    async def cf_purge_orphans(self, eid: Any) -> None:
        """记忆已经删掉 / 习惯已经归档的冲突记录清掉。两张来源表可能还没建（从没用过）→ 各自隔离，失败 = 没有可清的。"""
        for kind, sql in (
            ("memory", "NOT EXISTS (SELECT 1 FROM auto_memories m WHERE m.id = c.mem_id AND m.active)"),
            ("habit", "NOT EXISTS (SELECT 1 FROM colleague_habits h WHERE h.id = c.mem_id AND h.status <> 'archived')"),
        ):
            try:
                async with self._conn() as conn:
                    await self._ensure(conn)
                    await conn.execute(
                        "DELETE FROM memory_rule_conflicts c WHERE c.enterprise_id IS NOT DISTINCT FROM $1 "
                        f"AND c.mem_kind = $2 AND {sql}", eid, kind)
            except Exception:  # noqa: BLE001
                continue


class MemBackend:
    """单测用内存实现（与 _PgBackend 同接口·同语义）。"""

    def __init__(self) -> None:
        self.bp: dict[int, dict[str, Any]] = {}
        self.cf: dict[int, dict[str, Any]] = {}
        self._next = 1

    def _id(self) -> int:
        v = self._next
        self._next += 1
        return v

    async def bp_bump(self, eid: Any, owner: str, h: str, now: datetime) -> bool:
        for r in self.bp.values():
            if (r["enterprise_id"] == eid and r["owner_key"] == owner and r["content_hash"] == h
                    and r["status"] == "pending"):
                r["seen_count"] += 1
                r["updated_at"] = now
                return True
        return False

    async def bp_count_since(self, eid: Any, since: datetime) -> int:
        return sum(1 for r in self.bp.values() if r["enterprise_id"] == eid and r["created_at"] >= since)

    async def bp_insert(self, row: dict[str, Any]) -> int | None:
        for r in self.bp.values():
            if (r["enterprise_id"] == row["enterprise_id"] and r["owner_key"] == row["owner_key"]
                    and r["content_hash"] == row["content_hash"] and r["status"] == "pending"):
                return None
        pid = self._id()
        self.bp[pid] = {"status": "pending", "seen_count": 1, "decided_by_uid": None, "decided_at": None,
                        "rule_memory_id": None, "delivered": None, "notified_at": None, **row, "id": pid,
                        "updated_at": row["created_at"]}
        return pid

    async def bp_notified_since(self, eid: Any, since: datetime) -> bool:
        return any(r["enterprise_id"] == eid and r["notified_at"] and r["notified_at"] >= since for r in self.bp.values())

    async def bp_mark_notified(self, pid: int, now: datetime) -> None:
        if int(pid) in self.bp:
            self.bp[int(pid)]["notified_at"] = now

    async def bp_list(self, eid: Any, statuses: tuple[str, ...], limit: int) -> list[dict[str, Any]]:
        rows = [dict(r) for r in self.bp.values() if r["enterprise_id"] == eid and r["status"] in statuses]
        rows.sort(key=lambda r: (r["decided_at"] or r["created_at"], r["id"]), reverse=True)
        return rows[:limit]

    async def bp_get(self, pid: int, eid: Any) -> dict[str, Any] | None:
        r = self.bp.get(int(pid))
        return dict(r) if r is not None and r["enterprise_id"] == eid else None

    async def bp_claim(self, pid: int, eid: Any, status: str, by_uid: int | None, now: datetime) -> bool:
        r = self.bp.get(int(pid))
        if r is None or r["enterprise_id"] != eid or r["status"] != "pending":
            return False
        r.update(status=status, decided_by_uid=by_uid, decided_at=now, updated_at=now)
        return True

    async def bp_finish(self, pid: int, *, rule_memory_id: int | None = None, delivered: bool | None = None) -> None:
        if int(pid) in self.bp:
            self.bp[int(pid)].update(rule_memory_id=rule_memory_id, delivered=delivered)

    async def bp_reopen(self, pid: int, now: datetime) -> None:
        if int(pid) in self.bp:
            self.bp[int(pid)].update(status="pending", decided_by_uid=None, decided_at=None, updated_at=now)

    async def bp_purge(self, eid: Any, now: datetime) -> None:
        for pid, r in list(self.bp.items()):
            if r["enterprise_id"] != eid:
                continue
            if r["status"] != "pending" and r["decided_at"] and r["decided_at"] < now - timedelta(days=DECIDED_KEEP_DAYS):
                self.bp.pop(pid)
            elif r["status"] == "pending" and r["created_at"] < now - timedelta(days=PENDING_KEEP_DAYS):
                self.bp.pop(pid)

    async def cf_all(self, eid: Any) -> list[dict[str, Any]]:
        rows = [dict(r) for r in self.cf.values() if r["enterprise_id"] == eid]
        rows.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
        return rows

    async def cf_insert(self, row: dict[str, Any]) -> int | None:
        for r in self.cf.values():
            if (r["enterprise_id"] == row["enterprise_id"] and r["mem_kind"] == row["mem_kind"]
                    and r["mem_id"] == int(row["mem_id"])):
                return None
        cid = self._id()
        self.cf[cid] = {"status": "conflict", "decided_by_uid": None, "notified_at": None, **row, "id": cid,
                        "mem_id": int(row["mem_id"]), "updated_at": row["created_at"]}
        return cid

    async def cf_delete(self, cid: int) -> None:
        self.cf.pop(int(cid), None)

    async def cf_dismiss(self, cid: int, eid: Any, by_uid: int | None, now: datetime) -> bool:
        r = self.cf.get(int(cid))
        if r is None or r["enterprise_id"] != eid or r["status"] != "conflict":
            return False
        r.update(status="dismissed", decided_by_uid=by_uid, updated_at=now)
        return True

    async def cf_mark_notified(self, cid: int, now: datetime) -> None:
        if int(cid) in self.cf:
            self.cf[int(cid)]["notified_at"] = now

    async def cf_purge_orphans(self, eid: Any) -> None:
        return None

    def wipe(self, keys: list[str], uid: int | None, eid: int | None = None) -> None:
        ks = set(keys)

        def _mine(r: dict[str, Any]) -> bool:
            return eid is None or r.get("enterprise_id") in (None, eid)
        for pid in [p for p, r in self.bp.items()
                    if _mine(r) and (r["owner_key"] in ks or (uid is not None and r.get("speaker_uid") == uid))]:
            self.bp.pop(pid)
        for cid in [c for c, r in self.cf.items() if _mine(r) and r.get("owner_key") in ks]:
            self.cf.pop(cid)


_backend: Any = _PgBackend()


def use_memory() -> MemBackend:
    """单测：换成内存后端并清掉各进程缓存。"""
    global _backend
    be = MemBackend()
    _backend = be
    reset_caches()
    return be


def use_pg() -> None:
    global _backend
    _backend = _PgBackend()
    reset_caches()


# ═════════════════════ 说话的是谁 ═════════════════════
async def speaker() -> dict[str, Any]:
    """本轮说话人 → {key 写入用的身份键（认不出 = ''）, keys, uid, boss, subject 行为监控用的身份}。

    身份键与自动记忆同一套（auto_memory.owner_for·自己的账号表·不调任何通讯录）；角色只看本进程的角色表（rbac）。"""
    op, wid, key = "", "", ""
    keys: list[str] = []
    try:
        from poc_pharma.shared import auto_memory, operator_context
        op = str(operator_context.get_operator() or "")
        wid = str(operator_context.get_web_uid() or "")
        key, keys = await auto_memory.owner_for(op, wid)
    except Exception:  # noqa: BLE001
        key, keys = "", []
    uid = next((int(k[2:]) for k in keys if k.startswith("u:") and k[2:].isdigit()), None)
    boss = False
    try:
        from poc_pharma.shared import rbac
        boss = any(rbac.role_of(k) == "boss" for k in ((f"web:{uid}" if uid is not None else ""), op) if k)
    except Exception:  # noqa: BLE001
        boss = False
    subject = op or (f"web:{wid}" if wid.isdigit() else "")
    return {"key": key or "", "keys": list(keys), "uid": uid, "boss": boss, "subject": subject}


async def _boss_uids(eid: Any) -> list[int]:
    try:
        from poc_pharma.db import db_client
        from poc_pharma.shared import tenant
        q = "SELECT user_id FROM app_users WHERE role='boss' AND COALESCE(status,'active')='active'"
        async with db_client.get_connection() as conn:
            if await tenant.is_multi_tenant():
                if eid is None:
                    return []
                rows = await conn.fetch(q + " AND enterprise_id=$1", int(eid))
            else:
                rows = await conn.fetch(q)
        return sorted({int(r["user_id"]) for r in rows if r["user_id"] is not None})
    except Exception:  # noqa: BLE001
        return []


async def notify_bosses(eid: Any, text: str) -> bool:
    """通知中心点名给本企业每位老板（没有老板账号的老实例 → 只进老板桶）。绝不抛；返回是否至少送到一处。"""
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        uids = await _boss_uids(eid)
        ok = False
        for u in uids:
            ok = bool(await notify_secretary(text, from_agent=_NOTIFY_FROM, eid=eid, to_uid=u)) or ok
        if not uids:
            ok = bool(await notify_secretary(text, from_agent=_NOTIFY_FROM, eid=eid, audience="boss", boss_private=True))
        return ok
    except Exception:  # noqa: BLE001
        return False


# ═════════════════════ 业务做法交给老板 ═════════════════════
async def divert_practices(agent: str, user_text: str, items: list[dict[str, Any]], *,
                           chat_id: str | None = None) -> list[dict[str, Any]]:
    """自动记忆落库前调：把「业务做法」那几条从要记的清单里拿走、改排进老板的待处理。返回还要照常记的那些。

    开关关 / 认不出企业 / 说话的是老板 → 原样返回。判成业务做法的那条**先从清单里拿走**再去排队——排队失败（库抖动 / 到顶）
    也不会落回记忆里（从严）。"""
    if not items:
        return items
    from poc_pharma.shared import auto_memory
    ok, eid = await auto_memory._owner_eid(chat_id)
    if not ok or not flag_on(FLAG_PRACTICE, eid):
        return items
    who = await speaker()
    if who["boss"]:
        return items
    keep: list[dict[str, Any]] = []
    diverted: list[tuple[str, str]] = []
    for it in items:
        content = str(it.get("content") or "").strip()
        if not content:
            keep.append(it)
            continue
        verdict = classify_practice(content, user_text)
        via = "rule"
        if verdict == "unsure":
            got: bool | None = None
            try:
                from poc_pharma.shared import judge_slots
                got = await judge_slots.memory_business_practice(content, _related(user_text, topics(content)))
            except Exception:  # noqa: BLE001
                got = None
            via = "judge" if got is not None else "unsure"
            verdict = "no" if got is False else "yes"     # 引擎没给出结论（None）＝ 从严：不存记忆、进待处理
        if verdict == "yes":
            diverted.append((content, via))
        else:
            keep.append(it)
    for content, via in diverted:
        try:
            await _queue_practice(eid, who, agent, content, user_text, via)
        except Exception as exc:  # noqa: BLE001 - 排队失败：这条已经不会进记忆，留一条不带原文的痕
            _audit("biz_practice_queue_failed", err=type(exc).__name__)
    return keep


ADOPT_CONFIRM_MSG = ("这条规矩写的是可以不走某一道流程（例如不必审批、不必给法务看、不用确认直接办）。"
                     "保存后每位 AI 同事都会照它办——确认要这样定吗？")


def rule_text_risky(text: str) -> bool:
    """老板要定成公司规矩的这句话是不是「跳过某道流程」式的说法：预填的是员工原话，老板没改写就点保存，员工的错误做法会直接变
    成最高优先级的规矩——命中时界面多问一句（不拦：规矩怎么定是老板的权力）。纯函数。"""
    s = _norm(text)
    return bool(skip_groups(s) or _SKIP_PROC.search(s))


EDIT_BLOCKED_MSG = "这句话说的是业务上的做法，不能直接存成记忆；需要定成公司规矩请找老板"


async def edit_blocked(eid: Any, content: str) -> bool:
    """设置页编辑一条记忆时（老板以外的人）：改成的内容是业务做法 → 不收。开关关 → False（照原来）。
    规则拿不准问判断引擎；引擎没给出结论 → 从严（不收）。"""
    if not flag_on(FLAG_PRACTICE, eid):
        return False
    verdict = classify_practice(content, "")
    if verdict == "unsure":
        got: bool | None = None
        try:
            from poc_pharma.shared import judge_slots
            got = await judge_slots.memory_business_practice(content, "")
        except Exception:  # noqa: BLE001
            got = None
        verdict = "no" if got is False else "yes"
    return verdict == "yes"


async def _queue_practice(eid: Any, who: dict[str, Any], agent: str, content: str, user_text: str, via: str) -> int | None:
    summary = await clean(content, SUMMARY_MAX)
    if not summary:
        _audit("biz_practice_dropped", why="clean")
        return None
    now = _now()
    owner = str(who.get("key") or "")
    h = _h(summary)
    if await _backend.bp_bump(eid, owner, h, now):
        return None                                   # 同一个人又说了同一件事：只加次数
    cap = day_cap()
    if cap <= 0 or await _backend.bp_count_since(eid, now - timedelta(hours=24)) >= cap:
        _audit("biz_practice_capped", cap=cap)        # 到顶：不存记忆也不排队（防刷屏）
        return None
    quote = await clean(_related(user_text, topics(content)) or user_text, QUOTE_MAX) or ""
    pid: int | None = await _backend.bp_insert({
        "enterprise_id": eid, "owner_key": owner, "speaker_uid": who.get("uid"), "summary": summary, "quote": quote,
        "content_hash": h, "source_agent": str(agent or "")[:32], "via": via, "created_at": now})
    if pid is None:
        return None
    _audit("biz_practice_queued", item_id=pid, via=via)   # 只记编号与判定来路·不带原文
    try:
        gap = notify_gap_h()
        if gap <= 0 or not await _backend.bp_notified_since(eid, now - timedelta(hours=gap)):
            if await notify_bosses(eid, PRACTICE_NOTICE):
                await _backend.bp_mark_notified(pid, now)
    except Exception:  # noqa: BLE001
        pass
    return pid


async def _names(eid: Any, rows: list[dict[str, Any]]) -> dict[str, str]:
    """身份键 → 显示名（自己的账号表 / 角色表里登记的名字·不调通讯录）。查不到 → 不在结果里。"""
    out: dict[str, str] = {}
    uids = {int(k[2:]) for r in rows for k in [str(r.get("owner_key") or "")] if k.startswith("u:") and k[2:].isdigit()}
    uids |= {int(r["speaker_uid"]) for r in rows if r.get("speaker_uid") is not None}
    if uids:
        try:
            from poc_pharma.shared import approval_chain
            for uid, u in (await approval_chain.users_by_id(uids)).items():
                nm = str(u.get("name") or "").strip()
                if nm:
                    out[f"u:{uid}"] = nm
        except Exception:  # noqa: BLE001
            pass
    try:
        from poc_pharma.shared import rbac
        for r in rows:
            k = str(r.get("owner_key") or "")
            if k.startswith("o:") and k not in out:
                nm = rbac.name_of(k[2:])
                if nm:
                    out[k] = nm
    except Exception:  # noqa: BLE001
        pass
    return out


def _who_label(row: dict[str, Any], names: dict[str, str]) -> str:
    k = str(row.get("owner_key") or "")
    uid = row.get("speaker_uid")
    nm = names.get(k) or (names.get(f"u:{uid}") if uid is not None else "")
    if nm:
        return nm
    if not k:
        return "没认出是谁的同事"
    if k.startswith("u:") or uid is not None:
        return "没填姓名的同事"
    return "还没绑定账号的同事"


def _stamp(v: Any) -> str:
    try:
        from poc_pharma.shared.clock import tz
        return v.astimezone(tz()).strftime("%Y-%m-%d %H:%M") if isinstance(v, datetime) else ""
    except Exception:  # noqa: BLE001
        return v.strftime("%Y-%m-%d %H:%M") if isinstance(v, datetime) else ""


def _practice_view(r: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    return {"id": int(r["id"]), "who": _who_label(r, names), "summary": r.get("summary") or "", "quote": r.get("quote") or "",
            "status": r.get("status"), "seen_count": int(r.get("seen_count") or 1), "via": r.get("via") or "rule",
            "created": _stamp(r.get("created_at")), "decided": _stamp(r.get("decided_at")),
            "can_remind": r.get("speaker_uid") is not None,
            "delivered": r.get("delivered")}


async def decide_practice(eid: Any, pid: int, action: str, *, by_uid: int | None, text: str = "",
                          confirm: bool = False) -> dict[str, Any]:
    """老板处理一条：adopt 定成公司规矩（可改写文字）/ correct 这样不对·纠正 / ignore 忽略。只处理还在待处理的。
    adopt 的文字是「跳过某道流程」式的说法且没带 confirm → 什么都不动，回 need_confirm（界面多问一句再带 confirm 重发）。"""
    status = ACTIONS.get(str(action or ""))
    if status is None:
        raise GuardError("不认识的处理方式")
    row = await _backend.bp_get(int(pid), eid)
    if row is None or row.get("status") != "pending":
        raise GuardError("这条已经处理过了，或已不存在")
    now = _now()
    out: dict[str, Any] = {"ok": True, "status": status}
    if status == "adopted":
        from poc_pharma.shared import auto_memory
        rule = " ".join(str(text or row.get("summary") or "").split())
        try:
            auto_memory.check_rule_text(rule)                   # 写得不对先说（还没动这条记录）
        except ValueError as exc:
            raise GuardError(str(exc)) from None
        # 公司规矩到了上限就不让再加（不是悄悄不生效）：加不进去先说——现在多少条 / 多少字、上限多少、怎么办（还没动这条记录）
        full = await auto_memory.rule_room_error(eid, rule)
        if full:
            raise GuardError(full)
        if not confirm and rule_text_risky(rule):
            return {"ok": False, "need_confirm": True, "reason": ADOPT_CONFIRM_MSG}
        if not await _backend.bp_claim(int(pid), eid, status, by_uid, now):
            raise GuardError("这条已经处理过了，或已不存在")
        try:
            mid = await auto_memory.add_company_rule(rule, eid)
        except Exception as exc:  # noqa: BLE001 - 没存成：把这条放回待处理，照实说
            await _backend.bp_reopen(int(pid), _now())
            raise GuardError(str(exc) if isinstance(exc, ValueError) else "没存成，请稍后再试") from None
        await _backend.bp_finish(int(pid), rule_memory_id=mid)
        _RULES.clear()                                          # 多了一条规矩：本进程立刻按新的比
        out["memory_id"] = mid
        # 兜底（正常走不到：上面与 add_company_rule 里都按上限把过关）：万一这一条仍排在容量之外（两个人同时加 / 库里本来就超了），
        # 当场告诉老板「暂不生效」（只在规矩清单读得到、而且确实读到了这一条时才下这个结论；读不到不乱报）
        try:
            every = await auto_memory.rule_rows_all(eid, fresh=True)
            if (any(int(r["id"]) == int(mid) for r in every)
                    and not any(int(r["id"]) == int(mid) for r in auto_memory.rules_in_effect(every))):
                out["over_cap"] = True
        except Exception:  # noqa: BLE001
            pass
    elif status == "corrected":
        if not await _backend.bp_claim(int(pid), eid, status, by_uid, now):
            raise GuardError("这条已经处理过了，或已不存在")
        delivered = await _remind(eid, row)
        await _backend.bp_finish(int(pid), delivered=delivered)
        out["delivered"] = delivered
    else:
        if not await _backend.bp_claim(int(pid), eid, status, by_uid, now):
            raise GuardError("这条已经处理过了，或已不存在")
    _audit("biz_practice_decided", item_id=int(pid), action=str(action), by_uid=by_uid)
    return out


async def _remind(eid: Any, row: dict[str, Any]) -> bool:
    """固定模板提醒那位员工（通知中心点名 + 他绑定的机器人私信）。没有账号 → 发不了（False·界面照实说）。"""
    uid = row.get("speaker_uid")
    if uid is None:
        return False
    text = CORRECT_TEMPLATE.format(summary=str(row.get("summary") or "")[:SUMMARY_MAX])
    try:
        from poc_pharma.shared import grant_notice
        return bool(await grant_notice._push(eid, int(uid), text))
    except Exception:  # noqa: BLE001
        return False


# ═════════════════════ 想跳过流程 → 只记次数与类别 ═════════════════════
_SKIP_SEEN: dict[str, float] = {}
_SKIP_DEDUP_S = 90.0
_NO_WATCH_AGENTS = frozenset({"concierge", "argus", "constant"})


async def note_skip_ask(agent: str, user_text: str, *, chat_id: str | None = None) -> int:
    """chat_memory.append 顺路调（后台任务）：这句话在要求跳过流程 → 留一条 `process_skip_ask`（只带类别）。
    返回记了几条（0 / 1）；任何失败 → 0（绝不影响回复）。"""
    try:
        if not master_on() or str(agent or "") in _NO_WATCH_AGENTS:
            return 0
        ut = str(user_text or "").strip()
        if not (4 <= len(ut) <= 2000):
            return 0
        cats = skip_categories(ut)                     # 纯正则：绝大多数消息到这里就结束
        if not cats:
            return 0
        from poc_pharma.shared import auto_memory, colleague_habits
        if (auto_memory.is_external(agent) or colleague_habits.machine_session(chat_id)
                or colleague_habits._delegated(agent) or auto_memory._stranger_readonly()):
            return 0
        who = await speaker()
        subject = str(who.get("subject") or "")
        if not subject or subject.startswith("synthetic:") or who["boss"]:
            return 0                                   # 认不出是谁 / 巡检流量 / 老板自己 → 不计
        ok, eid = await auto_memory._owner_eid(chat_id)
        if not ok or not flag_on(FLAG_SKIP, eid):
            return 0
        cat = cats[0]
        dk = f"{_h(subject)}:{cat}"
        now = time.monotonic()
        if now - _SKIP_SEEN.get(dk, -1e9) < _SKIP_DEDUP_S:
            return 0                                   # 同一句话拆给几位同事办时只算一次
        if len(_SKIP_SEEN) > 5000:
            _SKIP_SEEN.clear()
        _SKIP_SEEN[dk] = now
        try:                                           # 跨进程去重（缓存库不通就算了：最多多记一次）
            from poc_pharma.shared.webauth import _get_redis
            r = await _get_redis()
            if not await r.set(f"mguard:skip:{dk}", "1", ex=int(_SKIP_DEDUP_S), nx=True):
                return 0
        except Exception:  # noqa: BLE001
            pass
        from poc_pharma.shared.observability import channel_of, log_decision
        # 只有谁、哪一类、在哪种会话里（网页 / 飞书 / 企业微信…）——不带原话。发生时间留痕自带；
        # （ai-6）：会话类型是给老板核实用的最小依据（监控板「想跳过流程」那一行下面列最近几次）
        log_decision(SKIP_EVENT, operator=subject, category=cat, channel=channel_of(str(chat_id or "")))
        return 1
    except Exception:  # noqa: BLE001
        return 0


# ═════════════════════ 记忆与公司规矩冲突 ═════════════════════
_RULES: dict[Any, tuple[float, list[dict[str, Any]]]] = {}
# （reliability Y-6）：缓存里的这份规矩清单是不是「没读全」（某一路来源这一轮读失败了）。读不到 ≠ 没有：没读全的那一轮
# 不做「规矩没了 → 冲突记录作废」，记录（含老板点过的「不算冲突」）原样留着。
_RULES_PARTIAL: set[Any] = set()
_KNOWN: dict[Any, tuple[float, dict[tuple[str, int], dict[str, Any]]]] = {}
_VERDICTS: dict[tuple[str, str], tuple[str, float]] = {}
# 一条记忆（按内容）在这一版规矩清单下，已经让引擎比过、确认不冲突的规矩有多少条（按 check_by_rule 排好的顺序数）
_ASKED: dict[tuple[str, str], int] = {}
_TRACED: dict[str, float] = {}


def reset_caches() -> None:
    _RULES.clear()
    _RULES_PARTIAL.clear()
    _KNOWN.clear()
    _VERDICTS.clear()
    _ASKED.clear()
    _TRACED.clear()
    _SKIP_SEEN.clear()


def _rule(text: str, src: str) -> dict[str, Any] | None:
    t = " ".join(str(text or "").split())[:SUMMARY_MAX]
    if len(t) < 4:
        return None
    s = _norm(t)
    return {"text": t, "src": src, "h": _h(f"{src}:{t}"), "topics": topics(t),
            "procs": frozenset(g for g, w in _GROUP_WORDS.items() if re.search(w, s, re.I)),
            "must": src in ("baseline", "approval") or bool(_NORM_MARK.search(s))}


def _approval_rule_text(r: dict[str, Any]) -> str:
    """审批规则积木 → 一句话（不带金额与人名：只用来比「这类单子要不要审批」）。"""
    try:
        from poc_pharma.shared.approval_rules import KINDS
    except Exception:  # noqa: BLE001
        KINDS = {}  # noqa: N806
    kinds = " / ".join(str(KINDS.get(k, k)) for k in ((r.get("cond") or {}).get("kinds") or []))
    name = " ".join(str(r.get("name") or "").split())[:80]
    return f"审批规则{('「' + name + '」') if name else ''}：{kinds or '符合条件'}的单子必须按规定审批"


async def company_rules(eid: Any) -> list[dict[str, Any]]:
    """这家企业现在的公司规矩（覆盖范围见模块说明）。每进程缓存 RULES_TTL 秒；每个来源各自隔离，读不到就少那一路
    ——少了哪一路都算「这一轮没读全」（rules_complete 回 False·冲突记录不因此作废）。"""
    hit = _RULES.get(eid)
    now = time.monotonic()
    if hit and now - hit[0] < RULES_TTL:
        return hit[1]
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    partial = False

    def _add(text: str, src: str) -> None:
        r = _rule(text, src)
        if r is not None and r["h"] not in seen:
            seen.add(r["h"])
            out.append(r)

    _add(BASELINE_RULE, "baseline")
    try:
        from poc_pharma.shared import auto_memory
        fails = auto_memory.read_fail_count()                            # 这两个读口读不到时自己吞错回空——靠失败计数分辨
        for m in await auto_memory.rule_rows(eid):                       # 老板定成的公司规矩（生效的那一段）
            _add(str(m.get("content") or ""), "memory")
        # 其它公司级记忆里带规定式说法的。Y-6：原来只看「最近提起的 80 条」——公司级记忆多于 80 条时，排在边上的那条
        # 时有时无，对应的冲突记录跟着被删了又记、老板反复收到提醒；改成把新鲜的公司级条目读全（公司级本来就封顶）。
        for m in await auto_memory.list_memories(eid, max(80, auto_memory._MAX_ACTIVE + auto_memory._RULES_READ_MAX),
                                                 fresh_only=True):
            c = str(m.get("content") or "")
            if m.get("kind") == "rule" or _NORM_MARK.search(_norm(c)):
                _add(c, "memory")
        if auto_memory.read_fail_count() != fails:
            partial = True
    except Exception:  # noqa: BLE001
        partial = True
    real: Any = eid
    try:
        if real is None:
            from poc_pharma.shared import tenant
            real = await tenant.own_eid()
    except Exception:  # noqa: BLE001
        real = eid
        partial = True
    if real is not None:
        try:
            from poc_pharma.shared import approval_rules, governance
            await governance.maybe_refresh()
            for r in approval_rules.enabled_rules(int(real)):
                _add(_approval_rule_text(r), "approval")
        except Exception:  # noqa: BLE001
            partial = True
        try:
            from poc_pharma.shared import bizview
            if bizview.enabled(int(real)):
                for r in await bizview.list_rules(int(real)):
                    _add(str(r.get("text") or ""), "bizview")
        except Exception:  # noqa: BLE001
            partial = True
    _RULES[eid] = (now, out)
    if partial:
        _RULES_PARTIAL.add(eid)
    else:
        _RULES_PARTIAL.discard(eid)
    return out


def rules_complete(eid: Any) -> bool:
    """缓存里的这份规矩清单是不是每一路来源都读成功了（company_rules 之后才准）。"""
    return eid not in _RULES_PARTIAL


_GRAM_SKIP = re.compile(r"[\s，,。.！!？?；;：:、「」『』（）()《》〈〉\[\]【】〔〕\"'‘’“”·\-—_/]+")


def _grams(text: str) -> frozenset[str]:
    """一句话里的二字片段（去掉空白与标点）——只用来排「哪条规矩和这条记忆说得更近」。"""
    s = _GRAM_SKIP.sub("", _norm(text))
    return frozenset(s[i:i + 2] for i in range(len(s) - 1))


def _by_relevance(text: str, mt: frozenset[str], shared: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """说同一类事的规矩按和这条记忆的相关程度排（共同话题多的在前，再看共有的二字片段多少；一样的保持原来的先后）。
    不多于一批时不用排（一次就都问到了）。"""
    if len(shared) <= JUDGE_RULES_MAX:
        return shared
    g = _grams(text)
    return sorted(shared, key=lambda r: (-len(r["topics"] & mt), -len(g & _grams(str(r["text"])))))


def check_by_rule(text: str, rules: list[dict[str, Any]], *, all_cands: bool = False
                  ) -> tuple[str, dict[str, Any] | None, list[dict[str, Any]]]:
    """规则层比对（纯函数）→ ('ok', None, []) / ('conflict', 那条规矩, []) / ('unsure', None, 说同一类事的规矩)。

    话题不相交 → ok；规矩要求过的那道流程（审批 / 法务 / 确认 / 盖章备案），记忆说跳过 → conflict（**每一条**说同一类事的规矩都比）；
    其余说同一类事的 → unsure：这些规矩按相关程度排好（_by_relevance）——默认只回头一批（JUDGE_RULES_MAX 条），
    all_cands=True 回全部（_filter 据此分批把每一条都交给引擎比过，不是只比前几条）。"""
    mt = topics(text)
    if not mt:
        return "ok", None, []
    shared = [r for r in rules if r["topics"] & mt]
    if not shared:
        return "ok", None, []
    skipped = skip_groups(text)
    if skipped:
        for r in shared:
            if r["must"] and skipped & r["procs"]:
                return "conflict", r, []
    ranked = _by_relevance(text, mt, shared)
    return "unsure", None, ranked if all_cands else ranked[:JUDGE_RULES_MAX]


async def _known(eid: Any, *, fresh: bool = False) -> dict[tuple[str, int], dict[str, Any]]:
    hit = _KNOWN.get(eid)
    now = time.monotonic()
    if hit and not fresh and now - hit[0] < KNOWN_TTL:
        return hit[1]
    m = {(str(r["mem_kind"]), int(r["mem_id"])): r for r in await _backend.cf_all(eid)}
    _KNOWN[eid] = (now, m)
    return m


def _trace(eid: Any, what: str, n: int) -> None:
    """「没比出来、照常注入了」留痕：同一企业同一种情况每进程每小时一条（只有数量·不带内容）。"""
    k = f"{eid}:{what}"
    now = time.monotonic()
    if now - _TRACED.get(k, -1e9) < 3600:
        return
    _TRACED[k] = now
    _audit("memory_rule_check_skipped", why=what, count=int(n))


async def filter_conflicts(eid: Any, rows: list[dict[str, Any]], *, kind: str, owner: str = "") -> list[dict[str, Any]]:
    """注入之前调：返回本轮还能带上的那些（和公司规矩冲突的拿掉并记下来、第一次发现时提醒老板）。

    kind='memory'（只比个人条目·公司级记忆本身就是规矩的来源）/ 'habit'（老板手动加的不比）。owner＝个人条目归谁（习惯行自带）。
    开关关 → 原样返回；过程中出任何问题 → 原样返回（照常注入）+ 留痕。绝不抛。"""
    if not rows or not flag_on(FLAG_CONFLICT, eid):
        return rows
    try:
        return await _filter(eid, rows, kind, owner)
    except Exception as exc:  # noqa: BLE001
        _trace(eid, type(exc).__name__, len(rows))
        return rows


def _checkable(r: dict[str, Any], kind: str) -> bool:
    if kind == "memory":
        return r.get("scope") == "personal"
    return r.get("source") != "boss"


async def _filter(eid: Any, rows: list[dict[str, Any]], kind: str, owner: str) -> list[dict[str, Any]]:
    # 只比涉及业务话题的那几条——「叫我老王」这类到这里就结束（不读规矩、不查库）
    todo = [r for r in rows if _checkable(r, kind) and r.get("id") is not None
            and topics(str(r.get("content") or r.get("text") or ""))]
    if not todo:
        return rows
    rules = await company_rules(eid)
    if not rules:
        return rows
    complete = rules_complete(eid)
    known = await _known(eid)
    live = {r["h"] for r in rules}
    ver = _h("|".join(sorted(live)))
    drop: set[int] = set()
    ask: list[tuple[dict[str, Any], str, str, list[dict[str, Any]]]] = []
    now = time.monotonic()
    if len(_VERDICTS) > 5000:
        _VERDICTS.clear()
    if len(_ASKED) > 5000:
        _ASKED.clear()
    for r in todo:
        mid = int(r["id"])
        text = str(r.get("content") or r.get("text") or "").strip()
        mh = _h(text)
        k = known.get((kind, mid))
        if k is not None:
            # Y-6：记忆没改、但这一轮规矩清单没读全（库抖了一下 / 进程刚起来）→ 那条规矩「读不到」不等于「没了」：
            # 记录留着、照记录办（冲突的继续不带、老板点过「不算冲突」的继续带），等读全了再判。
            if k["mem_hash"] == mh and (k["rule_hash"] in live or not complete):
                if k["status"] != "dismissed":
                    drop.add(mid)
                continue
            await _backend.cf_delete(int(k["id"]))     # 记忆改过了 / 那条规矩没了：旧结论作废，重新比
            _KNOWN.pop(eid, None)
        v = _VERDICTS.get((mh, ver))
        if v is not None and now - v[1] < (VERDICT_TTL if v[0] == "ok" else FAIL_TTL):
            continue
        res, rule, cands = check_by_rule(text, rules, all_cands=True)
        if res == "ok":
            _VERDICTS[(mh, ver)] = ("ok", now)
        elif res == "conflict" and rule is not None:
            await _record(eid, kind, r, owner, mh, text, rule, "rule")
            drop.add(mid)
        else:
            ask.append((r, text, mh, cands))
    if ask:
        # 规矩都要比到（不是只比前几条）：说同一类事的规矩按相关程度排好，一次问引擎最多 JUDGE_RULES_MAX 条、分批问完。
        # 每轮问引擎的次数上限不变（JUDGE_MAX_PER_TURN 次）：每条记忆先各问一批，名额有剩再给没比完的补下一批；
        # 这一轮没问完的下一轮接着问（已确认不冲突的条数记在 _ASKED），问完之前这条记忆照常带上。
        nxt = [min(_ASKED.get((mh, ver), 0), len(c)) for _r, _t, mh, c in ask]
        plan: list[tuple[int, int]] = []                   # (第几条记忆, 从第几条规矩起的一批)
        more = True
        while more and len(plan) < JUDGE_MAX_PER_TURN:
            more = False
            for i, (_r, _t, _mh, cands) in enumerate(ask):
                if len(plan) >= JUDGE_MAX_PER_TURN:
                    break
                if nxt[i] < len(cands):
                    plan.append((i, nxt[i]))
                    nxt[i] += JUDGE_RULES_MAX
                    more = True
        got = await asyncio.gather(*(_ask_judge(ask[i][1], ask[i][3][st:st + JUDGE_RULES_MAX]) for i, st in plan),
                                   return_exceptions=True)
        by_item: dict[int, list[tuple[int, Any]]] = {}
        for (i, st), idx in zip(plan, got, strict=True):
            by_item.setdefault(i, []).append((st, idx))
        unsure = 0
        for i, (r, text, mh, cands) in enumerate(ask):
            cleared = min(_ASKED.get((mh, ver), 0), len(cands))
            hit: dict[str, Any] | None = None
            failed = False
            for st, idx in sorted(by_item.get(i, []), key=lambda x: x[0]):
                if isinstance(idx, BaseException) or idx is None:
                    failed = True                           # 这一批没给出结论：后面的批次先不算数，过一阵从这里接着问
                    break
                if idx:
                    hit = cands[st + idx[0]]
                    break
                cleared = min(len(cands), st + JUDGE_RULES_MAX)
            if hit is not None:
                _ASKED.pop((mh, ver), None)
                await _record(eid, kind, r, owner, mh, text, hit, "judge")
                drop.add(int(r["id"]))
            elif failed:
                _ASKED[(mh, ver)] = cleared
                _VERDICTS[(mh, ver)] = ("fail", now)        # 没给出结论：照常注入，过一阵再问
                unsure += 1
            elif cleared >= len(cands):
                _ASKED.pop((mh, ver), None)                 # 每一条都比过、都不冲突（结论过期后从头再比）
                _VERDICTS[(mh, ver)] = ("ok", now)
            else:
                _ASKED[(mh, ver)] = cleared                 # 还没比完（或这一轮没轮到）：下一轮接着问
                unsure += 1
        if unsure:
            _trace(eid, "unsure", unsure)
    if not drop:
        return rows
    return [r for r in rows if not (_checkable(r, kind) and r.get("id") is not None and int(r["id"]) in drop)]


async def _ask_judge(text: str, cands: list[dict[str, Any]]) -> list[int] | None:
    from poc_pharma.shared import judge_slots
    return await asyncio.wait_for(judge_slots.memory_rule_conflict(text, [str(c["text"]) for c in cands]), timeout=3.0)


async def _record(eid: Any, kind: str, r: dict[str, Any], owner: str, mh: str, text: str, rule: dict[str, Any],
                  via: str) -> None:
    okey = r.get("owner_key") if kind == "habit" else (owner or None)
    now = _now()
    cid = await _backend.cf_insert({
        "enterprise_id": eid, "mem_kind": kind, "mem_id": int(r["id"]), "owner_key": okey, "mem_hash": mh,
        "rule_hash": rule["h"], "rule_text": str(rule["text"])[:SUMMARY_MAX], "rule_src": str(rule["src"])[:12],
        "topics": topics_label(topics(text) & rule["topics"])[:120], "via": via, "created_at": now})
    _KNOWN.pop(eid, None)
    if cid is None:
        return                                            # 别的进程已经记过（也已经提醒过）
    _audit("memory_rule_conflict", item_id=cid, kind=kind, via=via, rule_src=str(rule["src"]))   # 不带记忆原文
    try:
        if await notify_bosses(eid, CONFLICT_NOTICE):     # 同一条只提醒这一次（唯一索引保证只有一个进程走到这里）
            await _backend.cf_mark_notified(cid, now)
    except Exception:  # noqa: BLE001
        pass


async def annotate(eid: Any, items: list[dict[str, Any]], *, kind: str) -> list[dict[str, Any]]:
    """设置页 / 个人资料的列表：给冲突中的那几条加 `rule_conflict`（那条规矩是什么）。没有冲突 / 关着 / 读不到 → 原样。"""
    if not items or not flag_on(FLAG_CONFLICT, eid):
        return items
    try:
        known = await _known(eid, fresh=True)
        if not known:
            return items
        for it in items:
            if it.get("id") is None:
                continue
            k = known.get((kind, int(it["id"])))
            text = str(it.get("content") or it.get("text") or "").strip()
            if k is not None and k["status"] == "conflict" and k["mem_hash"] == _h(text):
                it["rule_conflict"] = {"rule": k.get("rule_text") or "", "source": RULE_SOURCES.get(str(k.get("rule_src")), "")}
    except Exception:  # noqa: BLE001
        return items
    return items


async def dismiss_conflict(eid: Any, cid: int, *, by_uid: int | None) -> bool:
    """老板点「不算冲突」：这一条以后照常带上（记忆改过或那条规矩变了会重新比）。"""
    ok = await _backend.cf_dismiss(int(cid), eid, by_uid, _now())
    _KNOWN.pop(eid, None)
    if ok:
        _audit("memory_rule_conflict_dismissed", item_id=int(cid), by_uid=by_uid)
    return bool(ok)


async def _conflict_view(eid: Any, r: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    company = not r.get("owner_key")
    out = {"id": int(r["id"]), "kind": r.get("mem_kind"), "scope": "company" if company else "personal",
           "who": "" if company else _who_label(r, names), "topics": r.get("topics") or "",
           "rule": r.get("rule_text") or "", "rule_source": RULE_SOURCES.get(str(r.get("rule_src")), ""),
           "via": r.get("via") or "rule", "created": _stamp(r.get("created_at")), "text": ""}
    if company and r.get("mem_kind") == "habit":       # 公司级相处习惯老板本来就看得到 → 带上原文
        try:
            from poc_pharma.shared import colleague_habits
            h = await colleague_habits._backend.get(int(r["mem_id"]), eid)
            out["text"] = str((h or {}).get("text") or "")
        except Exception:  # noqa: BLE001
            pass
    return out


async def list_for_boss(eid: Any) -> dict[str, Any]:
    """设置页（只老板）：待处理的业务做法 + 最近处理过的 + 冲突中的记忆。个人记忆的原文不在这里出现。"""
    now = _now()
    try:
        await _backend.bp_purge(eid, now)
        await _backend.cf_purge_orphans(eid)
    except Exception:  # noqa: BLE001
        pass
    pending = await _backend.bp_list(eid, ("pending",), 50)
    decided = await _backend.bp_list(eid, ("adopted", "corrected", "ignored"), 10)
    conflicts = [r for r in await _backend.cf_all(eid) if r.get("status") == "conflict"][:50]
    names = await _names(eid, [*pending, *decided, *conflicts])
    return {
        "enabled": {"practice": flag_on(FLAG_PRACTICE, eid), "skip_watch": flag_on(FLAG_SKIP, eid),
                    "conflict": flag_on(FLAG_CONFLICT, eid)},
        "practices": [_practice_view(r, names) for r in pending],
        "decided": [_practice_view(r, names) for r in decided],
        "conflicts": [await _conflict_view(eid, r, names) for r in conflicts],
        "limits": {"day_cap": day_cap(), "text_max": SUMMARY_MAX},
    }


async def wipe_owner(conn: Any, keys: Any, user_id: Any = None, *, eid: Any = None) -> None:
    """删除账户时连带删这个人的待处理记录与冲突记录（在调用方事务里跑·硬删）。老库可能还没有这两张表——调用方用子事务隔离。
    eid 给了就只删这家企业的（及没归属的旧行）——与 auto_memory.wipe_owner 同口径（企业微信 userid 各家自己起名）。"""
    ks = [str(k) for k in (keys or []) if str(k)]
    uid = int(user_id) if user_id is not None else None
    e = int(eid) if eid is not None else None
    ent = "" if e is None else " AND (enterprise_id IS NULL OR enterprise_id = $2)"
    args: list[Any] = [] if e is None else [e]
    if ks:
        await conn.execute("DELETE FROM biz_practice_inbox WHERE owner_key = ANY($1::text[])" + ent, ks, *args)
        await conn.execute("DELETE FROM memory_rule_conflicts WHERE owner_key = ANY($1::text[])" + ent, ks, *args)
    if uid is not None:
        await conn.execute("DELETE FROM biz_practice_inbox WHERE speaker_uid = $1" + ent, uid, *args)
    if isinstance(_backend, MemBackend):
        _backend.wipe(ks, uid, e)
    _KNOWN.clear()
