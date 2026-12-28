// ============================================================
// 界面出错上报：界面出错时，把「出错的位置与类型」报给本机后端，由后端决定发不发给服务方（老板可关）。只有四个固定字段：
//   页面名 · 组件名（下面这张固定名单）· 错误类型（错误类名或 HTTP 状态码）· 版本号。**绝不带** error.message、用户输入、
//   聊天内容、页面网址 / 参数、账号——结构上没有字段可放；后端与中央各再按固定名单清洗一遍。同一个「页面 × 组件 × 类型」
//   一个页面会话只报一次、会话内最多 10 条；没登录不报；失败静默，绝不打扰用户。4xx（登录过期 / 积分不足 / 没权限 / 要
//   再验身 / 太频繁）是正常的业务提示，不算界面出错，不报。
// ============================================================
import { api } from "./api";

declare const __APP_VERSION__: string;

// 组件名固定名单——与后端 shared/ui_error_relay.COMPONENTS 逐个相同（测试锁）。新增埋点先在两边登记。
export const UI_COMPS = ["RootErrorBoundary", "WindowError", "UnhandledRejection", "LiquidChat", "ChatHub"] as const;
export type UiComp = typeof UI_COMPS[number];

const ETYPE_RE = /^[A-Za-z][A-Za-z0-9_]{0,39}$/;
const sent = new Set<string>();
let count = 0;
let _page = "";

/** 当前在哪个页面（外壳切页时调；只传侧栏里的页面名或固定位置名） */
export function setUiPage(p: string): void { _page = String(p || "").slice(0, 40); }

/** 错误 → 类型（纯函数·可测）：HTTP 状态码 / 调用方给的固定归类词 / 错误类名；message 一个字都不碰 */
export function uiErrorType(err: unknown): string {
  const e: any = err;
  const st = Number(e?.status);
  if (Number.isInteger(st) && st >= 100 && st <= 599) return `HTTP_${st}`;
  if (typeof err === "string") return ETYPE_RE.test(err) ? err : "NonErrorThrown";
  const n = (e && typeof e === "object" && typeof e.name === "string") ? e.name : (err instanceof Error ? "Error" : "NonErrorThrown");
  return ETYPE_RE.test(n) ? n : "Error";
}

/** 报一条（去重 + 限量·静默失败）。err 可以是错误对象，也可以是固定归类词（如 "StreamBroken"） */
export function reportUiError(comp: UiComp, err: unknown): void {
  try {
    if (!UI_COMPS.includes(comp)) return;
    const etype = uiErrorType(err);
    if (/^HTTP_4\d\d$/.test(etype)) return;
    const page = _page || "其它";
    const key = `${page}|${comp}|${etype}`;
    if (sent.has(key) || count >= 10) return;
    sent.add(key); count += 1;
    let v = "dev";
    try { v = String(__APP_VERSION__ || "dev").slice(0, 32); } catch { /* ignore */ }
    api.reportUiError(page, comp, etype, v);
  } catch { /* 上报失败绝不打扰用户 */ }
}

/** 装全局兜底：没人接住的脚本错误 / 异步失败（与崩溃签名各报各的：那边是栈帧签名进巡检计数，这边是位置与类型提醒服务方） */
export function installUiErrorHandlers(): void {
  try {
    window.addEventListener("error", (ev: ErrorEvent) => {
      if (ev && ev.error) reportUiError("WindowError", ev.error);   // 资源加载失败（无 error 对象）不算
    });
    window.addEventListener("unhandledrejection", (ev: PromiseRejectionEvent) => {
      const r: any = ev?.reason;
      reportUiError("UnhandledRejection", r instanceof Error || (r && typeof r === "object") ? r : "UnhandledRejection");
    });
  } catch { /* ignore */ }
}
