// ============================================================
// 公开演示版（官网 demo 子域·npm run build:demo → dist-demo/）任何人打开网址直接进装满演示数据的工作台（老板视角），不
//   注册、不登录、不连任何后端。本文件只放演示版专用的两样界面：顶部细横幅（三语·跟随界面语言）+「演示版不可用」轻提示。
//   正常构建里所有调用点都包在 __PUBLIC_DEMO__ 里（恒 false）→ 本文件没人引用、整个被摇树删掉。断网闸在
//   publicDemoGuard.ts（必须最先求值，所以单独一个文件）。
// ============================================================
import { t, useLang } from "./i18n";

/** 横幅高度（px）：应用外框整体下移这么多，横幅不压住顶栏 */
const BANNER_H = 30;

/** 「预约演示」链接：构建变量 VITE_DEMO_BOOK_URL（vite.config.ts 校验过只收 http(s)·默认占位地址） */
export const DEMO_BOOK_URL: string = __DEMO_BOOK_URL__;

/** 演示版顶部细横幅：「演示数据 · 所有操作都不会保存」+ 右侧「预约演示」。外框下移靠一条样式（不改 LiquidApp 的外框代码）。 */
export function PublicDemoBanner() {
  useLang();   // 切换界面语言即时跟随
  return (
    <>
      <style>{`.qk-app-root{top:${BANNER_H}px !important}`}</style>
      <div role="note" data-qk-demo-banner style={{
        position: "fixed", top: 0, left: 0, right: 0, height: BANNER_H, zIndex: 50, boxSizing: "border-box",
        display: "flex", alignItems: "center", gap: 12, padding: "0 16px",
        background: "#f4f2fa", borderBottom: "1px solid #e7e4f0", color: "#5f5b70",
        fontFamily: '"Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif',
        fontSize: 12.5, lineHeight: 1, letterSpacing: 0.2,
      }}>
        <span style={{ flex: 1, minWidth: 0, textAlign: "center", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
          {t("演示数据 · 所有操作都不会保存")}
        </span>
        <a href={DEMO_BOOK_URL} target="_blank" rel="noopener noreferrer"
          style={{ flex: "0 0 auto", color: "#6d28d9", fontWeight: 600, textDecoration: "none", whiteSpace: "nowrap" }}>
          {t("预约演示")} →
        </a>
      </div>
    </>
  );
}

let _naTimer = 0;
/** 演示版里不提供的入口（登出 / 账户 / 改密码 / 二次验证 / 绑定账号…）点了只提示这一句，绝不出现假成功。命令式挂载：哪个组件都能直接调。 */
export function demoUnavailable(): void {
  try {
    let el = document.getElementById("qk-demo-na");
    if (!el) {
      el = document.createElement("div");
      el.id = "qk-demo-na";
      el.setAttribute("role", "status");
      Object.assign(el.style, {
        position: "fixed", top: `${BANNER_H + 14}px`, left: "50%", transform: "translateX(-50%)", zIndex: "9999",
        padding: "9px 16px", borderRadius: "10px", background: "#1f1d2b", color: "#fff", fontSize: "13px",
        boxShadow: "0 8px 24px rgba(20,16,40,.18)", pointerEvents: "none", transition: "opacity .2s ease", opacity: "0",
        fontFamily: '"Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif',
      } as Partial<CSSStyleDeclaration>);
      document.body.appendChild(el);
    }
    const box = el;
    box.textContent = t("演示版不可用");
    box.style.opacity = "1";
    window.clearTimeout(_naTimer);
    _naTimer = window.setTimeout(() => { box.style.opacity = "0"; }, 2200);
  } catch { /* 提示失败不影响页面 */ }
}
