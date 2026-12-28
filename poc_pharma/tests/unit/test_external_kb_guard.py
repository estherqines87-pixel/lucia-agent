"""对客库入库安全扫描闸回归锁(KB2.0·堵人为传错口子)。

锁死契约:
1. 对客 scope(concierge_kb/env 覆盖)入库:含价格数字/内部词 → 拒入+如实列问题。
2. 内部 scope 完全不闸(内部本该有业务数据);FF 关=回到闸前行为。
3. 干净的对客内容照常入库(seed 5 篇不受影响·另有内容测试兜底)。
"""
from __future__ import annotations

import inspect

from poc_pharma.shared import external_kb_guard as g


def test_scan_catches_price_and_internal_terms() -> None:
    issues = g.scan("阿莫西林协议价:12.5元,渠道返点3%。")
    assert any("价格" in i for i in issues) and any("返点" in i for i in issues)


def test_scan_clean_text_passes() -> None:
    assert g.scan("我们提供全程冷链配送,售后 7 天可退换,欢迎合作咨询。") == []


def test_only_concierge_scope_guarded(monkeypatch) -> None:
    monkeypatch.delenv("CONCIERGE_KB_CHAT_ID", raising=False)
    bad = "内部底价 30元"
    assert g.check_for_scope("concierge_kb", bad)          # 对客 scope → 拦
    assert g.check_for_scope("internal", bad) == []        # 内部库 → 不闸
    assert g.check_for_scope("internal:3", bad) == []
    assert g.check_for_scope("oc_group123", bad) == []


def test_env_scope_override(monkeypatch) -> None:
    monkeypatch.setenv("CONCIERGE_KB_CHAT_ID", "kefu_main")
    assert g.check_for_scope("kefu_main", "单价:9元")
    assert "concierge_kb" in g.concierge_scopes()          # 默认名恒在(双保险)


def test_ff_off_disables(monkeypatch) -> None:
    monkeypatch.setenv("FF_EXTERNAL_KB_GUARD", "0")
    assert g.check_for_scope("concierge_kb", "单价:9元") == []


async def test_ingest_refuses_dirty_external_doc(monkeypatch) -> None:
    """ingest_document 咽喉接线:对客 scope 脏文本 → 拒入(chunks=0+issues),不落库。"""
    from poc_pharma.shared import knowledge_base as kb
    monkeypatch.delenv("CONCIERGE_KB_CHAT_ID", raising=False)
    res = await kb.ingest_document("concierge_kb", "错传的内部价目.docx", "维C出厂价:8.8元")
    assert res.get("skipped") == "external_guard" and res.get("issues")
    assert res.get("chunks") == 0


def test_ingest_wired_to_guard() -> None:
    from poc_pharma.shared import knowledge_base as kb
    assert "external_kb_guard" in inspect.getsource(kb.ingest_document)
