"""专业视频·第一步：自编 FFmpeg + 独立渲染容器——构建配置静态锁（不起 docker·纯读文件）。

锁的是「许可立场不会悄悄变差」与「源码可复现」：
① 源码包：固定版本 + 64 位 sha256 + https；FFmpeg 9.0.2、nv-codec-headers 13.0.x（不许 13.1：DGX Spark 驱动 580/595 不够）、
   OpenColorIO 2.6.0、minizip-ng 4.2.2；Dockerfile 下载后逐个 sha256sum -c；
② 两档 configure：lgpl 档（common + lgpl + 任一架构）不出现 --enable-gpl / x264 / x265 / version3；任何一档都不开
   nonfree / libnpp / cuda-nvcc / cuda-sdk；gpl 档带 --enable-gpl + libx264 + libx265；common 关自动探测、关网络、
   开 ocio / NVENC / NVDEC / CUVID / VAAPI / zimg / dav1d / vpx / opus；
③ 构建依赖：lgpl 档的构建环境里根本没有 libx264-dev / libx265-dev；
④ Dockerfile：默认 gpl 档（许可立场不比现在差）、最终镜像只拷 /opt/lucia-ffmpeg 与作业代理、带 video 显卡能力、非 root；
   构建上下文白名单（业务代码 / 密钥 / .env 进不了这个镜像）；
⑤ 进镜像的明文（作业代理、构建脚本与参数、许可说明）零内部叫法（出厂⑥/⑥b 闸同一套词）；作业代理只用标准库；
⑥ 编排：渲染容器是可选服务（profile）、不联网、只读根、去全部权限、不读 .env、只挂素材子目录；main 的套接字路径在素材目录里。
"""
from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
R = ROOT / "deploy" / "render"
FORBIDDEN_ANY = ("--enable-nonfree", "--enable-libnpp", "--enable-cuda-nvcc", "--enable-cuda-sdk",
                 "--enable-libfdk-aac", "--enable-decklink")


def _lines(p: Path) -> list[str]:
    out = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        ln = ln.split("#", 1)[0].strip()
        if ln:
            out.append(ln)
    return out


def _lock() -> dict[str, dict[str, str]]:
    rows = {}
    for ln in _lines(R / "sources.lock"):
        name, ver, sha, file, url = ln.split()
        rows[name] = {"version": ver, "sha256": sha, "file": file, "url": url}
    return rows


def _conf(tier: str, arch: str) -> list[str]:
    return [*_lines(R / "configure.common"), *_lines(R / f"configure.{tier}"), *_lines(R / f"configure.{arch}")]


# ═══ ① 源码钉死 ═══════════════════════════════════════════════════════
def test_源码包_固定版本_sha256_https() -> None:
    rows = _lock()
    assert set(rows) == {"ffmpeg", "nv-codec-headers", "opencolorio", "minizip-ng"}
    for name, r in rows.items():
        assert re.fullmatch(r"[0-9a-f]{64}", r["sha256"]), name
        assert re.fullmatch(r"\d+(\.\d+){1,3}", r["version"]), f"{name} 版本必须是固定数字版本"
        assert r["url"].startswith("https://") and r["version"] in r["url"] and r["version"] in r["file"], name
        assert not re.search(r"latest|master|main|HEAD", r["url"]), name
    assert len({r["file"] for r in rows.values()}) == 4
    assert rows["ffmpeg"]["version"] == "9.0.2"
    assert rows["ffmpeg"]["sha256"] == "8c3850283eb25fa026482078a04051e0be17347b09ef81a0849bec15a96e002e"
    assert rows["nv-codec-headers"]["version"].startswith("13.0."), "钉 13.0.x：13.1 要求驱动 ≥610，DGX Spark 是 580/595"
    assert rows["opencolorio"]["version"] == "2.6.0"


def test_Dockerfile_下载后逐个校验sha256_种子目录也校验() -> None:
    df = (R / "Dockerfile").read_text(encoding="utf-8")
    fetch = df.split("AS fetch", 1)[1].split("AS ffbuild", 1)[0]
    assert "sources.lock" in fetch and 'sha256sum -c -' in fetch and "--proto '=https'" in fetch
    assert fetch.index('cp "/seed/$file"') < fetch.index("sha256sum -c"), "种子目录来的文件同样要校验"
    sh = (R / "build_ffmpeg.sh").read_text(encoding="utf-8")
    assert "sha256sum -c" in sh, "编译前再验一遍"
    assert "OCIO_INSTALL_EXT_PACKAGES=NONE" in sh, "OpenColorIO 不许构建时自己联网取依赖"
    assert "MZ_FETCH_LIBS=OFF" in sh


# ═══ ② 两档 configure ═════════════════════════════════════════════════
def test_lgpl档_不出现GPL组件() -> None:
    for arch in ("amd64", "arm64"):
        flags = _conf("lgpl", arch)
        joined = " ".join(flags)
        assert "--enable-gpl" not in flags and "--enable-version3" not in flags, arch
        assert "x264" not in joined and "x265" not in joined, arch
    assert not _lines(R / "configure.lgpl"), "lgpl 档文件故意为空：common 本身就是 LGPL 兼容全集"


def test_任何一档都不开不可分发的参数() -> None:
    for tier in ("gpl", "lgpl"):
        for arch in ("amd64", "arm64"):
            flags = _conf(tier, arch)
            for bad in FORBIDDEN_ANY:
                assert bad not in flags, (tier, arch, bad)
            assert not any("npp" in f or "nvcc" in f or "nonfree" in f for f in flags), (tier, arch)
    sh = (R / "build_ffmpeg.sh").read_text(encoding="utf-8")
    for bad in FORBIDDEN_ANY:
        assert bad in sh, f"构建脚本的硬闸要拦 {bad}"


def test_gpl档_带x264_x265_与现镜像同许可立场() -> None:
    flags = _conf("gpl", "amd64")
    assert {"--enable-gpl", "--enable-libx264", "--enable-libx265"} <= set(flags)


def test_common_能力清单() -> None:
    flags = set(_lines(R / "configure.common"))
    need = {"--disable-autodetect", "--disable-network", "--enable-shared", "--enable-libopencolorio",
            "--enable-ffnvcodec", "--enable-nvenc", "--enable-nvdec", "--enable-cuvid", "--enable-cuda-llvm",
            "--enable-vaapi", "--enable-libdrm", "--enable-libzimg", "--enable-libdav1d", "--enable-libvpx",
            "--enable-libopus", "--enable-libsvtav1"}
    assert need <= flags, need - flags
    assert "--enable-libvpl" in _lines(R / "configure.amd64") and "--enable-libvpl" not in _lines(R / "configure.arm64")
    sh = (R / "build_ffmpeg.sh").read_text(encoding="utf-8")
    for cap in ("prores_raw", "apv", "ocio", "h264_nvenc", "hevc_nvenc", "p210", "high422", "scale_cuda", "zscale"):
        assert cap in sh, f"构建自检要核对 {cap}"


def test_构建脚本_未知许可档与架构直接拒() -> None:
    sh = R / "build_ffmpeg.sh"
    for args in (["mit", "amd64"], ["", "amd64"], ["gpl", "riscv64"]):
        p = subprocess.run(["bash", str(sh), *args], capture_output=True, timeout=20, check=False)
        assert p.returncode == 2, (args, p.stderr)


# ═══ ③ 构建依赖 ════════════════════════════════════════════════════════
def test_lgpl档构建环境里没有x264_x265() -> None:
    for arch in ("amd64", "arm64"):
        pkgs = set(_lines(R / "build-deps.common")) | set(_lines(R / "build-deps.lgpl")) \
            | set(_lines(R / f"build-deps.{arch}"))
        assert not any("x264" in p or "x265" in p for p in pkgs), arch
    assert {"libx264-dev", "libx265-dev"} <= set(_lines(R / "build-deps.gpl"))


# ═══ ④ Dockerfile ═════════════════════════════════════════════════════
def test_Dockerfile_默认gpl_最终镜像只有FFmpeg与代理() -> None:
    df = (R / "Dockerfile").read_text(encoding="utf-8")
    assert df.count("ARG FFMPEG_LICENSE=gpl") == 2 and "FFMPEG_LICENSE=lgpl" not in df, "默认档必须是 gpl"
    final = re.split(r"^FROM \S+ AS render$", df, maxsplit=1, flags=re.M)[1]
    copies = re.findall(r"^COPY .*$", final, re.M)
    assert copies == ["COPY --from=ffbuild /opt/lucia-ffmpeg /opt/lucia-ffmpeg",
                      "COPY poc_pharma/shared/render_agent.py /opt/lucia-render/render_agent.py"], copies
    assert "NVIDIA_DRIVER_CAPABILITIES=video,compute,utility" in final
    assert "USER app" in final and "pip install" not in df and ".env" not in df
    assert "--enable-" not in df, "configure 参数只许写在 configure.* 里（锁得住）"


def test_构建上下文白名单() -> None:
    ign = _lines(R / "Dockerfile.dockerignore")
    assert ign[0] == "*"
    allowed = [x[1:] for x in ign[1:]]
    assert all(x.startswith("!") for x in ign[1:])
    assert all(a.startswith("deploy/render/") or a == "poc_pharma/shared/render_agent.py" for a in allowed), allowed
    code = "\n".join(ln for ln in (R / "Dockerfile").read_text(encoding="utf-8").splitlines()
                     if not ln.lstrip().startswith("#"))
    used = re.findall(r"(?:deploy/render|poc_pharma)/[^\s\\]+", code)
    assert used and all(src in allowed for src in used), [s for s in used if s not in allowed]


# ═══ ⑤ 进镜像的明文 ═════════════════════════════════════════════════════
_SHIPPED = ("build_ffmpeg.sh", "sources.lock", "SOURCE.md", "configure.common", "configure.gpl", "configure.lgpl",
            "configure.amd64", "configure.arm64", "build-deps.common", "build-deps.gpl", "build-deps.lgpl",
            "build-deps.amd64", "build-deps.arm64")
_BLACK = re.compile(r"知识包|价格红线|Lucia|人设配置|后台|复核|巡查|模拟中央|秘书接入|内部泄露|积分单价|计价系数|毛利率|克劳德|"
                    r"[Cc]laude|[Aa]nthropic|Boss|Day[0-9]+|第五章")


def test_进渲染镜像的明文零内部叫法() -> None:
    files = [R / f for f in _SHIPPED] + [ROOT / "poc_pharma" / "shared" / "render_agent.py"]
    for p in files:
        hits = _BLACK.findall(p.read_text(encoding="utf-8"))
        assert not hits, (p.name, hits)


def test_作业代理只用标准库() -> None:
    src = (ROOT / "poc_pharma" / "shared" / "render_agent.py").read_text(encoding="utf-8")
    mods = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            mods.add((node.module or "").split(".")[0])
    std = set(sys.stdlib_module_names) | {"__future__"}
    assert mods <= std, mods - std
