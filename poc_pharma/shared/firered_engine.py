"""FireRedASR2-AED 中文语音识别（只在 kbvision 隔离容器里加载）。

实测（~/lucia_work/asr/REPORT.md）：普通话全场景最准（清晰 0.55 / 会议 4.53 / 方言 2.45 / 电话 0.73 /
带噪 10.04 / 中英夹杂 12.01），显卡上快；CPU 上约 3 倍实时，只给后台长录音用。

上游代码（Apache-2.0）由 Dockerfile 按固定提交下载到 /opt/firered/src 并 sha256 校验；这里**只加载
AED 那一半**（特征提取 + 模型 + 分词器），不 import 上游的 asr.py——它顺带 import 大模型版依赖的
transformers/peft，与本镜像检索用的 tokenizers/huggingface_hub 版本冲突。
注意：AED 输出不带标点（上游另有标点模型，未接）；拼段时按换行分隔。

去掉第三方包 kaldiio（包内 LICENSE 是「仅限评估·禁止向第三方分发」的协议，识别镜像交给客户=分发）：上游 asr_feat.py 顶
层 `import kaldiio`，在我们的调用路径上只用它的 `load_mat` 读 cmvn.ark（音频我们自己解码成采样数组再传进去，不走它读
wav 的分支）。做法 = **加载点打补丁**：导入上游模块的那一刻，临时给一个只有`load_mat` 的同名壳（指向自写的
`kaldi_mat.load_mat`），导入完立刻从 sys.modules 撤掉。不做「同名兼容模块」（装一个叫 kaldiio 的包/文件）的理由：①同名
包会让整个进程里 `import kaldiio` 都成功，扫描工具和人都容易误以为装着原包；②我们本来就用「不执行 __init__ 的挂包」方
式只取上游的 AED 部分，补丁和它在同一个地方、范围最小；③壳只有 load_mat——上游以后若多用了别的函数会立刻报错，而不是悄
悄走进假实现。上游源码文件保持原样（Dockerfile 按 sha256 校验下载），不改一个字。

权重格式换成 safetensors（S-A-05）：上游原件 model.pth.tar 是 pickle，`torch.load` 反序列化即可执行任意代码——签名清单
+ sha256 + 隔离容器三道防线之外，根上换成不可执行的格式：
  · model.safetensors = 纯张量（键名与上游 state_dict 逐一相同）·`safetensors.torch.load_file` 只解析头部 JSON
    与原始字节，没有任何代码路径；
  · model_args.json  = 上游 args（argparse.Namespace 的 26 个超参·全是 str/int/float）·纯 JSON；
  两者由 scripts/convert_firered_safetensors.py 在中央发版机一次性转出并上架。本模块**只认 safetensors**：
  找不到就是「未安装」（识别服务照常回落 Qwen3-ASR），**绝不回落 pickle**；兼容期只有显式 FIRERED_ALLOW_PICKLE=1
  才读旧文件，且也只以 weights_only=True + 只放行 argparse.Namespace 的方式读，并打一次 warning。
"""
from __future__ import annotations

import importlib
import json
import os
import re
import sys
import types
from typing import Any

from poc_pharma.shared import kaldi_mat

SRC_DIR = os.getenv("FIRERED_SRC_DIR", "/opt/firered/src/fireredasr2s")
REL_DIR = "firered/FireRedASR2-AED"          # 数据卷内相对目录（model_store.CATALOG 同一个）
_PKG = "lucia_fr2"
WEIGHTS_FILE = "model.safetensors"           # 纯张量·不可执行
ARGS_FILE = "model_args.json"                # 超参·纯 JSON
PICKLE_FILE = "model.pth.tar"                # 上游原件·pickle·默认不认
ARGS_FORMAT = "firered-aed-args/1"           # model_args.json 顶层 "format" 必须是它
_COMMON = ("cmvn.ark", "dict.txt", "train_bpe1000.model")
_FILES = (*_COMMON, WEIGHTS_FILE, ARGS_FILE)
_LEGACY_FILES = (*_COMMON, PICKLE_FILE)

_warned: set[str] = set()


def _warn_once(key: str, msg: str) -> None:
    if key not in _warned:
        _warned.add(key)
        print(f"[firered] ⚠ {msg}")


def pickle_allowed() -> bool:
    """兼容期显式开关：只有 FIRERED_ALLOW_PICKLE=1 才允许读旧 pickle 权重（仍是 weights_only=True）。"""
    return (os.getenv("FIRERED_ALLOW_PICKLE", "") or "").strip().lower() in ("1", "true", "yes", "on")


def model_dir() -> str:
    """权重目录：数据卷 /models/firered/FireRedASR2-AED（交付方案 B）优先，镜像内烤的兜底；不齐 → ""。
    「齐」= 三个小文件 + safetensors + args.json；只有旧 pickle 的目录默认不算（开关打开才算·打一次 warning）。"""
    if os.getenv("FIRERED_MODEL_DIR"):
        return str(os.getenv("FIRERED_MODEL_DIR"))
    from poc_pharma.shared import model_store
    d = model_store.dir_of(REL_DIR, list(_FILES))
    if d:
        return d
    legacy = model_store.dir_of(REL_DIR, list(_LEGACY_FILES))
    if legacy and pickle_allowed():
        _warn_once("legacy-on", f"FIRERED_ALLOW_PICKLE=1：正在用旧 pickle 权重 {legacy}/{PICKLE_FILE}"
                   "（兼容期·请尽快换成 safetensors）")
        return legacy
    if legacy:
        _warn_once("legacy-off", f"{legacy} 只有旧 pickle 权重 {PICKLE_FILE}，不再加载（可执行格式）；"
                   f"等下载器补齐 {WEIGHTS_FILE} + {ARGS_FILE}，期间中文语音回落 Qwen3-ASR")
    return ""


def weights_in(md: str) -> tuple[str, str, str]:
    """目录里该用哪份权重 → (kind, 权重路径, 超参路径)。safetensors 永远优先；只有显式开关且没有 safetensors 时
    才回到 pickle（超参在 pickle 里·第三项为 ""）。两样都没有 → FileNotFoundError（不回落）。"""
    w, a = os.path.join(md, WEIGHTS_FILE), os.path.join(md, ARGS_FILE)
    if os.path.isfile(w) and os.path.isfile(a):
        return "safetensors", w, a
    pk = os.path.join(md, PICKLE_FILE)
    if os.path.isfile(pk) and pickle_allowed():
        _warn_once("legacy-on", f"FIRERED_ALLOW_PICKLE=1：正在用旧 pickle 权重 {pk}（兼容期·请尽快换成 safetensors）")
        return "pickle", pk, ""
    raise FileNotFoundError(f"{md} 里没有 {WEIGHTS_FILE}+{ARGS_FILE}"
                            + ("（有旧 pickle 权重但不再加载）" if os.path.isfile(pk) else ""))


def json_basic(v: Any, path: str = "args") -> None:
    """只允许 JSON 基本类型（str/int/float/bool/None·有限的 float·list/dict 递归·dict 键必须是 str）。
    不合规 → TypeError，报出位置与类型（转换脚本与加载器共用：两头口径一致）。"""
    if isinstance(v, bool) or v is None or isinstance(v, (str, int)):
        return
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            raise TypeError(f"{path}: 非有限浮点 {v!r} 不能进 JSON")
        return
    if isinstance(v, (list, tuple)):
        for i, x in enumerate(v):
            json_basic(x, f"{path}[{i}]")
        return
    if isinstance(v, dict):
        for k, x in v.items():
            if not isinstance(k, str):
                raise TypeError(f"{path}: 字典键 {k!r} 不是 str（{type(k).__name__}）")
            json_basic(x, f"{path}.{k}")
        return
    raise TypeError(f"{path}: {type(v).__module__}.{type(v).__qualname__} 不是 JSON 基本类型（不会悄悄 pickle）")


def load_args(path: str) -> Any:
    """model_args.json → argparse.Namespace（上游 from_args 按属性名读）。格式不对 → ValueError。"""
    import argparse
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    if not isinstance(doc, dict) or doc.get("format") != ARGS_FORMAT or not isinstance(doc.get("args"), dict):
        raise ValueError(f"{path}: 不是 {ARGS_FORMAT} 格式")
    args = doc["args"]
    if not all(isinstance(k, str) and k.isidentifier() and not k.startswith("_") for k in args):
        raise ValueError(f"{path}: 超参名必须是合法标识符（不以下划线开头）")
    json_basic(args)
    return argparse.Namespace(**args)

# 与评测同参（REPORT §3 的成绩就是这一组）
_BEAM = int(os.getenv("FIRERED_BEAM", "3"))
_SMOOTH = float(os.getenv("FIRERED_SOFTMAX_SMOOTHING", "1.25"))
_LEN_PEN = float(os.getenv("FIRERED_LENGTH_PENALTY", "0.6"))
_EOS_PEN = float(os.getenv("FIRERED_EOS_PENALTY", "1.0"))


def present() -> bool:
    """代码、权重、torch 三样都在才算装好。权重只认 safetensors（显式开关下才认旧 pickle）。"""
    md = model_dir()
    if not md or not all(os.path.isfile(os.path.join(md, f)) for f in _COMMON):
        return False
    try:
        weights_in(md)
    except FileNotFoundError:
        return False
    if not os.path.isfile(os.path.join(SRC_DIR, "fireredasr2", "models", "fireredasr_aed.py")):
        return False
    try:
        import importlib.util
        return importlib.util.find_spec("torch") is not None
    except Exception:  # noqa: BLE001
        return False


def _import_pkg() -> None:
    """把上游的 fireredasr2/ 目录挂成一个**不执行 __init__** 的包，只取 AED 需要的子模块。"""
    if _PKG in sys.modules:
        return
    root = os.path.join(SRC_DIR, "fireredasr2")
    pkg = types.ModuleType(_PKG)
    pkg.__path__ = [root]          # type: ignore[attr-defined]
    sys.modules[_PKG] = pkg
    for sub in ("data", "models", "models.module", "tokenizer"):
        m = types.ModuleType(f"{_PKG}.{sub}")
        m.__path__ = [os.path.join(root, *sub.split("."))]   # type: ignore[attr-defined]
        sys.modules[f"{_PKG}.{sub}"] = m
    try:                            # 只在打时间戳时用；没装就给个空壳（我们不要时间戳）
        import torchaudio  # noqa: F401
    except Exception:  # noqa: BLE001
        sys.modules.setdefault("torchaudio", types.ModuleType("torchaudio"))


_SHIM_NAME = "kaldiio"          # 上游 asr_feat.py 顶层 import 的名字（见模块说明·只在导入那一刻存在）
_ABSENT = object()


def _kaldi_shim() -> types.ModuleType:
    shim = types.ModuleType(_SHIM_NAME, "Lucia 自写的 Kaldi 矩阵读取（只有 load_mat）·加载上游代码时临时挂上")
    shim.load_mat = kaldi_mat.load_mat   # type: ignore[attr-defined]
    return shim


def _import_upstream(sub: str) -> Any:
    """导入上游子模块；导入期间临时挂上读取壳，导完恢复 sys.modules 原状（进程里不留这个名字）。"""
    name = f"{_PKG}.{sub}"
    if name in sys.modules:
        return sys.modules[name]
    prev = sys.modules.get(_SHIM_NAME, _ABSENT)
    sys.modules[_SHIM_NAME] = _kaldi_shim()
    try:
        return importlib.import_module(name)
    finally:
        if prev is _ABSENT:
            sys.modules.pop(_SHIM_NAME, None)
        else:
            sys.modules[_SHIM_NAME] = prev   # type: ignore[assignment]


def _load_pickle(torch: Any, path: str) -> tuple[Any, Any]:
    """兼容期（FIRERED_ALLOW_PICKLE=1）读旧 pickle：weights_only=True 的受限反序列化器 + 只放行 argparse.Namespace
    （上游 args 的类型·实测原件里除 torch 自身与 OrderedDict 外只有它）——任何别的类/函数一律拒绝。"""
    import argparse
    torch.serialization.add_safe_globals([argparse.Namespace])
    try:
        pkg = torch.load(path, map_location="cpu", weights_only=True, mmap=True)
    except TypeError:                          # 旧 torch 没有 mmap 参数
        pkg = torch.load(path, map_location="cpu", weights_only=True)
    return pkg["args"], pkg["model_state_dict"]


def _read_weights(torch: Any, md: str) -> tuple[Any, Any]:
    """→ (args, state_dict)。safetensors：头部 JSON + 原始字节，按文件映射零拷贝读入（没有任何代码路径）。"""
    kind, wpath, apath = weights_in(md)
    if kind == "safetensors":
        from safetensors.torch import load_file
        return load_args(apath), load_file(wpath, device="cpu")
    return _load_pickle(torch, wpath)


def _load_model(torch: Any, aed: Any, md: str, device: str = "cpu") -> Any:
    """省内存加载：权重按文件映射（mmap）读，模型骨架建好后直接「认领」映射的权重（assign=True），
    骨架自己那份随即释放——峰值约 1 份权重（4.6GB），而不是「骨架 + 检查点」两份（实测顶到 9GB，
    6g 的识别容器被打进交换区、重启）。骨架不能建在 meta 设备上：上游位置编码里有 .item()。
    旧 torch 没有 assign 参数 → 退回普通 load_state_dict。strict=False 与上游一致；缺键只提示不拦。"""
    args, sd = _read_weights(torch, md)
    if device == "cuda":       # 显卡：骨架直接建在显存里，映射的权重逐个拷上去——主机内存只过文件页
        with torch.device("cuda"):
            model = aed.FireRedAsrAed.from_args(args)
        res = model.load_state_dict(sd, strict=False)
    else:
        model = aed.FireRedAsrAed.from_args(args)
        try:
            res = model.load_state_dict(sd, strict=False, assign=True)
        except TypeError:
            res = model.load_state_dict(sd, strict=False)
    missing = list(getattr(res, "missing_keys", []) or [])
    unexpected = list(getattr(res, "unexpected_keys", []) or [])
    if missing or unexpected:
        print(f"[firered] 权重键对不齐：缺 {len(missing)} 多 {len(unexpected)}（strict=False·与上游一致）")
    del sd
    return model


class FireRed:
    """加载一次，反复转写。`device` = "cuda" / "cpu"。"""

    def __init__(self, device: str = "cpu", threads: int = 4) -> None:
        import torch
        _import_pkg()
        feat = _import_upstream("data.asr_feat")
        aed = _import_upstream("models.fireredasr_aed")
        tok = _import_upstream("tokenizer.aed_tokenizer")
        if device == "cpu":
            torch.set_num_threads(max(1, threads))
        self.torch = torch
        self.device = device
        md = model_dir()
        if not md:
            raise FileNotFoundError(f"本机中文语音模型不齐（要 {', '.join(_FILES)}；旧 {PICKLE_FILE} 不再加载）")
        self.feat = feat.ASRFeatExtractor(os.path.join(md, "cmvn.ark"))
        model = _load_model(torch, aed, md, device)
        model.eval()
        self.model = model.to(device)
        self.tok = tok.ChineseCharEnglishSpmTokenizer(os.path.join(md, "dict.txt"),
                                                      os.path.join(md, "train_bpe1000.model"))

    def transcribe(self, pcm16: Any, sample_rate: int = 16000) -> str:
        """int16 单声道采样 → 文字（无标点）。"""
        return self.transcribe_conf(pcm16, sample_rate)[0]

    def transcribe_conf(self, pcm16: Any, sample_rate: int = 16000) -> tuple[str, float]:
        """同上，另返回模型自己的置信度（0~1·判断「中英夹杂」还是「把噪声里的英文听成中文」用）。"""
        torch = self.torch
        with torch.no_grad():
            feats, lengths, _durs, _p, _u = self.feat([(sample_rate, pcm16)], ["u"])
            if feats is None:
                return "", 0.0
            feats, lengths = feats.to(self.device), lengths.to(self.device)
            hyps = self.model.transcribe(feats, lengths, _BEAM, 1, 0, _SMOOTH, _LEN_PEN, _EOS_PEN,
                                         False, None, 0.0)
        if not hyps:
            return "", 0.0
        h = hyps[0][0]
        ids = [int(i) for i in h["yseq"].cpu()]
        text = re.sub(r"(<blank>)|(<sil>)", "", self.tok.detokenize(ids)).strip()
        try:
            conf = float(h["confidence"].cpu().item())
        except Exception:  # noqa: BLE001
            conf = 0.0
        return text, conf

    def close(self) -> None:
        try:
            del self.model
            if self.device == "cuda":
                self.torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass
