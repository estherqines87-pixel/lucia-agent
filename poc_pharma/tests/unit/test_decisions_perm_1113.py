"""三件权限类决定（全选 A）。

锁：
1) 管理员导入预览只显示他范围内的人和部门：范围外的变化只给人数（「另有 N 人不在你的管理范围」），JSON / 差异 CSV 里
   一个名字都不出；看不见的变化有一条，提交就整批拒（放在「还有冲突没处理」之前判）；只能从看得见的行里挑上级；
   管理员只看得到 / 只能动他自己上传的批次；老板导入逐字段同原来；
2) 删员工账户收回他开给别人的能力 / 额度 / 代批 / 临时口径后告诉人：每个失去东西的人一条「某某开给你的「X」已收回（他的账户
   已删除）；如还需要，请找上级或老板重新开」，老板与失去东西的人此刻的上级一条汇总逐项列明并提醒「如还需要，请重新开一遍」；
   组织变动当场收回（reconcile）同一套文案；通知中心点名 + 绑定机器人私信；留痕只记条数；
3) 权限模块进自动修复红区（另见 test_autofix_redzone）。
"""
from __future__ import annotations

import csv
import io
import json
from typing import Any

import pytest
from fastapi import HTTPException
from starlette.datastructures import UploadFile

from poc_pharma import org_api
from poc_pharma.shared import approval_chain as ac
from poc_pharma.shared import grant_notice as gn
from poc_pharma.shared import org, rbac, runtime_flags
from poc_pharma.shared import org_grants as og
from poc_pharma.shared import org_import as oi
from poc_pharma.tests.unit import _phase4_fakedb as p4
from poc_pharma.tests.unit import test_org_phase4_1112 as t4

BOSS, CHEN, ZHOU = t4.BOSS, t4.CHEN, t4.ZHOU
HEAD = ["姓名", "手机", "邮箱", "部门", "直属上级", "职务"]
CMAP = {"name": "姓名", "mobile": "手机", "email": "邮箱", "dept": "部门", "manager": "直属上级", "title": "职务"}


@pytest.fixture
def world(monkeypatch):
    """同 的世界：老王(1·老板) ← 陈立(2·销售部) ← 李伟(3·华东组) ← 王芳(4·华东组)；陈立 ← 刘洋(6·华东组)；老王 ← 孙磊(8·运营
    部) ← 周敏(7·运营部)；赵强(5) 停用。"""
    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    from poc_pharma.shared import field_crypto
    field_crypto._reset_for_test()
    db, sink, redis = p4.install(monkeypatch)
    for uid, acct, name, role, kw in ((1, "13900000001", "老王", "boss", {"open_id": "ou_boss"}),
                                      (2, "chen@corp.com", "陈立", "manager", {"open_id": "ou_chen", "wecom": "chen"}),
                                      (3, "13800000003", "李伟", "sales", {"open_id": "ou_li", "wecom": "li"}),
                                      (4, "13800000004", "王芳", "sales", {"open_id": "ou_wang"}),
                                      (5, "13800000005", "赵强", "sales", {"status": "disabled"}),
                                      (6, "13800000006", "刘洋", "sales", {"open_id": "ou_liu"}),
                                      (7, "13800000007", "周敏", "ops", {}),
                                      (8, "13800000008", "孙磊", "manager", {"open_id": "ou_sun"}),
                                      (9, "18600000099", "别家老板", "boss", {})):
        db.add_user(uid, 2 if uid == 9 else 1, acct, name, role=role, **kw)
    monkeypatch.setattr(rbac, "role_of", lambda k: t4.ROLE_OF.get(k, "default"))
    monkeypatch.setattr(rbac, "name_of", lambda k: "")
    monkeypatch.setattr(rbac, "_DISABLED", {"web:5"})
    monkeypatch.setattr(runtime_flags, "is_on", lambda name, default=None: name == "FF_RBAC" or bool(default))
    yield db, sink, redis
    p4.reset_caches()
    field_crypto._reset_for_test()


async def _build(db) -> dict[str, Any]:
    d1 = (await org.dept_op(1, 1, "create", name="销售部"))["dept_id"]
    d2 = (await org.dept_op(1, 1, "create", name="华东组", parent_id=d1))["dept_id"]
    d3 = (await org.dept_op(1, 1, "create", name="运营部"))["dept_id"]
    pid = {}
    for uid in (1, 2, 3, 4, 5, 6, 7, 8):
        pid[uid] = (await org.save_person(1, 1, {}, user_id=uid))["person_id"]
    for who, mgr, dept in ((2, 1, d1), (3, 2, d2), (4, 3, d2), (6, 2, d2), (8, 1, d3), (7, 8, d3)):
        await org.save_person(1, 1, {"manager_person_id": pid[mgr], "dept_id": dept}, person_id=pid[who])
    from poc_pharma.shared import org_route
    await org_route.refresh()
    return {"pid": pid, "d1": d1, "d2": d2, "d3": d3}


def _rows(**over: list[Any]) -> list[list[Any]]:
    """整个公司一份（默认：只有李伟职务改成「组长」——华东组里、管理员范围内）。over 按姓名换一整行 / None = 去掉这一行。"""
    base = {
        "老王": ["老王", "13900000001", "", "", "", ""],
        "陈立": ["陈立", "", "chen@corp.com", "销售部", "老王", ""],
        "李伟": ["李伟", "13800000003", "", "销售部/华东组", "陈立", "组长"],
        "王芳": ["王芳", "13800000004", "", "销售部/华东组", "李伟", ""],
        "刘洋": ["刘洋", "13800000006", "", "销售部/华东组", "陈立", ""],
        "孙磊": ["孙磊", "13800000008", "", "运营部", "老王", ""],
        "周敏": ["周敏", "13800000007", "", "运营部", "孙磊", ""],
        "赵强": ["赵强", "13800000005", "", "", "", ""],
    }
    base.update(over)
    return [HEAD, *[r for r in base.values() if r is not None]]


def _csv(rows: list[list[Any]]) -> bytes:
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return buf.getvalue().encode("utf-8")


async def _admin(db, b: dict[str, Any], **scope: Any) -> None:
    from poc_pharma import grant_api as ga
    base = {"dept_ids": [b["d2"]], "can_edit_org": False, "can_import": True, "cap_groups": [], "quota_caps": {}}
    base.update(scope)
    await ga.admins_set(ga.AdminBody(user_id=7, scope=ga.AdminScopeBody(**base)), user=dict(BOSS))


async def _up_map(user: dict[str, Any], rows: list[list[Any]], name: str = "org.csv") -> dict[str, Any]:
    up = await org_api.org_import_upload(platform="other", file=UploadFile(io.BytesIO(_csv(rows)), filename=name),
                                         user=dict(user))
    m = await org_api.org_import_map(up["batch_id"], org_api.ImportMapBody(column_map=CMAP, strip_root=False),
                                     user=dict(user))
    return {**m, "up": up}


def _js(x: Any) -> str:
    return json.dumps(x, ensure_ascii=False, default=str)


async def _err(coro: Any) -> HTTPException:
    with pytest.raises(HTTPException) as e:
        await coro
    return e.value


# ── 1) 管理员导入预览 ────────────────────────────────────────────────────────────────────
async def test_管理员导入_范围内的照常显示_范围外只给人数不出名字_提交整批拒(world):
    db, _, _ = world
    b = await _build(db)
    await _admin(db, b)
    m = await _up_map(ZHOU, _rows(孙磊=["孙磊", "13800000008", "", "运营部", "老王", "主管"]))   # 孙磊在运营部：范围外
    plan = m["plan"]
    assert [x["name"] for x in plan["groups"]["title"]] == ["李伟"]                   # 范围内照常
    assert plan["out_of_scope"] == {"people": 1, "departments": 0}
    assert plan["summary"]["title"] == 1 and plan["summary"]["unresolved"] == 0
    # 差异预览里范围外 / 他自己 / 老板一个字都不出（对列那一步的前 5 行样例是他自己上传的这份文件，不是 Lucia 里的数据）
    text = _js(plan)
    for bad in ("孙磊", "运营部", "13800000008", "主管", "周敏", "老王", "赵强"):
        assert bad not in text, bad
    assert {r[1] for r in plan["rows_index"]} == {"李伟", "王芳", "刘洋"}                # 只能从看得见的行里挑上级
    # 再打开 / 导出差异：同样过滤
    got = await org_api.org_import_get(m["batch_id"], user=dict(ZHOU))
    assert got["plan"]["out_of_scope"]["people"] == 1 and "孙磊" not in _js(got["plan"])
    resp = await org_api.org_import_diff_csv(m["batch_id"], user=dict(ZHOU))
    body = resp.body.decode("utf-8")
    assert "李伟" in body and "孙磊" not in body and "另有 1 人不在你的管理范围" in body
    # 提交：整批拒（话术与生效核对同一句）·一行都没写
    before = {k: dict(v) for k, v in db.people.items()}
    e = await _err(org_api.org_import_apply(m["batch_id"], org_api.ImportApplyBody(), user=dict(ZHOU)))
    assert e.status_code == 403 and e.detail == og.MSG["org_scope_import"] == oi.MSG["out_of_scope"]
    assert {k: dict(v) for k, v in db.people.items()} == before


async def test_管理员导入_只交了自己部门的表_其他人离开与部门撤销都只给人数(world):
    db, _, _ = world
    b = await _build(db)
    await _admin(db, b)
    m = await _up_map(ZHOU, _rows(老王=None, 孙磊=None, 周敏=None, 赵强=None))
    plan = m["plan"]
    assert plan["groups"]["leave"] == [] and plan["groups"]["departments"] == []
    assert plan["out_of_scope"] == {"people": 3, "departments": 1}                    # 孙磊 / 周敏 / 赵强 + 运营部
    assert plan["effects"]["leaving_with_reports"] == []
    text = _js(plan)
    for bad in ("孙磊", "周敏", "赵强", "运营部"):
        assert bad not in text, bad
    body = (await org_api.org_import_diff_csv(m["batch_id"], user=dict(ZHOU))).body.decode("utf-8")
    assert "另有 3 人不在你的管理范围" in body and "另有 1 个部门不在你的管理范围" in body and "孙磊" not in body
    e = await _err(org_api.org_import_apply(m["batch_id"], org_api.ImportApplyBody(), user=dict(ZHOU)))
    assert e.detail == og.MSG["org_scope_import"]


async def test_管理员导入_全在范围内_照常生效(world):
    db, _, _ = world
    b = await _build(db)
    await _admin(db, b)
    m = await _up_map(ZHOU, _rows())
    assert m["plan"]["out_of_scope"] == {"people": 0, "departments": 0}
    out = await org_api.org_import_apply(m["batch_id"], org_api.ImportApplyBody(), user=dict(ZHOU))
    assert out["ok"] is True
    assert db.people[b["pid"][3]]["title"] == "组长"


async def test_管理员导入_范围外有没处理的冲突_拒的是范围外不是还有冲突_挑上级只能挑看得见的行(world):
    db, _, _ = world
    b = await _build(db)
    await _admin(db, b)
    newbie = ["新人甲", "13800000099", "", "销售部/华东组", "查无此人", ""]
    m = await _up_map(ZHOU, _rows(新人甲=newbie))
    conf = m["plan"]["conflicts"]
    assert [c["name"] for c in conf] == ["新人甲"] and conf[0]["kind"] == "missing"
    boss_view = await oi.get_batch(1, m["batch_id"])                                 # 老板视角拿到孙磊那一行的行号
    sun_row = next(r[0] for r in boss_view["plan"]["rows_index"] if r[1] == "孙磊")
    li_row = next(r[0] for r in boss_view["plan"]["rows_index"] if r[1] == "李伟")
    e = await _err(org_api.org_import_resolve(m["batch_id"], org_api.ImportResolveBody(row=conf[0]["id"],
                                                                                       choice=f"row:{sun_row}"),
                                              user=dict(ZHOU)))
    assert e.status_code == 400 and e.detail == oi.MSG["bad_choice"]                # 范围外的人不能当上级
    r2 = await org_api.org_import_resolve(m["batch_id"], org_api.ImportResolveBody(row=conf[0]["id"],
                                                                                   choice=f"row:{li_row}"),
                                          user=dict(ZHOU))
    assert r2["plan"]["summary"]["unresolved"] == 0
    out = await org_api.org_import_apply(m["batch_id"], org_api.ImportApplyBody(), user=dict(ZHOU))
    assert out["ok"] is True
    new = next(p for p in db.people.values() if p["display_name"] == "新人甲")
    assert new["dept_id"] == b["d2"] and new["manager_person_id"] == b["pid"][3]
    # 范围外那一行有没处理的冲突：管理员看不见 → 只给人数，提交拒的是「范围外」而不是「还有冲突」
    m2 = await _up_map(ZHOU, _rows(孙磊=["孙磊", "13800000008", "", "运营部", "查无此人", ""]), name="b.csv")
    assert m2["plan"]["conflicts"] == [] and m2["plan"]["summary"]["unresolved"] == 0
    assert m2["plan"]["out_of_scope"]["people"] == 1 and "孙磊" not in _js(m2["plan"])
    e2 = await _err(org_api.org_import_apply(m2["batch_id"], org_api.ImportApplyBody(), user=dict(ZHOU)))
    assert e2.detail == og.MSG["org_scope_import"]


async def test_管理员只看得到自己上传的批次_老板导入逐字段同原来(world):
    db, _, _ = world
    b = await _build(db)
    await _admin(db, b)
    rows = _rows(孙磊=["孙磊", "13800000008", "", "运营部", "老王", "主管"])
    mb = await _up_map(BOSS, rows)
    # 老板：没有 out_of_scope；范围外的变化照常列出（与不带视角直接调逐字段相同）
    assert "out_of_scope" not in mb["plan"]
    assert sorted(x["name"] for x in mb["plan"]["groups"]["title"]) == ["孙磊", "李伟"]
    direct = await oi.get_batch(1, mb["batch_id"])
    via_api = await org_api.org_import_get(mb["batch_id"], user=dict(BOSS))
    assert _js(direct) == _js(via_api)
    # 管理员：老板的批次不列、打不开、改不了；同一份文件另起一批（不回到老板那次预览）
    lst = await org_api.org_import_batches(user=dict(ZHOU))
    assert mb["batch_id"] not in [x["batch_id"] for x in lst["items"]]
    for coro in (org_api.org_import_get(mb["batch_id"], user=dict(ZHOU)),
                 org_api.org_import_diff_csv(mb["batch_id"], user=dict(ZHOU)),
                 org_api.org_import_apply(mb["batch_id"], org_api.ImportApplyBody(), user=dict(ZHOU)),
                 org_api.org_import_discard(mb["batch_id"], user=dict(ZHOU))):
        assert (await _err(coro)).status_code == 404
    ma = await _up_map(ZHOU, rows)
    assert ma["batch_id"] != mb["batch_id"] and ma["up"]["resumed"] is False
    lst2 = await org_api.org_import_batches(user=dict(ZHOU))
    assert [x["batch_id"] for x in lst2["items"]] == [ma["batch_id"]] and lst2["items"][0]["can_undo"] is False
    # 老板列表照旧看得到全部
    allb = await org_api.org_import_batches(user=dict(BOSS))
    assert {mb["batch_id"], ma["batch_id"]} <= {x["batch_id"] for x in allb["items"]}


def test_管理员视角_范围口径与生效核对同一套_纯函数():
    import inspect
    src = inspect.getsource(og.import_viewer)
    assert "scope_depts(snap, scope)" in src and 'snap["boss_uids"]' in src and "int(actor_uid)" in src
    s = inspect.getsource(oi.apply)
    assert s.index("hidden_changes(viewer.view(plan, snap))") < s.index('plan["public"]["summary"]["unresolved"]')
    assert s.index("_own(b, viewer)") < s.index("_base_fp(snap, users, hm)")
    api = inspect.getsource(org_api)
    assert api.count("viewer=await _viewer(user)") == 7 and "scope_check=check, viewer=viewer" in api
    # 前端：两句都按句型进了英 / 马词典
    from poc_pharma.tests.unit.test_i18n_coverage_1013 import SRC, _keys
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    for k in (oi.OUT_OF_SCOPE_PEOPLE, oi.OUT_OF_SCOPE_DEPTS):
        assert k in en and k in ms, k
        assert f'tf("{k}"' in (SRC / "OrgPanel.tsx").read_text(encoding="utf-8")


# ── 2) 收回时告诉人 ──────────────────────────────────────────────────────────────────────
async def _grants_from_chen(db, b: dict[str, Any]) -> dict[str, int]:
    """陈立（经理）开出去的：给李伟 额度 8% + 能力「经营数据与报表」+ 关掉「联网查询」+ 临时口径；给王芳 额度 3%；
    代批交给刘洋（D-1）；孙磊把代批交给陈立（D-2）。"""
    await org.save_settings(1, 1, {"superiors_can_grant": True})
    await t4._q("user:2", "discount_pct", 10)
    await t4._grant_q(CHEN, 3, "discount_pct", 8)
    await t4._grant_c(CHEN, 3, "biz_data", True)
    await t4._grant_c(CHEN, 3, "web", False)
    await t4._grant_q(CHEN, 4, "discount_pct", 3)
    d1 = await t4._deleg(2, 6, caps={"discount_pct": 5})
    d2 = await t4._deleg(8, 2, caps={"deal_amount": 1})
    t = await t4._exc_ticket(db, value=9)
    await t4._decide(CHEN, t, "approve_exception", exception={"kind": "quota", "key": "discount_pct", "value": 9})
    return {"d1": d1, "d2": d2}


async def _delete(db, uid: int, name: str) -> dict[str, int]:
    """模拟 account_lifecycle.execute_deletion 的顺序：账号去标识停用 → 组织里标离开 → org_grants.forget_user(uid, name=…)。"""
    db.users[uid].update(status="disabled", name="已删除成员")
    rbac._DISABLED.add(f"web:{uid}")
    await org.forget_user(uid)
    return await og.forget_user(uid, name=name)


async def test_删账户_失去东西的人各收一条_老板汇总逐项列明_提醒重新开一遍(world):
    db, sink, _ = world
    b = await _build(db)
    ids = await _grants_from_chen(db, b)
    sink.web.clear()
    sink.dm.clear()
    out = await _delete(db, 2, "陈立")
    assert out["granted"] == 4 and out["delegations"] == 2 and out["exceptions"] == 1
    li = [t for t in sink.web_to(3) if t.startswith("陈立开给你的")]                # 他本人那条（另一条是给他当王芳上级的汇总）
    assert len(li) == 1
    for want in ("额度「让价幅度 ≤ 8%」", "能力「经营数据与报表」", "临时口径（让价幅度 ≤ 9%", "已收回（他的账户已删除）",
                 "；如还需要，请找上级或老板重新开。"):
        assert want in li[0], want
    assert "联网查询" not in li[0]                                                   # 关掉的那项删了＝他恢复默认，不打扰他
    liu = [t for t in sink.web_to(6) if "已收回" in t]
    assert liu == [f"陈立开给你的代批权（D-{ids['d1']}）已收回（他的账户已删除）；如还需要，请找上级或老板重新开。"]
    sun = [t for t in sink.web_to(8) if "已收回" in t]
    assert sun == [f"你交给陈立的代批（D-{ids['d2']}）已收回（他的账户已删除）；如还需要，请重新指定代批人。"]
    boss = [t for t in sink.web_to(1) if t.startswith("陈立的账户已删除")]
    assert len(boss) == 1
    s = boss[0]
    assert s.startswith("陈立的账户已删除，他开给 李伟、王芳、刘洋 的以下权限 / 额度 / 代批已收回：")
    for want in ("· 李伟：能力「经营数据与报表」、额度「让价幅度 ≤ 8%」、临时口径（让价幅度 ≤ 9%", "· 王芳：额度「让价幅度 ≤ 3%」",
                 f"· 刘洋：代批权（D-{ids['d1']}）", f"· 孙磊交给他的代批（D-{ids['d2']}）也已收回",
                 "· 他给 李伟 关掉的「联网查询」已恢复为角色默认", "如还需要，请重新开一遍。"):
        assert want in s, want
    # 失去东西的人此刻的上级：王芳 → 李伟（不是老板）收到只列王芳的那份；李伟 / 刘洋的上级此刻是老板 → 不另发
    lead = [t for t in sink.web_to(3) if t.startswith("陈立的账户已删除")]
    assert lead == ["陈立的账户已删除，他开给 王芳 的以下权限 / 额度 / 代批已收回：\n· 王芳：额度「让价幅度 ≤ 3%」\n"
                    "如还需要，请重新开一遍。"]
    assert not sink.web_to(2)                                                        # 被删的人自己不发
    # 绑定机器人私信：李伟 / 刘洋 / 孙磊 / 老王（都有飞书绑定）；企业微信：李伟
    dm_to = {oid for oid, _t in sink.dm}
    assert {"ou_li", "ou_liu", "ou_sun", "ou_boss"} <= dm_to and "ou_chen" not in dm_to
    assert any(u == "li" and "陈立开给你的" in t for u, t in sink.wecom)
    # 留痕：只记原因与条数，不记名字
    ev = next(a for a in db.audit if a["event"] == "grant_revoke_notified")
    assert ev["fields"]["reason"] == "deleted" and ev["fields"]["bosses"] == 1 and ev["fields"]["targets"] == 4
    assert "陈立" not in _js(ev["fields"]) and "李伟" not in _js(ev["fields"])


async def test_删账户_他什么都没开给别人_一条都不发(world):
    db, sink, _ = world
    await _build(db)
    sink.web.clear()
    await _delete(db, 4, "王芳")
    assert sink.web == [] and sink.dm == []
    assert "grant_revoke_notified" not in t4._events(db)


async def test_删账户_只是管理员_老板收到管理员授权已收回(world):
    db, sink, _ = world
    b = await _build(db)
    await _admin(db, b)
    sink.web.clear()
    await _delete(db, 7, "周敏")
    s = [t for t in sink.web_to(1) if t.startswith("周敏的账户已删除")]
    assert s == ["周敏的账户已删除，以下相关设置已收回：\n· 他的管理员授权也已收回\n如还需要，请重新开一遍。"]


async def test_组织变动当场收回_同一套文案_新上级与老板收到汇总(world):
    db, sink, _ = world
    b = await _build(db)
    await org.save_settings(1, 1, {"superiors_can_grant": True})
    await t4._q("user:2", "discount_pct", 10)
    await t4._grant_q(CHEN, 3, "discount_pct", 8)
    sink.web.clear()
    # 李伟改挂孙磊名下 → 陈立下发给他的当场收回
    await org_api.org_person(org_api.PersonBody(person_id=b["pid"][3], manager_person_id=b["pid"][8]), user=dict(BOSS))
    li = [t for t in sink.web_to(3) if "已收回" in t]
    assert li == ["陈立开给你的额度「让价幅度 ≤ 8%」已收回（组织架构调整：调岗或换了上级）；如还需要，请找上级或老板重新开。"]
    want = ("组织架构有变动，以下开出去的权限 / 额度 / 代批已收回：\n"
            "· 陈立开给 李伟：额度「让价幅度 ≤ 8%」（组织架构调整：调岗或换了上级）\n如还需要，请重新开一遍。")
    assert [t for t in sink.web_to(8) if t.startswith("组织架构有变动")] == [want]   # 他此刻的上级孙磊
    assert [t for t in sink.web_to(1) if t.startswith("组织架构有变动")] == [want]   # 老板
    assert "grant_revoke_notified" in t4._events(db)


async def test_组织变动_授予人停用_代批人离开_临时口径_都用同一套文案且不重复发(world):
    db, sink, _ = world
    b = await _build(db)
    ids = await _grants_from_chen(db, b)
    sink.web.clear()
    # 代批人刘洋离开 → 委托人陈立收到「你交给刘洋的代批…已收回（他已离开）；如还需要，请重新指定代批人。」只一条
    await org_api.org_person(org_api.PersonBody(person_id=b["pid"][6], status="left"), user=dict(BOSS))
    chen = [t for t in sink.web_to(2) if f"D-{ids['d1']}" in t]
    assert chen == [f"你交给刘洋的代批（D-{ids['d1']}）已收回（他已离开）；如还需要，请重新指定代批人。"]
    assert db.delegs[ids["d1"]]["revoke_reason"] == "left"
    assert not [t for t in sink.web_to(6) if "已收回" in t]                           # 离开的人自己不发
    # 陈立账号停用 → 李伟 / 王芳收到（他的账户已停用），老板汇总
    sink.web.clear()
    db.users[2]["status"] = "disabled"
    rbac._DISABLED.add("web:2")
    await ac.after_org_change(1)
    li = [t for t in sink.web_to(3) if t.startswith("陈立开给你的")]
    assert len(li) == 1 and "（他的账户已停用）" in li[0]
    assert "临时口径（让价幅度 ≤ 9%" in li[0] and "如还需要，请找上级或老板重新开" in li[0]
    boss = [t for t in sink.web_to(1) if t.startswith("组织架构有变动")]
    assert len(boss) == 1 and "· 陈立开给 李伟：" in boss[0] and "（陈立的账户已停用）" in boss[0]
    assert "· 陈立给 李伟 关掉的「联网查询」已恢复为角色默认（陈立的账户已停用）" in boss[0]
    sun = [t for t in sink.web_to(8) if f"D-{ids['d2']}" in t]
    assert sun == [f"你交给陈立的代批（D-{ids['d2']}）已收回（他的账户已停用）；如还需要，请重新指定代批人。"]
    # 再核一遍：已经收回的不会再发
    sink.web.clear()
    await ac.after_org_change(1)
    assert not [t for _u, t in sink.web if "已收回" in t]


def test_文案_纯函数_收回与恢复分开_原因按人称():
    names = {1: "老王", 2: "陈立", 3: "李伟", 6: "刘洋"}

    def nm(u: Any) -> str:
        return names.get(int(u), "同事")
    items = [gn.quota_item("user:3", "deal_amount", 50000, 2, "deleted"),
             gn.cap_item("user:3", "quote", True, 2, "deleted"),
             gn.cap_item("user:3", "web", False, 2, "deleted"),
             *gn.delegation_items({"delegation_id": 5, "delegator_uid": 6, "delegate_uid": 2}, "", "deleted")]
    items = [x for x in items if x]
    assert gn.target_text([x for x in items if x["target"] == 3], nm) == (
        "陈立开给你的额度「单笔成交金额 ≤ ¥50,000」、能力「报价与产品资料」已收回（他的账户已删除）；如还需要，请找上级或老板重新开。")
    assert gn.target_text([x for x in items if x["target"] == 6], nm) == (
        "你交给陈立的代批（D-5）已收回（他的账户已删除）；如还需要，请重新指定代批人。")
    s = gn.summary_text(items, nm, cause="deleted", subject="陈立")
    assert s.splitlines()[0] == "陈立的账户已删除，他开给 李伟 的以下权限 / 额度 / 代批已收回："
    assert s.endswith("如还需要，请重新开一遍。")
    # 原因按人称：给本人「他…」，汇总里写出是谁
    m = gn.quota_item("user:3", "discount_pct", 8, 2, "moved")
    assert "（组织架构调整：调岗或换了上级）" in gn.target_text([m], nm)
    d = gn.quota_item("user:3", "discount_pct", 8, 2, "disabled")
    assert "（他的账户已停用）" in gn.target_text([d], nm)
    assert "（陈立的账户已停用）" in gn.summary_text([d], nm, cause="org_change")


def test_通知走现有出口_不调通讯录_收回路径都接上了():
    import inspect
    src = inspect.getsource(gn)
    assert "ac._notify_uid(" in src and "ac._dm(" in src and "ac._scrub(" in src
    for bad in ("contact/v3", "user/get", "department/list", "topapi/v2/user", "httpx", "aiohttp", "requests.",
                "urllib.request"):
        assert bad not in src, bad
    fu = inspect.getsource(og.forget_user)
    assert "grant_notice.deletion_items(" in fu and 'cause="deleted"' in fu
    rc = inspect.getsource(og.reconcile)
    assert 'grant_notice.send(int(eid), notes, cause="org_change", snap=snap)' in rc
    assert "notify=False" in rc                                                       # 代批不再各发一条（统一由 grant_notice 发）
    from poc_pharma.shared import delegation
    assert "notify: bool = True" in inspect.getsource(delegation.revoke_where)        # 其它路径（一键收回 / 手动）照旧通知双方
