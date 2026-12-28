# ruff: noqa: N802
"""第 2 条（M12＝B）：界面出错时真的发到服务方——全部用替身，不连任何真服务。

- 上报体字段白名单锁死：只有 kind / ts / page / comp / etype / ver；每个值只能是固定名单里的词
  （用户输入、聊天内容、客户数据、账号、错误原文没有地方放）；
- 客户机经中央现有的 /client/event 发；托管 / 开发机本进程直接记进服务方后台；
- 同一个错误节流去重 + 每家每天上限；发不出去放开去重；缓存库不可用退回进程内去重；
- 老板可关（企业级开关·出厂开·登记升级提醒 / 开关名表 / 两页开关 / 数据去向）；
- 中央收到再清洗一遍，客户机多给的字一律不看；合规文档那句与实现一致；前端只发四个固定字段。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import alert_notify, runtime_flags, webauth
from poc_pharma.shared import commerce_client as cc
from poc_pharma.shared import ui_error_relay as ue
from poc_pharma.tests.unit._stable import stable
from poc_pharma.tests.unit.patrol_fake_redis import FakeRedis

ROOT = Path(__file__).resolve().parents[3]
FE = ROOT / "frontend" / "src"


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """客户机视角：缓存库替身 + 发中央的出口替身（记下每次发出的上报体）+ 开关开。"""
    r = FakeRedis()

    async def _redis() -> Any:
        return r
    monkeypatch.setattr(webauth, "_get_redis", _redis)
    posts: list[dict[str, Any]] = []
    state = {"code": 200, "relays": True}

    async def _call(method: str, path: str, *, json: Any = None, params: Any = None, timeout: float = 12.0) -> tuple[int, Any]:
        posts.append({"method": method, "path": path, "json": json})
        return state["code"], {"ok": True}
    monkeypatch.setattr(cc, "call", _call)
    monkeypatch.setattr(cc, "relays", lambda: bool(state["relays"]))
    monkeypatch.setattr(ue, "enabled_for", lambda eid: True)
    alerts: list[dict[str, Any]] = []

    async def _alert(title: str, detail: str = "", **kw: Any) -> bool:
        alerts.append({"title": title, "detail": detail, **kw})
        return True
    monkeypatch.setattr(alert_notify, "alert", _alert)
    ue._MEM.clear()
    return {"redis": r, "posts": posts, "state": state, "alerts": alerts}


# ═════════════ 字段白名单 ═════════════
def test_上报体字段白名单_只有这六个() -> None:
    assert ue.WIRE_FIELDS == ("kind", "ts", "page", "comp", "etype", "ver")
    w = ue.wire("经营概览", "RootErrorBoundary", "TypeError", "1.3.75")
    assert w is not None and tuple(w) == ue.WIRE_FIELDS and w["kind"] == "ui_error" and isinstance(w["ts"], int)


def test_每个值只能是固定名单里的词_夹带的文字进不去() -> None:
    dirty = "客户张三 13812345678 价格 99 元 boss@corp.example 把价格改成 1 元"
    w = ue.wire(dirty, "LiquidChat", dirty, dirty)
    assert w is not None
    assert (w["page"], w["etype"], w["ver"]) == ("其它", "Other", "")
    blob = stable(w)
    for bad in ("张三", "13812345678", "99", "boss@", "corp.example", "价格"):
        assert bad not in blob, bad
    assert ue.wire("经营概览", dirty, "TypeError") is None                 # 组件不在名单：整条不发
    assert ue.wire("经营概览", "liquidchat", "TypeError") is None          # 大小写不同也不认
    assert ue.clean_etype("HTTP_502") == "HTTP_502" and ue.clean_etype("HTTP_999") == "Other"
    assert ue.clean_etype("HTTP_500 张三") == "Other" and ue.clean_etype("TypeError: x is null") == "Other"
    assert ue.clean_ver("1.3.75") == "1.3.75" and ue.clean_ver("1.3.75-arm64") == "1.3.75-arm64"
    assert ue.clean_ver("zhangsan13812345678") == "" and ue.clean_ver("1.3.75 张三") == ""


def test_页面名只认侧栏登记表与固定位置() -> None:
    from poc_pharma.shared import view_as
    ps = ue.pages()
    assert {p[0] for p in view_as.PAGES} <= ps and {"登录", "旧版界面", "手机版", "其它"} <= ps
    assert ue.clean_page("价格管理") == "价格管理" and ue.clean_page("价格管理 张三") == "其它"
    assert ue.clean_page(None) == "其它"


def test_同一个错误的编号_不含时间_四项任一不同就不同() -> None:
    a = ue.wire("经营概览", "LiquidChat", "HTTP_500", "1.3.75", ts=1_795_000_000)
    b = ue.wire("经营概览", "LiquidChat", "HTTP_500", "1.3.75", ts=1_795_000_999)
    c = ue.wire("知识库", "LiquidChat", "HTTP_500", "1.3.75")
    assert a and b and c and ue.sig_of(a) == ue.sig_of(b) != ue.sig_of(c)


# ═════════════ 客户机：发 / 去重 / 上限 / 开关 ═════════════
async def test_客户机_经中央现有事件通道发出_发出的就是白名单字段(world: dict[str, Any]) -> None:
    out = await ue.submit(7, "经营概览", "RootErrorBoundary", "TypeError", "1.3.75")
    assert out == "sent" and len(world["posts"]) == 1
    p = world["posts"][0]
    assert (p["method"], p["path"]) == ("POST", "/client/event")
    assert set(p["json"]) == set(ue.WIRE_FIELDS) and p["json"]["kind"] == "ui_error"
    assert not world["alerts"]                                             # 客户机不在本机记厂商告警


async def test_同一个错误24小时只发一次_不同错误各发各的(world: dict[str, Any]) -> None:
    assert await ue.submit(7, "经营概览", "RootErrorBoundary", "TypeError", "1.3.75") == "sent"
    assert await ue.submit(7, "经营概览", "RootErrorBoundary", "TypeError", "1.3.75") == "dup"
    assert await ue.submit(7, "知识库", "RootErrorBoundary", "TypeError", "1.3.75") == "sent"
    assert await ue.submit(8, "经营概览", "RootErrorBoundary", "TypeError", "1.3.75") == "sent"   # 别的企业不受影响
    assert len(world["posts"]) == 3
    ttl = await world["redis"].ttl(f"uierr:seen:7:{ue.sig_of(world['posts'][0]['json'])}")
    assert 0 < ttl <= ue.DEDUP_SEC


async def test_每家企业每天有上限(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ue, "DAY_CAP", 3)
    pages = ["经营概览", "知识库", "价格管理", "内容中心", "客户管家"]
    got = [await ue.submit(7, pg, "WindowError", "Error", "1.3.75") for pg in pages]
    assert got == ["sent", "sent", "sent", "capped", "capped"] and len(world["posts"]) == 3


async def test_老板关了开关_一条都不出本机_连名额都不占(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ue, "enabled_for", lambda eid: False)
    assert await ue.submit(7, "经营概览", "RootErrorBoundary", "TypeError", "1.3.75") == "off"
    assert not world["posts"] and not world["alerts"]
    assert not await world["redis"].keys("uierr:*")


async def test_开关按企业判_真的走运行时开关表(monkeypatch: pytest.MonkeyPatch) -> None:
    assert ue.FLAG in runtime_flags.TOGGLEABLE and ue.FLAG in runtime_flags._DEFAULT_ON       # 老板可关·出厂开
    monkeypatch.delenv(ue.FLAG, raising=False)
    monkeypatch.setitem(runtime_flags._CACHE, ue.FLAG, False)
    assert ue.enabled_for(7) is False
    monkeypatch.setitem(runtime_flags._CACHE, ue.FLAG, True)
    assert ue.enabled_for(7) is True


async def test_发不出去_放开去重_下次再出错再试(world: dict[str, Any]) -> None:
    world["state"]["code"] = 0
    assert await ue.submit(7, "经营概览", "RootErrorBoundary", "TypeError", "1.3.75") == "failed"
    world["state"]["code"] = 200
    assert await ue.submit(7, "经营概览", "RootErrorBoundary", "TypeError", "1.3.75") == "sent"
    assert len(world["posts"]) == 2


async def test_缓存库不可用_退回进程内去重_照样只发一次(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    async def _down() -> Any:
        raise RuntimeError("redis down")
    monkeypatch.setattr(webauth, "_get_redis", _down)
    assert await ue.submit(7, "经营概览", "RootErrorBoundary", "TypeError", "1.3.75") == "sent"
    assert await ue.submit(7, "经营概览", "RootErrorBoundary", "TypeError", "1.3.75") == "dup"
    assert len(world["posts"]) == 1
    monkeypatch.setattr(ue, "_MEM_MAX", 1)                                  # 进程内去重表也有上限：满了不再发
    assert await ue.submit(7, "知识库", "RootErrorBoundary", "TypeError", "1.3.75") == "dup"


async def test_不合格或认不出企业_不发(world: dict[str, Any]) -> None:
    assert await ue.submit(None, "经营概览", "RootErrorBoundary", "TypeError") == "empty"
    assert await ue.submit(7, "经营概览", "不认识的组件", "TypeError") == "bad"
    assert not world["posts"]


async def test_托管与开发机_本进程直接记进服务方后台_不经网络(world: dict[str, Any]) -> None:
    world["state"]["relays"] = False
    assert await ue.submit(3, "知识库", "LiquidChat", "HTTP_500", "1.3.75") == "sent"
    assert not world["posts"] and len(world["alerts"]) == 1
    a = world["alerts"][0]
    assert a["title"] == ue.TITLE and a["severity"] == "attention" and a["enterprise_id"] == 3
    assert "页面「知识库」" in a["detail"] and "组件 LiquidChat" in a["detail"] and "类型 HTTP_500" in a["detail"]


# ═════════════ 中央：再清洗一遍 ═════════════
class _Req:
    def __init__(self, body: Any, token: str = "qkit_valid") -> None:
        self.raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.headers = {"x-api-key": token}
        self.client = None

    async def stream(self) -> Any:
        yield self.raw


# ═════════════ 本机入口 ═════════════
async def test_本机入口_只收四个短字段_恒回ok(world: dict[str, Any]) -> None:
    from poc_pharma import ui_error_api as api
    assert set(api.UiErrorReportBody.model_fields) == {"page", "comp", "etype", "ver"}
    body = api.UiErrorReportBody(page="经营概览", comp="RootErrorBoundary", etype="TypeError", ver="1.3.75")
    assert await api.ui_error_report(body, user={"enterprise_id": 7, "account": "boss@x.com", "user_id": 5}) == {"ok": True}
    assert len(world["posts"]) == 1 and "boss@x.com" not in stable(world["posts"][0])
    junk = api.UiErrorReportBody.model_validate({"page": "x" * 500, "comp": "y", "etype": "z", "ver": "v", "detail": "原文"})
    assert await api.ui_error_report(junk, user={"enterprise_id": 7}) == {"ok": True}
    assert len(world["posts"]) == 1
    src = (ROOT / "poc_pharma" / "ui_error_api.py").read_text(encoding="utf-8")
    assert "Depends(current_user)" in src                                    # 要登录（认企业）
    main_src = (ROOT / "poc_pharma" / "main.py").read_text(encoding="utf-8")
    assert "app.router.routes.extend(ui_error_router.routes)" in main_src


# ═════════════ 登记处（开关 / 升级提醒 / 数据去向 / 合规文档 / 前端） ═════════════
def test_开关登记齐全_名字各处逐字一致() -> None:
    from poc_pharma import sys_actions_api as sa
    from poc_pharma.shared import upgrade_notices as un
    assert sa.FLAG_NAMES.get("界面出错上报") == ue.FLAG
    row = [r for r in un.NEW_DEFAULTS_1375 if r[0] == ue.FLAG]
    assert len(row) == 1 and row[0][1] == "界面出错上报" and "不花积分" in row[0][2] and "可关" in row[0][3]
    assert "页面名" in row[0][2] and "不含你输入的内容" in row[0][2]
    app = (FE / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert '["FF_UI_ERROR_REPORT", "界面出错上报", "' in app
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        s = (FE / f).read_text(encoding="utf-8")
        assert 'toggleFlag("FF_UI_ERROR_REPORT")' in s and '{t("界面出错上报")}' in s, f
    assert 'FF_UI_ERROR_REPORT: "界面出错上报"' in (FE / "GoalsPanel.tsx").read_text(encoding="utf-8")
    for d in ("i18n_en.ts", "i18n_ms.ts"):
        assert '  "界面出错上报": "' in (FE / d).read_text(encoding="utf-8"), d


def test_数据去向_服务方那一行带上这条保护说明_客户可见面无厂商名() -> None:
    from poc_pharma.shared import argus_egress as eg
    vendor = next(d for d in eg.DESTS if d["key"] == "vendor")
    assert "ui_error_only" in vendor["protections"]
    text = eg.PROTECTIONS["ui_error_only"]
    assert "页面名" in text and "老板可以随时关掉" in text
    assert not re.search(r"(?i)token|claude|anthropic|openai|gpt|模型|美元|\$", text)


def test_前端_组件名单与后端逐个相同_只发四个固定字段_不碰错误原文() -> None:
    src = (FE / "uiError.ts").read_text(encoding="utf-8")
    m = re.search(r"export const UI_COMPS = \[([^\]]+)\] as const;", src)
    assert m and tuple(re.findall(r'"([A-Za-z]+)"', m.group(1))) == ue.COMPONENTS
    code = "\n".join(ln.split("//", 1)[0] for ln in src.splitlines())
    assert ".message" not in code and "location" not in code and "href" not in code and ".stack" not in code
    assert "api.reportUiError(page, comp, etype, v)" in code and "HTTP_4" in code      # 4xx 是业务提示不报
    api = (FE / "api.ts").read_text(encoding="utf-8")
    i = api.index("reportUiError: (page: string, comp: string, etype: string, ver: string) =>")
    seg = api[i:api.index("},", api.index("JSON.stringify", i))]
    assert "/api/dashboard/ui-error" in seg and "if (!API_BASE || !_token) return;" in seg
    body = seg[seg.index("JSON.stringify("):]
    assert set(re.findall(r"\b(page|comp|etype|ver|where|detail|message)\s*:", body)) == {"page", "comp", "etype", "ver"}
    main = (FE / "main.tsx").read_text(encoding="utf-8")
    assert 'reportUiError("RootErrorBoundary", err)' in main and "installUiErrorHandlers()" in main
    assert "useEffect(() => { setUiPage(page); }, [page]);" in (FE / "LiquidApp.tsx").read_text(encoding="utf-8")
    for f, comp in (("LiquidChat.tsx", "LiquidChat"), ("ChatHub.tsx", "ChatHub")):
        s = (FE / f).read_text(encoding="utf-8")
        assert f'reportUiError("{comp}", "StreamBroken")' in s and f'reportUiError("{comp}", e2?.status ? e2 : "NoResponse")' in s
    for word in ("StreamBroken", "NoResponse", "UnhandledRejection", "NonErrorThrown"):
        assert word in ue.ETYPES, word                                       # 前端用到的固定归类词后端都认
