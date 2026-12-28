"""测试用：现生成 RSA 钥匙、自己签 Cloudflare Access 形状的 JWT、把网关取证书那一步换成假的（零真网络）。

只给 test_v1113_admin_cf_jwt.py / test_v1102_doors_u3.py 用。
"""
from __future__ import annotations

import base64
import functools
import json
import time
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

TEAM = "https://lucia-test.cloudflareaccess.com"
AUD = "aud-tag-0123456789abcdef0123456789abcdef0123456789abcdef01234567"
_DROP = object()
DROP = _DROP          # claims(nbf=DROP) → 不带这一项


@functools.lru_cache(maxsize=8)
def rsa_key(label: str = "k1", bits: int = 2048) -> rsa.RSAPrivateKey:
    """按标签缓存（一次测试会话里每个标签只生成一次·生成 2048 位要几十毫秒）。"""
    return rsa.generate_private_key(public_exponent=65537, key_size=bits)


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _int_b64u(n: int) -> str:
    return b64u(n.to_bytes((n.bit_length() + 7) // 8, "big"))


def jwk(kid: str, key: rsa.RSAPrivateKey) -> dict[str, Any]:
    pub = key.public_key().public_numbers()
    return {"kid": kid, "kty": "RSA", "alg": "RS256", "use": "sig", "e": _int_b64u(pub.e), "n": _int_b64u(pub.n)}


def jwks(*pairs: tuple[str, rsa.RSAPrivateKey]) -> dict[str, Any]:
    return {"keys": [jwk(kid, k) for kid, k in pairs], "public_cert": {}, "public_certs": []}


def claims(now: float | None = None, **over: Any) -> dict[str, Any]:
    t = int(time.time() if now is None else now)
    c: dict[str, Any] = {"aud": [AUD], "email": "ceo@example.com", "exp": t + 3600, "iat": t, "nbf": t,
                         "iss": TEAM, "type": "app", "sub": "00000000-0000-0000-0000-000000000000"}
    c.update(over)
    return {k: v for k, v in c.items() if v is not _DROP}


def sign(payload: dict[str, Any], key: rsa.RSAPrivateKey | None = None, kid: str = "k1",
         header: dict[str, Any] | None = None) -> str:
    h = {"alg": "RS256", "kid": kid, "typ": "JWT"} if header is None else header
    head = b64u(json.dumps(h, separators=(",", ":")).encode())
    body = b64u(json.dumps(payload, separators=(",", ":")).encode())
    signing_input = f"{head}.{body}".encode("ascii")
    sig = (key or rsa_key("k1")).sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{body}.{b64u(sig)}"


class FakeCerts:
    """替换 admin_cf._fetch_jwks：按顺序回 JWKS（None=这一次取失败），记下每次被调用时的 team。"""

    def __init__(self, *responses: Any, delay: float = 0.0) -> None:
        self.responses = list(responses)
        self.calls: list[str] = []
        self.delay = delay

    async def __call__(self, team: str) -> Any:
        import asyncio
        self.calls.append(team)
        if self.delay:
            await asyncio.sleep(self.delay)
        if not self.responses:
            return None
        return self.responses[0] if len(self.responses) == 1 else self.responses.pop(0)
