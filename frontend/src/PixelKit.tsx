// 像素组件与营收点阵、客户星图、第一轮像素条同一种格子：4px 方块 + 2px 缝（占比方格放大一倍：8px + 4px）。
// - PxMeter：两行方块量表，按占比**整格**点亮（不切半格），从左到右依次亮起；
// - PxWaffle：10×10 占比方格（Claude 上下文用量那种格子图：一格 = 1%），右侧图例，指到哪一项只亮它；
// - PxRing：小进度环 → 一圈 12 个方块；
// - PxSpin：加载转圈 → 3×3 像素绕圈（与对话中枢思考胶囊的 3×3 点阵同一种语言）；
// - creditFuel：积分「还能用多久」——只用真实余额与近 30 天真实用量算，算不出就不显示（不造数）。
// - twinkle：氛围闪烁——已点亮的格子里约五分之一各自按 3.4~6.6 秒慢慢暗下去再亮回来，时间与节奏每格都错开（像夜里的星点）；
//   不快闪、不变色、不发光。量表最末一格像光标一样轻轻呼吸（余额「还在走」）。
// 全部只给 2.0 浅色外壳用；系统设了「减少动态效果」= 直接静止显示终值、不闪。
import { useEffect, useLayoutEffect, useRef, useState } from "react";

const S = 4, P = 6;   // 方块边长 / 方块间距（格子语法）
export const PX_TONES = ["#5b21b6", "#7c3aed", "#a78bfa", "#c4b5fd", "#e0d7fb"];   // 分类色：同一紫色由深到浅（不引入第二种颜色）

// 是否在 2.0 浅色外壳里（.qk-calm）：老版面板与 2.0 共用同一段代码时（成本与用量），像素格只在浅色外壳出现，老版/深色原样
export function useCalm<T extends Element>(): [React.RefObject<T | null>, boolean] {
  const ref = useRef<T>(null);
  const [c, setC] = useState(false);
  useLayoutEffect(() => { const v = !!ref.current?.closest(".qk-calm"); if (v !== c) setC(v); });
  return [ref, c];
}

// 宽度 + 是否滚到眼前（一次性）
function usePx<T extends Element>(): [React.RefObject<T | null>, number, boolean] {
  const ref = useRef<T>(null);
  const [w, setW] = useState(0);
  const [v, setV] = useState(false);
  useEffect(() => {
    const el = ref.current; if (!el) return;
    setW(el.getBoundingClientRect().width);
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(([e]) => setW(e.contentRect.width)) : null;
    ro?.observe(el);
    let io: IntersectionObserver | null = null;
    if (typeof IntersectionObserver === "undefined") setV(true);
    else { io = new IntersectionObserver(([e]) => { if (e?.isIntersecting) { setV(true); io?.disconnect(); } }, { threshold: .2 }); io.observe(el); }
    return () => { ro?.disconnect(); io?.disconnect(); };
  }, []);
  return [ref, w, v];
}

// 浅→深渐变取色（点亮的格子从左到右由浅到深，最末一格最深）
function ramp(a: string, b: string, f: number) {
  const p = (h: string) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
  const [x, y] = [p(a), p(b)];
  return `rgb(${x.map((c, i) => Math.round(c + (y[i] - c) * f)).join(",")})`;
}
// 氛围闪烁：按格子序号确定性取「伪随机」（重渲染不跳变）；约 24% 的亮格参与，周期/起点各不相同
function hr(i: number, salt: number) { const x = Math.sin(i * 12.9898 + salt * 78.233) * 43758.5453; return x - Math.floor(x); }
export function twinkle(i: number, share = .24): { cls: string; vars: Record<string, number | string> } {
  if (hr(i, 1) >= share) return { cls: "", vars: {} };
  return { cls: " tw", vars: { ["--twd" as any]: `${(3.4 + hr(i, 2) * 3.2).toFixed(2)}s`, ["--twl" as any]: Math.round(hr(i, 3) * 6000) } };
}
const RAMP: Record<string, [string, string]> = { acc: ["#c4b5fd", "#6d28d9"], warn: ["#fcd34d", "#d97706"] };

export function PxMeter({ frac, tone = "acc", rows = 2, title }: { frac: number; tone?: "acc" | "warn"; rows?: number; title?: string }) {
  const [ref, w, v] = usePx<HTMLDivElement>();
  const cols = Math.max(1, Math.floor((w + (P - S)) / P));
  const f = Math.max(0, Math.min(1, frac || 0));
  const on = f > 0 ? Math.max(1, Math.round(f * cols)) : 0;
  const [a, b] = RAMP[tone] || RAMP.acc;
  const W = cols * P - (P - S), H = rows * P - (P - S);
  const cells = [];
  if (w) for (let c = 0; c < cols; c++) for (let r = 0; r < rows; r++) {
    const lit = c < on, edge = lit && c === on - 1 && f < 1, tw = lit && !edge ? twinkle(c * rows + r) : { cls: "", vars: {} };
    cells.push(<rect key={`${c}-${r}`} x={c * P} y={r * P} width={S} height={S} className={lit ? (v ? `on${edge ? " edge" : tw.cls}` : "wait") : "off"}
      style={lit ? { ["--d" as any]: c * 16 + r * 40, ...tw.vars } : undefined} fill={lit ? ramp(a, b, on > 1 ? c / (on - 1) : 1) : undefined} />);
  }
  return (
    <div ref={ref} className="qk-pxm" title={title} role="img" aria-label={title || `${Math.round(f * 100)}%`}>
      {!!w && <svg className="qk-pxs" width={W} height={H} viewBox={`0 0 ${W} ${H}`} aria-hidden="true">{cells}</svg>}
    </div>
  );
}

// 10×10 占比方格：一格 = 1%（最大余数法分格，合计恰好 100 格）；值合计不足 total 的部分留空格
export type WafflePart = { label: string; v: number; sub?: string; right?: string };
export function PxWaffle({ parts, total, foot }: { parts: WafflePart[]; total?: number; foot?: string }) {
  const [ref, , v] = usePx<HTMLDivElement>();
  const [hot, setHot] = useState(-1);
  const N = 10, C = 8, G = 4, PP = C + G;
  const sum = parts.reduce((s, p) => s + Math.max(0, p.v), 0);
  const den = Math.max(total || 0, sum) || 1;
  const raw = parts.map((p) => (Math.max(0, p.v) / den) * N * N);
  const got = raw.map(Math.floor);
  const want = Math.min(N * N, Math.round((sum / den) * N * N));
  raw.map((x, i) => [x - Math.floor(x), i]).sort((m, n) => n[0] - m[0])
    .slice(0, Math.max(0, want - got.reduce((s, x) => s + x, 0))).forEach(([, i]) => { got[i] += 1; });
  const owner: number[] = [];
  got.forEach((n, i) => { for (let k = 0; k < n; k++) owner.push(i); });
  const cells = [];
  for (let k = 0; k < N * N; k++) {
    const o = k < owner.length ? owner[k] : -1, x = k % N, y = Math.floor(k / N), tw = twinkle(k, .2);
    cells.push(<rect key={k} x={x * PP} y={y * PP} width={C} height={C} rx={1}
      className={o < 0 ? "off" : `${v ? `on${tw.cls}` : "wait"}${hot >= 0 && o !== hot ? " dim" : ""}`}
      style={o < 0 ? undefined : { ["--d" as any]: (x + y) * 22, ...tw.vars }} fill={o < 0 ? undefined : PX_TONES[Math.min(o, PX_TONES.length - 1)]} />);
  }
  const W = N * PP - G;
  return (
    <div ref={ref} className="qk-pxw">
      <svg className="qk-pxs" width={W} height={W} viewBox={`0 0 ${W} ${W}`} role="img"
        aria-label={parts.map((p, i) => `${p.label} ${got[i]}%`).join(" · ")}>{cells}</svg>
      <div className="qk-pxw-lg" onMouseLeave={() => setHot(-1)}>
        {parts.map((p, i) => (
          <div key={p.label + i} className={`qk-pxw-it${hot >= 0 && hot !== i ? " dim" : ""}`} onMouseEnter={() => setHot(i)}>
            <i style={{ background: PX_TONES[Math.min(i, PX_TONES.length - 1)] }} />
            <span className="nm">{p.label}{p.sub ? <em>{p.sub}</em> : null}</span>
            {p.right ? <span className="rt">{p.right}</span> : null}
            <b>{got[i]}%</b>
          </div>
        ))}
        {foot ? <div className="qk-pxw-ft">{foot}</div> : null}
      </div>
    </div>
  );
}

// 小进度环：一圈 12 个方块，按进度点亮（完成 = 绿）
export function PxRing({ frac, done, size = 30, children }: { frac: number; done?: boolean; size?: number; children?: React.ReactNode }) {
  const N = 12, c = size / 2, r = size / 2 - 4, on = Math.round(Math.max(0, Math.min(1, frac || 0)) * N);
  return (
    <span className="qk-pxr" style={{ width: size, height: size }}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-hidden="true">
        {Array.from({ length: N }, (_, i) => {
          const a = (i / N) * Math.PI * 2 - Math.PI / 2, x = c + r * Math.cos(a), y = c + r * Math.sin(a);
          return <rect key={i} x={x - 1.75} y={y - 1.75} width={3.5} height={3.5} rx={.5} transform={`rotate(${(i / N) * 360} ${x} ${y})`}
            className={i < on ? "on" : "off"} style={i < on ? { fill: done ? "#16a34a" : ramp("#a78bfa", "#6d28d9", on > 1 ? i / (on - 1) : 1) } : undefined} />;
        })}
      </svg>
      {children}
    </span>
  );
}

// 加载：3×3 像素绕圈（颜色跟随文字色——放在紫色主按钮里就是白色）
export function PxSpin() {
  return <span className="qk-pxspin" aria-hidden="true" />;
}

// 积分还能用多久：余额 ÷ 近 30 天日均用量（按有记录的天数求日均，与成本页「下月预估」同口径）
export function creditFuel(balance: number, used: number, daysCounted: number) {
  if (!Number.isFinite(balance) || balance < 0 || !(used > 0) || !(daysCounted > 0)) return null;
  const daily = used / daysCounted;
  const days = Math.floor(balance / daily);
  return { frac: balance / (balance + used), days, low: days < 7 };
}
