// （118–127·115）面板的接口（2026-11·后端 poc_pharma/biz_extras 挂的那组路由）。走 api.ts 同一个请求函数（apiRequest）：
// 401 回登录、402 积分不足、428 再验身（写操作包 withReauth）、423 锁定口径完全一致。
import { apiRequest as req, apiUrl, authErrorOf, sessionToken } from "./api";

/** multipart 上传（录音 / 表格）：与 api.ts 同样带会话令牌与 cookie；失败抛 {status, detail}（与 req 同形）。 */
export async function uploadForm(path: string, form: FormData, timeout = 600000): Promise<any> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  try {
    const headers: Record<string, string> = {};
    const tok = sessionToken();
    if (tok) headers["X-Session-Token"] = tok;
    const r = await fetch(apiUrl(path), { method: "POST", body: form, headers, credentials: "include", signal: ctrl.signal });
    const ae = await authErrorOf(r); if (ae) throw ae;   // （小毛病）：401 回登录页 / 402 断供弹拦截层（原来都当普通失败）
    if (!r.ok) {
      const e: any = new Error(`HTTP ${r.status}`); e.status = r.status;
      try { const b = await r.json(); if (typeof b?.detail === "string") e.detail = b.detail; } catch { /* 无 body */ }
      throw e;
    }
    return await r.json();
  } finally { clearTimeout(timer); }
}

export const bizApi = {
  // 118 专项小助手
  assistants: () => req("/api/dashboard/assistants"),
  assistantCreate: (b: any) => req("/api/dashboard/assistants", { method: "POST", body: b }),
  assistantUpdate: (id: number, b: any) => req(`/api/dashboard/assistants/${Number(id)}`, { method: "POST", body: b }),
  assistantStatus: (id: number, status: string) =>
    req(`/api/dashboard/assistants/${Number(id)}/status`, { method: "POST", body: { status } }),
  assistantDelete: (id: number) => req(`/api/dashboard/assistants/${Number(id)}/delete`, { method: "POST", body: {} }),
  assistantAsk: (id: number, message: string, conv = "") =>
    req(`/api/dashboard/assistants/${Number(id)}/ask`, { method: "POST", body: { message, conv }, timeout: 300000 }),
  // 121 线下面谈记录
  meetings: () => req("/api/dashboard/face-meetings"),
  meeting: (id: number) => req(`/api/dashboard/face-meetings/${Number(id)}`),
  meetingUpload: (file: Blob, name: string, customer: string, title: string) => {
    const f = new FormData();
    f.append("file", file, name); f.append("customer", customer); f.append("title", title);
    return uploadForm("/api/dashboard/face-meetings/upload", f);
  },
  meetingSpeakers: (id: number, names: Record<string, string>) =>
    req(`/api/dashboard/face-meetings/${Number(id)}/speakers`, { method: "POST", body: { names } }),
  meetingResummarize: (id: number) =>
    req(`/api/dashboard/face-meetings/${Number(id)}/resummarize`, { method: "POST", body: {}, timeout: 180000 }),
  meetingProposeProfile: (id: number, customer: string, fields: Record<string, string>) =>
    req(`/api/dashboard/face-meetings/${Number(id)}/propose-profile`, { method: "POST", body: { customer, fields } }),
  meetingDelete: (id: number) => req(`/api/dashboard/face-meetings/${Number(id)}/delete`, { method: "POST", body: {} }),
  todos: (done = 0) => req(`/api/dashboard/todos?done=${done ? 1 : 0}`),
  todoDone: (id: number, done = true) => req(`/api/dashboard/todos/${Number(id)}/done`, { method: "POST", body: { done } }),
  // 123 询盘自动评级和分配
  inquiries: (status = "") => req(`/api/dashboard/inquiries${status ? `?status=${encodeURIComponent(status)}` : ""}`),
  inquiryAdd: (b: any) => req("/api/dashboard/inquiries", { method: "POST", body: b }),
  inquiryStatus: (id: number, status: string) => req(`/api/dashboard/inquiries/${Number(id)}/status`, { method: "POST", body: { status } }),
  inquiryAssign: (id: number, user_id: number) => req(`/api/dashboard/inquiries/${Number(id)}/assign`, { method: "POST", body: { user_id } }),
  inquiryDelete: (id: number) => req(`/api/dashboard/inquiries/${Number(id)}/delete`, { method: "POST" }),
  inquiryConfig: () => req("/api/dashboard/inquiries/config"),
  inquiryConfigSave: (b: any) => req("/api/dashboard/inquiries/config", { method: "POST", body: b }),
  // 119 条件触发自动做事
  triggers: () => req("/api/dashboard/triggers"),
  triggerCreate: (b: any) => req("/api/dashboard/triggers", { method: "POST", body: b }),
  triggerUpdate: (id: number, b: any) => req(`/api/dashboard/triggers/${Number(id)}`, { method: "POST", body: b }),
  triggerStatus: (id: number, status: string) => req(`/api/dashboard/triggers/${Number(id)}/status`, { method: "POST", body: { status } }),
  triggerRun: (id: number) => req(`/api/dashboard/triggers/${Number(id)}/run`, { method: "POST", body: {}, timeout: 300000 }),
  triggerDelete: (id: number) => req(`/api/dashboard/triggers/${Number(id)}/delete`, { method: "POST", body: {} }),
  // 120 说一句话生成小应用
  miniApps: () => req("/api/dashboard/mini-apps"),
  miniInbox: () => req("/api/dashboard/mini-apps/inbox"),
  miniCreate: (b: any) => req("/api/dashboard/mini-apps", { method: "POST", body: b }),
  miniDraft: (sentence: string) => req("/api/dashboard/mini-apps/draft", { method: "POST", body: { sentence }, timeout: 120000 }),
  miniUpdate: (id: number, b: any) => req(`/api/dashboard/mini-apps/${Number(id)}`, { method: "POST", body: b }),
  miniStatus: (id: number, status: string) => req(`/api/dashboard/mini-apps/${Number(id)}/status`, { method: "POST", body: { status } }),
  miniDelete: (id: number) => req(`/api/dashboard/mini-apps/${Number(id)}/delete`, { method: "POST", body: {} }),
  miniRecords: (id: number) => req(`/api/dashboard/mini-apps/${Number(id)}/records`),
  miniSubmit: (id: number, values: Record<string, any>) => req(`/api/dashboard/mini-apps/${Number(id)}/records`, { method: "POST", body: { values } }),
  miniDecide: (rid: number, action: string, comment = "") =>
    req(`/api/dashboard/mini-records/${Number(rid)}/decide`, { method: "POST", body: { action, comment } }),
  // 122 会议问题跟踪闭环
  issues: () => req("/api/dashboard/meeting-issues"),
  issueAdd: (text: string) => req("/api/dashboard/meeting-issues", { method: "POST", body: { text } }),
  issuesFromNotes: (title: string, text: string) =>
    req("/api/dashboard/meeting-issues/from-notes", { method: "POST", body: { title, text }, timeout: 120000 }),
  issueAssign: (id: number, user_id: number) => req(`/api/dashboard/meeting-issues/${Number(id)}/assign`, { method: "POST", body: { user_id } }),
  issueResolve: (id: number, note: string) => req(`/api/dashboard/meeting-issues/${Number(id)}/resolve`, { method: "POST", body: { note } }),
  issueReopen: (id: number) => req(`/api/dashboard/meeting-issues/${Number(id)}/reopen`, { method: "POST", body: {} }),
  issueDelete: (id: number) => req(`/api/dashboard/meeting-issues/${Number(id)}/delete`, { method: "POST", body: {} }),
  // 127 客服帮客户预约
  booking: () => req("/api/dashboard/booking"),
  bookingConfig: (b: any) => req("/api/dashboard/booking/config", { method: "POST", body: b }),
  bookingStatus: (id: number, status: string) => req(`/api/dashboard/booking/${Number(id)}/status`, { method: "POST", body: { status } }),
  bookingDelete: (id: number) => req(`/api/dashboard/booking/${Number(id)}/delete`, { method: "POST" }),
  // 124 整理潜在客户名单（只老板·出厂关）
  prospects: () => req("/api/dashboard/prospects"),
  prospectsImport: (text: string, source = "") => req("/api/dashboard/prospects/import", { method: "POST", body: { text, source }, timeout: 60000 }),
  prospectsSearch: (b: { industry: string; region: string; size: string }) =>
    req("/api/dashboard/prospects/search", { method: "POST", body: b, timeout: 180000 }),
  prospectDelete: (id: number) => req(`/api/dashboard/prospects/${Number(id)}/delete`, { method: "POST", body: {} }),
  prospectsClear: () => req("/api/dashboard/prospects/clear", { method: "POST", body: {} }),
};
