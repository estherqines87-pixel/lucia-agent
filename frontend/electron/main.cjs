// Lucia AI 中控 · 桌面应用主进程（Electron）
// 私有化交付的一环：界面打包进应用本地秒开，数据走各客户自己的私有实例(运行时可配)。
// 桌面特性：系统托盘常驻 + 消息通知 + 开机自启 + 全局快捷键唤起 + 单实例。
// 纯 CommonJS（.cjs），Electron 直接跑、无需编译。
const { app, BrowserWindow, Tray, Menu, Notification, globalShortcut, shell, ipcMain, nativeImage, dialog, net, session } = require("electron");
const path = require("path");
const fs = require("fs");
const crypto = require("crypto");
const { autoUpdater } = require("electron-updater");
const manifestSig = require("./manifest_sig.cjs");   // 更新清单 Ed25519 验签（纯 Node·内嵌总部公钥）

const isDev = !app.isPackaged;
const isMac = process.platform === "darwin";
let win = null;
let tray = null;

// Windows 通知归因：不设 AppUserModelId 的话系统通知显示成裸 electron 名。
if (process.platform === "win32") { try { app.setAppUserModelId("org.lucia.community"); } catch { /* ignore */ } }

// 品牌改名·数据目录结论（asar 定案·勿再加「迁移」代码）：electron-builder 不会把 build.productName 写进 app.asar 的
// package.json（fileTransformer直接删掉 build 块），本项目根级也从未有 productName → 打包后 app.name 恒为 "frontend"，
// userData 恒为 <appData>/frontend——以旧产品名命名的目录从未存在过，productName 改成 Lucia对数据目录零影响，老用户登录
// 态天然连续（"name":"frontend"、productName 零命中）。禁止：app.setName(...)、build.extraMetadata.productName、
// setPath("userData",...)——任何一个都会把存量用户切到新空目录=登录态全丢。

// 广色域/色差根治：Chromium 默认跟随显示器色彩配置文件——设计稿是 sRGB，
// 在广色域(P3)屏上会过饱和、跨显示器/平板颜色不一致。强制按 sRGB 渲染 → 任何屏幕所见一致。
try { app.commandLine.appendSwitch("force-color-profile", "srgb"); } catch { /* ignore */ }

// ── macOS 手动更新通道（未签名的 mac 应用 electron-updater 装不了更新——它校验代码签名）：
// 查中央源 latest-mac.yml 比版本 → 有新版给下载链接（浏览器下载、拖进「应用程序」替换）。
// 将来上了 Apple Developer 签名+公证，把 MAC_MANUAL_UPDATE 翻成 false 即无缝切回全自动。
const MAC_MANUAL_UPDATE = true;
const UPDATE_BASE = "";   // 自己发版时填更新目录地址（https，以 / 结尾）；空 = 不检查更新
// 更新闸：登录后界面从后端换到「带签名通行证的更新源」并经 IPC 传进来。
// 中央开闸(FF_UPDATES_GATE=1)后公开 UPDATE_BASE 会 403——届时没通行证=查不到更新（by design）。
let FEED_BASE = null;
function feedBase() { return FEED_BASE || UPDATE_BASE; }
// 原先不看 HTTP 状态码,403(闸拦住/证过期)的响应体被当 yml 解析 → 没 version →被当成「已是最新版本」,用户永远等不到更新
// 提示。非 2xx 一律抛错,交由调用方给诚实提示。
function fetchText(url) {
  return new Promise((resolve, reject) => {
    try {
      const req = net.request(url);
      const chunks = [];   // 按字节收齐再解码（逐块 toString 会把跨块的多字节字符切坏）
      req.on("response", (res) => {
        const code = res.statusCode || 0;
        res.on("data", (c) => { chunks.push(Buffer.isBuffer(c) ? c : Buffer.from(String(c), "utf8")); });
        res.on("end", () => {
          if (code >= 200 && code < 300) return resolve(Buffer.concat(chunks).toString("utf8"));
          const e = new Error(`HTTP ${code}`); e.statusCode = code; reject(e);
        });
        res.on("error", reject);
      });
      req.on("error", reject);
      req.end();
    } catch (e) { reject(e); }
  });
}

// ── 更新清单验签（代码签名证书到手前的过渡·清单被换/被改一律不装）───────────────────────
// latest.yml / latest-mac.yml 由 release.sh 用口令保护的离线发布钥匙 Ed25519 签（旁路文件 <清单>.sig + 清单内
// x-lucia-sig 行·与服务端 OTA 清单同一套钥匙·起不再用网关挂的那把明文私钥），这里用 manifest_sig.cjs 内嵌的离线钥匙公钥
// 先验再交给 electron-updater。验不过 / 一个签名都没有 =
// 不下载、不弹更新，只把失败原因（固定枚举·不带清单内容）记成错误签名，经界面 /api/crash-report → 中央 /client/errors。
// 本版起中央发布一定带 .sig（release.sh 硬闸：没签成不许发布），所以「签名缺失」同样拒绝（fail-closed）。
// 版本比较（不许降级）仍交 electron-updater（allowDowngrade 默认 false），这里不替它判。
let _verified = null;   // 最近一次验过签的清单 {version, files}——update-available 时与 electron-updater 自己解析的对照
function reportSigFailure(reason) {
  const r = String(reason || "unknown").replace(/[^A-Za-z0-9_]/g, "_").slice(0, 40);
  queueCrash({ t: `UpdateManifestSig_${r}`, f: [], w: "desktop", v: String(app.getVersion() || "dev").slice(0, 32) });
}
async function fetchVerifiedManifest(name) {
  if (!feedBase()) throw new Error("no-update-source");
  const base = feedBase();
  const text = await fetchText(base + name);
  let sig = "";
  try {
    sig = await fetchText(base + name + ".sig");
  } catch (e) {
    if (!(e && e.statusCode === 404)) throw e;   // 403/断网=通道问题，照原来的口径报；404=中央没放 .sig → 下面按「签名缺失」拒
    sig = "";
  }
  const r = manifestSig.evaluate(text, sig, app.getVersion());
  if (!r.ok) {
    reportSigFailure(r.reason);
    const err = new Error(`manifest-signature:${r.reason}`); err.sigReason = r.reason; throw err;
  }
  return { version: r.version, files: r.files, upgrade: r.upgrade, signedAt: r.signedAt };
}
// 所有「问 electron-updater 有没有新版」都走这里：清单验不过直接抛，electron-updater 一下都不碰。
async function checkForUpdatesVerified() {
  _verified = null;
  _verified = await fetchVerifiedManifest("latest.yml");
  return autoUpdater.checkForUpdates();
}
function cmpVer(a, b) {
  const pa = String(a || "").split(".").map((n) => parseInt(n, 10) || 0);
  const pb = String(b || "").split(".").map((n) => parseInt(n, 10) || 0);
  for (let i = 0; i < 3; i++) { const d = (pa[i] || 0) - (pb[i] || 0); if (d) return d; }
  return 0;
}
async function macCheckUpdate() {
  const current = app.getVersion();
  try {
    const m = await fetchVerifiedManifest("latest-mac.yml");   // 验不过抛 → 下面 catch：不弹窗、不给下载链接
    const version = m.version;
    const files = m.files.map((f) => f.url);
    if (!version) return { current, hasUpdate: false, manual: true };
    const hasUpdate = cmpVer(version, current) > 0;
    const arch = process.arch === "arm64" ? "arm64" : "x64";
    const file = files.find((f) => f.includes(arch)) || files.find((f) => f.endsWith(".dmg")) || files[0] || "";
    return { current, latest: version, hasUpdate, manual: true, url: file ? feedBase() + file : feedBase() };
  } catch (e) {
    // 区分「真的已是最新」与「拿不到更新源」。403=通行证缺失/过期(登录后会自动换证),其余=网络问题。两者都不能显示成「已是最
    // 新版本」——那会让用户永远等不到更新。
    if (e && e.sigReason) {   // 清单签名验不过/缺失：按拒绝处理（已上报签名）·不当成「已是最新」
      return { current, hasUpdate: false, manual: true, unreachable: true, sigInvalid: true,
               error: `manifest-signature:${e.sigReason}` };
    }
    const code = (e && e.statusCode) || 0;
    return {
      current, hasUpdate: false, manual: true, unreachable: true,
      gated: code === 403,
      error: code === 403 ? "更新通道需要登录后自动授权，请重新登录后再试"
                          : String((e && e.message) || e),
    };
  }
}

// ── 自动更新（electron-updater·generic 源=后端 /updates/latest.yml）──────────────
// 「点一下就更新」：发现新版 → 后台自动下载 → 下完弹窗一键重启安装（数据不动）。注意：只对「已内置 updater 的版本」往后
// 生效；更早版本升到这版仍需手动装一次。Windows on Arm（NVIDIA RTX Spark 等）：latest.yml 里 x64 与 arm64 两个安装包并
// 列（x64 排第一），electron-updater 按 process.arch 挑文件名带 arm64 的那条（providers/Provider.js findFile）。但某一
// 版若漏带arm64 安装包，它会回落到第一条 = x64 安装包 → 装上后变成模拟运行的 x64 版，且此后 process.arch 恒为 x64、再也
// 回不到 arm64。所以只有 arm64 版不自动下载：先确认这一版清单里真有 arm64 安装包再下，没有就当作「已是最新」等下一版。
// x64 与 Mac 不进这条分支，行为不变。
const WIN_ARM64 = process.platform === "win32" && process.arch === "arm64";
function hasArm64Installer(info) {
  const files = info && Array.isArray(info.files) ? info.files : [];
  return files.some((f) => f && typeof f.url === "string" && /-arm64\.exe$/i.test(f.url));
}
// autoDownload 一律关：electron-updater 自己拉的那份清单解析成 UpdateInfo 后，先与验过签的清单对照（版本 + 每个文件的
// url/sha512），对上才由我们调 downloadUpdate()——x64 仍是「发现即下载」，只多这一道对照；arm64 版仍先确认清单里真有
// arm64 安装包再下。
autoUpdater.autoDownload = false;
autoUpdater.autoInstallOnAppQuit = true;     // 没点「立即重启」也会在下次关闭时装上
autoUpdater.on("update-available", (i) => {
  if (!manifestSig.infoMatches(i, _verified)) {   // 两次 HTTP 之间清单被换 / 没经验签就到了这里 → 不下载、不弹
    reportSigFailure("info-mismatch");
    return;
  }
  if (WIN_ARM64 && !hasArm64Installer(i)) { sendUpd({ status: "none", version: i && i.version }); return; }
  autoUpdater.downloadUpdate().catch(() => {});
  sendUpd({ status: "available", version: i && i.version });
});
autoUpdater.on("update-not-available", (i) => sendUpd({ status: "none", version: i && i.version }));
autoUpdater.on("download-progress", (p) => sendUpd({ status: "downloading", percent: Math.round((p && p.percent) || 0) }));
autoUpdater.on("error", (e) => sendUpd({ status: "error", message: String((e && e.message) || e) }));
// 下载完成只走界面常驻卡（砍原生弹窗，双重提示只留一个）。「立即重启安装」由常驻卡按钮经 ipc qk-quit-install 触发；没点
// 也会在退出时自动装上。
autoUpdater.on("update-downloaded", (i) => {
  sendUpd({ status: "downloaded", version: i && i.version });
});

// ── 崩溃签名上报：主进程未捕获异常 / 渲染进程崩掉 → 只算「签名」
//（错误类名 + 本应用 .cjs/.js 文件名:函数:行号，最多 8 帧），**绝不带错误文字/路径/用户数据**；
// 主进程没有登录态与后端地址 → 交给界面转发到 /api/crash-report（界面未就绪先攒着，最多 10 条）。
const _crashQueue = [];
function crashSig(err) {
  const t0 = (err && typeof err.name === "string" && /^[A-Za-z_][A-Za-z0-9_.]{0,79}$/.test(err.name)) ? err.name : "Error";
  const frames = [];
  const stack = (err && typeof err.stack === "string") ? err.stack : "";
  for (const line of stack.split("\n").slice(1, 40)) {
    const m = line.trim().match(/^at\s+(?:async\s+)?(?:([^\s(]+)\s+\()?(.+?):(\d+):\d+\)?$/);
    if (!m) continue;
    const base = String(m[2]).split(/[?#]/)[0].split(/[\\/]/).pop() || "";
    let fn = String(m[1] || "<anon>").split(/[\s/]/).pop() || "<anon>";
    if (!/^[A-Za-z_$<>][\w$<>.]{0,79}$/.test(fn)) fn = "<anon>";
    const fr = `desktop/${base}:${fn}:${m[3]}`;
    if (/^desktop\/[A-Za-z0-9_.-]{1,80}\.(js|cjs|mjs):[A-Za-z_$<>][\w$<>.]{0,79}:\d{1,7}$/.test(fr)) frames.push(fr);
    if (frames.length >= 8) break;
  }
  return { t: t0, f: frames, w: "desktop", v: String(app.getVersion() || "dev").slice(0, 32) };
}
function flushCrashes() {
  try {
    if (!win || win.isDestroyed()) return;
    while (_crashQueue.length) win.webContents.send("qk-crash-sig", _crashQueue.shift());
  } catch { /* ignore */ }
}
function queueCrash(sig) {
  try { if (_crashQueue.length < 10) _crashQueue.push(sig); flushCrashes(); } catch { /* ignore */ }
}
process.on("uncaughtException", (err) => { console.error("[main] uncaughtException", err && err.name); queueCrash(crashSig(err)); });
process.on("unhandledRejection", (r) => { queueCrash(crashSig(r instanceof Error ? r : { name: "UnhandledRejection" })); });
app.on("render-process-gone", (_e, _wc, details) => {
  const reason = String((details && details.reason) || "unknown").replace(/[^a-z-]/g, "").slice(0, 30);
  queueCrash({ t: `RenderProcessGone_${reason.replace(/-/g, "_")}`, f: [], w: "desktop", v: String(app.getVersion() || "dev").slice(0, 32) });
});

// 把更新事件发给界面（设置面板显示进度/状态）；win 未就绪则静默丢弃。
function sendUpd(data) {
  try { if (win && !win.isDestroyed()) win.webContents.send("qk-update", data); } catch { /* ignore */ }
}

// ── 权限守门（Chromium 默认把页面要的权限一律放行）──────────────────────────
// 主窗口只给本地界面真用到的几样：麦克风（语音输入）、通知、剪贴板写（「复制」按钮）、全屏（媒体播放）；
// 摄像头 / 定位 / 剪贴板读 / 屏幕捕获 / USB·串口·HID 等一概拒。飞书 / Lark 后台窗口（persist:feishu 分区）
// 加载的是远程网页：权限请求一律拒，只留后台域名自己的剪贴板写（后台里「复制 App ID / Secret」按钮要用）。
const _CONSOLE_HOST = /^open\.(feishu\.cn|larksuite\.com)$/;
const _consoleHost = (u) => { try { const x = new URL(String(u || "")); return x.protocol === "https:" && _CONSOLE_HOST.test(x.hostname); } catch { return false; } };
// 「自己的界面」= 打包版 file:// 下的 dist 页面；开发版 QK_DEV_URL（localhost）
const _uiOrigin = (u) => { const s = String(u || ""); return s.startsWith("file://") || s.startsWith("http://localhost") || s.startsWith("http://127.0.0.1"); };
const _UI_PERMS = new Set(["notifications", "clipboard-sanitized-write", "fullscreen"]);
function _uiPermissionOk(wc, permission, details, origin) {
  if (!win || win.isDestroyed() || wc !== win.webContents) return false;   // 跨源子框架传的是 null → 拒
  if (!_uiOrigin(origin || (details && details.requestingUrl) || wc.getURL())) return false;
  if (permission === "media") {
    // 请求时给 mediaTypes 数组、核查时给 mediaType 单值：只放麦克风，摄像头不给
    const many = details && Array.isArray(details.mediaTypes) ? details.mediaTypes : null;
    if (many) return many.length > 0 && many.every((t) => t === "audio");
    const one = details && details.mediaType;
    return one === "audio" || one === "unknown";
  }
  return _UI_PERMS.has(String(permission));
}
function installPermissionGuards() {
  try {
    const ui = session.defaultSession;
    ui.setPermissionRequestHandler((wc, permission, callback, details) => {
      callback(_uiPermissionOk(wc, permission, details, details && details.requestingUrl));
    });
    ui.setPermissionCheckHandler((wc, permission, origin, details) => _uiPermissionOk(wc, permission, details, origin));
    const remote = session.fromPartition("persist:feishu");
    remote.setPermissionRequestHandler((_wc, _permission, callback) => { callback(false); });
    remote.setPermissionCheckHandler((_wc, permission, origin) => permission === "clipboard-sanitized-write" && _consoleHost(origin));
  } catch { /* 守门装不上也不影响主窗口打开 */ }
}

function createWindow() {
  win = new BrowserWindow({
    width: 1280,
    height: 840,
    minWidth: 940,
    minHeight: 600,
    title: "Lucia AI 中控",
    backgroundColor: "#ffffff", // 2.0 开场改白底——与开场一致，避免黑闪
    autoHideMenuBar: true,
    // 标题栏按平台各遵规范：macOS 用系统交通灯(hiddenInset·红黄绿左上)；Windows 完全无边框 + 自绘控制(TitleBar)。
    ...(process.platform === "darwin"
      ? { titleBarStyle: "hiddenInset", trafficLightPosition: { x: 16, y: 15 } }
      : { frame: false }),
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,   // 渲染进程沙箱（Electron 20 起默认开·写明防日后被别的选项悄悄关掉）
      // 桌面端加载的是本地打包的「可信界面代码」，但要直连「客户自己的私有实例」后端(跨域)。
      // 关 webSecurity 免去 file:// → https 的 CORS 拦截；因界面非远程任意网页、内容可信，风险可控。
      webSecurity: false,
    },
  });

  if (isDev) {
    win.loadURL(process.env.QK_DEV_URL || "http://localhost:5173");
  } else {
    win.loadFile(path.join(__dirname, "..", "dist", "index.html"));
  }

  // 关闭窗口 = 收进托盘常驻（真正退出走托盘菜单/before-quit）
  win.on("close", (e) => {
    if (!app.isQuiting) {
      e.preventDefault();
      win.hide();
    }
  });

  // 最大化/还原 状态变化 → 通知界面切换图标
  win.on("maximize", () => win.webContents.send("qk-win-max-changed", true));
  // 崩溃签名：界面加载好（已装上监听）后把攒着的发过去
  win.webContents.on("did-finish-load", () => { setTimeout(flushCrashes, 3000); });
  win.on("unmaximize", () => win.webContents.send("qk-win-max-changed", false));

  // 外部链接(蓝链/飞书跳转)用系统浏览器打开，不在应用内开新窗口
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//.test(url)) shell.openExternal(url).catch(() => {});
    return { action: "deny" };
  });

  // 顶层导航守卫：webSecurity 关闭下，禁止窗口被导航到远程源（AI 内容链接/后端重定向）后读取本地文件，把爆炸半径关回本地
  //与本机后端。原来放行一切 file:// ——把文件拖到界面的放置区以外松手，Chromium 默认把整个窗口导航到那个本地文件（file:///
  //…/xx.mp4），界面被换掉、只能重启。改为 file:// 只放行本应用自己的界面页（打包后的dist/index.html·带查询或锚点也算），
  //其它本地文件一律拦；远程源照旧拦（守卫原本的安全目的不变）。
  win.webContents.on("will-navigate", (e, url) => {
    const ok = _isOwnPage(url) || url.startsWith("http://localhost") || url.startsWith("http://127.0.0.1");
    if (!ok) { e.preventDefault(); }
  });
}

// file:// 地址是不是本应用自己的界面页（开发时界面在 localhost，没有任何 file:// 页面可放行）。比较的是去掉查询 / 锚点
// 后的真实路径；Windows / macOS 文件名不分大小写 → 按小写比。解析不了一律当不是。
function _isOwnPage(u) {
  if (isDev || typeof u !== "string" || !u.startsWith("file://")) return false;
  try {
    const { fileURLToPath } = require("url");
    const want = path.resolve(path.join(__dirname, "..", "dist", "index.html"));
    const got = path.resolve(fileURLToPath(u.split(/[?#]/)[0]));
    const norm = (s) => (process.platform === "win32" || isMac ? s.toLowerCase() : s);
    return norm(got) === norm(want);
  } catch { return false; }
}

// 唤起主窗口：若被最小化先还原，再显示并聚焦（best-effort，失败不抛）
function reveal() {
  try {
    if (win) {
      if (win.isMinimized()) win.restore();
      win.show();
      win.focus();
    }
  } catch { /* ignore */ }
}

function trayIcon() {
  // 有品牌图标用品牌图标；缺则用空图（不让 Tray 因缺图标崩）
  const p = path.join(__dirname, "icon.png");
  try {
    const img = nativeImage.createFromPath(p);
    // macOS 菜单栏图标要小图（原图 1024px 会占满菜单栏）；Windows 托盘系统自己缩。
    if (!img.isEmpty()) return isMac ? img.resize({ width: 18, height: 18 }) : img;
  } catch { /* fallthrough */ }
  return nativeImage.createEmpty();
}

// 主进程自己画的几处文字（托盘菜单/提示、Mac 更新弹窗、系统通知默认标题）跟随界面语言：界面启动与切换语言时经 preload
// 的 setLang 告诉主进程（英/马界面原来这几处是中文）
let uiLang = "zh";
const _MT = {
  en: { "打开Lucia": "Open Lucia", "退出": "Quit", "Lucia AI 中控": "Lucia AI Hub", "去下载新版": "Download update", "稍后": "Later",
    "Lucia AI 中控 · 更新": "Lucia AI Hub · Update", "飞书开放平台 · 配置应用": "Feishu Open Platform · App setup",
    "点「去下载新版」用浏览器下载，下载后拖进「应用程序」替换即完成升级（本地数据不受影响）。":
      "Click “Download update” to download it in your browser, then drag it into Applications to replace the old version (your local data is not affected).",
    "选择素材文件": "Choose media files", "选择素材文件夹": "Choose a media folder", "加入素材": "Add to media" },
  ms: { "打开Lucia": "Buka Lucia", "退出": "Keluar", "Lucia AI 中控": "Lucia Pusat Kawalan AI", "去下载新版": "Muat turun versi baharu", "稍后": "Kemudian",
    "Lucia AI 中控 · 更新": "Lucia Pusat Kawalan AI · Kemas kini", "飞书开放平台 · 配置应用": "Feishu Open Platform · Konfigurasi aplikasi",
    "点「去下载新版」用浏览器下载，下载后拖进「应用程序」替换即完成升级（本地数据不受影响）。":
      "Klik “Muat turun versi baharu” untuk memuat turun dalam pelayar, kemudian seret ke Applications untuk menggantikan versi lama (data tempatan tidak terjejas).",
    "选择素材文件": "Pilih fail media", "选择素材文件夹": "Pilih folder media", "加入素材": "Tambah ke media" },
};
// 界面选了日 / 韩 / 西 / 德…（主进程没有这些语言的词条）→ 显示英文，不再退回中文
const _ml = () => (_MT[uiLang] ? uiLang : (uiLang && uiLang !== "zh" ? "en" : "zh"));
const L = (zh) => (_MT[_ml()] && _MT[_ml()][zh]) || zh;
const newVerMsg = (latest, current) => (_ml() === "en" ? `New version v${latest} available (current v${current})`
  : _ml() === "ms" ? `Versi baharu v${latest} tersedia (semasa v${current})` : `发现新版本 v${latest}（当前 v${current}）`);

function trayMenu() {
  return Menu.buildFromTemplate([
    { label: L("打开Lucia"), click: () => { if (win) { win.show(); win.focus(); } } },
    { type: "separator" },
    { label: L("退出"), click: () => { app.isQuiting = true; app.quit(); } },
  ]);
}

ipcMain.on("qk-lang", (_e, l) => {
  uiLang = typeof l === "string" && /^[a-z]{2}$/.test(l) ? l : "zh";   // 其它语言在 _ml() 里落英文
  try { if (tray) { tray.setContextMenu(trayMenu()); tray.setToolTip(L("Lucia AI 中控")); } } catch { /* 托盘不可用则跳过 */ }
});

function createTray() {
  try {
    tray = new Tray(trayIcon());
    const menu = trayMenu();
    tray.setToolTip(L("Lucia AI 中控"));
    tray.setContextMenu(menu);
    tray.on("click", () => {
      if (!win) return;
      (win.isVisible() && !win.isMinimized()) ? win.hide() : reveal();
    });
  } catch (e) {
    console.error("[tray] 初始化失败（不影响主窗口）:", e);
  }
}

// 单实例锁：再次双击只唤起已开的窗口，不开第二个
const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.on("second-instance", () => {
    reveal();
  });

  app.whenReady().then(() => {
    installPermissionGuards();   // 先装权限守门，再开窗
    createWindow();
    createTray();

    // 启动即静默检查更新（仅打包版；dev 无发布源会报错，跳过）。
    // Windows：electron-updater 全自动（下载→弹窗一键装）。
    // macOS（未签名）：手动通道——查到新版弹窗给「去下载」，浏览器下 dmg/zip 拖进应用程序替换。
    if (!isDev) {
      setTimeout(async () => {
        if (isMac && MAC_MANUAL_UPDATE) {
          const r = await macCheckUpdate();
          if (r.hasUpdate && r.url) {
            try {
              const res = await dialog.showMessageBox(win, {
                type: "info", buttons: [L("去下载新版"), L("稍后")], defaultId: 0, cancelId: 1,
                title: L("Lucia AI 中控 · 更新"),
                message: newVerMsg(r.latest, r.current),
                detail: L("点「去下载新版」用浏览器下载，下载后拖进「应用程序」替换即完成升级（本地数据不受影响）。"),
              });
              if (res && res.response === 0) shell.openExternal(r.url).catch(() => {});
            } catch { /* ignore */ }
          }
        } else {
          checkForUpdatesVerified().catch(() => {});
        }
      }, 4000);
    }

    // 开机自启（仅打包后生效；dev 不设以免污染开发机）。
    // 只在首次（标记文件不存在）时设一次，尊重用户此后在系统设置里关闭它的选择。
    if (!isDev) {
      try {
        const flag = path.join(app.getPath("userData"), ".login-item-set");
        if (!fs.existsSync(flag)) {
          app.setLoginItemSettings({ openAtLogin: true });   // openAsHidden 已随 Electron 44 删除（原本只对 macOS 12 及更早有效）
          fs.writeFileSync(flag, "1");
        }
      } catch { /* best-effort：失败不抛 */ }
    }

    // 全局快捷键随时唤起/收起。macOS 用 Cmd+Shift+Y——Cmd+Shift+Q 是系统「退出登录」，绝不能占。
    try {
      const combo = isMac ? "Command+Shift+Y" : "CommandOrControl+Shift+Q";
      const ok = globalShortcut.register(combo, () => {
        if (!win) return;
        (win.isVisible() && !win.isMinimized()) ? win.hide() : reveal();
      });
      if (!ok) console.warn("[shortcut] 注册失败（可能被占用）");
    } catch { /* 快捷键被占用则跳过 */ }

    app.on("activate", () => {
      if (BrowserWindow.getAllWindows().length === 0) createWindow();
      else reveal();
    });
  });
}

// 自绘标题栏的窗口控制（无系统边框后由界面调）
ipcMain.on("qk-win", (_e, action) => {
  if (!win) return;
  if (action === "min") win.minimize();
  else if (action === "max") { win.isMaximized() ? win.unmaximize() : win.maximize(); }
  else if (action === "close") win.close();   // 触发 win.on('close') → 收进托盘常驻
});
ipcMain.handle("qk-win-max", () => (win ? win.isMaximized() : false));

// 版本 / 外链 / 检查更新（设置菜单用）
ipcMain.handle("qk-version", () => app.getVersion());
// 放行四个 IM 协议——「打开飞书/微信」原来只认 https，渲染进程 location.href 唤协议在 Electron 里也无效 → 按钮点了没反应
// 还提示"正在打开"。仍是白名单（绝不放任意协议/file）。
ipcMain.on("qk-open-external", (_e, url) => { if (typeof url === "string" && /^(https?|feishu|lark|weixin|wxwork):\/\//.test(url)) shell.openExternal(url).catch(() => {}); });
// 更新闸：界面登录后把「带签名通行证的更新源」传进来；立刻用它静默复查一次。只收 http(s) 且以 / 结尾的地址（
// electron-updater generic 按目录拼文件名）。(供应链攻击面):更新源不能是"渲染进程说了算"的任意 http(s) 地址——一旦页面被
// XSS/恶意扩展/中间人改写,就能把更新源指向攻击者服务器,而 Windows 包目前**未做代码签名**(electron-updater 只校验
// latest.yml 里的 sha512,源换了 yml 和包一起换=校验形同虚设)→ 等于远程代码执行。这里锁死到自家更新源同源(https + 白名单
// 主机 + /updates/ 路径前缀),其余一律拒绝并保持既有源不变。
const _FEED_HOSTS = new Set(UPDATE_BASE ? [new URL(UPDATE_BASE).hostname] : []);
function _feedAllowed(u) {
  try {
    const x = new URL(u);
    if (x.protocol !== "https:") return false;              // 只走 https(防中间人)
    if (!_FEED_HOSTS.has(x.hostname)) return false;          // 只认自家域
    if (!x.pathname.startsWith("/updates/")) return false;   // 只认更新目录
    return u.endsWith("/");
  } catch { return false; }
}

ipcMain.handle("qk-update-feed", async (_e, url) => {
  if (typeof url !== "string" || !_feedAllowed(url)) return { ok: false, reason: "feed-not-allowed" };
  FEED_BASE = url;
  if (!isDev && !(isMac && MAC_MANUAL_UPDATE)) {
    try {
      autoUpdater.setFeedURL({ provider: "generic", url });
      checkForUpdatesVerified().catch(() => {});
    } catch { /* ignore */ }
  }
  return { ok: true };
});
ipcMain.handle("qk-check-update", async () => {
  const current = app.getVersion();
  if (isDev) return { current, hasUpdate: false, dev: true };
  if (isMac && MAC_MANUAL_UPDATE) return macCheckUpdate();   // mac 未签名→手动通道（返回下载链接）
  try {
    // 先验清单签名再问 electron-updater；查到新版 → update-available 里对照后自动开始下载（→ download-progress / update-downloaded）
    const r = await checkForUpdatesVerified();
    const latest = (r && r.updateInfo && r.updateInfo.version) || current;
    if (r && r.updateInfo && latest !== current && !manifestSig.infoMatches(r.updateInfo, _verified)) {
      return { current, latest: current, hasUpdate: false, error: "manifest-mismatch", sigInvalid: true };
    }
    // arm64 版：这一版没上架 arm64 安装包 = 对它来说还没有可装的新版（不下 x64 包，见上 WIN_ARM64 注释）
    if (WIN_ARM64 && r && r.updateInfo && !hasArm64Installer(r.updateInfo)) return { current, latest: current, hasUpdate: false };
    return { current, latest, hasUpdate: cmpVer(latest, current) > 0 };   // 清单版本更低（降级）不算有新版
  } catch (e) {
    return { current, hasUpdate: false, error: String((e && e.message) || e), sigInvalid: !!(e && e.sigReason) };
  }
});
// 「立即重启更新」按钮：装已下好的新版
ipcMain.on("qk-quit-install", () => { try { app.isQuiting = true; autoUpdater.quitAndInstall(); } catch { /* ignore */ } });

// 飞书接入配置助手：在应用内开一个飞书开放平台窗口（客户自己登录·全程可见），
// 与主窗口的配置面板并排使用——建应用/填权限在这个窗口做，凭证粘回配置面板。
// （不注入脚本操纵飞书 DOM：登录/发布飞书强制真人，且 DOM 会变；开窗+引导最稳。）
let feishuWin = null;
let feishuCfg = null;   // 面板传来的自动配置参数（apps/webhook/autopilot/testMode）
// 桥只认飞书窗口「当前页面在后台域名上」时发来的调用：登录跳转 / 外链 / 第三方页把窗口带去别处时，
// 真实输入、判断桥、进度与凭证回传一律不理（引擎也只在后台域名上注入）。
const _fromFeishuConsole = (e) => {
  try {
    if (!feishuWin || feishuWin.isDestroyed() || !e || e.sender !== feishuWin.webContents) return false;
    return _consoleHost((e.senderFrame && e.senderFrame.url) || e.sender.getURL());
  } catch { return false; }
};
ipcMain.on("qk-feishu-console", (e, cfg) => {
  try {
    if (!_fromMainUi(e)) return;   // 只有主窗口界面能开后台窗口
    feishuCfg = cfg || null;
    // 开哪个后台跟后端按客户地区下发的 console_url 走（海外 Lark=open.larksuite.com）——原来写死open.feishu.cn，Lark 客户被
    // 带进中国版后台。只认这两家 https 后台地址，其它一律回落飞书。
    const wantUrl = /^https:\/\/open\.larksuite\.com\//.test(String((cfg && cfg.console_url) || ""))
      ? "https://open.larksuite.com/app" : "https://open.feishu.cn/app";
    const wantHost = new URL(wantUrl).host;
    // 注入 = 先塞配置（__QK_FEISHU_CFG），再评估引擎（引擎加载时按配置决定是否自动开跑全链）。
    const injectAll = () => {
      try {
        // 只在后台域名上注入；登录页 / 外链 / 第三方页：不塞配置、不装引擎
        if (!feishuWin || feishuWin.isDestroyed() || !_consoleHost(feishuWin.webContents.getURL())) return;
        feishuWin.webContents.executeJavaScript(
          `window.__QK_FEISHU_CFG=${JSON.stringify(feishuCfg)};`, true).catch(() => {});
        const src = fs.readFileSync(path.join(__dirname, "feishu_autoconfig.js"), "utf8");
        feishuWin.webContents.executeJavaScript(src, true).catch(() => {});
      } catch { /* 注入失败不影响手动配置 */ }
    };
    if (feishuWin && !feishuWin.isDestroyed()) {
      feishuWin.focus();
      let host = "";
      try { host = new URL(feishuWin.webContents.getURL()).host; } catch { /* 空白页 */ }
      // 已开的窗口在另一家后台（飞书↔Lark）→ 换到对的那家（did-finish-load 会自动注入）；否则就地注入
      if (host && /^open\.(feishu\.cn|larksuite\.com)$/.test(host) && host !== wantHost) feishuWin.loadURL(wantUrl).catch(() => {});
      else injectAll();
      return;
    }
    feishuWin = new BrowserWindow({
      width: 1100, height: 820, title: wantHost.includes("larksuite") ? "Lark Developer" : L("飞书开放平台 · 配置应用"),
      autoHideMenuBar: true,
      webPreferences: {
        partition: "persist:feishu",
        // RPA 桥：给注入的自动配置引擎开"真实粘贴/打字/塞文件"的口子（Monaco/file 框只有主进程能破）。
        preload: path.join(__dirname, "feishu_preload.cjs"),
        contextIsolation: true,
        sandbox: true,
      },
    });
    // 后台里点开的新窗口 / 外链一律不在应用内开（子窗口会继承 preload 的桥）：https 交给系统浏览器，其余丢弃
    feishuWin.webContents.setWindowOpenHandler(({ url }) => {
      if (/^https:\/\//.test(url)) shell.openExternal(url).catch(() => {});
      return { action: "deny" };
    });
    feishuWin.loadURL(wantUrl).catch(() => {});
    feishuWin.on("closed", () => { feishuWin = null; });
    // 每次页面加载完（含跨页整页重载）自动注入配置+引擎——全链状态机存 sessionStorage，重载后接着跑。
    feishuWin.webContents.on("did-finish-load", injectAll);
    // 正式版：不再自动开 DevTools（联调脚手架已撤）。要看引擎日志按 Ctrl+Shift+I 手动开，记得 Console 设置里勾 Preserve log
    // （跳页不丢日志）。
  } catch { /* 开窗失败不影响主流程；面板里仍可手动去浏览器配 */ }
});

// ── RPA 主进程能力：真实输入（Monaco 编辑器只信真实用户输入，合成事件/sendInputEvent/paste 全送不达）──
// 唯一可靠：**CDP debugger 协议 Input.insertText**（自动化注入 Monaco 的标准解法）。
// 冲突：debugger 与开着的 DevTools 不能共存 → 临时关 DevTools → attach → Ctrl+A 全选 + Backspace 清空 → insertText → detach → 重开。
// v6 终极招：不模拟输入了——直接从 Monaco 编辑器 DOM 节点反向拿到编辑器实例，调它的 setValue() API。
// 这是编辑器本尊的方法，绕过一切输入模拟/焦点/frame/时序问题，值必进。飞书没暴露 window.monaco，
// 但每个 .monaco-editor 节点通过 Monaco 的 EditorContribution 能反查到 ICodeEditor 实例（DOM→实例）。
// 走渲染进程 executeJavaScript（不需要 debugger，不用关 DevTools，最稳）。
const MONACO_SETVALUE_JS = `(function(jsonText){
  try{
    var eds = [];
    // 途径1：window.monaco 若暴露
    if (window.monaco && window.monaco.editor && window.monaco.editor.getEditors) {
      eds = window.monaco.editor.getEditors();
    }
    // 途径2：从 .monaco-editor DOM 节点反查实例（Monaco 把实例挂在节点的一个内部键上）
    if (!eds.length) {
      var nodes = document.querySelectorAll('.monaco-editor');
      for (var i=0;i<nodes.length;i++){
        var n = nodes[i];
        for (var k in n){
          if (k.indexOf('__reactInternal')===0 || k.indexOf('__monaco')>=0){ /* skip */ }
        }
        // Monaco 在节点上存 _standaloneKeybindingService 等；更通用：遍历找带 getModel/setValue 的对象
        var found = null;
        var keys = Object.keys(n);
        for (var j=0;j<keys.length;j++){
          var v = n[keys[j]];
          if (v && typeof v.setValue==='function' && typeof v.getModel==='function'){ found=v; break; }
        }
        if (found) eds.push(found);
      }
    }
    if (!eds.length) return JSON.stringify({ok:false, error:'no_editor_instance'});
    var target = null;
    for (var e=0;e<eds.length;e++){
      var m = eds[e].getModel && eds[e].getModel();
      var val = m && m.getValue ? m.getValue() : (eds[e].getValue?eds[e].getValue():'');
      if (/scopes|tenant|"user"/.test(val||'')) { target = eds[e]; break; }
    }
    target = target || eds[0];
    if (target.getModel && target.getModel()) target.getModel().setValue(jsonText);
    else target.setValue(jsonText);
    var after = (target.getModel&&target.getModel())?target.getModel().getValue():target.getValue();
    return JSON.stringify({ok:true, method:'monaco-setValue', editors:eds.length, sample:(after||'').slice(0,60)});
  }catch(err){ return JSON.stringify({ok:false, error:String(err&&err.message||err)}); }
})`;
async function cdpInsertText(wc, text) {
  try {
    const expr = MONACO_SETVALUE_JS + "(" + JSON.stringify(String(text || "")) + ")";
    const raw = await wc.executeJavaScript(expr, true);
    try { return JSON.parse(raw); } catch (_) { return { ok: false, error: "bad_result", raw: String(raw).slice(0, 120) }; }
  } catch (err) { return { ok: false, error: String(err && err.message || err) }; }
}
ipcMain.handle("qk-feishu-real-paste", async (e, arg) => {
  try {
    if (!_fromFeishuConsole(e)) return { ok: false, error: "not_console" };
    const text = typeof arg === "string" ? arg : (arg && arg.text) || "";
    return await cdpInsertText(feishuWin.webContents, text);
  } catch (err) { return { ok: false, error: String(err && err.message || err) }; }
});
// 8.2：受信任真实鼠标点击（sendInputEvent 产生 isTrusted=true 的原生输入事件，与手点无区别）。
// 为什么：飞书新版按钮不吃页面合成 click（实测：建应用按钮点了弹窗不出、页面零反应），
// 只有真实输入打得动——与权限粘贴「只认真实 Ctrl+V」同一套防自动化。坐标=页面 CSS 像素（引擎
// 用 getBoundingClientRect 中心点，与 sendInputEvent 坐标系一致）。
ipcMain.handle("qk-feishu-real-click", async (e, arg) => {
  try {
    if (!_fromFeishuConsole(e)) return { ok: false, error: "not_console" };
    const x = Math.round(Number(arg && arg.x) || 0), y = Math.round(Number(arg && arg.y) || 0);
    if (!x || !y) return { ok: false, error: "bad_coords" };
    const wc = feishuWin.webContents;
    wc.sendInputEvent({ type: "mouseMove", x, y });
    await new Promise((r) => setTimeout(r, 30));
    wc.sendInputEvent({ type: "mouseDown", x, y, button: "left", clickCount: 1 });
    await new Promise((r) => setTimeout(r, 50));
    wc.sendInputEvent({ type: "mouseUp", x, y, button: "left", clickCount: 1 });
    return { ok: true };
  } catch (err) { return { ok: false, error: String(err && err.message || err) }; }
});
// 真实逐字符打字（个别不吃粘贴的框兜底）。
ipcMain.handle("qk-feishu-real-type", async (e, text) => {
  try {
    if (!_fromFeishuConsole(e)) return { ok: false, error: "not_console" };
    const wc = feishuWin.webContents;
    for (const ch of String(text || "")) {
      wc.sendInputEvent({ type: "char", keyCode: ch });
      await new Promise((r) => setTimeout(r, 8));
    }
    return { ok: true };
  } catch (err) { return { ok: false, error: String(err && err.message || err) }; }
});
// 头像塞 file 框（当前定为"客户手点"，先留桩，返回未实现；将来走 debugger DOM.setFileInputFiles）。
ipcMain.handle("qk-feishu-set-file", async () => ({ ok: false, error: "manual_by_design" }));
// 判断桥（Jev）：飞书窗口的引擎 → 主进程 → 主窗口界面（有登录态）调后端 → 回来。主进程自己没有 API token，所以只做中转；
// 5 秒没答复就回 {ok:false}，引擎走原路。
let _judgeSeq = 0;
const _judgeWaiters = new Map();
ipcMain.on("qk-feishu-judge-res", (e, d) => {
  try {
    if (!_fromMainUi(e)) return;   // 答案只认主窗口界面
    const w = d && _judgeWaiters.get(d.id);
    if (w) { _judgeWaiters.delete(d.id); clearTimeout(w.t); w.resolve(d.result || { ok: false }); }
  } catch { /* ignore */ }
});
ipcMain.handle("qk-feishu-judge", async (e, req) => {
  try {
    if (!_fromFeishuConsole(e)) return { ok: false, error: "not_console" };
    if (!win || win.isDestroyed()) return { ok: false, error: "no_ui" };
    const id = ++_judgeSeq;
    const kind = String((req && req.kind) || "");
    const payload = (req && req.payload) || {};
    return await new Promise((resolve) => {
      const t = setTimeout(() => { _judgeWaiters.delete(id); resolve({ ok: false, error: "timeout" }); }, 5000);
      _judgeWaiters.set(id, { resolve, t });
      win.webContents.send("qk-feishu-judge-req", { id, kind, payload });
    });
  } catch (err) { return { ok: false, error: String(err && err.message || err) }; }
});
// 引擎进度回传 → 转发给主 UI 窗口（Dashboard 显示"正在配置飞书…"进度）。
// 进度与凭证（type:'creds'）只收后台域名上的引擎发来的；窗口被带去别处时一律丢弃。
ipcMain.on("qk-feishu-rpa-log", (e, payload) => {
  try { if (_fromFeishuConsole(e) && win && !win.isDestroyed()) win.webContents.send("qk-feishu-rpa-log", payload); } catch { /* ignore */ }
});
// 注入自动配置引擎到飞书窗口（把 feishu_autoconfig.js 读进来 executeJavaScript）——同样只在后台域名上。
ipcMain.handle("qk-feishu-inject-engine", async (e) => {
  try {
    if (!_fromMainUi(e) || !feishuWin || feishuWin.isDestroyed()) return { ok: false, error: "no_window" };
    if (!_consoleHost(feishuWin.webContents.getURL())) return { ok: false, error: "not_console" };
    const src = fs.readFileSync(path.join(__dirname, "feishu_autoconfig.js"), "utf8");
    await feishuWin.webContents.executeJavaScript(src, true);
    return { ok: true };
  } catch (err) { return { ok: false, error: String(err && err.message || err) }; }
});

// ── 素材大文件直读（专业视频全做·G1）────────────────────────────────
// 只读「用户在系统对话框里选中 / 拖进窗口」的文件：每个文件发一个随机凭证（fid），界面只拿得到凭证；
// 读文件、算校验值都按凭证查表，表里没有就拒——界面（以及任何混进界面的脚本）给不了任意路径。
// 只认主窗口发来的请求（飞书窗口等别的窗口一律拒）；文件选中后被改动（大小/修改时间变了）→ 拒读，免得传上去半新半旧。
const _FILE_GRANTS = new Map();              // fid → { path, size, mtimeMs, name }
const _FILE_READ_MAX = 96 * 1024 * 1024;     // 每次最多读 96MB（分片 ≤ 90MB）
const _MEDIA_EXT = new Set(("jpg jpeg png gif webp bmp heic heif hif avif jxl tif tiff psd exr dpx dng cr2 cr3 crw nef nrw arw srf sr2 raf "
  + "orf rw2 rwl pef srw x3f 3fr fff iiq mos mrw erf kdc dcr mef gpr mp4 mov m4v 3gp 3g2 mxf mts m2ts m2t ts mpg mpeg vob mod tod "
  + "avi mkv webm wmv flv lrv braw r3d nev crm ari insv osv 360 mp3 m4a wav aif aiff caf flac ogg opus aac ac3 dts amr wma").split(" "));
const _fromMainUi = (e) => !!win && !win.isDestroyed() && e && e.sender === win.webContents;
function _grantFile(p) {
  try {
    const real = fs.realpathSync(p);
    const st = fs.statSync(real);
    if (!st.isFile()) return null;
    const fid = crypto.randomBytes(16).toString("hex");
    const name = path.basename(p);
    _FILE_GRANTS.set(fid, { path: real, size: st.size, mtimeMs: st.mtimeMs, name });
    return { fid, name, size: st.size, lastModified: Math.floor(st.mtimeMs) };
  } catch { return null; }
}
ipcMain.handle("qk-files-pick", async (e, opts) => {
  if (!_fromMainUi(e)) return [];
  const folder = !!(opts && opts.folder);
  const r = await dialog.showOpenDialog(win, {
    title: L(folder ? "选择素材文件夹" : "选择素材文件"), buttonLabel: L("加入素材"),
    properties: folder ? ["openDirectory"] : ["openFile", "multiSelections"],
  });
  if (!r || r.canceled || !Array.isArray(r.filePaths)) return [];
  if (!folder) return r.filePaths.map(_grantFile).filter(Boolean);
  const dir = r.filePaths[0];
  let names = [];
  try { names = fs.readdirSync(dir, { withFileTypes: true }).filter((d) => d.isFile() && !d.name.startsWith(".")).map((d) => d.name); }
  catch { return []; }
  names = names.filter((n) => _MEDIA_EXT.has((n.split(".").pop() || "").toLowerCase())).sort().slice(0, 100);
  return names.map((n) => _grantFile(path.join(dir, n))).filter(Boolean);   // 只取第一层（序列/子目录不展开）
});
ipcMain.handle("qk-files-adopt", async (e, p) => {
  if (!_fromMainUi(e) || typeof p !== "string" || !p || !path.isAbsolute(p)) return null;
  return _grantFile(p);
});
async function _grantedHandle(fid) {
  const g = _FILE_GRANTS.get(String(fid || ""));
  if (!g) throw new Error("gone");
  const fh = await fs.promises.open(g.path, "r");
  const st = await fh.stat();
  if (!st.isFile() || st.size !== g.size || Math.floor(st.mtimeMs) !== Math.floor(g.mtimeMs)) { await fh.close(); throw new Error("changed"); }
  return { g, fh };
}
ipcMain.handle("qk-files-read", async (e, a) => {
  if (!_fromMainUi(e)) throw new Error("denied");
  const off = Number(a && a.offset), len = Number(a && a.length);
  if (!Number.isSafeInteger(off) || !Number.isSafeInteger(len) || off < 0 || len < 0 || len > _FILE_READ_MAX) throw new Error("bad_range");
  const { g, fh } = await _grantedHandle(a && a.fid);
  try {
    if (off + len > g.size) throw new Error("bad_range");
    const buf = Buffer.alloc(len);
    let got = 0;
    while (got < len) {
      const { bytesRead } = await fh.read(buf, got, len - got, off + got);
      if (!bytesRead) break;
      got += bytesRead;
    }
    return new Uint8Array(buf.buffer, buf.byteOffset, got);
  } finally { await fh.close(); }
});
ipcMain.handle("qk-files-sha256", async (e, fid) => {
  if (!_fromMainUi(e)) throw new Error("denied");
  const { g, fh } = await _grantedHandle(fid);
  const h = crypto.createHash("sha256");
  const buf = Buffer.alloc(8 * 1024 * 1024);
  let done = 0, last = 0;
  try {
    for (;;) {
      const { bytesRead } = await fh.read(buf, 0, buf.length, done);
      if (!bytesRead) break;
      h.update(buf.subarray(0, bytesRead));
      done += bytesRead;
      if (done - last >= 256 * 1024 * 1024) { last = done; try { e.sender.send("qk-files-hash-progress", { fid, done }); } catch { /* ignore */ } }
    }
  } finally { await fh.close(); }
  if (done !== g.size) throw new Error("changed");
  return h.digest("hex");
});
ipcMain.on("qk-files-forget", (e, fid) => { if (_fromMainUi(e)) _FILE_GRANTS.delete(String(fid || "")); });

// ── 开源许可（设置/关于 → 开源许可）────────────────────────────────
// 界面在 file:// 下 fetch 不到本地文件 → 由主进程按白名单读打包进 dist/legal 的生成文件（开发时读 public/legal）。
// 只认固定文件名（不接受路径）、只认主窗口；读不到回 null，界面显示人话。
const _LEGAL_NAME = /^(notices|offer|trademarks)\.(zh|en)\.md$|^manifest\.json$/;
ipcMain.handle("qk-legal-read", async (e, name) => {
  if (!_fromMainUi(e) || typeof name !== "string" || !_LEGAL_NAME.test(name)) return null;
  const dir = isDev ? path.join(__dirname, "..", "public", "legal") : path.join(__dirname, "..", "dist", "legal");
  try { return await fs.promises.readFile(path.join(dir, name), "utf8"); } catch { return null; }
});
// Electron / Chromium 自带的许可文件（构建时 extraResources 放进 resources/legal；Windows 安装目录另有同名旧位置）
// → 用系统默认程序打开（Chromium 那份约 20MB·不塞进界面）。
const _LEGAL_LOCAL = { electron: "LICENSE.electron.txt", chromium: "LICENSES.chromium.html" };
ipcMain.handle("qk-legal-open", async (e, which) => {
  if (!_fromMainUi(e) || !Object.prototype.hasOwnProperty.call(_LEGAL_LOCAL, which)) return false;
  const fn = _LEGAL_LOCAL[which];
  for (const dir of [path.join(process.resourcesPath || "", "legal"), path.dirname(process.execPath)]) {
    const p = path.join(dir, fn);
    try {
      if (fs.statSync(p).isFile()) return (await shell.openPath(p)) === "";
    } catch { /* 下一个位置 */ }
  }
  return false;
});

// 渲染进程请求发系统通知（AI 主动推送/阻塞提醒）
ipcMain.on("qk-notify", (_e, payload) => {
  try {
    const { title, body } = payload || {};
    if (Notification.isSupported()) {
      const n = new Notification({ title: title || L("Lucia AI 中控"), body: String(body || "") });
      n.on("click", () => reveal());
      n.show();
    }
  } catch { /* 通知失败不影响主流程 */ }
});

app.on("window-all-closed", () => { /* 托盘常驻，不随窗口关闭而退出 */ });
app.on("before-quit", () => { app.isQuiting = true; });
app.on("will-quit", () => { try { globalShortcut.unregisterAll(); } catch { /* ignore */ } });
