# ruff: noqa: N802, N806
"""「CRM 里的负责人 ↔ Lucia 账号」改成**编号对编号**。

老板的话：「有什么信息是员工永远改不了的且不一致的呢？」→ 只认两个系统各自生成、员工改不了、不重复的编号：CRM 的用户编号 ↔ Lucia 的账号编号。
后来又补了一句「现在系统很多手动的啊」→ 能自动对上的必须自动，只有系统真分不清的才问人。

真 `bizview` + 真 `bizview_owners` + 真 `crm_sync.record_bizview` + 真 `crm_store.prepare`（内存库·不连任何服务）。锁：
  - 第一次对上（`auto_bind`·同步完跑）：⓪ 工号一致（两边比指纹·原文不存·撞了不认）① 登录邮箱一致 ② 姓名恰好一位
    ③ 重名按组织架构的部门分；分不出 → 留给人选；手机号、显示名不参与；只给编号的（HubSpot / Salesforce）自动对不上；
  - 对上之后只认记下来的那一对编号：CRM 里改名字 / 换邮箱、Lucia 里来了同名的新人、员工改显示名 / 在 CRM 把自己改成别人的名字，都不变也冒充不了；
  - 账号停用 → 这一对不算数、重新启用 → 恢复；同一个 CRM 用户编号只对一个账号；改绑 / 自动对上都留痕（只记编号）；
    取消过的不再自动对上、自动对上不盖人选的；
  - 自动对上后给老板和经理一条汇总（一天最多一条·不带姓名邮箱）；
  - 「待确认的负责人」：对到的人已经从别的来路负责这位客户的不列、不计数、不提醒；没有别的来路的照旧列（搁置规则一字没动）；
  - 邮箱不从业务全景的读出口出去、本机 CRM 记录里只有打码值；老写法（没有编号的老数据）照原口径、不把新逻辑带偏。
"""
from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import pytest

from poc_pharma import bizview_api as api
from poc_pharma.channels import base
from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_owners as bo
from poc_pharma.shared import crm_model as cm
from poc_pharma.shared import crm_store, crm_sync, observability, org, org_import, secretary_outbox
from poc_pharma.tests.unit._stable import stable
from poc_pharma.tests.unit.test_c3_crm_sync import FR

EID = 9
SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"
REAL = "华康贸易有限公司"
MEMBERS = [
    {"user_id": 1, "account": "boss@x.test", "name": "王总", "display_name": "", "role": "boss"},
    {"user_id": 2, "account": "mgr@x.test", "name": "周经理", "display_name": "", "role": "manager"},
    {"user_id": 5, "account": "li@x.test", "name": "小李", "display_name": "", "role": "sales"},
    {"user_id": 6, "account": "zhao@x.test", "name": "赵敏", "display_name": "", "role": "sales"},
    {"user_id": 11, "account": "zw.sales@x.test", "name": "张伟", "display_name": "", "role": "sales"},      # 销售部的张伟
    {"user_id": 12, "account": "13800002222", "name": "张伟", "display_name": "", "role": "ops"},            # 运营部的张伟（手机号注册）
]
DEPTS = {5: ["销售部"], 6: ["销售部", "华东组"], 11: ["销售部"], 12: ["运营部"]}
LI = {"user_id": 5, "enterprise_id": EID, "role": "sales", "name": "小李"}
ZHAO = {"user_id": 6, "enterprise_id": EID, "role": "sales", "name": "赵敏"}
ZW_SALES = {"user_id": 11, "enterprise_id": EID, "role": "sales", "name": "张伟"}
ZW_OPS = {"user_id": 12, "enterprise_id": EID, "role": "ops", "name": "张伟"}
BOSS = {"user_id": 1, "enterprise_id": EID, "role": "boss", "name": "王总"}
MGR = {"user_id": 2, "enterprise_id": EID, "role": "manager", "name": "周经理"}


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch):
    from cryptography.fernet import Fernet

    from poc_pharma.shared import biz_store, compute_guard, field_crypto, omni_link
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    for k in ("FF_BIZVIEW", "FF_BIZVIEW_STAFF_MONEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OMNI_STORE", "memory")
    omni_link._MEM.__init__()
    store = bv.use_memory()
    docs = biz_store.use_memory()

    async def _names() -> set[str] | None:
        return {"管制品A"}
    monkeypatch.setattr(bv, "_rx_names", _names)
    monkeypatch.setattr(compute_guard, "restricted_names", _names)
    box: dict[str, Any] = {"members": [dict(m) for m in MEMBERS], "depts": {k: list(v) for k, v in DEPTS.items()}, "log": [],
                           "emps": {}}

    async def _pepper() -> str:
        return "测试用的实例密钥"

    async def _emps(eid: int) -> dict[int, str]:
        return dict(box["emps"])
    monkeypatch.setattr(org_import, "pepper", _pepper)
    monkeypatch.setattr(bo, "load_emp_fps", _emps)

    async def _members(eid: int) -> list[dict[str, Any]]:
        return [dict(m) for m in box["members"]]

    async def _depts(eid: int) -> dict[int, list[str]]:
        return {k: list(v) for k, v in box["depts"].items()}
    monkeypatch.setattr(bo, "load_members", _members)
    monkeypatch.setattr(bo, "load_depts", _depts)
    monkeypatch.setattr(observability, "log_decision", lambda event, **kw: box["log"].append((event, kw)))
    monkeypatch.setattr(crm_sync, "_bizview", lambda: bv)
    bo.reset_cache()
    box.update(bv=store, docs=docs)
    yield box
    bv.use_postgres()
    biz_store.use_postgres()
    omni_link._MEM.__init__()
    bo.reset_cache()
    field_crypto._reset_for_test()


async def _sync(provider: str, ext: str, name: str, *, auto: bool = True, **owner: Any) -> int:
    """一条 CRM 公司走完真的那几步：统一记录 → 落库前处理（邮箱打码）→ 记进业务全景 →（同步完）自动对上。→ 这位客户的实体编号。"""
    rec = cm.company(ext, name, **owner)
    assert rec is not None
    row = {**(await crm_store.prepare(rec, EID)), "tainted": False, "rx_hit": False}
    assert await crm_sync.record_bizview(EID, provider, [row])
    bo.reset_cache()
    if auto:
        await bo.auto_bind(EID)
    ent = await bv.designated_owner(EID, f"crm:{provider}", f"{provider}:company:{ext}")
    assert ent[0] is not None
    return int(ent[0])


def _how(ov: dict[str, Any], owner: str) -> dict[str, Any]:
    return next(i for i in ov["items"] if i["owner"] == owner)


# ── 第一次对上 ① 登录邮箱 ─────────────────────────────────────────────────────────────
async def test_两位同名张伟_CRM用户的邮箱是销售部那位的登录邮箱_自动对到他_另一位不受影响(env: Any) -> None:
    c = await _sync("zoho", "A1", "安和科技有限公司", owner="张伟", owner_id="U1", owner_name="张伟", owner_email=" ZW.Sales@X.test ")
    assert await bv.owner_roots(EID, ZW_SALES) == {c}, "邮箱一致（大小写、首尾空白不计）→ 自动对到销售部的张伟"
    assert await bv.owner_roots(EID, ZW_OPS) == set() and c not in await bv.visible_roots(EID, ZW_OPS), "另一位张伟看不到"
    assert await bo.load_bindings(EID) == {("crm:zoho", "id:U1"): 11}, "记下来的是「CRM 用户编号 ↔ 账号编号」这一对"
    it = _how(await bo.overview(EID), "id:U1")
    assert (it["uid"], it["how"], it["name"], it["dept"], it["account"]) == (11, "email", "张伟", "销售部", "zw.sales@x.test")
    assert (it["owner_id"], it["owner_name"], it["owner_email"]) == ("U1", "张伟", "zw.sales@x.test")
    ev = [kw for name, kw in env["log"] if name == "bizview_owner_map_auto"]
    assert ev == [{"eid": EID, "source": "crm:zoho", "crm_user": "U1", "to_uid": 11, "how": "email"}], "留痕只记编号"
    assert "张伟" not in json.dumps(ev, ensure_ascii=False) and "x.test" not in json.dumps(ev)


async def test_没同步完之前不现比名字邮箱_只认记下来的那一对(env: Any) -> None:
    c = await _sync("zoho", "A1", "安和科技有限公司", auto=False, owner="小李", owner_id="U5", owner_name="小李", owner_email="li@x.test")
    assert await bv.owner_roots(EID, LI) == set(), "编号说法没有记下来的对应 → 不认（不现比名字 / 邮箱）"
    assert await bo.owner_uid_of(EID, "zoho", "id:U5") is None
    assert await bo.auto_bind(EID) == 1
    assert await bv.owner_roots(EID, LI) == {c} and await bo.owner_uid_of(EID, "zoho", "id:U5") == 5
    assert await bo.auto_bind(EID) == 0, "已经有对应的不再动"
    code = inspect.getsource(bo._uid_of)
    assert code.index("key.startswith(ID_PREFIX)") < code.index("match_member("), "编号说法先返回、走不到按姓名邮箱现比那一步"


# ── ⓪ 工号一致 ───────────────────────────────────────────────────────────────────────
def _org_fp(emp_no: str) -> str:
    """组织架构导入那一头对「工号」那一列的算法（org_import：同一把实例密钥·按企业·同一套规范化）——这里照它原样算一遍。"""
    hm = org_import.make_hm("测试用的实例密钥", EID)
    return hm("k", org_import._key_id(org_import.tokenize(emp_no, hm)))


async def test_工号的指纹与组织架构导入是同一种算法_原文哪里都不存(env: Any) -> None:
    assert await bo.emp_fp(EID, " ｅ-1001 ") == _org_fp("E-1001"), "全角半角、大小写、空白不计（与导入同一套规范化）"
    assert await bo.emp_fp(EID, "E-1002") != _org_fp("E-1001") and await bo.emp_fp(EID, "") == "" and await bo.emp_fp(EID, None) == ""
    assert await bo.emp_fp(EID + 1, "E-1001") != _org_fp("E-1001"), "按企业隔开"
    src = inspect.getsource(bo.emp_fp)
    assert "org_import.make_hm(await org_import.pepper()" in src and "org_import._key_id(org_import.tokenize(" in src
    rec = cm.company("A1", "安和科技有限公司", owner="张伟", owner_id="U1", owner_name="张伟", owner_emp="E-1001")
    assert rec["fields"]["owner_emp"] == "E-1001"
    row = await crm_store.prepare(rec, EID)
    assert "owner_emp" not in row["data"] and "E-1001" not in json.dumps(row["data"]), "本机 CRM 记录里不留工号"
    await _sync("zoho", "A1", "安和科技有限公司", auto=False, owner="张伟", owner_id="U1", owner_name="张伟", owner_emp="E-1001")
    raw = [a for a in env["bv"].state.assertions.values() if a["field"] == "owner"][-1]
    assert json.loads(raw["value_json"]) == {"id": "U1", "name": "张伟", "emp_fp": _org_fp("E-1001")} and "E-1001" not in raw["value_json"]
    assert "E-1001" not in json.dumps(await bo.overview(EID), ensure_ascii=False)


async def test_读组织架构里登记的工号指纹_只读老板管理员导入的那一份_已离开的不算(monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = "a" * 64, "b" * 64
    snap = {"uid_pid": {11: 1, 12: 2, 6: 3, 5: 4}, "people": {
        1: {"ext_key_hash": a, "status": "active"}, 2: {"ext_key_hash": b, "status": "left"},
        3: {"ext_key_hash": "", "status": "active"}, 4: {"ext_key_hash": "不是指纹", "status": "active"}}}
    monkeypatch.setattr(org, "_snap_for", lambda eid, subject_key="": snap)
    assert await bo.load_emp_fps(EID) == {11: a}
    monkeypatch.setattr(org, "_snap_for", lambda eid, subject_key="": None)
    assert await bo.load_emp_fps(EID) == {}, "没导入过 / 组织架构关着 → 这一步自然跳过"
    src = inspect.getsource(bo.load_emp_fps)
    assert "ext_key_hash" in src and "app_users" not in src and "display_name" not in src


async def test_两位同名同部门的张伟_CRM给的工号对上其中一位_自动对到他_另一位看不到(env: Any) -> None:
    env["depts"][12] = ["销售部"]                                             # 同名、同部门：名字、部门都分不出
    env["emps"] = {11: _org_fp("E-1001"), 12: _org_fp("E-1002"), 6: _org_fp("E-0006")}
    c = await _sync("zoho", "A1", "安和科技有限公司", owner="张伟", owner_id="U1", owner_name="张伟", owner_emp="e-1002")
    it = _how(await bo.overview(EID), "id:U1")
    assert (it["uid"], it["how"]) == (12, "emp")
    assert await bv.owner_roots(EID, ZW_OPS) == {c} and await bv.owner_roots(EID, ZW_SALES) == set()
    ev = [kw for name, kw in env["log"] if name == "bizview_owner_map_auto"]
    assert ev == [{"eid": EID, "source": "crm:zoho", "crm_user": "U1", "to_uid": 12, "how": "emp"}]
    # 工号排在邮箱前面：邮箱是赵敏的、工号是销售部张伟的 → 按工号
    await _sync("zoho", "A2", "健安商贸有限公司", owner="某某", owner_id="U9", owner_name="某某", owner_email="zhao@x.test", owner_emp="E-1001")
    assert await bo.owner_uid_of(EID, "zoho", "id:U9") == 11


async def test_工号撞了_两个账号同一个工号_不认_照常往下一条走(env: Any) -> None:
    env["emps"] = {11: _org_fp("E-1001"), 12: _org_fp("E-1001"), 6: _org_fp("E-0006")}        # 两位张伟登记了同一个工号
    await _sync("zoho", "A1", "安和科技有限公司", owner="张伟", owner_id="U1", owner_name="张伟", owner_emp="E-1001")
    assert await bo.load_bindings(EID) == {}, "工号撞了不认；名字重名、没有部门 → 留给人选"
    await _sync("zoho", "A2", "健安商贸有限公司", owner="赵敏", owner_id="U6", owner_name="赵敏", owner_emp="E-1001")
    it = _how(await bo.overview(EID), "id:U6")
    assert (it["uid"], it["how"]) == (6, "name"), "工号这一步跳过，往下按姓名对上"
    f = bo.first_match
    assert f(MEMBERS, {}, {"emp": "c" * 64, "name": "小李"}, {5: "d" * 64}) == (5, "name"), "工号谁都对不上 → 往下走"
    assert f(MEMBERS, {}, {"emp": "c" * 64}, {99: "c" * 64}) == (None, ""), "对上的账号不在用 → 不认"
    assert f(MEMBERS, {}, {"emp": "", "name": "小李"}, {6: ""}) == (5, "name"), "没有工号不会和「没登记工号」的人对上"
    assert bo.who_of(json.dumps({"id": "U1", "emp_fp": "E-1001"}))["emp"] == "", "说法里的工号只认指纹的样子"


# ── ② 姓名恰好一位 → 自动对上并锁成编号 ─────────────────────────────────────────────────
async def test_名字唯一_自动对上并锁成编号_之后来了同名的新人_这一对不变_新人认不成(env: Any) -> None:
    c = await _sync("pipedrive", "9", "安和科技有限公司", owner="小李", owner_id=501, owner_name="小李")      # CRM 没给邮箱
    it = _how(await bo.overview(EID), "id:501")
    assert (it["uid"], it["how"]) == (5, "name") and await bv.owner_roots(EID, LI) == {c}
    env["members"].append({"user_id": 13, "account": "li2@x.test", "name": "小李", "display_name": "", "role": "sales"})
    bo.reset_cache()
    await _sync("pipedrive", "9", "安和科技有限公司", owner="小李", owner_id=501, owner_name="小李")
    assert await bo.owner_uid_of(EID, "pipedrive", "id:501") == 5, "重名的人入职后，已有的这一对不变"
    NEW = {"user_id": 13, "enterprise_id": EID, "role": "sales", "name": "小李"}
    assert await bv.owner_roots(EID, NEW) == set() and c not in await bv.visible_roots(EID, NEW), "新来的同名的人认不成"
    assert await bo.load_bindings(EID) == {("crm:pipedrive", "id:501"): 5}


async def test_名字唯一但CRM给的邮箱和他的登录邮箱不一样_不自动_留给人选_没邮箱照自动_邮箱相同走邮箱那一步(env: Any) -> None:
    # CRM 里的赵敏邮箱是 zm@crm.test、Lucia 里唯一的赵敏登录邮箱是 zhao@x.test → 多半是两个人：不自动对上
    c = await _sync("zoho", "A1", "安和科技有限公司", owner="赵敏", owner_id="U6", owner_name="赵敏", owner_email="zm@crm.test")
    assert await bo.load_bindings(EID) == {} and await bv.owner_roots(EID, ZHAO) == set()
    it = _how(await bo.overview(EID), "id:U6")
    assert (it["uid"], it["how"], it["same_name"]) == (None, "", [6]), "不自动；界面照常把这位同名账号排在前面（标「名字相同」）"
    await bo.bind(EID, "crm:zoho", "id:U6", 6, by_uid=1)                    # 老板看过，确实是同一个人 → 选一次
    assert await bv.owner_roots(EID, ZHAO) == {c}
    # CRM 没给邮箱 → 照旧按姓名唯一自动对上
    await _sync("pipedrive", "9", "健安商贸有限公司", owner="小李", owner_id=501, owner_name="小李")
    assert _how(await bo.overview(EID), "id:501")["how"] == "name" and await bo.owner_uid_of(EID, "pipedrive", "id:501") == 5
    # 邮箱相同 → 走邮箱那一步（哪怕名字不一样）；名字写成「赵敏」、邮箱却是小李的登录邮箱 → 按邮箱对到小李
    await _sync("zoho", "A2", "明德医疗器械有限公司", owner="赵敏", owner_id="U7", owner_name="赵敏", owner_email="li@x.test")
    it = _how(await bo.overview(EID), "id:U7")
    assert (it["uid"], it["how"]) == (5, "email")
    f = bo.first_match
    assert f(MEMBERS, {}, {"name": "赵敏", "email": "zm@crm.test"}) == (None, "")
    assert f(MEMBERS, {}, {"name": "赵敏", "email": " ZHAO@X.test "}) == (6, "email")
    assert f(MEMBERS, {}, {"name": "赵敏", "email": "不是邮箱"}) == (6, "name"), "CRM 那一栏不是邮箱 = 没给邮箱"
    phone_login = [{"user_id": 30, "account": "13800003333", "name": "钱多多", "display_name": "", "role": "sales"}]
    assert f(phone_login, {}, {"name": "钱多多", "email": "qdd@crm.test"}) == (30, "name"), "他是手机号登录（没有邮箱可比）→ 照旧自动"
    assert f(MEMBERS, {}, {"name": "赵敏", "email": "zm@crm.test", "emp": "c" * 64}, {6: "c" * 64}) == (6, "emp"), "工号一致排在最前、不受这条影响"


# ── ③ 重名按部门 / 分不出留给人选 ──────────────────────────────────────────────────────
async def test_同名不同部门_CRM给了部门_按组织架构的部门自动对上(env: Any) -> None:
    c = await _sync("zoho", "A1", "安和科技有限公司", owner="张伟", owner_id="U1", owner_name="张伟", owner_dept="运营部")
    it = _how(await bo.overview(EID), "id:U1")
    assert (it["uid"], it["how"], it["owner_dept"]) == (12, "dept", "运营部")
    assert await bv.owner_roots(EID, ZW_OPS) == {c} and await bv.owner_roots(EID, ZW_SALES) == set()


async def test_同名同部门_或没有部门信息_不自动_列给人选_选了之后只认编号(env: Any) -> None:
    c = await _sync("zoho", "A1", "安和科技有限公司", owner="张伟", owner_id="U1", owner_name="张伟")                    # 没有部门
    env["depts"][12] = ["销售部"]                                                                                # 两位张伟同一个部门
    c2 = await _sync("zoho", "A2", "健安商贸有限公司", owner="张伟", owner_id="U2", owner_name="张伟", owner_dept="销售部")
    c3 = await _sync("zoho", "A3", "明德医疗器械有限公司", owner="张伟", owner_id="U3", owner_name="张伟", owner_dept="财务部")   # 谁都不在这个部门
    assert await bo.load_bindings(EID) == {}, "分不出就不自动"
    assert await bv.owner_roots(EID, ZW_SALES) == set() and await bv.owner_roots(EID, ZW_OPS) == set()
    ov = await bo.overview(EID)
    assert ov["unmatched"] == 3
    it = _how(ov, "id:U1")
    assert (it["uid"], it["how"], it["same_name"], it["owner_name"]) == (None, "", [11, 12], "张伟"), "同名的几位列出来（界面排在前面）"
    pick = {m["user_id"]: m for m in ov["members"]}
    assert pick[11] == {"user_id": 11, "name": "张伟", "role": "sales", "dept": "销售部", "account": "zw.sales@x.test"}
    assert pick[12]["dept"] == "销售部" and pick[12]["account"] == "", "登录账号是手机号的不给出来"
    assert stable("13800002222") not in stable(json.dumps(ov, ensure_ascii=False))
    await _sync("zoho", "A4", "同名老板测试有限公司", owner="王总", owner_id="U8", owner_name="王总")
    assert await bo.owner_uid_of(EID, "zoho", "id:U8") == 1, "CRM 用户就是老板本人 → 照样自动对上（老板本来就看全部·无害）"
    env["members"].append({"user_id": 15, "account": "w2@x.test", "name": "王总", "display_name": "", "role": "sales"})
    await _sync("zoho", "A5", "同名老板测试二有限公司", owner="王总", owner_id="U9", owner_name="王总")
    assert _how(await bo.overview(EID), "id:U9")["same_name"] == [15], "给人选的同名名单里不列老板（下拉里本来就没有老板）"
    await bo.bind(EID, "crm:zoho", "id:U1", 12, by_uid=2)                                                       # 经理选了运营（现在在销售部）的那位
    it = _how(await bo.overview(EID), "id:U1")
    assert (it["uid"], it["how"], it["by_name"]) == (12, "bound", "周经理")
    assert await bv.owner_roots(EID, ZW_OPS) == {c} and await bv.owner_roots(EID, ZW_SALES) == set()
    assert c2 not in await bv.owner_roots(EID, ZW_OPS) and c3 not in await bv.owner_roots(EID, ZW_OPS), "别的 CRM 用户（哪怕同名）不跟着算"


async def test_只给编号的CRM_没有名字邮箱_自动对不上_手动选一次(env: Any) -> None:
    c = await _sync("hubspot", "1", "安和科技有限公司", owner="7788123", owner_id="7788123")
    ov = await bo.overview(EID)
    it = _how(ov, "id:7788123")
    assert (it["uid"], it["how"], it["owner_name"], it["owner_email"], it["same_name"]) == (None, "", "7788123", "", [])
    assert await bv.owner_roots(EID, ZHAO) == set()
    await bo.bind(EID, "crm:hubspot", "id:7788123", 6, by_uid=1)
    assert await bv.owner_roots(EID, ZHAO) == {c}


def test_第一次对上谁_纯函数_手机号显示名不参与() -> None:
    ms = [*MEMBERS, {"user_id": 20, "account": "wang@x.test", "name": "王芳", "display_name": "赵敏", "role": "sales"}]
    f = bo.first_match
    assert f(ms, DEPTS, {"email": "ZHAO@x.test", "name": "随便"}) == (6, "email")
    assert f(ms, DEPTS, {"email": "13800002222", "name": ""}) == (None, ""), "手机号不是邮箱 → 不按它认"
    assert f(ms, DEPTS, {"name": "13800002222"}) == (None, ""), "名字写成别人的手机号也不认"
    assert f(ms, DEPTS, {"name": "赵敏"}) == (6, "name"), "只认账号姓名：把显示名改成「赵敏」的王芳不算（否则这里是两位 → 对不上 / 对错）"
    assert f(ms, DEPTS, {"name": "王芳"}) == (20, "name")
    assert f(ms, DEPTS, {"name": "张伟"}) == (None, "") and f(ms, {}, {"name": "张伟", "dept": "销售部"}) == (None, "")
    assert f(ms, DEPTS, {"name": "张伟", "dept": " 销售部 "}) == (11, "dept")
    assert f(ms, DEPTS, {"name": "赵敏", "dept": "华东组"}) == (6, "name") and f(ms, DEPTS, {"name": "李"}) == (None, "")
    assert f(ms, DEPTS, {"name": "张伟", "email": "nobody@x.test"}) == (None, "")
    src = inspect.getsource(bo.first_match) + inspect.getsource(bo.same_name)
    assert "display_name" not in src and "phone" not in src and "mobile" not in src


# ── 对上之后只认编号：改名 / 换邮箱 / 冒名 ───────────────────────────────────────────────
async def test_CRM里给这位用户改了名字换了邮箱_已有的对应不变(env: Any) -> None:
    c = await _sync("zoho", "A1", "安和科技有限公司", owner="小李", owner_id="U5", owner_name="小李", owner_email="li@x.test")
    assert await bv.owner_roots(EID, LI) == {c}
    await _sync("zoho", "A1", "安和科技有限公司", owner="赵敏", owner_id="U5", owner_name="赵敏", owner_email="zhao@x.test")
    assert await bv.owner_roots(EID, LI) == {c} and await bv.owner_roots(EID, ZHAO) == set(), "编号没变 → 还是小李；名字邮箱只是显示"
    it = _how(await bo.overview(EID), "id:U5")
    assert (it["uid"], it["owner_name"], it["owner_email"], it["customers"]) == (5, "赵敏", "zhao@x.test", 1), "显示的是 CRM 里现在的名字"


async def test_员工在CRM里把自己的名字改成别人的名字_认到的还是他自己_冒充不了(env: Any) -> None:
    mine = await _sync("zoho", "A1", "小李自己的客户有限公司", owner="小李", owner_id="U5", owner_name="小李", owner_email="li@x.test")
    hers = await _sync("zoho", "A2", "赵敏的大客户有限公司", owner="赵敏", owner_id="U6", owner_name="赵敏", owner_email="zhao@x.test")
    # 小李在 CRM 里把自己改名叫「赵敏」、邮箱也改成赵敏的 → 他名下那条记录带的还是他自己的编号 U5
    await _sync("zoho", "A1", "小李自己的客户有限公司", owner="赵敏", owner_id="U5", owner_name="赵敏", owner_email="zhao@x.test")
    assert await bv.owner_roots(EID, LI) == {mine} and await bv.owner_roots(EID, ZHAO) == {hers}
    assert await bv.money_can_see(EID, LI, hers) is False and hers not in await bv.visible_roots(EID, LI)


async def test_员工在Lucia把显示名改成别人的名字_认不成别人(env: Any) -> None:
    hers = await _sync("zoho", "A2", "赵敏的大客户有限公司", auto=False, owner="赵敏", owner_id="U6", owner_name="赵敏")
    for m in env["members"]:
        if m["user_id"] == 5:
            m["display_name"] = "赵敏"                       # 小李把自己的显示名改成「赵敏」
    bo.reset_cache()
    assert await bo.auto_bind(EID) == 1
    assert await bo.owner_uid_of(EID, "zoho", "id:U6") == 6, "只认账号姓名：真赵敏照常对上，没被挤成重名"
    assert await bv.owner_roots(EID, LI) == set() and await bv.money_can_see(EID, LI, hers) is False


async def test_老写法里长得像编号的名字不认_编号区分大小写_超长编号换摘要(env: Any) -> None:
    assert bo.okey("id:U6") == "id:U6" and bo.okey("ID:U6") == "" and bo.okey(" ｉｄ：U6 ") == "", "老写法的文字以 id: 开头 → 不认"
    assert bo.who_of('"id:U6"') is None and bo.who_of('{"name": "id:U6"}') is None
    assert bo.who_of('{"id": "bad id!", "name": "赵敏"}') is None, "写了编号但不合规 → 整条不认（不退回按名字）"
    assert bo.who_of('{"id": 501, "name": "小李"}') == {"text": "id:501", "id": "501", "name": "小李", "email": "", "dept": "", "emp": ""}
    assert bo.id_text("005A") != bo.id_text("005a") and bo.okey("id:005A") == "id:005A"
    long = "a" * 60
    assert bo.id_text(long).startswith("id:#") and len(f"crm:xiaoshouyi|{bo.id_text(long)}") <= 80 and bo.okey(bo.id_text(long))
    assert bo.id_text(True) == "" and bo.id_text("") == "" and bo.id_text("a b") == ""
    await _sync("zoho", "A2", "赵敏的大客户有限公司", owner="赵敏", owner_id="U6", owner_name="赵敏")
    # 这版之前的老数据：负责人只是一段文字。有人把名字写成「id:U6」→ 不当成 CRM 用户 U6
    await bv.record_assertion(EID, source="crm:zoho", source_ref="zoho:company:A9", entity_kind="customer",
                              entity_key={"crm": "zoho:A9", "name": "小李自己的客户有限公司"}, field="owner", value="id:U6", tainted=True)
    bo.reset_cache()
    assert [i["owner"] for i in (await bo.overview(EID))["items"]] == ["id:U6"] and _how(await bo.overview(EID), "id:U6")["customers"] == 1


# ── 停用 / 一个编号只对一个账号 / 留痕 / 取消 ─────────────────────────────────────────────
async def test_账号停用_这一对不算数_重新启用_恢复_停用期间不会被改对给别人(env: Any) -> None:
    c = await _sync("zoho", "A1", "安和科技有限公司", owner="赵敏", owner_id="U6", owner_name="赵敏", owner_email="zhao@x.test")
    assert await bv.owner_roots(EID, ZHAO) == {c}
    zhao = next(m for m in env["members"] if m["user_id"] == 6)
    env["members"].remove(zhao)                                             # 停用 / 离开企业：成员表里没有她了
    env["members"].append({"user_id": 14, "account": "zhao2@x.test", "name": "赵敏", "display_name": "", "role": "sales"})   # 又来了一位同名的
    bo.reset_cache()
    assert await bv.owner_roots(EID, ZHAO) == set() and await bo.owner_uid_of(EID, "zoho", "id:U6") is None
    assert await bo.auto_bind(EID) == 0, "这位 CRM 用户已经有对应记录 → 不会自动改对给同名的新人"
    assert await bv.owner_roots(EID, {"user_id": 14, "enterprise_id": EID, "role": "sales", "name": "赵敏"}) == set()
    it = _how(await bo.overview(EID), "id:U6")
    assert (it["uid"], it["how"]) == (None, "")
    env["members"].append(zhao)                                             # 重新启用
    bo.reset_cache()
    assert await bv.owner_roots(EID, ZHAO) == {c}


async def test_同一个CRM用户编号只对一个账号_改绑留痕记编号_取消后不再自动对上(env: Any) -> None:
    c = await _sync("zoho", "A1", "安和科技有限公司", owner="赵敏", owner_id="U6", owner_name="赵敏", owner_email="zhao@x.test")
    await bo.bind(EID, "crm:zoho", "id:U6", 5, by_uid=1)                    # 老板改绑：这位 CRM 用户其实是小李在用
    assert await bo.load_bindings(EID) == {("crm:zoho", "id:U6"): 5}
    assert await bv.owner_roots(EID, LI) == {c} and await bv.owner_roots(EID, ZHAO) == set(), "改绑后原来那位当场不算"
    live = [d for d in await env["docs"].list(bo.MAP_KIND, EID, status=("active",), limit=50)]
    assert [(d["ref"], d["owner_uid"]) for d in live] == [("crm:zoho|id:U6", 5)], "在用的对应只有一条"
    assert all("赵敏" not in json.dumps(d["data"], ensure_ascii=False) and "x.test" not in json.dumps(d["data"])
               for d in await env["docs"].list(bo.MAP_KIND, EID, limit=50)), "对应记录里不存 CRM 里的名字 / 邮箱"
    ev = [kw for name, kw in env["log"] if name == "bizview_owner_map"]
    assert ev == [{"eid": EID, "source": "crm:zoho", "bound": True, "by": 1, "to_uid": 5, "crm_user": "U6", "prev_uid": 6}]
    await bo.bind(EID, "crm:zoho", "id:U6", None, by_uid=1)                 # 取消
    assert await bo.load_bindings(EID) == {} and await bv.owner_roots(EID, LI) == set()
    assert _how(await bo.overview(EID), "id:U6")["how"] == "off"
    assert await bo.auto_bind(EID) == 0 and await bv.owner_roots(EID, ZHAO) == set(), "人取消过的不再自动对上（哪怕邮箱一致）"
    await bo.bind(EID, "crm:zoho", "id:U6", 6, by_uid=2)
    assert await bv.owner_roots(EID, ZHAO) == {c}
    with pytest.raises(bo.OwnerMapError) as e:
        await bo.bind(EID, "crm:zoho", "id:U6", 999, by_uid=1)
    assert e.value.code == "no_member"
    with pytest.raises(bo.OwnerMapError):
        await bo.bind(EID, "crm:zoho", "id:bad id", 6, by_uid=1)


async def test_自动对上不盖人选的_一个账号可以对多家CRM各一个编号(env: Any) -> None:
    await _sync("zoho", "A1", "安和科技有限公司", auto=False, owner="赵敏", owner_id="U6", owner_name="赵敏", owner_email="zhao@x.test")
    snap = await bo._snapshot(EID, fresh=True)                              # 自动对上读到「还没有对应」之后、存之前，老板刚好手动选了小李
    await bo.bind(EID, "crm:zoho", "id:U6", 5, by_uid=1)

    async def _stale(eid: int, *, fresh: bool = False) -> dict[str, Any]:
        return snap
    orig = bo._snapshot
    try:
        bo._snapshot = _stale                                               # type: ignore[assignment]
        assert await bo.auto_bind(EID) == 0
    finally:
        bo._snapshot = orig                                                 # type: ignore[assignment]
    bo.reset_cache()
    assert await bo.load_bindings(EID) == {("crm:zoho", "id:U6"): 5}, "存的时候原子地再看一眼：有人选过就不写"
    c2 = await _sync("pipedrive", "9", "健安商贸有限公司", owner="小李", owner_id=77, owner_name="小李")
    assert await bo.load_bindings(EID) == {("crm:zoho", "id:U6"): 5, ("crm:pipedrive", "id:77"): 5}
    assert c2 in await bv.owner_roots(EID, LI)


# ── 自动对上之后告诉老板和经理 ─────────────────────────────────────────────────────────
async def test_自动对上后的汇总_一天最多一条_不带姓名邮箱_被挡住的第二天补上(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    r = FR()

    async def _redis() -> FR:
        return r
    monkeypatch.setattr(base, "redis", _redis)
    sent: list[tuple[str, dict[str, Any]]] = []

    async def _notify(text: str, **kw: Any) -> bool:
        sent.append((text, kw))
        return True
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _notify)
    assert await bo.tell_auto(EID, 0) == 0 and sent == [], "这一轮没有新对上的 → 不发"
    await _sync("zoho", "A1", "安和科技有限公司", auto=False, owner="赵敏", owner_id="U6", owner_name="赵敏", owner_email="zhao@x.test")
    await _sync("zoho", "A2", "健安商贸有限公司", auto=False, owner="小李", owner_id="U5", owner_name="小李")
    n = await bo.auto_bind(EID)
    assert n == 2 and await bo.tell_auto(EID, n) == 2, "老板和经理各一条"
    assert {kw["to_uid"] for _t, kw in sent} == {1, 2} and all(kw["eid"] == EID for _t, kw in sent), "只按人投递"
    text = sent[0][0]
    assert text.startswith("自动对上了 2 位 CRM 用户") and "CRM 负责人对应" in text and "可以改或取消" in text
    for bad in ("赵敏", "小李", "x.test", "U6", "U5"):
        assert bad not in text
    await _sync("zoho", "A3", "明德医疗器械有限公司", auto=False, owner="周经理", owner_id="U2", owner_name="周经理")
    n = await bo.auto_bind(EID)
    assert n == 1 and await bo.tell_auto(EID, n) == 0 and len(sent) == 2, "一天最多一条"
    await r.delete(f"bizview:ownerauto:told:{EID}")                          # 第二天
    assert await bo.tell_auto(EID, 0) == 2 and sent[-1][0].startswith("自动对上了 1 位 CRM 用户"), "被挡住的没丢，第二天补上"
    await r.delete(f"bizview:ownerauto:told:{EID}")
    assert await bo.tell_auto(EID, 0) == 0 and len(sent) == 4, "说过的不重复说"


async def test_同步完那一步_先自动对上再算待确认_出错不影响同步(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []

    async def _auto(eid: int) -> int:
        calls.append(("auto", eid))
        return 3

    async def _tell_auto(eid: int, n: int = 0) -> int:
        calls.append(("tell_auto", eid, n))
        raise RuntimeError("通知出口坏了")

    async def _tell_held(eid: int) -> int:
        calls.append(("tell_held", eid))
        return 0
    monkeypatch.setattr(bo, "auto_bind", _auto)
    monkeypatch.setattr(bo, "tell_auto", _tell_auto)
    monkeypatch.setattr(bo, "tell_held", _tell_held)
    await crm_sync._tell_owner_held(EID)
    assert calls == [("auto", EID), ("tell_auto", EID, 3), ("tell_held", EID)]
    src = inspect.getsource(crm_sync.sync_once)
    assert "await _tell_owner_held(eid)" in src[src.index('if res["ok"]:'):src.index("elif res[")], "只在同步成功那一支跑"


# ── 待确认的负责人：已有别的来路的不列 ───────────────────────────────────────────────────
async def _held_case(env: Any, **owner: Any) -> int:
    """进销存来的真实客户（带系统编号·应收 4321）+ CRM 里一条同名公司 → 这条 CRM 负责人说法先不算（name_only·R3 的口径）。"""
    a = await bv.record_assertion(EID, source="erp:kingdee", source_ref="k2", entity_kind="customer",
                                  entity_key={"lucia_id": "C2", "name": REAL}, field="receivable", value="4321")
    assert a is not None
    c2 = int(bv._store.state.assertions[a]["entity_id"])
    assert await _sync("zoho", "A1", REAL, **owner) == c2
    return c2


async def test_搁置规则没变_编号说法照样先不算_对上人不等于确认_确认后才生效(env: Any) -> None:
    c2 = await _held_case(env, owner="赵敏", owner_id="U6", owner_name="赵敏", owner_email="zhao@x.test")
    snap = await bo._snapshot(EID, fresh=True)
    assert snap["claims"] == [] and snap["held"] == [(c2, "crm:zoho", "id:U6", "name_only")], "同名公司挂上来的说法照旧先不算"
    assert await bo.held_uids(EID, c2) == {6} and await bo.crm_owner_uids(EID, c2) == set()
    assert await bv.owner_roots(EID, ZHAO) == set() and await bv.money_can_see(EID, ZHAO, c2) is False, "对上账号 ≠ 这条说法算数"
    ov = await bo.overview(EID)
    assert ov["held"] == 1 and ov["held_items"] == [
        {"entity_id": c2, "source": "crm:zoho", "source_label": ov["held_items"][0]["source_label"], "owner": "赵敏", "why": "name_only",
         "uid": 6, "customer": REAL, "uid_name": "赵敏", "how": "email", "owner_key": "id:U6", "owner_email": "zhao@x.test"}]
    await bv.set_owner(EID, c2, 6, by_uid=1)                                # 老板确认
    assert await bv.money_can_see(EID, ZHAO, c2) is True and (await bo.overview(EID))["held"] == 0


async def test_对到的人已经从别的来路负责这位客户_不列不计数不提醒_没有别的来路的照旧列(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = await _held_case(env, owner="赵敏", owner_id="U6", owner_name="赵敏", owner_email="zhao@x.test")
    assert (await bo.overview(EID))["held"] == 1
    env["bv"].state.sales_person_customers["赵敏"] = {"C2"}                  # Lucia 订单上的销售本来就是赵敏（独立来路）
    bo.reset_cache()
    assert await bv.owner_roots(EID, ZHAO) == {c2} and await bv.money_can_see(EID, ZHAO, c2) is True, \
        "核实：搁置只是不把这条 CRM 说法算进候选，订单销售这条来路照旧算数（她本来就看得到金额）"
    ov = await bo.overview(EID)
    assert (ov["held"], ov["held_items"], ov["held_customers"]) == (0, [], 0), "确认不确认没有区别 → 不列"
    assert (await bo._snapshot(EID, fresh=True))["held"] == [(c2, "crm:zoho", "id:U6", "name_only")], "判定没动：这条说法仍是搁置的"
    assert await bo.held_uids(EID, c2) == {6}
    r = FR()

    async def _redis() -> FR:
        return r
    monkeypatch.setattr(base, "redis", _redis)
    sent: list[str] = []

    async def _notify(text: str, **kw: Any) -> bool:
        sent.append(text)
        return True
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _notify)
    assert await bo.tell_held(EID) == 0 and sent == [], "不触发待确认通知"
    # 另一位客户：CRM 里写的是小李，他没有任何别的来路 → 照旧列、照旧等确认
    b = await bv.record_assertion(EID, source="erp:kingdee", source_ref="k3", entity_kind="customer",
                                  entity_key={"lucia_id": "C3", "name": "健安商贸有限公司"}, field="receivable", value="8765")
    c3 = int(bv._store.state.assertions[b]["entity_id"])
    assert await _sync("zoho", "A3", "健安商贸有限公司", owner="小李", owner_id="U5", owner_name="小李") == c3
    ov = await bo.overview(EID)
    assert ov["held"] == 1 and [(h["entity_id"], h["uid"]) for h in ov["held_items"]] == [(c3, 5)]
    assert await bv.money_can_see(EID, LI, c3) is False and await bo.tell_held(EID) == 2 and sent[0].startswith("有 1 位客户")


async def test_查不出他是不是已经负责_照样列_不当成已经有人负责(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = await _held_case(env, owner="赵敏", owner_id="U6", owner_name="赵敏", owner_email="zhao@x.test")
    env["bv"].state.sales_person_customers["赵敏"] = {"C2"}

    async def _boom(eid: int, user: dict[str, Any]) -> set[int]:
        raise RuntimeError("库不通")
    monkeypatch.setattr(bv, "owner_roots", _boom)
    bo.reset_cache()
    assert [(h["entity_id"], h["uid"]) for h in (await bo.overview(EID))["held_items"]] == [(c2, 6)], "读不到 → 照样列（从严）"


async def test_同一个CRM里两条记录_负责人编号不同但名字一样_算有争议_编号一样名字不同_不算(env: Any) -> None:
    key = {"lucia_id": "C7", "name": "健安商贸有限公司"}

    async def claim(ref: str, value: Any) -> None:
        assert await bv.record_assertion(EID, source="crm:zoho", source_ref=f"zoho:company:{ref}", entity_kind="customer",
                                         entity_key=key, field="owner", value=value, tainted=True) is not None
    await claim("7", {"id": "U11", "name": "张伟"})
    await claim("8", {"id": "U12", "name": "张伟"})                           # CRM 里两位重名的用户
    bo.reset_cache()
    snap = await bo._snapshot(EID, fresh=True)
    assert snap["claims"] == [] and sorted(h[2:] for h in snap["held"]) == [("id:U11", "disputed"), ("id:U12", "disputed")], \
        "按编号比：两位不同的用户（原来按名字比 = 当成同一个人、不算争议）"
    rows = [{"root": 1, "source": "crm:zoho", "value_json": json.dumps({"id": "U5", "name": "小李"}), "confidence": None},
            {"root": 1, "source": "crm:zoho", "value_json": json.dumps({"id": "U5", "name": "李小明"}), "confidence": None}]
    live, held = bo.split_claims(rows)
    assert held == [] and live == [(1, "crm:zoho", "id:U5"), (1, "crm:zoho", "id:U5")], "同一个编号、CRM 里改过名字 → 不是争议"
    ov = await bo.overview(EID)
    assert sorted(h["owner_key"] for h in ov["held_items"]) == ["id:U11", "id:U12"] and {h["owner"] for h in ov["held_items"]} == {"张伟"}


# ── 邮箱不从别的出口出去 / 本机 CRM 记录只有打码值 / 价格红线 ─────────────────────────────────
async def test_负责人的邮箱只在对应页给老板经理_业务全景读出口只给名字_本机CRM记录只有打码值(env: Any) -> None:
    rec = cm.company("A1", "安和科技有限公司", owner="赵敏", owner_id="U6", owner_name="赵敏", owner_email="zhao@x.test")
    row = await crm_store.prepare(rec, EID)
    assert row["data"]["owner_id"] == "U6" and row["data"]["owner_email_masked"] == "z***@x.test" and "owner_email" not in row["data"]
    assert "zhao@x.test" not in json.dumps(row["data"]), "落本机 CRM 记录的那一份里没有邮箱原值"
    c = await _sync("zoho", "A1", "安和科技有限公司", owner="赵敏", owner_id="U6", owner_name="赵敏", owner_email="zhao@x.test")
    raw = [a for a in env["bv"].state.assertions.values() if a["field"] == "owner"]
    assert json.loads(raw[-1]["value_json"]) == {"id": "U6", "name": "赵敏", "email": "zhao@x.test"} and raw[-1]["confidence"] == bo.NAME_ONLY_CONF
    fs = await bv.facts(EID, c, "owner")
    assert [f["value"] for f in fs] == ["赵敏"], "读出口照旧是一段显示文字"
    st = await bv.current_state(EID, c)
    blob = json.dumps([fs, st, await bv.staff_view(EID, ZHAO, c, st)], ensure_ascii=False, default=str)
    assert "zhao@x.test" not in blob and "U6" not in blob
    await _sync("hubspot", "2", "健安商贸有限公司", owner="7788123", owner_id="7788123")
    c2 = (await bv.designated_owner(EID, "crm:hubspot", "hubspot:company:2"))[0]
    assert [f["value"] for f in await bv.facts(EID, c2, "owner")] == ["7788123"], "只有编号的照旧显示编号（与原来一样）"
    from poc_pharma import dashboard_api
    dep = next(r for r in api.router.routes if getattr(r, "path", "") == "/api/dashboard/bizview/owner-map"
               and "GET" in getattr(r, "methods", ())).dependant.dependencies
    assert [d.call for d in dep] == [dashboard_api._biz_viewer], "对应页只给老板 / 经理（门没变）"
    got = await api.bizview_owner_map(user=MGR)
    assert _how(got, "id:U6")["owner_email"] == "zhao@x.test"


async def test_受管制品相关的客户_负责人编号被抹掉_整条不认_金额一分不多露(env: Any) -> None:
    c = await _sync("zoho", "A1", "管制品A 专营 88 有限公司", owner="赵敏", owner_id="20261121", owner_name="赵敏", owner_email="zhao@x.test")
    raw = [a for a in env["bv"].state.assertions.values() if a["field"] == "owner"][-1]
    # 价格红线出口把值里的纯数字抹了（与原来只存一段文字时一样）→ 编号不合规 → 这条说法整条不认：不退回按名字 / 邮箱认
    assert raw["masked"] and json.loads(raw["value_json"])["name"] == "赵敏" and "20261121" not in raw["value_json"]
    assert await bo.load_bindings(EID) == {} and await bv.owner_roots(EID, ZHAO) == set() and (await bo.overview(EID))["items"] == []
    await bv.record_assertion(EID, source="erp:kingdee", source_ref="k9", entity_kind="customer",
                              entity_key={"crm": "zoho:A1"}, field="receivable", value="7654")
    st = await bv.staff_view(EID, LI, c, await bv.current_state(EID, c))
    assert stable("7654") not in stable(json.dumps(st, ensure_ascii=False, default=str)), "不是负责人的员工看不到这位客户的金额"


# ── 老写法照原口径 / 不把新逻辑带偏 / CRM 自己的商机 ─────────────────────────────────────
async def test_老数据的文字写法照原口径_老的对应记录不会让编号说法算数(env: Any) -> None:
    key = {"lucia_id": "C1", "name": "安和科技有限公司"}
    await bv.record_assertion(EID, source="crm:hubspot", source_ref="hubspot:company:1", entity_kind="customer", entity_key=key,
                              field="owner", value="7788123", tainted=True)          # 这版之前记的：只有一段文字
    await bo.bind(EID, "crm:hubspot", "7788123", 6, by_uid=1)                        # 当时按文字绑的
    c = (await bv.designated_owner(EID, "crm:hubspot", "hubspot:company:1"))[0]
    assert await bv.owner_roots(EID, ZHAO) == {c} and await bo.load_bindings(EID) == {("crm:hubspot", "7788123"): 6}, "老键仍认"
    assert _how(await bo.overview(EID), "7788123")["how"] == "bound"
    await bo.bind(EID, "crm:hubspot", "7788123", None, by_uid=1)
    assert await bo.load_bindings(EID) == {} and not await env["docs"].list(bo.MAP_KIND, EID, status=("off",), limit=5), "老写法取消 = 原口径"
    await bo.bind(EID, "crm:hubspot", "7788123", 6, by_uid=1)
    # 升级后重新同步：同一位负责人现在是编号说法 → 要重新选一次（老的对应记录不会被当成这一对编号）
    c2 = await _sync("hubspot", "2", "健安商贸有限公司", owner="7788123", owner_id="7788123")
    assert await bv.owner_roots(EID, ZHAO) == {c} and c2 not in await bv.owner_roots(EID, ZHAO)
    assert {i["owner"]: i["uid"] for i in (await bo.overview(EID))["items"]} == {"7788123": 6, "id:7788123": None}
    c3 = await _sync("zoho", "Z1", "明德医疗器械有限公司", owner="小李")            # 这条记录对方没给负责人编号 → 文字写法·按姓名现比（原口径）
    assert await bv.owner_roots(EID, LI) == {c3} and _how(await bo.overview(EID), "小李")["how"] == "matched"
    assert await bo.auto_bind(EID) == 0, "文字写法没有编号可记 → 不进自动对上"


async def test_CRM自己的商机_按记录上的负责人编号认_不看名字(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bv, "enabled", lambda eid: False)                   # 业务全景认不出这条 → 回落到 CRM 记录自己的负责人
    monkeypatch.setattr(bv, "staff_money_on", lambda eid: True)

    async def _snap(eid: int, *, fresh: bool = False) -> dict[str, Any]:
        return {"claims": [], "held": [], "members": [dict(m) for m in MEMBERS], "who": {},
                "bindings": {("crm:zoho", "id:U6"): 6}, "notes": {("crm:zoho", "id:U6"): {"how": "email", "by": None}}}
    monkeypatch.setattr(bo, "_snapshot", _snap)
    deal = {"external_id": "D1", "data": {"owner": "小李", "owner_id": "U6", "owner_name": "小李"}}      # CRM 里名字写的是小李、编号是赵敏的
    assert await bo.crm_deal_money_ok(EID, ZHAO, "zoho", deal, None) is True
    assert await bo.crm_deal_money_ok(EID, LI, "zoho", deal, None) is False, "名字是他也不认：只看编号"
    assert await bo.crm_deal_owner_ok(EID, ZHAO, "zoho", {"external_id": "D2", "data": {}},
                                      {"external_id": "9", "data": {"owner_id": "U6"}}) is True
    assert bo.owner_text({"owner": "小李", "owner_id": "bad id"}) == "", "写了编号但不合规 → 不退回按名字"
    assert bo.owner_text({"owner": "小李"}) == "小李" and bo.owner_text({"owner_id": 77}) == "id:77" and bo.owner_text(None) == ""


# ── 源码锁 / 前端 ───────────────────────────────────────────────────────────────────
def test_所有CRM负责人是哪个账号的地方都经同一个函数_认人不发任何网络请求() -> None:
    for fn in (bo.crm_owned, bo.crm_owner_uids, bo.held_uids, bo.owner_uid_of, bo._held_view, bo.overview):
        assert "_uid_of(snap" in inspect.getsource(fn), fn.__name__
    assert "owner_uid_of(" in inspect.getsource(bo._crm_deal_rel) and "owner_text(" in inspect.getsource(bo._crm_deal_rel)
    src = inspect.getsource(bo)
    assert src.count("match_member(") == 2, "按姓名邮箱现比只剩老写法那一处（另一处是函数定义）"
    code = "\n".join(ln for ln in src.split("\n") if not ln.strip().startswith(("#", '"""')) and "绝不调" not in ln)
    for bad in ("httpx", "http_client", "lark", "contact/v3", "dingtalk", "/owners", "/users", "systemusers"):
        assert bad not in code, bad
    assert "org._snap_for(" in inspect.getsource(bo.load_depts) and "app_users" not in inspect.getsource(bo.load_depts), \
        "部门只读组织架构（老板 / 管理员定的那一份）"
    route = inspect.getsource(api)
    assert '@router.post("/api/dashboard/bizview/owner-map")' in route
    seg = route[route.index('@router.post("/api/dashboard/bizview/owner-map")'):]
    assert "_biz_viewer_stepup" in seg[:400], "绑定 / 改绑 / 取消仍要再验身（R5）"


def test_前端_每行是CRM里的一位用户_怎么对上的说清楚_同名的排前面_仍走再验身() -> None:
    ui = (SRC / "BizView.tsx").read_text(encoding="utf-8")
    card = ui[ui.index("function OwnerMapCard("):ui.index("function RulesCard(")]
    for s in ('t("工号一致自动对上")', 't("邮箱一致自动对上")', 't("姓名一致自动对上")', 't("姓名和部门一致自动对上")', 'tf("{x} 手动选的"', 't("已取消对应")',
              't("还没对上")', 't("名字相同")', 't("对到的账号")'):
        assert s in card, s
    assert "it.same_name" in card and "same.has(Number(m.user_id))" in card and "[...first, ...members.filter(" in card, "名字相同的排在前面"
    assert "m.dept" in card and "m.account" in card, "下拉项带部门与登录邮箱"
    assert "bvApi.bindOwner(String(it.source), String(it.owner), v ? Number(v) : null)" in card, "发回去的是这一行的写法（编号）"
    assert "it.owner_name || it.owner_email || it.owner_id || it.owner" in card
    for bad in ("window.confirm", "window.prompt", "alert(", "prompt("):
        assert bad not in card, bad
    apis = (SRC / "bizviewApi.ts").read_text(encoding="utf-8")
    assert 'withReauth(() => apiReq("/api/dashboard/bizview/owner-map", { method: "POST"' in apis
    en, ms = (SRC / "i18n_en.ts").read_text(encoding="utf-8"), (SRC / "i18n_ms.ts").read_text(encoding="utf-8")
    for k in ("工号一致自动对上", "邮箱一致自动对上", "姓名一致自动对上", "姓名和部门一致自动对上", "{x} 手动选的", "名字相同", "自动对上了 {n} 位 CRM 用户"):
        assert f'"{k}":' in en and f'"{k}":' in ms, k
