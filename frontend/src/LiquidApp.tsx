// ============================================================
// Lucia 2.0 正式应用外壳由 ?intropreview 原型升级而来：视觉一像素不动（紫韵白 · Liquid Glass · 粒子开场），功能全部接真：
//   真登录注册找回(webauth)、11 页真数据(dashboard_api)、真对话(LiquidChat)。口径（демо-leak 铁律同款）：未连后端/未登
//   录=演示数据+「演示数据」徽标；已登录=只真数据、空则诚实空态；工具按钮=把指令真实交办给 AI 团队（绝不摆设）。入口 ?
//   v2（验收后切默认）；旧外壳 ImmersiveHome 保持不动可随时回退。
// ============================================================
import { createContext, useContext, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { setUiPage } from "./uiError";   // 界面出错上报：告诉它当前在哪一页
// 2.0 全站字体：Inter（全球顶级产品 UI 标准·自托管零外网依赖），中文回落苹方/雅黑
import "@fontsource/inter/400.css";
import "@fontsource/inter/500.css";
import "@fontsource/inter/600.css";
import "@fontsource/inter/700.css";
import { api, hasBackend, isLoggedIn, setToken, pwProblem, getApiBase, setApiBase, useApiData, setTwofaSetupHandler } from "./api";
import { updateRememberedPassword } from "./AuthPanel";
import LiquidChat, { MdText, MsgAtts } from "./LiquidChat";
import LiquidPanel, { _kbWant, LaunchList, ChannelsCard, PublishChannelsCard } from "./LiquidModules";
import CrmCard from "./CrmCard";   // 系统上线页「CRM」一组（与系统状态页同一个组件）
import HealthReportModal, { type HealthAct } from "./HealthReportModal";
// 系统页第三版
import { QsBtn, QsCard, QsDot, QsIcon, QsLink, QsPill, QsRow, QsSkelRow, QsStat, QsStatus } from "./SysUI";
import { allRows, launchIdOf, summarize, OVERSEAS_KEYS, DEMO_GO_LIVE, DEMO_LAUNCH_GATES, DEMO_CHANNELS, DEMO_SYSTEM_STATUS, type ReportRow, type OverseasKey,
  PUBLISH_KEYS, DEMO_PUBLISH, type PublishKey, guideSteps } from "./systemReport";
import { openChannelConnect, openPublishConnect } from "./ChannelConnect";
import ConnectionCenter from "./ConnectionCenter";   // 连接中心（系统状态页最上面）
import { openImApp, openImSetup, openOverseas, IM_SETUP, OVERSEAS } from "./ImOpen";
import { openComplianceDoc } from "./ComplianceDoc";
import { FEEDBACK_MAX, FEEDBACK_MSG, FEEDBACK_NOTE, FEEDBACK_PRIVACY, FEEDBACK_TICKET_HINT, sendFeedback } from "./feedback";   // 意见反馈真的发到服务方（结果如实说）
import { openOssLicenses } from "./OssLicenses";   // 开源许可：组件声明 / GPL 书面要约 / 商标声明（生成文件·只读）
import ArgusPage from "./ArgusPage";   // 安全值守（Argus·第 7 位同事·只对老板）
import DataHub from "./DataHub";   // 渠道与数据：邮件 / 短信 / 电商订单 / 收款对账
import DocExtractPanel from "./DocExtractPanel";   // 单据识别（票据拆字段·标黄确认后入台账）
import CloudVisionEstimate from "./CloudVisionEstimate";   // 资料云端看图先估积分
import { BeaconPreviewLink } from "./BeaconPreview";   // C10-5：使用情况上报「看看报了什么」
import ComputeHub from "./ComputeHub";   // 「分析工具」（预置模板 / 公司口径 / 算法库 / 我的计算记录 …）
import BizInsights from "./BizInsights";   // 经营提醒：异常 / 补货 / 应收 / 比价（只提建议·只起草）
import VoucherDrafts from "./VoucherDrafts";   // 凭证草稿：只起草不记账·导出文件给会计导入
import IsolationCenter from "./IsolationCenter";   // 隔离与演练（查毒记录 / 演示企业 / 试算 / 预演 / 演练·只老板）
import { registerPageNav } from "./isoNav";   // 渠道试运行中 → 系统页 / 接入成功页直达「隔离与演练 › 渠道试运行」（只老板能进那一页）
import { confirmFlagCost } from "./CostEstimatePanel";   // 打开开关前先说每月大约多用多少积分
import { openApprovalHistory, openApprovalDetail, DEMO_APPROVALS, setApprovalPreviewHandler, statusLabel } from "./ApprovalSheets";   // 审批记录/单据详情=确定性直显（原丢给 AI）
import { isPubApproval, openContentDraft } from "./ContentCenter";   // 内容中心：对外发布单「批准」→「去预览」
import { ApprovalDot } from "./GoalsPanel";   // 2.0 补接批：侧栏审批新动静红点
import FeishuSetup from "./LiquidFeishuSetup";
import MemoryCompactModal, { demoCompact } from "./MemoryCompactModal";
import SmartGuide from "./SmartGuide";
import { useResponsive } from "./useResponsive";
import NotifyPanel from "./NotifyPanel";
import CapabilityPanel from "./CapabilityPanel";   // 能力权限（c）
import OrgPanel from "./OrgPanel";   // 组织架构（只是数据，不改任何判定·只在 2.0 外壳）
import QuotaPanel from "./QuotaPanel";   // 组织架构：额度（角色 / 个人·只老板·只在 2.0 外壳）
import ApprovalBoxes from "./ApprovalBoxes";   // 审批中心（逐级审批·只在设了组织架构时出现）
import BizHub from "./BizHub";   // 助手与自动化（专项小助手 / 面谈纪要 / 询盘分配 / 自动触发 / 小应用 …）
import TeamPage from "./TeamPage";   // 我的团队（只给有下属的人·只看工作元数据）
import UnifiedSearch from "./UnifiedSearch";   // 一句话搜所有东西
import BizView from "./BizView";   // 业务全景：同一客户 / 订单 / 项目跨系统认成同一个·当前值与依据·按凭证算进度
import { useCommunity, useSetupNeeded } from "./edition";   // 社区版收起充值 / 兑换 / 工单 / 反馈
import { openRecharge } from "./Recharge";   // 在线充值浮层
import AiReport from "./AiReport";   // AI 同事月度表现报告（老板 / 经理）
import SupportPage from "./SupportPage";   // 帮助与工单（人人可用）
import { subscribeSupportOff, supportHidden, supportOffSeen } from "./supportGate";   // 工单与帮助中心关掉后侧栏不再显示入口
import { LANGS } from "./i18n_langs";   // 界面语言注册表
import DelegationPanel from "./DelegationPanel";   // 代批（老板给任何人·上级在开关开着时给自己）
import AdminPanel from "./AdminPanel";   // 管理员与一键收回（只老板）
import ApprovalRulesPanel from "./ApprovalRulesPanel";   // 审批规则积木 + 会签（只老板）
import AutomationPanel from "./AutomationPanel";   // 自动化分级 / 大额线 / 熔断（只老板）
import { useAutoMem } from "./autoMemState";   // 自动记忆读取三态 + 删改失败回滚
import { LoadFail } from "./panelState";
import { openProfilePanel, UserAvatar, MyName } from "./ProfilePage";   // 个人资料（Claude 设置同构）
import { toNotifyView, agentDisplay, type NotifyView } from "./notifyFormat";
import { colon, t, tc, td, tdSeg, tf, tKnown, useLang, tn } from "./i18n";
import { uiConfirm, uiConfirmNote, setConfirmTheme } from "./confirm";
import { applyZoom } from "./SettingsPanel";
import { getLang, setLang } from "./i18n";
import { curText, moneySym, useCurrency } from "./money";   // E4-2 企业本币：金额符号只从这里取（人民币企业与改前逐字节一样）
import CurrencySetting from "./CurrencySetting";   // E4-2 设置页「本币」一行（老板可改·经理只读·读不到三态）
import { copyText } from "./copyText";   // 复制统一 await（权限被拒不再先亮「已复制」再抛未处理 rejection）
import "./hoverguide.css";   // 描边次要按钮 hover / 上传按钮动效 / 悬停引导卡示意动画
import "./calm.css";   // 减法标准：hover/链接下划线等内联样式做不到的状态
import "./buttons.css";   // 全站按钮统一（主/次/危险/禁用·紧贴阴影·发丝细边·双层焦点环）——必须在 calm/hoverguide 之后
import "./porcelain.css";   // 瓷面质感（雾灰底/瓷面卡/细体大数字/刻度与渐变图表/显影入场）
import "./pixel.css";   // 像素化（条/柱/刻度/小图/仪表段=4px 方块）——必须最后
import { installJelly } from "./jelly";
import { demoUnavailable } from "./publicDemo";   // 公开演示版：账户类入口只提示「演示版不可用」（调用点都在 __PUBLIC_DEMO__ 里·正常构建摇树删掉）
import SideGlide, { type NavInfo } from "./SideGlide";
import SegSlide from "./SegSlide";
import Morph from "./Morph";
import WalletCard from "./WalletCard";
import OverviewHero from "./OverviewHero";
import PageFlip from "./PageFlip";
import { BigNum, InViewCount, PixelSpark, RankName } from "./OverviewCharts";
import { PxMeter, PxRing, creditFuel } from "./PixelKit";
import DotMatrix from "./DotMatrix";   // 营收走势点阵粒子图（发紫色看板录屏「粒子可以参考这种」）
import Gauge from "./Gauge";
import { hm, person, QsAva, QsKind, RecList, toDate } from "./listKit";   // 列表页统一做法（审批记录为范例）
import McpSection from "./McpPanel";   // 设置页「已接入的 MCP」（首批只读·老板专属·不能自行添加）
import MemoryReviewSection from "./MemoryReview";   // 待你处理的业务做法 / 与公司规矩冲突的记忆（设置页·老板专属）
import ColleagueHabitsSection, { HabitsNotice } from "./ColleagueHabits";   // 同事性格养成（设置页卡片·老板专属 + 第一次用时的告知）
import AgentStorefrontSection, { STOREFRONT_ON_CONFIRM, STOREFRONT_OFF_CONFIRM } from "./AgentStorefront";   // 设置页「AI 买家前台」（别人的 AI 助手来查商品 / 询盘 / 预约·老板专属·出厂关）
import OpenApiSection from "./OpenApiSection";   // 设置页「开放接口」（钥匙 / 用量 / 文档·老板专属）
import AgentPixel from "./AgentPixel";   // AI 同事像素动态头像
installJelly();   // 果冻按钮：弹簧物理（只作用于 .qk-calm 里的按钮类·减少动态效果时不装）
import { FxProgress, FxSpark, FxBtn, CountUp, SkelOverview, SkelList, installFetchProgress, fxMark, usePageLeave } from "./fx";

type Palette = {
  key: string; name: string;
  bg: string;                      // 页面背景(css)
  dot: [number, number, number];   // 粒子主色 rgb
  dot2?: [number, number, number]; // 有则粒子按画面位置沿 135° 从 dot 渐变到 dot2（白底紫粒子）
  glow: [number, number, number];  // 收束亮斑色 rgb
  light?: boolean;                 // 浅色底（玻璃卡换深字/灰流光/黑按钮）
};

const GOLD: Palette = {
  key: "gold", name: "暖金",
  bg: "radial-gradient(1100px 780px at 50% 42%, #241c14, #0b0806 70%)",
  dot: [232, 195, 122], glow: [255, 226, 170],
};
// 2.0 全站字体：Inter 自托管（Figma/GitHub/Stripe 同款 UI 字体），中文回落苹方(mac)/雅黑UI(win)——单一家族统一层级，消灭
// 混排杂乱。
export const APP_FONT = '"Inter", -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", "PingFang SC", "HarmonyOS Sans SC", "Microsoft YaHei UI", "Microsoft YaHei", sans-serif';

// 白底 + 粒子取原背景的紫→蓝渐变（动画本身不动）
const VIOLET: Palette = {
  key: "violet", name: "紫韵",
  bg: "#ffffff",
  dot: [166, 20, 214], dot2: [43, 23, 230], glow: [124, 58, 237], light: true,
};

const easeInOutCubic = (t: number) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
const easeInOutSine = (t: number) => -(Math.cos(Math.PI * t) - 1) / 2;   // 更绵的缓动（汇聚不冲刺）

// 在线状态呼吸灯（在线=紫光晕·离线=红·参照旧版 ChatHub glow 节奏）：「下载桌面版」带上网页端探到的电脑类型（Chromium 的
// userAgentData·探不到就不带），服务台据此发 Windows ARM 版（RTX Spark 等）/ 普通版 / Mac 版——。
async function desktopInstallKind(): Promise<string> {
  try {
    const ua: any = (navigator as any).userAgentData;
    if (!ua?.getHighEntropyValues) return "desktop_install";
    const v = await ua.getHighEntropyValues(["architecture", "platform"]);
    const plat = String(v?.platform || "").replace(/[^A-Za-z]/g, "").slice(0, 16);
    const arch = String(v?.architecture || "").replace(/[^A-Za-z0-9]/g, "").slice(0, 8);
    return plat && arch ? `desktop_install:${plat}-${arch}` : "desktop_install";
  } catch {
    return "desktop_install";
  }
}

// 点「下载桌面版」原来只给服务台发一条申请（厂商自己点就是自己给自己发）——登录后本来就能换 24 小时签名下载通道（
// /api/dashboard/desktop-feed），直接按电脑类型下对的包；拿不到通道/清单才回落发申请。
async function downloadDesktopDirect(kind: string): Promise<boolean> {
  try {
    const r: any = await api.desktopFeed();
    const base = String(r?.url || "");
    if (!base) return false;
    const plat = kind.split(":")[1] || "";
    const isMac = /mac/i.test(plat) || /Mac/i.test(navigator.platform || "");
    const isArm = /arm/i.test(plat);
    const yml = await fetch(base + (isMac ? "latest-mac.yml" : "latest.yml"), { cache: "no-store" }).then((x) => (x.ok ? x.text() : ""));
    const files = Array.from(yml.matchAll(/url:\s*(\S+)/g)).map((m) => m[1]);
    if (!files.length) return false;
    const pick = isMac
      ? (files.find((f) => (isArm || !/x64/i.test(plat) ? /arm64/ : /x64/).test(f)) || files[0])   // Mac 探不到架构按 M 系列
      : (files.find((f) => (isArm ? /-arm64\.exe$/ : /^(?!.*arm64).*\.exe$/).test(f)) || files[0]);
    window.location.href = base + pick;
    return true;
  } catch {
    return false;
  }
}

// 员工最后登录（今天 / N 天前 / 从未；90 天以上标橙）——口径同老面板 LastLoginLine
const daysAgo = (iso: any): number | null => {
  if (!iso) return null;
  const ms = Date.parse(String(iso));
  return isNaN(ms) ? null : Math.max(0, Math.floor((Date.now() - ms) / 86400000));
};
function LastLogin({ days, dim = "#8d8a99" }: { days: number | null; dim?: string }) {
  const old = days != null && days >= 90;
  return (
    <span style={{ flex: "0 0 auto", fontSize: 12, color: old ? "#c2410c" : dim, whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }}>
      {t("最后登录")} · {days == null ? t("从未") : days === 0 ? t("今天") : `${days} ${t("天前")}`}
    </span>
  );
}
// 上线三道闸演示数据：与系统状态页同一份（systemReport.DEMO_LAUNCH_GATES·留一道「价格红线」待处理，好展示智能建议）
const DEMO_GATES = DEMO_LAUNCH_GATES;
// 快速判断·红线品类建议演示数据（不调真接口）
const DEMO_RL_SUGGEST = { enabled: true, items: [
  { category: "管制化学品", suggestion: "add", reason: "受管制品类，对外报价有合规风险" },
  { category: "日用百货", suggestion: "skip", reason: "普通商品" },
  { category: "办公耗材", suggestion: "skip", reason: "普通商品" },
  { category: "进口食品", suggestion: "unsure", reason: "看你们是否对外报价" },
] };
// 减法标准：卡片右上角的次要按钮渲染成紫色文字链接（Section 往 extra 里注入 true）
const ExtraCtx = createContext(false);
const DOT_ON: CSSProperties = { width: 8, height: 8, borderRadius: "50%", flex: "0 0 auto",
  background: "radial-gradient(circle at 35% 30%, #d6c7fb, #8b5cf6 75%)", animation: "qkGlowP 2.6s ease-in-out infinite" };
const DOT_OFF: CSSProperties = { width: 8, height: 8, borderRadius: "50%", flex: "0 0 auto",
  background: "radial-gradient(circle at 35% 30%, #f5b5b2, #e5484d 75%)", animation: "qkGlowR 2.6s ease-in-out infinite" };

type P = {
  sx: number; sy: number; sz: number;   // 起点（远处散布）
  orbitR: number; phase: number;        // 环形轨道半径/初始相位（加载转圈用）
  wobble: number;                       // 轨道厚度（上下波浪）
  r: number; seed: number;
};

// mode intro=三幕编排一次后 onDone；ambient=登录页背景慢漂浮（无限）
function Particles({ palette, mode, onDone, durationMs = 7800 }: {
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
    const d2 = palette.dot2;
    // 粒子颜色：单色（dot），或按位置沿 135° 渐变（dot→dot2·同原背景渐变方向）
    const rgba = (x: number, y: number, a: number) => {
      if (!d2) return `rgba(${dr},${dg},${db},${a.toFixed(3)})`;
      const k = W && H ? Math.min(1, Math.max(0, (x / W + y / H) / 2)) : 0;
      return `rgba(${Math.round(dr + (d2[0] - dr) * k)},${Math.round(dg + (d2[1] - dg) * k)},${Math.round(db + (d2[2] - db) * k)},${a.toFixed(3)})`;
    };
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
          ctx.fillStyle = rgba(wx, y, a); ctx.fill();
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
        ctx.fillStyle = rgba(px, py, a); ctx.fill();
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
// →表格行逐行浮现)。后按此结构重构正式 Dashboard。权限开关清单（员工与权限页 + 说明弹层共用·提到顶层）
const FLAG_DEFS: Array<[string, string, string]> = [
  ["FF_RBAC", "权限管控", "按角色控制每人可用的 AI 能力"],
  ["FF_CHAT_BOUNDARY", "员工聊天边界", "老板自由对话，员工专注工作、不闲聊"],
  ["FF_SUBAGENTS", "子助手协作", "遇到复杂任务时，AI 同事自动拆分并行处理、加快出结果"],
  ["FF_REVIEWER", "输出审查员", "回复发出前多一轮 AI 质检（更稳但稍慢、多花少量积分；客服恒开不受此开关影响）"],
  ["FF_TOOL_RISK", "高危操作管控", "批量对外触达等高风险动作只允许老板/经理执行（需先开权限管控并绑定员工）"],
  ["FF_CONTEXT_SQUEEZE", "长对话上下文压缩", "聊得很长时自动把早期内容蒸馏成要点、近期原文保留——对话不断档（关闭则维持原样）"],
  ["FF_AUTO_MEMORY", "自动记忆", "对话中自动记下值得长期记住的偏好/规定/事实，后续会话自动带上——条目在设置页可查看、编辑、删除"],
  ["FF_ACTIVITY_LOG", "员工活跃度记录", "记录各员工使用 AI 团队的活跃情况（只记元数据，供员工监控板展示）"],
  ["FF_MONITOR_ALERTS", "监控异常告警", "员工操作触发风险分级时向老板推送提醒（配合员工监控板使用）"],
  ["FF_KB_VISION_LOCAL", "本机识图（资料不出本机）", "扫描件、表格、图表、照片由这台机器上的识别模型读懂后入库——资料不出本机、不花积分（较慢·后台排队处理）"],
  ["FF_KB_VISION", "资料云端看图（更强·资料会发到云端）", "扫描件、图表交云端 AI 读图，更准但资料原文会发到云端并消耗积分；标「机密」的资料无论开关一律不发"],
  ["FF_CONTENT_LOCAL_FIRST", "素材本地优先（原片留在员工电脑）", "视频原片留在员工自己的电脑上，服务器只存缩小版和截图，用于预览和 AI 识别；终版在员工电脑上用 Lucia 应用端出"],
  // 原来只在「团队管理」页有、这页看不到（两页都自称「权限开关」）——两页同一张开关表
  ["FF_GOALS", "长期目标续跑", "给 AI 同事下达跨天任务后，空闲时每半小时自动推进一步（积分预算硬顶）"],
  // 日常对话里同事能上网查天气、新闻、汇率等公开信息
  ["FF_WEB_LOOKUP", "联网查询", "同事遇到天气、新闻、汇率等需要最新情况的公开问题时上网查完再答——搜索词不带公司数据和客户名，每次搜索消耗少量积分"],
  // 计算沙箱（出厂开）：总开关；谁能用在「能力权限」里按角色 / 按人设（出厂老板和经理能用）
  ["FF_COMPUTE_SANDBOX", "写程序算数", "固定功能做不了的统计、画图、读 CAD 图纸时，Atlas 自己写程序在隔离环境里算——不联网、不碰数据库；谁能用在「能力权限」里设（出厂老板和经理能用）"],
  // 多模态识别（各一个总开关·出厂都开）
  ["FF_DOC_VISION", "单据与表格识别", "表格照片还原成 Excel、发票送货单等拆字段（标黄的核对后才入台账）、图表截图还原数据、查盖章签字、认手写——优先在这台机器上识别"],
  ["FF_PUBLISH_REDACT", "对外发布前自动打码", "提交发布审批时，图片里露出的手机号、证件号、车牌、人脸自动打码，老板预览里看到的就是打码后的版本；去不掉就不许提交"],
  ["FF_DIARIZE", "会议录音分人", "会议录音分出谁说的话，纪要按人整理——全在这台机器上做"],
  ["FF_VOICE_REPLY", "AI 用语音回答", "员工在飞书发语音时同事也回一条语音，网页可朗读回复、开车模式自动朗读——声音在这台机器上合成"],
  ["FF_PHOTO_HINT", "上传时提醒重拍", "照片模糊、太暗、反光、拍歪时提醒重拍（只提醒，照样识别）"],
  // 私聊里也能写程序算数（出厂关·团队管理页同名开关·两页对齐）
  ["FF_COMPUTE_IM", "私聊里也能写程序算数", "在飞书、企业微信的私聊里也能让 Atlas 写程序算数（群聊不行）；只认已绑定的本人，且要近 30 天在网页版或桌面端登录过；算出的文件直接发到私聊"],
  // AI 同事月报 / 健康度上报（都出厂开·老板可关）
  ["FF_AI_MONTHLY_REPORT", "AI 同事月报", "统计每位 AI 同事办成多少、转人工多少、被纠正多少（只记次数·不存原文），每月 1 日推给老板和经理"],
  ["FF_HEALTH_BEACON", "使用情况上报", "每天把上线检查进度、按档位的使用人数和次数、各功能用了多少次报给服务方，方便服务方及时帮你解决卡住的地方、把常用的功能做得更好——不含任何姓名、账号、聊天和客户内容"],
  // 界面出错时把出错的位置与类型发给服务方（出厂开·老板可关·团队管理页同名开关·两页对齐）
  ["FF_UI_ERROR_REPORT", "界面出错上报", "界面出错时，把出错的页面名、组件名、错误类型、软件版本号和发生时间自动发给服务方，方便服务方及时发现并修好——不含你输入的内容、聊天内容、客户数据和账号；不花积分"],
  ["FF_SUPPORT", "工单与帮助中心", "员工可以把问题提成工单给服务方并看到回复，也能自己查常见问题和操作视频；关掉后这两页不再显示"],
  // 业务全景·信息不一致的两个子开关（请客户确认出厂关·可信度建议出厂开）
  ["FF_BIZVIEW_ASK_CUSTOMER", "信息不一致时请客户确认", "业务全景发现状态或交期对不上时，备好一条请客户确认的消息草稿（只问情况、不带内部数字），由负责人经现有渠道发出——不会自动发给客户"],
  ["FF_BIZVIEW_TRUST_HINTS", "来源可信度建议", "记下每次信息不一致最后以哪个来源为准，次数够了向老板提建议「以后这类以某某为准？」——老板点头才成为公司规矩，AI 不会自己改规矩"],
  // 员工看自己负责客户的金额（出厂开·只看不改·团队管理页同名开关）
  ["FF_BIZVIEW_STAFF_MONEY", "员工看自己负责客户的金额", "销售等员工在业务全景和 CRM 资料里能看到自己负责客户的订单额、应收、回款和商机金额，以及牵涉这些金额的信息不一致（只能看，不能确认或修改）；别人的客户、汇总报表、出厂价、成本毛利和受管制品类的价格照旧不显示。关掉后金额只给老板和经理看"],
  // 业务全景（出厂开·团队管理页同名开关·两页对齐）
  ["FF_BIZVIEW", "业务全景", "同一个客户、订单、项目在 Lucia、进销存财务、CRM、电商、聊天、单据里的记录认成同一个，按凭证算当前到哪一步、每一项依据是什么；员工只看得到自己负责的客户——只整理本机已有的数据，不花积分"],
  // 客户对话事实整理（出厂开·按积分扣·每天封顶·团队管理页同名开关）
  ["FF_BIZ_FACTS", "客户对话事实整理", "后台从客户在各渠道说的话里整理出验收、付款承诺、交期、数量或规格变更、投诉、竞品、价格异议，放进业务全景供核对——只当参考，改不了系统里的价格和金额；按积分扣（一般每段对话不到 1 个积分），每天封顶"],
  // 记忆把关三项（出厂开·团队管理页同名开关·两页对齐）
  ["FF_MEMORY_BIZ_PRACTICE", "业务做法交老板处理", "同事说到怎么对待客户、合同、钱、交期、审批、对外口径的做法时，AI 不把它记成记忆照着办，而是放到「设置」里「自动记忆」下面等老板决定：定成公司规矩、纠正或忽略——多数不花积分，拿不准的才用少量积分判断一次，每天封顶"],
  ["FF_MEMORY_SKIP_WATCH", "跳过流程计入行为监控", "同事对 AI 说「不用审批」「别提醒法务」「跳过审批流程」这类话时，只记次数与类别进行为监控，不记原话；不花积分"],
  ["FF_MEMORY_RULE_CONFLICT", "记忆与公司规矩冲突提醒", "AI 带上个人记忆或相处习惯之前先和公司规矩比一遍，冲突的那条不再带上并提醒老板一次——多数不花积分，拿不准的才用少量积分判断一次"],
  // 数据中枢：外部系统自建字段的 AI 映射建议（出厂开·按积分·每天封顶·老板确认才生效）
  ["FF_FIELD_MAP_SUGGEST", "字段映射建议", "CRM、ERP 里企业自己加的字段，AI 先建议对到哪个统一字段（只看字段名和去掉具体数字、联系方式的样本特征·按积分·每天封顶）；老板确认后才生效"],
  ["FF_DATA_HEALTH", "数据质量体检", "每天把业务全景体检一遍：可能重复的客户、缺关键信息、太久没更新的来源、两个系统长期说法不同——只提醒不改数据，不花积分；每周在通知中心汇总一次"],
  // ERP 之上的经营增值：经营提醒 / 凭证起草（出厂开）·自动发送催收消息（出厂关）
  ["FF_BIZ_INSIGHTS", "经营提醒", "按公式查毛利率、客户下单、回款、单品销量、退货的异常，给补货、催收、采购比价建议，AI 用人话讲清楚（按积分·每天有上限）；只提建议，不下单、不改任何价格"],
  ["FF_VOUCHER_DRAFT", "凭证起草", "按规则把确认过的发票、对账配上的收款起草成凭证草稿，导出给会计软件导入；只出草稿不入账，永远不写进任何会计软件（老板和经理能用）"],
  ["FF_DUNNING_AUTO_SEND", "自动发送催收消息", "出厂开着。只有本企业接入了自己的邮箱才会发，只发给人发过一次、记下了邮箱的客户；照样先过受管制品检查和风控审批，所催金额达到大额审批线的每封先等老板审批，每天有上限；第一封发出前会提前 24 小时告诉老板。关掉 = 只起草、由人确认后发"],
  // 开放接口（出厂关·团队管理页同名开关·两页对齐）
  ["FF_MCP_SERVER", "AI 工具接入", "员工可以在自己常用的、支持 MCP 的 AI 工具里接入 Lucia（按本人权限问 AI 同事、查知识库、看待办、起草）；打开后员工在个人资料里自己建接入令牌"],
  ["FF_OPEN_API", "开放接口", "企业自己的系统（OA、官网、内部系统）拿钥匙调用自己这套 Lucia 的能力，按积分计费；打开后老板在「设置 → 开放接口」建钥匙"],
  // AI 买家前台（出厂关·老板自己点开）——原来只在设置页它自己那一段里能开，两张开关页上看不到
  ["FF_AGENT_STOREFRONT", "AI 买家前台", "别人的 AI 助手可以查你勾选公开的商品、留询盘、预约和问一般问题；受管制品永远不报价，不能改价也不能免审批；公开哪些商品、每日预算和访问钥匙在「设置 → AI 买家前台」里定"],
  // CRM 连接（出厂开·团队管理页同名开关·两页对齐）
  ["FF_CRM_CONNECT", "CRM 连接", "同步公司 CRM 里的客户、商机和跟进给 AI 同事查；跟进记录和商机修改要本人点确认才写回 CRM；关掉后不再同步，已连接的保留"]];
// 服务端在我们这里（/flags 回 hosted=true）：本机识图按识别用量扣积分——换这一句说明（私有化原样）
const KB_VISION_LOCAL_HOSTED = "扫描件、表格、图表、照片在服务器上识别后入库——资料不发给外部 AI，按识别用量扣积分（较慢·后台排队处理）";
const flagDesc = (fk: string, desc: string, hosted: boolean) => (fk === "FF_KB_VISION_LOCAL" && hosted ? KB_VISION_LOCAL_HOSTED : desc);

// 能力目录（Dashboard 补全批）：六位同事全部对话技能的常驻参考手册。

// 每条 = [技能名, 示例句]；「试一试」直接把示例句发给团队（askTeam0）。
// 这是产品哲学「派活靠说话」的可发现性补丁：技能不做成按钮，但必须让老板知道 AI 会什么。
const CAPABILITY_CATALOG: Array<[string, string, Array<[string, string]>]> = [
  ["Aria", "销售助理", [
    ["报价单", "帮我给客户出一张规范报价单"],
    ["销售话术", "帮我写一段推广话术"],
    ["组合方案", "给这个客户做一套组合方案"],
    ["起草合同", "帮我起草一份销售合同"],
    ["内容工厂 · 批量出稿", "批量写文案：给三个主推产品各出一篇公众号文章和朋友圈短文"],
    ["营销演示", "做一份产品营销演示 PPT"],
    ["产品图", "给新品做一张产品宣传图"],
  ]],
  ["Iris", "客户管家", [
    ["回访提醒", "本周该回访哪些客户"],
    ["跟进邮件", "给最近三个跟进中的客户各写一封跟进邮件"],
    ["记录线索", "记录一条销售线索"],
    ["客户分析", "做一次客户分析，结果同步到台账"],
    ["客户分级调研", "按理想客户画像给现有客户分个级，谁最值得重点跟"],
    ["安排拜访", "帮我安排下周的客户拜访"],
    ["VIP 关怀", "出一份 VIP 客户关怀简报"],
    ["跟进缺口巡检", "查查有哪些客户跟进断档了"],
  ]],
  ["Atlas", "经营驾驶舱", [
    ["经营晨报", "给我来份今天的经营晨报"],
    ["财务报表", "给我一份财务报表"],
    ["月结", "做这个月的月结"],
    ["对账", "对一下这个月的账"],
    ["销售分析", "做一次销售分析"],
    ["库存分析", "做一次库存分析，给出补货建议"],
    ["经营建议", "给我一些经营建议"],
    ["市场观察", "做一轮市场观察，汇报机会池和竞品动态"],
    ["本周小结", "给我本周经营小结"],
  ]],
  ["Nova", "团队中控", [
    ["多任务并行", "同时安排：Aria 出报价 · Iris 发跟进 · Atlas 更新台账"],
    ["召集开会", "召集大家开个会，各自汇报进展，汇总一份纪要给我"],
    ["项目进度", "查一下各项目进度"],
    ["简历筛选", "帮我筛一批简历"],
    ["新客户开发流程", "启动一个新客户开发流程"],
    ["项目交付流程", "启动一个项目交付流程"],
    ["市场调研流程", "启动一轮市场调研流程"],
  ]],
  ["Esther", "老板秘书", [
    ["转达团队", "帮我转告团队：明天上午十点开例会"],
    ["今日动态", "今天团队都干了什么，给我汇总一下"],
  ]],
  ["更多", "研究与资料", [
    ["深度研究", "研究一下这个行业最近的趋势"],
    ["翻译", "把这段话翻译成英文"],
    ["传资料进知识库", "打开知识库板块上传文件，AI 读完随问随答"],
    ["知识库自测", "打开知识库板块跑一次自测，看看 AI 掌握得怎么样"],
  ]],
];

// 减法标准：侧栏每项一枚 15px 线条图标（替代圆点·样稿 .nav svg）
const NAV_ICON: Record<string, string> = {
  "对话中枢": "M4 5h16v11H9l-5 4z", "经营概览": "M3 11l9-7 9 7v9H3z", "经营周报": "M3 20h18M6 16l4-5 3 3 6-7",
  "台账中心": "M6 3h12a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2zM8 8h8M8 12h8",
  "销售协作": "M3 20h18M6 15l4-4 3 3 5-6", "价格管理": "M20 12l-8 8-8-8V4h8zM8.5 8.5h.01", "内容中心": "M4 5h16v14H4zM10 9.5v5l4.5-2.5z", "客户管家": "M12 4a4 4 0 1 1 0 8 4 4 0 0 1 0-8zM4 21a8 8 0 0 1 16 0",
  "项目交付": "M4 7h16v12H4zM9 7V4h6v3", "市场调研": "M11 5a6 6 0 1 1 0 12 6 6 0 0 1 0-12zM20 20l-4-4", "深度研究": "M9 3h6M10 3v6l-5 9a2.5 2.5 0 0 0 2 4h10a2.5 2.5 0 0 0 2-4l-5-9V3",
  "知识库": "M4 4h7a3 3 0 0 1 3 3v13a2 2 0 0 0-2-2H4zM20 4h-3a3 3 0 0 0-3 3", "简历筛选": "M7 3h10a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2zM9 8h6M9 12h6M9 16h3",
  "单据识别": "M6 3h9l4 4v14H6zM14 3v5h5M9 12h6M9 16h6",
  "分析工具": "M4 20V10M10 20V4M16 20v-7M22 20H2",
  "员工与权限": "M9 4.5a3.5 3.5 0 1 1 0 7 3.5 3.5 0 0 1 0-7zM2 20a7 7 0 0 1 14 0M17 11l2 2 3-3", "团队管理": "M9 4.5a3.5 3.5 0 1 1 0 7 3.5 3.5 0 0 1 0-7zM2 20a7 7 0 0 1 14 0M16 4.5a3.5 3.5 0 0 1 0 7M22 20a7 7 0 0 0-4-6.3",
  "审批中心": "M9 11l3 3 8-8M20 12v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11",
  "助手与自动化": "M12 3l1.8 3.7 4 .6-2.9 2.8.7 4L12 12.2 8.4 14.1l.7-4L6.2 7.3l4-.6zM5 20h14M8 17h8",
  "我的团队": "M12 3a3 3 0 1 1 0 6 3 3 0 0 1 0-6zM5 21v-2a4 4 0 0 1 4-4h6a4 4 0 0 1 4 4v2M5 9.5a2 2 0 1 1 0 .01M19 9.5a2 2 0 1 1 0 .01",
  "全局搜索": "M11 4a7 7 0 1 1 0 14 7 7 0 0 1 0-14zM16.5 16.5L21 21",
  "组织管理": "M12 3v4M5 11h14M5 11v4M19 11v4M12 7v4M3 15h4v5H3zM10 15h4v5h-4zM17 15h4v5h-4z",
  "行为监控": "M12 3l8 3v6c0 5-4 8-8 9-4-1-8-4-8-9V6z", "安全值守": "M12 3l8 3v6c0 5-4 8-8 9-4-1-8-4-8-9V6zM12 10v3", "隔离与演练": "M4 4h7v7H4zM13 13h7v7h-7zM13 4h7v7h-7zM4 13h7v7H4z", "成本与用量": "M12 4a8 8 0 1 1 0 16 8 8 0 0 1 0-16zM9 10h6M9 14h6",
  "我的积分": "M3 6h18v12H3zM3 10h18M7 15h3", "AI 同事月报": "M4 20V10M10 20V4M16 20v-7M22 20H2", "帮助与工单": "M12 3a9 9 0 1 1 0 18 9 9 0 0 1 0-18zM9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6V14M12 17.5v.01", "系统上线": "M12 3v9M7 6.5a7 7 0 1 0 10 0",
  "系统状态": "M12 9a3 3 0 1 1 0 6 3 3 0 0 1 0-6zM12 2v3M12 19v3M2 12h3M19 12h3", "设置": "M4 7h10M18 7h2M4 17h4M12 17h8M16 5v4M10 15v4",
  "渠道与数据": "M4 6h16v12H4zM4 7l8 6 8-6",   // 邮件 / 短信 / 电商订单 / 收款对账
  "业务全景": "M3 7l9-4 9 4-9 4zM3 12l9 4 9-4M3 17l9 4 9-4",   // 多层叠在一起＝各系统合成一个视图
  "经营提醒": "M12 3a6 6 0 0 1 6 6v4l2 3H4l2-3V9a6 6 0 0 1 6-6zM10 19a2 2 0 0 0 4 0",
  "凭证草稿": "M6 3h12v18H6zM9 7h6M9 11h6M9 15h3",
};
function NavIcon({ k }: { k: string }) {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"
      strokeLinecap="round" strokeLinejoin="round" style={{ flex: "0 0 auto", opacity: .85 }}><path d={NAV_ICON[k] || "M5 12h14"} /></svg>
  );
}
const HOME_MENU: Array<{ group: string; items: string[] }> = [
  { group: "工作台", items: ["对话中枢", "全局搜索", "经营概览", "经营周报", "台账中心"] },   // 全局搜索=
  { group: "业务", items: ["销售协作", "价格管理", "内容中心", "客户管家", "业务全景", "渠道与数据", "经营提醒", "凭证草稿", "项目交付", "市场调研", "深度研究", "知识库", "单据识别", "简历筛选", "分析工具", "助手与自动化"] },   // 深度研究提为一级入口；价格管理=老板/经理专属（侧栏按角色过滤）
  { group: "管理", items: ["审批中心", "我的团队", "组织管理", "AI 同事月报", "员工与权限", "团队管理", "行为监控", "安全值守", "成本与用量", "我的积分"] },   // 安全值守=Argus（只老板）；审批中心/我的团队=设了组织架构才出现（orgNavOk）；我的积分=11-12 改名（旧名见 LEGACY_PAGE）
  { group: "系统", items: ["系统上线", "系统状态", "隔离与演练", "帮助与工单", "设置"] },   // 隔离与演练 = （只老板）
];
// 2.0 补接批：老面板真身挂进侧栏——按角色过滤（照价格管理写法）。经营周报=老板/经理（weekly-brief 是 _biz_viewer）；团队
// 管理/成本与用量/系统状态的端点全是 boss 专属 → 只给老板。
const MENU_ROLES: Record<string, string[]> = {
  "价格管理": ["boss", "manager"], "经营周报": ["boss", "manager"],
  "团队管理": ["boss"], "成本与用量": ["boss"], "系统状态": ["boss"],
  // 这三页的端点全是老板专属（employees / invite-code / flags / employee-monitor / renew-request 都 _boss_only）——员工进
  // 去只看到假的「全部已关」开关、邀请码「…」、KPI 全「—」，点开关只得「切换失败」。侧栏 / 通知跳转 / 页体三处同用这张表。
  "员工与权限": ["boss"], "行为监控": ["boss"], "我的积分": ["boss"],
  "AI 同事月报": ["boss", "manager"],   // （经营数据可见范围＝老板 + 经理）
  "安全值守": ["boss"],   // Argus 只对老板（接口全部 _boss_only·经理与员工侧栏不出现）
  "渠道与数据": ["boss", "manager"],   // 邮件等接口是 _biz_viewer（接入 / 规则另只给老板）
  "经营提醒": ["boss", "manager"],   // 经营数据只给老板 + 经理（接口 _biz_viewer）
  "隔离与演练": ["boss"],   // 试算 / 预演 / 演练 / 查毒记录全公司视图都只给老板（员工的查毒结果在对话气泡下）
};
// 按能力出现的侧栏页：页面 → 能力组 + 出厂有这项能力的角色。老板把这项能力开给谁，谁的侧栏就出现这一页（也可以把经理的
// 关掉）；后端 team/me 的 nav_caps 给出本人此刻的判定（与该页接口的准入同一个函数），没带 = 与出厂角色口径一样。必须与
// 后端 view_as.PAGES 的 "cap:<能力组>" 一致（锁 test_b4_view_as / test_d4_ui_small）。
const MENU_CAPS: Record<string, { cap: string; roles: string[] }> = {
  "凭证草稿": { cap: "voucher", roles: ["boss", "manager"] },   // C8 能力「凭证起草」（接口 _voucher_user 按能力判）
};
// 通知中心演示数据（重做）：故意复刻 里的「脏原文」（markdown/emoji/内部代号/<UNKNOWN>/AI 客套落款/操作说明长文）——走与
// 真数据同一条清洗（notifyFormat），演示即证明清洗生效。价格只用非受管制品（价格红线：受管制品类任何路径都不出价）。
const _NOW = Math.floor(Date.now() / 1000);
const DEMO_NOTIFY = [
  { id: 107, ts: _NOW - 90, from: "运维", unread: true,
    text: "📋 新审批单 #34｜content_pub｜对外发布须老板确认\n内容：对外发布短视频「新品上架：30 秒看懂使用方法」到 抖音、小红书" },
  { id: 106, ts: _NOW - 240, from: "运维", unread: true,
    text: "📋 新审批单 #39｜client｜改价须经老板审批\n内容：把 Maple Retail 的标品 A-01 协议价改成 ¥42.00\n处理：后台「管理监控 → 待我审批」一键批/驳；或在飞书直接回「批准 39」/「驳回 39」。" },
  { id: 105, ts: _NOW - 1500, from: "orchestrator", unread: true,
    text: "✅ 审批单 #38 老板已批准（签名：Ethan Clarke），Iris 已继续办：\n搞定啦！🎉 **改价已生效** Maple Retail 维C泡腾片 协议价 **¥16.80**，明天起执行。这下就齐活了哦~\n—— 客户管家 Iris" },
  { id: 104, ts: _NOW - 7200, from: "client", unread: true,
    text: "💱 价格取消/撤回：维C泡腾片（P0012）——活动价 ¥18.00 已撤回，详情请到后台价格页核对。" },
  { id: 103, ts: _NOW - 18000, from: "orchestrator", unread: false,
    text: "⏸️ 客户『<UNKNOWN>』的项目交付流程停在第 3 步「方案确认」已 9 天没动，要不要让对口同事跟进一下？" },
  { id: 102, ts: _NOW - 90000, from: "secretary", unread: false,
    text: "积分余额剩 12,000，晨会/巡检等后台任务已自动让路（把积分留给正事）。充值后会自动恢复，无需任何操作。" },
  { id: 101, ts: _NOW - 9 * 86400, from: "sales", unread: false, stale: true,
    text: "Aria 已出好产品图：维C泡腾片" },
];
// 积分页改名「我的积分」：旧页名一律落到新页（老同事回复里的「打开」按钮 / 旧通知 / 别处按名字跳转），不让老用户点了跳
// 空页。所有 setPage 都经 canonPage（LiquidHome 里包了一层），下面这张是唯一的旧名表。
const LEGACY_PAGE: Record<string, string> = { "我的订阅": "我的积分" };
const canonPage = (p: string): string => LEGACY_PAGE[p] || p;
// 通知跳转目标 → 页面（确定性导航·绝不丢给 AI）
const NOTIFY_PAGE: Record<string, string> = {
  approvals: "经营概览", prices: "价格管理", flows: "项目交付", goals: "团队管理", billing: "我的积分", staff: "员工与权限",
  content: "内容中心",   // 本机出片断开后「要改用服务器出片吗」
  golive: "系统上线",    // 对外客服当日名额到顶（网页客服的状态与上线开关在这页）
  argus: "安全值守",     // Argus 的提醒一律去安全值守页（只老板）
  isolation: "隔离与演练",   // 攻防演练发现等去隔离与演练页（只老板）
};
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
// 订单状态生英文→中文（后端台账存英文枚举原样漏到界面·抓的排版问题）：浅色外壳的经营概览=翻页（第 0 页概览 + 六份报告 +
// 订单台账 + 召集开会）。报告页只有点「生成」才发请求（按积分计），打开页面不消耗。[图标, 页名, 发给团队的指令, 一句话
// 说明]
const OV_REPORTS: Array<[string, string, string, string]> = [
  ["📋", "今日晨报", "给我来份今天的经营晨报", "今天的成交、回款、待办和需要你拍板的事，一页看完。"],
  ["📈", "周期报表", "出一份本周周期报表", "本周销售、客户和库存的变化，与上周对比。"],
  ["💰", "财务报表", "给我一份财务报表", "收入、回款、应收账款与费用概况。"],
  ["🗞", "本周小结", "给我本周经营小结", "团队这周做了什么、卡在哪里、下周重点。"],
  ["🔭", "市场观察", "做一轮市场观察，汇报机会池和竞品动态", "机会池与竞品动态，挑出值得跟进的。"],
  ["📦", "库存分析", "做一次库存分析，给出补货建议", "低于安全线的产品和补货建议。"],
];
const OV_ORDERS_IDX = OV_REPORTS.length + 1;
// 订单台账页的演示数据（未登录/无后端）——中性客户名，不带行业词
const OV_DEMO_ORDERS = [
  { date: "2026-10-17", order_id: "SO-20261017-03", customer: "Brightwave Trading", amount: 38600, status: "pending" },
  { date: "2026-10-17", order_id: "SO-20261017-02", customer: "Harbor Mart", amount: 12480, status: "confirmed" },
  { date: "2026-10-17", order_id: "SO-20261017-01", customer: "范例商贸", amount: 56200, status: "paid" },
  { date: "2026-10-16", order_id: "SO-20261016-07", customer: "演示贸易", amount: 9150, status: "shipped" },
  { date: "2026-10-16", order_id: "SO-20261016-04", customer: "Summit Industries", amount: 23800, status: "completed" },
  { date: "2026-10-15", order_id: "SO-20261015-02", customer: "样例百货", amount: 7420, status: "cancelled" },
];
const ORDER_ST_CN: Record<string, string> = {
  shipped: "已发货", completed: "已完成", paid: "已收款", pending: "待处理",
  processing: "处理中", confirmed: "已确认", delivered: "已送达",
  cancelled: "已取消", canceled: "已取消", refunded: "已退款", draft: "草稿",
};
// ── 迷你图表（纯 SVG/div·零依赖·演示数据）──
function Spark({ pts, color }: { pts: number[]; color: string }) {
  return <FxSpark pts={pts} color={color} />;   // 3.0 动效：从左画出 + 面积渐显（fx.tsx）
}
function Bars({ vals, color, dim, labels, calm }: { vals: number[]; color: string; dim: string; labels: string[]; calm?: boolean }) {
  const mx = Math.max(1e-9, ...vals);   // 全 0 月份除以 0 → NaNpx（无效 CSS）→ 柱子整根消失
  return (
    <div style={{ display: "flex", alignItems: "flex-end", gap: 10, height: 120, padding: "6px 2px 0" }}>
      {vals.map((v, i) => (
        <div key={i} style={{ flex: 1, display: "flex", flexDirection: "column", alignItems: "center",
          justifyContent: "flex-end", gap: 6, height: "100%" }}>
          <div style={{ width: "100%", maxWidth: calm ? 26 : 30, height: `${Math.round((v / mx) * 88)}px`, borderRadius: calm ? "5px 5px 2px 2px" : 7,
            // 减法：图表主系列=紫（最新一根），其余浅紫，不做渐变
            background: calm ? (i === vals.length - 1 ? color : "#d9cdf6") : `linear-gradient(180deg, ${color}, ${color}66)`,
            animation: `qkGrow .6s ${(0.3 + i * 0.06).toFixed(2)}s cubic-bezier(.22,.8,.32,1) both` }} />
          <span style={{ fontSize: 11, color: dim }}>{labels[i]}</span>
        </div>
      ))}
    </div>
  );
}
function Donut({ segs, centerTop, centerSub, dim }: { segs: Array<[number, string, string]>; centerTop: string; centerSub: string; dim: string }) {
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
          <span style={{ fontSize: 16, fontWeight: 700 }}>{centerTop}</span>
          <span style={{ fontSize: 11, color: dim }}>{centerSub}</span>
        </div>
      </div>
      <div style={{ display: "grid", gap: 8 }}>
        {segs.map(([v, c, label], i) => (
          <div key={i} style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
            <span style={{ width: 9, height: 9, borderRadius: 3, background: c, flex: "0 0 auto" }} />
            <span style={{ minWidth: 56 }}>{t(label)}</span>
            <span style={{ color: dim }}>{v}%</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function LiquidHome({ accent, me, onLogout, onReplay }: { accent: string; me?: any; onLogout?: () => void; onReplay?: () => void }) {
  useLang();
  const community = useCommunity();
  const flagDefs = community ? FLAG_DEFS.filter(([k]) => k !== "FF_HEALTH_BEACON" && k !== "FF_UI_ERROR_REPORT") : FLAG_DEFS;   // 社区版没有服务方可上报
  useCurrency();   // E4-2：读到企业本币 / 老板在设置里改了 → 整页按新符号重渲染
  installFetchProgress();   // 3.0 进度线：幂等·必须先于下方首屏 useApiData 的请求（effect 里装会漏掉首屏）
  // 黑色数据面板用在暖金、白色用在紫韵；参考 Nexus/Spark 数据面板风。全按钮可点；演示数据；问候显示注册名（正式版取
  // app_users.name，原型先「老板」）。
  const dark = accent === "gold";
  // 必须声明在下方两个 useEffect 之前：依赖数组 [demo] 在渲染期同步求值，放后面=TDZ 整页崩（线上真崩过）
  const demo = !hasBackend() || !isLoggedIn();
  const [page, setPageRaw] = useState("经营概览");
  // 改名兼容：任何入口传进旧页名都落到新页名（canonPage·稳定引用·可放进依赖数组）
  const setPage = useMemo(() => (p: string) => setPageRaw(canonPage(p)), []);
  useEffect(() => { setUiPage(page); }, [page]);   // 界面出错上报：只带当前页面名（侧栏里的名字）
  const [toast, setToast] = useState("");
  const [bell, setBell] = useState(false);
  // 铃铛面板 Esc 关闭已并进下方 closePops 那一个 keydown（K-01：Esc 同时收四类弹层与抽屉·只挂一套）
  const [trendsOpen, setTrendsOpen] = useState(false);
  const [user, setUser] = useState(false);
  const [agentMenu, setAgentMenu] = useState(false);
  const [permsOn, setPermsOn] = useState<Record<string, boolean>>({
    "权限管控": true, "员工聊天边界": true, "子助手协作": true, "输出审查员": false, "高危操作管控": false });
  const [sysOnline, setSysOnline] = useState(true);
  const toastRef = useRef<number>(0);
  const ping = (m?: string) => {
    if (!m) return;   // 没接线的按钮不再冒「演示版」假提示
    const s0 = typeof m === "string" ? m : String((m as any)?.message ?? m);   // 对象绝不进 JSX
    setToast(t(s0));
    window.clearTimeout(toastRef.current);
    toastRef.current = window.setTimeout(() => setToast(""), 1600);
  };
  useEffect(() => {   // 铃铛 60s 轮询（原来登录拉一次，会话中新提醒永远不出现）
    if (demo) return;
    const iv = window.setInterval(() => reloadNc(), 60000);
    return () => window.clearInterval(iv);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [demo]);
  useEffect(() => {   // 开箱引导轮询（30s·ready/none 即停·boss 专属）
    if (demo) return;
    try { if (localStorage.getItem("qk_onb_done") === "1") return; } catch { /* ignore */ }
    let stop = false;
    let iv = 0;
    const tick = async () => {
      try {
        const r: any = await api.onboarding();
        if (stop) return;
        const st0 = r?.state || "none";
        if (st0 === "none") { stop = true; window.clearInterval(iv); return; }
        if (st0 === "ready") {
          try { localStorage.setItem("qk_onb_done", "1"); } catch { /* ignore */ }
          setOnb(null); stop = true; window.clearInterval(iv); return;
        }
        setOnb(r);
      } catch { /* 静默：引导是锦上添花 */ }
    };
    tick();
    iv = window.setInterval(tick, 30000);
    return () => { stop = true; window.clearInterval(iv); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [demo]);
  const onbAct = async (fn: () => Promise<any>) => {
    if (onbBusy) return;
    setOnbBusy(true);
    try {
      const r: any = await fn();
      if (r?.state === "ready") {
        try { localStorage.setItem("qk_onb_done", "1"); } catch { /* ignore */ }
        setOnb(null); ping("就绪！可以开始用了");
      } else if (r?.state) setOnb(r);
    } catch { ping("网络异常，请稍后重试"); }
    setOnbBusy(false);
  };
  // ── 真数据层（2.0 正式版）：演示态=演示数据+徽标；真实态=真接口、空则诚实空态（demo 声明已提前到组件顶部）──
  // 开箱引导（原来整套 Esther 引导状态机只在旧版 ChatHub 渲染，2.0 默认界面零调用——新老板登录后落在满屏「暂无数据」，没人
  // 告诉他第一步干什么）。boss 专属；ready 后自动收起。
  const [onb, setOnb] = useState<any>(null);
  const [onbBusy, setOnbBusy] = useState(false);
  const myRole = demo ? "boss" : (me?.role || "");
  // 浅色外壳里两页合成「台账与价格」一页（PageFlip 翻页）；价格页仍只给老板/经理。page 仍可以是「价格管理」（通知/上线检
  // 查/深链的跳转一处不用改）——浅色下归到「台账中心」这一页并翻到第 2 页；换页过渡/导航高亮/标题都按 pageKey，所以两页之
  // 间翻动不会触发整页淡出重挂。深色主题原样两页。
  const priceOk = MENU_ROLES["价格管理"].includes(myRole);
  const pageKey = !dark && page === "价格管理" ? "台账中心" : page;
  const navLabel = (it: string) => (!dark && it === "台账中心" && priceOk ? "台账与价格" : it);
  const RL: Record<string, string> = { boss: "老板", manager: "经理", sales: "销售", ops: "运营", default: "只读", vendor: "厂商" };
  const { data: sw, loading: swL, live: swOk } = useApiData<any>(api.summary, null);
  const { data: fin } = useApiData<any>(() => api.financial(180), null);
  // 拉含已决的列表（all=1）——待批卡片只取 PENDING；通知面板据此区分「已批准 / 已驳回」，批完的单按续办结果显示
  const { data: appr, reload: reloadAppr } = useApiData<any>(() => api.approvalsList(1), null);
  const apprItems: any[] = appr?.items || [];
  const apprOf = (tk: number) => apprItems.find((r: any) => Number(r.ticket) === Number(tk));
  // 前端半场：飞书批完网页原来要手动刷新才消失——30s 轮询把「待我审批」跨端对齐
  useEffect(() => {
    if (demo) return;
    const iv = setInterval(() => { try { reloadAppr(); } catch { /* 静默 */ } }, 30000);
    return () => clearInterval(iv);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [demo]);
  const { data: sub, reload: reloadSub, loading: subL, live: subOk } = useApiData<any>(api.subscription, null);
  const { data: emp, reload: reloadEmp, loading: empL, live: empOk } = useApiData<any>(api.employees, null);
  // 组织架构：本企业设了组织架构才出现「审批中心」；有下属才出现「我的团队」（旧后端 404 → 都不出现）
  const { data: orgMe } = useApiData<any>(api.teamMe, null);
  const orgNavOk0 = (it: string) => it === "审批中心" ? !!orgMe?.org : it === "我的团队" ? !!orgMe?.has_team : true;
  // 「组织管理」只给管理员 / 老板打开了开关的上级（老板在「员工与权限」里管这些）
  const orgNavOk = (it: string) => it === "组织管理"
    ? !!(orgMe && !orgMe.is_boss && (orgMe.is_admin || orgMe.can_grant || orgMe.can_delegate)) : orgNavOk0(it);
  // 按能力出现的页（MENU_CAPS）——后端给了本人的判定就按它；没给（一样 / 旧后端 / 还没读到）按出厂角色
  const capNavOk = (it: string) => {
    const c = MENU_CAPS[it];
    if (!c) return true;
    if (demo) return true;
    const v = orgMe?.nav_caps?.[c.cap];
    return typeof v === "boolean" ? v : c.roles.includes(myRole);
  };
  const { data: flagsData, reload: reloadFlags } = useApiData<any>(api.flags, null);
  const [supportSeenOff, setSupportSeenOff] = useState(supportOffSeen());
  useEffect(() => subscribeSupportOff(() => setSupportSeenOff(true)), []);
  // App 级开关原来只在挂载时拉一次——在「团队管理」切完回「员工与权限」显示旧值，再点=按过期值取反又给切回去。进这页就重拉
  // （团队管理那页自己每次进入重拉，方向本来就对）
  useEffect(() => { if (!demo && page === "员工与权限" && myRole === "boss") reloadFlags(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [page]);
  useEffect(() => ((MENU_ROLES["隔离与演练"] || ["boss"]).includes(myRole) ? registerPageNav(setPage) : undefined), [myRole, setPage]);
  const { data: mon, reload: reloadMon, loading: monL, live: monOk } = useApiData<any>(() => api.employeeMonitor(7), null);
  // 监控明细=确定性直显（原来 KPI 卡/「逐条核实」全 run() 丢给 AI——AI 工具面里本就没有监控日志数据源，只能诚实拒绝=老板点
  // 什么都弹"我查不了"对话框）
  const [monDetail, setMonDetail] = useState(false);
  const [effView, setEffView] = useState<"members" | "agents">("members");
  // 积分全部流水（确定性直显+可下载·原来 run() 丢给 AI，AI 没有积分账本只能拒绝）
  const [ledgerAll, setLedgerAll] = useState<null | { rows: any[]; loading: boolean; capped?: boolean }>(null);
  // 经营概览「明细 / Top 客户 / 导出」直读接口出表（不扣积分·AI 停用也能看·每次一样）
  const [sheet, setSheet] = useState<null | { title: string; cols: string[]; rows: string[][]; csv?: Array<Array<string | number>>;
    loading: boolean; note?: string; file?: string; right?: number[]; pill?: number; facet?: number; fit?: number[] }>(null);
  const [sheetF, setSheetF] = useState("");   // 明细表按某一列筛选（客户构成=按分级）；换表即清空
  useEffect(() => { setSheetF(""); }, [sheet?.title]);
  useEffect(() => {
    if (!sheet) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setSheet(null); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [sheet]);
  // 确定性说明弹层（WorkBuddy/企业微信接入/权限开关说明——原来 run() 丢给 AI，AI 没有部署配置知识只能反问"你说的是哪个"=全
  // 错）
  const [infoModal, setInfoModal] = useState<"" | "workbuddy" | "wecom" | "flags" | "kefu">("");
  // 整理记忆弹窗（加载过程 + 整理了哪些）/ 智能引导弹窗（按真实进度·导航不丢给 AI）
  const [mcOpen, setMcOpen] = useState(false);
  const [guideOpen, setGuideOpen] = useState(false);
  // 开箱引导状态（老板有没有选「暂不用飞书」/ 资料份数）——系统上线页读一次，「智能引导」弹窗与「快速开始」卡共用
  const [guideOnb, setGuideOnb] = useState<any>(null);
  const loadGuideOnb = () => { if (!demo) api.onboarding().then((r: any) => setGuideOnb(r || null)).catch(() => { /* 读不到：两处都只按检查结果判 */ }); };
  useEffect(() => {
    if (page === "系统上线") loadGuideOnb();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [page, demo, guideOpen]);
  const { data: usage } = useApiData<any>(() => api.usageBreakdown(30), null);
  const { data: prof } = useApiData<any>(api.customerProfiles, null);
  const { data: flowsData, reload: reloadFlows, loading: flowsL, live: flowsOk } = useApiData<any>(api.flows, null);
  const { data: mkWatch, loading: mkL, live: mkOk } = useApiData<any>(() => api.marketWatch(30), null);   // 机会池直读
  const { data: gl, loading: glL, live: glOk, reload: reloadGl, put: putGl } = useApiData<any>(api.goLive, null);
  const { data: lgates, reload: reloadGates, put: putGates } = useApiData<any>(api.launchGates, DEMO_GATES);   // 系统上线页「上线三道闸」（只读展示·不影响上线按钮判定）
  // 就绪检查没过且未上线 →登录后强制落在上线页（跳转不锁——四步本身要去知识库/飞书配置页），других页顶部有回跳条。
  const launchPending = !demo && gl && gl.ready === false && !gl.online;
  const forcedRef = useRef(false);
  useEffect(() => {
    if (launchPending && !forcedRef.current) { forcedRef.current = true; setPage("系统上线"); }
  }, [launchPending]);
  const { data: st, put: putSt } = useApiData<any>(api.systemStatus, null);
  // 海外渠道状态（系统上线页「渠道」补 WhatsApp/Messenger/Instagram/Telegram·读 channels 健康端点·旧后端 404=未连接）
  const { data: chs, loading: chsL, put: putChs, reload: reloadChs } = useApiData<any>(api.channels, DEMO_CHANNELS);
  // 发布渠道（Facebook 主页 / Instagram / Threads 自动发布连接·旧后端 404=未连接）
  const { data: pubs, loading: pubsL, put: putPubs, reload: reloadPubs } = useApiData<any>(api.publishConnectOptions, DEMO_PUBLISH);
  // CRM / 进销存连接：并进页顶「需要处理」/ 健康报告 / 重新检查提示——与连接中心、CRM 卡同一个数
  const { data: conns0, loading: connsL, put: putConns } = useApiData<any>(api.connectionsOverview, { groups: [] });
  const [rcBusy, setRcBusy] = useState(false);   // 上线检查「重新检查」进行中（行=检查中骨架 → 结果依次弹出）
  const [rcPop, setRcPop] = useState(0);
  // 系统上线页「重新体检」/「健康报告」（这两个按钮不许丢给 AI）——确定性重拉同几个只读接口
  const [sysAt, setSysAt] = useState<number>(() => Date.now());   // 最近一次拿到体检/健康数据的时间
  useEffect(() => { setSysAt(Date.now()); }, [gl, lgates, st]);
  const [healthOpen, setHealthOpen] = useState(false);
  const recheckBusy = useRef(false);
  const { data: trendsData } = useApiData<any>(api.trends, null);
  const { data: nc, reload: reloadNc } = useApiData<any>(api.notifyCenter, null);
  const [ncOld, setNcOld] = useState(false);   // 通知中心「更早的」折叠（时间戳批·后端 stale=7 天前·90 天自动清）
  const { data: roi } = useApiData<any>(api.roiToday, null);   // 获得感看板真数据
  const { data: ledg, loading: ledgL, live: ledgOk } = useApiData<any>(api.ledgers, null);
  const { data: roleCaps } = useApiData<any>(api.roleCapabilities, null);
  const { data: evoAvail } = useApiData<any>(api.evolutionAvailable, null);
  const { data: usageSer } = useApiData<any>(() => api.usageSeries(14), null);
  // 积分像素格：「约可用 N 天」= 真实余额 ÷ 近 30 天真实日均用量（成本页同一接口·只有老板有权看）；算不出就不显示
  const { data: costOv, reload: reloadCost } = useApiData<any>(() => (myRole === "boss" ? api.costOverview(30) : Promise.resolve(null as any)), null);
  useEffect(() => { if (myRole === "boss" && !demo) reloadCost(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [myRole]);
  const [openRole, setOpenRole] = useState<string | null>(null);
  const [openCat, setOpenCat] = useState<string | null>(null);   // 能力目录：展开的同事组
  const [monView, setMonView] = useState<"" | "history" | "exp" | "assets">("");
  const [ncOv, setNcOv] = useState<any>(null);
  const [glOv, setGlOv] = useState<boolean | null>(null);
  // 系统页第二版：「价格红线已核对」待处理时的快速判断建议（只读建议·确认仍走原「加红线词」接口）。接口 404（旧后端）
  // /enabled=false/失败 → null=整条不显示。
  const { w: vw } = useResponsive();   // 系统上线两栏：窄于 1100px 合成一栏
  const [rlSug, setRlSug] = useState<any>(null);
  const [rlGen, setRlGen] = useState(0);
  useEffect(() => {
    if (page !== "系统上线") return;
    if (demo) { setRlSug(DEMO_RL_SUGGEST); return; }
    let alive = true;
    api.redlineSuggest().then((r: any) => { if (alive) setRlSug(r?.enabled ? r : null); }).catch(() => { if (alive) setRlSug(null); });
    return () => { alive = false; };
  }, [page, demo, rlGen]);
  const nc2 = ncOv || nc;
  // ── 通知中心（重做·唯一入口=右上角铃铛）──
  const [ncRead, setNcRead] = useState<Record<number, boolean>>({});   // 乐观已读（单条/全部）
  const [ncAll, setNcAll] = useState(false);
  const [apprFocus, setApprFocus] = useState(0);   // 从通知跳到审批：定位并高亮该单
  const ncView: NotifyView[] = useMemo(() => {
    const src: any[] = demo ? DEMO_NOTIFY : (nc2?.items || []);
    const un = Number(nc2?.unread) || 0;
    return src.map((it, i) => toNotifyView(it, i, un)).map(v => (ncAll || ncRead[v.id]) ? { ...v, unread: false } : v);
  }, [demo, nc2, ncRead, ncAll]);
  const ncUnread = ncView.filter(v => v.unread).length;
  useEffect(() => {
    // 从通知跳到审批：等经营概览渲染完 → 滚到该单并高亮 4 秒；单子已不在待批列表=如实说「已处理」
    if (!apprFocus || page !== "经营概览") return;
    const t1 = window.setTimeout(() => {
      const el = document.getElementById(`qk-appr-${apprFocus}`);
      const it0 = apprOf(apprFocus);
      if (el) el.scrollIntoView({ block: "center", behavior: "smooth" });
      else if (it0) ping(`${t("审批单")} #${apprFocus} ${t(statusLabel(it0)[0])}`);   // 按真实状态说（已批准·已办好 / 已驳回…）·列表没拉到/太旧=不猜
    }, 450);
    const t2 = window.setTimeout(() => setApprFocus(0), 4000);
    return () => { clearTimeout(t1); clearTimeout(t2); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [apprFocus, page]);
  useEffect(() => {
    // NotifyWatcher 收到新通知 → 刷新铃铛；点轻提示 → 打开铃铛面板；另 60s 兜底轮询
    const onNew = () => { setNcOv(null); setNcAll(false); try { reloadNc(); } catch { /* 静默 */ } };
    const onOpen = () => { setBell(true); };
    window.addEventListener("qk-notify-new", onNew);
    window.addEventListener("qk-notify-open", onOpen);
    const iv = demo ? 0 : window.setInterval(onNew, 60000);
    return () => { window.removeEventListener("qk-notify-new", onNew); window.removeEventListener("qk-notify-open", onOpen); if (iv) clearInterval(iv); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [demo]);
  useEffect(() => {
    // 演示态：进来 3 秒后弹一条示例轻提示（让人看到「新通知到达」长什么样·每会话一次）
    if (!demo) return;
    try { if (sessionStorage.getItem("qk_demo_toast")) return; sessionStorage.setItem("qk_demo_toast", "1"); } catch { /* ignore */ }
    const t0 = window.setTimeout(() => { try { window.dispatchEvent(new CustomEvent("qk-notify-toast", { detail: { ...DEMO_NOTIFY[0], ttl: 6000 } })); } catch { /* ignore */ } }, 3000);
    return () => clearTimeout(t0);
  }, [demo]);
  // 自动记忆目录（设置页）：拉取 + 编辑/删除的乐观覆盖
  // 读取三态 + 删改失败回滚并提示（autoMemState.ts）——原来读不到显示「暂无条目」、删改失败界面照样显示已删已改
  const amemS = useAutoMem(demo, (m) => ping(m));
  // AI 同事真实在线（30s 轮询·与飞书侧同源探活）
  const [online, setOnline] = useState<Record<string, boolean>>({});
  useEffect(() => {
    if (demo) return;
    let stop = false;
    const load = async () => { try { const r: any = await api.agentsStatus(); if (!stop) setOnline(r?.agents || {}); } catch { /* ignore */ } };
    load();
    const t0 = setInterval(load, 30000);
    return () => { stop = true; clearInterval(t0); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const isOnline = (k: string) => (demo ? true : (online[k] ?? true));
  const snap = (sw?.snapshot || {}) as any;
  // 符号跟企业本币（moneySym·人民币 = 「¥」与改前一样）；这一页原有的缩写规矩（小写 k·一位小数的万）不动
  const wan = (n: any) => { const s = moneySym(); const v = Number(n) || 0; if (getLang() !== "zh") return v >= 1000 ? `${s}${(v / 1000).toFixed(v >= 100000 ? 0 : 1)}k` : `${s}${Math.round(v).toLocaleString()}`; return v >= 10000 ? `${s}${(v / 10000).toFixed(1)}万` : `${s}${Math.round(v).toLocaleString()}`; };
  // 侧栏悬停预览：只放真实数据 + 这一页做什么 + 负责同事；拿不到就只放说明，演示态不放数字
  const NAV_DESC: Record<string, [string, string?]> = {
    "对话中枢": ["说一句话，AI 团队分工去办", "Nova · 中控调度"], "全局搜索": ["一句话搜资料、图片、录音、视频片段和以前的对话"], "经营概览": ["今天的成交、营收、客户和待办一页看全", "Atlas · 经营驾驶舱"],
    "经营周报": ["每周一 08:00 自动生成经营周报", "Atlas · 经营驾驶舱"], "台账中心": ["订单、客户、价格台账集中查看", "Atlas · 经营驾驶舱"],
    "销售协作": ["报价单、合同、话术与产品资料", "Aria · 销售助理"], "价格管理": ["正常价、活动价、协议价统一管理", "Iris · 客户管家"],
    "内容中心": ["图文与短视频：写稿、成片、发布前检查，老板确认后发布", "Aria · 销售助理"],
    "客户管家": ["客户档案、分级、跟进与流失提醒", "Iris · 客户管家"], "项目交付": ["项目进度与交付节点", "Nova · 中控调度"],
    "渠道与数据": ["客户邮件起草后人工确认再发；短信、电商订单与收款对账"],
    "业务全景": ["同一个客户、订单、项目在各系统和渠道里认成同一个，当前到哪一步、依据是什么"],
    "经营提醒": ["毛利、客户下单、回款、销量、退货的异常，补货建议、应收催收与采购比价", "Atlas · 经营驾驶舱"],
    "凭证草稿": ["按规则起草凭证草稿，导出给会计软件导入（只出草稿不入账）", "Atlas · 经营驾驶舱"],
    "市场调研": ["竞品动态与机会池", "Atlas · 经营驾驶舱"], "深度研究": ["跨资料综合研究，出带来源的报告"], "知识库": ["公司资料上传、检索与精读"], "单据识别": ["发票、送货单、快递单、名片等拆字段，核对后入台账"], "分析工具": ["预置分析模板、公司指标口径与计算记录", "Atlas · 经营驾驶舱"],
    "简历筛选": ["简历自动打分排名", "Nova · 中控调度"], "员工与权限": ["成员、角色与登录设备"], "团队管理": ["给 AI 同事下达长期目标"],
    "审批中心": ["待我审批、我发起的、我团队发起的，逐级审批到老板"], "我的团队": ["下属的工作记录（看不到聊天原文）"],
    "组织管理": ["老板交给你管的部门、下属的能力与额度、代批"],
    "行为监控": ["员工操作与敏感行为记录"], "安全值守": ["账号、隐私、攻击与数据去向 24 小时巡查，只告诉老板", "Argus · 安全值守"], "隔离与演练": ["先试一遍、看清楚再动真的：查毒记录、演示企业、试算与预演"],
    "成本与用量": ["积分消耗与后台任务开关"], "AI 同事月报": ["每位 AI 同事办成多少、转人工多少、被纠正多少、花了多少积分"], "我的积分": ["积分余额、用量与充值（只按积分消耗）"],
    "系统上线": ["上线检查与对客开关"], "帮助与工单": ["常见问题、操作视频，以及提给服务方的工单"], "系统状态": ["服务、渠道与智能判断引擎状态"], "设置": ["语言、字号与通知偏好"],
  };
  const navInfo = (it: string): NavInfo | null => {
    const d = navLabel(it) === "台账与价格" ? ["飞书台账一键直达；正常价、活动价、协议价统一管理", "Iris · 客户管家"] as [string, string] : NAV_DESC[it]; if (!d) return null;
    const rows: Array<[string, string]> = [];
    const ss = sw?.snapshot;
    if (!demo) {
      if (it === "经营概览" && ss) {
        if (ss.orders_today_count != null) rows.push([t("今日成交"), `${ss.orders_today_count} ${t("单")}`]);
        if (ss.revenue_mtd != null) rows.push([t("本月营收"), wan(ss.revenue_mtd)]);
        if (Array.isArray(appr?.items) && appr.items.length) rows.push([t("待审批"), `${appr.items.length} ${t("单")}`]);
      }
      if (it === "客户管家" && ss) {
        if (ss.customers_total != null) rows.push([t("客户总数"), `${ss.customers_total} ${tc("家", "客户")}`]);
        if (ss.customers_vip != null) rows.push([t("VIP 客户"), `${ss.customers_vip} ${tc("家", "客户")}`]);
      }
      if (!community && (it === "成本与用量" || it === "我的积分") && pointsTxt !== "—") rows.push([t("积分余额"), pointsTxt]);
    }
    return { desc: t(d[0]), owner: d[1] ? `${t(d[1])} ${t("负责")}` : undefined, rows };
  };
  const sheetDemo = () => ping(t("演示模式 · 登录后可查看真实数据"));
  const sheetFail = (base: { title: string; cols: string[]; file?: string; right?: number[] }) =>
    setSheet({ ...base, rows: [], loading: false, note: t("暂时读取不到，请稍后再试") });
  const openCustSheet = () => {
    if (demo) { sheetDemo(); return; }
    const base = { title: "客户构成", cols: ["客户", "分级"], file: "客户构成", pill: 1, facet: 1 };
    setSheet({ ...base, rows: [], loading: true });
    api.vipCustomers().then((r: any) => {
      const ord = ["VIP", "老客", "新客", "流失"];
      const rk = (x: string) => { const i = ord.indexOf(x); return i < 0 ? 9 : i; };
      const list = ((r?.customers || []) as any[]).map((c) => [String(c.customer_name || ""), String(c.loyalty || "")])
        .sort((a, b) => rk(a[1]) - rk(b[1]));
      const d = r?.dist || {};
      setSheet({ ...base, loading: false, csv: list, rows: list.map(([n, l]) => [td(n), t(l)]),
        note: ord.filter((k) => d[k]).map((k) => `${t(k)} ${d[k]}`).join(" · ") });
    }).catch(() => sheetFail(base));
  };
  const openTopCust = () => {
    if (demo) { sheetDemo(); return; }
    const list = ((fin?.top_customers || []) as any[]).map((c) => [String(c.name || ""), Number(c.orders) || 0, Number(c.revenue) || 0]);
    setSheet({ title: "客户排行", cols: ["客户", "订单数", "成交额"], right: [1, 2], file: "客户排行", loading: false,
      note: t("近 6 个月 · 按成交额排序"), csv: list, rows: list.map((x) => [td(String(x[0])), String(x[1]), wan(x[2])]) });
  };
  // 概览数据卡点开=确定性明细（今日/本月与卡片同口径），绝不丢给 AI
  const openOrdersSheet = (period0?: any) => {
    if (demo) { sheetDemo(); return; }
    const period: "" | "today" | "month" = period0 === "today" || period0 === "month" ? period0 : "";
    const title = period === "today" ? "今日订单" : period === "month" ? "本月订单" : "近 30 天订单";
    const base = { title, cols: ["日期", "单号", "客户", "销售", "订单金额", "状态"], right: [4], file: title, pill: 5, fit: [0, 1, 3] };
    setSheet({ ...base, rows: [], loading: true });
    api.recentOrders(period ? 31 : 30, period).then((r: any) => {
      let os = (r?.orders || []) as any[];
      if (period && !r?.period) {   // 旧后端不认 period：按日期前缀自己筛（自然日/自然月）
        const d = new Date(), ym = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
        const pre = period === "today" ? `${ym}-${String(d.getDate()).padStart(2, "0")}` : ym;
        os = os.filter((o) => String(o.date || "").startsWith(pre));
      }
      const list: Array<Array<string | number>> = os.map((o) => [String(o.date || ""), String(o.order_id ?? ""),
        String(o.customer || ""), String(o.sales || ""), Number(o.amount) || 0,
        ORDER_ST_CN[String(o.status || "").toLowerCase().trim()] || String(o.status || "")]);
      // 合计优先用后端与卡片同一条 SQL 算的数（明细最多 1000 行，自己加会比卡片小）；旧后端没有才自己加
      const sum = r?.total_amount != null ? Number(r.total_amount) : list.reduce((a, x) => a + (Number(x[4]) || 0), 0);
      const cnt = r?.total_count != null ? Number(r.total_count) : list.length;
      setSheet({ ...base, loading: false, csv: list,
        note: period ? `${t("合计")} ${wan(sum)} · ${cnt} ${t("单")}${r?.capped ? ` · ${t("只显示最近的记录")}` : ""}`
          : (r?.capped ? t("只显示最近的记录") : undefined),
        rows: list.map((x) => [String(x[0]).slice(5), String(x[1]), td(String(x[2])), td(String(x[3])), wan(x[4]), t(String(x[5]))]) });
    }).catch(() => sheetFail(base));
  };
  // 库存预警清单（与卡片同阈值）；旧后端没有这个接口 → 回落概览接口里最缺的 5 项
  const openLowStockSheet = () => {
    if (demo) { sheetDemo(); return; }
    const base = { title: "库存预警", cols: ["产品", "品类", "库存"], right: [2], file: "库存预警", fit: [1, 2] };
    setSheet({ ...base, rows: [], loading: true });
    const fill = (items: any[], note?: string) => {
      const list: Array<Array<string | number>> = items.map((x) => [String(x.product || ""), String(x.category || ""), Number(x.stock) || 0]);
      setSheet({ ...base, loading: false, csv: list, note, rows: list.map((x) => [td(String(x[0])), td(String(x[1])), String(x[2])]) });
    };
    api.lowStock().then((r: any) => fill(r?.items || [], `${t("低于安全线")} ${r?.threshold ?? ""}`))
      .catch(() => { const ls: any[] = sw?.low_stock || []; if (ls.length) fill(ls, t("只显示最缺的 5 项")); else sheetFail(base); });
  };
  // 按月营收明细（营收图「明细」）：图上那几根柱子的原数
  const openMonthlySheet = () => {
    if (demo) { sheetDemo(); return; }
    const base = { title: "按月营收", cols: ["月份", "营收"], right: [1], file: "按月营收" };
    const ms: any[] = fin?.monthly || [];
    if (!ms.length) { sheetFail(base); return; }
    const list: Array<Array<string | number>> = ms.map((v: any, i: number) => [String(v?.month ?? i + 1),
      typeof v === "number" ? v * 10000 : Number(v?.revenue ?? v?.amount ?? v?.value ?? 0) || 0]);
    setSheet({ ...base, loading: false, csv: list, rows: list.map((x) => [td(String(x[0])), wan(x[1])]) });
  };
  const kpiOpen = (label: string) => {
    if (label === "今日成交") openOrdersSheet("today");
    else if (label === "本月营收") openOrdersSheet("month");
    else if (label === "客户总数" || label === "活跃客户") openCustSheet();
    else if (label === "库存预警") openLowStockSheet();
    else sheetDemo();
  };
  const downloadSheet = (sh: { title: string; cols: string[]; rows: string[][]; csv?: Array<Array<string | number>>; file?: string }) => {
    // 表格公式注入防护：以 = + - @ 开头的文本前加单引号（客户名等来自外部输入）
    const q = (v: string | number) => {
      if (typeof v === "number") return String(v);
      const x = /^[=+\-@\t\r]/.test(v) ? `'${v}` : v;
      return `"${x.replace(/"/g, '""')}"`;
    };
    const head = sh.cols.map((c) => q(t(c))).join(",") + "\n";
    const body = (sh.csv || sh.rows).map((r) => r.map(q).join(",")).join("\n");
    const blob = new Blob(["\ufeff" + head + body], { type: "text/csv;charset=utf-8" });
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob);
    a.download = `${t(sh.file || sh.title)}_${new Date().toISOString().slice(0, 10)}.csv`; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
  };
  const pointsTxt = demo ? "18,420" : (sub?.points_balance != null ? Number(sub.points_balance).toLocaleString() : "—");
  const fuel0 = demo ? creditFuel(18420, 8420, 18) : (sub?.points_balance != null && costOv?.usage && !costOv.usage.unavailable
    ? creditFuel(Number(sub.points_balance), Number(costOv.usage.total_points) || 0, Number(costOv.usage.days_counted) || 0) : null);
  const fuel = fuel0 ? { ...fuel0, txt: fuel0.days >= 365 ? t("可用一年以上") : tf("约可用 {n} 天", { n: fuel0.days }) } : null;
  // 内容面板（版交互）：功能按钮=鼠标滑过就出内容、点击固定；面板即内容本身（标题=功能名·正文直出），零对话腔。生成走同一
  // 条真实链路，按功能名缓存本次会话。
  const [pendingAsk, setPendingAsk] = useState<string | null>(null);
  const [pendingConv, setPendingConv] = useState<null | { id: string; title: string; msgs: Array<{ role: string; text: string }> }>(null);
  const prefillChat = (text: string) => { setPage("对话中枢"); setPendingAsk(text); };   // 老版 QUICK 逻辑:填输入框不代发
  const [panel, setPanel] = useState<null | { key: string; title: string; pinned: boolean; cmd: string }>(null);
  // 经营概览翻页：离开本页回到第 0 页；订单台账页打开时才读近 30 天订单（只读一次）
  const [ovFlip, setOvFlip] = useState(0);
  const [ovOrders, setOvOrders] = useState<any>(null);
  useEffect(() => { if (page !== "经营概览") setOvFlip(0); }, [page]);
  useEffect(() => {
    if (page !== "经营概览" || ovFlip !== OV_ORDERS_IDX || demo || (ovOrders && !ovOrders.err)) return;   // 读失败的下次翻到再试
    api.recentOrders(30).then((r: any) => setOvOrders(r || { orders: [] })).catch(() => setOvOrders({ err: true }));
  }, [page, ovFlip, demo, ovOrders]);
  // 换页清浮层——原来 pinned 卡片跨页残留（开会卡片飘到台账中心页还在）。只清"开着的框"，panelCache 保留（重开秒显缓存+生
  // 成时间，不重复烧积分）。
  useEffect(() => { setPanel(null); }, [page]);
  const [panelCache, setPanelCache] = useState<Record<string, { text: string; atts: any[]; done: boolean; err?: boolean; at?: number }>>({});
  const panelCacheRef = useRef(panelCache); panelCacheRef.current = panelCache;
  const panelInflight = useRef<Record<string, boolean>>({});
  const hoverTimer = useRef<any>(null);
  // 服务端 conv 只留 [A-Za-z0-9]——中文面板键会被剥成同一个 "panel"，所有面板共用一条服务端历史（生成互相串味+续聊接错上下
  // 文）。djb2 hash 出稳定 ASCII 键。
  const asciiKey = (s0: string) => { let h = 5381; for (let i = 0; i < s0.length; i++) h = ((h << 5) + h + s0.charCodeAt(i)) >>> 0; return h.toString(36); };
  const genPanel = async (key: string, cmd: string, force = false) => {
    const _pc = panelCacheRef.current[key];   // 失败(err)不再终身短路——重开面板可重试
    if ((!force && _pc?.done && !_pc?.err) || panelInflight.current[key]) return;
    panelInflight.current[key] = true;
    setPanelCache((c) => ({ ...c, [key]: { text: "", atts: [], done: false } }));
    if (demo) {
      setTimeout(() => { setPanelCache((c) => ({ ...c, [key]: { text: "演示版 · 登录后这里直接生成真实内容", atts: [], done: true } })); panelInflight.current[key] = false; }, 600);
      return;
    }
    try {
      const cmdL = getLang() === "en" ? cmd + "\n(Please reply in English.)" : getLang() === "ms" ? cmd + "\n(Sila balas dalam Bahasa Melayu.)" : cmd;
      const doneFr = await api.askMulti({ message: cmdL, conv: `panel-${asciiKey(key)}` }, (fr: any) => {
        if (typeof fr?.snap === "string" && fr.snap) setPanelCache((c) => (c[key]?.done ? c : { ...c, [key]: { ...(c[key] || { atts: [] }), text: fr.snap, done: false } }));
      });
      setPanelCache((c) => ({ ...c, [key]: { text: doneFr?.reply || c[key]?.text || "没拿到内容，请稍后再试。",
        atts: Array.isArray(doneFr?.attachments) ? doneFr.attachments : [], done: true, at: Date.now() } }));
    } catch (e1: any) {
      if (e1?.gotFrame) {
        setPanelCache((c) => ({ ...c, [key]: { ...(c[key] || { atts: [] }), text: (c[key]?.text ? c[key].text + "\n\n" : "") + "（连接中断——内容可能已生成一半，稍后重开本面板即可）", done: true, err: true } }));
      } else {
        try {
          const d = await api.ask(getLang() === "en" ? cmd + "\n(Please reply in English.)" : getLang() === "ms" ? cmd + "\n(Sila balas dalam Bahasa Melayu.)" : cmd, "orchestrator");
          setPanelCache((c) => ({ ...c, [key]: { text: d?.reply || "没拿到内容，请稍后再试。",
            atts: Array.isArray(d?.attachments) ? d.attachments : [], done: true } }));
        } catch (e2: any) {
          setPanelCache((c) => ({ ...c, [key]: { text: (e2?.detail && (e2?.status === 402 || e2?.status === 403)) ? String(e2.detail) : "网络异常或服务繁忙，请稍后重试。", atts: [], done: true, err: true } }));
        }
      }
    } finally { panelInflight.current[key] = false; }
  };
  const openPanel = (key: string, title: string, cmd: string, pinned: boolean) => {
    if (hoverTimer.current) { clearTimeout(hoverTimer.current); hoverTimer.current = null; }
    setPanel((p0) => (p0 && p0.key === key ? { ...p0, pinned: p0.pinned || pinned, cmd } : { key, title, pinned, cmd }));
    genPanel(key, cmd);
  };
  // 悬停只开预览框**不再触发生成**——原来悬停 280ms 即发一次真 LLM 调用（烧积分），且悬过即生成让老板以为"点了什么"。有缓
  // 存则直接展示缓存（带生成时间），没缓存给「点击生成」。
  const hoverPanel = (key: string, title: string, cmd: string) => {
    if (hoverTimer.current) clearTimeout(hoverTimer.current);
    hoverTimer.current = setTimeout(() => {
      setPanel((p0) => (p0 && p0.key === key ? p0 : { key, title, pinned: false, cmd }));
    }, 280);
  };
  const cancelHover = () => { if (hoverTimer.current) { clearTimeout(hoverTimer.current); hoverTimer.current = null; } };
  // 兼容既有调用点：run(指令)=打开固定内容面板
  const run = (cmd: string) => { const lb = t(cmd); openPanel(cmd, lb.length > 26 ? lb.slice(0, 26) + "…" : lb, cmd, true); };
  // 老版 askTeam 语义：转交对话中枢直接发出（面板/顶栏零散入口统一走这里）
  const askTeam0 = (t0: string, agent?: string) => { setPage("对话中枢"); setPendingAsk(agent ? `@@${agent}::${t0}` : t0); };
  // 应用内磨砂输入弹层（替换浏览器原生 prompt 丑窗）：tip=标题，onOk 拿到输入值
  const [inputModal, setInputModal] = useState<{ tip: string; placeholder?: string; secret?: boolean; initial?: string; onOk: (v: string) => void } | null>(null);
  const inputModalRef = useRef<HTMLInputElement | null>(null);
  const askRun = (tip: string, tpl: (v: string) => string) => {
    setInputModal({ tip, onOk: (v) => { if (v.trim()) askTeam0(tpl(v.trim())); } });
  };
  // 通用真实调用：演示态提示、真实态执行并回报结果（失败带后端人话 detail）
  const actBusyRef = useRef(false);   // 防连点：写操作在途时后续点击直接吞掉
  const act = async (fn: () => Promise<any>, okMsg: string, opts?: { confirm?: string }): Promise<any> => {
    if (demo) { ping(okMsg + "（演示）"); fxMark("ok"); return null; }   // fxMark=按钮三态外观信号（不影响逻辑）
    if (opts?.confirm && !(await uiConfirm(opts.confirm))) return null;
    if (actBusyRef.current) return null;
    actBusyRef.current = true;
    try { const r = await fn(); ping(okMsg); fxMark("ok"); return r; }
    catch (e: any) { ping(e?.detail || "操作失败，请重试"); fxMark("fail"); return null; }
    finally { actBusyRef.current = false; }
  };
  // 整理记忆：先用原确认文案确认，再开弹窗（弹窗里调 api.memoryCompact()·参数不变）
  const openCompact = async () => {
    if (mcOpen) return;
    if (!(await uiConfirm("把较早的对话记忆归档整理（不影响台账/知识库），继续？"))) return;
    setMcOpen(true);
  };
  // 换页后定位到页内某块（目标页异步渲染：短轮询几次，找不到就停在页顶）
  const scrollToId = (id: string) => {
    let n = 0;
    const tryIt = () => {
      const el = document.getElementById(id);
      if (el) { try { el.scrollIntoView({ behavior: "smooth", block: "start" }); } catch { /* ignore */ } return; }
      if (++n < 20) window.setTimeout(tryIt, 150);
    };
    window.setTimeout(tryIt, 120);
  };
  // 权限开关（真 flags·失败回滚）
  const [flagsSt, setFlagsSt] = useState<Record<string, boolean>>({});
  useEffect(() => { if (flagsData?.flags) setFlagsSt(flagsData.flags); }, [flagsData]);
  const flagsHosted = !!flagsData?.hosted;
  const toggleFlag = async (name: string, label: string) => {
    if (demo) { setPermsOn(v => ({ ...v, [label]: !v[label] })); ping(`「${t(label)}」${t(permsOn[label] ? "已关闭" : "已开启")}（${t("演示")}）`); return; }
    const next = !flagsSt[name];
    // 中央托管客户可以自己关「素材本地优先」，但关掉后原片要传到服务器、占服务器存储——关之前说清楚
    if (next && !(await confirmFlagCost(name, label))) return;   // 读不到估算 / 不扣积分的直接放行
    // AI 买家前台：开 / 关前的确认与设置页那张卡上的同一句（对外开放的东西，开之前说清楚）
    if (name === "FF_AGENT_STOREFRONT" && !(await uiConfirm(t(next ? STOREFRONT_ON_CONFIRM : STOREFRONT_OFF_CONFIRM)))) return;
    if (name === "FF_CONTENT_LOCAL_FIRST" && !next && !(await uiConfirm(t("关掉后，新加的视频原片会上传到服务器，占用服务器存储，上传大文件也要更久。已经留在员工电脑上的原片不会自动上传：这些视频的终版仍要在放着原片的那台电脑上用 Lucia 应用端出；想让服务器也能出，请在素材里重新上传这段原片，并在剪辑里换成新传的这一段。确定关掉吗？")))) return;
    setFlagsSt(v => ({ ...v, [name]: next }));
    api.setFlag(name, next).then(() => ping(`「${t(label)}」${t(next ? "已开启" : "已关闭")}`))
      .catch(() => { setFlagsSt(v => ({ ...v, [name]: !next })); ping("切换失败，请重试"); });
  };
  // 弹层（改密/绑飞书/接入飞书助手）+ 各真实小件状态
  const [modal, setModal] = useState<"" | "pw" | "claim" | "feishu">("");
  const [pwOld, setPwOld] = useState(""); const [pwNew, setPwNew] = useState(""); const [modalMsg, setModalMsg] = useState("");
  const [claim, setClaim] = useState("");
  const openClaim = async () => {
    if (__PUBLIC_DEMO__) { demoUnavailable(); return; }   // 公开演示版：没有账号可绑
    setModal("claim"); setModalMsg(""); setClaim("");
    if (demo) { setClaim("DEMO01"); return; }
    try { const r: any = await api.feishuClaimCode(); setClaim(r?.code || ""); } catch { setClaim(""); }
  };
  const pwBusyRef = useRef(false);
  const doChangePw = async () => {
    if (demo) { setModalMsg("演示模式 · 登录后可真实修改"); return; }
    if (pwBusyRef.current) return;   // 防连点：双击第二发会报「原密码不对」吓到用户
    const pp = pwProblem(pwNew); if (pp) { setModalMsg(pp); return; }
    pwBusyRef.current = true;
    setModalMsg("提交中…");
    try {
      await api.changePassword(pwOld, pwNew);
      updateRememberedPassword(pwNew);
      setModalMsg("密码已修改"); setPwOld(""); setPwNew("");
    } catch (e: any) { setModalMsg(e?.status === 400 ? "原密码不对" : "修改失败，请重试"); }
    finally { pwBusyRef.current = false; }
  };
  const [decidedAppr, setDecidedAppr] = useState<Record<number, string>>({});
  const [hiddenAppr, setHiddenAppr] = useState<Record<number, boolean>>({});   // 批完先原地变形显示结果 2.6 秒，再从列表收走
  const apprBusyRef = useRef(false);
  const apprWaitRef = useRef(0);   // 等续办结果的轮询次数（封顶·别无限拉）
  // 「有结果的单 8 秒后收走」的计时器按单号各记一个——原来放在 effect 里，5 秒一次的刷新让 effect 重跑、清掉还没到点的 8
  // 秒计时器再重开，只要还有别的单在等结果，已经有结果的单就一直收不走
  const apprHideTimers = useRef<Record<number, number>>({});
  useEffect(() => () => { Object.values(apprHideTimers.current).forEach(id => clearTimeout(id)); apprHideTimers.current = {}; }, []);
  // 批完把同一单号的通知一起标已读（原来只标点的那一条，同一单的「新单 / 催办」还挂着未读）
  const readTicketNotifs = (tk: number) => {
    const ids = ncView.filter(v => v.ticket === Number(tk) && v.unread && v.id).map(v => v.id);
    if (!ids.length) return;
    setNcRead(r => { const o = { ...r }; ids.forEach(i => { o[i] = true; }); return o; });
    if (!demo) ids.forEach(i => { api.notifyCenterRead(i).catch(() => { /* 尽力而为·下次拉取回真 */ }); });
  };
  const decideAppr = async (ticket: number, action: "approve" | "reject", comment?: string): Promise<boolean> => {
    if (apprBusyRef.current) return false;   // 防连点
    // 驳回时给一个可选的批注框（写进批复意见·经办人能看到为什么）；取消 = 不驳
    let note = comment ?? "";
    if (action === "reject" && comment === undefined) {
      const v = await uiConfirmNote(`${t("驳回")} ${t("审批单")} #${ticket}？`, t("批注（可不填）：比如为什么驳回、怎么改再提"));
      if (v === null) return false;
      note = v;
    }
    if (demo) { ping(`${action === "approve" ? "已批准" : "已驳回"}（演示）`); fxMark("ok"); return true; }
    apprBusyRef.current = true;
    try {
      // 组织架构：中间级审批人点「批准」= 同意并上送（后端回 forwarded）——卡片写「已同意并上送」、像驳回一样收走
      const res: any = await api.approvalsDecide(ticket, action, note);
      const done = res?.forwarded ? "forward" : action;
      setDecidedAppr(d => ({ ...d, [ticket]: done })); fxMark("ok");
      readTicketNotifs(ticket);
      apprWaitRef.current = 0;
      // 驳回 / 上送：2.6 秒后从列表收走；批准：留在卡片上显示续办结果（办好 / 没执行 / 失败），有结果后再收走
      if (done !== "approve") window.setTimeout(() => { setHiddenAppr(h => ({ ...h, [ticket]: true })); reloadAppr(); }, 2600);
      else window.setTimeout(() => reloadAppr(), 2600);
      return true;
    }
    catch (e: any) { ping(e?.detail || "操作失败，请重试"); fxMark("fail"); return false; }
    finally { apprBusyRef.current = false; }
  };
  // 批准后等续办结果：有还没出结果的单就 5 秒拉一次列表（最多约 6 分钟）；有结果的 8 秒后从卡片收走
  useEffect(() => {
    if (demo) return;
    const mine = Object.entries(decidedAppr).filter(([, a]) => a === "approve").map(([k]) => Number(k)).filter(k => !hiddenAppr[k]);
    if (!mine.length) return;
    // 有结果 / 账户删除单（没有续办这一步）/ 等了 6 分钟还没结果 → 当作有定论，8 秒后收走（详情与历史记录里仍能查）
    const settled = (k: number) => !!String(apprOf(k)?.outcome || "") || apprOf(k)?.agent === "account" || apprWaitRef.current >= 72;
    const waiting = mine.filter(k => !settled(k));
    const doneNow = mine.filter(k => settled(k));
    doneNow.forEach(k => {   // 每张单只排一次（已排过的不因这次重跑被清掉重来）
      if (apprHideTimers.current[k]) return;
      apprHideTimers.current[k] = window.setTimeout(() => {
        delete apprHideTimers.current[k];
        setHiddenAppr(h => ({ ...h, [k]: true }));
      }, 8000);
    });
    const t2 = waiting.length && apprWaitRef.current < 72 ? window.setTimeout(() => { apprWaitRef.current += 1; reloadAppr(); }, 5000) : 0;
    return () => { if (t2) clearTimeout(t2); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [appr, decidedAppr, hiddenAppr, demo]);
  const apprResult = (tk: number): string => {   // 卡片上批完显示的那句（按续办结果写，不一律说「接着办」）
    if (decidedAppr[tk] === "reject") return t("已驳回");
    if (decidedAppr[tk] === "forward") return t("已同意并上送");
    const it0 = apprOf(tk);
    return it0 && String(it0.outcome || "") ? t(statusLabel(it0)[0]) : t("已批准 · 正在接着办");
  };
  // 内容中心：对外发布单（agent=content_pub）只能在内容中心「预览并确认」里批准——这里一律「去预览」
  const pubTicket = (tk: number) => (demo ? tk === 34 : apprItems.some((r: any) => Number(r.ticket) === Number(tk) && isPubApproval(r)));
  const goPreview = (tk: number) => { openContentDraft({ ticket: Number(tk) }); setBell(false); setPage("内容中心"); };
  useEffect(() => { setApprovalPreviewHandler((it: any) => goPreview(Number(it?.ticket))); return () => setApprovalPreviewHandler(null); });
  const [approving, setApproving] = useState<number | null>(null);
  const [approvedOv, setApprovedOv] = useState<Record<number, string>>({});
  const [inviteOv, setInviteOv] = useState("");
  const [cdkIn, setCdkIn] = useState("");
  const [fbIn, setFbIn] = useState("");
  const fbBusy = useRef(false);   // 意见反馈防连点（回车 + 按钮、慢网时连点会发好几条）
  // 桌面更新常驻卡：气泡几秒即逝，下载/就绪状态改为右下角常驻卡——就绪后给「立即重启安装」真按钮（点「稍后」也会在下次关闭
  // 时自动装上）。
  const [upd, setUpd] = useState<{ st: "downloading" | "ready"; ver?: string; pct?: number } | null>(null);
  // 打开飞书/微信/企业微信（网页端点「打开微信」浏览器弹「此站点正在尝试打开 Weixin」，丑）：统一走 ImOpen——桌面端
  // shell.openExternal（协议白名单·原样）；网页端微信/企业微信=说明浮层、飞书=官方 https applink，不再用 location.href 触
  // 发自定义协议（浏览器询问框的来源）。tip 保留给调用点兼容。
  const openIM = (scheme: string, _tip?: string) => {
    openImApp(scheme.startsWith("weixin") ? "weixin" : scheme.startsWith("wxwork") ? "wxwork" : scheme.startsWith("lark") ? "lark" : "feishu", ping);
  };
  // 设置页「快捷打开」：飞书/Lark 按本实例域名（后端 FEISHU_DOMAIN）显示；海外四通道已接通的直达对话。只在打开设置页时拉
  // 一次（不给每页加请求）；拿不到=飞书 + 四个平台网页版。
  const [imInfo, setImInfo] = useState<{ brand?: string; conns: Record<string, any> } | null>(null);
  useEffect(() => {
    if (page !== "设置" || demo || imInfo) return;
    let alive = true;
    Promise.allSettled([api.feishuSetup(), api.channelConnectOptions()]).then(([fs, ch]) => {
      if (!alive) return;
      const conns: Record<string, any> = {};
      if (ch.status === "fulfilled") for (const c of ((ch.value as any)?.channels || [])) if (c?.connection) conns[c.key] = c.connection;
      setImInfo({ brand: fs.status === "fulfilled" ? String((fs.value as any)?.brand || "") : "", conns });
    });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [page]);
  const isLark = imInfo?.brand === "Lark";
  const checkUpdate = async () => {
    const cur = String(__APP_VERSION__ || "");
    const dk: any = (window as any).qkDesktop;
    if (dk?.checkUpdate) {
      // 桌面端：真检查真下载（electron-updater·发现即后台下载·完成弹「立即重启」·点名）
      ping(`${t("正在检查更新")}…（${t("当前")} v${cur}）`);
      try { await dk.checkUpdate(); } catch { ping(t("暂时查不到版本信息")); }
      return;   // 结果由 onUpdate 事件回报（订阅见下）
    }
    if (demo) { ping(`当前版本 ${cur}（演示模式）`); return; }
    try { const r: any = await api.clientVersion(); ping(r?.version && r.version !== cur ? `${t("有新版本")} ${r.version}（${t("当前")} ${cur}）· ${t("网页端刷新即得")}` : `${t("已是最新")}（${cur}）`); }
    catch { ping("暂时查不到版本信息"); }
  };
  const fmtWhen = (ts: any) => {
    // 时间戳→人话（原先 String(ts).slice(5,16) 把秒级时间戳切成乱码数字）
    const n0 = Number(ts) || 0; if (!n0) return "";
    const d = Date.now() / 1000 - n0;
    if (d < 60) return t("刚刚");
    if (d < 3600) return `${Math.floor(d / 60)} ${t("分钟前")}`;
    if (d < 86400) return `${Math.floor(d / 3600)} ${t("小时前")}`;
    if (d < 172800) return t("昨天");
    const dt = new Date(n0 * 1000);
    return `${String(dt.getMonth() + 1).padStart(2, "0")}-${String(dt.getDate()).padStart(2, "0")}`;
  };
  useEffect(() => {
    // 桌面更新事件 → 顶部气泡如实播报（available/downloaded/none/error·downloading 不刷屏）
    const dk: any = (window as any).qkDesktop;
    if (!dk?.onUpdate) return;
    const off = dk.onUpdate((d: any) => {
      const s = d?.status;
      if (s === "available") { setUpd({ st: "downloading", ver: d?.version, pct: 0 }); pingRef.current(`${t("发现新版本")} v${d?.version || ""} · ${t("正在后台下载")}…`); }
      else if (s === "downloading") setUpd((u) => ({ ...(u || {}), st: "downloading", pct: Math.round(d?.percent || 0) }));
      else if (s === "downloaded") setUpd((u) => ({ ...(u || {}), st: "ready" }));
      else if (s === "none") { setUpd(null); pingRef.current(`${t("已是最新")}（v${String(__APP_VERSION__ || "")}）`); }
      else if (s === "error") { setUpd(null); pingRef.current(t("更新检查失败 · 请稍后再试")); }
    });
    return () => { try { off?.(); } catch { /* ignore */ } };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // 渲染稳定性（根因）：这些原子组件此前每次渲染都换新函数身份 →React 把整棵子树卸载重挂 → 入场动画反复重播=看着像页面闪
  // 刷。收进 useMemo(按 dark 固定)一次成型；ping/run 经 ref 转发拿最新实现，组件身份永不变。
  const pingRef = useRef<any>(ping); pingRef.current = ping;
  const runRef = useRef<any>(run); runRef.current = run;
  const openPanelRef = useRef<any>(openPanel); openPanelRef.current = openPanel;
  const hoverPanelRef = useRef<any>(hoverPanel); hoverPanelRef.current = hoverPanel;
  const cancelHoverRef = useRef<any>(cancelHover); cancelHoverRef.current = cancelHover;
  const prefillRef = useRef<any>(prefillChat); prefillRef.current = prefillChat;
  const UI = useMemo(() => {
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
    // 悬浮层重磨砂（下拉/菜单·雾蒙蒙不透字）
    pop: { background: "linear-gradient(150deg, rgba(44,36,25,.94), rgba(30,24,16,.9))",
      border: "1px solid rgba(255,255,255,.14)",
      boxShadow: "0 28px 80px rgba(0,0,0,.5), inset 0 1px 0 rgba(255,255,255,.14)",
      backdropFilter: "blur(50px) saturate(1.5)", WebkitBackdropFilter: "blur(50px) saturate(1.5)" } as CSSProperties,
  } : {
    // 减法标准（样稿 lucia-calm）：底色只有一种 #f6f5f9；只有一层卡片=白底+1px 细边+圆角 14+几乎无阴影；去玻璃渐变
    // /backdrop-filter/镜面高光/分层投影。悬浮层=不透明白底+中等阴影（不 blur）。瓷面（发概念稿录屏「整体改一下」）：卡=极
    // 淡上亮下暗 + 细白高光边 + 柔散投影（porcelain.css 同一组变量）
    card: { background: "var(--por-card)", border: "1px solid var(--por-edge)", boxShadow: "var(--por-shadow)" } as CSSProperties,
    ink: "#18171d", ink2: "#55535f", ink3: "#8d8a99", body: "#18171d",
    chipBg: "#ffffff", chipBd: "1px solid rgba(22,20,44,.08)", rowLine: "1px solid rgba(22,20,44,.06)",
    hoverBg: "#f1eff6", activeBg: "#f2edfc", activeBd: "1px solid transparent",
    tint: { background: "var(--por-card)", border: "1px solid var(--por-edge)", boxShadow: "var(--por-shadow)" } as CSSProperties,
    acc: "#6d28d9", accSoft: "#f2edfc", grad: "#6d28d9",
    chart2: "#b9a6ee", chart3: "#e4def0",
    // 颜色只给最重要的：徽标默认灰；语义色（成功绿/警示橙）只用于状态
    badge: { g: ["#ecf7ef", "#15803d"], y: ["#fdf1ea", "#c2410c"], n: ["#f3f2f6", "#6b6977"], w: ["#fdf1ea", "#c2410c"] } as Record<string, [string, string]>,
    pop: { background: "#ffffff", border: "1px solid rgba(22,20,44,.07)",
      boxShadow: "0 24px 48px -16px rgba(22,20,44,.26), 0 2px 6px rgba(22,20,44,.06)" } as CSSProperties,
  };
  const glassPill: CSSProperties = dark ? {
    background: "linear-gradient(135deg, rgba(255,255,255,.11), rgba(255,255,255,.03) 60%, rgba(255,255,255,.08))",
    border: "1px solid rgba(255,255,255,.16)",
    boxShadow: "inset 0 1px 0 rgba(255,255,255,.18), 0 4px 14px rgba(0,0,0,.28)",
    backdropFilter: "blur(20px) saturate(1.4)", WebkitBackdropFilter: "blur(20px) saturate(1.4)",
  } : {
    // 减法：原玻璃胶囊 → 纯文字（无底无边无影）；选中态仍由调用方给 1.5px 紫边
    background: "transparent", border: "1px solid transparent", boxShadow: "none",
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
      <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={dark ? T.acc : "currentColor"} strokeWidth="1.7"
        strokeLinecap="round" strokeLinejoin="round">{P[e] || P["📄"]}</svg>
    );
  };
  const Tools = ({ items }: { items: Array<[string, string, any?]> }) => (
    <div style={dark ? { display: "flex", gap: 10, flexWrap: "wrap" } : { display: "flex", gap: "4px 18px", flexWrap: "wrap" }}>
      {items.map(([ic, label, act0], i) => (
        <div key={label}
          onClick={() => (typeof act0 === "function" ? act0()
            : act0?.chat ? prefillRef.current(act0.chat)
            : act0?.hover ? openPanelRef.current(label, label, act0.hover, true)
            : act0 ? openPanelRef.current(label, label, act0, true)
            : pingRef.current(`「${label}」下一批接入`))}
          // 鼠标经过只做高亮，绝不弹浮层（点了才开）
          onMouseEnter={(ev) => { if (dark) ev.currentTarget.style.transform = "translateY(-2px)"; }}
          onMouseLeave={(ev) => { if (dark) ev.currentTarget.style.transform = "none"; cancelHoverRef.current(); }}
          className={dark ? undefined : "qk-tool"}
          style={dark ? { ...glassPill, display: "flex", alignItems: "center", gap: 8,
          padding: "9px 17px", borderRadius: 999, cursor: "pointer", fontSize: 13.8, color: T.ink,
          transition: "transform .18s ease, box-shadow .18s ease",
          animation: `qkUp .45s ${(0.12 + i * 0.05).toFixed(2)}s ease both` }
          // 减法：8 颗胶囊 → 一行灰色文字按钮 + 14px 线条图标（hover 变紫）
          : { display: "inline-flex", alignItems: "center", gap: 6, padding: "4px 0", cursor: "pointer", fontSize: 13,
              color: T.ink2, animation: `qkUp .25s ${Math.min(0.2, i * 0.025).toFixed(3)}s ease both` }}>
          <ToolIcon e={ic} size={dark ? 15 : 14} />{t(label)}
        </div>
      ))}
    </div>
  );
  const Badge = ({ c, children }: any) => (
    <span style={{ flex: "0 0 auto", fontSize: dark ? 12.5 : 11.5, padding: dark ? "4px 12px" : "2px 8px", borderRadius: dark ? 999 : 6,
      background: (T.badge[c] || T.badge.n)[0], color: (T.badge[c] || T.badge.n)[1] }}>{typeof children === "string" ? t(children) : children}</span>
  );
  // 英 / 马界面标题与右上角说明都比中文长一截——放不下时右侧整组换到标题下一行、说明可以折行（原来右侧 flex 不许缩：「
  // Kemas kini evolusi tersedia」被挤成一词一行、说明伸出卡片）。中文界面不加这两条＝与原来一样。
  const hdWrap = getLang() !== "zh";
  const Section = ({ title, extra, children, grow, tint }: any) => (
    // 视觉对齐：浅色卡片几何全站一套——圆角 20、左右内边距 22、标题行定高 32（与系统页 .qs-card 同尺）
    <div style={{ ...(tint ? T.tint : T.card), borderRadius: dark ? 22 : 20, padding: dark ? "18px 20px" : "18px 22px 12px", flex: grow && dark ? 1 : undefined, minHeight: 0,
      // 浅色：grow 不再自己抢高度（flex:1 的基准是 0，两栏等高后会被压扁出滚动条）——由「每栏最后一张卡撑到底」统一补齐
      overflowY: grow && dark ? "auto" : undefined, animation: "qkUp .55s .26s cubic-bezier(.22,.8,.32,1) both" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: dark ? 12 : 6, gap: 12, minHeight: dark ? undefined : 32, ...(hdWrap ? { flexWrap: "wrap", rowGap: 4 } : {}) }}>
        <span style={{ fontSize: dark ? 15.5 : 14.5, fontWeight: dark ? 600 : 650 }}>{typeof title === "string" ? t(title) : title}</span>
        {/* 卡片右上角动作：减法后次要按钮=紫色文字链接（ExtraCtx 告诉 Btn2 自己在角上） */}
        <ExtraCtx.Provider value={!dark}><div style={{ display: "flex", gap: dark ? 8 : 14, alignItems: "center", flex: "0 0 auto", ...(hdWrap ? { flex: "0 1 auto", minWidth: 0, flexWrap: "wrap", rowGap: 6 } : {}) }}>{extra}</div></ExtraCtx.Provider>
      </div>
      {children}
    </div>
  );
  // 按钮三态（3.0）：onClick 返回 promise 的异步按钮自动「转圈→对勾/失败变红→复原」，外观包装零逻辑改动
  const Btn2 = ({ children, primary, onClick }: any) => {
    const inExtra = useContext(ExtraCtx);
    if (!dark) {
      // 减法按钮：主=实心紫（每区最多一个）；次要（含卡片角上）=描边按钮（原灰色纯文字/紫色文字链接→白底 1px 灰紫边·深灰字·高
      // 32·圆角 8·hover 边变紫+浅紫底见 hoverguide.css）
      const st: CSSProperties = primary
        ? { fontSize: 13, fontWeight: 600, padding: inExtra ? "0 14px" : "6px 14px", borderRadius: 8, cursor: "pointer", flex: "0 0 auto",
            background: T.acc, color: "#fff", border: "1px solid transparent", whiteSpace: "nowrap",
            // 视觉对齐：卡片角上的主按钮与次按钮同高 30（原来高 33，把那张卡的标题顶低 1px）
            ...(inExtra ? { height: 30, boxSizing: "border-box", display: "inline-flex", alignItems: "center", gap: 6 } : {}) }
        : { fontSize: inExtra ? 12.5 : 13, fontWeight: 500, height: inExtra ? 30 : 32, boxSizing: "border-box", padding: "0 12px", borderRadius: 8,
            cursor: "pointer", flex: "0 0 auto", display: "inline-flex", alignItems: "center", gap: 6,
            background: "#fff", border: "1px solid #d9d5e3", color: "#2a2733", whiteSpace: "nowrap" };
      return <FxBtn onClick={onClick} className={primary ? "qk-pri" : "qk-obtn"} style={st}>
        {typeof children === "string" ? t(children) : children}</FxBtn>;
    }
    return (
    <FxBtn onClick={onClick} style={{ fontSize: 13.5, padding: "7px 15px", borderRadius: 999,
      cursor: "pointer",
      ...(primary
        ? { background: "linear-gradient(135deg, rgba(139,92,246,.30), rgba(255,255,255,.60) 55%, rgba(109,40,217,.22))",
            border: "1px solid rgba(139,92,246,.45)", color: T.acc, fontWeight: 600,
            boxShadow: "inset 0 1.5px 1px rgba(255,255,255,.9), 0 6px 18px rgba(76,50,160,.18)",
            backdropFilter: "blur(20px) saturate(1.4)", WebkitBackdropFilter: "blur(20px) saturate(1.4)" }
        : { ...glassPill, color: T.ink2 }) }}>{typeof children === "string" ? t(children) : children}</FxBtn>
    );
  };
  const Row2 = ({ i, children, onClick, domId, hl }: any) => (
    // 视觉对齐：浅色行内容左缘=卡片标题左缘（原来多缩进 6px）；高亮底色用负外边距往两侧多铺 8px，字不跟着动
    <div id={domId} onClick={onClick} style={{ display: "flex", alignItems: "center", gap: 14, padding: dark ? "11px 6px" : "11px 0",
      borderTop: i ? T.rowLine : "none", fontSize: 14, cursor: "pointer",
      ...(hl ? { background: T.accSoft, borderRadius: 8, transition: "background .3s ease", ...(dark ? {} : { margin: "0 -8px", padding: "11px 8px" }) } : {}),
      animation: `qkUp .4s ${(0.32 + i * 0.06).toFixed(2)}s ease both`, ["--i" as any]: i || 0 }}>{children}</div>
  );
  // 糖果质感开关（recent.design「Glossy Toggle」·颜色统一紫）：内凹柔光轨道 + 径向渐变发光圆钮 + 回弹滑动
  // 开关键盘也到得了（Tab 聚焦·回车 / 空格切换·读屏报「开关 + 开 / 关」）；没有 onClick 的只是状态展示，不进 Tab 序
  const tgKeys = (on: any, onClick: any) => (onClick ? { role: "switch", "aria-checked": !!on, tabIndex: 0,
    onKeyDown: (e: any) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onClick(e); } } } : {});
  const GToggle = ({ on, onClick }: any) => !dark ? (
    // 减法开关：平面轨道（开=紫/关=浅灰）+ 白圆钮一层细影，去发光/内凹/渐变
    <span onClick={onClick} {...tgKeys(on, onClick)} className={`qk-tg${on ? " on" : ""}`} style={{ width: 36, height: 20, borderRadius: 999, cursor: onClick ? "pointer" : "default",
      position: "relative", flex: "0 0 auto", display: "inline-block", background: on ? T.acc : "#dcd9e4",
      transition: "background .2s ease" }}>
      <span className="qk-tg-k" style={{ position: "absolute", top: 2, left: on ? 18 : 2, width: 16, height: 16, borderRadius: "50%", background: "#fff",
        boxShadow: "0 1px 2px rgba(20,16,40,.2)", transition: "left .5s cubic-bezier(.34, 1.7, .5, 1)" }} />
    </span>
  ) : (
    <span onClick={onClick} {...tgKeys(on, onClick)} style={{ width: 46, height: 26, borderRadius: 999, cursor: onClick ? "pointer" : "default",
      position: "relative", flex: "0 0 auto", display: "inline-block", boxSizing: "content-box",
      background: on
        ? "linear-gradient(180deg, rgba(139,92,246,.34), rgba(167,139,250,.16))"
        : (dark ? "linear-gradient(180deg, #29221a, #241f16)" : "linear-gradient(180deg, #e9e8ef, #f7f7fb)"),
      border: on ? "1px solid rgba(139,92,246,.42)" : (dark ? "1px solid rgba(255,255,255,.1)" : "1px solid rgba(60,60,90,.10)"),
      boxShadow: on
        ? "inset 0 2px 5px rgba(90,50,190,.20), inset 0 -1px 0 rgba(255,255,255,.7), 0 0 16px rgba(139,92,246,.30)"
        : "inset 0 2px 5px rgba(60,60,90,.14), inset 0 -1px 0 rgba(255,255,255,.85)",
      transition: "background .3s ease, box-shadow .3s ease, border-color .3s ease" }}>
      <span style={{ position: "absolute", top: 3, left: on ? 23 : 3, width: 20, height: 20, borderRadius: "50%",
        background: on
          ? "radial-gradient(circle at 32% 28%, #ffffff, #e6dcfc 32%, #a982f2 68%, #7c3aed 100%)"
          : "radial-gradient(circle at 32% 28%, #ffffff, #efeff4 40%, #d3d3de 78%, #bcbcc9 100%)",
        boxShadow: on
          ? "0 2px 7px rgba(80,40,180,.35), inset 0 1px 1px rgba(255,255,255,.95), 0 0 10px rgba(139,92,246,.45)"
          : "0 2px 6px rgba(60,60,90,.26), inset 0 1px 1px rgba(255,255,255,.95)",
        transition: "left .35s cubic-bezier(.34,1.56,.64,1), background .3s ease, box-shadow .3s ease" }} />
    </span>
  );
    return { T, glassPill, ToolIcon, Tools, Badge, Section, Btn2, Row2, GToggle };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dark]);
  const { T, glassPill, ToolIcon, Tools, Badge, Section, Btn2, Row2, GToggle } = UI;
  // 全页同标准（范例=系统上线第二版）：宽屏左宽右窄两栏、每栏自己往下排（没有行网格高矮不一的空洞、状态不再挤在整屏宽长条
  // 最右）；窄于 1100px 合成一栏；深色主题原样单列、原顺序（dark 分支不动）。纯呈现，不碰任何动作。
  const twoCol = (left: any, right: any) => (
    // 视觉对齐：两栏等高（stretch）+ 每栏最后一张卡撑到底（.qk-col，porcelain.css）→ 左右两栏底边齐平
    <div style={{ display: "grid", gap: 18, alignItems: "stretch",
      gridTemplateColumns: vw < 1100 ? "minmax(0, 1fr)" : "minmax(0, 1.6fr) minmax(320px, 1fr)" }}>
      <div className="qk-col" style={{ display: "flex", flexDirection: "column", gap: 18, minWidth: 0 }}>{left}</div>
      <div className="qk-col" style={{ display: "flex", flexDirection: "column", gap: 18, minWidth: 0 }}>{right}</div>
    </div>
  );
  // 台账直开：没接飞书时直接打开配置助手（原来只冒一句「去系统上线页跑配置助手」让人自己找·导航不绕路）
  const openLedger = (u?: string) => {
    if (u) { window.open(u, "_blank"); return; }
    if (demo) { ping("台账还没接上飞书 · 去系统上线页跑配置助手"); return; }
    setModal("feishu");
  };
  const group = HOME_MENU.find(g => g.items.includes(pageKey))?.group || "工作台";
  // 窄屏（<760·仅浅色）：侧栏收进抽屉
  const mobileNav = !dark && vw < 760;
  const [navOpen, setNavOpen] = useState(false);
  // 换页统一收掉顶栏四类弹层（铃铛/用户菜单/海外热门/同事菜单）——原来唯一的「点外面关」在根 onClick，窄屏抽屉里点导航被
  // stopPropagation 拦住到不了根 → 通知面板留在新页顶上像「关不掉」；≤560 全屏面板盖住汉堡键只剩 X。Esc 这一个 keydown =
  // 铃铛 Esc 的唯一实现，扩到四类弹层和抽屉（原来只有明细表和输入弹层认 Esc）。
  const closePops = () => { setBell(false); setUser(false); setAgentMenu(false); setTrendsOpen(false); };
  useEffect(() => { closePops(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [page]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") { closePops(); setNavOpen(false); } };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const navBoxRef = useRef<HTMLDivElement>(null);
  // 视觉对齐：当前项在侧栏可视区外时（矮窗口里「我的积分/系统…」在下面）滚到看得见——原来只露出半截紫色胶囊像一道杂线
  useEffect(() => {
    const box = navBoxRef.current; if (!box || dark) return;
    const on = box.querySelector<HTMLElement>(".qk-nav.on"); if (!on) return;
    const b = box.getBoundingClientRect(), r = on.getBoundingClientRect();
    if (r.top < b.top || r.bottom > b.bottom) box.scrollTop += r.top < b.top ? r.top - b.top - 8 : r.bottom - b.bottom + 8;
  }, [pageKey, dark]);
  const bossName = demo ? t("老板") : td(me?.name || me?.account || t("老板"));
  const h = new Date().getHours();
  const greet = h < 5 ? "夜深了" : h < 11 ? "早上好" : h < 13 ? "中午好" : h < 18 ? "下午好" : "晚上好";
  let mi = 0;
  // 老版面板内嵌：外观=新壳玻璃卡；内容/逻辑=LiquidModules(老版拷贝·零改动)。
  // 面板里的「转交对话」(askTeam) 按老版机制：切到对话中枢并直接替老板发出。
  // 积分流水一行（10-13 列表页统一做法·浅色）：进出图标 + 事项 + 时分（日期在分组头）+ 金额（收入绿色）+ 可选余额
  const ptRow = (r: any, i: number, first: boolean, bal: boolean) => {
    const d = Number(r.delta) || 0;
    return <QsRow key={i} i={i} first={first}
      lead={<span className="qs-ava" style={d > 0 ? { background: "#ecf7ef", color: "#15803d" } : undefined}>{d > 0 ? "+" : "−"}</span>}
      title={<span style={{ fontWeight: 500 }}>{t(String(r.note || r.reason || "用量结算"))}</span>}
      desc={[hm(toDate(r.at || r.ts)), bal && r.balance_after != null ? `${t("余")} ${Number(r.balance_after || 0).toLocaleString()}` : ""].filter(Boolean).join(" · ")}
      right={<span className={`qs-amt${d > 0 ? " up" : ""}`}>{d > 0 ? "+" : ""}{d.toLocaleString()}</span>} />;
  };
  // 流程一行（项目交付 / 行为监控·业务流程共用）：进度环 + 项目名（流程名做标签）+ 当前步与停滞天数 + 状态胶囊（停滞 ≥7 天=需关注）+ 可选「人工推进」
  const flowRow = (fx: any, i: number, first: boolean, canPush: boolean) => {
    const named = !!fx.subject && fx.subject !== "<UNKNOWN>";
    const [a, b] = String(fx.progress || "").split("/").map((x) => Number(x) || 0);
    const pct = b ? Math.min(1, a / b) : fx.status === "done" ? 1 : 0;
    const idle = Number(fx.idle_days) || 0, done = fx.status === "done";
    // 像素化：进度环 → 一圈 12 个方块按进度点亮（完成=绿）
    return <QsRow key={fx.flow_id ?? i} i={i} first={first}
      lead={<span title={fx.progress || ""} style={{ display: "inline-flex" }}><PxRing frac={pct} done={done}>{fx.progress || ""}</PxRing></span>}
      title={<span className="qs-ap-tt">{(fx.flow || fx.template_name) && <QsKind>{t(String(fx.flow || fx.template_name))}</QsKind>}<span style={{ fontWeight: 600 }}>{named ? td(fx.subject) : t("未命名项目")}</span></span>}
      desc={[typeof fx.current_step === "string" && fx.current_step ? t(fx.current_step) : "", !done && idle >= 3 ? `${idle} ${t("天没动")}` : "", hm(toDate(fx.updated_at))].filter(Boolean).join(" · ")}
      right={<>{canPush && !done && named && <QsBtn sm onClick={() => setInputModal({ tip: `「${fx.subject}」当前步完成依据？（留痕用）`, onOk: (v) => {
          if (!v.trim()) return;
          act(() => api.flowAdvance(fx.subject, v.trim()).then((r: any) => { reloadFlows(); return r; }), "已推进到下一步（已留痕）");
        } })}>{t("人工推进")}</QsBtn>}
        <QsPill tone={done ? "ok" : idle >= 7 ? "bad" : "acc"}>{done ? t("已完成") : idle >= 7 ? t("停滞") : t("进行中")}</QsPill></>} />;
  };
  const panelWrap = (k: string) => (
    <div style={{ ...T.card, borderRadius: dark ? 22 : 20, padding: dark ? "22px 26px" : "18px 22px" }}>
      <LiquidPanel k={k} onAsk={(t0: string) => { setPage("对话中枢"); setPendingAsk(t0); }} onNav={setPage} />
    </div>
  );
  const content = () => {
    // 老板专属页（MENU_ROLES）从侧栏之外的入口（通知/旧书签/底部链接）进来时，不再渲染一页假状态——原来 useApiData 对 403 保
    // 持 {}，开关全显「已关」、邀请码「…」、点开关只得「切换失败」
    if (!demo && MENU_ROLES[pageKey] && !MENU_ROLES[pageKey].includes(myRole)) {
      return <div style={{ ...T.card, borderRadius: 20, padding: "28px 24px", fontSize: 13.5, color: T.ink3, textAlign: "center" }}>{t("这一页需要老板权限 · 请用老板账号查看")}</div>;
    }
    // 按能力出现的页同一个守卫——没有这项能力的人从侧栏之外进来（通知 / 旧书签 / 对话里的「打开」）也只看到这一句
    if (MENU_CAPS[pageKey] && !capNavOk(pageKey)) {
      return <div style={{ ...T.card, borderRadius: 20, padding: "28px 24px", fontSize: 13.5, color: T.ink3, textAlign: "center" }}>{t("这一页需要老板给你开通对应的能力 · 请联系老板在「员工与权限」里设置")}</div>;
    }
    switch (pageKey) {
      case "对话中枢":
        return (
          <LiquidChat T={T} dark={dark} glassPill={glassPill} ToolIcon={ToolIcon} MiniOrbit={MiniOrbit}
            demo={demo} isOnline={isOnline} callName={bossName} points={pointsTxt}
            goPage={setPage} pendingAsk={pendingAsk} onAsked={() => setPendingAsk(null)}
            openTarget={(tg) => {   // 对话里控制系统「打开」按钮：页面名 / @pw 修改密码弹窗 / @profile:分区
              if (tg === "@pw") { if (__PUBLIC_DEMO__) { demoUnavailable(); return; } setModal("pw"); setModalMsg(""); return; }
              if (tg.startsWith("@profile:")) {
                const sec = tg.slice(9);
                openProfilePanel({ demo, name: bossName, role: myRole, section: (sec === "account" || sec === "devices" ? sec : "profile") });
                return;
              }
              setPage(tg);
            }}
            pendingConv={pendingConv} onConvOpened={() => setPendingConv(null)} />
        );
      case "台账中心": {
        const realRows: Array<{ name: string; url: string }> = [...(ledg?.ledgers || []), ...(ledg?.specials || [])];
        const baseUrl = ledg?.base || "";
        const DEMO_LEDGERS: Array<[string, string, string]> = [
          ["报价单台账", "126 条", "09:32 Aria 更新"], ["合同台账", "38 条", "昨天 Aria 更新"],
          ["客户跟进台账", "214 条", "08:57 Iris 更新"], ["客户拜访台账", "56 条", "昨天 Iris 更新"],
          ["项目进度台账", "12 条", "08:30 Nova 更新"], ["销售订单台账", "342 条", "今天自动同步"],
          ["市场观察台账", "27 条", "本周 Atlas 更新"], ["审批记录", "33 条", "10:05 更新"],
          ["客户画像台账", "47 条", "昨天 Iris 更新"], ["员工权限台账", "4 条", "上周更新"],
          ["协议价台账", "38 条", "上周 Aria 更新"], ["库存快照台账", "89 条", "今天自动同步"],
          ["产品目录台账", "156 条", "上月更新"], ["线索池台账", "63 条", "昨天 Iris 更新"],
          ["售后记录台账", "21 条", "本周 Ann 更新"], ["晨报归档", "182 条", "今早 Atlas 更新"],
          ["周报归档", "26 条", "周一 Atlas 更新"], ["财务报表台账", "12 条", "本月 Atlas 更新"],
          ["简历库台账", "18 条", "上周 Nova 更新"], ["团队资产台账", "34 条", "昨天更新"]];
        // 浅色：20 张台账从整屏宽长条（「打开 ↗」挤在最右）改成卡内多列格子——同一张白卡、格子无底无边（不卡中卡）；
        // 每格=图标+名称+条数/更新+打开，点击动作与原行逐字同源。
        const ledIco = <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke={T.ink3} strokeWidth="1.8" style={{ flex: "0 0 auto" }}><rect x="3" y="4" width="18" height="16" rx="3" /><path d="M3 9h18M9 9v11" /></svg>;
        const ledCell = (key: string, name: string, meta: string, onClick: () => void) => (
          <div key={key} onClick={onClick} className="qk-tool" style={{ display: "flex", alignItems: "center", gap: 10, padding: "12px 6px",
            borderTop: T.rowLine, cursor: "pointer", minWidth: 0 }}>
            {ledIco}
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontWeight: 600, fontSize: 14, color: T.ink, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{name}</div>
              <div style={{ fontSize: 12.5, color: T.ink3, marginTop: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{meta}</div>
            </div>
            <span style={{ color: T.acc, fontSize: 13, flex: "0 0 auto" }}>{t("打开 ↗")}</span>
          </div>
        );
        const ledGrid: CSSProperties = { display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(300px, 1fr))", columnGap: 28 };
        const ledgerBody = (<>
        <div onClick={() => { if (!demo && baseUrl) window.open(baseUrl, "_blank"); else if (!demo) setModal("feishu"); else ping("演示模式 · 登录后直达飞书"); }}
          style={{ ...T.card, borderRadius: dark ? 14 : 16, padding: dark ? "11px 16px" : "12px 22px",
          display: "flex", gap: 10, alignItems: "center", fontSize: 13.5, cursor: "pointer",
          animation: "qkUp .5s .14s ease both" }}>
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke={dark ? T.acc : T.ink3} strokeWidth="1.8" style={{ flex: "0 0 auto" }}><path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7" /><path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7" /></svg>
          <span style={{ flex: 1, color: T.body }}>{t("AI 干的每件活都自动落进台账，点开直达飞书——数据永远有账可查")}{demo ? ` · ${t("共")} 20 ${t("张")}` : (realRows.length ? ` · ${t("共")} ${tn(realRows.length, "张")}` : "")}</span>
          <span style={{ color: T.acc, flex: "0 0 auto" }}>{t("在飞书打开全部 →")}</span>
        </div>
        <Section grow title={t("全部台账")} extra={<Btn2 onClick={() => act(() => api.ledgersSeedAll(), "已发起一键建齐标准台账（幂等·稍后在飞书查看）", { confirm: "将在飞书自动把标准台账建齐（已存在的跳过），继续？" })}>{t("一键建齐")}</Btn2>}>
          {!dark ? (<>
            {demo ? <div style={ledGrid}>{DEMO_LEDGERS.map((r, i) => ledCell(String(i), t(String(r[0])), `${t(String(r[1]))} · ${t(String(r[2]))}`, () => ping("演示模式 · 登录后点开直达飞书")))}</div> : (<>
              {!realRows.length && (
                <div style={{ fontSize: 13.5, color: T.ink3, padding: "12px 6px", lineHeight: 1.9 }}>
                  {t("台账还没接上飞书——跑一遍")}<span onClick={() => setModal("feishu")} style={{ color: T.acc, cursor: "pointer" }}>{t("「配置助手」")}</span>{t("接入后，")}
                  {t("点右上「一键建齐」即可把标准台账全部建好，AI 干的每件活自动落账、这里点开直达。")}
                </div>
              )}
              {!!realRows.length && <div style={ledGrid}>{realRows.map((r) => ledCell(r.name, t(String(r.name)), t("飞书多维表格"), () => { if (r.url) window.open(r.url, "_blank"); }))}</div>}
            </>)}
          </>) : demo ? DEMO_LEDGERS.map((r, i) => (
            <Row2 key={i} i={i} onClick={() => ping("演示模式 · 登录后点开直达飞书")}>
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke={dark ? T.acc : T.ink3} strokeWidth="1.8" style={{ flex: "0 0 auto" }}><rect x="3" y="4" width="18" height="16" rx="3" /><path d="M3 9h18M9 9v11" /></svg>
              <span style={{ flex: 1, fontWeight: 600 }}>{t(String(r[0]))}</span>
              <span style={{ width: 64, color: T.ink3, fontSize: 13, flex: "0 0 auto" }}>{t(String(r[1]))}</span>
              <span style={{ width: 130, color: T.ink3, fontSize: 13, flex: "0 0 auto" }}>{r[2]}</span>
              <span style={{ color: T.acc, fontSize: 13, flex: "0 0 auto" }}>{t("打开 ↗")}</span>
            </Row2>
          )) : (<>
            {!realRows.length && (
              <div style={{ fontSize: 13.5, color: T.ink3, padding: "12px 6px", lineHeight: 1.9 }}>
                {t("台账还没接上飞书——跑一遍")}<span onClick={() => setModal("feishu")} style={{ color: T.acc, cursor: "pointer" }}>{t("「配置助手」")}</span>{t("接入后，")}
                {t("点右上「一键建齐」即可把标准台账全部建好，AI 干的每件活自动落账、这里点开直达。")}
              </div>
            )}
            {realRows.map((r, i) => (
              <Row2 key={r.name} i={i} onClick={() => { if (r.url) window.open(r.url, "_blank"); }}>
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke={dark ? T.acc : T.ink3} strokeWidth="1.8" style={{ flex: "0 0 auto" }}><rect x="3" y="4" width="18" height="16" rx="3" /><path d="M3 9h18M9 9v11" /></svg>
                <span style={{ flex: 1, fontWeight: 600 }}>{t(String(r.name))}</span>
                <span style={{ color: T.ink3, fontSize: 13, flex: "0 0 auto" }}>{t("飞书多维表格")}</span>
                <span style={{ color: T.acc, fontSize: 13, flex: "0 0 auto" }}>{t("打开 ↗")}</span>
              </Row2>
            ))}
          </>)}
        </Section>
      </>);
        if (dark || !priceOk) return ledgerBody;
        // 浅色：台账 + 价格管理合成一页翻页（PageFlip）；价格页=原样的 PricesDetail 真身（panelWrap("prices")），逻辑零改动
        return (
          <PageFlip label={t("台账与价格")} index={page === "价格管理" ? 1 : 0} onIndex={(i) => setPage(i ? "价格管理" : "台账中心")}
            pages={[
              { key: "ledger", title: t("台账"), badge: demo ? 20 : (realRows.length || undefined), render: () => <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>{ledgerBody}</div> },
              { key: "prices", title: t("价格管理"), render: () => panelWrap("prices") },
            ]} />
        );
      }
      case "经营概览": {
        const onbCard = (!demo && myRole === "boss" && onb && onb.state !== "none") ? (
          <div style={{ ...T.card, borderRadius: dark ? 14 : 16, padding: dark ? "13px 16px" : "13px 22px", display: "flex", gap: 10,
            alignItems: "center", flexWrap: "wrap", animation: "qkUp .5s .05s ease both" }}>
            {dark ? <span style={{ fontSize: 16, flex: "0 0 auto" }}>🧭</span> : <span style={{ flex: "0 0 auto", color: T.acc, display: "flex" }}><ToolIcon e="🧭" size={16} /></span>}
            <span style={{ flex: 1, minWidth: 220, fontSize: 13.5, color: T.body, lineHeight: 1.7 }}>
              {tdSeg(String(onb.message || t("跟我三步把系统用起来：接飞书 → 传资料 → 一键上线")))}</span>
            {String(onb.state).includes("feishu") && (<>
              <Btn2 primary onClick={() => setModal("feishu")}>{t("打开配置助手")}</Btn2>
              <Btn2 onClick={() => onbAct(api.onboardingFeishuRegistered)}>{t("我已注册好飞书")}</Btn2>
              <Btn2 onClick={() => onbAct(api.onboardingSkipFeishu)}>{t("先跳过飞书")}</Btn2>
            </>)}
            {(onb.state === "needs_upload" || onb.state === "still_empty") && (<>
              <Btn2 primary onClick={() => setPage("知识库")}>{t("去上传资料")}</Btn2>
              <Btn2 onClick={() => onbAct(api.onboardingUploadedDone)}>{t("我已上传完成")}</Btn2>
            </>)}
          </div>
        ) : null;
        const roiN = Number(roi?.actions_today || 0), roiR = Number(roi?.replies_today || 0);
        const roiCard = (!demo && (roiN > 0 || roiR > 0)) ? (
          <div style={{ ...T.card, borderRadius: dark ? 14 : 16, padding: dark ? "11px 16px" : "12px 22px", display: "flex", gap: 10,
            alignItems: "center", fontSize: 13.5, animation: "qkUp .5s .1s ease both" }}>
            {dark ? <span style={{ flex: "0 0 auto" }}>🤖</span> : <span style={{ flex: "0 0 auto", color: T.ink3, display: "flex" }}><ToolIcon e="🤖" size={16} /></span>}
            <span style={{ flex: 1, color: T.body }}>
              {t("AI 今日完成")} {tn(roiN, "项")} · {t("回复")} {tn(roiR, "条")}
              {roiN > 0 ? ` · ${t("约省")} ${(roiN * 10 / 60).toFixed(1)} ${t("小时（按每项 10 分钟粗估）")}` : ""}</span>
          </div>
        ) : null;
        const kpis: Array<{ label: string; value: string; sub: string; up?: boolean; pts?: number[] | null }> = demo ? [
          { label: "今日成交", value: "3 单", sub: "↗ +2 · 较昨日", up: true, pts: [1, 2, 1, 3, 2, 4, 3] },
          { label: "本月营收", value: wan(286000), sub: "↗ +12% · 较上月", up: true, pts: [18, 22, 20, 24, 23, 27, 29] },
          { label: "活跃客户", value: "47 家", sub: "↗ +5 · 本周新增", up: true, pts: [38, 40, 42, 41, 44, 45, 47] },
          { label: "AI 今日完成", value: "126 件", sub: "报价 / 跟进 / 台账", pts: [140, 120, 132, 118, 130, 124, 126] },
        ] : [
          { label: "今日成交", value: snap.orders_today_count != null ? `${snap.orders_today_count} ${t("单")}` : "—", sub: snap.orders_today_amount != null ? `${t("合计")} ${wan(snap.orders_today_amount)}` : "暂无数据" },
          { label: "本月营收", value: snap.revenue_mtd != null ? wan(snap.revenue_mtd) : "—", sub: snap.orders_mtd_count != null ? `${t("订单")} ${snap.orders_mtd_count} ${t("单")}` : "暂无数据" },
          { label: "客户总数", value: snap.customers_total != null ? `${snap.customers_total} ${tc("家", "客户")}` : "—", sub: snap.customers_vip != null ? `VIP ${snap.customers_vip} ${tc("家", "客户")}` : "暂无数据" },   // 单位按「客户」取（英文 customers）
          { label: "库存预警", value: snap.low_stock_count != null ? `${tn(snap.low_stock_count, "项")}` : "—", sub: snap.low_stock_threshold != null ? `${t("低于安全线")} ${snap.low_stock_threshold}` : "暂无数据" },
        ];
        const lowTxt = demo ? tdSeg("畅销单品库存低于安全线 · Harbor Mart 应收账款 15 天未回")
          : (sw?.low_stock || []).map((l: any) => `${l.product} ${t("剩")} ${l.stock}`).join(" · ");
        const apprRows: Array<[number, string]> = demo
          ? [[34, `${t("内容中心")} · ${td("对外发布短视频「新品上架：30 秒看懂使用方法」到 抖音、小红书")}`], [32, `Aria · ${curText(td("Harbor Mart 组合方案 ¥15.8万（超大额线）"))}`], [33, `Iris · ${td("示例赠品申请（返点类需审批）")}`]]
          : apprItems.filter((r: any) => !hiddenAppr[r.ticket] && (String(r.status) === "PENDING" || !!decidedAppr[r.ticket]))
            .map((r: any) => [r.ticket, `${t(agentDisplay(r.agent || ""))} · ${td(r.task || r.reason || "")}${person(r.requester) ? tf("（{x} 提交）", { x: td(person(r.requester)) }) : r.requester_masked ? tf("（{x} 提交）", { x: t("某员工") }) : ""}`]);   // 不露内部代号（client→Iris）·只列待批 + 刚批过等结果的
        // 致命修复：后端 financial_report 的月度字段是 revenue（不是 amount/value）——原映射对不上 → 真实客户柱图恒 0 → 除以 0
        // 得 NaN → 柱子整根不渲染（有钱也显示空图）。
        const months = demo ? [18, 24, 20, 28, 26, 31, 29]
          : (fin?.monthly || []).map((v: any) => (typeof v === "number" ? v : Number(v?.revenue ?? v?.amount ?? v?.value ?? 0) / 10000));
        const mLabels = demo ? ["四", "五", "六", "日", "一", "二", "三"].map((d) => (getLang() === "zh" ? d : t(`周${d}`)))
          : (fin?.monthly || []).map((v: any, i: number) => td(String(v?.month ?? i + 1)).slice(-5));
        const vipN = Number(snap.customers_vip) || 0, allN = Number(snap.customers_total) || 0;
        const vipPct = allN > 0 ? Math.round((vipN / allN) * 100) : 0;
        const topSales = demo ? [["Ethan Clarke", wan(124000)], ["Olivia Hayes", wan(92000)], ["Lucas Grant", wan(70000)]]
          : (fin?.top_sales || []).slice(0, 5).map((r: any) => [r.name, wan(r.revenue ?? r.amount)]);   // 后端字段是 revenue（原读 amount=真实客户恒 ¥0）
        const topSalesN: number[] = demo ? [12.4, 9.2, 7.0] : (fin?.top_sales || []).slice(0, 5).map((r: any) => Number(r.revenue ?? r.amount) || 0);   // 占比条用（第一名=满格）
        const feedRows = demo ? HOME_ROWS
          : (sw?.recent_orders || []).slice(0, 8).map((r: any) => {
              const stCn = ORDER_ST_CN[String(r.status || "").toLowerCase().trim()] || String(r.status || "—");
              return {
                t: String(r.time || "").slice(0, 5), who: r.customer || "客户",
                what: `${t("订单")} ${r.order_id} · ${wan(r.amount)}`, st: stCn,
                c: /取消|退款/.test(stCn) ? "n" : /完成|成交|收款|发货|送达|确认/.test(stCn) ? "g"
                  : /待|中|草稿/.test(stCn) ? "y" : "n" };
            });
        const ovMain = (<>
        {onbCard}
        {roiCard}
        {dark && <Tools items={[["📋", "今日晨报", { hover: "给我来份今天的经营晨报" }], ["📈", "周期报表", { hover: "出一份本周周期报表" }], ["💰", "财务报表", { hover: "给我一份财务报表" }], ["🗞", "本周小结", { hover: "给我本周经营小结" }], ["🔭", "市场观察", { hover: "做一轮市场观察，汇报机会池和竞品动态" }], ["📦", "库存分析", { hover: "做一次库存分析，给出补货建议" }], ["🧾", "订单台账", () => openLedger([...(ledg?.ledgers || []), ...(ledg?.specials || [])].find((x: any) => x.name === "销售订单台账")?.url || ledg?.base)], ["📣", "召集开会", async () => { if (await uiConfirm("召集 AI 团队开一次会并汇总纪要？")) askTeam0("召集大家开个会，各自汇报进展，汇总一份纪要给我"); }]]} />}
        {dark ? (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(215px, 1fr))", gap: 14 }}>
          {kpis.map((k, i) => (
            <div key={k.label} onClick={() => kpiOpen(k.label)} style={{ ...T.tint, borderRadius: 20, padding: "16px 18px", cursor: "pointer", minWidth: 0,
              animation: `qkUp .55s ${(0.16 + i * 0.08).toFixed(2)}s cubic-bezier(.22,.8,.32,1) both` }}>
              <div style={{ fontSize: 13, color: T.ink3, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{t(k.label)}</div>
              <div style={{ display: "flex", alignItems: "flex-end", justifyContent: "space-between", gap: 8, marginTop: 7, minWidth: 0 }}>
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontSize: 23, fontWeight: 700, whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }}><CountUp text={td(String(k.value))} /></div>
                  <div style={{ fontSize: 12.5, marginTop: 3, color: k.up ? T.badge.g[1] : T.ink3, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{t(k.sub)}</div>
                </div>
                {k.pts && <Spark pts={k.pts} color={T.acc} />}
              </div>
            </div>
          ))}
        </div>
        ) : (
        // 瓷面：四个数拆成四张独立瓷面小卡（概念稿 Total Energy / Power 那排），数细而大、单位小而淡；整格仍可点（同一个 run）
        <div className="qk-kpis" style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))", gap: 18 }}>
          {kpis.map((k) => (
            <div key={k.label} className="qk-kpi-tile" onClick={() => kpiOpen(k.label)}>
              <div className="lb">{t(k.label)}</div>
              <div className="val"><BigNum text={td(String(k.value))} /></div>
              <div className="ft">
                <span className={`sub${k.up ? " up" : ""}`}>{t(k.sub)}</span>
                {k.pts && <PixelSpark pts={k.pts} up={!!k.up} />}   {/* 像素化：小折线 → 方块列 */}
              </div>
            </div>
          ))}
        </div>
        )}
        {!!lowTxt && (dark ? (
        <div onClick={openLowStockSheet} style={{ ...T.card, borderRadius: 14, padding: "11px 16px",
          display: "flex", gap: 10, alignItems: "center", fontSize: 13.5, cursor: "pointer",
          borderLeft: "3px solid #d63a2a", animation: "qkUp .5s .2s ease both" }}>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#d63a2a" strokeWidth="2" style={{ flex: "0 0 auto" }}><path d="M12 3 2 20h20Z" /><path d="M12 10v4M12 17h.01" /></svg>
          <span style={{ flex: 1, color: T.body }}>{t("经营提醒：")}{lowTxt}</span>
          <span style={{ color: T.acc, flex: "0 0 auto" }}>{t("让 Atlas 出建议 →")}</span>
        </div>) : (
        // 瓷面：经营提醒=瓷面卡 + 橙色状态点（原整块浅橙底太像警报），文字一行省略
        <div className="qk-alert" onClick={openLowStockSheet} style={{ animation: "qkUp .25s ease both" }}>
          <span className="dot" />
          <span className="k">{t("经营提醒：")}</span><span className="tx">{lowTxt}</span>
          <span className="qk-link" onClick={(e) => { e.stopPropagation(); run("让 Atlas 针对库存预警和应收给出处理建议"); }} style={{ color: "#c2410c", flex: "0 0 auto", fontSize: 12.5, fontWeight: 500 }}>{t("让 Atlas 出建议 →")}</span>
        </div>))}
        {(() => {
          const apprSec = (
        <Section title={t("待我审批")} extra={<Btn2 onClick={() => openApprovalHistory(demo)}>{t("历史记录")}</Btn2>}>
          {!apprRows.length && (dark ? <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 6px" }}>{t("暂无待批事项 · 大额/特批单会出现在这里，也可在飞书直接回「批准 单号」")}</div>
            : <div className="qk-empty"><span className="ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M9 11l3 3 8-8" /><path d="M20 12v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11" /></svg></span>
              <div><b>{t("暂无待批事项")}</b><span className="tx">{t("大额/特批单会出现在这里，也可在飞书直接回「批准 单号」")}</span></div></div>)}
          {apprRows.map(([tk, txt], i) => (
            <Row2 key={tk} i={i} domId={`qk-appr-${tk}`} hl={apprFocus === tk} onClick={() => { const it = (demo ? DEMO_APPROVALS : apprItems).find((r: any) => Number(r.ticket) === Number(tk)); if (it) openApprovalDetail(it); }}>
              <span style={{ width: 34, color: T.ink3, fontSize: 13, flex: "0 0 auto" }}>#{tk}</span>
              <span style={{ flex: 1, minWidth: 0, color: T.body }}>{txt}</span>
              {/* 减法：驳回=灰色文字在前、批准=实心紫在后（样稿顺序）；两个按钮与调用均不变 */}
              <span onClick={(e: any) => e.stopPropagation()} style={{ display: "flex", flex: "0 0 auto" }}>
              <Morph k={decidedAppr[tk] || "pending"}>{!decidedAppr[tk] ? (
                <span style={{ display: "flex", gap: 6, alignItems: "center", flexDirection: dark ? "row" : "row-reverse" }}>
                {/* 对外发布单只能在内容中心预览里批准：「批准」换成「去预览」（确定性跳页并打开那一条）；驳回保留 */}
                {pubTicket(tk) ? <Btn2 primary onClick={(e: any) => { e?.stopPropagation?.(); goPreview(tk); }}>{t("去预览")}</Btn2>
                  : <Btn2 primary onClick={(e: any) => { e?.stopPropagation?.(); return decideAppr(tk, "approve"); }}>{t("批准")}</Btn2>}
                <Btn2 onClick={(e: any) => { e?.stopPropagation?.(); return decideAppr(tk, "reject"); }}>{t("驳回")}</Btn2>
                </span>
              ) : (
                <span className={`qk-result ${decidedAppr[tk] === "reject" ? "no" : "ok"}`}><i>{decidedAppr[tk] === "reject" ? "✕" : "✓"}</i>
                  {apprResult(tk)}</span>
              )}</Morph>
              </span>
            </Row2>
          ))}
        </Section>
          );
          const revSec = (
          <Section tint title={curText(t(demo ? "近 7 日营收（万元）" : "近月营收（万元）"))} extra={<><Btn2 onClick={openMonthlySheet}>{t("明细")}</Btn2><Btn2 onClick={() => run("给我按月的营收走势分析")}>{t("让 Atlas 分析")}</Btn2></>}>
            {months.length ? (
              dark ? <Bars vals={months} color={T.acc} dim={T.ink3} labels={mLabels} />
                // 点阵粒子图：营收走势=一格格紫点，右上角可切折线
                : <DotMatrix vals={months} labels={mLabels} />
            ) : <div style={{ fontSize: 13.5, color: T.ink3, padding: "20px 4px" }}>{t("暂无营收数据 · 出单后自动出现")}</div>}
          </Section>
          );
          const custSec = (
          <Section tint title={t("客户构成")} extra={<Btn2 onClick={openCustSheet}>{t("明细")}</Btn2>}>
            {demo ? (
              <Donut segs={[[58, T.acc, "连锁"], [27, T.chart2, "单体"], [15, T.chart3, "分销"]]}
                centerTop={dark ? `47 ${tc("家", "客户")}` : "58%"} centerSub={dark ? t("活跃客户") : `${t("连锁")} ${t("占比")}`} dim={T.ink3} />
            ) : allN > 0 ? (
              <Donut segs={[[vipPct, T.acc, "VIP"], [100 - vipPct, T.chart3, "普通"]]}
                centerTop={dark ? `${allN} ${tc("家", "客户")}` : `${vipPct}%`} centerSub={dark ? t("客户总数") : `VIP ${t("占比")}`} dim={T.ink3} />
            ) : <div style={{ fontSize: 13.5, color: T.ink3, padding: "20px 4px" }}>{t("暂无客户数据")}</div>}
          </Section>
          );
          const rankSec = (
          <Section tint title={t("销售排行")} extra={<Btn2 onClick={openTopCust}>{t("Top 客户")}</Btn2>}>
            {!topSales.length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "20px 4px" }}>{t("暂无排行数据")}</div>}
            {topSales.map((r: any, i: number) => dark ? (
              <Row2 key={i} i={i}>
                <span style={{ width: 24, flex: "0 0 auto", fontVariantNumeric: "tabular-nums" }}>{["🥇", "🥈", "🥉"][i] || `${i + 1}`}</span>
                <span style={{ flex: 1, fontWeight: 600 }}>{t(String(r[0]))}</span>
                <span style={{ color: T.ink2, fontSize: 13.5, flex: "0 0 auto" }}>{t(String(r[1]))}</span>
              </Row2>
            ) : (
              // 数据动画：名字下一条占比细条（第一名=满格）依次弹出，金额滚动到真实值
              <Row2 key={i} i={i}>
                <span className={`qk-rk-no${i === 0 ? " top" : ""}`}>{i + 1}</span>
                <RankName name={t(String(r[0]))} p={(topSalesN[i] || 0) / Math.max(1e-9, topSalesN[0] || 0)} i={i} />
                <span className="qk-rk-amt"><InViewCount text={t(String(r[1]))} /></span>
              </Row2>
            ))}
          </Section>
          );
          const feedSec = (
        <Section grow title={t("团队最新动态")} extra={<><Btn2 onClick={() => run("把今天团队都干了什么汇总给我")}>{t("让 Nova 汇总")}</Btn2><Btn2 onClick={() => openOrdersSheet()}>{t("导出")}</Btn2></>}>
          {!feedRows.length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 6px" }}>{t("暂无动态 · 团队开工后这里实时更新")}</div>}
          {feedRows.map((r: any, i: number) => (
            <Row2 key={i} i={i}>
              <span style={{ width: getLang() !== "zh" ? 72 : 44, color: T.ink3, fontSize: 13, flex: "0 0 auto", whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }}>{t(String(r.t))}</span>{/* E5-2：英 / 马「Yesterday / Semalam」要 72px */}
              <span title={t(String(r.who))} style={{ width: dark ? 70 : 128, fontWeight: 600, flex: "0 0 auto", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{t(String(r.who))}</span>
              <span style={{ flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", color: T.body }}>{t(String(r.what))}</span>
              <Badge c={r.c}>{t(String(r.st))}</Badge>
            </Row2>
          ))}
        </Section>
          );
          // 浅色：左栏=待我审批+团队动态（行多·要宽），右栏=三张图表竖排（原三列一行·窄屏挤）；深色原样
          return dark ? (<>{apprSec}
            <div style={{ display: "grid", gridTemplateColumns: "1.2fr 1fr 1fr", gap: 14 }}>{revSec}{custSec}{rankSec}</div>
            {feedSec}</>)
            : (<>
              {/* 样板「高级感」：客户构成升级为主角卡（真实客户名册·星图）——浅色外壳不再重复画小圆环；主角卡也是浅色瓷面 */}
              <OverviewHero demo={demo} onDetail={openCustSheet} onAsk={(q) => run(q)} />
              {twoCol(<>{apprSec}{feedSec}</>, <>{revSec}{rankSec}</>)}
            </>);
        })()}
      </>);
        if (dark) return ovMain;
        // 浅色：这一排并进翻页——鼠标经过不再弹任何东西；报告页点「生成」才发请求
        const ovTime = (at?: number) => (at ? new Date(at).toLocaleString([], { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) : "");
        const ovCard = (children: any) => (
          <div style={{ ...T.card, borderRadius: 20, padding: "18px 22px", minHeight: 340, display: "flex", flexDirection: "column", boxSizing: "border-box" }}>{children}</div>
        );
        const ovHead = (ic: string, label: string, right?: any) => (
          <div style={{ display: "flex", alignItems: "center", gap: 10, height: 32 }}>
            <span style={{ color: T.acc, display: "flex", flex: "0 0 auto" }}><ToolIcon e={ic} size={16} /></span>
            <span style={{ fontSize: 15.5, fontWeight: 700, flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{t(label)}</span>
            {right}
          </div>
        );
        const ovReport = (ic: string, label: string, cmd: string, desc: string) => {
          const pc = panelCache[label];
          const busy = !!pc && !pc.done;
          return ovCard(<>
            {ovHead(ic, label, busy
              ? <span style={{ fontSize: 12.5, color: T.ink3, display: "flex", alignItems: "center", gap: 6, flex: "0 0 auto" }}>
                  <span style={{ width: 7, height: 7, borderRadius: "50%", background: T.acc, animation: "qkPulse 1s infinite" }} />{t("生成中…")}</span>
              : pc?.done ? <span style={{ fontSize: 12.5, color: T.ink3, flex: "0 0 auto" }}>{pc.at ? `${t("生成于")} ${ovTime(pc.at)}` : t("本次会话缓存")}</span> : null)}
            {!pc ? (
              <div style={{ flex: 1, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 14, padding: "40px 12px", textAlign: "center" }}>
                <div style={{ fontSize: 14, color: T.body, maxWidth: 440, lineHeight: 1.7 }}>{t(desc)}</div>
                <Btn2 primary onClick={() => genPanel(label, cmd)}>{`${t("生成")} ${t(label)}`}</Btn2>
                <div style={{ fontSize: 12, color: T.ink3 }}>{t("按积分计 · 打开本页不消耗")}</div>
              </div>
            ) : (<>
              <div style={{ flex: 1, marginTop: 10, fontSize: 14.5, color: T.body, lineHeight: 1.8 }}>
                {pc.text ? <MdText text={tKnown(pc.text)} T={T} /> : <span style={{ color: T.ink3 }}>{t("马上就好…")}</span>}
                <MsgAtts atts={pc.atts} T={T} />
              </div>
              {pc.done && (
                <div style={{ display: "flex", alignItems: "center", gap: 12, marginTop: 14, paddingTop: 12, borderTop: T.rowLine }}>
                  <span style={{ flex: 1 }} />
                  <Btn2 onClick={() => genPanel(label, cmd, true)}>{t("重新生成")}</Btn2>
                  <Btn2 primary onClick={() => {
                    setPendingConv({ id: `panel-${asciiKey(label)}`, title: label,
                      msgs: [{ role: "user", text: t(cmd) }, { role: "ai", text: pc.text || "" }] });
                    setPage("对话中枢");
                  }}>{t("到对话中枢继续聊")}</Btn2>
                </div>
              )}
            </>)}
          </>);
        };
        const ledgerUrl = [...(ledg?.ledgers || []), ...(ledg?.specials || [])].find((x: any) => x.name === "销售订单台账")?.url || ledg?.base;
        const ordRows: any[] = ((demo ? OV_DEMO_ORDERS : (ovOrders?.orders || [])) as any[]).slice(0, 50).map((o: any) => {
              const stCn = ORDER_ST_CN[String(o.status || "").toLowerCase().trim()] || String(o.status || "—");
              return { t: String(o.date || "").slice(5, 10), who: o.customer || "客户",
                what: `${t("订单")} ${o.order_id} · ${wan(o.amount)}`, st: stCn,
                c: /取消|退款/.test(stCn) ? "n" : /完成|成交|收款|发货|送达|确认/.test(stCn) ? "g" : /待|中|草稿/.test(stCn) ? "y" : "n" };
            });
        const ordTotal = demo ? OV_DEMO_ORDERS.length : ((ovOrders?.orders || []) as any[]).length;
        const ovOrdersPage = ovCard(<>
          {ovHead("🧾", "订单台账", <span style={{ fontSize: 12.5, color: T.ink3, flex: "0 0 auto" }}>{t("近 30 天订单")}</span>)}
          <div style={{ flex: 1, marginTop: 6 }}>
            {!demo && !ovOrders ? <div style={{ padding: "40px 0", textAlign: "center", color: T.ink3, fontSize: 13.5 }}>{t("马上就好…")}</div>
              : !demo && ovOrders?.err ? <div style={{ padding: "40px 0", textAlign: "center", color: T.ink3, fontSize: 13.5 }}>{t("暂时读取不到，请稍后再试")}</div>
              : !ordRows.length ? <div style={{ padding: "40px 0", textAlign: "center", color: T.ink3, fontSize: 13.5 }}>{t("暂无订单")}</div>
              : ordRows.map((r: any, i: number) => (
                <Row2 key={i} i={i} onClick={() => openOrdersSheet()}>
                  <span style={{ width: 44, color: T.ink3, fontSize: 13, flex: "0 0 auto", whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }}>{t(String(r.t))}</span>
                  <span title={td(String(r.who))} style={{ width: 128, fontWeight: 600, flex: "0 0 auto", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{td(String(r.who))}</span>
                  <span style={{ flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", color: T.body }}>{t(String(r.what))}</span>
                  <Badge c={r.c}>{t(String(r.st))}</Badge>
                </Row2>
              ))}
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 12, marginTop: 14, paddingTop: 12, borderTop: T.rowLine }}>
            {ordTotal > 50 && <span style={{ fontSize: 12.5, color: T.ink3 }}>{t("只显示最近 50 单")}</span>}
            <span style={{ flex: 1 }} />
            {ledgerUrl && <Btn2 onClick={() => openLedger(ledgerUrl)}>{t("在飞书打开")}</Btn2>}
            <Btn2 primary onClick={() => openOrdersSheet()}>{t("查看全部明细")}</Btn2>
          </div>
        </>);
        const ovMeetPage = ovCard(<>
          {ovHead("📣", "召集开会")}
          <div style={{ flex: 1, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 14, padding: "40px 12px", textAlign: "center" }}>
            <div style={{ fontSize: 14, color: T.body, maxWidth: 460, lineHeight: 1.7 }}>{t("六位 AI 同事各自汇报手头进展，汇总成一份会议纪要给你。会议在对话中枢进行，按积分计。")}</div>
            <Btn2 primary onClick={async () => { if (await uiConfirm("召集 AI 团队开一次会并汇总纪要？")) askTeam0("召集大家开个会，各自汇报进展，汇总一份纪要给我"); }}>{t("召集开会")}</Btn2>
          </div>
        </>);
        return (
          <PageFlip label={t("经营概览")} index={ovFlip} onIndex={setOvFlip}
            pages={[
              { key: "ov", title: t("概览"), render: () => <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>{ovMain}</div> },
              ...OV_REPORTS.map(([ic, label, cmd, desc]) => ({ key: label, title: t(label),
                badge: panelCache[label]?.done ? <span style={{ width: 6, height: 6, borderRadius: "50%", background: T.acc, display: "inline-block" }} /> : undefined,
                render: () => ovReport(ic, label, cmd, desc) })),
              { key: "orders", title: t("订单台账"), render: () => ovOrdersPage },
              { key: "meet", title: t("召集开会"), render: () => ovMeetPage },
            ]} />
        );
      }
      case "项目交付": {
        // 项目交付协同（流程引擎·Nova 总管七步）——真交办
        const steps = ["售前交接", "需求澄清", "交付计划", "执行跟踪", "客户同步", "验收交付", "交付复盘"];
        const pjUrl = [...(ledg?.ledgers || []), ...(ledg?.specials || [])].find((x: any) => x.name === "项目进度台账")?.url || ledg?.base;
        return (<>
        <Tools items={[
          ["🧩", "启动交付流程", () => setInputModal({ tip: "项目叫什么？（客户名/项目名）", onOk: (v) => {
            // 老板填的名字**直落流程主体**（原来经 AI 转述丢名 → 台账「未标注」空跑）
            if (!v.trim()) return;
            if (demo) { ping("已启动（演示）"); return; }
            act(() => api.flowStart(v.trim()).then((r: any) => { reloadFlows(); return r; }),
              `「${v.trim()}」交付流程已启动 · 第一步：售前交接`);
          } })],
          // 顺查：「进行中的项目」是取数——本页「进行中的流程」卡就是真数据，直接刷新并定位过去（不再丢给 AI）
          ["📋", "进行中的项目", () => { reloadFlows(); scrollToId("qk-flows-sec"); }],
          ["🔎", "今日巡检点名", { hover: "对进行中的交付项目做一轮巡检，哪一步超期点名说清楚" }],
          ["🗞", "交付复盘", { hover: "挑一个最近完结的交付项目，给我一份交付复盘" }],
          ["🧾", "项目进度台账", () => openLedger(pjUrl)],
        ]} />
        {(() => {
          const stepsSec = (
        <Section tint title={t("七步交付流程 · Nova 总管")}>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, paddingTop: 2 }}>
            {steps.map((st0, i) => (
              <span key={st0} style={{ ...glassPill, display: "flex", alignItems: "center", gap: 7, padding: dark ? "8px 14px" : "4px 10px 4px 0",
                borderRadius: 999, fontSize: 13, animation: `qkUp .4s ${(0.15 + i * 0.05).toFixed(2)}s ease both` }}>
                <span style={{ width: 18, height: 18, borderRadius: "50%", background: dark ? T.accSoft : "#f2f0f6", color: dark ? T.acc : T.ink2,
                  display: "inline-flex", alignItems: "center", justifyContent: "center", fontSize: 11, fontWeight: 700 }}>{i + 1}</span>
                {t(st0)}
              </span>
            ))}
          </div>
          <div style={{ fontSize: 13, color: T.ink3, marginTop: 12, lineHeight: 1.7 }}>
            {t("接了项目跟 Nova 说一句「接了个 XX 项目要交付，启动交付流程」就开跑：她按七步起流程、告诉你每一步该谁干什么，Aria 自动整理交接清单，哪一步超期每天巡检自动点名。")}
          </div>
        </Section>
          );
          const flowsSec = (<>
        <div id="qk-flows-sec" style={{ scrollMarginTop: 12, ...(dark ? {} : { marginBottom: -18 }) }} />{/* 浅色两栏 gap=18：空锚点不再多占一道间距（原来左栏顶边比右栏低 18px） */}
        {(() => { const flowRows = demo
          ? [{ subject: "范例超市 · 门店系统交付", progress: "3/7", current_step: "执行跟踪", status: "running", updated_at: new Date().toISOString() },
             { subject: "Harbor Mart · 首批供货协同", progress: "7/7", current_step: "交付复盘", status: "done", updated_at: new Date(Date.now() - 86400000).toISOString() }]
          : (flowsData?.flows || []); return (
        <Section title={t("进行中的流程")} extra={null}>
          {!flowRows.length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{t("暂无进行中的流程 · 点「启动交付流程」开跑")}</div>}
          {!dark && !!flowRows.length && <RecList items={flowRows.slice(0, 30)} ts={(fx: any) => fx.updated_at} facet={(fx: any) => (fx.status === "done" ? "done" : "run")}
            order={[["run", "进行中"], ["done", "已完成"]]} row={(fx: any, i, first) => flowRow(fx, i, first, true)} />}
          {dark && flowRows.slice(0, 8).map((fx: any, i: number) => (
            <Row2 key={i} i={i}>
              <span style={{ flex: 1, fontWeight: 600 }}>{(fx.subject && fx.subject !== "<UNKNOWN>") ? fx.subject : t("未命名项目")}</span>
              <span style={{ color: T.ink3, fontSize: 13, flex: "0 0 auto" }}>{fx.progress || ""}{typeof fx.current_step === "string" && fx.current_step ? ` · ${t(fx.current_step)}` : ""}</span>
              <Badge c={fx.status === "done" ? "g" : "y"}>{fx.status === "done" ? "已完成" : "进行中"}</Badge>
              {fx.status !== "done" && (fx.subject && fx.subject !== "<UNKNOWN>") &&
                <Btn2 onClick={() => setInputModal({ tip: `「${fx.subject}」当前步完成依据？（留痕用）`, onOk: (v) => {
                  if (!v.trim()) return;
                  act(() => api.flowAdvance(fx.subject, v.trim()).then((r: any) => { reloadFlows(); return r; }), "已推进到下一步（已留痕）");
                } })}>{t("人工推进")}</Btn2>}
            </Row2>
          ))}
        </Section>
        ); })()}
          </>);
          const howSec = (
        <Section grow title={t("怎么用")}>
          {[["起流程", "点上面「启动交付流程」填项目名，或在飞书/对话中枢直接跟 Nova 说"],
            ["盯进度", "问 Nova「项目都到哪一步了」，或直接看项目进度台账（每步实时记录）"],
            ["不掉链", "超期步骤每天巡检自动点名到人，不用你追着问"],
            ["会复盘", "验收交付后跟 Nova 说「做个交付复盘」，经验自动沉淀"]].map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 76, fontWeight: 600, flex: "0 0 auto", color: dark ? T.acc : T.ink }}>{t(r[0])}</span>
              <span style={{ flex: 1, color: T.ink2 }}>{t(r[1])}</span>
            </Row2>
          ))}
        </Section>
          );
          // 浅色：左=进行中的流程（主内容），右=七步流程+怎么用（说明）；深色原样顺序
          return dark ? <>{stepsSec}{flowsSec}{howSec}</> : twoCol(flowsSec, <>{stepsSec}{howSec}</>);
        })()}
        </>);
      }
      case "市场调研": {
        // 真交办：发起调研/记动态/问变化/台账直开
        const mkSteps = ["课题定义", "资料收集", "竞品拆解", "洞察分析", "报告产出", "结论评审", "持续跟踪"];
        const mkUrl = [...(ledg?.ledgers || []), ...(ledg?.specials || [])].find((x: any) => String(x.name || "").includes("市场观察"))?.url || ledg?.base;
        return (<>
        <Tools items={[
          ["🔭", "发起调研", () => setInputModal({ tip: "调研什么课题？（如：县域连锁零售市场）", onOk: (v) => { if (v.trim()) askTeam0(`帮我调研一下${v.trim()}，按调研章法出一份完整报告`, "cockpit"); } })],
          ["📝", "记竞品动态", () => setInputModal({ tip: "记一下什么？（如：XX 竞品出新品了）", onOk: (v) => { if (v.trim()) askTeam0(`记一下市场观察：${v.trim()}`, "cockpit"); } })],
          ["📈", "市场有什么变化", { hover: "市场最近有什么变化：先拉市场观察台账，再上网查台账里竞品最近的新动作，新发现记进台账，按类型分组给我变化摘要（分清原有的和新查到的），并判断是否影响原有调研结论" }],
          ["💰", "机会池盘点", { hover: "机会池里现在有什么，值得跟进的挑出来讲讲" }],
          ["🧾", "市场观察台账", () => openLedger(mkUrl)],
        ]} />
        {(() => {
          const poolSec = (<>
        {(() => { const mkRows = demo
          ? [{ "类型": "竞品动态", "观察对象": "同城连锁「样板」", "摘要": "新上会员日活动，主推滋补品类满减", "状态": "已记录" },
             { "类型": "政策变化", "观察对象": "集采目录", "摘要": "新一批集采品种公示，两款在售品类在列", "状态": "待评估" },
             { "类型": "机会点", "观察对象": "社区便利店渠道", "摘要": "三家便利店主动询价常用品长期供货", "状态": "跟进中" }]
          : (mkWatch?.items || []); return (
        <Section title={t("机会池 · 最近动态")} extra={<Btn2 onClick={() => openLedger(mkUrl)}>{t("打开台账")}</Btn2>}>
          {!mkRows.length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>
            {t("机会池还是空的 · 点上面「记竞品动态」说一句就进台账，攒起来 Atlas 才有料可分析")}</div>}
          {!dark && !!mkRows.length && (() => {
            const sts: string[] = []; mkRows.forEach((it: any) => { const v = String(it["状态"] || ""); if (v && !sts.includes(v)) sts.push(v); });
            const tone = (v: string) => (/待/.test(v) ? "acc" : /跟进|进行/.test(v) ? "ok" : "off") as "acc" | "ok" | "off";
            return <RecList items={mkRows} facet={(it: any) => String(it["状态"] || "")} order={sts.map((v): [string, string] => [v, v])}
              row={(it: any, i, first) => <QsRow key={i} i={i} first={first}
                lead={<span className="qs-glyph"><QsIcon name={/竞品/.test(String(it["类型"])) ? "users" : /政策/.test(String(it["类型"])) ? "shield" : "sparkle"} /></span>}
                title={<span className="qs-ap-tt"><QsKind>{t(String(it["类型"] || "动态"))}</QsKind><span>{td(String(it["观察对象"] || ""))}</span></span>}
                desc={it["摘要"] ? td(String(it["摘要"]).slice(0, 120)) : undefined}
                right={it["状态"] ? <QsPill tone={tone(String(it["状态"]))}>{t(String(it["状态"]))}</QsPill> : null} />} />;
          })()}
          {dark && mkRows.map((it: any, i: number) => (
            <Row2 key={i} i={Math.min(i, 12)}>
              <span style={{ width: 76, color: T.ink3, fontSize: 12.5, flex: "0 0 auto" }}>{t(String(it["类型"] || "动态"))}</span>
              <span style={{ flex: 1, fontSize: 13.5, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{String(it["观察对象"] || "")}{it["摘要"] ? ` · ${String(it["摘要"]).slice(0, 60)}` : ""}</span>
              {it["状态"] ? <Badge c="n">{String(it["状态"])}</Badge> : null}
            </Row2>
          ))}
        </Section>
        ); })()}
          </>);
          const stepsSec = (
        <Section tint title={t("调研章法 · Atlas 出手")}>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, paddingTop: 2 }}>
            {mkSteps.map((st0, i) => (
              <span key={st0} style={{ ...glassPill, display: "flex", alignItems: "center", gap: 7, padding: dark ? "8px 14px" : "4px 10px 4px 0",
                borderRadius: 999, fontSize: 13, animation: `qkUp .4s ${(0.15 + i * 0.05).toFixed(2)}s ease both` }}>
                <span style={{ width: 18, height: 18, borderRadius: "50%", background: dark ? T.accSoft : "#f2f0f6", color: dark ? T.acc : T.ink2,
                  display: "inline-flex", alignItems: "center", justifyContent: "center", fontSize: 11, fontWeight: 700 }}>{i + 1}</span>
                {t(st0)}
              </span>
            ))}
          </div>
          <div style={{ fontSize: 13, color: T.ink3, marginTop: 12, lineHeight: 1.7 }}>
            {t("市场/竞品类课题自动按章法出报告：维度拆解、事实/分析/建议三层分开、标来源和时间、明说不确定性，还会提炼竞品背后的业务意图，不只罗列功能。")}
          </div>
        </Section>
          );
          const howSec = (
        <Section grow title={t("怎么用")}>
          {[["做调研", "点「发起调研」填课题，或直接跟 Atlas 说「帮我调研一下 XX 市场」"],
            ["记动态", "看到竞品新动作说一句「记一下」，自动分类记进市场观察台账（首次自动建表）"],
            ["问变化", "问「市场最近有什么变化 / 机会池里有什么」，按类型分组给摘要"],
            ["不白烧", "变化摘要按需生成（问了才算），没定时任务偷偷烧积分"]].map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 76, fontWeight: 600, flex: "0 0 auto", color: dark ? T.acc : T.ink }}>{t(r[0])}</span>
              <span style={{ flex: 1, color: T.ink2 }}>{t(r[1])}</span>
            </Row2>
          ))}
        </Section>
          );
          // 浅色：左=机会池（主内容），右=调研章法+怎么用；深色原样顺序
          return dark ? <>{poolSec}{stepsSec}{howSec}</> : twoCol(poolSec, <>{stepsSec}{howSec}</>);
        })()}
        </>);
      }
      case "销售协作": return panelWrap("sales");
      case "价格管理": return panelWrap("prices");   // 价格补充 组：老板面价格管理（老版真身 PricesDetail·拷贝同款）
      case "内容中心": return dark ? panelWrap("content")   // （两壳共享 ContentCenter.tsx）
        // 卡片版：内容中心自己就是一组瓷面卡（列表/编辑两栏 1.6:1）——浅色不再套外层大卡（不卡中卡）
        : <LiquidPanel k="content" onAsk={(t0: string) => { setPage("对话中枢"); setPendingAsk(t0); }} onNav={setPage} />;
      case "客户管家": return panelWrap("client");
      case "知识库": return dark ? panelWrap("kb2")
        // 页签版：知识库自己就是页签 + 一组白卡——浅色不再套外层大卡（不卡中卡）
        : <LiquidPanel k="kb2" onAsk={(t0: string) => { setPage("对话中枢"); setPendingAsk(t0); }} onNav={setPage} />;
      case "深度研究": return panelWrap("mv:research");   // 一级入口直达深研视图
      case "单据识别": return <DocExtractPanel demo={demo} notify={ping} narrow={vw < 1100} />;
      case "简历筛选": return panelWrap("resume");
      case "安全值守": return <ArgusPage demo={demo} notify={ping} narrow={vw < 1100} />;   // Argus（只老板·MENU_ROLES 守）
      case "渠道与数据": return <DataHub demo={demo} isBoss={myRole === "boss"} notify={ping} narrow={vw < 1100} />;
      case "经营提醒": return <BizInsights demo={demo} isBoss={myRole === "boss"} notify={ping} narrow={vw < 1100} />;   // C8（MENU_ROLES 守）
      case "凭证草稿": return <VoucherDrafts demo={demo} notify={ping} narrow={vw < 1100} />;   // 侧栏与页守卫按能力（MENU_CAPS / capNavOk）·接口同一判定
      case "隔离与演练": return <IsolationCenter demo={demo} notify={ping} narrow={vw < 1100} />;   // （只老板·MENU_ROLES 守）
      case "审批中心": return <ApprovalBoxes demo={demo} isBoss={myRole === "boss"} notify={ping} narrow={vw < 1100} />;
      case "助手与自动化": return <BizHub demo={demo} notify={ping} narrow={vw < 1100} />;   // （各块按角色自己判）
      case "分析工具": return <ComputeHub demo={demo} notify={ping} narrow={vw < 1100} isBoss={myRole === "boss"} />;   // （所有人能进·接口逐个过角色判定）
      case "我的团队": return <TeamPage demo={demo} narrow={vw < 1100} />;   // （只看工作元数据）
      case "全局搜索": return <UnifiedSearch demo={demo} narrow={vw < 1100} />;
      case "业务全景": return <BizView demo={demo} notify={ping} narrow={vw < 1100} />;   // 员工只看自己负责的客户（后端过滤）
      case "AI 同事月报": return <AiReport demo={demo} narrow={vw < 1100} isBoss={myRole === "boss"} />;
      case "帮助与工单": return <SupportPage demo={demo} narrow={vw < 1100} notify={ping} />;
      case "组织管理": {   // 管理员（老板划的范围）/ 打开了开关的上级——个人级能力与额度、代批；后端逐条核权限
        const adminView = !!orgMe?.is_admin;
        const grantView = adminView || !!orgMe?.can_grant;
        return (<>
          {adminView && <OrgPanel T={T} dark={dark} demo={demo} Section={Section} Btn2={Btn2} ping={ping} />}
          {grantView && <CapabilityPanel T={T} dark={dark} demo={demo} members={null} Section={Section} GToggle={GToggle} ping={ping} mode="grant" />}
          {grantView && <QuotaPanel T={T} dark={dark} demo={demo} members={null} Section={Section} ping={ping} mode="grant" />}
          {!!orgMe?.can_delegate && <DelegationPanel T={T} demo={demo} Section={Section} ping={ping} />}
        </>);
      }
      case "经营周报": return panelWrap("biz");      // 2.0 补接批：老版 BizDetail（AI 本周小结/财务/流程进度）
      case "团队管理": return panelWrap("staff");    // 老版 StaffDetail 整页（开关+来源/长期目标/员工/花名册）
      case "成本与用量": return panelWrap("cost");   // 老版 CostDetail（cost-overview）
      // 连接中心挂在系统状态页最上面（只 2.0 外壳·此页只老板）
      case "系统状态": return dark ? <><ConnectionCenter onNav={setPage} demo={demo} />{panelWrap("system")}</>   // 老版 SystemDetail（上线闸/健康/记忆摘要/版本与钥匙）
        // 卡片版：SystemDetail 自己就是一组白卡网格——浅色不再套外层大卡（不卡中卡）
        : <><ConnectionCenter onNav={setPage} demo={demo} /><div style={{ height: 18 }} />
          <LiquidPanel k="system" onAsk={(t0: string) => { setPage("对话中枢"); setPendingAsk(t0); }} onNav={setPage} /></>;
      case "行为监控": {
        const sum0 = mon?.summary || {};
        const kpi3 = demo ? [["今日团队活跃", "4 人", "全员在岗"], ["AI 派单", "32 件", "报价 9 · 跟进 14 · 台账 9"], ["权限拦截", "1 次", "已按权限口径处理"]]
          : [["有风险员工", sum0.employees_with_risk != null ? `${sum0.employees_with_risk} 人` : "—", "近 7 天"],
             ["风险事件", sum0.risk_events_total != null ? `${sum0.risk_events_total} 件` : "—", "越权/异常操作留痕"],
             ["待核实告警", sum0.open_high_alerts != null ? `${sum0.open_high_alerts} 条` : "—", "点下方名单核实"]];
        const effRows = demo ? [["Ethan Clarke", "经理", "6,420", 42], ["老板", "老板", "4,980", 33], ["Lucas Grant", "客服", "2,110", 14], ["Olivia Hayes", "销售", "1,680", 11]]
          : (() => { const ms = (effView === "agents" ? (usage?.agents || []) : (usage?.members || []));
              const mx = Math.max(...ms.map((m0: any) => Number(m0.points) || 0), 1);
              return ms.slice(0, 10).map((m0: any) => [m0.name || m0.agent || "成员", effView === "agents" ? "AI" : (RL[m0.role] || m0.role || ""), (Number(m0.points) || 0).toLocaleString(), Math.round(((Number(m0.points) || 0) / mx) * 100), effView === "agents" ? m0.calls : undefined]); })();
        const monRows = demo ? [["10:02", "系统", "今日无越权/异常操作", "正常", "g"], ["09:44", "Olivia Hayes", "尝试查看经营数据 · 已按权限拦截", "已拦截", "y"], ["昨天", "系统", "凌晨备份完成 · 数据完整", "正常", "g"], ["长期", "系统", "全部操作留痕 · 账目链完整不可篡改", "已验证", "g"]]
          : (mon?.people || []).slice(0, 12).map((pp: any) => ["近7天", (person(pp.name) || person(pp.operator_name) || t("未登记的员工")).slice(0, 10),   // 不再回落到 operator（飞书 open_id）
              `${t("风险事件")} ${pp.risk_total ?? 0} · ${t("待核实告警")} ${pp.open_alerts ?? 0}`,
              (Number(pp.risk_total) || 0) > 0 ? "需关注" : "正常", (Number(pp.risk_total) || 0) > 0 ? "y" : "g"]);
        return (<>
        <div style={dark ? { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))", gap: 14 }
          : { ...T.card, borderRadius: 20, display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))", overflow: "hidden" }}>
          {kpi3.map((k: any, i: number) => (
            <div key={k[0]} onClick={() => setMonDetail(true)} style={dark ? { ...T.card, borderRadius: 18, padding: "14px 16px", cursor: "pointer",
              animation: `qkUp .5s ${(0.16 + i * 0.07).toFixed(2)}s ease both` }
              // 减法：三个数同一张卡、竖细线分隔
              : { padding: "18px 22px", cursor: "pointer", minWidth: 0, borderLeft: i ? "1px solid #f2f0f6" : "none", animation: "qkUp .25s ease both" }}>
              <div style={{ fontSize: 13, color: T.ink3 }}>{t(k[0])}</div>
              <div style={{ fontSize: dark ? 21 : 24, fontWeight: dark ? 700 : 650, margin: "5px 0 3px", fontVariantNumeric: "tabular-nums" }}>{t(String(k[1]))}</div>
              <div style={{ fontSize: 12.5, color: T.ink3 }}>{t(String(k[2]))}</div>
            </div>
          ))}
        </div>
        {(() => {
          const effSec = (
        <Section title={t("团队效能 · 近 30 天积分消耗")} extra={<Btn2 onClick={() => setEffView(effView === "members" ? "agents" : "members")}>{t(effView === "members" ? "按 AI 同事看" : "按员工看")}</Btn2>}>
          {!effRows.length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{t("暂无用量数据 · 团队开工后这里按人统计")}</div>}
          {effRows.map((r: any, i: number) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 70, fontWeight: 600, flex: "0 0 auto", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{td(String(r[0]))}</span>
              <span style={{ width: 44, color: T.ink3, fontSize: 13, flex: "0 0 auto" }}>{t(String(r[1]))}</span>
              <div className={dark ? undefined : "qk-pxbar"} style={{ flex: 1, height: 6, borderRadius: 3, background: dark ? "#2e2820" : "#dcdbe3", overflow: "hidden" }}>
                <div style={{ width: `${r[3]}%`, ["--pw" as any]: `${r[3]}%`, height: "100%", borderRadius: 3, background: T.grad }} />
              </div>
              {/* 浅色：原「AI 同事用量」卡与「按 AI 同事看」是同一份数据→合并到这里，调用次数随行显示 */}
              <span style={{ width: !dark && r[4] != null ? 150 : 86, textAlign: "right", color: T.ink2, fontSize: 13.5, flex: "0 0 auto" }}>{!dark && r[4] != null ? `${tn(r[4], "次")} · ` : ""}{r[2]} {t("积分")}</span>
            </Row2>
          ))}
        </Section>
          );
          const monSec = (
        <Section grow title={t("行为监控（仅老板可见）")} extra={<Btn2 onClick={() => setMonDetail(true)}>{t("逐条核实")}</Btn2>}>
          {!monRows.length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 6px" }}>{t("近 7 天无越权/异常操作 · 全部操作留痕可查、账目链不可篡改")}</div>}
          {/* 列表页统一做法（浅色）：头像 + 名字 + 近 7 天统计 + 状态胶囊 + 按「需关注/正常」筛选；「核实」照旧打开监控明细 */}
          {!dark && !!monRows.length && <RecList items={monRows} facet={(r: any) => (r[4] === "y" ? "warn" : "ok")} order={[["warn", "需关注"], ["ok", "正常"]]}
            row={(r: any, i, first) => <QsRow key={i} i={i} first={first} lead={<QsAva name={t(String(r[1]))} />}
              title={<span style={{ fontWeight: 600 }}>{t(String(r[1]))}</span>} desc={`${t(String(r[2]))} · ${t(String(r[0]))}`}
              right={<>{r[4] === "y" && <QsLink onClick={() => setMonDetail(true)}>{t("核实")}</QsLink>}<QsPill tone={r[4] === "y" ? "bad" : "ok"}>{t(String(r[3]))}</QsPill></>} />} />}
          {dark && monRows.map((r: any, i: number) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 44, color: T.ink3, fontSize: 13, flex: "0 0 auto" }}>{t(String(r[0]))}</span>
              <span style={{ width: 70, fontWeight: 600, flex: "0 0 auto", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{r[1]}</span>
              <span style={{ flex: 1, color: T.body }}>{t(String(r[2]))}</span>
              <Badge c={r[4]}>{r[3]}</Badge>
              {r[4] === "y" && <span onClick={(e: any) => { e?.stopPropagation?.(); setMonDetail(true); }} style={{ fontSize: 13, color: T.ink3, cursor: "pointer", flex: "0 0 auto" }}>{t("核实")}</span>}
            </Row2>
          ))}
        </Section>
          );
          const agentSec = (
        <Section title={t("AI 同事用量 · 近 30 天")} extra={null}>
          {(() => { const ags = usage?.agents || []; const mx = Math.max(...ags.map((a0: any) => Number(a0.points) || 0), 1);
            return ags.slice(0, 10).map((a0: any, i: number) => (
              <Row2 key={i} i={i}>
                <span style={{ width: 90, fontWeight: 600, flex: "0 0 auto", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{a0.agent || a0.name || "AI"}</span>
                <div className={dark ? undefined : "qk-pxbar"} style={{ flex: 1, height: 6, borderRadius: 3, background: dark ? "#2e2820" : "#dcdbe3", overflow: "hidden" }}>
                  <div style={{ width: `${Math.round(((Number(a0.points) || 0) / mx) * 100)}%`, ["--pw" as any]: `${Math.round(((Number(a0.points) || 0) / mx) * 100)}%`, height: "100%", borderRadius: 3, background: T.grad }} />
                </div>
                <span style={{ width: 110, textAlign: "right", color: T.ink2, fontSize: 13.5, flex: "0 0 auto" }}>{a0.calls != null ? `${tn(a0.calls, "次")} · ` : ""}{(Number(a0.points) || 0).toLocaleString()} {t("分")}</span>
              </Row2>
            )); })()}
          {!(usage?.agents || []).length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{t("暂无用量数据")}</div>}
        </Section>
          );
          const flowSec = (
        <Section title={t("业务流程")} extra={null}>
          {!dark && !!(flowsData?.flows || []).length && <RecList items={(flowsData?.flows || []).slice(0, 6)} ts={(fx: any) => fx.updated_at}
            row={(fx: any, i, first) => flowRow(fx, i, first, false)} />}
          {dark && (flowsData?.flows || []).slice(0, 6).map((fx: any, i: number) => (
            <Row2 key={i} i={i}>
              <span style={{ flex: 1, fontWeight: 600 }}>{[t(String(fx.flow || fx.template_name || "流程")), (fx.subject && fx.subject !== "<UNKNOWN>") ? fx.subject : t("未命名项目")].filter(Boolean).join(" · ")}</span>
              <span style={{ color: T.ink3, fontSize: 13, flex: "0 0 auto" }}>{fx.progress || ""}{typeof fx.current_step === "string" && fx.current_step ? ` · ${t(fx.current_step)}` : ""} · {t(String(fx.status === "running" ? "进行中" : fx.status === "done" ? "已完成" : fx.stage || fx.status || "进行中"))}</span>
            </Row2>
          ))}
          {!(flowsData?.flows || []).length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{t("暂无进行中的流程 · 台账有凭据自动推进")}</div>}
        </Section>
          );
          const profSec = (
        <Section title={t("客户画像")} extra={null}>
          {!(prof?.profiles || []).length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{t("暂无客户画像，AI 跟进后自动沉淀")}</div>}
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(200px, 1fr))", gap: 12 }}>
            {(prof?.profiles || []).slice(0, 9).map((pp: any, i: number) => (
              <div key={i} style={dark ? { ...T.card, borderRadius: 16, padding: "12px 14px" } : { padding: "10px 2px", borderTop: T.rowLine }}>
                <div style={{ fontWeight: 600, fontSize: 14.5 }}>{td(pp.customer_name || pp.name) || t("未命名客户")}</div>
                <div style={{ fontSize: 13, color: dark ? T.acc : T.ink2, margin: "3px 0" }}>{[pp.institution_type, pp.cooperation_stage].filter(Boolean).map((x: any) => td(x)).join(" · ") || "—"}</div>
                <div style={{ fontSize: 12.5, color: T.ink3 }}>{[pp.category_pref && tf("偏好 {x}", { x: td(pp.category_pref) }), td(pp.decision_maker || "")].filter(Boolean).join(" · ") || ""}</div>
              </div>
            ))}
          </div>
        </Section>
          );
          // 浅色：左=行为监控+业务流程，右=团队效能(含 AI 同事用量)+客户画像；深色原样顺序与原卡
          return dark ? <>{effSec}{monSec}{agentSec}{flowSec}{profSec}</> : twoCol(<>{monSec}{flowSec}</>, <>{effSec}{profSec}</>);
        })()}
        <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
          {([["history", "历史会话(已加密)"], ["exp", "经验沉淀引擎"], ["assets", "团队资产"]] as Array<[string, string]>).map(([mk, label]) => (
            <span key={mk} onClick={() => setMonView(monView === mk ? "" : mk)} style={dark ? { ...glassPill, cursor: "pointer", fontSize: 13.8, color: monView === mk ? T.acc : T.ink,
              padding: "9px 17px", borderRadius: 999, border: monView === mk ? `1.5px solid ${T.acc}` : (glassPill.border as any) }
              // 减法：三个视图切换=文字按钮；当前项=浅紫底紫字（同侧栏当前项）
              : { cursor: "pointer", fontSize: 13, fontWeight: monView === mk ? 600 : 500, padding: "6px 12px", borderRadius: 8,
                  color: monView === mk ? T.acc : T.ink2, background: monView === mk ? T.accSoft : "transparent" }}>{t(label)}</span>
          ))}
        </div>
        {monView && (
          <div style={{ ...T.card, borderRadius: dark ? 22 : 14, padding: dark ? "22px 26px" : "18px 22px" }}>
            <LiquidPanel k={`mv:${monView}`} onAsk={(t0: string) => { setPage("对话中枢"); setPendingAsk(t0); }} />
          </div>
        )}
        <div style={{ fontSize: 12.5, color: T.ink3 }}>{t("仅记录使用情况（谁/何时/用了什么），不含聊天内容、不涉及任何价格 · 价格红线始终有效（受管制/敏感品类永远 0 价）。")}</div>
      </>);
      }
      case "员工与权限": {
        const invite = demo ? "QK-7F3K9A" : (inviteOv || emp?.invite_code || "…");
        const copyInvite = () => { if (__PUBLIC_DEMO__) { demoUnavailable(); return; } void copyText(invite).then((ok) => ping(ok ? "邀请码已复制，发给员工即可" : "复制失败，请手动记录")); };
        const members = demo ? null : (emp?.members || []);
        // 团队成员读不到 ≠ 没有员工（原来读失败显示「团队成员 · 0 人 / 暂无员工」）
        const empFail = !demo && !empL && !empOk;
        const empFailEl = <LoadFail color={T.ink3} style={{ padding: "10px 6px" }} onRetry={() => reloadEmp()} />;
        const flagOn = (k: string, label: string) => (demo ? !!permsOn[label] : !!flagsSt[k]);
        // 停用离职员工——账号立刻下线、不能再登录、AI 同事不再替他干活（停用后界面里不能恢复）
        const disableMember = (m: any) => {
          const nm = td(m.name || m.account);
          void act(() => api.disableEmployee(Number(m.user_id)).then((r: any) => { reloadEmp(); return r; }),
            tf("已停用 {x}，他的登录已全部下线", { x: nm }),
            { confirm: tf("停用 {x}？停用后他立刻被踢下线、不能再登录，AI 同事也不再替他办事。停用后不能在界面里恢复。", { x: nm }) });
        };
        return (<>
        {(() => {
          const invSec = (
        <Section title={t("企业邀请码")} extra={<><Btn2 onClick={() => act(() => api.rotateInviteCode().then((r: any) => { if (r?.invite_code) setInviteOv(r.invite_code); }), "已换新码，旧码即刻失效", { confirm: "换新码后旧码立即失效（已加入的员工不受影响），确定？" })}>{t("换新码")}</Btn2><Btn2 primary onClick={copyInvite}>{t("复制发给员工")}</Btn2></>}>
          <div style={{ display: "flex", alignItems: "center", gap: 14, paddingTop: 2 }}>
            <span style={{ fontSize: dark ? 24 : 22, fontWeight: 700, letterSpacing: 5, color: dark ? T.acc : T.ink, fontFamily: '"IBM Plex Mono", ui-monospace, Menlo, Consolas, monospace' }}>{invite}</span>
            <span style={{ fontSize: 13, color: T.ink3, flex: 1 }}>{t("员工注册时选「凭邀请码加入」填此码 · 注册后在下方名单里等你审批分配权限")}</span>
          </div>
        </Section>
          );
          const flagSec = (
        <Section title={t("权限开关")} extra={<Btn2 onClick={() => setInfoModal("flags")}>{t("说明")}</Btn2>}>
          {flagDefs.map(([fk, label, desc], i) => (
            <div key={fk} style={{ display: "flex", alignItems: "center", gap: 14, padding: "12px 6px",
              borderTop: i ? T.rowLine : "none", animation: `qkUp .4s ${(0.24 + i * 0.06).toFixed(2)}s ease both` }}>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 14.5, fontWeight: 600 }}>
                  {t(label)}
                  <Badge c={flagOn(fk, label) ? "g" : "n"}>{flagOn(fk, label) ? "已开" : "已关"}</Badge>
                </div>
                <div style={{ fontSize: 13, color: T.ink3, marginTop: 4 }}>{t(flagDesc(fk, desc, flagsHosted))}</div>
                {fk === "FF_KB_VISION" && !demo && myRole === "boss" && <CloudVisionEstimate color={T.ink3} />}
                {fk === "FF_HEALTH_BEACON" && !demo && myRole === "boss" && <BeaconPreviewLink />}
              </div>
              <GToggle on={flagOn(fk, label)} onClick={() => toggleFlag(fk, label)} />
            </div>
          ))}
        </Section>
          );
          const agSec = (
        <Section title={t("AI 同事状态")} extra={<Btn2 onClick={() => run("给我 AI 同事状态报告：Aria、Iris、Atlas、Ann、Esther 每位一段，最后加一句你（Nova）自己的状态")}>{t("让 Nova 出报告")}</Btn2>}>
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap", paddingTop: 2 }}>
            {([["nova", "Nova", "中控"], ["aria", "Aria", "销售"], ["iris", "Iris", "客户"], ["atlas", "Atlas", "经营"], ["anan", "Ann", "客服"], ["mi", "Esther", "私人秘书"]] as Array<[string, string, string]>).map(([k0, n0, d0], i) => (
              <div key={k0} style={{ display: "flex", alignItems: "center", gap: 9, padding: dark ? "8px 12px" : "6px 14px 6px 0", borderRadius: 13,
                background: dark ? T.chipBg : "transparent", border: dark ? T.chipBd : "none", fontSize: 13.5,
                animation: `qkUp .4s ${(0.2 + i * 0.05).toFixed(2)}s ease both` }}>
                <AgentPixel agent={n0} size={22} dark={dark} />
                <span style={{ color: isOnline(k0) ? T.ink : T.ink3 }}>{n0} · {t(d0)}</span>
                <span title={isOnline(k0) ? t("在线") : t("离线")} style={isOnline(k0) ? DOT_ON : DOT_OFF} />
                <span style={{ fontSize: 11.5, color: T.ink3 }}>{isOnline(k0) ? t("在线") : t("离线")}</span>
              </div>
            ))}
          </div>
        </Section>
          );
          const memSec = (
        <Section grow title={`${t("团队成员")}${members && !empFail ? ` · ${tn(members.length, "人")}` : ""}`} extra={<><Badge c={(demo ? 1 : (emp?.pending_count ?? 0)) ? "y" : "g"}>{t("待审批")} {demo ? 1 : (emp?.pending_count ?? 0)}</Badge><Btn2 primary onClick={copyInvite}>{t("邀请员工")}</Btn2></>}>
          {!dark && (() => {
            // 列表页统一做法（浅色）：头像 + 名字 + 角色标签 + 职位/最后登录 + 状态胶囊 + 按「待审批/已绑飞书/未绑飞书」筛选；按钮与审批动作原样
            const rows: any[] = demo ? [{ name: "老板", role: "老板", pos: "全部权限", st: "bound", days: 0 }, { name: "Ethan Clarke", role: "经理", pos: "经营+项目", st: "bound", days: 3 },
              { name: "Lucas Grant", role: "客服", pos: "只读", st: "unbound", days: 96 }, { name: "Olivia Hayes", role: "销售", pos: "", st: "pending", days: null }]
              : (members || []).map((m: any) => { const apprTo = approvedOv[m.user_id];
                return { m, name: td(m.name || m.account), role: apprTo || RL[m.role] || m.role || "—", pos: td(m.position || ""),
                  st: m.status === "disabled" ? "disabled" : m.status === "pending" && !apprTo ? "pending" : (m.bound || m.feishu_open_id) ? "bound" : "unbound", days: "last_login_at" in m ? daysAgo(m.last_login_at) : undefined }; });
            if (empFail) return empFailEl;
            if (!rows.length) return <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 6px" }}>{t("暂无员工 · 把上方邀请码发给同事注册，提交后回这里审批")}</div>;
            return <RecList items={rows} facet={(r) => r.st} order={[["pending", "待审批"], ["bound", "已绑飞书"], ["unbound", "未绑飞书"], ["disabled", "已停用"]]}
              row={(r, i, first) => {
                const m = r.m, pend = r.st === "pending", off = r.st === "disabled";
                return <QsRow key={m?.user_id ?? i} i={i} first={first} lead={<QsAva name={t(String(r.name))} />}
                  onClick={pend && m ? () => setApproving(approving === m.user_id ? null : m.user_id) : undefined}
                  title={<span className="qs-ap-tt"><QsKind>{t(String(r.role))}</QsKind><span style={{ fontWeight: 600 }}>{t(String(r.name))}</span></span>}
                  desc={pend ? t("待审批 · 点我设角色") : <span style={{ display: "inline-flex", gap: 8, flexWrap: "wrap" }}>{r.pos ? <span>{t(String(r.pos))}</span> : null}{r.days !== undefined && <LastLogin days={r.days} />}</span>}
                  right={<>
                    {!pend && !off && r.st === "unbound" && <QsBtn sm onClick={() => openClaim()}>{t("去绑定")}</QsBtn>}
                    {!pend && m && m.role !== "boss" && m.status === "active" && <QsBtn sm onClick={() => setApproving(approving === m.user_id ? null : m.user_id)}>{t("改角色")}</QsBtn>}
                    {!pend && !off && m && m.role !== "boss" && <QsBtn sm onClick={() => setInputModal({ tip: `给 ${m.name || m.account} 重置新密码`, placeholder: "8 位起 · 大小写/数字/符号四选三", secret: true, onOk: (npw) => { if (!npw) return; const pp = pwProblem(npw); if (pp) { ping(pp); return; } act(() => api.resetEmployeePw(m.account, npw), "密码已重置，请转告员工"); } })}>{t("重置密码")}</QsBtn>}
                    {!pend && !off && m && m.role !== "boss" && <QsBtn sm onClick={() => disableMember(m)}>{t("停用")}</QsBtn>}
                    <QsPill tone={pend ? "acc" : r.st === "bound" ? "ok" : "off"}>{pend ? t("待审批") : off ? t("已停用") : r.st === "bound" ? t("已绑飞书") : t("未绑飞书")}</QsPill>
                  </>}>
                  {m && m.role !== "boss" && approving === m.user_id && (
                    <div style={{ display: "flex", gap: 8, paddingTop: 8, flexWrap: "wrap" }} onClick={(e) => e.stopPropagation()}>
                      {([["manager", "经理"], ["sales", "销售"], ["ops", "运营"], ["default", "只读"]] as Array<[string, string]>).map(([rk, rlb]) => (
                        <QsBtn key={rk} sm onClick={() => { setApprovedOv((v) => ({ ...v, [m.user_id]: rlb })); setApproving(null);
                          api.approveEmployee(m.user_id, rk).then(() => { reloadEmp(); ping(`${t("已批准")} ${m.name || m.account} · ${t(rlb)}`); }).catch(() => { setApprovedOv((v) => { const n1 = { ...v }; delete n1[m.user_id]; return n1; }); ping("审批失败，请重试"); }); }}>{t("批准为")} {t(rlb)}</QsBtn>
                      ))}
                    </div>
                  )}
                </QsRow>;
              }} />;
          })()}
          {dark && (demo ? [["老板", "老板 · 全部权限", "已绑飞书", "g", 0], ["Ethan Clarke", "经理 · 经营+项目", "已绑飞书", "g", 3], ["Lucas Grant", "客服 · 只读", "未绑定", "n", 96], ["Olivia Hayes", "销售", "待审批", "y", null]].map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={{ width: dark ? 34 : 30, height: dark ? 34 : 30, borderRadius: "50%", background: dark ? T.accSoft : "#f2f0f6", color: dark ? T.acc : T.ink2, display: "flex", alignItems: "center", justifyContent: "center", fontSize: dark ? 14 : 13, fontWeight: 700, flex: "0 0 auto" }}>{String(r[0])[0]}</span>
              <span style={{ width: 70, fontWeight: 600, flex: "0 0 auto" }}>{t(String(r[0]))}</span>
              <span style={{ flex: 1, minWidth: 0, color: T.ink2, fontSize: 13.5 }}>{t(String(r[1]))}</span>
              {r[3] !== "y" && <LastLogin days={r[4] as number | null} dim={T.ink3} />}
              {r[2] === "未绑定" && <Btn2 onClick={() => openClaim()}>{t("去绑定")}</Btn2>}
              <Badge c={r[3]}>{r[2]}</Badge>
            </Row2>
          )) : (<>
            {empFail ? empFailEl : !(members || []).length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 6px" }}>{t("暂无员工 · 把上方邀请码发给同事注册，提交后回这里审批")}</div>}
            {(members || []).map((m: any, i: number) => {
              const apprTo = approvedOv[m.user_id];
              const isPending = m.status === "pending" && !apprTo;
              const roleTxt = apprTo || RL[m.role] || m.role || "—";
              const bound = !!(m.bound || m.feishu_open_id);
              return (
                <div key={m.user_id ?? i}>
                  <Row2 i={i} onClick={() => { if (isPending) setApproving(approving === m.user_id ? null : m.user_id); }}>
                    <span style={{ width: dark ? 34 : 30, height: dark ? 34 : 30, borderRadius: "50%", background: dark ? T.accSoft : "#f2f0f6", color: dark ? T.acc : T.ink2, display: "flex", alignItems: "center", justifyContent: "center", fontSize: dark ? 14 : 13, fontWeight: 700, flex: "0 0 auto" }}>{String(m.name || m.account || "?")[0]}</span>
                    <span style={{ width: 90, fontWeight: 600, flex: "0 0 auto", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{td(m.name || m.account)}</span>
                    <span style={{ flex: 1, minWidth: 0, color: T.ink2, fontSize: 13.5 }}>{td([roleTxt, m.position].filter(Boolean).join(" · "))}</span>
                    {!isPending && "last_login_at" in m && <LastLogin days={daysAgo(m.last_login_at)} dim={T.ink3} />}
                    {isPending ? <Badge c="y">{t("待审批 · 点我设角色")}</Badge> : m.status === "disabled" ? <Badge c="n">{t("已停用")}</Badge> : (<>
                      <Badge c={bound ? "g" : "n"}>{bound ? t("已绑飞书") : t("未绑飞书")}</Badge>
                      {!bound && <Btn2 onClick={(e: any) => { e?.stopPropagation?.(); openClaim(); }}>{t("去绑定")}</Btn2>}
                      {m.role !== "boss" && <Btn2 onClick={(e: any) => { e?.stopPropagation?.(); setInputModal({ tip: `给 ${m.name || m.account} 重置新密码`, placeholder: "8 位起 · 大小写/数字/符号四选三", secret: true, onOk: (npw) => { if (!npw) return; const pp = pwProblem(npw); if (pp) { ping(pp); return; } act(() => api.resetEmployeePw(m.account, npw), "密码已重置，请转告员工"); } }); }}>{t("重置密码")}</Btn2>}
                      {m.role !== "boss" && <Btn2 onClick={(e: any) => { e?.stopPropagation?.(); disableMember(m); }}>{t("停用")}</Btn2>}
                    </>)}
                  </Row2>
                  {isPending && approving === m.user_id && (
                    <div style={{ display: "flex", gap: 8, padding: "2px 0 10px 48px", flexWrap: "wrap" }}>
                      {([["manager", "经理"], ["sales", "销售"], ["ops", "运营"], ["default", "只读"]] as Array<[string, string]>).map(([rk, rlb]) => (
                        <Btn2 key={rk} onClick={() => { setApprovedOv((v) => ({ ...v, [m.user_id]: rlb })); setApproving(null);
                          api.approveEmployee(m.user_id, rk).then(() => { reloadEmp(); ping(`${t("已批准")} ${m.name || m.account} · ${t(rlb)}`); }).catch(() => { setApprovedOv((v) => { const n1 = { ...v }; delete n1[m.user_id]; return n1; }); ping("审批失败，请重试"); }); }}>{t("批准为")} {t(rlb)}</Btn2>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </>))}
          <div style={{ fontSize: 12.5, color: T.ink3, paddingTop: 10 }}>{t("员工登录后只看到自己权限内的页面与数据 · 经营数据仅老板/经理可见 · 权限即时生效")}</div>
        </Section>
          );
          const roleSec = (
        <Section title={t("角色 · 能力范围")} extra={<span style={{ fontSize: 12.5, color: T.ink3 }}>{t("点开看每个角色具体能干什么")}</span>}>
          {(roleCaps?.roles || []).map((r0: any, i: number) => (
            <div key={r0.key || i}>
              <Row2 i={i} onClick={() => setOpenRole(openRole === (r0.key || String(i)) ? null : (r0.key || String(i)))}>
                <span style={{ flex: 1, fontWeight: 600 }}>{t(String(r0.label || r0.key))}{r0.all ? ` · ${t("全部能力")}` : ""}</span>
                <span style={{ color: T.ink3, fontSize: 13, flex: "0 0 auto" }}>{r0.count != null ? `${tn(r0.count, "项")}` : ""} ▾</span>
              </Row2>
              {openRole === (r0.key || String(i)) && (
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6, padding: "2px 0 10px 8px" }}>
                  {(r0.capabilities || []).map((cp: string) => (
                    <span key={cp} style={{ fontSize: 12.5, padding: dark ? "4px 11px" : "2px 8px", borderRadius: dark ? 999 : 6, background: dark ? T.chipBg : "#f3f2f6", border: dark ? T.chipBd : "none", color: T.ink2 }}>{t(cp)}</span>
                  ))}
                </div>
              )}
            </div>
          ))}
          {!(roleCaps?.roles || []).length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{t("登录后显示各角色真实能力清单")}</div>}
          <div style={{ fontSize: 12.5, color: T.ink3, paddingTop: 10 }}>{t("价格红线已移至「知识库」板块管理（老板传红线资料是抓手）· 红线规则不变：任何角色（含老板）受管制/敏感品类均 0 价。")}
            {!dark && <>{" "}<span className="qk-link" onClick={() => setPage("知识库")} style={{ color: T.acc, cursor: "pointer", whiteSpace: "nowrap" }}>{t("打开知识库")} →</span></>}</div>
        </Section>
          );
          const catSec = (
        <Section title={t("能力目录")} extra={<span style={{ fontSize: 12.5, color: T.ink3 }}>{t("六位同事全部本事 · 点「试一试」直接派活")}</span>}>
          {CAPABILITY_CATALOG.map(([who, brief, items], gi) => (
            <div key={who}>
              <Row2 i={gi} onClick={() => setOpenCat(openCat === who ? null : who)}>
                <span style={{ flex: 1, fontWeight: 600 }}>{t(who)} <span style={{ fontWeight: 400, color: T.ink3, fontSize: 13 }}>{t(brief)}</span></span>
                <span style={{ color: T.ink3, fontSize: 13, flex: "0 0 auto" }}>{tn(items.length, "项")} ▾</span>
              </Row2>
              {openCat === who && (
                <div style={{ padding: "2px 0 10px 8px" }}>
                  {items.map(([cap, ask]) => (
                    <div key={cap} style={{ display: "flex", alignItems: "center", gap: 10, padding: "6px 4px", fontSize: 13.5 }}>
                      <span style={{ flex: "0 0 auto", color: T.ink }}>{t(cap)}</span>
                      <span style={{ flex: 1, color: T.ink3, fontSize: 12.5, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{t(ask)}</span>
                      {/* 「打开知识库板块…」两条是导航不是派活（导航按钮绝不丢给 AI）→ 直接打开知识库 */}
                      <span onClick={() => (/^打开知识库板块/.test(ask) ? setPage("知识库") : askTeam0(t(ask)))} className={dark ? undefined : "qk-link"} style={dark ? { flex: "0 0 auto", fontSize: 12.5, padding: "3px 11px", borderRadius: 999, cursor: "pointer", background: T.chipBg, border: T.chipBd, color: T.ink2 }
                        : { flex: "0 0 auto", fontSize: 12.5, cursor: "pointer", color: T.acc, fontWeight: 500 }}>{t(/^打开知识库板块/.test(ask) ? "打开知识库" : "试一试")}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          ))}
        </Section>
          );
          // 能力权限（c）：老板按角色 / 按人勾选（CapabilityPanel·只给老板的页面）
          const capSec = <CapabilityPanel T={T} dark={dark} demo={demo} members={members} Section={Section} GToggle={GToggle} ping={ping} />;
          // 组织架构：部门树 / 设上级 / 表格导入（OrgPanel·只给老板的页面·只是数据，审批与权限不受影响）
          const orgSec = <OrgPanel T={T} dark={dark} demo={demo} Section={Section} Btn2={Btn2} ping={ping} />;
          // 组织架构：额度（角色级 + 个人级·QuotaPanel·只给老板的页面·改动要再验身）——放在能力权限旁边
          const quotaSec = <QuotaPanel T={T} dark={dark} demo={demo} members={members} Section={Section} ping={ping} />;
          // 组织架构：代批（老板给任何有审批职责的人建）+ 管理员与一键收回（只老板）——放在额度后面
          const delegSec = <DelegationPanel T={T} demo={demo} Section={Section} ping={ping} />;
          const adminSec = <AdminPanel T={T} dark={dark} demo={demo} members={members} Section={Section} ping={ping} />;
          // 审批规则积木（条件 → 指定审批人 / 追加一级 / 会签）+ 自动化分级（动作级别 / 大额线 / 熔断）——放在额度后面
          const rulesSec = <ApprovalRulesPanel T={T} dark={dark} demo={demo} Section={Section} ping={ping} />;
          const autoSec = <AutomationPanel T={T} dark={dark} demo={demo} Section={Section} ping={ping} />;
          // 浅色：左=邀请码+团队成员+组织架构+能力权限+额度+审批规则+自动化分级+代批+管理员+能力目录+角色能力（行宽内容），右=权限开关+AI 同事状态；深色原样顺序
          return dark ? <>{invSec}{flagSec}{agSec}{memSec}{orgSec}{capSec}{quotaSec}{rulesSec}{autoSec}{delegSec}{adminSec}{roleSec}{catSec}</> : twoCol(<>{invSec}{memSec}{orgSec}{capSec}{quotaSec}{rulesSec}{autoSec}{delegSec}{adminSec}{catSec}{roleSec}</>, <>{flagSec}{agSec}</>);
        })()}
      </>);
      }
      case "我的积分": {
        if (community) return panelWrap("cost");   // 社区版不收积分：落到成本与用量
        // 计费只按积分：这页＝积分账户（余额·近 30 天·钱花在哪·充值兑换·明细）
        const ledger = demo ? [["今天", "AI 办件 · 报价 3 / 跟进 6", "-420"], ["昨天", "AI 办件 · 晨报 / 台账 / 合同", "-1,180"], ["08-01", "CDK 兑换到账", "+10,000"]]
          : (sub?.points_ledger || []).slice(0, 8).map((r: any) => [String(r.at || r.ts || "").slice(5, 10), r.note || r.reason || "用量结算", `${Number(r.delta) > 0 ? "+" : ""}${Number(r.delta || 0).toLocaleString()}`]);   // 后端字段是 at（原读 ts=真实客户日期列恒空）
        const cu: any = costOv?.usage || null;   // 与「成本与用量」同一份数据（接口只给老板·本页也只给老板）
        const noUse = demo ? false : (!cu || !!cu.unavailable);   // 托管多租户统计不到单个企业用量 → 诚实标空
        const usedTxt = demo ? "8,420" : noUse ? "—" : Number(cu.total_points || 0).toLocaleString();
        const projTxt = demo ? "14,033" : noUse ? "—" : Number(cu.projected_month || 0).toLocaleString();
        const spend: any[] = demo ? [{ agent: "orchestrator", points: 2664, calls: 41 }, { agent: "cockpit", points: 2402, calls: 28 },
          { agent: "sales", points: 1893, calls: 22 }, { agent: "client", points: 1461, calls: 13 }] : (noUse ? [] : (cu.by_agent || []));
        const spendSum = Math.max(1, spend.reduce((x: number, a0: any) => x + Number(a0.points || 0), 0));
        const spendName = (a0: any) => ({ team_feed: "团队动态", constant: "系统", "其他": "其他" } as Record<string, string>)[String(a0.agent || "")] || agentDisplay(a0.agent);
        const ptState = demo ? "" : sub?.points_in_grace ? "积分已用完 · 宽限期内照常使用，充值后自动抵扣"
          : sub?.points_ok === false ? "积分已用完 · 充值或兑换激活码后恢复" : "";
        const doRedeem = async () => {
          const code = cdkIn.trim(); if (!code) { ping("先输入激活码"); return; }
          if (__PUBLIC_DEMO__) { demoUnavailable(); return; }   // 公开演示版：积分兑换 / 充值 / 联系服务台都不提供
          if (demo) { ping("兑换成功示意（演示）"); return; }
          if (actBusyRef.current) return;   // 防连点
          actBusyRef.current = true;
          try {
            // 后端返回键是 points_granted（原读 r.points 永远显示不出）；兑完自动重拉余额与用量。计费只按积分：积分码只到账积分，不
            // 再有「服务延至 +N 个月」。
            const r: any = await api.redeemCdk(code); setCdkIn("");
            const pN = Number(r?.points_granted ?? r?.points ?? 0);
            ping(`${t("兑换成功")}${pN ? ` · ${t("到账")} ${pN.toLocaleString()} ${t("积分")}` : ""}`);
            reloadSub(); if (myRole === "boss") reloadCost();
          }
          catch (e: any) { ping(e?.detail ? td(e.detail) : "激活码无效或已使用"); }
          finally { actBusyRef.current = false; }
        };
        return (<>
        {/* 视觉对齐：浅色三格对齐下方两栏——前两格平分左栏、第三格占右栏（竖线和下面的卡片边对齐）；深色原样一排 */}
        {((tiles: any[]) => dark ? <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))", gap: 14 }}>{tiles}</div>
          : <div style={{ display: "grid", gap: 18, gridTemplateColumns: vw < 1100 ? "minmax(0, 1fr)" : "minmax(0, 1.6fr) minmax(320px, 1fr)" }}>
              <div style={{ display: "grid", gap: 18, gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))" }}>{tiles.slice(0, 2)}</div>{tiles.slice(2)}</div>)(
          [["积分余额", pointsTxt, ptState || "低于 2000 会自动提醒", "充值", demo ? (__PUBLIC_DEMO__ ? demoUnavailable : () => act(() => api.renewRequest(12, "recharge"), "已通知服务台安排充值，会尽快联系您"))
            // 在线充值浮层；支付方式都没开通时浮层里「联系服务方充值」＝原来的人工对接
            : () => openRecharge({ onPaid: () => { reloadSub(); if (myRole === "boss") reloadCost(); },
                onFallback: () => act(() => api.renewRequest(12, "recharge"), "已通知服务台安排充值，会尽快联系您"), toast: ping })],
            ["近 30 天用掉", usedTxt, "只按积分消耗 · 用多少扣多少", "", null],
            ["下月预估", projTxt, noUse ? "这套部署下暂时统计不到用量" : "按近 30 天日均估算", "", null]].map((k: any, i: number) => (
            <div key={k[0]} style={{ ...T.card, borderRadius: 20, padding: dark ? "16px 18px" : "18px 22px",
              animation: `qkUp .5s ${(0.16 + i * 0.08).toFixed(2)}s ease both` }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <span style={{ fontSize: 13, color: T.ink3 }}>{t(String(k[0]))}</span>
                {k[4] ? <ExtraCtx.Provider value={!dark}><Btn2 onClick={k[4]}>{k[3]}</Btn2></ExtraCtx.Provider> : null}
              </div>
              <div style={{ fontSize: 22, fontWeight: 700, margin: "4px 0 4px" }}>{t(String(k[1]))}</div>
              {/* 积分像素格：余额占（余额 + 近 30 天用量）的比例，一格一格亮；下行「约可用 N 天」（算不出就照旧只显示提醒线） */}
              {!dark && i === 0 && fuel ? <div className={`qk-fuel${fuel.low ? " low" : ""}`} style={{ marginTop: 10 }}>
                <PxMeter frac={fuel.frac} tone={fuel.low ? "warn" : "acc"} title={fuel.txt} />
                <div className="cap"><span>{t("按近 30 天用量估算")}</span><b>{fuel.txt}</b></div>
              </div> : <div style={{ fontSize: 12.5, color: T.ink3 }}>{t(String(k[2]))}</div>}
            </div>
          )))}
        {(() => {
          const cdkSec = (
        <Section title={t("激活码")} extra={null}>
          <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
            <input value={cdkIn} maxLength={64} onChange={(e) => setCdkIn(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter" && !(e.nativeEvent as any).isComposing) doRedeem(); }}
              placeholder={t("输入 CDK 激活码，立即到账积分…")}
              style={{ flex: 1, padding: dark ? "10px 16px" : "8px 12px", borderRadius: dark ? 999 : 9, boxSizing: "border-box",
                background: T.chipBg, border: T.chipBd, color: T.ink, fontSize: 14, outline: "none" }} />
            <Btn2 primary onClick={doRedeem}>{t("兑换")}</Btn2>
          </div>
        </Section>
          );
          const ledSec = (
          <Section title={t("积分明细")} extra={<Btn2 onClick={() => {
            if (demo) { ping("演示模式 · 登录后可看全部流水"); return; }
            setLedgerAll({ rows: [], loading: true });
            api.pointsLedgerAll(1000).then((r: any) => setLedgerAll({ rows: r?.ledger || [], loading: false, capped: !!r?.capped }))
              .catch(() => setLedgerAll({ rows: [], loading: false }));
          }}>{t("全部流水")}</Btn2>}>
            {!ledger.length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{t("暂无流水 · 团队开工后这里按次记录")}</div>}
            {/* 列表页统一做法：按天分组 + 收入/支出筛选 + 进出图标 + 金额收入绿色；深色原样 */}
            {!dark && !!ledger.length && (() => {
              const raw: any[] = demo ? [{ ts: Date.now(), note: "AI 办件 · 报价 3 / 跟进 6", delta: -420 }, { ts: Date.now() - 86400000, note: "AI 办件 · 晨报 / 台账 / 合同", delta: -1180 },
                { ts: Date.now() - 10 * 86400000, note: "CDK 兑换到账", delta: 10000 }] : (sub?.points_ledger || []).slice(0, 8);
              return <RecList items={raw} ts={(r) => r.at || r.ts} facet={(r) => (Number(r.delta) > 0 ? "in" : "out")} order={[["in", "收入"], ["out", "支出"]]}
                row={(r, i, first) => ptRow(r, i, first, false)} />;
            })()}
            {dark && ledger.map((r: any, i: number) => (
              <Row2 key={i} i={i}>
                <span style={{ width: dark ? 44 : 54, color: T.ink3, fontSize: 13, flex: "0 0 auto", whiteSpace: "nowrap" }}>{r[0]}</span>
                <span style={{ flex: 1, color: T.body, fontSize: 13.5, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{t(String(r[1]))}</span>
                <span style={{ flex: "0 0 auto", fontWeight: 600, color: String(r[2]).startsWith("+") ? T.badge.g[1] : T.ink2 }}>{r[2]}</span>
              </Row2>
            ))}
          </Section>
          );
          const mgrSec = (
          <Section title={t("专属客户经理")} extra={null}>
            <div style={{ display: "flex", alignItems: "center", gap: 14, paddingTop: 4 }}>
              <span style={{ width: 44, height: 44, borderRadius: "50%", background: T.grad, color: "#fff", display: "flex", flex: "0 0 auto", overflow: "hidden",
                alignItems: "center", justifyContent: "center", fontSize: 16, fontWeight: 700 }}>{Array.from(t("服"))[0]?.toUpperCase()}</span>{/* 头像只取一个字（马来语译文是整词「khidmat」，原来溢出成「hidma」）；中文仍是「服」 */}
              <div style={{ flex: 1 }}>
                <div style={{ fontWeight: 600, fontSize: 14.5 }}>{t("Lucia服务台")}</div>
                <div style={{ fontSize: 13, color: T.ink3, marginTop: 3 }}>{t("充值 / 使用问题 · 工作日 9:00-21:00")}</div>
              </div>
              <Btn2 primary onClick={__PUBLIC_DEMO__ ? demoUnavailable : () => act(() => api.renewRequest(12, "contact"), "已通知客户经理与您联系")}>{t("联系")}</Btn2>
            </div>
          </Section>
          );
          // 这一格改成「钱花在哪」（近 30 天按同事·只积分与次数口径）
          const spendSec = (
        <Section grow title={t("钱花在哪")} extra={<span style={{ fontSize: 12.5, color: T.ink3 }}>{t("近 30 天 · 按同事")}</span>}>
          {!spend.length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{noUse ? t("这套部署下暂时统计不到用量") : t("近 30 天还没有积分消耗")}</div>}
          {spend.slice(0, 6).map((a0: any, i: number) => (
            <Row2 key={String(a0.agent || i)} i={i}>
              <span style={{ width: 96, fontWeight: 600, flex: "0 0 auto" }}>{t(spendName(a0))}</span>
              <span style={{ flex: 1, minWidth: 60 }}>
                {dark ? <span style={{ display: "block", height: 5, borderRadius: 3, background: "#2e2820", overflow: "hidden" }}>
                    <span style={{ display: "block", height: "100%", width: `${Math.round(Number(a0.points || 0) / spendSum * 100)}%`, background: T.grad }} /></span>
                  : <PxMeter frac={Number(a0.points || 0) / spendSum} rows={1} />}
              </span>
              <span style={{ flex: "0 0 auto", color: T.ink2, fontSize: 13, whiteSpace: "nowrap" }}>{`${tn(Number(a0.calls || 0), "次")} · ${Number(a0.points || 0).toLocaleString()} ${t("分")}`}</span>
            </Row2>
          ))}
        </Section>
          );
          const verSec = (
        <Section title={t("应用与版本")} extra={<Btn2 onClick={() => { checkUpdate(); setTimeout(() => { try { window.location.reload(); } catch { /* ignore */ } }, 1200); }}>{t("刷新升级")}</Btn2>}>
          <div style={{ fontSize: 14, color: T.body, padding: "6px 2px" }}>{t("网页版")} · v{__APP_VERSION__}</div>
        </Section>
          );
          const actSec = (
        <Section title={t("团队活跃 · 近 14 天")} extra={null}>
          {/* 后端逐日字段是 calls（原读 points/value → 真实数据恒为 0、柱子全是最矮一截）；浅色=像素柱（高度取整到格子） */}
          {(() => { const sr = (demo ? [12, 18, 9, 22, 30, 26, 8, 6, 24, 31, 28, 35, 19, 27] : (usageSer?.series || usageSer?.days || [])) as any[];
            const vals = sr.map((x: any) => Number(typeof x === "object" && x ? (x.calls ?? x.points ?? x.value) : x) || 0);
            const mx = Math.max(...vals, 1);
            return vals.length ? (
              <div style={{ display: "flex", alignItems: "flex-end", gap: dark ? 5 : 6, height: 64, padding: "4px 2px" }}>
                {vals.map((v0, i) => dark ? (
                  <div key={i} style={{ flex: 1, height: `${Math.max(4, Math.round((v0 / mx) * 100))}%`, borderRadius: 4, background: T.grad, opacity: .55 + (v0 / mx) * .45 }} />
                ) : (
                  <div key={i} className="qk-px" title={`${v0}`} style={{ flex: 1, height: `${Math.max(6, Math.round(((v0 / mx) * 54) / 6) * 6)}px`,
                    background: i === vals.length - 1 ? "linear-gradient(180deg,#8b5cf6,#6d28d9)" : "linear-gradient(180deg,#c4b5fd,#8b5cf6)", opacity: i === vals.length - 1 ? 1 : .55 + (v0 / mx) * .4 }} />
                ))}
              </div>
            ) : <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{t("暂无活跃数据")}</div>; })()}
        </Section>
          );
          const updSec = (
        <Section title={t("可用进化更新")} extra={<span style={{ fontSize: 12.5, color: T.ink3 }}>{t("厂商上架 · 老板一键生效 · 不另收费")}</span>}>
          {(evoAvail?.items || evoAvail?.available || []).map((it0: any, i: number) => (
            <Row2 key={it0.id ?? i} i={i}>
              <span style={{ flex: 1, fontWeight: 600 }}>{td(it0.title || it0.name || "") || tf("更新 #{n}", { n: it0.id })}</span>
              <span style={{ flex: 2, color: T.ink2, fontSize: 13.5 }}>{it0.note || it0.desc || ""}</span>
              <Btn2 primary={dark} onClick={() => act(async () => { const r = await api.evolutionApply(it0.id); reloadSub(); return r; }, "已生效 · AI 团队能力已更新")}>{t("一键生效")}</Btn2>
            </Row2>
          ))}
          {!(evoAvail?.items || evoAvail?.available || []).length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px", textAlign: "center" }}>{t("暂无可用更新（厂商上架后在此一键生效）")}</div>}
        </Section>
          );
          // 浅色：原「积分明细｜专属客户经理」1fr 1fr 行网格高矮不一（客户经理卡被拉高留白）→ 两栏各自堆叠；深色原样
          return dark ? (<>{cdkSec}
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 14 }}>{ledSec}{mgrSec}</div>
            {spendSec}{verSec}{actSec}{updSec}</>)
            : twoCol(<>{ledSec}{spendSec}</>, <>{cdkSec}{mgrSec}{verSec}{actSec}{updSec}</>);
        })()}
      </>);
      }
      case "系统上线": {
        const onlineNow = demo ? sysOnline : (glOv ?? !!gl?.online);
        // 就绪检查原件（后端 go-live checks）：SmartGuide 与深色分支吃 [名称, 说明, 通过] 三元组（原样）；
        // 浅色页 / 健康报告 / 计数一律只读 systemReport 去重后的清单（就绪检查 ∪ 三道闸·同一 id 只算一次）。
        const glChecks: any[] = demo ? DEMO_GO_LIVE.checks : (gl?.checks || []);
        const checks: Array<[string, string, boolean]> = glChecks.map((c: any) => [String(c.label || c.name || "检查项"), String(c.note || c.detail || ""), !!c.ok]);
        const toggleLive = async () => {
          if (demo) { setSysOnline(v => !v); ping(sysOnline ? "已下线（演示）" : "已上线（演示）"); return; }
          const next = !onlineNow;
          if (!(await uiConfirm(next ? "确认一键上线？上线后 AI 客服正式对客接待。" : "确认下线？下线后对外只回「建设中」。"))) return;
          api.setGoLive(next).then(() => { setGlOv(next); ping(next ? "已上线 · 对外服务中" : "已下线"); })
            .catch((e: any) => ping(e?.detail || "操作失败，请重试"));
        };
        const chan: Array<[string, string, string, string, (() => void) | null]> = demo
          ? [["消息中枢", "正常", "g", "", null], ["数据存储", "正常", "g", "", null],
             ["飞书", "已接入 · @ AI 同事即派活", "g", "配置助手", () => setModal("feishu")],
             ["企业微信", "未接通 · 开通后全员一次接入", "n", "去开通", () => setInfoModal("wecom")],
             ["微信", "已接通 · 个人微信直接指挥", "g", "打开微信", () => openIM("weixin://", "正在打开微信… 找到 ClawBot 会话即可指挥团队")],
             ["网页客服", "对外接待中", "g", "查看", () => setInfoModal("kefu")],
             ["WorkBuddy 秘书", "已接入 · 手机上随时指挥团队", "g", "查看", () => setInfoModal("workbuddy")]]
          : [["消息中枢", st?.redis_ok ? "正常" : "待检查", st?.redis_ok ? "g" : "n", "", null],
             ["数据存储", st?.db_ok ? "正常" : "待检查", st?.db_ok ? "g" : "n", "", null],
             ["飞书", (st?.feishu_live ?? st?.feishu_configured) ? "已接入 · @ AI 同事即派活" : "未接入 · 可选", (st?.feishu_live ?? st?.feishu_configured) ? "g" : "n", "配置助手", () => setModal("feishu")],
             ["企业微信", st?.wecom_on ? "已接通 · 全员一次接入" : "未接通 · 开通后全员一次接入", st?.wecom_on ? "g" : "n", st?.wecom_on ? "打开企业微信" : "去开通", st?.wecom_on ? () => openIM("wxwork://", "正在打开企业微信… 工作台里点开应用即可聊") : () => setInfoModal("wecom")],
             ["微信", st?.wechat_on ? "已接通 · 个人微信直接指挥" : "未接通", st?.wechat_on ? "g" : "n", "打开微信", () => openIM("weixin://", "正在打开微信… 找到 ClawBot 会话即可指挥团队")],
             ["网页客服", onlineNow ? "对外接待中" : "未上线", onlineNow ? "g" : "n", "查看", () => { if (st?.kefu_url) window.open(st.kefu_url, "_blank"); else setInfoModal("kefu"); }],
             ["WorkBuddy 秘书", "手机上随时指挥团队", "g", "查看", () => setInfoModal("workbuddy")]];
        // 去核对价格红线：打开知识库并直接落在「价格红线」页签（页签版·锚点 qk-redline-sec 仍可用）
        const goRedline = () => { _kbWant("redline"); setPage("知识库"); scrollToId("qk-redline-sec"); };
        // ── 唯一检查清单：上线检查 + 服务 + 渠道 → 页顶「需要处理」/ 健康报告头部 / 重新检查提示 同一个 summarize()
        const st0 = demo ? DEMO_SYSTEM_STATUS : st;
        const overseas = demo ? DEMO_CHANNELS.channels : (chsL ? undefined : (Array.isArray(chs?.channels) ? chs.channels : null));
        const publish = demo ? DEMO_PUBLISH.platforms : (pubsL ? undefined : (Array.isArray(pubs?.platforms) ? pubs.platforms : null));
        const connections = demo || connsL ? null : (Array.isArray(conns0?.groups) ? conns0.groups : null);
        const reportRows: ReportRow[] = allRows({ checks: glChecks, gates: lgates?.gates, st: st0, overseas, online: onlineNow, publish, connections });
        const goFix = (r: ReportRow) => {
          if (r.fix === "redline") { goRedline(); return; }
          setPage(r.fix === "prices" ? "价格管理" : r.fix === "staff" ? "员工与权限" : "知识库");
        };
        // 重新检查（不许丢给 AI）：重拉就绪检查 / 三道闸 / 系统状态 / 渠道四个只读接口（后端 GET 即实时现算），拿到结果才算完成
        // → 提示「N 项需要处理」——N 与健康报告头部、页顶计数是同一函数同一份数据（根治 3 vs 5）。
        const recheckAll = async () => {
          if (recheckBusy.current) return;
          recheckBusy.current = true;
          setRcBusy(true);
          const t0 = Date.now();
          try {
            let rows: ReportRow[] = reportRows;
            if (demo) {
              await new Promise((r) => window.setTimeout(r, 900));
            } else {
              const [g, lg, s0, c0, p0, n0] = await Promise.all([api.goLive(), api.launchGates().catch(() => null),
                api.systemStatus().catch(() => null), api.channels().catch(() => null), api.publishConnectOptions().catch(() => null),
                api.connectionsOverview().catch(() => null)]);
              if (g) { putGl(g); setGlOv(null); }
              if (lg) putGates(lg);
              if (s0) putSt(s0);
              if (c0) putChs(c0);
              if (p0) putPubs(p0);
              if (n0) putConns(n0);
              setRlGen((x) => x + 1);   // 智能建议条一起刷新
              loadGuideOnb();           // 开箱四步的判定跟着刷新（D4-1）
              const on1 = (g as any)?.online != null ? !!(g as any).online : onlineNow;
              rows = allRows({ checks: (g as any)?.checks || [], gates: ((lg as any) || lgates)?.gates, st: s0 || st,
                overseas: Array.isArray((c0 as any)?.channels) ? (c0 as any).channels : (overseas ?? null), online: on1,
                publish: Array.isArray((p0 as any)?.platforms) ? (p0 as any).platforms : (publish ?? null),
                connections: Array.isArray((n0 as any)?.groups) ? (n0 as any).groups : connections });
            }
            const wait = Math.max(0, 600 - (Date.now() - t0));   // 「检查中」至少停留 600ms，一闪而过看不出重查了
            if (wait) await new Promise((r) => window.setTimeout(r, wait));
            setSysAt(Date.now());
            const n = summarize(rows).bad;
            ping(n ? `${t("检查完成")}：${n} ${t("项需要处理")}` : `${t("检查完成")}：${t("全部正常")}`);
            fxMark("ok");
          } catch (e: any) {
            ping(e?.detail || "检查没完成，请重试"); fxMark("fail");
          } finally { recheckBusy.current = false; setRcBusy(false); setRcPop((p) => p + 1); }
        };
        // 健康报告（不许丢给 AI）：同一份 reportRows 整理成一页弹窗；「去处理」=确定性导航/说明浮层
        const healthAct = (r: ReportRow): HealthAct => {
          if (r.group === "launch") return { label: "去处理", run: () => goFix(r) };
          if (r.group === "service") return { label: "联系服务台", run: () => setPage("设置") };
          const k = r.channel || "";
          if (k === "feishu") return { label: r.state === "bad" ? "查看" : "连接", run: () => setModal("feishu") };
          if (k === "wecom" || k === "wechat") return { label: "连接", run: () => openImSetup(k) };
          if (k === "kefu" || k === "workbuddy") return { label: "说明", run: () => openImSetup(k) };
          if ((OVERSEAS_KEYS as readonly string[]).includes(k) && r.group === "channel") return { label: "连接", run: () => { openChannelConnect(k as OverseasKey, { onChange: () => { if (!demo) reloadChs(); } }); } };
          // 发布渠道：连接 / 设置=同一个向导（确定性·绝不交给 AI）；即将开放=没有可做的 → 不给动作
          if (r.group === "publish" && (PUBLISH_KEYS as readonly string[]).includes(k) && !r.soon && r.detail !== "暂不可用") {
            return { label: r.state === "bad" ? "设置" : "连接", run: () => { openPublishConnect(k as PublishKey, { demo, onChange: () => { if (!demo) reloadPubs(); } }); } };
          }
          // CRM / 进销存连接：去那一组所在的页面处理（CRM 在本页的 CRM 卡 / 系统状态页；进销存在「渠道与数据」）
          if (r.group === "connection" && r.state === "bad") return { label: "去处理", run: () => { setHealthOpen(false); setPage(r.page || "系统状态"); } };
          return null;
        };
        const healthEl = healthOpen ? (
          <HealthReportModal rows={reportRows} checkedAt={sysAt} demo={demo} onRecheck={recheckAll} onClose={() => setHealthOpen(false)} act={healthAct} />
        ) : null;
        // 开箱四步：弹窗与「快速开始」卡只读这一份——同一批检查行 + 飞书通道行 + 上线状态 + 开箱引导状态
        const feishuOnNow = reportRows.find((r) => r.id === "channel:feishu")?.state === "ok";
        const guide = guideSteps({ launch: reportRows, feishuOn: feishuOnNow, online: onlineNow, onb: demo ? null : guideOnb });
        // 智能引导弹窗：数据全用本页已取到的 checks / 三道闸 / 上线状态 / 飞书通道 / 引导状态（不重复请求）
        const guideEl = guideOpen ? (
          <SmartGuide checks={checks} gates={lgates?.gates || []} steps={guide} onb={demo ? null : guideOnb} demo={demo}
            feishuOn={feishuOnNow}
            onClose={() => setGuideOpen(false)}
            onFeishu={() => setModal("feishu")}
            onKb={() => setPage("知识库")}
            onRedline={goRedline}
            onGoLive={() => scrollToId("qk-golive-btn")}
            onNav={(pg: string) => setPage(pg)}
            onAskEsther={() => run("把开箱四步的引导再走一遍给我看")} />
        ) : null;
        if (!dark) {
          // 页顶状态条（结论 + 服务 + 三个数 + 健康报告/上线）→ 左「上线检查」右「渠道 / 记忆系统」→ 底部「快速开始 / 飞书集成 /
          // 安全与合规」。每区最多一个实心按钮（只有未上线时的「上线」）；其余描边；同一事实只出现一次；数字=列表（
          // systemReport.summarize）。
          const launch = reportRows.filter((r) => r.group === "launch");
          const svc = reportRows.filter((r) => r.group === "service");
          const chRows = reportRows.filter((r) => r.group === "channel");
          const all = summarize(reportRows), ls = summarize(launch), ss = summarize(svc);
          const chOn = chRows.filter((r) => r.state === "ok").length, chN = chRows.filter((r) => r.state !== "na").length;
          const rlItems: any[] = Array.isArray(rlSug?.items) ? rlSug.items : [];
          const rlAdd: string[] = rlItems.filter((x: any) => x?.suggestion === "add").map((x: any) => String(x.category || "")).filter(Boolean);
          const confirmRl = async () => {
            if (!(await uiConfirm(`${t("按建议把这些品类加入价格红线（加入后任何渠道都不报价）：")}${rlAdd.map((c) => td(c)).join("、")}`))) return;
            if (demo) { ping(`${t("已加入")} ${rlAdd.length} ${t("个品类")}（${t("演示")}）`); return; }
            let n = 0; const notes: string[] = [];
            for (const c of rlAdd) {
              try { const r: any = await api.redlineAdd(c); n++; if (r?.note) notes.push(td(String(r.note))); }
              catch { /* 失败的留在建议里，下次再确认 */ }
            }
            ping(n === rlAdd.length ? `${t("已加入")} ${n} ${t("个品类")}` : `${t("已加入")} ${n} ${t("个品类")} · ${rlAdd.length - n} ${t("个没加上，请重试")}`);
            // 后端「品名→品类」关联提醒必须让老板看到（同 RedlineBlock：加了个保护不到产品的词不能装作已 0 价）
            if (notes.length) window.setTimeout(() => ping(notes[0]), 1800);
            reloadGl(); reloadGates(); setRlGen((g) => g + 1);
          };
          // 智能建议（只挂在「价格红线」待处理项下面）：确认=逐个调用原「加红线词」接口；拿不准的只列不动
          const rlStrip = !rlItems.length ? null : (
            <div className="qs-in qk-well" onClick={(e) => e.stopPropagation()} style={{ marginTop: 10, padding: "10px 12px", borderRadius: 12, background: "#f8f6fd",
              border: "1px solid #ece6fb", fontSize: 13, display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap", cursor: "default" }}>
              <span style={{ fontWeight: 600, color: "var(--qs-ink)", display: "inline-flex", alignItems: "center", gap: 6 }}><QsIcon name="sparkle" size={14} />{t("智能建议")}</span>
              <span style={{ display: "flex", gap: 6, flexWrap: "wrap", flex: "0 1 auto", minWidth: 0 }}>
                {rlItems.map((x: any, j: number) => {
                  const sg = x?.suggestion === "add" ? "add" : x?.suggestion === "skip" ? "skip" : "unsure";
                  return <span key={j} title={x?.reason ? td(String(x.reason)) : undefined} className={`qs-pill ${sg === "add" ? "bad" : sg === "skip" ? "ok" : "off"}`}>
                    {td(String(x?.category || ""))} · {t(sg === "add" ? "建议加入" : sg === "skip" ? "无需加入" : "待定")}</span>;
                })}
              </span>
              {!!rlAdd.length && <span style={{ marginLeft: "auto" }}><QsLink onClick={confirmRl}>{t("按建议确认")}</QsLink></span>}
            </div>
          );
          const stepDone = guide.map((s) => s.done);   // 与「智能引导」弹窗同一份（原来这里自己另算一遍 → 0/4 对 1/4）
          const steps: Array<[string, string, () => void]> = [
            ["连接飞书", guide[0].skipped ? "已选择暂不用飞书 · 以后随时可在配置助手补接" : "把 AI 同事们接入飞书", () => setModal("feishu")],
            ["建立知识库", "上传产品与业务资料", () => setPage("知识库")],
            ["核对价格红线", "逐个品类确认是否需要保护", goRedline],
            ["上线", "开始对外接待客户咨询", () => (onlineNow ? scrollToId("qk-golive-btn") : toggleLive())],
          ];
          const STATE_TXT: Record<string, string> = { ok: "正常", bad: "异常", wait: "检测中", off: "未开通", na: "" };
          return (
          <div className={`qs qs-page${vw < 1100 ? " qs-one" : ""}`}>
            {guideEl}{healthEl}
            <section className="qs-hero qs-in">
              <div className="qs-hero-main">
                <span style={{ marginTop: 8 }}><QsDot lg live state={onlineNow ? (ss.bad ? "bad" : "ok") : "off"} /></span>
                <div style={{ minWidth: 0 }}>
                  <div className="qs-hero-tt">{onlineNow ? t("服务中") : t("未上线")}</div>
                  <div className="qs-hero-sub">{onlineNow ? t("AI 团队已上线，正在接待客户咨询") : t("上线后 AI 客服开始接待客户咨询")}</div>
                  <div className="qs-hero-chips">
                    {svc.map((r) => <span key={r.id}><QsDot state={r.state} />{t(r.name)} {t(STATE_TXT[r.state])}</span>)}
                  </div>
                </div>
              </div>
              <div className="qs-hero-side">
                <QsStat value={all.bad} label={t("需要处理")} tone={all.bad ? "bad" : "ok"} />
                {!!ls.total && <Gauge p={ls.ok / ls.total} label={t("上线检查")} size={136} center={<span className="n"><CountUp text={`${ls.ok}/${ls.total}`} ms={1200} /></span>} />}
                <QsStat value={`${chOn}/${chN}`} label={t("渠道已连接")} />
                <div className="qs-hero-btns">
                  <QsBtn icon="report" onClick={() => setHealthOpen(true)}>{t("健康报告")}</QsBtn>
                  {onlineNow ? <QsBtn id="qk-golive-btn" kind="danger" onClick={toggleLive}>{t("下线")}</QsBtn>
                    : <QsBtn id="qk-golive-btn" kind="pri" onClick={toggleLive}>{t("上线")}</QsBtn>}
                </div>
              </div>
            </section>
            <div className="qs-cols">
              <div className="qs-stack">
                <QsCard title={t("上线检查")} sub={ls.total ? (ls.bad ? `${ls.bad} ${t("项需要处理")}` : t("全部就绪")) : undefined}
                  action={<QsBtn sm icon="refresh" disabled={rcBusy} onClick={recheckAll}>{rcBusy ? t("检查中…") : t("重新检查")}</QsBtn>}>
                  {rcBusy && <div className="qs-ailine" style={{ margin: "2px 0 4px", borderRadius: 2 }} />}
                  {rcBusy ? launch.map((r, i) => <QsSkelRow key={r.id} i={i} />)
                    : <LaunchList key={`rc${rcPop}`} rows={launch} go={goFix} extraFor={(r) => (r.id === "launch:redline" ? rlStrip : null)} />}
                </QsCard>
                <QsCard title={t("快速开始")} sub={<span style={{ display: "inline-flex", alignItems: "center", gap: 10 }}>{`${stepDone.filter(Boolean).length}/4 ${t("已完成")}`}
                  {/* 瓷面：完成度=刻度条（概念稿底部那排格子） */}
                  <span className="qk-ticks" style={{ width: 96, ["--p" as any]: stepDone.filter(Boolean).length / 4 }} /></span>}
                  action={<QsBtn sm onClick={() => setGuideOpen(true)}>{t("查看引导")}</QsBtn>}>
                  {steps.map(([name, desc, go], i) => (
                    <QsRow key={name} i={i} first={i === 0} onClick={go}
                      lead={stepDone[i] ? <QsStatus state="ok" /> : <span className="qs-ico" style={{ border: "1.5px solid var(--qs-line2)", fontSize: 11, fontWeight: 600, color: "var(--qs-ink2)" }}>{i + 1}</span>}
                      title={<span style={{ color: stepDone[i] ? "var(--qs-ink2)" : undefined }}>{t(name)}</span>} desc={t(desc)}
                      right={<QsIcon name="chevron" size={16} style={{ color: "var(--qs-ink3)" }} />} />
                  ))}
                  <div style={{ height: 6 }} />
                </QsCard>
                <QsCard title={t("记忆系统")} action={<QsBtn sm onClick={openCompact}>{t("整理记忆")}</QsBtn>}>
                  {([["brain", "分层记忆", "按人员、客户、项目分区隔离，越用越了解业务"], ["book", "长期记忆", "历史内容自动归档，再次提及时可召回"],
                     ["users", "任务交接", "转交任务时自动携带上下文，客户无需重复说明"]] as Array<[string, string, string]>).map(([ic, name, desc], i) => (
                    <QsRow key={name} i={i} first={i === 0} lead={<span className="qs-glyph"><QsIcon name={ic} /></span>} title={t(name)} desc={t(desc)} />
                  ))}
                  <div style={{ height: 6 }} />
                </QsCard>
              </div>
              <div className="qs-stack">
                <ChannelsCard rows={chRows} notify={ping} onFeishu={() => setModal("feishu")} kefuUrl={st0?.kefu_url} onChanged={() => { if (!demo) reloadChs(); }} />
                <PublishChannelsCard rows={reportRows.filter((r) => r.group === "publish")} note={demo ? "" : pubs?.media_note}
                  onChanged={() => { if (!demo) reloadPubs(); }} demo={demo} />
                <CrmCard demo={demo} />
              </div>
            </div>
            <div className="qs-cols2">
              <QsCard title={t("飞书集成")} action={<QsBtn sm icon="external" onClick={() => openIM("feishu://")}>{t("打开飞书")}</QsBtn>}>
                {([["AI 团队群", "AI 同事们在同一群聊，@ 谁由谁处理"], ["每日晨会", "工作日 08:30 由 Nova 主持，各 AI 同事依次汇报"],
                   ["@ 指派任务", "群里 @Aria 出报价、@Atlas 看经营，即说即办"], ["多媒体消息", "语音、图片、文件、视频可直接发给 AI 同事"],
                   ["群内审批", "大额订单在群里回复「批准 单号」即可审批"], ["合规提醒", "绝对化承诺自动提醒，敏感品类自动送审"]] as Array<[string, string]>).map(([name, desc], i) => (
                  <QsRow key={name} i={i} first={i === 0} title={t(name)} desc={t(desc)} />
                ))}
                <div style={{ height: 6 }} />
              </QsCard>
              <QsCard title={t("安全与合规")} action={<QsBtn sm icon="shield" onClick={openComplianceDoc}>{t("查看文档")}</QsBtn>}>
                {([["server", "私有部署", "业务数据存放在企业自己的服务器"], ["lock", "传输加密", "对外访问全程 HTTPS 加密"],
                   ["audit", "操作留痕", "关键操作可追溯，审计日志防篡改"], ["tag", "价格红线", "受管制品类在任何渠道都不显示价格"],
                   ["users", "权限分级", "按角色隔离，经营数据仅老板与经理可见"]] as Array<[string, string, string]>).map(([ic, name, desc], i) => (
                  <QsRow key={name} i={i} first={i === 0} lead={<span className="qs-glyph"><QsIcon name={ic} /></span>} title={t(name)} desc={t(desc)} />
                ))}
                <div style={{ height: 6 }} />
              </QsCard>
            </div>
          </div>);
        }
        return (<>
        {guideEl}{healthEl}
        <div style={{ ...T.card, borderRadius: dark ? 18 : 14, padding: "15px 18px", display: "flex", alignItems: "center", gap: 14,
          background: onlineNow
            ? (dark ? "rgba(139,92,246,.10)" : "#ffffff")
            : (T.card.background as string),
          animation: "qkUp .5s .12s ease both" }}>
          <span style={{ width: 10, height: 10, borderRadius: "50%", background: onlineNow ? (dark ? T.acc : "#15803d") : (dark ? "#4a4238" : "#c9c9cf"), flex: "0 0 auto" }} />
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 15.5, fontWeight: 700 }}>{onlineNow ? t("AI 团队已上线 · 对外服务中") : t("未上线 · 对外只回「建设中」")}</div>
            <div style={{ fontSize: 13, color: T.ink3, marginTop: 3 }}>{onlineNow ? t("客户咨询正常接待") : t("上线后 AI 客服才正式对客接待")}</div>
          </div>
          <button id="qk-golive-btn" onClick={toggleLive} className={!dark && onlineNow ? "qk-obtn qk-obtn-d" : undefined}
            style={!dark ? (onlineNow
              // 下线=描边+红字（危险次要动作·原灰色文字看不清）；一键上线=实心紫主按钮
              ? { borderRadius: 8, height: 32, boxSizing: "border-box", padding: "0 14px", fontSize: 13, fontWeight: 500, cursor: "pointer", color: "#c2410c", background: "#fff", border: "1px solid #d9d5e3", fontFamily: "inherit" }
              : { borderRadius: 8, padding: "8px 18px", fontSize: 13.5, fontWeight: 600, cursor: "pointer", color: "#fff", background: T.acc, border: "none", fontFamily: "inherit" })
            : { borderRadius: 12, padding: "10px 20px", fontSize: 14, fontWeight: 600, cursor: "pointer",
              color: onlineNow ? "#c0392b" : T.acc,
              background: onlineNow
                ? "linear-gradient(135deg, rgba(214,58,42,.22), rgba(255,255,255,.62) 55%, rgba(192,57,43,.16))"
                : "linear-gradient(135deg, rgba(139,92,246,.30), rgba(255,255,255,.60) 55%, rgba(109,40,217,.22))",
              border: onlineNow ? "1px solid rgba(214,58,42,.4)" : "1px solid rgba(139,92,246,.45)",
              boxShadow: "inset 0 1.5px 1px rgba(255,255,255,.9), 0 6px 18px rgba(76,50,160,.15)",
              backdropFilter: "blur(20px) saturate(1.35)", WebkitBackdropFilter: "blur(20px) saturate(1.35)" }}>{t(onlineNow ? "下线" : "一键上线")}</button>
        </div>
        <Section title={t("就绪检查")} extra={<Btn2 onClick={recheckAll}>{t("重新体检")}</Btn2>}>
          {!checks.length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{t("暂无体检数据 · 点「重新体检」让团队跑一遍")}</div>}
          {checks.map((r, i) => (
            <Row2 key={i} i={i} onClick={() => { if (!r[2]) { const rr = reportRows.find((x) => x.id === `launch:${launchIdOf(glChecks[i])}`); if (rr) goFix(rr); else setHealthOpen(true); } }}>
              <span style={{ width: 17, height: 17, borderRadius: 6, background: r[2] ? (dark ? T.accSoft : "#ecf7ef") : (dark ? "rgba(220,53,40,.12)" : "#fdf1ea"), color: r[2] ? (dark ? T.acc : "#15803d") : (dark ? "#d63a2a" : "#c2410c"), display: "flex",
                alignItems: "center", justifyContent: "center", fontSize: 11, fontWeight: 700, flex: "0 0 auto" }}>{r[2] ? "✓" : "!"}</span>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontWeight: 600, fontSize: 14 }}>{t(String(r[0]))}</div>
                {!!r[1] && <div style={{ fontSize: 12.5, color: T.ink3, marginTop: 2 }}>{t(String(r[1]))}</div>}
              </div>
              <span style={{ color: r[2] ? (dark ? T.acc : "#15803d") : (dark ? "#d63a2a" : "#c2410c"), fontSize: 13.5, fontWeight: 600, flex: "0 0 auto" }}>{r[2] ? t("通过") : t("待处理")}</span>
            </Row2>
          ))}
        </Section>
        {!!(lgates?.gates || []).length && (
        <Section title={t("上线三道闸")} extra={<span style={{ fontSize: 12.5, color: lgates.pass ? T.ink3 : "#c2410c" }}>{lgates.pass ? t("三道闸都已通过") : t("还差几项才能上线")}</span>}>
          {(lgates.gates || []).map((g: any, i: number) => (
            <Row2 key={g.key || i} i={i}>
              <span style={{ width: 17, height: 17, borderRadius: 6, background: g.pass ? (dark ? T.accSoft : "#ecf7ef") : (dark ? "rgba(220,53,40,.12)" : "#fdf1ea"), color: g.pass ? (dark ? T.acc : "#15803d") : (dark ? "#d63a2a" : "#c2410c"), display: "flex",
                alignItems: "center", justifyContent: "center", fontSize: 11, fontWeight: 700, flex: "0 0 auto" }}>{g.pass ? "✓" : "!"}</span>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontWeight: 600, fontSize: 14 }}>{td(String(g.label || g.key || ""))}</div>
                {!g.pass && !!g.reason && <div style={{ fontSize: 12.5, color: T.ink3, marginTop: 2 }}>{td(String(g.reason))}</div>}
              </div>
              <span style={{ color: g.pass ? (dark ? T.acc : "#15803d") : (dark ? "#d63a2a" : "#c2410c"), fontSize: 13.5, fontWeight: 600, flex: "0 0 auto" }}>{g.pass ? t("通过") : t("待处理")}</span>
            </Row2>
          ))}
        </Section>)}
        <Section title={t("开箱即用 · 四步走完就能上岗")} extra={<Btn2 onClick={() => setGuideOpen(true)}>{t("重看引导")}</Btn2>}>
          <div style={{ display: "flex", alignItems: "center", gap: 6, paddingTop: 4, flexWrap: "wrap" }}>
            {([["接入飞书", () => setModal("feishu")], ["上传资料建知识库", () => setPage("知识库")], ["核对价格红线", () => setPage("知识库")], ["一键上线", toggleLive]] as Array<[string, () => void]>).map(([st0, go0], i) => (
              <div key={st0} style={{ display: "flex", alignItems: "center", gap: 6, animation: `qkUp .4s ${(0.18 + i * 0.07).toFixed(2)}s ease both` }}>
                <div onClick={go0} className={dark ? undefined : "qk-tool"} style={{ display: "flex", alignItems: "center", gap: 8, padding: dark ? "8px 14px" : "4px 2px",
                  borderRadius: 999, cursor: "pointer", background: dark ? T.badge.g[0] : "transparent", fontSize: 13.5, color: dark ? undefined : T.ink }}>
                  <span style={{ width: 17, height: 17, borderRadius: "50%", background: dark ? T.badge.g[1] : "#f2f0f6", color: dark ? "#141210" : T.ink2,
                    display: "flex", alignItems: "center", justifyContent: "center", fontSize: 11, fontWeight: 700 }}>{i + 1}</span>
                  <span style={{ color: dark ? T.badge.g[1] : undefined, fontWeight: 600 }}>{t(st0)}</span>
                </div>
                {i < 3 && <span style={{ color: T.ink3, fontSize: 13 }}>→</span>}
              </div>
            ))}
            <span style={{ fontSize: 12.5, color: T.ink3, marginLeft: 8 }}>{t("新员工照这四步 10 分钟上手")}</span>
          </div>
        </Section>
        <Section title={t("飞书协作 · 像带真员工一样带 AI 团队")} extra={<Btn2 onClick={() => openIM("feishu://", "正在打开飞书… 进「AI 团队」群即可 @ 派活")}>{t("打开飞书")}</Btn2>}>
          {[["AI 团队群", "拉个群把 6 名 AI 同事都请进来 · @ 谁谁接活", "g"], ["每日晨会", "工作日 08:30 · Nova 主持全员汇报", "g"], ["@ 派活", "群里 @Aria 出报价、@Atlas 看经营，即说即办", "g"], ["什么都能发", "语音 / 图片 / 文件 / 视频直接发给 AI 同事", "g"], ["飞书审批", "大额单群里回「批准 单号」即批 · 不用打开后台", "g"], ["合规雷达", "AI 同事互相把关用语 · 绝对化承诺自动提醒 · 敏感品类自动送审", "g"]].map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={DOT_ON} />
              <span style={{ width: 90, fontWeight: 600, flex: "0 0 auto" }}>{t(String(r[0]))}</span>
              <span style={{ flex: 1, color: T.ink2, fontSize: 13.5 }}>{t(String(r[1]))}</span>
            </Row2>
          ))}
        </Section>
        <Section title={t("团队记忆")} extra={<Btn2 onClick={openCompact}>{t("整理记忆")}</Btn2>}>
          {[["记忆分层", "按人/客户/项目分区隔离 · 越用越懂你"], ["长期记忆库", "老内容自动归档 · 提到旧事还能召回"], ["同事交接", "转交任务自动带上下文 · 客户不用重复说"]].map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={{ width: 90, fontWeight: 600, flex: "0 0 auto" }}>{t(String(r[0]))}</span>
              <span style={{ flex: 1, color: T.ink2, fontSize: 13.5 }}>{t(String(r[1]))}</span>
              <Badge c="g">{t("在线")}</Badge>
            </Row2>
          ))}
        </Section>
        <Section grow title={t("接入通道")} extra={<Btn2 onClick={() => setHealthOpen(true)}>{t("健康报告")}</Btn2>}>
          {chan.map((r, i) => (
            <Row2 key={i} i={i}>
              <span style={r[2] === "g" ? DOT_ON : DOT_OFF} />
              <span style={{ width: 110, fontWeight: 600, flex: "0 0 auto" }}>{t(String(r[0]))}</span>
              <span style={{ flex: 1, color: T.ink2, fontSize: 13.5 }}>{t(String(r[1]))}</span>
              {!!r[3] && <Btn2 onClick={(e: any) => { e?.stopPropagation?.(); r[4]?.(); }}>{r[3]}</Btn2>}
            </Row2>
          ))}
        </Section>
        <Section title={t("安全承诺")} extra={<Btn2 onClick={openComplianceDoc}>{t("合规文档")}</Btn2>}>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", paddingTop: 2 }}>
            {["私有部署 · 数据不出企业", "传输全程加密", "每一步操作留痕可查", "红线品类任何渠道零报价", "员工权限分级隔离"].map((c, i) => (
              <span key={c} style={{ fontSize: dark ? 13 : 12.5, padding: dark ? "7px 14px" : "3px 9px", borderRadius: dark ? 999 : 6,
                background: dark ? T.chipBg : "#f3f2f6", border: dark ? T.chipBd : "none", color: T.ink2,
                animation: `qkUp .4s ${(0.2 + i * 0.05).toFixed(2)}s ease both` }}>🛡 {t(c)}</span>
            ))}
          </div>
        </Section>
      </>);
      }
      default: {
        const fontNow = (() => { try { return localStorage.getItem("qk_font") || "default"; } catch { return "default"; } })();
        const setFont = (k0: string) => { try { localStorage.setItem("qk_font", k0); } catch { /* ignore */ } try { applyZoom(); } catch { /* ignore */ } ping("字体大小已调整"); };
        const langNow = getLang();
        const clearLocalChats = async () => {
          if (!(await uiConfirm("只清本机对话缓存（台账与知识库不受影响），确定？"))) return;
          try { Object.keys(localStorage).filter((k0) => k0.startsWith("qk_convs")).forEach((k0) => localStorage.removeItem(k0)); ping("本地对话已清除"); } catch { ping("清除失败"); }
        };
        const sendFb = async () => {
          if (fbBusy.current) return;
          const txt = fbIn.trim(); if (!txt) { ping("先写点内容"); return; }
          if (__PUBLIC_DEMO__) { demoUnavailable(); return; }   // 公开演示版：反馈发不到服务方，不说「已提交」
          if (demo) { ping("反馈已提交（演示）"); setFbIn(""); return; }
          // （A）：私有化客户机也真的发到服务方；发不出去存本机、后台自动重发——按结果如实说
          fbBusy.current = true;
          try {
            const k = await sendFeedback(txt);
            if (k !== "fail" && k !== "limited") setFbIn("");
            ping(FEEDBACK_MSG[k]);
          } finally { fbBusy.current = false; }
        };
        return (<>
        {(() => {
          const prefSec = (
        <Section title={t("偏好设置")} extra={null}>
          <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 14, rowGap: 4, padding: "11px 6px", fontSize: 14, animation: "qkUp .4s .3s ease both" }}>
            <span style={{ width: 120, fontWeight: 600, flex: "0 0 auto" }}>{t("主题配色")}</span>
            <div style={{ display: "flex", gap: 12, flex: 1, alignItems: "center" }}>
              <span style={{ display: "flex", alignItems: "center", gap: 7,
                padding: "5px 12px 5px 6px", borderRadius: 999, border: `1.5px solid ${T.acc}`,
                background: T.chipBg, fontSize: 13, color: T.ink, whiteSpace: "nowrap" }}>
                <span style={{ width: 18, height: 18, borderRadius: "50%", flex: "0 0 auto", background: "linear-gradient(135deg,#8b5cf6,#6d28d9)" }} />{t("紫韵 · 白面板")}
              </span>
            </div>
            <span onClick={() => onReplay?.()} style={{ color: T.ink3, fontSize: 13, cursor: "pointer", whiteSpace: "nowrap", marginLeft: "auto" }}>{t("重看开场动画")} →</span>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 14, padding: "11px 6px", fontSize: 14, borderTop: T.rowLine, animation: "qkUp .4s .36s ease both" }}>
            <span style={{ width: 120, fontWeight: 600, flex: "0 0 auto" }}>{t("字体大小")}</span>
            <div style={{ display: "flex", gap: 8, flex: 1 }}>
              {!dark ? <SegSlide value={fontNow} label={t("字体大小")} options={([["small", "小"], ["default", "标准"], ["large", "大"]] as Array<[string, string]>).map(([k0, label]) => [k0, t(label)] as [string, string])} onChange={setFont} />
              : ([["small", "小"], ["default", "标准"], ["large", "大"]] as Array<[string, string]>).map(([k0, label]) => (
                <span key={k0} onClick={() => setFont(k0)} style={{ ...glassPill, fontSize: 13, padding: "5px 13px", borderRadius: dark ? 999 : 8,
                  cursor: "pointer", color: fontNow === k0 ? T.ink : T.ink3,
                  border: fontNow === k0 ? `1.5px solid ${T.acc}` : (glassPill.border as string) }}>{t(label)}</span>
              ))}
            </div>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 14, padding: "11px 6px", fontSize: 14, borderTop: T.rowLine, animation: "qkUp .4s .42s ease both" }}>
            <span style={{ width: 120, fontWeight: 600, flex: "0 0 auto" }}>{t("界面语言")}</span>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, flex: 1 }}>
              {/* 语言清单来自 i18n_langs.ts（名字用各自语言写·不翻译）；部分完成的语言缺译先显示英文 */}
              {LANGS.map(({ code: k0, native: label }) => (
                <span key={k0} onClick={() => { setLang(k0); ping(k0 === "zh" ? "已切换为简体中文" : k0 === "ms" ? "Bahasa Melayu dipilih" : k0 === "en" ? "Switched to English" : label); }} style={{ ...glassPill, fontSize: 13, padding: "5px 13px", borderRadius: dark ? 999 : 8, whiteSpace: "nowrap",
                  cursor: "pointer", color: langNow === k0 ? T.ink : T.ink3,
                  border: langNow === k0 ? `1.5px solid ${T.acc}` : (glassPill.border as string) }}>{label}</span>
              ))}
            </div>
          </div>
          {/* 企业本币：界面金额的符号与写法（老板可改 · 经理只读 · 员工不显示）——只换显示，不换算金额 */}
          {(demo || myRole === "boss" || myRole === "manager") && <div data-qk-currency style={{ display: "flex", alignItems: "center", gap: 14, padding: "11px 6px", fontSize: 14, borderTop: T.rowLine, animation: "qkUp .4s .45s ease both" }}>
            <span style={{ width: 120, fontWeight: 600, flex: "0 0 auto" }}>{t("本币")}</span>
            <div style={{ flex: 1, minWidth: 0 }}><CurrencySetting demo={demo} muted={T.ink3} selStyle={{ background: T.chipBg, border: T.chipBd, color: T.ink }} /></div>
          </div>}
          <div style={{ display: "flex", alignItems: "center", gap: 10, padding: "13px 6px 4px", borderTop: T.rowLine,
            animation: "qkUp .4s .48s ease both" }}>
            <span style={{ width: 120, fontWeight: 600, fontSize: 14, flex: "0 0 auto", alignSelf: "flex-start", paddingTop: 6 }}>{t("快捷打开")}</span>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, flex: 1, minWidth: 0 }}>
            {/* 行首已写「快捷打开」，按钮只放平台名（减法·卡片窄时两行排完）；海外四个悬停说明是否已接通 */}
            <Btn2 primary onClick={() => openIM(isLark ? "lark://" : "feishu://", "正在打开飞书… 进「AI 团队」群即可 @ 派活")}>{isLark ? "Lark" : t("飞书")}</Btn2>
            <Btn2 primary={dark} onClick={() => openIM("weixin://", "正在打开微信… 找到 ClawBot 会话即可指挥团队")}>{t("微信")}</Btn2>
            <Btn2 onClick={() => openIM("wxwork://", "正在打开企业微信… 工作台里点开应用即可聊")}>{t("企业微信")}</Btn2>
            {OVERSEAS.map(([k, name]) => (
              <span key={k} title={imInfo?.conns?.[k] ? `${t("已接通")}${imInfo.conns[k].label ? ` · ${imInfo.conns[k].label}` : ""}` : t("未接通 · 打开网页版")} style={{ display: "inline-flex" }}>
                <Btn2 onClick={() => openOverseas(k, imInfo?.conns?.[k], ping)}>{name}</Btn2>
              </span>
            ))}
            </div>
          </div>
        </Section>
          );
          const acctSec = (
        <Section grow title={t("账号与系统")} extra={null}>
          {([["绑定飞书", "复制绑定码 → 在飞书发给任意 AI 同事即绑定", "复制绑定码", openClaim],
            ["账号与安全", "修改登录密码（8 位起 · 四选三）", "去修改", () => { if (__PUBLIC_DEMO__) { demoUnavailable(); return; } setModal("pw"); setModalMsg(""); }],
            ["接入飞书", "配置助手带你把 AI 同事们接进飞书", "配置助手", () => setModal("feishu")],
            ["清除本地对话", "只清本机缓存 · 台账与知识库不受影响", "清除", clearLocalChats],
            ["服务器地址", demo ? "未连接（演示模式）" : (getApiBase() || "未配置"), "复制地址", () => { if (__PUBLIC_DEMO__) { demoUnavailable(); return; } void copyText(getApiBase() || "").then((ok) => ping(ok ? "服务器地址已复制" : "复制失败")); }]] as Array<[string, string, string, () => void]>).map((r, i) => (
            <Row2 key={r[0]} i={i}>
              <span style={{ width: 120, fontWeight: 600, flex: "0 0 auto" }}>{t(r[0])}</span>
              <span style={{ flex: 1, color: T.ink2, fontSize: 13.5, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{/[\u4e00-\u9fff]/.test(r[1]) ? t(r[1]) : r[1]}</span>
              <Btn2 onClick={(e: any) => { e?.stopPropagation?.(); r[3](); }}>{t(r[2])}</Btn2>
            </Row2>
          ))}
          {!community && !(window as any).qkDesktop && <Row2 i={5}>
            {/* 已在桌面端=不用再下载桌面版；网页端保留此行 */}
            <span style={{ width: 120, fontWeight: 600, flex: "0 0 auto" }}>{t("多端使用")}</span>
            <span style={{ flex: 1, color: T.ink2, fontSize: 13.5 }}>{t("桌面版 Win/Mac · 手机用微信/企业微信直接指挥 · 快捷键 Ctrl+Shift+Y 唤起")}</span>
            <Btn2 onClick={async () => {
              if (__PUBLIC_DEMO__) { demoUnavailable(); return; }   // 公开演示版：不下安装包、也不通知服务台
              const kind = await desktopInstallKind();
              if (await downloadDesktopDirect(kind)) { ping(t("开始下载桌面版安装包…")); return; }
              act(async () => api.renewRequest(12, kind), "已通知服务台把最新桌面安装包发给您");
            }}>{t("下载桌面版")}</Btn2>
          </Row2>}
          <Row2 i={6}>
            <span style={{ width: 120, fontWeight: 600, flex: "0 0 auto" }}>{t("版本与更新")}</span>
            <span style={{ flex: 1, color: T.ink2, fontSize: 13.5 }}>{t("Lucia")} 2.0 · v{__APP_VERSION__}</span>
            <Btn2 onClick={checkUpdate}>{t("检查更新")}</Btn2>
          </Row2>
          <Row2 i={7}>
            <span style={{ width: 120, fontWeight: 600, flex: "0 0 auto" }}>{t("开源许可")}</span>
            <span style={{ flex: 1, color: T.ink2, fontSize: 13.5 }}>{t("组件声明 · 源码获取 · 商标声明")}</span>
            <Btn2 onClick={() => openOssLicenses()}>{t("查看")}</Btn2>
          </Row2>
          {__PUBLIC_DEMO__ ? null : <Row2 i={7}>
            <span style={{ width: 120, fontWeight: 600, flex: "0 0 auto", color: "#e0685a" }}>{t("退出登录")}</span>
            <span style={{ flex: 1, color: T.ink3, fontSize: 13.5 }}>{t("退出当前账号 · 记住的密码仍保留在本机")}</span>
            <Btn2 onClick={() => onLogout?.()}>{t("退出")}</Btn2>
          </Row2>}
          {!community && <><div style={{ display: "flex", gap: 10, alignItems: "center", padding: "12px 6px 4px", borderTop: T.rowLine, marginTop: 4 }}>
            <span style={{ width: 120, fontWeight: 600, fontSize: 14, flex: "0 0 auto" }}>{t("意见反馈")}</span>
            <input value={fbIn} onChange={(e) => setFbIn(e.target.value)} aria-label={t("意见反馈")}
              onKeyDown={(e) => { if (e.key === "Enter" && !(e.nativeEvent as any).isComposing && (e.nativeEvent as any).keyCode !== 229) sendFb(); }}
              placeholder={t("描述你遇到的问题或建议…")} maxLength={FEEDBACK_MAX}
              style={{ flex: 1, padding: dark ? "9px 14px" : "8px 12px", borderRadius: dark ? 999 : 9, boxSizing: "border-box",
                background: T.chipBg, border: T.chipBd, color: T.ink, fontSize: 13.5, outline: "none" }} />
            <Btn2 primary onClick={sendFb}>{t("提交")}</Btn2>
          </div>
          <div style={{ fontSize: 12.5, color: T.ink2, lineHeight: 1.6, padding: "4px 6px 0" }}>{t(FEEDBACK_PRIVACY)}</div>
          <div style={{ fontSize: 12.5, color: T.ink3, lineHeight: 1.6, padding: "2px 6px 0" }}>{t(FEEDBACK_TICKET_HINT)}</div>
          <div style={{ fontSize: 12.5, color: T.ink3, lineHeight: 1.6, padding: "2px 6px 2px" }}>{t(FEEDBACK_NOTE)}</div></>}
        </Section>
          );
          const memCore = (
        <Section title={t("自动记忆")} extra={dark ? <span style={{ fontSize: 12.5, color: T.ink3 }}>{t("对话中自动记下的偏好/规定/事实 · 开关在「员工与权限」页")}</span>
          // 浅色：「开关在员工与权限页」=导航→文字链接直达（导航不绕路）
          : <span className="qk-link" onClick={() => setPage("员工与权限")} style={{ fontSize: 12.5, color: T.acc, cursor: "pointer" }}>{t("对话中自动记下的偏好/规定/事实 · 开关在「员工与权限」页")} →</span>}>
          {demo && <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 6px" }}>{t("演示模式 · 登录并开启「自动记忆」后，这里能查看、编辑、删除 AI 记住的条目")}</div>}
          {/* 读不到如实说（旧后端 / 暂时读不到 + 重试），读到且真的没有才写「暂无条目」 */}
          {!demo && amemS.st === "loading" && <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 6px" }}>{t("正在读取…")}</div>}
          {!demo && amemS.st === "old" && <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 6px" }}>{t("当前服务器版本暂不支持此功能，升级后即可使用")}</div>}
          {!demo && amemS.st === "err" && <LoadFail msg={amemS.err} color={T.ink3} style={{ padding: "10px 6px" }} onRetry={() => void amemS.reload()} />}
          {!demo && amemS.st === "ok" && !amemS.items.length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 6px" }}>{t("暂无条目 · 开启「自动记忆」后，对话里值得长期记住的信息会自动攒在这里")}</div>}
          {/* 规矩会带给每位同事的每次回答——把代价告诉老板（只说积分） */}
          {!demo && amemS.st === "ok" && myRole === "boss" && amemS.items.some((m: any) => m.kind === "rule") && <div style={{ fontSize: 12.5, color: T.ink3, lineHeight: 1.6, padding: "2px 6px 8px" }}>{t("公司规矩会带给每位 AI 同事的每一次回答：条数越多，每次回答越慢、消耗的积分也越多。建议把意思相近的合并成一条。")}</div>}
          {!demo && amemS.st === "ok" && amemS.items.map((m: any, i: number) => (
            <Row2 key={m.id} i={i}>
              <Badge c="n">{t(m.kind === "rule" ? "公司规矩" : m.kind === "preference" ? "偏好" : m.kind === "project" ? "项目" : "事实")}</Badge>
              {m.scope === "personal" && <Badge c="n">{t("只对本人")}</Badge>}{/* 记忆分人：个人条目只注入给本人、只有本人看得到 */}
              {/* 和公司规矩冲突的那条已不再带给 AI（以规矩为准）；改掉或删掉后会重新比 */}
              {m.rule_conflict && <span title={m.rule_conflict.rule ? `${t("冲突的规矩")}${colon()}${td(m.rule_conflict.rule)}` : undefined} style={{ flex: "0 0 auto" }}><Badge c="w">{t("与公司规矩冲突 · 已不再带上")}</Badge></span>}
              <span style={{ flex: 1, minWidth: 0, color: T.body, fontSize: 13.5, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{m.content}</span>
              {m.stale && <Badge c="w">{t("太久没提起 · 需要时才带上")}</Badge>}
              {/* 公司规矩都生效（到上限后端直接不让再加）；万一库里已经超出上限，放不下的那几条照实标出来，不悄悄截断 */}
              {m.over_cap && <span title={t("公司规矩的条数或总字数超出了上限，排在后面的这一条暂时不会带给 AI 同事。合并或删掉前面的规矩后就会生效。")} style={{ flex: "0 0 auto" }}><Badge c="w">{t("超出容量 · 暂不生效")}</Badge></span>}
              <span style={{ color: T.ink3, fontSize: 12, flex: "0 0 auto" }}>{m.last_seen || m.created || ""}</span>
              {/* 公司规矩只有老板能改 / 删（后端同样只认老板）——别的角色这一行只看不动 */}
              {m.kind === "rule" && myRole !== "boss" ? <span style={{ color: T.ink3, fontSize: 12, flex: "0 0 auto" }}>{t("只有老板能改")}</span> : <>
              {m.stale && <Btn2 onClick={() => void amemS.touch(m.id)}>{t("仍有效")}</Btn2>}
              <Btn2 onClick={() => setInputModal({ tip: t("改成什么？"), initial: m.content, onOk: async (v: string) => { const c = (v || "").trim(); if (!c) return; void amemS.edit(m.id, c); } })}>{t("编辑")}</Btn2>
              <Btn2 onClick={async () => { if (await uiConfirm(t("删除这条记忆？"))) void amemS.remove(m.id); }}>{t("删除")}</Btn2>
              </>}
            </Row2>
          ))}
        </Section>
          );
          // 记忆把关（老板专属）：待你处理的业务做法 + 与公司规矩冲突的记忆——紧跟在「自动记忆」下面（并进 memSec：两栏 / 深色两种
          //排法里都跟着「自动记忆」走，排法那一行不用动）
          const reviewSec = myRole === "boss" ? <MemoryReviewSection ui={{ Section, Row2, Btn2, Badge, T, dark }} demo={demo} ping={ping} /> : null;
          const memSec = reviewSec ? <>{memCore}{reviewSec}</> : memCore;
          // 已接入的 MCP（只读数据源·老板专属）：看 / 停用 / 填云存储连接；新增只能服务方随版本登记
          const mcpSec = myRole === "boss" ? <McpSection ui={{ Section, Row2, Btn2, Badge, GToggle, T, dark }} demo={demo} ping={ping} /> : null;
          // 同事性格（底色一句 + 养成的习惯·老板专属·界面上没有开关）
          const habitSec = myRole === "boss" ? <ColleagueHabitsSection ui={{ Section, Row2, Btn2, Badge, T, dark }} demo={demo} ping={ping} /> : null;
          // AI 买家前台（老板专属·内容宽·整宽排在同事性格下面）
          const sfSec = myRole === "boss" ? <AgentStorefrontSection ui={{ Section, Row2, Btn2, Badge, GToggle, T, dark }} demo={demo} ping={ping} /> : null;
          // 开放接口（钥匙列表 / 新建 / 作废 / 轮换 / 用量 / 文档·老板专属）：整宽排在 AI 买家前台下面
          const oapiSec = myRole === "boss" ? <OpenApiSection ui={{ Section, Row2, Btn2, Badge, T, dark }} demo={demo} ping={ping} /> : null;
          // 浅色：左=账号与系统+自动记忆（行多），右=偏好设置+已接入的 MCP；同事性格（七段·内容宽）整宽排在两栏下面；深色原样顺序（MCP、同事性格排最后）
          return dark ? <>{prefSec}{acctSec}{memSec}{mcpSec}{habitSec}{sfSec}{oapiSec}</>
            : <>{twoCol(<>{acctSec}{memSec}</>, <>{prefSec}{mcpSec}</>)}{habitSec && <div style={{ marginTop: 18 }}>{habitSec}</div>}{sfSec && <div style={{ marginTop: 18 }}>{sfSec}</div>}{oapiSec && <div style={{ marginTop: 18 }}>{oapiSec}</div>}</>;
        })()}
      </>);
      }
    }
  };
  // 3.0 换页过渡：切菜单时旧页先淡出(.22s·冻结旧元素同 key 不重挂)→ 新页（数据未到=骨架）→ 内容按 qkUp 错峰入场
  const [shownPage, pageLeaving] = usePageLeave(pageKey);
  const frozenBodyRef = useRef<any>(null);
  // 首屏骨架：只在该页主数据「首次」未到时显示（loading && !live）——之后 reload 不再闪骨架；demo 永不显示
  const skelKind: "" | "ov" | "list" = demo ? "" : ({
    "经营概览": swL && !swOk ? "ov" : "", "台账中心": ledgL && !ledgOk && page !== "价格管理" ? "list" : "",
    "项目交付": flowsL && !flowsOk ? "list" : "", "市场调研": mkL && !mkOk ? "list" : "",
    "行为监控": monL && !monOk ? "list" : "", "员工与权限": empL && !empOk ? "list" : "",
    "我的积分": subL && !subOk ? "list" : "", "系统上线": glL && !glOk ? "list" : "",
  } as Record<string, "" | "ov" | "list">)[shownPage] || "";
  const pageBody = () => {
    if (pageLeaving) return frozenBodyRef.current;
    const el = shownPage === "对话中枢" ? content()
      : <div style={{ display: "flex", flexDirection: "column", gap: dark ? 16 : 18, paddingRight: 3, ...(dark ? {} : { paddingBottom: 40 }) }}>
          {skelKind === "ov" ? <SkelOverview card={T.card} tint={T.tint} /> : skelKind === "list" ? <SkelList card={T.card} /> : content()}
        </div>;
    frozenBodyRef.current = el;
    return el;
  };
  return (
    <div className={dark ? undefined : "qk-calm"} style={{ position: "absolute", inset: 0, display: "flex", padding: dark ? 18 : 0, gap: dark ? 16 : 0, color: T.ink, boxSizing: "border-box",
      ...(dark ? {} : { background: "var(--por-bg)", fontVariantNumeric: "tabular-nums" }),
      /* 全宽自适应：桌面无边框窗口顶部有 TitleBar（Win 自绘 − □ × 34px / mac 交通灯拖拽区 30px）
         2.0 壳原来从 top:0 铺满 → 顶栏搜索/头像被窗口按钮压住（适配问题）。 */
      paddingTop: ((window as any).qkDesktop?.isDesktop ? ((window as any).qkDesktop?.platform === "darwin" ? 32 : 36) : (dark ? 18 : 0)) }}
      onClick={() => { setBell(false); setUser(false); setAgentMenu(false); setTrendsOpen(false); }}>
      {/* 减法标准：背景漂移光斑+颗粒（FxAmbient）不再挂载——底色只有一种 */}
      <FxProgress />
      {/* 侧栏：菜单(内滚) + 底部(邀请/帮助/套餐卡)钉死常显——矮窗口不再裁掉「充值积分」 */}
      <div style={dark ? { ...T.card, width: 218, flex: "0 0 auto", borderRadius: 24, padding: "22px 16px 16px",
        animation: "qkLeft .55s cubic-bezier(.22,.8,.32,1) both", display: "flex", flexDirection: "column", minHeight: 0 }
        // 瓷面：侧栏直接落在雾灰底上（不另起一块白、不要分隔线）——内容卡片浮在同一片底色上
        : { width: 220, flex: "0 0 auto", background: mobileNav ? "#f3f3f6" : "transparent", padding: "20px 12px 14px",
            boxSizing: "border-box", display: "flex", flexDirection: "column", minHeight: 0,
            ...(mobileNav ? { position: "fixed", top: 0, bottom: 0, left: 0, zIndex: 70, width: 264, paddingTop: 24,
              transform: navOpen ? "none" : "translateX(-104%)", transition: "transform .24s cubic-bezier(.2,.8,.2,1)",
              boxShadow: navOpen ? "0 16px 48px rgba(20,16,40,.18)" : "none" } : {}) }}
        onClick={mobileNav ? (e) => e.stopPropagation() : undefined}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, margin: dark ? "2px 6px 18px" : "-5px 4px 13px 10px", animation: "qkUp .5s .12s ease both", flex: "0 0 auto" }}>
          <span style={{ fontWeight: 700, letterSpacing: 4, fontSize: dark ? 16 : 15 }}>{"Lucia"}</span>
        </div>
        <div ref={navBoxRef} style={{ flex: 1, minHeight: 0, overflowY: "auto", margin: "0 -6px", padding: "0 6px" }}>
        <SideGlide host={navBoxRef} info={navInfo} enabled={!dark && !mobileNav} label={(x) => t(navLabel(x))} />
        {HOME_MENU.map(gp => (
          <div key={gp.group} style={{ marginBottom: 12 }}>
            <div style={{ fontSize: dark ? 11.5 : 11, letterSpacing: dark ? 2 : 1, color: T.ink3, margin: dark ? "0 6px 6px" : "0 10px 4px", animation: `qkUp .45s ${(0.14 + mi * 0.035).toFixed(2)}s ease both` }}>{t(gp.group)}</div>
            {gp.items.filter(it => (!MENU_ROLES[it] || MENU_ROLES[it].includes(myRole)) && (dark || it !== "价格管理") && orgNavOk(it) && capNavOk(it)
              && !(community && it === "我的积分")
              && !(it === "帮助与工单" && supportHidden(myRole, flagsData?.flags, supportSeenOff, demo ? undefined : me?.support))).map(it => {   // 价格管理/经营周报=老板经理·团队管理/成本/系统状态=老板（MENU_ROLES）；浅色下价格管理并进「台账与价格」
              mi += 1;
              const active = it === pageKey;
              return (
                <div key={it} data-nav={it} onClick={() => { setPage(it); setNavOpen(false); closePops(); }} className={dark ? undefined : `qk-nav${active ? " on" : ""}`}
                  style={dark ? { display: "flex", alignItems: "center", gap: 10, padding: "8px 10px",
                  borderRadius: 12, cursor: "pointer", fontSize: 14.5,
                  color: active ? T.ink : T.ink2, background: active ? T.activeBg : "transparent",
                  border: active ? T.activeBd : "1px solid transparent",
                  animation: `qkUp .45s ${(0.14 + mi * 0.04).toFixed(2)}s ease both` }
                  // 减法：当前项=浅紫底+紫字；其余灰字，hover 浅灰底（calm.css）
                  : { display: "flex", alignItems: "center", gap: 10, padding: "7px 10px", borderRadius: 8, cursor: "pointer",
                      fontSize: 13.5, fontWeight: active ? 600 : 400, color: active ? T.acc : T.ink2,
                      background: active ? T.accSoft : undefined }}>
                  {dark ? <span style={{ width: 6, height: 6, borderRadius: "50%", background: active ? T.acc : "#4a4238" }} /> : <NavIcon k={it} />}
                  {t(navLabel(it))}
                  {(it === "经营概览" || it === "行为监控") && myRole === "boss" && !demo && <ApprovalDot active={active} />}
                </div>
              );
            })}
          </div>
        ))}
        </div>
        <div style={{ marginTop: "auto", flex: "0 0 auto", animation: "qkUp .5s .7s ease both" }}>
          <div style={{ height: 1, background: dark ? "#2a251d" : "#ebe9f1", margin: dark ? "10px 4px 12px" : "8px 4px 8px" }} />
          {([["＋", "邀请员工", () => setPage("员工与权限")], ["❔", "帮助与文档", () => { setPage("系统上线"); setGuideOpen(true); }],
             ["⇩", "一键导出全部数据", async () => {
               if (demo) { ping(t("演示模式 · 登录后可导出")); return; }
               if (actBusyRef.current) return;   // 防连点(导出是重操作·双击=服务器打两个大包)
               actBusyRef.current = true;
               ping(t("正在打包，数据多时需要一会儿…"));
               try { await api.exportAllData(); ping(t("已导出 · 您的沉淀资产永远归您所有")); }
               catch (e: any) { if (!e?.cancelled) ping(e?.status === 403 ? t("只有老板可以导出全部数据") : t("导出没成功，请稍后再试（若刚升级请等系统就绪）")); }
               finally { actBusyRef.current = false; }
             }]] as Array<[string, string, () => void]>).filter(it => it[1] !== "邀请员工" || demo || myRole === "boss").map(it => (   // K-02：邀请员工=老板页入口，员工不显示
            <div key={it[1]} onClick={it[2]} className={dark ? undefined : "qk-misc"} style={{ display: "flex", alignItems: "center", gap: 10, padding: dark ? "8px 10px" : "5px 10px",
              borderRadius: dark ? 12 : 8, cursor: "pointer", fontSize: dark ? 14 : 12.5, color: dark ? T.ink2 : T.ink3 }}>
              <span style={{ fontSize: 13, ...(dark ? {} : { width: 12, textAlign: "center", fontSize: 12.5 }) }}>{dark ? it[0] : ({ "＋": "+", "❔": "?", "⇩": "↓" } as Record<string, string>)[it[0]] || it[0]}</span>{t(it[1])}
            </div>
          ))}
          {community ? null : !dark ? <WalletCard pointsTxt={pointsTxt} fuel={fuel} demo={demo} canRedeem={demo || myRole === "boss"} ping={(m) => ping(m)} onRedeemed={() => { reloadSub(); if (myRole === "boss") reloadCost(); }} /> :
          <div style={{ ...T.tint, borderRadius: dark ? 16 : 12, padding: "12px 14px", marginTop: 10, boxShadow: dark ? T.tint.boxShadow : "none" }}>
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 13, flexWrap: "wrap", columnGap: 8 }}>
              <span style={{ fontWeight: 600, whiteSpace: "nowrap" }}>{t("AI 积分")}</span><span style={{ color: T.ink3 }}>{t("按用量扣")}</span>
            </div>
            <div style={{ fontSize: 12, color: T.ink3, margin: "7px 0 5px" }}>{t("积分")} {pointsTxt}{demo ? ` · ${t("剩")} 61%` : ""}</div>
            {demo && <div style={{ height: dark ? 5 : 4, borderRadius: 3, background: dark ? "#2e2820" : "#f2f0f6", overflow: "hidden" }}>
              <div style={{ width: "61%", height: "100%", borderRadius: 3, background: T.grad }} />
            </div>}
            {(demo || myRole === "boss") && <button onClick={() => setPage("我的积分")} className={dark ? undefined : "qk-obtn"} style={dark ? { width: "100%", marginTop: 10, padding: "7px 0", borderRadius: 10,
              background: "linear-gradient(135deg, rgba(139,92,246,.30), rgba(255,255,255,.60) 55%, rgba(109,40,217,.22))",
              border: "1px solid rgba(139,92,246,.45)", color: T.acc, fontSize: 13, fontWeight: 600, cursor: "pointer",
              boxShadow: "inset 0 1.5px 1px rgba(255,255,255,.9), 0 6px 18px rgba(76,50,160,.18)",
              backdropFilter: "blur(20px) saturate(1.35)", WebkitBackdropFilter: "blur(20px) saturate(1.35)" }
              : { width: "100%", marginTop: 10, height: 32, padding: "0", borderRadius: 8, background: "#fff", border: "1px solid #ebe9f1",
                  color: T.acc, fontSize: 12.5, fontWeight: 600, cursor: "pointer", fontFamily: "inherit" }}>{t("充值积分")}</button>}
          </div>}
        </div>
      </div>
      {mobileNav && navOpen && <div onClick={() => setNavOpen(false)} style={{ position: "fixed", inset: 0, zIndex: 69, background: "rgba(20,16,40,.28)", animation: "fxFadeIn .2s ease both" }} />}
      <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", gap: 16, ...(dark ? {} : { padding: mobileNav ? "10px 14px 0" : "18px 28px 0" }) }}>
        {mobileNav && (
          <div style={{ display: "flex", alignItems: "center", gap: 10, minHeight: 34 }}>
            <button type="button" className="qs-gl-btn ico" aria-label={t("菜单")} onClick={(e) => { e.stopPropagation(); setNavOpen(true); }}>
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"><path d="M4 7h16M4 12h16M4 17h16" /></svg></button>
            <span style={{ fontWeight: 700, letterSpacing: 4, fontSize: 15 }}>{"Lucia"}</span>
          </div>
        )}
        {/* 顶栏：铃铛=线性图标按钮(与面板同格式)；头像=渐变圆+注册名+下拉箭头 */}
        <div style={dark ? { ...T.card, borderRadius: 20, padding: "11px 20px", display: "flex", alignItems: "center", gap: 12,
          animation: "qkDown .55s .1s cubic-bezier(.22,.8,.32,1) both", position: "relative", zIndex: 5 }
          // 减法：顶栏不是卡片——页面标题 + 右侧搜索/图标按钮/头像，直接坐在底色上
          : { display: "flex", alignItems: "center", gap: 12, position: "relative", zIndex: 5, minHeight: 40, ...(mobileNav ? { flexWrap: "wrap", rowGap: 8 } : {}) }}>
          {dark ? <span style={{ fontSize: 14, color: T.ink2 }}>{t(group)} / <span style={{ color: T.ink }}>{t(page)}</span></span>
            : <span style={{ display: "flex", alignItems: "baseline", gap: 8, minWidth: 0, whiteSpace: "nowrap", ...(mobileNav ? { flex: "1 1 100%" } : {}) }}>
                {!mobileNav && <span style={{ fontSize: 12.5, color: T.ink3 }}>{t(group)} /</span>}
                <span style={{ fontSize: 20, fontWeight: 650, color: T.ink }}>{t(navLabel(pageKey))}</span></span>}
          {launchPending && page !== "系统上线" && (
            <span onClick={() => setPage("系统上线")} style={{ fontSize: 12, color: dark ? "#fff" : "#c2410c", background: dark ? T.grad : "#fdf1ea", borderRadius: dark ? 999 : 6,
              padding: dark ? "3px 12px" : "3px 10px", cursor: "pointer", flex: "0 0 auto" }}>{t("未完成上线步骤 · 点此继续")}</span>
          )}
          {(__PUBLIC_DEMO__ ? false : demo) && <span style={{ fontSize: 11.5, color: dark ? T.acc : T.ink3, border: dark ? `1px solid ${T.acc}55` : "1px solid #ebe9f1", borderRadius: 999, padding: dark ? "2px 10px" : "1px 8px", flex: "0 0 auto" }}>{t(mobileNav ? "演示" : "演示数据 · 登录后为真")}</span>}{/* 公开演示版：顶部横幅已说明是演示数据（且没有登录这回事）→ 不再挂这枚徽标 */}
          <div style={{ flex: 1 }} />
          <div className={dark ? undefined : "qk-well"} onClick={() => askRun("搜什么？台账、客户、产品都可以", (v) => `帮我查：${v}`)} style={{ borderRadius: dark ? 999 : 9, padding: dark ? "7px 16px" : "8px 12px", fontSize: dark ? 13.5 : 13, color: T.ink3, background: T.chipBg, border: T.chipBd, cursor: "text",
            ...(dark ? {} : { width: 260, maxWidth: "28vw", boxSizing: "border-box", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }),
            ...(mobileNav ? { display: "none" } : {}) }}>{t("搜索台账、客户、产品…")}</div>
          <span onClick={() => location.reload()} title={t("刷新页面")} className={dark ? undefined : "qk-obtn"} role="button" style={{ width: 34, height: 34, borderRadius: 11, display: "flex", alignItems: "center",
            justifyContent: "center", background: T.chipBg, border: T.chipBd, cursor: "pointer", ...(dark ? {} : { borderRadius: 9, flex: "0 0 auto" }) }}>
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke={T.ink2} strokeWidth="1.7"><path d="M21 12a9 9 0 1 1-2.64-6.36" /><path d="M21 3v6h-6" /></svg>
          </span>
          {(demo || trendsData?.enabled) && <span title={t("海外热门")} onClick={e => { e.stopPropagation(); setTrendsOpen(v => !v); setBell(false); setUser(false); }} style={{ width: 34, height: 34, borderRadius: 11, display: "flex", alignItems: "center",
            justifyContent: "center", background: T.chipBg, border: T.chipBd, cursor: "pointer", ...(dark ? {} : { borderRadius: 9, flex: "0 0 auto" }) }}>
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke={T.ink2} strokeWidth="1.7"><circle cx="12" cy="12" r="9" /><path d="M3 12h18M12 3a15 15 0 0 1 0 18M12 3a15 15 0 0 0 0 18" /></svg>
          </span>}
          {/* 通知唯一入口（重做：右下角悬浮铃铛已去掉）。浅色：打开不再一键全读——未读留着，点一条/「全部已读」才清；深色原样 */}
          <span data-qk-bell title={t("通知")} aria-label={t("通知")} className={dark ? undefined : "qk-obtn"} role="button" onClick={e => { e.stopPropagation(); setBell(v => { if (dark && !v && !demo) { api.notifyCenterRead().catch(() => { /* ignore */ }); setNcOv((p0: any) => ({ ...(nc || {}), ...(p0 || {}), unread: 0 })); } return !v; }); setUser(false); setTrendsOpen(false); }} style={{ width: 34, height: 34, borderRadius: 11, display: "flex", alignItems: "center",
            justifyContent: "center", background: dark ? T.chipBg : (bell ? T.activeBg : T.chipBg), border: T.chipBd, cursor: "pointer", position: "relative", ...(dark ? {} : { borderRadius: 9, flex: "0 0 auto" }) }}>
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke={dark ? T.ink2 : (bell ? T.acc : T.ink2)} strokeWidth="1.7"><path d="M18 8a6 6 0 1 0-12 0c0 7-3 9-3 9h18s-3-2-3-9" /><path d="M13.7 21a2 2 0 0 1-3.4 0" /></svg>
            {dark ? ((demo || (nc2?.unread ?? 0) > 0) && <span style={{ position: "absolute", top: 7, right: 8, width: 6, height: 6, borderRadius: "50%", background: T.acc }} />)
              : ncUnread > 0 && <span data-qk-bell-badge style={{ position: "absolute", top: -5, right: -6, minWidth: 16, height: 16, padding: "0 4px", boxSizing: "border-box",
                borderRadius: 999, background: "#e5484d", color: "#fff", fontSize: 10.5, fontWeight: 600, lineHeight: "16px", textAlign: "center",
                border: "2px solid #f6f5f9", fontVariantNumeric: "tabular-nums" }}>{ncUnread > 99 ? "99+" : ncUnread}</span>}
          </span>
          <span onClick={e => { e.stopPropagation(); setUser(v => !v); setBell(false); }} style={{ display: "flex", alignItems: "center", gap: 8, padding: "4px 10px 4px 4px",
            borderRadius: 999, background: dark ? T.chipBg : "transparent", border: dark ? T.chipBd : "1px solid transparent", cursor: "pointer", flex: "0 0 auto" }}>
            <UserAvatar size={dark ? 27 : 28} fallback={bossName} demo={demo} bg={T.grad} fontSize={dark ? 13 : 12} watch />
            <span style={{ fontSize: 13.5, color: T.ink, fontWeight: dark ? 400 : 600 }}><MyName fallback={bossName} demo={demo} /></span>
            <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke={T.ink3} strokeWidth="2.4"><path d="m6 9 6 6 6-6" /></svg>
          </span>
          {trendsOpen && (
            <div onClick={e => e.stopPropagation()} style={{ ...T.pop, position: "absolute", top: 54, right: "min(140px, 4vw)", width: "min(300px, calc(100vw - 24px))", borderRadius: 18, padding: "6px 8px", zIndex: 20, animation: "qkDown .3s ease both" }}>
              <div style={{ padding: "8px 8px 6px", fontSize: 14, fontWeight: 600 }}>{t("海外热门 · 每日 30 条")}</div>
              {(demo ? [{ title: "AI agents in enterprise" }, { title: "Supply chain resilience" }, { title: "SME pricing strategy" }, { title: "Cross-border e-commerce" }, { title: "Retail media networks" }]
                : (trendsData?.items || []).slice(0, 30)).map((n: any, i: number) => (
                <div key={i} onClick={() => { const u = n?.url || n?.link; if (u) window.open(u, "_blank"); else if (n?.title || n?.name) window.open(`https://x.com/search?q=${encodeURIComponent(String(n?.title || n?.name))}`, "_blank"); }} style={{ padding: "9px 8px", borderTop: T.rowLine, fontSize: 13.5, cursor: "pointer", color: T.body, display: "flex", gap: 8 }}>
                  <span style={{ color: T.ink3 }}>{i + 1}</span><span style={{ flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{n?.title || n?.name || ""}</span>
                </div>
              ))}
            </div>
          )}
          {bell && !dark && (
            <NotifyPanel items={ncView} demo={demo} narrow={vw < 560}
              decideState={(n) => {
                if (myRole !== "boss" || !n.ticket) return null;
                const d0 = decidedAppr[n.ticket]; if (d0 === "approve" || d0 === "reject") return d0;
                if (demo) return "pending";
                if (!appr) return null;   // 列表还没拉到——不显示按钮，也不写「已处理」
                const it0 = apprOf(n.ticket);
                if (!it0) return null;    // 列表里没有（太旧）：不猜
                const st = String(it0.status || "");
                return st === "PENDING" ? "pending" : st === "REJECTED" ? "reject" : (st === "APPROVED" || st === "CONSUMED") ? "approve" : null;
              }}
              resultText={(n, ds) => (ds === "reject" ? t("已驳回") : apprResult(n.ticket))}
              previewOnly={(n) => !!n.ticket && (pubTicket(n.ticket) || n.agent === "内容中心")}
              onPreview={(n) => { setNcRead(r => ({ ...r, [n.id]: true })); if (!demo && n.id) api.notifyCenterRead(n.id).catch(() => { /* 尽力而为 */ }); goPreview(n.ticket); }}
              onFiles={demo ? undefined : async (n) => {
                // 审批续办产出的文件（暂存 7 天）——直接下载，不用回对话把原话再发一遍（那会把整件事再办一遍）
                try {
                  const r: any = await api.approvalFiles(n.ticket);
                  const fs: any[] = (r?.files || []).filter((f: any) => f?.b64);
                  if (!fs.length) { ping(t("文件已过期（只保留 7 天）或没有下载权限")); return; }
                  // 原来拼 data: 链接——Chromium / Electron 的网址约 2MB 封顶，稍大的文件点了下不下来；改成 Blob + 临时网址（同文件导出
                  // CSV 的写法），下完即收回
                  fs.forEach((f: any, i: number) => window.setTimeout(() => {
                    try {
                      const bin = atob(String(f.b64));
                      const bytes = new Uint8Array(bin.length);
                      for (let k = 0; k < bin.length; k++) bytes[k] = bin.charCodeAt(k);
                      const blob = new Blob([bytes], { type: String(f.mime || "application/octet-stream") });
                      const a = document.createElement("a"); a.href = URL.createObjectURL(blob);
                      a.download = String(f.name || "file");
                      document.body.appendChild(a); a.click(); a.remove();
                      setTimeout(() => URL.revokeObjectURL(a.href), 4000);
                    } catch { ping(t("文件下载失败，请稍后再试")); }
                  }, i * 400));
                } catch { ping(t("文件已过期（只保留 7 天）或没有下载权限")); }
              }}
              onDecide={async (n, action) => {
                // 批准先确认；驳回在 decideAppr 里弹带批注框的确认（可不填·取消=不驳）
                if (action === "approve" && !(await uiConfirm(`${t("批准")} ${t("审批单")} #${n.ticket}？`))) return;
                if (!(await decideAppr(n.ticket, action))) return;
                if (demo) setDecidedAppr(d => ({ ...d, [n.ticket]: action }));
                setNcRead(r => ({ ...r, [n.id]: true }));
                if (!demo && n.id) api.notifyCenterRead(n.id).catch(() => { /* 尽力而为 */ });
              }}
              canGo={(n) => { const pg = NOTIFY_PAGE[n.target]; return !!pg && (!MENU_ROLES[pg] || MENU_ROLES[pg].includes(myRole)); }}
              onGo={(n) => {
                const pg = NOTIFY_PAGE[n.target]; if (!pg) return;
                setBell(false); setPage(pg);
                if (n.target === "approvals" && n.ticket) {
                  // 经理看不到待批列表：别跳过去再说「已处理」——还待批的单如实说「等老板批复」
                  if (myRole === "boss") setApprFocus(n.ticket);
                  else if (n.actionable) ping(`${t("审批单")} #${n.ticket} ${t("等老板批复")}`);
                }
              }}
              onReadOne={(n) => {
                if (!n.unread) return;
                setNcRead(r => ({ ...r, [n.id]: true }));
                if (!demo && n.id) api.notifyCenterRead(n.id).catch(() => { /* 尽力而为·下次拉取回真 */ });
              }}
              onReadAll={() => {
                setNcAll(true);
                if (demo) { ping("已全部标记已读（演示）"); return; }
                api.notifyCenterRead().then(() => { ping(t("已全部标记已读")); }).catch(() => { setNcAll(false); ping(t("操作失败,请重试")); });
              }}
              onDelete={(n) => { setNcOv({ ...(nc2 || {}), items: ((nc2?.items) || []).filter((x: any) => Number(x.id) !== n.id) }); api.notifyCenterDelete(n.id).catch(() => { /* 尽力而为·下次拉取回真 */ }); }}
              onClear={async () => { if (await uiConfirm(t("清空全部通知？"))) { setNcOv({ ...(nc2 || {}), items: [], unread: 0 }); api.notifyCenterClear().catch(() => { /* ignore */ }); } }}
              onClose={() => setBell(false)}
              onSummarize={() => { setBell(false); askTeam0(t("把最近的通知和提醒汇总讲给我")); }}
            />
          )}
          {bell && dark && (
            <div onClick={e => e.stopPropagation()} style={{ ...T.pop, position: "absolute", top: 54, right: "min(96px, 3vw)", width: "min(300px, calc(100vw - 24px))", borderRadius: 18, padding: "6px 8px", zIndex: 20, animation: "qkDown .3s ease both" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "8px 8px 6px" }}>
                <span style={{ fontSize: 14, fontWeight: 600 }}>{t("通知")}</span>
                <span style={{ display: "flex", gap: 12 }}>
                  {!demo && !!(nc2?.items || []).length && <span onClick={async () => { if (await uiConfirm(t("清空全部通知？"))) { setNcOv({ ...(nc2 || {}), items: [], unread: 0 }); api.notifyCenterClear().catch(() => { /* ignore */ }); } }} style={{ fontSize: 12.5, color: T.ink3, cursor: "pointer" }}>{t("清空")}</span>}
                  <span onClick={() => { if (demo) { ping("已全部标记已读（演示）"); return; } api.notifyCenterRead().then(() => { reloadNc(); ping(t("已全部标记已读")); }).catch(() => ping(t("操作失败,请重试"))); }} style={{ fontSize: 12.5, color: T.ink3, cursor: "pointer" }}>{t("全部已读")}</span>
                </span>
              </div>
              {(() => {
                // 时间戳批：一周前的通知折进「更早的」，点开才看（后端 center_history 给 stale 标记）
                const all: any[] = demo ? [{ text: "示例报价待您过目", when: "刚刚" }, { text: "积分余额提醒 · 低于 2 万", when: "2 小时前" }, { text: "知识库自测 98 分 · 无缺口", when: "昨天" }] : (nc2?.items || []);
                const fresh = all.filter((x: any) => !x.stale).slice(0, 12);
                const older = all.filter((x: any) => !!x.stale).slice(0, 12);
                const row = (n: any, i: number, dim: boolean) => (
                  <div key={n.id ?? `${dim ? "o" : "f"}${i}`} style={{ padding: "10px 8px", borderTop: T.rowLine, fontSize: 13.5, display: "flex", alignItems: "flex-start", gap: 8, opacity: dim ? 0.62 : 1 }}>
                    <span style={{ color: T.body, flex: 1, minWidth: 0 }}>{n.text || ""}</span>
                    <span style={{ color: T.ink3, fontSize: 12, flex: "0 0 auto", marginTop: 1 }}>{n.when || fmtWhen(n.ts)}</span>
                    {!demo && <span onClick={(e: any) => { e.stopPropagation(); setNcOv({ ...(nc2 || {}), items: ((nc2?.items) || []).filter((x: any) => x.id !== n.id) }); api.notifyCenterDelete(Number(n.id) || 0).catch(() => { /* 尽力而为·下次拉取回真 */ }); }}
                      title={t("删除")} style={{ flex: "0 0 auto", color: T.ink3, cursor: "pointer", fontSize: 13, lineHeight: 1.2, padding: "1px 3px", borderRadius: 6 }}>✕</span>}
                  </div>
                );
                return (<>
                  {fresh.map((n: any, i: number) => row(n, i, false))}
                  {!!older.length && <div onClick={() => setNcOld(v => !v)} style={{ padding: "9px 8px", borderTop: T.rowLine, fontSize: 12.5, color: T.ink3, cursor: "pointer" }}>{ncOld ? t("收起更早的通知") : `${t("更早的通知")} · ${older.length}`}{ncOld ? " ▴" : " ▸"}</div>}
                  {ncOld && older.map((n: any, i: number) => row(n, i, true))}
                </>);
              })()}
              {!demo && !(nc2?.items || []).length && <div style={{ padding: "12px 8px", borderTop: T.rowLine, fontSize: 13, color: T.ink3 }}>{t("暂无通知 · AI 主动事件（出图完成/审批/提醒）会攒在这里")}</div>}
              <div onClick={() => askTeam0(t("把最近的通知和提醒汇总讲给我"))} style={{ padding: "10px 8px 6px", borderTop: T.rowLine, fontSize: 13, color: T.acc, cursor: "pointer", textAlign: "center" }}>{t("让团队汇总讲给我 →")}</div>
            </div>
          )}
          {user && (
            <div onClick={e => e.stopPropagation()} style={{ ...T.pop, position: "absolute", top: 54, right: 16, width: 200, borderRadius: 18, padding: 8, zIndex: 20, animation: "qkDown .3s ease both" }}>
              <div style={{ padding: "10px 10px 8px", borderBottom: T.rowLine, marginBottom: 4 }}>
                <div style={{ fontSize: 14, fontWeight: 600 }}>{bossName}</div>
                <div style={{ fontSize: 12, color: T.ink3, marginTop: 2 }}>{demo ? t("老板 · 全部权限") : `${t(RL[myRole] || myRole || "成员")}${myRole === "boss" ? ` · ${t("全部权限")}` : ""}`}</div>
              </div>
              {/* 公开演示版：个人资料 / 账号与安全 / 退出登录 都不提供（没有账号）→ 只留「设置」 */}
              {(__PUBLIC_DEMO__ ? [["设置", () => { setUser(false); setPage("设置"); }]]
                : [["个人资料", () => { setUser(false); openProfilePanel({ demo, name: bossName, role: myRole }); }], ["账号与安全", () => { setUser(false); setModal("pw"); setModalMsg(""); }], ["设置", () => { setUser(false); setPage("设置"); }], ["退出登录", onLogout]]).map(([label, fn]: any, i) => (
                <div key={i} onClick={fn} style={{ padding: "9px 10px", borderRadius: 9, fontSize: 13.5, cursor: "pointer", color: label === "退出登录" ? "#e0685a" : T.body }}>{t(label)}</div>
              ))}
            </div>
          )}
        </div>
        <div key={shownPage} className={pageLeaving ? "fx-leave" : undefined} style={{ flex: 1, minHeight: 0, ...(dark ? {} : { width: "100%", boxSizing: "border-box" }), ...(shownPage === "对话中枢"
          ? { display: "flex", flexDirection: "column", gap: 16 }
          : { overflowY: "auto" }) }}>
          {pageBody()}
        </div>
      </div>
      {panel && (() => { const pc = panelCache[panel.key]; return (
        <div onMouseLeave={() => { if (!panel.pinned) setPanel(null); }}
          onClick={(e) => e.stopPropagation()}
          style={{ ...(dark ? T.card : T.pop), position: "fixed", top: 92, left: 0, right: 0, margin: "0 auto", zIndex: 55,
            /* 居中用 left/right+margin 而非 translateX——qkDown 动画 fill both 的最终帧 transform:none会永久覆盖内联 transform → 浮
               层钉在 50% 处向右伸出屏、小窗口切掉 ✕（病根） */
            width: "min(760px, 92vw)", maxHeight: "70vh", display: "flex", flexDirection: "column",
            boxSizing: "border-box", borderRadius: 22, padding: "18px 22px", animation: "qkDown .28s ease both" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 10 }}>
            <span style={{ fontSize: 15.5, fontWeight: 700, flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{t(panel.title)}</span>
            {pc && !pc.done && <span style={{ fontSize: 12.5, color: T.ink3, display: "flex", alignItems: "center", gap: 6, flex: "0 0 auto" }}>
              <span style={{ width: 7, height: 7, borderRadius: "50%", background: T.acc, animation: "qkPulse 1s infinite" }} />{t("生成中…")}
            </span>}
            <span onClick={() => setPanel(null)} style={{ cursor: "pointer", color: T.ink3, fontSize: 17, padding: "0 2px", flex: "0 0 auto" }}>✕</span>
          </div>
          <div style={{ flex: 1, minHeight: 40, overflowY: "auto", fontSize: 14.5, color: T.body, lineHeight: 1.8 }}>
            {!pc && !panel.pinned
              ? <div onClick={() => openPanel(panel.key, panel.title, panel.cmd, true)}
                  style={{ cursor: "pointer", textAlign: "center", padding: "18px 10px", color: T.ink3, fontSize: 13.5 }}>
                  {t("点击生成（按积分计·悬停只预览不消耗）")}
                </div>
              : pc?.text ? <MdText text={tKnown(pc.text)} T={T} /> : <span style={{ color: T.ink3 }}>{t("马上就好…")}</span>}
            <MsgAtts atts={pc?.atts} T={T} />
          </div>
          {pc?.done && (
            <div style={{ display: "flex", alignItems: "center", gap: 12, marginTop: 12, paddingTop: 10, borderTop: T.rowLine }}>
              {pc.at ? <span style={{ fontSize: 12.5, color: T.ink3 }}>{t("生成于")} {new Date(pc.at).toLocaleString([], { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })}</span>
                : <span style={{ fontSize: 12.5, color: T.ink3 }}>{t("本次会话缓存")}</span>}
              <span style={{ flex: 1 }} />
              <Btn2 onClick={() => genPanel(panel.key, panel.cmd, true)}>{t("重新生成")}</Btn2>
              <Btn2 primary onClick={() => {
                // 续接同一会话（conv id 相同=服务端历史完整）——AI 在卡片里反问"点个头/给客户名"时老板终于有地方回话了（原来浮层无输入口
                // =死胡同·病根）
                setPendingConv({ id: `panel-${asciiKey(panel.key)}`, title: panel.title,
                  msgs: [{ role: "user", text: t(panel.cmd) }, { role: "ai", text: pc.text || "" }] });   // 显示用：英/马界面显示译文（服务端历史仍是原指令）
                setPanel(null); setPage("对话中枢");
              }}>{t("到对话中枢继续聊")}</Btn2>
            </div>
          )}
        </div>
      ); })()}
      {modal === "pw" || modal === "claim" ? (
        <div onClick={() => setModal("")} style={{ position: "fixed", inset: 0, zIndex: 60, display: "flex", alignItems: "center", justifyContent: "center",
          padding: 20, background: "rgba(28,22,44,.32)", ...(dark ? { backdropFilter: "blur(18px) saturate(1.3)", WebkitBackdropFilter: "blur(18px) saturate(1.3)" } : { background: "rgba(20,16,40,.28)" }) }}>
          <div onClick={(e) => e.stopPropagation()} style={{ ...T.pop, width: "min(380px,92vw)", boxSizing: "border-box", borderRadius: 22, padding: "22px 24px" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
              <span style={{ fontSize: 15.5, fontWeight: 700 }}>{modal === "pw" ? t("修改密码") : t("绑定飞书")}</span>
              <span onClick={() => setModal("")} style={{ cursor: "pointer", color: T.ink3, fontSize: 17 }}>✕</span>
            </div>
            {modal === "pw" ? (<>
              <input type="password" value={pwOld} onChange={(e) => setPwOld(e.target.value)} placeholder={t("原密码")}
                style={{ width: "100%", boxSizing: "border-box", marginBottom: 10, padding: "11px 14px", borderRadius: 12, border: T.chipBd, background: T.chipBg, color: T.ink, fontSize: 14.5, outline: "none" }} />
              <input type="password" value={pwNew} onChange={(e) => setPwNew(e.target.value)} placeholder={t("新密码（8 位起 · 大小写/数字/符号四选三）")}
                onKeyDown={(e) => { if (e.key === "Enter" && !(e.nativeEvent as any).isComposing) doChangePw(); }}
                style={{ width: "100%", boxSizing: "border-box", marginBottom: 14, padding: "11px 14px", borderRadius: 12, border: T.chipBd, background: T.chipBg, color: T.ink, fontSize: 14.5, outline: "none" }} />
              <div onClick={doChangePw} style={{ cursor: "pointer", textAlign: "center", fontSize: 14.5, fontWeight: 600, color: "#fff", background: T.grad, borderRadius: 12, padding: "11px" }}>{t("确认修改")}</div>
            </>) : (<>
              <div style={{ fontSize: 13.5, color: T.ink2, lineHeight: 1.7, marginBottom: 12 }}>
                {t("把下面的认领码发给任意一个飞书 AI 同事（私聊发「绑定 认领码」），即可把你的飞书身份和这个账号绑定，之后在飞书 @ 同事派活也认得你。")}
              </div>
              <div style={{ fontFamily: '"IBM Plex Mono", ui-monospace, Menlo, Consolas, monospace', fontSize: 20, letterSpacing: 2, color: T.acc, textAlign: "center", background: T.accSoft, border: `1px solid ${T.acc}44`, borderRadius: 12, padding: "14px" }}>{claim || t("获取中…（需登录+后端）")}</div>
              {claim && <div onClick={() => { void copyText(`绑定 ${claim}`).then((ok) => setModalMsg(ok ? `${t("已复制")}「${t("绑定")} ${claim}」` : `${t("请手动输入")}：${t("绑定")} ${claim}`)); }} style={{ cursor: "pointer", textAlign: "center", fontSize: 14, color: T.ink3, marginTop: 12 }}>{t("点此复制")}「{t("绑定")} {claim}」</div>}
            </>)}
            {modalMsg && <div style={{ fontSize: 13, color: T.acc, textAlign: "center", marginTop: 12 }}>{t(modalMsg)}</div>}
          </div>
        </div>
      ) : null}
      {modal === "feishu" && <FeishuSetup onClose={() => setModal("")} />}
      {mcOpen && <MemoryCompactModal demo={demo} run={demo ? demoCompact : () => api.memoryCompact()} onClose={() => setMcOpen(false)}
        onViewAll={() => { setPage("系统状态"); scrollToId("qk-mem-digests"); }} />}
      {ledgerAll && (
        <div onClick={() => setLedgerAll(null)} style={{ position: "fixed", inset: 0, zIndex: 61, display: "flex", alignItems: "center", justifyContent: "center",
          padding: 20, background: "rgba(28,22,44,.32)", ...(dark ? { backdropFilter: "blur(18px) saturate(1.3)", WebkitBackdropFilter: "blur(18px) saturate(1.3)" } : { background: "rgba(20,16,40,.28)" }) }}>
          <div onClick={(e) => e.stopPropagation()} style={{ ...T.pop, width: "min(620px,94vw)", maxHeight: "78vh", display: "flex", flexDirection: "column", boxSizing: "border-box", borderRadius: 22, padding: "22px 24px" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 10 }}>
              <span style={{ fontSize: 15.5, fontWeight: 700, flex: 1 }}>{t(ledgerAll.capped ? "积分流水 · 最近记录" : "积分全部流水")}{ledgerAll.loading ? "" : ` · ${tn(ledgerAll.rows.length, "条")}`}</span>
              {!ledgerAll.loading && !!ledgerAll.rows.length && <Btn2 onClick={() => {
                const head = [t("时间"), t("事项"), t("增减"), t("余额")].join(",") + "\n";
                const body = ledgerAll.rows.map((r: any) => [String(r.at || "").replace("T", " ").slice(0, 16),
                  `"${td(String(r.note || r.reason || "用量结算")).replace(/"/g, '""')}"`, r.delta, r.balance_after].join(",")).join("\n");
                const blob = new Blob(["\ufeff" + head + body], { type: "text/csv;charset=utf-8" });
                const a = document.createElement("a"); a.href = URL.createObjectURL(blob);
                a.download = `${t("积分流水")}_${new Date().toISOString().slice(0, 10)}.csv`; a.click();
                setTimeout(() => URL.revokeObjectURL(a.href), 4000);
              }}>{t("下载 CSV")}</Btn2>}
              <span onClick={() => setLedgerAll(null)} style={{ cursor: "pointer", color: T.ink3, fontSize: 17 }}>✕</span>
            </div>
            <div style={{ flex: 1, minHeight: 60, overflowY: "auto" }}>
              {ledgerAll.loading && <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 4px" }}>{t("读取中…")}</div>}
              {!ledgerAll.loading && !ledgerAll.rows.length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 4px" }}>{t("暂无流水 · 团队开工后这里按次记录")}</div>}
              {!dark && !ledgerAll.loading && !!ledgerAll.rows.length && (
                <RecList items={ledgerAll.rows} ts={(r) => r.at} facet={(r) => (Number(r.delta) > 0 ? "in" : "out")} order={[["in", "收入"], ["out", "支出"]]}
                  row={(r, i, first) => ptRow(r, i, first, true)} />
              )}
              {dark && ledgerAll.rows.map((r: any, i: number) => (
                <Row2 key={i} i={Math.min(i, 12)}>{/* 入场延迟封顶——千行列表逐行延迟=下屏全白 */}
                  <span style={{ width: 96, color: T.ink3, fontSize: 12.5, flex: "0 0 auto" }}>{String(r.at || "").replace("T", " ").slice(5, 16)}</span>
                  <span style={{ flex: 1, fontSize: 13.5, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{t(String(r.note || r.reason || "用量结算"))}</span>
                  <span style={{ flex: "0 0 auto", fontWeight: 600, color: Number(r.delta) > 0 ? T.badge.g[1] : T.ink2 }}>{Number(r.delta) > 0 ? "+" : ""}{Number(r.delta || 0).toLocaleString()}</span>
                  <span style={{ width: 86, textAlign: "right", color: T.ink3, fontSize: 12.5, flex: "0 0 auto" }}>{t("余")} {Number(r.balance_after || 0).toLocaleString()}</span>
                </Row2>
              ))}
            </div>
          </div>
        </div>
      )}
      {sheet && (
        <div onClick={() => setSheet(null)} style={{ position: "fixed", inset: 0, zIndex: 61, display: "flex", alignItems: "center", justifyContent: "center",
          padding: 20, background: "rgba(28,22,44,.32)", ...(dark ? { backdropFilter: "blur(18px) saturate(1.3)", WebkitBackdropFilter: "blur(18px) saturate(1.3)" } : { background: "rgba(20,16,40,.28)" }) }}>
          <div role="dialog" aria-modal="true" aria-label={t(sheet.title)} onClick={(e) => e.stopPropagation()}
            style={{ ...T.pop, animation: "qsZoom .22s cubic-bezier(.2,.8,.2,1) both", width: "min(680px,94vw)", maxHeight: "78vh", display: "flex", flexDirection: "column", boxSizing: "border-box", borderRadius: 22, padding: "22px 24px" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: sheet.note ? 2 : 10 }}>
              <span style={{ fontSize: 15.5, fontWeight: 700, flex: 1 }}>{t(sheet.title)}{sheet.loading ? "" : ` · ${tn(sheet.rows.length, "条")}`}</span>
              {!sheet.loading && !!sheet.rows.length && <Btn2 onClick={() => downloadSheet(sheet)}>{t("下载 CSV")}</Btn2>}
              <button type="button" aria-label={t("关闭")} onClick={() => setSheet(null)} style={{ border: "none", background: "none", cursor: "pointer", color: T.ink3, fontSize: 17, padding: 2 }}>✕</button>
            </div>
            {sheet.note && <div style={{ fontSize: 12.5, color: T.ink3, marginBottom: 10 }}>{sheet.note}</div>}
            {!dark && sheet.facet != null && !sheet.loading && (sheet.csv || []).length > 1 && (() => {
              const vals: string[] = [];
              (sheet.csv || []).forEach((r) => { const v = String(r[sheet.facet as number] ?? ""); if (v && !vals.includes(v)) vals.push(v); });
              if (vals.length < 2) return null;
              const n = (v: string) => (sheet.csv || []).filter((r) => String(r[sheet.facet as number]) === v).length;
              return <div style={{ marginBottom: 12 }}><SegSlide size="sm" value={sheetF} label={t("筛选")} onChange={setSheetF}
                options={[["", `${t("全部")} ${(sheet.csv || []).length}`] as [string, string], ...vals.map((v): [string, string] => [v, `${t(v)} ${n(v)}`])]} /></div>;
            })()}
            <div className={dark ? undefined : "qk-sheet qs"} style={{ flex: 1, minHeight: 60, overflowY: "auto" }}>
              {sheet.loading && <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 4px" }}>{t("读取中…")}</div>}
              {!sheet.loading && !sheet.rows.length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 4px" }}>{t("暂无数据")}</div>}
              {!!sheet.rows.length && (() => {
                const grid = sheet.cols.map((_, i) => [...(sheet.right || []), ...(sheet.fit || [])].includes(i) ? "auto" : "minmax(0,1fr)").join(" ");   // fit=按内容宽（日期/单号/人名），省下的宽度给客户名
                const cell = (i: number): CSSProperties => ({ textAlign: (sheet.right || []).includes(i) ? "right" : "left", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" });
                if (!dark) {
                  // 列表页统一做法：表头吸顶、整行悬停、状态/分级做成胶囊（颜色只表达状态）
                  const tone = (raw: string) => (/流失|取消|退款/.test(raw) ? "bad" : raw === "VIP" ? "acc" : /完成|收款|发货|送达|确认/.test(raw) ? "ok" : "off");
                  const keep = sheet.rows.map((_, ri) => !sheetF || sheet.facet == null || String((sheet.csv || [])[ri]?.[sheet.facet] ?? "") === sheetF);
                  let k = 0;
                  return (
                    <div className="qk-sheet-t" style={{ gridTemplateColumns: grid }}>
                      {sheet.cols.map((c, i) => <div key={`h${i}`} className="hd" style={cell(i)}>{t(c)}</div>)}
                      {sheet.rows.map((r, ri) => keep[ri] && (
                        <div key={`${sheetF}-${ri}`} className="tr" style={{ ["--i" as any]: Math.min(k++, 14) }}>
                          {r.map((v, ci) => (
                            <div key={ci} style={{ ...cell(ci), color: ci === 0 ? T.ink : T.ink2, fontWeight: ci === 0 ? 500 : 400 }} title={ci === 0 ? v : undefined}>
                              {ci === sheet.pill && v ? <span className={`qs-pill ${tone(String((sheet.csv || [])[ri]?.[ci] ?? v))}`}>{v}</span> : v}
                            </div>
                          ))}
                        </div>
                      ))}
                    </div>
                  );
                }
                return (
                  <div style={{ display: "grid", gridTemplateColumns: grid, columnGap: 16, fontSize: 13.5 }}>
                    {sheet.cols.map((c, i) => <div key={`h${i}`} style={{ ...cell(i), fontSize: 12, color: T.ink3, padding: "0 4px 6px", borderBottom: `1px solid ${dark ? "rgba(255,255,255,.08)" : "#ece9f3"}` }}>{t(c)}</div>)}
                    {sheet.rows.map((r, ri) => r.map((v, ci) => (
                      <div key={`${ri}-${ci}`} style={{ ...cell(ci), padding: "7px 4px", color: ci === 0 ? T.ink : T.ink2, fontWeight: ci === 0 ? 500 : 400,
                        borderBottom: `1px solid ${dark ? "rgba(255,255,255,.05)" : "#f3f1f7"}`, animation: `qkUp .35s ${(Math.min(ri, 12) * 0.02).toFixed(2)}s ease both` }}>{v}</div>
                    )))}
                  </div>
                );
              })()}
            </div>
          </div>
        </div>
      )}
      {infoModal && (
        <div onClick={() => setInfoModal("")} style={{ position: "fixed", inset: 0, zIndex: 61, display: "flex", alignItems: "center", justifyContent: "center",
          padding: 20, background: "rgba(28,22,44,.32)", ...(dark ? { backdropFilter: "blur(18px) saturate(1.3)", WebkitBackdropFilter: "blur(18px) saturate(1.3)" } : { background: "rgba(20,16,40,.28)" }) }}>
          <div onClick={(e) => e.stopPropagation()} style={{ ...T.pop, width: "min(560px,94vw)", maxHeight: "78vh", display: "flex", flexDirection: "column", boxSizing: "border-box", borderRadius: 22, padding: "22px 24px" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
              <span style={{ fontSize: 15.5, fontWeight: 700 }}>{t(infoModal === "workbuddy" || infoModal === "wecom" || infoModal === "kefu" ? IM_SETUP[infoModal].title : "权限开关说明")}</span>
              <span onClick={() => setInfoModal("")} style={{ cursor: "pointer", color: T.ink3, fontSize: 17 }}>✕</span>
            </div>
            <div style={{ flex: 1, minHeight: 40, overflowY: "auto", fontSize: 13.8, color: T.body, lineHeight: 1.8 }}>
              {/* 说明文案唯一来源=ImOpen.IM_SETUP（系统状态页/系统上线页的说明浮层同一份） */}
              {(infoModal === "workbuddy" || infoModal === "wecom" || infoModal === "kefu") && IM_SETUP[infoModal].rows.map((r, i) => (
                <Row2 key={i} i={i}>
                  <span style={{ width: 96, fontWeight: 600, flex: "0 0 auto", color: dark ? T.acc : T.ink }}>{t(r[0])}</span>
                  <span style={{ flex: 1, color: T.ink2 }}>{t(r[1])}</span>
                </Row2>
              ))}
              {infoModal === "flags" && flagDefs.map(([fk, label, desc], i) => (
                <Row2 key={i} i={i}>
                  <span style={{ width: 128, fontWeight: 600, flex: "0 0 auto" }}>{t(label)}</span>
                  <span style={{ flex: 1, color: T.ink2 }}>{t(flagDesc(fk, desc, !!flagsData?.hosted))}</span>
                </Row2>
              ))}
            </div>
          </div>
        </div>
      )}
      {monDetail && (
        <div onClick={() => setMonDetail(false)} style={{ position: "fixed", inset: 0, zIndex: 61, display: "flex", alignItems: "center", justifyContent: "center",
          padding: 20, background: "rgba(28,22,44,.32)", ...(dark ? { backdropFilter: "blur(18px) saturate(1.3)", WebkitBackdropFilter: "blur(18px) saturate(1.3)" } : { background: "rgba(20,16,40,.28)" }) }}>
          <div onClick={(e) => e.stopPropagation()} style={{ ...T.pop, width: "min(680px,94vw)", maxHeight: "78vh", display: "flex", flexDirection: "column", boxSizing: "border-box", borderRadius: 22, padding: "22px 24px" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
              <span style={{ fontSize: 15.5, fontWeight: 700 }}>{t("行为监控明细")} · {t("近 7 天")}</span>
              <span onClick={() => setMonDetail(false)} style={{ cursor: "pointer", color: T.ink3, fontSize: 17 }}>✕</span>
            </div>
            <div style={{ fontSize: 12.5, color: T.ink3, marginBottom: 10 }}>{t("系统留痕直读 · 只记事件元数据（谁/何时/什么操作/放行或拦截），不含聊天内容与任何价格")}</div>
            {(() => { const mdPeople = demo
              ? [{ name: "Olivia Hayes", open_id: "demo", risk_total: 1, open_alerts: 1,
                   findings: [{ event: "rbac_deny", category: "越权尝试", count: 1, severity: "high", severity_label: "需关注", last_seen: "09:44", acked: false }] }]
              : (mon?.people || []); return (
            <div style={{ flex: 1, minHeight: 60, overflowY: "auto" }}>
              {mon?.error === "unavailable" && <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 4px" }}>{t("留痕库尚未就绪或取数失败——暂无数据可展示（不代表零风险），稍后再看。")}</div>}
              {!mdPeople.length && !(mon?.unattributed || []).length && mon?.error !== "unavailable" &&
                <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 4px" }}>{t("近 7 天无越权/异常操作 · 全部操作留痕可查、账目链不可篡改")}</div>}
              {mdPeople.map((pp: any, pi: number) => (
                <div key={pi} style={{ marginBottom: 14 }}>
                  <div style={{ fontSize: 14, fontWeight: 700, marginBottom: 4 }}>{person(pp.name) || t("未登记的员工")}
                    <span style={{ fontWeight: 400, fontSize: 12.5, color: T.ink3, marginLeft: 8 }}>{t("风险事件")} {pp.risk_total ?? 0} · {t("待核实告警")} {pp.open_alerts ?? 0}</span></div>
                  {(pp.findings || []).map((f: any, fi: number) => (
                    <div key={fi}>
                    <Row2 i={Math.min(fi, 12)}>
                      <span style={{ width: 84, color: T.ink3, fontSize: 12.5, flex: "0 0 auto" }}>{f.last_seen || ""}</span>
                      <span style={{ flex: 1, fontSize: 13.5 }}>{t(String(f.category || f.event))} × {f.count}</span>
                      <Badge c={f.acked ? "g" : f.severity === "high" ? "y" : "n"}>{f.acked ? t("已核实") : t(String(f.severity_label || ""))}</Badge>
                      {!f.acked && <Btn2 onClick={() => act(() => api.ackMonitor({ operator: pp.open_id, event: f.event, by: "boss" }).then(() => reloadMon()), t("已标已核实"))}>{t("标已核实")}</Btn2>}
                    </Row2>
                    {/* 「想跳过流程」只有次数、没有原话——给老板一个能核实的最小依据（最近几次的时间 / 类别 / 所在会话） */}
                    {(f.hint || (Array.isArray(f.basis) && f.basis.length > 0)) && (
                      <div data-skip-basis style={{ fontSize: 12.5, color: T.ink3, lineHeight: 1.6, padding: "2px 6px 6px 90px" }}>
                        {f.hint ? <div>{td(String(f.hint))}</div> : null}
                        {(Array.isArray(f.basis) ? f.basis : []).map((b: any, bi: number) => (
                          <div key={bi}>{b.at || ""}{b.what ? ` · ${td(String(b.what))}` : ""}{b.where ? ` · ${td(String(b.where))}` : ""}</div>
                        ))}
                      </div>
                    )}
                    </div>
                  ))}
                </div>
              ))}
              {!!(mon?.unattributed || []).length && (
                <div style={{ marginTop: 6 }}>
                  <div style={{ fontSize: 13, fontWeight: 600, color: T.ink3, marginBottom: 4 }}>{t("系统/定时来源（不归到员工）")}</div>
                  {(mon?.unattributed || []).map((f: any, fi: number) => (
                    <Row2 key={fi} i={Math.min(fi, 12)}>
                      <span style={{ width: 84, color: T.ink3, fontSize: 12.5, flex: "0 0 auto" }}>{f.last_seen || ""}</span>
                      <span style={{ flex: 1, fontSize: 13.5 }}>{t(String(f.category || f.event))} × {f.count}</span>
                      <Badge c={f.acked ? "g" : "n"}>{f.acked ? t("已核实") : t(String(f.severity_label || ""))}</Badge>
                    </Row2>
                  ))}
                </div>
              )}
            </div>
            ); })()}
          </div>
        </div>
      )}
      {inputModal && (
        <div onClick={() => setInputModal(null)} style={{ position: "fixed", inset: 0, zIndex: 62, display: "flex", alignItems: "center", justifyContent: "center",
          padding: 20, background: "rgba(28,22,44,.32)", ...(dark ? { backdropFilter: "blur(18px) saturate(1.3)", WebkitBackdropFilter: "blur(18px) saturate(1.3)" } : { background: "rgba(20,16,40,.28)" }) }}>
          <div onClick={(e) => e.stopPropagation()} style={{ ...T.pop, width: "min(430px,92vw)", boxSizing: "border-box", borderRadius: 22, padding: "22px 24px" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
              <span style={{ fontSize: 16, fontWeight: 600, color: T.ink }}>{t(inputModal.tip)}</span>
              <span onClick={() => setInputModal(null)} style={{ cursor: "pointer", color: T.ink3, fontSize: 17 }}>✕</span>
            </div>
            <input autoFocus ref={inputModalRef} type={inputModal.secret ? "password" : "text"}
              defaultValue={inputModal.initial || ""}
              placeholder={t(inputModal.placeholder || "输入后回车，或点确定")}
              onKeyDown={(e) => {
                if (e.key === "Escape") { setInputModal(null); return; }
                if (e.key === "Enter" && !(e.nativeEvent as any).isComposing) {
                  const v = (e.target as HTMLInputElement).value; const m = inputModal; setInputModal(null); m.onOk(v);
                }
              }}
              style={{ width: "100%", boxSizing: "border-box", marginBottom: 14, padding: "12px 14px", borderRadius: 12,
                border: T.chipBd, background: T.chipBg, color: T.ink, fontSize: 14.5, outline: "none", fontFamily: "inherit" }} />
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 10 }}>
              <Btn2 onClick={() => setInputModal(null)}>{t("取消")}</Btn2>
              <Btn2 primary onClick={() => { const v = inputModalRef.current?.value || ""; const m = inputModal; setInputModal(null); m.onOk(v); }}>{t("确定")}</Btn2>
            </div>
          </div>
        </div>
      )}
      {upd && (
        <div style={{ ...T.pop, position: "fixed", right: 22, bottom: 22, zIndex: 56, width: 320, boxSizing: "border-box",
          borderRadius: 18, padding: "16px 18px", animation: "qkUp .3s ease both" }}>
          <div style={{ fontSize: 14.5, fontWeight: 700, marginBottom: 6 }}>
            {upd.st === "ready" ? t("新版本已就绪") : `${t("发现新版本")}${upd.ver ? ` v${upd.ver}` : ""}`}
          </div>
          {upd.st === "downloading" ? (<>
            <div style={{ fontSize: 12.5, color: T.ink3, marginBottom: 8 }}>{t("正在后台下载")}… {upd.pct || 0}%</div>
            <div className={dark ? undefined : "qk-pxbar"} style={{ height: 5, borderRadius: 999, background: T.chipBg, overflow: "hidden" }}>
              <div style={{ height: "100%", width: `${upd.pct || 0}%`, ["--pw" as any]: `${upd.pct || 0}%`, background: T.acc, transition: "width .4s ease" }} />
            </div>
          </>) : (<>
            <div style={{ fontSize: 12.5, color: T.ink3, marginBottom: 10 }}>{t("重启应用即可完成安装")}</div>
            <div style={{ display: "flex", gap: 8 }}>
              <span onClick={() => { try { (window as any).qkDesktop?.quitAndInstall?.(); } catch { /* ignore */ } }}
                style={{ flex: 1, textAlign: "center", cursor: "pointer", fontSize: 13, fontWeight: 600, padding: "8px 0",
                  borderRadius: 10, background: T.acc, color: "#fff" }}>{t("立即重启安装")}</span>
              <span onClick={() => setUpd(null)} style={{ cursor: "pointer", fontSize: 13, padding: "8px 12px",
                borderRadius: 10, border: T.chipBd, color: T.ink3 }}>{t("稍后")}</span>
            </div>
          </>)}
        </div>
      )}
      {/* 同事性格养成：第一次用时提示一句（记在本人账号上·提示过不再弹·演示态不弹） */}
      {!demo && <HabitsNotice openProfile={() => openProfilePanel({ demo, name: bossName, role: myRole })} />}
      {toast && (
        <div style={{ position: "absolute", bottom: 26, left: 0, right: 0, margin: "0 auto", width: "fit-content", maxWidth: "86%",
          background: dark ? "#f2efe9" : "#1c1c22", color: dark ? "#1c1712" : "#fff",
          fontSize: 13.5, padding: "9px 18px", borderRadius: 999, zIndex: 50, animation: "qkUp .25s ease both" }}>{toast}</div>
      )}
      <style>{
        // 减法标准·动效只说明状态：light 入场=淡入+4px（无大位移）；时长/错峰上限由 calm.css 统一压到 .25s / .2s
        (dark ? "@keyframes qkLeft{from{opacity:0;transform:translateX(-26px)}to{opacity:1;transform:none}}" +
          "@keyframes qkDown{from{opacity:0;transform:translateY(-18px)}to{opacity:1;transform:none}}" +
          "@keyframes qkUp{from{opacity:0;transform:translateY(16px)}to{opacity:1;transform:none}}"
          : "@keyframes qkLeft{from{opacity:0}to{opacity:1}}" +
          "@keyframes qkDown{from{opacity:0;transform:translateY(-4px)}to{opacity:1;transform:none}}" +
          "@keyframes qkUp{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}") +
        "@keyframes qkSpin{to{transform:rotate(360deg)}}" +
        "@keyframes qkGrow{from{transform:scaleY(0);transform-origin:bottom}to{transform:scaleY(1);transform-origin:bottom}}" +
        "@keyframes qkPulse{0%,100%{opacity:.35}50%{opacity:1}}" +
        "@keyframes qkGlowP{0%,100%{box-shadow:0 0 5px 1px rgba(139,92,246,.35)}50%{box-shadow:0 0 15px 5px rgba(139,92,246,.8)}}" +
        "@keyframes qkGlowR{0%,100%{box-shadow:0 0 5px 1px rgba(229,72,77,.35)}50%{box-shadow:0 0 15px 5px rgba(229,72,77,.85)}}"
      }</style>
    </div>
  );
}

// ── 记住账号密码（与 AuthPanel 同键同格式·两外壳互通）──
const _REM_KEY = "qk_login_remember";
const _loadRem = (): { account?: string; password?: string; on?: boolean } => {
  try {
    const raw = localStorage.getItem(_REM_KEY); if (!raw) return {};
    const o = JSON.parse(raw);
    return { account: o.a || "", password: o.p ? decodeURIComponent(escape(atob(o.p))) : "", on: !!o.on };
  } catch { return {}; }
};
const _saveRem = (on: boolean, account: string, password: string): void => {
  try {
    if (!on) { localStorage.setItem(_REM_KEY, JSON.stringify({ on: false, a: account || "" })); return; }
    localStorage.setItem(_REM_KEY, JSON.stringify({ on: true, a: account || "",
      p: password ? btoa(unescape(encodeURIComponent(password))) : "" }));
  } catch { /* 隐私模式 */ }
};

// 药丸玻璃输入（原型 Field 的可输入版·顶层定义防每键重挂失焦）
function GField({ light, icon, type = "text", placeholder, value, onChange, onSubmit, right, autoFocus, autoComplete, name }: any) {
  const [show, setShow] = useState(false);
  const ink3 = light ? "rgba(29,29,34,.45)" : "rgba(255,255,255,.55)";
  const stroke = light ? "rgba(29,29,34,.65)" : "rgba(255,255,255,.8)";
  const isPw = type === "password";
  return (
    <div style={{
      display: "flex", alignItems: "center", gap: 12, padding: "0 18px", height: 50, borderRadius: 999,
      background: light
        ? "linear-gradient(180deg, rgba(255,255,255,.85), rgba(255,255,255,.55) 55%, rgba(255,255,255,.7))"
        : "linear-gradient(180deg, rgba(255,255,255,.22), rgba(255,255,255,.09) 55%, rgba(255,255,255,.16))",
      border: light ? "1px solid rgba(0,0,0,.09)" : "1px solid rgba(255,255,255,.34)",
      boxShadow: light
        ? "inset 0 1.5px 1px rgba(255,255,255,.95), inset 0 -6px 14px rgba(0,0,0,.03), 0 4px 14px rgba(30,30,40,.08)"
        : "inset 0 1.5px 1px rgba(255,255,255,.5), inset 0 -7px 16px rgba(255,255,255,.08), 0 4px 14px rgba(0,0,0,.10)",
      backdropFilter: "blur(10px)", WebkitBackdropFilter: "blur(10px)",
    }}>
      <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke={stroke} strokeWidth="1.8" style={{ flex: "0 0 auto" }}>
        {icon === "mail" && <><rect x="3" y="5" width="18" height="14" rx="3" /><path d="m3 7 9 6 9-6" /></>}
        {icon === "lock" && <><rect x="4" y="10" width="16" height="10" rx="3" /><path d="M8 10V7a4 4 0 0 1 8 0v3" /></>}
        {icon === "user" && <><circle cx="12" cy="8" r="4" /><path d="M4 21c1.5-4 5-6 8-6s6.5 2 8 6" /></>}
        {icon === "code" && <><rect x="3" y="6" width="18" height="12" rx="3" /><path d="M8 12h8" /></>}
        {icon === "org" && <><path d="M4 21V7l8-4 8 4v14" /><path d="M9 21v-6h6v6" /></>}
        {icon === "id" && <><rect x="3" y="5" width="18" height="14" rx="3" /><circle cx="9" cy="11" r="2" /><path d="M14 9h4M14 13h4M6 17h12" /></>}
      </svg>
      <input className="qk-auth-in" type={isPw && show ? "text" : type} placeholder={placeholder} value={value || ""}
        onChange={onChange} autoFocus={autoFocus} autoComplete={autoComplete} name={name}
        onKeyDown={(e: any) => { if (e.key === "Enter" && !e.nativeEvent?.isComposing && e.nativeEvent?.keyCode !== 229 && onSubmit) onSubmit(); }}
        style={{ flex: 1, minWidth: 0, background: "transparent", border: "none", outline: "none",
          color: light ? "#1d1d22" : "#fff", fontSize: 15 }} />
      {isPw && (
        <span onClick={() => setShow((v) => !v)} style={{ cursor: "pointer", color: ink3, fontSize: 15, flex: "0 0 auto" }}>
          {show ? "🙈" : "👁"}
        </span>
      )}
      {right}
    </div>
  );
}

function LiquidAuthCard({ light, onLogin }: { light?: boolean; onLogin?: (r: any) => void }) {
  const community = useCommunity();
  // 真·三视图：登录 / 注册(创建企业|凭码加入) / 找回密码（验证码）。逻辑与 AuthPanel 同源。
  const [view, setView] = useState<"login" | "register" | "forgot">("login");
  const [regMode, setRegMode] = useState<"create" | "join">("join");
  const setupNeeded = useSetupNeeded();
  useEffect(() => { if (setupNeeded) { setView("register"); setRegMode("create"); } }, [setupNeeded]);   // 社区版刚装好：直接到「创建企业」
  const _r0 = _loadRem();
  const [f, setF] = useState<any>({ account: _r0.account || "", password: _r0.on ? (_r0.password || "") : "" });
  const [remember, setRemember] = useState(!!_r0.on);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [cd, setCd] = useState(0);
  const [tfa, setTfa] = useState(false);   // 二次验证第二步：密码对了后端回 428 + X-QK-2FA → 多出一格输 6 位码/恢复码
  useEffect(() => { if (cd <= 0) return; const t0 = setTimeout(() => setCd((c) => c - 1), 1000); return () => clearTimeout(t0); }, [cd]);
  const set = (k: string) => (e: any) => setF((v: any) => ({ ...v, [k]: e.target.value }));
  const fwHint = () => (/[\uFF01-\uFF5E\u3000]/.test(f.password || "") ? t("密码里疑似有全角字符（中文输入法的 ！＠＃）——请切到英文输入法重试") : "");
  const doLogin = async (retried = false): Promise<void> => {
    if (!hasBackend()) { onLogin?.({ user: { name: "老板", role: "boss" } }); return; }
    setMsg(""); setBusy(true);
    try {
      const r = await api.login((f.account || "").trim(), f.password || "", tfa ? String(f.otp || "").trim() : "");
      if (r?.token) { _saveRem(remember, (f.account || "").trim(), f.password || ""); setToken(r.token); setTfa(false); setF((v: any) => ({ ...v, otp: "" })); onLogin?.(r); }
      else setMsg(fwHint() || t("账号或密码错误"));
    } catch (e: any) {
      // 分清错误类别（把网络问题冒充「密码错」会把人逼疯）：
      //  · e.status 为空 = 压根没连上服务器（本机存了失效旧地址/断网）——网页版自动换回内置正式地址重试一次
      //  · 401/400 = 真·账号密码错；403 = 企业停用；429 = 试太频繁
      if (e?.status == null) {
        const baked = String((import.meta as any).env?.VITE_API_BASE || "").replace(/\/+$/, "");
        const isDesk = (() => { try { return !!(window as any).qkDesktop; } catch { return false; } })();
        if (!retried && !isDesk && baked && getApiBase() !== baked) {
          setApiBase(baked);   // 覆盖本机残留的旧地址（桌面版除外——桌面必须连自己的私有实例）
          setBusy(false);
          return doLogin(true);
        }
        setMsg(`${t("连不上服务器")}（${getApiBase() || t("未配置")}）${t("——是网络或地址问题，不是密码错，请检查网络后重试")}`);
      } else if (e.status === 428 && e.twofa) { setTfa(true); setMsg(e?.detail ? t(e.detail) : t("请输入验证器 App 里的 6 位验证码（或一个恢复码）")); }   // 二次验证第二步：密码对了·等码（码错也停在这一步）
      else if (e.status === 428) setMsg(e?.detail ? t(e.detail) : t("新设备登录需要确认，请在受信任的设备上允许后再次登录"));   // 受信任设备：新设备待确认（不发会话·不能落到「密码错误」）
      else if (e.status === 423) setMsg(e?.detail ? td(e.detail) : t("系统已临时锁定，请联系老板。"));   // 紧急锁定期间员工登录
      else if (e.status === 403) setMsg(t("企业未开通或已停用，请联系服务提供商"));
      else if (e.status === 429) setMsg(t("尝试太频繁，请稍等一分钟再试"));
      else setMsg(fwHint() || t("账号或密码错误，请重试"));
    } finally { setBusy(false); }
  };
  const sendCode = async (account: string, purpose: "register" | "reset") => {
    if (cd > 0) return;
    if (!hasBackend()) { setMsg(t("演示模式 · 接后端后真实发码")); return; }
    if (!account?.trim()) { setMsg(t("请先填手机号 / 邮箱")); return; }
    setCd(60); setMsg("");
    try {
      const r = await api.sendCode(account.trim(), purpose);
      if (r?.dev_code) { setF((v: any) => ({ ...v, code: String(r.dev_code) })); setMsg(t("验证码已自动填入")); }
      else setMsg(t("验证码已发送，请查收"));
    } catch { setMsg(t("发送失败，请检查账号")); setCd(0); }
  };
  const doRegister = async () => {
    if (!hasBackend()) { setMsg(t("演示模式 · 接入后端后即可真实注册")); return; }
    const pp = pwProblem(f.password || ""); if (pp) { setMsg(pp); return; }
    setMsg(""); setBusy(true);
    try {
      if (regMode === "create") {
        const r = await api.registerEnterprise({ enterprise_name: f.company, account: (f.phone || "").trim(), password: f.password, name: f.name, signup_code: (f.signup || "").trim(), code: (f.code || "").trim() });
        setMsg((r?.invite_code ? `${t("企业已创建！邀请码：")}${r.invite_code}${t("（发给员工加入）· 请登录")}` : t("创建成功，请登录")) + (r?.trial_note ? ` · ${td(String(r.trial_note))}` : ""));
      } else {
        await api.registerEmployee({ invite_code: (f.invite || "").trim(), account: (f.phone || "").trim(), password: f.password, name: f.name, position: f.position || "", id_card: f.idcard || "", code: (f.code || "").trim() });
        setMsg(t("提交成功，等待老板审批激活"));
      }
    } catch (e: any) {
      setMsg(e?.detail ? td(String(e.detail)) : (e?.status === 409 ? t("该账号已注册") : t("提交失败，请检查信息后重试")));
    } finally { setBusy(false); }
  };
  const doReset = async () => {
    if (!hasBackend()) { setMsg(t("演示模式 · 接入后端后可重置密码")); return; }
    const pp = pwProblem(f.password || ""); if (pp) { setMsg(pp); return; }
    setMsg(""); setBusy(true);
    try { await api.resetPassword((f.account || "").trim(), (f.code || "").trim(), f.password || ""); setMsg(t("密码已重置，请用新密码登录")); setView("login"); }
    catch (e: any) { setMsg(e?.status === 400 ? t("验证码错误或已过期") : t("重置失败，请重试")); }
    finally { setBusy(false); }
  };
  const go = view === "login" ? doLogin : view === "register" ? doRegister : doReset;
  const ink = light ? "#1d1d22" : "#fff";
  const ink2 = light ? "rgba(29,29,34,.6)" : "rgba(255,255,255,.75)";
  const ink3 = light ? "rgba(29,29,34,.45)" : "rgba(255,255,255,.55)";
  const rim = light
    ? "conic-gradient(from var(--qkA, 0deg), rgba(0,0,0,0) 0deg, rgba(0,0,0,.20) 28deg, rgba(0,0,0,.05) 70deg, rgba(0,0,0,0) 120deg, rgba(0,0,0,.12) 195deg, rgba(0,0,0,.03) 240deg, rgba(0,0,0,0) 300deg)"
    : "conic-gradient(from var(--qkA, 0deg), rgba(255,255,255,0) 0deg, rgba(255,255,255,.95) 28deg, rgba(255,255,255,.12) 70deg, rgba(255,255,255,0) 120deg, rgba(255,255,255,.55) 195deg, rgba(255,255,255,.08) 240deg, rgba(255,255,255,0) 300deg)";
  const pill = (txt: string, onClick?: any, dim?: boolean) => (
    <span onClick={onClick} style={{ fontSize: 13.5, color: light ? "rgba(29,29,34,.75)" : "rgba(255,255,255,.85)",
      padding: "6px 13px", borderRadius: 999, flex: "0 0 auto", opacity: dim ? 0.55 : 1,
      background: light ? "rgba(0,0,0,.05)" : "rgba(255,255,255,.2)",
      border: light ? "1px solid rgba(0,0,0,.11)" : "1px solid rgba(255,255,255,.3)", cursor: onClick ? "pointer" : "default" }}>{txt}</span>
  );
  const codeRow = (accField: string, purpose: "register" | "reset") => (
    <GField light={light} icon="code" placeholder={t("验证码")} value={f.code} onChange={set("code")} onSubmit={go}
      right={pill(cd > 0 ? `${cd}s` : t("发码"), () => sendCode((f[accField] || "").trim(), purpose), cd > 0)} />
  );
  const title = view === "login" ? t("登录") : view === "register" ? t("注册") : t("找回密码");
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
        "@keyframes qkSheen{0%{transform:translateX(0)}58%{transform:translateX(340%)}100%{transform:translateX(340%)}}" +
        `.qk-auth-in::placeholder{color:${light ? "rgba(29,29,34,.45)" : "rgba(255,255,255,.55)"}}`
      }</style>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", position: "relative" }}>
        <span style={{ fontWeight: 700, letterSpacing: 4, fontSize: 16 }}>{"Lucia"}</span>
        <span onClick={() => { setView(view === "login" ? "register" : "login"); setMsg(""); }}
          style={{ fontSize: 14, color: ink2, cursor: "pointer" }}>{view === "login" ? t("注册") : t("登录")}</span>
      </div>
      <div style={{ fontSize: 32, fontWeight: 700, margin: "16px 0 20px", position: "relative" }}>{title}</div>
      <div style={{ display: "grid", gap: 12, position: "relative" }}>
        {view === "login" && (<>
          <GField light={light} icon="mail" placeholder={t("手机号 / 邮箱")} value={f.account} onChange={set("account")} autoFocus
            autoComplete="username" name="username" />
          <GField light={light} icon="lock" type="password" placeholder={t("密码")} value={f.password} onChange={set("password")} onSubmit={doLogin}
            autoComplete="current-password" name="password"
            right={pill(t("忘记"), () => { setView("forgot"); setMsg(""); })} />
          {tfa && (   /* 二次验证第二步：验证器 6 位码或恢复码 */
            <GField light={light} icon="code" placeholder={t("验证器 6 位验证码 / 恢复码")} value={f.otp} onChange={set("otp")} onSubmit={doLogin}
              autoFocus autoComplete="one-time-code" name="otp" />
          )}
        </>)}
        {view === "register" && (<>
          <div style={{ display: "flex", gap: 8 }}>
            {([["join", "凭邀请码加入"], ["create", "创建企业"]] as Array<[string, string]>).map(([k, label]) => (
              <span key={k} onClick={() => setRegMode(k as any)} style={{ fontSize: 13.5, padding: "7px 15px", borderRadius: 999, cursor: "pointer",
                background: regMode === k ? (light ? "rgba(0,0,0,.08)" : "rgba(255,255,255,.28)") : (light ? "rgba(0,0,0,.03)" : "rgba(255,255,255,.1)"),
                border: light ? "1px solid rgba(0,0,0,.1)" : "1px solid rgba(255,255,255,.28)",
                color: regMode === k ? ink : ink3 }}>{t(label)}</span>
            ))}
          </div>
          {regMode === "join" ? (<>
            <GField light={light} icon="code" placeholder={t("企业邀请码（老板发给你）")} value={f.invite} onChange={set("invite")} autoFocus />
            <GField light={light} icon="user" placeholder={t("真实姓名")} value={f.name} onChange={set("name")} />
            <GField light={light} icon="org" placeholder={t("职位（如：销售 / 经理）")} value={f.position} onChange={set("position")} />
            <GField light={light} icon="id" placeholder={t("身份证号（18 位实名 · 仅脱敏存储）")} value={f.idcard} onChange={set("idcard")} />
            <GField light={light} icon="mail" placeholder={t("注册手机号 / 邮箱")} value={f.phone} onChange={set("phone")} />
            <GField light={light} icon="lock" type="password" placeholder={t("设置密码（8 位起 · 四选三）")} value={f.password} onChange={set("password")} />
            {codeRow("phone", "register")}
          </>) : (<>
            <GField light={light} icon="org" placeholder={t("企业名称（注册后生成邀请码发员工）")} value={f.company} onChange={set("company")} autoFocus />
            {!community && <GField light={light} icon="code" placeholder={t("注册邀请码（向服务商申请）")} value={f.signup} onChange={set("signup")} />}
            <GField light={light} icon="user" placeholder={t("你的姓名（老板）")} value={f.name} onChange={set("name")} />
            <GField light={light} icon="mail" placeholder={t("注册手机号 / 邮箱")} value={f.phone} onChange={set("phone")} />
            <GField light={light} icon="lock" type="password" placeholder={t("设置密码（8 位起 · 四选三）")} value={f.password} onChange={set("password")} />
            {codeRow("phone", "register")}
          </>)}
        </>)}
        {view === "forgot" && (<>
          <GField light={light} icon="mail" placeholder={t("注册手机号 / 邮箱")} value={f.account} onChange={set("account")} autoFocus
            right={pill(cd > 0 ? `${cd}s` : t("发码"), () => sendCode((f.account || "").trim(), "reset"), cd > 0)} />
          <GField light={light} icon="code" placeholder={t("验证码")} value={f.code} onChange={set("code")} />
          <GField light={light} icon="lock" type="password" placeholder={t("设置新密码（8 位起 · 四选三）")} value={f.password} onChange={set("password")} onSubmit={doReset} />
        </>)}
      </div>
      {view === "login" && (
        <label onClick={() => setRemember((v) => { if (v) { try { localStorage.removeItem(_REM_KEY); } catch { /* ignore */ } } return !v; })}
          style={{ display: "flex", alignItems: "center", gap: 9, margin: "15px 2px 0", position: "relative",
          fontSize: 14, color: ink2, cursor: "pointer" }}>
          <span style={{ width: 17, height: 17, borderRadius: 6, boxSizing: "border-box",
            border: light ? "1px solid rgba(0,0,0,.28)" : "1px solid rgba(255,255,255,.5)",
            background: remember ? (light ? "#26262c" : "rgba(255,255,255,.85)") : (light ? "rgba(0,0,0,.03)" : "rgba(255,255,255,.12)"),
            color: light ? "#fff" : "#1a1030", fontSize: 13, lineHeight: "16px", textAlign: "center", display: "inline-block" }}>{remember ? "✓" : ""}</span>
          {t("记住账号密码（本机·下次自动填）")}
        </label>
      )}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 22, position: "relative" }}>
        <span style={{ fontSize: 12.5, color: ink3, maxWidth: 250, lineHeight: 1.5 }}>
          {msg || (view === "login" ? t("登录即代表同意服务条款与隐私政策")
            : view === "register" ? (regMode === "join" ? t("提交后由老板审批激活") : t("创建后获得企业邀请码"))
            : t("重置后用新密码重新登录"))}
        </span>
        <button onClick={busy ? undefined : () => go()} disabled={busy} style={{ width: 54, height: 54, borderRadius: "50%", cursor: busy ? "default" : "pointer",
          border: light ? "1px solid rgba(91,33,182,.25)" : "1px solid rgba(255,255,255,.55)",
          background: light
            ? "linear-gradient(135deg, #a614d6, #2b17e6)"
            : "linear-gradient(135deg, rgba(255,255,255,.95), rgba(255,255,255,.75))",
          boxShadow: light
            ? "0 10px 26px rgba(76,29,149,.32), inset 0 1px 0 rgba(255,255,255,.25)"
            : "0 10px 26px rgba(0,0,0,.28), inset 0 1px 0 #fff",
          display: "flex", alignItems: "center", justifyContent: "center", opacity: busy ? 0.7 : 1, flex: "0 0 auto" }}>
          {busy && light ? <span className="qk-pxspin lg" style={{ color: "#fff" }} aria-hidden="true" />   /* 加载=3×3 像素绕圈（全站同一种） */
          : busy ? (
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke={light ? "#fff" : "#1a1030"} strokeWidth="2.4" strokeLinecap="round">
              <path d="M12 3a9 9 0 1 0 9 9" style={{ transformOrigin: "center", animation: "qkAuthSpin .8s linear infinite" }} />
            </svg>
          ) : (
            <svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke={light ? "#fff" : "#1a1030"} strokeWidth="2.2">
              <path d="M5 12h14M13 6l6 6-6 6" />
            </svg>
          )}
        </button>
      </div>
      <style>{"@keyframes qkAuthSpin{to{transform:rotate(360deg)}}"}</style>
    </div>
  );
}

export default function LiquidApp() {
  useLang();            // 订阅语言切换（开场/登录层文案即时跟随）
  const pal = VIOLET;   // 只要紫韵
  const [phase, setPhase] = useState<"intro" | "login" | "home">(
    hasBackend() && isLoggedIn() ? "home" : "intro");
  const [me, setMe] = useState<any>(null);
  const [round, setRound] = useState(0);
  // 老板强制二次验证：任何业务请求被 428 + X-QK-2FA-Setup 拦下 → 打开「个人资料 › 账户」（已开着就不重复开）
  useEffect(() => {
    setTwofaSetupHandler(() => {
      try { if (!document.querySelector("[data-qk-profile-panel]")) openProfilePanel({ name: me?.name, role: me?.role, section: "account" }); } catch { /* ignore */ }
    });
    return () => setTwofaSetupHandler(null);
  }, [me]);
  useEffect(() => {
    if (phase === "home" && hasBackend() && isLoggedIn()) api.me().then(setMe).catch(() => { /* 拿不到名字用回落 */ });
  }, [phase]);
  useEffect(() => {
    // 会话过期(401) → 回登录页（api 层全局出口）
    import("./api").then((m) => m.setAuthExpiredHandler(() => { setMe(null); setPhase("login"); }));
  }, []);
  useEffect(() => {
    // 2.0 外壳期间全局确认弹层走紫韵白磨砂（老版残留暗金框根治）；卸载还原经典主题
    setConfirmTheme("v2");
    return () => setConfirmTheme("classic");
  }, []);
  // 公开演示版：开场过后不走登录卡，直接进工作台（老板视角·演示数据）；也没有「退出登录」这回事
  const afterIntro = () => setPhase(__PUBLIC_DEMO__ ? "home" : hasBackend() && isLoggedIn() ? "home" : "login");
  const logout = () => { if (__PUBLIC_DEMO__) { demoUnavailable(); return; } api.logout().catch(() => { /* 尽力而为 */ }); setToken(""); setMe(null); setPhase("login"); };
  const replay = () => { setPhase("intro"); setRound((r) => r + 1); };
  return (
    // 外框不许滚动——overflow: hidden 只是不出滚动条，里面有元素被聚焦 / scrollIntoView 时浏览器照样能把它横向滚走（对话中枢
    // 收起的抽屉在屏幕右边之外 → 整页左移约 260px）。类 qk-app-root（calm.css）= overflow: clip（不可滚动）；不认 clip 的旧
    // 内核回落 hidden，再由 onScroll 把滚动位置按回 0。
    <div className="qk-app-root" onScroll={(e) => { const el = e.currentTarget; if (e.target === el && (el.scrollLeft || el.scrollTop)) { el.scrollLeft = 0; el.scrollTop = 0; } }}
      style={{ position: "fixed", inset: 0, fontFamily: APP_FONT,
      WebkitFontSmoothing: "antialiased", MozOsxFontSmoothing: "grayscale", textRendering: "optimizeLegibility",
      background: phase === "home"
        ? "radial-gradient(120% 90% at 50% 18%, #ffffff, #edeef3 92%)" : pal.bg,
      transition: "background .6s ease" }}
      onClick={() => { if (phase === "intro") afterIntro(); }}>
      {phase === "intro"
        // 公开演示版开场缩短到约 3 秒（点任意处照样跳过）
        ? (__PUBLIC_DEMO__ ? <Particles key={`i${round}`} palette={pal} mode="intro" onDone={afterIntro} durationMs={3200} />
          : <Particles key={`i${round}`} palette={pal} mode="intro" onDone={afterIntro} />)
        : phase === "login" ? (
          <>
            <Particles key="amb" palette={pal} mode="ambient" />
            <div style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center",
              justifyContent: "center", padding: 20, overflowY: "auto", animation: "qkIntroFade .7s ease both" }}>
              <div onClick={(e) => e.stopPropagation()}>
                <LiquidAuthCard light={pal.light}
                  onLogin={(r: any) => {
                    setMe(r?.user || null); setPhase("home");
                    // 老板强制二次验证：本人还没开 → 进来先打开「个人资料 › 账户」去开（其余请求后端 428）
                    if (r?.user?.twofa_setup_required) {
                      setTimeout(() => { try { openProfilePanel({ name: r.user?.name, role: r.user?.role, section: "account" }); } catch { /* ignore */ } }, 700);
                    }
                  }} />
              </div>
            </div>
            <style>{"@keyframes qkIntroFade{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}"}</style>
          </>
        ) : (
          <LiquidHome accent={pal.key} me={me} onLogout={logout} onReplay={replay} />
        )}
      {phase === "intro" && (
        <div style={{ position: "absolute", bottom: 26, width: "100%", textAlign: "center",
          color: pal.light ? "rgba(29,29,34,.38)" : "rgba(255,255,255,.45)", fontSize: 13, letterSpacing: 2, pointerEvents: "none" }}>
          {t("点击任意处跳过")}
        </div>
      )}
    </div>
  );
}
