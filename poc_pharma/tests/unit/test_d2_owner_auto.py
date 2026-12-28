# ruff: noqa: N802
"""负责人自动认——行为锁。

- CRM 同步来的负责人、询盘分配的负责人自动成为这位客户的负责人候选；老板 / 经理在业务全景里指定的优先（指定了别人，候选不算）；
- CRM 负责人对到本系统账号：先看本系统绑定，再按姓名 / 邮箱对应，**对不上 / 重名就不认**；只给编号的（HubSpot / Salesforce）没绑定不认；
- 认人不调任何通讯录接口（源码锁）；只是在渠道里接待过不算负责人（看得到客户·金额不按负责人放开）；
- 删账号：指定给他的负责人关系清掉、他被手动对上的对应一起删。
"""
from __future__ import annotations

import inspect
import re
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma import bizview_api as api
from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_owners as bo
from poc_pharma.shared import bizview_store as bs

EID = 9
BOSS = {"user_id": 1, "enterprise_id": EID, "role": "boss", "name": "王总"}
MGR = {"user_id": 2, "enterprise_id": EID, "role": "manager", "name": "李经理"}
LI = {"user_id": 5, "enterprise_id": EID, "role": "sales", "name": "小李"}
ZHAO = {"user_id": 6, "enterprise_id": EID, "role": "sales", "name": "赵敏"}
MEMBERS = [
    {"user_id": 1, "account": "boss@x.test", "name": "王总", "display_name": "", "role": "boss"},
    {"user_id": 2, "account": "mgr@x.test", "name": "李经理", "display_name": "", "role": "manager"},
    {"user_id": 5, "account": "li@x.test", "name": "小李", "display_name": "Li Wei", "role": "sales"},
    {"user_id": 6, "account": "zhao@x.test", "name": "赵敏", "display_name": "", "role": "sales"},
    {"user_id": 7, "account": "a1@x.test", "name": "陈晨", "display_name": "", "role": "sales"},
    {"user_id": 8, "account": "a2@x.test", "name": "陈晨", "display_name": "", "role": "ops"},      # 重名
]


@pytest.fixture
def mem(monkeypatch: pytest.MonkeyPatch) -> bs.MemStore:
    from cryptography.fernet import Fernet

    from poc_pharma.shared import biz_store, compute_guard, field_crypto, omni_link
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    monkeypatch.delenv("FF_BIZVIEW", raising=False)
    monkeypatch.delenv("FF_BIZVIEW_STAFF_MONEY", raising=False)
    monkeypatch.setenv("OMNI_STORE", "memory")
    omni_link._MEM.owners.clear()
    store = bv.use_memory()
    biz_store.use_memory()

    async def _names() -> set[str] | None:
        return {"管制品A"}
    monkeypatch.setattr(bv, "_rx_names", _names)
    monkeypatch.setattr(compute_guard, "restricted_names", _names)

    async def _members(eid: int) -> list[dict[str, Any]]:
        return [dict(m) for m in MEMBERS]
    monkeypatch.setattr(bo, "load_members", _members)
    bo.reset_cache()
    yield store
    bv.use_postgres()
    biz_store.use_postgres()
    omni_link._MEM.owners.clear()
    bo.reset_cache()
    field_crypto._reset_for_test()


async def _customer(code: str, name: str, **crm_owner: str) -> int:
    key = {"lucia_id": code, "name": name}
    a = await bv.record_assertion(EID, source="lucia", source_ref=f"c:{code}", entity_kind="customer", entity_key=key,
                                  field="tier", value="A")
    for prov, owner in crm_owner.items():
        await bv.record_assertion(EID, source=f"crm:{prov}", source_ref=f"{prov}:company:{code}", entity_kind="customer",
                                  entity_key=key, field="owner", value=owner, tainted=True)
    bo.reset_cache()
    return int(bv._store.state.assertions[a]["entity_id"])


# ── 姓名 / 邮箱对应（纯函数）──────────────────────────────────────────────────────
def test_姓名邮箱对应_恰好一个才认_重名和编号不认() -> None:
    assert bo.match_member(MEMBERS, "小李") == 5
    # 按新契约改：显示名本人随时可改 → 不再按它认（原来这里锁的是「显示名也认」）
    assert bo.match_member(MEMBERS, " LI  WEI ") is None, "显示名不认（本人可改）"
    assert bo.match_member(MEMBERS, " 小李 ") == 5, "姓名：大小写空白不敏感"
    assert bo.match_member(MEMBERS, "Li@X.test") == 5, "邮箱对登录账号"
    assert bo.match_member(MEMBERS, "nobody@x.test") is None
    assert bo.match_member(MEMBERS, "陈晨") is None, "重名：宁可不认也不认错"
    assert bo.match_member(MEMBERS, "7788123") is None, "只有编号（HubSpot / Salesforce）：按姓名对不上"
    assert bo.match_member(MEMBERS, "李") is None and bo.match_member(MEMBERS, "") is None
    assert bo.match_member(MEMBERS, "小李子") is None, "不做「像」的匹配"


def test_认人不调任何通讯录接口_也不发任何网络请求() -> None:
    src = inspect.getsource(bo)
    code = "\n".join(ln for ln in src.split("\n") if not ln.strip().startswith(("#", '"""')) and "绝不调" not in ln)
    for bad in ("httpx", "http_client", "lark", "contact/v3", "wecom", "dingtalk", "requests", "/owners", "crm_adapters"):
        assert bad not in code.replace("wecom_userid", "").replace("wecom:", ""), bad
    assert "FROM app_users" in src, "只查自己的账号表"


# ── CRM 负责人 → 候选 ─────────────────────────────────────────────────────────────
async def test_CRM负责人自动成为候选_对不上不认_CRM换人跟着变(mem: bs.MemStore) -> None:
    c1 = await _customer("C1", "华康贸易有限公司", zoho="小李")
    c2 = await _customer("C2", "健安商贸有限公司", zoho="陈晨")          # 重名 → 不认
    c3 = await _customer("C3", "安和科技有限公司", hubspot="7788123")    # 只有编号 → 没绑定不认
    assert await bv.owner_roots(EID, LI) == {c1}
    assert await bv.visible_roots(EID, LI) == {c1}, "CRM 负责人是他 → 看得到这位客户"
    assert await bv.owner_roots(EID, ZHAO) == set()
    assert await bv.owner_roots(EID, {"user_id": 7, "role": "sales", "name": "陈晨"}) == set(), "重名的两个人谁都不认"
    assert c2 not in await bv.visible_roots(EID, LI) and c3 not in await bv.visible_roots(EID, LI)
    # CRM 那边换了负责人（下一轮同步写进新断言）→ 候选跟着变
    await bv.record_assertion(EID, source="crm:zoho", source_ref="zoho:company:C1", entity_kind="customer",
                              entity_key={"lucia_id": "C1"}, field="owner", value="赵敏", tainted=True)
    bo.reset_cache()
    assert await bv.owner_roots(EID, LI) == set() and await bv.owner_roots(EID, ZHAO) == {c1}


async def test_只给编号的负责人_本系统绑定后才认_取消绑定又不认(mem: bs.MemStore) -> None:
    c3 = await _customer("C3", "安和科技有限公司", hubspot="7788123")
    ov = await bo.overview(EID)
    assert ov["unmatched"] == 1 and ov["items"][0] == {**ov["items"][0], "owner": "7788123", "uid": None, "how": "", "customers": 1}
    assert all(m["role"] != "boss" for m in ov["members"])
    await bo.bind(EID, "crm:hubspot", "7788123", 6, by_uid=1)
    assert await bv.owner_roots(EID, ZHAO) == {c3}
    ov = await bo.overview(EID)
    assert ov["unmatched"] == 0 and ov["items"][0]["how"] == "bound" and ov["items"][0]["name"] == "赵敏"
    await bo.bind(EID, "crm:hubspot", "7788123", None, by_uid=1)
    assert await bv.owner_roots(EID, ZHAO) == set()
    with pytest.raises(bo.OwnerMapError) as e:
        await bo.bind(EID, "crm:hubspot", "7788123", 999, by_uid=1)
    assert e.value.code == "no_member"
    with pytest.raises(bo.OwnerMapError):
        await bo.bind(EID, "chat:whatsapp", "x", 6, by_uid=1)        # 只认 CRM 来源
    with pytest.raises(bo.OwnerMapError):
        await bo.bind(EID, "crm:hubspot", "  ", 6, by_uid=1)


async def test_绑定优先于姓名对应_绑的人不在用了就不认(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> None:
    c1 = await _customer("C1", "华康贸易有限公司", zoho="小李")
    await bo.bind(EID, "crm:zoho", "小李", 6, by_uid=1)                 # CRM 里叫「小李」的其实是赵敏在跟
    assert await bv.owner_roots(EID, ZHAO) == {c1} and await bv.owner_roots(EID, LI) == set()

    async def _fewer(eid: int) -> list[dict[str, Any]]:
        return [dict(m) for m in MEMBERS if m["user_id"] != 6]          # 赵敏停用了
    monkeypatch.setattr(bo, "load_members", _fewer)
    bo.reset_cache()
    assert await bv.owner_roots(EID, ZHAO) == set() and await bv.owner_roots(EID, LI) == set(), \
        "绑的人不在用 → 这位负责人谁都不认（不回落到姓名对应·那是人明确否掉的）"


# ── 指定的优先 ───────────────────────────────────────────────────────────────────
async def test_老板经理指定的优先_指定了别人_自动认的候选不算(mem: bs.MemStore) -> None:
    c1 = await _customer("C1", "华康贸易有限公司", zoho="小李")
    mem.state.sales_person_customers["赵敏"] = {"C1"}                    # Lucia 订单上的销售是赵敏
    assert await bv.owner_roots(EID, LI) == {c1} and await bv.owner_roots(EID, ZHAO) == {c1}, "没指定：候选都算"
    await bv.set_owner(EID, c1, 6, by_uid=1)
    assert await bv.owner_roots(EID, ZHAO) == {c1}
    assert await bv.owner_roots(EID, LI) == set(), "指定了赵敏 → CRM 负责人小李不算"
    assert c1 not in await bv.visible_roots(EID, LI), "CRM 候选被指定顶掉后也不再因此看到这位客户"
    await bv.set_owner(EID, c1, 5, by_uid=2)
    assert await bv.owner_roots(EID, LI) == {c1} and await bv.owner_roots(EID, ZHAO) == set()
    assert c1 in await bv.visible_roots(EID, ZHAO), "订单销售照旧看得到这位客户（原有口径不变）——只是不再算负责人"
    await bv.set_owner(EID, c1, None, by_uid=1)
    assert await bv.owner_roots(EID, ZHAO) == {c1} and await bv.owner_roots(EID, LI) == {c1}, "取消指定 → 回到自动认"


async def test_订单销售按姓名认_重名的都不算负责人_但照旧看得到客户(mem: bs.MemStore) -> None:
    c1 = await _customer("C1", "华康贸易有限公司")
    mem.state.sales_person_customers["陈晨"] = {"C1"}                    # 订单上的销售写的是「陈晨」——公司里有两个陈晨
    a, b = {"user_id": 7, "role": "sales", "name": "陈晨"}, {"user_id": 8, "role": "ops", "name": "陈晨"}
    assert await bv.owner_roots(EID, a) == set() and await bv.owner_roots(EID, b) == set(), "分不清是哪一个 → 谁都不算负责人"
    assert await bv.money_roots(EID, a) == set()
    assert await bv.visible_roots(EID, a) == {c1}, "看不看得到客户的原口径没动"
    mem.state.sales_person_customers["小李"] = {"C1"}
    assert await bv.owner_roots(EID, LI) == {c1}, "姓名唯一的照常认"
    assert await bv.owner_roots(EID, {"user_id": 99, "role": "sales", "name": "小李"}) == set(), "账号对不上这个姓名的不认"


# ── 询盘分配 / 只是接待过 ─────────────────────────────────────────────────────────
async def test_询盘分配算候选_只是接待过不算_先接待后分配会升成分配(mem: bs.MemStore) -> None:
    from poc_pharma.shared import omni_link
    c1 = await _customer("C1", "华康贸易有限公司")
    c2 = await _customer("C2", "健安商贸有限公司")
    await omni_link.store().add_owner(EID, c1, 5, "inquiry")
    await omni_link.store().add_owner(EID, c2, 5, "interaction")
    assert await bv.owner_roots(EID, LI) == {c1}, "只是在渠道里接待过（interaction）不算负责人"
    assert await bv.visible_roots(EID, LI) == {c1, c2}, "接待过的客户照旧看得到（原有口径不变）"
    await omni_link.store().add_owner(EID, c2, 5, "inquiry")            # 后来询盘分配给了他
    assert await bv.owner_roots(EID, LI) == {c1, c2}
    await omni_link.store().add_owner(EID, c2, 5, "interaction")        # 再接待一次不会把「分配」降回去
    assert await bv.owner_roots(EID, LI) == {c1, c2}
    assert "inquiry" in omni_link.ASSIGN_VIAS and "interaction" not in omni_link.ASSIGN_VIAS
    sql = inspect.getsource(omni_link._Pg.add_owner)
    assert "via=CASE WHEN EXCLUDED.via = ANY($5::text[])" in sql


async def test_老板经理不走候选_没账号的不认(mem: bs.MemStore) -> None:
    await _customer("C1", "华康贸易有限公司", zoho="王总")
    assert await bv.visible_roots(EID, BOSS) is None and await bv.money_roots(EID, MGR) is None
    assert await bv.owner_roots(EID, {"role": "sales", "name": "小李"}) == set(), "没有账号号的不认（不按名字白给）"


# ── 接口 ────────────────────────────────────────────────────────────────────────
async def test_接口_看与绑只给老板经理_报错给人话(mem: bs.MemStore) -> None:
    for fn in (api.bizview_owner_map, api.bizview_owner_map_set):
        assert "_biz_viewer" in inspect.getsource(fn)
    await _customer("C3", "安和科技有限公司", hubspot="7788123")
    got = await api.bizview_owner_map(user=MGR)
    assert got["unmatched"] == 1 and got["items"][0]["source_label"].startswith("CRM")
    assert (await api.bizview_owner_map_set(api.BizviewOwnerMapBody(source="crm:hubspot", owner="7788123", uid=6),
                                            user=MGR))["ok"]
    with pytest.raises(HTTPException) as e:
        await api.bizview_owner_map_set(api.BizviewOwnerMapBody(source="crm:hubspot", owner="7788123", uid=999), user=BOSS)
    assert e.value.status_code == 404 and "本公司" in str(e.value.detail)
    with pytest.raises(HTTPException) as e:
        await api.bizview_owner_map_set(api.BizviewOwnerMapBody(source="erp:kingdee", owner="x", uid=6), user=BOSS)
    assert e.value.status_code == 400


def test_留痕不记负责人写法_记被绑的账号号() -> None:
    # 按新契约改：原来锁的是「负责人写法与被绑的人都不记」。绑定 = 把这位负责人名下所有客户的金额给了一个账号，事后要查得到
    # 给了谁 → 记被绑的**账号号**（to_uid）；CRM 里的负责人写法（姓名 / 邮箱）照旧不记。行为锁在
    # test_fix1375_r3_owner_claims。
    src = inspect.getsource(bo.bind)
    m = re.search(r'log_decision\("bizview_owner_map",(.*?)\)\n', src, re.S)
    assert m and "owner=" not in m.group(1) and "to_uid=" in m.group(1)


# ── 删账号 ──────────────────────────────────────────────────────────────────────
async def test_删账号_指定清掉_手动对应一起删_接进连带清理(mem: bs.MemStore) -> None:
    from poc_pharma.shared import account_lifecycle as al
    from poc_pharma.shared import biz_store
    c1 = await _customer("C1", "华康贸易有限公司")
    c3 = await _customer("C3", "安和科技有限公司", hubspot="7788123")
    await bv.set_owner(EID, c1, 6, by_uid=1)
    await bo.bind(EID, "crm:hubspot", "7788123", 6, by_uid=1)
    assert await bv.owner_roots(EID, ZHAO) == {c1, c3}
    assert await bv.forget_user(6) == 1 and await bv.forget_user(6) == 0, "幂等"
    assert mem.state.entities[c1]["owner_uid"] is None
    assert "bv_ownermap" in biz_store.PERSONAL_KINDS
    assert await biz_store.store().forget_owner(EID, 6) == 1
    bo.reset_cache()
    assert await bv.owner_roots(EID, ZHAO) == set()
    src = inspect.getsource(al.execute_deletion)
    assert "bizview.forget_user(uid)" in src and ("bizview", "bizview", "forget_user") in al._COMPENSATE_STEPS
    assert '"bizview": 0' in inspect.getsource(al.compensate_once)
