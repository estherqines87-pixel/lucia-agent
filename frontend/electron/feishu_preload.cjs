// 飞书配置窗口专用 preload 桥（Lucia RPA·桌面端主进程注入）。
// 作用：给注入进 open.feishu.cn 页面的自动配置引擎（feishu_autoconfig.js）开几个"只有主进程能干"的口子——
//   · __QK_REAL_PASTE(text)：写系统剪贴板 + 主进程 webContents.paste() 发**真实粘贴**
//     （Monaco 代码编辑器只认真实键盘/剪贴板，合成事件全被拦；这是权限导入 JSON 唯一可靠填法）。
//   · __QK_REAL_TYPE(text)：主进程逐字符发真实键盘（个别不吃粘贴的框兜底）。
//   · __QK_REAL_CLICK(x,y)：主进程 sendInputEvent 发受信任真实鼠标点击（8.2·飞书按钮只认真实输入）。
//   · __QK_SET_FILE(dataUrl,name)：将来头像走主进程塞 file 框（当前定为手点，先留桩）。
//   · __QK_RPA_EMIT(type,msg)：把引擎进度回传主进程 → 转给 Dashboard UI。
// 安全：只暴露这几个具名函数，不给页面任何 Node/ipc 全权（contextIsolation 下经 contextBridge）。
const { contextBridge, ipcRenderer } = require("electron");

const api = {
  realPaste: (text) => ipcRenderer.invoke("qk-feishu-real-paste", String(text || "")),
  realType: (text) => ipcRenderer.invoke("qk-feishu-real-type", String(text || "")),
  // 8.2：主进程 sendInputEvent 在页面坐标发**受信任真实鼠标点击**（isTrusted=true）——飞书部分
  // 按钮不吃合成 click（实测：建应用按钮点了弹窗不出），只有真实输入打得动。
  realClick: (x, y) => ipcRenderer.invoke("qk-feishu-real-click", { x: Number(x) || 0, y: Number(y) || 0 }),
  setFile: (dataUrl, name) => ipcRenderer.invoke("qk-feishu-set-file", { dataUrl, name }),
  emit: (type, msg) => { try { ipcRenderer.send("qk-feishu-rpa-log", { type, msg: String(msg || "") }); } catch (_) { /* ignore */ } },
};

// ⚠️ contextIsolation:true 时，preload 里直接 `window.x=` 是赋到**隔离世界**、页面脚本访问不到。引擎（executeJavaScript
// 注入进页面主世界）找 window.__QK_REAL_PASTE ——必须用 exposeInMainWorld把**引擎要的那几个全局名**逐个暴露到主世界，才
// 拿得到。（首版 bug：只 expose 了 __QK_BRIDGE，又用赋值挂 __QK_REAL_PASTE 到隔离世界 → 页面里 桥=无。桌面实测暴露。）
function expose(name, fn) {
  try { contextBridge.exposeInMainWorld(name, fn); }
  catch (_) { try { window[name] = fn; } catch (__) { /* contextIsolation 关时的兜底 */ } }
}
expose("__QK_REAL_PASTE", api.realPaste);
expose("__QK_REAL_TYPE", api.realType);
expose("__QK_REAL_CLICK", api.realClick);
expose("__QK_SET_FILE", api.setFile);
// 判断桥：引擎按原文找不到按钮 / 要判页面状态 / 报错归类 → 问后端的 Jev（经主进程→主窗口转发）。返回 Promise<{ok, index
// ?|reached?|kind?}>；主进程 5s 没答复 → {ok:false}。引擎拿不到答案就走原来的路。
expose("__QK_JUDGE", (kind, payload) => ipcRenderer.invoke("qk-feishu-judge", { kind: String(kind || ""), payload: payload || {} }));
expose("__QK_RPA_EMIT", api.emit);
expose("__QK_BRIDGE", api);
