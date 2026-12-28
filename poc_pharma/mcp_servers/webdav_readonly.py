"""NAS（WebDAV）·只读 MCP 服务器（文件服务器更多来源）。

群晖 / 威联通 / 绿联等 NAS 和 Nextcloud 都自带 WebDAV（官方协议·RFC 4918）：只用 PROPFIND（列目录 / 看信息）和 GET（读文本开头）。
**没有任何上传、删除、移动、改权限的请求**。NAS 走 SMB / NFS 挂载的，照旧用「公司文件服务器」（装机时挂进隔离容器只读）。

凭证只从环境变量来：WEBDAV_URL（含路径，如 https://nas.example.lan:5006/公司共享）/ WEBDAV_USER / WEBDAV_PASSWORD。
网关每次调用现解密、只传给这一次的进程，进程结束即没。
网络边界（与云存储服务器同口径）：只许 http/https；拒回环、链路本地（含云元数据）、未指定地址；明文 http 只许私网（局域网 NAS）；
公网一律 https 且校验证书；不跟随重定向；路径里不许 `..`。
"""
from __future__ import annotations

import base64
import http.client
import ipaddress
import json
import os
import socket
import ssl
import sys
import urllib.parse
import xml.etree.ElementTree as ET  # nosec B405 - 只解析用户自己配置的 NAS 的 PROPFIND 响应；有大小上限

SERVER_NAME = "lucia-nas-webdav"
SERVER_VERSION = "1.0.0"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2026-07-28")
LIST_BODY_MAX = 4 * 1048576
TEXT_MAX_BYTES = 262144
TEXT_DEFAULT_BYTES = 65536
LIST_MAX = 500
SEARCH_DIRS = 200
SEARCH_DEPTH = 12
SEARCH_HITS = 100
TIMEOUT = 12.0
TEXT_EXTS = frozenset({"txt", "md", "markdown", "csv", "tsv", "json", "xml", "yaml", "yml", "log", "ini", "cfg",
                       "conf", "html", "htm", "srt", "vtt", "rtf", "tex", "sql"})
_DAV = "{DAV:}"
_PATH = {"type": "string", "maxLength": 1024}
_ENTRY = {"type": "object", "properties": {"name": {"type": "string"}, "type": {"type": "string"},
                                          "size": {"type": "integer"}, "modified": {"type": "string"}}}
_ANN = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True}

TOOLS = [
    {"name": "list_directory", "title": "List directory",
     "description": "List one level of folders and files under a path on the NAS (WebDAV). Read-only.",
     "inputSchema": {"type": "object", "properties": {"path": _PATH}, "additionalProperties": False},
     "outputSchema": {"type": "object", "properties": {"path": {"type": "string"},
                                                       "entries": {"type": "array", "items": _ENTRY},
                                                       "truncated": {"type": "boolean"}}},
     "annotations": _ANN},
    {"name": "search_files", "title": "Search files",
     "description": "Find files and folders whose name contains a keyword, walking folders under a path (bounded). Read-only.",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 100},
                                                      "path": _PATH}, "required": ["query"], "additionalProperties": False},
     "outputSchema": {"type": "object", "properties": {"matches": {"type": "array", "items": _ENTRY},
                                                       "truncated": {"type": "boolean"}}},
     "annotations": _ANN},
    {"name": "get_file_info", "title": "Get file info",
     "description": "Size, type and modified time of one file or folder on the NAS. Read-only.",
     "inputSchema": {"type": "object", "properties": {"path": _PATH}, "required": ["path"], "additionalProperties": False},
     "outputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "type": {"type": "string"},
                                                       "size": {"type": "integer"}, "modified": {"type": "string"},
                                                       "is_text": {"type": "boolean"}}},
     "annotations": _ANN},
    {"name": "read_text_file", "title": "Read text file",
     "description": "Read the beginning of a plain-text file on the NAS (max 256 KB). Read-only.",
     "inputSchema": {"type": "object", "properties": {"path": _PATH,
                                                      "max_bytes": {"type": "integer", "minimum": 1, "maximum": TEXT_MAX_BYTES}},
                     "required": ["path"], "additionalProperties": False},
     "outputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "size": {"type": "integer"},
                                                       "text": {"type": "string"}, "truncated": {"type": "boolean"}}},
     "annotations": _ANN},
]


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


class ToolError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _cfg() -> dict:
    url = (os.environ.get("WEBDAV_URL") or "").strip()
    user = os.environ.get("WEBDAV_USER") or ""
    pw = os.environ.get("WEBDAV_PASSWORD") or ""
    if not url or not user:
        raise ToolError("not_configured")
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ToolError("bad_endpoint")
    return {"scheme": u.scheme, "host": u.hostname, "port": u.port or (443 if u.scheme == "https" else 80),
            "base": u.path.rstrip("/"), "auth": base64.b64encode(f"{user}:{pw}".encode()).decode()}


def _ip_ok(host: str, scheme: str) -> None:
    if host.lower() in ("localhost", "metadata", "metadata.google.internal"):
        raise ToolError("blocked_endpoint")
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        raise ToolError("unreachable") from None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved:
            raise ToolError("blocked_endpoint")
        if scheme == "http" and not ip.is_private:
            raise ToolError("https_required")


def safe_path(path: str) -> str:
    p = str(path or "").replace("\\", "/").strip().strip("/")
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if any(x == ".." for x in parts) or len(p) > 1024 or "\x00" in p:
        raise ToolError("bad_path")
    return "/".join(parts)


def _url_path(cfg: dict, rel: str) -> str:
    segs = [urllib.parse.quote(s) for s in rel.split("/") if s]
    return (cfg["base"] + "/" + "/".join(segs)) or "/"


def _request(cfg: dict, method: str, rel: str, headers: dict, body: bytes = b"", max_body: int = LIST_BODY_MAX) -> tuple:
    _ip_ok(cfg["host"], cfg["scheme"])
    if cfg["scheme"] == "https":
        conn = http.client.HTTPSConnection(cfg["host"], cfg["port"], timeout=TIMEOUT, context=ssl.create_default_context())
    else:
        conn = http.client.HTTPConnection(cfg["host"], cfg["port"], timeout=TIMEOUT)
    try:
        h = {"Authorization": "Basic " + cfg["auth"], "User-Agent": SERVER_NAME, **headers}
        conn.request(method, _url_path(cfg, rel), body=body or None, headers=h)
        resp = conn.getresponse()
        data = resp.read(max_body + 1)
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data[:max_body]
    except (OSError, http.client.HTTPException):
        raise ToolError("unreachable") from None
    finally:
        conn.close()


_PROPFIND = (b'<?xml version="1.0" encoding="utf-8"?><d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/>'
             b'<d:getcontentlength/><d:getlastmodified/><d:getcontenttype/></d:prop></d:propfind>')


def _status_error(status: int) -> ToolError:
    return ToolError({401: "auth_failed", 403: "forbidden", 404: "not_found"}.get(status, f"http_{status}"))


def parse_multistatus(body: bytes, base_path: str) -> list[dict]:
    """PROPFIND 响应 → 条目列表（第一条若是目录自己则去掉）。"""
    try:
        root = ET.fromstring(body)  # nosec B314 - 体积有上限；expat 不取外部实体
    except ET.ParseError:
        raise ToolError("bad_response") from None
    out = []
    for r in root.findall(f"{_DAV}response"):
        href = urllib.parse.unquote(r.findtext(f"{_DAV}href") or "")
        prop = r.find(f".//{_DAV}prop")
        if prop is None:
            continue
        is_dir = prop.find(f"{_DAV}resourcetype/{_DAV}collection") is not None
        try:
            size = int(prop.findtext(f"{_DAV}getcontentlength") or 0)
        except ValueError:
            size = 0
        path = urllib.parse.urlsplit(href).path.rstrip("/")
        out.append({"href": path, "name": path.rsplit("/", 1)[-1], "type": "dir" if is_dir else "file", "size": size,
                    "modified": prop.findtext(f"{_DAV}getlastmodified") or "",
                    "ctype": prop.findtext(f"{_DAV}getcontenttype") or ""})
    me = base_path.rstrip("/")
    return [e for e in out if e["href"] != me and urllib.parse.unquote(e["href"]) != urllib.parse.unquote(me)]


def _list(cfg: dict, rel: str) -> list[dict]:
    status, _h, body = _request(cfg, "PROPFIND", rel, {"Depth": "1", "Content-Type": "application/xml"}, _PROPFIND)
    if status != 207:
        raise _status_error(status)
    return parse_multistatus(body, urllib.parse.unquote(_url_path(cfg, rel)))


def _view(e: dict) -> dict:
    return {"name": e["name"], "type": e["type"], "size": e["size"], "modified": e["modified"]}


def list_directory(args: dict) -> dict:
    cfg = _cfg()
    rel = safe_path(args.get("path", ""))
    items = _list(cfg, rel)
    return {"path": rel, "entries": [_view(e) for e in items[:LIST_MAX]], "truncated": len(items) > LIST_MAX}


def search_files(args: dict) -> dict:
    cfg = _cfg()
    kw = str(args.get("query") or "").strip().lower()
    if not kw or len(kw) > 100:
        raise ToolError("bad_query")
    start = safe_path(args.get("path", ""))
    todo, seen, matches = [(start, 0)], 0, []
    while todo and seen < SEARCH_DIRS:
        rel, depth = todo.pop(0)
        seen += 1
        try:
            items = _list(cfg, rel)
        except ToolError:
            continue
        for e in items:
            child = f"{rel}/{e['name']}".strip("/")
            if kw in e["name"].lower():
                matches.append({**_view(e), "name": child})
                if len(matches) >= SEARCH_HITS:
                    return {"matches": matches, "truncated": True}
            if e["type"] == "dir" and depth + 1 < SEARCH_DEPTH:
                todo.append((child, depth + 1))
    return {"matches": matches, "truncated": bool(todo)}


def _is_text(name: str, ctype: str) -> bool:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    c = (ctype or "").split(";", 1)[0].strip().lower()
    return ext in TEXT_EXTS or c.startswith("text/") or c in ("application/json", "application/xml")


def get_file_info(args: dict) -> dict:
    cfg = _cfg()
    rel = safe_path(args.get("path", ""))
    if not rel:
        raise ToolError("bad_path")
    status, _h, body = _request(cfg, "PROPFIND", rel, {"Depth": "0", "Content-Type": "application/xml"}, _PROPFIND)
    if status != 207:
        raise _status_error(status)
    items = parse_multistatus(body, "\x00")
    if not items:
        raise ToolError("not_found")
    e = items[0]
    return {"path": rel, "type": e["type"], "size": e["size"], "modified": e["modified"],
            "is_text": e["type"] == "file" and _is_text(e["name"], e["ctype"])}


def read_text_file(args: dict) -> dict:
    cfg = _cfg()
    rel = safe_path(args.get("path", ""))
    if not rel:
        raise ToolError("bad_path")
    try:
        n = max(1, min(int(args.get("max_bytes") or TEXT_DEFAULT_BYTES), TEXT_MAX_BYTES))
    except (TypeError, ValueError):
        raise ToolError("bad_max_bytes") from None
    status, h, body = _request(cfg, "GET", rel, {"Range": f"bytes=0-{n - 1}"}, max_body=n)
    if status not in (200, 206):
        raise _status_error(status)
    if not _is_text(rel, h.get("content-type", "")) or b"\x00" in body[:8192]:
        raise ToolError("not_text")
    total = len(body)
    rng = h.get("content-range", "")
    if "/" in rng:
        try:
            total = int(rng.rsplit("/", 1)[1])
        except ValueError:
            pass
    raw = body[:n]
    for enc in ("utf-8-sig", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    return {"path": rel, "size": total, "text": text, "truncated": total > len(raw)}


_HANDLERS = {"list_directory": list_directory, "search_files": search_files, "get_file_info": get_file_info,
             "read_text_file": read_text_file}


def _call(params: dict) -> dict:
    fn = _HANDLERS.get(str(params.get("name") or ""))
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
    return {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}], "structuredContent": out,
            "isError": False}


def dispatch(method: str, params: dict) -> dict:
    if method == "initialize":
        want = str(params.get("protocolVersion") or "")
        return {"protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
                "capabilities": {"tools": {"listChanged": False}}, "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}}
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
            _write({"jsonrpc": "2.0", "id": msg["id"], "result": dispatch(str(msg.get("method") or ""), params)})
        except RpcError as exc:
            _write({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": exc.code, "message": exc.message}})
        except Exception:  # noqa: BLE001
            _write({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32603, "message": "internal error"}})


if __name__ == "__main__":
    main()
