// 商业化与客户成功：在线充值 / 申请开票 / 工单 / 帮助中心 / AI 同事月度报告的前端请求。与 api.ts 共用同一个 req（会话头、
// 402 分型、428 再验身）；类型先手写（合并后统一导 OpenAPI）。
import { apiReq as req, withReauth } from "./api";

export type PayChannel = { channel: string; label: string; region: "cn" | "intl"; currencies: string[]; kind: string; available: boolean };
export type PayPackage = { package_id: string; currency: string; amount_minor: number; amount_text: string; points: number };
export type PayOrder = { order_no: string; channel: string; status: string; currency: string; amount_minor: number;
  amount_text: string; points: number; created_at?: string; paid_at?: string; refunded_points?: number };

// D5（C7）：按公司所在国家 / 地区只给当地货币。region_open=false＝这个地区还没开放；need_region＝还不知道在哪个国家 / 地区（先选）。
// 旧版服务端不回这些键 → 与原来一样显示。
export type PayRegion = { code: string; currency: string; name?: string };
export type PayOptions = { enabled: boolean; channels: PayChannel[]; packages: PayPackage[]; note?: string;
  region?: string; region_name?: string; currency?: string; region_open?: boolean; need_region?: boolean; regions?: PayRegion[] };

const enc = encodeURIComponent;

export const commerceApi = {
  // 在线充值（只老板）
  payChannels: (): Promise<PayOptions> => req("/api/dashboard/pay/channels", { retries: 0 }),
  // D5（C7）
  paySetRegion: (region: string): Promise<{ ok: boolean; region: string; region_name?: string }> =>
    withReauth(() => req("/api/dashboard/pay/region", { method: "POST", body: { region } })),
  payCreate: (package_id: string, channel: string, currency: string): Promise<any> =>
    req("/api/dashboard/pay/orders", { method: "POST", body: { package_id, channel, currency }, timeout: 25000 }),
  payOrders: (): Promise<{ orders: PayOrder[]; outdated?: boolean }> => req("/api/dashboard/pay/orders", { retries: 0 }),
  payOrder: (no: string): Promise<PayOrder> => req(`/api/dashboard/pay/orders/${enc(no)}`, { retries: 0 }),
  // 申请开票（只老板）
  invoiceList: (): Promise<{ invoices: any[]; outdated?: boolean }> => req("/api/dashboard/invoices", { retries: 0 }),
  invoiceRequest: (body: any): Promise<any> =>
    withReauth(() => req("/api/dashboard/invoices", { method: "POST", body })),
  invoiceProfileGet: (): Promise<any> => req("/api/dashboard/invoice-profile", { retries: 0 }),
  invoiceProfileSave: (body: any): Promise<any> => req("/api/dashboard/invoice-profile", { method: "POST", body }),
  // 工单（人人可提；老板 / 经理看全公司，员工看自己的）
  ticketList: (): Promise<{ tickets: any[]; outdated?: boolean; scope?: string }> => req("/api/dashboard/tickets", { retries: 0 }),
  ticketGet: (id: string): Promise<any> => req(`/api/dashboard/tickets/${enc(id)}`, { retries: 0 }),
  ticketCreate: (body: { title: string; category: string; text: string; priority?: string }): Promise<any> =>
    req("/api/dashboard/tickets", { method: "POST", body }),
  ticketReply: (id: string, text: string): Promise<any> =>
    req(`/api/dashboard/tickets/${enc(id)}/reply`, { method: "POST", body: { text } }),
  ticketClose: (id: string, solved: boolean): Promise<any> =>
    req(`/api/dashboard/tickets/${enc(id)}/close`, { method: "POST", body: { solved } }),
  // 帮助中心（人人可看）
  helpList: (lang: string, q = ""): Promise<{ articles: any[]; source?: string }> =>
    req(`/api/dashboard/help?lang=${enc(lang)}&q=${enc(q)}`, { retries: 0 }),
  helpGet: (id: string, lang: string): Promise<any> => req(`/api/dashboard/help/${enc(id)}?lang=${enc(lang)}`, { retries: 0 }),
  helpVote: (id: string, useful: boolean): Promise<any> =>
    req(`/api/dashboard/help/${enc(id)}/vote`, { method: "POST", body: { useful } }),
  // AI 同事月度表现报告（老板 / 经理）
  aiReport: (month: string): Promise<any> => req(`/api/dashboard/ai-report?month=${enc(month)}`, { retries: 0 }),
};
