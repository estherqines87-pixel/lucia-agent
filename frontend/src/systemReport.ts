// 系统上线 / 系统状态 / 健康报告 共用的「检查项」唯一数据源。根因：后端「就绪检查」(go-live·7 项) 与「上线三道闸」
// (launch-gates·3 项) 是同一批事实的两种视角——资料处理/价格红线/知识库自测三项在两个接口里各出现一次，前端分列分计 → 列
// 表 5 条、数字 3。本模块把两份按稳定 id 合并去重（每项一个 id + 状态 + 所属阶段），页顶计数、系统状态卡、系统上线页、
// 健康报告全部只读这里、只用 summarize() 一个算法 → 数字与列表永远一致（回归锁 test_system_redesign_1011）。纯函数·零依
// 赖（无 React/i18n）：node 可直接跑 .ts 做对拍；文案是中文原文，渲染处再 t()。判定一行不改：上线按钮仍由后端三道闸放行；
// 这里只是「怎么数、怎么列」。

export type ItemState = "ok" | "bad" | "off" | "na" | "wait";
// ok=正常/就绪 · bad=需要处理（唯一计入「需要处理」）· off=未开通（可选·不算异常）· na=无状态信号 · wait=检测中
export type ReportGroup = "launch" | "service" | "channel" | "publish" | "connection";
export type FixTarget = "kb" | "redline" | "selftest" | "files" | "prices" | "staff" | "jinnang" | "";

export type ReportRow = {
  id: string;                 // 稳定 id（launch:kb / service:db / channel:whatsapp …）——同一 id 全站只出现一次
  group: ReportGroup;
  name: string;               // 专业短名（中文原文·渲染处 t()）
  state: ItemState;
  detail: string;             // 现状一句话（正常时）
  reason: string;             // 需要处理时的原因（后端原话·渲染处 td()）
  required?: boolean;         // launch：上线必需（=后端三道闸之一）
  fix?: FixTarget;            // launch：去处理的目标
  channel?: string;           // channel：通道键（feishu/wecom/wechat/kefu/workbuddy/whatsapp/messenger/instagram/telegram）
                              // publish：发布平台键（facebook/instagram/threads/tiktok/youtube）
  account?: string;           // publish：已连接的主页名 / 账号名（数据·原样显示不翻译）
  soon?: boolean;             // publish：即将开放（服务商的平台审核还没过·老板侧无事可做）
  trial?: boolean;            // channel：已接通但还在试运行（只接待测试名单·真客户的消息先不回）——后端 channels[].trial.on
  page?: string;              // connection：去处理要到的页面（后端连接中心给的页名）
};

// ── 上线检查 ────────────────────────────────────────────────────────────────
// 后端 key → 专业名 + 正常时的说明 + 去处理目标 + 排序。名称按 命名标准（名词短语·不写成句子）。
export const LAUNCH_META: Record<string, { name: string; desc: string; todo: string; fix: FixTarget; order: number }> = {
  kb: { name: "知识库", desc: "已有可检索的资料", todo: "尚无可检索的资料", fix: "kb", order: 1 },
  product: { name: "产品目录", desc: "产品已导入", todo: "尚未导入产品", fix: "prices", order: 2 },
  staff: { name: "员工与权限", desc: "员工已配置角色", todo: "尚未配置员工", fix: "staff", order: 3 },
  jinnang: { name: "企业口径", desc: "公司介绍、主营业务与话术风格已配置", todo: "尚未填写公司介绍、主营业务与话术风格", fix: "jinnang", order: 4 },
  redline: { name: "价格红线", desc: "所有品类已核对", todo: "有品类尚未核对", fix: "redline", order: 5 },
  files: { name: "资料处理", desc: "上传的资料已全部处理", todo: "有资料尚未处理完", fix: "files", order: 6 },
  selftest: { name: "知识库自测", desc: "自测通过", todo: "自测尚未通过", fix: "selftest", order: 7 },
};
// 后端三道闸（上线必需）——拿不到 launch-gates（旧后端/失败）时按这份默认标注
export const LAUNCH_REQUIRED_DEFAULT = ["files", "redline", "selftest"];

// 旧后端的检查项可能没有 key：按原中文标签认（顺序有讲究：「知识库自测」须先于「知识库」）
const LABEL_TO_ID: Array<[RegExp, string]> = [
  [/自测/, "selftest"], [/资料.*处理|处理完/, "files"], [/价格红线|红线/, "redline"],
  [/口径/, "jinnang"], [/产品/, "product"], [/员工|权限/, "staff"], [/知识库/, "kb"],
];
export function launchIdOf(x: any): string {
  const k = String(x?.key || "").trim();
  if (k) return k;
  const label = String(x?.label || x?.name || "");
  for (const [re, id] of LABEL_TO_ID) if (re.test(label)) return id;
  return label ? `x:${label}` : "";
}
// 未知 key（将来后端新增）的兜底名：去掉括号说明，留名词
const bareName = (label: string): string => label.replace(/[（(][^）)]*[）)]/g, "").trim() || label;

// 正常时的说明：后端 hint 带数字才显示（「331 个产品」「6 名在职」），「10 片」改说人话；否则用静态说明
const okDetail = (id: string, hint: string): string => {
  const h = String(hint || "").trim();
  const m = h.match(/^(\d+)\s*片$/);
  if (m) return `已收录 ${m[1]} 个资料片段`;
  if (/\d/.test(h)) return h;
  return LAUNCH_META[id]?.desc || "";
};

/** 就绪检查(go-live checks) ∪ 上线三道闸(launch-gates) → 去重后的上线检查清单。
 *  同一 id 两边都有：任一边没过就算没过（宁严勿宽）；原因优先取三道闸的（更具体），其次就绪检查的说明。 */
export function launchRows(checks: any[] | null | undefined, gates: any[] | null | undefined): ReportRow[] {
  const cs = Array.isArray(checks) ? checks : [];
  const gs = Array.isArray(gates) ? gates : [];
  const req = new Set(gs.length ? gs.map((g) => launchIdOf(g)).filter(Boolean) : LAUNCH_REQUIRED_DEFAULT);
  const by = new Map<string, { ok: boolean; reason: string; hint: string; label: string; seen: number }>();
  let seq = 0;
  const put = (id: string, ok: boolean, reason: string, hint: string, label: string) => {
    if (!id) return;
    const cur = by.get(id);
    if (!cur) { by.set(id, { ok, reason: ok ? "" : reason, hint, label, seen: seq++ }); return; }
    cur.ok = cur.ok && ok;
    if (!ok && reason && !cur.reason) cur.reason = reason;
    if (!cur.hint && hint) cur.hint = hint;
  };
  for (const g of gs) {
    const ok = !!g?.pass;
    put(launchIdOf(g), ok, String(g?.reason || ""), "", String(g?.label || g?.key || ""));
  }
  for (const c of cs) {
    const ok = !!c?.ok;
    const note = String(c?.detail || c?.hint || c?.note || "");
    put(launchIdOf(c), ok, ok ? "" : note, ok ? note : "", String(c?.label || c?.name || ""));
  }
  const rows: ReportRow[] = [];
  for (const [id, v] of by) {
    const meta = LAUNCH_META[id];
    rows.push({
      id: `launch:${id}`, group: "launch",
      name: meta?.name || bareName(v.label) || id,
      state: v.ok ? "ok" : "bad",
      detail: v.ok ? okDetail(id, v.hint) : "",
      reason: v.ok ? "" : (v.reason || meta?.todo || "尚未完成"),
      required: req.has(id),
      fix: meta?.fix || "kb",
    });
  }
  const ord = (r: ReportRow) => LAUNCH_META[r.id.slice(7)]?.order ?? 100 + (by.get(r.id.slice(7))?.seen ?? 0);
  return rows.sort((a, b) => ord(a) - ord(b));
}

// ── 运行服务 ────────────────────────────────────────────────────────────────
// st = /api/dashboard/system-status；没拿到（加载中/失败）→ 检测中，绝不谎报正常
export function serviceRows(st: any): ReportRow[] {
  const known = !!(st && "redis_ok" in st);
  const one = (id: string, name: string, ok: any, desc: string): ReportRow => ({
    id: `service:${id}`, group: "service", name,
    state: !known ? "wait" : ok ? "ok" : "bad",
    detail: desc, reason: known && !ok ? "暂时连接不上，系统会自动重试；持续异常请联系服务台" : "",
  });
  return [
    one("bus", "消息服务", st?.redis_ok, "AI 同事之间的消息通道"),
    one("db", "数据库", st?.db_ok, "业务数据与知识库存储"),
  ];
}

// ── 渠道 ────────────────────────────────────────────────────────────────────
export const OVERSEAS_KEYS = ["whatsapp", "messenger", "instagram", "telegram"] as const;
export type OverseasKey = typeof OVERSEAS_KEYS[number];
// 粘贴凭证接入的新渠道（ChannelCredsConnect）。钉钉 / Slack / Teams 归「团队协作」，LINE / Zalo 归「客户触达」
export const EXTRA_IM_KEYS = ["dingtalk", "line", "zalo", "slack", "teams"] as const;
export const TEAM_IM_KEYS = ["feishu", "wecom", "wechat", "workbuddy", "dingtalk", "slack", "teams"];
export const CHANNEL_NAMES: Record<string, string> = {
  feishu: "飞书", wecom: "企业微信", wechat: "微信", kefu: "网页客服", workbuddy: "WorkBuddy",
  whatsapp: "WhatsApp", messenger: "Messenger", instagram: "Instagram", telegram: "Telegram",
  dingtalk: "钉钉", line: "LINE", zalo: "Zalo", slack: "Slack", teams: "Microsoft Teams",
};

/** 渠道行。overseas = /api/dashboard/channels 的 channels 数组：undefined=还在加载（检测中）；
 *  null=拿不到（旧后端没有该接口/失败）→ 四行「未连接」，不谎报接通。 */
export function channelRows(st: any, overseas: any[] | null | undefined, opts: { online?: boolean } = {}): ReportRow[] {
  const known = !!(st && "redis_ok" in st);
  const row = (k: string, state: ItemState, detail: string, reason = ""): ReportRow =>
    ({ id: `channel:${k}`, group: "channel", channel: k, name: CHANNEL_NAMES[k] || k, state, detail, reason });
  const out: ReportRow[] = [];
  // 飞书四态：真连通=正常；配了连不上=需要处理（带原因）；没配=未开通（可选）。前后端兼容同老卡
  const fsCfg = !!st?.feishu_configured;
  const fsLive = st?.feishu_live === undefined ? fsCfg : !!st?.feishu_live;
  out.push(!known ? row("feishu", "wait", "")
    : fsLive ? row("feishu", "ok", "已连接 · 在群里 @ AI 同事即可指派任务")
      : fsCfg ? row("feishu", "bad", "已配置 · 暂时连不上", String(st?.feishu_why || "凭证或网络问题"))
        : row("feishu", "off", "未连接 · 可选"));
  out.push(!known ? row("wecom", "wait", "") : st?.wecom_on ? row("wecom", "ok", "已连接 · 在工作台打开应用即可对话") : row("wecom", "off", "未连接"));
  out.push(!known ? row("wechat", "wait", "") : st?.wechat_on ? row("wechat", "ok", "已连接 · 在手机微信里直接对话") : row("wechat", "off", "未连接"));
  out.push(opts.online ? row("kefu", "ok", "正在接待客户咨询") : row("kefu", "off", "上线后开始接待"));
  // WorkBuddy 没有任何可探测的状态信号 → 中性（不画绿灯、不计数）——原来恒绿=摆设
  out.push(row("workbuddy", "na", "随交付提供接入包 · 手机上随时指挥团队"));
  const list = Array.isArray(overseas) ? overseas : null;
  for (const k of [...OVERSEAS_KEYS, ...EXTRA_IM_KEYS] as string[]) {
    if (overseas === undefined) { out.push(row(k, "wait", "")); continue; }
    const c = list ? list.find((x: any) => x?.key === k) : null;
    const s = String(c?.state || "off");
    // 接通了但还在试运行＝真客户发来的消息暂时不回——渠道行上必须写出来，不能只写「已连接」。后端每个渠道带 trial: {on:
    // bool}；没有这个字段（旧后端）＝没在试运行，显示与原来逐字一样。
    if (s === "ok" && c?.trial?.on === true) { out.push({ ...row(k, "ok", "试运行中 · 真客户暂不回复"), trial: true }); continue; }
    out.push(s === "ok" ? row(k, "ok", "已连接")
      : s === "error" ? row(k, "bad", "连接异常", String(c?.reason || "最近有异常"))
        : row(k, "off", "未连接"));
  }
  return out;
}

// ── 发布渠道（TikTok）──────────────────────────────
// 老板确认过的内容自动发到这些平台；与消息渠道分开登记（同一个 Instagram 可以只收私信、只发帖或都开）。YouTube（Google
// 官方授权·一次授权一个频道·每日上传名额全体客户共用、按企业分配）国内平台：B站 / 快手（官方授权）、微信公众号（客户自
// 己的开发者凭证）、企业微信客户朋友圈（成员确认后发表）
export const PUBLISH_KEYS = ["facebook", "instagram", "threads", "tiktok", "youtube", "bilibili", "kuaishou", "wechat_mp", "wecom_moments"] as const;
export type PublishKey = typeof PUBLISH_KEYS[number];
export const PUBLISH_NAMES: Record<string, string> = { facebook: "Facebook 主页", instagram: "Instagram", threads: "Threads", tiktok: "TikTok",
  youtube: "YouTube", bilibili: "B站", kuaishou: "快手", wechat_mp: "微信公众号", wecom_moments: "企业微信客户朋友圈" };

/** 发布渠道行。platforms = /api/dashboard/channels/publish 的 platforms：undefined=还在加载（检测中）；
 *  null=拿不到（旧后端没有该接口/失败）→ 每个平台一行「未连接」，不谎报接通（旧后端没有 TikTok 也照此显示「未连接」）。
 *  已连接且正常=ok；已连接但授权失效/最近检查没过=bad（计入「需要处理」）；即将开放/暂不可用/未连接=off（可选·不算异常）。 */
export function publishRows(platforms: any[] | null | undefined): ReportRow[] {
  const row = (k: string, state: ItemState, detail: string, reason = "", extra: Partial<ReportRow> = {}): ReportRow =>
    ({ id: `publish:${k}`, group: "publish", channel: k, name: PUBLISH_NAMES[k] || k, state, detail, reason, ...extra });
  const list = Array.isArray(platforms) ? platforms : null;
  return PUBLISH_KEYS.map((k) => {
    if (platforms === undefined) return row(k, "wait", "");
    const p = list ? list.find((x: any) => x?.key === k) : null;
    const c = p?.connection;
    if (c) {
      const account = String(c.label || p?.auto?.account || "");
      return String(c.status || "ok") === "error"
        ? row(k, "bad", "连接异常", String(p?.auto?.reason || "最近一次检查没有通过"), { account })
        : row(k, "ok", "已连接", "", { account });
    }
    // 后端原话「即将开放：服务商正在完成平台审核」——「即将开放」由胶囊显示，这里只留后半句原因
    if (p?.coming_soon) return row(k, "off", "即将开放", String(p.unavailable_reason || "").replace(/^即将开放[:：]\s*/, ""), { soon: true });
    if (p && !p.available && p.unavailable_reason) return row(k, "off", "暂不可用", String(p.unavailable_reason));
    return row(k, "off", "未连接");
  });
}

// ── 统一计数（唯一算法）──────────────────────────────────────────────────────
export type Summary = { bad: number; ok: number; off: number; wait: number; total: number };
export function summarize(rows: ReportRow[]): Summary {
  const s: Summary = { bad: 0, ok: 0, off: 0, wait: 0, total: rows.length };
  for (const r of rows) {
    if (r.state === "bad") s.bad += 1;
    else if (r.state === "ok") s.ok += 1;
    else if (r.state === "wait") s.wait += 1;
    else s.off += 1;
  }
  return s;
}
// ── CRM 与进销存 / 财务软件的连接──────────────────────────────
// 原来页顶「需要处理」不含这两类：CRM 授权失效时页顶写「0 需要处理」，同一页的连接中心写「1 个要处理」、CRM 卡写「1 项需要处理」。
// 数据 = 连接中心接口（/api/dashboard/connections/overview）的 groups；只取 crm / erp 两组——聊天渠道与发布平台已在上面两组里，
// 再算一遍就重复了。某一组读不到（read_error）或整份没读到 → 不出行、不计数（读不到不当成「没问题」也不当成「有问题」，
// 那一组在连接中心卡上自己写「读不到」）。
export const CONNECTION_GROUP_KEYS = ["crm", "erp"] as const;
const CONN_STATE: Record<string, ItemState> = { connected: "ok", attention: "bad", not_connected: "off", off: "off", coming_soon: "na" };
export function connectionRows(groups: any[] | null | undefined): ReportRow[] {
  if (!Array.isArray(groups)) return [];
  const out: ReportRow[] = [];
  for (const g of groups) {
    const gk = String(g?.key || "");
    if (!(CONNECTION_GROUP_KEYS as readonly string[]).includes(gk) || g?.read_error || !Array.isArray(g?.items)) continue;
    for (const it of g.items) {
      const state: ItemState = CONN_STATE[String(it?.state || "")] || "bad";   // 认不出的状态后端也归「需要处理」
      const detail = String(it?.detail || "");
      out.push({ id: `connection:${gk}:${String(it?.key || "")}`, group: "connection", channel: gk, name: String(it?.name || it?.key || ""),
        state, detail: state === "bad" ? "" : (detail || (state === "ok" ? "已连接" : state === "na" ? "即将开放" : "未连接")),
        reason: state === "bad" ? (detail || "需要处理") : "", soon: state === "na", page: String(g?.page || "") });
    }
  }
  return out;
}

/** 全部检查行（健康报告 = 系统上线页 = 系统状态页同一份）：上线检查 + 服务 + 渠道 + 发布渠道 + CRM / 进销存连接。
 *  publish 不传（键不存在）= 不列发布渠道（旧调用方原样）；传 undefined = 检测中。connections 同理（不传 / 没读到 = 不列）。 */
export function allRows(i: { checks?: any[] | null; gates?: any[] | null; st?: any; overseas?: any[] | null; online?: boolean;
  publish?: any[] | null; connections?: any[] | null }): ReportRow[] {
  return [...launchRows(i.checks, i.gates), ...serviceRows(i.st), ...channelRows(i.st, i.overseas, { online: i.online }),
    ...("publish" in i ? publishRows(i.publish) : []), ...connectionRows(i.connections)];
}

// ── 开箱四步：「智能引导」弹窗与系统上线页「快速开始」卡的唯一判定 ──────────────
// 录新人开箱视频时发现：同一时刻弹窗写「4 步完成 1 步 · 接入飞书 ✓ 已选择暂不用飞书」，旁边快速开始卡却是 0/4、连接飞书未完成。
// 根因：两处各算各的——弹窗把「暂不用飞书」算已处理，卡片只认飞书通道已接通；知识库一步弹窗看三项、卡片只看一项。
// 现在两处都只读这里（同一份 launchRows + 飞书通道 + 上线状态 + 开箱引导状态），数出来的步数永远一样。
export type GuideKey = "feishu" | "kb" | "redline" | "live";
export type GuideStep = { key: GuideKey; done: boolean; skipped?: boolean };
// 开箱引导状态里还停在「飞书接入」这一步的几种（已经越过这一步而通道没接 = 老板选了「暂不用飞书」）
const ONB_BEFORE_FEISHU = ["none", "feishu_setup", "feishu_config"];
/** 老板是否选了「暂不用飞书」：后端明说（feishu_skipped）优先；旧后端没有这个字段 → 按引导是否已越过飞书一步推断。
 *  飞书真接通了就不算「暂不用」（接通优先）。onb = /api/dashboard/onboarding 的回包（读不到传 null）。 */
export function feishuSkipped(feishuOn: boolean, onb: any): boolean {
  if (feishuOn || !onb) return false;
  if (onb.feishu_skipped === true) return true;
  return !ONB_BEFORE_FEISHU.includes(String(onb.state || "none"));
}
/** 开箱四步各自算不算完成。launch = launchRows() 去重后的上线检查行（还没读到传 []）。
 *  ① 飞书：已接通，或选了暂不用（算已处理）；② 知识库：有可检索资料 + 资料都处理完 + 自测通过（三行里有的都得过）；
 *  ③ 价格红线：检查读到了且红线一行没有待处理；④ 上线：真实上线状态。 */
export function guideSteps(i: { launch: ReportRow[]; feishuOn: boolean; online: boolean; onb?: any }): GuideStep[] {
  const launch = Array.isArray(i.launch) ? i.launch.filter((r) => r.group === "launch") : [];
  const known = launch.length > 0;
  const row = (id: string) => launch.find((r) => r.id === `launch:${id}`);
  const pass = (id: string, dflt: boolean) => { const r = row(id); return r ? r.state === "ok" : dflt; };
  const skipped = feishuSkipped(!!i.feishuOn, i.onb);
  const onbState = String(i.onb?.state || "none");
  // 检查还没读到时，知识库一步只能按引导状态兜底（有资料 / 已就绪）
  const kbFallback = (Number(i.onb?.internal) || 0) > 0 || ["ready", "recognizing"].includes(onbState);
  const kb = known ? pass("kb", kbFallback) && pass("files", true) && pass("selftest", true) : kbFallback;
  return [
    { key: "feishu", done: !!i.feishuOn || skipped, ...(skipped ? { skipped: true } : {}) },
    { key: "kb", done: kb },
    { key: "redline", done: known && pass("redline", true) },
    { key: "live", done: !!i.online },
  ];
}

// ── 智能判断引擎：各落点的界面名──────────────────────
// key = 后端 judge_slots.SLOT_CATALOG 的 key（= FF_JEV_<KEY> 开关）；name/desc 与后端目录逐字一致（回归锁）。不在系统状
// 态页显示。
export const JUDGE_ENGINE_NAME = "智能判断引擎";
export const JUDGE_GROUPS: Array<[string, string[]]> = [
  ["安全与合规", ["risk", "injection", "kefu", "redline_suggest", "privacy_request"]],
  ["回复与分派", ["precheck", "kb", "triage"]],
  ["知识与记忆", ["supersede", "deposit", "memory", "selftest"]],
  ["运营自动化", ["alert", "resume", "rpa", "channel_diagnose", "conflict"]],
];
export const JUDGE_ELSEWHERE: string[] = [];
export const JUDGE_SLOTS: Record<string, { name: string; desc: string }> = {
  risk: { name: "风险复核", desc: "关键词之外再做一次语义复核，只会收紧、不会放宽" },
  precheck: { name: "回复分级审查", desc: "判断回复是否需要完整审查，简单回复不额外消耗积分" },
  injection: { name: "注入攻击检测", desc: "识别外部消息中试图操控 AI 的指令，记录并提醒，不拦截正常消息" },
  supersede: { name: "资料版本识别", desc: "识别新资料是否为旧资料的更新版本，旧版本自动失效" },
  deposit: { name: "经验质量筛选", desc: "经验沉淀前先筛除空泛或含敏感信息的内容" },
  alert: { name: "告警分级", desc: "按紧急程度为运维告警分级，紧急告警置顶，任何告警都不会被忽略" },
  triage: { name: "群聊意图路由", desc: "判断群消息应由哪位 AI 同事处理，无法确定时沿用原有方式" },
  kefu: { name: "垃圾消息过滤", desc: "拦截广告与骚扰消息，不消耗积分；识别客户转人工的请求" },
  kb: { name: "知识覆盖判断", desc: "资料不足以回答时如实告知，不作推测" },
  memory: { name: "记忆评估与召回", desc: "判断是否值得记住、何时召回、新旧说法以哪条为准及保留多久；规则拿不准时判断是不是业务做法、是否与公司规矩冲突" },
  resume: { name: "简历识别", desc: "非简历文件直接说明，不进入评分" },
  rpa: { name: "飞书自动配置辅助", desc: "自动配置飞书时，页面文案变化也能准确找到要点的按钮" },
  redline_suggest: { name: "价格红线建议", desc: "为尚未纳入价格红线的品类给出建议，由您最终确认" },
  selftest: { name: "知识库自测评分", desc: "自测时判断检索到的资料能否回答题目" },
  channel_diagnose: { name: "渠道连接诊断", desc: "海外渠道连接失败时判断原因类别，给出原因与下一步" },
  privacy_request: { name: "个人信息请求识别", desc: "识别访客提出的查询、更正或删除本人信息的请求，规则没认出时再判断一次" },
  conflict: { name: "信息一致性判断", desc: "比对不同来源对同一件事的文字说法是否一致，拿不准的一律交人确认" },
};

// ── 演示数据（三处共用·与真数据同形）────────────────────────────────────────────
export const DEMO_GO_LIVE = { ready: false, online: true, checks: [
  { key: "kb", label: "知识库已建（有可检索资料）", ok: true, detail: "86 片" },
  { key: "product", label: "产品已导入（按你的产品保护）", ok: true, detail: "331 个产品" },
  { key: "staff", label: "员工已配置（权限分级）", ok: true, detail: "6 名在职" },
  { key: "jinnang", label: "公司口径已配（介绍·主营·话术风格）", ok: true, detail: "已配" },
  { key: "redline", label: "价格红线已核对（按你的品类保护）", ok: false, detail: "4 个品类不在价格红线内，看一眼要不要加" },
  { key: "files", label: "上传的资料全部处理完（一份不漏）", ok: true, detail: "全部已处理" },
  { key: "selftest", label: "知识库自测通过（未命中已处理·满分）", ok: true, detail: "98 分 · 无缺口" },
] };
export const DEMO_LAUNCH_GATES = { pass: false, gates: [
  { key: "files", label: "上传的资料全部处理完", pass: true },
  { key: "redline", label: "价格红线已逐个品类过完", pass: false, reason: "4 个品类不在价格红线内，看一眼要不要加" },
  { key: "selftest", label: "知识库自测通过（未命中已处理完·满分）", pass: true },
] };
export const DEMO_SYSTEM_STATUS = { online: true, redis_ok: true, db_ok: true, feishu_configured: true, feishu_live: true, wecom_on: false, wechat_on: true };
export const DEMO_CHANNELS = { channels: OVERSEAS_KEYS.map((k) => ({ key: k, state: k === "whatsapp" ? "ok" : "off", configured: k === "whatsapp",
  modes: { "": k === "telegram" ? "staff" : "public" }, missing: [], callback_url: "", warnings: [] })) };
// 发布渠道演示：三个已连接（Facebook 主页 / TikTok / YouTube）+ 两个即将开放（与后端 /api/dashboard/channels/publish 同形·名字中性）。
// YouTube 行带后端同款说明：note=只发老板确认过的视频 / media_note=本机直传 / quota_note=每日名额全体共用 / public_note=审核前只能不公开·私享。
// TikTok 行带后端同款两句说明：note=首期不支持美国地区账号 / media_note=素材一律经服务商中心临时中转；
// TikTok 的访问令牌只有 1 天（用前自动续）——授权真正的到期日是刷新令牌那一年（assets.refresh_expires_at）。
const _demoNow = Math.floor(Date.now() / 1000);
export const DEMO_PUBLISH = { media_path: "local", media_note: "", platforms: [
  { key: "facebook", name: "Facebook 主页", method: "facebook", available: true, unavailable_reason: "", coming_soon: false,
    auto: { state: "auto", label: "自动发布可用", reason: "", account: "Demo Store" },
    connection: { channel: "fb_publish", method: "facebook", label: "Demo Store", assets: { page_id: "100000000000001", page_name: "Demo Store" },
      connected_at: _demoNow - 12 * 86400, expires_at: _demoNow + 48 * 86400, status: "ok", last_check: { at: _demoNow - 3 * 3600, ok: true, kind: "" } } },
  { key: "instagram", name: "Instagram", method: "facebook", available: false, unavailable_reason: "即将开放：服务商正在完成平台审核", coming_soon: true,
    auto: { state: "coming_soon", label: "即将开放", reason: "即将开放：服务商正在完成平台审核", account: "" }, connection: null },
  { key: "threads", name: "Threads", method: "threads", available: false, unavailable_reason: "即将开放：服务商正在完成平台审核", coming_soon: true,
    auto: { state: "coming_soon", label: "即将开放", reason: "即将开放：服务商正在完成平台审核", account: "" }, connection: null },
  { key: "tiktok", name: "TikTok", method: "tiktok", available: true, unavailable_reason: "", coming_soon: false,
    note: "首期暂不支持美国地区的 TikTok 账号：TikTok 接口不提供账号所在地区，系统无法自动识别，请不要连接美国地区的账号",
    media_note: "TikTok 只从服务商验证过的地址取图片和视频：一律经服务商中心临时中转，发布结束即删除",
    auto: { state: "auto", label: "自动发布可用", reason: "", account: "@demo.store" },
    connection: { channel: "tiktok_publish", method: "tiktok", label: "@demo.store",
      assets: { username: "demo.store", display_name: "Demo Store", refresh_expires_at: _demoNow + 350 * 86400 },
      connected_at: _demoNow - 5 * 86400, expires_at: _demoNow + 20 * 3600, status: "ok", last_check: { at: _demoNow - 2 * 3600, ok: true, kind: "" } } },
  { key: "youtube", name: "YouTube", method: "youtube", available: true, unavailable_reason: "", coming_soon: false,
    note: "授权只用于把老板在内容中心预览确认过的视频上传到这个频道；不会读取评论或私信，也不会删除你的视频",
    media_note: "视频由本机直接上传到 YouTube（网络中断会从断点接着传），不经过服务商中心",
    quota_note: "服务商所有客户共用 YouTube 每天的发布名额，按企业公平分配；太平洋时间每天 0 点（北京时间 15 点或 16 点）重置",
    public_note: "服务商的 YouTube 接口审核完成前，只能发「不公开」或「私享」的视频",
    auto: { state: "auto", label: "自动发布可用", reason: "", account: "Demo Store" },
    // Google 刷新令牌没有固定到期日：访问令牌 1 小时、用前自动续（向导不显示「授权到期」）
    connection: { channel: "youtube_publish", method: "youtube", label: "Demo Store", assets: { channel_title: "Demo Store", custom_url: "@demostore" },
      connected_at: _demoNow - 3 * 86400, expires_at: _demoNow + 3600, status: "ok", last_check: { at: _demoNow - 4 * 3600, ok: true, kind: "" } } },
  // 国内平台演示：B站已连接 / 快手即将开放（服务商入驻与营销内容确认还没办完）/ 公众号与企业微信客户朋友圈未连接（本机设置页）
  { key: "bilibili", name: "B站", method: "bilibili", available: true, unavailable_reason: "", coming_soon: false,
    note: "投稿会进入 B站审核，审核通过后才公开；非正式会员每天最多投 5 个稿件",
    auto: { state: "auto", label: "自动发布可用", reason: "", account: "Demo Store" },
    connection: { channel: "bilibili_publish", method: "bilibili", label: "Demo Store", assets: { name: "Demo Store" },
      connected_at: _demoNow - 3 * 86400, expires_at: _demoNow + 20 * 86400, status: "ok", last_check: { at: _demoNow - 4 * 3600, ok: true, kind: "" } } },
  { key: "kuaishou", name: "快手", method: "kuaishou", available: false, unavailable_reason: "即将开放：服务商正在完成平台审核", coming_soon: true,
    note: "请只发本企业原创的视频：快手说明，账号被封禁通常是因为发布非原创视频",
    auto: { state: "coming_soon", label: "即将开放", reason: "即将开放：服务商正在完成平台审核", account: "" }, connection: null },
  { key: "wechat_mp", name: "微信公众号", method: "credentials", available: true, unavailable_reason: "", coming_soon: false,
    note: "填写你自己公众号的开发者凭证：只加密保存在本机，不经过服务商；本机的公网 IP 要加进公众号的 IP 白名单",
    media_note: "接口发布只给企业主体、已完成微信认证的公众号",
    auto: { state: "not_connected", label: "未连接", reason: "", account: "" }, connection: null },
  { key: "wecom_moments", name: "企业微信客户朋友圈", method: "wecom", available: true, unavailable_reason: "", coming_soon: false,
    note: "企业微信把发表任务推给成员，成员在企业微信里确认后才发到客户朋友圈",
    auto: { state: "not_connected", label: "未连接", reason: "", account: "" }, connection: null },
] };
export const DEMO_JUDGE = { enabled: true, configured: true, master_on: true,
  today: { calls: 1284, avg_ms: 250, points: 38, saved_pct: 96 },
  slots: Object.entries(JUDGE_SLOTS).map(([key, v]) => ({ key, label: v.name, desc: v.desc, on: key !== "rpa" })) };
