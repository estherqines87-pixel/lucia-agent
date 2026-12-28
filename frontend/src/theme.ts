// ============================================================
// Lucia 中控台 — 设计 token（配色 = 视频/场景的颜色）
// 采样自 Seed 视频 + Spline 场景：
//   奶白 #fdfdf9 · 鼠尾草绿 #9eac93/#889c85/#6e7660 · 冷灰绿 #e3e8e8 · 浅蓝白底 #E7EFFF
// 调性：冷调、低饱和、干净治愈。
// ============================================================

export const SERIF = "'Fraunces', serif";
export const SANS = "'Hanken Grotesk', sans-serif";
export const MONO = "'IBM Plex Mono', monospace";

// 主强调色：鼠尾草绿（Seed）
export const A = "#5f8268";
export const A_S = "rgba(95,130,104,";
export const V_S = "rgba(143,174,147,";
export const P_S = "rgba(74,107,84,";
export const GRAD = "linear-gradient(118deg, #7ba585, #5f8268 56%, #4a6b54)";
export const GRAD_SOFT = "linear-gradient(118deg, #a6c4ab, #7ba585 60%, #5f8268)";

export const C = {
  bg: "#f1f4ef", // 冷调奶白（带一丝绿灰）
  bgDeep: "#e6ece4",
  concrete: "#9eac93", // 鼠尾草灰绿
  text: "#2a302b", // 冷墨绿黑（低对比，不刺眼）
  dim: "#7c857a",
  faint: "#aab3a6",
  glass: "rgba(252,253,250,.52)",
  glassUp: "rgba(252,253,250,.74)",
  glassDeep: "rgba(252,253,250,.42)",
  edge:
    "linear-gradient(135deg, rgba(255,255,255,.92), rgba(143,174,147,.26) 45%, rgba(95,130,104,.14) 70%, rgba(255,255,255,.66))",
  border: "rgba(255,255,255,.82)",
  line: "rgba(90,112,92,.12)",
  lineSoft: "rgba(90,112,92,.06)",
};

// 状态色
export const GRN = "#5fa978";
export const RED = "#d2705f";

// 3D 胶囊配色（磨砂·低饱和；备用回退用）——奶白 / 鼠尾草绿
export const CAPSULE_COLORS = [
  { shell: "#eef0e8", core: "#7ba585" },
  { shell: "#d9e0d2", core: "#5f8268" },
  { shell: "#f0f2ea", core: "#88a98c" },
  { shell: "#cdd6c6", core: "#4a6b54" },
  { shell: "#f2f4ec", core: "#6e8f72" },
];

// 每位 Agent 主题色（冷调绿谱）
export const WHO_C: Record<string, string> = {
  Aria: "#6f9477",
  Iris: "#5f8268",
  Atlas: "#88a98c",
  Nova: "#4a6b54",
  Ann: "#7fa085",
  全员: A,
  系统: "#8a958a",
};

export const EASE = "cubic-bezier(.16,1,.3,1)";
