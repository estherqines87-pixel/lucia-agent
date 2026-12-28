#!/usr/bin/env python3
"""Linux 上给 mac 桌面应用补本机签名并重打 zip（Mac 应用「已损坏」根治）。

背景：Apple 芯片 macOS 强制要求应用有有效签名——Linux 构建线出的 .app 没有签名，
客户双击直接弹「已损坏，无法打开」（不是真坏，是 Gatekeeper 拒载）。本脚本用
rcodesign（纯 Rust 的 Apple 签名工具，Linux 可跑）就地 ad-hoc 补签，再按 mac 规范
重打 zip。签完客户首次「右键→打开」一次即可，不再需要终端命令。

两个修复点（对照旧发货包的病灶）：
1. 签名：rcodesign 递归签所有嵌套 bundle + 主程序（旧包 _CodeSignature=0）。
2. 符号链接：zip 必须保留 .app 里的 symlink（旧包被压平成拷贝，体积翻倍且不规范）。

用法：python3 scripts/sign_mac_desktop.py <app目录> <输出zip>
  例：python3 scripts/sign_mac_desktop.py \
        frontend/release/mac-arm64/Lucia.app \
        frontend/release/LuciaAI-1.3.32-arm64-mac.zip

依赖：~/.local/bin/rcodesign 或 PATH 里的 rcodesign（缺了就硬失败——绝不静默出未签名包）。安装：
      github.com/indygreg/apple-platform-rs releases 下载apple-codesign-*-x86_64-unknown-linux-musl.tar.gz 解出
      rcodesign 放 ~/.local/bin。

彻底零弹窗（连右键都免）要 Apple Developer ID + 公证，等开发者账号办好后
在本脚本 sign 命令上加证书参数即可，管线不用动。
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path


def find_rcodesign() -> str:
    cand = shutil.which("rcodesign") or os.path.expanduser("~/.local/bin/rcodesign")
    if not (cand and os.path.isfile(cand) and os.access(cand, os.X_OK)):
        # macOS 上（GH Actions macos runner / Mac mini）：rcodesign 是 Linux 补签工具，
        # 这里本就该用系统原生 codesign（electron-builder 已在打包阶段 ad-hoc 签过）——
        # 缺 rcodesign 不是错误，直接跳过补签，让 zip 用 electron-builder 的原生产物。
        if sys.platform == "darwin":
            print("ℹ️ macOS 环境无 rcodesign：跳过 Linux 补签（原生 codesign 已在打包阶段处理）")
            sys.exit(0)
        sys.exit(
            "❌ 找不到 rcodesign——拒绝出未签名的 mac 包（客户装上就是「已损坏」）。\n"
            "   安装：从 github.com/indygreg/apple-platform-rs releases 下载 "
            "apple-codesign-*-x86_64-unknown-linux-musl.tar.gz，解出 rcodesign 放 ~/.local/bin/"
        )
    return cand


def sign(app: Path) -> None:
    rc = find_rcodesign()
    print(f"+ ad-hoc 签名 {app.name}（递归所有嵌套 bundle）…")
    subprocess.run([rc, "sign", str(app)], check=True, capture_output=True)
    seal = app / "Contents" / "_CodeSignature" / "CodeResources"
    if not seal.is_file():
        sys.exit("❌ 签完没有 CodeResources——签名未生效，拒绝出包")
    print("  ✓ 签名封条已生成")


def zip_app(app: Path, out: Path) -> None:
    """按 mac 规范打 zip：保留符号链接与可执行位（Python 自带 zipfile 不会，手动编）。"""
    print(f"+ 打包 {out.name}（保留 symlink/权限）…")
    n_link = n_file = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(app.rglob("*")):
            rel = f"{app.name}/{p.relative_to(app)}"
            if p.is_symlink():
                zi = zipfile.ZipInfo(rel)
                zi.create_system = 3  # unix：external_attr 高 16 位才被 mac 解读
                zi.external_attr = (stat.S_IFLNK | 0o755) << 16
                z.writestr(zi, os.readlink(p))
                n_link += 1
            elif p.is_dir():
                zi = zipfile.ZipInfo(rel.rstrip("/") + "/")
                zi.create_system = 3
                zi.external_attr = (stat.S_IFDIR | 0o755) << 16
                z.writestr(zi, b"")
            elif p.is_file():
                zi = zipfile.ZipInfo.from_file(p, rel)
                zi.create_system = 3
                zi.compress_type = zipfile.ZIP_DEFLATED
                with open(p, "rb") as f:
                    z.writestr(zi, f.read())
                n_file += 1
    print(f"  ✓ {n_file} 文件 + {n_link} 符号链接 → {out}（{out.stat().st_size/1e6:.0f} MB）")


def verify_zip(out: Path) -> None:
    """出厂自验：包里必须有签名封条 + 符号链接没被压平。"""
    with zipfile.ZipFile(out) as z:
        names = z.namelist()
        assert any("_CodeSignature/CodeResources" in n for n in names), "zip 缺签名封条"
        links = sum(
            1 for i in z.infolist()
            if (i.external_attr >> 16) & 0o170000 == stat.S_IFLNK
        )
        assert links > 0, "zip 符号链接被压平（mac 解包后应用结构会不规范）"
    print(f"  ✓ 自验通过（含签名封条 + {links} 个符号链接）")


def auto() -> None:
    """无参自动模式（package.json dist:mac 尾部调用）：签 release 下现有架构并重打 zip。"""
    root = Path(__file__).resolve().parent.parent
    import json
    ver = json.loads((root / "frontend" / "package.json").read_text())["version"]
    done = 0
    for sub, arch in (("mac-arm64", "arm64"), ("mac", "x64")):
        d = root / "frontend" / "release" / sub
        apps = list(d.glob("*.app")) if d.is_dir() else []
        if not apps:
            continue
        out = root / "frontend" / "release" / f"LuciaAI-{ver}-{arch}-mac.zip"
        sign(apps[0])
        zip_app(apps[0], out)
        verify_zip(out)
        # electron-builder 出的旧 blockmap 对应未签名 zip，哈希已对不上——清掉防差量更新误用
        (out.parent / (out.name + ".blockmap")).unlink(missing_ok=True)
        done += 1
    if not done:
        sys.exit("❌ frontend/release/ 下没找到 mac .app——先跑 electron-builder --mac")


def main() -> None:
    if len(sys.argv) == 1:
        auto()
        return
    if len(sys.argv) != 3:
        sys.exit(f"用法: {sys.argv[0]} [<app目录> <输出zip>]（无参=自动签 release 下全部架构）")
    app, out = Path(sys.argv[1]), Path(sys.argv[2])
    if not (app / "Contents" / "Info.plist").is_file():
        sys.exit(f"❌ 不是 .app 目录: {app}")
    sign(app)
    zip_app(app, out)
    verify_zip(out)


if __name__ == "__main__":
    main()
