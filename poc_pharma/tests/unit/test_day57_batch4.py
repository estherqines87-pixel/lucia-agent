"""回归：生成文件清理（运维件，纯函数）。

sweep_old_outputs：删超龄文件、删空目录、保留新文件与 root 自身、统计正确、
root 不存在不崩。配置项（内存限制/node_exporter/磁盘告警）是 compose/yml，无单测。
"""

from __future__ import annotations

import time
from pathlib import Path

from poc_pharma.shared.output_cleanup import sweep_old_outputs


def _touch(p: Path, age_hours: float, now: float) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x", encoding="utf-8")
    ts = now - age_hours * 3600
    import os
    os.utime(p, (ts, ts))


def test_删超龄保新_删空目录_root保留(tmp_path: Path) -> None:
    now = time.time()
    root = tmp_path / "generated_outputs"
    # 旧文件（100h）+ 旧子目录里的旧文件（企业视觉模式）
    _touch(root / "报价单_old.pdf", 100, now)
    _touch(root / "健康药业_company_ppt_old" / "spec.json", 100, now)
    # 新文件（1h）保留
    _touch(root / "报价单_new.pdf", 1, now)

    stats = sweep_old_outputs(root, max_age_hours=72, now_ts=now)

    assert stats["deleted_files"] == 2
    assert stats["deleted_dirs"] == 1            # 旧子目录清空后被删
    assert stats["freed_bytes"] == 2             # 两个 "x"
    assert (root / "报价单_new.pdf").exists()     # 新文件不动
    assert not (root / "报价单_old.pdf").exists()
    assert not (root / "健康药业_company_ppt_old").exists()
    assert root.exists()                          # root 本身永远保留


def test_全是新文件_零删除(tmp_path: Path) -> None:
    now = time.time()
    root = tmp_path / "out"
    _touch(root / "a.pdf", 1, now)
    _touch(root / "b.pptx", 10, now)
    stats = sweep_old_outputs(root, max_age_hours=72, now_ts=now)
    assert stats == {"deleted_files": 0, "deleted_dirs": 0, "freed_bytes": 0}
    assert (root / "a.pdf").exists() and (root / "b.pptx").exists()


def test_root不存在_不崩返回零(tmp_path: Path) -> None:
    stats = sweep_old_outputs(tmp_path / "nope", max_age_hours=72)
    assert stats == {"deleted_files": 0, "deleted_dirs": 0, "freed_bytes": 0}
