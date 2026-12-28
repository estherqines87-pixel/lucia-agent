// 打开微信 / 企业微信 / 飞书（点「打开微信」浏览器弹「此站点正在尝试打开 Weixin」系统框，丑）。桌面端（Electron）：走主
// 进程 shell.openExternal（协议白名单）——装了就开，系统不会再弹浏览器询问框。网页端：微信/企业微信不再用 location.href
// 触发协议（那正是浏览器询问框的来源），改为弹一个小浮层说明「在手机里怎么用」；飞书用官方 https applink（新标签页·飞书
// 自己的落地页负责唤起），不碰自定义协议。确定性：只是打开/说明，不发对话、不调 AI（导航/查看类按钮绝不丢给 AI）。
import { t, tf, useLang } from "./i18n";
import { QsBtn, QsIcon, QsModal, QsX, mountOverlay } from "./SysUI";

export type ImKind = "weixin" | "wxwork" | "feishu" | "lark";
const FEISHU_APPLINK = "https://applink.feishu.cn/client/op/open";
const LARK_APPLINK = "https://applink.larksuite.com/client/op/open";   // 海外 Lark（FEISHU_DOMAIN=larksuite.com 的客户）
const SCHEME: Record<ImKind, string> = { weixin: "weixin://", wxwork: "wxwork://", feishu: FEISHU_APPLINK, lark: LARK_APPLINK };

// ── 海外四通道──
// 已接通：直接打开与本企业业务号/机器人的对话（官方 https 短链·手机/电脑装了 App 会自己唤起）；
// 未接通：打开该平台网页版。只用 https 链接（桌面端协议白名单不用放宽·网页端不触发浏览器协议询问框）。
export type OverseasKind = "whatsapp" | "messenger" | "instagram" | "telegram";
export const OVERSEAS: Array<[OverseasKind, string]> = [["whatsapp", "WhatsApp"], ["messenger", "Messenger"], ["instagram", "Instagram"], ["telegram", "Telegram"]];
const WEB_HOME: Record<OverseasKind, string> = {
  whatsapp: "https://web.whatsapp.com/", messenger: "https://www.messenger.com/",
  instagram: "https://www.instagram.com/direct/inbox/", telegram: "https://web.telegram.org/",
};
/** 通道连接（/api/dashboard/channels/connect 的 connection·只有公开字段）→ 对话直达链接；拿不到就回平台网页版。 */
export function overseasLink(kind: OverseasKind, conn: any): string {
  const a = (conn && conn.assets) || {};
  const user = (v: unknown) => { const x = String(v || "").replace(/^@/, ""); return /^[A-Za-z0-9_.]{1,64}$/.test(x) ? x : ""; };
  if (kind === "whatsapp") { const d = String((conn && conn.label) || "").replace(/\D/g, ""); if (d.length >= 7 && d.length <= 15) return `https://wa.me/${d}`; }
  if (kind === "messenger" && /^\d{5,25}$/.test(String(a.page_id || ""))) return `https://m.me/${a.page_id}`;
  if (kind === "instagram" && user(a.ig_username)) return `https://ig.me/m/${user(a.ig_username)}`;
  if (kind === "telegram" && user(a.username)) return `https://t.me/${user(a.username)}`;
  return WEB_HOME[kind];
}
/** 打开海外平台：桌面端交给系统（默认浏览器→已装 App 自动接管），网页端新标签页。 */
export function openOverseas(kind: OverseasKind, conn: any, notify?: (m: string) => void): void {
  const url = overseasLink(kind, conn), name = (OVERSEAS.find(([k]) => k === kind) || ["", kind])[1];
  const dk: any = (window as any).qkDesktop;
  try { if (dk?.openExternal) dk.openExternal(url); else window.open(url, "_blank", "noopener"); } catch { /* ignore */ }
  notify?.(tf("正在打开 {x}…", { x: name }));
}

export const isDesktopApp = (): boolean => {
  try { return !!(window as any).qkDesktop?.openExternal; } catch { return false; }
};

const GUIDE: Record<"weixin" | "wxwork", { title: string; lead: string; steps: string[]; icon: string }> = {
  weixin: {
    title: "在微信中使用 Lucia", icon: "wechat",
    lead: "在手机微信里找到 Lucia 助手即可直接对话，无需打开网页。",
    steps: ["打开手机微信", "在对话列表中找到「Lucia 助手」", "直接发送文字、语音、图片或文件，AI 团队即刻处理"],
  },
  wxwork: {
    title: "在企业微信中使用 Lucia", icon: "wecom",
    lead: "企业微信接通后，全员在工作台即可与 AI 团队对话。",
    steps: ["打开企业微信（手机或电脑）", "进入「工作台」，打开 Lucia 应用", "直接对话，与网页端数据同源"],
  },
};

function ImGuide({ kind, onClose }: { kind: "weixin" | "wxwork"; onClose: () => void }) {
  useLang();
  const g = GUIDE[kind];
  return (
    <QsModal onClose={onClose} width={420} label={t(g.title)}>
      <div className="qs-modal-hd">
        <span className="qs-glyph" style={{ width: 40, height: 40, borderRadius: 10 }}><QsIcon name={g.icon} size={20} /></span>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 16, fontWeight: 600, lineHeight: "22px" }}>{t(g.title)}</div>
          <div style={{ fontSize: 13.5, color: "var(--qs-ink3)", marginTop: 3, lineHeight: 1.55 }}>{t(g.lead)}</div>
        </div>
        <QsX onClick={onClose} />
      </div>
      <div className="qs-modal-bd" style={{ paddingBottom: 16 }}>
        <ol style={{ margin: 0, padding: 0, listStyle: "none", display: "flex", flexDirection: "column", gap: 10 }}>
          {g.steps.map((s, i) => (
            <li key={i} className="qs-in" style={{ display: "flex", gap: 10, alignItems: "flex-start", fontSize: 14, lineHeight: "22px", ["--i" as any]: i }}>
              <span style={{ width: 22, height: 22, borderRadius: "50%", background: "#f3f2f6", color: "var(--qs-ink2)", fontSize: 12, fontWeight: 600,
                display: "inline-flex", alignItems: "center", justifyContent: "center", flex: "0 0 auto" }}>{i + 1}</span>
              <span>{t(s)}</span>
            </li>
          ))}
        </ol>
        <div style={{ fontSize: 12.5, color: "var(--qs-ink3)", marginTop: 14, lineHeight: 1.6 }}>{t("使用 Lucia 桌面版时，可在电脑上一键直接打开客户端。")}</div>
      </div>
      <div className="qs-modal-ft" style={{ justifyContent: "flex-end" }}>
        <QsBtn kind="pri" onClick={onClose}>{t("知道了")}</QsBtn>
      </div>
    </QsModal>
  );
}

/** 打开 IM。notify=页面的轻提示（可选）。返回值：true=已交给系统打开；false=网页端弹了说明浮层。 */
export function openImApp(kind: ImKind, notify?: (m: string) => void): boolean {
  const dk: any = (window as any).qkDesktop;
  if (dk?.openExternal) {
    try { dk.openExternal(SCHEME[kind]); } catch { /* ignore */ }
    notify?.((kind === "lark" ? tf("正在打开 {x}…", { x: "Lark" }) : t(kind === "weixin" ? "正在打开微信…" : kind === "wxwork" ? "正在打开企业微信…" : "正在打开飞书…")) + t("（若无反应=本机未安装该应用）"));
    return true;
  }
  if (kind === "feishu" || kind === "lark") {
    try { window.open(SCHEME[kind], "_blank", "noopener"); } catch { /* ignore */ }
    notify?.(kind === "lark" ? tf("正在打开 {x}…", { x: "Lark" }) : t("正在打开飞书…"));
    return true;
  }
  mountOverlay((close) => <ImGuide kind={kind} onClose={close} />);
  return false;
}

// 开通/说明（确定性说明浮层·与 2.0 外壳原 infoModal 同一份文案：IM_SETUP 是唯一来源）
export type SetupKind = "wecom" | "wechat" | "workbuddy" | "kefu";
export const IM_SETUP: Record<SetupKind, { title: string; icon: string; rows: Array<[string, string]> }> = {
  wecom: { title: "企业微信接入 · 三步开通", icon: "wecom", rows: [
    ["第 1 步", "由企业微信管理员登录企微管理后台，创建一个自建应用（需要管理员权限）"],
    ["第 2 步", "把应用的对接凭证交给系统管理员或Lucia服务台完成配置——配置完成后本页「企业微信」状态自动点亮「已接通」"],
    ["第 3 步", "接通后全员在企业微信里即可直接对话 AI 团队，无需再装任何东西"],
    ["需要帮忙？", "联系Lucia服务台协助开通（工作日 9:00-21:00）"],
  ] },
  wechat: { title: "微信接入", icon: "wechat", rows: [
    ["它是什么", "在个人微信里直接与 AI 团队对话，随时下达任务、接收汇报"],
    ["怎么接入", "由安装同事在本机配置微信网关，配置完成后此处自动显示「已连接」"],
    ["需要帮忙？", "联系Lucia服务台协助开通（工作日 9:00-21:00）"],
  ] },
  workbuddy: { title: "WorkBuddy 秘书 · 手机随身指挥", icon: "workbuddy", rows: [
    ["它是什么", "手机/电脑上的私人秘书应用——接上后随时随地一句话指挥整个 AI 团队"],
    ["怎么接入", "让系统管理员在 WorkBuddy 里添加「Lucia秘书接入」（随交付提供的接入包，配一次即通）"],
    ["接通后怎么用", "直接对它说话：「让 Aria 出份报价单」「今天经营情况如何」——指令自动转给对应 AI 同事，团队的完成汇报和紧急提醒也会主动送到手机上"],
    ["需要帮忙？", "联系Lucia服务台协助接入（工作日 9:00-21:00）"],
  ] },
  kefu: { title: "对外网页客服", icon: "kefu", rows: [
    ["它是什么", "挂在贵司对外网址上的 AI 客服接待页——外部客户随时咨询，大单商机和敏感话题自动记台账并告警"],
    ["怎么打开", "对外客服页的公开地址在部署时配置。本机还没配置地址——请联系Lucia服务台开通，配好后这里点「查看」直接打开"],
  ] },
};
function SetupSheet({ kind, onClose }: { kind: SetupKind; onClose: () => void }) {
  useLang();
  const g = IM_SETUP[kind];
  return (
    <QsModal onClose={onClose} width={520} label={t(g.title)}>
      <div className="qs-modal-hd">
        <span className="qs-glyph" style={{ width: 40, height: 40, borderRadius: 10 }}><QsIcon name={g.icon} size={20} /></span>
        <div style={{ flex: 1, minWidth: 0, fontSize: 16, fontWeight: 600, lineHeight: "40px" }}>{t(g.title)}</div>
        <QsX onClick={onClose} />
      </div>
      <div className="qs-modal-bd" style={{ paddingBottom: 14 }}>
        {g.rows.map(([k, v], i) => (
          <div key={k} className="qs-row qs-in" style={{ ["--i" as any]: i, borderTop: i ? undefined : "none" }}>
            <span style={{ width: 92, flex: "0 0 auto", fontSize: 14, fontWeight: 600 }}>{t(k)}</span>
            <span style={{ flex: 1, minWidth: 0, fontSize: 14, color: "var(--qs-ink2)", lineHeight: 1.65 }}>{t(v)}</span>
          </div>
        ))}
      </div>
      <div className="qs-modal-ft" style={{ justifyContent: "flex-end" }}><QsBtn kind="pri" onClick={onClose}>{t("知道了")}</QsBtn></div>
    </QsModal>
  );
}
export function openImSetup(kind: SetupKind): void {
  mountOverlay((close) => <SetupSheet kind={kind} onClose={close} />);
}
