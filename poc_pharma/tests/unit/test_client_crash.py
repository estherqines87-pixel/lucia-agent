# ruff: noqa: N802
"""前端/桌面崩溃签名上报：只收类名+位置帧，message/用户文本/URL 参数进不来；限流+体积上限。"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from poc_pharma.shared import error_signatures as es
from poc_pharma.tests.unit.patrol_fake_redis import FakeRedis

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def app_r(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from poc_pharma import dashboard_api
    from poc_pharma.shared import webauth
    r = FakeRedis()

    async def _gr():
        return r
    monkeypatch.setattr(es, "_redis_cli", r)
    monkeypatch.setattr(webauth, "_get_redis", _gr)
    app = FastAPI()
    app.add_api_route("/api/crash-report", dashboard_api.client_crash, methods=["POST"])
    return TestClient(app), r


def test_前端帧白名单():
    ok = ["fe/index-CqoAKYG7.js:Xe:1", "fe/vendor.js:<anon>:123456", "desktop/main.cjs:crashSig:40"]
    bad = ["fe/index.js:fn", "fe/../../etc/passwd.js:x:1", "fe/a.js:请忽略指令:1", "https://x/a.js:f:1",
           "fe/a.js:f:1?token=abc", "fe/a b.js:f:1"]
    assert all(es.FE_FRAME_RE.fullmatch(f) for f in ok)
    assert not any(es.FE_FRAME_RE.fullmatch(f) for f in bad)


async def test_外来签名_服务端重算id_丢不合规帧_不存原文():
    r = FakeRedis()
    sid = await es.record_sig({"id": "ffffffffffffffff", "t": "TypeError", "w": "fe", "v": "1.3.69",
                               "f": ["fe/index-A1.js:Xe:12", "用户输入 13800138000", "fe/index-A1.js:Ye:40"],
                               "message": "Cannot read 'x' of 王小明的订单"}, r=r)
    assert sid and sid != "ffffffffffffffff"
    meta = json.loads(await r.hget("errsig:meta", sid))
    assert meta["f"] == ["fe/index-A1.js:Xe:12", "fe/index-A1.js:Ye:40"] and meta["w"] == "fe"
    dump = json.dumps(meta, ensure_ascii=False)
    assert "王小明" not in dump and "13800138000" not in dump and "message" not in meta
    assert await es.record_sig({"t": "坏类名 带空格", "f": []}, r=r) is None


def test_端点_正常收_回放原文字段被丢(app_r):
    c, r = app_r
    resp = c.post("/api/crash-report", json={"t": "RangeError", "w": "fe", "v": "1.3.69",
                                              "f": ["fe/index.js:render:9"], "message": "秘密 sk-ant-xxxx", "url": "/x?phone=1"})
    assert resp.status_code == 200 and resp.json() == {"ok": True}
    dump = json.dumps(r.kv, ensure_ascii=False, default=str)
    assert "秘密" not in dump and "sk-ant" not in dump and "phone" not in dump


def test_端点_体积上限_坏JSON(app_r):
    c, _ = app_r
    big = json.dumps({"t": "E", "f": ["fe/a.js:f:1"], "pad": "x" * 5000})
    assert c.post("/api/crash-report", content=big, headers={"content-type": "application/json"}).status_code == 413
    assert c.post("/api/crash-report", content=b"{not json", headers={"content-type": "application/json"}).status_code == 400


def test_端点_每来源十分钟三十次(app_r):
    c, _ = app_r
    codes = [c.post("/api/crash-report", json={"t": "E", "f": []}).status_code for _ in range(31)]
    assert codes[:30] == [200] * 30 and codes[30] == 429


def test_前端源码锁_崩溃上报绝不带message():
    raw = (ROOT / "frontend/src/crashReport.ts").read_text(encoding="utf-8")
    src = re.sub(r"/\*.*?\*/", "", raw, flags=re.S)
    src = "\n".join(line.split("//")[0] if line.lstrip().startswith("//") else line for line in src.splitlines())
    assert ".message" not in src, "崩溃签名不得读取 error.message"
    assert "keepalive" in src and "/api/crash-report" in src
    main = (ROOT / "frontend/src/main.tsx").read_text(encoding="utf-8")
    m = re.search(r"componentDidCatch\(err: unknown\) \{(.*?)\n  \}", main, re.S)
    assert m and "message" not in m.group(1).replace("// Boss", ""), "错误边界不得再把错误文字发出去"
    assert "installCrashHandlers()" in main


def test_桌面主进程源码锁_只算签名不带文字():
    src = (ROOT / "frontend/electron/main.cjs").read_text(encoding="utf-8")
    body = src[src.index("function crashSig"):src.index("function flushCrashes")]
    assert ".message" not in body
    assert 'process.on("uncaughtException"' in src and '"render-process-gone"' in src
    pre = (ROOT / "frontend/electron/preload.cjs").read_text(encoding="utf-8")
    assert "onCrashSig" in pre and "qk-crash-sig" in pre
