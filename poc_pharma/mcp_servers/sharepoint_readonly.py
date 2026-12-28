"""SharePoint / OneDrive for Business·只读 MCP 服务器（文件服务器更多来源）。

只走微软官方 Microsoft Graph 接口（应用身份·client credentials）：列目录 / 按名字搜 / 看信息 / 读文本开头。
**没有任何上传、删除、移动、共享、改权限的请求**；要求企业管理员在 Entra ID 里只给这个应用授予只读权限（Sites.Read.All 或 Sites.Selected 只读）。

凭证只从环境变量来：SP_TENANT_ID / SP_CLIENT_ID / SP_CLIENT_SECRET / SP_SITE_ID（Graph 的站点编号）/ SP_DRIVE_ID（可选·不填用站点默认文档库）。
网络边界：只连 login.microsoftonline.com 与 graph.microsoft.com（https·校验证书）；读文件内容时 Graph 回的 302 只跟一次、
而且只跟到 *.sharepoint.com / *.svc.ms 的 https 地址；路径里不许 `..`。
（按微软官方文档写·**未用真租户实测**。）
"""
from __future__ import annotations

import http.client
import json
import os
import ssl
import sys
import urllib.parse

SERVER_NAME = "lucia-sharepoint"
SERVER_VERSION = "1.0.0"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2026-07-28")
BODY_MAX = 4 * 1048576
TEXT_MAX_BYTES = 262144
TEXT_DEFAULT_BYTES = 65536
LIST_MAX = 200
SEARCH_HITS = 100
TIMEOUT = 12.0
LOGIN_HOST = "login.microsoftonline.com"
GRAPH_HOST = "graph.microsoft.com"
DOWNLOAD_SUFFIXES = (".sharepoint.com", ".svc.ms")
TEXT_EXTS = frozenset({"txt", "md", "markdown", "csv", "tsv", "json", "xml", "yaml", "yml", "log", "ini", "cfg",
                       "conf", "html", "htm", "srt", "vtt", "rtf", "tex", "sql"})
_PATH = {"type": "string", "maxLength": 1024}
_ENTRY = {"type": "object", "properties": {"name": {"type": "string"}, "type": {"type": "string"},
                                          "size": {"type": "integer"}, "modified": {"type": "string"}}}
_ANN = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True}

TOOLS = [
    {"name": "list_directory", "title": "List directory",
     "description": "List one level of folders and files under a path in the SharePoint document library. Read-only.",
     "inputSchema": {"type": "object", "properties": {"path": _PATH}, "additionalProperties": False},
     "outputSchema": {"type": "object", "properties": {"path": {"type": "string"},
                                                       "entries": {"type": "array", "items": _ENTRY},
                                                       "truncated": {"type": "boolean"}}},
     "annotations": _ANN},
    {"name": "search_files", "title": "Search files",
     "description": "Find files in the SharePoint document library whose name contains a keyword. Read-only.",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 100},
                                                      "path": _PATH}, "required": ["query"], "additionalProperties": False},
     "outputSchema": {"type": "object", "properties": {"matches": {"type": "array", "items": _ENTRY},
                                                       "truncated": {"type": "boolean"}}},
     "annotations": _ANN},
    {"name": "get_file_info", "title": "Get file info",
     "description": "Size, type and modified time of one file or folder in the SharePoint document library. Read-only.",
     "inputSchema": {"type": "object", "properties": {"path": _PATH}, "required": ["path"], "additionalProperties": False},
     "outputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "type": {"type": "string"},
                                                       "size": {"type": "integer"}, "modified": {"type": "string"},
                                                       "is_text": {"type": "boolean"}}},
     "annotations": _ANN},
    {"name": "read_text_file", "title": "Read text file",
     "description": "Read the beginning of a plain-text file in the SharePoint document library (max 256 KB). Read-only.",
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
    keys = ("SP_TENANT_ID", "SP_CLIENT_ID", "SP_CLIENT_SECRET", "SP_SITE_ID")
    vals = {k: (os.environ.get(k) or "").strip() for k in keys}
    if not all(vals.values()):
        raise ToolError("not_configured")
    drive = (os.environ.get("SP_DRIVE_ID") or "").strip()
    base = f"/v1.0/drives/{urllib.parse.quote(drive)}" if drive else f"/v1.0/sites/{urllib.parse.quote(vals['SP_SITE_ID'])}/drive"
    return {**vals, "base": base}


def safe_path(path: str) -> str:
    p = str(path or "").replace("\\", "/").strip().strip("/")
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if any(x == ".." for x in parts) or len(p) > 1024 or "\x00" in p or ":" in p:
        raise ToolError("bad_path")
    return "/".join(parts)


def _https(host: str, method: str, path: str, headers: dict, body: bytes = b"", max_body: int = BODY_MAX) -> tuple:
    if host not in (LOGIN_HOST, GRAPH_HOST) and not host.endswith(DOWNLOAD_SUFFIXES):
        raise ToolError("blocked_endpoint")
    conn = http.client.HTTPSConnection(host, 443, timeout=TIMEOUT, context=ssl.create_default_context())
    try:
        conn.request(method, path, body=body or None, headers={"User-Agent": SERVER_NAME, **headers})
        resp = conn.getresponse()
        data = resp.read(max_body + 1)
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data[:max_body]
    except (OSError, http.client.HTTPException):
        raise ToolError("unreachable") from None
    finally:
        conn.close()


def _token(cfg: dict) -> str:
    form = urllib.parse.urlencode({"client_id": cfg["SP_CLIENT_ID"], "client_secret": cfg["SP_CLIENT_SECRET"],
                                   "scope": "https://graph.microsoft.com/.default", "grant_type": "client_credentials"})
    status, _h, body = _https(LOGIN_HOST, "POST", f"/{urllib.parse.quote(cfg['SP_TENANT_ID'])}/oauth2/v2.0/token",
                              {"Content-Type": "application/x-www-form-urlencoded"}, form.encode())
    if status != 200:
        raise ToolError("auth_failed")
    try:
        tok = json.loads(body).get("access_token")
    except ValueError:
        tok = None
    if not tok:
        raise ToolError("auth_failed")
    return str(tok)


def _graph(cfg: dict, tok: str, path: str, extra: dict | None = None, max_body: int = BODY_MAX) -> tuple:
    return _https(GRAPH_HOST, "GET", path, {"Authorization": "Bearer " + tok, "Accept": "application/json", **(extra or {})},
                  max_body=max_body)


def _status_error(status: int) -> ToolError:
    return ToolError({401: "auth_failed", 403: "forbidden", 404: "not_found"}.get(status, f"http_{status}"))


def _item_path(cfg: dict, rel: str, suffix: str = "") -> str:
    """按路径定位（Graph：/root:/路径 · /root:/路径:/children · /root:/路径:/content）。rel 不能为空（根目录另走 /root/children）。"""
    return cfg["base"] + "/root:/" + urllib.parse.quote(rel) + suffix


def _entry(it: dict) -> dict:
    return {"name": str(it.get("name") or ""), "type": "dir" if "folder" in it else "file", "size": int(it.get("size") or 0),
            "modified": str(it.get("lastModifiedDateTime") or "")}


def _json(body: bytes) -> dict:
    try:
        d = json.loads(body)
    except ValueError:
        raise ToolError("bad_response") from None
    return d if isinstance(d, dict) else {}


def list_directory(args: dict) -> dict:
    cfg = _cfg()
    rel = safe_path(args.get("path", ""))
    tok = _token(cfg)
    path = (cfg["base"] + "/root/children" if not rel else _item_path(cfg, rel, ":/children")) + f"?$top={LIST_MAX}"
    status, _h, body = _graph(cfg, tok, path)
    if status != 200:
        raise _status_error(status)
    d = _json(body)
    items = [_entry(x) for x in d.get("value") or [] if isinstance(x, dict)]
    return {"path": rel, "entries": items[:LIST_MAX], "truncated": bool(d.get("@odata.nextLink"))}


def search_files(args: dict) -> dict:
    cfg = _cfg()
    kw = str(args.get("query") or "").strip()
    if not kw or len(kw) > 100 or "'" in kw:
        raise ToolError("bad_query")
    start = safe_path(args.get("path", ""))
    tok = _token(cfg)
    q = urllib.parse.quote(f"search(q='{kw}')")
    status, _h, body = _graph(cfg, tok, f"{cfg['base']}/root/{q}?$top={SEARCH_HITS}")
    if status != 200:
        raise _status_error(status)
    d = _json(body)
    out = []
    for x in d.get("value") or []:
        if not isinstance(x, dict) or kw.lower() not in str(x.get("name") or "").lower():
            continue
        parent = str((x.get("parentReference") or {}).get("path") or "")
        rel = parent.split("root:", 1)[-1].strip("/") if "root:" in parent else ""
        full = f"{rel}/{x.get('name')}".strip("/")
        if start and not (full == start or full.startswith(start + "/")):
            continue
        out.append({**_entry(x), "name": urllib.parse.unquote(full)})
    return {"matches": out[:SEARCH_HITS], "truncated": len(out) > SEARCH_HITS or bool(d.get("@odata.nextLink"))}


def _is_text(name: str, ctype: str) -> bool:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    c = (ctype or "").split(";", 1)[0].strip().lower()
    return ext in TEXT_EXTS or c.startswith("text/") or c in ("application/json", "application/xml")


def get_file_info(args: dict) -> dict:
    cfg = _cfg()
    rel = safe_path(args.get("path", ""))
    if not rel:
        raise ToolError("bad_path")
    tok = _token(cfg)
    status, _h, body = _graph(cfg, tok, _item_path(cfg, rel))
    if status != 200:
        raise _status_error(status)
    it = _json(body)
    e = _entry(it)
    ctype = str((it.get("file") or {}).get("mimeType") or "")
    return {"path": rel, "type": e["type"], "size": e["size"], "modified": e["modified"],
            "is_text": e["type"] == "file" and _is_text(e["name"], ctype)}


def read_text_file(args: dict) -> dict:
    cfg = _cfg()
    rel = safe_path(args.get("path", ""))
    if not rel:
        raise ToolError("bad_path")
    try:
        n = max(1, min(int(args.get("max_bytes") or TEXT_DEFAULT_BYTES), TEXT_MAX_BYTES))
    except (TypeError, ValueError):
        raise ToolError("bad_max_bytes") from None
    if not _is_text(rel, ""):
        raise ToolError("not_text")
    tok = _token(cfg)
    status, h, body = _graph(cfg, tok, _item_path(cfg, rel, ":/content"), {"Range": f"bytes=0-{n - 1}"}, max_body=n)
    if status in (301, 302, 303, 307):
        loc = urllib.parse.urlsplit(h.get("location", ""))
        if loc.scheme != "https" or not (loc.hostname or "").endswith(DOWNLOAD_SUFFIXES):
            raise ToolError("blocked_endpoint")
        status, h, body = _https(loc.hostname or "", "GET", loc.path + ("?" + loc.query if loc.query else ""),
                                 {"Range": f"bytes=0-{n - 1}"}, max_body=n)
    if status not in (200, 206):
        raise _status_error(status)
    if b"\x00" in body[:8192]:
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
