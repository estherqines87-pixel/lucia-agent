// ============================================================
// 2.0 对话中枢（正式版·重构）
//   视觉 = ?intropreview 原型的 Claude 式对话页（紫韵白 Liquid Glass）；
//   功能 = ChatHub 同一套真实链路：askMulti SSE(流式 snap/多任务 plan/task_done)、
//   附件上传多模态、whisper 语音、会话本地持久化 + 云同步(墓碑防复活)——
//   存储键与 ChatHub 完全一致(qk_convs_*)，新旧外壳历史互通。
//   演示态(未连后端/未登录) → 示例回复并明确标注；真实态失败诚实报错，绝不假装。
// ============================================================
import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { api, hasBackend, isLoggedIn } from "./api";
import { reportUiError } from "./uiError";   // 界面出错的位置与类型（不带任何对话内容）
import { getLang, setLang, t, td, tf, tKnown, useLang, tn } from "./i18n";
import { isLang } from "./i18n_langs";
import { uiConfirm } from "./confirm";
import { FxThink } from "./fx";
import ThinkIsland from "./ThinkIsland";
import { StepSummary, StepTrail, applyProgress, finalizeSteps, lastStepOf, stepText, type Step } from "./StepTrail";   // 对话进度一步步显示
import SideGlide, { type NavInfo } from "./SideGlide";
import { dayLabel } from "./listKit";
import AgentPixel from "./AgentPixel";   // AI 同事像素动态头像
import { anyKept, openUploadVault } from "./UploadVault";   // 对话上传原件加密留存 7 天
import { ScanLine, scanKeep } from "./ScanBadge";   // 附件先查毒，气泡下显示「已查毒·安全」/「未启用查毒」
import { fitSyncPayload, liteConvs } from "./chatAtts";   // 保存对话：附件只剥 base64 留引用、步骤保留（与旧版外壳同一份）
import { mergeInbox } from "./chatInbox";   // 批准后自动续办的结果由服务器追加进原会话（与旧版外壳同一份）
import { RefAtt } from "./OutputFile";   // 翻回旧对话按引用取回同事生成的文件
import AiNote from "./AiNote";   // 输入框下面一行「AI 同事可能会出错，重要信息请核对。」
import { BigUploads, DropVeil, useChatAttach } from "./chatAttach";   // 拖放 / 粘贴 / 大文件分片共用一条上传路
import SpeakButton, { AutoSpeakToggle, useAutoSpeak } from "./SpeakButton";   // 朗读 / 开车模式

type Msg = {
  role: "user" | "ai"; agent?: string; text: string;
  atts?: any[];     // 同事生成的文件：当场带 base64 内联；保存进历史 / 云同步时只留引用 ref（见 chatAtts）
  kind?: "tasks"; tid?: string;
  tasks?: { i: number; k: string; name: string; task: string; status: "run" | "done" | "fail" }[];
  files?: string[];
  kept?: boolean;   // 这条消息带的附件原件已加密留存 7 天（气泡下一句不打扰的提示）
  scans?: any[];    // 附件查毒结果（精简·ScanBadge.scanKeep）
  plan?: boolean;   // 「先出方案」这一轮的方案回复（最后一条下面出「按方案执行 / 修改方案」）
  acts?: Act[];     // 对话里控制系统：确认卡 / 打开按钮 / 已生效的界面切换（后端 sys_actions_api）
  steps?: Step[];   // 这条回答用了哪几步（随本机历史与云同步保存·翻回旧对话「用了 N 步」照样能点开）
  resume?: { t: number };   // 这一轮是审批单 #t 批准后系统自动续办的（服务器追加进来的·见 chatInbox）
  sid?: string;             // E7-3 服务器追加的那一条的编号（并会话时去重）
};
// 对话里控制系统：同事提出的系统操作。confirm=人点「确认」才由前端调确认接口执行（不经 AI）；open=本人办·直达按钮；
// client=界面语言这类本机设置·收到即生效
type Act = {
  id: string; kind: "confirm" | "open" | "client"; title: string; lines?: string[]; target?: string;
  effect?: { lang?: string }; expires_at?: number; st?: "done" | "cancelled" | "failed" | "busy"; note?: string;
};
type Conv = { id: string; title: string; agent?: string | null; msgs: Msg[]; updated: number };

// ── 会话持久化 + 云同步（与 ChatHub 同键同格式·新旧外壳互通）──
const convsKey = () => { try { return `qk_convs_${localStorage.getItem("qk_account") || "anon"}`; } catch { return "qk_convs_anon"; } };
const loadConvs = (): Conv[] => {
  try {
    const raw = JSON.parse(localStorage.getItem(convsKey()) || "[]");
    if (!Array.isArray(raw)) return [];
    return raw.filter((c: any) => c && c.id != null).map((c: any) => ({
      id: c.id, title: c.title || "新对话", agent: c.agent || "team",
      msgs: (Array.isArray(c.msgs) ? c.msgs : []).map((m: any) =>
        m?.tasks ? { ...m, tasks: m.tasks.map((tk: any) => tk.status === "run" ? { ...tk, status: "fail" } : tk) } : m),
      updated: c.updated || 0,
    }));
  } catch { return []; }
};
const saveConvs = (cs: Conv[]) => {
  try {
    localStorage.setItem(convsKey(), JSON.stringify(liteConvs(cs)));   // 附件只剥 base64 留引用·步骤保留
  } catch { /* 隐私模式/超限 */ }
};
const sanitizeConv = (c: any): Conv => ({
  id: c.id, title: c.title || "新对话", agent: c.agent || "team",
  msgs: (Array.isArray(c.msgs) ? c.msgs : []).map((m: any) =>
    m?.tasks ? { ...m, tasks: m.tasks.map((tk: any) => (tk.status === "run" ? { ...tk, status: "fail" } : tk)) } : m),
  updated: c.updated || 0,
});
type Tombs = Record<string, number>;
const delsKey = () => { try { return `qk_convdels_${localStorage.getItem("qk_account") || "anon"}`; } catch { return "qk_convdels_anon"; } };
const loadDels = (): Tombs => { try { const d = JSON.parse(localStorage.getItem(delsKey()) || "{}"); return d && typeof d === "object" ? d : {}; } catch { return {}; } };
const saveDels = (d: Tombs) => { try { localStorage.setItem(delsKey(), JSON.stringify(d)); } catch { /* ignore */ } };
const pruneDels = (d: Tombs): Tombs => {
  const cutoff = Date.now() - 180 * 86400_000;
  return Object.fromEntries(
    Object.entries(d).filter(([, ts]) => ts > cutoff)
      .sort((a, b) => b[1] - a[1]).slice(0, 500));
};
const mergeConvs = (local: Conv[], remote: any[], dels: Tombs = {}): Conv[] => {
  const byId = new Map<string, Conv>();
  [...remote.filter((c) => c && c.id != null).map(sanitizeConv), ...local].forEach((c) => {
    if ((dels[c.id] || 0) >= (c.updated || 0)) return;
    const prev = byId.get(c.id);
    if (!prev || (c.updated || 0) >= (prev.updated || 0)) byId.set(c.id, c);
  });
  return [...byId.values()].sort((a, b) => (b.updated || 0) - (a.updated || 0)).slice(0, 50);
};
// 云同步体积闸（1.6MB·UTF-8 字节）与逐级瘦身：chatAtts.fitSyncPayload（新旧两个外壳共用）
let _cid = 0;
const newId = () => `c${Date.now().toString(36)}${(_cid++).toString(36)}`;
const fmtTime = (ts: number) => { const d = new Date(ts); const p = (n: number) => `${n}`.padStart(2, "0"); return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`; };

// AI 团队（6 人口径·含 Esther）；team=全员（Nova 自动分诊）
const AGENTS: Array<[string, string, string]> = [
  ["nova", "Nova", "中控"], ["aria", "Aria", "销售"], ["iris", "Iris", "客户"],
  ["atlas", "Atlas", "经营"], ["anan", "Ann", "客服"], ["mi", "Esther", "私人秘书"]];
const AGENT_NAME: Record<string, string> = Object.fromEntries(AGENTS.map(([k, n, r]) => [k, `${n} · ${r}`]));
// 会话栏悬停预览卡里「这位同事做什么」（与左侧导航同款弹出卡）
const AGENT_DESC: Record<string, string> = {
  nova: "听懂你的话，拆成任务分给合适的同事；碰钱、碰合规的事先把关",
  aria: "报价单、合同、销售话术与产品资料",
  iris: "客户档案、分级、跟进提醒与价格管理",
  atlas: "营收、订单、库存与经营报表",
  anan: "在网页和渠道里回答客户咨询，复杂问题转人工",
  mi: "替你转达团队、汇总各位同事的进展",
};
const hhmm = (ts: number) => { const d = new Date(ts); return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`; };
// 在线状态呼吸灯（在线=紫光晕·离线=红·参照旧版 ChatHub glow 节奏）
const DOT_ON: CSSProperties = { width: 8, height: 8, borderRadius: "50%", flex: "0 0 auto",
  background: "radial-gradient(circle at 35% 30%, #d6c7fb, #8b5cf6 75%)", animation: "qkGlowP 2.6s ease-in-out infinite" };
const DOT_OFF: CSSProperties = { width: 8, height: 8, borderRadius: "50%", flex: "0 0 auto",
  background: "radial-gradient(circle at 35% 30%, #f5b5b2, #e5484d 75%)", animation: "qkGlowR 2.6s ease-in-out infinite" };
const route = (text: string): string => {
  if (/报价|合同|话术|产品|组合|价格/.test(text)) return "aria";
  if (/跟进|客户|回访|复购|画像/.test(text)) return "iris";
  if (/经营|库存|报表|业绩|补货|复盘|数据/.test(text)) return "atlas";
  if (/客服|咨询|售后/.test(text)) return "anan";
  if (/日程|提醒|安排|会议|秘书/.test(text)) return "mi";
  return "nova";
};
// 互译（原「翻译」只有中英·且同时开着「先出方案」会被静默盖掉）：中英 / 中马二选一，与先出方案互斥
const TRANS_PREFIX: Record<string, string> = {
  en: "把下面内容在中文和英文之间互译（中文译成英文，英文译成中文），保留原意与格式，只输出译文：",
  ms: "把下面内容在中文和马来语之间互译（中文译成马来语，马来语译成中文），保留原意与格式，只输出译文：",
};
const TRANS_LABEL: Record<string, string> = { en: "中英互译", ms: "中马互译" };
const PLAN_TIP = "开启后 AI 只列执行方案、不改动任何数据；你点「按方案执行」才真正去办";

const DEMO_REPLY: Record<string, string> = {
  aria: "好的老板，我这就生成规范报价单（含税率·有效期·合规备注），稍后发您确认。",
  iris: "收到，我列出待跟进客户和上次沟通记录，并把回访提醒排进日程。",
  atlas: "马上为您汇总成交·新客·复购与库存预警，一屏看清，可一键导出。",
  anan: "好的，我来对接客户问询并按知识库专业作答。",
  mi: "明白，我帮您把日程和待办安排好，到点提醒。",
  nova: "好的，我先理解需求，再把这件事分派给对口的 AI 同事处理。",
};

// ── 轻量 markdown（表格/加粗/链接）·紫韵浅色版；零 dangerouslySetInnerHTML ──
export function MdInline({ s, T }: { s: string; T: any }) {
  const parts: any[] = [];
  let rest = s, key = 0;
  const re = /\*\*([^*]+)\*\*|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/;
  for (;;) {
    const m = rest.match(re);
    if (!m || m.index === undefined) { if (rest) parts.push(rest); break; }
    if (m.index > 0) parts.push(rest.slice(0, m.index));
    if (m[1] !== undefined) parts.push(<b key={key++} style={{ color: T.ink }}>{m[1]}</b>);
    else parts.push(<a key={key++} href={m[3]} target="_blank" rel="noreferrer" style={{ color: T.acc }}>{m[2]}</a>);
    rest = rest.slice(m.index + m[0].length);
    if (!rest) break;
  }
  return <>{parts}</>;
}
export function MdText({ text, T }: { text: string; T: any }) {
  const lines = String(text || "").split("\n");
  const out: any[] = [];
  let i = 0, key = 0;
  while (i < lines.length) {
    const ln = lines[i];
    if (ln.trim().startsWith("|") && ln.trim().length > 2) {
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        const cells = lines[i].trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
        if (!cells.every((c) => /^:?-{2,}:?$/.test(c))) rows.push(cells);
        i++;
      }
      out.push(
        <div key={key++} style={{ overflowX: "auto", margin: "6px 0" }}>
          <table style={{ borderCollapse: "collapse", fontSize: 13.5 }}>
            <tbody>{rows.map((r, ri) => (
              <tr key={ri}>{r.map((c, ci) => (
                <td key={ci} style={{ border: T.rowLine.replace("1px solid ", "1px solid "), borderStyle: "solid", borderWidth: 1,
                  borderColor: T.rowLine.split("solid ")[1] || "#ececef", padding: "5px 10px",
                  color: ri === 0 ? T.ink : T.body, fontWeight: ri === 0 ? 600 : 400, whiteSpace: "nowrap" }}><MdInline s={c} T={T} /></td>
              ))}</tr>
            ))}</tbody>
          </table>
        </div>
      );
      continue;
    }
    // #标题 / - 列表 也渲染（深研/报告类回复满屏 ## 原文=「代码的文本格式」）
    const h = /^(#{1,4})\s+(.+)$/.exec(ln.trim());
    if (h) {
      out.push(<div key={key++} style={{ fontWeight: 700, fontSize: h[1].length <= 2 ? 15 : 14,
        color: T.ink, margin: "12px 0 4px" }}><MdInline s={h[2]} T={T} /></div>);
      i++; continue;
    }
    const li = /^[-·•]\s+(.+)$/.exec(ln.trim());
    if (li) {
      out.push(<div key={key++} style={{ display: "flex", gap: 8, margin: "2px 0" }}>
        <span style={{ color: T.acc, flex: "0 0 auto" }}>·</span>
        <span style={{ flex: 1 }}><MdInline s={li[1]} T={T} /></span></div>);
      i++; continue;
    }
    out.push(ln.trim()
      ? <div key={key++}><MdInline s={ln} T={T} /></div>
      : <div key={key++} style={{ height: 8 }} />);
    i++;
  }
  return <>{out}</>;
}
// AI 生成物：图片内联、文档下载（base64 data URI·与 ChatHub 同协议）；翻回旧对话时附件只剩引用（没有 base64）→ RefAtt
// 按引用找服务器取回（过期 / 删了 → 一行灰字）
export function MsgAtts({ atts, T }: { atts?: any[]; T: any }) {
  const list = Array.isArray(atts) ? atts : [];
  const [lightbox, setLightbox] = useState<{ src: string; name: string } | null>(null);
  if (!list.length) return null;
  return (
    <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginTop: 8 }}>
      {lightbox && (
        <div onClick={() => setLightbox(null)} style={{ position: "fixed", inset: 0, zIndex: 90,
          background: "rgba(0,0,0,.78)", display: "flex", alignItems: "center", justifyContent: "center",
          padding: 24, cursor: "zoom-out" }}>
          <img src={lightbox.src} alt={lightbox.name} style={{ maxWidth: "92vw", maxHeight: "88vh", borderRadius: 12 }} />
          <a href={lightbox.src} download={lightbox.name} onClick={(e) => e.stopPropagation()}
            style={{ position: "fixed", bottom: 22, right: 26, color: "#fff", fontSize: 13,
              background: "rgba(255,255,255,.16)", padding: "8px 16px", borderRadius: 999, textDecoration: "none" }}>⇩ {t("下载")}</a>
        </div>
      )}
      {list.map((a: any, i: number) => {
        const src = a?.b64 ? `data:${a.mime || "application/octet-stream"};base64,${a.b64}` : "";
        const name = String(a?.name || "文件");
        const isImg = String(a?.mime || "").startsWith("image/") && src;
        if (!src && a?.ref) {
          return <RefAtt key={i} att={a}
            chip={{ fontSize: 13, color: T.ink3, background: T.chipBg, border: T.chipBd, borderRadius: 10, padding: "6px 10px" }}
            link={{ fontSize: 13.8, color: T.acc, background: T.accSoft, border: `1px solid ${T.acc}33`, borderRadius: 10, padding: "8px 12px", display: "inline-flex", alignItems: "center", gap: 6 }}
            img={{ maxWidth: 260, maxHeight: 300, borderRadius: 12, border: T.chipBd, display: "block" }}
            sub={{ color: T.ink3, fontSize: 12 }}
            onOpen={(u, n) => setLightbox({ src: u, name: n })} />;
        }
        if (a?.too_large || !src) {
          return <span key={i} style={{ fontSize: 13, color: T.ink3, background: T.chipBg, border: T.chipBd, borderRadius: 10, padding: "6px 10px" }}>📎 {name}{a?.too_large ? `（${t("文件较大，请在飞书查看")}）` : ""}</span>;
        }
        if (isImg) {
          // 点图=放大预览（原来点击即下载「发了张图却看不大」）；预览层里另给下载
          return <span key={i} style={{ display: "inline-block" }}>
            <img src={src} alt={name} title={name} onClick={() => setLightbox({ src, name })}
              style={{ maxWidth: 260, maxHeight: 300, borderRadius: 12, border: T.chipBd, cursor: "zoom-in", display: "block" }} />
          </span>;
        }
        if (String(a?.mime || "").startsWith("audio/")) {
          // 语音能回放核对转写（原来全前端 0 个 audio 元素）
          return <span key={i} style={{ display: "inline-flex", alignItems: "center", gap: 8, background: T.chipBg, border: T.chipBd, borderRadius: 10, padding: "6px 10px" }}>
            <audio controls src={src} style={{ height: 32, maxWidth: 240 }} />
            <a href={src} download={name} style={{ fontSize: 12, color: T.acc, textDecoration: "none" }}>{t("下载")}</a>
          </span>;
        }
        return <a key={i} href={src} download={name} style={{ fontSize: 13.8, color: T.acc, background: T.accSoft, border: `1px solid ${T.acc}33`, borderRadius: 10, padding: "8px 12px", textDecoration: "none", display: "inline-flex", alignItems: "center", gap: 6 }}>📎 {name} <span style={{ color: T.ink3, fontSize: 12 }}>{t("下载")}</span></a>;
      })}
    </div>
  );
}

// 减法：浅色附件标记=线条回形针（彩色 📎 只留深色）
const Clip = ({ dark }: { dark: boolean }) => dark ? <>📎</> : (
  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"
    style={{ flex: "0 0 auto", verticalAlign: "-1px" }}><path d="m21 11-8.6 8.6a5 5 0 0 1-7-7L14 4a3.3 3.3 0 0 1 4.7 4.7l-8.5 8.5a1.7 1.7 0 0 1-2.4-2.4L15.6 7" /></svg>);
// 全技能示例池（Dashboard 补全批）：覆盖六位 AI 同事全部对话技能，空态每次随机展示 5 条+可换一批——客户不翻手册也能撞见
// 没用过的本事。
const SUGGEST_POOL: Array<[string, string]> = [
  ["📄", "帮我给客户出一张规范报价单"], ["💬", "帮我写一段推广话术"],
  ["📊", "看看本月经营情况怎么样"], ["🗂", "本周该回访哪些客户"],
  ["⚡", "同时安排：Aria 出报价 · Iris 发跟进 · Atlas 更新台账"],
  ["🏭", "批量写文案：给这个月的三个主推产品各出一篇公众号文章和朋友圈短文"],
  ["📑", "帮我起草一份销售合同"], ["🎁", "给这个客户做一套组合方案"],
  ["🖼", "给新品做一张产品宣传图"], ["📽", "做一份产品营销演示 PPT"],
  ["🧾", "做这个月的月结"], ["🧮", "对一下这个月的账"],
  ["📦", "做一次库存分析，给出补货建议"], ["📈", "出一份本周周期报表"],
  ["💡", "给我一些经营建议"], ["🔭", "做一轮市场观察，汇报机会池和竞品动态"],
  ["✉️", "给最近三个跟进中的客户各写一封跟进邮件"], ["📇", "记录一条销售线索"],
  ["🧲", "按理想客户画像给现有客户分个级，谁最值得重点跟"],
  ["🗓", "帮我安排下周的客户拜访"], ["👑", "出一份 VIP 客户关怀简报"],
  ["🕳", "查查有哪些客户跟进断档了"], ["🧠", "研究一下这个行业最近的趋势"],
  ["📋", "给我来份今天的经营晨报"], ["🗞", "给我本周经营小结"],
  ["🤝", "召集大家开个会，各自汇报进展，汇总一份纪要给我"],
  ["📁", "启动一个新客户开发流程"], ["🚚", "启动一个项目交付流程"],
  ["🔍", "启动一轮市场调研流程"], ["📊", "查一下各项目进度"],
  ["📃", "帮我筛一批简历"], ["🌐", "把这段话翻译成英文"],
];

export default function LiquidChat({ T, dark, glassPill, ToolIcon, MiniOrbit, demo, isOnline, callName, points, goPage, openTarget, pendingAsk, onAsked, pendingConv, onConvOpened }: {
  T: any; dark: boolean; glassPill: CSSProperties; ToolIcon: any; MiniOrbit: any;
  demo: boolean; isOnline: (k: string) => boolean; callName: string; points: string;
  goPage: (p: string) => void; pendingAsk?: string | null; onAsked?: () => void;
  openTarget?: (target: string) => void;   // 对话里控制系统：「打开」按钮（页面名 / @pw / @profile:分区）
  pendingConv?: { id: string; title: string; msgs: Array<{ role: string; text: string }> } | null;
  onConvOpened?: () => void;
}) {
  useLang();
  const [q, setQ] = useState("");
  const [convs, setConvs] = useState<Conv[]>(loadConvs);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [typing, setTyping] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);   // null=团队（Nova 分诊）
  const [agentMenu, setAgentMenu] = useState(false);
  const [side, setSide] = useState(false);
  const convBox = useRef<HTMLDivElement>(null);   // 会话栏：滑动高光 + 悬停预览卡（SideGlide 宿主）
  const [convQ, setConvQ] = useState("");
  const [confirmMode, setConfirmMode] = useState(false);   // 先出方案（后端 plan_only·工具闸代码强制·本轮不动数据）
  const [transMode, setTransMode] = useState<"" | "en" | "ms">("");   // 互译：中英 / 中马
  const [transMenu, setTransMenu] = useState(false);
  const [revise, setRevise] = useState("");
  // 对话进度：正在办的这一轮的步骤（只在这一轮所属会话里显示·不持久化→刷新 / 切会话不残留）
  const [live, setLive] = useState<{ cid: string; tid: string; steps: Step[] } | null>(null);
  const [think, setThink] = useState<{ prev: string; cur: string } | null>(null);   // 思考胶囊：只放真实信号（分诊/完成帧）               // 正在修改的上一版方案原文
  const convInput = useRef<HTMLInputElement>(null);
  const togglePlan = () => { setConfirmMode((v) => { if (!v) setTransMode(""); return !v; }); };
  const pickTrans = (k: "" | "en" | "ms") => { setTransMode(k); if (k) { setConfirmMode(false); setRevise(""); } setTransMenu(false); };
  const [pend, setPend] = useState<any[]>([]);
  const [rec, setRec] = useState(false);
  const [micHint, setMicHint] = useState("");
  // 空态示例：从全技能池随机抽 5 条（会话内稳定·「换一批」重抽）——让 30+ 项技能都有露脸机会
  const [sugBatch, setSugBatch] = useState(0);
  const sugs = useMemo(() => {
    const a = [...SUGGEST_POOL];
    for (let i = a.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; }
    return a.slice(0, 5);
  }, [sugBatch]);
  const fileRef = useRef<HTMLInputElement>(null);
  const recRef = useRef<any>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const inflightId = useRef<string | null>(null);
  const alive = useRef(true);
  const hintTimer = useRef<any>(null);

  const active = convs.find((c) => c.id === activeId) || null;
  const msgs = active?.msgs || [];
  useAutoSpeak(msgs, activeId);   // 开车模式：新回复写完自动朗读（只在这台设备上开）·修复 ：带会话编号，切会话不念旧回答
  // 对话里控制系统：卡片状态写回会话（本机持久化·刷新后仍看得到「已确认/已取消」）
  const patchAct = (id: string, patch: Partial<Act>) => setConvs((cs) => cs.map((c) => c.id !== activeId ? c : {
    ...c, msgs: c.msgs.map((m) => m.acts ? { ...m, acts: m.acts.map((a) => a.id === id ? { ...a, ...patch } : a) } : m) }));
  const confirmAct = async (a: Act) => {
    if (a.st) return;
    patchAct(a.id, { st: "busy" });
    try {
      await api.sysActionConfirm(a.id);
      patchAct(a.id, { st: "done", note: t("已生效") });
    } catch (e: any) {
      const msg = e?.status === 410 ? t("这张确认卡已过期，请在对话里再说一次。") : td(e?.detail || t("没办成，请稍后重试"));
      patchAct(a.id, { st: e?.status === 410 ? "failed" : undefined, note: msg });
    }
  };
  const cancelAct = async (a: Act) => {
    if (a.st) return;
    patchAct(a.id, { st: "cancelled", note: t("已取消") });
    try { await api.sysActionCancel(a.id); } catch { /* 取消失败无害：卡片 10 分钟后自动过期 */ }
  };
  const openAct = (a: Act) => { if (a.target) (openTarget ? openTarget(a.target) : goPage(a.target)); };
  const inChat = !!(activeId && (msgs.length || typing));
  const hint = (m: string, ms = 4000) => { setMicHint(m); if (hintTimer.current) clearTimeout(hintTimer.current); if (ms) hintTimer.current = setTimeout(() => { if (alive.current) setMicHint((h) => (h === m ? "" : h)); }, ms); };

  useEffect(() => { const t0 = setTimeout(() => saveConvs(convs), 400); return () => clearTimeout(t0); }, [convs]);
  const lastLen = msgs.length ? String(msgs[msgs.length - 1]?.text || "").length : 0;   // 流式快照也跟滚
  useEffect(() => { scroller.current?.scrollTo({ top: 1e6, behavior: "smooth" }); }, [msgs.length, typing, lastLen]);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; try { recRef.current?.stop?.(); } catch { /* ignore */ } if (hintTimer.current) clearTimeout(hintTimer.current); };
  }, []);
  // 云同步（与 ChatHub 同协议·墓碑防复活）
  const cloudPulled = useRef(false);
  const delsRef = useRef<Tombs | null>(null);
  const getDels = (): Tombs => (delsRef.current ??= loadDels());
  const [pullDone, setPullDone] = useState(!hasBackend());
  useEffect(() => {
    if (cloudPulled.current || !hasBackend()) return;
    cloudPulled.current = true;
    let dead = false;
    let timer = 0;
    const attempt = () => api.convsPull().then((r: any) => {
      if (dead) return;
      if (!r?.data) { if (r?.inbox) setConvs((cs) => mergeInbox(cs, r.inbox, getDels())); setPullDone(true); return; }
      try {
        const parsed = JSON.parse(r.data);
        const remote: any[] = Array.isArray(parsed) ? parsed : (parsed?.convs || []);
        const remoteDels: Tombs = Array.isArray(parsed) ? {} : (parsed?.dels || {});
        const dl = getDels();
        Object.entries(remoteDels).forEach(([id, ts]) => { if ((dl[id] || 0) < (ts as number)) dl[id] = ts as number; });
        saveDels(dl);
        setConvs((cs) => mergeInbox(mergeConvs(cs, remote, dl), r?.inbox, dl));   // E7-3：服务器追加的续办结果一并并进去
      } catch { /* 坏数据忽略 */ }
      setPullDone(true);
    }).catch(() => {
      // 原来一次失败=本会话永不重试（pullDone 恒 false → push 整会话锁死，当天新对话静默不进云端）。改 30s 退避重试直到拉成；
      // push 仍等 pull 成功，绝不拿残缺本地覆盖云端。
      if (!dead) timer = window.setTimeout(attempt, 30000);
    });
    attempt();
    return () => { dead = true; window.clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    if (!hasBackend() || !pullDone) return;
    if (!convs.length && !Object.keys(getDels()).length) return;
    const t0 = setTimeout(() => {
      try {
        delsRef.current = pruneDels(getDels());
        api.convsPush(fitSyncPayload(convs, getDels()), Date.now()).catch(() => { /* 静默 */ });
      } catch { /* ignore */ }
    }, 2000);
    return () => clearTimeout(t0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [convs, pullDone]);
  // 审批单批准后系统自动续办的结果由服务器追加进原会话——收到新通知（续办结果的回执就是一条通知）/ 窗口回到前台时轻量拉一
  // 次（只拉这几条·不拉整份快照），并进对应会话；删过的会话不复活、同一条不会并两次（chatInbox.mergeInbox）
  useEffect(() => {
    if (!hasBackend()) return;
    let lastFocus = 0;
    const pullInbox = () => {
      if (!isLoggedIn()) return;
      api.convsInbox().then((r: any) => {
        if (alive.current && Array.isArray(r?.inbox) && r.inbox.length) setConvs((cs) => mergeInbox(cs, r.inbox, getDels()));
      }).catch(() => { /* 拉不到下次再拉 */ });
    };
    const onFocus = () => { if (Date.now() - lastFocus > 15000) { lastFocus = Date.now(); pullInbox(); } };
    window.addEventListener("qk-notify-new", pullInbox);
    window.addEventListener("focus", onFocus);
    return () => { window.removeEventListener("qk-notify-new", pullInbox); window.removeEventListener("focus", onFocus); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 附件：真传后端识别成多模态块，随下一条消息带走。「+」选文件 / 拖进对话区 / 粘贴 共用一条路（chatAttach）
  const { uploading, dragging, addFiles: doUpload, dropBind, onPaste, bigs, cancelBig, resumeBig } = useChatAttach({
    demo, conv: () => activeId || inflightId.current || undefined,
    onItems: (items) => setPend((p) => [...p, ...items]), hint,
  });
  // 语音：录音 → 后端 whisper 转写（桌面/网页统一，Web Speech 在 Electron 不可用）
  const recVoice = async () => {
    if (demo) { hint(t("演示模式暂不支持语音，请登录后使用")); return; }
    if (rec) { try { recRef.current?.stop?.(); } catch { /* ignore */ } return; }
    let stream: MediaStream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
    catch { hint(t("麦克风被禁用——请在系统/应用设置里允许麦克风权限后重试")); return; }
    let mr: MediaRecorder;
    try { mr = new MediaRecorder(stream); }
    catch { stream.getTracks().forEach((tk) => tk.stop()); hint(t("录音初始化失败，请重试")); return; }
    const chunks: BlobPart[] = [];
    recRef.current = mr;
    mr.ondataavailable = (e: any) => { if (e.data?.size) chunks.push(e.data); };
    mr.onstart = () => { if (!alive.current) return; setRec(true); hint(t("🎙 正在录音，再点一下麦克风结束"), 0); };
    mr.onstop = async () => {
      setRec(false); recRef.current = null;
      try { stream.getTracks().forEach((tk) => tk.stop()); } catch { /* ignore */ }
      if (!alive.current) return;
      hint(t("转写中…"), 0);
      try {
        const blob = new Blob(chunks, { type: mr.mimeType || "audio/webm" });
        const text = await api.transcribe(blob);
        if (text) { setQ((prev) => (prev ? prev + " " : "") + text); setMicHint(""); }
        else hint(t("没听清，请再说一次"));
      } catch { hint(t("语音转写暂时不可用，请打字或稍后再试")); }
    };
    try { mr.start(); } catch { hint(t("录音启动失败，请重试")); }
  };

  const shownNext = useRef("");   // 按钮转交的指令：气泡显示的译文（见下方 pendingAsk）
  // opts.files：这一轮随消息带走的附件由调用方给（「最近 7 天上传的文件」重新读取）——不动输入框与待发附件
  const send = async (override?: string, agentLock?: string, opts?: { plan?: boolean; shown?: string; files?: any[] }) => {
    let text = (override ?? q).trim();
    const files = opts?.files ?? pend;
    if (!text && !files.length) return;
    if (uploading) { hint(t("附件解析中，稍等片刻再发送")); return; }
    // 模式：先出方案=后端 plan_only（本轮只放行查询类工具·代码强制）；互译=交给 AI 翻译而不是去办
    const raw = text;
    const planOnly = opts ? !!opts.plan : (confirmMode && !transMode);
    if (!opts && text && transMode) text = `${TRANS_PREFIX[transMode]}\n${text}`;
    else if (!opts && text && planOnly && revise) text = `上一版方案：\n${revise}\n\n修改意见：${text}`;
    if (!opts) setRevise("");
    if (!opts?.files) { setQ(""); setPend([]); }
    const sel = agentLock || selected;   // 面板按钮可按次锁定对口同事（防错派）
    const convAgent = sel || "team";
    let id = activeId || inflightId.current;
    if (!id) id = newId();
    inflightId.current = id;
    const cid = id;
    const shownText = opts?.shown || shownNext.current || raw || t("（发送了附件）");
    const userMsg: Msg = { role: "user", text: shownText, ...(files.length ? { files: files.map((f: any) => String(f?.name || "文件")) } : {}),
      ...(anyKept(files) ? { kept: true } : {}), ...(scanKeep(files).length ? { scans: scanKeep(files) } : {}) };
    setConvs((cs) => cs.some((c) => c.id === cid)
      ? cs.map((c) => (c.id === cid ? { ...c, msgs: [...c.msgs, userMsg], updated: Date.now() } : c))
      : [{ id: cid, title: shownText.slice(0, 24), agent: convAgent, msgs: [userMsg], updated: Date.now() }, ...cs]);
    setActiveId(cid);
    setTyping(convAgent);
    { const nm = sel ? (AGENTS.find(([ak]) => ak === sel)?.[1] || "") : "";
      setThink(sel ? { prev: t("收到你的吩咐"), cur: `${nm} ${t("正在处理")}` } : { prev: t("收到你的吩咐"), cur: t("Nova 正在分诊") }); }
    let reply: string;
    let atts: any[] = [];
    let acts: Act[] = [];   // 对话里控制系统
    let replyAgent = convAgent;
    let keepPartial = false;   // 流式中断时保留已渲染半截
    let planOk = planOnly;     // 真拿到方案才挂「按方案执行」（中断/出错不挂）
    let planLeft = 0;          // 思考胶囊：还在办的件数（plan / task_done 帧计数）
    const planNames: Record<number, string> = {};   // task_done 帧只带编号 → 分诊时记下编号对应的同事
    let sTidOut = "";
    let stepsAcc: Step[] = [];  // 对话进度：本轮收到的步骤（回答出来后收成「用了 N 步」）
    let turnTid = "";
    if (!demo) {
      const extra: any = {};
      const blocks = files.flatMap((f: any) => f?.blocks || []);
      const derived = files.map((f: any) => f?.derived).filter(Boolean);
      if (blocks.length) extra.content = blocks;
      if (derived.length) extra.derived = derived;
      if (planOnly) extra.plan_only = true;
      extra.cards = true;   // 本界面能显示确认卡/打开按钮（旧界面不带 → 后台不弹卡改说人话）
      extra.keep_files = true;   // 本界面会把同事生成的文件引用存进对话 → 服务器加密存一份（默认 90 天·只本人能取）
      const tid = newId();
      turnTid = tid;
      setLive({ cid, tid, steps: [] });
      try {
        const sTid = tid + "s";
        sTidOut = sTid;
        const done = await api.askMulti({ message: text, ...(sel ? { agent: sel } : {}), conv: cid, ...extra }, (f: any) => {
          if (!alive.current) return;
          if (f?.progress) {   // 对话进度帧（固定标签·旧后端不发=没有步骤，其它照旧）
            stepsAcc = applyProgress(stepsAcc, f);
            const cur = stepsAcc;
            setLive((l) => (l && l.tid === tid ? { ...l, steps: cur } : l));
            return;
          }
          if (typeof f?.snap === "string" && f.snap) {
            setTyping(null);
            const agentK = f.k && AGENT_NAME[f.k] ? f.k : convAgent;
            setConvs((cs) => cs.map((c) => {
              if (c.id !== cid) return c;
              const has = c.msgs.some((m: any) => m.tid === sTid);
              return { ...c, updated: Date.now(), msgs: has
                ? c.msgs.map((m: any) => (m.tid === sTid ? { ...m, text: f.snap } : m))
                : [...c.msgs, { role: "ai", agent: agentK, text: f.snap, tid: sTid } as any] };
            }));
          }
          if (Array.isArray(f?.plan) && f.plan.length) {
            const names = f.plan.map((p: any) => AGENTS.find(([ak]) => ak === p.k)?.[1] || p.name || "").filter(Boolean);
            const uniq = Array.from(new Set(names)) as string[];
            planLeft = f.plan.length;
            f.plan.forEach((p: any) => { planNames[p.i] = AGENTS.find(([ak]) => ak === p.k)?.[1] || p.name || ""; });
            setThink(f.plan.length > 1
              ? { prev: `${t("拆成")} ${f.plan.length} ${t("件事")}`, cur: `${t("交给")} ${uniq.join("、")}` }
              : { prev: t("Nova 已分诊"), cur: `${uniq[0] || t("同事")} ${t("正在处理")}` });
          }
          if (Array.isArray(f?.plan) && f.plan.length > 1) {
            setTyping(null);
            const tasksMsg: Msg = { role: "ai", agent: convAgent, text: "", kind: "tasks", tid,
              tasks: f.plan.map((p: any) => ({ i: p.i, k: p.k || "nova", name: p.name || "", task: p.task || "", status: "run" as const })) };
            setConvs((cs) => cs.map((c) => (c.id === cid ? { ...c, msgs: [...c.msgs, tasksMsg], updated: Date.now() } : c)));
          }
          if (f?.task_done) {
            planLeft = Math.max(0, planLeft - 1);
            const dn = planNames[f.task_done.i] || t("同事");
            if (planLeft > 0) setThink({ prev: `${dn} ${f.task_done.ok ? t("已完成") : t("遇到问题")}`, cur: `${t("还有")} ${planLeft} ${t("件在办")}` });
            else setThink({ prev: t("都办完了"), cur: t("正在整理回复") });
            setConvs((cs) => cs.map((c) => c.id !== cid ? c : { ...c, msgs: c.msgs.map((m) =>
              m.tid === tid && m.tasks ? { ...m, tasks: m.tasks.map((tk) => tk.i === f.task_done.i ? { ...tk, status: f.task_done.ok ? "done" : "fail" } : tk) } : m) }));
          }
        });
        reply = done?.reply || t("团队暂时没接住，请稍后重试。");
        atts = Array.isArray(done?.attachments) ? done.attachments : [];
        acts = Array.isArray(done?.actions) ? done.actions.filter((a: any) => a && a.id && a.kind) : [];
        if (done?.k && AGENT_NAME[done.k]) replyAgent = done.k;
        // 只有后端回执 plan_only=true 才算真出了方案；旧后端/旧同事没回执=这轮已按普通模式直接办了，不能再挂「按方案执行」（否
        // 则同一件事会被办第二遍），并如实告诉用户
        if (planOnly && done?.plan_only !== true) { planOk = false; reply = `（${t("当前服务版本不支持「先出方案」，这次已按普通模式直接办理")}）\n${reply}`; }
      } catch (e1: any) {
        if (e1?.gotFrame) {
          // 保留用户已看到的半截正文（原来整条删掉换成中断提示——眼睁睁看着内容消失）
          keepPartial = true; planOk = false;
          reply = t("（刚才连接中断了——上面是已生成的部分。这件事同事可能已办到一半，请确认结果后再决定要不要重发。）");
          api.reportError("对话中断", `v2-stream-broke:${e1?.status || e1?.message || "?"}`);
          reportUiError("LiquidChat", "StreamBroken");
        } else {
          try {
            // 兜底重发带 X-Ask-Retry——后端查「已开工」标记，绝不把副作用做两遍
            const d = await api.ask(text || shownText, sel || "orchestrator", cid, extra, true);
            reply = d?.reply || t("团队暂时没接住，请稍后重试。");
            atts = Array.isArray(d?.attachments) ? d.attachments : [];
            if (planOnly && d?.plan_only !== true) { planOk = false; reply = `（${t("当前服务版本不支持「先出方案」，这次已按普通模式直接办理")}）\n${reply}`; }
          } catch (e2: any) {
            planOk = false;
            reply = (e2?.detail && (e2?.status === 402 || e2?.status === 403))
              ? t(String(e2.detail))
              : t("网络异常或服务繁忙，请稍后重试。");
            api.reportError("对话", `v2 stream:${e1?.status || e1?.message || "?"} / ask:${e2?.status || e2?.message || "?"}`);
            reportUiError("LiquidChat", e2?.status ? e2 : "NoResponse");
          }
        }
      }
    } else {
      await new Promise((res) => setTimeout(res, 650));
      reply = t(DEMO_REPLY[sel || route(text)] || DEMO_REPLY.nova) + (__PUBLIC_DEMO__ ? t("（演示回复 · 正式使用时会真实办理）") : t("（演示回复 · 登录后即真实办理）"));
      planOk = false;
      replyAgent = sel || route(text);
    }
    setTyping(null);
    const fin = finalizeSteps(stepsAcc);   // 一步实事都没有 → 不挂「用了 N 步」
    if (turnTid) setLive((l) => (l && l.tid === turnTid ? null : l));
    setConvs((cs) => cs.map((c) => (c.id === cid
      ? { ...c, msgs: [...(keepPartial ? c.msgs : c.msgs.filter((m: any) => !sTidOut || m.tid !== sTidOut)), { role: "ai", agent: replyAgent, text: reply, atts, ...(planOk ? { plan: true } : {}), ...(acts.length ? { acts } : {}), ...(fin ? { steps: fin } : {}) }], updated: Date.now() }
      : c)));
    // 本机设置类（界面语言）收到即生效
    for (const a of acts) {
      const lg = a.kind === "client" ? a.effect?.lang : "";
      if (isLang(lg)) setLang(lg);   // 注册表里的语言都认
    }
  };

  // 其它页面工具按钮转交来的指令 → 自动发送（真实执行）
  const askedRef = useRef<string | null>(null);
  useEffect(() => {
    if (pendingAsk && askedRef.current !== pendingAsk) {
      askedRef.current = pendingAsk;
      setActiveId(null); inflightId.current = null;   // 新任务开新会话，别混进旧上下文
      // 面板按钮锁定对口同事的内部约定前缀 "@@sales::指令"（用户输入不含该前缀）
      const m = /^@@([a-z]+)::([\s\S]+)$/.exec(pendingAsk);
      // 英/马界面：按钮转交来的指令仍按中文原文发（分诊与调研章法按中文关键词判·行为不变），
      // 气泡里显示译文，并请同事用当前界面语言回复（与浮层面板同一句提示）
      const ask = m ? m[2] : pendingAsk, lang = getLang();
      const out = lang === "en" ? `${ask}\n(Please reply in English.)` : lang === "ms" ? `${ask}\n(Sila balas dalam Bahasa Melayu.)` : ask;
      shownNext.current = lang === "zh" ? "" : td(ask);
      // 按钮转交来的指令按原指令执行——不套「互译」前缀、不走「先出方案」（原来开着互译点「让 Aria 出一张报价单」= 让 AI 翻译
      // 这句话；开着先出方案 = 报价只出方案不出单）
      if (m) send(out, m[1], { plan: false }); else send(out, undefined, { plan: false });
      shownNext.current = "";   // send 的同步段已取走（显示文字在第一个 await 之前算好）
      onAsked?.();   // 老版 askTeam 语义：面板转交来的活直接替老板发出
    }
    if (!pendingAsk) askedRef.current = null;   // 标记不清空=同一条指令第二次点「试一试」没反应
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingAsk]);

  // 浮层卡片「到对话中枢继续聊」——用**同一个 conv id** 打开会话（服务端按chat_id 存的历史完整），AI 在卡片里的反问（"点个
  // 头开吧"/"客户名发我"）老板在这里接着答。
  useEffect(() => {
    if (!pendingConv) return;
    const pc = pendingConv;
    setConvs((cs) => (cs.some((c) => c.id === pc.id) ? cs
      : [{ id: pc.id, title: pc.title.slice(0, 30), agent: null,
           msgs: pc.msgs.filter((m) => m.text).map((m) => ({ role: (m.role === "user" ? "user" : "ai") as Msg["role"], text: m.text })),
           updated: Date.now() }, ...cs]));
    setActiveId(pc.id); inflightId.current = pc.id; setSide(false);
    onConvOpened?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingConv]);

  const newChat = () => { setActiveId(null); setTyping(null); inflightId.current = null; setSide(false); };  // 关侧栏抽屉——原先不关=看着「点了没反应」
  const openConv = (id: string) => { setActiveId(id); inflightId.current = id; setSide(false); };
  const delConv = async (id: string) => {
    // 单击即删且墓碑跨设备永久生效——补二次确认（同款操作在旧面板早有确认）
    if (!(await uiConfirm(t("删除这个会话？所有设备上都会一并删除，不可恢复。")))) return;
    const dl = getDels(); dl[id] = Date.now(); saveDels(dl);
    setConvs((cs) => cs.filter((c) => c.id !== id));
    if (activeId === id) { setActiveId(null); inflightId.current = null; }
  };
  const convsShown = (() => {
    const qq = convQ.trim().toLowerCase();
    if (!qq) return convs;
    return convs.filter((c) => (c.title || "").toLowerCase().includes(qq)
      || (c.msgs || []).some((m: any) => String(m.text || "").toLowerCase().includes(qq)));
  })();

  // 会话栏悬停预览：会话=全名 + 时间与同事 + 最后一条回复摘要 + 条数；同事=做什么 + 在线状态 + 点一下会怎样（全是本机真实会话数据）
  const convInfo = (k: string): NavInfo | null => {
    if (k.startsWith("agent:")) {
      const a = AGENTS.find(([ak]) => ak === k.slice(6)); if (!a) return null;
      return { title: `${a[1]} · ${t(a[2])}`, owner: isOnline(a[0]) ? t("在线") : t("离线"), desc: t(AGENT_DESC[a[0]] || ""),
        rows: [[t("点一下"), selected === a[0] ? t("恢复自动分诊") : t("只发给 TA")]] };
    }
    const c = convs.find((x) => x.id === k); if (!c) return null;
    const ms = (c.msgs || []).filter((m) => m.text);
    const last = [...ms].reverse().find((m) => m.role !== "user") || ms[ms.length - 1];
    const snip = String(last?.text || "").replace(/[*#`>_|]/g, "").replace(/\s+/g, " ").trim();
    const who = c.agent ? AGENTS.find(([ak]) => ak === c.agent)?.[1] : "";
    return { title: c.title || t("对话"), owner: `${fmtTime(c.updated)}${who ? ` · ${who}` : ""}`,
      desc: snip ? (snip.length > 96 ? `${snip.slice(0, 96)}…` : snip) : t("还没有内容"), rows: [[t("消息"), `${tn(ms.length, "条")}`]] };
  };
  const convGroups = (() => {   // 按天分组（今天/昨天/10月8日 周三），行内只留时分
    const out: Array<{ key: string; label: string; rows: Conv[] }> = [];
    convsShown.slice(0, 20).forEach((c) => {
      const d = new Date(c.updated), key = d.toDateString(), g = out[out.length - 1];
      if (g && g.key === key) g.rows.push(c); else out.push({ key, label: dayLabel(d), rows: [c] });
    });
    return out;
  })();

  const h = new Date().getHours();
  const greet = h < 5 ? "夜深了" : h < 11 ? "早上好" : h < 13 ? "中午好" : h < 18 ? "下午好" : "晚上好";
  const agentLabel = selected ? AGENT_NAME[selected] : "AI 团队 · 自动分诊";
  // 同事头像 = 像素动态头像（AgentPixel）；认不出的键按原来口径归 Nova。useCallback 固定组件身份：原来每次渲染都是新函数
  // → 流式回复每来一段，所有气泡头像整棵重挂（呼吸会被打断）
  const Ava = useCallback(({ k, size = 30, seed }: { k?: string; size?: number; seed?: number }) => (
    <AgentPixel agent={AGENTS.find(([ak]) => ak === k)?.[1] || "Nova"} size={size} dark={dark} seed={seed} />
  ), [dark]);
  const sendBtn = (size: number) => (
    <span onClick={() => send()} className={dark ? undefined : "qk-pri"} role="button" tabIndex={0} aria-label={t("发送")}
      onKeyDown={(e) => { if (e.key === "Enter") send(); }} style={{ width: size, height: size, borderRadius: "50%", display: "flex", alignItems: "center", justifyContent: "center",
      ...(dark ? { background: "linear-gradient(135deg, rgba(139,92,246,.32), rgba(255,255,255,.62) 55%, rgba(109,40,217,.24))",
      border: "1px solid rgba(139,92,246,.45)", boxShadow: "inset 0 1.5px 1px rgba(255,255,255,.9), 0 6px 16px rgba(76,50,160,.18)",
      backdropFilter: "blur(20px) saturate(1.35)", WebkitBackdropFilter: "blur(20px) saturate(1.35)" }
        // 减法：发送=本区唯一实心紫主按钮
        : { background: T.acc, border: "none" }),
      cursor: "pointer", flex: "0 0 auto" }}>
      <svg width={size * 0.44} height={size * 0.44} viewBox="0 0 24 24" fill="none" stroke={dark ? T.acc : "#fff"} strokeWidth="2.4"><path d="M12 19V5M6 11l6-6 6 6" /></svg>
    </span>
  );
  const micBtn = (
    <span onClick={recVoice} className={dark || rec ? undefined : "qk-obtn"} role="button" tabIndex={0} title={rec ? t("结束录音") : t("语音输入")} style={{ width: 30, height: 30, borderRadius: 9, display: "flex", alignItems: "center", justifyContent: "center",
      background: rec ? "rgba(220,53,40,.12)" : T.chipBg, border: rec ? "1px solid rgba(220,53,40,.5)" : T.chipBd, cursor: "pointer", flex: "0 0 auto" }}>
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke={rec ? "#d63a2a" : T.ink2} strokeWidth="1.8"><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" /></svg>
    </span>
  );
  const plusBtn = (
    <span onClick={() => fileRef.current?.click()} className={dark ? undefined : "qk-obtn"} role="button" tabIndex={0} title={t("上传附件")} style={{ width: 30, height: 30, borderRadius: 9, display: "flex", alignItems: "center", justifyContent: "center",
      background: T.chipBg, border: T.chipBd, cursor: "pointer", fontSize: 16, color: T.ink2, flex: "0 0 auto" }}>{uploading ? "…" : "+"}</span>
  );
  // 「最近 7 天上传的文件」：重新读取的结果作为新一条消息发进当前对话（经 ref 取最新的 send·弹层开着时切了会话也发对地方）
  const sendRef = useRef(send);
  sendRef.current = send;
  const openVault = () => openUploadVault((item) => { void sendRef.current(t("重新读取原件"), undefined, { files: [item] }); });
  const vaultBtn = !demo && (
    <span onClick={openVault} onKeyDown={(e) => { if (e.key === "Enter") openVault(); }}
      className={dark ? undefined : "qk-obtn"} role="button" tabIndex={0} title={t("最近 7 天上传的文件")} aria-label={t("最近 7 天上传的文件")}
      style={{ width: 30, height: 30, borderRadius: 9, display: "flex", alignItems: "center", justifyContent: "center",
        background: T.chipBg, border: T.chipBd, cursor: "pointer", flex: "0 0 auto" }}>
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke={T.ink2} strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h4" /><path d="M14 3v5h5" /><path d="M19 8v2" /><circle cx="17" cy="17" r="4" /><path d="M17 15.2V17l1.2 1" />
      </svg>
    </span>
  );
  const pendChips = pend.length > 0 && (
    <div style={{ display: "flex", gap: 6, flexWrap: "wrap", padding: "0 2px 8px" }}>
      {pend.map((f: any, i: number) => (
        <span key={i} style={{ fontSize: 12.5, padding: "4px 10px", borderRadius: 999, background: T.chipBg, border: T.chipBd, color: T.ink2, display: "flex", alignItems: "center", gap: 6 }}>
          <Clip dark={dark} /> {String(f?.name || "文件")}
          <span onClick={() => setPend((p) => p.filter((_, j) => j !== i))} style={{ cursor: "pointer", color: T.ink3 }}>×</span>
        </span>
      ))}
    </div>
  );
  const agentDrop = (bottom: number) => agentMenu && (
    // 原固定 200 宽，「Esther · 私人秘书」折行、「在线」被挤成两行 → 宽度随内容、每行不折行
    <div onClick={(e) => e.stopPropagation()} style={{ ...(T.pop || T.card), position: "absolute", bottom, right: 0, minWidth: 220, width: "max-content", maxWidth: "min(420px, 92vw)", boxSizing: "border-box", borderRadius: 14, padding: 6, zIndex: 30 }}>
      <div onClick={() => { setSelected(null); setAgentMenu(false); }} style={{ display: "flex", alignItems: "center", gap: 9,
        padding: "8px 9px", borderRadius: 9, fontSize: 13.5, cursor: "pointer", color: !selected ? T.ink : T.ink2,
        background: !selected ? T.activeBg : "transparent" }}>
        <span style={DOT_ON} />
        <span style={{ whiteSpace: "nowrap" }}>{t("AI 团队 · 自动分诊")}</span>
      </div>
      {AGENTS.map(([k, n, r]) => (
        <div key={k} onClick={() => { setSelected(k); setAgentMenu(false); }} style={{ display: "flex", alignItems: "center", gap: 9,
          padding: "8px 9px", borderRadius: 9, fontSize: 13.5, cursor: "pointer", color: selected === k ? T.ink : T.ink2,
          background: selected === k ? T.activeBg : "transparent" }}>
          <span style={isOnline(k) ? DOT_ON : DOT_OFF} />
          <span style={{ flex: 1, minWidth: 0, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{n} · {t(r)}</span>
          <span style={{ flex: "0 0 auto", marginLeft: 14, fontSize: 11.5, color: T.ink3, whiteSpace: "nowrap" }}>{isOnline(k) ? t("在线") : t("离线")}</span>
        </div>
      ))}
    </div>
  );

  return (
    <div style={{ flex: 1, display: "flex", minHeight: 0, position: "relative" }} onClick={() => { setAgentMenu(false); setTransMenu(false); }} {...dropBind}>
      {/* 整块对话区都是放置区（欢迎页与对话中两种状态同一处）·拖进来出放置提示，松手走同一条 doUpload */}
      <DropVeil show={dragging} dark={dark} />
      <input ref={fileRef} type="file" multiple style={{ display: "none" }}
        onChange={(e) => { doUpload(e.target.files); e.target.value = ""; }} />
      {/* 会话栏（右缘把手 hover 滑出·真实会话） */}
      <div onMouseEnter={() => setSide(true)} role="button" tabIndex={side ? -1 : 0} aria-expanded={side}
        onClick={() => setSide(true)}
        onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setSide(true); } }}
        style={{ position: "absolute", right: 0, top: "38%", zIndex: 24,
        writingMode: "vertical-rl", padding: "16px 9px", borderRadius: "14px 0 0 14px", cursor: "pointer",
        fontSize: 12.5, letterSpacing: 3, color: T.ink,
        background: dark ? "rgba(48,39,27,.45)" : "#ffffff",
        border: dark ? "1px solid rgba(255,255,255,.14)" : "1px solid #ebe9f1",
        borderRight: "none",
        boxShadow: dark ? "inset 0 1px 0 rgba(255,255,255,.16), -6px 0 20px rgba(0,0,0,.25)" : "none",
        ...(dark ? { backdropFilter: "blur(18px) saturate(1.5)", WebkitBackdropFilter: "blur(18px) saturate(1.5)" } : { color: T.ink2 }),
        opacity: side ? 0 : 1, transition: "opacity .25s" }}>{t("会 话")}</div>
      {/* 收起时整块抽屉不可聚焦、不可见（inert + visibility·滑出动画放完才隐藏）——原来收起只是平移到屏幕右边之外，Tab 键 / 程
          序聚焦到里面的搜索框或同事行，浏览器为了把它「滚进视野」会把整个应用外框横向滚约 260px（左侧导航被切掉）。外
          框同时改成不可滚动（LiquidApp 的 qk-app-root）。 */}
      <div ref={convBox} onMouseLeave={() => setSide(false)} inert={!side} aria-hidden={!side}
        onKeyDown={(e) => { if (e.key === "Escape") setSide(false); }}
        style={{ ...(T.pop || T.card), width: dark ? 240 : 256, borderRadius: 20, padding: "12px 10px", overflowY: "auto",
        position: "absolute", right: 0, top: 0, bottom: 0, zIndex: 25, ...(dark || side ? {} : { boxShadow: "none" }),
        transform: side ? "translateX(0)" : "translateX(112%)",
        visibility: side ? "visible" : "hidden",
        transition: `transform .32s cubic-bezier(.22,.8,.32,1), visibility 0s linear ${side ? "0s" : ".32s"}` }}>
        <SideGlide host={convBox} info={convInfo} enabled={!dark} label={(k) => k} sel=".qk-cv" side="left" />
        <input value={convQ} onChange={(e) => setConvQ(e.target.value)} placeholder={t("搜索会话…")}
          style={{ width: "100%", boxSizing: "border-box", marginBottom: 8, padding: "7px 11px", borderRadius: 10,
            border: T.chipBd, background: T.chipBg, color: T.ink, fontSize: 13, outline: "none" }} />
        <div onClick={newChat} className={dark ? undefined : "qk-pri"} role="button" tabIndex={0} style={{ display: "flex", alignItems: "center", gap: 9, padding: "9px 10px", borderRadius: 11,
          cursor: "pointer", fontSize: 14, fontWeight: 600, margin: "0 2px",
          ...(dark ? { color: T.acc, background: "linear-gradient(135deg, rgba(139,92,246,.30), rgba(255,255,255,.60) 55%, rgba(109,40,217,.22))",
          border: "1px solid rgba(139,92,246,.45)", boxShadow: "inset 0 1.5px 1px rgba(255,255,255,.9), 0 5px 14px rgba(76,50,160,.16)",
          backdropFilter: "blur(20px) saturate(1.35)", WebkitBackdropFilter: "blur(20px) saturate(1.35)" }
            : { color: "#fff", background: T.acc, border: "1px solid transparent", borderRadius: 8 }) }}>
          <span style={{ fontSize: 15 }}>＋</span>{t("新对话")}
        </div>
        {dark && <div style={{ fontSize: 11.5, letterSpacing: 2, color: T.ink3, margin: "12px 8px 5px" }}>{t("最近对话")}</div>}
        {!convsShown.length && <div style={{ fontSize: 13, color: T.ink3, padding: dark ? "6px 9px" : "14px 9px 6px" }}>{t("暂无会话，说一句试试")}</div>}
        {/* 浅色：按天分组 · 时间只留时分 · 删除只在悬停时出现（盖住时间）· 滑动高光 + 左侧弹出预览卡 */}
        {!dark && convGroups.map((g) => (
          <Fragment key={g.key}>
            <div className="qk-cv-day">{g.label}</div>
            {g.rows.map((c) => (
              <div key={c.id} data-nav={c.id} onClick={() => openConv(c.id)} role="button" tabIndex={0}
                onKeyDown={(e) => { if (e.key === "Enter") openConv(c.id); }} className={`qk-cv${c.id === activeId ? " on" : ""}`}>
                <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true"><path d="M21 12a8 8 0 0 1-8 8H4l2-3a8 8 0 1 1 15-5Z" /></svg>
                <span className="tt">{c.title}</span>
                <span className="tm">{hhmm(c.updated)}</span>
                <button type="button" className="qk-cv-x" aria-label={t("删除")} title={t("删除")} onClick={(e) => { e.stopPropagation(); void delConv(c.id); }}>×</button>
              </div>
            ))}
          </Fragment>
        ))}
        {dark && convsShown.slice(0, 20).map((c) => (
          <div key={c.id} onClick={() => openConv(c.id)} style={{ display: "flex", alignItems: "center", gap: 8, padding: "7px 9px",
            borderRadius: 10, cursor: "pointer", fontSize: 13.6, color: c.id === activeId ? T.ink : T.ink2,
            background: c.id === activeId ? T.activeBg : "transparent" }}
            onMouseEnter={(e) => { if (c.id !== activeId) e.currentTarget.style.background = T.hoverBg; }}
            onMouseLeave={(e) => { if (c.id !== activeId) e.currentTarget.style.background = "transparent"; }}>
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke={T.ink3} strokeWidth="1.8" style={{ flex: "0 0 auto" }}><path d="M21 12a8 8 0 0 1-8 8H4l2-3a8 8 0 1 1 15-5Z" /></svg>
            <span style={{ flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{c.title}</span>
            <span style={{ fontSize: 11, color: T.ink3, flex: "0 0 auto" }}>{fmtTime(c.updated)}</span>
            <span onClick={(e) => { e.stopPropagation(); delConv(c.id); }} title={t("删除")} style={{ color: T.ink3, cursor: "pointer", flex: "0 0 auto", padding: "0 2px" }}>×</span>
          </div>
        ))}
        <div style={{ fontSize: 11.5, letterSpacing: 2, color: T.ink3, margin: "12px 8px 5px" }}>{t("AI 团队")}</div>
        {AGENTS.map(([k, n, r]) => (
          <div key={k} data-nav={`agent:${k}`} className={dark ? undefined : `qk-cv qk-cv-ag${selected === k ? " on" : ""}`} onClick={() => setSelected(selected === k ? null : k)} style={{ display: "flex", alignItems: "center", gap: 9, padding: "7px 9px",
            borderRadius: 10, cursor: "pointer", fontSize: 13.8, color: selected === k ? T.ink : T.ink2,
            background: selected === k ? T.activeBg : "transparent" }}>
            <Ava k={k} size={22} />
            <span style={{ flex: 1 }}>{n} · {t(r)}</span>
            <span title={isOnline(k) ? t("在线") : t("离线")} style={isOnline(k) ? DOT_ON : DOT_OFF} />
          </div>
        ))}
      </div>
      {/* 中央：welcome=问候+输入卡；chat=真实对话流 */}
      {inChat ? (
        <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", gap: 0 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10, padding: "2px 4px 12px" }}>
            <span onClick={newChat} style={{ fontSize: 13.5, color: T.ink3, cursor: "pointer" }}>← {t("新对话")}</span>
            <span style={{ fontSize: 14, fontWeight: 600, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{active?.title || t("对话")}</span>
            <span style={{ fontSize: 12.5, color: T.ink3, flex: "0 0 auto" }}>· {t(agentLabel)}</span>
            {demo && <span style={{ fontSize: 11.5, color: T.acc, border: `1px solid ${T.acc}55`, borderRadius: 999, padding: "2px 9px", flex: "0 0 auto" }}>{t("演示")}</span>}
          </div>
          <div ref={scroller} style={{ flex: 1, minHeight: 0, overflowY: "auto", display: "flex", flexDirection: "column", gap: 14, padding: "4px 4px 12px" }}>
            {msgs.map((m: any, i: number) => m.role === "user" ? (
              <div key={i} style={{ alignSelf: "flex-end", maxWidth: "70%", padding: "11px 16px", borderRadius: "16px 16px 4px 16px",
                // 减法：用户气泡=浅灰底黑字（紫色只留给主按钮/当前位置/链接）
                background: dark ? T.grad : "#efedf4", color: dark ? "#fff" : T.ink, fontSize: 14.5, whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
                {m.text}
                {!!m.files?.length && <div style={{ marginTop: 6, display: "flex", gap: 6, flexWrap: "wrap" }}>
                  {m.files.map((fn: string, j: number) => <span key={j} style={{ fontSize: 12, background: dark ? "rgba(255,255,255,.2)" : "#fff", borderRadius: 999, padding: "2px 9px" }}><Clip dark={dark} /> {fn}</span>)}
                </div>}
                {!!m.files?.length && m.kept && <div style={{ marginTop: 5, fontSize: 11.5, color: dark ? "rgba(255,255,255,.72)" : T.ink3 }}>{t("原件已加密保存 7 天，只有你能看到")}</div>}
                {!!m.files?.length && !!m.scans?.length && <ScanLine items={m.scans} style={{ marginTop: 5 }} />}
              </div>
            ) : m.kind === "tasks" ? (
              <div key={i} style={{ alignSelf: "flex-start", marginLeft: 40, maxWidth: "84%" }}>
                <div style={{ fontSize: 12.5, color: T.ink3, marginBottom: 7, display: "flex", alignItems: "center", gap: 6 }}>{dark ? t("⚡ 同时在办 · 已拆给多位同事并行")
                  : <><ToolIcon e="⚡" size={13} />{t("同时在办 · 已拆给多位同事并行")}</>}</div>
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                  {(m.tasks || []).map((tk: any) => (
                    <div key={tk.i} style={{ ...T.card, display: "flex", alignItems: "center", gap: 8,
                      padding: "8px 13px", borderRadius: 12, fontSize: 13 }}>
                      <span style={{ fontWeight: 600 }}>{AGENTS.find(([ak]) => ak === tk.k)?.[1] || tk.name || tk.k}</span>
                      <span style={{ color: T.ink2, maxWidth: 200, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{tk.task}</span>
                      {(() => {   // 对话进度：这件事正在做的那一步（只在这一轮还没办完时显示）
                        const ls = tk.status === "run" && live && live.tid === m.tid ? lastStepOf(live.steps, tk.i) : undefined;
                        return ls ? <span style={{ color: T.ink3, fontSize: 12, maxWidth: 180, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{stepText(ls)}</span> : null;
                      })()}
                      <span style={{ flex: "0 0 auto", fontSize: 12.5, padding: "3px 10px", borderRadius: 999,
                        background: tk.status === "fail" ? "rgba(220,53,40,.1)" : T.badge[tk.status === "done" ? "g" : "y"][0],
                        color: tk.status === "fail" ? "#d63a2a" : T.badge[tk.status === "done" ? "g" : "y"][1] }}>
                        {t(tk.status === "done" ? "完成" : tk.status === "fail" ? "中断" : "进行中")}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            ) : (
              <div key={i} style={{ alignSelf: "flex-start", maxWidth: "84%", display: "flex", gap: 10 }}>
                <Ava k={m.agent === "team" ? "nova" : m.agent} seed={i} />
                <div style={{ ...T.card, borderRadius: "4px 16px 16px 16px", padding: "12px 16px", fontSize: 14.5, color: T.body, minWidth: 0 }}>
                  {live && live.cid === activeId && m.tid === live.tid + "s" && live.steps.length > 0
                    ? <div style={{ marginBottom: 8 }}><StepTrail steps={live.steps} tone={dark ? "dark" : "light"} /></div>
                    : <StepSummary steps={m.steps} tone={dark ? "dark" : "light"} />}
                  {m.resume?.t ? <div data-qk-resume style={{ fontSize: 12, color: T.ink3, marginBottom: 6 }}>{tf("审批单 #{n} 批准后自动续办", { n: m.resume.t })}</div> : null}
                  <MdText text={tKnown(m.text)} T={T} />
                  <MsgAtts atts={m.atts} T={T} />
                  <SpeakButton text={m.text} color={T.ink3} />
                  {!!m.acts?.length && (
                    <div style={{ marginTop: 12, display: "flex", flexDirection: "column", gap: 8 }}>
                      {m.acts.map((a: Act) => {
                        const expired = a.kind === "confirm" && !a.st && !!a.expires_at && a.expires_at * 1000 < Date.now();
                        return (
                          <div key={a.id} data-act={a.kind} style={{ border: `1px solid ${dark ? "rgba(255,255,255,.16)" : "#e4e0ee"}`, borderRadius: 12, padding: "10px 12px", background: dark ? "rgba(255,255,255,.04)" : "#faf9fd" }}>
                            <div style={{ fontWeight: 600, fontSize: 13.5, color: T.body }}>{td(a.title)}</div>
                            {(a.lines || []).map((ln: string, li: number) => <div key={li} style={{ fontSize: 12.5, color: T.ink2, marginTop: 3 }}>{td(ln)}</div>)}
                            {a.kind === "confirm" && !a.st && !expired && (
                              <div style={{ marginTop: 10, display: "flex", gap: 8 }}>
                                <button type="button" className="qk-pri" onClick={() => void confirmAct(a)}
                                  style={{ border: "none", background: dark ? T.acc : "#6d28d9", color: "#fff", borderRadius: 8, height: 30, padding: "0 14px", fontSize: 13, fontWeight: 600, cursor: "pointer" }}>{t("确认")}</button>
                                <button type="button" className="qk-obtn" onClick={() => void cancelAct(a)}
                                  style={{ border: `1px solid ${dark ? "rgba(255,255,255,.2)" : "#dcd8e6"}`, background: "transparent", color: T.ink2, borderRadius: 8, height: 30, padding: "0 13px", fontSize: 13, cursor: "pointer" }}>{t("取消")}</button>
                              </div>
                            )}
                            {a.kind === "open" && (
                              <div style={{ marginTop: 10 }}>
                                <button type="button" className="qk-obtn" onClick={() => openAct(a)}
                                  style={{ border: `1px solid ${dark ? "rgba(255,255,255,.2)" : "#dcd8e6"}`, background: "transparent", color: dark ? T.acc : "#6d28d9", borderRadius: 8, height: 30, padding: "0 13px", fontSize: 13, fontWeight: 600, cursor: "pointer" }}>{t("打开")}</button>
                              </div>
                            )}
                            {(a.st === "busy" || a.note || expired) && (
                              <div style={{ marginTop: 8, fontSize: 12, color: a.st === "done" ? "#2f9e5b" : T.ink3 }}>
                                {a.st === "busy" ? t("正在办理…") : expired ? t("这张确认卡已过期，请在对话里再说一次。") : a.note}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                  {m.plan && i === msgs.length - 1 && !typing && (
                    <div style={{ marginTop: 12, paddingTop: 10, borderTop: T.rowLine, display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      <button type="button" className="qk-pri" onClick={() => void send(`请按下面这份老板已确认的方案执行：\n${String(m.text).slice(0, 6000)}`, undefined, { plan: false, shown: t("按方案执行") })}
                        style={{ border: "none", background: dark ? T.acc : "#6d28d9", color: "#fff", borderRadius: 8, height: 32, padding: "0 14px", fontSize: 13, fontWeight: 600, cursor: "pointer" }}>
                        {t("按方案执行")}
                      </button>
                      <button type="button" className="qk-obtn" onClick={() => { setRevise(String(m.text).slice(0, 6000)); setConfirmMode(true); setTransMode(""); setTimeout(() => convInput.current?.focus(), 0); }}
                        style={{ border: `1px solid ${dark ? "rgba(255,255,255,.2)" : "#dcd8e6"}`, background: "transparent", color: T.ink2, borderRadius: 8, height: 32, padding: "0 13px", fontSize: 13, cursor: "pointer" }}>
                        {t("修改方案")}
                      </button>
                      <span style={{ fontSize: 12, color: T.ink3 }}>{t("这一轮只列了方案，还没有改动任何数据")}</span>
                    </div>
                  )}
                </div>
              </div>
            ))}
            {typing && !dark && think && (
              // 放在回复将要出现的同一个位置（头像 + 气泡同形），思考完原地变成回复——不再从正中间跳到左边
              <div style={{ alignSelf: "flex-start", display: "flex", gap: 10, alignItems: "flex-start", maxWidth: "84%" }}>
                <Ava k={typing === "team" ? "nova" : typing} />
                <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-start", minWidth: 0 }}>
                  <ThinkIsland prev={think.prev} cur={think.cur} />
                  {live && live.cid === activeId && <StepTrail steps={live.steps} tone="light" />}
                </div>
              </div>
            )}
            {typing && (dark || !think) && (
              <div style={{ alignSelf: "flex-start", display: "flex", gap: 10, alignItems: "center" }}>
                <Ava k={typing === "team" ? "nova" : typing} />
                <div style={{ ...T.card, borderRadius: "4px 16px 16px 16px", padding: "12px 18px", fontSize: 14, color: T.ink3 }}>
                  <FxThink label={t("思考中…")} />
                  {live && live.cid === activeId && <StepTrail steps={live.steps} tone={dark ? "dark" : "light"} />}
                </div>
              </div>
            )}
          </div>
          {micHint && <div style={{ fontSize: 12.5, color: T.ink3, padding: "0 6px 6px" }}>{micHint}</div>}
          <BigUploads list={bigs} onCancel={cancelBig} onResume={resumeBig} dark={dark} />
          {pendChips}
          {revise && (
            <div style={{ fontSize: 12.5, color: T.ink2, padding: "0 6px 8px", display: "flex", alignItems: "center", gap: 8 }}>
              <span style={{ color: T.acc }}>{t("正在修改上一版方案")}</span>{t("说说要改哪里，发送后会重新出一版方案")}
              <span role="button" tabIndex={0} onClick={() => setRevise("")} onKeyDown={(e) => { if (e.key === "Enter") setRevise(""); }} style={{ color: T.ink3, cursor: "pointer", textDecoration: "underline" }}>{t("取消")}</span>
            </div>
          )}
          <div style={{ ...T.card, borderRadius: 18, padding: "10px 14px", display: "flex", alignItems: "center", gap: 10, position: "relative" }}>
            {plusBtn}
            {vaultBtn}
            <input ref={convInput} value={q} onChange={(e) => setQ(e.target.value)} onPaste={onPaste}
              onKeyDown={(e) => { const ctrlMode = (() => { try { return localStorage.getItem("qk_send_key") === "ctrl"; } catch { return false; } })(); if (e.key === "Enter" && !(e.nativeEvent as any).isComposing && (e.nativeEvent as any).keyCode !== 229 && (!ctrlMode || e.ctrlKey || e.metaKey)) send(); }}
              placeholder={revise ? t("说说方案要改哪里…") : t("接着说，团队随时办…")} style={{ flex: 1, minWidth: 0, background: "transparent", border: "none", outline: "none",
                color: T.ink, fontSize: 14.5 }} />
            <span role="button" tabIndex={0} title={t(PLAN_TIP)} onClick={togglePlan} onKeyDown={(e) => { if (e.key === "Enter") togglePlan(); }}
              style={{ flex: "0 0 auto", fontSize: 12.5, padding: "4px 10px", borderRadius: 999, border: T.chipBd, cursor: "pointer", whiteSpace: "nowrap",
                background: confirmMode ? (dark ? "rgba(255,255,255,.08)" : "#f3effc") : T.chipBg, color: confirmMode ? T.acc : T.ink3 }}>
              {t("先出方案")}{confirmMode ? " ✓" : ""}
            </span>
            {transMode && (
              <span role="button" tabIndex={0} title={t("关闭互译")} onClick={() => pickTrans("")} onKeyDown={(e) => { if (e.key === "Enter") pickTrans(""); }}
                style={{ flex: "0 0 auto", fontSize: 12.5, padding: "4px 10px", borderRadius: 999, border: T.chipBd, cursor: "pointer", whiteSpace: "nowrap",
                  background: dark ? "rgba(255,255,255,.08)" : "#f3effc", color: T.acc }}>
                {t(TRANS_LABEL[transMode])} ✕
              </span>
            )}
            <div style={{ position: "relative", flex: "0 0 auto" }}>
              <span onClick={(e) => { e.stopPropagation(); setAgentMenu((v) => !v); }} className={dark ? undefined : "qk-obtn"} style={{ fontSize: 13, padding: "5px 11px", borderRadius: 999,
                background: T.chipBg, border: T.chipBd, color: T.ink2, cursor: "pointer", display: "flex", alignItems: "center", gap: 6 }}>
                <span style={{ width: 6, height: 6, borderRadius: "50%", background: "radial-gradient(circle at 35% 30%, #d6c7fb, #8b5cf6 75%)", animation: "qkGlowP 2.6s ease-in-out infinite" }} />{t(agentLabel)} ▾
              </span>
              {agentDrop(38)}
            </div>
            {micBtn}
            {sendBtn(32)}
          </div>
          {/* 输入卡原来贴着窗口底边：这行占底下 32px，输入卡整体上移（圆角底边也露出来了） */}
          <AiNote color={T.ink3} style={{ padding: "6px 8px" }} />
          <AutoSpeakToggle color={T.ink3} />
        </div>
      ) : (
        <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 24 }}>
          <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 10,
            animation: "qkUp .55s .15s ease both" }}>
            <div style={{ fontSize: 34, fontWeight: 600, letterSpacing: 2, display: "flex", alignItems: "center", gap: 14 }}>
              <MiniOrbit color={T.acc} size={56} />{t(greet)}{getLang() === "zh" ? "，" : ", "}{callName}
            </div>
            <div style={{ fontSize: 14.5, color: T.ink3 }}>{t("你的 AI 团队随时待命 · 说一句，他们去办")}</div>
          </div>
          <div style={{ ...T.card, width: "min(620px, 94%)", borderRadius: 24, padding: "18px 20px 12px",
            boxShadow: dark ? (T.card.boxShadow as string) : "var(--por-shadow-hi)",   // 瓷面：输入卡=概念稿那块 AI 输入托盘
            ...(dark ? {} : { borderRadius: 22 }),
            animation: "qkUp .55s .26s cubic-bezier(.22,.8,.32,1) both" }}>
            <BigUploads list={bigs} onCancel={cancelBig} onResume={resumeBig} dark={dark} />
            {pendChips}
            <textarea value={q} onChange={(e) => setQ(e.target.value)} rows={2} onPaste={onPaste}
              onKeyDown={(e) => { const ctrlMode = (() => { try { return localStorage.getItem("qk_send_key") === "ctrl"; } catch { return false; } })(); if (e.key === "Enter" && !e.shiftKey && !(e.nativeEvent as any).isComposing && (e.nativeEvent as any).keyCode !== 229 && (!ctrlMode || e.ctrlKey || e.metaKey)) { e.preventDefault(); send(); } }}
              placeholder={t("有什么吩咐？说一句，团队立刻办…")}
              style={{ width: "100%", boxSizing: "border-box", background: "transparent", border: "none", outline: "none",
                resize: "none", color: T.ink, fontSize: 15.5, padding: "2px 2px 12px", fontFamily: "inherit" }} />
            <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
              {plusBtn}
              {vaultBtn}
              <div style={{ flex: 1 }} />
              <div style={{ position: "relative" }}>
                <span onClick={(e) => { e.stopPropagation(); setAgentMenu((v) => !v); }} className={dark ? undefined : "qk-obtn"} style={{ fontSize: 13.5, padding: "6px 13px", borderRadius: 999,
                  background: T.chipBg, border: T.chipBd, color: T.ink2, cursor: "pointer", display: "flex", alignItems: "center", gap: 6, whiteSpace: "nowrap" }}>
                  <span style={{ width: 6, height: 6, borderRadius: "50%", background: "radial-gradient(circle at 35% 30%, #d6c7fb, #8b5cf6 75%)", animation: "qkGlowP 2.6s ease-in-out infinite" }} />{t(agentLabel)} ▾
                </span>
                {agentDrop(40)}
              </div>
              {micBtn}
              {sendBtn(34)}
            </div>
            <div style={{ borderTop: T.rowLine, marginTop: 13, paddingTop: 10, display: "flex", alignItems: "center", gap: 10, fontSize: 13, color: T.ink3 }}>
              <span onClick={() => goPage("台账中心")} style={{ cursor: "pointer", display: "flex", alignItems: "center", gap: 5 }}>
                <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke={T.ink3} strokeWidth="1.8"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z" /></svg>{t("台账中心")}
              </span>
              <span role="button" tabIndex={0} title={t(PLAN_TIP)} onClick={togglePlan} onKeyDown={(e) => { if (e.key === "Enter") togglePlan(); }}
                style={{ cursor: "pointer", display: "flex", alignItems: "center", gap: 5, color: confirmMode ? T.acc : T.ink3 }}>
                <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke={confirmMode ? T.acc : T.ink3} strokeWidth="1.8"><path d="M12 2 4 6v6c0 5 3.5 8.5 8 10 4.5-1.5 8-5 8-10V6Z" /></svg>{t("先出方案")}{confirmMode ? " ✓" : ""}
              </span>
              <span style={{ position: "relative", display: "flex" }}>
                <span role="button" tabIndex={0} title={t("把输入的内容直接翻译，而不是当成任务去办")} onClick={(e) => { e.stopPropagation(); setTransMenu((v) => !v); }}
                  onKeyDown={(e) => { if (e.key === "Enter") setTransMenu((v) => !v); }}
                  style={{ cursor: "pointer", display: "flex", alignItems: "center", gap: 5, color: transMode ? T.acc : T.ink3 }}>
                  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke={transMode ? T.acc : T.ink3} strokeWidth="1.8"><path d="M4 5h8M8 3v2M6 5c0 4 3 7 6 8M10 5c0 4-3 7-6 8" /><path d="m13 20 4-9 4 9M14.5 17h5" /></svg>
                  {transMode ? `${t(TRANS_LABEL[transMode])} ✓` : t("互译")} ▾
                </span>
                {transMenu && (
                  <span onClick={(e) => e.stopPropagation()} style={{ position: "absolute", left: 0, bottom: "calc(100% + 8px)", zIndex: 30, minWidth: 150,
                    background: dark ? "#2a2730" : "#fff", border: `1px solid ${dark ? "rgba(255,255,255,.12)" : "#e9e6f1"}`, borderRadius: 10,
                    boxShadow: "0 8px 24px rgba(30,30,40,.12)", padding: 4, display: "flex", flexDirection: "column", animation: "qkUp .18s ease both" }}>
                    {([["en", "中文 ⇄ 英文"], ["ms", "中文 ⇄ 马来语"], ["", "关闭互译"]] as Array<["" | "en" | "ms", string]>).map(([k, lab]) => (
                      <span key={k || "off"} role="button" tabIndex={0} onClick={() => pickTrans(k)} onKeyDown={(e) => { if (e.key === "Enter") pickTrans(k); }}
                        style={{ padding: "7px 10px", borderRadius: 7, fontSize: 13, cursor: "pointer", whiteSpace: "nowrap",
                          color: transMode === k && k ? T.acc : T.ink2, background: transMode === k && k ? (dark ? "rgba(255,255,255,.06)" : "#f3effc") : "transparent" }}>
                        {t(lab)}{transMode === k && k ? " ✓" : ""}
                      </span>
                    ))}
                  </span>
                )}
              </span>
              <div style={{ flex: 1 }} />
              <span onClick={() => goPage("我的积分")} style={{ cursor: "pointer", display: "flex", alignItems: "center", gap: 5 }}>{dark ? "⚡" : <ToolIcon e="⚡" size={12} />} {t("积分")} {points}</span>
            </div>
          </div>
          {micHint && <div style={{ fontSize: 13, color: T.ink3 }}>{micHint}</div>}
          {/* 外层 gap 24：往上收 12 贴着输入卡（这行属于输入卡，不是下面「试试这些」的标题） */}
          <AiNote color={T.ink3} style={{ width: "min(620px, 94%)", marginTop: -12, animation: "qkUp .55s .33s ease both" }} />
          <div style={{ width: "min(620px, 94%)", animation: "qkUp .55s .4s ease both" }}>
            <div style={{ display: "flex", alignItems: "center", margin: "0 4px 10px" }}>
              <span style={{ fontSize: 13, color: T.ink3 }}>{t("试试这些")}</span>
              <span onClick={() => setSugBatch((b) => b + 1)} style={{ marginLeft: "auto", fontSize: 12.5, color: T.ink3, cursor: "pointer" }}
                onMouseEnter={(e) => (e.currentTarget.style.color = T.ink)}
                onMouseLeave={(e) => (e.currentTarget.style.color = T.ink3)}>⟳ {t("换一批")}</span>
            </div>
            {sugs.map((s, i) => (
              <div key={i} onClick={() => setQ(t(s[1]))} style={{ display: "flex", alignItems: "center", gap: 12, padding: "11px 14px",
                borderRadius: 14, cursor: "pointer", fontSize: 14.5, color: T.body, border: "1px solid transparent" }}
                onMouseEnter={(e) => (e.currentTarget.style.background = T.hoverBg)}
                onMouseLeave={(e) => (e.currentTarget.style.background = "transparent")}>
                <span style={{ width: 30, height: 30, borderRadius: 9, background: T.chipBg, border: T.chipBd, display: "flex", alignItems: "center", justifyContent: "center" }}><ToolIcon e={s[0]} size={14} /></span>
                {t(s[1])}
              </div>
            ))}
          </div>
        </div>
      )}
      <style>{"@keyframes qkBlinkA{0%,60%,100%{opacity:.25}30%{opacity:1}} .qkBlink{animation:qkBlinkA 1.2s infinite}"}</style>
    </div>
  );
}
