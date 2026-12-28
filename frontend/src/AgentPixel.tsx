// AI 同事像素动态头像（宣传片后「这个我喜欢 做成他们的动态头像显示吧」）六位同事各一枚 9×9 像素图标（定稿·逐格照抄）：
// Nova 调度星 / Aria 对话气泡 / Iris 心 / Atlas 柱状图 / Ann 笑脸 / Esther 日历；第 7 位 Argus（安全与隐私值守·只对老板）：
// 盾牌 + 钥匙孔（逐格照抄）。只给 AI 同事用——人类头像（个人资料/员工）仍不像素化（不变）；隐形设备代理不在客户面前出现，
// 不做。
//
// 外形：圆角方块底（白 → #f0eef6 斜向渐变 + 极淡描边 + 柔投影）里一张 9×9 方格；暗格常显、亮格紫（主色 #6d28d9，
// 每第 5 个亮格 #8b5cf6 做一点层次）；方块与缝 = 全站像素语法 4px + 2px 的比例。
// 不糊：方格按**设备像素**取整（每格边长与缝都是整数个物理像素）+ crispEdges，20~30px 的列表头像也是实心方块；
// 小尺寸（≤28px）去掉投影只留浅底。深色外壳用 dark：底与暗格换成白色半透明、亮格换浅紫，深底上也看得清。
//
// 动态 = 「慢·稀·错开」：亮格里约五分之一各自 4~6 秒慢呼吸（透明度约 0.55~1），相位错开；不变色、不发光、不缩放、不位移；
// 鼠标经过什么都不弹；系统设了「减少动态效果」= 完全静止。性能：一个 SVG + CSS keyframes，只给少数亮格挂动画；不起
// requestAnimationFrame；全站共用一个 IntersectionObserver，滚出屏幕/被收起的头像直接去掉动画（不耗 CPU），回到屏幕再按
// 全局时钟接上相位。相位按全局时钟算（不按挂载时刻）：父组件重渲染导致头像重挂时，呼吸接着走，不会从头跳一下。
import { useEffect, useRef, useState, type CSSProperties } from "react";
import { agentDisplay } from "./notifyFormat";   // 同事身份 → 显示名：复用通知中心那份映射（内部代号/花名/带头衔的都认）
import "./agentpixel.css";

export type AgentPixelName = "Nova" | "Aria" | "Iris" | "Atlas" | "Ann" | "Esther" | "Argus";

// 9×9 定稿（`#`=亮格，`.`=暗格）——，改动须 点头（test_pixel_avatar_1018 逐行锁）
export const AGENT_PIXEL_ICONS: Record<AgentPixelName, string[]> = {
  Nova: ["....#....", "....#....", "...###...", "..#####..", "#########", "..#####..", "...###...", "....#....", "....#...."],   // 调度星
  Aria: [".#######.", "#########", "##.....##", "#########", "##.....##", "#########", ".#######.", "..##.....", ".#......."],   // 对话气泡
  Iris: [".........", ".##...##.", "####.####", "#########", "#########", ".#######.", "..#####..", "...###...", "....#...."],   // 心
  Atlas: [".......##", ".......##", "....##.##", "....##.##", ".##.##.##", ".##.##.##", ".##.##.##", ".##.##.##", "#########"],   // 柱状图
  Ann: ["..#####..", ".#.....#.", "#.......#", "#.#...#.#", "#.......#", "#.#...#.#", "#..###..#", ".#.....#.", "..#####.."],   // 笑脸
  Esther: [".#.....#.", "#########", "#.......#", "#########", "#.#.#.#.#", "#########", "#.#.#.#.#", "#########", "........."],   // 日历
  Argus: [".#######.", "#########", "###...###", "###...###", "####.####", ".###.###.", ".#######.", "..#####..", "...###..."],   // 盾牌 + 钥匙孔
};

/** 任意同事标识（显示名 / 内部服务名 / 中文昵称 / 带头衔的「Ann · AI 客服」）→ 六位之一；认不出（系统/团队/人）→ null */
export function agentPixelName(raw: unknown): AgentPixelName | null {
  const n = agentDisplay(raw);
  return n in AGENT_PIXEL_ICONS ? (n as AgentPixelName) : null;
}

// 固定伪随机（同一位置每次一样 → 哪几格呼吸是这位同事自己的，重渲染不变）
const hash = (s: string, k: number) => {
  let x = k * 374761393 | 0;
  for (let i = 0; i < s.length; i++) x = Math.imul(x ^ s.charCodeAt(i), 668265263);
  x = Math.imul(x ^ (x >>> 13), 1274126177);
  return ((x ^ (x >>> 16)) >>> 0) / 4294967296;
};

type Cell = { x: number; y: number; on: boolean; tone2: boolean; tw?: { dur: number; off: number; low: number } };
const CELLS: Partial<Record<AgentPixelName, Cell[]>> = {};
function cellsOf(name: AgentPixelName): Cell[] {
  const hit = CELLS[name]; if (hit) return hit;
  const rows = AGENT_PIXEL_ICONS[name];
  const cells: Cell[] = [];
  let lit = 0;
  rows.forEach((row, y) => [...row].forEach((ch, x) => {
    const on = ch === "#";
    cells.push({ x, y, on, tone2: on && lit % 5 === 4 });
    if (on) lit += 1;
  }));
  // 亮格里约五分之一参与呼吸：按固定伪随机排序取前 N 个（散开、不扎堆）；周期 4~6 秒、起点各不相同、最暗 0.55~0.65
  const litCells = cells.filter((c) => c.on);
  const n = Math.max(1, Math.round(litCells.length / 5));
  [...litCells].sort((a, b) => hash(name, a.y * 9 + a.x) - hash(name, b.y * 9 + b.x)).slice(0, n).forEach((c, i) => {
    const k = c.y * 9 + c.x;
    c.tw = { dur: 4 + hash(name, k + 101) * 2, off: (i / n) * 6 + hash(name, k + 211) * 1.5, low: 0.55 + hash(name, k + 307) * 0.1 };
  });
  CELLS[name] = cells;
  return cells;
}

// 每格边长与缝取整到物理像素：方块:缝 ≈ 2:1（全站 4px + 2px 的比例）；在放得下的格距里挑整张格子最接近目标占比的那个
// （目标：底的 64%，小尺寸 80%；上限 76%/86%，四周至少留一圈底）。
// 格距只剩 2 个物理像素时（普通 1 倍屏上的 22~32px 头像）缝只能是 1px 方块 + 1px 缝的点阵，实测图形发虚发散
// → 这一档改成 2px 实心方块不留缝（缝本来就小于一个物理像素，留不出来）；高清屏与大尺寸照常有缝。
const deviceScale = () => {
  try {
    const z = parseFloat(String((document.documentElement.style as any).zoom || "")) || 1;   // applyZoom 的整页缩放
    return (window.devicePixelRatio || 1) * z;
  } catch { return 1; }
};
const sqOf = (p: number) => (p <= 2 ? p : Math.round((p * 2) / 3));
const gridOf = (p: number) => 9 * p - (p - sqOf(p));
function geometry(size: number, compact: boolean) {
  const k = deviceScale();
  const room = size * k * (compact ? 0.8 : 0.64), cap = size * k * (compact ? 0.86 : 0.76);
  let pitch = 2;
  for (let p = 3; gridOf(p) <= cap; p++) if (Math.abs(gridOf(p) - room) < Math.abs(gridOf(pitch) - room)) pitch = p;
  const grid = gridOf(pitch);
  return { pitch, sq: sqOf(pitch), grid, css: grid / k };
}

// 全站一个 IntersectionObserver：滚出屏幕 / 会话栏收起时停掉呼吸
type VisFn = (v: boolean) => void;
const watchers = new Map<Element, VisFn>();
let io: IntersectionObserver | null = null;
function watch(el: Element, fn: VisFn): () => void {
  if (typeof IntersectionObserver === "undefined") return () => { /* 老环境：一直动 */ };
  if (!io) io = new IntersectionObserver((es) => { for (const e of es) watchers.get(e.target)?.(e.isIntersecting); });
  watchers.set(el, fn); io.observe(el);
  return () => { watchers.delete(el); io?.unobserve(el); };
}
const clockNow = () => (typeof performance !== "undefined" ? performance.now() : Date.now()) / 1000;

/**
 * AI 同事像素头像。`agent` 认不出来时返回 null —— 调用方保留原来的兜底（系统图标 / 首字母）。
 * `seed`：同一位同事在一个列表里出现多次时传序号，让各自的呼吸错开（不传 = 同一位同事全站同步）。
 */
export default function AgentPixel({ agent, size = 30, dark, seed, style, className }: {
  agent: unknown; size?: number; dark?: boolean; seed?: number | string; style?: CSSProperties; className?: string;
}) {
  const name = agentPixelName(agent);
  const known = !!name;
  const ref = useRef<HTMLSpanElement>(null);
  const liveRef = useRef(true);
  const [live, setLive] = useState(true);
  const [epoch, setEpoch] = useState(clockNow);   // 动画（重新）开始的时刻：相位 = (全局时钟 + 偏移) 取模
  useEffect(() => {
    const el = ref.current; if (!el) return;
    return watch(el, (v) => {
      if (v === liveRef.current) return;
      liveRef.current = v;
      if (v) setEpoch(clockNow());   // 回到屏幕：按此刻的全局时钟接上相位
      setLive(v);
    });
  }, [known]);   // 认不出同事时不渲染 span；认出来后再挂观察
  if (!name) return null;
  const compact = size <= 28;
  const g = geometry(size, compact);
  const ph = seed == null ? 0 : hash(String(seed), 17) * 6;
  const rects = cellsOf(name).map((c) => {
    const cls = c.on ? (c.tone2 ? "on on2" : "on") : "off";
    let st: CSSProperties | undefined;
    let tw = "";
    if (live && c.tw) {
      tw = " tw";
      const lag = (epoch + c.tw.off + ph) % c.tw.dur;
      st = { ["--twd" as any]: `${c.tw.dur.toFixed(2)}s`, ["--twl" as any]: `${(-lag).toFixed(2)}s`, ["--twa" as any]: c.tw.low.toFixed(2) };
    }
    return <rect key={c.y * 9 + c.x} x={c.x * g.pitch} y={c.y * g.pitch} width={g.sq} height={g.sq} className={cls + tw} style={st} />;
  });
  return (
    <span ref={ref} aria-hidden="true" data-qk-agent={name}
      className={`qk-agpx${compact ? " sm" : ""}${dark ? " dk" : ""}${className ? ` ${className}` : ""}`}
      style={{ width: size, height: size, borderRadius: Math.round(size * (compact ? 0.27 : 0.3)), ...style }}>
      <svg width={g.css} height={g.css} viewBox={`0 0 ${g.grid} ${g.grid}`} shapeRendering="crispEdges" focusable="false">{rects}</svg>
    </span>
  );
}
