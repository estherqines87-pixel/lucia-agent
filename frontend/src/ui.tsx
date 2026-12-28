// ============================================================
// UI 原语（从 legacy 忠实移植 + 5 Agent 适配）：
// CountUp / Glass / Avatar / LogoMark / Wave / Label / StatusPill / Mono / Ring / Pill
// ============================================================
import { useEffect, useState } from "react";
import { t } from "./i18n";
import { A, A_S, P_S, GRAD, C, SERIF, MONO, GRN, RED, EASE } from "./theme";

// 全局 keyframes（注入一次）。字体由 main.tsx 的 @fontsource 自托管（CSP 干净）。
export const GLOBAL_CSS = `
*{box-sizing:border-box}
html{scroll-behavior:auto}
body{margin:0;background:#faf8f3;color:#2c2722;font-family:'Hanken Grotesk',sans-serif;-webkit-font-smoothing:antialiased}
@keyframes blurIn{from{opacity:0;filter:blur(12px);transform:translateY(22px)}to{opacity:1;filter:blur(0);transform:translateY(0)}}
@keyframes breathe{0%,100%{opacity:.4;transform:scale(.8)}50%{opacity:1;transform:scale(1.1)}}
@keyframes ring{0%{transform:scale(.6);opacity:.5}100%{transform:scale(2.5);opacity:0}}
@keyframes feed{from{opacity:0;filter:blur(6px);transform:translateY(10px)}to{opacity:1;filter:blur(0);transform:translateY(0)}}
@keyframes fade{from{opacity:0}to{opacity:1}}
@keyframes countIn{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:translateY(0)}}
@keyframes sheen{0%{transform:translateX(-130%) skewX(-18deg)}100%{transform:translateX(260%) skewX(-18deg)}}
@keyframes landIn{from{opacity:0;filter:blur(14px);transform:translateY(34px) scale(.95)}to{opacity:1;filter:blur(0);transform:translateY(0) scale(1)}}
@keyframes spin{from{transform:rotate(0)}to{transform:rotate(360deg)}}
@keyframes floaty{0%,100%{transform:translateY(0)}50%{transform:translateY(-5px)}}
@keyframes pulse{0%,100%{transform:scale(1);opacity:.45}50%{transform:scale(1.35);opacity:.12}}
@keyframes twinkle{0%,100%{opacity:.15}50%{opacity:.7}}
@keyframes shimmer{0%{background-position:0% 50%}50%{background-position:100% 50%}100%{background-position:0% 50%}}
@keyframes nodePop{0%{opacity:0;transform:scale(.3)}60%{transform:scale(1.18)}100%{opacity:1;transform:scale(1)}}
@keyframes lineGrow{from{transform:scaleX(0);opacity:0}to{transform:scaleX(1);opacity:1}}
@keyframes coreInflate{0%{opacity:0;transform:scale(.5) rotate(-40deg)}100%{opacity:1;transform:scale(1) rotate(0)}}
@keyframes barFill{from{width:0%}to{width:100%}}
@keyframes flash{0%{opacity:0}40%{opacity:.35}100%{opacity:0}}
@keyframes lineUp{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:translateY(0)}}
@keyframes revealOut{from{opacity:1;transform:scale(1);filter:blur(0)}to{opacity:0;transform:scale(1.12);filter:blur(8px)}}
@keyframes bounce{0%,100%{transform:translateY(0);opacity:.5}50%{transform:translateY(8px);opacity:1}}
@keyframes coreInflate{0%{opacity:0;transform:scale(.5) rotate(-40deg)}100%{opacity:1;transform:scale(1) rotate(0)}}
@keyframes portalFlash{0%,52%{opacity:0}100%{opacity:1}}
@keyframes capTop{0%{transform:translateY(0)}55%,100%{transform:translateY(-120px)}}
@keyframes capBot{0%{transform:translateY(0)}55%,100%{transform:translateY(120px)}}
@keyframes capGlow{0%,40%{opacity:0;transform:scale(.3)}70%{opacity:1;transform:scale(1.4)}100%{opacity:.6;transform:scale(2.2)}}
@keyframes capZoom{0%{transform:scale(1)}100%{transform:scale(2.6)}}
html.lenis,html.lenis body{height:auto}
.lenis.lenis-smooth{scroll-behavior:auto!important}
.lenis.lenis-smooth [data-lenis-prevent]{overscroll-behavior:contain}
.lenis.lenis-stopped{overflow:hidden}
::-webkit-scrollbar{width:5px}::-webkit-scrollbar-thumb{background:rgba(194,97,63,.3);border-radius:3px}::-webkit-scrollbar-track{background:transparent}
`;

export function CountUp({ value, prefix = "", suffix = "", dur = 1300, decimals = 0, run = true }: any) {
  const [n, setN] = useState(run ? 0 : value);
  useEffect(() => {
    if (!run) { setN(value); return; }
    let raf: number; const start = performance.now();
    const tick = (now: number) => {
      const p = Math.min((now - start) / dur, 1);
      const e = 1 - Math.pow(1 - p, 3);
      setN(value * e);
      if (p < 1) raf = requestAnimationFrame(tick); else setN(value);
    };
    raf = requestAnimationFrame(tick); return () => cancelAnimationFrame(raf);
  }, [value, run]);
  return <>{prefix}{decimals ? n.toFixed(decimals) : Math.round(n).toLocaleString()}{suffix}</>;
}

export function Wave({ w = 46, color = A }: any) {
  return (
    <svg width={w} height="8" viewBox="0 0 46 8" style={{ display: "block" }}>
      <path d="M1 4 Q7 0 12.5 4 T24 4 T35.5 4 T46 4" stroke={color} strokeWidth="2" fill="none" strokeLinecap="round" />
    </svg>
  );
}

export function Glass({ children, pad = 16, h, ref2, grad, style }: any) {
  return (
    <div style={{ position: "relative", borderRadius: 22, padding: 1, background: grad || C.edge, boxShadow: "0 12px 44px rgba(130,95,70,.12)", ...style }}>
      <div ref={ref2} style={{
        position: "relative", borderRadius: 21, padding: pad, height: h,
        overflowY: h ? "auto" : "visible", overflowX: "hidden",
        background: C.glass, backdropFilter: "blur(30px) saturate(180%)",
        boxShadow: "inset 0 1px 0 rgba(255,255,255,.95), inset 0 -16px 32px rgba(255,255,255,.18)",
      }}>
        <div style={{ position: "absolute", top: 0, left: 0, right: 0, height: "44%", borderRadius: "21px 21px 0 0", background: "linear-gradient(180deg, rgba(255,255,255,.55), transparent)", pointerEvents: "none" }} />
        <div style={{ position: "relative", zIndex: 1, height: "100%" }}>{children}</div>
      </div>
    </div>
  );
}

export function Avatar({ type, size = 56, dim }: any) {
  const fid = `g-${type}`;
  return (
    <div style={{ position: "relative", width: size, height: size, filter: dim ? "grayscale(1) opacity(.6)" : "none", transition: "filter .4s ease" }}>
      <div style={{ position: "absolute", inset: -4, borderRadius: "50%", background: `conic-gradient(from 0deg, transparent 0deg, ${A_S}.6) 70deg, transparent 150deg)`, animation: "spin 7s linear infinite", WebkitMask: "radial-gradient(transparent 64%, #000 66%)", mask: "radial-gradient(transparent 64%, #000 66%)" }} />
      <div style={{ position: "relative", width: size, height: size, borderRadius: "50%", padding: 1.5, background: GRAD, boxShadow: `0 4px 16px ${P_S}.25)` }}>
        <div style={{ position: "relative", width: "100%", height: "100%", borderRadius: "50%", background: "rgba(255,255,255,.62)", backdropFilter: "blur(10px)", display: "flex", alignItems: "center", justifyContent: "center", boxShadow: "inset 0 1px 0 rgba(255,255,255,.95)", overflow: "hidden" }}>
          <div style={{ position: "absolute", top: 0, left: 0, right: 0, height: "50%", background: "linear-gradient(180deg, rgba(255,255,255,.6), transparent)" }} />
          <svg width={size * .6} height={size * .6} viewBox="0 0 64 64" style={{ position: "relative" }}>
            <defs><filter id={fid} x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation=".4" result="b" /><feMerge><feMergeNode in="b" /><feMergeNode in="SourceGraphic" /></feMerge></filter></defs>
            <g stroke={A} strokeWidth="2.6" fill="none" strokeLinecap="round" strokeLinejoin="round" filter={`url(#${fid})`}>
              <circle cx="32" cy="25" r="8" />
              <path d="M16 50 Q16 37 32 37 Q48 37 48 50" />
              {type === "cockpit" && <><circle cx="28" cy="25" r="2.4" /><circle cx="36" cy="25" r="2.4" /><path d="M30.4 25 h3.2" /></>}
              {type === "orch" && <><path d="M22 22 a10 10 0 0 1 20 0" /><rect x="20" y="23" width="3.4" height="6" rx="1.4" /><rect x="40.6" y="23" width="3.4" height="6" rx="1.4" /></>}
              {type === "client" && <><path d="M24 19 q-3 9 0 14" /><path d="M40 19 q3 9 0 14" /></>}
              {type === "sales" && <path d="M27 45 l5 6 l5 -6" />}
              {/* 小安·对外客服：耳麦 headset */}
              {type === "concierge" && <><path d="M21 27 v-2 a11 11 0 0 1 22 0 v2" /><rect x="18.5" y="26.5" width="4" height="7" rx="2" /><rect x="41.5" y="26.5" width="4" height="7" rx="2" /><path d="M43.5 33 v3 a4 4 0 0 1 -4 4 h-5" /></>}
            </g>
          </svg>
        </div>
      </div>
    </div>
  );
}

// 中枢 + 5 节点旋转 logo
export function LogoMark({ size = 38, fast }: any) {
  const nodes = [
    { cx: 20, cy: 5, o: 1 }, { cx: 34.3, cy: 14.4, o: .85 }, { cx: 28.8, cy: 32, o: .7 },
    { cx: 11.2, cy: 32, o: .7 }, { cx: 5.7, cy: 14.4, o: .85 },
  ];
  return (
    <svg width={size} height={size} viewBox="0 0 40 40">
      <defs><linearGradient id="lg" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stopColor="#d97757" /><stop offset="60%" stopColor="#c2613f" /><stop offset="100%" stopColor="#b0573a" /></linearGradient></defs>
      <g style={{ transformOrigin: "20px 20px", animation: `spin ${fast ? 4 : 16}s linear infinite` }}>
        {nodes.map((n, i) => <circle key={i} cx={n.cx} cy={n.cy} r="2.5" fill="url(#lg)" opacity={n.o} />)}
        <circle cx="20" cy="20" r="6" fill="none" stroke="url(#lg)" strokeWidth="1" opacity=".4" />
      </g>
      <circle cx="20" cy="20" r="4.6" fill="url(#lg)" />
      <circle cx="20" cy="20" r="7" fill="url(#lg)" style={{ filter: "blur(4px)", opacity: .45 }} />
    </svg>
  );
}

export function Label({ n, t: title, sub, live, lock }: any) {
  // prop 原名 t 遮蔽 i18n 的 t()——lock 分支对字符串调函数必抛 TypeError（潜伏雷·谁复用谁崩）
  return (
    <div style={{ display: "flex", alignItems: "baseline", gap: 12, marginBottom: 16, flexWrap: "wrap" }}>
      <span style={{ fontFamily: MONO, fontSize: 12, color: A }}>{n}</span>
      <span style={{ fontSize: 22, fontWeight: 600, letterSpacing: .3, fontFamily: SERIF }}>{title}</span>
      {lock && <span style={{ fontSize: 10, color: C.dim, fontFamily: MONO, background: "rgba(255,255,255,.5)", border: `1px solid ${C.line}`, padding: "2px 8px", borderRadius: 6 }}>{t("由 AI 团队维护")}</span>}
      <span style={{ fontSize: 12, color: C.dim }}>{sub}</span>
      {live && <span style={{ display: "inline-flex", alignItems: "center", gap: 5, fontSize: 10, color: A, fontFamily: MONO }}>
        <span style={{ width: 5, height: 5, borderRadius: "50%", background: A, animation: "breathe 1.8s ease-in-out infinite", boxShadow: `0 0 7px ${A}` }} />LIVE</span>}
    </div>
  );
}

export function StatusPill({ offline, started = true }: any) {
  const n = !started ? 0 : offline ? 4 : 5;
  const color = !started ? C.faint : offline ? RED : GRN;
  const text = !started ? "待启动 · 点开 CLI 上线" : offline ? "1 节点重连中" : "6 位同事在线";
  return (
    <div style={{ display: "inline-flex", alignItems: "center", gap: 8, fontSize: 12.5, color: C.text, background: "rgba(255,255,255,.5)", padding: "7px 14px", borderRadius: 20, border: `1px solid ${C.border}`, boxShadow: "inset 0 1px 0 rgba(255,255,255,.8)" }}>
      <span style={{ width: 6, height: 6, borderRadius: "50%", background: color, boxShadow: started ? `0 0 7px ${color}` : "none", animation: !started ? "none" : `breathe ${offline ? 1 : 2.6}s ease-in-out infinite` }} />
      <span style={{ fontFamily: MONO }}>{n}/5</span> {text}
    </div>
  );
}

export function Mono({ label, value }: any) {
  return (
    <div style={{ textAlign: "right" }}>
      <div style={{ fontSize: 10, color: C.faint, fontFamily: MONO, textTransform: "uppercase", letterSpacing: .5 }}>{label}</div>
      <div style={{ fontSize: 13, color: C.text, fontFamily: MONO, marginTop: 2 }}>{value}</div>
    </div>
  );
}

export function Ring({ pct }: any) {
  const r = 30, circ = 2 * Math.PI * r;
  const [off, setOff] = useState(circ);
  useEffect(() => { const t = setTimeout(() => setOff(circ * (1 - pct / 100)), 250); return () => clearTimeout(t); }, [pct, circ]);
  return (
    <div style={{ position: "relative", width: 76, height: 76 }}>
      <svg width="76" height="76" style={{ transform: "rotate(-90deg)" }}>
        <defs><linearGradient id="rg" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stopColor="#d97757" /><stop offset="100%" stopColor="#b0573a" /></linearGradient></defs>
        <circle cx="38" cy="38" r={r} fill="none" stroke="rgba(120,90,70,.14)" strokeWidth="4" />
        <circle cx="38" cy="38" r={r} fill="none" stroke="url(#rg)" strokeWidth="4" strokeLinecap="round" strokeDasharray={circ} strokeDashoffset={off} style={{ transition: `stroke-dashoffset 1.5s ${EASE}`, filter: `drop-shadow(0 0 5px ${P_S}.5))` }} />
      </svg>
      <div style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center", fontSize: 19, fontWeight: 600, fontFamily: SERIF }}><CountUp value={pct} suffix="%" /></div>
    </div>
  );
}

// 陶土胶囊主按钮（True Staging 的 coral pill）
export function Pill({ children, onClick, onMouseEnter, ghost, style }: any) {
  const [hov, setHov] = useState(false);
  return (
    <div
      onClick={onClick}
      onMouseEnter={(e) => { setHov(true); onMouseEnter && onMouseEnter(e); }}
      onMouseLeave={() => setHov(false)}
      style={{
        position: "relative", overflow: "hidden", display: "inline-flex", alignItems: "center", justifyContent: "center", gap: 10,
        padding: ghost ? "12px 26px" : "13px 30px", borderRadius: 999, cursor: "pointer", userSelect: "none",
        fontSize: 14.5, fontWeight: 600, letterSpacing: .3,
        background: ghost ? "rgba(255,255,255,.5)" : GRAD,
        color: ghost ? C.text : "#fff",
        border: ghost ? `1px solid ${A_S}.3)` : "none",
        boxShadow: ghost ? "none" : `0 12px 32px ${P_S}.32)`,
        transform: hov ? "translateY(-2px)" : "none", transition: `transform .3s ${EASE}, box-shadow .3s`,
        ...style,
      }}
    >
      {!ghost && hov && <span style={{ position: "absolute", top: 0, left: 0, width: "40%", height: "100%", background: "linear-gradient(100deg, transparent, rgba(255,255,255,.45), transparent)", animation: "sheen .8s ease" }} />}
      <span style={{ position: "relative", display: "inline-flex", alignItems: "center", gap: 10 }}>{children}</span>
    </div>
  );
}
