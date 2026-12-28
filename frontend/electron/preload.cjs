// 预加载：用 contextBridge 只暴露一小撮安全能力给渲染进程（界面）。
// 界面据 window.qkDesktop 是否存在判断「跑在桌面应用里」，从而显示「服务器设置」等桌面专属入口。
const { contextBridge, ipcRenderer, webUtils } = require("electron");

contextBridge.exposeInMainWorld("qkDesktop", {
  isDesktop: true,
  platform: process.platform, // 'win32' | 'darwin' | 'linux'
  // 发一条系统通知（AI 主动推送/紧急阻塞提醒用）
  notify: (title, body) => ipcRenderer.send("qk-notify", { title, body }),
  // 界面语言（zh/en/ms）告诉主进程：托盘菜单、更新弹窗、系统通知默认标题跟着换
  setLang: (lang) => ipcRenderer.send("qk-lang", lang),
  version: () => ipcRenderer.invoke("qk-version"),
  openExternal: (url) => ipcRenderer.send("qk-open-external", url),
  // 飞书接入：在应用内开飞书开放平台窗口（客户自己登录·可见），配合配置面板收集凭证。
  // cfg 可选：{autopilot,testMode,apps:[...],webhook} → 注入 RPA 引擎自动走全链（v8）。
  openFeishuConsole: (cfg) => ipcRenderer.send("qk-feishu-console", cfg),
  // RPA 引擎进度/凭证回传（type:'step'|'ok'|'warn'|'err'|'debug'|'creds'）；返回注销函数
  onFeishuRpa: (cb) => {
    const h = (_, d) => cb(d);
    ipcRenderer.on("qk-feishu-rpa-log", h);
    return () => ipcRenderer.removeListener("qk-feishu-rpa-log", h);
  },
  // RPA 判断桥：飞书窗口里的引擎找不到按钮/要判页面状态时，主进程转到这里 → 界面拿着登录态调后端 /api/dashboard/rpa/judge
  // （Jev）→ answerFeishuJudge 回主进程 → 引擎。界面只做转发。
  onFeishuJudge: (cb) => {
    const h = (_, d) => cb(d);
    ipcRenderer.on("qk-feishu-judge-req", h);
    return () => ipcRenderer.removeListener("qk-feishu-judge-req", h);
  },
  answerFeishuJudge: (id, result) => ipcRenderer.send("qk-feishu-judge-res", { id, result }),
  checkUpdate: () => ipcRenderer.invoke("qk-check-update"),
  // 更新闸：登录后把带签名通行证的更新源交给主进程（electron-updater 改用它查更新）
  setUpdateFeed: (url) => ipcRenderer.invoke("qk-update-feed", url),
  // 自动更新事件（available/downloading/downloaded/error/none）；返回注销函数
  onUpdate: (cb) => {
    const h = (_, d) => cb(d);
    ipcRenderer.on("qk-update", h);
    return () => ipcRenderer.removeListener("qk-update", h);
  },
  quitAndInstall: () => ipcRenderer.send("qk-quit-install"),
  // 崩溃签名：主进程算好的去敏签名转给界面上报；返回注销函数
  onCrashSig: (cb) => {
    const h = (_, d) => cb(d);
    ipcRenderer.on("qk-crash-sig", h);
    return () => ipcRenderer.removeListener("qk-crash-sig", h);
  },
  // 开源许可：读打包进来的法律文本（主进程按固定文件名白名单读·不接受路径）；openLegal("electron" | "chromium") 用系统默
  // 认程序打开运行环境自带的许可文件
  readLegal: (name) => ipcRenderer.invoke("qk-legal-read", name),
  openLegal: (which) => ipcRenderer.invoke("qk-legal-open", which),
  // 自绘标题栏：窗口控制
  win: (action) => ipcRenderer.send("qk-win", action),     // 'min' | 'max' | 'close'
  isMaximized: () => ipcRenderer.invoke("qk-win-max"),
  // 素材大文件直读（专业视频全做·G1）：只读用户在系统对话框里选中（或拖进来）的文件——界面只拿到一次性的「凭证」（fid），
  // 拿不到也给不了任意路径；读的片再走网页同一套分片续传协议上传。
  files: {
    // opts.folder=true → 选一个文件夹（只取里面第一层的素材文件）；否则可多选文件
    pick: (opts) => ipcRenderer.invoke("qk-files-pick", { folder: !!(opts && opts.folder) }),
    // 拖进窗口的文件：Electron 32 起 File.path 已删，用 webUtils.getPathForFile；凭空造的 File 拿不到路径 → null
    fromDropped: (file) => {
      let p = "";
      try { p = webUtils.getPathForFile(file) || ""; } catch { p = ""; }
      return p ? ipcRenderer.invoke("qk-files-adopt", p) : Promise.resolve(null);
    },
    // 读一段（offset/length 字节·每次 ≤ 96MB）→ Uint8Array
    read: (fid, offset, length) => ipcRenderer.invoke("qk-files-read", { fid, offset, length }),
    // 整文件 sha256（主进程原生流式算·比界面里算快得多）；onProgress(已算字节) 可选
    sha256: (fid, onProgress) => {
      const h = (_, d) => { if (d && d.fid === fid && onProgress) onProgress(d.done); };
      ipcRenderer.on("qk-files-hash-progress", h);
      return ipcRenderer.invoke("qk-files-sha256", fid).finally(() => ipcRenderer.removeListener("qk-files-hash-progress", h));
    },
    forget: (fid) => ipcRenderer.send("qk-files-forget", fid),
  },
  // 监听最大化状态变化；返回注销函数，组件卸载时调用以移除监听、防泄漏
  onMaxChanged: (cb) => {
    const h = (_, v) => cb(v);
    ipcRenderer.on("qk-win-max-changed", h);
    return () => ipcRenderer.removeListener("qk-win-max-changed", h);
  },
});
