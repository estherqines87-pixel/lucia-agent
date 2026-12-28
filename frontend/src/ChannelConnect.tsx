// 海外消息渠道连接向导
//
// 用法（系统状态 / 系统上线页的渠道卡）：
//   import { openChannelConnect } from "./ChannelConnect";
//   <button onClick={() => openChannelConnect("whatsapp", { onChange: reload })}>连接</button>
// openChannelConnect 自己挂一个根节点、关闭即卸载——调用方不需要放任何宿主组件。
// 也可以声明式用 <ChannelConnectModal channel=… onClose=… />。
//
// 流程：说明一步 →「用 Facebook 继续」（Meta 官方授权页在新窗口/系统浏览器里打开）/ Telegram 粘贴令牌 →
// 进度 → （Messenger/Instagram 多个主页时选一个）→ 连通自检逐项出结果 → 完成；失败时显示诊断出的人话原因
// 与下一步按钮。旧的「手动填写」路径折叠在「高级」里。不对 Meta 后台做任何自动点击（平台条款禁止）。
//
// 发布渠道：同一套向导结构给 Facebook 主页 / Instagram / Threads 自动发布用——import { openPublishConnect } from
//   "./ChannelConnect"; openPublishConnect("facebook", { onChange: reload, demo, autoCheck })与消息渠道分开登记（后端
//   /api/dashboard/channels/publish/*）；Threads 走 Threads 自己的官方授权（黑色「用 Threads 继续」）；没有「手动填写」；
//   autoCheck=打开即做一次连通检查（内容中心「检查连接」）；demo=演示模式本地模拟一遍，不发请求、不开窗口。TikTok 同一
//   套向导——TikTok 自己的官方授权（黑色「用 TikTok 继续」）、授权的就是一个账号（没有选主页这一步）；说明一步与已连接页
//   都写明后端给的两句话：首期不支持美国地区账号（note）、素材一律经服务商中心临时中转（media_note）。TikTok 的访问令牌
//   只有 1 天、用前自动续，「授权到期」显示刷新令牌那一年（assets.refresh_expires_at）。YouTube 同一套向导——Google 官方
//   授权（「用 Google 继续」按 Google 登录按钮品牌规范：浅色主题白底 #FFFFFF、1px #747775 描边、文字 #1F1F1F、标准四色
//   G 标志·不改颜色；YouTube 红只用在频道图标上）、一次授权一个频道（没有选主页这一步）；授权页一律在系统浏览器 / 新窗
//   口打开（Google 禁止在应用内嵌浏览器里授权）；说明一步与已连接页显示后端给的说明（只发确认过的视频 / 本机直传 / 每日
//   名额全体共用 / 审核前只能不公开·私享）；Google 刷新令牌没有固定到期日 → 不显示「授权到期」。
//
// 视觉：减法标准（白底一层卡片·紫色只给主按钮·次要按钮描边）+ 动效（步骤淡入位移 240ms·弹窗
// 0.96→1·蓝紫粉细光环只在「正在连接/正在检查」时出现·检查项骨架闪光后逐项弹出·完成一次轻动效·只动
// transform/opacity·尊重 prefers-reduced-motion）。「用 Facebook 继续」按 Meta 品牌规范用 Facebook 蓝。
import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { api } from "./api";
import { getLang, t, td, useLang } from "./i18n";
import { copyText } from "./copyText";   // 复制统一 await
import { uiConfirm } from "./confirm";
import { DEMO_PUBLISH } from "./systemReport";
import { canGoIsolation, goIsolationTab } from "./isoNav";   // 接通后还在试运行 → 接入成功页写明 + 直达「渠道试运行」

// 国内平台：B站 / 快手 = 官方授权窗口（与 TikTok 同一套：授权的就是一个账号·没有选主页）；微信公众号 / 企业微信客户朋友
// 圈 = 本机设置页（没有授权窗口）：公众号填客户自己的 AppID / AppSecret（先向微信核对才存·只存本机），企业微信打开「用
// 企业微信发客户朋友圈」+ 可选发表成员 / 客户标签。断开时如实说明这几家没有给第三方的撤销接口。
export type ChannelKey = "whatsapp" | "messenger" | "instagram" | "telegram";
export type PublishKey = "facebook" | "instagram" | "threads" | "tiktok" | "youtube" | "bilibili" | "kuaishou" | "wechat_mp" | "wecom_moments";
type Mode = "dm" | "pub";                                 // dm=消息渠道（私信）/ pub=发布渠道（自动发帖）
type GlyphKey = ChannelKey | "facebook" | "threads" | "tiktok" | "youtube" | "bilibili" | "kuaishou" | "wechat_mp" | "wecom_moments";
const FORM_KEYS = new Set(["wechat_mp", "wecom_moments"]);   // 本机设置页（不经授权窗口）

const FONT = '"Inter", -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif';
const C = {
  ink: "#18171d", ink2: "#55535f", ink3: "#8d8a99", line: "#f2f0f6", bd: "#ebe9f1",
  acc: "#6d28d9", obd: "#d9d5e3", obtn: "#2a2733", ok: "#15803d", warn: "#c2410c", fb: "#1877F2",
};
const EASE = "cubic-bezier(.2,.8,.2,1)";

const NAMES: Record<ChannelKey, string> = {
  whatsapp: "WhatsApp", messenger: "Facebook Messenger", instagram: "Instagram", telegram: "Telegram",
};
const BRAND: Record<GlyphKey, string> = {
  whatsapp: "#25D366", messenger: "#0866FF", instagram: "#D62976", telegram: "#229ED9", facebook: "#0866FF", threads: "#000000", tiktok: "#000000",
  youtube: "#FF0000",
  bilibili: "#00AEEC", kuaishou: "#FF4906", wechat_mp: "#07C160", wecom_moments: "#0082EF",
};
const NEEDS: Record<ChannelKey, string[]> = {
  whatsapp: ["Facebook 账号（企业的管理员）", "一个能接收短信或电话验证码的手机号", "客户发来的消息由 AI 客服回复，需要时可转人工"],
  messenger: ["Facebook 主页的管理员账号", "客户在主页发来的私信由 AI 客服回复"],
  instagram: ["Instagram 专业账号，并已关联 Facebook 主页", "在 Instagram「设置 → 消息 → 已连接的工具」打开「允许访问消息」"],
  telegram: ["在 Telegram 里找 @BotFather，发送 /newbot 创建机器人", "把它回复的令牌（形如 123456789:AA…）粘贴到下面"],
};
const DONE_HINT: Record<ChannelKey, string> = {
  whatsapp: "客户发来的 WhatsApp 消息会由 AI 客服回复。首次对话会先说明自己是 AI 助手。",
  messenger: "主页收到的私信会由 AI 客服回复。首次对话会先说明自己是 AI 助手。",
  instagram: "Instagram 私信会由 AI 客服回复。如果收不到私信，请确认「允许访问消息」已打开。",
  telegram: "在 Telegram 里给机器人发一条消息试试。团队成员发送「绑定 认领码」即可用自己的身份派活。",
};
// 发布渠道（自动发帖）：名称 / 需要准备什么 / 完成后的一句说明
const PUB_NAMES: Record<PublishKey, string> = { facebook: "Facebook 主页", instagram: "Instagram", threads: "Threads", tiktok: "TikTok",
  youtube: "YouTube", bilibili: "B站", kuaishou: "快手", wechat_mp: "微信公众号", wecom_moments: "企业微信客户朋友圈" };
const PUB_NEEDS: Record<PublishKey, string[]> = {
  facebook: ["Facebook 主页的管理员账号，并有发帖权限", "只有老板在内容中心确认过的内容才会自动发出"],
  instagram: ["Instagram 专业账号，并已关联 Facebook 主页", "只有老板在内容中心确认过的内容才会自动发出"],
  threads: ["Threads 账号（建议用企业的公开账号）", "只有老板在内容中心确认过的内容才会自动发出"],
  tiktok: ["TikTok 账号（建议用企业的公开账号）", "每条内容发出前，老板都要在内容中心预览里确认发布选项并同意 TikTok 的发布声明"],
  youtube: ["管理这个 YouTube 频道的 Google 账号（频道属于品牌账号时，授权时选对应的频道）",
    "每条视频发出前，老板都要在内容中心预览里选好隐私设置、是否面向儿童、AI 合成内容披露，并确认符合 YouTube 社区准则"],
  bilibili: ["B站账号（建议用企业的官方账号），由账号主人本人授权", "每条视频投稿前，老板都要在内容中心预览里确认分区和「自制 / 转载」并同意投稿声明"],
  kuaishou: ["快手账号（建议用企业的官方账号）", "只有老板在内容中心确认过的视频才会自动发出"],
  wechat_mp: ["企业主体、已完成微信认证的公众号", "公众号的 AppID 和 AppSecret（微信公众平台「设置与开发 → 开发接口管理 → 基本配置」）",
    "在同一页把本机的公网 IP 加进「IP 白名单」"],
  wecom_moments: ["本机已接入企业微信", "企业微信管理员把本应用加进「客户与上下游 → 客户联系 → API」的可调用应用",
    "发表任务会推给成员，成员在企业微信里确认后才发出"],
};
const PUB_DONE_HINT = "老板在内容中心确认发布后，内容会自动发到这个账号；没有确认的内容不会发出。";
const MOMENTS_DONE_HINT = "老板在内容中心确认发布后，发表任务会推给企业微信成员，成员确认后才发到客户朋友圈。";
const ACTION: Record<string, string> = {
  reauth: "重新授权", retry: "重试", meta_settings: "打开 Meta 商务设置", wa_manager: "打开 WhatsApp 管理器",
  ig_settings: "已设置好，重新授权", manual: "改用手动填写", support: "改用手动填写",
};
const LINKS: Record<string, string> = {
  meta_settings: "https://business.facebook.com/settings",
  wa_manager: "https://business.facebook.com/wa/manage/home/",
};

type Diag = { kind: string; title: string; next: string; action: string; code?: string; step?: string };
type Check = { key: string; label: string; ok: boolean | null; detail?: string };
type Conn = { method?: string; label?: string; connected_at?: number; status?: string; expires_at?: number;
  assets?: { refresh_expires_at?: number; [k: string]: unknown };
  last_check?: { at?: number; ok?: boolean; kind?: string } } | null;
type Option = { key: string; name: string; method: "facebook" | "token" | "threads" | "tiktok" | "youtube" | "bilibili" | "kuaishou" | "credentials" | "wecom"; available: boolean;
  unavailable_reason: string; coming_soon?: boolean; connection: Conn;
  note?: string; media_note?: string;     // TikTok：首期不支持美国地区账号 / 素材一律经服务商中心临时中转
  quota_note?: string; public_note?: string };   // YouTube：每日名额全体共用 / 审核前只能不公开·私享
type Page = { id: string; name: string; instagram: { username: string } | null };
type Phase = "loading" | "intro" | "authorizing" | "choose" | "checking" | "done" | "failed" | "connected";

// ── 接口（消息渠道 / 发布渠道 两套端点·同一种返回形状）────────────────────────────────
type Ops = {
  options: () => Promise<Option[]>;
  start: (k: string, lang: string) => Promise<any>;
  progress: (k: string, session: string) => Promise<any>;
  choose: (k: string, session: string, page: string) => Promise<any>;
  selftest: (k: string, repair: boolean) => Promise<any>;
  disconnect: (k: string) => Promise<any>;
  // 本机设置页（只有发布渠道有）：公众号凭证 / 企业微信客户朋友圈设置——返回与授权完成同形 {status, connection, checks, diagnosis}
  saveCreds?: (appId: string, secret: string) => Promise<any>;
  saveMoments?: (users: string[], tags: string[]) => Promise<any>;
};
const DM_OPS: Ops = {
  options: async () => ((await api.channelConnectOptions())?.channels || []) as Option[],
  start: (k, lang) => api.channelConnectStart(k, lang),
  progress: (k, s) => api.channelConnectProgress(k, s),
  choose: (k, s, p) => api.channelConnectChoose(k, s, p),
  selftest: (k, repair) => api.channelSelftest(k, repair),
  disconnect: (k) => api.channelDisconnect(k),
};
const PUB_OPS: Ops = {
  options: async () => ((await api.publishConnectOptions())?.platforms || []) as Option[],
  start: (k, lang) => api.publishConnectStart(k, lang),
  progress: (k, s) => api.publishConnectProgress(k, s),
  choose: (k, s, p) => api.publishConnectChoose(k, s, p),
  selftest: (k) => api.publishSelftest(k),
  disconnect: (k) => api.publishDisconnect(k),
  saveCreds: (a, s) => api.publishWechatCredentials(a, s),
  saveMoments: (u, tg) => api.publishMomentsSettings(u, tg),
};
// 演示模式（没连后端）：发布渠道本地模拟一遍（授权→选主页→逐项检查→完成/断开），不发任何请求、不打开任何窗口
let _demoPub: any[] | null = null;
let _demoPoll = 0;
const demoPub = (): any[] => (_demoPub ||= JSON.parse(JSON.stringify(DEMO_PUBLISH.platforms)));
const DEMO_PAGES: Page[] = [
  { id: "100000000000001", name: "Demo Store", instagram: { username: "demo.store" } },
  { id: "100000000000002", name: "Demo Studio", instagram: { username: "demo.studio" } },
];
const demoChecks = (k: string, who: string): Check[] => (k === "facebook"
  ? [{ key: "token", label: "授权有效", ok: true, detail: who }, { key: "tasks", label: "发帖权限", ok: true }]
  : k === "tiktok"   // 与后端 _tiktok_selftest 同四项
    ? [{ key: "token", label: "授权有效", ok: true, detail: who }, { key: "tasks", label: "发帖权限", ok: true },
      { key: "settings", label: "账号发帖设置", ok: true }, { key: "media", label: "图片和视频的公网地址", ok: true, detail: "经服务商中心临时中转" }]
    : k === "youtube"   // 与后端 _youtube_selftest 同三项（今日发布名额 = 还能发几条 / 本企业保底份额）
    ? [{ key: "token", label: "授权有效", ok: true, detail: who }, { key: "tasks", label: "发帖权限", ok: true },
      { key: "quota", label: "今日发布名额", ok: true, detail: "4/10" }]
    : k === "bilibili" || k === "kuaishou"   // 与后端 _bilibili_selftest / _kuaishou_selftest 同两项
      ? [{ key: "token", label: "授权有效", ok: true, detail: who }, { key: "tasks", label: "发帖权限", ok: true }]
      : k === "wechat_mp"                    // 与后端 publish_wechat_mp.selftest 同两项
        ? [{ key: "token", label: "开发者凭证有效", ok: true }, { key: "tasks", label: "接口发布权限", ok: true }]
        : k === "wecom_moments"              // 与后端 publish_wecom_moments.selftest 同三项
          ? [{ key: "wecom", label: "本机已接入企业微信", ok: true }, { key: "token", label: "调用凭证有效", ok: true },
            { key: "tasks", label: "客户联系接口权限", ok: true }]
          : [{ key: "token", label: "授权有效", ok: true, detail: who }, { key: "quota", label: "今日发布额度", ok: true, detail: "3/25" },
            { key: "media", label: "图片和视频的公网地址", ok: true, detail: "本机公网地址" }]);
const DEMO_METHOD: Record<string, string> = { threads: "threads", tiktok: "tiktok", bilibili: "bilibili", kuaishou: "kuaishou",
  wechat_mp: "credentials", wecom_moments: "wecom" };
const demoDone = (k: string, page?: Page, extra: { label?: string; assets?: Record<string, unknown> } = {}) => {
  const p = demoPub().find((x) => x.key === k);
  const now = Math.floor(Date.now() / 1000);
  const label = extra.label ?? (k === "threads" || k === "tiktok" ? "@demo.store" : k === "instagram" ? `@${page?.instagram?.username || "demo.store"}`
    : k === "youtube" ? "Demo Store" : FORM_KEYS.has(k) ? "" : (page?.name || "Demo Store"));
  if (p) p.connection = k === "tiktok"
    ? { method: "tiktok", label, connected_at: now, expires_at: now + 86400, status: "ok", assets: { refresh_expires_at: now + 365 * 86400 },
      last_check: { at: now, ok: true, kind: "" } }
    : k === "youtube"
    ? { method: "youtube", label, connected_at: now, expires_at: now + 3600, status: "ok",
      assets: { channel_title: label, custom_url: "@demostore" }, last_check: { at: now, ok: true, kind: "" } }
    : { method: DEMO_METHOD[k] || "facebook", label, connected_at: now, expires_at: FORM_KEYS.has(k) ? 0 : now + 60 * 86400, status: "ok",
      ...(extra.assets ? { assets: extra.assets } : {}), last_check: { at: now, ok: true, kind: "" } };
  return { status: "done", channel: k, connection: p?.connection || null, checks: demoChecks(k, label), diagnosis: null };
};
const DEMO_PUB_OPS: Ops = {
  options: async () => demoPub(),
  start: async () => { _demoPoll = 0; return { session: "demo-session-000000", launch_url: "", expires_in: 900 }; },
  saveCreds: async (a) => demoDone("wechat_mp", undefined, { label: `AppID ${a.slice(0, 4)}…${a.slice(-4)}` }),
  saveMoments: async (u, tg) => demoDone("wecom_moments", undefined, { assets: { sender_userids: u, tag_ids: tg } }),
  progress: async (k) => (++_demoPoll < 2 ? { status: "waiting" }
    : k === "threads" || k === "tiktok" || k === "youtube" || k === "bilibili" || k === "kuaishou" ? demoDone(k)
    : { status: "choose", pages: DEMO_PAGES }),
  choose: async (k, _s, pid) => demoDone(k, DEMO_PAGES.find((x) => x.id === pid)),
  selftest: async (k) => {
    const c = demoPub().find((x) => x.key === k)?.connection;
    return { status: "done", channel: k, checks: demoChecks(k, c?.label || ""), diagnosis: null, connection: c || null };
  },
  disconnect: async (k) => {
    const p = demoPub().find((x) => x.key === k); if (p) p.connection = null;
    return { ok: true, note: k === "tiktok"
      ? "已断开：本机已删除 TikTok 发布令牌，并已请 TikTok 作废这次授权，之后不会再自动发布到 TikTok。如需确认，可在 TikTok App「设置和隐私 → 安全 → 管理应用权限」里查看"
      : k === "youtube"
      ? "已断开：本机已删除 YouTube 发布令牌和缓存的频道信息，并已请 Google 作废这次授权，之后不会再自动发布到 YouTube。注意：同一个 Google 账号如果还连在其它地方的 Lucia 上，也会一起断开"
      : k === "bilibili" ? "已断开：本机已删除 B站发布令牌，之后不会再自动投稿到 B站。如需彻底解除授权，请在 B站的账号设置里取消对本应用的授权"
      : k === "kuaishou" ? "已断开：本机已删除快手发布令牌，之后不会再自动发布到快手。如需彻底解除授权，请在快手 App 的设置里取消对本应用的授权"
        : k === "wechat_mp" ? "已断开：本机已删除公众号的开发者凭证，公众号改为下载素材包手动发。如担心凭证泄露，可以到微信公众平台重置 AppSecret"
          : k === "wecom_moments" ? "已关闭：以后不再通过企业微信给成员推客户朋友圈任务，改为成员在企业微信里手动发"
            : "已断开：本机已删除发布令牌，之后不会再自动发布到这个平台。如需彻底解除授权，请到 Facebook（或 Threads）的「设置 → 应用和网站」里移除本应用" };
  },
};

// ── 样式（只注入一次）────────────────────────────────────────────────────────────
const CSS = `
.qkcc-ov{animation:qkcc-fade .24s ${EASE} both}
.qkcc-md{animation:qkcc-in .24s ${EASE} both;transform-origin:50% 40%}
.qkcc-step{animation:qkcc-step .24s ${EASE} both}
.qkcc-btn{transition:opacity .15s ${EASE},transform .15s ${EASE},border-color .15s ${EASE},background-color .15s ${EASE}}
.qkcc-btn:active{transform:scale(.98)}
.qkcc-sec:hover{border-color:${C.acc}!important}
.qkcc-ring{position:relative;width:64px;height:64px;display:flex;align-items:center;justify-content:center}
.qkcc-ring::before{content:"";position:absolute;inset:0;border-radius:50%;
background:conic-gradient(from 0deg,#2563eb,#7c3aed,#db2777,#f59e0b00 78%,#2563eb);
-webkit-mask:radial-gradient(farthest-side,transparent calc(100% - 3px),#000 calc(100% - 2.5px));
mask:radial-gradient(farthest-side,transparent calc(100% - 3px),#000 calc(100% - 2.5px));
animation:qkcc-spin 1.1s linear infinite}
.qkcc-ring.qkcc-sm{width:20px;height:20px}
.qkcc-ring.qkcc-sm::before{-webkit-mask:radial-gradient(farthest-side,transparent calc(100% - 2px),#000 calc(100% - 1.5px));
mask:radial-gradient(farthest-side,transparent calc(100% - 2px),#000 calc(100% - 1.5px))}
.qkcc-skel{position:relative;overflow:hidden;background:#f1eff6;border-radius:6px}
.qkcc-skel::after{content:"";position:absolute;inset:0;transform:translateX(-100%);
background:linear-gradient(90deg,transparent,rgba(255,255,255,.75),transparent);animation:qkcc-shimmer 1.1s ${EASE} infinite}
.qkcc-pop{animation:qkcc-pop .4s ${EASE} both}
.qkcc-row{animation:qkcc-step .24s ${EASE} both}
.qkcc-ok{animation:qkcc-done .4s ${EASE} both}
@keyframes qkcc-fade{from{opacity:0}to{opacity:1}}
@keyframes qkcc-in{from{opacity:0;transform:scale(.96)}to{opacity:1;transform:scale(1)}}
@keyframes qkcc-step{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
@keyframes qkcc-spin{to{transform:rotate(360deg)}}
@keyframes qkcc-shimmer{to{transform:translateX(100%)}}
@keyframes qkcc-pop{0%{opacity:0;transform:scale(.6)}70%{opacity:1;transform:scale(1.08)}100%{transform:scale(1)}}
@keyframes qkcc-done{0%{opacity:0;transform:scale(.7)}60%{opacity:1;transform:scale(1.06)}100%{transform:scale(1)}}
@media (prefers-reduced-motion:reduce){.qkcc-root *,.qkcc-root *::before,.qkcc-root *::after{animation:none!important;transition:none!important}}
`;
let _cssDone = false;
function ensureCss(): void {
  if (_cssDone || typeof document === "undefined") return;
  const el = document.createElement("style");
  el.setAttribute("data-qkcc", "1");
  el.textContent = CSS;
  document.head.appendChild(el);
  _cssDone = true;
}

// ── 小件 ─────────────────────────────────────────────────────────────────────
function Glyph({ ch, size = 40 }: { ch: GlyphKey; size?: number }) {
  const p: Record<GlyphKey, ReactNode> = {
    whatsapp: <><path d="M12 3.2a8.8 8.8 0 0 0-7.6 13.2L3.2 20.8l4.5-1.2A8.8 8.8 0 1 0 12 3.2z" fill="none" stroke="#fff" strokeWidth="1.7" strokeLinejoin="round" /><path d="M9.2 8.2c.2-.4.4-.4.7-.4h.5c.2 0 .4 0 .5.4l.7 1.6c.1.2 0 .4-.1.6l-.5.6c-.1.1-.2.3 0 .5.5.9 1.2 1.6 2.1 2.1.2.1.4.1.5 0l.6-.7c.2-.2.4-.2.6-.1l1.5.7c.3.1.4.3.4.5 0 .5-.2 1.2-.8 1.5-.6.4-1.6.5-3.1-.2-1.6-.7-3-2.2-3.7-3.6-.6-1.3-.4-2.3 0-2.9z" fill="#fff" /></>,
    messenger: <path d="M12 3C7 3 3.2 6.6 3.2 11.3c0 2.5 1.1 4.6 2.9 6.1v3.3l3-1.7c.9.3 1.9.4 2.9.4 5 0 8.8-3.6 8.8-8.3S17 3 12 3zm.9 11-2.2-2.4-4.4 2.4 4.8-5.1 2.3 2.4 4.3-2.4-4.8 5.1z" fill="#fff" />,
    instagram: <><rect x="4" y="4" width="16" height="16" rx="4.5" fill="none" stroke="#fff" strokeWidth="1.8" /><circle cx="12" cy="12" r="3.6" fill="none" stroke="#fff" strokeWidth="1.8" /><circle cx="16.9" cy="7.2" r="1.1" fill="#fff" /></>,
    telegram: <path d="M20.6 4.6 3.4 11.2c-1 .4-1 1.4 0 1.7l4.3 1.3 1.6 5c.2.6 1 .8 1.4.3l2.4-2.3 4.5 3.3c.6.4 1.3.1 1.5-.6l3-14.2c.2-.9-.7-1.5-1.5-1.1zM9.3 14.4l8.1-7.3-6.5 8.1-.3 3.1-1.3-3.9z" fill="#fff" />,
    facebook: <path d="M13.4 21v-7.6h2.6l.4-3h-3V8.5c0-.9.3-1.5 1.5-1.5h1.6V4.3c-.3 0-1.2-.1-2.3-.1-2.3 0-3.9 1.4-3.9 4v2.2H7.7v3h2.6V21z" fill="#fff" />,
    threads: <ThreadsPath />,
    tiktok: <TikTokPath />,
    youtube: <path fill="#fff" d="M9.6 7.4v9.2l7.6-4.6z" />,
    // 国内平台（白色简化字形）：B站小电视 / 快手镜头 / 公众号与企业微信沿用微信系的对话气泡
    bilibili: <><rect x="3.5" y="7" width="17" height="12" rx="3" fill="none" stroke="#fff" strokeWidth="1.9" /><path d="M8.5 4 10.5 7M15.5 4 13.5 7" stroke="#fff" strokeWidth="1.9" strokeLinecap="round" /><path d="M9 12v1.6M15 12v1.6" stroke="#fff" strokeWidth="2" strokeLinecap="round" /></>,
    kuaishou: <><rect x="4" y="9" width="10.5" height="9" rx="2.4" fill="none" stroke="#fff" strokeWidth="1.9" /><path d="m14.5 12.2 4.8-2.6v7.8l-4.8-2.6" fill="none" stroke="#fff" strokeWidth="1.9" strokeLinejoin="round" /><circle cx="7.6" cy="5.8" r="2" fill="#fff" /><circle cx="12.4" cy="5.8" r="1.5" fill="#fff" /></>,
    wechat_mp: <><path d="M9.6 5C5.9 5 3 7.4 3 10.4c0 1.7 1 3.2 2.5 4.2l-.6 2 2.4-1.2c.7.2 1.5.3 2.3.3" fill="none" stroke="#fff" strokeWidth="1.8" strokeLinejoin="round" /><path d="M15 9.6c3.3 0 6 2.2 6 4.9 0 1.4-.8 2.7-2 3.6l.5 1.7-2.1-1c-.8.3-1.6.4-2.4.4-3.3 0-6-2.2-6-4.8s2.7-4.8 6-4.8z" fill="#fff" /></>,
    wecom_moments: <><path d="M3.5 6.5h11v7.5H8.5l-5 3z" fill="none" stroke="#fff" strokeWidth="1.8" strokeLinejoin="round" /><path d="M14.5 10.5h6v7l-2.8-1.8h-5.7v-1.2" fill="#fff" /></>,
  };
  return (
    <span aria-hidden style={{ width: size, height: size, borderRadius: size * 0.28, background: BRAND[ch], display: "inline-flex",
      alignItems: "center", justifyContent: "center", flex: "none" }}>
      <svg width={size * 0.6} height={size * 0.6} viewBox="0 0 24 24">{p[ch]}</svg>
    </span>
  );
}

// Threads 标志（官方字形·白色）
function ThreadsPath() {
  return <path fill="#fff" d="M12.186 24h-.007c-3.581-.024-6.334-1.205-8.184-3.509C2.35 18.44 1.5 15.586 1.472 12.01v-.017c.03-3.579.879-6.43 2.525-8.482C5.845 1.205 8.6.024 12.18 0h.014c2.746.02 5.043.725 6.826 2.098 1.677 1.29 2.858 3.13 3.509 5.467l-2.04.569c-1.104-3.96-3.898-5.984-8.304-6.015-2.91.022-5.11.936-6.54 2.717C4.307 6.504 3.616 8.914 3.589 12c.027 3.086.718 5.496 2.057 7.164 1.43 1.783 3.631 2.698 6.54 2.717 2.623-.02 4.358-.631 5.8-2.045 1.647-1.613 1.618-3.593 1.09-4.798-.31-.71-.873-1.3-1.634-1.75-.192 1.352-.622 2.446-1.284 3.272-.886 1.102-2.14 1.704-3.73 1.79-1.202.065-2.361-.218-3.259-.801-1.063-.689-1.685-1.74-1.752-2.964-.065-1.19.408-2.285 1.33-3.082.88-.76 2.119-1.207 3.583-1.291a13.853 13.853 0 0 1 3.02.142c-.126-.742-.375-1.332-.75-1.757-.513-.586-1.308-.883-2.359-.89h-.029c-.844 0-1.992.232-2.721 1.32L7.734 7.847c.98-1.454 2.568-2.256 4.478-2.256h.044c3.194.02 5.097 1.975 5.287 5.388.108.046.216.094.321.142 1.49.7 2.58 1.761 3.154 3.07.797 1.82.871 4.79-1.548 7.158-1.85 1.81-4.094 2.628-7.277 2.65Zm1.003-11.69c-.242 0-.487.007-.739.021-1.836.103-2.98.946-2.916 2.143.067 1.256 1.452 1.839 2.784 1.767 1.224-.065 2.818-.543 3.086-3.71a10.5 10.5 0 0 0-2.215-.221z" />;
}

// TikTok 标志（音符字形·白色）
function TikTokPath() {
  return <path fill="#fff" d="M12.525.02c1.31-.02 2.61-.01 3.91-.02.08 1.53.63 3.09 1.75 4.17 1.12 1.11 2.7 1.62 4.24 1.79v4.03c-1.44-.05-2.89-.35-4.2-.97-.57-.26-1.1-.59-1.62-.93-.01 2.92.01 5.84-.02 8.75-.08 1.4-.54 2.79-1.35 3.94-1.31 1.92-3.58 3.17-5.91 3.21-1.43.08-2.86-.31-4.08-1.03-2.02-1.19-3.44-3.37-3.65-5.71-.02-.5-.03-1-.01-1.49.18-1.9 1.12-3.72 2.58-4.96 1.66-1.44 3.98-2.13 6.15-1.72.02 1.48-.04 2.96-.04 4.44-.99-.32-2.15-.23-3.02.37-.63.41-1.11 1.04-1.36 1.75-.21.51-.15 1.07-.14 1.61.24 1.64 1.82 3.02 3.5 2.87 1.12-.01 2.19-.66 2.77-1.61.19-.33.4-.67.41-1.06.1-1.79.06-3.57.07-5.36.01-4.03-.01-8.05.02-12.07z" />;
}

// Google 标准四色「G」（Google 登录按钮品牌规范：必须用标准彩色 G、放在白色（浅色主题）底上、不改颜色、不自制图标）
function GoogleG() {
  return (
    <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden>
      <path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z" />
      <path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z" />
      <path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z" />
      <path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z" />
    </svg>
  );
}

function FbLogo() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden><path fill="#fff" d="M24 12.07C24 5.4 18.63 0 12 0S0 5.4 0 12.07C0 18.1 4.39 23.1 10.13 24v-8.44H7.08v-3.49h3.05V9.41c0-3.02 1.79-4.69 4.53-4.69 1.31 0 2.68.23 2.68.23v2.97h-1.51c-1.49 0-1.96.93-1.96 1.88v2.26h3.33l-.53 3.49h-2.8V24C19.61 23.1 24 18.1 24 12.07z" /></svg>
  );
}

function Btn({ kind = "secondary", onClick, disabled, children, full }: {
  kind?: "primary" | "secondary" | "facebook" | "threads" | "tiktok" | "google" | "bilibili" | "kuaishou" | "danger" | "text";
  onClick?: () => void; disabled?: boolean;
  children: ReactNode; full?: boolean;
}) {
  const base: CSSProperties = { cursor: disabled ? "default" : "pointer", fontFamily: FONT, fontSize: 14, height: 36,
    padding: "0 16px", borderRadius: 8, display: "inline-flex", alignItems: "center", justifyContent: "center", gap: 8,
    opacity: disabled ? 0.5 : 1, width: full ? "100%" : undefined, whiteSpace: "nowrap" };
  const st: Record<string, CSSProperties> = {
    primary: { ...base, fontWeight: 600, color: "#fff", background: C.acc, border: `1px solid ${C.acc}` },
    facebook: { ...base, height: 42, fontSize: 15, fontWeight: 600, color: "#fff", background: C.fb, border: `1px solid ${C.fb}` },
    threads: { ...base, height: 42, fontSize: 15, fontWeight: 600, color: "#fff", background: "#000", border: "1px solid #000" },
    tiktok: { ...base, height: 42, fontSize: 15, fontWeight: 600, color: "#fff", background: "#000", border: "1px solid #000" },
    // Google 登录按钮·浅色主题（Google Identity 品牌规范）：白底、1px 内描边 #747775、文字 #1F1F1F、G 左 12px / 右 10px
    google: { ...base, height: 42, fontSize: 14, fontWeight: 500, color: "#1F1F1F", background: "#FFFFFF", border: "1px solid #747775",
      padding: "0 12px", gap: 10, fontFamily: '"Google Sans", Roboto, ' + FONT },
    // 国内平台官方授权按钮：B站品牌蓝 / 快手品牌橙
    bilibili: { ...base, height: 42, fontSize: 15, fontWeight: 600, color: "#fff", background: "#00AEEC", border: "1px solid #00AEEC" },
    kuaishou: { ...base, height: 42, fontSize: 15, fontWeight: 600, color: "#fff", background: "#FF4906", border: "1px solid #FF4906" },
    secondary: { ...base, color: C.obtn, background: "#fff", border: `1px solid ${C.obd}` },
    danger: { ...base, color: "#b42318", background: "#fff", border: `1px solid ${C.obd}` },
    text: { ...base, color: C.ink2, background: "transparent", border: "1px solid transparent", padding: "0 8px" },
  };
  return (
    <button type="button" className={`qkcc-btn${kind === "secondary" || kind === "danger" ? " qkcc-sec" : ""}`}
      disabled={disabled} onClick={disabled ? undefined : onClick} style={st[kind]}>{children}</button>
  );
}

function Ring({ ch, small }: { ch?: GlyphKey; small?: boolean }) {
  return <span className={`qkcc-ring${small ? " qkcc-sm" : ""}`} aria-hidden>{ch && <Glyph ch={ch} size={40} />}</span>;
}

function StatusIcon({ ok }: { ok: boolean | null }) {
  const col = ok === true ? C.ok : ok === false ? C.warn : C.ink3;
  return (
    <span className="qkcc-pop" style={{ width: 20, height: 20, borderRadius: 10, background: col, display: "inline-flex",
      alignItems: "center", justifyContent: "center", flex: "none" }}>
      <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#fff" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round">
        {ok === true ? <path d="m5 12.5 4.5 4.5L19 7.5" /> : ok === false ? <path d="M12 7v6M12 17h.01" /> : <path d="M8 12h8" />}
      </svg>
    </span>
  );
}

function fmtDate(ts?: number): string {
  if (!ts) return "";
  try { return new Date(ts * 1000).toLocaleDateString(getLang() === "zh" ? "zh-CN" : getLang() === "ms" ? "ms-MY" : "en-GB"); }
  catch { return ""; }
}

function openExternal(url: string): void {
  const d: any = (window as any).qkDesktop;
  if (d?.openExternal) { d.openExternal(url); return; }
  window.open(url, "_blank", "noopener,noreferrer");
}

// ── 主体 ─────────────────────────────────────────────────────────────────────
export function ChannelConnectModal({ channel, onClose, onChange }: {
  channel: ChannelKey; onClose: () => void; onChange?: () => void;
}) {
  return <ConnectWizard mode="dm" ch={channel} onClose={onClose} onChange={onChange} />;
}

/** 发布渠道向导（Facebook 主页 / Instagram / Threads / TikTok 自动发布）。 */
export function PublishConnectModal({ platform, onClose, onChange, demo, autoCheck }: {
  platform: PublishKey; onClose: () => void; onChange?: () => void; demo?: boolean; autoCheck?: boolean;
}) {
  return <ConnectWizard mode="pub" ch={platform} onClose={onClose} onChange={onChange} demo={demo} autoCheck={autoCheck} />;
}

function ConnectWizard({ mode, ch, onClose, onChange, demo, autoCheck }: {
  mode: Mode; ch: string; onClose: () => void; onChange?: () => void; demo?: boolean; autoCheck?: boolean;
}) {
  useLang();
  ensureCss();
  const pub = mode === "pub";
  const ops: Ops = pub ? (demo ? DEMO_PUB_OPS : PUB_OPS) : DM_OPS;
  const isForm = pub && FORM_KEYS.has(ch);                // 本机设置页（公众号凭证 / 企业微信客户朋友圈）：没有授权窗口
  const isMeta = pub ? !isForm : ch !== "telegram";       // 授权窗口流程（Facebook / Threads / TikTok / B站 / 快手官方授权页）
  const isThreads = pub && ch === "threads";
  const isTikTok = pub && ch === "tiktok";
  const isYouTube = pub && ch === "youtube";
  const isBili = pub && ch === "bilibili";
  const isKs = pub && ch === "kuaishou";
  const glyph = ch as GlyphKey;
  const name = pub ? PUB_NAMES[ch as PublishKey] || ch : NAMES[ch as ChannelKey] || ch;
  const needs = pub ? PUB_NEEDS[ch as PublishKey] || [] : NEEDS[ch as ChannelKey] || [];
  const [phase, setPhase] = useState<Phase>("loading");
  const [opt, setOpt] = useState<Option | null>(null);
  const [diag, setDiag] = useState<Diag | null>(null);
  const [checks, setChecks] = useState<Check[]>([]);
  const [shown, setShown] = useState(0);
  const [conn, setConn] = useState<Conn>(null);
  const [pages, setPages] = useState<Page[]>([]);
  const [picked, setPicked] = useState("");
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [launch, setLaunch] = useState("");
  const [popupBlocked, setPopupBlocked] = useState(false);
  const [working, setWorking] = useState(false);
  const [adv, setAdv] = useState(false);
  const [manual, setManual] = useState<any>(null);
  const [regNote, setRegNote] = useState("");
  const [showCode, setShowCode] = useState(false);
  const [note, setNote] = useState("");
  // 消息渠道接通后默认可能先进「试运行」（只接待测试名单·真客户的消息先不回）——成功页 / 已连接页要写明。状态从
  // /api/dashboard/channels 的 channels[].trial.on 读；没有这个字段（旧后端）或读不到 → 当没在试运行，不显示（与原来一样）
  const [trialOn, setTrialOn] = useState(false);
  // 本机设置页的表单（公众号 AppID / AppSecret·企业微信发表成员 / 客户标签）——AppSecret 只在提交时发给本机后端，不留在页面上
  const [appId, setAppId] = useState("");
  const [appSecret, setAppSecret] = useState("");
  const [mUsers, setMUsers] = useState("");
  const [mTags, setMTags] = useState("");
  const sess = useRef("");
  const timer = useRef<number | null>(null);
  const started = useRef(0);
  const alive = useRef(true);
  const checkOnOpen = useRef(!!autoCheck);

  const stopPoll = () => { if (timer.current) { window.clearTimeout(timer.current); timer.current = null; } };
  const loadTrial = async () => {
    if (pub || demo) return;
    try {
      const d = await api.channels();
      const x = ((d?.channels || []) as any[]).find((c) => c?.key === ch);
      if (alive.current) setTrialOn(x?.trial?.on === true);
    } catch { /* 读不到：不显示试运行提示（不谎报·「已连接」本身是真的） */ }
  };
  useEffect(() => () => { alive.current = false; stopPoll(); }, []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const loadOptions = async () => {
    try {
      const o = (await ops.options()).find((x) => x.key === ch) || null;
      if (!alive.current) return;
      setOpt(o); setConn(o?.connection || null);
      setPhase(o?.connection ? "connected" : "intro");
      if (o?.connection) void loadTrial();
      if (!pub && o && !o.available && o.coming_soon && !o.connection) openManual();   // 即将开放：直接把手动填写展开
      // 内容中心「检查连接」打开的：已连接就直接做一次连通检查（只读·查令牌/权限/额度）
      if (o?.connection && checkOnOpen.current) { checkOnOpen.current = false; selftest(false); }
    } catch (e: any) {
      if (!alive.current) return;
      setOpt({ key: ch, name, method: isThreads ? "threads" : isTikTok ? "tiktok" : isYouTube ? "youtube" : isBili ? "bilibili" : isKs ? "kuaishou"
        : ch === "wechat_mp" ? "credentials" : ch === "wecom_moments" ? "wecom" : isMeta ? "facebook" : "token", available: false,
        unavailable_reason: pub && e?.status === 403 ? "只有老板可以连接发布渠道" : e?.detail || "暂时连不上服务器，请稍后再试", connection: null });
      setPhase("intro");
    }
  };
  useEffect(() => { loadOptions(); }, [ch]);   // 只在换通道时重载（loadOptions 每次渲染都是新函数）

  // 自检结果逐项出现：先骨架闪光，再每 240ms 弹出一项
  const reveal = (list: Check[], d: Diag | null, then: Phase) => {
    setChecks(list); setShown(0); setDiag(d); setPhase("checking");
    let i = 0;
    const step = () => {
      if (!alive.current) return;
      i += 1; setShown(i);
      if (i < list.length) timer.current = window.setTimeout(step, 240);
      else timer.current = window.setTimeout(() => { if (alive.current) setPhase(then); }, 400);
    };
    timer.current = window.setTimeout(step, list.length ? 520 : 0);
  };

  const handleResult = (r: any) => {
    if (!r) return;
    if (r.status === "waiting" || r.status === "working") { setWorking(r.status === "working"); return "poll"; }
    if (r.status === "choose") { stopPoll(); setPages(r.pages || []); setPicked((r.pages || [])[0]?.id || ""); setPhase("choose"); return; }
    if (r.status === "failed") { stopPoll(); setDiag(r.diagnosis || null); setPhase("failed"); return; }
    if (r.status === "done") {
      stopPoll(); setConn(r.connection || null); onChange?.();
      reveal(r.checks || [], r.diagnosis || null, "done");
      void loadTrial();
    }
  };

  const poll = async () => {
    if (!alive.current || !sess.current) return;
    if (Date.now() - started.current > 16 * 60 * 1000) {
      setDiag({ kind: "expired", title: "这次授权已过期", next: "授权需要在 15 分钟内完成，请重新开始", action: "reauth" });
      setPhase("failed"); return;
    }
    try {
      const r = await ops.progress(ch, sess.current);
      if (handleResult(r) === "poll") timer.current = window.setTimeout(poll, 2000);
    } catch (e: any) {
      if (e?.status === 404) {
        setDiag({ kind: "expired", title: "这次授权已过期", next: "授权需要在 15 分钟内完成，请重新开始", action: "reauth" });
        setPhase("failed");
      } else timer.current = window.setTimeout(poll, 4000);   // 网络抖动：放慢继续等
    }
  };

  const startMeta = async () => {
    setErr(""); setBusy(true); setPopupBlocked(false); setWorking(false);
    const desktop = !!(window as any).qkDesktop?.openExternal;
    // 网页端：必须在点击当下先开窗口（否则浏览器会拦弹窗），拿到授权地址后再跳过去（演示模式不开任何窗口）
    let w: Window | null = null;
    if (!desktop && !demo) { try { w = window.open("about:blank", "lucia_meta_connect", "width=560,height=720"); } catch { w = null; } }
    try {
      const r = await ops.start(ch, getLang());
      sess.current = r.session; started.current = Date.now(); setLaunch(r.launch_url);
      if (demo) { /* 演示：本地模拟授权 */ }
      else if (desktop) openExternal(r.launch_url);
      else if (w && !w.closed) w.location.href = r.launch_url;
      else setPopupBlocked(true);
      setPhase("authorizing");
      stopPoll(); timer.current = window.setTimeout(poll, 2000);
    } catch (e: any) {
      try { w?.close(); } catch { /* ignore */ }
      setErr(e?.detail || t("暂时连不上服务器，请稍后再试"));
    } finally { setBusy(false); }
  };

  const choose = async () => {
    if (!picked) return;
    setBusy(true); setErr("");
    try { handleResult(await ops.choose(ch, sess.current, picked)); }
    catch (e: any) { setErr(e?.detail || t("暂时连不上服务器，请稍后再试")); }
    finally { setBusy(false); }
  };

  const connectTelegram = async () => {
    const v = token.trim();
    if (!/^\d{5,12}:[A-Za-z0-9_-]{30,64}$/.test(v)) { setErr(t("令牌格式不对：应形如 123456789:AA…，请在 @BotFather 里复制完整一行")); return; }
    setBusy(true); setErr(""); setPhase("authorizing"); setWorking(true);
    try { const r = await api.channelConnectTelegram(v); setToken(""); handleResult(r); }
    catch (e: any) { setPhase("intro"); setErr(e?.detail || t("暂时连不上服务器，请稍后再试")); }
    finally { setBusy(false); }
  };

  const selftest = async (repair = false) => {
    setBusy(true); setErr(""); setChecks([]); setShown(0); setPhase("checking");
    try {
      const r = await ops.selftest(ch, repair);
      setConn(r.connection || conn); onChange?.();
      reveal(r.checks || [], r.diagnosis || null, "done");
    } catch (e: any) { setPhase(conn ? "connected" : "intro"); setErr(e?.detail || t("暂时连不上服务器，请稍后再试")); }
    finally { setBusy(false); }
  };

  const disconnect = async () => {
    if (!(await uiConfirm(pub ? t("断开后，老板确认的内容不会再自动发布到这个平台，需要下载素材包手动发。确定断开吗？")
      : t("断开后，客户从这个渠道发来的消息将不再由 AI 回复。确定断开吗？")))) return;
    setBusy(true); setErr("");
    try {
      const r = await ops.disconnect(ch);
      setNote(r?.note || ""); setConn(null); onChange?.();
      await loadOptions(); setPhase("intro");
    } catch (e: any) { setErr(e?.detail || t("暂时连不上服务器，请稍后再试")); }
    finally { setBusy(false); }
  };

  // 本机设置页：公众号凭证（先向微信核对才存）/ 企业微信客户朋友圈（打开 + 可选范围）——结果与授权完成同形
  const splitList = (s: string): string[] => [...new Set(s.split(/[\s,，、;；]+/).map((x) => x.trim()).filter(Boolean))];
  const saveForm = async () => {
    setErr("");
    if (ch === "wechat_mp") {
      const a = appId.trim(), s = appSecret.trim();
      if (!/^wx[0-9a-f]{16}$/.test(a)) { setErr(t("AppID 格式不对：应以 wx 开头，共 18 位")); return; }
      if (!/^[0-9a-f]{32}$/.test(s)) { setErr(t("AppSecret 格式不对：应为 32 位字母和数字")); return; }
    }
    if (!ops.saveCreds || !ops.saveMoments) return;
    setBusy(true); setPhase("authorizing"); setWorking(true);
    try {
      const r = ch === "wechat_mp" ? await ops.saveCreds(appId.trim(), appSecret.trim()) : await ops.saveMoments(splitList(mUsers), splitList(mTags));
      setAppSecret("");
      if (r?.status === "working") { setPhase("intro"); setErr(t("正在保存，请稍后再点一次")); return; }
      handleResult(r);
    } catch (e: any) { setPhase("intro"); setErr(e?.detail || t("暂时连不上服务器，请稍后再试")); }
    finally { setBusy(false); }
  };
  const openForm = () => {
    const a: any = conn?.assets || {};
    setMUsers(Array.isArray(a.sender_userids) ? a.sender_userids.join(", ") : "");
    setMTags(Array.isArray(a.tag_ids) ? a.tag_ids.join(", ") : "");
    setDiag(null); setErr(""); setPhase("intro");
  };

  const fetchManual = async () => {
    try { const d = await api.channels(); if (alive.current) setManual(((d?.channels || []) as any[]).find((x) => x.key === ch) || {}); }
    catch { if (alive.current) setManual({}); }
  };
  const openManual = () => { setAdv(true); fetchManual(); };
  const loadManual = () => { setAdv((v) => !v); if (!manual) fetchManual(); };

  const register = async () => {
    setRegNote("");
    try { const r = await api.channelRegister(ch); setRegNote(r?.note || ""); }
    catch (e: any) { setRegNote(e?.detail || t("暂时连不上服务器，请稍后再试")); }
  };

  const doAction = (a: string) => {
    if (isForm && (a === "reauth" || (a === "retry" && !conn))) { openForm(); return; }   // 本机设置页：回到表单重新填写
    if (a === "reauth" || a === "ig_settings") { if (isMeta) startMeta(); else { setPhase("intro"); setDiag(null); } return; }
    if (a === "retry") {
      if (conn) { selftest(true); return; }
      if (isMeta) startMeta(); else { setPhase("intro"); setDiag(null); }
      return;
    }
    if (LINKS[a]) { openExternal(LINKS[a]); return; }
    setPhase(conn ? "connected" : "intro"); setDiag(null); if (!pub && !adv) loadManual();   // 发布渠道没有手动填写
  };
  // 发布渠道没有「手动填写」：那两个动作只回到上一步
  const actLabel = (a: string) => t(pub && (a === "manual" || a === "support") ? "返回"
    : isForm && a === "reauth" ? "重新填写" : (ACTION[a] || "重试"));

  // ── 视图 ──
  const title = (txt: string) => <div style={{ fontSize: 17, fontWeight: 600, color: C.ink, lineHeight: 1.4 }}>{txt}</div>;
  const para = (txt: string, color: string = C.ink2) => <div style={{ fontSize: 14, lineHeight: 1.65, color }}>{txt}</div>;
  const errLine = err ? <div style={{ fontSize: 13, color: "#b42318", marginTop: 10 }}>{td(err)}</div> : null;
  // TikTok：后端给的两句说明（首期不支持美国地区账号 / 素材一律经服务商中心临时中转）——说明一步与已连接页都显示，文字来自
  // 后端原话YouTube：后端给的说明（只发确认过的视频 / 本机直传 / 每日名额全体共用 / 审核前只能不公开·私享）——同一处显示国
  // 内平台也带后端原话（B站审核与每日 5 稿 / 快手只发原创 / 公众号凭证只存本机与 IP 白名单 / 企业微信要成员确认）
  const ttNotes = pub && (opt?.note || opt?.media_note || opt?.quota_note || opt?.public_note) ? (
    <div style={{ marginTop: 14, borderTop: `1px solid ${C.line}`, paddingTop: 12, display: "grid", gap: 8 }}>
      {[opt?.note, opt?.media_note, opt?.quota_note, opt?.public_note].filter(Boolean).map((x) => (
        <div key={String(x)} style={{ display: "flex", gap: 8, fontSize: 13, color: C.ink2, lineHeight: 1.6 }}>
          <span style={{ width: 4, height: 4, borderRadius: 2, background: C.warn, marginTop: 9, flex: "none" }} />{td(String(x))}
        </div>
      ))}
    </div>
  ) : null;

  const trialNote = !pub && trialOn ? (
    <div className="qkcc-step" style={{ marginTop: 14, borderTop: `1px solid ${C.line}`, paddingTop: 12, fontSize: 13, lineHeight: 1.6 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, color: C.warn, fontWeight: 600 }}>
        <span style={{ width: 6, height: 6, borderRadius: 3, background: C.warn, flex: "none" }} />{t("试运行中 · 真客户暂不回复")}
      </div>
      <div style={{ color: C.ink2, marginTop: 4 }}>{t("现在只接待测试名单，真客户发来的消息先不回（只计数）。在「隔离与演练 › 渠道试运行」里用测试码试一遍，确认没问题再点「正式上线」。")}</div>
      {canGoIsolation() && <div style={{ marginTop: 8 }}><Btn onClick={() => { onClose(); goIsolationTab("channel"); }}>{t("去渠道试运行")}</Btn></div>}
    </div>
  ) : null;

  const header = (
    <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 16 }}>
      <Glyph ch={glyph} size={36} />
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontSize: 15, fontWeight: 600, color: C.ink }}>{t(name)}</div>
        <div style={{ fontSize: 12, color: C.ink3 }}>{pub ? t("发布渠道") : t("消息渠道")}</div>
      </div>
      <button type="button" aria-label={t("关闭")} onClick={onClose} className="qkcc-btn"
        style={{ cursor: "pointer", width: 32, height: 32, borderRadius: 8, border: "none", background: "transparent", color: C.ink3, fontSize: 20, lineHeight: 1 }}>×</button>
    </div>
  );

  const advanced = !pub && (isMeta || ch === "telegram") ? (
    <div style={{ marginTop: 18, borderTop: `1px solid ${C.line}`, paddingTop: 12 }}>
      <button type="button" onClick={loadManual} className="qkcc-btn"
        style={{ cursor: "pointer", background: "transparent", border: "none", padding: 0, fontFamily: FONT, fontSize: 13, color: C.ink2 }}>
        {adv ? "▾" : "▸"} {t("手动填写（高级）")}
      </button>
      {adv && (
        <div className="qkcc-step" style={{ marginTop: 10, fontSize: 13, color: C.ink2, lineHeight: 1.65 }}>
          <div>{t("适合已经自己在平台开发者后台建好应用的技术人员：把下面的回调地址和配置项交给安装同事填写，再点「登记回调」。")}</div>
          {manual === null ? <div className="qkcc-skel" style={{ height: 14, width: "60%", marginTop: 10 }} /> : (
            <>
              {manual?.callback_url ? (
                <div style={{ marginTop: 10, display: "flex", gap: 8, alignItems: "center" }}>
                  <code style={{ flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", fontSize: 12,
                    background: "#f7f6fa", border: `1px solid ${C.bd}`, borderRadius: 6, padding: "6px 8px", color: C.ink }}>{manual.callback_url}</code>
                  <Btn onClick={() => { void copyText(manual.callback_url).then((ok) => setRegNote(ok ? t("已复制") : t("复制失败，请手动记录"))); }}>{t("复制")}</Btn>
                </div>
              ) : null}
              {(manual?.missing || []).length ? (
                <div style={{ marginTop: 8 }}>{t("还缺的配置项")}：<span style={{ fontFamily: "monospace", fontSize: 12, color: C.ink }}>{(manual.missing as string[]).join("、")}</span></div>
              ) : null}
              {manual?.where ? <div style={{ marginTop: 6 }}>{t("在哪里找")}：{td(manual.where)}</div> : null}
              <div style={{ marginTop: 10, display: "flex", alignItems: "center", gap: 10 }}>
                <Btn onClick={register} disabled={!manual?.configured}>{t("登记回调")}</Btn>
                {regNote && <span style={{ fontSize: 12, color: C.ink2 }}>{td(regNote)}</span>}
              </div>
            </>
          )}
        </div>
      )}
    </div>
  ) : null;

  let body: ReactNode = null;
  if (phase === "loading") {
    body = (
      <div className="qkcc-step" style={{ display: "grid", gap: 10 }}>
        <div className="qkcc-skel" style={{ height: 18, width: "50%" }} />
        <div className="qkcc-skel" style={{ height: 14, width: "90%" }} />
        <div className="qkcc-skel" style={{ height: 14, width: "70%" }} />
      </div>
    );
  } else if (phase === "intro") {
    const avail = !!opt?.available;
    // 发布渠道「即将开放」：后端原话带「即将开放：」前缀，胶囊已经写了，这里只留后半句
    const why = pub && opt?.coming_soon ? String(opt?.unavailable_reason || "").replace(/^即将开放[:：]\s*/, "") : opt?.unavailable_reason || "";
    body = (
      <div className="qkcc-step" key="intro">
        {title(`${t("连接")} ${t(name)}`)}
        <div style={{ marginTop: 6 }}>
          {para(isThreads ? t("通过 Threads 官方授权接入，几分钟完成。你的密码只在 Threads 的窗口里输入，不会经过 Lucia。")
            : isTikTok ? t("通过 TikTok 官方授权接入，几分钟完成。你的密码只在 TikTok 的窗口里输入，不会经过 Lucia。")
            : isYouTube ? t("通过 Google 官方授权接入 YouTube 频道，几分钟完成。你的密码只在 Google 的窗口里输入，不会经过 Lucia。")
            : isBili ? t("通过 B站官方授权接入，几分钟完成。你的密码只在 B站的窗口里输入，不会经过 Lucia。")
            : isKs ? t("通过快手官方授权接入，几分钟完成。你的密码只在快手的窗口里输入，不会经过 Lucia。")
            : ch === "wechat_mp" ? t("填写你自己公众号的开发者凭证，保存前会先向微信核对；凭证只加密保存在本机。")
            : ch === "wecom_moments" ? t("用本机已接入的企业微信，把确认过的内容推给成员，成员确认后发到客户朋友圈。")
            : isMeta ? t("通过 Facebook 官方授权接入，几分钟完成。你的密码只在 Facebook 的窗口里输入，不会经过 Lucia。")
            : t("粘贴机器人令牌即可接入，系统会自动完成回调登记与连通检查。"))}
        </div>
        <ul style={{ margin: "14px 0 0", padding: 0, listStyle: "none", display: "grid", gap: 8 }}>
          {needs.map((s) => (
            <li key={s} style={{ display: "flex", gap: 8, fontSize: 13, color: C.ink2, lineHeight: 1.55 }}>
              <span style={{ width: 4, height: 4, borderRadius: 2, background: C.ink3, marginTop: 8, flex: "none" }} />{t(s)}
            </li>
          ))}
        </ul>
        {/* 公众号 / 企业微信客户朋友圈：后端原话与上面三条要求说的是同一件事——说明一步不重复显示（已连接页照常显示） */}
        {!isForm && ttNotes}
        {note && <div style={{ marginTop: 12, fontSize: 13, color: C.ink2 }}>{td(note)}</div>}
        <div style={{ marginTop: 20 }}>
          {!avail && (
            <div style={{ display: "flex", gap: 8, alignItems: "flex-start", marginBottom: 12 }}>
              {opt?.coming_soon
                ? <span style={{ fontSize: 12, color: C.ink2, border: `1px solid ${C.obd}`, borderRadius: 999, padding: "1px 8px", flex: "none" }}>{t("即将开放")}</span>
                : <StatusIcon ok={null} />}
              <span style={{ fontSize: 13, color: C.ink2, lineHeight: 1.55 }}>{td(why)}</span>
            </div>
          )}
          {pub && !avail && opt?.coming_soon && (
            <div style={{ fontSize: 13, color: C.ink2, lineHeight: 1.55, marginBottom: 12 }}>{t("开放前，内容中心照常可用：发布时下载素材包手动发。")}</div>
          )}
          {isThreads ? (
            <Btn kind="threads" full onClick={startMeta} disabled={!avail || busy}>
              {busy ? <Ring small /> : <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden><ThreadsPath /></svg>}{t("用 Threads 继续")}
            </Btn>
          ) : isTikTok ? (
            <Btn kind="tiktok" full onClick={startMeta} disabled={!avail || busy}>
              {busy ? <Ring small /> : <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden><TikTokPath /></svg>}{t("用 TikTok 继续")}
            </Btn>
          ) : isYouTube ? (
            <Btn kind="google" full onClick={startMeta} disabled={!avail || busy}>
              {busy ? <Ring small /> : <GoogleG />}{t("用 Google 继续")}
            </Btn>
          ) : isBili ? (
            <Btn kind="bilibili" full onClick={startMeta} disabled={!avail || busy}>{busy ? <Ring small /> : null}{t("用 B站继续")}</Btn>
          ) : isKs ? (
            <Btn kind="kuaishou" full onClick={startMeta} disabled={!avail || busy}>{busy ? <Ring small /> : null}{t("用快手继续")}</Btn>
          ) : ch === "wechat_mp" ? (
            <div style={{ display: "grid", gap: 10 }}>
              <label style={{ display: "grid", gap: 4, fontSize: 13, color: C.ink2 }}>{t("AppID（开发者ID）")}
                <input value={appId} onChange={(e) => { setAppId(e.target.value); setErr(""); }} disabled={!avail} placeholder="wx…" autoComplete="off" spellCheck={false}
                  style={{ height: 38, borderRadius: 8, border: `1px solid ${C.obd}`, padding: "0 12px", fontSize: 14, fontFamily: "monospace", color: C.ink, background: "#fff", outline: "none" }} /></label>
              <label style={{ display: "grid", gap: 4, fontSize: 13, color: C.ink2 }}>{t("AppSecret（开发者密码）")}
                <input type="password" value={appSecret} onChange={(e) => { setAppSecret(e.target.value); setErr(""); }} disabled={!avail} autoComplete="off" spellCheck={false}
                  onKeyDown={(e) => { if (e.key === "Enter" && avail && !busy) saveForm(); }}
                  style={{ height: 38, borderRadius: 8, border: `1px solid ${C.obd}`, padding: "0 12px", fontSize: 14, fontFamily: "monospace", color: C.ink, background: "#fff", outline: "none" }} /></label>
              <Btn kind="primary" full onClick={saveForm} disabled={!avail || busy || !appId.trim() || !appSecret.trim()}>{t("保存并检查")}</Btn>
            </div>
          ) : ch === "wecom_moments" ? (
            <div style={{ display: "grid", gap: 10 }}>
              <label style={{ display: "grid", gap: 4, fontSize: 13, color: C.ink2 }}>{t("只推给这些成员（可不填）")}
                <input value={mUsers} onChange={(e) => { setMUsers(e.target.value); setErr(""); }} disabled={!avail} placeholder={t("成员账号，用逗号分隔；不填 = 应用可见范围内全部成员")}
                  autoComplete="off" spellCheck={false}
                  style={{ height: 38, borderRadius: 8, border: `1px solid ${C.obd}`, padding: "0 12px", fontSize: 13, color: C.ink, background: "#fff", outline: "none" }} /></label>
              <label style={{ display: "grid", gap: 4, fontSize: 13, color: C.ink2 }}>{t("只给这些客户标签看（可不填）")}
                <input value={mTags} onChange={(e) => { setMTags(e.target.value); setErr(""); }} disabled={!avail} placeholder={t("企业客户标签编号，用逗号分隔；不填 = 对成员的客户公开")}
                  autoComplete="off" spellCheck={false}
                  style={{ height: 38, borderRadius: 8, border: `1px solid ${C.obd}`, padding: "0 12px", fontSize: 13, color: C.ink, background: "#fff", outline: "none" }} /></label>
              <Btn kind="primary" full onClick={saveForm} disabled={!avail || busy}>{conn ? t("保存设置") : t("打开并检查")}</Btn>
            </div>
          ) : isMeta ? (
            <Btn kind="facebook" full onClick={startMeta} disabled={!avail || busy}>
              {busy ? <Ring small /> : <FbLogo />}{t("用 Facebook 继续")}
            </Btn>
          ) : (
            <div style={{ display: "grid", gap: 10 }}>
              <input value={token} onChange={(e) => { setToken(e.target.value); setErr(""); }} disabled={!avail}
                placeholder="123456789:AA…" autoComplete="off" spellCheck={false}
                onKeyDown={(e) => { if (e.key === "Enter" && avail && !busy) connectTelegram(); }}
                style={{ height: 38, borderRadius: 8, border: `1px solid ${C.obd}`, padding: "0 12px", fontSize: 14, fontFamily: "monospace", color: C.ink, outline: "none" }} />
              <Btn kind="primary" full onClick={connectTelegram} disabled={!avail || busy || !token.trim()}>{t("连接")}</Btn>
            </div>
          )}
          {errLine}
        </div>
        {advanced}
      </div>
    );
  } else if (phase === "authorizing") {
    body = (
      <div className="qkcc-step" key="auth" style={{ display: "flex", flexDirection: "column", alignItems: "center", textAlign: "center", padding: "8px 0 4px" }}>
        <Ring ch={glyph} />
        <div style={{ marginTop: 16 }}>{title(isForm ? t("正在核对并保存") : isMeta ? (working ? t("正在完成连接") : isThreads ? t("等待 Threads 授权") : isTikTok ? t("等待 TikTok 授权")
          : isYouTube ? t("等待 Google 授权") : isBili ? t("等待 B站授权") : isKs ? t("等待快手授权") : t("等待 Facebook 授权")) : t("正在连接"))}</div>
        <div style={{ marginTop: 6, maxWidth: 360 }}>
          {para(isForm ? (ch === "wechat_mp" ? t("正在向微信核对开发者凭证并检查发布权限，通常不到半分钟。") : t("正在检查企业微信的客户联系接口权限，通常不到半分钟。"))
            : demo ? t("演示：正在模拟授权，几秒后自动继续。")
            : isMeta ? (working ? (pub ? t("正在读取账号并检查发布权限，通常不到半分钟。") : t("正在订阅消息、登记号码并检查连通，通常不到半分钟。"))
              : isThreads ? t("已在新窗口打开 Threads。完成授权后回到这里，会自动继续。")
              : isTikTok ? t("已在新窗口打开 TikTok。完成授权后回到这里，会自动继续。")
              : isYouTube ? t("已在新窗口打开 Google。选择要发布的 YouTube 频道并完成授权后回到这里，会自动继续。")
              : isBili ? t("已在新窗口打开 B站。完成授权后回到这里，会自动继续。")
              : isKs ? t("已在新窗口打开快手。完成授权后回到这里，会自动继续。")
              : t("已在新窗口打开 Facebook。按提示选择要接入的账号，完成后回到这里，会自动继续。"))
            : t("正在校验令牌并登记消息推送地址。"))}
        </div>
        {isMeta && !isForm && !working && !demo && (
          <div style={{ marginTop: 18, display: "flex", gap: 10, flexWrap: "wrap", justifyContent: "center" }}>
            {popupBlocked
              ? <Btn kind="primary" onClick={() => openExternal(launch)}>{t("打开授权页面")}</Btn>
              : <Btn onClick={() => launch && openExternal(launch)}>{t("没看到窗口？重新打开")}</Btn>}
            <Btn kind="text" onClick={() => { stopPoll(); sess.current = ""; setPhase(conn ? "connected" : "intro"); }}>{t("取消")}</Btn>
          </div>
        )}
      </div>
    );
  } else if (phase === "choose") {
    body = (
      <div className="qkcc-step" key="choose">
        {title(ch === "instagram" ? t("选择要接入的 Instagram 账号") : t("选择要接入的主页"))}
        <div style={{ marginTop: 6 }}>{para(t("授权里有多个主页，请选一个。之后可以随时更换。"))}</div>
        <div role="radiogroup" style={{ marginTop: 14, borderTop: `1px solid ${C.line}`, borderBottom: `1px solid ${C.line}` }}>
          {pages.map((p, i) => {
            const on = picked === p.id;
            return (
              <button key={p.id} type="button" role="radio" aria-checked={on} onClick={() => setPicked(p.id)} className="qkcc-row qkcc-btn"
                style={{ animationDelay: `${i * 40}ms`, display: "flex", width: "100%", alignItems: "center", gap: 12, padding: "12px 2px",
                  background: "#fff", border: "none", borderTop: i ? `1px solid ${C.line}` : "none", cursor: "pointer", textAlign: "left", fontFamily: FONT }}>
                <span style={{ width: 16, height: 16, borderRadius: 8, border: `1.5px solid ${on ? C.acc : C.obd}`, display: "inline-flex",
                  alignItems: "center", justifyContent: "center", flex: "none" }}>
                  {on && <span className="qkcc-pop" style={{ width: 8, height: 8, borderRadius: 4, background: C.acc }} />}
                </span>
                <span style={{ flex: 1, minWidth: 0 }}>
                  <span style={{ display: "block", fontSize: 14, color: C.ink, fontWeight: 500 }}>{p.name}</span>
                  {ch === "instagram" && p.instagram && <span style={{ fontSize: 12, color: C.ink3 }}>@{p.instagram.username}</span>}
                </span>
              </button>
            );
          })}
        </div>
        <div style={{ marginTop: 18, display: "flex", justifyContent: "flex-end", gap: 10 }}>
          <Btn kind="text" onClick={() => setPhase(conn ? "connected" : "intro")}>{t("取消")}</Btn>
          <Btn kind="primary" onClick={choose} disabled={!picked || busy}>{busy ? <Ring small /> : null}{t("使用这个主页")}</Btn>
        </div>
        {errLine}
      </div>
    );
  } else if (phase === "checking" || phase === "done") {
    const allDone = phase === "done";
    const good = allDone && !diag;
    body = (
      <div className="qkcc-step" key="check">
        {allDone ? (
          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            <span className="qkcc-ok" style={{ width: 40, height: 40, borderRadius: 20, background: good ? C.ok : C.warn, display: "inline-flex",
              alignItems: "center", justifyContent: "center", flex: "none" }}>
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#fff" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round">
                {good ? <path d="m5 12.5 4.5 4.5L19 7.5" /> : <path d="M12 7v6M12 17h.01" />}
              </svg>
            </span>
            <div style={{ minWidth: 0 }}>
              {title(good ? `${t(name)} ${t("已连接")}` : t("已连接，但有一项需要处理"))}
              {conn?.label ? <div style={{ fontSize: 13, color: C.ink2, marginTop: 2 }}>{conn.label}</div> : null}
            </div>
          </div>
        ) : (
          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            <Ring small />{title(t("正在检查连接"))}
          </div>
        )}
        <div style={{ marginTop: 16, display: "grid", gap: 0 }}>
          {(checks.length ? checks : [{ key: "a" }, { key: "b" }, { key: "c" }] as any[]).map((c: Check, i: number) => (
            <div key={c.key} style={{ display: "flex", alignItems: "center", gap: 10, padding: "9px 0", borderTop: i ? `1px solid ${C.line}` : "none" }}>
              {i < shown && checks.length ? (
                <>
                  <StatusIcon ok={c.ok} />
                  <span className="qkcc-row" style={{ fontSize: 14, color: C.ink, flex: 1 }}>{t(c.label)}</span>
                  {c.detail ? <span className="qkcc-row" style={{ fontSize: 12, color: C.ink3, maxWidth: 180, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{td(c.detail)}</span> : null}
                </>
              ) : (
                <>
                  <span className="qkcc-skel" style={{ width: 20, height: 20, borderRadius: 10, flex: "none" }} />
                  <span className="qkcc-skel" style={{ height: 12, width: `${50 + ((i * 17) % 30)}%` }} />
                </>
              )}
            </div>
          ))}
        </div>
        {allDone && diag && (
          <div className="qkcc-step" style={{ marginTop: 14, paddingTop: 14, borderTop: `1px solid ${C.line}` }}>
            <div style={{ fontSize: 14, fontWeight: 600, color: C.ink }}>{t(diag.title)}</div>
            <div style={{ marginTop: 4, fontSize: 13, color: C.ink2, lineHeight: 1.6 }}>{t(diag.next)}</div>
          </div>
        )}
        {allDone && good && <div className="qkcc-step" style={{ marginTop: 14, fontSize: 13, color: C.ink2, lineHeight: 1.6 }}>{t(pub ? (ch === "wecom_moments" ? MOMENTS_DONE_HINT : PUB_DONE_HINT) : DONE_HINT[ch as ChannelKey])}</div>}
        {allDone && trialNote}
        {allDone && (
          <div className="qkcc-step" style={{ marginTop: 20, display: "flex", justifyContent: "flex-end", gap: 10, flexWrap: "wrap" }}>
            {diag && <Btn onClick={() => selftest(false)} disabled={busy}>{t("重新检查")}</Btn>}
            {diag && diag.action && <Btn onClick={() => doAction(diag.action)} disabled={busy}>{actLabel(diag.action)}</Btn>}
            <Btn kind="primary" onClick={onClose}>{t("完成")}</Btn>
          </div>
        )}
        {errLine}
      </div>
    );
  } else if (phase === "failed") {
    const d = diag || { kind: "other", title: "连接没有完成", next: "请重试", action: "retry" };
    body = (
      <div className="qkcc-step" key="failed">
        <div style={{ display: "flex", gap: 12, alignItems: "flex-start" }}>
          <StatusIcon ok={false} />
          <div style={{ minWidth: 0 }}>
            {title(t(d.title))}
            <div style={{ marginTop: 6 }}>{para(t(d.next))}</div>
          </div>
        </div>
        {(d.code || d.step) && (
          <div style={{ marginTop: 12, marginLeft: 32 }}>
            <button type="button" onClick={() => setShowCode((v) => !v)}
              style={{ cursor: "pointer", background: "transparent", border: "none", padding: 0, fontFamily: FONT, fontSize: 12, color: C.ink3 }}>
              {showCode ? "▾" : "▸"} {t("错误详情")}
            </button>
            {showCode && <div className="qkcc-step" style={{ fontSize: 12, color: C.ink3, marginTop: 4, fontFamily: "monospace" }}>
              {[d.step && `step: ${d.step}`, d.code && `code: ${d.code}`].filter(Boolean).join(" · ")}</div>}
          </div>
        )}
        <div style={{ marginTop: 20, display: "flex", justifyContent: "flex-end", gap: 10, flexWrap: "wrap" }}>
          <Btn kind="text" onClick={() => { setDiag(null); setPhase(conn ? "connected" : "intro"); }}>{t("返回")}</Btn>
          <Btn kind="primary" onClick={() => doAction(d.action)} disabled={busy}>{actLabel(d.action)}</Btn>
        </div>
        {errLine}
      </div>
    );
  } else if (phase === "connected") {
    const okState = (conn?.status || "ok") !== "error";
    const quota = checks.find((c) => c.key === "quota" && c.detail);   // 今日发布额度：后端只在连通检查里实时查
    // TikTok 访问令牌只有 1 天、用前自动续 → 「授权到期」看刷新令牌（1 年）；YouTube（Google）刷新令牌没有固定到期日 → 不显示
    // 快手同 TikTok（刷新令牌 180 天·不续期）；B站访问令牌也是用前自动续、刷新令牌期限官方没写 → 不显示；
    // 公众号凭证 / 企业微信设置没有到期日
    const authExp = conn?.method === "tiktok" ? Number(conn?.assets?.refresh_expires_at || 0)
      : conn?.method === "kuaishou" ? Number(conn?.assets?.refresh_expires_at || 0)
        : ["youtube", "bilibili", "credentials", "wecom"].includes(String(conn?.method || "")) ? 0 : Number(conn?.expires_at || 0);
    const ma: any = conn?.assets || {};
    const range = (xs: any, none: string) => (Array.isArray(xs) && xs.length ? xs.join(getLang() === "zh" ? "、" : ", ") : t(none));
    body = (
      <div className="qkcc-step" key="conn">
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <span style={{ width: 8, height: 8, borderRadius: 4, background: okState ? C.ok : C.warn }} />
          {title(okState ? t("已连接") : t("连接异常"))}
        </div>
        <div style={{ marginTop: 12, display: "grid", gap: 0, fontSize: 13 }}>
          {[
            ...(conn?.method === "wecom" ? [] : [[conn?.method === "youtube" ? t("频道") : t("账号"), conn?.label || "—"]]),
            [t("接入方式"), conn?.method === "facebook" ? t("Facebook 授权") : conn?.method === "threads" ? t("Threads 授权")
              : conn?.method === "tiktok" ? t("TikTok 授权") : conn?.method === "youtube" ? t("Google 授权")
                : conn?.method === "bilibili" ? t("B站授权") : conn?.method === "kuaishou" ? t("快手授权")
                : conn?.method === "credentials" ? t("公众号开发者凭证") : conn?.method === "wecom" ? t("本机企业微信应用") : t("机器人令牌")],
            ...(conn?.method === "wecom" ? [[t("发表成员"), range(ma.sender_userids, "应用可见范围内全部成员")],
              [t("客户标签"), range(ma.tag_ids, "不限（对成员的客户公开）")]] : []),
            [t("连接日期"), fmtDate(conn?.connected_at) || "—"],
            ...(authExp ? [[t("授权到期"), fmtDate(authExp)]] : []),
            ...(conn?.last_check?.at ? [[t("最近检查"), `${fmtDate(conn.last_check.at)} · ${conn.last_check.ok ? t("正常") : t("有问题")}`]] : []),
            ...(pub && quota ? [[isYouTube ? t("今日发布名额") : t("今日发布额度"), `${quota.detail}`]] : []),
          ].map(([k, v], i) => (
            <div key={String(k)} style={{ display: "flex", padding: "9px 0", borderTop: i ? `1px solid ${C.line}` : "none" }}>
              <span style={{ width: 96, color: C.ink3, flex: "none" }}>{k}</span>
              <span style={{ color: C.ink, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis" }}>{v}</span>
            </div>
          ))}
        </div>
        {ttNotes}
        {trialNote}
        <div style={{ marginTop: 20, display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center" }}>
          <Btn kind="danger" onClick={disconnect} disabled={busy}>{t("断开连接")}</Btn>
          <span style={{ flex: 1 }} />
          {isMeta && <Btn onClick={startMeta} disabled={busy || !opt?.available}>{t("重新授权")}</Btn>}
          {isForm && <Btn onClick={openForm} disabled={busy || !opt?.available}>{ch === "wechat_mp" ? t("重新填写") : t("修改设置")}</Btn>}
          <Btn kind="primary" onClick={() => selftest(false)} disabled={busy}>{t("检查连接")}</Btn>
        </div>
        {errLine}
      </div>
    );
  }

  return (
    <div className="qkcc-root qkcc-ov" onMouseDown={(e) => { if (e.target === e.currentTarget && phase !== "authorizing") onClose(); }}
      style={{ position: "fixed", inset: 0, zIndex: 100500, display: "flex", alignItems: "center", justifyContent: "center",
        padding: 24, background: "rgba(20,18,30,.28)", fontFamily: FONT }}>
      <div role="dialog" aria-modal="true" aria-label={t(name)} className="qkcc-md"
        style={{ width: "min(460px,94vw)", maxHeight: "90vh", overflowY: "auto", background: "#fff", color: C.ink,
          border: `1px solid ${C.bd}`, borderRadius: 14, padding: "20px 24px 22px", boxShadow: "0 12px 32px rgba(20,18,40,.12)" }}>
        {header}
        {body}
      </div>
    </div>
  );
}

/** 打开连接向导（自带挂载点·关闭即卸载）。返回关闭函数。 */
export function openChannelConnect(channel: ChannelKey, opts: { onChange?: () => void; onClose?: () => void } = {}): () => void {
  if (typeof document === "undefined") return () => { /* SSR no-op */ };
  const host = document.createElement("div");
  host.setAttribute("data-qk-channel-connect", channel);
  document.body.appendChild(host);
  const root = createRoot(host);
  let closed = false;
  const close = () => {
    if (closed) return;
    closed = true;
    try { root.unmount(); } catch { /* ignore */ }
    host.remove();
    opts.onClose?.();
  };
  root.render(<ChannelConnectModal channel={channel} onClose={close} onChange={opts.onChange} />);
  return close;
}

/** 打开发布渠道向导（Facebook 主页 / Instagram / Threads / TikTok / YouTube·自带挂载点·关闭即卸载）。返回关闭函数。
 *  确定性动作：系统状态「发布渠道」卡与内容中心「去连接 / 检查连接」都走这里，绝不交给 AI。 */
export function openPublishConnect(platform: PublishKey, opts: { onChange?: () => void; onClose?: () => void; demo?: boolean; autoCheck?: boolean } = {}): () => void {
  if (typeof document === "undefined") return () => { /* SSR no-op */ };
  const host = document.createElement("div");
  host.setAttribute("data-qk-publish-connect", platform);
  document.body.appendChild(host);
  const root = createRoot(host);
  let closed = false;
  const close = () => {
    if (closed) return;
    closed = true;
    try { root.unmount(); } catch { /* ignore */ }
    host.remove();
    opts.onClose?.();
  };
  root.render(<PublishConnectModal platform={platform} onClose={close} onChange={opts.onChange} demo={opts.demo} autoCheck={opts.autoCheck} />);
  return close;
}

/** 渠道卡用的一句状态（「已连接 · 主页名」/「未连接」），给调用方省一次判断。 */
export function channelConnectSummary(conn: Conn | undefined): string {
  if (!conn) return t("未连接");
  return conn.status === "error" ? t("连接异常") : (conn.label ? `${t("已连接")} · ${conn.label}` : t("已连接"));
}
