#!/usr/bin/env python3
"""Python 依赖带哈希锁定（供应链钉死）：生成 deps/*.lock + 核对。

人改的是「钉版清单」（每一行都是 `包==确切版本`，间接依赖也列全）：
  requirements.txt            出厂运行时依赖（主镜像与识别镜像都装）
  deps/build.txt              builder 阶段的编译工具（层不进最终镜像）
  deps/nuitka.txt             HARDEN=nuitka 时的加固编译器（PyPI 只有源码包）
  deps/torch.txt              识别镜像的 torch 运行时（按架构取 PyTorch 官方索引：x86_64=cu128 / aarch64=cpu）
  deps/kbvision.txt           识别镜像另需的小包
  deps/cad.txt                识别镜像·CAD 图纸读取（ezdxf·无论是否烤中文语音都装）
  deps/eng.txt                识别镜像·硬件类工程文件读取（olefile·读 Altium 文件的 OLE 容器）
  deps/cuda.txt               BAKE_FIRERED=0 时单装的显卡计算库（仅 x86_64）
  deps/onnxruntime-gpu.txt    INSTALL_GPU=1 时的显卡版嵌入推理（仅 x86_64）
  deps/compute.txt            计算镜像（计算沙箱·AI 写的数据分析程序在里面跑·deploy/compute/Dockerfile）
本脚本按每行的确切版本，到对应索引取该版本「能装在 CPython 3.12 + Linux x86_64 / aarch64 上的轮子」的 sha256，
写成 deps/*.lock；Dockerfile 用 `pip install --require-hashes --no-deps --only-binary=:all:` 按锁安装，装完 `pip check`
兜底依赖闭合（锁里少列了谁，构建当场失败）。任何一个包在它该装的架构上找不到轮子 → 生成失败并列出来。

  python scripts/pin_requirements.py lock      重新生成全部 .lock（联网·只读 PyPI / PyTorch 索引）
  python scripts/pin_requirements.py check     离线核对：清单全是 ==、锁与清单逐行同版同条件、每条都带哈希（测试也调它）
  python scripts/pin_requirements.py verify --arch aarch64
                                               按锁真下载一遍（pip download --require-hashes·按架构过滤条件）——
                                               本机只能构建 x86_64 镜像时，用它证明 arm64 的轮子与哈希也齐
文件名 → 哈希只从索引读、不下载文件本身（PyPI JSON 接口 / PyTorch 简单索引页上的 #sha256=）；同一版本的已发布文件
不可替换，所以重新生成只会多出新上传的轮子哈希，不会让旧哈希失效。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from packaging.markers import Marker
from packaging.requirements import Requirement
from packaging.tags import Tag, compatible_tags, cpython_tags
from packaging.utils import InvalidWheelFilename, canonicalize_name, parse_wheel_filename
from packaging.version import Version

REPO = Path(__file__).resolve().parent.parent
PYPI_JSON = "https://pypi.org/pypi/{name}/{version}/json"
PYPI_SIMPLE = "https://pypi.org/simple"
TORCH_INDEX = {"x86_64": "https://download.pytorch.org/whl/cu128", "aarch64": "https://download.pytorch.org/whl/cpu"}
ARCHES = ("x86_64", "aarch64")
GLIBC_MAX = 41          # python:3.12-slim = Debian 13（glibc 2.41）
HEADER = ("# 由 scripts/pin_requirements.py 按 {src} 生成——勿手改（改版本请改 {src} 再运行 lock）。\n"
          "# 安装：pip install --require-hashes --no-deps {binary}-r <本文件>{index}\n")
_HASH = re.compile(r"^sha256:[0-9a-f]{64}$")


@dataclass(frozen=True)
class LockSpec:
    src: str
    out: str
    source: str = "pypi"            # pypi | torch
    sdist_ok: bool = False          # 只有源码包的（Nuitka）：收 sdist 哈希，在 builder 里 --no-build-isolation 本地构建


LOCKS: tuple[LockSpec, ...] = (
    LockSpec("requirements.txt", "deps/runtime.lock"),
    LockSpec("deps/build.txt", "deps/build.lock"),
    LockSpec("deps/nuitka.txt", "deps/nuitka.lock", sdist_ok=True),
    LockSpec("deps/torch.txt", "deps/torch.lock", source="torch"),
    LockSpec("deps/kbvision.txt", "deps/kbvision.lock"),
    LockSpec("deps/cad.txt", "deps/cad.lock"),
    LockSpec("deps/eng.txt", "deps/eng.lock"),
    LockSpec("deps/cuda.txt", "deps/cuda.lock"),
    LockSpec("deps/onnxruntime-gpu.txt", "deps/onnxruntime-gpu.lock"),
    LockSpec("deps/compute.txt", "deps/compute.lock"),     # 计算镜像（计算沙箱）
)
# 开发 / 测试工具：只许出现在 requirements-dev.txt（出厂镜像不装）
DEV_TOOLS = frozenset({"pytest", "pytest-asyncio", "pytest-cov", "coverage", "hypothesis", "mypy", "mypy-extensions",
                       "ruff", "pluggy", "iniconfig", "pathspec", "librt", "ast-serialize", "sortedcontainers",
                       "pip-audit", "bandit", "semgrep", "black", "isort", "flake8", "pylint", "tox", "nox"})


@dataclass
class Pin:
    name: str                       # 原样（大小写保留）
    version: str
    marker: str = ""
    hashes: list[str] = field(default_factory=list)

    @property
    def key(self) -> tuple[str, str, str]:
        return canonicalize_name(self.name), str(Version(self.version)), self.marker

    def requirement(self) -> str:
        return f"{self.name}=={self.version}" + (f" ; {self.marker}" if self.marker else "")


# ═══════════════ 解析 ═══════════════
def parse_pin_line(line: str) -> Pin:
    """一行钉版：`包==版本 [; 条件]`（行尾注释已去掉）。不是确切版本 → ValueError。"""
    req = Requirement(line)
    specs = list(req.specifier)
    if len(specs) != 1 or specs[0].operator != "==" or "*" in specs[0].version:
        raise ValueError(f"不是 `==` 确切版本：{line}")
    return Pin(req.name + (f"[{','.join(sorted(req.extras))}]" if req.extras else ""), specs[0].version,
               str(req.marker) if req.marker else "")


def _logical_lines(text: str) -> list[str]:
    out: list[str] = []
    buf = ""
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.endswith("\\"):
            buf += line[:-1] + " "
            continue
        buf += line
        out.append(buf)
        buf = ""
    if buf:
        out.append(buf)
    return out


def _strip_comment(line: str) -> str:
    s = line.strip()
    if not s or s.startswith("#"):
        return ""
    return re.split(r"\s+#", s, maxsplit=1)[0].strip()


def parse_pins(path: Path, allow_includes: bool = False) -> list[Pin]:
    pins: list[Pin] = []
    for line in _logical_lines(path.read_text(encoding="utf-8")):
        s = _strip_comment(line)
        if not s:
            continue
        if s.startswith("-"):
            if allow_includes and re.match(r"^-r\s+\S+$", s):
                continue
            raise ValueError(f"{path.name}：不允许的选项行 {s}")
        pins.append(parse_pin_line(s))
    return pins


def parse_lock(path: Path) -> list[Pin]:
    pins: list[Pin] = []
    for line in _logical_lines(path.read_text(encoding="utf-8")):
        s = _strip_comment(line)
        if not s:
            continue
        parts = re.split(r"\s+(?=--hash=)", s)
        pin = parse_pin_line(parts[0])
        for opt in parts[1:]:
            if not opt.startswith("--hash="):
                raise ValueError(f"{path.name}：锁里只允许 --hash 选项：{opt}")
            pin.hashes.append(opt[len("--hash="):].strip())
        pins.append(pin)
    return pins


# ═══════════════ 目标平台 ═══════════════
def _env(arch: str) -> dict[str, str]:
    return {"platform_machine": arch, "sys_platform": "linux", "platform_system": "Linux", "os_name": "posix",
            "python_version": "3.12", "python_full_version": "3.12.0", "implementation_name": "cpython",
            "platform_python_implementation": "CPython", "extra": ""}


def target_arches(pin: Pin) -> list[str]:
    if not pin.marker:
        return list(ARCHES)
    m = Marker(pin.marker)
    return [a for a in ARCHES if m.evaluate(_env(a))]


def supported_tags(arch: str) -> set[Tag]:
    plats = [f"manylinux_2_{m}_{arch}" for m in range(GLIBC_MAX, 4, -1)] + [f"manylinux2014_{arch}"]
    if arch == "x86_64":
        plats += ["manylinux2010_x86_64", "manylinux1_x86_64"]
    plats.append(f"linux_{arch}")
    return set(cpython_tags((3, 12), abis=["cp312"], platforms=plats)) | \
        set(compatible_tags((3, 12), "cp312", plats))


# ═══════════════ 取哈希（只读索引）═══════════════
def _get(url: str, accept: str = "") -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "lucia-pin-requirements/1",
                                               **({"Accept": accept} if accept else {})})
    with urllib.request.urlopen(req, timeout=60) as r:   # nosec B310 - 固定 https 索引地址
        return r.read().decode("utf-8")


# 索引文件：(文件名, sha256 或 ""（索引页没给）, 下载地址)
IndexFile = tuple[str, str, str]


def files_pypi(pin: Pin) -> list[IndexFile]:
    name = canonicalize_name(pin.name.split("[")[0])
    data = json.loads(_get(PYPI_JSON.format(name=name, version=pin.version)))
    return [(u["filename"], u["digests"]["sha256"], u["url"]) for u in data.get("urls") or []]


_ANCHOR = re.compile(r'href="([^"#]+)(?:#sha256=([0-9a-f]{64}))?"')


def files_torch(pin: Pin, arches: list[str]) -> list[IndexFile]:
    name = canonicalize_name(pin.name.split("[")[0])
    out: list[IndexFile] = []
    for arch in arches:
        base = TORCH_INDEX[arch]
        page = _get(f"{base}/{name}/")
        for href, sha in _ANCHOR.findall(page):
            out.append((urllib.parse.unquote(href.rsplit("/", 1)[-1]), sha, urllib.parse.urljoin(base + "/", href)))
    return out


def _sha256_of(url: str) -> str:
    """PyTorch 索引上少数文件的链接不带 #sha256（实测 jinja2 / markupsafe 的新版）——下载这一个文件自己算。
    pip 从同一索引装的就是这个地址的这份字节，所以算出来的就是构建时要核对的值。"""
    import hashlib
    h = hashlib.sha256()
    req = urllib.request.Request(url, headers={"User-Agent": "lucia-pin-requirements/1"})
    with urllib.request.urlopen(req, timeout=600) as r:   # nosec B310 - 固定 https 索引地址
        for chunk in iter(lambda: r.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def select_hashes(pin: Pin, files: list[IndexFile], spec: LockSpec) -> tuple[list[str], list[str]]:
    """→ (哈希, 缺口说明)。只收：该版本的、能装在目标架构上的轮子；sdist_ok 时另收源码包。"""
    want = Version(pin.version)
    arches = target_arches(pin)
    covered: dict[str, bool] = dict.fromkeys(arches, False)
    hashes: set[str] = set()
    tagsets = {a: supported_tags(a) for a in arches}
    for fn, sha, url in files:
        if fn.endswith(".whl"):
            try:
                _n, ver, _b, tags = parse_wheel_filename(fn)
            except InvalidWheelFilename:
                continue
            if ver != want:
                continue
            hit = [a for a in arches if tags & tagsets[a]]
            if hit:
                hashes.add(sha or _sha256_of(url))
                for a in hit:
                    covered[a] = True
        elif spec.sdist_ok and fn.endswith((".tar.gz", ".zip")):
            hashes.add(sha or _sha256_of(url))
            for a in arches:
                covered[a] = True
    gaps = [f"{pin.requirement()}：{a} 上没有可装的轮子" for a, ok in covered.items() if not ok]
    return sorted(f"sha256:{h}" for h in hashes), gaps


def render_lock(spec: LockSpec, pins: list[Pin]) -> str:
    binary = "" if spec.sdist_ok else "--only-binary=:all: "
    index = "（--index-url = 本架构的 PyTorch 索引）" if spec.source == "torch" else ""
    lines = [HEADER.format(src=spec.src, binary=binary, index=index)]
    for p in pins:
        arches = " ".join(target_arches(p))
        lines.append(" \\\n".join([p.requirement()] + [f"    --hash={h}" for h in p.hashes]) + "\n")
        lines.append(f"    # ↑ 架构：{arches}\n")
    return "".join(lines)


def cmd_lock(only: str | None) -> int:
    gaps: list[str] = []
    for spec in LOCKS:
        if only and only not in (spec.src, spec.out):
            continue
        pins = parse_pins(REPO / spec.src)
        for p in pins:
            files = files_torch(p, target_arches(p)) if spec.source == "torch" else files_pypi(p)
            p.hashes, g = select_hashes(p, files, spec)
            gaps += g
            if not p.hashes:
                gaps.append(f"{p.requirement()}：一个可用文件都没有")
        (REPO / spec.out).write_text(render_lock(spec, pins), encoding="utf-8")
        print(f"[pin] {spec.out}：{len(pins)} 个包·{sum(len(p.hashes) for p in pins)} 个哈希")
    if gaps:
        print("[pin] ❌ 有包缺目标架构的轮子：")
        for g in gaps:
            print(f"[pin]   · {g}")
        return 1
    return 0


# ═══════════════ 离线核对（测试与 CI 用）═══════════════
def check() -> list[str]:
    probs: list[str] = []
    for spec in LOCKS:
        try:
            src = parse_pins(REPO / spec.src)
        except (OSError, ValueError) as e:
            probs.append(f"{spec.src}：{e}")
            continue
        lock_path = REPO / spec.out
        if not lock_path.exists():
            probs.append(f"缺 {spec.out}——运行 scripts/pin_requirements.py lock")
            continue
        try:
            lock = parse_lock(lock_path)
        except ValueError as e:
            probs.append(f"{spec.out}：{e}")
            continue
        a = [p.key for p in src]
        b = [p.key for p in lock]
        if len(set(a)) != len(a):
            probs.append(f"{spec.src} 有重复行")
        if a != b:
            miss = sorted(set(a) - set(b))
            extra = sorted(set(b) - set(a))
            probs.append(f"{spec.out} 与 {spec.src} 不一致（缺 {miss[:5]}·多 {extra[:5]}"
                         + ("·顺序不同" if not miss and not extra else "") + "）——重新运行 lock")
        for p in lock:
            if not p.hashes:
                probs.append(f"{spec.out}：{p.requirement()} 没有哈希")
            bad = [h for h in p.hashes if not _HASH.match(h)]
            if bad:
                probs.append(f"{spec.out}：{p.requirement()} 哈希格式不对 {bad[:2]}")
    try:
        dev = parse_pins(REPO / "requirements-dev.txt", allow_includes=True)
        if "-r requirements.txt" not in (REPO / "requirements-dev.txt").read_text(encoding="utf-8"):
            probs.append("requirements-dev.txt 应以 -r requirements.txt 带上运行时依赖")
        runtime = {canonicalize_name(p.name.split("[")[0]): p for p in parse_pins(REPO / "requirements.txt")}
        for p in dev:
            n = canonicalize_name(p.name.split("[")[0])
            if n in runtime and runtime[n].version != p.version:
                probs.append(f"requirements-dev.txt 的 {n} 与运行时版本不同")
        leaked = sorted(set(runtime) & DEV_TOOLS)
        if leaked:
            probs.append(f"出厂运行时依赖里混进了开发 / 测试工具：{leaked}")
    except (OSError, ValueError) as e:
        probs.append(f"requirements-dev.txt：{e}")
    return probs


def cmd_check() -> int:
    probs = check()
    if probs:
        print(f"[pin] ❌ 依赖锁核对未过（{len(probs)} 处）：")
        for p in probs:
            print(f"[pin]   · {p}")
        return 1
    print(f"[pin] ✓ {len(LOCKS)} 份锁与清单一致·全部带哈希·出厂依赖无开发工具")
    return 0


# ═══════════════ 按架构真下载核对（联网·可选）═══════════════
def cmd_verify(arches: list[str], only: str | None) -> int:
    rc = 0
    for spec in LOCKS:
        if (only and only not in (spec.src, spec.out)) or spec.sdist_ok:
            continue   # 源码包与架构无关，由 builder 阶段构建时校验
        pins = parse_lock(REPO / spec.out)
        for arch in arches:
            sel = [p for p in pins if arch in target_arches(p)]
            if not sel:
                continue
            with tempfile.TemporaryDirectory(prefix="pinverify-") as td:
                req = Path(td) / "req.txt"
                req.write_text("".join(" ".join([f"{p.name}=={p.version}"] + [f"--hash={h}" for h in p.hashes]) + "\n"
                                       for p in sel), encoding="utf-8")
                idx = TORCH_INDEX[arch] if spec.source == "torch" else PYPI_SIMPLE
                # pip 不会把 PEP 600 的 manylinux_2_N 自动展开成更老的版本 → 把 glibc 2.41 能装的平台标签逐个列出
                plats = [f"manylinux_2_{m}_{arch}" for m in range(GLIBC_MAX, 16, -1)] + \
                    [f"manylinux2014_{arch}", f"linux_{arch}"]
                cmd = [sys.executable, "-m", "pip", "download", "-q", "--no-deps", "--require-hashes",
                       "--only-binary=:all:", *[x for p in plats for x in ("--platform", p)],
                       "--python-version", "3.12", "--implementation", "cp", "--abi", "cp312",
                       "--index-url", idx, "-d", str(Path(td) / "dl"), "-r", str(req)]
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
                ok = r.returncode == 0
                print(f"[pin] {'✓' if ok else '❌'} {spec.out} @ {arch}：{len(sel)} 个包"
                      + ("" if ok else f"\n{r.stderr.strip()[-1500:]}"))
                rc |= 0 if ok else 1
    return rc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    lk = sub.add_parser("lock")
    lk.add_argument("--only", help="只重新生成这一份（源清单或锁文件路径）")
    sub.add_parser("check")
    vf = sub.add_parser("verify")
    vf.add_argument("--arch", action="append", choices=ARCHES)
    vf.add_argument("--only")
    a = ap.parse_args()
    if a.cmd == "lock":
        return cmd_lock(a.only)
    if a.cmd == "check":
        return cmd_check()
    return cmd_verify(a.arch or list(ARCHES), a.only)


if __name__ == "__main__":
    raise SystemExit(main())
