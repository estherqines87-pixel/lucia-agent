// ============================================================
// 对话式中控 hub（量交互升级）
//   团队按钮 hover 展开/离开收回；快捷入口换"动作+图标"(类 Claude·点击填对话框);
//   对话框加 +上传(图片/视频/文档) 与 语音;对话后可"收起"回首页。
//   点 Agent 单聊 / 默认所有分诊;在线绿·掉线红呼吸光晕;配 VITE_API_BASE 接后端真响应。
// ============================================================
import { useEffect, useRef, useState } from "react";
import { useResponsive } from "./useResponsive";
import { api, hasBackend, isLoggedIn } from "./api";
import { reportUiError } from "./uiError";   // 界面出错的位置与类型（不带任何对话内容）
import { uiConfirm } from "./confirm";
import { t, td, tf, useLang, tn } from "./i18n";
import { curText } from "./money";   // E4-2：同事卡片里写死的示例日志「¥」跟企业本币（人民币 = 原样）
import FeishuSetup from "./FeishuSetup";
import AgentPixel, { agentPixelName } from "./AgentPixel";   // AI 同事像素动态头像
import { anyKept, openUploadVault } from "./UploadVault";   // 对话上传原件加密留存 7 天（与新版外壳同一个弹层）
import { ScanLine, scanKeep } from "./ScanBadge";   // 附件先查毒，气泡下显示「已查毒·安全」/「未启用查毒」
import { StepSummary, StepTrail, applyProgress, finalizeSteps, lastStepOf, stepText, type Step } from "./StepTrail";   // 对话进度一步步显示（与新版外壳同一个组件）
import { fitSyncPayload, liteConvs } from "./chatAtts";   // 保存对话：附件只剥 base64 留引用、步骤保留（与新版外壳同一份）
import { mergeInbox } from "./chatInbox";   // 批准后自动续办的结果由服务器追加进原会话（与新版外壳同一份）
import { RefAtt, saveObjectUrl } from "./OutputFile";   // 翻回旧对话按引用取回同事生成的文件
import AiNote from "./AiNote";   // 输入框下面一行「AI 同事可能会出错，重要信息请核对。」（与新版外壳同一个组件）
import { BigUploads, DropVeil, useChatAttach } from "./chatAttach";   // 拖放 / 粘贴 / 大文件分片与 2.0 对话中枢同一个钩子
// 5+1 AI 同事真头像（AI 生成·中国脸·统一画风）——按 agent key 映射

const GOLD = "#ffd9a0", AMBER = "#e88c4a", WARM = "#f3e6d4", DIM = "#b29a82";
const SERIF = "'Fraunces', serif", SANS = "'Hanken Grotesk', sans-serif";
const EASE = "cubic-bezier(.16,1,.3,1)";
const API_BASE = (import.meta as any).env?.VITE_API_BASE || "";

const AGENTS = [
  { k: "nova", n: "Nova", role: "中控调度", c: "#d97757", c2: "#b0573a", online: true, today: "今日调度 142",
    caps: ["意图识别", "任务分派", "风控把关", "项目进度", "工作汇报"],
    logs: ["全天 健康巡检 168 次", "协同分发 142 次", "拦截异常 0"], jobs: ["每 5 分钟 健康巡检", "每天 23:00 当日总结"] },
  { k: "aria", n: "Aria", role: "销售助理", c: "#e0a458", c2: "#c2853f", online: true, today: "今日报价 7",
    caps: ["报价单", "推广话术", "产品组合", "合同起草", "产品图"],
    logs: ["08:12 样例报价 ¥15,328", "10:40 演示实业主推款话术", "14:05 示范商贸组合方案"], jobs: ["每天 09:30 待报价检查"] },
  { k: "iris", n: "Iris", role: "客户管家", c: "#cf9b7a", c2: "#a8714f", online: true, today: "待跟进 5",
    caps: ["客户跟进", "自动跟进", "销售分析", "客户画像"],
    logs: ["09:00 样例 5/25 回访已排", "13:20 整理 8 条跟进", "16:48 高潜客户标记 3"], jobs: ["每 2 小时 待跟进检查", "每天 18:00 跟进汇总"] },
  { k: "atlas", n: "Atlas", role: "经营驾驶舱", c: "#c46a45", c2: "#9c4f2f", online: true, today: "本周报表 3",
    caps: ["周/月/季报", "库存建议", "经营决策"],
    logs: ["09:00 昨日 8 单 ¥125,320", "09:02 库存预警 A系列产品", "周报草稿已生成"], jobs: ["每天 09:00 昨日业绩", "周一 08:00 周报", "每月 1 号 月报"] },
  { k: "anan", n: "Ann", role: "AI 客服", c: "#d2a86a", c2: "#b08a48", online: true, today: "今日接待 38",
    caps: ["产品咨询", "服务问答", "知识库"],
    logs: ["10:22 访客咨询 主推款规格", "13:40 转接人工 1 例", "16:10 服务简报已生成"], jobs: ["对外 7×24 在线接待"] },
  { k: "mi", n: "Esther", role: "私人秘书", c: "#dba06a", c2: "#bb7e48", online: false, today: "今日转达 6",
    caps: ["日程提醒", "待办安排", "转达团队"],
    logs: ["09:30 晨会进展已汇总", "14:20 协调Atlas出快报", "17:00 今日工作已汇报老板"], jobs: ["每 5 分钟 团队进展收拢", "随时 老板交办即转达"] },
];
// 直接在输入框对话 = 和整个团队聊（Nova 分诊全员），记录与气泡都标「AI 团队」而非单个 Agent
const TEAM = { k: "team", n: "AI 团队", role: "全员 · 自动分诊", c: "#d97757", c2: "#b0573a", online: true };
const AG: any = { ...Object.fromEntries(AGENTS.map((a) => [a.k, a])), team: TEAM };

function greeting() {
  const h = new Date().getHours();
  return h < 6 ? "夜深了" : h < 11 ? "早上好" : h < 14 ? "中午好" : h < 18 ? "下午好" : "晚上好";
}

// 快捷动作（类 Claude·点击把指令填进对话框）
const QUICK = [
  { k: "quote", t: "出报价", icon: "doc", p: "帮我给客户出一张规范报价单" },
  { k: "talk", t: "写话术", icon: "chat", p: "帮我写一段推广话术" },
  { k: "biz", t: "查经营", icon: "chart", p: "看看本月经营情况怎么样" },
  { k: "client", t: "跟客户", icon: "users", p: "本周该回访哪些客户" },
  { k: "resume", t: "筛简历", icon: "filter", p: "帮我筛一批简历" },
];

function route(text: string): string {
  if (/报价|合同|话术|产品|组合|价格/.test(text)) return "aria";
  if (/跟进|客户|回访|复购|画像/.test(text)) return "iris";
  if (/经营|库存|报表|业绩|补货|复盘|数据/.test(text)) return "atlas";
  if (/简历|招聘|面试|候选/.test(text)) return "aria";
  if (/客服|咨询|售后/.test(text)) return "anan";
  if (/日程|提醒|安排|会议|秘书/.test(text)) return "mi";
  return "nova";
}
const DEMO_REPLY: any = {
  aria: "好的老板，我这就生成规范报价单（含税率·有效期·合规备注），稍后发您确认。",
  iris: "收到，我列出待跟进客户和上次沟通记录，并把回访提醒排进日程。",
  atlas: "马上为您汇总成交·新客·复购与库存预警，一屏看清，可一键导出 PDF。",
  anan: "好的，我来对接客户问询并按知识库专业作答。",
  mi: "明白，我帮您把日程和待办安排好，到点提醒。",
  nova: "好的，我先理解需求，再把这件事分派给对口的 AI 同事处理。",
};

function Ava({ a, size = 44, seed }: any) {
  useLang();
  // 六位同事 = 像素动态头像（AgentPixel·深底版）；「AI 团队」仍是原来的渐变圆标
  if (agentPixelName(a?.n)) return <AgentPixel agent={a.n} size={size} dark seed={seed} />;
  // 头像图已撤：统一用各自主题色渐变圆标+英文名首字母（Nova=N / Aria·Atlas·Ann=A 靠配色区分）
  return (
    <div style={{ width: size, height: size, borderRadius: 999, flex: "0 0 auto",
      background: `linear-gradient(135deg, ${a.c}, ${a.c2})`, display: "flex", alignItems: "center",
      justifyContent: "center", color: "#fff", fontWeight: 600, fontSize: size * 0.4, fontFamily: SANS,
      boxShadow: `inset 0 1px 0 rgba(255,255,255,.3)` }}>{(a?.n || "?")[0]}</div>
  );
}

function Ico({ n, s = 16, color = "currentColor" }: any) {
  useLang();
  const c: any = { width: s, height: s, viewBox: "0 0 24 24", fill: "none", stroke: color, strokeWidth: 1.7, strokeLinecap: "round" as const, strokeLinejoin: "round" as const };
  if (n === "doc") return <svg {...c}><path d="M6 3h8l4 4v14H6z" /><path d="M14 3v4h4" /><path d="M9 12h6M9 16h6" /></svg>;
  if (n === "chat") return <svg {...c}><path d="M4 5h16v11H9l-4 3z" /></svg>;
  if (n === "chart") return <svg {...c}><path d="M4 20V4" /><path d="M4 20h16" /><path d="M8 16v-4M12 16V8M16 16v-6" /></svg>;
  if (n === "users") return <svg {...c}><circle cx="9" cy="8" r="3.2" /><path d="M3.5 19a5.5 5.5 0 0 1 11 0" /><path d="M16 6.5a3 3 0 0 1 0 5.8M17.5 19a5 5 0 0 0-3-4.6" /></svg>;
  if (n === "filter") return <svg {...c}><path d="M4 5h16l-6 7v6l-4 2v-8z" /></svg>;
  if (n === "plus") return <svg {...c}><path d="M12 5v14M5 12h14" /></svg>;
  if (n === "vault") return <svg {...c}><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h4" /><path d="M14 3v5h5" /><path d="M19 8v2" /><circle cx="17" cy="17" r="4" /><path d="M17 15.2V17l1.2 1" /></svg>;
  if (n === "mic") return <svg {...c}><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" /></svg>;
  return null;
}

// ── 多会话本地持久化（按登录账号隔离·不同用户互不可见；后端另有永久存档）──
type Msg = {
  role: "user" | "ai"; agent?: string; text: string; action?: string;
  atts?: any[];                                        // 同事生成的文件：当场带 base64 内联；保存进历史 / 云同步时只留引用 ref（见 chatAtts）
  kind?: "tasks"; tid?: string;                       // 多任务执行动态块（本轮唯一 id）
  tasks?: { i: number; k: string; name: string; task: string; status: "run" | "done" | "fail" }[];
  files?: string[];                                    // 用户消息随带的附件名（渲染小标签）
  kept?: boolean;                                      // 附件原件已加密留存 7 天（标签下一句不打扰的提示）
  scans?: any[];                                       // 附件查毒结果（精简·ScanBadge.scanKeep）
  steps?: Step[];                                      // 这条回答用了哪几步（随本机历史与云同步保存·翻回旧对话「用了 N 步」照样能点开）
  resume?: { t: number };                              // 这一轮是审批单 #t 批准后系统自动续办的（服务器追加进来的）
  sid?: string;                                        // E7-3 服务器追加的那一条的编号（并会话时去重）
};

// 出图=飞书：渲染 AI 回复带回的生成物——图片内联显示、文档给下载（base64 data URI）。翻回旧对话时附件只剩引用（没有
// base64）→ RefAtt 按引用找服务器取回（过期 / 删了 → 一行灰字）
function MsgAtts({ atts }: { atts?: any[] }) {
  useLang();
  const list = Array.isArray(atts) ? atts : [];
  if (!list.length) return null;
  return (
    <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginTop: 8 }}>
      {list.map((a: any, i: number) => {
        const src = a?.b64 ? `data:${a.mime || "application/octet-stream"};base64,${a.b64}` : "";
        const name = String(a?.name || "文件");
        const isImg = String(a?.mime || "").startsWith("image/") && src;
        if (!src && a?.ref) {
          return <RefAtt key={i} att={a}
            chip={{ fontSize: 12, color: DIM, background: "rgba(255,255,255,0.06)", border: "1px solid rgba(255,255,255,0.12)", borderRadius: 10, padding: "6px 10px" }}
            link={{ fontSize: 13, color: GOLD, background: "rgba(255,200,140,0.08)", border: "1px solid rgba(255,200,140,0.25)", borderRadius: 10, padding: "8px 12px", display: "inline-flex", alignItems: "center", gap: 6 }}
            img={{ maxWidth: 260, maxHeight: 300, borderRadius: 12, border: "1px solid rgba(255,255,255,0.14)", cursor: "pointer", display: "block" }}
            sub={{ color: DIM, fontSize: 11 }}
            onOpen={saveObjectUrl} />;
        }
        if (a?.too_large || !src) {
          return <span key={i} style={{ fontSize: 12, color: DIM, background: "rgba(255,255,255,0.06)", border: "1px solid rgba(255,255,255,0.12)", borderRadius: 10, padding: "6px 10px" }}>📎 {name}{a?.too_large ? `（${t("文件较大，请在飞书查看")}）` : ""}</span>;
        }
        if (isImg) {
          return <a key={i} href={src} download={name} title={name} style={{ display: "inline-block" }}>
            <img src={src} alt={name} style={{ maxWidth: 260, maxHeight: 300, borderRadius: 12, border: "1px solid rgba(255,255,255,0.14)", cursor: "pointer", display: "block" }} />
          </a>;
        }
        if (String(a?.mime || "").startsWith("audio/")) {
          return <span key={i} style={{ display: "inline-flex", alignItems: "center", gap: 8, background: "rgba(255,255,255,0.06)", border: "1px solid rgba(255,255,255,0.12)", borderRadius: 10, padding: "6px 10px" }}>
            <audio controls src={src} style={{ height: 32, maxWidth: 240 }} />
            <a href={src} download={name} style={{ fontSize: 11, color: GOLD, textDecoration: "none" }}>{t("下载")}</a>
          </span>;
        }
        return <a key={i} href={src} download={name} style={{ fontSize: 13, color: GOLD, background: "rgba(255,200,140,0.08)", border: "1px solid rgba(255,200,140,0.25)", borderRadius: 10, padding: "8px 12px", textDecoration: "none", display: "inline-flex", alignItems: "center", gap: 6 }}>📎 {name} <span style={{ color: DIM, fontSize: 11 }}>{t("下载")}</span></a>;
      })}
    </div>
  );
}
// ── AI 回复的轻量 markdown 渲染（表格/加粗/链接/换行）：Agent 爱用 md 表格报产品清单，
// 原样显示全是竖线和星号。纯手工转 React 节点，不用 dangerouslySetInnerHTML（零 XSS 面）。──
function MdInline({ s }: { s: string }) {
  const parts: any[] = [];
  let rest = s, key = 0;
  const re = /\*\*([^*]+)\*\*|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/;
  for (;;) {
    const m = rest.match(re);
    if (!m || m.index === undefined) { if (rest) parts.push(rest); break; }
    if (m.index > 0) parts.push(rest.slice(0, m.index));
    if (m[1] !== undefined) parts.push(<b key={key++} style={{ color: "#fff" }}>{m[1]}</b>);
    else parts.push(<a key={key++} href={m[3]} target="_blank" rel="noreferrer" style={{ color: GOLD }}>{m[2]}</a>);
    rest = rest.slice(m.index + m[0].length);
    if (!rest) break;
  }
  return <>{parts}</>;
}

function MdText({ text }: { text: string }) {
  const lines = String(text || "").split("\n");
  const out: any[] = [];
  let i = 0, key = 0;
  while (i < lines.length) {
    const ln = lines[i];
    if (ln.trim().startsWith("|") && ln.trim().length > 2) {
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        const cells = lines[i].trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
        if (!cells.every((c) => /^:?-{2,}:?$/.test(c))) rows.push(cells);   // 跳过 |---|---| 分隔行
        i++;
      }
      out.push(
        <div key={key++} style={{ overflowX: "auto", margin: "6px 0" }}>
          <table style={{ borderCollapse: "collapse", fontSize: 13 }}>
            <tbody>{rows.map((r, ri) => (
              <tr key={ri}>{r.map((c, ci) => (
                <td key={ci} style={{ border: "1px solid rgba(255,255,255,.16)", padding: "4px 9px",
                  color: ri === 0 ? "#fff" : WARM, fontWeight: ri === 0 ? 600 : 400, whiteSpace: "nowrap" }}><MdInline s={c} /></td>
              ))}</tr>
            ))}</tbody>
          </table>
        </div>
      );
      continue;
    }
    // #标题 / - 列表 也渲染（同 LiquidChat 升级·深研类回复不再满屏 ##）
    const h = /^(#{1,4})\s+(.+)$/.exec(ln.trim());
    if (h) {
      out.push(<div key={key++} style={{ fontWeight: 700, fontSize: h[1].length <= 2 ? 15 : 14,
        color: "#fff", margin: "12px 0 4px" }}><MdInline s={h[2]} /></div>);
      i++; continue;
    }
    const li = /^[-·•]\s+(.+)$/.exec(ln.trim());
    if (li) {
      out.push(<div key={key++} style={{ display: "flex", gap: 8, margin: "2px 0" }}>
        <span style={{ color: GOLD, flex: "0 0 auto" }}>·</span>
        <span style={{ flex: 1 }}><MdInline s={li[1]} /></span></div>);
      i++; continue;
    }
    out.push(ln.trim()
      ? <div key={key++}><MdInline s={ln} /></div>
      : <div key={key++} style={{ height: 8 }} />);
    i++;
  }
  return <>{out}</>;
}

type Conv = { id: string; title: string; agent?: string | null; msgs: Msg[]; updated: number };
const convsKey = () => { try { return `qk_convs_${localStorage.getItem("qk_account") || "anon"}`; } catch { return "qk_convs_anon"; } };
const loadConvs = (): Conv[] => {
  try {
    const raw = JSON.parse(localStorage.getItem(convsKey()) || "[]");
    if (!Array.isArray(raw)) return [];
    // 消毒旧/损坏格式（缺 msgs/updated 会让历史抽屉 NaN 或整页崩）；
    // 执行中的任务块跨刷新已中断 → 标记失败，别永远转圈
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
    // 剥掉 base64 再持久化（大图会撑爆 localStorage 配额）；留附件引用（翻回旧对话按引用取回）与「用了 N 步」。
    localStorage.setItem(convsKey(), JSON.stringify(liteConvs(cs)));
  } catch { /* 隐私模式/超限 */ }
};
// 云同步(同账号跨设备共享聊天记录)：按会话粒度合并(同 id 取更新的那份)，两台设备各聊各的互不覆盖；atts 只剥 base64、留
// 引用,只同步轻量文本。远端条目先消毒(同 loadConvs 口径)：对方设备任务执行中推上来的"run"状态,在本机永远续不上→标失败别
// 转圈。
const sanitizeConv = (c: any): Conv => ({
  id: c.id, title: c.title || "新对话", agent: c.agent || "team",
  msgs: (Array.isArray(c.msgs) ? c.msgs : []).map((m: any) =>
    m?.tasks ? { ...m, tasks: m.tasks.map((tk: any) => (tk.status === "run" ? { ...tk, status: "fail" } : tk)) } : m),
  updated: c.updated || 0,
});
// 删除墓碑(自查)：没有墓碑,A 机删掉的会话会被云端/B 机的旧副本"复活"——用户刻意删除的聊天跨设备还魂=隐私问题。墓碑={会话
// id: 删除时刻}，合并时"删除晚于最后更新"的条目彻底不进列表。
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
    if ((dels[c.id] || 0) >= (c.updated || 0)) return;   // 删除晚于最后一条消息→确认死亡
    const prev = byId.get(c.id);
    if (!prev || (c.updated || 0) >= (prev.updated || 0)) byId.set(c.id, c);
  });
  return [...byId.values()].sort((a, b) => (b.updated || 0) - (a.updated || 0)).slice(0, 50);
};
// 云同步体积闸（1.6MB·UTF-8 字节）与逐级瘦身：chatAtts.fitSyncPayload（新旧两个外壳共用）
let _cid = 0;
const newId = () => `c${Date.now().toString(36)}${(_cid++).toString(36)}`;
const fmtTime = (t: number) => { const d = new Date(t); const p = (n: number) => `${n}`.padStart(2, "0"); return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`; };

export default function ChatHub({ ask, onAsked }: any = {}) {
  useLang();
  const { isMobile, hoverable } = useResponsive();
  const [q, setQ] = useState("");
  const [hov, setHov] = useState<string | null>(null);
  const [convs, setConvs] = useState<Conv[]>(loadConvs);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [showHistory, setShowHistory] = useState(false);
  const [typing, setTyping] = useState<string | null>(null);
  // 对话进度：正在办的这一轮的步骤（只在这一轮所属会话里显示·不持久化→刷新 / 切会话不残留）
  const [live, setLive] = useState<{ cid: string; tid: string; steps: Step[] } | null>(null);
  const [showTeam, setShowTeam] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const [pend, setPend] = useState<any[]>([]);       // 待发送附件（已识别成多模态块）
  const recRef = useRef<any>(null);
  const [rec, setRec] = useState(false);
  const [micHint, setMicHint] = useState("");
  const scroller = useRef<HTMLDivElement>(null);
  const inflightId = useRef<string | null>(null);  // 本轮新建会话 id（防两次近同时发送各建一段孤儿会话）
  const alive = useRef(true);                        // 组件存活标记（unmount 后不 setState）
  const hintTimer = useRef<any>(null);               // 语音提示自动清除定时器

  const active = convs.find((c) => c.id === activeId) || null;
  // 会话搜索:关键词匹配 标题+全部消息正文;纯日期样式(7月12)按当天筛。
  const [convQ, setConvQ] = useState("");
  const convsShown = (() => {
    const q = convQ.trim().toLowerCase();
    if (!q) return convs;
    const dm = q.match(/^(?:(\d{4})[-/年])?(\d{1,2})[-/月](\d{1,2})日?$/);
    if (dm) {
      const [, y, mo, d] = dm;
      return convs.filter((c) => {
        const dt = new Date(c.updated || 0);
        return (!y || dt.getFullYear() === Number(y)) && dt.getMonth() + 1 === Number(mo) && dt.getDate() === Number(d);
      });
    }
    return convs.filter((c) =>
      (c.title || "").toLowerCase().includes(q)
      || (c.msgs || []).some((m: any) => String(m.text || "").toLowerCase().includes(q)));
  })();
  const msgs = active?.msgs || [];

  // 演示态判定 + 真实数据（复审🟠：团队在线状态/活动/问候此前全写死）
  const demo = !hasBackend() || !isLoggedIn();
  const [online, setOnline] = useState<Record<string, boolean>>({});
  const [myName, setMyName] = useState("");
  useEffect(() => {
    if (demo) return;
    let stop = false;
    const load = async () => { try { const r = await api.agentsStatus(); if (!stop) setOnline(r?.agents || {}); } catch { /* ignore */ } };
    load();
    api.me().then((m: any) => { if (!stop) setMyName(m?.name || m?.account || ""); }).catch(() => {});
    const timer = setInterval(load, 30000);   // 每 30s 刷新真实在线状态
    return () => { stop = true; clearInterval(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // 某 agent 是否在线：真实态取后端真状态（加载中默认在线·避免闪全灰）；演示态用展示值
  const isOnline = (k: string) => (demo ? (AG[k]?.online ?? true) : (online[k] ?? true));
  const callName = myName || t("老板");   // 真实态用登录者真名，取不到再回落「老板」

  // ── 开箱上线引导（CDK 激活后·秘书Sue主持·真检索本地知识库）──
  const ONB_ID = "onboarding";
  const ONB_INTRO = t("您好，我是您的私人秘书 Esther。系统已激活，我正在为您检索识别本地知识库、逐项核对并分类归档资料。这个过程可能会有点久，请您耐心稍候片刻…");
  const ONB_VERIFY = t("资料已就位，我正在为您分类归档、逐项核实无误，马上就好…");
  const onbOpened = useRef(false);
  const onbLast = useRef<string>("");
  const [onbBusy, setOnbBusy] = useState(false);
  // 追加一条秘书气泡到引导会话（与上一条同文则去重，防跨会话重复弹）
  const pushOnb = (m: Msg) => setConvs((cs) => {
    const c = cs.find((x) => x.id === ONB_ID);
    if (c && c.msgs.length && c.msgs[c.msgs.length - 1].text === m.text) return cs;
    if (!c) return [{ id: ONB_ID, title: t("系统开箱引导"), agent: "mi", msgs: [m], updated: Date.now() }, ...cs];
    return cs.map((x) => (x.id === ONB_ID ? { ...x, msgs: [...x.msgs, m], updated: Date.now() } : x));
  });
  const [feishuOpen, setFeishuOpen] = useState(false);
  // 引导阶段 → 气泡下按钮：飞书注册/配置助手/上传完成
  const ONB_ACTION: Record<string, string | undefined> = {
    feishu_setup: "feishu-registered", feishu_config: "feishu-config",
    needs_upload: "upload-done", still_empty: "upload-done",
  };
  // 点「飞书注册完成」→ 通知后端进配置助手阶段（轮询会拉到 feishu_config 消息+按钮）
  const onbFeishuRegistered = async () => {
    if (onbBusy) return;
    setOnbBusy(true); setTyping("mi");
    try {
      const r = await api.onboardingFeishuRegistered();
      if (r?.message) { onbLast.current = r.state || "feishu_config"; pushOnb({ role: "ai", agent: "mi", text: r.message, action: ONB_ACTION[r.state] }); }
    } catch { hint(t("网络异常，请稍后重试")); }
    finally { setOnbBusy(false); setTyping((tp) => (tp === "mi" ? null : tp)); }
  };
  const onbSkipFeishu = async () => {
    if (onbBusy) return;
    setOnbBusy(true); setTyping("mi");
    try {
      const r = await api.onboardingSkipFeishu();
      if (r?.message) { onbLast.current = r.state || ""; pushOnb({ role: "ai", agent: "mi", text: r.message, action: ONB_ACTION[r.state] }); }
    } catch { hint(t("网络异常，请稍后重试")); }
    finally { setOnbBusy(false); setTyping((tp) => (tp === "mi" ? null : tp)); }
  };
  const onbUploadDone = async () => {
    if (onbBusy) return;
    setOnbBusy(true); setTyping("mi");
    try {
      const r = await api.onboardingUploadedDone();
      const st = r?.state || "";
      if (r?.message) pushOnb({ role: "ai", agent: "mi", text: r.message, action: st === "still_empty" ? "upload-done" : undefined });
      if (st === "ready") { onbLast.current = "ready"; try { localStorage.setItem("qk_onb_done", "1"); } catch { /* ignore */ } }
    } catch { /* ignore */ }
    finally { setOnbBusy(false); setTyping((tp) => (tp === "mi" ? null : tp)); }
  };
  useEffect(() => {
    if (demo) return;
    try { if (localStorage.getItem("qk_onb_done") === "1") return; } catch { /* ignore */ }
    let stop = false; let timer: any;
    const tick = async () => {
      try {
        const r = await api.onboarding();
        if (stop) return;
        const st = r?.state || "none";
        if (st === "none") return;                       // 未激活/无引导：不打扰
        if (onbLast.current === "ready") {               // 已就绪(含"我已上传完成"按钮触发)→停轮询，别空转
          stop = true; clearInterval(timer); return;
        }
        if (!onbOpened.current) {                         // 首次检测 → 自动展开 + 秘书开场"正在检索"
          onbOpened.current = true; onbLast.current = "indexing";
          setConvs((cs) => (cs.some((c) => c.id === ONB_ID) ? cs
            : [{ id: ONB_ID, title: t("系统开箱引导"), agent: "mi", msgs: [{ role: "ai" as const, agent: "mi", text: ONB_INTRO }], updated: Date.now() }, ...cs]));
          setActiveId(ONB_ID); setShowHistory(false); setTyping("mi");
        }
        if (st !== "indexing" && st !== onbLast.current && r?.message) {  // 真检索完 → 秘书报结果
          onbLast.current = st;
          setTyping((tp) => (tp === "mi" ? null : tp));
          if (st === "ready") {
            // 一道保险：先来一句"分类归档、逐项核实"的过渡，再报就绪（呼应后端真核对）
            pushOnb({ role: "ai", agent: "mi", text: ONB_VERIFY });
            setTyping("mi");
            const msg = r.message;
            setTimeout(() => {
              if (!alive.current) return;
              setTyping((tp) => (tp === "mi" ? null : tp));
              pushOnb({ role: "ai", agent: "mi", text: msg });
            }, 1600);
            try { localStorage.setItem("qk_onb_done", "1"); } catch { /* ignore */ }
            stop = true; clearInterval(timer);
          } else {
            pushOnb({ role: "ai", agent: "mi", text: r.message, action: ONB_ACTION[st] });
          }
        }
      } catch { /* ignore */ }
    };
    tick(); timer = setInterval(tick, 2500);
    return () => { stop = true; clearInterval(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {   // 防抖 400ms——SSE 每帧都 setConvs，别每帧全量序列化写盘
    const t0 = setTimeout(() => saveConvs(convs), 400);
    return () => clearTimeout(t0);
  }, [convs]);
  const cloudPulled = useRef(false);
  const delsRef = useRef<Tombs | null>(null);   // 懒加载：别每次渲染都读盘解析
  const getDels = (): Tombs => (delsRef.current ??= loadDels());
  const [pullDone, setPullDone] = useState(!hasBackend());   // 拉取完成前不推送——防空快照抢先清掉云端
  useEffect(() => {   // 云同步·拉取(挂载时一次)：同账号别的设备聊的也看得到(按会话合并,新者胜)
    if (cloudPulled.current || !hasBackend()) return;
    cloudPulled.current = true;
    api.convsPull().then((r: any) => {
      if (!r?.data) { if (r?.inbox) setConvs((cs) => mergeInbox(cs, r.inbox, getDels())); setPullDone(true); return; }   // 云端确实为空(从没同步过)=可以推
      try {
        const parsed = JSON.parse(r.data);
        const remote: any[] = Array.isArray(parsed) ? parsed : (parsed?.convs || []);
        const remoteDels: Tombs = Array.isArray(parsed) ? {} : (parsed?.dels || {});
        const dl = getDels();
        Object.entries(remoteDels).forEach(([id, ts]) => {   // 墓碑双向合并(取更晚)——删除跨设备生效
          if ((dl[id] || 0) < (ts as number)) dl[id] = ts as number;
        });
        saveDels(dl);
        setConvs((cs) => mergeInbox(mergeConvs(cs, remote, dl), r?.inbox, dl));   // E7-3：服务器追加的续办结果一并并进去
      } catch { /* 坏数据忽略,本地照用 */ }
      setPullDone(true);   // 只有拉取成功才放行推送——拉失败时推送会拿残缺本地覆盖云端
    }).catch(() => { cloudPulled.current = false; /* 拉不到→本次不推,下次挂载重试 */ });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {   // 云同步·推送(防抖 2s)：本地变更(含删除/清空)同步到账号云端,换设备接得上
    if (!hasBackend() || !pullDone) return;
    // 全空(无会话且无墓碑)不推：新设备拉取失败时,别拿空白把云端记录抹了(清空对话时墓碑非空,照推)
    if (!convs.length && !Object.keys(getDels()).length) return;
    const t = setTimeout(() => {
      try {
        delsRef.current = pruneDels(getDels());
        api.convsPush(fitSyncPayload(convs, getDels()), Date.now())
          .then((r: any) => { if (r && r.ok === false) api.reportError("chat-sync", String(r.note || "rejected")); })
          .catch(() => { /* 静默 */ });
      } catch { /* ignore */ }
    }, 2000);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [convs, pullDone]);
  // 审批单批准后系统自动续办的结果由服务器追加进原会话——收到新通知 / 窗口回到前台时轻量拉一次并进去（与新版外壳同一套）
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
  useEffect(() => { scroller.current?.scrollTo({ top: 1e6, behavior: "smooth" }); }, [msgs.length, typing]);
  useEffect(() => {                                  // 卸载/登出时停麦克风 + 清提示定时器，别让录音/setState 挂着
    alive.current = true;
    return () => {
      alive.current = false;
      try { recRef.current?.stop?.(); } catch { /* ignore */ }
      if (hintTimer.current) clearTimeout(hintTimer.current);
    };
  }, []);

  // 附件上传（+按钮 / 拖进来 / 粘贴共用）：真传后端识别成多模态块，随下一条消息带走。与 2.0 对话中枢同一个钩子（
  // chatAttach）——文件夹提示、分批、大视频分片续传、桌面本机直读、粘贴截图都一样
  const { uploading, smallBusy, armed, dragging, addFiles: doUpload, dropBind, onPaste, bigs, cancelBig, resumeBig } = useChatAttach({
    demo, arm: true, conv: () => activeId || inflightId.current || undefined,
    onItems: (items) => setPend((p) => [...p, ...items]), hint: (m, ms) => hint(m, ms),
  });

  // filesOverride：这一轮随消息带走的附件由调用方给（「最近 7 天上传的文件」重新读取）——不动输入框与待发附件
  const send = async (override?: string, filesOverride?: any[]) => {
    const text = (override ?? q).trim();
    const files = filesOverride ?? pend;       // 本轮随消息带走的附件（已识别）
    if (!text && !files.length) return;
    if (uploading) { hint(t("附件解析中，稍等片刻再发送")); return; }
    if (!filesOverride) { setQ(""); setPend([]); }
    const sel = selected;
    const convAgent = sel || "team";          // 会话归属：单聊某人 / 团队（全员·Nova 分诊）
    // 写入当前会话；没有当前会话则新建一段（标题=首句）
    // 会话 id：优先当前激活，其次复用本轮 in-flight（防两次近同时发送各建一段孤儿会话），都没有才新建
    let id = activeId || inflightId.current;
    if (!id) id = newId();
    inflightId.current = id;
    const cid = id;
    const shownText = text || t("（发送了附件）");
    const userMsg: Msg = { role: "user", text: shownText, ...(files.length ? { files: files.map((f: any) => String(f?.name || "文件")) } : {}),
      ...(anyKept(files) ? { kept: true } : {}), ...(scanKeep(files).length ? { scans: scanKeep(files) } : {}) };
    setConvs((cs) => cs.some((c) => c.id === cid)
      ? cs.map((c) => (c.id === cid ? { ...c, msgs: [...c.msgs, userMsg], updated: Date.now() } : c))
      : [{ id: cid, title: shownText.slice(0, 24), agent: convAgent, msgs: [userMsg], updated: Date.now() }, ...cs]);
    setActiveId(cid);
    setTyping(convAgent);
    // 登录 + 配了后端 → 真问真答（会话鉴权·后端派生 chat_id 隔离企业）；
    // 真实模式失败【不回落演示话术】(否则把假回复当真答·误导老板)——诚实报错。
    let reply: string;
    let atts: any[] = [];   // 出图=飞书：生成的图/PDF 随回复带回，内联渲染
    let replyAgent = convAgent;   // 默认按会话归属；done 帧带回实际应答人则用本人
    let sTidOut = "";       // 本轮流式打字机气泡的 tid（最终回复到达后用它替换掉气泡）
    let stepsAcc: Step[] = [];  // 对话进度：本轮收到的步骤（回答出来后收成「用了 N 步」）
    let turnTid = "";
    if (hasBackend() && isLoggedIn()) {
      const extra: any = {};
      const blocks = files.flatMap((f: any) => f?.blocks || []);
      const derived = files.map((f: any) => f?.derived).filter(Boolean);
      if (blocks.length) extra.content = blocks;
      if (derived.length) extra.derived = derived;
      extra.keep_files = true;   // 本界面会把同事生成的文件引用存进对话 → 服务器加密存一份（默认 90 天·只本人能取）
      const tid = newId();   // 本轮任务动态块唯一 id（更新状态用）
      turnTid = tid;
      setLive({ cid, tid, steps: [] });
      try {
        // 多任务分发（SSE）：拆任务→各同事并行→动态显示每人执行状态→汇总一条回复
        const sTid = tid + "s";   // 流式打字机气泡：snap 帧渐进渲染，done 后被最终回复替换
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
            const agentK = f.k && AG[f.k] ? f.k : convAgent;
            setConvs((cs) => cs.map((c) => {
              if (c.id !== cid) return c;
              const has = c.msgs.some((m: any) => m.tid === sTid);
              return { ...c, updated: Date.now(), msgs: has
                ? c.msgs.map((m: any) => (m.tid === sTid ? { ...m, text: f.snap } : m))
                : [...c.msgs, { role: "ai", agent: agentK, text: f.snap, tid: sTid } as any] };
            }));
          }
          if (Array.isArray(f?.plan) && f.plan.length > 1) {
            setTyping(null);   // 任务动态块接管等待动效
            const tasksMsg: Msg = { role: "ai", agent: convAgent, text: "", kind: "tasks", tid,
              tasks: f.plan.map((p: any) => ({ i: p.i, k: p.k || "nova", name: p.name || "", task: p.task || "", status: "run" as const })) };
            setConvs((cs) => cs.map((c) => (c.id === cid ? { ...c, msgs: [...c.msgs, tasksMsg], updated: Date.now() } : c)));
          }
          if (f?.task_done) {
            setConvs((cs) => cs.map((c) => c.id !== cid ? c : { ...c, msgs: c.msgs.map((m) =>
              m.tid === tid && m.tasks ? { ...m, tasks: m.tasks.map((tk) => tk.i === f.task_done.i ? { ...tk, status: f.task_done.ok ? "done" : "fail" } : tk) } : m) }));
          }
        });
        reply = done?.reply || t("团队暂时没接住，请稍后重试。");
        atts = Array.isArray(done?.attachments) ? done.attachments : [];
        if (done?.k && AG[done.k]) replyAgent = done.k;   // 单任务：归属到实际应答的同事（头像+名字）
      } catch (e1: any) {
        if (e1?.gotFrame) {
          // 已收到过帧=同事们已开工（报价/台账可能已执行）——绝不整单重放，诚实收尾
          reply = t("刚才连接中断了，交办的事同事可能已经办到一半——请到「历史会话」确认结果后再决定要不要重发。");
          api.reportError("对话中断", `stream-broke-after-frames:${e1?.status || e1?.message || "?"}`);
          reportUiError("ChatHub", "StreamBroken");
        } else {
          // 一帧都没收到=后端没开工 → 回落非流式重发，绝不丢消息
          try {
            const d = await api.ask(text || shownText, sel || "orchestrator", cid, extra);
            reply = d?.reply || t("团队暂时没接住，请稍后重试。");
            atts = Array.isArray(d?.attachments) ? d.attachments : [];
          } catch (e2: any) {
            // 后端 402/403 带的是写好的客户话术（积分不足/权限）——原来一律盖成「网络异常」，用户不知道该充值还是该找管理员。有
            // detail 就如实转达。
            reply = (e2?.detail && (e2?.status === 402 || e2?.status === 403))
              ? t(String(e2.detail))
              : t("网络异常或服务繁忙，请稍后重试。");
            // 客户只见友好话术；真实故障静默上报 → 暗线告警 （客户无感，你先知道）
            api.reportError("对话", `stream:${e1?.status || e1?.message || "?"} / ask:${e2?.status || e2?.message || "?"}`);
            reportUiError("ChatHub", e2?.status ? e2 : "NoResponse");
          }
        }
      }
    } else {
      await new Promise((res) => setTimeout(res, 650));
      reply = t(DEMO_REPLY[sel || route(text)] || DEMO_REPLY.nova);   // 纯演示态才用示例回复
    }
    setTyping(null);
    const fin = finalizeSteps(stepsAcc);   // 一步实事都没有 → 不挂「用了 N 步」
    if (turnTid) setLive((l) => (l && l.tid === turnTid ? null : l));
    // 最终回复替换流式打字机气泡（tid=本轮+s），避免同一条回复出现两份
    setConvs((cs) => cs.map((c) => (c.id === cid
      ? { ...c, msgs: [...c.msgs.filter((m: any) => !sTidOut || m.tid !== sTidOut), { role: "ai", agent: replyAgent, text: reply, atts, ...(fin ? { steps: fin } : {}) }], updated: Date.now() }
      : c)));
  };

  // 从模块详情转交过来的指令：自动发给对应 AI 同事
  // 「最近 7 天上传的文件」重新读取：弹层回调经 ref 取最新的 send（弹层开着时切了会话也发进当前对话）
  const sendRef = useRef(send);
  sendRef.current = send;
  const askedRef = useRef<string | null>(null);   // StrictMode 双跑/重挂载防重发
  useEffect(() => { if (ask && askedRef.current !== ask) { askedRef.current = ask; send(ask); onAsked?.(); } /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [ask]);

  const started = msgs.length > 0 || typing;
  const pick = (k: string) => { setSelected(k); setShowTeam(false); };
  // 收起：只回首页，对话保留在历史里（不再清空）
  const reset = () => { setActiveId(null); setSelected(null); setTyping(null); inflightId.current = null; };
  const newChat = () => { setActiveId(null); setSelected(null); setTyping(null); setShowHistory(false); inflightId.current = null; };
  const openConv = (id: string) => { setActiveId(id); setShowHistory(false); setSelected(null); inflightId.current = id; };
  const delConv = async (id: string) => {
    // 单击即删且墓碑跨设备永久生效——补二次确认
    if (!(await uiConfirm(t("删除这个会话？所有设备上都会一并删除，不可恢复。")))) return;
    const dl = getDels(); dl[id] = Date.now(); saveDels(dl);   // 记墓碑：删了就是删了,云端/别的设备不复活
    setConvs((cs) => cs.filter((c) => c.id !== id));
    if (activeId === id) { setActiveId(null); inflightId.current = null; }
  };
  const clearAll = async () => {
    // 清空=全部会话跨设备永久消失——必须确认并写明后果
    if (!(await uiConfirm(t("清空全部对话？所有设备上都会一并删除，不可恢复（后台留存的服务底账不受影响）。")))) return;
    const dl = getDels(); convs.forEach((c) => { dl[c.id] = Date.now(); }); saveDels(dl);
    setConvs([]); setActiveId(null); setShowHistory(false); inflightId.current = null;
  };
  // 语音输入：浏览器原生识别（Chrome 等），实时填进对话框；不支持则优雅提示
  const hint = (m: string, ms = 4000) => { setMicHint(m); if (hintTimer.current) clearTimeout(hintTimer.current); if (ms) hintTimer.current = setTimeout(() => { if (alive.current) setMicHint((h) => (h === m ? "" : h)); }, ms); };
  // 桌面(Electron)语音兜底：Web Speech 在 Electron 里靠 Google 云、无 key→转不出字。改成 录音→后端 whisper 转写。再点一下
  // 麦克风=结束录音并转写，结果填进对话框。语音只在本机处理。
  const recViaWhisper = async () => {
    if (rec) { try { recRef.current?.stop?.(); } catch { /* ignore */ } return; }  // 再点=结束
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
    try { mr.start(); } catch {
      hint(t("录音启动失败，请重试"));
      try { stream.getTracks().forEach((tk) => tk.stop()); } catch { /* ignore */ }   // 失败别让麦克风常亮
      recRef.current = null;
    }
  };

  const toggleMic = () => {
    const isDesktop = (() => { try { return !!(window as any).qkDesktop; } catch { return false; } })();
    const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    // 桌面端(或浏览器不支持 SR)→ 录音+whisper；浏览器有 SR → 实时识别（体验更好）。
    if (isDesktop || !SR) { void recViaWhisper(); return; }
    if (rec) { recRef.current?.stop(); return; }
    hint(t("正在启动麦克风…"), 0);   // 点击即反馈（权限请求期间也有提示）
    let r: any;
    try { r = new SR(); } catch { hint(t("语音初始化失败，请重试")); return; }
    r.lang = "zh-CN"; r.interimResults = true; r.continuous = false;
    r.onstart = () => { if (!alive.current) return; setRec(true); hint(t("🎙 正在听，请说话…"), 0); };
    r.onresult = (e: any) => { if (!alive.current) return; let t = ""; for (let i = 0; i < e.results.length; i++) t += e.results[i][0].transcript; setQ(t); };
    r.onend = () => { if (!alive.current) return; setRec(false); recRef.current = null; setMicHint(""); };
    r.onerror = (e: any) => {
      if (!alive.current) return;
      setRec(false); recRef.current = null;
      const err = e?.error || "";
      hint(
        err === "not-allowed" || err === "service-not-allowed" ? t("麦克风被禁用——请点地址栏的麦克风图标允许权限后重试")
          : err === "no-speech" ? t("没听到声音，请靠近麦克风再说一次")
          : err === "audio-capture" ? t("没检测到麦克风设备，请检查设备")
          : err === "network" ? t("语音识别需要联网，请检查网络后重试")
          : t("语音识别暂时不可用，可改用文字或上传语音文件"));
    };
    recRef.current = r;
    try { r.start(); } catch { /* 已在运行等异常 onerror 会兜 */ }
  };

  return (
    <div style={{ position: "absolute", inset: 0, display: "flex", flexDirection: "column",
      // 顶部 104：给「收起对话」胶囊(top 64+高度~30)让位，消息不再被盖（全尺寸适配）
      alignItems: "center", justifyContent: started ? "flex-end" : "center",
      // 底部含 safe-area：iPhone 灵动岛机型的 Home 指示条不压住团队栏（viewport-fit=cover 后必须让）
      padding: started ? "104px 20px calc(3vh + env(safe-area-inset-bottom))" : "80px 20px calc(3vh + env(safe-area-inset-bottom))",
      // 平时不接鼠标（底下是沉浸首页）；文件拖进窗口时武装成整块放置区（与 2.0 对话中枢一样整块都能放）
      pointerEvents: armed ? "auto" : "none" }} {...dropBind}>
      <DropVeil show={dragging} dark />

      {/* 飞书接入配置助手（开箱引导「打开配置助手」触发） */}
      {feishuOpen && <FeishuSetup onClose={() => setFeishuOpen(false)} />}

      {/* 我的 AI 团队（hover 展开 / 离开收回）。
          在文档流内排最后(order 99)而非钉死在底 3vh——展开时把输入框往上顶，任何窗口尺寸都不会盖住输入框。zIndex 10>输
          入框 9,悬浮名片仍在最上。 */}
      <div onMouseEnter={hoverable ? () => setShowTeam(true) : undefined} onMouseLeave={hoverable ? () => setShowTeam(false) : undefined}
        style={{ order: 99, flex: "0 0 auto", marginTop: 14, position: "relative", pointerEvents: "auto", zIndex: 10,
          display: "flex", flexDirection: isMobile ? "column-reverse" : "row", alignItems: "center", justifyContent: "center", gap: isMobile ? 12 : 16, maxWidth: "96vw" }}>
        <div onClick={() => setShowTeam((s) => !s)} style={{ display: "inline-flex", alignItems: "center", gap: 7, fontSize: 13, fontFamily: SANS, flex: "0 0 auto",
          color: showTeam ? "#fff" : "#e8d5bc", border: `1px solid rgba(255,200,140,${showTeam ? 0.5 : 0.22})`,
          background: `rgba(255,200,140,${showTeam ? 0.12 : 0.05})`, padding: "8px 15px", borderRadius: 999, cursor: "pointer" }}>
          {t("我的 AI 团队")} <span style={{ fontSize: 10 }}>{showTeam ? (isMobile ? "▼" : "◀") : (isMobile ? "▲" : "▶")}</span>
        </div>
        {showTeam && (
          <div style={{ display: "flex", flexDirection: "row", flexWrap: isMobile ? "wrap" : "nowrap", justifyContent: "center", gap: isMobile ? 10 : 16, maxWidth: isMobile ? "94vw" : "none" }}>
            {AGENTS.map((a, i) => (
              <div key={a.k} onClick={() => pick(a.k)} onMouseEnter={hoverable ? () => setHov(a.k) : undefined} onMouseLeave={hoverable ? () => setHov(null) : undefined}
                style={{ position: "relative", display: "flex", flexDirection: "column", alignItems: "center", gap: 6, width: isMobile ? 54 : 60, cursor: "pointer",
                  transform: hov === a.k ? "translateY(-3px)" : "none", transition: `all .2s ${EASE}`,
                  animation: `agentPop .45s ${(i * 0.08).toFixed(2)}s both` }}>
                <div style={{ borderRadius: Math.round((isMobile ? 42 : 46) * 0.3), animation: `${isOnline(a.k) ? "glowG" : "glowR"} 2.6s ${(i * 0.3).toFixed(2)}s ease-in-out infinite` }}>
                  <Ava a={a} size={isMobile ? 42 : 46} />
                </div>
                <div style={{ fontSize: 12, color: WARM, fontWeight: 500 }}>{t(a.n)}</div>
                <div style={{ fontSize: 10, color: isOnline(a.k) ? DIM : "#e85a50", lineHeight: 1.1, textAlign: "center" }}>{isOnline(a.k) ? t(a.role) : t("掉线")}</div>
                {hoverable && hov === a.k && (
                  <div style={{ position: "absolute", bottom: "calc(100% + 10px)", left: "50%", transform: "translateX(-50%)", width: 240, padding: "13px 15px", zIndex: 10,
                    // 矮窗口(手机横屏/极矮浏览器窗)名片会顶出屏幕上沿 → 限高+内部滚动(全尺寸矩阵实测抓到)
                    maxHeight: "min(62vh, 420px)", overflowY: "auto", boxSizing: "border-box",
                    background: "rgba(34,20,12,.9)", backdropFilter: "blur(18px)", WebkitBackdropFilter: "blur(18px)",
                    border: "1px solid rgba(255,184,104,.28)", borderRadius: 14, boxShadow: "0 12px 36px rgba(0,0,0,.5)", animation: `popIn .2s ${EASE} both` }}>
                    <div style={{ fontSize: 12.5, color: WARM, fontWeight: 600 }}>{t(a.n)} · {t(a.role)}</div>
                    <div style={{ fontSize: 11, color: isOnline(a.k) ? "#7fcf7a" : "#e85a50", marginBottom: 9 }}>{isOnline(a.k) ? t("● 在线") : t("● 掉线 · 重连中")}{demo ? ` · ${t(a.today)}` : ""}</div>
                    <div style={{ fontSize: 10, color: DIM, marginBottom: 5, letterSpacing: 1 }}>{t("能力")}</div>
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 5 }}>
                      {a.caps.map((cp: string) => <span key={cp} style={{ fontSize: 10.5, color: WARM, background: "rgba(255,200,140,.1)", border: "1px solid rgba(255,200,140,.22)", borderRadius: 999, padding: "3px 8px" }}>{t(cp)}</span>)}
                    </div>
                    {demo && (<>
                      <div style={{ fontSize: 10, color: DIM, margin: "10px 0 4px", letterSpacing: 1 }}>{t("今日工作")}</div>
                      {a.logs.map((l: string) => <div key={l} style={{ fontSize: 11, color: "rgba(243,230,212,.85)", padding: "1.5px 0" }}>· {curText(t(l))}</div>)}
                    </>)}
                    <div style={{ fontSize: 10, color: DIM, margin: "10px 0 4px", letterSpacing: 1 }}>{t("定时任务")}</div>
                    {a.jobs.map((j: string) => <div key={j} style={{ fontSize: 11, color: "rgba(178,154,130,.95)", padding: "1.5px 0" }}>⏰ {t(j)}</div>)}
                    <div style={{ fontSize: 10.5, color: "rgba(178,154,130,.9)", marginTop: 10, paddingTop: 8, borderTop: "1px solid rgba(255,255,255,.08)", lineHeight: 1.5 }}>{t("点头像直接单聊，或在飞书 @")} {t(a.n)} {t("说需求即派活。")}</div>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* 收起对话（started） */}
      {started && (
        <div onClick={reset} style={{ position: "absolute", top: 64, left: "50%", transform: "translateX(-50%)",
          pointerEvents: "auto", cursor: "pointer", fontSize: 12.5, color: DIM, display: "flex", alignItems: "center", gap: 6,
          border: "1px solid rgba(255,200,140,.2)", background: "rgba(255,200,140,.05)", padding: "6px 14px", borderRadius: 999 }}>
          ← {t("收起对话 · 回首页")}
        </div>
      )}

      {/* 历史对话：桌面=右缘 hover 滑出/移走收回；移动端=点按钮 */}
      {hoverable ? (
        <>
          <div onMouseEnter={() => setShowHistory(true)}
            style={{ position: "absolute", right: 0, top: 0, bottom: 0, width: 30, pointerEvents: "auto", cursor: "pointer", zIndex: 7 }} />
          <div style={{ position: "absolute", right: 14, top: "50%", transform: "translateY(-50%)",
            writingMode: "vertical-rl", fontSize: 11, letterSpacing: 3, color: "rgba(255,255,255,.3)",
            pointerEvents: "none", opacity: showHistory ? 0 : 1, transition: `opacity .4s ${EASE}`, zIndex: 6 }}>
            {t("历史对话")}{convs.length ? ` · ${convs.length}` : ""} ›
          </div>
        </>
      ) : (
        <div onClick={() => setShowHistory(true)} style={{ position: "absolute", top: 64, right: 16, pointerEvents: "auto", cursor: "pointer", zIndex: 8,
          fontSize: 12.5, color: DIM, display: "flex", alignItems: "center", gap: 6,
          border: "1px solid rgba(255,200,140,.2)", background: "rgba(255,200,140,.05)", padding: "6px 14px", borderRadius: 999 }}>
          ☰ {t("历史")}{convs.length ? ` · ${convs.length}` : ""}
        </div>
      )}

      {/* 历史对话抽屉：新建 / 切换 / 删除 / 清空全部 */}
      {showHistory && (
        <>
          {!hoverable && <div onClick={() => setShowHistory(false)} style={{ position: "fixed", inset: 0, zIndex: 11, background: "rgba(8,5,3,.5)", backdropFilter: "blur(3px)", WebkitBackdropFilter: "blur(3px)", pointerEvents: "auto" }} />}
          <div onMouseLeave={hoverable ? () => setShowHistory(false) : undefined}
            style={{ position: "fixed", top: 0, right: 0, bottom: 0, width: "min(320px, 88vw)", zIndex: 12, pointerEvents: "auto", boxSizing: "border-box",
            background: "rgba(28,17,10,.96)", backdropFilter: "blur(20px)", WebkitBackdropFilter: "blur(20px)", borderLeft: "1px solid rgba(255,184,104,.2)",
            display: "flex", flexDirection: "column",
            padding: "calc(20px + env(safe-area-inset-top)) 14px calc(20px + env(safe-area-inset-bottom))", animation: `histIn .35s ${EASE} both` }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
              <span style={{ fontSize: 14.5, color: WARM, fontWeight: 600, fontFamily: SERIF }}>{t("Lucia · 对话")}</span>
              {!hoverable && <span onClick={() => setShowHistory(false)} style={{ cursor: "pointer", color: DIM, fontSize: 18, lineHeight: 1 }}>✕</span>}
            </div>
            <div onClick={newChat} style={{ cursor: "pointer", display: "flex", alignItems: "center", gap: 9, fontSize: 13.5, color: WARM, fontWeight: 500,
              border: "1px solid rgba(255,200,140,.25)", background: "rgba(255,200,140,.06)", borderRadius: 12, padding: "10px 14px", marginBottom: 16 }}>
              <Ico n="plus" s={17} /> {t("新建对话")}
            </div>
            <input value={convQ} onChange={(e) => setConvQ(e.target.value)}
              placeholder={t("搜索对话：关键词或日期（如 07-12）")}
              style={{ width: "100%", boxSizing: "border-box", marginBottom: 10, padding: "8px 12px", fontSize: 12.5,
                color: WARM, background: "rgba(255,255,255,.05)", border: "1px solid rgba(255,200,140,.2)", borderRadius: 10, outline: "none" }} />
            <div style={{ fontSize: 11, color: DIM, letterSpacing: 1, margin: "0 4px 8px" }}>{convQ.trim() ? `${t("搜索结果")} · ${convsShown.length}` : t("最近")}</div>
            <div style={{ flex: 1, overflowY: "auto", display: "flex", flexDirection: "column", gap: 3 }}>
              {convsShown.length === 0 ? (
                <div style={{ fontSize: 12.5, color: DIM, textAlign: "center", marginTop: 24 }}>{convQ.trim() ? t("没有匹配的对话——试试别的关键词或日期") : t("还没有对话记录")}</div>
              ) : convsShown.map((c) => (
                <div key={c.id} onClick={() => openConv(c.id)} style={{ cursor: "pointer", display: "flex", alignItems: "center", gap: 8,
                  background: c.id === activeId ? "rgba(255,200,140,.12)" : "rgba(255,255,255,.04)", border: `1px solid ${c.id === activeId ? "rgba(255,200,140,.3)" : "transparent"}`, borderRadius: 10, padding: "9px 11px" }}>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontSize: 13, color: WARM, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{c.title ? td(c.title) : t("新对话")}</div>
                    <div style={{ fontSize: 10.5, color: DIM, marginTop: 2 }}>{t((AG[c.agent || "nova"]?.n) || "")} · {fmtTime(c.updated)} · {tn(c.msgs?.length || 0, "条")}</div>
                  </div>
                  <span onClick={(e) => { e.stopPropagation(); delConv(c.id); }} title={t("删除这段对话")} style={{ flex: "0 0 auto", cursor: "pointer", color: DIM, fontSize: 13, padding: "0 2px" }}>🗑</span>
                </div>
              ))}
            </div>
            {convs.length > 0 && (
              <div onClick={clearAll} style={{ cursor: "pointer", textAlign: "center", fontSize: 12, color: "#e85a50", marginTop: 10, padding: "8px", border: "1px solid rgba(232,90,80,.25)", borderRadius: 10 }}>{t("清空全部对话")}</div>
            )}
            <div style={{ fontSize: 10.5, color: DIM, textAlign: "center", marginTop: 10, lineHeight: 1.5 }}>{t("本机秒开 · 系统永久存档")}<br />{t("换设备可在「管理监控 · 历史会话」查全部")}</div>
          </div>
        </>
      )}

      {/* 对话流 */}
      {started && (
        <div ref={scroller} style={{ pointerEvents: "auto", width: "min(680px,94vw)", flex: 1, overflowY: "auto",
          display: "flex", flexDirection: "column", gap: 14, padding: "10px 4px 18px", maskImage: "linear-gradient(180deg, transparent, #000 7%)" }}>
          {msgs.map((m, i) => m.role === "user" ? (
            <div key={i} style={{ alignSelf: "flex-end", maxWidth: "78%", display: "flex", flexDirection: "column", alignItems: "flex-end", gap: 5 }}>
              <div style={{ background: `linear-gradient(135deg,${GOLD},${AMBER})`, color: "#3a1c08",
                padding: "11px 16px", borderRadius: "18px 18px 4px 18px", fontSize: 14.5, boxShadow: "0 6px 20px rgba(232,140,74,.25)" }}>{m.text}</div>
              {!!m.files?.length && (
                <div style={{ display: "flex", flexWrap: "wrap", gap: 5, justifyContent: "flex-end" }}>
                  {m.files.map((fn, j) => (
                    <span key={j} style={{ fontSize: 11.5, color: "#e8d5bc", background: "rgba(255,200,140,.1)", border: "1px solid rgba(255,200,140,.25)", borderRadius: 8, padding: "3px 8px" }}>📎 {fn}</span>
                  ))}
                </div>
              )}
              {!!m.files?.length && m.kept && <div style={{ fontSize: 11, color: DIM }}>{t("原件已加密保存 7 天，只有你能看到")}</div>}
              {!!m.files?.length && !!m.scans?.length && <ScanLine items={m.scans} style={{ justifyContent: "flex-end" }} />}
            </div>
          ) : m.kind === "tasks" ? (
            <div key={i} style={{ alignSelf: "flex-start", maxWidth: "86%", display: "flex", gap: 10 }}>
              <Ava a={AG[m.agent!] || AG.team} size={36} seed={i} />
              <div style={{ background: "rgba(255,255,255,0.06)", border: "1px solid rgba(255,255,255,0.12)", borderRadius: "4px 16px 16px 16px",
                padding: "10px 14px", minWidth: 240 }}>
                <div style={{ fontSize: 11.5, color: DIM, marginBottom: 8 }}>
                  {m.tasks?.every((tk) => tk.status !== "run") ? t("任务已完成 · 正在汇总") : t("任务分派 · 团队执行中")}
                </div>
                {(m.tasks || []).map((tk) => (
                  <div key={tk.i} style={{ display: "flex", alignItems: "center", gap: 8, padding: "4px 0" }}>
                    <Ava a={AG[tk.k] || AG.team} size={20} />
                    <span style={{ fontSize: 12.5, color: WARM, fontWeight: 600, flex: "0 0 auto" }}>{t(tk.name)}</span>
                    <span style={{ fontSize: 12, color: DIM, flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{tk.task}</span>
                    {(() => {   // 对话进度：这件事正在做的那一步（只在这一轮还没办完时显示）
                      const ls = tk.status === "run" && live && live.tid === m.tid ? lastStepOf(live.steps, tk.i) : undefined;
                      return ls ? <span style={{ fontSize: 11.5, color: DIM, flex: "0 1 auto", maxWidth: 160, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{stepText(ls)}</span> : null;
                    })()}
                    {tk.status === "run" ? (
                      <span style={{ display: "inline-flex", gap: 3, flex: "0 0 auto" }}>
                        {[0, 1, 2].map((d) => <span key={d} style={{ width: 4, height: 4, borderRadius: 999, background: GOLD, animation: `blink 1.2s ${d * 0.2}s infinite` }} />)}
                      </span>
                    ) : tk.status === "done" ? (
                      <span style={{ color: "#7fcf7a", fontSize: 13, flex: "0 0 auto" }}>✓</span>
                    ) : (
                      <span style={{ color: "#ff8c80", fontSize: 12, flex: "0 0 auto" }}>✗</span>
                    )}
                  </div>
                ))}
              </div>
            </div>
          ) : (
            <div key={i} style={{ alignSelf: "flex-start", maxWidth: "82%", display: "flex", gap: 10 }}>
              <Ava a={AG[m.agent!] || AG.team} size={36} seed={i} />
              <div>
                <div style={{ fontSize: 11.5, color: DIM, margin: "2px 0 4px 2px" }}>{t((AG[m.agent!] || AG.team).n)} · {t((AG[m.agent!] || AG.team).role)}</div>
                <div style={{ background: "rgba(255,255,255,0.09)", color: WARM, padding: "11px 15px", borderRadius: "4px 18px 18px 18px",
                  fontSize: 14.5, lineHeight: 1.6, border: "1px solid rgba(255,255,255,0.12)", backdropFilter: "blur(12px)" }}>
                  {live && live.cid === activeId && m.tid === live.tid + "s" && live.steps.length > 0
                    ? <div style={{ marginBottom: 8 }}><StepTrail steps={live.steps} tone="warm" /></div>
                    : <StepSummary steps={m.steps} tone="warm" />}
                  {m.resume?.t ? <div data-qk-resume style={{ fontSize: 11.5, color: DIM, marginBottom: 6 }}>{tf("审批单 #{n} 批准后自动续办", { n: m.resume.t })}</div> : null}
                  <MdText text={m.text} />
                </div>
                {(m.action === "upload-done" || m.action === "feishu-registered" || m.action === "feishu-config") && (
                  <button
                    onClick={m.action === "upload-done" ? onbUploadDone : m.action === "feishu-registered" ? onbFeishuRegistered : () => setFeishuOpen(true)}
                    disabled={onbBusy} style={{ marginTop: 8, cursor: onbBusy ? "default" : "pointer",
                    fontSize: 13, fontWeight: 600, color: "#3a1c08", background: `linear-gradient(135deg,${GOLD},${AMBER})`, opacity: onbBusy ? 0.6 : 1,
                    border: "none", borderRadius: 999, padding: "8px 18px" }}>
                    {onbBusy ? t("请稍候…") : m.action === "upload-done" ? t("我已全部上传完成") : m.action === "feishu-registered" ? t("飞书注册完成") : t("打开配置助手")}
                  </button>
                )}
                {m.action === "feishu-registered" && (
                  <span onClick={onbBusy ? undefined : onbSkipFeishu}
                    style={{ marginLeft: 10, fontSize: 12.5, color: DIM, cursor: onbBusy ? "default" : "pointer", textDecoration: "underline" }}>
                    {t("暂不用飞书 · 直接开工")}
                  </span>
                )}
                <MsgAtts atts={m.atts} />
              </div>
            </div>
          ))}
          {typing && (
            <div style={{ alignSelf: "flex-start", display: "flex", gap: 10, alignItems: live?.steps.length ? "flex-start" : "center" }}>
              <Ava a={AG[typing] || AG.team} size={36} />
              <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-start", minWidth: 0 }}>
                <div style={{ display: "flex", gap: 4, padding: "12px 14px", background: "rgba(255,255,255,0.09)", borderRadius: "4px 18px 18px 18px", border: "1px solid rgba(255,255,255,0.12)" }}>
                  {[0, 1, 2].map((d) => <span key={d} style={{ width: 6, height: 6, borderRadius: 999, background: DIM, animation: `blink 1.2s ${d * 0.2}s infinite` }} />)}
                </div>
                {live && live.cid === activeId && <StepTrail steps={live.steps} tone="warm" />}
              </div>
            </div>
          )}
        </div>
      )}

      {/* 问候（无对话） */}
      {!started && (
        <>
          <div style={{ fontFamily: SERIF, fontSize: "clamp(28px,4vw,46px)", fontWeight: 600, color: WARM, letterSpacing: 1, textShadow: "0 2px 44px rgba(232,140,74,.4)", marginBottom: 6 }}>
            {t(greeting())}{t("，")}{td(callName)}
          </div>
          <div style={{ fontSize: 14, color: DIM, marginBottom: 30 }}>{t("你的 AI 团队随时待命 · 说一句，他们去办")}</div>
        </>
      )}

      {/* selected 提示 */}
      {selected && (
        <div style={{ pointerEvents: "auto", display: "flex", alignItems: "center", gap: 8, marginBottom: 12,
          background: "rgba(255,200,140,.1)", border: "1px solid rgba(255,200,140,.28)", borderRadius: 999, padding: "6px 8px 6px 14px", fontSize: 12.5, color: WARM }}>
          {t("正在和")} <b style={{ color: GOLD }}>{t(AG[selected].n)}</b> {t("聊")}
          <span onClick={() => setSelected(null)} style={{ cursor: "pointer", width: 20, height: 20, borderRadius: 999, display: "flex", alignItems: "center", justifyContent: "center", background: "rgba(255,255,255,.1)", color: DIM }}>✕</span>
        </div>
      )}

      {/* 语音状态/错误提示（点了麦克风看得到发生什么） */}
      {micHint && (
        <div style={{ pointerEvents: "auto", position: "relative", zIndex: 9, marginBottom: 8, fontSize: 12.5,
          color: rec ? "#7fcf7a" : "#e8b878", background: "rgba(34,20,12,.78)", border: "1px solid rgba(255,184,104,.28)",
          borderRadius: 999, padding: "6px 15px", backdropFilter: "blur(10px)", WebkitBackdropFilter: "blur(10px)" }}>
          {micHint}
        </div>
      )}

      {/* 待发送附件（已识别）chips：名字 + ✕ 移除；解析中转圈 */}
      {bigs.length > 0 && (
        <div style={{ pointerEvents: "auto", position: "relative", zIndex: 9, width: "min(680px,94vw)" }}>
          <BigUploads list={bigs} onCancel={cancelBig} onResume={resumeBig} dark />
        </div>
      )}
      {(pend.length > 0 || smallBusy) && (
        <div style={{ pointerEvents: "auto", position: "relative", zIndex: 9, width: "min(680px,94vw)", display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 8 }}>
          {pend.map((f: any, i: number) => (
            <span key={i} style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, color: WARM,
              background: "rgba(255,200,140,.1)", border: "1px solid rgba(255,200,140,.3)", borderRadius: 10, padding: "5px 10px" }}>
              {f.kind === "image" ? "🖼" : f.kind === "video" ? "🎬" : f.kind === "audio" ? "🎙" : "📄"} {f.name}
              {f.note ? <span style={{ color: "#e8b878", fontSize: 11 }}>⚠</span> : null}
              <span onClick={() => setPend((p) => p.filter((_, j) => j !== i))} style={{ cursor: "pointer", color: DIM, fontSize: 13, lineHeight: 1 }}>✕</span>
            </span>
          ))}
          {smallBusy && (
            <span style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, color: DIM,
              background: "rgba(255,255,255,.06)", border: "1px solid rgba(255,255,255,.14)", borderRadius: 10, padding: "5px 10px" }}>
              {[0, 1, 2].map((d) => <span key={d} style={{ width: 4, height: 4, borderRadius: 999, background: DIM, animation: `blink 1.2s ${d * 0.2}s infinite` }} />)}
              {t("识别附件中…（视频较慢，请稍候）")}
            </span>
          )}
        </div>
      )}

      {/* 对话框：+ 上传 / 输入 / 语音 / 发送（zIndex 9 凌驾右缘 hover 触发区·防遮挡语音/发送按钮）
          支持把任意文件/图片/视频直接拖进对话框、或截图后 Ctrl+V 粘贴 */}
      <div
        style={{ pointerEvents: "auto", position: "relative", zIndex: 9, width: "min(680px,94vw)", display: "flex", alignItems: "center", gap: 6,
        background: dragging ? "rgba(255,200,140,.14)" : "rgba(34,20,12,.5)", backdropFilter: "blur(22px)", WebkitBackdropFilter: "blur(22px)",
        border: `1px solid rgba(255,184,104,${dragging ? 0.7 : 0.3})`, borderRadius: 20, padding: "10px 12px", transition: "background .15s, border-color .15s",
        boxShadow: "0 0 50px rgba(208,90,46,.18), inset 0 1px 0 rgba(255,220,170,.12)" }}>
        <input ref={fileRef} type="file" multiple style={{ display: "none" }}
          onChange={(e) => { void doUpload(e.target.files); e.target.value = ""; }} />
        <button onClick={() => fileRef.current?.click()} aria-label={t("上传图片/视频/文档")} title={t("发任意文件 / 图片 / 视频（可拖进来、可粘贴）")}
          style={{ flex: "0 0 auto", width: 38, height: 38, borderRadius: 11, border: "none", cursor: "pointer",
            background: "rgba(255,255,255,.06)", color: DIM, display: "flex", alignItems: "center", justifyContent: "center" }}><Ico n="plus" s={19} /></button>
        {hasBackend() && isLoggedIn() && (
          <button onClick={() => openUploadVault((item) => { void sendRef.current(t("重新读取原件"), [item]); })}
            aria-label={t("最近 7 天上传的文件")} title={t("最近 7 天上传的文件")}
            style={{ flex: "0 0 auto", width: 38, height: 38, borderRadius: 11, border: "none", cursor: "pointer",
              background: "rgba(255,255,255,.06)", color: DIM, display: "flex", alignItems: "center", justifyContent: "center" }}><Ico n="vault" s={18} /></button>
        )}
        <input value={q} onChange={(e) => setQ(e.target.value)}
          onPaste={onPaste}
          onKeyDown={(e) => {
            if (e.key !== "Enter") return;
            // 中文输入法拼音选词的回车不触发发送（中途提交）
            if ((e.nativeEvent as any).isComposing || (e.nativeEvent as any).keyCode === 229) return;
            // 发送键设置：ctrl_enter 需配合 Ctrl/⌘，否则普通 Enter 发送
            let sk = "enter"; try { sk = localStorage.getItem("qk_send_key") || "enter"; } catch { /* 隐私模式 */ }
            if (sk === "ctrl_enter") { if (e.ctrlKey || e.metaKey) send(); } else send();
          }}
          placeholder={selected ? `${t("和")} ${t(AG[selected].n)} ${t("聊…")}` : t("问问你的 AI 团队…（也可发图片 / 视频 / 语音）")}
          style={{ flex: 1, minWidth: 0, background: "transparent", border: "none", outline: "none", color: WARM, fontSize: 15, fontFamily: SANS }} />
        <button onClick={toggleMic} aria-label={t("语音输入")} title={rec ? t("停止录音") : t("语音输入")} style={{ flex: "0 0 auto", width: 38, height: 38, borderRadius: 11, border: "none", cursor: "pointer",
          background: rec ? "rgba(232,90,80,.22)" : "rgba(255,255,255,.06)", color: rec ? "#ff8c80" : DIM, display: "flex", alignItems: "center", justifyContent: "center",
          animation: rec ? "recPulse 1.1s ease-in-out infinite" : "none", transition: "background .2s, color .2s" }}><Ico n="mic" s={18} /></button>
        <button onClick={() => send()} aria-label={t("发送")} style={{ flex: "0 0 auto", width: 40, height: 40, borderRadius: 12, border: "none", cursor: "pointer",
          background: `linear-gradient(135deg,${GOLD},${AMBER})`, color: "#3a1c08", fontSize: 17, fontWeight: 700, boxShadow: "0 0 20px rgba(232,140,74,.4)" }}>➤</button>
      </div>

      {/* AI 可能出错的声明（浅色弱字·与下面信任条同一档颜色） */}
      <AiNote color="rgba(178,154,130,.75)" style={{ pointerEvents: "auto", position: "relative", zIndex: 9, width: "min(680px,94vw)", marginTop: 9, fontSize: 11.5 }} />

      {/* 场景引导：你说一句 → AI 团队做完 */}
      {!started && (
        <div style={{ pointerEvents: "none", textAlign: "center", marginTop: 22 }}>
          <div style={{ fontSize: 13.5, color: "rgba(243,230,212,.8)", letterSpacing: 0.5 }}>{t("你只管说一句话，AI 团队替你做完 ——")}</div>
          <div style={{ fontSize: 12, color: "rgba(178,154,130,.85)", marginTop: 6, lineHeight: 1.7 }}>
            {t("「给老客户报个价」→ 出报价单　·　「这个月经营怎么样」→ 出简报　·　「催一下回款」→ 发跟进")}
          </div>
        </div>
      )}

      {/* 快捷动作（无对话·类 Claude） */}
      {!started && (
        <div style={{ pointerEvents: "auto", display: "flex", gap: 10, flexWrap: "wrap", justifyContent: "center", marginTop: 18 }}>
          {QUICK.map((it) => (
            <span key={it.k} onMouseEnter={() => setHov("q" + it.k)} onMouseLeave={() => setHov(null)} onClick={() => send(t(it.p))}
              style={{ cursor: "pointer", fontSize: 13, color: hov === "q" + it.k ? "#fff" : "#e8d5bc", display: "flex", alignItems: "center", gap: 7,
                border: `1px solid rgba(255,200,140,${hov === "q" + it.k ? 0.5 : 0.2})`, background: `rgba(255,200,140,${hov === "q" + it.k ? 0.14 : 0.05})`,
                padding: "8px 16px", borderRadius: 999, transition: "all .2s ease" }}>
              <Ico n={it.icon} s={15} /> {t(it.t)}
            </span>
          ))}
        </div>
      )}

      {/* 信任条 */}
      {!started && (
        <div style={{ pointerEvents: "none", display: "flex", gap: 18, flexWrap: "wrap", justifyContent: "center", marginTop: 20, fontSize: 11.5, color: "rgba(178,154,130,.7)" }}>
          <span>⚡ {t("秒级响应")}</span><span>🔒 {t("企业级加密")}</span><span>🏠 {t("数据不外流")}</span><span>🌙 {t("7×24 不打烊")}</span>
        </div>
      )}

      <style>{`
        @keyframes blink { 0%,60%,100% { opacity:.25 } 30% { opacity:1 } }
        @keyframes glowG { 0%,100% { box-shadow: 0 0 6px 1px rgba(127,207,122,.3) } 50% { box-shadow: 0 0 20px 6px rgba(127,207,122,.85) } }
        @keyframes glowR { 0%,100% { box-shadow: 0 0 6px 1px rgba(232,90,80,.32) } 50% { box-shadow: 0 0 20px 6px rgba(232,90,80,.9) } }
        @keyframes teamIn { from { opacity:0; transform: translateX(-12px) } to { opacity:1; transform: none } }
        @keyframes popIn { from { opacity:0 } to { opacity:1 } }
        @keyframes agentPop { from { opacity:0 } to { opacity:1 } }
        @keyframes recPulse { 0%,100% { box-shadow: 0 0 0 0 rgba(232,90,80,.55) } 70%,100% { box-shadow: 0 0 0 7px rgba(232,90,80,0) } }
        @keyframes histIn { from { opacity:0; transform: translateX(24px) } to { opacity:1; transform: none } }
      `}</style>
    </div>
  );
}
