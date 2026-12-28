# ruff: noqa: N802
"""整理潜在客户名单：出厂关 / 只老板 / 只留公司层面七个字段 / 个人信息一律去掉 / 同一家去重补空 /联网查走 web_lookup 护栏
（替身）+ 整理代号。"""
from __future__ import annotations

import pytest

from poc_pharma.shared import biz_store
from poc_pharma.shared import prospects as pr

BOSS = {"user_id": 1, "enterprise_id": 7, "role": "boss"}
MGR = {"user_id": 2, "enterprise_id": 7, "role": "manager"}

CSV = ("公司名称,行业,城市,规模,官网,联系人,手机,邮箱\n"
       "华康连锁有限公司,零售,吉隆坡,200人,huakang.com.my,张三,13812345678,zhang@huakang.com\n"
       "华康连锁,零售,吉隆坡,,,李四,13900001111,\n"
       "Maju Trading Sdn Bhd,批发,槟城,50,https://maju.my,,,\n"
       ",没公司名,,,,,,\n")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    biz_store.use_memory()
    monkeypatch.delenv("FF_PROSPECTS", raising=False)
    yield
    biz_store.use_postgres()


def test_出厂默认关() -> None:
    from poc_pharma.shared import runtime_flags
    assert "FF_PROSPECTS" in runtime_flags.TOGGLEABLE and runtime_flags.is_on("FF_PROSPECTS") is False


async def test_导入_个人信息整列丢掉_同一家去重补空() -> None:
    res = await pr.import_csv(BOSS, CSV, source="展会公开名录")
    assert res["added"] == 2 and res["merged"] == 0 and res["rows"] == 3
    items = await pr.list_for(BOSS)
    assert {x["company"] for x in items} == {"华康连锁有限公司", "Maju Trading Sdn Bhd"}
    flat = str(items)
    for pii in ("张三", "李四", "13812345678", "zhang@huakang.com", "13900001111"):
        assert pii not in flat
    assert set(items[0]) == {"id", "created_at", *pr.FIELDS}
    hk = next(x for x in items if x["company"].startswith("华康"))
    assert hk["website"] == "https://huakang.com.my" and hk["source"] == "展会公开名录"
    with pytest.raises(pr.ProspectError):
        await pr.import_csv(BOSS, "联系人,电话\n张三,138\n")    # 没有公司列 = 什么都不收


def test_文字里夹带的个人信息也去掉() -> None:
    r = pr.clean_row({"company": "大和贸易公司", "notes": "负责人电话 13812345678 邮箱 a@b.com 微信: abc_123 身份证 110101199001011234",
                      "website": "13812345678"})
    assert "13812345678" not in r["notes"] and "a@b.com" not in r["notes"] and "abc_123" not in r["notes"]
    assert "110101199001011234" not in r["notes"] and r["website"] == ""
    assert pr.company_key("华康连锁有限公司") == pr.company_key("华康连锁")


async def test_只老板() -> None:
    with pytest.raises(pr.ProspectError):
        await pr.import_csv(MGR, CSV)
    with pytest.raises(pr.ProspectError):
        await pr.list_for(MGR)


async def test_联网查公开信息_走web_lookup护栏_整理代号(monkeypatch) -> None:
    from poc_pharma.shared import biz_llm, web_lookup
    asked = {}

    async def _wl(question="", **_):
        asked["q"] = question
        return {"answer": "槟城的五金批发公司有：Maju Trading（官网 maju.my，联系人 Ali 0123456789）", "sources": ["https://x.example"]}
    monkeypatch.setattr(web_lookup, "web_lookup", _wl)
    seen = {}

    async def _structure(eid, system, material, *, purpose, max_tokens=2500, tag="material"):
        seen.update(purpose=purpose)
        return {"companies": [{"company": "Maju Trading", "region": "槟城", "website": "maju.my", "contact": "Ali 0123456789"}]}
    monkeypatch.setattr(biz_llm, "structure", _structure)
    res = await pr.search_public(BOSS, industry="五金批发", region="槟城")
    assert res["added"] == 1 and seen["purpose"] == "prospects" and "不要任何个人姓名或联系方式" in asked["q"]
    item = (await pr.list_for(BOSS))[0]
    assert "contact" not in item and "0123456789" not in str(item) and item["industry"] == "五金批发"
    with pytest.raises(pr.ProspectError):
        await pr.search_public(BOSS)

    async def _err(question="", **_):
        return {"error": "老板已关闭联网查询，这类实时信息暂时查不了。"}
    monkeypatch.setattr(web_lookup, "web_lookup", _err)
    with pytest.raises(pr.ProspectError, match="关闭联网查询"):
        await pr.search_public(BOSS, region="槟城")


async def test_接口_开关关着只回空() -> None:
    from fastapi import HTTPException

    from poc_pharma import prospects_api as api
    r = await api.list_prospects(user=BOSS)
    assert r["enabled"] is False and r["items"] == []
    with pytest.raises(HTTPException) as e:
        await api.import_prospects(api.ProspectImportBody(text=CSV), user=BOSS)
    assert e.value.status_code == 403
