"""飞书 open_id 按应用分命名空间：跨机器人认人后传下来的是「绑定所经那个应用」的 open_id——拿别的应用的令牌写人员字段 / 私
信会被飞书拒。写台账「操作者」、拉进日程只在 open_id 属于那个应用时填；私信按绑定所经的机器人发；改绑时同一事务清掉旧
union_id。"""
from __future__ import annotations

from typing import Any

import pytest

from poc_pharma.shared import operator_context as oc
from poc_pharma.shared import rbac


@pytest.fixture
def bound(monkeypatch):
    monkeypatch.setattr(rbac, "_BIND_APP", {"ou_nova_x": "cli_nova", "ou_aria_y": "cli_aria", "ou_old": ""})
    monkeypatch.setenv("FEISHU_APP_ID", "cli_nova")
    return rbac._BIND_APP


def test_operator_field_only_when_open_id_belongs_to_main_app(bound) -> None:
    oc.current_operator.set("ou_nova_x")
    assert oc.operator_field_value() == [{"id": "ou_nova_x"}]
    oc.current_operator.set("ou_aria_y")
    assert oc.operator_field_value() is None, "属于 Aria 应用：用 Nova 令牌写会整行失败 → 留空"
    oc.current_operator.set("ou_old")
    assert oc.operator_field_value() == [{"id": "ou_old"}], "老绑定没记应用：照旧填（与原来一致）"
    oc.current_operator.set("ou_unbound")
    assert oc.operator_field_value() == [{"id": "ou_unbound"}], "没绑定的原始 open_id：照旧"
    oc.current_operator.set("feishu:abc")
    assert oc.operator_field_value() is None


def test_operator_open_id_for_calendar_app(bound) -> None:
    oc.current_operator.set("ou_aria_y")
    assert oc.operator_open_id_for("cli_aria") == "ou_aria_y"
    assert oc.operator_open_id_for("cli_iris") == ""
    assert oc.operator_open_id_for("") == "ou_aria_y", "取不到应用号：照旧"


async def test_dm_user_uses_bound_bot(bound, monkeypatch) -> None:
    from poc_pharma.feishu import group_post
    sent: list[tuple[str, str]] = []

    async def _dm(persona: str, oid: str, text: str) -> bool:
        sent.append((persona, oid))
        return True
    monkeypatch.setattr(group_post, "dm_as_persona", _dm)
    monkeypatch.setenv("FEISHU_SALES_APP_ID", "cli_aria")
    assert await group_post.dm_user("ou_aria_y", "提醒") is True
    assert await group_post.dm_user("ou_nova_x", "提醒") is True
    assert sent == [("sales", "ou_aria_y"), ("orchestrator", "ou_nova_x")]


async def test_bind_clears_union_in_same_transaction(monkeypatch) -> None:
    """改绑：失去 / 换上 open_id 的账号同一个事务里清掉 union_id（否则前一个人会被认成新绑的人）。"""
    from poc_pharma.shared import webauth
    sqls: list[str] = []

    class _Tx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class _C:
        def transaction(self):
            return _Tx()

        async def execute(self, q: str, *a: Any) -> str:
            sqls.append(q)
            return "OK"

        async def fetchrow(self, q: str, *a: Any):
            sqls.append(q)
            return {"user_id": 1, "account": "b", "role": "boss", "name": "B", "status": "active",
                    "enterprise_id": 1}

    class _CM:
        async def __aenter__(self):
            return _C()

        async def __aexit__(self, *a):
            return False
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "get_connection", lambda: _CM())
    monkeypatch.setattr(webauth, "_BIND_APP_COL_DONE", False)
    monkeypatch.setattr(webauth, "_UNION_COL_DONE", False)
    r = await webauth.bind_feishu("b", "ou_nova_b", "cli_nova")
    assert r.get("ok")
    ups = [q for q in sqls if q.startswith("UPDATE app_users")]
    assert len(ups) == 2 and all("feishu_union_id=''" in q for q in ups)
