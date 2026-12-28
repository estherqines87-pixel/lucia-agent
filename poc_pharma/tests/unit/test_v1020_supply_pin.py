# ruff: noqa: N802
"""供应链钉死+ 开源许可两个 的红线锁。

锁住：① 所有 requirements / deps 清单每行都是 `==` 确切版本；② 出厂运行时依赖不含测试 / 开发工具；
③ deps/*.lock 与清单逐行一致且都带 sha256，Dockerfile 只按锁 `--require-hashes --no-deps` 装；
④ 所有 Dockerfile 的基础镜像带 digest，随包 postgres / valkey 按 digest 拉（缓存库换成 Valkey）；⑤ npm 构建只走 `npm ci`；
⑥ 许可红线：除白名单（历史记录 / 识别规则 / 存档设计稿 / 本锁）外，仓库里任何地方都不再引用两个已移除的包。
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
import pin_requirements as pr  # noqa: E402

REQ_FILES = ["requirements.txt", "requirements-dev.txt", "poc_pharma/requirements.txt",
             *sorted(str(p.relative_to(ROOT)) for p in (ROOT / "deps").glob("*.txt"))]
_SHA = re.compile(r"@sha256:[0-9a-f]{64}$")


# ── ① 全部钉死 ──
@pytest.mark.parametrize("rel", REQ_FILES)
def test_依赖清单每行都是确切版本(rel: str) -> None:
    bad = []
    for line in pr._logical_lines((ROOT / rel).read_text(encoding="utf-8")):
        s = pr._strip_comment(line)
        if not s or re.match(r"^-r\s+requirements\.txt$", s):
            continue
        try:
            pr.parse_pin_line(s)
        except ValueError as e:
            bad.append(f"{s}（{e}）")
    assert bad == [], f"{rel} 有没钉死的行：{bad}"


def test_没有任何大于等于写法与裸包名() -> None:
    for rel in REQ_FILES:
        for line in (ROOT / rel).read_text(encoding="utf-8").splitlines():
            s = line.split("#", 1)[0].strip()
            if not s or s.startswith("-r "):
                continue
            assert "==" in s and not re.search(r">=|<=|~=|!=|===|\*", s), f"{rel}：{line}"


def test_CI清单与出厂清单同版() -> None:
    rt = {pr.canonicalize_name(p.name.split("[")[0]): p.version
          for f in ("requirements.txt", "requirements-dev.txt")
          for p in pr.parse_pins(ROOT / f, allow_includes=True)}
    for p in pr.parse_pins(ROOT / "poc_pharma/requirements.txt"):
        n = pr.canonicalize_name(p.name.split("[")[0])
        assert rt.get(n) == p.version, f"poc_pharma/requirements.txt 的 {n}=={p.version} 与出厂 / 开发清单（{rt.get(n)}）不一致"


# ── ② 出厂不装开发 / 测试工具 ──
def test_出厂运行时依赖不含开发测试工具() -> None:
    shipped = set()
    for f in ("requirements.txt", "deps/torch.txt", "deps/kbvision.txt", "deps/cad.txt", "deps/eng.txt", "deps/cuda.txt",
              "deps/onnxruntime-gpu.txt"):
        shipped |= {pr.canonicalize_name(p.name.split("[")[0]) for p in pr.parse_pins(ROOT / f)}
    assert not (shipped & pr.DEV_TOOLS), shipped & pr.DEV_TOOLS
    assert "cython" not in shipped and "nuitka" not in shipped, "编译工具只在 builder 阶段（层不进最终镜像）"
    dev = {pr.canonicalize_name(p.name) for p in pr.parse_pins(ROOT / "requirements-dev.txt", allow_includes=True)}
    assert {"pytest", "hypothesis", "mypy", "ruff", "pytest-asyncio", "pytest-cov"} <= dev


def test_生产代码不在运行时import开发工具() -> None:
    pat = re.compile(r"^\s*(?:import|from)\s+(pytest|_pytest|hypothesis|mypy|ruff|coverage|Cython|pyximport|pluggy)\b",
                     re.M)
    hits = []
    for p in (ROOT / "poc_pharma").rglob("*.py"):
        if "tests" in p.parts or "conftest" in p.name:
            continue
        if pat.search(p.read_text(encoding="utf-8", errors="ignore")):
            hits.append(str(p.relative_to(ROOT)))
    assert hits == [], f"出厂镜像不装这些工具，生产代码 import 会在出厂 import 闸⑦崩：{hits}"


# ── ③ 哈希锁 ──
def test_锁与清单一致且全部带哈希() -> None:
    assert pr.check() == []


def test_锁文件格式_解析与渲染往返() -> None:
    spec = pr.LockSpec("x.txt", "x.lock")
    pins = [pr.Pin("Foo_Bar", "1.2.3", "", ["sha256:" + "a" * 64, "sha256:" + "b" * 64]),
            pr.Pin("torch", "2.9.1+cpu", 'platform_machine == "aarch64"', ["sha256:" + "c" * 64])]
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "x.lock"
        p.write_text(pr.render_lock(spec, pins), encoding="utf-8")
        back = pr.parse_lock(p)
    assert [b.key for b in back] == [x.key for x in pins]
    assert [b.hashes for b in back] == [x.hashes for x in pins]
    with pytest.raises(ValueError):
        pr.parse_pin_line("foo>=1.0")
    with pytest.raises(ValueError):
        pr.parse_pin_line("foo==1.*")


def test_选哈希只收目标架构能装的轮子() -> None:
    pin = pr.Pin("demo", "1.0.0")
    files = [("demo-1.0.0-cp312-cp312-manylinux_2_28_x86_64.whl", "1" * 64, ""),
             ("demo-1.0.0-cp312-cp312-manylinux_2_28_aarch64.whl", "2" * 64, ""),
             ("demo-1.0.0-cp312-cp312-win_amd64.whl", "3" * 64, ""),
             ("demo-1.0.0-cp311-cp311-manylinux_2_28_x86_64.whl", "4" * 64, ""),
             ("demo-1.0.0-cp312-cp312-musllinux_1_2_x86_64.whl", "5" * 64, ""),
             ("demo-1.0.0.tar.gz", "6" * 64, ""),
             ("demo-0.9.0-py3-none-any.whl", "7" * 64, "")]
    hashes, gaps = pr.select_hashes(pin, files, pr.LockSpec("a", "b"))
    assert hashes == ["sha256:" + "1" * 64, "sha256:" + "2" * 64] and gaps == []
    only_x86 = pr.Pin("demo", "1.0.0", 'platform_machine == "x86_64"')
    h2, g2 = pr.select_hashes(only_x86, files[:1], pr.LockSpec("a", "b"))
    assert h2 == ["sha256:" + "1" * 64] and g2 == []
    _h3, g3 = pr.select_hashes(pin, files[:1], pr.LockSpec("a", "b"))
    assert g3 and "aarch64" in g3[0], "缺 arm64 轮子必须报出来"
    h4, g4 = pr.select_hashes(pin, files[5:6], pr.LockSpec("a", "b", sdist_ok=True))
    assert h4 == ["sha256:" + "6" * 64] and g4 == []


# ── ④ 基础镜像 digest ──
# ── ⑤ npm 只走 ci ──
# ── ⑥ 许可红线：两个已移除的包不许再回来 ──
_BANNED = ("kaldiio", "splinetool")
_ALLOW_DIRS = ("frontend/design_archive/spline_paused/",)


def _repo_files() -> list[str]:
    try:
        out = subprocess.run(["git", "-c", "core.quotePath=false", "ls-files", "-z", "--cached", "--others",
                              "--exclude-standard"], cwd=ROOT, capture_output=True, timeout=60, check=True).stdout
        return [f for f in out.decode("utf-8").split("\0") if f]
    except (OSError, subprocess.SubprocessError):
        skip = {".git", "node_modules", ".venv", "dist", "release", ".claude", "__pycache__"}
        return [str(p.relative_to(ROOT)) for p in ROOT.rglob("*")
                if p.is_file() and not (set(p.relative_to(ROOT).parts) & skip)]
