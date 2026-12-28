"""知识包数字签名工具 - Ed25519
========================================
设计原则:
- 私钥【不能】放在客户软件里（只在本地保留）
- 公钥【嵌入】客户软件（用于验签）
- 知识包YAML签名 = Ed25519(私钥, 知识包内容+版本+时间)
- 客户加载知识包时验签 → 失败拒绝加载

工程实现：
- 生成密钥对: generate_keypair() (一次性运行)
- 签名: sign_jinnang(私钥, 内容) → base64签名
- 验签: verify_signature(公钥, 内容, 签名) → bool
"""
from __future__ import annotations

import base64
import json

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
    load_pem_public_key,
)


def generate_keypair() -> tuple[bytes, bytes]:
    """生成 Ed25519 密钥对（一次性运行）
    Returns:
        (private_key_pem_bytes, public_key_pem_bytes)
    """
    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=Encoding.PEM,
        format=PrivateFormat.PKCS8,
        encryption_algorithm=NoEncryption(),
    )
    public_key = private_key.public_key()
    public_pem = public_key.public_bytes(
        encoding=Encoding.PEM,
        format=PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


def load_private_key(pem_bytes: bytes) -> Ed25519PrivateKey:
    """从 PEM 字节加载私钥"""
    key = load_pem_private_key(pem_bytes, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("不是 Ed25519 私钥")
    return key


def load_public_key(pem_bytes: bytes) -> Ed25519PublicKey:
    """从 PEM 字节加载公钥"""
    key = load_pem_public_key(pem_bytes)
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("不是 Ed25519 公钥")
    return key


def sign_content(private_key_pem: bytes, content: str) -> str:
    """用私钥签名内容
    Returns: base64 编码的签名字符串
    """
    private_key = load_private_key(private_key_pem)
    signature_bytes = private_key.sign(content.encode("utf-8"))
    return base64.b64encode(signature_bytes).decode("ascii")


def verify_signature(public_key_pem: bytes, content: str, signature_b64: str) -> bool:
    """用公钥校验签名
    Returns: True=签名有效，False=签名无效或被篡改
    """
    try:
        public_key = load_public_key(public_key_pem)
        signature_bytes = base64.b64decode(signature_b64)
        public_key.verify(signature_bytes, content.encode("utf-8"))
        return True
    except Exception:
        return False


def _stringify_keys(o: object) -> object:
    """递归把所有 dict 键转成字符串。否则若 YAML 出现数字/布尔键（1:/on:/yes:），中央按原类型
    数字序排、客户端经 JSON 往返后按字符串序排 → 规范串分歧 → 合法签名被误拒。两侧统一成字符串序。"""
    if isinstance(o, dict):
        return {str(k): _stringify_keys(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_stringify_keys(x) for x in o]
    return o


def canonical_jinnang(merged: dict) -> str:
    """人设配置下发签名用的规范串：键全转字符串 + 排序 + 紧凑分隔。中央签发与客户端验签两侧必须一字不差，用来防"模拟中央"（
    MITM/伪造网关）：伪造方没有 私钥，签不出客户端内嵌公钥能验过的签名。"""
    return json.dumps(_stringify_keys(merged), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def make_signed_content(universal_yaml: str, industry_yaml: str, store_yaml: str,
                         version: str, signed_at: str) -> str:
    """生成待签名的标准化内容
    所有客户端 + 必须用同样的拼装规则，否则验签必失败
    """
    return "\n---SOVEREIGN_SEPARATOR---\n".join([
        f"VERSION:{version}",
        f"SIGNED_AT:{signed_at}",
        f"UNIVERSAL:{universal_yaml}",
        f"INDUSTRY:{industry_yaml}",
        f"STORE:{store_yaml}",
    ])
