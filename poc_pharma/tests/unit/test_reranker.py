"""二审复核员：交叉编码器精排。不可用/关/空 → 回落(None)，绝不让检索瘫掉。"""
from __future__ import annotations

from poc_pharma.shared import reranker as rr


class FakeModel:
    def __init__(self, scores):
        self.scores = scores

    def rerank(self, query, docs):
        return self.scores


async def test_精排按分数重排取topk(monkeypatch) -> None:
    monkeypatch.setenv("RERANK_ENABLED", "1")
    monkeypatch.setattr(rr, "_get_model", lambda: FakeModel([0.1, 0.9, 0.5]))
    items = [{"text": "a", "source_name": "A"}, {"text": "b", "source_name": "B"},
             {"text": "c", "source_name": "C"}]
    out = await rr.rerank("q", items, top_k=2)
    assert [i["source_name"] for i in out] == ["B", "C"]   # 0.9, 0.5
    assert out[0]["rerank_score"] == 0.9


async def test_模型不可用_返回None回落(monkeypatch) -> None:
    monkeypatch.setenv("RERANK_ENABLED", "1")
    monkeypatch.setattr(rr, "_get_model", lambda: None)
    out = await rr.rerank("q", [{"text": "a"}], top_k=1)
    assert out is None


async def test_关闭时_返回None(monkeypatch) -> None:
    monkeypatch.setenv("RERANK_ENABLED", "0")
    out = await rr.rerank("q", [{"text": "a"}], top_k=1)
    assert out is None


async def test_空候选_返回None(monkeypatch) -> None:
    monkeypatch.setenv("RERANK_ENABLED", "1")
    out = await rr.rerank("q", [], top_k=3)
    assert out is None


async def test_分数数目不符_回落(monkeypatch) -> None:
    monkeypatch.setenv("RERANK_ENABLED", "1")
    monkeypatch.setattr(rr, "_get_model", lambda: FakeModel([0.5]))  # 只返1个分，候选2个
    out = await rr.rerank("q", [{"text": "a"}, {"text": "b"}], top_k=2)
    assert out is None


def test_should_rerank_短问跳过_长问走(monkeypatch) -> None:
    monkeypatch.setenv("RERANK_ENABLED", "1")
    monkeypatch.setattr(rr, "_MIN_LEN", 6)
    assert rr.should_rerank("买的药能退吗怎么退") is True       # 够长 → 走二审
    assert rr.should_rerank("退货") is False                   # 太短 → 跳过省延迟
    assert rr.should_rerank("   ") is False


def test_should_rerank_关闭时恒False(monkeypatch) -> None:
    monkeypatch.setenv("RERANK_ENABLED", "0")
    assert rr.should_rerank("买的药能退吗怎么退") is False


def test_按agent限载_只允许名单内(monkeypatch) -> None:
    monkeypatch.setenv("RERANK_ENABLED", "1")
    monkeypatch.setattr(rr, "_MIN_LEN", 6)
    monkeypatch.setenv("RERANK_AGENTS", "concierge")
    from poc_pharma.shared.operator_context import current_agent
    t = current_agent.set("concierge")
    try:
        assert rr.should_rerank("买的药能退吗怎么退") is True       # 名单内 → 走
    finally:
        current_agent.reset(t)
    t = current_agent.set("sales")
    try:
        assert rr.should_rerank("买的药能退吗怎么退") is False      # 名单外 → 不走(省内存)
    finally:
        current_agent.reset(t)


def test_按agent限载_空名单默认全允许(monkeypatch) -> None:
    monkeypatch.setenv("RERANK_ENABLED", "1")
    monkeypatch.setattr(rr, "_MIN_LEN", 6)
    monkeypatch.delenv("RERANK_AGENTS", raising=False)
    assert rr.should_rerank("买的药能退吗怎么退") is True            # 默认不限


async def test_精排记延迟指标(monkeypatch) -> None:
    monkeypatch.setenv("RERANK_ENABLED", "1")
    monkeypatch.setattr(rr, "_get_model", lambda: FakeModel([0.3, 0.7]))
    seen = {}
    monkeypatch.setattr(rr, "_observe", lambda s, o: seen.update(sec=s, outcome=o))
    out = await rr.rerank("q", [{"text": "a"}, {"text": "b"}], top_k=1)
    assert out and seen.get("outcome") == "ok" and seen["sec"] >= 0
