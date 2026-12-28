# ruff: noqa: N802
"""开放接口三处（attack / / ⚪8）。

① IP 白名单：`cf-connecting-ip` 只在请求确实经过可信边缘时才认（连接对端是可信的本机转发 + 带 cf-ray），否则用连接对端地址；
② 带文件的异步任务：排队上限（每把钥匙 / 全机）+ 暂存盘余量，收不下就不建任务、不落盘；占下的名额任务收尾时归还；
③ 带文件的两个接口在收请求体之前先认钥匙（开放接口关着 / 钥匙不对 / 没这项能力 → 不收 multipart）。
全部替身（_c5_fakes·内存库），不连任何服务。"""
from __future__ import annotations

import asyncio
import io
import ipaddress
import json
from typing import Any

import pytest
from fastapi import FastAPI, UploadFile
from fastapi.testclient import TestClient
from starlette.requests import Request

from poc_pharma import open_api
from poc_pharma.shared import abuse_guard
from poc_pharma.shared import open_api_jobs as jobs
from poc_pharma.shared import open_api_keys as ok
from poc_pharma.tests.unit._c5_fakes import BOSS, setup_c5

DOCKER_NET = [ipaddress.ip_network("172.18.0.0/16")]
ALLOWED = "203.0.113.10"


@pytest.fixture()
def c5(monkeypatch: pytest.MonkeyPatch) -> Any:
    st = setup_c5(monkeypatch)
    jobs.use_memory()
    _reset_counters()
    monkeypatch.delenv("TRUSTED_PROXY_CIDRS", raising=False)
    monkeypatch.setattr(abuse_guard, "_connected_nets", lambda: DOCKER_NET, raising=False)
    yield st
    _reset_counters()


def _reset_counters() -> None:
    getattr(jobs, "_PENDING", {}).clear()
    getattr(jobs, "_HELD", {})["bytes"] = 0


def _app() -> FastAPI:
    app = FastAPI()
    app.router.routes.extend(open_api.router.routes)
    return app


class _R:
    """最小请求替身：连接对端 + 请求头。"""

    def __init__(self, peer: str, headers: dict[str, str] | None = None) -> None:
        self.client = type("C", (), {"host": peer})() if peer else None
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}


CF = {"CF-Connecting-IP": ALLOWED, "CF-Ray": "8f1c2d3e4f5a6b7c-SIN"}


# ── ① 来源地址 ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("peer,headers,want", [
    ("172.18.0.1", CF, ALLOWED),                          # 同机隧道经容器网络网关进来 + 边缘头 → 认头
    ("127.0.0.1", CF, ALLOWED),                           # 回环
    ("172.18.0.9", CF, ALLOWED),                          # 同一内部网络里的转发容器
    ("172.18.0.1", {"CF-Connecting-IP": ALLOWED}, "172.18.0.1"),   # 没有 cf-ray：不是边缘来的
    ("192.168.1.50", CF, "192.168.1.50"),                 # 企业内网别的机器直连：私网但不在本机网段 → 自填的头不认
    ("10.9.8.7", CF, "10.9.8.7"),
    ("198.51.100.7", CF, "198.51.100.7"),                 # 公网直连
    ("testclient", CF, "testclient"),                     # 对端认不出
    ("172.18.0.1", {}, "172.18.0.1"),
])
def test_来源地址_只在可信边缘才认头(c5: Any, peer: str, headers: dict[str, str], want: str) -> None:
    assert abuse_guard.edge_client_ip(_R(peer, headers)) == want


def test_来源地址_受信转发网段可用环境变量钉死(c5: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRUSTED_PROXY_CIDRS", "none")
    assert abuse_guard.edge_client_ip(_R("172.18.0.1", CF)) == "172.18.0.1"
    assert abuse_guard.edge_client_ip(_R("127.0.0.1", CF)) == "127.0.0.1"
    monkeypatch.setenv("TRUSTED_PROXY_CIDRS", "172.18.0.1/32, 写错的")
    assert abuse_guard.edge_client_ip(_R("172.18.0.1", CF)) == ALLOWED
    assert abuse_guard.edge_client_ip(_R("172.18.0.9", CF)) == "172.18.0.9"


def test_来源地址_网段表读不到_退回回环私网(c5: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(abuse_guard, "_connected_nets", lambda: None)
    assert abuse_guard.edge_client_ip(_R("192.168.1.50", CF)) == ALLOWED       # 老判断：回环 / 私网
    assert abuse_guard.edge_client_ip(_R("8.8.8.8", CF)) == "8.8.8.8"          # 公网对端任何时候都不认头


def test_网段表_只取没有下一跳的行(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "route"
    f.write_text("Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
                 "eth0\t00000000\t010012AC\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"
                 "eth0\t000012AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"
                 "eth1\t0000140A\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0\n", encoding="ascii")
    monkeypatch.setattr(abuse_guard, "_ROUTE_FILE", str(f))
    monkeypatch.setattr(abuse_guard, "_nets_cache", (0.0, None))
    assert abuse_guard._connected_nets() == [ipaddress.ip_network("172.18.0.0/16"), ipaddress.ip_network("10.20.0.0/24")]
    monkeypatch.setattr(abuse_guard, "_ROUTE_FILE", str(tmp_path / "没有"))
    monkeypatch.setattr(abuse_guard, "_nets_cache", (0.0, None))
    assert abuse_guard._connected_nets() is None


async def test_IP白名单_自填头过不了(c5: Any) -> None:
    """审计复现：不带头 403；自填 CF-Connecting-IP（连 cf-ray 一起填）原来 200——现在仍 403。"""
    out = await ok.create(7, BOSS, name="OA", subject_uid=2, scopes=["kb.search"], ip_allow=[ALLOWED])
    k = str(out["key"])
    for peer in ("testclient", "192.168.1.50", "198.51.100.7"):
        c = TestClient(_app(), client=(peer, 50000))
        r1 = c.get("/v1/me", headers={"Authorization": f"Bearer {k}"})
        assert r1.status_code == 403 and r1.json()["error"]["code"] == "ip"
        r2 = c.get("/v1/me", headers={"Authorization": f"Bearer {k}", **CF})
        assert r2.status_code == 403 and r2.json()["error"]["code"] == "ip", peer


async def test_IP白名单_真从边缘来的照常放行_直连按对端地址判(c5: Any) -> None:
    out = await ok.create(7, BOSS, name="OA", subject_uid=2, scopes=["kb.search"], ip_allow=[ALLOWED, "192.168.1.0/24"])
    k = str(out["key"])
    edge = TestClient(_app(), client=("172.18.0.1", 50000))
    assert edge.get("/v1/me", headers={"Authorization": f"Bearer {k}", **CF}).status_code == 200
    other = {"CF-Connecting-IP": "198.51.100.99", "CF-Ray": "x"}
    assert edge.get("/v1/me", headers={"Authorization": f"Bearer {k}", **other}).status_code == 403
    lan = TestClient(_app(), client=("192.168.1.50", 50000))            # 内网 OA 直连：白名单里写它的内网网段
    assert lan.get("/v1/me", headers={"Authorization": f"Bearer {k}"}).status_code == 200
    lan2 = TestClient(_app(), client=("192.168.2.50", 50000))
    assert lan2.get("/v1/me", headers={"Authorization": f"Bearer {k}", **CF}).status_code == 403


def test_撞钥匙的来源_自填私网地址不再逃过计数(c5: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(abuse_guard, "note_nowait", lambda kind, ip="", **k: seen.append(ip))
    c = TestClient(_app(), client=("198.51.100.7", 50000))
    r = c.get("/v1/me", headers={"Authorization": "Bearer lk_aaaaaaaaaaaa_" + "b" * 40,
                                 "CF-Connecting-IP": "10.0.0.1", "CF-Ray": "x"})
    assert r.status_code == 401 and seen == ["198.51.100.7"]


# ── ② 排队上限与暂存余量 ──────────────────────────────────────────────────────────────
def _req(key: str, path: str) -> Request:
    return Request({"type": "http", "method": "POST", "path": path,
                    "headers": [(b"authorization", f"Bearer {key}".encode())],
                    "client": ("198.51.100.7", 4000), "query_string": b""})


def _j(resp: Any) -> dict[str, Any]:
    return json.loads(resp.body) if hasattr(resp, "body") else resp


@pytest.fixture()
def tr(c5: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Any:
    from poc_pharma import dashboard_api
    from poc_pharma.shared import compute_billing, kb_media
    gate = asyncio.Event()
    c5["gate"] = gate
    c5["free"] = 50 << 30
    c5["ram"] = False

    async def _m2t(path: str, name: str, **kw: Any) -> tuple[str, list[str]]:
        await gate.wait()
        return "转写稿", []

    async def _allowed(eid: Any) -> bool:
        return True

    async def _charge(*a: Any, **k2: Any) -> int:
        return 0

    async def _scan(*a: Any, **k2: Any) -> dict[str, Any]:
        return {"blocked": False}

    async def _noop(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(kb_media, "media_to_text_path", _m2t)
    monkeypatch.setattr(kb_media, "_SEM", None)            # 串行队列的信号量按本用例的事件循环重建
    monkeypatch.setattr(jobs, "_SEM", None)
    monkeypatch.setattr(kb_media, "_spill_dir", lambda: str(tmp_path))
    monkeypatch.setattr(kb_media, "free_bytes", lambda: int(c5["free"]))
    monkeypatch.setattr(kb_media, "spill_is_ram_disk", lambda: bool(c5["ram"]))
    monkeypatch.setattr(compute_billing, "allowed", _allowed)
    monkeypatch.setattr(compute_billing, "charge_kb_ai", _charge)
    monkeypatch.setattr(dashboard_api, "_scan_or_422", _scan)
    from poc_pharma.shared import alert_notify, taint
    monkeypatch.setattr(taint, "mark_tainted", _noop)
    monkeypatch.setattr(alert_notify, "alert", _noop)
    c5["tmp"] = tmp_path
    return c5


async def _submit(k: str, data: bytes = b"RIFF....WAVEfmt ") -> Any:
    up = UploadFile(io.BytesIO(data), filename="meeting.wav")
    return await open_api.v1_transcribe(_req(k, "/v1/transcribe"), file=up, callback_url="")


async def _drain() -> None:
    for _ in range(5):
        ts = list(jobs._TASKS)
        if not ts:
            return
        await asyncio.gather(*ts, return_exceptions=True)


async def test_排队上限_每把钥匙默认5个_满了429_做完归还(tr: Any) -> None:
    out = await ok.create(7, BOSS, name="转写", subject_uid=2, scopes=["transcribe"])
    k, kid = str(out["key"]), out["item"]["key_id"]
    for _ in range(5):
        assert (await _submit(k)).status_code == 202
    assert jobs.pending(kid) == 5 and len(list(tr["tmp"].glob("oapi_*"))) == 5
    r = await _submit(k)
    assert r.status_code == 429 and _j(r)["error"]["code"] == "queue_full" and r.headers.get("retry-after")
    assert len(list(tr["tmp"].glob("oapi_*"))) == 5 and len(jobs._backend.rows) == 5     # 第 6 个没落盘、没建任务
    out2 = await ok.create(7, BOSS, name="另一把", subject_uid=2, scopes=["transcribe"])
    assert (await _submit(str(out2["key"]))).status_code == 202                           # 别的钥匙不受连累
    tr["gate"].set()
    await _drain()
    assert jobs.pending() == 0 and jobs._HELD["bytes"] == 0 and not list(tr["tmp"].glob("oapi_*"))
    assert (await _submit(k)).status_code == 202
    await _drain()


async def test_排队上限_全机合计(tr: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPEN_API_JOBS_MAX", "3")
    keys = [str((await ok.create(7, BOSS, name=f"k{i}", subject_uid=2, scopes=["transcribe"]))["key"]) for i in range(4)]
    for k in keys[:3]:
        assert (await _submit(k)).status_code == 202
    r = await _submit(keys[3])
    assert r.status_code == 429 and _j(r)["error"]["code"] == "busy"
    tr["gate"].set()
    await _drain()


async def test_暂存余量_真磁盘留出预留_不够503_不落盘不建任务(tr: Any) -> None:
    out = await ok.create(7, BOSS, name="转写", subject_uid=2, scopes=["transcribe"])
    k = str(out["key"])
    tr["free"] = (1 << 30) + 10                      # 只比预留（1GB）多 10 个字节
    r = await _submit(k, b"x" * 11)
    assert r.status_code == 503 and _j(r)["error"]["code"] == "no_space"
    assert jobs.pending() == 0 and not jobs._backend.rows and not list(tr["tmp"].glob("oapi_*"))
    assert (await _submit(k, b"x" * 10)).status_code == 202
    tr["free"] = 0                                    # 余量取不到（按 0）→ 拒收
    assert (await _submit(k)).status_code == 503
    tr["gate"].set()
    await _drain()


async def test_暂存余量_内存盘按在途总量封顶(tr: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPEN_API_SPOOL_RAM_MAX_MB", "1")
    tr["ram"] = True
    out = await ok.create(7, BOSS, name="转写", subject_uid=2, scopes=["transcribe"])
    k = str(out["key"])
    assert (await _submit(k, b"x" * (700 * 1024))).status_code == 202
    r = await _submit(k, b"x" * (400 * 1024))
    assert r.status_code == 503 and _j(r)["error"]["code"] == "no_space"
    tr["gate"].set()
    await _drain()
    assert (await _submit(k, b"x" * (400 * 1024))).status_code == 202
    await _drain()


async def test_落盘失败_名额归还_任务标失败(tr: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(jid: str, raw: bytes) -> str:
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(jobs, "spool", _boom)
    out = await ok.create(7, BOSS, name="转写", subject_uid=2, scopes=["transcribe"])
    r = await _submit(str(out["key"]))
    assert r.status_code == 500
    assert jobs.pending() == 0 and jobs._HELD["bytes"] == 0
    assert [x["status"] for x in jobs._backend.rows.values()] == ["failed"]


def test_并发提交_占名额没有等待点() -> None:
    import inspect
    assert not inspect.iscoroutinefunction(jobs.admit) and not inspect.iscoroutinefunction(jobs.check_room)
    src = inspect.getsource(open_api.submit_job)
    assert src.index("jobs.admit(") < src.index("jobs.create(") < src.index("jobs.spool(")
    assert "held=size" in src and "jobs.release(" in src


# ── ③ 收请求体之前先认钥匙 ────────────────────────────────────────────────────────────
@pytest.fixture()
def no_form(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """记下有没有人去读 multipart（读了 = 整个文件已经收进来了）。"""
    seen: list[str] = []
    real = Request.form

    def _form(self: Request, **kw: Any) -> Any:
        seen.append(self.url.path)
        return real(self, **kw)
    monkeypatch.setattr(Request, "form", _form)
    return seen


FILES = {"file": ("meeting.wav", b"RIFF....WAVEfmt " + b"\0" * 4096, "audio/wav")}


@pytest.mark.parametrize("path,scope", [("/v1/transcribe", "transcribe"), ("/v1/doc/extract", "doc.extract")])
async def test_钥匙不对_没开_没能力_不收请求体(c5: Any, no_form: list[str], path: str, scope: str) -> None:
    c = TestClient(_app(), client=("198.51.100.7", 50000))
    data = {"doc_type": "invoice"}
    r = c.post(path, files=FILES, data=data)                                           # 没带钥匙
    assert r.status_code == 401 and r.json()["error"]["code"] == "no_key"
    r = c.post(path, files=FILES, data=data, headers={"Authorization": "Bearer lk_aaaaaaaaaaaa_" + "b" * 40})
    assert r.status_code == 401 and r.json()["error"]["code"] == "bad_key"
    other = "kb.search" if scope != "kb.search" else "ask"
    k_other = str((await ok.create(7, BOSS, name="别的能力", subject_uid=2, scopes=[other]))["key"])
    r = c.post(path, files=FILES, data=data, headers={"Authorization": f"Bearer {k_other}"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "scope"
    k = str((await ok.create(7, BOSS, name="对的", subject_uid=2, scopes=[scope]))["key"])
    c5["flag"] = False                                                                 # 开放接口关着（出厂）
    r = c.post(path, files=FILES, data=data, headers={"Authorization": f"Bearer {k}"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "off"
    c5["flag"], c5["hosted"] = True, True
    assert c.post(path, files=FILES, data=data, headers={"Authorization": f"Bearer {k}"}).status_code == 403
    assert no_form == [], "钥匙没认过就把 multipart 收进来了"
    assert [x["status_code"] for x in c5["mem"].calls] == [403]                         # 留痕只有「没这项能力」那一次（与原来同口径）


async def test_钥匙对_照常收_次数只算一次(tr: Any, no_form: list[str]) -> None:
    out = await ok.create(7, BOSS, name="转写", subject_uid=2, scopes=["transcribe"], per_min=2)
    k = str(out["key"])
    c = TestClient(_app(), client=("198.51.100.7", 50000))
    tr["gate"].set()
    for _ in range(2):                                   # 每分钟 2 次：前置的那次认钥匙不占次数，所以两次都过
        r = c.post("/v1/transcribe", files=FILES, headers={"Authorization": f"Bearer {k}"})
        assert r.status_code == 202, r.text
    assert no_form == ["/v1/transcribe"] * 2
    r = c.post("/v1/transcribe", files=FILES, headers={"Authorization": f"Bearer {k}"})
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_min"


async def test_收请求体之前_按长度头看余量与排队(tr: Any, no_form: list[str]) -> None:
    out = await ok.create(7, BOSS, name="转写", subject_uid=2, scopes=["transcribe", "doc.extract"])
    k, kid = str(out["key"]), out["item"]["key_id"]
    c = TestClient(_app(), client=("198.51.100.7", 50000))
    tr["free"] = 1 << 20                                 # 1MB：连预留都不够
    for path in ("/v1/transcribe", "/v1/doc/extract"):
        r = c.post(path, files=FILES, data={"doc_type": "invoice"}, headers={"Authorization": f"Bearer {k}"})
        assert r.status_code == 503 and r.json()["error"]["code"] == "no_space"
    tr["free"] = 50 << 30
    jobs._PENDING[kid] = 5
    r = c.post("/v1/transcribe", files=FILES, headers={"Authorization": f"Bearer {k}"})
    assert r.status_code == 429 and r.json()["error"]["code"] == "queue_full"
    assert no_form == []


def test_只有带文件的两条路径前置认钥匙_与路由和上限表对得上() -> None:
    from fastapi.routing import APIRoute
    upload_paths = set()
    for r in open_api.router.routes:
        assert isinstance(r, open_api._KeyFirstRoute)
        hints = getattr(r.endpoint, "__annotations__", {})
        if isinstance(r, APIRoute) and any("UploadFile" in str(v) for v in hints.values()):
            upload_paths.add(r.path)
    assert upload_paths == set(open_api._UPLOAD_ROUTES) == {"/v1/doc/extract", "/v1/transcribe"}
    import inspect
    for path, (scope, _job) in open_api._UPLOAD_ROUTES.items():
        fn = next(r.endpoint for r in open_api.router.routes if getattr(r, "path", "") == path)
        assert f'"{scope}", "{scope}"' in inspect.getsource(fn)        # 前置认的能力 = 端点里认的能力
