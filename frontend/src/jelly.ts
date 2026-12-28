// 果冻按钮（「可以」）：弹簧物理，不是 CSS 关键帧——鼠标靠近被轻轻吸过去 · 按下横向变宽纵向压扁 · 松手过冲回弹轻晃两下再
// 停。只作用于 2.0 浅色外壳（.qk-calm）里的按钮类；只读写 transform，不影响布局；减少动态效果时不安装。同时把鼠标在按钮
// 内的位置写进 --mx/--my，供 buttons.css 里主按钮的「光跟着鼠标走」使用。

const SEL = ".qk-calm .qk-pri, .qk-calm .qk-obtn, .qk-calm .qs-btn";
const K = 430;   // 刚度
const D = 15;    // 阻尼（阻尼比约 0.36：会轻晃两下）
type Vec = { sx: number; sy: number; x: number; y: number };
type St = Vec & { v: Vec; t: Vec; down: boolean };
const KEYS: Array<keyof Vec> = ["sx", "sy", "x", "y"];
const rest = (): Vec => ({ sx: 1, sy: 1, x: 0, y: 0 });

let installed = false;

export function installJelly(): void {
  if (installed || typeof window === "undefined") return;
  installed = true;
  try { if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return; } catch { /* 老浏览器：照常安装 */ }

  const S = new Map<HTMLElement, St>();
  let raf = 0;
  const step = () => {
    let busy = false;
    S.forEach((st, el) => {
      if (!el.isConnected) { S.delete(el); return; }
      for (const k of KEYS) {
        const a = -K * (st[k] - st.t[k]) - D * st.v[k];
        st.v[k] += a / 60; st[k] += st.v[k] / 60;
        if (Math.abs(st[k] - st.t[k]) > .0008 || Math.abs(st.v[k]) > .0008) busy = true;
      }
      el.style.transform = busy || st.down || st.t.sx !== 1
        ? `translate(${st.x.toFixed(2)}px, ${st.y.toFixed(2)}px) scale(${st.sx.toFixed(4)}, ${st.sy.toFixed(4)})`
        : "";
    });
    raf = busy ? requestAnimationFrame(step) : 0;
  };
  const kick = () => { if (!raf) raf = requestAnimationFrame(step); };
  const pick = (target: EventTarget | null): HTMLElement | null => {
    const el = (target as Element | null)?.closest?.(SEL) as HTMLElement | null;
    if (!el || (el as HTMLButtonElement).disabled || el.getAttribute("aria-disabled") === "true") return null;
    return el;
  };
  const state = (el: HTMLElement): St => {
    let st = S.get(el);
    if (!st) { st = { ...rest(), v: rest(), t: rest(), down: false }; st.v = { sx: 0, sy: 0, x: 0, y: 0 }; S.set(el, st); }
    return st;
  };

  document.addEventListener("pointermove", (e) => {
    if (e.pointerType === "touch") return;
    const el = pick(e.target); if (!el) return;
    const st = state(el); if (st.down) return;
    const r = el.getBoundingClientRect();
    el.style.setProperty("--mx", `${e.clientX - r.left}px`);
    el.style.setProperty("--my", `${e.clientY - r.top}px`);
    st.t.x = ((e.clientX - r.left) / r.width - .5) * 5;
    st.t.y = ((e.clientY - r.top) / r.height - .5) * 3;
    st.t.sx = 1.025; st.t.sy = 1.025; kick();
  }, { passive: true });
  document.addEventListener("pointerout", (e) => {
    const el = (e.target as Element | null)?.closest?.(SEL) as HTMLElement | null;
    if (!el || el.contains(e.relatedTarget as Node | null)) return;
    const st = S.get(el); if (!st) return;
    st.down = false; st.t = rest(); kick();
  }, { passive: true });
  document.addEventListener("pointerdown", (e) => {
    const el = pick(e.target); if (!el) return;
    const st = state(el); st.down = true; st.t.sx = 1.06; st.t.sy = .91; kick();
  }, { passive: true });
  const up = () => S.forEach((st) => {
    if (!st.down) return;
    st.down = false; st.t.sx = 1.025; st.t.sy = 1.025;
    st.v.sx -= 1.2; st.v.sy += 2.0; kick();
  });
  document.addEventListener("pointerup", up, { passive: true });
  document.addEventListener("pointercancel", up, { passive: true });
}
