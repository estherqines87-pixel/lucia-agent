"""二级绝对化用语守卫测试（兜底网）。"""

from __future__ import annotations

from poc_pharma.shared.claim_guard import _SOFT_NOTE, scan_absolute_claims, soften_absolute_claims


def test_scan_hits_absolute_terms() -> None:
    hits = scan_absolute_claims("本品保证最低价、可包治百病、疗效100%")
    assert "保证最低价" in hits
    assert "包治" in hits
    assert "100%" in hits


def test_scan_clean_text_no_hits() -> None:
    assert scan_absolute_claims("国药正品，多省份当日配送，按核实资料介绍") == []


def test_soften_appends_note_on_hit() -> None:
    out = soften_absolute_claims("我们保证最低价")
    assert "我们保证最低价" in out
    assert _SOFT_NOTE in out


def test_soften_passthrough_clean() -> None:
    assert soften_absolute_claims("正常合规话术") == "正常合规话术"


def test_soften_empty_safe() -> None:
    assert soften_absolute_claims("") == ""
