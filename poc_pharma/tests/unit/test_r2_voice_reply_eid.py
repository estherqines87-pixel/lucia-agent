"""飞书「语音来语音去」按这家企业的开关（与计量）——原来 main 不传企业号，tts 只看全局开关。"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.feishu import voice_reply


@pytest.fixture()
def sent(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    calls: list[Any] = []

    async def _send(fc: Any, chat_id: str, text: str, *, enterprise_id: Any = None) -> bool:
        calls.append(enterprise_id)
        return True

    monkeypatch.setattr(voice_reply, "send_voice", _send)
    return calls


async def _drain() -> None:
    await asyncio.gather(*list(voice_reply._BG), return_exceptions=True)


async def test_operator_enterprise_passed(sent: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import tenant

    async def _cur(chat_id: Any = None, operator: Any = None) -> Any:
        return 42 if operator == "ou_a" else None

    monkeypatch.setattr(tenant, "current_eid", _cur)
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: True)
    assert voice_reply.spawn_after_text(object(), "oc_1", "好", message_type="audio", operator="ou_a")
    await _drain()
    assert sent == [42]


async def test_multi_tenant_unknown_not_sent(sent: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import tenant

    async def _none(chat_id: Any = None, operator: Any = None) -> Any:
        return None

    monkeypatch.setattr(tenant, "current_eid", _none)
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: True)
    monkeypatch.setattr(tenant, "home_eid_sync", lambda: None)
    voice_reply.spawn_after_text(object(), "oc_1", "好", message_type="audio", operator="ou_x")
    await _drain()
    assert sent == [], "中央多租户上认不出是哪家 → 不念（看不了那家的开关）"
    monkeypatch.setattr(tenant, "home_eid_sync", lambda: 1)
    voice_reply.spawn_after_text(object(), "oc_1", "好", message_type="audio", operator="ou_x")
    await _drain()
    assert sent == [1], "中央自家的飞书渠道归中央自家企业"


async def test_single_tenant_falls_back(sent: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import tenant

    async def _own(chat_id: Any = None, operator: Any = None) -> Any:
        return 7

    monkeypatch.setattr(tenant, "current_eid", _own)
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)
    voice_reply.spawn_after_text(object(), "oc_1", "好", message_type="audio")
    await _drain()
    assert sent == [7]


async def test_enterprise_switch_off_no_voice(monkeypatch: pytest.MonkeyPatch) -> None:
    """企业关了「语音回答」→ tts 按企业号判 → 不合成、不发。"""
    from poc_pharma.shared import runtime_flags, tts
    monkeypatch.setattr(runtime_flags, "is_on_for", lambda eid, name, default=None: eid != 42)
    called: list[int] = []

    class _FC:
        mock_mode = True

        async def call_api(self, *a: Any) -> dict[str, Any]:
            called.append(1)
            return {"code": 0}

    assert tts.enabled(42) is False
    assert await voice_reply.send_voice(_FC(), "oc_1", "好", enterprise_id=42) is False and not called


def test_main_passes_operator() -> None:
    import poc_pharma.main as m
    src = Path(m.__file__).read_text(encoding="utf-8")
    i = src.index("voice_reply.spawn_after_text(")
    assert "operator=operator" in src[i:i + 200]
