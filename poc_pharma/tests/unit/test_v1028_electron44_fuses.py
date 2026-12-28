"""桌面端（Electron）供应链 / 权限 / RPA 域名门控锁（S 路审计 S-B-10 / 21 / 03 / 08 / 13 / 14）。

· S-B-10：Electron 42 线 停止维护 → 升到 44 线（支持到 2027-03）；electron-builder 26.18 不动。
· S-B-21：fuses 不再出厂默认——RunAsNode / NODE_OPTIONS / --inspect 关，asar 完整性校验 + 只从 asar 加载开，
  cookie 加密开；grantFileProtocolExtraPrivileges 仍开（界面还在 file:// 下加载，换 app:// 协议后再关）。
· S-B-08：asar 瘦身——dependencies 只剩主进程运行时包 electron-updater，界面依赖全在 devDependencies，.map 不进包。
· S-B-03：js-yaml ≥ 4.3.2、three-stdlib 下的 fflate ≥ 0.6.11（overrides），`npm audit --omit=dev` 归零。
· S-B-13：权限守门——主窗口只给麦克风 / 通知 / 剪贴板写 / 全屏；飞书 / Lark 后台窗口一律拒。
· S-B-14：RPA 引擎只在 open.feishu.cn / open.larksuite.com 上注入；桥的 IPC 只认后台域名上的页面；子窗口一律外开。
· 开源清单：界面依赖挪到 devDependencies 后 license_gate 改为「运行时依赖 ∪ 源码 import 的锁文件闭包」，
  清单里 React / three / 字体不丢，Electron / Chromium 版本与锁一致。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
FE = ROOT / "frontend"
PKG = json.loads((FE / "package.json").read_text(encoding="utf-8"))
LOCK = json.loads((FE / "package-lock.json").read_text(encoding="utf-8"))
MAIN = (FE / "electron" / "main.cjs").read_text(encoding="utf-8")
CODE = "\n".join(ln for ln in MAIN.splitlines() if not ln.lstrip().startswith("//"))


def _ver(s: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", s)[:3])


# ═══════════════ S-B-10 Electron 44 ═══════════════
def test_Electron升到44线_锁同步_builder不动() -> None:
    spec = PKG["devDependencies"]["electron"]
    assert spec.startswith("^44."), spec
    v = LOCK["packages"]["node_modules/electron"]["version"]
    assert v.startswith("44.") and _ver(v) >= (44, 10, 0), v
    assert LOCK["packages"][""]["devDependencies"]["electron"] == spec
    assert PKG["devDependencies"]["electron-builder"] == "^26.18.0"
    assert LOCK["packages"]["node_modules/electron-builder"]["version"] == "26.18.0"
    assert "electron" not in PKG["dependencies"]


def test_Electron44破坏性变更_代码不踩() -> None:
    # 44 删了登录项的 openAsHidden、渲染进程的 clipboard 模块、Windows ia32；43 把对话框默认目录改成下载目录（无需改）
    assert "openAsHidden:" not in CODE, "Electron 44 已删 openAsHidden（登录项选项不能再传）"
    for f in ("preload.cjs", "feishu_preload.cjs"):
        src = re.sub(r"//.*", "", (FE / "electron" / f).read_text(encoding="utf-8"))
        assert 'require("electron")' in src
        assert "clipboard" not in src, f"{f}: 渲染侧 clipboard 模块 44 已删"
    assert "ia32" not in json.dumps(PKG["build"]["win"])
    assert "--arm64" in PKG["scripts"]["dist:win:arm64"]
    smoke = (FE / "scripts" / "smoke_renderer.cjs").read_text(encoding="utf-8")
    assert 'typeof e.message === "string"' in smoke, "console-message 位置参数 44 起废弃·两种形状都要认"


# ═══════════════ S-B-21 fuses ═══════════════
def test_fuses_配置_不再出厂默认() -> None:
    f = PKG["build"]["electronFuses"]
    assert f == {
        "runAsNode": False,
        "enableCookieEncryption": True,
        "enableNodeOptionsEnvironmentVariable": False,
        "enableNodeCliInspectArguments": False,
        "enableEmbeddedAsarIntegrityValidation": True,
        "onlyLoadAppFromAsar": True,
        "grantFileProtocolExtraPrivileges": True,
    }
    assert "asarUnpack" not in PKG["build"], "onlyLoadAppFromAsar 下不能再 asarUnpack"
    assert PKG["build"].get("asar", True) is not False
    assert "resetAdHocDarwinSignature" not in f, "Linux 构建线没有 codesign；mac 由 sign_mac_desktop.py 递归重签"
    # 主进程不靠 ELECTRON_RUN_AS_NODE / fork 跑子进程（runAsNode 关了会断）
    assert "child_process" not in CODE and "ELECTRON_RUN_AS_NODE" not in CODE


# ═══════════════ S-B-08 asar 瘦身 ═══════════════
def test_dependencies只剩主进程运行时包_map不进包() -> None:
    assert list(PKG["dependencies"]) == ["electron-updater"]
    assert LOCK["packages"][""]["dependencies"] == {"electron-updater": PKG["dependencies"]["electron-updater"]}
    files = PKG["build"]["files"]
    assert "!**/*.map" in files and "dist/**/*" in files and "electron/**/*" in files and "package.json" in files
    # 锁里「非 dev」的包 = 会进 asar 的包，只能是 electron-updater 链
    prod = {p.rsplit("node_modules/", 1)[1] for p, m in LOCK["packages"].items()
            if p and not m.get("dev") and not m.get("link")}
    assert "electron-updater" in prod and "js-yaml" in prod
    assert not (prod & {"react", "react-dom", "three", "electron", "vite", "@react-three/drei", "framer-motion"}), prod
    assert len(prod) <= 20, prod


# ═══════════════ S-B-03 npm audit --omit=dev 归零 ═══════════════
def test_js_yaml与fflate已到修复版() -> None:
    assert _ver(LOCK["packages"]["node_modules/js-yaml"]["version"]) >= (4, 3, 2)
    assert "js-yaml" not in PKG["dependencies"] and "js-yaml" not in PKG["devDependencies"], "只升锁，不加直接依赖"
    assert PKG["overrides"] == {"three-stdlib": {"fflate": "^0.6.11"}}
    for p, m in LOCK["packages"].items():
        if p.endswith("node_modules/fflate"):
            v = _ver(m["version"])
            assert v >= (0, 6, 11), (p, m["version"])
            assert m.get("dev") is True, f"{p} 不该进生产依赖"


# ═══════════════ S-B-13 权限守门 ═══════════════
def test_权限守门_主窗口只给四样_后台窗口一律拒() -> None:
    assert "net, session } = require(\"electron\")" in MAIN
    seg = CODE[CODE.index("function installPermissionGuards()"):CODE.index("function createWindow()")]
    assert "session.defaultSession" in seg and 'session.fromPartition("persist:feishu")' in seg
    assert seg.count("setPermissionRequestHandler") == 2 and seg.count("setPermissionCheckHandler") == 2
    assert "callback(false)" in seg, "后台窗口：权限请求一律拒"
    assert '"clipboard-sanitized-write" && _consoleHost(origin)' in seg, "后台窗口只留后台域名自己的剪贴板写"
    assert '_UI_PERMS = new Set(["notifications", "clipboard-sanitized-write", "fullscreen"])' in CODE
    assert 'many.every((t) => t === "audio")' in CODE, "媒体只放麦克风"
    wr = CODE.index("app.whenReady().then(() => {")
    assert CODE.index("installPermissionGuards();", wr) < CODE.index("createWindow();", wr), "先装守门再开窗"
    assert CODE.count("sandbox: true") == 2, "两扇窗都写明 sandbox"
    assert 'partition: "persist:feishu"' in CODE


@pytest.mark.skipif(not shutil.which("node"), reason="需要 node")
def test_权限与后台域名判定_真实行为() -> None:
    seg = MAIN[MAIN.index("const _CONSOLE_HOST"):MAIN.index("function installPermissionGuards()")]
    js = ('const WC = { getURL: () => "file:///C:/app/dist/index.html" };\n'
          "let win = { isDestroyed: () => false, webContents: WC };\n" + seg + r"""
const F = "file:///C:/app/dist/index.html";
const cases = [
  [_consoleHost("https://open.feishu.cn/app/cli_x/auth"), true],
  [_consoleHost("https://open.larksuite.com/app"), true],
  [_consoleHost("https://passport.feishu.cn/login"), false],
  [_consoleHost("https://open.feishu.cn.evil.com/"), false],
  [_consoleHost("http://open.feishu.cn/app"), false],
  [_consoleHost("https://evil.com/?u=open.feishu.cn"), false],
  [_consoleHost(""), false], [_consoleHost("about:blank"), false], [_consoleHost(null), false],
  [_uiPermissionOk(WC, "media", { mediaTypes: ["audio"], requestingUrl: F }, F), true],
  [_uiPermissionOk(WC, "media", { mediaTypes: ["video"] }, F), false],
  [_uiPermissionOk(WC, "media", { mediaTypes: ["audio", "video"] }, F), false],
  [_uiPermissionOk(WC, "media", { mediaTypes: [] }, F), false],
  [_uiPermissionOk(WC, "media", { mediaType: "audio" }, F), true],
  [_uiPermissionOk(WC, "media", { mediaType: "video" }, F), false],
  [_uiPermissionOk(WC, "notifications", {}, F), true],
  [_uiPermissionOk(WC, "clipboard-sanitized-write", {}, F), true],
  [_uiPermissionOk(WC, "fullscreen", {}, F), true],
  [_uiPermissionOk(WC, "clipboard-read", {}, F), false],
  [_uiPermissionOk(WC, "geolocation", {}, F), false],
  [_uiPermissionOk(WC, "display-capture", {}, F), false],
  [_uiPermissionOk(WC, "openExternal", {}, F), false],
  [_uiPermissionOk(WC, "notifications", {}, "https://open.feishu.cn/"), false],
  [_uiPermissionOk({ getURL: () => F }, "notifications", {}, F), false],
  [_uiPermissionOk(null, "notifications", {}, F), false],
  [_uiPermissionOk(WC, "notifications", {}, "http://localhost:5173/"), true],
];
process.stdout.write(JSON.stringify(cases.map(([got, want]) => got === want)));
""")
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout
    res = json.loads(out)
    assert all(res), [i for i, ok in enumerate(res) if not ok]


# ═══════════════ S-B-14 RPA 域名门控 ═══════════════
def test_RPA只在后台域名注入_桥只认后台页面_子窗口外开() -> None:
    assert "const _CONSOLE_HOST = /^open\\.(feishu\\.cn|larksuite\\.com)$/;" in CODE
    inj = CODE[CODE.index("const injectAll = () => {"):CODE.index("if (feishuWin && !feishuWin.isDestroyed()) {")]
    assert inj.index("_consoleHost(feishuWin.webContents.getURL())") < inj.index("executeJavaScript"), "先验域名再注入"
    wo = CODE[CODE.index("feishuWin.webContents.setWindowOpenHandler(({ url }) => {"):][:300]
    assert 'return { action: "deny" }' in wo and "shell.openExternal(url)" in wo and "/^https:\\/\\//.test(url)" in wo
    assert "const _fromFeishuConsole = (e) => {" in CODE and "e.sender !== feishuWin.webContents" in CODE
    assert "_consoleHost((e.senderFrame && e.senderFrame.url) || e.sender.getURL())" in CODE
    for ch in ("qk-feishu-real-paste", "qk-feishu-real-click", "qk-feishu-real-type", "qk-feishu-judge"):
        m = re.search(r'ipcMain\.handle\("' + ch + r'", async \(e, [^)]*\) => \{\n\s*try \{\n\s*'
                      r'if \(!_fromFeishuConsole\(e\)\) return \{ ok: false, error: "not_console" \};', CODE)
        assert m, f"{ch} 必须先核对是后台域名上的页面发来的"
    assert 'ipcMain.on("qk-feishu-rpa-log", (e, payload) => {\n  try { if (_fromFeishuConsole(e) && win' in CODE, \
        "进度 / 凭证（creds）只收后台域名上的引擎"
    assert 'ipcMain.on("qk-feishu-console", (e, cfg) => {\n  try {\n    if (!_fromMainUi(e)) return;' in CODE
    assert 'ipcMain.on("qk-feishu-judge-res", (e, d) => {\n  try {\n    if (!_fromMainUi(e)) return;' in CODE
    eng = CODE[CODE.index('ipcMain.handle("qk-feishu-inject-engine"'):][:400]
    assert "_fromMainUi(e)" in eng and "_consoleHost(feishuWin.webContents.getURL())" in eng
    # 主窗口原有的开窗 / 导航守卫不动；后台开窗地址仍按后端下发的 console_url
    assert "win.webContents.setWindowOpenHandler" in CODE and 'win.webContents.on("will-navigate"' in CODE
    assert '"https://open.larksuite.com/app" : "https://open.feishu.cn/app"' in CODE
    # 桥的暴露面没有变多（feishu_preload 仍只有这几个具名口子）
    fp = (FE / "electron" / "feishu_preload.cjs").read_text(encoding="utf-8")
    assert sorted(re.findall(r'expose\("(__QK_[A-Z_]+)"', fp)) == sorted(
        ["__QK_REAL_PASTE", "__QK_REAL_TYPE", "__QK_REAL_CLICK", "__QK_SET_FILE", "__QK_JUDGE", "__QK_RPA_EMIT", "__QK_BRIDGE"])
