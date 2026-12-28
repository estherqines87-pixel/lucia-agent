"""db_client 纯函数测试（不连数据库）：_resolve_dsn / _expand_keyword。

只测纯逻辑，不触发任何 asyncpg 连接。
"""

from __future__ import annotations

import pytest

from poc_pharma.db.db_client import _NAME_SYNONYMS, DEFAULT_DSN, _expand_keyword, _resolve_dsn

# ── _resolve_dsn：显式 dsn > 环境变量 POC_POSTGRES_DSN > DEFAULT_DSN ──

def test_resolve_dsn_explicit_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POC_POSTGRES_DSN", "postgresql://env/db")
    assert _resolve_dsn("postgresql://explicit/db") == "postgresql://explicit/db"


def test_resolve_dsn_env_used_when_no_explicit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POC_POSTGRES_DSN", "postgresql://env/db")
    assert _resolve_dsn(None) == "postgresql://env/db"


def test_resolve_dsn_falls_back_to_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POC_POSTGRES_DSN", raising=False)
    assert _resolve_dsn(None) == DEFAULT_DSN
    assert _resolve_dsn() == DEFAULT_DSN  # 默认参数同 None


# ── _expand_keyword：维C/VC 同义扩展，其它原样，空值安全 ──

def test_expand_weiC_to_both_forms() -> None:
    assert _expand_keyword("维C") == ["维C", "维生素C"]


def test_expand_VC_prepends_original_then_synonyms() -> None:
    """'VC' 不在同义列表里 → 原词置前，再接同义写法。"""
    assert _expand_keyword("VC") == ["VC", "维C", "维生素C"]
    assert _expand_keyword("vc") == ["vc", "维C", "维生素C"]
    assert _expand_keyword("维c") == ["维c", "维C", "维生素C"]


def test_expand_weishengsuC_also_hits_both_forms() -> None:
    """口径反转：「维生素C」也要两类都命中（维C银翘片+维生素C片）→ 反问。"""
    assert _expand_keyword("维生素C") == ["维C", "维生素C"]
    assert _expand_keyword("维生素c") == ["维生素c", "维C", "维生素C"]


def test_expand_unknown_keyword_returns_itself() -> None:
    assert _expand_keyword("阿莫西林") == ["阿莫西林"]


def test_expand_strips_whitespace() -> None:
    assert _expand_keyword("  维C  ") == ["维C", "维生素C"]


def test_expand_empty_and_none_are_safe() -> None:
    assert _expand_keyword("") == []
    assert _expand_keyword(None) == []
    assert _expand_keyword("   ") == []


def test_expand_result_is_deduped_and_order_preserved() -> None:
    """返回列表去重且保序（不应出现重复写法）。"""
    for kw in _NAME_SYNONYMS:
        out = _expand_keyword(kw)
        assert len(out) == len(set(out))
