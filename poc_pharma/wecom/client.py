"""企业微信主动发送：access_token 缓存 + 私信文本（自动分段）。

- gettoken 官方 7200s 过期 → 内存缓存提前 5 分钟换新；并发取号用锁防击穿。
- 文本消息 content 官方上限 2048 字节（utf-8）→ 超长自动按字符边界切段连发，绝不静默截断。
- 全程 best-effort：网络/接口失败返回 False，绝不抛（少一条回复 ≠ 崩 webhook）。
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Any

_API = "https://qyapi.weixin.qq.com/cgi-bin"
_token_cache: dict[str, Any] = {"token": "", "exp": 0.0}
_token_lock: asyncio.Lock | None = None
# 官方上限 2048 字节；留余量给多段场景的段标（utf-8 中文 3 字节/字 ≈ 600 字/段）
_SEG_BYTES = 1800


def _im_count(kind: str) -> None:
    """接口健康计数（通道无关口径）：只计数·固定种类·不存原文；绝不影响调用本身。"""
    try:
        from poc_pharma.shared import im_health
        im_health.note("wecom", kind)
    except Exception:  # noqa: BLE001
        pass


def _lock() -> asyncio.Lock:
    global _token_lock
    if _token_lock is None:
        _token_lock = asyncio.Lock()
    return _token_lock


async def _access_token() -> str:
    """取 access_token（缓存优先）。取不到返回空串。"""
    now = time.time()
    if _token_cache["token"] and now < _token_cache["exp"]:
        return str(_token_cache["token"])
    async with _lock():
        if _token_cache["token"] and time.time() < _token_cache["exp"]:  # 双检：等锁期间别人已换好
            return str(_token_cache["token"])
        corp_id = os.getenv("WECOM_CORP_ID", "").strip()
        secret = os.getenv("WECOM_APP_SECRET", "").strip()
        if not corp_id or not secret:
            return ""
        try:
            import httpx
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.get(f"{_API}/gettoken", params={"corpid": corp_id, "corpsecret": secret})
                d = r.json() or {}
            if d.get("errcode", -1) != 0:
                print(f"[wecom] gettoken 失败(忽略): errcode={d.get('errcode')}")
                _im_count("token_fail")
                return ""
            _token_cache["token"] = d.get("access_token", "")
            _token_cache["exp"] = time.time() + int(d.get("expires_in", 7200)) - 300
            return str(_token_cache["token"])
        except Exception as exc:  # noqa: BLE001
            print(f"[wecom] gettoken 异常(忽略): {type(exc).__name__}")
            _im_count("token_fail")
            return ""


def split_text(text: str, seg_bytes: int = _SEG_BYTES) -> list[str]:
    """按 utf-8 字节上限切段（字符边界），空文本 → []。"""
    text = (text or "").strip()
    if not text:
        return []
    segs: list[str] = []
    buf: list[str] = []
    size = 0
    for ch in text:
        b = len(ch.encode("utf-8"))
        if size + b > seg_bytes and buf:
            segs.append("".join(buf))
            buf, size = [], 0
        buf.append(ch)
        size += b
    if buf:
        segs.append("".join(buf))
    return segs


async def send_text(userid: str, text: str) -> bool:
    """私信文本给企业微信成员（超长自动分段）。任一段失败 → False（已发出去的段不撤）。"""
    userid = (userid or "").strip()
    segs = split_text(text)
    if not userid or not segs:
        return False
    token = await _access_token()
    agent_id = os.getenv("WECOM_AGENT_ID", "").strip()
    if not token or not agent_id:
        return False
    try:
        import httpx
        async with httpx.AsyncClient(timeout=15) as c:
            for seg in segs:
                r = await c.post(f"{_API}/message/send", params={"access_token": token},
                                 json={"touser": userid, "msgtype": "text",
                                       "agentid": int(agent_id), "text": {"content": seg}})
                d = r.json() or {}
                if d.get("errcode", -1) != 0:
                    # 40014/42001=token 失效：清缓存换新号重试一次这段
                    if d.get("errcode") in (40014, 42001):
                        _token_cache["token"], _token_cache["exp"] = "", 0.0
                        token = await _access_token()
                        if token:
                            r2 = await c.post(f"{_API}/message/send", params={"access_token": token},
                                              json={"touser": userid, "msgtype": "text",
                                                    "agentid": int(agent_id), "text": {"content": seg}})
                            if (r2.json() or {}).get("errcode", -1) == 0:
                                continue
                    print(f"[wecom] 发送失败(忽略): errcode={d.get('errcode')}")
                    _im_count("send_fail")
                    return False
        _im_count("ok_call")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[wecom] 发送异常(忽略): {type(exc).__name__}")
        _im_count("send_fail")
        return False


async def send_file(userid: str, name: str, data: bytes, mime: str = "") -> bool:
    """把本机生成的文件发给企业微信成员：先传临时素材（media/upload·图片≤10MB 走图片消息，其余≤20MB 走文件消息），
    再私信发。任一步失败 → False（调用方改发「去网页版下载」提示），绝不抛。"""
    userid = (userid or "").strip()
    if not userid or not data:
        return False
    is_img = (mime or "") in ("image/jpeg", "image/png") and len(data) <= 10 * 1024 * 1024
    if not is_img and len(data) > 20 * 1024 * 1024:
        return False
    typ = "image" if is_img else "file"
    token = await _access_token()
    agent_id = os.getenv("WECOM_AGENT_ID", "").strip()
    if not token or not agent_id:
        return False
    try:
        import httpx
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(f"{_API}/media/upload", params={"access_token": token, "type": typ},
                             files={"media": (name or "file", data, mime or "application/octet-stream")})
            d = r.json() or {}
            media_id = str(d.get("media_id") or "")
            if d.get("errcode", 0) != 0 or not media_id:
                print(f"[wecom] 上传素材失败(忽略): errcode={d.get('errcode')}")
                _im_count("send_fail")
                return False
            r2 = await c.post(f"{_API}/message/send", params={"access_token": token},
                              json={"touser": userid, "msgtype": typ, "agentid": int(agent_id),
                                    typ: {"media_id": media_id}})
            d2 = r2.json() or {}
            if d2.get("errcode", -1) != 0:
                print(f"[wecom] 发送文件失败(忽略): errcode={d2.get('errcode')}")
                _im_count("send_fail")
                return False
        _im_count("ok_call")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[wecom] 发送文件异常(忽略): {type(exc).__name__}")
        _im_count("send_fail")
        return False


_MEDIA_MAX = int(os.getenv("WECOM_MEDIA_MAX_MB", "100")) * 1024 * 1024


async def download_media(media_id: str) -> tuple[bytes, str]:
    """下载用户发来的图片/语音/视频/文件（临时素材·3 天有效）→ (字节, 文件名)。失败 → (b"", "")。"""
    token = await _access_token()
    if not token or not media_id:
        return b"", ""
    try:
        import re as _re

        import httpx
        async with httpx.AsyncClient(timeout=120) as c:
            r = await c.get(f"{_API}/media/get", params={"access_token": token, "media_id": media_id})
        ctype = r.headers.get("content-type", "")
        if r.status_code != 200 or "json" in ctype or "text/plain" in ctype:
            print(f"[wecom] 下载素材失败(忽略): status={r.status_code}")
            return b"", ""
        if len(r.content) > _MEDIA_MAX:
            return b"", ""
        disp = r.headers.get("content-disposition", "")
        m = _re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', disp)
        name = ""
        if m:
            from urllib.parse import unquote
            name = unquote(m.group(1)).strip().replace("/", "_")
        return r.content, name
    except Exception as exc:  # noqa: BLE001
        print(f"[wecom] 下载素材异常(忽略): {type(exc).__name__}")
        return b"", ""
