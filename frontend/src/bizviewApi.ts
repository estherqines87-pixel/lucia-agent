// 业务全景各块的接口：走 api.ts 的通用请求（同一套会话 / 402 / 428 / 重试处理）；写规矩 / 改主体汇率要再验身。
import { apiReq, withReauth } from "./api";

const q = (o: Record<string, any>) => {
  const s = new URLSearchParams();
  Object.entries(o).forEach(([k, v]) => { if (v !== undefined && v !== null && v !== "") s.set(k, String(v)); });
  const x = s.toString();
  return x ? `?${x}` : "";
};

export const bvApi = {
  meta: () => apiReq("/api/dashboard/bizview/meta", { retries: 0 }),
  search: (qs: string, kind = "", legalEntity = "", limit = 30) =>
    apiReq(`/api/dashboard/bizview/search${q({ q: qs, kind, legal_entity: legalEntity, limit })}`, { retries: 0 }),
  entity: (id: number, legalEntity = "") => apiReq(`/api/dashboard/bizview/entity/${Number(id)}${q({ legal_entity: legalEntity })}`, { retries: 0 }),
  pending: (status = "pending") => apiReq(`/api/dashboard/bizview/pending${q({ status })}`, { retries: 0 }),
  decide: (id: number, action: "merge" | "split") => apiReq("/api/dashboard/bizview/pending", { method: "POST", body: { id, action } }),
  unmerge: (entityId: number) => apiReq("/api/dashboard/bizview/pending", { method: "POST", body: { action: "unmerge", entity_id: entityId } }),
  rules: () => apiReq("/api/dashboard/bizview/rules", { retries: 0 }),
  addRule: (rule: Record<string, any>) => withReauth(() => apiReq("/api/dashboard/bizview/rules", { method: "POST", body: { action: "add", rule } })),
  disableRule: (id: number) => withReauth(() => apiReq("/api/dashboard/bizview/rules", { method: "POST", body: { action: "disable", id } })),
  settings: () => apiReq("/api/dashboard/bizview/settings", { retries: 0 }),
  saveSettings: (settings: Record<string, any>) =>
    withReauth(() => apiReq("/api/dashboard/bizview/settings", { method: "POST", body: { settings } })),
  // CRM 负责人对到本系统账号：看与绑 = 老板 + 经理（uid 空 = 取消绑定）
  ownerMap: () => apiReq("/api/dashboard/bizview/owner-map", { retries: 0 }),
  // 绑定 / 指定负责人 = 让一个账号看到客户的金额，属于改权限 → 后端要求最近 10 分钟内验过身，这里统一包 withReauth（被拦
  // → 弹一次小框 → 验过自动重放一次）。
  bindOwner: (source: string, owner: string, uid: number | null) =>
    withReauth(() => apiReq("/api/dashboard/bizview/owner-map", { method: "POST", body: { source, owner, uid } })),
  // 确认「待确认的负责人」= 指定这位客户的负责人：老板 + 经理。客户详情里「负责人」一行的指定 / 换一位 / 取消指定也用这一
  // 个：ownerUid 传 0 = 取消指定（后端把 0 与空都当成「取消」·回到自动认的口径）。没有另加封装，接口还是这一条。
  setOwner: (entityId: number, ownerUid: number) =>
    withReauth(() => apiReq(`/api/dashboard/bizview/entity/${Number(entityId)}/owner`, { method: "POST", body: { owner_uid: Number(ownerUid) } })),
  // 分组确认里第二位起用这一个：同一条接口、不经 withReauth——第一位已经验过身，10 分钟内不会再被拦；
  // 窗口刚好过了就让 428 原样抛给循环（按「没确认成」停下），不在循环中间反复弹框。
  setOwnerNoAsk: (entityId: number, ownerUid: number) =>
    apiReq(`/api/dashboard/bizview/entity/${Number(entityId)}/owner`, { method: "POST", body: { owner_uid: Number(ownerUid) } }),
  evidence: (id: number, body: { step: string; doc_kind: string; date?: string; note?: string }) =>
    apiReq(`/api/dashboard/bizview/entity/${Number(id)}/evidence`, { method: "POST", body }),
};
