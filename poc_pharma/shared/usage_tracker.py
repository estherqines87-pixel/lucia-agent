"""厂商用量归因（P1 中央监控地基）：把每次 LLM 调用的 token 按 operator 落库。

查询时 JOIN app_users 把 operator(飞书 open_id)→enterprise_id（与 vendor_monitor 同口径），
得到「各企业 Token 消耗 / 调用次数」→ 省钱·花钱排行（中央服务方后台用）。

设计原则（价格红线 / 可靠性正交）：
- **绝不影响主回复**：记录是 fire-and-forget（create_task）+ 全程吞错；失败只是少一条统计，对话照常。
- 只存用量数字（token / 次数），**绝无价格 / 聊天原文**。
- 按 operator 落、**查询时才归企业**：热路径零 DB 解析（不查 app_users）。
- instance_id 为将来「每客户独立实例 → 中央台上报」留位（本地 = INSTANCE_ID env 或 'local'）。
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import os
import re
from collections.abc import Iterator
from typing import Any

from poc_pharma.shared.operator_context import get_operator


def instance_id() -> str:
    """本实例标识（多实例上报时区分来源；默认 local）。"""
    return os.getenv("INSTANCE_ID", "").strip() or "local"


# S2()：后台落库任务必须持强引用（asyncio 对 task 只持弱引用，无引用可能被 GC静默取消——这是钱的账本）。同 main.py
# _BG_TASKS 模式。
_TASKS: set[Any] = set()


def _spawn(coro: Any) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return  # 无运行中 loop（脚本场景）→ 跳过，不留悬挂协程
    t = loop.create_task(coro)
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)


# 巡检测试企业的用量行（operator=synthetic:{企业}）不进任何服务方后台统计（synthetic.USAGE_SQL_EXCLUDE 同值）
_SYN_EXCL = "AND v.operator NOT LIKE 'synthetic:%' "


# 后台任务归户：段落背景 / 资料精读重排 / 简历补打 / 音视频孤儿重排这类没有人发起的后台调用，计费上下文钉成 dash:{企业}
# （为了按企业扣分）——原来用量行 operator 因此记成 dash:{企业}，老板「成本与用量」把它们算成「人主动」。现在后台任务在
# 自己的上下文里打这个标记：**扣分照旧**（仍按 dash 会话的企业扣、金额与企业一分不变），只把用量行 operator 记成 ent:{
# 企业}（与算力行同一个「不是人」前缀），面板按前缀认后台。网页里人点按钮直跑的（过一遍 / 进化 / 深研·_set_billing_ctx
# 的 dash:{企业}:sys）不打标记 = 照旧算人主动。
_BG_BILLING: contextvars.ContextVar[bool] = contextvars.ContextVar("usage_bg_billing", default=False)


def mark_background() -> contextvars.Token[bool]:
    """当前上下文（后台任务自己的）里的模型调用按「后台」归户（只影响人 / 后台统计口径·不影响扣分）。"""
    return _BG_BILLING.set(True)


def unmark_background(tok: contextvars.Token[bool]) -> None:
    with contextlib.suppress(Exception):
        _BG_BILLING.reset(tok)


@contextlib.contextmanager
def background() -> Iterator[None]:
    """with 块里的模型调用按「后台」归户（见 mark_background）。"""
    tok = mark_background()
    try:
        yield
    finally:
        unmark_background(tok)


# 条件触发派活（auto_triggers._dispatch·会话号 dash:{企业}:{人}:sys:trg{规则}）是规则到点自动派给同事的、没有人当场发起；
# 同事进程看不到 main 的 mark_background → 按会话号认后台：用量行记 ent:{企业}，扣分照旧扣这家企业（会话所属企业 = 设规
# 则的人所在企业·auto_triggers._creator 核对过），只是不再按发起人记成「人主动」。
_BG_CHAT_MARK = ":sys:trg"
# 开放接口调用（会话号 dash:{企业}:{账号}:sys:api{钥匙}x{会话}）是企业的外部系统发起的、不是有人在 Lucia 里点——同样按「
# 后台」归户（用量行 ent:{企业}·扣分照旧扣这家企业），积分明细用途写「开放接口」（见 _api_chat / record）。
_API_CHAT_MARK = ":sys:api"


def _cur_chat() -> str:
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        return str(current_chat_id.get() or "")
    except Exception:  # noqa: BLE001
        return ""


def _bg_chat() -> bool:
    cid = _cur_chat()
    return cid.startswith("dash:") and (_BG_CHAT_MARK in cid or _API_CHAT_MARK in cid)


def _api_chat() -> str:
    """当前是不是开放接口的会话：是 → 会话号；不是 → 空串。"""
    cid = _cur_chat()
    return cid if (cid.startswith("dash:") and _API_CHAT_MARK in cid) else ""


# D5（A）：员工自己的 AI 工具接入（mcp_server）与开放接口同一种系统会话，会话号末尾多一段 `.mcp`（
# open_api_keys.MCP_CHAT_TAIL 同字·有锁）——积分明细单列「AI 工具接入」。扣多少、扣谁与开放接口一分不差，只换用途这一行
# 字。
_MCP_CHAT_TAIL = ".mcp"


def api_purpose() -> str:
    """当前会话的接口用途代号：开放接口 → "open_api"；员工 AI 工具接入 → "mcp_tools"；都不是 → 空串。"""
    cid = _api_chat()
    if not cid:
        return ""
    return "mcp_tools" if cid.endswith(_MCP_CHAT_TAIL) else "open_api"


def _bg_now() -> bool:
    return bool(_BG_BILLING.get()) or _bg_chat()


def _billing_operator() -> str:
    """记账用的发起人：后台会话（_bg_chat）且能从会话号取到企业 → 空（走按企业扣 + ent:{企业} 用量行）；其余 = get_operator()。"""
    op = get_operator() or ""
    if op and _bg_chat() and _dash_eid():
        return ""
    return op


def _dash_eid() -> int:
    """Dashboard 未绑飞书回退归因：operator 空时从 chat_id `dash:{eid}:...` 取可信企业。

    与 model_registry 的模型解析同一优先级逻辑——模型按企业选了，钱也必须按企业扣。
    """
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        cid = str(current_chat_id.get() or "")
        if cid.startswith("dash:"):
            return int(cid.split(":")[1])
    except Exception:  # noqa: BLE001
        pass
    return 0


# 原名 _AGENT_CN 与 :300 旧表(员工效能面板用)重名,模块级后执行者胜——本表整体被遮蔽成死代码,'image'/'research' 英文原码
# 直进顾客账本。改独立名根治。托管企业积分明细原来有 14 个代号不在册、原样写成「dispatch 服务」这类英文——现在
# log_cache_usage 用到的每个字面量代号都登记在这里（锁：test_billing_audit_1373 扫全仓字面量）；用途叫法与中央网关
# _PURPOSE_NOTES 对齐（翻译 / 群聊分派 / 输出质检 / 联网查询 / 知识库整理 / 智能判断）；不在册的代号一律回落「AI 同事服
# 务」，绝不把原代号写进顾客可见的积分明细。
_NOTE_AGENT_CN = {"orchestrator": "Nova·中控", "sales": "Aria·销售", "client": "Iris·客户管家",
                  "cockpit": "Atlas·经营", "concierge": "Ann·客服", "secretary": "Esther·秘书",
                  "image": "产品图生成", "research": "深度研究",
                  "reviewer": "输出质检", "reviewer_pre": "输出质检",   # 别让英文标签进积分明细
                  "team_feed": "团队动态", "deep_research_web": "深度研究",
                  "judge": "智能判断",          # 与网关「智能判断」同一叫法（原「快速判断」）
                  "hr": "简历筛选", "kb_vision": "资料看图识别", "vision": "看图识别",   # Jev 判断模型·顾客面只见中文用途
                  "argus": "安全值守",       # Argus（客户版第 7 位同事）的问答·积分明细用途就写「安全值守」
                  "kb_context": "知识库整理",   # 知识库段落背景（shared/kb_contextual·后台给每段写一句背景）
                  # 补齐（原来原样进积分明细的英文代号）：
                  "dispatch": "对话中枢拆分与汇总",   # 对话中枢拆任务 / 汇总 / 前情摘要（dashboard_api）
                  "i18n": "翻译",
                  "translate": "翻译",
                  "triage": "群聊分派",              # 群里判断该哪位同事接（= 网关 triage）
                  "review": "输出质检",              # = 网关 review
                  "web_lookup": "联网查询",           # = 网关 web_lookup
                  "memory": "记忆整理",              # 自动记忆提炼 / 记忆归纳
                  "squeeze": "长对话整理",            # 旧聊天压缩（shared/context_squeeze）
                  "deep_research": "深度研究",
                  "subagent": "AI 同事协作",          # 同事分出去的子任务
                  "experience": "经验沉淀",
                  "deposit_review": "经验沉淀",       # 「过一遍」三轮审核
                  "topic_pages": "主题页整理",
                  "kb_supersession": "知识库整理",     # 资料新旧取代判定
                  "kb_wizard": "知识库整理",          # 资料向导自动分类
                  "redline_intake": "红线识别",
                  "kb_self_test": "知识库自测",
                  "weekly_brief": "经营周报",
                  "content": "内容创作",             # 内容中心写营销文案（agents/sales/capabilities/content_factory）
                  "meeting_notes": "会议纪要整理",     # 线下面谈 / 会议记录整理（shared/face_meeting·meeting_issues）
                  "mini_app": "小应用生成",            # 用一句话生成小应用的数据描述（shared/mini_apps）
                  "prospects": "潜在客户整理",         # 把联网查到的公开公司信息整理成名单（shared/prospects）
                  "biz_facts": "业务事实整理",         # 从客户在各渠道说的话里整理业务事实（shared/biz_facts）
                  "field_mapping": "字段整理",         # 外部系统自建字段对到统一字段的 AI 建议（shared/field_mapping·后台）
                  # ERP 之上的经营增值（shared/insights·insights_dunning·voucher_draft·都经 biz_llm）
                  "insights": "经营提醒解读",          # Atlas 把确定性算出的经营异常讲成人话（事实由系统给定）
                  "dunning": "催收消息起草",           # 按客户语言起草催收消息（只起草·发出去要人确认 + 风控）
                  "voucher": "凭证科目建议",           # 规则判断不了的费用科目，在固定科目里选一个（标「AI 建议」）
                  "open_api": "开放接口",              # 企业系统经开放接口调用（会话号 dash:{企业}:{账号}:sys:api…·= 网关 open_api）
                  # D5（A）积分明细单列两个新用途（网关 _PURPOSE_NOTES 同名同字）：
                  "mcp_tools": "AI 工具接入",          # 员工在自己的 AI 工具里经 /mcp 调用（会话号末尾 .mcp）
                  "agent_storefront": "AI 买家前台",   # 外部买家的 AI 助手经前台问一般问题（Ann·会话号 agentsf:…）
                  # E12：宪法分类器（先看懂整段对话再决定·第一个用户是风控·shared/constitution_classifier）——与判断引擎同一叫法
                  "constitution": "智能判断"}

# 用途本身就是一句完整人话的代号：积分明细直接写它，不再接「 服务」（与网关 _PURPOSE_NOTES 同样不带「服务」）
_NOTE_PLAIN = frozenset({"argus", "kb_context", "judge", "dispatch", "i18n", "translate", "triage", "review",
                         "web_lookup", "memory", "squeeze", "subagent", "experience", "deposit_review",
                         "topic_pages", "kb_supersession", "kb_wizard", "redline_intake", "kb_self_test",
                         "weekly_brief", "content", "meeting_notes", "mini_app",
                         "prospects", "biz_facts", "field_mapping", "insights", "dunning", "voucher", "open_api",
                         "mcp_tools", "agent_storefront", "constitution"})

# 不在册的代号（含空串）：只写这句，绝不输出原代号
_NOTE_UNKNOWN = "AI 同事服务"


def _usage_note(agent: str, in_t: int, out_t: int) -> str:
    """积分明细的用途行(「得显示干什么消耗的」)——显示哪位同事干的活。顾客可见面(账本 note)铁律:只许积分口径——不出现 tokens/模
    型名/输入输出等技术数字(账本行本身已显示扣了多少积分,无需再暴露内部用量)。不在册的代号回落「AI 同事服务」（原来回
    落成「<原代号> 服务」＝英文代号上屏）。"""
    a = str(agent or "")
    if a not in _NOTE_AGENT_CN:
        return _NOTE_UNKNOWN
    if a in _NOTE_PLAIN:
        return _NOTE_AGENT_CN[a]
    return f"{_NOTE_AGENT_CN[a]} 服务"


# 之前写进账本的老备注是「<英文代号> 服务」（dispatch 服务 / i18n 服务 / memory 服务…）——新写的早已是中文，但老行还在库
# 里、托管企业翻积分明细照样看到英文。只在**读**的时候换成登记表里的叫法（不改库·账本只追加）。只认老写法的原样：小写英
# 文代号 + 「 服务」（别的备注——充值经办人、兑换码备注、中文用途——一个字不动）。
_LEGACY_NOTE_RE = re.compile(r"^([a-z][a-z0-9_]{1,31}) 服务$")


def display_note(note: Any) -> str:
    """积分明细 / 用途汇总的读出口：老行的英文代号备注 → 现在的中文用途；不在册的英文代号 → 「AI 同事服务」；其余原样。"""
    n = str(note or "").strip()
    m = _LEGACY_NOTE_RE.match(n)
    return _usage_note(m.group(1), 0, 0) if m else n


def agent_display(agent: Any) -> str:
    """「按 AI 同事 / 用途」一栏的显示名：六位同事用花名表，其它用途用积分明细同一张登记表，都不在册 → 「其他」（绝不回原代号）。"""
    a = str(agent or "")
    return _AGENT_CN.get(a) or _NOTE_AGENT_CN.get(a) or "其他"


def caller_agent() -> str:
    """当前请求是哪位同事在用大脑（service_base 入口设的 contextvar）；拿不到（后台任务 / 面板直调）→ 空串。被丢弃的回复（强
    制选工具没调→重试 / 新旗舰拒答→换备用）入账时 agent 列必须填**真实同事代号**——agent 列是顾客可见面（积分明细「谁干
    的活」+ 老板面板「钱花在哪」），原来填的 compat_retry / refusal 直接以英文技术腔上屏。"""
    try:
        from poc_pharma.shared.operator_context import get_agent
        return (get_agent() or "")[:32]
    except Exception:  # noqa: BLE001
        return ""


def record(response: Any, agent: str, *, reason: str = "") -> None:
    """同步入口（在 llm_cache.log_cache_usage 单一咽喉里调）：抽 token + 落库扣分（后台任务持引用）。

    绝不抛、绝不阻塞回复。无 usage / 无运行中事件循环（脚本场景）→ 静默跳过。
    agent=干活的同事代号（顾客可见面·绝不传技术标签）；reason=这笔为什么单独入账（compat_retry / refusal…），
    只进决策留痕，不进 agent 列。
    """
    try:
        usage = getattr(response, "usage", None)
        if usage is None:
            return
        in_t = int(getattr(usage, "input_tokens", 0) or 0)
        out_t = int(getattr(usage, "output_tokens", 0) or 0)
        cache_r = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
        if reason:
            try:
                from poc_pharma.shared.observability import log_decision
                log_decision("llm_usage_discarded", agent=str(agent or ""), reason=str(reason)[:40],
                             in_tokens=in_t, out_tokens=out_t)
            except Exception:  # noqa: BLE001 留痕失败不影响入账
                pass
        # 缓存写 token（Anthropic usage.cache_creation_input_tokens·1.25×输入价）——漏掉它=每个缓存窗口的首次调用都白送（曾出现
        # 单次调用负毛利）。
        cache_w = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
        # 联网搜索按次的费用原来只在网关扣（客户机经网关）；中央这台直连模型、不经网关，托管企业的日常联网查/深研联网每次搜索都
        # 白送。本地也按次计（投射客户机这里只记统计、扣费仍在网关·不重复）。
        searches = 0
        try:
            _stu = getattr(usage, "server_tool_use", None)
            searches = int(getattr(_stu, "web_search_requests", 0) or 0)
        except Exception:  # noqa: BLE001
            searches = 0
        if in_t == 0 and out_t == 0 and cache_r == 0 and cache_w == 0 and not searches:
            return
        model = str(getattr(response, "model", "") or "")
        op = _billing_operator()
        api_chat = _api_chat()
        if api_chat:
            # 积分明细 / 「钱花在哪」写「开放接口」（扣多少、扣谁一分不变）；D5：员工 AI 工具接入单列「AI 工具接入」
            agent = api_purpose() or "open_api"
        from poc_pharma.shared import model_registry, points
        # 一小时缓存：计钱按 TTL 折算（1 小时写价 2×输入·5 分钟 1.25×）；token 统计列仍记原始量
        cache_w_bill = points.billable_cache_write(usage)
        # 分档家族按原始提示总长判档（折算量只计价）；其余家族 kw={}＝调用形状与改前一致
        kw = points.prompt_kw(model, in_t, cache_r, cache_w)
        # 客户扣分=本次真实成本(按所用模型)×计价系数(真值在中央·此处按占位)÷锚点；成本=同模型真账。
        pts_llm = points.points_for_usage(model, in_t, out_t, cache_r, cache_w_bill, **kw)
        pts = pts_llm + points.points_for_web_searches(searches)
        cost_micro = int(round(
            (points.cost_usd_for_usage(model, in_t, out_t, cache_r, cache_w_bill, **kw)
             + points.web_search_cost_usd(searches)) * 1_000_000))
        fam = model_registry.family_of(model)   # 按模型拆账落库用
        if points.is_projection_client():
            fam = "std"                          # 私有实例统计口径：只聚合、不落引擎家族名
        ent = _dash_eid() if not op else 0
        # 精确分不足 1 分的小调用不再逐次向上取整成 1 分——先按发起人/企业累计、满 1 分再扣（与判断引擎同一个原子累计函数
        # points.accrue_points）。只在本地是计费权威（非投射）且计费真值到位时走；向上取整后正好 1 分（pts_llm == 1）才可能是「
        # 不足 1 分」——这样单测里把 points_for_usage 换成常数的旧桩不受影响。
        frac: float | None = None
        if (pts_llm == 1 and not searches and not points.is_projection_client()
                and points.billing_configured()):
            pf = points.points_float_for_usage(model, in_t, out_t, cache_r, cache_w_bill, **kw)
            if 0 < pf < 1:
                frac = pf
        if frac is not None:
            _spawn(_persist_frac(op, agent, in_t, out_t, cache_r, frac, cost_micro, fam,
                                 cache_w=cache_w, ent_fallback=ent))
        else:
            _spawn(_persist(op, agent, in_t, out_t, cache_r, pts, cost_micro, fam,
                            cache_w=cache_w, ent_fallback=ent))
        if api_chat:   # 钥匙页「约用积分」：按钥匙记一笔（只统计·扣分照上面原口径）
            from poc_pharma.shared import open_api_keys
            if points.is_projection_client():
                # 私有化客户机没有计费真值，上面的 pts 是按占位算的（每次约 1 分·实际中央扣的是它的几十倍），不能拿来给老板看。只认中央
                # 回包里的扣分回执；这一次没有回执 → 记「这把钥匙今天有算不出的调用」，钥匙页写「暂时统计不到」
                from poc_pharma.shared import kefu_budget
                rc = kefu_budget._receipt(usage)
                _spawn(open_api_keys.add_points(api_chat, rc) if rc is not None
                       else open_api_keys.note_points_unknown(api_chat))
            else:
                _spawn(open_api_keys.add_points(api_chat, float(frac if frac is not None else pts)))
    except Exception:
        pass  # 统计是 best-effort，绝不影响主流程


def record_image(agent: str = "sales", *, count: int = 1, in_tokens: int = 0,
                 out_tokens: int = 0, size: str = "1024x1024", quality: str = "medium") -> None:
    """**出图按 token 计费**（gpt-image-2·与文字同口径）：fire-and-forget 落库 + 按 operator 扣分。

    in_tokens/out_tokens = API 返回的真实 token（产品图单张能拿到）；都为 0 → 按 size/quality×count
    估算（企业视觉物料走 skill 脚本拿不到 usage·或 API 不回 usage 时）。成本 = 文字输入 token×输入价
    + 输出图像 token×输出价，再乘计价系数。落 vendor_usage(model='image'·token 进 in/out 列·可见消耗)。
    所有图真出图后调（dry-run/本地 Pillow 回退不调）。绝不抛/不阻塞出图。
    """
    try:
        from poc_pharma.shared import points
        n = int(count)
        it, ot = int(in_tokens), int(out_tokens)
        if it <= 0 and ot <= 0:                  # 无真实 usage → 按尺寸/质量×张数估
            if n <= 0:                           # 没图也没 token → noop
                return
            it = points.img_prompt_tokens_est() * n
            ot = points.image_output_tokens_for(size, quality) * n
        if it <= 0 and ot <= 0:
            return
        pts = points.points_for_image_usage(it, ot)
        cost_micro = int(round(points.image_usage_cost_usd(it, ot) * 1_000_000))
        op = _billing_operator()
        if _api_chat():
            agent = api_purpose() or "open_api"   # 开放接口调用出的图·积分明细写「开放接口」（D5：AI 工具接入单列）
        _spawn(_persist(op, agent, it, ot, 0, pts, cost_micro, "image",
                        ent_fallback=_dash_eid() if not op else 0))
    except Exception:
        pass  # 出图计费 best-effort，绝不影响出图


def record_judge(in_tokens: int, *, slot: str = "") -> None:
    """Jev 判断模型入账：只有输入 token（输出免费）·家族 jev·按 operator/企业扣分。

    与 record() 的区别：**不碰 central_credit**（那是 Anthropic 大脑余额水位，Jev 是另一家的账）。
    slot 只进留痕不进账本列（账本 agent 列恒 'judge'=顾客面显示「快速判断」）。绝不抛。
    """
    try:
        it = int(in_tokens)
        if it <= 0:
            return
        from poc_pharma.shared import judge, points
        model = judge.MODEL
        pts_f = points.points_float_for_usage(model, it, 0, 0, 0)
        cost_micro = int(round(points.cost_usd_for_usage(model, it, 0, 0, 0) * 1_000_000))
        op = _billing_operator()
        ent = _dash_eid() if not op else 0
        _spawn(_persist_judge(op, it, pts_f, cost_micro, ent))
    except Exception:
        pass  # 统计 best-effort，绝不影响判断主流程


async def _persist_judge(op: str, it: int, pts_f: float, cost_micro: int, ent: int) -> None:
    """判断入账（审计 C/D）：直连也按「不足 1 分先累计」扣——原来逐次向上取整，一次判断至少扣 1 分，比中继口径贵 4~79 倍。
    Redis 不可用 → 回到逐次向上取整（旧口径·宁多不漏）。"""
    import math as _m

    from poc_pharma.shared import points
    key = "judge:frac:" + (f"op:{op}" if op else (f"eid:{ent}" if ent else "bg"))
    whole = await points.accrue_points(key, pts_f)
    if whole is None:
        whole = int(_m.ceil(pts_f))
    await _persist(op, "judge", it, 0, 0, int(whole), cost_micro, "jev", ent_fallback=ent)


async def _persist_frac(op: str, agent: str, in_t: int, out_t: int, cache_r: int, frac: float,
                        cost_micro: int, fam: str, *, cache_w: int = 0, ent_fallback: int = 0) -> None:
    """精确分不足 1 分的调用：先累计、满 1 分才扣；用量行照常落（次数 / 成本照记·points 记真扣的）。

    累计键按发起人（op）/ 企业（dash 会话）/ 后台三档分开（与判断引擎 _persist_judge 同口径）。Redis 不可用 → 回到逐次向上
    取整（旧口径·宁多不漏）。不重复收：同一笔只进一次累计、累计满的整数部分在同一段 Lua 里扣掉。"""
    import math as _m

    from poc_pharma.shared import points
    key = "usage:frac:" + (f"op:{op}" if op else (f"eid:{int(ent_fallback)}" if ent_fallback else "bg"))
    whole = await points.accrue_points(key, float(frac))
    if whole is None:
        whole = int(_m.ceil(frac))
    await _persist(op, agent, in_t, out_t, cache_r, int(whole), cost_micro, fam,
                   cache_w=cache_w, ent_fallback=ent_fallback)


_CW_COL_READY = False


# 三保险同一份 DDL（schema.sql 新库 / db/migrations/0022 旧库手动 / 这里每进程首次写前自愈）
ENT_COL_DDL = "ALTER TABLE vendor_usage ADD COLUMN IF NOT EXISTS enterprise_id INTEGER"
# 算力行（出片 / 素材识别 / 资料识别）没有发起人 open_id：operator 列写 `ent:{企业号}`——主键含 operator，
# 不这么写两家企业同一天的算力行会撞成一行、enterprise_id 只剩先写的那家。服务方后台 / 面板按这个前缀认「不是人」。
ENT_OPERATOR_PREFIX = "ent:"
# 没有发起人 open_id 的网页会话行（chat_id=dash:{企业}·_set_billing_ctx 钉的）：operator 列写 `dash:{企业号}`
DASH_OPERATOR_PREFIX = "dash:"


async def ensure_columns(conn: Any) -> None:
    """幂等补列（老库自愈，新库 schema.sql 已含）：cache_write_tokens+ enterprise_id（审计 C：服务方后台按企业拆账原来看不到
    算力积分归哪家——算力行 operator 为空、只能靠 operator→app_users 归企业）。"""
    global _CW_COL_READY
    if _CW_COL_READY:
        return
    await conn.execute(
        "ALTER TABLE vendor_usage ADD COLUMN IF NOT EXISTS cache_write_tokens BIGINT NOT NULL DEFAULT 0")
    await conn.execute(ENT_COL_DDL)
    _CW_COL_READY = True


_ensure_cw_col = ensure_columns   # 旧名（只本模块与测试引用）


async def _persist(operator: str, agent: str, in_t: int, out_t: int, cache_r: int,
                   pts: int = 0, cost_micro: int = 0, model: str = "",
                   cache_w: int = 0, ent_fallback: int = 0, bg: bool | None = None) -> None:
    """先扣分、后落库（同 day+instance+operator+agent+model 累加）。失败只记日志。

    审计重排：**先扣、按真扣结果记 points**——billed 永远=真扣到的分，系统/未归属/扣分失败的调用 points 记 0（cost 照记
    =真实成本账），服务方后台"计费/利润"不再虚增(M1)。operator 空但来自 Dashboard(dash:{eid}) → 按企业直扣(S2·未绑飞书
    不再免费)。
    """
    deducted = 0
    # 巡检测试企业（synthetic.py 统一判据）：积分照扣到测试企业，但用量行 operator 记成 synthetic:{企业}，服务方后台所有用
    # 量聚合都按这个前缀排除——不进任何统计（探针污染活跃度）。（托管用量行写企业号）：没有发起人 open_id 的网页会话行（
    # dash:{企业}）原来 operator 记空——托管（多企业同库）下几家企业同一天同一同事的行会撞成一行、服务方后台按企业拆账看不到；
    # 现在 operator 记 `dash:{企业}`、enterprise_id 列写企业号（与算力行 `ent:{企业}` 同一手法·「人主动」口径：网页会话是人
    # 发起的）。
    # 后台任务（见 mark_background）钉的 dash:{企业} 只为按企业扣分——用量行记 ent:{企业}（「不是人」前缀），人 / 后台统计不
    # 再把它算成人主动；扣分仍走下面同一条 ent_fallback 分支（企业与金额一分不变）。bg 不传 = 读调用时的上下文（_spawn 起的
    # 落库任务复制了记账那一刻的上下文·各调用点签名不用改）。
    if bg is None:
        bg = _bg_now()
    op_col = operator
    ent_col: int | None = int(ent_fallback) if (not operator and ent_fallback) else None
    if ent_col:
        op_col = f"{ENT_OPERATOR_PREFIX if bg else DASH_OPERATOR_PREFIX}{ent_col}"
    try:
        from poc_pharma.shared import synthetic
        if not operator and ent_fallback and int(ent_fallback) in await synthetic.eids():
            op_col = f"{synthetic.OPERATOR_PREFIX}{int(ent_fallback)}"
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import points
        # 投射部署：中央网关是唯一计费权威（_meter 已扣中央库）。客户本地库是永远充不进的幽灵钱包，
        # 绝不在此重复扣（否则本地余额与中央脱节 + 员工绑飞书后本地闸误停 bot）。落库仍记(points=0)。
        if points.is_projection_client():
            pass
        elif operator:
            if await points.deduct_for_operator(operator, pts, note=_usage_note(agent, in_t, out_t)):
                deducted = int(pts)
        elif ent_fallback:
            if await points.deduct_points(int(ent_fallback), int(pts), reason="usage_deduct_dash",
                                          note=_usage_note(agent, in_t, out_t)):
                deducted = int(pts)
        else:
            # 后台任务计费（遗留「276 次记 0 分」·计费）：无人操作又无dash 会话=后台任务（晨会/巡检/团队脉搏/续跑…），它们真在用大
            # 脑——按本实例企业扣（单租户形态）；多租户中央栈/查不到企业=保持 0 不错扣别家。老板面板 5 个后台开关与 bg_quota 低水位
            # 让路仍是自助刹车（面板已诚实标注口径·随本批改为真扣）。
            from poc_pharma.shared import tenant
            _own = None if await tenant.is_multi_tenant() else await tenant.own_eid()
            if _own:
                ent_col = int(_own)
            if _own and await points.deduct_points(int(_own), int(pts), reason="usage_deduct_bg",
                                                   note=_usage_note(agent, in_t, out_t)):
                deducted = int(pts)
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await ensure_columns(conn)
            await conn.execute(
                "INSERT INTO vendor_usage(day, instance_id, operator, agent, model, calls, "
                "in_tokens, out_tokens, cache_read_tokens, cache_write_tokens, points, cost_micro_usd, "
                "enterprise_id) "
                "VALUES (CURRENT_DATE, $1, $2, $3, $4, 1, $5, $6, $7, $8, $9, $10, $11) "
                "ON CONFLICT (day, instance_id, operator, agent, model) DO UPDATE SET "
                "calls = vendor_usage.calls + 1, "
                "in_tokens = vendor_usage.in_tokens + EXCLUDED.in_tokens, "
                "out_tokens = vendor_usage.out_tokens + EXCLUDED.out_tokens, "
                "cache_read_tokens = vendor_usage.cache_read_tokens + EXCLUDED.cache_read_tokens, "
                "cache_write_tokens = vendor_usage.cache_write_tokens + EXCLUDED.cache_write_tokens, "
                "points = vendor_usage.points + EXCLUDED.points, "
                "cost_micro_usd = vendor_usage.cost_micro_usd + EXCLUDED.cost_micro_usd, "
                "enterprise_id = COALESCE(vendor_usage.enterprise_id, EXCLUDED.enterprise_id)",
                instance_id(), op_col, agent, model, in_t, out_t, cache_r, int(cache_w),
                int(deducted), int(cost_micro), ent_col,
            )
    except Exception as exc:  # noqa: BLE001 - 用量落库失败绝不影响主流程
        print(f"[usage_tracker] 落库失败(忽略): {type(exc).__name__}")


# 【遗留·仅兜底】统一 Opus 估算单价。新数据走 cost_micro_usd(按模型·准)，
# 这里只在老数据(无 cost_micro_usd)时回退用，避免历史聚合掉 0。
_PRICE_IN = float(os.getenv("USAGE_PRICE_IN_USD_PM", "5.0"))
_PRICE_OUT = float(os.getenv("USAGE_PRICE_OUT_USD_PM", "25.0"))
_PRICE_CACHE = float(os.getenv("USAGE_PRICE_CACHE_USD_PM", "0.5"))


def est_cost_usd(in_t: int, out_t: int, cache_r: int) -> float:
    """【遗留兜底】统一 Opus 估算原价成本(USD)——新链路按模型存 cost_micro_usd，此函数只兜底老数据。"""
    return round(
        in_t / 1_000_000 * _PRICE_IN
        + out_t / 1_000_000 * _PRICE_OUT
        + cache_r / 1_000_000 * _PRICE_CACHE,
        4,
    )


def billed_usd_from_points(pts: int) -> float:
    """企业实际计费额（折 USD）= 扣的积分 × 锚点(元/积分) ÷ 汇率。

    计费额 = 积分折钱。
    """
    from poc_pharma.shared import points
    return round(int(pts) * points.yuan_per_point() / points.usd_cny(), 4)


def profit_usd_from(cost_usd: float, pts: int) -> float:
    """说明见下方代码。"""
    return round(billed_usd_from_points(pts) - cost_usd, 4)


async def usage_by_enterprise(days: int = 30) -> list[dict[str, Any]]:
    """近 days 天各企业 Token / 调用聚合 + 估算花费，按花费降序（花钱多在前=省钱排行反过来看）。

    JOIN app_users 把 operator→enterprise_id（与 vendor_monitor 同口径）；行上自带 enterprise_id（算力行）优先；
    operator 空 / 未绑定且没自带 → enterprise_id=None（归「系统 / 未归属」）。失败抛给调用方（服务方后台自行兜底显示）。
    """
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        with contextlib.suppress(Exception):   # 只读场景补不了列也不拦查询
            await ensure_columns(conn)
        rows = await conn.fetch(
            "SELECT COALESCE(v.enterprise_id, u.enterprise_id) AS eid, "
            "SUM(v.calls) AS calls, SUM(v.in_tokens) AS in_t, "
            "SUM(v.out_tokens) AS out_t, SUM(v.cache_read_tokens) AS cache_r, "
            "COALESCE(SUM(v.points),0) AS pts, COALESCE(SUM(v.cost_micro_usd),0) AS cost_micro "
            "FROM vendor_usage v LEFT JOIN app_users u ON u.feishu_open_id = v.operator AND v.operator <> '' "
            "WHERE v.day >= CURRENT_DATE - $1::int " + _SYN_EXCL +
            "GROUP BY COALESCE(v.enterprise_id, u.enterprise_id)",
            int(days),
        )
    out: list[dict[str, Any]] = []
    for r in rows:
        in_t, out_t, cache_r = int(r["in_t"] or 0), int(r["out_t"] or 0), int(r["cache_r"] or 0)
        pts = int(r["pts"] or 0)
        # 真实成本取存储值（按模型算·准）；老数据无 → 回退 Opus 估，避免历史掉 0。
        cost = round(int(r["cost_micro"] or 0) / 1_000_000, 4) or est_cost_usd(in_t, out_t, cache_r)
        out.append({
            "enterprise_id": r["eid"],
            "calls": int(r["calls"] or 0),
            "in_tokens": in_t,
            "out_tokens": out_t,
            "cache_read_tokens": cache_r,
            "total_tokens": in_t + out_t,
            "points": pts,                              # 企业实扣积分（倍率）
            "est_cost_usd": cost,                       # 我们的真实成本（按模型·准）
            "billed_usd": billed_usd_from_points(pts),  # 企业计费（积分折钱）
            "profit_usd": profit_usd_from(cost, pts),
        })
    out.sort(key=lambda x: x["est_cost_usd"], reverse=True)   # 花钱多在前
    return out


# agent 内部代号 → 对客/对内展示名（员工效能里"用了哪个 AI 同事"）
_AGENT_CN = {"sales": "Aria·Aria", "client": "Iris·Iris", "cockpit": "Atlas·Atlas",
             "orchestrator": "Nova·Nova", "concierge": "Ann", "secretary": "Esther"}


async def member_agent_usage(days: int = 30) -> dict[int, dict[str, list[dict[str, Any]]]]:
    """各企业「人均 + 按 Agent」Token 用量（员工效能核算）。

    返回 {enterprise_id: {members:[{name,role,tokens,calls}], agents:[{agent,name,tokens,calls}]}}。
    members 按 operator→app_users(已绑成员) 聚合；agents 按 v.agent 聚合(谁家用哪个 AI 多少)。
    老板/员工只要绑了飞书就分得出；未绑→归不到人(落系统)。失败返 {}。
    """
    from poc_pharma.db import db_client
    out: dict[int, dict[str, list[dict[str, Any]]]] = {}
    try:
        async with db_client.get_connection() as conn:
            with contextlib.suppress(Exception):
                await ensure_columns(conn)
            mrows = await conn.fetch(
                "SELECT u.enterprise_id AS eid, u.name AS name, u.role AS role, "
                "SUM(v.calls) AS calls, SUM(v.in_tokens + v.out_tokens) AS tokens, "
                "COALESCE(SUM(v.points),0) AS pts "
                "FROM vendor_usage v JOIN app_users u ON u.feishu_open_id = v.operator AND v.operator <> '' "
                "WHERE u.enterprise_id IS NOT NULL AND v.day >= CURRENT_DATE - $1::int " + _SYN_EXCL +
                "GROUP BY u.enterprise_id, u.name, u.role ORDER BY pts DESC", int(days))
            # 按 AI 同事 / 用途：算力行（render / media_ai / kb_ai）自带企业号，也归到那家（审计 C）
            arows = await conn.fetch(
                "SELECT COALESCE(v.enterprise_id, u.enterprise_id) AS eid, v.agent AS agent, "
                "SUM(v.calls) AS calls, SUM(v.in_tokens + v.out_tokens) AS tokens, "
                "COALESCE(SUM(v.points),0) AS pts "
                "FROM vendor_usage v LEFT JOIN app_users u ON u.feishu_open_id = v.operator AND v.operator <> '' "
                "WHERE COALESCE(v.enterprise_id, u.enterprise_id) IS NOT NULL "
                "AND v.day >= CURRENT_DATE - $1::int " + _SYN_EXCL +
                "GROUP BY COALESCE(v.enterprise_id, u.enterprise_id), v.agent ORDER BY pts DESC", int(days))
    except Exception as exc:  # noqa: BLE001 - 效能聚合失败不影响主面
        print(f"[usage_tracker] 人均/Agent 聚合失败(忽略): {type(exc).__name__}")
        return {}
    for r in mrows:
        eid = int(r["eid"])
        out.setdefault(eid, {"members": [], "agents": []})["members"].append({
            "name": r["name"] or "—", "role": r["role"] or "default",
            "tokens": int(r["tokens"] or 0), "points": int(r["pts"] or 0),
            "calls": int(r["calls"] or 0)})
    for r in arows:
        eid = int(r["eid"])
        out.setdefault(eid, {"members": [], "agents": []})["agents"].append({
            "agent": r["agent"], "name": agent_display(r["agent"]),   # D5：原来不在花名表的直接回英文代号（dispatch / i18n / memory…）
            "tokens": int(r["tokens"] or 0), "points": int(r["pts"] or 0),
            "calls": int(r["calls"] or 0)})
    # 补全 5 个 AI 同事：没用量的也显示(0)，按积分降序——Ann/Nova 不会因 0 用量而消失
    for bd in out.values():
        seen = {a["agent"] for a in bd["agents"]}
        for key in _AGENT_CN:
            if key not in seen:
                bd["agents"].append({"agent": key, "name": _AGENT_CN[key],
                                     "tokens": 0, "points": 0, "calls": 0})
        bd["agents"].sort(key=lambda a: a["points"], reverse=True)
    return out


async def usage_timeseries(days: int = 14) -> dict[str, list[dict[str, Any]]]:
    """近 days 天**逐日**用量波形（P2·波形图）：{enterprise_id: [{day, tokens, calls}...]}。

    按 (day, enterprise) 聚合，供前端画每家的用量曲线/柱状。operator 未归属归到 key 'none'。
    """
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        with contextlib.suppress(Exception):   # 只读场景补不了列也不拦查询
            await ensure_columns(conn)
        rows = await conn.fetch(
            "SELECT v.day AS day, COALESCE(v.enterprise_id, u.enterprise_id) AS eid, "
            "SUM(v.calls) AS calls, SUM(v.in_tokens + v.out_tokens) AS tokens "
            "FROM vendor_usage v LEFT JOIN app_users u ON u.feishu_open_id = v.operator AND v.operator <> '' "
            "WHERE v.day >= CURRENT_DATE - $1::int " + _SYN_EXCL +
            "GROUP BY v.day, COALESCE(v.enterprise_id, u.enterprise_id) ORDER BY v.day ASC",
            int(days),
        )
    series: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        key = str(r["eid"]) if r["eid"] is not None else "none"
        series.setdefault(key, []).append({
            "day": r["day"].isoformat() if r["day"] else None,
            "tokens": int(r["tokens"] or 0),
            "calls": int(r["calls"] or 0),
        })
    return series
