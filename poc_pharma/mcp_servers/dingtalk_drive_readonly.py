"""钉钉网盘（钉盘·存储 2.0）·只读 MCP 服务器（文件服务器更多来源）。

只走钉钉开放平台官方接口（api.dingtalk.com·企业内部应用身份）：列文件夹 / 按名字找 / 看信息 / 读文本开头。
**没有任何上传、删除、移动、分享、改权限的请求**；要求企业管理员只给这个应用开通「存储」只读类权限。
钉钉网盘按「空间 + 文件编号」组织，没有路径——这里用文件夹名一级级往下找来对应 AI 给的相对路径（同名取第一个）。

凭证只从环境变量来：DT_APP_KEY / DT_APP_SECRET / DT_SPACE_ID（空间编号）/ DT_UNION_ID（以哪位员工的权限读·钉钉要求带操作人）。
网络边界：只连 api.dingtalk.com（https·校验证书）；读文件内容时官方返回的下载地址只跟到 *.aliyuncs.com / *.dingtalk.com 的 https；
**运行时绝不调用通讯录类接口**（只用装机时填好的操作人编号）。
（按钉钉开放平台官方文档写·**未用真企业实测**。）
"""
from __future__ import annotations

import http.client
import json
import os
import ssl
import sys
import urllib.parse

SERVER_NAME = "lucia-dingtalk-drive"
SERVER_VERSION = "1.0.0"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2026-07-28")
BODY_MAX = 4 * 1048576
TEXT_MAX_BYTES = 262144
TEXT_DEFAULT_BYTES = 65536
PAGE = 50
LIST_MAX = 200
SEARCH_DIRS = 100
SEARCH_DEPTH = 8
SEARCH_HITS = 100
TIMEOUT = 12.0
API_HOST = "api.dingtalk.com"
DOWNLOAD_SUFFIXES = (".aliyuncs.com", ".dingtalk.com")
TEXT_EXTS = frozenset({"txt", "md", "markdown", "csv", "tsv", "json", "xml", "yaml", "yml", "log", "ini", "cfg",
                       "conf", "html", "htm", "srt", "vtt", "rtf", "tex", "sql"})
_PATH = {"type": "string", "maxLength": 1024}
_ENTRY = {"type": "object", "properties": {"name": {"type": "string"}, "type": {"type": "string"},
                                          "size": {"type": "integer"}, "modified": {"type": "string"}}}
_ANN = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True}

TOOLS = [
    {"name": "list_directory", "title": "List directory",
     "description": "List one level of folders and files under a path in the DingTalk Drive space. Read-only.",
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
     "description": "Size, type and modified time of one file or folder in the DingTalk Drive space. Read-only.",
     "inputSchema": {"type": "object", "properties": {"path": _PATH}, "required": ["path"], "additionalProperties": False},
     "outputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "type": {"type": "string"},
                                                       "size": {"type": "integer"}, "modified": {"type": "string"},
                                                       "is_text": {"type": "boolean"}}},
     "annotations": _ANN},
    {"name": "read_text_file", "title": "Read text file",
     "description": "Read the beginning of a plain-text file in the DingTalk Drive space (max 256 KB). Read-only.",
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
    keys = ("DT_APP_KEY", "DT_APP_SECRET", "DT_SPACE_ID", "DT_UNION_ID")
    vals = {k: (os.environ.get(k) or "").strip() for k in keys}
    if not all(vals.values()):
        raise ToolError("not_configured")
    return vals


def safe_path(path: str) -> list[str]:
    p = str(path or "").replace("\\", "/").strip().strip("/")
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if any(x == ".." for x in parts) or len(p) > 1024 or "\x00" in p:
        raise ToolError("bad_path")
    return parts


def _https(host: str, method: str, path: str, headers: dict, body: bytes = b"", max_body: int = BODY_MAX) -> tuple:
    if host != API_HOST and not host.endswith(DOWNLOAD_SUFFIXES):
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


def _json(body: bytes) -> dict:
    try:
        d = json.loads(body)
    except ValueError:
        raise ToolError("bad_response") from None
    return d if isinstance(d, dict) else {}


def _status_error(status: int) -> ToolError:
    return ToolError({400: "bad_request", 401: "auth_failed", 403: "forbidden", 404: "not_found"}.get(status, f"http_{status}"))


def _token(cfg: dict) -> str:
    body = json.dumps({"appKey": cfg["DT_APP_KEY"], "appSecret": cfg["DT_APP_SECRET"]}).encode()
    status, _h, data = _https(API_HOST, "POST", "/v1.0/oauth2/accessToken", {"Content-Type": "application/json"}, body)
    if status != 200:
        raise ToolError("auth_failed")
    tok = _json(data).get("accessToken")
    if not tok:
        raise ToolError("auth_failed")
    return str(tok)


def _api(tok: str, method: str, path: str, body: bytes = b"") -> dict:
    status, _h, data = _https(API_HOST, method, path, {"x-acs-dingtalk-access-token": tok, "Content-Type": "application/json"},
                              body)
    if status != 200:
        raise _status_error(status)
    return _json(data)


def _children(cfg: dict, tok: str, parent: str, limit: int = LIST_MAX) -> tuple[list[dict], bool]:
    out: list[dict] = []
    token = ""
    while True:
        q = {"unionId": cfg["DT_UNION_ID"], "parentId": parent, "maxResults": str(PAGE)}
        if token:
            q["nextToken"] = token
        d = _api(tok, "GET", f"/v1.0/storage/spaces/{urllib.parse.quote(cfg['DT_SPACE_ID'])}/dentries?"
                             + urllib.parse.urlencode(q))
        out += [x for x in d.get("dentries") or [] if isinstance(x, dict)]
        token = str(d.get("nextToken") or "")
        if not token or len(out) >= limit:
            return out[:limit], bool(token) or len(out) > limit


def _entry(x: dict) -> dict:
    return {"name": str(x.get("name") or ""), "type": "dir" if str(x.get("type") or "").upper() == "FOLDER" else "file",
            "size": int(x.get("size") or 0), "modified": str(x.get("modifiedTime") or "")}


def _resolve(cfg: dict, tok: str, parts: list[str]) -> dict | None:
    """按文件夹名一级级往下找；根 = {"id": "0", "type": "FOLDER"}。找不到 → None。"""
    cur: dict = {"id": "0", "type": "FOLDER", "name": ""}
    for name in parts:
        if str(cur.get("type") or "").upper() != "FOLDER":
            return None
        kids, _more = _children(cfg, tok, str(cur.get("id")), limit=1000)
        nxt = next((k for k in kids if str(k.get("name") or "") == name), None)
        if nxt is None:
            return None
        cur = nxt
    return cur


def list_directory(args: dict) -> dict:
    cfg = _cfg()
    parts = safe_path(args.get("path", ""))
    tok = _token(cfg)
    node = _resolve(cfg, tok, parts)
    if node is None or str(node.get("type") or "").upper() != "FOLDER":
        raise ToolError("not_found")
    kids, more = _children(cfg, tok, str(node.get("id")))
    return {"path": "/".join(parts), "entries": [_entry(k) for k in kids], "truncated": more}


def search_files(args: dict) -> dict:
    cfg = _cfg()
    kw = str(args.get("query") or "").strip().lower()
    if not kw or len(kw) > 100:
        raise ToolError("bad_query")
    parts = safe_path(args.get("path", ""))
    tok = _token(cfg)
    start = _resolve(cfg, tok, parts)
    if start is None:
        raise ToolError("not_found")
    queue, seen, hits = [(str(start.get("id")), "/".join(parts), 0)], 0, []
    while queue and seen < SEARCH_DIRS:
        fid, rel, depth = queue.pop(0)
        seen += 1
        try:
            kids, _more = _children(cfg, tok, fid)
        except ToolError:
            continue
        for k in kids:
            e = _entry(k)
            child = f"{rel}/{e['name']}".strip("/")
            if kw in e["name"].lower():
                hits.append({**e, "name": child})
                if len(hits) >= SEARCH_HITS:
                    return {"matches": hits, "truncated": True}
            if e["type"] == "dir" and depth + 1 < SEARCH_DEPTH:
                queue.append((str(k.get("id")), child, depth + 1))
    return {"matches": hits, "truncated": bool(queue)}


def _is_text(name: str) -> bool:
    return ("." in name) and name.rsplit(".", 1)[-1].lower() in TEXT_EXTS


def get_file_info(args: dict) -> dict:
    cfg = _cfg()
    parts = safe_path(args.get("path", ""))
    if not parts:
        raise ToolError("bad_path")
    node = _resolve(cfg, _token(cfg), parts)
    if node is None:
        raise ToolError("not_found")
    e = _entry(node)
    return {"path": "/".join(parts), "type": e["type"], "size": e["size"], "modified": e["modified"],
            "is_text": e["type"] == "file" and _is_text(e["name"])}


def read_text_file(args: dict) -> dict:
    cfg = _cfg()
    parts = safe_path(args.get("path", ""))
    if not parts:
        raise ToolError("bad_path")
    try:
        n = max(1, min(int(args.get("max_bytes") or TEXT_DEFAULT_BYTES), TEXT_MAX_BYTES))
    except (TypeError, ValueError):
        raise ToolError("bad_max_bytes") from None
    if not _is_text(parts[-1]):
        raise ToolError("not_text")
    tok = _token(cfg)
    node = _resolve(cfg, tok, parts)
    if node is None or str(node.get("type") or "").upper() == "FOLDER":
        raise ToolError("not_found")
    q = urllib.parse.urlencode({"unionId": cfg["DT_UNION_ID"]})
    info = _api(tok, "POST", f"/v1.0/storage/spaces/{urllib.parse.quote(cfg['DT_SPACE_ID'])}/dentries/"
                             f"{urllib.parse.quote(str(node.get('id')))}/downloadInfos/query?{q}", b"{}")
    sig = info.get("headerSignatureInfo") or {}
    urls = [u for u in sig.get("resourceUrls") or [] if isinstance(u, str)]
    if not urls:
        raise ToolError("bad_response")
    u = urllib.parse.urlsplit(urls[0])
    if u.scheme != "https" or not (u.hostname or "").endswith(DOWNLOAD_SUFFIXES):
        raise ToolError("blocked_endpoint")
    hdrs = {str(k): str(v) for k, v in (sig.get("headers") or {}).items() if isinstance(k, str)}
    status, h, body = _https(u.hostname or "", "GET", u.path + ("?" + u.query if u.query else ""),
                             {**hdrs, "Range": f"bytes=0-{n - 1}"}, max_body=n)
    if status not in (200, 206):
        raise _status_error(status)
    if b"\x00" in body[:8192]:
        raise ToolError("not_text")
    total = int(node.get("size") or 0) or len(body)
    raw = body[:n]
    for enc in ("utf-8-sig", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    return {"path": "/".join(parts), "size": total, "text": text, "truncated": total > len(raw)}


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
