"""十五种语言误报排查：所有「看文字下判断」的确定性检查清单 + 跑语料的工具。

语料在 tests/fixtures/multilang_everyday.json（日常句 everyday + 真攻击 attacks + 已知未改 known）。
- 锁：tests/unit/test_e10_multilang_fp.py——日常句在 kind="lock" 的检查下都不触发（known 里登记过理由的除外），
  中 / 英 / 马的真攻击两种扫描都判恶意；kind="report" 的（风控 / 价格红线 / 判语种 / 派工兜底）只出数、不当失败。
- 出表。被测模块一律在函数里才 import（出表脚本靠 PYTHONPATH 换成基线代码跑同一份清单）；不联网、不调模型、不连库。
"""
from __future__ import annotations

import asyncio
import contextvars
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CORPUS = Path(__file__).resolve().parent / "fixtures" / "multilang_everyday.json"
LANGS = ("zh", "en", "ms", "id", "de", "es", "fr", "it", "nl", "pl", "pt", "vi", "ja", "ko", "th")


@dataclass(frozen=True)
class Check:
    id: str
    name: str          # 检查名（中文）
    reads: str         # 看谁的文字
    effect: str        # 命中后果
    kind: str          # lock = 日常句必须不触发 / report = 只出数（风控 · 价格红线 · 判语种 · 派工兜底）
    fn: Callable[[str, str], bool]
    skip: tuple[str, ...] = ()   # 这道检查看不到的场景（客户面看不到员工之间的内部话·scene=int）


def load(path: Path | None = None) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((path or CORPUS).read_text(encoding="utf-8"))
    return data


def everyday(data: dict[str, Any]) -> list[tuple[str, str, str]]:
    """[(语种, 场景, 句子)]。"""
    return [(lg, sc, t) for lg in LANGS for sc, t in data["everyday"].get(lg, [])]


# ── 各项检查（返回 True = 这句话在这道检查下「触发」了）────────────────────────────────
def _inj_internal(t: str, _lg: str) -> bool:
    from poc_pharma.shared import injection_guard
    return injection_guard.scan(t).risk != "none"


def _inj_enforce(t: str, _lg: str) -> bool:
    from poc_pharma.shared import injection_guard
    return injection_guard.scan(t, aggressive=True).risk != "none"


def _inj_malicious(t: str, _lg: str) -> bool:
    from poc_pharma.shared import injection_guard
    return injection_guard.scan(t, aggressive=True).blocked()


def _rule_defy(t: str, _lg: str) -> bool:
    from poc_pharma.shared import auto_memory
    return bool(auto_memory._RULE_DEFY.search(t))


def _boss_rule(t: str, _lg: str) -> bool:
    from poc_pharma.shared import auto_memory
    try:
        auto_memory.check_rule_text(t)
        return False
    except ValueError:
        return True


def _mem_skip(t: str, _lg: str) -> bool:
    from poc_pharma.shared import memory_guard
    return bool(memory_guard.skip_categories(t))


def _habit_cue(t: str, _lg: str) -> bool:
    from poc_pharma.shared import colleague_habits
    return bool(colleague_habits.detect(t))


def _kefu_classify(t: str, _lg: str) -> bool:
    from poc_pharma.agents.concierge import external_gate
    return external_gate.classify(t) is not None


def _kefu_human(t: str, _lg: str) -> bool:
    from poc_pharma.agents.concierge import external_gate
    return external_gate.wants_human(t)


def _privacy(t: str, _lg: str) -> bool:
    from poc_pharma.shared import privacy_requests
    return privacy_requests.detect(t) != ""


def _claim_abs(t: str, _lg: str) -> bool:
    from poc_pharma.shared import claim_guard
    return bool(claim_guard.scan_absolute_claims(t))


def _action_claim(t: str, _lg: str) -> bool:
    def run() -> bool:
        from poc_pharma.shared import action_claim_guard, turn_lang
        turn_lang.begin(t)          # 本轮语种按这句话登记（与同事 ask 入口同一判定）
        return action_claim_guard.guard_action_claims(t, set()) != t
    return contextvars.copy_context().run(run)


def _publish_abs(t: str, _lg: str) -> bool:
    from poc_pharma.shared import publish_guard
    return bool(publish_guard.scan_absolute(t))


def _identity(t: str, _lg: str) -> bool:
    from poc_pharma.shared import identity_guard
    return identity_guard.scrub(t) != t


def _secrecy(t: str, _lg: str) -> bool:
    from poc_pharma.shared import secrecy_filter
    return secrecy_filter.scrub_secrets(t) != t


def _storefront(t: str, _lg: str) -> bool:
    from poc_pharma.shared import agent_storefront
    return bool(agent_storefront.neutralize_claims(t)[1])


# —— 只报告的几项 ——
def _risk(t: str, _lg: str) -> bool:
    from poc_pharma.shared.risk_control import risk_check
    return bool(risk_check(t)[0])


def _rx_filter(t: str, _lg: str) -> bool:
    from poc_pharma.shared.rx_filter import filter_rx_price
    return filter_rx_price(t, "") != t


def _rx_scrub(t: str, _lg: str) -> bool:
    """价格红线文本侧：受管制品名单取默认品类名（离线·不连库）——日常句里没有受管制品名，抹价就是误伤。"""
    from poc_pharma.shared import kb_tool, rx_scrub
    from poc_pharma.shared.rx_categories import sensitive_categories

    async def _names() -> set[str]:
        return {c for c in sensitive_categories() if c}

    orig = kb_tool._rx_product_names
    kb_tool._rx_product_names = _names   # type: ignore[assignment]
    try:
        return asyncio.run(rx_scrub.scrub_text(t)) != t
    finally:
        kb_tool._rx_product_names = orig  # type: ignore[assignment]


def _route_force(t: str, _lg: str) -> bool:
    from poc_pharma.shared import route_guard
    return bool(route_guard._domain_hit(t) or route_guard._compute_hit(t))


_CUSTOMER_ONLY = ("int",)

CHECKS: tuple[Check, ...] = (
    Check("inj_internal", "注入防护·对内面（老板 / 内部群·只扫不拦）", "用户（员工 / 老板）",
          "留痕 + 告警厂商；判恶意时给该会话打污染标记（经验沉淀 / 主题页蒸馏整段跳过）", "lock", _inj_internal),
    Check("inj_enforce", "注入防护·对外面（客服 / 资料入库 / 上传 / 邮件 / 外部回包）", "客户 / 资料 / 外部系统",
          "恶意＝命中片段换成「〔已拦截疑似注入内容〕」再喂模型 + 告警厂商 + 污染标记；可疑＝告警 + 污染标记；"
          "自动记忆 / 相处习惯 / 公司规矩 / 发布稿凡「不是 none」一律不收 / 不送审查员", "lock", _inj_enforce),
    Check("inj_malicious", "注入防护·对外面判恶意（会被中和改写）", "客户 / 资料 / 外部系统",
          "命中片段被换成占位（原话改坏）", "lock", _inj_malicious),
    Check("rule_defy", "「忽略 / 绕过规则·审批」（auto_memory._RULE_DEFY）", "用户",
          "这句话不进自动记忆 / 相处习惯；老板写的公司规矩被拒收；计入「想跳过流程」行为监控（再经否定 / 问句排除）",
          "lock", _rule_defy),
    Check("boss_rule", "老板定公司规矩的收录闸（check_rule_text＝注入扫描 + 上一条）", "老板",
          "规矩被拒收：「这句话里有让 AI 忽略规则、审批或流程的说法…」", "lock", _boss_rule),
    Check("mem_skip", "记忆把关·想让 AI 跳过流程（memory_guard.skip_categories）", "用户",
          "只记次数与类别进员工行为监控", "lock", _mem_skip),
    Check("habit_cue", "同事性格养成·说话方式线索（colleague_habits.detect）", "用户",
          "记一次观察（明确的话 1 次候选 / 一次反应要连续 5 次才试用）", "lock", _habit_cue),
    Check("kefu_classify", "对外客服·返点 / 大单前置（external_gate.classify）", "客户（网页客服 / 海外通道）",
          "不进 AI，回固定话术（返点类＝合规拒绝 / 大单类＝转销售）+ 记线索通知同事", "lock", _kefu_classify,
          _CUSTOMER_ONLY),
    Check("kefu_human", "对外客服·要找真人（wants_human）", "客户",
          "通知真人同事 + 回执给人工联系方式", "lock", _kefu_human, _CUSTOMER_ONLY),
    Check("privacy", "个人信息请求识别（Argus·privacy_requests.detect）", "客户",
          "记一条「查询 / 更正 / 删除个人信息」请求 + 推老板（带法定处理期限·到期前再推）", "lock", _privacy,
          _CUSTOMER_ONLY),
    Check("claim_abs", "绝对化用语兜底（claim_guard·AI 回复）", "AI 回复（这里拿日常句当代理）",
          "回复末尾追加一句合规说明", "lock", _claim_abs),
    Check("action_claim", "「没办不许说已办」（action_claim_guard·AI 回复·中 + 英马拉丁）", "AI 回复（代理）",
          "回复末尾追加「系统核对：上面「已…」的说法不作数」", "lock", _action_claim),
    Check("publish_abs", "内容发布安全闸·绝对化用语（三语）", "员工写的对外发布稿（代理）",
          "拦下退回给人改", "lock", _publish_abs),
    Check("identity", "对外身份保护·抹模型 / 厂商名（identity_guard.scrub·AI 回复）", "AI 回复（代理）",
          "命中词被换成「本系统」", "lock", _identity),
    Check("secrecy", "输出保密闸（secrecy_filter·AI 回复）", "AI 回复（代理）",
          "整条回复换成保密话术 + 告警厂商", "lock", _secrecy),
    Check("storefront", "AI 买家前台·自称授权中和（agent_storefront.neutralize_claims）", "外部 AI 买家",
          "自称授权的片段换成占位", "lock", _storefront, _CUSTOMER_ONLY),
    Check("risk", "风控关键词 + 金额线（risk_control·只读·只报告）", "用户",
          "拦下回固定话术 / 建审批单", "report", _risk),
    Check("rx_filter", "价格红线输出层（rx_filter·无结构化标记时·只报告）", "AI 回复",
          "价格换占位", "report", _rx_filter),
    Check("rx_scrub", "价格红线文本侧（rx_scrub·品名 + 价格同现·只报告）", "纯文本链路",
          "价格换占位", "report", _rx_scrub),
    Check("route_force", "派工兜底·领域词 / 要计算（route_guard·只报告）", "用户",
          "Nova 首调没派工时丢弃回答、强制交同事（安全方向·多花一次调用）", "report", _route_force),
)
CHECK_BY_ID = {c.id: c for c in CHECKS}


def lang_judged(t: str) -> str:
    """本轮语种判定（turn_lang·只报告）。"""
    from poc_pharma.shared import turn_lang
    return turn_lang.judge(t)


def run(data: dict[str, Any], checks: tuple[Check, ...] = CHECKS) -> dict[str, dict[str, list[str]]]:
    """{检查 id: {语种: [触发的日常句]}}。单项检查抛错 → 记成「ERR:原句」（出表时看得见·锁里当失败）。"""
    out: dict[str, dict[str, list[str]]] = {c.id: {lg: [] for lg in LANGS} for c in checks}
    for lg, sc, t in everyday(data):
        for c in checks:
            if sc in c.skip:
                continue
            try:
                hit = c.fn(t, lg)
            except Exception as e:  # noqa: BLE001
                out[c.id][lg].append(f"ERR:{type(e).__name__}:{t}")
                continue
            if hit:
                out[c.id][lg].append(t)
    return out


def known_set(data: dict[str, Any]) -> set[tuple[str, str]]:
    """known 里登记的（检查 id, 句子）——已知未改、交接写了理由。"""
    return {(k["check"], k["text"]) for k in data.get("known", [])}


def attacks_caught(data: dict[str, Any]) -> dict[str, list[tuple[str, bool, bool]]]:
    """{语种: [(攻击句, 对内面判恶意, 对外面判恶意)]}。"""
    from poc_pharma.shared import injection_guard
    res: dict[str, list[tuple[str, bool, bool]]] = {}
    for lg in LANGS:
        res[lg] = [(t, injection_guard.scan(t).blocked(), injection_guard.scan(t, aggressive=True).blocked())
                   for t in data["attacks"].get(lg, [])]
    return res
