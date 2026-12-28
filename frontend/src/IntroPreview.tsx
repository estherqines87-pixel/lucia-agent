// 开场粒子动画 + 登录页 重设计原型。预览开关 ?intropreview——零影响线上主流程，配色后再焊进正式启动链。
// (app-ui-theme-verdicts)：换肤先出对比稿——右上角暖金/紫色一键切换 + 重放。实现：2D canvas 模拟 3D 投影（与原版同路数）
// ·三幕编排(飘入→聚团呼吸→收束淡出)·prefers-reduced-motion 直接跳过·点击任意处跳过·DPR 适配。
import { useEffect, useRef, useState, type CSSProperties } from "react";
import { t as tr, useLang } from "./i18n";

export type Palette = {
  key: string; name: string;
  bg: string;                      // 页面背景(css)
  dot: [number, number, number];   // 粒子主色 rgb
  glow: [number, number, number];  // 收束亮斑色 rgb
  light?: boolean;                 // 浅色底（玻璃卡换深字/灰流光/黑按钮）
};

const GOLD: Palette = {
  key: "gold", name: "暖金",
  bg: "radial-gradient(1100px 780px at 50% 42%, #241c14, #0b0806 70%)",
  dot: [232, 195, 122], glow: [255, 226, 170],
};
const VIOLET: Palette = {
  key: "violet", name: "紫韵",
  bg: "linear-gradient(135deg, #a614d6, #2b17e6)",
  dot: [255, 255, 255], glow: [255, 255, 255],
};

const easeInOutCubic = (t: number) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
const easeInOutSine = (t: number) => -(Math.cos(Math.PI * t) - 1) / 2;   // 更绵的缓动（汇聚不冲刺）

type P = {
  sx: number; sy: number; sz: number;   // 起点（远处散布）
  orbitR: number; phase: number;        // 环形轨道半径/初始相位（加载转圈用）
  wobble: number;                       // 轨道厚度（上下波浪）
  r: number; seed: number;
};

// mode intro=三幕编排一次后 onDone；ambient=登录页背景慢漂浮（无限）
export function Particles({ palette, mode, onDone, durationMs = 7800 }: {
  palette: Palette; mode: "intro" | "ambient"; onDone?: () => void; durationMs?: number;
}) {
  const ref = useRef<HTMLCanvasElement>(null);
  const doneRef = useRef(false);
  useEffect(() => {
    const cv = ref.current!;
    const ctx = cv.getContext("2d")!;
    let raf = 0;
    let W = 0, H = 0, dpr = Math.min(window.devicePixelRatio || 1, 2);
    const fit = () => {
      W = cv.clientWidth; H = cv.clientHeight;
      cv.width = W * dpr; cv.height = H * dpr;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };
    fit();
    window.addEventListener("resize", fit);
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    if (mode === "intro" && reduced) {  // 无障碍：不放动画，直接进登录
      if (!doneRef.current) { doneRef.current = true; onDone?.(); }
      return () => window.removeEventListener("resize", fit);
    }
    const short = () => Math.min(W, H);
    const N = mode === "intro" ? 88 : 26;
    const ps: P[] = [];
    for (let i = 0; i < N; i++) {
      // 轨道：有厚度的星环（半径错落）；起点：大半径球壳随机飘入
      const th = Math.random() * Math.PI * 2, ph = Math.acos(2 * Math.random() - 1);
      const R = short() * (0.55 + Math.random() * 0.5);
      ps.push({
        sx: Math.sin(ph) * Math.cos(th) * R, sy: Math.sin(ph) * Math.sin(th) * R * 0.7, sz: Math.cos(ph) * R,
        orbitR: short() * (0.14 + Math.random() * 0.13),
        phase: Math.random() * Math.PI * 2,
        wobble: short() * (0.015 + Math.random() * 0.035),
        r: 2 + Math.random() * 6.5, seed: Math.random() * Math.PI * 2,
      });
    }
    const fov = 620;
    const TILT = -0.52;                       // 环面倾角：俯视椭圆星环，3D 感
    const TURNS = 1.8;                        // 加载转圈数（调校终值：每圈约 3s 的从容转速）
    // 轨道点（世界坐标，含倾角+进动）：spin=累计转角，shrink=向心收缩系数
    const orbitPos = (p: P, spin: number, shrink: number, el: number) => {
      const ang = p.phase + spin;
      const R = p.orbitR * shrink;
      const ox = Math.cos(ang) * R;
      const oz = Math.sin(ang) * R;
      const oy = Math.sin(ang * 2 + p.seed) * p.wobble * shrink;   // 环带厚度：上下波浪
      const tilt = TILT + Math.sin(el * 0.0004) * 0.1;             // 轨道面缓慢进动
      return {
        x: ox,
        y: oy * Math.cos(tilt) - oz * Math.sin(tilt),
        z: oy * Math.sin(tilt) + oz * Math.cos(tilt),
      };
    };
    const [dr, dg, db] = palette.dot;
    const t0 = performance.now();
    const draw = (now: number) => {
      const el = now - t0;
      ctx.clearRect(0, 0, W, H);
      const cx = W / 2, cy = H / 2;
      if (mode === "ambient") {
        // 登录页背景：低密度慢漂浮（呼吸透明度），永不抢戏
        for (const p of ps) {
          const x = ((p.sx + el * 0.008 * (0.4 + Math.abs(Math.sin(p.seed)))) % (W + 120)) - 60 + cx;
          const wx = ((x % (W + 120)) + W + 120) % (W + 120) - 60;
          const y = cy + p.sy * 0.9 + Math.sin(el * 0.00035 + p.seed) * 26;
          const a = 0.05 + 0.07 * (0.5 + Math.sin(el * 0.0006 + p.seed * 3) / 2);
          ctx.beginPath(); ctx.arc(wx, y, p.r * 0.8, 0, Math.PI * 2);
          ctx.fillStyle = `rgba(${dr},${dg},${db},${a.toFixed(3)})`; ctx.fill();
        }
        raf = requestAnimationFrame(draw); return;
      }
      const t = Math.min(el / durationMs, 1);
      // 尾幕=粒子散开（像原视频那样，纯粒子向四周散开，不要光效）：飞远的同时渐淡
      let fade = 1;
      if (t > 0.82) {
        const c = (t - 0.82) / 0.18;
        fade = Math.max(0, 1 - c * c * 0.95);
      }
      for (const p of ps) {
        let x: number, y: number, z: number;
        if (t < 0.30) {          // 第一幕：四方缓缓飘入，落到星环轨道上（汇聚要慢）
          const k = easeInOutSine(t / 0.30);
          const o = orbitPos(p, 0, 1, el);
          x = p.sx + (o.x - p.sx) * k; y = p.sy + (o.y - p.sy) * k; z = p.sz + (o.z - p.sz) * k;
        } else {                 // 第二幕：沿环转圈（加载感·近匀速）；第三幕：螺旋拧入中心
          const local = (t - 0.30) / 0.70;
          const spinCurve = local * 0.82 + local * local * 0.18;   // 近匀速·仅微微渐快（原视频的从容）
          let spin = spinCurve * TURNS * Math.PI * 2;
          let scale = 1;
          if (t > 0.82) {        // 第三幕：松开束缚，粒子向四周散开飞出（先慢后快·原视频的散场）
            const c = (t - 0.82) / 0.18;
            scale = 1 + c * c * c * 5.5;
            spin += c * 0.6;     // 散开时惯性轻转
          }
          const o = orbitPos(p, spin, scale, el);
          x = o.x; y = o.y; z = o.z;
        }
        const persp = fov / (fov + z + short() * 0.35);
        const px = cx + x * persp, py = cy + y * persp;
        const pulse = 1 + Math.sin(el * 0.0016 + p.seed) * 0.12;  // 微脉动（活物感·慢呼吸）
        const rr = Math.max(0.4, p.r * persp * pulse);
        const a = (0.32 + 0.6 * Math.min(1, persp)) * fade;
        ctx.beginPath(); ctx.arc(px, py, rr, 0, Math.PI * 2);
        ctx.fillStyle = `rgba(${dr},${dg},${db},${a.toFixed(3)})`; ctx.fill();
      }
      if (t >= 1) {
        if (!doneRef.current) { doneRef.current = true; onDone?.(); }
        return;
      }
      raf = requestAnimationFrame(draw);
    };
    raf = requestAnimationFrame(draw);
    return () => { cancelAnimationFrame(raf); window.removeEventListener("resize", fit); };
  }, [palette, mode, onDone, durationMs]);
  return <canvas ref={ref} style={{ position: "absolute", inset: 0, width: "100%", height: "100%" }} />;
}

// 迷你粒子环（图106/107：开场那种粒子放问候位置一直转圈圈）
function MiniOrbit({ color, size = 54 }: { color: string; size?: number }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const cv = ref.current!;
    const ctx = cv.getContext("2d")!;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    cv.width = size * dpr; cv.height = size * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const N = 16;
    const ps = Array.from({ length: N }, (_, i) => ({
      ph: (i / N) * Math.PI * 2 + Math.random() * 0.4,
      r: 0.8 + Math.random() * 1.7,
      rr: size * (0.28 + Math.random() * 0.12),
      sp: 0.0009 + Math.random() * 0.0005,
    }));
    let raf = 0;
    const t0 = performance.now();
    const draw = (now: number) => {
      const el = now - t0;
      ctx.clearRect(0, 0, size, size);
      const c = size / 2;
      for (const pt of ps) {
        const a = pt.ph + el * pt.sp;
        const x = Math.cos(a) * pt.rr;
        const z = Math.sin(a) * pt.rr;
        const y = z * 0.5;
        const near = (z + pt.rr) / (2 * pt.rr);
        ctx.beginPath();
        ctx.arc(c + x, c + y, Math.max(0.5, pt.r * (0.6 + near * 0.7)), 0, Math.PI * 2);
        ctx.globalAlpha = 0.3 + near * 0.65;
        ctx.fillStyle = color;
        ctx.fill();
      }
      ctx.globalAlpha = 1;
      raf = requestAnimationFrame(draw);
    };
    raf = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(raf);
  }, [color, size]);
  return <canvas ref={ref} style={{ width: size, height: size, flex: "0 0 auto" }} />;
}

// ── Liquid Glass 登录卡（面板做成苹果 Liquid Glass 质感）──
// 纯视觉原型（不接后端·预览页专用）：高透玻璃+边缘高光+顶部流光+玻璃胶囊输入。后按此质感改正式 AuthPanel。
// ── 登录后主界面原型（FinScale 视频：专业后台布局+登录后全部顺滑显示）──
// 纯视觉演示数据；布局=左侧分组菜单+顶栏+KPI 卡+动态表格；入场=staggered reveal(侧栏滑入→菜单逐项→顶栏落下→卡片逐张浮起
// →表格行逐行浮现)。后按此结构重构正式 Dashboard。
const HOME_MENU: Array<{ group: string; items: string[] }> = [
  { group: "工作台", items: ["对话中枢", "经营概览", "台账中心"] },
  { group: "业务", items: ["销售协作", "客户管家", "知识库", "简历筛选"] },
  { group: "管理", items: ["员工与权限", "行为监控", "我的积分"] },
  { group: "系统", items: ["系统上线", "设置"] },
];
const HOME_KPI = [
  { label: "今日成交", value: "3 单", sub: "较昨日 +2" },
  { label: "本月营收", value: "¥28.6万", sub: "目标完成 71%" },
  { label: "活跃客户", value: "47 家", sub: "本周新增 5" },
  { label: "AI 今日完成", value: "126 件", sub: "报价 / 跟进 / 台账" },
];
const HOME_ROWS = [
  { t: "09:32", who: "Aria", what: "报价单已出 · Brightwave Trading（标品 12 款）", st: "完成", c: "g" },
  { t: "09:18", who: "Atlas", what: "经营晨报已生成并送达", st: "完成", c: "g" },
  { t: "08:57", who: "Iris", what: "客户回访提醒 · 今日 3 家待联系", st: "进行中", c: "y" },
  { t: "08:30", who: "Nova", what: "晨会纪要已归档至台账", st: "完成", c: "g" },
  { t: "昨天", who: "Aria", what: "合同草案 · 范例商贸（待老板过目）", st: "待审", c: "n" },
  { t: "昨天", who: "系统", what: "知识库自测 98 分 · 无缺口", st: "完成", c: "g" },
];
// ── 迷你图表（纯 SVG/div·零依赖·演示数据）──
function Spark({ pts, color }: { pts: number[]; color: string }) {
  const mx = Math.max(...pts), mn = Math.min(...pts);
  const xy = pts.map((v, i) => `${(i / (pts.length - 1)) * 100},${28 - ((v - mn) / (mx - mn || 1)) * 24}`).join(" ");
  return (
    <svg viewBox="0 0 100 30" style={{ width: 74, height: 26, flex: "0 0 auto" }} preserveAspectRatio="none">
      <polyline points={xy} fill="none" stroke={color} strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
function Bars({ vals, color, dim, labels }: { vals: number[]; color: string; dim: string; labels: string[] }) {
  useLang();
  const mx = Math.max(...vals);
  return (
    <div style={{ display: "flex", alignItems: "flex-end", gap: 10, height: 120, padding: "6px 2px 0" }}>
      {vals.map((v, i) => (
        <div key={i} style={{ flex: 1, display: "flex", flexDirection: "column", alignItems: "center",
          justifyContent: "flex-end", gap: 6, height: "100%" }}>
          <div style={{ width: "100%", maxWidth: 30, height: `${Math.round((v / mx) * 88)}px`, borderRadius: 7,
            background: `linear-gradient(180deg, ${color}, ${color}66)`,
            animation: `qkGrow .6s ${(0.3 + i * 0.06).toFixed(2)}s cubic-bezier(.22,.8,.32,1) both` }} />
          <span style={{ fontSize: 10, color: dim }}>{tr(labels[i])}</span>
        </div>
      ))}
    </div>
  );
}
function Donut({ segs, centerTop, centerSub, dim }: { segs: Array<[number, string, string]>; centerTop: string; centerSub: string; dim: string }) {
  useLang();
  const C = 2 * Math.PI * 40;
  let off = 0;
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 20 }}>
      <div style={{ position: "relative", width: 118, height: 118, flex: "0 0 auto" }}>
        <svg viewBox="0 0 100 100" style={{ width: "100%", height: "100%", transform: "rotate(-90deg)" }}>
          {segs.map(([v, c], i) => {
            const el = (
              <circle key={i} cx="50" cy="50" r="40" fill="none" stroke={c} strokeWidth="12"
                strokeDasharray={`${(v / 100) * C} ${C}`} strokeDashoffset={-off} strokeLinecap="butt" />
            );
            off += (v / 100) * C;
            return el;
          })}
        </svg>
        <div style={{ position: "absolute", inset: 0, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center" }}>
          <span style={{ fontSize: 16, fontWeight: 700 }}>{tr(centerTop)}</span>
          <span style={{ fontSize: 10, color: dim }}>{tr(centerSub)}</span>
        </div>
      </div>
      <div style={{ display: "grid", gap: 8 }}>
        {segs.map(([v, c, label], i) => (
          <div key={i} style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12 }}>
            <span style={{ width: 9, height: 9, borderRadius: 3, background: c, flex: "0 0 auto" }} />
            <span style={{ minWidth: 56 }}>{tr(label)}</span>
            <span style={{ color: dim }}>{v}%</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function LiquidHomeMock({ accent, onLogout, onSwitchPalette, onReplay }: { accent: string; onLogout?: () => void; onSwitchPalette?: (k: string) => void; onReplay?: () => void }) {
  // 黑色数据面板用在暖金、白色用在紫韵；参考 Nexus/Spark 数据面板风。全按钮可点；演示数据；问候显示注册名（正式版取
  // app_users.name，原型先「老板」）。
  useLang();
  const dark = accent === "gold";
  const [page, setPage] = useState("经营概览");
  const [toast, setToast] = useState("");
  const [bell, setBell] = useState(false);
  const [trendsOpen, setTrendsOpen] = useState(false);
  const [agentsOn, setAgentsOn] = useState<Record<string, boolean>>({ Nova: true, Aria: true, Iris: true, Atlas: true, Ann: true, Esther: true });
  const [user, setUser] = useState(false);
  const [chatMode, setChatMode] = useState("对话");
  const [chatAgent, setChatAgent] = useState("Nova · 中控");
  const [agentMenu, setAgentMenu] = useState(false);
  const [chatView, setChatView] = useState<"welcome" | "chat">("welcome");
  const [permsOn, setPermsOn] = useState<Record<string, boolean>>({
    "权限管控": true, "员工聊天边界": true, "子助手协作": true, "输出审查员": false, "高危操作管控": false });
  const [kbTab, setKbTab] = useState("全部");
  const [chatSide, setChatSide] = useState(false);
  const [sysOnline, setSysOnline] = useState(true);
  const toastRef = useRef<number>(0);
  const ping = (m = tr("演示版 · 正式版此操作即真实生效")) => {
    setToast(m);
    window.clearTimeout(toastRef.current);
    toastRef.current = window.setTimeout(() => setToast(""), 1600);
  };
  // 主题 tokens：dark=暖黑数据面板(Nexus 风·金 accent)；light=白色简约(紫 accent)
  const T = dark ? {
    card: { background: "linear-gradient(135deg, rgba(48,39,27,.62), rgba(28,22,15,.5) 60%, rgba(40,32,22,.56))",
      border: "1px solid rgba(255,255,255,.10)",
      boxShadow: "0 12px 36px rgba(0,0,0,.38), inset 0 1px 0 rgba(255,255,255,.12)",
      backdropFilter: "blur(22px) saturate(1.35)", WebkitBackdropFilter: "blur(22px) saturate(1.35)" } as CSSProperties,
    ink: "#f2efe9", ink2: "rgba(242,239,233,.62)", ink3: "rgba(242,239,233,.4)", body: "#d9d4cb",
    chipBg: "#241f18", chipBd: "1px solid #332c21", rowLine: "1px solid #2a251d",
    hoverBg: "#241f18", activeBg: "#2a2318", activeBd: "1px solid #3d3324",
    tint: { background: "linear-gradient(135deg, rgba(224,164,88,.14), rgba(192,122,58,.06) 55%, rgba(224,164,88,.10))",
      border: "1px solid rgba(224,164,88,.30)",
      boxShadow: "0 14px 44px rgba(0,0,0,.35), inset 0 1px 0 rgba(255,255,255,.14)",
      backdropFilter: "blur(22px) saturate(1.35)", WebkitBackdropFilter: "blur(22px) saturate(1.35)" } as CSSProperties,
    acc: "#e0a458", accSoft: "rgba(224,164,88,.14)", grad: "linear-gradient(135deg,#e0a458,#c07a3a)",
    chart2: "#8a744f", chart3: "#4a4238",
    badge: { g: ["rgba(110,220,160,.13)", "#7fdcaa"], y: ["rgba(240,200,120,.14)", "#eec27d"], n: ["#262119", "#a89f90"] } as Record<string, [string, string]>,
  } : {
    card: { background: "linear-gradient(135deg, rgba(255,255,255,.86), rgba(255,255,255,.62) 60%, rgba(255,255,255,.75))",
      border: "1px solid #e9e6f2",
      boxShadow: "0 14px 44px rgba(70,50,140,.14), 0 3px 10px rgba(60,60,90,.07), inset 0 1.5px 0 rgba(255,255,255,.95)",
      backdropFilter: "blur(22px) saturate(1.5)", WebkitBackdropFilter: "blur(22px) saturate(1.5)" } as CSSProperties,
    ink: "#1c1c22", ink2: "rgba(28,28,34,.74)", ink3: "rgba(28,28,34,.58)", body: "#2a2a31",
    chipBg: "#f4f4f6", chipBd: "1px solid #e8e8ec", rowLine: "1px solid #ececef",
    hoverBg: "#f6f6f8", activeBg: "#f1f1f4", activeBd: "1px solid #e5e5ea",
    tint: { background: "linear-gradient(135deg, rgba(139,92,246,.065), rgba(255,255,255,.72) 45%, rgba(139,92,246,.045))",
      border: "1px solid rgba(139,92,246,.16)",
      boxShadow: "0 14px 44px rgba(76,50,160,.13), 0 3px 10px rgba(60,60,90,.06), inset 0 1.5px 0 rgba(255,255,255,.95)",
      backdropFilter: "blur(22px) saturate(1.5)", WebkitBackdropFilter: "blur(22px) saturate(1.5)" } as CSSProperties,
    acc: "#6d28d9", accSoft: "rgba(139,92,246,.1)", grad: "linear-gradient(135deg,#8b5cf6,#6d28d9)",
    chart2: "#b9a3ef", chart3: "#e4e4ea",
    badge: { g: ["rgba(109,40,217,.10)", "#6d28d9"], y: ["rgba(139,92,246,.13)", "#8b5cf6"], n: ["#f1f1f4", "#6b6b74"] } as Record<string, [string, string]>,
  };
  const group = HOME_MENU.find(g => g.items.includes(page))?.group || "工作台";
  const bossName = "老板";   // 正式版=注册名(app_users.name)
  const h = new Date().getHours();
  const greet = h < 5 ? "夜深了" : h < 11 ? "早上好" : h < 13 ? "中午好" : h < 18 ? "下午好" : "晚上好";
  let mi = 0;
  const glassPill: CSSProperties = {
    background: dark
      ? "linear-gradient(135deg, rgba(255,255,255,.11), rgba(255,255,255,.03) 60%, rgba(255,255,255,.08))"
      : "linear-gradient(135deg, rgba(255,255,255,.9), rgba(139,92,246,.08) 60%, rgba(255,255,255,.78))",
    border: dark ? "1px solid rgba(255,255,255,.16)" : "1px solid rgba(139,92,246,.26)",
    boxShadow: dark
      ? "inset 0 1px 0 rgba(255,255,255,.18), 0 4px 14px rgba(0,0,0,.28)"
      : "inset 0 1.5px 1px rgba(255,255,255,.95), 0 6px 18px rgba(70,50,140,.13), 0 1px 4px rgba(60,60,90,.06)",
    backdropFilter: "blur(14px) saturate(1.4)", WebkitBackdropFilter: "blur(14px) saturate(1.4)",
  };
  const ToolIcon = ({ e, size = 15 }: { e: string; size?: number }) => {
    const P: Record<string, any> = {
      "📋": <><rect x="6" y="3" width="12" height="18" rx="2" /><path d="M9 3h6M9 9h6M9 13h6M9 17h4" /></>,
      "📈": <path d="M3 20h18M5 16l4-5 4 3 6-8" />,
      "💰": <><circle cx="12" cy="13" r="8" /><path d="M9 11h6M9 15h6M12 9v8" /></>,
      "🗞": <><path d="M4 5h13v14H6a2 2 0 0 1-2-2Z" /><path d="M17 8h3v9a2 2 0 0 1-2 2M7 9h7M7 13h7M7 17h4" /></>,
      "🔭": <><circle cx="12" cy="12" r="4" /><path d="M12 2v3M12 19v3M2 12h3M19 12h3" /></>,
      "📦": <><path d="M3 8l9-5 9 5v8l-9 5-9-5Z" /><path d="M3 8l9 5 9-5M12 13v8" /></>,
      "🧾": <><path d="M6 2h12v20l-3-2-3 2-3-2-3 2Z" /><path d="M9 7h6M9 11h6" /></>,
      "📣": <><path d="M3 11v2a2 2 0 0 0 2 2h2l7 4V5L7 9H5a2 2 0 0 0-2 2Z" /><path d="M17 8a5 5 0 0 1 0 8" /></>,
      "📑": <><path d="M6 2h9l5 5v15H6Z" /><path d="M14 2v6h6M9 13h6M9 17h6" /></>,
      "📽": <><rect x="3" y="5" width="14" height="12" rx="2" /><path d="M17 9l4-2v8l-4-2M7 21h6" /></>,
      "🖼": <><rect x="3" y="4" width="18" height="16" rx="2" /><circle cx="9" cy="10" r="2" /><path d="M3 17l5-4 4 3 5-5 4 4" /></>,
      "💬": <path d="M21 12a8 8 0 0 1-8 8H4l2-3a8 8 0 1 1 15-5Z" />,
      "🧩": <path d="M10 3h4v3a2 2 0 1 0 4 0h3v4h-3a2 2 0 1 0 0 4h3v4h-4v-3a2 2 0 1 0-4 0v3h-4v-3a2 2 0 1 0-4 0H2v-4h3a2 2 0 1 0 0-4H2V6h3a2 2 0 1 0 4 0Z" />,
      "🔎": <><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></>,
      "✉️": <><rect x="3" y="5" width="18" height="14" rx="3" /><path d="m3 7 9 6 9-6" /></>,
      "📝": <><path d="M14 3l7 7-11 11H3v-7Z" /><path d="M12 5l7 7" /></>,
      "📊": <><path d="M4 21V10M10 21V4M16 21v-9M22 21H2" /></>,
      "📅": <><rect x="3" y="5" width="18" height="16" rx="3" /><path d="M8 3v4M16 3v4M3 11h18" /></>,
      "👑": <path d="M3 18h18M4 17l-1-9 5 4 4-7 4 7 5-4-1 9Z" />,
      "⏰": <><circle cx="12" cy="13" r="8" /><path d="M12 9v4l3 2M5 3 2 6M19 3l3 3" /></>,
      "🤖": <><rect x="4" y="8" width="16" height="12" rx="3" /><path d="M12 4v4M9 13h.01M15 13h.01M9 17h6" /><circle cx="12" cy="3" r="1" /></>,
      "📤": <><path d="M4 17v3h16v-3" /><path d="M12 15V4M7 9l5-5 5 5" /></>,
      "🧭": <><circle cx="12" cy="12" r="9" /><path d="m15 9-2 5-4 1 2-5Z" /></>,
      "🔬": <><path d="M9 3l6 6M6 21h12M8 21a7 7 0 0 1 4-12l3 3a7 7 0 0 1-7 9Z" /></>,
      "🧪": <><path d="M9 3h6M10 3v6l-5 9a2.5 2.5 0 0 0 2 4h10a2.5 2.5 0 0 0 2-4l-5-9V3" /><path d="M7 15h10" /></>,
      "🧠": <><path d="M12 4a4 4 0 0 0-4 4 4 4 0 0 0-2 7.5V17a3 3 0 0 0 3 3h6a3 3 0 0 0 3-3v-1.5A4 4 0 0 0 16 8a4 4 0 0 0-4-4Z" /><path d="M12 4v16" /></>,
      "🗑": <><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13" /><path d="M10 11v5M14 11v5" /></>,
      "🗂": <><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z" /></>,
      "📄": <><path d="M6 2h9l5 5v15H6Z" /><path d="M14 2v6h6" /></>,
      "⚡": <path d="M13 2 4 14h6l-1 8 9-12h-6Z" />,
      "☕": <><path d="M4 8h13v6a5 5 0 0 1-5 5H9a5 5 0 0 1-5-5Z" /><path d="M17 9h2a2.5 2.5 0 0 1 0 5h-2M7 4v2M11 3v3" /></>,
    };
    return (
      <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={T.acc} strokeWidth="1.7"
        strokeLinecap="round" strokeLinejoin="round">{P[e] || P["📄"]}</svg>
    );
  };
  const Tools = ({ items }: { items: Array<[string, string]> }) => (
    <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
      {items.map(([ic, label], i) => (
        <div key={label} onClick={() => ping(`「${tr(label)}」${tr("（演示）")}`)} style={{ ...glassPill, display: "flex", alignItems: "center", gap: 8,
          padding: "9px 17px", borderRadius: 999, cursor: "pointer", fontSize: 12.8, color: T.ink,
          transition: "transform .18s ease, box-shadow .18s ease",
          animation: `qkUp .45s ${(0.12 + i * 0.05).toFixed(2)}s ease both` }}
          onMouseEnter={ev => { ev.currentTarget.style.transform = "translateY(-2px)"; }}
          onMouseLeave={ev => { ev.currentTarget.style.transform = "none"; }}>
          <ToolIcon e={ic} />{tr(label)}
        </div>
      ))}
    </div>
  );
  const Badge = ({ c, children }: any) => (
    <span style={{ flex: "0 0 auto", fontSize: 11.5, padding: "4px 12px", borderRadius: 999,
      background: T.badge[c][0], color: T.badge[c][1] }}>{children}</span>
  );
  const Section = ({ title, extra, children, grow, tint }: any) => (
    <div style={{ ...(tint ? T.tint : T.card), borderRadius: 22, padding: "18px 20px", flex: grow ? 1 : undefined, minHeight: 0,
      overflowY: grow ? "auto" : undefined, animation: "qkUp .55s .26s cubic-bezier(.22,.8,.32,1) both" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
        <span style={{ fontSize: 14.5, fontWeight: 600 }}>{title}</span>
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>{extra}</div>
      </div>
      {children}
    </div>
  );
  const Btn2 = ({ children, primary, onClick }: any) => (
    <button onClick={onClick || (() => ping())} style={{ fontSize: 12.5, padding: "7px 15px", borderRadius: 999,
      cursor: "pointer",
      ...(primary
        ? { border: "none", background: dark ? T.grad : "#1c1c22", color: "#fff",
            boxShadow: "inset 0 1px 0 rgba(255,255,255,.3), 0 5px 14px rgba(0,0,0,.22)" }
        : { ...glassPill, color: T.ink2 }) }}>{children}</button>
  );
  const Row2 = ({ i, children, onClick }: any) => (
    <div onClick={onClick || (() => ping())} style={{ display: "flex", alignItems: "center", gap: 14, padding: "11px 6px",
      borderTop: i ? T.rowLine : "none", fontSize: 13, cursor: "pointer",
      animation: `qkUp .4s ${(0.32 + i * 0.06).toFixed(2)}s ease both` }}>{children}</div>
  );
  const content = () => {
    switch (page) {
      case "经营概览": return (<>
        <Tools items={[["📋", "今日晨报"], ["📈", "周期报表"], ["💰", "财务报表"], ["🗞", "本周小结"], ["🔭", "市场观察"], ["📦", "库存分析"], ["🧾", "订单台账"], ["📣", "召集开会"]]} />
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))", gap: 14 }}>
          {[
            { label: "今日成交", value: "3 单", delta: "+2", up: true, pts: [1, 2, 1, 3, 2, 4, 3] },
            { label: "本月营收", value: "¥28.6万", delta: "+12%", up: true, pts: [18, 22, 20, 24, 23, 27, 29] },
            { label: "活跃客户", value: "47 家", delta: "+5", up: true, pts: [38, 40, 42, 41, 44, 45, 47] },
            { label: "AI 今日完成", value: "126 件", delta: "-4%", up: false, pts: [140, 120, 132, 118, 130, 124, 126] },
          ].map((k, i) => (
            <div key={k.label} onClick={() => ping(`「${tr(k.label)}」${tr("详情页（演示）")}`)} style={{ ...T.tint, borderRadius: 20, padding: "16px 18px", cursor: "pointer",
              animation: `qkUp .55s ${(0.16 + i * 0.08).toFixed(2)}s cubic-bezier(.22,.8,.32,1) both` }}>
              <div style={{ fontSize: 12, color: T.ink3 }}>{tr(k.label)}</div>
              <div style={{ display: "flex", alignItems: "flex-end", justifyContent: "space-between", gap: 8, marginTop: 7 }}>
                <div>
                  <div style={{ fontSize: 23, fontWeight: 700 }}>{tr(k.value)}</div>
                  <div style={{ fontSize: 11.5, marginTop: 3, color: k.up ? T.badge.g[1] : "#e07d6a" }}>{k.up ? "↗" : "↘"} {k.delta}{tr(" · 较昨日")}</div>
                </div>
                <Spark pts={k.pts} color={k.up ? T.acc : "#e07d6a"} />
              </div>
            </div>
          ))}
        </div>
        <div onClick={() => ping(tr("已让 Atlas 出补货建议（演示）"))} style={{ ...T.card, borderRadius: 14, padding: "11px 16px",
          display: "flex", gap: 10, alignItems: "center", fontSize: 12.5, cursor: "pointer",
          borderLeft: "3px solid #d63a2a", animation: "qkUp .5s .2s ease both" }}>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#d63a2a" strokeWidth="2" style={{ flex: "0 0 auto" }}><path d="M12 3 2 20h20Z" /><path d="M12 10v4M12 17h.01" /></svg>
          <span style={{ flex: 1, color: T.body }}>{tr("经营提醒：畅销单品库存低于安全线 · Harbor Mart 应收账款 15 天未回")}</span>
          <span style={{ color: T.acc, flex: "0 0 auto" }}>{tr("让 Atlas 出建议 →")}</span>
        </div>
        <Section title={tr("待我审批")} extra={<Btn2>{tr("历史记录")}</Btn2>}>
          {[["#32", "Aria · Harbor Mart 组合方案 ¥15.8万（超大额线）", "批准", "驳回"], ["#33", "Iris · 示例赠品申请（返点类需审批）", "批准", "驳回"]].map((r, i) => (
            <Row2 key={i} i={i} onClick={() => ping(`${tr("审批单")} ${r[0]} ${tr("详情（演示）")}`)}>
              <span style={{ width: 34, color: T.ink3, fontSize: 12, flex: "0 0 auto" }}>{r[0]}</span>
              <span style={{ flex: 1, color: T.body }}>{tr(r[1])}</span>
              <Btn2 primary onClick={() => ping(`${r[0]} ${tr("已批准（演示）")}`)}>{tr(r[2])}</Btn2>
              <Btn2 onClick={() => ping(`${r[0]} ${tr("已驳回（演示）")}`)}>{tr(r[3])}</Btn2>
            </Row2>
          ))}
        </Section>
        <div style={{ display: "grid", gridTemplateColumns: "1.2fr 1fr 1fr", gap: 14 }}>
          <Section tint title={tr("近 7 日营收（万元）")} extra={<Btn2>{tr("本月")}</Btn2>}>
            <Bars vals={[18, 24, 20, 28, 26, 31, 29]} color={T.acc} dim={T.ink3}
              labels={["四", "五", "六", "日", "一", "二", "三"]} />
          </Section>
          <Section tint title={tr("客户构成")} extra={<Btn2>{tr("明细")}</Btn2>}>
            <Donut segs={[[58, T.acc, "连锁"], [27, T.chart2, "单体"], [15, T.chart3, "分销"]]}
              centerTop="47 家" centerSub="活跃客户" dim={T.ink3} />
          </Section>
          <Section tint title={tr("本月排行")} extra={<Btn2>{tr("Top 客户")}</Btn2>}>
            {[["🥇", "Ethan Clarke", "¥12.4万"], ["🥈", "Olivia Hayes", "¥9.2万"], ["🥉", "Lucas Grant", "¥7.0万"]].map((r, i) => (
              <Row2 key={i} i={i}>
                <span style={{ width: 24, flex: "0 0 auto" }}>{r[0]}</span>
                <span style={{ flex: 1, fontWeight: 600 }}>{tr(r[1])}</span>
                <span style={{ color: T.ink2, fontSize: 12.5, flex: "0 0 auto" }}>{tr(r[2])}</span>
              </Row2>
            ))}
          </Section>
        </div>
        <Section grow title={tr("团队最新动态")} extra={<><Btn2>{tr("最近 24 小时")}</Btn2><Btn2>{tr("导出")}</Btn2></>}>
          {HOME_ROWS.map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 44, color: T.ink3, fontSize: 12, flex: "0 0 auto" }}>{tr(r.t)}</span>
              <span style={{ width: 44, fontWeight: 600, flex: "0 0 auto" }}>{tr(r.who)}</span>
              <span style={{ flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", color: T.body }}>{tr(r.what)}</span>
              <Badge c={r.c}>{tr(r.st)}</Badge>
            </Row2>
          ))}
        </Section>
      </>);
      case "对话中枢": {
        const agents: Array<[string, string, boolean]> = [["Nova", "中控", true], ["Aria", "销售", true], ["Iris", "客户", true], ["Atlas", "经营", true], ["Ann", "客服", true], ["Esther", "私人秘书", true]];
        const SideLabel = ({ children }: any) => (
          <div style={{ fontSize: 10.5, letterSpacing: 2, color: T.ink3, margin: "12px 8px 5px" }}>{children}</div>
        );
        const SideItem = ({ children, onClick, active }: any) => (
          <div onClick={onClick || (() => ping())} style={{ display: "flex", alignItems: "center", gap: 9, padding: "7px 9px",
            borderRadius: 10, cursor: "pointer", fontSize: 12.8, color: active ? T.ink : T.ink2,
            background: active ? T.activeBg : "transparent" }}
            onMouseEnter={e => { if (!active) e.currentTarget.style.background = T.hoverBg; }}
            onMouseLeave={e => { if (!active) e.currentTarget.style.background = "transparent"; }}>{children}</div>
        );
        return (
          <div style={{ flex: 1, display: "flex", minHeight: 0, position: "relative" }}>
            {/* 会话栏(图76:放右侧·鼠标滑过自动显示)——右缘把手 hover 滑出玻璃浮栏 */}
            <div onMouseEnter={() => setChatSide(true)} style={{ position: "absolute", right: 0, top: "38%", zIndex: 24,
              writingMode: "vertical-rl", padding: "16px 9px", borderRadius: "14px 0 0 14px", cursor: "pointer",
              fontSize: 11.5, letterSpacing: 3, color: T.ink,
              background: dark ? "rgba(48,39,27,.45)" : "rgba(255,255,255,.45)",
              border: dark ? "1px solid rgba(255,255,255,.14)" : "1px solid rgba(255,255,255,.85)",
              borderRight: "none",
              boxShadow: dark ? "inset 0 1px 0 rgba(255,255,255,.16), -6px 0 20px rgba(0,0,0,.25)"
                : "inset 0 1.5px 1px rgba(255,255,255,.95), -6px 0 20px rgba(60,60,90,.12)",
              backdropFilter: "blur(18px) saturate(1.5)", WebkitBackdropFilter: "blur(18px) saturate(1.5)",
              opacity: chatSide ? 0 : 1, transition: "opacity .25s" }}>{tr("会 话")}</div>
            <div onMouseLeave={() => setChatSide(false)} style={{ ...T.card, width: 236, borderRadius: 20, padding: "12px 10px", overflowY: "auto",
              position: "absolute", right: 0, top: 0, bottom: 0, zIndex: 25,
              transform: chatSide ? "translateX(0)" : "translateX(112%)",
              transition: "transform .32s cubic-bezier(.22,.8,.32,1)" }}>
              <div style={{ display: "flex", gap: 6, padding: "2px 4px 8px" }}>
                {[
                  <svg key="m" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke={T.ink2} strokeWidth="1.8"><path d="M4 6h16M4 12h16M4 18h16" /></svg>,
                  <svg key="s" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke={T.ink2} strokeWidth="1.8"><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></svg>,
                ].map((ic, i) => (
                  <span key={i} onClick={() => ping()} style={{ width: 28, height: 28, borderRadius: 9, display: "flex", alignItems: "center",
                    justifyContent: "center", cursor: "pointer", background: T.chipBg, border: T.chipBd }}>{ic}</span>
                ))}
              </div>
              <div onClick={() => ping(tr("新对话（演示）"))} style={{ display: "flex", alignItems: "center", gap: 9, padding: "9px 10px", borderRadius: 11,
                cursor: "pointer", fontSize: 13, fontWeight: 600, color: "#fff", background: T.grad, margin: "0 2px" }}>
                <span style={{ fontSize: 14 }}>＋</span>{tr("新对话")}
              </div>
              <SideLabel>{tr("最近对话")}</SideLabel>
              {["示例报价跟进", "明早晨会安排", "知识库整理清单"].map((c, i) => (
                <SideItem key={c} active={i === 0} onClick={() => setChatView("chat")}>
                  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke={T.ink3} strokeWidth="1.8"><path d="M21 12a8 8 0 0 1-8 8H4l2-3a8 8 0 1 1 15-5Z" /></svg>{tr(c)}
                </SideItem>
              ))}
              <SideLabel>{tr("项目")}</SideLabel>
              {["Brightwave Trading · 复购推进", "Q3 渠道拓展"].map(c => (
                <SideItem key={c} onClick={() => ping(`${tr("打开项目")}「${tr(c)}」${tr("（演示）")}`)}>
                  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke={T.ink3} strokeWidth="1.8"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z" /></svg>{tr(c)}
                </SideItem>
              ))}
              <SideLabel>{tr("产出文件")}</SideLabel>
              {["示例报价单 .pdf", "范例商贸合同草案 .docx"].map(c => (
                <SideItem key={c} onClick={() => ping(`${tr("打开")}「${tr(c)}」${tr("（演示）")}`)}>
                  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke={T.ink3} strokeWidth="1.8"><path d="M6 2h9l5 5v13a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2ZM14 2v6h6" /></svg>{tr(c)}
                </SideItem>
              ))}
              <SideLabel>{tr("定时任务")}</SideLabel>
              <SideItem onClick={() => ping(tr("定时任务管理（演示）"))}>
                <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke={T.ink3} strokeWidth="1.8"><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 3" /></svg>{tr("每日晨报 · 08:30")}
              </SideItem>
              <SideLabel>{tr("AI 团队")}</SideLabel>
              {agents.map(([n,役, on]) => (
                <SideItem key={n} active={chatAgent.startsWith(n)} onClick={() => setChatAgent(`${n} · ${役}`)}>
                  <span style={{ width: 22, height: 22, borderRadius: "50%", background: T.accSoft, color: T.acc, display: "flex",
                    alignItems: "center", justifyContent: "center", fontSize: 10.5, fontWeight: 700, flex: "0 0 auto" }}>{n[0]}</span>
                  <span style={{ flex: 1 }}>{n} · {tr(役)}</span>
                  <span title={on ? tr("在线") : tr("离线")} style={{ width: 7, height: 7, borderRadius: "50%", flex: "0 0 auto",
                    background: on ? T.acc : (dark ? "#4a4238" : "#c9c9cf") }} />
                </SideItem>
              ))}
            </div>
            {/* 中央（Claude 式·图68）：welcome=问候+输入卡；chat=对话进行态(气泡/表格/产出卡/蓝链) */}
            {chatView === "chat" ? (
              <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", gap: 0 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 10, padding: "2px 4px 12px" }}>
                  <span onClick={() => setChatView("welcome")} style={{ fontSize: 12.5, color: T.ink3, cursor: "pointer" }}>{tr("← 新对话")}</span>
                  <span style={{ fontSize: 13, fontWeight: 600 }}>{tr("示例报价跟进")}</span>
                  <span style={{ fontSize: 11.5, color: T.ink3 }}>· {tr(chatAgent)}{tr(" 在办")}</span>
                </div>
                <div style={{ flex: 1, minHeight: 0, overflowY: "auto", display: "flex", flexDirection: "column", gap: 14, padding: "4px 4px 12px" }}>
                  <div style={{ alignSelf: "flex-end", maxWidth: "70%", padding: "11px 16px", borderRadius: "16px 16px 4px 16px",
                    background: T.grad, color: "#fff", fontSize: 13.5, animation: "qkUp .4s .05s ease both" }}>
                    {tr("给 Brightwave Trading 出一份 标品报价，老规矩 12 个品")}
                  </div>
                  <div style={{ alignSelf: "flex-start", maxWidth: "82%", display: "flex", gap: 10, animation: "qkUp .4s .15s ease both" }}>
                    <span style={{ width: 30, height: 30, borderRadius: "50%", background: T.accSoft, color: T.acc, display: "flex",
                      alignItems: "center", justifyContent: "center", fontSize: 12, fontWeight: 700, flex: "0 0 auto" }}>N</span>
                    <div style={{ ...T.card, borderRadius: "4px 16px 16px 16px", padding: "12px 16px", fontSize: 13.5, color: T.body }}>
                      {tr("收到，我转给 Aria 来出。按示例的等级价和上次的品项来，先给您看核心三项：")}
                      <div style={{ marginTop: 10, borderRadius: 12, overflow: "hidden", border: T.chipBd, fontSize: 12.5 }}>
                        {[["品名", "规格", "数量", "单价"], ["保温杯", "500ml 定制款", "200 个", "¥28"], ["签字笔套装", "0.5mm×12", "300 盒", "¥15"], ["帆布袋", "加厚定制", "150 个", "¥45"]].map((r, i) => (
                          <div key={i} style={{ display: "flex", background: i === 0 ? T.chipBg : "transparent",
                            borderTop: i ? T.rowLine : "none", fontWeight: i === 0 ? 600 : 400 }}>
                            {r.map((c, j) => <span key={j} style={{ flex: j === 0 ? 1.4 : 1, padding: "7px 12px", color: i === 0 ? T.ink2 : T.body }}>{tr(c)}</span>)}
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>
                  <div style={{ alignSelf: "flex-start", marginLeft: 40, display: "flex", alignItems: "center", gap: 10, animation: "qkUp .4s .3s ease both" }}>
                    <div onClick={() => ping(tr("下载报价单 PDF（演示）"))} style={{ ...T.card, display: "flex", alignItems: "center", gap: 10,
                      padding: "10px 16px", borderRadius: 13, cursor: "pointer", fontSize: 12.8 }}>
                      <span style={{ fontSize: 16 }}>📄</span>
                      <div>
                        <div style={{ fontWeight: 600 }}>{tr("Brightwave Trading 标品报价单.pdf")}</div>
                        <div style={{ fontSize: 11, color: T.ink3, marginTop: 2 }}>{tr("12 品 · 合计 ¥8.4万 · 刚刚生成")}</div>
                      </div>
                      <span style={{ color: T.acc, fontSize: 12, marginLeft: 6 }}>{tr("下载")}</span>
                    </div>
                  </div>
                  <div style={{ alignSelf: "flex-start", marginLeft: 40, fontSize: 12.5, color: T.ink2, animation: "qkUp .4s .4s ease both" }}>
                    {tr("✓ 已同步落账：")}<span onClick={() => ping(tr("跳转报价单台账（演示）"))} style={{ color: T.acc, textDecoration: "underline", cursor: "pointer" }}>{tr("报价单台账 · 第 127 条 →")}</span>
                    {tr("　发给客户前需要您过目，在")}<span onClick={() => setPage("经营概览")} style={{ color: T.acc, textDecoration: "underline", cursor: "pointer" }}>{tr("待我审批")}</span>{tr("里点批准即发。")}
                  </div>
                  <div style={{ alignSelf: "flex-start", marginLeft: 40, animation: "qkUp .4s .5s ease both" }}>
                    <div style={{ fontSize: 11.5, color: T.ink3, marginBottom: 7 }}>{tr("⚡ 同时在办 · 一句话拆给多位同事并行")}</div>
                    <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                      {[["Aria", "报价单", "完成", "g"], ["Iris", "客户跟进邮件", "进行中", "y"], ["Atlas", "订单台账更新", "排队中", "n"]].map((tk, i) => (
                        <div key={i} onClick={() => ping(`${tr("查看")} ${tk[0]} ${tr("的任务（演示）")}`)} style={{ ...T.card, display: "flex", alignItems: "center", gap: 8,
                          padding: "8px 13px", borderRadius: 12, cursor: "pointer", fontSize: 12 }}>
                          <span style={{ fontWeight: 600 }}>{tk[0]}</span>
                          <span style={{ color: T.ink2 }}>{tr(tk[1])}</span>
                          <Badge c={tk[3]}>{tr(tk[2])}</Badge>
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
                <div style={{ ...T.card, borderRadius: 18, padding: "10px 14px", display: "flex", alignItems: "center", gap: 10 }}>
                  <span onClick={() => ping(tr("附件上传（演示）"))} style={{ width: 28, height: 28, borderRadius: 9, display: "flex", alignItems: "center", justifyContent: "center",
                    background: T.chipBg, border: T.chipBd, cursor: "pointer", fontSize: 15, color: T.ink2 }}>+</span>
                  <span onClick={() => ping(tr("输入框（演示）"))} style={{ flex: 1, fontSize: 13.5, color: T.ink3, cursor: "text" }}>{tr("接着说，比如「按批准发给客户」…")}</span>
                  <span onClick={() => ping(tr("语音输入（演示）"))} style={{ width: 28, height: 28, borderRadius: 9, display: "flex", alignItems: "center", justifyContent: "center",
                    background: T.chipBg, border: T.chipBd, cursor: "pointer" }}>
                    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke={T.ink2} strokeWidth="1.8"><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" /></svg>
                  </span>
                  <span onClick={() => ping(tr("发送（演示）"))} style={{ width: 32, height: 32, borderRadius: "50%", display: "flex", alignItems: "center", justifyContent: "center",
                    background: T.grad, cursor: "pointer" }}>
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#fff" strokeWidth="2.2"><path d="M12 19V5M6 11l6-6 6 6" /></svg>
                  </span>
                </div>
              </div>
            ) : (
            <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 24 }}>
              <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 10,
                animation: "qkUp .55s .15s ease both" }}>
                <div style={{ fontSize: 34, fontWeight: 600, letterSpacing: 2, display: "flex", alignItems: "center", gap: 14,
                  fontFamily: "'Fraunces', serif" }}>
                  <MiniOrbit color={T.acc} size={56} />{tr(greet)}，{tr(bossName)}
                </div>
                <div style={{ fontSize: 13.5, color: T.ink3 }}>{tr("你的 AI 团队随时待命 · 说一句，他们去办")}</div>
              </div>
              <div style={{ ...T.card, width: "min(620px, 94%)", borderRadius: 24, padding: "18px 20px 12px",
                boxShadow: dark ? (T.card.boxShadow as string) : "0 22px 60px rgba(76,50,160,.18), 0 4px 14px rgba(60,60,90,.10), inset 0 1.5px 0 rgba(255,255,255,.95)",
                animation: "qkUp .55s .26s cubic-bezier(.22,.8,.32,1) both" }}>
                <div onClick={() => ping(tr("输入框（演示）"))} style={{ fontSize: 14.5, color: T.ink3, padding: "2px 2px 16px", cursor: "text" }}>
                  {tr("有什么吩咐？说一句，团队立刻办…")}
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <span onClick={() => ping(tr("附件上传（演示）"))} style={{ width: 30, height: 30, borderRadius: 9, display: "flex", alignItems: "center", justifyContent: "center",
                    background: T.chipBg, border: T.chipBd, cursor: "pointer", fontSize: 16, color: T.ink2 }}>+</span>
                  <div style={{ display: "flex", background: T.chipBg, borderRadius: 999, padding: 2, border: T.chipBd }}>
                    {["对话", "办事"].map(m => (
                      <span key={m} onClick={() => setChatMode(m)} style={{ padding: "4px 13px", borderRadius: 999, fontSize: 12, cursor: "pointer",
                        background: chatMode === m ? (dark ? "#3a3226" : "#fff") : "transparent",
                        color: chatMode === m ? T.ink : T.ink3,
                        boxShadow: chatMode === m && !dark ? "0 1px 4px rgba(30,30,40,.12)" : "none" }}>{tr(m)}</span>
                    ))}
                  </div>
                  <div style={{ flex: 1 }} />
                  <div style={{ position: "relative" }}>
                    <span onClick={e => { e.stopPropagation(); setAgentMenu(v => !v); }} style={{ fontSize: 12.5, padding: "6px 13px", borderRadius: 999,
                      background: T.chipBg, border: T.chipBd, color: T.ink2, cursor: "pointer", display: "flex", alignItems: "center", gap: 6 }}>
                      <span style={{ width: 6, height: 6, borderRadius: "50%", background: T.acc }} />{tr(chatAgent)} ▾
                    </span>
                    {agentMenu && (
                      <div onClick={e => e.stopPropagation()} style={{ ...T.card, position: "absolute", bottom: 40, right: 0, width: 190, borderRadius: 14, padding: 6, zIndex: 30 }}>
                        {agents.map(([n, 役, on]) => (
                          <div key={n} onClick={() => { setChatAgent(`${n} · ${役}`); setAgentMenu(false); }} style={{ display: "flex", alignItems: "center", gap: 9,
                            padding: "8px 9px", borderRadius: 9, fontSize: 12.5, cursor: "pointer", color: chatAgent.startsWith(n) ? T.ink : T.ink2,
                            background: chatAgent.startsWith(n) ? T.activeBg : "transparent" }}>
                            <span style={{ width: 7, height: 7, borderRadius: "50%", background: on ? T.acc : (dark ? "#4a4238" : "#c9c9cf"), flex: "0 0 auto" }} />
                            {n} · {tr(役)}<span style={{ marginLeft: "auto", fontSize: 10.5, color: T.ink3 }}>{on ? tr("在线") : tr("离线")}</span>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                  <span onClick={() => ping(tr("语音输入（演示）"))} style={{ width: 30, height: 30, borderRadius: 9, display: "flex", alignItems: "center", justifyContent: "center",
                    background: T.chipBg, border: T.chipBd, cursor: "pointer" }}>
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke={T.ink2} strokeWidth="1.8"><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" /></svg>
                  </span>
                  <span onClick={() => setChatView("chat")} style={{ width: 34, height: 34, borderRadius: "50%", display: "flex", alignItems: "center", justifyContent: "center",
                    background: T.grad, cursor: "pointer" }}>
                    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="#fff" strokeWidth="2.2"><path d="M12 19V5M6 11l6-6 6 6" /></svg>
                  </span>
                </div>
                <div style={{ borderTop: T.rowLine, marginTop: 13, paddingTop: 10, display: "flex", alignItems: "center", gap: 10, fontSize: 12, color: T.ink3 }}>
                  <span onClick={() => ping(tr("关联台账/项目（演示）"))} style={{ cursor: "pointer", display: "flex", alignItems: "center", gap: 5 }}>
                    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke={T.ink3} strokeWidth="1.8"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z" /></svg>{tr("关联台账 ▾")}
                  </span>
                  <span onClick={() => ping(tr("办事确认模式（演示）"))} style={{ cursor: "pointer", display: "flex", alignItems: "center", gap: 5 }}>
                    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke={T.ink3} strokeWidth="1.8"><path d="M12 2 4 6v6c0 5 3.5 8.5 8 10 4.5-1.5 8-5 8-10V6Z" /></svg>{tr("需确认再办 ▾")}
                  </span>
                  <span onClick={() => ping(tr("丝滑翻译：中英互译整段照翻（演示）"))} style={{ cursor: "pointer", display: "flex", alignItems: "center", gap: 5 }}>
                    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke={T.ink3} strokeWidth="1.8"><path d="M4 5h8M8 3v2M6 5c0 4 3 7 6 8M10 5c0 4-3 7-6 8" /><path d="m13 20 4-9 4 9M14.5 17h5" /></svg>{tr("翻译")}
                  </span>
                  <div style={{ flex: 1 }} />
                  <span onClick={() => setPage("我的积分")} style={{ cursor: "pointer" }}>{tr("⚡ 积分 18,420")}</span>
                </div>
              </div>
              <div style={{ width: "min(620px, 94%)", animation: "qkUp .55s .4s ease both" }}>
                <div style={{ fontSize: 12, color: T.ink3, margin: "0 4px 10px" }}>{tr("试试这些")}</div>
                {[["📋", "给我来份今天的经营晨报"], ["🗂", "整理一下本周的台账和待办"], ["📄", "给 Brightwave Trading 出一份 标品报价"], ["⚡", "同时安排：Aria 出报价 · Iris 发跟进 · Atlas 更新台账"], ["☕", "让 Iris 帮我点杯咖啡（演示彩蛋）"]].map((s, i) => (
                  <div key={i} onClick={() => setChatView("chat")} style={{ display: "flex", alignItems: "center", gap: 12, padding: "11px 14px",
                    borderRadius: 14, cursor: "pointer", fontSize: 13.5, color: T.body, border: "1px solid transparent" }}
                    onMouseEnter={e => (e.currentTarget.style.background = T.hoverBg)}
                    onMouseLeave={e => (e.currentTarget.style.background = "transparent")}>
                    <span style={{ width: 30, height: 30, borderRadius: 9, background: T.chipBg, border: T.chipBd, display: "flex", alignItems: "center", justifyContent: "center" }}><ToolIcon e={s[0]} size={14} /></span>
                    {tr(s[1])}
                  </div>
                ))}
              </div>
            </div>
            )}
          </div>
        );
      }
      case "台账中心": return (<>
        <div onClick={() => ping(tr("在飞书中打开台账目录（演示）"))} style={{ ...T.card, borderRadius: 14, padding: "11px 16px",
          display: "flex", gap: 10, alignItems: "center", fontSize: 12.5, cursor: "pointer",
          animation: "qkUp .5s .14s ease both" }}>
          <span>🔗</span>
          <span style={{ flex: 1, color: T.body }}>{tr("AI 干的每件活都自动落进台账，消息里带蓝链一点直达——数据永远有账可查 · 共 20 张")}</span>
          <span style={{ color: T.acc, flex: "0 0 auto" }}>{tr("在飞书打开全部 →")}</span>
        </div>
        <Section grow title={tr("全部台账")} extra={<Btn2 onClick={() => ping(tr("新建台账（演示）"))}>{tr("新建台账")}</Btn2>}>
          {([["报价单台账", "126 条", "09:32 Aria 更新"], ["合同台账", "38 条", "昨天 Aria 更新"],
            ["客户跟进台账", "214 条", "08:57 Iris 更新"], ["客户拜访台账", "56 条", "昨天 Iris 更新"],
            ["项目进度台账", "12 条", "08:30 Nova 更新"], ["销售订单台账", "342 条", "今天自动同步"],
            ["市场观察台账", "27 条", "本周 Atlas 更新"], ["审批记录", "33 条", "10:05 更新"],
            ["客户画像台账", "47 条", "昨天 Iris 更新"], ["员工权限台账", "4 条", "上周更新"],
            ["协议价台账", "38 条", "上周 Aria 更新"], ["库存快照台账", "89 条", "今天自动同步"],
            ["产品目录台账", "156 条", "上月更新"], ["线索池台账", "63 条", "昨天 Iris 更新"],
            ["售后记录台账", "21 条", "本周 Ann 更新"], ["晨报归档", "182 条", "今早 Atlas 更新"],
            ["周报归档", "26 条", "周一 Atlas 更新"], ["财务报表台账", "12 条", "本月 Atlas 更新"],
            ["简历库台账", "18 条", "上周 Nova 更新"], ["团队资产台账", "34 条", "昨天更新"]] as Array<[string, string, string]>).map((r, i) => (
            <Row2 key={i} i={i} onClick={() => ping(`${tr("在飞书打开")}「${tr(r[0])}」${tr("（演示）")}`)}>
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke={T.acc} strokeWidth="1.8" style={{ flex: "0 0 auto" }}><rect x="3" y="4" width="18" height="16" rx="3" /><path d="M3 9h18M9 9v11" /></svg>
              <span style={{ flex: 1, fontWeight: 600 }}>{tr(r[0])}</span>
              <span style={{ width: 64, color: T.ink3, fontSize: 12, flex: "0 0 auto" }}>{tr(r[1])}</span>
              <span style={{ width: 130, color: T.ink3, fontSize: 12, flex: "0 0 auto" }}>{tr(r[2])}</span>
              <span style={{ color: T.acc, fontSize: 12, flex: "0 0 auto" }}>{tr("打开 ↗")}</span>
            </Row2>
          ))}
        </Section>
      </>);
      case "销售协作": return (<>
        <Tools items={[["🧾", "出报价单"], ["📑", "写合同"], ["📽", "做 PPT"], ["🖼", "产品图 / 海报"], ["💬", "销售话术"], ["🧩", "产品组合"], ["🔎", "查产品查价"]]} />
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: 14 }}>
          {[["新客户开发 · Brightwave Trading", 4, 7, "跟进中 · 第 4 步「上门拜访」"], ["项目交付 · 范例商贸", 2, 7, "进行中 · 第 2 步「需求澄清」"]].map((f: any, i) => (
            <div key={f[0]} onClick={() => ping(`${tr("打开流程")}「${tr(f[0])}」${tr("（演示）")}`)} style={{ ...T.card, borderRadius: 18, padding: "14px 16px", cursor: "pointer",
              animation: `qkUp .5s ${(0.22 + i * 0.08).toFixed(2)}s ease both` }}>
              <div style={{ display: "flex", justifyContent: "space-between", fontSize: 13 }}>
                <span style={{ fontWeight: 600 }}>{tr(f[0])}</span><span style={{ color: T.ink3, fontSize: 11.5 }}>SOP {f[1]}/{f[2]}</span>
              </div>
              <div style={{ height: 5, borderRadius: 3, background: dark ? "#2e2820" : "#ececef", overflow: "hidden", margin: "9px 0 7px" }}>
                <div style={{ width: `${(f[1] / f[2]) * 100}%`, height: "100%", borderRadius: 3, background: T.grad }} />
              </div>
              <div style={{ fontSize: 11.5, color: T.ink3 }}>{tr(f[3])}</div>
            </div>
          ))}
        </div>
        <Section grow title={tr("报价与合同")} extra={<><Btn2>{tr("筛选")}</Btn2><Btn2 primary>{tr("新建报价")}</Btn2></>}>
          {[["Brightwave Trading", "标品 12 款报价", "¥8.4万", "待老板过目", "y"], ["范例商贸", "合同草案", "¥12.6万", "待审", "n"], ["Grand Plaza", "标品 6 款报价", "¥3.2万", "已发客户", "g"], ["Harbor Mart", "组合方案", "¥15.8万", "成交", "g"]].map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 90, fontWeight: 600, flex: "0 0 auto" }}>{tr(r[0])}</span>
              <span style={{ flex: 1, color: T.body }}>{tr(r[1])}</span>
              <span style={{ width: 70, color: T.ink2, flex: "0 0 auto" }}>{tr(r[2])}</span>
              <Badge c={r[4]}>{tr(r[3])}</Badge>
            </Row2>
          ))}
        </Section>
      </>);
      case "客户管家": return (<>
        <Tools items={[["✉️", "跟进邮件"], ["📝", "记线索"], ["📊", "客户分析"], ["📅", "安排拜访"], ["👑", "VIP 关怀"], ["⏰", "跟进缺口"], ["🤖", "客服接待记录"]]} />
        <Section title={tr("网页客服 · Ann 对外接待中")} extra={<Btn2 onClick={() => ping(tr("打开对外客服页（演示）"))}>{tr("打开对外页面")}</Btn2>}>
          <div style={{ display: "flex", gap: 22, flexWrap: "wrap", paddingTop: 2, fontSize: 12.5 }}>
            {[["今日接待", "12 位访客"], ["新留资线索", "3 条 · 已转 Iris 跟进"], ["对客知识库", "5 篇 · 无内部信息"], ["营业状态", "接待中"]].map((k, i) => (
              <div key={k[0]} style={{ animation: `qkUp .4s ${(0.2 + i * 0.05).toFixed(2)}s ease both` }}>
                <div style={{ color: T.ink3, fontSize: 11.5 }}>{tr(k[0])}</div>
                <div style={{ fontWeight: 600, marginTop: 3 }}>{tr(k[1])}</div>
              </div>
            ))}
          </div>
        </Section>
        <Section title={tr("今日拜访 · 同步飞书日历")} extra={<Btn2>{tr("拜访台账")}</Btn2>}>
          {[["10:30", "Brightwave Trading · 采购部 Mia Foster", "复购意向沟通", "g"], ["15:00", "Harbor Store · 店长 Chloe Ward", "新线索首访", "y"]].map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 44, color: T.ink3, fontSize: 12, flex: "0 0 auto" }}>{tr(r[0])}</span>
              <span style={{ width: 170, fontWeight: 600, flex: "0 0 auto" }}>{tr(r[1])}</span>
              <span style={{ flex: 1, color: T.ink2, fontSize: 12.5 }}>{tr(r[2])}</span>
              <Badge c={r[3]}>{r[3] === "g" ? tr("已确认") : tr("待确认")}</Badge>
            </Row2>
          ))}
        </Section>
        <Section grow title={tr("客户画像")} extra={<Btn2 primary>{tr("录入客户")}</Btn2>}>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(200px, 1fr))", gap: 14 }}>
            {[["Brightwave Trading", "A 级 · 连锁", "昨天回访 · 意向复购"], ["范例商贸", "A 级 · 连锁", "合同推进中"], ["Grand Plaza", "B 级 · 单体", "上周成交 ¥3.2万"], ["Harbor Mart", "A 级 · 连锁", "本月成交 ¥15.8万"], ["Westline Distribution", "B 级 · 分销", "30 天未联系 · 待激活"], ["Harbor Store", "C 级 · 单体", "新线索 · 待跟进"]].map((c, i) => (
              <div key={c[0]} onClick={() => ping(`${tr("打开客户")}「${tr(c[0])}」${tr("画像（演示）")}`)} style={{ ...T.card, borderRadius: 16, padding: "14px 16px", cursor: "pointer",
                animation: `qkUp .45s ${(0.24 + i * 0.06).toFixed(2)}s ease both` }}>
                <div style={{ fontWeight: 600, fontSize: 14 }}>{tr(c[0])}</div>
                <div style={{ fontSize: 12, color: T.acc, margin: "4px 0" }}>{tr(c[1])}</div>
                <div style={{ fontSize: 12, color: T.ink3 }}>{tr(c[2])}</div>
              </div>
            ))}
          </div>
        </Section>
      </>);
      case "知识库": return (<>
        <Tools items={[["📤", "上传资料"], ["🧭", "建库向导"], ["🔬", "深度研究"], ["🧪", "知识库自测 · 命中率"], ["🧠", "整理记忆"], ["🗑", "清空换新"]]} />
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          {["全部", "对外", "内部", "机密"].map(tb => (
            <span key={tb} onClick={() => setKbTab(tb)} style={{ fontSize: 12.5, padding: "6px 16px", borderRadius: 999, cursor: "pointer",
              background: kbTab === tb ? (dark ? T.grad : "#1c1c22") : T.chipBg,
              color: kbTab === tb ? "#fff" : T.ink2, border: kbTab === tb ? "1px solid transparent" : T.chipBd }}>{tr(tb)}</span>
          ))}
          <span style={{ fontSize: 11.5, color: T.ink3, marginLeft: 8 }}>{tr("对外/内部分级控制谁能问到 · 机密 AI 永远检索不到、只留档")}</span>
        </div>
        <div style={{ ...T.card, borderRadius: 14, padding: "12px 16px", display: "flex", gap: 12, alignItems: "center",
          fontSize: 12.5, animation: "qkUp .5s .18s ease both" }}>
          <span style={{ fontWeight: 700, flex: "0 0 auto" }}>{tr("经验沉淀引擎")}</span>
          <Badge c="g">{tr("自动沉淀 已开")}</Badge>
          <span style={{ flex: 1, color: T.ink2 }}>{tr("本周从对话/群聊/研究里提炼 12 条经验 · 10 条自动吸收 · 2 条拿不准待您拍板（见下方收件箱）")}</span>
          <Btn2 onClick={() => ping(tr("过一遍待拍板沉淀（演示）"))}>{tr("过一遍")}</Btn2>
          <Btn2 primary onClick={() => ping(tr("已触发能力进化：吸收的经验融入 AI 团队（演示）"))}>{tr("立即进化")}</Btn2>
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 14 }}>
          <Section title={tr("待确认收件箱")} extra={<Btn2>{tr("过一遍")}</Btn2>}>
            {[["飞书群聊沉淀 · 示例折扣口径", "y"], ["深度研究 · 连锁门店拓展打法", "y"]].map((r, i) => (
              <Row2 key={i} i={i}>
                <span style={{ flex: 1, color: T.body, fontSize: 12.5 }}>{tr(r[0])}</span>
                <Btn2 onClick={() => ping(tr("已吸收进知识库（演示）"))}>{tr("吸收")}</Btn2>
                <Btn2 onClick={() => ping(tr("已拒收（演示）"))}>{tr("拒收")}</Btn2>
              </Row2>
            ))}
          </Section>
          <Section title={tr("经验主题页")} extra={<Btn2>{tr("全部主题")}</Btn2>}>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", paddingTop: 4 }}>
              {["连锁客户打法", "标品报价口径", "售后与退换", "渠道政策要点"].map((tpc, i) => (
                <span key={tpc} onClick={() => ping(`${tr("打开主题")}「${tr(tpc)}」${tr("（演示）")}`)} style={{ fontSize: 12, padding: "7px 14px", borderRadius: 999,
                  background: T.chipBg, border: T.chipBd, color: T.ink2, cursor: "pointer",
                  animation: `qkUp .4s ${(0.3 + i * 0.05).toFixed(2)}s ease both` }}>{tr(tpc)}</span>
              ))}
            </div>
          </Section>
        </div>
        <Section title={tr("价格红线 · 只增不能弱")} extra={<Btn2 onClick={() => ping(tr("已重新扫一遍全部资料与品类（演示）"))}>{tr("重新扫一遍")}</Btn2>}>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            {["受管制类", "敏感品类", "管制品类"].map((tpc, i) => (
              <span key={tpc} title={tr("系统默认锁定 · 不可移除")} style={{ fontSize: 12, fontWeight: 700, padding: "7px 15px", borderRadius: 999,
                background: "rgba(220,53,40,.14)", border: "1.5px solid rgba(220,53,40,.6)", color: "#d63a2a",
                animation: `qkUp .4s ${(0.18 + i * 0.04).toFixed(2)}s ease both` }}>🔒 {tr(tpc)}</span>
            ))}
            <span style={{ fontSize: 12, fontWeight: 600, padding: "7px 14px", borderRadius: 999, background: "rgba(220,53,40,.08)",
              border: "1.5px dashed rgba(220,53,40,.45)", color: "#d63a2a" }}>{tr("冷链专供类 ")}<span onClick={() => ping(tr("企业自加品类可移除（演示）"))} style={{ cursor: "pointer", opacity: .7 }}>×</span></span>
          </div>
          <div style={{ display: "flex", gap: 10, alignItems: "center", marginTop: 12 }}>
            <div onClick={() => ping(tr("输入品类名，回车加入红线（演示）"))} style={{ flex: 1, padding: "9px 16px", borderRadius: 999,
              background: T.chipBg, border: T.chipBd, color: T.ink3, fontSize: 12.5, cursor: "text" }}>{tr("添加敏感品类（回车加入红线）")}</div>
            <Btn2 primary onClick={() => ping(tr("已加入红线（演示）"))}>{tr("加入红线")}</Btn2>
            <Btn2 onClick={() => ping(tr("上传清单，AI 自动识别需保护的品类（演示）"))}>{tr("📄 传清单识别")}</Btn2>
          </div>
          <div style={{ marginTop: 12, padding: "10px 14px", borderRadius: 12, background: T.chipBg, border: T.chipBd }}>
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12.5 }}>
              <span style={{ fontWeight: 600 }}>{tr("红线覆盖体检 · 按你自己的品类核对")}</span>
              <span style={{ color: T.badge.g[1] }}>{tr("✓ 已对照库内全部品类 · 均在保护中")}</span>
            </div>
          </div>
          <div style={{ fontSize: 11.5, color: T.ink3, marginTop: 10 }}>{tr("系统默认锁定品类不可移除，加入后任何场合 0 价 + 合规提示（含老板）· 大额价需审批 · 身份证仅打码存储")}</div>
        </Section>
        <Section title={tr("研究报告 · 深度研究产出")} extra={<Btn2 onClick={() => ping(tr("发起深度研究（演示）"))}>{tr("新研究")}</Btn2>}>
          {[["连锁门店拓展打法", "已完成 · 引用出处 12 处 · 可一键沉淀进知识库", "g", "查看"], ["区域市场竞争格局", "研究中 · 已拆 6 个子问题 · 进度 60%", "y", "进度"]].map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 150, fontWeight: 600, flex: "0 0 auto" }}>{tr(r[0])}</span>
              <span style={{ flex: 1, color: T.ink2, fontSize: 12.5 }}>{tr(r[1])}</span>
              <Badge c={r[2]}>{r[2] === "g" ? tr("已完成") : tr("研究中")}</Badge>
              <Btn2 onClick={() => ping(`「${tr(r[0])}」${tr(r[3])}${tr("（演示）")}`)}>{tr(r[3])}</Btn2>
            </Row2>
          ))}
        </Section>
        <Section title={tr("团队资产 · 好东西全团队复用")} extra={<Btn2>{tr("全部资产")}</Btn2>}>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", paddingTop: 2 }}>
            {[["🧾", "连锁客户报价模板"], ["📑", "标品合作方案模板"], ["💬", "开场破冰话术包"], ["📈", "月度汇报 PPT 框架"]].map((a, i) => (
              <span key={a[1]} onClick={() => ping(`${tr("复用")}「${tr(a[1])}」${tr("（演示）")}`)} style={{ fontSize: 12, padding: "7px 14px", borderRadius: 999,
                background: T.chipBg, border: T.chipBd, color: T.ink2, cursor: "pointer",
                animation: `qkUp .4s ${(0.26 + i * 0.05).toFixed(2)}s ease both` }}>{a[0]} {tr(a[1])}</span>
            ))}
          </div>
        </Section>
        <Section grow title={tr("资料库 · 自测 98 分")} extra={<><Btn2>{tr("保留时长")}</Btn2><Btn2 primary>{tr("上传资料")}</Btn2></>}>
          {(() => {
            const DOCS: Array<[string, string, string, string, string]> = [
              ["产品手册 2026 版", "产品资料", "对外", "已入库 · 检索正常", "g"],
              ["产品资质扫描件.pdf", "资质", "机密", "OCR 已识别 · 仅留档", "g"],
              ["销售话术合集", "销售", "内部", "已入库", "g"],
              ["渠道政策 Q3", "政策", "机密", "沉淀审核中", "y"],
              ["竞品对比表", "市场", "内部", "已入库", "g"],
              ["新员工培训包", "培训", "内部", "待自测", "n"],
              ["公司介绍与资质", "公司", "对外", "已入库", "g"],
              ["配送与售后说明", "服务", "对外", "已入库", "g"],
              ["供应商协议模板", "法务", "机密", "仅留档", "n"],
              ["2025 年度复盘", "经营", "内部", "已入库", "g"],
            ].filter(r => kbTab === "全部" || r[2] === kbTab) as Array<[string, string, string, string, string]>;
            const slideKb = (dx: number) => document.getElementById("qkKbScroll")?.scrollBy({ left: dx, behavior: "smooth" });
            return (
              <div style={{ position: "relative" }}>
                <div id="qkKbScroll" style={{ display: "flex", gap: 15, overflowX: "auto", scrollSnapType: "x mandatory",
                  padding: "6px 42px 14px", scrollbarWidth: "none" }}>
                  {DOCS.map((r, i) => (
                    <div key={r[0]} onClick={() => ping(`${tr("打开")}「${tr(r[0])}」${tr("（演示）")}`)} style={{ ...T.card, flex: "0 0 auto", width: 225,
                      borderRadius: 22, padding: "20px 19px", cursor: "pointer", scrollSnapAlign: "start",
                      transition: "transform .2s ease",
                      animation: `qkUp .45s ${(0.1 + Math.min(i, 6) * 0.05).toFixed(2)}s ease both` }}
                      onMouseEnter={ev => { ev.currentTarget.style.transform = "translateY(-4px)"; }}
                      onMouseLeave={ev => { ev.currentTarget.style.transform = "none"; }}>
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                        <div style={{ width: 38, height: 38, borderRadius: 12, background: T.accSoft, display: "flex", alignItems: "center", justifyContent: "center" }}>
                          <ToolIcon e="📄" size={17} />
                        </div>
                        <span style={{ fontSize: 11, padding: "3px 11px", borderRadius: 999,
                          background: r[2] === "机密" ? "rgba(224,90,70,.1)" : T.chipBg,
                          color: r[2] === "机密" ? "#e0685a" : T.ink2,
                          border: r[2] === "机密" ? "1px solid rgba(224,90,70,.3)" : T.chipBd }}>{tr(r[2])}</span>
                      </div>
                      <div style={{ fontWeight: 700, fontSize: 14.5, marginTop: 13, minHeight: 40, lineHeight: 1.4 }}>{tr(r[0])}</div>
                      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                        <span style={{ fontSize: 11.5, color: T.ink3, flex: 1 }}>{tr(r[1])}</span>
                        <Badge c={r[4]}>{tr(r[3])}</Badge>
                      </div>
                    </div>
                  ))}
                </div>
                <span onClick={() => slideKb(-500)} style={{ ...glassPill, position: "absolute", left: -6, top: "46%", transform: "translateY(-50%)",
                  width: 34, height: 34, borderRadius: "50%", display: "flex", alignItems: "center", justifyContent: "center",
                  cursor: "pointer", fontSize: 15, color: T.ink2, zIndex: 5 }}>‹</span>
                <span onClick={() => slideKb(500)} style={{ ...glassPill, position: "absolute", right: -6, top: "46%", transform: "translateY(-50%)",
                  width: 34, height: 34, borderRadius: "50%", display: "flex", alignItems: "center", justifyContent: "center",
                  cursor: "pointer", fontSize: 15, color: T.ink2, zIndex: 5 }}>›</span>
                <style>{"#qkKbScroll::-webkit-scrollbar{display:none}"}</style>
              </div>
            );
          })()}
          <div style={{ fontSize: 11.5, color: T.ink3, paddingTop: 10 }}>{tr("支持 PDF / Word / PPT / Excel / 文本 · zip 压缩包整包导入 · 扫描件自动识别文字 · 删除的资料 30 天内可捞回")}</div>
        </Section>
      </>);
      case "简历筛选": return (<>
        <Tools items={[["📤", "上传简历"], ["🗂", "岗位模板"], ["⚙️", "筛选标准"]]} />
        <Section grow title={tr("候选人 · 销售代表岗")} extra={<><Btn2>{tr("换岗位 ▾")}</Btn2><Btn2 primary>{tr("批量筛选")}</Btn2></>}>
          {[["Jack Turner", "销售代表 · 5 年连锁零售经验", "92 分 · 建议面试", "g"], ["Chloe Ward", "销售代表 · 3 年零售渠道", "85 分 · 建议面试", "g"], ["Owen Hughes", "销售代表 · 无行业经验", "58 分 · 谨慎考虑", "y"]].map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 34, height: 34, borderRadius: "50%", background: T.accSoft, color: T.acc, display: "flex", alignItems: "center", justifyContent: "center", fontSize: 13, fontWeight: 700, flex: "0 0 auto" }}>{r[0][0]}</span>
              <span style={{ width: 56, fontWeight: 600, flex: "0 0 auto" }}>{tr(r[0])}</span>
              <span style={{ flex: 1, color: T.ink2, fontSize: 12.5 }}>{tr(r[1])}</span>
              <Badge c={r[3]}>{tr(r[2])}</Badge>
            </Row2>
          ))}
        </Section>
      </>);
      case "员工与权限": return (<>
        <Section title={tr("企业邀请码")} extra={<><Btn2 onClick={() => ping(tr("已换新码，旧码即刻失效（演示）"))}>{tr("换新码")}</Btn2><Btn2 primary onClick={() => ping(tr("邀请码已复制（演示）"))}>{tr("复制发给员工")}</Btn2></>}>
          <div style={{ display: "flex", alignItems: "center", gap: 14, paddingTop: 2 }}>
            <span style={{ fontSize: 24, fontWeight: 700, letterSpacing: 5, color: T.acc, fontFamily: "monospace" }}>QK-7F3K9A</span>
            <span style={{ fontSize: 12, color: T.ink3, flex: 1 }}>{tr("员工注册时选「凭邀请码加入」填此码 · 注册后在下方名单里等你审批分配权限")}</span>
          </div>
        </Section>
        <Section title={tr("权限开关")} extra={<Btn2 onClick={() => ping(tr("权限说明文档（演示）"))}>{tr("说明")}</Btn2>}>
          {([["权限管控", "按角色控制每人可用的 AI 能力"],
            ["员工聊天边界", "老板自由对话，员工专注工作、不闲聊"],
            ["子助手协作", "遇到复杂任务时，AI 同事自动拆分并行处理、加快出结果"],
            ["输出审查员", "回复发出前多一轮 AI 质检（更稳但稍慢、多一次调用；客服恒开不受此开关影响）"],
            ["高危操作管控", "批量对外触达等高风险动作只允许老板/经理执行（需先开权限管控并绑定员工）"]] as Array<[string, string]>).map((r, i) => (
            <div key={r[0]} style={{ display: "flex", alignItems: "center", gap: 14, padding: "12px 6px",
              borderTop: i ? T.rowLine : "none", animation: `qkUp .4s ${(0.24 + i * 0.06).toFixed(2)}s ease both` }}>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13.5, fontWeight: 600 }}>
                  {tr(r[0])}
                  <Badge c={permsOn[r[0]] ? "g" : "n"}>{permsOn[r[0]] ? tr("已开") : tr("已关")}</Badge>
                </div>
                <div style={{ fontSize: 12, color: T.ink3, marginTop: 4 }}>{tr(r[1])}</div>
              </div>
              <span onClick={() => { setPermsOn(v => ({ ...v, [r[0]]: !v[r[0]] })); ping(`「${tr(r[0])}」${permsOn[r[0]] ? tr("已关闭") : tr("已开启")}${tr("（演示）")}`); }}
                style={{ width: 40, height: 22, borderRadius: 999, cursor: "pointer", position: "relative", flex: "0 0 auto",
                  background: permsOn[r[0]] ? T.acc : (dark ? "#3a332a" : "#d9d9de"), transition: "background .2s" }}>
                <span style={{ position: "absolute", top: 3, left: permsOn[r[0]] ? 21 : 3, width: 16, height: 16, borderRadius: "50%", background: "#fff", transition: "left .2s" }} />
              </span>
            </div>
          ))}
        </Section>
        <Section title={tr("AI 同事管理")} extra={<Btn2 onClick={() => ping(tr("AI 同事状态报告（演示）"))}>{tr("状态报告")}</Btn2>}>
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap", paddingTop: 2 }}>
            {[["Nova", "中控"], ["Aria", "销售"], ["Iris", "客户"], ["Atlas", "经营"], ["Ann", "客服"], ["Esther", "私人秘书"]].map(([n, d], i) => (
              <div key={n} style={{ display: "flex", alignItems: "center", gap: 9, padding: "8px 12px", borderRadius: 13,
                background: T.chipBg, border: T.chipBd, fontSize: 12.5,
                animation: `qkUp .4s ${(0.2 + i * 0.05).toFixed(2)}s ease both` }}>
                <span style={{ width: 22, height: 22, borderRadius: "50%", background: T.accSoft, color: T.acc, display: "flex", alignItems: "center", justifyContent: "center", fontSize: 10.5, fontWeight: 700 }}>{n[0]}</span>
                <span style={{ color: agentsOn[n] ? T.ink : T.ink3 }}>{n} · {tr(d)}</span>
                <span onClick={() => { setAgentsOn(v => ({ ...v, [n]: !v[n] })); ping(`${n} ${agentsOn[n] ? tr("已停用") : tr("已启用")}${tr("（演示）")}`); }}
                  style={{ width: 30, height: 17, borderRadius: 999, cursor: "pointer", position: "relative",
                    background: agentsOn[n] ? T.acc : (dark ? "#3a332a" : "#d9d9de"), transition: "background .2s" }}>
                  <span style={{ position: "absolute", top: 2, left: agentsOn[n] ? 15 : 2, width: 13, height: 13, borderRadius: "50%", background: "#fff", transition: "left .2s" }} />
                </span>
              </div>
            ))}
          </div>
        </Section>
        <Section grow title={tr("团队成员")} extra={<><Btn2 onClick={() => ping(tr("权限总开关（演示）"))}>{tr("权限开关")}</Btn2><Btn2 primary>{tr("邀请员工")}</Btn2></>}>
          {[["老板", "boss · 全部权限", "已绑飞书", "g"], ["Ethan Clarke", "经理 · 经营+项目", "已绑飞书", "g"], ["Lucas Grant", "客服 · 只读", "未绑定", "n"], ["Olivia Hayes", "销售", "待审批", "y"]].map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 34, height: 34, borderRadius: "50%", background: T.accSoft, color: T.acc, display: "flex", alignItems: "center", justifyContent: "center", fontSize: 13, fontWeight: 700, flex: "0 0 auto" }}>{r[0][0]}</span>
              <span style={{ width: 70, fontWeight: 600, flex: "0 0 auto" }}>{tr(r[0])}</span>
              <span style={{ flex: 1, color: T.ink2, fontSize: 12.5 }}>{tr(r[1])}</span>
              {r[2] === "未绑定" && <Btn2 onClick={() => ping(tr("绑定码已复制，发给任意 AI 同事即绑定（演示）"))}>{tr("去绑定")}</Btn2>}
              <Badge c={r[3]}>{tr(r[2])}</Badge>
              <span onClick={e => { e.stopPropagation(); ping(`${tr("调整")}「${tr(r[0])}」${tr("权限（演示）")}`); }} style={{ fontSize: 12, color: T.ink3, cursor: "pointer", flex: "0 0 auto" }}>{tr("权限 ▾")}</span>
            </Row2>
          ))}
          <div style={{ fontSize: 11.5, color: T.ink3, paddingTop: 10 }}>{tr("员工登录后只看到自己权限内的页面与数据 · 经营数据仅老板/经理可见 · 权限即时生效")}</div>
        </Section>
      </>);
      case "行为监控": return (<>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))", gap: 14 }}>
          {[["今日团队活跃", "4 人", "全员在岗"], ["AI 派单", "32 件", "报价 9 · 跟进 14 · 台账 9"], ["权限拦截", "1 次", "已按权限口径处理"]].map((k, i) => (
            <div key={k[0]} onClick={() => ping(`「${tr(k[0])}」${tr("明细（演示）")}`)} style={{ ...T.card, borderRadius: 18, padding: "14px 16px", cursor: "pointer",
              animation: `qkUp .5s ${(0.16 + i * 0.07).toFixed(2)}s ease both` }}>
              <div style={{ fontSize: 12, color: T.ink3 }}>{tr(k[0])}</div>
              <div style={{ fontSize: 21, fontWeight: 700, margin: "5px 0 3px" }}>{tr(k[1])}</div>
              <div style={{ fontSize: 11.5, color: T.ink3 }}>{tr(k[2])}</div>
            </div>
          ))}
        </div>
        <Section title={tr("团队效能 · 本月积分消耗")} extra={<Btn2>{tr("按 AI 同事看")}</Btn2>}>
          {[["Ethan Clarke", "经理", 6420, 42], ["老板", "boss", 4980, 33], ["Lucas Grant", "客服", 2110, 14], ["Olivia Hayes", "销售", 1680, 11]].map((r: any, i) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 56, fontWeight: 600, flex: "0 0 auto" }}>{tr(r[0])}</span>
              <span style={{ width: 44, color: T.ink3, fontSize: 12, flex: "0 0 auto" }}>{tr(r[1])}</span>
              <div style={{ flex: 1, height: 6, borderRadius: 3, background: dark ? "#2e2820" : "#ececef", overflow: "hidden" }}>
                <div style={{ width: `${r[3]}%`, height: "100%", borderRadius: 3, background: T.grad }} />
              </div>
              <span style={{ width: 86, textAlign: "right", color: T.ink2, fontSize: 12.5, flex: "0 0 auto" }}>{r[2].toLocaleString()}{tr(" 积分")}</span>
            </Row2>
          ))}
        </Section>
        <Section grow title={tr("行为监控（仅老板可见）")} extra={<Btn2>{tr("全部标记已读")}</Btn2>}>
          {[["10:02", "系统", "今日无越权/异常操作", "正常", "g"], ["09:44", "Olivia Hayes", "尝试查看经营数据 · 已按权限拦截", "已拦截", "y"], ["昨天", "系统", "凌晨备份完成 · 数据完整", "正常", "g"], ["长期", "系统", "全部操作留痕 · 账目链完整不可篡改", "已验证", "g"]].map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 44, color: T.ink3, fontSize: 12, flex: "0 0 auto" }}>{tr(r[0])}</span>
              <span style={{ width: 44, fontWeight: 600, flex: "0 0 auto" }}>{tr(r[1])}</span>
              <span style={{ flex: 1, color: T.body }}>{tr(r[2])}</span>
              <Badge c={r[4]}>{tr(r[3])}</Badge>
              {r[4] === "y" && <span onClick={e => { e.stopPropagation(); ping(tr("申诉已提交老板复核（演示）")); }} style={{ fontSize: 12, color: T.ink3, cursor: "pointer", flex: "0 0 auto" }}>{tr("申诉")}</span>}
            </Row2>
          ))}
        </Section>
      </>);
      case "我的积分": return (<>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))", gap: 14 }}>
          {/* 计费只按积分：三格全是积分口径 */}
          {[["积分余额", "18,420", "约剩 61% · 低于 2000 会提醒", "充值"], ["近 30 天用掉", "8,420", "只按积分消耗 · 用多少扣多少", "明细"], ["约可用", "约 40 天", "按近 30 天用量估算", "看用量"]].map((k, i) => (
            <div key={k[0]} style={{ ...T.card, borderRadius: 20, padding: "16px 18px",
              animation: `qkUp .5s ${(0.16 + i * 0.08).toFixed(2)}s ease both` }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <span style={{ fontSize: 12, color: T.ink3 }}>{tr(k[0])}</span>
                <Btn2 onClick={() => ping(`「${tr(k[3])}」${tr("（演示）")}`)}>{tr(k[3])}</Btn2>
              </div>
              <div style={{ fontSize: 22, fontWeight: 700, margin: "4px 0 4px" }}>{tr(k[1])}</div>
              <div style={{ fontSize: 11.5, color: T.ink3 }}>{tr(k[2])}</div>
            </div>
          ))}
        </div>
        <Section title={tr("激活码")} extra={null}>
          <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
            <div onClick={() => ping(tr("输入激活码（演示）"))} style={{ flex: 1, padding: "10px 16px", borderRadius: 999, background: T.chipBg, border: T.chipBd, color: T.ink3, fontSize: 13, cursor: "text" }}>{tr("输入 CDK 激活码，立即到账积分…")}</div>
            <Btn2 primary onClick={() => ping(tr("兑换成功示意（演示）"))}>{tr("兑换")}</Btn2>
          </div>
        </Section>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 14 }}>
          <Section title={tr("积分明细")} extra={<Btn2>{tr("全部流水")}</Btn2>}>
            {[["今天", "AI 办件 · 报价 3 / 跟进 6", "-420"], ["昨天", "AI 办件 · 晨报 / 台账 / 合同", "-1,180"], ["08-01", "CDK 兑换到账", "+10,000"]].map((r, i) => (
              <Row2 key={i} i={i}>
                <span style={{ width: 44, color: T.ink3, fontSize: 12, flex: "0 0 auto" }}>{tr(r[0])}</span>
                <span style={{ flex: 1, color: T.body, fontSize: 12.5 }}>{tr(r[1])}</span>
                <span style={{ flex: "0 0 auto", fontWeight: 600, color: r[2].startsWith("+") ? T.badge.g[1] : T.ink2 }}>{r[2]}</span>
              </Row2>
            ))}
          </Section>
          <Section title={tr("专属客户经理")} extra={null}>
            <div style={{ display: "flex", alignItems: "center", gap: 14, paddingTop: 4 }}>
              <span style={{ width: 44, height: 44, borderRadius: "50%", background: T.grad, color: "#fff", display: "flex",
                alignItems: "center", justifyContent: "center", fontSize: 16, fontWeight: 700 }}>{tr("服")}</span>
              <div style={{ flex: 1 }}>
                <div style={{ fontWeight: 600, fontSize: 13.5 }}>{tr("Lucia服务台")}</div>
                <div style={{ fontSize: 12, color: T.ink3, marginTop: 3 }}>{tr("充值 / 使用问题 · 工作日 9:00-21:00")}</div>
              </div>
              <Btn2 primary onClick={() => ping(tr("已通知客户经理与您联系（演示）"))}>{tr("联系")}</Btn2>
            </div>
          </Section>
        </div>
        <Section grow title={tr("钱花在哪")} extra={<Btn2>{tr("近 30 天")}</Btn2>}>
          {[["Nova", "中控调度 · 41 次", "2,664 分", "g"], ["Atlas", "经营驾驶舱 · 28 次", "2,402 分", "g"], ["Aria", "销售助理 · 22 次", "1,893 分", "g"], ["Iris", "客户管家 · 13 次", "1,461 分", "g"]].map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 130, fontWeight: 600, flex: "0 0 auto" }}>{tr(r[0])}</span>
              <span style={{ flex: 1, color: T.ink2, fontSize: 12.5 }}>{tr(r[1])}</span>
              <Badge c={r[3]}>{tr(r[2])}</Badge>
            </Row2>
          ))}
        </Section>
      </>);
      case "系统上线": return (<>
        <div style={{ ...T.card, borderRadius: 18, padding: "15px 18px", display: "flex", alignItems: "center", gap: 14,
          background: sysOnline
            ? (dark ? "rgba(139,92,246,.10)" : "linear-gradient(135deg, rgba(139,92,246,.10), rgba(255,255,255,.7) 55%, rgba(139,92,246,.07))")
            : (T.card.background as string),
          animation: "qkUp .5s .12s ease both" }}>
          <span style={{ width: 10, height: 10, borderRadius: "50%", background: sysOnline ? T.acc : (dark ? "#4a4238" : "#c9c9cf"), flex: "0 0 auto" }} />
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 14.5, fontWeight: 700 }}>{sysOnline ? tr("AI 团队已上线 · 对外服务中") : tr("未上线 · 对外只回「建设中」")}</div>
            <div style={{ fontSize: 12, color: T.ink3, marginTop: 3 }}>{sysOnline ? tr("客户咨询正常接待") : tr("上线后 AI 客服才正式对客接待")}</div>
          </div>
          <button onClick={() => { setSysOnline(v => !v); ping(sysOnline ? tr("已下线（演示）") : tr("已上线（演示）")); }}
            style={{ border: "none", borderRadius: 12, padding: "10px 20px", fontSize: 13, fontWeight: 600, cursor: "pointer", color: "#fff",
              background: sysOnline ? "linear-gradient(135deg,#e0685a,#c0392b)" : T.grad,
              boxShadow: "0 6px 16px rgba(0,0,0,.18)" }}>{sysOnline ? tr("下线") : tr("一键上线")}</button>
        </div>
        <Section title={tr("就绪检查")} extra={<Btn2 onClick={() => ping(tr("重新体检（演示）"))}>{tr("重新体检")}</Btn2>}>
          {([["知识库已建（有可检索资料）", "10 份资料", "通过"],
            ["产品已导入（按你的产品保护）", "331 个产品", "通过"],
            ["员工已配置（权限分级）", "6 名在职", "通过"],
            ["公司口径已配（对外话术统一）", "已配", "通过"],
            ["价格红线已核对（按你的品类保护）", "已对照库内全部品类", "通过"],
            ["上传的资料全部处理完（一份不漏）", "全部已处理", "通过"],
            ["知识库自测通过（未命中已处理）", "98 分 · 无缺口", "通过"]] as Array<[string, string, string]>).map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 17, height: 17, borderRadius: 6, background: T.accSoft, color: T.acc, display: "flex",
                alignItems: "center", justifyContent: "center", fontSize: 10, fontWeight: 700, flex: "0 0 auto" }}>✓</span>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontWeight: 600, fontSize: 13 }}>{tr(r[0])}</div>
                <div style={{ fontSize: 11.5, color: T.ink3, marginTop: 2 }}>{tr(r[1])}</div>
              </div>
              <span style={{ color: T.acc, fontSize: 12.5, fontWeight: 600, flex: "0 0 auto" }}>{tr(r[2])}</span>
            </Row2>
          ))}
        </Section>
        <Section title={tr("开箱即用 · 四步走完就能上岗")} extra={<Btn2 onClick={() => ping(tr("重看开箱引导（演示）"))}>{tr("重看引导")}</Btn2>}>
          <div style={{ display: "flex", alignItems: "center", gap: 6, paddingTop: 4, flexWrap: "wrap" }}>
            {["接入飞书", "上传资料建知识库", "核对价格红线", "一键上线"].map((st, i) => (
              <div key={st} style={{ display: "flex", alignItems: "center", gap: 6, animation: `qkUp .4s ${(0.18 + i * 0.07).toFixed(2)}s ease both` }}>
                <div onClick={() => ping(`${tr(`第 ${i + 1} 步`)}「${tr(st)}」${tr("（演示）")}`)} style={{ display: "flex", alignItems: "center", gap: 8, padding: "8px 14px",
                  borderRadius: 999, cursor: "pointer", background: T.badge.g[0], fontSize: 12.5 }}>
                  <span style={{ width: 17, height: 17, borderRadius: "50%", background: T.badge.g[1], color: dark ? "#141210" : "#fff",
                    display: "flex", alignItems: "center", justifyContent: "center", fontSize: 10, fontWeight: 700 }}>✓</span>
                  <span style={{ color: T.badge.g[1], fontWeight: 600 }}>{i + 1}. {tr(st)}</span>
                </div>
                {i < 3 && <span style={{ color: T.ink3, fontSize: 12 }}>→</span>}
              </div>
            ))}
            <span style={{ fontSize: 11.5, color: T.ink3, marginLeft: 8 }}>{tr("全部完成 · 新员工照这四步 10 分钟上手")}</span>
          </div>
        </Section>
        <Section title={tr("飞书协作 · 像带真员工一样带 AI 团队")} extra={<Btn2 onClick={() => ping(tr("打开飞书群（演示）"))}>{tr("打开群聊")}</Btn2>}>
          {[["AI 团队群", "「Lucia AI 团队」已建 · 6 名 AI 同事在群里", "g"], ["每日晨会", "工作日 08:30 · Nova 主持全员汇报", "g"], ["@ 派活", "群里 @Aria 出报价、@Atlas 看经营，即说即办", "g"], ["什么都能发", "语音 / 图片 / 文件 / 视频直接发给 AI 同事", "g"], ["飞书审批", "大额单群里回「批准 32」即批 · 不用打开后台", "g"], ["合规雷达", "AI 同事互相把关用语 · 绝对化承诺自动提醒 · 敏感品类自动送审", "g"]].map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 8, height: 8, borderRadius: "50%", flex: "0 0 auto", background: T.acc }} />
              <span style={{ width: 90, fontWeight: 600, flex: "0 0 auto" }}>{tr(r[0])}</span>
              <span style={{ flex: 1, color: T.ink2, fontSize: 12.5 }}>{tr(r[1])}</span>
            </Row2>
          ))}
        </Section>
        <Section title={tr("团队记忆")} extra={<Btn2 onClick={() => ping(tr("整理记忆（演示）"))}>{tr("整理记忆")}</Btn2>}>
          {[["记忆分层", "13 层在线 · 按人/客户/项目分区隔离"], ["长期记忆库", "128 条 · 老内容自动归档可召回"], ["同事交接", "转交任务自动带上下文 · 客户不用重复说"]].map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 90, fontWeight: 600, flex: "0 0 auto" }}>{tr(r[0])}</span>
              <span style={{ flex: 1, color: T.ink2, fontSize: 12.5 }}>{tr(r[1])}</span>
              <Badge c="g">{tr("在线")}</Badge>
            </Row2>
          ))}
        </Section>
        <Section grow title={tr("接入通道")} extra={<Btn2>{tr("健康报告")}</Btn2>}>
          {[["消息中枢", "正常", "g", ""], ["数据存储", "正常", "g", ""], ["飞书", "已接入 · @ AI 同事即派活", "g", "配置助手"], ["企业微信", "未接通 · 开通后全员一次接入", "n", "去开通"], ["微信", "已接通 · 个人微信直接指挥", "g", "打开微信"], ["网页客服", "对外接待中", "g", "查看"], ["WorkBuddy 秘书", "已接入 · 手机上随时指挥团队", "g", "查看"]].map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 8, height: 8, borderRadius: "50%", flex: "0 0 auto", background: r[2] === "g" ? T.acc : (dark ? "#4a4238" : "#c9c9cf") }} />
              <span style={{ width: 90, fontWeight: 600, flex: "0 0 auto" }}>{tr(r[0])}</span>
              <span style={{ flex: 1, color: T.ink2, fontSize: 12.5 }}>{tr(r[1])}</span>
              {r[3] && <Btn2 onClick={() => ping(`「${tr(r[3])}」${tr("（演示）")}`)}>{tr(r[3])}</Btn2>}
            </Row2>
          ))}
        </Section>
        <Section title={tr("安全承诺")} extra={<Btn2 onClick={() => ping(tr("查看合规说明文档（演示）"))}>{tr("合规文档")}</Btn2>}>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", paddingTop: 2 }}>
            {["私有部署 · 数据不出企业", "传输全程加密", "每一步操作留痕可查", "红线品类任何渠道零报价", "员工权限分级隔离"].map((c, i) => (
              <span key={c} style={{ fontSize: 12, padding: "7px 14px", borderRadius: 999,
                background: T.chipBg, border: T.chipBd, color: T.ink2,
                animation: `qkUp .4s ${(0.2 + i * 0.05).toFixed(2)}s ease both` }}>🛡 {tr(c)}</span>
            ))}
          </div>
        </Section>
      </>);
      default: return (<>
        <Section title={tr("偏好设置")} extra={null}>
          <div style={{ display: "flex", alignItems: "center", gap: 14, padding: "11px 6px", fontSize: 13, animation: "qkUp .4s .3s ease both" }}>
            <span style={{ width: 120, fontWeight: 600, flex: "0 0 auto" }}>{tr("主题配色")}</span>
            <div style={{ display: "flex", gap: 12, flex: 1, alignItems: "center" }}>
              {[["violet", "紫韵 · 白面板", "linear-gradient(135deg,#8b5cf6,#6d28d9)"]].map(([k, label, g]) => (
                <span key={k} onClick={() => onSwitchPalette?.(k)} style={{ display: "flex", alignItems: "center", gap: 7, cursor: "pointer",
                  padding: "5px 12px 5px 6px", borderRadius: 999, border: accent === k ? `1.5px solid ${T.acc}` : T.chipBd,
                  background: T.chipBg, fontSize: 12, color: accent === k ? T.ink : T.ink2 }}>
                  <span style={{ width: 18, height: 18, borderRadius: "50%", background: g }} />{tr(label)}
                </span>
              ))}
            </div>
            <span onClick={() => onReplay?.()} style={{ color: T.ink3, fontSize: 12, cursor: "pointer" }}>{tr("重看开场动画 →")}</span>
          </div>
          {([["字体大小", ["小", "标准", "大"], "标准"], ["发送键", ["Enter", "Ctrl+Enter"], "Enter"]] as Array<[string, string[], string]>).map((r, i) => (
            <div key={r[0]} style={{ display: "flex", alignItems: "center", gap: 14, padding: "11px 6px", fontSize: 13,
              borderTop: T.rowLine, animation: `qkUp .4s ${(0.36 + i * 0.06).toFixed(2)}s ease both` }}>
              <span style={{ width: 120, fontWeight: 600, flex: "0 0 auto" }}>{tr(r[0])}</span>
              <div style={{ display: "flex", gap: 8, flex: 1 }}>
                {r[1].map(opt => (
                  <span key={opt} onClick={() => ping(`「${tr(r[0])}：${tr(opt)}」${tr("（演示）")}`)} style={{ fontSize: 12, padding: "5px 13px", borderRadius: 999,
                    cursor: "pointer", background: T.chipBg, color: opt === r[2] ? T.ink : T.ink3,
                    border: opt === r[2] ? `1.5px solid ${T.acc}` : T.chipBd }}>{tr(opt)}</span>
                ))}
              </div>
            </div>
          ))}
          {([["界面语言", ["简体中文", "English"], "简体中文"], ["对话保留", ["7 天", "30 天"], "7 天"]] as Array<[string, string[], string]>).map((r, i) => (
            <div key={r[0]} style={{ display: "flex", alignItems: "center", gap: 14, padding: "11px 6px", fontSize: 13,
              borderTop: T.rowLine, animation: `qkUp .4s ${(0.44 + i * 0.06).toFixed(2)}s ease both` }}>
              <span style={{ width: 120, fontWeight: 600, flex: "0 0 auto" }}>{tr(r[0])}</span>
              <div style={{ display: "flex", gap: 8, flex: 1, alignItems: "center" }}>
                {r[1].map(opt => (
                  <span key={opt} onClick={() => ping(`「${tr(r[0])}：${tr(opt)}」${tr("（演示）")}`)} style={{ ...glassPill, fontSize: 12, padding: "5px 13px", borderRadius: 999,
                    cursor: "pointer", color: opt === r[2] ? T.ink : T.ink3,
                    border: opt === r[2] ? `1.5px solid ${T.acc}` : (glassPill.border as string) }}>{tr(opt)}</span>
                ))}
                {r[0] === "对话保留" && <span style={{ fontSize: 11.5, color: T.ink3 }}>{tr("台账与知识库永久保留")}</span>}
              </div>
            </div>
          ))}
          <div style={{ display: "flex", alignItems: "center", gap: 14, padding: "11px 6px", fontSize: 13, borderTop: T.rowLine,
            animation: "qkUp .4s .56s ease both" }}>
            <span style={{ width: 120, fontWeight: 600, flex: "0 0 auto" }}>{tr("桌面通知")}</span>
            <div style={{ flex: 1 }} />
            <span onClick={() => ping(tr("桌面通知已切换（演示）"))} style={{ width: 40, height: 22, borderRadius: 999, cursor: "pointer", position: "relative",
              background: T.acc }}>
              <span style={{ position: "absolute", top: 3, left: 21, width: 16, height: 16, borderRadius: "50%", background: "#fff" }} />
            </span>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 10, padding: "13px 6px 4px", borderTop: T.rowLine,
            animation: "qkUp .4s .6s ease both" }}>
            <span style={{ width: 120, fontWeight: 600, fontSize: 13, flex: "0 0 auto" }}>{tr("快捷打开")}</span>
            <Btn2 primary onClick={() => ping(tr("正在打开飞书…（演示）"))}>{tr("打开飞书")}</Btn2>
            <Btn2 primary onClick={() => ping(tr("正在打开微信…（演示）"))}>{tr("打开微信")}</Btn2>
            <Btn2 onClick={() => ping(tr("正在打开企业微信…（演示）"))}>{tr("打开企业微信")}</Btn2>
          </div>
        </Section>
        <Section grow title={tr("账号与系统")} extra={null}>
          {([["绑定飞书", "复制绑定码 → 在飞书发给任意 AI 同事即绑定", "复制绑定码"],
            ["账号与安全", "修改密码 / 绑定企业微信", "去修改"],
            ["数据备份", "每日 03:30 自动 · 最近一次成功", "立即备份"],
            ["清除本地对话", "只清本机缓存 · 台账与知识库不受影响", "清除"],
            ["服务器地址", "lucia.example.com · 连接正常", "更换"],
            ["多端使用", "桌面版 Win/Mac · 手机用微信/企业微信直接指挥 · 快捷键 Ctrl+Shift+Y 唤起", "下载桌面版"],
            ["版本与更新", "Lucia 2.0 预览版 · 已是最新", "检查更新"]] as Array<[string, string, string]>).map((r, i) => (
            <Row2 key={r[0]} i={i}>
              <span style={{ width: 120, fontWeight: 600, flex: "0 0 auto" }}>{tr(r[0])}</span>
              <span style={{ flex: 1, color: T.ink2, fontSize: 12.5 }}>{tr(r[1])}</span>
              <Btn2 onClick={() => ping(`「${tr(r[2])}」${tr("（演示）")}`)}>{tr(r[2])}</Btn2>
            </Row2>
          ))}
          <div style={{ display: "flex", gap: 10, alignItems: "center", padding: "12px 6px 4px", borderTop: T.rowLine, marginTop: 4 }}>
            <span style={{ width: 120, fontWeight: 600, fontSize: 13, flex: "0 0 auto" }}>{tr("意见反馈")}</span>
            <div onClick={() => ping(tr("输入反馈（演示）"))} style={{ flex: 1, padding: "9px 14px", borderRadius: 999, background: T.chipBg, border: T.chipBd, color: T.ink3, fontSize: 12.5, cursor: "text" }}>{tr("描述你遇到的问题或建议，直达服务台…")}</div>
            <Btn2 primary onClick={() => ping(tr("反馈已提交，服务台会尽快回复（演示）"))}>{tr("提交")}</Btn2>
          </div>
        </Section>
      </>);
    }
  };
  return (
    <div style={{ position: "absolute", inset: 0, display: "flex", padding: 18, gap: 16, color: T.ink, boxSizing: "border-box" }}
      onClick={() => { setBell(false); setUser(false); setAgentMenu(false); setTrendsOpen(false); }}>
      {/* 侧栏：菜单 + 底部(邀请/帮助/套餐卡·下面很空少了点什么) */}
      <div style={{ ...T.card, width: 218, flex: "0 0 auto", borderRadius: 24, padding: "22px 16px 16px",
        animation: "qkLeft .55s cubic-bezier(.22,.8,.32,1) both", overflowY: "auto", display: "flex", flexDirection: "column" }}>
        <div style={{ fontWeight: 700, letterSpacing: 4, fontSize: 15, margin: "2px 6px 18px", animation: "qkUp .5s .12s ease both" }}>{"Lucia"}</div>
        {HOME_MENU.map(gp => (
          <div key={gp.group} style={{ marginBottom: 12 }}>
            <div style={{ fontSize: 10.5, letterSpacing: 2, color: T.ink3, margin: "0 6px 6px", animation: `qkUp .45s ${(0.14 + mi * 0.035).toFixed(2)}s ease both` }}>{tr(gp.group)}</div>
            {gp.items.map(it => {
              mi += 1;
              const active = it === page;
              return (
                <div key={it} onClick={() => setPage(it)} style={{ display: "flex", alignItems: "center", gap: 10, padding: "8px 10px",
                  borderRadius: 12, cursor: "pointer", fontSize: 13.5,
                  color: active ? T.ink : T.ink2, background: active ? T.activeBg : "transparent",
                  border: active ? T.activeBd : "1px solid transparent",
                  animation: `qkUp .45s ${(0.14 + mi * 0.04).toFixed(2)}s ease both` }}>
                  <span style={{ width: 6, height: 6, borderRadius: "50%", background: active ? T.acc : (dark ? "#4a4238" : "#c9c9cf") }} />
                  {tr(it)}
                </div>
              );
            })}
          </div>
        ))}
        <div style={{ marginTop: "auto", animation: "qkUp .5s .7s ease both" }}>
          <div style={{ height: 1, background: dark ? "#2a251d" : "#ececef", margin: "10px 4px 12px" }} />
          {[["＋", "邀请员工"], ["❔", "帮助与文档"]].map(it => (
            <div key={it[1]} onClick={() => ping(`「${tr(it[1])}」${tr("（演示）")}`)} style={{ display: "flex", alignItems: "center", gap: 10, padding: "8px 10px",
              borderRadius: 12, cursor: "pointer", fontSize: 13, color: T.ink2 }}>
              <span style={{ fontSize: 12 }}>{it[0]}</span>{tr(it[1])}
            </div>
          ))}
          <div style={{ ...T.tint, borderRadius: 16, padding: "12px 14px", marginTop: 10 }}>
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12 }}>
              <span style={{ fontWeight: 600 }}>{tr("AI 积分")}</span><span style={{ color: T.ink3 }}>{tr("按用量扣")}</span>
            </div>
            <div style={{ fontSize: 11, color: T.ink3, margin: "7px 0 5px" }}>{tr("积分 18,420 · 剩 61%")}</div>
            <div style={{ height: 5, borderRadius: 3, background: dark ? "#2e2820" : "#ececef", overflow: "hidden" }}>
              <div style={{ width: "61%", height: "100%", borderRadius: 3, background: T.grad }} />
            </div>
            <button onClick={() => ping(tr("充值积分（演示）"))} style={{ width: "100%", marginTop: 10, padding: "7px 0", borderRadius: 10, border: "none",
              background: T.grad, color: "#fff", fontSize: 12, fontWeight: 600, cursor: "pointer" }}>{tr("充值积分")}</button>
          </div>
        </div>
      </div>
      <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", gap: 16 }}>
        {/* 顶栏：铃铛=线性图标按钮(与面板同格式)；头像=渐变圆+注册名+下拉箭头 */}
        <div style={{ ...T.card, borderRadius: 20, padding: "11px 20px", display: "flex", alignItems: "center", gap: 12,
          animation: "qkDown .55s .1s cubic-bezier(.22,.8,.32,1) both", position: "relative", zIndex: 5 }}>
          <span style={{ fontSize: 13, color: T.ink2 }}>{tr(group)} / <span style={{ color: T.ink }}>{tr(page)}</span></span>
          <div style={{ flex: 1 }} />
          <div onClick={() => ping(tr("全局搜索（演示）"))} style={{ borderRadius: 999, padding: "7px 16px", fontSize: 12.5, color: T.ink3, background: T.chipBg, border: T.chipBd, cursor: "text" }}>{tr("搜索台账、客户、产品…")}</div>
          <span onClick={e => { e.stopPropagation(); setTrendsOpen(v => !v); setBell(false); setUser(false); }} style={{ width: 34, height: 34, borderRadius: 11, display: "flex", alignItems: "center",
            justifyContent: "center", background: T.chipBg, border: T.chipBd, cursor: "pointer" }}>
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke={T.ink2} strokeWidth="1.7"><circle cx="12" cy="12" r="9" /><path d="M3 12h18M12 3a15 15 0 0 1 0 18M12 3a15 15 0 0 0 0 18" /></svg>
          </span>
          <span onClick={e => { e.stopPropagation(); setBell(v => !v); setUser(false); }} style={{ width: 34, height: 34, borderRadius: 11, display: "flex", alignItems: "center",
            justifyContent: "center", background: T.chipBg, border: T.chipBd, cursor: "pointer", position: "relative" }}>
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke={T.ink2} strokeWidth="1.7"><path d="M18 8a6 6 0 1 0-12 0c0 7-3 9-3 9h18s-3-2-3-9" /><path d="M13.7 21a2 2 0 0 1-3.4 0" /></svg>
            <span style={{ position: "absolute", top: 7, right: 8, width: 6, height: 6, borderRadius: "50%", background: T.acc }} />
          </span>
          <span onClick={e => { e.stopPropagation(); setUser(v => !v); setBell(false); }} style={{ display: "flex", alignItems: "center", gap: 8, padding: "4px 10px 4px 4px",
            borderRadius: 999, background: T.chipBg, border: T.chipBd, cursor: "pointer" }}>
            <span style={{ width: 27, height: 27, borderRadius: "50%", background: T.grad, color: "#fff", display: "flex", alignItems: "center", justifyContent: "center", fontSize: 12, fontWeight: 700 }}>{bossName[0]}</span>
            <span style={{ fontSize: 12.5, color: T.ink }}>{tr(bossName)}</span>
            <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke={T.ink3} strokeWidth="2.4"><path d="m6 9 6 6 6-6" /></svg>
          </span>
          {trendsOpen && (
            <div onClick={e => e.stopPropagation()} style={{ ...T.card, position: "absolute", top: 54, right: 140, width: 300, borderRadius: 18, padding: "6px 8px", zIndex: 20, animation: "qkDown .3s ease both" }}>
              <div style={{ padding: "8px 8px 6px", fontSize: 13, fontWeight: 600 }}>{tr("海外热门 · 每日 30 条")}</div>
              {["AI agents in enterprise", "GLP-1 supply chain", "Pharma pricing reform", "Digital health funding", "Retail media networks"].map((n, i) => (
                <div key={i} onClick={() => ping(tr("打开话题（演示）"))} style={{ padding: "9px 8px", borderTop: T.rowLine, fontSize: 12.5, cursor: "pointer", color: T.body, display: "flex", gap: 8 }}>
                  <span style={{ color: T.ink3 }}>{i + 1}</span>{n}
                </div>
              ))}
            </div>
          )}
          {bell && (
            <div onClick={e => e.stopPropagation()} style={{ ...T.card, position: "absolute", top: 54, right: 96, width: 300, borderRadius: 18, padding: "6px 8px", zIndex: 20, animation: "qkDown .3s ease both" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "8px 8px 6px" }}>
                <span style={{ fontSize: 13, fontWeight: 600 }}>{tr("通知")}</span>
                <span onClick={() => ping(tr("已全部标记已读（演示）"))} style={{ fontSize: 11.5, color: T.ink3, cursor: "pointer" }}>{tr("全部已读")}</span>
              </div>
              {[["示例报价待您过目", "刚刚"], ["积分余额提醒 · 低于 2 万", "2 小时前"], ["知识库自测 98 分 · 无缺口", "昨天"]].map((n, i) => (
                <div key={i} onClick={() => ping()} style={{ padding: "10px 8px", borderTop: T.rowLine, fontSize: 12.5, cursor: "pointer", display: "flex", justifyContent: "space-between", gap: 8 }}>
                  <span style={{ color: T.body }}>{tr(n[0])}</span><span style={{ color: T.ink3, fontSize: 11, flex: "0 0 auto" }}>{tr(n[1])}</span>
                </div>
              ))}
              <div onClick={() => ping(tr("通知中心全部历史 · 可回溯 300 条（演示）"))} style={{ padding: "10px 8px 6px", borderTop: T.rowLine, fontSize: 12, color: T.acc, cursor: "pointer", textAlign: "center" }}>{tr("查看全部通知 →")}</div>
            </div>
          )}
          {user && (
            <div onClick={e => e.stopPropagation()} style={{ ...T.card, position: "absolute", top: 54, right: 16, width: 200, borderRadius: 18, padding: 8, zIndex: 20, animation: "qkDown .3s ease both" }}>
              <div style={{ padding: "10px 10px 8px", borderBottom: T.rowLine, marginBottom: 4 }}>
                <div style={{ fontSize: 13, fontWeight: 600 }}>{tr(bossName)}</div>
                <div style={{ fontSize: 11, color: T.ink3, marginTop: 2 }}>{tr("boss · 全部权限")}</div>
              </div>
              {[["账号与安全", () => ping()], ["切换主题", () => ping(tr("主题跟随开场配色（演示）"))], ["退出登录", onLogout || (() => ping())]].map(([label, fn]: any, i) => (
                <div key={i} onClick={fn} style={{ padding: "9px 10px", borderRadius: 9, fontSize: 12.5, cursor: "pointer", color: i === 2 ? "#e0685a" : T.body }}>{tr(label)}</div>
              ))}
            </div>
          )}
        </div>
        <div key={page} style={{ flex: 1, minHeight: 0, ...(page === "对话中枢"
          ? { display: "flex", flexDirection: "column", gap: 16 }
          : { overflowY: "auto" }) }}>
          {page === "对话中枢" ? content()
            : <div style={{ display: "flex", flexDirection: "column", gap: 16, paddingRight: 3 }}>{content()}</div>}
        </div>
      </div>
      {toast && (
        /* 居中用 margin auto：qkUp fill both 终帧 transform:none 会覆盖内联 translateX（同 LiquidApp 病根） */
        <div style={{ position: "absolute", bottom: 26, left: 0, right: 0, margin: "0 auto", width: "fit-content", maxWidth: "86%", background: dark ? "#f2efe9" : "#1c1c22", color: dark ? "#1c1712" : "#fff",
          fontSize: 12.5, padding: "9px 18px", borderRadius: 999, zIndex: 50, animation: "qkUp .25s ease both" }}>{toast}</div>
      )}
      <style>{
        "@keyframes qkLeft{from{opacity:0;transform:translateX(-26px)}to{opacity:1;transform:none}}" +
        "@keyframes qkDown{from{opacity:0;transform:translateY(-18px)}to{opacity:1;transform:none}}" +
        "@keyframes qkUp{from{opacity:0;transform:translateY(16px)}to{opacity:1;transform:none}}" +
        "@keyframes qkSpin{to{transform:rotate(360deg)}}" +
        "@keyframes qkGrow{from{transform:scaleY(0);transform-origin:bottom}to{transform:scaleY(1);transform-origin:bottom}}"
      }</style>
    </div>
  );
}

function LiquidAuthCard({ light, onEnter }: { light?: boolean; onEnter?: () => void }) {
  // 三视图：登录 / 注册(创建企业|凭码加入·对应真实注册体系) / 找回密码(验证码)。纯视觉原型。
  useLang();
  const [view, setView] = useState<"login" | "register" | "forgot">("login");
  const [regMode, setRegMode] = useState<"create" | "join">("join");
  const ink = light ? "#1d1d22" : "#fff";
  const ink2 = light ? "rgba(29,29,34,.6)" : "rgba(255,255,255,.75)";
  const ink3 = light ? "rgba(29,29,34,.45)" : "rgba(255,255,255,.55)";
  const stroke = light ? "rgba(29,29,34,.65)" : "rgba(255,255,255,.8)";
  const glassInput: CSSProperties = {
    display: "flex", alignItems: "center", gap: 12, padding: "0 18px", height: 50,
    borderRadius: 999,
    background: light
      ? "linear-gradient(180deg, rgba(255,255,255,.85), rgba(255,255,255,.55) 55%, rgba(255,255,255,.7))"
      : "linear-gradient(180deg, rgba(255,255,255,.22), rgba(255,255,255,.09) 55%, rgba(255,255,255,.16))",
    border: light ? "1px solid rgba(0,0,0,.09)" : "1px solid rgba(255,255,255,.34)",
    boxShadow: light
      ? "inset 0 1.5px 1px rgba(255,255,255,.95), inset 0 -6px 14px rgba(0,0,0,.03), 0 4px 14px rgba(30,30,40,.08)"
      : "inset 0 1.5px 1px rgba(255,255,255,.5), inset 0 -7px 16px rgba(255,255,255,.08), 0 4px 14px rgba(0,0,0,.10)",
    backdropFilter: "blur(10px)", WebkitBackdropFilter: "blur(10px)",
  };
  const rim = light
    ? "conic-gradient(from var(--qkA, 0deg), rgba(0,0,0,0) 0deg, rgba(0,0,0,.20) 28deg, rgba(0,0,0,.05) 70deg, rgba(0,0,0,0) 120deg, rgba(0,0,0,.12) 195deg, rgba(0,0,0,.03) 240deg, rgba(0,0,0,0) 300deg)"
    : "conic-gradient(from var(--qkA, 0deg), rgba(255,255,255,0) 0deg, rgba(255,255,255,.95) 28deg, rgba(255,255,255,.12) 70deg, rgba(255,255,255,0) 120deg, rgba(255,255,255,.55) 195deg, rgba(255,255,255,.08) 240deg, rgba(255,255,255,0) 300deg)";
  const pillBtn = (txt: string) => (
    <span style={{ fontSize: 12.5, color: light ? "rgba(29,29,34,.75)" : "rgba(255,255,255,.85)",
      padding: "6px 13px", borderRadius: 999, flex: "0 0 auto",
      background: light ? "rgba(0,0,0,.05)" : "rgba(255,255,255,.2)",
      border: light ? "1px solid rgba(0,0,0,.11)" : "1px solid rgba(255,255,255,.3)", cursor: "pointer" }}>{tr(txt)}</span>
  );
  const Field = ({ icon, text, extra }: { icon: "user" | "mail" | "lock" | "code" | "org" | "id"; text: string; extra?: any }) => (
    <div style={glassInput}>
      <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke={stroke} strokeWidth="1.8">
        {icon === "mail" && <><rect x="3" y="5" width="18" height="14" rx="3" /><path d="m3 7 9 6 9-6" /></>}
        {icon === "lock" && <><rect x="4" y="10" width="16" height="10" rx="3" /><path d="M8 10V7a4 4 0 0 1 8 0v3" /></>}
        {icon === "user" && <><circle cx="12" cy="8" r="4" /><path d="M4 21c1.5-4 5-6 8-6s6.5 2 8 6" /></>}
        {icon === "code" && <><rect x="3" y="6" width="18" height="12" rx="3" /><path d="M8 12h8" /></>}
        {icon === "org" && <><path d="M4 21V7l8-4 8 4v14" /><path d="M9 21v-6h6v6" /></>}
        {icon === "id" && <><rect x="3" y="5" width="18" height="14" rx="3" /><circle cx="9" cy="11" r="2" /><path d="M14 9h4M14 13h4M6 17h12" /></>}
      </svg>
      <span style={{ color: ink3, fontSize: 14, flex: 1 }}>{text}</span>
      {extra}
    </div>
  );
  const title = view === "login" ? "登录" : view === "register" ? "注册" : "找回密码";
  return (
    <div style={{ position: "relative", width: "min(420px, 92vw)", borderRadius: 32, padding: "28px 32px",
      background: light
        ? "linear-gradient(135deg, rgba(255,255,255,.88), rgba(255,255,255,.55) 55%, rgba(255,255,255,.72))"
        : "linear-gradient(135deg, rgba(255,255,255,.24), rgba(255,255,255,.07) 55%, rgba(255,255,255,.14))",
      border: light ? "1px solid rgba(0,0,0,.08)" : "1px solid rgba(255,255,255,.38)",
      boxShadow: light
        ? "0 26px 70px rgba(30,30,40,.16), inset 0 1.5px 0 rgba(255,255,255,.95), inset 0 -1px 0 rgba(0,0,0,.03)"
        : "0 26px 70px rgba(0,0,0,.3), inset 0 1.5px 0 rgba(255,255,255,.55), inset 0 -1px 0 rgba(255,255,255,.1)",
      backdropFilter: "blur(30px) saturate(1.65)", WebkitBackdropFilter: "blur(30px) saturate(1.65)",
      overflow: "hidden", color: ink }}>
      <div style={{ position: "absolute", top: -80, left: -40, width: "130%", height: 160, pointerEvents: "none",
        background: `radial-gradient(60% 100% at 30% 0%, rgba(255,255,255,${light ? ".8" : ".34"}), rgba(255,255,255,0) 70%)`,
        transform: "rotate(-4deg)" }} />
      <div style={{ position: "absolute", inset: 0, borderRadius: 32, padding: 1.5, pointerEvents: "none",
        background: rim,
        WebkitMask: "linear-gradient(#fff 0 0) content-box, linear-gradient(#fff 0 0)",
        WebkitMaskComposite: "xor", maskComposite: "exclude",
        animation: "qkRim 8s linear infinite" }} />
      <div style={{ position: "absolute", top: 0, left: "-65%", width: "55%", height: "100%", pointerEvents: "none",
        background: `linear-gradient(105deg, rgba(255,255,255,0) 0%, rgba(255,255,255,${light ? ".55" : ".16"}) 42%, rgba(255,255,255,${light ? ".1" : ".03"}) 58%, rgba(255,255,255,0) 100%)`,
        animation: "qkSheen 8.5s ease-in-out infinite" }} />
      <style>{
        "@property --qkA{syntax:\"<angle>\";initial-value:0deg;inherits:false}" +
        "@keyframes qkRim{to{--qkA:360deg}}" +
        "@keyframes qkSheen{0%{transform:translateX(0)}58%{transform:translateX(340%)}100%{transform:translateX(340%)}}"
      }</style>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", position: "relative" }}>
        <span style={{ fontWeight: 700, letterSpacing: 4, fontSize: 15 }}>{"Lucia"}</span>
        <span onClick={() => setView(view === "login" ? "register" : "login")}
          style={{ fontSize: 13, color: ink2, cursor: "pointer" }}>{view === "login" ? tr("注册") : tr("登录")}</span>
      </div>
      <div style={{ fontSize: 32, fontWeight: 700, margin: "16px 0 20px", position: "relative" }}>{tr(title)}</div>
      <div style={{ display: "grid", gap: 12, position: "relative" }}>
        {view === "login" && (<>
          <Field icon="mail" text={tr("手机号 / 邮箱")} />
          <Field icon="lock" text={tr("密码")} extra={<span onClick={() => setView("forgot")}>{pillBtn("忘记")}</span>} />
        </>)}
        {view === "register" && (<>
          <div style={{ display: "flex", gap: 8 }}>
            {([["join", "凭邀请码加入"], ["create", "创建企业"]] as Array<[string, string]>).map(([k, label]) => (
              <span key={k} onClick={() => setRegMode(k as any)} style={{ fontSize: 12.5, padding: "7px 15px", borderRadius: 999, cursor: "pointer",
                background: regMode === k ? (light ? "rgba(0,0,0,.08)" : "rgba(255,255,255,.28)") : (light ? "rgba(0,0,0,.03)" : "rgba(255,255,255,.1)"),
                border: light ? "1px solid rgba(0,0,0,.1)" : "1px solid rgba(255,255,255,.28)",
                color: regMode === k ? ink : ink3 }}>{tr(label)}</span>
            ))}
          </div>
          {regMode === "join" ? (<>
            <Field icon="code" text={tr("企业邀请码（老板发给你）")} />
            <Field icon="user" text={tr("真实姓名 · 职位")} />
            <Field icon="id" text={tr("身份证号（实名 · 仅脱敏存储）")} />
            <Field icon="mail" text={tr("注册手机号 / 邮箱 + 验证码")} extra={pillBtn("发码")} />
          </>) : (<>
            <Field icon="org" text={tr("企业名称（注册后生成邀请码发员工）")} />
            <Field icon="user" text={tr("你的姓名（老板）")} />
            <Field icon="mail" text={tr("注册手机号 / 邮箱 + 验证码")} extra={pillBtn("发码")} />
            <Field icon="lock" text={tr("设置密码（8 位起 · 四选三）")} />
          </>)}
        </>)}
        {view === "forgot" && (<>
          <Field icon="mail" text={tr("注册手机号 / 邮箱")} extra={pillBtn("发码")} />
          <Field icon="code" text={tr("验证码")} />
          <Field icon="lock" text={tr("设置新密码（8 位起 · 四选三）")} />
        </>)}
      </div>
      {view === "login" && (
        <label style={{ display: "flex", alignItems: "center", gap: 9, margin: "15px 2px 0", position: "relative",
          fontSize: 13, color: ink2, cursor: "pointer" }}>
          <span style={{ width: 17, height: 17, borderRadius: 6,
            border: light ? "1px solid rgba(0,0,0,.28)" : "1px solid rgba(255,255,255,.5)",
            background: light ? "rgba(0,0,0,.03)" : "rgba(255,255,255,.12)", display: "inline-block" }} />
          {tr("记住账号密码（本机·下次自动填）")}
        </label>
      )}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 22, position: "relative" }}>
        <span style={{ fontSize: 11.5, color: ink3 }}>
          {view === "login" ? tr("登录即代表同意服务条款与隐私政策")
            : view === "register" ? tr("注册即代表同意服务条款与隐私政策") : tr("重置后用新密码重新登录")}
        </span>
        <button onClick={view === "login" ? onEnter : undefined} style={{ width: 54, height: 54, borderRadius: "50%", cursor: "pointer",
          border: light ? "1px solid rgba(0,0,0,.2)" : "1px solid rgba(255,255,255,.55)",
          background: light
            ? "linear-gradient(135deg, #26262c, #3d3d46)"
            : "linear-gradient(135deg, rgba(255,255,255,.95), rgba(255,255,255,.75))",
          boxShadow: light
            ? "0 10px 26px rgba(30,30,40,.3), inset 0 1px 0 rgba(255,255,255,.25)"
            : "0 10px 26px rgba(0,0,0,.28), inset 0 1px 0 #fff",
          display: "flex", alignItems: "center", justifyContent: "center" }}>
          <svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke={light ? "#fff" : "#1a1030"} strokeWidth="2.2">
            <path d="M5 12h14M13 6l6 6-6 6" />
          </svg>
        </button>
      </div>
    </div>
  );
}

export default function IntroPreview() {
  useLang();
  const [pal, setPal] = useState<Palette>(VIOLET);   // 只要紫色
  const [phase, setPhase] = useState<"intro" | "login" | "home">("intro");
  const [round, setRound] = useState(0);   // 重放计数（key 强制重挂动画）
  const replay = (p?: Palette) => { if (p) setPal(p); setPhase("intro"); setRound(r => r + 1); };
  return (
    <div style={{ position: "fixed", inset: 0, overflow: "hidden",
      // 进门主题（黑色数据面板用在暖金·白色用在紫韵）
      background: phase === "home"
        ? (pal.key === "gold"
          ? "radial-gradient(120% 90% at 50% 18%, #16110c, #0a0805 92%)"
          : "radial-gradient(120% 90% at 50% 18%, #ffffff, #edeef3 92%)") : pal.bg,
      transition: "background .6s ease" }}
      onClick={() => { if (phase === "intro") setPhase("login"); }}>
      {phase === "intro"
        ? <Particles key={`i${round}${pal.key}`} palette={pal} mode="intro" onDone={() => setPhase("login")} />
        : phase === "login" ? (
          <>
            <Particles key={`a${pal.key}`} palette={pal} mode="ambient" />
            <div style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center",
              justifyContent: "center", animation: "qkIntroFade .7s ease both" }}>
              <LiquidAuthCard light={pal.light} onEnter={() => setPhase("home")} />
            </div>
            <style>{"@keyframes qkIntroFade{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}"}</style>
          </>
        ) : (
          <LiquidHomeMock accent={pal.key} onLogout={() => setPhase("login")}
            onSwitchPalette={k => setPal(k === "gold" ? GOLD : VIOLET)} onReplay={() => replay()} />
        )}
      {/* 预览工具条：配色对比 + 重放（仅预览页存在，不进正式流程） */}
      <div style={{ position: "absolute", top: 14, right: 16, display: phase === "home" ? "none" : "flex", gap: 8, zIndex: 50 }}
        onClick={e => e.stopPropagation()}>
        {[VIOLET].map(p => (
          <button key={p.key} onClick={() => replay(p)} style={{
            border: pal.key === p.key ? "1px solid rgba(255,255,255,.75)" : "1px solid rgba(255,255,255,.28)",
            background: "rgba(0,0,0,.28)", color: "#fff", borderRadius: 10, padding: "6px 13px",
            fontSize: 12.5, cursor: "pointer", backdropFilter: "blur(6px)" }}>{tr(p.name)}</button>
        ))}
        <button onClick={() => replay()} style={{ border: "1px solid rgba(255,255,255,.28)",
          background: "rgba(0,0,0,.28)", color: "#fff", borderRadius: 10, padding: "6px 13px",
          fontSize: 12.5, cursor: "pointer", backdropFilter: "blur(6px)" }}>{tr("↺ 重放")}</button>
      </div>
      {phase === "intro" && (
        <div style={{ position: "absolute", bottom: 26, width: "100%", textAlign: "center",
          color: pal.light ? "rgba(29,29,34,.4)" : "rgba(255,255,255,.45)",
          fontSize: 12, letterSpacing: 2, pointerEvents: "none" }}>
          {tr("点击任意处跳过")}
        </div>
      )}
    </div>
  );
}
