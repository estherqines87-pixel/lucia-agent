"""S 路三条一并修的锁：

- S-A-04：运行时镜像（agents / kbvision 两段）删 pip / ensurepip、关 user site（PYTHONNOUSERSITE=1）；依赖巡检不再靠镜像里的 pip；
- S-B-02：二审复核模型进方案 B 清单（model_store.CATALOG·两档都带·许可已登记）；运行时绝不联网取模型（HF_HUB_OFFLINE /
  TRANSFORMERS_OFFLINE 进 Dockerfile ENV 与三份编排）；权重没到就跳过二审（只记一次日志）、到了自动启用、只认本地文件；
- S-C-02：客户编排主服务与六位同事 cap_drop ALL / pids_limit / read_only + tmpfs（与内部栈 x-hardening 同款）；
  存量客户机经 deploy_requirements 覆盖片段「只增不改」叠加同样的项；compose 真认（本机有 docker 才跑）。
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import sys
import types
from pathlib import Path
from typing import Any

import pytest
import yaml

from poc_pharma.shared import deploy_requirements as dr
from poc_pharma.shared import model_store, reranker

ROOT = Path(__file__).resolve().parents[3]
DOCKERFILE = ROOT / "Dockerfile"
AGENTS = ("orchestrator", "sales", "client", "cockpit", "concierge", "secretary", "constant")
RERANK_FILES = {"rerank/bge-reranker-base/config.json", "rerank/bge-reranker-base/onnx/model.onnx",
                "rerank/bge-reranker-base/special_tokens_map.json", "rerank/bge-reranker-base/tokenizer.json",
                "rerank/bge-reranker-base/tokenizer_config.json"}


def test_覆盖片段_只增不改_七服务加固() -> None:
    txt = dr.compose_override(False)
    assert "@@AGENT" not in txt
    ov = yaml.safe_load(txt)
    s = ov["services"]
    for n in (*AGENTS, "main"):
        assert s[n]["cap_drop"] == ["ALL"] and s[n]["read_only"] is True, n
        assert s[n]["pids_limit"] == (2048 if n == "main" else 1024), n
        assert "/tmp" in s[n]["tmpfs"] and any("generated_outputs" in t and "uid=10001" in t for t in s[n]["tmpfs"]), n
        assert s[n]["environment"]["HF_HUB_OFFLINE"] == "1" and s[n]["environment"]["TRANSFORMERS_OFFLINE"] == "1", n
        assert "embed_cache:/root/.cache/embed" in s[n]["volumes"], n
        assert not ({"image", "command", "ports", "depends_on", "container_name"} & set(s[n])), f"{n}: 片段只增不改"
    for n in AGENTS:
        assert "kbv_models:/models:ro" in s[n]["volumes"], n
    assert "kbv_models:/models" in s["main"]["volumes"] and s["main"]["mem_limit"] == "3500m"
    assert s["cockpit"]["networks"] == ["mcpnet"] and s["orchestrator"]["networks"] == ["mcpnet"]
    assert "embed_cache" in ov["volumes"] and s["kbvision"]["environment"]["HF_HUB_OFFLINE"] == "1"
    # 旧更新器一个 -e 都不传 / 各种组合都还能生成（片段守卫原有行为不变）
    for kw in ({}, {"gpu": True}, {"kv": True}, {"hostsync": True}, {"wsl": True, "subpath": True}):
        assert yaml.safe_load(dr.compose_override(**kw))["services"]["sales"]["cap_drop"] == ["ALL"]


needs_docker = pytest.mark.skipif(not shutil.which("docker"), reason="本机没有 docker")


def _fake_fastembed(monkeypatch: pytest.MonkeyPatch, seen: list[dict[str, Any]]) -> None:
    class TextCrossEncoder:
        def __init__(self, model_name: str, cache_dir: Any = None, **kw: Any) -> None:
            seen.append({"model_name": model_name, "cache_dir": cache_dir, **kw})

        def rerank(self, q: str, docs: list[str]) -> list[float]:
            return [0.5] * len(docs)
    pkg = types.ModuleType("fastembed")
    sub = types.ModuleType("fastembed.rerank")
    ce = types.ModuleType("fastembed.rerank.cross_encoder")
    ce.TextCrossEncoder = TextCrossEncoder  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fastembed", pkg)
    monkeypatch.setitem(sys.modules, "fastembed.rerank", sub)
    monkeypatch.setitem(sys.modules, "fastembed.rerank.cross_encoder", ce)
    from poc_pharma.shared import embeddings
    monkeypatch.setattr(embeddings, "_load_fastembed", lambda cls, name, cache, tag: cls(model_name=name, cache_dir=cache))


def _write_weights(root: Path) -> Path:
    d = root / "rerank/bge-reranker-base"
    (d / "onnx").mkdir(parents=True, exist_ok=True)
    for f in ("config.json", "special_tokens_map.json", "tokenizer.json", "tokenizer_config.json", "onnx/model.onnx"):
        (d / f).write_bytes(b"{}")
    return d


def test_二审_权重没到不联网只记一次_到了自动启用_只认本地(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    reranker._reset_for_test()
    monkeypatch.setattr(model_store, "ROOT", str(tmp_path / "vol"))
    monkeypatch.setattr(reranker, "RERANK_MODEL", "BAAI/bge-reranker-base")
    monkeypatch.setenv("EMBED_CACHE_DIR", str(tmp_path / "embed"))
    seen: list[dict[str, Any]] = []
    _fake_fastembed(monkeypatch, seen)
    assert reranker.weights_path() == "" and not reranker.available_offline()
    assert reranker._get_model() is None and reranker._get_model() is None
    out = capsys.readouterr().out
    assert out.count("还没到本机") == 1 and not seen, "权重没到：不加载、不联网、只记一次"
    # 下载器把权重放进数据卷 → 下一次复查自动启用，并按目录加载（specific_model_path）且只认本地（local_files_only）
    d = _write_weights(tmp_path / "vol")
    assert reranker.weights_path() == str(d) and reranker.available_offline()
    assert reranker._get_model() is None, "复查窗口内不反复探"
    reranker._next_check = 0.0
    m = reranker._get_model()
    assert m is not None and seen and seen[-1]["specific_model_path"] == str(d) and seen[-1]["local_files_only"] is True
    assert seen[-1]["cache_dir"] == str(tmp_path / "embed") and reranker._get_model() is m
    # 另一条路：fastembed 本地缓存里有（镜像烤的 / 以前下过的）→ 只认缓存，不给 specific_model_path
    reranker._reset_for_test()
    shutil.rmtree(tmp_path / "vol")
    snap = tmp_path / "embed/models--BAAI--bge-reranker-base/snapshots/2cfc18c9415c912f/onnx"
    snap.mkdir(parents=True)
    (snap / "model.onnx").write_bytes(b"x")
    assert reranker.available_offline() and reranker.weights_path() == ""
    m2 = reranker._get_model()
    assert m2 is not None and "specific_model_path" not in seen[-1] and seen[-1]["local_files_only"] is True
    # 换了别的模型名：数据卷那条路不认（只认 HF 缓存）
    monkeypatch.setattr(reranker, "RERANK_MODEL", "Xenova/ms-marco-MiniLM-L-6-v2")
    assert reranker.weights_path() == ""
    reranker._reset_for_test()


def test_二审模块里没有联网下载的口() -> None:
    src = (ROOT / "poc_pharma/shared/reranker.py").read_text(encoding="utf-8")
    assert "local_files_only" in src and "specific_model_path" in src and "huggingface" not in src.split('"""', 2)[2].lower().replace("# ", "")
    assert "model_store.reranker_dir()" in src


# ═══════════════ S-A-02：silk 解码进笼子 ═══════════════
def test_只有助手进程那个文件import_pysilk() -> None:
    import ast
    bad = []
    for p in sorted((ROOT / "poc_pharma").rglob("*.py")):
        rel = p.relative_to(ROOT).as_posix()
        if "/tests/" in rel or rel.endswith("media_worker/worker.py"):
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                ([node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
            if any(n.split(".")[0] == "pysilk" for n in names):
                bad.append(f"{rel}:{node.lineno}")
    assert not bad, "pysilk 只能在 media_worker/worker.py 里 import（主进程不加载小众 C 扩展）：\n" + "\n".join(bad)
    w = (ROOT / "poc_pharma/media_worker/worker.py").read_text(encoding="utf-8")
    assert "import pysilk" in w and '"silk_decode": op_silk_decode' in w
    kb = (ROOT / "poc_pharma/shared/kb_media.py").read_text(encoding="utf-8")
    assert "mw.silk_decode(" in kb and "pysilk" not in kb


needs_silk = pytest.mark.skipif(not sys.platform.startswith("linux") or importlib.util.find_spec("pysilk") is None,
                                reason="本机没装 pysilk / 非 Linux")


@needs_silk
def test_silk经助手解码_与直接解逐字节相同_主进程不加载(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import math
    import struct
    import wave

    import pysilk

    from poc_pharma.media_worker import client as mw
    from poc_pharma.shared import kb_media
    for k in list(os.environ):
        if k.startswith("MEDIA_WORKER_"):
            monkeypatch.delenv(k, raising=False)
    mw.reset_for_tests()
    try:
        pcm = b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / 24000))) for i in range(24000))
        silk = io.BytesIO()
        pysilk.encode(io.BytesIO(pcm), silk, 24000, 24000)
        wechat = silk.getvalue()                      # 编码器出来的就是微信那种带 0x02 头的
        raw = wechat[1:] if wechat[:1] == b"\x02" else wechat
        assert raw.startswith(b"#!SILK")
        direct = io.BytesIO()
        pysilk.decode(io.BytesIO(raw), direct, 24000)
        via = mw.silk_decode(raw, sample_rate=24000)
        assert via == direct.getvalue() and len(via) > 20000
        f = tmp_path / "v.silk"
        f.write_bytes(wechat)
        monkeypatch.setattr(kb_media, "_spill_dir", lambda: str(tmp_path))
        wav = kb_media.silk_to_wav(str(f))
        assert wav
        with wave.open(wav, "rb") as w:
            assert w.getnchannels() == 1 and w.getframerate() == 24000 and w.readframes(w.getnframes()) == direct.getvalue()
        assert mw.stats()["calls"] >= 1
        # 坏数据：助手如实报错、主服务按原来的口径返回 ""（不炸）
        g = tmp_path / "bad.silk"
        g.write_bytes(b"#!SILK_V3" + b"\xff" * 64)
        assert kb_media.silk_to_wav(str(g)) == ""
    finally:
        mw.reset_for_tests()


def test_数据卷目录判定_文件不齐不算(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_store, "ROOT", str(tmp_path))
    assert model_store.reranker_dir() == ""
    d = _write_weights(tmp_path)
    assert model_store.reranker_dir() == str(d)
    (d / "tokenizer.json").unlink()
    assert model_store.reranker_dir() == ""
    assert os.path.isdir(d)
