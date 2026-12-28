// 的几个接口：拍照认商品 / 现场照片检查 / 销售通话质检 / 使用情况上报预览 / 真凭证验收自检。单独一个文件，不改 api.ts（
// 各路并行·少撞车）。请求头与登录态同 api.ts：X-Session-Token + cookie；401 → 统一登出；失败带 status / detail（界面按
// 三态显示：404＝需要升级服务端 / 其它＝LoadFail / 读到才显示）。
import { authErrorOf, getApiBase, sessionToken } from "./api";

async function call(path: string, init: RequestInit = {}, timeout = 60000): Promise<any> {
  const base = getApiBase();
  if (!base) { const e: any = new Error("no-backend"); e.status = 0; throw e; }
  const headers: Record<string, string> = { ...((init.headers as Record<string, string>) || {}) };
  const tok = sessionToken();
  if (tok) headers["X-Session-Token"] = tok;
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), timeout);
  let r: Response;
  try {
    r = await fetch(`${base}${path}`, { ...init, headers, credentials: "include", signal: ctl.signal });
  } catch {
    const e: any = new Error("network"); e.status = 0; throw e;
  } finally { clearTimeout(timer); }
  const ae = await authErrorOf(r); if (ae) throw ae;
  if (!r.ok) {
    const e: any = new Error(`HTTP ${r.status}`); e.status = r.status;
    try { const b = await r.json(); if (typeof b?.detail === "string") e.detail = b.detail; } catch { /* 没有说明 */ }
    throw e;
  }
  return r.json();
}

function form(file: File, fields: Record<string, string> = {}): RequestInit {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) fd.append(k, v);
  fd.append("file", file, file.name || "file");
  return { method: "POST", body: fd };
}

export type ProductCand = { product_id: string; product_name: string; spec: string; category: string; why: string[] };
export type SiteRule = { id: string; desc: string; result: "pass" | "fail" | "unknown"; evidence: string };
export type CallQaFinding = { speaker: string; start: number | null; kind: string; severity: "high" | "medium" };

export const c10Api = {
  // ── 拍照认商品 / 现场照片检查（第 79 / 81 项的界面）
  visualProduct: (file: File) => call("/api/dashboard/visual/product", form(file), 120000),
  sitePacks: () => call("/api/dashboard/visual/site-packs"),
  siteCheck: (pack: string, file: File) => call("/api/dashboard/visual/site-check", form(file, { pack }), 120000),
  // ── 销售通话质检（整个功能由 FF_CALL_QA 控制·出厂关）
  callQaInfo: () => call("/api/dashboard/callqa/info"),
  callQaUpload: (file: File, consent: boolean, checklist: string) =>
    call("/api/dashboard/callqa/upload", form(file, { consent_confirmed: consent ? "true" : "false", checklist }), 30 * 60 * 1000),
  callQaText: (text: string, consent: boolean, checklist: string[]) =>
    call("/api/dashboard/callqa/analyze", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, consent_confirmed: consent, checklist }) }),
  // ── 使用情况上报：看看会报给服务方什么（只老板·只读）
  beaconPreview: () => call("/api/dashboard/health-beacon/preview"),
  // ── 真凭证上线验收：各平台本机自检（只老板·只读·不发任何对外消息、不连外部服务）
  credCheck: () => call("/api/dashboard/cred-acceptance"),
};
