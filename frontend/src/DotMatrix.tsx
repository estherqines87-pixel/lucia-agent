// 点阵粒子图（发紫色金融看板录屏「然后粒子可以参考这种」）：营收走势画成一格一格的紫色小方点——每列点亮的高度 = 真实营收
// （相邻两期之间平滑过渡），顶上一圈稀疏的点轻轻闪；右上角可切「点阵 / 折线」，切换时从左往右一扫：点阵散掉、折线一笔画
// 出来（录屏里那一下）。只画调用方给的真实数据：值、标签都由调用方给，不造数；全 0 时只剩底格。进入视野才开始亮（从左往
// 右逐列亮起）；不在屏幕上/页面藏起来时停画；系统设了「减少动态效果」=直接静止终态、切换无动画。
import { useEffect, useRef, useState } from "react";
import { getLang, t } from "./i18n";
import { BigNum } from "./OverviewCharts";
import "./dotmatrix.css";

const fmtWan = (v: number): string => (v >= 100 ? v.toFixed(0) : v >= 1 ? v.toFixed(1) : v > 0 ? v.toFixed(2) : "0");
const reducedMotion = () => { try { return window.matchMedia("(prefers-reduced-motion: reduce)").matches; } catch { return false; } };
// 每个点固定的伪随机数（同一位置每次一样 → 图案稳定，不会每帧乱跳）
const hash = (a: number, b: number, k: number) => {
  let x = (a * 374761393 + b * 668265263 + k * 2147483647) | 0;
  x = (x ^ (x >>> 13)) * 1274126177 | 0;
  return ((x ^ (x >>> 16)) >>> 0) / 4294967296;
};
const clamp01 = (x: number) => Math.max(0, Math.min(1, x));
const ease = (x: number) => 1 - Math.pow(1 - clamp01(x), 3);

export default function DotMatrix({ vals, labels, fmt = fmtWan, height = 150 }: {
  vals: number[]; labels: string[]; fmt?: (v: number) => string; height?: number;
}) {
  const [mode, setMode] = useState<"dots" | "line">("dots");
  const [hov, setHov] = useState(-1);
  const host = useRef<HTMLDivElement>(null), cv = useRef<HTMLCanvasElement>(null), tip = useRef<HTMLDivElement>(null);
  const modeRef = useRef(mode); modeRef.current = mode;
  const hovRef = useRef(hov); hovRef.current = hov;
  const kickRef = useRef<() => void>(() => { /* 画布未就绪 */ });
  const n = vals.length;

  useEffect(() => {
    const el = host.current, c = cv.current; if (!el || !c || !n) return;
    const ctx = c.getContext("2d"); if (!ctx) return;
    const reduce = reducedMotion();
    const PITCH = 8, DOT = 4;
    const mx = Math.max(1e-9, ...vals);
    let W = 0, H = 0; const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const size = () => { W = c.clientWidth; H = c.clientHeight; c.width = Math.round(W * dpr); c.height = Math.round(H * dpr); ctx.setTransform(dpr, 0, 0, dpr, 0, 0); };
    size();
    // 颜色：亮点在两档紫之间按点取（录屏里亮点有深有浅）；底格=极淡
    // 录屏里的点：浅淡紫 → 深紫两档之间（不透明，颜色本身分深浅）；顶边那一道「峰线」最深
    const lo = [206, 192, 252], hi = [109, 40, 217];
    const base = "rgba(22,20,44,.07)";
    const mix = (k: number, a: number) => `rgba(${Math.round(lo[0] + (hi[0] - lo[0]) * k)},${Math.round(lo[1] + (hi[1] - lo[1]) * k)},${Math.round(lo[2] + (hi[2] - lo[2]) * k)},${a.toFixed(3)})`;
    let t0 = 0, raf = 0, last = performance.now(), clock = 0, onScreen = false, started = reduce;
    let morph = modeRef.current === "line" ? 1 : 0;   // 0=点阵 1=折线；切换时朝目标走
    const frame = (now: number) => {
      raf = 0;
      const dt = Math.min(.05, (now - last) / 1000); last = now; clock += dt;
      const want = modeRef.current === "line" ? 1 : 0;
      if (reduce) morph = want;
      else if (morph !== want) morph = want > morph ? Math.min(1, morph + dt / .9) : Math.max(0, morph - dt / .9);
      const el0 = started ? (now - t0) / 1000 : 0;   // 入场计时（秒）
      const s = reduce ? 99 : el0;
      ctx.clearRect(0, 0, W, H);
      const padX = 2, top = 6, bot = 2;
      const cols = Math.max(n, Math.floor((W - padX * 2 + (PITCH - DOT)) / PITCH));
      const rows = Math.max(4, Math.floor((H - top - bot + (PITCH - DOT)) / PITCH));
      const x0 = (W - (cols * PITCH - (PITCH - DOT))) / 2, yB = H - bot;   // 点阵整体居中、底对齐
      const colX = (ci: number) => x0 + ci * PITCH;
      const grpOf = (ci: number) => Math.min(n - 1, Math.floor(((ci + .5) / cols) * n));
      // 某一列对应的值：落在两期之间时平滑过渡（像录屏那样一整片起伏，而不是一根根柱子）
      const valAt = (ci: number) => {
        const u = ((ci + .5) / cols) * n - .5;
        if (u <= 0) return vals[0];
        if (u >= n - 1) return vals[n - 1];
        const i0 = Math.floor(u), f = u - i0, e = f * f * (3 - 2 * f);
        return vals[i0] + (vals[i0 + 1] - vals[i0]) * e;
      };
      const H0 = rows * .9;   // 最高那期占满九成
      const wipe = morph * (W + 80) - 40;   // 扫过的位置：左边已变折线
      const hv = hovRef.current;
      for (let ci = 0; ci < cols; ci++) {
        const x = colX(ci);
        const gone = morph > 0 ? clamp01((wipe - x) / 46) : 0;   // 被扫过的列：点阵散掉
        if (gone >= 1) continue;
        const g = grpOf(ci);
        const h = (Math.max(0, valAt(ci)) / mx) * H0;
        const dim = hv >= 0 && hv !== g ? .35 : 1;
        const isLast = g === n - 1;
        for (let r = 0; r < rows; r++) {
          const y = yB - (r + 1) * PITCH + (PITCH - DOT);
          const rnd = hash(ci, r, 1);
          const appear = reduce ? 1 : ease((s - ci * .014 - hash(ci, r, 2) * .5) / .35);   // 从左往右逐列亮起
          // 亮不亮：值以下大多亮（留一点空隙才像粒子），顶边一圈稀疏、并且轻轻闪
          // 峰线（值所在那两行）几乎全亮且最亮 → 一眼看出起伏；峰线以下稀疏一些（像粒子）；峰线上方一圈零星闪
          const crest = r >= h - 2.2 && r < h + .2;
          const shimmer = reduce ? 0 : Math.sin(clock * 1.3 + hash(ci, r, 3) * 6.283);
          let p = crest ? .9 : r < h ? .5 + .08 * shimmer : r < h + 1.6 ? .1 + .1 * shimmer : 0;
          if (h <= 0) p = 0;
          const lit = rnd < p;
          let col: string;
          if (lit) {
            const k0 = hash(ci, r, 4) * .75 + (r / Math.max(1, h)) * .25;   // 越往上越亮
            const k = Math.min(1, crest ? .62 + k0 * .38 : k0 * .78);
            const tw = reduce ? 1 : .8 + .2 * Math.sin(clock * 1.8 + hash(ci, r, 5) * 6.283);
            col = mix(isLast ? Math.min(1, k + .15) : k, tw * dim * appear * (1 - gone));
          } else {
            col = base;
            if (gone > 0 || appear < 1) { ctx.globalAlpha = (1 - gone) * Math.max(.25, appear); }
          }
          ctx.fillStyle = col;
          const sc = lit ? .6 + .4 * appear : 1;   // 亮起时由小到大
          const d = DOT * sc, off = (DOT - d) / 2;
          ctx.fillRect(x + off, y + off, d, d);
          ctx.globalAlpha = 1;
        }
      }
      // 折线：扫到哪画到哪（录屏：点阵散开的同时线一笔画出）
      if (morph > 0) {
        const pts = vals.map((v, i) => [x0 + ((i + .5) / n) * (cols * PITCH - (PITCH - DOT)), yB - 3 - (Math.max(0, v) / mx) * (H - top - bot - 10)] as [number, number]);
        ctx.save();
        ctx.beginPath(); ctx.rect(0, 0, Math.max(0, wipe), H); ctx.clip();
        const path = () => {
          ctx.beginPath(); ctx.moveTo(pts[0][0], pts[0][1]);
          for (let i = 1; i < pts.length; i++) {   // 平滑曲线（相邻中点控制）
            const [xa, ya] = pts[i - 1], [xb, yb] = pts[i], xm = (xa + xb) / 2;
            ctx.bezierCurveTo(xm, ya, xm, yb, xb, yb);
          }
        };
        if (pts.length > 1) {
          path(); ctx.lineTo(pts[pts.length - 1][0], yB); ctx.lineTo(pts[0][0], yB); ctx.closePath();
          const gr = ctx.createLinearGradient(0, top, 0, yB);
          gr.addColorStop(0, "rgba(124,58,237,.18)"); gr.addColorStop(1, "rgba(124,58,237,0)");
          ctx.fillStyle = gr; ctx.fill();
          path();
          ctx.strokeStyle = "#7c3aed"; ctx.lineWidth = 2; ctx.lineJoin = "round"; ctx.lineCap = "round";
          ctx.stroke();
        }
        const li = hv >= 0 ? hv : n - 1, [lx, ly] = pts[li];
        if (lx < wipe) {
          if (hv >= 0) { ctx.strokeStyle = "rgba(22,20,44,.12)"; ctx.lineWidth = 1; ctx.setLineDash([3, 3]); ctx.beginPath(); ctx.moveTo(lx, top); ctx.lineTo(lx, yB); ctx.stroke(); ctx.setLineDash([]); }
          ctx.beginPath(); ctx.arc(lx, ly, 6, 0, Math.PI * 2); ctx.fillStyle = "rgba(124,58,237,.14)"; ctx.fill();
          ctx.beginPath(); ctx.arc(lx, ly, 3, 0, Math.PI * 2); ctx.fillStyle = "#6d28d9"; ctx.fill();
        }
        ctx.restore();
      }
      // 悬停名牌：哪一期 · 多少
      const tg = tip.current;
      if (tg) {
        if (hv >= 0 && hv < n) {
          const gx = x0 + ((hv + .5) / n) * (cols * PITCH - (PITCH - DOT));
          const tw = tg.offsetWidth;
          tg.style.opacity = "1";
          tg.style.transform = `translate(${Math.min(W - tw, Math.max(0, gx - tw / 2))}px, -4px)`;
        } else tg.style.opacity = "0";
      }
      const moving = !reduce && (onScreen && !document.hidden);
      if (moving || morph !== want) raf = requestAnimationFrame(frame);
    };
    const kick = () => { if (!raf) { last = performance.now(); raf = requestAnimationFrame(frame); } };
    kickRef.current = kick;
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(() => { size(); kick(); }) : null;
    ro?.observe(el);
    const io = typeof IntersectionObserver !== "undefined" ? new IntersectionObserver(([en]) => {
      onScreen = !!en?.isIntersecting;
      if (onScreen && !started) { started = true; t0 = performance.now(); }
      if (onScreen) kick();
    }, { threshold: .25 }) : null;
    if (io) io.observe(el); else { onScreen = true; started = true; t0 = performance.now(); }
    const onVis = () => { if (!document.hidden) kick(); };
    document.addEventListener("visibilitychange", onVis);
    kick();
    return () => { cancelAnimationFrame(raf); ro?.disconnect(); io?.disconnect(); document.removeEventListener("visibilitychange", onVis); kickRef.current = () => { /* 已卸载 */ }; };
  }, [vals.join(","), n]);

  useEffect(() => { kickRef.current(); }, [mode, hov]);

  if (!n) return null;
  const lastV = vals[n - 1], prevV = n > 1 ? vals[n - 2] : 0;
  const delta = n > 1 && prevV > 0 ? Math.round(((lastV - prevV) / prevV) * 100) : null;
  const onMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const b = (cv.current || e.currentTarget).getBoundingClientRect();
    const g = Math.min(n - 1, Math.max(0, Math.floor(((e.clientX - b.left) / Math.max(1, b.width)) * n)));
    if (g !== hov) setHov(g);
  };
  return (
    <div className="qk-dm">
      <div className="qk-dm-hd">
        <div className="qk-dm-sum">
          <span className="qk-dm-v"><BigNum text={fmt(lastV)} ms={1000} /></span>
          {delta != null && <span className={`qk-dm-dt${delta >= 0 ? " up" : " dn"}`}>{delta >= 0 ? "↗ +" : "↘ "}{delta}% · {t("较上期")}</span>}
        </div>
        <div className="qk-dm-sw" role="group" aria-label={t("图表样式")}>
          <button type="button" aria-pressed={mode === "dots"} aria-label={t("点阵")} title={t("点阵")} className={mode === "dots" ? "on" : undefined} onClick={() => setMode("dots")}>
            <svg viewBox="0 0 16 16" aria-hidden="true"><rect x="2" y="2" width="5" height="5" rx="1" /><rect x="9" y="2" width="5" height="5" rx="1" /><rect x="2" y="9" width="5" height="5" rx="1" /><rect x="9" y="9" width="5" height="5" rx="1" /></svg>
          </button>
          <button type="button" aria-pressed={mode === "line"} aria-label={t("折线")} title={t("折线")} className={mode === "line" ? "on" : undefined} onClick={() => setMode("line")}>
            <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M1.5 11.5 5.5 7l3 3 6-6.5" fill="none" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" /></svg>
          </button>
        </div>
      </div>
      <div className="qk-dm-plot" ref={host} style={{ height }} onPointerMove={onMove} onPointerLeave={() => setHov(-1)}>
        <canvas ref={cv} aria-hidden="true" />
        <div ref={tip} className="qk-dm-tip" aria-hidden="true">{hov >= 0 && hov < n ? <><b>{/^[一二三四五六日]$/.test(labels[hov]) ? `周${labels[hov]}` : labels[hov]}</b>{fmt(vals[hov])}</> : null}</div>
      </div>
      <div className="qk-dm-lb" aria-hidden="true">
        {labels.map((l, i) => <span key={i} className={i === n - 1 ? "hi" : hov === i ? "on" : undefined}>{l}</span>)}
      </div>
      {/* 读屏：一行文字版 */}
      <span className="qk-sr">{labels.map((l, i) => `${l} ${fmt(vals[i])}`).join(getLang() === "zh" ? "，" : ", ")}</span>{/* E5-2：外文界面不用全角逗号 */}
    </div>
  );
}
