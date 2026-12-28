"""rx_filter 价格红线留痕 + 飞书加密/签名校验（可选增强）。

1. rx_filter 命中时 log_decision+指标留痕（价格红线文件只加留痕，判定逻辑不动）。
2. 飞书加密：配了 ENCRYPT_KEY 才启用——加密事件解密、签名校验；未配则全旁路（保持现状）。
"""

from __future__ import annotations

import hashlib
import json

import pytest

# ---------------- 1. rx_filter 价格红线留痕（逻辑不变 + 命中留痕） ----------------


def test_rx_filter_命中_替换且留痕(monkeypatch) -> None:
    from poc_pharma.shared import rx_filter

    logged: list[str] = []
    inc: list[int] = []
    monkeypatch.setattr("poc_pharma.shared.observability.log_decision",
                        lambda ev, **k: logged.append(ev))

    class _M:
        def inc(self) -> None:
            inc.append(1)
    monkeypatch.setattr("poc_pharma.shared.metrics.RX_FILTER_HITS", _M())

    # 处方药标记 + 含价 → 替换为安全话术（逻辑不变）+ 留痕
    out = rx_filter.filter_rx_price("阿莫西林 ¥3.5/盒", "is_prescription compliance_note")
    assert out == rx_filter._RX_SAFE_REPLY            # 判定/替换逻辑零回归
    assert "rx_price_filtered" in logged              # 命中留痕（可追溯）
    assert inc == [1]                                 # 指标 +1


def test_rx_filter_未命中_不留痕不改(monkeypatch) -> None:
    from poc_pharma.shared import rx_filter

    logged: list[str] = []
    monkeypatch.setattr("poc_pharma.shared.observability.log_decision",
                        lambda ev, **k: logged.append(ev))
    # OTC 含价但无 Rx 标记 → 原样放行、不留痕
    out = rx_filter.filter_rx_price("维生素C片 ¥12/瓶", "")
    assert out == "维生素C片 ¥12/瓶" and not logged


def test_rx_filter_留痕异常_不影响过滤(monkeypatch) -> None:
    """留痕(log_decision/指标)抛异常也绝不能影响价格红线替换。"""
    from poc_pharma.shared import rx_filter

    def _boom(*a, **k):
        raise RuntimeError("观测炸了")
    monkeypatch.setattr("poc_pharma.shared.observability.log_decision", _boom)
    out = rx_filter.filter_rx_price("阿莫西林 ¥3.5", "is_prescription")
    assert out == rx_filter._RX_SAFE_REPLY            # 留痕炸了，价格红线照样替换


# ---------------- 2. 飞书加密/签名（可选增强） ----------------


def test_未配ENCRYPT_KEY_全旁路(monkeypatch) -> None:
    from poc_pharma.feishu import encryption

    monkeypatch.delenv("FEISHU_ENCRYPT_KEY", raising=False)
    monkeypatch.delenv("FEISHU_ENCRYPT_KEYS", raising=False)
    assert encryption.enabled() is False
    assert encryption.verify_signature("t", "n", b"body", "anysig") is True   # 未配=不校验
    assert encryption.maybe_decrypt({"type": "x"}) == {"type": "x"}           # 无 encrypt 原样


def test_多key_试解密_第N个key能解开(monkeypatch) -> None:
    """5 个 app 各自 key：解密前不知是哪个 app，依次试，对的能解开（多 bot 关键）。"""
    import base64

    from Crypto.Cipher import AES

    from poc_pharma.feishu import encryption

    # 配 3 个 key，用第 3 个加密 → maybe_decrypt 应试到第 3 个解开
    monkeypatch.setenv("FEISHU_ENCRYPT_KEYS", "wrongA,wrongB,realKey3")
    digest = hashlib.sha256(b"realKey3").digest()
    iv = b"\0" * 16
    data = json.dumps({"app": "aria", "ok": 1}).encode()
    data += bytes([16 - len(data) % 16]) * (16 - len(data) % 16)
    enc = base64.b64encode(iv + AES.new(digest, AES.MODE_CBC, iv).encrypt(data)).decode()
    out = encryption.maybe_decrypt({"encrypt": enc})
    assert out["app"] == "aria"
    # 验签：用第 2 个 key 算签名，verify 试到第 2 个通过
    raw, ts, nonce = b'{"x":1}', "1700000000", "n1"
    sig2 = hashlib.sha256((ts + nonce + "wrongB").encode() + raw).hexdigest()
    assert encryption.verify_signature(ts, nonce, raw, sig2) is True
    assert encryption.verify_signature(ts, nonce, raw, "nope") is False


def test_验签_配key后正确签名通过_错误拒(monkeypatch) -> None:
    from poc_pharma.feishu import encryption

    monkeypatch.delenv("FEISHU_ENCRYPT_KEY", raising=False)
    monkeypatch.setenv("FEISHU_ENCRYPT_KEYS", "mykey123")  # 复数,和 encrypt_keys 优先级一致
    raw, ts, nonce = b'{"a":1}', "1700000000", "abc"
    good = hashlib.sha256((ts + nonce + "mykey123").encode() + raw).hexdigest()
    assert encryption.verify_signature(ts, nonce, raw, good) is True
    assert encryption.verify_signature(ts, nonce, raw, "deadbeef") is False


def test_解密_往返(monkeypatch) -> None:
    """用 SDK 的 AESCipher 加密一段再走 maybe_decrypt 解，验证往返一致。"""
    import base64

    from lark_oapi.core.utils.decryptor import AESCipher

    from poc_pharma.feishu import encryption

    monkeypatch.delenv("FEISHU_ENCRYPT_KEY", raising=False)
    monkeypatch.setenv("FEISHU_ENCRYPT_KEYS", "k-secret")
    payload = {"type": "url_verification", "challenge": "xyz", "token": "tk"}
    # 用同算法加密（SDK 只给了解密，这里手工 AES-CBC 加密造测试密文）
    from Crypto.Cipher import AES
    digest = hashlib.sha256(b"k-secret").digest()
    iv = b"\0" * 16
    data = json.dumps(payload).encode()
    pad = 16 - len(data) % 16
    data += bytes([pad]) * pad
    enc = base64.b64encode(iv + AES.new(digest, AES.MODE_CBC, iv).encrypt(data)).decode()
    # 自检：SDK 能解
    assert json.loads(AESCipher("k-secret").decrypt_str(enc))["challenge"] == "xyz"
    # maybe_decrypt 解密加密事件
    out = encryption.maybe_decrypt({"encrypt": enc})
    assert out["challenge"] == "xyz" and out["type"] == "url_verification"


def test_收到加密但未配key_抛(monkeypatch) -> None:
    from poc_pharma.feishu import encryption

    monkeypatch.delenv("FEISHU_ENCRYPT_KEY", raising=False)
    monkeypatch.delenv("FEISHU_ENCRYPT_KEYS", raising=False)  # 两个都清才是真"未配"
    with pytest.raises(ValueError, match="ENCRYPT_KEY"):
        encryption.maybe_decrypt({"encrypt": "somecipher"})
