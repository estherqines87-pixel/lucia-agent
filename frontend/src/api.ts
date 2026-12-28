// ============================================================
// 统一数据层
//   · API_BASE 来自 VITE_API_BASE；为空 = 纯演示模式（不发请求，组件用 fallback 数据）
//   · 登录拿 token → 存 localStorage → 后续请求带 X-Session-Token（后端 CORS 已放行）
//   · 每个端点失败/未配后端 → 抛错，组件层用 useApiData 优雅回落演示数据
//   · 对话 /api/secretary/ask 需独立 X-Secretary-Token，不能暴露前端，故不在此封装
//     （对话接真后端需后端补一个会话鉴权的对话端点，见部署说明）
// 端点与字段以后端 dashboard_api.py 为准。
// ============================================================
import { useEffect, useState } from "react";
import { getLang, retryTranslations, t, setTranslateFn } from "./i18n";
import { resetCurrency, setCurrency, setCurrencyLoader } from "./money";   // E4-2 企业本币：读 /me 时顺手交给金额格式化（换账号即回人民币）
import type { components as _ApiSchemas } from "./api-types.gen";   // 内容中心请求体类型（OpenAPI 生成）
import type { UpDeps, UpView } from "./chunkUpload";   // 分片续传的网络依赖类型（对话中枢大文件同用）
type ApiVersionInfo = _ApiSchemas["schemas"]["VersionInfo"];   // /api/version 形状：version(后端自身)+client_version(最新客户端)

// 后端地址：桌面应用 / 私有化部署「运行时可配」(localStorage 优先)；网页端回落构建期 VITE_API_BASE。每个客户的桌面应用
// 连各自的私有实例域名——这是私有化交付的关键开关（应用首启填一次即可）。桌面版判定（electron preload 注入
// window.qkDesktop）。桌面版**绝不**回落构建期烤进的地址——那是网页/中央地址；每台桌面首启必须自己填**自己的私有实例域名
// **，否则会连到中央演示站、用自己账号验不过（登录死锁）。仅网页版回落构建期 VITE_API_BASE。
const _isDesktopApp: boolean = (() => { try { return !!(window as any).qkDesktop; } catch { return false; } })();
const API_BASE_FALLBACK: string = _isDesktopApp ? "" : ((import.meta as any).env?.VITE_API_BASE || "");
const API_BASE_KEY = "qk_api_base";
let _srvVer = "";   // 后端真实版本（/api/version 拉到后缓存·新前端配旧后端时按版本降级）
function _verCmp(a: string, b: string): number {
  const pa = String(a).split(".").map((x) => parseInt(x, 10) || 0), pb = String(b).split(".").map((x) => parseInt(x, 10) || 0);
  for (let i = 0; i < Math.max(pa.length, pb.length); i++) { const d = (pa[i] || 0) - (pb[i] || 0); if (d) return d; }
  return 0;
}
// 公开演示版（npm run build:demo）：后端地址恒为空——不读本机记住的地址，构建期地址也已强制为空 → 全站走内置演示数据、不发请求
let API_BASE: string = __PUBLIC_DEMO__ ? "" : (() => {
  try { return localStorage.getItem(API_BASE_KEY) || API_BASE_FALLBACK; } catch { return API_BASE_FALLBACK; }
})();

/** 当前后端地址（空=未配，桌面端首启需填）。 */
export function getApiBase(): string { return API_BASE; }
/** 设置后端地址（桌面端「服务器设置」用）；去尾斜杠、持久化到本地。空=清除回落构建期默认。 */
export function setApiBase(url: string): void {
  if (__PUBLIC_DEMO__) return;   // 公开演示版不连任何后端
  API_BASE = (url || "").trim().replace(/\/+$/, "");
  try { API_BASE ? localStorage.setItem(API_BASE_KEY, API_BASE) : localStorage.removeItem(API_BASE_KEY); }
  catch { /* 隐私模式/无 storage */ }
}

const TOKEN_KEY = "qk_session_token";
let _token = "";
try { _token = __PUBLIC_DEMO__ ? "" : localStorage.getItem(TOKEN_KEY) || ""; } catch { /* 隐私模式/无 storage */ }
// 当前登录角色缓存（useMyRole 用）：换 token 即清，防 A 登出 B 登入沿用 A 的角色
let _meRole: string | null = null;
let _mePromise: Promise<string> | null = null;

export const hasBackend = () => !!API_BASE;
export const isLoggedIn = () => !!_token;

export function setToken(t: string) {
  const hadToken = !!_token;
  _token = t || "";
  _meRole = null; _mePromise = null;
  resetCurrency();   // E4-2：换账号 / 退出 → 本币回人民币，下次用到时重读
  try { t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY); } catch { /* ignore */ }
  if (t && !hadToken) retryTranslations();   // 登录成功→放行此前 401 拦下的运行时翻译
  if (t && !hadToken) syncDesktopUpdateFeed();   // 更新闸：登录成功→换签名更新源交给主进程
}

// 更新闸：桌面端登录后向后端换「带签名通行证的更新源」，经 preload 交给 electron 主进程。失败静默（闸未开/老后端无端点=
// 保持公开源行为）；非桌面/未登录直接跳过。(误伤正常客户比漏拦停用客户严重100倍):
// ①通行证 24h 到期,原先只在登录瞬间同步一次 → **常驻托盘的 App 过一天就永久失去更新能力**;
// ②同步失败不重试 → 一次网络抖动=这台机器再也拿不到更新。
// 改成:失败重试 + 每 6 小时定时续证(远小于 24h TTL,留足冗余)。
let _feedTimer: any = null;
export async function syncDesktopUpdateFeed(retry = 2): Promise<void> {
  try {
    const d: any = (window as any).qkDesktop;
    if (!d?.setUpdateFeed || !_token || !API_BASE) return;
    const r: any = await req("/api/dashboard/desktop-feed");
    if (r?.url) await d.setUpdateFeed(String(r.url));
  } catch (e: any) {
    // 老后端无此端点(404)→ 不用重试,沿用默认源;其余(网络/5xx)退避重试
    if (retry > 0 && e?.status !== 404) {
      setTimeout(() => { syncDesktopUpdateFeed(retry - 1); }, 20000);
    }
  }
  if (!_feedTimer) {   // 续证心跳:6h 一次(证 24h 过期·三倍冗余)
    try { _feedTimer = setInterval(() => { syncDesktopUpdateFeed(1); }, 6 * 60 * 60 * 1000); }
    catch { /* ignore */ }
  }
}
// 会话恢复场景（App 重开时已登录·不会走 setToken）：加载后补一次
try { if (_token) setTimeout(() => { syncDesktopUpdateFeed(); }, 2500); } catch { /* ignore */ }

// 断供拦截：req() 收到 402（欠费/远程停用/企业被停）时调此回调 → 全屏拦截层显示。SuspendGate 注册。
let _onSuspended: ((msg: string) => void) | null = null;
export function setSuspendHandler(fn: (msg: string) => void) { _onSuspended = fn; }
// 会话过期(401)全局出口——原先只清 token 抛错，用户看到的是「网络异常」假象。
let _onAuthExpired: (() => void) | null = null;
export function setAuthExpiredHandler(fn: () => void) { _onAuthExpired = fn; }

// ── 高危操作再验身──────────────────────────────
// 后端对删除账户/权限开关/团队管理/老板直办改价/审批批准/积分·CDK/移出受信任设备等端点要求
// 「最近 10 分钟内验过身」，没验过回 428 + X-QK-Reauth。统一一个 withReauth()：被拦 → 弹小框输验证器码或密码
// （ReauthHost 注册的处理器）→ 验过自动重放原请求一次。别在十几处各写一套。
let _onReauth: ((mode: string) => Promise<boolean>) | null = null;
export function setReauthHandler(fn: ((mode: string) => Promise<boolean>) | null) { _onReauth = fn; }
// 老板强制二次验证：会话被标「须先去开启」时任何业务请求回 428 + X-QK-2FA-Setup → 打开「个人资料 › 账户」
let _onTwofaSetup: (() => void) | null = null;
export function setTwofaSetupHandler(fn: (() => void) | null) { _onTwofaSetup = fn; }
export async function withReauth<T>(run: () => Promise<T>): Promise<T> {
  try { return await run(); }
  catch (e: any) {
    if (e?.status !== 428 || !e?.reauth || !_onReauth) throw e;
    const ok = await _onReauth(String(e.reauthMode || "password"));
    if (!ok) { const c: any = new Error("reauth-cancelled"); c.status = 428; c.reauth = true; c.cancelled = true; c.detail = e.detail; throw c; }
    return await run();   // 验过身只重放一次；再被 428 就原样抛出（不无限弹框）
  }
}

// 非 GET 默认**不重试**——充值/CDK/审批这类 POST 在「后端可能已执行成功」的超时/断网场景下重试=重复执行（真金白银双倍到
// 账）。确需重试的写操作显式传 retries。
const _FRAMEWORK_DETAIL = /^(Not Found|Internal Server Error|Bad Gateway|Service Unavailable|Gateway Timeout|Method Not Allowed)$/i;
/** 后端 detail → 显示安全的字符串：字符串原样；dict 取 message+清单；数组拼行；兜底 JSON 截断。 */
function _detailText(d: any): string {
  if (typeof d === "string") return d;
  // FastAPI 的 422 校验错误是 [{loc, msg, type}, …]（英文·字段路径）——原来逐个 JSON.stringify 原样上屏
  if (Array.isArray(d) && d.length && d.every((x) => x && typeof x === "object" && "loc" in x && "msg" in x && "type" in x)) {
    return "提交的内容格式不对，请检查后再试";
  }
  if (Array.isArray(d)) return d.map((x) => _detailText(x)).join("；").slice(0, 400);
  if (d && typeof d === "object") {
    const msg = typeof d.message === "string" ? d.message : "";
    const items = Array.isArray(d.blocked) ? d.blocked : (Array.isArray(d.notes) ? d.notes : []);
    const tail = items.filter((x: any) => typeof x === "string").join("、");
    const out = [msg, tail].filter(Boolean).join("：");
    if (out) return out;
    try { return JSON.stringify(d).slice(0, 300); } catch { return "请求失败，请重试"; }
  }
  return String(d ?? "");
}

async function req(path: string, opts: { method?: string; body?: any; auth?: boolean; retries?: number; timeout?: number; headers?: Record<string, string> } = {}): Promise<any> {
  if (!API_BASE) throw new Error("no-backend");
  const { method = "GET", body, auth = true, retries = method === "GET" ? 2 : 0, timeout = 15000 } = opts;
  const headers: Record<string, string> = { "Content-Type": "application/json", ...(opts.headers || {}) };
  if (auth && _token) headers["X-Session-Token"] = _token;
  let lastErr: any;
  for (let attempt = 0; attempt <= retries; attempt++) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeout);  // 防后端卡住请求永久挂起
    try {
      const r = await fetch(`${API_BASE}${path}`, {
        method, headers,
        body: body !== undefined ? JSON.stringify(body) : undefined,
        credentials: "include", signal: ctrl.signal,
      });
      clearTimeout(timer);
      if (r.status === 401) { setToken(""); try { _onAuthExpired?.(); } catch { /* ignore */ } const e: any = new Error("session-expired"); e.status = 401; throw e; }  // 会话过期→清token+回登录页
      if (r.status === 402) {  // 断供（欠费/远程停用/企业被停）→ 触发全屏拦截层，不让各组件白屏报错
        let msg = "服务已暂停，请联系服务提供商。";
        try { const b = await r.json(); if (b?.detail) msg = _detailText(b.detail); } catch { /* ignore */ }
        // 分型以后端 X-QK-402 头为权威（suspend=断供）——原来靠中文正则 /积分/ 猜，英文/马来语客户积分不足会被误判成断供全屏拦死。
        // 头缺席（旧后端）才回落正则。
        const kind = (r.headers && r.headers.get && r.headers.get("X-QK-402")) || "";
        const isPoints = kind ? kind !== "suspend" : /积分/.test(msg);
        if (!isPoints) _onSuspended?.(msg);
        const e: any = new Error(isPoints ? "points-insufficient" : "instance-suspended");
        e.status = 402; e.detail = msg; if (!isPoints) e.suspended = true; throw e;
      }
      if (!r.ok) {
        const e: any = new Error(`HTTP ${r.status}`); e.status = r.status;
        // detail 必须是显示安全的字符串——上线闸 409 返回结构化 dict，原样塞给 toast会让 React 渲染对象整树崩（原先全站无错误边
        // 界=白屏）。对象在此统一转人话。
        // 框架默认的英文报错（没人写过说明的 404 / 500：Not Found / Internal Server Error…）不算「后端给的说明」——原来各处
        // `e.detail || "中文兜底"` 拿到的是这句英文，设置页 MCP / 个人资料 / 内容中心读失败就直接显示英文。
        try { const b = await r.json(); if (b?.detail) { const d = _detailText(b.detail); if (!_FRAMEWORK_DETAIL.test(d.trim())) e.detail = d; } } catch { /* 无 body 忽略 */ }
        // Argus 紧急锁定：423 = 系统临时锁定（员工会话 / 导出 / 发布暂停）——绝不能落成「账号或密码错误」
        if (r.status === 423) { e.locked = true; if (!e.detail) e.detail = "系统已临时锁定，请联系老板。"; }
        // 二次验证批：428「需要第二步」按头分型——登录第二步(X-QK-2FA) / 高危操作再验身(X-QK-Reauth) /老板强制须先开启
        // (X-QK-2FA-Setup)。头缺席（旧后端/跨站没 expose）= 都为 false，按普通 428 处理。
        if (r.status === 428) {
          try {
            const h = r.headers;
            e.twofa = h.get("X-QK-2FA") === "1";
            e.reauth = h.get("X-QK-Reauth") === "1";
            e.reauthMode = h.get("X-QK-Reauth-Mode") || "";
            e.twofaSetup = h.get("X-QK-2FA-Setup") === "1";
          } catch { /* ignore */ }
          if (e.twofaSetup) { try { _onTwofaSetup?.(); } catch { /* ignore */ } }
        }
        throw e;
      }
      return await r.json();
    } catch (err: any) {
      clearTimeout(timer);
      lastErr = err;
      if (err?.status && err.status < 500 && err.status !== 408) throw err;  // 业务错(4xx)不重试；网络错/超时/5xx 才退避重试
      if (attempt < retries) await new Promise((res) => setTimeout(res, 400 * (attempt + 1)));
    }
  }
  throw lastErr;
}
// 那批面板（bizApi.ts）用同一个请求函数（401 / 402 / 428 / 423 分型与重试口径完全一致）
export const apiRequest = req;

/** （隔离区与演练）各面板用的通用请求（与 api 对象同一套会话 / 402 / 428 / 重试处理）——逻辑在 isolationApi.ts。 */
export function apiReq(path: string, opts: { method?: string; body?: any; retries?: number; timeout?: number } = {}): Promise<any> {
  return req(path, opts);
}

// 密码强度（镜像后端 webauth.password_problem：≥8 位 + 大写/小写/数字/符号四选三）；合规→""
export function pwProblem(pw: string): string {
  if (/[\uFF01-\uFF5E\u3000]/.test(pw || "")) return t("密码里有全角字符（中文输入法的 ！＠＃ 等）——请切到英文输入法重新输入");
  if ((pw || "").length < 8) return t("密码至少 8 位");
  const kinds = [/[a-z]/, /[A-Z]/, /\d/, /[^A-Za-z0-9\s]/].filter((re) => re.test(pw)).length;
  if (kinds < 3) return t("密码需含大写、小写、数字、符号中的至少 3 类");
  return "";
}

// 全局信号（图标显示点呼吸）——只数真正让 AI 干活的请求（对话/多任务/深度研究）；翻译、轮询、口令判断这类后台小请求不数，
// 免得一直闪。
let _aiBusy = 0;
const _aiSubs = new Set<(n: number) => void>();
const _aiEmit = () => _aiSubs.forEach((f) => { try { f(_aiBusy); } catch { /* 订阅方出错不影响请求 */ } });
export function onAiActivity(fn: (n: number) => void): () => void {
  _aiSubs.add(fn); fn(_aiBusy);
  return () => { _aiSubs.delete(fn); };
}
export async function trackAi<T>(run: () => Promise<T>): Promise<T> {
  _aiBusy += 1; _aiEmit();
  try { return await run(); } finally { _aiBusy = Math.max(0, _aiBusy - 1); _aiEmit(); }
}

export const api = {
  // 连接中心：各家连接一页看（只老板·后端归一各模块原有状态接口）
  connectionsOverview: () => req("/api/dashboard/connections/overview"),
  // 鉴权
  // code=二次验证第二步（验证器 6 位码或恢复码）：后端 428 + X-QK-2FA 后登录卡再带着码重发
  login: (account: string, password: string, code = "") =>
    req("/api/auth/login", { method: "POST", body: { account, password, ...(code ? { code } : {}) }, auth: false })
      .then((r) => { try { if (r?.token) localStorage.setItem("qk_account", account); } catch { /* ignore */ } return r; }),
  // 高危操作再验身：开了二次验证给 code，没开的给 password → 会话 10 分钟内高危端点放行
  reauth: (b: { code?: string; password?: string }) => req("/api/auth/reauth", { method: "POST", body: b }),
  // E4-2：/me 带企业本币 currency（旧后端没有 = 人民币）——谁读 /me 都顺手交给 money.ts，前端只此一处取
  me: () => req("/api/auth/me").then((r: any) => { setCurrency(r?.currency); return r; }),
  logout: () => req("/api/auth/logout", { method: "POST" }),
  changePassword: (oldPw: string, newPw: string) =>
    req("/api/auth/change-password", { method: "POST", body: { old: oldPw, new: newPw } }),
  registerEnterprise: (b: any) => req("/api/auth/register-enterprise", { method: "POST", body: b, auth: false }),
  registerEmployee: (b: any) => req("/api/auth/register-employee", { method: "POST", body: b, auth: false }),
  sendCode: (account: string, purpose: "register" | "reset") =>
    req("/api/auth/send-code", { method: "POST", body: { account, purpose }, auth: false }),
  resetPassword: (account: string, code: string, newPw: string) =>
    req("/api/auth/reset-password", { method: "POST", body: { account, code, new: newPw }, auth: false }),
  feishuClaimCode: () => req("/api/auth/feishu/claim-code", { method: "POST" }),

  // 客户端最新版本（桌面「检查更新」真实比对·公开无鉴权）
  // 后端自身版本在 `version`（才有）；更老的后端只回 `client_version`（它在客户机上是「最新客户端版本」不是后端版本·没配
  // 时落 =按旧后端处理，不会误判成新）。原来只读 r.version 而后端从未回过这个键 → backendAtLeast 恒假 → 通知「点一条读一
  // 条」永远不发请求。
  clientVersion: async (): Promise<ApiVersionInfo> => {
    const r: any = await req("/api/version", { auth: false });
    const v = r?.version ?? r?.client_version;
    if (v) _srvVer = String(v);
    return r;
  },
  // 新网页会先于客户机后端上线——需要分版本行为的地方问这一句（拿不到版本=按旧后端处理）
  backendAtLeast: async (v: string): Promise<boolean> => {
    if (!_srvVer) { try { await api.clientVersion(); } catch { /* 拿不到就当旧的 */ } }
    return !!_srvVer && _verCmp(_srvVer, v) >= 0;
  },
  // 更新闸：登录后换「带签名通行证的桌面更新源」（闸未开时后端回公开地址=零变化）
  desktopFeed: () => req("/api/dashboard/desktop-feed"),
  // AI 同事真实在线状态（并发 ping 各 agent /health）
  agentsStatus: () => req("/api/dashboard/agents-status"),
  // category 可空（固定值见后端 feedback_relay.CATEGORIES）；旧后端忽略多出来的字段
  feedback: (text: string, category = "") => req("/api/dashboard/feedback", { method: "POST", body: category ? { text, category } : { text } }),
  onboarding: () => req("/api/dashboard/onboarding"),
  onboardingUploadedDone: () => req("/api/dashboard/onboarding/uploaded-done", { method: "POST" }),
  // 静默上报客户端异常 → 后台暗线告警 （客户无感）。fire-and-forget，永不抛、永不弹。
  reportError: (where: string, detail: string) => {
    if (!API_BASE || !_token) return;   // 未登录/未连后端不上报（也无处报）
    try {
      const headers: Record<string, string> = { "Content-Type": "application/json", "X-Session-Token": _token };
      // 用 fetch 直发、不走 req（不重试、不抛、不参与断供拦截）——绝不干扰用户当前操作
      fetch(`${API_BASE}/api/dashboard/client-error`, {
        method: "POST", headers, credentials: "include",
        body: JSON.stringify({ where: String(where).slice(0, 60), detail: String(detail).slice(0, 300) }),
      }).catch(() => {});
    } catch { /* 上报失败静默吞掉 */ }
  },
  // 界面出错的「位置与类型」→ 本机后端（由它清洗、去重、按老板的开关决定发不发给服务方）。只有四个固定字段（页面名 / 组件
  // 名 / 错误类型 / 版本号）——没有任何地方放错误原文、用户输入。fire-and-forget，永不抛。
  reportUiError: (page: string, comp: string, etype: string, ver: string) => {
    if (!API_BASE || !_token) return;   // 未登录/未连后端不上报
    try {
      const headers: Record<string, string> = { "Content-Type": "application/json", "X-Session-Token": _token };
      fetch(`${API_BASE}/api/dashboard/ui-error`, {
        method: "POST", headers, credentials: "include",
        body: JSON.stringify({ page: String(page).slice(0, 40), comp: String(comp).slice(0, 40),
                               etype: String(etype).slice(0, 40), ver: String(ver).slice(0, 32) }),
      }).catch(() => {});
    } catch { /* 上报失败静默吞掉 */ }
  },
  onboardingFeishuRegistered: () => req("/api/dashboard/onboarding/feishu-registered", { method: "POST" }),
  onboardingSkipFeishu: () => req("/api/dashboard/onboarding/skip-feishu", { method: "POST" }),
  // 飞书开箱：6 应用规格(权限JSON/回调地址/已配状态) + 凭证回传校验热生效
  feishuSetup: () => req("/api/dashboard/feishu/setup"),
  // 换飞书凭证=换整台机器的飞书身份 → 高危，后端要再验身（withReauth 统一弹框重放）
  feishuSaveCredentials: (items: any[]) =>
    withReauth(() => req("/api/dashboard/feishu/credentials", { method: "POST", timeout: 60000, body: { items } })),
  // 一键拉/补 AI 团队群：建群+拉bot+拉已绑飞书的老板，幂等
  feishuTeamChat: () => req("/api/dashboard/feishu/team-chat", { method: "POST", body: {}, timeout: 60000 }),
  // 语音转写（桌面端 Web Speech 不可用→录音传后端 whisper）。用 FormData，走独立 fetch。
  transcribe: async (blob: Blob): Promise<string> => {
    if (!API_BASE) throw new Error("no-backend");
    const fd = new FormData();
    fd.append("audio", blob, "voice.webm");
    const headers: Record<string, string> = {};
    if (_token) headers["X-Session-Token"] = _token;
    const r = await fetch(`${API_BASE}/api/dashboard/transcribe`, { method: "POST", headers, body: fd, credentials: "include" });
    if (r.status === 401) { setToken(""); const e: any = new Error("session-expired"); e.status = 401; throw e; }
    if (!r.ok) { const e: any = new Error(`HTTP ${r.status}`); e.status = r.status; throw e; }
    return (await r.json())?.text || "";
  },

  // 各模块真数据（GET）
  summary: () => req("/api/dashboard/summary"),
  roiToday: () => req("/api/dashboard/roi-today"),   // 获得感看板:AI 今日真实办件数
  notifications: () => req("/api/dashboard/notifications"),  // AI 主动事件(出图完成/紧急阻塞/审批)·前端轮询弹桌面通知
  notifyCenter: () => req("/api/dashboard/notify-center"),   // 通知中心:历史可回溯+未读数(铃铛)
  notifyCenterRead: async (id?: number) => {
    // 旧后端不认 id=整体标已读、其余未读角标全没 → 旧后端时只读这一条就不发请求（本地已读即可）
    if (id && !(await api.backendAtLeast("1.3.69"))) return { ok: true, local: true };
    return req("/api/dashboard/notify-center/read", { method: "POST", body: id ? { id } : {} });
  },  // 不带 id=全部已读；带 id=只读这一条
  notifyCenterDelete: (id: number) => req("/api/dashboard/notify-center/delete", { method: "POST", body: { id } }),  // 删一条
  notifyCenterClear: () => req("/api/dashboard/notify-center/clear", { method: "POST", body: {} }),  // 清空全部
  autoMemList: () => req("/api/dashboard/auto-memory"),                                              // 自动记忆目录
  autoMemUpdate: (id: number, content: string) => req("/api/dashboard/auto-memory/update", { method: "POST", body: { id, content } }),
  autoMemDelete: (id: number) => req("/api/dashboard/auto-memory/delete", { method: "POST", body: { id } }),
  autoMemTouch: (id: number) => req("/api/dashboard/auto-memory/touch", { method: "POST", body: { id } }),   // 过期条目点「仍有效」捞回
  // 已接入的 MCP（首批只读：公司文件服务器 / 云存储·老板专属）。新增服务器只能服务方随版本登记——这里没有「添加」。
  mcpServers: (refresh = false) => req(`/api/dashboard/mcp/servers${refresh ? "?refresh=1" : ""}`, { timeout: 30000 }),
  mcpSetEnabled: (id: string, on: boolean) =>
    req(`/api/dashboard/mcp/servers/${encodeURIComponent(id)}/enabled`, { method: "POST", body: { on } }),
  // 换/清云存储凭证＝高危 → 后端要先再验身，withReauth 统一弹框重放
  mcpSaveCloud: (b: { endpoint: string; region: string; access_key_id: string; secret_access_key: string; path_style: boolean; buckets: string[] }) =>
    withReauth(() => req("/api/dashboard/mcp/cloud", { method: "POST", body: b, timeout: 40000 })),
  mcpClearCloud: () => withReauth(() => req("/api/dashboard/mcp/cloud/clear", { method: "POST", body: {} })),

  trends: () => req("/api/dashboard/trends"),               // 海外热门话题(每日30条·未接入 enabled=false 不露窗)
  translate: (texts: string[], to = "en") => req("/api/i18n/translate", { method: "POST", body: { texts, to } }),  // 数据值实时翻译(td 用)
  // 飞书自动配置引擎的判断桥（桌面端主进程转来·Jev）：kind=pick/state/error
  rpaJudge: (kind: string, payload: any) =>
    req("/api/dashboard/rpa/judge", { method: "POST", timeout: 4500, retries: 0, body: { kind, ...(payload || {}) } }),
  subscription: () => req("/api/dashboard/subscription"),
  employeeMonitor: (days = 7) => req(`/api/dashboard/employee-monitor?days=${days}`),
  // 待我审批（风控拦下的大额/特批单·boss 一键批/驳）
  approvalsList: (all = 0) => req(`/api/dashboard/approvals?all=${all}`),
  // 组织架构：审批中心四组（mine 待我审批 / requested 我发起的 / team 我团队发起的·只读 / all 全部·老板）
  approvalsBox: (box: "mine" | "requested" | "team" | "all", all = 1) =>
    req(`/api/dashboard/approvals?box=${encodeURIComponent(box)}&all=${all}`),
  // 上级看团队（只看工作元数据·绝不含聊天原文）；teamMe=要不要显示「审批中心 / 我的团队」
  teamMe: () => req("/api/dashboard/team/me", { retries: 0 }),
  teamOverview: (days = 7, userId?: number) =>
    req(`/api/dashboard/team/overview?days=${days}${userId != null ? `&user_id=${Number(userId)}` : ""}`),
  approvalsVersion: () => req("/api/dashboard/approvals/version"),
  // 一句话搜所有东西（本机检索·按人过滤）
  searchEverything: (q: string) => req(`/api/dashboard/search/everything?q=${encodeURIComponent(q)}`),
  // 一张单的全文与明细（价格导入 / 改价单的明细·老板看全了再批）
  approvalDetail: (ticket: number) => req(`/api/dashboard/approvals/detail/${Number(ticket)}`, { retries: 0 }),
  // 审批续办产出、渠道里没能直接给到的文件（暂存 7 天·经办人本人与老板能下）——不用再发一遍原话
  approvalFiles: (ticket: number) => req(`/api/dashboard/approvals/files/${Number(ticket)}`, { retries: 0 }),
  // 权限设置（c）：老板按角色 / 按人勾选能力（改动要再验身）
  capabilities: () => req("/api/dashboard/capabilities"),
  setRoleCapability: (role: string, group: string, allowed: boolean | null) =>
    withReauth(() => req("/api/dashboard/capabilities/role", { method: "POST", body: { role, group, allowed } })),
  setPersonCapability: (user_id: number, group: string, allowed: boolean | null) =>
    withReauth(() => req("/api/dashboard/capabilities/person", { method: "POST", body: { user_id, group, allowed } })),
  // 组织架构：额度（角色级 + 个人级·poc_pharma/quota_api.py）——只老板，改动要再验身；limit=null = 清除
  quotaView: () => req("/api/dashboard/quota"),
  setRoleQuota: (role: string, item: string, limit: number | null) =>
    withReauth(() => req("/api/dashboard/quota/role", { method: "POST", body: { role, item, limit } })),
  setPersonQuota: (user_id: number, item: string, limit: number | null) =>
    withReauth(() => req("/api/dashboard/quota/person", { method: "POST", body: { user_id, item, limit } })),
  // 自动化治理（poc_pharma/governance_api.py）：自动化分级 / 熔断 / 大额线 / 审批规则——写操作只老板且要再验身
  govOverview: () => req("/api/dashboard/governance/overview"),
  govSetActionRisk: (key: string, level: string | null) =>
    withReauth(() => req("/api/dashboard/governance/action-risk", { method: "POST", body: { key, level } })),
  govSetRiskLine: (line: number | null) =>
    withReauth(() => req("/api/dashboard/governance/risk-line", { method: "POST", body: { line } })),
  govSetBreaker: (category: string, per_hour: number | null, per_day: number | null) =>
    withReauth(() => req("/api/dashboard/governance/breaker", { method: "POST", body: { category, per_hour, per_day } })),
  govResumeBreaker: (category: string) =>
    withReauth(() => req("/api/dashboard/governance/breaker/resume", { method: "POST", body: { category } })),
  govRules: () => req("/api/dashboard/governance/rules"),
  govSaveRule: (b: _ApiSchemas["schemas"]["GovRuleBody"]) =>
    withReauth(() => req("/api/dashboard/governance/rules", { method: "POST", body: b })),
  // AI 工作日志（老板 / 经理看全公司·其他人只看与自己有关的）+ 通知中心「可撤销的自动操作」
  aiWorklog: (q: { days?: number; uid?: number; category?: string; undoable?: boolean } = {}) => {
    const qs = new URLSearchParams();
    if (q.days) qs.set("days", String(q.days));
    if (q.uid) qs.set("uid", String(q.uid));
    if (q.category) qs.set("category", q.category);
    if (q.undoable) qs.set("undoable", "true");
    const s = qs.toString();
    return req(`/api/dashboard/ai-worklog${s ? `?${s}` : ""}`);
  },
  aiWorklogUndo: (id: number) => req(`/api/dashboard/ai-worklog/${id}/undo`, { method: "POST", body: {} }),
  aiWorklogValue: (days = 7) => req(`/api/dashboard/ai-worklog/value?days=${days}`),
  // 组织架构（只是数据，不改任何判定·poc_pharma/org_api.py）：写操作与导入只老板且要再验身 → withReauth
  orgTree: () => req("/api/dashboard/org/tree"),
  // 组织设置（审批方式 逐级 / 直达 · 超时自动上送小时数 0=只催办）——改动只老板且要再验身
  orgSettings: () => req("/api/dashboard/org/settings"),
  orgSetSettings: (b: _ApiSchemas["schemas"]["OrgSettingsBody"]) =>
    withReauth(() => req("/api/dashboard/org/settings", { method: "POST", body: b })),
  orgSetPerson: (b: _ApiSchemas["schemas"]["PersonBody"]) =>
    withReauth(() => req("/api/dashboard/org/person", { method: "POST", body: b })),
  orgDept: (b: _ApiSchemas["schemas"]["DeptOpBody"]) =>
    withReauth(() => req("/api/dashboard/org/departments", { method: "POST", body: b })),
  orgImportBatches: () => req("/api/dashboard/org/import/batches"),
  // 变更记录（只老板·近 N 天组织 / 额度 / 下发 / 代批 / 临时破例的留痕·只出编号与计数）
  orgChanges: (days = 30) => req(`/api/dashboard/org/changes?days=${Number(days)}`),
  // 上传是 multipart（来源 + 文件）：裸 fetch 拿到 428 时照 req() 的样子带上分型，withReauth 才认得
  orgImportUpload: (platform: string, file: File): Promise<any> => withReauth(async () => {
    if (!API_BASE) throw new Error("no-backend");
    const fd = new FormData();
    fd.append("platform", platform);
    fd.append("file", file, file.name);
    const headers: Record<string, string> = {};
    if (_token) headers["X-Session-Token"] = _token;
    const r = await fetch(`${API_BASE}/api/dashboard/org/import/upload`, { method: "POST", headers, body: fd, credentials: "include" });
    if (r.status === 401) { setToken(""); try { _onAuthExpired?.(); } catch { /* ignore */ } const e: any = new Error("session-expired"); e.status = 401; throw e; }
    if (!r.ok) {
      const e: any = new Error(`HTTP ${r.status}`); e.status = r.status;
      try { const b = await r.json(); if (b?.detail) e.detail = _detailText(b.detail); } catch { /* ignore */ }
      // 与 req() 同口径分型——402 断供走全屏拦截（积分不足只提示）/ 423 系统临时锁定 / 428 再验身或须先开二次验证
      if (r.status === 402) {
        const kind = (r.headers && r.headers.get && r.headers.get("X-QK-402")) || "";
        const isPoints = kind ? kind !== "suspend" : /积分/.test(String(e.detail || ""));
        if (!e.detail) e.detail = "服务已暂停，请联系服务提供商。";
        if (!isPoints) { e.suspended = true; _onSuspended?.(String(e.detail)); }
      }
      if (r.status === 423) { e.locked = true; if (!e.detail) e.detail = "系统已临时锁定，请联系老板。"; }
      if (r.status === 428) {
        try {
          e.reauth = r.headers.get("X-QK-Reauth") === "1"; e.reauthMode = r.headers.get("X-QK-Reauth-Mode") || "";
          e.twofa = r.headers.get("X-QK-2FA") === "1"; e.twofaSetup = r.headers.get("X-QK-2FA-Setup") === "1";
        } catch { /* ignore */ }
        if (e.twofaSetup) { try { _onTwofaSetup?.(); } catch { /* ignore */ } }
      }
      throw e;
    }
    return await r.json();
  }),
  orgImportMap: (batch: number, b: _ApiSchemas["schemas"]["ImportMapBody"]) =>
    withReauth(() => req(`/api/dashboard/org/import/${Number(batch)}/map`, { method: "POST", body: b, timeout: 60000 })),
  orgImportResolve: (batch: number, row: string, choice: string) =>
    withReauth(() => req(`/api/dashboard/org/import/${Number(batch)}/resolve`, { method: "POST", body: { row, choice }, timeout: 60000 })),
  orgImportApply: (batch: number, excluded_rows: string[], also_disable_uids: number[]) =>
    withReauth(() => req(`/api/dashboard/org/import/${Number(batch)}/apply`, { method: "POST", body: { excluded_rows, also_disable_uids }, timeout: 120000 })),
  orgImportUndo: (batch: number) =>
    withReauth(() => req(`/api/dashboard/org/import/${Number(batch)}/undo`, { method: "POST", body: {}, timeout: 120000 })),
  orgImportDiscard: (batch: number) =>
    withReauth(() => req(`/api/dashboard/org/import/${Number(batch)}/discard`, { method: "POST", body: {} })),
  // 差异 CSV：必须带 X-Session-Token（纯 <a href> 只带 cookie 会 401）→ fetch blob 触发下载
  orgImportDiffCsv: async (batch: number): Promise<void> => {
    if (!API_BASE) throw new Error("no-backend");
    const r = await fetch(`${API_BASE}/api/dashboard/org/import/${Number(batch)}/diff.csv`,
      { headers: _token ? { "X-Session-Token": _token } : {}, credentials: "include" });
    if (!r.ok) { const e: any = new Error(`HTTP ${r.status}`); e.status = r.status; throw e; }
    const url = URL.createObjectURL(await r.blob());
    const a = document.createElement("a");
    a.href = url; a.download = `org-import-${Number(batch)}.csv`; a.click();
    URL.revokeObjectURL(url);
  },
  // 同事性格养成（老板·设置页「同事性格」）：列出 / 删除 / 锁定·解锁 / 手动加 / 一键重置（agent 空=全部同事）
  colleagueHabits: () => req("/api/dashboard/colleague-habits", { retries: 0 }),
  // AI 买家前台·老板设置（对外接口在对外客服域名上 /agent/v1/*、/agent/mcp）
  agentStorefront: () => req("/api/dashboard/agent-storefront", { retries: 0 }),
  agentStorefrontProducts: (q = "") => req(`/api/dashboard/agent-storefront/products${q ? `?q=${encodeURIComponent(q)}` : ""}`, { retries: 0 }),
  agentStorefrontSave: (body: any) => req("/api/dashboard/agent-storefront/config", { method: "POST", body }),
  agentStorefrontKey: (name: string, rpm: number | null) => req("/api/dashboard/agent-storefront/keys", { method: "POST", body: { name, rpm } }),
  agentStorefrontRevoke: (id: number) => req(`/api/dashboard/agent-storefront/keys/${id}/revoke`, { method: "POST", body: {} }),
  // 记忆把关（只老板·设置页「待你处理的业务做法」「与公司规矩冲突的记忆」）
  memoryReview: () => req("/api/dashboard/memory-review", { retries: 0 }),
  memoryReviewDecide: (id: number, action: "adopt" | "correct" | "ignore", text = "", confirm = false) =>
    req("/api/dashboard/memory-review/practice/decide", { method: "POST", body: { id, action, text, confirm } }),
  memoryReviewDismiss: (id: number) => req("/api/dashboard/memory-review/conflict/dismiss", { method: "POST", body: { id } }),
  colleagueHabitDelete: (id: number) => req("/api/dashboard/colleague-habits/delete", { method: "POST", body: { id } }),
  colleagueHabitLock: (id: number, locked: boolean) =>
    req("/api/dashboard/colleague-habits/lock", { method: "POST", body: { id, locked } }),
  colleagueHabitAdd: (agent: string, category: string, text: string) =>
    req("/api/dashboard/colleague-habits/add", { method: "POST", body: { agent, category, text } }),
  colleagueHabitsReset: (agent: string) => req("/api/dashboard/colleague-habits/reset", { method: "POST", body: { agent } }),
  // 对话里控制系统：确认卡（高危操作后端要再验身 → withReauth 统一弹框重放）/ 取消
  sysActionConfirm: (id: string) =>
    withReauth(() => req(`/api/dashboard/sys-actions/${encodeURIComponent(id)}/confirm`, { method: "POST", body: {} })),
  sysActionCancel: (id: string) =>
    req(`/api/dashboard/sys-actions/${encodeURIComponent(id)}/cancel`, { method: "POST", body: {} }),
  approvalsDecide: (ticket: number, action: "approve" | "reject" | "forward" | "approve_exception", comment = "",
    step?: number | null, exception?: Record<string, any> | null) =>
    withReauth(() => req("/api/dashboard/approvals/decide", { method: "POST",
      body: { ticket, action, comment, ...(step != null ? { step } : {}), ...(exception ? { exception } : {}) } })),
  // 组织架构（poc_pharma/grant_api.py）：上级 / 管理员下发、管理员、一键收回、代批、临时破例——写操作都要再验身
  grantsView: () => req("/api/dashboard/grants"),
  grantSetCapability: (user_id: number, group: string, allowed: boolean | null) =>
    withReauth(() => req("/api/dashboard/grants/capability", { method: "POST", body: { user_id, group, allowed } })),
  grantSetQuota: (user_id: number, item: string, limit: number | null) =>
    withReauth(() => req("/api/dashboard/grants/quota", { method: "POST", body: { user_id, item, limit } })),
  orgAdmins: () => req("/api/dashboard/org/admins"),
  orgSetAdmin: (b: { user_id: number; scope?: Record<string, any>; revoke?: boolean }) =>
    withReauth(() => req("/api/dashboard/org/admins", { method: "POST", body: b })),
  orgRevoke: (kind: "granted_by" | "granted_to" | "admin", user_id: number) =>
    withReauth(() => req("/api/dashboard/org/revoke", { method: "POST", body: { kind, user_id } })),
  delegations: () => req("/api/dashboard/delegations"),
  delegationCreate: (b: Record<string, any>) =>
    withReauth(() => req("/api/dashboard/delegations", { method: "POST", body: b })),
  delegationExtend: (id: number, ends_at: string) =>
    withReauth(() => req(`/api/dashboard/delegations/${Number(id)}/extend`, { method: "POST", body: { ends_at } })),
  delegationRevoke: (id: number) =>
    withReauth(() => req(`/api/dashboard/delegations/${Number(id)}/revoke`, { method: "POST", body: {} })),
  exceptionsList: (active = 0) => req(`/api/dashboard/exceptions?active=${active ? 1 : 0}`),
  exceptionRevoke: (id: number) =>
    withReauth(() => req(`/api/dashboard/exceptions/${Number(id)}/revoke`, { method: "POST", body: {} })),
  ackMonitor: (b: any) => req("/api/dashboard/employee-monitor/ack", { method: "POST", body: b }),
  usageBreakdown: (days = 30) => req(`/api/dashboard/usage-breakdown?days=${days}`),
  pointsLedgerAll: (limit = 500) => req(`/api/dashboard/points-ledger?limit=${limit}`),   // 全部流水（确定性直显）
  flowStart: (subject: string, template = "project_delivery") => req("/api/dashboard/flows", { method: "POST", body: { subject, template } }),
  flowAdvance: (subject: string, note: string) => req("/api/dashboard/flows/advance", { method: "POST", body: { subject, note } }),
  marketWatch: (limit = 30) => req(`/api/dashboard/market-watch?limit=${limit}`),   // 机会池应用内直读
  usageSeries: (days = 14) => req(`/api/dashboard/usage-series?days=${days}`),
  employees: () => req("/api/dashboard/employees"),
  approveEmployee: (user_id: number, role: string) =>
    withReauth(() => req("/api/dashboard/employees/approve", { method: "POST", body: { user_id, role } })),
  resetEmployeePw: (account: string, newPw: string) =>
    withReauth(() => req("/api/dashboard/employees/reset-password", { method: "POST", body: { account, new: newPw } })),
  // 停用离职员工（立刻踢下线·不能再登录·AI 同事不再替他干活）——高危，后端要先再验身
  disableEmployee: (user_id: number) =>
    withReauth(() => req("/api/dashboard/employees/disable", { method: "POST", body: { user_id } })),
  roster: () => req("/api/dashboard/roster"),
  vipCustomers: () => req("/api/dashboard/vip-customers"),
  financial: (days = 180) => req(`/api/dashboard/financial?days=${days}`),
  recentOrders: (days = 30, period = "") => req(`/api/dashboard/orders/recent?days=${days}${period ? `&period=${period}` : ""}`),
  // 概览「库存预警」点开的完整清单（旧后端 404 → 前端回落概览接口里最缺的 5 项）
  lowStock: () => req("/api/dashboard/inventory/low-stock"),
  teamAssets: () => req("/api/dashboard/team-assets"),
  conversations: () => req("/api/dashboard/conversations"),
  historySettings: () => req("/api/dashboard/history-settings"),
  goLive: () => req("/api/dashboard/go-live"),
  reviewerStats: () => req("/api/dashboard/reviewer-stats"),
  flows: () => req("/api/dashboard/flows"),
  auditChain: () => req("/api/dashboard/audit-chain"),
  flags: () => req("/api/dashboard/flags"),
  // on=null=清除本层表态回未表态（恢复出厂）；旧后端会把 null 当 false——调用点仅在debugConfig 探测到新后端（端点存在）时
  // 才发 null，防「恢复默认」在旧后端变成关死。
  setFlag: (name: string, on: boolean | null) =>
    withReauth(() => req("/api/dashboard/flags", { method: "POST", body: { name, on } })),
  debugConfig: () => req("/api/dashboard/debug-config"),
  announcements: () => req("/api/dashboard/announcements"),
  goalsList: () => req("/api/dashboard/goals"),
  goalsCreate: (agent: string, objective: string, points_budget?: number) =>
    req("/api/dashboard/goals", { method: "POST", body: { agent, objective, points_budget } }),
  goalsAction: (goal_id: number, action: "pause" | "resume" | "budget", points_budget?: number) =>
    req("/api/dashboard/goals/action", { method: "POST", body: { goal_id, action, points_budget } }),
  costOverview: (days = 30) => req(`/api/dashboard/cost-overview?days=${days}`),
  redlineTerms: () => req("/api/dashboard/redline/terms"),
  redlineHealth: () => req("/api/dashboard/redline/health"),
  redlineSetLevel: (term: string, level: string) =>
    req("/api/dashboard/redline/level", { method: "POST", body: { term, level } }),
  redlineRescan: () => req("/api/dashboard/redline/rescan", { method: "POST", timeout: 180000 }),
  redlineMaterials: () => req("/api/dashboard/redline/materials"),
  redlineMaterialDrop: (name: string) =>
    req(`/api/dashboard/redline/materials?name=${encodeURIComponent(name)}`, { method: "DELETE" }),
  // 上线三闸 + 文件级零遗漏 + 自测闭环
  launchGates: () => req("/api/dashboard/launch-gates"),
  // 系统页第二版：快速判断——红线品类建议（只读·确认仍走 redlineAdd）+ 今日用量与落点开关
  redlineSuggest: () => req("/api/dashboard/redline/suggest"),
  judgeStats: () => req("/api/dashboard/judge/stats"),
  kbFiles: () => req("/api/dashboard/kb/files"),
  kbFileMark: (name: string, status = "ignored") =>
    req("/api/dashboard/kb/files/mark", { method: "POST", body: { name, status } }),
  kbReadiness: () => req("/api/dashboard/kb/readiness"),
  kbReadinessDismiss: (questions: string[], on = true) =>
    req("/api/dashboard/kb/readiness/dismiss", { method: "POST", body: { questions, on } }),
  redlineHealthAck: (names: string[], on = true) =>
    req("/api/dashboard/redline/health/ack", { method: "POST", body: { names, on } }),
  redlineHealthAckAll: (on = true) =>
    req("/api/dashboard/redline/health/ack", { method: "POST", body: { all: true, on } }),

  // 对话：用登录会话鉴权（X-Session-Token 自动带）；企业/用户身份后端从会话派生·conv 仅分会话段
  // timeout 给足（LLM+工具可到分钟级，默认 15s 会把慢回复停用）；retries=0（重试会重复出单/重复生成 PDF）
  ask: (message: string, agent?: string, conv?: string, extra?: any, isRetry?: boolean) =>
    trackAi(() => req("/api/dashboard/ask", { method: "POST", timeout: 300000, retries: 0,
      // isRetry=流式无帧失败后的兜底重发：带头让后端查「已开工」标记，绝不把副作用做两遍
      ...(isRetry ? { headers: { "X-Ask-Retry": "1" } } : {}),
      // 带上界面语言（计算结果的图表 / 表头跟着界面语言走；旧后端忽略这个字段）
      body: { message, ...(agent ? { agent } : {}), ...(conv ? { conv } : {}), lang: getLang(), ...(extra || {}) } })),

  // 对话附件上传（批量·任意图片/视频/语音/文件）→ 后端识别成多模态块，随消息带走：原件同时加密留存 7 天（只有本人能看）——
  // 存了的那份带 vault={id, days}；conv=当前会话号（只做登记·可不传）
  upload: async (files: File[], conv?: string): Promise<any> => {
    if (!API_BASE) throw new Error("no-backend");
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f, f.name));
    if (conv) fd.append("conv", conv);
    const headers: Record<string, string> = {};
    if (_token) headers["X-Session-Token"] = _token;
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 600000);  // 大视频抽帧+转写可能要几分钟
    try {
      const r = await fetch(`${API_BASE}/api/dashboard/upload`, { method: "POST", headers, body: fd, credentials: "include", signal: ctrl.signal });
      if (r.status === 401) { setToken(""); const e: any = new Error("session-expired"); e.status = 401; throw e; }
      if (!r.ok) {
        const e: any = new Error(`HTTP ${r.status}`); e.status = r.status;
        try { const b = await r.json(); if (b?.detail) e.detail = _detailText(b.detail); } catch { /* ignore */ }
        throw e;   // detail 透传——积分耗尽/超限的人话原因不再被吞成「上传失败请重试」
      }
      return await r.json();
    } finally { clearTimeout(timer); }
  },

  // 对话上传原件加密留存 7 天：本人列表 / 按当前读取能力重读（返回与上传同形状的单个附件）/ 提前删除
  uploadVaultList: () => req("/api/dashboard/upload-vault"),
  uploadVaultReread: (id: string) =>
    req(`/api/dashboard/upload-vault/${encodeURIComponent(id)}/reread`, { method: "POST", timeout: 600000, retries: 0 }),
  uploadVaultDelete: (id: string) =>
    req(`/api/dashboard/upload-vault/${encodeURIComponent(id)}`, { method: "DELETE", retries: 0 }),

  // 多任务对话（SSE）：①AbortController+闲置检测(120s 无任何字节=连接半死→中止,后端每15s发保活,正常慢任务不会误杀)——对话
  // 不再永久转圈；②错误带 gotFrame 标记：已收到过帧=后端已开工,调用方**不得**整单重放(报价/台账会重复执行)。
  askMulti: (body: any, onFrame: (f: any) => void): Promise<any> => trackAi(async () => {
    if (!API_BASE) throw new Error("no-backend");
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (_token) headers["X-Session-Token"] = _token;
    const ctrl = new AbortController();
    let lastByte = Date.now();
    const idle = setInterval(() => { if (Date.now() - lastByte > 120000) ctrl.abort(); }, 5000);
    let gotFrame = false;
    try {
      const r = await fetch(`${API_BASE}/api/dashboard/ask-multi`, {
        method: "POST", headers, credentials: "include", body: JSON.stringify({ lang: getLang(), ...(body || {}) }), signal: ctrl.signal });
      if (r.status === 401) { setToken(""); const e: any = new Error("session-expired"); e.status = 401; throw e; }
      if (!r.ok || !r.body) {
        // 402/403 的人话 detail(积分不足/权限)要带出去，ChatHub 兜底才能如实转达
        const e: any = new Error(`HTTP ${r.status}`); e.status = r.status;
        try { const b = await r.json(); if (b?.detail) e.detail = b.detail; } catch { /* 流式无 body 忽略 */ }
        throw e;
      }
      const reader = r.body.getReader();
      const dec = new TextDecoder();
      let buf = "";
      let done: any = null;
      for (;;) {
        const { value, done: end } = await reader.read();
        if (end) break;
        lastByte = Date.now();   // 任何字节(含服务端保活注释行)都算活着
        buf += dec.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) >= 0) {
          const chunk = buf.slice(0, idx); buf = buf.slice(idx + 2);
          const line = chunk.split("\n").find((l) => l.startsWith("data: "));
          if (!line) continue;
          try { const f = JSON.parse(line.slice(6)); gotFrame = true; onFrame(f); if (f.done) done = f; } catch { /* 半包忽略 */ }
        }
      }
      if (!done) { const e: any = new Error("stream-incomplete"); e.gotFrame = gotFrame; throw e; }
      return done;
    } catch (err: any) {
      if (err && typeof err === "object") err.gotFrame = gotFrame;
      throw err;
    } finally {
      clearInterval(idle);
    }
  }),

  // 简历筛选
  hrJobs: () => req("/api/hr/jobs"),
  hrBatches: () => req("/api/hr/batches"),
  hrBatch: (id: number) => req(`/api/hr/batches/${id}`),
  hrCandidate: (id: number) => req(`/api/hr/candidates/${id}`),
  hrInterview: (id: number) => req(`/api/hr/candidates/${id}/interview`, { timeout: 120000 }),
  hrCompare: (candidate_ids: number[]) => req("/api/hr/compare", { method: "POST", body: { candidate_ids }, timeout: 180000 }),
  // 简历上传是 multipart（files + job_key + jd），单独用 FormData（带 X-Session-Token）
  hrScreen: async (files: File[], job_key: string, jd = "") => {
    if (!API_BASE) throw new Error("no-backend");
    const fd = new FormData();
    for (const f of files) fd.append("files", f);
    fd.append("job_key", job_key); fd.append("jd", jd);
    const r = await fetch(`${API_BASE}/api/hr/screen`, {
      method: "POST", body: fd, credentials: "include",
      headers: _token ? { "X-Session-Token": _token } : {},
    });
    if (r.status === 401) { setToken(""); const e: any = new Error("session-expired"); e.status = 401; throw e; }
    if (r.status === 402) {
      // 简历筛选也挂了积分闸（402 + X-QK-402: points）——与 req() 同一分型：积分不足只把人话 detail 带回给页面，不弹全屏「服务
      // 已暂停」；只有断供（suspend / 旧后端无头且不像积分）才弹。
      let msg = "服务已暂停，请联系服务提供商。";
      try { const b = await r.json(); if (b?.detail) msg = _detailText(b.detail); } catch { /* ignore */ }
      const kind = (r.headers && r.headers.get && r.headers.get("X-QK-402")) || "";
      const isPoints = kind ? kind !== "suspend" : /积分/.test(msg);
      if (!isPoints) _onSuspended?.(msg);
      const e: any = new Error(isPoints ? "points-insufficient" : "instance-suspended");
      e.status = 402; e.detail = msg; if (!isPoints) e.suspended = true; throw e;
    }
    if (!r.ok) { const e: any = new Error(`HTTP ${r.status}`); e.status = r.status; throw e; }
    return await r.json();
  },

  // 历史会话 / 记忆整理（管理监控）
  conversation: (id: number) => req(`/api/dashboard/conversations/${id}`),
  deleteConversation: (id: number) => req(`/api/dashboard/conversations/${id}`, { method: "DELETE" }),
  setHistorySettings: (b: any) => withReauth(() => req("/api/dashboard/history-settings", { method: "POST", body: b })),   // 改保留天数先再验身
  memoryCompact: (older_than_days?: number) =>
    req("/api/dashboard/memory/compact", { method: "POST", body: older_than_days != null ? { older_than_days } : {}, timeout: 180000 }),
  memoryDigests: () => req("/api/dashboard/memory/digests"),

  // AI 本周小结真生成(KB2.0·懒生成+周缓存·失败回落前端模板)
  weeklyBrief: () => req("/api/dashboard/weekly-brief", { timeout: 40000 }),
  // 经验沉淀引擎
  // 「过一遍/进化」按键(KB2.0·所有企业可用·按积分扣·402 = 积分用尽 / 停用)
  evolutionSweep: (b: any) => req("/api/dashboard/evolution/sweep", { method: "POST", body: b, timeout: 300000 }),
  evolutionReserve: () => req("/api/dashboard/evolution/reserve"),
  evolutionEvolve: () => req("/api/dashboard/evolution/evolve", { method: "POST", timeout: 180000 }),
  experienceAnalyze: (b: any) => req("/api/dashboard/experience/analyze", { method: "POST", body: b, timeout: 180000 }),
  experienceReports: () => req("/api/dashboard/experience/reports"),
  experienceReport: (id: number) => req(`/api/dashboard/experience/reports/${id}`),
  experienceConfirm: (id: number) => req(`/api/dashboard/experience/reports/${id}/confirm`, { method: "POST" }),
  experienceUpdateItems: (id: number, items: any[]) =>
    req(`/api/dashboard/experience/reports/${id}/items`, { method: "POST", body: { items } }),
  kbRestore: (source_name: string, scope = "") =>
    req("/api/dashboard/kb/restore-source", { method: "POST", body: { source_name, scope } }),
  experienceDelete: (id: number) => req(`/api/dashboard/experience/reports/${id}`, { method: "DELETE" }),

  // 知识库管理
  kbSources: (scope = "") => req(`/api/dashboard/kb/sources${scope ? `?scope=${encodeURIComponent(scope)}` : ""}`),
  kbSourceContent: (scope: string, name: string) =>
    req(`/api/dashboard/kb/source-content?scope=${encodeURIComponent(scope)}&name=${encodeURIComponent(name)}`),
  // 托管环境下删资料要再验身（私有化不弹）·withReauth 只在后端回 428 时才弹框
  kbDeleteSource: (scope: string, name: string) =>
    withReauth(() => req(`/api/dashboard/kb/sources?scope=${encodeURIComponent(scope)}&name=${encodeURIComponent(name)}`, { method: "DELETE" })),
  kbSetSensitivity: (name: string, sensitivity: string, scope = "") =>
    req("/api/dashboard/kb/sources/sensitivity", { method: "POST", body: { name, sensitivity, ...(scope ? { scope } : {}) } }),
  kbClear: (scope = "") => withReauth(() => req("/api/dashboard/kb/clear", { method: "POST", body: scope ? { scope } : {} })),   // 清空整库=高危·再验身
  kbResearch: (query: string, scope = "") =>
    trackAi(() => req("/api/dashboard/kb/research", { method: "POST", body: { query, ...(scope ? { scope } : {}) }, timeout: 180000 })),
  // 深度研究 2.0：SSE 直播研究过程（拆解→检索→查漏→综合），返回 done 帧里的完整结果
  kbResearchStream: (query: string, onStage: (f: any) => void, scope = ""): Promise<any> => trackAi(async () => {
    if (!API_BASE) throw new Error("no-backend");
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (_token) headers["X-Session-Token"] = _token;
    const ctrl = new AbortController();
    let lastByte = Date.now();
    const idle = setInterval(() => { if (Date.now() - lastByte > 120000) ctrl.abort(); }, 5000);
    try {
      const r = await fetch(`${API_BASE}/api/dashboard/kb/research-stream`, {
        method: "POST", headers, credentials: "include",
        body: JSON.stringify({ query, ...(scope ? { scope } : {}) }), signal: ctrl.signal });
      if (r.status === 401) { setToken(""); const e: any = new Error("session-expired"); e.status = 401; throw e; }
      if (!r.ok || !r.body) {
        // 403(深研未开通)带的是写好的人话 detail——原来只抛 `HTTP 403`，用户不知道是"没买"还是"坏了"。带上 detail 让调用方如实展
        // 示。
        const e: any = new Error(`HTTP ${r.status}`); e.status = r.status;
        try { const b = await r.json(); if (b?.detail) e.detail = b.detail; } catch { /* 无 body 忽略 */ }
        throw e;
      }
      const reader = r.body.getReader();
      const dec = new TextDecoder();
      let buf = "";
      let done: any = null;
      for (;;) {
        const { value, done: end } = await reader.read();
        if (end) break;
        lastByte = Date.now();
        buf += dec.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) >= 0) {
          const chunk = buf.slice(0, idx); buf = buf.slice(idx + 2);
          const line = chunk.split("\n").find((l) => l.startsWith("data: "));
          if (!line) continue;
          try { const f = JSON.parse(line.slice(6)); if (f.done) done = f.done; else onStage(f); } catch { /* 半包忽略 */ }
        }
      }
      if (!done) throw new Error("stream-incomplete");
      return done;
    } finally { clearInterval(idle); }
  }),
  // 研究报告导出 Word（返回 Blob，调用方触发下载）
  kbResearchExport: async (payload: { query: string; answer: string; sources: string[] }): Promise<Blob> => {
    if (!API_BASE) throw new Error("no-backend");
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (_token) headers["X-Session-Token"] = _token;
    const r = await fetch(`${API_BASE}/api/dashboard/kb/research-export`, {
      method: "POST", headers, credentials: "include", body: JSON.stringify(payload) });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return await r.blob();
  },
  // 整库导出＝高危 → 后端要先再验身；裸 fetch 拿到 428 时照 req() 的样子带上分型，withReauth 才认得
  exportAllData: (): Promise<void> => withReauth(async () => {
    if (!API_BASE) throw new Error("no-backend");
    const r = await fetch(`${API_BASE}/api/dashboard/export-all`, {
      headers: _token ? { "X-Session-Token": _token } : {}, credentials: "include" });
    if (!r.ok) {
      const e: any = new Error(`HTTP ${r.status}`); e.status = r.status;
      if (r.status === 428) {
        try { e.reauth = r.headers.get("X-QK-Reauth") === "1"; e.reauthMode = r.headers.get("X-QK-Reauth-Mode") || ""; } catch { /* ignore */ }
      }
      throw e;
    }
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = `lucia-export-${new Date().toISOString().slice(0, 10)}.zip`; a.click();
    URL.revokeObjectURL(url);
  }),
  // 一键诊断包：老板下载去敏诊断包 / 勾选同意后发给服务商
  diagBundleDownload: async (): Promise<void> => {
    if (!API_BASE) throw new Error("no-backend");
    const r = await fetch(`${API_BASE}/api/dashboard/diag-bundle`, {
      headers: _token ? { "X-Session-Token": _token } : {}, credentials: "include" });
    if (!r.ok) { const e: any = new Error(`HTTP ${r.status}`); e.status = r.status; throw e; }
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = `lucia-diag-${new Date().toISOString().slice(0, 10)}.zip`; a.click();
    URL.revokeObjectURL(url);
  },
  diagBundleUpload: () => req("/api/dashboard/diag-bundle/upload", { method: "POST", body: { consent: true }, timeout: 60000 }),
  // 用量异常保护：中央发现 AI 用量暴涨会临时放缓；老板一键解除
  usageBrake: () => req("/api/dashboard/usage-brake"),
  usageBrakeRelease: () => req("/api/dashboard/usage-brake/release", { method: "POST" }),
  // 主题页（Dashboard 补全批·AI 编的小百科老板可看可管）
  topicPages: (scope = "") => req(`/api/dashboard/kb/topic-pages?scope=${encodeURIComponent(scope)}`),
  topicPageContent: (topic: string, scope = "") => req(`/api/dashboard/kb/topic-pages/content?topic=${encodeURIComponent(topic)}&scope=${encodeURIComponent(scope)}`),
  topicPageAction: (topic: string, action: string, scope = "") =>   // 托管下删除要再验身（428 才弹）
    withReauth(() => req("/api/dashboard/kb/topic-pages/action", { method: "POST", body: { topic, action, scope } })),
  memoryStats: () => req("/api/dashboard/memory-stats"),
  roleCapabilities: () => req("/api/dashboard/role-capabilities"),
  rotateInviteCode: () => withReauth(() => req("/api/dashboard/invite-code/rotate", { method: "POST" })),
  // 聊天记录云同步（同账号跨设备共享）：拉取/推送轻量会话快照
  convsPull: () => req("/api/dashboard/chat-sync"),
  // 只拉「服务器替你追加的那几轮」（批准后自动续办的结果·见 chatInbox.ts）；旧后端回整份快照、没有 inbox 键＝什么都不并
  convsInbox: () => req("/api/dashboard/chat-sync?only=inbox"),
  convsPush: (data: string, updated: number) =>
    req("/api/dashboard/chat-sync", { method: "POST", body: { data, updated } }),
  // 知识库手动上传（建库,与聊天附件分开）
  // 经验录入多模态(KB2.0):文件/图/音视频→提取文本回填成交/流失框(老板看过再提炼)
  experienceExtractFile: async (files: File[]): Promise<any> => {
    if (!API_BASE) throw new Error("no-backend");
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    const headers: Record<string, string> = {};
    if (_token) headers["X-Session-Token"] = _token;
    const r = await fetch(`${API_BASE}/api/dashboard/experience/extract-file`,
      { method: "POST", headers, body: fd, credentials: "include" });
    if (r.status === 401) { setToken(""); const e: any = new Error("session-expired"); e.status = 401; throw e; }
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return await r.json();
  },
  // 一次最多传多少份（与后端 kb_upload 的 _max_files 保持一致）
  KB_UPLOAD_BATCH: 100,
  // 自动分批：选多少份都行，前端按批次顺序传完并合并结果。onBatch 回调用于显示「第 X/Y 批」。
  kbUpload: async (files: File[], scope = "",
                   onBatch?: (i: number, total: number) => void, sensitivity = ""): Promise<any> => {
    if (!API_BASE) throw new Error("no-backend");
    const size = api.KB_UPLOAD_BATCH;
    const batches: File[][] = [];
    for (let i = 0; i < files.length; i += size) batches.push(files.slice(i, i + size));
    if (!batches.length) batches.push([]);
    const merged: any = { ok: [], failed: [], queued: [], scans: [], batches: batches.length };
    for (let bi = 0; bi < batches.length; bi++) {
      onBatch?.(bi + 1, batches.length);
      const fd = new FormData();
      batches[bi].forEach((f) => fd.append("files", f));
      const headers: Record<string, string> = {};
      if (_token) headers["X-Session-Token"] = _token;
      const qs = new URLSearchParams();
      if (scope) qs.set("scope", scope);
      if (sensitivity) qs.set("sensitivity", sensitivity);   // 上传时直接定密级（机密=永不送云端看图）
      const r = await fetch(`${API_BASE}/api/dashboard/kb/upload${qs.toString() ? `?${qs}` : ""}`,
        { method: "POST", headers, body: fd, credentials: "include" });
      if (r.status === 401) { setToken(""); const e: any = new Error("session-expired"); e.status = 401; throw e; }
      if (!r.ok) {
        // 这一批整批失败：如实把这批每一份记成失败，绝不静默丢（铁律：一份都不许消失）
        merged.failed.push(...batches[bi].map((f) => ({ name: f.name, note: `第 ${bi + 1} 批上传失败（HTTP ${r.status}），请重传这一批` })));
        continue;
      }
      const j = await r.json();
      merged.ok.push(...(j?.ok || []));
      merged.failed.push(...(j?.failed || []));
      merged.queued.push(...(j?.queued || []));
      merged.scans.push(...(j?.scans || []));   // 每份的查毒结果
      merged.note = j?.note || merged.note;
    }
    return merged;
  },
  // 扫描件/图片/图表后台精读进度（多模态批）：排队几份、正在读哪份第几页、模型是否在加载
  kbVisionStatus: (scope = "") =>
    req(`/api/dashboard/kb/vision-status${scope ? `?scope=${encodeURIComponent(scope)}` : ""}`),
  // 音视频后台转写结果回执（上传后轮询报喜/报忧）
  kbMediaResults: (scope = "") =>
    req(`/api/dashboard/kb/media-results${scope ? `?scope=${encodeURIComponent(scope)}` : ""}`),
  // 知识库原件预览（「看」要看到文件真实的样子）：取回原件二进制;404=入库较早没留存
  kbOriginal: async (scope: string, name: string): Promise<{ blob: Blob; mime: string } | null> => {
    if (!API_BASE) return null;
    const headers: Record<string, string> = {};
    if (_token) headers["X-Session-Token"] = _token;
    const r = await fetch(`${API_BASE}/api/dashboard/kb/original?scope=${encodeURIComponent(scope)}&name=${encodeURIComponent(name)}`,
      { headers, credentials: "include" });
    if (!r.ok) return null;
    return { blob: await r.blob(), mime: r.headers.get("content-type") || "" };
  },
  // 一键预建全部飞书台账（部署完 18 张表一次性建齐·幂等）
  ledgersSeedAll: () => req("/api/dashboard/ledgers/seed-all", { method: "POST", body: {}, timeout: 120000 }),
  // 台账直达链接（2.0 台账中心「打开」秒开飞书·不绕 LLM 要链接）
  ledgers: () => req("/api/dashboard/ledgers"),
  kbSelfTest: () => req("/api/dashboard/kb/self-test", { method: "POST", body: {}, timeout: 180000 }),
  kbSelfTestLast: () => req("/api/dashboard/kb/self-test"),
  // 单题复测：点未命中列表某题→立刻重跑该题检索
  kbSelfTestRecheck: (q: string, expected: string) =>
    req("/api/dashboard/kb/self-test/recheck", { method: "POST", body: { q, expected }, timeout: 30000 }),
  kbWizardPropose: (b: any) => req("/api/dashboard/kb/wizard/propose", { method: "POST", body: b, timeout: 180000 }),
  kbWizardJobs: () => req("/api/dashboard/kb/wizard/jobs"),
  kbWizardJob: (id: number) => req(`/api/dashboard/kb/wizard/jobs/${id}`),
  kbWizardConfirm: (id: number, decisions?: any) =>
    req(`/api/dashboard/kb/wizard/jobs/${id}/confirm`, { method: "POST", body: decisions ? { decisions } : {} }),

  // 进化更新 / 积分码（CDK）兑换
  evolutionAvailable: () => req("/api/dashboard/evolution/available"),
  evolutionApply: (item_id: number) => req("/api/dashboard/evolution/apply", { method: "POST", body: { item_id } }),
  redeemCdk: (code: string) => withReauth(() => req("/api/dashboard/redeem-cdk", { method: "POST", body: { code } })),

  // 系统 / 上线 / 权限开关 / 价格红线
  setGoLive: (online: boolean) => req("/api/dashboard/go-live", { method: "POST", body: { online } }),
  hrDecide: (id: number, decision: string) =>
    req(`/api/hr/candidates/${id}/decide`, { method: "POST", body: { decision } }),
  hrJobUpsert: (key: string, job: any) => req("/api/hr/jobs", { method: "POST", body: { key, job } }),
  hrJobRemove: (key: string) => req(`/api/hr/jobs/${encodeURIComponent(key)}`, { method: "DELETE" }),
  // 简历多格式批：在线简历链接 / 重新打分（AI 恢复后）
  hrScreenUrl: (url: string, job_key: string, jd = "", batch_id: number | null = null) =>
    req("/api/hr/screen-url", { method: "POST", body: { url, job_key, jd, batch_id }, timeout: 180000 }),
  hrRescore: (id: number) => req(`/api/hr/candidates/${id}/rescore`, { method: "POST", timeout: 180000 }),
  redlineExtract: async (files: File[]): Promise<any> => {
    if (!API_BASE) throw new Error("no-backend");
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    const headers: Record<string, string> = {};
    if (_token) headers["X-Session-Token"] = _token;
    const r = await fetch(`${API_BASE}/api/dashboard/redline/extract-file`,
      { method: "POST", headers, body: fd, credentials: "include" });
    if (!r.ok) {   // 积分用尽（402）等的人话 detail 一并带回，页面能如实转达
      const e: any = new Error(`HTTP ${r.status}`); e.status = r.status;
      try { const b = await r.json(); if (b?.detail) e.detail = _detailText(b.detail); } catch { /* ignore */ }
      throw e;
    }
    return await r.json();
  },
  redlineAdd: (term: string) => req("/api/dashboard/redline/terms", { method: "POST", body: { term } }),
  // 2.0 补接批：老板/经理点「这条我看过了，还准」——只盖复核时间戳，名单一个字不动
  redlineReview: (term: string) => req("/api/dashboard/redline/review", { method: "POST", body: { term } }),
  redlineRemove: (term: string) =>   // 删红线=削弱保护·再验身
    withReauth(() => req(`/api/dashboard/redline/terms?term=${encodeURIComponent(term)}`, { method: "DELETE" })),

  // 新增后端（客户画像 / 销售总览 / 系统状态 / 充值申请）
  customerProfiles: () => req("/api/dashboard/customer-profiles"),
  salesOverview: () => req("/api/dashboard/sales-overview"),
  systemStatus: () => req("/api/dashboard/system-status"),
  // 系统页「视频引擎」：增强版（显卡加速）/ 增强版 / 标准版 + 能处理的专业素材（旧后端 404 → 卡片不显示）
  videoEngine: () => req("/api/content/video-engine"),
  // 海外 IM 通道（WhatsApp/Messenger/Instagram/Telegram）：状态三态 + 一键登记回调（确定性按钮·不经 AI）旧后端没有这两个
  // 端点 → 404 → 卡片 fail-soft 显示「未开通」
  channels: () => req("/api/dashboard/channels"),
  channelRegister: (key: string) => req(`/api/dashboard/channels/${encodeURIComponent(key)}/register`, { method: "POST" }),
  // 一键开通（ChannelConnect.tsx）：Facebook 官方授权 / Telegram 粘贴令牌 / 连通自检 / 断开
  channelConnectOptions: () => req("/api/dashboard/channels/connect"),
  channelConnectStart: (key: string, lang: string) => req(`/api/dashboard/channels/connect/${encodeURIComponent(key)}/start`, { method: "POST", body: { lang } }),
  channelConnectProgress: (key: string, session: string) => req(`/api/dashboard/channels/connect/${encodeURIComponent(key)}/progress`, { method: "POST", body: { session }, timeout: 45000 }),
  channelConnectChoose: (key: string, session: string, page_id: string) => req(`/api/dashboard/channels/connect/${encodeURIComponent(key)}/choose`, { method: "POST", body: { session, page_id }, timeout: 45000 }),
  channelConnectTelegram: (token: string) => req("/api/dashboard/channels/connect/telegram", { method: "POST", body: { token }, timeout: 45000 }),
  channelSelftest: (key: string, repair = false) => req(`/api/dashboard/channels/connect/${encodeURIComponent(key)}/selftest`, { method: "POST", body: { repair }, timeout: 45000 }),
  channelDisconnect: (key: string) => req(`/api/dashboard/channels/connect/${encodeURIComponent(key)}/disconnect`, { method: "POST", timeout: 30000 }),
  // 发布渠道（后端 channels/publish_connect.py）：Facebook 主页 / Instagram / Threads 自动发布的连接。与私信通道分开登记；
  // 同一套向导（ChannelConnect.tsx 的 openPublishConnect）。旧后端 404 → 卡片显示「未连接」。
  publishConnectOptions: () => req("/api/dashboard/channels/publish"),
  publishConnectStart: (key: string, lang: string) => req(`/api/dashboard/channels/publish/${encodeURIComponent(key)}/start`, { method: "POST", body: { lang } }),
  publishConnectProgress: (key: string, session: string) => req(`/api/dashboard/channels/publish/${encodeURIComponent(key)}/progress`, { method: "POST", body: { session }, timeout: 45000 }),
  publishConnectChoose: (key: string, session: string, page_id: string) => req(`/api/dashboard/channels/publish/${encodeURIComponent(key)}/choose`, { method: "POST", body: { session, page_id }, timeout: 45000 }),
  publishSelftest: (key: string) => req(`/api/dashboard/channels/publish/${encodeURIComponent(key)}/selftest`, { method: "POST", timeout: 45000 }),
  publishDisconnect: (key: string) => req(`/api/dashboard/channels/publish/${encodeURIComponent(key)}/disconnect`, { method: "POST", timeout: 30000 }),
  // 国内平台：公众号=客户自己的开发者凭证（先向微信核对才存·只存本机）；企业微信客户朋友圈=打开 + 可选发表成员 / 客户标签
  publishWechatCredentials: (app_id: string, app_secret: string) =>
    req("/api/dashboard/channels/publish/wechat_mp/credentials", { method: "POST", body: { app_id, app_secret }, timeout: 45000 }),
  publishMomentsSettings: (sender_userids: string[], tag_ids: string[]) =>
    req("/api/dashboard/channels/publish/wecom_moments/settings", { method: "POST", body: { sender_userids, tag_ids }, timeout: 45000 }),
  // kind: recharge=申请充值积分 / contact=找客户经理 / desktop_install=要安装包（没有「续费」）
  renewRequest: (months = 12, kind = "recharge") => req("/api/dashboard/renew-request", { method: "POST", body: { months, kind } }),

  // 价格管理（价格补充 组·老板面）：现价表/历史/状态/活动/导入预览→确认→撤销/变更 CSV/价目表受管制品类后端一律给 null，前
  // 端 rx=true 行也不读价格字段（价格红线纵深）。旧后端 404 → 页面 fail-soft。
  prices: (q = "", status = "", page = 1, limit = 50) =>
    req(`/api/dashboard/prices?q=${encodeURIComponent(q)}&status=${encodeURIComponent(status)}&page=${page}&limit=${limit}`),
  priceHistory: (product_id: string | number, limit = 50) =>
    req(`/api/dashboard/prices/${encodeURIComponent(String(product_id))}/history?limit=${limit}`),
  // 老板直办的改价/导入提交/撤销/结束活动后端要先再验身（经理落审批单的不拦）→ withReauth 统一弹框重放
  priceSetStatus: (product_id: string | number, status: string, until?: string) =>
    withReauth(() => req("/api/dashboard/prices/status", { method: "POST", body: { product_id, status, ...(until ? { until } : {}), ui: 2 } })),
  priceCancelPromo: (product_id: string | number) =>
    withReauth(() => req("/api/dashboard/prices/cancel-promo", { method: "POST", body: { product_id, ui: 2 } })),
  // 导入预览是 multipart（file），单独 FormData（带 X-Session-Token）；detail 透传给人看
  priceImportPreview: async (file: File): Promise<any> => {
    if (!API_BASE) throw new Error("no-backend");
    const fd = new FormData();
    fd.append("file", file, file.name);
    const headers: Record<string, string> = {};
    if (_token) headers["X-Session-Token"] = _token;
    const r = await fetch(`${API_BASE}/api/dashboard/prices/import/preview`,
      { method: "POST", headers, body: fd, credentials: "include" });
    if (r.status === 401) { setToken(""); const e: any = new Error("session-expired"); e.status = 401; throw e; }
    if (!r.ok) {
      const e: any = new Error(`HTTP ${r.status}`); e.status = r.status;
      try { const b = await r.json(); if (b?.detail) e.detail = _detailText(b.detail); } catch { /* ignore */ }
      throw e;
    }
    return await r.json();
  },
  priceImportCommit: (batch_token: string, effective_from?: string) =>
    withReauth(() => req("/api/dashboard/prices/import/commit", { method: "POST", timeout: 120000,
      body: { batch_token, ...(effective_from ? { effective_from } : {}), ui: 2 } })),
  priceImportUndo: (batch_id: string | number) =>
    withReauth(() => req("/api/dashboard/prices/import/undo", { method: "POST", timeout: 120000, body: { batch_id, ui: 2 } })),
  priceImportBatches: () => req("/api/dashboard/prices/import/batches"),
  // 变更记录 CSV：必须带 X-Session-Token（纯 <a href> 只带 cookie 会 401）→ fetch blob 触发下载
  priceChangesCsv: async (from = "", to = ""): Promise<void> => {
    if (!API_BASE) throw new Error("no-backend");
    const r = await fetch(`${API_BASE}/api/dashboard/prices/changes.csv?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`,
      { headers: _token ? { "X-Session-Token": _token } : {}, credentials: "include" });
    if (r.status === 401) { setToken(""); const e: any = new Error("session-expired"); e.status = 401; throw e; }
    if (!r.ok) { const e: any = new Error(`HTTP ${r.status}`); e.status = r.status; throw e; }
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = `price-changes-${from || "all"}_${to || new Date().toISOString().slice(0, 10)}.csv`; a.click();
    URL.revokeObjectURL(url);
  },
  // Argus 安全与隐私值守（只老板）：总览 / 动态 / 问答 / 设置 / 立即巡查 / 体检报告 / 数据去向 / 个人信息 / 锁定与下线（确认卡）
  argusOverview: () => req("/api/argus/overview", { retries: 0 }),
  argusFeed: (days = 30) => req(`/api/argus/feed?days=${days}&limit=200`, { retries: 0 }),
  argusAsk: (question: string) => req("/api/argus/ask", { method: "POST", timeout: 90000, retries: 0, body: { question } }),
  argusSettings: (staff_watch: boolean, acknowledged = false) =>
    withReauth(() => req("/api/argus/settings", { method: "POST", retries: 0, body: { staff_watch, acknowledged } })),
  argusRecheck: () => req("/api/argus/recheck", { method: "POST", timeout: 90000, retries: 0, body: {} }),
  argusLock: () => req("/api/argus/lock", { retries: 0 }),
  argusDevices: () => req("/api/argus/devices", { retries: 0 }),
  argusPropose: (action: "lock" | "unlock" | "kick" | "purge", params: Record<string, unknown> = {}) =>
    req("/api/argus/actions/propose", { method: "POST", retries: 0, body: { action, params } }),
  argusEgress: (days = 7) => req(`/api/argus/egress?days=${days}`, { retries: 0 }),
  argusEgressTimeline: (dest: string, days = 30) =>
    req(`/api/argus/egress/timeline?dest=${encodeURIComponent(dest)}&days=${days}`, { retries: 0 }),
  argusPrivacy: () => req("/api/argus/privacy", { retries: 0 }),
  // 计算沙箱：安全值守页「计算记录」（只老板）；看程序原文要再验身（withReauth 统一弹框重放）
  argusComputeRuns: (limit = 50) => req(`/api/argus/compute-runs?limit=${limit}`, { retries: 0 }),
  argusComputeCode: (runId: string) =>
    withReauth(() => req(`/api/argus/compute-runs/${encodeURIComponent(runId)}/code`, { method: "POST", retries: 0, body: {} })),
  // 「分析工具」页（预置模板 / 公司指标口径 …）
  computeTemplates: (lang = "zh") => req(`/api/dashboard/compute/templates?lang=${encodeURIComponent(lang)}`, { retries: 0 }),
  computeMetrics: () => req("/api/dashboard/compute/metrics", { retries: 0 }),
  computeMetricSet: (body: { key?: string; name: string; definition: string; formula?: string; aliases?: string[] }) =>
    req("/api/dashboard/compute/metrics", { method: "POST", retries: 0, body }),
  computeMetricArchive: (key: string) =>
    req(`/api/dashboard/compute/metrics/${encodeURIComponent(key)}/archive`, { method: "POST", retries: 0, body: {} }),
  computeAlgos: () => req("/api/dashboard/compute/algos", { retries: 0 }),
  computeAlgoSave: (runId: string, name: string, share = false) =>
    req("/api/dashboard/compute/algos", { method: "POST", retries: 0, body: { run_id: runId, name, share } }),
  computeAlgoCode: (id: string) =>
    withReauth(() => req(`/api/dashboard/compute/algos/${encodeURIComponent(id)}/code`, { method: "POST", retries: 0, body: {} })),
  computeAlgoShare: (id: string, share: boolean) =>
    req(`/api/dashboard/compute/algos/${encodeURIComponent(id)}/share`, { method: "POST", retries: 0, body: { share } }),
  computeAlgoArchive: (id: string) =>
    req(`/api/dashboard/compute/algos/${encodeURIComponent(id)}/archive`, { method: "POST", retries: 0, body: {} }),
  computeSchedules: () => req("/api/dashboard/compute/schedules", { retries: 0 }),
  computeScheduleCreate: (body: Record<string, unknown>) =>
    withReauth(() => req("/api/dashboard/compute/schedules", { method: "POST", retries: 0, body })),
  computeScheduleResume: (id: string) =>
    withReauth(() => req(`/api/dashboard/compute/schedules/${encodeURIComponent(id)}/resume`, { method: "POST", retries: 0, body: {} })),
  computeScheduleAction: (id: string, action: "pause" | "delete" | "run-now") =>
    req(`/api/dashboard/compute/schedules/${encodeURIComponent(id)}/${action}`, { method: "POST", retries: 0, body: {} }),
  computeRunsMine: (limit = 50) => req(`/api/dashboard/compute/runs/mine?limit=${limit}`, { retries: 0 }),
  computeRunCodeMine: (runId: string) =>
    withReauth(() => req(`/api/dashboard/compute/runs/mine/${encodeURIComponent(runId)}/code`, { method: "POST", retries: 0, body: {} })),
  computeSnapshots: () => req("/api/dashboard/compute/snapshots", { retries: 0 }),
  computeSnapshotsVerify: () => req("/api/dashboard/compute/snapshots/verify", { method: "POST", timeout: 120000, retries: 0, body: {} }),
  // D3-3：删快照（只老板·要再验身）。confirm=false 只看会删几份；confirm=true + expect（刚才看到的份数）才真删
  computeSnapshotsDelete: (body: { date_from: string; date_to: string; datasets?: string[]; confirm?: boolean; expect?: number }) =>
    withReauth(() => req("/api/dashboard/compute/snapshots/delete", { method: "POST", timeout: 120000, retries: 0, body })),
  computeSnapshotsEraseCustomer: (body: { name: string; confirm?: boolean; expect?: number }) =>
    withReauth(() => req("/api/dashboard/compute/snapshots/erase-customer", { method: "POST", timeout: 300000, retries: 0, body })),
  // 下载一份快照 CSV（经营数据导出·要再验身：428 → withReauth 弹框后重放）
  computeSnapshotCsv: (id: number, name: string): Promise<void> => withReauth(async () => {
    if (!API_BASE) throw new Error("no-backend");
    const r = await fetch(`${API_BASE}/api/dashboard/compute/snapshots/${id}/csv`, { method: "POST",
      headers: _token ? { "X-Session-Token": _token } : {}, credentials: "include" });
    if (r.status === 401) { setToken(""); const e: any = new Error("session-expired"); e.status = 401; throw e; }
    if (!r.ok) {
      const e: any = new Error(`HTTP ${r.status}`); e.status = r.status;
      if (r.status === 428 && r.headers.get("X-QK-Reauth")) { e.reauth = true; e.reauthMode = r.headers.get("X-QK-Reauth-Mode") || "password"; }
      try { const b = await r.json(); if (b?.detail) e.detail = _detailText(b.detail); } catch { /* ignore */ }
      throw e;
    }
    const url = URL.createObjectURL(await r.blob());
    const a = document.createElement("a");
    a.href = url; a.download = name; a.click();
    URL.revokeObjectURL(url);
  }),
  argusRequestDone: (rid: string) =>
    req(`/api/argus/privacy/requests/${encodeURIComponent(rid)}/done`, { method: "POST", retries: 0, body: {} }),
  // 带会话令牌下载（纯 <a href> 只带 cookie 会 401）：体检报告 PDF / 数据去向 CSV
  argusDownload: async (what: "report" | "egress", days = 30): Promise<void> => {
    if (!API_BASE) throw new Error("no-backend");
    const path = what === "report" ? "/api/argus/report.pdf" : `/api/argus/egress.csv?days=${days}`;
    const r = await fetch(`${API_BASE}${path}`, { headers: _token ? { "X-Session-Token": _token } : {}, credentials: "include" });
    if (r.status === 401) { setToken(""); const e: any = new Error("session-expired"); e.status = 401; throw e; }
    if (!r.ok) { const e: any = new Error(`HTTP ${r.status}`); e.status = r.status; throw e; }
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    const day = new Date().toISOString().slice(0, 10);
    a.href = url; a.download = what === "report" ? `security-privacy-report-${day}.pdf` : `data-egress-${day}.csv`; a.click();
    URL.revokeObjectURL(url);
  },
  pricePricelist: (tier: string, customer_id?: string | number) =>
    req("/api/dashboard/prices/pricelist", { method: "POST", timeout: 120000,
      body: { tier, ...(customer_id != null && customer_id !== "" ? { customer_id } : {}) } }),
  // E4-1 企业本币（设置页「本币」）：老板可改·经理只读；只换界面金额的符号与写法，不换算金额。空串 = 回到默认取法
  entCurrency: () => req("/api/dashboard/currency"),
  setEntCurrency: (currency: string) => req("/api/dashboard/currency", { method: "POST", body: { currency } })
    .then((r: any) => { if (r?.currency) setCurrency(r.currency); return r; }),
};
// E4-2：本币读法登记给 money.ts（没登录 / 没后端 → 不读·照旧人民币）
setCurrencyLoader(() => (hasBackend() && isLoggedIn() ? api.me() : null));

// 组件层优雅降级（复审加固）：
//  · 演示模式（未配后端/未登录）→ data=fallback 演示数据（公用展示版）。
//  · 真实会话（已连后端且已登录）→ 初始/加载中/请求失败都用【空对象】，成功才 data=真数据；
//    **真实租户绝不回落写死 DEMO**——失败=诚实空态，由组件 `data?.x ?? []` 呈现「暂无数据」。
//  这样堵住「登录后接口报错→假数据当真数据无标识渲染」（复审 🟠-1）。
export function useApiData<T>(fetcher: (() => Promise<T>) | null, fallback: T) {
  const real = hasBackend() && isLoggedIn();
  const [data, setData] = useState<T>(real ? ({} as T) : fallback);
  const [live, setLive] = useState(false);
  const [loading, setLoading] = useState(real);
  const [gen, setGen] = useState(0);   // reload() 触发重拉——原来一次性拉取终身不刷新
  useEffect(() => {
    if (!fetcher || !real) return;
    let alive = true;
    setLoading(true);
    fetcher()
      .then((d) => { if (alive && d) { setData(d); setLive(true); } })
      .catch(() => { /* 真实会话失败→保持空 {}，绝不回落 DEMO */ })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [gen]);
  // put：调用方自己拉到了新数据（如「重新体检」要等结果出来再报数）→ 直接放进来，不再重拉一遍
  return { data, live, loading, reload: () => setGen((g) => g + 1), put: (d: T) => { if (d) { setData(d); setLive(true); } } };
}

// 当前登录角色（价格管理等 boss/manager 专属入口用）：演示态视为 boss；真实态拉一次 /api/auth/me
// 模块级缓存（多处同时用也只打一次），拿不到=""（入口不显示、页面本身仍靠后端 403 兜底）。
export function useMyRole(): string {
  const real = hasBackend() && isLoggedIn();
  const [role, setRole] = useState<string>(real ? (_meRole ?? "") : "boss");
  useEffect(() => {
    if (!real) return;
    if (_meRole !== null) { setRole(_meRole); return; }
    if (!_mePromise) {
      _mePromise = api.me().then((r: any) => { _meRole = String(r?.role || ""); return _meRole; })
        .catch(() => { _mePromise = null; return ""; });
    }
    let alive = true;
    _mePromise.then((r) => { if (alive) setRole(r); });
    return () => { alive = false; };
  }, [real]);
  return role;
}

// 注册数据翻译接口给 i18n 的 td()（避免 i18n↔api 循环依赖；td 批量送中文数据值 → 后端译 → 缓存）
// 未登录/未配后端 → 直接空结果（i18n 会把这些串标记本会话不再重试，登录后 retryTranslations 放行）
setTranslateFn((texts: string[], to: string) => (!API_BASE || !_token)
  ? Promise.resolve({})
  : api.translate(texts, to || "en").then((r: any) => r?.translations || {}).catch(() => ({})));

// ── 个人资料 / 账户与安全（对标 Claude 设置页）──────────────────────────────
// 只追加：ProfilePage / profileStore 用。头像图片走 fetch→blob（<img> 带不了 X-Session-Token·
// 桌面端与 Vercel 跨站拿不到 cookie）；上传走 XHR（要 upload.onprogress 画进度环）。
/** 当前会话 token（个人资料缓存按 token 区分·换人登录即重拉）。 */
export function sessionToken(): string { return _token; }
/** 本设备已被服务端退出（「在所有设备上退出」/退出当前会话）→ 清 token 回登录页。 */
export function forceSignedOut(): void {
  setToken("");
  try { _onAuthExpired?.(); } catch { /* ignore */ }
}
/** 后端相对路径 → 绝对地址（头像 url 是 /api/... 相对路径）。 */
export function apiUrl(path: string): string { return /^https?:/i.test(path) ? path : `${API_BASE}${path}`; }

const _avatarBlobs = new Map<string, Promise<string>>();
let _avatarBlobsFor = "";
/** 取需要鉴权的头像图片 → objectURL（按 url 缓存·换 token 清空）。失败 reject。 */
export function fetchAvatarBlobUrl(path: string): Promise<string> {
  if (_avatarBlobsFor !== _token) {
    _avatarBlobs.forEach((p) => p.then((u) => URL.revokeObjectURL(u)).catch(() => { /* ignore */ }));
    _avatarBlobs.clear(); _avatarBlobsFor = _token;
  }
  const hit = _avatarBlobs.get(path);
  if (hit) return hit;
  const p = (async () => {
    const headers: Record<string, string> = {};
    if (_token) headers["X-Session-Token"] = _token;
    const r = await fetch(apiUrl(path), { headers, credentials: "include" });
    if (!r.ok) { const e: any = new Error(`HTTP ${r.status}`); e.status = r.status; throw e; }
    return URL.createObjectURL(await r.blob());
  })();
  _avatarBlobs.set(path, p);
  p.catch(() => { _avatarBlobs.delete(path); });
  return p;
}

// ── 对话里同事生成的文件：重开对话按引用取回（后端 GET /api/dashboard/output-files/{id}·只给会话本人）──
// <img> / <a download> 带不了 X-Session-Token（桌面端与 Vercel 跨站拿不到 cookie）→ fetch 成 blob 再给 objectURL。
// 按编号缓存（同一张图在列表里重渲染不重复下载）·换 token 清空·最多留 24 份（最早的释放）。失败 reject，e.status=404/410=文件不在了。
const _outBlobs = new Map<string, Promise<string>>();
let _outBlobsFor = "";
const _OUT_BLOB_MAX = 24;
export function fetchOutputFileUrl(id: string): Promise<string> {
  if (!/^[0-9a-f]{32}$/.test(String(id || ""))) {
    const e: any = new Error("bad-id"); e.status = 404; return Promise.reject(e);
  }
  if (_outBlobsFor !== _token) {
    _outBlobs.forEach((p) => p.then((u) => URL.revokeObjectURL(u)).catch(() => { /* ignore */ }));
    _outBlobs.clear(); _outBlobsFor = _token;
  }
  const hit = _outBlobs.get(id);
  if (hit) { _outBlobs.delete(id); _outBlobs.set(id, hit); return hit; }
  const p = (async () => {
    if (!API_BASE) throw new Error("no-backend");
    const headers: Record<string, string> = {};
    if (_token) headers["X-Session-Token"] = _token;
    const r = await fetch(`${API_BASE}/api/dashboard/output-files/${id}`, { headers, credentials: "include" });
    if (!r.ok) { const e: any = new Error(`HTTP ${r.status}`); e.status = r.status; throw e; }
    return URL.createObjectURL(await r.blob());
  })();
  _outBlobs.set(id, p);
  p.catch(() => { _outBlobs.delete(id); });
  while (_outBlobs.size > _OUT_BLOB_MAX) {
    const k = _outBlobs.keys().next().value as string;
    const old = _outBlobs.get(k);
    _outBlobs.delete(k);
    old?.then((u) => URL.revokeObjectURL(u)).catch(() => { /* ignore */ });
  }
  return p;
}

/** 上传头像（multipart·字段 file）。onProgress(0~1)=上传进度；上传完到后端返回之间由调用方显示「处理中」。 */
export function uploadAvatar(file: File, onProgress?: (frac: number) => void, onUploaded?: () => void): Promise<any> {
  return new Promise((resolve, reject) => {
    if (!API_BASE) { reject(new Error("no-backend")); return; }
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_BASE}/api/dashboard/me/avatar`);
    xhr.withCredentials = true;
    if (_token) xhr.setRequestHeader("X-Session-Token", _token);
    xhr.timeout = 120000;
    xhr.upload.onprogress = (ev) => { if (ev.lengthComputable) onProgress?.(ev.loaded / Math.max(1, ev.total)); };
    xhr.upload.onload = () => { onProgress?.(1); onUploaded?.(); };
    const fail = (status: number, detail?: string) => { const e: any = new Error(`HTTP ${status}`); e.status = status; if (detail) e.detail = detail; reject(e); };
    xhr.onload = () => {
      let body: any = null;
      try { body = JSON.parse(xhr.responseText || "null"); } catch { /* 非 JSON */ }
      if (xhr.status === 401) { forceSignedOut(); fail(401); return; }
      if (xhr.status >= 200 && xhr.status < 300) { resolve(body); return; }
      fail(xhr.status, body?.detail ? _detailText(body.detail) : undefined);
    };
    xhr.onerror = () => fail(0);
    xhr.ontimeout = () => fail(0, "上传超时，请检查网络后重试");
    const fd = new FormData();
    fd.append("file", file, file.name || "avatar");
    xhr.send(fd);
  });
}

export const profileApi = {
  get: () => req("/api/dashboard/me/profile"),
  save: (patch: { display_name?: string; preferred_name?: string; job_role?: string; personal_instructions?: string }) =>
    req("/api/dashboard/me/profile", { method: "PUT", body: patch }),
  setPreset: (preset: string) => req("/api/dashboard/me/avatar/preset", { method: "POST", body: { preset } }),
  removeAvatar: () => req("/api/dashboard/me/avatar", { method: "DELETE" }),
  security: () => req("/api/dashboard/me/security"),
  securityPending: () => req("/api/dashboard/me/security/pending", { retries: 0 }),
  noticesRead: () => req("/api/dashboard/me/security/notices/read", { method: "POST", body: {} }),
  revokeSession: (sid: string) => req("/api/dashboard/me/sessions/revoke", { method: "POST", body: { sid } }),
  revokeAll: () => req("/api/dashboard/me/sessions/revoke-all", { method: "POST", body: {} }),
  // 移出受信任设备 / 全员安全策略 / 删除账户申请 = 高危 → 后端要先再验身，withReauth 统一弹框重放
  removeTrusted: (id: string | number) => withReauth(() => req("/api/dashboard/me/trusted-devices/remove", { method: "POST", body: { id } })),
  // 关掉「只允许受信任设备登录」＝拆防线 → 后端要先再验身（打开不拦）
  setTrustedRequired: (on: boolean) => withReauth(() => req("/api/dashboard/me/security/trusted-required", { method: "PUT", body: { on } })),
  setEnterpriseTrusted: (on: boolean) => withReauth(() => req("/api/dashboard/me/security/enterprise-trusted", { method: "PUT", body: { on } })),
  decideLogin: (id: string | number, approve: boolean) =>
    req("/api/dashboard/me/login-requests/decide", { method: "POST", body: { id, approve } }),
  requestDeletion: (confirm_account: string) =>
    withReauth(() => req("/api/dashboard/me/deletion-request", { method: "POST", body: { confirm_account } })),
  // 二次验证（TOTP）：状态 / 开始设置（拿手动输入密钥+otpauth 链接）/ 输码确认（恢复码只回一次）/ 输码关闭 /老板要求管理
  // 人员开启（FF_REQUIRE_2FA_BOSS·再验身）
  twofa: () => req("/api/dashboard/me/2fa"),
  twofaSetup: () => req("/api/dashboard/me/2fa/setup", { method: "POST", body: {} }),
  twofaEnable: (code: string) => req("/api/dashboard/me/2fa/enable", { method: "POST", body: { code } }),
  twofaDisable: (code: string) => req("/api/dashboard/me/2fa/disable", { method: "POST", body: { code } }),
  setRequire2fa: (on: boolean) => withReauth(() => req("/api/dashboard/me/security/require-2fa", { method: "PUT", body: { on } })),
  cancelDeletion: () => req("/api/dashboard/me/deletion-request/cancel", { method: "POST", body: {} }),
  // 同事性格养成（本人）：同事记住的「你」的习惯 + 第一次用时的告知（notice=true 还没提示过）/ 删自己的 / 提示过了
  myHabits: () => req("/api/dashboard/me/habits", { retries: 0 }),
  myHabitDelete: (id: number) => req("/api/dashboard/me/habits/delete", { method: "POST", body: { id } }),
  habitsNoticeSeen: () => req("/api/dashboard/me/habits/notice-seen", { method: "POST", body: {} }),
  /** 导出个人数据（JSON 附件）→ 浏览器下载。 */
  exportMine: async (): Promise<void> => {
    if (!API_BASE) throw new Error("no-backend");
    const headers: Record<string, string> = {};
    if (_token) headers["X-Session-Token"] = _token;
    const r = await fetch(`${API_BASE}/api/dashboard/me/export`, { headers, credentials: "include" });
    if (!r.ok) { const e: any = new Error(`HTTP ${r.status}`); e.status = r.status; try { const b = await r.json(); if (b?.detail) e.detail = _detailText(b.detail); } catch { /* ignore */ } throw e; }
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = `lucia-${t("个人数据")}.json`; a.click();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
  },
};

// ── 内容中心（后端 poc_pharma/content_api.py）──────────────────────────
// 只追加：ContentCenter.tsx 用。按钮显隐一律以后端 DraftView.can 为准（前端不自己推权限）。
// 文件（素材/成片/封面）读取要会话：桌面端是 file:// 跨源，<img>/<video src> 带不上 X-Session-Token
// → 一律带鉴权 fetch 成 blob 再 URL.createObjectURL（按地址缓存·换人登录清空·离开内容中心统一 revoke）。
type _CS = _ApiSchemas["schemas"];
export type ContentCreateBody = Partial<_CS["DraftCreateBody"]>;
export type ContentUpdateBody = _CS["DraftUpdateBody"];
export type ContentRenderBody = _CS["RenderBody"];
// 本机出片断开后「要改用服务器出片吗」的回答（server=用服务器出片·照常扣积分 / wait=继续等电脑）
export type ContentRenderServerBody = _CS["RenderServerBody"];
// 对话剪辑路 A v1：剪辑描述的固定编辑操作（op 只认后端 shared/video_edit.OPS）/ 撤回 / 出片（预览·终版）
export type ContentEditBody = _CS["EditBody"];
export type ContentEditUndoBody = _CS["EditUndoBody"];
export type ContentEditRenderBody = _CS["EditRenderBody"];
// 老板确认时带上 TikTok 选项 + 勾选同意 TikTok 发布声明（DecideBody.tiktok / tiktok_consent；和库里不同=当场改了·确认时
// 一起生效）；账号信息现查失败时可选这次 TikTok 先手动发（DecideBody.tiktok_skip·不带选项与同意）国内平台：B站同一套（
// DecideBody.bilibili / bilibili_consent·分区与自制/转载由老板在预览里确认）
export type ContentTikTokDecide = Partial<Pick<_CS["DecideBody"], "tiktok" | "tiktok_consent" | "tiktok_skip" | "bilibili" | "bilibili_consent">>;
// 老板确认时带上 YouTube 设置 + 勾选「符合 YouTube 社区准则、同意按这些设置发布到这个频道」（DecideBody.youtube /
// youtube_consent；和库里不同=当场改了·确认时一起生效）
export type ContentYouTubeDecide = Partial<Pick<_CS["DecideBody"], "youtube" | "youtube_consent">>;

const _cid = (id: number | string) => encodeURIComponent(String(id));
/** 带鉴权取原始响应（下载 zip / 读文件）；401 回登录页，其余错误带上后端人话 detail。 */
async function _authFetch(path: string, timeout = 120000): Promise<Response> {
  if (!API_BASE) throw new Error("no-backend");
  const headers: Record<string, string> = {};
  if (_token) headers["X-Session-Token"] = _token;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  try {
    const r = await fetch(apiUrl(path), { headers, credentials: "include", signal: ctrl.signal });
    if (r.status === 401) { forceSignedOut(); const e: any = new Error("session-expired"); e.status = 401; throw e; }
    if (!r.ok) {
      const e: any = new Error(`HTTP ${r.status}`); e.status = r.status;
      try { const b = await r.json(); if (b?.detail) e.detail = _detailText(b.detail); } catch { /* 非 JSON */ }
      throw e;
    }
    return r;
  } finally { clearTimeout(timer); }
}
async function _saveAs(path: string, fallbackName: string, timeout = 300000): Promise<void> {
  const r = await _authFetch(path, timeout);
  const cd = r.headers.get("content-disposition") || "";
  const m = cd.match(/filename\*=UTF-8''([^;]+)|filename="?([^";]+)"?/i);
  let name = fallbackName;
  try { if (m) name = decodeURIComponent(m[1] || m[2] || "") || fallbackName; } catch { /* 坏编码：用默认名 */ }
  const url = URL.createObjectURL(await r.blob());
  const a = document.createElement("a");
  a.href = url; a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}

const _cBlobs = new Map<string, Promise<string>>();
let _cBlobsFor = "\u0000";
/** 离开内容中心：释放全部 objectURL（防内存涨）。 */
export function contentRevokeAll(): void {
  _cBlobs.forEach((p) => p.then((u) => URL.revokeObjectURL(u)).catch(() => { /* ignore */ }));
  _cBlobs.clear();
}
/** 内容中心文件（/api/content/drafts/{id}/files/{name}）→ objectURL（按地址缓存）。失败 reject。 */
export function contentFileUrl(path: string): Promise<string> {
  if (_cBlobsFor !== _token) { contentRevokeAll(); _cBlobsFor = _token; }
  const hit = _cBlobs.get(path);
  if (hit) return hit;
  const p = _authFetch(path, 300000).then(async (r) => URL.createObjectURL(await r.blob()));
  _cBlobs.set(path, p);
  p.catch(() => { _cBlobs.delete(path); });
  return p;
}
/** 取文件本体（系统分享面板要 File 对象）。 */
export async function contentFileBlob(path: string): Promise<Blob> {
  return (await _authFetch(path, 300000)).blob();
}

/** 上传一个素材（multipart·字段 file）。onProgress(0~1)=上传进度。返回 {media, draft}。 */
export function contentUploadMedia(draftId: number, file: File, onProgress?: (frac: number) => void): Promise<any> {
  return new Promise((resolve, reject) => {
    if (!API_BASE) { reject(new Error("no-backend")); return; }
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_BASE}/api/content/drafts/${_cid(draftId)}/media`);
    xhr.withCredentials = true;
    if (_token) xhr.setRequestHeader("X-Session-Token", _token);
    xhr.timeout = 30 * 60 * 1000;   // 大视频慢网也传得完
    xhr.upload.onprogress = (ev) => { if (ev.lengthComputable) onProgress?.(ev.loaded / Math.max(1, ev.total)); };
    const fail = (status: number, detail?: string) => { const e: any = new Error(`HTTP ${status}`); e.status = status; if (detail) e.detail = detail; reject(e); };
    xhr.onload = () => {
      let body: any = null;
      try { body = JSON.parse(xhr.responseText || "null"); } catch { /* 非 JSON */ }
      if (xhr.status === 401) { forceSignedOut(); fail(401); return; }
      if (xhr.status >= 200 && xhr.status < 300) { resolve(body); return; }
      fail(xhr.status, body?.detail ? _detailText(body.detail) : undefined);
    };
    xhr.onerror = () => fail(0);
    xhr.ontimeout = () => fail(0, "上传超时，请检查网络后重试");
    const fd = new FormData();
    fd.append("file", file, file.name || "media");
    xhr.send(fd);
  });
}

// ── 大文件分片断点续传 / 服务器文件夹导入（协议与重试逻辑在 chunkUpload.ts）──
/** 传一片（原始字节·XHR 才有上传进度）。sha=这一片的 sha256（可空）。失败抛 {status, detail}（0=断网/超时/取消）。 */
export function contentUploadChunk(draftId: number, id: string, index: number, data: Uint8Array, sha: string,
  onLoaded?: (n: number) => void, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (!API_BASE) { reject(new Error("no-backend")); return; }
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_BASE}/api/content/drafts/${_cid(draftId)}/uploads/${encodeURIComponent(id)}/chunks/${index}`);
    xhr.withCredentials = true;
    if (_token) xhr.setRequestHeader("X-Session-Token", _token);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    if (sha) xhr.setRequestHeader("X-Chunk-Sha256", sha);
    xhr.timeout = 15 * 60 * 1000;   // 一片 ≤ 90MB：很慢的上行也够
    xhr.upload.onprogress = (ev) => { onLoaded?.(ev.loaded); };
    const fail = (status: number, detail?: string, name?: string) => {
      const e: any = new Error(`HTTP ${status}`); e.status = status; if (detail) e.detail = detail; if (name) e.name = name; reject(e);
    };
    const onAbort = () => { try { xhr.abort(); } catch { /* ignore */ } };
    if (signal) { if (signal.aborted) { fail(0, "", "AbortError"); return; } signal.addEventListener("abort", onAbort, { once: true }); }
    const done = () => { if (signal) signal.removeEventListener("abort", onAbort); };
    xhr.onload = () => {
      done();
      let body: any = null;
      try { body = JSON.parse(xhr.responseText || "null"); } catch { /* 非 JSON */ }
      if (xhr.status === 401) { forceSignedOut(); fail(401); return; }
      if (xhr.status >= 200 && xhr.status < 300) { resolve(); return; }
      fail(xhr.status, body?.detail ? _detailText(body.detail) : undefined);
    };
    xhr.onerror = () => { done(); fail(0); };
    xhr.ontimeout = () => { done(); fail(0); };
    xhr.onabort = () => { done(); fail(0, "", "AbortError"); };
    xhr.send(data as any);
  });
}
async function _chunkSha(data: Uint8Array): Promise<string> {
  const sub: any = (globalThis as any).crypto?.subtle;
  if (!sub) return "";
  const buf = new Uint8Array(await sub.digest("SHA-256", data));
  return Array.from(buf, (b) => b.toString(16).padStart(2, "0")).join("");
}
export const contentUploads = {
  create: (draftId: number, b: { name: string; size: number; fp: string; source: string }) =>
    req(`/api/content/drafts/${_cid(draftId)}/uploads`, { method: "POST", body: b, timeout: 30000 }),
  list: (draftId: number) => req(`/api/content/drafts/${_cid(draftId)}/uploads`, { retries: 1 }),
  get: (draftId: number, id: string) => req(`/api/content/drafts/${_cid(draftId)}/uploads/${encodeURIComponent(id)}`, { timeout: 30000 }),
  complete: (draftId: number, id: string, sha256: string) =>
    req(`/api/content/drafts/${_cid(draftId)}/uploads/${encodeURIComponent(id)}/complete`, { method: "POST", body: { sha256 }, timeout: 60000 }),
  cancel: (draftId: number, id: string) => req(`/api/content/drafts/${_cid(draftId)}/uploads/${encodeURIComponent(id)}`, { method: "DELETE" }),
  importBrowse: (path: string) => req(`/api/content/import/browse?path=${encodeURIComponent(path || "")}`),
  importFiles: (draftId: number, paths: string[]) =>
    req(`/api/content/drafts/${_cid(draftId)}/import`, { method: "POST", body: { paths }, timeout: 60000 }),
};
/** chunkUpload.uploadChunked 要的网络依赖（绑定到一条草稿）。onCreate=拿到上传编号时回调（界面「放弃」要用）。 */
export function contentChunkDeps(draftId: number, onCreate?: (id: string) => void): UpDeps {
  return {
    create: async (b) => { const v = await contentUploads.create(draftId, b); onCreate?.(v.id); return v; },
    get: (id) => contentUploads.get(draftId, id),
    chunk: (id, i, data, sha, onLoaded, signal) => contentUploadChunk(draftId, id, i, data, sha, onLoaded, signal),
    complete: (id, sha) => contentUploads.complete(draftId, id, sha),
    digest: (data) => _chunkSha(data).catch(() => ""),
  };
}

// ── 对话中枢大文件分片续传（手机拍的大视频·协议同内容中心 G1·续传引擎 chunkUpload.ts 共用）──
// 后端 poc_pharma/chat_upload_api.py：建上传 → 按片号传原始字节（≤ 90MB/片）→ 收尾带整文件 sha256 → 轮询到 done（带回附件 item）。
/** 传一片（原始字节·XHR 才有上传进度）。失败抛 {status, detail}（0=断网/超时/取消）。 */
export function chatUploadChunk(id: string, index: number, data: Uint8Array, sha: string,
  onLoaded?: (n: number) => void, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (!API_BASE) { reject(new Error("no-backend")); return; }
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_BASE}/api/dashboard/chat-uploads/${encodeURIComponent(id)}/chunks/${index}`);
    xhr.withCredentials = true;
    if (_token) xhr.setRequestHeader("X-Session-Token", _token);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    if (sha) xhr.setRequestHeader("X-Chunk-Sha256", sha);
    xhr.timeout = 15 * 60 * 1000;   // 一片 ≤ 90MB：很慢的上行也够
    xhr.upload.onprogress = (ev) => { onLoaded?.(ev.loaded); };
    const fail = (status: number, detail?: string, name?: string) => {
      const e: any = new Error(`HTTP ${status}`); e.status = status; if (detail) e.detail = detail; if (name) e.name = name; reject(e);
    };
    const onAbort = () => { try { xhr.abort(); } catch { /* ignore */ } };
    if (signal) { if (signal.aborted) { fail(0, "", "AbortError"); return; } signal.addEventListener("abort", onAbort, { once: true }); }
    const done = () => { if (signal) signal.removeEventListener("abort", onAbort); };
    xhr.onload = () => {
      done();
      let body: any = null;
      try { body = JSON.parse(xhr.responseText || "null"); } catch { /* 非 JSON */ }
      if (xhr.status === 401) { forceSignedOut(); fail(401); return; }
      if (xhr.status >= 200 && xhr.status < 300) { resolve(); return; }
      fail(xhr.status, body?.detail ? _detailText(body.detail) : undefined);
    };
    xhr.onerror = () => { done(); fail(0); };
    xhr.ontimeout = () => { done(); fail(0); };
    xhr.onabort = () => { done(); fail(0, "", "AbortError"); };
    xhr.send(data as any);
  });
}
const _cuId = (id: string) => encodeURIComponent(String(id || ""));
export const chatUploads = {
  /** 开没开 / 超过多大走分片 / 一片多大 / 现在最多能发多大（按服务器暂存盘余量与企业配额现算）。旧后端 404。 */
  limits: () => req("/api/dashboard/chat-uploads/limits", { retries: 0, timeout: 15000 }),
  create: (b: { name: string; size: number; fp: string; source: string; mime?: string; conv?: string }) =>
    req("/api/dashboard/chat-uploads", { method: "POST", body: b, timeout: 30000 }),
  get: (id: string) => req(`/api/dashboard/chat-uploads/${_cuId(id)}`, { timeout: 30000 }),
  complete: (id: string, sha256: string) =>
    req(`/api/dashboard/chat-uploads/${_cuId(id)}/complete`, { method: "POST", body: { sha256 }, timeout: 60000 }),
  cancel: (id: string) => req(`/api/dashboard/chat-uploads/${_cuId(id)}`, { method: "DELETE" }),
};
/** chunkUpload.uploadChunked 要的网络依赖（对话中枢）。extra=随建上传带上的类型与会话号；onCreate=拿到上传编号（取消要用）；
 *  onView=每次拿到服务端的上传视图（界面据 stage 显示「核对 / 读取视频」）。 */
export function chatChunkDeps(extra: { mime?: string; conv?: string }, onCreate?: (id: string) => void,
  onView?: (v: UpView) => void): UpDeps {
  return {
    create: async (b) => { const v = await chatUploads.create({ ...b, ...extra }); onCreate?.(v.id); onView?.(v); return v; },
    get: async (id) => { const r = await chatUploads.get(id); if (r?.upload) onView?.(r.upload); return { upload: r?.upload, item: r?.item }; },
    chunk: (id, i, data, sha, onLoaded, signal) => chatUploadChunk(id, i, data, sha, onLoaded, signal),
    complete: async (id, sha) => { const r = await chatUploads.complete(id, sha); if (r?.upload) onView?.(r.upload); return r; },
    digest: (data) => _chunkSha(data).catch(() => ""),
  };
}

export const contentApi = {
  meta: () => req("/api/content/meta"),
  list: (o: { status?: string; mine?: boolean; limit?: number; offset?: number } = {}) =>
    req(`/api/content/drafts?limit=${o.limit ?? 100}&offset=${o.offset ?? 0}${o.mine ? "&mine=1" : ""}${o.status ? `&status=${encodeURIComponent(o.status)}` : ""}`),
  get: (id: number) => req(`/api/content/drafts/${_cid(id)}`),
  create: (b: ContentCreateBody) => req("/api/content/drafts", { method: "POST", body: b }),
  update: (id: number, b: ContentUpdateBody) => req(`/api/content/drafts/${_cid(id)}`, { method: "PUT", body: b }),
  remove: (id: number) => req(`/api/content/drafts/${_cid(id)}`, { method: "DELETE" }),
  // 安全闸里有一次审查员复核（后端上限 30 秒）→ 超时放宽
  check: (id: number) => req(`/api/content/drafts/${_cid(id)}/check`, { method: "POST", body: {}, timeout: 70000 }),
  submit: (id: number, channels?: string[]) =>
    req(`/api/content/drafts/${_cid(id)}/submit`, { method: "POST", body: channels ? { channels } : {}, timeout: 70000 }),
  // 只有老板能点；批准必须带预览时看到的内容指纹（看到的=批的），指纹对不上 409。
  // 发 TikTok 且已连接：再带 tt={tiktok: 改后的选项, tiktok_consent: true}（和库里不同=老板当场改了·后端换指纹按新选项发）
  // 或 tt={tiktok_skip: true}（账号信息查不到·这次 TikTok 先手动发）；409=确认时内容刚被别人改动过 / 按新选项算出的问题
  decide: (id: number, action: "approve" | "reject", content_hash: string, comment = "", tt?: ContentTikTokDecide & ContentYouTubeDecide) =>
    req(`/api/content/drafts/${_cid(id)}/decide`, { method: "POST", body: { action, comment, content_hash, ...(tt || {}) }, timeout: 45000 }),
  // TikTok 每帖确认面板：每次打开确认面板都现调——账号昵称/头像/可选可见范围/互动开关/最长时长/问题清单；没连 → connected:false
  tiktokCreatorInfo: (id: number) => req(`/api/content/drafts/${_cid(id)}/tiktok/creator-info`, { retries: 0, timeout: 30000 }),
  // YouTube 每帖确认面板：发到哪个频道 / 今天还能发几条 / 类别与语言选项（YouTube 现查）/ 问题；没连 → connected:false
  youtubeChannelInfo: (id: number, lang: string) =>
    req(`/api/content/drafts/${_cid(id)}/youtube/channel-info?lang=${encodeURIComponent(lang)}`, { retries: 0, timeout: 30000 }),
  // B站投稿设置面板：每次打开现查账号昵称与二级分区表；没连 → connected:false（一次都不调平台）
  bilibiliInfo: (id: number) => req(`/api/content/drafts/${_cid(id)}/bilibili/info`, { retries: 0, timeout: 30000 }),
  removeMedia: (id: number, mid: string) => req(`/api/content/drafts/${_cid(id)}/media/${encodeURIComponent(mid)}`, { method: "DELETE" }),
  render: (id: number, spec: ContentRenderBody) => req(`/api/content/drafts/${_cid(id)}/render`, { method: "POST", body: spec }),
  // 对话剪辑：剪辑描述（GET 不写库）/ 一组固定编辑操作 = 一版（base_rev 对不上 409）/ 撤回 / 出片（final 带看过预览的那一版的 rev）
  getEdit: (id: number) => req(`/api/content/drafts/${_cid(id)}/edit`, { retries: 1 }),
  edit: (id: number, b: ContentEditBody) => req(`/api/content/drafts/${_cid(id)}/edit`, { method: "POST", body: b, timeout: 45000 }),
  editUndo: (id: number, b: ContentEditUndoBody) => req(`/api/content/drafts/${_cid(id)}/edit/undo`, { method: "POST", body: b }),
  editRender: (id: number, b: ContentEditRenderBody) => req(`/api/content/drafts/${_cid(id)}/edit/render`, { method: "POST", body: b }),
  renderStatus: (id: number) => req(`/api/content/drafts/${_cid(id)}/render`, { retries: 0 }),
  renderServer: (id: number, choice: ContentRenderServerBody["choice"]) =>
    req(`/api/content/drafts/${_cid(id)}/render/server`, { method: "POST", body: { choice } as ContentRenderServerBody, retries: 0 }),
  markPublished: (id: number, channels: string[], link = "") =>
    req(`/api/content/drafts/${_cid(id)}/mark-published`, { method: "POST", body: { channels, link } }),
  downloadPackage: (id: number) => _saveAs(`/api/content/drafts/${_cid(id)}/package`, `lucia_project_${id}.zip`),
  downloadSharePack: (id: number) => _saveAs(`/api/content/drafts/${_cid(id)}/share-pack`, `lucia_post_${id}.zip`),
};

// ── 素材库 + 素材自动识别（专业视频·后端 poc_pharma/media_library_api.py）──────────────
// 可见范围同内容中心（老板/经理全企业·员工只自己的草稿）；缩略图走 thumb 地址（带鉴权 fetch 成 blob·用 contentFileUrl）。
// 人工点选不改草稿内容（不回草稿·不动内容指纹）；remember=同机型同设置的素材以后自动套用（只对视频）。
export type MediaProbeChoiceBody = _CS["ProbeChoiceBody"];
// 筛选值 = 各素材 keys 里的值（空字符串也是一档：如「未识别机型」）；undefined = 不按这一轴筛
export type MediaLibraryQuery = { group?: string; date?: string; camera?: string; draft?: string; orientation?: string;
  color?: string; fps?: string; kind?: string; pending?: boolean; draft_id?: number;
  // 素材整理：废片 / 重复（同时返回分组）/ 画面标签 / 有讲话 / 搜索（mode：all 全部·visual 画面·speech 讲话）
  waste?: boolean; dup?: boolean; tag?: string; speech?: boolean; q?: string; mode?: string };
// 人改判（不改草稿内容）：waste→not_waste|auto；dup→keep|not_dup|auto；shot=视频里的第几段
export type MediaSiftMarkBody = _CS["SiftMarkBody"];
export const mediaLibraryApi = {
  meta: () => req("/api/content/library/meta"),
  list: (q: MediaLibraryQuery = {}) => {
    const ps = new URLSearchParams();
    for (const [k, v] of Object.entries(q)) {
      if (v === undefined || v === null) continue;
      ps.set(k, typeof v === "boolean" ? (v ? "1" : "0") : String(v));
    }
    return req(`/api/content/library?${ps.toString()}`, { retries: 0 });
  },
  probe: (draftId: number, mediaId: string) => req(`/api/content/drafts/${_cid(draftId)}/media/${_cid(mediaId)}/probe`),
  setProbe: (draftId: number, mediaId: string, b: MediaProbeChoiceBody) =>
    req(`/api/content/drafts/${_cid(draftId)}/media/${_cid(mediaId)}/probe`, { method: "PUT", body: b }),
  presets: () => req("/api/content/library/presets"),
  forgetPreset: (key: string) => req(`/api/content/library/presets/${_cid(key)}`, { method: "DELETE" }),
  // 素材整理：单个素材的镜头分段 / 废片依据 / 画面标签 / 讲话转写；人改判；某一时刻的画面（带鉴权·用 contentFileUrl 取）
  sift: (draftId: number, mediaId: string) => req(`/api/content/drafts/${_cid(draftId)}/media/${_cid(mediaId)}/sift`),
  mark: (draftId: number, mediaId: string, b: MediaSiftMarkBody) =>
    req(`/api/content/drafts/${_cid(draftId)}/media/${_cid(mediaId)}/sift/mark`, { method: "PUT", body: b }),
  framePath: (draftId: number, mediaId: string, t: number) =>
    `/api/content/drafts/${_cid(draftId)}/media/${_cid(mediaId)}/frame?t=${Math.max(0, Math.round(t * 10) / 10)}`,
  // 代理文件（大素材的低码率 H.264 版·素材库里播放·带鉴权·用 contentFileUrl 取）
  proxyPath: (draftId: number, mediaId: string) => `/api/content/drafts/${_cid(draftId)}/media/${_cid(mediaId)}/proxy`,
};

/** 上传用户自己的 .cube LUT（成片卡「高级设置」）。返回 {lut: {name, sha256, label, size}}；失败 reject（e.detail=人话）。 */
export async function contentUploadLut(draftId: number, file: File): Promise<any> {
  if (!API_BASE) throw new Error("no-backend");
  const fd = new FormData();
  fd.append("file", file, file.name || "lut.cube");
  const headers: Record<string, string> = {};
  if (_token) headers["X-Session-Token"] = _token;
  const r = await fetch(`${API_BASE}/api/content/drafts/${_cid(draftId)}/lut`, { method: "POST", body: fd, credentials: "include", headers });
  let body: any = null;
  try { body = await r.json(); } catch { /* 非 JSON */ }
  if (r.status === 401) { forceSignedOut(); const e: any = new Error("HTTP 401"); e.status = 401; throw e; }
  if (!r.ok) { const e: any = new Error(`HTTP ${r.status}`); e.status = r.status; if (body?.detail) e.detail = _detailText(body.detail); throw e; }
  return body;
}

// ── 渠道与数据接入：钉钉 / LINE / Zalo / Slack / Teams 粘贴凭证接入等 ──
// 保存凭证 = 高危（存平台令牌）→ 后端要先再验身，withReauth 统一弹框重放
export const b6Api = {
  credsOptions: () => req("/api/dashboard/channels/creds"),
  credsConnect: (key: string, values: Record<string, string>) =>
    withReauth(() => req(`/api/dashboard/channels/creds/${encodeURIComponent(key)}`, { method: "POST", body: { values }, timeout: 45000 })),
  credsDisconnect: (key: string) =>
    req(`/api/dashboard/channels/creds/${encodeURIComponent(key)}/disconnect`, { method: "POST", body: {} }),
  // 邮件：看信 / 改稿 / 确认卡 / 发送 = 老板 + 经理；接入（再验身）/ 断开 / 规则 = 老板
  emailStatus: () => req("/api/dashboard/email/status"),
  emailConnect: (values: Record<string, string>) =>
    withReauth(() => req("/api/dashboard/email/connect", { method: "POST", body: { values }, timeout: 60000 })),
  emailDisconnect: () => req("/api/dashboard/email/disconnect", { method: "POST", body: {} }),
  emailList: (status = "") => req(`/api/dashboard/email/messages${status ? `?status=${encodeURIComponent(status)}` : ""}`),
  emailGet: (id: number) => req(`/api/dashboard/email/messages/${Number(id)}`),
  emailSaveDraft: (id: number, draft: string) => req(`/api/dashboard/email/messages/${Number(id)}/draft`, { method: "PUT", body: { draft } }),
  emailRedraft: (id: number) => req(`/api/dashboard/email/messages/${Number(id)}/redraft`, { method: "POST", body: {}, timeout: 120000 }),
  emailHandled: (id: number) => req(`/api/dashboard/email/messages/${Number(id)}/handled`, { method: "POST", body: {} }),
  emailPreview: (id: number) => req(`/api/dashboard/email/messages/${Number(id)}/preview`, { method: "POST", body: {} }),
  emailSend: (id: number, token: string) => req(`/api/dashboard/email/messages/${Number(id)}/send`, { method: "POST", body: { token }, timeout: 60000 }),
  emailRules: () => req("/api/dashboard/email/rules"),
  emailSetRules: (rules: any[], default_action: string) => req("/api/dashboard/email/rules", { method: "PUT", body: { rules, default_action } }),
  // 自动回执：出厂关·老板写死的固定文字·保存 / 开关要再验身（打开后系统会自动对外发信）
  emailReceipt: () => req("/api/dashboard/email/receipt"),
  emailSetReceipt: (on: boolean, subject: string, text: string) =>
    withReauth(() => req("/api/dashboard/email/receipt", { method: "PUT", body: { on, subject, text } })),
  // 短信：通知 = 老板 + 经理；营销与退订名单 = 老板
  smsStatus: () => req("/api/dashboard/sms/status"),
  smsPreview: (body: { template_code: string; phones: string[]; params: Record<string, string> }) =>
    req("/api/dashboard/sms/preview", { method: "POST", body }),
  smsSend: (body: { template_code: string; phones: string[]; params: Record<string, string>; token: string }) =>
    req("/api/dashboard/sms/send", { method: "POST", body, timeout: 120000 }),
  smsOptout: (phone: string, action: "add" | "remove") => req("/api/dashboard/sms/optout", { method: "POST", body: { phone, action } }),
  // 电商订单：老板 + 经理（订单金额 = 经营数据）；立即同步只老板
  ecomPlatforms: () => req("/api/dashboard/ecom/platforms"),
  ecomPreview: (platform: string, file: File) => b6Upload("/api/dashboard/ecom/import/preview", file, { platform }),
  ecomCommit: (token: string) => req("/api/dashboard/ecom/import/commit", { method: "POST", body: { token }, timeout: 120000 }),
  ecomOrders: (platform = "", status = "") => req(`/api/dashboard/ecom/orders?platform=${encodeURIComponent(platform)}&status=${encodeURIComponent(status)}`),
  ecomSync: () => req("/api/dashboard/ecom/sync", { method: "POST", body: {}, timeout: 120000 }),
  ecomDelete: (id: number) => req(`/api/dashboard/ecom/orders/${Number(id)}/delete`, { method: "POST", body: {} }),   // 只老板·按条删整条订单（买家个人信息）
  // 收款对账：老板 + 经理（资金流水 = 财务数据）
  reconImport: (source: string, file: File) => b6Upload("/api/dashboard/recon/import", file, { source }),
  reconTxns: (status = "") => req(`/api/dashboard/recon/txns?status=${encodeURIComponent(status)}`),
  reconMatch: (id: number, order_ref: string) => req(`/api/dashboard/recon/txns/${Number(id)}/match`, { method: "POST", body: { order_ref } }),
  reconDelete: (id: number) => req(`/api/dashboard/recon/txns/${Number(id)}/delete`, { method: "POST", body: {} }),   // 只老板·按条删一笔流水（对方户名）
  // 电商平台客服：规则与状态（资质办下来前一律即将开放）
  ecomKefuPlatforms: () => req("/api/dashboard/ecom-kefu/platforms"),
};

/** 全渠道客户身份：待确认列表 / 认与不认（老板 + 经理·只有渠道与打码称呼·不出号码邮箱）。 */
export const omniApi = {
  pending: () => req("/api/dashboard/omni/identity/pending"),
  decide: (id: number, approve: boolean, entity_id: number | null) =>
    req(`/api/dashboard/omni/identity/${Number(id)}/decide`, { method: "POST", body: { approve, entity_id } }),
};

// ── 进销存 / 财务软件对接（只读·老板 + 经理；连官方接口 / 断开只老板·填凭证再验身）──
export const erpApi = {
  vendors: () => req("/api/dashboard/erp/vendors"),
  // date_format = auto / dmy（日/月/年）/ mdy（月/日/年）——「01/02/2026」这种写法自动判不出时后端回 409，请人选了再来
  preview: (file: File, kind = "", vendor = "", date_format = "auto") =>
    b6Upload("/api/dashboard/erp/preview", file, { kind, vendor, date_format }),
  remap: (b: { token: string; kind?: string; vendor?: string; mapping?: Record<string, number | string | null>; date_format?: string }) =>
    req("/api/dashboard/erp/remap", { method: "POST", body: b, timeout: 60000 }),
  commit: (b: { token: string; kind?: string; vendor?: string; edition?: string; legal_entity?: string; date_format?: string;
    mapping?: Record<string, number | string | null> }) => req("/api/dashboard/erp/import", { method: "POST", body: b, timeout: 60000 }),
  batches: () => req("/api/dashboard/erp/batches"),
  revoke: (id: number) => req(`/api/dashboard/erp/batches/${Number(id)}/revoke`, { method: "POST", body: {} }),
  resume: (id: number) => req(`/api/dashboard/erp/batches/${Number(id)}/resume`, { method: "POST", body: {} }),
  apiStatus: () => req("/api/dashboard/erp/api"),
  apiStart: (key: string, lang: string, account_id = "") =>
    req(`/api/dashboard/erp/api/${encodeURIComponent(key)}/start`, { method: "POST", body: { lang, account_id } }),
  apiProgress: (key: string, session: string) =>
    req(`/api/dashboard/erp/api/${encodeURIComponent(key)}/progress`, { method: "POST", body: { session } }),
  apiDirect: (key: string, values: Record<string, string>) =>
    withReauth(() => req(`/api/dashboard/erp/api/${encodeURIComponent(key)}/direct`, { method: "POST", body: { values }, timeout: 45000 })),
  apiSync: (key: string) => req(`/api/dashboard/erp/api/${encodeURIComponent(key)}/sync`, { method: "POST", body: { kinds: [] } }),
  apiDisconnect: (key: string) => req(`/api/dashboard/erp/api/${encodeURIComponent(key)}/disconnect`, { method: "POST", body: {} }),
};

// 数据中枢：字段映射 / 企业自定义属性 / 跨系统报表 / 数据质量体检（建在业务视图上·只读）字段映射清单 = 老板 / 经理 / 有
//   导入授权的管理员；确认 = 老板 / 有导入授权的管理员（再验身）；报表与体检 = 老板 + 经理
export const datahubApi = {
  status: () => req("/api/dashboard/datahub/status"),
  fields: () => req("/api/dashboard/datahub/fields"),
  fieldDecide: (id: number, action: "map" | "custom" | "reset", target?: string, label?: string) =>
    withReauth(() => req(`/api/dashboard/datahub/fields/${Number(id)}/decide`, { method: "POST", body: { action, target: target ?? null, label: label ?? null } })),
  fieldsSuggest: () => req("/api/dashboard/datahub/fields/suggest", { method: "POST", body: {} }),
  customAttrs: () => req("/api/dashboard/datahub/custom-attrs"),
  customAttrValues: (id: number, value = "") => req(`/api/dashboard/datahub/custom-attrs/${Number(id)}/values?value=${encodeURIComponent(value)}`, { timeout: 60000 }),
  // C12-3 跨系统报表：清单 / 一张报表 / 导出（受信重建 + 打码）/ 现在统计（后台·不花积分）
  reports: () => req("/api/dashboard/datahub/reports"),
  report: (rid: string, legalEntity = "") => req(`/api/dashboard/datahub/reports/${encodeURIComponent(rid)}?legal_entity=${encodeURIComponent(legalEntity)}`, { timeout: 90000 }),
  reportExportPath: (rid: string, fmt: "xlsx" | "csv", legalEntity = "", mask = false, lang = "zh") =>
    `/api/dashboard/datahub/reports/${encodeURIComponent(rid)}/export?fmt=${fmt}&legal_entity=${encodeURIComponent(legalEntity)}&mask=${mask ? "phone,id_card" : ""}&lang=${encodeURIComponent(lang)}`,
  scanNow: () => req("/api/dashboard/datahub/scan", { method: "POST", body: {} }),
  // C12-4 数据质量体检：看 = 老板 + 经理；合并 / 拆开再验身；以某来源为准只老板（再验身）
  health: () => req("/api/dashboard/datahub/health"),
  healthIgnore: (fid: string) => req(`/api/dashboard/datahub/health/${encodeURIComponent(fid)}/ignore`, { method: "POST", body: {} }),
  healthPair: (fid: string, decision: "merge" | "split") =>
    withReauth(() => req(`/api/dashboard/datahub/health/${encodeURIComponent(fid)}/pair`, { method: "POST", body: { decision } })),
  healthRule: (fid: string, source: string) =>
    withReauth(() => req(`/api/dashboard/datahub/health/${encodeURIComponent(fid)}/rule`, { method: "POST", body: { source } })),
};

/** 上传一个文件（订单导出 / 银行流水 / 账单）到给定接口，附带表单字段。失败 reject（e.status / e.detail=人话）。 */
export async function b6Upload(path: string, file: File, fields: Record<string, string> = {}): Promise<any> {
  if (!API_BASE) throw new Error("no-backend");
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) fd.append(k, v);
  fd.append("file", file, file.name || "upload.csv");
  const headers: Record<string, string> = {};
  if (_token) headers["X-Session-Token"] = _token;
  const r = await fetch(`${API_BASE}${path}`, { method: "POST", body: fd, credentials: "include", headers });
  let body: any = null;
  try { body = await r.json(); } catch { /* 非 JSON */ }
  if (r.status === 401) { forceSignedOut(); const e: any = new Error("HTTP 401"); e.status = 401; throw e; }
  if (!r.ok) { const e: any = new Error(`HTTP ${r.status}`); e.status = r.status; if (body?.detail) e.detail = _detailText(body.detail); throw e; }
  return body;
}

// 商业化新面板（充值 / 开票 / 工单 / 帮助中心 / 月度报告）的请求在 commerceApi.ts——共用上面的 apiReq（与 同一个·鉴权头 / 402 / 428 分型一致）

/** （末尾小毛病）：各自写 fetch 的上传 / 识别 / 下载按 req() 同一口径处理 401 与 402——401 → 清会话并回登录页（原来有的只
 *  清 token 不回登录页、有的不处理）；402 → 按 X-QK-402 分型：断供弹全屏拦截层，积分不足只把人话带回页面。返回要抛出的
 *  错误；不是这两种返回 null。读 body 用 clone()，调用方之后还能照常读。 */
export async function authErrorOf(r: Response): Promise<any | null> {
  if (r.status === 401) { forceSignedOut(); const e: any = new Error("session-expired"); e.status = 401; return e; }
  if (r.status === 402) {
    let msg = "服务已暂停，请联系服务提供商。";
    try { const b = await r.clone().json(); if (b?.detail) msg = _detailText(b.detail); } catch { /* 无 body */ }
    const kind = (r.headers && r.headers.get && r.headers.get("X-QK-402")) || "";
    const isPoints = kind ? kind !== "suspend" : /积分/.test(msg);
    if (!isPoints) { try { _onSuspended?.(msg); } catch { /* ignore */ } }
    const e: any = new Error(isPoints ? "points-insufficient" : "instance-suspended");
    e.status = 402; e.detail = msg; if (!isPoints) e.suspended = true;
    return e;
  }
  return null;
}

/** 带会话头下载一个文件（CSV 导出等·纯 <a href> 只带 cookie 会 401）。 */
export async function downloadAuthed(path: string, filename: string): Promise<void> {
  if (!API_BASE) throw new Error("no-backend");
  const r = await fetch(`${API_BASE}${path}`, { headers: _token ? { "X-Session-Token": _token } : {}, credentials: "include" });
  const ae = await authErrorOf(r); if (ae) throw ae;   // 小毛病修：401 原来只清 token 不回登录页
  if (!r.ok) { const e: any = new Error(`HTTP ${r.status}`); e.status = r.status; throw e; }
  const url = URL.createObjectURL(await r.blob());
  const a = document.createElement("a");
  a.href = url; a.download = filename; a.click();
  URL.revokeObjectURL(url);
}
