
// 海外热门话题：左上角小把手，下滑展开当日热门（X trends·每天更新一次·最多 30 条）。后端未配接入（enabled=false）→ 整个
// 把手都不渲染，零打扰；点条目在浏览器打开 X 搜索。暖金质感与全站一致（否了黑白版）。best-effort·失败静默。
import { useEffect, useRef, useState } from "react";
import { api, hasBackend, isLoggedIn } from "./api";
import { t, useLang } from "./i18n";

const INK = "#f3e6d4", DIM = "#b29a82", SANS = "'Hanken Grotesk', sans-serif";

type Trend = { rank: number; name: string; posts?: number | null };

function fmtPosts(n?: number | null): string {
  if (!n || n <= 0) return "";
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
  if (n >= 1e3) return `${Math.round(n / 1e3)}K`;
  return String(n);
}

function fmtDay(ts: number): string {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  return `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

export function TrendsPanel() {
  useLang();
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<Trend[]>([]);
  const [ts, setTs] = useState(0);
  const [on, setOn] = useState(false);          // 后端 enabled 才露把手
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    const pull = async () => {
      if (!alive.current || !hasBackend() || !isLoggedIn()) return;
      try {
        const r = await api.trends();
        if (!alive.current || !r) return;
        setOn(!!r.enabled);
        setItems(Array.isArray(r.items) ? r.items : []);
        setTs(Number(r.updated_ts) || 0);
      } catch { /* 静默 */ }
    };
    const t0 = setTimeout(pull, 6000);          // 登录后 6s 首拉
    const iv = setInterval(pull, 6 * 3600 * 1000);   // 数据一天一换，6h 复查足够
    return () => { alive.current = false; clearTimeout(t0); clearInterval(iv); };
  }, []);
  if (!on) return null;
  const openX = (name: string) => {
    const url = `https://x.com/search?q=${encodeURIComponent(name)}`;
    const d = (window as any).qkDesktop;
    if (d?.openExternal) d.openExternal(url); else window.open(url, "_blank");
  };
  return (
    <div style={{ position: "fixed", left: 18, top: 44, zIndex: 100001, fontFamily: SANS }}>
      <div onClick={() => setOpen(!open)} title={t("海外热门")}
        style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer", userSelect: "none",
          padding: "6px 12px", borderRadius: 999,
          background: open ? "rgba(45,30,18,0.98)" : "rgba(26,17,11,0.92)",
          border: "1px solid rgba(255,184,104,.26)", boxShadow: "0 10px 30px rgba(0,0,0,.4)",
          transition: "background .15s" }}>
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="#ffd9a0" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <polyline points="23 6 13.5 15.5 8.5 10.5 1 18" /><polyline points="17 6 23 6 23 12" />
        </svg>
        <span style={{ fontSize: 12, fontWeight: 600, color: INK }}>{t("海外热门")}</span>
        <span style={{ fontSize: 10.5, color: DIM, transform: open ? "rotate(180deg)" : "none", transition: "transform .2s" }}>▾</span>
      </div>
      {open && (
        <div style={{ position: "absolute", left: 0, top: 40, width: "min(330px,86vw)",
          background: "rgba(26,17,11,0.97)", border: "1px solid rgba(255,184,104,.26)", borderRadius: 14,
          boxShadow: "0 22px 60px rgba(0,0,0,.55)", overflow: "hidden", animation: "qkToastIn .25s cubic-bezier(.16,1,.3,1)" }}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between",
            padding: "11px 14px 9px", borderBottom: "1px solid rgba(255,184,104,.14)" }}>
            <span style={{ fontSize: 12.5, fontWeight: 700, color: INK }}>{t("海外热门")}</span>
            <span style={{ fontSize: 11, color: DIM }}>{ts ? `${fmtDay(ts)} · ` : ""}{t("每日更新")}</span>
          </div>
          <div style={{ maxHeight: "min(480px,62vh)", overflowY: "auto", padding: "4px 0" }}>
            {items.length === 0 && (
              <div style={{ padding: "24px 16px", textAlign: "center", color: DIM, fontSize: 12.5 }}>{t("今日榜单暂未取到，稍后自动重试")}</div>
            )}
            {items.map((it) => (
              <div key={it.rank} onClick={() => openX(it.name)}
                style={{ display: "flex", alignItems: "baseline", gap: 10, padding: "8px 14px", cursor: "pointer",
                  borderBottom: "1px solid rgba(255,184,104,.07)" }}>
                <span style={{ width: 18, textAlign: "right", fontSize: 11.5, fontWeight: 700,
                  color: it.rank <= 3 ? "#ffd9a0" : DIM, fontVariantNumeric: "tabular-nums", flexShrink: 0 }}>{it.rank}</span>
                <span style={{ fontSize: 12.5, color: INK, lineHeight: 1.5, wordBreak: "break-word", flex: 1 }}>{it.name}</span>
                {fmtPosts(it.posts) && <span style={{ fontSize: 10.5, color: DIM, flexShrink: 0, fontVariantNumeric: "tabular-nums" }}>{fmtPosts(it.posts)}</span>}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
