"""字段级静态加密（会话内容列级加密）。

无密钥→明文带标记+可读回；有密钥→密文不可读+可解回；丢/换密钥→占位不崩；裸文本原样返回。
"""
from __future__ import annotations

from poc_pharma.shared import field_crypto as fc


def _with_key(monkeypatch, key: str | None) -> None:
    if key is None:
        monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    else:
        monkeypatch.setenv("CONVO_ENC_KEY", key)
    fc._reset_for_test()


def test_无密钥_明文带标记且可读回(monkeypatch) -> None:
    _with_key(monkeypatch, None)
    blob = fc.encrypt("阿莫西林报价说明")
    assert blob.startswith("plain:")
    assert fc.encryption_on() is False
    assert fc.decrypt(blob) == "阿莫西林报价说明"


def test_有密钥_密文不可读且可解回(monkeypatch) -> None:
    from cryptography.fernet import Fernet
    key = Fernet.generate_key().decode()
    _with_key(monkeypatch, key)
    plain = "客户王总：下周要 200 盒"
    blob = fc.encrypt(plain)
    assert blob.startswith("enc:")
    assert plain not in blob               # 密文里读不到原文
    assert fc.encryption_on() is True
    assert fc.decrypt(blob) == plain


def test_加密后无密钥_解不开给占位(monkeypatch) -> None:
    from cryptography.fernet import Fernet
    key = Fernet.generate_key().decode()
    _with_key(monkeypatch, key)
    blob = fc.encrypt("机密")
    # 模拟 dump 泄露但没拿到密钥
    _with_key(monkeypatch, None)
    out = fc.decrypt(blob)
    assert "无法解密" in out and "机密" not in out


def test_换了密钥_解不开给占位不崩(monkeypatch) -> None:
    from cryptography.fernet import Fernet
    _with_key(monkeypatch, Fernet.generate_key().decode())
    blob = fc.encrypt("旧密钥内容")
    _with_key(monkeypatch, Fernet.generate_key().decode())   # 换一把
    out = fc.decrypt(blob)
    assert "失败" in out and "旧密钥内容" not in out


def test_裸文本_原样返回(monkeypatch) -> None:
    _with_key(monkeypatch, None)
    assert fc.decrypt("历史遗留没有前缀的文本") == "历史遗留没有前缀的文本"


def test_非法密钥_退化明文不崩(monkeypatch) -> None:
    _with_key(monkeypatch, "这不是合法的fernet密钥")
    blob = fc.encrypt("内容")
    assert blob.startswith("plain:")        # 退化明文
    assert fc.decrypt(blob) == "内容"
    assert fc.encryption_on() is False
