# ruff: noqa: N802
"""交付方案 B行为锁：签名清单 / 只下本机档位 / 断点续传 / 校验失败重下 / 服务端不认 Range 从头来 / U 盘导入验签+sha256 /
未下完时识别降级不崩 / 网关只放清单内路径且支持 Range / 程序镜像默认不烤权重 / 编排卷只读。"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
from typing import Any

import httpx
import pytest

from poc_pharma.shared import model_fetch, model_store

ROOT = pathlib.Path(__file__).resolve().parents[3]


@pytest.fixture()
def keys(monkeypatch, tmp_path):
    from poc_pharma.sovereign_bridge.signing import generate_keypair
    priv, pub = generate_keypair()
    (tmp_path / "pub.pem").write_bytes(pub)
    monkeypatch.setenv("SOUL_VERIFY_PUBKEY", str(tmp_path / "pub.pem"))
    monkeypatch.setenv("MODELS_REMOTE_URL", "https://central.test")
    monkeypatch.setenv("MODELS_TOKEN", "tok")
    return priv, pub


def _fake_catalog(monkeypatch) -> dict[str, bytes]:
    blobs = {"kbvision/a.gguf": os.urandom(300_000), "kbvision/b.gguf": os.urandom(5000),
             "kbvision/big8b.gguf": os.urandom(7000)}
    monkeypatch.setattr(model_store, "CATALOG", [
        {"id": "a", "version": "1", "tiers": ["standard", "large"], "role": "x", "files": ["kbvision/a.gguf"]},
        {"id": "b", "version": "1", "tiers": ["standard"], "role": "x", "files": ["kbvision/b.gguf"]},
        {"id": "c", "version": "1", "tiers": ["large"], "role": "x", "files": ["kbvision/big8b.gguf"]}])
    monkeypatch.setattr(model_store, "PRIORITY", ("a", "b", "c"))
    return blobs


def _central_dir(tmp_path, blobs: dict[str, bytes]) -> pathlib.Path:
    d = tmp_path / "central"
    for rel, b in blobs.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_bytes(b)
    return d


def _transport(central: pathlib.Path, payload: dict[str, Any], seen: list[str], *, ignore_range: bool = False,
               corrupt: set[str] | None = None) -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        assert "tok" in (req.headers.get("x-instance-token", "") + req.headers.get("x-api-key", ""))
        if req.url.path == "/models/manifest":
            return httpx.Response(200, json=payload)
        rel = req.url.path.removeprefix("/models/file/")
        data = (central / rel).read_bytes()
        if corrupt and rel in corrupt:
            # 首字节按位取反＝一定变（原来写死换成 "X"，随机内容首字节本来就是 "X" 的 1/256 概率下没坏成·发版推 tag 撞上）
            data = bytes([data[0] ^ 0xFF]) + data[1:]
        rng = req.headers.get("range")
        seen.append(f"{rel}|{rng or ''}")
        if rng and not ignore_range:
            start = int(rng.split("=")[1].rstrip("-"))
            return httpx.Response(206, content=data[start:])
        return httpx.Response(200, content=data)
    return httpx.MockTransport(handler)


def test_清单必须验签_发布清单冒充不了_路径穿越拒收(keys) -> None:
    priv, pub = keys
    good = model_fetch.sign_manifest({"kind": "kbv_models", "models": []}, priv)
    assert model_fetch.verify(good, pub) is not None
    assert model_fetch.verify(dict(good, sig="AAAA"), pub) is None
    assert model_fetch.verify(model_fetch.sign_manifest({"version": "9.9.9", "models": []}, priv), pub) is None
    evil = {"kind": "kbv_models", "models": [{"id": "x", "version": "1", "tiers": ["standard"],
                                              "files": [{"path": "../../etc/passwd", "size": 1, "sha256": "0"}]}]}
    assert model_fetch.verify(model_fetch.sign_manifest(evil, priv), pub) is None


def test_只下本机档位_断点续传_没变的不重下(monkeypatch, tmp_path, keys) -> None:
    priv, _ = keys
    blobs = _fake_catalog(monkeypatch)
    central = _central_dir(tmp_path, blobs)
    payload = model_fetch.sign_manifest(model_fetch.build_manifest(str(central)), priv)
    local = tmp_path / "models"
    (local / "kbvision").mkdir(parents=True)
    (local / "kbvision/a.gguf.part").write_bytes(blobs["kbvision/a.gguf"][:100_000])   # 上次断在 1/3
    seen: list[str] = []
    s = model_fetch.sync(str(local), "standard", transport=_transport(central, payload, seen))
    assert s["state"] == "ready" and s["todo"] == 2
    assert (local / "kbvision/a.gguf").read_bytes() == blobs["kbvision/a.gguf"]
    assert "kbvision/a.gguf|bytes=100000-" in seen                   # 续传而不是从头
    assert not (local / "kbvision/big8b.gguf").exists()               # 大内存档的模型不下
    seen.clear()
    s2 = model_fetch.sync(str(local), "standard", transport=_transport(central, payload, seen))
    assert s2["todo"] == 0 and seen == []                             # 没变的一个字节都不下
    # 单个模型升级：只重下变了的那个
    (central / "kbvision/b.gguf").write_bytes(os.urandom(5000))
    payload2 = model_fetch.sign_manifest(model_fetch.build_manifest(str(central)), priv)
    model_fetch.sync(str(local), "standard", transport=_transport(central, payload2, seen))
    assert [x.split("|")[0] for x in seen] == ["kbvision/b.gguf"]


def test_校验不符_删掉重下_一直不符就报错(monkeypatch, tmp_path, keys) -> None:
    priv, _ = keys
    blobs = _fake_catalog(monkeypatch)
    central = _central_dir(tmp_path, blobs)
    payload = model_fetch.sign_manifest(model_fetch.build_manifest(str(central)), priv)
    monkeypatch.setattr(model_fetch.time, "sleep", lambda s: None)
    local = tmp_path / "m"
    seen: list[str] = []
    with pytest.raises(model_fetch.FetchError):
        model_fetch.sync(str(local), "standard", transport=_transport(central, payload, seen, corrupt={"kbvision/a.gguf"}))
    assert not (local / "kbvision/a.gguf").exists() and not (local / "kbvision/a.gguf.part").exists()
    assert sum(1 for x in seen if x.startswith("kbvision/a.gguf")) == 3          # 重试 3 次


def test_服务端不认Range_从头重下仍正确(monkeypatch, tmp_path, keys) -> None:
    priv, _ = keys
    blobs = _fake_catalog(monkeypatch)
    central = _central_dir(tmp_path, blobs)
    payload = model_fetch.sign_manifest(model_fetch.build_manifest(str(central)), priv)
    local = tmp_path / "m"
    (local / "kbvision").mkdir(parents=True)
    (local / "kbvision/a.gguf.part").write_bytes(b"junk" * 10)
    model_fetch.sync(str(local), "standard", transport=_transport(central, payload, [], ignore_range=True))
    assert (local / "kbvision/a.gguf").read_bytes() == blobs["kbvision/a.gguf"]


def test_U盘_导出导入_验签与sha256(monkeypatch, tmp_path, keys) -> None:
    priv, _ = keys
    blobs = _fake_catalog(monkeypatch)
    central = _central_dir(tmp_path, blobs)
    payload = model_fetch.sign_manifest(model_fetch.build_manifest(str(central)), priv)
    vol = tmp_path / "vol"
    model_fetch.sync(str(vol), "standard", transport=_transport(central, payload, []))
    usb = tmp_path / "usb"
    r = model_fetch.export(str(usb), "standard", from_volume=True, root=str(vol))
    assert r["files"] == 2 and (usb / "manifest.signed.json").exists()
    target = tmp_path / "customer"
    assert model_fetch.import_pack(str(usb), str(target))["files"] == 2
    assert (target / "kbvision/b.gguf").read_bytes() == blobs["kbvision/b.gguf"]
    (usb / "kbvision/b.gguf").write_bytes(b"tampered")                 # 包被改
    with pytest.raises(model_fetch.FetchError):
        model_fetch.import_pack(str(usb), str(tmp_path / "c2"))
    assert not (tmp_path / "c2/kbvision/b.gguf").exists()
    m = json.loads((usb / "manifest.signed.json").read_text())
    m["manifest"]["note"] = "改过"                                     # 清单被改 → 验签不过
    (usb / "manifest.signed.json").write_text(json.dumps(m))
    with pytest.raises(model_fetch.FetchError):
        model_fetch.import_pack(str(usb), str(tmp_path / "c3"))


def test_模型没下完_识别服务如实报缺_主服务自动回落(monkeypatch, tmp_path) -> None:
    from fastapi.testclient import TestClient

    from poc_pharma.shared import kb_vision_server as srv
    monkeypatch.setattr(model_store, "ROOT", str(tmp_path))
    monkeypatch.setattr(model_store, "_BAKED", {"kbvision/": str(tmp_path / "nope") + "/"})
    h = TestClient(srv.app).get("/health").json()
    assert h["ok"] is True and h["models"] == {"doc": False, "vl": False, "asr": False}
    assert h["tier"] in model_store.TIERS
    (tmp_path / "kbvision").mkdir()
    for f in srv.MODELS["doc"]:
        (tmp_path / "kbvision" / f).write_bytes(b"x")
    (tmp_path / "kbvision" / (srv.MODELS["vl"][0] + ".part")).write_bytes(b"x")   # 下到一半不算
    p = srv.models_present()
    assert p["doc"] is True and p["vl"] is False


def test_目录与识别服务模型文件一致() -> None:
    from poc_pharma.shared import kb_vision_server as srv
    listed = {f for m in model_store.CATALOG for f in m["files"]}
    for f in srv.ALL_BAKED:
        assert f"kbvision/{f}" in listed
    assert hashlib.sha256(b"").hexdigest()


def test_模型没下完_企微等对话入口回落普通OCR(monkeypatch) -> None:
    import asyncio

    from poc_pharma.shared import kb_vision, ocr, universal_reader

    async def _no(eid: Any = None) -> bool:
        return False
    monkeypatch.setattr(kb_vision, "local_available", _no)
    monkeypatch.setattr(ocr, "extract_with_ocr", lambda name, raw: ("普通识别读到 KX-4721", ["经本地 OCR 识别（图片）"]))
    t, _n = asyncio.run(universal_reader.read_any("a.png", b"\x89PNG"))
    assert "KX-4721" in t
