// 悬停引导浮层（参考 Claude 应用的功能引导卡）鼠标停在上传区/上传按钮上约 350ms（或键盘聚焦）→ 目标外圈一圈虚线高亮 +
// 旁边一张白卡：上半=循环的缩略示意动画（几种文件飞进框 → 读取进度线 → 出结果），下半=粗体标题 + 一句说明 + 支持格式。
// 只是悬停提示，不是强制引导：不翻页、不拦点击（高亮框 pointer-events:none·卡片不压目标）；按下/拖文件进来即收起。卡片
// 走 portal + fixed 定位 → 不会被父卡 overflow 裁掉；右侧放不下翻左侧，窄屏（<1100）放目标下方（下方放不下放上方）。「
// 不再提示」记在本机浏览器（try/catch·读写失败照常显示）；prefers-reduced-motion 下示意图静止。同时导出两件小东西给两壳
// 共用：UpIcon（上传图标·箭头可在悬停时轻跳）与 BtnIco（描边次要按钮的左侧小图标）。
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { createPortal } from "react-dom";
import { t } from "./i18n";
import "./hoverguide.css";

const FONT = '"Inter", -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", "PingFang SC", "HarmonyOS Sans SC", "Microsoft YaHei UI", "Microsoft YaHei", sans-serif';
const INK = "#18171d", INK2 = "#55535f", INK3 = "#8d8a99", LINE = "#ebe9f1";
const OFF_KEY = "qk_hoverguide_off";

function _offList(): string[] {
  try { const v = JSON.parse(window.localStorage.getItem(OFF_KEY) || "[]"); return Array.isArray(v) ? v.map(String) : []; }
  catch { return []; }
}
function _setOff(id: string) {
  try { const l = _offList(); if (!l.includes(id)) window.localStorage.setItem(OFF_KEY, JSON.stringify([...l, id])); }
  catch { /* 本机存不了就只关这一次 */ }
}
function _still(): boolean {
  try { return !!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches; } catch { return false; }
}

// 上传图标：外框 + 向上箭头（箭头带 qk-uparrow 类，悬停时由 hoverguide.css 让它轻跳）
export function UpIcon({ size = 15, color = "currentColor", sw = 2 }: { size?: number; color?: string; sw?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth={sw} strokeLinecap="round" strokeLinejoin="round"
      style={{ display: "inline-block", verticalAlign: "-2px", flex: "0 0 auto" }} aria-hidden="true">
      <g className="qk-uparrow"><path d="M12 15V4M7 9l5-5 5 5" /></g>
      <path d="M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4" />
    </svg>
  );
}

// 描边次要按钮左侧的小图标（14px·跟随文字色）
const ICO: Record<string, ReactNode> = {
  plus: <path d="M12 5v14M5 12h14" />,
  search: <><circle cx="11" cy="11" r="6.5" /><path d="M20 20l-4.2-4.2" /></>,
  target: <><circle cx="12" cy="12" r="8" /><circle cx="12" cy="12" r="3.5" /></>,
  trash: <><path d="M4 7h16M9 7V4.5h6V7M6.5 7l1 12.5h9l1-12.5" /></>,
  scan: <><path d="M14 3H6.5A1.5 1.5 0 0 0 5 4.5v15A1.5 1.5 0 0 0 6.5 21h11a1.5 1.5 0 0 0 1.5-1.5V8z" /><path d="M14 3v5h5M9 13h6M9 17h4" /></>,
  refresh: <><path d="M20 11a8 8 0 0 0-14.6-4.5L4 8" /><path d="M4 3.5V8h4.5" /><path d="M4 13a8 8 0 0 0 14.6 4.5L20 16" /><path d="M20 20.5V16h-4.5" /></>,
  upload: <><path d="M12 15V4M7 9l5-5 5 5" /><path d="M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4" /></>,
  list: <><path d="M9 6h11M9 12h11M9 18h11" /><circle cx="4.5" cy="6" r="1" /><circle cx="4.5" cy="12" r="1" /><circle cx="4.5" cy="18" r="1" /></>,
  power: <><path d="M12 3v9" /><path d="M6.6 6.6a8 8 0 1 0 10.8 0" /></>,
  open: <><path d="M14 4h6v6M20 4l-9 9" /><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" /></>,
  x: <path d="M6 6l12 12M18 6L6 18" />,
  flag: <><path d="M5 21V4M5 4h11l-2 4 2 4H5" /></>,
  pen: <><path d="M4 20h4L19 9l-4-4L4 16z" /></>,
  download: <><path d="M12 4v11M7 10l5 5 5-5" /><path d="M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4" /></>,
};
export function BtnIco({ k }: { k?: string }) {
  if (!k || !ICO[k]) return null;
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"
      style={{ display: "inline-block", flex: "0 0 auto" }} aria-hidden="true">{ICO[k]}</svg>
  );
}

// 示意动画：kind=resume（PDF/图片/网页/视频 → 92 分）· kind=kb（PDF/Word/图片/音视频 → 已入库）
// · kind=media（内容中心素材·照片/视频/配乐/动图 → 已加入素材）
const CHIPS: Record<string, [string, string][]> = {
  resume: [["PDF", "#dc2626"], ["图片", "#0891b2"], ["网页", "#6d28d9"], ["视频", "#d97706"]],
  kb: [["PDF", "#dc2626"], ["Word", "#2563eb"], ["图片", "#0891b2"], ["音视频", "#d97706"]],
  media: [["照片", "#0891b2"], ["视频", "#d97706"], ["配乐", "#16a34a"], ["动图", "#db2777"]],
};
const DONE: Record<string, string> = { kb: "已入库", media: "已加入素材" };
function Scene({ kind, acc, still }: { kind: string; acc: string; still: boolean }) {
  const chips = CHIPS[kind] || CHIPS.kb;
  const res = kind === "resume"
    ? <span style={{ fontSize: 22, fontWeight: 700, color: acc, fontVariantNumeric: "tabular-nums" }}>92<span style={{ fontSize: 12.5, fontWeight: 600, marginLeft: 2 }}>{t("分")}</span></span>
    : <span style={{ display: "inline-flex", alignItems: "center", gap: 5, fontSize: 14, fontWeight: 650, color: "#15803d" }}>
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg>
        {t(DONE[kind] || DONE.kb)}</span>;
  return (
    <div aria-hidden="true" style={{ position: "relative", height: 132, background: "#f7f6fb", borderBottom: `1px solid ${LINE}`, overflow: "hidden" }}>
      {/* 中间的「放这里」框 */}
      <div className={still ? undefined : "qk-hg-box"} style={{ position: "absolute", left: "50%", top: "50%", width: 124, height: 70, marginLeft: -62, marginTop: -35,
        borderRadius: 10, border: `1.5px ${still ? "solid" : "dashed"} ${acc}`, background: still ? "#f5f1fe" : "#fff", boxSizing: "border-box" }}>
        <div className={still ? undefined : "qk-hg-res"} style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center", opacity: still ? 1 : undefined }}>{res}</div>
        {!still && <div className="qk-hg-bar" style={{ position: "absolute", left: 14, right: 14, bottom: 11, height: 4, borderRadius: 2, background: acc }} />}
      </div>
      {/* 飞进来的几种文件（静止模式=散在框四周） */}
      <div>
        {chips.map(([lbl, c], i) => {
          const pos = [[-96, -26], [96, -30], [-100, 30], [100, 28]][i];
          return (
            <div key={lbl} className={still ? undefined : "qk-hg-chip"}
              style={{ position: "absolute", left: "50%", top: "50%", width: 58, height: 30, marginLeft: -29, marginTop: -15,
                ...(still ? { transform: `translate(${pos[0]}px, ${pos[1]}px)` } : {}) }}>
              <div style={{ width: "100%", height: "100%", boxSizing: "border-box", borderRadius: 7, background: "#fff", border: `1px solid ${LINE}`,
                boxShadow: "0 2px 6px rgba(24,23,29,.08)", display: "flex", alignItems: "center", justifyContent: "center", gap: 5,
                fontSize: 11.5, fontWeight: 650, color: INK, whiteSpace: "nowrap" }}>
                <span style={{ width: 7, height: 7, borderRadius: 2, background: c, flex: "0 0 auto" }} />{t(lbl)}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

type Pos = { x: number; y: number; w: number; box: { l: number; t: number; w: number; h: number } };

export function HoverGuide({ id, kind, title, desc, formats, acc = "#6d28d9", block, radius = 12, children }: {
  id: string; kind: "resume" | "kb" | "media"; title: string; desc: string; formats?: string; acc?: string;
  block?: boolean; radius?: number; children: ReactNode;
}) {
  const wrap = useRef<HTMLSpanElement>(null);
  const card = useRef<HTMLDivElement>(null);
  const tIn = useRef(0), tOut = useRef(0);
  const hush = useRef(false);   // 按下/拖入后本次悬停不再弹（离开再进来才恢复）
  const [open, setOpen] = useState(false);
  const [vis, setVis] = useState(false);
  const [pos, setPos] = useState<Pos | null>(null);
  const [off, setOff] = useState(() => _offList().includes(id));

  const place = () => {
    const el = wrap.current; if (!el) return;
    // 整页缩放（设置里的字体大小=html 上的 CSS zoom·见 SettingsPanel.applyZoom）：getBoundingClientRect 与
    // innerWidth/Height给的是缩放后的屏幕像素，而浮层挂在同样被缩放的 html 里、left/top 按缩放前的 CSS 像素算 → 先除以缩放
    // 倍数。不除的话按钮越靠右下偏得越多（知识库与素材区的虚线框都没套住目标）。
    const z = parseFloat(String((document.documentElement.style as any).zoom || "")) || 1;
    const r0 = el.getBoundingClientRect();
    const r = { left: r0.left / z, top: r0.top / z, right: r0.right / z, bottom: r0.bottom / z, width: r0.width / z, height: r0.height / z };
    const vw = window.innerWidth / z, vh = window.innerHeight / z, G = 14, M = 8;
    const W = Math.min(300, vw - 2 * M);
    const H = card.current?.offsetHeight || 268;
    const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(v, hi));
    let x: number, y: number;
    if (vw >= 1100 && r.right + G + W <= vw - M) { x = r.right + G; y = clamp(r.top + r.height / 2 - H / 2, M, vh - H - M); }
    else if (vw >= 1100 && r.left - G - W >= M) { x = r.left - G - W; y = clamp(r.top + r.height / 2 - H / 2, M, vh - H - M); }
    else {
      x = clamp(r.left + r.width / 2 - W / 2, M, vw - W - M);
      y = r.bottom + G;
      if (y + H > vh - M && r.top - G - H >= M) y = r.top - G - H;
    }
    setPos({ x, y, w: W, box: { l: r.left - 5, t: r.top - 5, w: r.width + 10, h: r.height + 10 } });
  };
  const show = () => { window.clearTimeout(tOut.current); setOpen(true); };
  const hide = (now?: boolean) => {
    window.clearTimeout(tIn.current); window.clearTimeout(tOut.current);
    const go = () => { setVis(false); tOut.current = window.setTimeout(() => setOpen(false), 180); };
    if (now) go(); else tOut.current = window.setTimeout(go, 140);
  };
  const enter = () => {
    if (off || hush.current) return;
    window.clearTimeout(tOut.current);
    if (open) { setVis(true); return; }
    window.clearTimeout(tIn.current);
    tIn.current = window.setTimeout(show, 350);
  };
  useLayoutEffect(() => { if (open) { place(); requestAnimationFrame(() => { place(); setVis(true); }); } }, [open]);
  useEffect(() => {
    if (!open) return;
    const on = () => place();
    window.addEventListener("scroll", on, true);
    window.addEventListener("resize", on);
    return () => { window.removeEventListener("scroll", on, true); window.removeEventListener("resize", on); };
  }, [open]);
  useEffect(() => () => { window.clearTimeout(tIn.current); window.clearTimeout(tOut.current); }, []);

  const still = _still();
  return (
    <span ref={wrap} className="qk-hg" style={{ display: block ? "block" : "inline-block", maxWidth: "100%" }}
      onMouseEnter={enter}
      onMouseLeave={() => { hush.current = false; hide(); }}
      onPointerDown={() => { hush.current = true; hide(true); }}
      onDragEnter={() => { hush.current = true; hide(true); }}
      onFocus={(e) => { let kb = true; try { kb = (e.target as HTMLElement).matches(":focus-visible"); } catch { /* 老浏览器当键盘 */ }
        if (kb && !off && !hush.current) show(); }}
      onBlur={() => hide(true)}>
      {children}
      {open && pos && createPortal(
        <>
          <div aria-hidden="true" style={{ position: "fixed", left: pos.box.l, top: pos.box.t, width: pos.box.w, height: pos.box.h, boxSizing: "border-box",
            border: `2px dashed ${acc}`, borderRadius: radius + 4, pointerEvents: "none", zIndex: 9998,
            opacity: vis ? 1 : 0, transition: "opacity .18s ease" }} />
          <div ref={card} role="tooltip" onMouseEnter={() => window.clearTimeout(tOut.current)} onMouseLeave={() => hide()}
            style={{ position: "fixed", left: pos.x, top: pos.y, width: pos.w, zIndex: 9999, background: "#fff", borderRadius: 14,
              border: `1px solid ${LINE}`, boxShadow: "0 12px 36px rgba(24,23,29,.14), 0 2px 6px rgba(24,23,29,.06)", overflow: "hidden",
              fontFamily: FONT, color: INK, textAlign: "left", lineHeight: 1.5,
              opacity: vis ? 1 : 0, transform: vis ? "none" : "translateY(4px)", transition: "opacity .18s ease, transform .18s ease" }}>
            <Scene kind={kind} acc={acc} still={still} />
            <div style={{ padding: "14px 16px 12px" }}>
              <div style={{ fontSize: 15, fontWeight: 700, color: INK }}>{title}</div>
              <div style={{ fontSize: 13.5, color: INK2, marginTop: 5 }}>{desc}</div>
              {formats && <div style={{ fontSize: 12.5, color: INK3, marginTop: 7 }}>{formats}</div>}
              <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 10 }}>
                <span role="button" tabIndex={0} onClick={() => { _setOff(id); setOff(true); hide(true); }}
                  onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); _setOff(id); setOff(true); hide(true); } }}
                  style={{ fontSize: 12.5, color: INK3, cursor: "pointer" }}>{t("不再提示")}</span>
              </div>
            </div>
          </div>
        </>, document.body)}
    </span>
  );
}
