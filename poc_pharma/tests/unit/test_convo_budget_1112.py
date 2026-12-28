"""对话预算调到 30 万字。

锁住三件事：
1. 默认预算 300000（env CONVO_HUB_BUDGET_CHARS 仍可改）；
2. 读取端：同事用 1M 窗口的型号才用满预算，其余（20 万窗口或别家模型）回 48000——宁可少读，绝不把请求撑爆；
3. main 判压缩时，轮次数到了 FETCH_TURNS（读取端一次最多取的行数）也算写满、压完留的行数在上限以内，超出的必须进摘要，
   不会两头都不在（写满才压、一次压到约八成·行为锁见 test_decisions_cost_1113）。
"""
from __future__ import annotations

from pathlib import Path

from poc_pharma.shared import brain_tiers as bt
from poc_pharma.shared import hub_transcript as ht
from poc_pharma.shared import model_registry as mr

_SRC = (Path(__file__).resolve().parents[2] / "shared" / "hub_transcript.py").read_text(encoding="utf-8")


def test_默认预算30万字_env可改(monkeypatch) -> None:
    monkeypatch.delenv("CONVO_HUB_BUDGET_CHARS", raising=False)
    assert ht.budget_chars() == 300000
    monkeypatch.setenv("CONVO_HUB_BUDGET_CHARS", "120000")
    assert ht.budget_chars() == 120000


def test_1M窗口型号用满预算(monkeypatch) -> None:
    monkeypatch.delenv("CONVO_HUB_BUDGET_CHARS", raising=False)
    for m in (bt.MAX, bt.MAX55, bt.STD, bt.STD5):
        tok = mr.current_model.set(m)
        try:
            assert ht.reader_budget() == 300000, m
        finally:
            mr.current_model.reset(tok)


def test_短窗口或别家型号回48000(monkeypatch) -> None:
    monkeypatch.delenv("CONVO_HUB_BUDGET_CHARS", raising=False)
    for m in (bt.LITE, "deepseek-chat", "some-other-model"):
        tok = mr.current_model.set(m)
        try:
            assert ht.reader_budget() == ht.SHORT_CTX_BUDGET == 48000, m
        finally:
            mr.current_model.reset(tok)
    # 预算本身调得比 48000 还小时，读取端跟着小（取两者较小）
    monkeypatch.setenv("CONVO_HUB_BUDGET_CHARS", "20000")
    tok = mr.current_model.set(bt.LITE)
    try:
        assert ht.reader_budget() == 20000
    finally:
        mr.current_model.reset(tok)


def test_型号读不出来按短窗口(monkeypatch) -> None:
    monkeypatch.delenv("CONVO_HUB_BUDGET_CHARS", raising=False)

    def _boom(_default: str) -> str:
        raise RuntimeError("x")
    monkeypatch.setattr(mr, "effective_model", _boom)
    assert ht.reader_budget() == 48000


def test_读取端用reader_budget_压缩端按行数封顶() -> None:
    load_seg = _SRC.split("async def load(", 1)[1].split("\nasync def ", 1)[0]
    assert "left = reader_budget()" in load_seg and "left = budget_chars()" not in load_seg
    assert "len(rows) >= FETCH_TURNS" in _SRC and "n_in >= max_rows" in _SRC


def test_明文不写模型名() -> None:
    seg = _SRC.split("def _long_ctx_model", 1)[1][:800]
    assert "claude-" not in seg and "bt.MAX55" in seg
