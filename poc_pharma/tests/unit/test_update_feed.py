"""桌面更新闸（shared/update_feed + main.py 签名通道/公开路径拦截）。

锁死契约：
- FF_UPDATES_GATE 默认关 = 行为零变化（存量桌面 App 照旧公开拉更新）。
- 闸开后：公开路径桌面件 403;签名通道验通行证(过期/伪造拒);server/* 永不受影响。
- 未配密钥 fail-closed:发不出通行证、验一律拒。
"""
from __future__ import annotations

import asyncio
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from poc_pharma.shared import update_feed

SECRET = "test-feed-secret-abc"


@pytest.fixture
def secret_env(monkeypatch):
    monkeypatch.setenv("UPDATES_FEED_SECRET", SECRET)
    monkeypatch.setenv("FF_UPDATES_GATE", "1")


# ---------- 通行证本体 ----------

def test_token_roundtrip(secret_env):
    tok = update_feed.make_token(3600)
    assert tok and update_feed.verify_token(tok)


def test_token_expired(secret_env, monkeypatch):
    tok = update_feed.make_token(60)
    exp, _, sig = tok.partition(".")
    past = str(int(time.time()) - 10)
    # 直接伪造过期时间戳（签名对不上）与「真签名但已过期」两种都拒
    assert not update_feed.verify_token(f"{past}.{sig}")
    real_time = time.time
    monkeypatch.setattr(update_feed.time, "time", lambda: real_time() + 120)
    assert not update_feed.verify_token(tok)


def test_token_tamper_and_garbage(secret_env):
    tok = update_feed.make_token(3600)
    assert not update_feed.verify_token(tok[:-2] + "zz")
    for bad in ("", "abc", "123", "abc.def", "999999999999.x"):
        assert not update_feed.verify_token(bad)


def test_no_secret_fail_closed(monkeypatch):
    monkeypatch.delenv("UPDATES_FEED_SECRET", raising=False)
    assert update_feed.make_token() is None
    assert update_feed.signed_base("https://x.com") is None
    assert not update_feed.verify_token("1.a")


def test_gate_default_off(monkeypatch):
    monkeypatch.delenv("FF_UPDATES_GATE", raising=False)
    assert not update_feed.gate_on()


def test_signed_base_shape(secret_env):
    url = update_feed.signed_base("https://app.example.com/")
    assert url.startswith("https://app.example.com/updates/d/") and url.endswith("/")


# ---------- 桌面件判定（server/* 永不归本闸） ----------

@pytest.mark.parametrize("path,expected", [
    ("latest.yml", True),
    ("/latest-mac.yml", True),
    ("LuciaAI-Setup-1.3.49.exe", True),
    ("LuciaAI-Setup-1.3.49.exe.blockmap", True),
    ("LuciaAI-1.3.49-arm64-mac.zip", True),
    ("foo.dmg", True),
    ("server/lucia-agent-1.3.49-amd64.tar.gz", False),
    ("server/lucia-agent-1.3.49-amd64.tar.gz.sha256", False),
    (".gitkeep", False),
    ("", False),
])
def test_is_desktop_asset(path, expected):
    assert update_feed.is_desktop_asset(path) is expected


# ---------- 公开路径拦截（_GatedUpdates） ----------

def _static_app(tmp_path):
    (tmp_path / "latest.yml").write_text("version: 9.9.9\n")
    (tmp_path / "server").mkdir()
    (tmp_path / "server" / "x.txt").write_text("srv")
    from poc_pharma.main import _GatedUpdates
    app = FastAPI()
    app.mount("/updates", _GatedUpdates(directory=str(tmp_path)), name="updates")
    return TestClient(app)


def test_public_path_blocked_when_gate_on(tmp_path, secret_env, monkeypatch):
    c = _static_app(tmp_path)
    assert c.get("/updates/latest.yml").status_code == 403
    # server/* 服务端镜像包同样进闸（公开路径 403·只走 /updates/d/{服务端取货证}/server/）
    assert c.get("/updates/server/x.txt").status_code == 403
    monkeypatch.setenv("FF_UPDATES_SERVER_GATE", "0")       # 应急开关：只退 server/，桌面闸不动
    assert c.get("/updates/server/x.txt").status_code == 200
    assert c.get("/updates/latest.yml").status_code == 403


def test_public_path_open_when_gate_off(tmp_path, monkeypatch):
    monkeypatch.delenv("FF_UPDATES_GATE", raising=False)
    c = _static_app(tmp_path)
    assert c.get("/updates/latest.yml").status_code == 200


# ---------- 签名通道路由 ----------

def test_signed_route(tmp_path, secret_env, monkeypatch):
    import poc_pharma.main as m
    (tmp_path / "latest.yml").write_text("version: 9.9.9\n")
    monkeypatch.setattr(m, "_updates_dir", str(tmp_path))
    c = TestClient(m.app)
    tok = update_feed.make_token(3600)
    assert c.get(f"/updates/d/{tok}/latest.yml").status_code == 200
    assert c.get("/updates/d/bad.token/latest.yml").status_code == 403
    assert c.get(f"/updates/d/{tok}/nope.exe").status_code == 404          # 不存在
    assert c.get(f"/updates/d/{tok}/whatever.tar.gz").status_code == 404   # 非桌面件不发
    # HEAD 也要通（electron-updater 部分客户端下载前先 HEAD 探测·别只接 GET）
    assert c.head(f"/updates/d/{tok}/latest.yml").status_code == 200
    # Range 断点续传（大安装包续传/差量必需·FileResponse 原生支持→206）
    r = c.get(f"/updates/d/{tok}/latest.yml", headers={"Range": "bytes=0-3"})
    assert r.status_code == 206 and r.headers.get("content-range", "").startswith("bytes 0-3/")


# ---------- 点段绕过回归锁(审计红级·线上实测被打穿) ----------关键:必须用裸 ASGI scope 发,TestClient/httpx 会自己归一
# 化 URL → 用它们测不出这个洞。

async def _raw_asgi_status(app_dir: str, raw_path: str) -> int:
    """直接按 ASGI 协议打 _GatedUpdates(mount 在 /updates),返回状态码。"""
    from poc_pharma.main import _GatedUpdates
    gated = _GatedUpdates(directory=app_dir)
    scope = {"type": "http", "method": "GET", "path": raw_path, "root_path": "/updates",
             "headers": [], "query_string": b"", "scheme": "http",
             "server": ("t", 80), "client": ("t", 1), "http_version": "1.1", "app": None}
    status = {}
    # 照真服务器的样子模拟 receive：第一次给请求体，之后**挂起**直到响应发完才报断开。原来每次立刻回 http.request——
    # starlette 1.8 起 FileResponse 边发文件边循环 await receive() 等断开，立刻返回的 receive 不让出执行权 → 发文件的任务永
    # 远轮不到 → 死循环（CI 浮动装到 1.8.0 后每次推送卡 6 小时被取消，烧光 Actions 额度·定位）。出厂镜像钉 不受影响。
    done = asyncio.Event()
    asked = False

    async def receive():
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await done.wait()
        return {"type": "http.disconnect"}

    async def send(msg):
        if msg.get("type") == "http.response.start":
            status["code"] = msg["status"]
        if msg.get("type") == "http.response.body" and not msg.get("more_body"):
            done.set()
    await asyncio.wait_for(gated(scope, receive, send), timeout=10)   # 再出类似问题也只会失败、不会挂死
    return status.get("code", 0)


@pytest.mark.parametrize("raw", [
    "/updates/latest.yml",              # 直球
    "/updates/./latest.yml",            # 点段(线上曾 200=打穿)
    "/updates/x/../latest.yml",         # 父级还原
    "/updates//latest.yml",             # 双斜杠
    "/updates/./server/../latest.yml",  # 混合
    "/updates/a/b/../../latest-mac.yml",
    "/updates/./LuciaAI-Setup-1.3.49.exe",
    # 复审抓到的漏网族:**先出目录再走回来**(第一版修复用绝对路径 normpath 会吃掉开头 ..,
    # 而 StaticFiles 用相对路径保留 .. 再 realpath 走回目录内 → 仍 200)。
    "/updates/../updates/latest.yml",
    "/updates/x/../../updates/latest.yml",
    "/updates/./../updates/LuciaAI-Setup-1.3.49.exe",
    "/updates/deploy/../latest.yml",
    "/updates/server/../../updates/latest.yml",
])
async def test_dot_segment_cannot_bypass_gate(tmp_path, secret_env, raw) -> None:
    """解析后仍落在 updates 根目录的桌面件 → 一律 403。谁改坏判定谁红。

    **目录必须真叫 updates**——`/updates/../updates/x` 这一族要靠目录名走回来才复现得出。"""
    d = tmp_path / "updates"
    d.mkdir()
    (d / "latest.yml").write_text("version: 9.9.9\n")
    (d / "latest-mac.yml").write_text("version: 9.9.9\n")
    (d / "LuciaAI-Setup-1.3.49.exe").write_bytes(b"MZ")
    for sub in ("server", "deploy"):
        (d / sub).mkdir()
    assert await _raw_asgi_status(str(d), raw) == 403, raw


@pytest.mark.parametrize("raw", [
    "/updates/deploy/rustdesk.exe",                        # 装机引导第三方安装器(必须公开)
    "/updates/deploy/DockerDesktopInstaller.exe",
])
async def test_subdir_assets_stay_public(tmp_path, secret_env, raw) -> None:
    """deploy/* 绝不能被任何闸误伤(误伤=全网客户装不了机)。"""
    d = tmp_path / "updates"
    d.mkdir(exist_ok=True)
    for sub in ("server", "deploy"):
        (d / sub).mkdir(exist_ok=True)
    (d / "deploy" / "rustdesk.exe").write_bytes(b"MZ")
    (d / "deploy" / "DockerDesktopInstaller.exe").write_bytes(b"MZ")
    assert await _raw_asgi_status(str(d), raw) == 200, raw


async def test_server_assets_gated_with_escape_hatch(tmp_path, secret_env, monkeypatch) -> None:
    """server/* 服务端镜像包改走签名通道（原来匿名可下=整套产品镜像任何人离线逆向）；公开路径 403；FF_UPDATES_SERVER_GATE=0
    一行退回公开直发（网关没附取货地址时的应急）。细锁在 test_v1102_doors_u3。"""
    d = tmp_path / "updates"
    d.mkdir(exist_ok=True)
    (d / "server").mkdir(exist_ok=True)
    (d / "server" / "lucia-agent-1.3.49-amd64.tar.gz").write_bytes(b"x")
    raw = "/updates/server/lucia-agent-1.3.49-amd64.tar.gz"
    assert await _raw_asgi_status(str(d), raw) == 403
    monkeypatch.setenv("FF_UPDATES_SERVER_GATE", "0")
    assert await _raw_asgi_status(str(d), raw) == 200


def test_gate_judges_on_resolved_file() -> None:
    """契约锁:必须按**最终要发的那个文件**判(realpath 后落点),不能自己拼一套归一化——
    第一版修复就是自拼绝对路径 normpath,与 StaticFiles 的相对路径口径不等价,洞还在。"""
    import inspect

    from poc_pharma.main import _GatedUpdates
    src = inspect.getsource(_GatedUpdates)
    assert "realpath" in src, "未按解析后的真实落点判定 → 必然存在解释差"
    assert "os.path.dirname(_full) == _root" in src, "必须判落点是否在 updates 根目录"


# ---------- 非 ASCII 通行证不得炸成 500 ----------

@pytest.mark.parametrize("bad", [
    "1999999999.日本語", "1999999999.ｆｆ", "１２３４５６７８９０.abcdef",
    "1999999999." + "z" * 40, "1999999999.ABCDEF" + "0" * 34, "1999999999.abc",
])
def test_non_ascii_token_rejected_not_crash(secret_env, bad) -> None:
    """URL 完全可控 → 形状不对一律 False,绝不进 compare_digest(否则 TypeError→未鉴权 500)。"""
    assert update_feed.verify_token(bad) is False


# ---------- D:更新闸客户端(契约锁·防误伤正常客户) ----------

def _electron_src() -> str:
    return open("frontend/electron/main.cjs", encoding="utf-8").read()


def test_electron_feed_locked_to_own_domain() -> None:
    """更新源不得是渲染进程说了算的任意地址(Windows 包未签名=换源即RCE)。"""
    src = _electron_src()
    assert "_feedAllowed" in src and "_FEED_HOSTS" in src, "更新源仍可被指向任意 http(s) 域"
    assert 'x.protocol !== "https:"' in src, "必须只走 https"
    assert 'x.pathname.startsWith("/updates/")' in src, "必须限定更新目录"


def test_electron_fetch_checks_status_code() -> None:
    """403(闸拦住/证过期)不能被当成「已是最新版本」——那会让用户永远等不到更新。"""
    src = _electron_src()
    assert "statusCode" in src and "gated" in src, "mac 手动通道仍不看 HTTP 状态码"
    assert "unreachable: true" in src, "拿不到更新源必须与「已是最新」区分开"


def test_frontend_feed_has_renewal_and_retry() -> None:
    """24h 证必须自动续 + 同步失败要重试(常驻 App 不能过一天就永久失去更新能力)。"""
    src = open("frontend/src/api.ts", encoding="utf-8").read()
    assert "_feedTimer" in src and "6 * 60 * 60 * 1000" in src, "缺少续证心跳"
    assert "syncDesktopUpdateFeed(retry - 1)" in src, "同步失败不重试=一次抖动永久失效"
