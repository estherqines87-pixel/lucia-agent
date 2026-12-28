"""桌面端 Windows ARM64 版行为锁（NVIDIA RTX Spark 等 Windows on Arm 原生跑）。

- 独立安装包 `LuciaAI-Setup-<ver>-arm64.exe`（`npm run dist:win:arm64`·产物在 release/win-arm64/），
  x64 安装包、Mac 包的名字/打包配置/更新行为一字不变。
- 更新源仍是同一个 latest.yml：x64 条目排第一、arm64 条目追加在后，顶层 path/sha512 仍指 x64。
  依据 electron-updater 6.8.9 providers/Provider.js findFile：先找文件名带 process.arch 的那条，
  找不到取第一条——x64 文件名不带「x64」，x64 客户端靠的就是「第一条」。
- 缺 arm64 产物：照旧只发 x64（latest.yml 与以往逐字节一致）+ 打印提示；arm64 客户端在 main.cjs
  里确认清单有 arm64 安装包才下载，绝不回落去装 x64 包。
- 签名通道（signed_base / 公开路径 403 / sha512）对 arm64 文件照样生效，update_feed 无需改。
- 清单带 Ed25519 签名（末尾 x-lucia-signed-at / x-lucia-sig 两行 + 旁路 .sig）：本文件比「逐字节」时先把这两行剥掉（见
  _desktop_release_sandbox.strip_lucia_lines）——x64/arm64 条目与顶层 path/sha512 的形状不受签名影响。
"""
from __future__ import annotations

import base64
import hashlib
import json
import pathlib
import re
import shutil
import subprocess

import pytest

_REPO = pathlib.Path(__file__).resolve().parents[3]
_FRONT = _REPO / "frontend"
_EU = _FRONT / "node_modules" / "electron-updater" / "out" / "providers" / "Provider.js"

VER = "9.9.9"
X64 = f"LuciaAI-Setup-{VER}.exe"
ARM = f"LuciaAI-Setup-{VER}-arm64.exe"
MAC_ARM = f"LuciaAI-{VER}-arm64-mac.zip"
MAC_X64 = f"LuciaAI-{VER}-x64-mac.zip"

def _sha512_b64(data: bytes) -> str:
    return base64.b64encode(hashlib.sha512(data).digest()).decode()


def _legacy_latest_mac_yml(arm_sha: str, x64_sha: str) -> str:
    return (f"version: {VER}\nfiles:\n  - url: {MAC_ARM}\n    sha512: {arm_sha}\n"
            f"  - url: {MAC_X64}\n    sha512: {x64_sha}\n"
            f"path: {MAC_ARM}\nsha512: {arm_sha}\nreleaseDate: '<DATE>'\n")


_BASE = {X64: b"x64-installer-bytes" * 50, MAC_ARM: b"mac-arm", MAC_X64: b"mac-x64"}
_ARM_BYTES = b"arm64-installer-bytes" * 70


# ---------- 发版链：release.sh --publish-desktop ----------

# ---------- 更新链：electron-updater 真源码挑包（有 node_modules 才跑） ----------

def _eu_pick(yml_text: str, arch: str) -> str:
    js = r"""
const [providerPath, ymlText, arch] = process.argv.slice(1);
Object.defineProperty(process, "arch", { value: arch });
const P = require(providerPath);
const { URL } = require("url");
const info = P.parseUpdateInfo(ymlText, "latest.yml", "https://x/latest.yml");
const base = new URL("https://app.example.com/updates/d/1792563031.0123456789abcdef0123456789abcdef01234567/");
const f = P.findFile(P.resolveFiles(info, base), "exe");
process.stdout.write(JSON.stringify({ name: f.url.pathname.split("/").pop(), sha512: f.info.sha512 }));
"""
    out = subprocess.run(["node", "-e", js, str(_EU), yml_text, arch],
                         capture_output=True, text=True, timeout=30, check=True).stdout
    return json.loads(out)


_need_eu = pytest.mark.skipif(not (_EU.exists() and shutil.which("node")),
                              reason="无 frontend/node_modules/electron-updater（worktree/CI 未装前端依赖）")


# ---------- 打包配置：x64/Mac 不变 + arm64 独立包 ----------

def _pkg() -> dict:
    return json.loads((_FRONT / "package.json").read_text())


def test_x64_and_mac_build_config_unchanged() -> None:
    """x64 与 Mac 打包配置不变。"""
    pkg = _pkg()
    b = pkg["build"]
    assert b["appId"] == "org.lucia.community", "appId=升级身份·不动"
    assert b["artifactName"] == "LuciaAI-Setup-${version}.${ext}"
    assert b["win"] == {"target": ["nsis"]}, "x64 仍是单架构 nsis（不做 x64+arm64 合一包）"
    assert b["nsis"] == {"oneClick": False, "allowToChangeInstallationDirectory": True, "perMachine": False}
    assert b["directories"] == {"output": "release"}
    assert b["mac"]["artifactName"] == "LuciaAI-${version}-${arch}-mac.${ext}"
    assert b["mac"]["target"] == [{"target": "zip", "arch": ["arm64", "x64"]},
                                  {"target": "dmg", "arch": ["arm64"]}]
    s = pkg["scripts"]
    assert s["dist:win"] == ("vite build && electron scripts/smoke_renderer.cjs && "
                             "electron-builder --win --publish never")
    assert s["dist:mac"] == ("vite build && (electron-builder --mac --publish never || true) && "
                             "python3 ../scripts/sign_mac_desktop.py")
    assert "extraMetadata" not in json.dumps(pkg), "改打包后 app.name=userData 搬家"


def test_arm64_script_separate_installer_and_guard_only_in_arm64() -> None:
    """arm64 打包脚本：独立包、独立输出目录、防误装闸只进 arm64 包。"""
    s = _pkg()["scripts"]["dist:win:arm64"]
    assert s.startswith("vite build && electron scripts/smoke_renderer.cjs && electron-builder --win --arm64 ")
    assert "--publish never" in s
    assert "'-c.nsis.artifactName=LuciaAI-Setup-${version}-arm64.${ext}'" in s, "与 x64 同名会互相覆盖"
    assert "-c.directories.output=release/win-arm64" in s, "不覆盖 x64 的 release/latest.yml 等产物"
    assert "-c.nsis.include=nsis/arm64-guard.nsh" in s
    guard = (_FRONT / "nsis" / "arm64-guard.nsh").read_text()
    assert "!macro customInit" in guard and "${IfNot} ${IsNativeARM64}" in guard and "Quit" in guard
    assert "/SD IDOK" in guard, "静默安装时也不能卡在弹窗上"
    # 放进 build/installer.nsh = electron-builder 默认 include → x64 包也会带上
    assert not (_FRONT / "build" / "installer.nsh").exists()
    assert "include" not in _pkg()["build"]["nsis"]
    # nsis/ 不在打包 files 里（不进 app.asar）
    assert not any(f.startswith("nsis") for f in _pkg()["build"]["files"])


def test_main_cjs_arm64_only_takes_arm64_installer() -> None:
    """main.cjs：arm64 只认 arm64 安装包；x64 与 Mac 分支不变。"""
    mc = (_FRONT / "electron" / "main.cjs").read_text()
    assert 'const WIN_ARM64 = process.platform === "win32" && process.arch === "arm64";' in mc
    # autoDownload 一律关：update-available 里先与验过签的清单对照、arm64 再确认有 arm64 包，才 downloadUpdate
    assert "autoUpdater.autoDownload = false;" in mc
    assert "autoUpdater.autoInstallOnAppQuit = true;" in mc
    assert "if (WIN_ARM64 && r && r.updateInfo && !hasArm64Installer(r.updateInfo))" in mc
    ua = mc.split('autoUpdater.on("update-available"', 1)[1].split("\n});", 1)[0]
    assert "if (WIN_ARM64 && !hasArm64Installer(i)) { sendUpd({ status: \"none\"" in ua, "arm64 没包=不下载、当作已是最新"
    assert ua.count("downloadUpdate") == 1
    assert ua.index("infoMatches(i, _verified)") < ua.index("hasArm64Installer(i)") < ua.index("downloadUpdate") < ua.index('status: "available"')
    # Mac 手动通道不动
    assert "const MAC_MANUAL_UPDATE = true;" in mc
    assert 'const file = files.find((f) => f.includes(arch))' in mc


@pytest.mark.skipif(not shutil.which("node"), reason="需要 node")
def test_main_cjs_has_arm64_installer_behaviour() -> None:
    """main.cjs hasArm64Installer 的真实行为（node 跑抽出的函数）。"""
    mc = (_FRONT / "electron" / "main.cjs").read_text()
    fn = re.search(r"function hasArm64Installer\(info\) \{.*?\n\}", mc, re.S).group(0)
    js = fn + r"""
const cases = [
  [{ files: [{ url: "LuciaAI-Setup-1.3.72.exe" }, { url: "LuciaAI-Setup-1.3.72-arm64.exe" }] }, true],
  [{ files: [{ url: "LuciaAI-Setup-1.3.72.exe" }] }, false],
  [{ files: [{ url: "LuciaAI-1.3.72-arm64-mac.zip" }] }, false],
  [{ files: [{ url: "LuciaAI-Setup-1.3.72-arm64.exe.blockmap" }] }, false],
  [{}, false], [null, false], [{ files: "x" }, false], [{ files: [null, { url: 3 }] }, false],
];
process.stdout.write(JSON.stringify(cases.map(([i, want]) => hasArm64Installer(i) === want)));
"""
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout
    assert json.loads(out) == [True] * 8


# ---------- 签名通道：arm64 文件照样只走通行证 ----------

@pytest.mark.parametrize("name", [ARM, ARM + ".blockmap"])
def test_arm64_files_are_desktop_assets(name):
    """arm64 安装包与 blockmap 归桌面更新闸管。"""
    from poc_pharma.shared import update_feed
    assert update_feed.is_desktop_asset(name)


def test_signed_channel_serves_arm64_and_bare_path_403(tmp_path, monkeypatch):
    """签名通道发 arm64 包（sha512 与清单一致），公开路径裸访问 403。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import poc_pharma.main as m
    from poc_pharma.main import _GatedUpdates
    from poc_pharma.shared import update_feed

    monkeypatch.setenv("UPDATES_FEED_SECRET", "test-feed-secret-arm64")
    monkeypatch.setenv("FF_UPDATES_GATE", "1")
    (tmp_path / ARM).write_bytes(_ARM_BYTES)
    (tmp_path / (ARM + ".blockmap")).write_bytes(b"bm")
    monkeypatch.setattr(m, "_updates_dir", str(tmp_path))
    c = TestClient(m.app)
    tok = update_feed.make_token(3600)
    r = c.get(f"/updates/d/{tok}/{ARM}")
    assert r.status_code == 200 and _sha512_b64(r.content) == _sha512_b64(_ARM_BYTES)
    assert c.head(f"/updates/d/{tok}/{ARM}").status_code == 200
    assert c.get(f"/updates/d/{tok}/{ARM}.blockmap").status_code == 200
    assert c.get(f"/updates/d/bad.token/{ARM}").status_code == 403
    pub = FastAPI()
    pub.mount("/updates", _GatedUpdates(directory=str(tmp_path)), name="updates")
    assert TestClient(pub).get(f"/updates/{ARM}").status_code == 403, "公开路径裸访问必须 403"
