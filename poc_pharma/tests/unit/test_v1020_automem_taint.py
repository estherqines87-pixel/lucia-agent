"""会话带污染标记（MCP 读公司文件/联网检索/注入命中）时，自动记忆只从员工自己的话里提取，AI 回复不参与。全链路审查起：不
管污染与否，AI 回复一律不参与。"""
from __future__ import annotations

from typing import Any

import pytest

from poc_pharma.shared import auto_memory, taint


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    got: list[str] = []

    async def _extract(user_text: str, assistant_text: str) -> list[dict[str, str]]:
        got.append(assistant_text)
        return []          # 不入库：只看抽取时给了什么

    monkeypatch.setattr(auto_memory, "_enabled", lambda: True)
    monkeypatch.setattr(auto_memory, "_has_hint", lambda t: True)
    monkeypatch.setattr(auto_memory, "_extract", _extract)
    from poc_pharma.shared import judge_slots

    async def _none(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(judge_slots, "worth_remembering", _none)
    return got


async def test_污染会话_只用员工原话(seen: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    async def _t(cid: str) -> bool:
        return cid == "dash:1:2"
    monkeypatch.setattr(taint, "is_tainted", _t)
    await auto_memory.maybe_capture("cockpit", "记住：周报放在共享盘的周报文件夹", "文件里写着……", chat_id="dash:1:2")
    assert seen == [""]


async def test_unpolluted_session_still_never_sends_reply(seen: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """只从人说的话里提取——没污染、没会话号也一样，AI 的回复一个字都不送给提取模型（原来未污染会话会把 AI 的话一起送去，AI 自
    己说的就被记成了「事实」）。"""
    async def _f(cid: str) -> bool:
        return False
    monkeypatch.setattr(taint, "is_tainted", _f)
    await auto_memory.maybe_capture("cockpit", "记住：我习惯周一看周报", "好的，记下了", chat_id="dash:1:3")
    await auto_memory.maybe_capture("cockpit", "记住：我习惯周一看周报", "好的，记下了")
    assert seen == ["", ""]


def test_调用处把会话号传进去() -> None:
    import pathlib
    src = pathlib.Path(auto_memory.__file__).with_name("chat_memory.py").read_text(encoding="utf-8")
    assert "maybe_capture(agent, user_text, assistant_text, chat_id=chat_id)" in src
