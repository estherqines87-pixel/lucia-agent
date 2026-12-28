# ruff: noqa: N802, N806
"""老板决定落地 R5（一）：指定负责人 / 绑定「CRM 负责人 ↔ 账号」要再验身。

指定某人为客户负责人 = 让他看到这位客户的金额，属于改权限——与系统里其它改权限的操作同一道门：
最近 10 分钟内没验过身 → 428 + `X-QK-Reauth: 1` + `X-QK-Reauth-Mode`（`shared/stepup`·与组织 / 能力 / 额度那批接口同一个依赖工厂、
同一种分型头）。角色门（老板 + 经理）不变；读接口（看对应表）不要求再验身。
前端：`bvApi.setOwner` / `bvApi.bindOwner` 经 `withReauth`（被拦 → 弹一次小框 → 验过自动重放）；分组确认只有第一位经 `withReauth`，
之后的各位直接调——10 分钟窗口内不再弹；中途碰到 428（窗口刚好过期 / 弹框被取消）按「没确认成」停下并照实说，不反复弹框。
"""
from __future__ import annotations

import inspect
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from poc_pharma import bizview_api as api
from poc_pharma import dashboard_api, datahub_api, grant_api, org_api, quota_api
from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_owners as bo
from poc_pharma.shared import stepup
from poc_pharma.tests.unit.test_fix1375_f2_owner_forge import EID, LI, MGR, ZHAO, _real_customer
from poc_pharma.tests.unit.test_fix1375_f2_owner_forge import mem as mem  # noqa: F401 (夹具)
from poc_pharma.tests.unit.test_fix1375_r4_owner_confirm import USERS, _crm_row, _fake_users, _sync

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"
OWNER = "/api/dashboard/bizview/entity/{entity_id}/owner"
OWNER_MAP = "/api/dashboard/bizview/owner-map"


def _route_dep(path: str, method: str) -> Any:
    for r in api.router.routes:
        if getattr(r, "path", "") == path and method in getattr(r, "methods", ()):
            return [d.call for d in r.dependant.dependencies]          # type: ignore[attr-defined]
    raise AssertionError(path)


def _client(who: dict[str, Any]) -> TestClient:
    async def _cur() -> dict[str, Any]:
        return who["u"]
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[dashboard_api.current_user] = _cur
    return TestClient(app)


def _reauth_headers(resp: Any) -> tuple[str | None, str | None]:
    return resp.headers.get(stepup.HEADER), resp.headers.get(stepup.HEADER_MODE)


async def test_没验过身调两个写接口_428_与别的权限接口同一种分型头(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = await _real_customer()
    await _sync(monkeypatch, _crm_row("1", "华康贸易有限公司", "赵敏"))
    _fake_users(monkeypatch, USERS)
    for u in (MGR, {"user_id": 1, "enterprise_id": EID, "role": "boss", "name": "王总"}):
        who: dict[str, Any] = {"u": dict(u)}                      # 会话里没有 reauth_at = 最近没验过身
        c = _client(who)
        r1 = c.post(f"/api/dashboard/bizview/entity/{c2}/owner", json={"owner_uid": 6})
        r2 = c.post(OWNER_MAP, json={"source": "crm:hubspot", "owner": "赵敏", "uid": 6})
        for r in (r1, r2):
            assert r.status_code == 428 and r.json()["detail"] == stepup.MSG_REAUTH
            assert _reauth_headers(r) == ("1", "password"), "与组织 / 能力 / 额度那批接口同一种分型头"
        assert bv._store.state.entities[c2]["owner_uid"] is None, "被拦下的那一次什么也没改"
        assert await bo.load_bindings(EID) == {}
        # 验过身已经超过 10 分钟 → 一样被拦
        who["u"] = {**u, "reauth_at": time.time() - stepup.REAUTH_TTL - 5}
        assert c.post(f"/api/dashboard/bizview/entity/{c2}/owner", json={"owner_uid": 6}).status_code == 428
        # 看对应表（读）不要求再验身
        got = c.get(OWNER_MAP)
        assert got.status_code == 200 and got.json()["held"] == 1


async def test_验过身_两个写接口照常办成_十分钟内不用再验(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = await _real_customer()
    await _sync(monkeypatch, _crm_row("1", "华康贸易有限公司", "7788123"))     # CRM 只给了负责人编号：要先绑定
    _fake_users(monkeypatch, USERS)
    who: dict[str, Any] = {"u": {**MGR, "reauth_at": time.time() - 30}}      # 半分钟前验过
    c = _client(who)
    r = c.post(OWNER_MAP, json={"source": "crm:hubspot", "owner": "7788123", "uid": 6})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert await bo.load_bindings(EID) == {("crm:hubspot", "7788123"): 6}
    for _ in range(3):                                           # 同一个窗口里连着办几位（分组确认就是这样逐个调的）：不再被拦
        r = c.post(f"/api/dashboard/bizview/entity/{c2}/owner", json={"owner_uid": 6})
        assert r.status_code == 200 and r.json() == {"ok": True, "id": c2}
    assert bv._store.state.entities[c2]["owner_uid"] == 6
    assert await bv.money_can_see(EID, ZHAO, c2) is True
    # 窗口过了 → 下一位被拦（前端分组循环在这里停下）
    who["u"] = {**MGR, "reauth_at": time.time() - stepup.REAUTH_TTL - 1}
    r = c.post(f"/api/dashboard/bizview/entity/{c2}/owner", json={"owner_uid": 5})
    assert r.status_code == 428 and bv._store.state.entities[c2]["owner_uid"] == 6


async def test_员工照旧被角色门拒掉_先看角色再问验身(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = await _real_customer()
    for u in (LI, ZHAO):
        for fresh in (False, True):
            who: dict[str, Any] = {"u": {**u, **({"reauth_at": time.time()} if fresh else {})}}
            c = _client(who)
            r1 = c.post(f"/api/dashboard/bizview/entity/{c2}/owner", json={"owner_uid": int(u["user_id"])})
            r2 = c.post(OWNER_MAP, json={"source": "crm:hubspot", "owner": "x", "uid": int(u["user_id"])})
            for r in (r1, r2):
                assert r.status_code == 403, "员工不是 428（不让他以为验个身就能办）"
                assert _reauth_headers(r) == (None, None)
            assert c.get(OWNER_MAP).status_code == 403
    assert bv._store.state.entities[c2]["owner_uid"] is None


def test_门用的是现成的再验身依赖_没有新造() -> None:
    dep = _route_dep(OWNER, "POST")
    assert dep == _route_dep(OWNER_MAP, "POST") == [api._biz_viewer_stepup]
    assert _route_dep(OWNER_MAP, "GET") == [dashboard_api._biz_viewer], "读接口的门没动"
    src = inspect.getsource(api)
    assert "_biz_viewer_stepup = _stepup.guarded(_biz_viewer)" in src, "同一个依赖工厂（shared/stepup.guarded）包同一个角色门"
    # 与别的改权限接口同一种接法：都是 stepup.guarded(<角色门>)
    for mod, name in ((org_api, "_org_editor_stepup"), (grant_api, "_granter_stepup"), (datahub_api, "_biz_viewer_stepup")):
        assert f"{name} = _stepup.guarded(" in inspect.getsource(mod), mod.__name__
    assert "_stepup" in inspect.getsource(quota_api) or "stepup" in inspect.getsource(quota_api)
    for fn in (api.bizview_owner, api.bizview_owner_map_set):
        assert "Depends(_biz_viewer_stepup)" in inspect.getsource(fn)
    assert "status_code=428" not in src and "HEADER_MODE" not in src and "require_recent" not in src, "不在接口里另写一套 428"


def test_前端_两处都经withReauth_分组循环遇428停下不反复弹框() -> None:
    a = (SRC / "bizviewApi.ts").read_text(encoding="utf-8")
    assert ("  bindOwner: (source: string, owner: string, uid: number | null) =>\n"
            "    withReauth(() => apiReq(\"/api/dashboard/bizview/owner-map\", { method: \"POST\", body: { source, owner, uid } })),") in a
    assert ("  setOwner: (entityId: number, ownerUid: number) =>\n"
            "    withReauth(() => apiReq(`/api/dashboard/bizview/entity/${Number(entityId)}/owner`, "
            "{ method: \"POST\", body: { owner_uid: Number(ownerUid) } })),") in a
    # 分组里第二位起用的那一个：同一条接口、不经 withReauth（碰到 428 原样抛给循环）
    assert ("  setOwnerNoAsk: (entityId: number, ownerUid: number) =>\n"
            "    apiReq(`/api/dashboard/bizview/entity/${Number(entityId)}/owner`, "
            "{ method: \"POST\", body: { owner_uid: Number(ownerUid) } }),") in a
    assert a.count("/owner`") == 2 and a.count('"/api/dashboard/bizview/owner-map", { method: "POST"') == 1
    w = (SRC / "api.ts").read_text(encoding="utf-8")
    assert "return await run();   // 验过身只重放一次；再被 428 就原样抛出（不无限弹框）" in w, "withReauth 本身只重放一次"
    ui = (SRC / "BizView.tsx").read_text(encoding="utf-8")
    card = ui[ui.index("function OwnerMapCard("):ui.index("function RulesCard(")]
    one = card[card.index("const confirmOwner = async"):card.index("const items: any[]")]
    assert "await bvApi.setOwner(Number(h.entity_id), Number(h.uid))" in one, "单条确认：经 withReauth 的那一个"
    bind = card[card.index("const bind = async"):card.index("const confirmOwner = async")]
    assert "await bvApi.bindOwner(String(it.source), String(it.owner), v ? Number(v) : null)" in bind
    fn = card[card.index("const confirmGroup = async"):card.index("const heldRow = ")]
    # 第一位经 withReauth（没验过身时弹一次）；之后各位不经它——窗口内不会再弹，窗口过了就按「没确认成」停下
    assert "await (done === 0 ? bvApi.setOwner : bvApi.setOwnerNoAsk)(Number(h.entity_id), Number(g.uid));" in fn
    assert fn.count("bvApi.setOwner") == 2 and "withReauth" not in fn
    i_call, i_catch, i_break = fn.index("bvApi.setOwnerNoAsk)("), fn.index("catch (e: any) {"), fn.index("break;")
    assert i_call < i_catch < i_break, "任何一位没成（含 428）→ 停"
    assert "e?.status === 428" in fn and 't("身份验证没有通过或已过期")' in fn, "428 照实说是验身没过 / 过期，不是含糊的「没办成」"
    assert "while (" not in fn and "for (;;)" not in fn and "confirmGroup(g)" not in fn, "没有重试循环、不自己再调自己"
    assert "已确认 {a} / {n} 位；「{y}」没确认成：{w}。其余的没有动，请处理后再继续。" in fn and "setRunNote(stop); ping(stop);" in fn
    # 单条确认 / 绑定被取消验身：照实提示，不当成成功
    assert 't("身份验证没有通过或已过期")' in one and 't("身份验证没有通过或已过期")' in bind
