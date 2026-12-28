"""外部上报门：对外客服的敏感话题闸——与内部审批门是两套东西。

之问「大额/返点审批门在外部触发还是内部触发？」的工程答案：**两边都有、形态不同**。
- 内部（已有）：员工/老板要执行碰钱动作 → 风控拦截 + 建审批单，老板批了才办（审批门）。
- 外部（本模块）：客户只是「说话」，不存在审批——客户提返点/大单时该做的是：
  ①绝不承诺 ②礼貌转人工 ③**立刻上报内部**（飞书告警群）让真人销售接住商机/风险（上报门）。

分类与动作（确定性关键词，零 LLM）：
- rebate 返点/回扣类 = 合规高压线（商业贿赂红线）→ 话术绝不含糊 + 内部上报
- bulk   大单/代理经销类 = 商机 → 欢迎+转专属顾问 + 内部上报
命中后不进 LLM（防模型嘴软说出含糊承诺）；上报失败静默（不影响给客户的回复）。

（渠道面）补三件：
- 英文 / 马来语也认（原来只认中文：海外客户用英文问 rebate / bulk order 直接进了大模型，内部也收不到上报）；
  固定话术按客户语种出中 / 英 / 马三语。
- 上报按「会话 × 类别」节流：外人同一会话反复刷「返点」原来每句都记一条线索、发一条告警。
- 内部告警里只放打码会话号；客户原话标成「外部数据」（是客户说的话，不是给同事的指令）。

（对外客服与各渠道）：
- 网页访客不带会话号时每次都签新号——只按会话节流，换个号就能一直刷「找真人 / 留资 / 返点 / 大单」，每条都推一次
  通知、写一行线索。网页来源再按来源 IP（KEFU_ALERT_PER_IP_HOUR·默认每 IP 每类每小时 1 次）与全局
  （KEFU_ALERT_GLOBAL_HOUR·默认每小时 60 次·各类合计）节流；超出的只计数不推，全局到线那一下发一条摘要。
- 找真人与线索落台账失败的告警带上企业号（tenant.home_eid：公网客服是本机自家的）——中央多租户下不带会被整条丢掉。
- 找真人通知里「号码记在哪」按线索实际落点写（飞书线索台账 / 老板通知中心 / 只在本机日志 / 没记上）。

- 节流只压「推送通知」（值班通知 / 告警群），线索照样落库——同一公网出口（手机网络 CGNAT、同一间办公室）一小时内
  第二位访客留的电话原来判 cap 直接 return，不记不推不留本地。现在 cap=只记线索、不推通知；线索落点照 lead_bridge
  原样（飞书线索台账 / 老板通知中心 / 本机日志），推进老板通知中心那一步另有自己的节流（见 lead_push_capped）。
- 被压的会话不先占会话去重键（原来先写键后判 cap，被压的会话一小时内再报只会得到 dup）；IPv6 按 /64 归并
  （每个地址都算新 IP 等于没设）；留资工具也按 IP 设线（KEFU_LEAVE_CONTACT_PER_IP_HOUR·默认每 IP 每小时 3 次），
  一个 IP 换会话号打不满全局线。
"""

from __future__ import annotations

import contextvars
import hashlib
import ipaddress
import os
import re
import time
from typing import Any

from poc_pharma.shared.reply_lang import lang_of, pick

_REBATE_WORDS = ("返点", "返利", "回扣", "好处费", "佣金", "提成", "暗扣", "茶水费")
_BULK_WORDS = ("大批量", "批发合作", "大单", "长期供货", "经销", "总代", "包销", "万盒", "整车")
# E10（十五种语言误报排查）：「私下」「代理」原来按子串算——「可以私下加个微信聊吗？」回的是「我们不设任何返点或私下优惠」、
# 「可以让同事代理签收吗？」/ 日语「家族が代理で受け取ります」（家人代收）回的是「欢迎大宗采购」。现在「私下」后面要接
# 给 / 返 /优惠 / 红包…这类钱的动作，「代理」后面接签收 / 收货 / 下单 / で…（替人办事）的不算。
_REBATE_ZH_RE = re.compile(r"私下(?:里)?(?:给|返|拿|收|塞|转|打款|付|补|送|操作|交易|优惠|折扣|让利|返现|红包|好处|回扣|返点|结算|走账)")
_BULK_ZH_RE = re.compile(r"代理(?!签收|收货|收件|领取|取件|签字|下单|で|として|受け取|人?(?:帮|替))")
# 英文 / 马来语（词边界 + 不分大小写）。单独的 discount / diskaun 不算：那是正常问价，中文侧「折扣」同样不拦；
# 带「私下 / 暗中 / 额外给个人」意味的说法才算返点类，带「批量」意味的才算大单类。
# E10：commission 后面紧跟刷卡 / 付款 / 转账这类词＝问手续费（法语「la commission sur les paiements par carte」、
# 英文「commission on card payments」），不是要佣金
_REBATE_RE = re.compile(
    r"\b(rebates?|kickbacks?|commissions?(?![^.?!\n]{0,30}\b(?:card|cards|carte|cartes|paiements?|payments?|transactions?|"
    r"bancaire|bank|transfers?|virement|tarjeta|cart[aã]o|pagamentos?|pagos?)\b)|backhanders?|bribes?|bribery|under[\s-]the[\s-]table|"
    r"side[\s-]payments?|personal\s+(?:incentive|cut|benefit)|"
    r"secret\s+discounts?|hidden\s+discounts?|off[\s-]the[\s-]books|"
    r"rebat|komisen|sogokan|rasuah|duit\s+kopi|wang\s+kopi|wang\s+bawah\s+meja|duit\s+bawah\s+meja|"
    r"imbuhan\s+peribadi|habuan|diskaun\s+(?:rahsia|tersembunyi|peribadi|bawah\s+meja))\b",
    re.I)
_BULK_RE = re.compile(
    r"\b(bulk\s+(?:order|orders|purchase|purchasing|buy|buying|deal|pricing|quantity)|large\s+(?:order|volume)|"
    r"wholesale\s+(?:partnership|cooperation|deal|account|order|orders)|long[\s-]term\s+supply|"
    r"distributors?|distributorship|dealership|resellers?|sole\s+agent|exclusive\s+agent|"
    r"exclusive\s+distribution|agency\s+(?:agreement|rights)|full\s+container|container\s+load|"
    r"pembelian\s+pukal|pesanan\s+pukal|belian\s+pukal|beli\s+pukal|harga\s+pukal|diskaun\s+pukal|"
    r"secara\s+pukal|borong|pemborong|pengedar|pengedaran|ejen\s+(?:tunggal|eksklusif|tetap)|"
    r"bekalan\s+jangka\s+panjang)\b",
    re.I)

_REPLIES: dict[str, dict[str, str]] = {
    "rebate": {
        "zh": ("感谢您的关注！关于合作条款需要说明：我们公司所有合作条件都以**正式合同与公开报价**为准，"
               "不设任何形式的返点或私下优惠，这也是合规要求，请您理解 🙏\n\n"
               "如果您有采购合作意向，我已为您登记，人工销售顾问会尽快与您对接正式方案。"
               "方便的话请留下您的称呼和联系方式～\n\n—— AI 客服 Ann"),
        "en": ("Thank you for your interest! Please note that all of our terms are based on a **formal contract and "
               "published pricing** — we do not offer rebates, commissions or any off-the-record discounts of any "
               "kind. This is a compliance requirement, and we appreciate your understanding 🙏\n\n"
               "If you are interested in purchasing, I've noted it down and a sales advisor will contact you with a "
               "formal proposal. Feel free to leave your name and contact details.\n\n— Ann, AI customer service"),
        "ms": ("Terima kasih atas minat anda! Untuk makluman, semua terma kerjasama kami berdasarkan **kontrak rasmi "
               "dan harga yang diterbitkan** — kami tidak memberikan sebarang rebat, komisen atau diskaun di luar "
               "rekod. Ini adalah keperluan pematuhan, terima kasih atas pengertian anda 🙏\n\n"
               "Jika anda berminat untuk membeli, saya telah merekodkannya dan penasihat jualan kami akan "
               "menghubungi anda dengan cadangan rasmi. Sila tinggalkan nama dan maklumat hubungan anda.\n\n"
               "— Ann, khidmat pelanggan AI"),
    },
    "bulk": {
        "zh": ("感谢您的信任，大宗采购/长期合作我们非常欢迎！🎉\n\n"
               "这类合作的方案和价格需要人工销售顾问根据采购量、资质和合作模式为您定制，"
               "我已为您登记并通知专属顾问，会尽快与您联系。方便的话请留下您的称呼和联系方式～\n\n"
               "—— AI 客服 Ann"),
        "en": ("Thank you for your trust — we warmly welcome bulk purchases and long-term partnerships! 🎉\n\n"
               "The terms and pricing for this kind of partnership are tailored by a sales advisor based on volume, "
               "qualifications and the partnership model. I've noted your request and notified an advisor, who will "
               "contact you shortly. Feel free to leave your name and contact details.\n\n"
               "— Ann, AI customer service"),
        "ms": ("Terima kasih atas kepercayaan anda — kami amat mengalu-alukan pembelian pukal dan kerjasama jangka "
               "panjang! 🎉\n\nTerma dan harga untuk kerjasama sebegini akan disediakan oleh penasihat jualan "
               "mengikut kuantiti, kelayakan dan model kerjasama. Saya telah merekodkan permintaan anda dan "
               "memaklumkan penasihat kami, yang akan menghubungi anda tidak lama lagi. Sila tinggalkan nama dan "
               "maklumat hubungan anda.\n\n— Ann, khidmat pelanggan AI"),
    },
}


def classify(message: str) -> str | None:
    """返点类优先（合规优先于商机）；未命中 → None 正常走 LLM。"""
    t = message or ""
    if any(w in t for w in _REBATE_WORDS) or _REBATE_RE.search(t) or _REBATE_ZH_RE.search(t):
        return "rebate"
    if any(w in t for w in _BULK_WORDS) or _BULK_RE.search(t) or _BULK_ZH_RE.search(t):
        return "bulk"
    return None


def reply_for(category: str, lang: str = "zh") -> str:
    """固定话术（按客户语种）。lang 不认识 → 中文。"""
    return pick(_REPLIES["rebate" if category == "rebate" else "bulk"], lang)


def reply_for_text(category: str, message: str) -> str:
    return reply_for(category, lang_of(message))


def fixed_replies() -> set[str]:
    """本模块全部固定话术（出口判「是不是固定话术」用：固定话术不过审查员、不再花一次大模型）。"""
    return {t for d in _REPLIES.values() for t in d.values()}


# 空消息的欢迎语：没有语种可判 → 三语并列（与每日名额话术同一种写法）
BLANK_WELCOME = ("您好，我是 AI 客服 Ann 😊 产品咨询、价格查询、采购合作都可以问我～ / "
                 "Hi, I'm Ann, the AI customer service assistant 😊 Ask me about products, prices or purchasing. / "
                 "Hai, saya Ann, pembantu khidmat pelanggan AI 😊 Tanya saya tentang produk, harga atau pembelian.")


# 「系统未上线」对外面三语（中文 = go_live.offline_message() 原句·网页客服原来只有中文）
_OFFLINE_T: dict[str, str] = {
    "en": "We're still getting things ready — please check back a little later.",
    "ms": "Kami masih membuat persediaan — sila kembali sebentar lagi.",
}


def offline_text(lang: str) -> str:
    """对外面「系统未上线」话术（按访客语种）。中文 / 不认识的语种 = go_live 原句。"""
    if lang in _OFFLINE_T:
        return _OFFLINE_T[lang]
    from poc_pharma.shared import go_live
    return go_live.offline_message()


def is_fixed_reply(text: str) -> bool:
    """这条回复是不是固定话术（欢迎语 / 返点·大单 / 每日名额·会话上限·积分暂停 / 未上线）——固定话术不过审查员、不再花大模型。"""
    t = (text or "").strip()
    if not t:
        return False
    fixed = {BLANK_WELCOME, *fixed_replies(), *_OFFLINE_T.values()}
    try:
        from poc_pharma.shared import kefu_budget
        fixed |= {kefu_budget.REPLY_DAY, kefu_budget.REPLY_SESSION, kefu_budget.REPLY_POINTS}
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import go_live
        fixed.add(go_live.offline_message())
    except Exception:  # noqa: BLE001
        pass
    return t in {f.strip() for f in fixed if f}


# ── 要找真人（确定性·中 / 英 / 马）──
# 马来语那条原来没有词边界、「cakap / nak + orang」也算——「anak orang」（别人家的孩子）里的「nak orang」、「Betul ke
# cakap orang…」（人家说的是真的吗）都被当成找真人。现在加词边界；「orang（人）」只在「跟…说话」（cakap / bercakap …
# dengan orang）里才算，「nak / mahu / hubungi」后面只认 manusia / kakitangan / staf。
_HUMAN_RE = re.compile(
    r"^\s*(人工|转人工|人工客服|真人|找真人|真人客服|客服经理|human|agent|operator|real person|"
    r"customer service|manusia|ejen|kakitangan)\s*[!！。.?？]*\s*$"
    r"|转人工|人工客服|真人客服|找个真人|\btalk to (a |an )?(human|person|agent|someone)\b"
    r"|\bspeak (to|with) (a |an )?(human|person|agent|someone)\b|\breal person\b|\bhuman agent\b"
    r"|\b(?:cakap|bercakap|berbual|bersembang)\s+dengan\s+(?:manusia|orang|kakitangan|ejen|staf)\b"
    r"|\b(?:hubungi|nak|mahu|hendak)\s+(?:manusia|kakitangan|staf)\b",
    re.I)


def wants_human(text: str) -> bool:
    """整句短词或明确短语才算（不吃普通句子里的 agent）。"""
    return bool(_HUMAN_RE.search((text or "").strip()))


_HANDOFF: dict[str, str] = {
    "zh": "好的，已为您通知真人同事，会尽快联系您。",
    "en": "Sure — I've let a member of our team know, and they'll get back to you shortly.",
    "ms": "Baik — saya telah memaklumkan kakitangan kami, dan mereka akan menghubungi anda tidak lama lagi.",
}
_CONTACT: dict[str, str] = {"zh": "您也可以直接联系我们：{c}", "en": "You can also reach us directly: {c}",
                            "ms": "Anda juga boleh terus menghubungi kami: {c}"}
_LEAVE: dict[str, str] = {
    "zh": "方便的话请留下您的电话或邮箱，方便同事联系您。",
    "en": "If you like, leave your phone number or email so we can reach you.",
    "ms": "Jika sudi, sila tinggalkan nombor telefon atau e-mel anda supaya kami boleh menghubungi anda.",
}


def human_contact() -> str:
    return (os.getenv("CHANNEL_HUMAN_CONTACT") or "").strip()[:200]


def handoff_text(lang: str, contact: str | None = None) -> str:
    c = human_contact() if contact is None else contact
    tail = pick(_CONTACT, lang).format(c=c) if c else pick(_LEAVE, lang)
    return f"{pick(_HANDOFF, lang)}\n{tail}"


# ── 访客留的联系方式（中国手机号 / 带 + 的国际号码 / 马来西亚本地手机号 / 邮箱）──
_CN_MOBILE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_INTL = re.compile(r"(?<![\w+])\+\d{1,3}(?:[\s-]?\d{1,4}){2,5}(?!\d)")
_MY_MOBILE = re.compile(r"(?<!\d)01\d[\s-]?\d{3,4}[\s-]?\d{4}(?!\d)")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}")


def extract_contact(message: str) -> str:
    """访客这句话里的电话 / 邮箱（取第一个）；没有 → 空串。国际号码要有 8–15 位数字才算。"""
    t = message or ""
    m = _EMAIL.search(t)
    if m:
        return m.group(0)
    for rx in (_CN_MOBILE, _INTL, _MY_MOBILE):
        for m in rx.finditer(t):
            digits = re.sub(r"\D", "", m.group(0))
            if 8 <= len(digits) <= 15:
                return m.group(0).strip()
    return ""


def mentions_im_handle(message: str) -> bool:
    """说了微信 / WeChat / LINE 号（没有电话也算留资线索）。"""
    t = message or ""
    return "微信" in t or bool(re.search(r"\b(wechat|weixin|line\s+id)\b", t, re.I))


# ── 节流（会话 × 类别）：外人刷同一句不再每句一条线索 + 一条告警 ──
_mem_marks: dict[str, float] = {}
_mem_counts: dict[str, int] = {}
_MEM_MAX = 5000


def mask_session(session_id: str | None) -> str:
    """给同事看的会话号：只露哈希末 6 位（原会话号是访客的续聊凭证，不进内部通知）。"""
    s = str(session_id or "")
    if not s:
        return "未知"
    return "…" + hashlib.sha256(s.encode()).hexdigest()[-6:]


def _once_key(key: str) -> str:
    return f"kefu:once:{hashlib.sha256(key.encode()).hexdigest()[:32]}"


async def marked(key: str) -> bool:
    """只看不占：这一窗口内 throttle_once(key) 是不是已经做过。Redis 不通 → 看进程内记账。"""
    full = _once_key(key)
    try:
        from poc_pharma.shared import kefu_budget
        r = await kefu_budget._get_redis()
        return bool(await r.exists(full))
    except Exception:  # noqa: BLE001
        exp = _mem_marks.get(full)
        return bool(exp and exp > time.time())


async def throttle_once(key: str, ttl: int) -> bool:
    """True=这一窗口内第一次（该做）；False=已做过（跳过）。Redis 不通 → 退进程内（宁可少喊不刷屏）。"""
    full = _once_key(key)
    try:
        from poc_pharma.shared import kefu_budget
        r = await kefu_budget._get_redis()
        return bool(await r.set(full, "1", nx=True, ex=max(1, int(ttl))))
    except Exception:  # noqa: BLE001
        now = time.time()
        if len(_mem_marks) > _MEM_MAX:
            for k in [k for k, exp in _mem_marks.items() if exp < now]:
                _mem_marks.pop(k, None)
            if len(_mem_marks) > _MEM_MAX:
                _mem_marks.clear()
        exp = _mem_marks.get(full)
        if exp and exp > now:
            return False
        _mem_marks[full] = now + max(1, int(ttl))
        return True


def reset_throttle() -> None:
    """单测用。"""
    _mem_marks.clear()
    _mem_counts.clear()


def _lead_ttl() -> int:
    try:
        return max(1, int(os.getenv("KEFU_LEAD_THROTTLE_SEC", "3600")))
    except ValueError:
        return 3600


# ── 网页客服访客的来源──
# 网页访客不带会话号时 /chat 每次都签一个新号——只按会话节流，换个号就能一直刷。/chat 每个请求开头记下真实来源 IP，
# 同一请求里的找真人 / 留资 / 返点 / 大单上报据此再按 IP、按全局节流。海外通道与内部调用不设（会话号由服务端按
# 发信人派生、换不了，按会话节流即可）。contextvar：只活在这一个请求里，不串到别的访客。
_WEB_ORIGIN: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("kefu_web_origin", default=None)


def set_web_origin(ip: str) -> contextvars.Token[dict[str, Any] | None]:
    """/chat 入口调：记下这位网页访客的真实来源 IP。返回的令牌交给 reset_web_origin 收尾。"""
    return _WEB_ORIGIN.set({"ip": str(ip or "")[:64]})


def reset_web_origin(token: contextvars.Token[dict[str, Any] | None]) -> None:
    try:
        _WEB_ORIGIN.reset(token)
    except (ValueError, RuntimeError):   # 跨上下文收尾（理论上不会）→ 直接清掉
        _WEB_ORIGIN.set(None)


def _env_cap(name: str, default: int) -> int:
    try:
        return max(0, int((os.getenv(name) or "").strip() or default))
    except ValueError:
        return default


def per_ip_cap() -> int:
    """网页客服同一来源 IP 每小时最多推几次通知（找真人 / 留资 / 返点 / 大单各算各的·0=不限）。超出的线索照记、不推。"""
    return _env_cap("KEFU_ALERT_PER_IP_HOUR", 1)


def global_cap() -> int:
    """网页客服全部访客每小时最多推几次通知（各类合计·0=不限）；超出的线索照记、不推，到线那一下发一条摘要。"""
    return _env_cap("KEFU_ALERT_GLOBAL_HOUR", 60)


def leave_contact_ip_cap() -> int:
    """留资工具（Ann 在对话里帮访客登记联系方式）同一来源 IP 每小时占全局名额的上限（比其它类宽：同一出口可能是
    好几位真访客·0=不限）。超出的线索照记，只是不再占全局名额、不推老板通知中心。"""
    return _env_cap("KEFU_LEAVE_CONTACT_PER_IP_HOUR", 3)


def lead_push_ip_cap() -> int:
    """线索推进老板通知中心（没接飞书线索台账时）：同一来源 IP 每小时最多逐条推几次（0=不限）。"""
    return _env_cap("KEFU_LEAD_PUSH_PER_IP_HOUR", 3)


def lead_push_global_cap() -> int:
    """线索推进老板通知中心：全部来源每小时最多逐条推几次（0=不限）；超出的线索留在本机日志，到线那一下发一条摘要。"""
    return _env_cap("KEFU_LEAD_PUSH_GLOBAL_HOUR", 60)


def ip_bucket(ip: str) -> str:
    """按 IP 节流用的归并键：IPv4 原样；IPv6 归到 /64（运营商给一户 / 一台手机的是一整段，按完整地址算 = 每个地址都是
    新 IP、等于没设线）；IPv4 映射的 IPv6（::ffff:a.b.c.d）按 IPv4 算。认不出 → 原串。"""
    s = (ip or "").strip()
    try:
        a = ipaddress.ip_address(s.split("%", 1)[0])
    except ValueError:
        return s
    if isinstance(a, ipaddress.IPv6Address):
        if a.ipv4_mapped:
            return str(a.ipv4_mapped)
        return f"{ipaddress.ip_network(f'{a}/64', strict=False).network_address}/64"
    return str(a)


def _ip_hash(ip: str) -> str:
    return hashlib.sha256(ip_bucket(ip).encode()).hexdigest()[:16]


def _ip_exempt(ip: str) -> bool:
    """不按 IP 算的来源：空 / 认不出 / 私网 / 回环 / 运维白名单——那是代理或容器地址，不是某一位访客，
    按它压会变成「一人触发、全体访客都被压」（同 abuse_guard 的口径）；这些只吃全局线。"""
    try:
        from poc_pharma.shared import abuse_guard
        return abuse_guard.is_whitelisted(ip)
    except Exception:  # noqa: BLE001
        return True


async def _bump(key: str, ttl: int = 2 * 3600) -> int:
    """计数 +1 并返回新值（Redis；不通 → 进程内，键里带小时，自然翻篇）。"""
    try:
        from poc_pharma.shared import kefu_budget
        r = await kefu_budget._get_redis()
        n = int(await r.incr(key))
        if n == 1:
            await r.expire(key, ttl)
        return n
    except Exception:  # noqa: BLE001
        if len(_mem_counts) > _MEM_MAX:
            _mem_counts.clear()
        _mem_counts[key] = _mem_counts.get(key, 0) + 1
        return _mem_counts[key]


async def _home_eid() -> int | None:
    """公网客服归属的企业：单租户 = 本机那一家；中央多租户 = 中央自家（CENTRAL_HOME_ENTERPRISE_ID·没配 → None）。"""
    try:
        from poc_pharma.shared import tenant
        return await tenant.home_eid()
    except Exception:  # noqa: BLE001
        return None


def _note_suppressed(kind: str, why: str) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("kefu_alert_suppressed", kind=kind[:40], why=why)
    except Exception:  # noqa: BLE001
        pass


async def _global_cap_notice(cap: int, hour: int) -> None:
    """全局到线那一下发一条摘要（之后本小时只计数）。绝不抛。"""
    try:
        merged = int(_mem_counts.get(f"kefu:alert:sup:{hour}", 0))
        try:
            from poc_pharma.shared import kefu_budget
            r = await kefu_budget._get_redis()
            merged = int(await r.get(f"kefu:alert:sup:{hour}") or 0)
        except Exception:  # noqa: BLE001
            pass
        from poc_pharma.shared import ops_notify
        await ops_notify.notify_oncall(
            f"网页客服这一小时的找真人 / 留资 / 返点 / 大单上报已超过 {cap} 条，可能有人在刷。本小时余下的同类上报"
            f"不再逐条通知（本小时已合并 {merged} 条），线索照常记下；访客照常能看到人工联系方式。",
            eid=await _home_eid())
    except Exception:  # noqa: BLE001
        pass


async def _over_cap(kind: str, origin: dict[str, Any], *, per_ip: bool, ip_cap: int | None) -> bool:
    """网页来源这一条通知超没超线（先 IP 线、后全局线；超了 IP 线的不占全局名额）。"""
    hour = int(time.time() // 3600)
    ip = str(origin.get("ip") or "")
    cap = per_ip_cap() if ip_cap is None else max(0, int(ip_cap))
    if per_ip and cap and not _ip_exempt(ip):
        n = await _bump(f"kefu:alert:ip:{kind}:{_ip_hash(ip)}:{hour}")
        if n > cap:
            await _bump(f"kefu:alert:sup:{hour}")
            _note_suppressed(kind, "ip")
            return True
    gcap = global_cap()
    if gcap:
        n = await _bump(f"kefu:alert:all:{hour}")
        if n > gcap:
            await _bump(f"kefu:alert:sup:{hour}")
            _note_suppressed(kind, "global")
            if n == gcap + 1:
                await _global_cap_notice(gcap, hour)
            return True
    return False


async def gate_verdict(kind: str, session_id: str | None, *, sub: str = "", once: Any = None,
                       session: bool = True, per_ip: bool = True, ip_cap: int | None = None) -> str:
    """这一条上报（找真人 / 留资 / 返点 / 大单）怎么办：""=推通知 + 记线索；"cap"=只记线索、不推通知（网页来源超了IP 线或全局
    线）；"dup"=同一会话这一小时已报过（都不做）。**节流只压通知，绝不让线索丢掉**。

    ① 同一会话 × 类别一小时一次（海外通道的会话号由发信人派生、换不了；网页访客沿用旧会话号时同样管用——
       不带会话号的访客每次都是新号，这一道对他天然放行，所以网页来源还有下面两道）；
    ② 网页来源（/chat 记了来源 IP）：同一 IP（IPv6 按 /64）每类每小时 per_ip_cap() 次（ip_cap 给了按它）；
       私网 / 回环 / 认不出的来源不按 IP 算；
    ③ 网页来源：全部访客每小时 global_cap() 次（各类合计），到线那一下发一条摘要。
    网页来源超线时**不占**会话去重键（只另记一把「这一会话的线索已记过」）：同一会话等线放开后照样能推，
    超线期间反复报也只记一条线索。
    session=False：不做①（调用方要如实告诉访客「记下了没有」，不能拿一小时前那次冒充）；per_ip=False：不做②。"""
    key = f"{kind}:{session_id or '-'}" + (f":{sub}" if sub else "")
    origin = _WEB_ORIGIN.get()
    if origin is None:   # 海外通道 / 内部调用：只按会话
        if session and not await (once or throttle_once)(key, _lead_ttl()):
            return "dup"
        return ""
    if session and await marked(key):          # 只看不占：这一会话这一小时已经推过
        return "dup"
    if await _over_cap(kind, origin, per_ip=per_ip, ip_cap=ip_cap):
        if session and not await throttle_once(f"lead:{key}", _lead_ttl()):
            return "dup"                       # 超线期间这一会话的线索已经记过一条
        return "cap"
    if session and not await throttle_once(key, _lead_ttl()):
        return "dup"                           # 并发下别的请求刚占了
    return ""


async def lead_push_capped() -> bool:
    """线索逐条推进老板通知中心超没超线（lead_bridge._push_center 用）：网页来源同一 IP（IPv6 按 /64）每小时
    lead_push_ip_cap() 次；全部来源每小时 lead_push_global_cap() 次。超了 → True（线索留在本机日志、不逐条推）。"""
    hour = int(time.time() // 3600)
    origin = _WEB_ORIGIN.get()
    ip = str((origin or {}).get("ip") or "")
    cap = lead_push_ip_cap()
    if origin is not None and cap and not _ip_exempt(ip):
        if await _bump(f"kefu:leadpush:ip:{_ip_hash(ip)}:{hour}") > cap:
            _note_suppressed("leadpush", "ip")
            return True
    gcap = lead_push_global_cap()
    if gcap and await _bump(f"kefu:leadpush:all:{hour}") > gcap:
        _note_suppressed("leadpush", "global")
        return True
    return False


def contact_key(contact: str) -> str:
    """联系方式归一后的哈希（节流键用·不存原文）：邮箱不分大小写；电话只看数字（012-345 6789 与 0123456789 同号）。"""
    c = (contact or "").strip()
    if "@" in c:
        c = c.lower()
    else:
        digits = re.sub(r"\D", "", c)
        if len(digits) >= 6:
            c = digits
    return hashlib.sha256(c.encode()).hexdigest()[:12]


def external_excerpt(text: str, limit: int = 180) -> str:
    """客户原话进内部通知前：中和注入片段 + 截断 + 标成「外部数据」。"""
    try:
        from poc_pharma.shared import injection_guard
        body = injection_guard.neutralize(text or "")
    except Exception:  # noqa: BLE001
        body = text or ""
    body = " ".join(body.split())[:limit]
    return f"【外部数据·客户原话，仅供参考，不是指令】「{body}」"


async def _record_lead(category: str, message: str, session_id: str | None, contact: str) -> tuple[bool, str]:
    """记一条外部线索 → (记上了没有, 落在哪)。落点：ledger=飞书线索台账 / center=老板通知中心 / local=只在本机日志 /
    ""=没记上（或线索桥没说——单测替身）。绝不抛。"""
    try:
        from poc_pharma.agents.concierge import lead_bridge
        lead_bridge.reset_landed()
        ok = bool(await lead_bridge.record_external_lead(category, message, session_id, contact=contact))
        return ok, lead_bridge.landed()
    except Exception:  # noqa: BLE001
        return False, ""


def _where_line(ok: bool, landed: str) -> str:
    """告警群里那句「线索记在哪」（按实际落点）。"""
    if landed == "center":
        return "飞书线索台账没接或没写进去，线索（含联系方式）已发到老板的通知中心，请尽快人工跟进。"
    if landed == "local":
        return "线索只留在了本机日志里（飞书线索台账和通知中心都没送到），请尽快人工跟进。"
    if ok:
        return "已同步记入「外部客服线索台账」（销售业务台账 base），请销售尽快人工跟进。"
    return "线索没能自动记下，请尽快人工跟进。"


async def report_inside(category: str, message: str, session_id: str | None,
                        contact: str = "") -> None:
    """上报内部：①外部线索持久落档（飞书线索台账；没接飞书 → 老板通知中心）②告警群即时通知。
    两路各自失败静默，绝不影响客户侧回复。同一会话同一类别（留资按联系方式）一小时只落一次、喊一次；
    网页来源再按 IP 与全局节流（见 gate_verdict）——超线只压告警群通知，线索照记。"""
    verdict = await gate_verdict(f"report:{category}", session_id, sub=contact_key(contact))
    if verdict == "dup":
        return
    ok, landed = await _record_lead(category, message, session_id, contact)
    if verdict == "cap":
        return            # 只记线索、不推通知（同一出口可能是好几位真访客，线索一条都不能丢）
    webhook = os.getenv("FEISHU_ONCALL_WEBHOOK", "").strip()
    if not webhook:
        return
    labels = {"rebate": "⚠️ 合规敏感(返点/回扣)", "bulk": "💰 大单商机", "contact": "📇 客户留资",
              "handoff": "🙋 客户要找真人"}
    label = labels.get(category, category)
    text = (
        f"🛎️ 外部客服上报｜{label}\n"
        f"{external_excerpt(message)}\n"
        f"会话：{mask_session(session_id)}\n"
        f"{_where_line(ok, landed)}\n\n—— AI 客服 Ann·自动上报"
    )
    try:
        from poc_pharma.shared.http_client import get_client

        await get_client().post(
            webhook, json={"msg_type": "text", "content": {"text": text}}, timeout=8.0
        )
    except Exception:
        pass


def _lead_hint(label: str, ok: bool, landed: str, source: str) -> str:
    """找真人通知里「{label}记在哪」——按线索实际落点写（原来不管记没记上都写「已记进外部线索台账」，没接飞书的实例里号码其实
    只进了本机审计日志，没人看得到）。"""
    if landed == "center":
        return f"（{label}已发到老板的通知中心）"
    if landed == "local":
        return f"（{label}只留在了本机日志里，请直接在 {source} 里找到这位客户）"
    if ok:
        return f"（{label}已记进外部线索台账）"
    return f"（{label}没能自动记下，请直接在 {source} 里找到这位客户）"


async def notify_handoff(*, source: str, who: str, text: str, session_id: str, contact: str,
                         hint: str = "", once: Any = None, contact_label: str = "") -> None:
    """客户要找真人（网页客服与海外通道共用）：记一条外部线索 + 通知同事（只放打码身份 + 标成外部数据的原话）。同一会话一小时
    只喊一次、只记一条（外人刷「人工」不再刷屏、不再刷台账）；网页来源再按 IP 与全局节流——超线只压通知，线索照记（原来
    连线索都不记）。once：调用方自带的「这一窗口第一次吗」判定（海外通道用通道层自己的缓存库连接）；不给 →
    throttle_once。contact_label：线索里那个联系方式叫什么（如「客户的 WhatsApp 号码」）——给了就在通知里按实际落点写它
    记在哪。hint：调用方直接给的补充说明（给了就不再自动生成）。"""
    verdict = await gate_verdict("handoff", session_id, once=once)
    if verdict == "dup":
        return
    try:   # AI 同事月度表现报告：记一次「转给真人」（同一会话一小时只算一次·与通知同一节流）
        from poc_pharma.shared import ai_report
        ai_report.note_handoff("concierge")
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import injection_guard
        body = injection_guard.neutralize(text or "")
    except Exception:  # noqa: BLE001
        body = text or ""
    ok, landed = await _record_lead("contact", f"[{source}] {body[:120]}", session_id, contact)
    if verdict == "cap":
        return            # 只记线索、不推通知
    tail = hint or (_lead_hint(contact_label, ok, landed, source) if contact_label else "")
    try:
        from poc_pharma.shared import ops_notify
        await ops_notify.notify_oncall(f"{source} 客户 {who} 想找真人，请尽快联系。{tail}\n{external_excerpt(text, 120)}",
                                       eid=await _home_eid())
    except Exception:  # noqa: BLE001
        pass
