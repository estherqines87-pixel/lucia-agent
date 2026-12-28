"""导出各平台发布要求规则表的前端副本（内容中心「每个平台一块」）。

用法：python scripts/export_platform_rules.py            （写 frontend/src/platformRules.gen.ts）
规则表唯一来源是 poc_pharma/shared/platform_rules.py；前端副本只给演示模式 / 旧后端兜底用（真实环境以
/api/content/meta 的 rules 为准）。改了规则表忘了重新导出 → test_platform_rules_1020 逐字节比对必红。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from poc_pharma.shared import platform_rules  # noqa: E402

out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend", "src", "platformRules.gen.ts")
with open(out, "w", encoding="utf-8") as f:
    f.write(platform_rules.gen_ts())
print(f"[export_platform_rules] wrote {out}", file=sys.stderr)
