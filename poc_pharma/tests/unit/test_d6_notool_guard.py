# ruff: noqa: N802  （中文测试名里有 Iris / Esther / Aria 等大小写混排·与同类测试文件同口径）
"""第 1 条（P8＝A）：Iris、Esther 也加「没查工具就报价 → 换固定话术」——全部用替身，不调任何真接口。

- 本轮一个工具都没真执行、回答里有价格写法 / 受管制品名（Esther 另含经营数字）→ 固定话术（与 Aria / Atlas 同一句）；
- 调过工具的轮次不动（价格由工具结果 + 输出层价格红线管）；普通寒暄不动；
- 用户自己这一轮给的数字被复述（改价前反问、照材料写话、总结上传的文件）不算凭印象报——但只对「逐个相同的数字」，
  回答里多出来的数字照换；受管制品名不豁免；转派材料里的「对话前情」不算本轮给的；
- Aria / Atlas 的判定逐字节不变（不传 given）；运维回退开关只关 Iris / Esther 这两处；
- 价格红线文件一个字没改（哈希对基线）、兜底模块仍在编译名单与出厂闸名单里。
"""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from poc_pharma.shared import approval_gate as ag
from poc_pharma.shared import brain_tiers as bt
from poc_pharma.shared import forced_tool_guard as ftg
from poc_pharma.shared import runtime_flags
from poc_pharma.shared.handoff_context import material_text

REPO = Path(__file__).resolve().parents[3]
PKG = REPO / "poc_pharma"
BASE = "69e2cc16"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("FF_CHAT_MEMORY", "FF_CONVO_ARCHIVE", "FF_MEMORY_CONTEXT", "FF_MEMORY_ROUTER",
              "FF_SEMCACHE", "FF_AUTO_MEMORY", "FF_CLOCK_CONTEXT", "FF_THINKING"):
        monkeypatch.setenv(k, "0")
    monkeypatch.setenv("APPROVAL_GATE", "0")
    for k in ("TYPESAFE_API_KEY", "SOUL_REMOTE_URL", "NO_TOOL_GUARD_WORKERS"):
        monkeypatch.delenv(k, raising=False)
    runtime_flags._CACHE.pop("FF_THINKING", None)
    from poc_pharma.shared import judge_slots, kb_tool
    monkeypatch.setattr(judge_slots, "risk_escalate", AsyncMock(return_value=(False, "")))
    monkeypatch.setattr(ag, "consume_approved", AsyncMock(return_value=None))

    async def _no_names() -> set[str]:
        return set()
    monkeypatch.setattr(kb_tool, "_rx_product_names", _no_names)


# ── 替身 ─────────────────────────────────────────────────────────────────────────
def _text(t: str) -> SimpleNamespace:
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=t)], stop_reason="end_turn", usage=None, model="m")


def _tools(*calls: tuple[str, dict[str, Any]]) -> SimpleNamespace:
    blocks = [SimpleNamespace(type="tool_use", id=f"tu_{i}", name=n, input=inp) for i, (n, inp) in enumerate(calls)]
    return SimpleNamespace(content=blocks, stop_reason="tool_use", usage=None, model="m")


class _Plain:
    def __init__(self, script: list[Any]) -> None:
        self.script, self.calls = list(script), 0
        self.messages = self

    async def create(self, **kw: Any) -> Any:
        self.calls += 1
        return self.script.pop(0) if self.script else _text("好的")


async def _iris(client: Any, message: str, blocks: list[dict[str, Any]] | None = None) -> str:
    from poc_pharma.agents.client import agent as client_mod
    return await client_mod.PharmaClientAgent(client, model=bt.MAX)._ask_once(
        message, content_blocks=blocks, session_id="dash:1:2:i")


async def _esther(client: Any, message: str, blocks: list[dict[str, Any]] | None = None) -> str:
    from poc_pharma.agents.secretary import agent as sec_mod
    return await sec_mod.PharmaSecretaryAgent(client, model=bt.MAX)._ask_once(
        message, content_blocks=blocks, session_id="dash:1:2:e")


# ═════════════ Iris ═════════════
async def test_Iris_没查工具就报价_换成固定话术() -> None:
    reply = await _iris(_Plain([_text("这款现在的协议价是 ¥88，比上月便宜")]), "张总那边的协议价是多少")
    assert reply.startswith(ftg.NO_DATA_REPLY) and "88" not in reply


async def test_Iris_没查工具提到受管制品类_也换(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import rx_categories
    monkeypatch.setattr(rx_categories, "_extra", {"医美针剂"})
    reply = await _iris(_Plain([_text("医美针剂这类客户一般复购很高")]), "这类客户怎么跟")
    assert reply.startswith(ftg.NO_DATA_REPLY) and "医美针剂" not in reply


async def test_Iris_没查工具提到受管制品名_用户自己给的数字也不豁免(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool

    async def _names() -> set[str]:
        return {"阿莫西林"}
    monkeypatch.setattr(kb_tool, "_rx_product_names", _names)
    reply = await _iris(_Plain([_text("好的，阿莫西林 改成 12 元")]), "把阿莫西林改成 12 元")
    assert reply.startswith(ftg.NO_DATA_REPLY) and "12" not in reply and "阿莫西林" not in reply


async def test_Iris_普通寒暄与不带数字的反问_照常给() -> None:
    assert await _iris(_Plain([_text("在的，要记哪位客户的跟进？")]), "在吗") == "在的，要记哪位客户的跟进？"


async def test_Iris_复述用户这一轮自己给的价格_反问不被换() -> None:
    q = "你是要把正常价改成 ¥50，还是只做一段时间的活动价 50 元？"
    assert await _iris(_Plain([_text(q)]), "把维C的价格改成50元") == q


async def test_Iris_复述之外多报了一个数字_照换() -> None:
    reply = await _iris(_Plain([_text("现在是 ¥80，你要改成 ¥50 对吗？")]), "把维C的价格改成50元")
    assert reply.startswith(ftg.NO_DATA_REPLY) and "80" not in reply


async def test_Iris_真调了工具的轮次_不动(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.client import agent as client_mod
    monkeypatch.setattr(client_mod, "run_tool", AsyncMock(return_value={"status": "ok", "price": 88}))
    client = _Plain([_tools(("price_history", {"product": "维C"})), _text("查到了：维C 现在 ¥88")])
    reply = await _iris(client, "维C现在什么价")
    assert "¥88" in reply and ftg.NO_DATA_REPLY not in reply


async def test_Iris_经营数字不在这一道里_Esther也不含了() -> None:
    """（修复 F4）：Esther 原来另判经营数字，「有 7 位 AI 同事」「还有 3 件事」这类正常回答整段被换——去掉了，两位都只判价格写
    法与受管制品名。"""
    a = "这个月新增了 12 位客户，转化 30%"
    assert (await _iris(_Plain([_text(a)]), "最近怎么样")).startswith(a)
    assert (await _esther(_Plain([_text(a)]), "最近怎么样")).startswith(a)


# ═════════════ Esther ═════════════
async def test_Esther_没查工具就报价_换成固定话术() -> None:
    reply = await _esther(_Plain([_text("我记得那单报的是 3200 元一箱")]), "上次给李总报的多少")
    assert reply.startswith(ftg.NO_DATA_REPLY) and "3200" not in reply


async def test_Esther_没查工具说经营数字_不再换_带价格写法的照换() -> None:
    """修复 F4：经营数字那一项去掉（误伤重）；价格写法照换。"""
    a = "本月营收大约 120 万，同比涨了 15%"
    assert (await _esther(_Plain([_text(a)]), "这个月卖得怎么样")).startswith(a)
    reply = await _esther(_Plain([_text("那一单卖了 3200 元，同比涨了 15%")]), "这个月卖得怎么样")
    assert reply.startswith(ftg.NO_DATA_REPLY) and "3200" not in reply


async def test_Esther_普通回答_照常给() -> None:
    a = "好的，我这就转给团队，稍后把结果告诉你。"
    assert await _esther(_Plain([_text(a)]), "帮我问问进度") == a


async def test_Esther_照用户这一轮给的材料写话_数字逐个相同_不被换() -> None:
    msg = "帮我写一句话告诉王总：这批 200 件，单价 35 元，月底前发。"
    a = "王总您好，这批共 200 件，单价 35 元，我们月底前发出。"
    assert await _esther(_Plain([_text(a)]), msg) == a


async def test_Esther_总结上传的文件_数字来自文件文字_不被换_千分位与全角同一个数() -> None:
    msg = "总结一下这份报价单\n【文件 报价.xlsx 的内容】合计 12,500 元，共 3 箱，定金 30%"
    a = "这份报价单合计 12500 元，共 3 箱，定金 ３０%。"
    assert await _esther(_Plain([_text(a)]), msg) == a


async def test_Esther_转派材料里的本轮原话算_对话前情不算() -> None:
    pack = "【对话前情·仅供理解，不要向用户复述】\n用户：上月营收多少\n同事：上月营收 96 万"
    blocks = [{"type": "text", "text": material_text("帮我回复客户：定金 30%", pack)},
              {"type": "text", "text": "回复客户定金比例"}]
    ok = "可以这样回：定金 30%，其余发货前付清。"
    assert await _esther(_Plain([_text(ok)]), "回复客户定金比例", blocks) == ok
    stale = "上月那单报的是 96 元一箱，定金 30%。"      # 前情里的价不算本轮给的（修复 F4 后 Esther 只判价格写法）
    reply = await _esther(_Plain([_text(stale)]), "回复客户定金比例", blocks)
    assert reply.startswith(ftg.NO_DATA_REPLY) and "96" not in reply


async def test_Esther_真调了工具的轮次_不动(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.secretary import agent as sec_mod
    monkeypatch.setattr(sec_mod, "run_tool", AsyncMock(return_value={"ok": True, "reply": "团队：本月营收 120 万"}))
    client = _Plain([_tools(("relay_to_team", {"message": "本月营收"})), _text("团队回复：本月营收 120 万")])
    reply = await _esther(client, "问下团队本月营收")
    assert "120 万" in reply and ftg.NO_DATA_REPLY not in reply


async def test_运维回退开关_只关这两处_Aria不受影响(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_TOOL_GUARD_WORKERS", "0")
    a = "我记得那单报的是 3200 元一箱"
    assert (await _esther(_Plain([_text(a)]), "上次报的多少")).startswith(a)
    assert (await _iris(_Plain([_text(a)]), "上次报的多少")).startswith(a)
    from poc_pharma.agents.sales import agent as sales_mod
    monkeypatch.setattr(sales_mod, "query_product", AsyncMock(return_value={"needs_clarification": False}))
    r = await sales_mod.PharmaSalesAgent(_Plain([_text("维C 零售价 ¥12")]), model=bt.MAX)._ask_once(
        "维C多少钱", clarify=False, session_id="dash:1:2:s")
    assert r.startswith(ftg.NO_DATA_REPLY)


# ═════════════ 判定函数本身 ═════════════
async def test_不传given_与原判定逐条相同() -> None:
    cases = ["维C 零售价 ¥12", "单价：35", "合计 99.5 元", "USD 20 一盒", "您好，想看哪款产品？", "", "同比 15%"]
    for c in cases:
        assert await ftg.needs_data_reply(c) == await ftg.needs_data_reply(c, given="")
        assert await ftg.needs_data_reply(c, numbers=True) == await ftg.needs_data_reply(c, numbers=True, given="")
    assert await ftg.needs_data_reply("维C 零售价 ¥12") == "price"
    assert await ftg.needs_data_reply("同比 15%", numbers=True) == "number"


async def test_given_只遮逐个相同的数字_多一位少一位都不算() -> None:
    g = "改成 50 元，起订 1,000 件"
    assert await ftg.needs_data_reply("改成 ¥50 对吗", given=g) == ""
    assert await ftg.needs_data_reply("改成 ¥500 对吗", given=g) == "price"
    assert await ftg.needs_data_reply("改成 ¥5 对吗", given=g) == "price"
    assert await ftg.needs_data_reply("改成 ¥50.5 对吗", given=g) == "price"
    assert await ftg.needs_data_reply("起订 1000 件", numbers=True, given=g) == ""
    assert await ftg.needs_data_reply("起订 1000.00 件，单价 50.0 元", numbers=True, given=g) == ""
    assert await ftg.needs_data_reply("起订 100 件", numbers=True, given=g) == "number"


async def test_given里没有数字_等于没给() -> None:
    assert await ftg.needs_data_reply("大概 ¥30 吧", given="这个多少钱") == "price"


def test_given_text_只取文字块_前情截掉_坏输入不抛() -> None:
    pack = "【对话前情·仅供理解，不要向用户复述】\n同事：上次报 ¥77"
    blocks: list[Any] = [{"type": "image", "source": {"data": "9999"}},
                         {"type": "text", "text": material_text("本轮说 ¥33", pack)}, "乱入", None]
    g = ftg.given_text("原话 ¥11", blocks)
    assert "11" in g and "33" in g and "77" not in g and "9999" not in g
    assert ftg.given_text(None, object()) == ""
    assert ftg.given_text("x", [{"type": "text", "text": None}]).startswith("x")


def test_固定话术还是那一句_无数字无币种() -> None:
    t = ftg.NO_DATA_REPLY
    assert not re.search(r"\d|¥|￥|\$|元|RM", t) and "确认不了" in t and "缺的是" in t and "你可以" in t


# ═════════════ 结构锁 ═════════════
def test_两位同事的出口都接了_顺序在价格红线输出层之前() -> None:
    for rel, numbers in (("agents/client/agent.py", False), ("agents/secretary/agent.py", False)):   # 修复 F4：Esther 不再判经营数字
        src = (PKG / rel).read_text(encoding="utf-8")
        i = src.index("forced_tool_guard.needs_data_reply(")
        seg = src[i:i + 200]
        assert ("numbers=True" in seg) is numbers, rel
        assert "given=forced_tool_guard.given_text(message, content_blocks)" in seg, rel
        assert i < src.index("result = filter_rx_price(result, tool_results_text)"), rel
        assert "if not tools_called:" in src[i - 400:i], rel


def test_Aria与Atlas的调用没带given_口径没变() -> None:
    for rel in ("agents/sales/agent.py", "agents/cockpit/agent.py"):
        src = (PKG / rel).read_text(encoding="utf-8")
        i = src.index("forced_tool_guard.needs_data_reply(")
        assert "given" not in src[i:i + 120], rel


def test_兜底模块的字符串里没有出厂闸禁词() -> None:
    """编进 .so 的模块：字符串字面量不许有内部叙述词（出厂闸对 .so 解码后零容忍）。只查代码里的字面量（注释与文档串不进 .so）。"""
    import ast
    tree = ast.parse((PKG / "shared/forced_tool_guard.py").read_text("utf-8"))
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    lits = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]
    black = re.compile(r"知识包|价格红线|积分单价|计价系数|毛利率|克劳德|claude|anthropic|Lucia|Boss|Day ?[0-9]+|D 批", re.I)
    assert not [s for s in lits if black.search(s)]
