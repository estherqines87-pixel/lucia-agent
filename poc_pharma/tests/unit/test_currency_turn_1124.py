"""本企业货币告诉同事（二轮中央实测）。

马来西亚演示企业（本币 MYR）英文出报价单：PDF 是 RM，Aria 的回复却写「¥20,510.00」——报价工具结果里的合计只有数字，
同事自己猜货币。修：①报价结果带 `total_display`（money.fmt）与 `currency`；②本次请求币种不是人民币时，每轮「系统附加」块
多一句告诉同事用哪个符号（llm_cache.turn_blocks → money.turn_block）；人民币（没设过的默认）一个字不多。
"""
import contextvars
from pathlib import Path

from poc_pharma.shared import llm_cache, money, turn_lang

ROOT = Path(__file__).resolve().parents[2]


def _run(fn):
    return contextvars.copy_context().run(fn)


def test_default_cny_no_block(monkeypatch) -> None:
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)

    def go():
        money.use_request_currency("")
        return money.turn_block(), [b for b in llm_cache.turn_blocks(memory=False) if "货币" in b.get("text", "")]
    blk, in_turn = _run(go)
    assert blk == [] and in_turn == []


def test_cny_enterprise_no_block(monkeypatch) -> None:
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)

    def go():
        money.use_request_currency("CNY")
        return money.turn_block()
    assert _run(go) == []


def test_myr_enterprise_block_zh_and_en(monkeypatch) -> None:
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)

    def zh():
        money.use_request_currency("MYR")
        return money.turn_block()
    b = _run(zh)
    assert len(b) == 1 and "「RM」" in b[0]["text"] and "MYR" in b[0]["text"] and "不要换算" in b[0]["text"]

    def en():
        money.use_request_currency("MYR")
        tok = turn_lang.begin("Make a quote for Sample Trading please")
        try:
            return money.turn_block(), [x for x in llm_cache.turn_blocks(memory=False) if "Company currency" in x.get("text", "")]
        finally:
            turn_lang.end(tok)
    b2, in_turn = _run(en)
    assert '"RM"' in b2[0]["text"] and "do not convert" in b2[0]["text"]
    assert len(in_turn) == 1           # 经 llm_cache 唯一出口进「系统附加·本轮」块


def test_price_currency_env_counts(monkeypatch) -> None:
    monkeypatch.setenv("PRICE_CURRENCY", "USD")

    def go():
        money.use_request_currency("")
        return money.turn_block()
    b = _run(go)
    assert b and "「$」" in b[0]["text"]


def test_quotation_result_carries_display_and_currency() -> None:
    src = (ROOT / "agents/sales/capabilities/quotation_gen.py").read_text(encoding="utf-8")
    assert '"total_display": money.fmt(total)' in src and '"currency": money.currency()' in src

    def go():
        money.use_request_currency("MYR")
        return money.fmt(20510)
    assert _run(go) == "RM 20,510.00"


def test_quotation_result_says_customer_on_file() -> None:
    """录制实测：老客户报价，Aria 却说「还没建档、按标准价」——结果里没写是不是老客户，同事自己猜。现在写明。"""
    src = (ROOT / "agents/sales/capabilities/quotation_gen.py").read_text(encoding="utf-8")
    i = src.index('result["is_new_customer"] = True')
    tail = src[i:i + 600]
    assert 'result["customer_on_file"] = True' in tail and 'result["customer_tier"]' in tail
