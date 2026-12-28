// 「隔离区与演练」各面板的接口：查毒记录 / 演示企业 / 规则试算 / 试验场 / 以某人视角 / 成本估算 /群发·知识库·渠道预演 /
// 退订演练 / 隔离区状态 / 攻防演练 / 流程试跑。全部走 api.ts 的通用请求（同一套会话与错误分型）。
import { apiReq, withReauth } from "./api";

const q = (o: Record<string, any>) => {
  const s = new URLSearchParams();
  Object.entries(o).forEach(([k, v]) => { if (v !== undefined && v !== null && v !== "") s.set(k, String(v)); });
  const x = s.toString();
  return x ? `?${x}` : "";
};

export const iso = {
  // 查毒
  scanStatus: () => apiReq("/api/dashboard/file-scan/status", { retries: 0 }),
  scanRecords: (scope = "all", limit = 100) => apiReq(`/api/dashboard/file-scan/records${q({ scope, limit })}`, { retries: 0 }),
  // 演示 / 练习企业（老板只读）
  demoMine: () => apiReq("/api/dashboard/demo-enterprises", { retries: 0 }),
  // 规则试算（只读）
  ruleOptions: () => apiReq("/api/dashboard/rules/options", { retries: 0 }),
  ruleSimulate: (changes: any[], days = 30) => apiReq("/api/dashboard/rules/simulate", { method: "POST", body: { changes, days }, timeout: 60000 }),
  // 以某人的视角看（只读）
  viewAsUsers: () => apiReq("/api/dashboard/view-as", { retries: 0 }),
  viewAs: (userId: number) => apiReq(`/api/dashboard/view-as?user_id=${Number(userId)}`, { retries: 0 }),
  // 开功能前算成本
  costEstimate: (feature: string) => apiReq(`/api/dashboard/cost-estimate${q({ feature })}`, { retries: 0, timeout: 8000 }),
  costEstimateAll: () => apiReq("/api/dashboard/cost-estimate/all", { retries: 0 }),
  // 群发预演 / 知识库影响预演（只读·不调用 AI）
  previewBroadcast: (kind: string, template: string, sample = 3) =>
    apiReq("/api/dashboard/preview/broadcast", { method: "POST", body: { kind, template, sample }, timeout: 30000 }),
  previewKbImpact: (name: string, text: string, questions: string[], sensitivity = "internal") =>
    apiReq("/api/dashboard/preview/kb-impact", { method: "POST", body: { name, text, questions, sensitivity }, timeout: 120000, retries: 0 }),
  // 渠道试运行（正式上线要再验身）
  channelTrial: () => apiReq("/api/dashboard/channel-trial", { retries: 0 }),
  // 重新试运行会让真客户暂时收不到回复 → 后端要再验身，这里统一包 withReauth（旧后端不要求再验身＝照常一次过）
  channelTrialStart: (channel: string) => withReauth(() => apiReq("/api/dashboard/channel-trial", { method: "POST", body: { channel, on: true } })),
  channelTrialCode: (channel: string) => apiReq("/api/dashboard/channel-trial/code", { method: "POST", body: { channel } }),
  channelGoLive: (channel: string) => withReauth(() => apiReq("/api/dashboard/channel-trial/go-live", { method: "POST", body: { channel } })),
  // 客户退订演练（老板：删除预演·只读）+ 演练记录（退订 / 攻防 / 流程试跑共用）
  exitPlan: () => apiReq("/api/dashboard/exit-drill/plan", { retries: 0, timeout: 60000 }),
  drills: (kind = "", limit = 30) => apiReq(`/api/dashboard/drills${q({ kind, limit })}`, { retries: 0 }),
  // 隔离区状态（系统页）
  zones: () => apiReq("/api/dashboard/zones", { retries: 0, timeout: 15000 }),
  // 常设攻防演练（规则探针·不扣积分）
  attackDrillRun: () => apiReq("/api/dashboard/attack-drill/run", { method: "POST", body: {}, timeout: 60000, retries: 0 }),
  // 文件服务器更多来源（NAS·WebDAV / SharePoint / 钉钉网盘·写要再验身）
  mcpSources: () => apiReq("/api/dashboard/mcp/sources", { retries: 0 }),
  mcpSourceSave: (kind: string, config: Record<string, string>) =>
    withReauth(() => apiReq(`/api/dashboard/mcp/sources/${encodeURIComponent(kind)}`, { method: "POST", body: { config } })),
  mcpSourceClear: (kind: string) => withReauth(() => apiReq(`/api/dashboard/mcp/sources/${encodeURIComponent(kind)}/clear`, { method: "POST", body: {} })),
  // 自动化流程试跑（假单子·不写真数据）
  flowTemplates: () => apiReq("/api/dashboard/flow-trial/templates", { retries: 0 }),
  flowTrialRun: (template: string, scenario: Record<string, boolean>, confirm_manual: boolean) =>
    apiReq("/api/dashboard/flow-trial/run", { method: "POST", body: { template, scenario, confirm_manual }, timeout: 30000 }),
  // 试验场（试问按积分扣·只读工具闸）
  trialInfo: () => apiReq("/api/dashboard/trial/info", { retries: 0 }),
  trialAsk: (question: string, drafts: any[], agent: string) =>
    apiReq("/api/dashboard/trial/ask", { method: "POST", body: { question, drafts, agent }, timeout: 330000, retries: 0 }),
};

export { q as isoQuery, withReauth };
