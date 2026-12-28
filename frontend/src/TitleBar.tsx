// 自绘标题栏（无系统边框后）：全局顶部一条，透明可拖窗 + 右上自绘 最小化/最大化/关闭。
// 和深色界面 100% 同色、无系统色差黑块。仅桌面应用渲染（浏览器里 window.qkDesktop 不存在 → 不显示）。
import { useEffect, useState } from "react";

const D = (typeof window !== "undefined" ? (window as any).qkDesktop : null);

function Ctl({ kind, onClick }: { kind: "min" | "max" | "close"; onClick: () => void }) {
  const [h, setH] = useState(false);
  const danger = kind === "close";
  return (
    <div onClick={onClick} onMouseEnter={() => setH(true)} onMouseLeave={() => setH(false)}
      style={{
        width: 46, height: 34, display: "flex", alignItems: "center", justifyContent: "center", cursor: "pointer",
        // 原暖金深色(1.0 遗留)在 2.0 紫韵浅底上像"冒出来的旧版"——改中性半透明，浅/深底都可见；关闭键 hover 红照系统惯例。
        WebkitAppRegion: "no-drag", color: h ? (danger ? "#fff" : "#3c3c46") : "rgba(90,90,102,.75)",
        background: h ? (danger ? "#e0442e" : "rgba(120,120,140,.14)") : "transparent", transition: "background .12s, color .12s",
      } as any}>
      <svg width="11" height="11" viewBox="0 0 11 11" fill="none" stroke="currentColor" strokeWidth="1.1">
        {kind === "min" && <line x1="1" y1="6" x2="10" y2="6" />}
        {kind === "max" && <rect x="1.4" y="1.4" width="8.2" height="8.2" rx="0.6" />}
        {kind === "close" && <><line x1="1.6" y1="1.6" x2="9.4" y2="9.4" /><line x1="9.4" y1="1.6" x2="1.6" y2="9.4" /></>}
      </svg>
    </div>
  );
}

export default function TitleBar() {
  useEffect(() => {
    if (!D?.onMaxChanged) return;
    D.onMaxChanged(() => {});   // 预留：max 状态变化（图标当前用方框，无需切换）
  }, []);
  if (!D?.isDesktop) return null;   // 仅桌面应用显示
  const isMac = D.platform === "darwin";
  // macOS：系统交通灯在左上，这里只留可拖区（避开左上 84px 交通灯），不自绘按钮——一切以苹果规范。
  if (isMac) {
    return <div style={{ position: "fixed", top: 0, left: 84, right: 0, height: 30, zIndex: 99999, WebkitAppRegion: "drag", pointerEvents: "auto" } as any} />;
  }
  // Windows：完全无边框 → 自绘 min/max/close（右上）+ 顶部可拖。
  return (
    <div style={{
      position: "fixed", top: 0, left: 0, right: 0, height: 34, zIndex: 99999,
      display: "flex", alignItems: "center", justifyContent: "flex-end",
      WebkitAppRegion: "drag", pointerEvents: "auto", background: "transparent",
    } as any}>
      <div style={{ display: "flex", WebkitAppRegion: "no-drag" } as any}>
        <Ctl kind="min" onClick={() => D.win("min")} />
        <Ctl kind="max" onClick={() => D.win("max")} />
        <Ctl kind="close" onClick={() => D.win("close")} />
      </div>
    </div>
  );
}
