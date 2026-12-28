// 公开演示版断网闸：必须是第一个 import（最先求值）；正常构建里整个文件折叠为空
import "./publicDemoGuard";
import { Component, StrictMode, Suspense, lazy, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
// 自托管字体（从 'self' 加载，满足 CSP，无需 Google Fonts）
import "@fontsource/fraunces/400.css";
import "@fontsource/fraunces/500.css";
import "@fontsource/fraunces/600.css";
import "@fontsource/hanken-grotesk/300.css";
import "@fontsource/hanken-grotesk/400.css";
import "@fontsource/hanken-grotesk/500.css";
import "@fontsource/hanken-grotesk/600.css";
import "@fontsource/hanken-grotesk/700.css";
import "@fontsource/ibm-plex-mono/400.css";
import "@fontsource/ibm-plex-mono/500.css";
import ImmersiveHome from "./ImmersiveHome.tsx";
import AuthPanel from "./AuthPanel.tsx";
import ModuleDeck from "./ModuleDeck.tsx";
import ChatHub from "./ChatHub.tsx";
import ModuleDetail from "./ModuleDetail.tsx";
import { getLang, onLang, t } from "./i18n";
import SettingsPanel, { applyZoom } from "./SettingsPanel.tsx";
import UpdateBanner from "./UpdateBanner.tsx";
import AnnouncementBanner from "./AnnouncementBanner.tsx";
import TitleBar from "./TitleBar.tsx";
import { ConfirmHost } from "./confirm.tsx";
import { ReauthHost } from "./reauth.tsx";   // 高危操作再验身小框（api.withReauth 弹它）
// 重设计原型（Codrops 粒子开场→登录页）：仅 ?intropreview 预览，lazy 不占主包公开演示版只挂 2.0 外壳：原型页与手机版入
// 口走不到，连分块一起不进包（正常构建折叠回原来的 lazy）
const IntroPreview = __PUBLIC_DEMO__ ? (null as never) : lazy(() => import("./IntroPreview.tsx"));
const MobileApp = __PUBLIC_DEMO__ ? (null as never) : lazy(() => import("./MobileApp.tsx"));   // 手机版（?m=1）
// Lucia 2.0 正式外壳：?v2 入口试运行（真登录+真数据+真对话），验收后切为默认视图；lazy 分块不占主包，现有用户零影响。
const LiquidApp = lazy(() => import("./LiquidApp.tsx"));
import { SuspendGate } from "./SuspendGate.tsx";
import { NotifyWatcher } from "./NotifyWatcher.tsx";
import { TrendsPanel } from "./TrendsPanel.tsx";
import { api } from "./api";
import { installCrashHandlers, reportCrash } from "./crashReport";
import { installUiErrorHandlers, reportUiError, setUiPage } from "./uiError";   // 界面出错的位置与类型（老板可关）
import { installDropGuard } from "./dropGuard";
import { PublicDemoBanner } from "./publicDemo";   // 公开演示版顶部横幅（只在 __PUBLIC_DEMO__ 分支里用·正常构建摇树删掉）

// 全局崩溃兜底：未捕获异常/未处理的 Promise 拒绝 → 去敏签名上报（绝不带错误文字）
try { installCrashHandlers(); } catch { /* ignore */ }
try { installUiErrorHandlers(); } catch { /* ignore */ }
// 文件拖到放置区以外松手 → 不让窗口去打开那个文件（整个界面被换掉）；放置区自己照常收
try { installDropGuard(); } catch { /* ignore */ }

// 自适应：启动即按 字体大小×窗口宽度 整页缩放；窗口大小变化时实时跟随（防呆 throttle 用 rAF）
try {
  applyZoom();
  // rAF 每帧：拖动窗口时实时跟手缩放（每帧最多算一次→不卡），不再防抖跳变。applyZoom 内部值没变不碰 DOM。
  let raf = 0;
  window.addEventListener("resize", () => {
    if (raf) return;
    raf = requestAnimationFrame(() => { raf = 0; applyZoom(); });
  });
} catch { /* ignore */ }

// 新版预览开关：?newhome 看暖金粒子球首屏；?newdash 看新质感 Dashboard；?authpreview 单独看登录/注册面板审美（无 WebGL，
// 纯 CSS 可截图自验）。正常访问仍是现有 Dashboard —— 零影响线上，逐块做满意了再切换为默认。
const _q = typeof window !== "undefined" ? window.location.search + window.location.hash : "";
// 默认入口 = 2.0 紫韵 LiquidApp（转正）。旧版完整保留：?classic 直达，代码文件与 git 历史都在，可随时切回。?v2 兼容保留
// （老书签）。其余为开发自验预览开关。手机版：?m=1 / ?mobile（添加到主屏幕的入口·public/manifest.webmanifest 的
// start_url）
const _view = /[?&#]m(?:=1)?(?:&|$)|[?&#]mobile\b/.test(_q) ? "mobile"
  : _q.includes("intropreview") ? "intro"
  : _q.includes("classic") ? "home"
  : _q.includes("v2") ? "v2"
  : _q.includes("authpreview") ? "auth"
  : _q.includes("deckpreview") ? "deck"
  : _q.includes("chathub") ? "chat"
  : _q.includes("detailpreview") ? "detail"
  : _q.includes("settingspreview") ? "settings" : "v2";

function DetailPreview() {
  const k = _q.includes("=sales") ? "sales" : _q.includes("=sub") ? "sub"
    : _q.includes("=monitor") ? "monitor" : _q.includes("=staff") ? "staff"
    : _q.includes("=system") ? "system" : _q.includes("=resume") ? "resume"
    : _q.includes("=client") ? "client" : _q.includes("=cost") ? "cost" : "biz";
  return (
    <div style={{ position: "fixed", inset: 0, background: "#0b0806",
      backgroundImage: "radial-gradient(1000px 700px at 50% 40%, rgba(232,140,74,.14), transparent 62%)" }}>
      <ModuleDetail moduleKey={k} onClose={() => {}} />
    </div>
  );
}

function ChatPreview() {
  return (
    <div style={{ position: "fixed", inset: 0, background: "#0b0806",
      backgroundImage: "radial-gradient(1000px 700px at 50% 40%, rgba(232,140,74,.14), transparent 62%)" }}>
      <ChatHub />
    </div>
  );
}

function DeckPreview() {
  return (
    <div style={{ position: "fixed", inset: 0, background: "#0b0806",
      backgroundImage: "radial-gradient(900px 620px at 28% 42%, rgba(232,140,74,.16), transparent 62%)" }}>
      <ModuleDeck open onClose={() => {}} />
    </div>
  );
}

// 登录注册面板的自验外壳：深色暖金背景 + 「欢迎」大字 + AuthPanel（模拟点击后的终态）。
function AuthPreview() {
  return (
    <div style={{
      position: "fixed", inset: 0, background: "#0b0806", overflow: "hidden",
      backgroundImage: "radial-gradient(900px 620px at 50% 28%, rgba(232,140,74,.2), transparent 62%)",
      display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 30,
    }}>
      <AuthPanel />
    </div>
  );
}

// 全站错误边界：任何渲染异常（结构化 detail 对象被塞进 JSX）不再整页白屏，给一屏人话 + 一键刷新。错误暗线上报厂商（
// reportError 失败吞掉，不影响兜底 UI）。
class RootErrorBoundary extends Component<{ children: ReactNode }, { broke: boolean; digest: string }> {
  state = { broke: false, digest: "" };
  static getDerivedStateFromError(err: unknown) {
    return { broke: true, digest: String((err as any)?.message || err).slice(0, 140) };
  }
  componentDidCatch(err: unknown) {
    // 只报去敏签名（错误类名+栈帧位置），不再把错误文字发出去（文字里可能带用户内容）
    try { reportCrash(err, (window as any).qkDesktop ? "desktop" : "fe"); } catch { /* 上报失败不影响兜底 */ }
    try { reportUiError("RootErrorBoundary", err); } catch { /* 同上 */ }
  }
  render() {
    if (!this.state.broke) return this.props.children;
    // 兜底页自带三语：崩溃后不依赖任何应用内 i18n 模块（可能正是它崩的），直接读 qk_lang 取静态文案
    let lang = "zh";
    try { lang = localStorage.getItem("qk_lang") || "zh"; } catch { /* ignore */ }
    const S = lang === "en" || (lang !== "zh" && lang !== "ms")   // 其它语言的兜底页用英文
      ? { title: "Something went wrong", body: "It's been logged automatically — your data is not affected. Click the button below to refresh and recover.", btn: "Refresh Page" }
      : lang === "ms"
        ? { title: "Halaman menghadapi sedikit masalah", body: "Telah direkodkan secara automatik dan data anda tidak terjejas. Klik butang di bawah untuk muat semula dan pulih.", btn: "Muat Semula" }
        : { title: "页面出了点小状况", body: "已自动记录，不影响您的数据。点下面按钮刷新即可恢复。", btn: "刷新页面" };
    return (
      <div style={{ position: "fixed", inset: 0, background: "#0b0806", color: "#f2ece4",
        display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 14,
        fontFamily: "'Hanken Grotesk', system-ui, sans-serif", textAlign: "center", padding: 24 }}>
        <div style={{ fontSize: 20, fontWeight: 600 }}>{S.title}</div>
        <div style={{ fontSize: 14, opacity: 0.75, maxWidth: 420 }}>{S.body}</div>
        <button onClick={() => {
          // 自愈：清掉易腐的界面缓存（翻译缓存）——绝不碰账号凭据与聊天记录
          try { localStorage.removeItem("qk_td_cache"); localStorage.removeItem("qk_td_en"); } catch { /* ignore */ }
          window.location.reload();
        }} style={{ marginTop: 8, padding: "10px 26px",
          borderRadius: 10, border: "1px solid rgba(255,255,255,.2)", background: "rgba(255,255,255,.08)",
          color: "#f2ece4", fontSize: 14, cursor: "pointer" }}>{S.btn}</button>
        {this.state.digest && (
          <div style={{ fontSize: 11, opacity: 0.4, maxWidth: 520, fontFamily: "monospace", wordBreak: "break-all" }}>
            {this.state.digest}
          </div>
        )}
      </div>
    );
  }
}

// 飞书自动配置引擎的判断桥（桌面端专属）：引擎找不到按钮/要判页面状态/报错归类 →主进程转到这里 → 拿着登录态调后端 Jev →
// 答复回主进程 → 引擎。界面只做转发；网页端无此桥=不执行。
try {
  const _d: any = (window as any).qkDesktop;
  if (_d?.onFeishuJudge && _d?.answerFeishuJudge) {
    _d.onFeishuJudge(async (req: any) => {
      let res: any = { ok: false };
      try { res = await api.rpaJudge(String(req?.kind || ""), req?.payload || {}); } catch { res = { ok: false }; }
      try { _d.answerFeishuJudge(req?.id, res); } catch { /* ignore */ }
    });
  }
} catch { /* 桥缺失=非桌面端 */ }

// 浏览器标签页标题跟随界面语言（index.html 里写死的是中文）；桌面版顺带告诉主进程（托盘菜单/更新弹窗/通知标题）
{ const _title = () => {
    try { document.title = t("Lucia · AI 中控"); } catch { /* ignore */ }
    try { (window as any).qkDesktop?.setLang?.(getLang()); } catch { /* 旧版桌面壳没有此接口 */ }
  }; _title(); onLang(_title); }

// 界面出错上报的初始位置：旧版外壳与手机版没有侧栏页名，报固定位置名；2.0 外壳进来后按当前页更新（LiquidApp 里 setUiPage）
try { setUiPage(_view === "mobile" ? "手机版" : _view === "home" ? "旧版界面" : ""); } catch { /* ignore */ }

// 公开演示版（npm run build:demo）：只挂 2.0 外壳 + 顶部横幅——不看网址参数（旧版 / 预览页 / 手机版 / 服务方后台入口都不进），
// 不挂会轮询后端的通知 / 更新 / 公告 / 断供层（反正没有后端）。正常构建 __PUBLIC_DEMO__ 恒 false → 只剩下面原来那棵树。
createRoot(document.getElementById("root")!).render(__PUBLIC_DEMO__ ? (
  <StrictMode>
    <RootErrorBoundary>
    <ConfirmHost />
    <ReauthHost />
    <PublicDemoBanner />
    <Suspense fallback={null}><LiquidApp /></Suspense>
    </RootErrorBoundary>
  </StrictMode>
) : (
  <StrictMode>
    <RootErrorBoundary>
    <UpdateBanner />
    <AnnouncementBanner />
    <TitleBar />
    <ConfirmHost />
    <ReauthHost />
    <SuspendGate />
    {(_view === "home" || _view === "v2") && <NotifyWatcher light={_view === "v2"} />}   {/* v2 默认壳原来没有任何通知轮询；v2 走紫韵浅色版（旧暖金压在 2.0 上像旧版残留） */}
    {_view === "home" && <TrendsPanel />}
    {_view === "intro" ? <Suspense fallback={null}><IntroPreview /></Suspense>
      : _view === "v2" ? <Suspense fallback={null}><LiquidApp /></Suspense>
      : _view === "auth" ? <AuthPreview />
      : _view === "deck" ? <DeckPreview />
      : _view === "chat" ? <ChatPreview />
      : _view === "detail" ? <DetailPreview />
      : _view === "mobile" ? <Suspense fallback={null}><MobileApp /></Suspense>
      : _view === "settings" ? (
        <div style={{ position: "fixed", inset: 0, background: "#0b0806" }}>
          <SettingsPanel initialTab={_q.includes("=help") ? "help" : _q.includes("=about") ? "about" : _q.includes("=general") ? "general" : "account"}
            account="boss@example.com" isDesktop onClose={() => {}} />
        </div>
      )
      : <ImmersiveHome />}
    </RootErrorBoundary>
  </StrictMode>
));
