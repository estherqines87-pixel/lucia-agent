"""联网搜索按地区+「市场有什么变化」也上网查（a）+ 深研搜索次数 3→6（c）。"""
from __future__ import annotations

import pathlib
from types import SimpleNamespace

import pytest

from poc_pharma.shared import market_region as mr

ROOT = pathlib.Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("text,code", [
    ("帮我调研一下马来西亚保健品市场", "MY"), ("全球保健品市场规模", "GLOBAL"), ("中国和马来西亚对比", "GLOBAL"),
    ("Malaysia supplement market", "MY"), ("美国连锁药店", "US"), ("县域连锁零售市场", None), ("国内连锁药店", None),
])
def test_话里明说的范围(text, code):
    assert mr.detect_explicit(text) == code


@pytest.mark.parametrize("text,code", [("县域连锁零售市场", "CN"), ("berapa harga hari ini", "MY"),
                                       ("retail market trends", "GLOBAL")])
def test_没明说就按语言(text, code):
    assert mr.from_language(text) == code


async def test_顺序_明说优先于公司设置_公司设置优先于语言(monkeypatch):
    async def _ent(eid):
        return "MY"
    monkeypatch.setattr(mr, "enterprise_region", _ent)
    assert await mr.resolve("县域连锁零售市场") == "MY"            # 中文提问但公司在马来西亚
    assert await mr.resolve("全球连锁零售市场") == "GLOBAL"
    assert await mr.resolve("中国连锁零售市场") == "CN"

    async def _none(eid):
        return None
    monkeypatch.setattr(mr, "enterprise_region", _none)
    assert await mr.resolve("县域连锁零售市场") == "CN"


def test_搜索工具参数与说明():
    assert mr.user_location("CN") == {"type": "approximate", "country": "CN"}
    assert mr.user_location("GLOBAL") is None
    t = mr.tool_with_location({"type": "web_search_x", "name": "web_search"}, "CN")
    assert t["user_location"]["country"] == "CN"
    assert "user_location" not in mr.tool_with_location({"name": "web_search"}, "GLOBAL")
    assert "中国市场" in mr.instruction("CN") and "全球" in mr.instruction("GLOBAL")
    assert mr.parse("马来西亚") == "MY" and mr.parse("全球") == "GLOBAL" and mr.parse("火星") is None


async def test_深研联网_带地区且默认搜6次():
    from poc_pharma.shared import deep_research as dr
    assert dr._WEB_MAX_USES == 6
    calls = []

    class _M:
        async def create(self, **kw):
            calls.append(kw)
            return SimpleNamespace(content=[SimpleNamespace(type="text", text="要点")])

    await dr._web_search(SimpleNamespace(messages=_M()), "县域连锁零售市场", [], "CN")
    tool = calls[0]["tools"][0]
    assert tool["user_location"]["country"] == "CN" and tool["max_uses"] == 6
    assert "中国市场" in calls[0]["system"]
    await dr._web_search(SimpleNamespace(messages=_M()), "x", [], "GLOBAL")
    assert "user_location" not in calls[1]["tools"][0]


async def test_日常联网查_带地区(monkeypatch):
    from poc_pharma.shared import web_lookup as wl
    calls = []

    class _M:
        async def create(self, **kw):
            calls.append(kw)
            return SimpleNamespace(content=[SimpleNamespace(type="text", text="晴")],
                                   usage=SimpleNamespace(server_tool_use=SimpleNamespace(web_search_requests=1)))

    await wl._call(SimpleNamespace(messages=_M()), "上海今天天气", "CN")
    assert calls[0]["tools"][0]["user_location"]["country"] == "CN"


async def test_对话里设公司所在地区_出确认卡(monkeypatch):
    import json

    from poc_pharma import sys_actions_api as sa
    from poc_pharma.shared import taint
    store: dict = {}

    class _R:
        async def set(self, k, v, ex=None, nx=False):
            store[k] = v
            return True

        async def rpush(self, k, v):
            store.setdefault(k, []).append(v)

        async def expire(self, k, t):
            return True

    async def _r():
        return _R()

    async def _no(_c):
        return False

    async def _none(eid):
        return None
    monkeypatch.setattr(sa, "_redis", _r)
    monkeypatch.setattr(taint, "is_tainted", _no)
    monkeypatch.setattr(mr, "enterprise_region", _none)

    async def _cards_ok(_c):
        return True
    monkeypatch.setattr(sa, "_client_has_cards", _cards_ok)
    boss = {"user_id": 7, "account": "b", "name": "Alex", "role": "boss", "enterprise_id": 1}
    await sa._propose(boss, "set_market_region", {"region": "中国"}, "dash:1:7:c")
    (c,) = [json.loads(v) for k, v in store.items() if k.startswith("sysact:card:")]
    assert c["params"] == {"region": "CN"} and c["kind"] == "confirm"
    assert "认不出" in (await sa._propose(boss, "set_market_region", {"region": "火星"}, "dash:1:7:c"))["error"]
    staff = boss | {"role": "sales"}
    assert "只有老板" in (await sa._propose(staff, "set_market_region", {"region": "中国"}, "dash:1:7:c"))["error"]
