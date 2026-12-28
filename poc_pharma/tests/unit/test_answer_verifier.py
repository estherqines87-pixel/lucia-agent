"""防幻觉补满：防线5 业务数量核对 + 防线6 可审计溯源 + 防线7 置信核验。

全部「不改正文/软提示/留痕」=不碰像真人。FF_ANSWER_VERIFY 默认关=默认零变化。
"""
from __future__ import annotations

from poc_pharma.shared import answer_verifier as av
from poc_pharma.shared.number_grounding import (
    find_ungrounded_numbers,
    find_ungrounded_quantities,
    soften_ungrounded,
)

# ── 防线5：业务数量核对 ──

_TOOLS = "{'product': '维生素C片', 'stock': 1200, 'price': {'retail': 67.25}}"


def test_数量有出处_不报() -> None:
    assert find_ungrounded_quantities("库存还有 1200 盒", _TOOLS) == []


def test_数量无出处_报() -> None:
    assert find_ungrounded_quantities("库存大概 999 盒", _TOOLS) == ["999 盒"]


def test_小单位不纳入_不打扰像真人() -> None:
    # 「5个同事」「两次」这类非业务量词不核对（避免闲聊误报）
    assert find_ungrounded_quantities("我们团队有 5 个同事", _TOOLS) == []
    assert find_ungrounded_quantities("一天 3 次", _TOOLS) == []


def test_合并核对_金额加数量() -> None:
    bad = find_ungrounded_numbers("会员价 ¥88.88，库存 999 盒", _TOOLS)
    assert "88.88" in bad and "999 盒" in bad


def test_数量软提示_不改写正文() -> None:
    out = soften_ungrounded("库存大概 999 盒", _TOOLS, agent="cockpit")
    assert "999 盒" in out  # 原文保留
    assert "以系统台账实时数据为准" in out


def test_无工具结果_数量不核对() -> None:
    assert find_ungrounded_quantities("库存 999 盒", "") == []


# ── 防线6：可审计溯源（纯留痕、不改回复）──

def test_审计溯源_数据查询类落痕(monkeypatch) -> None:
    logged = {}
    import poc_pharma.shared.observability as obs
    monkeypatch.setattr(obs, "log_decision", lambda ev, **k: logged.update(ev=ev, **k))
    av.audit_provenance("库存如下", _TOOLS, {"analyze_inventory"}, agent="cockpit")
    assert logged.get("ev") == "answer_provenance"
    assert logged.get("data_tools") == ["analyze_inventory"]


def test_审计溯源_非数据查询_不落痕(monkeypatch) -> None:
    logged = {}
    import poc_pharma.shared.observability as obs
    monkeypatch.setattr(obs, "log_decision", lambda ev, **k: logged.update(ev=ev))
    av.audit_provenance("你好呀", "", {"generate_quotation"}, agent="sales")
    assert "ev" not in logged  # 生成器类不算数据查询，不落核验痕


# ── 防线7：置信核验（FF 默认关=像真人零变化）──

def test_FF默认关_回复原样(monkeypatch) -> None:
    monkeypatch.delenv("FF_ANSWER_VERIFY", raising=False)
    r = "这款大概 ¥50 一盒"  # 报金额、无依据，但 FF 关 → 不动
    assert av.confidence_note(r, "", set(), agent="sales") == r


def test_FF开_凭空报金额_加软提示(monkeypatch) -> None:
    monkeypatch.setenv("FF_ANSWER_VERIFY", "1")
    out = av.confidence_note("这款大概 ¥50 一盒", "", set(), agent="sales")
    assert "建议人工核对" in out
    assert "¥50" in out  # 不改写正文


def test_FF开_有工具依据_不提示(monkeypatch) -> None:
    monkeypatch.setenv("FF_ANSWER_VERIFY", "1")
    r = "零售价 ¥67.25"
    assert av.confidence_note(r, _TOOLS, {"query_product"}, agent="sales") == r


def test_FF开_闲聊无金额_零打扰(monkeypatch) -> None:
    monkeypatch.setenv("FF_ANSWER_VERIFY", "1")
    r = "最近挺好的，谢谢老板关心！"  # 没报金额 → 绝不污染像真人
    assert av.confidence_note(r, "", set(), agent="client") == r


def test_FF开_幂等(monkeypatch) -> None:
    monkeypatch.setenv("FF_ANSWER_VERIFY", "1")
    out = av.confidence_note("大概 ¥50", "", set(), agent="sales")
    assert av.confidence_note(out, "", set(), agent="sales") == out


def test_FF开_非数据工具有结果_不误提示(monkeypatch) -> None:
    """报价单等生成器：非数据查询工具但有工具结果 → 有依据 → 不提示。"""
    monkeypatch.setenv("FF_ANSWER_VERIFY", "1")
    r = "报价单已生成，合计 ¥5000"
    out = av.confidence_note(r, "{'pdf_path': '/x.pdf'}", {"generate_quotation"})
    assert out == r  # 有工具结果即算有依据


def test_畸形数字输入_不抛异常() -> None:
    """¥,元 / 超长数字 / 纯文字等畸形输入 → 核对函数不崩（防御性）。"""
    from poc_pharma.shared.number_grounding import (
        find_ungrounded_amounts as fa,
    )
    from poc_pharma.shared.number_grounding import (
        find_ungrounded_quantities as fq,
    )
    tools = "{'stock': 80}"
    for s in ("¥,元", "¥0 元", "库存 0 盒", "¥999999999999999元", "纯文字没数字", ""):
        assert isinstance(fa(s, tools), list)
        assert isinstance(fq(s, tools), list)
