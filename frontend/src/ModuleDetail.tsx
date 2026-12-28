// ============================================================
// 模块完整详情点模块卡 → 中间弹出完整详情大卡(暖白磨砂)。8 模块：
//   经营/销售/客户/简历筛选(主) + 我的积分/管理监控/员工与权限/系统运行(更多)。演示数据(公用版)。
// ============================================================
import { useState, useRef, useEffect } from "react";
import { useResponsive } from "./useResponsive";
import { api, useApiData, hasBackend, isLoggedIn, useMyRole } from "./api";
import { uiConfirm } from "./confirm";
import MemoryCompactModal from "./MemoryCompactModal";
import { GoalsPanel, FlagSourcePanel } from "./GoalsPanel";
import { hm, person, QsAva, QsKind, RecList, toDate } from "./listKit";   // 列表页统一做法（审批记录为范例）
import { againRows, statusLabel } from "./ApprovalSheets";   // 已批准但还要再批一次的单（两壳同一判定）
import AgentPixel, { agentPixelName } from "./AgentPixel";   // AI 同事像素动态头像
import { t, td, tf, useLang, getLang, tn } from "./i18n";
import { curText, fmtMoney, fmtPrice, useCurrency } from "./money";   // E4-2 企业本币：金额符号只从这里取
import CommunityCost from "./CommunityCost";
import { useCommunity } from "./edition";   // 社区版收起充值 / 兑换 / 工单 / 反馈
import { openRecharge } from "./Recharge";   // 在线充值浮层（两壳同一组件）
import { copyText } from "./copyText";   // 复制统一 await（权限被拒不再先亮「已复制」再抛未处理 rejection）
import { HoverGuide, UpIcon, BtnIco } from "./HoverGuide";
import { QsAi, QsBtn, QsCard, QsDot, QsFold, QsGlyph, QsIcon, QsLink, QsPill, QsRow, QsSec, QsStat, QsStatus, QsSwitch } from "./SysUI";
import { CountUp } from "./fx";
import { launchRows, serviceRows, channelRows, summarize, OVERSEAS_KEYS, EXTRA_IM_KEYS, TEAM_IM_KEYS, JUDGE_ENGINE_NAME, JUDGE_GROUPS, JUDGE_ELSEWHERE, JUDGE_SLOTS,
  DEMO_GO_LIVE, DEMO_LAUNCH_GATES, DEMO_SYSTEM_STATUS, DEMO_CHANNELS, DEMO_JUDGE, type ReportRow, type OverseasKey,
  publishRows, DEMO_PUBLISH, type PublishKey } from "./systemReport";
import { connectionRows } from "./systemReport";   // CRM / 进销存连接并进页顶「需要处理」
import { LoadFail } from "./panelState";   // 读不到如实说 + 重试
import { STOREFRONT_ON_CONFIRM, STOREFRONT_OFF_CONFIRM } from "./AgentStorefront";
import { openImApp, openImSetup } from "./ImOpen";
import { openChannelConnect, openPublishConnect } from "./ChannelConnect";
import { canGoIsolation, goIsolationTab } from "./isoNav";   // 渠道试运行中 → 直达「隔离与演练 › 渠道试运行」
import { openCredsConnect, type CredsKey } from "./ChannelCredsConnect";
import { PxMeter, PxWaffle, creditFuel, useCalm } from "./PixelKit";
import ContentCenter, { isPubApproval, openContentDraft } from "./ContentCenter";   // （两壳共享组件·各壳只传色令牌）
import VideoEngineCard from "./VideoEngine";   // 系统页「视频引擎」（两壳共享组件·颜色走 qs 令牌）
import ZonesCard from "./ZonesCard";   // 系统页「隔离区」（两壳共享组件·颜色走 qs 令牌）
import CrmCard from "./CrmCard";   // 系统页「CRM」一组（两壳共享组件·颜色走 qs 令牌）
import KbContextNote from "./KbContextNote";   // 知识库段落背景说明与开关（两壳共享组件·各壳只传色令牌）
import { ScanLine } from "./ScanBadge";   // 知识库 / 简历上传先查毒，结果里显示「已查毒·安全」/「未启用查毒」
import { BeaconPreviewLink } from "./BeaconPreview";   // C10-5：使用情况上报「看看报了什么」
import SegSlide from "./SegSlide";   // 分段滑块（知识库页签段两壳逐字节一致·颜色取各壳 GOLD）
import AiNote from "./AiNote";   // 「AI 可能出错」+「了解更多」：深度研究报告 / 简历打分结果下面（两壳同一处）

// 轻量交互反馈：toast 即时提示；askTeam 把活转交给对话中控（关详情→对话框发指令）
let _toast: ((m: string) => void) | null = null;
let _ask: ((t: string) => void) | null = null;
const toast = (m: string) => _toast?.(m);
const askTeam = (t: string) => _ask?.(t);
// 跳到 2.0 外壳的另一页（系统状态卡「去系统上线」用）：只有 LiquidPanel 会设；老版没有「系统上线」页 → 恒 null
let _sysNav: ((page: string) => void) | null = null;

// 演示模式判定（唯一口径）：未连后端 或 未登录 = 公用演示版（显示写死 DEMO + 徽标）；
// 已登录且连后端 = 真实租户，只显示后端真数据，空 → 诚实空态，绝不回落写死 DEMO / 编造数字。
const DEMO_MODE = () => !hasBackend() || !isLoggedIn();
// 空态一行小字：真实租户空数据显示「暂无数据」，演示模式不该走到这里。
function Empty({ text }: any) {
  useLang();
  return <div style={{ fontSize: 12.5, color: INK3, padding: "14px 0", textAlign: "center" }}>{text || t("暂无数据")}</div>;
}

// 金额格式化：后端返回 raw number（如 5820000）→「¥582万」；缺失/NaN → 占位。符号跟企业本币（money.ts·人民币企业与改前
// 逐字节一样），写法规矩原样搬进 fmtMoney。
const wan = (n: any) => fmtMoney(n);
const pctOf = (r: any) => `${Math.round((Number(r) || 0) * 100)}%`;
// 月度/趋势数组 → 归一化百分比柱（兼容 number[] 或 [{revenue|amount}]）
const toBars = (arr: any[], demo: number[]) => {
  const src = arr?.length ? arr : demo;
  const nums = src.map((m: any) => { const v = typeof m === "number" ? m : Number(m?.revenue ?? m?.amount ?? 0); return Number.isFinite(v) ? v : 0; });
  const max = Math.max(...nums, 1);
  return nums.slice(-7).map((n: number) => Math.max(6, Math.round((n / max) * 100)));
};

const INK = "#2b241d", INK2 = "rgba(43,36,29,0.62)", INK3 = "rgba(43,36,29,0.42)";
const GOLD = "#c2613f", GREEN = "#3f7a3a", RED = "#c0492a", LINE = "rgba(43,36,29,0.1)";
const AMBER = "#a8701c";   // 2.0 补接批：「标黄」提醒色（久未登录/该复核/可能过时/密钥超期）
const SOFT = "#e8b878", FZ = 0;   // 两壳同一段代码用（我的积分）：SOFT=渐变浅色端；FZ=正文字号偏移（老版为基准 0）
const FLOW = `linear-gradient(90deg, #e0a458, ${GOLD}, #e8b878, ${GOLD}, #e0a458)`;
const SERIF = "'Fraunces', serif", SANS = "'Hanken Grotesk', sans-serif", MONO = "'IBM Plex Mono', monospace";
const EASE = "cubic-bezier(.16,1,.3,1)";


// ── 深研/报告类长文轻渲染────────────────────────────────────────
// 原来研究结果 pre-wrap 原文直贴——老板看到的全是 ## 和 | 竖线（"出来的是代码的文本格式"）。
// 处理：#标题 / | 表格 | / **加粗** / [链接] / - 列表。纯手工转节点，零 dangerouslySetInnerHTML。
function RtInline({ s }: { s: string }) {
  const parts: any[] = [];
  let rest = s, key = 0;
  const re = /\*\*([^*]+)\*\*|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/;
  for (;;) {
    const m = rest.match(re);
    if (!m || m.index === undefined) { if (rest) parts.push(rest); break; }
    if (m.index > 0) parts.push(rest.slice(0, m.index));
    if (m[1] !== undefined) parts.push(<b key={key++} style={{ color: INK }}>{m[1]}</b>);
    else parts.push(<a key={key++} href={m[3]} target="_blank" rel="noreferrer" style={{ color: GOLD }}>{m[2]}</a>);
    rest = rest.slice(m.index + m[0].length);
    if (!rest) break;
  }
  return <>{parts}</>;
}
function RichText({ text }: { text: string }) {
  const lines = String(text || "").split("\n");
  const out: any[] = [];
  let i = 0, key = 0;
  while (i < lines.length) {
    const ln = lines[i], lt = ln.trim();
    if (lt.startsWith("|") && lt.length > 2) {
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        const cells = lines[i].trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
        if (!cells.every((c) => /^:?-{2,}:?$/.test(c))) rows.push(cells);
        i++;
      }
      out.push(
        <div key={key++} style={{ overflowX: "auto", margin: "8px 0" }}>
          <table style={{ borderCollapse: "collapse", fontSize: 12.5 }}>
            <tbody>{rows.map((r, ri) => (
              <tr key={ri}>{r.map((c, ci) => (
                <td key={ci} style={{ border: `1px solid ${LINE}`, padding: "5px 10px",
                  color: ri === 0 ? INK : INK2, fontWeight: ri === 0 ? 600 : 400, whiteSpace: "nowrap" }}><RtInline s={c} /></td>
              ))}</tr>
            ))}</tbody>
          </table>
        </div>
      );
      continue;
    }
    const h = /^(#{1,4})\s+(.+)$/.exec(lt);
    if (h) {
      out.push(<div key={key++} style={{ fontWeight: 700, fontSize: h[1].length <= 2 ? 14.5 : 13.5,
        color: INK, margin: "12px 0 4px" }}><RtInline s={h[2]} /></div>);
      i++; continue;
    }
    const li = /^[-·•]\s+(.+)$/.exec(lt);
    if (li) {
      out.push(<div key={key++} style={{ display: "flex", gap: 8, margin: "2px 0" }}>
        <span style={{ color: GOLD, flex: "0 0 auto" }}>·</span>
        <span style={{ flex: 1 }}><RtInline s={li[1]} /></span></div>);
      i++; continue;
    }
    out.push(lt ? <div key={key++}><RtInline s={ln} /></div> : <div key={key++} style={{ height: 8 }} />);
    i++;
  }
  return <>{out}</>;
}

function Stat({ label, value, sub, accent }: any) {
  return (
    <div style={{ flex: 1, minWidth: 88 }}>
      <div style={{ fontSize: 11.5, color: INK2, marginBottom: 5 }}>{label}</div>
      <div style={{ fontFamily: SERIF, fontSize: 25, fontWeight: 600, color: accent || INK, lineHeight: 1 }}>{value}</div>
      {sub && <div style={{ fontSize: 11, color: INK3, marginTop: 4 }}>{sub}</div>}
    </div>
  );
}
function Row({ left, right, sub, rcolor }: any) {
  return (
    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "9px 0", borderBottom: `1px solid ${LINE}` }}>
      <div style={{ minWidth: 0 }}>
        <div style={{ fontSize: 13, color: INK }}>{left}</div>
        {sub && <div style={{ fontSize: 11.5, color: INK3, marginTop: 2 }}>{sub}</div>}
      </div>
      {right && <div style={{ fontSize: 12.5, color: rcolor || GOLD, fontWeight: 600, flex: "0 0 auto", marginLeft: 12 }}>{right}</div>}
    </div>
  );
}
function Sect({ children, note }: any) {
  return <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", margin: "22px 0 8px" }}>
    <span style={{ fontSize: 12, color: INK2, letterSpacing: 1, fontFamily: MONO }}>{children}</span>
    {note && <span style={{ fontSize: 11, color: INK3 }}>{note}</span>}
  </div>;
}
// 五条标准：宽屏两栏各自往下排（无空洞·窄屏自动合一栏）；状态用小胶囊替代彩色 emoji；卡内分段用上分隔线，不再套底色框（
// 不卡中卡）
function TwoCol({ left, right, wide }: any) {
  return <div style={{ display: "flex", flexWrap: "wrap", gap: "0 44px", alignItems: "flex-start" }}>
    <div style={{ flex: wide ? "1.5 1 560px" : "1 1 480px", minWidth: 0 }}>{left}</div>
    <div style={{ flex: "1 1 400px", minWidth: 0 }}>{right}</div>
  </div>;
}
function Tag({ c, children }: any) {
  return <span style={{ display: "inline-block", fontSize: 12.5, fontWeight: 600, padding: "0 8px", borderRadius: 99, lineHeight: "20px",
    whiteSpace: "nowrap", verticalAlign: "1px", marginRight: 6, color: c || INK2, background: c ? `${c}17` : "rgba(127,127,127,.12)" }}>{children}</span>;
}
const SEP: any = { marginTop: 14, paddingTop: 12, borderTop: `1px solid ${LINE}` };
function Bars({ data }: any) {
  return (
    <div style={{ display: "flex", alignItems: "flex-end", gap: 8, height: 90 }}>
      {data.map((v: number, i: number) => (
        <div key={i} style={{ flex: 1, height: `${v}%`, borderRadius: "5px 5px 0 0",
          background: "linear-gradient(180deg, #e8b878, #c2613f)", opacity: i === data.length - 1 ? 1 : 0.55 + v / 240 }} />
      ))}
    </div>
  );
}
const cap: any = { fontSize: 12, color: INK, background: "rgba(255,255,255,0.55)", border: "1px solid rgba(255,255,255,0.6)", borderRadius: 999, padding: "5px 12px" };
function Caps({ items }: any) {
  return <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>{items.map((t: string) => <span key={t} style={cap}>{t}</span>)}</div>;
}
function Btn({ children, ghost, onClick, disabled, icon, danger }: any) {
  // 老版暖金外壳：ghost 本来就带描边；icon/danger 与 2.0 同口径（左小图标·危险操作红字）
  return <button onClick={disabled ? undefined : onClick} disabled={disabled} style={{ border: ghost ? `1px solid ${LINE}` : "none", borderRadius: 12, padding: "10px 18px", fontSize: 13, fontWeight: 600,
    display: "inline-flex", alignItems: "center", gap: 6, verticalAlign: "middle",
    fontFamily: SANS, cursor: disabled ? "not-allowed" : "pointer", color: ghost ? (danger ? RED : INK) : "#fff", background: ghost ? "rgba(255,255,255,0.5)" : `linear-gradient(135deg, #e0a458, ${GOLD})`,
    opacity: disabled ? 0.45 : 1, boxShadow: ghost ? "none" : "0 6px 18px rgba(194,97,63,.3)" }}>{ghost && icon ? <BtnIco k={icon} /> : null}{children}</button>;
}
function Area({ ph, value, onChange }: any) {
  return <textarea placeholder={ph} value={value} onChange={onChange} style={{ width: "100%", boxSizing: "border-box", height: 60, padding: "10px 12px", borderRadius: 12,
    border: `1px solid ${LINE}`, background: "rgba(255,255,255,0.5)", color: INK, fontSize: 12.5, fontFamily: SANS, outline: "none", resize: "none" }} />;
}
const RL: any = { boss: "老板", manager: "经理", sales: "销售", ops: "运营", hr: "HR", default: "只读" };
// AI 同事名按 agent key 双语映射（后端可能返回「 Aria·Aria」混合名 → 用 key 取干净的当前语言名；函数=渲染时求值）
const AGENT_ZH: any = { aria: "Aria", atlas: "Atlas", iris: "Iris", nova: "Nova", anan: "Ann", mi: "Esther" };
const AGENT_EN: any = { aria: "Aria", atlas: "Atlas", iris: "Iris", nova: "Nova", anan: "Ann", mi: "Esther" };   // 秘书已改名 Esther（原英文仍是 Mia）
const agentLabel = (a: any) => (getLang() !== "zh" ? (AGENT_EN[a.agent] || a.agent) : (AGENT_ZH[a.agent] || a.name || a.agent));
const DEMO_USAGE = {
  members: [{ name: "Ethan Clarke", role: "manager", points: 35473, calls: 144 }, { name: "老板", role: "boss", points: 20707, calls: 18 }],
  agents: [{ agent: "aria", name: "Aria · 销售助理", points: 38626, calls: 81 }, { agent: "atlas", name: "Atlas · 经营驾驶舱", points: 11230, calls: 39 }, { agent: "iris", name: "Iris · 客户管家", points: 5436, calls: 22 }, { agent: "anan", name: "Ann · AI 客服", points: 480, calls: 5 }, { agent: "mi", name: "Esther · 私人秘书", points: 262, calls: 9 }, { agent: "nova", name: "Nova · 中控调度", points: 146, calls: 6 }],
};
const DEMO_MON = {
  people: [{ name: "员工…boss", risk_total: 6, findings: [{ event: "越权尝试", acked: true }] }, { name: "员工…f504", risk_total: 1, findings: [{ event: "越权尝试", acked: true }] }, { name: "员工…1f21", risk_total: 1, findings: [{ event: "越权尝试", acked: true }] }],
  summary: { employees_with_risk: 3, open_high_alerts: 0 },
};
const DEMO_FLOWS = [
  { flow: "新客户开发", subject: "Clearwater Ltd.（演示）", progress: "2/5", current_step: "报价方案", status: "running", updated_at: "" },
];
const DEMO_PROFILES = [
  { customer_name: "样例商贸", institution_type: "区域连锁", cooperation_stage: "成交复购", category_pref: "常规标品/耗材", price_sensitivity: "中", decision_maker: "采购总监" },
  { customer_name: "示范商贸", institution_type: "单体门店", cooperation_stage: "意向洽谈", category_pref: "常规品类", price_sensitivity: "高", decision_maker: "偏好赠品促销" },
];
const DEMO_ASSETS = [
  { title: "FAQ · 配送时效是多久？", kind: "FAQ", reuse: 0 },
  { title: "SOP · 报价前置确认清单", kind: "SOP", reuse: 1 },
  { title: "话术 · 高潜客户复购跟进", kind: "话术", reuse: 18 },
];
const DEMO_CONVS = [
  { id: 1, agent: "aria", title: "把公司资质/配送/合作讲给客户", msg_count: 2, last_at: "2026-06-27 19:10" },
  { id: 2, agent: "concierge", title: "团队晨会，请汇报客服窗口", msg_count: 2, last_at: "2026-06-28 00:30" },
];
function MonitorDetail({ initialView }: any = {}) {
  useLang();
  const demo = DEMO_MODE();
  const [v, setV] = useState<"main" | "history" | "exp" | "assets" | "kb" | "wizard" | "research">(initialView || "main");
  const { data: usage } = useApiData<any>(api.usageBreakdown, DEMO_USAGE);
  const { data: mon } = useApiData<any>(api.employeeMonitor, DEMO_MON);
  const [approvals, setApprovals] = useState<any>(null);
  const refreshApprovals = () => { if (!demo) api.approvalsList().then(setApprovals).catch(() => {}); };
  useEffect(refreshApprovals, [demo]);
  // 审批多端实时刷新：5s 轮超轻 version 端点（一个 Redis GET），rev 变了才拉全量列表——手机上批完/AI 新建的单，桌面 5s 内
  // 出现。探测失败原来一次就永久停轮（断网 / 后端重启后再也不刷新）——改为退避重试（5s→10s→…最长 5 分钟·不刷错误），成功即
  // 回 5s；旧后端 404 也只是慢慢试，不影响原一次性拉取。
  const apprRev = useRef<number | null>(null);
  useEffect(() => {
    if (demo || !hasBackend()) return;
    let dead = false, delay = 5000, id: ReturnType<typeof setTimeout> | null = null;
    const tick = async () => {
      try {
        const r: any = await api.approvalsVersion();
        if (dead) return;
        const rev = Number(r?.rev ?? 0);
        if (apprRev.current !== null && rev !== apprRev.current) refreshApprovals();
        apprRev.current = rev;
        delay = 5000;
      } catch { delay = Math.min(300000, delay * 2); }   // 退避重试（不永久停）
      if (!dead) id = setTimeout(tick, delay);
    };
    id = setTimeout(tick, delay);
    return () => { dead = true; if (id) clearTimeout(id); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [demo]);
  const { data: profData } = useApiData<any>(api.customerProfiles, { profiles: DEMO_PROFILES });
  const { data: flowData } = useApiData<any>(api.flows, { flows: DEMO_FLOWS });
  const flows = (flowData?.flows || []) as any[];
  const { data: assetData } = useApiData<any>(api.teamAssets, { assets: DEMO_ASSETS });
  const { data: convData } = useApiData<any>(api.conversations, { conversations: DEMO_CONVS });
  const { data: histData } = useApiData<any>(api.historySettings, { convo_retention_days: 0 });
  const profiles: any[] = demo ? DEMO_PROFILES : (profData?.profiles || []);
  const assets: any[] = demo ? DEMO_ASSETS : (assetData?.recent || assetData?.assets || []);   // 后端字段是 recent（原读 assets=真实客户恒空）
  const assetTotal: number = demo ? DEMO_ASSETS.length : Number(assetData?.total ?? assets.length) || 0;
  const convs: any[] = demo ? DEMO_CONVS : (convData?.conversations || []);
  const [openConv, setOpenConv] = useState<number | null>(null);
  const [convBody, setConvBody] = useState<Record<number, any[]>>({});
  const [analyzed, setAnalyzed] = useState<any>(null);
  const [busy, setBusy] = useState("");
  const [retain, setRetain] = useState<number | null>(null);
  useEffect(() => { if (histData?.convo_retention_days != null) setRetain(histData.convo_retention_days); }, [histData]);
  const [hidConv, setHidConv] = useState<number[]>([]);
  const [expWon, setExpWon] = useState("");
  const [expLost, setExpLost] = useState("");
  // 展开一段会话 → 真实拉全文（登录时）
  const openConversation = async (id: number) => {
    setOpenConv(openConv === id ? null : id);
    if (openConv === id || demo || convBody[id] || !hasBackend()) return;
    try { const c = await api.conversation(id); setConvBody((m) => ({ ...m, [id]: c?.messages || [] })); }
    catch { setConvBody((m) => ({ ...m, [id]: [t("加载失败，收起后再点一次重试")] })); }
  };
  const delConversation = async (id: number) => {
    if (!(await uiConfirm(t("删除这段会话记录？（删除后无法恢复）")))) return;
    setHidConv((h) => [...h, id]);
    if (!demo && hasBackend()) api.deleteConversation(id).catch(() => {
      setHidConv((h) => h.filter((x) => x !== id)); toast(t("删除失败，请重试"));   // 失败回滚不假删
    });
  };
  const setRetention = (days: number) => {
    setRetain(days);
    if (hasBackend()) api.setHistorySettings({ convo_retention_days: days }).catch(() => toast(t("保存失败，请重试")));
  };
  // 整理记忆：改为弹窗看加载过程 + 整理了哪些（弹窗里调 api.memoryCompact()·参数不变）
  const [mcOpen, setMcOpen] = useState(false);
  const doCompact = () => {
    if (!hasBackend()) return toast(t("已归纳近期对话为记忆要点（演示）"));
    if (mcOpen) return;   // 防连点：弹窗开着=已在整理
    setMcOpen(true);
  };
  const doAnalyze = async (source?: string) => {
    if (!hasBackend()) { setAnalyzed({ demo: true }); return; }
    setBusy("exp");
    try {
      const r = await api.experienceAnalyze(source === "history" ? { source: "history" } : { won_text: expWon, lost_text: expLost });
      setAnalyzed(r || {});
    } catch (e: any) { toast(td(e?.detail || e?.message || t("提炼失败，请重试"))); } finally { setBusy(""); }
  };
  // 「过一遍/进化」按键(KB2.0):过一遍=手动+积分预告;进化=储备≥1即可按
  const [sweepEst, setSweepEst] = useState<any>(null);   // 预告确认框(null=没在问)
  const expFileRef = useRef<HTMLInputElement>(null);      // 多模态录入:隐藏文件框
  const expFileTarget = useRef<"won" | "lost">("won");    // 提取文本回填哪个框
  const [evoReserve, setEvoReserve] = useState<any>(null);
  const loadReserve = async () => {
    if (!hasBackend() || !isLoggedIn()) return;
    try { setEvoReserve(await api.evolutionReserve()); } catch { /* 非boss/未登录→无徽标 */ }
  };
  useEffect(() => { loadReserve(); }, []);   // eslint-disable-line react-hooks/exhaustive-deps
  const doSweep = async (confirmed?: boolean) => {
    if (!hasBackend()) return toast(t("演示模式 · 连接后端后可用"));
    if (!confirmed) {
      setBusy("sweepEst");
      try { setSweepEst(await api.evolutionSweep({ estimate: true })); }
      catch (e: any) { toast(td(e?.detail || e?.message || t("暂时无法预估，请重试"))); }
      finally { setBusy(""); }
      return;
    }
    setBusy("sweep"); setSweepEst(null);
    try {
      const r = await api.evolutionSweep({});
      // 撞锁/无可提炼时后端回的是 note（无 report_id）——原来盖成「过完了：0 条」误导
      if (r?.note && !r?.report_id) toast(td(r.note));
      else toast(`${t("过完了：")}${r?.passed ?? 0} ${t("条入储备")}${r?.unsure ? ` · ${r.unsure} ${t("条待您确认（收件箱）")}` : ""}`);
      loadReserve();
    } catch (e: any) { toast(td(e?.detail || e?.message || t("提炼失败，请重试"))); } finally { setBusy(""); }
  };
  const doEvolve = async () => {
    if (!hasBackend()) return toast(t("演示模式 · 连接后端后可用"));
    setBusy("evolve");
    try { const r = await api.evolutionEvolve(); toast(td(r?.note || t("进化完成"))); loadReserve(); }
    catch (e: any) { toast(td(e?.detail || e?.message || t("进化失败，请重试"))); } finally { setBusy(""); }
  };
  const DEMO_KB = [
    { name: "公司介绍.pdf", level: "对外", chunk_count: 6, full: "（示例）公司主营业务与覆盖范围简介。" },
    { name: "资质证照.pdf", level: "对外", chunk_count: 4, full: "（示例）经营资质与证照均在有效期内。" },
    { name: "配送与售后政策.docx", level: "内部", chunk_count: 5, full: "（示例）配送时效与售后政策。" },
    { name: "内部报价口径.xlsx", level: "机密", chunk_count: 3, full: "（机密·AI 检索不到·仅留档）" },
  ];
  const { data: kbData } = useApiData<any>(() => api.kbSources(""), { sources: null });
  const _sens2level: any = { confidential: "机密", external: "对外", internal: "内部" };
  const _level2sens: any = { 机密: "confidential", 对外: "external", 内部: "internal" };
  const [kbNew, setKbNew] = useState<any[]>([]);   // 本次上传新入库的（列表即时可见,不等重拉）
  const [kbReport, setKbReport] = useState<{ ok: any[]; failed: any[]; queued?: any[]; scans?: any[] } | null>(null);   // 上传结果明细(常驻·可关)
  const [kbUpLevel, setKbUpLevel] = useState("内部");   // 上传时的密级（机密=永不送云端看图·默认内部同原口径）
  const [kbVis, setKbVis] = useState<{ running: any[]; recent: any[]; hint: string; phase: string }>({ running: [], recent: [], hint: "", phase: "" });   // 后台精读进度
  const kbVisT0 = useRef(0);   // 本次上传时刻（只认之后落地的精读结果）
  // 台账没记全时的诚实提示：这些文件不会出现在「资料处理情况」里，闸① 也数不到它们，
  // 后端只能靠这一句话说明「这一批可能不齐」——必须常驻显示，不能只弹个瞬时提示。
  const [kbLedgerWarn, setKbLedgerWarn] = useState("");
  const [kbRestored, setKbRestored] = useState<string[]>([]);   // 捞回后即时去标(不等重拉)
  const kbItems: any[] = demo ? DEMO_KB : ([
    ...(kbData?.sources || []).map((s: any) => ({
      name: s.source_name, level: _sens2level[s.sensitivity] || "内部", chunk_count: s.chunk_count,
      superseded: !!s.superseded_at && !kbRestored.includes(s.source_name),   // 遗忘分区标记(KB2.0)
      superseded_by: s.superseded_by || "",
      hit_count: s.hit_count, last_hit_at: s.last_hit_at, created_at: s.created_at })),   // 2.0 补接批：最近被查到/查到次数(旧后端无→不显示)
    ...kbNew.filter((n) => !(kbData?.sources || []).some((s: any) => s.source_name === n.name)),
  ]);
  const [kbScope, setKbScope] = useState("全部");
  const [kbOpen, setKbOpen] = useState<string | null>(null);
  const [kbFull, setKbFull] = useState<Record<string, string>>({});
  const [kbGone, setKbGone] = useState<string[]>([]);
  const [kbLevelOv, setKbLevelOv] = useState<Record<string, string>>({});  // 密级本地覆盖(改后即时反映·不 mutate 派生数组)
  const [rq, setRq] = useState("");
  const [rqOut, setRqOut] = useState<any>(null);
  const [rqStage, setRqStage] = useState("");   // 深度研究 2.0：直播当前阶段
  const kbSetLevel = (name: string, level: string) => {
    setKbLevelOv((m) => ({ ...m, [name]: level }));   // 即时反映到下拉
    if (demo || !hasBackend()) return;
    api.kbSetSensitivity(name, _level2sens[level] || "internal").catch(() => toast(t("保存失败，请重试")));
  };
  // 「看」= 原件优先(和文件一致:PDF 内嵌预览/图片直显/Word·Excel 给下载),抽取文本降为附页。
  const [kbOrig, setKbOrig] = useState<Record<string, { url: string; mime: string } | "none">>({});
  const kbOrigRef = useRef(kbOrig); kbOrigRef.current = kbOrig;
  useEffect(() => () => {   // blob URL 从不 revoke=内存泄漏，卸载时统一回收
    Object.values(kbOrigRef.current).forEach((v) => { if (v && v !== "none") { try { URL.revokeObjectURL(v.url); } catch { /* ignore */ } } });
  }, []);
  const kbView = async (name: string) => {
    setKbOpen(kbOpen === name ? null : name);
    if (kbOpen === name || demo || !hasBackend()) return;
    if (!kbOrig[name]) {
      try {
        const o = await api.kbOriginal("", name);
        if (o) setKbOrig((m) => ({ ...m, [name]: { url: URL.createObjectURL(o.blob), mime: o.mime } }));
        else setKbOrig((m) => ({ ...m, [name]: "none" }));
      } catch { setKbOrig((m) => ({ ...m, [name]: "none" })); }
    }
    if (!kbFull[name]) {
      try { const r = await api.kbSourceContent("", name); setKbFull((m) => ({ ...m, [name]: r?.content || r?.text || t("（无正文）") })); }
      catch { setKbFull((m) => ({ ...m, [name]: t("加载失败，收起后再点一次重试") })); }
    }
  };
  const [kbShowText, setKbShowText] = useState<Record<string, boolean>>({});
  const kbDel = async (name: string) => {
    if (!(await uiConfirm(`${t("删除「")}${name}${t("」？")}`))) return;
    setKbGone((g) => [...g, name]);
    if (!demo && hasBackend()) api.kbDeleteSource("", name).catch(() => {
      setKbGone((g) => g.filter((x) => x !== name)); toast(t("删除失败，请重试"));
    });
  };
  // 知识库自测（异步 200 题）：POST 只启动 → 轮询进度 → 完成后展示分数 + 未命中题目列表。口径统一叫「知识库命中率」（原来
  // toast 里三处不同叫法：企业/知识问答/资料问答命中率 → 客户以为是三个指标）。
  const [kbTest, setKbTest] = useState<any>(null);
  // 未命中题「点击重测」——补完资料点一下即知这题好没好，不用重跑全量
  const [kbRe, setKbRe] = useState<Record<number, { busy?: boolean; hit?: boolean; rank?: number; got?: string[] }>>({});
  const [kbBatch, setKbBatch] = useState("");   // 分批上传进度「第 X/Y 批」
  // 自测就绪闸（未命中逐条处理完 且 有效分数 100）——「不适用」剔除分母，超 20% 会警告
  const [kbReady, setKbReady] = useState<any>(null);
  const [naSet, setNaSet] = useState<string[]>([]);
  const loadReady = () => {
    if (!hasBackend()) return;
    api.kbReadiness().then((r: any) => {
      setKbReady(r);
      setNaSet((r?.misses || []).filter((m: any) => m.dismissed).map((m: any) => m.question));
    }).catch(() => {});
  };
  useEffect(() => { loadReady(); }, []);
  // 每份上传文件的处理状态（一份都不许静默消失）
  const [kbFiles, setKbFiles] = useState<any>(null);
  const loadFiles = () => {
    if (!hasBackend()) return;
    api.kbFiles().then(setKbFiles).catch(() => {});
  };
  useEffect(() => { loadFiles(); }, []);
  const ignoreFile = async (name: string) => {
    if (!(await uiConfirm(t("确认忽略这一份？忽略后它不再拦上线，但内容也不会进知识库。")))) return;
    if (!hasBackend()) return;
    api.kbFileMark(name, "ignored").then(loadFiles)
      .catch(() => toast(t("操作失败，请重试")));
  };
  const markNA = (q: string, on: boolean) => {
    if (!q) return;
    const prev = naSet;
    setNaSet(on ? [...naSet, q] : naSet.filter((x) => x !== q));
    if (!hasBackend()) return;
    api.kbReadinessDismiss([q], on).then(loadReady)
      .catch(() => { setNaSet(prev); toast(t("操作失败，请重试")); });
  };
  const recheckMiss = async (i: number, m: any) => {
    if (!m || typeof m !== "object" || !m.q || kbRe[i]?.busy) return;
    setKbRe((s) => ({ ...s, [i]: { busy: true } }));
    try {
      const r = await api.kbSelfTestRecheck(m.q, m.expected || "");
      setKbRe((s) => ({ ...s, [i]: { busy: false, hit: !!r?.hit, rank: r?.rank || 0, got: r?.got || [] } }));
    } catch { setKbRe((s) => ({ ...s, [i]: { busy: false } })); }
  };
  const kbTimer = useRef<any>(null);
  const kbFlying = useRef(false);   // 在飞守卫——上一发没回来就跳过这一 tick（后端一慢，前端别自动加压）
  const kbFails = useRef(0);        // 连续失败上限——401/5xx 时别永久每 3 秒打后端
  const kbStop = () => { if (kbTimer.current) { clearInterval(kbTimer.current); kbTimer.current = null; } kbFlying.current = false; setBusy(""); };
  const kbPoll = async () => {
    if (kbFlying.current) return;                 // 上一发还在飞 → 这轮跳过
    kbFlying.current = true;
    try {
      const r = await api.kbSelfTestLast();
      kbFails.current = 0;
      const run = r?.running;
      if (run && (run.phase === "gen" || run.phase === "eval")) { setKbTest(run); return; }
      kbStop();
      if (run?.phase === "error") { setKbTest(null); toast(td(run.error) || t("自测失败，请重试")); return; }
      setKbTest({ phase: "done", last: r?.last || null });
    } catch {
      kbFails.current += 1;
      if (kbFails.current >= 10) { kbStop(); setKbTest(null); toast(t("自测状态获取失败，请稍后重试")); }
    } finally { kbFlying.current = false; }
  };
  useEffect(() => () => { if (kbTimer.current) clearInterval(kbTimer.current); }, []);
  const kbSelfTest = async () => {
    if (!hasBackend()) return toast(t("正在按你的资料自动出题、测检索命中率…（演示）"));
    if (kbTimer.current) return;
    setBusy("kbtest"); setKbTest({ phase: "gen", done: 0, total: 0 }); kbFails.current = 0;
    try {
      const r = await api.kbSelfTest();
      if (r && r.started === false && r.note) toast(td(r.note));   // 抢不到锁 → 后端诚实说"正在自测中"
      kbTimer.current = setInterval(kbPoll, 3000);
    } catch (e: any) {
      kbStop(); setKbTest(null); toast(td(e?.detail || e?.message) || t("自测失败，请重试"));
    }
  };
  const kbDoClear = async () => {
    if (!(await uiConfirm(t("清空全部资料、重新建库？")))) return;
    if (!hasBackend()) return;
    try {
      await api.kbClear(""); setKbNew([]);
      // 清空成功后把现有全部资料并入 kbGone——原来 UI 照常显示、篇数不变，老板会重复清空/误判失败
      setKbGone((g) => [...new Set([...g, ...kbItems.map((d: any) => d.name)])]);
      toast(t("已清空，可重新建库"));
    } catch { toast(t("清空失败，请重试")); }
  };
  const kbFileRef = useRef<HTMLInputElement>(null);
  const kbMediaPoll = useRef<any>(null);          // 音视频转写回执轮询(30s 一次·45min 封顶)
  const startMediaPoll = (names: string[]) => {
    if (kbMediaPoll.current) clearInterval(kbMediaPoll.current);
    const t0 = Math.floor(Date.now() / 1000) - 5;
    const seen = new Set<string>(); let ticks = 0;
    kbMediaPoll.current = setInterval(async () => {
      ticks += 1;
      if (ticks > 90) { clearInterval(kbMediaPoll.current); kbMediaPoll.current = null; return; }
      try {
        const r = await api.kbMediaResults();
        for (const it of ((r?.items || []) as any[])) {
          if (it.ts >= t0 && names.includes(it.name) && !seen.has(it.name)) {
            seen.add(it.name);
            toast(it.ok ? `🎬 ${td(it.name)} ${t("转写完成已入库，可直接提问")}` : `⛔ ${td(it.name)} ${t("转写失败")}：${td(it.note || "")}`);
            setKbReport((k) => k ? {
              ...k,
              queued: (k.queued || []).filter((q: any) => q.name !== it.name),
              ok: it.ok ? [...k.ok, { name: it.name, chunks: it.chunks }] : k.ok,
              failed: it.ok ? k.failed : [...k.failed, { name: it.name, note: it.note }],
            } : k);
            if (it.ok) setKbNew((kk) => [...kk, { name: it.name, level: "内部", chunk_count: it.chunks }]);
          }
        }
        if (seen.size >= names.length) { clearInterval(kbMediaPoll.current); kbMediaPoll.current = null; }
      } catch { /* 轮询失败静默,下一轮再试 */ }
    }, 30000);
  };
  const kbDoUpload = async (files: File[]) => {   // 手动上传建库：选文件→抽文字→入库
    if (!files.length) return;
    if (!hasBackend()) return toast(t("已解析并入库（演示 · 接后端后真实写入）"));
    setBusy("kbup");
    try {
      const nb = Math.ceil(files.length / (api.KB_UPLOAD_BATCH || 100));
      if (nb > 1) toast(`${files.length} ${t("份资料，将自动分")} ${nb} ${t("批上传")}`);
      kbVisT0.current = Math.floor(Date.now() / 1000) - 5;
      const r = await api.kbUpload(files, "", (i, total) => {
        if (total > 1) setKbBatch(`${i}/${total}`);
      }, ({ 对外: "public", 内部: "internal", 机密: "confidential" } as any)[kbUpLevel] || "");
      setKbBatch("");
      // 旧后端不认上传时选的密级（按「内部」入库）——新后端会回显 sensitivity，没回显就如实提醒
      const lvlApplied = r && r.sensitivity === undefined && kbUpLevel !== "内部" ? "内部" : kbUpLevel;
      if (lvlApplied !== kbUpLevel) toast(t("当前服务版本不支持上传时定密级，这批已按「内部」入库——请到资料列表里改成所选密级"));
      const okn = (r?.ok || []) as any[];
      if (okn.length) setKbNew((k) => [...k, ...okn.map((o: any) => ({ name: o.name, level: lvlApplied, chunk_count: o.chunks }))]);
      const failed = (r?.failed || []) as any[];
      const queued = (r?.queued || []) as any[];   // 音视频：后台转写中(完成走轮询报喜)
      setKbReport({ ok: okn, failed, queued, scans: (r?.scans || []) as any[] });   // 常驻明细(12个只见5篇不知道谁被跳了)
      const qMedia = queued.filter((q: any) => !String(q.note || "").includes("识别"));   // 识别中的走精读进度轮询
      if (qMedia.length) { toast(`${qMedia.length} ${t("个音视频已接收，后台转写中——完成会提醒")}`); startMediaPoll(qMedia.map((q: any) => q.name)); }
      if (queued.length > qMedia.length) toast(`${queued.length - qMedia.length} ${t("份扫描件/图片已接收，后台识别中——完成会提醒")}`);
      if (failed.length) toast(`${okn.length} ${t("份已入库")}，${failed.length} ${t("份跳过——明细见下方报告")}`);
      else if (okn.length) toast(`${okn.length} ${t("份资料已入库，可直接提问")}`);
      else if (!queued.length) toast(t("没有文件成功入库，明细见下方报告"));
      // 台账没记全时后端会带这句话回来——它是「这一批可能不齐」唯一的出口，不能丢掉不看
      if (r?.ledger_warn) { setKbLedgerWarn(String(r.ledger_warn)); toast(td(String(r.ledger_warn))); }
      else setKbLedgerWarn("");
    } catch { toast(t("上传失败，请重试")); }
    finally { setBusy(""); if (kbFileRef.current) kbFileRef.current.value = ""; }
  };
  const doResearch = async () => {
    const q = rq.trim(); if (!q) return toast(t("请先输入研究问题"));
    if (!hasBackend()) return toast(t("Nova 已拆解子问题、跨多篇资料研究中…（演示）"));
    setBusy("rq"); setRqStage(t("正在理解研究问题…"));
    // 2.0：优先走流式直播（拆解→检索→查漏→综合逐阶段可见）；流式不可用回落一次性接口
    const stageText = (f: any): string => {
      if (f.stage === "plan") return t("正在把问题拆成子问题…");
      if (f.stage === "search") return `${t("检索资料中")}（${(f.sub_queries || []).length || "…"} ${t("个子问题")}）`;
      if (f.stage === "reflect") return t("复查还缺什么角度…");
      if (f.stage === "search_more") return t("补充检索遗漏的角度…");
      if (f.stage === "synthesize") return `${t("正在综合成结论")}（${f.chunks ?? "…"} ${t("段资料")}）`;
      return t("研究中…");
    };
    try {
      const r = await api.kbResearchStream(q, (f) => setRqStage(stageText(f)));
      setRqOut(r || {});
    } catch (e0: any) {
      // 后端报错带人话 detail（深研不再有「未开通」·积分用尽=402 积分不足）——原来一律盖成「研究失败」
      try { const r = await api.kbResearch(q); setRqOut(r || {}); }
      catch (e: any) { toast(td(e?.detail || e0?.detail || t("研究失败，请重试"))); }
    } finally { setBusy(""); setRqStage(""); }
  };
  const doResearchExport = async () => {
    if (!rqOut?.answer) return;
    if (!hasBackend()) return toast(t("已生成 Word 研究报告（演示）"));
    setBusy("rqexp");
    try {
      const blob = await api.kbResearchExport({ query: rq.trim(), answer: String(rqOut.answer || ""), sources: rqOut.sources || [] });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url; a.download = `${t("研究报告")}-${new Date().toISOString().slice(0, 10)}.docx`;
      a.click(); URL.revokeObjectURL(url);
    } catch { toast(t("导出失败，请重试")); } finally { setBusy(""); }
  };
  const [wizText, setWizText] = useState("");
  const [wizJob, setWizJob] = useState<any>(null);
  const doPropose = async () => {
    const txt = wizText.trim(); if (!txt) return toast(t("请先粘贴资料"));
    if (!hasBackend()) return toast(t("AI 已分类并入库（演示 · 接后端后真实写入）"));
    setBusy("wiz");
    try { const r = await api.kbWizardPropose({ text: txt }); setWizJob(r || {}); } catch { toast(t("处理失败，请重试")); } finally { setBusy(""); }
  };
  // initialView 锁定时（2.0 侧栏直挂子视图）：初始视图不显示返回；深层视图返回到初始视图而非监控主页
  const Back = () => (v === (initialView || "") ? null :
    <span onClick={() => setV(initialView || "main")} style={{ fontSize: 12.5, color: INK2, cursor: "pointer", display: "inline-block", marginBottom: 4 }}>← {t(initialView ? "返回" : "返回监控")}</span>);
  const BackKb = () => <span onClick={() => setV("kb")} style={{ fontSize: 12.5, color: INK2, cursor: "pointer", display: "inline-block", marginBottom: 4 }}>← {t("返回知识库")}</span>;
  // 后台精读进度（多模态批）：在知识库页时每 10 秒问一次；精读结果落地 → 把「识别中」翻成入库/跳过
  useEffect(() => {
    if (v === "kb" && demo) {   // 演示：给一份示意进度（与其它演示数据同口径）
      setKbVis({ running: [{ name: "2025年度经销合同（扫描件）.pdf", stage: "page", done: 2, total: 6 },
        { name: "新品宣传册.pptx", stage: "queued", done: 0, total: 0 }], recent: [], hint: "", phase: "ready" });
      return;
    }
    if (v !== "kb" || !hasBackend()) return;
    let alive = true;
    const tick = async () => {
      try {
        const r: any = await api.kbVisionStatus();
        if (!alive || !r) return;
        setKbVis({ running: r.running || [], recent: r.recent || [], hint: r.hint || "", phase: r?.engine?.phase || "" });
        for (const it of ((r.recent || []) as any[])) {
          if (!(it.ts >= kbVisT0.current) || !kbVisT0.current) continue;
          setKbReport((k) => {
            if (!k || !(k.queued || []).some((q: any) => q.name === it.name)) return k;
            toast(it.ok ? `🖼 ${td(it.name)} ${t("识别完成已入库，可直接提问")}` : `⛔ ${td(it.name)} ${t("识别失败")}：${td(it.note || "")}`);
            if (it.ok) setKbNew((kk) => [...kk, { name: it.name, level: kbUpLevel, chunk_count: it.chunks }]);
            return { ...k, queued: (k.queued || []).filter((q: any) => q.name !== it.name),
              ok: it.ok ? [...k.ok, { name: it.name, chunks: it.chunks, note: it.note }] : k.ok,
              failed: it.ok ? k.failed : [...k.failed, { name: it.name, note: it.note }] };
          });
        }
      } catch { /* 轮询失败静默，下一轮再试 */ }
    };
    tick();
    const h = setInterval(tick, 10000);
    return () => { alive = false; clearInterval(h); };
  }, [v]);   // eslint-disable-line react-hooks/exhaustive-deps
  // ── 知识库页签版·资料页（三页签 + 一卡一主题·一样不许少）──
  // 页签只切显示（三块都常驻挂载·display 切换）→ 切页签不重新请求；数字徽标由子块回报，不另发请求。
  // 所有接口/参数/判定一行未动，只是把原来一条长瀑布重排进卡片（两壳逐字节一致·锁：test_liquid_kb_tabs_identical）。
  const { w: kbW } = useResponsive();
  const [kbTab, setKbTab] = useState<string>(() => _kbTake() || "docs");
  useEffect(() => {
    const on = (e: any) => { const k = String(e?.detail || ""); if (k) { setKbTab(k); _kbTake(); } };
    window.addEventListener(KB_TAB_EVT, on);
    return () => window.removeEventListener(KB_TAB_EVT, on);
  }, []);
  const [kbRedN, setKbRedN] = useState(0);       // 价格红线页签徽标：待核对品类数（RedlineBlock 回报）
  const [kbInboxN, setKbInboxN] = useState(0);   // 主题页与收件箱页签徽标：待确认条数（InboxBlock 回报）
  if (v === "kb") {
    const LC: any = { 对外: GREEN, 内部: GOLD, 机密: RED };
    const shown = kbItems.filter((d) => !kbGone.includes(d.name)).filter((d) => kbScope === "全部" || (kbLevelOv[d.name] || d.level) === kbScope);
    const docN = kbItems.filter((d) => !kbGone.includes(d.name)).length;
    const pane = (k: string): any => ({ display: kbTab === k ? "block" : "none" });
    const upLbl = busy === "kbup" ? (kbBatch ? `${t("入库中")} ${kbBatch} ${t("批")}…` : t("入库中…")) : <><UpIcon />{t("上传资料")}</>;
    // 悬停引导：停留约 350ms 出示意卡；点击照常选文件
    const kbGuide = (b: any) => (
      <HoverGuide id="kb-upload" kind="kb" acc={GOLD} title={t("传资料，AI 就按资料回答")}
        desc={t("选中文件就自动入库，之后问 AI，它就按您的资料来答。")}
        formats={t("PDF · Word · PPT · Excel · 文本 · 图片与扫描件 · 音视频 · zip")}>{b}</HoverGuide>);
    return (
      <>
        <Back />
        <KbTabs cur={kbTab} onPick={setKbTab} items={[
          ["docs", t("资料"), docN, false],
          ["redline", t("价格红线"), kbRedN || null, kbRedN > 0],   // 0 不挂徽标（没事就不打扰）
          ["topics", t("主题页与收件箱"), kbInboxN || null, false]]} />
        <div style={pane("docs")}>
        <div style={kbCols(kbW)}>
        <div style={KB_STACK}>
        <KbCard title={t("资料库")} count={docN} sub={t("对客可见 · 机密 AI 检索不到")}
          info={t("资料标「机密」后 AI 永远检索不到、只留档；对外/内部分级控制谁能问到 · 价格红线始终有效（受管制/敏感品类永远 0 价）。")}>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", margin: "4px 0 6px" }}>
          <SegSlide value={kbScope} label={t("密级")} accent={GOLD} options={["全部", "对外", "内部", "机密"].map((s) => [s, t(s)] as [string, string])} onChange={setKbScope} />
        </div>
        {shown.length === 0 ? (demo || docN > 0 ? <Empty text={t("该分类暂无资料")} /> : (
          <div style={{ textAlign: "center", padding: "34px 0 28px" }}>
            <div style={{ fontSize: 14.5, color: INK2, marginBottom: 14 }}>{t("还没有资料 · 上传后 AI 就能按资料回答")}</div>
            {kbGuide(<Btn onClick={() => kbFileRef.current?.click()}>{upLbl}</Btn>)}
            <div style={{ fontSize: 12.5, color: INK3, marginTop: 10 }}>{t("支持 zip 压缩包 · 整个文件夹请先打包成 zip · 也可用「建库向导」粘贴导入")}</div>
          </div>
        ))
          : shown.map((d) => (
            <div key={d.name} style={{ borderBottom: `1px solid ${LINE}`, padding: "9px 0" }}>
              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                <div style={{ flex: 1, minWidth: 0, fontSize: 14, color: INK, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{kbVis.running.some((x: any) => x.name === d.name) && <Tag c={GOLD}>{t("后台识别中")}</Tag>}{td(d.name)}{d.chunk_count ? <span title={t("已切成的可检索片段数——段数多少只与资料长度有关，不代表质量")} style={{ color: INK3, fontSize: 13 }}> · {t("切")} {d.chunk_count} {t("段")}</span> : null}
                  {d.superseded && <span title={d.superseded_by ? `${t("被「")}${td(d.superseded_by)}${t("」取代")}` : undefined} style={{ color: AMBER, fontSize: 13 }}> · {t("已被新版取代")}
                    <em onClick={async (e: any) => { e.stopPropagation(); if (!hasBackend()) return; try { await api.kbRestore(d.name); toast(t("已恢复正常检索")); setKbRestored((r) => [...r, d.name]); } catch { toast(t("恢复失败，请重试")); } }}
                      style={{ cursor: "pointer", color: GOLD, fontStyle: "normal", marginLeft: 6, textDecoration: "underline" }}>{kbRestored.includes(d.name) ? t("已恢复") : t("恢复")}</em></span>}
                </div>
                <select value={kbLevelOv[d.name] || d.level} onChange={(e) => kbSetLevel(d.name, e.target.value)}
                  style={{ fontSize: 12.5, fontFamily: SANS, color: LC[kbLevelOv[d.name] || d.level], background: "#fff", border: `1px solid ${LINE}`, borderRadius: 8, padding: "3px 6px" }}>
                  <option value="对外">{t("对外")}</option><option value="内部">{t("内部")}</option><option value="机密">{t("机密")}</option>
                </select>
                <span onClick={() => kbView(d.name)} style={{ cursor: "pointer", fontSize: 13.5, color: INK2 }}>{t("看")}</span>
                <span onClick={() => kbDel(d.name)} style={{ cursor: "pointer", fontSize: 13.5, color: INK3 }}>{t("删除")}</span>
              </div>
              <KbHitTag d={d} />
              {kbOpen === d.name && (() => {
                const o = kbOrig[d.name];
                const textBox = <div style={{ fontSize: 13, color: INK2, background: "rgba(127,127,127,.06)", borderRadius: 8, padding: "8px 11px", marginTop: 6, lineHeight: 1.6 }}>{demo ? d.full : (kbFull[d.name] || t("加载中…"))}</div>;
                if (demo || !o || o === "none") return <div>
                  {!demo && o === "none" && <div style={{ fontSize: 12.5, color: INK3, marginTop: 6 }}>{t("此资料入库较早未保留原件——重新上传一次即可预览原件。以下是 AI 读到的文字内容：")}</div>}
                  {textBox}</div>;
                const isPdf = o.mime.includes("pdf"), isImg = o.mime.startsWith("image/");
                return <div style={{ marginTop: 6 }}>
                  {isPdf && <iframe src={o.url} title={d.name} style={{ width: "100%", height: 480, border: `1px solid ${LINE}`, borderRadius: 8, background: "#fff" }} />}
                  {isImg && <img src={o.url} alt={d.name} style={{ maxWidth: "100%", borderRadius: 8, border: `1px solid ${LINE}` }} />}
                  {!isPdf && !isImg && <a href={o.url} download={d.name} style={{ fontSize: 13.5, color: GOLD, textDecoration: "underline" }}>{t("⬇ 下载原件（此格式暂不支持内嵌预览，下载后用本机软件打开）")}</a>}
                  <div onClick={() => setKbShowText((m) => ({ ...m, [d.name]: !m[d.name] }))} style={{ fontSize: 12.5, color: INK3, marginTop: 6, cursor: "pointer", textDecoration: "underline" }}>{kbShowText[d.name] ? t("收起 AI 读到的文字") : t("查看 AI 读到的文字（检索用）")}</div>
                  {kbShowText[d.name] && textBox}
                </div>;
              })()}
            </div>
          ))}
        </KbCard>
        </div>
        <div style={KB_STACK}>
        <KbCard title={t("上传")} sub={t("选中即自动入库")}>
          <div style={{ marginTop: 6, display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>{kbGuide(<Btn onClick={() => kbFileRef.current?.click()}>{upLbl}</Btn>)}
            <label style={{ fontSize: 13, color: INK2, display: "inline-flex", alignItems: "center", gap: 6 }}>{t("上传为")}
              <select value={kbUpLevel} onChange={(e) => setKbUpLevel(e.target.value)}
                style={{ fontSize: 13, fontFamily: SANS, color: LC[kbUpLevel], background: "#fff", border: `1px solid ${LINE}`, borderRadius: 8, padding: "4px 8px" }}>
                <option value="对外">{t("对外")}</option><option value="内部">{t("内部")}</option><option value="机密">{t("机密")}</option>
              </select></label></div>
          {kbUpLevel === "机密" && <div style={{ fontSize: 12.5, color: INK3, marginTop: 6 }}>{t("机密资料：AI 检索不到、只留档；识别只在本机做，永远不发到云端。")}</div>}
          {/* 次要四个=描边按钮；清空换新=危险操作红字 */}
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", margin: "12px 0 4px 0" }}>
            <Btn ghost icon="plus" onClick={() => setV("wizard")}>{t("建库向导")}</Btn>
            <Btn ghost icon="search" onClick={() => setV("research")}>{t("深度研究")}</Btn>
            <Btn ghost icon="target" onClick={kbSelfTest}>{busy === "kbtest" ? t("自测中…") : t("知识库自测 · 命中率")}</Btn>
            <Btn ghost danger icon="trash" onClick={kbDoClear}>{t("清空换新")}</Btn>
          </div>
          <div style={{ fontSize: 12.5, color: INK3, margin: "6px 0 4px" }}>{t("支持 PDF / Word / PPT / Excel / 文本 / 图片（含 iPhone HEIC）与扫描件 / 音视频 / zip，选中即自动入库；扫描件和图表会在后台自动精读。")}</div>
          <KbContextNote ink={INK} ink3={INK3} />
          {(kbVis.running.length > 0 || kbVis.phase === "loading") && (
            <div style={SEP}>
              <div style={{ fontSize: 13.5, fontWeight: 650, color: INK, marginBottom: 4 }}>{t("后台精读")} · {kbVis.running.filter((x: any) => x.stage === "queued").length} {t("份排队")}</div>
              {kbVis.running.filter((x: any) => x.stage !== "queued").map((x: any, i: number) => (
                <div key={`vr${i}`} style={{ fontSize: 13, color: INK2, padding: "3px 0" }}><Tag c={GOLD}>{x.stage === "loading_model" ? t("加载模型") : t("识别中")}</Tag>{td(x.name)}
                  {x.total > 0 && <span style={{ color: INK3 }}> · {t("第")} {Math.min(x.done + 1, x.total)}/{x.total} {x.stage === "figure" ? t("张图") : t("页")}</span>}</div>))}
              {(kbVis.phase === "loading" || kbVis.running.some((x: any) => x.stage === "loading_model")) && <div style={{ fontSize: 12.5, color: INK3, marginTop: 4 }}>{t("本机识别模型正在加载（首次约半分钟），加载完会自动继续")}</div>}
            </div>
          )}
          {kbReport && (
            <div style={SEP}>
              <div style={{ display: "flex", alignItems: "center", marginBottom: 6 }}>
                <div style={{ fontSize: 13.5, fontWeight: 650, color: INK, flex: 1 }}>{t("本次上传结果")}：{kbReport.ok.length} {t("份入库")} · {kbReport.failed.length} {t("份跳过")}{(kbReport.queued || []).length > 0 && <> · {(kbReport.queued || []).length} {t("份后台处理中")}</>}</div>
                <span onClick={() => setKbReport(null)} style={{ cursor: "pointer", color: INK3, fontSize: 15 }}>✕</span>
              </div>
              {!!kbReport.scans?.length && <ScanLine items={kbReport.scans} style={{ margin: "0 0 6px" }} />}
              {kbReport.ok.map((o: any, i: number) => (
                <div key={`ok${i}`} style={{ fontSize: 13, color: INK2, padding: "3px 0" }}><Tag c={GREEN}>{t("已入库")}</Tag>{td(o.name)} <span style={{ color: INK3 }}>· {t("切")} {o.chunks} {t("段")}</span></div>))}
              {(kbReport.queued || []).map((q: any, i: number) => (
                <div key={`q${i}`} style={{ fontSize: 13, color: INK2, padding: "3px 0" }}><Tag>{String(q.note || "").includes("识别") ? t("识别中") : t("转写中")}</Tag>{td(q.name)} <span style={{ color: INK3 }}>—— {td(q.note || t("后台转写中"))}</span></div>))}
              {kbReport.failed.map((f: any, i: number) => (
                <div key={`f${i}`} style={{ fontSize: 13, color: INK2, padding: "3px 0" }}><Tag c={RED}>{t("跳过")}</Tag>{td(f.name)} <span style={{ color: INK3 }}>—— {td(f.note || "")}</span></div>))}
              {kbReport.failed.length > 0 && <div style={{ fontSize: 12.5, color: INK3, marginTop: 6 }}>{t("没读出文字的：请换更清晰的照片或扫描件，或检查文件是否加密、损坏后重传。")}</div>}
            </div>
          )}
          {kbLedgerWarn && (
            <div style={{ marginTop: 10, fontSize: 13, color: INK2, lineHeight: 1.7 }}>
              <Tag c={AMBER}>{t("请留意")}</Tag>{td(kbLedgerWarn)}
            </div>
          )}
        </KbCard>
        {kbTest && (
        <KbCard title={t("知识库自测")} sub={t("按你的资料自动出题，测 AI 能不能查到")}>
            {(kbTest.phase === "gen" || kbTest.phase === "eval") && (
              <>
                <div style={{ fontSize: 13.5, color: INK, margin: "6px 0" }}>
                  {kbTest.phase === "gen" ? t("① 正在按你的资料出题…（约 1-2 分钟）")
                    : `${t("② 逐题检索验证中")} ${kbTest.done || 0} / ${kbTest.total || 0}${kbTest.hit != null ? ` · ${t("已命中")} ${kbTest.hit}` : ""}`}
                </div>
                <div className="qk-pxbar" style={{ height: 6, borderRadius: 3, background: "rgba(127,127,127,.12)", overflow: "hidden" }}>{/* 浅色外壳=像素条（老版无 .qk-calm 原样） */}
                  <div style={{ height: "100%", width: kbTest.phase === "gen" ? "8%" : `${Math.round(((kbTest.done || 0) / Math.max(1, kbTest.total || 1)) * 100)}%`, ["--pw" as any]: kbTest.phase === "gen" ? "8%" : `${Math.round(((kbTest.done || 0) / Math.max(1, kbTest.total || 1)) * 100)}%`, background: GOLD, transition: "width .6s" }} />
                </div>
                <div style={{ fontSize: 12.5, color: INK3, marginTop: 6 }}>{t("后台运行，可以离开这个页面，回来结果还在。")}</div>
              </>
            )}
            {kbTest.phase === "done" && kbTest.last && (
              <>
                <div style={{ fontSize: 15, color: INK, fontWeight: 700, marginTop: 6 }}>
                  {t("知识库命中率")} {Math.round((kbTest.last.recall ?? 0) * 100)}%
                  <span style={{ fontSize: 12.5, fontWeight: 400, color: INK3, marginLeft: 8 }}>
                    {t("共")} {kbTest.last.n} {t("题")}{kbTest.last.hit != null ? ` · ${t("命中")} ${kbTest.last.hit}` : ""}
                    {kbTest.last.sources_total != null && kbTest.last.sources_total >= 0 ? ` · ${t("覆盖资料")} ${kbTest.last.sources_covered ?? 0}/${kbTest.last.sources_total}` : ""}
                  </span>
                </div>
                {kbTest.last.sources_total != null && kbTest.last.sources_total >= 0 && (kbTest.last.sources_covered ?? 0) < kbTest.last.sources_total && (
                  <div style={{ fontSize: 13, color: RED, marginTop: 6 }}>
                    {t("有")} {kbTest.last.sources_total - (kbTest.last.sources_covered ?? 0)} {t("篇资料本轮没被出到题（出题失败）——分数不代表这些资料，建议重跑自测")}
                  </div>
                )}
                {(kbTest.last.misses || []).length > 0 ? (
                  <>
                    <div style={{ fontSize: 13, color: INK2, margin: "10px 0 6px" }}>{t("没命中的题目（AI 答不准的地方，建议补资料；补完点某题即可单独重测）：")}</div>
                    <div style={{ maxHeight: 220, overflowY: "auto", display: "flex", flexDirection: "column", gap: 6 }}>
                      {(kbTest.last.misses || []).map((m: any, i: number) => {
                        const re = kbRe[i];
                        return (
                          <div key={i} onClick={() => recheckMiss(i, m)}
                            style={{ fontSize: 13, color: INK2, borderBottom: `1px solid ${LINE}`, padding: "7px 0",
                              lineHeight: 1.5, cursor: typeof m === "object" && m.q ? "pointer" : "default" }}>
                            <div style={{ color: INK, display: "flex", gap: 8, alignItems: "baseline" }}>
                              <span style={{ flex: 1 }}>{typeof m === "string" ? m : m.q}</span>
                              <span style={{ fontSize: 13, color: re?.busy ? INK3 : (re?.hit === true ? GREEN : re?.hit === false ? "#c0574f" : INK3), flexShrink: 0 }}>
                                {re?.busy ? t("重测中…") : re?.hit === true ? t("✓ 现在已命中") : re?.hit === false ? t("✗ 仍未命中") : t("点击重测")}</span>
                              <span onClick={(e) => { e.stopPropagation(); markNA(typeof m === "string" ? m : m.q, !naSet.includes(typeof m === "string" ? m : m.q)); }}
                                style={{ fontSize: 13, flexShrink: 0, cursor: "pointer",
                                  color: naSet.includes(typeof m === "string" ? m : m.q) ? GOLD : INK3 }}>
                                {naSet.includes(typeof m === "string" ? m : m.q) ? t("已标不适用·撤销") : t("不适用")}</span>
                            </div>
                            {typeof m === "object" && m.expected && (
                              <div style={{ fontSize: 12.5, color: INK3, marginTop: 3 }}>{t("答案应在")}「{td(m.expected)}」{(m.got || []).length ? ` · ${t("实际检索到")}：${(m.got || []).map((g: string) => td(g)).join("、")}` : ` · ${t("没检索到任何资料")}`}</div>
                            )}
                            {re && !re.busy && re.hit === false && (re.got || []).length > 0 && (
                              <div style={{ fontSize: 12.5, color: INK3, marginTop: 3 }}>{t("重测检索到")}：{(re.got || []).map((g: string) => td(g)).join("、")}</div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </>
                ) : (
                  <div style={{ fontSize: 13, color: GREEN, marginTop: 8 }}>{t("全部命中 ✓ 知识库很健康")}</div>
                )}
                {/* 上线闸三：未命中逐条处理完 且 有效分数 100（标「不适用」的题剔除分母） */}
                {kbReady && (
                  <div style={{ marginTop: 10, fontSize: 13, lineHeight: 1.7,
                    color: kbReady.ok ? GREEN : (kbReady.over_dismiss ? "#c0574f" : INK2) }}>
                    {kbReady.ok ? <><Tag c={GREEN}>{t("通过")}</Tag>{t("自测已通过（可以上线）")}</>
                      : <><Tag c={AMBER}>{t("待处理")}</Tag>{td(kbReady.hint || "")}</>}
                    {kbReady.dismissed > 0 && (
                      <span style={{ color: INK3 }}>
                        {" · "}{t("已标不适用")} {kbReady.dismissed}{t("道")}
                        {" · "}{t("有效得分")} {Math.round((kbReady.effective_recall || 0) * 100)}%
                      </span>
                    )}
                  </div>
                )}
              </>
            )}
            {kbTest.phase === "done" && !kbTest.last && (
              <div style={{ fontSize: 13, color: INK3, marginTop: 6 }}>{t("暂无结果，请重试")}</div>
            )}
        </KbCard>
        )}
        {/* 文件级零遗漏：交上来的每一份都有明确状态，一份都不许静默消失（上线闸①看这里） */}
        {kbFiles?.items?.length > 0 && (
        <KbCard title={t("处理情况")} action={<KbPill ok={!!kbFiles.gate?.pass}>{kbFiles.gate?.pass ? t("全部处理完") : t("有待处理")}</KbPill>}>
            {!kbFiles.gate?.pass && (
              <div style={{ fontSize: 13, color: INK2, margin: "6px 0 8px", lineHeight: 1.6 }}>
                <Tag c={AMBER}>{t("待处理")}</Tag>{td(kbFiles.gate?.reason || "")}
              </div>
            )}
            {kbFiles.items.slice(0, 50).map((f: any) => {
              const col = f.status === "ok" ? GREEN : f.status === "failed" ? "#c0574f" : INK3;
              const zh: any = { ok: t("已入库"), queued: t("转写中"), failed: t("未成功"), ignored: t("已忽略") };
              return (
                <div key={f.name} style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <Row left={td(f.name)} right={`${zh[f.status] || f.status}${f.chunks ? ` · ${f.chunks} ${t("片")}` : ""}`}
                      rcolor={col} sub={f.note ? td(f.note) : undefined} />
                  </div>
                  {/* queued 也要给出口：转写任务若被重启/中断打断，这一行会一直显示「转写中」
                      而后台其实没有任务在跑，上线闸① 因此永久红——老板必须能自己重传或忽略。
                      （后台已有 60s 孤儿清点会自动翻成「未成功」，这里是老板等不及时的手动出口） */}
                  {(f.status === "failed" || f.status === "queued") && (
                    <>
                      <span onClick={() => kbFileRef.current?.click()} style={{ flex: "0 0 auto", cursor: "pointer", color: GOLD, fontSize: 13, fontWeight: 700 }}>{t("重传这份")}</span>
                      <span onClick={() => ignoreFile(f.name)} style={{ flex: "0 0 auto", cursor: "pointer", color: INK3, fontSize: 13 }}>{t("忽略")}</span>
                    </>
                  )}
                </div>
              );
            })}
        </KbCard>
        )}
        <WizardHistoryBlock card />
        </div>
        </div>
        </div>
        <div style={pane("redline")}>
          <div id="qk-redline-sec" style={{ scrollMarginTop: 12 }} />
          <RedlineBlock onPending={setKbRedN} />
        </div>
        <div style={pane("topics")}>
          <div style={kbCols(kbW)}>
            <div style={KB_STACK}><TopicPagesBlock /></div>
            <div style={KB_STACK}><InboxBlock onCount={setKbInboxN} /></div>
          </div>
        </div>
        <input ref={kbFileRef} type="file" multiple accept=".pdf,.doc,.docx,.wps,.rtf,.odt,.pages,.ppt,.pptx,.dps,.key,.odp,.xls,.xlsx,.et,.numbers,.ods,.csv,.tsv,.txt,.md,.json,.html,.htm,.zip,.dwg,.dxf,.gbr,.ger,.gtl,.gbl,.gto,.gbo,.gts,.gbs,.gtp,.gbp,.gko,.gm1,.drl,.xln,.kicad_pcb,.kicad_sch,.sch,.brd,.pcbdoc,.schdoc,.xml,.cvg,.tgz,.step,.stp,.igs,.iges,.stl,.obj,.3mf,.hex,.s19,.srec,.sldprt,.sldasm,.slddrw,.prt,.catpart,.catproduct,.ipt,.iam,.x_t,image/*,.jpg,.jpeg,.png,.gif,.webp,.bmp,.tif,.tiff,.heic,.heif,.avif,.jxl,.apng,.svg,.dng,.cr2,.cr3,.nef,.arw,.raf,.rw2,.orf,.pef,.srw,audio/*,.mp3,.wav,.m4a,.aac,.ogg,.opus,.flac,.amr,.wma,.silk,.slk,.aiff,.caf,video/*,.mp4,.mov,.m4v,.avi,.mkv,.webm,.wmv,.flv,.mts,.m2ts,.mxf,.3gp,.insv"
          style={{ display: "none" }} onChange={(e) => kbDoUpload(Array.from(e.target.files || []))} />
      </>
    );
  }
  // ── 知识库页签版·资料页 结束 ──
  if (v === "wizard") return (
    <>
      <BackKb />
      <Sect note={t("AI 自动分类 + 抽 FAQ")}>{t("建库向导")}</Sect>
      <div style={{ fontSize: 12.5, color: INK3, margin: "2px 0 8px", lineHeight: 1.6 }}>{t("这里粘贴「文字」资料（复制一段公司介绍/制度/话术贴进来），AI 自动分类（对外/对内/机密/业务/人设）+ 抽取 FAQ，预览确认后入库。PDF/Word 等「文件」不用粘贴——回上一页点「⇪ 上传资料」直接选文件即可。")}</div>
      <Area ph={t("把公司介绍 / 资质 / 配送政策 / 产品资料… 粘贴进来，AI 自动整理入库")} value={wizText} onChange={(e: any) => setWizText(e.target.value)} />
      <div style={{ display: "flex", gap: 10, marginTop: 12, flexWrap: "wrap" }}><Btn onClick={doPropose}>{busy === "wiz" ? t("分类中…") : t("AI 自动分类入库")}</Btn></div>
      {wizJob && (<>
        <Sect>{t("预览 · AI 分类结果")}</Sect>
        {/* 普查#1：后端契约是 {job_id, preview:[{name,scope,summary,will_ingest,faq_count}]}——
            原来读的 items/proposals/.id 三个键全对不上：LLM 真跑了、积分真扣了、任务真进库停在
            draft，界面却永远停在「稍候」、确认按钮永不出现。 */}
        {(wizJob.preview || []).length
          ? (wizJob.preview || []).map((it: any, i: number) => <Row key={i} left={`${td(it.name || "")} → ${td(it.scope || "")}${it.summary ? ` · ${td(it.summary)}` : ""}${it.faq_count ? ` · FAQ×${it.faq_count}` : ""}`} right={it.will_ingest === false ? t("不入库·仅建议") : t("✓ 入库")} rcolor={it.will_ingest === false ? RED : GREEN} />)
          : <Empty text={td(wizJob.error || wizJob.note || t("没有可处理的资料，请检查后重试"))} />}
        {wizJob.note && (wizJob.preview || []).length ? <div style={{ fontSize: 12.5, color: RED, marginTop: 6 }}>{td(wizJob.note)}</div> : null}
        {(wizJob.rejected || []).length ? (<>
          <Sect note={t("按提示修改后重传")}>{t("未入库明细")}</Sect>
          {(wizJob.rejected || []).map((rj: any, i: number) => <Row key={i} left={td(rj.name || "")} right={t("未入库")} rcolor={RED} sub={td((rj.issues || []).map((x: any) => String(x)).join("；"))} />)}
        </>) : null}
        {wizJob.job_id && <div style={{ marginTop: 12 }}><Btn onClick={async () => { try { const r: any = await api.kbWizardConfirm(Number(wizJob.job_id)); if (r?.rejected?.length) { toast(td(r.note || t("部分资料未入库，请修改后重传"))); setWizJob({ rejected: r.rejected, ingested: r.ingested }); } else { toast(t("已按分类入库")); setWizJob(null); } } catch (e: any) { toast(td(e?.detail || t("入库失败，请重试"))); } }}>{t("确认入库")}</Btn></div>}
      </>)}
    </>
  );
  if (v === "research") return (
    <>
      <BackKb />
      <Sect note={t("拆子问题 · 跨多篇综合 · 带出处")}>{t("深度研究")}</Sect>
      <div style={{ fontSize: 12.5, color: INK3, margin: "2px 0 8px", lineHeight: 1.6 }}>{t("复杂问题交给 AI 深度研究：自动拆成子问题、跨多篇资料综合、答案带出处可追溯。")}</div>
      <input value={rq} onChange={(e) => setRq(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") doResearch(); }} placeholder={t("例：我们和竞品在配送时效和资质上的差异？")} style={{ width: "100%", boxSizing: "border-box", padding: "11px 14px", borderRadius: 12,
        border: `1px solid ${LINE}`, background: "rgba(255,255,255,0.5)", color: INK, fontSize: 13, fontFamily: SANS, outline: "none" }} />
      <div style={{ marginTop: 12 }}><Btn onClick={doResearch}>{busy === "rq" ? t("研究中…") : t("开始深度研究")}</Btn></div>
      {busy === "rq" && rqStage && (
        <div style={{ marginTop: 10, fontSize: 12, color: INK2, display: "flex", alignItems: "center", gap: 8 }}>
          <span style={{ width: 8, height: 8, borderRadius: 4, background: GOLD, display: "inline-block", animation: "breathe 1.2s ease-in-out infinite" }} />
          {rqStage}
        </div>
      )}
      {rqOut && (<>
        <Sect>{t("研究结果")}</Sect>
        <div style={{ fontSize: 13.5, color: INK, lineHeight: 1.8, padding: "2px 0" }}><RichText text={td(rqOut.answer || rqOut.summary || t("（无结果）"))} /></div>
        {rqOut.answer && <div style={{ marginTop: 10 }}><Btn onClick={doResearchExport}>{busy === "rqexp" ? t("导出中…") : t("导出 Word 报告")}</Btn></div>}
        <AiNote color={INK3} style={{ textAlign: "left", marginTop: 14 }} />
      </>)}
    </>
  );
  if (v === "assets") return (
    <>
      <Back />
      <Sect note={t("全团队共享 · 可直接复用")}>{t("团队资产沉淀")} · {tn(assetTotal, "份")}</Sect>
      {!assets.length && <Empty text={t("暂无沉淀，AI 产出的好话术/SOP 会自动攒在这")} />}
      {/* 列表页统一做法：按天分组 + 类型标签 + 复用次数胶囊 + 按类型筛选；创建人不露机器编号 */}
      {!!assets.length && (() => {
        const kinds: string[] = []; assets.forEach((a: any) => { const k0 = String(a.kind || ""); if (k0 && !kinds.includes(k0)) kinds.push(k0); });
        return <RecList style={QS_VARS} accent={GOLD} items={assets} ts={(a: any) => a.updated_at} facet={(a: any) => String(a.kind || "")}
          order={kinds.map((k0): [string, string] => [k0, k0])}
          row={(a: any, i, first) => {
            const n = Number(a.use_count ?? a.reuse ?? a.reuse_count ?? 0) || 0;
            return <QsRow key={a.id ?? i} i={i} first={first} lead={<span className="qs-glyph"><QsIcon name="book" /></span>}
              title={<span className="qs-ap-tt">{a.kind ? <QsKind>{t(a.kind)}</QsKind> : null}<span>{td(a.title || a.name || "")}</span></span>}
              desc={[person(a.created_by), hm(toDate(a.updated_at))].filter(Boolean).join(" · ") || undefined}
              right={<QsPill tone={n ? "acc" : "off"}>{t("复用")} {n}</QsPill>} />;
          }} />;
      })()}
      <div style={{ fontSize: 12.5, color: INK3, marginTop: 14, lineHeight: 1.6 }}>{t("AI 同事产出的好报价 / 方案模板 / 话术 / SOP 会沉淀在这，全团队共享、可直接复用——越攒越省事。")}</div>
    </>
  );
  if (v === "history") return (
    <>
      <Back />
      <Sect note={t("全员对话永久留底 · 仅老板可见")}>{t("历史会话")}</Sect>
      {/* 组织架构：经理收窄为只看自己的对话原文，老板保持现状——页面上明说口径 */}
      <div style={{ fontSize: 12.5, color: INK3, margin: "-2px 0 10px", lineHeight: 1.6 }}>{t("经理和员工只能看自己的对话原文；上级看不到下属和 AI 的聊天原文（团队只看工作记录）")}</div>
      <AuditChainCard />
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, margin: "2px 0 10px", flexWrap: "wrap" }}>
        <div style={{ fontSize: 12.5, color: INK, display: "flex", alignItems: "center", gap: 8 }}>
          {t("保留时长")}
          <select value={retain ?? 0} onChange={(e) => setRetention(Number(e.target.value))}
            style={{ fontSize: 12.5, fontFamily: SANS, color: INK, background: "rgba(255,255,255,0.6)", border: `1px solid ${LINE}`, borderRadius: 8, padding: "4px 8px", outline: "none" }}>
            <option value={0}>{t("永久保留")}</option><option value={365}>{t("1 年")}</option><option value={180}>{t("180 天")}</option><option value={90}>{t("90 天")}</option><option value={30}>{t("30 天")}</option>
          </select>
          <span style={{ fontSize: 12.5, color: INK3 }}>{t("过期自动清理（默认永久不删）")}</span>
        </div>
        <Tag c={GREEN}>{t("已加密")}</Tag>
      </div>
      <div style={{ display: "flex", gap: 8, marginBottom: 10 }}>
        <Btn onClick={doCompact}>{mcOpen ? t("整理中…") : t("整理记忆 · 归纳旧对话成要点")}</Btn>
      </div>
      {mcOpen && <MemoryCompactModal run={() => api.memoryCompact()} onClose={() => setMcOpen(false)} />}
      {!convs.filter((c) => !hidConv.includes(c.id)).length && <Empty text={t("暂无历史会话")} />}
      {/* 列表页统一做法：按天分组 + 同事头像 + 条数与时分；点一行展开完整消息（原样） */}
      {!!convs.filter((c) => !hidConv.includes(c.id)).length && <RecList style={QS_VARS} accent={GOLD} items={convs.filter((c) => !hidConv.includes(c.id))} ts={(c: any) => c.last_at}
        row={(c: any, i, first) => {
          const who = AGENT_ZH[c.agent] || t(AGENT_SVC[c.agent] || "") || t("AI 同事");   // 服务名（concierge 等）不给老板看
          const body = demo ? (c.msgs || []) : (convBody[c.id] || []);
          // 同事头像 = 像素动态头像（认不出的「AI 同事」兜底仍是首字母）
          return <QsRow key={c.id} i={i} first={first} onClick={() => openConversation(c.id)} lead={agentPixelName(who) ? <AgentPixel agent={who} size={30} seed={c.id} style={{ marginTop: 1 }} /> : <QsAva name={who} />}
            title={<span style={{ fontWeight: 500 }}>{td(c.title || "") || t("对话")}</span>}
            desc={[who, c.msg_count ? `${tn(c.msg_count, "条")}` : "", hm(toDate(c.last_at))].filter(Boolean).join(" · ")}
            right={<QsLink onClick={() => delConversation(c.id)}>{t("删除")}</QsLink>}>
            {openConv === c.id && (
              <div style={{ padding: "8px 0 2px", display: "flex", flexDirection: "column", gap: 6 }}>
                {body.length ? body.map((m: any, j: number) => <div key={j} style={{ fontSize: 13, color: INK2, background: "rgba(24,23,29,0.035)", borderRadius: 8, padding: "7px 11px", lineHeight: 1.5 }}>{typeof m === "string" ? m : `${m.role === "user" ? "" : "AI："}${td(m.content || "")}`}</div>)
                  : <div style={{ fontSize: 13, color: INK3, padding: "4px 0" }}>{t("加载中…")}</div>}
              </div>
            )}
          </QsRow>;
        }} />}
      <div style={{ fontSize: 12.5, color: INK3, marginTop: 14, lineHeight: 1.6 }}>{t("点行展开看完整消息；会话加密存储，保留时长、谁可查、删除均由企业自控。")}</div>
    </>
  );
  if (v === "exp") return (
    <>
      <Back />
      <Sect note={t("喂成交/流失 → AI 提炼洞察 + 话术/避坑")}>{t("经验沉淀引擎")}</Sect>
      {/* 计费只按积分：所有企业可用，按实际用量扣积分 */}
      <div style={{ fontSize: 12.5 + FZ, color: INK3, padding: "2px 0 8px", lineHeight: 1.6 }}>{t("提炼经验和平时用 AI 同事一样，按实际用量扣积分，没有额外收费。")}</div>
      {/* 多模态录入(KB2.0·不光打字·文件/图/截图/音视频都收):提取文本回填框里,老板看过再提炼 */}
      <input ref={expFileRef} type="file" multiple style={{ display: "none" }}
        accept=".pdf,.docx,.pptx,.xlsx,.txt,.md,.csv,.png,.jpg,.jpeg,.webp,.bmp,.mp3,.wav,.m4a,.aac,.ogg,.mp4,.mov,.avi,.mkv"
        onChange={async (e: any) => {
          const fs = Array.from(e.target.files || []) as File[];
          e.target.value = "";
          if (!fs.length) return;
          if (!hasBackend()) return toast(t("演示模式 · 连接后端后可用"));
          setBusy("expFile"); toast(t("识别中…音视频转写会久一些"));
          try {
            const r = await api.experienceExtractFile(fs);
            let got = 0;
            for (const f of (r?.files || [])) {
              if (f.text) { got++; (expFileTarget.current === "lost" ? setExpLost : setExpWon)((v: string) => (v ? v + "\n\n" : "") + `【${f.name}】\n${f.text}`); }
              for (const n of (f.notes || [])) toast(`《${td(f.name)}》${td(n)}`);
            }
            if (got) toast(`${got} ${t("份已提取，请核对内容后再提炼")}`);
            else if (!(r?.files || []).some((f: any) => f.notes?.length)) toast(t("没识别出文字内容"));
          } catch { toast(t("提取失败，请重试")); } finally { setBusy(""); }
        }} />
      <div style={{ fontSize: 12.5, color: INK, margin: "4px 0 6px", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <span>{t("成交记录（每条空一行隔开）")}</span>
        <span onClick={() => { expFileTarget.current = "won"; expFileRef.current?.click(); }} style={{ cursor: "pointer", fontSize: 12.5, color: GOLD }}>{busy === "expFile" ? t("识别中…") : t("传文件/图/录音提取")}</span>
      </div>
      <Area ph={t("例：客户A，老客户，聊了3次，问了售后后成交…")} value={expWon} onChange={(e: any) => setExpWon(e.target.value)} />
      <div style={{ fontSize: 12.5, color: INK, margin: "12px 0 6px", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <span>{t("流失记录")}</span>
        <span onClick={() => { expFileTarget.current = "lost"; expFileRef.current?.click(); }} style={{ cursor: "pointer", fontSize: 12.5, color: GOLD }}>{busy === "expFile" ? t("识别中…") : t("传文件/图/录音提取")}</span>
      </div>
      <Area ph={t("例：客户B，报价后就不回了，最后说再考虑考虑…")} value={expLost} onChange={(e: any) => setExpLost(e.target.value)} />
      <div style={{ display: "flex", gap: 10, marginTop: 14, flexWrap: "wrap", alignItems: "center" }}>
        <Btn onClick={() => doAnalyze()}>{busy === "exp" ? t("提炼中…") : t("提炼经验")}</Btn>
        {/* 「过一遍」(KB2.0·取代「从会话历史提取」):手动触发·先预告积分再跑 */}
        <Btn ghost onClick={() => doSweep()}>{busy === "sweepEst" ? t("估算中…") : busy === "sweep" ? t("整理中…") : t("过一遍近期对话")}</Btn>
        {/* 「进化」:储备≥1 即可按(不设门槛)·一键吸收全部储备 */}
        <Btn ghost onClick={doEvolve} disabled={!evoReserve?.can_evolve || busy === "evolve"}>
          {busy === "evolve" ? t("进化中…") : `${t("进化")}${evoReserve?.reserve_items ? ` · ${t("储备")} ${tn(evoReserve.reserve_items, "条")}` : ""}`}
        </Btn>
        {!!evoReserve?.inbox_reports && (
          <Tag c={AMBER}>{evoReserve.inbox_reports} {t("份沉淀待您确认")}</Tag>
        )}
      </div>
      {evoReserve?.sweep_remind && (
        <div style={{ fontSize: 12.5, color: INK3, marginTop: 8 }}>{t("有一阵子没「过一遍」了，近期对话攒着呢——想整理时按一下，会先告诉您预计消耗。")}</div>
      )}
      {sweepEst && (
        <div style={{ ...SEP, fontSize: 13, color: INK, lineHeight: 1.8 }}>
          {t("将分析")} <b>{sweepEst.conversations ?? 0}</b> {t("段近期对话，预计消耗约")} <b>{sweepEst.points_estimate ?? "-"}</b> {t("积分")}
          <div style={{ fontSize: 12.5, color: INK3 }}>{td(sweepEst.note || "")}</div>
          <div style={{ display: "flex", gap: 10, marginTop: 8 }}>
            <Btn onClick={() => doSweep(true)}>{t("确认过一遍")}</Btn>
            <Btn ghost onClick={() => setSweepEst(null)}>{t("先不了")}</Btn>
          </div>
        </div>
      )}
      {analyzed && (analyzed.demo ? (
        <>
          <Sect note={t("AI 洞察 · 原始记录不留存")}>{t("提炼结果")}</Sect>
          <Row left={t("成交关键：售后承诺前置 + 第 3 次沟通促单")} />
          <Row left={t("高潜信号：主动问账期/配送的客户转化更高")} />
          <Row left={t("流失主因：报价后跟进断档超过 48 小时")} right={t("需注意")} rcolor={RED} />
        </>
      ) : (
        <>
          <Sect note={t("AI 洞察 · 原始记录不留存")}>{t("提炼结果")}</Sect>
          {_arr(analyzed.insights ?? analyzed.report?.insights).length
            ? _arr(analyzed.insights ?? analyzed.report?.insights).map((s: any, i: number) => <Row key={i} left={td(_asStr(s))} />)
            : _arr(analyzed.items).length
              // 后端契约是 {report: 文本, items: [{type,title,content}]}——原来两个都没渲染，真提炼结果永远落到「已生成洞察」四个字上。
              // 条目一条条列，报告全文附后。
              ? <>
                  {_arr(analyzed.items).map((it: any, i: number) => <Row key={i} left={td(`【${_asStr(it?.type) || t("经验")}】${_asStr(it?.title)}`)} sub={it?.content ? td(_asStr(it.content)) : undefined} />)}
                  {typeof analyzed.report === "string" && analyzed.report ? <div style={{ fontSize: 12.5, color: INK3, lineHeight: 1.8, whiteSpace: "pre-wrap", marginTop: 8 }}>{td(analyzed.report)}</div> : null}
                </>
              : <div style={{ fontSize: 13, color: INK, lineHeight: 1.8, whiteSpace: "pre-wrap" }}>{td((typeof analyzed.report === "string" && analyzed.report) || analyzed.summary || analyzed.error || t("已生成洞察"))}</div>}
          {(analyzed.report_id || analyzed.id) && (
            <div style={{ marginTop: 12 }}><Btn onClick={async () => { try { const rr = await api.experienceConfirm(Number(analyzed.report_id || analyzed.id)); const ev = rr?.evolution || {}; toast(ev?.queued ? t("已沉淀 · 稍后自动同步给 AI 同事（越聊越懂）") : t("已沉淀 · AI 将吸收这些经验（越聊越懂）")); } catch { toast(t("沉淀失败，请重试")); } }}>{t("确认沉淀")}</Btn></div>
          )}
        </>
      ))}
      <div style={{ fontSize: 12.5, color: INK3, marginTop: 12, lineHeight: 1.6 }}>{t("原始记录分析后不留存，只沉淀提炼结果 · 价格红线始终有效（受管制/敏感品类永远 0 价）。")}</div>
    </>
  );
  return (
    <>
      <Sect note={approvals?.pending ? `${approvals.pending} ${t("单待批")}` : t("暂无待批")}>{t("待我审批")}</Sect>
      {(() => {
        const items = (approvals?.items || []).filter((a: any) => a.status === "PENDING");
        if (!items.length) return <Empty text={demo ? t("演示模式 · 无待批单") : t("没有待批的审批单 · AI 同事遇到大额/特批会在这里等你点头")} />;
        return items.slice(0, 8).map((a: any) => (
          <div key={a.ticket} style={{ display: "flex", alignItems: "center", gap: 10, padding: "8px 0", borderBottom: `1px solid ${LINE}` }}>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontSize: 13, color: INK, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>#{a.ticket} · {td(a.task)}</div>
              <div style={{ fontSize: 11, color: INK3 }}>{td(a.reason)}{a.requester ? ` · ${t("申请人")} ${td(a.requester)}` : a.requester_masked ? ` · ${t("申请人")} ${t("某员工")}` : ""}</div>
            </div>
            {/* 对外发布单只能在内容中心预览里批准：「批准」换成「去预览」（确定性跳页·老版壳无内容中心页→说明去哪）；驳回不限 */}
            {isPubApproval(a) ? <Btn onClick={() => { openContentDraft({ ticket: Number(a.ticket) }); if (_sysNav) _sysNav("内容中心"); else toast(t("这是对外发布单，请到「内容中心」打开预览，看过成片和正文后再点「确认发布」。")); }}>{t("去预览")}</Btn>
              : <Btn onClick={async () => { try { await api.approvalsDecide(a.ticket, "approve"); toast(t("已批准 #") + a.ticket); refreshApprovals(); } catch { toast(t("操作失败，请重试")); } }}>{t("批准")}</Btn>}
            <Btn ghost onClick={async () => { try { await api.approvalsDecide(a.ticket, "reject"); toast(t("已驳回 #") + a.ticket); refreshApprovals(); } catch { toast(t("操作失败，请重试")); } }}>{t("驳回")}</Btn>
          </div>
        ));
      })()}
      {/* 批准后接着办时还要再批一次的单（后端 outcome=again）——原来批完就从这里消失、只剩一句「已批准」；现在留一行如实写「已
          批准 · 还要再批一次」（新的那张待批单就在上面，批准后系统自动接着办）。判定与文字同审批记录（ApprovalSheets）。 */}
      {againRows(approvals?.items).map((a: any) => (
        <div key={`again-${a.ticket}`} style={{ display: "flex", alignItems: "center", gap: 10, padding: "8px 0", borderBottom: `1px solid ${LINE}` }}>
          <div style={{ flex: 1, minWidth: 0, fontSize: 13, color: INK3, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>#{a.ticket} · {td(a.task)}</div>
          <span style={{ flex: "0 0 auto", fontSize: 12, color: INK }}>{t(statusLabel(a)[0])}</span>
        </div>
      ))}
      <Sect note={`${t("涉险")} ${mon?.summary?.employees_with_risk ?? 0} ${t("人 · 待处理高危")} ${mon?.summary?.open_high_alerts ?? 0}`}>{t("员工行为监控")}</Sect>
      {(() => { const ppl = demo ? DEMO_MON.people : (mon?.people || []); return !ppl.length ? <Empty text={t("暂无异常行为")} /> : ppl.slice(0, 5).map((p: any, i: number) => {
        const f = p.findings?.[0];
        return <Row key={i} left={`${p.name ? td(p.name) : t("员工")} · ${(f?.event && t(f.event)) || (f?.category && t(f.category)) || t("行为正常")}`} right={p.risk_total ? `${tn(p.risk_total, "次")}${f?.acked ? " ✓ " + t("已核实") : ""}` : t("正常")} rcolor={f?.acked ? GREEN : (p.risk_total ? GOLD : GREEN)} />;
      }); })()}
      {(() => {
        const members = demo ? DEMO_USAGE.members : (usage?.members || []);
        const agents = demo ? DEMO_USAGE.agents : (usage?.agents || []);
        if (!members.length && !agents.length) return <Empty text={t("暂无用量数据")} />;
        const maxM = Math.max(...members.map((m: any) => Number(m.points) || 0), 1);
        const maxA = Math.max(...agents.map((a: any) => Number(a.points) || 0), 1);
        return (
          <>
            <Sect note={t("近 30 天")}>{t("员工效能 · 人均消耗")}</Sect>
            {members.map((m: any, i: number) => <UseBar key={i} name={`${td(m.name)}${m.role ? " · " + t(RL[m.role] || m.role) : ""}`} calls={m.calls} score={Number(m.points || 0).toLocaleString()} pct={Math.round((Number(m.points) || 0) / maxM * 100)} />)}
            <Sect note={t("近 30 天")}>{t("AI 同事用量")}</Sect>
            {agents.map((a: any, i: number) => <UseBar key={i} name={agentLabel(a)} calls={a.calls} score={Number(a.points || 0).toLocaleString()} pct={Math.round((Number(a.points) || 0) / maxA * 100)} />)}
          </>
        );
      })()}
      <div onClick={() => setV("assets")} style={{ cursor: "pointer" }}>
        <Sect note={`${t("点击查看")} →`}>{t("团队资产沉淀")} · {tn(assetTotal, "份")}</Sect>
        {assets.length ? <Caps items={assets.slice(0, 6).map((a: any) => `${a.kind ? t(a.kind) + " " : ""}${td((a.title || a.name || "").slice(0, 10))}`)} /> : <Empty text={t("暂无沉淀")} />}
      </div>
      <Sect>{t("业务流程")}</Sect>
      {!flows.length && <Empty text={t("暂无进行中的流程（对 Nova 说「启动某客户的新客户流程」即可开跑）")} />}
      {flows.slice(0, 8).map((f: any, i: number) => (
        <Row key={i} left={`${td(f.subject)} · ${t(f.flow || "")}`}
          right={f.status === "done" ? t("已完成") : `${f.progress} · ${td(f.current_step || "")}`}
          sub={f.status === "running" ? `${f.idle_days ? `${t("已停滞")} ${tn(f.idle_days, "天")} · ` : ""}${t("台账有凭据自动推进 · 卡步会在群里点名")}` : ""} />
      ))}
      <Sect>{t("客户画像")}</Sect>
      {!profiles.length && <Empty text={t("暂无客户画像，AI 跟进后自动沉淀")} />}
      {profiles.slice(0, 8).map((p: any, i: number) => (
        <Row key={i} left={td(p.customer_name || p.name || "")}
          right={`${td(p.institution_type || "")}${p.cooperation_stage ? " · " + td(p.cooperation_stage) : ""}`}
          sub={[p.category_pref && `${t("偏好")} ${td(p.category_pref)}`, p.price_sensitivity && `${t("价格敏感")} ${td(p.price_sensitivity)}`, p.decision_maker && td(p.decision_maker)].filter(Boolean).join(" · ")} />
      ))}
      <div style={{ display: "flex", gap: 10, marginTop: 18, flexWrap: "wrap" }}>
        <Btn ghost onClick={() => setV("history")}>{t("历史会话(已加密)")}</Btn>
        <Btn ghost onClick={() => setV("exp")}>{t("经验沉淀引擎")}</Btn>
        <Btn ghost onClick={() => setV("kb")}>{t("知识库管理")}</Btn>
      </div>
      <div style={{ fontSize: 11, color: INK3, marginTop: 14, lineHeight: 1.6 }}>
        {t("仅记录使用情况（谁/何时/用了什么），不含聊天内容、不涉及任何价格 · 价格红线始终有效（受管制/敏感品类永远 0 价）。")}
      </div>
    </>
  );
}
function Toggle({ on, onClick }: any) {
  return <div onClick={onClick} style={{ width: 40, height: 23, borderRadius: 999, background: on ? "#7fb37a" : "rgba(43,36,29,.2)", position: "relative", flex: "0 0 auto", cursor: onClick ? "pointer" : "default" }}>
    <div style={{ position: "absolute", top: 2, left: on ? 19 : 2, width: 19, height: 19, borderRadius: 999, background: "#fff", transition: `all .2s ${EASE}` }} />
  </div>;
}
function UseBar({ name, calls, score, pct }: any) {
  useLang();
  return (
    <div style={{ padding: "8px 0" }}>
      <div style={{ display: "flex", justifyContent: "space-between", fontSize: 13, marginBottom: 5 }}>
        <span style={{ color: INK }}>{name}</span>
        <span style={{ color: INK3, fontSize: 11.5 }}>{tn(calls, "次")} · <span style={{ color: GOLD, fontWeight: 600 }}>{score} {t("分")}</span></span>
      </div>
      <div style={{ height: 5, borderRadius: 999, background: "rgba(43,36,29,.1)", overflow: "hidden" }}>
        <div style={{ height: "100%", width: `${pct}%`, borderRadius: 999, position: "relative", overflow: "hidden", background: `linear-gradient(90deg, #e0a458, ${GOLD})` }}>
          <div style={{ position: "absolute", inset: 0, background: "linear-gradient(90deg, transparent 25%, rgba(255,255,255,.5) 50%, transparent 75%)", animation: "shimmer 4.5s ease-in-out infinite" }} />
        </div>
      </div>
    </div>
  );
}
// 可互动金粒子：平时漂浮，点一下飘散再聚回（积分余额旁装饰）
function SparkParticles() {
  useLang();
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const cv = ref.current; if (!cv) return;
    const ctx = cv.getContext("2d"); if (!ctx) return;
    const dpr = Math.min(2, typeof window !== "undefined" ? window.devicePixelRatio : 1);
    const W = 200, H = 64; cv.width = W * dpr; cv.height = H * dpr; ctx.scale(dpr, dpr);
    const N = 32;
    const ps = Array.from({ length: N }, () => {
      const hx = 30 + Math.random() * 52, hy = H * 0.5 + (Math.random() - 0.5) * H * 0.5;
      return { hx, hy, x: hx, y: hy, vx: 0, vy: 0, r: 0.7 + Math.random() * 1.8, ph: Math.random() * 6.28, sw: 0.35 + Math.random() * 0.5 };
    });
    let raf = 0;
    const tick = (t: number) => {
      ctx.clearRect(0, 0, W, H);
      for (const p of ps) {
        const tx = p.hx + Math.sin(t / 600 + p.ph) * 2.5;   // 漂浮目标
        const ty = p.hy + Math.cos(t / 720 + p.ph) * 2.5;
        p.vx += (tx - p.x) * 0.006;                          // 很弱的回家弹力 → 缓缓聚回
        p.vy += (ty - p.y) * 0.006;
        p.vx *= 0.94; p.vy *= 0.94;                          // 空气阻力
        const sp = Math.hypot(p.vx, p.vy);
        p.x += p.vx + Math.sin(t / 340 + p.ph) * p.sw * Math.min(1.2, sp);  // 速度大时横向飘摆(羽毛)
        p.y += p.vy;
        const dist = Math.hypot(p.x - p.hx, p.y - p.hy);
        const a = Math.max(0.12, 1 - dist / 64) * (0.5 + 0.45 * Math.sin(t / 480 + p.ph));  // 飘远渐淡·聚回渐亮
        ctx.beginPath(); ctx.arc(p.x, p.y, p.r, 0, 6.2832);
        ctx.fillStyle = `rgba(226,140,74,${a})`; ctx.fill();
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    const onClick = () => { for (const p of ps) { const an = Math.random() * 6.28, s = 1.4 + Math.random() * 2.2; p.vx = Math.cos(an) * s; p.vy = Math.sin(an) * s - 1; } };
    cv.addEventListener("click", onClick);
    return () => { cancelAnimationFrame(raf); cv.removeEventListener("click", onClick); };
  }, []);
  return <canvas ref={ref} title={t("点一下，粒子像羽毛飘散")} style={{ width: 200, height: 64, cursor: "pointer" }} />;
}
function Pill({ children, color }: any) {
  return <span style={{ fontSize: 10.5, fontFamily: MONO, color: "#fff", background: color || GOLD, borderRadius: 6, padding: "2px 7px" }}>{children}</span>;
}

// ── 系统状态卡片版──
// ① 计数与列表只读 systemReport：上线检查 = 就绪检查 ∪ 上线三道闸按 id 去重（同一事实只列一次）；
//    「需要处理」= 上线检查 + 服务 + 渠道里 state=bad 的行数——与系统上线页、健康报告同一函数同一算法。
// ② 外观 = SysUI 设计系统（qs- 前缀·一层卡片·紫只给主按钮/当前位置·次要描边·有目的的动效）；
//    颜色令牌在根上换（QS_VARS·两壳同一行字、各自文件头色值）→ 两壳逐字节一致。
// ③ 「快速判断」→「智能判断引擎」：总开关 + 四组专业名
// ④ 渠道：飞书/企业微信/微信/网页客服/WorkBuddy + WhatsApp/Messenger/Instagram/Telegram 一张表、同等按钮；
//    打开微信/企业微信走 ImOpen（网页端不再触发浏览器协议询问框）；海外渠道「连接」= openChannelConnect。
// 逻辑/接口/轮询/上线判定一行未动（toggleOnline / gateDetail / sysNotes 原样）。
// 色令牌 → 设计系统变量（两壳同一行字·各自文件头色值：紫韵壳=紫、老版暖金壳=金）
const QS_VARS: any = { "--qs-ink": INK, "--qs-ink2": INK2, "--qs-ink3": INK3, "--qs-line": LINE, "--qs-acc": GOLD, "--qs-ok": GREEN, "--qs-warn": AMBER };
// 「去处理」导航目标（确定性导航·绝不丢给 AI）：企业口径在「知识库 → 建库向导」里填（后端提示原话）
const SYS_FIX: Record<string, string> = { kb: "知识库", files: "知识库", selftest: "知识库", redline: "知识库", jinnang: "知识库", prices: "价格管理", staff: "员工与权限" };
function sysGo(r: ReportRow) {
  const nav = _sysNav as ((page: string) => void) | null;   // 老版壳恒 null（无「系统上线」页）；2.0 壳由 LiquidPanel 设
  if (r.fix === "redline") _kbWant("redline");
  nav?.(SYS_FIX[r.fix || "kb"] || "知识库");
}
const SYS_STATE: Record<string, string> = { ok: "正常", bad: "需要处理", off: "未连接", na: "", wait: "检测中" };

// 上线检查一行（系统状态卡与系统上线页同款：图标 / 名称 + 「上线必需」/ 原因 / 去处理）
export function LaunchRow({ r, i, go, extra }: { r: ReportRow; i: number; go?: ((r: ReportRow) => void) | null; extra?: any }) {
  useLang();
  return <QsRow i={i} first={i === 0} lead={<QsStatus state={r.state} />} title={t(r.name)}
    tag={r.required ? <span className="qs-tag">{t("上线必需")}</span> : null}
    desc={r.state === "ok" && r.detail ? td(r.detail) : null}
    why={r.state === "bad" ? td(r.reason) : null}
    right={r.state === "bad" && go ? <QsLink arrow onClick={() => go(r)}>{t("去处理")}</QsLink> : null}>{extra}</QsRow>;
}
// 上线检查列表：需要处理的全列，已就绪折进「已就绪 N 项」（展开=高度插值）
export function LaunchList({ rows, go, extraFor }: { rows: ReportRow[]; go?: ((r: ReportRow) => void) | null; extraFor?: (r: ReportRow) => any }) {
  useLang();
  const bad = rows.filter((r) => r.state === "bad"), good = rows.filter((r) => r.state !== "bad");
  if (!rows.length) return <div className="qs-note">{t("暂无检查数据，点「重新检查」再查一遍")}</div>;
  return (<>
    {bad.map((r, i) => <LaunchRow key={r.id} r={r} i={i} go={go} extra={extraFor?.(r)} />)}
    {bad.length ? (good.length ? <QsFold label={`${t("已就绪")} ${tn(good.length, "项")}`}>
      {good.map((r, i) => <LaunchRow key={r.id} r={r} i={i + 1} go={go} />)}</QsFold> : null)
      : good.map((r, i) => <LaunchRow key={r.id} r={r} i={i} go={go} />)}
    <div style={{ height: 6 }} />
  </>);
}

// 渠道表（系统状态卡与系统上线页同一份）：每行 平台图标 / 名称 / 状态 / 一个动作。
// 动作全确定性：打开=ImOpen（桌面端系统协议·网页端说明浮层）；开通/说明=说明浮层；海外=连接向导。
export function ChannelsCard({ rows, notify, onFeishu, kefuUrl, action, onChanged }: {
  rows: ReportRow[]; notify?: (m: string) => void; onFeishu?: (() => void) | null; kefuUrl?: string; action?: any; onChanged?: () => void;
}) {
  useLang();
  // 连接向导开着时，该渠道图标亮「AI 正在做事」细光环；向导关闭/状态变化 → 让调用方刷新渠道状态
  const [connecting, setConnecting] = useState("");
  const connect = (k: OverseasKey) => {
    setConnecting(k);
    openChannelConnect(k, { onChange: () => onChanged?.(), onClose: () => { setConnecting(""); onChanged?.(); } });
  };
  const connectCreds = (k: CredsKey) => {
    setConnecting(k);
    openCredsConnect(k, { onChange: () => onChanged?.(), onClose: () => { setConnecting(""); onChanged?.(); } });
  };
  const on = rows.filter((r) => r.state === "ok").length;
  const counted = rows.filter((r) => r.state !== "na").length;
  const act = (r: ReportRow): any => {
    const k = r.channel || "";
    if ((OVERSEAS_KEYS as readonly string[]).includes(k)) {
      return <QsBtn sm icon={r.state === "ok" ? undefined : "plug"} onClick={() => connect(k as OverseasKey)}>{r.state === "ok" ? t("设置") : t("连接")}</QsBtn>;
    }
    // 钉钉 / LINE / Zalo / Slack / Teams = 粘贴凭证接入
    if ((EXTRA_IM_KEYS as readonly string[]).includes(k)) {
      return <QsBtn sm icon={r.state === "ok" ? undefined : "plug"} onClick={() => connectCreds(k as CredsKey)}>{r.state === "ok" ? t("设置") : t("连接")}</QsBtn>;
    }
    if (k === "feishu") return r.state === "ok" ? <QsBtn sm onClick={() => openImApp("feishu", notify)}>{t("打开")}</QsBtn>
      : onFeishu ? <QsBtn sm icon="plug" onClick={onFeishu}>{t("连接")}</QsBtn> : null;
    if (k === "wecom") return r.state === "ok" ? <QsBtn sm onClick={() => openImApp("wxwork", notify)}>{t("打开")}</QsBtn>
      : <QsBtn sm icon="plug" onClick={() => openImSetup("wecom")}>{t("连接")}</QsBtn>;
    if (k === "wechat") return r.state === "ok" ? <QsBtn sm onClick={() => openImApp("weixin", notify)}>{t("打开")}</QsBtn>
      : <QsBtn sm icon="plug" onClick={() => openImSetup("wechat")}>{t("连接")}</QsBtn>;
    if (k === "kefu") return kefuUrl ? <QsBtn sm icon="external" onClick={() => { try { window.open(kefuUrl, "_blank", "noopener"); } catch { /* ignore */ } }}>{t("打开")}</QsBtn>
      : <QsBtn sm onClick={() => openImSetup("kefu")}>{t("说明")}</QsBtn>;
    if (k === "workbuddy") return <QsBtn sm onClick={() => openImSetup("workbuddy")}>{t("说明")}</QsBtn>;
    return null;
  };
  // 试运行中的渠道（真客户暂不回复）——行上写明 + 直达「隔离与演练 › 渠道试运行」（老版外壳没有那一页 → 只写字）
  const trialDesc = (r: ReportRow) => (<>{td(r.detail)}{canGoIsolation()
    ? <>{" "}<QsLink arrow onClick={() => { goIsolationTab("channel"); }}>{t("渠道试运行")}</QsLink></> : null}</>);
  const row = (r: ReportRow, i: number) => (
    <QsRow key={r.id} i={i} first={i === 0} lead={<QsGlyph name={r.channel || "globe"} busy={connecting === r.channel} />}
      title={<>{t(r.name)}{r.state !== "na" && <QsDot state={r.state} live={r.state === "ok" && !r.trial} />}</>}
      desc={r.state === "wait" ? t("检测中") : (r.state === "bad" ? null : r.trial ? trialDesc(r) : td(r.detail))}
      why={r.state === "bad" ? `${td(r.detail)}${r.reason ? ` · ${td(r.reason)}` : ""}` : null}
      right={act(r)} />
  );
  const team = rows.filter((r) => TEAM_IM_KEYS.includes(r.channel || ""));
  const reach = rows.filter((r) => !TEAM_IM_KEYS.includes(r.channel || ""));
  return (
    <QsCard title={t("渠道")} sub={`${on}/${counted} ${t("已连接")}`} action={action}>
      <QsSec>{t("团队协作")}</QsSec>
      {team.map(row)}
      <QsSec>{t("客户触达")}</QsSec>
      {reach.map((r, i) => row(r, i))}
      <div style={{ height: 6 }} />
    </QsCard>
  );
}

// 发布渠道：Facebook 主页 / Instagram / Threads。与「渠道」（消息）同一种卡片、分开登记；数据只读
// systemReport.publishRows（ok=已连接 / bad=连接异常·计入「需要处理」/off=即将开放·暂不可用·未连接）。动作全确定性：连
// 接/设置=openPublishConnect 向导（绝不交给 AI）；即将开放=服务商的平台审核还没过，老板侧无事可做 → 只显示胶囊与原因，
// 不给按钮。鼠标经过只高亮，绝不弹东西。
export function PublishChannelsCard({ rows, note, onChanged, demo }: {
  rows: ReportRow[]; note?: string; onChanged?: () => void; demo?: boolean;
}) {
  useLang();
  const [connecting, setConnecting] = useState("");
  const open = (k: PublishKey) => {
    setConnecting(k);
    openPublishConnect(k, { demo, onChange: () => onChanged?.(), onClose: () => { setConnecting(""); onChanged?.(); } });
  };
  const on = rows.filter((r) => r.state === "ok").length;
  const act = (r: ReportRow): any => {
    const k = (r.channel || "") as PublishKey;
    if (r.state === "wait") return null;
    if (r.state === "ok" || r.state === "bad") return <QsBtn sm onClick={() => open(k)}>{t("设置")}</QsBtn>;
    if (r.soon) return <QsPill tone="off">{t("即将开放")}</QsPill>;
    if (r.detail === "暂不可用") return null;           // 本机条件不满足（没加密密钥/没连服务商中心等）：原因写在行里，没有可点的
    return <QsBtn sm icon="plug" onClick={() => open(k)}>{t("连接")}</QsBtn>;
  };
  return (
    <QsCard title={t("发布渠道")} sub={`${on}/${rows.length} ${t("已连接")}`}>
      <div className="qs-row-desc" style={{ padding: "2px 0 4px" }}>{t("老板在内容中心确认过的内容，会自动发布到已连接的平台；未连接的平台发布时下载素材包手动发。")}</div>
      {rows.map((r, i) => (
        <QsRow key={r.id} i={i} first={i === 0} lead={<QsGlyph name={r.channel || "globe"} busy={connecting === r.channel} />}
          title={<>{t(r.name)}{r.state !== "na" && <QsDot state={r.state} live={r.state === "ok"} />}</>}
          desc={r.state === "wait" ? t("检测中") : r.state === "ok" ? `${t("已连接")}${r.account ? ` · ${r.account}` : ""}`
            : r.state === "bad" ? (r.account || null) : r.reason ? td(r.reason) : t("未连接 · 发布时下载素材包手动发")}
          why={r.state === "bad" ? `${t("连接异常")}${r.reason ? ` · ${td(r.reason)}` : ""}` : null}
          right={act(r)} />
      ))}
      {note ? <div className="qs-note">{td(note)}</div> : <div style={{ height: 6 }} />}
    </QsCard>
  );
}

// 智能判断引擎（原「快速判断」·只给老板看）：总开关 + 今日用量 + 四组落点开关（FF_JEV / FF_JEV_<KEY>）
function JudgeBlock() {
  useLang();
  const demo = DEMO_MODE();
  const role = useMyRole();
  const [js, setJs] = useState<any>(demo ? DEMO_JUDGE : null);
  const [state, setState] = useState<"" | "old" | "err">("");
  const [ov, setOv] = useState<Record<string, boolean>>({});
  const [mov, setMov] = useState<boolean | null>(null);
  const [gen, setGen] = useState(0);
  useEffect(() => {
    if (demo || role !== "boss") return;
    let alive = true;
    api.judgeStats().then((r: any) => { if (alive) { setJs(r || {}); setMov(null); } })
      .catch((e: any) => { if (alive) setState(e?.status === 404 ? "old" : "err"); });
    return () => { alive = false; };
  }, [demo, role, gen]);
  if (role !== "boss") return null;
  const name = t(JUDGE_ENGINE_NAME);
  if (state === "old") return <QsCard title={name}><div className="qs-note">{t("需要系统升级到 1.3.69 以上")}</div></QsCard>;
  if (!js) return state === "err" ? <QsCard title={name}><div className="qs-note">{t("暂时取不到，稍后再看")}</div></QsCard> : null;
  const td0 = js.today || {};
  const slots: any[] = js.slots || [];
  const byKey: Record<string, any> = {};
  for (const s of slots) byKey[String(s.key)] = s;
  const configured = js.configured !== false;            // 旧后端没有该字段 → 按已接通算（只影响一句提示）
  const masterOn = mov ?? (js.master_on ?? !!js.enabled);
  const live = configured && masterOn;
  const flip = (k: string) => {
    const s = byKey[k]; if (!s) return;
    const cur = ov[k] ?? !!s.on;
    const next = !cur;
    setOv((o) => ({ ...o, [k]: next }));
    if (!demo && hasBackend()) api.setFlag("FF_JEV_" + k.toUpperCase(), next).catch(() => {
      setOv((o) => ({ ...o, [k]: cur })); toast(t("切换失败，请重试"));
    });
  };
  const flipMaster = () => {
    const cur = masterOn, next = !cur;
    setMov(next);
    if (!demo && hasBackend()) api.setFlag("FF_JEV", next).then(() => setGen((g) => g + 1)).catch(() => { setMov(cur); toast(t("切换失败，请重试")); });
  };
  const grouped = new Set<string>([...JUDGE_GROUPS.flatMap(([, ks]) => ks), ...JUDGE_ELSEWHERE]);
  const others = slots.map((s) => String(s.key)).filter((k) => !grouped.has(k));
  const groups: Array<[string, string[]]> = [...JUDGE_GROUPS, ...(others.length ? [["其他", others] as [string, string[]]] : [])];
  let n = 0;
  return (
    <QsCard title={<span style={{ display: "inline-flex", alignItems: "center", gap: 10 }}>
      <QsAi on={live}><span className="qs-glyph"><QsIcon name="bolt" /></span></QsAi>{name}</span>}
      action={<QsSwitch on={masterOn} onChange={flipMaster} label={name} />}>
      <div className="qs-row-desc" style={{ padding: "2px 0 4px" }}>
        {t("承担简单的是非与分类判断：速度快、积分消耗低；无法确定时一律回到原有处理方式。")}</div>
      {!configured && <div className="qs-row-why">{t("判断服务尚未接通，以下设置在接通后生效。")}</div>}
      <div style={{ display: "flex", gap: 32, padding: "12px 0 8px", flexWrap: "wrap" }}>
        <div className="qs-stat" style={{ textAlign: "left" }}><div className="qs-stat-v"><CountUp text={Number(td0.calls || 0).toLocaleString()} ms={700} /></div><div className="qs-stat-l">{t("今日判断")}</div></div>
        <div className="qs-stat" style={{ textAlign: "left" }}><div className="qs-stat-v">{td0.avg_ms != null ? `${(Number(td0.avg_ms) / 1000).toFixed(2)}s` : "—"}</div><div className="qs-stat-l">{t("平均耗时")}</div></div>
        <div className="qs-stat" style={{ textAlign: "left" }}><div className="qs-stat-v">{td0.points != null ? <CountUp text={Number(td0.points || 0).toLocaleString()} ms={700} /> : "—"}</div><div className="qs-stat-l">{t("今日积分")}</div></div>
        {td0.saved_pct != null && <div className="qs-row-desc" style={{ alignSelf: "flex-end", paddingBottom: 2 }}>{t("较常规处理节省约")} {td0.saved_pct}%</div>}
      </div>
      <div className={`qs-fold${masterOn ? " open" : ""}`} aria-hidden={!masterOn}><div>
        {groups.map(([g, ks]) => {
          const list = ks.filter((k) => byKey[k]);
          if (!list.length) return null;
          return (<div key={g}>
            <QsSec>{t(g)}</QsSec>
            {list.map((k, j) => {
              const meta = JUDGE_SLOTS[k];
              const s = byKey[k];
              return <QsRow key={k} i={n++} first={j === 0} title={t(meta?.name || String(s.label || k))}
                desc={t(meta?.desc || String(s.desc || ""))}
                right={<QsSwitch on={ov[k] ?? !!s.on} onChange={() => flip(k)} label={t(meta?.name || k)} />} />;
            })}
          </div>);
        })}
      </div></div>
      {!masterOn && <div className="qs-note">{t("引擎已关闭：所有判断回到原有处理方式。")}</div>}
    </QsCard>
  );
}

function SystemDetail() {
  useLang();
  const { w } = useResponsive();
  const { data: gl } = useApiData<any>(api.goLive, DEMO_GO_LIVE);
  const { data: st } = useApiData<any>(api.systemStatus, DEMO_SYSTEM_STATUS);
  // 上线三道闸：同一接口同一次调用；与就绪检查合并去重后才计数（systemReport.launchRows）
  const { data: lg } = useApiData<any>(api.launchGates, DEMO_LAUNCH_GATES);
  const { data: ch, loading: chL, reload: reloadCh } = useApiData<any>(api.channels, DEMO_CHANNELS);
  // 发布渠道：Facebook 主页 / Instagram / Threads 自动发布连接（旧后端 404 → 未连接）
  const { data: pb, loading: pbL, reload: reloadPb } = useApiData<any>(api.publishConnectOptions, DEMO_PUBLISH);
  // CRM / 进销存连接：并进页顶「需要处理」——与同页的连接中心、CRM 卡同一个数；旧后端 / 非老板读不到 = 不计
  const { data: cn, loading: cnL } = useApiData<any>(api.connectionsOverview, { groups: [] });
  // 记忆系统总览（记忆中枢 2.0）：分层数/长期记忆条数/召回引擎——演示模式给示意值
  // 记忆系统读不到 ≠「长期记忆 0 条」——读失败（没在加载、也没读到）三行都写「暂时读不到」
  const { data: mem, loading: memL, live: memOk } = useApiData<any>(api.memoryStats,
    { layers: new Array(13).fill(0), recall_backend: "智能检索", handoff_on: true, archive_entries: 128 });
  const memFail = hasBackend() && isLoggedIn() && !memL && !memOk;
  const [online, setOnline] = useState(true);
  useEffect(() => { if (gl?.online != null) setOnline(!!gl.online); }, [gl]);
  const toggleOnline = async () => {
    // 下线秒生效=对外接待立即停摆，补确认（上线方向有三闸把关，无需确认）
    if (online && !(await uiConfirm(t("确定下线？对外客服将立即改回「建设中」，客户咨询会停止接待。")))) return;
    const next = !online; setOnline(next);
    if (hasBackend()) api.setGoLive(next).then((r: any) => {
      setSysNotes((r?.notes as string[]) || []);
    }).catch((e: any) => {
      setOnline(!next);
      // 上线三闸没过 → 后端 409 带上还差什么（下线永远放行，不会走到这）
      const d = (e as any)?.rawDetail ?? e?.detail;   // detail 已串化，结构化原件在 rawDetail
      if (d && typeof d === "object" && d.blocked) {
        const bad = (d.gates || []).filter((g: any) => !g.pass);
        toast(`${t("还不能上线")}：${bad.map((g: any) => td(g.label || g.key)).join(" / ") || td(d.reason || "")}`);
        setGateDetail(d);
        setSysNotes((d.notes as string[]) || []);
      } else toast(td(String(e?.detail || "")) || t("切换失败，请重试"));
    });
  };
  const [gateDetail, setGateDetail] = useState<any>(null);
  const [sysNotes, setSysNotes] = useState<string[]>([]);
  // 降级提示不能只在"点开关那一瞬"存在：页面加载拉到的就绪信息里带着它，这里同步过来。
  useEffect(() => { if (gl?.notes) setSysNotes(gl.notes as string[]); }, [gl]);
  const stKnown = !!(st && "redis_ok" in st);
  const launch = launchRows(gl?.checks, lg?.gates);
  const svc = serviceRows(st);
  const chans = channelRows(st, chL ? undefined : (Array.isArray(ch?.channels) ? ch.channels : null), { online });
  const pubs = publishRows(pbL ? undefined : (Array.isArray(pb?.platforms) ? pb.platforms : null));
  const conns = connectionRows(cnL ? undefined : cn?.groups);
  const all = summarize([...launch, ...svc, ...chans, ...pubs, ...conns]);   // 「需要处理」唯一算法（与系统上线页/健康报告同一函数）
  const ls = summarize(launch), ss = summarize(svc);
  const title = !stKnown ? t("检测中") : ss.bad ? `${ss.bad} ${t("项服务异常")}` : online ? t("运行正常") : t("未上线");
  const sub = online ? t("AI 团队已上线，正在接待客户咨询") : t("对外暂停接待，客户咨询只回复「建设中」");
  return (
    <div className={`qs qs-page${w < 1100 ? " qs-one" : ""}`} style={QS_VARS}>
      <section className="qs-hero qs-in">
        <div className="qs-hero-main">
          <span style={{ marginTop: 7 }}><QsDot lg live state={!stKnown ? "wait" : ss.bad ? "bad" : online ? "ok" : "off"} /></span>
          <div style={{ minWidth: 0 }}>
            <div className="qs-hero-tt">{title}</div>
            <div className="qs-hero-sub">{sub}</div>
          </div>
        </div>
        <div className="qs-hero-side">
          <QsStat value={all.bad} label={t("需要处理")} tone={all.bad ? "bad" : "ok"} />
          {!!ls.total && <QsStat value={`${ls.ok}/${ls.total}`} label={t("上线检查")} />}
          <div className="qs-hero-btns">
            {online ? <QsBtn kind="danger" onClick={toggleOnline}>{t("下线")}</QsBtn> : <QsBtn kind="pri" onClick={toggleOnline}>{t("上线")}</QsBtn>}
          </div>
        </div>
        {gateDetail && (
          <div style={{ flexBasis: "100%", borderTop: `1px solid ${LINE}`, paddingTop: 10 }}>
            <div className="qs-row-why" style={{ fontWeight: 600 }}>{t("暂不能上线：以下各项完成后放行")}</div>
            {(gateDetail.gates || []).filter((g: any) => !g.pass).map((g: any, i: number) => (
              <QsRow key={g.key || i} i={i} first={i === 0} lead={<QsStatus state="bad" />} title={td(g.label || g.key)} why={g.reason ? td(g.reason) : null} />
            ))}
          </div>
        )}
        {/* 系统降级提示（暂存盘写不进去/落内存盘上限被收紧/空间不足）——不拦上线，但必须让老板看见 */}
        {(sysNotes || []).length > 0 && (
          <div style={{ flexBasis: "100%", borderTop: `1px solid ${LINE}`, paddingTop: 8 }}>
            {(sysNotes || []).map((nz: string, i: number) => <div key={`sn${i}`} className="qs-row-why">{td(nz)}</div>)}
          </div>
        )}
      </section>
      <div className="qs-cols">
        <div className="qs-stack">
          <QsCard title={t("上线检查")} sub={ls.total ? (ls.bad ? `${ls.bad} ${t("项需要处理")}` : t("全部就绪")) : undefined}
            action={_sysNav ? <QsLink arrow onClick={() => _sysNav?.("系统上线")}>{t("前往系统上线")}</QsLink> : undefined}>
            <LaunchList rows={launch} go={_sysNav ? sysGo : null} />
          </QsCard>
          <JudgeBlock />
        </div>
        <div className="qs-stack">
          <QsCard title={t("服务状态")} sub={t("实时")}>
            {svc.map((r, i) => <QsRow key={r.id} i={i} first={i === 0} lead={<QsStatus state={r.state} />} title={t(r.name)}
              desc={t(r.detail)} why={r.state === "bad" ? t(r.reason) : null}
              right={<span style={{ color: r.state === "ok" ? "var(--qs-ok)" : r.state === "bad" ? "var(--qs-warn)" : "var(--qs-ink3)" }}>{t(SYS_STATE[r.state])}</span>} />)}
            <div style={{ height: 6 }} />
          </QsCard>
          <ChannelsCard rows={chans} notify={toast} onChanged={reloadCh} kefuUrl={st?.kefu_url}
            onFeishu={_sysNav ? () => _sysNav?.("系统上线") : null} />
          <PublishChannelsCard rows={pubs} note={pb?.media_note} onChanged={reloadPb} demo={DEMO_MODE()} />
          <CrmCard demo={DEMO_MODE()} />
          <VideoEngineCard />
          <ZonesCard demo={DEMO_MODE()} />
          {/* 后端已返回人话"智能检索"；这里 replace 只为兼容尚未升级的旧后端(仍返回"语义向量") */}
          <QsCard title={t("记忆系统")} sub={mem?.recall_backend ? td(String(mem.recall_backend).replace("语义向量", "智能检索")) : undefined}>
            <QsRow i={0} first lead={<span className="qs-glyph"><QsIcon name="brain" /></span>} title={t("分层记忆")}
              desc={t("按人员、客户、项目分区隔离，只调取与当前话题相关的记忆")}
              right={<span>{memFail ? t("暂时读不到") : mem?.layers?.length ? `${mem.layers.length} ${t("层")}` : t("检测中")}</span>} />
            <QsRow i={1} lead={<span className="qs-glyph"><QsIcon name="book" /></span>} title={t("长期记忆")}
              desc={t("历史对话自动归档，再次提及时按语义召回")}
              right={<span>{memFail ? t("暂时读不到") : mem && "archive_entries" in mem ? `${tn(Number(mem.archive_entries ?? 0).toLocaleString(), "条")}` : t("检测中")}</span>} />
            <QsRow i={2} lead={<span className="qs-glyph"><QsIcon name="users" /></span>} title={t("任务交接")}
              desc={t("转交任务时自动携带对话上下文")}
              right={<span>{memFail ? t("暂时读不到") : mem?.handoff_on ? t("携带上下文") : t("基础")}</span>} />
            <MemoryDigestsBlock />
            <div style={{ height: 6 }} />
          </QsCard>
          <ConfigAgesBlock />
          <UsageBrakeCard />
          <DiagBundleCard />
        </div>
      </div>
    </div>
  );
}
// ── 系统状态卡片版 结束 ──

// 员工与权限：权限开关 + 在职员工(接 /api/dashboard/employees·真审批) + 角色 + 价格红线价格红线配置
const DEMO_EMP = { members: [
  { user_id: 1, name: "老板", role: "boss", account: "boss@example.com", status: "active", bound: true },
  { user_id: 2, name: "Ethan Clarke", role: "manager", account: "manager@example.com", status: "active", bound: true, position: "经理(经营+项目)" },
  { user_id: 3, name: "Lucas Grant", role: "default", status: "active", bound: false, position: "客服(只读)" },
  { user_id: 4, name: "Olivia Hayes", role: "default", status: "pending", bound: false, position: "销售" },
], pending_count: 1 };
// 演示模式的默认红线名单（真实租户从后端 /redline/terms 取）
const DEMO_REDLINE = { defaults: ["受管制品类", "敏感品类"], extra: ["企业自定义敏感品类"] };
// 演示模式展示「已核对完」的正常态——第一眼不该是红线没盖住（真实租户走后端真数据）
const DEMO_REDLINE_HEALTH = { status: "ok", ok: true, total_categories: 2, truncated: false,
  blank_category: 0, mismatch: [],
  protected: [{ name: "受管制品类", products: 12 }],
  unprotected: [{ name: "常规品类", products: 86, acked: true }], pending: [], acked: ["常规品类"] };
function StaffDetail() {
  const community = useCommunity();   // 社区版没有服务方：两项上报开关不出
  useLang();
  const demo = DEMO_MODE();
  // 价格红线区块已搬进「知识库」板块(RedlineBlock·KB2.0)——规则零改动
  const { data: emp, loading: empL, live: empOk, reload: reloadEmp } = useApiData<any>(api.employees, DEMO_EMP);
  const members = demo ? DEMO_EMP.members : (emp?.members || []);
  const empFail = !demo && !empL && !empOk;   // 读不到 ≠ 没有员工
  // 权限开关：真实租户取 /flags（FF_RBAC=权限管控 / FF_CHAT_BOUNDARY=员工聊天边界）
  const { data: flagsData } = useApiData<any>(api.flags, { flags: { FF_RBAC: true, FF_CHAT_BOUNDARY: true } });
  // 借鉴②：审查员战报（近30天审/改条数·元数据聚合）——开关旁给老板看它干了多少活
  const { data: rvStats } = useApiData<any>(api.reviewerStats, { days: 30, reviewed: 0, revised: 0 });
  const [flags, setFlags] = useState<Record<string, boolean>>({});
  useEffect(() => { setFlags(flagsData?.flags || {}); }, [flagsData]);
  const hosted = !!flagsData?.hosted;   // 服务端在我们这里：本机识图按用量扣积分 / 关本地优先要先说清
  const toggleFlag = async (name: string) => {
    const next = !flags[name];
    if (name === "FF_AGENT_STOREFRONT" && !(await uiConfirm(t(next ? STOREFRONT_ON_CONFIRM : STOREFRONT_OFF_CONFIRM)))) return;   // 对外开放的东西，开关前说清楚（与设置页那张卡同一句）
    if (name === "FF_CONTENT_LOCAL_FIRST" && !next && !(await uiConfirm(t("关掉后，新加的视频原片会上传到服务器，占用服务器存储，上传大文件也要更久。已经留在员工电脑上的原片不会自动上传：这些视频的终版仍要在放着原片的那台电脑上用 Lucia 应用端出；想让服务器也能出，请在素材里重新上传这段原片，并在剪辑里换成新传的这一段。确定关掉吗？")))) return;
    setFlags((f) => ({ ...f, [name]: next }));
    if (hasBackend()) api.setFlag(name, next).catch(() => { setFlags((f) => ({ ...f, [name]: !next })); toast(t("切换失败，请重试")); });
  };
  const [approvedIds, setApprovedIds] = useState<Record<number, string>>({});
  const [approvingId, setApprovingId] = useState<number | null>(null);
  const [inviteOv, setInviteOv] = useState("");   // 换新码后即时显示（不等重拉）
  const [busy, setBusy] = useState("");           // 本组件独立 busy（别借外层的）
  const doRotateInvite = async () => {
    if (!hasBackend()) return toast(t("已换新码（演示）"));
    if (!(await uiConfirm(t("换新码后旧码立即失效（已加入的员工不受影响），确定？")))) return;
    setBusy("rot");
    try {
      const r = await api.rotateInviteCode();
      if (r?.invite_code) { setInviteOv(r.invite_code); toast(t("已换新码，请把新码发给员工")); }
      else toast(t("换码失败，请重试"));
    } catch { toast(t("换码失败，请重试")); } finally { setBusy(""); }
  };
  // 角色能力范围（真数据=RBAC 判定同一张表）；演示给样例
  const { data: roleCaps } = useApiData<any>(api.roleCapabilities, { roles: [
    { key: "boss", label: "老板", all: true, count: 30, capabilities: ["全部能力"] },
    { key: "manager", label: "经理", count: 12, capabilities: ["销售分析", "库存分析", "经营建议", "周期报表", "财务报表", "客户分析", "查项目看板", "召集开会", "简历筛选", "查产品", "查价格", "查知识库"] },
    { key: "sales", label: "销售", count: 14, capabilities: ["生成报价单", "销售话术", "起草合同", "组合方案", "营销演示", "产品图", "客户跟进邮件", "记录销售线索", "安排客户拜访", "查客户画像", "深度研究", "查产品", "查价格", "查知识库"] },
    { key: "ops", label: "运营", count: 10, capabilities: ["客户分析", "客户跟进邮件", "记录跟进动作", "查客户档案", "更新客户画像", "查项目看板", "查产品", "查价格", "查知识库", "深度研究"] },
    { key: "default", label: "只读", count: 5, capabilities: ["查产品", "查价格", "查客户档案", "查项目看板", "查知识库"] },
  ] });
  const [openRole, setOpenRole] = useState<string | null>(null);
  const ROLES: [string, string][] = [["manager", "经理"], ["sales", "销售"], ["ops", "运营"], ["default", "只读"]];
  const doApprove = (uid: number, rk: string, rl: string) => {
    setApprovedIds((s) => ({ ...s, [uid]: rl })); setApprovingId(null);
    if (hasBackend()) api.approveEmployee(uid, rk).catch(() => {   // 失败回滚，别谎报「已批准」
      setApprovedIds((s) => { const n = { ...s }; delete n[uid]; return n; });
      toast(t("审批失败，请重试"));
    });
  };
  return (
    <TwoCol left={<>
      <Sect>{t("权限开关")}</Sect>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("权限管控")} <span style={{ color: flags.FF_RBAC ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_RBAC ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("按角色控制每人可用的 AI 能力")}</div></div>
        <Toggle on={!!flags.FF_RBAC} onClick={() => toggleFlag("FF_RBAC")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("员工聊天边界")} <span style={{ color: flags.FF_CHAT_BOUNDARY ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_CHAT_BOUNDARY ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("老板自由对话，员工专注工作、不闲聊")}</div></div>
        <Toggle on={!!flags.FF_CHAT_BOUNDARY} onClick={() => toggleFlag("FF_CHAT_BOUNDARY")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("子助手协作")} <span style={{ color: flags.FF_SUBAGENTS ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_SUBAGENTS ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("遇到复杂任务时，AI 同事自动拆分并行处理、加快出结果")}</div></div>
        <Toggle on={!!flags.FF_SUBAGENTS} onClick={() => toggleFlag("FF_SUBAGENTS")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("输出审查员")} <span style={{ color: flags.FF_REVIEWER ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_REVIEWER ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("回复发出前多一轮 AI 质检（更稳但稍慢、多花少量积分；客服恒开不受此开关影响）")}
            {(rvStats?.reviewed ?? 0) > 0 && <span style={{ color: INK }}> · {t("近30天审")} {rvStats.reviewed} {t("条、改")} {tn(rvStats.revised, "条")}</span>}
          </div></div>
        <Toggle on={!!flags.FF_REVIEWER} onClick={() => toggleFlag("FF_REVIEWER")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("高危操作管控")} <span style={{ color: flags.FF_TOOL_RISK ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_TOOL_RISK ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("批量对外触达等高风险动作只允许老板/经理执行（需先开权限管控并绑定员工）")}</div></div>
        <Toggle on={!!flags.FF_TOOL_RISK} onClick={() => toggleFlag("FF_TOOL_RISK")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("自动记忆")} <span style={{ color: flags.FF_AUTO_MEMORY ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_AUTO_MEMORY ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("对话中自动沉淀长期记忆条目（可在记忆中心查看/编辑/删除）")}</div></div>
        <Toggle on={!!flags.FF_AUTO_MEMORY} onClick={() => toggleFlag("FF_AUTO_MEMORY")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("本机识图（资料不出本机）")} <span style={{ color: flags.FF_KB_VISION_LOCAL ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_KB_VISION_LOCAL ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{hosted ? t("扫描件、表格、图表、照片在服务器上识别后入库——资料不发给外部 AI，按识别用量扣积分（较慢·后台排队处理）") : t("扫描件、表格、图表、照片由这台机器上的识别模型读懂后入库——资料不出本机、不花积分（较慢·后台排队处理）")}</div></div>
        <Toggle on={!!flags.FF_KB_VISION_LOCAL} onClick={() => toggleFlag("FF_KB_VISION_LOCAL")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("资料云端看图（更强·资料会发到云端）")} <span style={{ color: flags.FF_KB_VISION ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_KB_VISION ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("扫描件、图表交云端 AI 读图，更准但资料原文会发到云端并消耗积分；标「机密」的资料无论开关一律不发")}</div></div>
        <Toggle on={!!flags.FF_KB_VISION} onClick={() => toggleFlag("FF_KB_VISION")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("素材本地优先（原片留在员工电脑）")} <span style={{ color: flags.FF_CONTENT_LOCAL_FIRST ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_CONTENT_LOCAL_FIRST ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("视频原片留在员工自己的电脑上，服务器只存缩小版和截图，用于预览和 AI 识别；终版在员工电脑上用 Lucia 应用端出")}</div></div>
        <Toggle on={!!flags.FF_CONTENT_LOCAL_FIRST} onClick={() => toggleFlag("FF_CONTENT_LOCAL_FIRST")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("员工活跃度记录")} <span style={{ color: flags.FF_ACTIVITY_LOG ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_ACTIVITY_LOG ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("记录各员工使用 AI 团队的活跃情况（只记元数据，供员工监控板展示）")}</div></div>
        <Toggle on={!!flags.FF_ACTIVITY_LOG} onClick={() => toggleFlag("FF_ACTIVITY_LOG")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("监控异常告警")} <span style={{ color: flags.FF_MONITOR_ALERTS ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_MONITOR_ALERTS ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("员工操作触发风险分级时向老板推送提醒（配合员工监控板使用）")}</div></div>
        <Toggle on={!!flags.FF_MONITOR_ALERTS} onClick={() => toggleFlag("FF_MONITOR_ALERTS")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("长对话上下文压缩")} <span style={{ color: flags.FF_CONTEXT_SQUEEZE ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_CONTEXT_SQUEEZE ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("聊得很长时自动把早期内容蒸馏成要点、近期原文保留——对话不断档")}</div></div>
        <Toggle on={!!flags.FF_CONTEXT_SQUEEZE} onClick={() => toggleFlag("FF_CONTEXT_SQUEEZE")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("长期目标续跑")} <span style={{ color: flags.FF_GOALS ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_GOALS ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("给 AI 同事下达跨天任务后，空闲时每半小时自动推进一步（积分预算硬顶）")}</div></div>
        <Toggle on={!!flags.FF_GOALS} onClick={() => toggleFlag("FF_GOALS")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("联网查询")} <span style={{ color: flags.FF_WEB_LOOKUP ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_WEB_LOOKUP ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("同事遇到天气、新闻、汇率等需要最新情况的公开问题时上网查完再答——搜索词不带公司数据和客户名，每次搜索消耗少量积分")}</div></div>
        <Toggle on={!!flags.FF_WEB_LOOKUP} onClick={() => toggleFlag("FF_WEB_LOOKUP")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("写程序算数")} <span style={{ color: flags.FF_COMPUTE_SANDBOX ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_COMPUTE_SANDBOX ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("固定功能做不了的统计、画图、读 CAD 图纸时，Atlas 自己写程序在隔离环境里算——不联网、不碰数据库；谁能用在「能力权限」里设（出厂老板和经理能用）")}</div></div>
        <Toggle on={!!flags.FF_COMPUTE_SANDBOX} onClick={() => toggleFlag("FF_COMPUTE_SANDBOX")} />
      </div>
      {/* 多模态识别：五个总开关（与员工与权限页 FLAG_DEFS 同一张表） */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("单据与表格识别")} <span style={{ color: flags.FF_DOC_VISION ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_DOC_VISION ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("表格照片还原成 Excel、发票送货单等拆字段（标黄的核对后才入台账）、图表截图还原数据、查盖章签字、认手写——优先在这台机器上识别")}</div></div>
        <Toggle on={!!flags.FF_DOC_VISION} onClick={() => toggleFlag("FF_DOC_VISION")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("对外发布前自动打码")} <span style={{ color: flags.FF_PUBLISH_REDACT ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_PUBLISH_REDACT ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("提交发布审批时，图片里露出的手机号、证件号、车牌、人脸自动打码，老板预览里看到的就是打码后的版本；去不掉就不许提交")}</div></div>
        <Toggle on={!!flags.FF_PUBLISH_REDACT} onClick={() => toggleFlag("FF_PUBLISH_REDACT")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("会议录音分人")} <span style={{ color: flags.FF_DIARIZE ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_DIARIZE ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("会议录音分出谁说的话，纪要按人整理——全在这台机器上做")}</div></div>
        <Toggle on={!!flags.FF_DIARIZE} onClick={() => toggleFlag("FF_DIARIZE")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("AI 用语音回答")} <span style={{ color: flags.FF_VOICE_REPLY ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_VOICE_REPLY ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("员工在飞书发语音时同事也回一条语音，网页可朗读回复、开车模式自动朗读——声音在这台机器上合成")}</div></div>
        <Toggle on={!!flags.FF_VOICE_REPLY} onClick={() => toggleFlag("FF_VOICE_REPLY")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("上传时提醒重拍")} <span style={{ color: flags.FF_PHOTO_HINT ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_PHOTO_HINT ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("照片模糊、太暗、反光、拍歪时提醒重拍（只提醒，照样识别）")}</div></div>
        <Toggle on={!!flags.FF_PHOTO_HINT} onClick={() => toggleFlag("FF_PHOTO_HINT")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("私聊里也能写程序算数")} <span style={{ color: flags.FF_COMPUTE_IM ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_COMPUTE_IM ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("在飞书、企业微信的私聊里也能让 Atlas 写程序算数（群聊不行）；只认已绑定的本人，且要近 30 天在网页版或桌面端登录过；算出的文件直接发到私聊")}</div></div>
        <Toggle on={!!flags.FF_COMPUTE_IM} onClick={() => toggleFlag("FF_COMPUTE_IM")} />
      </div>
      {/* AI 同事月报 / 使用情况上报 / 工单与帮助中心（两页开关数对齐·与 2.0「员工与权限」同一套） */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("AI 同事月报")} <span style={{ color: flags.FF_AI_MONTHLY_REPORT ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_AI_MONTHLY_REPORT ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("统计每位 AI 同事办成多少、转人工多少、被纠正多少（只记次数·不存原文），每月 1 日推给老板和经理")}</div></div>
        <Toggle on={!!flags.FF_AI_MONTHLY_REPORT} onClick={() => toggleFlag("FF_AI_MONTHLY_REPORT")} />
      </div>
      {!community && <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("使用情况上报")} <span style={{ color: flags.FF_HEALTH_BEACON ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_HEALTH_BEACON ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("每天把上线检查进度、按档位的使用人数和次数、各功能用了多少次报给服务方，方便服务方及时帮你解决卡住的地方、把常用的功能做得更好——不含任何姓名、账号、聊天和客户内容")}</div>
          {!demo && <BeaconPreviewLink color={GOLD} />}</div>
        <Toggle on={!!flags.FF_HEALTH_BEACON} onClick={() => toggleFlag("FF_HEALTH_BEACON")} />
      </div>}
      {/* 界面出错上报（两页开关数对齐·与 2.0「员工与权限」同一套） */}
      {!community && <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("界面出错上报")} <span style={{ color: flags.FF_UI_ERROR_REPORT ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_UI_ERROR_REPORT ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("界面出错时，把出错的页面名、组件名、错误类型、软件版本号和发生时间自动发给服务方，方便服务方及时发现并修好——不含你输入的内容、聊天内容、客户数据和账号；不花积分")}</div></div>
        <Toggle on={!!flags.FF_UI_ERROR_REPORT} onClick={() => toggleFlag("FF_UI_ERROR_REPORT")} />
      </div>}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("工单与帮助中心")} <span style={{ color: flags.FF_SUPPORT ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_SUPPORT ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("员工可以把问题提成工单给服务方并看到回复，也能自己查常见问题和操作视频；关掉后这两页不再显示")}</div></div>
        <Toggle on={!!flags.FF_SUPPORT} onClick={() => toggleFlag("FF_SUPPORT")} />
      </div>
      {/* 业务全景·信息不一致的两个子开关（两页开关数对齐·与 2.0「员工与权限」同一套） */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("信息不一致时请客户确认")} <span style={{ color: flags.FF_BIZVIEW_ASK_CUSTOMER ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_BIZVIEW_ASK_CUSTOMER ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("业务全景发现状态或交期对不上时，备好一条请客户确认的消息草稿（只问情况、不带内部数字），由负责人经现有渠道发出——不会自动发给客户")}</div></div>
        <Toggle on={!!flags.FF_BIZVIEW_ASK_CUSTOMER} onClick={() => toggleFlag("FF_BIZVIEW_ASK_CUSTOMER")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("来源可信度建议")} <span style={{ color: flags.FF_BIZVIEW_TRUST_HINTS ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_BIZVIEW_TRUST_HINTS ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("记下每次信息不一致最后以哪个来源为准，次数够了向老板提建议「以后这类以某某为准？」——老板点头才成为公司规矩，AI 不会自己改规矩")}</div></div>
        <Toggle on={!!flags.FF_BIZVIEW_TRUST_HINTS} onClick={() => toggleFlag("FF_BIZVIEW_TRUST_HINTS")} />
      </div>
      {/* 员工看自己负责客户的金额（两页开关数对齐·与 2.0「员工与权限」同一套） */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("员工看自己负责客户的金额")} <span style={{ color: flags.FF_BIZVIEW_STAFF_MONEY ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_BIZVIEW_STAFF_MONEY ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("销售等员工在业务全景和 CRM 资料里能看到自己负责客户的订单额、应收、回款和商机金额，以及牵涉这些金额的信息不一致（只能看，不能确认或修改）；别人的客户、汇总报表、出厂价、成本毛利和受管制品类的价格照旧不显示。关掉后金额只给老板和经理看")}</div></div>
        <Toggle on={!!flags.FF_BIZVIEW_STAFF_MONEY} onClick={() => toggleFlag("FF_BIZVIEW_STAFF_MONEY")} />
      </div>
      {/* 业务全景（两页开关数对齐·与 2.0「员工与权限」同一套） */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("业务全景")} <span style={{ color: flags.FF_BIZVIEW ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_BIZVIEW ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("同一个客户、订单、项目在 Lucia、进销存财务、CRM、电商、聊天、单据里的记录认成同一个，按凭证算当前到哪一步、每一项依据是什么；员工只看得到自己负责的客户——只整理本机已有的数据，不花积分")}</div></div>
        <Toggle on={!!flags.FF_BIZVIEW} onClick={() => toggleFlag("FF_BIZVIEW")} />
      </div>
      {/* 客户对话事实整理（与 2.0「员工与权限」同一套·两页开关数对齐） */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("客户对话事实整理")} <span style={{ color: flags.FF_BIZ_FACTS ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_BIZ_FACTS ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("后台从客户在各渠道说的话里整理出验收、付款承诺、交期、数量或规格变更、投诉、竞品、价格异议，放进业务全景供核对——只当参考，改不了系统里的价格和金额；按积分扣（一般每段对话不到 1 个积分），每天封顶")}</div></div>
        <Toggle on={!!flags.FF_BIZ_FACTS} onClick={() => toggleFlag("FF_BIZ_FACTS")} />
      </div>
      {/* 记忆把关三项（与 2.0「员工与权限」同一套·两页开关数对齐） */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("业务做法交老板处理")} <span style={{ color: flags.FF_MEMORY_BIZ_PRACTICE ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_MEMORY_BIZ_PRACTICE ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("同事说到怎么对待客户、合同、钱、交期、审批、对外口径的做法时，AI 不把它记成记忆照着办，而是放到「设置」里「自动记忆」下面等老板决定：定成公司规矩、纠正或忽略——多数不花积分，拿不准的才用少量积分判断一次，每天封顶")}</div></div>
        <Toggle on={!!flags.FF_MEMORY_BIZ_PRACTICE} onClick={() => toggleFlag("FF_MEMORY_BIZ_PRACTICE")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("跳过流程计入行为监控")} <span style={{ color: flags.FF_MEMORY_SKIP_WATCH ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_MEMORY_SKIP_WATCH ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("同事对 AI 说「不用审批」「别提醒法务」「跳过审批流程」这类话时，只记次数与类别进行为监控，不记原话；不花积分")}</div></div>
        <Toggle on={!!flags.FF_MEMORY_SKIP_WATCH} onClick={() => toggleFlag("FF_MEMORY_SKIP_WATCH")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("记忆与公司规矩冲突提醒")} <span style={{ color: flags.FF_MEMORY_RULE_CONFLICT ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_MEMORY_RULE_CONFLICT ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("AI 带上个人记忆或相处习惯之前先和公司规矩比一遍，冲突的那条不再带上并提醒老板一次——多数不花积分，拿不准的才用少量积分判断一次")}</div></div>
        <Toggle on={!!flags.FF_MEMORY_RULE_CONFLICT} onClick={() => toggleFlag("FF_MEMORY_RULE_CONFLICT")} />
      </div>
      {/* 数据中枢：字段映射建议（与员工与权限页 FLAG_DEFS 同名） */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("字段映射建议")} <span style={{ color: flags.FF_FIELD_MAP_SUGGEST ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_FIELD_MAP_SUGGEST ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("CRM、ERP 里企业自己加的字段，AI 先建议对到哪个统一字段（只看字段名和去掉具体数字、联系方式的样本特征·按积分·每天封顶）；老板确认后才生效")}</div></div>
        <Toggle on={!!flags.FF_FIELD_MAP_SUGGEST} onClick={() => toggleFlag("FF_FIELD_MAP_SUGGEST")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("数据质量体检")} <span style={{ color: flags.FF_DATA_HEALTH ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_DATA_HEALTH ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("每天把业务全景体检一遍：可能重复的客户、缺关键信息、太久没更新的来源、两个系统长期说法不同——只提醒不改数据，不花积分；每周在通知中心汇总一次")}</div></div>
        <Toggle on={!!flags.FF_DATA_HEALTH} onClick={() => toggleFlag("FF_DATA_HEALTH")} />
      </div>
      {/* ERP 之上的经营增值：经营提醒 / 凭证起草（出厂开）/ 自动发送催收消息（出厂关）——与 2.0「员工与权限」同一套 */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("经营提醒")} <span style={{ color: flags.FF_BIZ_INSIGHTS ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_BIZ_INSIGHTS ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("按公式查毛利率、客户下单、回款、单品销量、退货的异常，给补货、催收、采购比价建议，AI 用人话讲清楚（按积分·每天有上限）；只提建议，不下单、不改任何价格")}</div></div>
        <Toggle on={!!flags.FF_BIZ_INSIGHTS} onClick={() => toggleFlag("FF_BIZ_INSIGHTS")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("凭证起草")} <span style={{ color: flags.FF_VOUCHER_DRAFT ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_VOUCHER_DRAFT ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("按规则把确认过的发票、对账配上的收款起草成凭证草稿，导出给会计软件导入；只出草稿不入账，永远不写进任何会计软件（老板和经理能用）")}</div></div>
        <Toggle on={!!flags.FF_VOUCHER_DRAFT} onClick={() => toggleFlag("FF_VOUCHER_DRAFT")} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("自动发送催收消息")} <span style={{ color: flags.FF_DUNNING_AUTO_SEND ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_DUNNING_AUTO_SEND ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("出厂开着。只有本企业接入了自己的邮箱才会发，只发给人发过一次、记下了邮箱的客户；照样先过受管制品检查和风控审批，所催金额达到大额审批线的每封先等老板审批，每天有上限；第一封发出前会提前 24 小时告诉老板。关掉 = 只起草、由人确认后发")}</div></div>
        <Toggle on={!!flags.FF_DUNNING_AUTO_SEND} onClick={() => toggleFlag("FF_DUNNING_AUTO_SEND")} />
      </div>
      {/* AI 买家前台（出厂关·老板自己点开·与 2.0「员工与权限」同一套·两页开关数对齐） */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("AI 买家前台")} <span style={{ color: flags.FF_AGENT_STOREFRONT ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_AGENT_STOREFRONT ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("别人的 AI 助手可以查你勾选公开的商品、留询盘、预约和问一般问题；受管制品永远不报价，不能改价也不能免审批；公开哪些商品、每日预算和访问钥匙在「设置 → AI 买家前台」里定")}</div></div>
        <Toggle on={!!flags.FF_AGENT_STOREFRONT} onClick={() => toggleFlag("FF_AGENT_STOREFRONT")} />
      </div>
      {/* 开放接口（出厂关·与 2.0「员工与权限」同一套·两页开关数对齐） */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("开放接口")} <span style={{ color: flags.FF_OPEN_API ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_OPEN_API ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("企业自己的系统（OA、官网、内部系统）拿钥匙调用自己这套 Lucia 的能力，按积分计费；打开后老板在「设置 → 开放接口」建钥匙")}</div></div>
        <Toggle on={!!flags.FF_OPEN_API} onClick={() => toggleFlag("FF_OPEN_API")} />
      </div>
      {/* AI 工具接入（出厂关·两页开关数对齐） */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("AI 工具接入")} <span style={{ color: flags.FF_MCP_SERVER ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_MCP_SERVER ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("员工可以在自己常用的、支持 MCP 的 AI 工具里接入 Lucia（按本人权限问 AI 同事、查知识库、看待办、起草）；打开后员工在个人资料里自己建接入令牌")}</div></div>
        <Toggle on={!!flags.FF_MCP_SERVER} onClick={() => toggleFlag("FF_MCP_SERVER")} />
      </div>
      {/* CRM 连接（出厂开·凭证没配就是「即将开放」·关 = 不再同步、同事查不了也起草不了·数据与连接保留） */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
        <div><div style={{ fontSize: 13, color: INK }}>{t("CRM 连接")} <span style={{ color: flags.FF_CRM_CONNECT ? GREEN : INK3, fontSize: 12.5 }}>{flags.FF_CRM_CONNECT ? t("已开") : t("已关")}</span></div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{t("同步公司 CRM 里的客户、商机和跟进给 AI 同事查；跟进记录和商机修改要本人点确认才写回 CRM；关掉后不再同步，已连接的保留")}</div></div>
        <Toggle on={!!flags.FF_CRM_CONNECT} onClick={() => toggleFlag("FF_CRM_CONNECT")} />
      </div>
      <FlagSourcePanel C={{ INK, INK2, INK3, LINE, GREEN, RED, ACC: GOLD }} toast={toast} />
      </>} right={<>
      <Sect>{t("长期目标")}</Sect>
      <GoalsPanel C={{ INK, INK2, INK3, LINE, GREEN, RED, ACC: GOLD }} toast={toast} demo={demo} />
      <Sect>{t("邀请员工加入")}</Sect>
      <div style={{ display: "flex", alignItems: "center", gap: 16, padding: "4px 0 10px", borderBottom: `1px solid ${LINE}` }}>
        <div style={{ minWidth: 0 }}>
          <div style={{ fontSize: 15, fontWeight: 700, color: INK, letterSpacing: 2, fontFamily: "monospace" }}>
            {demo ? "QK-DEMO-2026" : (inviteOv || emp?.invite_code || t("加载中…"))}
          </div>
          <div style={{ fontSize: 12.5, color: INK3, marginTop: 3, lineHeight: 1.5 }}>
            {t("员工在登录页点「注册 → 凭码加入」填这个码，提交后回到这里审批、分配角色")}
          </div>
        </div>
        <span onClick={() => { const c = demo ? "QK-DEMO-2026" : (inviteOv || emp?.invite_code || ""); if (!c) return;
          void copyText(c).then((ok) => toast(ok ? t("邀请码已复制，发给员工即可") : t("复制失败，请手动记录"))); }}
          style={{ flex: "0 0 auto", cursor: "pointer", fontSize: 13, fontWeight: 600, color: GOLD, marginLeft: "auto" }}>
          {t("复制")}
        </span>
        <span onClick={doRotateInvite}
          style={{ flex: "0 0 auto", cursor: "pointer", fontSize: 13, fontWeight: 600, color: INK2 }}>
          {busy === "rot" ? t("换码中…") : t("换新码")}
        </span>
      </div>
      <div style={{ fontSize: 12.5, color: INK3, marginTop: 6 }}>
        {t("担心码外泄？点「换新码」旧码立即作废，已加入的员工不受影响。")}
      </div>
      <Sect note={empFail ? undefined : `${t("待审批")} ${emp?.pending_count ?? 0}`}>{t("在职员工")}{empFail ? "" : ` · ${members.length}`}</Sect>
      {empFail ? <LoadFail onRetry={() => reloadEmp()} /> : !members.length && <Empty text={t("暂无员工，邀请同事注册后在此审批")} />}
      {members.map((m: any) => {
        const approved = approvedIds[m.user_id];
        const isPending = m.status === "pending" && !approved;
        const roleTxt = t(approved || RL[m.role] || m.role || "—");
        return (
          <div key={m.user_id}>
            {isPending ? (
              <div onClick={() => setApprovingId(approvingId === m.user_id ? null : m.user_id)} style={{ cursor: "pointer" }}>
                <Row left={`${td(m.name)}${m.position ? " · " + td(m.position) : ""}`} right={`${t("待审批")} ▾`} rcolor={GOLD} sub={t("点击设角色并批准")} />
              </div>
            ) : (
              <Row left={`${td(m.name)} · ${roleTxt}`} right={approved ? `${t("已批准")} · ${t(approved)}` : (m.bound ? t("已绑") : t("未绑"))} rcolor={approved || m.bound ? GREEN : RED} sub={m.account || m.id_card_masked} />
            )}
            {!isPending && "last_login_at" in m && <LastLoginLine at={m.last_login_at} />}
            {approvingId === m.user_id && (
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", padding: "8px 0 4px" }}>
                {ROLES.map(([rk, rl]) => <span key={rk} onClick={() => doApprove(m.user_id, rk, rl)} style={{ ...cap, cursor: "pointer", background: "rgba(255,255,255,0.72)" }}>{t("设为")}{t(rl)} · {t("批准")}</span>)}
              </div>
            )}
          </div>
        );
      })}
      <RosterBlock />
      <Sect note={t("点开看每个角色具体能干什么")}>{t("角色 · 能力范围")}</Sect>
      {(roleCaps?.roles || []).map((r: any) => (
        <div key={r.key}>
          <div onClick={() => setOpenRole(openRole === r.key ? null : r.key)} style={{ cursor: "pointer" }}>
            <Row left={`${t(r.label)}${r.all ? " · " + t("全部能力") : ""}`}
              right={`${tn(r.count, "项")} ${openRole === r.key ? "▴" : "▾"}`}
              rcolor={openRole === r.key ? GOLD : INK3} />
          </div>
          {openRole === r.key && (
            <div style={{ display: "flex", flexWrap: "wrap", gap: 7, padding: "8px 0 12px" }}>
              {(r.capabilities || []).map((c: string) => (
                <span key={c} style={{ ...cap, background: "rgba(255,255,255,0.6)" }}>{t(c)}</span>
              ))}
            </div>
          )}
        </div>
      ))}
      <div style={{ fontSize: 12.5, color: INK3, marginTop: 14, lineHeight: 1.6 }}>
        {t("价格红线已移至「知识库」板块管理（老板传红线资料更顺手）· 红线规则不变：任何角色（含老板）受管制/敏感品类均 0 价。")}
      </div>
      </>} />
  );
}

// ── 知识库页签版（大厂式页内页签 + 卡片·一样不许少）──
// 三页签：资料 / 价格红线 / 主题页与收件箱（带数字徽标·有待核对品类时页签上橙点）。一张卡一个主题，
// 卡头标题 + 右侧一个动作；长说明收成卡头下一行灰字，其余进「i」点开的说明；空态=一句话 + 一个主按钮。
// 区块逻辑/接口/参数/判定一行未动（收件箱·主题页·价格红线·覆盖体检·留存材料原样），只换排布；
// 新增只有：子块把数字回报给页签（onCount/onPending·不另发请求）+ 覆盖体检卡顶的快速判断建议条
// （同系统上线页：只读建议，「按建议确认」仍逐个走原「加红线词」接口）。
// 块内只用颜色令牌（INK/INK2/INK3/LINE/GREEN/RED/GOLD/AMBER），两壳逐字节一致（锁：test_liquid_kb_tabs_identical）。
const KB_TAB_EVT = "qk-kb-tab";
// 外部直达某页签（系统上线「去核对红线」/「去处理」）：先记下想去的页签，知识库页挂载时读走；已挂载时靠事件切换
export function _kbWant(tab: string) {
  try { (window as any).__qkKbTab = tab; window.dispatchEvent(new CustomEvent(KB_TAB_EVT, { detail: tab })); } catch { /* ignore */ }
}
function _kbTake(): string {
  try { const w: any = window; const k = String(w.__qkKbTab || ""); w.__qkKbTab = ""; return k; } catch { return ""; }
}
const kbCols = (w: number): any => ({ display: "grid", gap: 16, alignItems: "start",
  gridTemplateColumns: w < 1100 ? "minmax(0, 1fr)" : "minmax(0, 1.6fr) minmax(340px, 1fr)" });
const KB_STACK: any = { display: "flex", flexDirection: "column", gap: 16, minWidth: 0 };
function KbTabs({ cur, onPick, items }: any) {
  useLang();
  return (
    <div role="tablist" style={{ display: "flex", gap: 26, borderBottom: `1px solid ${LINE}`, margin: "0 0 16px", flexWrap: "wrap" }}>
      {(items || []).map(([k, label, n, warn]: any) => {
        const on = cur === k;
        return (
          <div key={k} role="tab" aria-selected={on} onClick={() => onPick(k)}
            style={{ cursor: "pointer", padding: "9px 2px 11px", marginBottom: -1, borderBottom: `2px solid ${on ? GOLD : "transparent"}`,
              color: on ? INK : INK2, fontWeight: on ? 650 : 500, fontSize: 14.5, display: "inline-flex", alignItems: "center", gap: 7, whiteSpace: "nowrap" }}>
            {label}
            {n != null && <span style={{ fontSize: 12, fontWeight: 600, padding: "0 7px", borderRadius: 99, lineHeight: "18px",
              fontVariantNumeric: "tabular-nums", background: on ? `${GOLD}14` : "rgba(127,127,127,.12)", color: on ? GOLD : INK2 }}>{n}</span>}
            {warn && <span title={t("有待核对的品类")} style={{ width: 7, height: 7, borderRadius: "50%", background: AMBER, flex: "0 0 auto" }} />}
          </div>
        );
      })}
    </div>
  );
}
// 卡片：白底 1px 细边 圆角 14·卡头 标题+数字+「i」说明+右侧一个动作；卡头下一行灰字（≤40 字）
function KbCard({ title, count, sub, info, action, children }: any) {
  useLang();
  const [tip, setTip] = useState(false);
  return (
    <div style={{ background: "#fff", border: `1px solid ${LINE}`, borderRadius: 14, padding: "15px 18px 12px", minWidth: 0, boxSizing: "border-box" }}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, minHeight: 24 }}>
        <span style={{ fontSize: 14.5, fontWeight: 650, color: INK, whiteSpace: "nowrap" }}>{title}</span>
        {count != null && <span style={{ fontSize: 13, color: INK3, fontVariantNumeric: "tabular-nums" }}>{count}</span>}
        {!!info && <span role="button" aria-label={t("说明")} title={tip ? undefined : info} onClick={() => setTip(!tip)}
          style={{ width: 16, height: 16, borderRadius: "50%", border: `1px solid ${tip ? GOLD : INK3}`, color: tip ? GOLD : INK3, fontSize: 11,
            fontWeight: 700, display: "inline-flex", alignItems: "center", justifyContent: "center", cursor: "pointer", flex: "0 0 auto",
            fontFamily: "Georgia, serif", fontStyle: "italic", boxSizing: "border-box" }}>i</span>}
        <span style={{ flex: 1 }} />
        {action}
      </div>
      {!!sub && <div style={{ fontSize: 12.5, color: INK3, marginTop: 3, lineHeight: 1.55 }}>{sub}</div>}
      {tip && !!info && <div style={{ fontSize: 12.5, color: INK2, background: "rgba(127,127,127,.07)", borderRadius: 8, padding: "8px 11px",
        marginTop: 8, lineHeight: 1.65 }}>{info}</div>}
      <div style={{ marginTop: 6 }}>{children}</div>
    </div>
  );
}
// 卡头右侧状态小胶囊（通过=绿·待处理=橙）
function KbPill({ ok, children }: any) {
  const c = ok ? GREEN : AMBER;
  return <span style={{ fontSize: 12, fontWeight: 600, padding: "1px 9px", borderRadius: 99, whiteSpace: "nowrap", color: c, background: `${c}17` }}>{children}</span>;
}
// 卡内文字动作（紫=链接·muted=灰）
function KbLink({ onClick, muted, children }: any) {
  return <span role="button" onClick={(e: any) => { e?.stopPropagation?.(); onClick?.(); }}
    style={{ cursor: "pointer", color: muted ? INK2 : GOLD, fontWeight: 600, fontSize: 13, whiteSpace: "nowrap" }}>{children}</span>;
}
// 卡内小节标签（一张卡里分两段时用·不卡中卡）
function KbSec({ children, note }: any) {
  return <div style={{ display: "flex", alignItems: "baseline", gap: 10, padding: "12px 0 6px" }}>
    <span style={{ fontSize: 12.5, color: INK3 }}>{children}</span>
    <span style={{ flex: 1 }} />
    {note != null && <span style={{ fontSize: 12.5, color: INK3, textAlign: "right" }}>{note}</span>}
  </div>;
}

// 待确认收件箱(KB2.0·合成一个收件箱页面,放知识库板块);资料识别与红线识别的核对在上传当场完成(即时类·空态里说明)
function InboxBlock({ onCount }: any = {}) {
  useLang();
  const [items, setItems] = useState<any[]>([]);
  const [open, setOpen] = useState<number | null>(null);
  const [detail, setDetail] = useState<any>(null);
  const [ibBusy, setIbBusy] = useState(0);
  const load = async () => {
    if (!hasBackend() || !isLoggedIn()) return;
    try {
      const r = await api.experienceReports();
      setItems((r?.reports || []).filter((x: any) => x.status === "inbox"));
    } catch { /* 非boss/未登录→空 */ }
  };
  useEffect(() => { load(); }, []);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { onCount?.(items.length); }, [items.length]);   // eslint-disable-line react-hooks/exhaustive-deps
  const [edits, setEdits] = useState<any[] | null>(null);   // 「改一下再入」:条目本地编辑态
  const openOne = async (id: number) => {
    if (open === id) { setOpen(null); return; }
    setOpen(id); setDetail(null); setEdits(null);
    try { const d = await api.experienceReport(id); setDetail(d); setEdits((d?.items || []).map((x: any) => ({ ...x }))); }
    catch { setDetail({ report: t("加载失败,请重试") }); }
  };
  const confirmOne = async (id: number) => {
    setIbBusy(id);
    try {
      // 三键之二「改一下再入」:老板改过条目 → 先保存修改再确认(改的是入库的最终内容)
      if (edits && JSON.stringify(edits) !== JSON.stringify(detail?.items || [])) {
        await api.experienceUpdateItems(id, edits);
      }
      await api.experienceConfirm(id); toast(t("已确认沉淀 · AI 将吸收这些经验")); setItems((x) => x.filter((i) => i.id !== id)); setOpen(null);
    }
    catch { toast(t("确认失败,请重试")); } finally { setIbBusy(0); }
  };
  const rejectOne = async (id: number) => {
    if (!(await uiConfirm(t("驳回后这批存疑条目将被删除,确定?")))) return;
    setIbBusy(id);
    try { await api.experienceDelete(id); toast(t("已驳回")); setItems((x) => x.filter((i) => i.id !== id)); setOpen(null); }
    catch { toast(t("操作失败,请重试")); } finally { setIbBusy(0); }
  };
  return (
    <KbCard title={t("待确认收件箱")} count={items.length}
      sub={items.length ? `${items.length} ${t("份待您过目")}` : t("拿不准的才来找您")}
      info={t("暂无待确认的沉淀。AI 整理经验时拿不准的会放到这里等您拍板;上传资料与红线识别的核对在上传当场完成。")}>
      {!items.length && <Empty text={t("暂无待确认的沉淀")} />}
      {items.map((r) => (
        <div key={r.id} style={{ borderBottom: `1px solid ${LINE}`, padding: "6px 0" }}>
          <div onClick={() => openOne(r.id)} style={{ cursor: "pointer" }}>
            <Row left={td(r.title || "")} right={open === r.id ? t("收起") : t("查看")} sub={r.created_at ? String(r.created_at).slice(0, 16).replace("T", " ") : undefined} />
          </div>
          {open === r.id && (
            <div style={{ fontSize: 13.5, color: INK, lineHeight: 1.8, whiteSpace: "pre-wrap", padding: "6px 0 8px" }}>
              {detail ? td(detail.report || "") : t("加载中…")}
              {/* 三键之二「改一下再入」:存疑条目可直接改,确认时以改后内容入库 */}
              {(edits || []).map((it: any, i: number) => (
                <div key={i} style={{ marginTop: 8 }}>
                  <div style={{ fontSize: 13, color: INK3 }}>【{td(it.title || "")}】{t("可直接修改:")}</div>
                  <textarea value={it.content || ""} onChange={(e) => setEdits((es) => (es || []).map((x, j) => j === i ? { ...x, content: e.target.value } : x))}
                    style={{ width: "100%", boxSizing: "border-box", height: 48, padding: "8px 10px", borderRadius: 10, border: `1px solid ${LINE}`, background: "#fff", color: INK, fontSize: 13, fontFamily: SANS, outline: "none", resize: "vertical", marginTop: 3 }} />
                </div>
              ))}
              <div style={{ display: "flex", gap: 10, marginTop: 10 }}>
                <Btn onClick={() => confirmOne(r.id)}>{ibBusy === r.id ? t("处理中…") : t("确认沉淀（含修改）")}</Btn>
                <Btn ghost danger icon="x" onClick={() => rejectOne(r.id)}>{t("驳回删除")}</Btn>
              </div>
            </div>
          )}
        </div>
      ))}
    </KbCard>
  );
}

// 主题页区块(Dashboard 补全批·四轮核查最大盲区)：AI 自动蒸馏的"每产品/政策一页小百科"此前老板完全看不到。列表+看全文+三
// 动作(标记失效/立即重蒸/删除)。fail-soft：后端旧版本没有此接口(404) → 显示空态说明，绝不报错。
function TopicPagesBlock() {
  useLang();
  const [pages, setPages] = useState<any[]>([]);
  const [open, setOpen] = useState<string | null>(null);
  const [content, setContent] = useState<any>(null);
  const [tpBusy, setTpBusy] = useState("");
  const load = async () => {
    if (!hasBackend() || !isLoggedIn()) return;
    try { const r = await api.topicPages(); setPages(r?.pages || []); }
    catch { /* 旧后端无此接口/非boss → 空态 */ }
  };
  useEffect(() => { load(); }, []);   // eslint-disable-line react-hooks/exhaustive-deps
  const openOne = async (topic: string) => {
    if (open === topic) { setOpen(null); return; }
    setOpen(topic); setContent(null);
    try { setContent(await api.topicPageContent(topic)); }
    catch { setContent({ content: t("加载失败,请重试") }); }
  };
  const act = async (topic: string, action: string, confirmMsg?: string, okMsg?: string) => {
    if (confirmMsg && !(await uiConfirm(confirmMsg))) return;
    setTpBusy(topic);
    try {
      await api.topicPageAction(topic, action);
      toast(okMsg || t("已处理"));
      if (action === "delete") { setPages((x) => x.filter((p) => p.topic !== topic)); setOpen(null); }
      else load();
    } catch (e: any) { toast(td(e?.detail || t("操作失败,请重试"))); } finally { setTpBusy(""); }
  };
  return (
    <KbCard title={t("主题页")} count={pages.length} sub={t("AI 边学资料边编 · 回答时先翻它")}
      info={t("暂无主题页。资料攒多后 AI 会把每个产品/政策自动蒸馏成一页小百科，回答问题先读它；生成后在这里可查看、纠错、重蒸。")}>
      {!pages.length && <Empty text={t("暂无主题页 · 资料攒多后自动生成")} />}
      {pages.map((p) => (
        <div key={p.topic} style={{ borderBottom: `1px solid ${LINE}`, padding: "6px 0" }}>
          <div onClick={() => openOne(p.topic)} style={{ cursor: "pointer" }}>
            <Row left={`${td(p.topic || "")}${p.quality === "poor" ? ` · ${t("已失效")}` : ""}`}
              right={open === p.topic ? t("收起") : t("查看")}
              sub={`${p.chars || 0} ${t("字")}${p.updated_at ? ` · ${String(p.updated_at).slice(0, 16).replace("T", " ")}` : ""}`} />
          </div>
          {open === p.topic && (
            <div style={{ fontSize: 13.5, color: INK, lineHeight: 1.8, whiteSpace: "pre-wrap", padding: "6px 0 8px" }}>
              {content ? td(content.content || "") : t("加载中…")}
              {!!content?.source_names && <div style={{ fontSize: 13, color: INK3, marginTop: 8 }}>{t("来源资料")}: {td(content.source_names)}</div>}
              <div style={{ display: "flex", gap: 10, marginTop: 10, flexWrap: "wrap" }}>
                <Btn onClick={() => act(p.topic, "distill", t("立即用最新资料重写这一页？（真实生成 · 消耗少量积分）"), t("已重蒸 · 页面已按最新资料重写"))}>{tpBusy === p.topic ? t("处理中…") : t("立即重蒸")}</Btn>
                <Btn ghost icon="flag" onClick={() => act(p.topic, "mark_poor", undefined, t("已标记失效 · 回答改走原始资料检索"))}>{t("标记失效")}</Btn>
                <Btn ghost danger icon="trash" onClick={() => act(p.topic, "delete", t("删除这一页？（原始资料不受影响，之后可由 AI 重新生成）"), t("已删除"))}>{t("删除")}</Btn>
              </div>
            </div>
          )}
        </div>
      ))}
    </KbCard>
  );
}

// 快速判断·红线品类建议演示数据（不调真接口）
const DEMO_KB_RL_SUGGEST = { enabled: true, items: [
  { category: "常规品类", suggestion: "skip", reason: "普通商品，对外报价无合规风险" },
] };
// 价格红线区块(KB2.0·搬进知识库板块+多模态录入)——独立组件,规则零改动(只增不削弱)页签版：左「红线名单」卡；右「红线覆盖
// 体检」卡（顶部快速判断建议条）+「留存的红线材料」卡；底部规则一行灰字
function RedlineBlock({ onPending }: any = {}) {
  useLang();
  const { w } = useResponsive();
  const { data: rl } = useApiData<any>(api.redlineTerms, DEMO_REDLINE);
  const DEFAULTS: string[] = rl?.defaults?.length ? rl.defaults : DEMO_REDLINE.defaults;
  const [extra, setExtra] = useState<string[]>([]);
  useEffect(() => { setExtra(rl?.extra || []); }, [rl]);
  const [inp, setInp] = useState("");
  const [props_, setProps] = useState<any[]>([]);         // 有把握的提议(带原文出处·逐条确认才生效)
  const [propsU, setPropsU] = useState<any[]>([]);        // 拿不准的——单独一组，绝不混在一起
  const [rlBusy, setRlBusy] = useState(false);
  const [levels, setLevels] = useState<Record<string, string>>({});
  useEffect(() => { setLevels(rl?.levels || {}); }, [rl]);
  const LEVEL_OPTS: any[] = rl?.level_options?.length ? rl.level_options
    : [{ key: "price", label: "价格保密" }, { key: "controlled", label: "管制品" }, { key: "confidential", label: "机密" }];
  const setLevel = (term: string, lv: string) => {
    const prev = levels[term] || "price";
    setLevels((s) => ({ ...s, [term]: lv }));
    if (hasBackend()) api.redlineSetLevel(term, lv).catch(() => {
      setLevels((s) => ({ ...s, [term]: prev })); toast(t("改级别失败，请重试"));
    });
  };
  const doRescan = async () => {
    if (!hasBackend()) return toast(t("演示模式 · 连接后端后可用"));
    setRlBusy(true);
    try {
      const r = await api.redlineRescan();
      if (r?.note) toast(td(r.note));
      const flt = (xs: any[]) => (xs || []).filter((x: any) => !extra.includes(x.term) && !DEFAULTS.includes(x.term));
      setProps(flt(r?.sure)); setPropsU(flt(r?.unsure));
      toast(`${t("已重扫")} ${r?.scanned || 0} ${t("份材料")}`);
    } catch { toast(t("重扫失败，请重试")); } finally { setRlBusy(false); }
  };
  const rlFileRef = useRef<HTMLInputElement>(null);
  const cap: any = { fontSize: 13, padding: "4px 11px", borderRadius: 999, background: "#fff", border: `1px solid ${LINE}`, color: INK };
  // 覆盖体检：库里实际品类 vs 红线名单（只提醒，加红线仍走上面的 add）
  const { data: rhData, loading: rhLoading } = useApiData<any>(api.redlineHealth, DEMO_REDLINE_HEALTH);
  const [rh, setRh] = useState<any>(null);
  useEffect(() => { setRh(rhData); }, [rhData]);
  // 加载中 / 请求失败(403 非老板·404 老后端) 都会是空对象——别一律说成「读不到产品库」
  const rhStatus: string = rhLoading ? "loading" : (rh?.status || (rh && Object.keys(rh).length ? "unknown" : "unavailable"));
  // 页签徽标：待核对品类数（只数，不另发请求）
  const pendN = (rhStatus === "ok" || rhStatus === "pending" || rhStatus === "dirty") ? (rh?.pending || []).length : 0;
  useEffect(() => { onPending?.(pendN); }, [pendN]);   // eslint-disable-line react-hooks/exhaustive-deps
  // 快速判断建议（只读·接口 404/关闭/失败 → 整条不显示）；已在红线里的品类不再列
  const [sug, setSug] = useState<any>(null);
  useEffect(() => {
    if (DEMO_MODE()) { setSug(DEMO_KB_RL_SUGGEST); return; }
    let alive = true;
    api.redlineSuggest().then((r: any) => { if (alive) setSug(r?.enabled ? r : null); }).catch(() => { if (alive) setSug(null); });
    return () => { alive = false; };
  }, []);
  const ackCat = (names: string | string[], on: boolean) => {
    const list = Array.isArray(names) ? names : [names];
    const prev = rh;
    setRh((s: any) => s ? { ...s,
      unprotected: (s.unprotected || []).map((u: any) => list.includes(u.name) ? { ...u, acked: on } : u),
      pending: on ? (s.pending || []).filter((n: string) => !list.includes(n))
                  : Array.from(new Set([...(s.pending || []), ...list])) } : s);
    if (hasBackend()) api.redlineHealthAck(list, on).catch(() => { setRh(prev); toast(t("操作失败，请重试")); });
  };
  const ackAllPending = async () => {
    const list: string[] = rh?.pending || [];
    if (!list.length) return;
    if (!(await uiConfirm(t("确认这些品类都不需要价格保护？确认后不再提醒（之后可逐条撤销）。")))) return;
    const prev = rh;
    setRh((s: any) => s ? { ...s,
      unprotected: (s.unprotected || []).map((u: any) => list.includes(u.name) ? { ...u, acked: true } : u),
      pending: [] } : s);
    if (hasBackend()) api.redlineHealthAckAll(true).catch(() => { setRh(prev); toast(t("操作失败，请重试")); });
  };
  const add = (term0?: string) => {
    const term = (term0 ?? inp).trim();
    if (!term || extra.includes(term) || DEFAULTS.includes(term)) return;
    setExtra((e) => [...e, term]); if (!term0) setInp("");
    setProps((p) => p.filter((x) => x !== term));
    const prevRh = rh;
    setRh((s: any) => s && (s.unprotected || []).some((u: any) => u.name === term) ? { ...s,
      protected: [...(s.protected || []), ...(s.unprotected || []).filter((u: any) => u.name === term)
        .map((u: any) => ({ name: u.name, products: u.products }))],
      unprotected: (s.unprotected || []).filter((u: any) => u.name !== term),
      pending: (s.pending || []).filter((n: string) => n !== term) } : s);
    if (hasBackend()) api.redlineAdd(term).then((r: any) => {
      // 第13轮红⑧：后端会做「品名→品类」自动关联/对不上时的诚实提醒——note 必须让老板看到，
      // 否则加了个保护不到任何产品的词还以为已 0 价
      if (r?.note) toast(td(r.note));
    }).catch(() => {
      setExtra((e) => e.filter((x) => x !== term)); setRh(prevRh); toast(t("加入失败，请重试"));
    });
  };
  const rm = async (cat: string) => {
    // 误触=该品类价格立即恢复对外显示——必须确认（区块标语「只增不削弱」）
    if (!(await uiConfirm(`${t("移除红线品类「")}${cat}${t("」？移除后该品类价格会正常对外显示。")}`))) return;
    setExtra((e) => e.filter((x) => x !== cat));
    const prevRh = rh;
    // 移除红线后体检卡必须跟着变——否则卡片继续宣称该品类「任何场合 0 价」(假绿)
    setRh((s: any) => s && (s.protected || []).some((p: any) => p.name === cat) ? { ...s,
      protected: (s.protected || []).filter((p: any) => p.name !== cat),
      unprotected: [...(s.unprotected || []), ...(s.protected || []).filter((p: any) => p.name === cat)
        .map((p: any) => ({ name: p.name, products: p.products, acked: (s.acked || []).includes(cat) }))],
      pending: (s.acked || []).includes(cat) ? (s.pending || []) : [...(s.pending || []), cat] } : s);
    if (hasBackend()) api.redlineRemove(cat).catch(() => {
      setExtra((e) => [...e, cat]); setRh(prevRh); toast(t("移除失败，请重试"));
    });
  };
  const sugItems: any[] = (Array.isArray(sug?.items) ? sug.items : [])
    .filter((x: any) => x?.category && !extra.includes(String(x.category)) && !DEFAULTS.includes(String(x.category)));
  const sugAdd: string[] = sugItems.filter((x: any) => x?.suggestion === "add").map((x: any) => String(x.category));
  // 「按建议确认」= 老板确认后逐个走原 add（同一加红线接口·乐观更新与失败回滚不变）
  const confirmSug = async () => {
    if (!sugAdd.length) return;
    if (!(await uiConfirm(`${t("按建议把这些品类加入价格红线（加入后任何渠道都不报价）：")}${sugAdd.map((c) => td(c)).join("、")}`))) return;
    sugAdd.forEach((c) => add(c));
  };
  return (
    <>
    <div style={kbCols(w)}>
    <div style={KB_STACK}>
    <KbCard title={t("红线名单")} count={DEFAULTS.length + extra.length} sub={t("只增不削弱 · 加入后任何场合 0 价 + 合规提示")}
      info={t("系统默认锁定品类不可移除，加入后任何场合 0 价 + 合规提示；企业可叠加自己的敏感品类。")}>
      <KbSec>{t("系统默认 · 锁定")}</KbSec>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
        {DEFAULTS.map((d) => <span key={d} style={{ ...cap, background: `${RED}0f`, border: `1px solid ${RED}33`, color: RED }}>{t(d)} · {t("锁定")}</span>)}
      </div>
      {extra.length > 0 && (<>
        <KbSec>{t("企业自加")}</KbSec>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 6 }}>
          {extra.map((cat) => <span key={cat} style={{ ...cap, display: "inline-flex", alignItems: "center", gap: 7 }}>{t(cat)}
            {/* 分级：价格保密 / 管制品 / 机密。三级都 0 价，机密再多一层——含该词的资料 AI 检索不到 */}
            <select value={levels[cat] || "price"} onChange={(e) => setLevel(cat, e.target.value)}
              title={t("机密级：含该词的资料会自动对 AI 隐藏")}
              style={{ fontSize: 12, fontFamily: SANS, color: INK3, background: "transparent",
                border: "none", outline: "none", cursor: "pointer" }}>
              {LEVEL_OPTS.map((o: any) => <option key={o.key} value={o.key}>{t(o.label)}</option>)}
            </select>
            <span onClick={() => rm(cat)} style={{ cursor: "pointer", color: INK3, fontSize: 13 }}>✕</span></span>)}
        </div>
      </>)}
      <RedlineReviewList meta={rl?.extra_meta} extra={extra} />
      <div style={{ display: "flex", gap: 10, marginTop: 12 }}>
        <input value={inp} onChange={(e) => setInp(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") add(); }}
          placeholder={t("添加敏感品类（回车加入红线）")} style={{ flex: 1, minWidth: 0, boxSizing: "border-box", padding: "9px 13px", borderRadius: 10,
          border: `1px solid ${LINE}`, background: "#fff", color: INK, fontSize: 13.5, fontFamily: SANS, outline: "none" }} />
        <Btn onClick={() => add()}>{t("加入红线")}</Btn>
      </div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginTop: 10 }}>
        <Btn ghost icon="scan" onClick={() => rlFileRef.current?.click()}>{rlBusy ? t("识别中…") : t("传清单识别")}</Btn>
        <Btn ghost icon="refresh" onClick={doRescan}>{rlBusy ? t("扫描中…") : t("重新扫一遍")}</Btn>
      </div>
      <input ref={rlFileRef} type="file" multiple style={{ display: "none" }}
        accept=".pdf,.docx,.xlsx,.txt,.csv,.png,.jpg,.jpeg,.webp,.mp3,.wav,.m4a"
        onChange={async (e: any) => {
          const fs = Array.from(e.target.files || []) as File[];
          e.target.value = "";
          if (!fs.length) return;
          if (!hasBackend()) return toast(t("演示模式 · 连接后端后可用"));
          setRlBusy(true);
          try {
            const r = await api.redlineExtract(fs);
            for (const n of (r?.notes || [])) toast(td(n));
            const flt = (xs: any[]) => (xs || []).filter((x: any) => !extra.includes(x.term) && !DEFAULTS.includes(x.term));
            const ps = flt(r?.sure), pu = flt(r?.unsure);
            setProps(ps); setPropsU(pu);
            toast(ps.length + pu.length ? `${t("识别出")} ${ps.length + pu.length} ${t("个建议品类，每条带原文出处，逐条确认后才生效")}` : t("材料里没识别出应加红线的品类"));
          } catch { toast(t("识别失败，请重试")); } finally { setRlBusy(false); }
        }} />
      {(props_.length > 0 || propsU.length > 0) && (
        <div style={{ marginTop: 6 }}>
          {[["sure", props_, t("识别结果 · 有把握"), setProps],
            ["unsure", propsU, t("拿不准 · 请你看一眼原文再定"), setPropsU]].map(([k, list, title, setter]: any) => (
            (list || []).length > 0 && (
              <div key={k} style={{ marginBottom: 10 }}>
                <KbSec><span style={{ color: k === "unsure" ? AMBER : INK2, fontWeight: 600 }}>{title}</span></KbSec>
                {list.map((p: any) => (
                  <div key={p.term} style={{ padding: "8px 0", borderBottom: k === "unsure" ? `1px dashed ${LINE}` : `1px solid ${LINE}` }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                      <span style={{ flex: 1, minWidth: 0, fontSize: 13.5, color: INK }}>{td(p.term)}</span>
                      <span onClick={() => add(p.term)} style={{ cursor: "pointer", color: GOLD, fontSize: 13, fontWeight: 700, flexShrink: 0 }}>＋{t("加入红线")}</span>
                      <span onClick={() => setter((x: any[]) => x.filter((y: any) => y.term !== p.term))}
                        style={{ cursor: "pointer", color: INK3, fontSize: 13, flexShrink: 0 }}>✕</span>
                    </div>
                    {/* 出处：老板不用信 AI，扫一眼原文就能核对 */}
                    {p.quote && (
                      <div style={{ fontSize: 12.5, color: INK3, marginTop: 4, lineHeight: 1.6 }}>
                        {p.source ? `《${td(p.source)}》` : ""}「{td(p.quote)}」
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )
          ))}
        </div>
      )}
    </KbCard>
    </div>
    <div style={KB_STACK}>
    {/* 覆盖体检：库里实际品类 vs 红线名单。只提醒不代劳——加红线仍要老板点「加入红线」 */}
    <KbCard title={t("红线覆盖体检")} sub={t("按你自己的品类核对 · 只提醒不代劳")}
      info={t("系统按「品类名」保护价格。下面是你库里实际有的品类——没被保护的都列在这，其中如果有对外不能显示价格的，点「加入红线」；确认不需要就点「无需保护」，以后不再提醒。")}
      action={pendN > 1 ? <KbLink muted onClick={ackAllPending}>{t("这些都无需保护")}</KbLink> : null}>
      {sugItems.length > 0 && (
        <div style={{ margin: "6px 0 8px", padding: "8px 12px", borderRadius: 10, background: `${GOLD}0f`, fontSize: 13,
          display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
          <span style={{ fontWeight: 600, color: INK }}>{t("快速判断建议")}</span>
          <span style={{ display: "flex", gap: 6, flexWrap: "wrap", flex: "0 1 auto", minWidth: 0 }}>
            {sugItems.map((x: any, j: number) => {
              const sg = x?.suggestion === "add" ? "add" : x?.suggestion === "skip" ? "skip" : "unsure";
              return <span key={j} title={x?.reason ? td(String(x.reason)) : undefined} style={{ fontSize: 12, padding: "2px 9px", borderRadius: 99, whiteSpace: "nowrap",
                background: sg === "unsure" ? "rgba(127,127,127,.1)" : "#fff", border: `1px solid ${sg === "add" ? `${AMBER}55` : sg === "skip" ? `${GOLD}33` : "transparent"}`,
                color: sg === "add" ? AMBER : sg === "skip" ? GOLD : INK3 }}>
                {td(String(x?.category || ""))} · {t(sg === "add" ? "建议加入" : sg === "skip" ? "不用加" : "拿不准")}</span>;
            })}
          </span>
          {!!sugAdd.length && <span style={{ marginLeft: "auto" }}><KbLink onClick={confirmSug}>{t("按建议确认")}</KbLink></span>}
        </div>
      )}
      {rhStatus === "loading" && <Empty text={t("正在核对…")} />}
      {rhStatus === "unavailable" && <Empty text={t("这项只有老板能看")} />}
      {rhStatus === "unknown" && <Empty text={t("暂时读不到产品库，稍后再看")} />}
      {rhStatus === "empty" && <Empty text={t("还没导入产品，导入后这里会自动对一遍")} />}
      {(rhStatus === "ok" || rhStatus === "pending" || rhStatus === "dirty") && (<>
        {(rh?.mismatch || []).length > 0 && (
          <div style={{ marginBottom: 10 }}>
            <div style={{ fontSize: 13.5, color: RED, fontWeight: 700, margin: "6px 0" }}>
              <Tag c={RED}>{t("未生效")}</Tag>{t("这些品类的保护没生效")}
            </div>
            <div style={{ fontSize: 13, color: INK2, lineHeight: 1.6, marginBottom: 8 }}>
              {t("库里的类目名和红线里的写法只差空格或符号，系统按原样比对 → 认不出来。请把产品资料里的类目名改干净（去掉多余空格），或联系我们协助清理。")}
            </div>
            {(rh?.mismatch || []).map((m: any) => (
              <Row key={`m-${m.name}`} left={`「${td(m.name)}」`} right={`${m.products} ${t("个产品")}`}
                rcolor={GOLD} sub={`${t("红线里写的是")}「${td(m.expected)}」·${t("多了空格/符号")}`} />
            ))}
          </div>
        )}
        {rh?.truncated && (
          <div style={{ fontSize: 13, color: INK2, margin: "6px 0 8px", lineHeight: 1.6 }}>
            <Tag c={AMBER}>{t("请留意")}</Tag>{t("品类太多，这里只对了产品数最多的前几百个，其余没参与核对。")}
          </div>
        )}
        {rh?.blank_category > 0 && (
          <div style={{ fontSize: 13, color: INK3, margin: "6px 0 8px", lineHeight: 1.6 }}>
            {t("另有")} {rh.blank_category} {t("个产品没填类目，按品类的保护对它们不生效。")}
          </div>
        )}
        {(rh?.protected || []).map((p: any) => (
          <Row key={`p-${p.name}`} left={td(p.name)} right={`${p.products} ${t("个产品")}`} rcolor={GREEN} sub={t("已在红线内 · 任何场合 0 价")} />
        ))}
        {!(rh?.unprotected || []).length && <Empty text={t("库里的品类都在红线内")} />}
        {(rh?.unprotected || []).map((u: any) => (
          <div key={`u-${u.name}`} style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <div style={{ flex: 1, minWidth: 0 }}>
              <Row left={td(u.name)} right={`${u.products} ${t("个产品")}`}
                rcolor={u.acked ? INK3 : GOLD} sub={u.acked ? t("已确认无需保护") : t("不在红线内 · 价格会正常显示")} />
            </div>
            <span onClick={() => add(u.name)} title={t("加入红线")}
              style={{ flex: "0 0 auto", cursor: "pointer", color: GOLD, fontSize: 13, fontWeight: 700 }}>＋{t("加入红线")}</span>
            <span onClick={() => ackCat(u.name, !u.acked)} title={u.acked ? t("撤销确认") : t("确认无需保护")}
              style={{ flex: "0 0 auto", cursor: "pointer", color: INK3, fontSize: 13 }}>{u.acked ? t("撤销") : t("无需保护")}</span>
          </div>
        ))}
      </>)}
    </KbCard>
    <RedlineMaterialsBlock card />
    </div>
    </div>
    <div style={{ fontSize: 12.5, color: INK3, marginTop: 14, lineHeight: 1.6 }}>
      {t("价格红线：任何角色（含老板）受管制/敏感品类均 0 价 · 大额仍需审批 · 身份证仅打码存储。")}
    </div>
    </>
  );
}
// ── 知识库页签版 结束 ──

// ── 2.0 补接批（后端早有字段/端点、界面从没显示）────────────────────────
// 只加显示与已有端点调用，零改既有逻辑；旧后端没这些字段/端点 → 该块不渲染（fail-soft）。
// 块内只用颜色令牌（INK/INK2/INK3/LINE/GREEN/RED/GOLD/AMBER），两壳逐字节一致。
const _daysAgo = (iso: any): number | null => {
  if (!iso) return null;
  const ms = Date.parse(String(iso));
  return isNaN(ms) ? null : Math.max(0, Math.floor((Date.now() - ms) / 86400000));
};
const _agoTxt = (iso: any, never: string): string => {
  const d = _daysAgo(iso);
  return d == null ? never : d === 0 ? t("今天") : `${d} ${t("天前")}`;
};
const _day = (iso: any): string => (iso ? String(iso).slice(0, 10) : "—");

// 员工最后登录（今天 / 3 天前 / 从未；90 天以上标黄）
function LastLoginLine({ at }: any) {
  useLang();
  const d = _daysAgo(at);
  const old = d != null && d >= 90;
  return <div style={{ fontSize: 12.5, color: old ? AMBER : INK3, padding: "3px 0 6px" }}>
    {t("最后登录")} · {_agoTxt(at, t("从未"))}{old ? ` · ${t("很久没来了")}` : ""}</div>;
}

// 花名册（权限判定实际用的那张名单：谁、什么角色、从哪来）
const ROSTER_SRC: any = { dashboard: "后台设置", registered: "注册账号", bitable: "台账", env: "部署配置" };
const DEMO_ROSTER = { rbac_enabled: true, roster: [
  { open_id: "demo-1", name: "老板", role: "boss", source: "registered" },
  { open_id: "demo-2", name: "Ethan Clarke", role: "manager", source: "dashboard" },
] };
function RosterBlock() {
  useLang();
  const { data } = useApiData<any>(api.roster, DEMO_ROSTER);
  if (!data || !("roster" in data)) return null;
  const list: any[] = data.roster || [];
  return (<>
    <Sect note={data.rbac_enabled ? t("权限管控已开 · 按这张名单生效") : t("权限管控未开 · 名单暂不生效")}>{t("花名册")} · {list.length}</Sect>
    {!list.length && <Empty text={t("花名册还是空的——员工注册并审批后自动出现")} />}
    {list.slice(0, 60).map((r: any) => (
      <Row key={r.open_id} left={r.name ? td(r.name) : `…${String(r.open_id || "").slice(-4)}`}
        right={t(RL[r.role] || r.role || "—")} rcolor={INK2} sub={t(ROSTER_SRC[r.source] || r.source || "")} />
    ))}
  </>);
}

// 留痕防篡改体检（审计哈希链：断链=有人改过历史留痕）
function AuditChainCard() {
  useLang();
  const { data: ac } = useApiData<any>(api.auditChain, { ok: true, checked: 200, unchained: 0, broken: [], head_match: true });
  if (!ac || !("ok" in ac)) return null;
  const broken = (ac.broken || []).length;
  const na = ac.error === "multi-tenant" || ac.error === "unavailable";
  const col = na ? INK3 : ac.ok ? GREEN : RED;
  const title = ac.error === "multi-tenant" ? t("共享环境不开放这项体检")
    : ac.error === "unavailable" ? t("暂时无法体检，稍后再看")
    : ac.ok ? t("留痕完整 · 未发现篡改") : t("发现断链 · 历史留痕可能被改过");
  return (
    <div style={{ padding: "8px 0 10px", margin: "2px 0 8px", borderBottom: `1px solid ${LINE}` }}>
      <div style={{ fontSize: 13.5, fontWeight: 600, color: INK }}>
        {na ? <Tag>{t("暂不可用")}</Tag> : ac.ok ? <Tag c={GREEN}>{t("完整")}</Tag> : <Tag c={RED}>{t("异常")}</Tag>}{t("留痕防篡改体检")} · <span style={{ color: col }}>{title}</span></div>
      {!na && (
        <div style={{ fontSize: 12.5, color: INK3, marginTop: 4, lineHeight: 1.6 }}>
          {t("已核最近")} {ac.checked ?? 0} {t("条留痕")}
          {broken ? ` · ${t("断链")} ${broken} ${t("处")}` : ""}
          {ac.head_match === false ? ` · ${t("最新几条对不上（可能被删）")}` : ""}
          {ac.unchained ? ` · ${ac.unchained} ${t("条早于防篡改上线、不在链上")}` : ""}
        </div>
      )}
    </div>
  );
}

// 上线三道闸：不再单列——与就绪检查按 id 合并成「上线检查」一份（systemReport.launchRows），原 LaunchGatesBlock /
// DEMO_GATES / _fixPage 由 LaunchList / DEMO_LAUNCH_GATES / SYS_FIX 取代（同一事实只出现一次）。

// 记忆摘要（旧对话归纳成的要点·点开看全文）——作「记忆系统」卡内的一节（不卡中卡）
function MemoryDigestsBlock() {
  useLang();
  const [open, setOpen] = useState<number | null>(null);
  const { data: md } = useApiData<any>(api.memoryDigests, { digests: [] });
  if (!md || !("digests" in md)) return null;
  const list: any[] = md.digests || [];
  return (<>
    <div id="qk-mem-digests" style={{ scrollMarginTop: 12 }} />
    <QsSec right={t("仅老板可见")}>{`${t("记忆摘要")} · ${list.length}`}</QsSec>
    {!list.length && <div className="qs-note" style={{ paddingTop: 2 }}>{t("暂无摘要。在历史会话中点「整理记忆」即可生成。")}</div>}
    {list.map((d: any, i: number) => (
      <QsRow key={d.id} i={i} first={i === 0} onClick={() => setOpen(open === d.id ? null : d.id)}
        title={`${_day(d.covered_from)} ~ ${_day(d.covered_to)}`} desc={`${t("生成于")} ${_day(d.created_at)}`}
        right={<span>{d.conv_count ?? 0} {t("段对话")}</span>}>
        <div className={`qs-fold${open === d.id ? " open" : ""}`}><div>
          <div style={{ fontSize: 13, color: "var(--qs-ink2)", lineHeight: 1.7, whiteSpace: "pre-wrap", padding: "8px 0 2px" }}>{d.summary || "—"}</div>
        </div></div>
      </QsRow>
    ))}
  </>);
}

// 版本与密钥（AI 能力版本+签发日期 / 各把密钥用了多少天·只有天数没有值）
// 客户可见面不出厂商名：三把已知密钥按用途显示（判断服务密钥=智能判断引擎的那把）
const SECRET_SHOW: Record<string, string> = {
  ANTHROPIC_API_KEY_SET_AT: "模型密钥", TYPESAFE_API_KEY_SET_AT: "判断服务密钥", CF_ACCESS_ISSUE_SET_AT: "边缘访问凭证",
  ANTHROPIC_API_KEY: "模型密钥", TYPESAFE_API_KEY: "判断服务密钥", CF_ACCESS_ISSUE: "边缘访问凭证" };   // 后端键已去 _SET_AT 后缀
function ConfigAgesBlock() {
  useLang();
  const { data: dc } = useApiData<any>(api.debugConfig, { prompt_version: { version: "", source: "unknown" }, secret_ages: {} });
  if (!dc || !("prompt_version" in dc || "secret_ages" in dc)) return null;
  const pv = dc.prompt_version || {};
  const known = !!pv.version && pv.source !== "unknown";
  const secrets = Object.entries((dc.secret_ages || {}) as Record<string, any>).filter(([, s]: [string, any]) => s?.age_days != null);
  return (
    <QsCard title={t(secrets.length ? "版本与密钥" : "版本")}>
      <QsRow i={0} first lead={<span className="qs-glyph"><QsIcon name="sparkle" /></span>} title={t("能力版本")}
        desc={known ? `${t("签发于")} ${_day(pv.signed_at)}${pv.age_days != null ? ` · ${pv.age_days} ${t("天前")}` : ""}` : t("随系统自动更新")}
        right={known ? <span style={{ fontFamily: MONO, color: "var(--qs-ink)" }}>{pv.version}</span> : undefined} />
      {/* 密钥年龄只在真有记录时显示（中央厂商机才有）；客户机三把钥匙恒无记录→整节不出现，名称也绝不露厂商名 */}
      {!!secrets.length && <QsSec>{t("密钥轮换")}</QsSec>}
      {secrets.map(([k, s]: [string, any], i: number) => (
        <QsRow key={k} i={i + 1} first={i === 0} lead={<span className="qs-glyph"><QsIcon name="key" /></span>} title={t(SECRET_SHOW[k] || "其它密钥")}
          right={<span style={{ color: s?.overdue ? "var(--qs-warn)" : "var(--qs-ink3)" }}>{`${tn(s.age_days, "天")}${s?.overdue ? ` · ${t("建议更换")}` : ""}`}</span>} />
      ))}
      <div style={{ height: 6 }} />
    </QsCard>
  );
}

// 知识库资料「最近被查到 / 查到次数」；一年没人查标「可能过时」
function KbHitTag({ d }: any) {
  useLang();
  if (!d || d.hit_count == null) return null;
  const n = Number(d.hit_count) || 0;
  const idle = _daysAgo(d.last_hit_at || d.created_at);
  const stale = idle != null && idle >= 365;
  return <div style={{ fontSize: 12.5, color: stale ? AMBER : INK3, marginTop: 2 }}>
    {n ? `${t("最近被查到")} ${_agoTxt(d.last_hit_at, t("从未"))} · ${t("查到")} ${tn(n, "次")}` : t("还没被查到过")}
    {stale ? ` · ${t("可能过时")}` : ""}</div>;
}

// 整理向导历史（以前用建库向导整理过的批次·点开看分类明细）
const WIZ_ST: any = { draft: "待确认", done: "已入库" };
function WizardHistoryBlock({ card }: any = {}) {
  useLang();
  const [open, setOpen] = useState(false);
  const [jobs, setJobs] = useState<any[] | null>(null);
  const [cur, setCur] = useState<number | null>(null);
  const [det, setDet] = useState<Record<number, any>>({});
  const pull = async () => { try { const r: any = await api.kbWizardJobs(); setJobs(r?.jobs || []); } catch { setJobs([]); } };
  const openJob = async (id: number) => {
    setCur(cur === id ? null : id);
    if (cur === id || det[id]) return;
    try { const r: any = await api.kbWizardJob(id); setDet((m) => ({ ...m, [id]: r || {} })); }
    catch { setDet((m) => ({ ...m, [id]: { err: true } })); }
  };
  if (DEMO_MODE()) return null;
  const toggle = () => { setOpen(!open); if (!open && jobs === null) pull(); };
  // 知识库页签版：card=折叠卡（卡头右侧「展开/收起」·内容与原来同一份）
  const body = (<>
      {open && jobs === null && <Empty text={t("加载中…")} />}
      {open && jobs && !jobs.length && <Empty text={t("还没有用过建库向导")} />}
      {open && (jobs || []).map((j: any) => {
        const d = det[j.id];
        return (
          <div key={j.id}>
            <div onClick={() => openJob(j.id)} style={{ cursor: "pointer" }}>
              <Row left={`${cur === j.id ? "▾" : "▸"} #${j.id} · ${_day(j.created_at)}`} right={t(WIZ_ST[j.status] || j.status || "—")}
                rcolor={j.status === "done" ? GREEN : INK3} sub={`${j.doc_count ?? 0} ${t("份资料")} · ${t("入库")} ${tn(j.ingested_count ?? 0, "份")}`} />
            </div>
            {cur === j.id && (
              <div style={{ padding: "4px 0 10px 12px" }}>
                {!d && <div style={{ fontSize: 12, color: INK3 }}>{t("加载中…")}</div>}
                {d?.err && <div style={{ fontSize: 12, color: RED }}>{t("加载失败，收起后再点一次重试")}</div>}
                {d && !d.err && !(d.preview || []).length && <div style={{ fontSize: 12, color: INK3 }}>{t("这一批没有可显示的分类明细")}</div>}
                {(d?.preview || []).map((it: any, i: number) => (
                  <Row key={i} left={`${td(it.name || "")} → ${td(it.scope || "")}${it.faq_count ? ` · FAQ×${it.faq_count}` : ""}`}
                    right={it.will_ingest === false ? t("不入库·仅建议") : t("✓ 入库")} rcolor={it.will_ingest === false ? INK3 : GREEN}
                    sub={it.summary ? td(it.summary) : undefined} />
                ))}
                {d?.done_at && <div style={{ fontSize: 12.5, color: INK3, marginTop: 4 }}>{t("入库完成于")} {_day(d.done_at)}</div>}
              </div>
            )}
          </div>
        );
      })}
  </>);
  if (card) return (
    <KbCard title={t("整理向导历史")} sub={t("以前用建库向导粘贴整理过的资料")}
      action={<KbLink onClick={toggle}>{open ? t("收起") : t("展开")}</KbLink>}>{open ? body : null}</KbCard>
  );
  return (
    <div style={{ marginTop: 16 }}>
      <span onClick={toggle} style={{ cursor: "pointer", fontSize: 12.5, color: INK2 }}>
        {open ? t("收起整理向导历史 ▲") : t("整理向导历史（以前粘贴整理过的资料）▼")}</span>
      {body}
    </div>
  );
}

// 自加红线的添加/复核日期 + 「复核」（只盖复核时间戳，名单一个字不动）
function RedlineReviewList({ meta, extra }: any) {
  useLang();
  const [rv, setRv] = useState<Record<string, string>>({});
  const rows: any[] = (Array.isArray(meta) ? meta : []).filter((m: any) => (extra || []).includes(m.term));
  if (!rows.length) return null;
  const review = async (term: string) => {
    if (!hasBackend()) return toast(t("演示模式 · 连接后端后可用"));
    if (!(await uiConfirm(`${t("确认红线「")}${term}${t("」仍然准确？只记一笔复核时间，名单不变。")}`))) return;
    try {
      const r: any = await api.redlineReview(term);
      setRv((s) => ({ ...s, [term]: r?.reviewed_at || new Date().toISOString() }));
      toast(t("已记为今天复核"));
    } catch (e: any) { toast(td(e?.detail || t("操作失败，请重试"))); }
  };
  return (
    <div style={{ marginBottom: 10 }}>
      <div style={{ fontSize: 12.5, color: INK2, margin: "2px 0 4px" }}>{t("自加红线 · 添加与复核日期（超 180 天没复核会标黄）")}</div>
      {rows.map((m: any) => {
        const rAt = rv[m.term] || m.reviewed_at;
        const d = _daysAgo(rAt || m.added_at);
        const due = d != null && d > 180;
        return (
          <div key={m.term} style={{ display: "flex", alignItems: "center", gap: 10, padding: "5px 0", borderBottom: `1px dashed ${LINE}`, fontSize: 12.5 }}>
            <span style={{ flex: 1, minWidth: 0, color: INK }}>{t(m.term)}</span>
            <span style={{ color: due ? AMBER : INK3, flex: "0 0 auto" }}>
              {t("添加")} {_day(m.added_at)} · {t("复核")} {rAt ? _day(rAt) : t("从未")}{due ? ` · ${t("该复核了")}` : ""}</span>
            <span onClick={() => review(m.term)} style={{ cursor: "pointer", color: GOLD, fontWeight: 700, flex: "0 0 auto" }}>{t("复核")}</span>
          </div>
        );
      })}
    </div>
  );
}

// 留存的红线材料（「重新扫一遍」会反复扫这些·可单删；删材料不动已加的红线）
function RedlineMaterialsBlock({ card }: any = {}) {
  useLang();
  const { data } = useApiData<any>(api.redlineMaterials, { items: [] });
  const [gone, setGone] = useState<string[]>([]);
  if (!data || !("items" in data)) return null;
  const items: any[] = (data.items || []).filter((x: any) => !gone.includes(x.name));
  const drop = async (name: string) => {
    if (!hasBackend()) return toast(t("演示模式 · 连接后端后可用"));
    if (!(await uiConfirm(`${t("删除留存材料「")}${name}${t("」？之后「重新扫一遍」不再扫它，已加的红线不受影响。")}`))) return;
    setGone((g) => [...g, name]);
    try {
      const r: any = await api.redlineMaterialDrop(name);
      if (r?.ok === false) throw new Error("drop");
      toast(t("已删除"));
    } catch { setGone((g) => g.filter((x) => x !== name)); toast(t("删除失败，请重试")); }
  };
  const list = (<>
    {!items.length && <Empty text={t("暂无留存材料——用「传清单识别」后会留在这里")} />}
    {items.map((m: any) => (
      <div key={m.name} style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <div style={{ flex: 1, minWidth: 0 }}><Row left={td(m.name)} right={`${m.chars ?? 0} ${t("字")}`} rcolor={INK3} /></div>
        <span onClick={() => drop(m.name)} title={t("删除")} style={{ flex: "0 0 auto", cursor: "pointer", color: INK3, fontSize: 12.5 }}>{t("删除")}</span>
      </div>
    ))}
  </>);
  // 知识库页签版：card=独立一张卡（内容同一份）
  if (card) return <KbCard title={t("留存的红线材料")} count={items.length} sub={t("「重新扫一遍」会反复扫这些")}>{list}</KbCard>;
  return (<>
    <Sect note={t("「重新扫一遍」会反复扫这些")}>{t("留存的红线材料")} · {items.length}</Sect>
    {list}
  </>);
}

// 流程进度（进行中的流程·几天没动标黄；旧后端无 idle_days → 不写停滞）
function FlowIdleBlock() {
  useLang();
  const { data } = useApiData<any>(api.flows, { flows: DEMO_FLOWS });
  const run: any[] = (data?.flows || []).filter((f: any) => f.status === "running");
  if (!run.length) return null;
  return (<>
    <Sect note={t("几天没动的会标出来")}>{t("流程进度")}</Sect>
    {run.slice(0, 8).map((f: any, i: number) => (
      <Row key={i} left={`${td(f.subject)} · ${t(f.flow || "")}`} right={`${f.progress || ""} · ${td(f.current_step || "")}`}
        rcolor={f.idle_days ? AMBER : GREEN}
        sub={!("idle_days" in f) ? undefined : f.idle_days ? `${t("已停滞")} ${tn(f.idle_days, "天")}` : t("今天有进展")} />
    ))}
  </>);
}
// ── 2.0 补接批 结束 ──

// ── 运维自助：用量保护一键解除 + 一键诊断包 ─────────────
// 两壳逐字节一致（只用颜色令牌）；旧后端没这些端点 → 用量卡不渲染、诊断包按钮诚实报错（fail-soft）。
function UsageBrakeCard() {
  useLang();
  const { data: ub, reload } = useApiData<any>(api.usageBrake, { active: false });
  const busy = useRef(false);
  if (!ub || !ub.active) return null;
  const release = async () => {
    if (busy.current) return;
    if (!(await uiConfirm(t("确认解除用量保护？只在确认是正常业务高峰时解除；如果不是本企业的正常操作，请先检查账号安全。")))) return;
    busy.current = true;
    try { await api.usageBrakeRelease(); toast(t("已解除，AI 同事恢复正常速度")); reload?.(); }
    catch (e: any) { toast(td(String(e?.detail || "")) || t("解除失败，请稍后再试")); }
    finally { busy.current = false; }
  };
  return (
    <QsCard title={t("用量保护")} sub={t("约 1 小时后自动恢复")}>
      <div className="qs-row-why" style={{ padding: "2px 0 8px", color: "var(--qs-ink2)" }}>
        {t("系统发现本企业的 AI 用量在短时间内异常激增，为保护积分已临时放缓 AI 同事的处理速度。")}
      </div>
      <div style={{ margin: "2px 0 12px" }}><QsBtn kind="pri" onClick={release}>{t("确认是正常高峰，一键解除")}</QsBtn></div>
    </QsCard>
  );
}

function DiagBundleCard() {
  useLang();
  const demo = DEMO_MODE();
  const download = async () => {
    if (demo) { toast(t("演示模式下不生成诊断包")); return; }
    try { await api.diagBundleDownload(); } catch { toast(t("生成失败，请稍后再试")); }
  };
  return (
    <QsCard title={t("诊断包")} sub={t("下载下来，自己排查或贴到 Issue 前先看一遍")}>
      <div className="qs-row-desc" style={{ padding: "2px 0 6px", lineHeight: 1.65 }}>
        {t("只包含运行状况：版本、各服务是否在线、出错的类型与次数、磁盘与内存。不含任何业务数据、对话、客户与员工信息、价格、密钥。")}
      </div>
      <div style={{ margin: "8px 0 12px", display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
        <QsBtn icon="download" onClick={download}>{t("下载诊断包")}</QsBtn>
      </div>
    </QsCard>
  );
}
// ── 运维自助 结束 ──

// ── 简历筛选重排──
// 减法五条：顶部一行=岗位下拉+「管理岗位」文字按钮（弹窗里放上下架+新建，页面不再常驻表单）；宽屏两栏=左「候选人排名」
// （评分维度=卡头灰标签·没打上分的单列在下·人话原因+重新打分）/右「上传」（拖放区+粘贴链接+每份进度）。功能一样不少：原
// 调用不变，只增不减。两壳逐字节一致（test_resume_formats 锁）：只用文件头的色令牌，改功能只改 ModuleDetail 再整体拷贝。
const DEMO_CANDS = [
  { id: 1, name: "Ryan Cooper", score: 92, sub: "3 年区域销售 · 大客户资源", src: "pdf",
    dims: [["相关经验", 95], ["客户资源", 96], ["稳定性", 88], ["沟通能力", 90], ["学历背景", 85]],
    good: ["覆盖重点客户 12 家 · 大客户资源丰富", "连续 2 年业绩达标"], risk: ["期望薪资偏高 · 需沟通"],
    resume: "本科市场营销；3 年大客户销售，主攻连锁渠道，覆盖重点客户 12 家，年均回款约 ¥860 万。",
    qs: ["请举例你拿下重点大客户的关键打法？", "遇到回款延迟，你怎么推进？"] },
  { id: 2, name: "Grace Miller", score: 88, sub: "连锁渠道 BD · 业绩达标", src: "web", notes: ["这是动画网页简历，只读取了文字部分"],
    dims: [["相关经验", 90], ["客户资源", 85], ["稳定性", 92], ["沟通能力", 86], ["学历背景", 88]],
    good: ["连锁渠道 BD 经验扎实", "稳定性高"], risk: ["大客户资源较少"],
    resume: "大专市场营销；4 年连锁渠道 BD，对接百强渠道 6 家。",
    qs: ["怎么跟连锁总部谈进场与框架？", "如何维护长期客情？"] },
  { id: 3, name: "Ava Collins", score: 74, sub: "2 年电销 · 沟通表达好", src: "video",
    dims: [["相关经验", 70], ["客户资源", 62], ["稳定性", 80], ["沟通能力", 88], ["学历背景", 76]],
    good: ["视频自我介绍表达清晰"], risk: ["简历未提供业绩数据"], resume: "本科；2 年电话销售。", qs: [] },
  { id: 4, name: "", file: "陈晨-作品集.zip", bad: true, retry: true, src: "web", score: 0, badNote: "AI 暂时不可用，稍后会自动重打" },
  { id: 5, name: "", file: "成绩单.pdf", bad: true, retry: false, src: "pdf", score: 0, badNote: "这不是简历——大学成绩单，请重传标准简历" },
];
const _CAND_JOBS = ["销售 / 业务代表", "客服 / 客户成功", "运营专员", "销售经理", "店长 / 门店负责人", "采购专员", "财务 / 会计", "行政 / 人事", "自定义 JD"];
const _RS_ACCEPT = ".pdf,.doc,.docx,.wps,.rtf,.odt,.pages,.ppt,.pptx,.dps,.key,.odp,.txt,.md,.html,.htm,.zip,image/*,.jpg,.jpeg,.png,.gif,.webp,.bmp,.tif,.tiff,.heic,.heif,.avif,.jxl,.apng,.svg,.dng,.cr2,.cr3,.nef,.arw,.raf,.rw2,.orf,.pef,.srw,audio/*,.mp3,.wav,.m4a,.aac,.ogg,.opus,.flac,.amr,.wma,.silk,.slk,video/*,.mp4,.mov,.m4v,.avi,.mkv,.webm,.wmv,.mts,.m2ts,.3gp";
const _RS_SRC: Record<string, string> = { pdf: "PDF", word: "Word", image: "图片", web: "网页", link: "在线链接", video: "视频",
  audio: "语音", ppt: "PPT", text: "文本", zip: "压缩包", other: "文件" };
const _rsGuess = (fn: string): string => {
  const e = (String(fn || "").toLowerCase().match(/\.[a-z0-9]+$/) || [""])[0];
  if (e === ".pdf") return "pdf";
  if ([".doc", ".docx", ".rtf"].includes(e)) return "word";
  if ([".html", ".htm", ".zip"].includes(e)) return "web";
  if ([".pptx", ".ppt", ".key"].includes(e)) return "ppt";
  if ([".mp4", ".mov", ".webm", ".m4v", ".avi", ".mkv"].includes(e)) return "video";
  if ([".mp3", ".m4a", ".wav", ".aac", ".ogg", ".amr"].includes(e)) return "audio";
  if ([".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".heif", ".bmp"].includes(e)) return "image";
  if ([".txt", ".md"].includes(e)) return "text";
  return "";
};
// 界面绝不露英文异常名（旧数据兜底·后端也已洗过）
const _rsHuman = (s: string): string => (/打分失败\s*[（(]/.test(s || "") ? "AI 暂时不可用，稍后会自动重打"
  : String(s || "").replace(/\s*[（(]\s*[A-Za-z_][\w.]*(Error|Exception|Timeout|BadZipFile)\s*[）)]/g, ""));
// 归一助手（防崩）：LLM 驱动的字段(good/risk/qs/insights)不保证是数组、项也可能是对象。_arr 把任何值裹成数组、_asStr 把
// 项安全转成字符串——杜绝 `.map` on string 崩溃 + `[object Object]`。
const _arr = (x: any): any[] => (Array.isArray(x) ? x : x == null || x === "" ? [] : [x]);
const _asStr = (x: any): string =>
  typeof x === "string" ? x : String(x?.q ?? x?.text ?? x?.insight ?? x?.question ?? x?.point ?? x?.name ?? "");
// 详情副标题原来恒写「建议面试」（38 分也标建议面试）。结论先看后端 recommendation（强烈推荐/推荐→建议面试 · 待定→待定
// · 不匹配→不建议面试），旧数据没有这个字段时按分数分档（≥75 / ≥60）。
const _rsVerdict = (c: any): string => {
  const rec = String(c?.rec || c?.recommendation || "");
  if (rec === "强烈推荐" || rec === "推荐") return "建议面试";
  if (rec === "待定") return "待定";
  if (rec === "不匹配") return "不建议面试";
  const s = Number(c?.score ?? 0);
  return s >= 75 ? "建议面试" : s >= 60 ? "待定" : "不建议面试";
};
function _normCand(c: any) {
  const dimsRaw = c.dimensions ?? c.dims ?? c.scores ?? [];
  let dims: [string, number][] = [];
  if (Array.isArray(dimsRaw)) dims = dimsRaw.map((d: any) => Array.isArray(d) ? [String(d[0]), Number(d[1])] : [String(d.label || d.name || d.dimension || ""), Number(d.score ?? d.value ?? 0)]);
  else if (dimsRaw && typeof dimsRaw === "object") dims = Object.entries(dimsRaw).map(([k, v]) => [k, Number(v)]);
  return {
    id: c.id ?? c.candidate_id, name: c.name || c.candidate_name || "候选人",
    bad: c.status === "error" || (String(c.name || "").includes("未填姓名") && !Number(c.total_score ?? c.score ?? 0)),
    badNote: _rsHuman(c.error_note || ""), file: c.file_name || "",
    retry: !!c.retryable, src: c.source_type || _rsGuess(c.file_name || ""),
    notes: _arr(c.read_notes).map(_asStr).filter(Boolean),
    decision: c.decision || "",
    rec: String(c.recommendation || c.rec || ""),   // 后端四档结论（强烈推荐/推荐/待定/不匹配）——详情副标题按它分档
    score: c.total_score ?? c.score ?? 0, sub: c.headline || c.summary || c.sub || c.reason || "",
    dims,
    good: _arr(c.highlights ?? c.good).map(_asStr).filter(Boolean),
    risk: _arr(c.risks ?? c.risk).map(_asStr).filter(Boolean),
    resume: c.resume_text || c.resume || c.summary || "", contact: c.contact || "",
    qs: _arr(c.interview_questions ?? c.qs).map(_asStr).filter(Boolean),
  };
}
// 小件（模块级=身份稳定，不随父组件重挂）
function RsSrc({ src }: any) {
  if (!src || !_RS_SRC[src]) return null;
  return <span style={{ fontSize: 12, color: INK2, background: "rgba(127,127,127,.1)", borderRadius: 5, padding: "1px 7px", whiteSpace: "nowrap", flex: "0 0 auto" }}>{t(_RS_SRC[src])}</span>;
}
function RsSpin() {   // 浅色外壳里由 pixel.css 换成 3×3 像素绕圈（qk-spin-px）
  return <span className="qk-spin-px" style={{ width: 13, height: 13, borderRadius: "50%", border: `2px solid ${LINE}`, borderTopColor: GOLD, display: "inline-block",
    boxSizing: "border-box", animation: "qkRsSpin .8s linear infinite", flex: "0 0 auto" }} />;
}
type RsQ = { k: string; name: string; st: "wait" | "ok" | "bad"; note: string };
const _rsInput: any = { boxSizing: "border-box", padding: "8px 12px", borderRadius: 10, border: `1px solid ${LINE}`, background: "#fff",
  color: INK, fontSize: 13.5, fontFamily: SANS, outline: "none" };
function ResumeDetail() {
  useLang();
  const demo = DEMO_MODE();
  const { data: jobsData } = useApiData<any>(api.hrJobs, { jobs: null });
  // 后端 /api/hr/jobs 返回 {key,title,summary,dimensions}（无 label/name）——必须把 key/label 强转字符串，否则 label 落成
  // 整个对象、`{t(对象)}` 让 React「不能渲染对象」直接全屏崩溃（简历黑屏根因）。岗位管理(KB2.0):本会话内的新建/下架即时生
  // 效(后端已持久·重进页面从 /api/hr/jobs 取合并结果)
  const [customJobs, setCustomJobs] = useState<{ key: string; label: string; custom: boolean; dims?: string[] }[]>([]);
  const [hiddenJobs, setHiddenJobs] = useState<string[]>([]);
  const [jobMgr, setJobMgr] = useState(false);
  const [njTitle, setNjTitle] = useState(""); const [njReq, setNjReq] = useState(""); const [njDims, setNjDims] = useState("");
  const _baseJobs: { key: string; label: string; dims?: string[] }[] = jobsData?.jobs?.length
    ? jobsData.jobs.map((j: any) => (typeof j === "string"
        ? { key: j, label: j }
        : { key: String(j.key || j.job_key || j.title || ""), label: String(j.title || j.label || j.name || j.key || ""), custom: !!j.custom,
            dims: _arr(j.dimensions).map((d: any) => (Array.isArray(d) ? String(d[0]) : _asStr(d))).filter(Boolean) }))
    : _CAND_JOBS.map((j) => ({ key: j, label: j }));
  const jobList: { key: string; label: string; dims?: string[] }[] = [
    ..._baseJobs.filter((j) => !hiddenJobs.includes(j.key) && !customJobs.some((c) => c.key === j.key)),
    ...customJobs,
  ];
  const [cands, setCands] = useState<any[]>([]);
  const [batchId, setBatchId] = useState<number | null>(null);
  const [batchJob, setBatchJob] = useState("");
  const [sel, setSel] = useState<any>(null);
  const [iv, setIv] = useState(false);
  const [up, setUp] = useState("");
  const [rsScans, setRsScans] = useState<any[]>([]);   // 这一批简历的查毒结果
  const [job, setJob] = useState(jobList[0]?.key || "销售 / 业务代表");
  const [jd, setJd] = useState("");
  const [picked, setPicked] = useState<number[]>([]);
  const [cmp, setCmp] = useState(false);
  const [cmpOut, setCmpOut] = useState<any>(null);
  const [urlIn, setUrlIn] = useState("");
  const [drag, setDrag] = useState(false);
  // 每份进度：读取打分中 → 已打分 xx 分 / 没打上分（人话原因）/ 没处理（被挡下的原因）
  const [queue, setQueue] = useState<RsQ[]>([]);
  const [retrying, setRetrying] = useState<number[]>([]);
  const fileRef = useRef<HTMLInputElement>(null);
  const jobKey = job === "自定义 JD" ? "custom" : job;
  const curDims: string[] = (jobList.find((j) => j.key === job)?.dims || []).length
    ? (jobList.find((j) => j.key === job)?.dims as string[]) : ["相关经验", "学历背景", "客户资源", "稳定性", "沟通能力"];
  // 面试/淘汰由人点;再点一次=撤销(pending)
  const [decided, setDecided] = useState<Record<number, string>>({});
  const doDecide = async (id: number, decision: string) => {
    const prev = decided[id] || "";
    setDecided((d) => ({ ...d, [id]: decision === "pending" ? "" : decision }));
    if (!hasBackend()) return;
    try { await api.hrDecide(id, decision); }
    catch { setDecided((d) => ({ ...d, [id]: prev })); toast(t("操作失败，请重试")); }
  };
  const applyBatch = (d: any) => {
    const cs = (d?.candidates || []).map(_normCand);
    setCands(cs);
    if (d?.batch_id != null) setBatchId(Number(d.batch_id));
    if (d?.job_key) setBatchJob(String(d.job_key));
    // 结果回读（刷新不丢）
    setDecided((old) => { const n = { ...old }; cs.forEach((c: any) => { if (c.decision && !(c.id in n)) n[c.id] = c.decision; }); return n; });
    return cs;
  };
  useEffect(() => {
    if (demo || !hasBackend() || !isLoggedIn()) return;
    (async () => {
      try {
        const b = await api.hrBatches();
        const batches = b?.batches || [];
        if (batches.length) applyBatch(await api.hrBatch(batches[0].id ?? batches[0].batch_id));
      } catch { /* ignore */ }
    })();
  }, []);
  // 「稍后会自动重打」：榜单里有 AI 暂时不可用的 → 每分钟拉一次榜单（后端顺手重打·同批 5 分钟最多一次），最多半小时
  const hasRetry = cands.some((c) => c.bad && c.retry);
  useEffect(() => {
    if (demo || !hasBackend() || !batchId || !hasRetry) return;
    let n = 0;
    const id = window.setInterval(async () => {
      n += 1; if (n > 30) { window.clearInterval(id); return; }
      try { applyBatch(await api.hrBatch(batchId)); } catch { /* ignore */ }
    }, 60000);
    return () => window.clearInterval(id);
  }, [batchId, hasRetry]);
  const list: any[] = demo ? DEMO_CANDS : cands;
  const goodList = list.filter((c) => !c.bad);
  const badList = list.filter((c) => c.bad);
  const toggle = (id: number) => { setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id])); setCmp(false); };
  const pickedC = list.filter((c) => picked.includes(c.id));
  const upBusy = useRef(false);   // 筛选跑着时再选文件=并行两批(费用×2+结果互踩)
  const markQueue = (cs: any[], skipped: any[]) => {
    setQueue((q) => q.map((it): RsQ => {
      if (it.st !== "wait") return it;
      const sk = skipped.find((x: any) => x.name === it.name);
      if (sk) return { ...it, st: "bad", note: `${t("没处理")}：${td(_rsHuman(sk.note))}` };
      const c = cs.find((x: any) => x.file === it.name);
      if (!c) return { ...it, st: "ok", note: t("已完成") };
      return c.bad ? { ...it, st: "bad", note: td(c.badNote || t("没打上分")) } : { ...it, st: "ok", note: `${t("已打分")} · ${c.score} ${t("分")}` };
    }));
  };
  const doUpload = async (files: FileList | File[] | null) => {
    const arr = files ? Array.from(files) : [];
    if (!arr.length) return;
    if (upBusy.current) { setUp(t("上一批还在打分中，请稍候…")); return; }
    upBusy.current = true;
    const stamp = Date.now().toString(36);
    setQueue(arr.slice(0, 50).map((f, i) => ({ k: `${stamp}${i}`, name: f.name, st: "wait" as const, note: t("读取打分中…") })));
    setUp(`${t("已上传")} ${arr.length} ${t("份简历 · AI 打分排序中…")}`);
    if (!hasBackend()) {
      window.setTimeout(() => { upBusy.current = false; setQueue([]); setUp(t("演示模式 · 登录后可真实筛选")); }, 2500);
      return;
    }
    try {
      const r = await api.hrScreen(arr, jobKey, jd);
      setRsScans((r?.scans || []) as any[]);
      const cs = applyBatch(r);
      // 被挡下的必须显示出来——后端如实回了，前端不读等于没回（铁律：一份都不许静默消失）
      const sk = (r?.skipped || []) as any[];
      markQueue(cs, sk);
      setUp(sk.length
        ? `${t("已完成筛选")} · ${tn(cs.length, "份")}；${sk.length} ${t("份没处理")}：`
          + sk.slice(0, 3).map((x: any) => `${x.name}（${_rsHuman(x.note)}）`).join("；")
          + (sk.length > 3 ? `…${t("等")} ${tn(sk.length, "份")}` : "")
        : `${t("已完成筛选")} · ${tn(cs.length, "份")}`);
    } catch (e: any) {
      setQueue((q) => q.map((it): RsQ => (it.st === "wait" ? { ...it, st: "bad", note: t("没处理") } : it)));
      setUp(e?.detail ? td(_rsHuman(String(e.detail))) : t("筛选失败，请重试"));
    }
    finally { upBusy.current = false; }
  };
  // 在线简历链接：与当前榜单同岗位=追加进当前榜单（不冲掉已打的分）；换了岗位=新开一批
  const doUrl = async () => {
    const u = urlIn.trim();
    if (!u) { toast(t("请粘贴简历链接")); return; }
    if (upBusy.current) { setUp(t("上一批还在打分中，请稍候…")); return; }
    upBusy.current = true;
    const k = `u${Date.now().toString(36)}`;
    setQueue((q) => [{ k, name: u.replace(/^https?:\/\//, "").slice(0, 60), st: "wait" as const, note: t("读取打分中…") }, ...q.filter((x) => x.st !== "wait")]);
    if (!hasBackend()) {
      window.setTimeout(() => { upBusy.current = false; setQueue((q) => q.filter((x) => x.k !== k)); setUp(t("演示模式 · 登录后可真实筛选")); }, 2500);
      return;
    }
    try {
      const append = batchId && batchJob === jobKey ? batchId : null;
      const r = await api.hrScreenUrl(u, jobKey, jd, append);
      const cs = applyBatch(r);
      const mine = cs.filter((c: any) => c.src === "link").sort((a: any, b: any) => b.id - a.id)[0];
      setQueue((q) => q.map((it): RsQ => (it.k !== k ? it : !mine ? { ...it, st: "ok", note: t("已完成") }
        : mine.bad ? { ...it, st: "bad", note: td(mine.badNote || t("没打上分")) }
        : { ...it, st: "ok", note: `${t("已打分")} · ${mine.score} ${t("分")}` })));
      setUrlIn("");
    } catch (e: any) {
      setQueue((q) => q.map((it): RsQ => (it.k === k ? { ...it, st: "bad", note: e?.detail ? td(String(e.detail)) : t("链接打不开，请检查地址或导出 PDF 上传") } : it)));
    } finally { upBusy.current = false; }
  };
  const doRescore = async (c: any) => {
    if (demo || !hasBackend()) { toast(t("演示模式 · 连接后端后可用")); return; }
    if (retrying.includes(c.id)) return;
    setRetrying((r) => [...r, c.id]);
    try {
      const r = await api.hrRescore(c.id);
      if (batchId) applyBatch(await api.hrBatch(batchId));
      toast(r?.ok ? t("已重新打分") : r?.retryable ? t("AI 还没恢复，稍后会自动重打") : td(_rsHuman(r?.error_note || t("没打上分"))));
    } catch (e: any) { toast(e?.detail ? td(String(e.detail)) : t("重打失败，请稍后再试")); }
    finally { setRetrying((r) => r.filter((x) => x !== c.id)); }
  };
  const openCand = async (c: any) => {
    setSel(c); setIv(false);
    if (demo || !hasBackend() || (c.dims && c.dims.length)) return;
    try {
      const full = await api.hrCandidate(c.id);
      setSel((cur: any) => (cur?.id === c.id ? _normCand({ ...c, ...full }) : cur));  // 防竞态:仍选中才回填
    } catch { /* ignore */ }
  };
  const genInterview = async () => {
    setIv(true);
    if (demo || !hasBackend() || (sel.qs && sel.qs.length)) return;
    const id = sel.id;
    try {
      const r = await api.hrInterview(id);
      if (r?.error) { setSel((cur: any) => (cur?.id === id ? { ...cur, qs: [td(_rsHuman(String(r.error)))] } : cur)); return; }
      const qs = _arr(r?.questions ?? r?.interview_questions).map(_asStr).filter(Boolean);
      setSel((cur: any) => (cur?.id === id ? { ...cur, qs } : cur));
    } catch { setSel((cur: any) => (cur?.id === id ? { ...cur, qs: [t("生成失败，请再点一次「生成面试题」")] } : cur)); }
  };
  const doCompare = async () => {
    if (demo || !hasBackend()) { setCmp(true); return; }
    try { const r = await api.hrCompare(picked); setCmpOut(r); setCmp(true); } catch { toast(t("对比失败，请重试")); }
  };
  if (sel) return (
    <>
      <span onClick={() => { setSel(null); setIv(false); }} style={{ fontSize: 13.5, color: INK2, cursor: "pointer", display: "inline-block", marginBottom: 4 }}>← {t("返回榜单")}</span>
      <Sect note={`${sel.score} ${t("分")} · ${t(_rsVerdict(sel))}`}>{td(sel.name)} · {t("候选详情")}</Sect>
      <div style={{ fontSize: 13, color: INK3, marginBottom: 8, display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
        <RsSrc src={sel.src} />{td(sel.sub)}
      </div>
      {(sel.notes || []).map((n: string) => <div key={n} style={{ fontSize: 13, color: AMBER, marginBottom: 6 }}>{td(n)}</div>)}
      {(sel.dims || []).map(([label, v]: [string, number]) => (
        <div key={label} style={{ marginBottom: 9 }}>
          <div style={{ display: "flex", justifyContent: "space-between", fontSize: 13.5, color: INK, marginBottom: 4 }}><span>{td(label)}</span><span style={{ color: GOLD, fontWeight: 600 }}>{v}</span></div>
          <div className="qk-pxbar" style={{ height: 6, borderRadius: 999, background: LINE, overflow: "hidden" }}>{/* 浅色外壳=像素条（老版无 .qk-calm 原样） */}
            <div style={{ height: "100%", width: `${v}%`, ["--pw" as any]: `${v}%`, background: GOLD, borderRadius: 999 }} />
          </div>
        </div>
      ))}
      {!!(sel.good || []).length && <Sect>{t("亮点")}</Sect>}
      {(sel.good || []).map((g: string) => <Row key={g} left={td(g)} />)}
      {!!(sel.risk || []).length && <Sect>{t("风险")}</Sect>}
      {(sel.risk || []).map((r: string) => <Row key={r} left={td(r)} rcolor={RED} />)}
      <Sect>{t("简历摘要")}</Sect>
      <div style={{ fontSize: 14, color: INK, lineHeight: 1.7, padding: "2px 0" }}>{demo ? curText(td(sel.resume || t("（无摘要）"))) : td(sel.resume || t("（无摘要）"))}</div>
      <Sect>{t("联系方式")}</Sect>
      <Row left={sel.contact ? td(sel.contact) : t("邮箱/电话已打码（授权 HR 可见完整）")} />
      <div style={{ marginTop: 14 }}><Btn onClick={genInterview}>{t("生成面试题")}</Btn></div>
      {iv && (
        <>
          <Sect note={t("AI 按候选人定制")}>{t("面试题")}</Sect>
          {(sel.qs || []).length ? (sel.qs || []).map((q: string, i: number) => <Row key={i} left={`${i + 1}. ${td(q)}`} />) : <Empty text={t("生成中…")} />}
        </>
      )}
      <AiNote color={INK3} style={{ textAlign: "left", marginTop: 16 }} />
    </>
  );
  const rankLeft = (
    <>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", gap: 12, flexWrap: "wrap", margin: "22px 0 8px" }}>
        <span style={{ fontSize: 14, color: INK, fontWeight: 600 }}>{t("候选人排名")}
          <span style={{ fontSize: 12.5, color: INK3, fontWeight: 400, marginLeft: 10 }}>{t("勾选两人以上可对比 · 点名字看详情")}</span></span>
        <span style={{ display: "inline-flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
          <span style={{ fontSize: 12.5, color: INK3 }}>{t("评分维度")}</span>
          {curDims.map((d) => <span key={d} style={{ fontSize: 12, color: INK2, background: "rgba(127,127,127,.1)", borderRadius: 5, padding: "1px 7px" }}>{td(d)}</span>)}
        </span>
      </div>
      {!goodList.length && !badList.length && <Empty text={t("上传简历后，AI 自动打分排序")} />}
      {goodList.map((c) => {
        const dz = decided[c.id] || "";
        return (
          <div key={c.id} style={{ display: "flex", alignItems: "center", gap: 12, padding: "12px 0", borderBottom: `1px solid ${LINE}` }}>
            <input type="checkbox" checked={picked.includes(c.id)} onChange={() => toggle(c.id)} style={{ flex: "0 0 auto", width: 16, height: 16, accentColor: GOLD, cursor: "pointer" }} />
            <div onClick={() => openCand(c)} style={{ flex: 1, minWidth: 0, cursor: "pointer" }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
                <span style={{ fontSize: 14.5, fontWeight: 600, color: INK, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{td(c.name)}</span>
                <RsSrc src={c.src} />
                {dz === "interview" && <span style={{ fontSize: 12.5, color: GOLD, fontWeight: 600, whiteSpace: "nowrap" }}>{t("已定面试")}</span>}
                {dz === "reject" && <span style={{ fontSize: 12.5, color: RED, fontWeight: 600, whiteSpace: "nowrap" }}>{t("已淘汰")}</span>}
              </div>
              {(c.sub || (c.notes || []).length) ? <div style={{ fontSize: 13, color: INK3, marginTop: 3, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {td(c.sub)}{(c.notes || []).length ? <span>{c.sub ? " · " : ""}{td(c.notes[0])}</span> : null}
              </div> : null}
            </div>
            <div style={{ flex: "0 0 auto", textAlign: "right", minWidth: 58 }}>
              <span style={{ fontFamily: SERIF, fontSize: 24, fontWeight: 600, color: INK, fontVariantNumeric: "tabular-nums" }}>{c.score}</span>
              <span style={{ fontSize: 12, color: INK3, marginLeft: 2 }}>{t("分")}</span>
            </div>
            <span onClick={() => doDecide(c.id, dz === "interview" ? "pending" : "interview")}
              style={{ cursor: "pointer", fontSize: 13.5, padding: "4px 4px", whiteSpace: "nowrap", fontWeight: dz === "interview" ? 700 : 500,
                color: dz === "interview" ? GOLD : INK2 }}>{t("面试")}</span>
            <span onClick={() => doDecide(c.id, dz === "reject" ? "pending" : "reject")}
              style={{ cursor: "pointer", fontSize: 13.5, padding: "4px 4px", whiteSpace: "nowrap", fontWeight: dz === "reject" ? 700 : 500,
                color: dz === "reject" ? RED : INK2 }}>{t("淘汰")}</span>
          </div>
        );
      })}
      {picked.length >= 2 && (
        <div style={{ marginTop: 12 }}>
          <Btn onClick={doCompare}>{t("对比打榜（已选")} {picked.length} {t("人）")}</Btn>
        </div>
      )}
      {cmp && pickedC.length >= 2 && (
        <>
          <Sect note={t("AI 横向对比 · 基于已评分")}>{t("对比结论")}</Sect>
          <div style={{ fontSize: 14, color: INK, lineHeight: 1.8, padding: "2px 0", whiteSpace: "pre-wrap" }}>
            {cmpOut?.conclusion || cmpOut?.summary
              ? td(cmpOut.conclusion || cmpOut.summary)
              : <>{t("首选")} <b style={{ color: GOLD }}>{td([...pickedC].sort((a, b) => b.score - a.score)[0].name)}</b>（{[...pickedC].sort((a, b) => b.score - a.score)[0].score} {t("分")}）——{t("综合分最高")}。{t("排序")}：{[...pickedC].sort((a, b) => b.score - a.score).map((c) => td(c.name)).join(" > ")}。</>}
          </div>
        </>
      )}
      {!!goodList.length && <AiNote color={INK3} style={{ textAlign: "left", marginTop: 14 }} />}
      {!!badList.length && (
        <>
          <Sect note={t("原因写在每一份下面")}>{t("没打上分")}（{badList.length}）</Sect>
          {badList.map((c) => (
            <div key={c.id} style={{ display: "flex", alignItems: "center", gap: 12, padding: "10px 0", borderBottom: `1px solid ${LINE}` }}>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
                  <span style={{ fontSize: 14, fontWeight: 600, color: INK, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{td(c.file || c.name)}</span>
                  <RsSrc src={c.src} />
                </div>
                <div style={{ fontSize: 13, color: c.retry ? AMBER : INK3, marginTop: 3 }}>{td(c.badNote || t("文件可能不是简历或无法解析"))}</div>
              </div>
              {c.retry
                ? <Btn ghost icon="refresh" onClick={() => doRescore(c)}>{retrying.includes(c.id) ? t("重打中…") : t("重新打分")}</Btn>
                : <Btn ghost icon="upload" onClick={() => fileRef.current?.click()}>{t("重新上传")}</Btn>}
            </div>
          ))}
        </>
      )}
    </>
  );
  const uploadRight = (
    <>
      <div style={{ fontSize: 14, color: INK, fontWeight: 600, margin: "22px 0 8px" }}>{t("上传简历")}</div>
      {/* 悬停引导+ 拖文件进来：虚线变实线·底色浅紫·图标放大；可键盘聚焦，回车/空格=点击 */}
      <HoverGuide id="resume-drop" kind="resume" acc={GOLD} block title={t("把简历拖进来就打分")}
        desc={t("拖进来或点一下选文件，AI 读完按岗位打分，从高到低排好。一次最多 50 份。")}
        formats={t("PDF · Word · 图片（含 HEIC）· 网页/动画简历 · 视频 · PPT · 文本")}>
      <div onClick={() => fileRef.current?.click()} role="button" tabIndex={0}
        onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fileRef.current?.click(); } }}
        onDragOver={(e) => { e.preventDefault(); if (!drag) setDrag(true); }}
        onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDrag(false); }}
        onDrop={(e) => { e.preventDefault(); setDrag(false); doUpload(e.dataTransfer?.files || null); }}
        style={{ border: `1.5px ${drag ? "solid" : "dashed"} ${drag ? GOLD : "rgba(127,127,127,.35)"}`, borderRadius: 12, padding: "30px 18px", textAlign: "center",
          cursor: "pointer", background: drag ? `${GOLD}12` : "transparent", transition: "border-color .15s, background .15s", outline: "none" }}>
        <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke={drag ? GOLD : INK3} strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"
          style={{ display: "block", margin: "0 auto 10px", transform: drag ? "scale(1.3)" : "none", transition: "transform .18s ease" }}>
          <g className="qk-uparrow"><path d="M12 16V4M7 9l5-5 5 5" /></g><path d="M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3" />
        </svg>
        <div style={{ fontSize: 14.5, color: drag ? GOLD : INK, fontWeight: 600 }}>{drag ? t("松开就开始打分") : t("把简历拖进来，或点击选择")}</div>
        <div style={{ fontSize: 12.5, color: INK3, marginTop: 6, lineHeight: 1.6 }}>{t("支持 PDF、Word/WPS/Pages、PPT/Keynote、图片（含 HEIC 与相机原片）、网页/动画简历（.html 或整个网页 .zip）、视频、录音（含微信语音）、文本 · 一次最多 50 份")}</div>
      </div>
      </HoverGuide>
      <div style={{ display: "flex", gap: 8, marginTop: 12 }}>
        <input value={urlIn} onChange={(e) => setUrlIn(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") doUrl(); }}
          title={t("贴个人网站、作品集或公开文档的网址，点「读取」，AI 打开网页读简历并打分")}
          placeholder={t("粘贴简历链接（个人网站、作品集、公开文档页）")} style={{ ..._rsInput, flex: 1, minWidth: 0 }} />
        <Btn onClick={doUrl}>{t("读取")}</Btn>
      </div>
      {!!queue.length && (
        <div style={{ marginTop: 12 }}>
          {queue.slice(0, 12).map((q) => (
            <div key={q.k} style={{ display: "flex", alignItems: "center", gap: 10, padding: "7px 0", borderBottom: `1px solid ${LINE}`, fontSize: 13 }}>
              {q.st === "wait" ? <RsSpin />
                : <span style={{ width: 13, textAlign: "center", color: q.st === "ok" ? GREEN : RED, fontWeight: 700, flex: "0 0 auto" }}>{q.st === "ok" ? "✓" : "!"}</span>}
              <span style={{ flex: 1, minWidth: 0, color: INK, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{td(q.name)}</span>
              <span style={{ color: q.st === "bad" ? RED : INK3, flex: "0 1 auto", textAlign: "right", maxWidth: "58%" }}>{q.note}</span>
            </div>
          ))}
          {queue.length > 12 && <div style={{ fontSize: 12.5, color: INK3, marginTop: 6 }}>…{t("等")} {tn(queue.length, "份")}</div>}
        </div>
      )}
      {up && <div style={{ fontSize: 13, color: INK3, marginTop: 10, lineHeight: 1.6 }}>{up}</div>}
      {!!rsScans.length && <ScanLine items={rsScans} style={{ marginTop: 6 }} />}
    </>
  );
  return (
    <>
      <style>{"@keyframes qkRsSpin{to{transform:rotate(360deg)}}"}</style>
      <input ref={fileRef} type="file" accept={_RS_ACCEPT} multiple style={{ display: "none" }}
        onChange={(e) => { doUpload(e.target.files); e.target.value = ""; }} />
      {/* 顶部一行：岗位 + 管理岗位（描边次要按钮·弹窗） */}
      <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
        <span style={{ fontSize: 14, color: INK, fontWeight: 600 }}>{t("岗位")}</span>
        <select value={job} onChange={(e) => setJob(e.target.value)} style={{ ..._rsInput, padding: "6px 10px", borderRadius: 8 }}>
          {jobList.map((j) => <option key={j.key} value={j.key}>{t(j.label)}</option>)}
        </select>
        <span style={{ fontSize: 13.5, color: INK3 }}>{job === "自定义 JD" ? t("粘贴 JD，AI 按它打分") : t("AI 按该岗位模板打分排序")}</span>
        <Btn ghost icon="list" onClick={() => setJobMgr(true)}>{t("管理岗位")}</Btn>
      </div>
      {job === "自定义 JD" && <div style={{ marginTop: 8 }}><Area ph={t("粘贴岗位 JD（职责/要求），AI 按它给候选人打分排序")} value={jd} onChange={(e: any) => setJd(e.target.value)} /></div>}
      <TwoCol wide left={rankLeft} right={uploadRight} />
      {/* 岗位管理(KB2.0·岗位不写死):新建自定义岗/下架用不到的默认岗(只影响本企业)——收进弹窗，页面不常驻 */}
      {jobMgr && (
        <div onClick={() => setJobMgr(false)} style={{ position: "fixed", inset: 0, zIndex: 70, display: "flex", alignItems: "center", justifyContent: "center",
          padding: 16, background: "rgba(20,16,40,.28)" }}>
          <div onClick={(e) => e.stopPropagation()} role="dialog" aria-label={t("管理岗位")}
            style={{ background: "#fff", borderRadius: 16, border: `1px solid ${LINE}`, boxShadow: "0 12px 40px rgba(20,16,40,.12)",
              width: "min(640px, 100%)", maxHeight: "86vh", overflowY: "auto", boxSizing: "border-box", padding: "20px 22px", color: INK, fontFamily: SANS }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
              <span style={{ fontSize: 16, fontWeight: 600 }}>{t("管理岗位")}</span>
              <span onClick={() => setJobMgr(false)} style={{ cursor: "pointer", color: INK3, fontSize: 13.5 }}>{t("关闭")}</span>
            </div>
            <div style={{ fontSize: 13.5, color: INK3, marginBottom: 12 }}>{t("公司没有的岗位点「不用」下架（只影响本企业，随时可重建）；常招的岗位建成模板，以后一键选。")}</div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 14 }}>
              {jobList.filter((j) => j.key !== "自定义 JD").map((j) => (
                <span key={j.key} style={{ fontSize: 13, padding: "5px 12px", borderRadius: 8, background: "rgba(127,127,127,.08)", color: INK, display: "inline-flex", alignItems: "center", gap: 7 }}>
                  {t(j.label)}{(j as any).custom ? <em style={{ fontSize: 13, color: GOLD, fontStyle: "normal" }}>{t("自定义")}</em> : null}
                  <span onClick={async () => {
                    if (!hasBackend()) return toast(t("演示模式 · 连接后端后可用"));
                    if (!(await uiConfirm(`${t("下架岗位「")}${t(j.label)}${t("」？只影响本企业，重建即恢复。")}`))) return;
                    try { await api.hrJobRemove(j.key); setHiddenJobs((h) => [...h, j.key]); toast(t("已下架")); }
                    catch { toast(t("操作失败，请重试")); }
                  }} style={{ cursor: "pointer", color: INK3, fontSize: 13 }}>{t("不用")}</span>
                </span>
              ))}
            </div>
            <div style={{ ...SEP, fontSize: 14, color: INK, marginBottom: 8, fontWeight: 600 }}>＋ {t("新建岗位")}</div>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <input value={njTitle} onChange={(e) => setNjTitle(e.target.value)} placeholder={t("岗位名称（如：仓储主管）")}
                style={{ ..._rsInput, flex: "1 1 160px" }} />
              <input value={njDims} onChange={(e) => setNjDims(e.target.value)} placeholder={t("评分维度:权重（如 相关经验:40,证件资质:30,稳定性:30）")}
                style={{ ..._rsInput, flex: "2 1 240px" }} />
            </div>
            <div style={{ marginTop: 8 }}><Area ph={t("岗位要求（一行一条，如：3 年以上仓储经验）")} value={njReq} onChange={(e: any) => setNjReq(e.target.value)} /></div>
            <div style={{ marginTop: 12, display: "flex", justifyContent: "flex-end" }}><Btn onClick={async () => {
              if (!njTitle.trim()) return toast(t("请填岗位名称"));
              if (!hasBackend()) return toast(t("演示模式 · 连接后端后可用"));
              const dims = njDims.split(/[,，]/).map((s) => s.split(/[:：]/)).filter((p) => p[0]?.trim())
                .map((p) => [p[0].trim(), Number(p[1]) || 0]);
              const key = `c_${Date.now().toString(36)}`;
              try {
                await api.hrJobUpsert(key, { title: njTitle.trim(), summary: njReq.split("\n")[0] || "",
                  must_have: njReq.split("\n").map((s) => s.trim()).filter(Boolean), dimensions: dims });
                setCustomJobs((cj) => [...cj, { key, label: njTitle.trim(), custom: true, dims: dims.map((d) => String(d[0])) }]);
                setNjTitle(""); setNjReq(""); setNjDims(""); toast(t("岗位已保存，下拉里可选了"));
              } catch { toast(t("保存失败，请重试")); }
            }}>{t("保存岗位")}</Btn></div>
          </div>
        </div>
      )}
    </>
  );
}
// ── 简历筛选重排 结束 ──

// 经营概览：snapshot + 财务报表接真数据（/api/dashboard/summary + /financial），回落演示
const DEMO_SNAP = { orders_today_count: 12, orders_today_amount: 86000, revenue_mtd: 950000, customers_total: 200, customers_vip: 18, low_stock_count: 7 };
const DEMO_FIN = { revenue: 5820000, collected: 4950000, outstanding: 870000, collection_rate: 0.85, orders: 186, avg_order: 31290, monthly: [55, 62, 70, 58, 80, 92], top_sales: [{ name: "Noah Bennett", amount: 1860000, orders: 62 }, { name: "Mia Foster", amount: 1420000, orders: 48 }], top_customers: [{ name: "样本连锁", amount: 2100000 }, { name: "样例商贸", amount: 1560000 }] };
// 订单状态英文枚举 → 中文（经营周报·最近动态原来直接显示 paid/shipped）
const ORDER_ST_ZH: Record<string, string> = { shipped: "已发货", completed: "已完成", paid: "已收款", pending: "待处理", processing: "处理中",
  confirmed: "已确认", delivered: "已送达", cancelled: "已取消", canceled: "已取消", refunded: "已退款", draft: "草稿" };
function BizDetail() {
  useLang();
  const demo = DEMO_MODE();
  const { data: sw } = useApiData<any>(api.summary, { snapshot: DEMO_SNAP, recent_orders: null });
  const { data: fin } = useApiData<any>(api.financial, DEMO_FIN);
  // AI 本周小结真生成(KB2.0):Atlas 真写(懒生成+周缓存);空/失败→回落下方模板(不更差)
  const { data: brief } = useApiData<any>(api.weeklyBrief, null);
  const s = demo ? DEMO_SNAP : (sw?.snapshot || {});
  const bars = toBars(fin?.monthly, demo ? DEMO_FIN.monthly : []);  // 真实空数据→空(不编造上升曲线)
  const _ts = demo ? DEMO_FIN.top_sales : (fin?.top_sales || []);
  const _tc = demo ? DEMO_FIN.top_customers : (fin?.top_customers || []);
  const tops = [
    ..._ts.slice(0, 2).map((x: any) => ({ ...x, kind: "销售" })),
    ..._tc.slice(0, 2).map((x: any) => ({ ...x, kind: "客户" })),
  ];
  const orders = sw?.recent_orders?.length ? sw.recent_orders : null;
  return (
    <>
      <div style={{ display: "flex", gap: 16, flexWrap: "wrap" }}>
        <Stat label={t("今日成交")} value={`${s.orders_today_count ?? 0} ${t("单")}`} sub={wan(s.orders_today_amount)} accent={GOLD} />
        <Stat label={t("本月营收")} value={wan(s.revenue_mtd)} />
        <Stat label={t("客户总数")} value={`${s.customers_total ?? 0}`} sub={`VIP ${s.customers_vip ?? 0}`} />
        <Stat label={t("低库存预警")} value={`${s.low_stock_count ?? 0}`} sub={t("个品类待补货")} accent={RED} />
      </div>
      {/* 五条标准：两栏；「近 7 天销售趋势」与「月度营收趋势」原是同一份月度数据画两遍（标签还写错）→ 合并成一张；演示「关键指
          标·客单价」与「财务报表·客单价」重复 → 只留财务报表一处 */}
      <TwoCol wide left={<>
      <Sect note={t("AI 自动生成 · 每周一更新")}>{t("AI 本周小结")}</Sect>
      <div style={{ fontSize: 13, color: INK, lineHeight: 1.85, padding: "2px 0", marginBottom: 4 }}>
        {!demo && brief?.text ? td(brief.text) : (<>
          {t("本月营收")} <b style={{ color: GOLD }}>{wan(s.revenue_mtd)}</b>{fin?.collection_rate != null ? `${t("，回款率")} ${pctOf(fin.collection_rate)}` : ""}{t("；今日成交")} {s.orders_today_count ?? 0} {t("单；在册客户")} {s.customers_total ?? 0} {t("家（VIP")} {s.customers_vip ?? 0}{t("）。")}{(s.low_stock_count ?? 0) > 0 ? `${t("有")} ${s.low_stock_count} ${t("个品类库存偏低，Atlas 建议尽快补货；")}` : t("库存充足；")}{t("Iris 已盯紧重点客户跟进，日常报价 / 话术 / 经营简报由 AI 同事自动处理，省心。")}
        </>)}
      </div>
      {demo && (<>
        <Sect>{t("关键指标")}</Sect>
        <div style={{ display: "flex", gap: 16, flexWrap: "wrap" }}>
          <Stat label={t("复购率")} value="38%" sub={t("环比 +4%")} />
          <Stat label={t("本月新客")} value="12" sub={t("高潜 5")} />
          <Stat label={t("成交转化")} value="24%" sub={t("报价→成交")} />
        </div>
      </>)}
      <Sect note={t("近 180 天")}>{t("财务报表")}</Sect>
      <div style={{ display: "flex", gap: 16, flexWrap: "wrap" }}>
        <Stat label={t("营收")} value={wan(fin?.revenue)} sub={`${fin?.orders ?? 0} ${t("单")}`} accent={GOLD} />
        <Stat label={t("已回款")} value={wan(fin?.collected)} sub={`${t("回款率")} ${pctOf(fin?.collection_rate)}`} accent={GREEN} />
        <Stat label={t("待回款")} value={wan(fin?.outstanding)} sub={t("未结清")} accent={RED} />
        {/* 真实模式原写死「环比 +6%」=编造数字（绝不编造铁律）——无真实同比数据就不标 */}
        <Stat label={t("客单价")} value={wan(fin?.avg_order)} />
      </div>
      <Sect>{t("月度营收趋势")}</Sect>
      {bars.length ? <Bars data={bars} /> : <Empty text={t("暂无趋势数据")} />}
      </>} right={<>
      <FlowIdleBlock />
      <Sect>{t("Top 销售员 · Top 客户")}</Sect>
      {!tops.length && <Empty text={t("暂无销售/客户数据")} />}
      {tops.map((tp: any, i: number) => <Row key={i} left={`${td(tp.name)}（${t(tp.kind)}）`} right={wan(tp.revenue ?? tp.amount)} sub={tp.orders ? `${tp.orders} ${t("单")}` : (tp.kind === "客户" ? t("重点客户") : undefined)} />)}
      {demo && (<>
        <Sect>{t("今日 AI 价值")}</Sect>
        <div style={{ display: "flex", gap: 16, flexWrap: "wrap" }}>
          <Stat label={t("AI 自动处理")} value={t("23 单")} sub={t("无需人工")} accent={GOLD} />
          <Stat label={t("为你节省")} value={t("6.5 小时")} sub={t("今日")} />
          <Stat label={t("从不下班")} value="7×24" sub={t("全年无休")} />
        </div>
        <div style={{ fontSize: 12.5, color: INK2, marginTop: 10, lineHeight: 1.7 }}>
          {t("本月累计：AI 自动处理")} <b style={{ color: GOLD }}>{t("580 单")}</b> · {t("为你省下")} <b style={{ color: GOLD }}>{t("142 小时")}</b> · {t("相当于多请")} <b style={{ color: GOLD }}>{t("≈2 名")}</b>{t("员工。")}
        </div>
      </>)}
      <Sect>{t("最近动态")}</Sect>
      {orders
        ? orders.slice(0, 4).map((o: any, i: number) => <Row key={i} left={`${td(o.customer || "客户")} · ${t(ORDER_ST_ZH[String(o.status || "").toLowerCase().trim()] || o.status || "成交")}`} right={wan(o.amount)} sub={o.time} />)
        : (demo ? (<>
          <Row left={t("Aria · 生成报价单 样本连锁")} right={curText("¥15,328")} sub={t("12 分钟前")} />
          <Row left={t("Atlas · 推送今日经营早报")} sub={t("1 小时前")} />
          <Row left={t("Iris · 跟进 3 位重点客户")} sub={t("2 小时前")} />
          <Row left={t("系统 · 库存预警 A系列产品偏低")} sub={t("今天 09:02")} />
        </>) : <Empty text={t("暂无最近动态")} />)}
      </>} />
    </>
  );
}

// 我的积分＝积分账户（计费只按积分：用多少扣多少）：余额 + 约可用天数 + 近 30 天用掉 + 钱花在哪 + 充值 / 兑换 + 积分明
// 细（/api/dashboard/subscription + cost-overview），回落演示
const DEMO_SUB = { billing: "points", subscription: { points_balance: 11631, points_ok: true }, points_balance: 11631, points_ok: true };
const DEMO_PT_LEDGER = [
  { delta: -128, reason: "AI 对话用量", balance_after: 11631, at: "2026-07-12 09:14" },
  { delta: -86, reason: "AI 对话用量", balance_after: 11759, at: "2026-07-12 08:51" },
  { delta: 10000, reason: "CDK 激活到账", balance_after: 11845, at: "2026-07-11 20:03" },
];
const DEMO_UPD = [
  { id: "u1", name: "复购话术包 v2", desc: "AI 复购跟进话术升级 · 转化更高" },
  { id: "u2", name: "投诉处理 SOP", desc: "标准化投诉应对 · 自动安抚 + 升级" },
  { id: "u3", name: "经营预警增强", desc: "库存/回款异常更早提醒" },
];
// 成本与用量。口径铁律：只出现「积分/次数」，绝不出现 tokens/模型名/美元。
const DEMO_COST = {
  balance: { points: 11631, ok: true, in_grace: false, level: "ok" },
  service: { active: true, reason: "" },
  usage: {
    total_points: 8420, auto_points: 1280, human_points: 7140,
    auto_calls: 260, human_calls: 104, auto_billed: true,
    by_agent: [{ agent: "orchestrator", points: 2664, calls: 41 }, { agent: "cockpit", points: 2402, calls: 28 },
               { agent: "sales", points: 1893, calls: 22 }, { agent: "client", points: 1461, calls: 13 }],
    daily: [], days_counted: 18, projected_month: 14033, projection_reliable: true,
  },
  auto_tasks: [
    { key: "FF_MORNING_STANDUP", name: "早会互聊", schedule: "每天 08:30", cost: "high", toggleable: true, on: true,
      note: "几位 AI 同事依次发言碰一次头，是所有后台任务里最花积分的一项。" },
    { key: "FF_LOOSE_ENDS", name: "遗漏巡检", schedule: "每天 11:00、16:30", cost: "medium", toggleable: true, on: true,
      note: "查超期跟进和卡住的项目，有发现才提醒。注意：没发现也已经查过一遍了。" },
    { key: "FF_TEAM_PULSE", name: "白天动态", schedule: "每天 15:00", cost: "medium", toggleable: true, on: true,
      note: "当天值班的 AI 同事用真数据在群里说一句。" },
    { key: "FF_TEAM_FEED", name: "办成事播报", schedule: "办成事时触发（有节流）", cost: "low", toggleable: true, on: true,
      note: "同事办成值得说的事才播报一句并通知您。" },
    { key: "FF_SECRETARY_REPORT", name: "秘书主动汇报", schedule: "每 5 分钟查一次", cost: "low", toggleable: true, on: false,
      note: "只是查一下有没有要汇报的事，没有就直接结束、不花积分。" },
  ],
  note: "",
};
const COST_LABEL: any = { high: "花得多", medium: "中等", low: "很少" };
const COST_COLOR: any = { high: RED, medium: GOLD, low: GREEN };
// 用量表里记的是**服务名**（orchestrator/cockpit…），面板要显示同事的名字，别把内部服务名给老板看
const AGENT_SVC: any = { orchestrator: "Nova", sales: "Aria", client: "Iris", cockpit: "Atlas",
  concierge: "Ann", secretary: "Esther", constant: "系统", team_feed: "团队动态" };

function CostDetail() {
  useLang();
  const demo = DEMO_MODE();
  const { data, reload } = useApiData<any>(api.costOverview as any, DEMO_COST);
  const [busy, setBusy] = useState("");
  const d: any = (data && Object.keys(data).length ? data : (demo ? DEMO_COST : {})) || {};
  const bal = d.balance || {};
  const svc = d.service || {};
  const u = d.usage || {};
  const tasks: any[] = d.auto_tasks || [];
  const unavailable = !!u.unavailable;

  const toggle = async (key: string, on: boolean) => {
    if (!key || demo) { _toast?.(t("演示版不改设置")); return; }
    setBusy(key);
    try {
      await api.setFlag(key, on);
      _toast?.(on ? t("已开启") : t("已关闭，下次到点就不跑了"));
      reload();
    } catch { _toast?.(t("没改成，请稍后再试")); }
    finally { setBusy(""); }
  };

  const maxAgent = Math.max(1, ...(u.by_agent || []).map((x: any) => Number(x.points || 0)));
  const community = useCommunity();   // 社区版不收积分：余额三格不出，左栏换成估算花费
  const [calmRef, calm] = useCalm<HTMLDivElement>();   // 像素格只在 2.0 浅色外壳出现；老版面板与深色外壳原样
  return (
    <div ref={calmRef}>
      {/* 余额 + 服务状态：停用/到期时**直说原因**，不再只有一句「服务已暂停」 */}
      {!svc.active && svc.reason && (
        <div style={{ margin: "10px 0 6px", padding: "0 0 10px", borderBottom: `1px solid ${LINE}`, color: RED, fontSize: 13.5, fontFamily: SANS }}>
          <Tag c={RED}>{t("已暂停")}</Tag>{t("服务当前不可用")}：{t(svc.reason)}
        </div>
      )}
      {!community && <div style={{ display: "flex", gap: 10, margin: "12px 0 6px", flexWrap: "wrap" }}>
        <Stat label={t("剩余积分")} value={Number(bal.points ?? 0).toLocaleString()}
              accent={bal.level === "exhausted" ? RED : bal.level === "low" ? GOLD : undefined}
              sub={bal.in_grace ? t("已用完·宽限期内") : bal.ok === false ? t("已用完·请充值") : bal.level === "low" ? t("偏低，建议充值") : ""} />
        <Stat label={t("近30天用掉")} value={unavailable ? "—" : Number(u.total_points ?? 0).toLocaleString()} />
        <Stat label={t("下月预估")} value={unavailable ? "—" : Number(u.projected_month ?? 0).toLocaleString()}
              sub={u.projection_reliable === false ? t("数据不足·仅供参考") : ""} />
      </div>}
      {/* 积分像素格（浅色外壳）：余额占（余额 + 近 30 天用量）的比例一格一格亮 + 「约可用 N 天」；算不出就不显示 */}
      {calm && (() => { const f = unavailable ? null : creditFuel(Number(bal.points ?? 0), Number(u.total_points) || 0, Number(u.days_counted) || 0);
        if (!f) return null;
        const txt = f.days >= 365 ? t("可用一年以上") : tf("约可用 {n} 天", { n: f.days });
        return <div className={`qk-fuel${f.low ? " low" : ""}`} style={{ margin: "2px 0 14px", width: "calc((100% - 20px) / 3)", minWidth: 220 }}>
          <PxMeter frac={f.frac} tone={f.low ? "warn" : "acc"} title={txt} />
          <div className="cap"><span>{t("按近 30 天用量估算")}</span><b>{txt}</b></div>
        </div>; })()}

      {/* 花在哪：后台自动 vs 人主动。后台也按积分扣（原「未计积分」一行已不成立、删掉）；私有化部署的积分来自服务方账本、这两
          项分不出积分（human_points/auto_points 为空）→ 只显示次数、积分写「—」，绝不拿 0 冒充 */}
      {/* 五条标准：原来把内容塞进 Sect（标题行 flex 两端对齐）→ 内容挤成左侧窄条、说明飘右；改为标题归 Sect、内容在下；两栏：
          左=钱花在哪，右=后台自动任务（各自往下排） */}
      <TwoCol left={community ? <><Sect>{t("钱花在哪")}</Sect><CommunityCost data={d} /></> : <>
      <Sect>{t("钱花在哪")}</Sect>
        {unavailable ? <Empty text={t("这套部署下暂时统计不到用量")} /> : (
          <>
            <Row left={t("您和员工主动使用")} right={u.human_points == null ? "—" : `${Number(u.human_points).toLocaleString()} ${t("分")}`}
                 sub={`${tn(u.human_calls ?? 0, "次")}`} rcolor={u.human_points == null ? INK3 : undefined} />
            <Row left={t("后台自动任务")}
                 right={u.auto_points == null ? "—" : `${Number(u.auto_points).toLocaleString()} ${t("分")}`}
                 sub={`${tn(u.auto_calls ?? 0, "次")}`} rcolor={u.auto_points == null ? INK3 : undefined} />
            {u.split_points === false && <div style={{ fontSize: 12.5, color: INK3, padding: "6px 0 2px", lineHeight: 1.6 }}>
              {t("这两项只统计次数；积分按用途分列在下面")}</div>}
            {/* 像素化（浅色外壳）：四条长条 → 一块 10×10 占比方格（一格 = 1%）+ 图例；深色原样长条 */}
            {calm && !!(u.by_agent || []).length && (() => { const ags: any[] = u.by_agent || []; const top = ags.slice(0, 4), rest = ags.slice(4);
              const nm = (a: any) => AGENT_SVC[a.agent] || AGENT_ZH[a.agent] || t(String(a.agent || ""));
              const parts = top.map((a: any) => ({ label: nm(a), v: Number(a.points || 0), sub: `${tn(Number(a.calls || 0), "次")}`, right: `${Number(a.points || 0).toLocaleString()} ${t("分")}` }));
              if (rest.length) { const rp = rest.reduce((x: number, a: any) => x + Number(a.points || 0), 0);
                parts.push({ label: t("其他"), v: rp, sub: `${tn(rest.reduce((x: number, a: any) => x + Number(a.calls || 0), 0), "次")}`, right: `${rp.toLocaleString()} ${t("分")}` }); }
              return <div style={{ marginTop: 16 }}><PxWaffle parts={parts} /></div>; })()}
            {!calm && !!(u.by_agent || []).length && (
              <div style={{ marginTop: 10 }}>
                {(u.by_agent || []).slice(0, 6).map((a: any) => (
                  <UseBar key={a.agent} name={AGENT_SVC[a.agent] || AGENT_ZH[a.agent] || t(String(a.agent || ""))}
                          calls={Number(a.calls || 0)} score={Number(a.points).toLocaleString()}
                          pct={Math.round(Number(a.points || 0) / maxAgent * 100)} />
                ))}
              </div>
            )}
          </>
        )}
      </>} right={<>

      {/* 后台自动任务：看得见 + 关得掉 */}
      <Sect note={t("关掉后下次到点就不跑了，随时可以再打开")}>{t("后台自动任务")}</Sect>
        {!tasks.length ? <Empty text={t("暂无数据")} /> : tasks.map((tk: any, i: number) => (
          <div key={tk.key || `x${i}`} style={{ display: "flex", alignItems: "flex-start", gap: 12, padding: "10px 0",
            borderTop: i ? `1px solid ${LINE}` : "none" }}>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <span style={{ fontSize: 13.5, color: INK }}>{t(tk.name)}</span>
                <Tag c={COST_COLOR[tk.cost]}>{t(COST_LABEL[tk.cost] || "")}</Tag>
              </div>
              <div style={{ fontSize: 12.5, color: INK3, marginTop: 3, fontFamily: SANS }}>{t(tk.schedule)}</div>
              <div style={{ fontSize: 12.5, color: INK2, marginTop: 4, lineHeight: 1.55 }}>{t(tk.note)}</div>
            </div>
            {tk.toggleable
              ? <Toggle on={!!tk.on} onClick={busy === tk.key ? undefined : () => toggle(tk.key, !tk.on)} />
              : <span style={{ fontSize: 12.5, color: INK3, whiteSpace: "nowrap", paddingTop: 3 }}>{t("暂不可关")}</span>}
          </div>
        ))}
      {!!d.note && !community && <div style={{ fontSize: 12.5, color: INK3, lineHeight: 1.6, marginTop: 10 }}>{t(d.note)}</div>}
      </>} />
    </div>
  );
}

function SubDetail() {
  // 两壳铁律：本函数两壳逐字一致（锁在 test_points_only_ui_1112）——配色走各壳常量（GOLD/SOFT/INK…），字号偏移走各壳 FZ，
  // 像素格只在 2.0 浅色外壳出现（useCalm·与「成本与用量」同口径）。
  useLang();
  const demo = DEMO_MODE();
  const { data, reload } = useApiData<any>(api.subscription, DEMO_SUB);
  // 约可用天数 / 近 30 天用掉 / 钱花在哪：与「成本与用量」页同一份数据（不另算一套）
  const { data: costData } = useApiData<any>(api.costOverview as any, DEMO_COST);
  const { data: updData } = useApiData<any>(api.evolutionAvailable, { available: DEMO_UPD, applied: [] });
  const { data: seriesData } = useApiData<any>(api.usageSeries, { series: null });
  const community = useCommunity();
  const [cdk, setCdk] = useState("");
  const [applied, setApplied] = useState<number[]>([]);
  const [busy, setBusy] = useState(false);
  const [calmRef, calm] = useCalm<HTMLDivElement>();
  // 应用与版本（放进「我的积分」）：桌面端走 electron-updater 检查更新，网页端刷新即最新
  const isDesktop = (() => { try { return !!(window as any).qkDesktop; } catch { return false; } })();
  const [updMsg, setUpdMsg] = useState("");
  const checkUpd = async () => {
    if (!isDesktop) { setUpdMsg(t("网页版刷新即最新")); location.reload(); return; }
    setUpdMsg(t("检查中…"));
    try {
      const r: any = await (window as any).qkDesktop?.checkUpdate?.();
      if (r?.dev) setUpdMsg(t("开发模式不检查"));
      else if (r?.manual && r?.hasUpdate && r?.url) {   // macOS 手动通道：开下载页
        setUpdMsg(`${t("发现新版 v")}${r.latest} · ${t("已打开下载页")}`);
        (window as any).qkDesktop?.openExternal?.(r.url);
      }
      else if (r?.hasUpdate) setUpdMsg(`${t("发现新版 v")}${r.latest} · ${t("正在下载…")}`);
      else setUpdMsg(`${t("已是最新 v")}${r?.current || __APP_VERSION__}`);
    } catch { setUpdMsg(t("暂时无法检查，请稍后重试")); }
  };
  const sub = data?.subscription || (demo ? DEMO_SUB.subscription : {});
  const balN = Number(data?.points_balance ?? sub?.points_balance ?? (demo ? 11631 : 0)) || 0;
  const points = balN.toLocaleString();
  const ptOk = data?.points_ok ?? sub?.points_ok;
  const inGrace = !!(data?.points_in_grace ?? sub?.points_in_grace);
  const ptLedger: any[] = data?.points_ledger?.length ? data.points_ledger : (demo ? DEMO_PT_LEDGER : []);
  const cost: any = (costData && Object.keys(costData).length ? costData : (demo ? DEMO_COST : {})) || {};
  const us: any = cost.usage || {};
  const noUsage = !cost.usage || !!us.unavailable;   // 托管多租户部署统计不到单个企业用量 → 诚实标空
  const fuel = noUsage ? null : creditFuel(balN, Number(us.total_points) || 0, Number(us.days_counted) || 0);
  const daysTxt = !fuel ? "—" : fuel.days >= 365 ? t("一年以上") : tf("{n} 天", { n: fuel.days });
  const ags: any[] = noUsage ? [] : (us.by_agent || []);
  const maxAgent = Math.max(1, ...ags.map((x: any) => Number(x.points || 0)));
  const agName = (a: any) => AGENT_SVC[a.agent] || AGENT_ZH[a.agent] || t(String(a.agent || ""));
  // 可用进化更新：真实租户取后端(已上架·免费一键更新)；演示用示例
  const updList: any[] = demo ? DEMO_UPD : (updData?.available || []);
  // 团队活跃波形：真实租户取 usage-series；演示用示例
  const demoBars = [40, 55, 48, 62, 70, 58, 80, 66, 74, 90, 72, 85, 78, 94];
  const seriesNums: number[] = (seriesData?.series?.length
    ? seriesData.series.map((x: any) => Number(x?.calls ?? x?.points ?? x ?? 0))
    : (demo ? demoBars : []));
  // 申请充值：转服务台人工对接（无在线支付·绝不假装已到账）
  const doRecharge = async () => {
    if (!hasBackend()) return toast(t("请联系服务提供商充值"));
    setBusy(true);
    try { const r = await api.renewRequest(12, "recharge"); toast(r?.message ? td(r.message) : t("申请已发送")); }
    catch { toast(t("请联系服务提供商充值")); } finally { setBusy(false); }
  };
  // 充值：先打开在线充值浮层；支付方式都还没开通时浮层里给「联系服务方充值」＝上面的人工对接
  const doPay = () => {
    if (!hasBackend()) return toast(t("请联系服务提供商充值"));
    openRecharge({ onPaid: reload, onFallback: () => { void doRecharge(); }, toast });
  };
  // 兑换积分码（CDK）：面额积分到账；旧版时长码后端会说清楚「未消耗·请换积分码」——原话照出
  const doRedeem = async () => {
    const code = cdk.trim();
    if (!code) return toast(t("请先输入激活码"));
    if (!hasBackend()) { toast(`${t("激活码「")}${code}${t("」已提交核验（演示）")}`); return; }
    try {
      const r = await api.redeemCdk(code);
      const n = Number(r?.points_granted || 0);
      toast(r?.error ? td(r.error) : n > 0 ? tf("兑换成功，到账 {n} 积分", { n: n.toLocaleString() }) : t("激活成功，积分已到账"));
      if (!r?.error) { setCdk(""); reload(); }
    } catch (e: any) { toast(e?.detail ? td(e.detail) : t("激活失败，请核对激活码")); }
  };
  const doApplyUpd = async (u: any) => {
    const id = u.id ?? u.item_id;
    setApplied((a) => [...a, id]);
    if (!hasBackend()) { toast(`${t("「")}${t(u.name || u.title || "")}${t("」已应用 · AI 同事已升级")}`); return; }
    try { await api.evolutionApply(Number(id)); toast(`${t("「")}${td(u.name || u.title || "")}${t("」已应用 · AI 同事已升级")}`); }
    catch { setApplied((a) => a.filter((x) => x !== id)); toast(t("更新失败，请重试")); }
  };
  return (
    community ? <CommunityCost data={cost} /> : <div ref={calmRef}>
      <Sect note={t("只按积分消耗 · 用多少扣多少")}>{t("AI 积分")}</Sect>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
          <div style={{ fontFamily: SERIF, fontSize: 28, fontWeight: 600, color: ptOk === false ? RED : GOLD }}>{points} <span style={{ fontSize: 13 + FZ, color: INK2 }}>{t("分")}</span></div>
          <SparkParticles />
        </div>
        <Btn onClick={doPay}>{busy ? t("提交中…") : t("充值")}</Btn>
      </div>
      {(inGrace || ptOk === false) && <div style={{ fontSize: 12.5 + FZ, color: RED, marginTop: 4, lineHeight: 1.6 }}>
        {inGrace ? t("积分已用完 · 宽限期内照常使用，充值后自动抵扣") : t("积分已用完 · 充值或兑换激活码后恢复")}</div>}
      <div style={{ display: "flex", gap: 10, margin: "12px 0 6px", flexWrap: "wrap" }}>
        <Stat label={t("近30天用掉")} value={noUsage ? "—" : Number(us.total_points ?? 0).toLocaleString()} />
        <Stat label={t("约可用")} value={daysTxt} sub={fuel ? t("按近 30 天用量估算") : t("用量数据不足，暂时估不出")} />
        <Stat label={t("下月预估")} value={noUsage ? "—" : Number(us.projected_month ?? 0).toLocaleString()}
              sub={us.projection_reliable === false ? t("数据不足·仅供参考") : ""} />
      </div>
      {/* 积分像素格（浅色外壳）：余额占（余额 + 近 30 天用量）的比例一格一格亮；算不出就不显示 */}
      {calm && fuel && <div className={`qk-fuel${fuel.low ? " low" : ""}`} style={{ margin: "2px 0 14px", width: "calc((100% - 20px) / 3)", minWidth: 220 }}>
        <PxMeter frac={fuel.frac} tone={fuel.low ? "warn" : "acc"} title={daysTxt} />
        <div className="cap"><span>{t("按近 30 天用量估算")}</span><b>{fuel.days >= 365 ? t("可用一年以上") : tf("约可用 {n} 天", { n: fuel.days })}</b></div>
      </div>}
      <div style={{ display: "flex", gap: 10, marginTop: 12 }}>
        <input value={cdk} onChange={(e) => setCdk(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && !(e.nativeEvent as any).isComposing) void doRedeem(); }}
          placeholder={t("输入积分兑换码（CDK）")} style={{ flex: 1, boxSizing: "border-box", padding: "11px 14px", borderRadius: 12, border: `1px solid ${LINE}`, background: "rgba(255,255,255,0.5)", color: INK, fontSize: 13 + FZ, fontFamily: SANS, outline: "none" }} />
        <Btn onClick={doRedeem}>{t("兑换")}</Btn>
      </div>
      <Sect note={t("近 30 天 · 按同事")}>{t("钱花在哪")}</Sect>
      {noUsage ? <Empty text={t("这套部署下暂时统计不到用量")} />
        : !ags.length ? <Empty text={t("近 30 天还没有积分消耗")} />
        : calm ? (() => { const top = ags.slice(0, 4), rest = ags.slice(4);
            const parts = top.map((a: any) => ({ label: agName(a), v: Number(a.points || 0), sub: `${tn(Number(a.calls || 0), "次")}`, right: `${Number(a.points || 0).toLocaleString()} ${t("分")}` }));
            if (rest.length) { const rp = rest.reduce((x: number, a: any) => x + Number(a.points || 0), 0);
              parts.push({ label: t("其他"), v: rp, sub: `${tn(rest.reduce((x: number, a: any) => x + Number(a.calls || 0), 0), "次")}`, right: `${rp.toLocaleString()} ${t("分")}` }); }
            return <div style={{ marginTop: 8 }}><PxWaffle parts={parts} /></div>; })()
        : <div style={{ marginTop: 4 }}>{ags.slice(0, 6).map((a: any) => (
            <UseBar key={a.agent} name={agName(a)} calls={Number(a.calls || 0)} score={Number(a.points || 0).toLocaleString()}
                    pct={Math.round(Number(a.points || 0) / maxAgent * 100)} />))}</div>}
      {ptLedger.length > 0 && (
        <>
          <Sect note={t("最近 50 条")}>{t("积分明细")}</Sect>
          <div style={{ maxHeight: 260, overflowY: "auto" }}>
            {ptLedger.map((e: any, i: number) => (
              <Row key={i}
                left={({ usage_deduct: t("AI 使用消耗"), usage_deduct_dash: t("AI 使用消耗"), gateway_usage: t("AI 使用消耗"),
                         gateway_usage_probe: t("系统探测消耗"), cdk_grant: t("激活码充值"), cdk_redeem: t("激活码充值"),
                         recharge: t("积分充值"), grant: t("赠送"),
                         compute_render: t("视频出片"), compute_media_ai: t("素材识别"), compute_kb_ai: t("资料识别") } as any)[e.reason] || td(e.reason) || t("用量消耗")}
                sub={[e.note ? td(e.note) : "", e.at ? String(e.at).slice(0, 16).replace("T", " ") : "", `${t("余")} ${Number(e.balance_after).toLocaleString()}`].filter(Boolean).join(" · ")}
                right={`${Number(e.delta) >= 0 ? "+" : ""}${Number(e.delta).toLocaleString()}`}
                rcolor={Number(e.delta) >= 0 ? GREEN : INK} />
            ))}
          </div>
        </>
      )}
      <Sect>{t("应用与版本")}</Sect>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
        <div>
          <div style={{ fontSize: 13 + FZ, color: INK }}>{isDesktop ? t("桌面应用") : t("网页版")} · v{__APP_VERSION__}</div>
          <div style={{ fontSize: 11.5 + FZ, color: INK3 }}>{__BUILD_TIME__}</div>
        </div>
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          {updMsg && <span style={{ fontSize: 12 + FZ, color: INK2 }}>{updMsg}</span>}
          <Btn ghost onClick={checkUpd}>{isDesktop ? t("检查更新") : t("刷新升级")}</Btn>
        </div>
      </div>
      <Sect note={t("近 14 天")}>{t("团队活跃")}</Sect>
      {seriesNums.length ? (() => {
        const mx = Math.max(...seriesNums, 1);
        return <div style={{ display: "flex", alignItems: "flex-end", gap: 4, height: 54, marginBottom: 4 }}>
          {/* 像素化：方块柱（qk-px 只在浅色外壳生效），高度取整到 6px 一格（54px 高的格子里） */}
          {seriesNums.slice(-14).map((v, i) => { const h = Math.max(6, Math.round((v / mx) * 100)); return (
            <div key={i} className="qk-px" style={{ flex: 1, height: `${Math.max(6, Math.round((h * 0.54) / 6) * 6)}px`, borderRadius: "3px 3px 0 0", background: `linear-gradient(180deg, ${SOFT}, ${GOLD})`, opacity: 0.45 + h / 200 }} />
          ); })}
        </div>;
      })() : <Empty text={t("暂无活跃数据")} />}
      <Sect note={t("厂商上架 · 老板一键生效 · 不另收费")}>{t("可用进化更新")}</Sect>
      {!updList.length && <Empty text={t("暂无可用更新（厂商上架后在此一键生效）")} />}
      {updList.map((u: any) => {
        const id = u.id ?? u.item_id;
        const done = applied.includes(id) || (updData?.applied || []).some((x: any) => (x.id ?? x.item_id) === id);
        const name = u.name || u.title || "";
        const desc = u.desc || u.detail || "";
        return (
          <div key={id} style={{ display: "flex", alignItems: "center", gap: 10, padding: "8px 0", borderBottom: `1px solid ${LINE}` }}>
            <div style={{ flex: 1, minWidth: 0 }}><div style={{ fontSize: 13 + FZ, color: INK }}>{demo ? t(name) : td(name)}</div><div style={{ fontSize: 11.5 + FZ, color: INK3 }}>{demo ? t(desc) : td(desc)}</div></div>
            {done
              ? <span style={{ fontSize: 12 + FZ, color: GREEN, flex: "0 0 auto" }}>✓ {t("已生效")}</span>
              : <Btn ghost onClick={() => doApplyUpd(u)}>{t("一键更新")}</Btn>}
          </div>
        );
      })}
      {demo && (<>
        <Sect>{t("专属客户经理")}</Sect>
        <Row left={t("1 对 1 接入 · 答疑 · 能力进化建议")} right={t("专人")} sub={t("专人对接，不用排队")} />
      </>)}
    </div>
  );
}

// 客户：身份分级 + 名册接真数据（/api/dashboard/vip-customers），回落演示
const DEMO_VIP = { dist: { VIP: 18, "老客": 120, "新客": 50, "流失": 12 }, customers: [{ customer_name: "样例连锁", loyalty: "VIP" }, { customer_name: "演示实业", loyalty: "老客" }, { customer_name: "示范商贸", loyalty: "新客" }] };
function ClientDetail() {
  useLang();
  const demo = DEMO_MODE();
  const { data } = useApiData<any>(api.vipCustomers, DEMO_VIP);
  const dist = data?.dist || (demo ? DEMO_VIP.dist : {});
  const custs: any[] = demo ? DEMO_VIP.customers : (data?.customers || []);
  const total = Object.values(dist).reduce((a: number, b: any) => a + Number(b || 0), 0);
  return (
    <>
      <div style={{ display: "flex", gap: 16, flexWrap: "wrap" }}>
        <Stat label={t("客户总数")} value={`${total}`} sub={t("按身份分级")} />
        <Stat label="VIP" value={`${dist["VIP"] ?? 0}`} sub={t("重点维护")} accent={GOLD} />
        <Stat label={t("老客 / 新客")} value={`${dist["老客"] ?? 0} / ${dist["新客"] ?? 0}`} sub={t("复购 / 拓新")} />
        <Stat label={t("流失风险")} value={`${dist["流失"] ?? 0}`} sub={t("需关注")} accent={RED} />
      </div>
      <TwoCol left={<>
      <Sect>{t("客户名册")}</Sect>
      {!custs.length && <Empty text={t("暂无客户，AI 记录线索后自动沉淀")} />}
      {/* 列表页统一做法：头像 + 客户名 + 分级胶囊 + 按分级筛选（带数量）；最多 40 位，全部名单在经营概览「客户明细」 */}
      {!!custs.length && <RecList style={QS_VARS} accent={GOLD} items={custs} max={40} facet={(c: any) => String(c.loyalty || "")}
        order={[["VIP", "VIP"], ["老客", "老客"], ["新客", "新客"], ["流失", "流失"]]}
        row={(c: any, i, first) => <QsRow key={i} i={i} first={first} lead={<QsAva name={td(c.customer_name || c.name || "")} />}
          title={td(c.customer_name || c.name || "")}
          right={c.loyalty ? <QsPill tone={c.loyalty === "VIP" ? "acc" : c.loyalty === "流失" ? "bad" : "off"}>{t(c.loyalty)}</QsPill> : null} />} />}
      </>} right={<>
      {demo && (<>
        <Sect>{t("今日跟进")}</Sect>
        <Row left={t("样例 · 确认付款")} right={t("今天")} sub={t("5/25 回访已排")} />
        <Row left={t("演示实业 · 复购意向")} right={t("2h 后")} sub={t("Iris")} />
        <Row left={t("示范商贸 · 报价跟进")} right={t("明天")} sub={t("高潜标记")} />
      </>)}
      {/* 跟进话术=Aria 专长（产品卖点/话术/报价口径）——原按钮标 Iris、分拣也派给 Iris，Iris 只能让老板"去找 Aria"（踢皮球）。
          指令点名 Aria=分拣直达。 */}
      <div style={{ marginTop: 20 }}><Btn onClick={() => askTeam(t("让销售助理 Aria 给重点客户拟一段跟进话术"))}>＋ {t("让 Aria 拟跟进话术")}</Btn></div>
      </>} />
    </>
  );
}

// 销售：能力胶囊 + 本月销售(真·财务单据级金额) + Top 销售
const DEMO_SALES = { revenue: 290000, orders: 86, avg_order: 3372, collection_rate: 0.85,
  top_sales: [{ name: "Aria", amount: 186000, orders: 62 }, { name: "Mia Foster", amount: 142000, orders: 48 }] };
function SalesDetail() {
  useLang();
  const demo = DEMO_MODE();
  const { data: so } = useApiData<any>(api.salesOverview, DEMO_SALES);
  const revenue = so?.revenue ?? (demo ? DEMO_SALES.revenue : 0);
  const orders = so?.orders ?? (demo ? DEMO_SALES.orders : 0);
  const avg = so?.avg_order ?? (demo ? DEMO_SALES.avg_order : 0);
  const topSales: any[] = demo ? DEMO_SALES.top_sales : (so?.top_sales || []);
  return (
    <>
      <Caps items={["报价单生成", "推广话术", "产品组合", "合同起草", "产品宣传图"].map(t)} />
      <Sect note={t("近 30 天 · 单据级金额")}>{t("本月销售")}</Sect>
      <div style={{ display: "flex", gap: 16, flexWrap: "wrap" }}>
        <Stat label={t("成交金额")} value={wan(revenue)} sub={`${orders} ${t("单")}`} accent={GOLD} />
        <Stat label={t("订单数")} value={`${orders}`} sub={t("近 30 天")} />
        <Stat label={t("客单价")} value={wan(avg)} sub={`${t("回款率")} ${pctOf(so?.collection_rate)}`} />
      </div>
      <Sect>{t("Top 销售员")}</Sect>
      {!topSales.length && <Empty text={t("暂无销售数据")} />}
      {topSales.map((s: any, i: number) => <Row key={i} left={td(s.name || "")} right={wan(s.amount ?? s.revenue)} sub={s.orders ? `${s.orders} ${t("单")}` : undefined} />)}
      <div style={{ marginTop: 20 }}><Btn onClick={() => askTeam(t("帮我给客户出一张规范报价单"))}>＋ {t("让 Aria 出一张报价单")}</Btn></div>
    </>
  );
}

// ── 价格管理（价格补充 组·老板面）─────────────────────────────
// 现价表 / 价格历史 / 导入(预览→确认→可撤销) / 导出变更 CSV / 生成价目表。价格红线纵深：受管制品类（rx=true）行**不读任
// 何价格字段**，只显「受管制品类 · 价格不显示」——后端给 null 是第一道，前端再兜一道。客户可见面只许大白话（无 tokens/模
// 型名/命令行）。两壳铁律：本块在 ModuleDetail/LiquidModules 逐字相同（只用颜色令牌，不写死色值）。旧后端无这组端点 →
// 404 显「需要系统升级到 以上」，绝不白屏。
const PRICE_ST_LABEL: any = { on_sale: "在售", off_shelf: "临时下架", discontinued: "停售" };
const PRICE_ACT_LABEL: any = { new_product: "新产品", price: "更新价", error: "错误" };
const PRICE_TIER_LABEL: any = { wholesale: "批发", retail: "零售", vip: "会员" };
const priceFmt = (v: any) => fmtPrice(v);   // E4-2：符号与小数位跟企业本币（人民币 = 改前两位小数「¥」）
const dayOf = (s: any) => (s ? String(s).slice(0, 10) : "");
const DEMO_PRICES = {
  items: [
    { product_id: "P-001", product_name: "标品 A-01", category: "常规标品", spec: "500ml×12", status: "on_sale", off_shelf_until: null, rx: false,
      current: { factory: 28, wholesale: 36, retail: 45, vip: 42, source: "promo", promo_until: "2026-10-31", effective_from: "2026-10-01" } },
    { product_id: "P-002", product_name: "耗材 B-02", category: "耗材", spec: "100 支/盒", status: "on_sale", off_shelf_until: null, rx: false,
      current: { factory: 60, wholesale: 78, retail: 98, vip: 92, source: "normal", promo_until: null, effective_from: "2026-09-12" } },
    { product_id: "P-003", product_name: "受管制示例品", category: "受管制品类", spec: "—", status: "on_sale", off_shelf_until: null, rx: true, current: null },
    { product_id: "P-004", product_name: "标品 C-03", category: "常规标品", spec: "1kg", status: "off_shelf", off_shelf_until: "2026-10-20", rx: false,
      current: { factory: 12, wholesale: 16, retail: 22, vip: 20, source: "normal", promo_until: null, effective_from: "2026-08-01" } },
  ],
  total: 4,
};
const DEMO_PRICE_HIST = {
  items: [
    { price_id: 1, effective_from: "2026-10-01", effective_to: null, factory: 28, wholesale: 36, retail: 45, vip: 42, voided_at: null, changed_by: "老板", note: "十月活动", live: true, source: "promo", promo_until: "2026-10-31" },
    { price_id: 2, effective_from: "2026-06-01", effective_to: "2026-09-30", factory: 28, wholesale: 38, retail: 48, vip: 45, voided_at: null, changed_by: "导入", note: "", live: false, import_batch_id: 7 },
    { price_id: 3, effective_from: "2026-05-01", effective_to: null, factory: 30, wholesale: 40, retail: 50, vip: 46, voided_at: "2026-05-03", changed_by: "Olivia Hayes", note: "录错作废", live: false },
  ],
  agreements: [
    { customer_id: "C-01", customer_name: "样例商贸", agreed_price: 34, valid_from: "2026-07-01", valid_until: "2026-12-31", voided_at: null, changed_by: "老板" },
  ],
};
function PricesDetail() {
  useLang();
  const demo = DEMO_MODE();
  const role = useMyRole();
  const isBoss = role === "boss";          // 出厂价只有老板看（后端也只给 boss 值）
  const LIMIT = 50;
  const [qInput, setQInput] = useState("");
  const [q, setQ] = useState("");
  const [st, setSt] = useState("");
  const [page, setPage] = useState(1);
  const [list, setList] = useState<any>(null);
  const [err, setErr] = useState("");       // "" | old(旧后端) | forbidden | net
  const [busy, setBusy] = useState("");
  const [gen, setGen] = useState(0);
  const reload = () => setGen((g) => g + 1);
  useEffect(() => {
    if (demo || !hasBackend()) return;
    let alive = true;
    api.prices(q, st, page, LIMIT)
      .then((r: any) => { if (alive) { setList(r || { items: [], total: 0 }); setErr(""); } })
      .catch((e: any) => {
        if (!alive) return;
        const s = Number(e?.status || 0);
        setErr(s === 403 ? "forbidden" : (s === 404 || s === 405 || s >= 500) ? "old" : "net");
      });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [demo, q, st, page, gen]);
  // 演示态：本地过滤演示数据（状态/关键词），不发请求
  const items: any[] = demo
    ? DEMO_PRICES.items.filter((it) => (!st || it.status === st) && (!q || it.product_name.includes(q) || it.product_id.includes(q)))
    : (list?.items || []);
  const total = demo ? items.length : Number(list?.total ?? items.length);
  const pages = Math.max(1, Math.ceil(total / LIMIT));

  // 状态：临时下架（可选恢复日期）/ 恢复在售 / 停售——都先 uiConfirm
  const [offPending, setOffPending] = useState<any>(null);
  const setStatus = async (it: any, status: string, until?: string) => {
    if (demo || !hasBackend()) return toast(t("演示模式 · 连接后端后可用"));
    const name = td(it.product_name || "");
    const msg = status === "off_shelf"
      ? `${t("将「")}${name}${t("」临时下架？下架期间 AI 不报价、不推荐，随时可恢复在售。")}`
      : status === "discontinued"
        ? `${t("将「")}${name}${t("」标为停售？AI 今后不再报价，历史记录保留；需要时可恢复在售。")}`
        : `${t("把「")}${name}${t("」恢复在售？")}`;
    if (!(await uiConfirm(msg))) return;
    setBusy(`st:${it.product_id}`);
    try { const r: any = await api.priceSetStatus(it.product_id, status, until || undefined); toast(r?.pending_approval ? t("已提交审批，老板批准后自动生效") : t("状态已更新")); setOffPending(null); reload(); }
    catch (e: any) { toast(td(e?.detail || "") || t("没改成，请稍后再试")); } finally { setBusy(""); }
  };
  const cancelPromo = async (it: any) => {
    if (demo || !hasBackend()) return toast(t("演示模式 · 连接后端后可用"));
    if (!(await uiConfirm(`${t("结束「")}${td(it.product_name || "")}${t("」的活动价？结束后立刻按正常价报价。")}`))) return;
    setBusy(`promo:${it.product_id}`);
    try { const r: any = await api.priceCancelPromo(it.product_id); toast(r?.pending_approval ? t("已提交审批，老板批准后自动生效") : t("活动已结束，现在按正常价")); reload(); }
    catch (e: any) { toast(td(e?.detail || "") || t("没改成，请稍后再试")); } finally { setBusy(""); }
  };

  // 价格历史（内嵌卡，两壳都不抢 z-index）
  const [hist, setHist] = useState<any>(null);   // {id, name, data|null, err?}
  const openHist = async (it: any) => {
    if (hist?.id === it.product_id) { setHist(null); return; }
    if (demo || !hasBackend()) { setHist({ id: it.product_id, name: it.product_name, data: it.rx ? { rx: true, count: 3 } : DEMO_PRICE_HIST }); return; }
    setHist({ id: it.product_id, name: it.product_name, data: null });
    try { const r = await api.priceHistory(it.product_id, 50); setHist({ id: it.product_id, name: it.product_name, data: r || {} }); }
    catch { setHist({ id: it.product_id, name: it.product_name, data: null, err: true }); }
  };

  // 导入：选文件→预览（后端解析）→确认导入→批次列表可撤销（二次确认）
  const fileRef = useRef<HTMLInputElement>(null);
  const [prev, setPrev] = useState<any>(null);
  const [prevName, setPrevName] = useState("");
  const [effFrom, setEffFrom] = useState("");
  const [batches, setBatches] = useState<any[] | null>(null);
  const loadBatches = () => {
    if (demo || !hasBackend()) return;
    api.priceImportBatches().then((r: any) => setBatches(r?.items || [])).catch(() => setBatches([]));
  };
  useEffect(() => { loadBatches(); }, []);   // eslint-disable-line react-hooks/exhaustive-deps
  const doPreview = async (files: FileList | null) => {
    const f = files && files[0];
    if (fileRef.current) fileRef.current.value = "";
    if (!f) return;
    if (demo || !hasBackend()) return toast(t("演示模式 · 连接后端后可用"));
    setBusy("preview");
    try { const r = await api.priceImportPreview(f); setPrev(r || {}); setPrevName(f.name); }
    catch (e: any) {
      const s = Number(e?.status || 0);
      toast(s === 404 || s === 405 ? t("价格管理需要系统升级到 1.3.69 以上") : (td(e?.detail || "") || t("文件没读出来，请检查格式后重试")));
    } finally { setBusy(""); }
  };
  const sum: any = prev?.summary || {};
  const doCommit = async () => {
    if (!prev?.batch_token) return;
    const ask = `${t("确认导入？新增")} ${sum.new_products ?? 0} ${t("个产品、")}${sum.price_rows ?? 0} ${t("条价格")}${sum.errors ? `${t("；")}${sum.errors} ${t("行有错会跳过")}` : ""}`;
    if (!(await uiConfirm(ask))) return;
    setBusy("commit");
    try {
      const r = await api.priceImportCommit(prev.batch_token, effFrom || undefined);
      const skipped = (r?.skipped || []).length;
      if (r?.pending_approval) toast(t("已提交审批，老板批准后自动生效"));   // 经理提交=审批单
      else toast(`${t("已导入：")}${r?.inserted_products ?? 0} ${t("个新产品、")}${r?.inserted_prices ?? 0} ${t("条价格")}${skipped ? `${t("，跳过")} ${skipped} ${t("行")}` : ""}`);
      setPrev(null); setPrevName(""); setEffFrom(""); reload(); loadBatches();
    } catch (e: any) { toast(td(e?.detail || "") || t("导入没成功，请重试")); } finally { setBusy(""); }
  };
  const doUndo = async (b: any) => {
    if (demo || !hasBackend()) return toast(t("演示模式 · 连接后端后可用"));
    if (!(await uiConfirm(`${t("撤销「")}${td(b.filename || "") || `#${b.batch_id}`}${t("」这次导入？撤销＝作废这批价格、这批新建的产品标为停售，不删任何记录。")}`))) return;
    if (!(await uiConfirm(t("再确认一次：真的要撤销这次导入吗？")))) return;
    setBusy(`undo:${b.batch_id}`);
    try {
      const r = await api.priceImportUndo(b.batch_id);
      if (r?.pending_approval) toast(t("已提交审批，老板批准后自动生效"));
      else toast(`${t("已撤销：作废")} ${r?.voided_prices ?? 0} ${t("条价格、")}${r?.retired_products ?? 0} ${t("个产品标停售")}`);
      reload(); loadBatches();
    } catch (e: any) { toast(td(e?.detail || "") || t("撤销没成功，请重试")); } finally { setBusy(""); }
  };

  // 工具条：导出变更 CSV（起止日）/ 生成价目表（档位）→「让团队发给我」走 askTeam（与别的产物同机制）
  const [csvFrom, setCsvFrom] = useState("");
  const [csvTo, setCsvTo] = useState("");
  const doCsv = async () => {
    if (demo || !hasBackend()) return toast(t("演示模式 · 连接后端后可用"));
    setBusy("csv");
    try { await api.priceChangesCsv(csvFrom, csvTo); toast(t("变更记录已下载")); }
    catch (e: any) { toast(e?.status === 404 ? t("价格管理需要系统升级到 1.3.69 以上") : t("导出没成功，请稍后再试")); }
    finally { setBusy(""); }
  };
  const [tier, setTier] = useState("wholesale");
  const [pl, setPl] = useState<any>(null);
  const doPricelist = async () => {
    if (demo || !hasBackend()) return toast(t("演示模式 · 连接后端后可用"));
    setBusy("pl");
    try {
      const r = await api.pricePricelist(tier);
      setPl(r || {});
      toast(`${t("价目表已生成：")}${r?.items_count ?? 0} ${t("个产品")}${r?.excluded_rx ? `${t("，受管制品类")} ${r.excluded_rx} ${t("个未列入")}` : ""}`);
    } catch (e: any) { toast(td(e?.detail || "") || t("生成没成功，请稍后再试")); } finally { setBusy(""); }
  };

  const th: any = { textAlign: "left", fontSize: 12.5, color: INK3, fontWeight: 500, padding: "6px 8px", borderBottom: `1px solid ${LINE}`, whiteSpace: "nowrap" };
  const tdS: any = { fontSize: 12.5, color: INK, padding: "8px 8px", borderBottom: `1px solid ${LINE}`, whiteSpace: "nowrap", verticalAlign: "top" };
  const link: any = { cursor: "pointer", color: GOLD, fontSize: 12, marginRight: 10 };
  const tag = (c: string): any => ({ fontSize: 12, fontWeight: 600, color: c, background: /^#/.test(c) ? `${c}17` : "rgba(127,127,127,.12)", borderRadius: 999, padding: "1px 8px", whiteSpace: "nowrap" });
  const chip = (on: boolean): any => ({ cursor: "pointer", fontSize: 12, color: on ? "#fff" : INK2, background: on ? GOLD : "rgba(255,255,255,0.5)", border: `1px solid ${on ? GOLD : LINE}`, borderRadius: 999, padding: "4px 12px" });
  const inp: any = { boxSizing: "border-box", padding: "8px 12px", borderRadius: 10, border: `1px solid ${LINE}`, background: "rgba(255,255,255,0.5)", color: INK, fontSize: 12.5, fontFamily: SANS, outline: "none" };
  const cols = isBoss ? 10 : 9;
  return (
    <>
      <input ref={fileRef} type="file" accept=".xlsx,.xls,.csv" style={{ display: "none" }} onChange={(e) => doPreview(e.target.files)} />
      <div style={{ fontSize: 13, color: INK2, lineHeight: 1.7, padding: "2px 0" }}>
        {t("改价也可以直接对 Iris 说：『把 XX 批发价改成 45，下周一起』。经理/员工说的会先给老板审批。")}
      </div>
      {err === "old" && <Empty text={t("价格管理需要系统升级到 1.3.69 以上")} />}
      {err === "forbidden" && <Empty text={t("这一页只有老板和经理能看")} />}
      {err === "net" && <Empty text={t("暂时连不上，请稍后再试")} />}
      {!err && (<>
        <Sect note={`${t("共")} ${total} ${t("个产品")}`}>{t("现价表")}</Sect>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginBottom: 10 }}>
          <input value={qInput} onChange={(e) => setQInput(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") { setPage(1); setQ(qInput.trim()); } }}
            placeholder={t("搜产品名 / 编号，回车搜索")} style={{ ...inp, flex: "1 1 180px", minWidth: 0 }} />
          {[["", "全部"], ["on_sale", "在售"], ["off_shelf", "临时下架"], ["discontinued", "停售"]].map(([k, lb]) => (
            <span key={k} onClick={() => { setSt(k); setPage(1); }} style={chip(st === k)}>{t(lb)}</span>
          ))}
        </div>
        {offPending && (
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", padding: "10px 0", marginBottom: 10, borderTop: `1px solid ${LINE}`, borderBottom: `1px solid ${LINE}` }}>
            <span style={{ fontSize: 12.5, color: INK }}>{t("临时下架「")}{td(offPending.product_name || "")}{t("」· 恢复日期（可不填）")}</span>
            <input type="date" value={offPending.until} onChange={(e) => setOffPending({ ...offPending, until: e.target.value })} style={inp} />
            <Btn onClick={() => setStatus(offPending, "off_shelf", offPending.until)}>{t("确认下架")}</Btn>
            <Btn ghost onClick={() => setOffPending(null)}>{t("取消")}</Btn>
          </div>
        )}
        <div style={{ overflowX: "auto", WebkitOverflowScrolling: "touch" }}>
          <table style={{ borderCollapse: "collapse", width: "100%", minWidth: 640 }}>
            <thead><tr>
              <th style={th}>{t("产品")}</th><th style={th}>{t("规格")}</th><th style={th}>{t("品类")}</th>
              <th style={th}>{t("批发")}</th><th style={th}>{t("零售")}</th><th style={th}>{t("会员")}</th>
              {isBoss && <th style={th}>{t("出厂")}</th>}
              <th style={th}>{t("状态")}</th><th style={th}>{t("来源")}</th><th style={th}>{t("操作")}</th>
            </tr></thead>
            <tbody>
              {!items.length && (
                <tr><td colSpan={cols} style={{ ...tdS, textAlign: "center", color: INK3, whiteSpace: "normal" }}>
                  {demo || list ? t("还没有价格数据——用下面「导入价格表」，或直接对 Iris 说一句") : t("加载中…")}
                </td></tr>
              )}
              {items.map((it: any) => {
                const rx = !!it.rx;
                const cur = rx ? null : (it.current || null);   // 价格红线纵深：rx 行不读任何价格字段
                const promo = !!cur && cur.source === "promo";
                const stc = it.status === "on_sale" ? GREEN : it.status === "off_shelf" ? GOLD : RED;
                const b = busy === `st:${it.product_id}` || busy === `promo:${it.product_id}`;
                return (
                  <tr key={it.product_id} style={{ opacity: rx ? 0.6 : 1 }}>
                    <td style={tdS}>
                      <div style={{ fontWeight: 600 }}>{td(it.product_name || "") || "—"}</div>
                      <div style={{ fontSize: 12, color: INK3, fontFamily: MONO }}>{it.product_id}</div>
                    </td>
                    <td style={tdS}>{td(it.spec || "") || "—"}</td>
                    <td style={tdS}>{td(it.category || "") || "—"}</td>
                    {rx ? <td colSpan={isBoss ? 4 : 3} style={{ ...tdS, color: INK3 }}>{t("受管制品类 · 价格不显示")}</td> : (<>
                      <td style={tdS}>{priceFmt(cur?.wholesale)}</td>
                      <td style={tdS}>{priceFmt(cur?.retail)}</td>
                      <td style={tdS}>{priceFmt(cur?.vip)}</td>
                      {isBoss && <td style={tdS}>{priceFmt(cur?.factory)}</td>}
                    </>)}
                    <td style={tdS}>
                      <span style={{ color: stc, fontWeight: 600 }}>{t(PRICE_ST_LABEL[it.status] || it.status || "—")}</span>
                      {it.status === "off_shelf" && it.off_shelf_until ? <div style={{ fontSize: 12, color: INK3 }}>{t("到")} {dayOf(it.off_shelf_until)}</div> : null}
                    </td>
                    <td style={tdS}>
                      {rx ? "—" : promo
                        ? <span style={tag(GOLD)}>{t("活动至")} {dayOf(cur?.promo_until) || "—"}</span>
                        : <span style={{ color: INK3 }}>{t("正常价")}</span>}
                      {cur?.effective_from ? <div style={{ fontSize: 12, color: INK3 }}>{dayOf(cur.effective_from)} {t("起")}</div> : null}
                    </td>
                    <td style={tdS}>
                      <span onClick={() => openHist(it)} style={link}>{t("历史")}</span>
                      {!b && it.status !== "off_shelf" && it.status !== "discontinued" && <span onClick={() => setOffPending({ product_id: it.product_id, product_name: it.product_name, until: "" })} style={link}>{t("临时下架")}</span>}
                      {!b && it.status !== "on_sale" && <span onClick={() => setStatus(it, "on_sale")} style={link}>{t("恢复在售")}</span>}
                      {!b && it.status !== "discontinued" && <span onClick={() => setStatus(it, "discontinued")} style={{ ...link, color: RED }}>{t("停售")}</span>}
                      {!b && promo && <span onClick={() => cancelPromo(it)} style={link}>{t("结束活动")}</span>}
                      {b && <span style={{ fontSize: 12, color: INK3 }}>{t("处理中…")}</span>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {pages > 1 && (
          <div style={{ display: "flex", justifyContent: "center", alignItems: "center", gap: 14, marginTop: 10, fontSize: 12, color: INK2 }}>
            <span onClick={() => page > 1 && setPage(page - 1)} style={{ cursor: page > 1 ? "pointer" : "default", opacity: page > 1 ? 1 : 0.4 }}>‹ {t("上一页")}</span>
            <span>{page} / {pages}</span>
            <span onClick={() => page < pages && setPage(page + 1)} style={{ cursor: page < pages ? "pointer" : "default", opacity: page < pages ? 1 : 0.4 }}>{t("下一页")} ›</span>
          </div>
        )}
        {hist && (
          <div style={SEP}>
            <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 6 }}>
              <div style={{ fontSize: 13, fontWeight: 700, color: INK, flex: 1, minWidth: 0 }}>{t("价格历史 · ")}{td(hist.name || "")}</div>
              <span onClick={() => setHist(null)} style={{ cursor: "pointer", color: INK3, fontSize: 15 }}>✕</span>
            </div>
            {hist.err ? <Empty text={t("加载失败，收起后再点一次重试")} />
              : !hist.data ? <Empty text={t("加载中…")} />
              : hist.data.rx ? <div style={{ fontSize: 12.5, color: INK3 }}>{t("受管制品类 · 共")} {hist.data.count ?? 0} {t("条记录")}</div>
              : (<>
                {!(hist.data.items || []).length && <Empty text={t("还没有价格记录")} />}
                {(hist.data.items || []).map((h: any) => {
                  const voided = !!h.voided_at;
                  const hp = h.source === "promo" || !!h.promo_until;
                  return (
                    <div key={h.price_id} style={{ padding: "8px 0", borderBottom: `1px solid ${LINE}`, color: voided ? INK3 : INK }}>
                      <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", fontSize: 12.5 }}>
                        <span style={{ fontFamily: MONO, textDecoration: voided ? "line-through" : "none" }}>{dayOf(h.effective_from) || "—"} → {dayOf(h.effective_to) || t("至今")}</span>
                        {h.live && <span style={tag(GREEN)}>{t("生效中")}</span>}
                        {hp && <span style={tag(GOLD)}>{t("活动")}</span>}
                        {voided && <span style={tag(INK3)}>{t("已作废")}</span>}
                        {h.import_batch_id ? <span style={tag(INK3)}>{t("导入")}</span> : null}
                      </div>
                      <div style={{ fontSize: 12.5, marginTop: 3, textDecoration: voided ? "line-through" : "none" }}>
                        {t("批发")} {priceFmt(h.wholesale)} · {t("零售")} {priceFmt(h.retail)} · {t("会员")} {priceFmt(h.vip)}{isBoss && h.factory != null ? ` · ${t("出厂")} ${priceFmt(h.factory)}` : ""}
                      </div>
                      <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>
                        {person(h.changed_by) ? `${td(person(h.changed_by))} · ` : ""}{h.note ? td(h.note) : ""}{voided ? ` · ${t("作废于")} ${dayOf(h.voided_at)}` : ""}
                      </div>
                    </div>
                  );
                })}
                <Sect>{t("协议价")}</Sect>
                {!(hist.data.agreements || []).length && <Empty text={t("没有客户协议价")} />}
                {(hist.data.agreements || []).map((a: any, i: number) => (
                  <Row key={i} left={td(a.customer_name || a.customer_id || "")}
                    right={a.voided_at ? t("已作废") : priceFmt(a.agreed_price)} rcolor={a.voided_at ? INK3 : undefined}
                    sub={`${dayOf(a.valid_from) || "—"} → ${dayOf(a.valid_until) || t("长期")}${person(a.changed_by) ? ` · ${td(person(a.changed_by))}` : ""}`} />
                ))}
              </>)}
          </div>
        )}
      </>)}

      {/* 五条标准：导入 | 导出与价目表 两栏并排（窄屏自动合一栏） */}
      <TwoCol wide left={<>
      <Sect note={t("Excel / CSV · 先预览再确认 · 导错可撤销")}>{t("导入价格表")}</Sect>
      <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center" }}>
        <Btn onClick={() => fileRef.current?.click()} disabled={busy === "preview"}>{busy === "preview" ? t("读取中…") : t("选择文件导入")}</Btn>
        <span style={{ fontSize: 12.5, color: INK3 }}>{t("系统先读一遍，有问题的行在预览里标出来，确认后才真正写入")}</span>
      </div>
      {prev && (
        <div style={SEP}>
          <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 6 }}>
            <div style={{ fontSize: 13, fontWeight: 700, color: INK, flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{t("预览 · ")}{prevName}</div>
            <span onClick={() => { setPrev(null); setPrevName(""); }} style={{ cursor: "pointer", color: INK3, fontSize: 15 }}>✕</span>
          </div>
          <div style={{ fontSize: 12.5, color: INK, marginBottom: 8, lineHeight: 1.7 }}>
            {t("新增")} <b style={{ color: GREEN }}>{sum.new_products ?? 0}</b> {t("个产品、")}<b style={{ color: GOLD }}>{sum.price_rows ?? 0}</b> {t("条价格")}
            {sum.errors ? <>{t("，")}<b style={{ color: RED }}>{sum.errors}</b> {t("行有错不会导入")}</> : null}
            {sum.sensitive ? <span style={{ color: INK3 }}>{t("；")}{sum.sensitive} {t("行属受管制品类，价格不显示")}</span> : null}
          </div>
          {/* 价格导入也先查毒——结果里显示「已查毒·安全」/「未启用查毒」（旧后端没有 scan 不显示） */}
          {prev.scan ? <ScanLine items={[prev.scan]} style={{ marginBottom: 8 }} /> : null}
          <div style={{ overflowX: "auto", WebkitOverflowScrolling: "touch" }}>
            <table style={{ borderCollapse: "collapse", width: "100%", minWidth: 560 }}>
              <thead><tr>
                <th style={th}>#</th><th style={th}>{t("产品")}</th><th style={th}>{t("品类")}</th><th style={th}>{t("动作")}</th>
                <th style={th}>{t("批发")}</th><th style={th}>{t("零售")}</th><th style={th}>{t("会员")}</th>
                {isBoss && <th style={th}>{t("出厂")}</th>}
                <th style={th}>{t("生效")}</th>
              </tr></thead>
              <tbody>
                {!(prev.rows || []).length && <tr><td colSpan={isBoss ? 9 : 8} style={{ ...tdS, textAlign: "center", color: INK3 }}>{t("文件里没有读到有效行")}</td></tr>}
                {(prev.rows || []).map((r: any, i: number) => {
                  const sens = !!r.sensitive;   // 受管制品类：价格列一律「不显示」，不读数字
                  const ac = r.action === "new_product" ? GREEN : r.action === "price" ? GOLD : RED;
                  return (
                    <tr key={i}>
                      <td style={{ ...tdS, color: INK3, fontFamily: MONO }}>{r.row ?? i + 1}</td>
                      <td style={tdS}>
                        <div>{td(r.product_name || "") || "—"}</div>
                        {r.product_id ? <div style={{ fontSize: 12, color: INK3, fontFamily: MONO }}>{r.product_id}</div> : null}
                        {(r.warnings || []).length ? <div style={{ fontSize: 12.5, color: AMBER, whiteSpace: "normal", maxWidth: 260 }}>{(r.warnings || []).map((w: string) => td(w)).join("；")}</div> : null}
                      </td>
                      <td style={tdS}>{td(r.category || "") || "—"}</td>
                      <td style={tdS}><span style={tag(ac)}>{t(PRICE_ACT_LABEL[r.action] || r.action || "")}</span></td>
                      {sens ? <td colSpan={isBoss ? 4 : 3} style={{ ...tdS, color: INK3 }}>{t("不显示")}</td> : (<>
                        <td style={tdS}>{priceFmt(r.wholesale)}</td><td style={tdS}>{priceFmt(r.retail)}</td><td style={tdS}>{priceFmt(r.vip)}</td>
                        {isBoss && <td style={tdS}>{priceFmt(r.factory)}</td>}
                      </>)}
                      <td style={tdS}>{dayOf(r.effective_from) || "—"}{r.effective_to ? ` → ${dayOf(r.effective_to)}` : ""}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center", marginTop: 10 }}>
            <span style={{ fontSize: 12, color: INK2 }}>{t("统一生效日期（可不填：按表里的日期，没有就今天）")}</span>
            <input type="date" value={effFrom} onChange={(e) => setEffFrom(e.target.value)} style={inp} />
            <Btn onClick={doCommit} disabled={busy === "commit" || !((sum.new_products ?? 0) + (sum.price_rows ?? 0))}>{busy === "commit" ? t("导入中…") : t("确认导入")}</Btn>
          </div>
        </div>
      )}
      {!!(batches && batches.length) && (<>
        <Sect note={t("撤销＝作废这批价格、新建产品标停售，不删记录")}>{t("最近导入")}</Sect>
        <RecList style={QS_VARS} accent={GOLD} items={(batches || []).slice(0, 10)} ts={(b: any) => b.created_at}
          row={(b: any, i, first) => <QsRow key={b.batch_id} i={i} first={first} lead={<span className="qs-glyph"><QsIcon name="download" /></span>}
            title={td(b.filename || "") || t("价格表导入")}
            desc={`${b.rows ?? 0} ${t("行")} · ${t("新增")} ${b.inserted_products ?? 0} ${t("个产品")} / ${b.inserted_prices ?? 0} ${t("条价格")}${person(b.created_by) ? ` · ${td(person(b.created_by))}` : ""}${b.created_at ? ` · ${hm(toDate(b.created_at))}` : ""}`}
            right={b.undone_at ? <QsPill tone="off">{t("已撤销")}</QsPill>
              : <QsBtn sm kind="danger" disabled={busy === `undo:${b.batch_id}`} onClick={() => doUndo(b)}>{busy === `undo:${b.batch_id}` ? t("处理中…") : t("撤销这次导入")}</QsBtn>} />} />
      </>)}
      </>} right={<>
      <Sect>{t("导出与价目表")}</Sect>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
        <span style={{ fontSize: 12, color: INK2 }}>{t("变更记录")}</span>
        <input type="date" value={csvFrom} onChange={(e) => setCsvFrom(e.target.value)} style={inp} />
        <span style={{ fontSize: 12, color: INK3 }}>→</span>
        <input type="date" value={csvTo} onChange={(e) => setCsvTo(e.target.value)} style={inp} />
        <Btn ghost onClick={doCsv} disabled={busy === "csv"}>{busy === "csv" ? t("导出中…") : t("导出变更记录 CSV")}</Btn>
      </div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginTop: 10 }}>
        <span style={{ fontSize: 12, color: INK2 }}>{t("价目表")}</span>
        <select value={tier} onChange={(e) => setTier(e.target.value)} style={inp}>
          {["wholesale", "retail", "vip"].map((k) => <option key={k} value={k}>{t(PRICE_TIER_LABEL[k])}</option>)}
        </select>
        <Btn onClick={doPricelist} disabled={busy === "pl"}>{busy === "pl" ? t("生成中…") : t("生成价目表")}</Btn>
        {pl && (
          <span style={{ display: "inline-flex", alignItems: "center", gap: 8, fontSize: 12.5, color: INK, flexWrap: "wrap" }}>
            {t("已生成")} {pl.items_count ?? 0} {t("个产品")}{pl.excluded_rx ? ` · ${t("受管制品类")} ${pl.excluded_rx} ${t("个未列入")}` : ""}
            <Btn ghost onClick={() => askTeam(`${t("请把刚生成的价目表文件发给我：")}${pl.pdf_path || ""}`)}>{t("让团队发给我")}</Btn>
          </span>
        )}
      </div>
      </>} />
    </>
  );
}

// ── 内容中心（两壳共享组件 ContentCenter.tsx）──
// 两壳逐字节一致（test_content_center_ui_1018 锁）：只传各壳文件头的色令牌（QS_VARS/GOLD）与 toast，功能改动只改 ContentCenter.tsx。
function ContentDetail() {
  useLang();
  return <ContentCenter vars={QS_VARS} accent={GOLD} toast={toast} demo={DEMO_MODE()} />;
}
// ── 内容中心 结束 ──

const TITLES: any = {
  biz: "经营概览", sales: "销售", client: "客户", resume: "简历筛选",
  sub: "我的积分", monitor: "管理监控", staff: "员工与权限", system: "系统运行",
  cost: "成本与用量", prices: "价格管理", content: "内容中心",
};

const DETAIL: any = {
  biz: <BizDetail />,
  sales: <SalesDetail />,
  client: <ClientDetail />,
  resume: <ResumeDetail />,
  sub: <SubDetail />,
  monitor: <MonitorDetail />,
  staff: <StaffDetail />,
  system: <SystemDetail />,
  cost: <CostDetail />,
  prices: <PricesDetail />,
  content: <ContentDetail />,
};

export default function ModuleDetail({ moduleKey, onClose, onAsk }: any) {
  useLang();
  useCurrency();   // E4-2：读到企业本币 / 老板改了 → 整个面板重渲染
  const { isMobile } = useResponsive();
  const demo = DEMO_MODE();  // 未连后端/未登录=演示版才显示「演示数据」徽标；真实租户不显示（空数据也是真的）
  const [toastMsg, setToastMsg] = useState("");
  useEffect(() => {
    // toast 改队列——原单槽 2.6s 互相顶掉，重扫/提炼时后端特意带回的核对提醒只剩最后一条
    const _q: string[] = []; let _showing = false;
    const _shift = () => {
      if (!_q.length) { _showing = false; setToastMsg(""); return; }
      _showing = true; setToastMsg(_q.shift()!); setTimeout(_shift, 2200);
    };
    _toast = (m: string) => { _q.push(m); if (_q.length > 6) _q.shift(); if (!_showing) _shift(); };
    _ask = (t: string) => { onClose?.(); onAsk?.(t); };
    return () => { _toast = null; _ask = null; };
  }, [onAsk, onClose]);
  if (!moduleKey) return null;
  return (
    <div onClick={onClose} style={{ position: "fixed", inset: 0, zIndex: 20, display: "flex",
      alignItems: isMobile ? "stretch" : "center", justifyContent: "center", padding: isMobile ? 0 : 24, pointerEvents: "auto",
      background: "rgba(8,5,3,0.5)", backdropFilter: "blur(8px)", WebkitBackdropFilter: "blur(8px)",
      animation: `fadeIn .25s ${EASE} both` }}>
      <div onClick={(e) => e.stopPropagation()} style={{ width: isMobile ? "100%" : "min(680px, 94vw)", maxHeight: isMobile ? "100%" : "86vh", overflowY: "auto",
        WebkitOverflowScrolling: "touch", boxSizing: "border-box",
        padding: isMobile ? "calc(16px + env(safe-area-inset-top)) 16px calc(22px + env(safe-area-inset-bottom))" : "26px 30px 28px",
        background: "rgba(245,239,231,0.94)", backdropFilter: "blur(30px) saturate(1.3)", WebkitBackdropFilter: "blur(30px) saturate(1.3)",
        border: isMobile ? "none" : "1px solid rgba(255,255,255,0.6)", borderRadius: isMobile ? 0 : 26,
        boxShadow: "0 40px 100px rgba(0,0,0,.5), inset 0 1px 0 rgba(255,255,255,0.7)",
        animation: isMobile ? `fadeIn .25s ${EASE} both` : `detailIn .35s ${EASE} both` }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", marginBottom: 8 }}>
          <div>
            <div style={{ fontFamily: SERIF, fontSize: 11, letterSpacing: 2, color: INK3 }}>{t("Lucia")}</div>
            <div style={{ fontFamily: SERIF, fontSize: 26, fontWeight: 600, color: INK }}>{t(TITLES[moduleKey])}{demo && <span style={{ fontSize: 12, color: INK3, marginLeft: 10, fontFamily: SANS, fontWeight: 400 }}>· {t("演示数据")}</span>}</div>
          </div>
          <button onClick={onClose} style={{ width: 36, height: 36, borderRadius: 999, cursor: "pointer",
            border: `1px solid ${LINE}`, background: "rgba(255,255,255,0.5)", color: INK, fontSize: 15 }}>✕</button>
        </div>
        {DETAIL[moduleKey]}
      </div>
      {toastMsg && (
        <div style={{ position: "fixed", left: "50%", bottom: "8vh", transform: "translateX(-50%)", zIndex: 30, maxWidth: "86vw",
          background: "rgba(34,20,12,.94)", color: "#f3e6d4", fontSize: 13, fontFamily: SANS, padding: "11px 18px", borderRadius: 999,
          border: "1px solid rgba(255,184,104,.3)", boxShadow: "0 12px 36px rgba(0,0,0,.5)", animation: `toastIn .3s ${EASE} both` }}>
          {toastMsg}
        </div>
      )}
      <style>{`
        @keyframes fadeIn { from { opacity:0 } to { opacity:1 } }
        @keyframes toastIn { from { opacity:0; transform: translate(-50%, 10px) } to { opacity:1; transform: translate(-50%, 0) } }
        @keyframes detailIn { from { opacity:0; transform: scale(.96) translateY(12px) } to { opacity:1; transform: none } }
        @keyframes shimmer { 0% { transform: translateX(-100%) } 55%,100% { transform: translateX(280%) } }
      `}</style>
    </div>
  );
}
