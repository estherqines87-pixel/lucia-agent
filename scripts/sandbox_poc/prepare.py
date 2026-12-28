"""计算沙箱原型·备料（宿主机跑·一次性）：把 run_poc.py 要的东西备进一个 docker 守护进程看得见的工作目录。

  1. pip download（只下轮子 --only-binary·不装不执行）→ <工作目录>/wheels/；按 zip 解开到 <工作目录>/site/（防路径穿越）
  2. 从本机已有的识别镜像拷出自编 LibreDWG（/opt/libredwg：dwg2dxf + 许可 + 对应源码包）→ <工作目录>/opt/libredwg
  3. 从本机已有的主镜像拷出中文回落字体 + DejaVu → <工作目录>/fonts
  4. make_fixtures.py 造测试图纸与表格 → <工作目录>/fixtures

拷文件用 `docker run --rm --network none --user <本人> --entrypoint cp`，不碰任何正在运行的服务容器。
用法：.venv/bin/python scripts/sandbox_poc/prepare.py ~/lucia_work/sandbox_poc
"""
from __future__ import annotations

import os
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PKGS = ["pandas", "matplotlib", "numpy==2.5.4", "pillow==13.0.0", "openpyxl==3.1.5", "xlsxwriter==3.2.9",
        "ezdxf==1.4.5", "pypdf==7.4.2"]
KBV_IMAGE = os.getenv("SBX_POC_KBV_IMAGE", "lucia-pharma_kbvision:latest")
AGENT_IMAGE = os.getenv("SBX_POC_AGENT_IMAGE", "lucia-pharma_orchestrator:latest")


def unpack(wheels: Path, site: Path) -> None:
    site.mkdir(parents=True, exist_ok=True)
    base = str(site.resolve()) + "/"
    for w in sorted(wheels.glob("*.whl")):
        with zipfile.ZipFile(w) as z:
            for m in z.infolist():
                if not str((site / m.filename).resolve()).startswith(base):
                    raise SystemExit(f"轮子里有越界路径：{w.name} {m.filename}")
            z.extractall(site)


def docker_cp(image: str, dst: Path, *src: str) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    subprocess.run(["docker", "run", "--rm", "--network", "none", "--user", f"{os.getuid()}:{os.getgid()}",
                    "-v", f"{dst}:/out", "--entrypoint", "cp", image, "-r", *src, "/out/"], check=True)


def main() -> int:
    root = Path(sys.argv[1]).expanduser().resolve()
    wheels = root / "wheels"
    subprocess.run([sys.executable, "-m", "pip", "download", "--quiet", "--only-binary=:all:",
                    "--platform", "manylinux_2_28_x86_64", "--platform", "manylinux_2_17_x86_64",
                    "--platform", "manylinux2014_x86_64", "--python-version", "3.12", "--implementation", "cp",
                    "-d", str(wheels), *PKGS], check=True)
    unpack(wheels, root / "site")
    docker_cp(KBV_IMAGE, root / "opt", "/opt/libredwg")
    docker_cp(AGENT_IMAGE, root / "fonts", "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    subprocess.run([sys.executable, str(HERE / "make_fixtures.py"), str(root / "fixtures")], check=True)
    print("备料完成：", root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
