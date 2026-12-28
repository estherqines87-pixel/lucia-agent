"""反问会话状态 clarify_session：TTL 存储 + 答案判定（纯单测，无 DB/LLM）。

覆盖修「反问后答品名丢原始意图」bug 的状态层：记住/取出/一次性/过期/答案识别。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import clarify_session as cs


@pytest.fixture(autouse=True)
def _clean_store():
    cs._store.clear()
    yield
    cs._store.clear()


def test_remember_and_pop_roundtrip() -> None:
    cs.remember("chat1", "给我维C的话术", "维C银翘片 还是 维生素C片?", ["维C银翘片", "维生素C片"])
    p = cs.pop_pending("chat1")
    assert p is not None
    assert p.original_message == "给我维C的话术"
    assert p.groups == ["维C银翘片", "维生素C片"]


def test_pop_is_one_shot() -> None:
    """取出即清：同一 pending 只能回放一次。"""
    cs.remember("chat1", "m", "c", ["A", "B"])
    assert cs.pop_pending("chat1") is not None
    assert cs.pop_pending("chat1") is None


def test_pop_none_for_unknown_or_blank_session() -> None:
    assert cs.pop_pending("nope") is None
    assert cs.pop_pending(None) is None
    assert cs.pop_pending("") is None


def test_remember_blank_session_is_noop() -> None:
    """无 session_id（如直连无 chat_id）→ 不记，优雅降级为无状态。"""
    cs.remember(None, "m", "c", ["A"])
    cs.remember("", "m", "c", ["A"])
    assert cs._store == {}


def test_ttl_expiry() -> None:
    cs.remember("chat1", "m", "c", ["A", "B"])
    # 把时间戳推到 TTL 之外 → pop 视作过期返回 None（并清掉）
    cs._store["chat1"].ts -= cs._TTL + 10
    assert cs.pop_pending("chat1") is None


def test_is_answer_to_full_name() -> None:
    groups = ["维C银翘片", "维生素C片"]
    assert cs.is_answer_to("维C银翘片", groups) is True
    assert cs.is_answer_to("我要维生素C片", groups) is True  # 含完整候选名


def test_is_answer_to_substring_guard() -> None:
    groups = ["维C银翘片", "维生素C片"]
    assert cs.is_answer_to("维C银翘", groups) is True  # ≥2 字实质子串
    assert cs.is_answer_to("C", groups) is False  # 单字不算（挡误判）


def test_is_answer_to_ordinal() -> None:
    groups = ["维C银翘片", "维生素C片"]
    assert cs.is_answer_to("1", groups) is True
    assert cs.is_answer_to("第一个", groups) is True
    assert cs.is_answer_to("二", groups) is True
    assert cs.is_answer_to("3", groups) is False  # 超出候选数
    assert cs.is_answer_to("第3个", groups) is False


def test_is_answer_to_unrelated() -> None:
    groups = ["维C银翘片", "维生素C片"]
    assert cs.is_answer_to("帮我查阿莫西林价格", groups) is False
    assert cs.is_answer_to("", groups) is False
    assert cs.is_answer_to("维C银翘片", []) is False


def test_resolve_selection_digits_and_chinese() -> None:
    """序号 → 品名的确定性映射（「2」「第二个」「二」都认）。"""
    groups = ["维C银翘片", "维生素C片"]
    assert cs.resolve_selection("1", groups) == "维C银翘片"
    assert cs.resolve_selection("2", groups) == "维生素C片"
    assert cs.resolve_selection("第二个", groups) == "维生素C片"
    assert cs.resolve_selection("二", groups) == "维生素C片"
    assert cs.resolve_selection(" 第 1 个 ", groups) == "维C银翘片"


def test_resolve_selection_non_ordinal_returns_none() -> None:
    """非序号/越界 → None（调用方按原话处理，不误翻译）。"""
    groups = ["维C银翘片", "维生素C片"]
    assert cs.resolve_selection("维C银翘片", groups) is None  # 品名本身不翻译
    assert cs.resolve_selection("3", groups) is None  # 越界
    assert cs.resolve_selection("12", groups) is None  # 两位数不是序号
    assert cs.resolve_selection("", groups) is None
    assert cs.resolve_selection("2", []) is None
