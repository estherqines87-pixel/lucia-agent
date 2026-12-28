"""自动发布用的「平台能拉到的媒体地址」。

Instagram / Threads 的发布接口只收公网 https 地址（平台服务器自己来拉）；Facebook 主页可以直接传二进制，不用这里。
优先级：
1. **客户机自己的公网地址**（PUBLIC_BASE_URL·与 Telegram 回调同一个）→ 本机签名地址 `/pubmedia/{签名}/{文件名}`：
   - 签名 = HMAC（企业 + 草稿 + 文件名 + 到期时刻 + 一次性编号），**15 分钟过期**；
   - 一次发布结束（成功或失败）立刻作废（删掉一次性编号）；
   - 端点只放行「已批准、正在发布（或某个平台还在处理中/结果未知、发布会话特意留着地址）、内容指纹与审批时一致」的
     草稿里**已登记**的文件（content_store.referenced_files），其余一律 404（与「不存在」同口径）。
2. 没有公网地址 → **中央临时中转**（gateway/media_relay.py）：用实例令牌把文件推到中央，中央给签名地址；
   发布结束立刻通知中央删除，中央 2 小时兜底删除（另有下载次数上限）。
两条都不通 → 不发，结果写清原因（不会卡住、不会假装发出去）。
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.responses import FileResponse, Response

from poc_pharma.channels import base

router = APIRouter()

SIGN_TTL = 900                       # 签名地址 15 分钟过期
# 中央中转单个文件上限：Cloudflare 单请求 100MB → 95MB；与中央 media_relay.MAX_BYTES、网关中间件精确路径额度同一个数
RELAY_MAX_BYTES = max(1, base.env_int("PUBLISH_RELAY_MAX_MB", 95)) * 1024 * 1024
# 中转没给地址的原因类别（MediaSession.error）："" = 平台取不到素材（原口径）；下面两类要和它分开说
RELAY_TOO_LARGE = "relay_too_large"      # 文件超过中转上限（客户机预检或中央回 413）
RELAY_BUSY = "relay_busy"                # 中转这会儿忙 / 本企业中转额度占满 / 中央磁盘紧（中央回 429/507·稍后重新提交）
ROUTE = "/pubmedia"
_TOKEN = re.compile(r"^(\d{1,9})\.(\d{1,12})\.(\d{10,12})\.([A-Za-z0-9_-]{8,24})\.([A-Za-z0-9_-]{20,64})$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
MIME = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif",
        "mp4": "video/mp4", "mov": "video/quicktime"}
_LOCAL: dict[str, Any] = {"key": b""}


def public_base() -> str:
    v = base.env("PUBLIC_BASE_URL").rstrip("/")
    return v if v.startswith("https://") else ""


async def _key() -> bytes:
    """签名密钥：本机 Redis 里随机生成一次（SET NX）；Redis 不通 → 本进程随机一把（main 单进程足够）。"""
    try:
        r = await base.redis()
        cur = await r.get("pubmedia:key")
        if not cur:
            await r.set("pubmedia:key", secrets.token_urlsafe(32), nx=True)
            cur = await r.get("pubmedia:key")
        if cur:
            return str(cur).encode("utf-8")
    except Exception:  # noqa: BLE001
        pass
    if not _LOCAL["key"]:
        _LOCAL["key"] = secrets.token_bytes(32)
    return bytes(_LOCAL["key"])


def _mac(key: bytes, head: str, name: str) -> str:
    import base64
    d = hmac.new(key, f"{head}|{name}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(d).decode("ascii").rstrip("=")[:40]


async def sign_url(eid: int, draft_id: int, name: str, ttl: int = SIGN_TTL) -> tuple[str, str]:
    """→ (公网地址, 一次性编号)。没有公网地址 → ("", "")。"""
    pub = public_base()
    if not pub or not _NAME.match(name or ""):
        return "", ""
    nonce = secrets.token_urlsafe(9)
    exp = int(time.time()) + int(ttl)
    head = f"{int(eid)}.{int(draft_id)}.{exp}.{nonce}"
    await base.kv_set(f"pubmedia:live:{nonce}", f"{int(eid)}:{int(draft_id)}:{name}", int(ttl) + 60)
    return f"{pub}{ROUTE}/{head}.{_mac(await _key(), head, name)}/{name}", nonce


async def revoke(nonces: list[str]) -> None:
    for n in nonces:
        try:
            await base.kv_pop(f"pubmedia:live:{n}")
        except Exception:  # noqa: BLE001
            pass


async def verify(token: str, name: str) -> tuple[int, int] | None:
    """签名对、没过期、一次性编号还活着、文件名就是签名时那个 → (企业, 草稿)；否则 None。"""
    m = _TOKEN.match(token or "")
    if not m or not _NAME.match(name or "") or ".." in name:
        return None
    eid, did, exp, nonce, mac = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4), m.group(5)
    if exp < time.time():
        return None
    head = f"{eid}.{did}.{exp}.{nonce}"
    if not hmac.compare_digest(_mac(await _key(), head, name), mac):
        return None
    live = await base.kv_get(f"pubmedia:live:{nonce}")
    if live != f"{eid}:{did}:{name}":
        return None
    return eid, did


# 发布会话结束时特意保留签名地址的结果类别（TikTok 还在下载/审核 → 会话 close(keep=True)，不作废一次性编号）
KEEP_KINDS = frozenset({"tt_processing", "result_unknown"})
_SERVE_STATES = frozenset({"approved", "partially_published", "published", "failed"})


def _inflight(d: dict[str, Any]) -> bool:
    """这条草稿现在还允许平台来拉素材吗：发布中；或已批准过的、某个平台结果是「处理中/结果未知」（原来只认「发布中」，TikTok
    留着的签名地址在发布结束后实际都 404，留了等于没留）。"""
    if d.get("status") not in _SERVE_STATES:
        return False
    r = d.get("results") or {}
    if d.get("status") == "approved" and r.get("publishing"):
        return True
    c0 = r.get("channels")
    chans: dict[str, Any] = c0 if isinstance(c0, dict) else {}
    return any(isinstance(x, dict) and x.get("kind") in KEEP_KINDS for x in chans.values())


async def _serve(token: str, name: str) -> Any:
    from poc_pharma.shared import content_store as cs
    v = await verify(token, name)
    if v is None:
        return Response(status_code=404)
    eid, did = v
    try:
        d = await cs._backend.get(eid, did)
    except Exception:  # noqa: BLE001
        d = None
    # 只放行：（已批准 + 正在发布）或（平台还在拉素材：某个平台的结果是「处理中/结果未知」·发布会话特意留着签名地址）
    # + 内容指纹与审批锁定的一致 + 文件是这条草稿登记过的。签名地址本身还要没过期、一次性编号还活着（verify 已查）。
    if not d or not d.get("content_hash") or cs.content_hash(d) != d.get("content_hash") or not _inflight(d):
        return Response(status_code=404)
    p = cs.safe_file(eid, did, name, d)
    ext = name.rsplit(".", 1)[-1].lower()
    if p is None or ext not in MIME:
        return Response(status_code=404)
    return FileResponse(p, media_type=MIME[ext], headers={"Cache-Control": "no-store",
                                                          "X-Content-Type-Options": "nosniff",
                                                          "Referrer-Policy": "no-referrer"})


@router.get(ROUTE + "/{token}/{name}", include_in_schema=False)
async def pubmedia_get(token: str, name: str) -> Any:
    return await _serve(token, name)


@router.head(ROUTE + "/{token}/{name}", include_in_schema=False)
async def pubmedia_head(token: str, name: str) -> Any:
    return await _serve(token, name)


# ── 中央临时中转（客户机没有公网地址时）──────────────────────────────────────
async def _chunks(path: Path) -> AsyncIterator[bytes]:
    import asyncio
    with path.open("rb") as fh:
        while True:
            chunk = await asyncio.to_thread(fh.read, 1024 * 1024)
            if not chunk:
                break
            yield chunk


async def relay_upload(path: Path, mime: str) -> tuple[str, str]:
    """把文件推到中央临时中转 → (签名地址, 中转编号)；不可用/失败 → ("", "")。"""
    url, rid, _why = await _relay_post(path, mime)
    return url, rid


async def _relay_post(path: Path, mime: str) -> tuple[str, str, str]:
    """同 relay_upload，多回一个失败原因类别（RELAY_TOO_LARGE / RELAY_BUSY / "" = 其它）。"""
    from poc_pharma.channels.connect import broker_base
    from poc_pharma.shared.central_headers import instance_headers
    url = broker_base()
    if not url or mime not in ("image/jpeg", "image/png", "video/mp4", "video/quicktime"):
        return "", "", ""
    try:
        size = path.stat().st_size
    except OSError:
        return "", "", ""
    if size > RELAY_MAX_BYTES:      # 中央在 Cloudflare 后面：免费/专业版单个请求体上限 100MB（按套餐调 env）
        return "", "", RELAY_TOO_LARGE
    headers = {**instance_headers(), "x-lucia-mime": mime, "content-length": str(size),
               "content-type": "application/octet-stream"}
    try:
        async with base.http_client(timeout=600.0) as c:
            r = await c.post(f"{url}/channels/publish/media", content=_chunks(path), headers=headers)
            d = r.json() if r.status_code == 200 else {}
    except Exception as exc:  # noqa: BLE001
        print(f"[publish] 中央临时中转上传失败: {type(exc).__name__}")
        return "", "", ""
    if r.status_code == 413:
        return "", "", RELAY_TOO_LARGE
    if r.status_code in (429, 507):
        return "", "", RELAY_BUSY
    got, rid = str((d or {}).get("url") or ""), str((d or {}).get("id") or "")
    if not got.startswith("https://") or not re.match(r"^[a-f0-9]{24}$", rid):
        return "", "", ""
    return got, rid, ""


async def relay_release(ids: list[str]) -> None:
    from poc_pharma.channels.connect import _broker
    if ids:
        await _broker("POST", "/channels/publish/media/release", {"ids": ids[:50]}, timeout=10.0)


class MediaSession:
    """一次发布用到的所有地址：结束时（成功或失败）一并作废/删除。"""

    def __init__(self, eid: int, draft_id: int, *, relay_ok: bool = True, local_ok: bool = True,
                 ttl: int = SIGN_TTL) -> None:
        """local_ok=False：不用本机公网地址、只走中央中转（TikTok 只认已验证归属的域名）。ttl：本机签名地址有效期（TikTok 建议素
        材地址至少 30 分钟有效）。"""
        self.eid, self.draft_id, self.relay_ok, self.local_ok = int(eid), int(draft_id), relay_ok, local_ok
        self.ttl = int(ttl)
        self.nonces: list[str] = []
        self.relay_ids: list[str] = []
        self.via = ""
        self.error = ""        # 最近一次 url_for 没拿到地址的原因类别（RELAY_TOO_LARGE / RELAY_BUSY / ""）

    async def url_for(self, name: str, path: Path, mime: str) -> str:
        self.error = ""
        url, nonce = await sign_url(self.eid, self.draft_id, name, self.ttl) if self.local_ok else ("", "")
        if url:
            self.nonces.append(nonce)
            self.via = self.via or "local"
            return url
        if self.relay_ok:
            url, rid, self.error = await _relay_post(path, mime)
            if url:
                self.relay_ids.append(rid)
                self.via = self.via or "relay"
                return url
        return ""

    async def close(self, *, keep: bool = False) -> None:
        """keep=True：平台还在拉（TikTok 发布状态仍是下载中）——先不作废，等签名地址到期 / 中央 2 小时兜底删除。"""
        if keep:
            self.nonces, self.relay_ids = [], []
            return
        await revoke(self.nonces)
        try:
            await relay_release(self.relay_ids)
        except Exception:  # noqa: BLE001 中央 2 小时兜底删除
            pass
        self.nonces, self.relay_ids = [], []
