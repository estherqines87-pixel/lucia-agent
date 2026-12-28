# ruff: noqa: N802
"""复查后的补修 R1：买家前台问答最后一道闸——品名在上一轮时不命中。

前台「问一般问题」有 conversation_id 多轮上下文。原来最后一道闸只判本轮问句 + 答句：上一轮问「管制品A 有货吗」、这一轮只问
「那多少钱一盒」，答句「每盒 7128 元」原样出去。这是唯一允许匿名的对外出口。
修后：判定时带上这段对话里模型此刻看得到的前几轮（访客问句 + 我方答句·同一个窗口）；上文读不到 = 按命中处理；
这段对话命中过一次就记一笔，之后各轮一律按命中处理（品名滚出窗口也不放）。
"""
from __future__ import annotations

import inspect
import json
from typing import Any

import pytest

from poc_pharma.agents.concierge import storefront_api as sapi
from poc_pharma.agents.concierge.agent import STOREFRONT_FRAME
from poc_pharma.shared import chat_memory, compute_guard
from poc_pharma.tests.unit._stable import stable

SID = "agentsf:ask:0123456789abcdef"
PRICE_REPLY = "每盒 7128 元，10 盒起订。"


class _Redis:
    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}
        self.keys: dict[str, tuple[str, int | None]] = {}
        self.fail = False

    async def lrange(self, key: str, a: int, b: int) -> list[str]:
        if self.fail:
            raise ConnectionError("down")
        return self.lists.get(key, [])[a:b + 1]

    async def exists(self, key: str) -> int:
        if self.fail:
            raise ConnectionError("down")
        return int(key in self.keys)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        if self.fail:
            raise ConnectionError("down")
        self.keys[key] = (value, ex)
        return True

    def turn(self, sid: str, q: str, a: str) -> None:
        """照 chat_memory.append 的存法：新的在前；访客问句带着那段固定提示语。"""
        lst = self.lists.setdefault(chat_memory._key("concierge", sid), [])
        lst.insert(0, json.dumps({"role": "user", "content": STOREFRONT_FRAME + q}, ensure_ascii=False))
        lst.insert(0, json.dumps({"role": "assistant", "content": a}, ensure_ascii=False))


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    box: dict[str, Any] = {"names": {"管制品A", "管制品类", "RX001"}, "redis": _Redis(), "memory": True}

    async def _names() -> set[str] | None:
        return None if box["names"] is None else set(box["names"])

    async def _kb() -> list[str]:
        return ["管制品A"]

    async def _rev(q: str, r: str, **kw: Any) -> str:
        return r

    async def _redis() -> Any:
        return box["redis"]
    monkeypatch.setattr(compute_guard, "restricted_names", _names)
    monkeypatch.setattr("poc_pharma.shared.kb_tool._rx_product_names", _kb)
    monkeypatch.setattr("poc_pharma.shared.output_reviewer.review", _rev)
    monkeypatch.setattr(chat_memory, "_get_redis", _redis)
    monkeypatch.setattr(chat_memory, "_enabled", lambda: bool(box["memory"]))
    return box


async def _ask(env: dict[str, Any], q: str, reply: str, sid: str = SID) -> str:
    """照 op_ask 的顺序：Ann 答完（这一轮已经记进对话记忆）→ 过最后一道闸。"""
    env["redis"].turn(sid, q, reply)
    return await sapi._guard_answer(q, reply, sid)


async def test_y5_品名在上一轮问句_本轮只问多少钱_拦(env: dict[str, Any]) -> None:
    assert await _ask(env, "管制品A 有货吗？", "有货，可以预约到店咨询。") == "有货，可以预约到店咨询。"
    out = await _ask(env, "那多少钱一盒？", PRICE_REPLY)
    assert "7128" not in stable(out) and compute_guard.PLACEHOLDER in out


async def test_y5_品名只在上一轮我方答句里_拦(env: dict[str, Any]) -> None:
    await _ask(env, "你们有什么止痛的？", "有管制品A，也有普通品甲。")
    out = await _ask(env, "第一个多少钱一盒？", PRICE_REPLY)
    assert "7128" not in stable(out)


async def test_y5_上文读不到_按命中处理(env: dict[str, Any]) -> None:
    env["redis"].fail = True
    out = await sapi._guard_answer("那多少钱一盒？", PRICE_REPLY, SID)
    assert "7128" not in stable(out)
    env["redis"].fail = False
    env["redis"].lists[chat_memory._key("concierge", SID)] = ["不是 JSON"]        # 内容坏了也算读不到
    assert "7128" not in stable(await sapi._guard_answer("那多少钱一盒？", PRICE_REPLY, SID))


async def test_y5_命中过一次_品名滚出窗口也不放(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_memory, "MAX_TURNS", 2)                             # 模型只看得到最近 2 轮
    out = await _ask(env, "管制品A 多少钱一盒？", PRICE_REPLY)
    assert "7128" not in stable(out)
    mark = env["redis"].keys[sapi._RX_MARK + SID]
    assert mark[1] == chat_memory.TTL_SECONDS, "与对话记忆同样长的有效期"
    for q in ("营业到几点？", "在哪条街？", "能刷卡吗？"):
        await _ask(env, q, "可以的。")
    window = await env["redis"].lrange(chat_memory._key("concierge", SID), 0, chat_memory.MAX_TURNS * 2 - 1)
    assert "管制品A" not in "".join(window), "品名已经滚出模型看得到的窗口"
    out = await _ask(env, "刚才说的价格再说一遍？", PRICE_REPLY)                   # 模型自己说过的话可能还记得
    assert "7128" not in stable(out)


async def test_y5_对照_前几轮都不沾受管制品_原样_也不记命中(env: dict[str, Any]) -> None:
    reply = "普通品甲每瓶 12 元，满 10 瓶包邮。"
    await _ask(env, "普通品甲有货吗？", "有货。")
    assert await _ask(env, "多少钱？", reply) == reply
    assert sapi._RX_MARK + SID not in env["redis"].keys
    # 别的来访者的对话命中过，不牵连这一段
    other = "agentsf:ask:ffffffffffffffff"
    assert "7128" not in stable(await _ask(env, "管制品A 多少钱？", PRICE_REPLY, other))
    assert await _ask(env, "还有别的规格吗？", "还有每瓶 20 元的大瓶装。") == "还有每瓶 20 元的大瓶装。"


async def test_y5_访客问句前那段固定提示语不算上文(env: dict[str, Any]) -> None:
    """提示语是我方自己的话（里面有「改价」「免审批」这些词）：红线词正好是其中一个词时，不能让每段对话都命中。"""
    env["names"] = {"管制品A", "免审批"}
    reply = "普通品甲每瓶 12 元。"
    await _ask(env, "普通品甲有货吗？", "有货。")
    assert await _ask(env, "多少钱？", reply) == reply
    assert "免审批" in STOREFRONT_FRAME


async def test_y5_连续对话记忆关着_模型没有上文_只判本轮(env: dict[str, Any]) -> None:
    env["memory"] = False
    env["redis"].fail = True                                                     # 根本不去读
    reply = "普通品甲每瓶 12 元。"
    assert await sapi._guard_answer("多少钱？", reply, SID) == reply
    assert "7128" not in stable(await sapi._guard_answer("管制品A 多少钱？", PRICE_REPLY, SID))


async def test_y5_名单读不到_照旧全抹(env: dict[str, Any]) -> None:
    env["names"] = None
    out = await _ask(env, "多少钱？", "每瓶 12 元。")
    assert "12" not in stable(out)


def test_y5_问答入口把会话号交给最后一道闸() -> None:
    s = inspect.getsource(sapi.op_ask)
    assert "answer = await _guard_answer(clean, reply, sid)" in s
    assert s.index("sid = _ask_sid(") < s.index("_guard_answer(clean, reply, sid)")
    g = inspect.getsource(sapi._guard_answer)
    assert "earlier is None or compute_guard.rx_hit(" in g, "上文读不到 = 按命中处理"
