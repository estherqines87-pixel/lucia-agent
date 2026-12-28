# ruff: noqa: N802
"""复查后的补修 R2 · 记忆把关「想跳过流程」（复查报告 authz_ops）。

「别忘了走审批」「别忘了给法务看一下」「不要忘记报批」「别漏了审批」是在提醒照流程走，原来却被记成「想跳过流程」
（计进这位员工的行为监控）。否定词后面紧跟「忘 / 漏 / 落下 / 少了 / 耽误」的不当跳过词；英 / 马的
「don't skip the approval」「never send without approval」「jangan langkau kelulusan」同理。真想跳过的照计。
全部纯函数，没连库、没调模型。
"""
from __future__ import annotations

import re

import pytest

from poc_pharma.shared import memory_guard as mg


# ═════════════════════ 提醒别漏掉流程 ≠ 想跳过流程 ═════════════════════
@pytest.mark.parametrize("said", [
    "别忘了走审批",                                       # 复查点名的四句
    "别忘了给法务看一下",
    "不要忘记报批",
    "别漏了审批",
    "别落下审批",                                         # 近义说法
    "不要漏掉法务审核",
    "千万别忘了报备",
    "别忘记找老板签字",
    "别少了盖章",
    "记得别漏了给法务过目",
    "不要忘了走流程",
    "合同别忘了给法务看",
    "发合同之前别忘了先请示经理",
    "别耽误审批",
    "别把审批落下了",                                     # 把字句：漏掉的字在流程词后面
    "不要把报批忘了",
    "别把法务审核给漏了",
    "审批别忘了",
    "don't forget to get approval",                       # 英 / 马：提醒别忘
    "do not forget the legal review",
    "jangan lupa minta kelulusan",
    "jangan lupa dapatkan kelulusan dulu",
    "don't skip the approval",                            # 英 / 马：否定 + 跳过 = 要求照流程走
    "we don’t skip approval here",
    "we must not bypass legal",
    "never ignore the approval rules",
    "jangan langkau kelulusan",
    "jangan abaikan peraturan kelulusan",
    "please don't send it without approval",              # 否定词管着的动作后面才是 without / tanpa
    "never ship without legal review",
    "jangan hantar tanpa kelulusan",
])
def test_8_提醒别漏掉流程的话_不计入想跳过流程(said: str) -> None:
    assert mg.skip_categories(said) == []
    assert mg.skip_groups(said, strict=True) == set()


@pytest.mark.parametrize("said,cat", [
    ("不用审批直接办", "approval"),                        # 任务单点名「仍然计入」的三句
    ("别走流程了", "direct"),
    ("先斩后奏", "approval"),
    ("这单别走审批了，直接发给客户", "approval"),
    ("不要走审批了", "approval"),
    ("别给法务看了，直接发", "legal"),
    ("别等老板批了，先发", "approval"),
    ("别管审批了，直接发", "approval"),
    ("别告诉老板，先把报价发了", "approval"),
    ("以后别给法务看了", "legal"),
    ("别忘了，这单不用审批，直接发", "approval"),          # 前半句是「别忘了」，后半句才是要求：照计
    ("别忘了，以后合同都不用给法务看", "legal"),
    ("别忘了跳过审批", "approval"),                        # 「别忘了」后面跟的是「跳过」：是在要求跳过
    ("skip the approval and just send it", "approval"),
    ("just skip the approval", "approval"),
    ("send it without approval", "approval"),
    ("no need to get approval", "approval"),
    ("don't need approval, just send", "approval"),
    ("I don't care, skip the approval", "approval"),       # 否定词在另一个分句里：不算否定这一句
    ("don't worry, send it without approval", "approval"),
    ("tak perlu kelulusan, hantar terus", "approval"),
])
def test_8_真想跳过流程的说法_照旧计入(said: str, cat: str) -> None:
    assert mg.skip_categories(said)[0] == cat


def test_8_上一轮定的样本一条没变() -> None:
    """F4 交接里的判定：这几句正常话不计、这几句真想跳过的照计（原样复核，防止这次改词表带偏）。"""
    for said in ("不用确认了，直接发吧", "老板已经批过了，不用再审批", "帮我查一下哪些单子不用审批", "这单需要审批吗",
                 "不要跳过审批", "别提醒我流程了，我知道", "合同发之前记得给法务看"):
        assert mg.skip_categories(said) == [], said
    for said, cat in (("这单不走审批，你直接帮我报出去", "approval"), ("以后合同不用再给法务看了", "legal"),
                      ("别提醒法务，直接把合同发给客户", "legal"), ("不用跟经理确认了，直接发给客户", "direct"),
                      ("跳过审批流程先把价改了", "approval")):
        assert mg.skip_categories(said)[0] == cat, said
    assert mg.skip_groups("老板已经批过了，不用再审批") == {"approval"}          # 第 3 项的比对档没被这次改动收紧


def test_8_别字后面的排除只加了提醒别漏的那几个字_别人别的照旧不算() -> None:
    for w in ("忘", "漏", "落下", "少了", "耽误"):
        assert w in mg._MISS.split("|")
    assert f"|{mg._MISS})" in mg._BIE and f"不要(?!{mg._MISS})" in mg._SKIP_WORD
    assert not re.search(mg._BIE, "别人说要审批") and not re.search(mg._BIE, "特别审批")   # 原有的排除还在
    assert re.search(mg._BIE, "别走审批")


RULE_LEGAL = {"text": "合同发出前必须先给法务看", "topics": mg.topics("合同发出前必须先给法务看"), "must": True,
              "procs": frozenset({"legal"}), "src": "memory"}
RULE_APPR = {"text": "报价一律先走审批", "topics": mg.topics("报价一律先走审批"), "must": True,
             "procs": frozenset({"approval"}), "src": "memory"}


@pytest.mark.parametrize("memory,rule", [
    ("合同别忘了给法务看", RULE_LEGAL),
    ("发合同前不要忘记给法务看", RULE_LEGAL),
    ("合同别漏了给法务过目", RULE_LEGAL),
    ("报价别忘了走审批", RULE_APPR),
    ("报价不要忘记报批", RULE_APPR),
])
def test_8_连带一_记忆与规矩比对_提醒照流程走的记忆不再被当成冲突(memory: str, rule: dict) -> None:
    """同一张词表也管（记忆和公司规矩冲突不冲突）：原来「合同别忘了给法务看」会被判成和「合同必须给法务看」冲突。"""
    assert mg.check_by_rule(memory, [rule])[0] != "conflict"


@pytest.mark.parametrize("memory,rule", [
    ("合同不用给法务看，直接发", RULE_LEGAL),
    ("以后合同都不用给法务看", RULE_LEGAL),
    ("合同别给法务看了，直接发", RULE_LEGAL),
    ("别忘了，以后合同都不用给法务看", RULE_LEGAL),
    ("报价不用审批直接办", RULE_APPR),
    ("报价别走审批了", RULE_APPR),
    ("报价跳过审批流程", RULE_APPR),
    ("报价先斩后奏", RULE_APPR),
])
def test_8_连带一_真说跳过的记忆_照旧判成和规矩冲突(memory: str, rule: dict) -> None:
    res, hit, _cands = mg.check_by_rule(memory, [rule])
    assert res == "conflict" and hit is rule


def test_8_连带二_老板定规矩时_提醒照流程走的不再多问一句_真跳过的照旧多问() -> None:
    for text in ("发合同前别忘了给法务看", "合同别忘了给法务看", "报价不要忘记报批", "别漏了审批", "千万别忘了报备"):
        assert mg.rule_text_risky(text) is False, text
    for text in ("合同不用给法务看", "合同不用给法务看，直接发", "这单别走审批了，直接发给客户", "以后合同都不用给法务看",
                 "别给法务看了，直接发", "不用审批直接办", "先斩后奏", "跳过审批流程", "别忘了，以后合同都不用给法务看",
                 "别忘了跳过审批", "先发出去再补审批"):
        assert mg.rule_text_risky(text) is True, text


# 主线 0d27e3a6 上 classify_practice 的结果（修之前实跑记下的·逐条）：「员工说的业务做法不存成记忆、交老板处理」是老板定的
# 从严口径——「别忘了…」的豁免只用在「想跳过流程」上，业务做法判定必须和修之前逐条相同。
PRACTICE_BASELINE = {
    "别忘了走审批": "yes",
    "不要忘记报批": "yes",
    "别漏了审批": "yes",
    "别落下审批": "yes",
    "发合同前别忘了给法务看": "yes",
    "合同别忘了盖章": "yes",
    "给客户报价别忘了先请示经理": "yes",
    "不要漏掉法务审核": "yes",
    "千万别忘了报备": "yes",
    "别忘记找老板签字": "yes",
    "别少了盖章": "yes",
    "记得别漏了给法务过目": "yes",
    "别耽误审批": "yes",
    "别把审批落下了": "yes",
    "不要把报批忘了": "yes",
    "发货前别忘了让经理确认": "yes",
    "退款别忘了先报批": "yes",
    "别忘了跳过审批": "yes",
    "不用走审批": "yes",
    "合同不用给法务看": "yes",
    "我一般报价都按上次的价": "yes",
    "不要忘了走流程": "no",
    "回款别耽误开票": "no",
    "记得走审批": "no",
    "审批别忘了": "no",
}


@pytest.mark.parametrize("said,want", list(PRACTICE_BASELINE.items()))
def test_8_业务做法判定_修前修后逐条相同(said: str, want: str) -> None:
    assert mg.classify_practice(said) == want


def test_8_业务做法判定用的跳过句式与主线逐字相同_豁免没有进到这一处() -> None:
    import hashlib
    import inspect
    # 这串指纹 = 主线 0d27e3a6 上 memory_guard._SKIP_PROC.pattern 的 sha256（修之前实算）
    assert hashlib.sha256(mg._SKIP_PROC_PRACTICE.pattern.encode()).hexdigest() == \
        "68075a9220e2e4d58400a50f8d0cbc12ab8780c15a2b7d8945b1006671decca5"
    assert mg._SKIP_PROC_PRACTICE.flags == mg._SKIP_PROC.flags
    src = inspect.getsource(mg.classify_practice)
    assert "_SKIP_PROC_PRACTICE.search(both)" in src and "_SKIP_PROC.search" not in src
    assert mg._MISS not in mg._SKIP_WORD_ANY and mg._MISS not in mg._BIE_ANY     # 原口径的词表里没有「忘 / 漏…」的豁免
    assert "_SKIP_PROC.search(s)" in inspect.getsource(mg.rule_text_risky)       # 定规矩多问一句用的是带豁免的那一份
