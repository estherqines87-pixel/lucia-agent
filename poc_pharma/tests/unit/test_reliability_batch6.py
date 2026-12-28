"""第五章 test：feature flags 杀开关 + KB 检索开关 + 审批门并发去重(数据库级兜底语义)。"""
from __future__ import annotations

import pytest

from poc_pharma.shared.feature_flags import ff


def test_ff_default_and_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FF_X", raising=False)
    assert ff("X") is True and ff("X", default=False) is False  # 未设走默认
    for raw, expect in (("0", False), ("false", False), ("off", False),
                        ("1", True), ("true", True), ("on", True)):
        monkeypatch.setenv("FF_X", raw)
        assert ff("x") is expect  # 大小写不敏感


async def test_kb_search_kill_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared.kb_tool import search_knowledge_base
    monkeypatch.setenv("FF_KB_SEARCH", "0")
    out = await search_knowledge_base("退货政策")
    assert out["hits"] == [] and "维护" in out["note"]  # 关掉=如实说，不碰库


def test_approval_schema_has_unique_pending_index() -> None:
    """压测抓出的竞态(200并发建5张单)用部分唯一索引根治——schema 里必须有这道兜底。"""
    from poc_pharma.shared.approval_gate import _SCHEMA_SQL
    assert "uq_approval_pending" in _SCHEMA_SQL
    assert "WHERE status='PENDING'" in _SCHEMA_SQL
