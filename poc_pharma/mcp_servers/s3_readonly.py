"""云存储（S3 兼容对象存储）·只读 MCP 服务器（MCP 接入首批）。

只读：列桶 / 列对象 / 按对象名搜 / 看对象信息 / 读小文本对象。**没有任何上传、删除、改权限、生成分享链接的工具**。
兼容 AWS S3、阿里云 OSS 的 S3 接口、腾讯云 COS 的 S3 接口、MinIO、Ceph 等（签名用 AWS Signature V4）。

为什么自己写：AWS 官方 MCP 没有通用 S3 对象服务器；阿里云 ops 服务器带建桶/删桶（写）；腾讯 cos-mcp 许可证
自相矛盾、还用已弃用的 SSE 传输；而 boto3 一类 SDK 体量大。这里只要五个只读请求，标准库单文件更好审、更好钉指纹。

凭证只从环境变量来（MCP 规范：stdio 服务器的凭证从环境取）：S3_ENDPOINT / S3_REGION / S3_ACCESS_KEY_ID /
S3_SECRET_ACCESS_KEY / S3_PATH_STYLE（1=路径式·MinIO/Ceph 常用；0=虚拟主机式·AWS/OSS）/ S3_BUCKETS（可选·
逗号分隔·只许访问这几个桶）。网关每次调用现解密、只传给这一次的进程，进程结束即没。

网络边界：不跟随重定向（http.client 本就不跟）；地址必须 http/https；拒回环、链路本地（含云元数据
169.254.169.254）、未指定地址；明文 http 只许私网（局域网 MinIO）——公网一律 https 且校验证书。
"""
from __future__ import annotations

import datetime
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import sys
import urllib.parse
import xml.etree.ElementTree as ET  # nosec B405 - 只解析用户自己配置的对象存储的列表响应；有大小上限；expat 不取外部实体

SERVER_NAME = "lucia-cloud-storage"
SERVER_VERSION = "1.0.0"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2026-07-28")
EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
LIST_BODY_MAX = 4 * 1048576   # 列表响应最多读 4MB
TEXT_MAX_BYTES = 262144       # 文本对象最多读 256KB
TEXT_DEFAULT_BYTES = 65536
LIST_MAX_KEYS = 200
SEARCH_PAGES = 5
SEARCH_HITS_MAX = 100
TIMEOUT = 12.0
TEXT_EXTS = frozenset({
    "txt", "md", "markdown", "csv", "tsv", "json", "xml", "yaml", "yml", "log", "ini", "cfg", "conf",
    "html", "htm", "srt", "vtt", "rtf", "tex", "sql",
})
_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.\-]{1,61}[a-z0-9]$")
_BLOCKED_HOSTS = frozenset({"localhost", "metadata.google.internal", "metadata"})

_BUCKET = {"type": "string", "minLength": 3, "maxLength": 63}
_KEY = {"type": "string", "minLength": 1, "maxLength": 1024}
_PREFIX = {"type": "string", "maxLength": 1024}
_OBJ = {"type": "object", "properties": {
    "key": {"type": "string"}, "size": {"type": "integer"}, "modified": {"type": "string"}}}

TOOLS = [
    {
        "name": "list_buckets",
        "title": "List buckets",
        "description": "List the buckets this read-only connection may see (filtered by the configured allow-list). "
                       "Read-only.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "outputSchema": {"type": "object", "properties": {
            "buckets": {"type": "array", "items": {"type": "string"}}}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
    },
    {
        "name": "list_objects",
        "title": "List objects",
        "description": "List one level (delimiter '/') of objects and folders under a prefix in one bucket. Read-only.",
        "inputSchema": {"type": "object", "properties": {
            "bucket": _BUCKET, "prefix": _PREFIX,
            "max_keys": {"type": "integer", "minimum": 1, "maximum": LIST_MAX_KEYS},
            "continuation": {"type": "string", "maxLength": 2048}},
            "required": ["bucket"], "additionalProperties": False},
        "outputSchema": {"type": "object", "properties": {
            "bucket": {"type": "string"}, "prefix": {"type": "string"},
            "folders": {"type": "array", "items": {"type": "string"}},
            "objects": {"type": "array", "items": _OBJ},
            "next": {"type": "string"}, "truncated": {"type": "boolean"}}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
    },
    {
        "name": "search_objects",
        "title": "Search objects by key",
        "description": "Search object keys (case-insensitive substring) under a prefix in one bucket. Bounded number "
                       "of pages and results. Read-only.",
        "inputSchema": {"type": "object", "properties": {
            "bucket": _BUCKET, "keyword": {"type": "string", "minLength": 1, "maxLength": 100}, "prefix": _PREFIX},
            "required": ["bucket", "keyword"], "additionalProperties": False},
        "outputSchema": {"type": "object", "properties": {
            "matches": {"type": "array", "items": _OBJ}, "truncated": {"type": "boolean"}}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
    },
    {
        "name": "head_object",
        "title": "Object info",
        "description": "Size, content type and modification time of one object. Read-only.",
        "inputSchema": {"type": "object", "properties": {"bucket": _BUCKET, "key": _KEY},
                        "required": ["bucket", "key"], "additionalProperties": False},
        "outputSchema": {"type": "object", "properties": {
            "bucket": {"type": "string"}, "key": {"type": "string"}, "size": {"type": "integer"},
            "content_type": {"type": "string"}, "modified": {"type": "string"}, "is_text": {"type": "boolean"}}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
    },
    {
        "name": "read_text_object",
        "title": "Read text object",
        "description": "Read the beginning of a small plain-text object (txt, md, csv, json, xml, yaml, log, html, srt "
                       "and similar). Binary objects are refused. Read-only.",
        "inputSchema": {"type": "object", "properties": {
            "bucket": _BUCKET, "key": _KEY,
            "max_bytes": {"type": "integer", "minimum": 1, "maximum": TEXT_MAX_BYTES}},
            "required": ["bucket", "key"], "additionalProperties": False},
        "outputSchema": {"type": "object", "properties": {
            "bucket": {"type": "string"}, "key": {"type": "string"}, "size": {"type": "integer"},
            "text": {"type": "string"}, "truncated": {"type": "boolean"}}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
    },
]


class ToolError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ── 地址检查（网关保存配置时也用这一份·resolve=False 只查写法）──────────────────────────────
def _ip_bad(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved)


def _block_nets() -> list:
    """S3_BLOCK_CIDRS（逗号分隔·由隔离容器 mcp_host 算出自己的子网后传入）→ 网络对象；写坏的条目忽略。"""
    nets = []
    for raw in (os.environ.get("S3_BLOCK_CIDRS") or "").split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            nets.append(ipaddress.ip_network(raw, strict=False))
        except ValueError:
            continue
    return nets


def _in_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, nets: list) -> bool:
    return any(ip.version == n.version and ip in n for n in nets)


def key_ok(key: str) -> bool:
    """对象键：非空、≤1024、无空字节、按 / 切开后没有空段、也没有 . / .. 段（这些段在路径式地址里会拼出 // 或 /../，签名的规
    范路径与服务端理解的路径可能不一致）。"""
    if not key or len(key) > 1024 or "\x00" in key:
        return False
    return all(seg not in ("", ".", "..") for seg in key.split("/"))


def check_endpoint(url: str, *, resolve: bool = True) -> str:
    """合格返回 ""，否则返回原因代号。resolve=True 时把域名解析出的每个地址都查一遍。
    落在 S3_BLOCK_CIDRS（容器自身子网）里的地址 → blocked_host。"""
    try:
        u = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return "bad_url"
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        return "bad_url"
    if u.path not in ("", "/") or u.query or u.fragment:
        return "bad_url"
    host = u.hostname.lower().rstrip(".")
    if host in _BLOCKED_HOSTS or host.endswith(".localhost"):
        return "blocked_host"
    addrs: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    try:
        addrs = [ipaddress.ip_address(host)]
    except ValueError:
        if resolve:
            try:
                infos = socket.getaddrinfo(host, u.port or (443 if u.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
            except OSError:
                return "unresolvable"
            addrs = [ipaddress.ip_address(i[4][0].split("%", 1)[0]) for i in infos]
    if any(_ip_bad(a) for a in addrs):
        return "blocked_host"
    nets = _block_nets()
    if nets and any(_in_blocked(a, nets) for a in addrs):
        return "blocked_host"
    if u.scheme == "http":
        # 明文只许私网（局域网 MinIO 之类）；域名在不解析时无法判断 → 一律要求 https
        if not addrs or not all(a.is_private for a in addrs):
            return "https_required"
    return ""


# ── 签名请求 ──────────────────────────────────────────────────────────────────────────
def _cfg() -> dict:
    env = os.environ
    endpoint = (env.get("S3_ENDPOINT") or "").strip().rstrip("/")
    ak = (env.get("S3_ACCESS_KEY_ID") or "").strip()
    sk = (env.get("S3_SECRET_ACCESS_KEY") or "").strip()
    if not (endpoint and ak and sk):
        raise ToolError("not_configured")
    allow = [b.strip() for b in (env.get("S3_BUCKETS") or "").split(",") if b.strip()]
    return {"endpoint": endpoint, "region": (env.get("S3_REGION") or "us-east-1").strip() or "us-east-1",
            "ak": ak, "sk": sk, "path_style": (env.get("S3_PATH_STYLE") or "1").strip() != "0",
            "allow": allow}


def _q(s: str) -> str:
    return urllib.parse.quote(s, safe="-_.~")


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def sign(method: str, host: str, path: str, query: dict[str, str], extra: dict[str, str], *, region: str,
         ak: str, sk: str, now: datetime.datetime) -> dict[str, str]:
    """AWS Signature V4（服务名 s3·空请求体）。返回要带上的请求头。path 必须已按段编码。"""
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    day = now.strftime("%Y%m%d")
    headers = {"host": host, "x-amz-content-sha256": EMPTY_SHA256, "x-amz-date": amz_date}
    headers.update({k.lower(): v for k, v in extra.items()})
    names = sorted(headers)
    canonical = "\n".join([
        method, path, "&".join(f"{_q(k)}={_q(v)}" for k, v in sorted(query.items())),
        "".join(f"{k}:{str(headers[k]).strip()}\n" for k in names), ";".join(names), EMPTY_SHA256])
    scope = f"{day}/{region}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode("utf-8")).hexdigest()])
    k = _hmac(_hmac(_hmac(_hmac(("AWS4" + sk).encode("utf-8"), day), region), "s3"), "aws4_request")
    sig = hmac.new(k, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    out = {k2: v for k2, v in headers.items() if k2 != "host"}
    out["Authorization"] = (f"AWS4-HMAC-SHA256 Credential={ak}/{scope}, SignedHeaders={';'.join(names)}, "
                            f"Signature={sig}")
    return out


def _bucket_ok(cfg: dict, bucket: str) -> str:
    b = str(bucket or "").strip()
    if not _BUCKET_RE.match(b):
        raise ToolError("bad_bucket")
    if cfg["allow"] and b not in cfg["allow"]:
        raise ToolError("bucket_not_allowed")
    return b


def _request(cfg: dict, method: str, bucket: str, key: str, query: dict[str, str],
             extra: dict[str, str] | None = None, max_body: int = LIST_BODY_MAX) -> tuple[int, dict[str, str], bytes]:
    why = check_endpoint(cfg["endpoint"])
    if why:
        raise ToolError(why)
    u = urllib.parse.urlsplit(cfg["endpoint"])
    hostname = str(u.hostname or "")
    if ":" in hostname:
        hostname = f"[{hostname}]"          # IPv6 字面量
    segs = key.split("/") if key else []
    if bucket and not cfg["path_style"]:
        hostname = f"{bucket}.{hostname}"   # 虚拟主机式：桶名进域名
        path = "/" + "/".join(_q(s) for s in segs)
    elif bucket:
        path = "/" + "/".join([_q(bucket)] + [_q(s) for s in segs])
    else:
        path = "/"
    port = u.port
    host = f"{hostname}:{port}" if port else hostname
    hdrs = sign(method, host, path, query, extra or {}, region=cfg["region"], ak=cfg["ak"], sk=cfg["sk"],
                now=datetime.datetime.now(datetime.UTC))
    target = path + ("?" + "&".join(f"{_q(k)}={_q(v)}" for k, v in sorted(query.items())) if query else "")
    hostname = hostname.strip("[]")
    if u.scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            hostname, port, timeout=TIMEOUT, context=ssl.create_default_context())
    else:
        conn = http.client.HTTPConnection(hostname, port, timeout=TIMEOUT)
    try:
        conn.request(method, target, headers={"Host": host, **hdrs})
        resp = conn.getresponse()
        body = resp.read(max_body + 1) if method != "HEAD" else b""
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, body[: max_body + 1]
    except (OSError, http.client.HTTPException):
        raise ToolError("unreachable") from None
    finally:
        conn.close()


def _status_error(status: int) -> ToolError:
    if status in (401, 403):
        return ToolError("access_denied")
    if status == 404:
        return ToolError("not_found")
    if status in (301, 302, 307, 308):
        return ToolError("redirect_refused")
    return ToolError("upstream_error")


def _xml(body: bytes) -> ET.Element:
    if len(body) > LIST_BODY_MAX:
        raise ToolError("response_too_large")
    if b"<!DOCTYPE" in body[:2048] or b"<!ENTITY" in body:
        raise ToolError("bad_response")
    try:
        return ET.fromstring(body)  # nosec B314 - 见上：大小上限 + 拒 DOCTYPE/ENTITY
    except ET.ParseError:
        raise ToolError("bad_response") from None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(el: ET.Element, name: str) -> list[ET.Element]:
    return [c for c in el if _local(c.tag) == name]


def _text(el: ET.Element, name: str) -> str:
    for c in el:
        if _local(c.tag) == name:
            return c.text or ""
    return ""


def list_buckets(args: dict) -> dict:
    cfg = _cfg()
    status, _h, body = _request(cfg, "GET", "", "", {})
    if status != 200:
        raise _status_error(status)
    root = _xml(body)
    names: list[str] = []
    for bs in _children(root, "Buckets"):
        for b in _children(bs, "Bucket"):
            n = _text(b, "Name")
            if n and (not cfg["allow"] or n in cfg["allow"]):
                names.append(n)
    if not names and cfg["allow"]:
        names = list(cfg["allow"])   # 账号没有「列所有桶」权限时，按允许名单给
    return {"buckets": sorted(names)}


def _objects(root: ET.Element) -> list[dict]:
    out = []
    for c in _children(root, "Contents"):
        try:
            size = int(_text(c, "Size") or 0)
        except ValueError:
            size = 0
        out.append({"key": _text(c, "Key"), "size": size, "modified": _text(c, "LastModified")})
    return out


def list_objects(args: dict) -> dict:
    cfg = _cfg()
    bucket = _bucket_ok(cfg, args.get("bucket", ""))
    prefix = str(args.get("prefix") or "")[:1024]
    try:
        max_keys = max(1, min(int(args.get("max_keys") or LIST_MAX_KEYS), LIST_MAX_KEYS))
    except (TypeError, ValueError):
        raise ToolError("bad_max_keys") from None
    query = {"list-type": "2", "delimiter": "/", "max-keys": str(max_keys)}
    if prefix:
        query["prefix"] = prefix
    cont = str(args.get("continuation") or "")[:2048]
    if cont:
        query["continuation-token"] = cont
    status, _h, body = _request(cfg, "GET", bucket, "", query)
    if status != 200:
        raise _status_error(status)
    root = _xml(body)
    folders = [_text(p, "Prefix") for p in _children(root, "CommonPrefixes")]
    nxt = _text(root, "NextContinuationToken")
    return {"bucket": bucket, "prefix": prefix, "folders": folders, "objects": _objects(root),
            "next": nxt, "truncated": _text(root, "IsTruncated").lower() == "true"}


def search_objects(args: dict) -> dict:
    cfg = _cfg()
    bucket = _bucket_ok(cfg, args.get("bucket", ""))
    kw = str(args.get("keyword") or "").strip().lower()
    if not kw or len(kw) > 100:
        raise ToolError("bad_query")
    prefix = str(args.get("prefix") or "")[:1024]
    matches: list[dict] = []
    token = ""
    truncated = False
    for _page in range(SEARCH_PAGES):
        query = {"list-type": "2", "max-keys": "1000"}
        if prefix:
            query["prefix"] = prefix
        if token:
            query["continuation-token"] = token
        status, _h, body = _request(cfg, "GET", bucket, "", query)
        if status != 200:
            raise _status_error(status)
        root = _xml(body)
        for o in _objects(root):
            if kw in o["key"].lower():
                matches.append(o)
                if len(matches) >= SEARCH_HITS_MAX:
                    return {"matches": matches, "truncated": True}
        token = _text(root, "NextContinuationToken")
        if _text(root, "IsTruncated").lower() != "true" or not token:
            break
    else:
        truncated = True
    return {"matches": matches, "truncated": truncated}


def _is_text(key: str, ctype: str) -> bool:
    ext = key.rsplit(".", 1)[-1].lower() if "." in key.rsplit("/", 1)[-1] else ""
    c = (ctype or "").split(";", 1)[0].strip().lower()
    return ext in TEXT_EXTS or c.startswith("text/") or c in ("application/json", "application/xml")


def head_object(args: dict) -> dict:
    cfg = _cfg()
    bucket = _bucket_ok(cfg, args.get("bucket", ""))
    key = str(args.get("key") or "")
    if not key_ok(key):
        raise ToolError("bad_key")
    status, h, _b = _request(cfg, "HEAD", bucket, key, {})
    if status != 200:
        raise _status_error(status)
    try:
        size = int(h.get("content-length") or 0)
    except ValueError:
        size = 0
    ctype = h.get("content-type", "")
    return {"bucket": bucket, "key": key, "size": size, "content_type": ctype,
            "modified": h.get("last-modified", ""), "is_text": _is_text(key, ctype)}


def read_text_object(args: dict) -> dict:
    cfg = _cfg()
    bucket = _bucket_ok(cfg, args.get("bucket", ""))
    key = str(args.get("key") or "")
    if not key_ok(key):
        raise ToolError("bad_key")
    try:
        n = max(1, min(int(args.get("max_bytes") or TEXT_DEFAULT_BYTES), TEXT_MAX_BYTES))
    except (TypeError, ValueError):
        raise ToolError("bad_max_bytes") from None
    status, h, body = _request(cfg, "GET", bucket, key, {}, {"range": f"bytes=0-{n - 1}"}, max_body=n)
    if status not in (200, 206):
        raise _status_error(status)
    ctype = h.get("content-type", "")
    if not _is_text(key, ctype) or b"\x00" in body[:8192]:
        raise ToolError("not_text")
    total = 0
    rng = h.get("content-range", "")
    if "/" in rng:
        try:
            total = int(rng.rsplit("/", 1)[1])
        except ValueError:
            total = 0
    raw = body[:n]
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("gb18030")
        except UnicodeDecodeError:
            text = raw.decode("utf-8", errors="replace")
    total = total or len(raw)
    return {"bucket": bucket, "key": key, "size": total, "text": text, "truncated": total > len(raw)}


_HANDLERS = {"list_buckets": list_buckets, "list_objects": list_objects, "search_objects": search_objects,
             "head_object": head_object, "read_text_object": read_text_object}


def _call(params: dict) -> dict:
    name = str(params.get("name") or "")
    fn = _HANDLERS.get(name)
    if fn is None:
        raise RpcError(-32602, "unknown tool")
    args = params.get("arguments") or {}
    if not isinstance(args, dict):
        raise RpcError(-32602, "arguments must be an object")
    try:
        out = fn(args)
    except ToolError as exc:
        return {"content": [{"type": "text", "text": json.dumps({"error": exc.code})}],
                "structuredContent": {"error": exc.code}, "isError": True}
    return {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}],
            "structuredContent": out, "isError": False}


def dispatch(method: str, params: dict) -> dict:
    if method == "initialize":
        want = str(params.get("protocolVersion") or "")
        return {"protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        return _call(params)
    raise RpcError(-32601, "method not found")


def _write(obj: dict) -> None:
    sys.stdout.buffer.write((json.dumps(obj, ensure_ascii=True) + "\n").encode("ascii"))
    sys.stdout.buffer.flush()


def main() -> None:
    for raw in sys.stdin.buffer:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            _write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        if not isinstance(msg, dict) or "id" not in msg:
            continue
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        try:
            result = dispatch(str(msg.get("method") or ""), params)
            _write({"jsonrpc": "2.0", "id": msg["id"], "result": result})
        except RpcError as exc:
            _write({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": exc.code, "message": exc.message}})
        except Exception:  # noqa: BLE001
            _write({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32603, "message": "internal error"}})


if __name__ == "__main__":
    main()
