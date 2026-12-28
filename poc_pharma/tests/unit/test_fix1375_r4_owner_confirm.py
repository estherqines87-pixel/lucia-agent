# ruff: noqa: N802, N806
"""「待确认的负责人」——把 R3 留下的断头接上（搁置的 CRM 负责人说法原来只有接口、界面没接 = 永远没人能确认）。

真 `bizview` + 真 `bizview_owners` + 真 `crm_sync.record_bizview`（内存库·不连任何服务）。锁：
  - `GET …/owner-map` 的 `held_items` 每条带客户显示名、CRM 里写的负责人对到的账号与姓名（没对上的标得出来）；同一个写法只列一行；
    客户名读不到给编号占位、照样列；
  - 老板 / 经理确认（= 指定负责人·现成接口）之后：这位客户的负责人就是被确认的人、他看得到金额、另一位候选看不到、这条从 `held_items` 消失；
  - 经理能办；普通员工调两个接口都被拒；别家企业的人指定不了、别家的账号也指定不成；
  - 只是列出来：看一眼 / 同步后的提醒都不会让搁置的说法生效（判定口径没动）；
  - CRM 同步后待确认的客户变多 → 老板和经理各一条通知（按人投递·一天最多一条·不带客户名和人名）；
  - 前端：应用内确认、没有原生弹框、调的是指定负责人接口、没有「全部确认」；
  - 按负责人分组确认（R4 续）：分组按钮只覆盖「按名称对上 + 已对上账号 + 这位客户没有别的待确认说法」的行；有争议的、没对上账号的只能逐条；
    一组一次最多 200 位；先过应用内确认（写明人名、数量、后果、可先展开核对）；逐个顺序调同一条单条接口、有进度、中途失败就停并照实说；
    没有全局批量、没有新接口。
"""
from __future__ import annotations

import inspect
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from poc_pharma import bizview_api as api
from poc_pharma import dashboard_api
from poc_pharma.channels import base
from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_owners as bo
from poc_pharma.shared import crm_sync, secretary_outbox
from poc_pharma.tests.unit._stable import stable
from poc_pharma.tests.unit.test_c3_crm_sync import FR
from poc_pharma.tests.unit.test_fix1375_f2_owner_forge import (
    BOSS,
    EID,
    LI,
    MGR,
    REAL,
    ZHAO,
    _real_customer,
)
from poc_pharma.tests.unit.test_fix1375_f2_owner_forge import mem as mem  # noqa: F401 (夹具)

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"
OTHER = {"user_id": 31, "enterprise_id": 12, "role": "boss", "name": "别家老板"}
KEY7 = {"lucia_id": "C7", "name": "健安商贸有限公司"}


def _crm_row(ext: str, name: str, owner: str) -> dict[str, Any]:
    return {"kind": "company", "external_id": ext, "name": name, "data": {"owner": owner}, "refs": {},
            "tainted": True, "rx_hit": False, "updated_at": None}


async def _sync(monkeypatch: pytest.MonkeyPatch, *rows: dict[str, Any], provider: str = "hubspot") -> None:
    monkeypatch.setattr(crm_sync, "_bizview", lambda: bv)
    assert await crm_sync.record_bizview(EID, provider, list(rows))
    bo.reset_cache()


async def _name_only(monkeypatch: pytest.MonkeyPatch, owner: str = "赵敏") -> int:
    """进销存来的真实客户（带系统编号·应收 4321）+ CRM 里一条同名公司（按名称并上来）→ 负责人说法先不算（name_only）。"""
    c2 = await _real_customer()
    await _sync(monkeypatch, _crm_row("1", REAL, owner))
    return c2


async def _claim(ref: str, owner: str, *, conf: float | None = None) -> None:
    """直接往「健安商贸」上记一条 CRM 负责人说法（带系统编号对上的·conf 给了 = 标成只凭名称）。"""
    kw: dict[str, Any] = {} if conf is None else {"confidence": conf}
    assert await bv.record_assertion(EID, source="crm:hubspot", source_ref=f"hubspot:company:{ref}", entity_kind="customer",
                                     entity_key=KEY7, field="owner", value=owner, tainted=True, **kw) is not None
    bo.reset_cache()


async def _customer7() -> int:
    a = await bv.record_assertion(EID, source="erp:kingdee", source_ref="k7", entity_kind="customer", entity_key=KEY7,
                                  field="receivable", value="8765")
    assert a is not None
    return int(bv._store.state.assertions[a]["entity_id"])


async def _disputed() -> int:
    """同一位客户同一个 CRM 里两条记录的负责人不一样 → 这个来源的说法都不算（disputed）。"""
    c7 = await _customer7()
    await _claim("7", "赵敏")
    await _claim("8", "小李")
    return c7


def _fake_users(monkeypatch: pytest.MonkeyPatch, table: dict[int, dict[str, Any]]) -> None:
    from contextlib import asynccontextmanager

    from poc_pharma.db import db_client

    class _Conn:
        async def fetchrow(self, sql: str, uid: int) -> dict[str, Any] | None:
            return table.get(int(uid))

    @asynccontextmanager
    async def _gc() -> Any:
        yield _Conn()
    monkeypatch.setattr(db_client, "get_connection", _gc)


USERS = {1: {"enterprise_id": EID, "status": "active"}, 2: {"enterprise_id": EID, "status": "active"},
         5: {"enterprise_id": EID, "status": "active"}, 6: {"enterprise_id": EID, "status": "active"},
         31: {"enterprise_id": 12, "status": "active"}}


async def _confirm(ent: int, uid: int, user: dict[str, Any]) -> dict[str, Any]:
    return await api.bizview_owner(ent, api.BizviewOwnerBody(owner_uid=uid), user=user)


# ── 列表：带客户名与账号 ───────────────────────────────────────────────────────────────
async def test_待确认列表_带客户名_CRM里写的负责人对到的账号与姓名(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = await _name_only(monkeypatch)
    got = await api.bizview_owner_map(user=MGR)
    assert got["held"] == 1 and got["held_customers"] == 1
    h = got["held_items"][0]
    assert h == {"entity_id": c2, "source": "crm:hubspot", "source_label": h["source_label"], "owner": "赵敏", "why": "name_only",
                 "uid": 6, "customer": REAL, "uid_name": "赵敏", "how": "matched"}
    assert h["source_label"].startswith("CRM")
    assert {(i["owner"], i["customers"]) for i in got["items"]} == {("赵敏", 1)}, "上面那张对应表照旧（R3 的口径）"


async def test_没对上账号的标得出来_对上人之后才有账号(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = await _name_only(monkeypatch, owner="7788123")           # 只给负责人编号的 CRM：按姓名 / 邮箱对不上
    h = (await bo.overview(EID))["held_items"][0]
    assert (h["entity_id"], h["uid"], h["uid_name"], h["how"]) == (c2, None, "", "")
    await bo.bind(EID, "crm:hubspot", "7788123", 6, by_uid=1)     # 在「CRM 负责人对应」里手动对上人
    h = (await bo.overview(EID))["held_items"][0]
    assert (h["uid"], h["uid_name"], h["how"]) == (6, "赵敏", "bound")
    assert await bv.money_can_see(EID, ZHAO, c2) is False, "对上人不等于确认：搁置的说法仍不算数"


async def test_两条记录负责人不一样_两位候选各一行(mem: Any) -> None:
    c7 = await _disputed()
    ov = await bo.overview(EID)
    assert ov["held"] == 2 and ov["held_customers"] == 1
    assert [(h["entity_id"], h["why"], h["uid"], h["uid_name"], h["customer"]) for h in ov["held_items"]] == \
        [(c7, "disputed", 5, "小李", KEY7["name"]), (c7, "disputed", 6, "赵敏", KEY7["name"])]


async def test_同一个写法记了两条_只列一行(mem: Any) -> None:
    c7 = await _customer7()
    await _claim("7", "赵敏", conf=bo.NAME_ONLY_CONF)
    await _claim("8", " 赵敏 ", conf=bo.NAME_ONLY_CONF)
    snap = await bo._snapshot(EID, fresh=True)
    assert len(snap["held"]) == 2, "存的是两条说法（判定那一层没动）"
    ov = await bo.overview(EID)
    assert ov["held"] == 1 and [(h["entity_id"], h["why"], h["uid"]) for h in ov["held_items"]] == [(c7, "name_only", 6)]


async def test_客户名读不到_给编号占位_照样列出来(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = await _name_only(monkeypatch)

    async def _none(eid: int, roots: list[int]) -> dict[int, dict[str, Any]]:
        return {}
    monkeypatch.setattr(bo, "_held_ents", _none)
    ov = await bo.overview(EID)
    assert ov["held"] == 1 and ov["held_items"][0]["customer"] == f"#{c2}", "读不到不当成「已经有人确认过」"
    monkeypatch.undo()


def test_读客户名经业务全景的存储会话_不直接查底表() -> None:
    src = inspect.getsource(bo._held_ents) + inspect.getsource(bo._held_view)
    assert "bv._store.session()" in src and "s.get_entity(" in src
    for bad in ("db_client", "SELECT ", "bizview_entities", "app_users"):
        assert bad not in src, bad


# ── 确认 ───────────────────────────────────────────────────────────────────────────
async def test_经理确认之后_他就是负责人_看得到金额_这条消失(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = await _name_only(monkeypatch)
    _fake_users(monkeypatch, USERS)
    assert await bv.money_can_see(EID, ZHAO, c2) is False and await bv.owner_roots(EID, ZHAO) == set(), "确认之前：不算"
    h = (await api.bizview_owner_map(user=MGR))["held_items"][0]
    res = await _confirm(h["entity_id"], h["uid"], MGR)            # 界面点「确认由 TA 负责」发的就是这一条·经理能办
    assert res == {"ok": True, "id": c2}
    assert bv._store.state.entities[c2]["owner_uid"] == 6
    assert await bv.owner_roots(EID, ZHAO) == {c2} and await bv.money_can_see(EID, ZHAO, c2) is True
    assert await bv.responsible_uid(EID, c2) == 6
    r = await api.bizview_entity(c2, legal_entity="", user=ZHAO)
    assert r["money_scope"] == "own" and "4321" in stable(r)
    after = await api.bizview_owner_map(user=BOSS)
    assert after["held"] == 0 and after["held_items"] == [] and after["held_customers"] == 0
    assert {(i["owner"], i["customers"]) for i in after["items"]} == {("赵敏", 1)}, "对应表里这位负责人照旧在"
    # 取消指定 → 回到待确认（指定的优先·没指定就还是搁置）
    await bv.set_owner(EID, c2, None, by_uid=1)
    assert (await bo.overview(EID))["held"] == 1 and await bv.money_can_see(EID, ZHAO, c2) is False


async def test_有争议的_确认了一位_另一位看不到_两行都消失(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c7 = await _disputed()
    _fake_users(monkeypatch, USERS)
    for who in (LI, ZHAO):
        assert await bv.money_can_see(EID, who, c7) is False
    assert (await _confirm(c7, 6, BOSS))["ok"]
    assert await bv.money_can_see(EID, ZHAO, c7) is True and await bv.money_can_see(EID, LI, c7) is False
    with pytest.raises(HTTPException) as ei:
        await api.bizview_entity(c7, legal_entity="", user=LI)
    assert ei.value.status_code == 404
    assert (await bo.overview(EID))["held_items"] == []


async def test_只是列出来_看一眼和发提醒都不会让搁置的说法生效(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = await _name_only(monkeypatch)
    c7 = await _disputed()
    monkeypatch.setattr(base, "redis", _redis_of(FR()))
    sent: list[Any] = []

    async def _ns(text: str, **kw: Any) -> bool:
        sent.append(kw.get("to_uid"))
        return True
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _ns)
    for _ in range(2):
        await api.bizview_owner_map(user=BOSS)
    assert await bo.tell_held(EID) == 2
    for ent in (c2, c7):
        assert bv._store.state.entities[ent]["owner_uid"] is None, "没有任何东西替人指定负责人"
        for who in (LI, ZHAO):
            assert await bv.money_can_see(EID, who, ent) is False
    assert await bo.held_uids(EID, c2) == {6} and await bo.held_uids(EID, c7) == {5, 6}
    for fn in (bo._held_view, bo._held_ents, bo.tell_held):
        src = inspect.getsource(fn)
        assert "set_owner" not in src and ".bind(" not in src and "record_assertion" not in src, fn.__name__
    assert "全部确认" not in (SRC / "BizView.tsx").read_text(encoding="utf-8")


# ── 谁能办 ─────────────────────────────────────────────────────────────────────────
def _route_dep(path: str, method: str) -> Any:
    for r in api.router.routes:
        if getattr(r, "path", "") == path and method in getattr(r, "methods", ()):
            return [d.call for d in r.dependant.dependencies]          # type: ignore[attr-defined]
    raise AssertionError(path)


def test_普通员工调接口被拒_经理进得来(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    # R5（「要再输一次」）按新契约改：两条写接口的门 = 「老板 + 经理」外面再包一层再验身；读接口没动。角色门没改松——员工照
    # 旧 403（下面）；再验身的锁在 test_fix1375_r5_owner_stepup.py。
    assert _route_dep("/api/dashboard/bizview/owner-map", "GET") == [dashboard_api._biz_viewer]
    for path, method in (("/api/dashboard/bizview/entity/{entity_id}/owner", "POST"), ("/api/dashboard/bizview/owner-map", "POST")):
        assert _route_dep(path, method) == [api._biz_viewer_stepup], "门 = 「老板 + 经理」+ 再验身"
    who: dict[str, Any] = {"u": LI}

    async def _cur() -> dict[str, Any]:
        return who["u"]
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[dashboard_api.current_user] = _cur
    c = TestClient(app)
    for u in (LI, ZHAO):
        who["u"] = u
        assert c.post("/api/dashboard/bizview/entity/1/owner", json={"owner_uid": int(u["user_id"])}).status_code == 403
        assert c.get("/api/dashboard/bizview/owner-map").status_code == 403
    who["u"] = MGR
    got = c.get("/api/dashboard/bizview/owner-map")
    assert got.status_code == 200 and got.json()["held_items"] == []


async def test_别家企业的人指定不了_别家的账号也指定不成(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = await _name_only(monkeypatch)
    _fake_users(monkeypatch, USERS)
    with pytest.raises(HTTPException) as ei:                      # 别家老板拿着这位客户的编号来指定（指给本家的人也不行）
        await _confirm(c2, 31, OTHER)
    assert ei.value.status_code == 404
    assert (await api.bizview_owner_map(user=OTHER))["held_items"] == [], "别家也看不到这家的待确认"
    with pytest.raises(HTTPException) as ei:                      # 本家经理把别家的账号指成负责人
        await _confirm(c2, 31, MGR)
    assert ei.value.status_code == 404
    with pytest.raises(HTTPException) as ei:                      # 不存在的账号
        await _confirm(c2, 999, MGR)
    assert ei.value.status_code == 404
    assert bv._store.state.entities[c2]["owner_uid"] is None and (await bo.overview(EID))["held"] == 1


# ── 同步后的提醒 ───────────────────────────────────────────────────────────────────
def _redis_of(r: Any) -> Any:
    async def _get() -> Any:
        return r
    return _get


@pytest.fixture
def note(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    st: dict[str, Any] = {"r": FR(), "sent": []}
    monkeypatch.setattr(base, "redis", _redis_of(st["r"]))

    async def _ns(text: str, **kw: Any) -> bool:
        st["sent"].append((text, kw))
        return True
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _ns)
    return st


async def test_同步后待确认从没有变成有_老板和经理各一条_按人投递_不带名字(mem: Any, note: dict[str, Any],
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    assert await bo.tell_held(EID) == 0 and note["sent"] == [], "没有待确认的 → 不发"
    await _name_only(monkeypatch)
    await _disputed()
    assert await bo.tell_held(EID) == 2
    assert sorted(kw["to_uid"] for _t, kw in note["sent"]) == [1, 2], "只点名给老板和经理（不给员工·不发群）"
    for text, kw in note["sent"]:
        assert kw["eid"] == EID and set(kw) == {"from_agent", "eid", "to_uid"}, "不带 audience / 群发参数"
        assert text.startswith("有 2 位客户的负责人等你确认") and "CRM 负责人对应" in text
        for bad in (REAL, KEY7["name"], "赵敏", "小李", "4321", "8765"):
            assert bad not in text, bad
    n = len(note["sent"])
    assert await bo.tell_held(EID) == 0 and len(note["sent"]) == n, "数没变 → 不重复发"


async def test_一天最多一条_被挡住的明天再告诉_确认掉之后再多出来才再告诉(mem: Any, note: dict[str, Any],
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = await _name_only(monkeypatch)
    assert await bo.tell_held(EID) == 2
    c7 = await _disputed()                                        # 同一天又多了一位
    assert await bo.tell_held(EID) == 0 and len(note["sent"]) == 2, "一天最多一条"
    await note["r"].delete(f"bizview:ownerheld:told:{EID}")       # 过了一天
    assert await bo.tell_held(EID) == 2 and note["sent"][-1][0].startswith("有 2 位客户"), "被挡住的没记数 → 第二天补上"
    await note["r"].delete(f"bizview:ownerheld:told:{EID}")
    await bv.set_owner(EID, c2, 6, by_uid=1)
    await bv.set_owner(EID, c7, 6, by_uid=1)
    assert await bo.tell_held(EID) == 0, "都确认掉了 → 不发"
    await bv.set_owner(EID, c2, None, by_uid=1)                   # 又有一位待确认
    assert await bo.tell_held(EID) == 2 and note["sent"][-1][0].startswith("有 1 位客户")


async def test_缓存库不可用或送不到_不发也不占名额(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await _name_only(monkeypatch)

    async def _boom() -> Any:
        raise RuntimeError("no redis")
    sent: list[Any] = []

    async def _ns(text: str, **kw: Any) -> bool:
        sent.append(kw)
        return False
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _ns)
    monkeypatch.setattr(base, "redis", _boom)
    assert await bo.tell_held(EID) == 0 and sent == [], "缓存库不可用 → 不发（宁可少一条，不要每轮同步都发）"
    r = FR()
    monkeypatch.setattr(base, "redis", _redis_of(r))
    assert await bo.tell_held(EID) == 0 and len(sent) == 2, "一位也没送到"
    assert not await r.exists(f"bizview:ownerheld:told:{EID}") and not await r.exists(f"bizview:ownerheld:seen:{EID}"), \
        "不占今天这一条 → 下一轮同步再试"


async def test_同步成功后接着问一次_出错不影响同步(monkeypatch: pytest.MonkeyPatch) -> None:
    src = inspect.getsource(crm_sync.sync_once)
    ok = src[src.index('if res["ok"]:'):src.index('elif res["kind"] not in ("busy", "stopped", "rate"):')]
    assert "await _tell_owner_held(eid)" in ok and src.count("_tell_owner_held(") == 1, "只在同步成功那一支问"
    seen: list[int] = []

    async def _tell(eid: int) -> int:
        seen.append(int(eid))
        raise RuntimeError("boom")
    monkeypatch.setattr(bo, "tell_held", _tell)
    monkeypatch.setattr(crm_sync, "_bizview", lambda: bv)
    await crm_sync._tell_owner_held(9)                             # 不抛
    assert seen == [9]
    monkeypatch.setattr(crm_sync, "_bizview", lambda: None)
    await crm_sync._tell_owner_held(9)
    assert seen == [9], "业务全景没接上 → 什么都不做"
    for name in ("i18n_en.ts", "i18n_ms.ts"):
        d = (SRC / name).read_text(encoding="utf-8")
        for line in bo.HELD_NOTE.split("\n"):
            assert f'  "{line}": "' in d, (name, line[:20])


# ── 前端 ───────────────────────────────────────────────────────────────────────────
def test_前端_应用内确认_没有原生弹框_调的是指定负责人接口() -> None:
    ui = (SRC / "BizView.tsx").read_text(encoding="utf-8")
    card = ui[ui.index("function OwnerMapCard("):ui.index("function RulesCard(")]
    assert not re.search(r"(?<![\w.])(window\.)?(prompt|confirm|alert)\(", ui)
    fn = card[card.index("const confirmOwner = async"):card.index("const items: any[]")]
    assert fn.count("bvApi.setOwner(") == 1
    assert fn.index("await uiConfirm(tf(") < fn.index("await bvApi.setOwner(Number(h.entity_id), Number(h.uid))") < fn.index("await load()")
    assert "确认后 TA 能看到这位客户的订单额、应收等金额" in fn, "确认框里写清后果"
    assert "if (!h?.uid || busy) return;" in fn, "没对上账号的不发请求"
    assert "const held: any[] = data?.held_items || [];" in card and "held.length > 0 &&" in card, "只在有待确认的时候出现"
    assert "disabled={busy || !h.uid}" in card and 't("还没对上账号：请先在上面把这位负责人对到本公司的成员，再回来确认")' in card
    assert 't("这位客户是按公司名称或联系方式对上的，请确认")' in card and 't("CRM 里有两条记录写的负责人不一样")' in card
    assert "全部确认" not in ui and "确认全部" not in ui, "没有全局的批量按钮"
    assert "LoadFail" in card and "data == null" in card, "读不到照旧是 LoadFail / 骨架（不显示成没有）"
    a = (SRC / "bizviewApi.ts").read_text(encoding="utf-8")
    # 再验身以后端为准：R5起后端这条接口的门是 _biz_viewer_stepup → 前端跟着包 withReauth（两边一起改的）
    assert _route_dep("/api/dashboard/bizview/entity/{entity_id}/owner", "POST") == [api._biz_viewer_stepup]
    assert ("  setOwner: (entityId: number, ownerUid: number) =>\n"
            "    withReauth(() => apiReq(`/api/dashboard/bizview/entity/${Number(entityId)}/owner`, "
            "{ method: \"POST\", body: { owner_uid: Number(ownerUid) } })),") in a


def test_前端_按负责人分组确认_只覆盖按名称对上且已对上账号的_逐个调单条接口_失败就停() -> None:
    ui = (SRC / "BizView.tsx").read_text(encoding="utf-8")
    card = ui[ui.index("function OwnerMapCard("):ui.index("function RulesCard(")]
    assert "const HELD_GROUP_MAX = 200;" in ui and "const HELD_GROUP_FOLD = 5;" in ui
    # 谁能进组：按名称对上 + 已对上账号 + 这位客户在待确认表里只有这一种说法（另有候选人 / 没对上账号的 / 有争议的 → 不进组）
    assert ('const groupable = (h: any) => h.why === "name_only" && !!h.uid && heldSay.get(Number(h.entity_id))?.size === 1;') in card
    # （编号对编号）按新契约改：「别的说法」原来按 CRM 里写的名字（h.owner）分——CRM 里两位**重名**的用户会被当成同一种说法、
    # 这位客户就进得了组。现在按「是 CRM 的哪一位」分（hkey = 有编号用编号 owner_key，老写法照旧是那段文字）——只会让更多客
    # 户不进组（更严）。
    assert 'h.why === "name_only" && h.uid ? `u${Number(h.uid)}` : `x${h.source}|${hkey(h)}|${h.why}`' in card, "别的说法各算一种"
    assert 'const hkey = (h: any) => String(h.owner_key || h.owner || "");' in card
    grp = card[card.index("const byUid = new Map"):card.index("const confirmGroup = async")]
    assert "if (!groupable(h)) continue;" in grp and ".filter(([, m]) => m.size > 1)" in grp, "只有进得了组的行才分组·一组超过 1 位才有组头"
    assert "const loose = held.filter((h) => !grouped.has(h));" in grp, "其余的照旧逐条列"
    fn = card[card.index("const confirmGroup = async"):card.index("const heldRow = ")]
    assert "const batch = g.rows.filter(groupable).slice(0, HELD_GROUP_MAX);" in fn, "发出去之前再筛一遍·一次最多 200 位"
    i_ask, i_loop = fn.index("await uiConfirm(tf("), fn.index("for (const h of batch) {")
    # R5 按新契约改：这条接口要再验身——第一位经 withReauth（bvApi.setOwner），之后各位不经它（bvApi.setOwnerNoAsk·同一条接口）
    call = "await (done === 0 ? bvApi.setOwner : bvApi.setOwnerNoAsk)(Number(h.entity_id), Number(g.uid));"
    i_call, i_break, i_load = fn.index(call), fn.index("break;"), fn.index("await load()")
    assert i_ask < i_loop < i_call < i_break < i_load, "先确认 → 逐个顺序调单条接口 → 有一位没成就停 → 刷新"
    assert fn.count(call) == 1 and fn.count("bvApi.setOwner") == 2 and "Promise.all" not in card and "forEach(async" not in card, \
        "顺序调用·不并发"
    assert "确认后 TA 能看到这 {n} 位客户的订单额、应收等金额。可以先取消，展开名单核对后再确认。" in fn and "{ n, x: g.who }" in fn, \
        "确认框写明人名、数量、后果、可先展开核对"
    assert "setProg({ uid: g.uid, done, total: n })" in fn and 'tf("已确认 {a} / {n}", { a: run.done, n: run.total })' in card, "有进度"
    assert "已确认 {a} / {n} 位；「{y}」没确认成：{w}。其余的没有动，请处理后再继续。" in fn and "setRunNote(stop); ping(stop);" in fn, \
        "照实说确认了几位、哪一位没成、为什么"
    assert "if (demo) { ping(t(\"演示模式不会真的修改\")); return; }" in fn and "if (busy) return;" in fn
    # 界面：组头按钮只在分组里出现；组里各行仍有单行按钮；超过 5 行先收起；超过 200 位写「确认前 200 位」
    blk = card[card.index("const heldBlock = "):card.index("return (\n    <QsCard title={t(\"CRM 负责人对应\")}")]
    assert blk.count("confirmGroup(") == 1 and "groups.map((g) =>" in blk and "{loose.map((h, i) => heldRow(h, i))}" in blk
    assert "{shown.map((h, i) => heldRow(h, i))}" in blk and "g.rows.slice(0, HELD_GROUP_FOLD)" in blk
    assert 'n > HELD_GROUP_MAX ? tf("确认前 {n} 位", { n: HELD_GROUP_MAX }) : tf("确认这 {n} 位都由 TA 负责", { n })' in blk
    assert 'tf("TA 名下 {n} 位客户待确认", { n })' in blk and 'tf("展开全部 {n} 位", { n })' in blk
    row = card[card.index("const heldRow = "):card.index("const heldBlock = ")]
    assert "onClick={() => void confirmOwner(h)}" in row and "disabled={busy || !h.uid}" in row, "单行确认照旧"
    # 全卡只有两处调指定负责人接口（单条 + 分组里的循环），都是同一条；没有新接口、没有全局批量
    assert card.count("bvApi.setOwner(") == 1 and card.count("bvApi.setOwner") == 3 and card.count("uiConfirm(") == 2
    assert "全部确认" not in ui and "确认全部" not in ui and "confirmAll" not in ui
    a = (SRC / "bizviewApi.ts").read_text(encoding="utf-8")
    assert a.count("/owner`") == 2 and "owners" not in a, "接口封装没有多出批量的那一条（两处是同一条单条接口：经 / 不经 withReauth）"
    assert not [r.path for r in api.router.routes if "owner" in getattr(r, "path", "") and r.path not in (  # type: ignore[attr-defined]
        "/api/dashboard/bizview/entity/{entity_id}/owner", "/api/dashboard/bizview/owner-map")], "后端也没有加批量接口"
