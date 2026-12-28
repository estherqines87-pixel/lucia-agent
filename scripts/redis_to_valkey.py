#!/usr/bin/env python3
"""Redis → Valkey 迁移工具（命令行入口·开发机 / 中央机用）。逻辑全在 poc_pharma/shared/kv_migrate.py——客户机上由
自动更新器在主镜像里跑同一份代码（`python -m poc_pharma.shared.kv_migrate …`），这里只是从仓库直接调用它。

  .venv/bin/python scripts/redis_to_valkey.py inventory   --src redis://127.0.0.1:6380/0          只读盘点（不写任何东西）
  .venv/bin/python scripts/redis_to_valkey.py migrate     --src redis://旧 --dst redis://新空库      拷贝 + 逐项核对 + 指纹
  .venv/bin/python scripts/redis_to_valkey.py verify      --src … --dst …
  .venv/bin/python scripts/redis_to_valkey.py fingerprint --url … --cutoff-ms N

对源只发读命令（INFO / SCAN / TYPE / PEXPIRETIME / GET / HSCAN / LRANGE / SSCAN / ZRANGE / XINFO / XRANGE / XPENDING
/FUNCTION LIST）；目标必须是空库（不是空的直接拒绝）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from poc_pharma.shared.kv_migrate import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
