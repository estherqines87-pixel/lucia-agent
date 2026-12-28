// 后台 3.0 质感 + 加载动效（方向·只换外观+加动效·零功能逻辑改动）组件全部模块级定义=身份稳定（原子组件换身份→整树重挂→
// 入场动画反复重播）。
import { useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import "./fx.css";

const reduced = (): boolean => {
  try { return window.matchMedia("(prefers-reduced-motion: reduce)").matches; } catch { return false; }
};

// ───────────────────────── 请求计数（window.fetch 包装·安装一次） ─────────────────────────
// 只计 /api/ 路径；流式对话/深研流与高频探测不进进度线（但仍计入 anyInflight 供按钮转圈判断）。
const NO_BAR = /ask[-_]multi|ask_stream|research-stream|approvals\/version|agents-status|client-error|ui-error/;
let _barN = 0;
let _anyN = 0;
const _subs = new Set<() => void>();
const _emit = () => { _subs.forEach((f) => { try { f(); } catch { /* ignore */ } }); };
let _installed = false;
export function installFetchProgress(): void {
  if (_installed || typeof window === "undefined" || typeof window.fetch !== "function") return;
  _installed = true;
  const orig = window.fetch.bind(window);
  window.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
    let url = "";
    try { url = typeof input === "string" ? input : input instanceof URL ? input.href : (input as Request).url; } catch { /* ignore */ }
    if (!url.includes("/api/")) return orig(input, init);
    const bar = !NO_BAR.test(url);
    _anyN += 1; if (bar) _barN += 1; _emit();
    let p: Promise<Response>;
    try { p = orig(input, init); } catch (e) { _anyN -= 1; if (bar) _barN -= 1; _emit(); throw e; }
    const done = () => { _anyN = Math.max(0, _anyN - 1); if (bar) _barN = Math.max(0, _barN - 1); _emit(); };
    p.then(done, done);   // 不用 finally：避免派生 promise 在请求失败时冒未处理拒绝
    return p;
  }) as typeof window.fetch;
}
const subscribe = (f: () => void) => { _subs.add(f); return () => { _subs.delete(f); }; };

// 顶部 2.5px 紫色进度线（带高光头）：在途 >150ms 才出现（快请求/轮询不闪），trickle 到 ~85%，全部完成冲 100% 后淡出
export function FxProgress() {
  const ref = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    let showT = 0, trickle = 0, hideT = 0, pct = 0, on = false;
    const set = (p: number, op: number) => {
      const el = ref.current; if (!el) return;
      el.style.transform = `translateX(${p - 100}%)`; el.style.opacity = String(op);
    };
    const start = () => {
      on = true; pct = 8; window.clearTimeout(hideT); set(pct, 1);
      window.clearInterval(trickle);
      trickle = window.setInterval(() => { pct = Math.min(85, pct + (85 - pct) * 0.12); set(pct, 1); }, 300);
    };
    const finish = () => {
      window.clearInterval(trickle); on = false; set(100, 1);
      hideT = window.setTimeout(() => {
        set(100, 0);
        hideT = window.setTimeout(() => { const el = ref.current; if (el) { el.style.transition = "none"; set(0, 0); void el.offsetWidth; el.style.transition = ""; } }, 420);
      }, 260);
    };
    const onChange = () => {
      if (_barN > 0) {
        if (!on && !showT) showT = window.setTimeout(() => { showT = 0; if (_barN > 0) start(); }, 150);
      } else {
        if (showT) { window.clearTimeout(showT); showT = 0; }
        if (on) finish();
      }
    };
    const off = subscribe(onChange);
    onChange();   // 挂载前已在途的首屏请求也要接上
    return () => { off(); window.clearTimeout(showT); window.clearInterval(trickle); window.clearTimeout(hideT); };
  }, []);
  return <div ref={ref} className="fx-progress" aria-hidden="true" />;
}

// ───────────────────────── 环境质感层 ─────────────────────────
export function FxAmbient() {
  return (
    <div className="fx-ambient" aria-hidden="true">
      <div className="fx-orb a" /><div className="fx-orb b" /><div className="fx-orb c" /><div className="fx-grain" />
    </div>
  );
}

// ───────────────────────── 骨架屏 ─────────────────────────
export function Skel({ w = "100%", h = 12, r = 8, style }: { w?: number | string; h?: number | string; r?: number; style?: CSSProperties }) {
  return <div className="fx-sk" style={{ width: w, height: h, borderRadius: r, flex: "0 0 auto", ...style }} />;
}
// 经营概览：问候条（工具胶囊行）+ 4 KPI + 审批卡 + 两列卡
export function SkelOverview({ card, tint }: { card: CSSProperties; tint: CSSProperties }) {
  return (
    <div className="fx-skwrap" style={{ display: "flex", flexDirection: "column", gap: 16 }} aria-busy="true">
      <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
        {[72, 72, 72, 72, 72, 72].map((w, i) => <Skel key={i} w={w} h={14} r={6} />)}
      </div>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(215px, 1fr))", gap: 14 }}>
        {[0, 1, 2, 3].map((i) => (
          <div key={i} style={{ ...tint, borderRadius: 14, padding: "16px 18px", display: "flex", flexDirection: "column", gap: 10 }}>
            <Skel w="42%" h={11} />
            <div style={{ display: "flex", alignItems: "flex-end", justifyContent: "space-between", gap: 8 }}>
              <div style={{ display: "flex", flexDirection: "column", gap: 8, flex: 1 }}><Skel w="58%" h={22} /><Skel w="70%" h={10} /></div>
              <Skel w={74} h={26} r={6} />
            </div>
          </div>
        ))}
      </div>
      <div style={{ ...card, borderRadius: 14, padding: "18px 20px", display: "flex", flexDirection: "column", gap: 14 }}>
        <Skel w={110} h={14} />
        {[0, 1].map((i) => <div key={i} style={{ display: "flex", gap: 12, alignItems: "center" }}><Skel w={30} h={11} /><Skel w="55%" h={11} /><div style={{ flex: 1 }} /><Skel w={56} h={28} r={999} /><Skel w={56} h={28} r={999} /></div>)}
      </div>
      <div style={{ display: "grid", gridTemplateColumns: "1.2fr 1fr", gap: 14 }}>
        <div style={{ ...tint, borderRadius: 14, padding: "18px 20px", display: "flex", flexDirection: "column", gap: 12 }}>
          <Skel w={120} h={14} />
          <div style={{ display: "flex", alignItems: "flex-end", gap: 10, height: 110 }}>
            {[50, 70, 58, 86, 76, 96, 88].map((p, i) => <Skel key={i} w="100%" h={`${p}%`} r={7} style={{ flex: 1 }} />)}
          </div>
        </div>
        <div style={{ ...tint, borderRadius: 14, padding: "18px 20px", display: "flex", flexDirection: "column", gap: 14 }}>
          <Skel w={90} h={14} />
          {[0, 1, 2, 3].map((i) => <div key={i} style={{ display: "flex", gap: 10 }}><Skel w={22} h={12} /><Skel w="50%" h={12} /><div style={{ flex: 1 }} /><Skel w={54} h={12} /></div>)}
        </div>
      </div>
    </div>
  );
}
// 通用列表页：标题 + 5 行
export function SkelList({ card }: { card: CSSProperties }) {
  return (
    <div className="fx-skwrap" aria-busy="true"
      style={{ ...card, borderRadius: 14, padding: "18px 20px", display: "flex", flexDirection: "column", gap: 0 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
        <Skel w={130} h={15} /><Skel w={78} h={30} r={999} />
      </div>
      {[0, 1, 2, 3, 4].map((i) => (
        <div key={i} style={{ display: "flex", alignItems: "center", gap: 14, padding: "13px 6px", borderTop: i ? "1px solid rgba(28,28,34,.06)" : "none" }}>
          <Skel w={14} h={14} r={4} /><Skel w={`${46 - i * 4}%`} h={12} /><div style={{ flex: 1 }} /><Skel w={70} h={11} /><Skel w={44} h={11} />
        </div>
      ))}
    </div>
  );
}

// ───────────────────────── 数字 count-up（保留原格式/千分位/货币符号/单位） ─────────────────────────
const NUM_RE = /\d[\d,]*(?:\.\d+)?/;
export function CountUp({ text, ms = 1100 }: { text: string; ms?: number }) {
  const [shown, setShown] = useState(text);
  const prevRef = useRef<number | null>(null);
  useLayoutEffect(() => {   // layout 期起跳：首帧就是起始值，不闪一下终值
    const m = String(text).match(NUM_RE);
    if (!m || m.index == null || reduced()) { setShown(text); prevRef.current = m ? parseFloat(m[0].replace(/,/g, "")) : null; return; }
    const target = parseFloat(m[0].replace(/,/g, ""));
    const dec = (m[0].split(".")[1] || "").length;
    const group = m[0].includes(",");
    const pre = text.slice(0, m.index), suf = text.slice(m.index + m[0].length);
    const from = prevRef.current ?? 0;
    prevRef.current = target;
    if (from === target) { setShown(text); return; }
    const fmt = (v: number) => pre + (group
      ? v.toLocaleString("en-US", { minimumFractionDigits: dec, maximumFractionDigits: dec })
      : v.toFixed(dec)) + suf;
    setShown(fmt(from));
    let raf = 0;
    const t0 = performance.now();
    const step = (now: number) => {
      const k = Math.min(1, (now - t0) / ms), e = 1 - Math.pow(1 - k, 3);
      if (k >= 1) { setShown(text); return; }
      setShown(fmt(from + (target - from) * e));
      raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [text, ms]);
  return <>{shown}</>;
}

// ───────────────────────── 迷你折线：从左画出 + 面积渐显 ─────────────────────────
export function FxSpark({ pts, color }: { pts: number[]; color: string }) {
  const gid = "fxsg" + useId().replace(/[^a-zA-Z0-9]/g, "");
  const mx = Math.max(...pts), mn = Math.min(...pts);
  const xy = pts.map((v, i) => `${(i / (pts.length - 1)) * 100},${28 - ((v - mn) / (mx - mn || 1)) * 24}`).join(" ");
  return (
    <svg viewBox="0 0 100 30" style={{ width: 74, height: 26, flex: "0 0 auto" }} preserveAspectRatio="none">
      <defs>
        <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={color} stopOpacity=".22" /><stop offset="100%" stopColor={color} stopOpacity="0" />
        </linearGradient>
      </defs>
      <polygon className="fx-spark-fill" points={`0,30 ${xy} 100,30`} fill={`url(#${gid})`} />
      <polyline className="fx-spark-line" pathLength={100} points={xy} fill="none" stroke={color} strokeWidth="2.4"
        strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

// ───────────────────────── 按钮三态（只包外观） ─────────────────────────
// 结果信号：调用方在既有成功/失败分支里打一个标（不改文案、不改调用）。按钮比对点击时刻的序号拿到本次结果；
// 没标（如确认框点了取消）=中性复原。
let _markSeq = 0;
let _mark: { seq: number; kind: "ok" | "fail" } = { seq: 0, kind: "ok" };
export function fxMark(kind: "ok" | "fail"): void { _markSeq += 1; _mark = { seq: _markSeq, kind }; }

export function FxBtn({ onClick, style, className, children }: {
  onClick?: (e: any) => any; style?: CSSProperties; className?: string; children?: ReactNode;
}) {
  const [st, setSt] = useState<"" | "wait" | "ok" | "bad">("");
  const [net, setNet] = useState(false);
  const alive = useRef(true);
  const timer = useRef(0);
  useEffect(() => () => { alive.current = false; window.clearTimeout(timer.current); }, []);
  useEffect(() => {   // 等待期间才订阅网络在途：确认框还开着（尚未发请求）时不转圈
    if (st !== "wait") { setNet(false); return; }
    const upd = () => setNet(_anyN > 0);
    upd();
    return subscribe(upd);
  }, [st]);
  const handle = (e: any) => {
    const seq0 = _markSeq;   // 点击前取号：演示分支会在 onClick 同步段里就打标
    const r = onClick?.(e);
    if (r && typeof r.then === "function") {
      window.clearTimeout(timer.current);
      setSt("wait");
      const settle = (rejected: boolean) => {
        if (!alive.current) return;
        const kind = rejected ? "fail" : (_mark.seq > seq0 ? _mark.kind : null);
        if (kind === "ok") { setSt("ok"); timer.current = window.setTimeout(() => { if (alive.current) setSt(""); }, 1200); }
        else if (kind === "fail") { setSt("bad"); timer.current = window.setTimeout(() => { if (alive.current) setSt(""); }, 900); }
        else setSt("");
      };
      r.then(() => settle(false), () => settle(true));
    }
    return r;
  };
  const showSpin = st === "wait" && net;
  const cover = showSpin || st === "ok";
  return (
    <button onClick={handle} style={style} aria-busy={showSpin || undefined}
      className={`fx-btn${st === "bad" ? " fx-btn-bad" : ""}${className ? ` ${className}` : ""}`}>
      <span className="fx-btn-lbl" style={{ opacity: cover ? 0 : 1 }}>{children}</span>
      {cover && (
        <span className="fx-btn-ov">
          {showSpin ? <span className="fx-spin" />
            : <svg className="fx-tick" viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7" /></svg>}
        </span>
      )}
    </button>
  );
}

// ───────────────────────── AI 在想 ─────────────────────────
export function FxThink({ label }: { label?: string }) {
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 10 }}>
      <span className="fx-think" aria-hidden="true"><i /><i /><i /></span>
      {label ? <span className="fx-shim">{label}</span> : null}
    </span>
  );
}

// ───────────────────────── 换页：旧页淡出（.15s·纯淡出）后再挂新页 ─────────────────────────
// 返回当前应显示的页 + 是否处于离场；调用方在离场期间渲染冻结的旧页元素（同 key·不重挂）。
export function usePageLeave(page: string, ms = 150): [string, boolean] {
  const [shown, setShown] = useState(page);
  useEffect(() => {
    if (page === shown) return;
    if (reduced()) { setShown(page); return; }
    const tm = window.setTimeout(() => setShown(page), ms);
    return () => window.clearTimeout(tm);
  }, [page, shown, ms]);
  return [shown, page !== shown];
}
