# ruff: noqa: N802
"""供应链钉死·识别镜像去掉「仅限评估」许可的 Kaldi 读取包：自写 kaldi_mat 按格式夹具测 + 加载点补丁锁。

格式夹具按 Kaldi 公开格式手工拼字节（不依赖任何第三方读取包）：
二进制对象 = b"\\0B" + 记号("FM"/"DM") + 空格 + [1 字节长度 4 + int32 行数] + [同上 列数] + 按行的小端数值。
"""
from __future__ import annotations

import os
import struct
import sys
import types
from pathlib import Path

import numpy as np
import pytest

from poc_pharma.shared import kaldi_mat
from poc_pharma.shared.kaldi_mat import KaldiFormatError, load_mat

ROOT = Path(__file__).resolve().parents[3]


def _bin_mat(token: bytes, rows: int, cols: int, values: list[float], fmt: str) -> bytes:
    body = b"".join(struct.pack("<" + fmt, v) for v in values)
    return (b"\0B" + token + b" " + b"\x04" + struct.pack("<i", rows) + b"\x04" + struct.pack("<i", cols) + body)


def test_二进制双精度矩阵_逐位读出(tmp_path: Path) -> None:
    vals = [1.5, -2.25, 3.0e10, 1e-300, 0.1, 7.0]
    f = tmp_path / "cmvn.ark"
    f.write_bytes(_bin_mat(b"DM", 2, 3, vals, "d"))
    m = load_mat(f)
    assert m.dtype == np.float64 and m.shape == (2, 3)
    assert m.tobytes() == np.array(vals, dtype="<f8").reshape(2, 3).tobytes()


def test_二进制单精度矩阵(tmp_path: Path) -> None:
    vals = [0.5, 1.25, -3.5, 8.0]
    f = tmp_path / "m.ark"
    f.write_bytes(_bin_mat(b"FM", 4, 1, vals, "f"))
    m = load_mat(str(f))
    assert m.dtype == np.float32 and m.shape == (4, 1)
    assert m.ravel().tolist() == vals


def test_文本矩阵(tmp_path: Path) -> None:
    f = tmp_path / "t.mat"
    f.write_bytes(b" [\n  1 2 3 \n  4.5 -5 6e2 ]\n")
    m = load_mat(f)
    assert m.dtype == np.float64 and m.tolist() == [[1, 2, 3], [4.5, -5, 600]]


def test_archive取第一条_与偏移写法(tmp_path: Path) -> None:
    first = _bin_mat(b"DM", 1, 2, [1.0, 2.0], "d")
    second = _bin_mat(b"DM", 1, 2, [3.0, 4.0], "d")
    blob = b"utt1 " + first + b"utt2 " + second
    f = tmp_path / "feats.ark"
    f.write_bytes(blob)
    assert load_mat(f).tolist() == [[1.0, 2.0]]
    off = len(b"utt1 ") + len(first) + len(b"utt2 ")
    assert load_mat(f"{f}:{off}").tolist() == [[3.0, 4.0]]


def test_压缩矩阵与向量明确拒绝(tmp_path: Path) -> None:
    f = tmp_path / "c.ark"
    f.write_bytes(b"\0BCM " + b"\x00" * 32)
    with pytest.raises(KaldiFormatError, match="压缩"):
        load_mat(f)
    f.write_bytes(b"\0BDV \x04" + struct.pack("<i", 2) + struct.pack("<dd", 1, 2))
    with pytest.raises(KaldiFormatError):
        load_mat(f)


def test_坏文件不猜(tmp_path: Path) -> None:
    f = tmp_path / "bad.ark"
    f.write_bytes(_bin_mat(b"DM", 2, 3, [1.0] * 6, "d")[:-8])            # 截断
    with pytest.raises(KaldiFormatError, match="截断"):
        load_mat(f)
    raw = bytearray(_bin_mat(b"DM", 2, 3, [1.0] * 6, "d"))
    raw[5] = 8                                                           # 整数长度字节不是 4
    f.write_bytes(bytes(raw))
    with pytest.raises(KaldiFormatError, match="长度字节"):
        load_mat(f)
    f.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")                       # 音频文件不当矩阵读
    with pytest.raises(KaldiFormatError):
        load_mat(f)
    f.write_bytes(b"\0BDM \x04" + struct.pack("<i", -1) + b"\x04" + struct.pack("<i", 3))
    with pytest.raises(KaldiFormatError, match="尺寸"):
        load_mat(f)


def test_真实cmvn若在本机_形状与校验和() -> None:
    """FireRedASR2-AED 的 cmvn.ark（本机种子目录有才测）：2×81 双精度，计数列 ≥1。"""
    p = Path(os.path.expanduser("~/lucia_work/seed/firered-aed/cmvn.ark"))
    if not p.is_file():
        pytest.skip("本机没有 FireRed 种子权重")
    m = load_mat(p)
    assert m.dtype == np.float64 and m.shape == (2, 81) and m[0, 80] >= 1


# ── 加载点补丁：上游 asr_feat.py 顶层 import 那个名字时拿到的是自写读取壳，导完不留在 sys.modules ──
_FAKE_FEAT = '''
import kaldiio
def read(p):
    return kaldiio.load_mat(p)
'''


def test_加载点补丁_上游拿到自写壳_导完撤掉(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import firered_engine as fe
    src = tmp_path / "src"
    for sub in ("data", "models/module", "tokenizer"):
        (src / "fireredasr2" / sub).mkdir(parents=True, exist_ok=True)
    (src / "fireredasr2" / "data" / "asr_feat.py").write_text(_FAKE_FEAT, encoding="utf-8")
    pkg = "lucia_fr2_t" + str(os.getpid())
    monkeypatch.setattr(fe, "SRC_DIR", str(src))
    monkeypatch.setattr(fe, "_PKG", pkg)
    monkeypatch.setitem(sys.modules, "torchaudio", types.ModuleType("torchaudio"))   # 别让 _import_pkg 的空壳留在进程里
    monkeypatch.delitem(sys.modules, fe._SHIM_NAME, raising=False)
    try:
        fe._import_pkg()
        feat = fe._import_upstream("data.asr_feat")
        assert fe._SHIM_NAME not in sys.modules, "导完必须撤掉，进程里不留这个名字"
        assert feat.kaldiio.load_mat is kaldi_mat.load_mat
        cm = tmp_path / "cmvn.ark"
        cm.write_bytes(_bin_mat(b"DM", 2, 2, [10.0, 5.0, 60.0, 5.0], "d"))
        assert feat.read(str(cm)).tolist() == [[10.0, 5.0], [60.0, 5.0]]
        assert fe._import_upstream("data.asr_feat") is feat          # 已导入的直接复用
    finally:
        for k in [k for k in sys.modules if k == pkg or k.startswith(pkg + ".")]:
            sys.modules.pop(k, None)


def test_加载点补丁_原有同名模块会被恢复(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import firered_engine as fe
    src = tmp_path / "src"
    for sub in ("data", "models/module", "tokenizer"):
        (src / "fireredasr2" / sub).mkdir(parents=True, exist_ok=True)
    (src / "fireredasr2" / "data" / "asr_feat.py").write_text(_FAKE_FEAT, encoding="utf-8")
    pkg = "lucia_fr2_r" + str(os.getpid())
    monkeypatch.setattr(fe, "SRC_DIR", str(src))
    monkeypatch.setattr(fe, "_PKG", pkg)
    monkeypatch.setitem(sys.modules, "torchaudio", types.ModuleType("torchaudio"))
    sentinel = types.ModuleType(fe._SHIM_NAME)
    monkeypatch.setitem(sys.modules, fe._SHIM_NAME, sentinel)
    try:
        fe._import_pkg()
        feat = fe._import_upstream("data.asr_feat")
        assert feat.kaldiio is not sentinel, "上游始终用自写壳，不用别处装的同名包"
        assert sys.modules[fe._SHIM_NAME] is sentinel
    finally:
        for k in [k for k in sys.modules if k == pkg or k.startswith(pkg + ".")]:
            sys.modules.pop(k, None)


def test_引擎三处上游导入都走补丁_不直接import() -> None:
    src = (ROOT / "poc_pharma/shared/firered_engine.py").read_text(encoding="utf-8")
    body = src[src.index("class FireRed"):]
    assert body.count("_import_upstream(") == 3
    assert "importlib.import_module(f\"{_PKG}" not in body
    assert "from poc_pharma.shared import kaldi_mat" in src
