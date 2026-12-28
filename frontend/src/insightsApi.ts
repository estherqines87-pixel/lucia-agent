// ERP 之上的经营增值：「经营提醒」页（异常 / 补货 / 应收 / 比价 + 催收起草）与「凭证草稿」页的请求。走 api.ts 同一个请
// 求函数（apiRequest：401 回登录、402 积分不足、428 再验身、423 锁定口径一致）；上传走 bizApi 的 uploadForm。只提建议、
// 只起草：这里没有任何下单、改价、写会计软件的请求。
import { apiRequest as req } from "./api";
import { uploadForm } from "./bizApi";

const enc = encodeURIComponent;

export const insightsApi = {
  overview: (): Promise<any> => req("/api/dashboard/insights/overview", { retries: 0 }),
  run: (): Promise<any> => req("/api/dashboard/insights/run", { method: "POST", body: {} }),
  alertStatus: (id: number, status: string): Promise<any> =>
    req(`/api/dashboard/insights/alerts/${Number(id)}/status`, { method: "POST", body: { status } }),
  config: (): Promise<any> => req("/api/dashboard/insights/config", { retries: 0 }),
  configSave: (params: Record<string, number | null>): Promise<any> =>
    req("/api/dashboard/insights/config", { method: "POST", body: { params } }),
  importFile: (dataset: string, file: File, dateFormat = "auto"): Promise<any> => {
    const fd = new FormData();
    fd.append("dataset", dataset);
    fd.append("date_format", dateFormat);   // D2-4：auto / dmy / mdy（与进销存导入同一处实现）
    fd.append("file", file, file.name || "export.xlsx");
    return uploadForm("/api/dashboard/insights/import", fd, 120000);
  },
  importDelete: (id: number): Promise<any> => req(`/api/dashboard/insights/imports/${Number(id)}/delete`, { method: "POST", body: {} }),
  // 催收：起草（AI·按积分）→ 改 → 确认卡 → 发送 / 自己发后标记 / 放弃
  dunningDraft: (customer_key: string, lang: string): Promise<any> =>
    req("/api/dashboard/insights/dunning/draft", { method: "POST", body: { customer_key, lang }, timeout: 90000 }),
  dunningGet: (id: number): Promise<any> => req(`/api/dashboard/insights/dunning/${Number(id)}`, { retries: 0 }),
  dunningEdit: (id: number, subject: string, text: string): Promise<any> =>
    req(`/api/dashboard/insights/dunning/${Number(id)}/edit`, { method: "POST", body: { subject, text } }),
  dunningPreview: (id: number, to: string): Promise<any> =>
    req(`/api/dashboard/insights/dunning/${Number(id)}/preview`, { method: "POST", body: { to } }),
  dunningSend: (id: number, to: string, token: string): Promise<any> =>
    req(`/api/dashboard/insights/dunning/${Number(id)}/send`, { method: "POST", body: { to, token }, timeout: 60000 }),
  dunningMarkSent: (id: number): Promise<any> => req(`/api/dashboard/insights/dunning/${Number(id)}/mark-sent`, { method: "POST", body: {} }),
  dunningDiscard: (id: number): Promise<any> => req(`/api/dashboard/insights/dunning/${Number(id)}/discard`, { method: "POST", body: {} }),
  // 凭证草稿（能力「凭证起草」·只起草不记账·导出文件给会计导入）
  vouchers: (status = ""): Promise<any> => req(`/api/dashboard/vouchers?status=${enc(status)}`, { retries: 0 }),
  voucherDraft: (sources: string[], since: string, until: string): Promise<any> =>
    req("/api/dashboard/vouchers/draft", { method: "POST", body: { sources, since, until }, timeout: 120000 }),
  voucherEdit: (id: number, lines: any[], summary: string): Promise<any> =>
    req(`/api/dashboard/vouchers/item/${Number(id)}/edit`, { method: "POST", body: { lines, summary } }),
  voucherDiscard: (id: number): Promise<any> => req(`/api/dashboard/vouchers/item/${Number(id)}/discard`, { method: "POST", body: {} }),
  voucherSuggest: (ids: number[]): Promise<any> => req("/api/dashboard/vouchers/suggest", { method: "POST", body: { ids }, timeout: 120000 }),
  voucherExport: (ids: number[], fmt: string): Promise<any> => req("/api/dashboard/vouchers/export", { method: "POST", body: { ids, fmt } }),
  voucherConfig: (body: any): Promise<any> => req("/api/dashboard/vouchers/config", { method: "POST", body }),
};

/** 把导出接口回的 base64 文件交给浏览器下载（不经任何第三方）。 */
export function saveExport(res: { filename?: string; mime?: string; content_b64?: string }): boolean {
  if (!res?.content_b64 || !res.filename) return false;
  const bin = atob(res.content_b64);
  const buf = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i);
  const url = URL.createObjectURL(new Blob([buf], { type: res.mime || "application/octet-stream" }));
  const a = document.createElement("a");
  a.href = url; a.download = res.filename; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return true;
}
