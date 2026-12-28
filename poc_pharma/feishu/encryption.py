"""飞书事件加密 + 签名校验（可选增强）。

在现有 verification token + prod fail-closed 之上**叠加**飞书的加密推送+签名校验
（防重放、防载荷篡改）。完全可选：
- 未配 FEISHU_ENCRYPT_KEYS → 全部旁路，行为=现状（token+fail-closed）。
- 配了 → 收到的加密事件(body 含 encrypt)用它 AES 解密；带 X-Lark-Signature 的请求验签。

**多 bot**：本项目 5 个 app 各有独立 Encrypt Key。加密事件解密前无法知道是哪个 app
（app_id 在密文里），所以**依次试每个 key**——对的那个能解开（错 key 触发 PKCS7 校验失败）。
签名校验同理：任一 key 算出的签名匹配即通过。

启用步骤：每个 app 在飞书开放平台→事件订阅→「加密策略」设 Encrypt Key，把 5 个串逗号拼进 .env 的 FEISHU_ENCRYPT_KEYS，
重建 main 即生效。

解密复用 lark-oapi SDK 的 AESCipher（不自己写 AES、不加依赖）。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from typing import Any


def encrypt_keys() -> list[str]:
    """配置的 Encrypt Key 列表（逗号分隔，对应多个 app）；空=未启用加密模式。

    兼容旧单 key 变量名 FEISHU_ENCRYPT_KEY。
    """
    raw = os.getenv("FEISHU_ENCRYPT_KEYS", "") or os.getenv("FEISHU_ENCRYPT_KEY", "")
    return [k.strip() for k in raw.split(",") if k.strip()]


def enabled() -> bool:
    """是否启用加密/验签模式（配了至少一个 Encrypt Key）。"""
    return bool(encrypt_keys())


def verify_signature(timestamp: str, nonce: str, raw_body: bytes, signature: str) -> bool:
    """X-Lark-Signature 校验：任一 key 算出的 SHA256(timestamp+nonce+key+body)==signature 即通过。

    未配 key → True（不启用，交给 token 校验）。算法对齐 lark-oapi dispatcher。
    """
    keys = encrypt_keys()
    if not keys:
        return True
    for key in keys:
        if signature_ok(timestamp, nonce, raw_body, signature, key):
            return True
    return False


def signature_ok(timestamp: str, nonce: str, raw_body: bytes, signature: str, key: str) -> bool:
    """用指定的一把 Encrypt Key 验 X-Lark-Signature。常量时间按字节比较；非 ASCII / 非字符串 → 不匹配（绝不抛）。"""
    try:
        bs = (str(timestamp) + str(nonce) + str(key)).encode("utf-8") + bytes(raw_body or b"")
        want = hashlib.sha256(bs).hexdigest().encode("ascii")
        return hmac.compare_digest(want, str(signature or "").encode("utf-8", "surrogatepass"))
    except Exception:  # noqa: BLE001
        return False


def maybe_decrypt(body: dict[str, Any]) -> dict[str, Any]:
    """body 含 encrypt 字段（飞书加密推送）→ 依次试每个 key 解密成真 body；无 encrypt 则原样。

    配了 key 才能解；收到 encrypt 却没配 → 抛（飞书开了加密但服务端没配，必须暴露）。
    所有 key 都解不开 → 抛（密文损坏 / key 不对）。
    """
    if "encrypt" not in body:
        return body
    keys = encrypt_keys()
    if not keys:
        raise ValueError("收到加密事件但未配置 FEISHU_ENCRYPT_KEYS")
    from lark_oapi.core.utils.decryptor import AESCipher

    last_err: Exception | None = None
    for key in keys:
        try:
            return json.loads(AESCipher(key).decrypt_str(body["encrypt"]))
        except Exception as exc:  # noqa: BLE001 - 错 key 必失败,试下一个
            last_err = exc
    raise ValueError(f"所有 Encrypt Key({len(keys)} 个)都解不开此加密事件: {last_err}")
