// 高危操作再验身小框：api.withReauth() 被 428 + X-QK-Reauth 拦下时弹出，开了二次验证的账号输验证器 6 位码（或恢复码），
// 没开的输登录密码；验过 → 后端会话记 10 分钟 → 自动重放原请求。视觉与全局确认框同一套（confirm.tsx：2.0 白底一层卡片 /
// 经典暖黑），层级压在确认框之上（确认框里再弹它）。
import { useEffect, useRef, useState } from "react";
import { api, setReauthHandler } from "./api";
import { getConfirmTheme } from "./confirm";
import { t, td, useLang } from "./i18n";

type Pending = { mode: string; resolve: (ok: boolean) => void };
let _show: ((p: Pending) => void) | null = null;

export function ReauthHost() {
  useLang();
  const [st, setSt] = useState<Pending | null>(null);
  const [val, setVal] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const inputRef = useRef<HTMLInputElement | null>(null);
  useEffect(() => {
    _show = (p) => { setVal(""); setErr(""); setBusy(false); setSt(p); };
    setReauthHandler((mode) => new Promise<boolean>((resolve) => { if (_show) _show({ mode, resolve }); else resolve(false); }));
    return () => { _show = null; setReauthHandler(null); };
  }, []);
  useEffect(() => { if (st) setTimeout(() => inputRef.current?.focus(), 30); }, [st]);
  if (!st) return null;
  const v2 = getConfirmTheme() === "v2";
  const code = st.mode === "code";
  const done = (ok: boolean) => { st.resolve(ok); setSt(null); };
  const go = async () => {
    const v = val.trim();
    if (!v || busy) return;
    setBusy(true); setErr("");
    try {
      await api.reauth(code ? { code: v } : { password: v });
      done(true);
    } catch (e: any) {
      setErr(e?.detail ? td(String(e.detail)) : (e?.status ? t("验证失败，请重试") : t("连不上服务器，请检查网络后重试")));
      setBusy(false);
    }
  };
  const font = v2 ? '"Inter", -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei UI", sans-serif' : "'Hanken Grotesk',sans-serif";
  const ink = v2 ? "#1a1920" : "#f3e6d4";
  const ink2 = v2 ? "#5b5868" : "#b29a82";
  return (
    <div onClick={() => !busy && done(false)} onKeyDown={(e) => { if (e.key === "Escape" && !busy) done(false); }}
      style={{ position: "fixed", inset: 0, zIndex: 100700, display: "flex", alignItems: "center", justifyContent: "center",
        padding: 24, background: v2 ? "rgba(20,18,30,.28)" : "rgba(8,5,3,0.6)",
        backdropFilter: v2 ? undefined : "blur(8px)", WebkitBackdropFilter: v2 ? undefined : "blur(8px)", fontFamily: font }}>
      <div role="dialog" aria-modal="true" aria-label={t("再验证一次身份")} onClick={(e) => e.stopPropagation()} style={v2
        ? { width: "min(400px,92vw)", color: ink, borderRadius: 14, padding: "22px 24px 18px",
            background: "#fff", border: "1px solid #e9e6f1", boxShadow: "0 12px 32px rgba(20,18,40,.12)" }
        : { width: "min(384px,92vw)", background: "rgba(26,17,11,0.98)", color: ink,
            border: "1px solid rgba(255,184,104,.22)", borderRadius: 16, padding: "22px 24px", boxShadow: "0 30px 80px rgba(0,0,0,.6)" }}>
        <div style={{ fontSize: 16, fontWeight: 600, marginBottom: 8 }}>{t("再验证一次身份")}</div>
        <div style={{ fontSize: 13.5, lineHeight: 1.7, color: ink2, marginBottom: 14 }}>
          {code ? t("这是高风险操作。请输入验证器 App 里的 6 位验证码（或一个恢复码），10 分钟内不再重复询问。")
            : t("这是高风险操作。请输入登录密码确认是您本人，10 分钟内不再重复询问。")}
        </div>
        <input ref={inputRef} value={val} onChange={(e) => setVal(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") go(); }}
          type={code ? "text" : "password"} inputMode={code ? "numeric" : undefined} autoComplete={code ? "one-time-code" : "current-password"}
          placeholder={code ? t("6 位验证码 / 恢复码") : t("登录密码")} disabled={busy}
          style={{ width: "100%", boxSizing: "border-box", height: 38, borderRadius: v2 ? 8 : 10, padding: "0 12px", fontSize: 15, fontFamily: "inherit",
            letterSpacing: code ? 2 : undefined, outline: "none",
            background: v2 ? "#fff" : "rgba(255,255,255,.06)", color: ink,
            border: v2 ? "1px solid #d9d5e3" : "1px solid rgba(255,200,140,.25)" }} />
        {err && <div style={{ fontSize: 12.5, color: v2 ? "#b42318" : "#ffb4a2", marginTop: 8, lineHeight: 1.6 }}>{err}</div>}
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 10, marginTop: 18 }}>
          <button type="button" disabled={busy} onClick={() => done(false)} style={v2
            ? { cursor: "pointer", fontSize: 14, color: "#2a2733", borderRadius: 8, height: 34, padding: "0 16px",
                background: "#fff", border: "1px solid #d9d5e3", fontFamily: "inherit" }
            : { cursor: "pointer", fontSize: 13, color: "#b29a82", background: "transparent", border: "1px solid rgba(255,200,140,.2)", borderRadius: 999, padding: "7px 18px", fontFamily: "inherit" }}>{t("取消")}</button>
          <button type="button" disabled={busy || !val.trim()} onClick={go} style={v2
            ? { cursor: busy ? "default" : "pointer", fontSize: 14, fontWeight: 600, color: "#fff", borderRadius: 8, height: 34, padding: "0 18px",
                background: "#6d28d9", border: "1px solid #6d28d9", fontFamily: "inherit", opacity: busy || !val.trim() ? 0.55 : 1 }
            : { cursor: busy ? "default" : "pointer", fontSize: 13, fontWeight: 600, color: "#3a1c08", background: "linear-gradient(135deg,#ffd9a0,#e88c4a)", border: "none", borderRadius: 999, padding: "7px 18px", fontFamily: "inherit", opacity: busy || !val.trim() ? 0.55 : 1 }}>
            {busy ? t("验证中…") : t("确认")}
          </button>
        </div>
      </div>
    </div>
  );
}
