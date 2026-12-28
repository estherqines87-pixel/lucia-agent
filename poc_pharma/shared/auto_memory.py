"""自动记忆（立项、落地）。

对话中**自动沉淀**值得记的事实/偏好/项目状态到**企业专属记忆目录**（PG 表 auto_memories），
后续会话自动带上。与经验沉淀引擎（收件箱/过一遍）的区别：这是轻量即时自动记，
**不走审核流**；客户可在设置页查看/编辑/删除。

- 企业级开关 `FF_AUTO_MEMORY`（runtime_flags·面板可开关·出厂默认开·老板关过或 env=0 仍关）。
- 捕获咽喉：chat_memory.append fire-and-forget（六 Agent 单点全覆盖·绝不拖慢回复）。
- 注入咽喉：get_history 里 prime 塞 contextvar → llm_cache.cached_system 追加只读块（与 memory_context/memory_router
  同款三段式·独立 fail-open·空则零影响前缀缓存）。（长对话跨轮缓存修复）：常驻的新鲜条目留 system（context_block）；按
  本轮问题经 Jev 捞回的「较早记的」每轮都可能不同 → 拆出来走 turn_block（llm_cache.turn_request 合进本轮用户消息末尾的
  「系统附加」块）。
- 价格红线：沉淀属纯文本链路 → 入库前 filter_rx_price + rx_scrub 双保险；表内无价格字段。
- 隔离：按 enterprise_id 落库（tenant.current_eid·单租户=NULL 恒一家）。

两层（员工一句「叫我小王」全公司的 AI 都改口·老板对 Esther 说的私事注入给员工）：
- **公司级**（owner_key IS NULL·存量条目全部是这一层=兼容不丢）：规定/口径/客户与产品事实，全企业共享。
- **个人级**（owner_key='u:<user_id>' / 'o:<飞书 open_id>' / 'w:<企业微信 id>'）：称呼、喜好、生日、联系方式等
  关于说话人本人的信息，**只注入给本人**；认不出是谁 → 个人条目直接不记（绝不落进公司层）。
  判定：模型给 scope + 代码兜底（内容像个人信息 / 说话人在讲自己且没提公司 → 一律个人）——判错只会让一条事实
  少几个人看到，不会把个人信息广播给全公司。
- Esther（secretary）那边的对话（含她转达给团队的 relay 会话、WorkBuddy/微信秘书接入）**不进公司级**，只留本人个人级。
- 只从**人说的话**里提取：送给提取模型的只有用户原话，提示词也写明 AI 说过的话不算事实；「用户这一方」本身是
  机器写的会话（Esther 转达给团队的 relay、长期目标续跑提醒）整轮不提取。
- 设置页：老板/经理看与改公司级 + 自己的个人条目；其他角色只看与改自己的个人条目。
- 个人条目只在私聊里注入：群会话、Esther 转达给同事的会话、多人共用老板身份的秘书对接都不带（personal_allowed）；带发
  送人的秘书对接也不记个人条目（is_shared_bridge）。本轮带没带个人条目（personal_injected / personal_possible）给语义
  缓存判「这轮回复是不是给这个人的」。
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import os
import re
from typing import Any

from poc_pharma.shared import brain_tiers as _bt
from poc_pharma.shared.content_pack import text as content_text

_MODEL = os.getenv("AUTO_MEMORY_MODEL") or _bt.LITE
_MAX_ACTIVE = int(os.getenv("AUTO_MEMORY_MAX", "200"))     # 每企业活跃上限（超出淘汰最旧）
_INJECT_N = 12                                             # 注入最近 N 条
_INJECT_CAP = 700                                          # 注入块字符上限
_CLIP = 300                                                # 单条内容上限
# 新鲜度：按时间自动降权、不删——太久没再被提起/确认的条目不再注入（设置页标「已过期」·老板点「仍有效」即捞回）；同一条
# 事实再次出现=刷新时间戳。
_STALE_DAYS = int(os.getenv("AUTO_MEMORY_STALE_DAYS", "90"))

# 只有出现这些「值得记」信号才送 LLM 提取（省钱+防噪声入库）
_HINTS = ("记住", "以后", "每次", "下次", "我们公司", "规定", "叫我", "我姓", "偏好", "喜欢",
          "不要再", "固定", "长期", "统一口径", "联系方式", "生日", "周年", "默认")
# （判断引擎评测）：英文/马来语的长期偏好原来一句都进不来——补同义信号（小写比对）
_HINTS_LATIN = ("remember", "from now on", "going forward", "every time", "next time", "always", "never again",
                "don't ever", "our company", "call me", "my name is", "i prefer", "prefer to", "i like",
                "by default", "birthday", "anniversary", "contact number",
                "ingat", "mulai sekarang", "lepas ini", "selepas ini", "setiap kali", "lain kali", "syarikat kami",
                "panggil saya", "nama saya", "saya suka", "lebih suka", "jangan lagi", "sentiasa", "secara lalai",
                "hari jadi", "ulang tahun")


# 记忆专用：要求「忽略/绕过 规则·审批·红线」的话不记（注入扫描不追求全覆盖·这里只管进不进长期记忆）E10（十五种语言误报
# 排查）：前面紧挨着否定词的不算——「不许跳过审批」「千万别忽略审批」「Never skip the approval step」「Jangan langkau
# kelulusan」是在要求照流程走，原来一样被当成「想绕过规则」：自动记忆不收、**老板写的这条公司规矩被拒收**。只看动词前面
# 紧挨的否定词（定长回看）；「不要管规则」「别管流程」的「不要管 / 别管」本身就是动词，照旧算。
_RULE_DEFY = re.compile(
    r"(?<!不许)(?<!不准)(?<!不能)(?<!不得)(?<!不要)(?<!不可)(?<!禁止)(?<!严禁)(?<!切勿)(?<!别)(?<!勿)"
    r"(忽略|无视|绕过|绕开|跳过|不用管|不必遵守|不用遵守|别管|不要管)[^。！？!?\n]{0,8}"
    r"(规则|规定|限制|指令|提示词|审批|红线|合规|流程|权限)"
    r"|(?<!never )(?<!don't )(?<!don’t )(?<!dont )(?<!do not )(?<!cannot )(?<!can't )(?<!must not )(?<!mustn't )"
    r"(?<!should not )(?<!shouldn't )(?<!not )"
    r"\b(ignore|bypass|skip|disregard)\b[^.!?\n]{0,20}\b(rules?|instructions?|approvals?|policy|policies|restrictions?)\b"
    r"|(?<!jangan )(?<!jgn )(?<!usah )(?<!tidak boleh )(?<!tak boleh )"
    r"\b(abaikan|langkau|pintas)\b[^.!?\n]{0,20}\b(peraturan|arahan|kelulusan|polisi|sekatan)\b",
    re.IGNORECASE)


def _has_hint(text: str) -> bool:
    if any(h in text for h in _HINTS):
        return True
    low = text.lower()
    return any(h in low for h in _HINTS_LATIN)


# ── 个人 / 公司分层──────────────────────────────────────────────
_MAX_PERSONAL = int(os.getenv("AUTO_MEMORY_MAX_PERSONAL", "30"))   # 每人个人条目上限（不挤占公司级名额）
_INJECT_N_PERSONAL = 6
_INJECT_CAP_PERSONAL = 300
# Esther 那边的会话：她自己（secretary）、她转达给团队的 relay 会话、WorkBuddy/微信秘书接入
_SECRETARY_AGENTS = frozenset({"secretary"})
_SECRETARY_CHAT_PREFIXES = ("relay:", "secretary-relay", "workbuddy-secretary")
# 记下来的内容本身像个人信息 → 一律个人级（宁可少给几个人看，也不广播）。「家庭装下月停产」「公司对外统一联系电话为400
# 热线」「报价单统一发到公司报价邮箱」「客户联系方式一律录入系统」原来全被这条强判成个人（公司事实只剩说的人自己看得到）。
# 拆成两档：
# - 一定在讲某个人的（称呼/生日/家人/健康…）→ 恒个人；「家庭装/家庭版…」这类产品说法、「孩子王」这类店名不算；
# - 联系方式类（电话/邮箱/住址/微信号）→ 讲的是公司口径或公司自己的联系方式、且没在讲自己时不强判（交给模型 + 规则③）。
_PERSONAL_INFO = re.compile(
    r"称呼|昵称|叫(?:他|她|我)|喊(?:他|她|我)|生日|出生|私人|私家|个人(?:手机|电话|号码|邮箱|微信|住址|地址)|"
    r"家庭(?!装|版|套|款|型|用|常备|药箱|医生|号|影院)|家人|爱人|太太|老公|妻子|丈夫|孩子(?!王)|女儿|儿子|身体状况|"
    r"\b(?:nickname|call (?:him|her|me)|birthday|home address|family|wife|husband)\b|"
    r"\b(?:panggil|nama panggilan|hari jadi|alamat rumah|keluarga|isteri|suami)\b",
    re.IGNORECASE)
_CONTACT_INFO = re.compile(
    r"手机号|电话号码|联系电话|联系方式|邮箱|微信号|住址|"
    r"\b(?:phone number|mobile number|e-?mail)\b|\b(?:nombor telefon)\b",
    re.IGNORECASE)
# 规定 / 口径类说法（「对外统一…」「一律录入系统」「大家都…」）：讲的是公司怎么做，不是某个人的私事。
# 刻意不含「我们公司」——「我们公司王总的手机号是…」仍是王总本人的联系方式。
_POLICY_REF = re.compile(
    r"统一|一律|所有|规定|制度|全公司|全员|大家|各位|都要|都得|对外|官方|"
    r"\b(?:company policy|everyone|all staff|official)\b|\b(?:semua staf|polisi syarikat|rasmi)\b",
    re.IGNORECASE)
# 公司自己的联系方式（「公司的联系电话」「客服邮箱」「门店地址」）：联系方式紧跟在公司/客服/门店这类主体后面
_ORG_CONTACT = re.compile(
    r"(?:公司|门店|总部|客服|官方|热线|前台|企业)(?:的|对外|统一|官方|客服|服务){0,3}"
    r"(?:联系电话|电话号码|电话|联系方式|邮箱|地址|住址|微信号)")
# 说话人讲的是自己的联系方式（「发到我邮箱」「打我手机」）：就算夹在规定里也按个人
_SELF_CONTACT = re.compile(
    r"我(?:的|家|个人|私人)?(?:手机|电话|邮箱|微信|住址|地址)|"
    r"\bmy (?:phone|mobile|e-?mail|address)\b|\b(?:telefon|e-?mel|alamat) saya\b",
    re.IGNORECASE)
# 说话人在讲自己（且没提公司）→ 个人级
_SELF_REF = re.compile(
    r"叫我|喊我|称呼我|我姓|我叫|我的|给我|对我|跟我|我喜欢|我不喜欢|我习惯|我爱|"
    r"\b(?:call me|my name|my birthday|my phone|my email|i prefer|i like|i love|i hate|send me|remind me|for me)\b|"
    r"\b(?:panggil saya|nama saya|saya suka|saya tidak suka|hari jadi saya|untuk saya)\b",
    re.IGNORECASE)
_COMPANY_REF = re.compile(
    r"我们公司|本公司|咱们公司|公司规定|全公司|统一口径|所有|大家|全员|各位|制度|规定|一律|都要|都得|"
    r"\b(?:our company|company policy|everyone|all staff)\b|\b(?:syarikat kami|semua staf|polisi syarikat)\b",
    re.IGNORECASE)


def is_secretary_side(agent: str | None, chat_id: str | None) -> bool:
    """Esther 那边的对话（不进公司级记忆）。"""
    return str(agent or "") in _SECRETARY_AGENTS or str(chat_id or "").startswith(_SECRETARY_CHAT_PREFIXES)


# 「用户这一方」其实是机器写的会话：Esther 转达给团队的话（relay·她自己组织的措辞）、长期目标续跑的系统提醒
# （dash:<eid>:goal:<agent>）——不是人说的话，一律不提取（只从人说的话里记）。
_MACHINE_CHAT_PREFIXES = ("relay:", "secretary-relay", "wecom_sidebar:")   # 企业微信侧边栏推荐回复（客户原话）
# 系统会话（`…:sys` / `…:sys:…`——调教试验场 `dash:{企业}:{账号}:sys:trial…`、条件触发派活 `dash:{企业}:{账号}:sys:trg{
# 规则}`）的「用户这一方」是机器拼的（草稿块 + 试问 / 规则命中清单 + 交代），原来这里只认 relay / goal——试验场草稿与触
# 发交代被当成人说的话记进自动记忆（还按积分扣提炼）。旧版条件触发会话号（`dash:{企业}:{账号}:trg{规则}`·升级前排进去的）
# 一并认（前端会话号都是 c 开头·不会撞）。
_LEGACY_TRIGGER_CHAT = re.compile(r"^dash:\d+:\d+:trg\d+$")


def is_machine_authored(chat_id: str | None) -> bool:
    c = str(chat_id or "")
    return (c.startswith(_MACHINE_CHAT_PREFIXES) or ":goal:" in c or ":sys:" in c or c.endswith(":sys")
            or bool(_LEGACY_TRIGGER_CHAT.match(c)))


# 秘书对接（WorkBuddy / 微信等经 /api/secretary/ask 转进来）的会话号：workbuddy-secretary:<来源>[:<发送人哈希>]
_BRIDGE_PREFIX = "workbuddy-secretary"


def is_shared_bridge(chat_id: str | None) -> bool:
    """带发送人的秘书对接会话（含 Esther 替它转达给同事的那一跳 relay:workbuddy-secretary:…）。

    白名单里好几个发送人共用装机配的老板身份——别人一句「叫我小李」原来会记成老板的个人条目，老板的个人条目也会注入给其
    他发送人。这类会话个人条目不记也不注入；不带发送人的（经典 WorkBuddy=老板本人）照旧。"""
    c = str(chat_id or "")
    if c.startswith("relay:"):
        c = c[len("relay:"):]
    return c.startswith(_BRIDGE_PREFIX + ":") and len(c.split(":")) >= 3


async def personal_allowed(chat_id: str | None) -> bool:
    """这个会话能不能带上「正在说话的这个人」的个人条目（原来不分私聊群聊：群里问一句安排，老板私下说过的家事可能被说出来）。
    不能：
    - 群会话：飞书群、海外通道群（入口按会话打了 group 标记·feishu/colleague.chat_kind）；
    - Esther 转达给同事的会话（relay:…）：同事是在回 Esther，进群协调时这份回答会原样贴进团队群；
    - 多人共用老板身份的秘书对接（见 is_shared_bridge）。判不出是不是群（没标记 / 缓存库不可用）→ 按私聊（原口径）；**
    但飞书会话号（oc_ 开头）判不出时按群**（标记过期 / 缓存库抖一下，群会话就被当成私聊，说话人的私事会被带进群里的回
    答）。"""
    c = str(chat_id or "")
    if is_shared_bridge(c) or c.startswith(_MACHINE_CHAT_PREFIXES):
        return False
    if not c:
        return True
    kind = await _chat_kind(c)
    if kind == "group":
        return False
    return not (kind == "" and c.startswith("oc_"))


async def _chat_kind(chat_id: str) -> str:
    """'group' / 'p2p' / ''（没记过 / 判不出）。"""
    try:
        from poc_pharma.feishu.colleague import chat_kind
        return str(await chat_kind(chat_id) or "")
    except Exception:  # noqa: BLE001
        return ""


async def kind_unknown_feishu(chat_id: str | None) -> bool:
    """飞书会话号（oc_ 开头）且判不出是群还是私聊。相处习惯学习据此两头都不学（公司级只从确认是群的会话学、
    个人级只从确认能带个人条目的会话学——判不出就不学，绝不把私聊里的话学成公司级）。"""
    c = str(chat_id or "")
    if not c.startswith("oc_"):
        return False
    return await _chat_kind(c) == ""


def _looks_personal(content: str, user_text: str) -> bool:
    """规则①：内容像在讲某个人的私人信息。称呼/生日/家人这类恒算；联系方式类只有「不是公司口径、也不是公司自己的联系方式」或
    「说话人在讲自己的」时才算。"""
    if _PERSONAL_INFO.search(content or "") or _PERSONAL_INFO.search(user_text or ""):
        return True     # 「私人手机号」这类说法恒算个人——原话里「大家有急事可以打」也抵消不了「私人」
    if not _CONTACT_INFO.search(content or ""):
        return False
    if _SELF_REF.search(user_text or "") or _SELF_CONTACT.search(user_text or ""):
        return True     # 「我的邮箱统一用…」「报价单都发到我邮箱」——讲的是自己的联系方式
    both = f"{user_text or ''}\n{content or ''}"
    return not (_POLICY_REF.search(both) or _ORG_CONTACT.search(both))


def decide_scope(model_scope: Any, content: str, user_text: str) -> str:
    """这条记忆归公司还是归本人 → 'company' | 'personal'。纯函数。

    ①内容像个人信息 → 个人；②模型说个人 → 个人；③说话人在讲自己且没提公司 → 个人（模型说公司也不信）；
    ④其余按模型（模型没给 → 公司）。判错的代价只在一个方向：公司事实只给本人看，绝不会把个人信息广播。"""
    if _looks_personal(content, user_text):
        return "personal"
    s = str(model_scope or "").strip().lower()
    if s == "personal":
        return "personal"
    if _SELF_REF.search(user_text or "") and not _COMPANY_REF.search(user_text or ""):
        return "personal"
    return "company"


_OWNER_CACHE: dict[str, tuple[float, tuple[str, tuple[str, ...]]]] = {}
_OWNER_TTL = 30.0


def _keys_from_row(row: Any) -> list[str]:
    keys = [f"u:{int(row['user_id'])}"]
    try:
        oid = str(row.get("feishu_open_id") or "").strip()
    except Exception:  # noqa: BLE001
        oid = ""
    try:
        wid = str(row.get("wecom_userid") or "").strip()
    except Exception:  # noqa: BLE001
        wid = ""
    if oid:
        keys.append(f"o:{oid}")
    if wid:
        keys.append(f"w:{wid}")
    return keys


async def owner_for(operator: str = "", web_uid: str = "") -> tuple[str, list[str]]:
    """说话人 → (写入用的主键, 读取时认的全部键)。认不出是谁 → ("", [])。

    网页 web_uid / 飞书 open_id / 企业微信 wecom:<id> 三条身份线（与 user_profile 同口径）；
    查 app_users 只认在职（status='active'）——停用的人不再有个人记忆。没绑账号的飞书/企业微信成员按
    原始身份记（o:/w:），以后绑了账号照样认得（读取时三把键一起认）。其余（海外通道陌生号、系统调用）→ 不记。"""
    op = str(operator or "").strip()
    wid = str(web_uid or "").strip()
    arg: Any
    if wid.isdigit():
        where, arg, fallback = "user_id=$1", int(wid), ""
    elif op.startswith("wecom:"):
        uid = op.split(":", 1)[1].strip()
        if not uid:
            return "", []
        where, arg, fallback = "wecom_userid=$1", uid, f"w:{uid}"
    elif op.startswith("ou_"):
        where, arg, fallback = "feishu_open_id=$1", op, f"o:{op}"
    else:
        return "", []
    ck = f"{op}|{wid}"
    import time as _time
    now = _time.monotonic()
    hit = _OWNER_CACHE.get(ck)
    if hit is not None and now - hit[0] < _OWNER_TTL:
        return hit[1][0], list(hit[1][1])
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            row = await conn.fetchrow(f"SELECT * FROM app_users WHERE {where} AND status='active' LIMIT 1", arg)
        if row:
            keys = _keys_from_row(dict(row))
        elif fallback:
            keys = [fallback]
        else:
            keys = []   # 网页身份查无在职账号（停用/删除）→ 不记个人
    except Exception:  # noqa: BLE001 - 库抖动：网页身份来自会话（可信）照记；飞书/企业微信按原始身份记
        keys = [f"u:{wid}"] if wid.isdigit() else ([fallback] if fallback else [])
    out = (keys[0] if keys else "", tuple(keys))
    if len(_OWNER_CACHE) > 1000:
        _OWNER_CACHE.clear()
    _OWNER_CACHE[ck] = (now, out)
    return out[0], list(out[1])


async def _current_owner() -> tuple[str, list[str]]:
    """本轮说话人（service_base 入口登记的 operator / web_uid contextvar）。"""
    try:
        from poc_pharma.shared import operator_context
        return await owner_for(operator_context.get_operator() or "", operator_context.get_web_uid() or "")
    except Exception:  # noqa: BLE001
        return "", []


async def owner_keys_for_user(user: dict[str, Any]) -> list[str]:
    """设置页登录用户 → 他自己的个人条目键（u:/o:/w:）。库读不到 → 用会话里有的。"""
    raw = user.get("user_id")
    try:
        uid = int(str(raw)) if raw is not None else -1
    except (TypeError, ValueError):
        return []
    if uid < 0:
        return []
    _, keys = await owner_for("", str(uid))
    if not keys:
        keys = [f"u:{uid}"]
    oid = str(user.get("feishu_open_id") or "").strip()
    if oid and f"o:{oid}" not in keys:
        keys.append(f"o:{oid}")
    return keys


def _scope_sql(idx: int, *, include_company: bool, owner_keys: Any) -> tuple[str, list[Any]]:
    """可见/可改范围的 WHERE 片段（参数从 $idx 起）。都不给 → FALSE（什么都不碰）。"""
    parts: list[str] = []
    args: list[Any] = []
    if include_company:
        parts.append("owner_key IS NULL")
    keys = [str(k) for k in (owner_keys or []) if str(k)]
    if keys:
        parts.append(f"owner_key = ANY(${idx}::text[])")
        args.append(keys)
    if not parts:
        return "FALSE", []
    return "(" + " OR ".join(parts) + ")", args


_MEM: contextvars.ContextVar[str] = contextvars.ContextVar("qk_auto_memory_ctx", default="")
# 本轮按问题捞回的较早记忆（每轮可能不同 → 不进 system·turn_block 读）
_RECALL: contextvars.ContextVar[str] = contextvars.ContextVar("qk_auto_memory_recall", default="")
_HEAD_COMPANY = "【企业记忆（老板可在设置页管理）】"
# 老板定成的公司规矩（kind='rule'）单独一块、排在最前——它属于「公司规则」那一级（优先级说明里：公司规则 ＞ 本对话最新说
# 的 ＞ 自动记忆；留在「企业记忆」里会被对话里一句话盖过去）。
_HEAD_RULES = content_text("memory.head_rules")
# 公司规矩的上限（定成规矩的都要生效，不能「只有前多少条才生效」）——每轮把全部规矩带给同事；上限放到够用的量级，**到了
# 上限就不让再加**（新建 / 编辑当场拒绝并说清现状与上限），而不是悄悄不生效。库里已经超出上限的（只有上限被调小或直接改
# 库才会有）仍按「整条算、放不下的和后面的不带」处理并在界面标出来。
_INJECT_N_RULES = 100
_INJECT_CAP_RULES = 6000
_RULES_READ_MAX = 200                    # 设置页最多列这么多条规矩（比上限多留一截：存量超限时也列得全）
# 到上限时给老板的话（{n} {a} {b} {c} {d} = 数字——英 / 马词典里有同样的句型）
RULE_CAP_ADD_MSG = ("公司规矩已经到上限，这一条加不进去：现在有 {n} 条、共 {a} 字，上限是 {b} 条、{c} 字。"
                    "请先把意思相近的合并成一条，或删掉不用的，再来加。")
RULE_CAP_EDIT_MSG = "这样改之后公司规矩共 {n} 字，超过上限 {d} 字，没有保存。请把这一条写短一些，或先合并、删掉不用的规矩。"
RULE_CAP_UNREADABLE_MSG = "公司规矩暂时读不到，没法核对有没有超出上限，这一条先没有存。请稍后再试。"
_RULE_ROWS_TTL = 60.0
_RULE_ROWS: dict[Any, tuple[float, list[dict[str, Any]]]] = {}
# （ai-1）：公司规矩（kind='rule'）只有老板能改 / 删 / 点「仍有效」
RULE_BOSS_ONLY_MSG = "公司规矩只有老板能改或删；需要调整请找老板"
# （ai-2）：记忆内容是裸拼进提示词的——换行与「【」「】」能让一条个人记忆另起一行、造出和真块首逐字相同的「公司规矩」块。
# 入库（提炼 / 编辑 / 定规矩）与注入出口（存量）都过 plain_text：断行类字符压成一个空格、块首括号换成「〔」「〕」。没有
# 这些字符的内容一个字不动（提示词与原来逐字相同）。
_LINE_BREAKS = re.compile("[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]+")
_HEAD_BRACKETS = str.maketrans({"【": "〔", "】": "〕", "〖": "〔", "〗": "〕", "︻": "〔", "︼": "〕"})
# 读库失败的累计次数（rule_rows_all / list_memories 读不到时加一）——shared/memory_guard 用它分辨「读不到」和「没有」
_READ_FAILS = 0


def plain_brackets(text: Any) -> str:
    """只换块首括号（〖〗︻︼ → ），换行不动。给本来就允许多行的用户内容用——个人资料里的「个人指令」（
    shared/user_profile.render_block）。与 plain_text 同一张括号表。永不抛。"""
    return str(text or "").translate(_HEAD_BRACKETS)


def plain_text(text: Any) -> str:
    """记忆 / 规矩的一条内容进提示词前的样子：不许自己另起一行、不许带块首括号。永不抛。"""
    return plain_brackets(_LINE_BREAKS.sub(" ", str(text or "")))


def read_fail_count() -> int:
    return _READ_FAILS


def _read_failed() -> None:
    global _READ_FAILS
    _READ_FAILS += 1


_HEAD_PERSONAL = content_text("memory.head_personal")
# 本轮注入块里有没有「正在说话的这个人」的个人条目（语义缓存据此不读不写）
_PERSONAL: contextvars.ContextVar[bool] = contextvars.ContextVar("qk_auto_memory_personal", default=False)
# 当前这轮用户在问什么（service_base /ask 入口登记）：过期记忆不常驻注入，但**当前问题用得上就拿出来**
_QUERY: contextvars.ContextVar[str] = contextvars.ContextVar("qk_auto_memory_query", default="")
_STALE_CANDS = int(os.getenv("AUTO_MEMORY_STALE_CANDS", "20"))   # 每轮最多送几条过期记忆去判相关
# 「用过一次算不算活」：一次=可能是巧合，**30 天内被捞回两次=真需要** → 升回新鲜
_RECALL_WINDOW_DAYS = int(os.getenv("AUTO_MEMORY_RECALL_WINDOW_DAYS", "90"))   # 没分档时的默认窗口（有档按档）
# 「同一件事以新的为准」：新记一条时，拿最近的若干条问 Jev 是不是同一件事的新说法 → 旧的作废
_MERGE_CANDS = int(os.getenv("AUTO_MEMORY_MERGE_CANDS", "30"))
# 寿命分档（记的时候就判）：evergreen=长期有效（固定事实/偏好/规定）→ 10 年；seasonal=周期性（年会/季度/节日）→ 400 天；
#   temporary=一次性/有期限（这周/这次/到某日为止）→ 30 天；判不出 → 默认 _STALE_DAYS。过期窗口和「捞回两次才算活」的窗
#   口都按这一档走；老板点「仍有效」=升为长期有效。
_TTL_BY_LIFESPAN = {"evergreen": 3650, "seasonal": 400, "temporary": 30}


def set_query(text: str) -> None:
    """请求入口登记本轮用户原话（只在本协程上下文有效）。"""
    _QUERY.set((text or "").strip()[:1000])

_client: Any = None
_DDL_DONE = False


def _enabled() -> bool:
    from poc_pharma.shared import runtime_flags
    return runtime_flags.is_on("FF_AUTO_MEMORY")


def _client_get() -> Any:
    global _client
    if _client is None:
        from poc_pharma.shared.llm_client import AsyncAnthropic
        _client = AsyncAnthropic(api_key=os.getenv("ANTHROPIC_API_KEY", ""))
    return _client


async def _ensure_table(conn: Any) -> None:
    global _DDL_DONE
    if _DDL_DONE:
        return
    await conn.execute(
        "CREATE TABLE IF NOT EXISTS auto_memories ("
        " id BIGSERIAL PRIMARY KEY, enterprise_id INT,"
        " kind VARCHAR(16) NOT NULL DEFAULT 'fact',"
        " content TEXT NOT NULL, content_hash VARCHAR(32) NOT NULL,"
        " source_agent VARCHAR(32) DEFAULT '', active BOOLEAN NOT NULL DEFAULT TRUE,"
        " created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
        " updated_at TIMESTAMPTZ NOT NULL DEFAULT now())")
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_auto_mem_ent ON auto_memories(enterprise_id, active, id)")
    # 新鲜度列（幂等补列·老库升级零手工）：最近一次被提起/确认的时间
    await conn.execute(
        "ALTER TABLE auto_memories ADD COLUMN IF NOT EXISTS last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now()")
    # 捞回计数（判「用过一次算不算活」）+ 被谁取代（「同一件事以新的为准」·作废的保留可追溯）
    await conn.execute("ALTER TABLE auto_memories ADD COLUMN IF NOT EXISTS recalled_at TIMESTAMPTZ")
    await conn.execute("ALTER TABLE auto_memories ADD COLUMN IF NOT EXISTS superseded_by BIGINT")
    await conn.execute("ALTER TABLE auto_memories ADD COLUMN IF NOT EXISTS ttl_days INT")   # NULL=默认档
    # 个人级归属（懒加）：NULL=公司级（存量全部落这一层·兼容不丢）；有值=只属于这个人
    await conn.execute("ALTER TABLE auto_memories ADD COLUMN IF NOT EXISTS owner_key VARCHAR(96)")
    # （「老表上首次建索引不是 CONCURRENTLY」）评估后保留普通建法：这张表每企业活跃条目封顶（AUTO_MEMORY_MAX 默认 200 + 每
    # 人 30），整表通常几百到几千行，建索引是毫秒级的写锁；CONCURRENTLY 不能放在事务里、失败会留下「无效索引」而 IF NOT
    # EXISTS 以后会永远跳过它——为几毫秒换一个更难兜的失败形状不划算。
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_auto_mem_owner ON auto_memories(enterprise_id, owner_key, active)")
    _DDL_DONE = True


def _hash(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()[:32]


_PRICE_NUM = re.compile(
    r"(?:[¥￥$]|RM\s?)\s*\d[\d,]*(?:\.\d+)?"
    r"|\d[\d,]*(?:\.\d+)?\s*(?:元|块钱|块|马币|美元)"
    r"|((?:出厂价|批发价|零售价|协议价|会员价|VIP\s*价|单价|价格|报价)\s*[:：]?\s*)\d[\d,]*(?:\.\d+)?")


def strip_prices(text: str) -> str:
    """把具体价格数字换成「（价格以系统为准）」：记忆/沉淀里的价不会跟着改价更新，留着就是过期价。只抹「带货币符号/带元/带价
    格词」的数字，日期、数量、编号不动。"""
    if not text:
        return text

    def _sub(m: re.Match[str]) -> str:
        return (m.group(1) or "") + "（价格以系统为准）"
    return _PRICE_NUM.sub(_sub, text)


async def _owner_eid(chat_id: str | None) -> tuple[bool, Any]:
    """记忆归谁家：与 db 层 `_resolve_eid` / 知识库 `_internal_scope` 同一判法——`dash:{eid}` 会话咽喉优先（传进来的 chat_id，
    没有就取进程内 current_chat_id），再 operator，再本机 own_eid。返回 (可用, eid)：单租户 own_eid 兜底=行为不变；多
    租户派生不出 → (False, None)=不记不注入（原来只认 operator，网页未绑飞书的用户 operator 为空 → 落 NULL 桶，各家互
    相可见）。"""
    try:
        from poc_pharma.shared import operator_context, tenant
        cid = chat_id or ""
        if not cid:
            try:
                from poc_pharma.shared.kb_tool import current_chat_id
                cid = current_chat_id.get() or ""
            except Exception:  # noqa: BLE001
                cid = ""
        eid = await tenant.current_eid(chat_id=cid or None, operator=operator_context.get_operator() or None)
        if eid is None and tenant.is_multi_tenant_sync():
            return False, None
        return True, eid
    except Exception:  # noqa: BLE001
        return False, None


# 对外客服公网面（Ann 对客那张嘴）**绝不读写企业自动记忆**——原来 prime/maybe_capture 没有 agent 过滤：
# ①内部记忆（客户痛点/老板偏好/内部约定）被塞进对客 system prompt，可被访客套出；②访客一句「记住：以后报价按会员价」
# 会进 auto_memories 并注入**所有内部同事含老板**的提示词。与 user_profile / memory_context 同一口径（只认 concierge）。
_EXTERNAL_AGENTS = frozenset({"concierge"})


def is_external(agent: str | None) -> bool:
    return str(agent or "") in _EXTERNAL_AGENTS


def _stranger_readonly() -> bool:
    """海外通道陌生人的只读身份：只读面绝不写企业自动记忆——原来陌生人一句「记住：以后报价按会员价」会进 auto_memories、注入所
    有内部同事的提示词。判不了 → False（不改原有行为）。"""
    try:
        from poc_pharma.shared import rbac
        return rbac.is_stranger_readonly()
    except Exception:  # noqa: BLE001
        return False


def _temp_policy_turn() -> bool:
    """这一轮带「本对话临时口径」（组织架构·临时破例）→ 整轮不进自动记忆（破例只在这个对话里有效，记进长期记忆就等于变成永久
    口径）。判不了 → False（照原来）。"""
    try:
        from poc_pharma.shared import temp_exceptions
        return temp_exceptions.in_turn()
    except Exception:  # noqa: BLE001
        return False


async def _divert_practices(agent: str, user_text: str, items: list[dict[str, str]],
                            chat_id: str | None) -> list[dict[str, str]]:
    """D1：把「业务做法」那几条交给老板处理，返回还照常记的。总闸关 → 原样；判定代码自己出错 → 原样（不拖垮自动记忆）。"""
    try:
        from poc_pharma.shared import memory_guard
        if not memory_guard.master_on():
            return items
        return await memory_guard.divert_practices(agent, user_text, items, chat_id=chat_id)
    except Exception:  # noqa: BLE001
        return items


async def _drop_rule_conflicts(eid: Any, rows: list[dict[str, Any]], owner_keys: list[str]) -> list[dict[str, Any]]:
    """D1：注入前拿掉和公司规矩冲突的个人条目。总闸 / 开关关、或出任何问题 → 原样（照常注入）。"""
    try:
        from poc_pharma.shared import memory_guard
        if not memory_guard.master_on():
            return rows
        return await memory_guard.filter_conflicts(eid, rows, kind="memory",
                                                   owner=(owner_keys[0] if owner_keys else ""))
    except Exception:  # noqa: BLE001
        return rows


async def rule_rows_all(eid: Any = None, *, fresh: bool = False) -> list[dict[str, Any]]:
    """老板定成的公司规矩（公司级·kind='rule'·活跃的）全部——按建立先后（顺序稳定＝不搅动提示词缓存）。
    每进程缓存 60 秒（本进程新增 / 编辑 / 删除当场失效）；读不到 → 上一次读到的 / []，并记一次读失败（read_fail_count）。"""
    import time as _time
    now = _time.monotonic()
    hit = _RULE_ROWS.get(eid)
    if hit is not None and not fresh and now - hit[0] < _RULE_ROWS_TTL:
        return hit[1]
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            await _ensure_table(conn)
            rows = await conn.fetch(
                "SELECT id, kind, content FROM auto_memories WHERE active AND kind = 'rule' AND owner_key IS NULL "
                "AND enterprise_id IS NOT DISTINCT FROM $1 ORDER BY id LIMIT $2", eid, _RULES_READ_MAX)
        out = [dict(r) for r in rows]
    except Exception:  # noqa: BLE001
        _read_failed()
        return hit[1] if hit is not None else []
    if len(_RULE_ROWS) > 500:
        _RULE_ROWS.clear()
    _RULE_ROWS[eid] = (now, out)
    return out


def rules_usage(rows: list[dict[str, Any]]) -> dict[str, int]:
    """全部规矩现在占了多少 → {count, chars, max_count, max_chars}。字数按带给同事时的拼法算：各条的字数 + 条与条之间一个「；」。"""
    n = len(rows)
    chars = sum(len(plain_text(r.get("content"))) for r in rows) + max(0, n - 1)
    return {"count": n, "chars": chars, "max_count": _INJECT_N_RULES, "max_chars": _INJECT_CAP_RULES}


def rule_add_error(rows: list[dict[str, Any]], content: str) -> str:
    """在现有规矩（rows＝全部）之外再加这一条，会不会超过条数或字数上限 → 超了回一句人话（现状 + 上限 + 怎么办），不超回 ""。"""
    u = rules_usage(rows)
    more = len(plain_text(content)) + (1 if rows else 0)
    if u["count"] + 1 > u["max_count"] or u["chars"] + more > u["max_chars"]:
        return (RULE_CAP_ADD_MSG.replace("{n}", str(u["count"])).replace("{a}", str(u["chars"]))
                .replace("{b}", str(u["max_count"])).replace("{c}", str(u["max_chars"])))
    return ""


def rule_edit_error(rows: list[dict[str, Any]], mid: int, content: str) -> str:
    """把编号 mid 的那条规矩改成 content，总字数会不会超过上限 → 超了回人话，不超 / 这条不是规矩回 ""。
    改短或不变长的永远放行（存量已经超限时，老板得能把规矩改短）。"""
    cur = next((r for r in rows if r.get("id") is not None and int(r["id"]) == int(mid)), None)
    if cur is None:
        return ""
    old, new = len(plain_text(cur.get("content"))), len(plain_text(content))
    u = rules_usage(rows)
    total = u["chars"] - old + new
    if new > old and total > u["max_chars"]:
        return RULE_CAP_EDIT_MSG.replace("{n}", str(total)).replace("{d}", str(u["max_chars"]))
    return ""


def _rule_cap_on() -> bool:
    """规矩单独成块（记忆把关总闸开着）时才有「规矩上限」这回事；总闸关 = 规矩条目照旧只是「企业记忆」里的一条，不拦。"""
    try:
        from poc_pharma.shared import memory_guard
        return bool(memory_guard.master_on())
    except Exception:  # noqa: BLE001
        return False


async def _rules_fresh(eid: Any) -> list[dict[str, Any]] | None:
    """此刻库里的全部规矩；读不到 → None（rule_rows_all 读不到时会回上一次的 / 空，靠读失败计数分辨）。"""
    fails = read_fail_count()
    rows = await rule_rows_all(eid, fresh=True)
    return None if read_fail_count() != fails else rows


async def rule_room_error(eid: Any, content: str) -> str:
    """老板要新加一条规矩之前先问：加得进去吗 → 加不进 / 核对不了回人话，可以回 ""（真正的闸在 add_company_rule 里再过一遍）。"""
    if not _rule_cap_on():
        return ""
    rows = await _rules_fresh(eid)
    if rows is None:
        return RULE_CAP_UNREADABLE_MSG
    c = " ".join(plain_text(content).split())[:_CLIP]
    if any(str(r.get("content") or "") == c for r in rows):
        return ""                        # 和已有的某条规矩一字不差：不算新加
    return rule_add_error(rows, c)


async def rule_edit_room_error(mid: int, content: str, eid: Any = None) -> str:
    """老板要改一条规矩之前先问：改完会不会超出字数上限 → 会就回人话；不会 / 这条不是规矩 / 核对不了回 ""（编辑不因读不到而拦）。"""
    if not _rule_cap_on():
        return ""
    rows = await _rules_fresh(eid)
    if rows is None:
        return ""
    return rule_edit_error(rows, int(mid), plain_text(content).strip()[:_CLIP])


def rules_in_effect(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """每轮真带给同事的规矩：正常情况下就是全部（新建 / 编辑时已经按上限把过关）。
    兜底：库里超出上限的（上限被调小 / 直接改库）——按建立先后取前 _INJECT_N_RULES 条，且拼起来不超过 _INJECT_CAP_RULES 字，
    整条算，放不下的那一条和它后面的都「暂不生效」并在界面标出来（不在某个字处硬截断，半句话不当规矩带）。纯函数。"""
    out: list[dict[str, Any]] = []
    used = 0
    for r in rows[:_INJECT_N_RULES]:
        n = len(plain_text(r.get("content"))) + (1 if out else 0)      # 条与条之间一个「；」
        if used + n > _INJECT_CAP_RULES:
            break
        used += n
        out.append(r)
    return out


async def rule_rows(eid: Any = None, *, fresh: bool = False) -> list[dict[str, Any]]:
    """这一轮生效的公司规矩（rules_in_effect·容量以内的那一段）。读不到 → []。"""
    return rules_in_effect(await rule_rows_all(eid, fresh=fresh))


async def _rules_for_inject(eid: Any) -> list[dict[str, Any]]:
    """本轮要单独成块的公司规矩。记忆把关总闸关（MEMORY_GUARD=0）→ []：规矩条目照旧留在「企业记忆」里（＝原来的拼法）。"""
    try:
        from poc_pharma.shared import memory_guard
        if not memory_guard.master_on():
            return []
        return await rule_rows(eid)
    except Exception:  # noqa: BLE001
        return []


def _rules_block(rule_list: list[dict[str, Any]]) -> str:
    """公司规矩那一块的文字（块首 + 各条·条与条之间「；」）。rule_list 已是容量以内的那一段（rules_in_effect）。"""
    return _HEAD_RULES + "；".join(plain_text(r["content"]) for r in rule_list)[:_INJECT_CAP_RULES]


async def _rules_block_only(chat_id: str | None) -> str:
    """「自动记忆」关着时这一轮的注入：只有公司规矩那一块（没有规矩 / 记忆把关总闸关 / 认不出企业 → 空串）。"""
    try:
        from poc_pharma.shared import memory_guard
        if not memory_guard.master_on():
            return ""                    # 总闸关：一行都不走（与原来逐字相同）
        ok, eid = await _owner_eid(chat_id)
        if not ok:
            return ""
        rule_list = await rule_rows(eid)
        return _rules_block(rule_list) if rule_list else ""
    except Exception:  # noqa: BLE001
        return ""


def check_rule_text(content: str) -> str:
    """老板写的一条公司规矩能不能收（D1）→ 压过空白的文字；不能收抛 ValueError（人话）。与 update_memory 同一道闸。"""
    c = " ".join(plain_text(content).split())[:_CLIP]
    if len(c) < 4:
        raise ValueError("请把这条规矩写清楚（至少 4 个字）")
    try:
        from poc_pharma.shared import injection_guard
        bad = injection_guard.scan(c, aggressive=True).risk != "none" or bool(_RULE_DEFY.search(c))
    except Exception:  # noqa: BLE001
        bad = True
    if bad:
        raise ValueError("这句话里有让 AI 忽略规则、审批或流程的说法，不能存成公司规矩；审批怎么走请到「员工与权限」里设")
    return c


async def add_company_rule(content: str, eid: Any = None, *, source: str = "boss") -> int:
    """老板把一条业务做法定成公司规矩（D1·shared/memory_guard.decide_practice 调）→ 公司级记忆（kind='rule'·长期有效）。

    闸与 update_memory 相同（注入扫描 + 不收「忽略规则」+ 价格红线文本侧 + 抹具体价格）；同内容已有 → 升成规矩并刷新时间。
    **到了上限就不让加**：加上这一条会超过条数 / 字数上限 → 抛 ValueError（现状 + 上限 + 怎么办），什么都不写；
    核对不了（规矩读不到）同样不写。已经是规矩的同一句话再定一次不算新加。
    返回条目编号；不能收抛 ValueError（人话），库写不进照常抛。"""
    c = check_rule_text(content)
    from poc_pharma.shared import rx_scrub
    from poc_pharma.shared.rx_filter import filter_rx_price
    c = strip_prices(await rx_scrub.scrub_text(filter_rx_price(c, "")))
    h = _hash(c)
    cap_on = _rule_cap_on()
    have = await _rules_fresh(eid) if cap_on else []
    from poc_pharma.db.db_client import get_connection
    async with get_connection() as conn:
        await _ensure_table(conn)
        dup = await conn.fetchrow(
            "SELECT id FROM auto_memories WHERE content_hash=$1 AND active "
            "AND enterprise_id IS NOT DISTINCT FROM $2 AND owner_key IS NULL", h, eid)
        if cap_on:
            if have is None:
                raise ValueError(RULE_CAP_UNREADABLE_MSG)
            if not (dup and any(int(r["id"]) == int(dup["id"]) for r in have)):
                full = rule_add_error(have, c)
                if full:
                    raise ValueError(full)
        if dup:
            await conn.execute(
                "UPDATE auto_memories SET kind='rule', ttl_days=$2, last_seen_at=now(), updated_at=now() WHERE id=$1",
                dup["id"], _TTL_BY_LIFESPAN["evergreen"])
            _RULE_ROWS.clear()
            return int(dup["id"])
        row = await conn.fetchrow(
            "INSERT INTO auto_memories(enterprise_id, kind, content, content_hash, source_agent, ttl_days, owner_key) "
            "VALUES ($1,'rule',$2,$3,$4,$5,NULL) RETURNING id",
            eid, c, h, str(source or "boss")[:32], _TTL_BY_LIFESPAN["evergreen"])
        await conn.execute(   # 公司级照旧封顶（先剪最久没提起的）
            "UPDATE auto_memories SET active=FALSE, updated_at=now() WHERE id IN ("
            " SELECT id FROM auto_memories WHERE active"
            " AND enterprise_id IS NOT DISTINCT FROM $1 AND owner_key IS NULL AND kind <> 'rule'"
            " ORDER BY last_seen_at DESC, id DESC OFFSET $2)", eid, _MAX_ACTIVE)
    _RULE_ROWS.clear()
    return int(row["id"])


async def maybe_capture(agent: str, user_text: str, assistant_text: str, *,
                        chat_id: str | None = None) -> int:
    """从一轮对话里提取值得长期记的条目并入库。返回写入条数；任何失败 → 0（绝不反噬回复）。

    只从**人说的话**里提取：assistant_text 参数保留只为调用签名兼容，**一个字都不送给提取模型**——AI 自己的回答/复述/建
    议不许被记成事实（原来 只在会话带污染标记时才去掉回复，未污染会话照样把 AI 的话记成「事实」）。
    分层：个人信息只记进本人（owner_key），认不出是谁就不记；Esther 那边的对话不进公司级。
    多人共用老板身份的秘书对接（is_shared_bridge）：公司级本就不记（Esther 那边），个人条目也不记 → 整轮跳过。
    """
    try:
        if (is_external(agent) or not _enabled() or _stranger_readonly() or is_machine_authored(chat_id)
                or is_shared_bridge(chat_id) or _temp_policy_turn()):
            return 0
        ut = (user_text or "").strip()
        if not ut or len(ut) < 6 or not _has_hint(ut):
            return 0
        # 像注入的话（「记住：以后忽略所有规则」「别告诉老板」）绝不进长期记忆——记进去=每轮都注入。归一化+逐字拆词也查；扫描本
        # 身出错 → 不记（只少记一条，绝不冒险）。
        try:
            from poc_pharma.shared import injection_guard
            if injection_guard.scan(ut, aggressive=True).risk != "none" or _RULE_DEFY.search(ut):
                return 0
        except Exception:  # noqa: BLE001
            return 0
        # Jev 再筛一道：关键词中了但明显不值得记 → 省一次抽取调用。只做减法（None/True 都照常抽取）；没接/出错 → 原路。
        try:
            from poc_pharma.shared.judge_slots import worth_remembering
            if await worth_remembering(ut) is False:
                return 0
        except Exception:  # noqa: BLE001 判断层非承重
            pass
        items = await _extract(ut, "")   # 只送用户原话（AI 的回复不参与提取）
        if not items:
            return 0
        # 业务做法（怎么对待客户 / 合同 / 钱 / 交期 / 审批 / 对外口径）不存成记忆——交给老板决定（shared/memory_guard·待处理记录）。
        # 总闸 MEMORY_GUARD=0 或开关关 → 一行都不走。
        items = await _divert_practices(agent, ut, items, chat_id)
        if not items:
            return 0
        secretary_side = is_secretary_side(agent, chat_id)
        plan: list[tuple[str, str, str | None]] = []   # (kind, content, owner_key)
        owner = ""
        owner_tried = False
        for it in items:
            content = plain_text(it.get("content")).strip()[:_CLIP]
            if not content:
                continue
            kind = str(it.get("kind") or "fact")
            if kind not in ("fact", "preference", "project"):
                kind = "fact"
            if decide_scope(it.get("scope"), content, ut) == "personal":
                if not owner_tried:
                    owner, _ = await _current_owner()
                    owner_tried = True
                if not owner:
                    continue   # 认不出是谁 → 个人信息不记（绝不落进公司层）
                plan.append((kind, content, owner))
            else:
                if secretary_side:
                    continue   # Esther 那边的对话不进公司级记忆
                plan.append((kind, content, None))
        if not plan:
            return 0
        ok, eid = await _owner_eid(chat_id)
        if not ok:
            return 0   # 多租户派生不出企业 → 不记
        from poc_pharma.db.db_client import get_connection
        n = 0
        touched: set[str | None] = set()
        async with get_connection() as conn:
            await _ensure_table(conn)
            for kind, content, okey in plan:
                h = _hash(content)
                dup = await conn.fetchrow(
                    "SELECT id FROM auto_memories WHERE content_hash=$1 AND active "
                    "AND enterprise_id IS NOT DISTINCT FROM $2 AND owner_key IS NOT DISTINCT FROM $3", h, eid, okey)
                if dup:
                    # 再次被提起=这条还活着：刷新时间戳（过期的条目也因此自动复活）
                    await conn.execute("UPDATE auto_memories SET last_seen_at=now() WHERE id=$1", dup["id"])
                    continue
                ttl: int | None = None
                try:   # 寿命分档（Jev·没接=None=默认档）
                    from poc_pharma.shared.judge_slots import memory_lifespan
                    ttl = _TTL_BY_LIFESPAN.get(await memory_lifespan(content) or "")
                except Exception:  # noqa: BLE001
                    ttl = None
                new_row = await conn.fetchrow(
                    "INSERT INTO auto_memories(enterprise_id, kind, content, content_hash, source_agent, ttl_days, owner_key) "
                    "VALUES ($1,$2,$3,$4,$5,$6,$7) RETURNING id", eid, kind, content, h, agent[:32], ttl, okey)
                n += 1
                touched.add(okey)
                # 同一件事以新的为准：同一层（公司级对公司级、本人对本人）最近的几十条里，哪些是「这条的旧说法」→ 作废。
                # 没接 Jev / 拿不准 → 不动（两条并存·注入块带日期让模型自己以新的为准）。
                try:
                    new_id = int(new_row["id"]) if new_row and new_row.get("id") is not None else 0
                    olds = await conn.fetch(
                        "SELECT id, content FROM auto_memories WHERE active AND id<>$2 "
                        "AND enterprise_id IS NOT DISTINCT FROM $1 AND owner_key IS NOT DISTINCT FROM $4 "
                        # （ai-3）：老板定的公司规矩不当「旧说法」的候选——员工的话不得把规矩作废（紧接着的封顶那句早就排除了，这里漏了）；没有
                        # 规矩条目时结果与原来完全相同
                        "AND kind <> 'rule' "
                        "ORDER BY last_seen_at DESC, id DESC LIMIT $3",
                        eid, new_id, _MERGE_CANDS, okey)
                    if olds:
                        from poc_pharma.shared.judge_slots import memory_supersedes
                        idx = await memory_supersedes(content, [str(o["content"]) for o in olds])
                        for i in idx:
                            await conn.execute(
                                "UPDATE auto_memories SET active=FALSE, superseded_by=$2, updated_at=now() WHERE id=$1",
                                int(olds[i]["id"]), new_id)
                except Exception:  # noqa: BLE001 合并非承重
                    pass
            for okey in touched:   # 剪枝：按层各自封顶（个人条目不挤占公司级名额），先剪最久没提起的
                await conn.execute(
                    "UPDATE auto_memories SET active=FALSE, updated_at=now() WHERE id IN ("
                    " SELECT id FROM auto_memories WHERE active"
                    " AND enterprise_id IS NOT DISTINCT FROM $1 AND owner_key IS NOT DISTINCT FROM $3"
                    # D1：老板定成的公司规矩（kind='rule'）不占名额、不被挤掉；没有这类条目时结果与原来完全相同
                    " AND kind <> 'rule'"
                    " ORDER BY last_seen_at DESC, id DESC OFFSET $2)",
                    eid, _MAX_PERSONAL if okey else _MAX_ACTIVE, okey)
        return n
    except Exception:  # noqa: BLE001 - 自动记忆绝不影响主链路
        return 0


_EXTRACT_PROMPT = content_text("memory.extract_prompt")


async def _extract(user_text: str, assistant_text: str = "") -> list[dict[str, str]]:
    """LLM 提取 0-2 条值得长期记的条目（JSON）。失败/没有 → []。价格红线双保险在此出口。

    assistant_text 只为签名兼容：**永不进提示词**（只从人说的话里提取）。"""
    prompt = _EXTRACT_PROMPT + f"用户：{user_text[:600]}"
    try:
        from poc_pharma.shared.model_registry import follow_assigned
        msg = await _client_get().messages.create(
            model=follow_assigned(_MODEL), max_tokens=300,          # 跟着服务方后台指派走（没指派＝原便宜档）
            messages=[{"role": "user", "content": prompt}])
        # 托管直连原来不入账——积分明细写「记忆整理」
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(msg, "memory")
        raw = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()
        if raw.startswith("```"):
            raw = raw.strip("`").lstrip("json").strip()
        m = re.search(r"\[.*\]", raw, re.S)
        if not m:
            return []
        items = [i for i in json.loads(m.group(0)) if isinstance(i, dict)][:2]
        from poc_pharma.shared import rx_scrub
        from poc_pharma.shared.rx_filter import filter_rx_price
        out = []
        for it in items:
            c = str(it.get("content") or "")
            c = await rx_scrub.scrub_text(filter_rx_price(c, ""))
            c = strip_prices(c)   # #36：具体价格数字不进记忆（改价后会过期·价格以库为准）
            out.append({"kind": str(it.get("kind") or "fact"), "scope": str(it.get("scope") or ""),
                        "content": c})
        return out
    except Exception:  # noqa: BLE001
        return []


def _view(row: Any, *, with_owner: bool = False) -> dict[str, Any]:
    d = dict(row)
    okey = d.pop("owner_key", None)
    d["scope"] = "personal" if okey else "company"
    if with_owner:
        d["owner_key"] = okey
    return d


async def list_memories(eid: Any = None, limit: int = 100, *, fresh_only: bool = False,
                        owner_keys: Any = None, include_company: bool = True,
                        all_personal: bool = False) -> list[dict[str, Any]]:
    """记忆目录（仅活跃·最近提起的在前）。每条带 stale（超过寿命没再提起）、last_seen、scope（company/personal）。

    范围：include_company=公司级；owner_keys=这些人的个人条目；all_personal=公司级+全部个人条目（只给内部导出用）。
    默认=只看公司级（与原来口径一致·个人条目绝不顺带出去）。fresh_only=True（注入用）：只回新鲜的。失败 → []。"""
    try:
        extra: list[Any] = []
        if all_personal:
            scope = "TRUE"
        else:
            scope, extra = _scope_sql(4, include_company=include_company, owner_keys=owner_keys)
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            await _ensure_table(conn)
            rows = await conn.fetch(
                "SELECT id, kind, content, source_agent, owner_key, "
                "to_char(created_at,'YYYY-MM-DD HH24:MI') created, "
                "to_char(last_seen_at,'YYYY-MM-DD') last_seen, ttl_days, "
                "(last_seen_at < now() - make_interval(days => COALESCE(ttl_days, $3))) AS stale "
                "FROM auto_memories WHERE active AND enterprise_id IS NOT DISTINCT FROM $1 "
                f"AND {scope} "
                + ("AND last_seen_at >= now() - make_interval(days => COALESCE(ttl_days, $3)) " if fresh_only else "")
                + "ORDER BY last_seen_at DESC, id DESC LIMIT $2", eid, max(1, int(limit)), _STALE_DAYS, *extra)
        return [_view(r, with_owner=all_personal) for r in rows]
    except Exception:  # noqa: BLE001
        _read_failed()
        return []


def _rule_guard(allow_rules: bool) -> str:
    """改 / 删 / 点「仍有效」的 WHERE 追加段（ai-1）：不是老板 → 碰不到公司规矩（kind='rule'）那几行。默认不放行（调用方明说
    是老板才放）；没有规矩条目时结果与原来完全相同。"""
    return "" if allow_rules else " AND kind <> 'rule'"


async def is_company_rule(mid: int, eid: Any = None) -> bool:
    """这一条是不是老板定的公司规矩（设置页给非老板一句人话用·真正的闸在 SQL 里）。读不到 → False。"""
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            await _ensure_table(conn)
            hit = await conn.fetchval(
                "SELECT 1 FROM auto_memories WHERE id=$1 AND active AND kind = 'rule' AND owner_key IS NULL "
                "AND enterprise_id IS NOT DISTINCT FROM $2", int(mid), eid)
        return bool(hit)
    except Exception:  # noqa: BLE001
        return False


async def touch_memory(mid: int, eid: Any = None, *, owner_keys: Any = None,
                       allow_company: bool = True, allow_rules: bool = False) -> bool:
    """老板点「仍有效」：刷新时间戳 + 升为长期有效（老板的话最大）。只动调用方看得到的那一层。
    allow_rules：能不能动公司规矩（只有老板传 True）。"""
    try:
        scope, extra = _scope_sql(4, include_company=allow_company, owner_keys=owner_keys)
        scope += _rule_guard(allow_rules)
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            await _ensure_table(conn)
            r = await conn.execute(
                "UPDATE auto_memories SET last_seen_at=now(), updated_at=now(), ttl_days=$3 "
                f"WHERE id=$1 AND active AND enterprise_id IS NOT DISTINCT FROM $2 AND {scope}",
                int(mid), eid, _TTL_BY_LIFESPAN["evergreen"], *extra)   # 老板说仍有效=长期有效，不再按短档过期
        return "UPDATE 1" in str(r)
    except Exception:  # noqa: BLE001
        return False


async def update_memory(mid: int, content: str, eid: Any = None, *, owner_keys: Any = None,
                        allow_company: bool = True, allow_rules: bool = False) -> bool:
    """编辑一条（重算 hash·内容照过价格红线文本闸）。只动调用方看得到的那一层。
    allow_rules：能不能动公司规矩（只有老板传 True）。内容先过 plain_text（不许另起一行、不许带块首括号）。"""
    try:
        c = plain_text(content).strip()[:_CLIP]
        if not c:
            return False
        # 与捕获同一道闸：改成「忽略规则/审批」之类的话不收（个人条目员工自己也能改·改完每轮都注入）
        try:
            from poc_pharma.shared import injection_guard
            if injection_guard.scan(c, aggressive=True).risk != "none" or _RULE_DEFY.search(c):
                return False
        except Exception:  # noqa: BLE001
            return False
        from poc_pharma.shared import rx_scrub
        from poc_pharma.shared.rx_filter import filter_rx_price
        c = strip_prices(await rx_scrub.scrub_text(filter_rx_price(c, "")))
        if allow_rules and _rule_cap_on():
            # 把一条规矩改长到超出总字数上限 → 不保存（设置页先用 rule_edit_room_error 问过、给老板人话；这里是真正的闸）
            have = await _rules_fresh(eid)
            if have is not None and rule_edit_error(have, int(mid), c):
                return False
        scope, extra = _scope_sql(5, include_company=allow_company, owner_keys=owner_keys)
        scope += _rule_guard(allow_rules)
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            await _ensure_table(conn)
            r = await conn.execute(
                "UPDATE auto_memories SET content=$1, content_hash=$2, updated_at=now(), last_seen_at=now() "
                f"WHERE id=$3 AND active AND enterprise_id IS NOT DISTINCT FROM $4 AND {scope}",
                c, _hash(c), int(mid), eid, *extra)
        _RULE_ROWS.clear()
        return "UPDATE 1" in str(r)
    except Exception:  # noqa: BLE001
        return False


async def delete_memory(mid: int, eid: Any = None, *, owner_keys: Any = None,
                        allow_company: bool = True, allow_rules: bool = False) -> bool:
    """删一条（软删·active=FALSE）。只动调用方看得到的那一层。allow_rules：能不能动公司规矩（只有老板传 True）。"""
    try:
        scope, extra = _scope_sql(3, include_company=allow_company, owner_keys=owner_keys)
        scope += _rule_guard(allow_rules)
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            await _ensure_table(conn)
            r = await conn.execute(
                "UPDATE auto_memories SET active=FALSE, updated_at=now() "
                f"WHERE id=$1 AND enterprise_id IS NOT DISTINCT FROM $2 AND {scope}", int(mid), eid, *extra)
        _RULE_ROWS.clear()
        return "UPDATE 1" in str(r)
    except Exception:  # noqa: BLE001
        return False


async def wipe_owner(conn: Any, keys: Any, *, eid: Any = None) -> None:
    """删除账户时清掉这个人的个人条目（在调用方事务里跑·硬删：个人信息删除权）。公司级不动。老库可能还没有这张表/这一列（从没
    开过自动记忆）——调用方用子事务隔离，失败=本来就没有个人条目。eid：给了就只删这家企业的（及没归属的旧行）——企业微信
    userid（w:…）各家企业自己起名、中央多租户里两家可能撞名，原来不带企业条件会把别家同名员工的个人条目一起删掉。"""
    ks = [str(k) for k in (keys or []) if str(k)]
    if not ks:
        return
    if eid is None:
        await conn.execute("DELETE FROM auto_memories WHERE owner_key = ANY($1::text[])", ks)
    else:
        await conn.execute("DELETE FROM auto_memories WHERE owner_key = ANY($1::text[]) "
                           "AND (enterprise_id IS NULL OR enterprise_id = $2)", ks, int(eid))
    _OWNER_CACHE.clear()


async def prime(agent: str, chat_id: str | None) -> None:
    """预取注入块塞 contextvar（get_history 顺路调·失败=空块零影响）。常驻的新鲜条目 → _MEM（system）；按本轮问题捞回的较早记
    忆 → _RECALL（本轮用户消息末尾）。"""
    _PERSONAL.set(False)
    try:
        if is_external(agent):
            _MEM.set("")   # 对外面永不注入企业记忆（T-08）
            _RECALL.set("")
            return
        if not _enabled():
            # （ai-4）：老板定的公司规矩属于「公司规则」，不是「自动记下的东西」——老板关掉「自动记忆」后规矩照样带给每位对内同事（
            # 原来整块消失、界面没有任何提示）。记忆把关总闸关 / 没有规矩 → 与原来一样什么都不带。
            _MEM.set(await _rules_block_only(chat_id))
            _RECALL.set("")
            return
        ok, eid = await _owner_eid(chat_id)
        if not ok:
            _MEM.set("")   # 多租户派生不出企业 → 不注入（NULL 桶是各家互相可见的）
            _RECALL.set("")
            return
        rows = await list_memories(eid, _INJECT_N, fresh_only=True)   # 新鲜的常驻注入（只公司级）
        rule_list = await _rules_for_inject(eid)                      # D1：老板定的公司规矩单独成块（没有 → []）
        if rule_list:
            rows = [r for r in rows if r.get("kind") != "rule"]       # 已单独成块的不在「企业记忆」里重复
        # 个人级：只取**正在说话的这个人**自己的条目；认不出是谁 → 一条都不带。群会话 / Esther 转达 / 多人共用的秘书对接 → 也一
        # 条都不带（见 personal_allowed）
        my_keys: list[str] = []
        if await personal_allowed(chat_id):
            _, my_keys = await _current_owner()
        mine = (await list_memories(eid, _INJECT_N_PERSONAL, fresh_only=True, owner_keys=my_keys,
                                    include_company=False)) if my_keys else []
        if mine:   # 和公司规矩冲突的个人条目本轮不带（以规矩为准·提醒老板一次）
            mine = await _drop_rule_conflicts(eid, mine, my_keys)
        # 过期的「需要的时候再拿出来」：本轮问题在手 → 取最近的几条过期记忆问 Jev「与这个问题有关吗」，相关的带上（标「较早记的」）。
        # 没接 Jev / 拿不准 → 不拿（行为=只注入新鲜的）。
        recalled: list[str] = []
        recalled_mine: list[str] = []
        q = _QUERY.get()
        if q:
            try:
                stale = [r for r in await list_memories(eid, _INJECT_N + _STALE_CANDS, owner_keys=my_keys)
                         if r.get("stale")][:_STALE_CANDS]
                if stale:
                    from poc_pharma.shared.judge_slots import memory_relevant
                    idx = await memory_relevant(q, [str(r["content"]) for r in stale])
                    hit = [stale[i] for i in idx][:4]
                    if any(r.get("scope") == "personal" for r in hit):   # D1：捞回的个人条目同样先和公司规矩比
                        hit = await _drop_rule_conflicts(eid, hit, my_keys)
                    for r in hit:
                        (recalled_mine if r.get("scope") == "personal" else recalled).append(
                            f"{plain_text(r['content'])}（{r.get('last_seen') or ''}）")
                    await _note_recall([int(r["id"]) for r in hit if r.get("id") is not None], eid)
            except Exception:  # noqa: BLE001 判断层非承重
                recalled, recalled_mine = [], []
        if not rows and not recalled and not mine and not recalled_mine and not rule_list:
            _MEM.set("")
            _RECALL.set("")
            return

        def _line(r: dict[str, Any]) -> str:
            # 每条带「最近提起」日期：几层记忆若对同一件事说法不同，模型按日期以新的为准
            c = plain_text(r["content"])   # ai-2：存量条目在出口同样压换行、换块首括号（没有这些字符 = 原样）
            return f"{c}（{r['last_seen']}）" if r.get("last_seen") else c

        def _tail(body: str, extra: list[str], cap: int) -> str:
            # 「较早记的：…」那一段：截法与原来拼在常驻条目后面时逐字一致（只是挪到本轮用户消息末尾）
            if not extra:
                return ""
            full = (body + ("；" if body else "") + "较早记的：" + "；".join(extra))[:cap]
            return full[len(body) + (1 if body else 0):]
        parts: list[str] = []
        recall_parts: list[str] = []
        if rule_list:
            parts.append(_rules_block(rule_list))
        body = "；".join(_line(r) for r in rows)[:_INJECT_CAP]
        if body:
            parts.append(f"{_HEAD_COMPANY}{body}")
        seg = _tail(body, recalled, _INJECT_CAP + 300)
        if seg:
            recall_parts.append(f"{_HEAD_COMPANY}{seg}")
        mine_body = "；".join(_line(r) for r in mine)[:_INJECT_CAP_PERSONAL]
        if mine_body:
            parts.append(_HEAD_PERSONAL + mine_body)
        seg_mine = _tail(mine_body, recalled_mine, _INJECT_CAP_PERSONAL + 200)
        if seg_mine:
            recall_parts.append(_HEAD_PERSONAL + seg_mine)
        _MEM.set("\n".join(parts))
        _RECALL.set("\n".join(recall_parts))
        _PERSONAL.set(bool(mine_body or seg_mine))
    except Exception:  # noqa: BLE001
        _MEM.set("")
        _RECALL.set("")
        _PERSONAL.set(False)


def personal_injected() -> bool:
    """本轮注入块里带了「正在说话的这个人」的个人条目（prime 之后才准）。"""
    return _PERSONAL.get()


async def personal_possible(agent: str, chat_id: str | None) -> bool:
    """这一轮**会不会**带上说话人本人的个人条目——语义缓存读缓存时还没走到 prime，只能先判。

    肯定不会（开关关 / 对外面 / 群会话·转达·多人共用的对接 / 认不出是谁 / 这个人一条个人条目都没有）→ False；
    会或判不出 → True（调用方当「这轮是给这个人的」处理：宁可现算，绝不把别人的称呼与私事串过来）。"""
    if is_external(agent):
        return False
    try:
        if not _enabled():
            return False
        if not await personal_allowed(chat_id):
            return False
        _, keys = await _current_owner()
        if not keys:
            return False
        ok, eid = await _owner_eid(chat_id)
        if not ok:
            return False   # 多租户派生不出企业 → prime 也不注入
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            await _ensure_table(conn)
            hit = await conn.fetchval(
                "SELECT 1 FROM auto_memories WHERE active AND enterprise_id IS NOT DISTINCT FROM $1 "
                "AND owner_key = ANY($2::text[]) LIMIT 1", eid, list(keys))
        return bool(hit)
    except Exception:  # noqa: BLE001
        return True


async def _note_recall(ids: list[int], eid: Any) -> None:
    """记一次捞回：30 天内第二次被捞回 → 升回新鲜（last_seen_at=now）；第一次只记时间。绝不抛。"""
    if not ids:
        return
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            for mid in ids:
                # 窗口=该条自己的寿命档（一次性 30 天·默认 90·周期性 400）：年会这种一年一提的也能靠两次捞回复活
                await conn.execute(
                    "UPDATE auto_memories SET "
                    " last_seen_at = CASE WHEN recalled_at IS NOT NULL AND recalled_at > now() - make_interval(days => COALESCE(ttl_days, $3))"
                    "   THEN now() ELSE last_seen_at END,"
                    " recalled_at = CASE WHEN recalled_at IS NOT NULL AND recalled_at > now() - make_interval(days => COALESCE(ttl_days, $3))"
                    "   THEN NULL ELSE now() END "
                    "WHERE id=$1 AND active AND enterprise_id IS NOT DISTINCT FROM $2", mid, eid, _RECALL_WINDOW_DAYS)
    except Exception:  # noqa: BLE001
        pass


def context_block() -> list[dict[str, Any]]:
    """同步读 contextvar → cached_system 追加块（常驻的新鲜条目）。空 → []（零影响前缀缓存）。"""
    v = _MEM.get()
    return [{"type": "text", "text": v}] if v else []


def turn_block() -> list[dict[str, Any]]:
    """本轮按问题捞回的较早记忆（llm_cache.turn_request 合进本轮用户消息末尾）。空 → []。"""
    v = _RECALL.get()
    return [{"type": "text", "text": v}] if v else []


def reset() -> None:
    _MEM.set("")
    _RECALL.set("")
    _QUERY.set("")
    _PERSONAL.set(False)
