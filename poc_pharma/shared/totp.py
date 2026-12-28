"""TOTP 二次验证算法（之一）。

RFC 4226（HOTP）+ RFC 6238（TOTP）**纯标准库**实现：hmac / hashlib / struct / base64，不加任何依赖。
与 Google Authenticator / Microsoft Authenticator / 1Password 等验证器兼容（SHA1 · 6 位 · 30 秒一步）。

本模块只做算法与编码，不碰数据库/会话——账户层（密钥加密落库·恢复码·锁定·防重放）在 shared/second_factor。
向量核对：RFC 6238 附录 B（密钥 "12345678901234567890"·8 位·SHA1）在 tests/unit/test_v1102_totp_stepup 锁住。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import struct
import time
from urllib.parse import quote

STEP = 30
DIGITS = 6
ISSUER = "Lucia"
# 恢复码字母表：去掉易混的 0/O/1/I/L（与企业邀请码同一套）
_RECOVERY_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_NON_ALNUM = re.compile(r"[^A-Z0-9]")


# ── 密钥 ────────────────────────────────────────────────────────────────────
def generate_secret(nbytes: int = 20) -> str:
    """随机密钥 → Base32（无 = 填充·验证器 App「手动输入」要的就是这一串）。20 字节=RFC 推荐的 160 位。"""
    return base64.b32encode(secrets.token_bytes(nbytes)).decode("ascii").rstrip("=")


def normalize_secret(secret: str) -> str:
    """去空格/横线、大写（人手抄的密钥也认）。"""
    return re.sub(r"[\s\-]", "", secret or "").upper()


def _key(secret_b32: str) -> bytes:
    s = normalize_secret(secret_b32)
    pad = (-len(s)) % 8
    return base64.b32decode(s + "=" * pad, casefold=True)


# ── HOTP / TOTP ─────────────────────────────────────────────────────────────
def hotp(secret_b32: str, counter: int, digits: int = DIGITS, algo: str = "sha1") -> str:
    """RFC 4226：HMAC(密钥, 计数器) → 动态截断 → 取模 10^digits → 左补零。"""
    msg = struct.pack(">Q", int(counter))
    dig = hmac.new(_key(secret_b32), msg, getattr(hashlib, algo)).digest()
    off = dig[-1] & 0x0F
    code = (struct.unpack(">I", dig[off:off + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def counter_at(ts: float | None = None, step: int = STEP) -> int:
    """时间 → 第几步（30 秒一步）。"""
    return int((time.time() if ts is None else ts) // step)


def totp(secret_b32: str, ts: float | None = None, step: int = STEP, digits: int = DIGITS,
         algo: str = "sha1") -> str:
    """RFC 6238：此刻（或指定时刻）的验证码。"""
    return hotp(secret_b32, counter_at(ts, step), digits, algo)


def normalize_code(code: str) -> str:
    """只留数字（人会打「123 456」「123-456」）。"""
    return re.sub(r"\D", "", code or "")


def verify(secret_b32: str, code: str, ts: float | None = None, window: int = 1, step: int = STEP,
           digits: int = DIGITS) -> int | None:
    """验码：允许 ±window 步（默认 ±1=前后各 30 秒·容时钟偏差）。
    对上 → 返回对上的那一步（调用方据此防重放：同一步的码不许用第二次）；对不上 → None。常数时间比对。"""
    c = normalize_code(code)
    if len(c) != digits:
        return None
    base = counter_at(ts, step)
    hit: int | None = None
    for d in range(-window, window + 1):
        if hmac.compare_digest(hotp(secret_b32, base + d, digits), c):
            hit = base + d   # 不提前 return：每步都比一遍，耗时与命中位置无关
    return hit


def otpauth_uri(secret_b32: str, account: str, issuer: str = ISSUER) -> str:
    """验证器 App 认的标准链接（Key URI Format）。不做二维码图——界面提示「在验证器 App 里选手动输入」。"""
    label = quote(f"{issuer}:{account}", safe="")
    return (f"otpauth://totp/{label}?secret={normalize_secret(secret_b32)}&issuer={quote(issuer, safe='')}"
            f"&algorithm=SHA1&digits={DIGITS}&period={STEP}")


def group_secret(secret_b32: str, size: int = 4) -> str:
    """手动输入时好抄：每 4 位一组空格分隔。"""
    s = normalize_secret(secret_b32)
    return " ".join(s[i:i + size] for i in range(0, len(s), size))


# ── 恢复码（一次性·只存哈希·只显示一次）────────────────────────────────────
def generate_recovery_codes(n: int = 8) -> list[str]:
    out: list[str] = []
    while len(out) < n:
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(8))
        if raw.isdigit():      # 全数字会被当成验证器码的形状（looks_like_recovery 认不出）→ 重抽
            continue
        code = f"{raw[:4]}-{raw[4:]}"
        if code not in out:
            out.append(code)
    return out


def normalize_recovery(code: str) -> str:
    return _NON_ALNUM.sub("", (code or "").upper())


def hash_recovery(code: str) -> str:
    """恢复码只存哈希（库被拖走也换不出码）；带固定前缀防与其它哈希表撞用。"""
    return hashlib.sha256(("qk-recovery:" + normalize_recovery(code)).encode()).hexdigest()


def looks_like_recovery(code: str) -> bool:
    """8 位字母数字（可带横线/空格）= 恢复码形状；6 位纯数字 = 验证器码。"""
    n = normalize_recovery(code)
    return len(n) == 8 and not n.isdigit()
