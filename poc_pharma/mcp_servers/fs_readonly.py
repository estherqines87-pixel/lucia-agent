"""公司文件服务器·只读 MCP 服务器（MCP 接入首批）。

只读访问一个目录：装机 .env 的 LUCIA_IMPORT_DIR 只读挂到容器 /import（与内容中心「服务器文件夹导入」同一个目录），
由环境变量 MCP_FS_ROOT 指定。**只有四个只读工具**：列一层目录 / 按文件名搜 / 看文件信息 / 读纯文本文件。
没有任何写、删、改名、建目录、执行的工具——官方 filesystem 参考服务器里那几个写工具这里根本不存在。

为什么自己写而不用官方 filesystem 参考服务器：官方那个要 Node 运行时（客户镜像里没有），官方自己写明
「reference implementations… not as production-ready」，而且带写工具；我们只要它的只读子集，
一个标准库单文件更好审、更好钉指纹。

路径安全（与 content_upload._inside 同口径）：只收相对路径；拒空字节/绝对路径/盘符；解析符号链接后
必须仍在根目录里（防 ../ 穿越与链接逃逸）；读文件用 O_NOFOLLOW 并核对是普通文件。隐藏文件不列不搜。
"""
from __future__ import annotations

import json
import mimetypes
import os
import re
import stat
import sys
import time

SERVER_NAME = "lucia-company-files"
SERVER_VERSION = "1.0.0"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2026-07-28")
LIST_MAX = 500            # 一层最多列多少项
SEARCH_VISIT_MAX = 20000  # 一次搜索最多看多少个条目
SEARCH_HITS_MAX = 100     # 一次搜索最多返回多少条
SEARCH_DEPTH = 12         # 最深搜几层
READ_MAX_BYTES = 1048576  # 读文本最多读 1MB
READ_DEFAULT_CHARS = 12000
READ_MAX_CHARS = 50000
TEXT_EXTS = frozenset({
    "txt", "md", "markdown", "csv", "tsv", "json", "xml", "yaml", "yml", "log", "ini", "cfg", "conf",
    "html", "htm", "srt", "vtt", "rtf", "tex", "sql",
})

_PATH_SCHEMA = {"type": "string", "maxLength": 1024,
                "description": "Path relative to the shared folder root; empty string means the root."}
_ENTRY = {"type": "object", "properties": {
    "name": {"type": "string"}, "path": {"type": "string"}, "type": {"type": "string", "enum": ["dir", "file"]},
    "size": {"type": "integer"}, "modified": {"type": "string"}}}

TOOLS = [
    {
        "name": "list_directory",
        "title": "List directory",
        "description": "List one level of a directory inside the read-only shared folder. Hidden entries and links "
                       "that point outside the folder are skipped. Read-only.",
        "inputSchema": {"type": "object", "properties": {"path": _PATH_SCHEMA}, "additionalProperties": False},
        "outputSchema": {"type": "object", "properties": {
            "path": {"type": "string"}, "entries": {"type": "array", "items": _ENTRY},
            "truncated": {"type": "boolean"}}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "search_files",
        "title": "Search files by name",
        "description": "Search file and folder names (case-insensitive substring) under a directory of the read-only "
                       "shared folder. Bounded depth and result count. Read-only.",
        "inputSchema": {"type": "object", "properties": {
            "query": {"type": "string", "minLength": 1, "maxLength": 100}, "path": _PATH_SCHEMA},
            "required": ["query"], "additionalProperties": False},
        "outputSchema": {"type": "object", "properties": {
            "matches": {"type": "array", "items": _ENTRY}, "truncated": {"type": "boolean"}}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "get_file_info",
        "title": "File info",
        "description": "Size, modification time and type of one file or folder in the read-only shared folder. Read-only.",
        "inputSchema": {"type": "object", "properties": {"path": _PATH_SCHEMA}, "required": ["path"],
                        "additionalProperties": False},
        "outputSchema": {"type": "object", "properties": {
            "name": {"type": "string"}, "path": {"type": "string"}, "type": {"type": "string"},
            "size": {"type": "integer"}, "modified": {"type": "string"}, "mime": {"type": "string"},
            "is_text": {"type": "boolean"}}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "read_text_file",
        "title": "Read text file",
        "description": "Read the beginning of a plain-text file (txt, md, csv, json, xml, yaml, log, html, srt and "
                       "similar) in the read-only shared folder. Binary files are refused. Read-only.",
        "inputSchema": {"type": "object", "properties": {
            "path": _PATH_SCHEMA,
            "max_chars": {"type": "integer", "minimum": 1, "maximum": READ_MAX_CHARS}},
            "required": ["path"], "additionalProperties": False},
        "outputSchema": {"type": "object", "properties": {
            "path": {"type": "string"}, "size": {"type": "integer"}, "encoding": {"type": "string"},
            "text": {"type": "string"}, "truncated": {"type": "boolean"}}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
]


class ToolError(Exception):
    """工具级错误（isError=true 回给客户端·不是协议错误）。code 是稳定的英文代号。"""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _root() -> str:
    root = os.environ.get("MCP_FS_ROOT", "/import")
    real = os.path.realpath(root)
    if not os.path.isdir(real):
        raise ToolError("root_unavailable")
    return real


def _inside(root: str, real: str) -> bool:
    return real == root or real.startswith(root.rstrip(os.sep) + os.sep)


def _has_dot_segment(rel: str) -> bool:
    """任一路径段以 . 开头（. / .. / .隐藏）→ True。隐藏文件不列不搜，也不许点名直达。"""
    return any(seg.startswith(".") for seg in rel.split("/") if seg)


def _resolve(rel: object) -> tuple[str, str]:
    """相对路径 → (根目录真实路径, 目标真实路径)。不存在/越界/带 . 开头的段 → ToolError。"""
    root = _root()
    r = str(rel or "").replace("\\", "/").strip()
    if "\x00" in r or r.startswith("/") or re.match(r"^[A-Za-z]:", r) or len(r) > 1024:
        raise ToolError("outside_root")
    if _has_dot_segment(r):
        raise ToolError("outside_root")
    target = os.path.realpath(os.path.join(root, r)) if r else root
    if not _inside(root, target):
        raise ToolError("outside_root")
    if _has_dot_segment(_rel(root, target)):        # 链接解析后落进隐藏目录也不行
        raise ToolError("outside_root")
    if not os.path.exists(target):
        raise ToolError("not_found")
    return root, target


def _rel(root: str, real: str) -> str:
    return "" if real == root else os.path.relpath(real, root).replace(os.sep, "/")


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts))


def _entry(root: str, full: str, name: str) -> dict | None:
    try:
        real = os.path.realpath(full)
        if not _inside(root, real) or _has_dot_segment(_rel(root, real)):
            return None
        st = os.stat(real)
    except OSError:
        return None
    is_dir = stat.S_ISDIR(st.st_mode)
    if not is_dir and not stat.S_ISREG(st.st_mode):
        return None
    return {"name": name, "path": _rel(root, real), "type": "dir" if is_dir else "file",
            "size": 0 if is_dir else int(st.st_size), "modified": _iso(st.st_mtime)}


def list_directory(args: dict) -> dict:
    root, target = _resolve(args.get("path", ""))
    if not os.path.isdir(target):
        raise ToolError("not_a_directory")
    entries: list[dict] = []
    truncated = False
    try:
        names = sorted(os.listdir(target), key=str.lower)
    except OSError:
        raise ToolError("unreadable") from None
    for name in names:
        if name.startswith("."):
            continue
        if len(entries) >= LIST_MAX:
            truncated = True
            break
        e = _entry(root, os.path.join(target, name), name)
        if e is not None:
            entries.append(e)
    return {"path": _rel(root, target), "entries": entries, "truncated": truncated}


def search_files(args: dict) -> dict:
    q = str(args.get("query") or "").strip().lower()
    if not q or len(q) > 100:
        raise ToolError("bad_query")
    root, start = _resolve(args.get("path", ""))
    if not os.path.isdir(start):
        raise ToolError("not_a_directory")
    matches: list[dict] = []
    visited = 0
    truncated = False
    stack: list[tuple[str, int]] = [(start, 0)]
    while stack and not truncated:
        d, depth = stack.pop()
        try:
            names = sorted(os.listdir(d), key=str.lower)
        except OSError:
            continue
        for name in names:
            if name.startswith("."):
                continue
            visited += 1
            if visited > SEARCH_VISIT_MAX or len(matches) >= SEARCH_HITS_MAX:
                truncated = True
                break
            full = os.path.join(d, name)
            e = _entry(root, full, name)
            if e is None:
                continue
            if q in name.lower():
                matches.append(e)
            # 只顺着「真实目录、且不是链接」往下走：链接即使指在根里面也不跟（防环）
            if e["type"] == "dir" and depth + 1 <= SEARCH_DEPTH and not os.path.islink(full):
                stack.append((os.path.realpath(full), depth + 1))
    return {"matches": matches, "truncated": truncated}


def _looks_text(name: str, head: bytes) -> bool:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return ext in TEXT_EXTS and b"\x00" not in head[:8192]


def get_file_info(args: dict) -> dict:
    root, target = _resolve(args.get("path", ""))
    st = os.stat(target)
    name = os.path.basename(target) if target != root else ""
    if stat.S_ISDIR(st.st_mode):
        return {"name": name, "path": _rel(root, target), "type": "dir", "size": 0,
                "modified": _iso(st.st_mtime), "mime": "", "is_text": False}
    if not stat.S_ISREG(st.st_mode):
        raise ToolError("not_a_file")
    head = b""
    try:
        fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            head = os.read(fd, 8192)
        finally:
            os.close(fd)
    except OSError:
        pass
    return {"name": name, "path": _rel(root, target), "type": "file", "size": int(st.st_size),
            "modified": _iso(st.st_mtime), "mime": mimetypes.guess_type(name)[0] or "",
            "is_text": _looks_text(name, head)}


def _decode(raw: bytes) -> tuple[str, str]:
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc), ("utf-8" if enc == "utf-8-sig" else enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8"


def read_text_file(args: dict) -> dict:
    root, target = _resolve(args.get("path", ""))
    try:
        max_chars = int(args.get("max_chars") or READ_DEFAULT_CHARS)
    except (TypeError, ValueError):
        raise ToolError("bad_max_chars") from None
    max_chars = max(1, min(max_chars, READ_MAX_CHARS))
    if not _looks_text(os.path.basename(target), b""):   # 先按扩展名拦：视频 / 图片之类不读一个字节
        raise ToolError("not_text")
    try:
        if not stat.S_ISREG(os.stat(target).st_mode):     # 开之前先看是不是普通文件：open 一个命名管道会一直挂着
            raise ToolError("not_a_file")
        fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        raise ToolError("unreadable") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ToolError("not_a_file")
        raw = os.read(fd, READ_MAX_BYTES)
    finally:
        os.close(fd)
    if not _looks_text(os.path.basename(target), raw):
        raise ToolError("not_text")
    text, enc = _decode(raw)
    truncated = len(text) > max_chars or st.st_size > READ_MAX_BYTES
    return {"path": _rel(root, target), "size": int(st.st_size), "encoding": enc,
            "text": text[:max_chars], "truncated": truncated}


_HANDLERS = {"list_directory": list_directory, "search_files": search_files,
             "get_file_info": get_file_info, "read_text_file": read_text_file}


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
            continue  # 通知（如 notifications/initialized）不回
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        try:
            result = dispatch(str(msg.get("method") or ""), params)
            _write({"jsonrpc": "2.0", "id": msg["id"], "result": result})
        except RpcError as exc:
            _write({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": exc.code, "message": exc.message}})
        except Exception:  # noqa: BLE001 - 服务器内部错不带细节回给客户端
            _write({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32603, "message": "internal error"}})


if __name__ == "__main__":
    main()
