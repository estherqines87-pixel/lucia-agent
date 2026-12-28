"""最小 Kaldi 矩阵读取器（自写·替换识别镜像里的第三方读取包）。

为什么自己写：中文语音模型（FireRedASR2-AED）的上游代码只用一个第三方包读 `cmvn.ark`（CMVN 统计矩阵），那个包随包附带
的 LICENSE 是「仅限评估」的许可协议、明文禁止向第三方分发——识别镜像随产品交给客户就是分发（开源许可清点的 项）。我们只
需要「读一个 Kaldi 全矩阵」这一件事，所以按 Kaldi 公开的格式说明自己写，**未参考、未复制那个包的任何代码**。

格式依据（Kaldi 项目文档与源码·Apache-2.0）：
  · 「Kaldi I/O mechanisms」https://kaldi-asr.org/doc/io.html ——二进制对象以 ``\\0B`` 两个字节开头，没有这个头
    就按文本读；archive（.ark）是「键 + 一个空格 + 对象」首尾相接；``文件:偏移`` 指向某个对象的起点。
  · src/matrix/kaldi-matrix.cc 的 Matrix 读写 + src/base/io-funcs.h 的 WriteToken / WriteBasicType 说明——
    二进制全矩阵 = 记号 ``FM``（float32）或 ``DM``（float64）+ 一个空格 + 行数 + 列数 + 按行连续存放的数值；
    整数 = 1 个字节的长度（有符号 int32 写 4）+ 4 个字节机器序（Kaldi 写本机序；x86 与 ARM 都是小端）；
    文本全矩阵 = ``[`` + 每行一行用空白分隔的数字 + ``]``。
返回值：二进制 FM → float32 数组、DM → float64 数组（与文件里的数值逐位相同）；文本 → float64 数组。
不支持（遇到就明确报错，不猜）：压缩矩阵（CM/CM2/CM3）、向量（FV/DV）、稀疏矩阵、音频文件。
"""
from __future__ import annotations

import os
import re
import struct
from typing import Any

import numpy as np
import numpy.typing as npt

_BINARY_HEADER = b"\0B"
_DTYPES: dict[bytes, np.dtype[Any]] = {b"FM": np.dtype("<f4"), b"DM": np.dtype("<f8")}
_MAX_ELEMS = 1 << 28            # 防坏文件把内存吃光：远大于任何 CMVN / 特征矩阵
_OFFSET_SPEC = re.compile(r"^(?P<path>.+):(?P<off>\d+)$")
Mat = npt.NDArray[Any]


class KaldiFormatError(ValueError):
    """文件不是本模块支持的 Kaldi 全矩阵。"""


def load_mat(spec: str | os.PathLike[str]) -> Mat:
    """读一个 Kaldi 全矩阵。

    ``spec`` 可以是：
      · 单个对象的文件（Kaldi 用 ``WriteKaldiObject`` 直接写出的，如 ``cmvn.ark``）；
      · archive 文件（取第一条「键 + 对象」）；
      · ``archive:字节偏移``（偏移指向对象本身的起点，Kaldi 的 scp 就是这么写的）。
    """
    path = os.fspath(spec)
    offset: int | None = None
    if not os.path.isfile(path):
        m = _OFFSET_SPEC.match(path)
        if m and os.path.isfile(m.group("path")):
            path, offset = m.group("path"), int(m.group("off"))
    with open(path, "rb") as fh:
        data = fh.read()
    if offset is not None:
        if offset > len(data):
            raise KaldiFormatError(f"偏移 {offset} 超出文件长度 {len(data)}")
        return _read_object(data, offset)[0]
    pos = _skip_space(data, 0)
    if data.startswith(_BINARY_HEADER, pos) or data.startswith(b"[", pos):
        return _read_object(data, pos)[0]
    return _read_object(data, _skip_archive_key(data, pos))[0]


def _skip_space(data: bytes, pos: int) -> int:
    while pos < len(data) and data[pos:pos + 1].isspace():
        pos += 1
    return pos


def _skip_archive_key(data: bytes, pos: int) -> int:
    """archive 条目 = 键（不含空白）+ 一个空格 + 对象。返回对象起点。"""
    end = pos
    while end < len(data) and not data[end:end + 1].isspace() and data[end:end + 1] != b"\0":
        end += 1
    if end == pos or end >= len(data) or data[end:end + 1] != b" ":
        raise KaldiFormatError("不是 Kaldi 矩阵文件（开头既不是二进制头 \\0B、也不是文本矩阵 [、也不是「键 + 空格」）")
    return end + 1


def _read_object(data: bytes, pos: int) -> tuple[Mat, int]:
    if data.startswith(_BINARY_HEADER, pos):
        return _read_binary_matrix(data, pos + len(_BINARY_HEADER))
    return _read_text_matrix(data, pos)


def _read_token(data: bytes, pos: int) -> tuple[bytes, int]:
    """二进制模式的记号：非空白字符串 + 恰好一个空格。"""
    end = pos
    while end < len(data) and not data[end:end + 1].isspace():
        end += 1
    if end >= len(data) or data[end:end + 1] != b" ":
        raise KaldiFormatError("二进制矩阵记号不完整")
    return data[pos:end], end + 1


def _read_int32(data: bytes, pos: int) -> tuple[int, int]:
    """二进制整数：1 字节长度（有符号 int32 = 4）+ 4 字节小端。"""
    if pos + 5 > len(data):
        raise KaldiFormatError("二进制矩阵在读行数 / 列数时截断")
    if data[pos] != 4:
        raise KaldiFormatError(f"二进制矩阵的整数长度字节应为 4，实际 {data[pos]}")
    return struct.unpack_from("<i", data, pos + 1)[0], pos + 5


def _read_binary_matrix(data: bytes, pos: int) -> tuple[Mat, int]:
    token, pos = _read_token(data, pos)
    dtype = _DTYPES.get(token)
    if dtype is None:
        kind = token.decode("latin-1")
        if token.startswith(b"C"):
            raise KaldiFormatError(f"不支持压缩矩阵（{kind}）")
        raise KaldiFormatError(f"不支持的二进制对象（{kind}·只支持全矩阵 FM / DM）")
    rows, pos = _read_int32(data, pos)
    cols, pos = _read_int32(data, pos)
    if rows < 0 or cols < 0 or rows * cols > _MAX_ELEMS:
        raise KaldiFormatError(f"矩阵尺寸不合理：{rows}×{cols}")
    nbytes = rows * cols * dtype.itemsize
    if pos + nbytes > len(data):
        raise KaldiFormatError(f"二进制矩阵数据截断：应有 {nbytes} 字节，剩 {len(data) - pos}")
    mat = np.frombuffer(data, dtype=dtype, count=rows * cols, offset=pos).reshape(rows, cols).copy()
    return mat, pos + nbytes


def _read_text_matrix(data: bytes, pos: int) -> tuple[Mat, int]:
    pos = _skip_space(data, pos)
    if not data.startswith(b"[", pos):
        raise KaldiFormatError("文本矩阵应以 [ 开头")
    end = data.find(b"]", pos + 1)
    if end < 0:
        raise KaldiFormatError("文本矩阵缺少结尾的 ]")
    body = data[pos + 1:end].decode("ascii", errors="strict")
    rows: list[list[float]] = []
    for line in body.splitlines():
        parts = line.split()
        if parts:
            try:
                rows.append([float(x) for x in parts])
            except ValueError as exc:
                raise KaldiFormatError(f"文本矩阵里有不是数字的内容：{line.strip()[:40]}") from exc
    if not rows:
        return np.zeros((0, 0), dtype=np.float64), end + 1
    width = len(rows[0])
    if any(len(r) != width for r in rows):
        raise KaldiFormatError("文本矩阵各行列数不一致")
    return np.array(rows, dtype=np.float64), end + 1
