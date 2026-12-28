"""文件服务器更多来源：NAS（WebDAV）/ SharePoint / 钉钉网盘的连接信息存取，接在现有 MCP 只读框架上。

框架不变（shared/mcp_gateway·mcp_registry·隔离容器 mcpcloud·厂商登记 + 代码与描述指纹钉死·只读·老板经理硬闸·返回污染标记 + 价格红线）：
本模块只管「老板填的连接信息」——和云存储同一套存法：密钥用 field_crypto 加密后才落缓存库（没配加密钥匙就拒存）、
界面只回非机密字段与密钥尾巴、每次调用现解密、只把登记过的环境变量名传给这一次的服务器进程。
**凭证配齐才点亮**：没填 = 这一来源「没开通」（AI 查它会如实说没开通）。只走各家官方接口，绝不做后台模拟点击。
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

# 来源 → 连接信息字段（公开字段 / 机密字段 / 传给服务器进程的环境变量名）
KINDS: dict[str, dict[str, Any]] = {
    "nas_webdav": {
        "label": "NAS（WebDAV）",
        "public": {"url": "WEBDAV_URL", "user": "WEBDAV_USER"},
        "secret": {"password": "WEBDAV_PASSWORD"},
    },
    "sharepoint": {
        "label": "SharePoint",
        "public": {"tenant_id": "SP_TENANT_ID", "client_id": "SP_CLIENT_ID", "site_id": "SP_SITE_ID", "drive_id": "SP_DRIVE_ID"},
        "secret": {"client_secret": "SP_CLIENT_SECRET"},
        "optional": ("drive_id",),
    },
    "dingtalk_drive": {
        "label": "钉钉网盘",
        "public": {"app_key": "DT_APP_KEY", "space_id": "DT_SPACE_ID", "union_id": "DT_UNION_ID"},
        "secret": {"app_secret": "DT_APP_SECRET"},
    },
}
MSG: dict[str, str] = {
    "bad_kind": "不认识这个文件来源",
    "missing": "连接信息没填全",
    "bad_url": "地址要以 http:// 或 https:// 开头",
    "too_long": "有一项填得太长了",
    "no_encryption": "这台服务器没开加密钥匙，连接密码不能保存（请先请服务方配好加密钥匙）",
}
_MAX = 300


class SourceError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message, self.status = message, status


def validate(kind: str, cfg: dict[str, Any]) -> dict[str, str]:
    spec = KINDS.get(kind)
    if spec is None:
        raise SourceError(MSG["bad_kind"])
    out: dict[str, str] = {}
    opt = set(spec.get("optional") or ())
    for f in [*spec["public"], *spec["secret"]]:
        v = str(cfg.get(f) or "").strip()
        if len(v) > _MAX or "\x00" in v or "\n" in v:
            raise SourceError(MSG["too_long"])
        if not v and f not in opt:
            raise SourceError(MSG["missing"])
        out[f] = v
    if kind == "nas_webdav" and not re.match(r"^https?://[^\s/]+", out["url"]):
        raise SourceError(MSG["bad_url"])
    return out


async def save(eid: int, kind: str, cfg: dict[str, Any], who: str) -> dict[str, Any]:
    from poc_pharma.shared import field_crypto
    from poc_pharma.shared import mcp_gateway as gw
    vals = validate(kind, cfg)
    if not gw.encryption_ready():
        raise SourceError(MSG["no_encryption"], 409)
    spec = KINDS[kind]
    blob = field_crypto.encrypt(json.dumps({k: vals[k] for k in spec["secret"]}))
    if not blob.startswith("enc:"):
        raise SourceError(MSG["no_encryption"], 409)
    sec_first = vals[next(iter(spec["secret"]))]
    rec = {**{k: vals[k] for k in spec["public"]}, "saved_at": int(time.time()), "saved_by": str(who)[:60],
           "secret_hint": ("…" + sec_first[-2:]) if len(sec_first) > 6 else "…", "secret": blob}
    r = await gw._redis()
    await r.hset(gw._k("cred", eid), mapping={kind: json.dumps(rec, ensure_ascii=False)})
    return public(rec)


def public(rec: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in rec.items() if k != "secret"}


async def load(eid: int, kind: str, *, with_secret: bool = False) -> dict[str, Any] | None:
    from poc_pharma.shared import mcp_gateway as gw
    r = await gw._redis()
    raw = await r.hget(gw._k("cred", eid), kind)
    if not raw:
        return None
    try:
        rec = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(rec, dict):
        return None
    out = public(rec)
    if with_secret:
        from poc_pharma.shared import field_crypto
        blob = str(rec.get("secret") or "")
        if not blob.startswith("enc:") or not field_crypto.encryption_on():
            return None
        try:
            sec = json.loads(field_crypto.decrypt(blob))
        except (TypeError, ValueError):
            return None
        if not isinstance(sec, dict):
            return None
        out["secrets"] = {k: str(sec.get(k) or "") for k in KINDS[kind]["secret"]}
    return out


async def clear(eid: int, kind: str) -> None:
    from poc_pharma.shared import mcp_gateway as gw
    r = await gw._redis()
    await r.hdel(gw._k("cred", eid), kind)


async def server_env(kind: str, eid: int) -> dict[str, str] | None:
    """给服务器进程的环境（只放登记过的名字）；没配齐 / 解不开 → None（= 没开通）。"""
    spec = KINDS.get(kind)
    if spec is None:
        return None
    cfg = await load(eid, kind, with_secret=True)
    if not cfg:
        return None
    env: dict[str, str] = {}
    for f, name in spec["public"].items():
        if cfg.get(f):
            env[name] = str(cfg[f])
    for f, name in spec["secret"].items():
        v = (cfg.get("secrets") or {}).get(f)
        if not v:
            return None
        env[name] = str(v)
    return env


async def overview(eid: int) -> list[dict[str, Any]]:
    out = []
    for kind, spec in KINDS.items():
        try:
            rec = await load(eid, kind)
        except Exception:  # noqa: BLE001
            rec = None
        out.append({"kind": kind, "label": spec["label"], "configured": bool(rec),
                    "fields": {"public": list(spec["public"]), "secret": list(spec["secret"]),
                               "optional": list(spec.get("optional") or ())},
                    "config": rec})
    return out


__all__ = ["KINDS", "MSG", "SourceError", "clear", "load", "overview", "public", "save", "server_env", "validate"]
