"""字段级静态加密（会话历史库 L1 内容加密）。

用途：把要落 Postgres 的敏感文本（当前=聊天原文）在**写入前加密、读取时解密**，即使
数据库 dump 泄露、没有密钥也读不出内容。对称 AEAD（Fernet，复用已有 cryptography 依赖）。

密钥纪律（价格红线同级——丢钥=永久打不开，已知情）：
- 密钥从环境变量 `CONVO_ENC_KEY` 读（Fernet key，44 字符 urlsafe base64）。
- **密钥只在 .env / 运行时环境里，绝不进数据库、绝不进备份包**——这样 DB dump 泄露也解不开。
- 生成一把：`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
- **丢了 CONVO_ENC_KEY = 已加密的历史会话永久无法解密**。请把它和数据库备份**分开**另存。

向后兼容 / 渐进式：
- 没配密钥 → 退化成**明文存**（带 `plain:` 前缀标记）+ 启动时打一次醒目告警。开发/测试零依赖可跑；
  生产忘配密钥也不丢数据（只是没加密）——但会一直告警提醒补上。
- 配了密钥 → 新写入加密（`enc:` 前缀）。老的 `plain:` 行仍可读（解密函数识别前缀）。
- 故 dev 跑通后，生产补上 CONVO_ENC_KEY 即自动开始加密，平滑无迁移。
"""
from __future__ import annotations

import os
from typing import Any

_PLAIN = "plain:v1:"   # 未加密（无密钥时的退化标记）
_ENC = "enc:v1:"       # Fernet 加密
_warned = False
_fernet_cache: Any | None = None
_fernet_resolved = False


def _fernet() -> Any | None:
    """惰性造 Fernet；CONVO_ENC_KEY 未配/非法 → None（退化明文）。结果缓存（含 None）。"""
    global _fernet_cache, _fernet_resolved
    if _fernet_resolved:
        return _fernet_cache
    _fernet_resolved = True
    key = os.getenv("CONVO_ENC_KEY", "").strip()
    if not key:
        _fernet_cache = None
        return None
    try:
        from cryptography.fernet import Fernet
        _fernet_cache = Fernet(key.encode())
    except Exception as e:  # noqa: BLE001 非法密钥 → 退化明文（绝不因密钥配错而崩主流程）
        print(f"[field_crypto] ⚠️ CONVO_ENC_KEY 非法({type(e).__name__})，会话内容将以明文存储，请检查密钥格式")
        _fernet_cache = None
    return _fernet_cache


def encryption_on() -> bool:
    """当前是否真在加密（配了合法密钥）。供健康检查/告警用。"""
    return _fernet() is not None


def _warn_once() -> None:
    global _warned
    if _warned:
        return
    _warned = True
    print("[field_crypto] ⚠️ 未配置 CONVO_ENC_KEY —— 会话历史以**明文**存储（未加密）。"
          "生产环境请配置密钥：python -c \"from cryptography.fernet import Fernet; "
          "print(Fernet.generate_key().decode())\" 写入 .env CONVO_ENC_KEY=，并与备份分开另存。")


def encrypt(text: str) -> str:
    """加密一段文本供入库。无密钥 → 明文带 `plain:` 前缀（并告警一次）。"""
    s = text or ""
    f = _fernet()
    if f is None:
        _warn_once()
        return _PLAIN + s
    try:
        return _ENC + f.encrypt(s.encode("utf-8")).decode("ascii")
    except Exception:  # noqa: BLE001 加密失败绝不丢数据 → 退化明文（极少见）
        return _PLAIN + s


def decrypt(blob: str) -> str:
    """解密入库的内容。识别前缀：明文直接返回；加密则解；无密钥却遇加密 → 占位提示。"""
    b = blob or ""
    if b.startswith(_PLAIN):
        return b[len(_PLAIN):]
    if b.startswith(_ENC):
        f = _fernet()
        if f is None:
            return "（此消息已加密，缺少 CONVO_ENC_KEY 无法解密）"
        try:
            return f.decrypt(b[len(_ENC):].encode("ascii")).decode("utf-8")
        except Exception:  # noqa: BLE001 密钥换了/数据损坏
            return "（此消息解密失败，密钥可能已变更）"
    return b  # 无前缀：历史/裸文本，原样返回


def subkey(purpose: str) -> bytes | None:
    """从 CONVO_ENC_KEY 派生一把**专用**的 32 字节子钥匙（HKDF-SHA256·info 带用途名）。

    给要自己做 AES-GCM 的场合用（如对话上传原件的分块加密·shared/upload_vault）：钥匙来源与本模块同一把，
    但不同用途互相独立（拿到一把子钥匙推不出主钥匙、也推不出别的用途的子钥匙）。
    没配 / 格式不对（不是 44 字符 urlsafe base64 的 32 字节）→ None（调用方据此「不存」，不退化明文）。
    每次现读环境变量（不缓存）：换钥匙后重启进程即生效。"""
    key = os.getenv("CONVO_ENC_KEY", "").strip()
    if not key or not purpose:
        return None
    try:
        import base64
        raw = base64.urlsafe_b64decode(key.encode("ascii"))
    except Exception:  # noqa: BLE001 非法密钥 → 当作没配
        return None
    if len(raw) != 32:
        return None
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                info=b"lucia-field-crypto-subkey:" + purpose.encode("utf-8")).derive(raw)


def _reset_for_test() -> None:
    """测试用：清缓存，让 monkeypatch 的 CONVO_ENC_KEY 重新生效。"""
    global _fernet_cache, _fernet_resolved, _warned
    _fernet_cache, _fernet_resolved, _warned = None, False, False
