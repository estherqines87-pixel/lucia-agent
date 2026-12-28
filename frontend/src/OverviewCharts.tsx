// 经营概览第二排的数据动画：只给 2.0 浅色外壳用，深色主题原样不动。
// - 营收柱：柱子带回弹长出来、柱顶数字滚动到真实值；最新一根实心紫，其余浅紫；指到哪根，其余变淡；
// - 销售排行：名字下一条细占比条（按第一名为满格）依次弹出，金额滚动；
// 全是真实数据的呈现：值、标签都由调用方给，组件不造数；系统设了「减少动态效果」=直接静止显示终值。
import { useEffect, useRef, useState } from "react";
import { CountUp } from "./fx";
import { twinkle } from "./PixelKit";

// 滚到眼前才开始播（第二排在首屏下方：原来页面一打开就播完，滚下去看到的已是静止图）
function useInView<T extends Element>(): [React.RefObject<T | null>, boolean] {
  const ref = useRef<T>(null);
  const [v, setV] = useState(false);
  useEffect(() => {
    const el = ref.current; if (!el || v) return;
    if (typeof IntersectionObserver === "undefined") { setV(true); return; }
    const io = new IntersectionObserver(([e]) => { if (e?.isIntersecting) { setV(true); io.disconnect(); } }, { threshold: .3 });
    io.observe(el);
    return () => io.disconnect();
  }, [v]);
  return [ref, v];
}

// 数字滚到眼前才从 0 滚到真实值（之前先显示真实值，不显示假 0）
export function InViewCount({ text, ms = 900 }: { text: string; ms?: number }) {
  const [ref, v] = useInView<HTMLSpanElement>();
  return <span ref={ref}>{v ? <CountUp text={text} ms={ms} /> : <span style={{ opacity: 0 }}>{text}</span>}</span>;
}

const fmtWan = (v: number): string => (v >= 100 ? v.toFixed(0) : v >= 1 ? v.toFixed(1) : v > 0 ? v.toFixed(2) : "0");

export function CalmBars({ vals, labels, fmt = fmtWan }: { vals: number[]; labels: string[]; fmt?: (v: number) => string }) {
  const [hov, setHov] = useState(-1);
  const [ref, v] = useInView<HTMLDivElement>();
  const mx = Math.max(1e-9, ...vals);   // 全 0 月份不除以 0
  const last = vals.length - 1;
  return (
    <div ref={ref} className={`qk-bars${v ? " in" : ""}`} onMouseLeave={() => setHov(-1)}>
      {vals.map((x, i) => (
        <div key={i} onMouseEnter={() => setHov(i)}
          className={`qk-bar${i === last ? " hi" : ""}${x <= 0 ? " zero" : ""}${hov === i ? " on" : ""}${hov >= 0 && hov !== i ? " dim" : ""}`}
          style={{ ["--i" as any]: i, ["--h" as any]: x > 0 ? Math.max(.04, x / mx) : .015 }}>
          <span className="col"><span className="v">{v ? <CountUp text={fmt(x)} ms={900} /> : fmt(x)}</span><b /></span>
          <span className="lb">{labels[i]}</span>
        </div>
      ))}
    </div>
  );
}

// 排行一行的名字 + 占比条（p=0~1，第一名=1）
export function RankName({ name, p, i }: { name: string; p: number; i: number }) {
  const [ref, v] = useInView<HTMLSpanElement>();
  return (
    <span ref={ref} className={`qk-rk-nm${i === 0 ? " top" : ""}${v ? " in" : ""}`} style={{ ["--i" as any]: i, ["--p" as any]: `${Math.max(3, Math.min(1, p) * 100)}%` }}>
      <span className="nm" title={name}>{name}</span>
      <span className="trk"><b /></span>
    </span>
  );
}

// 瓷面：大数字拆成「前缀 / 数 / 单位」三段排（概念稿 157.2 k/W 的读法：数字细而大、单位小而淡）。「¥28.6万」→ ¥ · 28.6
// · 万；「3 单」→ 3 · 单；「—」原样。数字部分照旧从 0 滚上去（CountUp）。
export function BigNum({ text, ms = 1100 }: { text: string; ms?: number }) {
  const m = String(text).match(/^(\D*?)(-?[\d,]+(?:\.\d+)?)(.*)$/);
  if (!m) return <span className="qk-num"><span className="n">{text}</span></span>;
  const [, pre, n, u] = m;
  return (
    <span className="qk-num">
      {pre.trim() && <span className="pre">{pre.trim()}</span>}
      <span className="n"><CountUp text={n} ms={ms} /></span>
      {u.trim() && <span className="u">{u.trim()}</span>}
    </span>
  );
}


// 像素化：指标格小折线 → 一列列 4px 方块（12 列 × 4 行）。走势照原折线的读法（按这组数的最低到最高拉开），每列点亮到对
// 应高度、顶上一格最深；进视野时自左向右依次长出。只画调用方给的真实点（pts），不造数；减少动态效果时直接静止。
export function PixelSpark({ pts, up = true }: { pts: number[]; up?: boolean }) {
  const COLS = 12, ROWS = 4, P = 6, S = 4;
  const [ref, v] = useInView<SVGSVGElement>();
  if (!pts.length) return null;
  const mx = Math.max(...pts), mn = Math.min(...pts);
  const at = (c: number) => {   // 12 列落在 pts 之间：线性插值
    const u = (c / (COLS - 1)) * (pts.length - 1), i = Math.floor(u), f = u - i;
    return i >= pts.length - 1 ? pts[pts.length - 1] : pts[i] + (pts[i + 1] - pts[i]) * f;
  };
  const lvl = (c: number) => (mx === mn ? 2 : 1 + Math.round(((at(c) - mn) / (mx - mn)) * (ROWS - 1)));
  const lit = up ? ["#ddd6fe", "#c4b5fd", "#a78bfa"] : ["#ebe8f3", "#ddd6fe", "#cfc6f0"];
  const top = up ? "#7c3aed" : "#b7a6e8";
  const cells = [];
  for (let c = 0; c < COLS; c++) {
    const h = lvl(c);
    for (let r = 0; r < ROWS; r++) {
      const on = r < h, isTop = r === h - 1, tw = twinkle(c * ROWS + r + pts.length * 7, .14);   // 氛围闪烁
      cells.push(<rect key={`${c}-${r}`} x={c * P} y={(ROWS - 1 - r) * P} width={S} height={S}
        className={on && v ? `on${tw.cls}` : undefined} style={on ? { ["--d" as any]: c * 35 + r * 30, ...tw.vars } : undefined}
        fill={on ? (isTop ? top : lit[Math.min(lit.length - 1, r)]) : "rgba(22,20,44,.06)"} opacity={on && !v ? 0 : 1} />);
    }
  }
  return (
    <svg ref={ref} className="qk-pxs qk-pxs-sm" width={COLS * P - (P - S)} height={ROWS * P - (P - S)} viewBox={`0 0 ${COLS * P - (P - S)} ${ROWS * P - (P - S)}`} aria-hidden="true">
      {cells}
    </svg>
  );
}
