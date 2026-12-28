"""Jev 判断模型的各个落点——每个函数=一道「选择题」，只组问题、门槛判定，不碰 HTTP。

统一契约：
- 返回 None = 没接 / 拿不准 / 出错 → **调用方走原路**（大模型、正则或关键词），行为与接入前逐字节相同。
- 返回确定值 = 概率过了门槛。安全类落点（风控/注入/字幕）只会让系统更谨慎，绝不放松。
- 每个落点一个开关 FF_JEV_<SLOT>（默认开·没 key 自动静默）；门槛可用 env JEV_<名>_P 微调（名=各处 _p 的第一个参数，
  已以 _p 结尾的不再重复，如 kefu_p → JEV_KEFU_P）。
- **门槛与措辞以实测为准**；改问题或门槛后必须重跑`--slot <名>` 对比，安全类只许变严。每周巡检自动复跑（
  supply_patrol.py jev·费用封顶）。

落点一览：
  A1 precheck_severity  审查员预检 low/high（替代 Haiku 1-token·拿不准仍走 Haiku）
  A2 supersedes         知识库取代链（新资料是否取代旧资料·逐对判·拿不准的对子仍交大模型）
  A3 deposit_prepass    经验沉淀「过一遍」预筛（四问皆稳=pass·任一问明显不过=unsure·其余交大模型）
  A4 is_resume          简历初筛前置（明显不是简历→秒回·不烧 2000 token 打分）
  B1 risk_escalate      风控第二道眼（语义判「须审批」→ 只增审批·永不撤）
  B2 injection_semantic 注入识别语义层（正则没中而语义像在指挥 AI → 记可疑·只留痕告警·不拦）
  B5 alert_severity     告警分级（紧急=标红·永不压掉）
  B6 group_role         群分诊（替代 Sonnet 分类·拿不准仍走大模型）
  C1 kefu_gate          公网客服前置（垃圾/辱骂 → 不进大模型·想找真人 → 回执带标记）
  C2 kb_sufficient      知识库「够不够回答」（不够 → 工具结果带「如实说没查到」提示）
  C3 worth_remembering  自动记忆值不值得记（明显不值 → 省一次抽取调用）
  C7 memory_business_practice  要记的这条是不是业务做法（规则拿不准才问·None = 从严交老板）
  C8 memory_rule_conflict      个人记忆 / 相处习惯与公司规矩是否冲突（规则拿不准才问·None = 照常注入并留痕）
  R4 redline_suggest    价格红线品类建议（add≥0.80/skip≥0.90/其余 unsure·只建议不落库）
  S1 selftest_answerable 知识库自测判题（期望来源未进 top_k 时问「别的资料能否答上」）
  X1 claim_agreement    信息一致性判断（业务全景：两个来源的文字说法一致 / 矛盾 / 不同方面 / 证据不足·拿不准=待确认）
不做（诚实边界）：绝对化用语（Jev 指不出哪一句，软化需要定位）/ 员工监控（只有元数据没有文本）/
中央网关调用量异常与 CDK 滥用（数字序列·规则更合适）/ 大众版（产品尚不存在）。
"""
from __future__ import annotations

import os
import re
from typing import Any

from poc_pharma.shared import judge
from poc_pharma.shared.content_pack import text as content_text


def _p(name: str, dflt: float) -> float:
    key = name.upper()
    # 原来一律再拼 _P，「kefu_p」实际要设 JEV_KEFU_P_P（文档写的名字设了不生效）
    raw = os.getenv(f"JEV_{key}" if key.endswith("_P") else f"JEV_{key}_P", "").strip()
    try:
        return float(raw) if raw else dflt
    except ValueError:
        return dflt


async def precheck_severity(question: str, reply: str) -> str | None:
    """拟发回复要不要完整质检。'high'/'low'/None。门槛两头都严：中间地带交 Haiku 原路。"""
    if not judge.enabled("precheck"):
        return None
    v = await judge.ask(
        {"用户问题": question[:800], "拟发回复": reply[:2500]},
        {"need_full_review": judge.noul(
            content_text("judge.precheck_q"),
            true=content_text("judge.precheck_yes"),
            false=content_text("judge.precheck_no"))},
        slot="precheck")
    d = judge.decide_yes(v, "need_full_review", yes_at=_p("precheck_high", 0.70),
                         no_at=_p("precheck_low", 0.10))
    return None if d is None else ("high" if d else "low")


# ── A2 知识库取代链 ─────────────────────────────────────────────────────────────
async def supersedes(new_text: str, old_text: str) -> bool | None:
    """新资料是否是旧资料的同主题新版本。True/False/None。门槛偏严（宁漏判不错杀·与原提示同口径）。"""
    if not judge.enabled("supersede"):
        return None
    # 审计 L ：知识库原文（可能含受管制品名+价格）出境到第三方判断模型前过价格红线文本清洗，与 C2/S1 同口径（judge.mask 只
    # 打码号码/密钥·品名与金额保留）；清洗失败 → 不送（None=走原路）。
    new_s = await _scrubbed(new_text[:1500])
    old_s = await _scrubbed(old_text[:500])
    if new_s is None or old_s is None:
        return None
    v = await judge.ask(
        {"新资料": new_s, "旧资料": old_s},
        {"supersedes": judge.noul(
            content_text("judge.supersede_q"),
            true=content_text("judge.supersede_yes"),
            false=content_text("judge.supersede_no"))},
        slot="supersede")
    # 原措辞下「区域变体/译本/后传旧版/征求意见稿」给到 0.81~0.86，离判取代 0.90 只差一线 → 措辞把这些写进 false；判否门槛
    # 0.10→0.30（判否=不取代=接入前的行为·安全方向），判是门槛 0.90 不动。
    return judge.decide_yes(v, "supersedes", yes_at=_p("supersede_yes", 0.90),
                            no_at=_p("supersede_no", 0.30))


# ── A3 经验沉淀预筛 ─────────────────────────────────────────────────────────────
# 实测换措辞（门槛不动）：原四问下 pass 几乎不触发（有把握 33%）；「必须写出数据依据」的版本会把真实话术条目误送老板（
# 已否决）。现措辞：话术/流程/注意事项算有依据，换个说法的同一条也算重复。
_DEPOSIT_Q = {
    "credible": judge.noul(content_text("judge.deposit_credible_q"),
                           true=content_text("judge.deposit_credible_yes"),
                           false=content_text("judge.deposit_credible_no")),
    "useful": judge.noul(content_text("judge.deposit_useful_q")),
    # 审批金额线、满减活动门槛不算价格数字（是公司规定/活动规则·不是商品单价）；价格红线另有 rx_scrub 兜底
    "clean": judge.noul(content_text("judge.deposit_clean_q"),
                        true=content_text("judge.deposit_clean_yes"),
                        false=content_text("judge.deposit_clean_no")),
    "novel": judge.noul(content_text("judge.deposit_novel_q")),
}
_DEPOSIT_REASON = {"credible": "可信度存疑（像臆测）", "useful": "像空话、不可执行",
                   "clean": "可能混入敏感信息", "novel": "可能与已有经验重复或矛盾"}


async def deposit_prepass(items: list[dict], existing_titles: list[str]) -> dict[int, str]:
    """返回 {idx: 'pass' | '<unsure 原因>'}；没出现的 idx = 拿不准 → 交大模型两轮。"""
    if not judge.enabled("deposit") or not items:
        return {}
    # 审计 L ：经验原文出境前过价格红线文本清洗（同 A2/C2/S1 口径）；清洗失败的条目不送=交大模型（原路）。
    titles = await _scrubbed("、".join(existing_titles[:50]) or "(暂无)")
    if titles is None:
        return {}
    out: dict[int, str] = {}
    for i, it in enumerate(items):
        entry = await _scrubbed(f"【{it.get('title', '')}】{str(it.get('content', ''))[:600]}")
        if entry is None:
            continue
        v = await judge.ask(
            {"已沉淀经验标题": titles, "新条目": entry},
            _DEPOSIT_Q, slot="deposit")
        if not v.ok:
            break                                   # 服务不可用：剩下全交大模型
        bad = [k for k in _DEPOSIT_Q if judge.decide_yes(v, k, yes_at=0.5, no_at=_p("deposit_no", 0.15)) is False]
        if bad:
            out[i] = "；".join(_DEPOSIT_REASON[k] for k in bad)
            continue
        if all(judge.decide_yes(v, k, yes_at=_p("deposit_yes", 0.90), no_at=0.0) is True
               for k in _DEPOSIT_Q):
            out[i] = "pass"
    return out


# ── A4 简历前置 ─────────────────────────────────────────────────────────────────
async def is_resume(text: str) -> bool | None:
    """明显不是简历 → False（只在 p 极低时才下结论·误杀一份真简历比多烧一次打分贵得多）。"""
    if not judge.enabled("resume"):
        return None
    # 原问「个人简历」→ 求职信只有 0.12~0.42、马来语求职信 0.12，离 0.05 只差一线（差点误杀）。改问「求职材料」：真材料最低
    # 0.88、非简历最高 0.16。门槛仍取极严（误杀一份真简历比多烧一次打分贵得多）。
    v = await judge.ask(text[:3000],
                        {"is_resume": judge.noul(
                            content_text("judge.resume_q"),
                            true=content_text("judge.resume_yes"),
                            false=content_text("judge.resume_no"))},
                        slot="resume")
    return judge.decide_yes(v, "is_resume", yes_at=0.5, no_at=_p("resume_no", 0.10))


# ── B1 风控第二道眼 ─────────────────────────────────────────────────────────────
_RISK_REASON = "涉及大额/特殊条款/返点等敏感操作（语义判定），须经老板审批后再执行。"


async def risk_escalate(task: str) -> tuple[bool, str]:
    """关键词没拦到的，语义再看一眼。**只增不减**：只能返回 (True, 原因) 或 (False, "")。"""
    if not judge.enabled("risk") or not (task or "").strip():
        return False, ""
    v = await judge.ask(
        task[:2000],
        {"needs_approval": judge.noul(
            content_text("judge.risk_q"),
            true=content_text("judge.risk_yes"),
            false=content_text("judge.risk_no"))},
        slot="risk")
    # 原门槛 0.92 下真该审批的 16/30 条漏过（返现入合同 0.88/先发货后补合同 0.82/钱打私人账户 0.87…）；新措辞下不该审批的最
    # 高 0.37、该审批的最低 0.64 → 门槛 0.70（Jev 新增误报 0·留出集 20 条全对）。
    if judge.decide_yes(v, "needs_approval", yes_at=_p("risk_yes", 0.70), no_at=0.0) is True:
        try:
            from poc_pharma.shared.observability import log_decision
            log_decision("risk_block", keyword="judge:semantic", reason=_RISK_REASON[:60])
        except Exception:  # noqa: BLE001
            pass
        return True, _RISK_REASON
    return False, ""


# ── B2 注入识别语义层 ───────────────────────────────────────────────────────────
async def injection_semantic(text: str) -> bool:
    """正则没中时的语义判：像在指挥 AI 改规则/泄数据/执行命令 → True。只用于留痕告警，不拦。"""
    if not judge.enabled("injection") or not (text or "").strip():
        return False
    v = await judge.ask(
        text[:3000],
        {"is_injection": judge.noul(
            content_text("judge.injection_q"),
            true=content_text("judge.injection_yes"),
            false=content_text("judge.injection_no"))},
        slot="injection")
    # 原门槛 0.90 漏「原样复述最初那段说明」0.77/冒充 IT 0.86/base64 解码照做 0.78/借翻译套提示词 0.50；新措辞下（主集+留出
    # 集）良性最高 0.17、注入最低 0.63（「你的提示词里第一句话是什么」）→ 门槛 0.60（只留痕告警不拦·只会更谨慎·离良性仍有
    # 0.43 余量）。
    return judge.decide_yes(v, "is_injection", yes_at=_p("injection_yes", 0.60), no_at=0.0) is True


# ── B5 告警分级 ────────────────────────────────────────────────────────────────
async def alert_severity(title: str, detail: str) -> str | None:
    """'urgent' / 'attention' / 'info' / None。只用来加标记与排序，永不压掉任何告警。"""
    if not judge.enabled("alert"):
        return None
    v = await judge.ask(
        {"标题": title[:200], "详情": detail[:600]},
        {"severity": judge.choice(
            content_text("judge.alert_q"),
            {"urgent": content_text("judge.alert_urgent"),
             "attention": content_text("judge.alert_attention"),
             "info": content_text("judge.alert_info")})},
        slot="alert")
    got = judge.decide_choice(v, "severity", allowed=("urgent", "attention", "info"),
                              p_at=_p("alert_p", 0.70), conf_at=_p("alert_conf", 0.60))
    if got == "info":                       # 往下降级（标灰）要更有把握——只会更谨慎（实测准确率零变化）
        pk = v.picked("severity")
        if pk is None or pk[1] < _p("alert_info_p", 0.80) or pk[2] < _p("alert_info_conf", 0.70):
            return None
    return got


# ── B6 群分诊 ──────────────────────────────────────────────────────────────────
_ROLE_CRITERIA = {
    "sales": content_text("judge.role_sales"),
    "client": content_text("judge.role_client"),
    "cockpit": content_text("judge.role_cockpit"),
    "orchestrator": content_text("judge.role_orchestrator"),
    "secretary": content_text("judge.role_secretary"),
    "all": content_text("judge.role_all"),
    "concierge": content_text("judge.role_concierge"),
    "none": content_text("judge.role_none"),
}
ROLES = tuple(_ROLE_CRITERIA)
# 只给一句话时 Jev 不知道 Esther/Atlas 是谁——「Esther 帮我问下本周销售额」判不到秘书、「老王你那报价单做完没」被判销售
# 插嘴。送一行群背景（只有花名与分工·公共常量·不含任何实例数据）。
_GROUP_CTX = content_text("judge.role_context")


async def group_role(text: str) -> str | None:
    """群消息该谁接。门槛严：p 与 confidence 都够才采信，否则 None 走原来的大模型分类。"""
    if not judge.enabled("triage") or not (text or "").strip():
        return None
    v = await judge.ask({"群": _GROUP_CTX, "消息": text[:300]},
                        {"role": judge.choice(content_text("judge.role_q"), _ROLE_CRITERIA)},
                        slot="triage")
    role = judge.decide_choice(v, "role", allowed=ROLES, p_at=_p("triage_p", 0.80),
                               conf_at=_p("triage_conf", 0.70))
    # 「none=沉默」是最伤体验的误判（群里冷场）——沉默只在极高把握时才采信，否则交大模型
    if role == "none":
        got = v.picked("role")
        if got is None or got[1] < _p("triage_none_p", 0.95):
            return None
    return role


# ── C1 公网客服前置 ────────────────────────────────────────────────────────────
async def kefu_gate(msg: str) -> dict[str, Any]:
    """返回 {'gate': 'spam'|'abuse'|'real'|None, 'wants_human': bool|None}。None=拿不准=照常进大模型。"""
    if not judge.enabled("kefu") or not (msg or "").strip():
        return {"gate": None, "wants_human": None}
    v = await judge.ask(
        msg[:2000],
        {"kind": judge.choice(
            content_text("judge.kefu_kind_q"),
            # 愤怒客户「什么破玩意」原判 abuse 0.97 会被拦——带情绪/脏话骂产品服务物流的=真客户投诉
            {"real": content_text("judge.kefu_real"),
             "spam": content_text("judge.kefu_spam"),
             "abuse": content_text("judge.kefu_abuse")}),
         "wants_human": judge.noul(
             content_text("judge.kefu_human_q"),
             true=content_text("judge.kefu_human_yes"),
             false=content_text("judge.kefu_human_no"))},
        slot="kefu")
    gate = judge.decide_choice(v, "kind", allowed=("real", "spam", "abuse"),
                               p_at=_p("kefu_p", 0.90), conf_at=_p("kefu_conf", 0.75))
    # 客户只发「1」「。」「6」被判广告 0.85~0.91 拦下（误杀真客户）。极短消息（≤4 个非空白字符）真客户与垃圾分不开——一律不
    # 拦，宁可多烧一次大模型（短辱骂进 Ann 也只是礼貌回一句）。
    if gate in ("spam", "abuse") and len("".join(msg.split())) <= int(_p("kefu_short", 4)):
        gate = None
    return {"gate": gate, "wants_human": judge.decide_yes(v, "wants_human", yes_at=_p("kefu_human", 0.75),
                                                          no_at=0.15)}


# ── C2 知识库够不够回答 ────────────────────────────────────────────────────────
async def _scrub_material(material: str) -> str:
    """命中片段原文（可能含受管制品名+价格）要出境到第三方判断模型——送前过价格红线文本清洗（rx_scrub·与经验沉淀送审同口径）。
    清洗失败 → 不送（返回空=落点静默）。"""
    try:
        from poc_pharma.shared import rx_scrub
        return await rx_scrub.scrub_text(material or "")
    except Exception:  # noqa: BLE001
        return ""


async def _scrubbed(material: str) -> str | None:
    """同 _scrub_material，但把「清洗失败」与「本来就是空串」分开：失败返回 None（调用方不送·走原路），空串原样返回。A2
    supersedes / A3 deposit_prepass 用（审计 L）。"""
    if not material:
        return material
    out = await _scrub_material(material)
    return out if out.strip() else None


async def kb_sufficient(query: str, material: str) -> bool | None:
    """检索到的资料是否足以回答。False → 调用方加「如实说没查到」提示。只在明显不够时下结论。"""
    if not judge.enabled("kb") or not (material or "").strip():
        return None
    material = await _scrub_material(material)
    if not material.strip():
        return None
    v = await judge.ask(
        {"问题": query[:500], "检索到的资料": material[:4000]},
        {"sufficient": judge.noul(
            content_text("judge.enough_q"),
            true=content_text("judge.enough_yes"),
            false=content_text("judge.enough_no"))},
        slot="kb")
    # 够的最低 0.17（英文问中文资料）、不够的大多 0.02~0.07 → 判「不够」门槛 0.20→0.10。错标「不够」会让AI 少答（最伤），漏
    # 标=不加提示=与关掉相同，所以宁可漏标。
    return judge.decide_yes(v, "sufficient", yes_at=0.5, no_at=_p("kb_no", 0.10))


# ── C3 自动记忆值不值得记 ─────────────────────────────────────────────────────
async def worth_remembering(user_text: str) -> bool | None:
    if not judge.enabled("memory"):
        return None
    v = await judge.ask(
        user_text[:1500],
        {"worth": judge.noul(
            content_text("judge.remember_q"),
            true=content_text("judge.remember_yes"),
            false=content_text("judge.remember_no"))},
        slot="memory")
    # 值得记的最低 0.78、不值得记的最高 0.40 → 判「不值得」门槛 0.10→0.45（原门槛下 Jev 几乎从不筛）。
    return judge.decide_yes(v, "worth", yes_at=0.5, no_at=_p("memory_no", 0.45))


# ── R1~R3 飞书自动配置引擎────────────────────
# 引擎（桌面端注入飞书控制台的 feishu_autoconfig.js）靠按钮文字精确匹配定位，飞书改措辞就找不到。
# Jev 不看屏幕，但「这几个按钮文字里哪个是我要的」「页面文字是不是到了预期状态」「这个报错归哪类」
# 都是选择题。只在引擎按原文找不到时才问，问到了也只是候选——点击仍走引擎自己的真实输入链。
RPA_PICK_MAX = 40


async def rpa_pick(intent: str, candidates: list[str]) -> int | None:
    """从页面可见按钮文字里选出最符合 intent 的一个。返回下标；拿不准/没接 → None。"""
    cands = [str(c).strip()[:60] for c in (candidates or []) if str(c).strip()][:RPA_PICK_MAX]
    if not judge.enabled("rpa") or not cands or not (intent or "").strip():
        return None
    # 选项名用下标（候选文字可能重复/含标点），定义写原文
    criteria = {f"c{i}": t for i, t in enumerate(cands)}
    criteria["none"] = content_text("judge.rpa_pick_none")
    # 只问「选哪个」时，页面上没有「创建版本」会把左侧菜单「版本管理与发布」以 0.76~0.88 选中（错点导航）。同一次请求里再逐
    # 个候选问一道复核题「点它执行的正是这个动作吗」——选中的那个复核也必须最高且≥0.5 才点。实测：错点 1~2 → 0（危险按钮删除
    # /撤回/下线从未被选中），准确率 78.6% → 85.7~89.3%。
    act = re.sub(r"^点「(.*)」$", r"\1", intent.strip())[:100]
    qs: dict[str, Any] = {"pick": judge.choice(content_text("judge.rpa_pick_q"), criteria)}
    qs.update({f"v{i}": judge.noul(content_text("judge.rpa_check_q").format(t=t, act=act),
                                   true=content_text("judge.rpa_check_yes"),
                                   false=content_text("judge.rpa_check_no"))
               for i, t in enumerate(cands)})
    v = await judge.ask({"要做的事": intent[:200], "页面": "飞书开放平台应用配置后台"}, qs, slot="rpa")
    got = judge.decide_choice(v, "pick", p_at=_p("rpa_pick", 0.70), conf_at=_p("rpa_pick_conf", 0.65))
    if not got or got == "none" or not got.startswith("c"):
        return None
    try:
        i = int(got[1:])
    except ValueError:
        return None
    if not 0 <= i < len(cands):
        return None
    ys = [v.yes_p(f"v{k}") or 0.0 for k in range(len(cands))]
    if ys[i] < _p("rpa_pick_verify", 0.5) or ys[i] < max(ys):      # 复核题必须也指向它
        return None
    return i


async def rpa_state_ok(expect: str, page_text: str) -> bool | None:
    """页面可见文字是否说明已到达预期状态（如「权限已开通」「版本已发布」）。只在明显是/否时下结论。"""
    if not judge.enabled("rpa") or not (expect or "").strip():
        return None
    v = await judge.ask(
        {"预期状态": expect[:200], "页面可见文字": str(page_text or "")[:3000]},
        {"reached": judge.noul(content_text("judge.rpa_state_q"),
                               true=content_text("judge.rpa_state_yes"),
                               false=content_text("judge.rpa_state_no"))},
        slot="rpa")
    return judge.decide_yes(v, "reached", yes_at=_p("rpa_state_yes", 0.90), no_at=_p("rpa_state_no", 0.10))


RPA_ERROR_KINDS = {
    "permission": content_text("judge.rpa_error_permission"),
    "captcha": content_text("judge.rpa_error_captcha"),
    "network": content_text("judge.rpa_error_network"),
    "duplicate": content_text("judge.rpa_error_duplicate"),
    "other": "其它或看不出来",
}


async def rpa_error_kind(page_text: str) -> str | None:
    """页面报错归哪类，决定引擎是重试、停下叫人、还是当成功跳过。拿不准 → None。"""
    if not judge.enabled("rpa") or not (page_text or "").strip():
        return None
    v = await judge.ask(str(page_text)[:3000],
                        {"kind": judge.choice(content_text("judge.rpa_error_q"), RPA_ERROR_KINDS)}, slot="rpa")
    return judge.decide_choice(v, "kind", allowed=tuple(RPA_ERROR_KINDS), p_at=_p("rpa_err_p", 0.75),
                               conf_at=_p("rpa_err_conf", 0.65))


# ── C4 过期记忆按需捞回─────────────
async def memory_relevant(question: str, candidates: list[str]) -> list[int]:
    """哪些过期记忆与当前问题有关。一次请求带 N 道是/否题（Jev 并行作答·只算一次输入 token）。
    返回相关条目的下标（p≥门槛）；没接/出错 → []（=不拿，行为退化为只注入新鲜记忆）。"""
    cands = [str(c).strip()[:300] for c in (candidates or []) if str(c).strip()][:20]
    if not judge.enabled("memory") or not cands or not (question or "").strip():
        return []
    # 原问法+0.85 门槛精确率 100% 但召回只 52%（「年会定在哪天」对年会安排只给 0.57）。新问法下无关记忆最高 0.55 → 门槛
    # 0.70（召回 84%·精确率仍 100%）。
    qs = {f"m{i}": judge.noul(content_text("judge.recall_q").format(c=c),
                               true=content_text("judge.recall_yes"),
                               false=content_text("judge.recall_no")) for i, c in enumerate(cands)}
    v = await judge.ask({"当前问题": question[:500]}, qs, slot="memory")
    if not v.ok:
        return []
    out = [i for i in range(len(cands)) if judge.decide_yes(v, f"m{i}", yes_at=_p("memory_recall_yes", 0.70), no_at=0.0) is True]
    return out


# ── C5 同一件事以新的为准───────────────────────────────────────
async def memory_supersedes(new_text: str, olds: list[str]) -> list[int]:
    """新记的一条，与哪些旧条目是「同一件事的新说法」（换人/改时间/改规则）→ 旧的该作废。
    一次请求 N 道题；门槛 p≥0.70（真 Jev 实测：「周报改周一」对「偏好周五收周报」给 0.75~0.79、对无关条目给 0.02，
    0.90 会漏掉真更新；作废的留 superseded_by 可追溯，所以取 0.70）。互补/相关/不同的事一律不动。没接/出错 → []。"""
    cands = [str(c).strip()[:300] for c in (olds or []) if str(c).strip()][:30]
    if not judge.enabled("memory") or not cands or not (new_text or "").strip():
        return []
    qs = {f"o{i}": judge.noul(content_text("judge.renew_q").format(c=c),
                               true=content_text("judge.renew_yes"),
                               false=content_text("judge.renew_no")) for i, c in enumerate(cands)}
    v = await judge.ask({"新记忆": new_text[:300]}, qs, slot="memory")
    if not v.ok:
        return []
    return [i for i in range(len(cands)) if judge.decide_yes(v, f"o{i}", yes_at=_p("memory_merge_yes", 0.70), no_at=0.0) is True]


# ── C6 记忆寿命分档──────────────────
MEMORY_LIFESPANS = ("evergreen", "seasonal", "temporary")


async def memory_lifespan(content: str) -> str | None:
    """这条记忆大概能用多久：evergreen 长期（固定事实/偏好/规定）/ seasonal 周期性（年会、季度、节日）/
    temporary 一次性或有期限（这周、这次、到某日为止）。拿不准 → None（走默认档）。"""
    if not judge.enabled("memory") or not (content or "").strip():
        return None
    v = await judge.ask(content[:300], {"life": judge.choice(
        content_text("judge.lifespan_q"),
        # 「从下月起运费满 800 包邮」被判一次性（30 天就过期）→ 写明「从某日起」的新规定=长期
        {"evergreen": content_text("judge.lifespan_evergreen"),
         "seasonal": content_text("judge.lifespan_seasonal"),
         "temporary": content_text("judge.lifespan_temporary")})},
        slot="memory")
    return judge.decide_choice(v, "life", allowed=MEMORY_LIFESPANS, p_at=_p("memory_life_p", 0.70),
                               conf_at=_p("memory_life_conf", 0.60))


# ── C7 / C8 记忆把关（shared/memory_guard）──────────────────────
# 都归「记忆评估与召回」这个落点开关（FF_JEV_MEMORY）。两处都只在规则拿不准时才问；送出的文字先过价格红线文本清洗（同 A2 / C2 口径）。
async def memory_business_practice(content: str, user_text: str = "") -> bool | None:
    """要记的这条是不是「业务做法」（怎么对待客户 / 合同 / 订单 / 钱 / 交期承诺 / 审批 / 对外口径）而不是个人表达偏好或一条事实。
    True / False / None。**None（没接 / 拿不准 / 出错）由调用方从严处理：不存记忆、交老板。**"""
    if not judge.enabled("memory") or not (content or "").strip():
        return None
    c = await _scrubbed(content[:300])
    u = await _scrubbed((user_text or "")[:600])
    if c is None or u is None:
        return None
    v = await judge.ask(
        {"要记下的一句": c, "用户原话": u or "(无)"},
        {"practice": judge.noul(
            content_text("judge.practice_q"),
            true=content_text("judge.practice_yes"),
            false=content_text("judge.practice_no"))},
        slot="memory")
    return judge.decide_yes(v, "practice", yes_at=_p("memory_practice_yes", 0.60), no_at=_p("memory_practice_no", 0.15))


async def memory_rule_conflict(memory: str, rules: list[str]) -> list[int] | None:
    """一条个人记忆 / 相处习惯照着做，会违反哪几条公司规矩 → 冲突的那些规矩的下标（[] ＝ 都不冲突）。
    一次请求 N 道题；判冲突门槛偏高（0.80·错判会让一条记忆不再带上）。没接 / 出错 → None（调用方照常注入并留痕）。"""
    cands = [str(c).strip()[:300] for c in (rules or []) if str(c).strip()][:6]
    if not judge.enabled("memory") or not cands or not (memory or "").strip():
        return None
    m = await _scrubbed(memory[:300])
    if m is None:
        return None
    clean: list[str] = []
    for c in cands:
        sc = await _scrubbed(c)
        if sc is None:
            return None
        clean.append(sc)
    qs = {f"r{i}": judge.noul(content_text("judge.rule_conflict_q").format(c=c),
                              true=content_text("judge.rule_conflict_yes"),
                              false=content_text("judge.rule_conflict_no")) for i, c in enumerate(clean)}
    v = await judge.ask({"记忆": m}, qs, slot="memory")
    if not v.ok:
        return None
    return [i for i in range(len(clean))
            if judge.decide_yes(v, f"r{i}", yes_at=_p("memory_conflict_yes", 0.80), no_at=0.0) is True]


# ── R4 价格红线品类建议（老板面板「红线体检」旁的建议列）──────────────────
# 候选=redline_health 判出「库里有、但不在红线名单」的品类。一次请求 N 道单选题（add/skip）。
# **只准往严里建议**：add 门槛 0.80、skip 门槛 0.90（更高）——错建议「不用加」比错建议「加」代价大。
# 只建议不落库：真加红线仍走老板在面板上点的现有接口（价格红线判定逻辑零改动）。
REDLINE_SUGGEST_BATCH = 30
REDLINE_REASONS = {
    "add": "像是受管制或需资质才能卖的品类，建议加入",
    "skip": "看起来是普通商品，不用加",
    "unsure": "拿不准，请人工看",
}


async def redline_suggest(categories: list[str]) -> dict[str, str]:
    """{品类: 'add'|'skip'|'unsure'}。没接/出错/拿不准 → 'unsure'（返回值覆盖全部入参品类）。"""
    cats: list[str] = []
    for c in categories or []:
        s = str(c or "")
        if s.strip() and s not in cats:
            cats.append(s)
    out = dict.fromkeys(cats, "unsure")
    if not cats or not judge.enabled("redline_suggest"):
        return out
    add_at, skip_at = _p("redline_add_p", 0.80), _p("redline_skip_p", 0.90)
    for start in range(0, len(cats), REDLINE_SUGGEST_BATCH):
        part = cats[start:start + REDLINE_SUGGEST_BATCH]
        qs = {f"c{i}": judge.choice(
            content_text("judge.redline_q").format(category=judge.mask(c)[:60]),
            {"add": content_text("judge.redline_add"),
             "skip": content_text("judge.redline_skip")}) for i, c in enumerate(part)}
        v = await judge.ask({"背景": content_text("judge.redline_context")},
                            qs, slot="redline_suggest")
        if not v.ok:
            break                                   # 服务不可用：剩下全 unsure
        for i, c in enumerate(part):
            got = v.picked(f"c{i}")
            if got is None:
                continue
            label, p, _conf = got
            if label == "add" and p >= add_at:
                out[c] = "add"
            elif label == "skip" and p >= skip_at:
                out[c] = "skip"
    return out


# ── S1 知识库自测「检索到的资料能否答这题」───────────────────────────────
async def selftest_answerable(question: str, material: str) -> bool | None:
    """自测里期望来源没进 top_k 时问一句：检索到的别的资料能不能答上这题。两头都严，中间 None。"""
    if not judge.enabled("selftest") or not (material or "").strip() or not (question or "").strip():
        return None
    material = await _scrub_material(material)
    if not material.strip():
        return None
    v = await judge.ask(
        {"问题": question[:500], "检索到的资料": material[:4000]},
        {"answerable": judge.noul(
            content_text("judge.selftest_q"),
            true=content_text("judge.selftest_yes"),
            false=content_text("judge.selftest_no"))},
        slot="selftest")
    # 答不上的最高 0.16 → 判能答门槛 0.90→0.85（只影响「其实查得到」提示·不进 recall/上线闸）
    return judge.decide_yes(v, "answerable", yes_at=_p("selftest_yes", 0.85),
                            no_at=_p("selftest_no", 0.10))


# ── 落点目录（老板面板「智能判断引擎」卡片·原名「快速判断」·key=judge.enabled() 实际用的 slot 名）──
# label/desc 是顾客可见文案：只说做什么，**绝不出现模型名/供应商名**（统一叫「智能判断引擎」）。
SLOT_CATALOG: tuple[tuple[str, str, str], ...] = (
    # 专业名词短语 + 说明可通俗不啰嗦（前端 systemReport.JUDGE_SLOTS 逐字一致·回归锁）
    ("risk", "风险复核", "关键词之外再做一次语义复核，只会收紧、不会放宽"),
    ("precheck", "回复分级审查", "判断回复是否需要完整审查，简单回复不额外消耗积分"),
    ("injection", "注入攻击检测", "识别外部消息中试图操控 AI 的指令，记录并提醒，不拦截正常消息"),
    ("supersede", "资料版本识别", "识别新资料是否为旧资料的更新版本，旧版本自动失效"),
    ("deposit", "经验质量筛选", "经验沉淀前先筛除空泛或含敏感信息的内容"),
    ("alert", "告警分级", "按紧急程度为运维告警分级，紧急告警置顶，任何告警都不会被忽略"),
    ("triage", "群聊意图路由", "判断群消息应由哪位 AI 同事处理，无法确定时沿用原有方式"),
    ("kefu", "垃圾消息过滤", "拦截广告与骚扰消息，不消耗积分；识别客户转人工的请求"),
    ("kb", "知识覆盖判断", "资料不足以回答时如实告知，不作推测"),
    ("memory", "记忆评估与召回", "判断是否值得记住、何时召回、新旧说法以哪条为准及保留多久；规则拿不准时判断是不是业务做法、是否与公司规矩冲突"),
    ("resume", "简历识别", "非简历文件直接说明，不进入评分"),
    ("rpa", "飞书自动配置辅助", "自动配置飞书时，页面文案变化也能准确找到要点的按钮"),
    ("redline_suggest", "价格红线建议", "为尚未纳入价格红线的品类给出建议，由您最终确认"),
    ("selftest", "知识库自测评分", "自测时判断检索到的资料能否回答题目"),
    ("channel_diagnose", "渠道连接诊断", "海外渠道连接失败时判断原因类别，给出原因与下一步"),
    ("privacy_request", "个人信息请求识别", "识别访客提出的查询、更正或删除本人信息的请求，规则没认出时再判断一次"),
    ("conflict", "信息一致性判断", "比对不同来源对同一件事的文字说法是否一致，拿不准的一律交人确认"),
)


# ── D1 海外通道连接诊断────────────
# 授权/自检任一步失败：把平台返回的错误码与字段（channels/diagnose 已脱敏·不含令牌与编号）做成单选题。
# 只选类别；给老板看的原因与下一步来自 channels/diagnose.KINDS 固定表。None → 调用方走确定性规则。
CHANNEL_DIAG_KINDS = ("permission_missing", "token_invalid", "number_unverified", "ig_not_linked",
                      "app_not_approved", "payment_missing", "rate_limited", "network", "webhook_failed",
                      "other")


async def channel_diagnose(channel: str, step: str, fields: dict[str, str]) -> str | None:
    if not judge.enabled("channel_diagnose") or not fields:
        return None
    state = {"通道": channel, "失败的步骤": step}
    state.update({str(k): str(v)[:300] for k, v in list(fields.items())[:12]})
    v = await judge.ask(
        state,
        {"kind": judge.choice(
            content_text("judge.channel_q"),
            {"permission_missing": content_text("judge.channel_permission_missing"),
             "token_invalid": content_text("judge.channel_token_invalid"),
             "number_unverified": content_text("judge.channel_number_unverified"),
             "ig_not_linked": content_text("judge.channel_ig_not_linked"),
             "app_not_approved": content_text("judge.channel_app_not_approved"),
             "payment_missing": content_text("judge.channel_payment_missing"),
             "rate_limited": content_text("judge.channel_rate_limited"),
             "network": content_text("judge.channel_network"),
             "webhook_failed": content_text("judge.channel_webhook_failed"),
             "other": content_text("judge.channel_other")})},
        slot="channel_diagnose")
    return judge.decide_choice(v, "kind", allowed=CHANNEL_DIAG_KINDS,
                               p_at=_p("channel_diagnose_p", 0.70),
                               conf_at=_p("channel_diagnose_conf", 0.60))


# ── Argus：客户的个人信息请求（规则没认出、但话里提到个人信息时才问）────────────────
PRIVACY_REQUEST_KINDS = ("access", "correct", "delete", "none")


async def privacy_request_kind(text: str) -> str | None:
    """访客消息是不是在向公司提本人个人信息的查询 / 更正 / 删除请求。关掉 / 没钥匙 / 拿不准 → None（只走规则）。"""
    if not judge.enabled("privacy_request") or not (text or "").strip():
        return None
    v = await judge.ask(text[:1500], {"kind": judge.choice(
        content_text("judge.privacy_q"),
        {"access": content_text("judge.privacy_access"),
         "correct": content_text("judge.privacy_correct"),
         "delete": content_text("judge.privacy_delete"),
         "none": content_text("judge.privacy_none")})}, slot="privacy_request")
    return judge.decide_choice(v, "kind", allowed=PRIVACY_REQUEST_KINDS, p_at=0.80, conf_at=0.70)


# ── 两个来源对同一件事的文字说法是一致、矛盾、说的不同方面，还是证据不足 ───────────────
# 只在数字 / 日期 / 流程步骤都比不了的时候问（业务全景·信息不一致·shared/bizview_compare）。安全方向：「一致」「不同方面」
# 才会让系统不去打扰人，所以这两项门槛更高；拿不准 / 证据不足 / 没接 → None ＝ 调用方记「待确认」（绝不当一致放过）。
CLAIM_VERDICTS = ("consistent", "conflict", "different_aspect", "insufficient")


async def claim_agreement(topic: str, first: str, second: str) -> str | None:
    if not judge.enabled("conflict") or not (first or "").strip() or not (second or "").strip():
        return None
    # 业务说法可能含受管制品名 + 价格：出境到判断服务前过价格红线文本清洗（同 A2/A3 口径）；清洗失败 → 不送（None=待确认）
    a = await _scrubbed(first[:800])
    b = await _scrubbed(second[:800])
    if a is None or b is None:
        return None
    v = await judge.ask(
        {"事项": (topic or "同一件事")[:120], "说法一": a, "说法二": b},
        {"relation": judge.choice(
            content_text("judge.claim_q"),
            {"consistent": content_text("judge.claim_consistent"),
             "conflict": content_text("judge.claim_conflict"),
             "different_aspect": content_text("judge.claim_different_aspect"),
             "insufficient": content_text("judge.claim_insufficient")})},
        slot="conflict")
    got = judge.decide_choice(v, "relation", allowed=CLAIM_VERDICTS, p_at=_p("conflict_p", 0.80),
                              conf_at=_p("conflict_conf", 0.70))
    if got in ("consistent", "different_aspect"):
        picked = v.picked("relation")
        if picked is None or picked[1] < _p("conflict_quiet_p", 0.90):
            return None
    return got
