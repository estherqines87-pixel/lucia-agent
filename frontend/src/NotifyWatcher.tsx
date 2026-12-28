
// AI 主动桌面通知（#2）+ 消息通知中心：
// - toast/系统通知照旧：登录后轮询 /api/dashboard/notifications，新事件弹几秒淡出；
// - 新增右下角铃铛：同一批通知在后端落了持久历史账，铃铛可回溯（列表+时间+未读数）；打开面板即标已读（每用户各记各的水
//   位）。toast 弹在铃铛上方 = 同一个「通知角」。仅 boss/manager 有数据（后端已限）；价格红线正交（队列/历史只搬已过滤
//   安全文本）。best-effort·失败静默。通知中心重做：2.0 外壳（light）**不再渲染右下角铃铛**——唯一入口=顶栏右上角铃铛（
//   LiquidApp·NotifyPanel）；这里只负责「新通知到达→右上角几秒自动消失的轻提示」+ 桌面系统通知，并广播 qk-notify-new 让
//   铃铛刷新、点轻提示广播 qk-notify-open 打开铃铛面板。旧壳（home·暖金深色）原样保留右下角铃铛（dark 分支不动）。
import { useEffect, useRef, useState } from "react";
import { api, hasBackend, isLoggedIn } from "./api";
import { t, td, tdSeg, useLang } from "./i18n";
import { toNotifyView, type NotifyView } from "./notifyFormat";
import { AgentAvatar } from "./NotifyPanel";

const D = (() => { try { return (window as any).qkDesktop; } catch { return null; } })();
// 铃铛/toast 原来只有 1.0 暖金深色一套——压在 2.0 紫韵浅色界面上像"冒出来的旧版"。按外壳传 light 切换两套色板；老壳
// (home)保持暖金原样。
const PAL = {
  dark: { fg: "#f3e6d4", dim: "#b29a82", acc: "#ffd9a0",
          bg: "rgba(26,17,11,0.97)", bg2: "rgba(45,30,18,0.98)", bd: "1px solid rgba(255,184,104,.26)",
          line: "1px solid rgba(255,184,104,.14)", line2: "1px solid rgba(255,184,104,.07)",
          shadow: "0 18px 50px rgba(0,0,0,.5)", font: "'Hanken Grotesk', sans-serif" },
  light: { fg: "#1c1c22", dim: "rgba(28,28,34,.62)", acc: "#6d28d9",
           bg: "rgba(255,255,255,0.97)", bg2: "rgba(245,242,252,0.98)", bd: "1px solid rgba(109,40,217,.22)",
           line: "1px solid rgba(28,28,34,.10)", line2: "1px solid rgba(28,28,34,.06)",
           shadow: "0 18px 50px rgba(76,50,160,.22)",
           font: '"Inter", -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif' },
};

type Toast = { id: number; from: string; text: string; v?: NotifyView };
type CenterItem = { id: number; ts: number; from: string; text: string };

// 桌面通知开关（与应用内 toast 同口径）：qk_notify === "0" 即关，关了桌面通知和 toast 都不弹。
// 注意：开关只管「弹不弹」，历史账照落——关了通知也能在铃铛里补看。
function notifyOn(): boolean {
  try { return localStorage.getItem("qk_notify") !== "0"; } catch { return true; }
}

function fmtTime(ts: number): string {
  if (!ts) return "";
  const d = new Date(ts * 1000), now = new Date();
  const hm = `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  const sameDay = d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
  return sameDay ? hm : `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${hm}`;
}

export function NotifyWatcher({ light }: { light?: boolean } = {}) {
  useLang();
  const P = light ? PAL.light : PAL.dark;
  const WARM = P.fg, DIM = P.dim, GOLD = P.acc, SANS = P.font;
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<CenterItem[]>([]);
  const [unread, setUnread] = useState(0);
  const [ready, setReady] = useState(false);      // 首次成功拉到通知中心数据才显示铃铛（未登录/未连后端不露）
  const seen = useRef(0);
  const shown = useRef<Set<string>>(new Set());   // 客户端去重：记已弹过事件的 key，防同一事件重复 toast
  const openRef = useRef(false);
  openRef.current = open;
  useEffect(() => {
    let alive = true;
    const tick = async () => {
      // 早退判断挪进 tick 内部：桌面端首启 API_BASE 为空也照建定时器，
      // 配好服务器 + 登录后下一个 tick 自然开始工作，无需重启。
      if (!alive || !hasBackend() || !isLoggedIn()) return;
      try {
        const r = await api.notifications();
        let got = false;
        for (const u of (r?.updates || [])) {
          const from = (u?.from || "AI 团队").toString();
          const text = (u?.text || "").toString();
          if (!text) continue;
          got = true;
          const key = `${from}|${text}`;
          if (shown.current.has(key)) continue;          // 重复事件跳过
          shown.current.add(key);
          if (shown.current.size > 50) {                 // 防 Set 无限增长：只留最近 50 条
            const oldest = shown.current.values().next();
            if (!oldest.done) shown.current.delete(oldest.value);
          }
          if (!notifyOn()) continue;                     // 通知关：桌面通知和 toast 都不弹
          const id = ++seen.current;
          if (light) {
            // 2.0：清洗后的标题+摘要（后端已给结构化字段；旧后端=前端同规则现算）·绝不露内部代号/markdown/emoji
            const v = toNotifyView(u);
            D?.notify?.(`${t("Lucia")} · ${v.agent === "系统" ? t("系统") : v.agent}`, `${td(v.title)}${v.summary ? "\n" + tdSeg(v.summary) : ""}`);
            if (!alive) return;
            setToasts((ts) => [...ts, { id, from, text, v }].slice(-3));
            setTimeout(() => { if (alive) setToasts((ts) => ts.filter((x) => x.id !== id)); }, 5000);
            continue;
          }
          D?.notify?.(`${t("Lucia")} · ${from}`, text);     // 桌面系统通知（仅桌面应用）
          if (!alive) return;
          setToasts((ts) => [...ts, { id, from, text }].slice(-3));  // 应用内 toast
          setTimeout(() => { if (alive) setToasts((ts) => ts.filter((x) => x.id !== id)); }, 6800);
        }
        // 2.0 顶栏铃铛据此刷新；起两个外壳的对话中枢也据此拉一次「批准后续办的结果」并进原会话（旧壳原来不广播）
        if (got) { try { window.dispatchEvent(new CustomEvent("qk-notify-new")); } catch { /* ignore */ } }
      } catch { /* best-effort·静默 */ }
      if (light) return;   // 2.0：铃铛在顶栏（LiquidApp 自己拉 notify-center），这里不再拉历史
      try {
        // 通知中心：同一轮顺手刷历史+未读（打开状态下新来的直接视为已读，别闪红点）
        const c = await api.notifyCenter();
        if (!alive || !c) return;
        setItems(Array.isArray(c.items) ? c.items : []);
        setReady(true);
        if (openRef.current) { setUnread(0); api.notifyCenterRead().catch(() => {}); }
        else setUnread(Number(c.unread) || 0);
      } catch { /* best-effort·静默 */ }
    };
    const t0 = setTimeout(tick, 4000);          // 登录后 4s 首拉
    const iv = setInterval(tick, 25000);        // 之后每 25s
    // 演示/外部注入（LiquidApp 演示态的一条示例轻提示）：detail = 通知条目原样（走同一清洗）
    const onInject = (e: Event) => {
      if (!light || !alive) return;
      const u = (e as CustomEvent).detail || {};
      const v = toNotifyView(u);
      const id = ++seen.current;
      setToasts((ts) => [...ts, { id, from: String(u?.from || ""), text: String(u?.text || ""), v }].slice(-3));
      setTimeout(() => { if (alive) setToasts((ts) => ts.filter((x) => x.id !== id)); }, Number(u?.ttl) || 5000);
    };
    window.addEventListener("qk-notify-toast", onInject);
    return () => { alive = false; clearTimeout(t0); clearInterval(iv); window.removeEventListener("qk-notify-toast", onInject); };
  }, [light]);
  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (next) {                                  // 打开即标已读（历史仍在，只清红点）
      setUnread(0);
      api.notifyCenterRead().catch(() => {});
      api.notifyCenter().then((c) => { if (c && Array.isArray(c.items)) setItems(c.items); }).catch(() => {});
    }
  };
  if (light) {
    // 2.0 轻提示：右上角（顶栏铃铛正下方）·白底一层卡片·几秒自动消失·点一下=打开铃铛面板
    if (!toasts.length) return null;
    return (
      <div data-qk-toast-stack style={{ position: "fixed", top: 64, right: 16, zIndex: 100002, display: "flex", flexDirection: "column", gap: 8,
        width: "min(360px, calc(100vw - 32px))", fontFamily: SANS }}>
        {toasts.map((tt) => { const v = tt.v; if (!v) return null; return (
          <div key={tt.id} role="status" onClick={() => { setToasts((ts) => ts.filter((x) => x.id !== tt.id)); try { window.dispatchEvent(new CustomEvent("qk-notify-open")); } catch { /* ignore */ } }}
            style={{ background: "#fff", border: "1px solid #ebe9f1", borderRadius: 12, padding: "12px 14px", display: "flex", gap: 12, cursor: "pointer",
              boxShadow: "0 12px 32px rgba(20,16,40,.12), 0 2px 6px rgba(20,16,40,.06)", animation: "qkNtfIn .22s ease both", color: "#18171d" }}>
            <AgentAvatar name={v.agent} size={30} seed={tt.id} />
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5, color: "#8d8a99", marginBottom: 2 }}>
                <span>{v.agent === "系统" ? t("系统") : v.agent}</span><span>·</span><span>{t("刚刚")}</span>
              </div>
              <div style={{ fontSize: 15, fontWeight: 600, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{td(v.title)}</div>
              {!!v.summary && <div style={{ fontSize: 14, lineHeight: 1.5, color: "#55535f", marginTop: 2, display: "-webkit-box", WebkitLineClamp: 2,
                WebkitBoxOrient: "vertical", overflow: "hidden", wordBreak: "break-word" }}>{tdSeg(v.summary)}</div>}
            </div>
            <span role="button" aria-label={t("关闭")} onClick={(e) => { e.stopPropagation(); setToasts((ts) => ts.filter((x) => x.id !== tt.id)); }}
              style={{ flex: "0 0 auto", width: 20, height: 20, display: "flex", alignItems: "center", justifyContent: "center", color: "#8d8a99", cursor: "pointer" }}>
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round"><path d="M6 6l12 12M18 6 6 18" /></svg>
            </span>
          </div>
        ); })}
      </div>
    );
  }
  return (
    <>
      {toasts.length > 0 && (
        <div style={{ position: "fixed", right: 18, bottom: 72, zIndex: 100002, display: "flex", flexDirection: "column", gap: 10,
          fontFamily: SANS, pointerEvents: "none", maxWidth: "min(340px,86vw)" }}>
          {toasts.map((tt) => (
            <div key={tt.id} style={{ background: P.bg, color: WARM, border: P.bd,
              borderRadius: 13, padding: "12px 15px", boxShadow: P.shadow, animation: "qkToastIn .3s cubic-bezier(.16,1,.3,1)" }}>
              <div style={{ display: "flex", alignItems: "center", gap: 7, marginBottom: 5 }}>
                <span style={{ width: 7, height: 7, borderRadius: 999, background: GOLD, boxShadow: `0 0 6px ${GOLD}` }} />
                <span style={{ fontSize: 12, fontWeight: 600, color: GOLD }}>{tt.from}</span>
              </div>
              <div style={{ fontSize: 13, lineHeight: 1.6, color: DIM }}>{tt.text}</div>
            </div>
          ))}
        </div>
      )}
      {ready && (
        <div style={{ position: "fixed", right: 18, bottom: 18, zIndex: 100001, fontFamily: SANS }}>
          {open && (
            <div style={{ position: "absolute", right: 0, bottom: 50, width: "min(360px,88vw)",
              background: P.bg, border: P.bd, borderRadius: 14,
              boxShadow: P.shadow, overflow: "hidden", animation: "qkToastIn .25s cubic-bezier(.16,1,.3,1)" }}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between",
                padding: "12px 15px 10px", borderBottom: P.line }}>
                <div style={{ fontSize: 13, fontWeight: 700, color: GOLD }}>{t("通知中心")}</div>
                <div onClick={() => setOpen(false)} style={{ cursor: "pointer", color: DIM, fontSize: 15, lineHeight: 1, padding: "2px 4px" }}>×</div>
              </div>
              <div style={{ maxHeight: "min(440px,56vh)", overflowY: "auto", padding: "6px 0" }}>
                {items.length === 0 && (
                  <div style={{ padding: "26px 16px", textAlign: "center", color: DIM, fontSize: 12.5, lineHeight: 1.7 }}>
                    {t("暂无通知")}<br />{t("有新提醒会先弹出，之后都能在这里找回")}
                  </div>
                )}
                {items.map((it) => (
                  <div key={it.id} style={{ padding: "10px 15px", borderBottom: P.line2 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 7, marginBottom: 4 }}>
                      <span style={{ width: 6, height: 6, borderRadius: 999, background: GOLD, opacity: .85 }} />
                      <span style={{ fontSize: 12, fontWeight: 600, color: GOLD }}>{it.from || t("AI 团队")}</span>
                      <span style={{ marginLeft: "auto", fontSize: 11, color: DIM, opacity: .75, fontVariantNumeric: "tabular-nums" }}>{fmtTime(it.ts)}</span>
                    </div>
                    <div style={{ fontSize: 12.5, lineHeight: 1.65, color: WARM, whiteSpace: "pre-wrap", wordBreak: "break-word" }}>{it.text}</div>
                  </div>
                ))}
              </div>
            </div>
          )}
          <div onClick={toggle} title={t("通知中心")}
            style={{ width: 40, height: 40, borderRadius: 999, cursor: "pointer", position: "relative",
              display: "flex", alignItems: "center", justifyContent: "center",
              background: open ? P.bg2 : P.bg,
              border: P.bd, boxShadow: P.shadow,
              transition: "background .15s" }}>
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke={GOLD} strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
              <path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9" />
              <path d="M13.7 21a2 2 0 0 1-3.4 0" />
            </svg>
            {unread > 0 && (
              <span style={{ position: "absolute", top: -4, right: -4, minWidth: 17, height: 17, padding: "0 4px",
                borderRadius: 999, background: "#c0392b", color: "#fff", fontSize: 10.5, fontWeight: 700,
                display: "flex", alignItems: "center", justifyContent: "center", boxSizing: "border-box",
                border: "1px solid rgba(0,0,0,.35)", fontVariantNumeric: "tabular-nums" }}>
                {unread > 99 ? "99+" : unread}
              </span>
            )}
          </div>
        </div>
      )}
    </>
  );
}
