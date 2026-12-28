"""MCP 登记表（MCP 接入首批）。

**只有厂商随版本登记**：这张表是代码里的常量，跟着镜像发；客户在界面上只能「看 / 停用」，**不能自己加任意 MCP 服务器**
（安全边界·调研报告十二节 / 附录 P9 §5.2 §6）。聊天里也绝不能新增启动命令。

每个登记项钉死三样东西，任何一样对不上网关就拒绝：
1. **服务器代码指纹 code_pin**：服务器脚本的「规范化语法树」sha256。为什么不用文件 sha256：出厂构建会机器剥离 .py 的注
   释和 docstring，客户镜像里的文件字节和仓库里的不一样；语法树去掉注释和独立字符串语句后两边完全相同，而**逻辑改了一
   个字符指纹就变**。锁：test_v1020_mcp 用真剥离器验「剥离前后指纹不变」。
2. **每个工具的描述指纹 pin**：sha256(name + description + inputSchema + outputSchema)，
   防「批准后偷改描述」（rug pull）。每次调用前先 tools/list 比对，不一致就冻结该工具 + 告警，
   要等厂商重审、随新版本登记新指纹才解冻（客户解不了）。
3. **人工定的级别 level**：read / write / external。**不信服务器自报的注解**（规范原文：注解是 hints、
   来自不可信服务器时不可信；默认值本就是 destructiveHint=true）。首批只放 read。

发给模型的永远是 Lucia 自己审过的三个只读工具描述（shared/mcp_tool.py），服务器自己的描述只用来钉指纹。
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LEVEL_READ = "read"
LEVEL_WRITE = "write"          # 可逆写（留位：将来必须走审批单）
LEVEL_EXTERNAL = "external"    # 不可逆 / 对外（留位：审批单 + Nova 风控）
LEVELS = (LEVEL_READ, LEVEL_WRITE, LEVEL_EXTERNAL)
# 首批开放的级别（只开只读）。写类要开，先把 mcp_gateway._write_gate 接上审批单。
OPEN_LEVELS = frozenset({LEVEL_READ})

# 永不登记的工具：能「写脚本运行 / 执行命令 / 跑代码」的一律不接（零 shell 铁律·含达芬奇内置 MCP 的
# 写脚本运行能力）；通讯录类一律不接（架构决策 5：绝不调飞书通讯录——飞书官方远程 MCP 自带
# search-user / get-user）。按工具名判，登记表自检与运行时都过这一道。
FORBIDDEN_NAME = re.compile(
    r"(exec|eval|shell|bash|powershell|script|command|cmd|spawn|subprocess|terminal|python|"
    r"run_|_run|code_interpreter|sandbox|sql)", re.I)
FORBIDDEN_CONTACTS = re.compile(r"(contact|search[-_]?user|get[-_]?user|list[-_]?users|department|通讯录)", re.I)
# 只读工具名里不该出现的写动词（防人工定级定错：名字像写的工具不许登记成只读）
_WRITE_VERBS = re.compile(
    r"(write|delete|remove|move|rename|create|put|upload|update|edit|patch|insert|drop|chmod|chown|"
    r"share|publish|send|copy|mkdir|rmdir|truncate|append|set_)", re.I)

_PKG_ROOT = Path(__file__).resolve().parents[1]   # poc_pharma/


@dataclass(frozen=True)
class ToolSpec:
    name: str        # 服务器侧的 MCP 工具名
    level: str       # 人工定级（read / write / external）
    pin: str         # sha256(name + description + inputSchema + outputSchema)


@dataclass(frozen=True)
class ServerSpec:
    id: str                       # 稳定标识（界面、留痕、权限都用它）
    label: str                    # 界面中文名（前端 t() 翻译）
    script: str                   # 服务器脚本，相对 poc_pharma/（测试替身可给绝对路径）
    code_pin: str                 # 规范化语法树 sha256
    tools: tuple[ToolSpec, ...]
    roles: frozenset[str]         # 谁能让 AI 用它（与「服务器文件夹导入」同口径：老板 + 经理）
    host_env: str                 # 隔离容器地址的环境变量名
    host_default: str             # 隔离容器默认地址（compose 服务名）
    env_keys: frozenset[str]      # 允许传给服务器进程的环境变量（凭证）——其余一个都不给
    needs: str                    # 开启前提：import_dir（装机配了公司文件夹）/ s3（老板配了云存储）

    def tool(self, name: str) -> ToolSpec | None:
        for t in self.tools:
            if t.name == name:
                return t
        return None


# ── 指纹 ──────────────────────────────────────────────────────────────────────────────
class _DropStrings(ast.NodeTransformer):
    """去掉所有独立字符串语句（docstring 与无副作用串）——出厂剥离器会把它们换成空串占位。"""

    def visit_Expr(self, node: ast.Expr) -> Any:
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            return None
        return self.generic_visit(node)


def _canon(node: Any) -> str:
    """跨 Python 小版本稳定的语法树序列化：只看字段（不看行号列号），跳过空值。"""
    if isinstance(node, ast.AST):
        parts = [type(node).__name__]
        for f in sorted(node._fields):
            v = getattr(node, f, None)
            if v is None or v == [] or f == "type_comment" or f == "kind":
                continue
            parts.append(f"{f}={_canon(v)}")
        return "(" + ",".join(parts) + ")"
    if isinstance(node, list):
        return "[" + ",".join(_canon(x) for x in node) + "]"
    return repr(node)


def code_fingerprint(path: str | Path) -> str:
    """服务器脚本的代码指纹。读不了 / 语法错 → 空串（必然对不上登记 → 拒绝启动）。"""
    try:
        tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return ""
    tree = _DropStrings().visit(tree)
    return hashlib.sha256(_canon(tree).encode("utf-8")).hexdigest()


def tool_fingerprint(tool: dict[str, Any]) -> str:
    """一个工具定义的指纹：名字 + 描述 + 入参结构 + 出参结构（规范 JSON）。"""
    body = {k: tool.get(k) for k in ("name", "description", "inputSchema", "outputSchema")}
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def script_path(spec: ServerSpec) -> Path:
    p = Path(spec.script)
    return p if p.is_absolute() else _PKG_ROOT / p


def forbidden(name: str) -> bool:
    return bool(FORBIDDEN_NAME.search(name or "") or FORBIDDEN_CONTACTS.search(name or ""))


# ── 登记表（厂商随版本登记；改服务器代码或工具描述 = 必须同时改这里，测试会红）───────────
_RO = LEVEL_READ

SERVERS: dict[str, ServerSpec] = {
    "company_files": ServerSpec(
        id="company_files",
        label="公司文件服务器",
        script="mcp_servers/fs_readonly.py",
        code_pin="8637b6d128c4fea4cbf40f1484a8903940fd504d8121f47c4a671090c0822f02",
        tools=(
            ToolSpec("list_directory", _RO, "108d3010d0fab5fc02bc9da7c8eac97e146fb9642207c2fb07696a1e3a13fd48"),
            ToolSpec("search_files", _RO, "fa44bea51a964b081e83869b3989e19ee8475b33d8eae81336ef8ae34d86fae7"),
            ToolSpec("get_file_info", _RO, "bb3a6c4885f57278817f508c9e4bb55725bcfee689eb897c910c598893ae1b8a"),
            ToolSpec("read_text_file", _RO, "503480e15d285ad610bda53f9a418ca1c3a1848daea0c11944c71e6b9fe10422"),
        ),
        roles=frozenset({"boss", "manager"}),
        host_env="MCP_FILES_URL",
        host_default="http://mcpfiles:8000",
        env_keys=frozenset({"MCP_FS_ROOT"}),
        needs="import_dir",
    ),
    "cloud_storage": ServerSpec(
        id="cloud_storage",
        label="云存储",
        script="mcp_servers/s3_readonly.py",
        code_pin="ad6d1ab2840fbe3a2f6b184ab543579717bfa14b1cc1a70a1f4b8b24bb2c1045",
        tools=(
            ToolSpec("list_buckets", _RO, "046ec273406b2dbdd11eb375dfb135f22040845909371262a9f99ba7aab06a97"),
            ToolSpec("list_objects", _RO, "fca2ae249ca01dbcdb4bab64eda1bb9be3cb222fc1529808d624205fc5bbaf7c"),
            ToolSpec("search_objects", _RO, "3849a7e0b6de182ed65f14697f440492636183fae50e9caecf6530f7f2a6d985"),
            ToolSpec("head_object", _RO, "8a4de853990b14b611cbdd60b77add27d6e63370d1e05724c32d20a911d0955d"),
            ToolSpec("read_text_object", _RO, "5fc5c98a8d327a2245f19c47d97cc65aac102899c57855455f9787f94493359d"),
        ),
        roles=frozenset({"boss", "manager"}),
        host_env="MCP_CLOUD_URL",
        host_default="http://mcpcloud:8000",
        # S3_BLOCK_CIDRS：隔离容器（mcp_host）启动时算出自己各网卡所在子网、传给服务器进程——对象存储地址落在容器自身子网里（=
        # 冒充对象存储去探同网段别的容器）一律拒。调用方传的会被 mcp_host 覆盖。
        env_keys=frozenset({"S3_ENDPOINT", "S3_REGION", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY",
                            "S3_PATH_STYLE", "S3_BUCKETS", "S3_BLOCK_CIDRS"}),
        needs="s3",
    ),
    # ── 文件服务器更多来源：都在 mcpcloud 隔离容器里跑（要连客户的 NAS / 微软 / 钉钉）·凭证配齐才点亮 ──
    "nas_webdav": ServerSpec(
        id="nas_webdav",
        label="NAS（WebDAV）",
        script="mcp_servers/webdav_readonly.py",
        code_pin="a229f344edd6c15420a54c4abf606a43fcc9e5d2c26af590f25153bfb0f233b9",
        tools=(
            ToolSpec("list_directory", _RO, "010f5298edf2afc8bbbab18ef016b7a1f1c4c353b3af4a8ef03c50e58109df1b"),
            ToolSpec("search_files", _RO, "6983072846d9dcbdedcdd9c06b670b7d8246c4e390dbc527492e49b25ab27445"),
            ToolSpec("get_file_info", _RO, "afb93fc1bc21aa51be628a51aa63d3e4f6ef264a7555fcecb7f019e9f8fdc823"),
            ToolSpec("read_text_file", _RO, "1fd94cf3cfbca3d777f516e5f4c6da4e5ef521524d25b97049af2c4925d95e96"),
        ),
        roles=frozenset({"boss", "manager"}),
        host_env="MCP_CLOUD_URL",
        host_default="http://mcpcloud:8000",
        env_keys=frozenset({"WEBDAV_URL", "WEBDAV_USER", "WEBDAV_PASSWORD"}),
        needs="nas_webdav",
    ),
    "sharepoint": ServerSpec(
        id="sharepoint",
        label="SharePoint",
        script="mcp_servers/sharepoint_readonly.py",
        code_pin="c6d80b72c99e3d8961a6fbe60a85d2281b48d5d09d8d90a3cce65c2daf243254",
        tools=(
            ToolSpec("list_directory", _RO, "460c78a03f492610f21aa653dd678e9a7dfeae66e67da216ef2d250c932437a2"),
            ToolSpec("search_files", _RO, "502b97556819b52a8c3812021c47da4de347a84af2c9029c1a6cff121c90d56b"),
            ToolSpec("get_file_info", _RO, "f6c3a0d6832059902d4f3309198aeadc2198a7ba009f5cda41f69e2a388d4d10"),
            ToolSpec("read_text_file", _RO, "fa4d8f628fc3a2e5a85068eeb79f91ded5a86ede5ed7820e768959a5595c15c4"),
        ),
        roles=frozenset({"boss", "manager"}),
        host_env="MCP_CLOUD_URL",
        host_default="http://mcpcloud:8000",
        env_keys=frozenset({"SP_TENANT_ID", "SP_CLIENT_ID", "SP_CLIENT_SECRET", "SP_SITE_ID", "SP_DRIVE_ID"}),
        needs="sharepoint",
    ),
    "dingtalk_drive": ServerSpec(
        id="dingtalk_drive",
        label="钉钉网盘",
        script="mcp_servers/dingtalk_drive_readonly.py",
        code_pin="398381c973ecf4f8caebc216ac1b24a1914c3904387d7b79215e96a74a1ef66c",
        tools=(
            ToolSpec("list_directory", _RO, "393ff528cb2fefdea944b4f6f6f482400808f8056be728795d1248b0fdb6d0dc"),
            ToolSpec("search_files", _RO, "6983072846d9dcbdedcdd9c06b670b7d8246c4e390dbc527492e49b25ab27445"),
            ToolSpec("get_file_info", _RO, "fab3e485662ed4a07cc2f04b6f2b1155a1a1ce7e3c9884b9ca1cd9d3a59f277b"),
            ToolSpec("read_text_file", _RO, "4f945ce12ceea3562dddf5ef36c367f209c98d0d75ea3e58c47570c6f796727c"),
        ),
        roles=frozenset({"boss", "manager"}),
        host_env="MCP_CLOUD_URL",
        host_default="http://mcpcloud:8000",
        env_keys=frozenset({"DT_APP_KEY", "DT_APP_SECRET", "DT_SPACE_ID", "DT_UNION_ID"}),
        needs="dingtalk_drive",
    ),
}

_KNOWN_ROLES = frozenset({"boss", "manager", "sales", "ops", "hr", "default"})


def get(server_id: str) -> ServerSpec | None:
    return SERVERS.get(str(server_id or ""))


def validate(servers: dict[str, ServerSpec] | None = None) -> list[str]:
    """登记表自检：返回问题清单（空 = 合格）。测试与网关启动都跑。"""
    problems: list[str] = []
    for sid, s in (servers if servers is not None else SERVERS).items():
        if sid != s.id:
            problems.append(f"{sid}: id 不一致")
        if not re.fullmatch(r"[0-9a-f]{64}", s.code_pin or ""):
            problems.append(f"{sid}: 代码指纹缺失")
        if not s.roles or not s.roles <= _KNOWN_ROLES:
            problems.append(f"{sid}: 角色非法")
        if "default" in s.roles:
            problems.append(f"{sid}: 不许给所有人")
        names = [t.name for t in s.tools]
        if len(names) != len(set(names)):
            problems.append(f"{sid}: 工具重名")
        for t in s.tools:
            if t.level not in LEVELS:
                problems.append(f"{sid}.{t.name}: 级别非法")
            if forbidden(t.name):
                problems.append(f"{sid}.{t.name}: 属于永不登记的工具（执行类 / 通讯录类）")
            if t.level == LEVEL_READ and _WRITE_VERBS.search(t.name):
                problems.append(f"{sid}.{t.name}: 名字像写操作却登记成只读")
            if not re.fullmatch(r"[0-9a-f]{64}", t.pin or ""):
                problems.append(f"{sid}.{t.name}: 描述指纹缺失")
    return problems


def verify_listing(spec: ServerSpec, tools: list[dict[str, Any]]) -> dict[str, Any]:
    """tools/list 的结果对登记表：哪些可用、哪些描述被改了、哪些没登记、哪些登记了却没出现。纯函数。"""
    ok: dict[str, str] = {}
    mismatch: dict[str, str] = {}
    unregistered: list[str] = []
    seen: set[str] = set()
    for t in tools if isinstance(tools, list) else []:
        if not isinstance(t, dict):
            continue
        name = str(t.get("name") or "")
        seen.add(name)
        ts = spec.tool(name)
        if ts is None or forbidden(name):
            unregistered.append(name)
            continue
        got = tool_fingerprint(t)
        if got != ts.pin:
            mismatch[name] = got
        else:
            ok[name] = ts.level
    missing = [t.name for t in spec.tools if t.name not in seen]
    return {"ok": ok, "mismatch": mismatch, "unregistered": sorted(unregistered), "missing": missing}
