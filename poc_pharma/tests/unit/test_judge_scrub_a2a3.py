"""判断引擎 A2 supersedes / A3 deposit_prepass 送 Jev 前过 rx_scrub（L 路）。

背景：judge.mask 只打码手机/证件/邮箱/卡号/open_id/密钥，**品名与金额保留**（设计如此）。知识库节选（新资料 1500 字 +
旧资料 500 字）与经验条目（600 字）原文直接出境到第三方判断模型 → 受管制品名+价格可能同现外泄。只补了 C2（
kb_sufficient），S1 同口径；本批补 A2/A3。

锁：① 送出的 state 是清洗后的文本（受管制品名+价格同现 → 价格抹成占位）；② 清洗失败 → 不送、走原路
（A2 返回 None、A3 该条不进结果=交大模型）；③ 源码锁：两个落点都经 _scrubbed。
"""
from __future__ import annotations

import pathlib
import re

import pytest

from poc_pharma.shared import judge, judge_slots, rx_scrub

_SRC = pathlib.Path(judge_slots.__file__).read_text(encoding="utf-8")


def _resp(answers: dict) -> dict:
    return {"model": "jev-test", "answers": answers, "usage": {"input_tokens": 50, "output_tokens": 0}}


@pytest.fixture
def jev_on(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-test-key")
    monkeypatch.delenv("FF_JEV", raising=False)
    yield


@pytest.fixture
def scrub_spy(monkeypatch):
    """替身清洗器：记录每次送进来的文本，把「¥30」抹成占位（真 rx_scrub 要查库里的受管制品名·这里只验链路）。"""
    calls: list[str] = []

    async def fake(text: str) -> str:
        calls.append(text)
        return text.replace("¥30", "【依规不显示】")
    monkeypatch.setattr(rx_scrub, "scrub_text", fake)
    return calls


# ── A2 supersedes ──────────────────────────────────────────────────────────────
async def test_supersedes_sends_scrubbed_text(jev_on, scrub_spy, monkeypatch):
    seen: dict = {}

    async def post(payload, timeout):
        seen.update(payload)
        return _resp({"supersedes": {"type": "noul", "noul": 0.95}})
    monkeypatch.setattr(judge, "_post", post)

    out = await judge_slots.supersedes("受管制品A 2026 价目 出厂价 ¥30", "受管制品A 2025 价目 出厂价 ¥30")
    assert out is True                                   # 判定逻辑不变
    state = seen["state"]
    assert "¥30" not in state["新资料"] and "¥30" not in state["旧资料"]
    assert "【依规不显示】" in state["新资料"] and "【依规不显示】" in state["旧资料"]
    assert len(scrub_spy) == 2, "新旧两段都要过清洗"


async def test_supersedes_scrub_failure_goes_original_path(jev_on, monkeypatch):
    async def boom(text: str) -> str:
        raise RuntimeError("名单服务不可用")
    monkeypatch.setattr(rx_scrub, "scrub_text", boom)
    called: list[int] = []

    async def post(payload, timeout):
        called.append(1)
        return _resp({"supersedes": {"type": "noul", "noul": 0.95}})
    monkeypatch.setattr(judge, "_post", post)

    assert await judge_slots.supersedes("新资料", "旧资料") is None   # None=走原路（大模型）
    assert not called, "清洗失败绝不把原文送出去"


async def test_supersedes_plain_text_untouched(jev_on, scrub_spy, monkeypatch):
    """没有价格/没有受管制品名的普通文本：清洗器原样返回，送出去的就是原文（行为与接入前一致）。"""
    seen: dict = {}

    async def post(payload, timeout):
        seen.update(payload)
        return _resp({"supersedes": {"type": "noul", "noul": 0.25}})
    monkeypatch.setattr(judge, "_post", post)
    assert await judge_slots.supersedes("退货流程 2026 版", "退货流程 2025 版") is False
    assert seen["state"] == {"新资料": "退货流程 2026 版", "旧资料": "退货流程 2025 版"}


# ── A3 deposit_prepass ─────────────────────────────────────────────────────────
async def test_deposit_prepass_sends_scrubbed_items_and_titles(jev_on, scrub_spy, monkeypatch):
    seen: list[dict] = []

    async def post(payload, timeout):
        seen.append(payload)
        return _resp({k: {"type": "noul", "noul": 0.97} for k in judge_slots._DEPOSIT_Q})
    monkeypatch.setattr(judge, "_post", post)

    items = [{"title": "报价话术", "content": "受管制品A 报价 ¥30 前先核对资质"}]
    out = await judge_slots.deposit_prepass(items, ["旧经验 受管制品A ¥30"])
    assert out == {0: "pass"}                            # 判定逻辑不变
    st = seen[0]["state"]
    assert "¥30" not in st["新条目"] and "¥30" not in st["已沉淀经验标题"]
    assert "【依规不显示】" in st["新条目"]
    assert len(scrub_spy) == 2, "标题串一次 + 条目一次"


async def test_deposit_prepass_scrub_failure_skips_that_item(jev_on, monkeypatch):
    async def flaky(text: str) -> str:
        if "坏" in text:
            raise RuntimeError("清洗失败")
        return text
    monkeypatch.setattr(rx_scrub, "scrub_text", flaky)
    seen: list[dict] = []

    async def post(payload, timeout):
        seen.append(payload)
        return _resp({k: {"type": "noul", "noul": 0.97} for k in judge_slots._DEPOSIT_Q})
    monkeypatch.setattr(judge, "_post", post)

    items = [{"title": "好条目", "content": "先问近况再谈新品"},
             {"title": "坏条目", "content": "清洗会炸的那条"}]
    out = await judge_slots.deposit_prepass(items, [])
    assert out == {0: "pass"} and 1 not in out, "清洗失败的那条不送=交大模型（原路），其余照常"
    assert len(seen) == 1 and "坏" not in str(seen[0]["state"])


async def test_deposit_prepass_titles_scrub_failure_all_original_path(jev_on, monkeypatch):
    async def boom(text: str) -> str:
        raise RuntimeError("清洗失败")
    monkeypatch.setattr(rx_scrub, "scrub_text", boom)
    called: list[int] = []

    async def post(payload, timeout):
        called.append(1)
        return _resp({})
    monkeypatch.setattr(judge, "_post", post)
    assert await judge_slots.deposit_prepass([{"title": "t", "content": "c"}], ["旧标题"]) == {}
    assert not called


# ── 源码锁 ─────────────────────────────────────────────────────────────────────
def _func_body(name: str) -> str:
    m = re.search(rf"\nasync def {name}\(.*?(?=\n(?:async )?def |\n# ──|\Z)", _SRC, re.S)
    assert m, f"judge_slots 里找不到 {name}"
    return m.group(0)


def test_source_lock_a2_a3_go_through_scrub() -> None:
    assert _func_body("supersedes").count("_scrubbed(") == 2, "A2 新旧两段都要过清洗"
    assert _func_body("deposit_prepass").count("_scrubbed(") == 2, "A3 标题串与条目都要过清洗"
    assert "rx_scrub" in _func_body("_scrub_material"), "清洗器唯一来源=rx_scrub（价格红线文本侧）"
    # C2/S1 原口径不变
    assert "_scrub_material(" in _func_body("kb_sufficient")
    assert "_scrub_material(" in _func_body("selftest_answerable")
