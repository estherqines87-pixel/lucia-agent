"""导出开放接口的 OpenAPI 子集——只含 `/v1`（给企业的 IT / 连接器开发用）。

用法
- 只留 `/v1/*` 路径与它们引用到的结构（components.schemas 按引用闭包裁剪）；内部 / 后台接口一个都不出现；
- 加上钥匙认证说明（Authorization: Bearer lk_…）、服务器地址占位、统一错误形状；
- 说明文字只写积分口径，不出现任何模型名 / 厂商名（脚本末尾自检，出现就失败退出）。
"""
from __future__ import annotations

import json
import os
import re
import sys
import warnings

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
warnings.filterwarnings("ignore")

_BANNED = re.compile(r"(?i)claude|anthropic|openai|gpt|gemini|haiku|sonnet|opus|token|美元|模型")
_ERROR_SCHEMA = {
    "type": "object", "required": ["ok", "error"],
    "properties": {"ok": {"type": "boolean", "enum": [False]},
                   "error": {"type": "object", "required": ["code", "message"],
                             "properties": {"code": {"type": "string"}, "message": {"type": "string"}}}},
}


def _refs(obj: object, out: set[str]) -> None:
    if isinstance(obj, dict):
        r = obj.get("$ref")
        if isinstance(r, str) and r.startswith("#/components/schemas/"):
            out.add(r.rsplit("/", 1)[-1])
        for v in obj.values():
            _refs(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _refs(v, out)


def subset(spec: dict) -> dict:
    paths = {p: v for p, v in (spec.get("paths") or {}).items() if p.startswith("/v1/")}
    all_schemas = (spec.get("components") or {}).get("schemas") or {}
    keep: set[str] = set()
    _refs(paths, keep)
    while True:            # 引用闭包（结构里再引用别的结构）
        more: set[str] = set()
        for n in keep:
            _refs(all_schemas.get(n, {}), more)
        if more <= keep:
            break
        keep |= more
    for item in paths.values():
        for op in item.values():
            if isinstance(op, dict):
                op["security"] = [{"LuciaKey": []}]
                op.setdefault("responses", {})["default"] = {
                    "description": "Error / 错误",
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/OpenApiError"}}}}
    schemas = {n: all_schemas[n] for n in sorted(keep) if n in all_schemas}
    schemas["OpenApiError"] = _ERROR_SCHEMA
    return {
        "openapi": spec.get("openapi", "3.1.0"),
        "info": {"title": "Lucia Open API", "version": "v1",
                 "description": "企业自己的系统调用自己那套 Lucia 的接口（按积分计费）。完整说明见 docs/开放接口_API文档.md。\n"
                                "Call your own Lucia instance from your company systems (billed in points)."},
        "servers": [{"url": "https://YOUR-LUCIA-HOST"}],
        "paths": paths,
        "components": {"schemas": schemas,
                       "securitySchemes": {"LuciaKey": {"type": "http", "scheme": "bearer",
                                                        "description": "lk_… key from Settings → Open API"}}},
    }


def main() -> int:
    from poc_pharma.main import app
    out_path = sys.argv[1] if len(sys.argv) > 1 else "docs/open_api_v1.json"
    sub = subset(app.openapi())
    text = json.dumps(sub, ensure_ascii=False, indent=1, sort_keys=True)
    bad = _BANNED.findall(text)
    if bad:
        print(f"[export_open_api_v1] 说明里出现了不该出现的词：{sorted(set(bad))}", file=sys.stderr)
        return 1
    leak = [p for p in sub["paths"] if not p.startswith("/v1/")]
    if leak:
        print(f"[export_open_api_v1] 混进了非 /v1 路径：{leak}", file=sys.stderr)
        return 1
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print(f"[export_open_api_v1] wrote {out_path}: paths={len(sub['paths'])} schemas={len(sub['components']['schemas'])}",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
