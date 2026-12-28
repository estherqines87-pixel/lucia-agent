// 通知中心（重做）。唯一入口=右上角铃铛（右下角悬浮铃铛已去掉；新通知到达=右上角几秒自动消失的轻提示，见 NotifyWatcher）。
// 视觉=减法标准：白底一层卡片 + 1px 细边；紫只给当前页签/主按钮/文字链接；次要按钮=描边；动效只说明状态。每条=来源同事
// 头像首字母 + 一行标题 + 两行摘要 + 类型·同事·相对时间；点一条=确定性跳到对应页（绝不丢给 AI）。顶部分段筛选（全部/未
// 读/各类型·带数量·只出有数据的档）、按天分组吸顶日期头（今天/昨天/10月8日 周三）、类型做成小标签、行内时间只留时分（日
// 期在分组头）。
import { useEffect, useState, type CSSProperties, type ReactNode } from "react";
import Morph from "./Morph";   // 审批按钮变形
import { createPortal } from "react-dom";
import { t, td, tdSeg, useLang } from "./i18n";
import { curText } from "./money";   // E4-2：演示通知里写死的「¥」跟本币（公开演示版英 / 马界面显示 RM）
import type { NotifyKind, NotifyView } from "./notifyFormat";
import SegSlide from "./SegSlide";
import { groupByDay, hm, QsDay, toDate } from "./listKit";
import AgentPixel, { agentPixelName } from "./AgentPixel";   // AI 同事像素动态头像
import UndoableActions from "./UndoableActions";   // 可撤销的自动操作

const FONT = '"Inter", -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif';
const C = {
  ink: "#18171d", ink2: "#55535f", ink3: "#8d8a99", line: "#f2f0f6", bd: "#ebe9f1",
  acc: "#6d28d9", accSoft: "#f2edfc", hover: "#f7f6fa", obd: "#d9d5e3", obtn: "#2a2733",
};

const KIND_LABEL: Record<NotifyKind, string> = { approval: "审批", price: "价格变动", flow: "流程提醒", system: "系统" };
const KIND_SHORT: Record<NotifyKind, string> = { approval: "审批", price: "价格", flow: "流程", system: "系统" };   // 筛选条用短名（400px 面板放得下）
const KIND_ICON: Record<NotifyKind, ReactNode> = {
  approval: <><rect x="6" y="3" width="12" height="18" rx="2" /><path d="m9 12 2 2 4-4" /></>,
  price: <><path d="M20 12l-8 8-8-8V4h8z" /><path d="M8.5 8.5h.01" /></>,
  flow: <><circle cx="6" cy="6" r="2.5" /><circle cx="18" cy="18" r="2.5" /><path d="M8.5 6H15a3 3 0 0 1 0 6H9a3 3 0 0 0 0 6h6.5" /></>,
  system: <><circle cx="12" cy="12" r="9" /><path d="M12 8h.01M11 12h1v5h1" /></>,
};

export function KindIcon({ kind, size = 13, color = "currentColor" }: { kind: NotifyKind; size?: number; color?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"
      style={{ flex: "0 0 auto" }} aria-hidden>{KIND_ICON[kind] || KIND_ICON.system}</svg>
  );
}

// 来源是六位 AI 同事之一 → 像素动态头像（AgentPixel）；系统/认不出的来源仍是原来的系统图标/首字母
export function AgentAvatar({ name, size = 32, seed }: { name: string; size?: number; seed?: number | string }) {
  const sys = !name || name === "系统";
  if (!sys && agentPixelName(name)) return <AgentPixel agent={name} size={size} seed={seed} />;
  return (
    <span aria-hidden style={{ width: size, height: size, borderRadius: "50%", flex: "0 0 auto", display: "inline-flex",
      alignItems: "center", justifyContent: "center", background: "#f1eff6", color: C.ink2,
      fontSize: Math.round(size * 0.42), fontWeight: 600 }}>
      {sys ? <KindIcon kind="system" size={Math.round(size * 0.5)} /> : Array.from(t(name))[0]?.toUpperCase()}{/* E5-3：外文界面取译名首字（原来取中文首字「内」） */}
    </span>
  );
}

export function relTime(ts: number): string {
  const n0 = Number(ts) || 0; if (!n0) return "";
  const d = Date.now() / 1000 - n0;
  if (d < 60) return t("刚刚");
  if (d < 3600) return `${Math.floor(d / 60)} ${t("分钟前")}`;
  if (d < 86400) return `${Math.floor(d / 3600)} ${t("小时前")}`;
  if (d < 172800) return t("昨天");
  const dt = new Date(n0 * 1000);
  return `${String(dt.getMonth() + 1).padStart(2, "0")}-${String(dt.getDate()).padStart(2, "0")}`;
}

const clamp = (lines: number): CSSProperties => ({ display: "-webkit-box", WebkitLineClamp: lines, WebkitBoxOrient: "vertical", overflow: "hidden" });

const obtn: CSSProperties = { height: 28, boxSizing: "border-box", padding: "0 10px", borderRadius: 8, fontSize: 12.5, fontWeight: 500,
  display: "inline-flex", alignItems: "center", gap: 5, background: "#fff", border: `1px solid ${C.obd}`, color: C.obtn, cursor: "pointer", whiteSpace: "nowrap" };
const pbtn: CSSProperties = { ...obtn, background: C.acc, border: "1px solid transparent", color: "#fff", fontWeight: 600 };

export type NotifyPanelProps = {
  items: NotifyView[];
  demo?: boolean;
  narrow?: boolean;
  /** 该条能否直接批/驳（老板 + 单子仍待批）；null=不显示按钮也不写结果（列表没拉到 / 认不出状态时别猜「已处理」） */
  decideState: (n: NotifyView) => null | "pending" | "approve" | "reject" | "done";
  /** 已决单的结果文字（区分批准 / 驳回，批准再按续办结果写）；不传 → 「已批准」/「已驳回」 */
  resultText?: (n: NotifyView, ds: "approve" | "reject") => string;
  onDecide: (n: NotifyView, action: "approve" | "reject") => Promise<void> | void;
  /** 只能在专属预览里批准的单（对外发布单）：「批准」换成「去预览」，驳回照旧 */
  previewOnly?: (n: NotifyView) => boolean;
  onPreview?: (n: NotifyView) => void;
  /** 审批续办产出、渠道里没能直接给到的文件（回执里写着「在这条通知上点『下载文件』」）——点了下载，不用重发原话 */
  onFiles?: (n: NotifyView) => Promise<void> | void;
  /** 该条点了去哪（返回空=不跳·只展开） */
  canGo: (n: NotifyView) => boolean;
  onGo: (n: NotifyView) => void;
  onReadOne: (n: NotifyView) => void;
  onReadAll: () => void;
  onDelete: (n: NotifyView) => void;
  onClear: () => void;
  onClose: () => void;
  onSummarize?: () => void;
};

export default function NotifyPanel(p: NotifyPanelProps) {
  useLang();
  const [tab, setTab] = useState<string>("all");   // all / unread / 某一类型
  const [open, setOpen] = useState<Record<number, boolean>>({});
  const [oldOpen, setOldOpen] = useState(false);
  const [busy, setBusy] = useState<number>(0);
  const unreadN = p.items.filter(x => x.unread).length;
  const dm = (s: string) => (p.demo ? curText(s) : s);   // 只动演示数据（翻译之后再换符号）；真实通知原样
  const list = tab === "all" ? p.items : tab === "unread" ? p.items.filter(x => x.unread) : p.items.filter(x => x.kind === tab);
  const kindN = (k: string) => p.items.filter(x => x.kind === k).length;
  const tabs: Array<[string, string]> = [["all", `${t("全部")} ${p.items.length}`], ...(unreadN ? [["unread", `${t("未读")} ${unreadN > 99 ? "99+" : unreadN}`] as [string, string]] : []),
    ...(Object.keys(KIND_LABEL) as NotifyKind[]).filter(k => kindN(k) > 0 && kindN(k) < p.items.length).map((k): [string, string] => [k, `${t(KIND_SHORT[k])} ${kindN(k)}`])];
  useEffect(() => { if (!tabs.some(([k]) => k === tab)) setTab("all"); });   // 未读读完/某类清空 → 那一档消失时回到「全部」
  const fresh = list.filter(x => !x.stale);
  const older = list.filter(x => x.stale);

  const decide = async (n: NotifyView, action: "approve" | "reject") => {
    if (busy) return;   // 防连点（与审批页同一套 decide·另有 apprBusyRef 二道闸）
    setBusy(n.id || -1);
    try { await p.onDecide(n, action); } finally { setBusy(0); }
  };
  const getFiles = async (n: NotifyView) => {
    if (busy || !p.onFiles) return;
    setBusy(n.id || -1);
    try { await p.onFiles(n); } finally { setBusy(0); }
  };
  // 回执里写明了「在这条通知上点『下载文件』」的审批单（后端已把文件暂存 7 天）才出这个按钮E9-2：英 / 马发起人的回执写「
  // Generated N file(s) … click "Download files"」/「N fail dijana … "Muat turun fail"」（后端 approval_lang.files_line）
  const hasFiles = (n: NotifyView) => !!p.onFiles && !!n.ticket && ((/生成了\s*\d+\s*份文件/.test(n.body || "") && (n.body || "").includes("下载文件"))
    || (/Generated \d+ files?\b/.test(n.body || "") && (n.body || "").includes("Download files"))
    || (/\d+ fail dijana/.test(n.body || "") && (n.body || "").includes("Muat turun fail")));

  const row = (n: NotifyView, i: number, grouped = true) => {
    const go = p.canGo(n);
    const more = !!n.body && n.body.replace(/\s+/g, "") !== `${n.title}${n.summary}`.replace(/\s+/g, "") && n.body.length > (n.summary || "").length + 8;
    const ds0 = n.actionable && n.ticket ? p.decideState(n) : null;
    const ds = ds0 === "done" ? null : ds0;   // 认不出是批准还是驳回：不写笼统的「已处理」
    const pv = ds === "pending" && !!p.previewOnly?.(n);   // 对外发布单：去内容中心预览里确认（确定性跳页）
    return (
      <div key={n.id || `i${i}`} className="qk-ntf-row" role="button" tabIndex={0}
        onClick={() => { p.onReadOne(n); if (go) p.onGo(n); else setOpen(o => ({ ...o, [n.id]: !o[n.id] })); }}
        onKeyDown={e => { if (e.key === "Enter") { p.onReadOne(n); if (go) p.onGo(n); } }}
        style={{ display: "flex", gap: 12, padding: "12px 16px", borderTop: i ? `1px solid ${C.line}` : "none", cursor: "pointer",
          position: "relative" }}>
        <AgentAvatar name={n.agent} seed={n.id} />
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <span style={{ flex: 1, minWidth: 0, fontSize: 14, fontWeight: n.unread ? 650 : 500, color: C.ink, whiteSpace: "nowrap",
              overflow: "hidden", textOverflow: "ellipsis" }}>{dm(td(n.title))}</span>
            {n.unread && <span title={t("未读")} style={{ width: 7, height: 7, borderRadius: "50%", background: C.acc, flex: "0 0 auto" }} />}
          </div>
          {/* 点开后摘要与全文各显示一遍=同一段话两遍 → 展开时只显示全文 */}
          {!!n.summary && !(open[n.id] && more) && <div style={{ fontSize: 13, lineHeight: 1.5, color: C.ink2, marginTop: 3, wordBreak: "break-word",
            ...(open[n.id] ? {} : clamp(2)) }}>{dm(tdSeg(n.summary))}</div>}
          {open[n.id] && more && <div style={{ fontSize: 13, lineHeight: 1.6, color: C.ink2, marginTop: 6, whiteSpace: "pre-wrap", wordBreak: "break-word",
            padding: "8px 10px", background: C.hover, borderRadius: 8 }}>{dm(tdSeg(n.body))}</div>}
          <div style={{ display: "flex", alignItems: "center", gap: 6, marginTop: 6, fontSize: 12, color: C.ink3 }}>
            <span className="qs-kind" style={{ marginRight: 1, display: "inline-flex", alignItems: "center", gap: 4 }}><KindIcon kind={n.kind} size={11} />{t(KIND_LABEL[n.kind] || "系统")}</span>
            <span>{n.agent === "系统" ? t("系统") : t(n.agent)}</span>
            {!!n.ts && <><span>·</span><span style={{ fontVariantNumeric: "tabular-nums" }}>{grouped ? hm(toDate(n.ts)) : relTime(n.ts)}</span></>}
            {more && <span onClick={e => { e.stopPropagation(); setOpen(o => ({ ...o, [n.id]: !o[n.id] })); }}
              className="qk-link" style={{ marginLeft: "auto", color: C.acc, cursor: "pointer" }}>{open[n.id] ? t("收起") : t("详情")}</span>}
          </div>
          {ds && (
            <div style={{ display: "flex", gap: 8, marginTop: 10, alignItems: "center" }} onClick={e => e.stopPropagation()}>
              <Morph k={ds}>{ds === "pending" ? (<>
                {pv ? <span className="qk-pri" role="button" onClick={() => p.onPreview?.(n)} style={pbtn}>{t("去预览")}</span>
                  : <span className="qk-pri" role="button" aria-disabled={!!busy} onClick={() => decide(n, "approve")}
                  style={{ ...pbtn, opacity: busy ? .55 : 1, cursor: busy ? "default" : "pointer" }}>{t("批准")}</span>}
                <span className="qk-obtn" role="button" aria-disabled={!!busy} onClick={() => decide(n, "reject")}
                  style={{ ...obtn, opacity: busy ? .55 : 1, cursor: busy ? "default" : "pointer" }}>{t("驳回")}</span>
              </>) : (
                <span className={`qk-result ${ds === "reject" ? "no" : "ok"}`}><i>{ds === "reject" ? "✕" : "✓"}</i>
                  {p.resultText ? p.resultText(n, ds === "reject" ? "reject" : "approve") : ds === "reject" ? t("已驳回") : t("已批准")}</span>
              )}</Morph>
            </div>
          )}
          {hasFiles(n) && (
            <div style={{ display: "flex", gap: 8, marginTop: 10, alignItems: "center" }} onClick={e => e.stopPropagation()}>
              <span className="qk-obtn" role="button" aria-disabled={!!busy} onClick={() => getFiles(n)}
                style={{ ...obtn, opacity: busy ? .55 : 1, cursor: busy ? "default" : "pointer" }}>
                <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 4v11M7 10l5 5 5-5M5 20h14" /></svg>
                {t("下载文件")}
              </span>
            </div>
          )}
        </div>
        {!p.demo && (
          <span className="qk-ntf-del" role="button" title={t("删除")} aria-label={t("删除")}
            onClick={e => { e.stopPropagation(); p.onDelete(n); }}
            style={{ position: "absolute", top: 10, right: 10, width: 22, height: 22, borderRadius: 6, display: "flex", alignItems: "center",
              justifyContent: "center", color: C.ink3, cursor: "pointer" }}>
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M6 6l12 12M18 6 6 18" /></svg>
          </span>
        )}
      </div>
    );
  };

  const shell: CSSProperties = p.narrow
    ? { position: "fixed", inset: 0, zIndex: 9000, background: "#fff", display: "flex", flexDirection: "column", fontFamily: FONT }
    : { position: "absolute", top: 54, right: "min(96px, 3vw)", width: "min(400px, calc(100vw - 24px))", maxHeight: "min(640px, calc(100vh - 80px))",
        zIndex: 20, background: "#fff", border: `1px solid ${C.bd}`, borderRadius: 14, fontFamily: FONT,
        boxShadow: "0 12px 32px rgba(20,16,40,.12), 0 2px 6px rgba(20,16,40,.06)", display: "flex", flexDirection: "column",
        overflow: "hidden", animation: "qkDown .2s ease both" };

  const empty = (
    <div style={{ padding: "48px 24px", textAlign: "center", color: C.ink3, display: "flex", flexDirection: "column", alignItems: "center", gap: 10 }}>
      <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="#c4c0d0" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
        <path d="M18 8a6 6 0 1 0-12 0c0 7-3 9-3 9h18s-3-2-3-9" /><path d="M13.7 21a2 2 0 0 1-3.4 0" /></svg>
      <span style={{ fontSize: 13.5 }}>{tab === "unread" ? t("没有未读通知") : tab !== "all" ? t("这一类暂时没有通知") : t("暂无通知，审批、价格变动和流程提醒会出现在这里")}</span>
    </div>
  );

  const body = (
    <div data-qk-notify-panel className={p.narrow ? "qk-calm" : undefined} onClick={e => e.stopPropagation()} style={shell}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "14px 16px 0" }}>
        <span style={{ fontSize: 15, fontWeight: 650, color: C.ink, flex: 1 }}>{t("通知")}</span>
        <span className="qk-obtn" role="button" onClick={() => p.onReadAll()} style={{ ...obtn, opacity: unreadN ? 1 : .5 }}>
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m4 12 5 5L20 6" /></svg>
          {t("全部已读")}
        </span>
        {!p.demo && !!p.items.length && (
          <span role="button" className="qk-ntf-txt" onClick={() => p.onClear()} style={{ fontSize: 12.5, color: C.ink3, cursor: "pointer", padding: "4px 4px" }}>{t("清空")}</span>
        )}
        {/* 关闭按钮任何宽度都在（原来只有窄屏抽屉才画 ✕，宽屏面板只能点外面关·Esc 由 LiquidApp 兜）*/}
        <span role="button" aria-label={t("关闭")} onClick={() => p.onClose()} style={{ width: 28, height: 28, borderRadius: 8, display: "flex", alignItems: "center", justifyContent: "center", color: C.ink2, cursor: "pointer" }}>
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M6 6l12 12M18 6 6 18" /></svg>
        </span>
      </div>
      <div style={{ padding: "10px 16px 12px", borderBottom: `1px solid ${C.bd}` }}>
        <SegSlide size="sm" value={tab} options={tabs} onChange={setTab} label={t("筛选")} />
      </div>
      <div style={{ flex: 1, minHeight: 0, overflowY: "auto" }}>
        <UndoableActions demo={p.demo} />
        {!list.length ? empty : (<>
          {groupByDay(fresh, (n) => n.ts || null).map((g) => (
            <section key={g.key + tab} className="qk-ntf-grp">
              <div style={{ padding: "0 16px" }}><QsDay label={g.label} n={g.rows.length} sticky /></div>
              {g.rows.map((n, i) => row(n, i))}
            </section>
          ))}
          {!!older.length && (
            <div role="button" onClick={() => setOldOpen(v => !v)} style={{ padding: "10px 16px", borderTop: fresh.length ? `1px solid ${C.line}` : "none",
              fontSize: 12.5, color: C.ink3, cursor: "pointer", display: "flex", alignItems: "center", gap: 6 }}>
              {oldOpen ? t("收起更早的通知") : `${t("更早的通知")} · ${older.length}`}
              <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" style={{ transform: oldOpen ? "rotate(180deg)" : "none", transition: "transform .15s" }}><path d="m6 9 6 6 6-6" /></svg>
            </div>
          )}
          {oldOpen && older.map((n, i) => <div key={`o${n.id || i}`} style={{ opacity: .72 }}>{row(n, i + 1, false)}</div>)}
        </>)}
      </div>
      {p.onSummarize && !!p.items.length && (
        <div style={{ borderTop: `1px solid ${C.bd}`, padding: "10px 16px", display: "flex", justifyContent: "center" }}>
          <span role="button" className="qk-link" onClick={() => p.onSummarize?.()} style={{ fontSize: 12.5, color: C.acc, cursor: "pointer" }}>{t("让团队汇总讲给我 →")}</span>
        </div>
      )}
    </div>
  );
  // 窄屏=全宽抽屉：挂到 body（顶栏的层叠上下文压不住会话抽屉等浮层）
  return p.narrow && typeof document !== "undefined" ? createPortal(body, document.body) : body;
}
