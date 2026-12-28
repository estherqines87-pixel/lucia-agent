// 系统页设计系统组件。全部模块级定义=身份稳定（组件换身份→整树重挂→入场动画反复重播）；样式在 sysui.css（qs- 前缀）。只
// 做呈现：不发请求、不做判定；状态语义统一：ok 正常 / bad 需要处理 / off 未开通 / na 无状态 / wait 检测中。
import { useEffect, useState, type CSSProperties, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import "./sysui.css";
import { t } from "./i18n";
import { CountUp } from "./fx";
import type { ItemState } from "./systemReport";

const P: Record<string, ReactNode> = {
  check: <path d="M5 12.5l4.5 4.5L19 7" />,
  chevron: <path d="m9 6 6 6-6 6" />,
  arrow: <path d="M5 12h14M13 6l6 6-6 6" />,
  x: <path d="M6 6l12 12M18 6 6 18" />,
  refresh: <><path d="M21 12a9 9 0 1 1-2.64-6.36" /><path d="M21 3v6h-6" /></>,
  report: <><path d="M7 3h10a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z" /><path d="M9 8h6M9 12h6M9 16h3" /></>,
  shield: <path d="M12 3l8 3v6c0 5-4 8-8 9-4-1-8-4-8-9V6z" />,
  lock: <><rect x="5" y="11" width="14" height="10" rx="2" /><path d="M8 11V8a4 4 0 0 1 8 0v3" /></>,
  server: <><rect x="4" y="4" width="16" height="7" rx="2" /><rect x="4" y="13" width="16" height="7" rx="2" /><path d="M8 7.5h.01M8 16.5h.01" /></>,
  audit: <><path d="M9 3h6l1 2h3v16H5V5h3z" /><path d="M9 12l2 2 4-4" /></>,
  tag: <><path d="M20 12l-8 8-8-8V4h8z" /><path d="M8.5 8.5h.01" /></>,
  users: <><path d="M9 4.5a3.5 3.5 0 1 1 0 7 3.5 3.5 0 0 1 0-7zM2 20a7 7 0 0 1 14 0" /><path d="M16 4.5a3.5 3.5 0 0 1 0 7M22 20a7 7 0 0 0-4-6.3" /></>,
  globe: <><circle cx="12" cy="12" r="9" /><path d="M3 12h18M12 3a15 15 0 0 1 0 18M12 3a15 15 0 0 0 0 18" /></>,
  copy: <><rect x="9" y="9" width="11" height="11" rx="2" /><path d="M5 15V5a2 2 0 0 1 2-2h10" /></>,
  download: <><path d="M12 4v11M7 10l5 5 5-5" /><path d="M5 20h14" /></>,
  external: <><path d="M14 4h6v6M20 4l-9 9" /><path d="M19 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h5" /></>,
  plug: <><path d="M9 3v5M15 3v5M7 8h10v3a5 5 0 0 1-10 0z" /><path d="M12 16v5" /></>,
  bolt: <path d="M13 3 5 14h6l-1 7 8-11h-6z" />,
  book: <><path d="M4 4h7a3 3 0 0 1 3 3v13a2 2 0 0 0-2-2H4z" /><path d="M20 4h-3a3 3 0 0 0-3 3" /></>,
  brain: <><path d="M12 5a3 3 0 0 0-5.6-1.5A3 3 0 0 0 4 8a3 3 0 0 0 0 5 3 3 0 0 0 2.4 4.5A3 3 0 0 0 12 19z" /><path d="M12 5a3 3 0 0 1 5.6-1.5A3 3 0 0 1 20 8a3 3 0 0 1 0 5 3 3 0 0 1-2.4 4.5A3 3 0 0 1 12 19z" /></>,
  key: <><circle cx="8" cy="15" r="4" /><path d="M11 12l9-9M17 6l3 3" /></>,
  sparkle: <path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z" />,
  mic: <><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" /></>,
  caption: <><rect x="3" y="5" width="18" height="14" rx="2" /><path d="M7 11h4M13 11h4M7 15h8" /></>,
  prompter: <><path d="M4 6h16M4 10h10M4 14h16M4 18h7" /></>,
  approve: <><path d="M9 11l3 3 8-8" /><path d="M20 12v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11" /></>,
  ask: <><path d="M4 5h16v11H9l-5 4z" /><path d="M9.5 9a2.5 2.5 0 0 1 4.8 1c0 1.5-2.3 2-2.3 2M12 14h.01" /></>,
  // 渠道（单色线条·紫只给当前位置，渠道一律灰）
  feishu: <><path d="M4 5h16v11H9l-5 4z" /><circle cx="12" cy="10.5" r="2" /><path d="M14 10.5v.8a1.5 1.5 0 0 0 3 0v-.8a5 5 0 1 0-2 4" /></>,
  wecom: <><path d="M3 6h12v8H8l-5 3z" /><path d="M15 10h6v7l-3-2h-6v-1" /></>,
  wechat: <><path d="M9.5 4C5.4 4 2 6.7 2 10c0 1.9 1.1 3.5 2.8 4.6L4 17l2.9-1.4c.8.2 1.7.4 2.6.4" /><path d="M15 9c3.9 0 7 2.5 7 5.5 0 1.6-.9 3-2.3 4l.6 2-2.4-1.2c-.9.3-1.9.4-2.9.4-3.9 0-7-2.5-7-5.5S11.1 9 15 9z" /></>,
  kefu: <><rect x="3" y="4" width="18" height="13" rx="2" /><path d="M8 21h8M12 17v4M7 9h10M7 12h6" /></>,
  workbuddy: <><rect x="7" y="2.5" width="10" height="19" rx="2.5" /><path d="M11 18.5h2" /></>,
  whatsapp: <><path d="M4 20l1.3-3.9A8 8 0 1 1 8 19.1z" /><path d="M9 9.5c.3 2.2 2.3 4.4 5 5l1.2-1.2-1.8-1-.8.7c-.9-.4-1.7-1.2-2-2l.7-.8-1-1.8z" /></>,
  messenger: <><path d="M12 3C7 3 3 6.7 3 11.3c0 2.6 1.3 4.9 3.3 6.4V21l3-1.7c.9.3 1.8.4 2.7.4 5 0 9-3.7 9-8.4S17 3 12 3z" /><path d="M7.5 13.5 11 10l2 2 3.5-3.5" /></>,
  instagram: <><rect x="3.5" y="3.5" width="17" height="17" rx="5" /><circle cx="12" cy="12" r="4" /><path d="M17.2 6.8h.01" /></>,
  telegram: <path d="M21 4 3 11l6 2 2 6 3-4 4 3z M9 13l9-7" />,
  // 钉钉 / LINE / Zalo / Slack / Teams（同粗细单色线条·不画品牌标志）
  dingtalk: <><path d="M5 5l14 5-6.5 1.8L15 18l-5-4-3 3 .5-5.5z" /></>,
  line: <><rect x="3" y="4" width="18" height="13" rx="6" /><path d="M9 20l2.5-3M8 8.5v3.5h2M12.5 8.5V12M15 12V8.5l2.5 3.5V8.5" /></>,
  zalo: <><path d="M4 5h16v11H9l-5 4z" /><path d="M9 8.5h5l-5 5h5" /></>,
  slack: <><path d="M9 3.5v17M15 3.5v17M3.5 9h17M3.5 15h17" /></>,
  teams: <><rect x="3" y="6" width="11" height="12" rx="2" /><path d="M6.5 9.5h4M8.5 9.5V15" /><circle cx="18" cy="8" r="2" /><path d="M16 12h5v3.5a2.5 2.5 0 0 1-5 0z" /></>,
  // 发布渠道：Facebook 主页 / Threads（Instagram 与上面共用）
  facebook: <><circle cx="12" cy="12" r="9" /><path d="M15.5 8H14a2.5 2.5 0 0 0-2.5 2.5V21M9 13.5h5.5" /></>,
  threads: <path d="M17.6 8.6C16.8 5.4 14.6 3.6 11.8 3.6 7.4 3.6 4.6 7 4.6 12s2.8 8.4 7.4 8.4c3.6 0 6.4-2 6.4-5.2 0-2.8-2.2-4.4-5.2-4.4-2.5 0-4.1 1.3-4.1 3s1.4 2.6 3 2.6c2.4 0 4-1.9 4-5.3" />,
  // TikTok（音符线条·与其它渠道同粗细）
  tiktok: <><path d="M13.5 3.5v11a3.5 3.5 0 1 1-3.5-3.5" /><path d="M13.5 3.5c.4 2.7 2.3 4.6 5 4.9" /></>,
  // YouTube（播放键线条·与其它渠道同粗细·渠道一律灰）
  youtube: <><rect x="2.8" y="5.5" width="18.4" height="13" rx="3.6" /><path d="M10.2 9.4v5.2l4.5-2.6z" /></>,
  // 国内平台（同粗细线条）：B站（小电视）/ 快手（镜头）/ 公众号与企业微信客户朋友圈沿用微信、企业微信的图形
  bilibili: <><rect x="3" y="6.5" width="18" height="13" rx="3" /><path d="M8 3.5 10 6.5M16 3.5 14 6.5M9 12v1.5M15 12v1.5" /></>,
  kuaishou: <><rect x="3.5" y="8" width="11" height="10" rx="2.5" /><path d="m14.5 11.5 5-3v9l-5-3" /><circle cx="7.5" cy="5" r="2" /><circle cx="12.5" cy="5" r="1.6" /></>,
  wechat_mp: <><path d="M9.5 4C5.4 4 2 6.7 2 10c0 1.9 1.1 3.5 2.8 4.6L4 17l2.9-1.4c.8.2 1.7.4 2.6.4" /><path d="M15 9c3.9 0 7 2.5 7 5.5 0 1.6-.9 3-2.3 4l.6 2-2.4-1.2c-.9.3-1.9.4-2.9.4-3.9 0-7-2.5-7-5.5S11.1 9 15 9z" /></>,
  wecom_moments: <><path d="M3 6h12v8H8l-5 3z" /><path d="M15 10h6v7l-3-2h-6v-1" /></>,
};
export function QsIcon({ name, size, style }: { name: string; size?: number; style?: CSSProperties }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"
      width={size} height={size} style={style} aria-hidden="true">{P[name] || P.sparkle}</svg>
  );
}

// 状态图标；pop=结果刚出来（体检完成那一下弹出）
export function QsStatus({ state, pop }: { state: ItemState; pop?: boolean }) {
  const cls = `qs-ico ${state}${pop && state !== "wait" ? " pop" : ""}`;
  return <span className={cls} role="img" aria-label={t(STATE_LABEL[state] || "")}>{state === "ok" ? <QsIcon name="check" /> : null}</span>;
}
export const STATE_LABEL: Record<ItemState, string> = { ok: "正常", bad: "需要处理", off: "未开通", na: "—", wait: "检测中" };

export function QsPill({ tone, children }: { tone: ItemState | "acc"; children: ReactNode }) {
  return <span className={`qs-pill ${tone}`}>{children}</span>;
}

export function QsDot({ state, live, lg }: { state: ItemState; live?: boolean; lg?: boolean }) {
  return <span className={`qs-dot ${state}${live && state === "ok" ? " live" : ""}${lg ? " lg" : ""}`} />;
}

export function QsCard({ title, sub, action, children, id, flat, className, style }: {
  title?: ReactNode; sub?: ReactNode; action?: ReactNode; children?: ReactNode; id?: string; flat?: boolean; className?: string; style?: CSSProperties;
}) {
  return (
    <section id={id} className={`qs-card qs-in${flat ? " flat" : ""}${className ? ` ${className}` : ""}`} style={style}>
      {(title != null || action != null) && (
        <div className="qs-card-hd">
          {title != null && <h2 className="qs-card-tt" style={{ margin: 0 }}>{title}</h2>}
          {sub != null && <span className="qs-card-sub">{sub}</span>}
          {action != null && <div className="qs-card-act">{action}</div>}
        </div>
      )}
      {children}
    </section>
  );
}

export function QsSec({ children, right }: { children: ReactNode; right?: ReactNode }) {
  return <div className="qs-sec"><b>{children}</b>{right != null && <span className="qs-sec-r">{right}</span>}</div>;
}

// 一行：左=状态图标或平台图标；中=名称（+标签）+说明/原因；右=值或动作。i=入场错峰序号；go=点开是「进详情」→ 右侧带箭头
export function QsRow({ lead, title, tag, desc, why, right, onClick, i, first, children, id, go }: {
  lead?: ReactNode; title: ReactNode; tag?: ReactNode; desc?: ReactNode; why?: ReactNode; right?: ReactNode;
  onClick?: () => void; i?: number; first?: boolean; children?: ReactNode; id?: string; go?: boolean;
}) {
  return (
    <div id={id} className={`qs-row qs-in${onClick ? " click" : ""}${first ? " first" : ""}`} onClick={onClick}
      style={{ ["--i" as any]: Math.min(10, i ?? 0) }} role={onClick ? "button" : undefined} tabIndex={onClick ? 0 : undefined}
      onKeyDown={onClick ? (e) => { if (e.key === "Enter") onClick(); } : undefined}>
      {lead}
      <div className="qs-row-main">
        <div className="qs-row-tt">{title}{tag}</div>
        {desc ? <div className="qs-row-desc">{desc}</div> : null}
        {why ? <div className="qs-row-why">{why}</div> : null}
        {children}
      </div>
      {right != null && <div className="qs-row-r" onClick={(e) => e.stopPropagation()}>{right}</div>}
      {go && onClick ? <span className="qs-row-go" aria-hidden="true"><QsIcon name="chevron" /></span> : null}
    </div>
  );
}

export function QsBtn({ kind, onClick, children, icon, disabled, sm, title, id, type }: {
  kind?: "pri" | "danger" | "sec"; onClick?: (e: any) => any; children?: ReactNode; icon?: string; disabled?: boolean; sm?: boolean; title?: string; id?: string; type?: "button" | "submit";
}) {
  return (
    <button id={id} type={type || "button"} title={title} disabled={disabled} onClick={onClick}
      className={`qs-btn${kind === "pri" ? " pri" : kind === "danger" ? " danger" : ""}${sm ? " sm" : ""}`}>
      {icon ? <QsIcon name={icon} /> : null}{children}
    </button>
  );
}
export function QsLink({ onClick, children, arrow }: { onClick?: () => void; children: ReactNode; arrow?: boolean }) {
  return <button type="button" className="qs-link" onClick={(e) => { e.stopPropagation(); onClick?.(); }}>{children}{arrow ? <QsIcon name="arrow" /> : null}</button>;
}

export function QsSwitch({ on, onChange, disabled, label }: { on: boolean; onChange?: () => void; disabled?: boolean; label?: string }) {
  return <button type="button" role="switch" aria-checked={on} aria-label={label} disabled={disabled}
    className={`qs-sw${on ? " on" : ""}`} onClick={(e) => { e.stopPropagation(); if (!disabled) onChange?.(); }} />;
}

export function QsStat({ value, label, tone }: { value: string | number; label: string; tone?: "bad" | "ok" | "" }) {
  return (
    <div className={`qs-stat${tone ? ` ${tone}` : ""}`}>
      <div className="qs-stat-v"><CountUp text={String(value)} ms={700} /></div>
      <div className="qs-stat-l">{label}</div>
    </div>
  );
}

// AI 正在做事的细线光环（只在做事时渲染这一层；做完调用方不再渲染=消失）
export function QsAi({ on, round, children }: { on: boolean; round?: boolean; children: ReactNode }) {
  if (!on) return <>{children}</>;
  return <span className={`qs-ai qs-ai-fade ${round ? "round" : "sq"}`}>{children}</span>;
}

export function QsGlyph({ name, busy }: { name: string; busy?: boolean }) {
  return <QsAi on={!!busy}><span className="qs-glyph"><QsIcon name={name} /></span></QsAi>;
}

// 「已通过 N 项」折叠（高度插值）
export function QsFold({ label, children, defaultOpen }: { label: ReactNode; children: ReactNode; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(!!defaultOpen);
  return (<>
    <button type="button" className={`qs-fold-btn${open ? " open" : ""}`} aria-expanded={open} onClick={() => setOpen(!open)}>
      <QsIcon name="chevron" />{label}
    </button>
    <div className={`qs-fold${open ? " open" : ""}`} aria-hidden={!open}><div>{children}</div></div>
  </>);
}

export function QsSkelRow({ i }: { i?: number }) {
  return (
    <div className="qs-row qs-in" style={{ ["--i" as any]: Math.min(10, i ?? 0), alignItems: "center" }}>
      <span className="qs-ico wait" />
      <div className="qs-row-main" style={{ display: "flex", flexDirection: "column", gap: 7, padding: "3px 0" }}>
        <div className="qs-skel" style={{ width: `${38 + ((i ?? 0) * 13) % 30}%` }} />
        <div className="qs-skel" style={{ width: `${56 + ((i ?? 0) * 17) % 30}%`, height: 8, opacity: .7 }} />
      </div>
    </div>
  );
}

export function QsModal({ onClose, children, width, label, top }: { onClose: () => void; children: ReactNode; width?: number; label?: string; top?: ReactNode }) {
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  return (
    <div className="qs qs-ov" onClick={onClose}>
      <div className="qs-modal" role="dialog" aria-modal="true" aria-label={label} style={width ? { width: `min(${width}px, 100%)` } : undefined}
        onClick={(e) => e.stopPropagation()}>
        {top}
        {children}
      </div>
    </div>
  );
}
export function QsX({ onClick }: { onClick: () => void }) {
  return <button type="button" className="qs-x" aria-label={t("关闭")} onClick={onClick}><QsIcon name="x" /></button>;
}

// 命令式浮层：不依赖调用方状态（两壳逐字节一致的块里也能一行调用）。返回关闭函数。
export function mountOverlay(render: (close: () => void) => ReactNode): () => void {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  let done = false;
  const close = () => { if (done) return; done = true; root.unmount(); host.remove(); };
  root.render(render(close));
  return close;
}
