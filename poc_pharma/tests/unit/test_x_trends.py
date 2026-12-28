"""X 海外热门话题（每天只真拉 1 次·配了 token 才点亮）行为锁。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from poc_pharma.shared import x_trends


class _FakeRedis:
    def __init__(self, store=None):
        self.store = store or {}

    async def get(self, k):
        return self.store.get(k)

    async def set(self, k, v, ex=None):
        self.store[k] = v


def _wire(monkeypatch, store=None, fetch_items=None, fetch_raises=False):
    fr = _FakeRedis(store)

    async def _r():
        return fr

    monkeypatch.setattr(x_trends, "_redis", _r)
    calls = {"n": 0}

    async def _fetch():
        calls["n"] += 1
        if fetch_raises:
            raise RuntimeError("api down")
        return fetch_items or []

    monkeypatch.setattr(x_trends, "_fetch_remote", _fetch)
    return fr, calls


def _today():
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")


async def test_未配token_不点亮不拉取(monkeypatch):
    monkeypatch.delenv("X_BEARER_TOKEN", raising=False)
    _, calls = _wire(monkeypatch)
    got = await x_trends.get_trends()
    assert got == {"enabled": False, "items": [], "updated_ts": 0}
    assert calls["n"] == 0


async def test_当日缓存命中_绝不发第二次请求(monkeypatch):
    monkeypatch.setenv("X_BEARER_TOKEN", "tk")
    cached = {"date": _today(), "ts": 123, "items": [{"rank": 1, "name": "AI", "posts": 5}]}
    _, calls = _wire(monkeypatch, {x_trends._KEY: json.dumps(cached)})
    got = await x_trends.get_trends()
    assert got["enabled"] and got["items"][0]["name"] == "AI" and got["updated_ts"] == 123
    assert calls["n"] == 0                      # 防重复计费硬闸


async def test_过期缓存_真拉并落新缓存(monkeypatch):
    monkeypatch.setenv("X_BEARER_TOKEN", "tk")
    stale = {"date": "2000-01-01", "ts": 1, "items": [{"rank": 1, "name": "旧闻", "posts": 1}]}
    fr, calls = _wire(monkeypatch, {x_trends._KEY: json.dumps(stale)},
                      fetch_items=[{"rank": 1, "name": "新热点", "posts": 9}])
    got = await x_trends.get_trends()
    assert calls["n"] == 1 and got["items"][0]["name"] == "新热点"
    assert json.loads(fr.store[x_trends._KEY])["date"] == _today()


async def test_拉取失败_回旧缓存诚实时间戳(monkeypatch):
    monkeypatch.setenv("X_BEARER_TOKEN", "tk")
    stale = {"date": "2000-01-01", "ts": 7, "items": [{"rank": 1, "name": "旧闻", "posts": 1}]}
    _, calls = _wire(monkeypatch, {x_trends._KEY: json.dumps(stale)}, fetch_raises=True)
    got = await x_trends.get_trends()
    assert calls["n"] == 1
    assert got["enabled"] and got["items"][0]["name"] == "旧闻" and got["updated_ts"] == 7


async def test_拉取失败无缓存_空列表不抛(monkeypatch):
    monkeypatch.setenv("X_BEARER_TOKEN", "tk")
    _, _ = _wire(monkeypatch, fetch_raises=True)
    got = await x_trends.get_trends()
    assert got == {"enabled": True, "items": [], "updated_ts": 0}


def test_默认全球woeid_可配(monkeypatch):
    monkeypatch.delenv("X_TRENDS_WOEID", raising=False)
    assert x_trends._woeid() == "1"             # 1=全球(海外热门)
    monkeypatch.setenv("X_TRENDS_WOEID", "23424977")
    assert x_trends._woeid() == "23424977"
