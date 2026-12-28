"""T 路「表外的门」中央网关组修复锁。

网关透传 `models/../messages` 绕白名单 → 实例令牌零积分直打 Batch API：先归一化+拒点段/编码/反斜杠/双斜杠，再精确白名
        单（models / models/<id> / messages/count_tokens），其它 404；上游 URL 用 httpx.URL 复核；挂硬速率闸。
        v1/models 回执真实模型 ID → 抹成中性代号（与 /v1/messages 同开关）。provision/bootstrap 公网收 42MB → 4KB（中
        间件精确路径 + 端点边收边数）+ 按 IP 限速。公开路径无令牌不限流不告警：/client/event 按 IP 限速、所有「令牌查
        不到」的 401 走撞库计数、无效开通码也计数、enterprises(gateway_token_hash) 建索引。
admin 监控页存储型 XSS（企业名拼 innerHTML/onclick）+ 无 CSP + 口令存 sessionStorage：零内联事件/零 innerHTML、每次响
        应独立 nonce 的 CSP、口令换 HttpOnly 会话 cookie（限时 HMAC·不含口令·只认 /admin+脚本头）、企业名写入侧限长限
        字符集、口令错按 IP 计数/429、ADMIN_REQUIRE_CF=1 开关。DASHBOARD_TOKEN 旧共享口令分支删除、锁禁回潮。
updates/server/* 服务端镜像匿名可下：与桌面件同款签名通道（不同签名域）、公开路径 403、过渡放行窗口留痕、网关清单附取
        货地址（主镜像 url_direct=存量更新器兼容生命线；识别/渲染新键）、客户机更新器先取货地址再回落。全部走真实 app
        / 真实路由 + 假 Redis / 假上游 / 假库；零真网络。
"""
from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from poc_pharma.shared import server_feed, update_feed, webauth

ROOT = Path(__file__).resolve().parents[3]
PUB_IP = {"cf-connecting-ip": "93.184.216.34"}


# ═══════════════════ 夹具 ═══════════════════
class _R:
    """假 Redis：只实现网关这几条路径用到的命令。"""

    def __init__(self) -> None:
        self.s: dict[str, Any] = {}
        self.h: dict[str, dict[str, Any]] = {}

    async def get(self, k: str) -> Any:
        return self.s.get(k)

    async def set(self, k: str, v: Any, nx: bool = False, ex: int | None = None) -> Any:
        if nx and k in self.s:
            return None
        self.s[k] = v
        return True

    async def incr(self, k: str) -> int:
        self.s[k] = int(self.s.get(k, 0)) + 1
        return int(self.s[k])

    async def expire(self, k: str, t: int) -> bool:
        return True

    async def delete(self, *ks: str) -> int:
        for k in ks:
            self.s.pop(k, None)
        return len(ks)

    async def hset(self, k: str, f: str, v: Any) -> None:
        self.h.setdefault(k, {})[f] = v

    async def hgetall(self, k: str) -> dict[str, Any]:
        return dict(self.h.get(k, {}))

    async def lrange(self, k: str, a: int, b: int) -> list[Any]:
        return []

    async def zcard(self, k: str) -> int:
        return 0


@pytest.fixture
def fake_redis(monkeypatch: pytest.MonkeyPatch) -> _R:
    r = _R()

    async def _get() -> _R:
        return r
    monkeypatch.setattr(webauth, "_get_redis", _get)
    return r


@pytest.fixture
def alerts(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    from poc_pharma.shared import alert_notify
    sent: list[dict[str, Any]] = []

    async def _alert(title: str, detail: str = "", **kw: Any) -> bool:
        sent.append({"title": title, "detail": detail, **kw})
        return True
    monkeypatch.setattr(alert_notify, "alert", _alert)
    return sent


class _Resp:
    def __init__(self, status: int, data: Any) -> None:
        self.status_code = status
        self._data = data
        self.text = json.dumps(data)

    def json(self) -> Any:
        return self._data


class _FakeHTTP:
    def __init__(self, resp: _Resp) -> None:
        self._resp = resp
        self.calls: list[tuple[str, str, Any]] = []

    async def post(self, url: Any, json: Any = None, headers: Any = None) -> _Resp:  # noqa: A002
        self.calls.append(("POST", str(url), json))
        return self._resp

    async def get(self, url: Any, headers: Any = None, params: Any = None) -> _Resp:
        self.calls.append(("GET", str(url), params))
        return self._resp

    async def aclose(self) -> None:
        pass


async def _raw_status(app: Any, method: str, path: str, headers: dict[str, str] | None = None) -> int:
    """裸 ASGI 打 app（TestClient/httpx 会先把 `..` 归一化掉——用它们测不出透传洞）。"""
    scope = {"type": "http", "method": method, "path": path, "raw_path": path.encode(), "root_path": "",
             "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
             "query_string": b"", "scheme": "http", "server": ("t", 80), "client": ("203.0.113.1", 1),
             "http_version": "1.1", "app": app}
    status: dict[str, int] = {}
    done = asyncio.Event()
    asked = False

    async def receive() -> dict[str, Any]:
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": b"{}", "more_body": False}
        await done.wait()
        return {"type": "http.disconnect"}

    async def send(msg: dict[str, Any]) -> None:
        if msg.get("type") == "http.response.start":
            status["code"] = msg["status"]
        if msg.get("type") == "http.response.body" and not msg.get("more_body"):
            done.set()
    await asyncio.wait_for(app(scope, receive, send), timeout=10)
    return status.get("code", 0)


class _Req:
    """假请求：只有 headers + stream（client_event / bootstrap 边收边数读请求体·与 test_v1025_audit_batch3 同款）。"""

    def __init__(self, body: Any, headers: dict[str, str] | None = None, content_length: str | None = None) -> None:
        self.raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.headers: dict[str, str] = dict(headers or {})
        if content_length is not None:
            self.headers["content-length"] = content_length

    async def stream(self) -> Any:
        for i in range(0, len(self.raw), 1024):
            yield self.raw[i:i + 1024]


# ═══════════════════ T-03 /admin ═══════════════════
class _FakeConn:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    async def fetch(self, q: str, *a: Any) -> list[dict[str, Any]]:
        return self._rows


class _FakeCM:
    def __init__(self, conn: Any) -> None:
        self._c = conn

    async def __aenter__(self) -> Any:
        return self._c

    async def __aexit__(self, *a: Any) -> bool:
        return False


def _admin_db(monkeypatch: pytest.MonkeyPatch, name: str = "客户A") -> None:
    from poc_pharma.db import db_client
    rows = [{"enterprise_id": 7, "name": name, "status": "active", "paid_until": None,
             "points_balance": 900, "provisioned": True}]
    monkeypatch.setattr(db_client, "get_connection", lambda *a, **k: _FakeCM(_FakeConn(rows)))

    async def _noop(conn: Any) -> None:
        return None
    monkeypatch.setattr(webauth, "_ensure_gwtok_cols", _noop)


def _cookie_of(resp: Any) -> str:
    sc = resp.headers.get("set-cookie", "")
    m = re.search(r"qk_admin=([^;]+)", sc)
    assert m, sc
    return m.group(1)


async def test_T03_企业名写入侧限长限字符集_只拦新写入() -> None:
    assert webauth.enterprise_name_problem("正常公司名 Lucia-1 (测试)") is None
    assert webauth.enterprise_name_problem("a" * 80) is None
    assert webauth.enterprise_name_problem("a" * 81)
    for bad in ('"><img src=x>', "<script>", "it's", "a`b", "x\\y", "a\x00b", "a\nb", "a b"):
        assert webauth.enterprise_name_problem(bad), bad
    res = await webauth.create_enterprise('"><script>', "13800138000", "GoodPass#12345")
    assert res.get("error") and "企业名称" in res["error"]     # 进库之前就拒（没碰 DB）


# ═══════════════════ T-10 DASHBOARD_TOKEN ═══════════════════
def test_T10_旧共享口令分支已删_锁禁回潮() -> None:
    from poc_pharma import dashboard_api
    params = inspect.signature(dashboard_api.current_user).parameters
    assert "x_dashboard_token" not in params and {"x_session_token", "session"} <= set(params)
    assert not any("dashboard" in p.lower() for p in params), "任何形式的共享口令参数都不许回来"
    src = (ROOT / "poc_pharma" / "dashboard_api.py").read_text(encoding="utf-8")
    assert 'environ.get("DASHBOARD_TOKEN"' not in src and '"account": "legacy-token"' not in src
    assert "x_dashboard_token" not in src
    main_src = (ROOT / "poc_pharma" / "main.py").read_text(encoding="utf-8")
    assert 'headers.get("x-dashboard-token")' not in main_src
    env = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert not re.search(r"^DASHBOARD_TOKEN=", env, re.M)
    fenv = (ROOT / "frontend" / ".env.example").read_text(encoding="utf-8")
    assert not re.search(r"^VITE_DASHBOARD_TOKEN=", fenv, re.M)


async def test_T10_带旧口令头一律401(monkeypatch: pytest.MonkeyPatch) -> None:
    from httpx import ASGITransport, AsyncClient

    from poc_pharma import dashboard_api
    monkeypatch.setenv("DASHBOARD_TOKEN", "right-token")
    app = FastAPI()
    app.include_router(dashboard_api.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
        r = await ac.get("/api/dashboard/summary", headers={"X-Dashboard-Token": "right-token"})
        r2 = await ac.get("/api/dashboard/employee-monitor", headers={"X-Dashboard-Token": "right-token"})
    assert r.status_code == 401 and r2.status_code == 401


# ═══════════════════ T-06 服务端镜像签名通道 ═══════════════════
SECRET = "test-feed-secret-u3"
MAIN = "lucia-agent-1.3.72-amd64.tar.gz"


@pytest.fixture
def feed_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UPDATES_FEED_SECRET", SECRET)
    monkeypatch.setenv("FF_UPDATES_GATE", "1")
    monkeypatch.delenv("FF_UPDATES_SERVER_GATE", raising=False)
    monkeypatch.delenv("UPDATES_SERVER_OPEN_UNTIL", raising=False)


def test_T06_取货证_与桌面证不同签名域(feed_env: None) -> None:
    tok = server_feed.make_token(600)
    assert tok and server_feed.verify_token(tok)
    assert not update_feed.verify_token(tok), "服务端证不能下桌面件"
    dtok = update_feed.make_token(600)
    assert dtok and not server_feed.verify_token(dtok), "员工应用端拿到的桌面证不能下服务端镜像"
    for bad in ("", "abc", "1.a", tok[:-2] + "zz", "1999999999.日本語", "１２３.abc"):
        assert not server_feed.verify_token(bad)
    exp, _, sig = tok.partition(".")
    assert not server_feed.verify_token(f"{int(time.time()) - 10}.{sig}")


def test_T06_未配密钥_fail_closed_且闸不开(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UPDATES_FEED_SECRET", raising=False)
    monkeypatch.setenv("FF_UPDATES_GATE", "1")
    assert server_feed.make_token() is None and not server_feed.verify_token("1.a")
    assert server_feed.gate_on() is False, "密钥没配时开闸=全网客户升不了级，必须不开"
    monkeypatch.setenv("UPDATES_FEED_SECRET", SECRET)
    assert server_feed.gate_on() is True
    monkeypatch.setenv("FF_UPDATES_SERVER_GATE", "0")
    assert server_feed.gate_on() is False
    monkeypatch.delenv("FF_UPDATES_SERVER_GATE", raising=False)
    monkeypatch.delenv("FF_UPDATES_GATE", raising=False)
    assert server_feed.gate_on() is False, "跟随桌面闸：桌面闸没开=零变化"


@pytest.mark.parametrize("name,ok", [
    (MAIN, True), ("lucia-agent-1.3.49-arm64.tar.gz", True), ("lucia-kbvision-1.3.72-amd64.tar.gz", True),
    ("lucia-render-1.3.72-amd64-amd.tar.gz", True), ("lucia-render-1.3.72-arm64.tar.gz", True),
    ("x.tar.gz", False), ("lucia-agent-1.3.72-amd64.tar.gz.sha256", False), ("../latest.yml", False),
    ("lucia-agent-1.3.72-x86.tar.gz", False), ("server/" + MAIN, False), ("", False), ("lucia-agent-1.3.72-amd64.tar", False),
])
def test_T06_镜像包文件名白名单(name: str, ok: bool) -> None:
    assert server_feed.is_server_asset(name) is ok


def test_T06_取货地址形状(feed_env: None) -> None:
    u = server_feed.signed_url(f"https://app.example/updates/server/{MAIN}")
    assert u and u.startswith("https://app.example/updates/d/") and u.endswith(f"/server/{MAIN}")
    tok = u.split("/updates/d/", 1)[1].split("/", 1)[0]
    assert server_feed.verify_token(tok)
    assert server_feed.signed_url("https://cdn.example/other/x.tar.gz") is None
    assert server_feed.signed_url("https://app.example/updates/server/evil.tar.gz") is None
    assert server_feed.signed_url("") is None


def test_T06_过渡窗口解析(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UPDATES_SERVER_OPEN_UNTIL", raising=False)
    assert server_feed.open_window_until() == 0 and not server_feed.open_window_active()
    monkeypatch.setenv("UPDATES_SERVER_OPEN_UNTIL", str(int(time.time()) + 3600))
    assert server_feed.open_window_active()
    monkeypatch.setenv("UPDATES_SERVER_OPEN_UNTIL", str(int(time.time()) - 1))
    assert not server_feed.open_window_active()
    monkeypatch.setenv("UPDATES_SERVER_OPEN_UNTIL", "2099-01-01")
    assert server_feed.open_window_active()
    monkeypatch.setenv("UPDATES_SERVER_OPEN_UNTIL", "garbage")
    assert not server_feed.open_window_active()


def _updates_tree(tmp_path: Path) -> Path:
    d = tmp_path / "updates"
    d.mkdir(exist_ok=True)
    (d / "latest.yml").write_text("version: 9.9.9\n")
    (d / "server").mkdir(exist_ok=True)
    (d / "server" / MAIN).write_bytes(b"IMAGE-BYTES-" * 100)
    (d / "server" / "x.txt").write_text("srv")
    (d / "deploy").mkdir(exist_ok=True)
    (d / "deploy" / "rustdesk.exe").write_bytes(b"MZ")
    return d


def _static_client(d: Path) -> TestClient:
    from poc_pharma.main import _GatedUpdates
    app = FastAPI()
    app.mount("/updates", _GatedUpdates(directory=str(d)), name="updates")
    return TestClient(app)


def test_T06_公开路径_server裸GET403_deploy照旧_开关可退(tmp_path: Path, feed_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    d = _updates_tree(tmp_path)
    c = _static_client(d)
    assert c.get(f"/updates/server/{MAIN}").status_code == 403
    assert c.head(f"/updates/server/{MAIN}").status_code == 403
    assert c.get("/updates/server/x.txt").status_code == 403, "整个 server/ 目录都不公开"
    assert c.get("/updates/latest.yml").status_code == 403, "桌面闸照旧"
    assert c.get("/updates/deploy/rustdesk.exe").status_code == 200, "装机引导第三方安装器必须公开"
    monkeypatch.setenv("FF_UPDATES_SERVER_GATE", "0")
    assert c.get(f"/updates/server/{MAIN}").status_code == 200, "应急开关：一行退回公开直发"
    assert c.get("/updates/latest.yml").status_code == 403, "应急开关只管 server/，桌面闸不受影响"
    monkeypatch.delenv("FF_UPDATES_SERVER_GATE", raising=False)
    monkeypatch.delenv("FF_UPDATES_GATE", raising=False)
    assert c.get(f"/updates/server/{MAIN}").status_code == 200, "桌面闸没开=零变化"


async def _gated_raw(d: Path, raw: str, method: str = "GET") -> int:
    from poc_pharma.main import _GatedUpdates
    gated = _GatedUpdates(directory=str(d))
    scope = {"type": "http", "method": method, "path": raw, "root_path": "/updates", "headers": [],
             "query_string": b"", "scheme": "http", "server": ("t", 80), "client": ("t", 1),
             "http_version": "1.1", "app": None}
    status: dict[str, int] = {}
    done = asyncio.Event()
    asked = False

    async def receive() -> dict[str, Any]:
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await done.wait()
        return {"type": "http.disconnect"}

    async def send(msg: dict[str, Any]) -> None:
        if msg.get("type") == "http.response.start":
            status["code"] = msg["status"]
        if msg.get("type") == "http.response.body" and not msg.get("more_body"):
            done.set()
    await asyncio.wait_for(gated(scope, receive, send), timeout=10)
    return status.get("code", 0)


@pytest.mark.parametrize("raw", [
    f"/updates/server/{MAIN}", f"/updates/./server/{MAIN}", f"/updates/deploy/../server/{MAIN}",
    f"/updates//server/{MAIN}", f"/updates/../updates/server/{MAIN}", f"/updates/server/./{MAIN}",
    f"/updates/x/../server/{MAIN}",
])
async def test_T06_点段绕不过server闸(tmp_path: Path, feed_env: None, raw: str) -> None:
    d = _updates_tree(tmp_path)
    assert await _gated_raw(d, raw) == 403, raw


async def test_T06_过渡放行窗口_放行但每次告警(tmp_path: Path, feed_env: None, monkeypatch: pytest.MonkeyPatch,
                                      alerts: list[dict[str, Any]]) -> None:
    d = _updates_tree(tmp_path)
    monkeypatch.setenv("UPDATES_SERVER_OPEN_UNTIL", str(int(time.time()) + 3600))
    assert await _gated_raw(d, f"/updates/server/{MAIN}") == 200
    for _ in range(5):
        await asyncio.sleep(0)
    assert [a for a in alerts if a.get("key") == "updates:server_open"], "窗口是给旧更新器留的后门，不能静默"
    assert await _gated_raw(d, "/updates/latest.yml") == 403, "窗口只放 server/，桌面件照拦"
    monkeypatch.setenv("UPDATES_SERVER_OPEN_UNTIL", str(int(time.time()) - 1))
    assert await _gated_raw(d, f"/updates/server/{MAIN}") == 403


def test_T06_签名通道发镜像包_HEAD与Range可用(tmp_path: Path, feed_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.main as m
    d = _updates_tree(tmp_path)
    monkeypatch.setattr(m, "_updates_dir", str(d))
    c = TestClient(m.app)
    tok = server_feed.make_token(600)
    r = c.get(f"/updates/d/{tok}/server/{MAIN}")
    assert r.status_code == 200 and r.content == (d / "server" / MAIN).read_bytes()
    assert c.head(f"/updates/d/{tok}/server/{MAIN}").status_code == 200
    rr = c.get(f"/updates/d/{tok}/server/{MAIN}", headers={"Range": "bytes=0-3"})
    assert rr.status_code == 206 and rr.headers.get("content-range", "").startswith("bytes 0-3/")
    assert c.get(f"/updates/d/{tok}/server/x.txt").status_code == 404, "只发白名单镜像包"
    assert c.get(f"/updates/d/{tok}/server/lucia-agent-9.9.9-amd64.tar.gz").status_code == 404
    assert c.get(f"/updates/d/bad.token/server/{MAIN}").status_code == 403
    dtok = update_feed.make_token(600)
    assert c.get(f"/updates/d/{dtok}/server/{MAIN}").status_code == 403, "桌面证下不了服务端镜像"
    assert c.get(f"/updates/d/{tok}/latest.yml").status_code == 403, "服务端证下不了桌面件"
    assert c.get(f"/updates/d/{dtok}/latest.yml").status_code == 200, "桌面通道原样"


async def test_T06_签名通道_文件名只认basename(tmp_path: Path, feed_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.main as m
    d = _updates_tree(tmp_path)
    monkeypatch.setattr(m, "_updates_dir", str(d))
    tok = server_feed.make_token(600) or ""
    for bad in ("../latest.yml", f"../server/{MAIN}", "server/" + MAIN, f"/{MAIN}"):
        resp = await m.gated_server_asset(tok, bad)
        assert resp.status_code == 404, bad


def _manifest() -> dict[str, Any]:
    b = "https://app.example/updates/server/"
    return {"version": "1.3.72",
            "images": {"amd64": {"url": b + MAIN, "sha256": "a" * 64},
                       "arm64": {"url": b + "lucia-agent-1.3.72-arm64.tar.gz", "sha256": "b" * 64}},
            "kbv_images": {"amd64": {"url": b + "lucia-kbvision-1.3.72-amd64.tar.gz", "sha256": "c" * 64}},
            "render_images": {"amd64": {"url": b + "lucia-render-1.3.72-amd64.tar.gz", "sha256": "d" * 64,
                                        "amd": {"url": b + "lucia-render-1.3.72-amd64-amd.tar.gz", "sha256": "e" * 64}}},
            "min_version": "", "notes": "", "issued_at": ""}


def _is_signed(u: str, fname: str) -> bool:
    if not (u.startswith("https://app.example/updates/d/") and u.endswith(f"/server/{fname}")):
        return False
    return server_feed.verify_token(u.split("/updates/d/", 1)[1].split("/", 1)[0])


def test_T06_组件把取货地址透传给宿主脚本() -> None:
    from poc_pharma.shared import constant_agent as ca
    payload = {"url_direct": {"amd64": "https://c/updates/d/T/server/a.tar.gz"},
               "kbv_url_direct": {"amd64": "https://c/updates/d/T/server/k.tar.gz"},
               "render_url_direct": {"amd64": "https://c/updates/d/T/server/r.tar.gz"},
               "render_amd_url_direct": {"amd64": "https://c/updates/d/T/server/ra.tar.gz"}}
    d: dict[str, Any] = {"update": True, "url": "https://c/updates/server/a.tar.gz", "kbv_url": "https://c/k",
                         "render_url": "https://c/r", "render_amd_url": "https://c/ra"}
    ca._pick_direct_urls(payload, d, "amd64")
    assert d["url_direct"].endswith("/a.tar.gz") and d["kbv_url_direct"].endswith("/k.tar.gz")
    assert d["render_url_direct"].endswith("/r.tar.gz") and d["render_amd_url_direct"].endswith("/ra.tar.gz")
    # 同版本补装轮：没有主镜像 url → 不给 url_direct，识别/渲染照给；别的架构不给
    d2: dict[str, Any] = {"update": False, "kbv_url": "https://c/k"}
    ca._pick_direct_urls(payload, d2, "amd64")
    assert "url_direct" not in d2 and d2["kbv_url_direct"].endswith("/k.tar.gz") and "render_url_direct" not in d2
    d3: dict[str, Any] = {"update": True, "url": "https://c/a", "kbv_url": "https://c/k"}
    ca._pick_direct_urls(payload, d3, "arm64")
    assert "url_direct" not in d3 and "kbv_url_direct" not in d3
    src = inspect.getsource(ca._cap_auto_update)
    assert "_pick_direct_urls(payload, d, arch)" in src


def _map_url(h: Any, url: str, path: str | None) -> None:
    urls = json.loads((h.state / "urls.json").read_text(encoding="utf-8"))
    if path is None:
        urls.pop(url, None)
    else:
        urls[url] = path
    (h.state / "urls.json").write_text(json.dumps(urls), encoding="utf-8")
