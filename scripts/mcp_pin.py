"""【厂商用】算 MCP 服务器的登记指纹（MCP 接入首批）。

用法：python scripts/mcp_pin.py                  # 打印登记表里每个服务器的代码指纹 + 每个工具的描述指纹
      python scripts/mcp_pin.py --check          # 与登记表比对，不一致退出码 1（发版前跑）

流程（新服务器 / 服务器改了代码或工具描述）：先人工审代码与每个工具（只读？能不能跑命令？碰不碰通讯录？），
再跑本脚本拿指纹，填进 poc_pharma/shared/mcp_registry.py 的 SERVERS，随版本发。**客户机上不跑这个**。
只拉起服务器问 tools/list，不调用任何工具。
"""
from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from poc_pharma.shared import mcp_registry as reg  # noqa: E402
from poc_pharma.shared import mcp_stdio  # noqa: E402


async def _listing(spec: reg.ServerSpec) -> list[dict]:
    res = await mcp_stdio.run_session(spec, call=None, env={}, timeout=20.0, max_bytes=1 << 20,
                                      verify_code=False)
    return list(res.get("tools") or [])


async def main() -> int:
    check = "--check" in sys.argv[1:]
    bad = 0
    for sid, spec in reg.SERVERS.items():
        code = reg.code_fingerprint(reg.script_path(spec))
        flag = "" if code == spec.code_pin else "  ← 与登记不一致"
        bad += bool(flag)
        print(f"[{sid}] code_pin={code}{flag}")
        for t in await _listing(spec):
            pin = reg.tool_fingerprint(t)
            ts = spec.tool(str(t.get("name")))
            note = "未登记" if ts is None else ("" if ts.pin == pin else "← 与登记不一致")
            bad += bool(note)
            print(f"    {t.get('name')}: {pin} {note}")
    if check and bad:
        print(f"[mcp_pin] {bad} 处与登记表不一致", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
