// 长期目标·老板面板（前端半场）+ 配置来源视图（前端半场）。两壳共享组件（RichText 双壳同步同款惯例）：
// ModuleDetail/LiquidModules 各自传调色板，功能一比一只换外观。全部动作走后端权威接口；错误 toast 人话。
import { useEffect, useState } from "react";
import { api, hasBackend } from "./api";
import { t, td } from "./i18n";
import { groupByDay, hm, person, QsDay, toDate } from "./listKit";   // 列表页统一做法

type Palette = { INK: string; INK2: string; INK3: string; LINE: string; GREEN: string; RED: string; ACC: string };
type Props = { C: Palette; toast: (m: string) => void; demo?: boolean };

const ST_CN: Record<string, [string, "g" | "r" | "n"]> = {
  active: ["追目标中", "g"], paused: ["已暂停", "n"], blocked: ["卡住了", "r"],
  budget_limited: ["预算已用完", "r"], complete: ["已完成", "g"],
};

export function GoalsPanel({ C, toast, demo }: Props) {
  const [data, setData] = useState<any>(null);
  const [agent, setAgent] = useState("sales");
  const [obj, setObj] = useState("");
  const [budget, setBudget] = useState("");
  const [busy, setBusy] = useState("");
  const [budgetFor, setBudgetFor] = useState<number | null>(null);
  const [budgetVal, setBudgetVal] = useState("");

  const reload = async () => {
    if (!hasBackend() || demo) return;
    try { setData(await api.goalsList()); } catch { /* 旧后端无此端点：整块隐藏 */ }
  };
  useEffect(() => { reload(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);
  if (demo || !data) return null;   // 演示态/旧后端不渲染

  const names: Record<string, string> = data.agent_names || {};
  const goals: any[] = data.goals || [];
  const open = goals.filter((g) => g.status !== "complete");

  const create = async () => {
    const o = obj.trim();
    if (!o) return toast(t("先把目标内容写清楚"));
    setBusy("create");
    try {
      await api.goalsCreate(agent, o, budget ? parseInt(budget, 10) : undefined);
      setObj(""); setBudget(""); toast(t("目标已下达")); await reload();
    } catch (e: any) { toast(String(e?.detail || t("下达失败，请重试"))); } finally { setBusy(""); }
  };
  const act = async (gid: number, action: "pause" | "resume" | "budget", pb?: number) => {
    setBusy(`${action}${gid}`);
    try { await api.goalsAction(gid, action, pb); setBudgetFor(null); await reload(); }
    catch (e: any) { toast(String(e?.detail || t("操作失败，请重试"))); } finally { setBusy(""); }
  };
  // 五条标准：次要动作=文字链接（不再一排描边胶囊）；「下达目标」是本区唯一实心按钮
  const btn = (label: string, on: () => void, key: string) => (
    <span onClick={busy ? undefined : on} style={{ cursor: "pointer", fontSize: 12.5, fontWeight: 600,
      color: C.ACC, padding: "2px 2px", opacity: busy === key ? 0.5 : 1, flex: "0 0 auto" }}>{label}</span>
  );

  return (
    <div>
      {!data.enabled && (
        <div style={{ fontSize: 12.5, color: C.INK3, padding: "8px 2px", lineHeight: 1.6 }}>
          {t("长期目标续跑当前未开启——可先下达目标，开启后每半小时自动推进")}
        </div>)}
      {!open.length && (
        <div style={{ fontSize: 12.5, color: C.INK3, padding: "8px 2px" }}>
          {t("还没有进行中的长期目标 · 给某位 AI 同事下达一个跨天跟到底的任务试试")}
        </div>)}
      {open.map((g) => {
        const [scn, tone] = ST_CN[g.status] || [g.status, "n"];
        const col = tone === "g" ? C.GREEN : tone === "r" ? C.RED : C.INK3;
        return (
          <div key={g.goal_id} style={{ padding: "9px 0", borderBottom: `1px solid ${C.LINE}` }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <span style={{ fontSize: 13, fontWeight: 700, color: C.INK }}>{names[g.agent] || g.agent}</span>
              <span style={{ fontSize: 12.5, color: col, fontWeight: 600 }}>{t(scn)}</span>
              <span style={{ fontSize: 12.5, color: C.INK3 }}>
                {t("已投入")} {g.turns_used} {t("轮")} · {g.points_used}/{g.points_budget} {t("积分")}</span>
              <span style={{ flex: 1 }} />
              {g.status === "active" && btn(t("暂停"), () => act(g.goal_id, "pause"), `pause${g.goal_id}`)}
              {(g.status === "paused" || g.status === "blocked") && btn(t("恢复"), () => act(g.goal_id, "resume"), `resume${g.goal_id}`)}
              {btn(t("调预算"), () => { setBudgetFor(budgetFor === g.goal_id ? null : g.goal_id); setBudgetVal(String(g.points_budget)); }, `b${g.goal_id}`)}
            </div>
            <div style={{ fontSize: 13, color: C.INK2, marginTop: 4, lineHeight: 1.55 }}>{g.objective}</div>
            {!!g.note && <div style={{ fontSize: 12.5, color: col, marginTop: 3 }}>{td(g.note)}</div>}
            {budgetFor === g.goal_id && (
              <div style={{ display: "flex", gap: 8, marginTop: 6, alignItems: "center" }}>
                <input value={budgetVal} onChange={(e) => setBudgetVal(e.target.value.replace(/\D/g, ""))}
                  style={{ width: 110, fontSize: 12.5, padding: "5px 8px", border: `1px solid ${C.LINE}`, borderRadius: 8, background: "transparent", color: C.INK }} />
                {btn(t("确定"), () => act(g.goal_id, "budget", parseInt(budgetVal || "0", 10)), `budget${g.goal_id}`)}
              </div>)}
          </div>
        );
      })}
      <div style={{ marginTop: 10, display: "flex", flexDirection: "column", gap: 8 }}>
        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
          <select value={agent} onChange={(e) => setAgent(e.target.value)}
            style={{ fontSize: 12.5, padding: "6px 8px", border: `1px solid ${C.LINE}`, borderRadius: 8, background: "transparent", color: C.INK }}>
            {(data.agents || []).map((a: string) => <option key={a} value={a}>{names[a] || a}</option>)}
          </select>
          <input placeholder={t("积分预算（默认 ") + (data.default_budget || 5000) + t("）")}
            value={budget} onChange={(e) => setBudget(e.target.value.replace(/\D/g, ""))}
            style={{ width: 170, fontSize: 12.5, padding: "6px 8px", border: `1px solid ${C.LINE}`, borderRadius: 8, background: "transparent", color: C.INK }} />
        </div>
        <textarea value={obj} onChange={(e) => setObj(e.target.value)} rows={2}
          placeholder={t("目标内容：要达成什么、到什么程度（例：把本月新增客户逐个跟进到成交或明确拒绝）")}
          style={{ fontSize: 12.5, padding: "8px 10px", border: `1px solid ${C.LINE}`, borderRadius: 10, background: "transparent", color: C.INK, resize: "vertical" }} />
        <span onClick={busy ? undefined : create} className="qk-pri" role="button" style={{ alignSelf: "flex-start", cursor: "pointer",
          fontSize: 13, fontWeight: 700, color: "#fff", background: C.ACC, borderRadius: 8,
          padding: "7px 16px", opacity: busy === "create" ? 0.6 : 1 }}>
          {busy === "create" ? t("下达中…") : t("下达目标")}
        </span>
      </div>
    </div>
  );
}

// 开关名给老板看中文（客户可见面不出 FF_ 键名·五条标准②）；名单与 runtime_flags.TOGGLEABLE 对齐，快速判断各落点与
// judge_slots.SLOT_CATALOG 同名；对不上的一律「其它开关」
const FLAG_CN: Record<string, string> = {
  FF_RBAC: "权限管控", FF_CHAT_BOUNDARY: "员工聊天边界", FF_SUBAGENTS: "子助手协作", FF_REVIEWER: "输出审查员",
  FF_TOOL_RISK: "高危操作管控", FF_CONTEXT_SQUEEZE: "长对话上下文压缩", FF_AUTO_MEMORY: "自动记忆",
  FF_ACTIVITY_LOG: "员工活跃度记录", FF_MONITOR_ALERTS: "监控异常告警", FF_LOOSE_ENDS: "遗漏巡检",
  FF_TEAM_PULSE: "白天动态", FF_TEAM_FEED: "办成事播报", FF_SECRETARY_REPORT: "秘书主动汇报",
  FF_MORNING_STANDUP: "早会互聊", FF_GOALS: "长期目标续跑", FF_BG_YIELD: "积分偏低时后台任务让路",
  FF_JEV: "快速判断（总开关）", FF_CLOCK_CONTEXT: "告诉 AI 今天几号",
  FF_KB_VISION_LOCAL: "本机识图（资料不出本机）", FF_KB_VISION: "资料云端看图（更强·资料会发到云端）",
  FF_KB_CONTEXT: "资料段落背景",
  FF_TRUSTED_DEVICES: "要求使用受信任的设备（全员）",
  FF_REQUIRE_2FA_BOSS: "要求管理人员开启二次验证",
  // 多模态识别
  FF_DOC_VISION: "单据与表格识别", FF_PUBLISH_REDACT: "对外发布前自动打码", FF_DIARIZE: "会议录音分人",
  FF_VOICE_REPLY: "AI 用语音回答", FF_PHOTO_HINT: "上传时提醒重拍",
  FF_ISOLATION_CENTER: "隔离与演练（试算 / 预演 / 以某人视角）", FF_TRIAL_BENCH: "AI 同事调教试验场", FF_ATTACK_DRILL: "常设攻防演练",
  // TOGGLEABLE 里另有 41 个开关这里没登记 → 配置来源面板一律显示「其它开关」。名字与界面 / 对话里改开关的叫法一致
  FF_CONTENT_LOCAL_FIRST: "素材本地优先（原片留在员工电脑）", FF_WEB_LOOKUP: "联网查询", FF_THINKING: "先想再答",
  FF_COMPUTE_SANDBOX: "写程序算数", FF_COMPUTE_MATERIALS: "拿以前的文件来算", FF_COMPUTE_KB: "拿知识库资料来算",
  FF_AMOUNT_IN_WORDS: "金额大写", FF_COMPUTE_ALERTS: "计算异常提醒老板", FF_COMPUTE_INSIGHTS: "计算结论共享给同事",
  FF_COMPUTE_REPORT: "计算出报告", FF_COMPUTE_LEDGER: "计算结果写回台账", FF_COMPUTE_IM: "私聊里也能写程序算数",
  FF_COMPUTE_SCHEDULE: "定时重算", FF_COMPUTE_MASK_DEFAULT: "导出的表默认打码", FF_DATA_SNAPSHOTS: "定期数据快照",
  FF_DINGTALK: "钉钉", FF_IM_MORE: "LINE / Zalo / Slack / Teams", FF_EMAIL_CHANNEL: "邮件通道", FF_WECOM_SIDEBAR: "企业微信聊天侧边栏",
  FF_LOGISTICS: "物流查询", FF_SMS: "短信渠道", FF_ECOM_SYNC: "电商订单", FF_PAY_RECON: "收款对账", FF_CRM_CONNECT: "CRM 连接",
  FF_UNIFIED_SEARCH: "全局搜索", FF_KB_MEDIA_INDEX: "音视频时间索引", FF_RECOG_LEARN: "识别越用越准",
  FF_VISUAL_SEARCH: "以图搜图 / 拍照认商品", FF_ASR_DIALECTS: "更多方言识别", FF_CALL_QA: "销售通话质检",
  FF_ERP_IMPORT: "进销存 / 财务软件导出预览", FF_AI_MONTHLY_REPORT: "AI 同事月报", FF_HEALTH_BEACON: "使用情况上报", FF_UI_ERROR_REPORT: "界面出错上报",
  FF_SUPPORT: "工单与帮助中心", FF_CUSTOM_ASSISTANTS: "专项小助手", FF_FACE_MEETING: "线下面谈", FF_INQUIRY_ROUTING: "询盘自动分配",
  FF_AUTO_TRIGGERS: "自动触发", FF_MINI_APPS: "小应用", FF_MEETING_ISSUES: "会议问题跟踪", FF_BOOKING: "预约",
  FF_PROSPECTS: "潜在客户名单",
  FF_AGENT_STOREFRONT: "AI 买家前台",
  FF_BIZVIEW_ASK_CUSTOMER: "信息不一致时请客户确认", FF_BIZVIEW_TRUST_HINTS: "来源可信度建议",
  FF_BIZVIEW: "业务全景",
  FF_BIZVIEW_STAFF_MONEY: "员工看自己负责客户的金额",
  FF_BIZ_FACTS: "客户对话事实整理",
  FF_MEMORY_BIZ_PRACTICE: "业务做法交老板处理", FF_MEMORY_SKIP_WATCH: "跳过流程计入行为监控", FF_MEMORY_RULE_CONFLICT: "记忆与公司规矩冲突提醒",
  FF_FIELD_MAP_SUGGEST: "字段映射建议", FF_DATA_HEALTH: "数据质量体检",   // 数据中枢
  FF_BIZ_INSIGHTS: "经营提醒", FF_VOUCHER_DRAFT: "凭证起草", FF_DUNNING_AUTO_SEND: "自动发送催收消息",
  FF_OPEN_API: "开放接口", FF_MCP_SERVER: "AI 工具接入",
};
const JUDGE_CN: Record<string, string> = {
  RISK: "风控第二道眼", PRECHECK: "回复预检", INJECTION: "可疑指令识别", SUPERSEDE: "资料新旧判断",
  DEPOSIT: "经验预筛", ALERT: "告警分级", TRIAGE: "群消息分派", KEFU: "客服垃圾过滤", KB: "知识库够不够答",
  MEMORY: "记忆价值与捞回", RESUME: "简历前置", RPA: "飞书配置判断",
  REDLINE_SUGGEST: "红线品类建议", SELFTEST: "知识库自测判题",
};
const flagName = (k: string): string => {
  const s = String(k || "");
  if (FLAG_CN[s]) return t(FLAG_CN[s]);
  const j = s.startsWith("FF_JEV_") ? JUDGE_CN[s.slice(7)] : "";
  return j ? `${t("快速判断")} · ${t(j)}` : t("其它开关");
};
// upgrade= 存量客户升级后系统按实情代为写的显式值（如飞书里还有人没认领账号 → 权限管控先保持关）·老板可改回 / 恢复默认
const SRC_CN: Record<string, string> = {
  enterprise: "本企业设置", global: "全局设置", env: "部署配置", default: "出厂默认", upgrade: "升级时系统设的",
};
// 2.0 补接批：改动时间 "2026-10-08T14:02:11+08:00" → "2026-10-08 14:02"；开关值 true/false/null → 开/关/默认
const _ts = (s: any): string => (s ? String(s).replace("T", " ").slice(0, 16) : "—");
const _onTxt = (v: any): string => (v === true ? t("开") : v === false ? t("关") : t("默认"));

export function FlagSourcePanel({ C, toast }: Props) {
  const [open, setOpen] = useState(false);
  const [cfg, setCfg] = useState<any>(null);
  const [busy, setBusy] = useState("");
  const pull = async () => {
    try { setCfg(await api.debugConfig()); }
    catch { setCfg({ unsupported: true }); }
  };
  const reset = async (name: string) => {
    setBusy(name);
    try { await api.setFlag(name, null); toast(t("已恢复出厂默认")); await pull(); }
    catch { toast(t("操作失败，请重试")); } finally { setBusy(""); }
  };
  if (!hasBackend()) return null;
  return (
    <div style={{ padding: "8px 0" }}>
      <span onClick={() => { setOpen(!open); if (!open && !cfg) pull(); }}
        style={{ cursor: "pointer", fontSize: 12.5, color: C.INK3 }}>
        {open ? t("收起配置来源 ▲") : t("查看配置来源（开关为何是现在这个值）▼")}
      </span>
      {open && cfg?.unsupported && (
        <div style={{ fontSize: 12.5, color: C.INK3, marginTop: 6 }}>{t("当前系统版本暂不支持此视图")}</div>)}
      {open && cfg?.flags && Object.entries(cfg.flags as Record<string, any>).map(([name, f]) => (
        <div key={name} style={{ padding: "5px 0", borderBottom: `1px dashed ${C.LINE}` }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <span style={{ fontSize: 12.5, color: C.INK2, width: 190, flex: "0 0 auto" }}>{flagName(name)}</span>
            <span style={{ fontSize: 12.5, color: f.on ? C.GREEN : C.INK3, width: 34, flex: "0 0 auto" }}>{f.on ? t("开") : t("关")}</span>
            <span style={{ fontSize: 12.5, color: C.INK3, flex: 1 }}>{t(SRC_CN[f.source] || f.source)}</span>
            {(f.source === "global" || f.source === "enterprise" || f.source === "upgrade") && (
              <span onClick={busy ? undefined : () => reset(name)} style={{ cursor: "pointer", fontSize: 12.5,
                color: C.ACC, fontWeight: 600, opacity: busy === name ? 0.5 : 1, flex: "0 0 auto" }}>{t("恢复默认")}</span>)}
          </div>
          {/* 2.0 补接批：每个开关上次被谁改（后端 last_changed·没改过=不显示） */}
          {f.last_changed?.ts && (
            <div style={{ fontSize: 12.5, color: C.INK3, marginTop: 2 }}>
              {t("上次改动")} {_ts(f.last_changed.ts)}{person(f.last_changed.by) ? ` · ${person(f.last_changed.by)}` : ""}</div>)}
        </div>
      ))}
      {/* 2.0 补接批：开关改动记录（最近 50 条·谁在什么时候把哪个开关从什么改成什么） */}
      {open && Array.isArray(cfg?.flag_changes) && (
        <div style={{ marginTop: 10 }}>
          <div style={{ fontSize: 13, color: C.INK2, fontWeight: 600, marginBottom: 4 }}>{t("开关改动记录")}</div>
          {!cfg.flag_changes.length && <div style={{ fontSize: 12.5, color: C.INK3 }}>{t("还没有改动记录")}</div>}
          <div style={{ maxHeight: 240, overflowY: "auto" }}>
            {/* 列表页统一做法：按天分组（吸顶日期头）·行内只留时分·改动人不露机器编号 */}
            {groupByDay(cfg.flag_changes.slice(0, 50), (c: any) => c.ts).map((g) => (
              <section key={g.key}>
                <QsDay label={g.label} n={g.rows.length} sticky />
                {g.rows.map((c: any, i: number) => (
              <div key={i} style={{ display: "flex", gap: 10, fontSize: 12.5, padding: "3px 0", borderBottom: `1px dashed ${C.LINE}`, color: C.INK2 }}>
                <span style={{ width: 44, flex: "0 0 auto", color: C.INK3, fontVariantNumeric: "tabular-nums" }}>{hm(toDate(c.ts)) || _ts(c.ts)}</span>
                <span style={{ flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis" }}>{flagName(c.name)}</span>
                <span style={{ flex: "0 0 auto" }}>{_onTxt(c.old)} → {_onTxt(c.new)}</span>
                <span style={{ flex: "0 0 auto", color: C.INK3, maxWidth: 140, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{person(c.by) || "—"}</span>
              </div>
                ))}
              </section>
            ))}
          </div>
        </div>)}
    </div>
  );
}

// ── 2.0 补接批：审批新动静红点（侧栏用）────────────────────────────────────────
// 照 MonitorDetail 已有写法：5s 轮超轻 approvals/version（一个 Redis GET），rev 变了=有新单/新批复；多处挂同一个红点只
// 开一个轮询（模块级共享）；打开挂红点的页面（active）即视为已看过。第一次拿到的 rev 只当基线，不亮。探测失败（断网 /
// 后端重启 / 旧后端 404）原来一次就永久停轮——现在退避重试（5s→10s→…最长 5 分钟），成功即回 5s。
let _apRev: number | null = null;
let _apSeen: number | null = null;
let _apTimer: ReturnType<typeof setTimeout> | null = null;
let _apDelay = 5000;
const AP_BASE = 5000, AP_MAX = 300000;
const _apSubs = new Set<() => void>();
const _apPoll = async () => {
  _apTimer = null;
  try {
    const r: any = await api.approvalsVersion();
    const rev = Number(r?.rev ?? 0);
    if (_apSeen === null) _apSeen = rev;
    if (rev !== _apRev) { _apRev = rev; _apSubs.forEach((f) => f()); }
    _apDelay = AP_BASE;
  } catch {
    _apDelay = Math.min(AP_MAX, _apDelay * 2);   // 退避：别一次失败就永久不刷新
  }
  if (_apSubs.size && !_apTimer) _apTimer = setTimeout(_apPoll, _apDelay);
};
export function ApprovalDot({ active, color = "#e5484d" }: { active: boolean; color?: string }) {
  const [, bump] = useState(0);
  useEffect(() => {
    if (!hasBackend()) return;
    const f = () => bump((n) => n + 1);
    _apSubs.add(f);
    if (!_apTimer) { _apDelay = AP_BASE; _apTimer = setTimeout(_apPoll, 0); }
    return () => {
      _apSubs.delete(f);
      if (!_apSubs.size && _apTimer) { clearTimeout(_apTimer); _apTimer = null; }
    };
  }, []);
  useEffect(() => {
    if (active && _apRev !== null && _apSeen !== _apRev) { _apSeen = _apRev; _apSubs.forEach((f) => f()); }
  });
  if (active || _apRev === null || _apSeen === null || _apRev === _apSeen) return null;
  return <span title={t("审批有新动静")} style={{ width: 7, height: 7, borderRadius: "50%", background: color,
    marginLeft: "auto", flex: "0 0 auto", boxShadow: `0 0 0 2px ${color}33` }} />;
}
