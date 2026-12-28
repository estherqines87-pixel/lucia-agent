# Lucia AI 中控 · 桌面应用（Electron）

把现有 React 界面(`frontend/src`)套进桌面壳，与网页端**同一套代码**。私有化交付的一环：
界面打包进应用本地秒开，数据连**各客户自己的私有实例**（首启填地址，运行时可配）。

## 开发调试
```bash
cd frontend
npm install                 # 含 electron / electron-builder
npm run dev                 # 终端 A：起 Vite(localhost:5173)
npm run electron:dev        # 终端 B：起 Electron 窗口(自动 loadURL 到 5173)
```

## 打包安装包
```bash
npm run dist:dir            # 当前平台 unpacked（最快·只验证能跑）
npm run dist:win            # Windows 安装包 .exe(nsis)  → release/
npm run dist:win:arm64      # Windows on Arm 安装包（RTX Spark 等）→ release/win-arm64/LuciaAI-Setup-<版本>-arm64.exe
npm run dist:mac            # macOS .dmg                 → release/
```
- **Windows 包**：在 Windows 上打最稳；在 Linux/WSL 上打需 `wine`。
- **Mac 包**：⚠️ **必须在 Mac 机或 CI(GitHub Actions macOS runner)上打** + Apple 证书签名公证（苹果硬规定，别处出不了）。
- 产物在 `frontend/release/`（已 gitignore，不进仓库）。
- 回滚：构建前自动把上一版镜像无关；坏版本删 `release/` 重打即可。

## 服务器地址（私有化关键）
- 桌面端**首次打开**会让用户填**自己公司的服务器地址**（如 `https://app.客户域名.com`），存本地（`localStorage qk_api_base`），之后全程连它。
- 账户菜单 →「服务器设置」可随时改地址。
- 给某个客户**预置**地址：打包前在该客户的构建里设 `.env.production` 的 `VITE_API_BASE`，首启就免填（仍可改）。
- 网页端不受影响：没填地址时回落 `VITE_API_BASE`。

## 桌面特性
系统托盘常驻（关窗=收托盘）· 消息通知（界面调 `window.qkDesktop.notify(title, body)`）·
开机自启（仅打包后）· 全局快捷键 `Ctrl/Cmd+Shift+Q` 唤起/收起 · 单实例 · 外链走系统浏览器。

## 品牌图标（待定稿 logo 后）
1. 出一张 **512×512（或 1024）的 PNG**（透明背景最佳），放 `frontend/electron/icon.png`。
2. 在 `package.json` 的 `build` 里加 `"icon": "electron/icon.png"`（electron-builder 会自动生成 Windows `.ico` / Mac `.icns` / 各尺寸）。
3. 重打包即带新图标。

## 安全说明
`webSecurity: false`（见 `main.cjs`）：桌面端加载本地打包的**可信界面代码**，需直连客户自有后端（跨域），
关 CORS 拦截。因内容非远程任意网页、皆本地可信，风险可控；这是 Electron 桌面应用连私有后端的常见做法。
