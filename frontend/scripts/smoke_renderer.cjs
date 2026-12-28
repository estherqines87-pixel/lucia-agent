// ============================================================
// 渲染冒烟：用真 Chromium(Electron) 加载打包产物，抓「模块级崩溃/白屏黑屏」这类 vite build 查不出来的启动期灾难。判定：
// #root 里渲染出了子节点 = 页面活着；出现 Uncaught/React 崩溃 = FAIL。用法：cd frontend && npm run build && npx
// electron scripts/smoke_renderer.cjs（无头环境用 xvfb-run npx electron ...）
// ============================================================
const { app, BrowserWindow } = require("electron");
const path = require("path");

app.disableHardwareAcceleration();
// 无 GPU 环境用 SwiftShader 软渲染跑 WebGL；仍失败则该报错按环境噪音白名单（root 有内容=应用活着）
app.commandLine.appendSwitch("enable-unsafe-swiftshader");
const fatal = [];
const all = [];

app.whenReady().then(async () => {
  const win = new BrowserWindow({ show: false, width: 1280, height: 840 });
  // Electron 44 起 console-message 的位置参数已标记废弃（以后只给事件对象 e.message）：两种形状都认；
  // 用 rest 参数让监听器声明长度为 1，Electron 就不再打废弃警告。
  win.webContents.on("console-message", (e, ...legacy) => {
    const message = String((e && typeof e.message === "string") ? e.message : (legacy[1] || ""));
    all.push(message);
    // 只有未捕获异常/React 崩溃才算致命；网络类报错（无后端演示态）不拦发版
    if (/Error creating WebGL context/i.test(message)) return;  // 无GPU冒烟环境的已知噪音
    if (/Uncaught|Minified React error|is not a function|is not defined|Invalid hook call/i.test(message)) {
      fatal.push(message);
    }
  });
  win.webContents.on("did-fail-load", (_e, code, desc) => fatal.push(`did-fail-load ${code} ${desc}`));
  win.webContents.on("render-process-gone", (_e, d) => fatal.push(`renderer-gone ${d.reason}`));

  try {
    await win.loadFile(path.join(__dirname, "..", "dist", "index.html"));
  } catch (e) {
    fatal.push(`loadFile: ${e}`);
  }
  await new Promise((r) => setTimeout(r, 7000)); // 给 React/three.js 挂载时间

  let rootChildren = 0;
  try {
    rootChildren = await win.webContents.executeJavaScript(
      "document.getElementById('root') && document.getElementById('root').children.length || 0");
  } catch (e) {
    fatal.push(`executeJavaScript: ${e}`);
  }
  console.log(`[smoke] root children: ${rootChildren}`);
  if (fatal.length) console.log("[smoke] fatal:", JSON.stringify(fatal.slice(0, 5), null, 1));
  if (all.length && !fatal.length) console.log(`[smoke] 非致命 console 共 ${all.length} 条（网络类可忽略）`);

  if (rootChildren > 0 && fatal.length === 0) {
    console.log("[smoke] ✅ PASS（页面真渲染出来了，无未捕获异常）");
    app.exit(0);
  } else {
    console.log("[smoke] ❌ FAIL（黑屏/启动崩溃——禁止发版）");
    app.exit(1);
  }
});
