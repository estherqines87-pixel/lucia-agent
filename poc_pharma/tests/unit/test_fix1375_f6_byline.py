# ruff: noqa: N802
"""删账户后，经营提醒 / 催收 / 凭证草稿 / 导入记录里的经办人署名。

审计原文：这几处都是 `str(user.get("name") or user.get("account") or "")[:40]` 直接写进单据——账号删除后账号行已改成
「已删除成员」，单据里还显示他的真名；没填姓名的账号存进去的是登录账号本身（手机号 / 邮箱）。
现在：只存姓名快照 + 账号号（`shared/byline`），读出口按账号号现查——已去标识显示「已离开的同事」。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import biz_store, byline, insights
from poc_pharma.shared import insights_data as idata
from poc_pharma.shared import insights_dunning as dn
from poc_pharma.shared import voucher_draft as vd

PKG = Path(__file__).resolve().parents[2]
PHONE = "13800001111"
MAIL = "li.si@example.com"
NAMED = {"user_id": 5, "enterprise_id": 7, "role": "manager", "name": "李经理", "account": PHONE}
NO_NAME = {"user_id": 6, "enterprise_id": 7, "role": "manager", "name": "", "account": MAIL}


@pytest.fixture
def people(monkeypatch: pytest.MonkeyPatch) -> dict[int, tuple[str, bool]]:
    """账号表替身：uid → (现在的姓名, 是否已去标识)。测试里改它 = 模拟删账号 / 改名。"""
    table: dict[int, tuple[str, bool]] = {5: ("李经理", False), 6: ("", False)}

    async def _lookup(uids: set[int]) -> dict[int, tuple[str, bool]]:
        return {u: table[u] for u in uids if u in table}
    monkeypatch.setattr(byline, "_lookup", _lookup)
    return table


@pytest.fixture
def mem(monkeypatch: pytest.MonkeyPatch) -> Any:
    biz_store.use_memory()

    async def _bosses(eid: Any) -> list[int]:
        return []
    monkeypatch.setattr(insights, "_boss_uids", _bosses)
    monkeypatch.setattr(insights, "_audit", lambda event, **kw: None)
    yield
    biz_store.use_postgres()


def test_存的时候只取姓名_登录账号永不当署名() -> None:
    assert byline.name_of(NAMED) == "李经理" and byline.uid_of(NAMED) == 5
    assert byline.name_of(NO_NAME) == "" and byline.stamp(NO_NAME) == {"by": "", "by_uid": 6}
    assert byline.stamp(NAMED, "sent_by") == {"sent_by": "李经理", "sent_by_uid": 5}
    # 有人把手机号 / 邮箱填进了「姓名」：同样不存
    assert byline.name_of({"user_id": 8, "name": PHONE}) == "" and byline.name_of({"user_id": 8, "name": MAIL}) == ""
    assert byline.name_of(None) == "" and byline.uid_of({"user_id": "x"}) is None
    # 四个模块里那句「没有姓名就用登录账号」都不在了
    for rel in ("shared/insights.py", "shared/insights_dunning.py", "shared/voucher_draft.py", "shared/insights_data.py"):
        src = (PKG / rel).read_text(encoding="utf-8")
        assert 'user.get("name") or user.get("account")' not in src, rel
        assert "byline." in src, rel


async def test_读出口_在职显示现在的姓名_删了显示已离开的同事_账号号不出接口(people: dict[int, tuple[str, bool]]) -> None:
    v: dict[str, Any] = {"by": "李经理", "by_uid": 5, "sent_by": "", "sent_by_uid": 6, "log": [{"by": "李经理", "by_uid": 5}]}
    await byline.show(v)
    assert v == {"by": "李经理", "sent_by": "同事", "log": [{"by": "李经理"}]}      # 没填姓名 → 「同事」，不是登录账号
    people[5] = ("李总监", False)                                                   # 改了名：显示现在的
    v = {"by": "李经理", "by_uid": 5}
    await byline.show(v)
    assert v == {"by": "李总监"}
    people[5] = ("已删除成员", True)                                                # 账号删除（去标识）
    v = {"by": "李经理", "by_uid": 5, "sent_by": "李经理", "sent_by_uid": 5}
    await byline.show([v])
    assert v == {"by": byline.GONE, "sent_by": byline.GONE} and "李经理" not in json.dumps(v, ensure_ascii=False)
    del people[6]                                                                   # 账号行不在了：同样当离开
    v = {"by": "", "by_uid": 6}
    await byline.show(v)
    assert v == {"by": byline.GONE}


async def test_读出口_老数据没有账号号_像手机号邮箱的不显示(people: dict[int, tuple[str, bool]]) -> None:
    rows = [{"by": PHONE}, {"by": MAIL}, {"by": "王总"}, {"by": ""}, {"other": 1}]
    await byline.show(rows)
    assert rows == [{"by": "同事"}, {"by": "同事"}, {"by": "王总"}, {"by": ""}, {"other": 1}]


async def test_读出口_查不了库就用姓名快照_仍不会是账号(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _down(uids: set[int]) -> None:
        return None
    monkeypatch.setattr(byline, "_lookup", _down)
    v = [{"by": "李经理", "by_uid": 5}, {"by": "", "by_uid": 6}]
    await byline.show(v)
    assert v == [{"by": "李经理"}, {"by": "同事"}]


async def test_经营提醒阈值改动记录_没填姓名的不存账号_删号后显示已离开(mem: Any, people: dict[int, tuple[str, bool]]) -> None:
    await insights.set_cfg(7, NO_NAME, {"silent_factor": 3})
    await insights.set_cfg(7, NAMED, {"silent_factor": 2.5})
    docs = await biz_store.store().list(insights.CFG_KIND, 7, limit=5)
    raw = json.dumps([d.get("data") for d in docs], ensure_ascii=False)
    assert MAIL not in raw and PHONE not in raw                                     # 登录账号一个字都没进单据
    data = docs[0]["data"]
    assert data["by"] == "李经理" and data["by_uid"] == 5
    assert [(x["by"], x["by_uid"]) for x in data["log"]] == [("", 6), ("李经理", 5)]
    log = await insights.cfg_log(7)
    assert [x["by"] for x in log] == ["李经理", "同事"] and all("by_uid" not in x for x in log)
    people[5] = ("已删除成员", True)
    log = await insights.cfg_log(7)
    assert [x["by"] for x in log] == [byline.GONE, "同事"] and "李经理" not in json.dumps(log, ensure_ascii=False)


async def test_经营提醒关单署名也带账号号(mem: Any) -> None:
    aid = await biz_store.store().insert(insights.ALERT_KIND, 7, {"kind": "margin_drop", "title": "x"}, status=insights.OPEN, ref="a")
    await insights.set_alert_status(7, NO_NAME, aid, insights.DONE)
    d = (await biz_store.store().get(insights.ALERT_KIND, 7, aid))["data"]
    assert d["closed_by"] == "" and d["closed_by_uid"] == 6 and MAIL not in json.dumps(d, ensure_ascii=False)


async def test_催收稿与凭证草稿的视图_删号后显示已离开(people: dict[int, tuple[str, bool]]) -> None:
    people[5] = ("已删除成员", True)
    doc = {"id": 3, "ref": "c1", "status": "sent", "data": {"customer": "甲", "by": "李经理", "by_uid": 5,
                                                              "sent_by": "李经理", "sent_by_uid": 5, "edited_by": "李经理", "edited_by_uid": 5}}
    v = await dn.shown(dn.view(doc))
    assert v["by"] == byline.GONE and v["sent_by"] == byline.GONE
    assert not [k for k in v if k.endswith("_uid")] and "李经理" not in json.dumps(v, ensure_ascii=False)
    vdoc = {"id": 9, "ref": "inv:1", "status": "draft", "data": {"summary": "s", "by": "李经理", "by_uid": 5}}
    vv = await vd.shown([vd.view(vdoc)])
    assert vv[0]["by"] == byline.GONE and "by_uid" not in vv[0]
    # 系统自动起草 / 自动发送的（没有账号号）照原样
    auto = await dn.shown(dn.view({"id": 4, "ref": "c2", "status": "sent", "data": {"by": "Lucia（自动）", "sent_by": "Lucia（自动）"}}))
    assert auto["by"] == "Lucia（自动）" and auto["sent_by"] == "Lucia（自动）"


async def test_导入记录_删号后显示已离开(mem: Any, people: dict[int, tuple[str, bool]]) -> None:
    await biz_store.store().insert(idata.BATCH_KIND, 7, {"dataset": "sales", "filename": "a.csv", "rows": 3, **byline.stamp(NAMED), "at": "t"},
                                   status="active", ref="sales")
    await biz_store.store().insert(idata.BATCH_KIND, 7, {"dataset": "sales", "filename": "b.csv", "rows": 1, **byline.stamp(NO_NAME), "at": "t"},
                                   status="active", ref="sales")
    got = {b["filename"]: b for b in await idata.list_batches(7)}
    assert got["a.csv"]["by"] == "李经理" and got["b.csv"]["by"] == "同事" and "by_uid" not in got["a.csv"]
    people[5] = ("已删除成员", True)
    got = {b["filename"]: b for b in await idata.list_batches(7)}
    assert got["a.csv"]["by"] == byline.GONE


def test_写入点都带账号号_接口直出视图的两处过署名() -> None:
    dsrc = (PKG / "shared/insights_dunning.py").read_text(encoding="utf-8")
    assert dsrc.count('byline.stamp(user, "sent_by")') == 2 and 'byline.stamp(user, "edited_by")' in dsrc
    assert '"by": byline.name_of(user), "by_uid": user.get("user_id")' in dsrc
    vsrc = (PKG / "shared/voucher_draft.py").read_text(encoding="utf-8")
    assert vsrc.count("byline.stamp(user)") == 2 and 'byline.stamp(user, "edited_by")' in vsrc
    assert "**byline.stamp(user)," in (PKG / "shared/insights_data.py").read_text(encoding="utf-8")
    api = (PKG / "insights_api.py").read_text(encoding="utf-8")
    assert "await dn.shown(dn.view(" in api and "await vd.shown(vd.view(" in api
    assert "dn.view(await dn.get(_eid(user), did))," not in api.replace("await dn.shown(dn.view(await dn.get(_eid(user), did))),", "")


def test_界面显示的两种署名都有英文和马来语() -> None:
    import re
    fe = PKG.parent / "frontend" / "src"
    for name in ("i18n_en.ts", "i18n_ms.ts"):
        src = (fe / name).read_text(encoding="utf-8")
        for s in (byline.GONE, byline.NO_NAME):
            assert re.search(r'"' + re.escape(s) + r'"\s*:\s*"', src), (name, s)
    assert 'x.by ? td(String(x.by)) : t("未署名")' in (fe / "BizInsights.tsx").read_text(encoding="utf-8")
