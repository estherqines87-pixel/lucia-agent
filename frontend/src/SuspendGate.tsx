// 断供全屏拦截层：已登录会话遇 402（服务商远程停用 / 企业被停 / 授权到期）→ 盖一层友好提示，而非各组件白屏/报错。积分不
// 足不走这里（X-QK-402: points 只出积分提示·见 api.ts）。计费只按积分：没有「续费」了——服务商恢复后点「重试」或「重新登
// 录」即可。
import { useEffect, useState } from "react";
import { setSuspendHandler, setToken } from "./api";
import { t, useLang } from "./i18n";

const WARM = "#f3e6d4", DIM = "#b29a82", GOLD = "#ffd9a0", AMBER = "#e88c4a";
const SANS = "'Hanken Grotesk', sans-serif", SERIF = "'Fraunces', serif";

export function SuspendGate() {
  useLang();
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => { setSuspendHandler((m) => setMsg(m)); }, []);
  if (msg == null) return null;
  const relogin = () => { setToken(""); try { localStorage.removeItem("qk_session_token"); } catch { /* ignore */ } location.reload(); };
  return (
    <div style={{ position: "fixed", inset: 0, zIndex: 100001, display: "flex", alignItems: "center", justifyContent: "center", padding: 24,
      background: "#0b0806", backgroundImage: "radial-gradient(900px 600px at 50% 32%, rgba(232,140,74,.14), transparent 62%)",
      fontFamily: SANS, color: WARM }}>
      <div style={{ width: "min(440px,92vw)", textAlign: "center" }}>
        <div style={{ width: 64, height: 64, margin: "0 auto 22px", borderRadius: 999, display: "flex", alignItems: "center", justifyContent: "center",
          background: "rgba(232,140,74,.12)", border: "1px solid rgba(255,184,104,.3)" }}>
          <svg width="30" height="30" viewBox="0 0 24 24" fill="none" stroke={GOLD} strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
            <circle cx="12" cy="12" r="9" /><path d="M12 8v4M12 16h.01" />
          </svg>
        </div>
        <div style={{ fontFamily: SERIF, fontSize: 25, fontWeight: 700, marginBottom: 12 }}>{t("服务已暂停")}</div>
        <div style={{ fontSize: 14, lineHeight: 1.75, color: DIM, marginBottom: 26 }}>{t(msg)}</div>
        <div style={{ display: "flex", gap: 12, justifyContent: "center" }}>
          <span onClick={() => location.reload()} style={{ cursor: "pointer", fontSize: 14, fontWeight: 600, color: "#3a1c08",
            background: "linear-gradient(135deg,#ffd9a0,#e88c4a)", borderRadius: 999, padding: "11px 26px" }}>{t("已处理 · 重试")}</span>
          <span onClick={relogin} style={{ cursor: "pointer", fontSize: 14, color: DIM, border: "1px solid rgba(255,200,140,.22)",
            borderRadius: 999, padding: "11px 22px" }}>{t("重新登录")}</span>
        </div>
        <div style={{ fontSize: 11.5, color: "rgba(178,154,130,.6)", marginTop: 22 }}>{t("如有疑问，请联系 Lucia 客服")}</div>
      </div>
    </div>
  );
}
