"""组织架构·（只是数据，不改任何判定）。

锁：迁移 0030 / schema.sql / 代码自愈三处同一份 DDL；环检测（直接 / 间接 / 深度上限）、老板不能有上级、一人只有一个主上级；
上级链跳过离开 / 占位 / 停用；缓存与 capability_policy 同一套刷新（跳版本号·3 秒内重读·读不到库保留旧缓存）；
应急总闸 FF_ORG_POLICY；中央多租户认不出企业什么都不返回；接口权限（写与导入只老板 + 再验身·员工只看自己的上级链）；
多租户隔离；留痕 org_* 不记手机邮箱；**不调任何一家的通讯录接口**；**零变化**：can_use / 审批建单 / 审批列表
与组织架构完全无关（空表、有数据、组织模块整个炸掉，三种情况逐字段相同）。
"""
from __future__ import annotations

import contextlib
import copy
import pathlib
import re

import pytest
from fastapi import HTTPException

from poc_pharma import org_api
from poc_pharma.shared import org
from poc_pharma.shared import org_import as oi
from poc_pharma.tests.unit import _org_fakedb as fk
from poc_pharma.tests.unit._stable import stable

ROOT = pathlib.Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"
BOSS = {"user_id": 1, "account": "13900000001", "role": "boss", "enterprise_id": 1, "name": "老王"}
BOSS2 = {"user_id": 9, "account": "18600000099", "role": "boss", "enterprise_id": 2, "name": "别家老板"}


@pytest.fixture
def fdb(monkeypatch):
    db, _r = fk.install(monkeypatch)
    db.add_user(1, 1, "13900000001", "老王", role="boss")
    db.add_user(2, 1, "zhangmin@corp.com", "张敏", role="manager")
    db.add_user(3, 1, "13800000003", "李伟")
    db.add_user(4, 1, "13800000004", "王芳")
    db.add_user(5, 1, "13800000005", "赵强", status="disabled")
    db.add_user(9, 2, "18600000099", "别家老板", role="boss")
    return db


async def _person(uid=None, eid=1, **fields):
    out = await org.save_person(eid, 1, fields, user_id=uid) if uid else await org.save_person(eid, 1, fields)
    return out["person_id"]


# ── 三保险同一份 DDL ─────────────────────────────────────────────────────────────────────
def _norm(sql: str) -> str:
    s = re.sub(r"\s+", " ", sql).strip().rstrip(";").strip()
    return re.sub(r"\s*\)", ")", re.sub(r"\(\s*", "(", s))


# ── 环检测 / 老板 / 一人一个主上级 ──────────────────────────────────────────────────────────
async def test_环检测_直接_间接_深度上限(fdb):
    a, b, c = await _person(2), await _person(3), await _person(4)
    await org.save_person(1, 1, {"manager_person_id": a}, person_id=b)
    await org.save_person(1, 1, {"manager_person_id": b}, person_id=c)
    with pytest.raises(org.OrgError) as e:                      # 直接：b 的上级是 a，a 不能再以 b 为上级
        await org.save_person(1, 1, {"manager_person_id": b}, person_id=a)
    assert e.value.status == 409 and e.value.message == "李伟 的上级链里已经有 张敏，不能互为上级"
    with pytest.raises(org.OrgError) as e:                      # 间接：a ← b ← c
        await org.save_person(1, 1, {"manager_person_id": c}, person_id=a)
    assert e.value.key == "cycle" and "王芳 的上级链里已经有 张敏" in e.value.message
    with pytest.raises(org.OrgError) as e:
        await org.save_person(1, 1, {"manager_person_id": a}, person_id=a)
    assert e.value.key == "self_manager"
    chain = [await _person(display_name=f"层{i}") for i in range(org.MAX_DEPTH + 1)]
    for lo, hi in zip(chain, chain[1:], strict=False):
        await org.save_person(1, 1, {"manager_person_id": hi}, person_id=lo)
    with pytest.raises(org.OrgError) as e:                      # 再往下挂一层：上级链超过 20 层
        await org.save_person(1, 1, {"manager_person_id": chain[0]}, person_id=c)
    assert e.value.key == "too_deep"


async def test_老板不能有上级_不能标离开_一人只有一个主上级(fdb):
    boss, a, b = await _person(1), await _person(2), await _person(3)
    for f in ({"manager_person_id": a}, {"dotted_person_id": a}, {"status": "left"}):
        with pytest.raises(org.OrgError) as e:
            await org.save_person(1, 1, f, person_id=boss)
        assert e.value.key in ("boss_no_manager", "boss_no_leave")
    await org.save_person(1, 1, {"manager_person_id": a}, person_id=b)
    await org.save_person(1, 1, {"manager_person_id": boss, "dotted_person_id": a}, person_id=b)
    p = fdb.people[b]
    assert p["manager_person_id"] == boss and p["dotted_person_id"] == a      # 换主上级 = 替换，不是加一个
    with pytest.raises(org.OrgError) as e:
        await org.save_person(1, 1, {"dotted_person_id": boss}, person_id=b)
    assert e.value.key == "dotted_same"
    await org.save_person(1, 1, {"manager_person_id": a}, person_id=b)        # 主上级改成原第二上级 → 第二上级让位
    assert fdb.people[b]["manager_person_id"] == a and fdb.people[b]["dotted_person_id"] is None
    with pytest.raises(org.OrgError) as e:
        await org.save_person(1, 1, {}, user_id=3)          # 同一个账号只能有一行（已在组织里 → 改那一行）
        await org.save_person(1, 1, {}, person_id=a, user_id=3)
    assert e.value.key in ("person_linked", "user_linked")


async def test_部门_新建改名移动撤销(fdb):
    sales = (await org.dept_op(1, 1, "create", name="销售部"))["dept_id"]
    south = (await org.dept_op(1, 1, "create", name="华南组", parent_id=sales))["dept_id"]
    with pytest.raises(org.OrgError) as e:
        await org.dept_op(1, 1, "create", name="华南组", parent_id=sales)
    assert e.value.key == "dept_dup"
    with pytest.raises(org.OrgError) as e:
        await org.dept_op(1, 1, "move", dept_id=sales, parent_id=south)
    assert e.value.key == "dept_self_parent"
    a = await _person(3)
    await org.save_person(1, 1, {"dept_id": south}, person_id=a)
    with pytest.raises(org.OrgError) as e:
        await org.dept_op(1, 1, "archive", dept_id=sales)
    assert e.value.key == "dept_has_children"
    with pytest.raises(org.OrgError) as e:
        await org.dept_op(1, 1, "archive", dept_id=south)
    assert e.value.key == "dept_has_people" and e.value.extra["people"] == ["李伟"]
    await org.save_person(1, 1, {"dept_id": None}, person_id=a)
    await org.dept_op(1, 1, "archive", dept_id=south)
    assert fdb.depts[south]["archived_at"] is not None and south in fdb.depts   # 归档不删
    await org.dept_op(1, 1, "create", name="华南组", parent_id=sales)           # 归档后同名可再建
    await org.dept_op(1, 1, "rename", dept_id=sales, name="销售中心")
    assert fdb.depts[sales]["name"] == "销售中心"


# ── 上级链 / 团队 / 缓存 / 总闸 / 企业号推导 ─────────────────────────────────────────────────
async def test_上级链跳过离开占位停用_团队穿过离开的人(fdb, monkeypatch):
    boss, zm, lw, wf, zq = await _person(1), await _person(2), await _person(3), await _person(4), await _person(5)
    ph = await _person(display_name="占位甲")
    await org.save_person(1, 1, {"manager_person_id": boss}, person_id=zm)
    await org.save_person(1, 1, {"manager_person_id": zm}, person_id=ph)      # 占位
    await org.save_person(1, 1, {"manager_person_id": ph}, person_id=zq)      # 账号停用
    await org.save_person(1, 1, {"manager_person_id": zq}, person_id=lw)
    await org.save_person(1, 1, {"manager_person_id": lw}, person_id=wf)
    await org.save_person(1, 1, {"status": "left"}, person_id=lw)             # 离开
    monkeypatch.setattr(org, "_eid_now", lambda subject_key="": 1)
    assert org.manager_chain(4) == [2, 1]                                     # 王芳 → (李伟离开·赵强停用·占位) → 张敏 → 老王
    assert org.team_user_ids(2) == {4}                                        # 张敏的团队：只算在职、有账号、没停用的
    snap = org._CACHE[1]
    assert org.team_of(snap, zm) == {ph, zq, wf}                              # 穿过离开的李伟找到王芳
    snap2 = copy.deepcopy(snap)                                               # 脏数据里的环：读路径不死循环
    snap2["people"][boss]["manager_person_id"] = wf
    assert len(org.raw_chain(snap2, wf)) <= org.MAX_DEPTH
    monkeypatch.setenv("FF_ORG_POLICY", "0")                                  # 应急总闸：判定回「没有组织架构」，数据保留
    assert org.manager_chain(4) == [] and org.team_user_ids(2) == set() and not org.has_org()
    assert len(fdb.people) == 6


async def test_缓存刷新与capability同一套_读不到库保留旧缓存(fdb, monkeypatch):
    r = await org._redis()
    await _person(3)
    assert r.kv.get("capability:ver") == 1 and 1 in org._CACHE              # 改完：本进程立刻重读 + 跳同一个版本号
    org._CACHE.clear()
    org._VER.update(ver=None, checked=0.0, loaded=0.0)
    await org.maybe_refresh()
    assert 1 in org._CACHE and org._VER["ver"] == 1
    fdb.people.clear()
    await org.maybe_refresh()                                                 # 3 秒内不重看
    assert org._CACHE[1]["people"]
    org._VER["checked"] = 0.0
    await org.maybe_refresh()                                                 # 版本号没变 → 不重读
    assert org._CACHE[1]["people"]
    r.kv["capability:ver"] = 2
    fdb.fail = True                                                           # 读不到库：保留旧缓存、不记版本号
    org._VER["checked"] = 0.0
    await org.maybe_refresh()
    assert org._CACHE[1]["people"] and org._VER["ver"] == 1
    fdb.fail = False
    org._VER["checked"] = 0.0
    await org.maybe_refresh()
    assert 1 not in org._CACHE and org._VER["ver"] == 2


def test_中央多租户认不出企业什么都不返回(monkeypatch):
    from poc_pharma.shared import tenant
    from poc_pharma.shared.kb_tool import current_chat_id
    org._CACHE.clear()
    snap = org.empty_snap()
    snap["people"] = {1: org.new_person(7, person_id=1, user_id=3, manager_person_id=2),
                      2: org.new_person(7, person_id=2, user_id=4)}
    org._index(snap)
    org._CACHE[7] = snap
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: True)
    monkeypatch.delenv("CENTRAL_HOME_ENTERPRISE_ID", raising=False)
    tok = current_chat_id.set("oc_feishu_group")
    try:
        assert org._eid_now() is None and org.manager_chain(3) == [] and org.team_user_ids(4) == set()
        assert org.manager_chain(3, eid=7) == [4]                             # 调用方明说企业号才认
        monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)   # 单租户：唯一一家就是它
        assert org._eid_now() == 7 and org.manager_chain(3) == [4]
    finally:
        current_chat_id.reset(tok)
        org._CACHE.clear()


async def test_设置出厂值与校验(fdb):
    s = await org.get_settings(1)
    assert s == {"route_mode": "stepwise", "step_timeout_h": 48, "self_quota_autopass": False,
                 "superiors_can_grant": False, "superiors_can_delegate": False}
    for bad in ({"route_mode": "瞎写"}, {"step_timeout_h": 999}, {"step_timeout_h": True}):
        with pytest.raises(org.OrgError):
            await org.save_settings(1, 1, bad)
    out = await org.save_settings(1, 1, {"route_mode": "direct", "step_timeout_h": 0})
    assert out["route_mode"] == "direct" and out["step_timeout_h"] == 0 and fdb.settings[1]["step_timeout_h"] == 0
    assert (await org.get_settings(2))["step_timeout_h"] == 48               # 别家企业不受影响


async def test_删除账户时组织里去标识(fdb):
    a = await _person(3)
    fdb.people[a]["ext_key_hash"] = "x" * 64
    fdb.people[a]["match_hashes"] = ["y" * 64]
    assert await org.forget_user(3) == 1
    p = fdb.people[a]
    assert p["display_name"] == org.FORGOTTEN_NAME and p["ext_key_hash"] == "" and p["match_hashes"] == []
    assert p["status"] == "left"
    src = (PKG / "shared" / "account_lifecycle.py").read_text(encoding="utf-8")
    assert "await org.forget_user(uid)" in src


# ── 接口：权限 / 多租户 / 留痕 ─────────────────────────────────────────────────────────────
def test_接口权限_写与导入只老板且再验身_员工只看上级链():
    src = (PKG / "org_api.py").read_text(encoding="utf-8")
    posts = re.findall(r'@router\.post\("([^"]+)"\)\nasync def \w+\((.*?)\) -> ', src, re.S)
    assert len(posts) == 9
    # 部门 / 人的写操作开放给「老板给了编辑组织架构」的管理员、导入开放给「老板给了导入」的管理员（仍要再验身·范围在接口里
    # 按条核·锁 test_org_phase4_1112）；组织设置 / 撤销导入仍只老板（永不下放）。
    want = {"/api/dashboard/org/departments": "_org_editor_stepup", "/api/dashboard/org/person": "_org_editor_stepup",
            "/api/dashboard/org/settings": "_boss_only_stepup", "/api/dashboard/org/import/{batch}/undo": "_boss_only_stepup"}
    for path, sig in posts:
        dep = want.get(path, "_org_importer_stepup")
        assert f"Depends({dep})" in sig, path
    assert "_org_editor_stepup = _stepup.guarded(_org_editor_view)" in src
    assert "_org_importer_stepup = _stepup.guarded(_org_importer_view)" in src
    assert "org_tree(user: dict[str, Any] = Depends(current_user))" in src
    for fn in ("org_settings_get", "org_changes"):
        seg = src[src.index(f"async def {fn}("):][:300]
        assert "Depends(_boss_only)" in seg, fn
    for fn in ("org_import_batches", "org_import_get", "org_import_diff_csv"):
        seg = src[src.index(f"async def {fn}("):][:300]
        assert "Depends(_org_importer_view)" in seg, fn
    assert "= Body(" not in src and "dict = Body" not in src and "Request" not in src   # 全部 Pydantic 请求体
    assert "from poc_pharma.dashboard_api import DisableEmployeeBody, disable_employee" in src
    main = (PKG / "main.py").read_text(encoding="utf-8")
    assert "app.router.routes.extend(org_router.routes)" in main and "_orgimp.loop()" in main


async def test_员工看树_只看到自己和往上的上级链(fdb):
    boss, zm, lw, wf = await _person(1), await _person(2), await _person(3), await _person(4)
    await org.save_person(1, 1, {"manager_person_id": boss}, person_id=zm)
    await org.save_person(1, 1, {"manager_person_id": zm}, person_id=lw)
    await org.save_person(1, 1, {"manager_person_id": zm}, person_id=wf)      # 平级同事
    me = {"user_id": 3, "role": "sales", "enterprise_id": 1}
    out = await org_api.org_tree(me)
    assert [p["name"] for p in out["people"]] == ["李伟", "张敏", "老王"] and out["is_boss"] is False
    assert "unassigned" not in out and all("user_id" not in p for p in out["people"])
    full = await org_api.org_tree(BOSS)
    assert {p["name"] for p in full["people"]} == {"老王", "张敏", "李伟", "王芳"}
    assert {u["user_id"] for u in full["unassigned"]} == {5}
    nobody = await org_api.org_tree({"user_id": 5, "role": "sales", "enterprise_id": 1})
    assert nobody["people"] == []


async def test_多租户_别家企业看不到也改不了部门与人(fdb):
    d = (await org_api.org_departments(org_api.DeptOpBody(op="create", name="销售部"), BOSS))["dept_id"]
    a = (await org_api.org_person(org_api.PersonBody(user_id=3, dept_id=d), BOSS))["person_id"]
    other = await org_api.org_tree(BOSS2)
    assert other["departments"] == [] and other["people"] == [] and all(u["user_id"] == 9 for u in other["unassigned"])
    for call in (org_api.org_departments(org_api.DeptOpBody(op="rename", dept_id=d, name="偷改"), BOSS2),
                 org_api.org_person(org_api.PersonBody(person_id=a, title="偷改"), BOSS2),
                 org_api.org_person(org_api.PersonBody(user_id=3), BOSS2),
                 org_api.org_person(org_api.PersonBody(display_name="占位", manager_person_id=a), BOSS2)):
        with pytest.raises(HTTPException) as e:
            await call
        assert e.value.status_code == 404
    assert fdb.depts[d]["name"] == "销售部" and fdb.people[a]["title"] == ""
    assert all(p["enterprise_id"] == 1 for p in fdb.people.values())


async def test_留痕org事件_带企业号_不记手机邮箱_变更记录按企业(fdb):
    d = (await org_api.org_departments(org_api.DeptOpBody(op="create", name="销售部"), BOSS))["dept_id"]
    await org_api.org_person(org_api.PersonBody(user_id=2, dept_id=d, title="总监"), BOSS)
    await org_api.org_settings_set(org_api.OrgSettingsBody(step_timeout_h=24), BOSS)
    await org_api.org_departments(org_api.DeptOpBody(op="create", name="别家部门"), BOSS2)
    evs = [a["event"] for a in fdb.audit]
    assert evs[:3] == ["org_dept_create", "org_person_set", "org_settings_set"]
    assert all(a["fields"].get("enterprise_id") in (1, 2) for a in fdb.audit)
    assert "zhangmin@corp.com" not in repr(fdb.audit) and "13900000001" not in repr(fdb.audit)
    ch = await org_api.org_changes(30, BOSS)
    assert [x["event"] for x in ch["items"]] == ["org_settings_set", "org_person_set", "org_dept_create"]
    assert all(x["by"] == "老王" for x in ch["items"])
    assert [x["event"] for x in (await org_api.org_changes(30, BOSS2))["items"]] == ["org_dept_create"]
    assert "zhangmin" not in repr(ch) and "139" not in stable(ch)
    assert all(p["updated_by"] in ("", "uid:1") for p in fdb.people.values())   # 操作人只记编号，不记账号（手机 / 邮箱）


async def test_接口错误转人话_读不到库503(fdb):
    with pytest.raises(HTTPException) as e:
        await org_api.org_person(org_api.PersonBody(person_id=999, title="x"), BOSS)
    assert e.value.status_code == 404 and e.value.detail == "组织里没有这个人"
    with pytest.raises(HTTPException) as e:
        await org_api.org_person(org_api.PersonBody(), BOSS)
    assert e.value.status_code == 400
    fdb.fail = True
    with pytest.raises(HTTPException) as e:
        await org_api.org_tree(BOSS)
    assert e.value.status_code == 503
    with pytest.raises(HTTPException) as e:
        await org_api.org_tree({"user_id": 1, "role": "boss"})
    assert e.value.status_code == 400


# ── 不调任何一家的通讯录接口 ──────────────────────────────────────────────────────────────
CONTACT_PATHS = ("contact/v3", "contact/v2", "/contact/", "user/get", "user/list", "user/simplelist",
                 "department/list", "department/get", "topapi/v2/user", "topapi/user", "topapi/v2/department",
                 "topapi/department", "listsub", "FeishuContact", "feishu.contact")


def test_新模块绝不调通讯录接口():
    files = [PKG / "shared" / "org.py", PKG / "shared" / "org_import.py", PKG / "org_api.py",
             ROOT / "frontend" / "src" / "OrgPanel.tsx"]
    for f in files:
        s = f.read_text(encoding="utf-8")
        for bad in CONTACT_PATHS:
            assert bad not in s, (f.name, bad)
        assert "lark_oapi" not in s and "http_client" not in s and "httpx" not in s and "aiohttp" not in s, f.name
        assert "open.feishu.cn" not in s and "qyapi.weixin.qq.com" not in s and "oapi.dingtalk.com" not in s


# ── 零变化：can_use / 审批建单 / 审批列表与组织架构无关 ─────────────────────────────────────────
def _populate_cache() -> None:
    snap = org.empty_snap()
    snap["people"] = {1: org.new_person(1, person_id=1, user_id=7),
                      2: org.new_person(1, person_id=2, user_id=9, manager_person_id=1, title="组长")}
    snap["boss_uids"] = {7}
    org._index(snap)
    org._CACHE.clear()
    org._CACHE[1] = snap


def _org_explodes(monkeypatch) -> None:
    def boom(*a, **k):
        raise AssertionError("阶段 1 的判定不许读组织架构")
    for fn in ("manager_chain", "team_user_ids", "has_org", "_snap_for", "_eid_now", "effective_chain", "team_of",
               "policy_on", "load_snap", "refresh", "maybe_refresh"):
        monkeypatch.setattr(org, fn, boom)


def test_零变化_can_use与组织架构无关(monkeypatch):
    from poc_pharma.shared import capability_policy, operator_context, rbac, runtime_flags
    from poc_pharma.tests.unit.test_agent_tool_whitelist import _APPROVED
    monkeypatch.setattr(runtime_flags, "is_on", lambda name, default=None: name == "FF_RBAC" or bool(default))
    capability_policy._CACHE.clear()
    tools = sorted(_APPROVED)

    def run() -> dict[tuple[str, str], bool]:
        out = {}
        for role in sorted(rbac.ROLE_TOOLS):
            monkeypatch.setitem(rbac._USER_ROLES, "web:9", role)
            tok = operator_context.current_web_uid.set("9")
            try:
                for t in tools:
                    out[(role, t)] = rbac.can_use(t)
            finally:
                operator_context.current_web_uid.reset(tok)
        return out
    org._CACHE.clear()
    empty = run()
    for (role, t), v in empty.items():                                      # 基线 = 出厂表（与改前同一个公式）
        allowed = rbac.ROLE_TOOLS[role]
        assert v == (allowed == rbac._ALL or t in allowed), (role, t)
    _populate_cache()
    assert run() == empty
    monkeypatch.setenv("FF_ORG_POLICY", "0")
    assert run() == empty
    _org_explodes(monkeypatch)
    assert run() == empty
    org._CACHE.clear()


class _RecConn:
    def __init__(self, log: list) -> None:
        self.log = log

    async def execute(self, sql, *a):
        self.log.append(("execute", sql, a))

    async def fetchval(self, sql, *a):
        self.log.append(("fetchval", sql, a))
        return 41 if "INSERT INTO approval_requests" in sql else None

    async def fetchrow(self, sql, *a):
        self.log.append(("fetchrow", sql, a))
        return None

    async def fetch(self, sql, *a):
        self.log.append(("fetch", sql, a))
        if "FROM approval_requests" in sql:
            from datetime import datetime
            return [{"ticket_id": 41, "chat_id": "dash:1:9:c", "agent": "sales", "task_text": "给华康连锁返点 8 个点",
                     "reason": "须经老板审批", "status": "PENDING", "requester": "", "decided_by": "", "comment": "",
                     "created_at": datetime(2026, 11, 12, 9, 0), "decided_at": None, "reminded_at": None,
                     "enterprise_id": 1, "requester_uid": 9, "payload": None}]
        return []

    def transaction(self):
        return contextlib.nullcontext()


async def test_零变化_审批建单与审批列表与组织架构无关(monkeypatch):
    from poc_pharma import dashboard_api
    from poc_pharma.shared import approval_gate, ops_notify, tenant

    async def _eid(**k):
        return 1

    async def _false():
        return False

    async def _noop(*a, **k):
        return None
    monkeypatch.setattr(tenant, "current_eid", _eid)
    monkeypatch.setattr(tenant, "is_multi_tenant", _false)
    monkeypatch.setattr(approval_gate, "_bump_rev", _noop)
    monkeypatch.setattr(approval_gate, "_schema_ready", True)
    monkeypatch.setattr(ops_notify, "notify_oncall", _noop)

    async def run() -> tuple:
        log: list = []

        @contextlib.asynccontextmanager
        async def _conn(dsn=None):
            yield _RecConn(log)
        monkeypatch.setattr(approval_gate, "get_connection", _conn)
        from poc_pharma.db import db_client
        monkeypatch.setattr(db_client, "get_connection", _conn)
        ticket = await approval_gate.submit("dash:1:9:c", "sales", "给华康连锁返点 8 个点", "须经老板审批",
                                            requester_uid=9)
        listed = await dashboard_api.approvals_list(all=1, user={**BOSS, "user_id": 7})
        return ticket, listed, log
    org._CACHE.clear()
    base = await run()
    assert base[0] == 41 and base[1]["pending"] == 1 and base[1]["items"][0]["ticket"] == 41
    assert not any("org_" in x[1] for x in base[2])
    _populate_cache()
    assert await run() == base
    _org_explodes(monkeypatch)
    assert await run() == base
    org._CACHE.clear()


def test_零变化_判定文件一行都不读组织架构():
    for rel in ("shared/rbac.py", "shared/approval_gate.py", "shared/risk_control.py", "shared/capability_policy.py",
                "shared/margin_gate.py", "shared/output_reviewer.py", "shared/injection_guard.py",
                "agents/client/capabilities/price_admin.py", "shared/service_base.py"):
        p = PKG / rel
        if not p.exists():
            continue
        s = p.read_text(encoding="utf-8")
        assert "shared import org\n" not in s and "shared.org " not in s and "org_import" not in s, rel
        assert not re.search(r"\borg_(people|departments|settings|import)", s), rel
        assert not re.search(r"from poc_pharma\.shared import [^\n]*\borg\b", s), rel


# ── 三语：后端发到界面的固定话术都有英文和马来语 ─────────────────────────────────────────────
def _dict_keys(name: str) -> set[str]:
    import json
    out = set()
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', (ROOT / "frontend" / "src" / name).read_text(encoding="utf-8")):
        out.add(json.loads(m.group(1)))
    return out


def test_后端话术都有英文和马来语():
    en, ms = _dict_keys("i18n_en.ts"), _dict_keys("i18n_ms.ts")
    labels = list(org.MSG.values()) + list(oi.MSG.values()) + list(org_api.MSG.values())
    labels += ["留空（向老板汇报）", "都不对上账号", "忽略", org.FORGOTTEN_NAME]
    miss = [s for s in labels if s not in en or s not in ms]
    assert not miss, "缺译：\n" + "\n".join(miss)
    src = (ROOT / "frontend" / "src" / "i18n_en.ts").read_text(encoding="utf-8")
    for s in labels:
        if "{" in s:
            import json
            line = next(ln for ln in src.splitlines() if ln.strip().startswith(json.dumps(s, ensure_ascii=False)))
            for ph in re.findall(r"\{\w+\}", s):
                assert line.count(ph) == 2, s


# ── 前端：只在 2.0 外壳 / 写操作走再验身 / 旧后端提示升级 ─────────────────────────────────────
def test_前端组织架构面板_只被2点0外壳引用_两壳拷贝不碰():
    src = ROOT / "frontend" / "src"
    users = [p.name for p in src.glob("*.tsx") if re.search(r'from "\./OrgPanel"', p.read_text(encoding="utf-8"))]
    assert users == ["LiquidApp.tsx"]
    for f in ("LiquidModules.tsx", "ModuleDetail.tsx"):
        assert "OrgPanel" not in (src / f).read_text(encoding="utf-8") and "/org/" not in (src / f).read_text(encoding="utf-8")
    app = (src / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert "<OrgPanel " in app and "{orgSec}" in app and "{capSec}" in app
    assert '"员工与权限": ["boss"]' in app                                  # 只给老板的页面
    api = (src / "api.ts").read_text(encoding="utf-8")
    for path in ("/api/dashboard/org/person", "/api/dashboard/org/departments", "/org/import/${Number(batch)}/map",
                 "/org/import/${Number(batch)}/resolve", "/org/import/${Number(batch)}/apply",
                 "/org/import/${Number(batch)}/undo", "/org/import/${Number(batch)}/discard"):
        i = api.index(path)
        assert "withReauth(" in api[i - 160:i], path
    assert 'orgImportUpload: (platform: string, file: File): Promise<any> => withReauth(async () => {' in api
    panel = (src / "OrgPanel.tsx").read_text(encoding="utf-8")
    assert 'e?.status === 404) setOutdated(true)' in panel and 't("需要升级服务端后才能使用组织架构")' in panel
    assert 't("一并停用 Lucia 账号")' in panel and "im.disable.has" in panel      # 默认不勾（Set 起始为空）
    assert "disable: new Set()" in panel
    for step in ("选来源并上传", "对列确认", "看差异", "完成"):
        assert f'"{step}"' in panel
    assert "(up.sample || [])" in panel                                       # 对列时前 5 行预览


def test_前端面板里每一句中文都有英文和马来语():
    en, ms = _dict_keys("i18n_en.ts"), _dict_keys("i18n_ms.ts")
    src = (ROOT / "frontend" / "src" / "OrgPanel.tsx").read_text(encoding="utf-8")
    code = "\n".join(ln for ln in src.splitlines() if not ln.strip().startswith("//"))
    import json
    miss = []
    for m in re.finditer(r'"((?:[^"\\]|\\.)*)"', code):
        s = json.loads(f'"{m.group(1)}"')
        if re.search(r"[一-鿿]", s) and (s not in en or s not in ms):
            miss.append(s)
    assert not miss, miss
