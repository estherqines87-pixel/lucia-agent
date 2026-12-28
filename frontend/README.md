# Lucia 前台 · Frontend

React + TypeScript + Vite；`electron/` 是桌面应用的外壳。React + TypeScript + Vite, with an Electron shell in `electron/`.

```bash
npm ci --legacy-peer-deps
echo 'VITE_API_BASE=http://localhost:8000' > .env.local   # 不写 = 只看演示数据 / omit for demo data only
npm run dev            # http://localhost:5173
npx tsc --noEmit -p tsconfig.app.json
npm run build          # 网页 / web
npm run build:demo     # 不连后端的演示版 / demo without a backend
npm run dist:win       # Windows 安装包 / installer
npm run dist:mac       # Mac
```

- 接口类型由后端生成：在仓库根目录运行 `python scripts/export_openapi.py frontend/openapi.json`，再 `npm run gen:api-types`。
  API types are generated from the backend with the two commands above.
- 桌面版默认不检查更新。自己发版：在 `electron/main.cjs` 填更新目录地址，在 `electron/manifest_sig.cjs` 换成自己的公钥。
  The desktop app does not check for updates by default. To publish your own, set the update address and your public key in those two files.
- 发布改过的版本前请先看 [商标说明](../TRADEMARKS.md)。Read the [trademark policy](../TRADEMARKS.md) before releasing a modified version.
