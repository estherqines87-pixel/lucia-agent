"""令牌落库防泄(运营层#14c):哈希查询列+加密可读列,明文不再落库。

锁的契约:①加解密往返一致;②无钥匙(env 未配)=legacy 模式(enc 返回 None·dec 返回 None);
③坏密文解不出返回 None(不抛);④哈希稳定。懒迁移/端到端由全量套件与真库覆盖。
"""
from __future__ import annotations

from poc_pharma.shared import webauth


def test_hash_stable():
    h1 = webauth._gwtok_hash("qkit_abc")
    assert h1 == webauth._gwtok_hash("qkit_abc") and len(h1) == 64
    assert h1 != webauth._gwtok_hash("qkit_abd")


def test_enc_dec_roundtrip(monkeypatch):
    monkeypatch.setenv("GW_TOKEN_ENC_KEY", "test-key-material")
    blob = webauth._gwtok_enc("qkit_secret_token")
    assert blob and "qkit" not in blob                # 密文不含明文片段
    assert webauth._gwtok_dec(blob) == "qkit_secret_token"


def test_no_key_legacy_mode(monkeypatch):
    monkeypatch.delenv("GW_TOKEN_ENC_KEY", raising=False)
    assert webauth._gwtok_key() is None
    assert webauth._gwtok_enc("qkit_x") is None       # 未配钥匙→不加密(legacy 明文路)
    assert webauth._gwtok_dec("whatever") is None


def test_bad_ciphertext_returns_none(monkeypatch):
    monkeypatch.setenv("GW_TOKEN_ENC_KEY", "test-key-material")
    assert webauth._gwtok_dec("not-base64!!") is None
    assert webauth._gwtok_dec("") is None
    # 换钥匙后旧密文解不出(返回 None 不抛)——运维换钥匙须知
    blob = webauth._gwtok_enc("qkit_t")
    monkeypatch.setenv("GW_TOKEN_ENC_KEY", "different-key")
    assert webauth._gwtok_dec(blob) is None
