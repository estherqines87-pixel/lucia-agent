// 单据 / 表格识别的接口。单独一个文件，不改 api.ts（并行·少撞车）。请求头与登录态同 api.ts：X-Session-Token + cookie；
// 401 → 统一登出；失败带 status / detail（界面按三态显示）。
import { authErrorOf, getApiBase, sessionToken } from "./api";

export type DocField = { key: string; label: string; kind: string; required: boolean; value: string;
  status: "ok" | "check" | "missing"; why: string; masked?: boolean; edited?: boolean; confirmed?: boolean };
export type DocCell = { key: string; label: string; kind: string; value: string; status: string; why: string; masked?: boolean };
export type DocResult = { doc_type: string; label: string; fields: DocField[]; items: Array<{ cells: DocCell[] }>;
  handwritten: boolean; check: number; missing_required: number; rx_masked?: number };
export type DocRecord = { id: number; doc_type: string; label: string; status: string; engine: string; check: number;
  ledger: string; source: string; created_at: string; decided_at: string; readable: boolean;
  result?: DocResult; notes?: string[]; preview_png_b64?: string };
export type DocType = { key: string; label: string; ledger: string;
  fields: Array<{ key: string; label: string; kind: string; required: boolean }>; items: Array<{ key: string; label: string; kind: string }> };

async function call(path: string, init: RequestInit = {}, timeout = 30000): Promise<any> {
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
  } catch (err: any) {
    const e: any = new Error("network"); e.status = 0; throw e;
  } finally { clearTimeout(timer); }
  const ae = await authErrorOf(r); if (ae) throw ae;   // （小毛病）：401 回登录页 / 402 断供弹全屏拦截层（原来 402 当普通失败）
  if (!r.ok) {
    const e: any = new Error(`HTTP ${r.status}`); e.status = r.status;
    try { const b = await r.json(); if (typeof b?.detail === "string") e.detail = b.detail; } catch { /* 没有说明 */ }
    throw e;
  }
  return r.json();
}

const json = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body), headers: { "Content-Type": "application/json" } });

export const docApi = {
  types: (): Promise<{ types: DocType[]; enabled: boolean }> => call("/api/dashboard/doc/types"),
  list: (status = "pending"): Promise<{ items: DocRecord[] }> => call(`/api/dashboard/doc/records?status=${encodeURIComponent(status)}&limit=50`),
  get: (id: number): Promise<DocRecord> => call(`/api/dashboard/doc/records/${id}`),
  extract: (file: File, docType: string, handwriting: boolean): Promise<DocRecord> => {
    const fd = new FormData();
    fd.append("file", file, file.name);
    fd.append("doc_type", docType);
    fd.append("handwriting", handwriting ? "true" : "false");
    return call("/api/dashboard/doc/extract", { method: "POST", body: fd }, 15 * 60 * 1000);   // 第一次要加载本机模型
  },
  confirm: (id: number, body: { edits: Record<string, string>; confirmed: string[]; items: string[][] | null }) =>
    call(`/api/dashboard/doc/records/${id}/confirm`, json(body), 60000),
  discard: (id: number) => call(`/api/dashboard/doc/records/${id}/discard`, json({})),
};
