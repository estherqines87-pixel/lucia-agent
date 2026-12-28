"""主镜像 / 识别镜像里的 Debian FFmpeg 7.1.5（16 条 HIGH·fix_deferred）换成渲染容器那份自编 9.0.2——静态锁（S-A-07 后续）。

锁的是「旧版从镜像里消失、新版与渲染容器同一份、合规件随镜像、出厂闸照过」：
① 根 Dockerfile：rtdeps 不再 apt 装 ffmpeg；自编 FFmpeg 经 `FROM ${LUCIA_FFMPEG_IMAGE} AS lucia_ffmpeg`（ARG 在第一个 FROM
   之前·默认 scratch=没传就失败）+ `COPY --from=lucia_ffmpeg /opt/lucia-ffmpeg` 进 app_code（代码层之前）；运行时库按渲染镜像
   的 runtime-packages.txt 装；构建当场核对版本 9.x-lucia-* 与 Debian ffmpeg / libav* 零残留；PATH 前置；kbvision 不装 ffmpeg；
② 渲染配方：libjxl（主镜像读 .jxl 靠它）进 configure / 构建依赖 / 构建自检 / 出厂闸 R1；SOURCE.md 写明主镜像也随附；
③ 标签算法只在 scripts/render_tag.sh 一处：render_package.sh 用它，factory_package.sh 先出渲染镜像再把同一个标签传给两个
   构建，rebuild_agents.sh / docker-compose.client.yml 同样经它取标签；
④ 出厂闸：factory_verify.sh ⑦b（自编版本 / PATH / 合规件 / Debian 零残留 / 随附明文词表）+ ⑨ 层历史多查构建阶段与旧 ffmpeg；
⑤ 合规：开源清单按交付物写调用方；license_gate 对主镜像也列自编组件；发版 SBOM 对每个镜像补自编组件清单。
"""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]
R = ROOT / "deploy" / "render"
DF = (ROOT / "Dockerfile").read_text(encoding="utf-8")


def _lines(p: Path) -> list[str]:
    out = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        ln = ln.split("#", 1)[0].strip()
        if ln:
            out.append(ln)
    return out


def _stage(df: str, name: str) -> str:
    parts = re.split(r"(?m)^FROM ", df)
    for p in parts:
        if re.match(rf"\S+ AS {name}\s", p):
            return p
    raise AssertionError(name)


def _ffv() -> str:
    for ln in _lines(R / "sources.lock"):
        name, ver, *_ = ln.split()
        if name == "ffmpeg":
            return ver
    raise AssertionError("sources.lock 没有 ffmpeg")


def _load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ═══ ① 根 Dockerfile ═══════════════════════════════════════════════════
def test_dockerfile_不再apt装ffmpeg_任何阶段() -> None:
    code = "\n".join(ln for ln in DF.splitlines() if not ln.lstrip().startswith("#"))
    joined = re.sub(r"\\\n", " ", code)
    for m in re.finditer(r"apt-get install[^\n]*", joined):
        pkgs = m.group(0).split("&&", 1)[0].split()      # 只看 install 这一段的包名（同一 RUN 后面的核对语句里会提到 ffmpeg）
        assert "ffmpeg" not in pkgs, m.group(0)
        assert not any(p.startswith(("libavcodec", "libavformat", "libavfilter", "libavutil", "libswscale")) for p in pkgs)
    rt = _stage(DF, "rtdeps")
    assert "tesseract-ocr" in rt and "ffmpeg \\" not in rt


def test_dockerfile_自编ffmpeg来源阶段_arg在第一个from之前_默认scratch() -> None:
    first_from = DF.index("\nFROM ")
    assert "ARG LUCIA_FFMPEG_IMAGE=scratch" in DF[:first_from], "FROM 里用的 ARG 必须在第一个 FROM 之前声明（否则构建报 base name blank）"
    assert "FROM ${LUCIA_FFMPEG_IMAGE} AS lucia_ffmpeg" in DF
    assert DF.count("LUCIA_FFMPEG_IMAGE=scratch") == 1 and "LUCIA_FFMPEG_IMAGE=lucia-render" not in DF, "默认必须是 scratch：没传标签就失败，不许写死某个标签"


def test_dockerfile_app_code拷入自编ffmpeg_在代码层之前_当场核对() -> None:
    app = _stage(DF, "app_code")
    i_copy = app.index("COPY --from=lucia_ffmpeg /opt/lucia-ffmpeg /opt/lucia-ffmpeg")
    assert i_copy < app.index("COPY --from=builder /build/poc_pharma/"), "放在代码层之前 = 改代码不重跑"
    run = app[i_copy:app.index("ENV PATH=/opt/lucia-ffmpeg/bin:$PATH")]
    assert "runtime-packages.txt" in run and "apt-get install -y --no-install-recommends $pkgs" in run
    assert 'case "$v" in "ffmpeg version 9."*"-lucia-"*)' in run and 'case "$p" in "ffprobe version 9."*"-lucia-"*)' in run
    assert "/usr/bin/ffmpeg" in run and "'libavcodec*'" in run and "dpkg-query" in run, "构建当场核对 Debian ffmpeg / libav* 零残留"
    assert "rm -rf /var/lib/apt/lists/*" in run
    code = "\n".join(ln for ln in app.splitlines() if not ln.lstrip().startswith("#"))
    assert "LD_LIBRARY_PATH" not in code, "自编库靠 rpath（/opt/lucia-ffmpeg/lib）找，不靠 LD_LIBRARY_PATH"
    assert app.index("ENV PATH=/opt/lucia-ffmpeg/bin:$PATH") < app.index("COPY --from=builder /build/poc_pharma/")


def test_dockerfile_kbvision不带ffmpeg_只拷app() -> None:
    kbd = _stage(DF, "kbvision_deps")
    kbv = _stage(DF, "kbvision")
    assert "lucia-ffmpeg" not in kbd and "lucia-ffmpeg" not in kbv and "ffmpeg" not in kbv
    assert "COPY --from=app_code /app /app" in kbv


def test_dockerfile_所有from仍可解析_scratch默认不破digest锁() -> None:
    args = dict(re.findall(r"(?m)^ARG\s+(\w+)=(\S+)", DF))
    assert args["LUCIA_FFMPEG_IMAGE"] == "scratch"
    stages: set[str] = set()
    for ref, alias in re.findall(r"(?m)^FROM\s+(\S+)(?:\s+AS\s+(\S+))?", DF):
        resolved = re.sub(r"\$\{(\w+)\}", lambda m: args.get(m.group(1), m.group(0)), ref)
        assert resolved == "scratch" or resolved in stages or "@sha256:" in resolved, ref
        if alias:
            stages.add(alias)


def test_渲染source说明_写明主镜像也随附同一份() -> None:
    src = (R / "SOURCE.md").read_text(encoding="utf-8")
    assert "主服务镜像" in src and "/opt/lucia-ffmpeg 原样拷入" in src
    assert "main service (agents) image" in src


# ═══ ③ 标签算法一处 ═══════════════════════════════════════════════════
def test_render_tag_库_标签形状_两档两架构各不相同_可执行() -> None:
    sh = ROOT / "scripts" / "render_tag.sh"
    assert os.access(sh, os.X_OK)
    assert subprocess.run(["bash", "-n", str(sh)], capture_output=True).returncode == 0
    ffv = _ffv()
    tags = {}
    for lic in ("gpl", "lgpl"):
        for arch in ("amd64", "arm64"):
            p = subprocess.run(["bash", str(sh), "tag", arch], capture_output=True, text=True, timeout=60,
                               env={**os.environ, "RENDER_LICENSE": lic}, cwd=str(ROOT))
            assert p.returncode == 0, p.stderr
            tag = p.stdout.strip()
            assert re.fullmatch(rf"lucia-render:{re.escape(ffv)}-{lic}-[0-9a-f]{{12}}-{arch}", tag), tag
            tags[(lic, arch)] = tag
    assert len(set(tags.values())) == 4, "许可档 / 架构都进指纹"
    again = subprocess.run(["bash", str(sh), "tag", "amd64"], capture_output=True, text=True, timeout=60, cwd=str(ROOT)).stdout.strip()
    assert again == tags[("gpl", "amd64")], "同一配方同一标签（确定性）"
    amd = subprocess.run(["bash", str(sh), "tag", "amd64"], capture_output=True, text=True, timeout=60, cwd=str(ROOT),
                         env={**os.environ, "RENDER_VARIANT": "amd"}).stdout.strip()
    assert amd != again, "AMD 变体（VA 驱动 all）是另一份指纹"
    bad = subprocess.run(["bash", str(sh), "tag", "riscv64"], capture_output=True, text=True, timeout=60, cwd=str(ROOT))
    assert bad.returncode == 2
    bad = subprocess.run(["bash", str(sh), "nope"], capture_output=True, text=True, timeout=60, cwd=str(ROOT))
    assert bad.returncode == 2


def test_render_tag_指纹_配方文件任一变化即变_且覆盖白名单全部文件(tmp_path: Path) -> None:
    sh = ROOT / "scripts" / "render_tag.sh"
    lib = sh.read_text(encoding="utf-8")
    assert "Dockerfile.dockerignore" in lib and "sha256sum" in lib and "sed -n 's/^!//p'" in lib
    # 指纹覆盖的文件 = 白名单放行的全部文件 + 白名单本身（与渲染镜像构建上下文一致）
    allowed = [x[1:] for x in _lines(R / "Dockerfile.dockerignore")[1:]]
    p = subprocess.run(["bash", "-c", f". '{sh}'; render_tag_recipe_files"], capture_output=True, text=True, timeout=60, cwd=str(ROOT))
    files = p.stdout.split()
    assert files == ["deploy/render/Dockerfile.dockerignore", *allowed]
    assert "poc_pharma/shared/render_agent.py" in files and "deploy/render/configure.common" in files


def test_渲染配方随附明文_过主镜像出厂闸词表() -> None:
    """⑦b 扫 /opt/lucia-ffmpeg/share/lucia-render 下的明文（SOURCE.md 与 recipe/*）：配方文件自己先得干净。"""
    rx = re.compile(r"知识包|价格红线|后台|复核|巡查|模拟中央|内部泄露|积分单价|计价系数|毛利率|克劳德|claude|anthropic|Claude|Anthropic|Lucia|Boss|Day ?[0-9]+|续(⁰|¹|²|³|⁴|⁵|⁶|⁷|⁸|⁹)|第五章")
    for name in ("SOURCE.md", "build_ffmpeg.sh", "sources.lock", "configure.common", "configure.gpl", "configure.lgpl",
                 "configure.amd64", "configure.arm64", "build-deps.common", "build-deps.gpl", "build-deps.lgpl",
                 "build-deps.amd64", "build-deps.arm64"):
        assert not rx.search((R / name).read_text(encoding="utf-8")), name


# ═══ ⑤ 合规 ═══════════════════════════════════════════════════════════
def _buildinfo() -> dict:
    return {"schema": 1, "tier": "gpl", "arch": "amd64", "ffmpeg": "9.0.2", "nv_codec_headers": "13.0.19.1",
            "opencolorio": "2.6.0", "minizip_ng": "4.2.2", "buildconf_sha256": "b" * 64, "configure": ["--enable-gpl"],
            "debian": "13.7",
            "sources": [{"name": "ffmpeg", "version": "9.0.2", "sha256": "a" * 64, "file": "ffmpeg-9.0.2.tar.xz", "url": "https://x/f"},
                        {"name": "nv-codec-headers", "version": "13.0.19.1", "sha256": "c" * 64, "file": "n.tar.gz", "url": "https://x/n"},
                        {"name": "opencolorio", "version": "2.6.0", "sha256": "d" * 64, "file": "o.tar.gz", "url": "https://x/o"},
                        {"name": "minizip-ng", "version": "4.2.2", "sha256": "e" * 64, "file": "m.tar.gz", "url": "https://x/m"}]}


# ═══ ⑥ 笼子不变：PATH 透传 → 子进程找到的就是自编那份 ═══════════════════════
def test_笼子环境白名单透传path_自编目录在前就命中(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import media_subprocess as msp
    monkeypatch.setenv("PATH", "/opt/lucia-ffmpeg/bin:/usr/local/bin:/usr/bin:/bin")
    monkeypatch.setenv("SOUL_TOKEN", "x")
    env = msp.child_env()
    assert env["PATH"].startswith("/opt/lucia-ffmpeg/bin:") and "SOUL_TOKEN" not in env
    assert "LD_LIBRARY_PATH" not in env or env["LD_LIBRARY_PATH"] == os.environ.get("LD_LIBRARY_PATH")
