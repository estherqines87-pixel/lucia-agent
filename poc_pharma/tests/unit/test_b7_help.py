"""帮助中心：内置三语常见问题（积分口径·不出模型名）/ 服务方文章顶替同编号 / 搜索 / 没有这门语言回落英文 /连不上服务方只
显示内置 / 文章校验（编号·语言·https 视频·长度）/ 投票只计数 / 迁移中央专用。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from poc_pharma import support_api
from poc_pharma.shared import help_builtin

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"


def test_内置文章三语齐全_积分口径_没有模型名与外链() -> None:
    bad = ("token", "Claude", "Anthropic", "Opus", "GPT", "美元", "$", "http://", "https://", "<", "订阅", "月费套餐")
    for slug, a in help_builtin.ARTICLES.items():
        for lg in help_builtin.LANGS:
            title, body = a[lg]
            assert title and body, (slug, lg)
            for b in bad:
                assert b not in title and b not in body, (slug, lg, b)
        assert a["category"] in help_builtin.CATEGORIES
    assert len(help_builtin.ARTICLES) >= 10
    assert {x["lang"] for x in help_builtin.articles("ja")} == {"en"}            # 没有这门语言回落英文


def test_内置文章引用的界面名字真实存在() -> None:
    app = (ROOT / "frontend" / "src" / "LiquidApp.tsx").read_text(encoding="utf-8")
    for name in ("我的积分", "成本与用量", "知识库", "员工与权限", "系统上线", "AI 同事月报", "帮助与工单", "凭邀请码加入", "忘记"):
        assert f'"{name}"' in app, name
    rc = (ROOT / "frontend" / "src" / "Recharge.tsx").read_text(encoding="utf-8")
    assert 't("充值记录")' in rc and 't("联系服务方充值")' in rc


def test_合并与搜索() -> None:
    b = help_builtin.articles("zh")
    central = [{"id": "c:9", "slug": "top-up", "title": "充值新说明", "body": "现在支持更多方式", "sort": 1, "source": "central"},
               {"id": "c:10", "slug": "new-one", "title": "导出报表", "body": "在经营概览导出", "sort": 500, "source": "central"}]
    m = support_api.merge_articles(b, central)
    assert m[0]["id"] == "c:9" and sum(1 for a in m if a["slug"] == "top-up") == 1
    assert m[-1]["slug"] == "new-one"
    hits = support_api.search(m, "发票")
    assert hits and hits[0]["slug"] == "invoice"
    assert support_api.search(m, "") == m
    assert support_api.search(m, "完全不存在的词xyz") == []


async def test_客户侧列表_连不上服务方只显示内置(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import commerce_client as cc

    async def down(*a: Any, **k: Any) -> tuple[int, Any]:
        return 0, None
    monkeypatch.setattr(cc, "relays", lambda: True)
    monkeypatch.setattr(cc, "call", down)
    monkeypatch.setattr(support_api, "enabled_for", lambda eid: True)
    r = await support_api.help_list("en", "", {"enterprise_id": 1, "role": "sales"})
    assert r["source"] == "builtin" and len(r["articles"]) == len(help_builtin.ARTICLES)
    assert all("body" not in a for a in r["articles"])

    async def up(method: str, path: str, **k: Any) -> tuple[int, Any]:
        return 200, {"articles": [{"id": "c:3", "slug": "top-up", "title": "Top-up (new)", "body": "b", "sort": 1}]}
    monkeypatch.setattr(cc, "call", up)
    r = await support_api.help_list("en", "", {"enterprise_id": 1, "role": "sales"})
    assert r["source"] == "all" and r["articles"][0]["id"] == "c:3"


async def test_客户侧详情与投票(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from poc_pharma.shared import commerce_client as cc
    a = await support_api.help_get("b:invoice", "ms", {"enterprise_id": 1})
    assert a["lang"] == "ms" and "invois" in a["body"].lower()
    with pytest.raises(HTTPException):
        await support_api.help_get("b:nope", "zh", {"enterprise_id": 1})
    with pytest.raises(HTTPException):
        await support_api.help_get("../etc", "zh", {"enterprise_id": 1})
    sent: list = []

    async def fake(method: str, path: str, **k: Any) -> tuple[int, Any]:
        sent.append((path, k.get("json")))
        return 200, {"ok": True}
    monkeypatch.setattr(cc, "relays", lambda: True)
    monkeypatch.setattr(cc, "call", fake)
    assert (await support_api.help_vote("c:7", support_api.HelpVoteBody(useful=False), {}))["ok"]
    assert sent == [("/commerce/help/7/vote", {"useful": False})]                 # 只有有没有帮助·不带是谁
    assert (await support_api.help_vote("b:invoice", support_api.HelpVoteBody(useful=True), {}))["ok"]
    assert len(sent) == 1


def test_帮助中心前端只开https视频_正文不渲染HTML() -> None:
    src = (ROOT / "frontend" / "src" / "HelpCenter.tsx").read_text(encoding="utf-8")
    assert "dangerouslySetInnerHTML" not in src and "if (!/^https:\\/\\//.test(url)) return;" in src
