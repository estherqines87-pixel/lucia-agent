// 设置面板（对标 WorkBuddy/Claude）：左侧分类导航 + 右侧设置项。替代所有原生 alert，统一深色沉浸风格。外观/语言/字体/发
// 送键/通知/数据/服务器/帮助反馈/关于 全收这里。
import { useEffect, useState } from "react";
import { getApiBase, hasBackend, isLoggedIn, useMyRole } from "./api";
import CurrencySetting from "./CurrencySetting";   // E4-2 企业本币（老板可改·经理只读·员工不显示）

// 版本比较：a 比 b 新返回 >0（宽松 semver，缺位补 0，忽略前导 v）
import { uiConfirm } from "./confirm";
import { t, useLang, setLang, getLang } from "./i18n";
import { LANGS } from "./i18n_langs";   // 界面语言注册表
import { openOssLicenses } from "./OssLicenses";   // 开源许可（组件声明 / GPL 书面要约 / 商标声明）
import { useCommunity } from "./edition";
import { FEEDBACK_MAX, FEEDBACK_MSG, FEEDBACK_NOTE, FEEDBACK_PRIVACY, sendFeedback } from "./feedback";   // 意见反馈真的发到服务方（结果如实说）

const PANEL = "rgba(26,17,11,0.98)", SIDE = "rgba(0,0,0,0.22)";
const GOLD = "#e8b878", DIM = "#b29a82", INK = "#f3e6d4", LINE = "rgba(255,184,104,.14)";
const SANS = "'Hanken Grotesk', sans-serif", SERIF = "'Fraunces', serif";

const NAV = [
  ["account", "账户管理"],
  ["appearance", "外观"],
  ["general", "通用"],
  ["notify", "通知"],
  ["data", "数据与隐私"],
  ["server", "服务器"],
  ["help", "帮助与反馈"],
  ["about", "关于Lucia"],
] as const;

// 线性 SVG 图标（替代 emoji·跨系统一致·专业）
function NavIcon({ name, on }: { name: string; on: boolean }) {
  const c = { width: 17, height: 17, viewBox: "0 0 24 24", fill: "none", stroke: on ? "#e8b878" : "#b29a82",
    strokeWidth: 1.6, strokeLinecap: "round" as const, strokeLinejoin: "round" as const };
  switch (name) {
    case "account": return <svg {...c}><circle cx="12" cy="8" r="3.6" /><path d="M5 20a7 7 0 0 1 14 0" /></svg>;
    case "appearance": return <svg {...c}><circle cx="12" cy="12" r="9" /><circle cx="8.5" cy="9.5" r="1" /><circle cx="15.5" cy="9.5" r="1" /><circle cx="9" cy="15" r="1" /><path d="M12 3a9 9 0 0 0 0 18c1.5 0 2-1 2-2s-1-1.5-1-2.5 1-1.5 2.5-1.5H18a3 3 0 0 0 3-3 9 9 0 0 0-9-9Z" /></svg>;
    case "general": return <svg {...c}><circle cx="12" cy="12" r="3" /><path d="M12 2v3M12 19v3M5 5l2 2M17 17l2 2M2 12h3M19 12h3M5 19l2-2M17 7l2-2" /></svg>;
    case "notify": return <svg {...c}><path d="M6 9a6 6 0 0 1 12 0c0 5 2 6 2 6H4s2-1 2-6Z" /><path d="M10 19a2 2 0 0 0 4 0" /></svg>;
    case "data": return <svg {...c}><rect x="5" y="10.5" width="14" height="9.5" rx="2" /><path d="M8 10.5V7a4 4 0 0 1 8 0v3.5" /></svg>;
    case "server": return <svg {...c}><rect x="3.5" y="4.5" width="17" height="11" rx="1.6" /><path d="M8 20h8M12 15.5V20" /></svg>;
    case "help": return <svg {...c}><circle cx="12" cy="12" r="9" /><path d="M9.5 9.5a2.5 2.5 0 0 1 4.5 1.5c0 1.6-2 2-2 3.2" /><circle cx="12" cy="17" r="0.6" fill={on ? "#e8b878" : "#b29a82"} /></svg>;
    case "about": return <svg {...c}><path d="M12 3l2.2 5.6L20 9.3l-4 3.9 1 5.8L12 16.4 7 19l1-5.8-4-3.9 5.8-.7Z" /></svg>;
    default: return null;
  }
}

function Row({ label, sub, children }: any) {
  return (
    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 16, padding: "16px 2px", borderBottom: `1px solid ${LINE}` }}>
      <div style={{ minWidth: 0 }}>
        <div style={{ fontSize: 14, color: INK }}>{label}</div>
        {sub && <div style={{ fontSize: 11.5, color: DIM, marginTop: 4, lineHeight: 1.5 }}>{sub}</div>}
      </div>
      <div style={{ flex: "0 0 auto" }}>{children}</div>
    </div>
  );
}
function Toggle({ on, onChange }: any) {
  return (
    <div onClick={() => onChange(!on)} style={{ cursor: "pointer", width: 44, height: 24, borderRadius: 999, padding: 2,
      background: on ? `linear-gradient(135deg,#e0a458,${GOLD})` : "rgba(255,255,255,.12)", transition: "all .2s" }}>
      <div style={{ width: 20, height: 20, borderRadius: 999, background: "#fff", transform: on ? "translateX(20px)" : "none", transition: "transform .2s" }} />
    </div>
  );
}
function Sel({ value, onChange, options }: any) {
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)} style={{ fontSize: 13, fontFamily: SANS, color: INK,
      background: "rgba(255,255,255,.06)", border: `1px solid ${LINE}`, borderRadius: 8, padding: "6px 10px", outline: "none" }}>
      {options.map(([v, t]: any) => <option key={v} value={v} style={{ color: "#000" }}>{t}</option>)}
    </select>
  );
}
function Btn({ children, onClick, ghost }: any) {
  return <span onClick={onClick} style={{ cursor: "pointer", fontSize: 13, fontWeight: 600,
    color: ghost ? GOLD : "#3a1c08", background: ghost ? "transparent" : `linear-gradient(135deg,#ffd9a0,${GOLD})`,
    border: ghost ? `1px solid rgba(255,200,140,.3)` : "none", borderRadius: 999, padding: "7px 16px" }}>{children}</span>;
}

const ls = (k: string, d: string) => { try { return localStorage.getItem(k) || d; } catch { return d; } };
const setLs = (k: string, v: string) => { try { localStorage.setItem(k, v); } catch { /* ignore */ } };

// 整页缩放 = 字体大小因子 × 窗口宽度因子（自适应：小窗等比缩不挤、大窗略放不空）。
// 界面字号是 px，用整页 zoom 最稳、立即生效。字体改 / 窗口 resize(rAF 每帧·拖动实时跟手) / 启动 都调它。
let _lastZoom = "";
export function applyZoom() {
  let fontF = 1;
  try { fontF = ({ small: 0.9, default: 1, large: 1.12 } as any)[localStorage.getItem("qk_font") || "default"] || 1; } catch { /* ignore */ }
  // winF（窗口宽度因子）只在桌面应用生效：网页版手机/浏览器原生缩放会和它打架，
  // 网页版只用字体因子 fontF，响应式交给 CSS。
  const isDesktop = (() => { try { return !!(window as any).qkDesktop; } catch { return false; } })();
  let winF = 1;
  // 下限 1：只放大(大窗填满)不缩小——zoom<1 会把全屏粒子/界面等比缩小、露出底部黑边并让粒子偏移
  if (isDesktop) { try { winF = Math.min(1.12, Math.max(1, window.innerWidth / 1366)); } catch { /* ignore */ } }
  const z = String(+(fontF * winF).toFixed(3));
  if (z === _lastZoom) return;   // 值没变不碰 DOM
  _lastZoom = z;
  // 关键：zoom=1（正常视角·不放大不缩字体）时**移除** style.zoom，而不是设 "1"。
  // 设 zoom:"1" 会触发浏览器对全屏 Canvas/100vh 的渲染异常→底部黑边（这就是"放大没黑边、正常有、
  // 第一次没用 zoom 也没有"的根因）。只有真需要放大(大窗)/缩放(字体)时才设 zoom。
  try { (document.documentElement.style as any).zoom = z === "1" ? "" : z; } catch { /* ignore */ }
}

export default function SettingsPanel({ onClose, account, isDesktop, initialTab = "account", onChangePw, onBindFeishu, onFeishuSetup, onServerConfig, onLogout, onClearChats }: any) {
  useLang();
  const myRole = useMyRole();   // E4-2：「本币」一行只给老板（可改）/ 经理（只读）
  const curDemo = !hasBackend() || !isLoggedIn();
  const [tab, setTab] = useState<string>(initialTab);
  const [font, setFont] = useState(ls("qk_font", "default"));
  const [sendKey, setSendKey] = useState(ls("qk_send_key", "enter"));
  const [notify, setNotify] = useState(ls("qk_notify", "1") === "1");
  const [ver, setVer] = useState("网页版");
  const [upd, setUpd] = useState("");
  const [fb, setFb] = useState(false);       // 意见反馈弹层
  const [fbText, setFbText] = useState("");
  const [fbMsg, setFbMsg] = useState("");
  const [fbBusy, setFbBusy] = useState(false);   // 提交中再点不再重复发
  const community = useCommunity();          // 社区版没有服务方收反馈
  const [help, setHelp] = useState(false);   // 帮助文档（开箱即用流程）弹层

  useEffect(() => {
    if (isDesktop && (window as any).qkDesktop?.version) {
      (window as any).qkDesktop.version().then((v: string) => setVer("v" + v)).catch(() => {});
    }
  }, [isDesktop]);

  // 订阅桌面自动更新事件（下载进度/下载完成/出错），实时显示在「检查更新」行
  useEffect(() => {
    if (!isDesktop || !(window as any).qkDesktop?.onUpdate) return;
    const off = (window as any).qkDesktop.onUpdate((d: any) => {
      if (!d) return;
      if (d.status === "available") setUpd(`${t("发现新版本")} v${d.version} · ${t("正在自动下载…")}`);
      else if (d.status === "downloading") setUpd(`${t("下载新版本")} ${d.percent}%…`);
      else if (d.status === "downloaded") setUpd(`v${d.version} ${t("已下载 · 关闭应用即自动安装（或弹窗点「立即重启」）")}`);
      else if (d.status === "error") setUpd(t("更新出错，请稍后重试"));
    });
    return off;
  }, [isDesktop]);

  const checkUpdate = async () => {
    setUpd(t("检查中…"));
    if (!isDesktop) { setUpd(t("网页版刷新即最新")); return; }   // 网页端硬刷新即最新，无需检查
    try {
      // 真自动更新：electron-updater 联网查 /updates/latest.yml；查到新版会自动开始下载，
      // 之后走 onUpdate 事件流（下载进度→下载完成弹窗一键重启安装）。
      const r: any = await (window as any).qkDesktop?.checkUpdate?.();
      if (!r) { setUpd(t("暂时无法检查，请稍后重试")); return; }
      if (r.dev) { setUpd(t("开发模式不检查更新")); return; }
      if (r.error) { setUpd(t("暂时无法检查，请稍后重试")); return; }
      // macOS 未签名 → 手动通道：给下载链接（浏览器下 dmg/zip 拖进应用程序替换）
      if (r.manual && r.hasUpdate && r.url) {
        setUpd(`${t("发现新版本")} v${r.latest} · ${t("已打开下载页，下载后拖进「应用程序」替换")}`);
        (window as any).qkDesktop?.openExternal?.(r.url);
        return;
      }
      if (r.hasUpdate) setUpd(`${t("发现新版本")} v${r.latest} · ${t("正在自动下载…")}`);
      else setUpd(`${t("已是最新版本")}（v${r.current}）`);
    } catch { setUpd(t("暂时无法检查，请向服务商确认")); }
  };
  const submitFb = async () => {
    if (fbBusy) return;
    if (!fbText.trim()) { setFbMsg(t("请先描述你的问题或建议")); return; }
    // 不再回落到发邮件（界面里不留任何个人邮箱）——没连后端 / 没登录时与 2.0 设置页同一个口径，由 sendFeedback 如实回结果
    setFbMsg(t("提交中…"));
    setFbBusy(true);
    // （A）：私有化客户机也真的发到 Lucia 服务方；发不出去存本机、后台自动重发——结果如实写在弹层里
    try {
      const k = await sendFeedback(fbText);
      setFbMsg(t(FEEDBACK_MSG[k]));
      if (k !== "fail" && k !== "limited") setFbText("");
    } finally { setFbBusy(false); }
  };

  return (
    <div onClick={onClose} style={{ position: "fixed", inset: 0, zIndex: 40, display: "flex", alignItems: "center", justifyContent: "center",
      padding: 24, pointerEvents: "auto", background: "rgba(8,5,3,0.62)", backdropFilter: "blur(10px)", WebkitBackdropFilter: "blur(10px)", fontFamily: SANS }}>
      <div onClick={(e) => e.stopPropagation()} style={{ display: "flex", width: "min(860px,94vw)", height: "min(600px,88vh)",
        background: PANEL, backdropFilter: "blur(28px)", WebkitBackdropFilter: "blur(28px)",
        border: "1px solid rgba(255,184,104,.22)", borderRadius: 20, overflow: "hidden", boxShadow: "0 40px 100px rgba(0,0,0,.6)" }}>

        {/* 左导航 */}
        <div style={{ width: 176, flex: "0 0 auto", background: SIDE, padding: "20px 12px", overflowY: "auto" }}>
          <div style={{ fontFamily: SERIF, fontSize: 16, fontWeight: 600, color: INK, padding: "2px 10px 16px" }}>{t("设置")}</div>
          {NAV.filter(([k]) => k !== "server" || isDesktop).map(([k, label]) => (
            <div key={k} onClick={() => setTab(k)} style={{ display: "flex", alignItems: "center", gap: 11, fontSize: 13.5, cursor: "pointer",
              color: tab === k ? "#fff" : DIM, background: tab === k ? "rgba(255,184,104,.14)" : "transparent",
              borderRadius: 10, padding: "10px 12px", marginBottom: 2 }}>
              <NavIcon name={k} on={tab === k} />{t(label)}
            </div>
          ))}
        </div>

        {/* 右内容 */}
        <div style={{ flex: 1, minWidth: 0, padding: "22px 28px", overflowY: "auto", position: "relative" }}>
          <span onClick={onClose} style={{ position: "absolute", top: 18, right: 22, cursor: "pointer", fontSize: 18, color: DIM }}>✕</span>
          <div style={{ fontFamily: SERIF, fontSize: 21, fontWeight: 600, color: INK, marginBottom: 14 }}>
            {t(NAV.find(([k]) => k === tab)?.[1] ?? "")}
          </div>

          {tab === "account" && (<>
            <Row label={t("当前账号")} sub={account || t("未登录")}>{null}</Row>
            <Row label={t("修改密码")}><Btn ghost onClick={() => { onClose(); onChangePw?.(); }}>{t("修改")}</Btn></Row>
            <Row label={t("绑定飞书")} sub={t("把飞书身份和账号绑定，@ AI 同事派活认得你")}><Btn ghost onClick={() => { onClose(); onBindFeishu?.(); }}>{t("去绑定")}</Btn></Row>
            <Row label={t("接入飞书（企业）")} sub={t("配置助手：把 AI 同事接进公司飞书 · 已装好的也能随时补接")}><Btn ghost onClick={() => { onClose(); onFeishuSetup?.(); }}>{t("打开")}</Btn></Row>
            <div style={{ marginTop: 20 }}><Btn ghost onClick={() => { onClose(); onLogout?.(); }}>{t("退出登录")}</Btn></div>
          </>)}

          {tab === "appearance" && (<>
            <Row label={t("主题")} sub={t("当前为「深色沉浸」—— 配合粒子与光效设计")}>
              <span style={{ fontSize: 13, opacity: .75 }}>{t("深色沉浸")} · {t("浅色主题筹备中")}</span>
            </Row>
            <Row label={t("字体大小")} sub={t("即时生效（整体界面缩放）")}>
              <Sel value={font} onChange={(v: string) => { setFont(v); setLs("qk_font", v); applyZoom(); }}
                options={[["small", t("小")], ["default", t("默认")], ["large", t("大")]]} />
            </Row>
          </>)}

          {tab === "general" && (<>
            <Row label={t("显示语言")} sub={t("即时切换界面语言")}>
              <Sel value={getLang()} onChange={(v: string) => setLang(v)} options={LANGS.map((l) => [l.code, l.code === "zh" ? "中文（简体）" : l.native] as [string, string])} />
            </Row>
            {(curDemo || myRole === "boss" || myRole === "manager") && (
              <Row label={t("本币")} sub={t("界面金额用哪种货币的符号和写法 · 只换显示，不换算金额")}>
                <CurrencySetting demo={curDemo} muted={DIM} selStyle={{ background: "rgba(255,255,255,.06)", border: `1px solid ${LINE}`, color: INK }} />
              </Row>
            )}
            <Row label={t("发送消息")} sub={t("聊天框里用哪个键发送")}>
              <Sel value={sendKey} onChange={(v: string) => { setSendKey(v); setLs("qk_send_key", v); }} options={[["enter", "Enter"], ["ctrl_enter", "Ctrl + Enter"]]} />
            </Row>
          </>)}

          {tab === "notify" && (<>
            <Row label={t("桌面通知")} sub={isDesktop ? t("AI 主动推送（出图完成 / 紧急阻塞）弹系统通知") : t("桌面应用里可开启系统通知")}>
              <Toggle on={notify} onChange={(v: boolean) => { setNotify(v); setLs("qk_notify", v ? "1" : "0"); }} />
            </Row>
          </>)}

          {tab === "data" && (<>
            <Row label={t("清除本地对话")} sub={t("只清这台设备上的记录；系统里的历史会话不受影响（可在「管理监控 · 历史会话」找回）")}>
              <Btn ghost onClick={async () => { if (await uiConfirm(t("清除本机上的对话记录？\n系统里的历史不受影响。"))) { onClearChats?.(); setFbMsg(""); } }}>{t("清除")}</Btn>
            </Row>
            <Row label={t("历史会话")} sub={t("所有对话永久存在系统里、换设备可查；本机只留一份便于秒开")}>{null}</Row>
          </>)}

          {tab === "server" && isDesktop && (<>
            <Row label={t("服务器地址")} sub={getApiBase() || t("未配置")}>
              <Btn ghost onClick={() => { onClose(); onServerConfig?.(); }}>{t("修改")}</Btn>
            </Row>
            <div style={{ fontSize: 11.5, color: DIM, marginTop: 12, lineHeight: 1.7 }}>{t("「服务器地址」= 你公司专属那台后台实例的网址（系统跑在你自己的机器上，数据不出公司）。桌面应用靠它连到你的 AI 团队。这个地址由 Lucia 在为你部署时提供，填一次就自动记住，一般不用改。")}</div>
          </>)}

          {tab === "help" && (<>
            <Row label={t("帮助文档")} sub={t("开箱即用流程 · 常见问题")}><Btn ghost onClick={() => setHelp(true)}>{t("查看")}</Btn></Row>
            {!community && <Row label={t("意见反馈")} sub={t("遇到问题或有建议，发给 Lucia 服务方")}><Btn ghost onClick={() => { setFb(true); setFbMsg(""); }}>{t("反馈")}</Btn></Row>}
          </>)}

          {tab === "about" && (<>
            <div style={{ textAlign: "center", padding: "20px 0 8px" }}>
              <div style={{ fontFamily: SERIF, fontSize: 26, fontWeight: 700, color: INK, letterSpacing: 3 }}>{t("Lucia")}</div>
              <div style={{ fontSize: 12.5, color: DIM, marginTop: 6 }}>{t("AI 中控 · 企业 AI 协作中枢")}</div>
              <div style={{ fontSize: 12, color: GOLD, marginTop: 10 }}>{t(ver)}</div>
            </div>
            <Row label={t("检查更新")} sub={upd || (isDesktop ? t("看看有没有新版本") : t("网页版自动更新"))}><Btn ghost onClick={checkUpdate}>{t("检查")}</Btn></Row>
            <Row label={t("开源许可")} sub={t("组件声明 · 源码获取 · 商标声明")}><Btn ghost onClick={() => openOssLicenses()}>{t("查看")}</Btn></Row>
            <div style={{ fontSize: 11, color: DIM, textAlign: "center", marginTop: 24 }}>{t("© 2026 Lucia · 保留所有权利")}</div>
          </>)}
        </div>
      </div>

      {/* 意见反馈弹层 */}
      {fb && (
        <div onClick={(e) => { e.stopPropagation(); }} style={{ position: "fixed", inset: 0, zIndex: 50, display: "flex", alignItems: "center", justifyContent: "center", background: "rgba(8,5,3,0.5)" }}>
          <div style={{ width: "min(460px,92vw)", background: PANEL, border: "1px solid rgba(255,184,104,.22)", borderRadius: 16, padding: "22px 24px" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
              <span style={{ fontSize: 16, fontWeight: 600, color: INK }}>{t("意见反馈")}</span>
              <span onClick={() => setFb(false)} style={{ cursor: "pointer", color: DIM, fontSize: 17 }}>✕</span>
            </div>
            <textarea value={fbText} onChange={(e) => setFbText(e.target.value)} placeholder={t("描述你遇到的问题或建议…")} maxLength={FEEDBACK_MAX}
              style={{ width: "100%", height: 120, boxSizing: "border-box", resize: "none", padding: "12px 14px", borderRadius: 12, fontSize: 13.5, fontFamily: SANS,
                border: `1px solid ${LINE}`, background: "rgba(255,255,255,.05)", color: INK, outline: "none" }} />
            <div style={{ fontSize: 11.5, color: "#e8b878", lineHeight: 1.6, marginTop: 8 }}>{t(FEEDBACK_PRIVACY)}</div>
            <div style={{ fontSize: 11.5, color: DIM, lineHeight: 1.6, marginTop: 2 }}>{t(FEEDBACK_NOTE)}</div>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 12 }}>
              <span style={{ fontSize: 11, color: fbMsg ? "#e8b878" : DIM }}>{fbMsg || `${fbText.length}/${FEEDBACK_MAX}`}</span>
              <span style={{ opacity: fbBusy ? 0.55 : 1, pointerEvents: fbBusy ? "none" : undefined }}><Btn onClick={submitFb}>{t("提交")}</Btn></span>
            </div>
          </div>
        </div>
      )}

      {/* 帮助文档：开箱即用流程（内置·离线可看） */}
      {help && (
        <div onClick={(e) => { e.stopPropagation(); setHelp(false); }} style={{ position: "fixed", inset: 0, zIndex: 50, display: "flex", alignItems: "center", justifyContent: "center", background: "rgba(8,5,3,0.5)", padding: 24 }}>
          <div onClick={(e) => e.stopPropagation()} style={{ width: "min(520px,94vw)", maxHeight: "82vh", overflowY: "auto", background: PANEL, border: "1px solid rgba(255,184,104,.22)", borderRadius: 16, padding: "22px 26px" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
              <span style={{ fontSize: 16, fontWeight: 600, color: INK }}>{t("开箱即用流程")}</span>
              <span onClick={() => setHelp(false)} style={{ cursor: "pointer", color: DIM, fontSize: 17 }}>✕</span>
            </div>
            <div style={{ fontSize: 13, color: INK, lineHeight: 1.85 }}>
              {[
                t("① 打开应用 → 填「服务器地址」（Lucia 部署时给你的专属网址），只填一次。"),
                t("② 注册 / 登录：老板用邀请码建企业，员工凭企业邀请码加入、等老板审批。"),
                t("③ 到「我的积分」输入激活码（CDK）激活 → 各位 AI 同事上线，秘书 Esther 会出来引导。"),
                t("④ 上传贵司知识库资料（产品/资质/话术等文件直接传，多文件可打包成 zip 一次传），上传后有入库明细报告，「知识库自测」可随时验证 AI 问不问得出来。"),
                t("⑤ 直接对话交办：说一句就办（报价/客户跟进/经营报表/合同…）；也能发文件、图片、语音。"),
                t("⑥ 接飞书（可选）：「飞书接入配置助手」里点「⚡ 一键自动配置」（桌面应用专属；网页端按助手里的手动步骤走），系统自动建好 6 位 AI 同事的飞书应用（只有粘贴权限码/事件名两小步按提示动手），保存凭证后自动建台账、自动拉 AI 团队群。"),
                t("⑦ 之后在飞书群里 @ 谁谁办事，不用 @ 按话题也会有人接；桌面端与飞书随时并用。"),
              ].map((s, i) => (
                <div key={i} style={{ marginBottom: 8 }}>{s}</div>
              ))}
              <div style={{ fontSize: 11.5, color: DIM, marginTop: 12, borderTop: `1px solid ${LINE}`, paddingTop: 10 }}>
                {t("系统跑在你公司自己的机器上、数据不出门。遇到问题点「意见反馈」发给 Lucia 服务方。")}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
