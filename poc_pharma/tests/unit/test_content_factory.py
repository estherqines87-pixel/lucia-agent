"""内容工厂行为锁（全清令）。

铁律：①上限硬闸——选题≤6、渠道≤3、总稿≤18（超出如实说明只取前 N）；②每篇出口过
价格红线双保险(filter_rx_price→rx_scrub)+claim_guard 绝对化软化；③台账留痕失败如实 False
不阻断出稿；④渠道风格三件套齐且非法渠道回落全渠道；⑤没写成的篇如实点名不装成功。
"""
from __future__ import annotations

from typing import Any

import pytest

import poc_pharma.agents.sales.capabilities.content_factory as cf


@pytest.fixture(autouse=True)
def _no_draft_db(monkeypatch):
    """出稿落草稿库走真库——本文件只测出稿本身，草稿库专测在 test_content_center_1018。"""
    async def _save(pieces: Any) -> dict:
        return {"ids": [], "note": ""}

    monkeypatch.setattr(cf, "_save_drafts", _save)


async def test_上限硬闸_选题渠道总稿(monkeypatch):
    async def _piece(brief: str, topic: str, channel: str, brand: str) -> str:
        return f"{topic}-{channel}-正文"

    async def _brand() -> str:
        return ""

    async def _log(pieces: Any) -> bool:
        return True

    monkeypatch.setattr(cf, "_write_piece", _piece)
    monkeypatch.setattr(cf, "_brand_context", _brand)
    monkeypatch.setattr(cf, "_log_ledger", _log)
    topics = [f"题{i}" for i in range(9)]     # 超 6 上限
    r = await cf.produce_content_batch("简介", topics=topics)
    assert r["ok"] and len(r["topics"]) == 6, "选题超限只取前 6"
    assert "只取前 6" in r["note"], "丢弃必须如实说明"
    assert len(r["pieces"]) <= 18, "总稿硬上限 18"
    assert set(r["channels"]) == {"公众号", "朋友圈", "海报"}

    r2 = await cf.produce_content_batch("简介", topics=["A"], channels=["海报", "抖音"])
    assert r2["channels"] == ["海报"], "非法渠道剔除"


async def test_出口三重闸_顺序与生效(monkeypatch):
    calls: list[str] = []
    from poc_pharma.shared import claim_guard, rx_filter, rx_scrub

    def _frp(text: str, ctx: str) -> str:
        calls.append("filter_rx_price")
        return text

    async def _scrub(text: str) -> str:
        calls.append("rx_scrub")
        return text

    def _soften(text: str) -> str:
        calls.append("claim_guard")
        return text.replace("最强", "很强")

    monkeypatch.setattr(rx_filter, "filter_rx_price", _frp)
    monkeypatch.setattr(rx_scrub, "scrub_text", _scrub)
    monkeypatch.setattr(claim_guard, "soften_absolute_claims", _soften)
    out = await cf._polish("我们是最强的服务")
    assert out == "我们是很强的服务", "绝对化用语必须软化"
    assert calls == ["filter_rx_price", "rx_scrub", "claim_guard"], "承重门→文本闸→合规闸顺序锁死"


async def test_台账失败如实_失败篇点名(monkeypatch):
    async def _piece(brief: str, topic: str, channel: str, brand: str) -> str:
        return "" if channel == "海报" else "正文"

    async def _brand() -> str:
        return ""

    async def _log(pieces: Any) -> bool:
        return False    # 台账挂了

    monkeypatch.setattr(cf, "_write_piece", _piece)
    monkeypatch.setattr(cf, "_brand_context", _brand)
    monkeypatch.setattr(cf, "_log_ledger", _log)
    r = await cf.produce_content_batch("简介", topics=["新品上市"])
    assert r["ok"] is True and len(r["pieces"]) == 2
    assert r["ledger_logged"] is False, "台账失败必须如实 False"
    assert "没写成" in r["note"] and "海报" in r["note"], "失败篇如实点名"


async def test_空输入诚实报错():
    r = await cf.produce_content_batch("")
    assert r["ok"] is False and "简介" in r["error"]


def test_渠道风格三件套():
    assert set(cf._CHANNEL_STYLES) == {"公众号", "朋友圈", "海报"}
    assert "80 字" in cf._CHANNEL_STYLES["朋友圈"]
    assert "主标题" in cf._CHANNEL_STYLES["海报"]
