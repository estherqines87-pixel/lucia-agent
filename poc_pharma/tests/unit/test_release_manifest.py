"""发布清单签发/验签（远程自动更新安全核心）。

钉死三条安全铁律：①无有效签名拒绝 ②篡改必被识破 ③只升不降（防降级回滚攻击）。
用真 Ed25519 密钥对（signing.generate_keypair），不 mock 密码学。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import release_manifest as rm
from poc_pharma.sovereign_bridge import signing


@pytest.fixture()
def keys():
    priv, pub = signing.generate_keypair()
    return priv, pub


def _set_release(monkeypatch, version="1.3.26"):
    monkeypatch.setenv("RELEASE_VERSION", version)
    monkeypatch.setenv("RELEASE_IMAGE_URL_ARM64", "https://c/lucia-agent-1.3.26-arm64.tar.gz")
    monkeypatch.setenv("RELEASE_SHA256_ARM64", "abc123")
    monkeypatch.setenv("RELEASE_IMAGE_URL_AMD64", "https://c/lucia-agent-1.3.26-amd64.tar.gz")
    monkeypatch.setenv("RELEASE_SHA256_AMD64", "def456")
    # 不默认设 RELEASE_ISSUED_AT：新鲜度只在显式带 issued_at 时才校验（新鲜度测试各自设）。
    monkeypatch.delenv("RELEASE_ISSUED_AT", raising=False)


def test_版本解析与比较() -> None:
    assert rm.parse_version("1.3.26") == (1, 3, 26)
    assert rm.is_upgrade("1.3.25", "1.3.26") is True
    assert rm.is_upgrade("1.3.26", "1.3.26") is False          # 等于不升
    assert rm.is_upgrade("1.3.26", "1.3.25") is False          # 更低不升（防降级）


def test_签发_验签_往返(monkeypatch, keys) -> None:
    priv, pub = keys
    _set_release(monkeypatch)
    payload = rm.build_signed_manifest(priv)
    assert payload and "manifest" in payload and "sig" in payload
    m = rm.verify_manifest(payload, pub)
    assert m is not None and m["version"] == "1.3.26"


def test_核心_篡改清单验签必败(monkeypatch, keys) -> None:
    """★安全核心★：改了清单内容(如把版本/镜像地址换掉)→ 签名对不上 → 拒绝。"""
    priv, pub = keys
    _set_release(monkeypatch)
    payload = rm.build_signed_manifest(priv)
    payload["manifest"]["version"] = "9.9.9"                   # 攻击者篡改版本
    assert rm.verify_manifest(payload, pub) is None
    payload2 = rm.build_signed_manifest(priv)
    payload2["manifest"]["images"]["arm64"]["url"] = "https://evil/x.tar.gz"  # 换恶意镜像
    assert rm.verify_manifest(payload2, pub) is None


def test_核心_错误公钥_模拟中央签的验不过(monkeypatch, keys) -> None:
    """★防模拟中央★：别人用自己私钥签的清单，客户端内嵌 公钥验不过。"""
    priv, pub = keys
    evil_priv, _ = signing.generate_keypair()
    _set_release(monkeypatch)
    payload = rm.build_signed_manifest(evil_priv)              # 模拟中央用自己私钥签
    assert rm.verify_manifest(payload, pub) is None            # 用真 公钥验→拒


def test_无签名清单拒绝(keys) -> None:
    _, pub = keys
    assert rm.verify_manifest({"manifest": {"version": "1.3.26"}}, pub) is None
    assert rm.verify_manifest({}, pub) is None


def test_decide_update_只升不降(monkeypatch, keys) -> None:
    priv, pub = keys
    _set_release(monkeypatch, version="1.3.26")
    payload = rm.build_signed_manifest(priv)
    # 当前更旧 → 升级
    d = rm.decide_update("1.3.25", payload, pub, "arm64")
    assert d["update"] is True and d["version"] == "1.3.26" and "arm64" in d["url"]
    # 当前已是目标 → 不升
    assert rm.decide_update("1.3.26", payload, pub, "arm64")["update"] is False
    # 当前更新 → 不降（防回滚攻击重放旧签名）
    assert rm.decide_update("1.3.27", payload, pub, "arm64")["update"] is False


def test_decide_update_篡改被拦在升级前(monkeypatch, keys) -> None:
    priv, pub = keys
    _set_release(monkeypatch)
    payload = rm.build_signed_manifest(priv)
    payload["manifest"]["version"] = "9.9.9"                   # 篡改成高版本诱导升级
    d = rm.decide_update("1.3.25", payload, pub, "arm64")
    assert d["update"] is False and "验签" in d["reason"]      # 验签先挂，轮不到比版本


def test_未配版本_不发布(monkeypatch, keys) -> None:
    priv, _ = keys
    monkeypatch.delenv("RELEASE_VERSION", raising=False)
    assert rm.build_signed_manifest(priv) is None             # 中央没设目标→不发布


# ── F-E 整改：新鲜度 + 强制地板──
def test_清单过期_拒绝(monkeypatch, keys) -> None:
    """★防重放★：签名合法但清单太旧(issued_at 超龄)→ 拒绝(防重放数月前的合法签名)。"""
    priv, pub = keys
    _set_release(monkeypatch)
    monkeypatch.setenv("RELEASE_ISSUED_AT", "1000000000")     # 很旧
    monkeypatch.setenv("RELEASE_MAX_AGE_SEC", str(30 * 24 * 3600))
    payload = rm.build_signed_manifest(priv)
    d = rm.decide_update("1.3.25", payload, pub, "arm64", now_ts=2000000000.0)  # 十亿秒后
    assert d["update"] is False and "过期" in d["reason"]


def test_清单新鲜_放行(monkeypatch, keys) -> None:
    priv, pub = keys
    _set_release(monkeypatch)
    monkeypatch.setenv("RELEASE_ISSUED_AT", "1999999000")
    payload = rm.build_signed_manifest(priv)
    d = rm.decide_update("1.3.25", payload, pub, "arm64", now_ts=2000000000.0)  # 1000s 前=新鲜
    assert d["update"] is True


def test_强制地板_低于min标critical(monkeypatch, keys) -> None:
    """当前低于 min_version → critical=True（关键安全更新，供厂商强推）。"""
    priv, pub = keys
    _set_release(monkeypatch)
    monkeypatch.setenv("RELEASE_MIN_VERSION", "1.3.26")
    monkeypatch.delenv("RELEASE_ISSUED_AT", raising=False)
    payload = rm.build_signed_manifest(priv)
    d = rm.decide_update("1.3.20", payload, pub, "arm64")     # 远低于 min
    assert d["update"] is True and d.get("critical") is True
