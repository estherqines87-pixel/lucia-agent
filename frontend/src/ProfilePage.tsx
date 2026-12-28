// 个人设置面板（追加账户/设备与会话/动态头像）。版式=Claude 设置同构：左侧分区导航 + 右侧「分区标题 + 一行一项（左标签+
// 灰色说明·右控件）+ 1px 细分隔线」；表格类（会话/设备）用列表头；390 宽全屏单列（分区改顶部页签·表格改卡片行）。视觉=
// 减法标准（白底一层卡片·紫只给主按钮/当前分区/开关开态/文字链接·次要=描边按钮·危险=描边红字）；动效=有目的：入场淡入错
// 峰、开关弹性、保存状态平滑、确认弹窗缩放淡入、上传进度环；只动 transform/opacity；尊重 prefers-reduced-motion。命令式
// 挂载（openProfilePanel）→ LiquidApp 只需在用户菜单调一行。
import { useCallback, useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { createRoot, type Root } from "react-dom/client";
import { t, td, useLang } from "./i18n";
import { forceSignedOut, profileApi, uploadAvatar } from "./api";
import { HABIT_CATEGORY, HABIT_STATUS, habitBasis, habitText, type Habit } from "./ColleagueHabits";   // 同事性格养成
import { uiConfirm } from "./confirm";   // 删「同事记住的你的习惯」先确认
import McpTokens from "./McpTokens";   // 接入我的 AI 工具（个人接入令牌）
import { ScanLine } from "./ScanBadge";
import { demoUnavailable } from "./publicDemo";   // 公开演示版：个人资料 / 账户 / 二次验证 / 设备都不提供（只在 __PUBLIC_DEMO__ 里用）
import {
  AnyUserAvatar, MyAvatar, PRESETS, ensureProfile, isRealSession, normalizeProfile, putProfile, reloadProfile,
  useProfileStore, useReducedMotion, type Profile,
} from "./profileAvatar";

export { AnyUserAvatar, MyName } from "./profileAvatar";

const FONT = '"Inter", -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif';
const MONO = 'ui-monospace, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace';
const C = {
  ink: "#18171d", ink2: "#55535f", ink3: "#8d8a99", line: "#f2f0f6", bd: "#ebe9f1", inBd: "#e3e0ea",
  acc: "#6d28d9", accSoft: "#f2edfc", hover: "#f7f6fa", obd: "#d9d5e3", obtn: "#2a2733", red: "#d93f3f", bg: "#f6f5f9",
};

type Section = "profile" | "account" | "devices";
export type OpenProfileOpts = { demo?: boolean; name?: string; role?: string; section?: Section };

export const JOB_ROLES: { code: string; label: string }[] = [
  { code: "owner_exec", label: "老板/管理者" }, { code: "sales", label: "销售" }, { code: "service", label: "客户服务" },
  { code: "finance", label: "财务" }, { code: "hr", label: "人事" }, { code: "operations", label: "运营" },
  { code: "engineering", label: "技术" }, { code: "other", label: "其他" },
];

const MAX_BYTES = 10 * 1024 * 1024;
const OK_TYPES = ["image/png", "image/jpeg", "image/webp", "image/gif", "image/apng", "video/mp4", "video/quicktime"];
const OK_EXT = /\.(png|jpe?g|webp|gif|apng|mp4|mov)$/i;

// ── 样式注入（一次）──
const CSS = `
.qkp-root{font-family:${FONT};color:${C.ink};-webkit-font-smoothing:antialiased}
.qkp-root *{box-sizing:border-box}
@keyframes qkpFade{from{opacity:0}to{opacity:1}}
@keyframes qkpPop{from{opacity:0;transform:translateY(8px) scale(.985)}to{opacity:1;transform:none}}
@keyframes qkpRise{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
@keyframes qkpDlg{from{opacity:0;transform:scale(.96)}to{opacity:1;transform:none}}
@keyframes qkpSpin{to{transform:rotate(360deg)}}
@keyframes qkpSlide{from{opacity:0;transform:translateY(-8px)}to{opacity:1;transform:none}}
@keyframes qkpSheen{0%{opacity:.55}50%{opacity:1}100%{opacity:.55}}
.qkp-rise{animation:qkpRise .34s cubic-bezier(.2,.7,.2,1) both}
.qkp-btn{transition:border-color .15s,color .15s}
.qkp-btn-o:hover:not(:disabled){border-color:${C.acc}!important;color:${C.acc}!important}
.qkp-btn-d:hover:not(:disabled){border-color:${C.red}!important}
.qkp-btn-p:hover:not(:disabled){opacity:.92}
.qkp-in{transition:border-color .15s,box-shadow .15s}
.qkp-in:focus{outline:none;border-color:${C.acc}!important;box-shadow:0 0 0 3px ${C.accSoft}}
.qkp-nav{transition:background .15s}
.qkp-nav:hover{background:${C.hover}}
.qkp-tile{transition:border-color .15s,transform .2s cubic-bezier(.34,1.56,.64,1)}
.qkp-tile:hover{border-color:${C.obd}!important;transform:translateY(-2px)}
.qkp-x:hover{background:${C.hover}}
.qkp-link{color:${C.acc};cursor:pointer;background:none;border:none;padding:0;font:inherit}
.qkp-link:hover{text-decoration:underline}
.qkp-skel{background:#f1eff6;border-radius:6px;animation:qkpSheen 1.4s ease-in-out infinite}
@media (prefers-reduced-motion: reduce){.qkp-root,.qkp-root *{animation:none!important;transition:none!important}}
`;
function ensureCss() {
  if (typeof document === "undefined" || document.getElementById("qkp-css")) return;
  const s = document.createElement("style"); s.id = "qkp-css"; s.textContent = CSS; document.head.appendChild(s);
}

function useVw(): number {
  const [w, setW] = useState(() => (typeof window !== "undefined" ? window.innerWidth : 1200));
  useEffect(() => { const f = () => setW(window.innerWidth); window.addEventListener("resize", f); return () => window.removeEventListener("resize", f); }, []);
  return w;
}
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
// cancelled=再验身小框被取消（api.withReauth）——不是失败，照实说
const errText = (e: any, dflt: string) => (e?.cancelled ? t("未完成身份验证，操作已取消") : e?.detail ? t(String(e.detail)) : (e?.status ? t(dflt) : t("连不上服务器，请检查网络后重试")));

/** 后端时间（已换算企业时区的 ISO·带偏移）→ 直接取本地部分 YYYY-MM-DD HH:mm；数字=秒/毫秒时间戳。 */
export function fmtTs(v: any): string {
  if (v == null || v === "") return "—";
  if (typeof v === "string") {
    const m = v.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/);
    if (m) return `${m[1]} ${m[2]}`;
    if (/^\d{4}-\d{2}-\d{2}$/.test(v)) return v;
    return v;
  }
  const n = Number(v); if (!n) return "—";
  const d = new Date(n > 1e12 ? n : n * 1000);
  const p2 = (x: number) => String(x).padStart(2, "0");
  return `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())} ${p2(d.getHours())}:${p2(d.getMinutes())}`;
}
function fmtDay(v: any): string { return fmtTs(v).slice(0, 10); }
export function relWhen(v: any): string {
  let ms = 0;
  if (typeof v === "number") ms = v > 1e12 ? v : v * 1000;
  else if (typeof v === "string") ms = Date.parse(v);
  if (!ms || Number.isNaN(ms)) return "";
  const d = (Date.now() - ms) / 1000;
  if (d < 60) return t("刚刚");
  if (d < 3600) return `${Math.floor(d / 60)} ${t("分钟前")}`;
  if (d < 86400) return `${Math.floor(d / 3600)} ${t("小时前")}`;
  return fmtTs(v);
}
const loc = (s: any) => { const v = String(s || "").trim(); return !v || v === "未知" ? t("未知") : v.split(" · ").map((x) => td(x)).join(" · "); };   // 国家/城市名逐段译（原来只译「未知」）

// ── 基础控件 ──
const btnBase: CSSProperties = { height: 32, padding: "0 13px", borderRadius: 8, fontSize: 13, fontWeight: 500, fontFamily: FONT,
  display: "inline-flex", alignItems: "center", justifyContent: "center", gap: 6, cursor: "pointer", whiteSpace: "nowrap", flex: "0 0 auto" };
function Btn({ kind = "o", onClick, disabled, children, title, small, style }: { kind?: "o" | "p" | "d"; onClick?: () => void; disabled?: boolean; children: ReactNode; title?: string; small?: boolean; style?: CSSProperties }) {
  const s: CSSProperties = kind === "p"
    ? { ...btnBase, background: C.acc, border: `1px solid ${C.acc}`, color: "#fff", fontWeight: 600 }
    : kind === "d" ? { ...btnBase, background: "#fff", border: `1px solid ${C.obd}`, color: C.red }
      : { ...btnBase, background: "#fff", border: `1px solid ${C.obd}`, color: C.obtn };
  return (
    <button type="button" title={title} disabled={disabled} onClick={onClick} className={`qkp-btn qkp-btn-${kind}`}
      style={{ ...s, ...(small ? { height: 28, padding: "0 10px", fontSize: 12.5 } : {}), ...(disabled ? { opacity: 0.45, cursor: "not-allowed" } : {}), ...style }}>
      {children}
    </button>
  );
}

function Switch({ on, disabled, onChange, label }: { on: boolean; disabled?: boolean; onChange: (v: boolean) => void; label: string }) {
  return (
    <button type="button" role="switch" aria-checked={on} aria-label={label} disabled={disabled} onClick={() => !disabled && onChange(!on)}
      style={{ position: "relative", width: 38, height: 22, borderRadius: 11, border: "none", padding: 0, cursor: disabled ? "not-allowed" : "pointer",
        background: "#dcd9e3", flex: "0 0 auto", opacity: disabled ? 0.6 : 1, overflow: "hidden" }}>
      <span style={{ position: "absolute", inset: 0, borderRadius: 11, background: C.acc, opacity: on ? 1 : 0, transition: "opacity .2s ease" }} />
      <span style={{ position: "absolute", top: 3, left: 3, width: 16, height: 16, borderRadius: "50%", background: "#fff",
        boxShadow: "0 1px 2px rgba(20,16,40,.25)", transform: on ? "translateX(16px)" : "none",
        transition: "transform .38s cubic-bezier(.34,1.56,.64,1)" }} />
    </button>
  );
}

// 加载 = 3×3 像素绕圈（全站同一种·pixel.css 的 qk-pxspin；颜色跟随传入色）
function Spinner({ color = C.ink3 }: { color?: string }) {
  return <span aria-hidden className="qk-pxspin" style={{ color }} />;
}
function Check({ size = 13, color = "#15803d" }: { size?: number; color?: string }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="m5 12.5 4.5 4.5L19 7.5" /></svg>;
}

type SaveSt = { s: "idle" | "saving" | "saved" | "error"; msg?: string };
function SaveState({ st }: { st: SaveSt }) {
  const [shown, setShown] = useState<SaveSt>(st);
  useEffect(() => { if (st.s !== "idle") setShown(st); }, [st]);
  const vis = st.s !== "idle";
  return (
    <span aria-live="polite" style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12.5, fontWeight: 500,
      color: shown.s === "error" ? C.red : shown.s === "saved" ? "#15803d" : C.ink3, opacity: vis ? 1 : 0, transition: "opacity .35s ease",
      transform: vis ? "none" : "translateY(2px)" }}>
      {shown.s === "saving" ? <><Spinner /> {t("保存中…")}</> : shown.s === "saved" ? <><Check /> {t("已保存")}</> : shown.s === "error" ? (shown.msg || t("保存失败，请稍后重试")) : null}
    </span>
  );
}

function Row({ label, desc, children, stack, narrow, delay = 0, last, warn }: { label: ReactNode; desc?: ReactNode; children?: ReactNode; stack?: boolean; narrow?: boolean; delay?: number; last?: boolean; warn?: ReactNode }) {
  const col = stack || narrow;
  return (
    <div className="qkp-rise" style={{ animationDelay: `${delay}ms`, padding: "18px 0", borderBottom: last ? "none" : `1px solid ${C.line}`,
      display: "flex", flexDirection: col ? "column" : "row", alignItems: col ? "stretch" : "center", justifyContent: "space-between", gap: col ? 12 : 24 }}>
      <div style={{ minWidth: 0, flex: col ? "0 0 auto" : "1 1 auto" }}>
        <div style={{ fontSize: 14, fontWeight: 500, color: C.ink, lineHeight: 1.4 }}>{label}</div>
        {desc && <div style={{ fontSize: 12.5, color: C.ink3, marginTop: 3, lineHeight: 1.55 }}>{desc}</div>}
        {warn && <div style={{ fontSize: 12.5, color: "#c2410c", marginTop: 6, lineHeight: 1.55 }}>{warn}</div>}
      </div>
      {children != null && <div style={{ flex: col ? "0 0 auto" : "0 0 auto", display: "flex", alignItems: "center", gap: 8, justifyContent: col ? "flex-start" : "flex-end", minWidth: 0, flexWrap: "wrap" }}>{children}</div>}
    </div>
  );
}

// 数据备份（只给老板·后端 me_security.backup）：服务器每日备份脚本的结果——最要紧的是没配口令时 CONVO_ENC_KEY 没进备份
function backupHint(c: string): string {
  switch (c) {
    case "no_pass": return t("备份没有加密口令，服务器 .env 里的 CONVO_ENC_KEY（会话与平台授权的加密钥匙）没进备份：请在服务器上配一个备份口令，或把这把钥匙抄到离线处");
    case "no_offsite": return t("备份只留在这台服务器上，机器坏了备份一起丢：建议配云端离机");
    case "kv_failed": return t("缓存库快照没做成（登录会话、功能开关、平台授权在里面），请查服务器上的 backup.log");
    case "media_no_room": return t("素材备份因磁盘余量不够被跳过：请把备份目录指到外接盘或清理空间");
    case "media_failed": return t("素材备份没做成，请查服务器上的 backup.log");
    case "secrets_failed": return t("配置与密钥没打包进备份，请把 CONVO_ENC_KEY 抄到离线处");
    case "db_failed": return t("数据库备份没做成，请查服务器上的 backup.log");
    case "stale": return t("超过两天没有新的备份记录，请检查服务器上的定时任务");
    default: return "";
  }
}
function backupDesc(b: any): string {
  const mark = (ok: boolean) => (ok ? "✓" : "✗");
  const m = String(b?.media || "");
  const media = m === "done" ? "✓" : m === "off" ? t("已关闭") : (m === "skipped" || m === "no_room") ? t("已跳过") : m === "failed" ? t("没做成") : "—";
  return `${t("最近一次备份")}：${fmtTs(b?.ts)} · ${t("数据库")} ${mark(!!b?.db)} · ${t("缓存库")} ${mark(!!b?.kv)} · ${t("配置与密钥")} ${mark(!!b?.secrets)} · ${t("素材")} ${media} · ${b?.encrypted ? t("已加密") : t("未加密")}`;
}

const inputStyle: CSSProperties = { height: 36, width: "100%", border: `1px solid ${C.inBd}`, borderRadius: 8, padding: "0 12px", fontSize: 14,
  fontFamily: FONT, color: C.ink, background: "#fff" };

function SubTitle({ children, right, delay = 0 }: { children: ReactNode; right?: ReactNode; delay?: number }) {
  return (
    <div className="qkp-rise" style={{ animationDelay: `${delay}ms`, display: "flex", alignItems: "baseline", justifyContent: "space-between", gap: 12,
      margin: "26px 0 4px" }}>
      <div style={{ fontSize: 14, fontWeight: 600, color: C.ink }}>{children}</div>
      {right}
    </div>
  );
}

// ── 确认弹窗（缩放淡入）──
type DlgSpec = { title: string; body: ReactNode; confirm: string; danger?: boolean; requireText?: string; onConfirm: () => Promise<void> | void };
function Dialog({ spec, onClose }: { spec: DlgSpec; onClose: () => void }) {
  const [txt, setTxt] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const ok = !spec.requireText || txt.trim() === spec.requireText;
  const go = async () => {
    if (!ok || busy) return;
    setBusy(true); setErr("");
    try { await spec.onConfirm(); onClose(); } catch (e: any) { setErr(errText(e, "操作失败，请稍后重试")); setBusy(false); }
  };
  return (
    <div onClick={onClose} style={{ position: "fixed", inset: 0, zIndex: 9600, background: "rgba(20,18,30,.28)", display: "flex", alignItems: "center",
      justifyContent: "center", padding: 20, animation: "qkpFade .18s ease both" }}>
      <div role="alertdialog" aria-modal="true" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); onClose(); } }}
        style={{ width: "min(420px, 92vw)", background: "#fff", border: `1px solid ${C.bd}`, borderRadius: 14, padding: "22px 24px 18px",
          boxShadow: "0 16px 40px rgba(20,16,40,.16)", animation: "qkpDlg .22s cubic-bezier(.2,.8,.2,1) both" }}>
        <div style={{ fontSize: 16, fontWeight: 600, marginBottom: 10 }}>{spec.title}</div>
        <div style={{ fontSize: 13.5, color: C.ink2, lineHeight: 1.7 }}>{spec.body}</div>
        {spec.requireText && (
          <input className="qkp-in" autoFocus value={txt} onChange={(e) => setTxt(e.target.value)} placeholder={spec.requireText}
            onKeyDown={(e) => { if (e.key === "Enter") go(); }} style={{ ...inputStyle, marginTop: 14, fontFamily: MONO, fontSize: 13.5 }} />
        )}
        {err && <div style={{ fontSize: 12.5, color: C.red, marginTop: 10 }}>{err}</div>}
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 10, marginTop: 20 }}>
          <Btn onClick={onClose}>{t("取消")}</Btn>
          <button type="button" disabled={!ok || busy} onClick={go} className="qkp-btn qkp-btn-p" autoFocus={!spec.requireText}
            style={{ ...btnBase, background: spec.danger ? C.red : C.acc, border: `1px solid ${spec.danger ? C.red : C.acc}`, color: "#fff", fontWeight: 600,
              ...(!ok || busy ? { opacity: 0.45, cursor: "not-allowed" } : {}) }}>
            {busy && <Spinner color="#fff" />}{spec.confirm}
          </button>
        </div>
      </div>
    </div>
  );
}

// ── 演示数据（无后端·截图/演示用）──
function demoSecurity(role?: string): any {
  const now = Date.now();
  const iso = (msAgo: number) => {
    const d = new Date(now - msAgo); const p2 = (x: number) => String(x).padStart(2, "0");
    return `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())}T${p2(d.getHours())}:${p2(d.getMinutes())}:00+08:00`;
  };
  const boss = !role || role === "boss";
  return {
    enterprise_id: 10086, require_trusted: false, enterprise_forced: false, can_force: boss,
    bindings: { feishu: true, wecom: false }, current_sid: "s1", tz: "Asia/Shanghai",
    sessions: [
      { sid: "s1", client: "desktop", label: "Lucia 桌面端（Windows）", os: "Windows", browser: "", location: "中国 · 上海", created_at: iso(3 * 86400e3), last_active: iso(60e3), current: true },
      { sid: "s2", client: "browser", label: "Chrome（macOS）", os: "macOS", browser: "Chrome", location: "中国 · 杭州", created_at: iso(9 * 86400e3), last_active: iso(5 * 3600e3), current: false },
      { sid: "s3", client: "browser", label: "Safari（iOS）", os: "iOS", browser: "Safari", location: "新加坡", created_at: iso(2 * 86400e3), last_active: iso(26 * 3600e3), current: false },
    ],
    apps: [
      { id: "d1", label: "Lucia 桌面端（Windows）", platform: "Windows", created_at: iso(41 * 86400e3), last_seen_at: iso(60e3), current: true },
      { id: "d4", label: "Lucia 桌面端（macOS）", platform: "macOS", created_at: iso(120 * 86400e3), last_seen_at: iso(12 * 86400e3), current: false },
    ],
    trusted: [
      { id: "d1", label: "Lucia 桌面端（Windows）", created_at: iso(41 * 86400e3), trusted_at: iso(41 * 86400e3), current: true },
      { id: "d2", label: "Chrome（macOS）", created_at: iso(9 * 86400e3), trusted_at: iso(9 * 86400e3), current: false },
    ],
    pending_logins: [{ id: "c1", label: "Chrome（Android）", location: "马来西亚 · 吉隆坡", created_at: iso(40e3) }],
    notices: [], deletion: null,
    delete_allowed: !boss, delete_block_reason: boss ? "企业服务仍在有效期内，需先联系服务商处理企业服务" : "",
    // 二次验证（演示：老板/经理可开·未开·策略未强制）
    twofa: { allowed: boss || role === "manager", enabled: false, enforced: false, setup_required: false, can_force: boss, recovery_left: 0 },
  };
}

// ── 主面板 ──
function ProfilePanel({ opts, section, setSection, onClose }: { opts: OpenProfileOpts; section: Section; setSection: (s: Section) => void; onClose: () => void }) {
  useLang();
  const vw = useVw();
  const narrow = vw < 760;
  const demo = !isRealSession(opts.demo);
  const st = useProfileStore();
  const [save, setSave] = useState<SaveSt>({ s: "idle" });
  const [dlg, setDlg] = useState<DlgSpec | null>(null);
  const [sec, setSec] = useState<any>(null);
  const [secErr, setSecErr] = useState("");
  const [secUnsupported, setSecUnsupported] = useState(false);
  const savedTimer = useRef<any>(null);

  useEffect(() => { ensureProfile(opts.demo); }, [opts.demo]);
  const loadSec = useCallback(() => {
    // 演示态可用 ?demoRole=member 看成员视角（删除账户流程）——仅演示数据，真实会话角色一律以后端为准
    if (demo) { const dr = (() => { try { return new URLSearchParams(window.location.search).get("demoRole") || ""; } catch { return ""; } })();
      setSec((s0: any) => s0 || demoSecurity(dr || opts.role)); return; }
    profileApi.security().then((r: any) => { setSec(r || {}); setSecErr(""); })
      .catch((e: any) => { if (e?.status === 404) setSecUnsupported(true); else setSecErr(errText(e, "加载失败，请稍后重试")); });
  }, [demo, opts.role]);
  useEffect(() => { loadSec(); }, [loadSec]);
  useEffect(() => {
    // 子层（确认弹窗/表情网格）开着时 Esc 只关子层
    const k = (e: KeyboardEvent) => { if (e.key === "Escape" && !dlg && !document.querySelector("[data-qk-preset-grid]")) onClose(); };
    window.addEventListener("keydown", k); return () => window.removeEventListener("keydown", k);
  }, [dlg, onClose]);

  const markSaving = () => { clearTimeout(savedTimer.current); setSave({ s: "saving" }); };
  const markSaved = () => { setSave({ s: "saved" }); clearTimeout(savedTimer.current); savedTimer.current = setTimeout(() => setSave({ s: "idle" }), 1800); };
  const markError = (msg: string) => { clearTimeout(savedTimer.current); setSave({ s: "error", msg }); };

  const NAV: { k: Section; label: string; icon: ReactNode }[] = [
    { k: "profile", label: "个人资料", icon: <><circle cx="12" cy="8" r="4" /><path d="M4 20c1.5-3.6 4.4-5.5 8-5.5s6.5 1.9 8 5.5" /></> },
    { k: "account", label: "账户", icon: <><rect x="4" y="10" width="16" height="10" rx="2" /><path d="M8 10V7a4 4 0 0 1 8 0v3" /></> },
    { k: "devices", label: "设备与会话", icon: <><rect x="3" y="4" width="18" height="12" rx="2" /><path d="M8 20h8M12 16v4" /></> },
  ];
  const title = NAV.find((n) => n.k === section)?.label || "";
  const body = section === "profile"
    ? <ProfileSection key="p" st={st} demo={demo} narrow={narrow} fallbackName={opts.name} markSaving={markSaving} markSaved={markSaved} markError={markError} />
    : section === "account"
      ? <AccountSection key="a" profile={st.profile} sec={sec} setSec={setSec} secErr={secErr} unsupported={secUnsupported} demo={demo} narrow={narrow} openDlg={setDlg} onClose={onClose} />
      : <DevicesSection key="d" sec={sec} setSec={setSec} secErr={secErr} unsupported={secUnsupported} demo={demo} narrow={narrow} openDlg={setDlg} onClose={onClose} />;

  const closeBtn = (
    <button type="button" aria-label={t("关闭")} onClick={onClose} className="qkp-x"
      style={{ width: 32, height: 32, borderRadius: 8, border: "none", background: "transparent", cursor: "pointer", display: "inline-flex",
        alignItems: "center", justifyContent: "center", color: C.ink2, flex: "0 0 auto" }}>
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M6 6l12 12M18 6 6 18" /></svg>
    </button>
  );

  return (
    <div className="qkp-root" data-qk-profile-panel onClick={onClose}
      style={{ position: "fixed", inset: 0, zIndex: 9500, background: "rgba(20,18,30,.28)", display: "flex", alignItems: "center", justifyContent: "center",
        padding: narrow ? 0 : 24, animation: "qkpFade .2s ease both" }}>
      <div role="dialog" aria-modal="true" aria-label={t("个人设置")} onClick={(e) => e.stopPropagation()}
        style={narrow
          ? { position: "absolute", inset: 0, background: "#fff", display: "flex", flexDirection: "column", animation: "qkpRise .26s cubic-bezier(.2,.7,.2,1) both" }
          : { width: "min(1040px, 94vw)", height: "min(720px, 90vh)", background: "#fff", border: `1px solid ${C.bd}`, borderRadius: 16,
              boxShadow: "0 24px 64px rgba(20,16,40,.16), 0 2px 8px rgba(20,16,40,.06)", display: "grid", gridTemplateColumns: "228px minmax(0,1fr)",
              overflow: "hidden", animation: "qkpPop .26s cubic-bezier(.2,.8,.2,1) both" }}>
        {narrow ? (
          <>
            <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "12px 12px 6px 18px" }}>
              <div style={{ fontSize: 17, fontWeight: 600, flex: 1 }}>{t("个人设置")}</div>
              <SaveState st={save} />
              {closeBtn}
            </div>
            <div role="tablist" style={{ display: "flex", gap: 4, padding: "0 12px", borderBottom: `1px solid ${C.bd}` }}>
              {NAV.map((n) => (
                <button key={n.k} role="tab" type="button" aria-selected={section === n.k} onClick={() => setSection(n.k)}
                  style={{ flex: 1, height: 40, border: "none", background: "transparent", cursor: "pointer", fontFamily: FONT, fontSize: 13.5,
                    fontWeight: section === n.k ? 600 : 500, color: section === n.k ? C.acc : C.ink2, position: "relative" }}>
                  {t(n.label)}
                  <span style={{ position: "absolute", left: 10, right: 10, bottom: -1, height: 2, borderRadius: 2, background: C.acc,
                    opacity: section === n.k ? 1 : 0, transition: "opacity .2s" }} />
                </button>
              ))}
            </div>
            <div style={{ flex: 1, minHeight: 0, overflowY: "auto", padding: "4px 18px 28px" }}>{body}</div>
          </>
        ) : (
          <>
            <nav style={{ background: "#fbfafd", borderRight: `1px solid ${C.bd}`, padding: "22px 12px", display: "flex", flexDirection: "column", gap: 2 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 10, padding: "0 10px 18px" }}>
                <MyAvatar size={34} fallback={opts.name || "·"} demo={opts.demo} />
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontSize: 14, fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {(st.profile?.display_name || "").trim() || opts.name || ""}
                  </div>
                  <div style={{ fontSize: 12, color: C.ink3, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{st.profile?.account || ""}</div>
                </div>
              </div>
              {NAV.map((n) => {
                const on = section === n.k;
                return (
                  <button key={n.k} type="button" className="qkp-nav" onClick={() => setSection(n.k)} aria-current={on ? "page" : undefined}
                    style={{ height: 36, border: "none", borderRadius: 8, padding: "0 10px", display: "flex", alignItems: "center", gap: 10, cursor: "pointer",
                      fontFamily: FONT, fontSize: 13.5, textAlign: "left", fontWeight: on ? 600 : 500, color: on ? C.acc : C.ink2,
                      background: on ? C.accSoft : "transparent" }}>
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden>{n.icon}</svg>
                    {t(n.label)}
                  </button>
                );
              })}
            </nav>
            <div style={{ display: "flex", flexDirection: "column", minWidth: 0, minHeight: 0 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 12, padding: "18px 18px 0 40px" }}>
                <div key={section} className="qkp-rise" style={{ fontSize: 20, fontWeight: 600, flex: 1, letterSpacing: -0.2 }}>{t(title)}</div>
                <SaveState st={save} />
                {closeBtn}
              </div>
              <div style={{ flex: 1, minHeight: 0, overflowY: "auto", padding: "4px 40px 36px" }}>{body}</div>
            </div>
          </>
        )}
      </div>
      {dlg && <Dialog spec={dlg} onClose={() => setDlg(null)} />}
    </div>
  );
}

// ── 个人资料分区 ──
function squareCrop(src: CanvasImageSource, w: number, h: number, size = 256): string {
  const c = document.createElement("canvas"); c.width = size; c.height = size;
  const g = c.getContext("2d"); if (!g) return "";
  const s = Math.min(w, h);
  g.drawImage(src, (w - s) / 2, (h - s) / 2, s, s, 0, 0, size, size);
  return c.toDataURL("image/png");
}
function imagePreview(file: File): Promise<string> {
  return new Promise((resolve) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => { try { resolve(squareCrop(img, img.naturalWidth, img.naturalHeight)); } catch { resolve(""); } URL.revokeObjectURL(url); };
    img.onerror = () => { URL.revokeObjectURL(url); resolve(""); };
    img.src = url;
  });
}
function videoProbe(file: File): Promise<{ dur: number; frame: string }> {
  return new Promise((resolve) => {
    const url = URL.createObjectURL(file);
    const v = document.createElement("video");
    v.muted = true; v.preload = "auto"; (v as any).playsInline = true;
    let done = false;
    const fin = (dur: number, frame: string) => { if (done) return; done = true; URL.revokeObjectURL(url); resolve({ dur, frame }); };
    v.onloadeddata = () => {
      let frame = "";
      try { frame = squareCrop(v, v.videoWidth, v.videoHeight); } catch { frame = ""; }
      fin(Number.isFinite(v.duration) ? v.duration : 0, frame);
    };
    v.onerror = () => fin(0, "");
    setTimeout(() => fin(Number.isFinite(v.duration) ? v.duration : 0, ""), 6000);
    v.src = url;
  });
}

type UpSt = { phase: "idle" | "uploading" | "processing"; frac: number; preview?: string };

function AvatarRing({ up, children }: { up: UpSt; children: ReactNode }) {
  const R = 37, L = 2 * Math.PI * R;
  const busy = up.phase !== "idle";
  return (
    <span style={{ position: "relative", width: 80, height: 80, display: "inline-flex", alignItems: "center", justifyContent: "center", flex: "0 0 auto" }}>
      {children}
      <svg width="80" height="80" viewBox="0 0 80 80" aria-hidden style={{ position: "absolute", inset: 0, opacity: busy ? 1 : 0, transition: "opacity .25s",
        animation: up.phase === "processing" ? "qkpSpin 1s linear infinite" : undefined }}>
        <circle cx="40" cy="40" r={R} fill="none" stroke={C.bd} strokeWidth="3" />
        <circle cx="40" cy="40" r={R} fill="none" stroke={C.acc} strokeWidth="3" strokeLinecap="round" transform="rotate(-90 40 40)"
          strokeDasharray={L} strokeDashoffset={up.phase === "processing" ? L * 0.72 : L * (1 - Math.max(0.02, up.frac))}
          style={{ transition: "stroke-dashoffset .2s linear" }} />
      </svg>
    </span>
  );
}

function PresetGrid({ narrow, current, onPick, onClose }: { narrow: boolean; current?: string; onPick: (code: string) => Promise<void>; onClose: () => void }) {
  const reduced = useReducedMotion();
  const [hov, setHov] = useState("");
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", k); return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  return (
    <div onClick={onClose} style={{ position: "fixed", inset: 0, zIndex: 9600, background: "rgba(20,18,30,.28)", display: "flex", alignItems: "center",
      justifyContent: "center", padding: 16, animation: "qkpFade .18s ease both" }}>
      <div data-qk-preset-grid role="dialog" aria-modal="true" aria-label={t("选择表情")} onClick={(e) => e.stopPropagation()}
        style={{ width: narrow ? "min(360px, 94vw)" : 470, background: "#fff", border: `1px solid ${C.bd}`, borderRadius: 14, padding: "18px 20px 14px",
          boxShadow: "0 16px 40px rgba(20,16,40,.16)", animation: "qkpDlg .22s cubic-bezier(.2,.8,.2,1) both" }}>
        <div style={{ display: "flex", alignItems: "center", marginBottom: 4 }}>
          <div style={{ fontSize: 16, fontWeight: 600, flex: 1 }}>{t("选择表情")}</div>
          <button type="button" aria-label={t("关闭")} onClick={onClose} className="qkp-x" style={{ width: 30, height: 30, border: "none", background: "transparent", borderRadius: 8, cursor: "pointer", color: C.ink2 }}>
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M6 6l12 12M18 6 6 18" /></svg>
          </button>
        </div>
        <div style={{ fontSize: 12.5, color: C.ink3, marginBottom: 14 }}>{t("动态表情头像，悬停预览动画")}</div>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(6, 1fr)", gap: narrow ? 8 : 10 }}>
          {PRESETS.map((p, i) => {
            const on = current === p.code;
            const play = !reduced && hov === p.code;
            return (
              <button key={p.code} type="button" className="qkp-tile qkp-rise" disabled={!!busy} onClick={async () => {
                setBusy(p.code); setErr("");
                try { await onPick(p.code); onClose(); } catch (e: any) { setErr(errText(e, "设置失败，请稍后重试")); setBusy(""); }
              }}
                onMouseEnter={() => setHov(p.code)} onMouseLeave={() => setHov("")} onFocus={() => setHov(p.code)} onBlur={() => setHov("")}
                aria-label={p.code} aria-pressed={on}
                style={{ animationDelay: `${i * 18}ms`, aspectRatio: "1 / 1", borderRadius: 12, border: `1.5px solid ${on ? C.acc : C.bd}`, background: on ? C.accSoft : C.bg,
                  display: "flex", alignItems: "center", justifyContent: "center", cursor: "pointer", padding: 6, position: "relative" }}>
                <img src={play ? p.anim : p.still} alt="" draggable={false} style={{ width: "86%", height: "86%", objectFit: "contain", display: "block" }} />
                {busy === p.code && <span style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center", background: "rgba(255,255,255,.6)", borderRadius: 12 }}><Spinner color={C.acc} /></span>}
              </button>
            );
          })}
        </div>
        {err && <div style={{ fontSize: 12.5, color: C.red, marginTop: 10 }}>{err}</div>}
        <div style={{ fontSize: 11.5, color: C.ink3, marginTop: 14, lineHeight: 1.5 }}>
          {t("表情来自 Noto Animated Emoji（CC BY 4.0）")}
        </div>
      </div>
    </div>
  );
}

function ProfileSection({ st, demo, narrow, fallbackName, markSaving, markSaved, markError }: {
  st: ReturnType<typeof useProfileStore>; demo: boolean; narrow: boolean; fallbackName?: string;
  markSaving: () => void; markSaved: () => void; markError: (m: string) => void;
}) {
  const p = st.profile;
  const lim = { display_name: p?.limits?.display_name || 40, preferred_name: p?.limits?.preferred_name || 30, instructions: p?.limits?.instructions || 1500 };
  const [draft, setDraft] = useState<{ display_name: string; preferred_name: string; personal_instructions: string } | null>(null);
  const [flagged, setFlagged] = useState(false);
  const [up, setUp] = useState<UpSt>({ phase: "idle", frac: 0 });
  const [avErr, setAvErr] = useState("");
  const [avScan, setAvScan] = useState<any>(null);   // 头像也先查毒——显示「已查毒·安全」/「未启用查毒」
  const [grid, setGrid] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const timers = useRef<Record<string, any>>({});
  const pending = useRef<Record<string, string>>({});
  const inflight = useRef(0);

  useEffect(() => {
    if (p && !draft) {
      setDraft({ display_name: p.display_name, preferred_name: p.preferred_name, personal_instructions: p.personal_instructions });
      setFlagged(!!p.flagged);
    }
  }, [p, draft]);

  const doSave = useCallback(async (patch: Record<string, string>) => {
    markSaving(); inflight.current += 1;
    try {
      if (demo) { await sleep(420); putProfile(patch as Partial<Profile>); }
      else {
        const r = await profileApi.save(patch);
        const np = normalizeProfile(r);
        putProfile({ ...np, _localUrl: undefined, _localStill: undefined, avatar: np.avatar });
        setFlagged(!!np.flagged);
      }
      inflight.current -= 1;
      if (inflight.current === 0) markSaved();
    } catch (e: any) {
      inflight.current -= 1;
      markError(errText(e, "保存失败，请稍后重试"));
    }
  }, [demo, markSaving, markSaved, markError]);

  const queue = (field: string, value: string, delay = 800) => {
    clearTimeout(timers.current[field]);
    pending.current[field] = value;
    timers.current[field] = setTimeout(() => { delete pending.current[field]; doSave({ [field]: value }); }, delay);
  };
  // 关面板时把还没到点的输入立即落库（别丢字）
  useEffect(() => () => {
    const left = { ...pending.current };
    Object.values(timers.current).forEach((x) => clearTimeout(x));
    if (Object.keys(left).length) { void doSave(left); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const pick = async (file: File) => {
    setAvErr("");
    const typeOk = OK_TYPES.includes(file.type) || (!file.type && OK_EXT.test(file.name));
    if (!typeOk) { setAvErr(t("不支持这种格式，请上传 PNG、JPEG、WebP、GIF 或 MP4/MOV 短视频")); return; }
    if (file.size > MAX_BYTES) { setAvErr(t("文件超过 10MB，请压缩后再试")); return; }
    const isVideo = file.type.startsWith("video/") || /\.(mp4|mov)$/i.test(file.name);
    const isAnim = file.type === "image/gif" || file.type === "image/apng" || file.type === "image/webp";
    let preview = "";
    if (isVideo) {
      const pr = await videoProbe(file);
      if (pr.dur > 3.3) { setAvErr(t("短视频请控制在 3 秒以内")); return; }
      preview = pr.frame;
    } else if (!isAnim) {
      preview = await imagePreview(file);
    }
    setUp({ phase: "uploading", frac: 0, preview });
    if (demo) {
      for (let i = 1; i <= 14; i++) { await sleep(110); setUp((u) => ({ ...u, frac: i / 14 })); }
      setUp((u) => ({ ...u, phase: "processing" }));
      await sleep(900);
      const local = isAnim ? URL.createObjectURL(file) : preview;
      putProfile({ avatar: null, _localUrl: local, _localStill: preview || local });
      setUp({ phase: "idle", frac: 0 });
      markSaved();
      return;
    }
    try {
      const r = await uploadAvatar(file, (f) => setUp((u) => ({ ...u, frac: f })), () => setUp((u) => ({ ...u, phase: "processing" })));
      putProfile({ avatar: r?.avatar || null, _localUrl: undefined, _localStill: undefined });
      setAvScan(r?.scan || null);
      markSaved();
    } catch (e: any) {
      setAvScan(null);
      setAvErr(errText(e, "上传失败，请稍后重试"));
    } finally {
      setUp({ phase: "idle", frac: 0 });
    }
  };

  const setPreset = async (code: string) => {
    if (demo) { await sleep(250); putProfile({ avatar: { kind: "preset", preset: code, animated: true }, _localUrl: undefined, _localStill: undefined }); markSaved(); return; }
    const r = await profileApi.setPreset(code);
    putProfile({ avatar: r?.avatar || { kind: "preset", preset: code, animated: true }, _localUrl: undefined, _localStill: undefined });
    markSaved();
  };
  const removeAvatar = async () => {
    setAvErr("");
    if (demo) { putProfile({ avatar: null, _localUrl: undefined, _localStill: undefined }); markSaved(); return; }
    try { await profileApi.removeAvatar(); putProfile({ avatar: null, _localUrl: undefined, _localStill: undefined }); markSaved(); }
    catch (e: any) { setAvErr(errText(e, "操作失败，请稍后重试")); }
  };

  if (st.unsupported) return <div className="qkp-rise" style={{ padding: "28px 0", fontSize: 13.5, color: C.ink2 }}>{t("当前服务器版本暂不支持个人资料，升级后即可使用")}</div>;
  if (!p || !draft) {
    if (st.error) return <div style={{ padding: "28px 0", fontSize: 13.5, color: C.red }}>{t(st.error)}</div>;
    return (
      <div aria-busy="true">
        {[0, 1, 2, 3, 4].map((i) => (
          <div key={i} style={{ padding: "20px 0", borderBottom: `1px solid ${C.line}`, display: "flex", justifyContent: "space-between", gap: 24 }}>
            <div style={{ flex: 1 }}><div className="qkp-skel" style={{ width: 120, height: 14 }} /><div className="qkp-skel" style={{ width: 220, height: 11, marginTop: 8 }} /></div>
            <div className="qkp-skel" style={{ width: i === 0 ? 64 : 280, height: i === 0 ? 64 : 34, borderRadius: i === 0 ? "50%" : 8 }} />
          </div>
        ))}
      </div>
    );
  }
  const hasAvatar = !!(p.avatar || p._localUrl);
  const ctrlW: CSSProperties = narrow ? { width: "100%" } : { width: 320 };
  const n = draft.personal_instructions.length;
  const name = draft.display_name.trim() || fallbackName || p.account || "";
  return (
    <div>
      <Row narrow={narrow} delay={0} label={t("头像")}
        desc={<>{t("PNG、JPEG、WebP、GIF 或 3 秒内短视频，最大 10MB")}
          {up.phase !== "idle" && <span style={{ display: "block", color: C.acc, marginTop: 4 }}>{up.phase === "uploading" ? `${t("上传中")} ${Math.round(up.frac * 100)}%` : t("处理中…")}</span>}
          {avErr && <span style={{ display: "block", color: C.red, marginTop: 4 }}>{avErr}</span>}
          {avScan && up.phase === "idle" && !avErr ? <ScanLine items={[avScan]} style={{ marginTop: 4 }} /> : null}</>}>
        <div style={{ display: "flex", alignItems: "center", gap: 14, flexDirection: narrow ? "row-reverse" : "row", justifyContent: narrow ? "flex-end" : undefined }}>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap", justifyContent: narrow ? "flex-start" : "flex-end", flex: narrow ? 1 : undefined }}>
            <Btn small disabled={up.phase !== "idle"} onClick={() => fileRef.current?.click()}>
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M12 16V4M7 9l5-5 5 5M5 20h14" /></svg>
              {t("上传")}
            </Btn>
            {PRESETS.length > 0 && <Btn small disabled={up.phase !== "idle"} onClick={() => setGrid(true)}>{t("选择表情")}</Btn>}
            {hasAvatar && <Btn small disabled={up.phase !== "idle"} onClick={removeAvatar}>{t("移除")}</Btn>}
          </div>
          <AvatarRing up={up}>
            {up.phase !== "idle" && up.preview
              ? <img src={up.preview} alt="" style={{ width: 64, height: 64, borderRadius: "50%", objectFit: "cover", opacity: 0.85 }} />
              : <AnyUserAvatar size={64} name={name} avatar={p.avatar} localUrl={p._localUrl} localStill={p._localStill} bg={C.acc} />}
          </AvatarRing>
        </div>
        <input ref={fileRef} type="file" accept="image/png,image/jpeg,image/webp,image/gif,image/apng,video/mp4,video/quicktime,.mov" style={{ display: "none" }}
          onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) void pick(f); }} />
      </Row>
      <Row narrow={narrow} delay={30} label={t("全名")}>
        <input className="qkp-in" data-qk-field="display_name" value={draft.display_name} maxLength={lim.display_name} placeholder={t("您的姓名")}
          onChange={(e) => { const v = e.target.value; setDraft((d) => d && ({ ...d, display_name: v })); queue("display_name", v); }} style={{ ...inputStyle, ...ctrlW }} />
      </Row>
      <Row narrow={narrow} delay={60} label={t("Lucia 该如何称呼您？")}>
        <input className="qkp-in" data-qk-field="preferred_name" value={draft.preferred_name} maxLength={lim.preferred_name} placeholder={t("例如：陈总、小陈")}
          onChange={(e) => { const v = e.target.value; setDraft((d) => d && ({ ...d, preferred_name: v })); queue("preferred_name", v); }} style={{ ...inputStyle, ...ctrlW }} />
      </Row>
      <Row narrow={narrow} delay={90} label={t("您的职务")}>
        <span style={{ position: "relative", display: "inline-block", ...ctrlW }}>
          <select className="qkp-in" data-qk-field="job_role" value={p.job_role || ""} onChange={(e) => { const v = e.target.value; putProfile({ job_role: v }); queue("job_role", v, 0); }}
            style={{ ...inputStyle, width: "100%", appearance: "none", WebkitAppearance: "none", paddingRight: 34, cursor: "pointer", color: p.job_role ? C.ink : C.ink3 }}>
            <option value="" disabled>{t("请选择")}</option>
            {JOB_ROLES.map((r) => <option key={r.code} value={r.code} style={{ color: C.ink }}>{t(r.label)}</option>)}
          </select>
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke={C.ink3} strokeWidth="2.4" aria-hidden style={{ position: "absolute", right: 12, top: 12, pointerEvents: "none" }}><path d="m6 9 6 6 6-6" /></svg>
        </span>
      </Row>
      <Row stack delay={120} label={t("给 Lucia 的个人指令")} desc={t("在公司规则范围内，Lucia 的 AI 同事会在您的所有对话中记住这些内容")}>
        <div style={{ width: "100%" }}>
          <textarea className="qkp-in" data-qk-field="personal_instructions" value={draft.personal_instructions} maxLength={lim.instructions} rows={narrow ? 6 : 5}
            placeholder={t("例如：称呼我小陈；回复先给结论再给细节；涉及客户时附上最近一次联系时间。")}
            onChange={(e) => { const v = e.target.value; setDraft((d) => d && ({ ...d, personal_instructions: v })); queue("personal_instructions", v); }}
            style={{ ...inputStyle, height: "auto", minHeight: 116, padding: "10px 12px", lineHeight: 1.6, resize: "vertical", display: "block" }} />
          <div style={{ display: "flex", justifyContent: "space-between", gap: 12, marginTop: 6, fontSize: 12, color: C.ink3 }}>
            <span style={{ opacity: flagged ? 1 : 0, transition: "opacity .25s" }}>{flagged ? t("部分内容涉及更改规则、权限或价格，Lucia 不会执行这部分") : ""}</span>
            <span style={{ fontVariantNumeric: "tabular-nums", color: n >= lim.instructions ? "#c2410c" : C.ink3, flex: "0 0 auto" }}>{n}/{lim.instructions}</span>
          </div>
        </div>
      </Row>
      <MyHabits demo={demo} />
      {grid && <PresetGrid narrow={narrow} current={p.avatar?.kind === "preset" ? p.avatar.preset : undefined} onPick={setPreset} onClose={() => setGrid(false)} />}
    </div>
  );
}

// ── 同事记住的你的习惯（同事性格养成·个人级·只对本人适用·本人可删）──
function MyHabits({ demo }: { demo: boolean }) {
  const [items, setItems] = useState<Habit[] | null>(demo ? [
    { id: 1, agent: "orchestrator", scope: "personal", category: "length", key: "length:short", text: "回答简短，先说重点", status: "active", source: "explicit",
      locked: false, stale: false, evidence_count: 2, explicit_count: 2, streak: 0, evidence: [{ at: "2026-11-10 09:12", via: "explicit", cue: "别这么啰嗦" }] },
  ] : null);
  const [old, setOld] = useState(false);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(0);
  useEffect(() => {
    if (demo) return;
    // 读库失败后端回 200 + error（附空清单）——如实说读不到，不显示成「还没有记住什么」
    profileApi.myHabits().then((r: any) => { if (r?.error) { setErr(td(String(r.error))); return; } setItems(r?.items || []); setErr(""); })
      .catch((e: any) => { if (e?.status === 404) setOld(true); else setErr(errText(e, "加载失败，请稍后重试")); });
  }, [demo]);
  const drop = async (h: Habit) => {
    if (busy) return;
    if (!(await uiConfirm(t("删掉这条习惯？删掉后同事就不再这样跟你说话。")))) return;
    if (demo) { setItems((xs) => (xs || []).filter((x) => x.id !== h.id)); return; }
    setBusy(h.id);
    try { await profileApi.myHabitDelete(h.id); setItems((xs) => (xs || []).filter((x) => x.id !== h.id)); setErr(""); }
    catch (e: any) { setErr(errText(e, "删除失败，请稍后重试")); }
    finally { setBusy(0); }
  };
  const who: Record<string, string> = { orchestrator: "Nova", sales: "Aria", client: "Iris", cockpit: "Atlas", concierge_in: "Ann", secretary: "Esther", "*": "全体同事" };
  return (
    <Row stack delay={150} last label={t("同事记住的你的习惯")}
      desc={t("和你私聊时，同事会慢慢记住你喜欢的说话方式（只影响怎么说，只对你本人适用）；删掉后同事就不再这样跟你说话")} warn={err || undefined}>
      <div style={{ width: "100%" }}>
        {old && <div style={{ fontSize: 13, color: C.ink3 }}>{t("当前服务器版本暂不支持此功能，升级后即可使用")}</div>}
        {!old && items === null && !err && <div className="qkp-skel" style={{ width: 220, height: 12 }} />}
        {!old && items !== null && !items.length && <div style={{ fontSize: 13, color: C.ink3 }}>{t("还没有记住什么 · 聊得多了，同事会慢慢记住你喜欢的说话方式")}</div>}
        {(items || []).map((h, i) => (
          <div key={h.id} data-qk-my-habit={h.id} style={{ display: "flex", alignItems: "center", gap: 10, padding: "9px 0", borderTop: i ? `1px solid ${C.line}` : "none" }}>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontSize: 13.5, color: h.stale ? C.ink3 : C.ink, display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                <span style={{ fontSize: 11.5, padding: "1px 7px", borderRadius: 6, background: "#f3f2f6", color: C.ink2 }}>{t(who[h.agent] || "全体同事")}</span>
                <span style={{ fontSize: 11.5, padding: "1px 7px", borderRadius: 6, background: "#f3f2f6", color: C.ink2 }}>{t(HABIT_CATEGORY[h.category] || "说话方式")}</span>
                <span>{habitText(h)}</span>
                <span style={{ fontSize: 11.5, color: h.status === "active" ? "#15803d" : h.status === "trial" ? "#c2410c" : C.ink3 }}>{t((HABIT_STATUS[h.status] || HABIT_STATUS.candidate)[0])}</span>
                {/* 和公司规矩冲突的那条已不再带给 AI（以规矩为准） */}
                {(h as any).rule_conflict && <span title={(h as any).rule_conflict.rule ? `${t("冲突的规矩")}：${td((h as any).rule_conflict.rule)}` : undefined} style={{ fontSize: 11.5, color: "#c2410c" }}>{t("与公司规矩冲突 · 已不再带上")}</span>}
              </div>
              <div style={{ fontSize: 12, color: C.ink3, marginTop: 3 }}>{habitBasis(h)}</div>
            </div>
            <Btn small kind="d" disabled={busy === h.id} onClick={() => void drop(h)}>{t("删除")}</Btn>
          </div>
        ))}
      </div>
    </Row>
  );
}

// ── 账户分区 ──
function SecLoading({ err, unsupported }: { err: string; unsupported: boolean }) {
  if (unsupported) return <div className="qkp-rise" style={{ padding: "28px 0", fontSize: 13.5, color: C.ink2 }}>{t("当前服务器版本暂不支持此功能，升级后即可使用")}</div>;
  if (err) return <div style={{ padding: "28px 0", fontSize: 13.5, color: C.red }}>{err}</div>;
  return (
    <div aria-busy="true">
      {[0, 1, 2, 3].map((i) => (
        <div key={i} style={{ padding: "20px 0", borderBottom: `1px solid ${C.line}`, display: "flex", justifyContent: "space-between", gap: 24 }}>
          <div style={{ flex: 1 }}><div className="qkp-skel" style={{ width: 140, height: 14 }} /><div className="qkp-skel" style={{ width: 260, height: 11, marginTop: 8 }} /></div>
          <div className="qkp-skel" style={{ width: 96, height: 32, borderRadius: 8 }} />
        </div>
      ))}
    </div>
  );
}

function AccountSection({ profile, sec, setSec, secErr, unsupported, demo, narrow, openDlg, onClose }: {
  profile: Profile | null; sec: any; setSec: (f: any) => void; secErr: string; unsupported: boolean; demo: boolean; narrow: boolean;
  openDlg: (d: DlgSpec) => void; onClose: () => void;
}) {
  const [copied, setCopied] = useState(false);
  const [rowErr, setRowErr] = useState<Record<string, string>>({});
  const [warn, setWarn] = useState("");
  const [busy, setBusy] = useState("");
  const [exportOk, setExportOk] = useState(false);
  const [tfaDlg, setTfaDlg] = useState<TfaSpec | null>(null);   // 二次验证设置/关闭框（hook 必须在早退之前）
  if (!sec) return <SecLoading err={secErr} unsupported={unsupported} />;
  const eid = sec.enterprise_id ?? profile?.enterprise_id ?? null;
  const account = String(profile?.account || "");
  const forced = !!sec.enterprise_forced;
  const reqOn = forced || !!sec.require_trusted;
  const noBind = !sec.bindings?.feishu && !sec.bindings?.wecom;
  const setErr = (k: string, v: string) => setRowErr((m) => ({ ...m, [k]: v }));

  const copy = async () => {
    const v = String(eid ?? "");
    try { await navigator.clipboard.writeText(v); } catch {
      const ta = document.createElement("textarea"); ta.value = v; document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); } catch { /* ignore */ } ta.remove();
    }
    setCopied(true); setTimeout(() => setCopied(false), 1600);
  };
  const toggleReq = async (on: boolean) => {
    setErr("req", ""); setBusy("req");
    try {
      if (demo) { await sleep(300); setSec((s: any) => ({ ...s, require_trusted: on })); setWarn(on && noBind ? t("建议先绑定飞书或企业微信，以便在新设备上确认登录") : ""); }
      else {
        const r = await profileApi.setTrustedRequired(on);
        setSec((s: any) => ({ ...s, require_trusted: !!r?.require_trusted }));
        setWarn(r?.warning ? t(String(r.warning)) : (on && noBind ? t("建议先绑定飞书或企业微信，以便在新设备上确认登录") : ""));
      }
    } catch (e: any) { setErr("req", errText(e, "操作失败，请稍后重试")); } finally { setBusy(""); }
  };
  const toggleForce = async (on: boolean) => {
    setErr("force", ""); setBusy("force");
    try {
      if (demo) { await sleep(300); setSec((s: any) => ({ ...s, enterprise_forced: on })); }
      else { const r = await profileApi.setEnterpriseTrusted(on); setSec((s: any) => ({ ...s, enterprise_forced: !!r?.enterprise_forced })); }
    } catch (e: any) { setErr("force", errText(e, "操作失败，请稍后重试")); } finally { setBusy(""); }
  };
  const doExport = async () => {
    setErr("export", ""); setBusy("export");
    try {
      if (demo) { await sleep(500); } else { await profileApi.exportMine(); }
      setExportOk(true); setTimeout(() => setExportOk(false), 2200);
    } catch (e: any) { setErr("export", errText(e, "导出失败，请稍后重试")); } finally { setBusy(""); }
  };
  const signOutAll = () => openDlg({
    title: t("在所有设备上退出登录？"), confirm: t("全部退出"),
    body: t("将退出包括本设备在内的所有登录，所有浏览器与桌面端都需要重新登录。"),
    onConfirm: async () => {
      if (demo) { await sleep(500); return; }
      await profileApi.revokeAll();
      onClose(); forceSignedOut();
    },
  });
  const askDelete = () => openDlg({
    title: t("删除账户"), confirm: t("提交删除申请"), danger: true, requireText: account || undefined,
    body: <>
      {t("删除后，您的个人资料、个人指令、头像与登录会话将被清除；工作记录按企业留存规则保留，并解除与您本人的关联。此申请需要管理员确认。")}
      {account && <><br /><span style={{ display: "inline-block", marginTop: 8 }}>{t("请输入账户名以确认：")}<code style={{ fontFamily: MONO, background: C.bg, border: `1px solid ${C.bd}`, borderRadius: 5, padding: "1px 6px", marginLeft: 4, color: C.ink }}>{account}</code></span></>}
    </>,
    onConfirm: async () => {
      if (demo) { await sleep(500); setSec((s: any) => ({ ...s, deletion: { status: "pending", ticket: 42, requested_at: new Date().toISOString() } })); return; }
      const r = await profileApi.requestDeletion(account);
      setSec((s: any) => ({ ...s, deletion: { status: "pending", ticket: r?.ticket, requested_at: new Date().toISOString() } }));
    },
  });
  const cancelDelete = async () => {
    setErr("del", ""); setBusy("del");
    try { if (demo) await sleep(300); else await profileApi.cancelDeletion(); setSec((s: any) => ({ ...s, deletion: null })); }
    catch (e: any) { setErr("del", errText(e, "操作失败，请稍后重试")); } finally { setBusy(""); }
  };
  // 二次验证（TOTP）：开启=弹设置框（密钥→输码→恢复码）；关闭=再输一次码；老板可要求管理人员开启（再验身）
  const tfa = sec.twofa || {};
  const tfaOn = !!tfa.enabled;
  const toggleForce2 = async (on: boolean) => {
    setErr("force2", ""); setBusy("force2");
    try {
      if (demo) { await sleep(300); setSec((s: any) => ({ ...s, twofa: { ...(s.twofa || {}), enforced: on } })); }
      else { const r = await profileApi.setRequire2fa(on); setSec((s: any) => ({ ...s, twofa: { ...(s.twofa || {}), enforced: !!r?.enforced } })); }
    } catch (e: any) { setErr("force2", errText(e, "操作失败，请稍后重试")); } finally { setBusy(""); }
  };
  const tfaDone = (on: boolean) => setSec((s: any) => ({
    ...s, twofa: { ...(s.twofa || {}), enabled: on, setup_required: on ? false : !!s.twofa?.setup_required, recovery_left: on ? 8 : 0 },
  }));

  let d = 0; const nx = () => (d += 30);
  return (
    <div>
      <Row narrow={narrow} delay={0} label={t("企业 ID")} desc={t("联系服务商时提供此编号")}>
        <code data-qk-eid style={{ fontFamily: MONO, fontSize: 13, background: C.bg, border: `1px solid ${C.bd}`, borderRadius: 6, padding: "5px 10px", color: C.ink }}>{eid ?? "—"}</code>
        {eid != null && <Btn small onClick={copy}>{copied ? <><Check size={12} /> {t("已复制")}</> : t("复制")}</Btn>}
      </Row>
      {sec.backup && (
        <Row narrow={narrow} delay={nx()} label={t("数据备份")} desc={backupDesc(sec.backup)}
          warn={(Array.isArray(sec.backup.codes) ? sec.backup.codes : []).map((c: any) => backupHint(String(c))).filter(Boolean).join("；")} />
      )}
      <Row narrow={false} delay={nx()} label={t("要求使用受信任的设备")}
        desc={forced ? t("管理员已为全体成员开启") : t("开启后，从新设备登录需要在已登录的受信任设备上允许，或通过已绑定的飞书/企业微信确认")}
        warn={rowErr.req || (reqOn && !forced ? warn : "")}>
        {busy === "req" && <Spinner />}
        <Switch label={t("要求使用受信任的设备")} on={reqOn} disabled={forced || busy === "req"} onChange={toggleReq} />
      </Row>
      {sec.can_force && (
        <Row narrow={false} delay={nx()} label={t("为全体成员开启")} desc={t("全体成员从新设备登录时都需要确认")} warn={rowErr.force}>
          {busy === "force" && <Spinner />}
          <Switch label={t("为全体成员开启")} on={forced} disabled={busy === "force"} onChange={toggleForce} />
        </Row>
      )}
      {tfa.allowed && (
        <Row narrow={false} delay={nx()} label={<>{t("二次验证")}<Tag>{tfaOn ? t("已开启") : t("未开启")}</Tag></>}
          desc={tfaOn
            ? t("已开启：登录时除密码外，还需输入验证器 App 里的 6 位验证码；高风险操作也会用它再验一次身份")
            : t("用验证器 App（Google Authenticator、Microsoft Authenticator、1Password 等）生成的 6 位验证码作为登录第二步")}
          warn={rowErr.tfa || (tfa.setup_required ? t("管理员要求管理人员开启二次验证，开启后才能继续使用其他功能") : "")}>
          {tfaOn && <span style={{ fontSize: 12.5, color: C.ink3 }}>{t("恢复码")} {Number(tfa.recovery_left ?? 0)}/8</span>}
          {tfaOn ? <Btn onClick={() => setTfaDlg({ kind: "disable" })}>{t("关闭")}</Btn>
            : <Btn kind="p" onClick={() => setTfaDlg({ kind: "setup" })}>{t("开启")}</Btn>}
        </Row>
      )}
      {sec.can_force && tfa.allowed && (
        <Row narrow={false} delay={nx()} label={t("要求管理人员开启二次验证")}
          desc={t("开启后，管理员与经理账号必须先开启二次验证才能继续使用其他功能（请先为自己开启）")} warn={rowErr.force2}>
          {busy === "force2" && <Spinner />}
          <Switch label={t("要求管理人员开启二次验证")} on={!!tfa.enforced} disabled={busy === "force2"} onChange={toggleForce2} />
        </Row>
      )}
      {tfaDlg && <TwoFaDialog spec={tfaDlg} demo={demo} onClose={() => setTfaDlg(null)} onDone={tfaDone} />}
      <Row narrow={narrow} delay={nx()} label={t("导出个人数据")} desc={t("下载您的个人资料、个人指令与登录记录（JSON 文件）")} warn={rowErr.export}>
        <Btn onClick={doExport} disabled={busy === "export"}>{busy === "export" ? <Spinner /> : exportOk ? <Check size={12} /> : null}{exportOk ? t("已导出") : t("导出")}</Btn>
      </Row>
      <Row narrow={narrow} delay={nx()} label={t("在所有设备上退出登录")} desc={t("包括本设备在内的所有浏览器与桌面端都需要重新登录")}>
        <Btn onClick={signOutAll}>{t("全部退出")}</Btn>
      </Row>
      <Row narrow={narrow} delay={nx()} last label={t("删除账户")}
        desc={sec.deletion ? t("已提交删除申请，等待管理员确认") : (!sec.delete_allowed ? t(String(sec.delete_block_reason || "需先联系服务商处理企业服务")) : t("永久删除您的账户与个人数据"))}
        warn={rowErr.del}>
        {sec.deletion
          ? <Btn onClick={cancelDelete} disabled={busy === "del"}>{busy === "del" && <Spinner />}{t("撤回申请")}</Btn>
          : <Btn kind="d" onClick={askDelete} disabled={!sec.delete_allowed} title={!sec.delete_allowed ? t(String(sec.delete_block_reason || "")) : undefined}>{t("删除账户")}</Btn>}
      </Row>
    </div>
  );
}

// ── 二次验证设置框（TOTP）──
// 开启三步：①服务端生成密钥 → 显示手动输入密钥 + otpauth 链接（不做二维码图：在验证器 App 里选「手动输入」）
// ②输入一次验证码确认才生效 ③只显示一次的 8 个恢复码（库里只存哈希）。关闭=再输一次码。视觉同本页确认框。
type TfaSpec = { kind: "setup" | "disable" };
const DEMO_SECRET = "JBSW Y3DP EHPK 3PXP JBSW Y3DP EHPK 3PXP";
const DEMO_CODES = ["K7PQ-2M9X", "H4RT-8VNC", "Z2WD-5JKF", "P9MB-3QXT", "V6NH-7DRC", "X3KW-9FZM", "R8TQ-4PBJ", "C5JD-6HWN"];
function TwoFaDialog({ spec, demo, onClose, onDone }: { spec: TfaSpec; demo: boolean; onClose: () => void; onDone: (enabled: boolean) => void }) {
  useLang();
  const setup = spec.kind === "setup";
  const [step, setStep] = useState<"load" | "key" | "codes" | "disable">(setup ? "load" : "disable");
  const [info, setInfo] = useState<any>(null);
  const [code, setCode] = useState("");
  const [codes, setCodes] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [copied, setCopied] = useState("");
  const inputRef = useRef<HTMLInputElement | null>(null);
  useEffect(() => {
    if (!setup) return;
    let alive = true;
    (async () => {
      try {
        const r = demo ? (await sleep(300), { secret: DEMO_SECRET, otpauth: `otpauth://totp/Lucia:demo?secret=${DEMO_SECRET.replace(/ /g, "")}&issuer=Lucia` }) : await profileApi.twofaSetup();
        if (alive) { setInfo(r); setStep("key"); }
      } catch (e: any) { if (alive) { setErr(errText(e, "开始设置失败，请稍后重试")); setStep("key"); } }
    })();
    return () => { alive = false; };
  }, [setup, demo]);
  useEffect(() => { if (step === "key" || step === "disable") setTimeout(() => inputRef.current?.focus(), 30); }, [step]);
  const copy = async (v: string, k: string) => {
    try { await navigator.clipboard.writeText(v); } catch {
      const ta = document.createElement("textarea"); ta.value = v; document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); } catch { /* ignore */ } ta.remove();
    }
    setCopied(k); setTimeout(() => setCopied(""), 1600);
  };
  const submit = async () => {
    const v = code.trim();
    if (!v || busy) return;
    setBusy(true); setErr("");
    try {
      if (setup) {
        const r = demo ? (await sleep(400), { recovery_codes: DEMO_CODES }) : await profileApi.twofaEnable(v);
        setCodes(Array.isArray(r?.recovery_codes) ? r.recovery_codes : []);
        setStep("codes"); onDone(true);
      } else {
        if (demo) await sleep(400); else await profileApi.twofaDisable(v);
        onDone(false); onClose();
      }
    } catch (e: any) { setErr(errText(e, "验证失败，请重试")); } finally { setBusy(false); }
  };
  const close = () => { if (!busy) onClose(); };
  const mono: CSSProperties = { fontFamily: MONO, fontSize: 13.5, background: C.bg, border: `1px solid ${C.bd}`, borderRadius: 8, padding: "8px 10px", color: C.ink, wordBreak: "break-all", lineHeight: 1.6 };
  const codeInput = (
    <input ref={inputRef} className="qkp-in" value={code} onChange={(e) => setCode(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") submit(); }}
      inputMode="numeric" autoComplete="one-time-code" placeholder={t("6 位验证码")} disabled={busy}
      style={{ ...inputStyle, marginTop: 12, fontFamily: MONO, fontSize: 15, letterSpacing: 3 }} />
  );
  const title = step === "codes" ? t("请保存恢复码") : setup ? t("开启二次验证") : t("关闭二次验证");
  return createPortal(
    <div onClick={close} style={{ position: "fixed", inset: 0, zIndex: 9600, background: "rgba(20,18,30,.28)", display: "flex", alignItems: "center",
      justifyContent: "center", padding: 20, animation: "qkpFade .18s ease both" }}>
      <div role="dialog" aria-modal="true" aria-label={title} onClick={(e) => e.stopPropagation()} onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); close(); } }}
        style={{ width: "min(460px, 92vw)", maxHeight: "88vh", overflowY: "auto", background: "#fff", border: `1px solid ${C.bd}`, borderRadius: 14, padding: "22px 24px 18px",
          boxShadow: "0 16px 40px rgba(20,16,40,.16)", animation: "qkpDlg .22s cubic-bezier(.2,.8,.2,1) both", fontFamily: FONT, color: C.ink }}>
        <div style={{ fontSize: 16, fontWeight: 600, marginBottom: 10 }}>{title}</div>
        {step === "load" && <div style={{ fontSize: 13.5, color: C.ink2, display: "flex", alignItems: "center", gap: 8 }}><Spinner /> {t("正在生成密钥…")}</div>}
        {step === "key" && (
          <div style={{ fontSize: 13.5, color: C.ink2, lineHeight: 1.7 }}>
            <div>{t("1. 打开验证器 App（Google Authenticator、Microsoft Authenticator、1Password 等），选「手动输入」，把下面这串密钥填进去：")}</div>
            {info?.secret && (
              <div style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 8 }}>
                <code data-qk-2fa-secret style={{ ...mono, flex: "1 1 auto" }}>{info.secret}</code>
                <Btn small onClick={() => copy(String(info.secret).replace(/ /g, ""), "secret")}>{copied === "secret" ? <><Check size={12} /> {t("已复制")}</> : t("复制")}</Btn>
              </div>
            )}
            {info?.otpauth && (
              <div style={{ marginTop: 6, fontSize: 12.5, color: C.ink3 }}>
                {t("支持链接的 App 也可以直接打开：")}<a href={info.otpauth} style={{ color: C.acc, wordBreak: "break-all" }}>{t("在验证器里添加 Lucia")}</a>
              </div>
            )}
            <div style={{ marginTop: 12 }}>{t("2. 输入 App 里显示的 6 位验证码，确认无误后才会正式开启：")}</div>
            {codeInput}
          </div>
        )}
        {step === "disable" && (
          <div style={{ fontSize: 13.5, color: C.ink2, lineHeight: 1.7 }}>
            <div>{t("关闭后登录只需要密码。请输入验证器 App 里的 6 位验证码（或一个恢复码）确认：")}</div>
            {codeInput}
          </div>
        )}
        {step === "codes" && (
          <div style={{ fontSize: 13.5, color: C.ink2, lineHeight: 1.7 }}>
            <div>{t("二次验证已开启。下面 8 个恢复码每个只能用一次，用于换手机或验证器丢失时登录——它们只显示这一次，请抄下来或保存到安全的地方。")}</div>
            <div data-qk-2fa-codes style={{ ...mono, marginTop: 10, display: "grid", gridTemplateColumns: "1fr 1fr", gap: "4px 16px" }}>
              {codes.map((c) => <span key={c}>{c}</span>)}
            </div>
            <div style={{ marginTop: 8 }}>
              <Btn small onClick={() => copy(codes.join("\n"), "codes")}>{copied === "codes" ? <><Check size={12} /> {t("已复制")}</> : t("复制全部")}</Btn>
            </div>
          </div>
        )}
        {err && <div style={{ fontSize: 12.5, color: C.red, marginTop: 10, lineHeight: 1.6 }}>{err}</div>}
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 10, marginTop: 20 }}>
          {step === "codes"
            ? <Btn kind="p" onClick={onClose}>{t("我已保存，完成")}</Btn>
            : <>
              <Btn onClick={close} disabled={busy}>{t("取消")}</Btn>
              {step !== "load" && (
                <Btn kind="p" onClick={submit} disabled={busy || !code.trim() || (setup && !info?.secret)}>
                  {busy && <Spinner color="#fff" />}{setup ? t("验证并开启") : t("验证并关闭")}
                </Btn>
              )}
            </>}
        </div>
      </div>
    </div>, document.body);
}

// ── 设备与会话分区 ──
function Table({ cols, rows, narrow, empty, delay = 0 }: { cols: { k: string; label: string; w?: string; align?: "right" }[]; rows: Record<string, ReactNode>[]; narrow: boolean; empty: string; delay?: number }) {
  if (!rows.length) return <div className="qkp-rise" style={{ animationDelay: `${delay}ms`, fontSize: 13, color: C.ink3, padding: "12px 0 14px", borderBottom: `1px solid ${C.line}` }}>{empty}</div>;
  if (narrow) {
    return (
      <div>
        {rows.map((r, i) => (
          <div key={i} className="qkp-rise" style={{ animationDelay: `${delay + i * 30}ms`, padding: "12px 0", borderBottom: `1px solid ${C.line}`, display: "flex", flexDirection: "column", gap: 5 }}>
            {cols.map((c, j) => (r[c.k] == null || r[c.k] === "") ? null : (
              <div key={c.k} style={{ display: "flex", justifyContent: "space-between", gap: 12, fontSize: j === 0 ? 14 : 12.5, color: j === 0 ? C.ink : C.ink2, fontWeight: j === 0 ? 500 : 400 }}>
                {j === 0 ? <span style={{ minWidth: 0 }}>{r[c.k]}</span> : <><span style={{ color: C.ink3, flex: "0 0 auto" }}>{c.label}</span><span style={{ textAlign: "right", minWidth: 0 }}>{r[c.k]}</span></>}
              </div>
            ))}
          </div>
        ))}
      </div>
    );
  }
  const tpl = cols.map((c) => c.w || "1fr").join(" ");
  return (
    <div role="table">
      <div role="row" className="qkp-rise" style={{ animationDelay: `${delay}ms`, display: "grid", gridTemplateColumns: tpl, gap: 16, padding: "10px 0 8px", borderBottom: `1px solid ${C.bd}`, fontSize: 12, color: C.ink3, fontWeight: 500 }}>
        {cols.map((c) => <div key={c.k} role="columnheader" style={{ textAlign: c.align || "left" }}>{c.label}</div>)}
      </div>
      {rows.map((r, i) => (
        <div key={i} role="row" className="qkp-rise" style={{ animationDelay: `${delay + 30 + i * 30}ms`, display: "grid", gridTemplateColumns: tpl, gap: 16, alignItems: "center",
          padding: "12px 0", borderBottom: `1px solid ${C.line}`, fontSize: 13.5, color: C.ink2 }}>
          {cols.map((c, j) => <div key={c.k} role="cell" style={{ minWidth: 0, textAlign: c.align || "left", color: j === 0 ? C.ink : C.ink2, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{r[c.k]}</div>)}
        </div>
      ))}
    </div>
  );
}
function Tag({ children }: { children: ReactNode }) {
  return <span style={{ display: "inline-block", marginLeft: 8, fontSize: 11.5, fontWeight: 600, color: C.acc, background: C.accSoft, borderRadius: 5, padding: "1px 6px", flex: "0 0 auto", whiteSpace: "nowrap" }}>{children}</span>;
}
/** 设备名单元格：图标 + 名称（过长省略·悬停看全）+ 标签（本电脑/当前）不换行 */
function NameCell({ client, label, tag }: { client: string; label: string; tag?: string }) {
  return (
    <span style={{ display: "flex", alignItems: "center", minWidth: 0 }}>
      <DevIcon client={client} />
      <span title={td(label)} style={{ minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{td(label)}</span>
      {tag && <Tag>{tag}</Tag>}
    </span>
  );
}
function DevIcon({ client }: { client: string }) {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke={C.ink3} strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden style={{ marginRight: 8, flex: "0 0 auto" }}>
      {client === "desktop" ? <><rect x="3" y="4" width="18" height="12" rx="2" /><path d="M8 20h8M12 16v4" /></> : <><circle cx="12" cy="12" r="9" /><path d="M3 12h18M12 3c2.5 3 2.5 15 0 18M12 3c-2.5 3-2.5 15 0 18" /></>}
    </svg>
  );
}

function DevicesSection({ sec, setSec, secErr, unsupported, demo, narrow, openDlg, onClose }: {
  sec: any; setSec: (f: any) => void; secErr: string; unsupported: boolean; demo: boolean; narrow: boolean; openDlg: (d: DlgSpec) => void; onClose: () => void;
}) {
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState("");
  if (!sec) return <SecLoading err={secErr} unsupported={unsupported} />;
  const run = async (key: string, fn: () => Promise<void>) => {
    setErr(""); setBusy(key);
    try { await fn(); } catch (e: any) { setErr(errText(e, "操作失败，请稍后重试")); } finally { setBusy(""); }
  };
  const decide = (id: any, approve: boolean) => run(`l${id}`, async () => {
    if (demo) await sleep(400); else await profileApi.decideLogin(id, approve);
    setSec((s: any) => ({ ...s, pending_logins: (s.pending_logins || []).filter((x: any) => x.id !== id) }));
  });
  const removeTrusted = (id: any) => run(`t${id}`, async () => {
    if (demo) await sleep(300); else await profileApi.removeTrusted(id);
    setSec((s: any) => ({ ...s, trusted: (s.trusted || []).filter((x: any) => x.id !== id) }));
  });
  const revoke = (s0: any) => {
    const go = async () => {
      if (demo) { await sleep(400); setSec((s: any) => ({ ...s, sessions: (s.sessions || []).filter((x: any) => x.sid !== s0.sid) })); return; }
      const r = await profileApi.revokeSession(s0.sid);
      if (r?.current || s0.current) { onClose(); forceSignedOut(); return; }
      setSec((s: any) => ({ ...s, sessions: (s.sessions || []).filter((x: any) => x.sid !== s0.sid) }));
    };
    if (s0.current) openDlg({ title: t("退出当前设备？"), body: t("退出后需要重新登录。"), confirm: t("退出"), onConfirm: go });
    else void run(`s${s0.sid}`, go);
  };
  const pend: any[] = sec.pending_logins || [];
  const sessions: any[] = sec.sessions || [];
  const apps: any[] = sec.apps || [];
  const trusted: any[] = sec.trusted || [];
  let d = 0; const nx = () => (d += 40);
  return (
    <div>
      {err && <div style={{ fontSize: 12.5, color: C.red, margin: "12px 0 0" }}>{err}</div>}
      {pend.length > 0 && (
        <>
          <SubTitle delay={0}>{t("待确认的登录")}</SubTitle>
          {pend.map((x, i) => (
            <div key={x.id} data-qk-pending-login className="qkp-rise" style={{ animationDelay: `${i * 30}ms`, display: "flex", flexDirection: narrow ? "column" : "row", alignItems: narrow ? "stretch" : "center",
              gap: 12, padding: "14px 16px", margin: "8px 0 4px", border: `1px solid ${C.bd}`, borderRadius: 12, background: "#fff" }}>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontSize: 14, fontWeight: 500 }}>{t("新设备正在登录您的账户")}</div>
                <div style={{ fontSize: 12.5, color: C.ink3, marginTop: 3 }}>{x.label ? td(x.label) : t("未知设备")} · {loc(x.location)} · {relWhen(x.created_at) || fmtTs(x.created_at)}</div>
              </div>
              <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
                <Btn small disabled={busy === `l${x.id}`} onClick={() => decide(x.id, false)}>{t("拒绝")}</Btn>
                <Btn small kind="p" disabled={busy === `l${x.id}`} onClick={() => decide(x.id, true)}>{busy === `l${x.id}` && <Spinner color="#fff" />}{t("允许")}</Btn>
              </div>
            </div>
          ))}
        </>
      )}
      <SubTitle delay={nx()}>{t("本机应用")}</SubTitle>
      <Table narrow={narrow} delay={d} empty={t("还没有在电脑上安装 Lucia 桌面端")}
        cols={[{ k: "n", label: t("名称"), w: "minmax(0,2.4fr)" }, { k: "p", label: t("平台"), w: "minmax(0,0.9fr)" }, { k: "c", label: t("添加日期"), w: "110px" }, { k: "l", label: t("最后在线"), w: "124px" }]}
        rows={apps.map((a) => ({ n: <NameCell client="desktop" label={String(a.label || "")} tag={a.current ? t("本电脑") : undefined} />, p: a.platform || "—", c: fmtDay(a.created_at), l: a.current ? t("在线") : fmtTs(a.last_seen_at) }))} />
      <SubTitle delay={nx()}>{t("受信任的设备")}</SubTitle>
      <Table narrow={narrow} delay={d} empty={t("暂无受信任的设备")}
        cols={[{ k: "n", label: t("设备"), w: "minmax(0,2.6fr)" }, { k: "c", label: t("添加日期"), w: "minmax(0,1fr)" }, { k: "a", label: "", w: "88px", align: "right" }]}
        rows={trusted.map((x) => ({ n: <NameCell client={x.client || (/桌面端|desktop/i.test(String(x.label)) ? "desktop" : "browser")} label={String(x.label || "")} tag={x.current ? t("本设备") : undefined} />, c: fmtDay(x.trusted_at || x.created_at),
          a: <Btn small disabled={busy === `t${x.id}`} onClick={() => removeTrusted(x.id)}>{t("移除")}</Btn> }))} />
      <SubTitle delay={nx()}>{t("活跃会话")}</SubTitle>
      <Table narrow={narrow} delay={d} empty={t("暂无活跃会话")}
        cols={[{ k: "n", label: t("设备"), w: "minmax(0,2.6fr)" }, { k: "l", label: t("位置"), w: "minmax(0,1.1fr)" }, { k: "c", label: t("创建时间"), w: "124px" },
          { k: "u", label: t("最近活动"), w: "124px" }, { k: "a", label: "", w: "64px", align: "right" }]}
        rows={sessions.map((s) => ({ n: <NameCell client={s.client} label={String(s.label || "")} tag={s.current ? t("当前") : undefined} />, l: loc(s.location), c: fmtTs(s.created_at),
          u: s.current ? t("现在") : fmtTs(s.last_active), a: <Btn small disabled={busy === `s${s.sid}`} onClick={() => revoke(s)}>{t("退出")}</Btn> }))} />
      <McpTokens demo={demo} />
    </div>
  );
}

// ── 命令式挂载 ──
let _host: HTMLDivElement | null = null;
let _root: Root | null = null;
let _setSection: ((s: Section) => void) | null = null;

function PanelHost({ opts, onClose }: { opts: OpenProfileOpts; onClose: () => void }) {
  const [section, setSection] = useState<Section>(opts.section || "profile");
  useEffect(() => { _setSection = setSection; return () => { _setSection = null; }; }, []);
  return <ProfilePanel opts={opts} section={section} setSection={setSection} onClose={onClose} />;
}

/** 打开个人设置面板（已开着则切到指定分区）。返回关闭函数。 */
export function openProfilePanel(opts: OpenProfileOpts = {}): () => void {
  // 公开演示版：这里的演示态会「假装保存成功」（改资料 / 开二次验证 / 删除账户）——演示版一律只提示不可用
  if (__PUBLIC_DEMO__) { demoUnavailable(); return () => {}; }
  ensureCss();
  const close = () => {
    const r = _root, h = _host;
    _root = null; _host = null; _setSection = null;
    // 先让输入框的卸载清理（落库未到点的输入）在同一 tick 执行
    setTimeout(() => { try { r?.unmount(); } catch { /* ignore */ } h?.remove(); }, 0);
  };
  if (_root && _host) { if (opts.section) _setSection?.(opts.section); return close; }
  _host = document.createElement("div");
  _host.setAttribute("data-qk-profile-host", "");
  document.body.appendChild(_host);
  _root = createRoot(_host);
  _root.render(<PanelHost opts={opts} onClose={close} />);
  return close;
}

// ── 右上角头像（带安全提示浮层）──
/** 右上角头像：读个人资料 store；watch=true 时顺带挂「新设备登录确认 / 新设备登录提醒」浮层（真实会话才轮询）。 */
export function UserAvatar({ size, fallback, demo, bg, color, fontSize, watch, style }: {
  size: number; fallback: string; demo?: boolean; bg?: string; color?: string; fontSize?: number; watch?: boolean; style?: CSSProperties;
}) {
  return (
    <>
      <MyAvatar size={size} fallback={fallback} demo={demo} bg={bg} color={color} fontSize={fontSize} style={style} />
      {watch && <SecurityWatcher demo={demo} name={fallback} />}
    </>
  );
}

function SecurityWatcher({ demo, name }: { demo?: boolean; name: string }) {
  useLang();
  const real = isRealSession(demo);
  const [pend, setPend] = useState<any[]>([]);
  const [notice, setNotice] = useState<any | null>(null);
  const [noticeOut, setNoticeOut] = useState(false);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const [hidden, setHidden] = useState<Set<string>>(() => new Set());   // 「稍后处理」：本会话收起（设备与会话页仍可处理）
  const seen = useRef<Set<string>>(new Set());
  useEffect(() => {
    if (!real) return;
    ensureCss();
    let alive = true; let timer: any = null; let stop = false;
    const tick = async () => {
      try {
        const r: any = await profileApi.securityPending();
        if (!alive) return;
        setPend(Array.isArray(r?.pending_logins) ? r.pending_logins : []);
        const fresh = (Array.isArray(r?.notices) ? r.notices : []).filter((n: any) => !n.read && !seen.current.has(String(n.id)));
        if (fresh.length) {
          fresh.forEach((n: any) => seen.current.add(String(n.id)));
          setNotice(fresh[0]); setNoticeOut(false);
          profileApi.noticesRead().catch(() => { /* 下次再标 */ });
        }
      } catch (e: any) {
        if (e?.status === 404 || e?.status === 401) stop = true;   // 旧后端没有此端点 / 已登出 → 停轮询
      }
      if (alive && !stop) timer = setTimeout(tick, 30000);
    };
    timer = setTimeout(tick, 2500);
    return () => { alive = false; clearTimeout(timer); };
  }, [real]);
  useEffect(() => {
    if (!notice) return;
    const a = setTimeout(() => setNoticeOut(true), 6000);
    const b = setTimeout(() => setNotice(null), 6400);
    return () => { clearTimeout(a); clearTimeout(b); };
  }, [notice]);
  const shown = pend.filter((x) => !hidden.has(String(x.id)));
  if (!real || (!shown.length && !notice)) return null;
  const decide = async (id: any, approve: boolean) => {
    setBusy(String(id)); setErr("");
    try { await profileApi.decideLogin(id, approve); setPend((l) => l.filter((x) => x.id !== id)); }
    catch (e: any) { setErr(errText(e, "操作失败，请稍后重试")); } finally { setBusy(""); }
  };
  const card: CSSProperties = { width: "min(360px, calc(100vw - 24px))", background: "#fff", border: `1px solid ${C.bd}`, borderRadius: 12,
    boxShadow: "0 12px 32px rgba(20,16,40,.12), 0 2px 6px rgba(20,16,40,.06)", padding: "14px 16px", fontFamily: FONT, color: C.ink };
  const shield = (
    <span style={{ width: 30, height: 30, borderRadius: 8, background: C.accSoft, color: C.acc, display: "inline-flex", alignItems: "center", justifyContent: "center", flex: "0 0 auto" }}>
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M12 3 5 6v5c0 4.5 3 8.2 7 10 4-1.8 7-5.5 7-10V6z" /><path d="m9 12 2 2 4-4" /></svg>
    </span>
  );
  return createPortal(
    // 层级在通知轻提示（100002）之上：登录确认是安全动作，不能被普通通知盖住
    // portal 的合成事件仍沿 React 树冒泡到右上角头像胶囊（会误开关用户菜单）→ 在此截断
    <div className="qkp-root" data-qk-security-watch onClick={(e) => e.stopPropagation()} style={{ position: "fixed", top: 62, right: 16, zIndex: 100003, display: "flex", flexDirection: "column", gap: 10 }}>
      {shown.slice(0, 3).map((x) => (
        <div key={x.id} role="alert" style={{ ...card, animation: "qkpSlide .28s cubic-bezier(.2,.8,.2,1) both" }}>
          <div style={{ display: "flex", gap: 12 }}>
            {shield}
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ display: "flex", alignItems: "flex-start", gap: 8 }}>
                <div style={{ fontSize: 14, fontWeight: 600, flex: 1 }}>{t("新设备正在登录您的账户")}</div>
                <button type="button" aria-label={t("稍后处理")} title={t("稍后处理")} className="qkp-x" onClick={() => setHidden((h) => new Set(h).add(String(x.id)))}
                  style={{ width: 22, height: 22, border: "none", background: "transparent", borderRadius: 6, cursor: "pointer", color: C.ink3, flex: "0 0 auto", padding: 0, display: "inline-flex", alignItems: "center", justifyContent: "center" }}>
                  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round"><path d="M6 6l12 12M18 6 6 18" /></svg>
                </button>
              </div>
              <div style={{ fontSize: 12.5, color: C.ink3, marginTop: 3, lineHeight: 1.5 }}>{x.label ? td(x.label) : t("未知设备")} · {loc(x.location)} · {relWhen(x.created_at) || fmtTs(x.created_at)}</div>
              <div style={{ fontSize: 12.5, color: C.ink2, marginTop: 6, lineHeight: 1.5 }}>{t("如果不是您本人操作，请点「拒绝」并尽快修改密码。")}</div>
              {err && <div style={{ fontSize: 12.5, color: C.red, marginTop: 6 }}>{err}</div>}
              <div style={{ display: "flex", gap: 8, justifyContent: "flex-end", marginTop: 10 }}>
                <Btn small disabled={busy === String(x.id)} onClick={() => decide(x.id, false)}>{t("拒绝")}</Btn>
                <Btn small kind="p" disabled={busy === String(x.id)} onClick={() => decide(x.id, true)}>{t("允许")}</Btn>
              </div>
            </div>
          </div>
        </div>
      ))}
      {notice && (
        <div role="status" style={{ ...card, opacity: noticeOut ? 0 : 1, transform: noticeOut ? "translateY(-6px)" : "none", transition: "opacity .35s, transform .35s",
          animation: "qkpSlide .28s cubic-bezier(.2,.8,.2,1) both" }}>
          <div style={{ display: "flex", gap: 12, alignItems: "flex-start" }}>
            {shield}
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontSize: 14, fontWeight: 600 }}>{t("您的账户刚刚在新设备上登录")}</div>
              {notice.text && <div style={{ fontSize: 12.5, color: C.ink3, marginTop: 3, lineHeight: 1.5 }}>{String(notice.text)}</div>}
              <button type="button" className="qkp-link" style={{ fontSize: 12.5, marginTop: 6 }}
                onClick={() => { setNotice(null); openProfilePanel({ demo, name, section: "devices" }); }}>{t("查看设备与会话")}</button>
            </div>
          </div>
        </div>
      )}
    </div>,
    document.body,
  );
}

// 头像 store 的「重新拉取」对外暴露（登录换人后 LiquidApp 无需感知：store 按 token 自动重拉）
export { reloadProfile };
