"""知识库 zip 压缩包上传。

测 dashboard_api._expand_zip 纯函数：解包/中文名转码/跳非文档/防 zip 炸弹三闸。
价格红线正交：只管文件进出，不碰价格。
"""
from __future__ import annotations

import io
import zipfile

from poc_pharma.dashboard_api import _expand_zip

CAP = 20 * 1024 * 1024


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_gbk_member_names():
    """Windows 压缩的中文文件名（GBK 字节、无 UTF-8 flag）必须还原，不许乱码。

    Python zipfile 写非 ASCII 名会强制打 UTF-8 flag，模拟不了 Windows 包——
    用等长 ASCII 占位名写包，再在原始字节里替换成 GBK 字节（flag 保持 0）。
    """
    gbk = "价目表.txt".encode("gbk")            # 6+4=10 字节
    placeholder = b"AAAAAA.txt"                  # 同为 10 字节
    assert len(gbk) == len(placeholder)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(placeholder.decode("ascii"), b"data")
    raw = buf.getvalue().replace(placeholder, gbk)
    out, _ = _expand_zip("w.zip", raw, CAP)
    assert out and out[0][0] == "价目表.txt"


def test_corrupt_zip_honest_fail():
    out, failed = _expand_zip("坏包.zip", b"not a zip at all", CAP)
    assert out == []
    assert failed and "压缩包损坏" in failed[0]["note"]


def test_member_over_cap_rejected():
    raw = _make_zip({"大文件.txt": b"x" * 10})
    # cap 设 5 字节逼出超限分支
    out, failed = _expand_zip("z.zip", raw, 5)
    assert out == []
    assert any("上限" in f["note"] for f in failed)


def test_entry_count_capped_at_200():
    raw = _make_zip({f"f{i}.txt": b"x" for i in range(205)})
    out, failed = _expand_zip("many.zip", raw, CAP)
    assert len(out) == 200
    assert any("只取前 200" in f["note"] for f in failed)
