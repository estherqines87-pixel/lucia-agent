# ruff: noqa: N802
"""私有化客户机钥匙页「约用积分」不再按本机占位值记（每次约 1 分·中央实际扣几十分）。有中央扣分回执（usage.qk_points）按
回执记；没有回执 → 记「算不出」，钥匙页回 points=None（界面写「积分暂时统计不到」）。不连库、不连缓存、不调模型。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from poc_pharma.shared import open_api_keys as ok
from poc_pharma.shared import points, usage_tracker
from poc_pharma.shared.kb_tool import current_chat_id
from poc_pharma.shared.operator_context import current_operator
from poc_pharma.tests.unit._c5_fakes import BOSS, setup_c5

KID = "abcdefghijkm"
API_CHAT = f"dash:7:2:sys:api{KID}xmain"


def _resp(receipt: Any = "none") -> Any:
    """一次很普通的同事回答：输入 6000、输出 800、缓存读 20000（审计复现用的同一组数）。"""
    u = SimpleNamespace(input_tokens=6000, output_tokens=800, cache_read_input_tokens=20000,
                        cache_creation_input_tokens=0, server_tool_use=None)
    if receipt != "none":
        u.qk_points = receipt
    return SimpleNamespace(model="claude-opus-5-5", usage=u)


@pytest.fixture()
def rec(monkeypatch: pytest.MonkeyPatch) -> Any:
    seen: dict[str, list[Any]] = {"add": [], "unknown": [], "persist": []}

    async def _add(chat: str, p: float) -> None:
        seen["add"].append((chat, p))

    async def _unk(chat: str) -> None:
        seen["unknown"].append(chat)

    async def _persist(operator: str, agent: str, in_t: int, out_t: int, cache_r: int, pts: int = 0,
                       *a: Any, **kw: Any) -> None:
        seen["persist"].append(pts)
    monkeypatch.setattr(ok, "add_points", _add)
    monkeypatch.setattr(ok, "note_points_unknown", _unk, raising=False)
    monkeypatch.setattr(usage_tracker, "_persist", _persist)
    monkeypatch.setattr(usage_tracker, "_persist_frac", _persist)
    return seen


async def _record(resp: Any) -> None:
    t1, t2 = current_operator.set("ou_api_account"), current_chat_id.set(API_CHAT)
    try:
        usage_tracker.record(resp, "orchestrator")
        for _ in range(4):
            await asyncio.sleep(0)
    finally:
        current_operator.reset(t1)
        current_chat_id.reset(t2)


async def test_私有化客户机_有回执按回执记(rec: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://central.invalid")
    for k in ("POINTS_YUAN_PER_POINT", "POINTS_TOKEN_MARKUP", "POINTS_USD_CNY"):
        monkeypatch.delenv(k, raising=False)
    assert points.is_projection_client()
    await _record(_resp(44.3))
    assert rec["add"] == [(API_CHAT, 44.3)] and rec["unknown"] == []     # 审计复现：原来这里记的是占位的 1.0
    assert rec["persist"]                                                 # 本机用量行照旧写（扣分口径没动）


async def test_私有化客户机_没回执不记占位数_记算不出(rec: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://central.invalid")
    await _record(_resp())
    assert rec["add"] == [] and rec["unknown"] == [API_CHAT]
    await _record(_resp(True))                                            # 回执不是数（布尔）= 没有回执
    assert rec["add"] == [] and len(rec["unknown"]) == 2


async def test_本机是计费权威时_口径不变(rec: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    assert not points.is_projection_client()
    await _record(_resp(999.0))                                           # 托管 / 开发机：照本机算的数记，不看回执字段
    assert rec["unknown"] == [] and len(rec["add"]) == 1
    assert rec["add"][0][1] == float(points.points_for_usage("claude-opus-5-5", 6000, 800, 20000, 0,
                                                             **points.prompt_kw("claude-opus-5-5", 6000, 20000, 0)))


async def test_钥匙页_有过算不出的调用_整把回统计不到(monkeypatch: pytest.MonkeyPatch) -> None:
    setup_c5(monkeypatch)
    a = await ok.create(7, BOSS, name="OA", subject_uid=2, scopes=["ask"])
    b = await ok.create(7, BOSS, name="ERP", subject_uid=2, scopes=["ask"])
    ka, kb = a["item"]["key_id"], b["item"]["key_id"]
    for kid in (ka, kb):
        await ok.log_call(7, kid, "ask", 200, 100, billable=True)
    await ok.add_points(f"dash:7:2:sys:api{ka}xmain", 44.3)
    await ok.add_points(f"dash:7:2:sys:api{kb}xmain", 12.0)
    await ok.note_points_unknown(f"dash:7:2:sys:api{kb}xmain")            # ERP 这把有一次没回执
    await ok.note_points_unknown("dash:7:2:main")                         # 不是接口会话：什么都不记
    u = await ok.usage(7, 7)
    assert u["keys"][ka]["points"] == 44.3
    assert u["keys"][kb]["points"] is None                                # 不给一个偏小的数
    assert u["points_known"] is True


def test_前端_没数就写统计不到() -> None:
    from pathlib import Path
    src = (Path(__file__).resolve().parents[3] / "frontend" / "src" / "OpenApiSection.tsx").read_text(encoding="utf-8")
    assert 'u.points == null ? t("积分暂时统计不到")' in src
