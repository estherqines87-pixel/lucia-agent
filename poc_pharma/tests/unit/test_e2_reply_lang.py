"""E2（英文客户实测）：AI 回复里的中文残留——固定尾注 / 落款 / 兜底话术按本轮用户原话的语种出中 / 英 / 马。

铁律：
① 中文提问（以及没登记、判不出语种）= 与改前逐字节相同（下面的「中文快照」照抄改前的输出）；
② 英文 / 马来语提问：数据来源尾注、软提示、兜底话术、强制选工具落空的固定话术、只读轮说明、「没办不许说已办」纠正行、
   审查员补的那句、反问文案都给对方语言，且三种语言都无数字 / 无币种（合规锁）；
③ 本轮语种在最外层同事 ask 入口登记一次（turn_lang.scoped），Nova 进程内转派那一跳不覆盖、ask 返回即还原、并发会话互不串；
④ 人设落款三语、通用层「内部编号不念给人听」、价格红线文件一个字没动。
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import turn_lang

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"
_CJK = re.compile(r"[㐀-鿿]")
EN_Q = "Make a quote for Sample Trading Sdn Bhd: 200 cartons of facial tissue and 100 cartons of mineral water"
MS_Q = "Berapa harga tisu muka untuk 200 karton? Saya nak sebut harga untuk kedai saya"
ZH_Q = "给示例贸易出个报价：抽纸 200 箱"


@pytest.fixture(autouse=True)
def _no_turn() -> Any:
    tok, tok2 = turn_lang._LANG.set(None), turn_lang._SURE.set(False)
    yield
    turn_lang._SURE.reset(tok2)
    turn_lang._LANG.reset(tok)


def _as(lang: str) -> None:
    turn_lang._LANG.set(lang)


# ── turn_lang 判定 ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("text,want", [
    (EN_Q, "en"), (MS_Q, "ms"), (ZH_Q, "zh"),
    ("", "zh"), ("1", "zh"), ("👍", "zh"), ("？", "zh"), ("https://example.com/a", "zh"),
    ("给我看看库存\n(Please reply in English.)", "en"),
    ("给我看看库存\n(Sila balas dalam Bahasa Melayu.)", "ms"),
    ("How many cartons are left?【系统附加·本轮】当前时间：今天", "en"),
])
def test_judge(text: str, want: str) -> None:
    assert turn_lang.judge(text) == want


def test_words_of_strips_plan_prefix_and_attachments() -> None:
    from poc_pharma.shared import plan_mode
    msg = plan_mode.PLAN_PREFIX + "How many cartons are left?\n\n用户上传文件「a.pdf」内容如下：库存表"
    assert turn_lang.current(msg) == "en"
    assert turn_lang.current(plan_mode.PLAN_PREFIX_I18N["en"] + "库存还剩多少") == "zh"


def test_unregistered_is_zh_and_scoped_restores() -> None:
    assert not turn_lang.registered() and turn_lang.current() == "zh"

    class W:
        @turn_lang.scoped
        async def ask(self, message: str, session_id: str | None = None) -> str:
            return turn_lang.current()

    class Nova:
        def __init__(self) -> None:
            self.w = W()

        @turn_lang.scoped
        async def ask(self, message: str) -> tuple[str, str]:
            inner = await self.w.ask("请按英文客户的要求出报价")   # Nova 写的 task 是中文——不覆盖本轮
            return turn_lang.current(), inner

    assert asyncio.run(W().ask(EN_Q)) == "en"
    assert asyncio.run(W().ask(message=MS_Q)) == "ms"
    assert asyncio.run(Nova().ask(EN_Q)) == ("en", "en")
    assert not turn_lang.registered()          # 返回即还原


def test_refine_only_when_undetermined() -> None:
    tok = turn_lang.begin("2")                       # 只回了序号：先按中文、标「判不出」
    assert turn_lang.current() == "zh"
    turn_lang.refine(EN_Q)                           # 反问前那句原话是英文 → 改用英文
    assert turn_lang.current() == "en"
    turn_lang.refine(ZH_Q)                           # 已判得出 → 不再改
    assert turn_lang.current() == "en"
    turn_lang.end(tok)
    assert not turn_lang.registered()
    tok = turn_lang.begin("好的，就第二个")             # 中文判得出 → refine 不动
    turn_lang.refine(EN_Q)
    assert turn_lang.current() == "zh"
    turn_lang.end(tok)
    turn_lang.refine(EN_Q)                           # 本轮没登记 → 什么都不做
    assert not turn_lang.registered()


def test_replay_branches_call_refine() -> None:
    for rel in ("agents/sales/agent.py", "agents/orchestrator/agent.py"):
        src = (PKG / rel).read_text(encoding="utf-8")
        assert "turn_lang.refine(pending.original_message)" in src, rel


def test_concurrent_turns_do_not_cross() -> None:
    @turn_lang.scoped
    async def ask(message: str) -> str:
        await asyncio.sleep(0.01)
        return turn_lang.current()

    async def main() -> list[str]:
        return list(await asyncio.gather(ask(EN_Q), ask(ZH_Q), ask(MS_Q)))
    assert asyncio.run(main()) == ["en", "zh", "ms"]


def test_agents_ask_entries_are_scoped() -> None:
    from poc_pharma.agents.client.agent import PharmaClientAgent
    from poc_pharma.agents.cockpit.agent import PharmaCockpitAgent
    from poc_pharma.agents.concierge.agent import PharmaConciergeAgent
    from poc_pharma.agents.orchestrator.agent import PharmaOrchestratorAgent
    from poc_pharma.agents.sales.agent import PharmaSalesAgent
    from poc_pharma.agents.secretary.agent import PharmaSecretaryAgent
    for fn in (PharmaSalesAgent.ask, PharmaClientAgent.ask, PharmaCockpitAgent.ask, PharmaOrchestratorAgent.ask,
               PharmaSecretaryAgent.ask, PharmaConciergeAgent.ask, PharmaConciergeAgent.ask_storefront,
               PharmaConciergeAgent.ask_internal):
        assert hasattr(fn, "__wrapped__"), fn


# ── E2-1 数据来源尾注 ─────────────────────────────────────────────────────────────
def test_provenance_zh_snapshot_unchanged() -> None:
    from poc_pharma.shared.provenance import append_provenance, source_line
    assert source_line(["query_product", "analyze_sales", "query_product"]) == "📊 数据来源：产品价格库、订单数据 · 实时查询"
    assert append_provenance("报价如下。", {"query_product"}) == "报价如下。\n\n📊 数据来源：产品价格库 · 实时查询"
    assert source_line(["generate_quotation"]) == ""


def test_provenance_en_ms() -> None:
    from poc_pharma.shared.provenance import append_provenance, source_line
    _as("en")
    line = source_line(["query_product", "analyze_sales"])
    assert line == "📊 Data source: Product price list, Order data · live lookup"
    out = append_provenance("Here is the quote.", ["query_product"])
    assert out.endswith("📊 Data source: Product price list · live lookup") and not _CJK.search(out)
    assert append_provenance(out, ["analyze_sales"]) == out                     # 幂等
    assert append_provenance("报价如下。\n\n📊 数据来源：产品价格库 · 实时查询", ["x"]).count("📊") == 1
    assert source_line(["search_knowledge_base"], lang="ms") == "📊 Sumber data: Pangkalan pengetahuan syarikat · semakan langsung"
    from poc_pharma.shared.provenance import _SOURCE_NAMES, _SOURCE_NAMES_I18N
    for k, v in _SOURCE_NAMES_I18N.items():
        assert set(v) == {"zh", "en", "ms"} and _SOURCE_NAMES[k] == v["zh"]
        assert not _CJK.search(v["en"] + v["ms"])


@pytest.mark.parametrize("mod,const,fn", [
    ("number_grounding", "_SOFT_NOTE_I18N", None),
    ("answer_verifier", "_VERIFY_NOTE_I18N", None),
    ("deep_research", "_GROUND_NOTE_I18N", None),
    ("claim_guard", "_SOFT_NOTE_I18N", None),
])
def test_tail_tables_trilingual_and_clean(mod: str, const: str, fn: Any) -> None:
    import importlib
    t = getattr(importlib.import_module(f"poc_pharma.shared.{mod}"), const)
    assert set(t) == {"zh", "en", "ms"}
    for lg in ("en", "ms"):
        assert not _CJK.search(t[lg]) and not re.search(r"\d", t[lg])


def test_soft_notes_follow_turn_lang() -> None:
    from poc_pharma.shared import claim_guard, number_grounding
    reply, tools = "Total ¥1,234 for 20 boxes.", "{'price': 99}"
    zh = number_grounding.soften_ungrounded(reply, tools)
    assert zh.endswith("\n\n" + number_grounding._SOFT_NOTE)                    # 没登记 = 中文原句
    _as("en")
    en = number_grounding.soften_ungrounded(reply, tools)
    assert en.endswith(number_grounding._SOFT_NOTE_I18N["en"])
    assert number_grounding.soften_ungrounded(en, tools) == en and number_grounding.soften_ungrounded(zh, tools) == zh
    assert claim_guard.soften_absolute_claims("100% in stock").endswith(claim_guard._SOFT_NOTE_I18N["en"])
    turn_lang._LANG.set(None)
    assert claim_guard.soften_absolute_claims("保证有货") == "保证有货\n" + claim_guard._SOFT_NOTE


def test_confidence_note_follows_turn_lang(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import answer_verifier as av
    monkeypatch.setenv("FF_ANSWER_VERIFY", "1")
    assert av.confidence_note("单价 ¥25", "", set()).endswith(av._VERIFY_NOTE)
    _as("ms")
    out = av.confidence_note("Harga RM25 / ¥25", "", set())
    assert out.endswith(av._VERIFY_NOTE_I18N["ms"]) and av.confidence_note(out, "", set()) == out


def test_deep_research_ground_note() -> None:
    from poc_pharma.shared import deep_research as dr
    assert dr._ground_numbers("规模约 ¥500 元", "无关材料").endswith(dr._GROUND_NOTE)
    _as("en")
    assert dr._ground_numbers("Market size ¥500", "unrelated").endswith(dr._GROUND_NOTE_I18N["en"])


# ── E2-1 通知中心去掉英 / 马落款 ─────────────────────────────────────────────────────
@pytest.mark.parametrize("raw", [
    "Quote for Sample Trading is ready.\n— Aria, Sales Assistant",
    "Sebut harga sudah siap.\n— Aria, Pembantu Jualan",
    "Customer list updated.\n— Iris, Client Manager",
])
def test_notify_strips_latin_signoff(raw: str) -> None:
    from poc_pharma.shared import notify_format as nf
    out = nf.clean_text(raw)
    assert "— Aria" not in out and "— Iris" not in out and out.split("\n")[0] == raw.split("\n")[0]


def test_notify_zh_signoff_unchanged() -> None:
    from poc_pharma.shared import notify_format as nf
    assert nf.clean_text("改价已生效\n—— 客户管家 Iris") == "改价已生效"
    assert nf.clean_text("Aria 说今天 3 单 — 还不错") == "Aria 说今天 3 单 — 还不错"


# ── E2-2 落款：人设三语 + 代码里的反问文案 ─────────────────────────────────────────────
def test_clarification_zh_snapshot_and_en_ms() -> None:
    from poc_pharma.agents.sales.capabilities.product_query import build_clarification
    zh = build_clarification(["维C银翘片", "维生素C片"], "维C")
    assert zh == ("您要查的「维C」在库里命中了 **多类不同的产品**，请问您要的是哪一种？\n\n1. **维C银翘片**\n"
                  "2. **维生素C片**\n\n回复序号或品名都行（如「1」或直接说\"维C银翘片\"），我再为您报价。\n\n—— 销售助理 Aria")
    assert build_clarification(["A", "B"]).startswith("您要查的关键词在库里命中了")
    _as("en")
    en = build_clarification(["Tissue box", "Tissue roll"], "tissue")
    assert en.endswith("— Aria, Sales Assistant") and "1. **Tissue box**" in en and "\"tissue\"" in en
    assert not _CJK.search(en)
    ms = build_clarification(["Tisu kotak", "Tisu gulung"], lang="ms")
    assert ms.endswith("— Aria, Pembantu Jualan") and not _CJK.search(ms)
    from poc_pharma.shared.rx_filter import _PRICE_PATTERNS
    assert not any(p.search(en + ms) for p in _PRICE_PATTERNS)


# ── E2-3 内部编号不念给人听 ──────────────────────────────────────────────────────
def test_general_layers_have_internal_id_rule() -> None:
    import yaml
    for f in sorted((PKG / "jinnang/universal").glob("*.yaml")):
        tp = yaml.safe_load(f.read_text(encoding="utf-8"))["thinking_principles"]
        hit = [x for x in tp if x.startswith("【内部编号不念给人听】")]
        assert len(hit) == 1 and "订单号、发票号、审批单号" in hit[0], f.name
        assert tp[-1].startswith("【答题方式】"), f.name                       # 答题方式仍是末条


def test_query_product_description_says_no_id() -> None:
    from poc_pharma.agents.sales.tool_runner import SALES_TOOLS
    d = next(t for t in SALES_TOOLS if t["name"] == "query_product")["description"]
    assert "不要把它念给用户" in d


# ── E2-4 兜底话术 ───────────────────────────────────────────────────────────────
def _fallback_tables() -> dict[str, dict[str, str]]:
    from poc_pharma.shared import llm_retry
    return llm_retry._FALLBACK_I18N


def test_fallback_tables_compliant() -> None:
    from poc_pharma.shared.rx_filter import _PRICE_PATTERNS
    t = _fallback_tables()
    assert len(t) == 6
    for zh, tr in t.items():
        assert set(tr) == {"en", "ms"}
        for s in tr.values():
            assert not _CJK.search(s) and not re.search(r"\d", s)
            assert not any(p.search(s) for p in _PRICE_PATTERNS)
            assert not re.search(r"(?i)token|claude|anthropic|openai|\$|usd|dollar", s)


async def test_reply_with_retry_zh_unchanged_and_en_localized() -> None:
    from poc_pharma.shared import llm_retry

    async def boom() -> str:
        raise RuntimeError("x")
    assert await llm_retry.reply_with_retry(boom, attempts=1) == llm_retry._SAFE_FALLBACK
    _as("en")
    sent: list[str] = []

    async def fb(t: str) -> None:
        sent.append(t)
    r = await llm_retry.reply_with_retry(boom, fb, attempts=1)
    assert r == llm_retry._FALLBACK_I18N[llm_retry._SAFE_FALLBACK]["en"] and sent == [r]

    class GwError(Exception):
        status_code = 402

    async def nopoints() -> str:
        raise GwError("积分已用尽")
    r2 = await llm_retry.reply_with_retry(nopoints, attempts=1)
    assert llm_retry.is_nopoints_fallback(r2) and "points" in r2

    from poc_pharma.shared.forced_tool_guard import _NO_DATA_I18N, ForcedToolMissedError

    async def missed() -> str:
        raise ForcedToolMissedError("x")
    assert await llm_retry.reply_with_retry(missed, attempts=1) == _NO_DATA_I18N["en"]

    async def net() -> str:
        raise ConnectionRefusedError("x")
    _as("ms")
    assert await llm_retry.reply_with_retry(net, attempts=1) == \
        llm_retry._FALLBACK_I18N[llm_retry._NETWORK_FALLBACK]["ms"]


async def test_side_effect_fallback_localized() -> None:
    from poc_pharma.shared import llm_retry

    async def half() -> str:
        llm_retry.mark_side_effect()
        raise RuntimeError("x")
    assert await llm_retry.reply_with_retry(half, attempts=2) == llm_retry._DUPLICATE_GUARD_REPLY
    _as("en")
    assert await llm_retry.reply_with_retry(half, attempts=2) == \
        llm_retry._FALLBACK_I18N[llm_retry._DUPLICATE_GUARD_REPLY]["en"]


def test_localized_and_nopoints_detection() -> None:
    from poc_pharma.shared import llm_retry
    assert llm_retry.localized(llm_retry._MAINTENANCE_FALLBACK) == llm_retry._MAINTENANCE_FALLBACK
    assert llm_retry.localized("别的句子", "en") == "别的句子"
    assert llm_retry.is_nopoints_fallback(llm_retry._NOPOINTS_FALLBACK)
    assert llm_retry.is_nopoints_fallback(llm_retry._FALLBACK_I18N[llm_retry._NOPOINTS_FALLBACK]["ms"] + " ")
    assert not llm_retry.is_nopoints_fallback("") and not llm_retry.is_nopoints_fallback("hello")


def test_concierge_public_points_reply_any_language() -> None:
    from poc_pharma.agents.concierge import service
    from poc_pharma.shared import kefu_budget, llm_retry
    for s in (llm_retry._NOPOINTS_FALLBACK, *llm_retry._FALLBACK_I18N[llm_retry._NOPOINTS_FALLBACK].values()):
        assert service._public_points_reply(s) == kefu_budget.REPLY_POINTS
    assert service._public_points_reply("hello") is None


def _all_new_latin_strings() -> list[str]:
    from poc_pharma.agents.sales.capabilities import product_query
    from poc_pharma.shared import (
        action_claim_guard,
        answer_verifier,
        claim_guard,
        deep_research,
        forced_tool_guard,
        llm_retry,
        number_grounding,
        output_reviewer,
        plan_mode,
        provenance,
        route_guard,
    )
    out: list[str] = []
    for tr in llm_retry._FALLBACK_I18N.values():
        out += tr.values()
    for t in (number_grounding._SOFT_NOTE_I18N, answer_verifier._VERIFY_NOTE_I18N, deep_research._GROUND_NOTE_I18N,
              claim_guard._SOFT_NOTE_I18N, action_claim_guard.NOTE_I18N):
        out += [t["en"], t["ms"]]
    out += list(forced_tool_guard._NO_DATA_I18N.values()) + list(route_guard.PLAN_HOLD_NOTE_I18N.values())
    out += list(plan_mode.PLAN_PREFIX_I18N.values()) + list(output_reviewer._CONFIRM_I18N.values())
    for t in product_query._CLAR_I18N.values():
        out += t.values()
    for v in provenance._SOURCE_NAMES_I18N.values():
        out += [v["en"], v["ms"]]
    return out


def test_new_latin_strings_do_not_trip_injection_guard() -> None:
    """马来语常用词 dan（和）会被注入防护的 DAN 规则当成角色劫持（见交接第 7 节）——新写的英 / 马固定句一律避开。"""
    from poc_pharma.shared import injection_guard
    for s in _all_new_latin_strings():
        assert injection_guard.scan(s, aggressive=True).risk == "none", s
        assert not _CJK.search(s), s


def test_no_data_reply_follows_turn() -> None:
    from poc_pharma.shared import forced_tool_guard as ftg
    assert ftg.no_data_reply() == ftg.NO_DATA_REPLY
    assert ftg.no_data_reply("") == ftg.NO_DATA_REPLY
    assert ftg.no_data_reply(EN_Q) == ftg._NO_DATA_I18N["en"]
    assert ftg.no_data_reply("1") == ftg.NO_DATA_REPLY
    _as("en")
    assert ftg.no_data_reply("请出报价") == ftg._NO_DATA_I18N["en"]          # 登记的本轮语种优先（Nova 写的中文 task 不算）
    assert ftg.no_data_reply() == ftg._NO_DATA_I18N["en"]


def test_gateway_json_safe_reply_language() -> None:
    from poc_pharma.shared import forced_tool_guard as ftg
    data = {"stop_reason": "end_turn", "content": [{"type": "text", "text": "The price is RM 25 per carton."}]}
    out, why = ftg.json_safe_reply(data)
    assert why == "price" and out["content"][0]["text"] == ftg.NO_DATA_REPLY
    out2, _ = ftg.json_safe_reply(data, EN_Q)
    assert out2["content"][0]["text"] == ftg._NO_DATA_I18N["en"]
    out3, _ = ftg.json_safe_reply(data, ZH_Q)
    assert out3["content"][0]["text"] == ftg.NO_DATA_REPLY


def test_plan_hold_note_by_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import route_guard
    reason = "涉及大额/特殊条款，须经老板审批后再执行。"
    assert route_guard.plan_hold_reason(reason) == f"{reason}\n{route_guard.PLAN_HOLD_NOTE}"
    assert route_guard.plan_hold_reason("需要资质核验") == "需要资质核验"
    _as("en")
    out = route_guard.plan_hold_reason(reason)
    assert out == f"{reason}\n{route_guard.PLAN_HOLD_NOTE_I18N['en']}"
    for s in route_guard.PLAN_HOLD_NOTE_I18N.values():
        assert not _CJK.search(s)


def test_plan_prefix_by_language_and_safe() -> None:
    from poc_pharma.shared import auto_memory, injection_guard, plan_mode, route_guard
    from poc_pharma.shared.risk_control import risk_check
    assert plan_mode.begin(True, ZH_Q) == plan_mode.PLAN_PREFIX + ZH_Q
    en = plan_mode.begin(True, EN_Q)
    assert en == plan_mode.PLAN_PREFIX_I18N["en"] + EN_Q and route_guard.own_words(en) == EN_Q
    ms = plan_mode.begin(True, MS_Q)
    assert ms.startswith(plan_mode.PLAN_PREFIX_I18N["ms"]) and route_guard.own_words(ms) == MS_Q
    assert plan_mode.begin(True, "1") == plan_mode.PLAN_PREFIX + "1"
    for pfx in plan_mode.PLAN_PREFIX_I18N.values():
        assert risk_check(pfx) == (False, "")
        assert injection_guard.scan(pfx, aggressive=True).risk == "none"
        assert not auto_memory._has_hint(pfx) and not _CJK.search(pfx)
    plan_mode.PLAN_ONLY.set(False)


def test_action_claim_note_zh_unchanged() -> None:
    from poc_pharma.shared import action_claim_guard as acg
    assert acg.guard_action_claims("✅ 零售活动已提前结束", set()) == "✅ 零售活动已提前结束" + acg.NOTE
    assert acg.guard_action_claims("The price has been updated.", set()) == "The price has been updated."   # 中文轮 / 网关不认英文


@pytest.mark.parametrize("lang,text", [
    ("en", "Done — the wholesale price has been updated to the new level."),
    ("en", "I've cancelled the promotion for Sample Mart."),
    ("en", "The agreement price is now in effect."),
    ("ms", "Harga borong sudah dikemas kini."),
    ("ms", "Promosi itu telah dibatalkan."),
])
def test_action_claim_latin_claims(lang: str, text: str) -> None:
    from poc_pharma.shared import action_claim_guard as acg
    _as(lang)
    out = acg.guard_action_claims(text, set(), any_tool=True)
    assert out == text + acg.NOTE_I18N[lang]
    assert acg.guard_action_claims(out, set()) == out                                   # 幂等
    assert acg.guard_action_claims(text, {"query_product"}, any_tool=True) == text       # 真调了工具 → 原样


@pytest.mark.parametrize("lang,text", [
    ("en", "The price has not been updated yet — it needs the boss's approval first."),
    ("en", "Once the boss approves, the price will have been updated."),
    ("en", "I haven't changed anything."),
    ("ms", "Harga belum dikemas kini."),
    ("ms", "Selepas bos lulus, harga akan dikemas kini."),
])
def test_action_claim_latin_exempt(lang: str, text: str) -> None:
    from poc_pharma.shared import action_claim_guard as acg
    _as(lang)
    assert acg.guard_action_claims(text, set(), any_tool=True) == text


def test_action_claim_latin_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import action_claim_guard as acg
    _as("en")
    monkeypatch.setenv("ACTION_CLAIM_LATIN", "0")
    t = "I've updated the price."
    assert acg.guard_action_claims(t, set(), any_tool=True) == t
    assert acg.guard_action_claims("已改好", set()) == "已改好" + acg.NOTE_I18N["en"]   # 中文宣称照认、纠正行按本轮语种


def test_reviewer_prompt_by_language() -> None:
    from poc_pharma.shared import output_reviewer as orv
    assert orv._prompt_for(ZH_Q) == orv._PROMPT
    assert orv._prompt_for("1") == orv._PROMPT
    en = orv._prompt_for(EN_Q)
    assert orv._CONFIRM_I18N["en"] in en and orv._ZH_CONFIRM_CLAUSE not in en and en.endswith(orv._LANG_RULE["en"])
    ms = orv._prompt_for(MS_Q)
    assert orv._CONFIRM_I18N["ms"] in ms and orv._ZH_CONFIRM_CLAUSE not in ms
    assert orv._PROMPT.count(orv._ZH_CONFIRM_CLAUSE) == 1


def test_reviewer_confirm_swap_in_english() -> None:
    from poc_pharma.shared import output_reviewer as orv
    reply = ("Your order SO-2201 ships on 2026-11-25 from the Shah Alam warehouse; 200 cartons are reserved for "
             "Sample Trading and the delivery slot is 10am to 12pm.")
    out = "I can't confirm this point right now; I'd need to look up the relevant information first."
    assert orv._discard_reason(reply, out) == "confirm_swap"


async def test_reviewer_call_uses_language_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import output_reviewer as orv
    seen: dict[str, Any] = {}

    class _Msgs:
        async def create(self, **kw: Any) -> Any:
            seen.update(kw)

            class R:
                stop_reason = "end_turn"
                content: list[Any] = []
                usage = None
            return R()

    class _C:
        messages = _Msgs()
    monkeypatch.setattr(orv, "_client", _C())
    await orv._call(EN_Q, "Here is your quote.")
    assert seen["system"] == orv._prompt_for(EN_Q) != orv._PROMPT
    await orv._call(ZH_Q, "报价如下")
    assert seen["system"] == orv._PROMPT


# ── 价格红线文件一个字没动 ─────────────────────────────────────────────────────────────
def test_feishu_card_latin_signoff_is_grey_footer() -> None:
    import json

    from poc_pharma.feishu.card_render import rich_card_content
    for sign in ("— Aria, Sales Assistant", "— Atlas, Penasihat Perniagaan", "—— 销售助理 Aria"):
        els = json.loads(rich_card_content(f"Here is the quote.\n\n{sign}"))["body"]["elements"]
        assert els[-1]["content"] == f"<font color='grey'>{sign}</font>", els
    els = json.loads(rich_card_content("Here is the quote.\n\n— this is not a signature"))["body"]["elements"]
    assert "grey" not in json.dumps(els)


def test_upload_only_message_follows_ui_language() -> None:
    from poc_pharma import dashboard_api as d
    assert d._upload_only_message("") == d._upload_only_message("zh") == d._upload_only_message("ja") == "请查看我上传的内容并处理。"
    assert turn_lang.judge(d._upload_only_message("en")) == "en"
    assert turn_lang.judge(d._upload_only_message("ms")) == "ms"
    from poc_pharma.shared import injection_guard
    from poc_pharma.shared.risk_control import risk_check
    for lg in ("en", "ms"):
        assert risk_check(d._upload_only_message(lg)) == (False, "")
        assert injection_guard.scan(d._upload_only_message(lg), aggressive=True).risk == "none"
