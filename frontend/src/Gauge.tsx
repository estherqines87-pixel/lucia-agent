// 仪表（瓷面·借概念稿「64 kw」那块表·改像素段）：半圆一圈小方块 = 已完成段点亮 + 剩余段淡灰 + 短指针；进入视口时从 0 扫
// 到当前值。只画调用方给的真实比例，不编数。
import { useEffect, useRef, useState, type ReactNode } from "react";
import { twinkle } from "./PixelKit";

const reduced = () => { try { return window.matchMedia("(prefers-reduced-motion: reduce)").matches; } catch { return false; } };

export default function Gauge({ p, center, label, size = 132 }: { p: number; center: ReactNode; label?: string; size?: number }) {
  const target = Math.max(0, Math.min(1, Number.isFinite(p) ? p : 0));
  const [k, setK] = useState(() => (reduced() ? target : 0));
  const [done, setDone] = useState(false);
  const ref = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (reduced()) { setK(target); setDone(true); return; }
    let raf = 0, started = false;
    const run = () => {
      if (started) return; started = true;
      const from = 0, t0 = performance.now(), ms = 1200;
      const step = (now: number) => {
        const x = Math.min(1, (now - t0) / ms), e = 1 - Math.pow(1 - x, 3);
        setK(from + (target - from) * e);
        if (x < 1) raf = requestAnimationFrame(step); else setDone(true);
      };
      raf = requestAnimationFrame(step);
    };
    const el = ref.current;
    if (!el || typeof IntersectionObserver === "undefined") { run(); return () => cancelAnimationFrame(raf); }
    const io = new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) { run(); io.disconnect(); } }, { threshold: .3 });
    io.observe(el);
    return () => { io.disconnect(); cancelAnimationFrame(raf); };
  }, [target]);

  const W = 120, H = 70, cx = 60, cy = 62, r = 50;
  const pt = (frac: number, rr: number) => { const a = Math.PI * (1 - frac); return [cx + rr * Math.cos(a), cy - rr * Math.sin(a)]; };
  // 像素化：原「紫色渐变粗弧 + 剩余细刻度」→ 一圈 26 个小方块段，已完成的段点亮（由浅紫到深紫），其余淡灰；扫动时一段段亮
  // 起来
  const N = 26;
  const segs: ReactNode[] = [];
  for (let i = 0; i < N; i++) {
    const f = (i + .5) / N, on = f <= k + 1e-6;
    const [x, y] = pt(f, r);
    const deg = -(Math.PI * (1 - f)) * 180 / Math.PI - 90;   // 方块长边沿半径方向
    const c0 = [196, 181, 253], c1 = [109, 40, 217], q = i / (N - 1);
    const sc = `rgb(${Math.round(c0[0] + (c1[0] - c0[0]) * q)},${Math.round(c0[1] + (c1[1] - c0[1]) * q)},${Math.round(c0[2] + (c1[2] - c0[2]) * q)})`;
    const tw = on ? twinkle(i + 3, .26) : { cls: "", vars: {} };   // 氛围闪烁：亮段约四分之一各自慢呼吸
    segs.push(<rect key={i} className={`seg${on ? ` on${tw.cls}` : ""}`} x={-2.6} y={-4.5} width={5.2} height={9} rx={.6}
      transform={`translate(${x.toFixed(2)} ${y.toFixed(2)}) rotate(${deg.toFixed(1)})`} style={on ? { ["--sc" as any]: sc, ...tw.vars } : undefined} />);
  }
  // 指针=弧头内侧一小截（概念稿那根短针），不从圆心拉长线——不压住中间的数字
  const [n1x, n1y] = pt(k, r - 19), [n2x, n2y] = pt(k, r - 9);
  return (
    <div ref={ref} className={`qk-gauge${done ? " done" : ""}`} style={{ width: size }} role="img" aria-label={label ? `${label} ${Math.round(target * 100)}%` : undefined}>
      <svg viewBox={`0 0 ${W} ${H}`} width={size} height={(size * H) / W}>
        <defs>
          {/* 表盘面：比卡面暗一点的浅凹面（概念稿 64 kw 表盘那块灰面） */}
          <radialGradient id="qkGaugeFace" cx=".5" cy="1" r=".95">
            <stop offset="0" stopColor="#dedde5" /><stop offset=".7" stopColor="#e9e9ee" /><stop offset="1" stopColor="#f3f3f6" />
          </radialGradient>
        </defs>
        <path className="face" d={`M ${cx - r + 9} ${cy} A ${r - 9} ${r - 9} 0 0 1 ${cx + r - 9} ${cy} Z`} />
        {segs}
        {k > 0.02 && <line className="needle" x1={n1x} y1={n1y} x2={n2x} y2={n2y} strokeLinecap="round" />}
      </svg>
      <div className="ctr">{center}{label && <span className="u">{label}</span>}</div>
    </div>
  );
}
