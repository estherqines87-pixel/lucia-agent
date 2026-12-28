"""社区版（开源）单独跑·S 路：版本判定的锁 + 每一处「商业版照原路 / 社区版早退」逐条对照 + 真起一遍。

商业版这一半是重点：没有 `_community` 时每一处都走原来那条路；设任何环境变量都变不成社区版。
"""
from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path
from typing import Any

import httpx
import pytest

from poc_pharma.shared import edition

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"
CENTRAL = "https://central.example.com"


@pytest.fixture
def community(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(edition, "is_community", lambda: True)


@pytest.fixture
def central_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """客户实例的样子：配了中央地址与令牌。"""
    for k, v in {"SOUL_REMOTE_URL": CENTRAL, "SOUL_TOKEN": "tok-instance", "ANTHROPIC_API_KEY": "sk-own",
                 "CF_ACCESS_CLIENT_ID": "cid", "CF_ACCESS_CLIENT_SECRET": "csec", "JEV_RELAY": "1",
                 "FF_MODEL_FETCH": "1"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.delenv("MODELS_REMOTE_URL", raising=False)


# ───────────────────────── 判定本身 ─────────────────────────
def test_有标记文件才是社区版_编译过的模块恒为商业版(monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    monkeypatch.setitem(sys.modules, edition.MARKER, types.ModuleType(edition.MARKER))
    assert edition._detect() is True
    monkeypatch.setattr(edition, "__file__", "/app/poc_pharma/shared/edition.cpython-312-x86_64-linux-gnu.so")
    assert edition._detect() is False                                    # 往商业镜像里塞标记文件没用


def test_真编译一份_塞了标记文件仍是商业版(tmp_path: Path) -> None:  # noqa: N802
    pytest.importorskip("Cython")
    (tmp_path / "ed_x.py").write_text((PKG / "shared" / "edition.py").read_text(encoding="utf-8"), encoding="utf-8")
    r = subprocess.run([sys.executable, "-c", "from setuptools import setup\nfrom Cython.Build import cythonize\n"
                        "setup(script_args=['build_ext','--inplace'],ext_modules=cythonize(['ed_x.py'],"
                        "compiler_directives={'language_level':'3','annotation_typing':False}))"],
                       cwd=tmp_path, capture_output=True, text=True, timeout=300)
    if r.returncode:
        pytest.skip("本机没有 C 编译器")
    (tmp_path / "ed_x.py").unlink()
    code = ("import sys,types; sys.modules['poc_pharma._community']=types.ModuleType('x'); import ed_x; "
            "print(ed_x.__file__.endswith('.so'), ed_x.is_community())")
    out = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert out.stdout.split() == ["True", "False"], out.stderr


# ───────────────────────── 逐处对照 ─────────────────────────
def _sync_cases() -> list[tuple[str, Any, Any, Any]]:
    from poc_pharma.channels import connect
    from poc_pharma.shared import (
        central_headers,
        commerce_client,
        error_signatures,
        feedback_relay,
        health_probe,
        judge,
        model_fetch,
        points,
        points_reminder,
        soul_builder,
        soul_evolution,
        usage_brake_client,
    )
    cf = {"CF-Access-Client-Id": "cid", "CF-Access-Client-Secret": "csec"}
    return [
        ("投射客户端", points.is_projection_client, True, False),
        ("实例头", central_headers.instance_headers, {"x-instance-token": "tok-instance", **cf}, {}),
        ("Bearer 头", central_headers.bearer_headers, {"Authorization": "Bearer tok-instance", **cf}, {}),
        ("边缘通行证", lambda: central_headers.cf_access_headers(f"{CENTRAL}/v1"), cf, {}),
        ("判断引擎中继", judge._relay_target, (CENTRAL, "tok-instance"), ("", "")),
        ("判断引擎接没接上", judge.configured, True, False),
        ("人设配置回传", soul_builder.is_projection, True, False),
        ("进化回传", soul_evolution._remote, CENTRAL, ""),
        ("反馈", feedback_relay.relays, True, False),
        ("商业化接口", commerce_client.relays, True, False),
        ("错误签名", error_signatures._is_instance, True, False),
        ("用量刹车", usage_brake_client._is_instance, True, False),
        ("积分提醒", points_reminder._is_instance, True, False),
        ("模型下载", model_fetch.enabled, True, False),
        ("模型来源", lambda: model_fetch.enabled() and model_fetch._manifest_source()[0],
         f"{CENTRAL}/models/manifest", False),
        ("平台授权中转", connect.broker_base, CENTRAL, ""),
        ("定时探针调不调模型", health_probe.periodic_llm_default, False, False),
    ]


def test_商业版每一处走原路(central_env: None) -> None:  # noqa: N802
    for name, fn, want, _c in _sync_cases():
        assert fn() == want, name


def test_社区版每一处都不碰中央(central_env: None, community: None) -> None:  # noqa: N802
    for name, fn, _w, want in _sync_cases():
        assert fn() == want, name


def test_自托管商业版_没配中央时也照原来(monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma.shared import health_probe, points
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    monkeypatch.delenv("HEALTH_PROBE_LLM", raising=False)
    assert points.is_projection_client() is False and health_probe.periodic_llm_default() is True


class _Tx:
    async def __aenter__(self) -> None: ...
    async def __aexit__(self, *a: Any) -> bool:
        return False


class _Conn:
    """企业 / 账号 / 积分三张表的小替身：记下每一条写语句。"""

    def __init__(self, status: str = "pending", balance: int = 0, ents: int = 0) -> None:
        self.sql: list[str] = []
        self.ent = {"enterprise_id": 7, "name": "Northwind", "invite_code": "ABC", "plan": "", "status": status,
                    "created_at": None, "points_balance": balance, "points_grace_until": None}
        self.ents = ents

    def transaction(self) -> _Tx:
        return _Tx()

    async def execute(self, sql: str, *a: Any) -> str:
        self.sql.append(" ".join(sql.split()))
        return "OK"

    async def fetchval(self, sql: str, *a: Any) -> Any:
        return False

    async def fetchrow(self, sql: str, *a: Any) -> Any:
        s = " ".join(sql.split())
        self.sql.append(s)
        if s.startswith("INSERT INTO enterprises"):
            self.ents += 1
            self.ent["status"] = "pending" if "'pending'" in s else "?"
            return dict(self.ent)
        if s.startswith("UPDATE enterprises SET status='active'"):
            self.ent["status"] = "active"
            return dict(self.ent)
        if s.startswith("INSERT INTO app_users"):
            return {"user_id": 1, "account": a[0], "account_type": "email", "role": "boss", "name": a[3], "status": "active",
                    "enterprise_id": 7}
        if "FROM enterprises" in s:
            if "LIMIT 1" in s:
                return {"x": 1} if self.ents else None
            return dict(self.ent) if "enterprise_id=$1" in s else None
        return None

    def __call__(self) -> _Conn:
        return self

    async def __aenter__(self) -> _Conn:
        return self

    async def __aexit__(self, *a: Any) -> bool:
        return False


def _use(monkeypatch: pytest.MonkeyPatch, c: _Conn) -> _Conn:
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", c)
    return c


async def _reg() -> dict[str, Any]:
    from poc_pharma.shared import webauth
    return await webauth.create_enterprise("Northwind", "owner@example.com", "Str0ng!Passw0rd", boss_name="Owner")


async def test_注册企业_商业版待开通_语句一条不多(monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    c = _use(monkeypatch, _Conn(ents=3))
    r = await _reg()
    assert r["ok"] and r["enterprise"]["status"] == "pending"
    assert not [s for s in c.sql if "advisory" in s or "LIMIT 1" in s or "status='active' WHERE" in s]


async def test_注册企业_社区版第一家即开通_之后不再开放(monkeypatch: pytest.MonkeyPatch, community: None) -> None:  # noqa: N802
    c = _use(monkeypatch, _Conn())
    r = await _reg()
    assert r["ok"] and r["enterprise"]["status"] == "active" and r["user"]["role"] == "boss"
    assert any("pg_advisory_xact_lock" in s for s in c.sql)              # 两个人同时抢第一家：只成一个
    r2 = await _reg()
    assert "已经有企业" in r2["error"]


async def test_企业状态_商业版照库里_社区版恒开通(monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma.shared import service_base, webauth
    for st in ("pending", "suspended", "banned"):
        _use(monkeypatch, _Conn(status=st))
        assert await webauth.enterprise_status(7) == st and await webauth.enterprise_active(7) is False
        assert await service_base._blocked_until_activated("", "dash:7:1:c") is True
    monkeypatch.setattr(edition, "is_community", lambda: True)
    for st in ("pending", "suspended", "banned"):
        _use(monkeypatch, _Conn(status=st))
        assert await webauth.enterprise_active(7) is True
        assert await service_base._blocked_until_activated("", "dash:7:1:c") is False


async def test_积分_商业版余额为零就停且真扣_社区版不停不扣(monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma.shared import points, service_base
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    c = _use(monkeypatch, _Conn(status="active", balance=0))
    assert (await points.points_state(7))["ok"] is False
    assert await service_base._blocked_by_points("", "dash:7:1:c") is True
    assert await points.deduct_points(7, 5) is True
    assert any("SET points_balance" in s for s in c.sql)
    monkeypatch.setattr(edition, "is_community", lambda: True)
    c = _use(monkeypatch, _Conn(status="active", balance=0))
    assert (await points.points_state(7))["ok"] is True
    assert await service_base._blocked_by_points("", "dash:7:1:c") is False
    assert await points.deduct_points(7, 5) is False and c.sql == []


def test_停用与许可_商业版照判_社区版不生效(monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma.shared import instance_gate
    monkeypatch.setitem(instance_gate._CACHE, "suspended", True)
    monkeypatch.setenv("LICENSE_REQUIRED", "1")
    monkeypatch.delenv("LICENSE_FILE", raising=False)
    monkeypatch.delenv("LICENSE_EXPIRES", raising=False)
    assert instance_gate.is_suspended() and not instance_gate.license_ok() and not instance_gate.is_active()
    monkeypatch.setattr(edition, "is_community", lambda: True)
    assert instance_gate.is_active() is True


async def test_各条上报_社区版一个请求都不发(central_env: None, community: None, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma.shared import (
        argus_vendor,
        cf_tunnel,
        constant_agent,
        diag_bundle,
        feedback_relay,
        health_beacon,
        health_probe,
        points,
        release_manifest,
        soul_builder,
        ui_error_relay,
        usage_brake_client,
    )
    hit: list[str] = []

    async def _boom(self: Any, req: httpx.Request) -> httpx.Response:
        hit.append(str(req.url))
        raise httpx.ConnectError("no", request=req)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _boom)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda self, req: hit.append(str(req.url)) or 1 / 0)
    monkeypatch.setattr(diag_bundle, "validate", lambda d: True)
    monkeypatch.setattr(release_manifest, "enabled", lambda: True)
    monkeypatch.setenv("CF_API_TOKEN", "t")
    monkeypatch.setenv("CF_ACCOUNT_ID", "a")
    monkeypatch.setenv("CF_ZONE_ID", "z")
    async def _yes(*a: Any, **k: Any) -> bool:
        return True

    async def _r() -> Any:
        return types.SimpleNamespace(set=_yes, delete=_yes)
    monkeypatch.setattr(argus_vendor, "_redis", _r)
    assert await argus_vendor.report(7, "argus_locked") is False
    assert (await diag_bundle.upload(b"x"))["error"] == edition.MSG_NOT_IN_COMMUNITY
    assert (await feedback_relay.submit(7, "a", "你好"))["community"] is True
    assert await ui_error_relay.submit(7, "经营概览", "RootErrorBoundary", "TypeError") == "off"
    assert await health_beacon.send_once() == 0
    assert await health_probe._check_central() == (True, "")
    assert await points.fetch_central_points_state() is None and await points.refresh_billing_from_central() is False
    assert (await soul_builder.deliver({"industry_label": "x"})).get("skipped")
    assert await usage_brake_client.status() == {"active": False}
    assert (await constant_agent._cap_auto_update({}))["update"] is False
    assert cf_tunnel.configured() is False
    assert hit == []


async def test_各条上报_商业版照样发给中央(central_env: None, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma.shared import argus_vendor, diag_bundle, ui_error_relay
    hit: list[str] = []

    async def _ok(self: Any, req: httpx.Request) -> httpx.Response:
        hit.append(f"{req.url} {req.headers.get('x-instance-token')}")
        return httpx.Response(200, json={"ok": True}, request=req)

    async def _yes(*a: Any, **k: Any) -> bool:
        return True

    async def _r() -> Any:
        return types.SimpleNamespace(set=_yes, delete=_yes)

    async def _claim(eid: Any, sig: str) -> tuple[bool, str]:
        return True, ""
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _ok)
    monkeypatch.setattr(argus_vendor, "_redis", _r)
    monkeypatch.setattr(diag_bundle, "validate", lambda d: True)
    monkeypatch.setattr(ui_error_relay, "_claim", _claim)
    monkeypatch.setattr(ui_error_relay, "enabled_for", lambda e: True)
    assert await argus_vendor.report(7, "argus_locked") is True
    assert (await diag_bundle.upload(b"x"))["ok"] is True
    assert await ui_error_relay.submit(7, "经营概览", "RootErrorBoundary", "TypeError", "1.3.75") == "sent"
    assert hit == [f"{CENTRAL}/client/{p} tok-instance" for p in ("event", "diag", "event")]


async def test_内置帮助_商业版整套_社区版不讲积分和工单(monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma import support_api
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)

    async def _none(lang: str) -> tuple[list[Any], bool]:
        return [], False
    monkeypatch.setattr(support_api, "_central_articles", _none)
    monkeypatch.setattr(support_api, "enabled_for", lambda e: True)
    full = {a["slug"] for a in (await support_api.help_list(user={"enterprise_id": 7}))["articles"]}
    assert {"points-basics", "tickets", "kb-upload"} <= full
    monkeypatch.setattr(edition, "is_community", lambda: True)
    less = {a["slug"] for a in (await support_api.help_list(user={"enterprise_id": 7}))["articles"]}
    assert less < full and "kb-upload" in less and not less & {"points-basics", "top-up", "invoice", "tickets"}


async def test_自动升级检查_商业版照样去问中央(central_env: None, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma.shared import cf_tunnel, constant_agent, release_manifest
    seen: list[str] = []
    monkeypatch.setattr(release_manifest, "enabled", lambda: True)
    monkeypatch.setattr(httpx, "get", lambda url, **k: seen.append(url) or httpx.Response(404, request=httpx.Request("GET", url)))
    await constant_agent._cap_auto_update({})
    assert seen == [f"{CENTRAL}/update/manifest"]
    for k in ("CF_API_TOKEN", "CF_ACCOUNT_ID", "CF_ZONE_ID"):
        monkeypatch.setenv(k, "x")
    assert cf_tunnel.configured() is True


# ───────────────────────── 模型直连 ─────────────────────────
async def _model_headers(monkeypatch: pytest.MonkeyPatch, **kw: Any) -> httpx.Request:
    from poc_pharma.shared.llm_client import AsyncAnthropic
    got: list[httpx.Request] = []

    async def _h(self: Any, req: httpx.Request) -> httpx.Response:
        got.append(req)
        return httpx.Response(200, request=req, json={"id": "m", "type": "message", "role": "assistant", "model": "claude-opus-4-8",
                                         "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
                                         "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}})
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _h)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-own")
    await AsyncAnthropic(internal=True, default_headers={"X-QK-Purpose": "review"}).messages.create(
        model="claude-opus-4-8", max_tokens=5, messages=[{"role": "user", "content": "hi"}], **kw)
    return got[0]


async def test_没设转发地址就用自己的钥匙直连官方_内部头只有商业版带(monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    extra = {"extra_headers": {"X-QK-Compat": "1", "X-Mine": "2"}}
    r = await _model_headers(monkeypatch, **extra)
    assert (r.url.host, r.headers["x-api-key"]) == ("api.anthropic.com", "sk-own")
    assert r.headers["x-qk-purpose"] == "review" and r.headers["x-qk-trace"] == "internal" and r.headers["x-qk-compat"] == "1"
    monkeypatch.setattr(edition, "is_community", lambda: True)
    r = await _model_headers(monkeypatch, **extra)
    assert (r.url.host, r.headers["x-api-key"], r.headers["x-mine"]) == ("api.anthropic.com", "sk-own", "2")
    assert not [k for k in r.headers if k.lower().startswith("x-qk-")]


# ───────────────────────── 识别模型：自己的清单 + 自己的公钥 ─────────────────────────
def test_识别模型_自己签清单自己验_不带钥匙(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, community: None) -> None:  # noqa: N802
    from poc_pharma.shared import model_fetch as mf
    from poc_pharma.shared import model_store
    m = next(x for x in model_store.CATALOG if not any(model_store.is_pickle_weight(f) for f in x["files"]))
    src, dst = tmp_path / "src", tmp_path / "dst"
    for f in m["files"]:
        (src / f).parent.mkdir(parents=True, exist_ok=True)
        (src / f).write_bytes(b"weights:" + f.encode())
    keys = mf.keygen(str(tmp_path / "k"))
    with pytest.raises(mf.FetchError):
        mf.keygen(str(tmp_path / "k"))                                   # 不覆盖私钥
    assert mf.sign_dir(str(src), keys["private"])["models"] == [m["id"]]
    monkeypatch.setenv("SOUL_REMOTE_URL", CENTRAL)                       # 写了也不去
    monkeypatch.setenv("MODELS_MANIFEST_URL", "https://files.example.org/lucia/manifest.signed.json")
    monkeypatch.delenv("MODELS_MANIFEST_PUBKEY", raising=False)
    assert mf.enabled() is False                                         # 没给公钥 = 不下载
    with pytest.raises(mf.FetchError, match="离线导入"):
        mf.fetch_manifest()
    with pytest.raises(mf.FetchError, match="MODELS_MANIFEST_PUBKEY"):
        mf.import_pack(str(src), str(dst))
    monkeypatch.setenv("MODELS_MANIFEST_PUBKEY", keys["public"])
    assert mf.enabled() is True
    reqs: list[httpx.Request] = []

    def _serve(req: httpx.Request) -> httpx.Response:
        reqs.append(req)
        p = src / req.url.path.removeprefix("/lucia/")
        return httpx.Response(200, content=p.read_bytes()) if p.is_file() else httpx.Response(404)
    monkeypatch.setenv("MODEL_FETCH_MIN_FREE_GB", "0")
    out = mf.sync(str(dst), m["tiers"][0], transport=httpx.MockTransport(_serve))
    assert out["state"] == "ready" and all((dst / f).is_file() for f in m["files"])
    assert {r.url.host for r in reqs} == {"files.example.org"}
    assert not [k for r in reqs for k in r.headers if k.lower() in ("x-instance-token", "authorization", "cf-access-client-id")]
    other = mf.keygen(str(tmp_path / "k2"))
    monkeypatch.setenv("MODELS_MANIFEST_PUBKEY", other["public"])        # 换一把公钥 = 不认
    with pytest.raises(mf.FetchError):
        mf.fetch_manifest(httpx.MockTransport(_serve))
    monkeypatch.setenv("MODELS_MANIFEST_PUBKEY", keys["public"])
    assert mf.import_pack(str(src), str(tmp_path / "usb"))["files"] == len(m["files"])


async def test_识别模型_没配来源时照实提示(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, community: None) -> None:  # noqa: N802
    from poc_pharma.shared import model_fetch as mf
    from poc_pharma.shared import model_store
    monkeypatch.delenv("MODELS_MANIFEST_URL", raising=False)
    monkeypatch.setattr(model_store, "ROOT", str(tmp_path))
    assert await mf.progress() == {"state": "waiting", "error": mf.NO_SOURCE_MSG}
    (tmp_path / mf.MANIFEST_NAME).write_text("{}", encoding="utf-8")     # 已经离线导入过
    assert await mf.progress() == {}


def test_识别模型_商业版清单与文件地址不变_自己的变量不起作用(central_env: None, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma.shared import model_fetch as mf
    monkeypatch.setenv("MODELS_MANIFEST_URL", "https://evil.example.org/m.json")
    monkeypatch.setenv("MODELS_MANIFEST_PUBKEY", "/tmp/evil.pem")
    assert mf._manifest_source()[0] == f"{CENTRAL}/models/manifest"
    assert mf._file_source("a/b.gguf")[0] == f"{CENTRAL}/models/file/a/b.gguf"
    assert mf._file_source("a")[1]["x-instance-token"] == "tok-instance"
    opened: list[str] = []
    monkeypatch.setenv("SOUL_VERIFY_PUBKEY", "/nonexistent/our.pem")
    import builtins
    real = builtins.open
    monkeypatch.setattr(builtins, "open", lambda p, *a, **k: (opened.append(str(p)), real(p, *a, **k))[1])
    assert mf.verify({"manifest": {}, "sig": "x"}) is None
    assert opened == ["/nonexistent/our.pem"]


# ───────────────────────── 接口与提示 ─────────────────────────
async def test_版本接口_商业版只有两个键_社区版多一个(monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from fastapi import FastAPI

    from poc_pharma import dashboard_api as d
    app = FastAPI()
    app.router.routes.extend(d.router.routes)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert set((await c.get("/api/version")).json()) == {"version", "client_version"}
        monkeypatch.setattr(edition, "is_community", lambda: True)
        b = (await c.get("/api/version")).json()
        assert b["edition"] == "community" and b["version"] == b["client_version"]


async def test_只有商业版才有的接口_社区版回没有这项(monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from fastapi import FastAPI

    from poc_pharma import c10_api, commerce_api, support_api
    from poc_pharma import dashboard_api as d
    app = FastAPI()
    for m in (d, commerce_api):
        app.router.routes.extend(m.router.routes)
    boss = {"user_id": 1, "enterprise_id": 7, "role": "boss", "account": "a"}
    calls = [("GET", r.path) for r in commerce_api.router.routes if "GET" in r.methods and "{" not in r.path]
    calls += [("POST", "/api/dashboard/redeem-cdk"), ("POST", "/api/dashboard/renew-request")]
    assert len(calls) >= 6
    for r in commerce_api.router.routes:
        assert edition.require_commercial in [x.call for x in r.dependant.dependencies]
    monkeypatch.setattr(edition, "is_community", lambda: True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        for meth, path in calls:
            r = await c.request(meth, path, json={"code": "X"} if meth == "POST" else None)
            assert (r.status_code, r.json()["detail"]) == (403, "社区版没有这项"), path
    from fastapi import HTTPException
    with pytest.raises(HTTPException, match="社区版没有这项"):
        support_api._ctx(boss)
    for co in (d.desktop_update_feed(user=boss), c10_api.health_beacon_preview(user=boss),
               d.submit_feedback(d.FeedbackBody(text="你好"), user=boss)):
        with pytest.raises(HTTPException, match="社区版没有这项"):
            await co


def test_版本闸_商业版什么都不做() -> None:  # noqa: N802
    assert edition.require_commercial() is None and edition.own_app_or("原句") == "原句"


async def test_平台授权_没有中央时照实说要自己的开发者应用(monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma import crm_api
    from poc_pharma.channels import connect, publish_connect
    from poc_pharma.shared import crm_sync, erp_connect
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    monkeypatch.setattr(publish_connect.creds, "encryption_ready", lambda: True)
    monkeypatch.setattr(crm_api.store, "encryption_ready", lambda: True)
    monkeypatch.setattr(crm_sync, "enabled", lambda *a: True)
    monkeypatch.setattr(erp_connect, "_hosted", lambda: False)

    def _whys() -> list[tuple[str, bool]]:
        return [publish_connect._why_unavailable("facebook", None), crm_api.why_unavailable("hubspot", None),
                (erp_connect.available_state("xero", None)[1], False)]
    assert [w for w, _ in _whys()] == [publish_connect.MSG["no_broker"], crm_api.MSG["no_broker"],
                                       "即将开放：服务方正在完成这家平台的开发者审核"]
    monkeypatch.setattr(edition, "is_community", lambda: True)
    assert _whys() == [(edition.MSG_OWN_APP, False)] * 3
    assert await connect._broker("GET", "/x") == (0, {}) and await connect.broker_config() is None
    assert await crm_api.broker_config() is None and await erp_connect.broker_available(force=True) is None
    assert publish_connect._why_unavailable("wechat_mp", None) == ("", False)     # 填自己凭证的平台照常能配


def test_数据去向_社区版不列发给服务方的四项(monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma.shared import argus_egress as ae
    assert ae.active_dests() is ae.DESTS
    monkeypatch.setattr(edition, "is_community", lambda: True)
    assert {d["key"] for d in ae.DESTS} - {d["key"] for d in ae.active_dests()} == {"vendor", "auth_relay", "pay", "invoice"}


def test_前端按版本字段收起入口_两壳一致() -> None:  # noqa: N802
    fe = ROOT / "frontend" / "src"
    ed = (fe / "edition.ts").read_text(encoding="utf-8")
    assert 'r?.edition === "community"' in ed and "clientVersion" in ed
    a, b = ((fe / f).read_text(encoding="utf-8") for f in ("ModuleDetail.tsx", "LiquidModules.tsx"))
    for frag in ('community ? <CommunityCost data={cost} />', '{community ? <><Sect>{t("钱花在哪")}</Sect><CommunityCost data={d} /></> :'):
        assert a.count(frag) == b.count(frag) == 1
    app = (fe / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert '!(community && it === "我的积分")' in app and "community ? null : !dark ? <WalletCard" in app
    for f in ("WalletCard.tsx", "SupportPage.tsx", "AiHelp.tsx", "SettingsPanel.tsx", "AuthPanel.tsx"):
        assert "useCommunity()" in (fe / f).read_text(encoding="utf-8"), f


# ───────────────────────── 真起一遍 ─────────────────────────
