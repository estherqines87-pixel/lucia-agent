"""以某人的视角看。

锁住：① 页面表与前端 LiquidApp 的 HOME_MENU / MENU_ROLES 一致；② 能力按 rbac 真实规则（权限管控关 = 全能用）+ 老板设置；③ 额度按 quota_policy；
④ 审批路线按 org_route；⑤ 不出聊天原文 / 个人指令内容；⑥ 别家企业的人 404；⑦ 只老板、留痕。"""
from __future__ import annotations

import inspect
import re
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import capability_policy as cp
from poc_pharma.shared import org
from poc_pharma.shared import quota_policy as qp
from poc_pharma.shared import view_as as va

ROOT = Path(__file__).resolve().parents[3]
EID = 6


def _person(pid: int, uid: int, mgr: int | None) -> dict[str, Any]:
    return {"person_id": pid, "enterprise_id": EID, "user_id": uid, "display_name": "", "dept_id": None, "extra_dept_ids": [],
            "manager_person_id": mgr, "dotted_person_id": None, "title": "", "status": "active", "left_at": None,
            "ext_platform": "", "ext_key_hash": "", "match_hashes": [], "source": "manual", "updated_by": ""}


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> dict[int, dict[str, Any]]:
    users = {1: {"user_id": 1, "name": "王总", "role": "boss", "status": "active", "feishu_open_id": "ou_b", "wecom_userid": "",
                 "enterprise_id": EID, "personal_instructions": ""},
             2: {"user_id": 2, "name": "李经理", "role": "manager", "status": "active", "feishu_open_id": "", "wecom_userid": "w2",
                 "enterprise_id": EID, "personal_instructions": "叫我李哥，回答先给结论"},
             3: {"user_id": 3, "name": "小张", "role": "sales", "status": "active", "feishu_open_id": "", "wecom_userid": "",
                 "enterprise_id": EID, "personal_instructions": ""}}

    class _Conn:
        async def fetchrow(self, sql: str, uid: int, eid: int) -> Any:
            u = users.get(int(uid))
            return u if u and eid == EID else None

        async def execute(self, *a: Any) -> str:
            return "OK"

    class _Ctx:
        async def __aenter__(self) -> _Conn:
            return _Conn()

        async def __aexit__(self, *a: Any) -> bool:
            return False
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", lambda: _Ctx())
    snap = org.empty_snap()
    snap["people"] = {101: _person(101, 1, None), 102: _person(102, 2, 101), 103: _person(103, 3, 102)}
    snap["boss_uids"] = {1}
    snap["user_names"] = {1: "王总", 2: "李经理", 3: "小张"}
    org._index(snap)
    monkeypatch.setitem(org._CACHE, EID, snap)
    monkeypatch.setitem(qp._CACHE, EID, {("role", "sales", "deal_amount"): (5000.0, None)})
    monkeypatch.setitem(qp._USERS, 3, {"eid": EID, "role": "sales", "status": "active"})
    monkeypatch.setitem(cp._CACHE, EID, {("user", "3", "web"): False})
    monkeypatch.setattr("poc_pharma.shared.rbac._enabled", lambda: True)
    return users


def test_页面表与前端一致() -> None:
    src = (ROOT / "frontend/src/LiquidApp.tsx").read_text(encoding="utf-8")
    menu = src[src.index("const HOME_MENU"):src.index("];", src.index("const HOME_MENU"))]
    pages = re.findall(r'"([^"]+)"', "".join(re.findall(r"items: \[([^\]]*)\]", menu)))
    assert [p[0] for p in va.PAGES] == pages
    roles_src = src[src.index("const MENU_ROLES"):src.index("};", src.index("const MENU_ROLES"))]
    fe = {k: tuple(re.findall(r'"(\w+)"', v)) for k, v in re.findall(r'"([^"]+)": \[([^\]]*)\]', roles_src)}
    be = {p: r for p, r, _c in va.PAGES if r is not None}
    assert {k: set(v) for k, v in fe.items()} == {k: set(v) for k, v in be.items()}
    # 按能力出现的页——前端 MENU_CAPS 与这边的 "cap:<能力组>" 逐项一致，且这类页不再写进角色表
    caps_src = src[src.index("const MENU_CAPS"):src.index("};", src.index("const MENU_CAPS"))]
    fe_caps = dict(re.findall(r'"([^"]+)": \{ cap: "(\w+)"', caps_src))
    be_caps = {p: c[4:] for p, _r, c in va.PAGES if c.startswith("cap:")}
    assert fe_caps == be_caps and fe_caps == {"凭证草稿": "voucher"}
    assert not set(fe_caps) & set(fe) and all(r is None for p, r, c in va.PAGES if c.startswith("cap:"))


async def test_员工视角_页面_能力_额度_审批路线(world: dict[int, dict[str, Any]]) -> None:
    r = await va.view(EID, 3, viewer={"user_id": 1})
    vis = {p["page"]: p["visible"] for p in r["pages"]}
    assert vis["对话中枢"] and not vis["员工与权限"] and not vis["价格管理"] and vis["审批中心"] and not vis["我的团队"]
    caps = {c["group"]: c["state"] for c in r["capabilities"]}
    assert caps["web"] == "none"                                    # 老板给他单独关了
    assert caps["biz_data"] == "none" and caps["quote"] in ("all", "partial")
    q = {x["item"]: x for x in r["quotas"]}
    assert q["deal_amount"]["limit"] == 5000.0 and q["deal_amount"]["source"] == "role" and q["discount_pct"]["limit"] is None
    assert r["approval_route"] == ["李经理", "老板"] and r["user"]["supervisor"] == "李经理"
    assert any("看不到经营数据" in d for d in r["data"]) and any("看不到出厂价" in d for d in r["data"])


async def test_经理视角_有团队_不出个人指令内容(world: dict[int, dict[str, Any]]) -> None:
    r = await va.view(EID, 2)
    vis = {p["page"]: p["visible"] for p in r["pages"]}
    assert vis["我的团队"] and vis["价格管理"] and r["user"]["team_size"] == 1
    assert r["user"]["has_personal_instructions"] is True and "李哥" not in str(r)
    assert r["user"]["wecom_bound"] is True and "w2" not in str(r)
    assert r["approval_route"] == ["只老板批（没设组织架构，或他的上级就是老板）"]


async def test_权限管控关着_全部能用_如实说(world: dict[int, dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("poc_pharma.shared.rbac._enabled", lambda: False)
    r = await va.view(EID, 3)
    assert all(c["state"] == "all" for c in r["capabilities"]) and any("权限管控" in n for n in r["notes"])


async def test_别家企业的人_找不到(world: dict[int, dict[str, Any]]) -> None:
    with pytest.raises(LookupError):
        await va.view(EID + 1, 3)


def test_接口只老板_有总开关_留痕() -> None:
    from poc_pharma import view_as_api
    src = inspect.getsource(view_as_api.view_as_get)
    assert "_boss_only" in src and "isolation_center.require(user)" in src
    assert 'log_decision("view_as"' in inspect.getsource(va.view)
