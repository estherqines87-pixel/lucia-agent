// 侧栏滑动高光 + 悬停弹出预览（样板「可以的·弹出卡加一点磨砂」→ 落地）。高光：鼠标滑过菜单，一块白色高光弹性跟过去，里
// 面一团淡紫光跟着鼠标；这一项的图标轻轻放大。预览：停 160ms 弹出毛玻璃小卡（真毛玻璃 backdrop-filter·不加颗粒纹理）；
// 往下滑小卡跟着滑、内容模糊切换。卡里只放真实数据（调用方给）+ 这一页做什么 + 负责同事；拿不到数据就只放说明，不编数字。
// 只挂桌面浅色外壳：触屏/窄屏/深色不启用；减少动态效果时高光直接跳位。通用化：sel=哪些元素算一项（默认 .qk-nav）、
// side="left"=卡片弹在宿主左边（对话中枢的会话栏贴在屏幕右缘）、info 返回 title 时卡片标题用它（会话全名）。
import { useEffect, useRef, useState, type RefObject } from "react";
import { createPortal } from "react-dom";

export type NavInfo = { desc: string; owner?: string; rows?: Array<[string, string]>; title?: string };

export default function SideGlide({ host, info, enabled, label, sel = ".qk-nav", side = "right" }: {
  host: RefObject<HTMLDivElement | null>;
  info: (item: string) => NavInfo | null;
  enabled: boolean;
  label: (item: string) => string;
  sel?: string;
  side?: "right" | "left";
}) {
  const hl = useRef<HTMLSpanElement>(null);
  const glow = useRef<HTMLSpanElement>(null);
  const [pop, setPop] = useState<null | { item: string; y: number; x: number }>(null);
  const [shown, setShown] = useState(false);
  const shownRef = useRef(false);
  const setOpen = (v: boolean) => { shownRef.current = v; setShown(v); };
  const cur = useRef<HTMLElement | null>(null);
  const timers = useRef<{ dwell: number; leave: number }>({ dwell: 0, leave: 0 });

  useEffect(() => {
    const box = host.current;
    if (!box || !enabled) return;
    let touch = false;
    try { touch = window.matchMedia("(hover: none)").matches; } catch { /* 忽略 */ }
    if (touch) return;
    box.classList.add("qk-glide-on");
    const h = hl.current!;
    const place = (el: HTMLElement) => {
      const first = !h.classList.contains("vis");
      if (first) h.style.transition = "none";
      h.style.height = `${el.offsetHeight}px`;
      h.style.transform = `translateY(${el.offsetTop}px)`;
      if (first) { void h.offsetHeight; h.style.transition = ""; h.classList.add("vis"); }
    };
    const showPop = (el: HTMLElement) => {
      const r = el.getBoundingClientRect(), b = box.getBoundingClientRect();
      const item = el.dataset.nav || "";
      setPop({ item, y: Math.max(12, Math.min(r.top - 10, window.innerHeight - 220)), x: side === "left" ? window.innerWidth - b.left + 10 : b.right + 10 });
    };
    const over = (e: MouseEvent) => {
      const el = (e.target as Element).closest<HTMLElement>(sel);
      window.clearTimeout(timers.current.leave);
      if (!el || !box.contains(el)) return;
      if (glow.current) glow.current.style.left = `${e.clientX - el.getBoundingClientRect().left}px`;
      if (el === cur.current) return;
      cur.current?.classList.remove("hov");
      el.classList.add("hov");
      cur.current = el;
      place(el);
      window.clearTimeout(timers.current.dwell);
      if (shownRef.current) showPop(el);
      else timers.current.dwell = window.setTimeout(() => { showPop(el); setOpen(true); }, 160);
    };
    const leave = () => {
      timers.current.leave = window.setTimeout(() => {
        window.clearTimeout(timers.current.dwell);
        h.classList.remove("vis"); cur.current?.classList.remove("hov"); cur.current = null;
        setOpen(false);
      }, 120);
    };
    const hide = () => { window.clearTimeout(timers.current.dwell); setOpen(false); };   // 点击/滚动：连同待弹出的计时一起取消
    box.addEventListener("mousemove", over);
    box.addEventListener("mouseleave", leave);
    box.addEventListener("scroll", hide, { passive: true });
    box.addEventListener("click", hide);
    return () => {
      box.classList.remove("qk-glide-on");
      box.removeEventListener("mousemove", over);
      box.removeEventListener("mouseleave", leave);
      box.removeEventListener("scroll", hide);
      box.removeEventListener("click", hide);
      window.clearTimeout(timers.current.dwell); window.clearTimeout(timers.current.leave);
    };
  }, [host, enabled, sel, side]);   // eslint-disable-line react-hooks/exhaustive-deps

  if (!enabled) return null;
  const data = pop ? info(pop.item) : null;
  return (
    <>
      <span ref={hl} className="qk-glide" aria-hidden="true"><span ref={glow} className="qk-glide-glow" /></span>
      {pop && data && createPortal(
        <div className={`qk-navpop${side === "left" ? " l" : ""}${shown ? " show" : ""}`} style={{ ...(side === "left" ? { right: pop.x } : { left: pop.x }), ["--y" as any]: `${pop.y}px` }} aria-hidden="true">
          <div key={pop.item} className="qk-navpop-in">
            <div className="qk-navpop-h"><span className="dot" /><span><b>{data.title || label(pop.item)}</b>{data.owner ? <small>{data.owner}</small> : null}</span></div>
            <div className="qk-navpop-d">{data.desc}</div>
            {(data.rows || []).map(([k, v]) => <div key={k} className="qk-navpop-r"><span>{k}</span><b>{v}</b></div>)}
          </div>
        </div>,
        document.body)}
    </>
  );
}
