"""生成文件清理（generated_outputs 容器可写层无限增长）。

报价单/合同/PPT/产品图/企业视觉都按时间戳写进 `poc_pharma/generated_outputs/`，
异步出图完成后推回飞书即用完——文件却一直留着，容器可写层只涨不消，重建才清。
本模块定期清掉超龄产物（默认 72h，env OUTPUT_MAX_AGE_HOURS 可调）。

设计：纯函数 sweep_old_outputs（接 now_ts 便于测试）+ service_base lifespan 起后台
循环（启动清一次，之后每 6h）。覆盖所有用 service_base 的 Agent 容器（sales 写得最多）。
价格红线正交：只按 mtime 删旧文件，不读内容、不碰任何价格逻辑。
"""

from __future__ import annotations

import os
import time
from pathlib import Path

DEFAULT_ROOT = Path("poc_pharma/generated_outputs")
# /tmp 回落目录也纳入清理（writable_output_dir 在 generated_outputs 不可写时写这里）
FALLBACK_ROOT = Path("/tmp/qk_outputs")
MAX_AGE_HOURS = float(os.getenv("OUTPUT_MAX_AGE_HOURS", "72"))
SWEEP_INTERVAL_SEC = float(os.getenv("OUTPUT_SWEEP_INTERVAL_SEC", "21600"))  # 6h


def sweep_old_outputs(
    root: Path | str = DEFAULT_ROOT,
    max_age_hours: float = MAX_AGE_HOURS,
    now_ts: float | None = None,
) -> dict[str, int]:
    """删除 root 下 mtime 超过 max_age_hours 的文件，再删空目录（root 自身保留）。

    返回 {"deleted_files", "deleted_dirs", "freed_bytes"}。root 不存在 → 全 0。
    全程吞 OSError（清理是尽力而为，绝不让它拖垮调用方）。
    """
    root = Path(root)
    stats = {"deleted_files": 0, "deleted_dirs": 0, "freed_bytes": 0}
    if not root.exists():
        return stats
    cutoff = (time.time() if now_ts is None else now_ts) - max_age_hours * 3600

    # 1. 删超龄文件（自底向上遍历，便于随后删空目录）
    for dirpath, _dirs, filenames in os.walk(root, topdown=False):
        for fn in filenames:
            fp = Path(dirpath) / fn
            try:
                st = fp.stat()
                if st.st_mtime < cutoff:
                    size = st.st_size
                    fp.unlink()
                    stats["deleted_files"] += 1
                    stats["freed_bytes"] += size
            except OSError:
                continue
        # 2. 删空目录（不删 root 本身）
        if Path(dirpath) != root:
            try:
                next(os.scandir(dirpath))
            except StopIteration:
                try:
                    os.rmdir(dirpath)
                    stats["deleted_dirs"] += 1
                except OSError:
                    pass
            except OSError:
                pass
    return stats
