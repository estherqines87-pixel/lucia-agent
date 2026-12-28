# ruff: noqa: N802
"""说一句话生成小应用：只有数据描述（没有代码 / 没有导出成独立应用）/ 字段与审批人是固定枚举 /逐级审批 / 谁能填谁能看 /
文本值过价格红线 / 对话一句话建走确认卡。"""
from __future__ import annotations

import pytest

from poc_pharma.shared import biz_store
from poc_pharma.shared import mini_apps as ma

BOSS = {"user_id": 1, "enterprise_id": 7, "role": "boss", "name": "王总"}
MGR = {"user_id": 2, "enterprise_id": 7, "role": "manager", "name": "陈经理"}
LI = {"user_id": 5, "enterprise_id": 7, "role": "sales", "name": "小李"}
OPS = {"user_id": 6, "enterprise_id": 7, "role": "ops", "name": "小王"}
MEMBERS = [{"user_id": 1, "role": "boss", "status": "active"}, {"user_id": 2, "role": "manager", "status": "active"},
           {"user_id": 5, "role": "sales", "status": "active"}, {"user_id": 6, "role": "ops", "status": "active"}]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    biz_store.use_memory()
    sent: list[tuple] = []

    async def _notify(text, from_agent="team", eid=None, **kw):
        sent.append((text, kw.get("to_uid")))
        return True
    import poc_pharma.shared.secretary_outbox as so
    monkeypatch.setattr(so, "notify_secretary", _notify)
    from poc_pharma.shared import webauth

    async def _members(eid):
        return list(MEMBERS)
    monkeypatch.setattr(webauth, "list_enterprise_members", _members)
    monkeypatch.delenv("FF_MINI_APPS", raising=False)
    yield sent
    biz_store.use_postgres()


def test_规范化_只认固定枚举_没有代码字段() -> None:
    spec = ma.normalize({"name": "门店巡检表", "kind": "checklist", "fields": [
        {"label": "灯光", "type": "check"}, {"label": "备注", "type": "javascript", "script": "alert(1)"},
        {"label": "", "type": "text"}], "steps": [{"approver": "老板"}], "onload": "rm -rf /"})
    assert [f["type"] for f in spec["fields"]] == ["check", "text"] and spec["steps"] == []
    assert set(spec) == {"name", "kind", "desc", "fields", "steps", "roles"}
    assert all(set(f) <= {"key", "label", "type", "required", "options"} for f in spec["fields"])
    with pytest.raises(ma.MiniAppError):
        ma.normalize({"name": "请假", "kind": "approval", "fields": [{"label": "天数", "type": "number"}]})
    with pytest.raises(ma.MiniAppError):
        ma.normalize({"name": "x", "kind": "form", "fields": [{"label": "类型", "type": "select"}]})
    with pytest.raises(ma.MiniAppError):
        ma.normalize({"name": "x", "kind": "exe", "fields": [{"label": "a"}]})


def test_接口没有导出成独立应用的路径() -> None:
    from poc_pharma import mini_apps_api
    paths = {r.path for r in mini_apps_api.router.routes}
    assert not any(k in p for p in paths for k in ("export", "download", "bundle", "html", "zip", "code"))


async def test_请假审批_经理再老板_逐级通知_驳回告诉提交人(_env) -> None:
    app = await ma.create(MGR, {"name": "请假审批", "kind": "approval", "fields": [
        {"label": "天数", "type": "number", "required": True}, {"label": "原因", "type": "textarea"},
        {"label": "类型", "type": "select", "options": "年假/病假"}], "steps": ["经理", "老板"], "roles": ["sales"]})
    with pytest.raises(ma.MiniAppError):
        await ma.submit(OPS, app["id"], {"f1": 2})                    # 运营不在可填范围
    with pytest.raises(ma.MiniAppError):
        await ma.submit(LI, app["id"], {"f2": "家里有事"})            # 必填没填
    with pytest.raises(ma.MiniAppError):
        await ma.submit(LI, app["id"], {"f1": 2, "f3": "事假"})       # 选项外的值
    r = await ma.submit(LI, app["id"], {"f1": 2, "f2": "家里有事", "f3": "年假"})
    assert r["status"] == "pending" and any(uid == 2 for _t, uid in _env)
    with pytest.raises(ma.MiniAppError):
        await ma.decide(OPS, r["id"], "approve")
    assert (await ma.decide(MGR, r["id"], "approve"))["status"] == "pending"
    assert [x["id"] for x in await ma.inbox(BOSS)] == [r["id"]] and await ma.inbox(MGR) == []
    assert (await ma.decide(BOSS, r["id"], "approve"))["status"] == "approved"
    assert any(uid == 5 and "已审批通过" in t for t, uid in _env)
    r2 = await ma.submit(LI, app["id"], {"f1": 1})
    assert (await ma.decide(MGR, r2["id"], "reject", "人手不够"))["status"] == "rejected"
    assert any(uid == 5 and "被驳回：人手不够" in t for t, uid in _env)
    with pytest.raises(ma.MiniAppError):
        await ma.decide(BOSS, r2["id"], "approve")                     # 处理完的不能再批
    assert len(await ma.records(LI, app["id"])) == 2 and len(await ma.records(OPS, app["id"])) == 0


async def test_巡检表直接完成_价格红线_文本值里受管制品价格被抹(monkeypatch) -> None:
    from poc_pharma.shared import kb_tool

    async def _rx():
        return {"某处方药"}
    monkeypatch.setattr(kb_tool, "_rx_product_names", _rx)
    app = await ma.create(BOSS, {"name": "门店巡检", "kind": "checklist", "fields": [
        {"label": "货架", "type": "check"}, {"label": "备注", "type": "text"}]})
    r = await ma.submit(LI, app["id"], {"f1": {"state": "bad", "note": "某处方药标价 38 元"}, "f2": "某处方药 ¥38"})
    assert r["status"] == "done"
    rec = (await ma.records(BOSS, app["id"]))[0]
    assert "38" not in rec["values"]["f1"]["note"] and "38" not in rec["values"]["f2"]
    with pytest.raises(ma.MiniAppError):
        await ma.submit(LI, app["id"], {"f1": {"state": "maybe"}})


async def test_只老板经理能建_员工看得到能填的(monkeypatch) -> None:
    with pytest.raises(ma.MiniAppError):
        await ma.create(LI, {"name": "x", "fields": [{"label": "a"}]})
    a = await ma.create(BOSS, {"name": "报名表", "fields": [{"label": "姓名", "required": True}], "roles": ["ops"]})
    assert await ma.list_for(LI) == [] and [x["id"] for x in await ma.list_for(OPS)] == [a["id"]]
    await ma.set_status(BOSS, a["id"], "disabled")
    assert await ma.list_for(OPS) == []


async def test_一句话草稿_模型只出描述_规范化后给预览(monkeypatch) -> None:
    from poc_pharma.shared import biz_llm
    seen = {}

    async def _structure(eid, system, material, *, purpose, max_tokens=2500, tag="material"):
        seen.update(purpose=purpose)
        return {"name": "活动报名表", "kind": "form", "fields": [{"label": "姓名", "type": "text"},
                                                             {"label": "人数", "type": "number"},
                                                             {"label": "代码", "type": "python"}], "script": "x"}
    monkeypatch.setattr(biz_llm, "structure", _structure)
    d = await ma.draft_from_sentence(MGR, "做一个活动报名表，填姓名和人数")
    assert seen["purpose"] == "mini_app" and [f["type"] for f in d["fields"]] == ["text", "number", "text"]
    assert "script" not in d and await biz_store.store().list(ma.KIND, 7) == []    # 只给预览，不保存

    async def _none(*a, **k):
        return None
    monkeypatch.setattr(biz_llm, "structure", _none)
    with pytest.raises(ma.MiniAppError):
        await ma.draft_from_sentence(MGR, "随便")


async def test_对话一句话建_确认卡_老板经理才行() -> None:
    from poc_pharma import sys_actions_api as sa
    from poc_pharma.shared import biz_actions
    res = await biz_actions.propose(MGR, "create_mini_app", {
        "app_name": "门店巡检表", "app_kind": "checklist", "app_fields": ["灯光:检查项（正常 / 异常）", "卫生:检查项（正常 / 异常）",
                                                                        "备注:多行文字"]})
    card = res["card"]
    assert card["title"] == "新建小应用「门店巡检表」" and any("不能导出" in ln for ln in card["lines"])
    assert sa.SPECS["create_mini_app"].roles == sa.BIZ
    out = await sa._execute(MGR, "create_mini_app", card["params"])
    assert [f["type"] for f in out["app"]["fields"]] == ["check", "check", "textarea"]
    bad = await biz_actions.propose(MGR, "create_mini_app", {"app_name": "请假", "app_kind": "approval",
                                                              "app_fields": ["天数:数字"]})
    assert "至少要有一步审批" in bad["error"]
