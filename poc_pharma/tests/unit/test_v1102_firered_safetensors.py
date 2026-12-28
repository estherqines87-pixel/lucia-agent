# ruff: noqa: N802
"""FireRed 语音权重 pickle → safetensors（S-A-05）行为锁。

① 加载代码（firered_engine）：不含 weights_only=False；只认 model.safetensors + model_args.json；没有 safetensors
   **不回落 pickle**（只有显式 FIRERED_ALLOW_PICKLE=1 才认旧文件·且仍是 weights_only=True + 只放行 argparse.Namespace）；
② 清单（model_store.CATALOG）：没有任何可执行权重格式（.pt/.pth/.pth.tar/.pkl/.ckpt/.bin），唯一例外=faster-whisper
   的 CTranslate2 model.bin（按完整路径白名单）；firered-aed 条目 = safetensors + json + 三个小文件；
③ 下载链：中央 build_manifest 对 pickle 拒签；客户机 files_for / import_pack 对清单里的 pickle 不下不收；
   同步 ready 后把「清单不再列、自己记过账」的旧文件（如 model.pth.tar）清掉——没记账的不碰、同步失败不清；
④ 转换脚本：静态反汇编只认白名单 GLOBAL（恶意 os.system 被拦·legacy 格式拒绝）；args 只许 JSON 基本类型
   （object()/NaN 停·打印类型）；JSON 渲染确定性；有 torch+safetensors 的环境（识别镜像）里再锁：合成小模型往返
   张量逐元素相等、加载器用 safetensors 装进 AED 骨架、无 safetensors 不回落、开关下 pickle 以 weights_only=True 读；
⑤ Dockerfile / deps：kbvision.txt 钉 safetensors 且锁带哈希；BAKE 段只从种子目录取 safetensors/json、不再 dl model.pth.tar；
   smoke import 含 safetensors；torch 层只挂 torch.lock（改小包锁不重下 torch）。
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import pathlib
import pickle
import re
import sys
import types
import zipfile
from typing import Any

import httpx
import pytest

from poc_pharma.shared import firered_engine as fe
from poc_pharma.shared import model_fetch, model_store

ROOT = pathlib.Path(__file__).resolve().parents[3]
ENGINE_SRC = (ROOT / "poc_pharma/shared/firered_engine.py").read_text(encoding="utf-8")
CODE = "\n".join(ln for ln in ENGINE_SRC.split('"""', 2)[2].splitlines() if not ln.lstrip().startswith("#"))

sys.path.insert(0, str(ROOT / "scripts"))
import convert_firered_safetensors as conv  # noqa: E402

_SMALL = ("cmvn.ark", "dict.txt", "train_bpe1000.model")


def _touch(d: pathlib.Path, *names: str) -> None:
    d.mkdir(parents=True, exist_ok=True)
    for n in names:
        (d / n).write_bytes(b"x")


def _args_json(d: pathlib.Path, args: dict[str, Any] | None = None, fmt: str = fe.ARGS_FORMAT) -> None:
    (d / fe.ARGS_FILE).write_text(json.dumps({"format": fmt, "args": args or {"idim": 80}}), encoding="utf-8")


@pytest.fixture()
def no_pickle_env(monkeypatch):
    monkeypatch.delenv("FIRERED_ALLOW_PICKLE", raising=False)
    monkeypatch.delenv("FIRERED_MODEL_DIR", raising=False)
    monkeypatch.setattr(fe, "_warned", set())


# ═══════════ ① 加载代码 ═══════════
def test_加载代码_不含weights_only_False_只认safetensors() -> None:
    assert "weights_only=False" not in ENGINE_SRC
    assert CODE.count("weights_only=True") >= 2 and "torch.load(" in CODE
    assert "add_safe_globals([argparse.Namespace])" in CODE
    assert "from safetensors.torch import load_file" in CODE
    assert "FIRERED_ALLOW_PICKLE" in CODE
    assert fe._FILES == ("cmvn.ark", "dict.txt", "train_bpe1000.model", "model.safetensors", "model_args.json")
    assert fe.PICKLE_FILE not in fe._FILES
    # 不许出现任何「找不到 safetensors 就读 pth」的回落写法：读 pickle 的函数只有一个，且只在 weights_in 判 "pickle" 后调
    assert CODE.count("_load_pickle(") == 2        # 定义 + 唯一调用点
    assert re.search(r'if kind == "safetensors":\n\s+from safetensors', CODE)


def test_没有safetensors_不回落pickle_开关才认_且只打一次warning(tmp_path, monkeypatch, capsys, no_pickle_env) -> None:
    d = tmp_path / fe.REL_DIR
    _touch(d, *_SMALL, fe.PICKLE_FILE)
    monkeypatch.setattr(model_store, "ROOT", str(tmp_path))
    monkeypatch.setattr(model_store, "_BAKED", {})
    assert fe.model_dir() == ""                                  # 只有旧 pickle = 没装
    assert fe.present() is False
    with pytest.raises(FileNotFoundError) as ei:
        fe.weights_in(str(d))
    assert "不再加载" in str(ei.value)
    fe.model_dir()
    out = capsys.readouterr().out
    assert out.count("不再加载") == 1 and "Qwen3-ASR" in out        # 两次调用只打一次
    monkeypatch.setenv("FIRERED_ALLOW_PICKLE", "1")
    assert fe.model_dir() == str(d)
    assert fe.weights_in(str(d))[0] == "pickle"
    assert "FIRERED_ALLOW_PICKLE=1" in capsys.readouterr().out
    monkeypatch.setenv("FIRERED_ALLOW_PICKLE", "0")
    assert fe.model_dir() == ""


def test_有safetensors_永远优先_旧pickle同目录也不用(tmp_path, monkeypatch, no_pickle_env) -> None:
    d = tmp_path / fe.REL_DIR
    _touch(d, *_SMALL, fe.PICKLE_FILE, fe.WEIGHTS_FILE)
    _args_json(d)
    monkeypatch.setattr(model_store, "ROOT", str(tmp_path))
    monkeypatch.setattr(model_store, "_BAKED", {})
    assert fe.model_dir() == str(d)
    kind, w, a = fe.weights_in(str(d))
    assert kind == "safetensors" and w.endswith(fe.WEIGHTS_FILE) and a.endswith(fe.ARGS_FILE)
    monkeypatch.setenv("FIRERED_ALLOW_PICKLE", "1")
    assert fe.weights_in(str(d))[0] == "safetensors"             # 开关开着也先用 safetensors
    (d / fe.ARGS_FILE).unlink()                                  # 只有张量没有超参 = 不齐
    monkeypatch.delenv("FIRERED_ALLOW_PICKLE")
    with pytest.raises(FileNotFoundError):
        fe.weights_in(str(d))


def test_model_args_json_格式与类型把关(tmp_path) -> None:
    p = tmp_path / fe.ARGS_FILE
    p.write_text(json.dumps({"format": fe.ARGS_FORMAT, "args": {"idim": 80, "pe_maxlen": 5000, "sos": "<sos>",
                                                                  "residual_dropout": 0.12}}), encoding="utf-8")
    ns = fe.load_args(str(p))
    assert isinstance(ns, argparse.Namespace) and ns.idim == 80 and ns.sos == "<sos>" and ns.residual_dropout == 0.12
    for bad in ({"format": "x", "args": {}}, {"args": {"a": 1}}, {"format": fe.ARGS_FORMAT, "args": [1]},
                {"format": fe.ARGS_FORMAT, "args": {"not valid": 1}}, {"format": fe.ARGS_FORMAT, "args": {"__class__": 1}}):
        p.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(ValueError):
            fe.load_args(str(p))


def test_json_basic_只许基本类型_报出类型与位置() -> None:
    fe.json_basic({"a": 1, "b": [1, 2.5, "x", None, True], "c": {"d": (1, 2)}})
    with pytest.raises(TypeError) as ei:
        fe.json_basic({"a": {"b": object()}})
    assert "args.a.b" in str(ei.value) and "builtins.object" in str(ei.value)
    with pytest.raises(TypeError):
        fe.json_basic({"a": float("nan")})
    with pytest.raises(TypeError):
        fe.json_basic({"a": float("inf")})
    with pytest.raises(TypeError):
        fe.json_basic({1: "x"})


# ═══════════ ② 清单 ═══════════
def test_清单无可执行权重格式_白名单只有whisper的CTranslate2() -> None:
    for rel in ("x/model.pth.tar", "x/model.pth", "x/a.pt", "x/a.pkl", "x/a.ckpt", "x/a.pickle", "x/pytorch_model.bin",
                "X/MODEL.PTH"):
        assert model_store.is_pickle_weight(rel), rel
    for rel in ("x/model.safetensors", "x/model_args.json", "x/a.gguf", "x/cmvn.ark", "x/train_bpe1000.model",
                "asr/whisper-large-v3-turbo/model.bin"):
        assert not model_store.is_pickle_weight(rel), rel
    assert model_store.NON_PICKLE_BIN_ALLOWLIST == frozenset({"asr/whisper-large-v3-turbo/model.bin"})
    hits = [f for m in model_store.CATALOG for f in m["files"] if model_store.is_pickle_weight(f)]
    assert hits == [], f"清单里有可执行权重格式：{hits}"
    fr = next(m for m in model_store.CATALOG if m["id"] == "firered-aed")
    assert set(os.path.basename(f) for f in fr["files"]) == set(fe._FILES)
    assert fr["version"] != "2304afed56ea" and fr["version"].startswith("2304afed56ea")   # 版本变了=客户机按 sha 重下
    # 全仓生产代码不再把 "model.pth.tar" 当成要加载/要下载的文件名字面量（只剩引擎里的「旧文件名」常量；注释/说明不算）
    for p in (ROOT / "poc_pharma").rglob("*.py"):
        if "tests" in p.parts or p.name == "firered_engine.py":
            continue
        assert '"model.pth.tar"' not in p.read_text(encoding="utf-8"), p


# ═══════════ ③ 下载链 ═══════════
@pytest.fixture()
def keys(monkeypatch, tmp_path):
    from poc_pharma.sovereign_bridge.signing import generate_keypair
    priv, pub = generate_keypair()
    (tmp_path / "pub.pem").write_bytes(pub)
    monkeypatch.setenv("SOUL_VERIFY_PUBKEY", str(tmp_path / "pub.pem"))
    monkeypatch.setenv("MODELS_REMOTE_URL", "https://central.test")
    monkeypatch.setenv("MODELS_TOKEN", "tok")
    return priv, pub


def _central(tmp_path, blobs: dict[str, bytes]) -> pathlib.Path:
    d = tmp_path / "central"
    for rel, b in blobs.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_bytes(b)
    return d


def _transport(central: pathlib.Path, payload: dict[str, Any], corrupt: set[str] | None = None) -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/models/manifest":
            return httpx.Response(200, json=payload)
        rel = req.url.path.removeprefix("/models/file/")
        data = (central / rel).read_bytes()
        if corrupt and rel in corrupt:
            data = b"X" + data[1:]
        return httpx.Response(200, content=data)
    return httpx.MockTransport(handler)


def test_中央build_manifest拒签pickle_客户机files_for与import_pack不下不收(monkeypatch, tmp_path, keys) -> None:
    priv, pub = keys
    monkeypatch.setattr(model_store, "CATALOG", [
        {"id": "a", "version": "1", "tiers": ["standard"], "role": "x", "files": ["kbvision/a.gguf", "x/model.pth.tar"]}])
    central = _central(tmp_path, {"kbvision/a.gguf": b"g" * 100, "x/model.pth.tar": b"p" * 100})
    with pytest.raises(ValueError) as ei:
        model_fetch.build_manifest(str(central))
    assert "pickle" in str(ei.value) and "convert_firered_safetensors" in str(ei.value)
    # 旧中央 / 被改的清单里仍列着 pickle：客户机跳过它、别的照下；U 盘导入同样不收
    man = {"kind": "kbv_models", "models": [{"id": "a", "version": "1", "tiers": ["standard"], "role": "x", "files": [
        {"path": "kbvision/a.gguf", "size": 100, "sha256": model_fetch.sha256_file(str(central / "kbvision/a.gguf"))},
        {"path": "x/model.pth.tar", "size": 100, "sha256": model_fetch.sha256_file(str(central / "x/model.pth.tar"))}]}]}
    assert [f["path"] for f in model_fetch.files_for(man, "standard")] == ["kbvision/a.gguf"]
    assert model_fetch.manifest_paths(man) == {"kbvision/a.gguf", "x/model.pth.tar"}
    payload = model_fetch.sign_manifest(man, priv)
    (central / model_fetch.MANIFEST_NAME).write_text(json.dumps(payload), encoding="utf-8")
    vol = tmp_path / "vol"
    r = model_fetch.import_pack(str(central), str(vol))
    assert r["files"] == 1 and (vol / "kbvision/a.gguf").exists() and not (vol / "x/model.pth.tar").exists()
    local = tmp_path / "dl"
    s = model_fetch.sync(str(local), "standard", transport=_transport(central, payload))
    assert s["state"] == "ready" and s["files"] == 1 and (local / "kbvision/a.gguf").exists()
    assert not (local / "x/model.pth.tar").exists()
    assert s["skipped"] == ["x/model.pth.tar"] and "pickle" in s["note"]      # 进度里如实写出来


def test_同步就绪后清旧文件_只清自己记过账的_失败不清(monkeypatch, tmp_path, keys) -> None:
    priv, _ = keys
    monkeypatch.setattr(model_fetch.time, "sleep", lambda s: None)
    blobs = {"kbvision/a_v1.gguf": os.urandom(3000), "kbvision/a_v2.gguf": os.urandom(3000),
             "kbvision/a_v3.gguf": os.urandom(3000)}
    central = _central(tmp_path, blobs)

    def _manifest(ver: str) -> dict[str, Any]:
        monkeypatch.setattr(model_store, "CATALOG", [{"id": "a", "version": ver, "tiers": ["standard"], "role": "x",
                                                      "files": [f"kbvision/a_{ver}.gguf"]}])
        return model_fetch.sign_manifest(model_fetch.build_manifest(str(central)), priv)

    local = tmp_path / "models"
    (local / "kbvision").mkdir(parents=True)
    (local / "kbvision/mine.gguf").write_bytes(b"hand-placed")           # 人手放的·没记账
    s1 = model_fetch.sync(str(local), "standard", transport=_transport(central, _manifest("v1")))
    assert s1["pruned"] == [] and (local / "kbvision/a_v1.gguf").exists()
    (local / "kbvision/a_v1.gguf.part").write_bytes(b"left")              # 旧文件的续传残片一并清
    s2 = model_fetch.sync(str(local), "standard", transport=_transport(central, _manifest("v2")))
    assert s2["state"] == "ready" and s2["pruned"] == ["kbvision/a_v1.gguf"]
    assert (local / "kbvision/a_v2.gguf").exists()
    assert not (local / "kbvision/a_v1.gguf").exists() and not (local / "kbvision/a_v1.gguf.part").exists()
    assert (local / "kbvision/mine.gguf").read_bytes() == b"hand-placed"  # 没记账的一个不碰
    st = json.loads((local / ".state.json").read_text(encoding="utf-8"))
    assert set(st) == {"kbvision/a_v2.gguf"}
    # 新文件没下成（校验一直不符）→ 不清旧的：识别服务不会两头都没有
    with pytest.raises(model_fetch.FetchError):
        model_fetch.sync(str(local), "standard", transport=_transport(central, _manifest("v3"), corrupt={"kbvision/a_v3.gguf"}))
    assert (local / "kbvision/a_v2.gguf").exists()
    # U 盘导入同样先补齐再清旧
    usb = tmp_path / "usb"
    (usb / "kbvision").mkdir(parents=True)
    (usb / "kbvision/a_v3.gguf").write_bytes(blobs["kbvision/a_v3.gguf"])
    (usb / model_fetch.MANIFEST_NAME).write_text(json.dumps(_manifest("v3")), encoding="utf-8")
    r = model_fetch.import_pack(str(usb), str(local))
    assert r["files"] == 1 and r["pruned"] == ["kbvision/a_v2.gguf"] and (local / "kbvision/a_v3.gguf").exists()


def test_prune_只认相对路径_不出根目录(tmp_path) -> None:
    root = tmp_path / "m"
    root.mkdir()
    outside = tmp_path / "victim.txt"
    outside.write_text("keep", encoding="utf-8")
    st = {"../victim.txt": {"sha256": "0", "size": 4, "mtime": 0}, "/etc/passwd": {}, "": {}}
    gone = model_fetch._prune_stale(str(root), {"models": []}, st)
    assert gone == [] and outside.read_text(encoding="utf-8") == "keep" and len(st) == 3


# ═══════════ ④ 转换脚本（torch-free 部分）═══════════
def _zip_ckpt(path: pathlib.Path, obj: Any, protocol: int) -> None:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("model.pth/data.pkl", pickle.dumps(obj, protocol=protocol))
        z.writestr("model.pth/version", "3\n")


class _Evil:
    def __reduce__(self):
        return (os.system, ("echo pwned",))


class _Plain:
    x = 1


@pytest.mark.parametrize("protocol", [2, 4])
def test_转换脚本_静态扫描_只认白名单_恶意GLOBAL被拦(tmp_path, protocol) -> None:
    good = tmp_path / "good.pth.tar"
    _zip_ckpt(good, {"model_state_dict": collections.OrderedDict(), "args": argparse.Namespace(idim=80)}, protocol)
    globs = conv.scan_pickle_globals(str(good))
    assert ("argparse", "Namespace") in globs and ("collections", "OrderedDict") in globs
    assert conv.disallowed_globals(globs) == []
    evil = tmp_path / "evil.pth.tar"
    _zip_ckpt(evil, {"model_state_dict": collections.OrderedDict(), "args": _Evil()}, protocol)
    globs = conv.scan_pickle_globals(str(evil))
    bad = conv.disallowed_globals(globs)
    assert ("posix", "system") in bad or ("os", "system") in bad or ("nt", "system") in bad
    plain = tmp_path / "plain.pth.tar"                                   # 没有 __reduce__ 的自定义类同样被拦
    _zip_ckpt(plain, {"model_state_dict": collections.OrderedDict(), "args": _Plain()}, protocol)
    assert any(n == "_Plain" for _m, n in conv.disallowed_globals(conv.scan_pickle_globals(str(plain))))
    assert conv.disallowed_globals([("torch", "FloatStorage"), ("torch._utils", "_rebuild_tensor_v2")]) == []
    assert conv.disallowed_globals([("torch", "_load_hook"), ("builtins", "eval")]) == [("torch", "_load_hook"), ("builtins", "eval")]


def test_转换脚本_legacy非zip格式拒绝_scan_only命令行(tmp_path, capsys) -> None:
    legacy = tmp_path / "model.pth.tar"
    legacy.write_bytes(pickle.dumps({"a": 1}))
    with pytest.raises(conv.ConvertError):
        conv.scan_pickle_globals(str(legacy))
    assert conv.main(["--pth", str(legacy), "--scan-only"]) == 1
    good = tmp_path / "ok" / "model.pth.tar"
    good.parent.mkdir()
    _zip_ckpt(good, {"model_state_dict": collections.OrderedDict(), "args": argparse.Namespace(idim=80)}, 2)
    assert conv.main(["--src", str(good.parent), "--scan-only"]) == 0
    assert "argparse.Namespace" in capsys.readouterr().out
    assert conv.main(["--src", str(tmp_path / "nope"), "--scan-only"]) == 2


def test_转换脚本_args只许JSON基本类型_报类型_渲染确定性() -> None:
    d = conv.args_to_dict(argparse.Namespace(idim=80, sos="<sos>", p=0.12, ok=True, nothing=None, t=(1, 2), ls=[1]))
    assert d == {"idim": 80, "sos": "<sos>", "p": 0.12, "ok": True, "nothing": None, "t": [1, 2], "ls": [1]}
    assert conv.args_to_dict({"a": 1}) == {"a": 1}
    with pytest.raises(conv.ConvertError) as ei:
        conv.args_to_dict(argparse.Namespace(a=object()))
    assert "builtins.object" in str(ei.value) and "args.a" in str(ei.value)
    with pytest.raises(conv.ConvertError):
        conv.args_to_dict(argparse.Namespace(a=float("nan")))
    with pytest.raises(conv.ConvertError):
        conv.args_to_dict(["not", "a", "namespace"])
    with pytest.raises(conv.ConvertError):
        conv.args_to_dict({"bad name": 1})
    j1 = conv.render_args_json({"b": 1, "a": "x"}, "ab" * 32, 2)
    j2 = conv.render_args_json({"a": "x", "b": 1}, "ab" * 32, 2)
    assert j1 == j2 and j1.endswith("\n")
    doc = json.loads(j1)
    assert doc["format"] == fe.ARGS_FORMAT and doc["args"] == {"a": "x", "b": 1}
    assert doc["source"] == {"file": fe.PICKLE_FILE, "sha256": "ab" * 32, "tensors": 2}
    assert "pickle" not in conv.render_args_json.__code__.co_names            # 渲染只走 json


# ═══════════ ④' 真转 + 真加载（要 torch + safetensors：识别镜像里跑；本机 .venv 没有就跳过）═══════════
def _fake_aed(torch: Any) -> types.ModuleType:
    """假的上游 models.fireredasr_aed：骨架按 args 建两个参数，键名与 state_dict 一致。"""
    mod = types.ModuleType("fake_aed")

    class FireRedAsrAed(torch.nn.Module):
        def __init__(self, args: Any) -> None:
            super().__init__()
            self.enc = torch.nn.Linear(args.idim, args.d_model)
            self.scale = torch.nn.Parameter(torch.zeros(()))

        @classmethod
        def from_args(cls, args: Any) -> Any:
            return cls(args)

    mod.FireRedAsrAed = FireRedAsrAed  # type: ignore[attr-defined]
    return mod


def test_真转_合成小模型往返逐元素相等_加载器只认safetensors(tmp_path, monkeypatch, no_pickle_env) -> None:
    torch = pytest.importorskip("torch")
    pytest.importorskip("safetensors")
    from safetensors.torch import load_file
    torch.manual_seed(0)
    args = argparse.Namespace(idim=4, d_model=3, sos="<sos>", residual_dropout=0.12, use_fp16=0)
    src_model = _fake_aed(torch).FireRedAsrAed(args)
    with torch.no_grad():
        src_model.enc.weight.copy_(torch.randn(3, 4))
        src_model.enc.bias.copy_(torch.randn(3))
        src_model.scale.fill_(0.5)
    sd = collections.OrderedDict((k, v.detach().clone()) for k, v in src_model.state_dict().items())
    d = tmp_path / "w"
    d.mkdir()
    torch.save({"model_state_dict": sd, "args": args}, d / fe.PICKLE_FILE)
    assert conv.disallowed_globals(conv.scan_pickle_globals(str(d / fe.PICKLE_FILE))) == []
    res = conv.convert(str(d / fe.PICKLE_FILE), str(d), log=lambda *_a: None)
    assert res["tensors"] == 3 and res["args"] == 5 and res["bare_weights_only_ok"] is False
    assert (d / fe.WEIGHTS_FILE).exists() and (d / fe.ARGS_FILE).exists()
    back = load_file(str(d / fe.WEIGHTS_FILE))
    assert set(back) == set(sd) and all(torch.equal(back[k], sd[k]) for k in sd)
    assert vars(fe.load_args(str(d / fe.ARGS_FILE))) == vars(args)
    # 同一输入再转一次 → 字节相同（产物 sha256 可钉进 Dockerfile）
    res2 = conv.convert(str(d / fe.PICKLE_FILE), str(d), force=True, log=lambda *_a: None)
    assert res2["outputs"] == res["outputs"]
    with pytest.raises(conv.ConvertError):
        conv.convert(str(d / fe.PICKLE_FILE), str(d), log=lambda *_a: None)      # 不 --force 不覆盖

    # 加载器：torch.load 绝不被调用（safetensors 路）；装进骨架后参数逐元素相等
    calls: list[dict[str, Any]] = []
    real_load = torch.load

    def spy(*a: Any, **kw: Any) -> Any:
        calls.append(dict(kw))
        return real_load(*a, **kw)
    monkeypatch.setattr(torch, "load", spy)
    _touch(d, *_SMALL)
    model = fe._load_model(torch, _fake_aed(torch), str(d), "cpu")
    assert calls == []
    assert all(torch.equal(model.state_dict()[k], sd[k]) for k in sd)
    # 没有 safetensors → 不回落 pickle（即便旧文件就在旁边）
    (d / fe.WEIGHTS_FILE).unlink()
    with pytest.raises(FileNotFoundError):
        fe._load_model(torch, _fake_aed(torch), str(d), "cpu")
    assert calls == []
    # 显式开关 → 读 pickle，但只能是 weights_only=True
    monkeypatch.setenv("FIRERED_ALLOW_PICKLE", "1")
    model2 = fe._load_model(torch, _fake_aed(torch), str(d), "cpu")
    assert all(c.get("weights_only") is True for c in calls) and calls
    assert all(torch.equal(model2.state_dict()[k], sd[k]) for k in sd)
    # 开关下遇到带恶意 GLOBAL 的 pickle：受限反序列化器直接拒绝（不执行）
    _zip_ckpt(d / fe.PICKLE_FILE, {"model_state_dict": collections.OrderedDict(), "args": _Evil()}, 2)
    with pytest.raises(Exception, match="(?i)weights.only|unpickl|unsupported|not an allowed"):
        fe._load_model(torch, _fake_aed(torch), str(d), "cpu")


def test_真转_args含非基本类型或共享存储_停(tmp_path) -> None:
    torch = pytest.importorskip("torch")
    pytest.importorskip("safetensors")
    d = tmp_path / "w"
    d.mkdir()
    base = torch.randn(4)
    torch.save({"model_state_dict": collections.OrderedDict(a=base, b=base[:2]), "args": argparse.Namespace(idim=1)},
               d / fe.PICKLE_FILE)
    with pytest.raises(conv.ConvertError, match="共享存储"):
        conv.convert(str(d / fe.PICKLE_FILE), str(d), log=lambda *_a: None)
    assert not (d / fe.WEIGHTS_FILE).exists() and not (d / (fe.WEIGHTS_FILE + ".part")).exists()
    torch.save({"model_state_dict": collections.OrderedDict(a=torch.zeros(2)), "args": argparse.Namespace(idim=1),
                "optimizer": {}}, d / fe.PICKLE_FILE)
    with pytest.raises(conv.ConvertError, match="顶层键"):
        conv.convert(str(d / fe.PICKLE_FILE), str(d), log=lambda *_a: None)


# ═══════════ ⑤ Dockerfile / deps ═══════════
def test_识别镜像依赖_钉safetensors且锁带哈希() -> None:
    import pin_requirements as pr
    pins = {pr.canonicalize_name(p.name): p for p in pr.parse_pins(ROOT / "deps/kbvision.txt")}
    assert "safetensors" in pins and re.fullmatch(r"\d+\.\d+\.\d+", pins["safetensors"].version)
    lock = {pr.canonicalize_name(p.name): p for p in pr.parse_lock(ROOT / "deps/kbvision.lock")}
    assert lock["safetensors"].version == pins["safetensors"].version and len(lock["safetensors"].hashes) >= 2
    assert pr.check() == []
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "safetensors" not in req, "只进识别镜像（主镜像不加载权重）"
