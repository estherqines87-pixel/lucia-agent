// ============================================================
// 前端/桌面崩溃签名上报
//   只上报「签名」：错误类名 + 最多 8 个栈帧（资源文件名(去掉目录/查询串)·函数名·行号）+ 版本。
//   **绝不带** error.message、用户输入、页面 URL/参数、账号——结构上就没有字段可放（后端也按白名单再校一遍）。
//   同一签名一个页面会话只报一次、会话内最多 10 条；无需登录（崩溃常在登录前），失败静默。
//   后端 POST /api/crash-report → 第 2 层错误签名计数 → 客户实例随签名上报聚合到中央巡检。
// ============================================================
import { getApiBase } from "./api";

declare const __APP_VERSION__: string;

const TYPE_RE = /^[A-Za-z_][A-Za-z0-9_.]{0,79}$/;
const FRAME_RE = /^(fe|desktop)\/[A-Za-z0-9_.-]{1,80}\.(js|cjs|mjs):[A-Za-z_$<>][\w$<>.]{0,79}:\d{1,7}$/;
const sent = new Set<string>();
let count = 0;

export type CrashSig = { t: string; f: string[]; w: "fe" | "desktop"; v: string };

/** 解析一行栈帧：Chrome「at fn (url:line:col)」/「at url:line:col」，Firefox/Safari「fn@url:line:col」 */
function parseFrame(line: string, prefix: "fe" | "desktop"): string | null {
  const s = line.trim();
  let fn = "<anon>", loc = "";
  let m = s.match(/^at\s+(?:async\s+)?([^\s(]+)\s+\((.+)\)$/);
  if (m) { fn = m[1]; loc = m[2]; }
  else if ((m = s.match(/^at\s+(?:async\s+)?(.+)$/))) { loc = m[1]; }
  else if ((m = s.match(/^([^@]*)@(.+)$/))) { fn = m[1] || "<anon>"; loc = m[2]; }
  else return null;
  const lm = loc.match(/^(.*):(\d+):(\d+)$/) || loc.match(/^(.*):(\d+)$/);
  if (!lm) return null;
  const url = lm[1].split(/[?#]/)[0];
  const base = url.split(/[\\/]/).pop() || "";
  fn = fn.split(/[\s/]/).pop() || "<anon>";
  if (!/^[A-Za-z_$<>][\w$<>.]{0,79}$/.test(fn)) fn = "<anon>";
  const fr = `${prefix}/${base}:${fn}:${lm[2]}`;
  return FRAME_RE.test(fr) ? fr : null;
}

/** 错误 → 签名（纯函数·可测）：只取类名与栈帧，message 一个字都不碰 */
export function crashSignature(err: unknown, where: "fe" | "desktop" = "fe"): CrashSig {
  const e: any = err;
  let t = (e && typeof e === "object" && typeof e.name === "string") ? e.name : (err instanceof Error ? "Error" : "NonErrorThrown");
  if (!TYPE_RE.test(t)) t = "Error";
  const frames: string[] = [];
  const stack = (e && typeof e.stack === "string") ? e.stack : "";
  for (const line of stack.split("\n").slice(1, 40)) {
    const fr = parseFrame(line, where === "desktop" && /\.cjs/.test(line) ? "desktop" : "fe");
    if (fr) frames.push(fr);
    if (frames.length >= 8) break;
  }
  let v = "dev";
  try { v = String(__APP_VERSION__ || "dev").slice(0, 32); } catch { /* ignore */ }
  return { t, f: frames, w: where, v };
}

/** 发出一条（去重+限量·静默失败）。sig 可直接传（桌面主进程算好的） */
export function reportCrash(errOrSig: unknown, where: "fe" | "desktop" = "fe"): void {
  try {
    const isSig = !!errOrSig && typeof errOrSig === "object" && Array.isArray((errOrSig as any).f) && typeof (errOrSig as any).t === "string";
    const sig: CrashSig = isSig
      ? { t: TYPE_RE.test((errOrSig as any).t) ? (errOrSig as any).t : "Error",
          f: ((errOrSig as any).f as any[]).map(String).filter((x) => FRAME_RE.test(x)).slice(0, 8),
          w: "desktop", v: String((errOrSig as any).v || "dev").slice(0, 32) }
      : crashSignature(errOrSig, where);
    const key = `${sig.t}|${sig.f.join("|")}`;
    if (sent.has(key) || count >= 10) return;
    sent.add(key); count += 1;
    const base = getApiBase();
    if (!base) return;
    fetch(`${base}/api/crash-report`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(sig), keepalive: true,
    }).catch(() => {});
  } catch { /* 上报失败绝不打扰用户 */ }
}

/** 装全局兜底：window error / unhandledrejection；桌面端再接主进程转来的签名 */
export function installCrashHandlers(): void {
  const desk: any = (typeof window !== "undefined") ? (window as any).qkDesktop : null;
  const where: "fe" | "desktop" = desk ? "desktop" : "fe";
  try {
    window.addEventListener("error", (ev: ErrorEvent) => {
      if (ev && ev.error) reportCrash(ev.error, where);   // 资源加载失败（无 error 对象）不算崩溃
    });
    window.addEventListener("unhandledrejection", (ev: PromiseRejectionEvent) => {
      const r: any = ev?.reason;
      reportCrash(r instanceof Error ? r : { name: "UnhandledRejection", stack: "" }, where);
    });
    if (desk?.onCrashSig) desk.onCrashSig((sig: any) => reportCrash(sig, "desktop"));
  } catch { /* ignore */ }
}
