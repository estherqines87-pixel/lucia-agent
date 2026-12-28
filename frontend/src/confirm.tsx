// 全局应用内确认弹层：替换原生 window.confirm（那个带 "frontend" 标题的丑窗）。
// 用法：if (await uiConfirm("要删除吗？")) { ... }
// 主题：默认经典暖黑；2.0 外壳(LiquidApp)挂载时 setConfirmTheme("v2") → 白底一层卡片（减法标准），卸载还原。
import { useEffect, useState } from "react";
import { t, useLang } from "./i18n";

let _show: ((msg: string, resolve: (v: boolean) => void) => void) | null = null;
// 带一个可选输入框的确认（驳回审批时写批注）。返回输入的文字（可为空串）；取消 → null。
let _showNote: ((msg: string, placeholder: string, resolve: (v: string | null) => void) => void) | null = null;
let _theme: "classic" | "v2" = "classic";
let _themeSync: ((v: "classic" | "v2") => void) | null = null;

const _noteRef: { v: string } = { v: "" };   // 输入框当前值（确定时读·避免闭包拿到旧值）

export function setConfirmTheme(v: "classic" | "v2") { _theme = v; _themeSync?.(v); }
/** 当前确认框主题（再验身小框 reauth.tsx 跟它同一套：2.0 白卡 / 经典暖黑）。 */
export function getConfirmTheme(): "classic" | "v2" { return _theme; }

export function uiConfirm(message: string): Promise<boolean> {
  return new Promise((resolve) => {
    if (_show) _show(message, resolve);
    else resolve(typeof window !== "undefined" ? window.confirm(message) : true); // 兜底
  });
}

export function uiConfirmNote(message: string, placeholder = ""): Promise<string | null> {
  return new Promise((resolve) => {
    if (_showNote) _showNote(message, placeholder, resolve);
    else if (typeof window !== "undefined") resolve(window.prompt(message, "") ?? null);   // 兜底
    else resolve("");
  });
}

export function ConfirmHost() {
  useLang();
  const [st, setSt] = useState<{ msg: string; resolve: (v: boolean) => void; note?: string } | null>(null);
  const [noteVal, setNoteVal] = useState("");
  const [theme, setTheme] = useState<"classic" | "v2">(_theme);
  useEffect(() => {
    _show = (msg, resolve) => setSt({ msg, resolve });
    _showNote = (msg, placeholder, resolve) => {
      setNoteVal("");
      // 输入模式：确定 → 把输入框里的字交回去；取消 → null
      setSt({ msg, note: placeholder, resolve: (ok: boolean) => resolve(ok ? (_noteRef.v || "").trim().slice(0, 500) : null) });
    };
    _themeSync = setTheme;
    return () => { _show = null; _showNote = null; _themeSync = null; };
  }, []);
  _noteRef.v = noteVal;
  if (!st) return null;
  const done = (v: boolean) => { st.resolve(v); setSt(null); };
  const v2 = theme === "v2";
  return (
    <div onClick={() => done(false)} onKeyDown={(e) => { if (e.key === "Escape") done(false); }}
      // 确认框是「弹窗里的追问」，必须压在一切弹窗之上——原 100000 低于渠道连接向导(100500)，向导里点「断开连接」确认框被盖住
      // 点不到（演示截图实测）
      style={{ position: "fixed", inset: 0, zIndex: 100600, display: "flex", alignItems: "center", justifyContent: "center",
      padding: 24, background: v2 ? "rgba(20,18,30,.28)" : "rgba(8,5,3,0.6)",
      // 大厂减法标准：2.0 只留一层白卡+细边，不要毛玻璃/渐变/内高光（经典暗色版不动）
      backdropFilter: v2 ? undefined : "blur(8px)", WebkitBackdropFilter: v2 ? undefined : "blur(8px)",
      fontFamily: v2 ? '"Inter", -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei UI", sans-serif' : "'Hanken Grotesk',sans-serif" }}>
      <div role="alertdialog" aria-modal="true" onClick={(e) => e.stopPropagation()} style={v2
        ? { width: "min(400px,92vw)", color: "#1a1920", borderRadius: 14, padding: "22px 24px 18px",
            background: "#fff", border: "1px solid #e9e6f1", boxShadow: "0 12px 32px rgba(20,18,40,.12)" }
        : { width: "min(384px,92vw)", background: "rgba(26,17,11,0.98)", color: "#f3e6d4",
            border: "1px solid rgba(255,184,104,.22)", borderRadius: 16, padding: "22px 24px", boxShadow: "0 30px 80px rgba(0,0,0,.6)" }}>
        <div style={{ fontSize: v2 ? 15 : 14, lineHeight: 1.7, marginBottom: st.note != null ? 12 : 20, whiteSpace: "pre-wrap" }}>{t(st.msg)}</div>
        {st.note != null && (
          <textarea autoFocus value={noteVal} maxLength={500} rows={3} placeholder={st.note ? t(st.note) : ""}
            onChange={(e) => setNoteVal(e.target.value)} onKeyDown={(e) => { if (e.key === "Escape") done(false); }}
            style={{ width: "100%", boxSizing: "border-box", resize: "vertical", marginBottom: 16, fontSize: 14, lineHeight: 1.6,
              padding: "8px 10px", borderRadius: 8, fontFamily: "inherit", outline: "none",
              ...(v2 ? { color: "#1a1920", background: "#fff", border: "1px solid #d9d5e3" }
                : { color: "#f3e6d4", background: "rgba(255,255,255,.04)", border: "1px solid rgba(255,200,140,.2)" }) }} />
        )}
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 10 }}>
          <button type="button" onClick={() => done(false)} style={v2
            ? { cursor: "pointer", fontSize: 14, color: "#2a2733", borderRadius: 8, height: 34, padding: "0 16px",
                background: "#fff", border: "1px solid #d9d5e3", fontFamily: "inherit" }
            : { cursor: "pointer", fontSize: 13, color: "#b29a82", background: "transparent", border: "1px solid rgba(255,200,140,.2)", borderRadius: 999, padding: "7px 18px", fontFamily: "inherit" }}>{t("取消")}</button>
          <button type="button" autoFocus={st.note == null} onClick={() => done(true)} style={v2
            ? { cursor: "pointer", fontSize: 14, fontWeight: 600, color: "#fff", borderRadius: 8, height: 34, padding: "0 18px",
                background: "#6d28d9", border: "1px solid #6d28d9", fontFamily: "inherit" }
            : { cursor: "pointer", fontSize: 13, fontWeight: 600, color: "#3a1c08", background: "linear-gradient(135deg,#ffd9a0,#e88c4a)", border: "none", borderRadius: 999, padding: "7px 18px", fontFamily: "inherit" }}>{t("确定")}</button>
        </div>
      </div>
    </div>
  );
}
