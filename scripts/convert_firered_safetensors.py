#!/usr/bin/env python3
"""FireRedASR2-AED 权重：上游 pickle（model.pth.tar）→ safetensors + model_args.json（S-A-05）。

为什么：`torch.load` 读 pickle = 反序列化即可执行任意代码。签名清单 + sha256 + kbvision 隔离三道防线之外，
根上把权重换成**不可执行**的格式：safetensors（头部 JSON + 原始字节·解析器没有代码路径）+ 纯 JSON 超参。

只在中央发版机上一次性跑（要 torch + safetensors → 用识别镜像·断网）：
  docker run --rm --network none --user "$(id -u)" \\
    -v ~/lucia_work/seed/firered-aed:/w -v "$PWD":/work:ro lucia-kbvision:<版本>-amd64 \\python
    /work/scripts/convert_firered_safetensors.py --src /w产出 /w/model.safetensors + /w/model_args.json，并打印两份产
    物的 sha256（贴进 Dockerfile 的 BAKE 段与汇报）

步骤（任一步不过就停·不出半成品）：
  ① 不执行地反汇编 data.pkl（pickletools）列出全部 GLOBAL：只允许 torch 自身的张量重建函数 / 存储类、
     collections.OrderedDict、argparse.Namespace（上游 args 的类型）；出现别的名字 → 停（那就不是上游原件）。
  ② torch.load(weights_only=True)（受限反序列化器）先裸跑记结果，再只放行 argparse.Namespace 读入（mmap）。
  ③ 检查点顶层只能是 {model_state_dict, args}；args 逐项必须是 JSON 基本类型（发现别的类型立刻停、打印类型与位置·
     **绝不悄悄 pickle**）；state_dict 每个值必须是张量、不共享存储（共享 → 停）。
  ④ safetensors.torch.save_file（键名不变·指针零拷贝）+ JSON（排序键·缩进 1）。两份产物都是**确定性**输出：
     同一份原件在任何机器上再转一次字节相同（sha256 可钉进 Dockerfile / 对照中央清单）。safetensors 头部的
     __metadata__ 在底层是哈希表、多于一个键时顺序随进程随机 → 只放一个键 {"format": "pt"}，来源 sha256 记在 JSON 里。
  ⑤ 回读核对：safetensors 逐键 torch.equal；JSON 经加载器 load_args 往返与 args 逐项相等；打印产物 sha256 / 大小。

--scan-only 不需要 torch：只做第 ①步（CI / 审计用）。
"""
from __future__ import annotations

import argparse
import collections.abc
import hashlib
import io
import json
import os
import pickletools
import sys
import time
import zipfile
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from poc_pharma.shared import firered_engine as fe  # noqa: E402

# 上游原件里允许出现的 GLOBAL（model.pth.tar 只有这四个：OrderedDict / _rebuild_tensor_v2 /FloatStorage /
# argparse.Namespace）。torch 存储类按「torch 模块下以 Storage 结尾」放行，别的一律不放。
ALLOWED_GLOBALS: frozenset[tuple[str, str]] = frozenset({
    ("collections", "OrderedDict"),
    ("argparse", "Namespace"),
    ("torch._utils", "_rebuild_tensor_v2"),
})


class ConvertError(Exception):
    pass


# ═══════════ ① 静态扫描（不执行·不需要 torch）═══════════
def scan_pickle_globals(path: str) -> list[tuple[str, str]]:
    """zip 格式检查点里 data.pkl 引用的全部 (模块, 名字)。非 zip（legacy 格式）→ ConvertError（不碰）。"""
    if not zipfile.is_zipfile(path):
        raise ConvertError(f"{path} 不是 zip 格式检查点（torch legacy 格式不处理）")
    with zipfile.ZipFile(path) as z:
        pk = [n for n in z.namelist() if n == "data.pkl" or n.endswith("/data.pkl")]
        if len(pk) != 1:
            raise ConvertError(f"{path} 里 data.pkl 数量不对：{pk}")
        data = z.read(pk[0])
    ops = list(pickletools.genops(io.BytesIO(data)))
    found: set[tuple[str, str]] = set()
    for i, (op, arg, _pos) in enumerate(ops):
        if op.name in ("GLOBAL", "INST"):
            mod, _, name = str(arg).partition(" ")
            found.add((mod, name))
        elif op.name == "STACK_GLOBAL":
            strs = [a for o, a, _p in ops[max(0, i - 4):i]
                    if o.name in ("SHORT_BINUNICODE", "BINUNICODE", "BINUNICODE8", "UNICODE")]
            if len(strs) < 2:
                raise ConvertError("STACK_GLOBAL 前面不是两个字符串（无法静态判定）")
            found.add((str(strs[-2]), str(strs[-1])))
    return sorted(found)


def disallowed_globals(globs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    out = []
    for mod, name in globs:
        if (mod, name) in ALLOWED_GLOBALS:
            continue
        if mod == "torch" and name.endswith("Storage"):
            continue
        out.append((mod, name))
    return out


# ═══════════ ③ 超参 → 纯 JSON ═══════════
def _normalize(v: Any) -> Any:
    """tuple → list（JSON 没有元组）；其余原样。只在 json_basic 通过之后调用。"""
    if isinstance(v, (list, tuple)):
        return [_normalize(x) for x in v]
    if isinstance(v, dict):
        return {k: _normalize(x) for k, x in v.items()}
    return v


def args_to_dict(args: Any) -> dict[str, Any]:
    """上游 args（argparse.Namespace 或 dict）→ 只含 JSON 基本类型的 dict；别的类型 → ConvertError（打印类型）。"""
    if isinstance(args, dict):
        d = dict(args)
    elif type(args).__module__ == "argparse" and type(args).__name__ == "Namespace":
        d = dict(vars(args))
    else:
        raise ConvertError(f"args 不是 argparse.Namespace / dict：{type(args).__module__}.{type(args).__qualname__}")
    try:
        fe.json_basic(d)
    except TypeError as exc:
        raise ConvertError(f"args 含不可 JSON 化的对象：{exc}") from exc
    bad = [k for k in d if not (isinstance(k, str) and k.isidentifier())]
    if bad:
        raise ConvertError(f"args 名字不是合法标识符：{bad}")
    return _normalize(d)


def render_args_json(d: dict[str, Any], source_sha256: str, n_tensors: int) -> str:
    doc = {"format": fe.ARGS_FORMAT, "args": d,
           "source": {"file": fe.PICKLE_FILE, "sha256": source_sha256, "tensors": n_tensors}}
    return json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=1) + "\n"


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


# ═══════════ ②④⑤ 真转（要 torch + safetensors）═══════════
def convert(src_pth: str, out_dir: str, *, force: bool = False, log: Any = print) -> dict[str, Any]:
    import torch
    from safetensors.torch import load_file, save_file

    out_st = os.path.join(out_dir, fe.WEIGHTS_FILE)
    out_js = os.path.join(out_dir, fe.ARGS_FILE)
    for p in (out_st, out_js):
        if os.path.exists(p) and not force:
            raise ConvertError(f"{p} 已存在（--force 覆盖）")
    t0 = time.time()
    src_sha = sha256_file(src_pth)
    log(f"[convert] 源：{src_pth}  {os.path.getsize(src_pth)} 字节  sha256={src_sha}")

    globs = scan_pickle_globals(src_pth)
    log("[convert] ① data.pkl 引用的 GLOBAL：" + ", ".join(f"{m}.{n}" for m, n in globs))
    bad = disallowed_globals(globs)
    if bad:
        raise ConvertError("data.pkl 引用了白名单之外的名字（不是上游原件·停）：" + ", ".join(f"{m}.{n}" for m, n in bad))

    bare_ok = True
    try:
        torch.load(src_pth, map_location="cpu", weights_only=True, mmap=True)
    except Exception as exc:  # noqa: BLE001
        bare_ok = False
        log(f"[convert] ② weights_only=True 裸跑：不过（{type(exc).__name__}·预期=args 是 argparse.Namespace）")
    else:
        log("[convert] ② weights_only=True 裸跑：通过")
    import argparse as _ap
    torch.serialization.add_safe_globals([_ap.Namespace])
    pkg = torch.load(src_pth, map_location="cpu", weights_only=True, mmap=True)
    log("[convert] ② weights_only=True + 只放行 argparse.Namespace：通过")

    if not isinstance(pkg, dict) or set(pkg) != {"model_state_dict", "args"}:
        raise ConvertError(f"检查点顶层键不是 {{model_state_dict, args}}：{sorted(pkg) if isinstance(pkg, dict) else type(pkg)}")
    sd = pkg["model_state_dict"]
    if not isinstance(sd, collections.abc.Mapping) or not sd:
        raise ConvertError(f"model_state_dict 不是非空映射：{type(sd).__name__}")
    tensors: dict[str, Any] = {}
    seen_ptr: dict[int, str] = {}
    for k, v in sd.items():
        if not isinstance(k, str) or not isinstance(v, torch.Tensor):
            raise ConvertError(f"state_dict[{k!r}] 不是张量：{type(v).__module__}.{type(v).__qualname__}")
        if v.is_sparse or v.layout != torch.strided:
            raise ConvertError(f"state_dict[{k}] 不是普通稠密张量（layout={v.layout}）")
        ptr = v.untyped_storage().data_ptr()
        if v.numel() and ptr in seen_ptr:
            raise ConvertError(f"state_dict[{k}] 与 [{seen_ptr[ptr]}] 共享存储（safetensors 不允许·停·请人工确认）")
        seen_ptr[ptr] = k
        tensors[k] = v if v.is_contiguous() else v.contiguous()
    args_d = args_to_dict(pkg["args"])
    log(f"[convert] ③ 张量 {len(tensors)} 个·参数 {sum(int(t.numel()) for t in tensors.values())}·"
        f"dtype {sorted({str(t.dtype) for t in tensors.values()})}；args {len(args_d)} 项全是 JSON 基本类型")

    tmp_st, tmp_js = out_st + ".part", out_js + ".part"
    save_file(tensors, tmp_st, metadata={"format": "pt"})     # 只一个键：头部字节确定（见模块说明 ④）
    with open(tmp_js, "w", encoding="utf-8") as fh:
        fh.write(render_args_json(args_d, src_sha, len(tensors)))
    for t in (tmp_st, tmp_js):
        os.chmod(t, 0o644)                                     # 识别容器以非 root 只读挂载读它
    log(f"[convert] ④ 已写 {tmp_st} / {tmp_js}（{time.time() - t0:.0f}s）")

    back = load_file(tmp_st, device="cpu")
    if set(back) != set(tensors):
        raise ConvertError("回读键集不同")
    for k, t in tensors.items():
        b = back[k]
        if b.dtype != t.dtype or tuple(b.shape) != tuple(t.shape) or not torch.equal(b, t):
            raise ConvertError(f"回读张量不同：{k}")
    ns = fe.load_args(tmp_js)
    if vars(ns) != args_d:
        raise ConvertError("args JSON 往返不同")
    del back
    os.replace(tmp_st, out_st)
    os.replace(tmp_js, out_js)
    res = {"source_sha256": src_sha, "bare_weights_only_ok": bare_ok, "globals": [f"{m}.{n}" for m, n in globs],
           "tensors": len(tensors), "args": len(args_d),
           "outputs": {fe.WEIGHTS_FILE: {"sha256": sha256_file(out_st), "size": os.path.getsize(out_st)},
                       fe.ARGS_FILE: {"sha256": sha256_file(out_js), "size": os.path.getsize(out_js)}},
           "seconds": round(time.time() - t0, 1)}
    log(f"[convert] ⑤ 回读逐元素相等·JSON 往返相等 ✓  {res['seconds']}s")
    for name, info in res["outputs"].items():
        log(f"[convert]   {name}: {info['size']} 字节  sha256={info['sha256']}")
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--src", help=f"权重目录（里面有 {fe.PICKLE_FILE}）")
    g.add_argument("--pth", help="直接指定 pickle 文件")
    ap.add_argument("--out", help="输出目录（默认=源文件所在目录）")
    ap.add_argument("--force", action="store_true", help="覆盖已有产物")
    ap.add_argument("--scan-only", action="store_true", help="只做静态扫描（不需要 torch）")
    ap.add_argument("--json", action="store_true", help="结果另以 JSON 打到 stdout 最后一行")
    a = ap.parse_args(argv)
    src = a.pth or os.path.join(a.src, fe.PICKLE_FILE)
    if not os.path.isfile(src):
        print(f"❌ 找不到 {src}", file=sys.stderr)
        return 2
    try:
        if a.scan_only:
            globs = scan_pickle_globals(src)
            bad = disallowed_globals(globs)
            print("GLOBAL：" + ", ".join(f"{m}.{n}" for m, n in globs))
            if bad:
                print("❌ 白名单之外：" + ", ".join(f"{m}.{n}" for m, n in bad), file=sys.stderr)
                return 1
            print("✓ 只引用白名单内的名字")
            return 0
        res = convert(src, a.out or os.path.dirname(os.path.abspath(src)), force=a.force)
    except ConvertError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1
    if a.json:
        print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
