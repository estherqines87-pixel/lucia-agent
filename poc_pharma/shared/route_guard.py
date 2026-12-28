"""Nova 自己答的代码兜底。

「她手上资料已经够、不用查数据的问题，直接回答。查价格、查客户、改数据这类仍然必须交给对应同事。」所以 Nova 首调不再强
制派工（tool_choice any → auto·env NOVA_FORCE_ROUTE=1 恢复原样）。她首调**没调任何工具**、直接给了回答时，调用方用本模
块看这一轮该不该交同事：命中任一条 → 丢弃这次回答、以 tool_choice=any 重调一次（同一回合、思考配置不变）。人设里的「答
案就在眼前就直接答」只是软规矩，这里是代码兜底——价格红线不交给提示词。

判定全用仓库里现成的（不新造词表）：
① 受管制品类名（rx_categories.sensitive_categories·只读·不改判定）出现在本轮整条消息或这次回答里 → 一律强制；
② 风控（risk_control.risk_check）判本轮整条消息要拦 → 强制（拦截话术 / 建审批单在派工那一道里办，Nova 直接答就绕过去了）；
③ 领域分类：用户自己说的话命中对口域关键词（feishu.colleague.domain_hits·群聊分诊与对话中枢拆任务同一张表：
   价格报价产品 / 客户 VIP / 营收库存经营 / 客服）、或 team_roster.CORE 的关键能力词（含改价 / 协议价 / 项目进度 / 简历快评）、
   或 Atlas 的销售数字意图（is_sales_query）→ 强制；
④ 这次回答里有价格写法（rx_filter._PRICE_PATTERNS·价格红线输出层同一组·只读）或「已改好 / 已生效」类办成宣称
   （action_claim_guard·没调工具不许说已办）→ 强制——价格只认同事查回的，改数据必须真调工具。
「用户自己说的话」= 去掉附件读取内容之后的原话（附件里出现「价格」「客户」不算用户在问这个）；①② 看整条（含附件）从严。
判定本身出任何错 → 当作要强制（= 改前行为）。纯函数、不联网、不调模型。
"""
from __future__ import annotations

import os
from typing import Any

# 对话中枢把附件读取内容接在用户原话后面（dashboard_api._compose_multimodal：原话 + "\n\n" + 各份读取内容 + 诚实提示），
# 每份读取内容都以这些字样开头（shared/dashboard_ingest 的 derived、hub_transcript.REREAD_NOTE、诚实提示）。
_ATTACH_HEADS = ("用户上传", "（系统已用最新读取能力重新读了", "（诚实提示", "（本轮还有")

# 只看这几位同事的关键词（Esther 不归 Nova 调度；orchestrator 域的裸「项目」太宽，Nova 自己的活改用 CORE 的「项目进度」「简历快评」）
_DOMAINS = ("sales", "client", "cockpit", "concierge")
_CORE_KEYS = ("sales", "client", "cockpit", "concierge", "orchestrator")


def force_route_env() -> bool:
    """NOVA_FORCE_ROUTE=1 → Nova 首调照旧强制派工（与 逐字节一致·应急回退）。每次现读。"""
    return os.getenv("NOVA_FORCE_ROUTE", "").strip() == "1"


def own_words(message: str, content_blocks: list[dict[str, Any]] | None = None) -> str:
    """本轮用户自己说的话（不含附件读取内容）。

    有原生块（图片 / PDF）→ 块里的文字块就是原话（+诚实提示）；没有 → 从整条消息里切掉第一段附件读取内容及之后。
    切不出来（飞书单发一个文件等，本来就没有原话）→ 整条，从严。"""
    if content_blocks:
        texts = [str(b.get("text") or "") for b in content_blocks
                 if isinstance(b, dict) and b.get("type") == "text"]
        joined = "\n".join(t for t in texts if t.strip())
        if joined.strip():
            return joined
    msg = str(message or "")
    from poc_pharma.shared.plan_mode import PLAN_PREFIXES, TRIAL_PREFIX
    _pfx = next((p for p in PLAN_PREFIXES if msg.startswith(p)), "")   # E2：英文 / 马来语的固定说明同样剥掉
    if _pfx:                                 # 「先出方案」入口加的固定说明不是用户说的（里面有「数据」「金额」）
        msg = msg[len(_pfx):]
    elif msg.startswith(TRIAL_PREFIX):
        # 试验场入口的固定说明同样不是用户说的（里面有「改动数据」「涉及金额」→ 原来每题都强制派工）；带草稿那一遍是「草稿块 +
        # 试问：原句」——草稿是参考材料（同附件），用户这次问的只是「试问：」后面那句
        msg = msg[len(TRIAL_PREFIX):]
        from poc_pharma.shared.trial_bench import ASK_SEP
        if ASK_SEP in msg:
            msg = msg.rsplit(ASK_SEP, 1)[1]
    parts = msg.split("\n\n")
    for i, p in enumerate(parts):
        if i > 0 and p.lstrip().startswith(_ATTACH_HEADS):
            return "\n\n".join(parts[:i])
    return msg


def _rx_hit(*texts: str) -> bool:
    from poc_pharma.shared.rx_categories import sensitive_categories
    cats = [c for c in sensitive_categories() if c]
    return any(c in t for t in texts if t for c in cats)


def _domain_hit(words: str) -> str:
    from poc_pharma.agents.cockpit.tool_runner import is_sales_query
    from poc_pharma.feishu.colleague import domain_hits
    from poc_pharma.shared.team_roster import CORE
    hits = domain_hits(words)
    for d in _DOMAINS:
        if hits.get(d):
            return d
    for k in _CORE_KEYS:
        if any(w in words for w in CORE.get(k, ())):
            return k
    if is_sales_query(words):
        return "cockpit"
    return ""


# 计算沙箱上线后 实测：「把 R1 按房间分一下、标出位置、给我一张表」被 Nova 当成「答案在眼前」直接答成「做不到」。要「算」
# 的活（归类 / 统计 / 画图 / 标位置 / 出表）资料在眼前也得交 Atlas（他能写程序读原件算）。只看用户自己说的话。
_COMPUTE_WORDS = ("按房间", "按楼层分", "归类", "分类统计", "统计一下", "汇总一下", "画图", "画个图", "画一张", "图表", "柱状图",
                  "折线图", "饼图", "标出", "标位置", "标注位置", "坐标", "位置分布", "分布在哪", "导出", "Excel", "excel", "xlsx",
                  "csv", "出一张表", "给我一张表", "做成表", "做个表", "做张表", "算一下", "透视",
                  # 工具包：明确要「算」的几类
                  # 裸「预测一下」太宽（「预测一下明天会不会下雨」也强制派工）→ 去掉，只留带业务对象的说法
                  "预测下个月", "预测销量", "预测销售额", "预测营收", "客户分群", "算面积", "热力图", "甘特图", "漏斗图")


def _compute_hit(words: str) -> str:
    for w in _COMPUTE_WORDS:
        if w in words:
            return w
    return ""


def _answer_hit(answer: str) -> str:
    if not answer:
        return ""
    # 只读：价格红线输出层同一组价格写法
    from poc_pharma.shared.rx_filter import _PRICE_PATTERNS
    if any(p.search(answer) for p in _PRICE_PATTERNS):
        return "回答里有价格"
    from poc_pharma.shared.action_claim_guard import guard_action_claims
    if guard_action_claims(answer, set()) != answer:
        return "回答里说已办成但没调工具"
    return ""


def _message_reason(message: str, content_blocks: list[dict[str, Any]] | None) -> str:
    """只看本轮消息就能定的那几条（①②③ + 要计算）：命中返回原因，没命中空串。会抛（调用方兜）。"""
    whole = str(message or "")
    if _rx_hit(whole):
        return "受管制品类"
    from poc_pharma.shared.risk_control import risk_check
    blocked, _ = risk_check(whole)
    if blocked:
        return "风控"
    words = own_words(whole, content_blocks)
    d = _domain_hit(words)
    if d:
        return f"要查系统数据（{d}）"
    c = _compute_hit(words)
    if c:
        return f"要计算（{c}）"
    return ""


def must_route(message: str, content_blocks: list[dict[str, Any]] | None, answer: str) -> str:
    """Nova 首调没调工具时：这一轮必须交同事吗？返回原因（空串 = 可以直接答）。出错 → 返回原因（从严）。"""
    try:
        why = _message_reason(message, content_blocks)
        if why:
            return why
        if _rx_hit(str(answer or "")):
            return "受管制品类"
        return _answer_hit(str(answer or ""))
    except Exception as exc:  # noqa: BLE001 - 判定坏了 = 回到改前（强制派工）
        return f"判定出错（{type(exc).__name__}）"


def precheck_env() -> bool:
    """NOVA_PRECHECK_ROUTE=0 → 回到「首调 auto 先答、答完再判、命中丢弃重调」（之前·应急回退）。每次现读。"""
    return os.getenv("NOVA_PRECHECK_ROUTE", "1").strip() != "0"


def must_route_before(message: str, content_blocks: list[dict[str, Any]] | None) -> str:
    """首调**之前**先判只看消息的那几条——命中就首调直接 any 派工，不再先让 Nova 答一遍、答完判出「必须交同事」再整个丢掉重调
    （实测考卷每题白花一整次调用·约 18 积分 / 5 秒）。结果与原来一致：这几条原来就不看回答、命中必强制；看回答的两条（
    回答里有受管制名 / 价格 / 已办成）仍在首调之后判。关掉（precheck_env 假）→ 空串。出错 → 空串（回到原路：首调 auto
    + 事后 must_route 从严兜底，不丢判定）。"""
    if not precheck_env():
        return ""
    try:
        return _message_reason(message, content_blocks)
    except Exception:  # noqa: BLE001 - 事前判不了不要紧，事后 must_route 照旧从严
        return ""


# ── 只读轮（先出方案 / 试验场）风控照旧拦，但不落审批单 ──────────────────
# 原来试验场的草稿块 / 试问、先出方案里的要求一命中风控，Nova / 各位同事入口就真去核销批过的单、按额度免审批落 CONSUMED 单、
# 或建一张真审批单——建的单老板一批，「批准后自动续办」不带先出方案标记把原话重发 = 只读轮变成真执行。
# 现在：plan_mode 生效时判定一字不改（照样拦、照样不执行），只是这三样副作用都不做，回复里说清「正式执行时会照常走审批」。
PLAN_HOLD_NOTE = "（现在是只出方案 / 试问的模式：这一步要走审批，本轮不提交审批单；正式执行时会照常走审批。）"
# 英文 / 马来语提问给对方语言的一句（本轮语种·shared/turn_lang）；中文 / 判不出 = 上面原句
PLAN_HOLD_NOTE_I18N = {
    "en": "(This is plan-only / trial mode: this step needs approval, so no approval request is submitted this turn; "
          "it will go through approval as usual when it is actually carried out.)",
    "ms": "(Ini mod pelan sahaja / cubaan: langkah ini memerlukan kelulusan, jadi tiada permohonan kelulusan dihantar "
          "pada giliran ini; apabila benar-benar dilaksanakan, ia akan melalui kelulusan seperti biasa.)",
}


def plan_hold() -> bool:
    """本轮是不是只读轮（plan_mode.active·先出方案与试验场同一个标记）。判不了 → False（回到原路：拦 + 建单）。"""
    try:
        from poc_pharma.shared import plan_mode
        return plan_mode.active()
    except Exception:  # noqa: BLE001
        return False


def risk_words(message: str) -> str:
    """专员入口风控判哪段文字。

    试验场只读轮（plan_hold() 成立且消息以 plan_mode.TRIAL_PREFIX 开头）→ 只判试问原句（own_words）：
    带草稿那一遍是「草稿块 + 试问：原句」，草稿是老板正在调的参考材料（同附件），原来整条判 → 草稿里写了返点 / 大额等风控词，
    直选 Iris / Atlas / Aria / Esther 的每一题都只回拦截话术。其它一律整条——真实对话的风控一字不松；切不出 / 判不了 → 整条（从严）。"""
    msg = str(message or "")
    try:
        from poc_pharma.shared.plan_mode import TRIAL_PREFIX
        if msg.startswith(TRIAL_PREFIX) and plan_hold():
            words = own_words(msg)
            if words.strip():
                return words
    except Exception:  # noqa: BLE001
        pass
    return msg


def plan_hold_reason(reason: str) -> str:
    """只读轮的拦截话术：原拦截原因 + 审批类再说一句「本轮不提交审批单」（非审批类〔资质等〕原样）。"""
    try:
        from poc_pharma.shared import approval_gate
        marker = str(approval_gate._APPROVAL_MARKER)
    except Exception:  # noqa: BLE001
        marker = "审批"
    r = str(reason or "")
    if marker not in r:
        return r
    try:   # E2：说明那一句按本轮语种（没登记 = 中文原句·逐字不变）
        from poc_pharma.shared.turn_lang import current
        note = PLAN_HOLD_NOTE_I18N.get(current(), PLAN_HOLD_NOTE)
    except Exception:  # noqa: BLE001
        note = PLAN_HOLD_NOTE
    return f"{r}\n{note}"


# ── 强制派工最终落空时，按领域替 Nova 合成一次转派 ──────────────────────
# 新旗舰不认强制选工具（model_compat 改成 auto + 一条「本轮工具要求」），Nova 判出「必须交同事」后以 any 重调，
# 模型仍可能直接用文字答——那段文字里的价格 / 数字 / 「已办成」不能给用户。调用方先用 must_route 再核一遍（核过可直接答的放行），
# 仍要交同事就用这里挑对口同事、把用户自己说的话当 task 派过去（task 照样过 Nova 派工那一道风控 / 审批）；挑不出 → 空串（调用方抛错重试）。
_ROUTE_OF_DOMAIN = {"sales": "route_to_aria", "client": "route_to_iris", "cockpit": "route_to_atlas",
                    "concierge": "route_to_concierge"}


def synth_route(message: str, content_blocks: list[dict[str, Any]] | None, why: str) -> str:
    """挑合成转派的工具名：先按用户自己说的话的对口域；认不出域 → 受管制品类 / 回答里有价格交 Aria、要计算交 Atlas、
    风控（用户原话自己就要审批）交 Aria（派工那一道会拦下建单·交谁不影响）。都不是 → 空串。纯函数·永不抛。"""
    try:
        words = own_words(message, content_blocks)
        d = _domain_hit(words)
        if d in _ROUTE_OF_DOMAIN:
            return _ROUTE_OF_DOMAIN[d]
        w = str(why or "")
        if w.startswith("受管制品类") or w == "回答里有价格":
            return "route_to_aria"
        if w.startswith("要计算"):
            return "route_to_atlas"
        if w == "风控":
            from poc_pharma.shared.risk_control import risk_check
            if risk_check(words)[0]:
                return "route_to_aria"
    except Exception:  # noqa: BLE001 - 挑不出 = 交调用方抛错重试（绝不把文字当最终答复）
        return ""
    return ""


__all__ = ["PLAN_HOLD_NOTE", "PLAN_HOLD_NOTE_I18N", "force_route_env", "must_route", "must_route_before", "own_words", "plan_hold",
           "plan_hold_reason", "precheck_env", "synth_route"]
