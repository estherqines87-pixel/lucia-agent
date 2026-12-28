"""导出成片预设的前端副本（专业视频全做·G3 成片引擎）。

用法：python scripts/export_video_presets.py            （写 frontend/src/videoPresets.gen.ts）
预设唯一来源是 poc_pharma/shared/video_presets.py；前端副本给「成片」卡实时预览 / 演示模式用（真实环境以
/api/content/meta 的 video_presets 为准）。改了预设忘了重新导出 → test_v1020_render 逐字节比对必红。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from poc_pharma.shared import video_presets  # noqa: E402

out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend", "src", "videoPresets.gen.ts")
with open(out, "w", encoding="utf-8") as f:
    f.write(video_presets.gen_ts())
print(f"[export_video_presets] wrote {out}", file=sys.stderr)
