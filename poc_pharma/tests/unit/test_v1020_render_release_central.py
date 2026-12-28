# ruff: noqa: N802
"""渲染容器接进发版链：中央 / 出厂 / 编排的行为锁。

① 签名清单带 render_images（照 kbv_images 同口径·配了才进清单·没配时签名串与旧版逐字节相同），Ed25519 验签通过；
   篡改任何一处（含渲染镜像的 sha）→ 验签失败 → 不升级；
② 客户端判定：升级与同版本都把本架构的渲染镜像地址交给更新器；旧版客户端（的判定代码）见到多出来的render_images 照常验
   签、照常判定、只是不认它；
③ 中央发布表 render_* 四列：ADD COLUMN IF NOT EXISTS（老库原地补列·可重复执行）、upsert 带上、注入/撤掉环境变量；
   服务方后台发布按同名规则找 lucia-render-<版本>-<架构>.tar.gz；服务方后台多两列；
④ 出厂：每个架构过渲染镜像硬闸、配方不变复用同一份字节、SBOM 补自编组件清单、许可体检读 BUILDINFO 的档；
⑤ 编排三份一致：装机包主编排（隔离骨架）/ OTA 覆盖片段（各变体）/ 本机开发编排，隔离要求一条不少；
   真 docker compose 校验（含 --profile render、老客户主编排 + 新片段），合并后只有一条显卡申请。
"""
from __future__ import annotations

import asyncio
import contextlib
import copy
import shutil
import subprocess
import types
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
SOCK = "/var/spool/qk/content/_render/agent.sock"
_REL_ENV = ("RELEASE_VERSION", "RELEASE_IMAGE_URL_AMD64", "RELEASE_IMAGE_URL_ARM64", "RELEASE_SHA256_AMD64",
            "RELEASE_SHA256_ARM64", "RELEASE_MIN_VERSION", "RELEASE_NOTES", "RELEASE_ISSUED_AT",
            "RELEASE_KBV_URL_AMD64", "RELEASE_KBV_URL_ARM64", "RELEASE_KBV_SHA256_AMD64", "RELEASE_KBV_SHA256_ARM64",
            "RELEASE_RENDER_URL_AMD64", "RELEASE_RENDER_URL_ARM64", "RELEASE_RENDER_SHA256_AMD64",
            "RELEASE_RENDER_SHA256_ARM64")


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


@pytest.fixture
def relenv(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for k in _REL_ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("RELEASE_VERSION", "1.3.72")
    monkeypatch.setenv("RELEASE_IMAGE_URL_AMD64", "https://c/updates/server/lucia-agent-1.3.72-amd64.tar.gz")
    monkeypatch.setenv("RELEASE_SHA256_AMD64", "a" * 64)
    monkeypatch.setenv("RELEASE_IMAGE_URL_ARM64", "https://c/updates/server/lucia-agent-1.3.72-arm64.tar.gz")
    monkeypatch.setenv("RELEASE_SHA256_ARM64", "b" * 64)
    monkeypatch.setenv("RELEASE_ISSUED_AT", "")
    return monkeypatch


def _set_render(mp: pytest.MonkeyPatch, arches: tuple[str, ...] = ("amd64", "arm64")) -> None:
    for a in arches:
        mp.setenv(f"RELEASE_RENDER_URL_{a.upper()}", f"https://c/updates/server/lucia-render-1.3.72-{a}.tar.gz")
        mp.setenv(f"RELEASE_RENDER_SHA256_{a.upper()}", ("r" if a == "amd64" else "s") * 64)


def _keys() -> tuple[bytes, bytes]:
    from poc_pharma.sovereign_bridge import signing
    return signing.generate_keypair()


# ── ① 清单 + 签名 ───────────────────────────────────────────────────────────────────────
def test_清单_配了才带render_images_没配时与旧版逐字节相同(relenv: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import release_manifest as rm
    plain = rm.build_manifest()
    assert plain and "render_images" not in plain
    canon_plain = rm._canonical(plain)
    relenv.setenv("RELEASE_RENDER_URL_AMD64", "https://c/x.tar.gz")      # 只有 url 没有 sha → 不算
    assert "render_images" not in (rm.build_manifest() or {})
    assert rm._canonical(rm.build_manifest() or {}) == canon_plain, "没配全时签名串不变（旧客户端零影响）"
    _set_render(relenv, ("amd64",))
    m = rm.build_manifest() or {}
    assert m["render_images"] == {"amd64": {"url": "https://c/updates/server/lucia-render-1.3.72-amd64.tar.gz",
                                            "sha256": "r" * 64}}
    assert {k: v for k, v in m.items() if k != "render_images"} == plain


def test_签名清单带render_images_验签通过_篡改即失败(relenv: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import release_manifest as rm
    _set_render(relenv)
    priv, pub = _keys()
    signed = rm.build_signed_manifest(priv)
    assert signed and rm.verify_manifest(signed, pub)["render_images"]["arm64"]["sha256"] == "s" * 64
    d = rm.decide_update("1.3.71", signed, pub, "amd64")
    assert d["update"] is True and d["render_sha256"] == "r" * 64 and d["render_url"].endswith("-amd64.tar.gz")
    for mutate in (lambda m: m["render_images"]["amd64"].__setitem__("sha256", "f" * 64),
                   lambda m: m["render_images"]["amd64"].__setitem__("url", "https://evil/x.tar.gz"),
                   lambda m: m["render_images"].pop("arm64"),
                   lambda m: m.pop("render_images")):
        bad = copy.deepcopy(signed)
        mutate(bad["manifest"])
        assert rm.verify_manifest(bad, pub) is None
        out = rm.decide_update("1.3.71", bad, pub, "amd64")
        assert out["update"] is False and "验签" in out["reason"] and "render_url" not in out
    # 没带渲染镜像的签名清单，被人塞进一段 render_images → 同样验签失败
    for a in ("AMD64", "ARM64"):
        relenv.delenv(f"RELEASE_RENDER_URL_{a}")
    plain = rm.build_signed_manifest(priv)
    assert plain
    forged = copy.deepcopy(plain)
    forged["manifest"]["render_images"] = {"amd64": {"url": "https://evil/r.tar.gz", "sha256": "e" * 64}}
    assert rm.verify_manifest(forged, pub) is None
    # 别的公钥（模拟中央）签的 → 不认
    other_priv, _ = _keys()
    _set_render(relenv)
    fake = rm.build_signed_manifest(other_priv)
    assert fake and rm.verify_manifest(fake, pub) is None


def test_判定_升级与同版本都给渲染镜像_更低版本不给_缺架构不给(relenv: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import release_manifest as rm
    _set_render(relenv, ("amd64",))
    relenv.setenv("RELEASE_KBV_URL_AMD64", "https://c/k.tar.gz")
    relenv.setenv("RELEASE_KBV_SHA256_AMD64", "k" * 64)
    priv, pub = _keys()
    signed = rm.build_signed_manifest(priv)
    up = rm.decide_update("1.3.71", signed, pub, "amd64")
    assert up["update"] and up["render_sha256"] == "r" * 64 and up["kbv_sha256"] == "k" * 64
    same = rm.decide_update("1.3.72", signed, pub, "amd64")
    assert same["update"] is False and same["render_sha256"] == "r" * 64 and same["kbv_sha256"] == "k" * 64, \
        "同版本也给：老机器换上新更新器后的下一轮靠它补装"
    newer = rm.decide_update("1.3.73", signed, pub, "amd64")
    assert newer["update"] is False and "render_url" not in newer and "kbv_url" not in newer
    arm = rm.decide_update("1.3.71", signed, pub, "arm64")
    assert arm["update"] and "render_url" not in arm, "清单没给这个架构 → 不给（客户机保留现有的）"


def test_判定_清单里渲染字段形状不对不崩(relenv: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import release_manifest as rm
    man = {"version": "1.3.72", "images": {"amd64": {"url": "u", "sha256": "s"}},
           "render_images": ["not", "a", "dict"], "kbv_images": {"amd64": "oops"}}
    orig = rm.verify_manifest
    rm.verify_manifest = lambda payload, pub: man   # type: ignore[assignment]
    try:
        d = rm.decide_update("1.3.71", {}, b"", "amd64", now_ts=0)
        assert d["update"] is True and "render_url" not in d and "kbv_url" not in d
    finally:
        rm.verify_manifest = orig   # type: ignore[assignment]


def _old_release_manifest() -> types.ModuleType:
    try:
        src = subprocess.run(["git", "-C", str(ROOT), "show", "v1.3.71:poc_pharma/shared/release_manifest.py"],
                             capture_output=True, text=True, check=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        pytest.skip("没有 v1.3.71 标签（浅克隆）")
    mod = types.ModuleType("release_manifest_v1371")
    exec(compile(src, "release_manifest_v1371.py", "exec"), mod.__dict__)   # noqa: S102 - 仓库自身历史版本
    return mod


def test_旧客户端_v1371判定代码_见到render_images照常验签照常升级(relenv: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import release_manifest as rm
    old = _old_release_manifest()
    assert "render" not in old.decide_update.__code__.co_consts.__repr__()
    _set_render(relenv)
    relenv.setenv("RELEASE_KBV_URL_AMD64", "https://c/k.tar.gz")
    relenv.setenv("RELEASE_KBV_SHA256_AMD64", "k" * 64)
    priv, pub = _keys()
    signed = rm.build_signed_manifest(priv)
    assert signed and "render_images" in signed["manifest"]
    assert old.verify_manifest(signed, pub) == signed["manifest"], "旧客户端验签照过"
    d = old.decide_update("1.3.71", signed, pub, "amd64")
    assert d["update"] is True and d["version"] == "1.3.72" and d["kbv_sha256"] == "k" * 64
    assert not any(k.startswith("render") for k in d), "旧客户端不认新字段（交给下一轮的新更新器）"
    same = old.decide_update("1.3.72", signed, pub, "amd64")
    assert same["update"] is False and same["kbv_url"] == "https://c/k.tar.gz"


def _patch_gates(mp: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import instance_gate, points, webauth
    mp.setattr(instance_gate, "is_active", lambda: True)

    async def _by_tok(tok: str) -> dict[str, Any] | None:
        return {"enterprise_id": 7, "status": "active"} if tok == "good" else None

    async def _active(eid: int) -> bool:
        return True

    async def _pstate(eid: int) -> dict[str, Any]:
        return {"ok": True, "balance": 100}

    mp.setattr(webauth, "get_enterprise_by_gateway_token", _by_tok)
    mp.setattr(webauth, "enterprise_active", _active)
    mp.setattr(points, "points_state", _pstate)


# ── ③ 中央发布表 ───────────────────────────────────────────────────────────────────────
class _Conn:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, sql: str, *args: Any) -> str:
        self.calls.append((sql, args))
        return "OK"


def _fake_db(mp: pytest.MonkeyPatch) -> _Conn:
    from poc_pharma.db import db_client
    conn = _Conn()

    @contextlib.asynccontextmanager
    async def _gc(*_a: Any, **_k: Any):  # type: ignore[no-untyped-def]
        yield conn

    mp.setattr(db_client, "get_connection", _gc)
    return conn


def test_本机组件把渲染镜像字段原样交给更新器(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from poc_pharma.shared import constant_agent as ca
    from poc_pharma.shared import release_manifest as rm
    (tmp_path / "pub.pem").write_bytes(b"x")
    monkeypatch.setenv("FF_AUTO_UPDATE", "1")
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://c")
    monkeypatch.setenv("SOUL_TOKEN", "t")
    monkeypatch.setenv("SOUL_VERIFY_PUBKEY", str(tmp_path / "pub.pem"))

    class _R:
        status_code = 200

        @staticmethod
        def json() -> dict[str, Any]:
            return {"manifest": {}, "sig": "x"}

    import httpx
    monkeypatch.setattr(httpx, "get", lambda *a, **k: _R())
    monkeypatch.setattr(rm, "decide_update", lambda *a, **k: {"update": False, "reason": "same",
                                                                 "render_url": "https://c/r", "render_sha256": "r" * 64})
    d = asyncio.run(ca._cap_auto_update({}))
    assert d["render_url"] == "https://c/r" and d["render_sha256"] == "r" * 64


# ── ④ 出厂 ─────────────────────────────────────────────────────────────────────────────
# ── ⑤ 编排三份一致 ─────────────────────────────────────────────────────────────────────
def _compose_ok() -> bool:
    if not shutil.which("docker"):
        return False
    r = subprocess.run(["docker", "compose", "version", "--short"], capture_output=True, text=True)
    if r.returncode != 0:
        return False
    v = [int(x) for x in r.stdout.strip().lstrip("v").split(".")[:2]]
    return (v[0], v[1]) >= (2, 25)
