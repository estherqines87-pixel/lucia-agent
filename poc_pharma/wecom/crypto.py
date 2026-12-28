"""企业微信回调加解密——官方 WXBizMsgCrypt 协议的最小实现（零新依赖）。

协议要点（企业微信自建应用「接收消息」官方规范）：
- 签名：sha1(字典序拼接(token, timestamp, nonce, encrypt))，与 msg_signature 比对。
- AES：key = Base64Decode(EncodingAESKey + "=")（43 字符 → 32 字节），CBC 模式，iv = key[:16]。
- 明文结构：random(16B) + msg_len(4B 网络序) + msg + receiveid（receiveid=corpid，解密后必须校验）。
- PKCS7：块大小 32（企业微信自定义，非标准 16）。

安全：验签用常数时间比较；receiveid 不符即拒（防拿别家密文喂我们）。
"""
from __future__ import annotations

import base64
import hashlib
import secrets
import struct


class WecomCryptoError(Exception):
    """验签/解密失败（统一异常：调用方拒收该回调即可，不区分细节给攻击者）。"""


def signature(token: str, timestamp: str, nonce: str, encrypt: str) -> str:
    """官方签名算法：四段字典序排序后拼接取 sha1。"""
    items = sorted([token or "", timestamp or "", nonce or "", encrypt or ""])
    return hashlib.sha1("".join(items).encode()).hexdigest()  # noqa: S324 - 官方协议指定 sha1


def verify_signature(token: str, timestamp: str, nonce: str, encrypt: str, msg_signature: str) -> bool:
    """校验回调签名（常数时间比较）。"""
    if not msg_signature:
        return False
    return secrets.compare_digest(signature(token, timestamp, nonce, encrypt), msg_signature)


def _aes_key(encoding_aes_key: str) -> bytes:
    try:
        key = base64.b64decode((encoding_aes_key or "") + "=")
    except Exception as exc:  # noqa: BLE001
        raise WecomCryptoError("EncodingAESKey 非法") from exc
    if len(key) != 32:
        raise WecomCryptoError("EncodingAESKey 长度非法")
    return key


def decrypt(encrypt_b64: str, encoding_aes_key: str, corp_id: str) -> str:
    """解密回调密文 → 明文消息（XML 或 echostr）。corp_id 非空时校验 receiveid。"""
    key = _aes_key(encoding_aes_key)
    try:
        data = base64.b64decode(encrypt_b64 or "")
    except Exception as exc:  # noqa: BLE001
        raise WecomCryptoError("密文 base64 非法") from exc
    if not data or len(data) % 16 != 0:
        raise WecomCryptoError("密文长度非法")
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    dec = Cipher(algorithms.AES(key), modes.CBC(key[:16])).decryptor()
    plain = dec.update(data) + dec.finalize()
    pad = plain[-1]
    if not 1 <= pad <= 32 or len(plain) < pad + 20:
        raise WecomCryptoError("填充非法")
    plain = plain[:-pad]
    msg_len = struct.unpack(">I", plain[16:20])[0]
    if len(plain) < 20 + msg_len:
        raise WecomCryptoError("长度字段非法")
    try:
        msg = plain[20:20 + msg_len].decode("utf-8")
        receive_id = plain[20 + msg_len:].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WecomCryptoError("明文编码非法") from exc
    if corp_id and receive_id != corp_id:
        raise WecomCryptoError("receiveid 与 corpid 不符")
    return msg


def encrypt(msg: str, encoding_aes_key: str, corp_id: str) -> str:
    """加密明文 → 密文 base64（被动回复/测试回环用）。"""
    key = _aes_key(encoding_aes_key)
    raw = secrets.token_bytes(16) + struct.pack(">I", len(msg.encode())) + msg.encode() + corp_id.encode()
    pad = 32 - len(raw) % 32
    raw += bytes([pad]) * pad
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    enc = Cipher(algorithms.AES(key), modes.CBC(key[:16])).encryptor()
    return base64.b64encode(enc.update(raw) + enc.finalize()).decode()
