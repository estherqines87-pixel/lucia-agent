// 「设置 → 开放接口」的接口（只老板）：钥匙列表 / 新建 / 作废 / 轮换 / 改名 / 用量 / 产品内说明。建 / 作废 / 轮换是高危
// 操作：后端要求最近 10 分钟验过身，withReauth 统一弹框重放。后端 poc_pharma/open_api_admin.py。
import { apiReq, withReauth } from "./api";

export type OpenApiKeyBody = {
  name: string; subject_uid?: number; scopes: string[]; per_min?: number; per_day?: number;
  ip_allow?: string[]; expires_days?: number | null;
};

export const openApi = {
  overview: () => apiReq("/api/dashboard/open-api", { retries: 0 }),
  usage: (days = 7) => apiReq(`/api/dashboard/open-api/usage?days=${Number(days)}`, { retries: 0 }),
  docs: (lang: string) => apiReq(`/api/dashboard/open-api/docs?lang=${encodeURIComponent(lang)}`, { retries: 0 }),
  create: (b: OpenApiKeyBody) => withReauth(() => apiReq("/api/dashboard/open-api/keys", { method: "POST", body: b })),
  revoke: (keyId: string) =>
    withReauth(() => apiReq(`/api/dashboard/open-api/keys/${encodeURIComponent(keyId)}/revoke`, { method: "POST", body: {} })),
  rotate: (keyId: string, graceHours: number) =>
    withReauth(() => apiReq(`/api/dashboard/open-api/keys/${encodeURIComponent(keyId)}/rotate`,
      { method: "POST", body: { grace_hours: graceHours } })),
  rename: (keyId: string, name: string) =>
    apiReq(`/api/dashboard/open-api/keys/${encodeURIComponent(keyId)}/rename`, { method: "POST", body: { name } }),
};
