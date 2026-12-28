// 翻页容器。顶部一条吸顶的毛玻璃栏：左=分段切换（白色滑块在磨砂轨道里弹性滑动）、右=「1 / 2」+ 上一页/下一页；内容=横向
// 一排整页，翻页时整排滑过去，离开的那页磨砂模糊淡出、进来的那页由模糊变清楚；容器高度跟随当前页。翻页方式：点分段 / 点
// 箭头 / 栏上按 ←→ / 触控板横向轻扫 / 触屏左右滑（表格自己能横向滚时不抢）。没打开过的页不挂载（不提前发请求）；打开过
// 的保留（来回翻不重新加载）。减少动态效果=直接切换。只在翻页那 0.65 秒里给内容加位移/裁切/模糊：停下后页面是普通排版（
// 页内弹窗 position:fixed、下拉、吸顶都照常，否则祖先上的 transform/filter 会让页内弹窗按容器定位、被裁掉）；不在当前的
// 页 display:none 但保留状态。毛玻璃按「虚化失效」设计：底色本身几乎不透明（浏览器里 backdrop-filter 曾不生效→透字），
// 磨砂感靠细边与内高光。
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { t } from "./i18n";

export type FlipPage = { key: string; title: string; badge?: ReactNode; render: () => ReactNode };

// 从事件目标往上找：有没有自己能横向滚动的容器（宽表格）——有就把横向手势让给它
function canScrollX(el: Element | null, stop: Element): boolean {
  for (let n = el; n && n !== stop; n = n.parentElement) {
    const s = getComputedStyle(n);
    if ((s.overflowX === "auto" || s.overflowX === "scroll") && n.scrollWidth > n.clientWidth + 2) return true;
  }
  return false;
}

export default function PageFlip({ pages, index, onIndex, label }: { pages: FlipPage[]; index: number; onIndex: (i: number) => void; label?: string }) {
  const n = pages.length;
  const cur = Math.max(0, Math.min(n - 1, index));
  const [seen, setSeen] = useState<Record<number, true>>({ [cur]: true });
  useEffect(() => { setSeen((s) => (s[cur] ? s : { ...s, [cur]: true })); }, [cur]);
  const hFrom = useRef<number | null>(null);
  const go = (i: number) => {
    const j = Math.max(0, Math.min(n - 1, i)); if (j === cur) return;
    hFrom.current = pageRefs.current[cur]?.offsetHeight ?? null;   // 翻页前量当前页高度（翻过去后它就隐藏了）
    onIndex(j);
  };

  // 分段滑块位置
  const sw = useRef<HTMLDivElement>(null);
  const [thumb, setThumb] = useState<{ x: number; w: number } | null>(null);
  const measure = () => {
    const b = sw.current; if (!b) return;
    const el = b.querySelectorAll<HTMLElement>("button[data-i]")[cur];
    if (el) setThumb({ x: el.offsetLeft, w: el.offsetWidth });
  };
  useLayoutEffect(measure, [cur, n]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const b = sw.current; if (!b || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => measure()); ro.observe(b);
    return () => ro.disconnect();
  }, [cur]);   // eslint-disable-line react-hooks/exhaustive-deps

  // 翻页动画：phase 0=两页并排停在旧页（瞬间）→ phase 1=滑到新页（过渡）→ 结束收回普通排版
  const track = useRef<HTMLDivElement>(null);
  const pageRefs = useRef<Array<HTMLDivElement | null>>([]);
  const [anim, setAnim] = useState<null | { from: number; to: number; phase: 0 | 1; h0?: number; h1?: number }>(null);
  const prevI = useRef(cur);
  useLayoutEffect(() => {
    if (prevI.current === cur) return;
    const from = prevI.current; prevI.current = cur;
    let reduce = false;
    try { reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches; } catch { /* 忽略 */ }
    if (reduce || from >= n) { setAnim(null); return; }
    setAnim({ from, to: cur, phase: 0, h0: hFrom.current ?? undefined });
    hFrom.current = null;
  }, [cur]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!anim) return;
    if (anim.phase === 0) {
      let r2 = 0;
      const r1 = requestAnimationFrame(() => { r2 = requestAnimationFrame(() => setAnim((a) => (a && a.phase === 0 ? { ...a, phase: 1, h1: pageRefs.current[a.to]?.offsetHeight } : a))); });
      return () => { cancelAnimationFrame(r1); cancelAnimationFrame(r2); };
    }
    const id = window.setTimeout(() => setAnim(null), 680);
    return () => window.clearTimeout(id);
  }, [anim]);
  const shown = (i: number) => (anim ? i === anim.from || i === anim.to : i === cur);
  const lo = anim ? Math.min(anim.from, anim.to) : 0;
  const pos = (i: number) => (i === lo ? 0 : 1);
  const railX = anim ? -(anim.phase === 0 ? pos(anim.from) : pos(anim.to)) * 100 : 0;
  const trackH = anim ? (anim.phase === 0 ? anim.h0 : anim.h1) : undefined;

  // 手势：触控板横向轻扫 / 触屏左右滑
  const curRef = useRef(cur); curRef.current = cur;
  const goRef = useRef(go); goRef.current = go;
  useEffect(() => {
    const el = track.current; if (!el) return;
    let acc = 0, lock = 0, sx = 0, sy = 0, sid = -1;
    const onWheel = (e: WheelEvent) => {
      if (Math.abs(e.deltaX) <= Math.abs(e.deltaY) * 1.2 || canScrollX(e.target as Element, el)) { acc = 0; return; }
      const now = performance.now(); if (now < lock) return;
      acc += e.deltaX;
      if (Math.abs(acc) > 70) { goRef.current(curRef.current + (acc > 0 ? 1 : -1)); acc = 0; lock = now + 650; }
    };
    const onDown = (e: PointerEvent) => { if (e.pointerType !== "touch" || canScrollX(e.target as Element, el)) return; sid = e.pointerId; sx = e.clientX; sy = e.clientY; };
    const onUp = (e: PointerEvent) => {
      if (e.pointerId !== sid) return; sid = -1;
      const dx = e.clientX - sx, dy = e.clientY - sy;
      if (Math.abs(dx) > 60 && Math.abs(dx) > Math.abs(dy) * 1.5) goRef.current(curRef.current + (dx < 0 ? 1 : -1));
    };
    el.addEventListener("wheel", onWheel, { passive: true });
    el.addEventListener("pointerdown", onDown); el.addEventListener("pointerup", onUp);
    return () => { el.removeEventListener("wheel", onWheel); el.removeEventListener("pointerdown", onDown); el.removeEventListener("pointerup", onUp); };
  }, []);

  return (
    <div className="qk-flip">
      <div className="qk-flip-bar" role="tablist" aria-label={label}
        onKeyDown={(e) => { if (e.key === "ArrowRight") { e.preventDefault(); go(cur + 1); } else if (e.key === "ArrowLeft") { e.preventDefault(); go(cur - 1); } }}>
        <div ref={sw} className="qk-flip-sw">
          {thumb && <span className="qk-flip-thumb" style={{ width: thumb.w, transform: `translateX(${thumb.x}px)` }} />}
          {pages.map((p, i) => (
            <button key={p.key} type="button" role="tab" data-i={i} aria-selected={i === cur} tabIndex={i === cur ? 0 : -1}
              className={i === cur ? "on" : ""} onClick={() => go(i)}>{p.title}{p.badge != null && <span className="bd">{p.badge}</span>}</button>
          ))}
        </div>
        <div className="qk-flip-nav">
          <span className="pg" aria-live="polite">{cur + 1} / {n}</span>
          <button type="button" className="qk-obtn" aria-label={t("上一页")} disabled={cur === 0} onClick={() => go(cur - 1)}>
            <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="m15 6-6 6 6 6" /></svg></button>
          <button type="button" className="qk-obtn" aria-label={t("下一页")} disabled={cur === n - 1} onClick={() => go(cur + 1)}>
            <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="m9 6 6 6-6 6" /></svg></button>
        </div>
      </div>
      <div ref={track} className={`qk-flip-track${anim ? " moving" : ""}`} style={trackH ? { height: trackH } : undefined}>
        <div className={`qk-flip-rail${anim?.phase === 1 ? " go" : ""}`} style={anim ? { transform: `translateX(${railX}%)` } : undefined}>
          {pages.map((p, i) => (
            <div key={p.key} ref={(r) => { pageRefs.current[i] = r; }}
              className={`qk-flip-page${(anim ? (anim.phase === 0 ? i === anim.from : i === anim.to) : i === cur) ? " cur" : ""}`}
              style={shown(i) ? undefined : { display: "none" }} role="tabpanel" aria-hidden={i !== cur} inert={i !== cur}>
              {seen[i] || i === cur ? p.render() : null}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
