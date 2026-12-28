"""单据确认写公司飞书台账按能力判（与「同步订单台账」同一档）；5 个单据工具归进能力组。

复现：只读 / HR / 销售员工在「单据识别」页确认一张单据，原来就直接写进全公司可见的飞书台账（按名找不到还会自动建表）；
5 个单据工具不在任何能力组里，老板在「能力权限」里关不掉。
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from poc_pharma.shared import capability_policy as cp
from poc_pharma.shared import doc_fields as df
from poc_pharma.shared import doc_records as dr
from poc_pharma.shared import rbac, runtime_flags

DOC_TOOLS = {"restore_table_excel", "extract_document_fields", "check_seal_signature", "read_handwriting",
             "chart_to_table"}


class _Mem:
    def __init__(self) -> None:
        self.rows: dict[int, dict[str, Any]] = {}

    async def insert(self, row: dict[str, Any]) -> int:
        n = len(self.rows) + 1
        self.rows[n] = {**row, "id": n, "status": "pending", "ledger": "", "created_at": datetime.now(UTC),
                        "decided_at": None}
        return n

    async def get(self, rid: int) -> dict[str, Any] | None:
        r = self.rows.get(rid)
        return dict(r) if r else None

    async def decide(self, rid: int, status: str, *, payload_enc: str, by: int, n_check: int) -> bool:
        self.rows[rid].update(status=status, payload_enc=payload_enc)
        return True

    async def set_ledger(self, rid: int, ledger: str) -> None:
        self.rows[rid]["ledger"] = ledger


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    st: dict[str, Any] = {"rbac": True, "calls": 0}
    monkeypatch.setattr(dr, "_backend", _Mem())

    async def _names() -> Any:
        return set()

    async def _wl(*_a: Any) -> str:
        st["calls"] += 1
        return "written"

    monkeypatch.setattr(df, "restricted_names", _names)
    monkeypatch.setattr(dr, "write_ledger", _wl)
    monkeypatch.setattr(runtime_flags, "is_on", lambda name, default=None: st["rbac"] if name == "FF_RBAC"
                        else bool(default))
    for uid, role in ((21, "sales"), (22, "hr"), (23, "manager"), (24, "boss"), (25, "default")):
        monkeypatch.setitem(rbac._USER_ROLES, f"web:{uid}", role)
    monkeypatch.setattr(cp, "decide", lambda *_a, **_k: None)   # 老板没改过能力设置 → 出厂表
    return st


async def _confirm(uid: int, role: str) -> dict[str, Any]:
    user = {"user_id": uid, "enterprise_id": 2, "role": role, "name": "x"}
    card = df.assess("business_card", {"fields": {"name": "张三", "company": "甲公司"}, "unsure": []}, "")
    rid = await dr.create(user, "business_card", source="名片.jpg", result=card, engine="local", notes=[])
    return await dr.confirm(user, rid)


@pytest.mark.parametrize("uid,role", [(21, "sales"), (22, "hr"), (25, "default")])
async def test_staff_confirm_stays_local(env: dict[str, Any], uid: int, role: str) -> None:
    out = await _confirm(uid, role)
    assert out["ok"] and out["ledger"] == "no_perm" and env["calls"] == 0
    assert out["message"] == dr.LEDGER_MSG["no_perm"]


@pytest.mark.parametrize("uid,role", [(23, "manager"), (24, "boss")])
async def test_boss_manager_write_ledger(env: dict[str, Any], uid: int, role: str) -> None:
    out = await _confirm(uid, role)
    assert out["ledger"] == "written" and env["calls"] == 1


async def test_rbac_off_unchanged(env: dict[str, Any]) -> None:
    """权限管控关着：与原来一样谁确认都写台账。"""
    env["rbac"] = False
    out = await _confirm(21, "sales")
    assert out["ledger"] == "written" and env["calls"] == 1


async def test_boss_grants_biz_data(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """老板给这个销售开了「经营数据与报表」→ 能写台账（能力设置优先于出厂表）。"""
    monkeypatch.setattr(cp, "decide", lambda key, role, tool: True if (key == "web:21" and tool in cp.GROUPS["biz_data"][2])
                        else None)
    out = await _confirm(21, "sales")
    assert out["ledger"] == "written"


async def test_context_restored(env: dict[str, Any]) -> None:
    from poc_pharma.shared import operator_context as oc
    await _confirm(21, "sales")
    assert oc.get_web_uid() == "" and oc.get_operator() == ""


def test_doc_tools_in_capability_group() -> None:
    assert cp.GROUPS["docs"][2] == frozenset(DOC_TOOLS) and cp.GROUPS["docs"][0] == "单据与表格识别"
    assert all(cp.group_of(t) == "docs" for t in DOC_TOOLS)
    for role in cp.ROLES:
        assert cp.default_state(role, "docs") == "all", "出厂口径不变：人人可用"
